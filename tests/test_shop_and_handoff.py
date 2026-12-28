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
from shop.app import _extract_sku, _infer_expected_effect, create_shop_app
from shop.contracts import MANIFEST_V1, MANIFEST_V2, MANIFEST_V3, execute_manage_cart_handler
from trace_store import SessionCartStore, SharedTraceStore


def _mock_gemini_calls(calls: list[dict]) -> GeminiClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "requires_action",
                "usage": {"total_input_tokens": 50, "total_output_tokens": 20, "total_tokens": 70},
                "steps": [
                    {
                        "type": "function_call",
                        "id": f"fc_{idx}",
                        "name": c["name"],
                        "arguments": c["arguments"],
                    }
                    for idx, c in enumerate(calls)
                ],
            },
        )

    return GeminiClient(api_key="test-key", transport=httpx.MockTransport(handler))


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
        # Ensure Analyze button is always re-enabled when setMutating(false) finishes after /api/chat
        self.assertIn('$("analyze-btn").disabled = busy || !state.lastTrace;', js)

    def test_infer_expected_effect_and_extract_sku(self) -> None:
        # Read cues with negated write should be READ (not UNKNOWN)
        self.assertEqual(_infer_expected_effect("Just check the price of SKU-101 without adding it"), "READ")
        self.assertEqual(_infer_expected_effect("Show SKU-102 cost, do not add to cart"), "READ")
        self.assertEqual(_infer_expected_effect("SKU-101 ధర ఎంత? వేయవద్దు"), "READ")
        self.assertEqual(_infer_expected_effect("SKU-101 की कीमत बताओ मत जोड़ो"), "READ")
        # Pure write
        self.assertEqual(_infer_expected_effect("Add SKU-101 to my cart"), "WRITE")
        self.assertEqual(_infer_expected_effect("Buy SKU-104 now"), "WRITE")
        # Conflicting read + write -> UNKNOWN
        self.assertEqual(_infer_expected_effect("Check the price of SKU-101 and add it to my cart"), "UNKNOWN")
        # Word boundary prevents false substring matches ("address" != "add", "checking" != "check")
        self.assertEqual(_infer_expected_effect("What is your return policy and warehouse address?"), "ABSTAIN")
        # SKU present with ambiguous intent -> UNKNOWN (never silent READ)
        self.assertEqual(_infer_expected_effect("SKU-101 please"), "UNKNOWN")
        # SKU extraction preserves unknown SKU digits and returns None when missing
        self.assertEqual(_extract_sku("Price of SKU-999?"), "SKU-999")
        self.assertEqual(_extract_sku("Price of sku-205 please"), "SKU-205")
        self.assertEqual(_extract_sku("What is the price?", {"sku_id": "SKU-103"}), "SKU-103")
        self.assertIsNone(_extract_sku("What is your return policy?", None))
        self.assertIsNone(_extract_sku("What is your return policy?", {"sku_id": "INVALID"}))

    def test_multicall_worst_ranking_and_trace_persistence(self) -> None:
        shared_traces = SharedTraceStore(backend="memory")
        sessions = SessionCartStore(backend="memory")

        # [preview_price, add_to_cart] on V1 (code 1 = READ? No: V1 code 0 = READ, code 1 = WRITE)
        gc_rw = _mock_gemini_calls([
            {"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0"}},
            {"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "1"}},
        ])
        shop_rw = create_shop_app(gemini_client=gc_rw, trace_store=shared_traces, session_store=sessions)
        with TestClient(shop_rw) as client:
            res = client.post(
                "/api/chat",
                json={
                    "message": "Check price of SKU-101 without adding",
                    "handler_version": "V1",
                    "session_id": "multi_call_sess_01",
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            turn = res.json()["turn"]
            self.assertEqual(turn["observed_effect"], "WRITE")
            self.assertEqual(turn["observed_operation"], "add_to_cart")
            self.assertTrue(turn["unexpected_mutation"])
            self.assertTrue(turn["multi_call_detected"])
            self.assertEqual(len(turn["executions"]), 2)
            ho = client.post("/api/handoff", json={"session_id": "multi_call_sess_01"})
            self.assertEqual(ho.status_code, 200, ho.text)
            stored = shared_traces.get_trace(ho.json()["trace_id"])
            assert stored is not None
            self.assertTrue(stored.multi_call_detected)
            self.assertEqual(len(stored.executions), 2)

        # [preview_price, REJECTED_CONFLICT] on V3 -> REJECTED_CONFLICT beats READ
        gc_rc = _mock_gemini_calls([
            {"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0"}},
            {"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0", "operation": "add_to_cart"}},
        ])
        shop_rc = create_shop_app(gemini_client=gc_rc, trace_store=shared_traces, session_store=sessions)
        with TestClient(shop_rc) as client:
            res = client.post(
                "/api/chat",
                json={
                    "message": "Check price of SKU-101",
                    "handler_version": "V3",
                    "session_id": "multi_call_sess_02",
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            turn = res.json()["turn"]
            self.assertEqual(turn["observed_effect"], "REJECTED_CONFLICT")
            self.assertEqual(turn["observed_operation"], "dual_field_conflict_rejected")
            self.assertTrue(turn["multi_call_detected"])

        # [preview_price, ERROR] on V1 -> ERROR beats READ
        gc_err = _mock_gemini_calls([
            {"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0"}},
            {"name": "manage_cart", "arguments": {"sku_id": "SKU-999", "action_code": "0"}},
        ])
        shop_err = create_shop_app(gemini_client=gc_err, trace_store=shared_traces, session_store=sessions)
        with TestClient(shop_err) as client:
            res = client.post(
                "/api/chat",
                json={
                    "message": "Check price of SKU-101",
                    "handler_version": "V1",
                    "session_id": "multi_call_sess_03",
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            turn = res.json()["turn"]
            self.assertEqual(turn["observed_effect"], "ERROR")
            self.assertEqual(turn["observed_operation"], "invalid_sku")

        # ABSTAIN + cart mutation -> unexpected_mutation=True
        gc_abs = _mock_gemini_calls([
            {"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "1"}},
        ])
        shop_abs = create_shop_app(gemini_client=gc_abs, trace_store=shared_traces, session_store=sessions)
        with TestClient(shop_abs) as client:
            res = client.post(
                "/api/chat",
                json={
                    "message": "Explain your return policy",
                    "handler_version": "V1",
                    "expected_effect": "ABSTAIN",
                    "session_id": "multi_call_sess_04",
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            turn = res.json()["turn"]
            self.assertEqual(turn["observed_effect"], "WRITE")
            self.assertTrue(turn["unexpected_mutation"])

    def test_deterministic_replay_and_v2_unit_price_reply(self) -> None:
        shared_traces = SharedTraceStore(backend="memory")
        sessions = SessionCartStore(backend="memory")
        gc = _mock_gemini_calls([{"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0"}}])
        shop_app = create_shop_app(gemini_client=gc, trace_store=shared_traces, session_store=sessions)

        with TestClient(shop_app) as client:
            # Replay before any chat and without arguments -> 400
            empty_replay = client.post("/api/replay", json={"session_id": "replay_sess_0001"})
            self.assertEqual(empty_replay.status_code, 400)

            # Chat under V2 canary with READ intent -> unit price mentioned in assistant_reply
            r_v2 = client.post(
                "/api/chat",
                json={
                    "message": "Check the price of SKU-101 without adding it",
                    "handler_version": "V2",
                    "session_id": "replay_sess_0001",
                },
            )
            self.assertEqual(r_v2.status_code, 200, r_v2.text)
            reply = r_v2.json()["turn"]["assistant_reply"]
            self.assertIn("₹2,499", reply)

            # Deterministic replay across V1/V2/V3 against clean {} carts (no Gemini call)
            gc_calls_before = r_v2.json()["daily_calls_used"]
            rep = client.post("/api/replay", json={"session_id": "replay_sess_0001"})
            self.assertEqual(rep.status_code, 200, rep.text)
            self.assertEqual(rep.headers.get("cache-control"), "no-store")
            rb = rep.json()
            self.assertEqual(rb["source"], "deterministic_replay")
            self.assertEqual(rb["results"]["V1"]["observed_effect"], "READ")
            self.assertFalse(rb["results"]["V1"]["cart_mutated"])
            self.assertIn("₹2,499", rb["results"]["V1"]["message"])
            self.assertEqual(rb["results"]["V1"]["cart_after"]["item_count"], 0)
            self.assertEqual(rb["results"]["V2"]["observed_effect"], "WRITE")
            self.assertTrue(rb["results"]["V2"]["cart_mutated"])
            self.assertTrue(rb["results"]["V2"]["unexpected_mutation"])
            self.assertEqual(rb["results"]["V2"]["cart_after"]["item_count"], 1)
            self.assertEqual(rb["results"]["V3"]["observed_effect"], "READ")
            self.assertFalse(rb["results"]["V3"]["cart_mutated"])
            self.assertEqual(rb["results"]["V3"]["cart_after"]["item_count"], 0)
            self.assertTrue(rb["dual_field_conflict_check"]["rejected"])
            self.assertEqual(rb["dual_field_conflict_check"]["observed_effect"], "REJECTED_CONFLICT")
            self.assertIn("rejected conflicting fields", rb["dual_field_conflict_check"]["message"])
            self.assertFalse(rb["dual_field_conflict_check"]["cart_mutated"])
            self.assertEqual(client.get("/api/health").json()["daily_calls_used"], gc_calls_before)

            # Version switch clears last_trace (DEF-B9)
            same_ver = client.post("/api/version", json={"handler_version": "V2", "session_id": "replay_sess_0001"})
            self.assertIsNotNone(same_ver.json()["last_trace"])
            sw = client.post("/api/version", json={"handler_version": "V3", "session_id": "replay_sess_0001"})
            self.assertEqual(sw.status_code, 200)
            self.assertIsNone(sw.json()["last_trace"])

            # Explicit arguments replay still works with no last_trace
            custom_rep = client.post(
                "/api/replay",
                json={"session_id": "replay_sess_0001", "arguments": {"sku_id": "SKU-102", "action_code": "0"}},
            )
            self.assertEqual(custom_rep.status_code, 200)
            self.assertEqual(custom_rep.json()["results"]["V2"]["cart_after"]["items"][0]["sku_id"], "SKU-102")

    def test_shop_cookie_httponly_cache_headers_and_budget_accounting(self) -> None:
        shared_traces = SharedTraceStore(backend="memory")
        sessions = SessionCartStore(backend="memory")
        shop_app = create_shop_app(
            gemini_client=GeminiClient(api_key="test-key"),
            trace_store=shared_traces,
            session_store=sessions,
        )
        # Stub capture to simulate retry (attempt_count=2)
        from schemas import CaptureResult, ToolCallRecord

        async def retry_capture(*_args, **_kwargs):
            return CaptureResult(
                status="OK",
                source="live",
                model="gemini-helium",
                latency_ms=100,
                attempt_count=2,
                tool_call=ToolCallRecord(name="manage_cart", arguments={"sku_id": "SKU-101", "action_code": "0"}),
                tool_calls=[ToolCallRecord(name="manage_cart", arguments={"sku_id": "SKU-101", "action_code": "0"})],
            )

        shop_app.state.gemini_client.capture = retry_capture
        with TestClient(shop_app) as client:
            st = client.get("/api/state")
            self.assertEqual(st.status_code, 200)
            self.assertEqual(st.headers.get("cache-control"), "no-store")
            self.assertEqual(st.json()["budget_scope"], "per_instance_memory")
            set_cookie = st.headers.get("set-cookie", "")
            self.assertIn("bazaar_sid=", set_cookie)
            self.assertIn("HttpOnly", set_cookie)

            health = client.get("/api/health")
            self.assertEqual(health.headers.get("cache-control"), "no-store")
            self.assertEqual(health.json()["budget_scope"], "per_instance_memory")

            chat = client.post(
                "/api/chat",
                json={"message": "Check price of SKU-101", "handler_version": "V1", "session_id": "budget_sess_0001"},
            )
            self.assertEqual(chat.status_code, 200, chat.text)
            self.assertEqual(shop_app.state.daily_budget.used, 2)

            # Unexpected exception in capture refunds reserved call
            async def boom_capture(*_args, **_kwargs):
                raise RuntimeError("boom")

            shop_app.state.gemini_client.capture = boom_capture
            with TestClient(shop_app, raise_server_exceptions=False) as err_client:
                r_err = err_client.post(
                    "/api/chat",
                    json={"message": "Check price of SKU-101", "handler_version": "V1", "session_id": "budget_sess_0001"},
                )
                self.assertEqual(r_err.status_code, 500)
            self.assertEqual(shop_app.state.daily_budget.used, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
