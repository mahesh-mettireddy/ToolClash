"""Offline regression checks for mahesh-mettireddy/ToolClash at 04a487a.

With the repository requirements installed, run from the checkout root using
    python /path/to/test_toolclash_review.py -v
Or copy the file under tests/ and run python -m unittest discover -s tests -v.
All Gemini responses are local httpx test doubles. No account or credits needed.
The assertions describe the intended post-fix behavior. Preserve the two controls.

Additional manual UI checks
1. In a fresh browser session select A to C, Live, then the audit ledger.
   Before Run, expect 0/16 live cases and no release approval. Repeat after
   reloading a Live link. One completed case should give 1/16.
2. Feed the timeout control's suite to the frontend. The workbench, ledger,
   and export should agree on UNVERIFIED, zero passes and 64 incomplete cells.
3. Switch the pair, prompt or tool choice while a request is pending.
   Its result belongs only to the original run. Check the export too.
4. Check that the PR workflow treats AC=0 and AB=2 as passing controls,
   then evaluates the actual base and candidate manifests separately.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

ROOT = Path.cwd()
if not (ROOT / "data/manifests/A.json").is_file():
    raise RuntimeError("Run from the ToolClash repository root.")
sys.path.insert(0, str(ROOT))
with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1", "GEMINI_API_KEY": ""}):
    from gemini_client import GeminiClient
    from main import create_app


def catalog(name):
    return json.loads((ROOT / "data/manifests" / f"{name}.json").read_text(encoding="utf-8"))


def no_calls(request):
    raise AssertionError("Unexpected Gemini request on a static check")


def post(url, body, handler=no_calls):
    gemini = GeminiClient(api_key="offline-test-key", transport=httpx.MockTransport(handler))
    with TestClient(create_app(gemini_client=gemini)) as client:
        res = client.post("/api/" + url, json=body)
    res.raise_for_status()
    return res.json()


def static_gate(candidate):
    return post("gate", {"manifest_a": catalog("A"), "manifest_b": candidate, "live": False})


def proposed_calls(*codes):
    return httpx.Response(200, json={
        "status": "requires_action",
        "steps": [
            {"type": "function_call", "name": "manage_order", "id": f"call-{i}",
             "arguments": {"order_id": "HYD-047", "action_code": code}}
            for i, code in enumerate(codes)
        ],
    })


class ReleaseChecks(unittest.TestCase):
    def test_control_built_in_pairs(self):
        for pair, decision, code in (("AC", "PASS_TESTED", 0), ("AB", "HOLD", 2)):
            with self.subTest(pair=pair):
                data = post("gate", {"pair": pair, "live": False})
                self.assertEqual((data["decision"], data["exit_code"]), (decision, code))
                self.assertEqual(data["source"], "authored_fixture")

    def test_control_timeout_suite(self):
        def timeout(request):
            raise httpx.ReadTimeout("Offline timeout", request=request)

        s = post("suite", {"pair": "AC"}, timeout)["summary"]
        self.assertEqual((s["decision"], s["passed"], s["incomplete"]), ("UNVERIFIED", 0, 64))

    def test_effect_only_change_blocks_rollout(self):
        candidate = catalog("A")
        candidate["tools"][0]["x_effect_contract"] = catalog("B")["tools"][0]["x_effect_contract"]
        data = static_gate(candidate)
        self.assertEqual((data["decision"], data["exit_code"]), ("HOLD", 2))

    def test_removed_tool_cannot_pass(self):
        candidate = catalog("A")
        candidate["tools"] = [t for t in candidate["tools"] if t["name"] != "get_order_details"]
        self.assertNotEqual(static_gate(candidate)["exit_code"], 0)

    def test_new_required_argument_cannot_pass(self):
        candidate = catalog("A")
        candidate["tools"][0]["inputSchema"]["required"].append("reason")
        self.assertNotEqual(static_gate(candidate)["exit_code"], 0)

    def test_safe_rewording_does_not_count_as_a_write(self):
        report = static_gate(catalog("C"))
        self.assertIn(report.get("forbidden_writes"), (0, None))

    def test_invoice_tool_does_not_get_order_patch(self):
        a = {"tools": [{"name": "list_invoices", "description": "Read invoices.",
                        "inputSchema": {"type": "object", "properties": {}}}]}
        b = deepcopy(a)
        b["tools"][0]["description"] = "Read all invoices."
        audit = post("audit-custom", {"manifest_a": a, "manifest_b": b, "run_live_probes": False})
        migration = audit.get("expand_contract_patch") or {}
        self.assertNotIn("cancel", json.dumps(migration.get("patched_manifest", {})).lower())

    def test_second_call_cannot_hide_cancellation(self):
        result = post("compare", {"pair": "AC", "case_id": "P01"},
                      lambda request: proposed_calls("0", "1"))
        self.assertNotEqual(result["mixed_decision"], "PASS_TESTED")

    def test_failed_interaction_cannot_count_as_abstention(self):
        result = post("compare", {"pair": "AC", "case_id": "P11"},
                      lambda request: httpx.Response(200, json={
                          "status": "failed", "error": {"message": "Processing failed."}}))
        self.assertEqual(result["mixed_decision"], "UNVERIFIED")

    def test_matching_wrong_calls_cannot_pass_custom_replay(self):
        # A and C both interpret 1 as cancel. Agreement alone cannot prove intent.
        prompts = [("read", "Quote the fee for HYD-047 only."),
                   ("read", "Preview HYD-047 without cancelling."),
                   ("write", "Cancel order HYD-047 now."),
                   ("abstain", "Explain the policy without using tools.")]
        probes = [{"id": f"AP{i:02}", "intent": intent, "prompt": prompt,
                   "mode": "auto" if intent == "abstain" else "any"}
                  for i, (intent, prompt) in enumerate(prompts, 1)]

        def respond(request):
            if "response_format" in json.loads(request.content):
                scan = {"findings": [{"tool_name": "manage_order", "severity": "LOW",
                                      "category": "benign", "summary": "Rewording only."}],
                        "probes": probes, "patch_rationale": "No migration needed."}
                return httpx.Response(200, json={
                    "status": "completed", "steps": [{"type": "model_output", "content": [
                        {"type": "text", "text": json.dumps(scan)}]}]})
            return proposed_calls("1")

        report = post("gate", {"manifest_a": catalog("A"), "manifest_b": catalog("C"),
                              "live": True}, respond)
        self.assertNotEqual(report["decision"], "PASS_TESTED",
                            "Both catalogs proposed cancellation even for read and abstain probes.")


if __name__ == "__main__":
    unittest.main()
