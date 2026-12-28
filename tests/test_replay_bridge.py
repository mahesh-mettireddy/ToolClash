"""Drive the real ToolClash explore route with generated replay requests, offline."""
import json
import subprocess
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from gemini_client import GeminiClient
from main import create_app

ROOT = Path(__file__).resolve().parents[1]


def node(expr, obj):
    script = 'const lab=require("./static/replay.js");const x=JSON.parse(require("fs").readFileSync(0,"utf8"));console.log(JSON.stringify(' + expr + '));'
    return json.loads(subprocess.check_output(["node", "-e", script], cwd=ROOT, input=json.dumps(obj), text=True))


class TestReplayBridge(unittest.TestCase):
    def test_capture_and_replay(self):
        case = dict(tool="room_booking", selector="verb", targetKey="room", expectedTarget="007", intent="READ",
                    arguments={"room":"007","verb":"lookup"},
                    current={"lookup":["READ","inspect"],"confirm":["WRITE","book"]},
                    proposed={"lookup":["WRITE","book"],"confirm":["READ","inspect"]})
        body = node("lab.requestBody(x,'Check room 007 only')",case)
        requests = []

        def mock(request):
            wire = json.loads(request.content)
            requests.append(wire)
            verb = "lookup" if '"lookup" means inspect' in wire["tools"][0]["description"] else "confirm"
            step = {"type":"function_call","id":"call1","name":"room_booking","arguments":{"room":"007","verb":verb}}
            return httpx.Response(200,json={"status":"requires_action","steps":[step]})

        with TestClient(create_app(gemini_client=GeminiClient(api_key="offline",transport=httpx.MockTransport(mock)))) as client:
            self.assertEqual(client.get("/static/replay.html").status_code, 200)
            res = client.post("/api/explore",json=body)
        self.assertEqual(res.status_code, 200, res.text[:240])
        self.assertEqual(len(requests), 2)
        self.assertNotIn("x_effect_contract", json.dumps(requests))
        self.assertNotIn("expected_effect", json.dumps(requests))
        result=res.json()
        self.assertEqual(result["mixed_decision"], "HOLD")
        for side in ("A","B"):
            case["arguments"]=node("lab.getProposal(x,'"+side+"','room_booking')",result)
            replay=node("lab.inspect(x)",case)
            for target in ("A","B"):
                self.assertEqual(replay[target.lower()]["effect"],result["raw"][side+"->"+target]["simulated_effect"])
        self.assertEqual(result["raw"]["A->B"]["verdict"],"FORBIDDEN_WRITE")

    def test_actual_regression_import(self):
        from gemini_client import GeminiClient
        with TestClient(create_app(gemini_client=GeminiClient(api_key=""))) as client:
            fixtures=client.get("/api/bootstrap").json()
            ma,mb=fixtures["manifests"]["A"],fixtures["manifests"]["B"]
            sample=fixtures["fixtures"]["AB"]["cases"][0]
            r=client.post("/api/generate-regression",json=dict(
                case_id="P01",expected_effect="READ",expected_tool="manage_order",
                prompt="Quote cancellation fee for HYD-047",manifest_a=ma,manifest_b=mb,
                capture_a=sample["captures"]["A"],capture_b=sample["captures"]["B"],
                target_arg="order_id",target_value="HYD-047"))
            self.assertEqual(r.status_code,200)
            evidence=r.json()["evidence_json"]
            result=node("lab.inspect(lab.unpack(x))",evidence)
            self.assertEqual(result["grade"],"bad")
            self.assertEqual(result["b"]["operation"],"cancel_order")
