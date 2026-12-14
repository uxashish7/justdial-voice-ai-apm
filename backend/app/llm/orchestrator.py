"""Ties providers + prompts + history + latency into one chat turn.

Exposes:
  - run_batch(req)  -> dict (full text + latency + meta)
  - run_stream(req) -> async generator of SSE-ready event dicts

The same message assembly feeds both so streaming and batch are comparable.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, replace
from typing import AsyncIterator

from app.latency import Latency
from app.llm import history as H
from app.llm import prompts, registry
from app.llm.providers.base import Message, ProviderError
from app.llm.providers.gemini import GeminiProvider
from app.llm.providers.openai import OpenAIProvider
from app.tools import cart_store
from app.tools import registry as tools_registry

_PROVIDERS = {"openai": OpenAIProvider(), "gemini": GeminiProvider()}
_STORE = H.HistoryStore()


@dataclass(frozen=True)
class ChatRequest:
    session_id: str
    message: str
    model_key: str = "gemini-flash"
    mode: str = "batch"               # "batch" | "stream"
    system_prompt: str | None = None
    response_length: str = "medium"   # low | medium | high
    verbatim_turns: int = 6           # recent messages kept verbatim
    use_context: bool = True          # RAGless: inject context.md
    temperature: float = 0.5
    keys: dict[str, str] = None       # provider -> api key (from frontend)
    tools_enabled: bool = False       # master switch for tool use
    enabled_tools: list[str] = None   # subset of tool names; None = all
    use_rag: bool = False             # retrieve chunks instead of full context.md
    top_k: int = 4                    # chunks to retrieve
    rerank: bool = False              # rerank retrieved candidates
    skip_summary: bool = False        # bypass LLM history summarization on latency-sensitive calls
    trace_id: str | None = None       # per-turn correlation ID

    def key_for(self, provider: str) -> str:
        return (self.keys or {}).get(provider, "")

    def active_tool_specs(self):
        if not self.tools_enabled:
            return []
        return tools_registry.enabled_specs(self.enabled_tools)


def reset_session(session_id: str) -> None:
    _STORE.reset(session_id)


def cancel_last(session_id: str, note: str = "[cancelled by the user]") -> bool:
    """Mark the last assistant turn as interrupted (barge-in)."""
    return _STORE.annotate_last_assistant(session_id, note)


def record_cancelled_turn(session_id: str, user_text: str, partial_assistant: str = "") -> None:
    """Persist user utterance and interrupted partial reply into _STORE on phone barge-in."""
    u = (user_text or "").strip()
    if not u:
        return
    p = (partial_assistant or "").strip()
    note = f"{p} [cancelled by the user]".strip() if p else "[cancelled by the user]"
    _STORE.append(session_id, "user", u)
    _STORE.append(session_id, "assistant", note)


def _provider_for(model_key: str):
    spec = registry.get_model(model_key)
    return _PROVIDERS[spec.provider], spec


_TRIVIAL_MESSAGES = frozenset({
    "hi", "hello", "hey", "namaste",
    "thanks", "thank you", "ok", "okay",
    "bye", "goodbye", "good morning", "good evening",
    "yes", "no", "stop",
})


def _is_trivial_message(message: str) -> bool:
    norm = " ".join(re.sub(r"[^\w\s]", "", (message or "").lower()).split())
    return norm in _TRIVIAL_MESSAGES


def _retrieve(req: "ChatRequest", lat: Latency):
    """Run RAG retrieval if requested; returns (context_string_or_None, rag_meta)."""
    if not req.use_rag or _is_trivial_message(req.message):
        return None, None
    from app.rag import service as rag_service
    res = rag_service.query(req.message, k=req.top_k, do_rerank=req.rerank,
                            api_key=rag_service.resolve_key(req.keys))
    lat.add("rag", res["latency"]["rag_ms"])
    rag_meta = {
        "k": res["k"], "reranked": res["reranked"], "rag_latency": res["latency"],
        "chunks": [{"doc": r["doc"], "heading": r["heading"], "score": round(r["score"], 4)}
                   for r in res["results"]],
    }
    return res["context"], rag_meta


async def _ensure_summary(req: ChatRequest, session: H.Session, older, lat: Latency) -> H.Session:
    """Summarize aged-out turns if needed, using the cheap summarizer model."""
    if req.skip_summary or not H.needs_summary(session, older):
        return session
    prov, spec = _provider_for(registry.SUMMARIZER_KEY)
    api_key = req.key_for(spec.provider)
    if not api_key:
        # No key for the summarizer: skip summarization rather than fail the turn.
        return session
    with lat.stage("tool"):  # count summary cost as overhead (separate bucket below)
        comp = await prov.complete(
            api_key=api_key,
            model_id=spec.model_id,
            messages=H.summary_prompt(session.summary, older),
            max_tokens=300,
            temperature=0.2,
        )
    updated = replace(session, summary=comp.text.strip(), summarized_count=len(older))
    _STORE.set(req.session_id, updated)
    return updated


_LENGTH_ALIASES = {"short": "low", "long": "high"}


def _assemble(req: ChatRequest, session: H.Session, retrieved_context: str | None):
    len_key = _LENGTH_ALIASES.get(str(req.response_length or "").lower(), req.response_length)
    max_tokens, guidance = registry.LENGTH_PRESETS.get(
        len_key, registry.LENGTH_PRESETS["medium"]
    )
    older, recent = H.split_for_context(session, req.verbatim_turns)
    system_text = prompts.build_system_prompt(
        user_system_prompt=req.system_prompt,
        length_guidance=guidance,
        use_context=req.use_context,
        retrieved_context=retrieved_context,
    )
    msgs: list[Message] = [Message("system", system_text)]
    if session.summary:
        msgs.append(Message("system", f"Summary of earlier conversation:\n{session.summary}"))
    if req.tools_enabled and any(s.name == "checkout" for s in req.active_tool_specs()):
        valid_draft = cart_store.latest_valid_draft(req.session_id)
        if valid_draft:
            msgs.append(Message(
                "system",
                f"Active current-cart checkout draft pending confirmation: draft_id={valid_draft['draft_id']} "
                f"(monthly_total=₹{valid_draft['monthly_total']:,.0f}, revision={valid_draft['revision']}). "
                f"Call checkout(draft_id=\"{valid_draft['draft_id']}\") once the user confirms."
            ))
    msgs.extend(recent)
    msgs.append(Message("user", req.message))
    return msgs, max_tokens, older


def _provider_tool_schema(provider_name, specs):
    if provider_name == "openai":
        return tools_registry.openai_schema(specs)
    return tools_registry.gemini_schema(specs)


async def _run_tool_loop(req, prov, spec, msgs, max_tokens, lat):
    """Run the provider's native tool loop; record llm + tool latency. Returns
    (text, trace) or raises ProviderError."""
    specs = req.active_tool_specs()
    schema = _provider_tool_schema(spec.provider, specs)

    def dispatch(name, args):
        return tools_registry.dispatch(name, args, req.session_id)

    run = await prov.chat_with_tools(
        api_key=req.key_for(spec.provider),
        model_id=spec.model_id,
        messages=msgs,
        tool_schema=schema,
        dispatch=dispatch,
        max_tokens=max_tokens,
        temperature=req.temperature,
    )
    lat.add("llm_total", run.llm_ms)
    lat.add("llm_ttft", run.llm_ms)  # tool turns are non-streamed
    lat.add("tool", run.tool_ms)
    return run.text, run.trace


def _meta(spec, mode, msgs, older, session, trace=None, trace_id: str | None = None):
    from app.llm import tokens
    sys_chars = sum(len(m.content) for m in msgs if m.role == "system")
    return {
        "trace_id": trace_id or f"tr_{uuid.uuid4().hex[:8]}",
        "model": spec.label,
        "model_key": spec.key,
        "mode": mode,
        "system_chars": sys_chars,
        "prompt_tokens": tokens.count_messages(msgs)["total_tokens"],
        "verbatim_messages": len([m for m in msgs if m.role in ("user", "assistant")]) - 1,
        "summarized_messages": len(older),
        "summary_used": bool(session.summary),
        "tool_calls": [{"name": t["name"], "args": t["args"], "ms": t["ms"]} for t in (trace or [])],
    }


async def _prepare(req: ChatRequest, lat: Latency):
    """Shared setup: summary, RAG retrieval, message assembly (no LLM call)."""
    prov, spec = _provider_for(req.model_key)
    session = _STORE.get(req.session_id)
    older, _ = H.split_for_context(session, req.verbatim_turns)
    session = await _ensure_summary(req, session, older, lat)
    retrieved_context, rag_meta = _retrieve(req, lat)
    msgs, max_tokens, older = _assemble(req, session, retrieved_context)
    return prov, spec, session, msgs, max_tokens, older, rag_meta


async def assemble_messages(req: ChatRequest) -> tuple[list[Message], dict | None]:
    """Build exactly the messages that would be sent, for the context inspector."""
    _, _, _, msgs, _, _, rag_meta = await _prepare(req, Latency())
    return msgs, rag_meta


async def run_batch(req: ChatRequest) -> dict:
    tid = req.trace_id or f"tr_{uuid.uuid4().hex[:8]}"
    lat = Latency()
    prov, spec, session, msgs, max_tokens, older, rag_meta = await _prepare(req, lat)
    trace = None
    try:
        if req.active_tool_specs():
            text, trace = await _run_tool_loop(req, prov, spec, msgs, max_tokens, lat)
        else:
            with lat.stage("llm_total"):
                comp = await prov.complete(
                    api_key=req.key_for(spec.provider),
                    model_id=spec.model_id,
                    messages=msgs,
                    max_tokens=max_tokens,
                    temperature=req.temperature,
                )
            text = comp.text
            lat.add("llm_ttft", lat.as_dict()["llm_total_ms"])  # batch: first token == full
    except ProviderError as e:
        return {"error": str(e), "trace_id": tid}

    _STORE.append(req.session_id, "user", req.message)
    _STORE.append(req.session_id, "assistant", text)
    meta = _meta(spec, "batch", msgs, older, session, trace, trace_id=tid)
    meta["rag"] = rag_meta
    return {"text": text, "latency": lat.as_dict(), "meta": meta}


async def run_stream(req: ChatRequest) -> AsyncIterator[dict]:
    import time

    tid = req.trace_id or f"tr_{uuid.uuid4().hex[:8]}"
    lat = Latency()
    prov, spec, session, msgs, max_tokens, older, rag_meta = await _prepare(req, lat)

    # Stream tool turns too: tool-call iterations run inside stream_with_tools,
    # then the final answer streams chunk-by-chunk for low TTFA.
    if req.active_tool_specs():
        specs = req.active_tool_specs()
        schema = _provider_tool_schema(spec.provider, specs)

        def dispatch(name, args):
            return tools_registry.dispatch(name, args, req.session_id)

        start = time.perf_counter()
        first_at: float | None = None
        final_res: dict | None = None
        try:
            async for ev in prov.stream_with_tools(
                api_key=req.key_for(spec.provider),
                model_id=spec.model_id,
                messages=msgs,
                tool_schema=schema,
                dispatch=dispatch,
                max_tokens=max_tokens,
                temperature=req.temperature,
            ):
                if ev["type"] == "delta":
                    if first_at is None:
                        first_at = time.perf_counter()
                        lat.add("llm_ttft", (first_at - start) * 1000.0)
                    yield {"type": "delta", "text": ev["text"]}
                elif ev["type"] == "result":
                    final_res = ev
        except ProviderError as e:
            yield {"type": "error", "error": str(e), "trace_id": tid}
            return

        text = (final_res or {}).get("text", "")
        trace = (final_res or {}).get("trace", [])
        llm_ms = (final_res or {}).get("llm_ms", (time.perf_counter() - start) * 1000.0)
        tool_ms = (final_res or {}).get("tool_ms", 0.0)
        if first_at is None:
            lat.add("llm_ttft", llm_ms)
        lat.add("llm_total", llm_ms)
        lat.add("tool", tool_ms)
        _STORE.append(req.session_id, "user", req.message)
        _STORE.append(req.session_id, "assistant", text)
        meta = _meta(spec, "stream(tools)", msgs, older, session, trace, trace_id=tid)
        meta["rag"] = rag_meta
        yield {"type": "done", "latency": lat.as_dict(), "meta": meta}
        return

    pieces: list[str] = []
    start = time.perf_counter()
    first_at: float | None = None
    try:
        async for delta in prov.stream(
            api_key=req.key_for(spec.provider),
            model_id=spec.model_id,
            messages=msgs,
            max_tokens=max_tokens,
            temperature=req.temperature,
        ):
            if first_at is None:
                first_at = time.perf_counter()
                lat.add("llm_ttft", (first_at - start) * 1000.0)
            pieces.append(delta)
            yield {"type": "delta", "text": delta}
    except ProviderError as e:
        yield {"type": "error", "error": str(e), "trace_id": tid}
        return

    lat.add("llm_total", (time.perf_counter() - start) * 1000.0)
    text = "".join(pieces)
    _STORE.append(req.session_id, "user", req.message)
    _STORE.append(req.session_id, "assistant", text)
    meta = _meta(spec, "stream", msgs, older, session, trace_id=tid)
    meta["rag"] = rag_meta
    yield {"type": "done", "latency": lat.as_dict(), "meta": meta}
