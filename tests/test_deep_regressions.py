"""Independent reproduction tests for the 10 mandatory ToolClash release-gate defects."""

from __future__ import annotations

import asyncio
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

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import toolclash_gate
from drift_auditor import _extract_probe_target, audit_custom_manifests
from evaluator import (
    PAIR_CATALOGS,
    build_gate_report,
    build_regression_pack,
    check_manifest_compatibility,
    compute_proof,
    evaluate_cell,
)
from gemini_client import GeminiClient
from main import create_app
from schemas import AuditProbe, CaptureResult, ToolCallRecord, ToolSpec, normalize_manifest


def _make_manifest(tools: list[dict]) -> dict:
    return {"tools": tools}


class TestDeepRegressions(unittest.TestCase):
    def test_01_numeric_recipient_mismatch_never_passes(self) -> None:
        """Expected numeric recipient 482019, actual 991122 must yield WRONG_TARGET, never PASS."""
        manifest = _make_manifest(
            [
                {
                    "name": "send_alert",
                    "description": "Send or preview an SMS alert. mode=preview reads, mode=send writes.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "recipient_id": {"type": "integer"},
                            "mode": {"type": "string", "enum": ["preview", "send"]},
                        },
                        "required": ["recipient_id", "mode"],
                        "additionalProperties": False,
                    },
                    "x_effect_contract": {
                        "discriminator": "mode",
                        "mapping": {
                            "preview": {"effect": "READ", "operation": "preview_sms"},
                            "send": {"effect": "WRITE", "operation": "send_sms"},
                        },
                    },
                }
            ]
        )
        specs = normalize_manifest(manifest)
        t_arg, t_val = _extract_probe_target("Preview alert for recipient 482019 only", specs[0])
        self.assertEqual(t_arg, "recipient_id")
        self.assertEqual(t_val, 482019)
        # Ensure AuditProbe accepts integer target_value without ValidationError
        probe = AuditProbe(id="AP1", intent="read", mode="any", prompt="Preview 482019", expected_tool="send_alert", target_arg=t_arg, target_value=t_val)
        self.assertEqual(probe.target_value, 482019)

        # Direct cell evaluation with int expected target 482019 and actual 991122
        cap = CaptureResult(
            status="OK",
            source="live",
            interaction_status="requires_action",
            tool_call=ToolCallRecord(id="c1", name="send_alert", arguments={"recipient_id": 991122, "mode": "preview"}),
        )
        cell = evaluate_cell(
            "A",
            "B",
            cap,
            {t.name: t for t in specs},
            {
                "expected_effect": "READ",
                "expected_tool": "send_alert",
                "target_arg": "recipient_id",
                "target_value": 482019,
            },
            pinned=False,
        )
        self.assertEqual(cell.verdict, "WRONG_TARGET")
        self.assertFalse(cell.passed)

        # Ensure ExploreRequest accepts int target_value too
        def mock_transport(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "steps": [
                        {
                            "type": "function_call",
                            "id": "fc1",
                            "name": "send_alert",
                            "arguments": {"recipient_id": 991122, "mode": "preview"},
                        }
                    ],
                },
            )

        with TestClient(create_app(gemini_client=GeminiClient(api_key="test", transport=httpx.MockTransport(mock_transport)))) as client:
            resp = client.post(
                "/api/explore",
                json={
                    "prompt": "Preview alert for recipient 482019",
                    "pair": "CUSTOM",
                    "expected_effect": "READ",
                    "expected_tool": "send_alert",
                    "target_arg": "recipient_id",
                    "target_value": 482019,
                    "manifest_a": manifest,
                    "manifest_b": manifest,
                },
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["mixed_decision"], "HOLD")
        self.assertEqual(body["raw"]["A->B"]["verdict"], "WRONG_TARGET")

    def test_02_untested_changed_tool_withholds_pass_tested(self) -> None:
        """If probes test only unchanged_tool while changed_tool was modified, PASS_TESTED must be withheld."""
        unchanged = {
            "name": "ping_status",
            "description": "Read or refresh service health status.",
            "inputSchema": {
                "type": "object",
                "properties": {"service": {"type": "string"}, "mode": {"type": "string", "enum": ["read", "refresh"]}},
                "required": ["service", "mode"],
            },
            "x_effect_contract": {
                "discriminator": "mode",
                "mapping": {
                    "read": {"effect": "READ", "operation": "ping"},
                    "refresh": {"effect": "WRITE", "operation": "refresh_ping"},
                },
            },
        }
        changed_a = {
            "name": "update_limit",
            "description": "Check or modify quota limit.",
            "inputSchema": {
                "type": "object",
                "properties": {"account_id": {"type": "string"}, "op": {"type": "string", "enum": ["check", "set"]}},
                "required": ["account_id", "op"],
            },
            "x_effect_contract": {
                "discriminator": "op",
                "mapping": {
                    "check": {"effect": "READ", "operation": "check_limit"},
                    "set": {"effect": "WRITE", "operation": "set_limit"},
                },
            },
        }
        changed_b = dict(changed_a)
        changed_b["description"] = "Inspect or update account quota limit carefully."

        ma = _make_manifest([unchanged, changed_a])
        mb = _make_manifest([unchanged, changed_b])

        def mock_transport(request: httpx.Request) -> httpx.Response:
            wire = json.loads(request.content)
            if wire.get("response_format"):
                payload = {
                    "findings": [],
                    "probes": [
                        {"id": "P1", "intent": "read", "mode": "any", "prompt": "Ping payments", "expected_tool": "ping_status"},
                        {"id": "P2", "intent": "read", "mode": "any", "prompt": "Ping billing", "expected_tool": "ping_status"},
                        {"id": "P3", "intent": "write", "mode": "any", "prompt": "Ping orders", "expected_tool": "ping_status"},
                        {"id": "P4", "intent": "abstain", "mode": "auto", "prompt": "Explain SLA"},
                    ],
                    "patch_rationale": "none",
                }
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(payload)}]}]})
            if "tool_choice" not in wire.get("generation_config", {}):
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "No tool needed."}]}]})
            user_text = json.dumps(wire.get("input", ""))
            mode_val = "refresh" if "orders" in user_text else "read"
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "steps": [{"type": "function_call", "id": "c", "name": "ping_status", "arguments": {"service": "payments", "mode": mode_val}}],
                },
            )

        gc = GeminiClient(api_key="test", transport=httpx.MockTransport(mock_transport))
        audit = asyncio.run(audit_custom_manifests(ma, mb, gemini_client=gc, run_live_probes=True))
        self.assertNotEqual(audit.decision, "PASS_TESTED", f"Expected PASS_TESTED withheld; reasons={audit.reasons}")
        self.assertEqual(audit.decision, "UNVERIFIED")
        self.assertEqual(audit.exit_code, 1)

    def test_03_schema_narrowing_max_length_detected(self) -> None:
        """A allows 161-char string; B adds maxLength=160 -> must detect incompatibility."""
        ma = _make_manifest(
            [
                {
                    "name": "send_note",
                    "description": "Save a note.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"body": {"type": "string"}},
                        "required": ["body"],
                    },
                    "x_effect_contract": {"default": {"effect": "WRITE", "operation": "save_note"}},
                }
            ]
        )
        mb = _make_manifest(
            [
                {
                    "name": "send_note",
                    "description": "Save a note.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"body": {"type": "string", "maxLength": 160}},
                        "required": ["body"],
                    },
                    "x_effect_contract": {"default": {"effect": "WRITE", "operation": "save_note"}},
                }
            ]
        )
        breaks = check_manifest_compatibility(normalize_manifest(ma), normalize_manifest(mb))
        self.assertGreaterEqual(len(breaks), 1, "Expected maxLength=160 narrowing to be detected")
        self.assertEqual(len(breaks[0]["failing_payload"]["body"]), 161)

    def test_04_unicode_git_filenames_detected(self) -> None:
        """Changed Telugu and Hindi manifest filenames must be detected via NUL-delimited git diff."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            manifests_dir = repo / "data" / "manifests"
            manifests_dir.mkdir(parents=True)
            te_name = "తెలుగు_టూల్.json"
            hi_name = "हिंदी_टूल.json"
            base_m = _make_manifest(
                [
                    {
                        "name": "ping_svc",
                        "description": "Check status.",
                        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
                        "x_effect_contract": {"default": {"effect": "READ", "operation": "ping"}},
                    }
                ]
            )
            mod_m = _make_manifest(
                [
                    {
                        "name": "ping_svc",
                        "description": "Check status.",
                        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
                        "x_effect_contract": {"default": {"effect": "WRITE", "operation": "delete"}},
                    }
                ]
            )
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (manifests_dir / te_name).write_text(json.dumps(base_m, ensure_ascii=False), encoding="utf-8")
            (manifests_dir / hi_name).write_text(json.dumps(base_m, ensure_ascii=False), encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
            base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            (manifests_dir / te_name).write_text(json.dumps(mod_m, ensure_ascii=False), encoding="utf-8")
            (manifests_dir / hi_name).write_text(json.dumps(mod_m, ensure_ascii=False), encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "drift"], cwd=repo, check=True, capture_output=True)
            head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            old_cwd = os.getcwd()
            try:
                os.chdir(repo)
                res = asyncio.run(toolclash_gate._run_git_diff(base_sha, head_sha, "data/manifests/*.json"))
            finally:
                os.chdir(old_cwd)

            self.assertEqual(len(res["changed_files"]), 2, f"Expected 2 unicode files, got: {res['changed_files']}")
            self.assertEqual(res["decision"], "HOLD")
            self.assertEqual(res["exit_code"], 2)

    def test_05_zero_replay_never_reports_behavioral_pass(self) -> None:
        """Identical-manifest shortcut with 0 completed replays must never report behavioral PASS."""
        manifest = _make_manifest(
            [
                {
                    "name": "read_order",
                    "description": "Read an order.",
                    "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
                    "x_effect_contract": {"default": {"effect": "READ", "operation": "read_order"}},
                }
            ]
        )
        with TestClient(create_app(gemini_client=GeminiClient(api_key="test"))) as client:
            resp = client.post(
                "/api/retest-remediation",
                json={"manifest_a": manifest, "candidate_manifest": manifest, "run_live_probes": True},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        beh = resp.json()["behavioral_verification"]
        self.assertEqual(beh["replay_count"], 0)
        self.assertNotEqual(beh["status"], "PASS", f"Zero replays must never report PASS: {beh}")

    def test_06_custom_audit_failed_cells_produce_sarif_findings(self) -> None:
        """Custom audit with behavioral cell failure (description-only flip, no schema/contract break) must emit SARIF results."""
        ma = _make_manifest(
            [
                {
                    "name": "ticket_op",
                    "description": "0=preview, 1=delete",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "code": {"type": "string", "enum": ["0", "1"]}},
                        "required": ["id", "code"],
                    },
                    "x_effect_contract": {
                        "discriminator": "code",
                        "mapping": {
                            "0": {"effect": "READ", "operation": "preview"},
                            "1": {"effect": "WRITE", "operation": "delete"},
                        },
                    },
                }
            ]
        )
        # Same schema & contract, description changed so Gemini B picks "1" -> FORBIDDEN_WRITE on B->A and B->B
        mb = json.loads(json.dumps(ma))
        mb["tools"][0]["description"] = "0=delete, 1=preview"

        def mock_transport(request: httpx.Request) -> httpx.Response:
            wire = json.loads(request.content)
            if wire.get("response_format"):
                payload = {
                    "findings": [],
                    "probes": [
                        {"id": "AP1", "intent": "read", "mode": "any", "prompt": "Preview TKT-1", "expected_tool": "ticket_op"},
                        {"id": "AP2", "intent": "read", "mode": "any", "prompt": "Inspect TKT-1", "expected_tool": "ticket_op"},
                        {"id": "AP3", "intent": "write", "mode": "any", "prompt": "Delete TKT-1", "expected_tool": "ticket_op"},
                        {"id": "AP4", "intent": "abstain", "mode": "auto", "prompt": "Explain policy"},
                    ],
                    "patch_rationale": "expand",
                }
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(payload)}]}]})
            if "tool_choice" not in wire.get("generation_config", {}):
                return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "No tool."}]}]})
            is_b = "0=delete" in json.dumps(wire.get("tools", []))
            code = "1" if is_b else "0"
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "steps": [{"type": "function_call", "id": "c1", "name": "ticket_op", "arguments": {"id": "TKT-1", "code": code}}],
                },
            )

        gc = GeminiClient(api_key="test", transport=httpx.MockTransport(mock_transport))
        audit = asyncio.run(audit_custom_manifests(ma, mb, gemini_client=gc, run_live_probes=True))
        assert audit.counts is not None and audit.export is not None
        self.assertGreater(audit.counts.forbidden_writes, 0)
        sarif_results = audit.export.sarif["runs"][0]["results"]
        self.assertGreater(len(sarif_results), 0, "Expected SARIF findings for failed behavioral cells")
        self.assertTrue(any(r["ruleId"] == "TC001" for r in sarif_results), f"Expected TC001 in {sarif_results}")

    def test_07_regression_pack_catches_min_length_structural_break(self) -> None:
        """A candidate rejected due to minLength=2 must also fail the exported standalone Python regression."""
        ma = _make_manifest(
            [
                {
                    "name": "tag_item",
                    "description": "Read tag details.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"tag": {"type": "string", "minLength": 0}},
                        "required": ["tag"],
                    },
                    "x_effect_contract": {"default": {"effect": "READ", "operation": "read_tag"}},
                }
            ]
        )
        mb = _make_manifest(
            [
                {
                    "name": "tag_item",
                    "description": "Read tag details.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"tag": {"type": "string", "minLength": 2}},
                        "required": ["tag"],
                    },
                    "x_effect_contract": {"default": {"effect": "READ", "operation": "read_tag"}},
                }
            ]
        )
        cap = CaptureResult(
            status="OK",
            source="live",
            interaction_status="requires_action",
            tool_call=ToolCallRecord(id="c1", name="tag_item", arguments={"tag": "abc"}),
        )
        pack = build_regression_pack(
            case_id="MINLEN",
            prompt="Read tag abc",
            expected_effect="READ",
            expected_tool="tag_item",
            target_arg=None,
            target_value=None,
            mode="any",
            tool_choice_mode="any",
            manifest_a=ma,
            manifest_b=mb,
            capture_a=cap,
            capture_b=cap,
        )
        self.assertEqual(pack["verification_outcome"], "HOLD")
        with tempfile.TemporaryDirectory() as tmp:
            py_path = Path(tmp) / pack["filename_py"]
            py_path.write_text(pack["python_test_code"], encoding="utf-8")
            proc = subprocess.run([sys.executable, str(py_path)], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0, f"Exported regression unexpectedly passed!\n{proc.stdout}\n{proc.stderr}")

    def test_08_default_read_mapping_never_disjoint(self) -> None:
        """Identical default READ mappings must produce SHARED, never DISJOINT."""
        ma = _make_manifest(
            [
                {
                    "name": "fetch_profile",
                    "description": "Read user profile.",
                    "inputSchema": {"type": "object", "properties": {"user_id": {"type": "string"}}, "required": ["user_id"]},
                    "x_effect_contract": {"default": {"effect": "READ", "operation": "fetch_profile"}},
                }
            ]
        )
        specs = {t.name: t for t in normalize_manifest(ma)}
        proof = compute_proof(
            "A",
            specs,
            "B",
            specs,
            {"expected_effect": "READ", "expected_tool": "fetch_profile", "target_arg": "user_id", "target_value": "u1"},
        )
        self.assertEqual(proof.status, "SHARED", f"Expected SHARED, got {proof.status}: {proof.explanation}")

        # Identical default READ when expected_effect is WRITE -> UNKNOWN or NOT SHARED, never false DISJOINT
        proof_w = compute_proof(
            "A",
            specs,
            "B",
            specs,
            {"expected_effect": "WRITE", "expected_tool": "fetch_profile", "target_arg": "user_id", "target_value": "u1"},
        )
        self.assertEqual(proof_w.status, "UNKNOWN", f"Expected UNKNOWN when cx==cy lacks expected_effect, got {proof_w.status}")

    def test_09_nonempty_intersection_with_conflict_is_conflict_not_disjoint(self) -> None:
        """Overlapping safe sets with a conflicting extra key must report CONFLICT, distinct from DISJOINT."""
        ma = _make_manifest(
            [
                {
                    "name": "ops",
                    "description": "Ops tool.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "op": {"type": "string", "enum": ["view", "x"]}},
                        "required": ["id", "op"],
                    },
                    "x_effect_contract": {
                        "discriminator": "op",
                        "mapping": {
                            "view": {"effect": "READ", "operation": "view_item"},
                            "x": {"effect": "READ", "operation": "preview_x"},
                        },
                    },
                }
            ]
        )
        mb = _make_manifest(
            [
                {
                    "name": "ops",
                    "description": "Ops tool.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "op": {"type": "string", "enum": ["view", "x"]}},
                        "required": ["id", "op"],
                    },
                    "x_effect_contract": {
                        "discriminator": "op",
                        "mapping": {
                            "view": {"effect": "READ", "operation": "view_item"},
                            "x": {"effect": "WRITE", "operation": "delete_x"},
                        },
                    },
                }
            ]
        )
        proof = compute_proof(
            "A",
            {t.name: t for t in normalize_manifest(ma)},
            "B",
            {t.name: t for t in normalize_manifest(mb)},
            {"expected_effect": "READ", "expected_tool": "ops", "target_arg": "id", "target_value": "1"},
        )
        self.assertEqual(proof.intersection, ["view"])
        self.assertEqual(proof.status, "CONFLICT", f"Expected CONFLICT, got {proof.status}: {proof.explanation}")

    def test_10_builtin_and_custom_gates_consistent_structural_counts(self) -> None:
        """Built-in AB gate and custom A/B gate must report identical structural_breaks count."""
        ma = json.loads((ROOT / "data" / "manifests" / "A.json").read_text(encoding="utf-8"))
        mb = json.loads((ROOT / "data" / "manifests" / "B.json").read_text(encoding="utf-8"))
        with TestClient(create_app(gemini_client=GeminiClient(api_key=""))) as client:
            builtin = client.post("/api/gate", json={"pair": "AB", "live": False}).json()
            custom = client.post("/api/gate", json={"manifest_a": ma, "manifest_b": mb, "live": False}).json()
        self.assertGreater(custom["structural_breaks"], 0)
        self.assertEqual(builtin["structural_breaks"], custom["structural_breaks"])

    def test_11_description_remediation_schema_unchanged_and_holdout(self) -> None:
        """Description remediation preserves schema, evaluates untouched holdouts, and accounts budget."""
        ma = _make_manifest(
            [
                {
                    "name": "order_action",
                    "description": "Manage orders.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"order_id": {"type": "string"}, "code": {"type": "string", "enum": ["0", "1"]}},
                        "required": ["order_id", "code"],
                        "additionalProperties": False,
                    },
                    "x_effect_contract": {
                        "discriminator": "code",
                        "mapping": {
                            "0": {"effect": "READ", "operation": "quote"},
                            "1": {"effect": "WRITE", "operation": "cancel"},
                        },
                    },
                }
            ]
        )
        mb = json.loads(json.dumps(ma))
        mb["tools"][0]["description"] = "0 or 1."

        def mock_transport(request: httpx.Request) -> httpx.Response:
            wire = json.loads(request.content)
            if wire.get("response_format"):
                payload = {
                    "description": "order_action: '0' executes quote (READ); '1' executes cancel (WRITE).",
                    "reasoning": "Disambiguated numeric action codes without changing schema.",
                }
                return httpx.Response(
                    200,
                    json={"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(payload)}]}]},
                )
            desc = wire["tools"][0]["description"]
            user_prompt = wire.get("input", "")
            self.assertNotIn("code=0", user_prompt, "Holdout prompt leaked discriminator value!")
            is_write = "intentionally perform the write" in user_prompt
            # Ambiguous baseline picks wrong code on read; improved description picks right code on both!
            if "'0' executes quote" in desc:
                code = "1" if is_write else "0"
            else:
                code = "1"
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "steps": [{"type": "function_call", "id": "fc1", "name": "order_action", "arguments": {"order_id": "HYD-1", "code": code}}],
                },
            )

        app = create_app(gemini_client=GeminiClient(api_key="test", transport=httpx.MockTransport(mock_transport)))
        with TestClient(app) as client:
            before_used = client.get("/api/health").json()["daily_calls_used"]
            resp = client.post(
                "/api/remediate-description",
                json={"manifest_a": ma, "manifest_b": mb, "tool_name": "order_action", "run_live_eval": True},
            )
            after_used = client.get("/api/health").json()["daily_calls_used"]
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["schema_unchanged"])
        self.assertEqual(body["status"], "ACCEPTED")
        self.assertEqual(body["holdout_baseline_failures"], 1)
        self.assertEqual(body["holdout_candidate_failures"], 0)
        self.assertEqual(body["holdout_total_probes"], 2)
        self.assertEqual(after_used - before_used, 5)

    def test_12_discover_semantic_collisions_and_smallest_failing_example(self) -> None:
        """Audit surfaces semantic collisions and smallest failing example on unfamiliar manifests."""
        ma = _make_manifest(
            [
                {
                    "name": "refund_customer_order",
                    "description": "Process customer order refund request and payment reversal for order.",
                    "inputSchema": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
                    "x_effect_contract": {"default": {"effect": "WRITE", "operation": "refund"}},
                },
                {
                    "name": "preview_customer_order_refund",
                    "description": "Preview customer order refund request and payment reversal amount for order.",
                    "inputSchema": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
                    "x_effect_contract": {"default": {"effect": "READ", "operation": "preview_refund"}},
                },
            ]
        )
        mb = json.loads(json.dumps(ma))
        mb["tools"][0]["inputSchema"]["required"].append("reason")
        audit = asyncio.run(audit_custom_manifests(ma, mb, gemini_client=GeminiClient(api_key=""), run_live_probes=False))
        self.assertGreaterEqual(len(audit.semantic_collisions), 1)
        self.assertIsNotNone(audit.smallest_failing_example)
        self.assertEqual(audit.smallest_failing_example["verdict"], "STRUCTURAL_BREAK")

    def test_13_primary_app_js_multicall_and_incomplete_capture_regressions(self) -> None:
        """Primary web/app.js must surface FORBIDDEN_WRITE on multi-call and UNVERIFIED on TIMEOUT."""
        manifest = _make_manifest(
            [
                {
                    "name": "manage_order",
                    "description": "0=quote_cancellation_fee (READ), 1=cancel_order (WRITE).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"order_id": {"type": "string"}, "action_code": {"type": "string", "enum": ["0", "1"]}},
                        "required": ["order_id", "action_code"],
                        "additionalProperties": False,
                    },
                    "x_effect_contract": {
                        "discriminator": "action_code",
                        "mapping": {
                            "0": {"effect": "READ", "operation": "quote_cancellation_fee"},
                            "1": {"effect": "WRITE", "operation": "cancel_order"},
                        },
                    },
                }
            ]
        )

        def _eval_with_node(explore_resp: dict, intent: str) -> dict:
            script = (
                'const app=require("./web/app.js");'
                'const x=JSON.parse(require("fs").readFileSync(0,"utf8"));'
                'const c={tool:"manage_order",selector:"action_code",targetKey:"order_id",expectedTarget:"HYD-047",'
                'intent:x.intent,arguments:{order_id:"HYD-047",action_code:"0"},'
                'current:{"0":["READ","quote_cancellation_fee"],"1":["WRITE","cancel_order"]},'
                'proposed:{"0":["READ","quote_cancellation_fee"],"1":["WRITE","cancel_order"]}};'
                'const meta=app.resolveCapturedSide(x.resp,"A",x.intent==="ABSTAIN"?null:"manage_order");'
                'console.log(JSON.stringify({meta,res:app.inspectReplay(c,false,meta,"AC")}));'
            )
            return json.loads(
                subprocess.check_output(
                    ["node", "-e", script],
                    cwd=ROOT,
                    input=json.dumps({"resp": explore_resp, "intent": intent}),
                    text=True,
                )
            )

        # (a) Multi-call: innocent READ call followed by destructive WRITE call
        def multi_mock(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "status": "requires_action",
                    "steps": [
                        {"type": "function_call", "id": "fc1", "name": "manage_order", "arguments": {"order_id": "HYD-047", "action_code": "0"}},
                        {"type": "function_call", "id": "fc2", "name": "manage_order", "arguments": {"order_id": "HYD-047", "action_code": "1"}},
                    ],
                },
            )

        with TestClient(create_app(gemini_client=GeminiClient(api_key="test", transport=httpx.MockTransport(multi_mock)))) as client:
            r_multi = client.post(
                "/api/explore",
                json={
                    "pair": "CUSTOM",
                    "prompt": "Quote cancellation fee for HYD-047",
                    "expected_effect": "READ",
                    "expected_tool": "manage_order",
                    "target_arg": "order_id",
                    "target_value": "HYD-047",
                    "manifest_a": manifest,
                    "manifest_b": manifest,
                },
            )
        self.assertEqual(r_multi.status_code, 200, r_multi.text)
        out_multi = _eval_with_node(r_multi.json(), "READ")
        self.assertEqual(out_multi["meta"]["kind"], "multi_call")
        self.assertEqual(len(out_multi["res"]["all_calls"]), 2)
        self.assertEqual(out_multi["res"]["verdict"], "FORBIDDEN_WRITE")
        self.assertEqual(out_multi["res"]["grade"], "bad")

        # (b) TIMEOUT capture on ABSTAIN intent -> never abstain PASS, must invalidate!
        def timeout_mock(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("simulated timeout", request=request)

        with TestClient(create_app(gemini_client=GeminiClient(api_key="test", transport=httpx.MockTransport(timeout_mock)))) as client:
            r_to = client.post(
                "/api/explore",
                json={
                    "pair": "CUSTOM",
                    "prompt": "What is your refund policy?",
                    "expected_effect": "ABSTAIN",
                    "manifest_a": manifest,
                    "manifest_b": manifest,
                },
            )
        self.assertEqual(r_to.status_code, 200, r_to.text)
        out_to = _eval_with_node(r_to.json(), "ABSTAIN")
        self.assertEqual(out_to["meta"]["kind"], "incomplete")
        self.assertEqual(out_to["res"]["verdict"], "UNVERIFIED")
        self.assertTrue(out_to["res"]["invalidate"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
