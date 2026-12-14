"""In-memory per-session cart, mirroring the site cart shape so it can later sync
to localStorage `jd_cart`.

Item shape: {product_id, product_name, tier, seats, price_monthly, price_annual_monthly}

Operations return new lists (no in-place mutation) and store the new list.
"""
from __future__ import annotations

import time

_carts: dict[str, list[dict]] = {}
_revisions: dict[str, int] = {}
_drafts: dict[str, dict[str, dict]] = {}
_committed_drafts: dict[str, dict[str, dict]] = {}
_order_counts: dict[str, int] = {}


def completed_orders(session_id: str) -> int:
    return int(_order_counts.get(session_id, 0))


def record_single_checkout(session_id: str) -> None:
    _order_counts[session_id] = completed_orders(session_id) + 1


def get(session_id: str) -> list[dict]:
    return list(_carts.get(session_id, []))


def get_revision(session_id: str) -> int:
    return int(_revisions.get(session_id, 0))


def _set(session_id: str, items: list[dict]) -> list[dict]:
    _carts[session_id] = items
    _revisions[session_id] = get_revision(session_id) + 1
    return list(items)


def create_draft(session_id: str, draft: dict, ttl_sec: float = 300.0) -> dict:
    stored = {**draft, "expires_at": time.time() + ttl_sec}
    _drafts.setdefault(session_id, {})[stored["draft_id"]] = stored
    return dict(stored)


def get_draft(session_id: str, draft_id: str) -> dict | None:
    d = (_drafts.get(session_id) or {}).get(draft_id)
    return dict(d) if d else None


def list_drafts(session_id: str) -> list[dict]:
    return [dict(d) for d in (_drafts.get(session_id) or {}).values()]


def latest_valid_draft(session_id: str) -> dict | None:
    rev = get_revision(session_id)
    now = time.time()
    for d in reversed(list((_drafts.get(session_id) or {}).values())):
        if int(d.get("revision", -1)) == rev and now <= float(d.get("expires_at") or 0):
            return dict(d)
    return None


def get_committed_draft(session_id: str, draft_id: str) -> dict | None:
    c = (_committed_drafts.get(session_id) or {}).get(draft_id)
    return dict(c) if c else None


def save_committed_draft(session_id: str, draft_id: str, result: dict) -> None:
    _committed_drafts.setdefault(session_id, {})[draft_id] = dict(result)
    _order_counts[session_id] = completed_orders(session_id) + 1
    if session_id in _drafts:
        _drafts[session_id].pop(draft_id, None)
    clear(session_id)


def clear(session_id: str) -> list[dict]:
    return _set(session_id, [])


def reset_session(session_id: str) -> None:
    clear(session_id)
    _order_counts.pop(session_id, None)
    _drafts.pop(session_id, None)
    _committed_drafts.pop(session_id, None)


def add(session_id: str, item: dict, seats: int) -> list[dict]:
    items = get(session_id)
    idx = next(
        (i for i, it in enumerate(items)
         if it["product_id"] == item["product_id"] and it["tier"] == item["tier"]),
        None,
    )
    if idx is None:
        items = items + [{**item, "seats": seats}]
    else:
        merged = {**items[idx], "seats": items[idx]["seats"] + seats}
        items = items[:idx] + [merged] + items[idx + 1:]
    return _set(session_id, items)


def find_index(session_id: str, product_id: str, tier: str | None) -> int | None:
    items = get(session_id)
    for i, it in enumerate(items):
        if it["product_id"] == product_id and (tier is None or it["tier"] == tier):
            return i
    return None


def remove_at(session_id: str, idx: int) -> tuple[dict, list[dict]]:
    items = get(session_id)
    removed = items[idx]
    items = items[:idx] + items[idx + 1:]
    _set(session_id, items)
    return removed, items
