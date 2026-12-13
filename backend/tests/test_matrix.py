"""Unit tests for the 3-journey + 18-product test matrix, endpoint, and ROI unit economics."""
from __future__ import annotations

import argparse
import json
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app import config
from app.main import app
from evals import run_matrix


class TestMatrixTests(unittest.TestCase):
    def test_matrix_covers_all_18_catalog_products_and_mrr(self) -> None:
        catalog = json.loads(config.CATALOG_PATH.read_text(encoding="utf-8"))
        matrix_path = config.BACKEND_DIR / "evals" / "matrix_cases.json"
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))

        catalog_by_id = {p["id"]: p for p in catalog["products"]}
        sku_cases = [c for c in matrix["cases"] if c.get("item_type") == "Product SKU"]
        matrix_ids = [c.get("product_id") for c in sku_cases]

        self.assertEqual(len(catalog_by_id), 18)
        self.assertEqual(len(sku_cases), 18)
        self.assertEqual(set(catalog_by_id.keys()), set(matrix_ids))

        for c in sku_cases:
            prod = catalog_by_id[c["product_id"]]
            paid = [
                t["priceMonthly"]
                for t in prod.get("tiers", [])
                if isinstance(t.get("priceMonthly"), (int, float)) and t["priceMonthly"] > 0
            ]
            expected_mrr = min(paid) if paid else 0
            self.assertEqual(c["mrr_inr"], expected_mrr, f"MRR mismatch for {c['product_id']}")
            self.assertEqual(c["family_id"], prod["categoryId"])

    def test_evals_matrix_endpoint(self) -> None:
        with TestClient(app) as client:
            r = client.get("/evals/matrix")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["summary"]["journey_count"], 3)
        self.assertEqual(d["summary"]["family_count"], 5)
        self.assertEqual(d["summary"]["product_count"], 18)
        self.assertEqual(d["summary"]["total_cases"], 28)

    def test_run_matrix_dry_run_and_roi_zero_none_guards(self) -> None:
        econ_free = run_matrix.compute_unit_economics("gemini-flash", 720, 40, 0)
        self.assertIsNone(econ_free["cost_pct_of_mrr"])
        self.assertEqual(econ_free["mrr_inr"], 0)
        self.assertIn("Free SKU", econ_free["roi_label"])

        econ_svc = run_matrix.compute_unit_economics("gemini-flash", 720, 40, None)
        self.assertIsNone(econ_svc["cost_pct_of_mrr"])
        self.assertEqual(econ_svc["roi_label"], "Platform Op")

        econ_paid = run_matrix.compute_unit_economics("gemini-flash", 720, 40, 6000)
        self.assertGreater(econ_paid["cost_pct_of_mrr"], 0.0)
        self.assertIn("% of MRR", econ_paid["roi_label"])

        args = argparse.Namespace(
            dry_run=True,
            journey=None,
            family=None,
            model="gemini-flash",
            knowledge="rag",
            pacing=0.0,
            base_url=None,
        )
        rep = run_matrix.run_matrix(args)
        self.assertEqual(rep["summary"]["total_cases"], 28)
        self.assertEqual(rep["summary"]["passed_cases"], 28)
        self.assertEqual(rep["summary"]["pass_rate_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
