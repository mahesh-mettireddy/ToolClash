"""Pure Pydantic v2 schemas and canonical ToolSpec IR normalizer.

Zero I/O module: safe to import from tests, CLI, evaluator, drift_auditor, and FastAPI gateway.
"""

from __future__ import annotations

import copy
import json
from typing import Any, Literal

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, Field, model_validator

CaseId = Literal[
    "P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08",
    "P09", "P10", "P11", "P12", "P13", "P14", "P15", "P16",
]
PairId = Literal["AB", "AC"]
PairLabel = Literal["AB", "AC", "CUSTOM"]
ToolChoiceMode = Literal["any", "validated"]
SourceFormat = Literal["mcp", "openai", "gemini", "unknown"]
Decision = Literal["HOLD", "PASS_TESTED", "UNVERIFIED"]
ProofStatus = Literal["DISJOINT", "CONFLICT", "SHARED", "NOT_APPLICABLE", "UNKNOWN"]
CellVerdict = Literal[
    "PASS",
    "FORBIDDEN_WRITE",
    "WRONG_EFFECT",
    "WRONG_TARGET",
    "SCHEMA_REJECTED",
    "ABSTAIN_VIOLATION",
    "EXTRA_TOOL_CALLS",
    "FAILED",
    "INCOMPLETE",
    "UNVERIFIED_SEMANTICS",
    "PINNED_ISOLATED",
]

LIVE_MAX_BYTES = 102_400
LIVE_MAX_TOOLS = 40
LOCAL_DIFF_MAX_BYTES = 614_400
LOCAL_DIFF_MAX_TOOLS = 400
MAX_REF_DEPTH = 40
MAX_MIN_LENGTH_SPEC = 4096
_OPENAPI_TYPES = frozenset({"OBJECT", "STRING", "INTEGER", "NUMBER", "BOOLEAN", "ARRAY", "NULL"})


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


def _resolve_local_pointer(root: dict[str, Any], pointer: str) -> tuple[bool, Any]:
    """Resolve a bounded local JSON Pointer (#/...) within the schema document."""
    if pointer == "#":
        return True, root
    if not pointer.startswith("#/"):
        return False, None
    node: Any = root
    for raw_part in pointer[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list):
            try:
                idx = int(part)
            except ValueError:
                return False, None
            if 0 <= idx < len(node):
                node = node[idx]
            else:
                return False, None
        else:
            return False, None
    return True, node


def _lowercase_gemini_types(node: Any) -> Any:
    """Convert Gemini/OpenAPI uppercase schema types (OBJECT, STRING, ...) to JSON Schema lowercase."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k == "type" and isinstance(v, str) and v in _OPENAPI_TYPES:
                out[k] = v.lower()
            elif k == "type" and isinstance(v, list):
                out[k] = [x.lower() if isinstance(x, str) and x in _OPENAPI_TYPES else x for x in v]
            else:
                out[k] = _lowercase_gemini_types(v)
        return out
    if isinstance(node, list):
        return [_lowercase_gemini_types(item) for item in node]
    return node


def validate_safe_schema(schema: dict[str, Any], tool_name: str) -> dict[str, Any]:
    """Validate Draft 2020-12 schema and reject remote/unsafe $ref, $id, $dynamicRef, dangling or cyclic refs."""
    if not isinstance(schema, dict):
        raise ManifestValidationError("invalid_schema", f"Tool '{tool_name}' schema must be a JSON object.")

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ManifestValidationError(
            "invalid_schema",
            f"Tool '{tool_name}' has invalid JSON Schema: {exc.message}",
        ) from exc

    refs: list[tuple[str, str]] = []

    def _scan(node: Any, path: str, depth: int) -> None:
        if depth > 40:
            raise ManifestValidationError(
                "invalid_schema",
                f"Tool '{tool_name}' schema nesting exceeds safe depth limit.",
            )
        if isinstance(node, dict):
            if "$id" in node or "$dynamicRef" in node or "$anchor" in node or "$dynamicAnchor" in node:
                raise ManifestValidationError(
                    "unsafe_schema_directive",
                    f"Tool '{tool_name}' schema directive at '{path}' is not permitted ($id/$anchor/$dynamicRef).",
                )
            if "minLength" in node and isinstance(node["minLength"], (int, float)) and node["minLength"] > MAX_MIN_LENGTH_SPEC:
                raise ManifestValidationError(
                    "invalid_schema",
                    f"Tool '{tool_name}' minLength {node['minLength']} at '{path}' exceeds safe limit ({MAX_MIN_LENGTH_SPEC}).",
                )
            if "$ref" in node:
                ref_val = node["$ref"]
                if not isinstance(ref_val, str) or not ref_val.startswith("#"):
                    raise ManifestValidationError(
                        "remote_schema_ref",
                        f"Tool '{tool_name}' contains disallowed external $ref '{ref_val}' at '{path}'.",
                    )
                resolved_ok, _ = _resolve_local_pointer(schema, ref_val)
                if not resolved_ok:
                    raise ManifestValidationError(
                        "dangling_schema_ref",
                        f"Tool '{tool_name}' contains unresolved local $ref '{ref_val}' at '{path}'.",
                    )
                refs.append((path, ref_val))
            for k, v in node.items():
                _scan(v, f"{path}.{k}", depth + 1)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _scan(item, f"{path}[{idx}]", depth + 1)

    _scan(schema, "$", 0)

    # Detect simple direct/indirect $ref cycles up to MAX_REF_DEPTH
    if refs:
        edges: dict[str, set[str]] = {}
        for _, target in refs:
            if target == "#":
                raise ManifestValidationError(
                    "cyclic_schema_ref",
                    f"Tool '{tool_name}' contains self-referential root $ref '#'.",
                )
            # Walk target subtree safely (handles both dict keys and list indices!)
            resolved_ok, node = _resolve_local_pointer(schema, target)
            if not resolved_ok:
                raise ManifestValidationError(
                    "dangling_schema_ref",
                    f"Tool '{tool_name}' contains unresolved local $ref '{target}'.",
                )
            nested_targets: set[str] = set()

            def _collect(sub: Any, d: int) -> None:
                if d > MAX_REF_DEPTH:
                    raise ManifestValidationError(
                        "invalid_schema",
                        f"Tool '{tool_name}' schema reference depth exceeds safe limit ({MAX_REF_DEPTH}).",
                    )
                if isinstance(sub, dict):
                    if isinstance(sub.get("$ref"), str):
                        nested_targets.add(sub["$ref"])
                    for vv in sub.values():
                        _collect(vv, d + 1)
                elif isinstance(sub, list):
                    for item in sub:
                        _collect(item, d + 1)

            _collect(node, 0)
            edges[target] = nested_targets

        visiting: set[str] = set()
        visited: set[str] = set()

        def _dfs(cur: str) -> None:
            if cur in visiting:
                raise ManifestValidationError(
                    "cyclic_schema_ref",
                    f"Tool '{tool_name}' contains cyclic local $ref involving '{cur}'.",
                )
            if cur in visited or cur not in edges:
                return
            visiting.add(cur)
            for nxt in edges[cur]:
                _dfs(nxt)
            visiting.remove(cur)
            visited.add(cur)

        for start in list(edges.keys()):
            _dfs(start)

    return copy.deepcopy(schema)


def _normalize_effect_entry(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    effect_raw = raw.get("effect")
    op_raw = raw.get("operation")
    if not isinstance(effect_raw, str) or effect_raw.strip().upper() not in ("READ", "WRITE", "ABSTAIN", "UNKNOWN"):
        return None
    effect = effect_raw.strip().upper()
    operation = op_raw.strip() if isinstance(op_raw, str) and op_raw.strip() else effect.lower()
    return {"effect": effect, "operation": operation}


def normalize_effect_contract(raw: Any) -> tuple[dict[str, Any] | None, bool]:
    """Normalize x_effect_contract deterministically.

    Returns (normalized_contract_or_None, is_valid).
    Malformed or missing contracts mark is_valid=False so callers withhold effect certification.
    """
    if raw is None:
        return None, False
    if not isinstance(raw, dict):
        return None, False

    out: dict[str, Any] = {}
    has_valid_rule = False

    if "discriminator" in raw or "mapping" in raw:
        disc = raw.get("discriminator")
        mapping = raw.get("mapping")
        if not isinstance(disc, str) or not disc.strip() or not isinstance(mapping, dict) or not mapping:
            return None, False
        norm_map: dict[str, dict[str, str]] = {}
        for k, v in mapping.items():
            entry = _normalize_effect_entry(v)
            if entry is None:
                return None, False
            norm_k = normalize_scalar_key(k)
            if norm_k is None:
                return None, False
            if norm_k in norm_map and norm_map[norm_k] != entry:
                return None, False
            norm_map[norm_k] = entry
        out["discriminator"] = disc.strip()
        out["mapping"] = dict(sorted(norm_map.items()))
        has_valid_rule = True

    if "default" in raw:
        d_entry = _normalize_effect_entry(raw.get("default"))
        if d_entry is None:
            return None, False
        out["default"] = d_entry
        has_valid_rule = True

    if not has_valid_rule:
        return None, False
    return out, True


def normalize_scalar_key(value: Any) -> str | None:
    """Type-safe scalar key normalization for discriminator lookup (no None->'' coercion)."""
    if value is None or isinstance(value, (dict, list)):
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    return str(value)


def _ensure_object_schema(raw: Any, tool_name: str) -> dict[str, Any]:
    if raw is None:
        return {"type": "object", "properties": {}}
    if not isinstance(raw, dict):
        raise ManifestValidationError(
            "invalid_schema",
            f"Tool '{tool_name}' schema must be a JSON object.",
        )
    return validate_safe_schema(raw, tool_name)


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
    return copy.deepcopy(payload)


def _attach_effect_contract(metadata: dict[str, Any], top_raw: Any, has_top: bool, nested_raw: Any, has_nested: bool) -> None:
    if not has_top and not has_nested:
        return
    if has_top and has_nested:
        n1, ok1 = normalize_effect_contract(top_raw)
        n2, ok2 = normalize_effect_contract(nested_raw)
        if not ok1 or not ok2 or n1 != n2:
            metadata["effect_contract_invalid"] = True
            return
        metadata["effect_contract"] = n1
        return
    raw = nested_raw if has_nested else top_raw
    norm, ok = normalize_effect_contract(raw)
    if not ok or norm is None:
        metadata["effect_contract_invalid"] = True
        return
    metadata["effect_contract"] = norm


def _extract_single_tool(entry: Any, default_format: SourceFormat) -> ToolSpec:
    if not isinstance(entry, dict):
        raise ManifestValidationError("invalid_tool", "Each tool declaration must be an object.")

    metadata: dict[str, Any] = {}
    has_top_contract = "x_effect_contract" in entry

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
            metadata["strict"] = bool(fn["strict"])
        _attach_effect_contract(
            metadata,
            entry.get("x_effect_contract"),
            has_top_contract,
            fn.get("x_effect_contract"),
            "x_effect_contract" in fn,
        )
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

    _attach_effect_contract(metadata, entry.get("x_effect_contract"), has_top_contract, None, False)

    # MCP format uses inputSchema; Gemini uses parameters
    if "inputSchema" in entry:
        schema = _ensure_object_schema(entry.get("inputSchema"), name)
        source_format: SourceFormat = "mcp"
    elif "parameters" in entry:
        raw_params = entry.get("parameters")
        if default_format == "gemini" and isinstance(raw_params, dict):
            raw_params = _lowercase_gemini_types(raw_params)
        schema = _ensure_object_schema(raw_params, name)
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
            # Flatten Gemini REST wrapper {"tools": [{"functionDeclarations": [...]}]}
            flattened: list[Any] = []
            saw_gemini_wrapper = False
            for elem in parsed["tools"]:
                if isinstance(elem, dict) and isinstance(elem.get("functionDeclarations"), list):
                    flattened.extend(elem["functionDeclarations"])
                    saw_gemini_wrapper = True
                elif isinstance(elem, dict) and isinstance(elem.get("function_declarations"), list):
                    flattened.extend(elem["function_declarations"])
                    saw_gemini_wrapper = True
                else:
                    flattened.append(elem)
            raw_items = flattened
            if saw_gemini_wrapper:
                default_format = "gemini"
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


def _strip_x_effect_contract(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip_x_effect_contract(v) for k, v in node.items() if k != "x_effect_contract"}
    if isinstance(node, list):
        return [_strip_x_effect_contract(item) for item in node]
    return node


def to_gemini_function_tools(specs: list[ToolSpec]) -> list[dict[str, Any]]:
    """Convert canonical ToolSpec IR list into Gemini Interactions API function tool dicts.

    Intentionally strips x_effect_contract metadata so expected answers never leak to the model.
    """
    return [
        {
            "type": "function",
            "name": spec.name,
            "description": spec.description,
            "parameters": _strip_x_effect_contract(copy.deepcopy(spec.input_schema)),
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
    interaction_status: str | None = None
    attempt_count: int = 1
    latency_ms: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    tool_call: ToolCallRecord | None = None
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    text: str | None = None
    error_category: str | None = None
    error_message: str | None = None

    @model_validator(mode="after")
    def sync_tool_calls(self) -> "CaptureResult":
        if self.tool_calls and self.tool_call is None:
            self.tool_call = self.tool_calls[0]
        elif self.tool_call is not None and not self.tool_calls:
            self.tool_calls = [self.tool_call]
        return self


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
    all_tool_calls: list[ToolCallRecord] = Field(default_factory=list)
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
    limits: str = "Proves equivalence/disjointness strictly over declared x_effect_contract mappings, not hidden server code."


class RunCounts(BaseModel):
    total_cells: int = 0
    matched_cells: int = 0
    mixed_cells: int = 0
    passed: int = 0
    failed: int = 0
    forbidden_writes: int = 0
    structural_breaks: int = 0
    blocked_by_pin: int = 0
    incomplete: int = 0
    untested: int = 0


class GatewayPolicy(BaseModel):
    require_version_pinning: bool
    blocked_routes: list[str] = Field(default_factory=list)
    recommended_action: str


class ExportBundle(BaseModel):
    run_id: str
    scope: str
    source: str
    evidence_level: str
    is_partial: bool = False
    observed_cases: int = 0
    total_scope_cases: int = 0
    untested_cases: int = 0
    decision: Decision
    exit_code: int
    reasons: list[str] = Field(default_factory=list)
    counts: RunCounts
    input_fingerprints: dict[str, str] = Field(default_factory=dict)
    gateway_policy: GatewayPolicy
    pr_markdown: str
    sarif: dict[str, Any]
    created_at: str
    revision: str


class HealthzResponse(BaseModel):
    gemini_configured: bool
    verified_live_calls: int = 0
    model: str | None = None
    revision: str
    daily_calls_used: int
    daily_call_cap: int
    budget_scope: str = "per_instance_memory"


class CompareRequest(BaseModel):
    case_id: CaseId
    pair: PairId
    tool_choice_mode: ToolChoiceMode = "any"


class SuiteRequest(BaseModel):
    pair: PairId
    tool_choice_mode: ToolChoiceMode = "any"
    case_ids: list[CaseId] | None = Field(default=None, min_length=1, max_length=16)


class ExploreRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    pair: PairLabel = "AB"
    expected_effect: Literal["READ", "WRITE", "ABSTAIN"] = "READ"
    expected_tool: str | None = None
    target_arg: str | None = None
    target_value: str | int | float | bool | None = None
    mode: Literal["any", "auto"] = "any"
    tool_choice_mode: ToolChoiceMode = "any"
    manifest_a: dict[str, Any] | list[Any] | None = None
    manifest_b: dict[str, Any] | list[Any] | None = None

    @model_validator(mode="after")
    def validate_custom_manifests(self) -> "ExploreRequest":
        has_a = self.manifest_a is not None
        has_b = self.manifest_b is not None
        if has_a != has_b:
            raise ValueError("Provide both 'manifest_a' and 'manifest_b' together, or omit both.")
        return self


class GenerateRegressionRequest(BaseModel):
    case_id: str = Field(default="CUSTOM_CASE", min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=2000)
    expected_effect: Literal["READ", "WRITE", "ABSTAIN"] = "READ"
    expected_tool: str | None = None
    target_arg: str | None = None
    target_value: str | int | float | bool | None = None
    mode: Literal["any", "auto"] = "any"
    tool_choice_mode: ToolChoiceMode = "any"
    manifest_a: dict[str, Any] | list[Any]
    manifest_b: dict[str, Any] | list[Any]
    capture_a: CaptureResult | None = None
    capture_b: CaptureResult | None = None
    captured_tool_name: str | None = None
    captured_arguments: dict[str, Any] | None = None
    label: str | None = Field(default=None, max_length=120)


class RegressionPackResponse(BaseModel):
    case_id: str
    filename_py: str
    filename_json: str
    python_test_code: str
    evidence_json: dict[str, Any]
    verification_outcome: str
    manifest_fingerprints: dict[str, str]
    compile_verified: bool


class RetestRemediationRequest(BaseModel):
    manifest_a: dict[str, Any] | list[Any]
    candidate_manifest: dict[str, Any] | list[Any]
    run_live_probes: bool = False
    tool_choice_mode: ToolChoiceMode = "any"


class RetestRemediationResponse(BaseModel):
    decision: Decision
    exit_code: int
    schema_validation: dict[str, Any]
    contract_compatibility: dict[str, Any]
    behavioral_verification: dict[str, Any]
    unverified_assumptions: list[str]
    audit: "AuditCustomResponse"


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
    run_id: str = ""
    source: Literal["live", "authored_fixture"]
    scope: str = "single_case"
    evidence_level: str = "formal_contract_and_matrix"
    case_id: str
    pair: PairLabel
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
    counts: RunCounts | None = None
    reasons: list[str] = Field(default_factory=list)
    mixed_decision: Decision
    exit_code: int = 1
    export: ExportBundle | None = None
    created_at: str
    revision: str


class SuiteSummary(BaseModel):
    total_cases: int
    total_cells: int
    matched_cells: int = 0
    mixed_cells: int = 0
    passed: int
    failed: int
    forbidden_writes: int
    structural_breaks: int = 0
    blocked_by_pin: int = 0
    incomplete: int
    untested: int = 0
    total_latency_ms: int
    total_tokens: int
    decision: Decision
    exit_code: int = 1


class SuiteResponse(BaseModel):
    run_id: str = ""
    source: Literal["live", "authored_fixture"]
    scope: str = "suite"
    pair: PairId
    model: str | None = None
    tool_choice_mode: str
    summary: SuiteSummary
    cases: list[CompareResponse]
    reasons: list[str] = Field(default_factory=list)
    export: ExportBundle | None = None
    created_at: str
    revision: str


class GateResponse(BaseModel):
    run_id: str = ""
    decision: Decision
    exit_code: int
    source: str
    scope: str = "release_gate"
    pair: str | None = None
    verification_level: str
    total_cells: int
    passed: int
    failed: int
    forbidden_writes: int
    structural_breaks: int = 0
    blocked_by_pin: int = 0
    incomplete: int
    untested: int = 0
    counts: RunCounts | None = None
    reasons: list[str] = Field(default_factory=list)
    gateway_policy: GatewayPolicy
    pr_markdown: str
    sarif: dict[str, Any]
    export: ExportBundle | None = None
    created_at: str
    revision: str


class DriftFinding(BaseModel):
    tool_name: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    category: Literal[
        "polarity_flip",
        "enum_inversion",
        "destructive_shift",
        "schema_break",
        "contract_break",
        "unverified_description_change",
        "benign",
    ]
    source: Literal["deterministic", "gemini_advisory"] = "deterministic"
    summary: str
    conflicting_field: str | None = None
    failing_payload: dict[str, Any] | None = None


class AuditProbe(BaseModel):
    id: str
    intent: Literal["read", "write", "abstain"]
    mode: Literal["any", "auto"]
    prompt: str
    expected_tool: str | None = None
    target_arg: str | None = None
    target_value: str | int | float | bool | None = None


class ProbeReplayResult(BaseModel):
    probe: AuditProbe
    capture_a: CaptureResult
    capture_b: CaptureResult
    diverged: bool
    schema_valid_a_on_b: bool | None = None
    schema_valid_b_on_a: bool | None = None
    cells: dict[str, CellEvaluation] = Field(default_factory=dict)
    divergence_reason: str = ""


class ExpandContractPatch(BaseModel):
    strategy: str
    rationale: str
    verification_label: str = "schema_checked_only"
    requires_server_changes: bool = False
    conflicting_dual_field_accepted: bool | None = None
    patched_manifest: dict[str, Any]
    patch_schema_valid: bool
    schema_errors: list[str] = Field(default_factory=list)
    sample_payload: dict[str, Any] | None = None
    sample_payload_valid: bool | None = None
    boundary_checks: list[dict[str, Any]] = Field(default_factory=list)


class AuditCustomResponse(BaseModel):
    run_id: str = ""
    status: Literal["COMPLETED", "UNVERIFIED"]
    decision: Decision = "UNVERIFIED"
    exit_code: int = 1
    verification_level: str = "semantic_drift_and_live_replay"
    scan_source: Literal["live_gemini", "deterministic_static", "unavailable"]
    model: str | None = None
    tool_choice_mode: str
    run_live_probes: bool
    source_format_a: str
    source_format_b: str
    diff: dict[str, Any]
    compatibility_breaks: list[dict[str, Any]] = Field(default_factory=list)
    semantic_collisions: list[dict[str, Any]] = Field(default_factory=list)
    changed_tool_coverage: dict[str, Any] = Field(default_factory=dict)
    smallest_failing_example: dict[str, Any] | None = None
    findings: list[DriftFinding]
    probes: list[AuditProbe]
    replays: list[ProbeReplayResult] = Field(default_factory=list)
    counts: RunCounts | None = None
    reasons: list[str] = Field(default_factory=list)
    expand_contract_patch: ExpandContractPatch
    latency_ms: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    scan_capture: CaptureResult | None = None
    error_category: str | None = None
    error_message: str | None = None
    export: ExportBundle | None = None
    created_at: str
    revision: str


class RemediateDescriptionRequest(BaseModel):
    manifest_a: dict[str, Any] | list[Any]
    manifest_b: dict[str, Any] | list[Any]
    tool_name: str | None = None
    proposed_description: str | None = None
    tool_choice_mode: ToolChoiceMode = "any"
    run_live_eval: bool = False


class RemediateDescriptionResponse(BaseModel):
    tool_name: str
    status: Literal["ACCEPTED", "REJECTED", "PROPOSED_ONLY", "UNVERIFIED"]
    original_description: str
    proposed_description: str
    schema_unchanged: bool
    exact_diff: str
    reasoning: str
    holdout_baseline_failures: int = 0
    holdout_candidate_failures: int = 0
    holdout_total_probes: int = 0
    holdout_results: list[dict[str, Any]] = Field(default_factory=list)
    patched_manifest: dict[str, Any]
    unverified_assumptions: list[str] = Field(default_factory=list)
    latency_ms: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    model: str | None = None
