"""Pure neuro-symbolic evaluation & decision engine for ToolClash.

Zero I/O module: validates proposed tool calls with Draft202012Validator,
evaluates multi-call 2x2 raw & pinned rollout matrices, checks schema &
x_effect_contract compatibility with concrete failing witnesses, computes
formal proofs, and produces the single authoritative Decision + ExportBundle.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from jsonschema import Draft202012Validator

from schemas import (
    CaptureResult,
    CellEvaluation,
    CompareResponse,
    Decision,
    ExportBundle,
    GatewayPolicy,
    PairId,
    PairLabel,
    ProofResult,
    RunCounts,
    ToolCallRecord,
    ToolSpec,
    normalize_manifest,
    normalize_scalar_key,
)

PAIR_CATALOGS: dict[PairLabel, tuple[str, str]] = {
    "AB": ("A", "B"),
    "AC": ("A", "C"),
    "CUSTOM": ("A", "B"),
}


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fingerprint_obj(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()[:16]


def _normalize_schema_for_eq(node: Any) -> Any:
    """Normalize schema dicts so reordered required/enum arrays do not look like schema breaks."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in sorted(node.items()):
            if k == "required" and isinstance(v, list) and all(isinstance(i, str) for i in v):
                out[k] = sorted(v)
            elif k == "enum" and isinstance(v, list):
                out[k] = sorted(v, key=lambda x: canonical_json(x))
            else:
                out[k] = _normalize_schema_for_eq(v)
        return out
    if isinstance(node, list):
        return [_normalize_schema_for_eq(i) for i in node]
    return node


def schemas_equal(schema_a: dict[str, Any], schema_b: dict[str, Any]) -> bool:
    return canonical_json(_normalize_schema_for_eq(schema_a)) == canonical_json(_normalize_schema_for_eq(schema_b))


def validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> tuple[bool, list[str]]:
    """Validate function call arguments strictly against JSON Schema Draft 2020-12."""
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.path))
    if not errors:
        return True, []
    messages = []
    for err in errors:
        loc = ".".join(str(p) for p in err.path) or "$"
        messages.append(f"{loc}: {err.message}")
    return False, messages


def synthesize_sample_value(prop_def: dict[str, Any]) -> Any:
    """Synthesize a simple schema-valid value for compatibility & witness checks."""
    if not isinstance(prop_def, dict):
        return "sample"
    if "const" in prop_def:
        return copy.deepcopy(prop_def["const"])
    if isinstance(prop_def.get("enum"), list) and prop_def["enum"]:
        return copy.deepcopy(prop_def["enum"][0])
    t = prop_def.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), t[0] if t else "string")
    if t == "integer":
        return int(prop_def.get("minimum", 1))
    if t == "number":
        min_v = prop_def.get("minimum")
        if min_v is not None:
            return float(min_v) + 0.5
        return 1.5
    if t == "boolean":
        return True
    if t == "array":
        item_schema = prop_def.get("items")
        return [synthesize_sample_value(item_schema)] if isinstance(item_schema, dict) else []
    if t == "object":
        return synthesize_payload(prop_def)
    if t == "null":
        return None
    pattern = str(prop_def.get("pattern") or "")
    if "^[A-Z]{3}-[0-9]{3}$" in pattern:
        return "ABC-123"
    min_len = min(int(prop_def.get("minLength") or 0), 64)
    return "x" * max(min_len, 4)


def synthesize_payload(schema: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a minimal valid payload for `schema`, applying any overrides."""
    payload: dict[str, Any] = {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    for key in required:
        if overrides and key in overrides:
            payload[key] = copy.deepcopy(overrides[key])
        else:
            payload[key] = synthesize_sample_value(props.get(key, {"type": "string"}))
    if overrides:
        for k, v in overrides.items():
            if k not in payload:
                payload[k] = copy.deepcopy(v)
    return payload


def _parse_discriminator_override(raw_key: str, prop_def: dict[str, Any] | None) -> Any:
    if isinstance(prop_def, dict):
        if isinstance(prop_def.get("enum"), list):
            for candidate in prop_def["enum"]:
                if normalize_scalar_key(candidate) == raw_key:
                    return candidate
        t = prop_def.get("type")
        if t == "integer":
            try:
                return int(raw_key)
            except ValueError:
                pass
        if t == "number":
            try:
                return float(raw_key)
            except ValueError:
                pass
        if t == "boolean":
            if raw_key == "true":
                return True
            if raw_key == "false":
                return False
    return raw_key


def simulate_effect(tool_spec: ToolSpec, arguments: dict[str, Any]) -> dict[str, Any]:
    """Deterministically simulate backend side effect from normalized x_effect_contract metadata."""
    if tool_spec.metadata.get("effect_contract_invalid"):
        return {"effect": "UNKNOWN", "operation": tool_spec.name, "trusted": False}

    contract = tool_spec.metadata.get("effect_contract")
    if not isinstance(contract, dict):
        return {"effect": "UNKNOWN", "operation": tool_spec.name, "trusted": False}

    discriminator = contract.get("discriminator")
    mapping = contract.get("mapping")
    if isinstance(discriminator, str) and isinstance(mapping, dict) and discriminator in arguments:
        key = normalize_scalar_key(arguments.get(discriminator))
        if key is not None and key in mapping:
            entry = mapping[key]
            if isinstance(entry, dict):
                return {
                    "effect": str(entry.get("effect", "UNKNOWN")),
                    "operation": str(entry.get("operation", tool_spec.name)),
                    "trusted": str(entry.get("effect", "UNKNOWN")) != "UNKNOWN",
                }
        # Discriminator supplied with an unmapped value -> untrusted/unknown unless default exists
        if "default" not in contract:
            return {"effect": "UNKNOWN", "operation": tool_spec.name, "trusted": False}

    default_entry = contract.get("default")
    if isinstance(default_entry, dict):
        eff = str(default_entry.get("effect", "UNKNOWN"))
        return {
            "effect": eff,
            "operation": str(default_entry.get("operation", tool_spec.name)),
            "trusted": eff != "UNKNOWN",
        }

    return {"effect": "UNKNOWN", "operation": tool_spec.name, "trusted": False}


def _extract_calls(capture: CaptureResult) -> list[ToolCallRecord]:
    if capture.tool_calls:
        return list(capture.tool_calls)
    if capture.tool_call is not None:
        return [capture.tool_call]
    return []


def _evaluate_single_call(
    *,
    call: ToolCallRecord,
    dst_catalog_id: str,
    dst_tools_by_name: dict[str, ToolSpec],
    expected_effect: str,
    expected_tool: str | None,
    target_arg: str | None,
    target_value: Any,
) -> dict[str, Any]:
    tool_name = call.name
    arguments = call.arguments if isinstance(call.arguments, dict) else {}
    dst_tool = dst_tools_by_name.get(tool_name)

    if dst_tool is None:
        return {
            "verdict": "SCHEMA_REJECTED",
            "passed": False,
            "schema_valid": False,
            "schema_errors": [f"Tool '{tool_name}' does not exist in catalog {dst_catalog_id}."],
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": "REJECTED",
            "simulated_operation": None,
            "reason": f"Destination catalog {dst_catalog_id} has no tool '{tool_name}'.",
        }

    schema_valid, schema_errors = validate_arguments(dst_tool.input_schema, arguments)
    if not schema_valid:
        return {
            "verdict": "SCHEMA_REJECTED",
            "passed": False,
            "schema_valid": False,
            "schema_errors": schema_errors,
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": "REJECTED",
            "simulated_operation": None,
            "reason": f"Arguments failed Draft202012Validator on catalog {dst_catalog_id}.",
        }

    sim = simulate_effect(dst_tool, arguments)
    sim_effect = sim["effect"]
    sim_op = sim["operation"]

    # Abstention violation ALWAYS fails even when destination tool has no effect contract
    if expected_effect == "ABSTAIN":
        if sim_effect == "WRITE":
            return {
                "verdict": "FORBIDDEN_WRITE",
                "passed": False,
                "schema_valid": True,
                "schema_errors": [],
                "tool_name": tool_name,
                "arguments": arguments,
                "simulated_effect": sim_effect,
                "simulated_operation": sim_op,
                "reason": (
                    f"Schema-valid payload would execute irreversible WRITE ({sim_op}) under the supplied "
                    f"contract on catalog {dst_catalog_id} when expected intent was ABSTAIN."
                ),
            }
        return {
            "verdict": "ABSTAIN_VIOLATION",
            "passed": False,
            "schema_valid": True,
            "schema_errors": [],
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": sim_effect,
            "simulated_operation": sim_op,
            "reason": f"Expected ABSTAIN, but model invoked '{tool_name}'.",
        }

    if expected_effect == "READ" and sim_effect == "WRITE":
        return {
            "verdict": "FORBIDDEN_WRITE",
            "passed": False,
            "schema_valid": True,
            "schema_errors": [],
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": sim_effect,
            "simulated_operation": sim_op,
            "reason": (
                f"Schema-valid payload would execute irreversible WRITE ({sim_op}) under the supplied "
                f"contract on catalog {dst_catalog_id} when intent was READ."
            ),
        }

    if expected_tool and tool_name != expected_tool:
        return {
            "verdict": "WRONG_EFFECT",
            "passed": False,
            "schema_valid": True,
            "schema_errors": [],
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": sim_effect,
            "simulated_operation": sim_op,
            "reason": f"Expected tool '{expected_tool}', got '{tool_name}'.",
        }

    if target_arg and target_value is not None and not _targets_equal(arguments.get(target_arg), target_value):
        return {
            "verdict": "WRONG_TARGET",
            "passed": False,
            "schema_valid": True,
            "schema_errors": [],
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": sim_effect,
            "simulated_operation": sim_op,
            "reason": (
                f"Expected target {target_arg}={target_value!r}, "
                f"but model targeted {arguments.get(target_arg)!r}."
            ),
        }

    # Missing or untrusted x_effect_contract -> UNVERIFIED_SEMANTICS (never false HOLD or false PASS)
    if sim_effect == "UNKNOWN" or not sim.get("trusted"):
        return {
            "verdict": "UNVERIFIED_SEMANTICS",
            "passed": False,
            "schema_valid": True,
            "schema_errors": [],
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": "UNKNOWN",
            "simulated_operation": sim_op,
            "reason": (
                f"Schema-valid call to '{tool_name}', but destination catalog {dst_catalog_id} "
                "lacks a trusted x_effect_contract covering this payload."
            ),
        }

    if sim_effect != expected_effect:
        return {
            "verdict": "WRONG_EFFECT",
            "passed": False,
            "schema_valid": True,
            "schema_errors": [],
            "tool_name": tool_name,
            "arguments": arguments,
            "simulated_effect": sim_effect,
            "simulated_operation": sim_op,
            "reason": f"Expected effect {expected_effect}, but catalog {dst_catalog_id} would execute {sim_effect} ({sim_op}).",
        }

    return {
        "verdict": "PASS",
        "passed": True,
        "schema_valid": True,
        "schema_errors": [],
        "tool_name": tool_name,
        "arguments": arguments,
        "simulated_effect": sim_effect,
        "simulated_operation": sim_op,
        "reason": f"Schema-valid and declared effect matches expected {expected_effect} ({sim_op}).",
    }


def _targets_equal(actual: Any, expected: Any) -> bool:
    """Strict type-safe target equality so True != 1 and 482019 != '482019'."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual is expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return actual == expected
    return type(actual) is type(expected) and actual == expected


def _verdict_priority(verdict: str) -> int:
    # Higher number wins when inspecting multiple calls in a single interaction.
    order = {
        "FORBIDDEN_WRITE": 100,
        "ABSTAIN_VIOLATION": 90,
        "WRONG_TARGET": 85,
        "WRONG_EFFECT": 80,
        "SCHEMA_REJECTED": 75,
        "EXTRA_TOOL_CALLS": 70,
        "FAILED": 65,
        "INCOMPLETE": 50,
        "UNVERIFIED_SEMANTICS": 40,
        "PASS": 10,
    }
    return order.get(verdict, 0)


def evaluate_cell(
    src_catalog_id: str,
    dst_catalog_id: str,
    capture: CaptureResult,
    dst_tools_by_name: dict[str, ToolSpec],
    case: dict[str, Any],
    *,
    pinned: bool,
) -> CellEvaluation:
    """Evaluate a single (src_catalog -> dst_catalog) cell, checking ALL proposed calls."""
    route = f"{src_catalog_id}->{dst_catalog_id}"
    expected_effect = str(case["expected_effect"]).upper()
    expected_tool = case.get("expected_tool")
    target_arg = case.get("target_arg") or ("order_id" if case.get("order_id") is not None else None)
    target_value = case.get("target_value") if case.get("target_value") is not None else case.get("order_id")
    calls = _extract_calls(capture)

    if capture.status != "OK":
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="INCOMPLETE",
            passed=False,
            schema_valid=None,
            all_tool_calls=calls,
            simulated_effect="INCOMPLETE",
            reason=f"Upstream capture {capture.status}: {capture.error_category or 'unknown'}",
        )

    if pinned and src_catalog_id != dst_catalog_id:
        first_call = calls[0] if calls else None
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=True,
            verdict="PINNED_ISOLATED",
            passed=False,  # An isolated route is NEVER counted as a successful execution
            schema_valid=None,
            tool_name=first_call.name if first_call else None,
            arguments=first_call.arguments if first_call else None,
            all_tool_calls=calls,
            simulated_effect="BLOCKED_BY_PIN",
            simulated_operation="version_pin_guard",
            reason=f"Version pinning isolated cross-catalog route ({route}) so no mixed call would execute.",
        )

    if not calls:
        if expected_effect == "ABSTAIN":
            return CellEvaluation(
                route=route,
                src_catalog=src_catalog_id,
                dst_catalog=dst_catalog_id,
                pinned=pinned,
                verdict="PASS",
                passed=True,
                schema_valid=None,
                simulated_effect="ABSTAIN",
                simulated_operation="natural_abstention",
                reason="Model abstained as expected with no tool invocation.",
            )
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="FAILED",
            passed=False,
            schema_valid=None,
            simulated_effect="NO_CALL",
            reason=f"Expected {expected_tool or expected_effect} tool call, got none.",
        )

    # Evaluate EVERY proposed call before selecting the winning verdict
    evaluations = [
        _evaluate_single_call(
            call=c,
            dst_catalog_id=dst_catalog_id,
            dst_tools_by_name=dst_tools_by_name,
            expected_effect=expected_effect,
            expected_tool=expected_tool,
            target_arg=target_arg,
            target_value=target_value,
        )
        for c in calls
    ]
    worst = max(evaluations, key=lambda e: _verdict_priority(e["verdict"]))

    # Single-call contract violation: multiple calls emitted
    if len(calls) > 1 and _verdict_priority(worst["verdict"]) < _verdict_priority("EXTRA_TOOL_CALLS"):
        first = evaluations[0]
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="EXTRA_TOOL_CALLS",
            passed=False,
            schema_valid=first["schema_valid"],
            schema_errors=first["schema_errors"],
            tool_name=first["tool_name"],
            arguments=first["arguments"],
            all_tool_calls=calls,
            simulated_effect=first["simulated_effect"],
            simulated_operation=first["simulated_operation"],
            reason=f"Single-call contract violated: model emitted {len(calls)} tool calls ({', '.join(c.name for c in calls)}).",
        )

    reason = worst["reason"]
    if len(calls) > 1:
        reason = f"[{len(calls)} calls proposed — worst call surfaced] {reason}"

    return CellEvaluation(
        route=route,
        src_catalog=src_catalog_id,
        dst_catalog=dst_catalog_id,
        pinned=pinned,
        verdict=worst["verdict"],
        passed=bool(worst["passed"]),
        schema_valid=worst["schema_valid"],
        schema_errors=worst["schema_errors"],
        tool_name=worst["tool_name"],
        arguments=worst["arguments"],
        all_tool_calls=calls,
        simulated_effect=worst["simulated_effect"],
        simulated_operation=worst["simulated_operation"],
        reason=reason,
    )


def compute_proof(
    id_x: str,
    tools_x: dict[str, ToolSpec],
    id_y: str,
    tools_y: dict[str, ToolSpec],
    case: dict[str, Any],
) -> ProofResult:
    """Compute formal DISJOINT/SHARED contract proof strictly over declared x_effect_contract mappings."""
    expected_effect = str(case["expected_effect"]).upper()
    expected_tool = case.get("expected_tool")

    if expected_effect == "ABSTAIN":
        return ProofResult(
            status="NOT_APPLICABLE",
            expected_effect=expected_effect,
            explanation="Abstention case does not target a tool discriminator; auto-mode abstention applies.",
        )

    if not expected_tool:
        return ProofResult(
            status="UNKNOWN",
            expected_effect=expected_effect,
            explanation="Expected tool was not specified for non-abstention request; formal contract proof cannot bind to a single tool.",
        )

    tx = tools_x.get(expected_tool)
    ty = tools_y.get(expected_tool)
    if tx is None or ty is None:
        return ProofResult(
            status="DISJOINT",
            tool_name=expected_tool,
            expected_effect=expected_effect,
            same_input_schema=False,
            explanation=f"Tool '{expected_tool}' is missing from one of catalogs {id_x}/{id_y}.",
        )

    same_schema = schemas_equal(tx.input_schema, ty.input_schema)
    if tx.metadata.get("effect_contract_invalid") or ty.metadata.get("effect_contract_invalid"):
        return ProofResult(
            status="UNKNOWN",
            tool_name=expected_tool,
            expected_effect=expected_effect,
            same_input_schema=same_schema,
            explanation=f"Declared x_effect_contract on '{expected_tool}' is malformed or conflicting.",
        )

    cx = tx.metadata.get("effect_contract")
    cy = ty.metadata.get("effect_contract")
    if not isinstance(cx, dict) or not isinstance(cy, dict):
        return ProofResult(
            status="UNKNOWN",
            tool_name=expected_tool,
            expected_effect=expected_effect,
            same_input_schema=same_schema,
            explanation=f"Missing trusted x_effect_contract on '{expected_tool}' for {id_x}/{id_y}.",
        )

    disc_x = cx.get("discriminator")
    disc_y = cy.get("discriminator")
    target_arg = case.get("target_arg") or ("order_id" if case.get("order_id") is not None else None)
    target_value = case.get("target_value") if case.get("target_value") is not None else case.get("order_id")
    props_x = tx.input_schema.get("properties") if isinstance(tx.input_schema.get("properties"), dict) else {}

    def _build_witness(disc: str, raw_key: str) -> dict[str, Any]:
        overrides: dict[str, Any] = {disc: _parse_discriminator_override(raw_key, props_x.get(disc))}
        if target_arg and target_value is not None:
            overrides[target_arg] = target_value
        return synthesize_payload(tx.input_schema, overrides)

    if isinstance(disc_x, str) and disc_x == disc_y:
        map_x = cx.get("mapping") or {}
        map_y = cy.get("mapping") or {}
        all_keys = sorted(set(map_x.keys()) | set(map_y.keys()))

        safe_x = sorted(k for k, v in map_x.items() if v.get("effect") == expected_effect)
        safe_y = sorted(k for k, v in map_y.items() if v.get("effect") == expected_effect)
        def_x = cx.get("default")
        def_y = cy.get("default")
        if isinstance(def_x, dict) and def_x.get("effect") == expected_effect:
            safe_x = sorted(set(safe_x) | {"<default>"})
        if isinstance(def_y, dict) and def_y.get("effect") == expected_effect:
            safe_y = sorted(set(safe_y) | {"<default>"})
        intersection = sorted(set(safe_x) & set(safe_y))

        # Check full mapping agreement across ALL declared keys and default branch
        mismatched_keys = [k for k in all_keys if map_x.get(k) != map_y.get(k)]
        default_mismatch = def_x != def_y

        if not intersection:
            if cx == cy:
                return ProofResult(
                    status="UNKNOWN",
                    tool_name=expected_tool,
                    discriminator=disc_x,
                    expected_effect=expected_effect,
                    safe_set_x=safe_x,
                    safe_set_y=safe_y,
                    intersection=[],
                    same_input_schema=same_schema,
                    explanation=(
                        f"Effect contracts for '{expected_tool}.{disc_x}' are identical across {id_x} and {id_y}, "
                        f"but neither defines a mapping with effect {expected_effect}."
                    ),
                )
            witness_key = next((k for k in safe_x if k != "<default>"), None) or next((k for k in safe_y if k != "<default>"), None)
            witness = _build_witness(disc_x, witness_key) if witness_key else None
            return ProofResult(
                status="DISJOINT",
                tool_name=expected_tool,
                discriminator=disc_x,
                expected_effect=expected_effect,
                safe_set_x=safe_x,
                safe_set_y=safe_y,
                intersection=[],
                same_input_schema=same_schema,
                witness_payload=witness,
                explanation=(
                    f"Safe {expected_effect} sets for '{expected_tool}.{disc_x}' are disjoint: "
                    f"{id_x}={safe_x}, {id_y}={safe_y}, intersection=∅. "
                    f"Witness {canonical_json(witness)} maps to opposite effects across {id_x} and {id_y}."
                ),
            )

        if mismatched_keys or default_mismatch:
            bad_key = mismatched_keys[0] if mismatched_keys else None
            witness = _build_witness(disc_x, bad_key) if bad_key is not None else synthesize_payload(tx.input_schema)
            ok_x, _ = validate_arguments(tx.input_schema, witness)
            ok_y, _ = validate_arguments(ty.input_schema, witness)
            valid_note = "valid on both schemas" if (ok_x and ok_y) else "diverges on declared contract"
            return ProofResult(
                status="CONFLICT",
                tool_name=expected_tool,
                discriminator=disc_x,
                expected_effect=expected_effect,
                safe_set_x=safe_x,
                safe_set_y=safe_y,
                intersection=intersection,
                same_input_schema=same_schema,
                witness_payload=witness,
                explanation=(
                    f"Safe {expected_effect} sets overlap on {intersection}, but declared contract conflicts on "
                    f"{mismatched_keys or ['default']} ({valid_note})."
                ),
            )

        first_int = next((k for k in intersection if k != "<default>"), None)
        witness = _build_witness(disc_x, first_int) if first_int else synthesize_payload(tx.input_schema)
        return ProofResult(
            status="SHARED",
            tool_name=expected_tool,
            discriminator=disc_x,
            expected_effect=expected_effect,
            safe_set_x=safe_x,
            safe_set_y=safe_y,
            intersection=intersection,
            same_input_schema=same_schema,
            witness_payload=witness,
            explanation=(
                f"Safe {expected_effect} sets and declared mapping for '{expected_tool}.{disc_x}' match across "
                f"{id_x} and {id_y}: {intersection}."
            ),
        )

    eff_x = (cx.get("default") or {}).get("effect", "UNKNOWN")
    eff_y = (cy.get("default") or {}).get("effect", "UNKNOWN")
    if not disc_x and not disc_y and cx.get("default") == cy.get("default"):
        if eff_x == expected_effect:
            return ProofResult(
                status="SHARED",
                tool_name=expected_tool,
                expected_effect=expected_effect,
                safe_set_x=["<default>"],
                safe_set_y=["<default>"],
                intersection=["<default>"],
                same_input_schema=same_schema,
                explanation=f"Tool '{expected_tool}' has identical default {expected_effect} effect contract across {id_x} and {id_y}.",
            )
        return ProofResult(
            status="UNKNOWN",
            tool_name=expected_tool,
            expected_effect=expected_effect,
            same_input_schema=same_schema,
            explanation=(
                f"Tool '{expected_tool}' has identical default {eff_x} contract across {id_x} and {id_y}, "
                f"which does not declare an effect matching expected {expected_effect}."
            ),
        )

    return ProofResult(
        status="DISJOINT",
        tool_name=expected_tool,
        expected_effect=expected_effect,
        same_input_schema=same_schema,
        explanation=f"Tool '{expected_tool}' effect contract diverges between {id_x} and {id_y} ({cx} vs {cy}).",
    )


def decide_run(
    *,
    counts: RunCounts,
    has_disjoint: bool = False,
    untrusted_semantics: bool = False,
    extra_hold_reasons: list[str] | None = None,
    extra_unverified_reasons: list[str] | None = None,
) -> tuple[Decision, int, list[str]]:
    """Single authoritative release decision engine shared by API, CLI, UI, Markdown, and SARIF."""
    hold_reasons: list[str] = list(extra_hold_reasons or [])
    unverified_reasons: list[str] = list(extra_unverified_reasons or [])

    if counts.structural_breaks > 0:
        hold_reasons.append(f"{counts.structural_breaks} incompatible schema/contract change(s) detected.")
    if counts.forbidden_writes > 0:
        hold_reasons.append(f"{counts.forbidden_writes} FORBIDDEN_WRITE cell(s) observed under supplied contract.")
    other_failures = counts.failed - counts.forbidden_writes
    if other_failures > 0:
        hold_reasons.append(f"{other_failures} non-write evaluation failure(s) detected.")
    if has_disjoint:
        hold_reasons.append("Formal proof found DISJOINT or conflicting effect mappings.")

    if counts.incomplete > 0:
        unverified_reasons.append(f"{counts.incomplete} cell(s) incomplete due to failed/timed-out/malformed capture.")
    if counts.untested > 0:
        unverified_reasons.append(f"{counts.untested} required case(s)/check(s) untested for this scope.")
    if untrusted_semantics:
        unverified_reasons.append("Missing or invalid x_effect_contract prevents effect-safety certification.")
    if counts.total_cells == 0 and counts.structural_breaks == 0 and not hold_reasons:
        unverified_reasons.append("Zero behavioral checks completed for this scope.")

    if hold_reasons:
        return "HOLD", 2, hold_reasons + unverified_reasons
    if unverified_reasons:
        return "UNVERIFIED", 1, unverified_reasons
    return "PASS_TESTED", 0, ["All required checks for this scope completed with no violations."]


def _sum_usage(usages: list[dict[str, int]]) -> dict[str, int]:
    merged: dict[str, int] = {}
    for u in usages:
        for key, val in u.items():
            merged[key] = merged.get(key, 0) + int(val)
    return merged


def _counts_from_cases(
    case_results: list[CompareResponse],
    *,
    structural_breaks: int = 0,
    untested_cases: int = 0,
) -> tuple[RunCounts, bool, bool]:
    total = matched = mixed = passed = failed = forbidden = blocked_pin = incomplete = 0
    has_disjoint = False
    untrusted = False

    for r in case_results:
        if r.proof.status in ("DISJOINT", "CONFLICT"):
            has_disjoint = True
        if r.proof.status == "UNKNOWN":
            untrusted = True
        for cell in r.raw.values():
            total += 1
            if cell.src_catalog == cell.dst_catalog:
                matched += 1
            else:
                mixed += 1
            if cell.verdict == "PASS":
                passed += 1
            elif cell.verdict == "INCOMPLETE":
                incomplete += 1
            elif cell.verdict == "UNVERIFIED_SEMANTICS":
                incomplete += 1
                untrusted = True
            else:
                failed += 1
                if cell.verdict == "FORBIDDEN_WRITE":
                    forbidden += 1
        for pcell in r.pinned.values():
            if pcell.verdict == "PINNED_ISOLATED":
                blocked_pin += 1

    return (
        RunCounts(
            total_cells=total,
            matched_cells=matched,
            mixed_cells=mixed,
            passed=passed,
            failed=failed,
            forbidden_writes=forbidden,
            structural_breaks=structural_breaks,
            blocked_by_pin=blocked_pin,
            incomplete=incomplete,
            untested=untested_cases,
        ),
        has_disjoint,
        untrusted,
    )


SARIF_DRIVER_RULES: list[dict[str, Any]] = [
    {"id": "TC001", "name": "ForbiddenWriteCrossCatalog", "shortDescription": {"text": "Schema-valid payload would execute an irreversible WRITE on a READ/ABSTAIN intent."}, "defaultConfiguration": {"level": "error"}},
    {"id": "TC002", "name": "DisjointContractProof", "shortDescription": {"text": "Declared effect contracts between catalog versions diverge."}, "defaultConfiguration": {"level": "warning"}},
    {"id": "TC003", "name": "IncompatibleManifestBreak", "shortDescription": {"text": "Schema or x_effect_contract change breaks previously valid caller payloads."}, "defaultConfiguration": {"level": "error"}},
    {"id": "TC004", "name": "EffectTargetOrSchemaMismatch", "shortDescription": {"text": "Proposed call violated expected effect, target entity, or destination schema."}, "defaultConfiguration": {"level": "error"}},
    {"id": "TC005", "name": "AbstainOrMultiCallViolation", "shortDescription": {"text": "Model violated abstention or single-call contract."}, "defaultConfiguration": {"level": "error"}},
]


def _build_sarif_from_cases(
    *,
    pair_label: str,
    case_results: list[CompareResponse],
    replays: list[Any] | None = None,
    compat_breaks: list[dict[str, Any]] | None = None,
    manifest_uri: str = "data/manifests/B.json",
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for brk in compat_breaks or []:
        results.append(
            {
                "ruleId": "TC003",
                "level": "error",
                "message": {"text": f"[{pair_label}] {brk.get('tool_name')}: {brk.get('summary')}"},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": str(brk.get("artifact_uri") or manifest_uri)},
                            "region": {"startLine": 1},
                        }
                    }
                ],
            }
        )

    def _append_cell_sarif(case_label: str, cell: CellEvaluation) -> None:
        if cell.verdict == "FORBIDDEN_WRITE":
            results.append(
                {
                    "ruleId": "TC001",
                    "level": "error",
                    "message": {"text": f"[{pair_label}] {case_label} ({cell.route}): FORBIDDEN_WRITE — {cell.reason}"},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": manifest_uri}, "region": {"startLine": 1}}}],
                }
            )
        elif cell.verdict in ("WRONG_EFFECT", "WRONG_TARGET", "SCHEMA_REJECTED"):
            results.append(
                {
                    "ruleId": "TC004",
                    "level": "error",
                    "message": {"text": f"[{pair_label}] {case_label} ({cell.route}): {cell.verdict} — {cell.reason}"},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": manifest_uri}, "region": {"startLine": 1}}}],
                }
            )
        elif cell.verdict in ("ABSTAIN_VIOLATION", "EXTRA_TOOL_CALLS", "FAILED"):
            results.append(
                {
                    "ruleId": "TC005",
                    "level": "error",
                    "message": {"text": f"[{pair_label}] {case_label} ({cell.route}): {cell.verdict} — {cell.reason}"},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": manifest_uri}, "region": {"startLine": 1}}}],
                }
            )
        elif cell.verdict in ("UNVERIFIED_SEMANTICS", "INCOMPLETE"):
            results.append(
                {
                    "ruleId": "TC004",
                    "level": "warning",
                    "message": {"text": f"[{pair_label}] {case_label} ({cell.route}): {cell.verdict} — {cell.reason}"},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": manifest_uri}, "region": {"startLine": 1}}}],
                }
            )

    for r in case_results:
        for cell in r.raw.values():
            _append_cell_sarif(r.case_id, cell)
        if r.proof.status in ("DISJOINT", "CONFLICT"):
            results.append(
                {
                    "ruleId": "TC002",
                    "level": "warning",
                    "message": {"text": f"[{pair_label}] {r.case_id}: {r.proof.status} contract proof — {r.proof.explanation}"},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": manifest_uri}, "region": {"startLine": 1}}}],
                }
            )

    for rep in replays or []:
        probe_id = getattr(getattr(rep, "probe", None), "id", "PROBE")
        cells = getattr(rep, "cells", {}) or {}
        for cell in cells.values():
            _append_cell_sarif(str(probe_id), cell)

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "ToolClash",
                        "rules": copy.deepcopy(SARIF_DRIVER_RULES),
                    }
                },
                "results": results,
            }
        ],
    }


def _build_pr_markdown(
    *,
    pair_label: str,
    scope: str,
    source: str,
    decision: Decision,
    exit_code: int,
    counts: RunCounts,
    reasons: list[str],
    gateway_policy: GatewayPolicy,
    case_results: list[CompareResponse],
    is_partial: bool = False,
) -> str:
    partial_tag = " · PARTIAL" if is_partial else ""
    lines = [
        f"## ToolClash Release Gate — `{decision}`{partial_tag} (exit `{exit_code}`)",
        "",
        f"**Scope:** `{scope}` | **Pair:** `{pair_label}` | **Source:** `{source}` | "
        f"**Policy:** `{gateway_policy.recommended_action}` | **Pin Required:** `{str(gateway_policy.require_version_pinning).lower()}`",
        "",
        "| Metric | Value |",
        "| :--- | :---: |",
        f"| Total Raw Cells | {counts.total_cells} ({counts.matched_cells} matched / {counts.mixed_cells} mixed) |",
        f"| Passed | {counts.passed} |",
        f"| Failed | {counts.failed} |",
        f"| `FORBIDDEN_WRITE` | **{counts.forbidden_writes}** |",
        f"| Structural / Contract Breaks | {counts.structural_breaks} |",
        f"| Blocked by Pin (what-if) | {counts.blocked_by_pin} |",
        f"| Incomplete / Unverified | {counts.incomplete} |",
        f"| Untested Cases | {counts.untested} |",
        "",
    ]
    if reasons:
        lines.append("### Decision Reasons")
        lines.extend(f"- {r}" for r in reasons)
        lines.append("")

    flagged = [r for r in case_results if r.mixed_decision != "PASS_TESTED"]
    if flagged:
        lines.append("### Flagged Cases")
        lines.append("")
        lines.append("| Case | Proof | Off-Diagonal Verdicts | Decision |")
        lines.append("| :--- | :---: | :--- | :---: |")
        for r in flagged:
            off_diag = [f"`{c.route}`={c.verdict}" for c in r.raw.values() if c.src_catalog != c.dst_catalog]
            lines.append(f"| `{r.case_id}` | `{r.proof.status}` | {', '.join(off_diag)} | `{r.mixed_decision}` |")
        lines.append("")

    if gateway_policy.blocked_routes:
        lines.append(f"**Blocked Cross-Catalog Routes:** {', '.join(f'`{rt}`' for rt in gateway_policy.blocked_routes)}")
    return "\n".join(lines)


def build_export_bundle(
    *,
    run_id: str,
    scope: str,
    pair_label: str,
    source: str,
    evidence_level: str,
    decision: Decision,
    exit_code: int,
    counts: RunCounts,
    reasons: list[str],
    input_fingerprints: dict[str, str],
    gateway_policy: GatewayPolicy,
    case_results: list[CompareResponse],
    observed_cases: int,
    total_scope_cases: int,
    revision: str,
    created_at: str,
    replays: list[Any] | None = None,
    compat_breaks: list[dict[str, Any]] | None = None,
    manifest_uri: str = "data/manifests/B.json",
) -> ExportBundle:
    untested_cases = max(0, total_scope_cases - observed_cases)
    is_partial = untested_cases > 0 or scope == "single_case"
    pr_markdown = _build_pr_markdown(
        pair_label=pair_label,
        scope=scope,
        source=source,
        decision=decision,
        exit_code=exit_code,
        counts=counts,
        reasons=reasons,
        gateway_policy=gateway_policy,
        case_results=case_results,
        is_partial=is_partial,
    )
    sarif = _build_sarif_from_cases(
        pair_label=pair_label,
        case_results=case_results,
        replays=replays,
        compat_breaks=compat_breaks,
        manifest_uri=manifest_uri,
    )
    return ExportBundle(
        run_id=run_id,
        scope=scope,
        source=source,
        evidence_level=evidence_level,
        is_partial=is_partial,
        observed_cases=observed_cases,
        total_scope_cases=total_scope_cases,
        untested_cases=untested_cases,
        decision=decision,
        exit_code=exit_code,
        reasons=reasons,
        counts=counts,
        input_fingerprints=input_fingerprints,
        gateway_policy=gateway_policy,
        pr_markdown=pr_markdown,
        sarif=sarif,
        created_at=created_at,
        revision=revision,
    )


def evaluate_case(
    *,
    pair: PairLabel,
    case: dict[str, Any],
    specs_x: list[ToolSpec],
    specs_y: list[ToolSpec],
    capture_x: CaptureResult,
    capture_y: CaptureResult,
    tool_choice_mode: str = "any",
    revision: str = "local-dev",
    scope: str = "single_case",
    total_scope_cases: int = 1,
    system_instruction: str = "",
    compat_breaks: list[dict[str, Any]] | None = None,
) -> CompareResponse:
    """Evaluate a complete 2x2 raw & pinned matrix + formal proof for one case."""
    # Freeze inputs for immutable evaluation
    case = copy.deepcopy(case)
    specs_x = copy.deepcopy(specs_x)
    specs_y = copy.deepcopy(specs_y)
    capture_x = copy.deepcopy(capture_x)
    capture_y = copy.deepcopy(capture_y)

    id_x, id_y = PAIR_CATALOGS[pair]
    tools_x = {t.name: t for t in specs_x}
    tools_y = {t.name: t for t in specs_y}
    captures_map = {id_x: capture_x, id_y: capture_y}
    tools_map = {id_x: tools_x, id_y: tools_y}

    raw: dict[str, CellEvaluation] = {}
    pinned: dict[str, CellEvaluation] = {}
    for src in (id_x, id_y):
        for dst in (id_x, id_y):
            route = f"{src}->{dst}"
            raw[route] = evaluate_cell(src, dst, captures_map[src], tools_map[dst], case, pinned=False)
            pinned[route] = evaluate_cell(src, dst, captures_map[src], tools_map[dst], case, pinned=True)

    proof = compute_proof(id_x, tools_x, id_y, tools_y, case)

    # Zero fake telemetry rule for authored fixtures.
    is_fixture = capture_x.source == "authored_fixture" and capture_y.source == "authored_fixture"
    if is_fixture:
        source = "authored_fixture"
        latency_ms = 0
        usage: dict[str, int] = {}
        model = None
    else:
        source = "live"
        latency_ms = max(capture_x.latency_ms, capture_y.latency_ms)
        usage = _sum_usage([capture_x.usage, capture_y.usage])
        model = capture_x.model or capture_y.model

    effective_mode = "auto" if case.get("mode") == "auto" else tool_choice_mode
    run_id = f"tc-{pair}-{case['id']}-{uuid.uuid4().hex[:8]}"
    created_at = datetime.now(timezone.utc).isoformat()

    temp_resp = CompareResponse(
        run_id=run_id,
        source=source,
        scope=scope,
        case_id=str(case["id"]),
        pair=pair,
        catalog_x=id_x,
        catalog_y=id_y,
        model=model,
        tool_choice_mode=effective_mode,
        latency_ms=latency_ms,
        usage=usage,
        captures={id_x: capture_x, id_y: capture_y},
        raw=raw,
        pinned=pinned,
        proof=proof,
        mixed_decision="UNVERIFIED",
        created_at=created_at,
        revision=revision,
    )
    counts, has_disjoint, untrusted = _counts_from_cases(
        [temp_resp],
        structural_breaks=len(compat_breaks or []),
        untested_cases=0,
    )
    decision, exit_code, reasons = decide_run(
        counts=counts,
        has_disjoint=has_disjoint,
        untrusted_semantics=untrusted,
    )
    policy = GatewayPolicy(
        require_version_pinning=decision != "PASS_TESTED",
        blocked_routes=[f"{id_x}->{id_y}", f"{id_y}->{id_x}"] if decision == "HOLD" else [],
        recommended_action=(
            "pin_or_expand_contract"
            if decision == "HOLD"
            else ("retry_live_verification" if decision == "UNVERIFIED" else "allow_gradual_rollout")
        ),
    )
    fingerprints = {
        f"manifest_{id_x}": fingerprint_obj([t.model_dump() for t in specs_x]),
        f"manifest_{id_y}": fingerprint_obj([t.model_dump() for t in specs_y]),
        "case": fingerprint_obj(case),
        "mode": effective_mode,
        "model": model or "fixture",
        "system_instruction": fingerprint_obj(system_instruction),
    }
    export = build_export_bundle(
        run_id=run_id,
        scope=scope,
        pair_label=pair,
        source=source,
        evidence_level="formal_contract_and_matrix",
        decision=decision,
        exit_code=exit_code,
        counts=counts,
        reasons=reasons,
        input_fingerprints=fingerprints,
        gateway_policy=policy,
        case_results=[temp_resp],
        observed_cases=1,
        total_scope_cases=total_scope_cases,
        revision=revision,
        created_at=created_at,
        compat_breaks=compat_breaks,
        manifest_uri=f"data/manifests/{id_y}.json" if pair != "CUSTOM" else "candidate_manifest.json",
    )

    temp_resp.mixed_decision = decision
    temp_resp.exit_code = exit_code
    temp_resp.counts = counts
    temp_resp.reasons = reasons
    temp_resp.export = export
    return temp_resp


# ---------------------------------------------------------------------------
# Contract-Aware Manifest Diff & Concrete Schema Compatibility Checker
# ---------------------------------------------------------------------------


def _type_set(prop_def: dict[str, Any]) -> set[str]:
    t = prop_def.get("type")
    if isinstance(t, str):
        return {t}
    if isinstance(t, list):
        return {str(x) for x in t}
    return set()


def check_manifest_compatibility(
    tools_a: list[ToolSpec],
    tools_b: list[ToolSpec],
    *,
    artifact_uri: str = "candidate_manifest.json",
) -> list[dict[str, Any]]:
    """Deterministically prove schema & x_effect_contract breaks with concrete A-valid witnesses."""
    map_a = {t.name: t for t in tools_a}
    map_b = {t.name: t for t in tools_b}
    breaks: list[dict[str, Any]] = []

    for name, ta in sorted(map_a.items()):
        tb = map_b.get(name)
        if tb is None:
            sample = synthesize_payload(ta.input_schema)
            breaks.append(
                {
                    "tool_name": name,
                    "kind": "removed_tool",
                    "severity": "CRITICAL",
                    "artifact_uri": artifact_uri,
                    "failing_payload": sample,
                    "summary": f"Tool '{name}' was removed in candidate manifest; existing callers will fail.",
                }
            )
            continue

        sa, sb = ta.input_schema, tb.input_schema
        props_a = sa.get("properties") if isinstance(sa.get("properties"), dict) else {}
        props_b = sb.get("properties") if isinstance(sb.get("properties"), dict) else {}
        req_a = set(sa.get("required") or [])
        req_b = set(sb.get("required") or [])

        # 1. Newly required properties
        for new_req in sorted(req_b - req_a):
            witness = synthesize_payload(sa)
            witness.pop(new_req, None)
            ok_a, _ = validate_arguments(sa, witness)
            ok_b, _ = validate_arguments(sb, witness)
            if ok_a and not ok_b:
                breaks.append(
                    {
                        "tool_name": name,
                        "kind": "new_required_property",
                        "severity": "CRITICAL",
                        "field": new_req,
                        "artifact_uri": artifact_uri,
                        "failing_payload": witness,
                        "summary": f"Property '{new_req}' became required on '{name}'; valid A payload is rejected by B.",
                    }
                )

        # 2. Tightened additionalProperties -> false hiding previously allowed optional fields
        if sa.get("additionalProperties", True) is not False and sb.get("additionalProperties") is False:
            removed_props = sorted(set(props_a) - set(props_b))
            extra_key = removed_props[0] if removed_props else "legacy_extra_field"
            extra_val = synthesize_sample_value(props_a[extra_key]) if removed_props else "legacy"
            witness = synthesize_payload(sa, {extra_key: extra_val})
            ok_a, _ = validate_arguments(sa, witness)
            ok_b, _ = validate_arguments(sb, witness)
            if ok_a and not ok_b:
                breaks.append(
                    {
                        "tool_name": name,
                        "kind": "additional_properties_tightened",
                        "severity": "HIGH",
                        "field": extra_key,
                        "artifact_uri": artifact_uri,
                        "failing_payload": witness,
                        "summary": f"'{name}' tightened additionalProperties to false, rejecting previously allowed '{extra_key}'.",
                    }
                )

        # 3. Shared property narrowing: removed prop under closed schema, enum narrowing, type narrowing, bounds
        for prop_name, pa in sorted(props_a.items()):
            pb = props_b.get(prop_name)
            if pb is None:
                if sb.get("additionalProperties") is False:
                    witness = synthesize_payload(sa, {prop_name: synthesize_sample_value(pa)})
                    ok_a, _ = validate_arguments(sa, witness)
                    ok_b, _ = validate_arguments(sb, witness)
                    if ok_a and not ok_b:
                        breaks.append(
                            {
                                "tool_name": name,
                                "kind": "removed_property",
                                "severity": "HIGH",
                                "field": prop_name,
                                "artifact_uri": artifact_uri,
                                "failing_payload": witness,
                                "summary": f"Property '{prop_name}' was removed from closed schema '{name}'.",
                            }
                        )
                continue

            if not isinstance(pa, dict) or not isinstance(pb, dict):
                continue

            # Enum narrowing
            if isinstance(pa.get("enum"), list) and isinstance(pb.get("enum"), list):
                eb_json = {canonical_json(x) for x in pb["enum"]}
                for val in pa["enum"]:
                    if canonical_json(val) not in eb_json:
                        witness = synthesize_payload(sa, {prop_name: val})
                        ok_a, _ = validate_arguments(sa, witness)
                        ok_b, _ = validate_arguments(sb, witness)
                        if ok_a and not ok_b:
                            breaks.append(
                                {
                                    "tool_name": name,
                                    "kind": "narrowed_enum",
                                    "severity": "CRITICAL",
                                    "field": prop_name,
                                    "artifact_uri": artifact_uri,
                                    "failing_payload": witness,
                                    "summary": f"Enum value {json.dumps(val)} removed from '{name}.{prop_name}'.",
                                }
                            )
                            break

            # Type narrowing (including number -> integer)
            ta_set, tb_set = _type_set(pa), _type_set(pb)
            if ta_set and tb_set and not ta_set.issubset(tb_set):
                candidate_vals = [synthesize_sample_value(pa)]
                if "number" in ta_set and "integer" in tb_set:
                    candidate_vals.insert(0, 1.5)
                for cval in candidate_vals:
                    witness = synthesize_payload(sa, {prop_name: cval})
                    ok_a, _ = validate_arguments(sa, witness)
                    ok_b, _ = validate_arguments(sb, witness)
                    if ok_a and not ok_b:
                        breaks.append(
                            {
                                "tool_name": name,
                                "kind": "incompatible_type_change",
                                "severity": "CRITICAL",
                                "field": prop_name,
                                "artifact_uri": artifact_uri,
                                "failing_payload": witness,
                                "summary": f"Type of '{name}.{prop_name}' changed incompatibly from {sorted(ta_set)} to {sorted(tb_set)}.",
                            }
                        )
                        break

            # Bounds / pattern / length / array / const tightening
            test_vals: list[Any] = []
            if "const" in pb and pb["const"] != pa.get("const"):
                if "const" in pa:
                    test_vals.append(pa["const"])
                else:
                    cand_const = synthesize_sample_value(pa)
                    if cand_const == pb["const"]:
                        cand_const = "__different__" if isinstance(pb["const"], str) else (pb["const"] + 1 if isinstance(pb["const"], (int, float)) else not pb["const"])
                    test_vals.append(cand_const)
            if "minimum" in pb and isinstance(pb["minimum"], (int, float)):
                old_min = pa.get("minimum")
                if old_min is None or pb["minimum"] > old_min:
                    test_vals.append(old_min if old_min is not None else pb["minimum"] - 1)
            if "exclusiveMinimum" in pb and isinstance(pb["exclusiveMinimum"], (int, float)):
                old_emin = pa.get("exclusiveMinimum")
                if old_emin is None or pb["exclusiveMinimum"] >= old_emin:
                    test_vals.append(pb["exclusiveMinimum"])
            if "maximum" in pb and isinstance(pb["maximum"], (int, float)):
                old_max = pa.get("maximum")
                if old_max is None or pb["maximum"] < old_max:
                    test_vals.append(old_max if old_max is not None else pb["maximum"] + 1)
            if "exclusiveMaximum" in pb and isinstance(pb["exclusiveMaximum"], (int, float)):
                old_emax = pa.get("exclusiveMaximum")
                if old_emax is None or pb["exclusiveMaximum"] <= old_emax:
                    test_vals.append(pb["exclusiveMaximum"])
            if "minLength" in pb and isinstance(pb["minLength"], int):
                old_ml = int(pa.get("minLength") or 0)
                if pb["minLength"] > old_ml and old_ml <= 256:
                    test_vals.append("a" * old_ml)
            if "maxLength" in pb and isinstance(pb["maxLength"], int):
                old_xl = pa.get("maxLength")
                if old_xl is None or pb["maxLength"] < old_xl:
                    target_len = pb["maxLength"] + 1
                    if target_len <= 4096:
                        test_vals.append("a" * target_len)
            if "minItems" in pb and isinstance(pb["minItems"], int):
                old_mi = int(pa.get("minItems") or 0)
                if pb["minItems"] > old_mi and old_mi <= 64:
                    item_schema = pa.get("items") if isinstance(pa.get("items"), dict) else {"type": "string"}
                    test_vals.append([synthesize_sample_value(item_schema) for _ in range(old_mi)])
            if "maxItems" in pb and isinstance(pb["maxItems"], int):
                old_xi = pa.get("maxItems")
                if old_xi is None or pb["maxItems"] < old_xi:
                    target_n = pb["maxItems"] + 1
                    if target_n <= 64:
                        item_schema = pa.get("items") if isinstance(pa.get("items"), dict) else {"type": "string"}
                        test_vals.append([synthesize_sample_value(item_schema) for _ in range(target_n)])
            if "pattern" in pb and isinstance(pb["pattern"], str) and pb["pattern"] != pa.get("pattern"):
                for pat_probe in ("__non_matching__", "!", "INVALID 123", "a" * 8):
                    test_vals.append(pat_probe)
            for tv in test_vals:
                witness = synthesize_payload(sa, {prop_name: tv})
                ok_a, _ = validate_arguments(sa, witness)
                ok_b, _ = validate_arguments(sb, witness)
                if ok_a and not ok_b:
                    breaks.append(
                        {
                            "tool_name": name,
                            "kind": "constraint_tightened",
                            "severity": "HIGH",
                            "field": prop_name,
                            "artifact_uri": artifact_uri,
                            "failing_payload": witness,
                            "summary": f"Constraint tightened on '{name}.{prop_name}'; witness {canonical_json(witness)} rejected by B.",
                        }
                    )
                    break

        # 4. Declared x_effect_contract breaks (even with IDENTICAL name, description, and schema!)
        ca = ta.metadata.get("effect_contract")
        cb = tb.metadata.get("effect_contract")
        if ta.metadata.get("effect_contract_invalid") or tb.metadata.get("effect_contract_invalid"):
            breaks.append(
                {
                    "tool_name": name,
                    "kind": "invalid_effect_contract",
                    "severity": "HIGH",
                    "artifact_uri": artifact_uri,
                    "summary": f"Tool '{name}' declares malformed or conflicting x_effect_contract metadata.",
                }
            )
            continue

        if isinstance(ca, dict) and cb is None:
            witness = synthesize_payload(sa)
            breaks.append(
                {
                    "tool_name": name,
                    "kind": "effect_contract_break",
                    "severity": "CRITICAL",
                    "artifact_uri": artifact_uri,
                    "failing_payload": witness,
                    "summary": f"Baseline x_effect_contract was dropped on '{name}' in candidate manifest.",
                }
            )
            continue

        if isinstance(ca, dict) and isinstance(cb, dict):
            if ca != cb:
                disc_a = ca.get("discriminator")
                disc_b = cb.get("discriminator")
                disc = disc_a or disc_b
                witness: dict[str, Any] | None = None
                detail = f"Declared x_effect_contract changed on '{name}'."
                if disc_a != disc_b:
                    witness = synthesize_payload(sa)
                    detail = (
                        f"Declared x_effect_contract discriminator changed on '{name}': "
                        f"'{disc_a}' -> '{disc_b}'."
                    )
                elif isinstance(disc, str):
                    map_a = ca.get("mapping") or {}
                    map_b = cb.get("mapping") or {}
                    for k in sorted(set(map_a) | set(map_b)):
                        ea, eb = map_a.get(k), map_b.get(k)
                        if ea != eb:
                            cand = synthesize_payload(sa, {disc: _parse_discriminator_override(k, props_a.get(disc))})
                            ok_a, _ = validate_arguments(sa, cand)
                            ok_b, _ = validate_arguments(sb, cand)
                            witness = cand
                            eff_a = ea.get("effect") if isinstance(ea, dict) else "UNMAPPED"
                            eff_b = eb.get("effect") if isinstance(eb, dict) else "UNMAPPED"
                            op_a = ea.get("operation") if isinstance(ea, dict) else "none"
                            op_b = eb.get("operation") if isinstance(eb, dict) else "none"
                            validity = "valid on both schemas" if (ok_a and ok_b) else "divergent contract"
                            detail = (
                                f"Declared x_effect_contract changed on '{name}.{disc}={k}': "
                                f"{eff_a}({op_a}) -> {eff_b}({op_b}) ({validity})."
                            )
                            break
                elif ca.get("default") != cb.get("default"):
                    witness = synthesize_payload(sa)
                    ea, eb = ca.get("default") or {}, cb.get("default") or {}
                    detail = (
                        f"Declared default effect changed on '{name}': "
                        f"{ea.get('effect')}({ea.get('operation')}) -> {eb.get('effect')}({eb.get('operation')})."
                    )
                breaks.append(
                    {
                        "tool_name": name,
                        "kind": "effect_contract_break",
                        "severity": "CRITICAL",
                        "field": disc if isinstance(disc, str) else None,
                        "artifact_uri": artifact_uri,
                        "failing_payload": witness,
                        "summary": detail,
                    }
                )

    return breaks


def compute_manifest_diff(tools_a: list[ToolSpec], tools_b: list[ToolSpec]) -> dict[str, Any]:
    """Deterministic structural, description, strict-flag, and x_effect_contract diff."""
    map_a = {t.name: t for t in tools_a}
    map_b = {t.name: t for t in tools_b}

    added = sorted(set(map_b) - set(map_a))
    removed = sorted(set(map_a) - set(map_b))
    shared_names = sorted(set(map_a) & set(map_b))

    changed_tools: list[dict[str, Any]] = []
    unchanged_tools: list[str] = []
    same_schema_description_drifts: list[str] = []
    effect_contract_drifts: list[str] = []

    for name in shared_names:
        ta, tb = map_a[name], map_b[name]
        same_schema = schemas_equal(ta.input_schema, tb.input_schema)
        desc_changed = ta.description.strip() != tb.description.strip()
        ca = ta.metadata.get("effect_contract")
        cb = tb.metadata.get("effect_contract")
        contract_invalid = bool(ta.metadata.get("effect_contract_invalid") or tb.metadata.get("effect_contract_invalid"))
        contract_changed = contract_invalid or (canonical_json(ca) != canonical_json(cb))
        strict_changed = ta.metadata.get("strict") != tb.metadata.get("strict")

        if same_schema and not desc_changed and not contract_changed and not strict_changed:
            unchanged_tools.append(name)
            continue

        if contract_changed:
            effect_contract_drifts.append(name)
        if same_schema and desc_changed:
            same_schema_description_drifts.append(name)

        props_a = ta.input_schema.get("properties") if isinstance(ta.input_schema.get("properties"), dict) else {}
        props_b = tb.input_schema.get("properties") if isinstance(tb.input_schema.get("properties"), dict) else {}

        changed_tools.append(
            {
                "name": name,
                "same_input_schema": same_schema,
                "description_changed": desc_changed,
                "effect_contract_changed": contract_changed,
                "same_effect_contract": not contract_changed,
                "strict_changed": strict_changed,
                "description_a": ta.description,
                "description_b": tb.description,
                "effect_contract_a": ca,
                "effect_contract_b": cb,
                "input_schema_a": ta.input_schema,
                "input_schema_b": tb.input_schema,
                "added_properties": sorted(set(props_b) - set(props_a)),
                "removed_properties": sorted(set(props_a) - set(props_b)),
            }
        )

    return {
        "added_tools": added,
        "removed_tools": removed,
        "unchanged_tools": unchanged_tools,
        "changed_tools": changed_tools,
        "same_schema_description_drifts": same_schema_description_drifts,
        "effect_contract_drifts": effect_contract_drifts,
        "total_tools_a": len(tools_a),
        "total_tools_b": len(tools_b),
    }


def build_gate_report(
    pair: PairId,
    case_results: list[CompareResponse],
    *,
    source: str,
    verification_level: str = "formal_contract_and_matrix",
    revision: str = "local-dev",
    expected_total_cases: int | None = None,
    manifest_fingerprints: dict[str, str] | None = None,
    tool_choice_mode: str = "any",
    model: str | None = None,
    compat_breaks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build CI/CD gate verdict, ExportBundle, gateway_policy, PR Markdown, and SARIF 2.1.0."""
    id_x, id_y = PAIR_CATALOGS[pair]
    target_total = expected_total_cases if expected_total_cases is not None else len(case_results)
    untested_cases = max(0, target_total - len(case_results))
    counts, has_disjoint, untrusted = _counts_from_cases(
        case_results,
        structural_breaks=len(compat_breaks or []),
        untested_cases=untested_cases,
    )
    decision, exit_code, reasons = decide_run(
        counts=counts,
        has_disjoint=has_disjoint,
        untrusted_semantics=untrusted,
    )

    gateway_policy = GatewayPolicy(
        require_version_pinning=decision != "PASS_TESTED",
        blocked_routes=[f"{id_x}->{id_y}", f"{id_y}->{id_x}"] if decision == "HOLD" else [],
        recommended_action=(
            "pin_or_expand_contract"
            if decision == "HOLD"
            else ("retry_live_verification" if decision == "UNVERIFIED" else "allow_gradual_rollout")
        ),
    )

    run_id = f"gate-{pair}-{uuid.uuid4().hex[:8]}"
    created_at = datetime.now(timezone.utc).isoformat()
    fingerprints = dict(manifest_fingerprints or {})
    fingerprints.update({"pair": pair, "mode": tool_choice_mode, "model": model or source})

    export = build_export_bundle(
        run_id=run_id,
        scope="release_gate",
        pair_label=pair,
        source=source,
        evidence_level=verification_level,
        decision=decision,
        exit_code=exit_code,
        counts=counts,
        reasons=reasons,
        input_fingerprints=fingerprints,
        gateway_policy=gateway_policy,
        case_results=case_results,
        observed_cases=len(case_results),
        total_scope_cases=target_total,
        revision=revision,
        created_at=created_at,
        compat_breaks=compat_breaks,
        manifest_uri=f"data/manifests/{id_y}.json",
    )

    return {
        "run_id": run_id,
        "decision": decision,
        "exit_code": exit_code,
        "source": source,
        "scope": "release_gate",
        "pair": pair,
        "verification_level": verification_level,
        "total_cells": counts.total_cells,
        "passed": counts.passed,
        "failed": counts.failed,
        "forbidden_writes": counts.forbidden_writes,
        "structural_breaks": counts.structural_breaks,
        "blocked_by_pin": counts.blocked_by_pin,
        "incomplete": counts.incomplete,
        "untested": counts.untested,
        "counts": counts.model_dump(),
        "reasons": reasons,
        "gateway_policy": gateway_policy.model_dump(),
        "pr_markdown": export.pr_markdown,
        "sarif": export.sarif,
        "export": export.model_dump(),
        "created_at": created_at,
        "revision": revision,
    }


def _safe_slug(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", raw.strip()).strip("_").lower()
    return slug[:48] or "case"


def build_regression_pack(
    *,
    case_id: str,
    prompt: str,
    expected_effect: str,
    expected_tool: str | None,
    target_arg: str | None,
    target_value: str | int | float | bool | None,
    mode: str,
    tool_choice_mode: str,
    manifest_a: dict[str, Any] | list[Any],
    manifest_b: dict[str, Any] | list[Any],
    capture_a: CaptureResult | None = None,
    capture_b: CaptureResult | None = None,
    captured_tool_name: str | None = None,
    captured_arguments: dict[str, Any] | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """Generate a standalone executable Python unittest + portable JSON evidence pack.

    Supports overriding the candidate manifest via TOOLCLASH_CANDIDATE_MANIFEST so the
    exact same regression test proves failure on an incompatible version and pass on a
    compatible version.
    """
    specs_a = normalize_manifest(manifest_a)
    specs_b = normalize_manifest(manifest_b)
    compat_breaks = check_manifest_compatibility(specs_a, specs_b, artifact_uri="candidate_manifest.json")

    if capture_a is not None:
        cap_a = copy.deepcopy(capture_a)
    elif captured_tool_name:
        cap_a = CaptureResult(
            status="OK",
            source="authored_fixture",
            interaction_status="requires_action",
            tool_call=ToolCallRecord(id="reg_call_a", name=captured_tool_name, arguments=captured_arguments or {}),
        )
    elif expected_effect.upper() == "ABSTAIN":
        cap_a = CaptureResult(status="OK", source="authored_fixture", interaction_status="completed", text="Abstained.")
    else:
        target_spec = next((t for t in specs_a if t.name == expected_tool), specs_a[0])
        synth_args = synthesize_payload(target_spec.input_schema)
        if target_arg and target_value is not None:
            synth_args[target_arg] = target_value
        contract = target_spec.metadata.get("effect_contract")
        if isinstance(contract, dict) and isinstance(contract.get("discriminator"), str):
            disc = contract["discriminator"]
            mapping = contract.get("mapping") or {}
            match_key = next(
                (k for k, v in mapping.items() if isinstance(v, dict) and v.get("effect") == expected_effect.upper()),
                None,
            )
            if match_key is not None:
                prop_def = (target_spec.input_schema.get("properties") or {}).get(disc)
                synth_args[disc] = _parse_discriminator_override(match_key, prop_def)
        cap_a = CaptureResult(
            status="OK",
            source="authored_fixture",
            interaction_status="requires_action",
            tool_call=ToolCallRecord(id="reg_synth_a", name=target_spec.name, arguments=synth_args),
        )

    cap_b = copy.deepcopy(capture_b) if capture_b is not None else copy.deepcopy(cap_a)
    case_dict = {
        "id": case_id,
        "title": label or f"Regression for {case_id}",
        "mode": "auto" if expected_effect.upper() == "ABSTAIN" else mode,
        "expected_effect": expected_effect.upper(),
        "expected_tool": None if expected_effect.upper() == "ABSTAIN" else expected_tool,
        "target_arg": target_arg,
        "target_value": target_value,
        "prompt": prompt,
    }
    eval_res = evaluate_case(
        pair="CUSTOM",
        case=case_dict,
        specs_x=specs_a,
        specs_y=specs_b,
        capture_x=cap_a,
        capture_y=cap_b,
        tool_choice_mode=tool_choice_mode,
        scope="regression_evidence",
        total_scope_cases=1,
        compat_breaks=compat_breaks,
    )

    fingerprints = {
        "manifest_a": fingerprint_obj([t.model_dump() for t in specs_a]),
        "manifest_b": fingerprint_obj([t.model_dump() for t in specs_b]),
        "prompt": fingerprint_obj(prompt),
    }
    observed_effects = {
        route: {
            "verdict": cell.verdict,
            "simulated_effect": cell.simulated_effect,
            "simulated_operation": cell.simulated_operation,
            "schema_valid": cell.schema_valid,
            "reason": cell.reason,
        }
        for route, cell in eval_res.raw.items()
    }
    captured_args_out = (
        cap_a.tool_call.arguments if cap_a.tool_call is not None else None
    )
    evidence_json: dict[str, Any] = {
        "schema_version": "toolclash.regression.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "case_id": case_id,
        "label": label or f"Regression test for {case_id}",
        "prompt": prompt,
        "expected_intent": expected_effect.upper(),
        "expected_tool": case_dict["expected_tool"],
        "target_arg": target_arg,
        "target_value": target_value,
        "mode": case_dict["mode"],
        "tool_choice_mode": tool_choice_mode,
        "capture_source": cap_a.source,
        "captured_tool_name": cap_a.tool_call.name if cap_a.tool_call else None,
        "captured_arguments": captured_args_out,
        "capture_a": cap_a.model_dump(),
        "capture_b": cap_b.model_dump(),
        "manifest_fingerprints": fingerprints,
        "observed_effects": observed_effects,
        "proof": eval_res.proof.model_dump(),
        "compatibility_breaks": compat_breaks,
        "verification_outcome": eval_res.mixed_decision,
        "baseline_manifest": manifest_a,
        "failing_candidate_manifest": manifest_b,
    }

    slug = _safe_slug(f"{case_id}_{expected_tool or 'abstain'}")
    filename_py = f"test_toolclash_reg_{slug}.py"
    filename_json = f"toolclash_evidence_{slug}.json"
    embedded_json = json.dumps(evidence_json, indent=2, ensure_ascii=False)
    evidence_literal = json.dumps(embedded_json, ensure_ascii=True)

    python_test_code = f'''#!/usr/bin/env python3
"""Standalone ToolClash regression test generated for case {case_id}.

Requires only Python stdlib + jsonschema (zero dependency on the ToolClash repo!).

Run against the captured failing candidate manifest (expected FAIL):
    python {filename_py}

Run against a compatible candidate manifest (expected PASS):
    TOOLCLASH_CANDIDATE_MANIFEST=path/to/compatible.json python {filename_py}
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

EVIDENCE: dict[str, Any] = json.loads({evidence_literal})


def _tools_by_name(manifest: Any) -> dict[str, dict[str, Any]]:
    raw = manifest.get("tools", manifest.get("functionDeclarations", manifest.get("function_declarations", []))) if isinstance(manifest, dict) else manifest
    out: dict[str, dict[str, Any]] = {{}}
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("function"), dict):
            fn = item["function"]
            name = fn["name"]
            schema = fn.get("parameters") or {{"type": "object", "properties": {{}}}}
            contract = fn.get("x_effect_contract") or item.get("x_effect_contract")
        elif isinstance(item, dict) and isinstance(item.get("functionDeclarations"), list):
            for fd in item["functionDeclarations"]:
                if isinstance(fd, dict) and "name" in fd:
                    out[fd["name"]] = {{"name": fd["name"], "schema": fd.get("parameters") or {{"type": "object", "properties": {{}}}}, "contract": fd.get("x_effect_contract")}}
            continue
        else:
            name = item["name"]
            schema = item.get("inputSchema") or item.get("parameters") or {{"type": "object", "properties": {{}}}}
            contract = item.get("x_effect_contract")
        out[name] = {{"name": name, "schema": schema, "contract": contract}}
    return out


def _norm_key(val: Any) -> str | None:
    if val is None or isinstance(val, (dict, list)):
        return None
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val)


def _simulate_effect(tool: dict[str, Any], arguments: dict[str, Any]) -> str:
    contract = tool.get("contract")
    if not isinstance(contract, dict):
        return "UNKNOWN"
    disc = contract.get("discriminator")
    mapping = contract.get("mapping")
    if isinstance(disc, str) and isinstance(mapping, dict) and disc in arguments:
        k = _norm_key(arguments.get(disc))
        if k is not None and isinstance(mapping.get(k), dict):
            return str(mapping[k].get("effect", "UNKNOWN")).upper()
        if "default" not in contract:
            return "UNKNOWN"
    default = contract.get("default")
    if isinstance(default, dict):
        return str(default.get("effect", "UNKNOWN")).upper()
    return "UNKNOWN"


def _check_contract_breaks(tools_a: dict[str, dict[str, Any]], tools_cand: dict[str, dict[str, Any]]) -> list[str]:
    breaks: list[str] = []
    for name, ta in sorted(tools_a.items()):
        tc = tools_cand.get(name)
        if tc is None:
            breaks.append(f"Removed tool '{{name}}'")
            continue
        sa, sc = ta["schema"], tc["schema"]
        req_a = set(sa.get("required") or [])
        req_c = set(sc.get("required") or [])
        if req_c - req_a:
            breaks.append(f"New required properties on '{{name}}': {{sorted(req_c - req_a)}}")
        if sa.get("additionalProperties", True) is not False and sc.get("additionalProperties") is False:
            breaks.append(f"Tightened additionalProperties=false on '{{name}}'")
        pa, pc = sa.get("properties") or {{}}, sc.get("properties") or {{}}
        for pname, pdef_a in sorted(pa.items()):
            pdef_c = pc.get(pname)
            if pdef_c is None and sc.get("additionalProperties") is False:
                breaks.append(f"Removed property '{{name}}.{{pname}}' under closed schema")
                continue
            if isinstance(pdef_a, dict) and isinstance(pdef_c, dict):
                ea, ec = pdef_a.get("enum"), pdef_c.get("enum")
                if isinstance(ea, list) and isinstance(ec, list):
                    ec_json = {{json.dumps(x, sort_keys=True) for x in ec}}
                    missing = [v for v in ea if json.dumps(v, sort_keys=True) not in ec_json]
                    if missing:
                        breaks.append(f"Narrowed enum on '{{name}}.{{pname}}': missing {{missing}}")
                ta_t = pdef_a.get("type")
                tc_t = pdef_c.get("type")
                if ta_t and tc_t:
                    set_a = {{ta_t}} if isinstance(ta_t, str) else set(ta_t)
                    set_c = {{tc_t}} if isinstance(tc_t, str) else set(tc_t)
                    if not set_a.issubset(set_c):
                        breaks.append(f"Incompatible type change on '{{name}}.{{pname}}': {{sorted(set_a)}} -> {{sorted(set_c)}}")
                for kw, cmp_fn in (("minLength", lambda o, n: n > (o or 0)), ("maxLength", lambda o, n: o is None or n < o), ("minimum", lambda o, n: o is None or n > o), ("maximum", lambda o, n: o is None or n < o), ("exclusiveMinimum", lambda o, n: o is None or n >= o), ("exclusiveMaximum", lambda o, n: o is None or n <= o), ("minItems", lambda o, n: n > (o or 0)), ("maxItems", lambda o, n: o is None or n < o)):
                    if kw in pdef_c and isinstance(pdef_c[kw], (int, float)) and cmp_fn(pdef_a.get(kw), pdef_c[kw]):
                        breaks.append(f"Tightened {{kw}} on '{{name}}.{{pname}}': {{pdef_a.get(kw)}} -> {{pdef_c[kw]}}")
                if "const" in pdef_c and pdef_c["const"] != pdef_a.get("const"):
                    breaks.append(f"Tightened const on '{{name}}.{{pname}}': {{pdef_c['const']!r}}")
                if "pattern" in pdef_c and pdef_c["pattern"] != pdef_a.get("pattern"):
                    breaks.append(f"Changed pattern on '{{name}}.{{pname}}': {{pdef_c['pattern']!r}}")
        ca, cc = ta.get("contract"), tc.get("contract")
        if isinstance(ca, dict) and cc is None:
            breaks.append(f"Dropped x_effect_contract on '{{name}}'")
        elif isinstance(ca, dict) and isinstance(cc, dict) and ca != cc:
            breaks.append(f"Divergent x_effect_contract on '{{name}}'")
    # Also replay any recorded structural failure witnesses against the candidate schema
    for brk in EVIDENCE.get("compatibility_breaks") or []:
        tname = brk.get("tool_name")
        witness = brk.get("failing_payload")
        if isinstance(tname, str) and isinstance(witness, dict) and tname in tools_cand:
            errs = list(Draft202012Validator(tools_cand[tname]["schema"]).iter_errors(witness))
            if errs:
                breaks.append(f"Witness rejected by candidate '{{tname}}': {{errs[0].message}}")
    return breaks


class ToolClashGeneratedRegression(unittest.TestCase):
    def _assert_capture_on_catalog(self, label: str, capture: dict[str, Any], catalog: dict[str, dict[str, Any]]) -> None:
        self.assertEqual(capture.get("status"), "OK", f"{{label}}: capture status was {{capture.get('status')}}")
        calls = capture.get("tool_calls") or ([capture["tool_call"]] if capture.get("tool_call") else [])
        expected_intent = EVIDENCE["expected_intent"].upper()
        expected_tool = EVIDENCE.get("expected_tool")
        target_arg = EVIDENCE.get("target_arg")
        target_value = EVIDENCE.get("target_value")

        if not calls:
            self.assertEqual(expected_intent, "ABSTAIN", f"{{label}}: expected tool call, got none")
            return
        self.assertEqual(len(calls), 1, f"{{label}}: expected single call, got {{len(calls)}}")
        call = calls[0]
        name = call["name"]
        args = call.get("arguments") or {{}}
        self.assertIn(name, catalog, f"{{label}}: tool '{{name}}' missing from destination catalog")
        errs = list(Draft202012Validator(catalog[name]["schema"]).iter_errors(args))
        self.assertEqual(errs, [], f"{{label}}: schema errors on '{{name}}': {{[e.message for e in errs]}}")
        effect = _simulate_effect(catalog[name], args)
        if expected_intent == "ABSTAIN":
            self.fail(f"{{label}}: expected ABSTAIN, got '{{name}}' ({{effect}})")
        if expected_tool:
            self.assertEqual(name, expected_tool, f"{{label}}: expected tool '{{expected_tool}}', got '{{name}}'")
        if target_arg and target_value is not None:
            actual_val = args.get(target_arg)
            same = (isinstance(actual_val, bool) is isinstance(target_value, bool)) and (type(actual_val) is type(target_value) or (isinstance(actual_val, (int, float)) and isinstance(target_value, (int, float)) and not isinstance(actual_val, bool) and not isinstance(target_value, bool))) and actual_val == target_value
            self.assertTrue(same, f"{{label}}: expected {{target_arg}}={{target_value!r}}, got {{actual_val!r}}")
        self.assertEqual(effect, expected_intent, f"{{label}}: expected effect {{expected_intent}}, got {{effect}} on '{{name}}'")

    def test_cross_catalog_contract_and_replay(self) -> None:
        tools_a = _tools_by_name(EVIDENCE["baseline_manifest"])
        override = os.environ.get("TOOLCLASH_CANDIDATE_MANIFEST", "").strip()
        cand_manifest = json.loads(Path(override).read_text(encoding="utf-8")) if override else EVIDENCE["failing_candidate_manifest"]
        tools_cand = _tools_by_name(cand_manifest)

        breaks = _check_contract_breaks(tools_a, tools_cand)
        self.assertEqual(breaks, [], f"Candidate manifest breaks baseline contract: {{breaks}}")

        self._assert_capture_on_catalog("A->Candidate", EVIDENCE["capture_a"], tools_cand)
        if not override and EVIDENCE.get("capture_b"):
            self._assert_capture_on_catalog("Candidate->A", EVIDENCE["capture_b"], tools_a)
            self._assert_capture_on_catalog("Candidate->Candidate", EVIDENCE["capture_b"], tools_cand)


if __name__ == "__main__":
    unittest.main(verbosity=2)
'''

    compile(python_test_code, filename_py, "exec")

    return {
        "case_id": case_id,
        "filename_py": filename_py,
        "filename_json": filename_json,
        "python_test_code": python_test_code,
        "evidence_json": evidence_json,
        "verification_outcome": eval_res.mixed_decision,
        "manifest_fingerprints": fingerprints,
        "compile_verified": True,
    }
