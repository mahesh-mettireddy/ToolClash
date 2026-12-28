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
import re
import time
import urllib.parse
import weakref
from typing import Any

import httpx

from schemas import CaptureResult, ToolCallRecord, ToolSpec, to_gemini_function_tools

DEFAULT_API_URL = "https://generativelanguage.googleapis.com/v1/interactions"
DEFAULT_MODEL = "gemini-helium"
VALID_INTERACTION_STATUSES = frozenset({"completed", "requires_action"})
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MAX_TRANSIENT_RETRIES = 2
_AI_KEY_RE = re.compile(r"AIza(?:[0-9A-Za-z_-]|%[0-9A-Fa-f]{2}){16,}")
_API_KEY_HEADER_RE = re.compile(r"(?i)(x-goog-api-key[\"']?\s*[:=]\s*[\"']?)([^\s\"',;}]+)")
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
        quoted_key = urllib.parse.quote(api_key, safe="")
        quoted_plus = urllib.parse.quote_plus(api_key)
        if quoted_key and quoted_key != api_key:
            cleaned = cleaned.replace(quoted_key, "[REDACTED]")
        if quoted_plus and quoted_plus != api_key and quoted_plus != quoted_key:
            cleaned = cleaned.replace(quoted_plus, "[REDACTED]")
    cleaned = _AI_KEY_RE.sub("[REDACTED]", cleaned)
    cleaned = _API_KEY_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    if len(cleaned) > 400:
        cleaned = cleaned[:400] + "..."
    return cleaned


def _parse_retry_after(headers: httpx.Headers | None, retry_idx: int, max_wait: float) -> float:
    if max_wait <= 0:
        return 0.0
    if headers is not None:
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw is not None:
            try:
                return max(0.0, min(float(raw.strip()), max_wait))
            except ValueError:
                pass
    return min(max_wait, 0.25 * (2 ** retry_idx))


def _is_usage_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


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

    if req_l in ("minimal", "low", "medium", "high", "xhigh"):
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
            if _is_usage_number(val):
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
        self._clients: dict[int, tuple[weakref.ref[asyncio.AbstractEventLoop], httpx.AsyncClient]] = {}

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop_id = id(asyncio.get_running_loop())
        sem = self._semaphores.get(loop_id)
        if sem is None:
            sem = asyncio.Semaphore(self.max_concurrency)
            self._semaphores[loop_id] = sem
        return sem

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        loop_id = id(loop)
        existing = self._clients.get(loop_id)
        if existing is not None:
            ref, client = existing
            if ref() is loop and not client.is_closed:
                return client
        # Prune stale closed-loop entries
        stale = [lid for lid, (ref, cl) in self._clients.items() if ref() is None or ref().is_closed() or cl.is_closed]
        for lid in stale:
            self._clients.pop(lid, None)
        timeout = httpx.Timeout(self.timeout_seconds, connect=5.0)
        client = httpx.AsyncClient(timeout=timeout, transport=self.transport)
        self._clients[loop_id] = (weakref.ref(loop), client)
        return client

    async def aclose(self) -> None:
        loop = asyncio.get_running_loop()
        entry = self._clients.pop(id(loop), None)
        if entry is not None:
            _, client = entry
            if not client.is_closed:
                await client.aclose()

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
    ) -> tuple[int, dict[str, Any] | None, str, int, httpx.Headers]:
        headers = {
            "x-goog-api-key": effective_key,
            "Content-Type": "application/json",
        }
        sem = self._get_semaphore()
        async with sem:
            start = time.perf_counter()
            async with asyncio.timeout(self.timeout_seconds + 3.0):
                client = self._get_client()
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
        return resp.status_code, parsed, body_text, elapsed_ms, resp.headers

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
        if not tools:
            reported_tc = "none"
        elif mode == "auto":
            reported_tc = "auto"
        else:
            reported_tc = tool_choice_mode if tool_choice_mode in ("any", "validated") else "any"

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
            retries_used = 0
            thinking_retried = False
            while True:
                attempts += 1
                status_code, parsed, body_text, elapsed_ms, resp_headers = await self._post_interaction(payload, effective_key)
                total_ms += elapsed_ms
                if isinstance(parsed, dict) and isinstance(parsed.get("usage"), dict):
                    total_usage = _merge_usage(
                        total_usage,
                        {k: int(v) for k, v in parsed["usage"].items() if _is_usage_number(v)},
                    )

                if (
                    not thinking_retried
                    and status_code == 400
                    and resolved_thinking == "minimal"
                    and ("thinking" in body_text.lower() or "minimal" in body_text.lower())
                ):
                    thinking_retried = True
                    resolved_thinking = "low"
                    payload["generation_config"]["thinking_level"] = "low"
                    continue

                if status_code in RETRYABLE_STATUS_CODES and retries_used < MAX_TRANSIENT_RETRIES:
                    remaining_budget = max(0.0, self.timeout_seconds - (total_ms / 1000.0))
                    max_wait = min(2.0, remaining_budget)
                    delay = _parse_retry_after(resp_headers, retries_used, max_wait)
                    retries_used += 1
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue

                break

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
        if cap.status != "OK":
            return None, cap
        if not cap.text:
            cap.status = "ERROR"
            cap.error_category = "empty_structured_output"
            cap.error_message = "Gemini returned empty text for structured JSON output."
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
