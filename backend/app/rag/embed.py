"""Profile-based embeddings behind one interface.

  gemini: Google gemini-embedding-2 (3072-d), no heavy deps.
  light:  OpenAI text-embedding-3-small (1536-d), no heavy deps.
  rich:   sentence-transformers all-MiniLM-L6-v2 (384-d), local, opt-in.

Vectors are L2-normalized so FAISS inner-product == cosine similarity.
"""
from __future__ import annotations

import os
import re
import time

import httpx
import numpy as np

from app import config

_OPENAI_EMBED_URL = "https://api.openai.com/v1/embeddings"
_LIGHT_MODEL = "text-embedding-3-small"
_RICH_MODEL = "all-MiniLM-L6-v2"
_GEMINI_MODEL = "gemini-embedding-2"
_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
_GEMINI_BATCH_URL = f"{_GEMINI_BASE}/{_GEMINI_MODEL}:batchEmbedContents"
_GEMINI_SINGLE_URL = f"{_GEMINI_BASE}/{_GEMINI_MODEL}:embedContent"
_TIMEOUT = httpx.Timeout(60.0, connect=10.0)

_st_model = None  # cached sentence-transformers model for the rich profile


def profile() -> str:
    return config.EMBEDDING_PROFILE


def model_label() -> str:
    p = profile()
    if p == "gemini":
        return _GEMINI_MODEL
    if p == "light":
        return _LIGHT_MODEL
    return _RICH_MODEL


def _normalize(arr: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (arr / norms).astype("float32")


def _openai_key(override: str | None) -> str:
    key = override or os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("OpenAI key required for the 'light' embedding profile.")
    return key


def _gemini_key(override: str | None) -> str:
    key = override or os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("Gemini key required for the 'gemini' embedding profile.")
    return key


def _embed_openai(texts: list[str], api_key: str | None) -> np.ndarray:
    key = _openai_key(api_key)
    vecs: list[list[float]] = []
    with httpx.Client(timeout=_TIMEOUT) as client:
        for i in range(0, len(texts), 256):  # batch to stay within request limits
            batch = texts[i:i + 256]
            r = client.post(
                _OPENAI_EMBED_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": _LIGHT_MODEL, "input": batch},
            )
            if r.status_code != 200:
                raise RuntimeError(f"OpenAI embeddings error {r.status_code}: {r.text[:200]}")
            vecs.extend(d["embedding"] for d in r.json()["data"])
    return _normalize(np.array(vecs, dtype="float32"))


def _retry_delay(r: httpx.Response, default: float) -> float:
    m = re.search(r"retry in ([0-9.]+)s|\"retryDelay\":\s*\"([0-9.]+)s\"", r.text)
    if m:
        val = m.group(1) or m.group(2)
        return min(65.0, max(1.0, float(val) + 1.0))
    return default


def _is_daily_quota(r: httpx.Response) -> bool:
    txt = r.text.lower()
    return "per day" in txt or bool(re.search(r"retry in \d+[hm]", txt))


def _post_with_retry(client: httpx.Client, url: str, key: str, json_body: dict) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(5):
        try:
            r = client.post(url, params={"key": key}, json=json_body)
            last_exc = None
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt == 4:
                raise
            time.sleep(2.0 * (attempt + 1))
            continue
        if r.status_code not in (429, 503) or attempt == 4:
            return r
        if r.status_code == 429 and _is_daily_quota(r):
            return r
        time.sleep(_retry_delay(r, 15.0 * (attempt + 1)))
    if last_exc is not None:
        raise last_exc
    return r


def _embed_gemini_single(client: httpx.Client, text: str, key: str) -> list[float]:
    r = _post_with_retry(
        client,
        _GEMINI_SINGLE_URL,
        key,
        {"model": f"models/{_GEMINI_MODEL}", "content": {"parts": [{"text": text}]}},
    )
    if r.status_code != 200:
        raise RuntimeError(f"Gemini embeddings error {r.status_code}: {r.text[:200]}")
    return r.json()["embedding"]["values"]


def _embed_gemini(texts: list[str], api_key: str | None) -> np.ndarray:
    key = _gemini_key(api_key)
    vecs: list[list[float]] = []
    with httpx.Client(timeout=_TIMEOUT) as client:
        for i in range(0, len(texts), 50):
            batch = texts[i:i + 50]
            payload = {
                "requests": [
                    {"model": f"models/{_GEMINI_MODEL}", "content": {"parts": [{"text": t}]}}
                    for t in batch
                ]
            }
            r = _post_with_retry(client, _GEMINI_BATCH_URL, key, payload)
            if r.status_code == 200:
                vecs.extend(e["values"] for e in r.json()["embeddings"])
            elif r.status_code in (400, 404, 405):
                for t in batch:
                    vecs.append(_embed_gemini_single(client, t, key))
            else:
                raise RuntimeError(f"Gemini embeddings error {r.status_code}: {r.text[:200]}")
    return _normalize(np.array(vecs, dtype="float32"))


def _embed_rich(texts: list[str]) -> np.ndarray:
    global _st_model
    if _st_model is None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as e:
            raise RuntimeError(
                "EMBEDDING_PROFILE=rich needs 'sentence-transformers'. "
                "Install it or switch to the 'light' profile."
            ) from e
        _st_model = SentenceTransformer(_RICH_MODEL)
    arr = np.asarray(_st_model.encode(texts, batch_size=64, show_progress_bar=False), dtype="float32")
    return _normalize(arr)


def embed_texts(texts: list[str], api_key: str | None = None) -> np.ndarray:
    if not texts:
        return np.zeros((0, 1), dtype="float32")
    p = profile()
    if p == "gemini":
        return _embed_gemini(texts, api_key)
    if p == "light":
        return _embed_openai(texts, api_key)
    return _embed_rich(texts)


def embed_query(text: str, api_key: str | None = None) -> np.ndarray:
    return embed_texts([text], api_key)[0]
