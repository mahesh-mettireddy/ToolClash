---
name: gemini-api-dev
description: Use when building or auditing ToolClash's Gemini 4 Interactions API client (gemini_client.py).
---

# Gemini API Development (ToolClash Adaptation)

Source: Installed Antigravity `gemini-api-dev` skill, applied to `gemini_client.py`.

## Rules Enforced in ToolClash

1. **Interactions API v1 (`POST /v1/interactions`)**:
   - Always pass `"store": false` so tool-evaluation prompts and private manifests remain stateless.
   - Read `GEMINI_API_KEY` and `GEMINI_MODEL` (default model ID `gemini-helium`) from environment / gitignored `.env`, with optional in-memory `X-Gemini-Api-Key` BYOK header override.
   - Never print, log, commit, or store API keys in browser storage or error messages.
2. **Model-Safe `thinking_level`**:
   - `gemini-helium`: defaults to `"minimal"` and supports `"low"` through `"xhigh"`.
   - `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-hydrogen`: clamp `"minimal"`/`"none"` up to `"low"`.
3. **Tool Choice Separation**:
   - Abstention requests (`mode="auto"`): omit forced `tool_choice` so the model may respond with natural text.
   - Action requests (`mode="any"`): send `generation_config.tool_choice.allowed_tools.mode` as either `"any"` or `"validated"`.
   - Align reported `tool_choice_mode` with the normalized mode sent upstream.
4. **Never Leak Ground Truth**:
   - `schemas.to_gemini_function_tools()` **recursively** strips `x_effect_contract` metadata (including nested definitions) before calling Gemini.
   - Expected intent, expected tool, and target entity IDs are never included in the routing prompt.
5. **Strict Response Envelope Parsing & Redaction**:
   - Valid `interaction.status` values: `"requires_action"` (for `function_call` steps) and `"completed"` (for text/structured JSON steps).
   - Reject HTTP-200 bodies with `"failed"` status, `error`/`errors` keys, empty `"completed"` outputs (in `generate_structured_json()`, emit `status="ERROR"` with `error_category="empty_structured_output"`), `"requires_action"` with zero calls, missing function names, `bool` values in `usage`, or non-object `arguments` (never coerce malformed JSON strings to `{}`).
   - Sanitize error strings to redact URL-encoded API keys, `AIza...` patterns (including percent-encoded forms), and `x-goog-api-key` headers.
6. **Pooling, Concurrency & Bounded Transient Retries**:
   - Bound concurrency at the provider layer (`asyncio.Semaphore(4)` per event loop) and reuse a per-loop pooled `httpx.AsyncClient` cleaned up via `aclose()`.
   - Retry transient HTTP `429`/`500`/`502`/`503`/`504` up to `2` times (`MAX_TRANSIENT_RETRIES`), honoring `Retry-After` capped to the remaining timeout budget, and account for retry `attempt_count`, wall latency, and actual token usage.
