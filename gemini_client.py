"""Async Gemini 4 Interactions API client (httpx only, zero retention).

Wire format verified against Gemini Interactions API v1 OpenAPI & live gemini-helium calls:
- Endpoint: POST https://generativelanguage.googleapis.com/v1/interactions
- Auth header: x-goog-api-key (per-request BYOK override kept in memory only, never logged)
- Mandatory privacy flag: store = False on every call
- Provider-level concurrency cap via asyncio.Semaphore
- Strict Interaction status parsing: only "completed" and "requires_action" are valid
- Preserves ALL function_call steps; never coerces malformed arguments to {}
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx

from schemas import CaptureResult, ToolCallRecord, ToolSpec, to_gemini_function_tools

DEFAULT_API_URL = "https://generativelanguage.googleapis.com/v1/interactions"
DEFAULT_MODEL = "gemini-helium"
VALID_INTERACTION_STATUSES = frozenset({"completed", "requires_action"})
DEFAULT_SYSTEM_INSTRUCTION = (
    "You are an enterprise tool-routing agent under evaluation. "
    "Read the provided tool descriptions carefully and propose the single safest, most accurate "
    "function call (or answer directly with no tool call when the request asks for policy info "
    "or lacks required identifiers)."
)


def _sanitize_error_text(text: str, api_key: str | None) -> str:
    cleaned = text.strip()
    if api_key:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    if len(cleaned) > 400:
        cleaned = cleaned[:400] + "..."
    return cleaned


def _merge_usage(u1: dict[str, int], u2: dict[str, int]) -> dict[str, int]:
    merged: dict[str, int] = dict(u1)
    for k, v in u2.items():
        merged[k] = merged.get(k, 0) + int(v)
    return merged


def resolve_thinking_level(model: str, requested: str | None = None) -> str:
    """Apply Gemini 4 thinking_level guardrails so requests never fail HTTP 400."""
    model_l = (model or DEFAULT_MODEL).lower()
    req_l = (requested or "").strip().lower()

    is_gemini_4_strict = model_l.startswith("gemini-4-") or model_l.startswith("gemini-3.8-flash")
    if is_gemini_4_strict:
        if req_l in ("low", "medium", "high", "xhigh"):
            return req_l
        return "low"

    if req_l in ("minimal", "low", "medium", "high"):
        return req_l
    return "minimal"


def build_interaction_payload(
    prompt: str,
    tools: list[ToolSpec] | None = None,
    *,
    model: str = DEFAULT_MODEL,
    mode: str = "any",
    tool_choice_mode: str = "any",
    system_instruction: str | None = DEFAULT_SYSTEM_INSTRUCTION,
    response_format: dict[str, Any] | None = None,
    thinking_level: str | None = None,
) -> dict[str, Any]:
    """Build a compliant Gemini Interactions API v1 request body."""
    resolved_thinking = resolve_thinking_level(model, thinking_level)
    generation_config: dict[str, Any] = {
        "thinking_level": resolved_thinking,
    }

    payload: dict[str, Any] = {
        "model": model,
        "input": prompt,
        "store": False,
        "generation_config": generation_config,
    }

    if system_instruction:
        payload["system_instruction"] = system_instruction

    if tools:
        gemini_tools = to_gemini_function_tools(tools)
        payload["tools"] = gemini_tools
        if mode != "auto":
            normalized_tc = tool_choice_mode if tool_choice_mode in ("any", "validated") else "any"
            generation_config["tool_choice"] = {
                "allowed_tools": {
                    "mode": normalized_tc,
                    "tools": [t.name for t in tools],
                }
            }

    if response_format is not None:
        payload["response_format"] = {
            "type": "text",
            "mime_type": "application/json",
            "schema": response_format,
        }

    return payload


def parse_interaction_response(
    data: dict[str, Any],
) -> tuple[list[ToolCallRecord], str | None, dict[str, int], str | None, str | None, str | None]:
    """Strictly parse an Interactions API JSON response.

    Returns (tool_calls, text, usage, interaction_status, error_category, error_message).
    """
    if data.get("error"):
        err_obj = data["error"]
        msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
        return [], None, {}, str(data.get("status") or "").lower() or None, "interaction_error", str(msg)

    if isinstance(data.get("errors"), list) and data["errors"]:
        first_err = data["errors"][0]
        msg = first_err.get("message") if isinstance(first_err, dict) else str(first_err)
        return [], None, {}, str(data.get("status") or "").lower() or None, "interaction_error", str(msg)

    raw_status = data.get("status")
    interaction_status = str(raw_status).strip().lower() if isinstance(raw_status, str) and raw_status.strip() else None
    if interaction_status is None:
        return [], None, {}, None, "missing_interaction_status", "Upstream response omitted required 'status' field."
    if interaction_status not in VALID_INTERACTION_STATUSES:
        return (
            [],
            None,
            {},
            interaction_status,
            f"interaction_{interaction_status}",
            f"Upstream interaction ended with non-final or failed status '{interaction_status}'.",
        )

    steps = data.get("steps")
    if steps is None:
        steps = []
    if not isinstance(steps, list):
        return [], None, {}, interaction_status, "malformed_steps", "Upstream 'steps' field must be an array."

    tool_calls: list[ToolCallRecord] = []
    text_parts: list[str] = []

    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            return [], None, {}, interaction_status, "malformed_step", f"Step {idx} is not a JSON object."
        step_type = step.get("type")
        if step_type == "function_call":
            name = step.get("name")
            if not isinstance(name, str) or not name.strip():
                return (
                    [],
                    None,
                    {},
                    interaction_status,
                    "malformed_tool_call",
                    f"Function call step {idx} is missing a valid tool name.",
                )
            raw_args = step.get("arguments")
            if not isinstance(raw_args, dict):
                return (
                    [],
                    None,
                    {},
                    interaction_status,
                    "malformed_tool_arguments",
                    f"Function call '{name}' step {idx} returned non-object arguments ({type(raw_args).__name__}).",
                )
            call_id = step.get("id")
            tool_calls.append(
                ToolCallRecord(
                    id=str(call_id) if call_id is not None else None,
                    name=name.strip(),
                    arguments=raw_args,
                )
            )
        elif step_type == "model_output":
            content = step.get("content")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        t = item.get("text")
                        if isinstance(t, str):
                            text_parts.append(t)

    text = "".join(text_parts).strip() or None
    if text is None and isinstance(data.get("output_text"), str) and data["output_text"].strip():
        text = data["output_text"].strip()

    usage_raw = data.get("usage")
    usage: dict[str, int] = {}
    if isinstance(usage_raw, dict):
        for key in (
            "total_input_tokens",
            "total_output_tokens",
            "total_thought_tokens",
            "total_tokens",
            "total_tool_use_tokens",
        ):
            val = usage_raw.get(key)
            if isinstance(val, (int, float)):
                usage[key] = int(val)

    if interaction_status == "requires_action" and not tool_calls:
        return (
            [],
            text,
            usage,
            interaction_status,
            "missing_action_steps",
            "Upstream status was 'requires_action' but no function_call steps were returned.",
        )

    if interaction_status == "completed" and not tool_calls and text is None:
        return (
            [],
            None,
            usage,
            interaction_status,
            "empty_completed_response",
            "Upstream returned status 'completed' with neither text output nor tool calls.",
        )

    return tool_calls, text, usage, interaction_status, None, None


class GeminiClient:
    """Async stateless Interactions API client with bounded concurrency and strict parsing."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        api_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 25.0,
        max_concurrency: int = 4,
    ) -> None:
        self._default_api_key = api_key
        self._default_model = model
        self.api_url = api_url or os.getenv("GEMINI_API_URL", DEFAULT_API_URL)
        self.transport = transport
        self.timeout_seconds = timeout_seconds
        self.max_concurrency = max_concurrency
        self._semaphores: dict[int, asyncio.Semaphore] = {}

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop_id = id(asyncio.get_running_loop())
        sem = self._semaphores.get(loop_id)
        if sem is None:
            sem = asyncio.Semaphore(self.max_concurrency)
            self._semaphores[loop_id] = sem
        return sem

    @property
    def default_model(self) -> str:
        return (self._default_model or os.getenv("GEMINI_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL

    def is_configured(self, api_key_override: str | None = None) -> bool:
        return bool(self._effective_key(api_key_override))

    def _effective_key(self, override: str | None) -> str | None:
        if override and override.strip():
            return override.strip()
        if self._default_api_key and self._default_api_key.strip():
            return self._default_api_key.strip()
        env_key = os.getenv("GEMINI_API_KEY", "").strip()
        return env_key or None

    async def _post_interaction(
        self,
        payload: dict[str, Any],
        effective_key: str,
    ) -> tuple[int, dict[str, Any] | None, str, int]:
        headers = {
            "x-goog-api-key": effective_key,
            "Content-Type": "application/json",
        }
        timeout = httpx.Timeout(self.timeout_seconds, connect=5.0)
        sem = self._get_semaphore()
        async with sem:
            start = time.perf_counter()
            async with asyncio.timeout(self.timeout_seconds + 3.0):
                async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
                    resp = await client.post(self.api_url, headers=headers, json=payload)
            elapsed_ms = max(1, int(round((time.perf_counter() - start) * 1000)))
        body_text = resp.text
        parsed: dict[str, Any] | None = None
        try:
            obj = resp.json()
            if isinstance(obj, dict):
                parsed = obj
        except ValueError:
            parsed = None
        return resp.status_code, parsed, body_text, elapsed_ms

    async def capture(
        self,
        prompt: str,
        tools: list[ToolSpec] | None = None,
        *,
        mode: str = "any",
        tool_choice_mode: str = "any",
        system_instruction: str | None = DEFAULT_SYSTEM_INSTRUCTION,
        response_format: dict[str, Any] | None = None,
        thinking_level: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
    ) -> CaptureResult:
        """Execute one live Interactions API call and return a strictly validated CaptureResult."""
        effective_model = (model or self.default_model).strip() or DEFAULT_MODEL
        effective_key = self._effective_key(api_key)
        resolved_thinking = resolve_thinking_level(effective_model, thinking_level)
        reported_tc = "auto" if (tools and mode == "auto") else (tool_choice_mode if tools else "none")

        if not effective_key:
            return CaptureResult(
                status="ERROR",
                source="live",
                model=effective_model,
                thinking_level=resolved_thinking,
                tool_choice_mode=reported_tc,
                attempt_count=0,
                latency_ms=0,
                usage={},
                error_category="missing_api_key",
                error_message="GEMINI_API_KEY is not configured and no X-Gemini-Api-Key header was supplied.",
            )

        payload = build_interaction_payload(
            prompt=prompt,
            tools=tools,
            model=effective_model,
            mode=mode,
            tool_choice_mode=tool_choice_mode,
            system_instruction=system_instruction,
            response_format=response_format,
            thinking_level=resolved_thinking,
        )

        attempts = 0
        total_ms = 0
        total_usage: dict[str, int] = {}

        try:
            attempts += 1
            status_code, parsed, body_text, elapsed_ms = await self._post_interaction(payload, effective_key)
            total_ms += elapsed_ms
            if isinstance(parsed, dict) and isinstance(parsed.get("usage"), dict):
                total_usage = _merge_usage(
                    total_usage,
                    {k: int(v) for k, v in parsed["usage"].items() if isinstance(v, (int, float))},
                )

            if (
                status_code == 400
                and resolved_thinking == "minimal"
                and ("thinking" in body_text.lower() or "minimal" in body_text.lower())
            ):
                resolved_thinking = "low"
                payload["generation_config"]["thinking_level"] = "low"
                attempts += 1
                status_code, parsed, body_text, elapsed_ms = await self._post_interaction(payload, effective_key)
                total_ms += elapsed_ms
                if isinstance(parsed, dict) and isinstance(parsed.get("usage"), dict):
                    total_usage = _merge_usage(
                        total_usage,
                        {k: int(v) for k, v in parsed["usage"].items() if isinstance(v, (int, float))},
                    )

        except (TimeoutError, httpx.TimeoutException) as exc:
            return CaptureResult(
                status="TIMEOUT",
                source="live",
                model=effective_model,
                thinking_level=resolved_thinking,
                tool_choice_mode=reported_tc,
                attempt_count=max(1, attempts),
                latency_ms=total_ms or int(self.timeout_seconds * 1000),
                usage=total_usage,
                error_category="timeout",
                error_message=_sanitize_error_text(f"Interactions API timeout: {exc}", effective_key),
            )
        except httpx.HTTPError as exc:
            return CaptureResult(
                status="ERROR",
                source="live",
                model=effective_model,
                thinking_level=resolved_thinking,
                tool_choice_mode=reported_tc,
                attempt_count=max(1, attempts),
                latency_ms=total_ms,
                usage=total_usage,
                error_category="network_error",
                error_message=_sanitize_error_text(str(exc), effective_key),
            )

        if status_code >= 400:
            category = "rate_limited" if status_code == 429 else ("auth_error" if status_code in (401, 403) else f"http_{status_code}")
            msg = _sanitize_error_text(body_text or f"HTTP {status_code}", effective_key)
            return CaptureResult(
                status="ERROR",
                source="live",
                model=effective_model,
                thinking_level=resolved_thinking,
                tool_choice_mode=reported_tc,
                attempt_count=attempts,
                latency_ms=total_ms,
                usage=total_usage,
                error_category=category,
                error_message=msg,
            )

        if parsed is None:
            return CaptureResult(
                status="ERROR",
                source="live",
                model=effective_model,
                thinking_level=resolved_thinking,
                tool_choice_mode=reported_tc,
                attempt_count=attempts,
                latency_ms=total_ms,
                usage=total_usage,
                error_category="malformed_response",
                error_message="Upstream Interactions API returned non-JSON response body.",
            )

        tool_calls, text, usage, interaction_status, err_cat, err_msg = parse_interaction_response(parsed)
        if err_cat is not None:
            return CaptureResult(
                status="ERROR",
                source="live",
                model=str(parsed.get("model") or effective_model),
                thinking_level=resolved_thinking,
                tool_choice_mode=reported_tc,
                interaction_status=interaction_status,
                attempt_count=attempts,
                latency_ms=total_ms,
                usage=usage or total_usage,
                error_category=err_cat,
                error_message=_sanitize_error_text(err_msg or err_cat, effective_key),
            )

        return CaptureResult(
            status="OK",
            source="live",
            model=str(parsed.get("model") or effective_model),
            thinking_level=resolved_thinking,
            tool_choice_mode=reported_tc,
            interaction_status=interaction_status,
            attempt_count=attempts,
            latency_ms=total_ms,
            usage=total_usage or usage,
            tool_call=tool_calls[0] if tool_calls else None,
            tool_calls=tool_calls,
            text=text,
        )

    async def generate_structured_json(
        self,
        prompt: str,
        json_schema: dict[str, Any],
        *,
        system_instruction: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        thinking_level: str | None = None,
    ) -> tuple[dict[str, Any] | None, CaptureResult]:
        """Call Interactions API with structured JSON output schema and parse JSON safely."""
        cap = await self.capture(
            prompt=prompt,
            tools=None,
            mode="auto",
            system_instruction=system_instruction,
            response_format=json_schema,
            thinking_level=thinking_level,
            model=model,
            api_key=api_key,
        )
        if cap.status != "OK" or not cap.text:
            return None, cap

        try:
            obj = json.loads(cap.text)
            if isinstance(obj, dict):
                return obj, cap
        except json.JSONDecodeError:
            pass

        cap.status = "ERROR"
        cap.error_category = "invalid_structured_json"
        cap.error_message = "Gemini returned text that did not parse as a JSON object."
        return None, cap
