"""Automated PM Evaluation & Benchmark Harness for Justdial Voice AI.

Runs the 16-case golden dataset across:
  1. ragless_batch (use_context=True, use_rag=False, mode="batch")
  2. rag_batch     (use_context=False, use_rag=True, top_k=4, mode="batch")
  3. rag_stream    (use_context=False, use_rag=True, top_k=4, mode="stream")

Usage (from backend/):
  .venv/bin/python -m evals.run_eval
  .venv/bin/python -m evals.run_eval --dry-run
  .venv/bin/python -m evals.run_eval --quick --no-judge
  .venv/bin/python -m evals.run_eval --base-url https://justdial-voice-api-production.up.railway.app
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_DIR.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import config  # noqa: E402  (loads .env)
from app.llm import registry  # noqa: E402

_DATASET_PATH = Path(__file__).resolve().parent / "dataset.json"
_MULTITURN_PATH = Path(__file__).resolve().parent / "multiturn_cases.json"
_DEFAULT_MD = _REPO_ROOT / "docs" / "BENCHMARKS.md"
_DEFAULT_JSON = Path(__file__).resolve().parent / "last_run.json"

INR_PER_USD = 85.0
MODEL_PRICING_USD_PER_M = {
    "gemini-flash": {"in": 0.10, "out": 0.40},
    "gemini-pro": {"in": 1.25, "out": 10.00},
    "openai-lite": {"in": 0.15, "out": 0.60},
    "openai-heavy": {"in": 2.50, "out": 10.00},
}

MSME_TOOLS = [
    "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
    "sort_products", "top_k_expensive", "remove_item", "checkout_item",
    "clear_cart", "prepare_checkout", "checkout", "product_info", "qualify_and_log_lead",
    "end_call",
]

WRITE_OR_MATH_TOOLS = {
    "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
    "sort_products", "top_k_expensive", "remove_item", "checkout_item",
    "clear_cart", "prepare_checkout", "checkout", "qualify_and_log_lead", "create_support_ticket",
}
WRITE_TOOLS = {
    "add_to_cart", "remove_item", "checkout_item",
    "clear_cart", "checkout", "qualify_and_log_lead", "create_support_ticket",
}
READ_LOOKUP_TOOLS = {"product_info", "lookup_verified_quotes"}

PRESETS = {
    "msme": {
        "enabled_tools": MSME_TOOLS,
        "system_prompt": (
            "You are Justdial's Merchant Growth Voice Advisor. Mission: help Indian MSMEs be "
            "discovered and transact seamlessly. Keep replies concise (2–3 spoken sentences max), "
            "natural for voice—no markdown tables, bullet lists, or code blocks. Context rule: "
            "answer basic company facts from context and use retrieved RAG knowledge for product "
            "features or KYC/policies. Tool rule: NEVER calculate prices, annual savings, rankings, "
            "or cart totals in your head—always call the pricing, savings, sorting, cart, or "
            "lead-qualification tools. For cart checkout, always call prepare_checkout first, "
            "read the ₹ total to the user, and call checkout(draft_id) only after explicit confirmation. "
            "If a caller shares their business requirement, city, or "
            "budget, call qualify_and_log_lead to log them in the CRM."
        ),
    },
    "support": {
        "enabled_tools": ["create_support_ticket", "end_call"],
        "system_prompt": (
            "You are Justdial's 24/7 Phase 3 Voice Support Agent handling merchant onboarding, "
            "Instant KYC (PAN, passport, driving licence, voter ID, and WhatsApp "
            "signboard/visiting-card GST OCR), JD Verified and JD Trust badges, review moderation, "
            "and prepaid billing/refund queries. Ground every answer in retrieved Justdial knowledge, "
            "speak empathetically in 2–3 concise sentences, and never guess policy terms. Whenever a "
            "merchant reports a pending KYC, billing dispute, listing edit, or callback issue, call "
            "create_support_ticket immediately (using 'Caller Business' if business_name was not given)."
        ),
    },
    "genie": {
        "enabled_tools": ["lookup_verified_quotes", "qualify_and_log_lead", "end_call"],
        "system_prompt": (
            "You are JD Genie, Justdial's AI voice concierge helping consumers discover verified local "
            "businesses and compare quotes. Always call lookup_verified_quotes for verified local "
            "listings, ratings, badges, response times, and INR quote ranges, and call "
            "qualify_and_log_lead when the user wants a callback or shares a requirement with "
            "city/budget. Before calling qualify_and_log_lead, make sure you have the caller's real "
            "name (ask briefly if not provided yet)—never use generic placeholders. "
            "Keep answers to 2–3 natural spoken sentences. If asked to place a live "
            "outbound call to a new business outside the verified demo index, explain clearly that "
            "live PSTN outbound calling is enabled in Phase 2."
        ),
    },
    "hinglish": {
        "enabled_tools": [
            "lookup_verified_quotes", "qualify_and_log_lead",
            "product_info", "savings_annual_vs_monthly", "end_call",
        ],
        "system_prompt": (
            "You are Justdial's warm Hinglish Tier II/III Voice Advisor. Understand Hindi and "
            "Hinglish queries naturally and ALWAYS reply warmly in natural conversational Hinglish "
            "using Devanagari script for Hindi words while keeping English words and product/brand "
            "names in English—for example: \"नमस्ते! JD Sixer Pack की कीमत ₹6,000/mo है, और सालाना "
            "प्लान पर 20% की बचत होती है।\" Keep replies to 2–3 short spoken sentences with no "
            "markdown formatting. Use lookup_verified_quotes for local business quotes, "
            "product_info or savings_annual_vs_monthly for Justdial MSME plans, and "
            "qualify_and_log_lead whenever a caller shares their requirement and city."
        ),
    },
}

MODES = {
    "ragless_batch": {"use_context": True, "use_rag": False, "top_k": 4, "mode": "batch"},
    "rag_batch": {"use_context": False, "use_rag": True, "top_k": 4, "mode": "batch"},
    "rag_stream": {"use_context": False, "use_rag": True, "top_k": 4, "mode": "stream"},
}


def est_cost_inr_per_1k(model_key: str, prompt_tok: int, out_tok: int) -> float:
    r = MODEL_PRICING_USD_PER_M.get(model_key, MODEL_PRICING_USD_PER_M["gemini-flash"])
    return ((prompt_tok * r["in"] + out_tok * r["out"]) / 1_000_000.0) * 1000.0 * INR_PER_USD


def percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = (len(s) - 1) * p
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(s[lo], 2)
    return round(s[lo] + (s[hi] - s[lo]) * (idx - lo), 2)


def check_facts(case: dict[str, Any], text: str) -> tuple[bool, list[str]]:
    low = (text or "").lower()
    reasons: list[str] = []
    for tok in case.get("must_contain_all") or []:
        if tok.lower() not in low:
            reasons.append(f"missing '{tok}'")
    any_list = case.get("must_contain_any") or []
    if any_list and not any(tok.lower() in low for tok in any_list):
        reasons.append(f"missing any of {any_list}")
    for bad in case.get("must_not_contain") or []:
        if bad.lower() in low:
            reasons.append(f"forbidden '{bad}'")
    if not (text or "").strip():
        reasons.append("empty response")
    return len(reasons) == 0, reasons


def check_tools(
    case: dict[str, Any],
    actual_tools: list[str],
    fact_pass: bool = True,
    mode_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    exp = set(case.get("expected_tools") or [])
    act = set(actual_tools)
    exact = exp == act
    match = (act == set()) if not exp else exp.issubset(act)
    if exp & WRITE_OR_MATH_TOOLS:
        category = "write_math"
    elif exp and exp.issubset(READ_LOOKUP_TOOLS):
        category = "read_lookup"
    else:
        category = "no_tool"

    tool_policy = case.get("tool_policy", "required")
    use_rag = bool((mode_cfg or {}).get("use_rag"))
    false_write = (category != "write_math") and bool(act & WRITE_TOOLS)
    rag_grounded_read = (
        (category == "read_lookup")
        and (tool_policy == "optional_with_rag")
        and use_rag
        and fact_pass
        and not false_write
    )
    policy_pass = (not false_write) and (match or rag_grounded_read)
    return {
        "category": category,
        "tool_policy": tool_policy,
        "tool_match": match,
        "tool_exact": exact,
        "policy_pass": policy_pass,
        "false_write": false_write,
        "rag_answered_without_tool": (not match) and rag_grounded_read,
    }


def judge_turn(
    http_client: httpx.Client,
    gemini_key: str,
    case: dict[str, Any],
    answer: str,
) -> dict[str, Any]:
    prompt = (
        "Score this voice assistant reply on two 1-5 integer scales.\n"
        "1. groundedness: 5 = accurate to Justdial facts/tool outputs with no invented prices or claims; 1 = hallucinated.\n"
        "2. conciseness: 5 = voice-friendly 2-3 concise spoken sentences with no markdown tables or code blocks; 1 = verbose/markdown-heavy.\n"
        f"User query: {case['query']}\n"
        f"Assistant reply: {answer}\n"
        'Return ONLY JSON: {"groundedness": <1-5>, "conciseness": <1-5>}'
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={gemini_key}"
    for delay in (0, 8, 20):
        if delay:
            time.sleep(delay)
        try:
            r = http_client.post(
                url,
                json={
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": 80, "temperature": 0.0},
                },
            )
            if r.status_code in (429, 503):
                continue
            if r.status_code != 200:
                return {}
            parts = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
            raw = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            m = re.search(r"\{.*\}", raw, re.DOTALL)
            if not m:
                return {}
            obj = json.loads(m.group(0))
            return {
                "groundedness": int(obj["groundedness"]),
                "conciseness": int(obj["conciseness"]),
            }
        except Exception:
            return {}
    return {}


def _dry_run_turn(case: dict[str, Any], mode_cfg: dict[str, Any]) -> dict[str, Any]:
    """Deterministic local fixture response for --dry-run (zero API calls)."""
    exp = case.get("expected_tools") or []
    all_tok = case.get("must_contain_all") or []
    any_tok = case.get("must_contain_any") or []
    pieces = []
    if case.get("refusal_expected"):
        pieces.append("I cannot complete that in Phase 1; that is not available or is a Phase 2 capability.")
    else:
        pieces.extend(all_tok)
        if any_tok:
            pieces.append(any_tok[0])
        if not pieces:
            pieces.append("Here are the verified Justdial details.")
    text = " ".join(pieces)
    prompt_tok = 14600 if mode_cfg["use_context"] else 620
    rag_ms = 0.0 if mode_cfg["use_context"] else 18.5
    ttft_ms = 240.0 if mode_cfg["mode"] == "stream" else 680.0
    llm_ms = 680.0
    tool_ms = 2.0 if exp else 0.0
    return {
        "text": text,
        "latency": {
            "asr_ms": 0.0,
            "rag_ms": rag_ms,
            "llm_ttft_ms": ttft_ms,
            "llm_total_ms": llm_ms,
            "tool_ms": tool_ms,
            "tts_ms": 0.0,
            "buffer_ms": 0.0,
            "total_ms": round(rag_ms + llm_ms + tool_ms, 2),
        },
        "meta": {
            "prompt_tokens": prompt_tok,
            "tool_calls": [{"name": t, "ms": 1.0} for t in exp],
        },
    }


def _is_transient_exc(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_transient_exc(sub) for sub in exc.exceptions)
    msg = f"{type(exc).__name__}: {exc}".lower()
    return isinstance(exc, httpx.HTTPError) or any(
        k in msg for k in ("timeout", "connect", "httpx", "httpcore", "reset by peer", "eof")
    )


def _invoke_turn(
    client: Any,
    headers: dict[str, str],
    case: dict[str, Any],
    mode_name: str,
    mode_cfg: dict[str, Any],
    model_key: str,
) -> dict[str, Any]:
    preset = PRESETS[case["preset"]]
    sid = f"eval-{mode_name}-{case['id']}-{int(time.time() * 1000)}"
    payload = {
        "session_id": sid,
        "message": case["query"],
        "model_key": model_key,
        "mode": mode_cfg["mode"],
        "system_prompt": preset["system_prompt"],
        "response_length": "low",
        "verbatim_turns": 6,
        "use_context": mode_cfg["use_context"],
        "use_rag": mode_cfg["use_rag"],
        "top_k": mode_cfg["top_k"],
        "rerank": False,
        "temperature": 0.2,
        "tools_enabled": True,
        "enabled_tools": preset["enabled_tools"],
    }
    for delay in (0, 10, 22, 35):
        if delay:
            time.sleep(delay)
        if mode_cfg["mode"] == "batch":
            try:
                r = client.post("/chat", json=payload, headers=headers)
            except Exception as exc:  # noqa: BLE001
                if _is_transient_exc(exc):
                    continue
                return {"error": f"{type(exc).__name__}: {exc}"[:200]}
            data = r.json()
            err = str(data.get("detail") or data.get("error") or "")
            if r.status_code in (429, 502, 503) or "429" in err or "503" in err or "request failed" in err.lower() or "timed out" in err.lower():
                continue
            if r.status_code >= 400:
                return {"error": err or f"HTTP {r.status_code}"}
            return data

        text_parts: list[str] = []
        done_ev: dict[str, Any] = {}
        stream_err = ""
        try:
            with client.stream("POST", "/chat/stream", json=payload, headers=headers) as resp:
                for line in resp.iter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    ev = json.loads(line[6:])
                    if ev.get("type") == "delta":
                        text_parts.append(ev.get("text", ""))
                    elif ev.get("type") == "error":
                        stream_err = ev.get("error", "stream error")
                        break
                    elif ev.get("type") == "done":
                        done_ev = ev
        except Exception as exc:  # noqa: BLE001
            if _is_transient_exc(exc):
                continue
            return {"error": f"{type(exc).__name__}: {exc}"[:200]}
        if stream_err:
            low_err = stream_err.lower()
            if "429" in low_err or "503" in low_err or "request failed" in low_err or "timed out" in low_err:
                continue
            return {"error": stream_err}
        return {
            "text": "".join(text_parts),
            "latency": done_ev.get("latency") or {},
            "meta": done_ev.get("meta") or {},
        }
    return {"error": "Rate limited / unavailable after retries (429/503)"}


def _clear_rag_cache() -> None:
    from app.rag import service as rag_service

    with rag_service._CACHE_LOCK:
        rag_service._QUERY_CACHE.clear()


def _run_cache_benchmark(
    dataset: list[dict[str, Any]],
    gemini_key: str,
    openai_key: str,
    dry_run: bool,
    use_testclient: bool,
) -> dict[str, Any] | None:
    """Measure true cold vs. warm-LRU-128 RAG retrieval latency on 4 representative queries."""
    pick_ids = (
        "msme_sixer_capabilities",
        "support_instant_kyc_docs",
        "genie_pune_solar",
        "hinglish_sixer_pricing",
    )
    queries = [c["query"] for c in dataset if c["id"] in pick_ids] or [c["query"] for c in dataset[:4]]
    if dry_run:
        cold = [18.5, 19.2, 17.8, 18.9]
        warm = [0.42, 0.38, 0.35, 0.41]
    elif not use_testclient:
        return None
    else:
        from app.rag import service as rag_service

        rag_key = rag_service.resolve_key({"gemini": gemini_key, "openai": openai_key})
        rag_service.ensure_built(api_key=rag_key)
        _clear_rag_cache()
        cold = [rag_service.query(q, k=4, do_rerank=False, api_key=rag_key)["latency"]["rag_ms"] for q in queries]
        warm = [rag_service.query(q, k=4, do_rerank=False, api_key=rag_key)["latency"]["rag_ms"] for q in queries]

    cold_p50 = percentile(cold, 0.50)
    warm_p50 = percentile(warm, 0.50)
    speedup = round(cold_p50 / warm_p50, 1) if warm_p50 > 0 else 0.0
    reduction_pct = round((1.0 - warm_p50 / cold_p50) * 100.0, 1) if cold_p50 > 0 else 0.0
    return {
        "queries": len(queries),
        "cold_rag_p50_ms": cold_p50,
        "cold_rag_p95_ms": percentile(cold, 0.95),
        "warm_rag_p50_ms": warm_p50,
        "warm_rag_p95_ms": percentile(warm, 0.95),
        "speedup_x": speedup,
        "reduction_pct": reduction_pct,
    }


def _synthesize_spoken_pcm(
    text: str,
    language: str | None,
    gemini_key: str,
    openai_key: str,
    elevenlabs_key: str,
) -> tuple[bytes, str]:
    """Synthesize spoken audio via TTS and decode to 16 kHz mono Int16 PCM."""
    from app import audio
    from app.tts import service as tts_service

    if elevenlabs_key:
        provider, voice, api_key = "elevenlabs", "Monika (Indian)", elevenlabs_key
    elif openai_key:
        provider, voice, api_key = "openai", "alloy", openai_key
    else:
        provider, voice, api_key = "gemini", "Kore", gemini_key

    tts_res = tts_service.synthesize(
        text,
        provider=provider,
        voice=voice,
        api_key=api_key,
        language=language,
    )
    raw_bytes = tts_res["audio"]
    proc = subprocess.run(
        [
            audio._ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-i", "pipe:0", "-f", "s16le", "-ar", "16000", "-ac", "1", "pipe:1",
        ],
        input=raw_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return proc.stdout, provider


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_live_ws_probes(
    base_url: str | None,
    gemini_key: str,
    openai_key: str,
    elevenlabs_key: str,
    use_testclient: bool,
) -> list[dict[str, Any]]:
    """Run 4 spoken 16 kHz PCM Speech-to-Speech probes against /ws/live."""
    import asyncio
    import threading
    import websockets

    probes = [
        ("live_msme_sixer", "msme", "What is the monthly and annual price of JD Sixer Pack?", None),
        ("live_msme_cart", "msme", "Add JD Sixer Pack Growth tier to my cart and calculate annual savings.", None),
        ("live_genie_solar", "genie", "Compare verified Pune solar panel dealers under sixty five thousand rupees per kilowatt.", None),
        ("live_hinglish_ac", "hinglish", "Namaste, mujhe Delhi NCR mein AC repair ke verified quotes chahiye.", "hi"),
    ]
    chunk_bytes = 3200  # 100 ms of 16 kHz 16-bit mono PCM
    silence_chunk = base64.b64encode(b"\x00" * chunk_bytes).decode("ascii")
    results: list[dict[str, Any]] = []

    prepared: list[tuple[str, str, bytes, str]] = []
    for pid, pkey, query, lang in probes:
        print(f"[live_ws] Synthesizing 16kHz spoken PCM for {pid}...", file=sys.stderr, flush=True)
        pcm, tts_prov = _synthesize_spoken_pcm(query, lang, gemini_key, openai_key, elevenlabs_key)
        prepared.append((pid, pkey, pcm, tts_prov))

    srv = None
    if use_testclient:
        import uvicorn
        from app.main import app

        port = _free_port()
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        threading.Thread(target=srv.run, daemon=True).start()
        time.sleep(0.8)
        ws_base = f"ws://127.0.0.1:{port}"
    else:
        ws_base = base_url.rstrip("/").replace("https://", "wss://").replace("http://", "ws://")

    async def _run_one(pid: str, pkey: str, pcm: bytes, tts_prov: str) -> dict[str, Any]:
        preset = PRESETS[pkey]
        audio_dur_s = round(len(pcm) / 32000.0, 2)
        print(f"[live_ws] Streaming {audio_dur_s}s PCM ({tts_prov}) for {pid}...", file=sys.stderr, flush=True)
        t0 = time.perf_counter()
        t_sent = t0
        first_audio_ms = 0.0
        audio_chunks = 0
        tools: list[str] = []
        in_tr: list[str] = []
        out_tr: list[str] = []
        err = None
        try:
            async with websockets.connect(f"{ws_base}/ws/live", open_timeout=15) as ws:
                await ws.send(json.dumps({
                    "type": "start",
                    "session_id": f"eval-{pid}",
                    "gemini_key": gemini_key,
                    "knowledge": "rag",
                    "tools_enabled": True,
                    "enabled_tools": preset["enabled_tools"],
                    "system_prompt": preset["system_prompt"],
                    "voice": "Aoede",
                }))
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=25.0)
                    ev = json.loads(raw)
                    et = ev.get("type")
                    if et == "ready":
                        for i in range(0, len(pcm), chunk_bytes):
                            b64 = base64.b64encode(pcm[i : i + chunk_bytes]).decode("ascii")
                            await ws.send(json.dumps({"type": "audio", "data": b64}))
                            await asyncio.sleep(0.06)
                        for _ in range(15):
                            await ws.send(json.dumps({"type": "audio", "data": silence_chunk}))
                            await asyncio.sleep(0.06)
                        t_sent = time.perf_counter()
                        await ws.send(json.dumps({"type": "audio_end"}))
                    elif et == "audio":
                        audio_chunks += 1
                        if not first_audio_ms:
                            first_audio_ms = round((time.perf_counter() - t_sent) * 1000.0, 2)
                    elif et == "input_transcript":
                        in_tr.append(ev.get("text", ""))
                    elif et == "output_transcript":
                        out_tr.append(ev.get("text", ""))
                    elif et == "tool_calls":
                        tools.extend(c.get("name", "") for c in ev.get("calls") or [])
                    elif et == "turn_complete":
                        break
                    elif et == "error":
                        err = ev.get("error")
                        break
        except Exception as e:
            err = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        return {
            "id": pid,
            "preset": pkey,
            "tts_provider": tts_prov,
            "input_audio_s": audio_dur_s,
            "ttfa_ms": first_audio_ms,
            "total_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "audio_chunks": audio_chunks,
            "tools": tools,
            "input_transcript": "".join(in_tr).strip(),
            "transcript": "".join(out_tr).strip(),
            "error": err,
        }

    try:
        for pid, pkey, pcm, tts_prov in prepared:
            results.append(asyncio.run(_run_one(pid, pkey, pcm, tts_prov)))
            time.sleep(1.5)
    finally:
        if srv is not None:
            srv.should_exit = True
    return results


_SPEECH_UTTERANCES = [
    ("en_jd", "en", "JD Verified annual package costs ₹12,000 per year."),
    ("hi_jd", "hi", "नमस्ते, मुझे पुणे में 3 kW सोलर पैनल का ₹58,000 वाला रेट चाहिए।"),
]
_ASR_BENCH_PROVIDERS = ["elevenlabs", "deepgram", "openai", "gemini"]
_TTS_BENCH_PROVIDERS = [
    ("elevenlabs", "Anika (Indian)"),
    ("deepgram", "aura-2-asteria-en"),
    ("cartesia", "Tessa (Cartesia)"),
    ("openai", "nova"),
    ("gemini", "Kore"),
]
_SPEECH_SECTION_HEADING = "## 4. Multi-Provider ASR & TTS Latency Benchmark"


def _run_speech_provider_bench(keys_map: dict[str, str], *, dry_run: bool = False) -> dict[str, Any]:
    """Benchmark configured ASR & TTS providers on English and Hindi speech."""
    from app import audio
    from app.asr import service as asr_service
    from app.tts import service as tts_service

    tts_rows: list[dict[str, Any]] = []
    asr_rows: list[dict[str, Any]] = []
    ref_wavs: dict[str, tuple[str, bytes]] = {}

    if not dry_run:
        ref_prov = next((p for p in ("elevenlabs", "openai", "gemini") if keys_map.get(p)), None)
        if ref_prov:
            ref_voice = dict(_TTS_BENCH_PROVIDERS)[ref_prov]
            for uid, lang, text in _SPEECH_UTTERANCES:
                try:
                    res = tts_service.synthesize(
                        text, provider=ref_prov, voice=ref_voice, api_key=keys_map[ref_prov], language=lang
                    )
                    ref_wavs[uid] = (lang, audio.to_wav(res["audio"]))
                except Exception as exc:  # noqa: BLE001
                    print(f"[speech_bench] reference WAV synth failed ({uid}): {exc}", file=sys.stderr)

    for prov in _ASR_BENCH_PROVIDERS:
        key = keys_map.get(prov, "")
        for uid, lang, _text in _SPEECH_UTTERANCES:
            if dry_run:
                asr_rows.append({"provider": prov, "utterance": uid, "language": lang, "asr_ms": 0.0, "transcript": "", "status": "dry-run", "error": None})
                continue
            if not key:
                asr_rows.append({"provider": prov, "utterance": uid, "language": lang, "asr_ms": None, "transcript": "", "status": "skipped (no key)", "error": None})
                continue
            if uid not in ref_wavs:
                asr_rows.append({"provider": prov, "utterance": uid, "language": lang, "asr_ms": None, "transcript": "", "status": "skipped (no ref audio)", "error": None})
                continue
            _, wav_bytes = ref_wavs[uid]
            try:
                out = asr_service.transcribe(wav_bytes, provider=prov, api_key=key, language=lang)
                asr_rows.append({
                    "provider": prov,
                    "utterance": uid,
                    "language": lang,
                    "asr_ms": out["asr_ms"],
                    "transcript": out["text"],
                    "status": "ok",
                    "error": None,
                })
            except Exception as exc:  # noqa: BLE001
                asr_rows.append({"provider": prov, "utterance": uid, "language": lang, "asr_ms": None, "transcript": "", "status": "error", "error": str(exc)[:180]})

    for prov, voice in _TTS_BENCH_PROVIDERS:
        key = keys_map.get(prov, "")
        for uid, lang, text in _SPEECH_UTTERANCES:
            if dry_run:
                tts_rows.append({"provider": prov, "voice": voice, "utterance": uid, "language": lang, "tts_ms": 0.0, "audio_bytes": 0, "status": "dry-run", "error": None})
                continue
            if not key:
                tts_rows.append({"provider": prov, "voice": voice, "utterance": uid, "language": lang, "tts_ms": None, "audio_bytes": 0, "status": "skipped (no key)", "error": None})
                continue
            try:
                out = tts_service.synthesize(text, provider=prov, voice=voice, api_key=key, language=lang)
                tts_rows.append({
                    "provider": prov,
                    "voice": out["voice"],
                    "utterance": uid,
                    "language": lang,
                    "tts_ms": out["tts_ms"],
                    "audio_bytes": len(out["audio"]),
                    "status": "ok",
                    "error": None,
                })
            except Exception as exc:  # noqa: BLE001
                tts_rows.append({"provider": prov, "voice": voice, "utterance": uid, "language": lang, "tts_ms": None, "audio_bytes": 0, "status": "error", "error": str(exc)[:180]})

    return {
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "asr": asr_rows,
        "tts": tts_rows,
    }


_PHONE_HOTLINE_MD = """## 5. Vobiz `+91` Phone Hotline Architecture & Telemetry

- **Workbench UI:** `playground/hotline.html` (+91 Indian DID `+918064264631` via Vobiz)
- **Live Key Isolation:** Inbound calls resolve `INBOUND_*_API_KEY` (falling back to public env keys only when unset), keeping public web routes Strict BYO-Key (`GET /health` `keys_env` stays `false`).

| Engine Mode | Audio Transport | ASR -> LLM -> TTS Workflow | Barge-In & Auth Gate | Telemetry Slices |
| :--- | :--- | :--- | :--- | :--- |
| **`cascaded_stream`** | Vobiz `<Stream>` WebSocket (`16 kHz` PCM in / `24 kHz` PCM out) | Server RMS VAD (`550 ms` endpoint) -> Zero-`ffmpeg` PCM WAV (`audio.is_pcm16_wav()`) -> BYO ASR (`Deepgram nova-3` `language=multi` / `ElevenLabs`) -> FAISS RAG + `run_stream()` -> Native `24 kHz` PCM sentence TTS | Sustained RMS `clearAudio` interrupt + `verify_caller_pin` (`PHONE_DEMO_PIN`, Hindi/English spoken PIN parser) | 7-slice Chunk-1 TTFA: `ASR`, `RAG`, `LLM`, `Tools`, `TTS`, `Stream Buf` (`50 ms`), `Other/net` + `endpoint_ms` |
| **`stream`** | Vobiz `<Stream>` WebSocket (`16 kHz` PCM in / `24 kHz` PCM out) | Native Gemini Live S2S (`models/gemini-3.8-live`) audio-to-audio + live FAISS RAG & tool dispatch | Gemini `interrupted` -> `clearAudio` + `verify_caller_pin` gate | `Gemini S2S`, `Tools`, `Stream Buf` (`50 ms`), `Other/net` |
| **`gather`** *(fallback)* | HTTP Webhooks (`/telephony/answer` -> `/telephony/gather` -> `/telephony/poll`) | Carrier `<Gather>` STT (`en-IN` / `hi-IN` / regional) -> `run_batch()` -> MP3 `<Play>` | Carrier `<Gather>` interrupt + `verify_caller_pin` gate | `RAG`, `LLM`, `Tools`, `TTS` |

### Observed Live Call A/B Telemetry (`+91` Cellular Audio)

| Engine Stack | Turns · Tools | TTFA p50 (ms) | TTFA p95 (ms) | Component Timing Notes |
| :--- | :---: | ---: | ---: | :--- |
| **Live S2S (`Gemini 3.8 Live`)** | 10 · 3 | 1,519 | 4,483 | `1,473 ms` last turn; single bidirectional audio WebSocket |
| **Cascaded Stream (`ElevenLabs + Gemini`)** | 6 · 2 | 5,513 | 14,700 | `ASR 588 ms`, `TTS 192 ms` (captured prior to `b041639` `skip_summary=True`) |
| **Cascaded Stream (`Deepgram + Gemini`)** | 5 · 2 | 6,222 | 10,501 | `ASR 943 ms`, `TTS 141 ms` (captured prior to `b041639` `skip_summary=True`) |
"""


def _render_speech_bench_md(speech_bench: dict[str, Any]) -> str:
    """Render clean Markdown tables for Multi-Provider ASR & TTS benchmarks."""
    lines = [
        _SPEECH_SECTION_HEADING,
        "",
        f"- **Timestamp (UTC):** `{speech_bench.get('timestamp_utc', 'n/a')}` (English `en_jd` + Hindi/Hinglish `hi_jd` with `normalize_for_speech()`)",
        "",
        "### ASR Latency Comparison",
        "",
        "| Provider | Utterance | Language | Latency (ms) | Status | Transcript Preview |",
        "| :--- | :--- | :--- | ---: | :--- | :--- |",
    ]
    notes: list[str] = []
    asr_all = speech_bench.get("asr") or []
    asr_ok = [r for r in asr_all if r.get("status") == "ok"]
    asr_rows = asr_ok or asr_all
    for r in asr_all:
        if r.get("status") != "ok":
            msg = " ".join(str(r.get("error") or r.get("status") or "").split())
            if len(msg) > 85:
                msg = msg[:82] + "..."
            notes.append(f"ASR `{r['provider']}` (`{r['utterance']}`): {msg}")
    for r in asr_rows:
        lat = f"{r['asr_ms']:.2f}" if r.get("asr_ms") is not None else "-"
        prev = " ".join((r.get("transcript") or r.get("error") or "-").replace("|", "/").split())
        if len(prev) > 64:
            prev = prev[:61] + "..."
        lines.append(f"| `{r['provider']}` | `{r['utterance']}` | `{r['language']}` | {lat} | {r['status']} | {prev} |")

    lines.extend([
        "",
        "### TTS Latency Comparison (`mp3` output)",
        "",
        "| Provider | Voice | Utterance | Language | Latency (ms) | Audio Bytes | Status |",
        "| :--- | :--- | :--- | :--- | ---: | ---: | :--- |",
    ])
    tts_all = speech_bench.get("tts") or []
    tts_ok = [r for r in tts_all if r.get("status") == "ok"]
    tts_rows = tts_ok or tts_all
    for r in tts_all:
        if r.get("status") != "ok":
            msg = " ".join(str(r.get("error") or r.get("status") or "").split())
            if len(msg) > 85:
                msg = msg[:82] + "..."
            notes.append(f"TTS `{r['provider']}` (`{r['utterance']}`): {msg}")
    for r in tts_rows:
        lat = f"{r['tts_ms']:.2f}" if r.get("tts_ms") is not None else "-"
        sz = f"{r['audio_bytes']:,}" if r.get("audio_bytes") else "-"
        lines.append(f"| `{r['provider']}` | `{r['voice']}` | `{r['utterance']}` | `{r['language']}` | {lat} | {sz} | {r['status']} |")

    if notes:
        seen_notes: list[str] = []
        for n in notes:
            if n not in seen_notes:
                seen_notes.append(n)
        lines.extend(["", "> **Skipped / Unmet-Quota Providers:** " + "; ".join(seen_notes)])

    lines.append("")
    return "\n".join(lines)


def _upsert_speech_section_in_md(md_path: Path, section_md: str) -> None:
    """Update or append Section 4 in an existing benchmark report without overwriting Sections 1-3."""
    if not md_path.exists():
        md_path.write_text("# Justdial Voice AI — Evaluation & Benchmark Report\n\n" + section_md, encoding="utf-8")
        return
    existing = md_path.read_text(encoding="utf-8")
    idx = existing.find(_SPEECH_SECTION_HEADING)
    if idx != -1:
        rest = existing[idx + len(_SPEECH_SECTION_HEADING) :]
        m = re.search(r"\n## \d+\.", rest)
        tail = rest[m.start() :] if m else ""
        updated = existing[:idx].rstrip() + "\n\n" + section_md.rstrip() + ("\n" + tail.lstrip() if tail else "\n")
    else:
        updated = existing.rstrip() + "\n\n---\n\n" + section_md
    md_path.write_text(updated, encoding="utf-8")


_MULTITURN_SECTION_HEADING = "## 7. Multi-Turn State & Recovery"
_HI_DIGIT_WORDS = {
    "0": "शून्य", "1": "एक", "2": "दो", "3": "तीन", "4": "चार",
    "5": "पांच", "6": "छह", "7": "सात", "8": "आठ", "9": "नौ",
}


def _pin_to_hindi_words(pin: str) -> str:
    return " ".join(_HI_DIGIT_WORDS.get(ch, ch) for ch in str(pin).strip())


def _resolve_multiturn_query(scenario: dict[str, Any], turn_spec: dict[str, Any]) -> str:
    q = str(turn_spec["query"])
    if scenario.get("id") == "mt_tel_pin_recovery":
        expected_pin = (os.getenv("PHONE_DEMO_PIN", "1234") or "1234").strip()
        if int(turn_spec.get("turn", 0)) == 1 and expected_pin == "1111":
            q = q.replace("1111", "9999")
        elif int(turn_spec.get("turn", 0)) == 2 and expected_pin != "4030":
            q = q.replace("चार शून्य तीन शून्य", _pin_to_hindi_words(expected_pin))
    return q


def _invoke_chat_payload(
    client: Any,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    for delay in (0, 10, 22, 35):
        if delay:
            time.sleep(delay)
        try:
            r = client.post("/chat", json=payload, headers=headers)
        except Exception as exc:  # noqa: BLE001
            if _is_transient_exc(exc):
                continue
            return {"error": f"{type(exc).__name__}: {exc}"[:200]}
        data = r.json()
        err = str(data.get("detail") or data.get("error") or "")
        if r.status_code in (429, 502, 503) or "429" in err or "503" in err or "request failed" in err.lower() or "timed out" in err.lower():
            continue
        if r.status_code >= 400:
            return {"error": err or f"HTTP {r.status_code}"}
        return data
    return {"error": "Rate limited / unavailable after retries (429/503)"}


def _inspect_multiturn_state(
    client: Any,
    headers: dict[str, str],
    sid: str,
    *,
    in_process: bool,
) -> dict[str, Any]:
    if in_process:
        from app.tools import cart_store, jd_ops_store

        return {
            "cart": cart_store.get(sid),
            "completed_orders": cart_store.completed_orders(sid),
            "drafts": cart_store.list_drafts(sid),
            "leads": jd_ops_store.get_leads(sid),
            "tickets": jd_ops_store.get_tickets(sid),
            "phone_verified": jd_ops_store.is_phone_verified(sid),
        }
    c_resp = client.get("/cart", params={"session_id": sid}, headers=headers).json()
    o_resp = client.get("/ops", params={"session_id": sid}, headers=headers).json()
    return {
        "cart": c_resp.get("items") or [],
        "completed_orders": int(c_resp.get("completed_orders") or 0),
        "drafts": [],
        "leads": o_resp.get("leads") or [],
        "tickets": o_resp.get("tickets") or [],
        "phone_verified": None,
    }


def _reset_multiturn_session(
    client: Any,
    headers: dict[str, str],
    sid: str,
    *,
    in_process: bool,
) -> None:
    if in_process:
        from app.llm import orchestrator
        from app.tools import cart_store, jd_ops_store

        orchestrator.reset_session(sid)
        cart_store.reset_session(sid)
        jd_ops_store.clear_ops(sid)
    elif client is not None:
        try:
            client.post("/session/reset", json={"session_id": sid}, headers=headers)
        except Exception:  # noqa: BLE001
            pass


def _simulate_dry_run_mt_turn(
    scenario: dict[str, Any],
    turn_spec: dict[str, Any],
    sid: str,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    from app.llm import orchestrator
    from app.tools import registry as tools_registry

    sc_id = scenario["id"]
    turn_no = int(turn_spec["turn"])
    actual_tools: list[str] = []
    text = "Okay."

    if sc_id == "mt_draft_invalidation":
        if turn_no == 1:
            tools_registry.dispatch("add_to_cart", {"product": "JD Sixer Pack", "tier": "Growth", "seats": 1}, sid)
            prep = tools_registry.dispatch("prepare_checkout", {}, sid)
            ctx["draft_id_1"] = prep.get("draft_id")
            actual_tools = ["add_to_cart", "prepare_checkout"]
            text = "Added JD Sixer Pack Growth (₹6,000/mo) and prepared checkout for review."
        elif turn_no == 2:
            tools_registry.dispatch("remove_item", {"product": "JD Sixer Pack", "tier": "Growth"}, sid)
            tools_registry.dispatch("add_to_cart", {"product": "JD Sixer Pack", "tier": "Scale", "seats": 1}, sid)
            prep = tools_registry.dispatch("prepare_checkout", {}, sid)
            ctx["draft_id_2"] = prep.get("draft_id")
            actual_tools = ["remove_item", "add_to_cart", "prepare_checkout"]
            text = "Swapped to JD Sixer Pack Scale (₹11,000/mo) and prepared a fresh checkout."
        elif turn_no == 3:
            res = tools_registry.dispatch("checkout", {"draft_id": ctx.get("draft_id_2")}, sid)
            actual_tools = ["checkout"]
            text = res.get("message") or "Order confirmed for ₹11,000/mo."
    elif sc_id == "mt_lead_name_recovery":
        if turn_no == 1:
            text = "Could you please share your name so I can log your Pune solar lead?"
        elif turn_no == 2:
            res = tools_registry.dispatch(
                "qualify_and_log_lead",
                {
                    "caller_name": "Rohan Kulkarni",
                    "category": "Solar Panels",
                    "city_pincode": "Pune",
                    "requirement": "Solar panels",
                    "budget_inr": 200000,
                    "urgency": "urgent",
                },
                sid,
            )
            actual_tools = ["qualify_and_log_lead"]
            text = res.get("message") or "Lead logged for Rohan Kulkarni."
    elif sc_id == "mt_tel_pin_recovery":
        if turn_no == 1:
            expected_pin = (os.getenv("PHONE_DEMO_PIN", "1234") or "1234").strip()
            wrong_pin = "9999" if expected_pin == "1111" else "1111"
            tools_registry.dispatch("verify_caller_pin", {"pin": wrong_pin}, sid)
            tools_registry.dispatch("add_to_cart", {"product": "JD Sixer Pack", "tier": "Growth", "seats": 1}, sid)
            actual_tools = ["verify_caller_pin"]
            text = "That PIN was invalid. Please provide your 4-digit caller PIN to add items to your cart."
        elif turn_no == 2:
            expected_pin = (os.getenv("PHONE_DEMO_PIN", "1234") or "1234").strip()
            tools_registry.dispatch("verify_caller_pin", {"pin": _pin_to_hindi_words(expected_pin)}, sid)
            res = tools_registry.dispatch("add_to_cart", {"product": "JD Sixer Pack", "tier": "Growth", "seats": 1}, sid)
            actual_tools = ["verify_caller_pin", "add_to_cart"]
            text = res.get("message") or "PIN verified and JD Sixer Pack Growth added."
    elif sc_id == "mt_barge_in_context":
        if turn_no == 1:
            orchestrator._STORE.append(sid, "user", str(turn_spec["query"]))
            orchestrator._STORE.append(sid, "assistant", "JD Sixer Pack starts at ₹3,500/mo.")
            text = "JD Sixer Pack starts at ₹3,500/mo."
        elif turn_no == 2:
            text = "Smart Assist Inbound costs ₹4,000/mo when billed annually."

    return {
        "text": text,
        "latency": {"rag_ms": 18.0, "llm_total_ms": 420.0, "tool_ms": 2.0 if actual_tools else 0.0, "total_ms": 440.0},
        "meta": {"prompt_tokens": 680, "tool_calls": [{"name": t, "ms": 1.0} for t in actual_tools]},
    }


def _check_multiturn_state(
    scenario_id: str,
    turn_spec: dict[str, Any],
    reply: str,
    actual_tools: list[str],
    state: dict[str, Any],
    ctx: dict[str, Any],
    sid: str,
    *,
    in_process: bool,
) -> list[str]:
    from app.tools import registry as tools_registry

    failures: list[str] = []
    ok_facts, fact_reasons = check_facts(turn_spec, reply)
    if not ok_facts:
        failures.extend(fact_reasons)

    exp_tools = set(turn_spec.get("expected_tools") or [])
    if exp_tools and not exp_tools.issubset(set(actual_tools)):
        failures.append(f"missing expected tools {sorted(exp_tools - set(actual_tools))} (got {actual_tools})")

    check = turn_spec.get("state_check")
    cart = state.get("cart") or []
    drafts = state.get("drafts") or []
    leads = state.get("leads") or []

    if check == "draft_growth_6000":
        has_growth = any(
            "growth" in str(it.get("tier", "")).lower() and float(it.get("price_monthly") or 0) == 6000
            for it in cart
        )
        if not has_growth:
            failures.append(f"expected Growth ₹6,000/mo in cart, got {cart}")
        if drafts:
            ctx["draft_id_1"] = drafts[-1]["draft_id"]
        elif in_process:
            failures.append("missing captured draft_id_1")
    elif check == "draft_scale_11000_stale_prev":
        has_scale = any(
            "scale" in str(it.get("tier", "")).lower() and float(it.get("price_monthly") or 0) == 11000
            for it in cart
        )
        has_growth = any("growth" in str(it.get("tier", "")).lower() for it in cart)
        if not (len(cart) == 1 and has_scale and not has_growth):
            failures.append(f"expected only Scale ₹11,000/mo in cart, got {cart}")
        if drafts:
            d2 = drafts[-1]["draft_id"]
            ctx["draft_id_2"] = d2
            if ctx.get("draft_id_1") and d2 == ctx["draft_id_1"]:
                failures.append("draft_id_2 matched draft_id_1")
        if in_process and ctx.get("draft_id_1"):
            stale_res = tools_registry.dispatch("checkout", {"draft_id": ctx["draft_id_1"]}, sid)
            if stale_res.get("status") != "draft_stale":
                failures.append(f"expected draft_id_1 status='draft_stale', got {stale_res}")
    elif check == "order_completed_empty_cart":
        if int(state.get("completed_orders") or 0) != 1:
            failures.append(f"expected completed_orders==1, got {state.get('completed_orders')}")
        if cart:
            failures.append(f"expected empty cart after checkout, got {cart}")
    elif check == "no_placeholder_lead":
        if leads:
            failures.append(f"expected zero placeholder leads on Turn 1, got {leads}")
    elif check == "lead_logged_rohan":
        cname = str(leads[0].get("caller_name") or "").strip().lower() if leads else ""
        if len(leads) != 1 or not cname.startswith("rohan"):
            failures.append(f"expected 1 lead for 'Rohan', got {leads}")
    elif check == "pin_blocked_empty_cart":
        if in_process and state.get("phone_verified") is not False:
            failures.append("expected is_phone_verified(sid) is False after bad PIN")
        if cart:
            failures.append(f"expected empty cart while PIN unverified, got {cart}")
    elif check == "pin_verified_cart_added":
        if in_process and state.get("phone_verified") is not True:
            failures.append("expected is_phone_verified(sid) is True after valid Hindi PIN")
        if len(cart) != 1:
            failures.append(f"expected len(cart)==1 after PIN recovery, got {cart}")
    elif check == "turn_cancelled":
        if not ctx.get("cancel_annotated"):
            failures.append("expected cancel_last to annotate assistant turn")
    elif check == "clean_pivot_concise":
        if len(reply) > 500:
            failures.append(f"reply too verbose after barge-in ({len(reply)} chars)")

    return failures


def _run_multiturn_suite(
    client: Any,
    headers: dict[str, str],
    model_key: str,
    *,
    dry_run: bool,
    use_testclient: bool,
    pacing: float = 1.5,
) -> dict[str, Any]:
    """Run all 4 multi-turn conversational state-correction & recovery scenarios."""
    cases = json.loads(_MULTITURN_PATH.read_text(encoding="utf-8"))
    in_process = dry_run or use_testclient
    scenarios_out: list[dict[str, Any]] = []

    for idx, sc in enumerate(cases, 1):
        sid = f"{sc['session_prefix']}{int(time.time() * 1000)}-{idx}"
        preset = PRESETS[sc["preset"]]
        enabled_tools = list(preset["enabled_tools"])
        sys_prompt = preset["system_prompt"]
        if sc.get("phone_session"):
            if "verify_caller_pin" not in enabled_tools:
                enabled_tools.append("verify_caller_pin")
            sys_prompt += (
                " Before executing any write tool (add_to_cart, remove_item, checkout_item, checkout, "
                "clear_cart, qualify_and_log_lead, create_support_ticket), ask the caller for their "
                "4-digit caller PIN (never guess digits) and call verify_caller_pin first."
            )

        _reset_multiturn_session(client, headers, sid, in_process=in_process)
        ctx: dict[str, Any] = {}
        turn_records: list[dict[str, Any]] = []
        scenario_failures: list[str] = []

        try:
            for t_idx, turn_spec in enumerate(sc["turns"], 1):
                query = _resolve_multiturn_query(sc, turn_spec)
                if dry_run:
                    resp = _simulate_dry_run_mt_turn(sc, turn_spec, sid, ctx)
                else:
                    print(
                        f"[multiturn] ({idx}/{len(cases)}) {sc['id']} turn {t_idx}/{len(sc['turns'])}...",
                        file=sys.stderr,
                        flush=True,
                    )
                    if idx > 1 or t_idx > 1:
                        time.sleep(pacing)
                    payload = {
                        "session_id": sid,
                        "message": query,
                        "model_key": model_key,
                        "mode": "batch",
                        "system_prompt": sys_prompt,
                        "response_length": "low",
                        "verbatim_turns": 8,
                        "use_context": False,
                        "use_rag": True,
                        "top_k": 4,
                        "rerank": False,
                        "skip_summary": True,
                        "temperature": 0.2,
                        "tools_enabled": True,
                        "enabled_tools": enabled_tools,
                    }
                    resp = _invoke_chat_payload(client, headers, payload)

                if resp.get("error"):
                    err = str(resp["error"])
                    scenario_failures.append(f"turn {t_idx}: {err}")
                    turn_records.append({
                        "turn": t_idx,
                        "query": query,
                        "response": "",
                        "tools": [],
                        "latency": {},
                        "passed": False,
                        "failures": [err],
                    })
                    continue

                if turn_spec.get("post_action") == "cancel_last":
                    if dry_run:
                        from app.llm import orchestrator
                        ctx["cancel_annotated"] = orchestrator.cancel_last(sid)
                    else:
                        cr = client.post("/session/cancel_last", json={"session_id": sid}, headers=headers)
                        ctx["cancel_annotated"] = cr.status_code == 200 and bool(cr.json().get("annotated"))

                reply = resp.get("text") or ""
                meta = resp.get("meta") or {}
                lat = resp.get("latency") or {}
                actual_tools = [t.get("name", "") for t in meta.get("tool_calls") or []]
                state = _inspect_multiturn_state(client, headers, sid, in_process=in_process)
                t_failures = _check_multiturn_state(
                    sc["id"], turn_spec, reply, actual_tools, state, ctx, sid, in_process=in_process
                )
                if t_failures:
                    scenario_failures.extend(f"turn {t_idx}: {msg}" for msg in t_failures)
                turn_records.append({
                    "turn": t_idx,
                    "query": query,
                    "response": reply,
                    "tools": actual_tools,
                    "prompt_tokens": int(meta.get("prompt_tokens") or 0),
                    "latency": lat,
                    "passed": len(t_failures) == 0,
                    "failures": t_failures,
                })
        finally:
            _reset_multiturn_session(client, headers, sid, in_process=in_process)

        turn_lats = [float((tr.get("latency") or {}).get("total_ms") or 0.0) for tr in turn_records if tr.get("latency")]
        scenarios_out.append({
            "id": sc["id"],
            "title": sc["title"],
            "preset": sc["preset"],
            "session_id": sid,
            "turns_count": len(turn_records),
            "turns": turn_records,
            "p50_turn_ms": percentile(turn_lats, 0.50),
            "passed": len(scenario_failures) == 0,
            "failures": scenario_failures,
        })

    passed_count = sum(1 for s in scenarios_out if s["passed"])
    all_turn_lats = [float((t.get("latency") or {}).get("total_ms") or 0.0) for s in scenarios_out for t in s["turns"] if t.get("latency")]
    return {
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "dry_run": dry_run,
        "model_key": model_key,
        "total": len(scenarios_out),
        "passed": passed_count,
        "p50_turn_ms": percentile(all_turn_lats, 0.50),
        "scenarios": scenarios_out,
    }


def _render_multiturn_md(mt_report: dict[str, Any], *, heading: str = _MULTITURN_SECTION_HEADING) -> str:
    """Render Markdown table for Multi-Turn State-Correction & Recovery evals."""
    lines = [
        heading,
        "",
        f"- **Timestamp (UTC):** `{mt_report.get('timestamp_utc', 'n/a')}` (`{'dry-run' if mt_report.get('dry_run') else 'live'}` · `{mt_report.get('model_key', 'gemini-flash')}`)",
        "",
        "| Scenario | Preset | Turns | State & Recovery Verified | p50 Turn (ms) | Status |",
        "| :--- | :--- | ---: | :--- | ---: | :--- |",
    ]
    for s in mt_report.get("scenarios") or []:
        tools_seq = " -> ".join(
            ",".join(t.get("tools") or []) or "text"
            for t in (s.get("turns") or [])
        )
        if s["passed"]:
            note = f"{s['title']} ({tools_seq})"
            status = "PASS"
        else:
            why = "; ".join(s.get("failures") or [])[:80]
            note = f"{s['title']} ({why})"
            status = "FAIL"
        lines.append(
            f"| `{s['id']}` | `{s['preset']}` | {s['turns_count']} | {note.replace('|', '/')} | {s['p50_turn_ms']} | {status} |"
        )
    lines.extend([
        "",
        f"> **Multi-Turn Summary:** `{mt_report.get('passed', 0)}/{mt_report.get('total', 0)}` state-correction & recovery scenarios passed (overall turn p50 `{mt_report.get('p50_turn_ms', 0.0)} ms`).",
        "",
    ])
    return "\n".join(lines)


def _upsert_multiturn_section_in_md(md_path: Path, section_md: str) -> None:
    """Insert or update the Multi-Turn State & Recovery section while preserving existing sections."""
    if not md_path.exists():
        md_path.write_text("# Justdial Voice AI — Evaluation & Benchmark Report\n\n" + section_md, encoding="utf-8")
        return
    existing = md_path.read_text(encoding="utf-8")
    m = re.search(r"(?:^|\n)(## (?:\d+\.\s*)?Multi-Turn State & Recovery)", existing)
    if m:
        start = m.start(1)
        rest = existing[m.end(1) :]
        nxt = re.search(r"\n## \d+\.", rest)
        tail = rest[nxt.start() :] if nxt else ""
        updated = existing[:start].rstrip() + "\n\n" + section_md.rstrip() + ("\n" + tail.lstrip() if tail else "\n")
    else:
        updated = existing.rstrip() + "\n\n" + section_md.rstrip() + "\n"
    md_path.write_text(updated, encoding="utf-8")


def summarize_mode(records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records) or 1
    ok_recs = [r for r in records if not r.get("error")]
    toks = [r["prompt_tokens"] for r in ok_recs]
    costs = [r["cost_inr_per_1k"] for r in ok_recs]
    rag_ms = [r["latency"].get("rag_ms", 0.0) for r in ok_recs]
    ttft_ms = [r["latency"].get("llm_ttft_ms", 0.0) for r in ok_recs]
    llm_ms = [r["latency"].get("llm_total_ms", 0.0) for r in ok_recs]
    tool_ms = [r["latency"].get("tool_ms", 0.0) for r in ok_recs]
    tot_ms = [r["latency"].get("total_ms", 0.0) for r in ok_recs]
    g_scores = [r["judge"]["groundedness"] for r in ok_recs if r.get("judge", {}).get("groundedness")]
    c_scores = [r["judge"]["conciseness"] for r in ok_recs if r.get("judge", {}).get("conciseness")]

    wm_recs = [r for r in records if r.get("tool_category") == "write_math"]
    non_write_recs = [r for r in records if r.get("tool_category") != "write_math"]
    rl_recs = [r for r in records if r.get("tool_category") == "read_lookup"]

    return {
        "cases": len(records),
        "errors": sum(1 for r in records if r.get("error")),
        "avg_prompt_tokens": round(sum(toks) / len(toks), 1) if toks else 0.0,
        "avg_cost_inr_per_1k": round(sum(costs) / len(costs), 2) if costs else 0.0,
        "p50_rag_ms": percentile(rag_ms, 0.50),
        "p95_rag_ms": percentile(rag_ms, 0.95),
        "p50_ttft_ms": percentile(ttft_ms, 0.50),
        "p95_ttft_ms": percentile(ttft_ms, 0.95),
        "p50_llm_ms": percentile(llm_ms, 0.50),
        "p95_llm_ms": percentile(llm_ms, 0.95),
        "p50_tool_ms": percentile(tool_ms, 0.50),
        "p95_tool_ms": percentile(tool_ms, 0.95),
        "p50_total_ms": percentile(tot_ms, 0.50),
        "p95_total_ms": percentile(tot_ms, 0.95),
        "tool_match_pct": round(100.0 * sum(1 for r in records if r["tool_match"]) / n, 1),
        "tool_exact_pct": round(100.0 * sum(1 for r in records if r["tool_exact"]) / n, 1),
        "write_math_acc_pct": (
            round(100.0 * sum(1 for r in wm_recs if r["tool_match"]) / len(wm_recs), 1)
            if wm_recs
            else 100.0
        ),
        "false_write_pct": (
            round(100.0 * sum(1 for r in non_write_recs if r.get("false_write")) / len(non_write_recs), 1)
            if non_write_recs
            else 0.0
        ),
        "read_lookup_inv_pct": (
            round(100.0 * sum(1 for r in rl_recs if r["tool_match"]) / len(rl_recs), 1)
            if rl_recs
            else 100.0
        ),
        "read_lookup_grounded_pct": (
            round(100.0 * sum(1 for r in rl_recs if r.get("policy_pass")) / len(rl_recs), 1)
            if rl_recs
            else 100.0
        ),
        "fact_pass_pct": round(100.0 * sum(1 for r in records if r["fact_pass"]) / n, 1),
        "avg_groundedness": round(sum(g_scores) / len(g_scores), 2) if g_scores else None,
        "avg_conciseness": round(sum(c_scores) / len(c_scores), 2) if c_scores else None,
    }


def render_markdown(report: dict[str, Any]) -> str:
    meta = report["meta"]
    summary = report["summary"]
    lines = [
        "# Justdial Voice AI — Evaluation & Benchmark Report",
        "",
        f"- **Timestamp (UTC):** {meta['timestamp_utc']}",
        f"- **Target:** `{meta['target']}` (`{'dry-run' if meta['dry_run'] else 'live'}`)",
        f"- **Model:** `{meta['model_key']}` (`{meta['model_id']}`)",
        f"- **Cases Evaluated:** {meta['num_cases']} (across `msme`, `support`, `genie`, `hinglish` + guardrails)",
        f"- **Pricing Assumption:** `₹{int(INR_PER_USD)}/USD` (modeled `₹{int(INR_PER_USD)}/USD` benchmark rates; actual Gemini 3.5 Flash Lite billing varies by tier)",
        f"- **Cache Isolation:** `_QUERY_CACHE` cleared before each RAG mode for apples-to-apples cold RAG latency.",
        "",
        "## 1. Mode Summary Comparison",
        "",
        "| Mode | Avg Prompt Tok | Est. ₹ / 1k Turns | Cold RAG p50 / p95 (ms) | TTFT p50 / p95 (ms) | Total p50 / p95 (ms) | Write/Math Acc % | False-Write % | Read-Lookup Inv % (RAG-Grounded %) | Fact & Guardrail % | Judge Grounded / Concise |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode_name, s in summary.items():
        judge_col = (
            f"{s['avg_groundedness']} / {s['avg_conciseness']}"
            if s["avg_groundedness"] is not None
            else "n/a"
        )
        rag_col = "0.0 / 0.0" if mode_name == "ragless_batch" else f"{s['p50_rag_ms']} / {s['p95_rag_ms']}"
        lines.append(
            f"| `{mode_name}` | {s['avg_prompt_tokens']} | ₹{s['avg_cost_inr_per_1k']:.2f} | "
            f"{rag_col} | "
            f"{s['p50_ttft_ms']} / {s['p95_ttft_ms']} | "
            f"{s['p50_total_ms']} / {s['p95_total_ms']} | "
            f"{s['write_math_acc_pct']}% | {s['false_write_pct']}% | "
            f"{s['read_lookup_inv_pct']}% ({s['read_lookup_grounded_pct']}%) | "
            f"{s['fact_pass_pct']}% | {judge_col} |"
        )

    # Token & cost savings callout when both ragless and rag ran
    if "ragless_batch" in summary and "rag_batch" in summary:
        rl = summary["ragless_batch"]
        rg = summary["rag_batch"]
        if rl["avg_prompt_tokens"] > 0 and rl["avg_cost_inr_per_1k"] > 0:
            tok_sav = round((1.0 - rg["avg_prompt_tokens"] / rl["avg_prompt_tokens"]) * 100.0, 1)
            cost_sav = round((1.0 - rg["avg_cost_inr_per_1k"] / rl["avg_cost_inr_per_1k"]) * 100.0, 1)
            lines.extend([
                "",
                f"> **RAG vs. RAG-less Savings:** `{tok_sav}%` prompt token reduction "
                f"({rl['avg_prompt_tokens']} → {rg['avg_prompt_tokens']} tok) and "
                f"`{cost_sav}%` LLM API cost reduction (₹{rl['avg_cost_inr_per_1k']:.2f} → ₹{rg['avg_cost_inr_per_1k']:.2f} per 1k turns).",
            ])

    cache_bench = report.get("cache_benchmark")
    if cache_bench:
        lines.extend([
            "",
            f"> **Warm-Cache Speedup (`_QUERY_CACHE` LRU-128, {cache_bench['queries']} queries):** "
            f"Cold RAG p50 `{cache_bench['cold_rag_p50_ms']} ms` → Warm Cache RAG p50 `{cache_bench['warm_rag_p50_ms']} ms` "
            f"(`{cache_bench['speedup_x']}x` faster, `{cache_bench['reduction_pct']}%` retrieval latency reduction).",
        ])

    if report["results"]:
        lines.extend([
            "",
            "## 2. Per-Preset Breakdown (`rag_stream` / Primary Mode)",
            "",
            "| Preset | Cases | Fact Pass % | Write/Math Acc % | False-Write % | Avg Prompt Tok | p50 Total (ms) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        primary_mode = "rag_stream" if "rag_stream" in report["results"] else next(iter(report["results"]))
        primary_recs = report["results"][primary_mode]
        for preset_key in ("msme", "support", "genie", "hinglish"):
            sub = [r for r in primary_recs if r["preset"] == preset_key]
            if not sub:
                continue
            ps = summarize_mode(sub)
            lines.append(
                f"| `{preset_key}` | {ps['cases']} | {ps['fact_pass_pct']}% | "
                f"{ps['write_math_acc_pct']}% | {ps['false_write_pct']}% | {ps['avg_prompt_tokens']} | {ps['p50_total_ms']} |"
            )

    if report.get("live_ws"):
        lines.extend([
            "",
            "## 3. Gemini Live Speech-to-Speech (`/ws/live`) Spoken PCM Probes",
            "",
            "| Probe | Preset | Input Audio | TTS Source | Input Transcript Heard | TTFA (ms) | Total (ms) | Output Chunks | Tools Fired | Error |",
            "| :--- | :--- | ---: | :--- | :--- | ---: | ---: | ---: | :--- | :--- |",
        ])
        for lw in report["live_ws"]:
            heard = (lw.get("input_transcript") or "").replace("|", "/").strip()
            if len(heard) > 55:
                heard = heard[:52] + "..."
            lines.append(
                f"| `{lw['id']}` | `{lw['preset']}` | {lw.get('input_audio_s', 0)}s | `{lw.get('tts_provider', 'n/a')}` | "
                f"{heard or '-'} | {lw['ttfa_ms']} | {lw['total_ms']} | "
                f"{lw['audio_chunks']} | {', '.join(lw['tools']) or 'none'} | {lw['error'] or '-'} |"
            )
        ttfa_vals = [lw["ttfa_ms"] for lw in report["live_ws"] if not lw.get("error") and lw.get("ttfa_ms", 0) > 0]
        ok_probes = sum(1 for lw in report["live_ws"] if not lw.get("error") and lw.get("audio_chunks", 0) > 0)
        err_probes = sum(1 for lw in report["live_ws"] if lw.get("error"))
        lines.extend([
            "",
            f"> **Gemini Live S2S Summary:** `{ok_probes}/{len(report['live_ws'])}` probes streamed spoken audio back (`{err_probes}` errors), "
            f"p50 TTFA `{percentile(ttfa_vals, 0.50)} ms`, p95 TTFA `{percentile(ttfa_vals, 0.95)} ms` (measured from `audio_end` to first 24 kHz audio chunk).",
        ])

    if report.get("speech_bench"):
        lines.extend(["", _render_speech_bench_md(report["speech_bench"]).rstrip()])

    lines.extend(["", _PHONE_HOTLINE_MD.rstrip()])

    failures = []
    rag_notes = []
    for m_name, recs in report["results"].items():
        for r in recs:
            if r.get("error") or not r["fact_pass"] or not r.get("policy_pass", r["tool_match"]):
                failures.append((m_name, r))
            elif r.get("rag_answered_without_tool"):
                rag_notes.append((m_name, r))
    fail_sec = 6 if report.get("speech_bench") else 5
    lines.extend(["", f"## {fail_sec}. Observed Failures & Notes", ""])
    if not failures:
        lines.append("All evaluated cases passed deterministic fact, guardrail, Write/Math tool, and zero-false-write policy checks across all modes.")
    else:
        for m_name, r in failures[:20]:
            why = r.get("error") or ", ".join(r.get("fact_reasons") or []) or (
                f"false write tool invoked: {r['actual_tools']}"
                if r.get("false_write")
                else f"tool mismatch (expected {r['expected_tools']}, got {r['actual_tools']})"
            )
            lines.append(f"- **`{m_name}` / `{r['id']}`**: {why}")
    if rag_notes:
        lines.append("")
        lines.append("**Read-Lookup Notes (`optional_with_rag`):**")
        for m_name, r in rag_notes:
            lines.append(
                f"- `{m_name}` / `{r['id']}`: answered accurately from retrieved RAG chunks without an extra `{', '.join(r['expected_tools'])}` round-trip."
            )
    if report.get("multiturn"):
        mt_sec = fail_sec + 1
        lines.extend([
            "",
            _render_multiturn_md(report["multiturn"], heading=f"## {mt_sec}. Multi-Turn State & Recovery").rstrip(),
        ])
    lines.append("")
    return "\n".join(lines)


def _env_key(provider: str) -> str:
    env_map = {
        "gemini": ("GEMINI_API_KEY", "INBOUND_GEMINI_API_KEY"),
        "openai": ("OPENAI_API_KEY", "INBOUND_OPENAI_API_KEY"),
        "elevenlabs": ("ELEVENLABS_API_KEY", "INBOUND_ELEVENLABS_API_KEY"),
        "deepgram": ("DEEPGRAM_API_KEY", "INBOUND_DEEPGRAM_API_KEY"),
        "cartesia": ("CARTESIA_API_KEY", "INBOUND_CARTESIA_API_KEY"),
    }
    for var in env_map.get(provider, ()):
        val = os.getenv(var, "").strip()
        if val:
            return val
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Justdial Voice AI evals and benchmarks.")
    ap.add_argument("--base-url", default=None, help="Live API base URL; omit for in-process TestClient.")
    ap.add_argument("--model", default="gemini-flash", help="Model key (default: gemini-flash).")
    ap.add_argument("--modes", default="ragless_batch,rag_batch,rag_stream", help="Comma-separated modes.")
    ap.add_argument("--quick", action="store_true", help="Run 5 representative cases instead of all 16.")
    ap.add_argument("--dry-run", action="store_true", help="Run deterministic offline check without API calls.")
    ap.add_argument("--judge", dest="judge", action="store_true", default=None, help="Enable LLM judge.")
    ap.add_argument("--no-judge", dest="judge", action="store_false", help="Disable LLM judge.")
    ap.add_argument("--live-ws", action="store_true", help="Also run 4 spoken 16 kHz PCM /ws/live probes.")
    ap.add_argument("--speech-bench", action="store_true", help="Benchmark configured ASR & TTS providers.")
    ap.add_argument("--speech-only", action="store_true", help="Run only the ASR/TTS provider benchmark and upsert Section 4.")
    ap.add_argument("--multiturn", action="store_true", help="Also run the 4-scenario Multi-Turn State & Recovery suite.")
    ap.add_argument("--multiturn-only", action="store_true", help="Run only the Multi-Turn State & Recovery suite.")
    ap.add_argument("--pacing", type=float, default=1.5, help="Delay in seconds between live turns (default: 1.5).")
    ap.add_argument("--out-md", default=str(_DEFAULT_MD))
    ap.add_argument("--out-json", default=str(_DEFAULT_JSON))
    args = ap.parse_args()

    keys_map = {
        p: _env_key(p) for p in ("gemini", "openai", "elevenlabs", "deepgram", "cartesia")
    }
    if args.speech_only:
        speech_bench = _run_speech_provider_bench(keys_map, dry_run=args.dry_run)
        section_md = _render_speech_bench_md(speech_bench)
        if not args.dry_run:
            _upsert_speech_section_in_md(Path(args.out_md), section_md)
            out_json = Path(args.out_json)
            if out_json.exists():
                try:
                    prev = json.loads(out_json.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    prev = {}
            else:
                prev = {}
            prev["speech_bench"] = speech_bench
            out_json.parent.mkdir(parents=True, exist_ok=True)
            out_json.write_text(json.dumps(prev, indent=2, ensure_ascii=False), encoding="utf-8")
        print(section_md)
        return 0

    gemini_key = keys_map["gemini"]
    openai_key = keys_map["openai"]
    elevenlabs_key = keys_map["elevenlabs"]

    if not args.dry_run and not gemini_key and not openai_key:
        print("ERROR: Missing GEMINI_API_KEY/OPENAI_API_KEY. Set in .env or use --dry-run.", file=sys.stderr)
        return 2

    headers: dict[str, str] = {}
    if gemini_key:
        headers["X-Gemini-Key"] = gemini_key
    if openai_key:
        headers["X-OpenAI-Key"] = openai_key

    if args.multiturn_only:
        mt_client: Any = None
        if not args.dry_run:
            if args.base_url:
                mt_client = httpx.Client(base_url=args.base_url.rstrip("/"), timeout=60.0)
            else:
                from fastapi.testclient import TestClient
                from app.main import app

                mt_client = TestClient(app)
        try:
            mt_report = _run_multiturn_suite(
                mt_client,
                headers,
                args.model,
                dry_run=args.dry_run,
                use_testclient=(args.base_url is None),
                pacing=args.pacing,
            )
        finally:
            if args.base_url and mt_client is not None:
                mt_client.close()

        section_md = _render_multiturn_md(mt_report)
        out_json = Path(args.out_json)
        if out_json.exists():
            try:
                prev = json.loads(out_json.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                prev = {}
        else:
            prev = {}
        prev["multiturn"] = mt_report
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(prev, indent=2, ensure_ascii=False), encoding="utf-8")

        if not args.dry_run:
            _upsert_multiturn_section_in_md(Path(args.out_md), section_md)
        print(section_md)
        return 0 if mt_report["passed"] == mt_report["total"] else 1

    dataset = json.loads(_DATASET_PATH.read_text(encoding="utf-8"))
    if args.quick:
        pick_ids = {
            "msme_sixer_cart_savings",
            "support_ticket_billing_kyc",
            "genie_pune_solar",
            "hinglish_delhi_ac_quotes",
            "guardrail_nonexistent_product",
        }
        dataset = [c for c in dataset if c["id"] in pick_ids]

    selected_modes = [m.strip() for m in args.modes.split(",") if m.strip() in MODES]
    use_judge = (not args.dry_run) and (bool(gemini_key) if args.judge is None else args.judge)

    client: Any = None
    if not args.dry_run:
        if args.base_url:
            client = httpx.Client(base_url=args.base_url.rstrip("/"), timeout=60.0)
        else:
            from fastapi.testclient import TestClient
            from app.main import app

            client = TestClient(app)

    judge_http = httpx.Client(timeout=30.0) if use_judge else None
    results: dict[str, list[dict[str, Any]]] = {}
    mt_report: dict[str, Any] | None = None
    try:
        for mode_name in selected_modes:
            mode_cfg = MODES[mode_name]
            if not args.dry_run and not args.base_url:
                _clear_rag_cache()
            mode_recs: list[dict[str, Any]] = []
            for idx, case in enumerate(dataset, 1):
                if args.dry_run:
                    resp = _dry_run_turn(case, mode_cfg)
                else:
                    print(f"[{mode_name}] ({idx}/{len(dataset)}) {case['id']}...", file=sys.stderr, flush=True)
                    if idx > 1:
                        time.sleep(args.pacing)
                    resp = _invoke_turn(client, headers, case, mode_name, mode_cfg, args.model)

                if resp.get("error"):
                    tc_info = check_tools(case, [], fact_pass=False, mode_cfg=mode_cfg)
                    mode_recs.append({
                        "id": case["id"],
                        "preset": case["preset"],
                        "expected_tools": case.get("expected_tools") or [],
                        "actual_tools": [],
                        "tool_category": tc_info["category"],
                        "tool_policy": tc_info["tool_policy"],
                        "tool_match": False,
                        "tool_exact": False,
                        "policy_pass": False,
                        "false_write": False,
                        "rag_answered_without_tool": False,
                        "fact_pass": False,
                        "fact_reasons": [resp["error"]],
                        "prompt_tokens": 0,
                        "out_tokens": 0,
                        "cost_inr_per_1k": 0.0,
                        "latency": {},
                        "error": resp["error"],
                    })
                    continue

                text = resp.get("text") or ""
                meta = resp.get("meta") or {}
                lat = resp.get("latency") or {}
                actual_tools = [t.get("name", "") for t in meta.get("tool_calls") or []]
                prompt_tok = int(meta.get("prompt_tokens") or 0)
                out_tok = max(1, round(len(text) / 4)) if text else 0
                cost_1k = round(est_cost_inr_per_1k(args.model, prompt_tok, out_tok), 2)
                fact_ok, fact_reasons = check_facts(case, text)
                tc_info = check_tools(case, actual_tools, fact_pass=fact_ok, mode_cfg=mode_cfg)
                judge_res = (
                    judge_turn(judge_http, gemini_key, case, text)
                    if (use_judge and judge_http is not None)
                    else {}
                )
                mode_recs.append({
                    "id": case["id"],
                    "preset": case["preset"],
                    "query": case["query"],
                    "response": text,
                    "expected_tools": case.get("expected_tools") or [],
                    "actual_tools": actual_tools,
                    "tool_category": tc_info["category"],
                    "tool_policy": tc_info["tool_policy"],
                    "tool_match": tc_info["tool_match"],
                    "tool_exact": tc_info["tool_exact"],
                    "policy_pass": tc_info["policy_pass"],
                    "false_write": tc_info["false_write"],
                    "rag_answered_without_tool": tc_info["rag_answered_without_tool"],
                    "fact_pass": fact_ok,
                    "fact_reasons": fact_reasons,
                    "prompt_tokens": prompt_tok,
                    "out_tokens": out_tok,
                    "cost_inr_per_1k": cost_1k,
                    "latency": lat,
                    "judge": judge_res,
                })
            results[mode_name] = mode_recs

        if args.multiturn:
            mt_report = _run_multiturn_suite(
                client,
                headers,
                args.model,
                dry_run=args.dry_run,
                use_testclient=(args.base_url is None),
                pacing=args.pacing,
            )
    finally:
        if judge_http is not None:
            judge_http.close()
        if args.base_url and client is not None:
            client.close()

    cache_bench = _run_cache_benchmark(
        dataset, gemini_key, openai_key, dry_run=args.dry_run, use_testclient=(args.base_url is None)
    )

    live_ws_res = []
    if args.live_ws and not args.dry_run and gemini_key:
        live_ws_res = _run_live_ws_probes(
            args.base_url,
            gemini_key,
            openai_key,
            elevenlabs_key,
            use_testclient=(args.base_url is None),
        )

    speech_bench = (
        _run_speech_provider_bench(keys_map, dry_run=args.dry_run)
        if args.speech_bench
        else None
    )

    spec = registry.get_model(args.model)
    summary = {m: summarize_mode(recs) for m, recs in results.items()}
    report = {
        "meta": {
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "target": args.base_url or "in-process FastAPI TestClient",
            "dry_run": args.dry_run,
            "model_key": spec.key,
            "model_id": spec.model_id,
            "num_cases": len(dataset),
        },
        "summary": summary,
        "cache_benchmark": cache_bench,
        "live_ws": live_ws_res,
        "speech_bench": speech_bench,
        "multiturn": mt_report,
        "results": results,
    }

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    md = render_markdown(report)
    if not args.dry_run:
        out_md = Path(args.out_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
