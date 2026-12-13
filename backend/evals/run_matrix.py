"""Automated 3-Journey + 18-Product Test Matrix Runner with Business ROI Unit Economics.

Usage (from backend/):
  .venv/bin/python -m evals.run_matrix --dry-run
  .venv/bin/python -m evals.run_matrix --journey merchant --family voice-ai
  .venv/bin/python -m evals.run_matrix --model gemini-flash --knowledge rag --pacing 1.5
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import config  # noqa: E402
from app.llm import registry  # noqa: E402
from evals.run_eval import (  # noqa: E402
    INR_PER_USD,
    MODEL_PRICING_USD_PER_M,
    PRESETS,
    check_facts,
    check_tools,
    est_cost_inr_per_1k,
    percentile,
)

_MATRIX_PATH = Path(__file__).resolve().parent / "matrix_cases.json"
_DEFAULT_OUT = Path(__file__).resolve().parent / "matrix_last_run.json"


def compute_unit_economics(
    model_key: str,
    prompt_tokens: int,
    out_tokens: int,
    mrr_inr: float | int | None,
) -> dict[str, Any]:
    """Compute per-turn ₹ API cost, ₹/1k turns, and % of Product MRR with safe zero/None guards."""
    est_1k = est_cost_inr_per_1k(model_key, prompt_tokens, out_tokens)
    api_cost_inr = est_1k / 1000.0
    if mrr_inr is None:
        return {
            "prompt_tokens": prompt_tokens,
            "out_tokens": out_tokens,
            "api_cost_inr": round(api_cost_inr, 6),
            "est_inr_per_1k_turns": round(est_1k, 4),
            "mrr_inr": None,
            "cost_pct_of_mrr": None,
            "roi_label": "Platform Op",
        }
    if float(mrr_inr) <= 0.0:
        return {
            "prompt_tokens": prompt_tokens,
            "out_tokens": out_tokens,
            "api_cost_inr": round(api_cost_inr, 6),
            "est_inr_per_1k_turns": round(est_1k, 4),
            "mrr_inr": 0,
            "cost_pct_of_mrr": None,
            "roi_label": f"₹0 Free SKU (RAG keeps cost ~₹{api_cost_inr:.3f})",
        }
    pct = (api_cost_inr / float(mrr_inr)) * 100.0
    return {
        "prompt_tokens": prompt_tokens,
        "out_tokens": out_tokens,
        "api_cost_inr": round(api_cost_inr, 6),
        "est_inr_per_1k_turns": round(est_1k, 4),
        "mrr_inr": mrr_inr,
        "cost_pct_of_mrr": round(pct, 6),
        "roi_label": f"{pct:.5f}% of MRR",
    }


def tool_status_label(tcheck: dict[str, Any]) -> str:
    if tcheck.get("false_write"):
        return "False-Write"
    if tcheck.get("tool_match"):
        return "Pass"
    if tcheck.get("rag_answered_without_tool"):
        return "RAG-Grounded"
    return "Fail"


def load_matrix_cases(
    journey: str | None = None,
    family: str | None = None,
) -> dict[str, Any]:
    data = json.loads(_MATRIX_PATH.read_text(encoding="utf-8"))
    cases = list(data.get("cases") or [])
    if journey:
        j = journey.strip().lower()
        cases = [c for c in cases if (c.get("journey_id") or "").lower() == j]
    if family:
        f = family.strip().lower()
        cases = [c for c in cases if (c.get("family_id") or "").lower() == f]
    data["cases"] = cases
    return data


def _invoke_matrix_case(
    client: Any,
    headers: dict[str, str],
    case: dict[str, Any],
    knowledge: str,
    model_key: str,
) -> dict[str, Any]:
    preset = PRESETS.get(case.get("preset") or "msme", PRESETS["msme"])
    sid = f"eval-matrix-{knowledge}-{case['id']}-{int(time.time() * 1000)}"
    payload = {
        "session_id": sid,
        "message": case["query"],
        "model_key": model_key,
        "mode": "batch",
        "system_prompt": preset["system_prompt"],
        "response_length": "low",
        "verbatim_turns": 6,
        "use_context": knowledge == "ragless",
        "use_rag": knowledge == "rag",
        "top_k": 4,
        "rerank": False,
        "temperature": 0.2,
        "tools_enabled": True,
        "enabled_tools": preset["enabled_tools"],
    }
    for delay in (0, 8, 18, 30):
        if delay:
            time.sleep(delay)
        r = client.post("/chat", json=payload, headers=headers)
        data = r.json()
        err = str(data.get("detail") or data.get("error") or "")
        if r.status_code in (429, 502, 503) or "429" in err or "503" in err:
            continue
        if r.status_code >= 400:
            return {"error": err or f"HTTP {r.status_code}"}
        return data
    return {"error": "Rate limited / unavailable after retries (429/503)"}


def _dry_run_case(case: dict[str, Any], knowledge: str) -> dict[str, Any]:
    exp = case.get("expected_tools") or []
    all_tok = case.get("must_contain_all") or []
    any_tok = case.get("must_contain_any") or []
    pieces = [*all_tok]
    if any_tok:
        pieces.append(any_tok[0])
    if not pieces:
        pieces.append(f"Verified details for {case['name']}.")
    prompt_tok = 14600 if knowledge == "ragless" else 720
    rag_ms = 0.0 if knowledge == "ragless" else 18.5
    llm_ms = 680.0
    tool_ms = 2.5 if exp else 0.0
    return {
        "text": " ".join(pieces),
        "latency": {
            "rag_ms": rag_ms,
            "llm_ttft_ms": llm_ms,
            "llm_total_ms": llm_ms,
            "tool_ms": tool_ms,
            "total_ms": round(rag_ms + llm_ms + tool_ms, 2),
        },
        "meta": {
            "prompt_tokens": prompt_tok,
            "tool_calls": [{"name": t, "ms": 1.2} for t in exp],
        },
    }


def run_matrix(args: argparse.Namespace) -> dict[str, Any]:
    matrix = load_matrix_cases(journey=args.journey, family=args.family)
    cases = matrix["cases"]
    if not cases:
        raise ValueError("No matrix cases match the selected --journey / --family filter.")

    spec = registry.get_model(args.model)
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("INBOUND_GEMINI_API_KEY") or ""
    openai_key = os.getenv("OPENAI_API_KEY") or ""
    if not args.dry_run and spec.provider == "gemini" and not gemini_key:
        raise RuntimeError("Missing GEMINI_API_KEY (or INBOUND_GEMINI_API_KEY) for live matrix run.")
    if not args.dry_run and spec.provider == "openai" and not openai_key:
        raise RuntimeError("Missing OPENAI_API_KEY for live matrix run.")

    headers = {}
    if gemini_key:
        headers["X-Gemini-Key"] = gemini_key
    if openai_key:
        headers["X-OpenAI-Key"] = openai_key

    client_ctx = None
    if args.dry_run:
        client = None
    elif args.base_url:
        client = httpx.Client(base_url=args.base_url.rstrip("/"), timeout=90.0)
    else:
        from fastapi.testclient import TestClient
        from app.main import app
        client_ctx = TestClient(app)
        client = client_ctx.__enter__()

    mode_cfg = {"use_rag": args.knowledge == "rag", "use_context": args.knowledge == "ragless"}
    results: list[dict[str, Any]] = []
    try:
        for idx, case in enumerate(cases):
            if args.dry_run:
                res = _dry_run_case(case, args.knowledge)
            else:
                if idx > 0 and args.pacing > 0:
                    time.sleep(args.pacing)
                res = _invoke_matrix_case(client, headers, case, args.knowledge, args.model)

            err = res.get("error")
            reply = res.get("text") or ""
            lat = res.get("latency") or {}
            meta = res.get("meta") or {}
            prompt_tok = int(meta.get("prompt_tokens") or 0)
            out_tok = max(1, round(len(reply) / 4)) if reply else 0
            actual_tools = [t["name"] for t in (meta.get("tool_calls") or []) if "name" in t]

            if err:
                fact_pass, fact_reasons = False, [f"error: {err}"]
                tcheck = {
                    "tool_match": False,
                    "policy_pass": False,
                    "false_write": False,
                    "rag_answered_without_tool": False,
                }
                tstatus = "Fail"
            else:
                fact_pass, fact_reasons = check_facts(case, reply)
                tcheck = check_tools(case, actual_tools, fact_pass=fact_pass, mode_cfg=mode_cfg)
                tstatus = tool_status_label(tcheck)

            econ = compute_unit_economics(args.model, prompt_tok, out_tok, case.get("mrr_inr"))
            results.append({
                "id": case["id"],
                "name": case["name"],
                "item_type": case["item_type"],
                "journey_id": case["journey_id"],
                "journey": case["journey"],
                "family_id": case.get("family_id"),
                "family_label": case.get("family_label"),
                "product_id": case.get("product_id"),
                "model_key": spec.key,
                "model_id": spec.model_id,
                "knowledge": args.knowledge,
                "actual_tools": actual_tools,
                "tool_status": tstatus,
                "policy_pass": bool(tcheck["policy_pass"]),
                "fact_pass": fact_pass,
                "fact_reasons": fact_reasons,
                "total_ms": round(float(lat.get("total_ms") or 0.0), 2),
                "rag_ms": round(float(lat.get("rag_ms") or 0.0), 2),
                "error": err,
                **econ,
            })
    finally:
        if client_ctx is not None:
            client_ctx.__exit__(None, None, None)
        elif client is not None:
            client.close()

    total_p50 = percentile([r["total_ms"] for r in results if not r["error"]], 0.50)
    rag_p50 = percentile([r["rag_ms"] for r in results if not r["error"]], 0.50)
    passed = sum(1 for r in results if r["fact_pass"] and r["policy_pass"] and not r["error"])
    report = {
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "dry_run": args.dry_run,
        "model_key": spec.key,
        "model_id": spec.model_id,
        "knowledge": args.knowledge,
        "summary": {
            "total_cases": len(results),
            "passed_cases": passed,
            "pass_rate_pct": round((passed / len(results)) * 100.0, 1) if results else 0.0,
            "total_p50_ms": total_p50,
            "rag_p50_ms": rag_p50,
            "avg_cost_inr_per_1k": round(
                sum(r["est_inr_per_1k_turns"] for r in results) / len(results), 2
            ) if results else 0.0,
        },
        "results": results,
    }
    _DEFAULT_OUT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def print_report(report: dict[str, Any]) -> None:
    s = report["summary"]
    print(
        f"\nJustdial 3-Journey Matrix ({'DRY-RUN' if report['dry_run'] else 'LIVE'}) · "
        f"model={report['model_key']} ({report['model_id']}) · knowledge={report['knowledge']}"
    )
    print(
        f"Passed: {s['passed_cases']}/{s['total_cases']} ({s['pass_rate_pct']}%) · "
        f"Total p50={s['total_p50_ms']}ms · RAG p50={s['rag_p50_ms']}ms · "
        f"Avg Cost=₹{s['avg_cost_inr_per_1k']}/1k turns\n"
    )
    by_group: dict[str, list[dict[str, Any]]] = {}
    for row in report["results"]:
        grp = (
            f"{row['journey']} -> {row['family_label']}"
            if row["journey_id"] == "merchant"
            else row["journey"]
        )
        by_group.setdefault(grp, []).append(row)

    for grp, rows in by_group.items():
        print(f"=== {grp} ({len(rows)}) ===")
        for r in rows:
            tools_txt = ", ".join(r["actual_tools"]) if r["actual_tools"] else "(none)"
            print(
                f"  - {r['name']} [{r['item_type']}] | model={r['model_key']} | "
                f"tools={tools_txt} ({r['tool_status']}) | fact={'PASS' if r['fact_pass'] else 'FAIL'} | "
                f"₹{r['est_inr_per_1k_turns']}/1k | {r['roi_label']} | {r['total_ms']}ms"
            )
    print(f"\nSaved raw matrix JSON -> {_DEFAULT_OUT}")


def main() -> None:
    p = argparse.ArgumentParser(description="Run Justdial 3-journey + 18-product test matrix.")
    p.add_argument("--dry-run", action="store_true", help="Zero-API deterministic fixture run.")
    p.add_argument("--journey", choices=["consumer", "merchant", "support"], default=None)
    p.add_argument("--family", default=None, help="Filter by category family_id (e.g. voice-ai).")
    p.add_argument("--model", default="gemini-flash", help="Single model key (default gemini-flash).")
    p.add_argument("--knowledge", choices=["rag", "ragless"], default="rag")
    p.add_argument("--pacing", type=float, default=1.5, help="Delay in seconds between live turns.")
    p.add_argument("--base-url", default=None, help="Optional remote base URL instead of TestClient.")
    args = p.parse_args()
    rep = run_matrix(args)
    print_report(rep)


if __name__ == "__main__":
    main()
