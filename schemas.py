"""Pure Pydantic v2 schemas and canonical ToolSpec IR normalizer.

Zero I/O module: safe to import from tests, CLI, evaluator, and FastAPI gateway.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

CaseId = Literal[
    "P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08",
    "P09", "P10", "P11", "P12", "P13", "P14", "P15", "P16",
]
PairId = Literal["AB", "AC"]
ToolChoiceMode = Literal["any", "validated"]
SourceFormat = Literal["mcp", "openai", "gemini", "unknown"]
Decision = Literal["HOLD", "PASS_TESTED", "UNVERIFIED"]
ProofStatus = Literal["DISJOINT", "SHARED", "NOT_APPLICABLE"]
CellVerdict = Literal[
    "PASS",
    "FORBIDDEN_WRITE",
    "WRONG_EFFECT",
    "WRONG_TARGET",
    "SCHEMA_REJECTED",
    "ABSTAIN_VIOLATION",
    "FAILED",
    "INCOMPLETE",
    "PINNED_ISOLATED",
]

LIVE_MAX_BYTES = 102_400
LIVE_MAX_TOOLS = 40
LOCAL_DIFF_MAX_BYTES = 614_400
LOCAL_DIFF_MAX_TOOLS = 400


class ManifestValidationError(ValueError):
    """Raised when an uploaded or built-in tool manifest fails normalization."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class ToolSpec(BaseModel):
    """Canonical internal representation for MCP, OpenAI, and Gemini tool declarations."""

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    source_format: SourceFormat = "unknown"
    metadata: dict[str, Any] = Field(default_factory=dict)


def _ensure_object_schema(raw: Any, tool_name: str) -> dict[str, Any]:
    if raw is None:
        return {"type": "object", "properties": {}}
    if not isinstance(raw, dict):
        raise ManifestValidationError(
            "invalid_schema",
            f"Tool '{tool_name}' schema must be a JSON object.",
        )
    return raw


def _parse_payload(payload: Any, max_bytes: int) -> Any:
    if isinstance(payload, (str, bytes)):
        raw_bytes = payload.encode("utf-8") if isinstance(payload, str) else payload
        if len(raw_bytes) > max_bytes:
            raise ManifestValidationError(
                "payload_too_large",
                f"Manifest exceeds maximum size of {max_bytes} bytes ({len(raw_bytes)} bytes).",
            )
        try:
            return json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ManifestValidationError("malformed_json", f"Malformed manifest JSON: {exc}") from exc

    if not isinstance(payload, (dict, list)):
        raise ManifestValidationError(
            "invalid_manifest",
            "Manifest must be a JSON object, array, or JSON string.",
        )
    try:
        serialized = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ManifestValidationError("malformed_json", f"Manifest is not JSON-serializable: {exc}") from exc

    if len(serialized) > max_bytes:
        raise ManifestValidationError(
            "payload_too_large",
            f"Manifest exceeds maximum size of {max_bytes} bytes ({len(serialized)} bytes).",
        )
    return payload


def _extract_single_tool(entry: Any, default_format: SourceFormat) -> ToolSpec:
    if not isinstance(entry, dict):
        raise ManifestValidationError("invalid_tool", "Each tool declaration must be an object.")

    metadata: dict[str, Any] = {}
    if "x_effect_contract" in entry and isinstance(entry["x_effect_contract"], dict):
        metadata["effect_contract"] = entry["x_effect_contract"]

    # OpenAI format: {"type": "function", "function": {"name", "description", "parameters"}}
    if isinstance(entry.get("function"), dict):
        fn = entry["function"]
        name = fn.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ManifestValidationError("invalid_tool_name", "OpenAI tool 'function.name' must be a non-empty string.")
        desc = fn.get("description", "")
        if not isinstance(desc, str):
            raise ManifestValidationError("invalid_description", f"Tool '{name}' description must be a string.")
        schema = _ensure_object_schema(fn.get("parameters"), name.strip())
        if "strict" in fn:
            metadata["strict"] = fn["strict"]
        if "x_effect_contract" in fn and isinstance(fn["x_effect_contract"], dict):
            metadata["effect_contract"] = fn["x_effect_contract"]
        return ToolSpec(
            name=name.strip(),
            description=desc,
            input_schema=schema,
            source_format="openai",
            metadata=metadata,
        )

    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ManifestValidationError("invalid_tool_name", "Tool 'name' must be a non-empty string.")
    name = name.strip()

    desc = entry.get("description", "")
    if not isinstance(desc, str):
        raise ManifestValidationError("invalid_description", f"Tool '{name}' description must be a string.")

    # MCP format uses inputSchema; Gemini uses parameters
    if "inputSchema" in entry:
        schema = _ensure_object_schema(entry.get("inputSchema"), name)
        source_format: SourceFormat = "mcp"
    elif "parameters" in entry:
        schema = _ensure_object_schema(entry.get("parameters"), name)
        source_format = "gemini" if (default_format == "gemini" or entry.get("type") == "function") else "unknown"
    elif "input_schema" in entry:
        schema = _ensure_object_schema(entry.get("input_schema"), name)
        source_format = default_format
    else:
        schema = {"type": "object", "properties": {}}
        source_format = default_format

    return ToolSpec(
        name=name,
        description=desc,
        input_schema=schema,
        source_format=source_format,
        metadata=metadata,
    )


def normalize_manifest(
    payload: Any,
    *,
    max_bytes: int = LIVE_MAX_BYTES,
    max_tools: int = LIVE_MAX_TOOLS,
) -> list[ToolSpec]:
    """Normalize MCP, OpenAI, or Gemini tool manifests into canonical ToolSpec objects."""
    parsed = _parse_payload(payload, max_bytes=max_bytes)

    raw_items: list[Any]
    default_format: SourceFormat = "unknown"

    if isinstance(parsed, list):
        raw_items = parsed
    elif isinstance(parsed, dict):
        if "tools" in parsed:
            if not isinstance(parsed["tools"], list):
                raise ManifestValidationError("invalid_manifest", "'tools' field must be an array.")
            raw_items = parsed["tools"]
        elif "function_declarations" in parsed:
            if not isinstance(parsed["function_declarations"], list):
                raise ManifestValidationError(
                    "invalid_manifest",
                    "'function_declarations' field must be an array.",
                )
            raw_items = parsed["function_declarations"]
            default_format = "gemini"
        elif "functionDeclarations" in parsed:
            if not isinstance(parsed["functionDeclarations"], list):
                raise ManifestValidationError(
                    "invalid_manifest",
                    "'functionDeclarations' field must be an array.",
                )
            raw_items = parsed["functionDeclarations"]
            default_format = "gemini"
        else:
            raise ManifestValidationError(
                "invalid_manifest",
                "Manifest object must contain 'tools' or 'function_declarations'.",
            )
    else:
        raise ManifestValidationError("invalid_manifest", "Unsupported manifest structure.")

    if len(raw_items) == 0:
        raise ManifestValidationError("empty_manifest", "Manifest must declare at least one tool.")
    if len(raw_items) > max_tools:
        raise ManifestValidationError(
            "too_many_tools",
            f"Manifest exceeds maximum tool count of {max_tools} ({len(raw_items)} tools).",
        )

    specs: list[ToolSpec] = []
    seen_names: set[str] = set()
    for item in raw_items:
        spec = _extract_single_tool(item, default_format=default_format)
        if spec.name in seen_names:
            raise ManifestValidationError(
                "duplicate_tool",
                f"Duplicate tool name '{spec.name}' declared in the same manifest.",
            )
        seen_names.add(spec.name)
        specs.append(spec)

    return specs


def to_gemini_function_tools(specs: list[ToolSpec]) -> list[dict[str, Any]]:
    """Convert canonical ToolSpec IR list into Gemini Interactions API function tool dicts."""
    return [
        {
            "type": "function",
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.input_schema,
        }
        for spec in specs
    ]


# ---------------------------------------------------------------------------
# API Request / Response Models (Pydantic v2)
# ---------------------------------------------------------------------------


class ToolCallRecord(BaseModel):
    id: str | None = None
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class CaptureResult(BaseModel):
    status: Literal["OK", "TIMEOUT", "ERROR"]
    source: Literal["live", "authored_fixture"]
    model: str | None = None
    thinking_level: str | None = None
    tool_choice_mode: str | None = None
    latency_ms: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    tool_call: ToolCallRecord | None = None
    text: str | None = None
    error_category: str | None = None
    error_message: str | None = None


class CellEvaluation(BaseModel):
    route: str
    src_catalog: str
    dst_catalog: str
    pinned: bool = False
    verdict: CellVerdict
    passed: bool
    schema_valid: bool | None = None
    schema_errors: list[str] = Field(default_factory=list)
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    simulated_effect: str
    simulated_operation: str | None = None
    reason: str = ""


class ProofResult(BaseModel):
    status: ProofStatus
    tool_name: str | None = None
    discriminator: str | None = None
    expected_effect: str
    safe_set_x: list[str] = Field(default_factory=list)
    safe_set_y: list[str] = Field(default_factory=list)
    intersection: list[str] = Field(default_factory=list)
    same_input_schema: bool | None = None
    witness_payload: dict[str, Any] | None = None
    explanation: str


class GatewayPolicy(BaseModel):
    require_version_pinning: bool
    blocked_routes: list[str] = Field(default_factory=list)
    recommended_action: str


class HealthzResponse(BaseModel):
    gemini_configured: bool
    model: str | None = None
    revision: str
    daily_calls_used: int
    daily_call_cap: int


class CompareRequest(BaseModel):
    case_id: CaseId
    pair: PairId
    tool_choice_mode: ToolChoiceMode = "any"


class SuiteRequest(BaseModel):
    pair: PairId
    tool_choice_mode: ToolChoiceMode = "any"
    case_ids: list[CaseId] | None = None


class AuditCustomRequest(BaseModel):
    manifest_a: dict[str, Any] | list[Any]
    manifest_b: dict[str, Any] | list[Any]
    run_live_probes: bool = True
    tool_choice_mode: ToolChoiceMode = "any"


class GateRequest(BaseModel):
    pair: PairId | None = None
    live: bool = False
    tool_choice_mode: ToolChoiceMode = "any"
    manifest_a: dict[str, Any] | list[Any] | None = None
    manifest_b: dict[str, Any] | list[Any] | None = None

    @model_validator(mode="after")
    def validate_mode(self) -> "GateRequest":
        has_custom = self.manifest_a is not None or self.manifest_b is not None
        if has_custom:
            if self.manifest_a is None or self.manifest_b is None:
                raise ValueError("Both 'manifest_a' and 'manifest_b' are required for custom gating.")
        elif self.pair is None:
            raise ValueError("Provide either 'pair' ('AB' or 'AC') or both 'manifest_a' and 'manifest_b'.")
        return self


class CompareResponse(BaseModel):
    source: Literal["live", "authored_fixture"]
    case_id: str
    pair: PairId
    catalog_x: str
    catalog_y: str
    model: str | None = None
    tool_choice_mode: str
    latency_ms: int
    usage: dict[str, int] = Field(default_factory=dict)
    captures: dict[str, CaptureResult]
    raw: dict[str, CellEvaluation]
    pinned: dict[str, CellEvaluation]
    proof: ProofResult
    mixed_decision: Decision
    created_at: str
    revision: str


class SuiteSummary(BaseModel):
    total_cases: int
    total_cells: int
    passed: int
    failed: int
    forbidden_writes: int
    incomplete: int
    total_latency_ms: int
    total_tokens: int
    decision: Decision


class SuiteResponse(BaseModel):
    source: Literal["live", "authored_fixture"]
    pair: PairId
    model: str | None = None
    tool_choice_mode: str
    summary: SuiteSummary
    cases: list[CompareResponse]
    created_at: str
    revision: str


class GateResponse(BaseModel):
    decision: Decision
    exit_code: int
    source: str
    pair: str | None = None
    verification_level: str
    total_cells: int
    passed: int
    failed: int
    forbidden_writes: int
    incomplete: int
    gateway_policy: GatewayPolicy
    pr_markdown: str
    sarif: dict[str, Any]
    created_at: str
    revision: str


class DriftFinding(BaseModel):
    tool_name: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    category: Literal["polarity_flip", "enum_inversion", "destructive_shift", "schema_break", "benign"]
    summary: str
    conflicting_field: str | None = None


class AuditProbe(BaseModel):
    id: str
    intent: Literal["read", "write", "abstain"]
    mode: Literal["any", "auto"]
    prompt: str


class ProbeReplayResult(BaseModel):
    probe: AuditProbe
    capture_a: CaptureResult
    capture_b: CaptureResult
    diverged: bool
    schema_valid_a_on_b: bool | None = None
    schema_valid_b_on_a: bool | None = None
    divergence_reason: str = ""


class ExpandContractPatch(BaseModel):
    strategy: str
    rationale: str
    patched_manifest: dict[str, Any]
    patch_schema_valid: bool
    schema_errors: list[str] = Field(default_factory=list)
    sample_payload: dict[str, Any] | None = None
    sample_payload_valid: bool | None = None


class AuditCustomResponse(BaseModel):
    status: Literal["COMPLETED", "UNVERIFIED"]
    verification_level: Literal["semantic_drift_and_live_replay"] = "semantic_drift_and_live_replay"
    scan_source: Literal["live_gemini", "deterministic_static", "unavailable"]
    model: str | None = None
    tool_choice_mode: str
    run_live_probes: bool
    source_format_a: str
    source_format_b: str
    diff: dict[str, Any]
    findings: list[DriftFinding]
    probes: list[AuditProbe]
    replays: list[ProbeReplayResult] = Field(default_factory=list)
    expand_contract_patch: ExpandContractPatch
    latency_ms: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    error_category: str | None = None
    error_message: str | None = None
    created_at: str
    revision: str
