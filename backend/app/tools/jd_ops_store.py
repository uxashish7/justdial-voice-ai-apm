"""In-memory per-session CRM & support ops store (leads + tickets).

Modeled on cart_store.py: operations return new lists (no in-place mutation)
and store the updated list per session_id.
"""
from __future__ import annotations

_leads: dict[str, list[dict]] = {}
_tickets: dict[str, list[dict]] = {}
_phone_verified: dict[str, bool] = {}
_idempotent: dict[str, dict[tuple, dict]] = {}


def get_idempotent(session_id: str, key: tuple) -> dict | None:
    val = (_idempotent.get(session_id) or {}).get(key)
    return dict(val) if val else None


def save_idempotent(session_id: str, key: tuple, value: dict) -> None:
    _idempotent.setdefault(session_id, {})[key] = dict(value)


def get_leads(session_id: str) -> list[dict]:
    return list(_leads.get(session_id, []))


def add_lead(session_id: str, lead: dict) -> list[dict]:
    items = get_leads(session_id) + [dict(lead)]
    _leads[session_id] = items
    return list(items)


def get_tickets(session_id: str) -> list[dict]:
    return list(_tickets.get(session_id, []))


def add_ticket(session_id: str, ticket: dict) -> list[dict]:
    items = get_tickets(session_id) + [dict(ticket)]
    _tickets[session_id] = items
    return list(items)


def is_phone_verified(session_id: str) -> bool:
    return bool(_phone_verified.get(session_id, False))


def set_phone_verified(session_id: str, verified: bool = True) -> None:
    _phone_verified[session_id] = bool(verified)


def clear_ops(session_id: str) -> None:
    _leads[session_id] = []
    _tickets[session_id] = []
    _phone_verified.pop(session_id, None)
    _idempotent.pop(session_id, None)
