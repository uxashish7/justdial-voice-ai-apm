"""Twilio Limited-Trial Voice Bridge (<Gather input="speech"> + <Play>).

Supports both inbound webhook calls (GET/POST /telephony/twiml) and outbound
"Call me now" callbacks (POST /telephony/call) while maintaining Strict BYO-Key
isolation via short-lived call tokens stored only in server RAM (180s TTL).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app import config
from app.llm.orchestrator import ChatRequest, run_batch
from app.llm.providers.base import SharedAsyncClient
from app.tools import cart_store, jd_ops_store
from app.tts import service as tts_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/telephony", tags=["telephony"])

TWILIO_MODE = (os.getenv("TWILIO_MODE", "gather") or "gather").strip() or "gather"
_TTL_SEC = 900.0  # 15 minutes
_GATHER_TIMEOUT_SEC = 14.0
_MAX_POLL_ATTEMPTS = 15
_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_HTTP = SharedAsyncClient(httpx.Timeout(30.0, connect=10.0))

_LOCK = threading.Lock()
_CALL_CONTEXTS: dict[str, tuple[float, dict[str, Any]]] = {}
_CALLSID_TO_TOKEN: dict[str, tuple[float, str]] = {}
_AUDIO_CLIPS: dict[str, tuple[float, bytes]] = {}
_CALL_LOGS: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_TURN_STATES: dict[str, tuple[float, dict[str, Any]]] = {}
_BG_TASKS: set[asyncio.Task[Any]] = set()

_MSME_TOOLS = [
    "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
    "sort_products", "top_k_expensive", "remove_item", "checkout_item",
    "clear_cart", "checkout", "product_info", "qualify_and_log_lead",
]

_PHONE_PRESETS: dict[str, dict[str, Any]] = {
    "msme": {
        "top_k": 4,
        "enabled_tools": _MSME_TOOLS,
        "asr_language": "en",
        "voice": "Sarah",
        "prompt": (
            "You are Justdial's Merchant Growth Voice Advisor. Help Indian MSMEs with "
            "packages (JD Sixer Pack, Smart Assist, JD Verified), pricing, annual savings, "
            "cart actions, and lead logging."
        ),
    },
    "support": {
        "top_k": 5,
        "enabled_tools": ["create_support_ticket"],
        "asr_language": "en",
        "voice": "Sarah",
        "prompt": (
            "You are Justdial's 24/7 Phase 3 Voice Support Agent handling Instant KYC "
            "(PAN, passport, driving licence, voter ID, WhatsApp OCR), JD Verified vs JD Trust "
            "badges, and prepaid billing tickets."
        ),
    },
    "genie": {
        "top_k": 4,
        "enabled_tools": ["lookup_verified_quotes", "qualify_and_log_lead"],
        "asr_language": "en",
        "voice": "Sarah",
        "prompt": (
            "You are JD Genie, Justdial's AI voice concierge helping callers compare "
            "verified local businesses and INR quote ranges via lookup_verified_quotes."
        ),
    },
    "hinglish": {
        "top_k": 4,
        "enabled_tools": [
            "lookup_verified_quotes", "qualify_and_log_lead",
            "product_info", "savings_annual_vs_monthly",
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
    "Use retrieved Justdial RAG knowledge and read-only tools immediately. Before executing any write tool "
    "(add_to_cart, remove_item, checkout_item, checkout, clear_cart, qualify_and_log_lead, create_support_ticket), "
    "ask the caller for their 4-digit demo PIN (1234) and call verify_caller_pin first."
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


def _bind_call_sid(call_sid: str, token: str) -> None:
    if not call_sid or not token:
        return
    now = time.time()
    with _LOCK:
        _prune(_CALLSID_TO_TOKEN, now)
        _CALLSID_TO_TOKEN[call_sid] = (now + _TTL_SEC * 3, token)


def _token_for_call_sid(call_sid: str) -> str | None:
    if not call_sid:
        return None
    now = time.time()
    with _LOCK:
        _prune(_CALLSID_TO_TOKEN, now)
        item = _CALLSID_TO_TOKEN.get(call_sid)
        return item[1] if item else None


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


def _append_call_log(call_sid: str, entry: dict[str, Any]) -> None:
    if not call_sid:
        return
    now = time.time()
    with _LOCK:
        _prune(_CALL_LOGS, now)
        prev = list(_CALL_LOGS.get(call_sid, (0.0, []))[1])
        prev.append(entry)
        _CALL_LOGS[call_sid] = (now + _TTL_SEC * 5, prev)


def _get_call_log(call_sid: str) -> list[dict[str, Any]]:
    now = time.time()
    with _LOCK:
        _prune(_CALL_LOGS, now)
        item = _CALL_LOGS.get(call_sid)
        return list(item[1]) if item else []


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


def _twilio_creds(request: Request | None = None) -> tuple[str, str, str]:
    hdrs = request.headers if request is not None else {}
    sid = (hdrs.get("x-twilio-sid") or os.getenv("TWILIO_ACCOUNT_SID") or "").strip()
    tok = (hdrs.get("x-twilio-token") or os.getenv("TWILIO_AUTH_TOKEN") or "").strip()
    frm = (hdrs.get("x-twilio-from") or os.getenv("TWILIO_PHONE_NUMBER") or "").strip()
    return sid, tok, frm


def _resolve_call_keys(request: Request, ctx: dict[str, Any]) -> dict[str, str]:
    keys: dict[str, str] = {}
    map_env = {"gemini": "GEMINI_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY", "openai": "OPENAI_API_KEY"}
    map_ctx = {"gemini": "gemini_key", "elevenlabs": "elevenlabs_key", "openai": "openai_key"}
    map_hdr = {"gemini": "x-gemini-key", "elevenlabs": "x-elevenlabs-key", "openai": "x-openai-key"}
    for prov in ("gemini", "elevenlabs", "openai"):
        val = (
            ctx.get(map_ctx[prov])
            or request.headers.get(map_hdr[prov])
            or os.getenv(map_env[prov])
            or ""
        ).strip()
        if val:
            keys[prov] = val
    return keys


def _gather_lang(ctx: dict[str, Any]) -> str:
    preset = str(ctx.get("preset") or "msme").lower()
    asr_lang = str(ctx.get("asr_language") or "").lower()
    if preset == "hinglish" or asr_lang.startswith("hi"):
        return "hi-IN"
    return "en-IN"


async def _play_or_say_twiml(
    text: str,
    *,
    base_url: str,
    keys: dict[str, str],
    ctx: dict[str, Any],
    gather_lang: str,
) -> str:
    preferred = str(ctx.get("tts_provider") or "elevenlabs").lower()
    order = [preferred] + [p for p in ("elevenlabs", "gemini", "openai") if p != preferred]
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
                return f"<Play>{play_url}</Play>"
        except Exception:
            continue
    return f'<Say language="en-IN">{_xml_esc(text)}</Say>'


def _gather_xml(inner_twiml: str, gather_url: str, gather_lang: str) -> str:
    fallback = "I did not catch that. Thank you for calling Justdial Voice AI. Goodbye."
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather input="speech" action="{_xml_esc(gather_url)}" method="POST" '
        f'language="{_xml_esc(gather_lang)}" speechTimeout="auto" bargeIn="true">'
        f"{inner_twiml}"
        "</Gather>"
        f'<Say language="en-IN">{_xml_esc(fallback)}</Say>'
        "</Response>"
    )


def _snag_xml(gather_url: str, gather_lang: str, msg: str = "Sorry, I hit a quick snag. Please repeat that.") -> Response:
    return _xml_resp(
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Say language="en-IN">{_xml_esc(msg)}</Say>'
        f'<Gather input="speech" action="{_xml_esc(gather_url)}" method="POST" '
        f'language="{_xml_esc(gather_lang)}" speechTimeout="auto" bargeIn="true" />'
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
        '<Pause length="1"/>'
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


@router.get("/status")
def telephony_status(request: Request) -> dict[str, Any]:
    sid, tok, frm = _twilio_creds(request)
    return {
        "configured": bool(sid and tok and frm),
        "mode": (os.getenv("TWILIO_MODE", TWILIO_MODE) or "gather").strip(),
        "phone_number_masked": _mask_phone(frm),
        "gemini_env_ready": bool(os.getenv("GEMINI_API_KEY")),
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


@router.api_route("/twiml", methods=["GET", "POST"])
async def telephony_twiml(request: Request) -> Response:
    base_url = _public_base(request)
    call_token = ""
    gather_lang = "en-IN"
    try:
        call_token = request.query_params.get("call_token") or ""
        call_sid = request.query_params.get("CallSid") or ""
        if request.method == "POST":
            form = await request.form()
            call_sid = str(form.get("CallSid") or call_sid or "")
            call_token = call_token or str(form.get("call_token") or "")
        if not call_token and call_sid:
            call_token = _token_for_call_sid(call_sid) or ""
        if call_sid and call_token:
            _bind_call_sid(call_sid, call_token)

        ctx = _get_ctx(call_token, refresh=True)
        keys = _resolve_call_keys(request, ctx)
        gather_lang = _gather_lang(ctx)
        preset = str(ctx.get("preset") or "msme").lower()

        if preset == "hinglish" or gather_lang == "hi-IN":
            greeting = (
                "नमस्ते! Justdial Voice AI में आपका स्वागत है। "
                "आप Justdial packages, KYC support, या verified local quotes के बारे में पूछ सकते हैं।"
            )
        else:
            greeting = (
                "Namaste! Welcome to Justdial Voice AI. "
                "Ask me about Justdial packages, KYC support, or local quotes."
            )

        inner = await _play_or_say_twiml(
            greeting, base_url=base_url, keys=keys, ctx=ctx, gather_lang=gather_lang
        )
        return _xml_resp(_gather_xml(inner, _build_gather_url(base_url, call_token), gather_lang))
    except Exception:
        logger.exception("Unhandled error in /telephony/twiml")
        return _snag_xml(_build_gather_url(base_url, call_token), gather_lang)


async def _process_gather_turn(
    turn_id: str,
    call_sid: str,
    speech: str,
    req: ChatRequest,
    base_url: str,
    keys: dict[str, str],
    ctx: dict[str, Any],
    gather_lang: str,
) -> None:
    session_id = req.session_id
    try:
        async def _work() -> tuple[dict[str, Any], str]:
            res = await run_batch(req)
            txt = (res.get("text") or "").strip()
            err_msg = res.get("error")
            if not txt:
                txt = f"Sorry, I ran into an issue: {err_msg}" if err_msg else "Sorry, could you repeat your question?"
            twiml_inner = await _play_or_say_twiml(
                txt, base_url=base_url, keys=keys, ctx=ctx, gather_lang=gather_lang
            )
            return {**res, "_reply_text": txt}, twiml_inner

        result, inner = await asyncio.wait_for(_work(), timeout=_GATHER_TIMEOUT_SEC)
        reply_text = result["_reply_text"]
        err = result.get("error")
        tool_names = [t.get("name", "") for t in (result.get("meta") or {}).get("tool_calls") or []]
        _append_call_log(call_sid, {
            "ts": round(time.time(), 1),
            "speech": speech,
            "reply": reply_text,
            "tools": tool_names,
            "verified": jd_ops_store.is_phone_verified(session_id),
            "error": err,
        })
        _put_turn(turn_id, {"status": "done", "inner": inner, "gather_lang": gather_lang})
    except asyncio.TimeoutError:
        logger.warning("Background telephony turn %s timed out after %.1fs for %s", turn_id, _GATHER_TIMEOUT_SEC, call_sid)
        _append_call_log(call_sid, {
            "ts": round(time.time(), 1),
            "speech": speech,
            "reply": "(timed out — asked caller to repeat)",
            "tools": [],
            "verified": jd_ops_store.is_phone_verified(session_id),
            "error": "timeout",
        })
        _put_turn(turn_id, {"status": "error", "gather_lang": gather_lang})
    except Exception:
        logger.exception("Unhandled error in background telephony turn %s", turn_id)
        _put_turn(turn_id, {"status": "error", "gather_lang": gather_lang})


@router.post("/gather")
async def telephony_gather(request: Request) -> Response:
    base_url = _public_base(request)
    call_token = ""
    gather_lang = "en-IN"
    try:
        form = await request.form()
        call_sid = str(form.get("CallSid") or request.query_params.get("CallSid") or "demo").strip()
        speech = str(form.get("SpeechResult") or "").strip()
        call_token = request.query_params.get("call_token") or _token_for_call_sid(call_sid) or ""
        if call_sid and call_token:
            _bind_call_sid(call_sid, call_token)

        ctx = _get_ctx(call_token, refresh=True)
        keys = _resolve_call_keys(request, ctx)
        gather_lang = _gather_lang(ctx)
        gather_url = _build_gather_url(base_url, call_token)

        if not speech:
            reprompt = "I didn't catch that, please go ahead."
            inner = await _play_or_say_twiml(
                reprompt, base_url=base_url, keys=keys, ctx=ctx, gather_lang=gather_lang
            )
            return _xml_resp(_gather_xml(inner, gather_url, gather_lang))

        preset_key = str(ctx.get("preset") or "msme").lower()
        preset = _PHONE_PRESETS.get(preset_key, _PHONE_PRESETS["msme"])
        knowledge = str(ctx.get("knowledge") or "rag").lower()
        use_rag = knowledge == "rag"
        use_context = knowledge == "ragless"
        enabled_tools = list(preset["enabled_tools"])
        if "verify_caller_pin" not in enabled_tools:
            enabled_tools.append("verify_caller_pin")

        session_id = f"tel-{call_sid}"
        req = ChatRequest(
            session_id=session_id,
            message=speech,
            model_key=str(ctx.get("model_key") or "gemini-flash"),
            mode="batch",
            system_prompt=f"{preset['prompt']}\n\n{_PHONE_RULES}",
            response_length="low",
            verbatim_turns=6,
            use_context=use_context,
            temperature=0.3,
            keys=keys,
            tools_enabled=True,
            enabled_tools=enabled_tools,
            use_rag=use_rag,
            top_k=min(int(preset["top_k"]), 3),
            rerank=False,
        )

        turn_id = secrets.token_urlsafe(12)
        _put_turn(turn_id, {"status": "pending", "gather_lang": gather_lang})
        task = asyncio.create_task(
            _process_gather_turn(turn_id, call_sid, speech, req, base_url, keys, ctx, gather_lang)
        )
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)

        poll_url = _build_poll_url(base_url, turn_id, call_token, 1)
        return _xml_resp(_poll_xml(poll_url))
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

        ctx = _get_ctx(call_token, refresh=True)
        gather_lang = _gather_lang(ctx)
        gather_url = _build_gather_url(base_url, call_token)

        turn = _get_turn(turn_id)
        if not turn or turn.get("status") == "error":
            return _snag_xml(gather_url, gather_lang)

        turn_lang = str(turn.get("gather_lang") or gather_lang)
        if turn.get("status") == "done":
            return _xml_resp(_gather_xml(turn["inner"], gather_url, turn_lang))

        if attempt >= _MAX_POLL_ATTEMPTS:
            return _snag_xml(gather_url, turn_lang, "Sorry, that took too long. Please try asking again.")

        next_poll_url = _build_poll_url(base_url, turn_id, call_token, attempt + 1)
        return _xml_resp(_poll_xml(next_poll_url))
    except Exception:
        logger.exception("Unhandled error in /telephony/poll")
        return _snag_xml(_build_gather_url(base_url, call_token), gather_lang)


class CallBody(BaseModel):
    to_number: str = Field(min_length=7, max_length=24)
    preset: str = "msme"
    knowledge: str = "rag"
    model_key: str = "gemini-flash"
    voice: str | None = None
    tts_provider: str = "elevenlabs"
    asr_language: str | None = None


@router.post("/call")
async def telephony_call(body: CallBody, request: Request):
    sid, tok, frm = _twilio_creds(request)
    if not (sid and tok and frm):
        return JSONResponse(
            status_code=400,
            content={"error": "Twilio is not configured. Set TWILIO_* env vars or add Twilio credentials in API keys."},
        )

    to_num = re.sub(r"[\s()-]+", "", body.to_number.strip())
    if not _E164_RE.match(to_num):
        return JSONResponse(
            status_code=400,
            content={"error": "Invalid phone number. Use E.164 format, e.g. +919876543210."},
        )

    preset_key = body.preset if body.preset in _PHONE_PRESETS else "msme"
    preset = _PHONE_PRESETS[preset_key]
    call_token = secrets.token_urlsafe(16)
    _put_ctx(call_token, {
        "gemini_key": (request.headers.get("x-gemini-key") or "").strip(),
        "elevenlabs_key": (request.headers.get("x-elevenlabs-key") or "").strip(),
        "openai_key": (request.headers.get("x-openai-key") or "").strip(),
        "preset": preset_key,
        "knowledge": body.knowledge,
        "model_key": body.model_key,
        "voice": body.voice or preset["voice"],
        "tts_provider": body.tts_provider,
        "asr_language": body.asr_language or preset["asr_language"],
    })

    twiml_url = f"{_public_base(request)}/telephony/twiml?call_token={call_token}"
    twilio_url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
    client = _HTTP.get()
    try:
        r = await client.post(
            twilio_url,
            auth=(sid, tok),
            data={"To": to_num, "From": frm, "Url": twiml_url},
        )
    except httpx.HTTPError as e:
        return JSONResponse(status_code=502, content={"error": f"Twilio request failed: {e}"})

    if r.status_code >= 400:
        try:
            err_json = r.json()
            msg = err_json.get("message") or r.text[:300]
            code = err_json.get("code")
        except Exception:
            msg, code = r.text[:300], None
        hint = ""
        if code == 21219 or "verified" in msg.lower():
            hint = " (Twilio Trial accounts can only call verified numbers — add this number in Twilio Verified Caller IDs.)"
        return JSONResponse(status_code=400, content={"error": f"Twilio error {r.status_code}: {msg}{hint}"})

    data = r.json()
    call_sid = str(data.get("sid") or "")
    status = str(data.get("status") or "queued")
    if call_sid:
        _bind_call_sid(call_sid, call_token)
    return {"call_sid": call_sid, "status": status, "to": to_num, "mode": TWILIO_MODE}


@router.get("/call_log")
def telephony_call_log(call_sid: str) -> dict[str, Any]:
    sid = (call_sid or "").strip()
    session_id = f"tel-{sid}" if sid else ""
    items = cart_store.get(session_id) if session_id else []
    leads = jd_ops_store.get_leads(session_id) if session_id else []
    tickets = jd_ops_store.get_tickets(session_id) if session_id else []
    return {
        "call_sid": sid,
        "session_id": session_id,
        "verified": jd_ops_store.is_phone_verified(session_id) if session_id else False,
        "turns": _get_call_log(sid) if sid else [],
        "cart": {
            "items": items,
            "monthly_total": sum(i["price_monthly"] * i["seats"] for i in items),
            "count": sum(i["seats"] for i in items),
        },
        "ops": {
            "leads": leads,
            "tickets": tickets,
            "lead_count": len(leads),
            "ticket_count": len(tickets),
        },
    }
