"""In-memory per-session CRM & support ops store (leads + tickets).

Modeled on cart_store.py: operations return new lists (no in-place mutation)
and store the updated list per session_id.
"""
from __future__ import annotations

_leads: dict[str, list[dict]] = {}
_tickets: dict[str, list[dict]] = {}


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


def clear_ops(session_id: str) -> None:
    _leads[session_id] = []
    _tickets[session_id] = []
