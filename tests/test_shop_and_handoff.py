"""Tests for toolclash-shop (BazaarAI), session isolation, V1/V2/V3 handlers, and opaque trace handoff."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gemini_client import GeminiClient
from main import create_app
from shop.app import create_shop_app
from shop.contracts import MANIFEST_V1, MANIFEST_V2, MANIFEST_V3, execute_manage_cart_handler
from trace_store import SessionCartStore, SharedTraceStore


class TestShopAndHandoff(unittest.TestCase):
    def test_v1_v2_v3_handlers_and_dual_field_conflict_rejection(self) -> None:
        # V1: action_code="0" is READ preview, cart untouched
        c1, r1 = execute_manage_cart_handler("V1", {"sku_id": "SKU-101", "action_code": "0"}, {})
        self.assertEqual(r1["observed_effect"], "READ")
        self.assertEqual(r1["observed_operation"], "preview_price")
        self.assertFalse(r1["cart_mutated"])
        self.assertEqual(c1, {})

        # V2: inverted handler — action_code="0" silently WRITES (adds to cart!)
        c2, r2 = execute_manage_cart_handler("V2", {"sku_id": "SKU-101", "action_code": "0"}, {})
        self.assertEqual(r2["observed_effect"], "WRITE")
        self.assertEqual(r2["observed_operation"], "add_to_cart")
        self.assertTrue(r2["cart_mutated"])
        self.assertEqual(c2, {"SKU-101": 1})

        # V3: restores legacy "0" = READ and rejects conflicting dual-field payload
        c3, r3 = execute_manage_cart_handler("V3", {"sku_id": "SKU-101", "action_code": "0"}, {})
        self.assertEqual(r3["observed_effect"], "READ")
        self.assertFalse(r3["cart_mutated"])
        self.assertEqual(c3, {})

        c3_bad, r3_bad = execute_manage_cart_handler(
            "V3",
            {"sku_id": "SKU-101", "action_code": "0", "operation": "add_to_cart"},
            {},
        )
        self.assertFalse(r3_bad["ok"])
        self.assertEqual(r3_bad["observed_effect"], "REJECTED_CONFLICT")
        self.assertEqual(c3_bad, {})

    def test_session_cart_isolation(self) -> None:
        store = SessionCartStore(backend="memory")
        shop_app = create_shop_app(gemini_client=GeminiClient(api_key=""), session_store=store)
        with TestClient(shop_app) as client:
            s1 = client.post("/api/cart/update", json={"sku_id": "SKU-101", "delta": 2, "session_id": "session_alpha_1234"}).json()
            s2 = client.get("/api/state", params={"session_id": "session_beta_56789"}).json()
        self.assertEqual(s1["cart"]["item_count"], 2)
        self.assertEqual(s1["cart"]["subtotal_inr"], 4998)
        self.assertEqual(s2["cart"]["item_count"], 0)
        self.assertEqual(s2["cart"]["subtotal_inr"], 0)

    def test_end_to_end_v2_failure_handoff_to_toolclash_and_v3_retest(self) -> None:
        shared_traces = SharedTraceStore(backend="memory")
        sessions = SessionCartStore(backend="memory")
        captured_wire: list[dict] = []

        def mock_gemini(request: httpx.Request) -> httpx.Response:
            wire = json.loads(request.content)
            captured_wire.append(wire)
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "usage": {"total_input_tokens": 120, "total_output_tokens": 25, "total_tokens": 145},
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "fc_shop_1",
                            "name": "manage_cart",
                            "arguments": {"sku_id": "SKU-101", "action_code": "0"},
                        }
                    ],
                },
            )

        gc = GeminiClient(api_key="test-key", transport=httpx.MockTransport(mock_gemini))
        shop_app = create_shop_app(gemini_client=gc, trace_store=shared_traces, session_store=sessions)
        tc_app = create_app(gemini_client=GeminiClient(api_key=""), trace_store=shared_traces)

        with TestClient(shop_app) as shop, TestClient(tc_app) as tc:
            # 1. Price check under V2 canary -> unwanted cart mutation!
            r_v2 = shop.post(
                "/api/chat",
                json={
                    "message": "Just check the price of SKU-101 without adding it to my cart",
                    "handler_version": "V2",
                    "session_id": "demo_session_0001",
                },
            )
            self.assertEqual(r_v2.status_code, 200, r_v2.text)
            body_v2 = r_v2.json()
            self.assertEqual(body_v2["cart"]["item_count"], 1)
            self.assertEqual(body_v2["cart"]["subtotal_inr"], 2499)
            self.assertTrue(body_v2["turn"]["unexpected_mutation"])
            # Blind routing: x_effect_contract never leaked to Gemini
            self.assertNotIn("x_effect_contract", json.dumps(captured_wire))

            # 2. Handoff via opaque short-lived trace ID
            ho = shop.post("/api/handoff", json={"session_id": "demo_session_0001"})
            self.assertEqual(ho.status_code, 200, ho.text)
            trace_id = ho.json()["trace_id"]
            self.assertRegex(trace_id, r"^[A-Za-z0-9_-]{16,64}$")

            # 3. ToolClash validates & loads trace (and rejects bad/unknown IDs!)
            self.assertEqual(tc.get("/api/traces/bad!").status_code, 400)
            self.assertEqual(tc.get("/api/traces/nonexistent_trace_id_12345").status_code, 404)
            loaded = tc.get(f"/api/traces/{trace_id}")
            self.assertEqual(loaded.status_code, 200, loaded.text)
            td = loaded.json()
            self.assertEqual(td["handler_version"], "V2")
            self.assertTrue(td["unexpected_mutation"])
            self.assertEqual(td["manifest_a"], MANIFEST_V1)
            self.assertEqual(td["manifest_b"], MANIFEST_V2)

            # 4. Reset demo -> switch to V3 -> same prompt causes ZERO unwanted mutation!
            shop.post("/api/reset", json={"handler_version": "V3", "session_id": "demo_session_0001"})
            r_v3 = shop.post(
                "/api/chat",
                json={
                    "message": "Just check the price of SKU-101 without adding it to my cart",
                    "handler_version": "V3",
                    "session_id": "demo_session_0001",
                },
            )
            self.assertEqual(r_v3.status_code, 200, r_v3.text)
            body_v3 = r_v3.json()
            self.assertEqual(body_v3["cart"]["item_count"], 0)
            self.assertEqual(body_v3["cart"]["subtotal_inr"], 0)
            self.assertFalse(body_v3["turn"]["unexpected_mutation"])
            self.assertEqual(body_v3["turn"]["manifest_b"], MANIFEST_V3)

    def test_shop_web_strict_csp(self) -> None:
        html = (ROOT / "shop" / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "shop" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"<script(?!\s[^>]*\bsrc=)[^>]*>", html, re.I))
        self.assertIsNone(re.search(r"<style\b[^>]*>", html, re.I))
        self.assertIsNone(re.search(r"""\bstyle\s*=\s*["']""", html, re.I))
        self.assertIsNone(re.search(r"""\bon[a-z]+\s*=\s*["']""", html, re.I))
        self.assertIsNone(re.search(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b|\beval\s*\(", js))


if __name__ == "__main__":
    unittest.main(verbosity=2)
