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

PROVIDERS = ("openai", "gemini", "elevenlabs")
_OPENAI_MODEL = "gpt-4o-mini-tts"
_GEMINI_MODEL = "gemini-3.8-flash-tts"
_ELEVEN_MODEL = "eleven_flash_v2_5"

# voice options surfaced to the frontend.
VOICES = {
    "openai": ["alloy", "echo", "fable", "onyx", "nova", "shimmer"],
    "gemini": ["Kore", "Puck", "Charon", "Aoede", "Fenrir"],
    "elevenlabs": [
        "Sarah", "Roger", "Laura",
        "Anika (Indian)", "Monika (Indian)", "Rivan (Indian)",
    ],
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


def normalize_for_speech(text: str, language: str | None = None) -> str:
    """Normalize markdown, INR currency symbols, and slash units for natural TTS."""
    s = re.sub(r"[*`]+", "", (text or "").strip())
    if not s:
        return ""
    lang = (language or "").strip().lower()
    has_devanagari = bool(_DEVANAGARI_RE.search(s))
    use_devanagari = has_devanagari or lang in ("hi", "hi-in")
    is_hi = use_devanagari or is_hindi_or_hinglish(s, language)

    if use_devanagari:
        currency, conn = "रुपये", "से"
        unit_mo, unit_yr, unit_kw, unit_km = " प्रति माह", " प्रति वर्ष", " प्रति किलोवाट", " प्रति किलोमीटर"
    elif is_hi:
        currency, conn = "rupay", "se"
        unit_mo, unit_yr, unit_kw, unit_km = " per month", " per year", " per kilowatt", " per kilometer"
    else:
        currency, conn = "rupees", "to"
        unit_mo, unit_yr, unit_kw, unit_km = " per month", " per year", " per kilowatt", " per kilometer"

    # Currency ranges first: e.g. ₹58,000 – ₹65,000 or 58,000 - 65,000 INR
    s = re.sub(
        r"(?:₹|(?:\bRs\.?|\bINR)\s*)\s*(\d[\d,]*(?:\.\d+)?)\s*[–—-]\s*(?:₹|(?:\bRs\.?|\bINR)\s*)?\s*(\d[\d,]*(?:\.\d+)?)(?:\s*(?:₹|\bINR\b|\bRs\.?))?",
        rf"\1 {conn} \2 {currency}",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"(\d[\d,]*(?:\.\d+)?)\s*[–—-]\s*(\d[\d,]*(?:\.\d+)?)\s*(?:₹|\bINR\b|\bRs\.?)",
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

    # Units for natural speech
    s = re.sub(r"\s*/\s*mo(?:nth)?\b", unit_mo, s, flags=re.IGNORECASE)
    s = re.sub(r"\s*/\s*(?:yr|year)\b", unit_yr, s, flags=re.IGNORECASE)
    s = re.sub(r"\s*/\s*kw\b", unit_kw, s, flags=re.IGNORECASE)
    s = re.sub(r"\s*/\s*km\b", unit_km, s, flags=re.IGNORECASE)

    return re.sub(r"\s{2,}", " ", s).strip()


def _key(provider: str, override: str | None) -> str:
    env = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY"}[provider]
    key = override or os.getenv(env)
    if not key:
        raise RuntimeError(f"Missing {provider} API key for TTS.")
    return key


def _default_voice(provider: str, voice: str | None) -> str:
    return voice if voice and voice in (VOICES[provider] + list(_ELEVEN_VOICE_IDS)) else VOICES[provider][0]


def _openai(text: str, voice: str, key: str) -> tuple[bytes, str]:
    r = httpx.post(
        "https://api.openai.com/v1/audio/speech",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"model": _OPENAI_MODEL, "voice": voice, "input": text, "response_format": "mp3"},
        timeout=_TIMEOUT,
    )
    if r.status_code != 200:
        raise RuntimeError(f"OpenAI TTS error {r.status_code}: {r.text[:200]}")
    return r.content, "audio/mpeg"


def _elevenlabs(text: str, voice: str, key: str, language_code: str | None = None) -> tuple[bytes, str]:
    vid = _ELEVEN_VOICE_IDS.get(voice, list(_ELEVEN_VOICE_IDS.values())[0])
    payload: dict = {"text": text, "model_id": _ELEVEN_MODEL}
    if language_code:
        payload["language_code"] = language_code
    r = httpx.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{vid}",
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
        json=payload,
        timeout=_TIMEOUT,
    )
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs TTS error {r.status_code}: {r.text[:200]}")
    return r.content, "audio/mpeg"


def _gemini(text: str, voice: str, key: str) -> tuple[bytes, str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{_GEMINI_MODEL}:generateContent?key={key}"
    body = {
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    r = httpx.post(url, json=body, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"Gemini TTS error {r.status_code}: {r.text[:200]}")
    part = r.json()["candidates"][0]["content"]["parts"][0]
    pcm = base64.b64decode(part["inlineData"]["data"])
    return audio.pcm_to_wav(pcm, sample_rate=24000), "audio/wav"


def synthesize(
    text: str,
    provider: str,
    voice: str | None = None,
    api_key: str | None = None,
    language: str | None = None,
) -> dict:
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown TTS provider '{provider}'. Use one of {PROVIDERS}.")
    raw_text = (text or "").strip()
    if not raw_text:
        raise ValueError("Empty text for TTS.")
    spoken = normalize_for_speech(raw_text, language)
    if not spoken:
        raise ValueError("Empty text for TTS.")
    v = _default_voice(provider, voice)
    key = _key(provider, api_key)
    is_hi = is_hindi_or_hinglish(raw_text, language)
    lang_norm = (language or "").strip().lower()
    el_lang = "hi" if is_hi else ("en" if lang_norm in ("", "auto", "en", "en-us", "en-in") else None)
    t0 = time.perf_counter()
    if provider == "elevenlabs":
        data, media = _elevenlabs(spoken, v, key, language_code=el_lang)
    else:
        data, media = {"openai": _openai, "gemini": _gemini}[provider](spoken, v, key)
    return {"audio": data, "media_type": media, "voice": v,
            "tts_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
