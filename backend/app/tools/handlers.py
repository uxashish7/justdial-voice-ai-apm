"""The 14 tool handlers. Each takes (session_id, **args) and returns a JSON-safe
dict. Pricing is computed from catalog tiers; cart/ops state never mutates in place.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from functools import lru_cache

from app import config
from app.tools import cart_store as cart
from app.tools import catalog_data as cat
from app.tools import jd_ops_store as ops

ANNUAL_DISCOUNT_LABEL = "Annual plans receive a 20 percent discount."


def _money(v: float) -> str:
    return f"₹{v:,.0f}" if v == int(v) else f"₹{v:,.2f}"


def _line(it: dict) -> dict:
    monthly = it["price_monthly"] * it["seats"]
    annual_monthly = it["price_annual_monthly"] * it["seats"]
    return {
        "product": it["product_name"], "tier": it["tier"], "seats": it["seats"],
        "monthly": monthly, "annual_per_month": annual_monthly,
    }


def _cart_view(session_id: str) -> dict:
    items = cart.get(session_id)
    return {"items": [_line(i) for i in items],
            "count": sum(i["seats"] for i in items),
            "monthly_total": sum(i["price_monthly"] * i["seats"] for i in items)}


# ---- 1. cart total ----
def cart_total(session_id: str) -> dict:
    v = _cart_view(session_id)
    if not v["items"]:
        return {"empty": True, "message": "The cart is empty."}
    return {"monthly_total": v["monthly_total"], "items": v["items"], "count": v["count"],
            "message": f"Monthly total is {_money(v['monthly_total'])} across {len(v['items'])} package(s)."}


# ---- 2. add to cart ----
def add_to_cart(session_id: str, product: str, tier: str | None = None, seats: int = 1) -> dict:
    p = cat.resolve_product(product)
    if not p:
        return {"error": f"No product matches '{product}'."}
    t = cat.resolve_tier(p, tier)
    if not t:
        return {"error": f"No tier '{tier}' for {p['name']}."}
    seats = max(1, int(seats or 1))
    item = {
        "product_id": p["id"], "product_name": p["name"], "tier": t["name"],
        "price_monthly": float(t.get("priceMonthly") or 0),
        "price_annual_monthly": float(t.get("priceAnnualMonthly") or t.get("priceMonthly") or 0),
    }
    cart.add(session_id, item, seats)
    return {"added": {"product": p["name"], "tier": t["name"], "seats": seats},
            "cart": _cart_view(session_id),
            "message": f"Added {seats} seat(s) of {p['name']} ({t['name']})."}


# ---- 3. checkout whole cart ----
def checkout(session_id: str) -> dict:
    v = _cart_view(session_id)
    if not v["items"]:
        return {"error": "The cart is empty; nothing to check out."}
    order_id = _order_id(session_id, len(v["items"]))
    cart.clear(session_id)
    return {"order_id": order_id, "monthly_total": v["monthly_total"], "items": v["items"],
            "message": f"Order {order_id} confirmed: {_money(v['monthly_total'])}/mo. (Demo, no card charged.)"}


# ---- 4. annual-format pricing of the cart ----
def annual_pricing(session_id: str) -> dict:
    items = cart.get(session_id)
    if not items:
        return {"empty": True, "message": "The cart is empty."}
    annual_total = sum(i["price_annual_monthly"] * i["seats"] * 12 for i in items)
    annual_per_month = sum(i["price_annual_monthly"] * i["seats"] for i in items)
    return {"annual_total": annual_total, "billed_per_month_equivalent": annual_per_month,
            "note": ANNUAL_DISCOUNT_LABEL,
            "message": f"Paid annually, the cart is {_money(annual_total)}/year "
                       f"({_money(annual_per_month)}/mo equivalent)."}


# ---- 5. percentage savings annual vs monthly ----
def savings_annual_vs_monthly(session_id: str) -> dict:
    items = cart.get(session_id)
    if not items:
        return {"empty": True, "message": "The cart is empty."}
    monthly_year = sum(i["price_monthly"] * i["seats"] * 12 for i in items)
    annual_year = sum(i["price_annual_monthly"] * i["seats"] * 12 for i in items)
    saved = monthly_year - annual_year
    pct = (saved / monthly_year * 100) if monthly_year else 0.0
    return {"pay_monthly_per_year": monthly_year, "pay_annual_per_year": annual_year,
            "savings": saved, "savings_percent": round(pct, 1),
            "message": f"Paying annually saves {_money(saved)}/year ({pct:.0f}%) vs monthly."}


# ---- 6. sort products by price ----
def sort_products(order: str = "desc") -> dict:
    asc = str(order).lower().startswith("asc") or "increas" in str(order).lower()
    ranked = sorted(cat.products(), key=cat.starting_price, reverse=not asc)
    return {"order": "ascending" if asc else "descending",
            "products": [{"name": p["name"], "starting_price_monthly": cat.starting_price(p)} for p in ranked]}


# ---- 7. top-k most expensive products ----
def top_k_expensive(k: int = 5) -> dict:
    k = max(1, min(int(k or 5), len(cat.products())))
    ranked = sorted(cat.products(), key=cat.starting_price, reverse=True)[:k]
    return {"k": k, "products": [{"name": p["name"], "starting_price_monthly": cat.starting_price(p)} for p in ranked],
            "message": "Top " + str(k) + " by starting price: " +
                       ", ".join(f"{p['name']} ({_money(cat.starting_price(p))})" for p in ranked)}


# ---- 8. remove one item ----
def remove_item(session_id: str, product: str, tier: str | None = None) -> dict:
    p = cat.resolve_product(product)
    pid = p["id"] if p else product
    idx = cart.find_index(session_id, pid, tier)
    if idx is None:
        return {"error": f"{product} is not in the cart."}
    removed, _ = cart.remove_at(session_id, idx)
    return {"removed": removed["product_name"], "tier": removed["tier"], "cart": _cart_view(session_id),
            "message": f"Removed {removed['product_name']} ({removed['tier']}) from the cart."}


# ---- 9. checkout one item ----
def checkout_item(session_id: str, product: str, tier: str | None = None) -> dict:
    p = cat.resolve_product(product)
    pid = p["id"] if p else product
    idx = cart.find_index(session_id, pid, tier)
    if idx is None:
        return {"error": f"{product} is not in the cart."}
    removed, _ = cart.remove_at(session_id, idx)
    total = removed["price_monthly"] * removed["seats"]
    order_id = _order_id(session_id, 1)
    return {"order_id": order_id, "item": _line(removed), "monthly_total": total,
            "message": f"Checked out {removed['product_name']} ({removed['tier']}) - "
                       f"order {order_id}, {_money(total)}/mo. (Demo.)"}


# ---- 10. clear cart ----
def clear_cart(session_id: str) -> dict:
    n = len(cart.get(session_id))
    cart.clear(session_id)
    return {"cleared": n, "message": f"Cleared the cart ({n} line(s) removed)."}


# ---- 11. product info (grounding helper) ----
def product_info(product: str) -> dict:
    p = cat.resolve_product(product)
    if not p:
        return {"error": f"No product matches '{product}'."}
    return cat.product_summary(p)


def _order_id(session_id: str, n: int) -> str:
    h = abs(hash((session_id, n, len(cart.get(session_id))))) % (36 ** 6)
    base36 = ""
    while h:
        h, r = divmod(h, 36)
        base36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"[r] + base36
    return "JD-" + (base36 or "0").rjust(6, "0")[:6]


def _ops_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:6].upper()}"


_ISSUE_TYPES = ("kyc_onboarding", "billing_dispute", "listing_edit", "technical", "general")


@lru_cache(maxsize=1)
def _genie_listings() -> list[dict]:
    path = config.DATA_DIR / "jd_genie_listings.json"
    with path.open(encoding="utf-8") as fh:
        return list(json.load(fh).get("listings", []))


def _quote_range(it: dict) -> str:
    lo, hi, unit = it["quote_min_inr"], it["quote_max_inr"], it["quote_unit"]
    if lo == hi:
        return f"{_money(lo)} {unit}"
    return f"{_money(lo)} – {_money(hi)} {unit}"


_PLACEHOLDER_NAMES = frozenset({
    "", "caller", "customer", "user", "unknown", "na", "n/a",
    "none", "guest", "test", "ग्राहक", "पुणे ग्राहक",
})


def _is_placeholder_caller_name(name: str | None) -> bool:
    cleaned = " ".join(str(name or "").strip().split())
    low = cleaned.lower()
    if low in _PLACEHOLDER_NAMES:
        return True
    return low.endswith(" caller") or cleaned.endswith(" ग्राहक")


# ---- 12. qualify and log lead ----
def qualify_and_log_lead(
    session_id: str,
    caller_name: str,
    category: str,
    city_pincode: str,
    requirement: str,
    budget_inr: float | None = None,
    urgency: str = "normal",
) -> dict:
    if _is_placeholder_caller_name(caller_name):
        return {
            "missing_field": "caller_name",
            "error": (
                "Real caller name required. Politely ask the caller for their name first "
                "before calling qualify_and_log_lead—do not use generic placeholders."
            ),
        }
    budget_val = float(budget_inr) if budget_inr not in (None, "") else None
    urg = str(urgency or "normal").strip().lower()
    if urg not in ("normal", "high", "urgent", "immediate"):
        urg = "normal"
    intent_score = "High" if (urg in ("urgent", "high", "immediate") or budget_val is not None) else "Medium"
    lead = {
        "lead_id": _ops_id("JD-LD-"),
        "caller_name": str(caller_name).strip(),
        "category": str(category).strip(),
        "city_pincode": str(city_pincode).strip(),
        "requirement": str(requirement).strip(),
        "budget_inr": budget_val,
        "urgency": urg,
        "intent_score": intent_score,
    }
    ops.add_lead(session_id, lead)
    budget_txt = f" with budget {_money(budget_val)}" if budget_val is not None else ""
    return {
        **lead,
        "message": (
            f"Lead {lead['lead_id']} logged ({intent_score} intent) for {lead['caller_name']} — "
            f"{lead['category']} in {lead['city_pincode']}{budget_txt}."
        ),
    }


_PLACEHOLDER_BUSINESS_NAMES = frozenset({
    "", "caller business", "caller", "customer", "unknown", "na", "n/a", "none", "test", "ग्राहक",
})


def _is_placeholder_business_name(name: str | None) -> bool:
    cleaned = " ".join(str(name or "").strip().split())
    low = cleaned.lower()
    if low in _PLACEHOLDER_BUSINESS_NAMES:
        return True
    return low.endswith(" caller") or cleaned.endswith(" ग्राहक")


# ---- 13. create support ticket ----
def create_support_ticket(
    session_id: str,
    business_name: str,
    issue_type: str,
    summary: str,
    kyc_doc_type: str | None = None,
    callback_needed: bool = True,
) -> dict:
    if _is_placeholder_business_name(business_name):
        return {
            "missing_field": "business_name",
            "error": (
                "Real business name required. Ask the merchant for their business name first "
                "before calling create_support_ticket."
            ),
        }
    issue = str(issue_type or "general").strip().lower()
    if issue not in _ISSUE_TYPES:
        issue = "general"
    policy_note = (
        "Reviewed under Justdial's 7-day prepaid billing dispute policy."
        if issue == "billing_dispute"
        else None
    )
    ticket = {
        "ticket_id": _ops_id("JD-TKT-"),
        "business_name": str(business_name).strip(),
        "issue_type": issue,
        "summary": str(summary).strip(),
        "kyc_doc_type": str(kyc_doc_type).strip() if kyc_doc_type else None,
        "callback_needed": bool(callback_needed),
        "policy_note": policy_note,
    }
    ops.add_ticket(session_id, ticket)
    cb_txt = " A priority human callback is scheduled." if ticket["callback_needed"] else ""
    pol_txt = f" {policy_note}" if policy_note else ""
    return {
        **ticket,
        "message": (
            f"Support ticket {ticket['ticket_id']} created for {ticket['business_name']} "
            f"({issue}).{cb_txt}{pol_txt}"
        ),
    }


# ---- 14. lookup verified JD Genie quotes ----
def lookup_verified_quotes(
    category: str | None = None,
    city: str | None = None,
    max_price_inr: float | None = None,
    trust_only: bool = False,
    sort_by: str = "rating",
) -> dict:
    items = _genie_listings()
    if category:
        cq = str(category).strip().lower()
        tokens = [t for t in re.split(r"[^a-z0-9]+", cq) if len(t) >= 2]
        filtered = []
        for it in items:
            hay = " ".join([it["category"], it["category_label"], it["name"], it["notes"]]).lower()
            if cq in hay or (tokens and all(tok in hay for tok in tokens)):
                filtered.append(it)
        items = filtered
    if city:
        city_q = str(city).strip().lower()
        city_tokens = [t for t in re.split(r"[^a-z0-9]+", city_q) if len(t) >= 3]
        items = [
            it for it in items
            if city_q in it["city"].lower()
            or city_q in it["area"].lower()
            or (city_tokens and any(tok in it["city"].lower() or tok in it["area"].lower() for tok in city_tokens))
        ]
    if max_price_inr not in (None, ""):
        cap = float(max_price_inr)
        items = [it for it in items if float(it["quote_min_inr"]) <= cap]
    if bool(trust_only):
        items = [it for it in items if "jd trust" in it["badge"].lower()]

    if str(sort_by or "rating").strip().lower().startswith("price"):
        items = sorted(items, key=lambda it: (it["quote_min_inr"], -it["rating"]))
    else:
        items = sorted(items, key=lambda it: (-it["rating"], it["quote_min_inr"]))

    out = [
        {
            "id": it["id"],
            "name": it["name"],
            "category": it["category"],
            "city": it["city"],
            "area": it["area"],
            "badge": it["badge"],
            "rating": it["rating"],
            "reviews_count": it["reviews_count"],
            "response_mins": it["response_mins"],
            "ayushman_empaneled": it["ayushman_empaneled"],
            "quote_min_inr": it["quote_min_inr"],
            "quote_max_inr": it["quote_max_inr"],
            "quote_unit": it["quote_unit"],
            "quote_range": _quote_range(it),
            "notes": it["notes"],
        }
        for it in items
    ]
    if not out:
        return {"count": 0, "listings": [], "message": "No verified JD Genie listings matched those filters."}
    summary = "; ".join(
        f"{r['name']} ({r['area']}, {r['badge']}, {r['rating']}/5, ~{r['response_mins']} mins, {r['quote_range']})"
        for r in out[:3]
    )
    return {"count": len(out), "listings": out, "message": f"Found {len(out)} verified listing(s): {summary}."}


# ---- 15. verify caller PIN (phone sessions) ----
_DIGIT_TRANS = str.maketrans("०१२३४५६७८९", "0123456789")
_ZERO_WORDS = {
    "0", "zero", "oh", "o", "shunya", "sunya", "shoonya",
    "sifar", "शून्य", "शुन्य", "जीरो", "ज़ीरो", "सिफर", "सिफ़र",
}
_UNIT_WORDS = {
    "one": 1, "ek": 1, "एक": 1,
    "two": 2, "do": 2, "दो": 2,
    "three": 3, "teen": 3, "तीन": 3,
    "four": 4, "char": 4, "chaar": 4, "चार": 4,
    "five": 5, "paanch": 5, "panch": 5, "पांच": 5, "पाँच": 5,
    "six": 6, "chhe": 6, "che": 6, "छह": 6, "छ": 6, "छे": 6,
    "seven": 7, "saat": 7, "sat": 7, "सात": 7,
    "eight": 8, "aath": 8, "ath": 8, "आठ": 8,
    "nine": 9, "nau": 9, "नौ": 9,
}
_TENS_WORDS = {
    "twenty": 20, "bees": 20, "बीस": 20,
    "thirty": 30, "tees": 30, "तीस": 30,
    "forty": 40, "fourty": 40, "chalis": 40, "chaalis": 40, "चालीस": 40,
    "fifty": 50, "pachas": 50, "pachaas": 50, "पचास": 50,
    "sixty": 60, "saath": 60, "सठ": 60, "साठ": 60,
    "seventy": 70, "sattar": 70, "सत्तर": 70,
    "eighty": 80, "assi": 80, "अस्सी": 80,
    "ninety": 90, "nabbe": 90, "नब्बे": 90,
}
_COMPOUND_WORDS = {
    "ten": 10, "das": 10, "दस": 10,
    "eleven": 11, "gyarah": 11, "ग्यारह": 11,
    "twelve": 12, "barah": 12, "बारह": 12,
    "thirteen": 13, "terah": 13, "तेरह": 13,
    "fourteen": 14, "chaudah": 14, "चौदह": 14,
    "fifteen": 15, "pandrah": 15, "पंद्रह": 15, "पन्द्रह": 15,
    "sixteen": 16, "solah": 16, "सोलह": 16,
    "seventeen": 17, "satrah": 17, "सत्रह": 17,
    "eighteen": 18, "atharah": 18, "अठारह": 18,
    "nineteen": 19, "unnees": 19, "उन्नीस": 19,
    "पच्चीस": 25, "pachchis": 25, "तीस": 30, "पैंतीस": 35,
    "पैंतालीस": 45, "पचपन": 55, "पैंसठ": 65, "पचहत्तर": 75,
    "पचासी": 85, "पचानवे": 95,
}
_HUNDRED_WORDS = {"hundred", "sau", "सौ"}
_THOUSAND_WORDS = {"thousand", "hazar", "hazaar", "हज़ार", "हजार"}


def _parse_spoken_pin(raw: str) -> str:
    """Parse ASCII/Devanagari digits or Hindi/English spoken PIN variants into ASCII digits."""
    norm = str(raw or "").strip().translate(_DIGIT_TRANS)
    tokens = re.findall(r"[\w\u0900-\u097F]+", norm.lower())
    has_scale = any(t in _HUNDRED_WORDS or t in _THOUSAND_WORDS for t in tokens)

    # Pure digits / separators ("40 30", "40-30", "4,030", "४०३०") with no scale words.
    digits_only = re.sub(r"\D+", "", norm)
    if digits_only and not has_scale:
        return digits_only

    # Weighted scale numbers ("चार हज़ार तीस", "four thousand thirty", "4 हज़ार 30").
    if has_scale:
        total = 0
        current = 0
        for tok in tokens:
            if tok.isdigit():
                current += int(tok)
            elif tok in _ZERO_WORDS:
                current += 0
            elif tok in _UNIT_WORDS:
                current += _UNIT_WORDS[tok]
            elif tok in _TENS_WORDS:
                current += _TENS_WORDS[tok]
            elif tok in _COMPOUND_WORDS:
                current += _COMPOUND_WORDS[tok]
            elif tok in _HUNDRED_WORDS:
                current = (current or 1) * 100
            elif tok in _THOUSAND_WORDS:
                total += (current or 1) * 1000
                current = 0
        val = total + current
        return str(val) if val > 0 else ""

    # Sequence of spoken digits or 2-digit pairs ("forty thirty", "चालीस तीस", "four oh three oh").
    out: list[str] = []
    pending_tens: int | None = None
    for tok in tokens:
        if tok in _ZERO_WORDS:
            if pending_tens is not None:
                out.append(str(pending_tens))
                pending_tens = None
            out.append("0")
        elif tok in _UNIT_WORDS:
            val = _UNIT_WORDS[tok]
            if pending_tens is not None:
                out.append(str(pending_tens + val))
                pending_tens = None
            else:
                out.append(str(val))
        elif tok in _TENS_WORDS:
            if pending_tens is not None:
                out.append(str(pending_tens))
            pending_tens = _TENS_WORDS[tok]
        elif tok in _COMPOUND_WORDS:
            if pending_tens is not None:
                out.append(str(pending_tens))
                pending_tens = None
            out.append(str(_COMPOUND_WORDS[tok]))
    if pending_tens is not None:
        out.append(str(pending_tens))
    return "".join(out)


def verify_caller_pin(session_id: str, pin: str) -> dict:
    expected = (os.getenv("PHONE_DEMO_PIN", "1234") or "1234").strip()
    given = _parse_spoken_pin(pin)
    if not given:
        return {"verified": False, "error": "Missing 4-digit PIN. Ask the caller to speak their 4-digit caller PIN."}
    if given == expected:
        ops.set_phone_verified(session_id, True)
        return {
            "verified": True,
            "message": "Caller PIN verified. Cart, checkout, lead logging, and support ticket actions are now unlocked for this call.",
        }
    return {"verified": False, "error": "Invalid PIN. Please ask the caller to repeat their 4-digit caller PIN."}
