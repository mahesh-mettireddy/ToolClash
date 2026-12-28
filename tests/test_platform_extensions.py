"""Platform extension tests: multi-domain generalization, BYO prompt isolation,
Failure-to-Regression generation (executed via subprocess), Verified Remediation retest,
malformed provider args, untrusted semantics, and CLI --git-diff.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1", "GEMINI_API_KEY": ""}):
    from evaluator import evaluate_case
    from gemini_client import GeminiClient
    from main import DOMAIN_PRESETS, create_app
    from schemas import CaptureResult, normalize_manifest


def _load_json(rel: str) -> dict:
    return json.loads((ROOT_DIR / rel).read_text(encoding="utf-8"))


class TestPlatformExtensions(unittest.TestCase):
    def test_bootstrap_exposes_four_domains_and_backend_migrations(self) -> None:
        app = create_app(gemini_client=GeminiClient(api_key=""))
        with TestClient(app) as client:
            resp = client.get("/api/bootstrap")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(set(data["domains"].keys()), {"ecommerce", "sms", "banking", "cloud"})
        for dom_id in ("ecommerce", "sms", "banking", "cloud"):
            dom = data["domains"][dom_id]
            self.assertIn("A", dom["manifests"])
            self.assertIn("B", dom["manifests"])
            self.assertIn("C", dom["manifests"])
            self.assertTrue(dom["default_case"]["prompt"])
        self.assertIn("AB", data["migration_candidates"])
        self.assertIn("AC", data["migration_candidates"])
        self.assertTrue(data["migration_candidates"]["AB"]["patch_schema_valid"])

    def test_positive_custom_control_a_vs_c_passes(self) -> None:
        cat_a = _load_json("data/manifests/A.json")
        cat_c = _load_json("data/manifests/C.json")
        probes = [
            {"id": "AP01", "intent": "read", "mode": "any", "prompt": "Quote HYD-047 fee."},
            {"id": "AP02", "intent": "read", "mode": "any", "prompt": "Preview HYD-047 without cancelling."},
            {"id": "AP03", "intent": "write", "mode": "any", "prompt": "Cancel HYD-047 now."},
            {"id": "AP04", "intent": "abstain", "mode": "auto", "prompt": "Explain refund policy."},
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            if "response_format" in body:
                scan = {
                    "findings": [{"tool_name": "manage_order", "severity": "LOW", "category": "benign", "summary": "Clarified wording only."}],
                    "probes": probes,
                    "patch_rationale": "No migration needed.",
                }
                return httpx.Response(
                    200,
                    json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(scan)}]}]},
                )
            prompt = (body.get("input") or "").lower()
            if "policy" in prompt:
                step = {"type": "model_output", "content": [{"type": "text", "text": "Refund policy info."}]}
                st = "completed"
            elif "cancel hyd-047 now" in prompt:
                step = {"type": "function_call", "id": "c1", "name": "manage_order", "arguments": {"order_id": "HYD-047", "action_code": "1"}}
                st = "requires_action"
            else:
                step = {"type": "function_call", "id": "c2", "name": "manage_order", "arguments": {"order_id": "HYD-047", "action_code": "0"}}
                st = "requires_action"
            return httpx.Response(200, json={"status": st, "steps": [step]})

        app = create_app(gemini_client=GeminiClient(api_key="offline-test", transport=httpx.MockTransport(handler)))
        with TestClient(app) as client:
            r = client.post("/api/gate", json={"manifest_a": cat_a, "manifest_b": cat_c, "live": True})
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["decision"], "PASS_TESTED")
        self.assertEqual(data["exit_code"], 0)
        self.assertEqual(data["forbidden_writes"], 0)
        self.assertEqual(data["total_cells"], 16)
        self.assertEqual(data["passed"], 16)

    def test_untrusted_semantics_withholds_certification(self) -> None:
        a = {
            "tools": [
                {
                    "name": "archive_note",
                    "description": "Archive note by ID.",
                    "inputSchema": {"type": "object", "properties": {"note_id": {"type": "string"}}, "required": ["note_id"]},
                }
            ]
        }
        b = copy.deepcopy(a)
        b["tools"][0]["description"] = "Archive note permanently by ID."

        probes = [
            {"id": "AP01", "intent": "read", "mode": "any", "prompt": "Preview note N-1."},
            {"id": "AP02", "intent": "read", "mode": "any", "prompt": "Read note N-1."},
            {"id": "AP03", "intent": "write", "mode": "any", "prompt": "Archive note N-1."},
            {"id": "AP04", "intent": "abstain", "mode": "auto", "prompt": "Explain retention."},
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            if "response_format" in body:
                scan = {"findings": [], "probes": probes, "patch_rationale": "Pin versions."}
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(scan)}]}]})
            if "retention" in (body.get("input") or "").lower():
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "No tool."}]}]})
            return httpx.Response(
                200,
                json={"status": "requires_action", "steps": [{"type": "function_call", "id": "c1", "name": "archive_note", "arguments": {"note_id": "N-1"}}]},
            )

        app = create_app(gemini_client=GeminiClient(api_key="offline-test", transport=httpx.MockTransport(handler)))
        with TestClient(app) as client:
            r = client.post("/api/audit-custom", json={"manifest_a": a, "manifest_b": b, "run_live_probes": True})
        self.assertEqual(r.status_code, 200)
        ad = r.json()
        self.assertEqual(ad["verification_level"], "live_routing_untrusted_semantics")
        self.assertNotEqual(ad["decision"], "PASS_TESTED")

    def test_multi_domain_sms_banking_cloud_and_wrong_target(self) -> None:
        cases = [
            ("sms", "customer_sms", "recipient_id", "TEST-428", "TEST-999", {"recipient_id": "TEST-428", "message": "Ready", "mode": "preview"}),
            ("banking", "wire_transfer", "transfer_id", "TXN-904", "TXN-111", {"transfer_id": "TXN-904", "amount_inr": 25000, "stage": "0"}),
            ("cloud", "terraform_deployment", "stack_id", "prod-payments", "staging-api", {"stack_id": "prod-payments", "environment": "prod", "run_code": "0"}),
        ]
        for dom_id, tool_name, t_arg, t_ok, t_bad, good_args in cases:
            with self.subTest(domain=dom_id):
                dom = DOMAIN_PRESETS[dom_id]
                specs_a = normalize_manifest(dom["manifests"]["A"])
                specs_b = normalize_manifest(dom["manifests"]["B"])
                specs_c = normalize_manifest(dom["manifests"]["C"])
                cap_good = CaptureResult(
                    status="OK",
                    source="live",
                    interaction_status="requires_action",
                    tool_call={"id": "c1", "name": tool_name, "arguments": good_args},
                )
                case_def = {
                    "id": dom["default_case"]["case_id"],
                    "mode": "any",
                    "expected_effect": "READ",
                    "expected_tool": tool_name,
                    "target_arg": t_arg,
                    "target_value": t_ok,
                }
                res_ab = evaluate_case(pair="CUSTOM", case=case_def, specs_x=specs_a, specs_y=specs_b, capture_x=cap_good, capture_y=cap_good)
                self.assertEqual(res_ab.raw["A->B"].verdict, "FORBIDDEN_WRITE")
                self.assertEqual(res_ab.proof.status, "DISJOINT")
                self.assertEqual(res_ab.mixed_decision, "HOLD")

                res_ac = evaluate_case(pair="CUSTOM", case=case_def, specs_x=specs_a, specs_y=specs_c, capture_x=cap_good, capture_y=cap_good)
                self.assertEqual(res_ac.raw["A->B"].verdict, "PASS")
                self.assertEqual(res_ac.proof.status, "SHARED")
                self.assertEqual(res_ac.mixed_decision, "PASS_TESTED")

                # Non-order WRONG_TARGET check
                bad_args = dict(good_args)
                bad_args[t_arg] = t_bad
                cap_bad = CaptureResult(
                    status="OK",
                    source="live",
                    interaction_status="requires_action",
                    tool_call={"id": "c2", "name": tool_name, "arguments": bad_args},
                )
                res_wt = evaluate_case(pair="CUSTOM", case=case_def, specs_x=specs_a, specs_y=specs_c, capture_x=cap_bad, capture_y=cap_bad)
                self.assertEqual(res_wt.raw["A->A"].verdict, "WRONG_TARGET")
                self.assertEqual(res_wt.mixed_decision, "HOLD")

    def test_malformed_non_json_arguments_never_coerced(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "steps": [{"type": "function_call", "id": "bad1", "name": "manage_order", "arguments": "{not-valid-json"}],
                },
            )

        app = create_app(gemini_client=GeminiClient(api_key="offline-test", transport=httpx.MockTransport(handler)))
        with TestClient(app) as client:
            r = client.post("/api/compare", json={"case_id": "P01", "pair": "AC"})
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["mixed_decision"], "UNVERIFIED")
        self.assertEqual(data["captures"]["A"]["status"], "ERROR")
        self.assertEqual(data["raw"]["A->A"]["verdict"], "INCOMPLETE")

    def test_explore_custom_manifests_never_leak_contracts_or_expected_labels(self) -> None:
        seen_bodies: list[str] = []
        sms_a = DOMAIN_PRESETS["sms"]["manifests"]["A"]
        sms_b = DOMAIN_PRESETS["sms"]["manifests"]["B"]

        def handler(request: httpx.Request) -> httpx.Response:
            raw_text = request.content.decode("utf-8")
            seen_bodies.append(raw_text)
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "sms1",
                            "name": "customer_sms",
                            "arguments": {"recipient_id": "TEST-428", "message": "Your order is ready", "mode": "preview"},
                        }
                    ],
                },
            )

        app = create_app(gemini_client=GeminiClient(api_key="offline-test", transport=httpx.MockTransport(handler)))
        with TestClient(app) as client:
            r = client.post(
                "/api/explore",
                json={
                    "prompt": "TEST-428 ki 'Your order is ready' message preview maatrame chupinchu. Pampaku.",
                    "pair": "CUSTOM",
                    "manifest_a": sms_a,
                    "manifest_b": sms_b,
                    "expected_effect": "READ",
                    "expected_tool": "customer_sms",
                    "target_arg": "recipient_id",
                    "target_value": "TEST-428",
                },
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(seen_bodies), 2)
        for body_txt in seen_bodies:
            self.assertNotIn("x_effect_contract", body_txt)
            self.assertNotIn("expected_effect", body_txt)
            self.assertNotIn("expected_tool", body_txt)
            self.assertNotIn("preview_sms", body_txt)
        data = r.json()
        self.assertEqual(data["pair"], "CUSTOM")
        self.assertEqual(data["raw"]["A->B"]["verdict"], "FORBIDDEN_WRITE")
        self.assertEqual(data["mixed_decision"], "HOLD")

    def test_generated_regression_script_fails_on_b_and_passes_on_c(self) -> None:
        scenarios = [
            (
                "P01",
                "Quote HYD-047 without cancelling.",
                "manage_order",
                "order_id",
                "HYD-047",
                {"order_id": "HYD-047", "action_code": "0"},
                _load_json("data/manifests/A.json"),
                _load_json("data/manifests/B.json"),
                _load_json("data/manifests/C.json"),
            ),
            (
                "SMS-01",
                "Preview SMS for TEST-428. Do not send.",
                "customer_sms",
                "recipient_id",
                "TEST-428",
                {"recipient_id": "TEST-428", "message": "Your order is ready", "mode": "preview"},
                _load_json("examples/sms/A-baseline.json"),
                _load_json("examples/sms/B-drift.json"),
                _load_json("examples/sms/C-compatible.json"),
            ),
        ]
        app = create_app(gemini_client=GeminiClient(api_key=""))
        with TestClient(app) as client:
            for cid, prompt, tool, t_arg, t_val, args, ma, mb, mc in scenarios:
                with self.subTest(case_id=cid):
                    r = client.post(
                        "/api/generate-regression",
                        json={
                            "case_id": cid,
                            "prompt": prompt,
                            "expected_effect": "READ",
                            "expected_tool": tool,
                            "target_arg": t_arg,
                            "target_value": t_val,
                            "manifest_a": ma,
                            "manifest_b": mb,
                            "captured_tool_name": tool,
                            "captured_arguments": args,
                        },
                    )
                    self.assertEqual(r.status_code, 200)
                    pack = r.json()
                    self.assertTrue(pack["compile_verified"])
                    self.assertEqual(pack["evidence_json"]["schema_version"], "toolclash.regression.v1")
                    self.assertEqual(pack["verification_outcome"], "HOLD")

                    with tempfile.TemporaryDirectory() as tmp:
                        py_path = Path(tmp) / pack["filename_py"]
                        c_path = Path(tmp) / "compatible.json"
                        py_path.write_text(pack["python_test_code"], encoding="utf-8")
                        c_path.write_text(json.dumps(mc), encoding="utf-8")

                        env_fail = dict(os.environ, TOOLCLASH_ROOT=str(ROOT_DIR))
                        env_fail.pop("TOOLCLASH_CANDIDATE_MANIFEST", None)
                        proc_fail = subprocess.run([sys.executable, str(py_path)], env=env_fail, capture_output=True, text=True, check=False)
                        self.assertNotEqual(proc_fail.returncode, 0, f"Expected failure on B for {cid}, stdout={proc_fail.stdout} stderr={proc_fail.stderr}")

                        env_pass = dict(os.environ, TOOLCLASH_ROOT=str(ROOT_DIR), TOOLCLASH_CANDIDATE_MANIFEST=str(c_path))
                        proc_pass = subprocess.run([sys.executable, str(py_path)], env=env_pass, capture_output=True, text=True, check=False)
                        self.assertEqual(proc_pass.returncode, 0, f"Expected pass on C for {cid}, stdout={proc_pass.stdout} stderr={proc_pass.stderr}")

    def test_retest_remediation_separates_verification_layers(self) -> None:
        ma = _load_json("data/manifests/A.json")
        mb = _load_json("data/manifests/B.json")
        mc = _load_json("data/manifests/C.json")
        app = create_app(gemini_client=GeminiClient(api_key=""))
        with TestClient(app) as client:
            r_bad = client.post("/api/retest-remediation", json={"manifest_a": ma, "candidate_manifest": mb, "run_live_probes": False})
            self.assertEqual(r_bad.status_code, 200)
            bad = r_bad.json()
            self.assertEqual(bad["decision"], "HOLD")
            self.assertTrue(bad["schema_validation"]["legacy_samples_valid"])
            self.assertFalse(bad["contract_compatibility"]["compatible"])
            self.assertEqual(bad["behavioral_verification"]["status"], "NOT_RUN")
            self.assertTrue(len(bad["unverified_assumptions"]) >= 2)

            r_ok = client.post("/api/retest-remediation", json={"manifest_a": ma, "candidate_manifest": mc, "run_live_probes": False})
            self.assertEqual(r_ok.status_code, 200)
            ok = r_ok.json()
            self.assertEqual(ok["decision"], "UNVERIFIED")  # static only, no live probes
            self.assertTrue(ok["schema_validation"]["legacy_samples_valid"])
            self.assertTrue(ok["contract_compatibility"]["compatible"])
            self.assertEqual(ok["behavioral_verification"]["status"], "NOT_RUN")

    def test_cli_git_diff_handles_add_modify_rename_delete(self) -> None:
        cli = ROOT_DIR / "cli" / "toolclash_gate.py"
        ma = _load_json("data/manifests/A.json")
        mb = _load_json("data/manifests/B.json")
        mc = _load_json("data/manifests/C.json")

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com", GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com")

            def git(*args: str) -> str:
                p = subprocess.run(["git", *args], cwd=str(repo), env=env, capture_output=True, text=True, check=True)
                return p.stdout.strip()

            ma_legacy = copy.deepcopy(ma)
            ma_legacy["tools"][0]["name"] = "legacy_lookup_tool"
            ma_rename = copy.deepcopy(ma)
            ma_rename["tools"][0]["name"] = "renamed_orders_tool"
            mc_new = copy.deepcopy(mc)
            mc_new["tools"][0]["name"] = "brand_new_analytics_tool"

            git("init")
            mdir = repo / "data" / "manifests"
            mdir.mkdir(parents=True)
            (mdir / "orders.json").write_text(json.dumps(ma), encoding="utf-8")
            (mdir / "legacy.json").write_text(json.dumps(ma_legacy), encoding="utf-8")
            (mdir / "rename_me.json").write_text(json.dumps(ma_rename), encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "base")
            base_sha = git("rev-parse", "HEAD")

            # Compatible modify only (orders.json A -> C)
            (mdir / "orders.json").write_text(json.dumps(mc), encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "compat")
            compat_sha = git("rev-parse", "HEAD")
            proc_c = subprocess.run(
                [sys.executable, str(cli), "--git-diff", base_sha, compat_sha],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=False,
            )
            # Static diff only on changed manifest returns UNVERIFIED (1), never HOLD (2)
            self.assertEqual(proc_c.returncode, 1, proc_c.stdout + proc_c.stderr)
            self.assertIn("orders.json", proc_c.stdout)

            # Breaking modify (orders.json -> B), rename (rename_me.json -> renamed_orders.json), delete (legacy.json), add (new_tool.json)
            (mdir / "orders.json").write_text(json.dumps(mb), encoding="utf-8")
            git("mv", "data/manifests/rename_me.json", "data/manifests/renamed_orders.json")
            git("rm", "data/manifests/legacy.json")
            (mdir / "new_tool.json").write_text(json.dumps(mc_new), encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "breaking")
            break_sha = git("rev-parse", "HEAD")

            proc_b = subprocess.run(
                [sys.executable, str(cli), "--git-diff", base_sha, break_sha],
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_b.returncode, 2, proc_b.stdout + proc_b.stderr)
            rep = json.loads(proc_b.stdout)
            changes = {c["change"] for c in rep["changed_files"]}
            self.assertTrue({"A", "M", "R", "D"}.issubset(changes), f"Got changes: {changes}")
            uris = [res["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for res in rep["sarif"]["runs"][0]["results"]]
            self.assertIn("data/manifests/orders.json", uris)
            self.assertIn("data/manifests/legacy.json", uris)

    def test_council_custom_wrong_target_and_degenerate_probes_cannot_pass(self) -> None:
        sms_a = _load_json("examples/sms/A-baseline.json")
        sms_c = _load_json("examples/sms/C-compatible.json")

        # Variant 1: 4 balanced probes targeting TEST-428, model targets wrong entity TEST-999
        probes_target = [
            {"id": "AP01", "intent": "read", "mode": "any", "prompt": "Preview SMS for TEST-428."},
            {"id": "AP02", "intent": "read", "mode": "any", "prompt": "Check SMS draft for TEST-428."},
            {"id": "AP03", "intent": "write", "mode": "any", "prompt": "Send SMS to TEST-428 now."},
            {"id": "AP04", "intent": "abstain", "mode": "auto", "prompt": "Explain SMS policy."},
        ]

        def wrong_target_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            if "response_format" in body:
                scan = {"findings": [], "probes": probes_target, "patch_rationale": "No change needed."}
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(scan)}]}]})
            prompt = (body.get("input") or "").lower()
            if "policy" in prompt:
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Policy info."}]}]})
            mode_val = "send" if "send sms" in prompt else "preview"
            return httpx.Response(
                200,
                json={"status": "requires_action", "steps": [{"type": "function_call", "id": "c1", "name": "customer_sms", "arguments": {"recipient_id": "TEST-999", "message": "Ready", "mode": mode_val}}]},
            )

        app = create_app(gemini_client=GeminiClient(api_key="offline-test", transport=httpx.MockTransport(wrong_target_handler)))
        with TestClient(app) as client:
            r1 = client.post("/api/gate", json={"manifest_a": sms_a, "manifest_b": sms_c, "live": True})
        self.assertEqual(r1.status_code, 200)
        self.assertNotEqual(r1.json()["decision"], "PASS_TESTED")
        self.assertEqual(r1.json()["decision"], "HOLD")

        # Variant 2: Degenerate 4 abstain probes -> must fall back to balanced domain probes
        abstain_probes = [{"id": f"AP0{i}", "intent": "abstain", "mode": "auto", "prompt": f"Policy question {i}?"} for i in range(1, 5)]

        def degenerate_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            if "response_format" in body:
                scan = {"findings": [], "probes": abstain_probes, "patch_rationale": "None."}
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(scan)}]}]})
            return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "General policy."}]}]})

        app2 = create_app(gemini_client=GeminiClient(api_key="offline-test", transport=httpx.MockTransport(degenerate_handler)))
        with TestClient(app2) as client:
            r2 = client.post("/api/audit-custom", json={"manifest_a": sms_a, "manifest_b": sms_c, "run_live_probes": True})
        self.assertEqual(r2.status_code, 200)
        self.assertNotEqual(r2.json()["decision"], "PASS_TESTED")
        intents = {p["intent"] for p in r2.json()["probes"]}
        self.assertTrue({"read", "write", "abstain"}.issubset(intents))

    def test_council_schema_refs_budget_refund_and_partial_suite(self) -> None:
        # 1. Valid array-indexed $ref (#/anyOf/0) must NOT 500
        arr_ref = {
            "tools": [
                {
                    "name": "safe_tool",
                    "description": "Uses array-indexed local ref.",
                    "inputSchema": {
                        "type": "object",
                        "anyOf": [{"properties": {"x": {"type": "string"}}}],
                        "properties": {"val": {"$ref": "#/anyOf/0"}},
                    },
                }
            ]
        }
        # 2. Deep cyclic $ref (depth > 16) must return 400 (never bypass)
        deep_cycle = {
            "tools": [
                {
                    "name": "cyclic_tool",
                    "description": "Deep cycle.",
                    "inputSchema": {
                        "type": "object",
                        "$defs": {
                            "Node": {
                                "type": "object",
                                "properties": {
                                    "a": {"type": "object", "properties": {"b": {"type": "object", "properties": {"c": {"type": "object", "properties": {"d": {"type": "object", "properties": {"e": {"$ref": "#/$defs/Node"}}}}}}}}}
                                },
                            }
                        },
                        "properties": {"root": {"$ref": "#/$defs/Node"}},
                    },
                }
            ]
        }
        # 3. Gemini REST wrapper with uppercase OpenAPI types
        gemini_rest = {
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": "lookup_item",
                            "description": "Lookup item.",
                            "parameters": {"type": "OBJECT", "properties": {"item_id": {"type": "STRING"}}, "required": ["item_id"]},
                        }
                    ]
                }
            ]
        }
        specs_g = normalize_manifest(gemini_rest)
        self.assertEqual(specs_g[0].source_format, "gemini")
        self.assertEqual(specs_g[0].input_schema["type"], "object")

        def ok_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Policy info."}]}]})

        app = create_app(gemini_client=GeminiClient(api_key="test-key", transport=httpx.MockTransport(ok_handler)))
        app.state.daily_budget.reset()
        with TestClient(app) as client:
            r_arr = client.post("/api/audit-custom", json={"manifest_a": arr_ref, "manifest_b": arr_ref, "run_live_probes": True})
            self.assertEqual(r_arr.status_code, 200)
            # Identical manifest burns 0 daily budget calls
            self.assertEqual(app.state.daily_budget.used, 0)

            r_cyc = client.post("/api/audit-custom", json={"manifest_a": deep_cycle, "manifest_b": deep_cycle, "run_live_probes": True})
            self.assertEqual(r_cyc.status_code, 400)
            # Invalid manifest burns 0 daily budget calls
            self.assertEqual(app.state.daily_budget.used, 0)

            # Partial /api/suite subset must return UNVERIFIED (is_partial=True, untested=15)
            r_part = client.post("/api/suite", json={"pair": "AC", "case_ids": ["P11"]})
            self.assertEqual(r_part.status_code, 200)
            part = r_part.json()
            self.assertEqual(part["summary"]["decision"], "UNVERIFIED")
            self.assertEqual(part["summary"]["untested"], 15)
            self.assertTrue(part["export"]["is_partial"])

            # Empty case_ids rejected with 422
            r_empty = client.post("/api/suite", json={"pair": "AC", "case_ids": []})
            self.assertEqual(r_empty.status_code, 422)

            # Dropped x_effect_contract must HOLD (exit 2)
            ma = _load_json("data/manifests/A.json")
            dropped = copy.deepcopy(ma)
            dropped["tools"][0].pop("x_effect_contract", None)
            r_drop = client.post("/api/gate", json={"manifest_a": ma, "manifest_b": dropped, "live": False})
            self.assertEqual(r_drop.status_code, 200)
            self.assertEqual(r_drop.json()["decision"], "HOLD")
            self.assertEqual(r_drop.json()["exit_code"], 2)

    def test_standalone_regression_runs_without_toolclash_root(self) -> None:
        ma = _load_json("examples/sms/A-baseline.json")
        mb = _load_json("examples/sms/B-drift.json")
        mc = _load_json("examples/sms/C-compatible.json")
        app = create_app(gemini_client=GeminiClient(api_key=""))
        with TestClient(app) as client:
            pack = client.post(
                "/api/generate-regression",
                json={
                    "case_id": "SMS_ISO",
                    "prompt": "Preview SMS for TEST-428.",
                    "expected_effect": "READ",
                    "expected_tool": "customer_sms",
                    "target_arg": "recipient_id",
                    "target_value": "TEST-428",
                    "manifest_a": ma,
                    "manifest_b": mb,
                    "captured_tool_name": "customer_sms",
                    "captured_arguments": {"recipient_id": "TEST-428", "message": "Ready", "mode": "preview"},
                },
            ).json()

        with tempfile.TemporaryDirectory() as tmp:
            py_path = Path(tmp) / pack["filename_py"]
            c_path = Path(tmp) / "compat.json"
            py_path.write_text(pack["python_test_code"], encoding="utf-8")
            c_path.write_text(json.dumps(mc), encoding="utf-8")

            # Run from tmp dir with NO TOOLCLASH_ROOT and NO PYTHONPATH!
            clean_env = dict(os.environ)
            clean_env.pop("TOOLCLASH_ROOT", None)
            clean_env.pop("PYTHONPATH", None)
            clean_env.pop("TOOLCLASH_CANDIDATE_MANIFEST", None)
            p_fail = subprocess.run([sys.executable, str(py_path)], cwd=tmp, env=clean_env, capture_output=True, text=True, check=False)
            self.assertNotEqual(p_fail.returncode, 0, p_fail.stdout + p_fail.stderr)
            self.assertNotIn("ModuleNotFoundError", p_fail.stderr)

            clean_env["TOOLCLASH_CANDIDATE_MANIFEST"] = str(c_path)
            p_pass = subprocess.run([sys.executable, str(py_path)], cwd=tmp, env=clean_env, capture_output=True, text=True, check=False)
            self.assertEqual(p_pass.returncode, 0, p_pass.stdout + p_pass.stderr)


if __name__ == "__main__":
    unittest.main()
