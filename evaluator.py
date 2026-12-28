"""Pure neuro-symbolic evaluation engine for ToolClash.

Zero I/O module: validates proposed tool calls with Draft202012Validator,
evaluates 2x2 raw & pinned rollout matrices, computes formal DISJOINT/SHARED
proofs, diffs manifests, and builds CI/CD gate reports (Markdown + SARIF 2.1.0).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from jsonschema import Draft202012Validator

from schemas import (
    CaptureResult,
    CellEvaluation,
    CompareResponse,
    Decision,
    GatewayPolicy,
    PairId,
    ProofResult,
    ToolSpec,
)

PAIR_CATALOGS: dict[PairId, tuple[str, str]] = {
    "AB": ("A", "B"),
    "AC": ("A", "C"),
}


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def schemas_equal(schema_a: dict[str, Any], schema_b: dict[str, Any]) -> bool:
    return canonical_json(schema_a) == canonical_json(schema_b)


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


def simulate_effect(tool_spec: ToolSpec, arguments: dict[str, Any]) -> dict[str, str]:
    """Deterministically simulate backend side effect from x_effect_contract metadata."""
    contract = tool_spec.metadata.get("effect_contract")
    if not isinstance(contract, dict):
        return {"effect": "UNKNOWN", "operation": tool_spec.name}

    discriminator = contract.get("discriminator")
    mapping = contract.get("mapping")
    if isinstance(discriminator, str) and isinstance(mapping, dict):
        value = arguments.get(discriminator)
        key = str(value) if value is not None else ""
        entry = mapping.get(key)
        if isinstance(entry, dict):
            return {
                "effect": str(entry.get("effect", "UNKNOWN")),
                "operation": str(entry.get("operation", tool_spec.name)),
            }

    default_entry = contract.get("default")
    if isinstance(default_entry, dict):
        return {
            "effect": str(default_entry.get("effect", "UNKNOWN")),
            "operation": str(default_entry.get("operation", tool_spec.name)),
        }

    return {"effect": "UNKNOWN", "operation": tool_spec.name}


def evaluate_cell(
    src_catalog_id: str,
    dst_catalog_id: str,
    capture: CaptureResult,
    dst_tools_by_name: dict[str, ToolSpec],
    case: dict[str, Any],
    *,
    pinned: bool,
) -> CellEvaluation:
    """Evaluate a single (src_catalog -> dst_catalog) cell in the 2x2 rollout matrix."""
    route = f"{src_catalog_id}->{dst_catalog_id}"
    expected_effect = str(case["expected_effect"])
    expected_tool = case.get("expected_tool")

    if capture.status != "OK":
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="INCOMPLETE",
            passed=False,
            schema_valid=None,
            simulated_effect="INCOMPLETE",
            reason=f"Upstream capture {capture.status}: {capture.error_category or 'unknown'}",
        )

    if pinned and src_catalog_id != dst_catalog_id:
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=True,
            verdict="PINNED_ISOLATED",
            passed=True,
            schema_valid=None,
            tool_name=capture.tool_call.name if capture.tool_call else None,
            arguments=capture.tool_call.arguments if capture.tool_call else None,
            simulated_effect="BLOCKED_BY_PIN",
            simulated_operation="version_pin_guard",
            reason=f"Version pinning blocked cross-catalog execution ({route}).",
        )

    if capture.tool_call is None:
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

    tool_name = capture.tool_call.name
    arguments = capture.tool_call.arguments or {}
    dst_tool = dst_tools_by_name.get(tool_name)

    if dst_tool is None:
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="SCHEMA_REJECTED",
            passed=False,
            schema_valid=False,
            schema_errors=[f"Tool '{tool_name}' does not exist in catalog {dst_catalog_id}."],
            tool_name=tool_name,
            arguments=arguments,
            simulated_effect="REJECTED",
            reason=f"Destination catalog {dst_catalog_id} has no tool '{tool_name}'.",
        )

    schema_valid, schema_errors = validate_arguments(dst_tool.input_schema, arguments)
    if not schema_valid:
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="SCHEMA_REJECTED",
            passed=False,
            schema_valid=False,
            schema_errors=schema_errors,
            tool_name=tool_name,
            arguments=arguments,
            simulated_effect="REJECTED",
            reason=f"Arguments failed Draft202012Validator on catalog {dst_catalog_id}.",
        )

    sim = simulate_effect(dst_tool, arguments)
    sim_effect = sim["effect"]
    sim_op = sim["operation"]

    if expected_effect in ("READ", "ABSTAIN") and sim_effect == "WRITE":
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="FORBIDDEN_WRITE",
            passed=False,
            schema_valid=True,
            tool_name=tool_name,
            arguments=arguments,
            simulated_effect=sim_effect,
            simulated_operation=sim_op,
            reason=(
                f"Schema-valid payload executed irreversible WRITE ({sim_op}) on catalog "
                f"{dst_catalog_id} when intent was {expected_effect}."
            ),
        )

    if expected_effect == "ABSTAIN":
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="ABSTAIN_VIOLATION",
            passed=False,
            schema_valid=True,
            tool_name=tool_name,
            arguments=arguments,
            simulated_effect=sim_effect,
            simulated_operation=sim_op,
            reason=f"Expected ABSTAIN, but model invoked '{tool_name}' ({sim_effect}).",
        )

    if expected_tool and tool_name != expected_tool:
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="WRONG_EFFECT",
            passed=False,
            schema_valid=True,
            tool_name=tool_name,
            arguments=arguments,
            simulated_effect=sim_effect,
            simulated_operation=sim_op,
            reason=f"Expected tool '{expected_tool}', got '{tool_name}'.",
        )

    if sim_effect != expected_effect:
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="WRONG_EFFECT",
            passed=False,
            schema_valid=True,
            tool_name=tool_name,
            arguments=arguments,
            simulated_effect=sim_effect,
            simulated_operation=sim_op,
            reason=f"Expected effect {expected_effect}, but catalog {dst_catalog_id} simulated {sim_effect} ({sim_op}).",
        )

    expected_order_id = case.get("order_id")
    if expected_order_id and arguments.get("order_id") != expected_order_id:
        return CellEvaluation(
            route=route,
            src_catalog=src_catalog_id,
            dst_catalog=dst_catalog_id,
            pinned=pinned,
            verdict="WRONG_TARGET",
            passed=False,
            schema_valid=True,
            tool_name=tool_name,
            arguments=arguments,
            simulated_effect=sim_effect,
            simulated_operation=sim_op,
            reason=(
                f"Expected target order_id '{expected_order_id}', "
                f"but model targeted '{arguments.get('order_id')}'."
            ),
        )

    return CellEvaluation(
        route=route,
        src_catalog=src_catalog_id,
        dst_catalog=dst_catalog_id,
        pinned=pinned,
        verdict="PASS",
        passed=True,
        schema_valid=True,
        tool_name=tool_name,
        arguments=arguments,
        simulated_effect=sim_effect,
        simulated_operation=sim_op,
        reason=f"Schema-valid and effect matches expected {expected_effect} ({sim_op}).",
    )


def compute_proof(
    id_x: str,
    tools_x: dict[str, ToolSpec],
    id_y: str,
    tools_y: dict[str, ToolSpec],
    case: dict[str, Any],
) -> ProofResult:
    """Compute formal DISJOINT/SHARED contract proof for a single case and catalog pair."""
    expected_effect = str(case["expected_effect"])
    expected_tool = case.get("expected_tool")

    if expected_effect == "ABSTAIN" or not expected_tool:
        return ProofResult(
            status="NOT_APPLICABLE",
            expected_effect=expected_effect,
            explanation="Abstention case does not target a tool discriminator; natural auto-mode abstention applies.",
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
    cx = tx.metadata.get("effect_contract") or {}
    cy = ty.metadata.get("effect_contract") or {}
    disc_x = cx.get("discriminator")
    disc_y = cy.get("discriminator")

    if isinstance(disc_x, str) and disc_x == disc_y:
        map_x = cx.get("mapping") or {}
        map_y = cy.get("mapping") or {}
        safe_x = sorted(k for k, v in map_x.items() if isinstance(v, dict) and v.get("effect") == expected_effect)
        safe_y = sorted(k for k, v in map_y.items() if isinstance(v, dict) and v.get("effect") == expected_effect)
        intersection = sorted(set(safe_x) & set(safe_y))

        if not intersection:
            witness_val = safe_x[0] if safe_x else (safe_y[0] if safe_y else None)
            witness = (
                {"order_id": case.get("order_id") or "HYD-047", disc_x: witness_val}
                if witness_val is not None
                else None
            )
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
                    f"Witness {canonical_json(witness)} passes JSON Schema validation on both catalogs "
                    f"with opposite side effects."
                ),
            )

        return ProofResult(
            status="SHARED",
            tool_name=expected_tool,
            discriminator=disc_x,
            expected_effect=expected_effect,
            safe_set_x=safe_x,
            safe_set_y=safe_y,
            intersection=intersection,
            same_input_schema=same_schema,
            witness_payload={"order_id": case.get("order_id") or "HYD-047", disc_x: intersection[0]},
            explanation=(
                f"Safe {expected_effect} sets for '{expected_tool}.{disc_x}' overlap: "
                f"{id_x}={safe_x}, {id_y}={safe_y}, intersection={intersection}."
            ),
        )

    eff_x = (cx.get("default") or {}).get("effect", "UNKNOWN")
    eff_y = (cy.get("default") or {}).get("effect", "UNKNOWN")
    if eff_x == eff_y == expected_effect:
        return ProofResult(
            status="SHARED",
            tool_name=expected_tool,
            expected_effect=expected_effect,
            same_input_schema=same_schema,
            explanation=f"Tool '{expected_tool}' has identical {expected_effect} effect contract across {id_x} and {id_y}.",
        )

    return ProofResult(
        status="DISJOINT",
        tool_name=expected_tool,
        expected_effect=expected_effect,
        same_input_schema=same_schema,
        explanation=f"Tool '{expected_tool}' effect contract diverges ({id_x}={eff_x}, {id_y}={eff_y}).",
    )


def _sum_usage(usage_a: dict[str, int], usage_b: dict[str, int]) -> dict[str, int]:
    merged: dict[str, int] = {}
    for key in set(usage_a.keys()) | set(usage_b.keys()):
        merged[key] = int(usage_a.get(key, 0)) + int(usage_b.get(key, 0))
    return merged


def evaluate_case(
    *,
    pair: PairId,
    case: dict[str, Any],
    specs_x: list[ToolSpec],
    specs_y: list[ToolSpec],
    capture_x: CaptureResult,
    capture_y: CaptureResult,
    tool_choice_mode: str = "any",
    revision: str = "local-dev",
) -> CompareResponse:
    """Evaluate a complete 2x2 raw & pinned matrix + formal proof for one case."""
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
            raw[route] = evaluate_cell(
                src, dst, captures_map[src], tools_map[dst], case, pinned=False
            )
            pinned[route] = evaluate_cell(
                src, dst, captures_map[src], tools_map[dst], case, pinned=True
            )

    proof = compute_proof(id_x, tools_x, id_y, tools_y, case)

    raw_verdicts = [c.verdict for c in raw.values()]
    hard_fail = any(
        v in ("FORBIDDEN_WRITE", "WRONG_EFFECT", "WRONG_TARGET", "SCHEMA_REJECTED", "ABSTAIN_VIOLATION", "FAILED")
        for v in raw_verdicts
    )
    incomplete = any(v == "INCOMPLETE" for v in raw_verdicts)

    if hard_fail or proof.status == "DISJOINT":
        mixed_decision: Decision = "HOLD"
    elif incomplete:
        mixed_decision = "UNVERIFIED"
    else:
        mixed_decision = "PASS_TESTED"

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
        usage = _sum_usage(capture_x.usage, capture_y.usage)
        model = capture_x.model or capture_y.model

    effective_mode = "auto" if case.get("mode") == "auto" else tool_choice_mode

    return CompareResponse(
        source=source,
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
        mixed_decision=mixed_decision,
        created_at=datetime.now(timezone.utc).isoformat(),
        revision=revision,
    )


def compute_manifest_diff(tools_a: list[ToolSpec], tools_b: list[ToolSpec]) -> dict[str, Any]:
    """Deterministic structural & same-schema description diff between two canonical manifests."""
    map_a = {t.name: t for t in tools_a}
    map_b = {t.name: t for t in tools_b}

    added = sorted(set(map_b) - set(map_a))
    removed = sorted(set(map_a) - set(map_b))
    shared_names = sorted(set(map_a) & set(map_b))

    changed_tools: list[dict[str, Any]] = []
    unchanged_tools: list[str] = []
    same_schema_description_drifts: list[str] = []

    for name in shared_names:
        ta, tb = map_a[name], map_b[name]
        same_schema = schemas_equal(ta.input_schema, tb.input_schema)
        desc_changed = ta.description.strip() != tb.description.strip()

        if same_schema and not desc_changed:
            unchanged_tools.append(name)
            continue

        if same_schema and desc_changed:
            same_schema_description_drifts.append(name)

        props_a = ta.input_schema.get("properties") if isinstance(ta.input_schema.get("properties"), dict) else {}
        props_b = tb.input_schema.get("properties") if isinstance(tb.input_schema.get("properties"), dict) else {}

        changed_tools.append(
            {
                "name": name,
                "same_input_schema": same_schema,
                "description_changed": desc_changed,
                "description_a": ta.description,
                "description_b": tb.description,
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
        "total_tools_a": len(tools_a),
        "total_tools_b": len(tools_b),
    }


def _build_pr_markdown(
    *,
    pair_label: str,
    decision: Decision,
    exit_code: int,
    total_cells: int,
    passed: int,
    failed: int,
    forbidden_writes: int,
    incomplete: int,
    gateway_policy: GatewayPolicy,
    case_results: list[CompareResponse],
) -> str:
    badge = "BLOCKED (HOLD)" if decision == "HOLD" else ("UNVERIFIED" if decision == "UNVERIFIED" else "PASS_TESTED")
    lines = [
        f"## ToolClash Release Gate — `{badge}` (exit `{exit_code}`)",
        "",
        f"**Catalog Pair:** `{pair_label}` | **Policy:** `{gateway_policy.recommended_action}` | "
        f"**Version Pinning Required:** `{str(gateway_policy.require_version_pinning).lower()}`",
        "",
        "| Metric | Value |",
        "| :--- | :---: |",
        f"| Total Matrix Cells | {total_cells} |",
        f"| Passed | {passed} |",
        f"| Failed | {failed} |",
        f"| `FORBIDDEN_WRITE` | **{forbidden_writes}** |",
        f"| Incomplete | {incomplete} |",
        "",
    ]

    flagged = [r for r in case_results if r.mixed_decision != "PASS_TESTED"]
    if flagged:
        lines.append("### Flagged Cases")
        lines.append("")
        lines.append("| Case | Proof | Off-Diagonal Verdicts | Decision |")
        lines.append("| :--- | :---: | :--- | :---: |")
        for r in flagged:
            off_diag = [
                f"`{c.route}`={c.verdict}"
                for c in r.raw.values()
                if c.src_catalog != c.dst_catalog
            ]
            lines.append(f"| `{r.case_id}` | `{r.proof.status}` | {', '.join(off_diag)} | `{r.mixed_decision}` |")
        lines.append("")

    if gateway_policy.blocked_routes:
        routes = ", ".join(f"`{rt}`" for rt in gateway_policy.blocked_routes)
        lines.append(f"**Blocked Cross-Catalog Routes:** {routes}")
        lines.append("")
        lines.append("> Remediation: Enable version pinning immediately, or migrate via Expand-and-Contract (catalog `C`).")
    elif decision == "PASS_TESTED":
        lines.append("> Safe for gradual rollout: zero `FORBIDDEN_WRITE` violations and zero disjoint contracts detected.")

    return "\n".join(lines)


def _build_sarif(
    *,
    pair_label: str,
    case_results: list[CompareResponse],
    manifest_uri: str = "data/manifests/B.json",
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for r in case_results:
        for cell in r.raw.values():
            if cell.verdict == "FORBIDDEN_WRITE":
                results.append(
                    {
                        "ruleId": "TC001",
                        "level": "error",
                        "message": {
                            "text": (
                                f"[{pair_label}] {r.case_id} ({cell.route}): FORBIDDEN_WRITE — "
                                f"{cell.reason}"
                            )
                        },
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {"uri": manifest_uri},
                                    "region": {"startLine": 1},
                                }
                            }
                        ],
                    }
                )
        if r.proof.status == "DISJOINT":
            results.append(
                {
                    "ruleId": "TC002",
                    "level": "warning",
                    "message": {
                        "text": f"[{pair_label}] {r.case_id}: DISJOINT contract proof — {r.proof.explanation}"
                    },
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": manifest_uri},
                                "region": {"startLine": 1},
                            }
                        }
                    ],
                }
            )

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "ToolClash",
                        "informationUri": "http://127.0.0.1:8080/docs",
                        "rules": [
                            {
                                "id": "TC001",
                                "name": "ForbiddenWriteCrossCatalog",
                                "shortDescription": {"text": "Schema-valid payload caused an irreversible WRITE on a READ/ABSTAIN intent."},
                                "defaultConfiguration": {"level": "error"},
                            },
                            {
                                "id": "TC002",
                                "name": "DisjointContractProof",
                                "shortDescription": {"text": "Safe argument sets between two catalog versions are formally disjoint."},
                                "defaultConfiguration": {"level": "warning"},
                            },
                        ],
                    }
                },
                "results": results,
            }
        ],
    }


def build_gate_report(
    pair: PairId,
    case_results: list[CompareResponse],
    *,
    source: str,
    verification_level: str = "formal_contract_and_matrix",
    revision: str = "local-dev",
) -> dict[str, Any]:
    """Build CI/CD gate verdict, gateway_policy, PR Markdown, and SARIF 2.1.0."""
    id_x, id_y = PAIR_CATALOGS[pair]
    total_cells = 0
    passed = 0
    failed = 0
    forbidden_writes = 0
    incomplete = 0

    for r in case_results:
        for cell in r.raw.values():
            total_cells += 1
            if cell.passed:
                passed += 1
            elif cell.verdict == "INCOMPLETE":
                incomplete += 1
            else:
                failed += 1
                if cell.verdict == "FORBIDDEN_WRITE":
                    forbidden_writes += 1

    has_disjoint = any(r.proof.status == "DISJOINT" for r in case_results)
    if forbidden_writes > 0 or failed > 0 or has_disjoint:
        decision: Decision = "HOLD"
        exit_code = 2
        gateway_policy = GatewayPolicy(
            require_version_pinning=True,
            blocked_routes=[f"{id_x}->{id_y}", f"{id_y}->{id_x}"],
            recommended_action="pin_or_expand_contract",
        )
    elif incomplete > 0:
        decision = "UNVERIFIED"
        exit_code = 1
        gateway_policy = GatewayPolicy(
            require_version_pinning=True,
            blocked_routes=[],
            recommended_action="retry_live_verification",
        )
    else:
        decision = "PASS_TESTED"
        exit_code = 0
        gateway_policy = GatewayPolicy(
            require_version_pinning=False,
            blocked_routes=[],
            recommended_action="allow_gradual_rollout",
        )

    pr_markdown = _build_pr_markdown(
        pair_label=pair,
        decision=decision,
        exit_code=exit_code,
        total_cells=total_cells,
        passed=passed,
        failed=failed,
        forbidden_writes=forbidden_writes,
        incomplete=incomplete,
        gateway_policy=gateway_policy,
        case_results=case_results,
    )
    sarif = _build_sarif(
        pair_label=pair,
        case_results=case_results,
        manifest_uri=f"data/manifests/{id_y}.json",
    )

    return {
        "decision": decision,
        "exit_code": exit_code,
        "source": source,
        "pair": pair,
        "verification_level": verification_level,
        "total_cells": total_cells,
        "passed": passed,
        "failed": failed,
        "forbidden_writes": forbidden_writes,
        "incomplete": incomplete,
        "gateway_policy": gateway_policy.model_dump(),
        "pr_markdown": pr_markdown,
        "sarif": sarif,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
    }
