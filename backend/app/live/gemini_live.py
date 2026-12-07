"""Bidirectional WebSocket relay between the browser (/ws/live) and Gemini Live API.

Keeps Strict BYO-Key behavior intact: the browser sends its Gemini key in the
initial JSON "start" handshake (falling back to server GEMINI_API_KEY only if
absent); keys are never persisted or logged.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from typing import Any, Callable

import websockets
from fastapi import WebSocket

from app.llm import prompts, registry
from app.tools import registry as tools_registry

DEFAULT_LIVE_MODEL = "models/gemini-3.8-live"
LIVE_MODELS = ("models/gemini-3.8-live", "models/gemini-3.1-flash-live-preview")
LIVE_VOICES = ("Aoede", "Kore", "Puck", "Charon", "Fenrir")

_GEMINI_WS_BASE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)

_RAG_TOOL_DECL = {
    "name": "search_justdial_knowledge",
    "description": (
        "Search Justdial's verified knowledge base (products, JD Sixer Pack, Smart Assist, "
        "Instant KYC, JD Trust, refund policy, and JD Genie local quotes) via FAISS RAG."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Natural-language search query."},
        },
        "required": ["query"],
    },
}

_RAG_SUMMARY = (
    "Justdial Live Knowledge Guide:\n"
    "- Core platform: India's local business discovery & MSME SaaS suite (18 packages across "
    "Discovery & Listings, Merchant Ops & CRM, Voice AI & Automation, Storefront & JD Pay, B2B & Biz Boosters).\n"
    "- Key offerings: JD Verified Free Listing (₹0), JD Sixer Pack (6-in-1 MSME suite, ₹6,000/mo), "
    "Smart Assist 24/7 Voice AI, JD Omni, JD Pay, and JD Genie consumer quote concierge.\n"
    "- For exact product features, Instant KYC documents, 7-day prepaid billing rules, or local "
    "quote ranges, ALWAYS call search_justdial_knowledge or lookup_verified_quotes rather than guessing."
)


def _normalize_model(model: str | None) -> str:
    m = (model or DEFAULT_LIVE_MODEL).strip()
    if not m:
        return DEFAULT_LIVE_MODEL
    return m if m.startswith("models/") else f"models/{m}"


def _normalize_voice(voice: str | None) -> str:
    v = (voice or "").strip()
    return v if v in LIVE_VOICES else "Aoede"


def build_system_instruction(start_cfg: dict[str, Any]) -> str:
    user_prompt = (start_cfg.get("system_prompt") or "").strip() or prompts.DEFAULT_SYSTEM_PROMPT
    length_guidance = registry.LENGTH_PRESETS["low"][1]
    parts = [user_prompt, prompts.ROUTING_RULES, length_guidance]
    knowledge = (start_cfg.get("knowledge") or "rag").strip().lower()
    if knowledge == "ragless":
        ctx = prompts._load_context(65_000)
        if ctx:
            parts.append("Justdial knowledge base (full corpus, use this to answer):\n" + ctx)
    elif knowledge == "rag":
        parts.append(_RAG_SUMMARY)
    return "\n\n".join(p for p in parts if p)


def build_live_tools(start_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    decls: list[dict[str, Any]] = []
    if start_cfg.get("tools_enabled", True):
        enabled = start_cfg.get("enabled_tools")
        specs = tools_registry.enabled_specs(enabled if isinstance(enabled, list) else None)
        if specs:
            decls.extend(tools_registry.gemini_schema(specs)[0]["function_declarations"])
    knowledge = (start_cfg.get("knowledge") or "rag").strip().lower()
    if knowledge == "rag":
        decls.append(_RAG_TOOL_DECL)
    return [{"function_declarations": decls}] if decls else []


def build_setup_payload(start_cfg: dict[str, Any]) -> dict[str, Any]:
    setup: dict[str, Any] = {
        "model": _normalize_model(start_cfg.get("model")),
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": _normalize_voice(start_cfg.get("voice"))}
                }
            },
        },
        "systemInstruction": {"parts": [{"text": build_system_instruction(start_cfg)}]},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
    }
    tools = build_live_tools(start_cfg)
    if tools:
        setup["tools"] = tools
    return {"setup": setup}


def dispatch_live_tool(
    name: str,
    args: dict[str, Any],
    session_id: str,
    gemini_key: str,
    start_cfg: dict[str, Any],
) -> dict[str, Any]:
    if name == "search_justdial_knowledge":
        from app.rag import service as rag_service

        query = str((args or {}).get("query") or "").strip()
        if not query:
            return {"error": "Missing query."}
        try:
            key = rag_service.resolve_key({
                "gemini": gemini_key,
                "openai": str(start_cfg.get("openai_key") or ""),
            }) or gemini_key
            res = rag_service.query(
                query,
                k=int(start_cfg.get("top_k") or 4),
                do_rerank=bool(start_cfg.get("rerank", False)),
                api_key=key,
            )
            return {
                "context": res["context"],
                "rag_ms": res["latency"]["rag_ms"],
                "chunks": [{"doc": r["doc"], "heading": r["heading"]} for r in res["results"]],
            }
        except Exception as e:
            return {"error": str(e)}
    return tools_registry.dispatch(name, args or {}, session_id)


class GeminiLiveRelay:
    """Relays audio, transcriptions, barge-in interruptions, and tool calls."""

    def __init__(self, browser_ws: WebSocket, connect_fn: Callable = websockets.connect) -> None:
        self.browser_ws = browser_ws
        self.connect_fn = connect_fn

    async def run(self) -> None:
        await self.browser_ws.accept()
        try:
            start_cfg = await self.browser_ws.receive_json()
        except Exception:
            return
        if not isinstance(start_cfg, dict) or start_cfg.get("type") != "start":
            await self._send_error("Expected initial 'start' configuration message.", close_code=4000)
            return

        gemini_key = str(start_cfg.get("gemini_key") or os.getenv("GEMINI_API_KEY") or "").strip()
        if not gemini_key:
            await self._send_error("Missing Gemini API key.", close_code=4001)
            return

        session_id = str(start_cfg.get("session_id") or "live-session")
        setup_payload = build_setup_payload(start_cfg)
        url = f"{_GEMINI_WS_BASE}?key={gemini_key}"

        try:
            async with self.connect_fn(
                url, open_timeout=15, ping_interval=20, ping_timeout=20
            ) as gemini_ws:
                await gemini_ws.send(json.dumps(setup_payload))
                raw_setup = await asyncio.wait_for(gemini_ws.recv(), timeout=15)
                setup_ack = json.loads(raw_setup)
                if "error" in setup_ack:
                    err_msg = (setup_ack["error"] or {}).get("message") or str(setup_ack["error"])
                    await self._send_error(f"Gemini Live setup error: {err_msg}", close_code=4002)
                    return

                await self.browser_ws.send_json({
                    "type": "ready",
                    "model": setup_payload["setup"]["model"],
                    "voice": setup_payload["setup"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"],
                })

                t_up = asyncio.create_task(self._browser_to_gemini(gemini_ws))
                t_dn = asyncio.create_task(
                    self._gemini_to_browser(gemini_ws, session_id, gemini_key, start_cfg)
                )
                done, pending = await asyncio.wait(
                    {t_up, t_dn}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    exc = task.exception()
                    if exc and not isinstance(exc, asyncio.CancelledError):
                        raise exc
        except websockets.exceptions.ConnectionClosedError as e:
            await self._send_error(f"Gemini Live closed ({e.code}): {e.reason or 'policy/model error'}")
        except Exception as e:
            await self._send_error(f"Gemini Live error: {e}")

    async def _send_error(self, message: str, close_code: int | None = None) -> None:
        try:
            await self.browser_ws.send_json({"type": "error", "error": message})
        except Exception:
            pass
        if close_code is not None:
            try:
                await self.browser_ws.close(code=close_code)
            except Exception:
                pass

    async def _browser_to_gemini(self, gemini_ws: Any) -> None:
        while True:
            msg = await self.browser_ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            pcm = msg.get("bytes")
            if pcm:
                b64 = base64.b64encode(pcm).decode("ascii")
                await gemini_ws.send(json.dumps({
                    "realtimeInput": {
                        "audio": {"mimeType": "audio/pcm;rate=16000", "data": b64}
                    }
                }))
                continue
            txt = msg.get("text")
            if not txt:
                continue
            try:
                ev = json.loads(txt)
            except json.JSONDecodeError:
                continue
            ev_type = ev.get("type")
            if ev_type == "audio" and ev.get("data"):
                await gemini_ws.send(json.dumps({
                    "realtimeInput": {
                        "audio": {
                            "mimeType": ev.get("mime_type", "audio/pcm;rate=16000"),
                            "data": ev["data"],
                        }
                    }
                }))
            elif ev_type == "audio_end":
                await gemini_ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
            elif ev_type == "text" and ev.get("text"):
                await gemini_ws.send(json.dumps({
                    "clientContent": {
                        "turns": [{"role": "user", "parts": [{"text": ev["text"]}]}],
                        "turnComplete": True,
                    }
                }))
            elif ev_type == "stop":
                return

    async def _gemini_to_browser(
        self,
        gemini_ws: Any,
        session_id: str,
        gemini_key: str,
        start_cfg: dict[str, Any],
    ) -> None:
        awaiting_tool_audio = False
        async for raw in gemini_ws:
            try:
                payload = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                continue

            if "error" in payload:
                err = payload["error"]
                err_msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                await self.browser_ws.send_json({"type": "error", "error": err_msg})
                continue

            sc = payload.get("serverContent")
            if sc:
                if sc.get("interrupted"):
                    awaiting_tool_audio = False
                    await self.browser_ws.send_json({"type": "interrupted"})
                in_tr = sc.get("inputTranscription")
                if isinstance(in_tr, dict) and in_tr.get("text"):
                    await self.browser_ws.send_json({
                        "type": "input_transcript",
                        "text": in_tr["text"],
                        "finished": bool(in_tr.get("finished")),
                    })
                out_tr = sc.get("outputTranscription")
                if isinstance(out_tr, dict) and out_tr.get("text"):
                    awaiting_tool_audio = False
                    await self.browser_ws.send_json({
                        "type": "output_transcript",
                        "text": out_tr["text"],
                        "finished": bool(out_tr.get("finished")),
                    })
                mt = sc.get("modelTurn") or {}
                for part in mt.get("parts") or []:
                    inline = part.get("inlineData")
                    if inline and inline.get("data"):
                        awaiting_tool_audio = False
                        await self.browser_ws.send_json({
                            "type": "audio",
                            "data": inline["data"],
                            "mime_type": inline.get("mimeType", "audio/pcm;rate=24000"),
                        })
                    elif part.get("text") and not part.get("thought"):
                        awaiting_tool_audio = False
                        await self.browser_ws.send_json({
                            "type": "output_text",
                            "text": part["text"],
                        })
                if sc.get("turnComplete") and not awaiting_tool_audio:
                    await self.browser_ws.send_json({"type": "turn_complete"})

            tc = payload.get("toolCall")
            if tc:
                awaiting_tool_audio = True
                fn_calls = tc.get("functionCalls") or []
                fn_responses: list[dict[str, Any]] = []
                ui_calls: list[dict[str, Any]] = []
                for fc in fn_calls:
                    name = fc.get("name", "")
                    args = fc.get("args") or {}
                    t0 = time.perf_counter()
                    result = await asyncio.to_thread(
                        dispatch_live_tool, name, args, session_id, gemini_key, start_cfg
                    )
                    ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    fn_responses.append({
                        "id": fc.get("id"),
                        "name": name,
                        "response": {"result": result},
                    })
                    ui_calls.append({"name": name, "args": args, "ms": ms})
                await gemini_ws.send(json.dumps({"toolResponse": {"functionResponses": fn_responses}}))
                await self.browser_ws.send_json({"type": "tool_calls", "calls": ui_calls})

            if payload.get("toolCallCancellation"):
                awaiting_tool_audio = False
                await self.browser_ws.send_json({"type": "interrupted"})
