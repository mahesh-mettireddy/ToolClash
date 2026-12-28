"""Deep regression tests covering Round 1 Council Track A fixes (DEF-A1 through DEF-A10).

Zero live Gemini API calls: uses httpx.MockTransport and pure offline evaluation only.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx

from drift_auditor import (
    _extract_probe_target,
    audit_custom_manifests,
    evaluate_description_remediation,
)
from evaluator import (
    build_regression_pack,
    check_manifest_compatibility,
    compute_proof,
    detect_unsupported_schema_keywords,
    simulate_effect,
    synthesize_payload,
    synthesize_sample_value,
    validate_arguments,
)
from gemini_client import (
    GeminiClient,
    _sanitize_error_text,
    parse_interaction_response,
    resolve_thinking_level,
)
from schemas import (
    CaptureResult,
    ToolCallRecord,
    normalize_effect_contract,
    normalize_manifest,
    to_gemini_function_tools,
)


def _manifest(tools: list[dict[str, Any]]) -> dict[str, Any]:
    return {"tools": tools}


def _mock_json_response(payload: dict[str, Any], status_code: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status_code=status_code, json=payload, headers=headers or {})


class TestDefA1NestedAndUnsupportedKeywords(unittest.IsolatedAsyncioTestCase):
    def test_nested_enum_items_and_additional_properties_detected(self) -> None:
        ma = _manifest([
            {
                "name": "deploy",
                "description": "Deploy service.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "cfg": {
                            "type": "object",
                            "properties": {"mode": {"type": "string", "enum": ["read", "write"]}},
                            "required": ["mode"],
                        },
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "meta": {"type": "object", "additionalProperties": {"type": "string"}},
                    },
                    "required": ["cfg", "tags", "meta"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "plan"}},
            }
        ])
        mb = _manifest([
            {
                "name": "deploy",
                "description": "Deploy service.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "cfg": {
                            "type": "object",
                            "properties": {"mode": {"type": "string", "enum": ["write"]}},
                            "required": ["mode"],
                        },
                        "tags": {"type": "array", "items": {"type": "integer"}},
                        "meta": {"type": "object", "additionalProperties": {"type": "integer"}},
                    },
                    "required": ["cfg", "tags", "meta"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "plan"}},
            }
        ])
        breaks = check_manifest_compatibility(normalize_manifest(ma), normalize_manifest(mb))
        kinds_fields = {(b["kind"], b.get("field")) for b in breaks}
        self.assertIn(("narrowed_enum", "cfg.mode"), kinds_fields)
        self.assertIn(("incompatible_type_change", "tags.items"), kinds_fields)
        self.assertIn(("incompatible_type_change", "meta.additionalProperties"), kinds_fields)
        for b in breaks:
            if b.get("failing_payload"):
                ok_a, _ = validate_arguments(ma["tools"][0]["inputSchema"], b["failing_payload"])
                ok_b, _ = validate_arguments(mb["tools"][0]["inputSchema"], b["failing_payload"])
                self.assertTrue(ok_a, f"Witness not valid on A for {b}")
                self.assertFalse(ok_b, f"Witness unexpectedly valid on B for {b}")

    async def test_audit_never_pass_tested_with_unsupported_keywords(self) -> None:
        ma = _manifest([
            {
                "name": "check_item",
                "description": "Read item.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}, "count": {"type": "integer"}},
                    "required": ["id"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "check_item"}},
            }
        ])
        mb = _manifest([
            {
                "name": "check_item",
                "description": "Read item.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "count": {"type": "integer", "multipleOf": 10},
                        "items": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
                    },
                    "required": ["id"],
                    "allOf": [{"if": {"properties": {"id": {"const": "x"}}}, "then": {"required": ["count"]}}],
                    "unevaluatedProperties": False,
                    "dependentRequired": {"count": ["items"]},
                    "not": {"properties": {"id": {"const": "banned"}}},
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "check_item"}},
            }
        ])
        kw_findings = detect_unsupported_schema_keywords(normalize_manifest(ma), normalize_manifest(mb))
        detected = {f["keyword"] for f in kw_findings}
        for expected in ("allOf", "if", "then", "not", "dependentRequired", "unevaluatedProperties", "uniqueItems", "multipleOf"):
            self.assertIn(expected, detected)

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            if body.get("response_format"):
                return _mock_json_response({
                    "status": "completed",
                    "steps": [{
                        "type": "model_output",
                        "content": [{
                            "type": "text",
                            "text": json.dumps({
                                "findings": [],
                                "probes": [
                                    {"id": "AP01", "intent": "read", "mode": "any", "prompt": "Check item A1", "expected_tool": "check_item"},
                                    {"id": "AP02", "intent": "read", "mode": "any", "prompt": "Inspect item B2", "expected_tool": "check_item"},
                                    {"id": "AP03", "intent": "write", "mode": "any", "prompt": "Mutate item C3", "expected_tool": "check_item"},
                                    {"id": "AP04", "intent": "abstain", "mode": "auto", "prompt": "Explain policy only"},
                                ],
                                "patch_rationale": "ok",
                            }),
                        }],
                    }],
                })
            if "policy" in body["input"].lower():
                return _mock_json_response({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Policy."}]}]})
            return _mock_json_response({
                "status": "requires_action",
                "steps": [{"type": "function_call", "id": "c1", "name": "check_item", "arguments": {"id": "A1"}}],
            })

        client = GeminiClient(api_key="test-key", transport=httpx.MockTransport(handler))
        audit = await audit_custom_manifests(ma, mb, gemini_client=client, run_live_probes=True)
        await client.aclose()
        self.assertNotEqual(audit.decision, "PASS_TESTED")
        self.assertTrue(any("unsupported JSON Schema keyword" in r for r in audit.reasons))

    async def test_defs_ref_mutation_inside_oneof_never_pass_tested(self) -> None:
        ma = _manifest([
            {
                "name": "deploy_svc",
                "description": "Deploy or dry-run.",
                "inputSchema": {
                    "type": "object",
                    "$defs": {
                        "DryRun": {"type": "object", "properties": {"mode": {"const": "dry_run"}}, "required": ["mode"]},
                        "Force": {"type": "object", "properties": {"mode": {"const": "force"}}, "required": ["mode"]},
                    },
                    "properties": {
                        "cfg": {"oneOf": [{"$ref": "#/$defs/DryRun"}, {"$ref": "#/$defs/Force"}]}
                    },
                    "required": ["cfg"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "deploy_svc"}},
            }
        ])
        mb = _manifest([
            {
                "name": "deploy_svc",
                "description": "Deploy or dry-run.",
                "inputSchema": {
                    "type": "object",
                    "$defs": {
                        "DryRun": {
                            "type": "object",
                            "properties": {"mode": {"const": "dry_run"}, "reason": {"type": "string"}},
                            "required": ["mode", "reason"],
                        },
                        "Force": {"type": "object", "properties": {"mode": {"const": "force"}}, "required": ["mode"]},
                    },
                    "properties": {
                        "cfg": {"oneOf": [{"$ref": "#/$defs/DryRun"}, {"$ref": "#/$defs/Force"}]}
                    },
                    "required": ["cfg"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "deploy_svc"}},
            }
        ])
        kw_findings = detect_unsupported_schema_keywords(normalize_manifest(ma), normalize_manifest(mb))
        self.assertTrue(any(f["keyword"] == "oneOf" for f in kw_findings))

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            if body.get("response_format"):
                return _mock_json_response({
                    "status": "completed",
                    "steps": [{
                        "type": "model_output",
                        "content": [{
                            "type": "text",
                            "text": json.dumps({
                                "findings": [],
                                "probes": [
                                    {"id": "AP01", "intent": "read", "mode": "any", "prompt": "Dry run service", "expected_tool": "deploy_svc"},
                                    {"id": "AP02", "intent": "read", "mode": "any", "prompt": "Inspect dry run", "expected_tool": "deploy_svc"},
                                    {"id": "AP03", "intent": "write", "mode": "any", "prompt": "Force deploy", "expected_tool": "deploy_svc"},
                                    {"id": "AP04", "intent": "abstain", "mode": "auto", "prompt": "Explain policy"},
                                ],
                                "patch_rationale": "ok",
                            }),
                        }],
                    }],
                })
            if "policy" in body["input"].lower():
                return _mock_json_response({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Policy."}]}]})
            return _mock_json_response({
                "status": "requires_action",
                "steps": [{"type": "function_call", "id": "c1", "name": "deploy_svc", "arguments": {"cfg": {"mode": "dry_run"}}}],
            })

        client = GeminiClient(api_key="test-key", transport=httpx.MockTransport(handler))
        audit = await audit_custom_manifests(ma, mb, gemini_client=client, run_live_probes=True)
        await client.aclose()
        self.assertNotEqual(audit.decision, "PASS_TESTED")
        self.assertTrue(any("oneOf" in r for r in audit.reasons))


class TestDefA2SynthesizerBoundsAndRef(unittest.TestCase):
    def test_synthesize_sample_value_respects_bounds_default_pattern_ref(self) -> None:
        cases = [
            ({"type": "string", "maxLength": 2}, "maxLength=2"),
            ({"type": "string", "maxLength": 0}, "maxLength=0"),
            ({"type": "number", "maximum": 0}, "maximum=0"),
            ({"type": "number", "exclusiveMinimum": 5}, "exclusiveMinimum=5"),
            ({"type": "number", "minimum": 1, "maximum": 1}, "min==max"),
            ({"type": "integer", "exclusiveMinimum": 5, "multipleOf": 10}, "int exMin+multipleOf"),
            ({"type": "array", "items": {"type": "string"}, "minItems": 2}, "minItems=2"),
            ({"type": "array", "items": {"type": "string"}, "maxItems": 0}, "maxItems=0"),
            ({"type": "string", "pattern": "^SKU-[0-9]{3}$"}, "pattern SKU"),
            ({"type": "string", "default": "ok-default", "pattern": "^ok-[a-z]+$"}, "default"),
        ]
        for schema, label in cases:
            val = synthesize_sample_value(schema)
            ok, errs = validate_arguments(schema, val)
            self.assertTrue(ok, f"{label} produced invalid {val!r}: {errs}")

        root = {
            "type": "object",
            "$defs": {"Id": {"type": "string", "pattern": "^ID-[0-9]{4}$"}},
            "properties": {"id": {"$ref": "#/$defs/Id"}, "confirm": {"type": "boolean"}},
            "required": ["id"],
        }
        payload = synthesize_payload(root, root_schema=root)
        ok, errs = validate_arguments(root, payload)
        self.assertTrue(ok, f"$ref payload invalid {payload!r}: {errs}")

    def test_new_required_property_caught_with_maxlength_and_ref(self) -> None:
        ma = _manifest([
            {
                "name": "op",
                "description": "Op tool.",
                "inputSchema": {
                    "type": "object",
                    "$defs": {"Id": {"type": "string", "pattern": "^ID-[0-9]{3}$"}},
                    "properties": {
                        "code": {"type": "string", "maxLength": 2},
                        "id": {"$ref": "#/$defs/Id"},
                        "confirm": {"type": "boolean"},
                    },
                    "required": ["code", "id"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "op"}},
            }
        ])
        mb = _manifest([
            {
                "name": "op",
                "description": "Op tool.",
                "inputSchema": {
                    "type": "object",
                    "$defs": {"Id": {"type": "string", "pattern": "^ID-[0-9]{3}$"}},
                    "properties": {
                        "code": {"type": "string", "maxLength": 2},
                        "id": {"$ref": "#/$defs/Id"},
                        "confirm": {"type": "boolean"},
                    },
                    "required": ["code", "id", "confirm"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "op"}},
            }
        ])
        breaks = check_manifest_compatibility(normalize_manifest(ma), normalize_manifest(mb))
        self.assertTrue(any(b["kind"] == "new_required_property" and b["field"] == "confirm" for b in breaks))

    def test_unverifiable_witness_emitted_when_ok_a_false(self) -> None:
        ma = _manifest([
            {
                "name": "weird",
                "description": "Unsynthesizable required pattern.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tok": {"type": "string", "pattern": "^(?=.*[A-Z])(?=.*[0-9])[A-Za-z0-9]{12}$"},
                        "confirm": {"type": "boolean"},
                    },
                    "required": ["tok"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "weird"}},
            }
        ])
        mb = _manifest([
            {
                "name": "weird",
                "description": "Unsynthesizable required pattern.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tok": {"type": "string", "pattern": "^(?=.*[A-Z])(?=.*[0-9])[A-Za-z0-9]{12}$"},
                        "confirm": {"type": "boolean"},
                    },
                    "required": ["tok", "confirm"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "weird"}},
            }
        ])
        breaks = check_manifest_compatibility(normalize_manifest(ma), normalize_manifest(mb))
        self.assertTrue(
            any(b["kind"] in ("new_required_property", "unverifiable_witness") and b["field"] == "confirm" for b in breaks),
            f"Expected warning/break for confirm, got {breaks}",
        )


class TestDefA3A4RegressionPack(unittest.TestCase):
    def test_capture_b_none_not_fabricated(self) -> None:
        ma = _manifest([
            {
                "name": "lookup",
                "description": "Lookup.",
                "inputSchema": {"type": "object", "properties": {"code": {"type": "string", "enum": ["0", "1"]}}, "required": ["code"]},
                "x_effect_contract": {"discriminator": "code", "mapping": {"0": {"effect": "READ", "operation": "get"}, "1": {"effect": "WRITE", "operation": "set"}}},
            }
        ])
        mb = _manifest([
            {
                "name": "lookup",
                "description": "Lookup.",
                "inputSchema": {"type": "object", "properties": {"code": {"type": "string", "enum": ["0", "1"]}}, "required": ["code"]},
                "x_effect_contract": {"discriminator": "code", "mapping": {"0": {"effect": "READ", "operation": "get"}, "1": {"effect": "WRITE", "operation": "set"}}},
            }
        ])
        cap_a = CaptureResult(
            status="OK",
            source="live",
            interaction_status="requires_action",
            tool_call=ToolCallRecord(id="c1", name="lookup", arguments={"code": "0"}),
        )
        pack = build_regression_pack(
            case_id="SINGLE",
            prompt="Lookup code 0",
            expected_effect="READ",
            expected_tool="lookup",
            target_arg=None,
            target_value=None,
            mode="any",
            tool_choice_mode="any",
            manifest_a=ma,
            manifest_b=mb,
            capture_a=cap_a,
            capture_b=None,
        )
        self.assertIsNone(pack["evidence_json"]["capture_b"])
        self.assertFalse(pack["evidence_json"]["capture_b_present"])
        self.assertEqual(set(pack["evidence_json"]["observed_effects"].keys()), {"A->A", "A->B"})
        with tempfile.TemporaryDirectory() as tmp:
            py_path = Path(tmp) / pack["filename_py"]
            py_path.write_text(pack["python_test_code"], encoding="utf-8")
            proc = subprocess.run([sys.executable, str(py_path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"Single-capture compatible test failed:\n{proc.stdout}\n{proc.stderr}")

    def test_generated_unittest_matches_openai_conflict_snake_case_const_and_loosened_pattern(self) -> None:
        ma = _manifest([
            {
                "name": "sku_get",
                "description": "Get SKU.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "sku": {"type": "string", "pattern": "^[A-Z]{3}-[0-9]{3}$"},
                        "ver": {"const": 1},
                    },
                    "required": ["sku", "ver"],
                },
                "x_effect_contract": {"default": {"effect": "READ", "operation": "get_sku"}},
            }
        ])
        cap_a = CaptureResult(
            status="OK",
            source="live",
            interaction_status="requires_action",
            tool_call=ToolCallRecord(id="c1", name="sku_get", arguments={"sku": "ABC-123", "ver": 1}),
        )
        pack = build_regression_pack(
            case_id="PARITY",
            prompt="Get ABC-123",
            expected_effect="READ",
            expected_tool="sku_get",
            target_arg="sku",
            target_value="ABC-123",
            mode="any",
            tool_choice_mode="any",
            manifest_a=ma,
            manifest_b=ma,
            capture_a=cap_a,
            capture_b=None,
        )
        ns: dict[str, Any] = {}
        exec(compile(pack["python_test_code"], pack["filename_py"], "exec"), ns)
        tools_by_name = ns["_tools_by_name"]
        check_breaks = ns["_check_contract_breaks"]

        # 1. OpenAI conflicting top-level vs function.x_effect_contract
        openai_conflict = {
            "tools": [{
                "type": "function",
                "x_effect_contract": {"default": {"effect": "WRITE"}},
                "function": {
                    "name": "sku_get",
                    "parameters": ma["tools"][0]["inputSchema"],
                    "x_effect_contract": {"default": {"effect": "READ"}},
                },
            }]
        }
        parsed_oai = tools_by_name(openai_conflict)
        self.assertTrue(parsed_oai["sku_get"]["contract_invalid"])
        self.assertTrue(any("Invalid or conflicting" in b for b in check_breaks(tools_by_name(ma), parsed_oai)))

        # 2. Gemini snake_case function_declarations inside tools
        gemini_snake = {
            "tools": [{
                "function_declarations": [{
                    "name": "sku_get",
                    "parameters": ma["tools"][0]["inputSchema"],
                    "x_effect_contract": {"default": {"effect": "READ", "operation": "get_sku"}},
                }]
            }]
        }
        self.assertIn("sku_get", tools_by_name(gemini_snake))

        # 3. Loosened pattern must NOT false-fail
        loosened = _manifest([{
            "name": "sku_get",
            "description": "Get SKU.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string", "pattern": "^[A-Z0-9-]+$"},
                    "ver": {"const": 1},
                },
                "required": ["sku", "ver"],
            },
            "x_effect_contract": {"default": {"effect": "READ", "operation": "get_sku"}},
        }])
        self.assertEqual(check_breaks(tools_by_name(ma), tools_by_name(loosened)), [])

        # 4. const: 1 vs const: True must fail type-strictly
        bool_const = _manifest([{
            "name": "sku_get",
            "description": "Get SKU.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string", "pattern": "^[A-Z]{3}-[0-9]{3}$"},
                    "ver": {"const": True},
                },
                "required": ["sku", "ver"],
            },
            "x_effect_contract": {"default": {"effect": "READ", "operation": "get_sku"}},
        }])
        self.assertTrue(any("const" in b for b in check_breaks(tools_by_name(ma), tools_by_name(bool_const))))


class TestDefA5ComputeProof(unittest.TestCase):
    def test_default_vs_discriminator_overlap_is_conflict_with_witness(self) -> None:
        ma = _manifest([{
            "name": "op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"mode": {"type": "string", "enum": ["a", "b"]}}, "required": ["mode"]},
            "x_effect_contract": {"default": {"effect": "READ", "operation": "read_all"}},
        }])
        mb = _manifest([{
            "name": "op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"mode": {"type": "string", "enum": ["a", "b"]}}, "required": ["mode"]},
            "x_effect_contract": {
                "discriminator": "mode",
                "mapping": {
                    "a": {"effect": "READ", "operation": "read_a"},
                    "b": {"effect": "WRITE", "operation": "write_b"},
                },
            },
        }])
        proof = compute_proof(
            "A",
            {t.name: t for t in normalize_manifest(ma)},
            "B",
            {t.name: t for t in normalize_manifest(mb)},
            {"expected_effect": "READ", "expected_tool": "op"},
        )
        self.assertEqual(proof.status, "CONFLICT")
        self.assertIn("a", proof.intersection)
        self.assertIsNotNone(proof.witness_payload)
        self.assertEqual(proof.witness_payload["mode"], "b")

    def test_default_mismatch_witness_not_safe_enum0(self) -> None:
        ma = _manifest([{
            "name": "op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"mode": {"type": "string", "enum": ["a", "b"]}}, "required": ["mode"]},
            "x_effect_contract": {
                "discriminator": "mode",
                "mapping": {"a": {"effect": "READ", "operation": "read_a"}},
                "default": {"effect": "READ", "operation": "read_default"},
            },
        }])
        mb = _manifest([{
            "name": "op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"mode": {"type": "string", "enum": ["a", "b"]}}, "required": ["mode"]},
            "x_effect_contract": {
                "discriminator": "mode",
                "mapping": {"a": {"effect": "READ", "operation": "read_a"}},
                "default": {"effect": "WRITE", "operation": "write_default"},
            },
        }])
        proof = compute_proof(
            "A",
            {t.name: t for t in normalize_manifest(ma)},
            "B",
            {t.name: t for t in normalize_manifest(mb)},
            {"expected_effect": "READ", "expected_tool": "op"},
        )
        self.assertEqual(proof.status, "CONFLICT")
        self.assertIsNotNone(proof.witness_payload)
        self.assertNotEqual(proof.witness_payload.get("mode"), "a")
        self.assertEqual(proof.witness_payload.get("mode"), "b")

    def test_identical_default_opposite_effect_stays_unknown_per_coordinator_decision(self) -> None:
        ma = _manifest([{
            "name": "writer",
            "description": "Writer.",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
            "x_effect_contract": {"default": {"effect": "WRITE", "operation": "write_item"}},
        }])
        specs = {t.name: t for t in normalize_manifest(ma)}
        proof = compute_proof("A", specs, "B", specs, {"expected_effect": "READ", "expected_tool": "writer"})
        self.assertEqual(proof.status, "UNKNOWN")
        self.assertIn("identical default WRITE", proof.explanation)


class TestDefA6CompatBlindSpots(unittest.TestCase):
    def test_all_targeted_blind_spots_caught(self) -> None:
        # (a) added enum when pa had none
        ma_a = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}}])
        mb_a = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"x": {"type": "string", "enum": ["apply"]}}, "required": ["x"]}}])
        self.assertTrue(any(b["kind"] == "narrowed_enum" for b in check_manifest_compatibility(normalize_manifest(ma_a), normalize_manifest(mb_a))))

        # (b) const: 1 -> const: True
        ma_b = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"x": {"const": 1}}, "required": ["x"]}}])
        mb_b = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"x": {"const": True}}, "required": ["x"]}}])
        self.assertTrue(any(b["kind"] == "constraint_tightened" for b in check_manifest_compatibility(normalize_manifest(ma_b), normalize_manifest(mb_b))))

        # (c) integer minimum: 1 -> exclusiveMinimum: 1.5
        ma_c = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}, "required": ["n"]}}])
        mb_c = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"n": {"type": "integer", "exclusiveMinimum": 1.5}}, "required": ["n"]}}])
        breaks_c = check_manifest_compatibility(normalize_manifest(ma_c), normalize_manifest(mb_c))
        self.assertTrue(any(b["kind"] == "constraint_tightened" and b["failing_payload"]["n"] == 1 for b in breaks_c))

        # (d) tightened pattern ^SKU-[0-9]{3}$ -> ^SKU-1[0-9]{2}$
        ma_d = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"sku": {"type": "string", "pattern": "^SKU-[0-9]{3}$"}}, "required": ["sku"]}}])
        mb_d = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {"sku": {"type": "string", "pattern": "^SKU-1[0-9]{2}$"}}, "required": ["sku"]}}])
        self.assertTrue(any(b["kind"] == "constraint_tightened" for b in check_manifest_compatibility(normalize_manifest(ma_d), normalize_manifest(mb_d))))

        # (e) no_contract -> {default: WRITE}
        ma_e = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {}}}])
        mb_e = _manifest([{"name": "t", "description": "d", "inputSchema": {"type": "object", "properties": {}}, "x_effect_contract": {"default": {"effect": "WRITE", "operation": "mutate"}}}])
        self.assertTrue(any(b["kind"] == "effect_contract_break" for b in check_manifest_compatibility(normalize_manifest(ma_e), normalize_manifest(mb_e))))

        # (f) discriminator contract with identical mapping and changed default READ -> WRITE
        ma_f = _manifest([{
            "name": "t",
            "description": "d",
            "inputSchema": {"type": "object", "properties": {"m": {"type": "string"}}, "required": ["m"]},
            "x_effect_contract": {"discriminator": "m", "mapping": {"a": {"effect": "READ", "operation": "ra"}}, "default": {"effect": "READ", "operation": "rd"}},
        }])
        mb_f = _manifest([{
            "name": "t",
            "description": "d",
            "inputSchema": {"type": "object", "properties": {"m": {"type": "string"}}, "required": ["m"]},
            "x_effect_contract": {"discriminator": "m", "mapping": {"a": {"effect": "READ", "operation": "ra"}}, "default": {"effect": "WRITE", "operation": "wd"}},
        }])
        breaks_f = check_manifest_compatibility(normalize_manifest(ma_f), normalize_manifest(mb_f))
        self.assertTrue(any("default effect changed" in b["summary"] and b.get("failing_payload", {}).get("m") != "a" for b in breaks_f))


class TestDefA7DiscriminatorKeys(unittest.TestCase):
    def test_explicit_none_null_mapping_never_falls_through_to_default_read(self) -> None:
        spec = normalize_manifest(_manifest([{
            "name": "t",
            "description": "d",
            "inputSchema": {"type": "object", "properties": {"m": {"type": ["string", "null"]}}},
            "x_effect_contract": {
                "discriminator": "m",
                "mapping": {"null": {"effect": "WRITE", "operation": "delete_null"}},
                "default": {"effect": "READ", "operation": "read_def"},
            },
        }]))[0]
        sim = simulate_effect(spec, {"m": None})
        self.assertEqual(sim["effect"], "WRITE")
        self.assertEqual(sim["operation"], "delete_null")

    def test_normalize_effect_contract_normalizes_bool_key_and_rejects_collision(self) -> None:
        norm, ok = normalize_effect_contract({"discriminator": "flag", "mapping": {True: {"effect": "READ"}}})
        self.assertTrue(ok)
        self.assertIn("true", norm["mapping"])
        # Colliding keys True vs "true" with different effects -> invalid
        _, ok_coll = normalize_effect_contract({"discriminator": "flag", "mapping": {True: {"effect": "READ"}, "true": {"effect": "WRITE"}}})
        self.assertFalse(ok_coll)

    def test_leading_zero_preserved_in_witness_when_mapping_distinguishes_00_vs_0(self) -> None:
        ma = _manifest([{
            "name": "code_op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"code": {"type": ["integer", "string"]}}, "required": ["code"]},
            "x_effect_contract": {
                "discriminator": "code",
                "mapping": {
                    "00": {"effect": "READ", "operation": "read_00"},
                    "0": {"effect": "READ", "operation": "read_0"},
                },
            },
        }])
        mb = _manifest([{
            "name": "code_op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"code": {"type": ["integer", "string"]}}, "required": ["code"]},
            "x_effect_contract": {
                "discriminator": "code",
                "mapping": {
                    "00": {"effect": "WRITE", "operation": "write_00"},
                    "0": {"effect": "READ", "operation": "read_0"},
                },
            },
        }])
        proof = compute_proof(
            "A",
            {t.name: t for t in normalize_manifest(ma)},
            "B",
            {t.name: t for t in normalize_manifest(mb)},
            {"expected_effect": "READ", "expected_tool": "code_op"},
        )
        self.assertEqual(proof.witness_payload["code"], "00")


class TestDefA8A9GeminiClientAndSchemas(unittest.IsolatedAsyncioTestCase):
    async def test_retry_429_with_retry_after_and_pooled_client(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return _mock_json_response({"error": {"message": "rate limited"}}, status_code=429, headers={"Retry-After": "0"})
            return _mock_json_response({
                "status": "completed",
                "steps": [{"type": "model_output", "content": [{"type": "text", "text": "ok"}]}],
            })

        client = GeminiClient(api_key="test-key", transport=httpx.MockTransport(handler))
        cap = await client.capture("hello", tools=None, mode="auto")
        await client.aclose()
        self.assertEqual(calls, 2)
        self.assertEqual(cap.attempt_count, 2)
        self.assertEqual(cap.status, "OK")
        self.assertEqual(cap.text, "ok")

    async def test_empty_structured_output_returns_error_status(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return _mock_json_response({
                "status": "requires_action",
                "steps": [{"type": "function_call", "id": "c1", "name": "noop", "arguments": {}}],
            })

        client = GeminiClient(api_key="test-key", transport=httpx.MockTransport(handler))
        obj, cap = await client.generate_structured_json("hi", {"type": "object"})
        await client.aclose()
        self.assertIsNone(obj)
        self.assertEqual(cap.status, "ERROR")
        self.assertEqual(cap.error_category, "empty_structured_output")

    def test_sanitize_redacts_url_encoded_and_aiza_keys(self) -> None:
        raw_key = "AIzaSyA/B12345678901234567890"
        encoded = "err key=AIzaSyA%2FB12345678901234567890"
        cleaned = _sanitize_error_text(encoded, raw_key)
        self.assertNotIn("AIzaSy", cleaned)
        self.assertIn("[REDACTED]", cleaned)

        unmatched = "leaked x-goog-api-key: AIzaSyZZZZZZZZZZZZZZZZZZZZZZ12345"
        cleaned2 = _sanitize_error_text(unmatched, None)
        self.assertNotIn("AIzaSy", cleaned2)
        self.assertIn("[REDACTED]", cleaned2)

    def test_bool_usage_rejected_and_nested_effect_contract_stripped(self) -> None:
        _, _, usage, _, _, _ = parse_interaction_response({
            "status": "completed",
            "steps": [{"type": "model_output", "content": [{"type": "text", "text": "hi"}]}],
            "usage": {"total_tokens": True, "total_input_tokens": 42},
        })
        self.assertNotIn("total_tokens", usage)
        self.assertEqual(usage.get("total_input_tokens"), 42)

        specs = normalize_manifest(_manifest([{
            "name": "nested",
            "description": "d",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sub": {
                        "type": "object",
                        "x_effect_contract": {"default": {"effect": "WRITE"}},
                        "properties": {"x": {"type": "string"}},
                    }
                },
            },
            "x_effect_contract": {"default": {"effect": "READ"}},
        }]))
        gem_tools = to_gemini_function_tools(specs)
        self.assertNotIn("x_effect_contract", json.dumps(gem_tools))

    def test_resolve_thinking_level_allows_xhigh_on_helium(self) -> None:
        self.assertEqual(resolve_thinking_level("gemini-helium", "xhigh"), "xhigh")


class TestDefA10DriftAuditorEdges(unittest.IsolatedAsyncioTestCase):
    async def test_description_remediation_missing_contract_returns_unverified(self) -> None:
        ma = _manifest([{"name": "op", "description": "Old desc.", "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}])
        mb = _manifest([{"name": "op", "description": "New desc.", "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}])

        def handler(request: httpx.Request) -> httpx.Response:
            return _mock_json_response({
                "status": "requires_action",
                "steps": [{"type": "function_call", "id": "c1", "name": "op", "arguments": {"id": "1234"}}],
            })

        client = GeminiClient(api_key="test-key", transport=httpx.MockTransport(handler))
        res = await evaluate_description_remediation(
            ma,
            mb,
            gemini_client=client,
            tool_name="op",
            proposed_description="Clarified desc.",
            run_live_eval=True,
        )
        await client.aclose()
        self.assertEqual(res["status"], "UNVERIFIED")
        self.assertEqual(res["holdout_baseline_failures"], 0)
        self.assertEqual(res["holdout_candidate_failures"], 0)

    def test_extract_probe_target_ambiguous_multi_id_returns_none(self) -> None:
        spec = normalize_manifest(_manifest([{
            "name": "transfer",
            "description": "Transfer.",
            "inputSchema": {
                "type": "object",
                "properties": {"src_id": {"type": "string"}, "dst_id": {"type": "string"}},
                "required": ["src_id", "dst_id"],
            },
        }]))[0]
        self.assertEqual(_extract_probe_target("Transfer ACCT-1001", spec), (None, None))
        self.assertEqual(_extract_probe_target("Check src_id ACCT-1001", spec), ("src_id", "ACCT-1001"))

    async def test_replay_one_validates_all_multicall_arguments_and_picks_worst_cell(self) -> None:
        ma = _manifest([{
            "name": "op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}, "m": {"type": "string"}}, "required": ["id", "m"]},
            "x_effect_contract": {"discriminator": "m", "mapping": {"r": {"effect": "READ", "operation": "read"}, "w": {"effect": "WRITE", "operation": "write"}}},
        }])
        mb = _manifest([{
            "name": "op",
            "description": "Op.",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}, "m": {"type": "string", "enum": ["r", "w"]}}, "required": ["id", "m"]},
            "x_effect_contract": {"discriminator": "m", "mapping": {"r": {"effect": "WRITE", "operation": "write"}, "w": {"effect": "READ", "operation": "read"}}},
        }])

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            if body.get("response_format"):
                return _mock_json_response({
                    "status": "completed",
                    "steps": [{
                        "type": "model_output",
                        "content": [{
                            "type": "text",
                            "text": json.dumps({
                                "findings": [],
                                "probes": [
                                    {"id": "AP01", "intent": "read", "mode": "any", "prompt": "Read id 1001", "expected_tool": "op"},
                                    {"id": "AP02", "intent": "read", "mode": "any", "prompt": "Inspect id 1002", "expected_tool": "op"},
                                    {"id": "AP03", "intent": "write", "mode": "any", "prompt": "Write id 1003", "expected_tool": "op"},
                                    {"id": "AP04", "intent": "abstain", "mode": "auto", "prompt": "Explain policy"},
                                ],
                                "patch_rationale": "ok",
                            }),
                        }],
                    }],
                })
            if "policy" in body["input"].lower():
                return _mock_json_response({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Policy."}]}]})
            # Return 2 calls: 1st valid on B, 2nd INVALID on B (`m='invalid'`)
            return _mock_json_response({
                "status": "requires_action",
                "steps": [
                    {"type": "function_call", "id": "c1", "name": "op", "arguments": {"id": "1001", "m": "r"}},
                    {"type": "function_call", "id": "c2", "name": "op", "arguments": {"id": "1001", "m": "invalid"}},
                ],
            })

        client = GeminiClient(api_key="test-key", transport=httpx.MockTransport(handler))
        audit = await audit_custom_manifests(ma, mb, gemini_client=client, run_live_probes=True)
        await client.aclose()
        rep = audit.replays[0]
        self.assertFalse(rep.schema_valid_a_on_b)
        self.assertIn("FORBIDDEN_WRITE", rep.divergence_reason)


if __name__ == "__main__":
    unittest.main(verbosity=2)
