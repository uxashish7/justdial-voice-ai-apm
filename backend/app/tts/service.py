"""Text-to-speech across providers (OpenAI, Gemini, ElevenLabs).

Returns synthesized audio bytes + media type + server-side synthesis latency
(tts_ms). Playback buffering happens client-side so its added latency is visible.
"""
from __future__ import annotations

import base64
import os
import re
import time

import httpx

from app import audio

_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
_CLIENT = httpx.Client(timeout=_TIMEOUT)

PROVIDERS = ("openai", "gemini", "elevenlabs", "deepgram", "cartesia")
_OPENAI_MODEL = "gpt-4o-mini-tts"
_GEMINI_MODEL = "gemini-3.8-flash-lite-tts"
_ELEVEN_FLASH = "eleven_flash_v2_5"
_ELEVEN_MULTI = "eleven_multilingual_v2"
_DEEPGRAM_MODEL = "aura-2"
_CARTESIA_MODEL = "sonic-3"

# voice options surfaced to the frontend.
VOICES = {
    "openai": ["alloy", "echo", "fable", "onyx", "nova", "shimmer"],
    "gemini": ["Kore", "Puck", "Charon", "Aoede", "Fenrir"],
    "elevenlabs": [
        "Monika (Indian)", "Anika (Indian)", "Rivan (Indian)",
        "Sarah", "Roger", "Laura",
    ],
    "deepgram": [
        "aura-2-asteria-en",
        "aura-2-thalia-en",
        "aura-2-orion-en",
        "aura-2-arcas-en",
    ],
    "cartesia": [
        "Tessa (Cartesia)",
        "Studio Woman (Cartesia)",
    ],
}
_CARTESIA_VOICE_IDS = {
    "Tessa (Cartesia)": "6ccbfb76-1fc6-48f7-b71d-91ac6298247b",
    "Studio Woman (Cartesia)": "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4",
}
_ELEVEN_VOICE_IDS = {
    "Sarah": "EXAVITQu4vr4xnSDxMaL",
    "Roger": "CwhRBWXzGAHq8TQ4Fs17",
    "Laura": "FGY2WhTYpPnrIDTdsKH5",
    "Anika (Indian)": "NS2XUDKoFptzsjBWNOWe",
    "Monika (Indian)": "sTuFDs5r9KT8f6JSiJbq",
    "Rivan (Indian)": "XagEPz76kWQQ0RWKvQAf",
}

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_RE = re.compile(
    r"\b(?:namaste|mein|hain|hai|chahiye|kya|rupay|se|ka|ki|ke)\b",
    re.IGNORECASE,
)


def is_hindi_or_hinglish(text: str, language: str | None = None) -> bool:
    lang = (language or "").strip().lower()
    if lang in ("hi", "hi-in", "hinglish"):
        return True
    if _DEVANAGARI_RE.search(text or ""):
        return True
    return bool(_HINGLISH_RE.search(text or ""))


_HI_0_99 = (
    "शून्य", "एक", "दो", "तीन", "चार", "पांच", "छह", "सात", "आठ", "नौ",
    "दस", "ग्यारह", "बारह", "तेरह", "चौदह", "पंद्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस",
    "बीस", "इक्कीस", "बाईस", "तेईस", "चौबीस", "पच्चीस", "छब्बीस", "सत्ताईस", "अट्ठाईस", "उनतीस",
    "तीस", "इकतीस", "बत्तीस", "तैंतीस", "चौंतीस", "पैंतीस", "छत्तीस", "सैंतीस", "अड़तीस", "उनतालीस",
    "चालीस", "इकतालीस", "बयालीस", "तैंतालीस", "चवालीस", "पैंतालीस", "छियालीस", "सैंतालीस", "अड़तालीस", "उनचास",
    "पचास", "इक्यावन", "बावन", "तिरेपन", "चौवन", "पचपन", "छप्पन", "सत्तावन", "अट्ठावन", "उनसठ",
    "साठ", "इकसठ", "बासठ", "तिरेसठ", "चौंसठ", "पैंसठ", "छियासठ", "सड़सठ", "अड़सठ", "उनहत्तर",
    "सत्तर", "इकहत्तर", "बहत्तर", "तिहत्तर", "चौहत्तर", "पचहत्तर", "छिहत्तर", "सतहत्तर", "अठहत्तर", "उनासी",
    "अस्सी", "इक्यासी", "बयासी", "तिरासी", "चौरासी", "पचासी", "छियासी", "सतासी", "अट्ठासी", "नवासी",
    "नब्बे", "इक्यानवे", "बानवे", "तिरानवे", "चौरानवे", "पचानवे", "छियानवे", "सत्तानवे", "अट्ठानवे", "निन्यानवे",
)


def _int_to_hindi(n: int) -> str:
    if n < 0:
        return "माइनस " + _int_to_hindi(-n)
    if n < 100:
        return _HI_0_99[n]
    if n < 1000:
        q, r = divmod(n, 100)
        head = f"{_HI_0_99[q]} सौ"
        return head if r == 0 else f"{head} {_int_to_hindi(r)}"
    if n < 100_000:
        q, r = divmod(n, 1000)
        head = f"{_int_to_hindi(q)} हज़ार"
        return head if r == 0 else f"{head} {_int_to_hindi(r)}"
    if n < 10_000_000:
        q, r = divmod(n, 100_000)
        head = f"{_int_to_hindi(q)} लाख"
        return head if r == 0 else f"{head} {_int_to_hindi(r)}"
    q, r = divmod(n, 10_000_000)
    head = f"{_int_to_hindi(q)} करोड़"
    return head if r == 0 else f"{head} {_int_to_hindi(r)}"


def _num_to_hindi(match: re.Match) -> str:
    int_str = match.group(1).replace(",", "")
    frac_str = match.group(2)
    if len(int_str) > 9:  # leave 10+ digit phone/account numbers as digits
        return match.group(0)
    out = _int_to_hindi(int(int_str))
    if frac_str is not None:
        frac_words = " ".join(_HI_0_99[int(ch)] for ch in frac_str)
        out = f"{out} दशमलव {frac_words}"
    return out


def normalize_for_speech(text: str, language: str | None = None, provider: str | None = None) -> str:
    """Normalize markdown, INR currency symbols, slash units, and Hindi numbers for natural TTS."""
    s = re.sub(r"[*`]+", "", (text or "").strip())
    if not s:
        return ""
    lang = (language or "").strip().lower()
    has_devanagari = bool(_DEVANAGARI_RE.search(s))
    if (provider or "").strip().lower() == "deepgram":
        # Aura-2 models are English/Spanish-focused; keep Roman/ASCII numbers unless text already uses Devanagari.
        use_devanagari = has_devanagari
    else:
        use_devanagari = has_devanagari or lang in ("hi", "hi-in")
    is_hi = use_devanagari or is_hindi_or_hinglish(s, language)

    if use_devanagari:
        s = re.sub(r"(?<![A-Za-z0-9-])JD(?![A-Za-z0-9-])", "Justdial", s)
        s = s.replace("%", " प्रतिशत")
        currency, conn = "रुपये", "से"
        unit_mo, unit_yr, unit_kw, unit_km = " प्रति माह", " प्रति वर्ष", " प्रति किलोवाट", " प्रति किलोमीटर"
        unit_kw_bare, unit_km_bare = "किलोवाट", "किलोमीटर"
    elif is_hi:
        currency, conn = "rupay", "se"
        unit_mo, unit_yr, unit_kw, unit_km = " per month", " per year", " per kilowatt", " per kilometer"
        unit_kw_bare, unit_km_bare = "kilowatt", "kilometer"
    else:
        currency, conn = "rupees", "to"
        unit_mo, unit_yr, unit_kw, unit_km = " per month", " per year", " per kilowatt", " per kilometer"
        unit_kw_bare, unit_km_bare = "kilowatt", "kilometer"

    # Currency ranges first: e.g. ₹58,000 – ₹65,000, ₹58,000 से ₹65,000, or ₹58,000 to ₹65,000
    range_sep = r"\s*(?:[–—-]|(?<!\S)(?:से|to)(?!\S))\s*"
    s = re.sub(
        rf"(?:₹|(?:\bRs\.?|\bINR)\s*)\s*(\d[\d,]*(?:\.\d+)?){range_sep}(?:₹|(?:\bRs\.?|\bINR)\s*)?\s*(\d[\d,]*(?:\.\d+)?)(?:\s*(?:₹|\bINR\b|\bRs\.?))?",
        rf"\1 {conn} \2 {currency}",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        rf"(\d[\d,]*(?:\.\d+)?){range_sep}(\d[\d,]*(?:\.\d+)?)\s*(?:₹|\bINR\b|\bRs\.?)",
        rf"\1 {conn} \2 {currency}",
        s,
        flags=re.IGNORECASE,
    )
    # Single currency before or after numbers
    s = re.sub(
        r"(?:₹|(?:\bRs\.?|\bINR))\s*(\d[\d,]*(?:\.\d+)?)",
        rf"\1 {currency}",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"(\d[\d,]*(?:\.\d+)?)\s*(?:₹|\bINR\b|\bRs\.?)",
        rf"\1 {currency}",
        s,
        flags=re.IGNORECASE,
    )
    # Any remaining standalone ₹ / INR / Rs.
    s = s.replace("₹", f" {currency} ")
    s = re.sub(r"\b(?:INR|Rs\.?)\b", currency, s, flags=re.IGNORECASE)

    # Units for natural speech (slash, "per <unit>", "प्रति <unit>", and bare units like "3 kW")
    s = re.sub(r"\s*/\s*mo(?:nth)?\b", unit_mo, s, flags=re.IGNORECASE)
    s = re.sub(r"\s*/\s*(?:yr|year)\b", unit_yr, s, flags=re.IGNORECASE)
    s = re.sub(r"(?:\s*/\s*|\s*\bper\s+|\s*(?<!\S)प्रति\s+)kw\b", unit_kw, s, flags=re.IGNORECASE)
    s = re.sub(r"(?:\b|(?<=\d))kw\b", f" {unit_kw_bare}", s, flags=re.IGNORECASE)
    s = re.sub(r"(?:\s*/\s*|\s*\bper\s+|\s*(?<!\S)प्रति\s+)km\b", unit_km, s, flags=re.IGNORECASE)
    s = re.sub(r"(?:\b|(?<=\d))km\b", f" {unit_km_bare}", s, flags=re.IGNORECASE)

    if use_devanagari:
        s = re.sub(
            r"(?<![A-Za-z0-9-])(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.(\d+))?(?![A-Za-z0-9-])",
            _num_to_hindi,
            s,
        )

    return re.sub(r"\s{2,}", " ", s).strip()


def _key(provider: str, override: str | None) -> str:
    env = {
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "elevenlabs": "ELEVENLABS_API_KEY",
        "deepgram": "DEEPGRAM_API_KEY",
        "cartesia": "CARTESIA_API_KEY",
    }[provider]
    key = override or os.getenv(env)
    if not key:
        raise RuntimeError(f"Missing {provider} API key for TTS.")
    return key


def _default_voice(provider: str, voice: str | None) -> str:
    allowed = VOICES[provider] + (list(_ELEVEN_VOICE_IDS) if provider == "elevenlabs" else [])
    return voice if voice and voice in allowed else VOICES[provider][0]


def _align_pcm16(raw: bytes) -> bytes:
    """Strip any RIFF/WAV header if present and align to 16-bit frame boundary."""
    data = raw
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        pos = 12
        while pos + 8 <= len(data):
            chunk_id = data[pos : pos + 4]
            chunk_sz = int.from_bytes(data[pos + 4 : pos + 8], "little")
            pos += 8
            if chunk_id == b"data":
                data = data[pos : pos + chunk_sz] if chunk_sz > 0 else data[pos:]
                break
            pos += chunk_sz + (chunk_sz & 1)
    rem = len(data) % 2
    return data[:-rem] if rem else data


def _openai(text: str, voice: str, key: str, *, pcm_24k: bool = False) -> tuple[bytes, str]:
    r = _CLIENT.post(
        "https://api.openai.com/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": _OPENAI_MODEL,
            "voice": voice,
            "input": text,
            "response_format": "pcm" if pcm_24k else "mp3",
        },
    )
    if r.status_code != 200:
        raise RuntimeError(f"OpenAI TTS error {r.status_code}: {r.text[:200]}")
    if pcm_24k:
        return _align_pcm16(r.content), "audio/pcm;rate=24000"
    return r.content, "audio/mpeg"


def _elevenlabs(
    text: str,
    voice: str,
    key: str,
    is_hi: bool = False,
    language_code: str | None = None,
    pcm_24k: bool = False,
) -> tuple[bytes, str]:
    vid = _ELEVEN_VOICE_IDS.get(voice, list(_ELEVEN_VOICE_IDS.values())[0])
    payload: dict = {"text": text, "model_id": _ELEVEN_FLASH}
    if not is_hi and language_code:
        payload["language_code"] = language_code
    params = {"output_format": "pcm_24000"} if pcm_24k else None
    accept = "application/octet-stream" if pcm_24k else "audio/mpeg"
    r = _CLIENT.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{vid}",
        params=params,
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": accept},
        json=payload,
    )
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs TTS error {r.status_code}: {r.text[:200]}")
    if pcm_24k:
        return _align_pcm16(r.content), "audio/pcm;rate=24000"
    return r.content, "audio/mpeg"


def _gemini(text: str, voice: str, key: str, *, pcm_24k: bool = False) -> tuple[bytes, str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{_GEMINI_MODEL}:generateContent?key={key}"
    body = {
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    r = _CLIENT.post(url, json=body)
    if r.status_code != 200:
        raise RuntimeError(f"Gemini TTS error {r.status_code}: {r.text[:200]}")
    part = r.json()["candidates"][0]["content"]["parts"][0]
    pcm = base64.b64decode(part["inlineData"]["data"])
    if pcm_24k:
        return _align_pcm16(pcm), "audio/pcm;rate=24000"
    return audio.pcm_to_mp3(pcm, sample_rate=24000)


def _deepgram(text: str, voice: str, key: str, *, pcm_24k: bool = False) -> tuple[bytes, str]:
    """Synthesize speech with Deepgram Aura-2 TTS."""
    params = (
        {"model": voice, "encoding": "linear16", "container": "none", "sample_rate": "24000"}
        if pcm_24k
        else {"model": voice, "encoding": "mp3"}
    )
    r = _CLIENT.post(
        "https://api.deepgram.com/v1/speak",
        params=params,
        headers={"Authorization": f"Token {key}", "Content-Type": "application/json"},
        json={"text": text},
    )
    if r.status_code >= 400:
        raise RuntimeError(f"Deepgram TTS {r.status_code}: {r.text[:200]}")
    if pcm_24k:
        return _align_pcm16(r.content), "audio/pcm;rate=24000"
    return r.content, "audio/mpeg"


def _cartesia(
    text: str,
    voice: str,
    key: str,
    *,
    is_hi: bool = False,
    pcm_24k: bool = False,
) -> tuple[bytes, str]:
    """Synthesize speech with Cartesia Sonic-3 TTS."""
    vid = _CARTESIA_VOICE_IDS.get(voice, voice)
    out_fmt = (
        {"container": "raw", "encoding": "pcm_s16le", "sample_rate": 24000}
        if pcm_24k
        else {"container": "mp3", "sample_rate": 44100, "bit_rate": 128000}
    )
    r = _CLIENT.post(
        "https://api.cartesia.ai/tts/bytes",
        headers={
            "Authorization": f"Bearer {key}",
            "Cartesia-Version": "2025-04-16",
            "Content-Type": "application/json",
        },
        json={
            "model_id": _CARTESIA_MODEL,
            "transcript": text,
            "voice": {"mode": "id", "id": vid},
            "language": "hi" if is_hi else "en",
            "output_format": out_fmt,
        },
    )
    if r.status_code >= 400:
        raise RuntimeError(f"Cartesia TTS {r.status_code}: {r.text[:200]}")
    if pcm_24k:
        return _align_pcm16(r.content), "audio/pcm;rate=24000"
    return r.content, "audio/mpeg"


def synthesize(
    text: str,
    provider: str,
    voice: str | None = None,
    api_key: str | None = None,
    language: str | None = None,
    output_format: str = "mp3",
) -> dict:
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown TTS provider '{provider}'. Use one of {PROVIDERS}.")
    raw_text = (text or "").strip()
    if not raw_text:
        raise ValueError("Empty text for TTS.")
    spoken = normalize_for_speech(raw_text, language, provider=provider)
    if not spoken:
        raise ValueError("Empty text for TTS.")
    v = _default_voice(provider, voice)
    key = _key(provider, api_key)
    is_hi = is_hindi_or_hinglish(raw_text, language)
    lang_norm = (language or "").strip().lower()
    el_lang = None if is_hi else ("en" if lang_norm in ("", "auto", "en", "en-us", "en-in") else None)
    pcm_24k = output_format == "pcm_24000"
    t0 = time.perf_counter()
    if provider == "elevenlabs":
        data, media = _elevenlabs(spoken, v, key, is_hi=is_hi, language_code=el_lang, pcm_24k=pcm_24k)
    elif provider == "cartesia":
        data, media = _cartesia(spoken, v, key, is_hi=is_hi, pcm_24k=pcm_24k)
    elif provider == "openai":
        data, media = _openai(spoken, v, key, pcm_24k=pcm_24k)
    elif provider == "gemini":
        data, media = _gemini(spoken, v, key, pcm_24k=pcm_24k)
    else:
        data, media = _deepgram(spoken, v, key, pcm_24k=pcm_24k)
    return {"audio": data, "media_type": media, "voice": v,
            "tts_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
