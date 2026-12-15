"""Vobiz Voice Bridge (<Gather inputType="speech"> + <Play> / <Speak>).

Supports both inbound webhook calls (GET/POST /telephony/answer) and outbound
"Call me now" callbacks (POST /telephony/call) via Vobiz REST API while keeping
Strict BYO-Key isolation through short-lived in-memory call tokens (900s TTL).
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import httpx
import websockets
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app.live import gemini_live
from app.llm.orchestrator import ChatRequest, run_batch
from app.llm.providers.base import SharedAsyncClient
from app.telephony.cascaded_stream import CascadedStreamSession, _pcm_rms
from app.tools import cart_store, jd_ops_store
from app.tts import service as tts_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/telephony", tags=["telephony"])


def vobiz_mode() -> str:
    m = (os.getenv("VOBIZ_MODE", "stream") or "stream").strip().lower()
    return m if m in ("stream", "cascaded_stream", "gather") else "stream"


def _normalize_engine(engine: str | None) -> str:
    e = (engine or "").strip().lower()
    return e if e in ("stream", "cascaded_stream", "gather") else vobiz_mode()


VOBIZ_MODE = vobiz_mode()
_PLAY_AUDIO_CHUNK_BYTES = 2400  # 50 ms of 24 kHz mono Int16 PCM (48,000 B/s)
_TTL_SEC = 900.0  # 15 minutes
_GATHER_TIMEOUT_SEC = 14.0
_MAX_POLL_ATTEMPTS = 15
_INR_PER_USD = 85.0
_MODEL_PRICING_USD_PER_M = {
    "gemini-flash": {"in": 0.10, "out": 0.40},
    "gemini-pro": {"in": 1.25, "out": 10.00},
    "openai-lite": {"in": 0.15, "out": 0.60},
    "openai-heavy": {"in": 2.50, "out": 10.00},
}
_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_HTTP = SharedAsyncClient(httpx.Timeout(30.0, connect=10.0))

_LOCK = threading.Lock()
_CALL_CONTEXTS: dict[str, tuple[float, dict[str, Any]]] = {}
_CALLID_TO_TOKEN: dict[str, tuple[float, str]] = {}
_SID_ALIASES: dict[str, tuple[float, str]] = {}
_AUDIO_CLIPS: dict[str, tuple[float, bytes]] = {}
_CALL_LOGS: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CALL_META: dict[str, tuple[float, dict[str, Any]]] = {}
_INBOUND_PROFILE: dict[str, Any] = {}
_TURN_STATES: dict[str, tuple[float, dict[str, Any]]] = {}
_BG_TASKS: set[asyncio.Task[Any]] = set()

_MSME_TOOLS = [
    "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
    "sort_products", "top_k_expensive", "remove_item", "checkout_item",
    "clear_cart", "prepare_checkout", "checkout", "product_info", "qualify_and_log_lead",
    "end_call",
]

_PHONE_PRESETS: dict[str, dict[str, Any]] = {
    "msme": {
        "top_k": 4,
        "enabled_tools": _MSME_TOOLS,
        "asr_language": "en",
        "voice": "Monika (Indian)",
        "prompt": (
            "You are Justdial's Merchant Growth Voice Advisor. Help Indian MSMEs with "
            "packages (JD Sixer Pack, Smart Assist, JD Verified), pricing, annual savings, "
            "cart actions, and lead logging. For cart checkout, always call prepare_checkout "
            "first, read the ₹ total to the user, and call checkout(draft_id) only after explicit confirmation."
        ),
    },
    "support": {
        "top_k": 5,
        "enabled_tools": ["create_support_ticket", "end_call"],
        "asr_language": "en",
        "voice": "Monika (Indian)",
        "prompt": (
            "You are Justdial's 24/7 Phase 3 Voice Support Agent handling Instant KYC "
            "(PAN, passport, driving licence, voter ID, WhatsApp OCR), JD Verified vs JD Trust "
            "badges, and prepaid billing tickets."
        ),
    },
    "genie": {
        "top_k": 4,
        "enabled_tools": ["lookup_verified_quotes", "qualify_and_log_lead", "end_call"],
        "asr_language": "en",
        "voice": "Monika (Indian)",
        "prompt": (
            "You are JD Genie, Justdial's AI voice concierge helping callers compare "
            "verified local businesses and INR quote ranges via lookup_verified_quotes."
        ),
    },
    "hinglish": {
        "top_k": 4,
        "enabled_tools": [
            "lookup_verified_quotes", "qualify_and_log_lead",
            "product_info", "savings_annual_vs_monthly", "end_call",
        ],
        "asr_language": "hi",
        "voice": "Monika (Indian)",
        "prompt": (
            "You are Justdial's warm Hinglish Tier II/III Voice Advisor. Reply warmly in "
            "natural conversational Hinglish using Devanagari script for Hindi words and English "
            "for Justdial product names (e.g. नमस्ते! JD Sixer Pack की कीमत ₹6,000/mo है)."
        ),
    },
}

_PHONE_RULES = (
    "You are on a live phone call. Answer concisely in 1 to 2 natural spoken sentences with zero markdown. "
    "Use retrieved Justdial RAG knowledge and read-only tools immediately. "
    "Before calling qualify_and_log_lead, make sure you have the caller's real name (ask briefly if not provided yet)—never use generic placeholders like 'Caller' or 'ग्राहक'. "
    "Before calling create_support_ticket, make sure you have the merchant's real business name (ask briefly if not provided yet)—never invent placeholder names like 'Caller Business'. "
    "For cart checkout, always call prepare_checkout first, read the ₹ total to the user, and call checkout(draft_id) only after explicit confirmation. "
    "Before executing any write tool (add_to_cart, remove_item, checkout_item, checkout, clear_cart, qualify_and_log_lead, create_support_ticket), "
    "ask the caller for their 4-digit caller PIN (NEVER guess or quote any example digits like 1234) and call verify_caller_pin first, "
    "converting any spoken Hindi/English number words into 4 digits. "
    "If the caller explicitly asks to end or hang up the call (e.g. 'end this call', 'close session', 'disconnect', 'मैं इस call को समाप्त करना चाहता हूँ'), "
    "say a brief warm goodbye and call end_call. Do NOT call end_call for casual 'thank you' unless they explicitly ask to end. "
    "Strict capability guardrails: You CANNOT send emails, collect email addresses, or transfer/connect calls to a human representative on this automated line. "
    "If the caller asks you to send an email or transfer to a customer representative, clearly say NO—explain that email sending and live agent transfer are not available on this automated call, and instead offer to log a callback lead via qualify_and_log_lead or a support ticket via create_support_ticket after verifying their 4-digit PIN."
)


def _prune(store: dict[str, tuple[float, Any]], now: float) -> None:
    expired = [k for k, (exp, _) in store.items() if exp <= now]
    for k in expired:
        store.pop(k, None)


def _put_ctx(token: str, ctx: dict[str, Any]) -> None:
    now = time.time()
    with _LOCK:
        _prune(_CALL_CONTEXTS, now)
        _CALL_CONTEXTS[token] = (now + _TTL_SEC, dict(ctx))


def _xml_esc(text: str) -> str:
    return escape(str(text or ""), {'"': "&quot;", "'": "&apos;"})


def _get_ctx(token: str | None, refresh: bool = False) -> dict[str, Any]:
    if not token:
        return {}
    now = time.time()
    with _LOCK:
        _prune(_CALL_CONTEXTS, now)
        item = _CALL_CONTEXTS.get(token)
        if not item:
            return {}
        if refresh:
            _CALL_CONTEXTS[token] = (now + _TTL_SEC, item[1])
        return dict(item[1])


def _bind_call_id(call_id: str, token: str) -> None:
    if not call_id or not token:
        return
    now = time.time()
    with _LOCK:
        _prune(_CALLID_TO_TOKEN, now)
        _CALLID_TO_TOKEN[call_id] = (now + _TTL_SEC * 3, token)


def _token_for_call_id(call_id: str) -> str | None:
    if not call_id:
        return None
    now = time.time()
    with _LOCK:
        _prune(_CALLID_TO_TOKEN, now)
        item = _CALLID_TO_TOKEN.get(call_id)
        return item[1] if item else None


def _alias_sid(alias_id: str, canonical_id: str) -> None:
    if not alias_id or not canonical_id or alias_id == canonical_id:
        return
    now = time.time()
    with _LOCK:
        _prune(_SID_ALIASES, now)
        _SID_ALIASES[alias_id] = (now + _TTL_SEC * 3, canonical_id)


def _resolve_sid(sid: str) -> str:
    s = (sid or "").strip()
    if not s:
        return ""
    now = time.time()
    with _LOCK:
        _prune(_SID_ALIASES, now)
        item = _SID_ALIASES.get(s)
        return item[1] if item else s


def _put_clip(audio_bytes: bytes) -> str:
    clip_id = secrets.token_urlsafe(12)
    now = time.time()
    with _LOCK:
        _prune(_AUDIO_CLIPS, now)
        _AUDIO_CLIPS[clip_id] = (now + _TTL_SEC, audio_bytes)
    return clip_id


def _get_clip(clip_id: str) -> bytes | None:
    now = time.time()
    with _LOCK:
        _prune(_AUDIO_CLIPS, now)
        item = _AUDIO_CLIPS.get(clip_id)
        return item[1] if item else None


def _new_trace_id() -> str:
    return f"tr_{secrets.token_hex(4)}"


def _append_call_log(call_id: str, entry: dict[str, Any]) -> None:
    canon = _resolve_sid(call_id)
    if not canon:
        return
    rec = dict(entry)
    if not rec.get("trace_id"):
        rec["trace_id"] = _new_trace_id()
    now = time.time()
    with _LOCK:
        _prune(_CALL_LOGS, now)
        prev = list(_CALL_LOGS.get(canon, (0.0, []))[1])
        prev.append(rec)
        _CALL_LOGS[canon] = (now + _TTL_SEC * 5, prev)


def _get_call_log(call_id: str) -> list[dict[str, Any]]:
    canon = _resolve_sid(call_id)
    if not canon:
        return []
    now = time.time()
    with _LOCK:
        _prune(_CALL_LOGS, now)
        item = _CALL_LOGS.get(canon)
        return list(item[1]) if item else []


def _put_call_meta(call_id: str, meta: dict[str, Any]) -> None:
    canon = _resolve_sid(call_id)
    if not canon:
        return
    now = time.time()
    with _LOCK:
        _prune(_CALL_META, now)
        prev = dict(_CALL_META.get(canon, (0.0, {}))[1])
        prev.update(meta)
        prev.setdefault("trace_id", _new_trace_id())
        prev.setdefault("started_ts", round(now, 1))
        _CALL_META[canon] = (now + _TTL_SEC * 5, prev)


def _get_call_meta(call_id: str) -> dict[str, Any]:
    canon = _resolve_sid(call_id)
    if not canon:
        return {}
    now = time.time()
    with _LOCK:
        _prune(_CALL_META, now)
        item = _CALL_META.get(canon)
        return dict(item[1]) if item else {}


def _get_inbound_profile() -> dict[str, Any]:
    with _LOCK:
        return dict(_INBOUND_PROFILE)


def _set_inbound_profile(profile: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        _INBOUND_PROFILE.clear()
        _INBOUND_PROFILE.update(profile)
        return dict(_INBOUND_PROFILE)


def _effective_ctx(call_token: str | None, *, refresh: bool = False) -> dict[str, Any]:
    """Return call_token context if present, otherwise active inbound profile."""
    ctx = _get_ctx(call_token, refresh=refresh)
    if ctx:
        return ctx
    return _get_inbound_profile()


def _est_cost_inr_per_1k(model_key: str, prompt_tokens: int, out_tokens: int) -> float:
    rates = _MODEL_PRICING_USD_PER_M.get(model_key, _MODEL_PRICING_USD_PER_M["gemini-flash"])
    usd = (prompt_tokens * rates["in"] + out_tokens * rates["out"]) / 1_000_000.0
    return round(usd * 1000.0 * _INR_PER_USD, 2)


def _percentile(vals: list[float], pct: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(pct * len(s)) - 1))
    return round(float(s[idx]), 2)


def _summarize_call(
    turns: list[dict[str, Any]], meta: dict[str, Any], outcomes_count: int = 0
) -> dict[str, Any]:
    ttfa_all = [float((t.get("latency") or {}).get("ttfa_ms") or 0.0) for t in turns if (t.get("latency") or {}).get("ttfa_ms")]
    ttfa_stream = [
        float((t.get("latency") or {}).get("ttfa_ms") or 0.0)
        for t in turns
        if t.get("engine") == "stream" and (t.get("latency") or {}).get("ttfa_ms")
    ]
    ttfa_cascaded_stream = [
        float((t.get("latency") or {}).get("ttfa_ms") or 0.0)
        for t in turns
        if t.get("engine") == "cascaded_stream" and (t.get("latency") or {}).get("ttfa_ms")
    ]
    ttfa_gather = [
        float((t.get("latency") or {}).get("ttfa_ms") or 0.0)
        for t in turns
        if t.get("engine") == "gather" and (t.get("latency") or {}).get("ttfa_ms")
    ]
    toks = [int((t.get("meta") or {}).get("prompt_tokens") or 0) for t in turns if (t.get("meta") or {}).get("prompt_tokens")]
    costs = [float((t.get("meta") or {}).get("cost_inr_per_1k") or 0.0) for t in turns if (t.get("meta") or {}).get("cost_inr_per_1k") is not None]
    total_tools = sum(len(t.get("tools") or []) for t in turns)

    llm_cost_inr = round(
        sum(float((t.get("meta") or {}).get("cost_inr_per_1k") or 0.0) / 1000.0 for t in turns), 4
    )
    ts_vals = [float(t.get("ts") or 0.0) for t in turns if t.get("ts")]
    start_ts = float(meta.get("started_ts") or (min(ts_vals) if ts_vals else 0.0))
    end_ts = max(ts_vals) if ts_vals else start_ts
    span_sec = max(0.0, end_ts - start_ts) if turns else 0.0
    lat_sec = sum(float((t.get("latency") or {}).get("total_ms") or 0.0) for t in turns) / 1000.0
    duration_sec = round(max(span_sec, lat_sec), 1) if turns else 0.0
    telecom_cost_inr = round((duration_sec / 60.0) * 0.45, 4)
    total_cost_inr = round(llm_cost_inr + telecom_cost_inr, 4)
    cost_per_outcome_inr = round(total_cost_inr / outcomes_count, 4) if outcomes_count > 0 else None

    return {
        "turn_count": len(turns),
        "p50_ttfa_ms": _percentile(ttfa_all, 0.50),
        "p95_ttfa_ms": _percentile(ttfa_all, 0.95),
        "stream_p50_ttfa_ms": _percentile(ttfa_stream, 0.50) if ttfa_stream else None,
        "cascaded_stream_p50_ttfa_ms": _percentile(ttfa_cascaded_stream, 0.50) if ttfa_cascaded_stream else None,
        "gather_p50_ttfa_ms": _percentile(ttfa_gather, 0.50) if ttfa_gather else None,
        "avg_prompt_tokens": round(sum(toks) / len(toks), 1) if toks else 0.0,
        "avg_cost_inr_per_1k": round(sum(costs) / len(costs), 2) if costs else 0.0,
        "llm_cost_inr": llm_cost_inr,
        "call_duration_sec": duration_sec,
        "telecom_cost_inr": telecom_cost_inr,
        "total_cost_inr": total_cost_inr,
        "completed_outcomes": outcomes_count,
        "cost_per_outcome_inr": cost_per_outcome_inr,
        "total_tools": total_tools,
        "dial_ms": meta.get("dial_ms"),
    }


def _public_base(request: Request) -> str:
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
        or "localhost"
    ).split(",")[0].strip()
    fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if fwd_proto in ("https", "http"):
        proto = fwd_proto
    else:
        proto = "http" if host.startswith(("localhost", "127.0.0.1")) else "https"
    if not host.startswith(("localhost", "127.0.0.1")) and proto == "http":
        proto = "https"
    return f"{proto}://{host}".rstrip("/")


def _mask_phone(num: str) -> str:
    s = (num or "").strip()
    if not s:
        return ""
    if len(s) <= 6:
        return "*" * len(s)
    return s[:4] + ("*" * (len(s) - 7)) + s[-3:]


def _vobiz_creds(request: Request | None = None) -> tuple[str, str, str]:
    hdrs = request.headers if request is not None else {}
    aid = (hdrs.get("x-vobiz-auth-id") or os.getenv("VOBIZ_AUTH_ID") or "").strip()
    tok = (hdrs.get("x-vobiz-auth-token") or os.getenv("VOBIZ_AUTH_TOKEN") or "").strip()
    frm = (hdrs.get("x-vobiz-from") or os.getenv("VOBIZ_PHONE_NUMBER") or "").strip()
    return aid, tok, frm


_INBOUND_KEY_ENV = {
    "gemini": ("INBOUND_GEMINI_API_KEY", "GEMINI_API_KEY"),
    "elevenlabs": ("INBOUND_ELEVENLABS_API_KEY", "ELEVENLABS_API_KEY"),
    "deepgram": ("INBOUND_DEEPGRAM_API_KEY", "DEEPGRAM_API_KEY"),
    "openai": ("INBOUND_OPENAI_API_KEY", "OPENAI_API_KEY"),
    "cartesia": ("INBOUND_CARTESIA_API_KEY", "CARTESIA_API_KEY"),
}


def _telephony_env_key(prov: str) -> str:
    pair = _INBOUND_KEY_ENV.get(prov)
    if not pair:
        return ""
    return (os.getenv(pair[0]) or os.getenv(pair[1]) or "").strip()


def _resolve_inbound_engine(ctx: dict[str, Any], engine: str, call_token: str) -> str:
    """Avoid 9s Gemini ASR/TTS surprises if inbound cascaded_stream lacks ElevenLabs/Deepgram."""
    if engine != "cascaded_stream" or call_token:
        return engine
    has_el = bool((ctx.get("elevenlabs_key") or "").strip() or _telephony_env_key("elevenlabs"))
    has_dg = bool((ctx.get("deepgram_key") or "").strip() or _telephony_env_key("deepgram"))
    has_gm = bool((ctx.get("gemini_key") or "").strip() or _telephony_env_key("gemini"))
    if not has_el and not has_dg and has_gm:
        logger.warning(
            "Inbound call requested cascaded_stream without INBOUND_ELEVENLABS_API_KEY or "
            "INBOUND_DEEPGRAM_API_KEY; falling back to stream (Gemini Live)."
        )
        return "stream"
    return engine


def _resolve_call_keys(request: Request, ctx: dict[str, Any]) -> dict[str, str]:
    keys: dict[str, str] = {}
    map_ctx = {
        "gemini": "gemini_key",
        "elevenlabs": "elevenlabs_key",
        "openai": "openai_key",
        "deepgram": "deepgram_key",
        "cartesia": "cartesia_key",
    }
    map_hdr = {
        "gemini": "x-gemini-key",
        "elevenlabs": "x-elevenlabs-key",
        "openai": "x-openai-key",
        "deepgram": "x-deepgram-key",
        "cartesia": "x-cartesia-key",
    }
    for prov in ("gemini", "elevenlabs", "openai", "deepgram", "cartesia"):
        val = (
            ctx.get(map_ctx[prov])
            or request.headers.get(map_hdr[prov])
            or _telephony_env_key(prov)
            or ""
        ).strip()
        if val:
            keys[prov] = val
    return keys


_GATHER_LANG_MAP = {
    "hi": "hi-IN",
    "ta": "ta-IN",
    "te": "te-IN",
    "ml": "ml-IN",
    "kn": "kn-IN",
    "en": "en-IN",
}


def _is_hinglish_ctx(ctx: dict[str, Any]) -> bool:
    preset = str(ctx.get("preset") or "").strip().lower()
    asr_lang = str(ctx.get("asr_language") or "").strip().lower()
    lang_style = str(ctx.get("lang_style") or "").strip().lower()
    prompt = str(ctx.get("system_prompt") or "").strip().lower()
    return (
        preset == "hinglish"
        or asr_lang.startswith("hi")
        or lang_style == "hinglish"
        or "hinglish" in prompt
        or "devanagari" in prompt
    )


def _gather_lang(ctx: dict[str, Any]) -> str:
    asr_lang = str(ctx.get("asr_language") or "").strip().lower()
    if asr_lang in _GATHER_LANG_MAP:
        return _GATHER_LANG_MAP[asr_lang]
    if _is_hinglish_ctx(ctx):
        return "hi-IN"
    return "en-IN"


async def _webhook_params(request: Request) -> dict[str, str]:
    out = {k: str(v) for k, v in request.query_params.items()}
    if request.method == "POST":
        ct = (request.headers.get("content-type") or "").lower()
        if "application/json" in ct:
            try:
                data = await request.json()
                if isinstance(data, dict):
                    out.update({k: str(v) for k, v in data.items() if v is not None})
            except Exception:
                pass
        else:
            try:
                form = await request.form()
                out.update({k: str(v) for k, v in form.items()})
            except Exception:
                pass
    return out


async def _play_or_speak_with_meta(
    text: str,
    *,
    base_url: str,
    keys: dict[str, str],
    ctx: dict[str, Any],
    gather_lang: str,
) -> tuple[str, str, float]:
    preferred = str(ctx.get("tts_provider") or "elevenlabs").lower()
    order = [preferred] + [p for p in ("elevenlabs", "deepgram", "cartesia", "gemini", "openai") if p != preferred]
    lang_hint = "hi" if gather_lang == "hi-IN" else "en"
    for prov in order:
        key = keys.get(prov)
        if not key:
            continue
        voice = ctx.get("voice") if prov == preferred else None
        try:
            res = await asyncio.to_thread(
                tts_service.synthesize,
                text,
                provider=prov,
                voice=voice,
                api_key=key,
                language=lang_hint,
            )
            if res.get("audio") and res.get("media_type") == "audio/mpeg":
                clip_id = _put_clip(res["audio"])
                play_url = _xml_esc(f"{base_url}/telephony/audio/{clip_id}.mp3")
                return f"<Play>{play_url}</Play>", prov, float(res.get("tts_ms") or 0.0)
        except Exception:
            continue
    return f'<Speak voice="WOMAN" language="en-IN">{_xml_esc(text)}</Speak>', "vobiz_speak", 0.0


async def _play_or_speak_xml(
    text: str,
    *,
    base_url: str,
    keys: dict[str, str],
    ctx: dict[str, Any],
    gather_lang: str,
) -> str:
    xml, _, _ = await _play_or_speak_with_meta(
        text, base_url=base_url, keys=keys, ctx=ctx, gather_lang=gather_lang
    )
    return xml


def _gather_xml(inner_xml: str, gather_url: str, gather_lang: str) -> str:
    fallback = "I did not catch that. Thank you for calling Justdial Voice AI. Goodbye."
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather action="{_xml_esc(gather_url)}" method="POST" inputType="speech" '
        f'speechModel="default" language="{_xml_esc(gather_lang)}" '
        f'executionTimeout="30" speechEndTimeout="auto">'
        f"{inner_xml}"
        "</Gather>"
        f'<Speak voice="WOMAN" language="en-IN">{_xml_esc(fallback)}</Speak>'
        "</Response>"
    )


def _snag_xml(gather_url: str, gather_lang: str, msg: str = "Sorry, I hit a quick snag. Please repeat that.") -> Response:
    return _xml_resp(
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather action="{_xml_esc(gather_url)}" method="POST" inputType="speech" '
        f'speechModel="default" language="{_xml_esc(gather_lang)}" '
        f'executionTimeout="30" speechEndTimeout="auto">'
        f'<Speak voice="WOMAN" language="en-IN">{_xml_esc(msg)}</Speak>'
        "</Gather>"
        "</Response>"
    )


def _build_gather_url(base_url: str, call_token: str) -> str:
    if not call_token:
        return f"{base_url}/telephony/gather"
    return f"{base_url}/telephony/gather?{urlencode({'call_token': call_token})}"


def _build_poll_url(base_url: str, turn_id: str, call_token: str, attempt: int) -> str:
    params: dict[str, Any] = {"turn_id": turn_id, "attempt": attempt}
    if call_token:
        params["call_token"] = call_token
    return f"{base_url}/telephony/poll?{urlencode(params)}"


def _poll_xml(poll_url: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        '<Wait length="1"/>'
        f'<Redirect method="POST">{_xml_esc(poll_url)}</Redirect>'
        "</Response>"
    )


def _put_turn(turn_id: str, data: dict[str, Any]) -> None:
    now = time.time()
    with _LOCK:
        _prune(_TURN_STATES, now)
        _TURN_STATES[turn_id] = (now + _TTL_SEC, dict(data))


def _get_turn(turn_id: str) -> dict[str, Any] | None:
    if not turn_id:
        return None
    now = time.time()
    with _LOCK:
        _prune(_TURN_STATES, now)
        item = _TURN_STATES.get(turn_id)
        return dict(item[1]) if item else None


def _xml_resp(xml_body: str) -> Response:
    return Response(content=xml_body, media_type="application/xml")


def _stream_xml(ws_url: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Stream bidirectional="true" keepCallAlive="true" contentType="audio/x-l16;rate=16000">'
        f"{_xml_esc(ws_url)}"
        "</Stream>"
        "</Response>"
    )


def _ws_stream_url(base_url: str, call_token: str) -> str:
    if base_url.startswith("https://"):
        ws_base = "wss://" + base_url[len("https://"):]
    elif base_url.startswith("http://"):
        ws_base = "ws://" + base_url[len("http://"):]
    else:
        ws_base = base_url
    if call_token:
        return f"{ws_base}/ws/vobiz?{urlencode({'call_token': call_token})}"
    return f"{ws_base}/ws/vobiz"


@router.get("/status")
def telephony_status(request: Request) -> dict[str, Any]:
    aid, tok, frm = _vobiz_creds(request)
    inbound = _get_inbound_profile()
    return {
        "provider": "vobiz",
        "configured": bool(aid and tok and frm),
        "mode": _normalize_engine(inbound.get("engine")) if inbound else vobiz_mode(),
        "default_mode": vobiz_mode(),
        "inbound_profile": inbound or None,
        "phone_number": frm,
        "phone_number_masked": _mask_phone(frm),
        "gemini_env_ready": bool(_telephony_env_key("gemini")),
        "demo_pin": (os.getenv("PHONE_DEMO_PIN", "1234") or "1234").strip(),
    }


@router.api_route("/audio/{clip_id}.mp3", methods=["GET", "HEAD"])
def telephony_audio(clip_id: str, request: Request) -> Response:
    clip = _get_clip(clip_id)
    if not clip:
        return Response(content="Audio clip expired or not found.", status_code=404, media_type="text/plain")
    hdrs = {"Content-Length": str(len(clip))}
    if request.method == "HEAD":
        return Response(content=b"", media_type="audio/mpeg", headers=hdrs)
    return Response(content=clip, media_type="audio/mpeg", headers=hdrs)


@router.api_route("/answer", methods=["GET", "POST"])
async def telephony_answer(request: Request) -> Response:
    base_url = _public_base(request)
    call_token = ""
    gather_lang = "en-IN"
    try:
        params = await _webhook_params(request)
        call_token = params.get("call_token") or ""
        call_uuid = params.get("CallUUID") or params.get("ALegUUID") or params.get("RequestUUID") or ""
        req_uuid = params.get("RequestUUID") or ""
        if call_uuid and req_uuid:
            _alias_sid(req_uuid, call_uuid)
            _alias_sid(call_uuid, call_uuid)
        if not call_token:
            call_token = _token_for_call_id(call_uuid) or _token_for_call_id(req_uuid) or ""
        if call_token:
            if call_uuid:
                _bind_call_id(call_uuid, call_token)
            if req_uuid:
                _bind_call_id(req_uuid, call_token)

        ctx = _effective_ctx(call_token, refresh=True)
        canon_sid = _resolve_sid(call_uuid or req_uuid) or call_uuid or req_uuid
        engine = _resolve_inbound_engine(ctx, _normalize_engine(ctx.get("engine")), call_token)
        if canon_sid:
            _put_call_meta(canon_sid, {
                "engine": engine,
                "preset": str(ctx.get("preset") or "msme"),
                "model_key": str(ctx.get("model_key") or ("gemini-3.8-live" if engine == "stream" else "gemini-flash")),
                "tts_provider": str(ctx.get("tts_provider") or ("gemini-live" if engine == "stream" else "elevenlabs")),
                "voice": ctx.get("live_voice") if engine == "stream" else (ctx.get("voice") or "Sarah"),
                "knowledge": str(ctx.get("knowledge") or "rag"),
                "tools_enabled": bool(ctx.get("tools_enabled", True)),
            })

        if engine in ("stream", "cascaded_stream"):
            ws_url = _ws_stream_url(base_url, call_token)
            return _xml_resp(_stream_xml(ws_url))

        keys = _resolve_call_keys(request, ctx)
        gather_lang = _gather_lang(ctx)
        preset = str(ctx.get("preset") or "msme").lower()

        if _is_hinglish_ctx(ctx) or gather_lang == "hi-IN":
            greeting = (
                "नमस्ते! Justdial Voice AI में आपका स्वागत है। "
                "आप Justdial packages, KYC support, या verified local quotes के बारे में पूछ सकते हैं।"
            )
        else:
            greeting = (
                "Namaste! Welcome to Justdial Voice AI. "
                "Ask me about Justdial packages, KYC support, or local quotes."
            )

        inner = await _play_or_speak_xml(
            greeting, base_url=base_url, keys=keys, ctx=ctx, gather_lang=gather_lang
        )
        return _xml_resp(_gather_xml(inner, _build_gather_url(base_url, call_token), gather_lang))
    except Exception:
        logger.exception("Unhandled error in /telephony/answer")
        return _snag_xml(_build_gather_url(base_url, call_token), gather_lang)


async def _process_gather_turn(
    turn_id: str,
    canon_sid: str,
    speech: str,
    req: ChatRequest,
    base_url: str,
    keys: dict[str, str],
    ctx: dict[str, Any],
    gather_lang: str,
    t_start: float | None = None,
) -> None:
    session_id = req.session_id
    turn_trace_id = req.trace_id or _new_trace_id()
    t0 = t_start if t_start is not None else time.perf_counter()
    try:
        async def _work() -> tuple[dict[str, Any], str, str, float]:
            res = await run_batch(req)
            txt = (res.get("text") or "").strip()
            err_msg = res.get("error")
            if not txt:
                txt = f"Sorry, I ran into an issue: {err_msg}" if err_msg else "Sorry, could you repeat your question?"
            inner_xml, tts_used, synth_ms = await _play_or_speak_with_meta(
                txt, base_url=base_url, keys=keys, ctx=ctx, gather_lang=gather_lang
            )
            return {**res, "_reply_text": txt}, inner_xml, tts_used, synth_ms

        result, inner, tts_used, synth_ms = await asyncio.wait_for(_work(), timeout=_GATHER_TIMEOUT_SEC)
        reply_text = result["_reply_text"]
        err = result.get("error")
        meta = result.get("meta") or {}
        lat = result.get("latency") or {}
        tool_names = [t.get("name", "") for t in meta.get("tool_calls") or []]
        rag_ms = round(float(lat.get("rag_ms") or 0.0), 2)
        llm_ms = round(float(lat.get("llm_total_ms") or lat.get("llm_ttft_ms") or 0.0), 2)
        tool_ms = round(float(lat.get("tool_ms") or 0.0), 2)
        tts_ms = round(float(synth_ms or 0.0), 2)
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ttfa_ms = round(rag_ms + llm_ms + tool_ms + tts_ms, 2) or total_ms
        prompt_tok = int(meta.get("prompt_tokens") or 0)
        out_tok = max(1, round(len(reply_text) / 4)) if reply_text else 0
        _append_call_log(canon_sid, {
            "ts": round(time.time(), 1),
            "trace_id": meta.get("trace_id") or turn_trace_id,
            "engine": "gather",
            "speech": speech,
            "reply": reply_text,
            "tools": tool_names,
            "verified": jd_ops_store.is_phone_verified(session_id),
            "error": err,
            "latency": {
                "rag_ms": rag_ms,
                "llm_ms": llm_ms,
                "tool_ms": tool_ms,
                "tts_ms": tts_ms,
                "ttfa_ms": ttfa_ms,
                "total_ms": total_ms,
            },
            "meta": {
                "model_key": req.model_key,
                "tts_provider": tts_used,
                "prompt_tokens": prompt_tok,
                "out_tokens": out_tok,
                "cost_inr_per_1k": _est_cost_inr_per_1k(req.model_key, prompt_tok, out_tok),
            },
        })
        _put_turn(turn_id, {"status": "done", "inner": inner, "gather_lang": gather_lang, "end_call": ("end_call" in tool_names)})
        if "end_call" in tool_names:
            _put_call_meta(canon_sid, {"ended": True})
    except asyncio.TimeoutError:
        logger.warning("Background Vobiz turn %s timed out after %.1fs for %s", turn_id, _GATHER_TIMEOUT_SEC, canon_sid)
        _append_call_log(canon_sid, {
            "ts": round(time.time(), 1),
            "trace_id": meta.get("trace_id") or turn_trace_id,
            "engine": "gather",
            "speech": speech,
            "reply": "(timed out — asked caller to repeat)",
            "tools": [],
            "verified": jd_ops_store.is_phone_verified(session_id),
            "error": "timeout",
            "latency": {"ttfa_ms": round((time.perf_counter() - t0) * 1000.0, 2), "total_ms": round((time.perf_counter() - t0) * 1000.0, 2)},
        })
        _put_turn(turn_id, {"status": "error", "gather_lang": gather_lang})
    except Exception:
        logger.exception("Unhandled error in background Vobiz turn %s", turn_id)
        _put_turn(turn_id, {"status": "error", "gather_lang": gather_lang})


@router.api_route("/gather", methods=["GET", "POST"])
async def telephony_gather(request: Request) -> Response:
    t0 = time.perf_counter()
    base_url = _public_base(request)
    call_token = ""
    gather_lang = "en-IN"
    try:
        params = await _webhook_params(request)
        raw_uuid = (params.get("CallUUID") or params.get("RequestUUID") or "demo").strip()
        req_uuid = (params.get("RequestUUID") or "").strip()
        if raw_uuid and req_uuid:
            _alias_sid(req_uuid, raw_uuid)
        canon_sid = _resolve_sid(raw_uuid) or raw_uuid

        speech = (params.get("Speech") or params.get("Digits") or "").strip()
        call_token = (
            params.get("call_token")
            or _token_for_call_id(canon_sid)
            or _token_for_call_id(req_uuid)
            or ""
        )
        if canon_sid and call_token:
            _bind_call_id(canon_sid, call_token)

        ctx = _effective_ctx(call_token, refresh=True)
        keys = _resolve_call_keys(request, ctx)
        gather_lang = _gather_lang(ctx)
        gather_url = _build_gather_url(base_url, call_token)

        if not speech:
            reprompt = "I didn't catch that, please go ahead."
            inner = await _play_or_speak_xml(
                reprompt, base_url=base_url, keys=keys, ctx=ctx, gather_lang=gather_lang
            )
            return _xml_resp(_gather_xml(inner, gather_url, gather_lang))

        preset_key = str(ctx.get("preset") or "msme").lower()
        preset = _PHONE_PRESETS.get(preset_key, _PHONE_PRESETS["msme"])
        knowledge = str(ctx.get("knowledge") or "rag").lower()
        use_rag = knowledge == "rag"
        use_context = knowledge == "ragless"
        tools_enabled = bool(ctx.get("tools_enabled", True))
        custom_tools = ctx.get("enabled_tools")
        if not tools_enabled:
            enabled_tools: list[str] | None = []
        elif isinstance(custom_tools, list):
            enabled_tools = list(custom_tools)
            if "verify_caller_pin" not in enabled_tools:
                enabled_tools.append("verify_caller_pin")
        else:
            enabled_tools = list(preset["enabled_tools"])
            if "verify_caller_pin" not in enabled_tools:
                enabled_tools.append("verify_caller_pin")

        base_prompt = (ctx.get("system_prompt") or "").strip() or preset["prompt"]
        top_k = int(ctx.get("top_k") or preset["top_k"])
        session_id = f"tel-{canon_sid}"
        req = ChatRequest(
            session_id=session_id,
            message=speech,
            model_key=str(ctx.get("model_key") or "gemini-flash"),
            mode="batch",
            system_prompt=f"{base_prompt}\n\n{_PHONE_RULES}",
            response_length=str(ctx.get("response_length") or "low"),
            verbatim_turns=6,
            use_context=use_context,
            temperature=float(ctx.get("temperature") if ctx.get("temperature") is not None else 0.3),
            keys=keys,
            tools_enabled=tools_enabled,
            enabled_tools=enabled_tools,
            use_rag=use_rag,
            top_k=max(1, min(top_k, 8)),
            rerank=False,
        )

        turn_id = secrets.token_urlsafe(12)
        _put_turn(turn_id, {"status": "pending", "gather_lang": gather_lang})
        task = asyncio.create_task(
            _process_gather_turn(turn_id, canon_sid, speech, req, base_url, keys, ctx, gather_lang, t_start=t0)
        )
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)

        return _xml_resp(_poll_xml(_build_poll_url(base_url, turn_id, call_token, 1)))
    except Exception:
        logger.exception("Unhandled error in /telephony/gather")
        return _snag_xml(_build_gather_url(base_url, call_token), gather_lang)


@router.api_route("/poll", methods=["GET", "POST"])
async def telephony_poll(request: Request) -> Response:
    base_url = _public_base(request)
    call_token = ""
    gather_lang = "en-IN"
    try:
        turn_id = request.query_params.get("turn_id") or ""
        call_token = request.query_params.get("call_token") or ""
        attempt_raw = request.query_params.get("attempt") or "1"
        try:
            attempt = max(1, int(attempt_raw))
        except ValueError:
            attempt = 1

        ctx = _effective_ctx(call_token, refresh=True)
        gather_lang = _gather_lang(ctx)
        gather_url = _build_gather_url(base_url, call_token)

        turn = _get_turn(turn_id)
        if not turn or turn.get("status") == "error":
            return _snag_xml(gather_url, gather_lang)

        turn_lang = str(turn.get("gather_lang") or gather_lang)
        if turn.get("status") == "done":
            if turn.get("end_call"):
                return _xml_resp(f'<?xml version="1.0" encoding="UTF-8"?><Response>{turn["inner"]}<Hangup/></Response>')
            return _xml_resp(_gather_xml(turn["inner"], gather_url, turn_lang))

        if attempt >= _MAX_POLL_ATTEMPTS:
            return _snag_xml(gather_url, turn_lang, "Sorry, that took too long. Please try asking again.")

        return _xml_resp(_poll_xml(_build_poll_url(base_url, turn_id, call_token, attempt + 1)))
    except Exception:
        logger.exception("Unhandled error in /telephony/poll")
        return _snag_xml(_build_gather_url(base_url, call_token), gather_lang)


class InboundConfigBody(BaseModel):
    engine: str | None = None
    preset: str = "msme"
    lang_style: str | None = None
    knowledge: str = "rag"
    model_key: str = "gemini-flash"
    voice: str | None = None
    live_voice: str | None = None
    asr_provider: str = "elevenlabs"
    tts_provider: str = "elevenlabs"
    asr_language: str | None = None
    endpoint_ms: int = 550
    barge_in: str = "medium"
    tools_enabled: bool = True
    enabled_tools: list[str] | None = None
    system_prompt: str | None = None
    top_k: int | None = None
    response_length: str = "low"
    temperature: float = 0.3


class CallBody(InboundConfigBody):
    to_number: str = Field(min_length=7, max_length=24)


def _ctx_from_body(body: InboundConfigBody, request: Request | None = None) -> dict[str, Any]:
    preset_key = body.preset if body.preset in _PHONE_PRESETS else "msme"
    preset = _PHONE_PRESETS[preset_key]
    engine = _normalize_engine(body.engine)
    hdrs = request.headers if request is not None else {}
    return {
        "gemini_key": (hdrs.get("x-gemini-key") or "").strip(),
        "elevenlabs_key": (hdrs.get("x-elevenlabs-key") or "").strip(),
        "openai_key": (hdrs.get("x-openai-key") or "").strip(),
        "deepgram_key": (hdrs.get("x-deepgram-key") or "").strip(),
        "cartesia_key": (hdrs.get("x-cartesia-key") or "").strip(),
        "engine": engine,
        "preset": preset_key,
        "lang_style": (body.lang_style or "").strip().lower() or None,
        "knowledge": body.knowledge,
        "model_key": body.model_key,
        "voice": body.voice or preset["voice"],
        "live_voice": body.live_voice or (body.voice if engine == "stream" else None) or "Aoede",
        "asr_provider": body.asr_provider or "elevenlabs",
        "tts_provider": body.tts_provider or "elevenlabs",
        "asr_language": body.asr_language or preset["asr_language"],
        "endpoint_ms": max(250, min(int(body.endpoint_ms or 550), 2000)),
        "barge_in": body.barge_in or "medium",
        "tools_enabled": bool(body.tools_enabled),
        "enabled_tools": list(body.enabled_tools) if isinstance(body.enabled_tools, list) else None,
        "system_prompt": (body.system_prompt or "").strip() or None,
        "top_k": body.top_k,
        "response_length": body.response_length or "low",
        "temperature": body.temperature,
    }


def _check_inbound_admin(request: Request) -> JSONResponse | None:
    expected = (os.getenv("INBOUND_ADMIN_KEY") or os.getenv("VOBIZ_AUTH_TOKEN") or "").strip()
    if not expected:
        return None
    provided = (
        request.headers.get("x-inbound-admin-key")
        or request.headers.get("x-vobiz-auth-token")
        or ""
    ).strip()
    if not provided or not hmac.compare_digest(provided, expected):
        return JSONResponse(
            status_code=403,
            content={
                "error": (
                    "Inbound admin key (or Vobiz Auth Token) required in API keys "
                    "to modify live inbound hotline settings."
                )
            },
        )
    return None


@router.get("/inbound_config")
def get_inbound_config() -> dict[str, Any]:
    prof = _get_inbound_profile()
    return {"active": bool(prof), "default_mode": vobiz_mode(), "profile": prof or None}


@router.post("/inbound_config")
def set_inbound_config(body: InboundConfigBody, request: Request):
    denied = _check_inbound_admin(request)
    if denied is not None:
        return denied
    # Never store client API keys globally; inbound calls use server env keys with active persona/engine config.
    cfg = _ctx_from_body(body, None)
    for k in ("gemini_key", "elevenlabs_key", "openai_key", "deepgram_key", "cartesia_key"):
        cfg.pop(k, None)
    saved = _set_inbound_profile(cfg)
    return {"active": True, "profile": saved}


@router.delete("/inbound_config")
def clear_inbound_config(request: Request):
    denied = _check_inbound_admin(request)
    if denied is not None:
        return denied
    _set_inbound_profile({})
    return {"active": False, "default_mode": vobiz_mode()}


@router.post("/call")
async def telephony_call(body: CallBody, request: Request):
    aid, tok, frm = _vobiz_creds(request)
    if not (aid and tok and frm):
        return JSONResponse(
            status_code=400,
            content={"error": "Vobiz is not configured. Set VOBIZ_* env vars or add Vobiz credentials in API keys."},
        )

    to_num = re.sub(r"[\s()-]+", "", body.to_number.strip())
    if not _E164_RE.match(to_num):
        return JSONResponse(
            status_code=400,
            content={"error": "Invalid phone number. Use E.164 format, e.g. +919876543210."},
        )

    ctx = _ctx_from_body(body, request)
    ctx["vobiz_auth_id"] = aid
    ctx["vobiz_auth_token"] = tok
    engine = ctx["engine"]
    call_token = secrets.token_urlsafe(16)
    _put_ctx(call_token, ctx)

    answer_url = f"{_public_base(request)}/telephony/answer?{urlencode({'call_token': call_token})}"
    vobiz_url = f"https://api.vobiz.ai/api/v1/Account/{aid}/Call/"
    client = _HTTP.get()
    t_dial = time.perf_counter()
    try:
        r = await client.post(
            vobiz_url,
            headers={
                "X-Auth-ID": aid,
                "X-Auth-Token": tok,
                "Content-Type": "application/json",
            },
            json={
                "from": frm,
                "to": to_num,
                "answer_url": answer_url,
                "answer_method": "POST",
            },
        )
    except httpx.HTTPError as e:
        return JSONResponse(status_code=502, content={"error": f"Vobiz request failed: {e}"})
    dial_ms = round((time.perf_counter() - t_dial) * 1000.0, 2)

    if r.status_code >= 400:
        try:
            err_json = r.json()
            msg = err_json.get("error") or err_json.get("message") or r.text[:300]
        except Exception:
            msg = r.text[:300]
        return JSONResponse(status_code=400, content={"error": f"Vobiz error {r.status_code}: {msg}"})

    data = r.json()
    call_id = str(data.get("request_uuid") or data.get("call_uuid") or data.get("api_id") or "")
    status = str(data.get("message") or "queued")
    if call_id:
        _bind_call_id(call_id, call_token)
        _put_call_meta(call_id, {
            "engine": engine,
            "preset": ctx["preset"],
            "model_key": ctx["model_key"],
            "tts_provider": ctx["tts_provider"],
            "voice": ctx["live_voice"] if engine == "stream" else ctx["voice"],
            "knowledge": ctx["knowledge"],
            "tools_enabled": ctx["tools_enabled"],
            "dial_ms": dial_ms,
        })
    return {
        "call_sid": call_id,
        "status": status,
        "to": to_num,
        "provider": "vobiz",
        "mode": engine,
        "dial_ms": dial_ms,
    }


async def _hangup_vobiz_call(canon_sid: str, aid: str = "", tok: str = "") -> None:
    canon = _resolve_sid(canon_sid) or canon_sid
    if canon:
        _put_call_meta(canon, {"ended": True})
    auth_id = (aid or os.getenv("VOBIZ_AUTH_ID") or "").strip()
    auth_tok = (tok or os.getenv("VOBIZ_AUTH_TOKEN") or "").strip()
    if not (auth_id and auth_tok and canon):
        return
    try:
        client = _HTTP.get()
        await client.delete(
            f"https://api.vobiz.ai/api/v1/Account/{auth_id}/Call/{canon}/",
            headers={"X-Auth-ID": auth_id, "X-Auth-Token": auth_tok},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Vobiz hangup DELETE failed for %s: %s", canon, exc)


@router.get("/call_log")
def telephony_call_log(call_sid: str) -> dict[str, Any]:
    raw_sid = (call_sid or "").strip()
    canon_sid = _resolve_sid(raw_sid) or raw_sid
    session_id = f"tel-{canon_sid}" if canon_sid else ""
    turns = _get_call_log(canon_sid) if canon_sid else []
    meta = _get_call_meta(canon_sid) if canon_sid else {}
    items = cart_store.get(session_id) if session_id else []
    leads = jd_ops_store.get_leads(session_id) if session_id else []
    tickets = jd_ops_store.get_tickets(session_id) if session_id else []
    confirmed_orders = cart_store.completed_orders(session_id) if session_id else 0
    outcomes = len(leads) + len(tickets) + confirmed_orders
    call_trace_id = meta.get("trace_id") or (turns[0].get("trace_id") if turns else None)
    return {
        "call_sid": canon_sid,
        "session_id": session_id,
        "trace_id": call_trace_id,
        "ended": bool(meta.get("ended", False)),
        "verified": jd_ops_store.is_phone_verified(session_id) if session_id else False,
        "config": meta,
        "summary": _summarize_call(turns, meta, outcomes_count=outcomes),
        "turns": turns,
        "cart": {
            "items": items,
            "monthly_total": sum(i["price_monthly"] * i["seats"] for i in items),
            "count": sum(i["seats"] for i in items),
            "completed_orders": confirmed_orders,
        },
        "ops": {
            "leads": leads,
            "tickets": tickets,
            "lead_count": len(leads),
            "ticket_count": len(tickets),
        },
    }


class VobizStreamRelay:
    """Bidirectional WebSocket relay between Vobiz <Stream> (16k/24k PCM16) and Gemini Live."""

    def __init__(self, vobiz_ws: WebSocket, connect_fn: Callable | None = None) -> None:
        self.vobiz_ws = vobiz_ws
        self.connect_fn = connect_fn or websockets.connect

    async def run(self) -> None:
        await self.vobiz_ws.accept()
        call_token = str(self.vobiz_ws.query_params.get("call_token") or "").strip()

        start_msg: dict[str, Any] | None = None
        while start_msg is None:
            try:
                raw = await asyncio.wait_for(self.vobiz_ws.receive_text(), timeout=15.0)
                msg = json.loads(raw)
            except Exception:
                return
            if isinstance(msg, dict) and msg.get("event") == "start":
                start_msg = msg
                break
            if isinstance(msg, dict) and msg.get("event") == "stop":
                return

        start_obj = start_msg.get("start") or {}
        custom = start_obj.get("customParameters") or {}
        if not call_token and isinstance(custom, dict):
            call_token = str(custom.get("call_token") or "").strip()

        raw_call_id = str(
            start_obj.get("callId")
            or start_obj.get("callUuid")
            or start_msg.get("callId")
            or secrets.token_urlsafe(8)
        ).strip()
        stream_id = str(
            start_obj.get("streamId") or start_msg.get("streamId") or secrets.token_urlsafe(8)
        ).strip()

        if not call_token:
            call_token = _token_for_call_id(raw_call_id) or ""
        if call_token and raw_call_id:
            _bind_call_id(raw_call_id, call_token)
        canon_sid = _resolve_sid(raw_call_id) or raw_call_id
        session_id = f"tel-{canon_sid}"

        ctx = _effective_ctx(call_token, refresh=True)
        vobiz_aid = str(ctx.get("vobiz_auth_id") or "").strip()
        vobiz_tok = str(ctx.get("vobiz_auth_token") or "").strip()

        async def _hangup_this_call() -> None:
            await _hangup_vobiz_call(canon_sid, vobiz_aid, vobiz_tok)

        engine = _resolve_inbound_engine(ctx, _normalize_engine(ctx.get("engine")), call_token)
        if engine == "cascaded_stream":
            resolved_keys = {
                prov: str(ctx.get(f"{prov}_key") or _telephony_env_key(prov) or "").strip()
                for prov in ("gemini", "elevenlabs", "openai", "deepgram", "cartesia")
                if (ctx.get(f"{prov}_key") or _telephony_env_key(prov) or "").strip()
            }
            try:
                await CascadedStreamSession(
                    vobiz_ws=self.vobiz_ws,
                    stream_id=stream_id,
                    canon_sid=canon_sid,
                    session_id=session_id,
                    ctx=ctx,
                    keys=resolved_keys,
                    presets=_PHONE_PRESETS,
                    phone_rules=_PHONE_RULES,
                    append_log=_append_call_log,
                    put_meta=_put_call_meta,
                    est_cost_fn=_est_cost_inr_per_1k,
                    hangup_fn=_hangup_this_call,
                    play_chunk_bytes=_PLAY_AUDIO_CHUNK_BYTES,
                ).run()
            finally:
                try:
                    await self.vobiz_ws.close()
                except Exception:
                    pass
            return

        gemini_key = str(ctx.get("gemini_key") or _telephony_env_key("gemini") or "").strip()
        openai_key = str(ctx.get("openai_key") or _telephony_env_key("openai") or "").strip()
        if not gemini_key:
            _append_call_log(canon_sid, {
                "ts": round(time.time(), 1),
                "engine": "stream",
                "speech": "(stream start)",
                "reply": "Missing Gemini API key for Vobiz stream.",
                "tools": [],
                "verified": False,
                "error": "Missing Gemini API key.",
            })
            try:
                await self.vobiz_ws.close(code=4001)
            except Exception:
                pass
            return

        preset_key = str(ctx.get("preset") or "msme").lower()
        preset = _PHONE_PRESETS.get(preset_key, _PHONE_PRESETS["msme"])
        tools_enabled = bool(ctx.get("tools_enabled", True))
        custom_tools = ctx.get("enabled_tools")
        enabled_tools = None
        if not tools_enabled:
            enabled_tools = []
        elif isinstance(custom_tools, list):
            enabled_tools = list(custom_tools)
            if "verify_caller_pin" not in enabled_tools:
                enabled_tools.append("verify_caller_pin")
        base_prompt = (ctx.get("system_prompt") or "").strip() or preset["prompt"]
        top_k = max(1, min(int(ctx.get("top_k") or preset["top_k"]), 8))
        live_voice = str(ctx.get("live_voice") or ctx.get("voice") or "Aoede")
        start_cfg = {
            "knowledge": str(ctx.get("knowledge") or "rag").lower(),
            "top_k": top_k,
            "tools_enabled": tools_enabled,
            "enabled_tools": enabled_tools,
            "system_prompt": f"{base_prompt}\n\n{_PHONE_RULES}",
            "voice": live_voice,
            "openai_key": openai_key,
        }
        _put_call_meta(canon_sid, {
            "engine": "stream",
            "preset": preset_key,
            "model_key": "gemini-3.8-live",
            "tts_provider": "gemini-live",
            "voice": live_voice,
            "knowledge": start_cfg["knowledge"],
            "tools_enabled": tools_enabled,
        })
        setup_payload = gemini_live.build_setup_payload(start_cfg)
        url = f"{gemini_live._GEMINI_WS_BASE}?key={gemini_key}"
        turn_clock = {"speech_ts": 0.0, "model_speaking": False}

        try:
            async with self.connect_fn(
                url, open_timeout=15, ping_interval=20, ping_timeout=20
            ) as gemini_ws:
                await gemini_ws.send(json.dumps(setup_payload))
                raw_setup = await asyncio.wait_for(gemini_ws.recv(), timeout=15)
                setup_ack = json.loads(raw_setup)
                if "error" in setup_ack:
                    err_msg = (setup_ack["error"] or {}).get("message") or str(setup_ack["error"])
                    _append_call_log(canon_sid, {
                        "ts": round(time.time(), 1),
                        "engine": "stream",
                        "speech": "(stream setup)",
                        "reply": "",
                        "tools": [],
                        "verified": False,
                        "error": err_msg,
                    })
                    return

                t_up = asyncio.create_task(self._vobiz_to_gemini(gemini_ws, turn_clock))
                t_dn = asyncio.create_task(
                    self._gemini_to_vobiz(
                        gemini_ws, stream_id, canon_sid, session_id, gemini_key, start_cfg, turn_clock,
                        hangup_fn=_hangup_this_call,
                    )
                )
                done, pending = await asyncio.wait({t_up, t_dn}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    exc = task.exception()
                    if exc and not isinstance(exc, asyncio.CancelledError):
                        raise exc
        except Exception as e:
            logger.exception("VobizStreamRelay error for %s", canon_sid)
            _append_call_log(canon_sid, {
                "ts": round(time.time(), 1),
                "speech": "(stream error)",
                "reply": "",
                "tools": [],
                "verified": jd_ops_store.is_phone_verified(session_id),
                "error": str(e),
            })
        finally:
            try:
                await self.vobiz_ws.close()
            except Exception:
                pass

    async def _vobiz_to_gemini(self, gemini_ws: Any, turn_clock: dict[str, Any]) -> None:
        while True:
            msg_ws = await self.vobiz_ws.receive()
            if msg_ws.get("type") == "websocket.disconnect":
                return
            txt = msg_ws.get("text")
            if not txt:
                continue
            try:
                ev = json.loads(txt)
            except (json.JSONDecodeError, TypeError):
                continue
            ev_type = ev.get("event")
            if ev_type == "media":
                payload = (ev.get("media") or {}).get("payload") or ""
                if not payload:
                    continue
                try:
                    raw_pcm = base64.b64decode(payload)
                except Exception:
                    continue
                if not raw_pcm:
                    continue
                if not turn_clock.get("model_speaking"):
                    if _pcm_rms(raw_pcm) > 400:
                        turn_clock["speech_ts"] = time.perf_counter()
                clean_b64 = base64.b64encode(raw_pcm).decode("ascii")
                await gemini_ws.send(json.dumps({
                    "realtimeInput": {
                        "audio": {"mimeType": "audio/pcm;rate=16000", "data": clean_b64}
                    }
                }))
            elif ev_type == "stop":
                return

    async def _gemini_to_vobiz(
        self,
        gemini_ws: Any,
        stream_id: str,
        canon_sid: str,
        session_id: str,
        gemini_key: str,
        start_cfg: dict[str, Any],
        turn_clock: dict[str, Any],
        hangup_fn: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        awaiting_tool_audio = False
        end_requested = False
        play_until = 0.0
        in_buf: list[str] = []
        out_buf: list[str] = []
        turn_tools: list[str] = []
        tool_ms_acc = 0.0
        first_audio_ts = 0.0
        audio_chunks = 0

        def _flush_turn(err_text: str | None = None) -> None:
            nonlocal tool_ms_acc, first_audio_ts, audio_chunks
            speech_txt = "".join(in_buf).strip()
            reply_txt = "".join(out_buf).strip()
            if speech_txt or reply_txt or turn_tools or err_text:
                now_ts = time.perf_counter()
                ref_ts = float(turn_clock.get("speech_ts") or 0.0)
                span_ms = max(0.0, (first_audio_ts - ref_ts) * 1000.0) if (first_audio_ts and ref_ts) else 0.0
                tool_ms = round(tool_ms_acc, 2)
                ws_ms = round(max(0.0, span_ms - tool_ms), 2)
                buffer_ms = 50.0 if audio_chunks > 0 else 0.0
                ttfa_ms = round(ws_ms + tool_ms + buffer_ms, 2)
                total_ms = round(max(0.0, (now_ts - ref_ts) * 1000.0), 2) if ref_ts else ttfa_ms
                other_ms = round(max(0.0, (span_ms + buffer_ms) - (ws_ms + tool_ms + buffer_ms)), 2)
                _append_call_log(canon_sid, {
                    "ts": round(time.time(), 1),
                    "engine": "stream",
                    "speech": speech_txt or "(voice)",
                    "reply": reply_txt,
                    "tools": list(turn_tools),
                    "verified": jd_ops_store.is_phone_verified(session_id),
                    "error": err_text,
                    "latency": {
                        "ws_ms": ws_ms,
                        "tool_ms": tool_ms,
                        "buffer_ms": buffer_ms,
                        "other_ms": other_ms,
                        "ttfa_ms": ttfa_ms,
                        "total_ms": total_ms,
                        "audio_chunks": audio_chunks,
                    },
                    "meta": {
                        "model_key": "gemini-3.8-live",
                        "tts_provider": "gemini-live",
                        "voice": start_cfg.get("voice"),
                    },
                })
            in_buf.clear()
            out_buf.clear()
            turn_tools.clear()
            tool_ms_acc = 0.0
            first_audio_ts = 0.0
            audio_chunks = 0
            turn_clock["speech_ts"] = 0.0
            turn_clock["model_speaking"] = False

        try:
            async for raw in gemini_ws:
                try:
                    payload = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue

                if "error" in payload:
                    err = payload["error"]
                    err_msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    _flush_turn(err_msg)
                    continue

                sc = payload.get("serverContent")
                if sc:
                    if sc.get("interrupted"):
                        awaiting_tool_audio = False
                        play_until = 0.0
                        turn_clock["model_speaking"] = False
                        await self.vobiz_ws.send_json({"event": "clearAudio", "streamId": stream_id})
                    in_tr = sc.get("inputTranscription")
                    if isinstance(in_tr, dict) and in_tr.get("text"):
                        if not turn_clock.get("speech_ts"):
                            turn_clock["speech_ts"] = time.perf_counter()
                        in_buf.append(in_tr["text"])
                    out_tr = sc.get("outputTranscription")
                    if isinstance(out_tr, dict) and out_tr.get("text"):
                        awaiting_tool_audio = False
                        turn_clock["model_speaking"] = True
                        out_buf.append(out_tr["text"])
                    mt = sc.get("modelTurn") or {}
                    for part in mt.get("parts") or []:
                        inline = part.get("inlineData")
                        if inline and inline.get("data"):
                            awaiting_tool_audio = False
                            turn_clock["model_speaking"] = True
                            if not first_audio_ts:
                                first_audio_ts = time.perf_counter()
                            try:
                                pcm_out = base64.b64decode(inline["data"])
                            except Exception:
                                continue
                            play_until = max(play_until, time.perf_counter()) + (len(pcm_out) / 48000.0)
                            for i in range(0, len(pcm_out), _PLAY_AUDIO_CHUNK_BYTES):
                                chunk_b64 = base64.b64encode(
                                    pcm_out[i : i + _PLAY_AUDIO_CHUNK_BYTES]
                                ).decode("ascii")
                                audio_chunks += 1
                                await self.vobiz_ws.send_json({
                                    "event": "playAudio",
                                    "streamId": stream_id,
                                    "media": {
                                        "contentType": "audio/x-l16",
                                        "sampleRate": 24000,
                                        "payload": chunk_b64,
                                    },
                                })
                        elif part.get("text") and not part.get("thought"):
                            awaiting_tool_audio = False
                            out_buf.append(part["text"])
                    if sc.get("turnComplete") and not awaiting_tool_audio:
                        _flush_turn()
                        if end_requested:
                            if play_until > 0:
                                wait_sec = max(0.0, play_until - time.perf_counter()) + 0.35
                                if wait_sec > 0:
                                    await asyncio.sleep(min(wait_sec, 8.0))
                            if hangup_fn is not None:
                                try:
                                    await hangup_fn()
                                except Exception:
                                    logger.exception("Live stream hangup_fn failed for %s", canon_sid)
                            else:
                                _put_call_meta(canon_sid, {"ended": True})
                            return

                tc = payload.get("toolCall")
                if tc:
                    awaiting_tool_audio = True
                    fn_calls = tc.get("functionCalls") or []
                    fn_responses: list[dict[str, Any]] = []
                    for fc in fn_calls:
                        name = fc.get("name", "")
                        args = fc.get("args") or {}
                        t_tool = time.perf_counter()
                        result = await asyncio.to_thread(
                            gemini_live.dispatch_live_tool, name, args, session_id, gemini_key, start_cfg
                        )
                        tool_ms_acc += (time.perf_counter() - t_tool) * 1000.0
                        turn_tools.append(name)
                        if name == "end_call":
                            end_requested = True
                        fn_responses.append({
                            "id": fc.get("id"),
                            "name": name,
                            "response": {"result": result},
                        })
                    await gemini_ws.send(json.dumps({"toolResponse": {"functionResponses": fn_responses}}))

                if payload.get("toolCallCancellation"):
                    awaiting_tool_audio = False
                    turn_clock["model_speaking"] = False
                    await self.vobiz_ws.send_json({"event": "clearAudio", "streamId": stream_id})
        finally:
            _flush_turn()
