"""Audio helpers: transcode arbitrary browser audio to a uniform WAV, and wrap
raw PCM (from Gemini TTS) into a WAV container.

Browsers record WebM/Opus; transcoding to 16 kHz mono WAV up front means every
ASR provider gets a format it accepts.
"""
from __future__ import annotations

import io
import shutil
import struct
import subprocess
from functools import lru_cache

ASR_SAMPLE_RATE = 16000


@lru_cache(maxsize=1)
def _ffmpeg_exe() -> str:
    """Resolve an ffmpeg binary: prefer the pip-bundled static build (works on
    Railway with no apt), fall back to a system ffmpeg on PATH."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def is_pcm16_wav(data: bytes, sample_rate: int = ASR_SAMPLE_RATE, channels: int = 1) -> bool:
    """Return True if data already begins with a matching uncompressed PCM16 RIFF/WAVE header."""
    if not data or len(data) < 44:
        return False
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return False
    pos = 12
    while pos + 8 <= len(data):
        chunk_id = data[pos : pos + 4]
        chunk_sz = struct.unpack_from("<I", data, pos + 4)[0]
        pos += 8
        if chunk_id == b"fmt ":
            if chunk_sz < 16 or pos + 16 > len(data):
                return False
            audio_fmt, ch, sr, _byte_rate, _block_align, bits = struct.unpack_from("<HHIIHH", data, pos)
            return audio_fmt == 1 and ch == channels and sr == sample_rate and bits == 16
        pos += chunk_sz + (chunk_sz & 1)
    return False


def to_wav(data: bytes, sample_rate: int = ASR_SAMPLE_RATE) -> bytes:
    """Transcode any ffmpeg-readable audio to mono PCM WAV at sample_rate."""
    proc = subprocess.run(
        [_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
         "-ac", "1", "-ar", str(sample_rate), "-f", "wav", "pipe:1"],
        input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg transcode failed: {proc.stderr.decode('utf-8', 'replace')[:200]}")
    return proc.stdout


def pcm_to_wav(pcm: bytes, sample_rate: int, channels: int = 1, bits: int = 16) -> bytes:
    """Wrap raw little-endian PCM in a minimal WAV header."""
    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    buf = io.BytesIO()
    buf.write(b"RIFF")
    buf.write(struct.pack("<I", 36 + len(pcm)))
    buf.write(b"WAVEfmt ")
    buf.write(struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, byte_rate, block_align, bits))
    buf.write(b"data")
    buf.write(struct.pack("<I", len(pcm)))
    buf.write(pcm)
    return buf.getvalue()


def pcm_to_mp3(pcm: bytes, sample_rate: int = 24000) -> tuple[bytes, str]:
    """Compress raw 16-bit mono little-endian PCM to 64 kbps MP3 via ffmpeg,
    falling back to WAV if ffmpeg fails."""
    try:
        proc = subprocess.run(
            [
                _ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                "-f", "s16le", "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
                "-f", "mp3", "-b:a", "64k", "pipe:1",
            ],
            input=pcm, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout, "audio/mpeg"
    except Exception:
        pass
    return pcm_to_wav(pcm, sample_rate=sample_rate), "audio/wav"
