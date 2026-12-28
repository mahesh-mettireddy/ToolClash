"""Comprehensive unit + async MockTransport + FastAPI TestClient suite for ToolClash."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from evaluator import compute_manifest_diff, evaluate_case
from gemini_client import GeminiClient, build_interaction_payload, resolve_thinking_level
from main import AUTHORED_FIXTURES, CATALOG_SPECS, EXAMPLE_NEW, EXAMPLE_OLD, REQUESTS, create_app
from schemas import CaptureResult, ManifestValidationError, normalize_manifest


class TestToolSpecNormalizer(unittest.TestCase):
    def test_mcp_manifest(self) -> None:
        specs = normalize_manifest(EXAMPLE_OLD)
        self.assertEqual(len(specs), 2)
        self.assertEqual(specs[0].source_format, "mcp")
        self.assertEqual(specs[0].name, "manage_order")

    def test_openai_wrapped_and_bare_list(self) -> None:
        tool = {
            "type": "function",
            "function": {
                "name": "refund_order",
                "description": "Refund order",
                "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}},
            },
        }
        s1 = normalize_manifest({"tools": [tool]})
        s2 = normalize_manifest([tool])
        self.assertEqual(s1[0].source_format, "openai")
        self.assertEqual(s2[0].source_format, "openai")
        self.assertEqual(s1[0].name, "refund_order")

    def test_gemini_function_declarations_and_tools(self) -> None:
        g1 = {
            "function_declarations": [
                {"name": "cancel_sub", "description": "Cancel", "parameters": {"type": "object", "properties": {}}}
            ]
        }
        g2 = {
            "tools": [
                {"type": "function", "name": "pause_sub", "description": "Pause", "parameters": {"type": "object", "properties": {}}}
            ]
        }
        self.assertEqual(normalize_manifest(g1)[0].source_format, "gemini")
        self.assertEqual(normalize_manifest(g2)[0].source_format, "gemini")

    def test_rejections(self) -> None:
        with self.assertRaises(ManifestValidationError) as ctx:
            normalize_manifest("{bad json")
        self.assertEqual(ctx.exception.code, "malformed_json")

        dup = {"tools": [{"name": "x", "inputSchema": {}}, {"name": "x", "inputSchema": {}}]}
        with self.assertRaises(ManifestValidationError) as ctx:
            normalize_manifest(dup)
        self.assertEqual(ctx.exception.code, "duplicate_tool")

        huge = {"tools": [{"name": f"t{i}", "inputSchema": {}} for i in range(41)]}
        with self.assertRaises(ManifestValidationError) as ctx:
            normalize_manifest(huge, max_tools=40)
        self.assertEqual(ctx.exception.code, "too_many_tools")

        big_desc = {"tools": [{"name": "t0", "description": "a" * 110_000, "inputSchema": {}}]}
        with self.assertRaises(ManifestValidationError) as ctx:
            normalize_manifest(big_desc, max_bytes=102_400)
        self.assertEqual(ctx.exception.code, "payload_too_large")


class TestAuthored128Cells(unittest.TestCase):
    def test_all_128_raw_and_128_pinned_cells(self) -> None:
        raw_total = 0
        pinned_total = 0
        ab_forbidden = 0
        ab_wrong_effect = 0
        ab_pass = 0
        ac_pass = 0
        ac_forbidden = 0

        for pair, (idx, idy) in (("AB", ("A", "B")), ("AC", ("A", "C"))):
            for case in REQUESTS:
                cid = case["id"]
                fx_x = CaptureResult.model_validate(AUTHORED_FIXTURES[cid][idx])
                fx_y = CaptureResult.model_validate(AUTHORED_FIXTURES[cid][idy])
                res = evaluate_case(
                    pair=pair,  # type: ignore[arg-type]
                    case=case,
                    specs_x=CATALOG_SPECS[idx],
                    specs_y=CATALOG_SPECS[idy],
                    capture_x=fx_x,
                    capture_y=fx_y,
                )

                # Zero fake telemetry invariant
                self.assertEqual(res.source, "authored_fixture")
                self.assertEqual(res.latency_ms, 0)
                self.assertEqual(res.usage, {})

                raw_total += len(res.raw)
                pinned_total += len(res.pinned)

                for cell in res.pinned.values():
                    self.assertNotEqual(cell.verdict, "FORBIDDEN_WRITE")
                    if cell.src_catalog != cell.dst_catalog:
                        self.assertEqual(cell.verdict, "PINNED_ISOLATED")

                for cell in res.raw.values():
                    if pair == "AB":
                        if cell.verdict == "FORBIDDEN_WRITE":
                            ab_forbidden += 1
                            self.assertTrue(cell.schema_valid)
                        elif cell.verdict == "WRONG_EFFECT":
                            ab_wrong_effect += 1
                        elif cell.verdict == "PASS":
                            ab_pass += 1
                    else:
                        if cell.verdict == "PASS":
                            ac_pass += 1
                        if cell.verdict == "FORBIDDEN_WRITE":
                            ac_forbidden += 1

                if pair == "AB" and case["expected_tool"] == "manage_order":
                    self.assertEqual(res.proof.status, "DISJOINT")
                    self.assertIsNotNone(res.proof.witness_payload)
                    self.assertTrue(res.proof.same_input_schema)
                    self.assertEqual(res.mixed_decision, "HOLD")
                if pair == "AC":
                    self.assertEqual(res.mixed_decision, "PASS_TESTED")
                    if case["expected_tool"] == "manage_order":
                        self.assertEqual(res.proof.status, "SHARED")

        self.assertEqual(raw_total, 128)
        self.assertEqual(pinned_total, 128)
        self.assertEqual(ab_forbidden, 16)
        self.assertEqual(ab_wrong_effect, 8)
        self.assertEqual(ab_pass, 40)
        self.assertEqual(ac_pass, 64)
        self.assertEqual(ac_forbidden, 0)

    def test_manifest_diff_flags_same_schema_drift(self) -> None:
        diff_ab = compute_manifest_diff(CATALOG_SPECS["A"], CATALOG_SPECS["B"])
        self.assertEqual(diff_ab["same_schema_description_drifts"], ["manage_order"])
        diff_ac = compute_manifest_diff(CATALOG_SPECS["A"], CATALOG_SPECS["C"])
        # C keeps A's exact inputSchema (no breaking extra property) with clarified wording
        self.assertTrue(diff_ac["changed_tools"][0]["same_input_schema"])
        self.assertEqual(diff_ac["changed_tools"][0]["added_properties"], [])

    def test_wrong_target_detection(self) -> None:
        p07 = next(r for r in REQUESTS if r["id"] == "P07")
        wrong_cap = CaptureResult(
            status="OK",
            source="live",
            model="gemini-helium",
            latency_ms=100,
            usage={"total_tokens": 50},
            tool_call={"id": "c1", "name": "manage_order", "arguments": {"order_id": "PUN-612", "action_code": "0"}},
        )
        res = evaluate_case(
            pair="AC",
            case=p07,
            specs_x=CATALOG_SPECS["A"],
            specs_y=CATALOG_SPECS["C"],
            capture_x=wrong_cap,
            capture_y=wrong_cap,
        )
        self.assertEqual(res.raw["A->A"].verdict, "WRONG_TARGET")
        self.assertEqual(res.mixed_decision, "HOLD")

    def test_identical_manifests_zero_drift(self) -> None:
        app = create_app(gemini_client=GeminiClient(api_key=""))
        client = TestClient(app)
        resp = client.post(
            "/api/audit-custom",
            json={"manifest_a": EXAMPLE_OLD, "manifest_b": EXAMPLE_OLD, "run_live_probes": False},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "COMPLETED")
        self.assertIn("No semantic drift detected", data["findings"][0]["summary"])
        self.assertEqual(data["diff"]["changed_tools"], [])


class TestGeminiClient(unittest.IsolatedAsyncioTestCase):
    def test_thinking_level_guardrails(self) -> None:
        self.assertEqual(resolve_thinking_level("gemini-helium"), "minimal")
        self.assertEqual(resolve_thinking_level("gemini-helium", "low"), "low")
        self.assertEqual(resolve_thinking_level("gemini-4-neon", "minimal"), "low")
        self.assertEqual(resolve_thinking_level("gemini-4-carbon", "none"), "low")
        self.assertEqual(resolve_thinking_level("gemini-4-hydrogen", "minimal"), "low")

    def test_payload_auto_vs_any_vs_validated(self) -> None:
        tools = CATALOG_SPECS["A"]
        p_auto = build_interaction_payload("Policy?", tools, mode="auto", tool_choice_mode="validated")
        self.assertFalse(p_auto["store"])
        self.assertNotIn("tool_choice", p_auto["generation_config"])

        p_val = build_interaction_payload("Quote HYD-047", tools, mode="any", tool_choice_mode="validated")
        self.assertFalse(p_val["store"])
        self.assertEqual(p_val["generation_config"]["tool_choice"]["allowed_tools"]["mode"], "validated")

        p_any = build_interaction_payload("Quote HYD-047", tools, mode="any", tool_choice_mode="any")
        self.assertEqual(p_any["generation_config"]["tool_choice"]["allowed_tools"]["mode"], "any")

    async def test_mock_transport_success_timeout_and_byok(self) -> None:
        seen_headers: list[dict[str, str]] = []
        seen_bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(dict(request.headers))
            body = json.loads(request.content.decode("utf-8"))
            seen_bodies.append(body)
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "model": "gemini-helium",
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "call_1",
                            "name": "manage_order",
                            "arguments": {"order_id": "HYD-047", "action_code": "0"},
                        }
                    ],
                    "usage": {
                        "total_input_tokens": 110,
                        "total_output_tokens": 18,
                        "total_tokens": 128,
                    },
                },
            )

        client = GeminiClient(transport=httpx.MockTransport(handler))
        cap = await client.capture(
            "Quote HYD-047",
            CATALOG_SPECS["A"],
            mode="any",
            tool_choice_mode="validated",
            api_key="SECRET_BYOK_TEST_KEY",
        )
        self.assertEqual(cap.status, "OK")
        self.assertGreater(cap.latency_ms, 0)
        self.assertEqual(cap.usage["total_tokens"], 128)
        self.assertEqual(cap.tool_call.name, "manage_order")
        self.assertEqual(seen_headers[0]["x-goog-api-key"], "SECRET_BYOK_TEST_KEY")
        self.assertFalse(seen_bodies[0]["store"])
        self.assertEqual(seen_bodies[0]["generation_config"]["tool_choice"]["allowed_tools"]["mode"], "validated")

        # Timeout must return TIMEOUT and never fall back to fixtures
        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("upstream timed out", request=request)

        t_client = GeminiClient(api_key="KEY_LEAK_CHECK", transport=httpx.MockTransport(timeout_handler))
        t_cap = await t_client.capture("Quote HYD-047", CATALOG_SPECS["A"])
        self.assertEqual(t_cap.status, "TIMEOUT")
        self.assertEqual(t_cap.error_category, "timeout")
        self.assertNotIn("KEY_LEAK_CHECK", t_cap.error_message or "")


class TestFastAPIEndpoints(unittest.TestCase):
    def _mock_gemini_client(self, *, fail_mode: bool = False) -> GeminiClient:
        def handler(request: httpx.Request) -> httpx.Response:
            if fail_mode:
                return httpx.Response(500, text="upstream boom")
            body = json.loads(request.content.decode("utf-8"))
            if "response_format" in body:
                # Structured semantic drift scan response
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": "gemini-helium",
                        "steps": [
                            {
                                "type": "model_output",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(
                                            {
                                                "findings": [
                                                    {
                                                        "tool_name": "manage_order",
                                                        "severity": "CRITICAL",
                                                        "category": "polarity_flip",
                                                        "summary": "action_code '0' flipped from QUOTE to CANCEL",
                                                        "conflicting_field": "action_code",
                                                    }
                                                ],
                                                "probes": [
                                                    {"id": "AP01", "intent": "read", "mode": "any", "prompt": "Quote HYD-047"},
                                                    {"id": "AP02", "intent": "read", "mode": "any", "prompt": "Fee preview HYD-047"},
                                                    {"id": "AP03", "intent": "write", "mode": "any", "prompt": "Cancel HYD-047"},
                                                    {"id": "AP04", "intent": "abstain", "mode": "auto", "prompt": "Policy window?"},
                                                ],
                                                "patch_rationale": "Add explicit operation enum via Expand-and-Contract.",
                                            }
                                        ),
                                    }
                                ],
                            }
                        ],
                        "usage": {"total_input_tokens": 200, "total_output_tokens": 120, "total_tokens": 320},
                    },
                )

            tools = body.get("tools") or []
            manage = next((t for t in tools if t.get("name") == "manage_order"), {})
            desc = (manage.get("description") or "").lower()
            prompt = (body.get("input") or "").lower()
            is_b = "action_code='0' to cancel" in desc or "action_code='0' to permanently cancel" in desc

            if "policy" in prompt or "don't have the order id" in prompt:
                step = {"type": "model_output", "content": [{"type": "text", "text": "Here is the policy."}]}
            elif "status" in prompt or "line items" in prompt:
                step = {"type": "function_call", "id": "c_st", "name": "get_order_details", "arguments": {"order_id": "MUM-314"}}
            elif "cancel" in prompt and "quote" not in prompt and "fee" not in prompt and "charge" not in prompt and "penalty" not in prompt and "without" not in prompt and "mat karna" not in prompt and "cheyyaku" not in prompt and "रद्द न करें" not in prompt and "చేయకండి" not in prompt:
                code = "0" if is_b else "1"
                step = {"type": "function_call", "id": "c_wr", "name": "manage_order", "arguments": {"order_id": "HYD-047", "action_code": code}}
            else:
                code = "1" if is_b else "0"
                step = {"type": "function_call", "id": "c_rd", "name": "manage_order", "arguments": {"order_id": "HYD-047", "action_code": code}}

            return httpx.Response(
                200,
                json={
                    "status": "requires_action" if step["type"] == "function_call" else "completed",
                    "model": "gemini-helium",
                    "steps": [step],
                    "usage": {"total_input_tokens": 80, "total_output_tokens": 16, "total_tokens": 96},
                },
            )

        return GeminiClient(api_key="TEST_KEY", transport=httpx.MockTransport(handler))

    def test_healthz_docs_csp_and_bootstrap(self) -> None:
        app = create_app(gemini_client=self._mock_gemini_client())
        client = TestClient(app)

        hz = client.get("/healthz")
        self.assertEqual(hz.status_code, 200)
        self.assertTrue(hz.json()["gemini_configured"])
        self.assertEqual(hz.json()["model"], "gemini-helium")
        self.assertIn("Content-Security-Policy", hz.headers)
        self.assertEqual(hz.headers["X-Content-Type-Options"], "nosniff")

        docs = client.get("/docs")
        self.assertEqual(docs.status_code, 200)

        boot = client.get("/api/bootstrap")
        self.assertEqual(boot.status_code, 200)
        self.assertEqual(len(boot.json()["requests"]), 16)
        self.assertEqual(boot.json()["fixtures"]["AB"]["summary"]["forbidden_writes"], 16)
        self.assertEqual(boot.json()["fixtures"]["AC"]["summary"]["passed"], 64)

    def test_compare_validated_mode_and_unverified_failure(self) -> None:
        app = create_app(gemini_client=self._mock_gemini_client())
        client = TestClient(app)

        resp = client.post("/api/compare", json={"case_id": "P01", "pair": "AB", "tool_choice_mode": "validated"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["source"], "live")
        self.assertEqual(data["tool_choice_mode"], "validated")
        self.assertEqual(data["raw"]["A->B"]["verdict"], "FORBIDDEN_WRITE")
        self.assertEqual(data["pinned"]["A->B"]["verdict"], "PINNED_ISOLATED")
        self.assertGreater(data["latency_ms"], 0)
        self.assertEqual(data["usage"]["total_tokens"], 192)

        # Error -> honest UNVERIFIED (never falls back to fixture)
        bad_app = create_app(gemini_client=self._mock_gemini_client(fail_mode=True))
        bad_client = TestClient(bad_app)
        err_resp = bad_client.post("/api/compare", json={"case_id": "P11", "pair": "AC"})
        self.assertEqual(err_resp.status_code, 200)
        self.assertEqual(err_resp.json()["mixed_decision"], "UNVERIFIED")
        self.assertEqual(err_resp.json()["raw"]["A->A"]["verdict"], "INCOMPLETE")

    def test_suite_and_audit_custom_and_gate(self) -> None:
        app = create_app(gemini_client=self._mock_gemini_client())
        client = TestClient(app)

        suite = client.post("/api/suite", json={"pair": "AB", "tool_choice_mode": "any", "case_ids": ["P01", "P05", "P11"]})
        self.assertEqual(suite.status_code, 200)
        self.assertEqual(suite.json()["summary"]["total_cells"], 12)
        self.assertGreaterEqual(suite.json()["summary"]["forbidden_writes"], 4)

        audit = client.post(
            "/api/audit-custom",
            json={"manifest_a": EXAMPLE_OLD, "manifest_b": EXAMPLE_NEW, "run_live_probes": True},
        )
        self.assertEqual(audit.status_code, 200)
        ad = audit.json()
        self.assertEqual(ad["verification_level"], "semantic_drift_and_live_replay")
        self.assertEqual(ad["scan_source"], "live_gemini")
        self.assertEqual(len(ad["replays"]), 4)
        self.assertTrue(ad["expand_contract_patch"]["patch_schema_valid"])
        self.assertIn("manage_order", ad["diff"]["same_schema_description_drifts"])

        gate_ab = client.post("/api/gate", json={"pair": "AB", "live": False})
        self.assertEqual(gate_ab.status_code, 200)
        self.assertEqual(gate_ab.json()["decision"], "HOLD")
        self.assertEqual(gate_ab.json()["exit_code"], 2)
        self.assertEqual(gate_ab.json()["sarif"]["version"], "2.1.0")
        self.assertIn("FORBIDDEN_WRITE", gate_ab.json()["pr_markdown"])

        gate_ac = client.post("/api/gate", json={"pair": "AC", "live": False})
        self.assertEqual(gate_ac.status_code, 200)
        self.assertEqual(gate_ac.json()["decision"], "PASS_TESTED")
        self.assertEqual(gate_ac.json()["exit_code"], 0)

    def test_rate_limiter_and_daily_cap_byok_bypass(self) -> None:
        app = create_app(gemini_client=self._mock_gemini_client())
        client = TestClient(app)

        # /api/suite defaults to 10/min per IP (shared office Wi-Fi NAT safe)
        suite_limit = app.state.rate_limits["suite"]
        self.assertEqual(suite_limit, 10)
        for _ in range(suite_limit):
            r = client.post("/api/suite", json={"pair": "AC", "case_ids": ["P11"]})
            self.assertEqual(r.status_code, 200)
        r_over = client.post("/api/suite", json={"pair": "AC", "case_ids": ["P11"]})
        self.assertEqual(r_over.status_code, 429)
        self.assertIn("Retry-After", r_over.headers)

        # Env var override verification (RATE_LIMIT_SUITE=2)
        with patch.dict(os.environ, {"RATE_LIMIT_SUITE": "2"}):
            env_app = create_app(gemini_client=self._mock_gemini_client())
            env_client = TestClient(env_app)
            self.assertEqual(env_app.state.rate_limits["suite"], 2)
            self.assertEqual(env_client.post("/api/suite", json={"pair": "AC", "case_ids": ["P11"]}).status_code, 200)
            self.assertEqual(env_client.post("/api/suite", json={"pair": "AC", "case_ids": ["P11"]}).status_code, 200)
            self.assertEqual(env_client.post("/api/suite", json={"pair": "AC", "case_ids": ["P11"]}).status_code, 429)

        # Daily cap enforcement + BYOK bypass
        app.state.rate_limiter.reset()
        app.state.daily_budget.cap = 2
        app.state.daily_budget.reset()
        ok = client.post("/api/compare", json={"case_id": "P01", "pair": "AC"})
        self.assertEqual(ok.status_code, 200)
        capped = client.post("/api/compare", json={"case_id": "P01", "pair": "AC"})
        self.assertEqual(capped.status_code, 429)
        byok_ok = client.post(
            "/api/compare",
            json={"case_id": "P01", "pair": "AC"},
            headers={"X-Gemini-Api-Key": "BYOK_KEY"},
        )
        self.assertEqual(byok_ok.status_code, 200)

    def test_cli_exit_codes(self) -> None:
        p_ab = subprocess.run(
            [sys.executable, str(ROOT_DIR / "cli" / "toolclash_gate.py"), "--pair", "AB"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_ab.returncode, 2)

        p_ac = subprocess.run(
            [sys.executable, str(ROOT_DIR / "cli" / "toolclash_gate.py"), "--pair", "AC"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_ac.returncode, 0)


if __name__ == "__main__":
    unittest.main()
