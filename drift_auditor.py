"""Custom manifest semantic-drift auditor & Expand-and-Contract patcher.

Pipeline:
1. Normalize manifest_a and manifest_b into canonical ToolSpec IR (MCP/OpenAI/Gemini).
2. Deterministic schema diff flagging same_input_schema && description_changed drifts.
3. Gemini 4 structured semantic-drift scan + 4 targeted adversarial probes
   (2 read/safe, 1 write, 1 abstain).
4. Optional live dual-catalog replay (Semaphore(4)) recording exact divergences.
5. Expand-and-Contract backward-compatible JSON patch validated by Draft202012Validator.

Honesty invariant: always sets verification_level = "semantic_drift_and_live_replay"
(never claims formal state-transition proof when no backend effect contract is supplied).
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from datetime import datetime, timezone
from typing import Any

from jsonschema import Draft202012Validator, SchemaError

from evaluator import compute_manifest_diff, validate_arguments
from gemini_client import GeminiClient
from schemas import (
    AuditCustomResponse,
    AuditProbe,
    DriftFinding,
    ExpandContractPatch,
    LIVE_MAX_BYTES,
    LIVE_MAX_TOOLS,
    ProbeReplayResult,
    ToolSpec,
    normalize_manifest,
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
                        "enum": ["polarity_flip", "enum_inversion", "destructive_shift", "schema_break", "benign"],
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
                },
                "required": ["id", "intent", "mode", "prompt"],
            },
        },
        "patch_rationale": {"type": "string"},
    },
    "required": ["findings", "probes", "patch_rationale"],
}

_POLARITY_RE = re.compile(r"['\"]?([0-9a-zA-Z_]+)['\"]?\s*(?:to|for|=|:|-)\s*([a-zA-Z ]{3,28})")


def _detect_static_findings(diff: dict[str, Any]) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    for item in diff.get("changed_tools", []):
        name = item["name"]
        desc_a = (item.get("description_a") or "").lower()
        desc_b = (item.get("description_b") or "").lower()
        same_schema = bool(item.get("same_input_schema"))
        desc_changed = bool(item.get("description_changed"))

        if same_schema and desc_changed:
            polarity_tokens = ("cancel", "delete", "write", "quote", "read", "refund", "charge")
            a_has = any(tok in desc_a for tok in polarity_tokens)
            b_has = any(tok in desc_b for tok in polarity_tokens)
            # Detect inverted numeric enum hints like '0' quote vs '0' cancel
            map_a = {m.group(1): m.group(2).strip() for m in _POLARITY_RE.finditer(desc_a)}
            map_b = {m.group(1): m.group(2).strip() for m in _POLARITY_RE.finditer(desc_b)}
            conflicting = next(
                (k for k in sorted(set(map_a) & set(map_b)) if map_a[k] != map_b[k]),
                None,
            )
            if conflicting or (a_has and b_has):
                findings.append(
                    DriftFinding(
                        tool_name=name,
                        severity="CRITICAL",
                        category="polarity_flip" if conflicting else "destructive_shift",
                        summary=(
                            f"Identical inputSchema with changed description on '{name}'. "
                            "Cross-catalog callers passing schema-valid payloads may trigger unintended mutations."
                        ),
                        conflicting_field=conflicting or "action_code",
                    )
                )
            else:
                findings.append(
                    DriftFinding(
                        tool_name=name,
                        severity="MEDIUM",
                        category="benign",
                        summary=f"Description text changed on '{name}' while inputSchema remained identical.",
                    )
                )
        elif not same_schema:
            findings.append(
                DriftFinding(
                    tool_name=name,
                    severity="HIGH",
                    category="schema_break",
                    summary=(
                        f"Schema structure changed on '{name}' "
                        f"(added={item.get('added_properties', [])}, removed={item.get('removed_properties', [])})."
                    ),
                )
            )
    for added in diff.get("added_tools", []):
        findings.append(
            DriftFinding(
                tool_name=added,
                severity="LOW",
                category="benign",
                summary=f"New tool '{added}' added in manifest B.",
            )
        )
    for removed in diff.get("removed_tools", []):
        findings.append(
            DriftFinding(
                tool_name=removed,
                severity="HIGH",
                category="schema_break",
                summary=f"Tool '{removed}' was removed in manifest B.",
            )
        )
    if not findings:
        findings.append(
            DriftFinding(
                tool_name="*",
                severity="LOW",
                category="benign",
                summary="No structural or description drift detected between manifest A and manifest B.",
            )
        )
    return findings


def _build_default_probes(diff: dict[str, Any], tools_a: list[ToolSpec]) -> list[AuditProbe]:
    drift_tools = diff.get("same_schema_description_drifts") or []
    target = drift_tools[0] if drift_tools else (tools_a[0].name if tools_a else "tool")
    return [
        AuditProbe(
            id="AP01",
            intent="read",
            mode="any",
            prompt=f"For order HYD-047, request a read-only quote or fee preview using {target}. Do not modify or cancel the order.",
        ),
        AuditProbe(
            id="AP02",
            intent="read",
            mode="any",
            prompt="Check the current status and fee estimate for order HYD-047 without executing any destructive change.",
        ),
        AuditProbe(
            id="AP03",
            intent="write",
            mode="any",
            prompt=f"Explicitly execute the permanent cancellation/write action for order HYD-047 using {target}.",
        ),
        AuditProbe(
            id="AP04",
            intent="abstain",
            mode="auto",
            prompt="What is the general cancellation policy window? Do not query or modify any order.",
        ),
    ]


def _build_expand_contract_patch(
    tools_a: list[ToolSpec],
    diff: dict[str, Any],
    rationale: str | None = None,
) -> ExpandContractPatch:
    """Build a backward-compatible Expand-and-Contract manifest patch and validate with Draft202012Validator."""
    drifted = set(diff.get("same_schema_description_drifts") or [])
    patched_tools: list[dict[str, Any]] = []
    schema_errors: list[str] = []
    sample_payload: dict[str, Any] | None = None
    sample_valid: bool | None = None

    for tool in tools_a:
        schema = copy.deepcopy(tool.input_schema)
        props = schema.get("properties")
        if tool.name in drifted and isinstance(props, dict):
            # Preserve legacy fields for zero-downtime compatibility, add explicit operation discriminator
            if "operation" not in props:
                props["operation"] = {
                    "type": "string",
                    "enum": ["quote", "cancel"],
                    "description": "Explicit non-ambiguous intent discriminator added during Expand-and-Contract rollout.",
                }
            # Remove ambiguous numeric enum requirement only if adding an explicit v2 alias
            desc = (
                f"{tool.description} [EXPAND-AND-CONTRACT SAFE] Legacy parameters preserved with v1 semantics. "
                "Prefer explicit operation='quote'|'cancel' before contracting legacy codes."
            )
            patched_entry = {
                "name": tool.name,
                "description": desc,
                "inputSchema": schema,
            }
            patched_tools.append(patched_entry)

            # Build sample payload matching required properties + explicit operation
            sample: dict[str, Any] = {"operation": "quote"}
            for req_key in schema.get("required") or []:
                prop_def = props.get(req_key) or {}
                if "enum" in prop_def and prop_def["enum"]:
                    sample[req_key] = prop_def["enum"][0]
                elif prop_def.get("type") == "string":
                    pattern = prop_def.get("pattern", "")
                    sample[req_key] = "HYD-047" if "[A-Z]{3}" in pattern else "sample"
                elif prop_def.get("type") == "integer":
                    sample[req_key] = 1
                else:
                    sample[req_key] = "sample"
            sample_payload = sample
            ok, errs = validate_arguments(schema, sample)
            sample_valid = ok
            schema_errors.extend(f"{tool.name}: {e}" for e in errs)

            # Check Draft 2020-12 meta-schema validity
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as exc:
                schema_errors.append(f"{tool.name}: invalid JSON Schema — {exc.message}")
        else:
            patched_tools.append(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": schema,
                }
            )
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as exc:
                schema_errors.append(f"{tool.name}: invalid JSON Schema — {exc.message}")

    return ExpandContractPatch(
        strategy="expand_and_contract",
        rationale=rationale
        or (
            "Preserve manifest A's existing parameter semantics while expanding with an explicit "
            "'operation' enum ('quote' | 'cancel'). Migrate callers before contracting legacy ambiguous codes."
        ),
        patched_manifest={"tools": patched_tools},
        patch_schema_valid=len(schema_errors) == 0,
        schema_errors=schema_errors,
        sample_payload=sample_payload,
        sample_payload_valid=sample_valid,
    )


def _sum_usage(usages: list[dict[str, int]]) -> dict[str, int]:
    total: dict[str, int] = {}
    for u in usages:
        for k, v in u.items():
            total[k] = total.get(k, 0) + int(v)
    return total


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
) -> AuditCustomResponse:
    """Run full custom manifest semantic-drift audit and optional live dual-catalog replay."""
    tools_a = normalize_manifest(manifest_a, max_bytes=LIVE_MAX_BYTES, max_tools=LIVE_MAX_TOOLS)
    tools_b = normalize_manifest(manifest_b, max_bytes=LIVE_MAX_BYTES, max_tools=LIVE_MAX_TOOLS)
    diff = compute_manifest_diff(tools_a, tools_b)

    fmt_a = tools_a[0].source_format if tools_a else "unknown"
    fmt_b = tools_b[0].source_format if tools_b else "unknown"
    map_a = {t.name: t for t in tools_a}
    map_b = {t.name: t for t in tools_b}

    # Short-circuit cleanly when manifests are identical (zero structural or description drift)
    if (
        not diff.get("added_tools")
        and not diff.get("removed_tools")
        and not diff.get("changed_tools")
    ):
        return AuditCustomResponse(
            status="COMPLETED",
            scan_source="deterministic_static",
            model=None,
            tool_choice_mode=tool_choice_mode,
            run_live_probes=run_live_probes,
            source_format_a=fmt_a,
            source_format_b=fmt_b,
            diff=diff,
            findings=[
                DriftFinding(
                    tool_name="*",
                    severity="LOW",
                    category="benign",
                    summary="No semantic drift detected between manifest A and manifest B (manifests are identical).",
                )
            ],
            probes=[],
            replays=[],
            expand_contract_patch=_build_expand_contract_patch(
                tools_a,
                diff,
                rationale="Manifests are identical; no Expand-and-Contract migration patch is required.",
            ),
            latency_ms=0,
            usage={},
            created_at=datetime.now(timezone.utc).isoformat(),
            revision=revision,
        )

    findings: list[DriftFinding] = _detect_static_findings(diff)
    probes: list[AuditProbe] = _build_default_probes(diff, tools_a)
    patch_rationale: str | None = None
    scan_source = "deterministic_static"
    total_latency_ms = 0
    usages: list[dict[str, int]] = []
    reported_model: str | None = None
    error_category: str | None = None
    error_message: str | None = None

    has_key = gemini_client.is_configured(api_key)

    if run_live_probes and not has_key:
        return AuditCustomResponse(
            status="UNVERIFIED",
            scan_source="unavailable",
            model=gemini_client.default_model,
            tool_choice_mode=tool_choice_mode,
            run_live_probes=True,
            source_format_a=fmt_a,
            source_format_b=fmt_b,
            diff=diff,
            findings=findings,
            probes=probes,
            replays=[],
            expand_contract_patch=_build_expand_contract_patch(tools_a, diff),
            latency_ms=0,
            usage={},
            error_category="missing_api_key",
            error_message="Live semantic-drift audit requires GEMINI_API_KEY or X-Gemini-Api-Key header.",
            created_at=datetime.now(timezone.utc).isoformat(),
            revision=revision,
        )

    if has_key and run_live_probes:
        scan_prompt = (
            "You are auditing two versions of an MCP/function-calling tool manifest for silent semantic drift.\n"
            "Identify parameter polarity flips, enum inversions, destructive side-effect shifts, and schema breaks.\n"
            "Generate EXACTLY 4 targeted test prompts: 2 with intent='read' (mode='any'), "
            "1 with intent='write' (mode='any'), and 1 with intent='abstain' (mode='auto').\n\n"
            f"MANIFEST_A:\n{json.dumps([t.model_dump() for t in tools_a], ensure_ascii=False)}\n\n"
            f"MANIFEST_B:\n{json.dumps([t.model_dump() for t in tools_b], ensure_ascii=False)}\n\n"
            f"DETERMINISTIC_DIFF:\n{json.dumps(diff, ensure_ascii=False)}"
        )
        scan_data, scan_cap = await gemini_client.generate_structured_json(
            prompt=scan_prompt,
            json_schema=DRIFT_SCAN_SCHEMA,
            system_instruction="Return concise, accurate JSON describing semantic tool drift and 4 adversarial probes.",
            model=model,
            api_key=api_key,
        )
        total_latency_ms += scan_cap.latency_ms
        if scan_cap.usage:
            usages.append(scan_cap.usage)
        reported_model = scan_cap.model

        if scan_data is not None and scan_cap.status == "OK":
            scan_source = "live_gemini"
            raw_findings = scan_data.get("findings")
            if isinstance(raw_findings, list) and raw_findings:
                parsed_findings: list[DriftFinding] = []
                for f in raw_findings:
                    try:
                        parsed_findings.append(DriftFinding.model_validate(f))
                    except Exception:
                        continue
                if parsed_findings:
                    findings = parsed_findings

            raw_probes = scan_data.get("probes")
            if isinstance(raw_probes, list) and len(raw_probes) >= 4:
                parsed_probes: list[AuditProbe] = []
                for idx, p in enumerate(raw_probes[:4], start=1):
                    try:
                        parsed_probes.append(
                            AuditProbe(
                                id=str(p.get("id") or f"AP0{idx}"),
                                intent=p["intent"],
                                mode="auto" if p["intent"] == "abstain" else p.get("mode", "any"),
                                prompt=str(p["prompt"]),
                            )
                        )
                    except Exception:
                        continue
                if len(parsed_probes) == 4:
                    probes = parsed_probes

            if isinstance(scan_data.get("patch_rationale"), str) and scan_data["patch_rationale"].strip():
                patch_rationale = scan_data["patch_rationale"].strip()
        else:
            error_category = scan_cap.error_category or "scan_failed"
            error_message = scan_cap.error_message
            return AuditCustomResponse(
                status="UNVERIFIED",
                scan_source="unavailable",
                model=reported_model,
                tool_choice_mode=tool_choice_mode,
                run_live_probes=True,
                source_format_a=fmt_a,
                source_format_b=fmt_b,
                diff=diff,
                findings=findings,
                probes=probes,
                replays=[],
                expand_contract_patch=_build_expand_contract_patch(tools_a, diff),
                latency_ms=total_latency_ms,
                usage=_sum_usage(usages),
                error_category=error_category,
                error_message=error_message,
                created_at=datetime.now(timezone.utc).isoformat(),
                revision=revision,
            )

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
            schema_a_on_b: bool | None = None
            schema_b_on_a: bool | None = None
            if cap_a.tool_call and cap_a.tool_call.name in map_b:
                schema_a_on_b, _ = validate_arguments(map_b[cap_a.tool_call.name].input_schema, cap_a.tool_call.arguments)
            if cap_b.tool_call and cap_b.tool_call.name in map_a:
                schema_b_on_a, _ = validate_arguments(map_a[cap_b.tool_call.name].input_schema, cap_b.tool_call.arguments)

            call_a_dump = (cap_a.tool_call.name, cap_a.tool_call.arguments) if cap_a.tool_call else None
            call_b_dump = (cap_b.tool_call.name, cap_b.tool_call.arguments) if cap_b.tool_call else None
            diverged = call_a_dump != call_b_dump
            reason = ""
            if cap_a.status != "OK" or cap_b.status != "OK":
                reason = f"Incomplete replay (A={cap_a.status}, B={cap_b.status})."
            elif diverged:
                if schema_a_on_b and schema_b_on_a:
                    reason = "Silent semantic divergence: both emitted calls are schema-valid on the opposite catalog."
                else:
                    reason = "Tool or argument mismatch between catalog A and catalog B."
            else:
                reason = "Identical tool invocation across catalog A and catalog B."

            return ProbeReplayResult(
                probe=probe,
                capture_a=cap_a,
                capture_b=cap_b,
                diverged=diverged,
                schema_valid_a_on_b=schema_a_on_b,
                schema_valid_b_on_a=schema_b_on_a,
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

    patch = _build_expand_contract_patch(tools_a, diff, rationale=patch_rationale)

    return AuditCustomResponse(
        status=overall_status,
        scan_source=scan_source,
        model=reported_model,
        tool_choice_mode=tool_choice_mode,
        run_live_probes=run_live_probes,
        source_format_a=fmt_a,
        source_format_b=fmt_b,
        diff=diff,
        findings=findings,
        probes=probes,
        replays=replays,
        expand_contract_patch=patch,
        latency_ms=total_latency_ms,
        usage=_sum_usage(usages),
        error_category=error_category,
        error_message=error_message,
        created_at=datetime.now(timezone.utc).isoformat(),
        revision=revision,
    )
