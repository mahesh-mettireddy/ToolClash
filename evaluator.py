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
import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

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
    _resolve_local_pointer,
    normalize_manifest,
    normalize_scalar_key,
)

UNSUPPORTED_SCHEMA_KEYWORDS = frozenset({
    "oneOf",
    "anyOf",
    "allOf",
    "not",
    "if",
    "then",
    "else",
    "dependentRequired",
    "dependentSchemas",
    "patternProperties",
    "unevaluatedProperties",
    "prefixItems",
    "contains",
    "uniqueItems",
    "multipleOf",
})

MAX_SAMPLE_REF_DEPTH = 16


def _strict_equal(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b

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


def _resolve_schema_node(
    node: dict[str, Any],
    root_schema: dict[str, Any] | None,
    _ref_depth: int = 0,
    _seen_refs: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], frozenset[str], int]:
    """Resolve local #/... $ref chains with cycle guard, merging Draft 2020-12 siblings."""
    cur = node
    seen = _seen_refs
    depth = _ref_depth
    while (
        isinstance(cur, dict)
        and isinstance(cur.get("$ref"), str)
        and root_schema is not None
        and depth < MAX_SAMPLE_REF_DEPTH
    ):
        ref = cur["$ref"]
        if not ref.startswith("#") or ref in seen:
            break
        ok, target = _resolve_local_pointer(root_schema, ref)
        if not ok or not isinstance(target, dict):
            break
        siblings = {k: v for k, v in cur.items() if k != "$ref"}
        merged = dict(target)
        merged.update(siblings)
        cur = merged
        seen = seen | {ref}
        depth += 1
    return cur, seen, depth


def _sample_from_char_class(cls_body: str) -> str:
    if not cls_body:
        return "a"
    i = 0
    while i < len(cls_body):
        ch = cls_body[i]
        if ch == "\\" and i + 1 < len(cls_body):
            nxt = cls_body[i + 1]
            if nxt == "d":
                return "0"
            if nxt == "w":
                return "a"
            return nxt
        if i + 2 < len(cls_body) and cls_body[i + 1] == "-":
            return ch
        return ch
    return "a"


def _synthesize_from_pattern(pattern: str, min_len: int = 0, max_len: int | None = None) -> str | None:
    """Best-effort deterministic string synthesizer for simple regex patterns."""
    if not pattern:
        return None
    s = pattern
    if s.startswith("^"):
        s = s[1:]
    if s.endswith("$") and not s.endswith(r"\$"):
        s = s[:-1]

    def _emit_quant(unit: str, rest: str, idx: int) -> tuple[str, int]:
        if idx >= len(rest):
            return unit, idx
        ch = rest[idx]
        if ch == "?":
            return "", idx + 1
        if ch == "*":
            return "", idx + 1
        if ch == "+":
            return unit, idx + 1
        if ch == "{":
            end = rest.find("}", idx + 1)
            if end != -1:
                body = rest[idx + 1 : end]
                parts = body.split(",")
                try:
                    n = int(parts[0].strip())
                    n = max(0, min(n, 64))
                    return unit * n, end + 1
                except ValueError:
                    pass
        return unit, idx

    out: list[str] = []
    i = 0
    # Handle simple top-level alternation (pick first branch) if no unclosed parens
    if "|" in s and "(" not in s:
        s = s.split("|", 1)[0]

    while i < len(s):
        ch = s[i]
        if ch == "\\":
            if i + 1 >= len(s):
                break
            nxt = s[i + 1]
            unit = "1" if nxt == "d" else ("a" if nxt == "w" else (" " if nxt == "s" else nxt))
            seg, i = _emit_quant(unit, s, i + 2)
            out.append(seg)
        elif ch == "[":
            end = s.find("]", i + 1)
            if end == -1:
                break
            unit = _sample_from_char_class(s[i + 1 : end])
            seg, i = _emit_quant(unit, s, end + 1)
            out.append(seg)
        elif ch == "(":
            depth = 1
            j = i + 1
            while j < len(s) and depth > 0:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == "(":
                    depth += 1
                elif s[j] == ")":
                    depth -= 1
                j += 1
            if depth != 0:
                break
            inner = s[i + 1 : j - 1]
            if inner.startswith("?:"):
                inner = inner[2:]
            sub = _synthesize_from_pattern(inner.split("|", 1)[0])
            if sub is None:
                return None
            seg, i = _emit_quant(sub, s, j)
            out.append(seg)
        elif ch == ".":
            seg, i = _emit_quant("a", s, i + 1)
            out.append(seg)
        else:
            seg, i = _emit_quant(ch, s, i + 1)
            out.append(seg)

    cand = "".join(out)
    if max_len is not None and len(cand) > max_len:
        return None
    if len(cand) < min_len:
        return None
    try:
        if re.search(pattern, cand):
            return cand
    except re.error:
        return None
    return None


def _synthesize_integer(prop_def: dict[str, Any]) -> int:
    low: int | None = None
    high: int | None = None
    if isinstance(prop_def.get("minimum"), (int, float)) and not isinstance(prop_def.get("minimum"), bool):
        low = int(math.ceil(prop_def["minimum"]))
    if isinstance(prop_def.get("exclusiveMinimum"), (int, float)) and not isinstance(prop_def.get("exclusiveMinimum"), bool):
        ex_low = int(math.floor(prop_def["exclusiveMinimum"])) + 1
        low = ex_low if low is None else max(low, ex_low)
    if isinstance(prop_def.get("maximum"), (int, float)) and not isinstance(prop_def.get("maximum"), bool):
        high = int(math.floor(prop_def["maximum"]))
    if isinstance(prop_def.get("exclusiveMaximum"), (int, float)) and not isinstance(prop_def.get("exclusiveMaximum"), bool):
        ex_high = int(math.ceil(prop_def["exclusiveMaximum"])) - 1
        high = ex_high if high is None else min(high, ex_high)

    mult = prop_def.get("multipleOf")
    if isinstance(mult, (int, float)) and not isinstance(mult, bool) and mult > 0:
        step = int(mult) if float(mult).is_integer() else None
        if step and step > 0:
            if low is not None:
                cand = int(math.ceil(low / step)) * step
            elif high is not None:
                cand = int(math.floor(high / step)) * step
            else:
                cand = step
            if high is not None and cand > high:
                cand = int(math.floor(high / step)) * step
            return cand

    if low is not None and high is not None:
        return low if low <= high else low
    if low is not None:
        return low
    if high is not None:
        return min(1, high)
    return 1


def _synthesize_number(prop_def: dict[str, Any]) -> int | float:
    low: float | None = None
    ex_low = False
    high: float | None = None
    ex_high = False

    if isinstance(prop_def.get("minimum"), (int, float)) and not isinstance(prop_def.get("minimum"), bool):
        low = float(prop_def["minimum"])
    if isinstance(prop_def.get("exclusiveMinimum"), (int, float)) and not isinstance(prop_def.get("exclusiveMinimum"), bool):
        v = float(prop_def["exclusiveMinimum"])
        if low is None or v >= low:
            low = v
            ex_low = True

    if isinstance(prop_def.get("maximum"), (int, float)) and not isinstance(prop_def.get("maximum"), bool):
        high = float(prop_def["maximum"])
    if isinstance(prop_def.get("exclusiveMaximum"), (int, float)) and not isinstance(prop_def.get("exclusiveMaximum"), bool):
        v = float(prop_def["exclusiveMaximum"])
        if high is None or v <= high:
            high = v
            ex_high = True

    mult = prop_def.get("multipleOf")
    has_mult = isinstance(mult, (int, float)) and not isinstance(mult, bool) and mult > 0
    step = float(mult) if has_mult else None

    if step is not None:
        if low is not None:
            k = math.floor(low / step) + 1 if ex_low else math.ceil(low / step)
            cand = round(k * step, 10)
            if high is None or (cand < high if ex_high else cand <= high):
                return int(cand) if cand.is_integer() and float(mult).is_integer() else cand
        if high is not None:
            k = math.ceil(high / step) - 1 if ex_high else math.floor(high / step)
            cand = round(k * step, 10)
            if low is None or (cand > low if ex_low else cand >= low):
                return int(cand) if cand.is_integer() and float(mult).is_integer() else cand
        return int(step) if step.is_integer() else step

    if low is not None and high is not None:
        if not ex_low and not ex_high and low == high:
            return low
        if ex_low or ex_high:
            return (low + high) / 2.0
        return low
    if low is not None:
        return low + (1.0 if ex_low else 0.0)
    if high is not None:
        if ex_high:
            return high - 1.0
        return min(1.0, high)
    return 1.5


def synthesize_sample_value(
    prop_def: dict[str, Any],
    *,
    root_schema: dict[str, Any] | None = None,
    _ref_depth: int = 0,
    _seen_refs: frozenset[str] = frozenset(),
) -> Any:
    """Synthesize a schema-valid value honoring $ref, default, bounds, lengths, items, multipleOf, and pattern."""
    if not isinstance(prop_def, dict):
        return "sample"
    root = root_schema if root_schema is not None else prop_def
    prop_def, seen, depth = _resolve_schema_node(prop_def, root, _ref_depth, _seen_refs)

    if "const" in prop_def:
        return copy.deepcopy(prop_def["const"])
    if isinstance(prop_def.get("enum"), list) and prop_def["enum"]:
        return copy.deepcopy(prop_def["enum"][0])
    if "default" in prop_def:
        return copy.deepcopy(prop_def["default"])

    t = prop_def.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), t[0] if t else "string")
    if t == "integer":
        return _synthesize_integer(prop_def)
    if t == "number":
        return _synthesize_number(prop_def)
    if t == "boolean":
        return True
    if t == "array":
        item_schema = prop_def.get("items")
        raw_min_items = prop_def.get("minItems")
        raw_max_items = prop_def.get("maxItems")
        min_items = int(raw_min_items) if isinstance(raw_min_items, int) and not isinstance(raw_min_items, bool) else 0
        max_items = int(raw_max_items) if isinstance(raw_max_items, int) and not isinstance(raw_max_items, bool) else None
        if max_items is not None and max_items <= 0:
            return []
        count = max(min_items, 1)
        if max_items is not None:
            count = min(count, max_items)
        count = min(count, 64)
        if not isinstance(item_schema, dict):
            return [] if max_items == 0 else ["x"] * min_items
        unique = bool(prop_def.get("uniqueItems"))
        items: list[Any] = []
        base_item = synthesize_sample_value(item_schema, root_schema=root, _ref_depth=depth + 1, _seen_refs=seen)
        for idx in range(count):
            if not unique or idx == 0:
                items.append(copy.deepcopy(base_item))
            elif isinstance(base_item, str):
                items.append(f"{base_item}_{idx}")
            elif isinstance(base_item, bool):
                items.append(not base_item if idx == 1 else base_item)
            elif isinstance(base_item, int):
                items.append(base_item + idx)
            elif isinstance(base_item, float):
                items.append(base_item + float(idx))
            else:
                items.append(copy.deepcopy(base_item))
        return items
    if t == "object" or ("properties" in prop_def and t is None):
        return synthesize_payload(prop_def, root_schema=root, _ref_depth=depth + 1, _seen_refs=seen)
    if t == "null":
        return None

    raw_min_len = prop_def.get("minLength")
    raw_max_len = prop_def.get("maxLength")
    min_len = min(int(raw_min_len), 64) if isinstance(raw_min_len, int) and not isinstance(raw_min_len, bool) else 0
    max_len = int(raw_max_len) if isinstance(raw_max_len, int) and not isinstance(raw_max_len, bool) else None

    pattern = prop_def.get("pattern")
    if isinstance(pattern, str) and pattern:
        pat_val = _synthesize_from_pattern(pattern, min_len=min_len, max_len=max_len)
        if pat_val is not None:
            return pat_val
        if "^[A-Z]{3}-[0-9]{3}$" in pattern and (max_len is None or max_len >= 7):
            return "ABC-123"

    if max_len is not None:
        if max_len <= 0:
            return ""
        target_len = max(min_len, min(4, max_len))
        return "x" * min(target_len, max_len)
    return "x" * max(min_len, 4)


def synthesize_payload(
    schema: dict[str, Any],
    overrides: dict[str, Any] | None = None,
    *,
    root_schema: dict[str, Any] | None = None,
    _ref_depth: int = 0,
    _seen_refs: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Build a minimal valid payload for `schema`, resolving local $ref and applying any overrides."""
    payload: dict[str, Any] = {}
    root = root_schema if root_schema is not None else schema
    resolved, seen, depth = _resolve_schema_node(schema, root, _ref_depth, _seen_refs)
    props = resolved.get("properties") if isinstance(resolved.get("properties"), dict) else {}
    required = resolved.get("required") if isinstance(resolved.get("required"), list) else []
    for key in required:
        if overrides and key in overrides:
            payload[key] = copy.deepcopy(overrides[key])
        else:
            payload[key] = synthesize_sample_value(
                props.get(key, {"type": "string"}),
                root_schema=root,
                _ref_depth=depth + 1,
                _seen_refs=seen,
            )
    if overrides:
        for k, v in overrides.items():
            if k not in payload:
                payload[k] = copy.deepcopy(v)
    return payload


def _has_int_collision(raw_key: str, mapping_keys: Any) -> bool:
    if not mapping_keys:
        return False
    try:
        iv = int(raw_key)
    except ValueError:
        return False
    hits = 0
    for k in mapping_keys:
        try:
            if int(str(k)) == iv:
                hits += 1
        except ValueError:
            continue
    return hits > 1


def _parse_discriminator_override(
    raw_key: str,
    prop_def: dict[str, Any] | None,
    mapping_keys: Any = None,
) -> Any:
    if isinstance(prop_def, dict):
        if isinstance(prop_def.get("enum"), list):
            for candidate in prop_def["enum"]:
                if isinstance(candidate, str) and candidate == raw_key:
                    return candidate
            for candidate in prop_def["enum"]:
                if normalize_scalar_key(candidate) == raw_key:
                    return candidate
        t_set = _type_set(prop_def)
        stripped = raw_key.lstrip("+-")
        has_leading_zero = len(stripped) > 1 and stripped.startswith("0") and stripped.isdigit()
        if has_leading_zero and (_has_int_collision(raw_key, mapping_keys) or "string" in t_set):
            return raw_key
        if "integer" in t_set:
            try:
                if not has_leading_zero or ("string" not in t_set and not _has_int_collision(raw_key, mapping_keys)):
                    return int(raw_key)
            except ValueError:
                pass
        if "number" in t_set:
            try:
                if not has_leading_zero or ("string" not in t_set and not _has_int_collision(raw_key, mapping_keys)):
                    return float(raw_key)
            except ValueError:
                pass
        if "boolean" in t_set:
            if raw_key == "true":
                return True
            if raw_key == "false":
                return False
        if "null" in t_set and raw_key == "null":
            return None
    return raw_key


def _pick_unmapped_discriminator_value(
    prop_def: dict[str, Any] | None,
    mapped_keys: set[str],
    *,
    root_schema: dict[str, Any] | None = None,
) -> tuple[bool, Any]:
    """Find a schema-valid discriminator value NOT present in `mapped_keys`."""
    resolved = prop_def
    if isinstance(prop_def, dict) and root_schema is not None:
        resolved, _, _ = _resolve_schema_node(prop_def, root_schema)
    if isinstance(resolved, dict) and isinstance(resolved.get("enum"), list):
        for candidate in resolved["enum"]:
            nk = "null" if candidate is None else normalize_scalar_key(candidate)
            if nk is not None and nk not in mapped_keys:
                return True, copy.deepcopy(candidate)
        return False, None

    t_set = _type_set(resolved) if isinstance(resolved, dict) else {"string"}
    if not t_set or "string" in t_set:
        base = "__unmapped__"
        cand = base
        idx = 1
        max_len = resolved.get("maxLength") if isinstance(resolved, dict) and isinstance(resolved.get("maxLength"), int) else None
        if max_len is not None and len(cand) > max_len:
            cand = "u" * max(1, max_len) if max_len > 0 else ""
        while cand in mapped_keys:
            suffix = str(idx)
            cand = (f"u{suffix}" if max_len is not None else f"{base}_{suffix}")
            if max_len is not None and len(cand) > max_len:
                return False, None
            idx += 1
        return True, cand
    if "integer" in t_set:
        int_vals = []
        for k in mapped_keys:
            try:
                int_vals.append(int(k))
            except ValueError:
                continue
        cand_int = max(int_vals, default=0) + 1
        if isinstance(resolved, dict) and isinstance(resolved.get("maximum"), (int, float)) and cand_int > resolved["maximum"]:
            cand_int = min(int_vals, default=0) - 1
        return True, cand_int
    if "number" in t_set:
        cand_num = 999999.5
        while normalize_scalar_key(cand_num) in mapped_keys:
            cand_num += 1.0
        return True, cand_num
    if "boolean" in t_set:
        for b in (True, False):
            if normalize_scalar_key(b) not in mapped_keys:
                return True, b
        return False, None
    if "null" in t_set and "null" not in mapped_keys:
        return True, None
    return False, None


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
        raw_val = arguments.get(discriminator)
        key = "null" if raw_val is None else normalize_scalar_key(raw_val)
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

    def _build_witness(disc: str, raw_key: str, mapping_keys: Any = None) -> dict[str, Any]:
        overrides: dict[str, Any] = {
            disc: _parse_discriminator_override(raw_key, props_x.get(disc), mapping_keys=mapping_keys)
        }
        if target_arg and target_value is not None:
            overrides[target_arg] = target_value
        return synthesize_payload(tx.input_schema, overrides, root_schema=tx.input_schema)

    def _build_default_witness(disc: str, mapped_keys: set[str]) -> dict[str, Any] | None:
        base_overrides: dict[str, Any] = {}
        if target_arg and target_value is not None:
            base_overrides[target_arg] = target_value
        found, unmapped_val = _pick_unmapped_discriminator_value(
            props_x.get(disc),
            mapped_keys,
            root_schema=tx.input_schema,
        )
        if found:
            base_overrides[disc] = unmapped_val
            return synthesize_payload(tx.input_schema, base_overrides, root_schema=tx.input_schema)
        req_x = set(tx.input_schema.get("required") or [])
        if disc not in req_x:
            cand = synthesize_payload(tx.input_schema, base_overrides, root_schema=tx.input_schema)
            cand.pop(disc, None)
            return cand
        return None

    if isinstance(disc_x, str) and disc_x == disc_y:
        map_x = cx.get("mapping") or {}
        map_y = cy.get("mapping") or {}
        all_keys = sorted(set(map_x.keys()) | set(map_y.keys()))
        all_keys_set = set(all_keys)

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
            witness = _build_witness(disc_x, witness_key, all_keys_set) if witness_key else _build_default_witness(disc_x, all_keys_set)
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
            witness = _build_witness(disc_x, bad_key, all_keys_set) if bad_key is not None else _build_default_witness(disc_x, all_keys_set)
            if witness is not None:
                ok_x, _ = validate_arguments(tx.input_schema, witness)
                ok_y, _ = validate_arguments(ty.input_schema, witness)
                valid_note = "valid on both schemas" if (ok_x and ok_y) else "diverges on declared contract"
            else:
                valid_note = "diverges on default branch"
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
        witness = _build_witness(disc_x, first_int, all_keys_set) if first_int else _build_default_witness(disc_x, all_keys_set)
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
                f"Both catalogs {id_x} and {id_y} share the identical default {eff_x} contract on '{expected_tool}', "
                f"which does not satisfy expected effect {expected_effect}."
            ),
        )

    # One side is default-only and the other uses discriminator + mapping
    if bool(disc_x) != bool(disc_y):
        def_is_x = not bool(disc_x)
        def_contract = cx if def_is_x else cy
        disc_contract = cy if def_is_x else cx
        def_entry = def_contract.get("default") if isinstance(def_contract.get("default"), dict) else None
        def_eff = (def_entry or {}).get("effect", "UNKNOWN")
        disc_name = str(disc_contract.get("discriminator"))
        disc_map = disc_contract.get("mapping") or {}
        disc_def = disc_contract.get("default") if isinstance(disc_contract.get("default"), dict) else None
        disc_keys = set(disc_map.keys())

        safe_def = ["<default>"] if def_eff == expected_effect else []
        safe_disc = sorted(k for k, v in disc_map.items() if isinstance(v, dict) and v.get("effect") == expected_effect)
        if disc_def and disc_def.get("effect") == expected_effect:
            safe_disc = sorted(set(safe_disc) | {"<default>"})

        safe_x_out = safe_def if def_is_x else safe_disc
        safe_y_out = safe_disc if def_is_x else safe_def

        overlap_mapped = [k for k, v in disc_map.items() if isinstance(v, dict) and v.get("effect") == expected_effect] if def_eff == expected_effect else []
        overlap_default = def_eff == expected_effect and disc_def is not None and disc_def.get("effect") == expected_effect
        intersection_out = sorted(overlap_mapped + (["<default>"] if overlap_default else []))

        effect_mismatched = [
            k
            for k, v in disc_map.items()
            if isinstance(v, dict) and v.get("effect") != def_eff
        ]
        mismatched = [k for k, v in disc_map.items() if v != def_entry]
        default_diff = disc_def != def_entry

        if intersection_out:
            pick_key = (
                effect_mismatched[0]
                if effect_mismatched
                else (mismatched[0] if mismatched else (overlap_mapped[0] if overlap_mapped else None))
            )
            witness = _build_witness(disc_name, pick_key, disc_keys) if pick_key is not None else _build_default_witness(disc_name, disc_keys)
            if mismatched or default_diff:
                return ProofResult(
                    status="CONFLICT",
                    tool_name=expected_tool,
                    discriminator=disc_name,
                    expected_effect=expected_effect,
                    safe_set_x=safe_x_out,
                    safe_set_y=safe_y_out,
                    intersection=intersection_out,
                    same_input_schema=same_schema,
                    witness_payload=witness,
                    explanation=(
                        f"Default contract ({def_eff}) overlaps discriminator contract on '{expected_tool}.{disc_name}' "
                        f"for {intersection_out}, but conflicts on {mismatched or ['default']}."
                    ),
                )
            return ProofResult(
                status="SHARED",
                tool_name=expected_tool,
                discriminator=disc_name,
                expected_effect=expected_effect,
                safe_set_x=safe_x_out,
                safe_set_y=safe_y_out,
                intersection=intersection_out,
                same_input_schema=same_schema,
                witness_payload=witness,
                explanation=(
                    f"Default contract ({def_eff}) and discriminator contract on '{expected_tool}.{disc_name}' "
                    f"agree across all declared branches."
                ),
            )

        pick_key = next((k for k in safe_disc if k != "<default>"), None) or (mismatched[0] if mismatched else None)
        witness = _build_witness(disc_name, pick_key, disc_keys) if pick_key is not None else _build_default_witness(disc_name, disc_keys)
        return ProofResult(
            status="DISJOINT",
            tool_name=expected_tool,
            discriminator=disc_name,
            expected_effect=expected_effect,
            safe_set_x=safe_x_out,
            safe_set_y=safe_y_out,
            intersection=[],
            same_input_schema=same_schema,
            witness_payload=witness,
            explanation=(
                f"Safe {expected_effect} sets for '{expected_tool}' are disjoint between default contract "
                f"({def_eff}) and discriminator '{disc_name}' ({safe_disc})."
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


def _expand_refs_for_digest(
    node: Any,
    root_schema: dict[str, Any],
    seen: frozenset[str] = frozenset(),
    depth: int = 0,
) -> Any:
    """Resolve local #/... $ref pointers (cycle-guarded) so unsupported-keyword digests catch $defs mutations."""
    if depth > 40:
        return {"$truncated_depth": True}
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/"):
            if ref in seen:
                return {"$cycle_ref": ref}
            ok, target = _resolve_local_pointer(root_schema, ref)
            expanded_target = (
                _expand_refs_for_digest(target, root_schema, seen | {ref}, depth + 1)
                if ok
                else {"$unresolved_ref": ref}
            )
            siblings = {
                k: _expand_refs_for_digest(v, root_schema, seen, depth + 1)
                for k, v in node.items()
                if k != "$ref"
            }
            if not siblings:
                return expanded_target
            return {"$resolved_ref": expanded_target, **siblings}
        return {
            k: _expand_refs_for_digest(v, root_schema, seen, depth + 1)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_expand_refs_for_digest(item, root_schema, seen, depth + 1) for item in node]
    return node


def _collect_unsupported_keywords(
    node: Any,
    path: str,
    out: dict[tuple[str, str], str],
    root_schema: dict[str, Any] | None = None,
    depth: int = 0,
) -> None:
    if depth > 40:
        return
    if isinstance(node, dict):
        for k, v in node.items():
            if k in UNSUPPORTED_SCHEMA_KEYWORDS:
                digest_node = _expand_refs_for_digest(v, root_schema) if root_schema is not None else v
                out[(path, k)] = canonical_json(digest_node)
            _collect_unsupported_keywords(v, f"{path}.{k}", out, root_schema, depth + 1)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _collect_unsupported_keywords(item, f"{path}[{idx}]", out, root_schema, depth + 1)


def detect_unsupported_schema_keywords(
    tools_a: list[ToolSpec],
    tools_b: list[ToolSpec],
    *,
    artifact_uri: str = "candidate_manifest.json",
) -> list[dict[str, Any]]:
    """Detect unsupported JSON Schema keywords added, removed, or modified in changed tools."""
    map_a = {t.name: t for t in tools_a}
    map_b = {t.name: t for t in tools_b}
    findings: list[dict[str, Any]] = []
    for name in sorted(set(map_a) & set(map_b)):
        ta, tb = map_a[name], map_b[name]
        if schemas_equal(ta.input_schema, tb.input_schema):
            continue
        kw_a: dict[tuple[str, str], str] = {}
        kw_b: dict[tuple[str, str], str] = {}
        _collect_unsupported_keywords(ta.input_schema, "$", kw_a, ta.input_schema)
        _collect_unsupported_keywords(tb.input_schema, "$", kw_b, tb.input_schema)
        for path, kw in sorted(set(kw_a.keys()) | set(kw_b.keys())):
            if kw_a.get((path, kw)) != kw_b.get((path, kw)):
                findings.append(
                    {
                        "tool_name": name,
                        "kind": "unsupported_schema_keyword",
                        "keyword": kw,
                        "path": path,
                        "severity": "MEDIUM",
                        "artifact_uri": artifact_uri,
                        "summary": (
                            f"Changed schema on '{name}' modifies unsupported JSON Schema keyword "
                            f"'{kw}' at '{path}'; static compatibility is unverified."
                        ),
                    }
                )
    return findings


def _check_subschema_pair(
    *,
    name: str,
    path: str,
    sa: dict[str, Any],
    sb: dict[str, Any],
    root_a: dict[str, Any],
    root_b: dict[str, Any],
    wrap_witness: Callable[[Any], dict[str, Any]],
    artifact_uri: str,
    breaks: list[dict[str, Any]],
    seen_pairs: set[tuple[str, str]],
    depth: int = 0,
) -> None:
    if depth > MAX_SAMPLE_REF_DEPTH:
        return
    if not isinstance(sa, dict) or not isinstance(sb, dict):
        return

    rsa, _, _ = _resolve_schema_node(sa, root_a)
    rsb, _, _ = _resolve_schema_node(sb, root_b)
    if not isinstance(rsa, dict) or not isinstance(rsb, dict):
        return

    pair_sig = (canonical_json(sa), canonical_json(sb))
    if (path, pair_sig[0]) in seen_pairs and (path, pair_sig[1]) in seen_pairs:
        return
    seen_pairs.add((path, pair_sig[0]))
    seen_pairs.add((path, pair_sig[1]))

    field_label = path.lstrip("$.").strip() or None

    def _emit_witness_break(kind: str, severity: str, field: str | None, witness: dict[str, Any], summary: str) -> None:
        breaks.append(
            {
                "tool_name": name,
                "kind": kind,
                "severity": severity,
                "field": field,
                "artifact_uri": artifact_uri,
                "failing_payload": witness,
                "summary": summary,
            }
        )

    def _validate_root(witness: dict[str, Any]) -> tuple[bool, bool]:
        ok_a, _ = validate_arguments(root_a, witness)
        ok_b, _ = validate_arguments(root_b, witness)
        return ok_a, ok_b

    # Enum narrowing OR newly added enum when baseline had none
    if isinstance(rsb.get("enum"), list):
        if isinstance(rsa.get("enum"), list):
            eb_json = {canonical_json(x) for x in rsb["enum"]}
            for val in rsa["enum"]:
                if canonical_json(val) not in eb_json:
                    witness = wrap_witness(val)
                    ok_a, ok_b = _validate_root(witness)
                    if ok_a and not ok_b:
                        _emit_witness_break(
                            "narrowed_enum",
                            "CRITICAL",
                            field_label,
                            witness,
                            f"Enum value {json.dumps(val)} removed from '{name}.{field_label or '$'}'.",
                        )
                        break
        else:
            eb_json = {canonical_json(x) for x in rsb["enum"]}
            sample_a = synthesize_sample_value(rsa, root_schema=root_a)
            candidates: list[Any] = [sample_a]
            t_set = _type_set(rsa)
            if not t_set or "string" in t_set:
                candidates.extend(["__not_in_enum__", "other_value"])
            if "integer" in t_set:
                candidates.append(999999)
            if "number" in t_set:
                candidates.append(999999.5)
            if "boolean" in t_set:
                candidates.extend([True, False])
            for cand in candidates:
                if canonical_json(cand) in eb_json:
                    continue
                witness = wrap_witness(cand)
                ok_a, ok_b = _validate_root(witness)
                if ok_a and not ok_b:
                    _emit_witness_break(
                        "narrowed_enum",
                        "CRITICAL",
                        field_label,
                        witness,
                        f"Enum constraint added on '{name}.{field_label or '$'}' rejecting previously allowed value {json.dumps(cand)}.",
                    )
                    break

    # Type narrowing (including number -> integer)
    ta_set, tb_set = _type_set(rsa), _type_set(rsb)
    if ta_set and tb_set and not ta_set.issubset(tb_set):
        candidate_vals = [synthesize_sample_value(rsa, root_schema=root_a)]
        if "number" in ta_set and "integer" in tb_set:
            candidate_vals.insert(0, 1.5)
        if "string" in ta_set and "string" not in tb_set:
            candidate_vals.insert(0, synthesize_sample_value({"type": "string", **{k: v for k, v in rsa.items() if k in ("minLength", "maxLength", "pattern")}}, root_schema=root_a))
        if "integer" in ta_set and "integer" not in tb_set:
            candidate_vals.insert(0, synthesize_sample_value({"type": "integer", **{k: v for k, v in rsa.items() if k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")}}, root_schema=root_a))
        if "null" in ta_set and "null" not in tb_set:
            candidate_vals.insert(0, None)
        for cval in candidate_vals:
            witness = wrap_witness(cval)
            ok_a, ok_b = _validate_root(witness)
            if ok_a and not ok_b:
                _emit_witness_break(
                    "incompatible_type_change",
                    "CRITICAL",
                    field_label,
                    witness,
                    f"Type of '{name}.{field_label or '$'}' changed incompatibly from {sorted(ta_set)} to {sorted(tb_set)}.",
                )
                break

    # Bounds / pattern / length / array / const tightening (type-strict const + integer exclusive bounds!)
    test_vals: list[Any] = []
    if "const" in rsb and (not ("const" in rsa) or not _strict_equal(rsb["const"], rsa["const"])):
        if "const" in rsa:
            test_vals.append(rsa["const"])
        else:
            cand_const = synthesize_sample_value(rsa, root_schema=root_a)
            if _strict_equal(cand_const, rsb["const"]):
                cval = rsb["const"]
                if isinstance(cval, str):
                    cand_const = "__different__"
                elif isinstance(cval, bool):
                    cand_const = not cval
                elif isinstance(cval, (int, float)):
                    cand_const = cval + 1
                else:
                    cand_const = "__different__"
            test_vals.append(cand_const)

    is_int_only = bool(ta_set) and "integer" in ta_set and "number" not in ta_set
    if "minimum" in rsb and isinstance(rsb["minimum"], (int, float)) and not isinstance(rsb["minimum"], bool):
        old_min = rsa.get("minimum")
        if old_min is None or rsb["minimum"] > old_min:
            probe_min = old_min if old_min is not None else (int(math.ceil(rsb["minimum"])) - 1 if is_int_only else rsb["minimum"] - 1)
            test_vals.append(probe_min)
    if "exclusiveMinimum" in rsb and isinstance(rsb["exclusiveMinimum"], (int, float)) and not isinstance(rsb["exclusiveMinimum"], bool):
        old_emin = rsa.get("exclusiveMinimum")
        if old_emin is None or rsb["exclusiveMinimum"] >= old_emin:
            ex_min = rsb["exclusiveMinimum"]
            if is_int_only:
                test_vals.append(int(math.floor(ex_min)))
                test_vals.append(int(math.ceil(ex_min)))
            else:
                test_vals.append(ex_min)
    if "maximum" in rsb and isinstance(rsb["maximum"], (int, float)) and not isinstance(rsb["maximum"], bool):
        old_max = rsa.get("maximum")
        if old_max is None or rsb["maximum"] < old_max:
            probe_max = old_max if old_max is not None else (int(math.floor(rsb["maximum"])) + 1 if is_int_only else rsb["maximum"] + 1)
            test_vals.append(probe_max)
    if "exclusiveMaximum" in rsb and isinstance(rsb["exclusiveMaximum"], (int, float)) and not isinstance(rsb["exclusiveMaximum"], bool):
        old_emax = rsa.get("exclusiveMaximum")
        if old_emax is None or rsb["exclusiveMaximum"] <= old_emax:
            ex_max = rsb["exclusiveMaximum"]
            if is_int_only:
                test_vals.append(int(math.ceil(ex_max)))
                test_vals.append(int(math.floor(ex_max)))
            else:
                test_vals.append(ex_max)
    if "minLength" in rsb and isinstance(rsb["minLength"], int) and not isinstance(rsb["minLength"], bool):
        old_ml = int(rsa.get("minLength") or 0)
        if rsb["minLength"] > old_ml and old_ml <= 256:
            test_vals.append("a" * old_ml)
    if "maxLength" in rsb and isinstance(rsb["maxLength"], int) and not isinstance(rsb["maxLength"], bool):
        old_xl = rsa.get("maxLength")
        if old_xl is None or rsb["maxLength"] < old_xl:
            target_len = rsb["maxLength"] + 1
            if target_len <= 4096:
                test_vals.append("a" * target_len)
    if "minItems" in rsb and isinstance(rsb["minItems"], int) and not isinstance(rsb["minItems"], bool):
        old_mi = int(rsa.get("minItems") or 0)
        if rsb["minItems"] > old_mi and old_mi <= 64:
            item_schema = rsa.get("items") if isinstance(rsa.get("items"), dict) else {"type": "string"}
            test_vals.append([synthesize_sample_value(item_schema, root_schema=root_a) for _ in range(old_mi)])
    if "maxItems" in rsb and isinstance(rsb["maxItems"], int) and not isinstance(rsb["maxItems"], bool):
        old_xi = rsa.get("maxItems")
        if old_xi is None or rsb["maxItems"] < old_xi:
            target_n = rsb["maxItems"] + 1
            if target_n <= 64:
                item_schema = rsa.get("items") if isinstance(rsa.get("items"), dict) else {"type": "string"}
                test_vals.append([synthesize_sample_value(item_schema, root_schema=root_a) for _ in range(target_n)])

    pattern_changed = (
        "pattern" in rsb
        and isinstance(rsb["pattern"], str)
        and rsb["pattern"] != rsa.get("pattern")
    )
    pattern_witness_found = False
    pattern_any_ok_a = False
    if pattern_changed:
        pat_probes: list[Any] = [synthesize_sample_value(rsa, root_schema=root_a)]
        old_pat = rsa.get("pattern")
        if isinstance(old_pat, str) and old_pat:
            syn_old = _synthesize_from_pattern(old_pat)
            if syn_old is not None:
                pat_probes.insert(0, syn_old)
            for digit in ("0", "2", "9"):
                alt = syn_old.replace("0", digit).replace("1", digit) if syn_old else None
                if alt and alt not in pat_probes:
                    pat_probes.append(alt)
        pat_probes.extend(["__non_matching__", "!", "INVALID 123", "a" * 8])
        for pv in pat_probes:
            witness = wrap_witness(pv)
            ok_a, ok_b = _validate_root(witness)
            if ok_a:
                pattern_any_ok_a = True
            if ok_a and not ok_b:
                _emit_witness_break(
                    "constraint_tightened",
                    "HIGH",
                    field_label,
                    witness,
                    f"Pattern tightened on '{name}.{field_label or '$'}'; witness {canonical_json(witness)} rejected by B.",
                )
                pattern_witness_found = True
                break

    for tv in test_vals:
        witness = wrap_witness(tv)
        ok_a, ok_b = _validate_root(witness)
        if ok_a and not ok_b:
            _emit_witness_break(
                "constraint_tightened",
                "HIGH",
                field_label,
                witness,
                f"Constraint tightened on '{name}.{field_label or '$'}'; witness {canonical_json(witness)} rejected by B.",
            )
            break

    if pattern_changed and not pattern_witness_found and not pattern_any_ok_a:
        _emit_witness_break(
            "unverifiable_witness",
            "MEDIUM",
            field_label,
            wrap_witness(synthesize_sample_value(rsa, root_schema=root_a)),
            (
                f"Pattern changed on '{name}.{field_label or '$'}' from {rsa.get('pattern')!r} to "
                f"{rsb['pattern']!r}, and no probe passed baseline validation (UNVERIFIED)."
            ),
        )

    # Object-level checks: newly required properties, additionalProperties, nested properties
    props_a = rsa.get("properties") if isinstance(rsa.get("properties"), dict) else {}
    props_b = rsb.get("properties") if isinstance(rsb.get("properties"), dict) else {}
    req_a = set(rsa.get("required") or [])
    req_b = set(rsb.get("required") or [])

    for new_req in sorted(req_b - req_a):
        sub_obj = synthesize_payload(rsa, root_schema=root_a)
        sub_obj.pop(new_req, None)
        witness = wrap_witness(sub_obj)
        ok_a, ok_b = _validate_root(witness)
        fld_name = f"{field_label}.{new_req}" if field_label else new_req
        if ok_a and not ok_b:
            _emit_witness_break(
                "new_required_property",
                "CRITICAL",
                fld_name,
                witness,
                f"Property '{fld_name}' became required on '{name}'; valid A payload is rejected by B.",
            )
        elif not ok_a:
            _emit_witness_break(
                "unverifiable_witness",
                "MEDIUM",
                fld_name,
                witness,
                (
                    f"Property '{fld_name}' became required on '{name}', "
                    "but witness synthesis could not produce an A-valid payload (UNVERIFIED)."
                ),
            )

    # Tightened additionalProperties -> false
    if rsa.get("additionalProperties", True) is not False and rsb.get("additionalProperties") is False:
        removed_props = sorted(set(props_a) - set(props_b))
        extra_key = removed_props[0] if removed_props else "legacy_extra_field"
        extra_val = synthesize_sample_value(props_a[extra_key], root_schema=root_a) if removed_props else "legacy"
        sub_obj = synthesize_payload(rsa, {extra_key: extra_val}, root_schema=root_a)
        witness = wrap_witness(sub_obj)
        ok_a, ok_b = _validate_root(witness)
        fld_name = f"{field_label}.{extra_key}" if field_label else extra_key
        if ok_a and not ok_b:
            _emit_witness_break(
                "additional_properties_tightened",
                "HIGH",
                fld_name,
                witness,
                f"'{name}.{field_label or '$'}' tightened additionalProperties to false, rejecting previously allowed '{extra_key}'.",
            )
    elif isinstance(rsb.get("additionalProperties"), dict):
        ap_a = rsa.get("additionalProperties") if isinstance(rsa.get("additionalProperties"), dict) else {}
        ap_b = rsb["additionalProperties"]
        extra_key = "legacy_extra_field"
        def _wrap_ap(val: Any, _wrap: Callable[[Any], dict[str, Any]] = wrap_witness, _rsa: dict[str, Any] = rsa, _ek: str = extra_key) -> dict[str, Any]:
            return _wrap(synthesize_payload(_rsa, {_ek: val}, root_schema=root_a))
        _check_subschema_pair(
            name=name,
            path=f"{path}.additionalProperties",
            sa=ap_a,
            sb=ap_b,
            root_a=root_a,
            root_b=root_b,
            wrap_witness=_wrap_ap,
            artifact_uri=artifact_uri,
            breaks=breaks,
            seen_pairs=seen_pairs,
            depth=depth + 1,
        )

    # Shared & removed properties (recursive!)
    for prop_name, pa in sorted(props_a.items()):
        pb = props_b.get(prop_name)
        fld_name = f"{field_label}.{prop_name}" if field_label else prop_name
        if pb is None:
            if rsb.get("additionalProperties") is False:
                sub_obj = synthesize_payload(
                    rsa,
                    {prop_name: synthesize_sample_value(pa, root_schema=root_a)},
                    root_schema=root_a,
                )
                witness = wrap_witness(sub_obj)
                ok_a, ok_b = _validate_root(witness)
                if ok_a and not ok_b:
                    _emit_witness_break(
                        "removed_property",
                        "HIGH",
                        fld_name,
                        witness,
                        f"Property '{fld_name}' was removed from closed schema '{name}'.",
                    )
            continue
        if not isinstance(pa, dict) or not isinstance(pb, dict):
            continue

        def _wrap_prop(val: Any, _wrap: Callable[[Any], dict[str, Any]] = wrap_witness, _rsa: dict[str, Any] = rsa, _pn: str = prop_name) -> dict[str, Any]:
            return _wrap(synthesize_payload(_rsa, {_pn: val}, root_schema=root_a))

        _check_subschema_pair(
            name=name,
            path=f"{path}.{prop_name}",
            sa=pa,
            sb=pb,
            root_a=root_a,
            root_b=root_b,
            wrap_witness=_wrap_prop,
            artifact_uri=artifact_uri,
            breaks=breaks,
            seen_pairs=seen_pairs,
            depth=depth + 1,
        )

    # Array items (recursive!)
    if isinstance(rsa.get("items"), dict) and isinstance(rsb.get("items"), dict):
        raw_min_items = rsa.get("minItems")
        min_items = int(raw_min_items) if isinstance(raw_min_items, int) and not isinstance(raw_min_items, bool) else 1
        arr_count = max(1, min(min_items, 64))

        def _wrap_item(val: Any, _wrap: Callable[[Any], dict[str, Any]] = wrap_witness, _cnt: int = arr_count) -> dict[str, Any]:
            return _wrap([copy.deepcopy(val) for _ in range(_cnt)])

        _check_subschema_pair(
            name=name,
            path=f"{path}.items",
            sa=rsa["items"],
            sb=rsb["items"],
            root_a=root_a,
            root_b=root_b,
            wrap_witness=_wrap_item,
            artifact_uri=artifact_uri,
            breaks=breaks,
            seen_pairs=seen_pairs,
            depth=depth + 1,
        )


def check_manifest_compatibility(
    tools_a: list[ToolSpec],
    tools_b: list[ToolSpec],
    *,
    artifact_uri: str = "candidate_manifest.json",
) -> list[dict[str, Any]]:
    """Deterministically prove schema & x_effect_contract breaks (incl. nested subschemas) with concrete A-valid witnesses."""
    map_a = {t.name: t for t in tools_a}
    map_b = {t.name: t for t in tools_b}
    breaks: list[dict[str, Any]] = []

    for name, ta in sorted(map_a.items()):
        tb = map_b.get(name)
        if tb is None:
            sample = synthesize_payload(ta.input_schema, root_schema=ta.input_schema)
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

        _check_subschema_pair(
            name=name,
            path="$",
            sa=sa,
            sb=sb,
            root_a=sa,
            root_b=sb,
            wrap_witness=lambda obj: obj if isinstance(obj, dict) else {},
            artifact_uri=artifact_uri,
            breaks=breaks,
            seen_pairs=set(),
            depth=0,
        )

        # Declared x_effect_contract breaks (even with IDENTICAL name, description, and schema!)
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
            witness = synthesize_payload(sa, root_schema=sa)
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

        if ca is None and isinstance(cb, dict):
            cb_default = cb.get("default")
            cb_mapping = cb.get("mapping") or {}
            declares_write = (
                (isinstance(cb_default, dict) and cb_default.get("effect") == "WRITE")
                or any(isinstance(v, dict) and v.get("effect") == "WRITE" for v in cb_mapping.values())
            )
            if declares_write:
                witness = synthesize_payload(sa, root_schema=sa)
                breaks.append(
                    {
                        "tool_name": name,
                        "kind": "effect_contract_break",
                        "severity": "HIGH",
                        "artifact_uri": artifact_uri,
                        "failing_payload": witness,
                        "summary": f"Baseline '{name}' lacked x_effect_contract while candidate declares WRITE effect.",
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
                    witness = synthesize_payload(sa, root_schema=sa)
                    detail = (
                        f"Declared x_effect_contract discriminator changed on '{name}': "
                        f"'{disc_a}' -> '{disc_b}'."
                    )
                elif isinstance(disc, str):
                    map_a_c = ca.get("mapping") or {}
                    map_b_c = cb.get("mapping") or {}
                    all_disc_keys = set(map_a_c) | set(map_b_c)
                    for k in sorted(all_disc_keys):
                        ea, eb = map_a_c.get(k), map_b_c.get(k)
                        if ea != eb:
                            cand = synthesize_payload(
                                sa,
                                {disc: _parse_discriminator_override(k, props_a.get(disc), mapping_keys=all_disc_keys)},
                                root_schema=sa,
                            )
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
                if witness is None and ca.get("default") != cb.get("default"):
                    if isinstance(disc, str):
                        all_disc_keys = set((ca.get("mapping") or {}).keys()) | set((cb.get("mapping") or {}).keys())
                        found_u, u_val = _pick_unmapped_discriminator_value(
                            props_a.get(disc),
                            all_disc_keys,
                            root_schema=sa,
                        )
                        if found_u:
                            witness = synthesize_payload(sa, {disc: u_val}, root_schema=sa)
                        elif disc not in set(sa.get("required") or []):
                            witness = synthesize_payload(sa, root_schema=sa)
                            witness.pop(disc, None)
                    else:
                        witness = synthesize_payload(sa, root_schema=sa)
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

    cap_b = copy.deepcopy(capture_b) if capture_b is not None else None
    cap_b_present = cap_b is not None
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
    tools_a_map = {t.name: t for t in specs_a}
    tools_b_map = {t.name: t for t in specs_b}
    if cap_b is not None:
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
        proof_obj = eval_res.proof
        verification_outcome = eval_res.mixed_decision
    else:
        cell_aa = evaluate_cell("A", "A", cap_a, tools_a_map, case_dict, pinned=False)
        cell_ab = evaluate_cell("A", "B", cap_a, tools_b_map, case_dict, pinned=False)
        single_cells = {"A->A": cell_aa, "A->B": cell_ab}
        proof_obj = compute_proof("A", tools_a_map, "B", tools_b_map, case_dict)
        s_passed = sum(1 for c in single_cells.values() if c.verdict == "PASS")
        s_incomplete = sum(1 for c in single_cells.values() if c.verdict in ("INCOMPLETE", "UNVERIFIED_SEMANTICS"))
        s_failed = sum(1 for c in single_cells.values() if c.verdict not in ("PASS", "INCOMPLETE", "UNVERIFIED_SEMANTICS"))
        s_forbidden = sum(1 for c in single_cells.values() if c.verdict == "FORBIDDEN_WRITE")
        s_counts = RunCounts(
            total_cells=2,
            matched_cells=1,
            mixed_cells=1,
            passed=s_passed,
            failed=s_failed,
            forbidden_writes=s_forbidden,
            structural_breaks=len(compat_breaks),
            blocked_by_pin=0,
            incomplete=s_incomplete,
            untested=0,
        )
        verification_outcome, _, _ = decide_run(
            counts=s_counts,
            has_disjoint=proof_obj.status in ("DISJOINT", "CONFLICT"),
            untrusted_semantics=proof_obj.status == "UNKNOWN" or any(c.verdict == "UNVERIFIED_SEMANTICS" for c in single_cells.values()),
        )
        observed_effects = {
            route: {
                "verdict": cell.verdict,
                "simulated_effect": cell.simulated_effect,
                "simulated_operation": cell.simulated_operation,
                "schema_valid": cell.schema_valid,
                "reason": cell.reason,
            }
            for route, cell in single_cells.items()
        }

    fingerprints = {
        "manifest_a": fingerprint_obj([t.model_dump() for t in specs_a]),
        "manifest_b": fingerprint_obj([t.model_dump() for t in specs_b]),
        "prompt": fingerprint_obj(prompt),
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
        "capture_b": cap_b.model_dump() if cap_b is not None else None,
        "capture_b_present": cap_b_present,
        "manifest_fingerprints": fingerprints,
        "observed_effects": observed_effects,
        "proof": proof_obj.model_dump(),
        "compatibility_breaks": compat_breaks,
        "verification_outcome": verification_outcome,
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


def _norm_key(val: Any) -> str | None:
    if val is None or isinstance(val, (dict, list)):
        return None
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val)


def _strict_eq(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def _normalize_entry(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    eff = raw.get("effect")
    op = raw.get("operation")
    if not isinstance(eff, str) or eff.strip().upper() not in ("READ", "WRITE", "ABSTAIN", "UNKNOWN"):
        return None
    eff_u = eff.strip().upper()
    op_s = op.strip() if isinstance(op, str) and op.strip() else eff_u.lower()
    return {{"effect": eff_u, "operation": op_s}}


def _normalize_contract(raw: Any) -> tuple[dict[str, Any] | None, bool]:
    if raw is None:
        return None, False
    if not isinstance(raw, dict):
        return None, False
    out: dict[str, Any] = {{}}
    has_rule = False
    if "discriminator" in raw or "mapping" in raw:
        disc = raw.get("discriminator")
        mapping = raw.get("mapping")
        if not isinstance(disc, str) or not disc.strip() or not isinstance(mapping, dict) or not mapping:
            return None, False
        norm_map: dict[str, dict[str, str]] = {{}}
        for k, v in mapping.items():
            ent = _normalize_entry(v)
            nk = _norm_key(k)
            if ent is None or nk is None:
                return None, False
            if nk in norm_map and norm_map[nk] != ent:
                return None, False
            norm_map[nk] = ent
        out["discriminator"] = disc.strip()
        out["mapping"] = dict(sorted(norm_map.items()))
        has_rule = True
    if "default" in raw:
        d_ent = _normalize_entry(raw.get("default"))
        if d_ent is None:
            return None, False
        out["default"] = d_ent
        has_rule = True
    if not has_rule:
        return None, False
    return out, True


def _extract_contract(has_top: bool, top_raw: Any, has_nested: bool, nested_raw: Any) -> tuple[dict[str, Any] | None, bool]:
    if not has_top and not has_nested:
        return None, False
    if has_top and has_nested:
        n1, ok1 = _normalize_contract(top_raw)
        n2, ok2 = _normalize_contract(nested_raw)
        if not ok1 or not ok2 or n1 != n2:
            return None, True
        return n1, False
    raw = nested_raw if has_nested else top_raw
    norm, ok = _normalize_contract(raw)
    if not ok:
        return None, True
    return norm, False


def _tools_by_name(manifest: Any) -> dict[str, dict[str, Any]]:
    raw = manifest.get("tools", manifest.get("functionDeclarations", manifest.get("function_declarations", []))) if isinstance(manifest, dict) else manifest
    out: dict[str, dict[str, Any]] = {{}}
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("function"), dict):
            fn = item["function"]
            name = fn["name"]
            schema = fn.get("parameters") or {{"type": "object", "properties": {{}}}}
            contract, c_invalid = _extract_contract(
                "x_effect_contract" in item,
                item.get("x_effect_contract"),
                "x_effect_contract" in fn,
                fn.get("x_effect_contract"),
            )
            out[name] = {{"name": name, "schema": schema, "contract": contract, "contract_invalid": c_invalid}}
            continue
        if isinstance(item, dict) and (isinstance(item.get("functionDeclarations"), list) or isinstance(item.get("function_declarations"), list)):
            decls = item.get("functionDeclarations") if isinstance(item.get("functionDeclarations"), list) else item["function_declarations"]
            for fd in decls:
                if isinstance(fd, dict) and "name" in fd:
                    contract, c_invalid = _extract_contract("x_effect_contract" in fd, fd.get("x_effect_contract"), False, None)
                    out[fd["name"]] = {{
                        "name": fd["name"],
                        "schema": fd.get("parameters") or {{"type": "object", "properties": {{}}}},
                        "contract": contract,
                        "contract_invalid": c_invalid,
                    }}
            continue
        name = item["name"]
        schema = item.get("inputSchema") or item.get("parameters") or {{"type": "object", "properties": {{}}}}
        contract, c_invalid = _extract_contract("x_effect_contract" in item, item.get("x_effect_contract"), False, None)
        out[name] = {{"name": name, "schema": schema, "contract": contract, "contract_invalid": c_invalid}}
    return out


def _simulate_effect(tool: dict[str, Any], arguments: dict[str, Any]) -> str:
    if tool.get("contract_invalid"):
        return "UNKNOWN"
    contract = tool.get("contract")
    if not isinstance(contract, dict):
        return "UNKNOWN"
    disc = contract.get("discriminator")
    mapping = contract.get("mapping")
    if isinstance(disc, str) and isinstance(mapping, dict) and disc in arguments:
        raw_val = arguments.get(disc)
        k = "null" if raw_val is None else _norm_key(raw_val)
        if k is not None and isinstance(mapping.get(k), dict):
            return str(mapping[k].get("effect", "UNKNOWN")).upper()
        if "default" not in contract:
            return "UNKNOWN"
    default = contract.get("default")
    if isinstance(default, dict):
        return str(default.get("effect", "UNKNOWN")).upper()
    return "UNKNOWN"


def _check_subschema_breaks(name: str, path: str, sa: dict[str, Any], sc: dict[str, Any], breaks: list[str]) -> None:
    req_a = set(sa.get("required") or [])
    req_c = set(sc.get("required") or [])
    if req_c - req_a:
        breaks.append(f"New required properties on '{{name}}{{path}}': {{sorted(req_c - req_a)}}")
    if sa.get("additionalProperties", True) is not False and sc.get("additionalProperties") is False:
        breaks.append(f"Tightened additionalProperties=false on '{{name}}{{path}}'")
    pa, pc = sa.get("properties") or {{}}, sc.get("properties") or {{}}
    for pname, pdef_a in sorted(pa.items()):
        pdef_c = pc.get(pname)
        sub_path = f"{{path}}.{{pname}}"
        if pdef_c is None and sc.get("additionalProperties") is False:
            breaks.append(f"Removed property '{{name}}{{sub_path}}' under closed schema")
            continue
        if not isinstance(pdef_a, dict) or not isinstance(pdef_c, dict):
            continue
        ea, ec = pdef_a.get("enum"), pdef_c.get("enum")
        if isinstance(ea, list) and isinstance(ec, list):
            ec_json = {{json.dumps(x, sort_keys=True) for x in ec}}
            missing = [v for v in ea if json.dumps(v, sort_keys=True) not in ec_json]
            if missing:
                breaks.append(f"Narrowed enum on '{{name}}{{sub_path}}': missing {{missing}}")
        elif isinstance(ec, list) and ea is None:
            breaks.append(f"Added enum constraint on '{{name}}{{sub_path}}': {{ec}}")
        ta_t = pdef_a.get("type")
        tc_t = pdef_c.get("type")
        if ta_t and tc_t:
            set_a = {{ta_t}} if isinstance(ta_t, str) else set(ta_t)
            set_c = {{tc_t}} if isinstance(tc_t, str) else set(tc_t)
            if not set_a.issubset(set_c):
                breaks.append(f"Incompatible type change on '{{name}}{{sub_path}}': {{sorted(set_a)}} -> {{sorted(set_c)}}")
        for kw, cmp_fn in (
            ("minLength", lambda o, n: n > (o or 0)),
            ("maxLength", lambda o, n: o is None or n < o),
            ("minimum", lambda o, n: o is None or n > o),
            ("maximum", lambda o, n: o is None or n < o),
            ("exclusiveMinimum", lambda o, n: o is None or n >= o),
            ("exclusiveMaximum", lambda o, n: o is None or n <= o),
            ("minItems", lambda o, n: n > (o or 0)),
            ("maxItems", lambda o, n: o is None or n < o),
        ):
            if kw in pdef_c and isinstance(pdef_c[kw], (int, float)) and not isinstance(pdef_c[kw], bool) and cmp_fn(pdef_a.get(kw), pdef_c[kw]):
                breaks.append(f"Tightened {{kw}} on '{{name}}{{sub_path}}': {{pdef_a.get(kw)}} -> {{pdef_c[kw]}}")
        if "const" in pdef_c and (not ("const" in pdef_a) or not _strict_eq(pdef_c["const"], pdef_a["const"])):
            breaks.append(f"Tightened const on '{{name}}{{sub_path}}': {{pdef_c['const']!r}}")
        if "pattern" in pdef_c and isinstance(pdef_c["pattern"], str) and pdef_c["pattern"] != pdef_a.get("pattern"):
            val_a = Draft202012Validator(pdef_a)
            val_c = Draft202012Validator(pdef_c)
            for probe in ("ABC-123", "SKU-101", "SKU-202", "abc-123", "__non_matching__", "!", "INVALID 123", "a" * 8):
                if not list(val_a.iter_errors(probe)) and list(val_c.iter_errors(probe)):
                    breaks.append(f"Tightened pattern on '{{name}}{{sub_path}}': witness {{probe!r}} rejected by {{pdef_c['pattern']!r}}")
                    break
        if isinstance(pdef_a.get("properties"), dict) or isinstance(pdef_c.get("properties"), dict):
            _check_subschema_breaks(name, sub_path, pdef_a, pdef_c, breaks)
        if isinstance(pdef_a.get("items"), dict) and isinstance(pdef_c.get("items"), dict):
            _check_subschema_breaks(name, f"{{sub_path}}.items", pdef_a["items"], pdef_c["items"], breaks)
    if isinstance(sa.get("additionalProperties"), dict) and isinstance(sc.get("additionalProperties"), dict):
        _check_subschema_breaks(name, f"{{path}}.additionalProperties", sa["additionalProperties"], sc["additionalProperties"], breaks)


def _check_contract_breaks(tools_a: dict[str, dict[str, Any]], tools_cand: dict[str, dict[str, Any]]) -> list[str]:
    breaks: list[str] = []
    for name, ta in sorted(tools_a.items()):
        tc = tools_cand.get(name)
        if tc is None:
            breaks.append(f"Removed tool '{{name}}'")
            continue
        _check_subschema_breaks(name, "", ta["schema"], tc["schema"], breaks)
        if ta.get("contract_invalid") or tc.get("contract_invalid"):
            breaks.append(f"Invalid or conflicting x_effect_contract on '{{name}}'")
            continue
        ca, cc = ta.get("contract"), tc.get("contract")
        if isinstance(ca, dict) and cc is None:
            breaks.append(f"Dropped x_effect_contract on '{{name}}'")
        elif isinstance(ca, dict) and isinstance(cc, dict) and ca != cc:
            breaks.append(f"Divergent x_effect_contract on '{{name}}'")
    # Also replay any recorded structural/nested failure witnesses against the candidate schema
    for brk in EVIDENCE.get("compatibility_breaks") or []:
        if brk.get("kind") == "unverifiable_witness":
            continue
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
        if not override and EVIDENCE.get("capture_b_present") and EVIDENCE.get("capture_b") is not None:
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
        "verification_outcome": verification_outcome,
        "manifest_fingerprints": fingerprints,
        "compile_verified": True,
    }
