"""Unit tests for strict tool argument contracts, Draft-Approve Checkout, and CRM idempotency."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.tools import cart_store, jd_ops_store, registry  # noqa: E402


class ToolContractsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sid = f"test-tc-{id(self)}"
        cart_store.clear(self.sid)
        jd_ops_store.clear_ops(self.sid)

    def test_unknown_args_missing_required_and_bounds_rejected(self) -> None:
        bad_kw = registry.dispatch(
            "add_to_cart", {"product": "JD Sixer Pack", "rogue_param": 123}, self.sid
        )
        self.assertEqual(bad_kw["status"], "invalid_argument")

        missing_req = registry.dispatch("add_to_cart", {}, self.sid)
        self.assertEqual(missing_req["status"], "missing_field")

        for bad_seats in (0, -2, 501, 1.5, True, "two"):
            res = registry.dispatch(
                "add_to_cart", {"product": "JD Sixer Pack", "seats": bad_seats}, self.sid
            )
            self.assertEqual(res["status"], "invalid_argument", f"seats={bad_seats!r} should fail")

        bad_budget = registry.dispatch(
            "qualify_and_log_lead",
            {
                "caller_name": "Rohan",
                "category": "Solar",
                "city_pincode": "Pune",
                "requirement": "3kW system",
                "budget_inr": -500,
            },
            self.sid,
        )
        self.assertEqual(bad_budget["status"], "invalid_argument")

        long_req = registry.dispatch(
            "qualify_and_log_lead",
            {
                "caller_name": "Rohan",
                "category": "Solar",
                "city_pincode": "Pune",
                "requirement": "x" * 501,
            },
            self.sid,
        )
        self.assertEqual(long_req["status"], "invalid_argument")

        long_sum = registry.dispatch(
            "create_support_ticket",
            {
                "business_name": "Royal Electronics",
                "issue_type": "general",
                "summary": "s" * 501,
            },
            self.sid,
        )
        self.assertEqual(long_sum["status"], "invalid_argument")

        neg_price = registry.dispatch(
            "lookup_verified_quotes", {"category": "solar", "max_price_inr": -1}, self.sid
        )
        self.assertEqual(neg_price["status"], "invalid_argument")

    def test_prepare_checkout_draft_approve_stale_and_idempotent_retry(self) -> None:
        empty_prep = registry.dispatch("prepare_checkout", {}, self.sid)
        self.assertEqual(empty_prep["status"], "empty_cart")

        no_draft = registry.dispatch("checkout", {}, self.sid)
        self.assertEqual(no_draft["status"], "approval_required")

        added = registry.dispatch(
            "add_to_cart", {"product": "JD Sixer Pack", "tier": "Growth", "seats": 1}, self.sid
        )
        self.assertEqual(added["status"], "ok")

        draft1 = registry.dispatch("prepare_checkout", {}, self.sid)
        self.assertEqual(draft1["status"], "pending_approval")
        self.assertTrue(draft1["draft_id"].startswith("JD-DRF-"))
        self.assertEqual(len(cart_store.get(self.sid)), 1)

        # Modifying the cart invalidates draft1
        registry.dispatch("add_to_cart", {"product": "JD Pay", "seats": 1}, self.sid)
        stale = registry.dispatch("checkout", {"draft_id": draft1["draft_id"]}, self.sid)
        self.assertEqual(stale["status"], "draft_stale")
        self.assertEqual(len(cart_store.get(self.sid)), 2)

        # Fresh draft after cart update + expiry check
        draft2 = registry.dispatch("prepare_checkout", {}, self.sid)
        self.assertEqual(draft2["status"], "pending_approval")
        with patch.object(time, "time", return_value=time.time() + 400.0):
            expired = registry.dispatch("checkout", {"draft_id": draft2["draft_id"]}, self.sid)
            self.assertEqual(expired["status"], "draft_stale")

        # Valid commit clears cart once; repeat retry returns same order_id with deduplicated=True
        draft3 = registry.dispatch("prepare_checkout", {}, self.sid)
        committed = registry.dispatch("checkout", {"draft_id": draft3["draft_id"]}, self.sid)
        self.assertEqual(committed["status"], "ok")
        self.assertTrue(committed["order_id"].startswith("JD-"))
        self.assertEqual(len(cart_store.get(self.sid)), 0)

        retry = registry.dispatch("checkout", {"draft_id": draft3["draft_id"]}, self.sid)
        self.assertEqual(retry["status"], "ok")
        self.assertTrue(retry["deduplicated"])
        self.assertEqual(retry["order_id"], committed["order_id"])

    def test_lead_and_ticket_creation_deduplicate_per_session(self) -> None:
        lead_args = {
            "caller_name": "Ashish Sharma",
            "category": "Solar",
            "city_pincode": "Pune 411001",
            "requirement": "3kW rooftop solar quote",
            "budget_inr": 185000,
            "urgency": "high",
        }
        l1 = registry.dispatch("qualify_and_log_lead", lead_args, self.sid)
        l2 = registry.dispatch("qualify_and_log_lead", dict(lead_args), self.sid)
        self.assertEqual(l1["status"], "ok")
        self.assertFalse(l1.get("deduplicated", False))
        self.assertTrue(l2.get("deduplicated"))
        self.assertEqual(l1["lead_id"], l2["lead_id"])
        self.assertEqual(len(jd_ops_store.get_leads(self.sid)), 1)

        ticket_args = {
            "business_name": "Royal Electronics",
            "issue_type": "kyc_onboarding",
            "summary": "Need Instant KYC PAN verification callback",
            "kyc_doc_type": "PAN",
        }
        t1 = registry.dispatch("create_support_ticket", ticket_args, self.sid)
        t2 = registry.dispatch("create_support_ticket", dict(ticket_args), self.sid)
        self.assertEqual(t1["status"], "ok")
        self.assertFalse(t1.get("deduplicated", False))
        self.assertTrue(t2.get("deduplicated"))
        self.assertEqual(t1["ticket_id"], t2["ticket_id"])
        self.assertEqual(len(jd_ops_store.get_tickets(self.sid)), 1)

    def test_end_call_ungated_on_tel_session(self) -> None:
        tel_sid = f"tel-end-{id(self)}"
        jd_ops_store.clear_ops(tel_sid)
        self.assertFalse(jd_ops_store.is_phone_verified(tel_sid))
        res = registry.dispatch("end_call", {"reason": "caller asked to disconnect"}, tel_sid)
        self.assertEqual(res["status"], "ending")
        self.assertTrue(res["end_session"])
        self.assertEqual(res["reason"], "caller asked to disconnect")


if __name__ == "__main__":
    unittest.main()
