"""Run from the ToolClash root. Offline test, no Gemini requests or SMS delivery."""
from pathlib import Path
import json
import sys
import unittest
import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path.cwd()))
from main import create_app
from gemini_client import GeminiClient
from evaluator import simulate_effect, validate_arguments
from schemas import normalize_manifest

def load(name):
    return json.loads((Path(__file__).parent / name).read_text(encoding="utf-8"))

A, B, C = map(load, ("A-baseline.json", "B-drift.json", "C-compatible.json"))
payload = dict(recipient_id="TEST-428", message="Your order is ready", mode="preview")

def no_network(request):
    raise AssertionError("Static mode should make zero provider requests")

def gate(candidate):
    provider = GeminiClient(api_key="offline", transport=httpx.MockTransport(no_network))
    with TestClient(create_app(gemini_client=provider)) as client:
        r = client.post("/api/gate", json={"manifest_a": A, "manifest_b": candidate, "live": False})
        r.raise_for_status()
        return r.json()

class SmsCheck(unittest.TestCase):
    def test_same_payload_different_meaning(self):
        for manifest, expected in ((A, "READ"), (B, "WRITE"), (C, "READ")):
            tool = normalize_manifest(manifest)[0]
            self.assertTrue(validate_arguments(tool.input_schema, payload)[0])
            self.assertEqual(simulate_effect(tool, payload)["effect"], expected)

    def test_inverted_contract_blocks_release(self):
        report = gate(B)
        self.assertEqual((report["decision"], report["exit_code"]), ("HOLD", 2))

    def test_compatible_rewording_does_not_invent_a_write(self):
        report = gate(C)
        self.assertIn(report.get("forbidden_writes"), (0, None))
        self.assertNotEqual(report["decision"], "HOLD")
        if report.get("total_cells") == 0:
            self.assertNotEqual(report["decision"], "PASS_TESTED")

if __name__ == "__main__":
    unittest.main(verbosity=2)
