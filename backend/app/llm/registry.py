"""Model registry: logical names -> (provider, model id, label).

The frontend lists these; only models whose provider key is present are usable.
Response-length presets live here too so the orchestrator and UI agree.
"""
from __future__ import annotations

from dataclasses import dataclass

from app import config


@dataclass(frozen=True)
class ModelSpec:
    key: str          # logical id used by the API/frontend
    provider: str     # "openai" | "gemini"
    model_id: str     # the real model id sent to the provider
    label: str        # human label for the UI


MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("gemini-flash", "gemini", "gemini-3.5-flash-lite", "Gemini - flash lite (3.5)"),
    ModelSpec("gemini-pro", "gemini", "gemini-3.1-pro-preview", "Gemini - pro (3.1 preview)"),
    ModelSpec("openai-lite", "openai", "gpt-4o-mini", "OpenAI - lite (gpt-4o-mini)"),
    ModelSpec("openai-heavy", "openai", "gpt-4o", "OpenAI - heavyweight (gpt-4o)"),
)

_BY_KEY = {m.key: m for m in MODELS}

# The cheap model used for background summarization of aged-out history.
SUMMARIZER_KEY = "gemini-flash"

# Response length -> (max output tokens, prompt guidance appended to system).
LENGTH_PRESETS = {
    "low": (130, "Answer in 1-2 short sentences. Be direct."),
    "medium": (400, "Answer concisely in a short paragraph."),
    "high": (1000, "Answer thoroughly, with detail and structure where useful."),
}


def get_model(key: str) -> ModelSpec:
    if key not in _BY_KEY:
        raise ValueError(f"unknown model '{key}'. Known: {list(_BY_KEY)}")
    return _BY_KEY[key]


def available_models(keys: dict[str, str] | None = None) -> list[dict]:
    """Models annotated with whether their provider key is present (env or BYO header)."""
    return [
        {
            "key": m.key,
            "label": m.label,
            "provider": m.provider,
            "available": config.key_present(m.provider) or bool((keys or {}).get(m.provider)),
        }
        for m in MODELS
    ]
