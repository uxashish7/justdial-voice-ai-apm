"""Speech-to-text across providers. The browser provider is handled client-side
(Web Speech API); here we serve OpenAI, Gemini, and ElevenLabs.

Input audio is transcoded to 16 kHz mono WAV first so every provider gets a
format it accepts. Returns transcript + asr_ms.

Language: callers pass an ISO-639-1 code (e.g. "en") to pin recognition, or
"auto" to let the provider detect. Pinning avoids short/accented English clips
being misdetected as another language (e.g. Tamil).
"""
from __future__ import annotations

import base64
import os
import re
import time

import httpx

from app import audio

# Non-speech event tags providers may still emit: "(footsteps)", "[laughter]", "*sighs*".
_NONSPEECH_RE = re.compile(r"[\(\[\{\*][^\)\]\}\*]*[\)\]\}\*]")
_WORD_RE = re.compile(r"[^\W_]", re.UNICODE)


def _clean_transcript(text: str) -> str:
    """Drop bracketed/starred audio-event tags; return "" if nothing speech-like remains."""
    stripped = re.sub(r"\s+", " ", _NONSPEECH_RE.sub(" ", text)).strip()
    return stripped if _WORD_RE.search(stripped) else ""

_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
_CLIENT = httpx.Client(timeout=_TIMEOUT)

PROVIDERS = ("openai", "gemini", "elevenlabs", "deepgram")
_OPENAI_MODEL = "gpt-4o-transcribe"
_GEMINI_MODEL = "gemini-3.5-flash-lite"
_ELEVEN_MODEL = "scribe_v1"
_DEEPGRAM_MODEL = "nova-3"

DEFAULT_LANGUAGE = "en"
AUTO = "auto"

# ISO-639-1 -> human name, for the Gemini prompt (which is text-instructed).
_LANG_NAMES = {
    "en": "English", "ta": "Tamil", "hi": "Hindi", "te": "Telugu", "ml": "Malayalam",
    "kn": "Kannada", "es": "Spanish", "fr": "French", "de": "German", "ja": "Japanese",
    "zh": "Chinese", "ar": "Arabic", "pt": "Portuguese", "ru": "Russian",
}


def _norm_lang(language: str | None) -> str | None:
    """Return a normalized ISO-639-1 code, or None to mean auto-detect."""
    if not language:
        return DEFAULT_LANGUAGE
    lang = language.strip().lower()
    if lang in ("", AUTO):
        return None
    return lang


def _key(provider: str, override: str | None) -> str:
    env = {
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "elevenlabs": "ELEVENLABS_API_KEY",
        "deepgram": "DEEPGRAM_API_KEY",
    }[provider]
    key = override or os.getenv(env)
    if not key:
        raise RuntimeError(f"Missing {provider} API key for ASR.")
    return key


def _openai(wav: bytes, key: str, lang: str | None) -> str:
    data = {"model": _OPENAI_MODEL, "response_format": "json"}
    if lang:  # ISO-639-1
        data["language"] = lang
    r = _CLIENT.post(
        "https://api.openai.com/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("audio.wav", wav, "audio/wav")},
        data=data,
    )
    if r.status_code != 200:
        raise RuntimeError(f"OpenAI ASR error {r.status_code}: {r.text[:200]}")
    return r.json().get("text", "").strip()


def _elevenlabs(wav: bytes, key: str, lang: str | None) -> str:
    # tag_audio_events=false stops Scribe from transcribing non-speech sounds as
    # "(footsteps)", "(laughter)", etc. For a voice agent we only want speech.
    data = {"model_id": _ELEVEN_MODEL, "tag_audio_events": "false", "diarize": "false"}
    if lang:  # scribe accepts ISO-639-1 or ISO-639-3
        data["language_code"] = lang
    r = _CLIENT.post(
        "https://api.elevenlabs.io/v1/speech-to-text",
        headers={"xi-api-key": key},
        files={"file": ("audio.wav", wav, "audio/wav")},
        data=data,
    )
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs ASR error {r.status_code}: {r.text[:200]}")
    return r.json().get("text", "").strip()


def _gemini(wav: bytes, key: str, lang: str | None) -> str:
    if lang:
        name = _LANG_NAMES.get(lang, lang)
        instr = (
            f"Transcribe this audio verbatim. The speaker is talking in {name}. "
            f"Transcribe the speech in {name} using the {name} script only. "
            "Return only the transcript text."
        )
    else:
        instr = (
            "Transcribe this audio verbatim. If the speaker mixes Hindi and English (Hinglish), "
            "write Hindi words in Devanagari and keep English words or product/brand names like "
            "Justdial, JD Sixer Pack, or Instant KYC in English. Return only the transcript text."
        )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{_GEMINI_MODEL}:generateContent?key={key}"
    body: dict = {
        "contents": [{"role": "user", "parts": [
            {"text": instr},
            {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
        ]}]
    }
    if _GEMINI_MODEL == "gemini-3.5-flash-lite":
        body["generationConfig"] = {"thinkingConfig": {"thinkingLevel": "MINIMAL"}}
    r = _CLIENT.post(url, json=body)
    if r.status_code != 200:
        raise RuntimeError(f"Gemini ASR error {r.status_code}: {r.text[:200]}")
    cand = (r.json().get("candidates") or [{}])[0]
    parts = cand.get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()


def _deepgram(wav: bytes, key: str, lang: str | None) -> str:
    params: dict[str, str] = {"model": _DEEPGRAM_MODEL, "smart_format": "true"}
    if lang:
        params["language"] = lang
    else:
        # Nova-3 uses language=multi for Hindi/English code-switching rather than global detect_language.
        params["language"] = "multi"
    r = _CLIENT.post(
        "https://api.deepgram.com/v1/listen",
        params=params,
        headers={"Authorization": f"Token {key}", "Content-Type": "audio/wav"},
        content=wav,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Deepgram ASR error {r.status_code}: {r.text[:200]}")
    chans = (r.json().get("results") or {}).get("channels") or [{}]
    alts = chans[0].get("alternatives") or [{}]
    return str(alts[0].get("transcript") or "").strip()


def transcribe(raw_audio: bytes, provider: str, api_key: str | None = None,
               language: str | None = DEFAULT_LANGUAGE) -> dict:
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown ASR provider '{provider}'. Use one of {PROVIDERS}.")
    t0 = time.perf_counter()
    wav = raw_audio if audio.is_pcm16_wav(raw_audio) else audio.to_wav(raw_audio)
    key = _key(provider, api_key)
    lang = _norm_lang(language)
    raw = {"openai": _openai, "gemini": _gemini, "elevenlabs": _elevenlabs, "deepgram": _deepgram}[provider](wav, key, lang)
    text = _clean_transcript(raw)
    return {
        "text": text,
        "asr_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "provider": provider,
        "language": lang or AUTO,
    }
