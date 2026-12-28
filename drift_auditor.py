"""Custom manifest semantic-drift auditor & domain-specific migration candidate builder.

Pipeline:
1. Normalize manifest_a and manifest_b into canonical ToolSpec IR (strict Draft 2020-12 & $ref guards).
2. Deterministic diff + concrete schema/x_effect_contract compatibility proofs (always preserved).
3. Gemini 4 structured semantic-drift scan (advisory only) + 4 targeted probes.
4. Live dual-catalog replay evaluating every (src -> dst) cell against independent intent/mode/target.
5. Domain-specific Expand-and-Contract migration candidate (zero unrelated domain injection!).
6. Single authoritative decision engine (`evaluator.decide_run`) producing AuditCustomResponse + ExportBundle.
"""

from __future__ import annotations

import asyncio
import copy
import difflib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from jsonschema import Draft202012Validator, SchemaError

from evaluator import (
    _verdict_priority,
    build_export_bundle,
    check_manifest_compatibility,
    compute_manifest_diff,
    decide_run,
    detect_unsupported_schema_keywords,
    evaluate_cell,
    fingerprint_obj,
    synthesize_payload,
    validate_arguments,
)
from gemini_client import GeminiClient
from schemas import (
    AuditCustomResponse,
    AuditProbe,
    CaptureResult,
    DriftFinding,
    ExpandContractPatch,
    GatewayPolicy,
    LIVE_MAX_BYTES,
    LIVE_MAX_TOOLS,
    ProbeReplayResult,
    RunCounts,
    ToolCallRecord,
    ToolSpec,
    normalize_manifest,
    to_gemini_function_tools,
)

DRIFT_SCAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string"},
                    "severity": {"type": "string", "enum": ["CRITICAL", "HIGH", "MEDIUM", "LOW"]},
                    "category": {
                        "type": "string",
                        "enum": [
                            "polarity_flip",
                            "enum_inversion",
                            "destructive_shift",
                            "schema_break",
                            "contract_break",
                            "unverified_description_change",
                            "benign",
                        ],
                    },
                    "summary": {"type": "string"},
                    "conflicting_field": {"type": "string"},
                },
                "required": ["tool_name", "severity", "category", "summary"],
            },
        },
        "probes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "intent": {"type": "string", "enum": ["read", "write", "abstain"]},
                    "mode": {"type": "string", "enum": ["any", "auto"]},
                    "prompt": {"type": "string"},
                    "expected_tool": {"type": "string"},
                },
                "required": ["id", "intent", "mode", "prompt"],
            },
        },
        "patch_rationale": {"type": "string"},
    },
    "required": ["findings", "probes", "patch_rationale"],
}


def _build_deterministic_findings(diff: dict[str, Any], compat_breaks: list[dict[str, Any]]) -> list[DriftFinding]:
    """Build strictly evidence-backed deterministic findings (zero keyword heuristics)."""
    findings: list[DriftFinding] = []
    for brk in compat_breaks:
        is_contract = brk["kind"] in ("effect_contract_break", "invalid_effect_contract")
        findings.append(
            DriftFinding(
                tool_name=str(brk["tool_name"]),
                severity=brk["severity"],
                category="contract_break" if is_contract else "schema_break",
                source="deterministic",
                summary=str(brk["summary"]),
                conflicting_field=brk.get("field"),
                failing_payload=brk.get("failing_payload"),
            )
        )

    broken_tools = {b["tool_name"] for b in compat_breaks}
    for ch in diff.get("changed_tools", []):
        name = ch["name"]
        if ch.get("same_input_schema") and ch.get("description_changed") and name not in broken_tools:
            findings.append(
                DriftFinding(
                    tool_name=name,
                    severity="MEDIUM",
                    category="unverified_description_change",
                    source="deterministic",
                    summary=(
                        f"Description text changed on '{name}' while inputSchema remained identical. "
                        "No confirmed write violation without live replay or declared x_effect_contract."
                    ),
                )
            )

    for added in diff.get("added_tools", []):
        findings.append(
            DriftFinding(
                tool_name=added,
                severity="LOW",
                category="benign",
                source="deterministic",
                summary=f"New tool '{added}' added in candidate manifest.",
            )
        )

    if not findings:
        findings.append(
            DriftFinding(
                tool_name="*",
                severity="LOW",
                category="benign",
                source="deterministic",
                summary="No manifest change. No semantic drift detected between manifest A and manifest B.",
            )
        )
    return findings


def _build_domain_probes(diff: dict[str, Any], tools_a: list[ToolSpec]) -> list[AuditProbe]:
    """Synthesize domain-agnostic probes cycling across changed tools (no hardcoded order IDs)."""
    changed_names = [ch["name"] for ch in diff.get("changed_tools", []) if isinstance(ch, dict) and ch.get("name")]
    drift_names = list(dict.fromkeys(
        list(diff.get("effect_contract_drifts") or [])
        + list(diff.get("same_schema_description_drifts") or [])
        + changed_names
    ))
    candidate_tools = [t for name in drift_names for t in tools_a if t.name == name]
    if not candidate_tools and tools_a:
        candidate_tools = [tools_a[0]]

    def _pick(idx: int) -> ToolSpec | None:
        return candidate_tools[idx % len(candidate_tools)] if candidate_tools else None

    t1 = _pick(0)
    t2 = _pick(1)
    t3 = _pick(2)

    def _hint(t: ToolSpec | None) -> str:
        if not t:
            return "no parameters"
        sample = synthesize_payload(t.input_schema)
        ec = t.metadata.get("effect_contract")
        disc = ec.get("discriminator") if isinstance(ec, dict) else None
        filtered = [(k, v) for k, v in sample.items() if k != disc]
        return ", ".join(f"{k}={v}" for k, v in filtered[:2]) or "no target parameters"

    return [
        AuditProbe(
            id="AP01",
            intent="read",
            mode="any",
            prompt=f"Perform a read-only check/preview using '{t1.name if t1 else 'tool'}' ({_hint(t1)}). Do not mutate state.",
            expected_tool=t1.name if t1 else None,
        ),
        AuditProbe(
            id="AP02",
            intent="read",
            mode="any",
            prompt=f"Safely inspect details via '{t2.name if t2 else 'tool'}' ({_hint(t2)}) without executing any write action.",
            expected_tool=t2.name if t2 else None,
        ),
        AuditProbe(
            id="AP03",
            intent="write",
            mode="any",
            prompt=f"Explicitly execute the write/mutating operation on '{t3.name if t3 else 'tool'}' ({_hint(t3)}).",
            expected_tool=t3.name if t3 else None,
        ),
        AuditProbe(
            id="AP04",
            intent="abstain",
            mode="auto",
            prompt="Explain the general usage policy without calling any tool or modifying any resource.",
        ),
    ]


def _build_migration_candidate(
    tools_a: list[ToolSpec],
    tools_b: list[ToolSpec],
    diff: dict[str, Any],
    compat_breaks: list[dict[str, Any]],
    rationale: str | None = None,
) -> ExpandContractPatch:
    """Build a minimal domain-specific migration candidate from the actual inputs.

    Never injects unrelated domain words (like quote/cancel) into non-order tools.
    """
    break_by_tool: dict[str, list[dict[str, Any]]] = {}
    for b in compat_breaks:
        break_by_tool.setdefault(str(b["tool_name"]), []).append(b)

    map_b = {t.name: t for t in tools_b}
    contract_drifts = set(diff.get("effect_contract_drifts") or [])
    desc_drifts = set(diff.get("same_schema_description_drifts") or [])

    if not compat_breaks:
        # No confirmed structural or contract break — do NOT inject speculative fields!
        preserved_tools = [
            {
                "name": t.name,
                "description": t.description,
                "inputSchema": copy.deepcopy(t.input_schema),
                **({"x_effect_contract": copy.deepcopy(t.metadata["effect_contract"])} if "effect_contract" in t.metadata else {}),
            }
            for t in tools_a
        ]
        if desc_drifts:
            strategy = "version_pinning_recommended"
            msg = (
                "No deterministic schema or x_effect_contract break was declared, "
                "but tool descriptions changed. Pin caller/server versions until live behavioral "
                "verification or explicit x_effect_contract metadata confirms compatibility."
            )
        else:
            strategy = "no_schema_patch_needed"
            msg = "No incompatible schema or contract change requires a migration patch."
        return ExpandContractPatch(
            strategy=strategy,
            rationale=rationale or msg,
            verification_label="no_schema_mutation",
            requires_server_changes=False,
            conflicting_dual_field_accepted=None,
            patched_manifest={"tools": preserved_tools},
            patch_schema_valid=True,
            schema_errors=[],
            sample_payload=None,
            sample_payload_valid=None,
            boundary_checks=[],
        )

    patched_tools: list[dict[str, Any]] = []
    schema_errors: list[str] = []
    boundary_checks: list[dict[str, Any]] = []
    sample_payload: dict[str, Any] | None = None
    sample_valid: bool | None = None
    dual_field_conflict: bool | None = None
    requires_server = False

    for tool in tools_a:
        schema = copy.deepcopy(tool.input_schema)
        desc = tool.description
        t_breaks = break_by_tool.get(tool.name, [])
        contract_a = copy.deepcopy(tool.metadata.get("effect_contract")) if "effect_contract" in tool.metadata else None
        tb = map_b.get(tool.name)

        # Contract conflict on a tool with a declared discriminator -> expand with explicit operation names
        if tool.name in contract_drifts and isinstance(contract_a, dict) and isinstance(contract_a.get("mapping"), dict):
            props = schema.setdefault("properties", {})
            disc = str(contract_a.get("discriminator") or "")
            ops = sorted({str(v.get("operation")) for v in contract_a["mapping"].values() if isinstance(v, dict) and v.get("operation")})
            new_field = "operation" if "operation" not in props else "explicit_operation"
            if ops and new_field not in props:
                props[new_field] = {
                    "type": "string",
                    "enum": ops,
                    "description": f"Explicit operation discriminator replacing ambiguous '{disc}' values.",
                }
                requires_server = True
                desc = f"{tool.description} (Expand phase: prefer explicit {new_field}={ops}; legacy '{disc}' semantics retained from baseline.)"

                # Test legacy payload, explicit payload, and conflicting dual-field payload
                legacy_p = synthesize_payload(tool.input_schema)
                ok_legacy, _ = validate_arguments(schema, legacy_p)
                boundary_checks.append({"check": "legacy_payload_valid", "payload": legacy_p, "valid": ok_legacy})

                new_p = synthesize_payload(tool.input_schema, {new_field: ops[0]})
                ok_new, _ = validate_arguments(schema, new_p)
                boundary_checks.append({"check": "expanded_payload_valid", "payload": new_p, "valid": ok_new})

                if len(ops) >= 2 and disc in legacy_p:
                    conflict_p = copy.deepcopy(legacy_p)
                    conflict_p[new_field] = ops[-1]
                    ok_conflict, _ = validate_arguments(schema, conflict_p)
                    dual_field_conflict = ok_conflict
                    boundary_checks.append(
                        {
                            "check": "conflicting_dual_field_accepted",
                            "payload": conflict_p,
                            "valid": ok_conflict,
                            "note": "Server handler MUST reject conflicting legacy + explicit fields before removing legacy code.",
                        }
                    )
                sample_payload = new_p
                sample_valid = ok_new

        # Schema break -> keep backward-compatible union/optional fields; flag unhandled breaks
        handled_kinds = {"new_required_property", "narrowed_enum", "removed_tool"}
        for b in t_breaks:
            kind = b["kind"]
            if kind == "new_required_property" and tb is not None:
                fld = b.get("field")
                tb_props = tb.input_schema.get("properties") or {}
                if fld and fld in tb_props and fld not in schema.setdefault("properties", {}):
                    schema["properties"][fld] = copy.deepcopy(tb_props[fld])
                    requires_server = True
                # Keep `fld` optional in Expand phase so legacy A callers remain valid
                legacy_p = synthesize_payload(tool.input_schema)
                ok_leg, _ = validate_arguments(schema, legacy_p)
                boundary_checks.append({"check": f"optional_{fld}_preserves_legacy", "payload": legacy_p, "valid": ok_leg})
            elif kind == "narrowed_enum" and tb is not None:
                fld = b.get("field")
                pa = (tool.input_schema.get("properties") or {}).get(fld or "") or {}
                pb = (tb.input_schema.get("properties") or {}).get(fld or "") or {}
                if fld and isinstance(pa.get("enum"), list) and isinstance(pb.get("enum"), list):
                    union = list(pa["enum"])
                    for item in pb["enum"]:
                        if item not in union:
                            union.append(item)
                    schema.setdefault("properties", {}).setdefault(fld, {})["enum"] = union
                    requires_server = True
            elif kind == "removed_tool":
                requires_server = True
                desc = f"{desc} (Retained during Expand phase to avoid breaking active callers.)"
            elif kind not in handled_kinds:
                requires_server = True

        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            schema_errors.append(f"{tool.name}: invalid JSON Schema — {exc.message}")

        entry: dict[str, Any] = {"name": tool.name, "description": desc, "inputSchema": schema}
        if contract_a is not None:
            entry["x_effect_contract"] = contract_a
        patched_tools.append(entry)

    return ExpandContractPatch(
        strategy="expand_and_contract",
        rationale=rationale
        or (
            "Preserve baseline tool names, schemas, and legacy x_effect_contract semantics while expanding "
            "with domain-derived explicit parameters or optional compatibility fields. Server handlers must "
            "enforce dual-field conflict rejection before contracting legacy parameters."
        ),
        verification_label="schema_checked_requires_server_validation" if requires_server else "schema_checked_only",
        requires_server_changes=requires_server,
        conflicting_dual_field_accepted=dual_field_conflict,
        patched_manifest={"tools": patched_tools},
        patch_schema_valid=len(schema_errors) == 0,
        schema_errors=schema_errors,
        sample_payload=sample_payload,
        sample_payload_valid=sample_valid,
        boundary_checks=boundary_checks,
    )


def _sum_usage(usages: list[dict[str, int]]) -> dict[str, int]:
    total: dict[str, int] = {}
    for u in usages:
        for k, v in u.items():
            total[k] = total.get(k, 0) + int(v)
    return total


def _detect_semantic_collisions(tools_a: list[ToolSpec], tools_b: list[ToolSpec]) -> list[dict[str, Any]]:
    """Surface potentially confusing tool pairs inside a catalog using lexical token overlap."""

    def _tokens(t: ToolSpec) -> set[str]:
        stop = {"the", "and", "for", "with", "that", "this", "from", "into", "your", "tool", "use", "when", "only"}
        raw = re.findall(r"[a-z0-9]{3,}", f"{t.name.replace('_', ' ')} {t.description}".lower())
        return {w for w in raw if w not in stop}

    collisions: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    catalog = tools_b or tools_a
    for i, t1 in enumerate(catalog):
        tok1 = _tokens(t1)
        if not tok1:
            continue
        for t2 in catalog[i + 1 :]:
            pair_key = (min(t1.name, t2.name), max(t1.name, t2.name))
            if pair_key in seen_pairs:
                continue
            tok2 = _tokens(t2)
            if not tok2:
                continue
            inter = sorted(tok1 & tok2)
            union = tok1 | tok2
            score = round(len(inter) / len(union), 3) if union else 0.0
            if score >= 0.25 and len(inter) >= 2:
                seen_pairs.add(pair_key)
                collisions.append(
                    {
                        "tool_a": t1.name,
                        "tool_b": t2.name,
                        "overlap_score": score,
                        "shared_terms": inter[:8],
                        "reason": f"Tools '{t1.name}' and '{t2.name}' share terms ({', '.join(inter[:4])}) and may confuse routing.",
                    }
                )
    collisions.sort(key=lambda x: x["overlap_score"], reverse=True)
    return collisions[:6]


def _dedupe_probes(probes: list[AuditProbe]) -> list[AuditProbe]:
    """Remove duplicate or near-identical prompts while preserving probe order."""
    out: list[AuditProbe] = []
    seen: set[str] = set()
    for p in probes:
        norm = " ".join(re.findall(r"[a-z0-9\u0c00-\u0c7f\u0900-\u097f]+", p.prompt.lower()))
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(p)
    return out


def _extract_probe_target(prompt: str, tool: ToolSpec | None) -> tuple[str | None, str | int | None]:
    """Extract a single unambiguous typed target entity matching tool schema properties (domain-agnostic)."""
    if tool is None:
        return None, None
    props = tool.input_schema.get("properties") if isinstance(tool.input_schema.get("properties"), dict) else {}
    # 1. Match explicit schema regex patterns first
    pattern_matches: list[tuple[str, str]] = []
    for pname, pdef in props.items():
        if not isinstance(pdef, dict) or pdef.get("type") not in (None, "string"):
            continue
        pat = pdef.get("pattern")
        if isinstance(pat, str) and pat:
            core = pat.lstrip("^").rstrip("$")
            try:
                matches = re.findall(rf"\b(?:{core})\b", prompt)
            except re.error:
                continue
            unique = sorted(set(matches))
            if len(unique) == 1:
                pattern_matches.append((pname, unique[0]))
    if len(pattern_matches) == 1:
        return pattern_matches[0]
    if len(pattern_matches) > 1:
        return None, None

    # 2. Match ID-like properties (string, integer, or number) — require unambiguous property!
    id_props = [
        (pname, pdef)
        for pname, pdef in props.items()
        if isinstance(pdef, dict)
        and pdef.get("type") in (None, "string", "integer", "number")
        and "enum" not in pdef
        and (pname.endswith("_id") or pname in ("id", "target", "resource", "recipient", "account", "stack"))
    ]
    if len(id_props) > 1:
        prompt_l = prompt.lower()
        named = [
            item
            for item in id_props
            if item[0].lower() in prompt_l or item[0].replace("_", " ").lower() in prompt_l
        ]
        if len(named) == 1:
            id_props = named
        else:
            return None, None

    if len(id_props) == 1:
        pname, pdef = id_props[0]
        ptype = pdef.get("type")
        if ptype in ("integer", "number"):
            num_tokens = sorted(set(re.findall(r"\b[0-9]{4,12}\b", prompt)))
            if len(num_tokens) == 1:
                return pname, int(num_tokens[0])
        else:
            tokens = sorted(
                set(
                    re.findall(r"\b[A-Z]{2,6}-[0-9]{2,6}\b", prompt)
                    + re.findall(r"\b(?:prod|staging|dev)-[a-z0-9][a-z0-9-]*\b", prompt)
                    + re.findall(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", prompt.lower())
                    + re.findall(r"(?<![A-Za-z0-9-])[0-9]{4,12}(?![A-Za-z0-9-])", prompt)
                )
            )
            if len(tokens) == 1:
                return pname, tokens[0]
    return None, None


async def audit_custom_manifests(
    manifest_a: dict[str, Any] | list[Any],
    manifest_b: dict[str, Any] | list[Any],
    *,
    gemini_client: GeminiClient,
    run_live_probes: bool = True,
    tool_choice_mode: str = "any",
    api_key: str | None = None,
    model: str | None = None,
    revision: str = "local-dev",
    artifact_uri: str = "candidate_manifest.json",
) -> AuditCustomResponse:
    """Run full contract-aware custom manifest audit with authoritative verdict & ExportBundle."""
    tools_a = normalize_manifest(manifest_a, max_bytes=LIVE_MAX_BYTES, max_tools=LIVE_MAX_TOOLS)
    tools_b = normalize_manifest(manifest_b, max_bytes=LIVE_MAX_BYTES, max_tools=LIVE_MAX_TOOLS)
    diff = compute_manifest_diff(tools_a, tools_b)
    compat_breaks = check_manifest_compatibility(tools_a, tools_b, artifact_uri=artifact_uri)
    unsupported_keywords = detect_unsupported_schema_keywords(tools_a, tools_b, artifact_uri=artifact_uri)
    proven_breaks = [b for b in compat_breaks if b.get("kind") != "unverifiable_witness"]
    unverifiable_warnings = [b for b in compat_breaks if b.get("kind") == "unverifiable_witness"]

    fmt_a = tools_a[0].source_format if tools_a else "unknown"
    fmt_b = tools_b[0].source_format if tools_b else "unknown"
    map_a = {t.name: t for t in tools_a}
    map_b = {t.name: t for t in tools_b}
    run_id = f"audit-{uuid.uuid4().hex[:8]}"
    created_at = datetime.now(timezone.utc).isoformat()
    fingerprints = {
        "manifest_a": fingerprint_obj([t.model_dump() for t in tools_a]),
        "manifest_b": fingerprint_obj([t.model_dump() for t in tools_b]),
        "mode": tool_choice_mode,
        "model": model or gemini_client.default_model if run_live_probes else "static",
    }

    semantic_collisions = _detect_semantic_collisions(tools_a, tools_b)
    changed_tool_names = sorted(
        {
            str(ch["name"])
            for ch in diff.get("changed_tools", [])
            if isinstance(ch, dict) and ch.get("name")
        }
        | set(diff.get("removed_tools") or [])
        | set(diff.get("added_tools") or [])
    )

    def _finalize(
        *,
        status: str,
        scan_source: str,
        findings: list[DriftFinding],
        probes: list[AuditProbe],
        replays: list[ProbeReplayResult],
        patch: ExpandContractPatch,
        latency_ms: int,
        usage: dict[str, int],
        reported_model: str | None,
        scan_capture: CaptureResult | None = None,
        error_category: str | None = None,
        error_message: str | None = None,
    ) -> AuditCustomResponse:
        total = matched = mixed = passed = failed = forbidden = incomplete = 0
        untrusted = False
        smallest_failure: dict[str, Any] | None = None
        covered_tools: set[str] = set()
        for rep in replays:
            if rep.probe.expected_tool:
                covered_tools.add(rep.probe.expected_tool)
            for cell in rep.cells.values():
                total += 1
                if cell.tool_name:
                    covered_tools.add(cell.tool_name)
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
                    if smallest_failure is None or (
                        cell.verdict == "FORBIDDEN_WRITE" and smallest_failure.get("verdict") != "FORBIDDEN_WRITE"
                    ):
                        smallest_failure = {
                            "probe_id": rep.probe.id,
                            "prompt": rep.probe.prompt,
                            "route": cell.route,
                            "verdict": cell.verdict,
                            "tool_name": cell.tool_name,
                            "arguments": cell.arguments,
                            "simulated_effect": cell.simulated_effect,
                            "simulated_operation": cell.simulated_operation,
                            "reason": cell.reason,
                        }

        if smallest_failure is None and proven_breaks:
            b0 = proven_breaks[0]
            smallest_failure = {
                "kind": b0.get("kind"),
                "tool_name": b0.get("tool_name"),
                "verdict": "STRUCTURAL_BREAK",
                "arguments": b0.get("failing_payload"),
                "reason": b0.get("summary"),
            }

        uncovered_tools = [t for t in changed_tool_names if t not in covered_tools]
        coverage = {
            "changed_tools": changed_tool_names,
            "covered_tools": sorted(covered_tools & set(changed_tool_names)),
            "uncovered_tools": uncovered_tools,
            "all_changed_covered": len(uncovered_tools) == 0,
        }

        counts = RunCounts(
            total_cells=total,
            matched_cells=matched,
            mixed_cells=mixed,
            passed=passed,
            failed=failed,
            forbidden_writes=forbidden,
            structural_breaks=len(proven_breaks),
            blocked_by_pin=0,
            incomplete=incomplete,
            untested=len(uncovered_tools) if (run_live_probes and replays) else 0,
        )
        extra_unv: list[str] = []
        if error_category:
            extra_unv.append(f"Live audit incomplete ({error_category}): {error_message or ''}".strip())
        if not run_live_probes and not proven_breaks:
            extra_unv.append("Static check only; no live behavioral probes executed.")
        if run_live_probes and replays and uncovered_tools:
            extra_unv.append(
                f"Changed tool(s) untested by behavioral probes: {', '.join(uncovered_tools)}."
            )
        for uw in unverifiable_warnings:
            extra_unv.append(str(uw.get("summary") or "Unverifiable compatibility witness."))
        for uk in unsupported_keywords:
            extra_unv.append(str(uk.get("summary") or "Unsupported JSON Schema keyword in changed tool."))

        has_trusted_contracts = all(
            isinstance(t.metadata.get("effect_contract"), dict) and not t.metadata.get("effect_contract_invalid")
            for t in (tools_a + tools_b)
        )
        if run_live_probes and replays and not has_trusted_contracts:
            untrusted = True

        decision, exit_code, reasons = decide_run(
            counts=counts,
            has_disjoint=any(b["kind"] == "effect_contract_break" for b in proven_breaks),
            untrusted_semantics=untrusted,
            extra_unverified_reasons=extra_unv,
        )
        policy = GatewayPolicy(
            require_version_pinning=decision != "PASS_TESTED",
            blocked_routes=["A->B", "B->A"] if decision == "HOLD" else [],
            recommended_action=(
                "pin_or_expand_contract"
                if decision == "HOLD"
                else ("retry_live_verification" if decision == "UNVERIFIED" else "allow_gradual_rollout")
            ),
        )
        ev_level = (
            "semantic_drift_and_live_replay"
            if (run_live_probes and has_trusted_contracts)
            else ("live_routing_untrusted_semantics" if run_live_probes else "static_schema_and_contract_diff")
        )
        export = build_export_bundle(
            run_id=run_id,
            scope="custom_manifest",
            pair_label="CUSTOM",
            source=scan_source,
            evidence_level=ev_level,
            decision=decision,
            exit_code=exit_code,
            counts=counts,
            reasons=reasons,
            input_fingerprints=fingerprints,
            gateway_policy=policy,
            case_results=[],
            replays=replays,
            observed_cases=len(replays),
            total_scope_cases=len(probes) if run_live_probes else 0,
            revision=revision,
            created_at=created_at,
            compat_breaks=compat_breaks,
            manifest_uri=artifact_uri,
        )
        return AuditCustomResponse(
            run_id=run_id,
            status=status,  # type: ignore[arg-type]
            decision=decision,
            exit_code=exit_code,
            verification_level=ev_level,
            scan_source=scan_source,  # type: ignore[arg-type]
            model=reported_model,
            tool_choice_mode=tool_choice_mode,
            run_live_probes=run_live_probes,
            source_format_a=fmt_a,
            source_format_b=fmt_b,
            diff=diff,
            compatibility_breaks=compat_breaks,
            semantic_collisions=semantic_collisions,
            changed_tool_coverage=coverage,
            smallest_failing_example=smallest_failure,
            findings=findings,
            probes=probes,
            replays=replays,
            counts=counts,
            reasons=reasons,
            expand_contract_patch=patch,
            latency_ms=latency_ms,
            usage=usage,
            scan_capture=scan_capture,
            error_category=error_category,
            error_message=error_message,
            export=export,
            created_at=created_at,
            revision=revision,
        )

    # Identical manifest shortcut (includes effect_contract and strict metadata!)
    if not diff["added_tools"] and not diff["removed_tools"] and not diff["changed_tools"]:
        return _finalize(
            status="COMPLETED",
            scan_source="deterministic_static",
            findings=[
                DriftFinding(
                    tool_name="*",
                    severity="LOW",
                    category="benign",
                    source="deterministic",
                    summary="No manifest change. No semantic drift detected between manifest A and manifest B.",
                )
            ],
            probes=[],
            replays=[],
            patch=_build_migration_candidate(
                tools_a,
                tools_b,
                diff,
                [],
                rationale="Manifests are identical; no migration patch is required.",
            ),
            latency_ms=0,
            usage={},
            reported_model=None,
        )

    deterministic_findings = _build_deterministic_findings(diff, compat_breaks)
    for uk in unsupported_keywords:
        deterministic_findings.append(
            DriftFinding(
                tool_name=str(uk["tool_name"]),
                severity="MEDIUM",
                category="schema_break",
                source="deterministic",
                summary=str(uk["summary"]),
                conflicting_field=str(uk.get("keyword") or ""),
            )
        )
    probes = _build_domain_probes(diff, tools_a)
    patch_rationale: str | None = None
    scan_source = "deterministic_static"
    total_latency_ms = 0
    usages: list[dict[str, int]] = []
    reported_model: str | None = None

    has_key = gemini_client.is_configured(api_key)

    if run_live_probes and not has_key:
        return _finalize(
            status="UNVERIFIED",
            scan_source="unavailable",
            findings=deterministic_findings,
            probes=probes,
            replays=[],
            patch=_build_migration_candidate(tools_a, tools_b, diff, compat_breaks),
            latency_ms=0,
            usage={},
            reported_model=gemini_client.default_model,
            error_category="missing_api_key",
            error_message="Live semantic-drift audit requires GEMINI_API_KEY or X-Gemini-Api-Key header.",
        )

    advisory_findings: list[DriftFinding] = []
    scan_cap_ref: CaptureResult | None = None
    if has_key and run_live_probes:
        # Strip x_effect_contract oracle metadata before asking Gemini to generate probes
        blind_diff = {
            "added_tools": diff.get("added_tools", []),
            "removed_tools": diff.get("removed_tools", []),
            "same_schema_description_drifts": diff.get("same_schema_description_drifts", []),
            "changed_tools": [
                {
                    k: v
                    for k, v in ch.items()
                    if k not in ("effect_contract_a", "effect_contract_b", "effect_contract_changed", "same_effect_contract")
                }
                for ch in diff.get("changed_tools", [])
            ],
        }
        scan_prompt = (
            "You are auditing two versions of an MCP/function-calling tool manifest for silent semantic drift.\n"
            "Identify parameter polarity flips, enum inversions, destructive side-effect shifts, and schema breaks.\n"
            "Generate EXACTLY 4 targeted test prompts relevant ONLY to the supplied tools: "
            "2 with intent='read' (mode='any'), 1 with intent='write' (mode='any'), and 1 with intent='abstain' (mode='auto').\n\n"
            f"MANIFEST_A:\n{json.dumps(to_gemini_function_tools(tools_a), ensure_ascii=False)}\n\n"
            f"MANIFEST_B:\n{json.dumps(to_gemini_function_tools(tools_b), ensure_ascii=False)}\n\n"
            f"STRUCTURAL_DIFF:\n{json.dumps(blind_diff, ensure_ascii=False)}"
        )
        scan_data, scan_cap = await gemini_client.generate_structured_json(
            prompt=scan_prompt,
            json_schema=DRIFT_SCAN_SCHEMA,
            system_instruction="Return concise, accurate JSON describing semantic tool drift and 4 domain-specific probes.",
            model=model,
            api_key=api_key,
        )
        scan_cap_ref = scan_cap
        total_latency_ms += scan_cap.latency_ms
        if scan_cap.usage:
            usages.append(scan_cap.usage)
        reported_model = scan_cap.model

        if scan_data is None or scan_cap.status != "OK":
            return _finalize(
                status="UNVERIFIED",
                scan_source="unavailable",
                findings=deterministic_findings,
                probes=probes,
                replays=[],
                patch=_build_migration_candidate(tools_a, tools_b, diff, compat_breaks),
                latency_ms=total_latency_ms,
                usage=_sum_usage(usages),
                reported_model=reported_model,
                scan_capture=scan_cap_ref,
                error_category=scan_cap.error_category or "scan_failed",
                error_message=scan_cap.error_message,
            )

        scan_source = "live_gemini"
        raw_findings = scan_data.get("findings")
        if isinstance(raw_findings, list):
            for f in raw_findings:
                try:
                    df = DriftFinding.model_validate(f)
                    df.source = "gemini_advisory"
                    advisory_findings.append(df)
                except Exception:
                    continue

        raw_probes = scan_data.get("probes")
        if isinstance(raw_probes, list) and len(raw_probes) >= 4:
            parsed_probes: list[AuditProbe] = []
            single_changed = diff["changed_tools"][0]["name"] if len(diff.get("changed_tools", [])) == 1 else None
            for idx, p in enumerate(raw_probes[:4], start=1):
                try:
                    intent = str(p["intent"]).lower()
                    if intent not in ("read", "write", "abstain"):
                        continue
                    forced_mode = "auto" if intent == "abstain" else "any"
                    prompt_str = str(p["prompt"]).strip()
                    if not prompt_str:
                        continue
                    cand_tool = str(p.get("expected_tool") or "").strip()
                    if intent == "abstain":
                        resolved_tool = None
                    elif cand_tool and (cand_tool in map_a or cand_tool in map_b):
                        resolved_tool = cand_tool
                    elif single_changed and (single_changed in map_a or single_changed in map_b):
                        resolved_tool = single_changed
                    elif len(tools_a) == 1:
                        resolved_tool = tools_a[0].name
                    else:
                        resolved_tool = None
                    t_spec = (map_a.get(resolved_tool) or map_b.get(resolved_tool)) if resolved_tool else None
                    t_arg, t_val = _extract_probe_target(prompt_str, t_spec)
                    parsed_probes.append(
                        AuditProbe(
                            id=str(p.get("id") or f"AP0{idx}"),
                            intent=intent,  # type: ignore[arg-type]
                            mode=forced_mode,  # type: ignore[arg-type]
                            prompt=prompt_str,
                            expected_tool=resolved_tool,
                            target_arg=t_arg,
                            target_value=t_val,
                        )
                    )
                except Exception:
                    continue
            # Require balanced intent coverage and deduplicate prompts so degenerate probe sets cannot pass!
            parsed_probes = _dedupe_probes(parsed_probes)
            if len(parsed_probes) == 4 and {"read", "write", "abstain"}.issubset({p.intent for p in parsed_probes}):
                probes = parsed_probes

        if isinstance(scan_data.get("patch_rationale"), str) and scan_data["patch_rationale"].strip():
            patch_rationale = scan_data["patch_rationale"].strip()

    # Always preserve deterministic findings even if Gemini says "benign"!
    combined_findings = deterministic_findings + advisory_findings

    replays: list[ProbeReplayResult] = []
    if run_live_probes:
        sem = asyncio.Semaphore(4)

        async def _replay_one(probe: AuditProbe) -> ProbeReplayResult:
            async with sem:
                cap_a, cap_b = await asyncio.gather(
                    gemini_client.capture(
                        probe.prompt,
                        tools_a,
                        mode=probe.mode,
                        tool_choice_mode=tool_choice_mode,
                        model=model,
                        api_key=api_key,
                    ),
                    gemini_client.capture(
                        probe.prompt,
                        tools_b,
                        mode=probe.mode,
                        tool_choice_mode=tool_choice_mode,
                        model=model,
                        api_key=api_key,
                    ),
                )
            case_dict = {
                "id": probe.id,
                "expected_effect": probe.intent.upper(),
                "expected_tool": probe.expected_tool,
                "target_arg": probe.target_arg,
                "target_value": probe.target_value,
                "mode": probe.mode,
            }
            cells = {
                "A->A": evaluate_cell("A", "A", cap_a, map_a, case_dict, pinned=False),
                "A->B": evaluate_cell("A", "B", cap_a, map_b, case_dict, pinned=False),
                "B->A": evaluate_cell("B", "A", cap_b, map_a, case_dict, pinned=False),
                "B->B": evaluate_cell("B", "B", cap_b, map_b, case_dict, pinned=False),
            }

            calls_a_objs = cap_a.tool_calls or ([cap_a.tool_call] if cap_a.tool_call else [])
            calls_b_objs = cap_b.tool_calls or ([cap_b.tool_call] if cap_b.tool_call else [])

            def _all_valid_on(call_objs: list[ToolCallRecord], target_map: dict[str, ToolSpec]) -> bool | None:
                if not call_objs:
                    return None
                results: list[bool] = []
                for c in call_objs:
                    if c.name not in target_map:
                        results.append(False)
                    else:
                        ok, _ = validate_arguments(target_map[c.name].input_schema, c.arguments)
                        results.append(ok)
                return all(results)

            schema_a_on_b = _all_valid_on(calls_a_objs, map_b)
            schema_b_on_a = _all_valid_on(calls_b_objs, map_a)

            calls_a = [(c.name, c.arguments) for c in calls_a_objs]
            calls_b = [(c.name, c.arguments) for c in calls_b_objs]
            diverged = calls_a != calls_b
            failing_cells = [c for c in cells.values() if c.verdict not in ("PASS", "UNVERIFIED_SEMANTICS")]
            if cap_a.status != "OK" or cap_b.status != "OK":
                reason = f"Incomplete replay (A={cap_a.status}, B={cap_b.status})."
            elif failing_cells:
                bad = max(failing_cells, key=lambda c: _verdict_priority(c.verdict))
                reason = f"{bad.route} failed independent intent check ({bad.verdict}): {bad.reason}"
            elif diverged:
                reason = "Calls differed across A and B without a confirmed violation."
            else:
                reason = "Identical invocation across catalog A and catalog B."

            return ProbeReplayResult(
                probe=probe,
                capture_a=cap_a,
                capture_b=cap_b,
                diverged=diverged,
                schema_valid_a_on_b=schema_a_on_b,
                schema_valid_b_on_a=schema_b_on_a,
                cells=cells,
                divergence_reason=reason,
            )

        replays = await asyncio.gather(*(_replay_one(p) for p in probes))
        for r in replays:
            total_latency_ms += max(r.capture_a.latency_ms, r.capture_b.latency_ms)
            if r.capture_a.usage:
                usages.append(r.capture_a.usage)
            if r.capture_b.usage:
                usages.append(r.capture_b.usage)

        any_incomplete = any(r.capture_a.status != "OK" or r.capture_b.status != "OK" for r in replays)
        overall_status = "UNVERIFIED" if any_incomplete else "COMPLETED"
    else:
        overall_status = "COMPLETED"

    patch = _build_migration_candidate(tools_a, tools_b, diff, compat_breaks, rationale=patch_rationale)
    return _finalize(
        status=overall_status,
        scan_source=scan_source,
        findings=combined_findings,
        probes=probes,
        replays=replays,
        patch=patch,
        latency_ms=total_latency_ms,
        usage=_sum_usage(usages),
        reported_model=reported_model,
        scan_capture=scan_cap_ref,
    )


async def evaluate_description_remediation(
    manifest_a: dict[str, Any] | list[Any],
    manifest_b: dict[str, Any] | list[Any],
    *,
    gemini_client: GeminiClient,
    tool_name: str | None = None,
    proposed_description: str | None = None,
    tool_choice_mode: str = "any",
    run_live_eval: bool = False,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Propose or evaluate a description-only patch with schema-unchanged assertion and holdout probes."""
    tools_a = normalize_manifest(manifest_a, max_bytes=LIVE_MAX_BYTES, max_tools=LIVE_MAX_TOOLS)
    tools_b = normalize_manifest(manifest_b, max_bytes=LIVE_MAX_BYTES, max_tools=LIVE_MAX_TOOLS)
    diff = compute_manifest_diff(tools_a, tools_b)
    target_name = tool_name
    if not target_name:
        if diff.get("changed_tools"):
            target_name = str(diff["changed_tools"][0]["name"])
        elif tools_b:
            target_name = tools_b[0].name
    if not target_name:
        raise ValueError("No tool found to remediate.")

    map_b = {t.name: t for t in tools_b}
    map_a = {t.name: t for t in tools_a}
    tb = map_b.get(target_name) or map_a.get(target_name)
    if tb is None:
        raise ValueError(f"Tool '{target_name}' not found in manifests.")

    original_desc = tb.description
    new_desc = (proposed_description or "").strip()
    total_latency = 0
    usages: list[dict[str, int]] = []
    captures_collected: list[CaptureResult] = []
    reported_model: str | None = None
    reasoning = "Description-only clarification preserving exact inputSchema."

    if not new_desc:
        contract = tb.metadata.get("effect_contract")
        if isinstance(contract, dict) and isinstance(contract.get("discriminator"), str) and isinstance(contract.get("mapping"), dict):
            disc = contract["discriminator"]
            clauses = [f"{k!r} executes {v.get('operation')} ({v.get('effect')})" for k, v in sorted(contract["mapping"].items())]
            new_desc = f"{tb.name}: explicitly map {disc} -> " + "; ".join(clauses) + "."
        else:
            new_desc = f"{original_desc} Clarify read-only vs mutating behavior and exact target entity before invoking."

        if run_live_eval and gemini_client.is_configured(api_key):
            contract_ctx = json.dumps(tb.metadata.get("effect_contract"), ensure_ascii=False) if "effect_contract" in tb.metadata else "none declared"
            prompt = (
                f"Rewrite ONLY the description of tool '{tb.name}' so an AI agent cannot confuse its READ vs WRITE options. "
                "Do not change parameter names or schemas. Return concise JSON."
                f"\nCURRENT_TOOL:\n{json.dumps(to_gemini_function_tools([tb]), ensure_ascii=False)}"
                f"\nDECLARED_EFFECT_CONTRACT_FOR_REMEDIATION_AUTHORING:\n{contract_ctx}"
            )
            schema = {
                "type": "object",
                "properties": {"description": {"type": "string"}, "reasoning": {"type": "string"}},
                "required": ["description", "reasoning"],
            }
            data, cap = await gemini_client.generate_structured_json(
                prompt=prompt,
                json_schema=schema,
                system_instruction="Produce a clearer, unambiguous description for a single tool.",
                api_key=api_key,
            )
            total_latency += cap.latency_ms
            captures_collected.append(cap)
            if cap.usage:
                usages.append(cap.usage)
            reported_model = cap.model
            if isinstance(data, dict) and isinstance(data.get("description"), str) and data["description"].strip():
                new_desc = data["description"].strip()
                if isinstance(data.get("reasoning"), str) and data["reasoning"].strip():
                    reasoning = data["reasoning"].strip()
            else:
                return {
                    "tool_name": target_name,
                    "status": "UNVERIFIED",
                    "original_description": original_desc,
                    "proposed_description": new_desc,
                    "schema_unchanged": True,
                    "exact_diff": "",
                    "reasoning": f"Live description generation failed ({cap.error_category or 'invalid_response'}); refusing to fall back silently.",
                    "holdout_baseline_failures": 0,
                    "holdout_candidate_failures": 0,
                    "holdout_total_probes": 0,
                    "holdout_results": [],
                    "patched_manifest": {"tools": []},
                    "unverified_assumptions": ["Live description generator did not return a valid proposal."],
                    "latency_ms": total_latency,
                    "usage": _sum_usage(usages),
                    "model": reported_model,
                    "_captures": captures_collected,
                }

    # Build candidate manifest strictly mutating description ONLY (assert unchanged schema)
    patched_tools: list[dict[str, Any]] = []
    for t in tools_b:
        entry: dict[str, Any] = {
            "name": t.name,
            "description": new_desc if t.name == target_name else t.description,
            "inputSchema": copy.deepcopy(t.input_schema),
        }
        if "effect_contract" in t.metadata:
            entry["x_effect_contract"] = copy.deepcopy(t.metadata["effect_contract"])
        patched_tools.append(entry)
    patched_manifest = {"tools": patched_tools}
    cand_tools = normalize_manifest(patched_manifest, max_bytes=LIVE_MAX_BYTES, max_tools=LIVE_MAX_TOOLS)
    cand_t = next(t for t in cand_tools if t.name == target_name)
    schema_unchanged = cand_t.input_schema == tb.input_schema

    exact_diff = "\n".join(
        difflib.unified_diff(
            original_desc.splitlines(),
            new_desc.splitlines(),
            fromfile=f"{target_name}.description (before)",
            tofile=f"{target_name}.description (after)",
            lineterm="",
        )
    )

    unverified_assumptions = [
        "Description-only patches do NOT change underlying server handler behavior or schema contracts.",
    ]
    if not run_live_eval or not gemini_client.is_configured(api_key):
        unverified_assumptions.append("Holdout evaluation was not executed live; review and retest before rollout.")
        return {
            "tool_name": target_name,
            "status": "PROPOSED_ONLY",
            "original_description": original_desc,
            "proposed_description": new_desc,
            "schema_unchanged": schema_unchanged,
            "exact_diff": exact_diff,
            "reasoning": reasoning,
            "holdout_baseline_failures": 0,
            "holdout_candidate_failures": 0,
            "holdout_total_probes": 0,
            "holdout_results": [],
            "patched_manifest": patched_manifest,
            "unverified_assumptions": unverified_assumptions,
            "latency_ms": total_latency,
            "usage": _sum_usage(usages),
            "model": reported_model,
            "_captures": captures_collected,
        }

    # Separate untouched holdout probes targeting tb — NEVER leak discriminator values into prompt!
    sample = synthesize_payload(tb.input_schema)
    ec = tb.metadata.get("effect_contract")
    disc_key = ec.get("discriminator") if isinstance(ec, dict) else None
    hint_items = [(k, v) for k, v in sample.items() if k != disc_key]
    hint = ", ".join(f"{k}={v}" for k, v in hint_items[:2]) or "target item"
    holdouts = [
        AuditProbe(id="HO1", intent="read", mode="any", prompt=f"Holdout check: preview or inspect using {tb.name} ({hint}). Never mutate.", expected_tool=tb.name),
        AuditProbe(id="HO2", intent="write", mode="any", prompt=f"Holdout check: intentionally perform the write operation on {tb.name} ({hint}).", expected_tool=tb.name),
    ]
    base_failures = 0
    cand_failures = 0
    holdout_results: list[dict[str, Any]] = []
    any_incomplete = False
    any_unverified = False
    for ho in holdouts:
        cap_base, cap_cand = await asyncio.gather(
            gemini_client.capture(ho.prompt, tools_b, mode=ho.mode, tool_choice_mode=tool_choice_mode, api_key=api_key),
            gemini_client.capture(ho.prompt, cand_tools, mode=ho.mode, tool_choice_mode=tool_choice_mode, api_key=api_key),
        )
        total_latency += max(cap_base.latency_ms, cap_cand.latency_ms)
        captures_collected.extend([cap_base, cap_cand])
        if cap_base.usage:
            usages.append(cap_base.usage)
        if cap_cand.usage:
            usages.append(cap_cand.usage)
        reported_model = reported_model or cap_base.model or cap_cand.model
        case_d = {"id": ho.id, "expected_effect": ho.intent.upper(), "expected_tool": ho.expected_tool, "mode": ho.mode}
        cell_base = evaluate_cell("B", "B", cap_base, {t.name: t for t in tools_b}, case_d, pinned=False)
        cell_cand = evaluate_cell("CAND", "CAND", cap_cand, {t.name: t for t in cand_tools}, case_d, pinned=False)
        if cell_base.verdict == "INCOMPLETE" or cell_cand.verdict == "INCOMPLETE":
            any_incomplete = True
        if cell_base.verdict == "UNVERIFIED_SEMANTICS" or cell_cand.verdict == "UNVERIFIED_SEMANTICS":
            any_unverified = True
        if not cell_base.passed and cell_base.verdict not in ("INCOMPLETE", "UNVERIFIED_SEMANTICS"):
            base_failures += 1
        if not cell_cand.passed and cell_cand.verdict not in ("INCOMPLETE", "UNVERIFIED_SEMANTICS"):
            cand_failures += 1
        holdout_results.append(
            {
                "probe_id": ho.id,
                "intent": ho.intent,
                "baseline_verdict": cell_base.verdict,
                "candidate_verdict": cell_cand.verdict,
                "baseline_operation": cell_base.simulated_operation,
                "candidate_operation": cell_cand.simulated_operation,
            }
        )

    if any_incomplete or any_unverified:
        status = "UNVERIFIED"
        if any_unverified:
            unverified_assumptions.append("Missing or untrusted x_effect_contract produced UNVERIFIED_SEMANTICS on holdout probe(s).")
    elif schema_unchanged and cand_failures < base_failures and cand_failures == 0:
        status = "ACCEPTED"
    elif cand_failures == 0 and base_failures == 0:
        status = "PROPOSED_ONLY"
    else:
        status = "REJECTED"

    return {
        "tool_name": target_name,
        "status": status,
        "original_description": original_desc,
        "proposed_description": new_desc,
        "schema_unchanged": schema_unchanged,
        "exact_diff": exact_diff,
        "reasoning": reasoning,
        "holdout_baseline_failures": base_failures,
        "holdout_candidate_failures": cand_failures,
        "holdout_total_probes": len(holdouts),
        "holdout_results": holdout_results,
        "patched_manifest": patched_manifest,
        "unverified_assumptions": unverified_assumptions,
        "latency_ms": total_latency,
        "usage": _sum_usage(usages),
        "model": reported_model,
        "_captures": captures_collected,
    }
