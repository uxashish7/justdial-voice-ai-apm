"""RAG query service: embed -> FAISS search -> optional rerank, with a latency
breakdown, plus the data the visualization needs.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

import numpy as np

from app.rag import embed, index, rerank as reranker

POOL_MULTIPLIER = 3   # candidates fetched before rerank = k * this (min 12)
_QUERY_CACHE_MAX = 128
_QUERY_CACHE: OrderedDict[tuple[str, str, str], np.ndarray] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _require_embed_key(api_key: str | None) -> None:
    """Enforce BYO-key / env-key presence before serving cached embeddings."""
    p = embed.profile()
    if p == "gemini":
        embed._gemini_key(api_key)
    elif p == "light":
        embed._openai_key(api_key)


def _cached_embed_query(text: str, api_key: str | None) -> np.ndarray:
    _require_embed_key(api_key)
    cache_key = (embed.profile(), embed.model_label(), text.strip().lower())
    with _CACHE_LOCK:
        if cache_key in _QUERY_CACHE:
            _QUERY_CACHE.move_to_end(cache_key)
            return _QUERY_CACHE[cache_key]
    vec = embed.embed_query(text, api_key)
    with _CACHE_LOCK:
        _QUERY_CACHE[cache_key] = vec
        _QUERY_CACHE.move_to_end(cache_key)
        while len(_QUERY_CACHE) > _QUERY_CACHE_MAX:
            _QUERY_CACHE.popitem(last=False)
    return vec


def resolve_key(keys: dict[str, str] | None) -> str | None:
    """Return the provider API key required by the active embedding profile."""
    if not keys:
        return None
    p = embed.profile()
    if p == "gemini":
        return keys.get("gemini") or None
    if p == "light":
        return keys.get("openai") or None
    return None


def ensure_built(api_key: str | None = None) -> dict:
    if not index.is_built():
        return index.build(api_key)
    return index.status()


def _format_context(results: list[dict]) -> str:
    return "\n\n".join(
        f"[{r['doc']} - {r['heading']}]\n{r['text']}" for r in results
    )


def query(text: str, k: int = 4, do_rerank: bool = False, api_key: str | None = None) -> dict:
    """Retrieve top-k chunks for `text`. Returns results + latency + context string."""
    timing: dict[str, float] = {}

    t0 = time.perf_counter()
    qvec = _cached_embed_query(text, api_key)
    timing["embed_ms"] = (time.perf_counter() - t0) * 1000.0

    pool = max(k * POOL_MULTIPLIER, 12) if do_rerank else k
    t0 = time.perf_counter()
    candidates = index.search(qvec, pool)
    timing["search_ms"] = (time.perf_counter() - t0) * 1000.0

    if do_rerank:
        t0 = time.perf_counter()
        results = reranker.rerank(text, candidates, k, api_key)
        timing["rerank_ms"] = (time.perf_counter() - t0) * 1000.0
    else:
        results = candidates[:k]
        timing["rerank_ms"] = 0.0

    timing["rag_ms"] = round(sum(timing.values()), 2)
    for key in timing:
        timing[key] = round(timing[key], 2)

    return {
        "results": results,
        "context": _format_context(results),
        "latency": timing,
        "qvec": qvec,
        "k": k,
        "reranked": do_rerank,
    }


def query_with_viz(text: str, k: int = 4, do_rerank: bool = False, api_key: str | None = None) -> dict:
    """As query(), plus the query's 2D point and the retrieved chunk ids for the
    visualization to highlight."""
    res = query(text, k, do_rerank, api_key)
    point = index.project_query(res["qvec"])
    res.pop("qvec", None)
    return {
        **res,
        "query_point": point,
        "retrieved_ids": [r["id"] for r in res["results"]],
    }
