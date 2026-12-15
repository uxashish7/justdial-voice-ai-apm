"""Tool registry: JSON-schema specs + dispatch + provider-format conversion.

A ToolSpec carries the schema shown to the LLM and a handler. `needs_session`
marks tools that operate on the per-session cart (the session_id is injected by
the orchestrator, not by the model).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from app.tools import handlers as H
from app.tools import jd_ops_store as ops

_PHONE_PROTECTED_TOOLS = frozenset({
    "add_to_cart", "remove_item", "checkout_item", "checkout",
    "clear_cart", "qualify_and_log_lead", "create_support_ticket",
})


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict          # JSON schema (properties the model fills)
    handler: Callable
    needs_session: bool


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


_NONE = _schema({})

TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("add_to_cart",
             "Add a product (and optional tier + seat count) to the cart.",
             _schema({"product": {"type": "string", "description": "Product name or id, e.g. 'JD Sixer Pack' or 'jd-sixer-pack'."},
                      "tier": {"type": "string", "description": "Tier name like Starter/Professional. Optional."},
                      "seats": {"type": "integer", "description": "Number of seats. Default 1."}},
                     ["product"]),
             H.add_to_cart, True),
    ToolSpec("cart_total", "Get the cart's current monthly total and line items.",
             _NONE, H.cart_total, True),
    ToolSpec("annual_pricing", "Compute the cart's price billed annually.",
             _NONE, H.annual_pricing, True),
    ToolSpec("savings_annual_vs_monthly",
             "Compute dollar and percentage savings of paying annually vs monthly for the cart.",
             _NONE, H.savings_annual_vs_monthly, True),
    ToolSpec("sort_products", "Sort all products by starting price.",
             _schema({"order": {"type": "string", "enum": ["asc", "desc"],
                                "description": "asc = increasing, desc = decreasing."}}),
             H.sort_products, False),
    ToolSpec("top_k_expensive", "Get the top-k most expensive products by starting price.",
             _schema({"k": {"type": "integer", "description": "How many products. Default 5."}}),
             H.top_k_expensive, False),
    ToolSpec("remove_item", "Remove a single product line from the cart.",
             _schema({"product": {"type": "string"}, "tier": {"type": "string"}}, ["product"]),
             H.remove_item, True),
    ToolSpec("checkout_item", "Check out a single product line from the cart.",
             _schema({"product": {"type": "string"}, "tier": {"type": "string"}}, ["product"]),
             H.checkout_item, True),
    ToolSpec("clear_cart", "Remove all items from the cart.", _NONE, H.clear_cart, True),
    ToolSpec(
        "prepare_checkout",
        "Prepare a checkout draft with itemized ₹ monthly and annual totals for user review before final confirmation.",
        _NONE,
        H.prepare_checkout,
        True,
    ),
    ToolSpec(
        "checkout",
        "Commit and place the order for an approved checkout draft_id (obtained from prepare_checkout) after explicit user confirmation.",
        _schema({
            "draft_id": {
                "type": "string",
                "description": "The JD-DRF-... draft_id returned by prepare_checkout and confirmed by the user.",
            },
        }),
        H.checkout,
        True,
    ),
    ToolSpec("product_info", "Look up a product's tiers, prices, and details.",
             _schema({"product": {"type": "string"}}, ["product"]),
             H.product_info, False),
    ToolSpec("qualify_and_log_lead",
             "Qualify a prospective Justdial merchant or service lead, compute intent score, and log it in the CRM (requires the caller's real name first).",
             _schema({
                 "caller_name": {
                     "type": "string",
                     "description": "Caller's actual first/full name. If the caller has not provided their name yet, ask for it BEFORE calling this tool—never pass generic placeholders like 'Caller' or 'ग्राहक'.",
                 },
                 "category": {"type": "string", "description": "Business or service category requested."},
                 "city_pincode": {"type": "string", "description": "City, locality, or pincode."},
                 "requirement": {"type": "string", "description": "Summary of what the caller needs."},
                 "budget_inr": {"type": "number", "description": "Optional estimated budget in INR."},
                 "urgency": {"type": "string", "enum": ["normal", "high", "urgent", "immediate"],
                             "description": "Urgency of the requirement."},
             }, ["caller_name", "category", "city_pincode", "requirement"]),
             H.qualify_and_log_lead, True),
    ToolSpec("create_support_ticket",
             "Create a Justdial merchant support or Instant KYC callback ticket. Ask for the merchant's real business name first—never invent placeholders like 'Caller Business'.",
             _schema({
                 "business_name": {"type": "string", "description": "Merchant's actual business name. Ask before calling this tool—never pass 'Caller Business', 'Customer', or 'ग्राहक'."},
                 "issue_type": {"type": "string",
                                "enum": ["kyc_onboarding", "billing_dispute", "listing_edit", "technical", "general"],
                                "description": "Category of the support issue."},
                 "summary": {"type": "string", "description": "Concise summary of the merchant issue."},
                 "kyc_doc_type": {"type": "string",
                                  "description": "Optional KYC document type (PAN, Passport, Driving Licence, Voter ID, or GST signboard/visiting card)."},
                 "callback_needed": {"type": "boolean",
                                     "description": "Whether a priority human callback is requested."},
             }, ["business_name", "issue_type", "summary"]),
             H.create_support_ticket, True),
    ToolSpec("lookup_verified_quotes",
             "Look up verified JD Genie local business listings, badges, ratings, response times, and INR quote ranges.",
             _schema({
                 "category": {"type": "string",
                              "description": "Category such as solar, spine-ortho, ac-repair, coworking, bridal-makeup, or tour-operators."},
                 "city": {"type": "string",
                          "description": "City or area (e.g. Pune, Mumbai, Delhi NCR, Noida, Bengaluru, Jaipur, Ahmedabad)."},
                 "max_price_inr": {"type": "number", "description": "Optional maximum starting quote in INR."},
                 "trust_only": {"type": "boolean", "description": "If true, include only JD Trust badged listings."},
                 "sort_by": {"type": "string", "enum": ["rating", "price"],
                             "description": "Sort by rating descending or price ascending."},
             }),
             H.lookup_verified_quotes, False),
    ToolSpec("verify_caller_pin",
             "Verify a phone caller's 4-digit PIN before modifying cart, placing orders, logging CRM leads, or creating support tickets.",
             _schema({
                 "pin": {
                     "type": "string",
                     "description": "4-digit caller PIN spoken by the caller. Convert spoken English or Hindi number words (e.g. 'four zero three zero', 'चार शून्य तीन शून्य') to 4 ASCII digits.",
                 },
             }, ["pin"]),
             H.verify_caller_pin, True),
    ToolSpec("end_call",
             "End the active call or voice/chat session after delivering a brief warm goodbye. ONLY call when the user explicitly asks to end/close the call or session.",
             _schema({
                 "reason": {
                     "type": "string",
                     "description": "Short reason for ending the call or session, e.g. 'user_requested'.",
                 },
             }),
             H.end_call, False),
)

_BY_NAME = {t.name: t for t in TOOLS}
ALL_NAMES = tuple(t.name for t in TOOLS)


def list_tools() -> list[dict]:
    return [{"name": t.name, "description": t.description} for t in TOOLS]


def enabled_specs(enabled: list[str] | None) -> list[ToolSpec]:
    if enabled is None:
        return list(TOOLS)
    allow = set(enabled)
    return [t for t in TOOLS if t.name in allow]


def openai_schema(specs: list[ToolSpec]) -> list[dict]:
    return [{"type": "function",
             "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in specs]


def gemini_schema(specs: list[ToolSpec]) -> list[dict]:
    decls = []
    for t in specs:
        fn = {"name": t.name, "description": t.description}
        if t.parameters.get("properties"):
            fn["parameters"] = t.parameters
        decls.append(fn)
    return [{"function_declarations": decls}]


def dispatch(name: str, args: dict, session_id: str) -> dict:
    spec = _BY_NAME.get(name)
    if not spec:
        return {"status": "not_found", "error": f"Unknown tool '{name}'."}
    if (
        session_id.startswith("tel-")
        and name in _PHONE_PROTECTED_TOOLS
        and not ops.is_phone_verified(session_id)
    ):
        return {
            "status": "auth_required",
            "auth_required": True,
            "error": "Caller PIN required. Ask the caller for their 4-digit caller PIN (without guessing any example digits) and call verify_caller_pin first.",
        }
    if args is not None and not isinstance(args, dict):
        return {"status": "invalid_argument", "error": f"Arguments for {name} must be a JSON object."}
    kwargs = dict(args or {})
    allowed = set((spec.parameters.get("properties") or {}).keys())
    unknown = sorted(set(kwargs.keys()) - allowed)
    if unknown:
        return {
            "status": "invalid_argument",
            "error": f"Unknown argument(s) for {name}: {', '.join(unknown)}.",
        }
    required = spec.parameters.get("required") or []
    missing = [
        k for k in required
        if kwargs.get(k) is None or (isinstance(kwargs.get(k), str) and not kwargs.get(k).strip())
    ]
    if missing:
        return {
            "status": "missing_field",
            "missing_field": missing[0],
            "error": f"Missing required argument(s) for {name}: {', '.join(missing)}.",
        }
    try:
        if spec.needs_session:
            return spec.handler(session_id, **kwargs)
        return spec.handler(**kwargs)
    except TypeError as e:
        return {"status": "invalid_argument", "error": f"Bad arguments for {name}: {e}"}
    except Exception as e:  # never crash the turn on a tool error
        return {"status": "error", "error": f"Tool {name} failed: {e}"}
