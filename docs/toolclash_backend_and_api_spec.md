# ToolClash · Backend, Gemini 4 API, CI/CD Gate & Cloud Run Engineering Spec

**Runtime:** Python 3.12 · FastAPI · Pydantic v2 · `httpx` · `jsonschema` (`Draft202012Validator`) · Google Cloud Firestore · Google Cloud Run (`asia-south1`)  
**Core Invariant & Enterprise Mediation Role:** Strict neuro-symbolic separation—Gemini 4 *only* proposes function calls and semantic-drift analyses (`store: false`); deterministic Python mediates between proposed MCP/OpenAI/Gemini tool calls and action contracts during pre-release testing (catching English, Telugu, Hindi, and `TE-EN` negation/target errors before production with zero external tool execution), proves compatibility/disjointness, and emits every release verdict (`HOLD`/`UNVERIFIED`/`PASS_TESTED`), `gateway_policy` (`require_version_pinning`, `blocked_routes` for MCP/API gateways), and SARIF 2.1.0 report. Zero data retention.

## 1. Module Architecture

| File / Directory | Responsibility | I/O Policy |
| :--- | :--- | :--- |
| `schemas.py` | Pydantic v2 request/response models, canonical `ToolSpec` IR normalizer (MCP `inputSchema`, OpenAI `function.parameters`, Gemini `parameters`/`function_declarations`), Draft 2020-12 & local `$ref` safety guards, `normalize_effect_contract`, recursive `to_gemini_function_tools` (strips `x_effect_contract`) | Pure, zero I/O |
| `evaluator.py` | Pure 2×2 rollout matrix (`raw`, `pinned`), recursive nested schema compatibility checks, `detect_unsupported_schema_keywords`, cycle-guarded local `$ref` sample synthesis, formal `compute_proof` (`DISJOINT`/`CONFLICT`/`SHARED`/`UNKNOWN`), `decide_run`, `build_export_bundle`, `build_regression_pack` (supports `capture_b=None`) | Pure, zero I/O |
| `gemini_client.py` | Async Gemini 4 Interactions API v1 client (`POST /v1/interactions`, default `gemini-helium`), `thinking_level` clamping (incl. `xhigh` on `gemini-helium`), `tool_choice` (`auto`/`any`/`validated`), per-loop `asyncio.Semaphore(4)` + pooled `httpx.AsyncClient` (`aclose()`), bounded retries (max `2` on 429/500/502/503/504), URL-encoded/`AIza...` redaction, optional BYOK header | Async `httpx` only |
| `drift_auditor.py` | Custom manifest audit pipeline: deterministic diff + unsupported-keyword `UNVERIFIED` checks + blind Gemini semantic-drift scan + 4-probe dual-catalog replay (all multi-call arguments validated) + Expand-and-Contract candidate patches | Uses `gemini_client` + `schemas` |
| `trace_store.py` | Shared Firestore / LRU-bounded in-memory stores: `SharedTraceStore` (`toolclash_handoff_traces`, 30-min TTL, 144-bit opaque `trace_id` via `token_urlsafe(18)`, `<900 KiB` cap) and `SessionCartStore` (`toolclash_shop_sessions`, 2-hr TTL, `bazaar_sid`). Wraps backend failures in `TraceStoreError` (HTTP `503`) | Firestore / memory |
| `main.py` | Thin FastAPI gateway for `toolclash`: strict CSP, `Cache-Control: no-store` on `/api/*` and `Cache-Control: no-cache` on HTML/static routes, streaming 262 KB body guards, per-IP sliding-window limits, per-instance `DAILY_CALL_CAP` (`250`, `try/finally` refunds, BYOK bypass), authoritative `GET /api/traces/{trace_id}`, OpenAPI at `/docs`, static bundle mount | HTTP boundary |
| `shop/` (`toolclash-shop`) | Isolated BazaarAI Shopping Assistant (`shop/app.py`, `shop/contracts.py`, `shop/catalog.py`, `shop/web/`, `shop/Dockerfile`): per-session `asyncio.Lock` + generation tokens, `httponly=True` cookie, `POST /api/replay` (`0` Gemini calls), `DAILY_CALL_CAP=200`, Firestore handoff | HTTP + Firestore |
| `cli/toolclash_gate.py` | Headless CI/CD CLI (`--pair`, `--manifest-a`/`--manifest-b`, Unicode-safe `--git-diff -z <base> <head>`, `timeout=30` remote guard) emitting JSON, Markdown, and SARIF 2.1.0 (`HOLD=2`, `UNVERIFIED=1`, `PASS_TESTED=0`) | CLI entrypoint |
| `.github/workflows/toolclash-gate.yml` | GitHub Actions workflow (`push` to `main`, `workflow_dispatch`, `pull_request` with `contents: read`, `fetch-depth: 0`) running `bundle.py --check`, JS syntax + `node --test`, `examples/sms/check_sms.py`, offline `unittest`, `AC=0`/`AB=2` controls, and PR `--git-diff` gating | CI config |
| `tests/` | `95` Python `unittest` tests (`test_toolclash.py`, `test_toolclash_review.py`, `test_sms_check.py`, `test_platform_extensions.py`, `test_replay_bridge.py`, `test_deep_regressions.py`, `test_shop_and_handoff.py`, `test_engine_deep.py`, `test_reliability.py`) + `28` Node tests (`tests/replay.test.cjs`, `tests/app.test.cjs`) | Offline / `MockTransport` |

## 2. Canonical `ToolSpec` IR & Safety Guards (`schemas.py`, `evaluator.py`)

```python
class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict
    source_format: Literal["mcp", "openai", "gemini", "unknown"]
    metadata: dict = Field(default_factory=dict)
```

Normalization & validation rules:
* **MCP:** `{"tools": [{"name", "description", "inputSchema"}]}`
* **OpenAI:** `{"tools": [{"type": "function", "function": {"name", "description", "parameters"}}]}` or bare list
* **Gemini:** `{"function_declarations": [...]}` / `{"functionDeclarations": [...]}` or `{"tools": [{"function_declarations": [...]}]}`
* Reject malformed JSON, duplicate tool names within a manifest, external `$ref`s, `$id`/`$anchor`/`$dynamicRef`, dangling refs, `$ref` cycles, and payloads exceeding streaming 262 KB HTTP body limits.
* Changed schemas introducing or modifying unsupported JSON Schema keywords (`oneOf`, `anyOf`, `allOf`, `not`, `if`, `then`, `else`, `dependentRequired`, `dependentSchemas`, `patternProperties`, `unevaluatedProperties`, `prefixItems`, `contains`, `uniqueItems`, `multipleOf`) are flagged by `detect_unsupported_schema_keywords()` and return `UNVERIFIED` when no `HOLD` break is proven. `format` keywords are annotation-only unless checked explicitly.

## 3. Gemini 4 Interactions API Contract (`gemini_client.py`)

* **Endpoint:** `https://generativelanguage.googleapis.com/v1/interactions` (`v1/interactions` GA).
* **Default Model:** `os.getenv("GEMINI_MODEL", "gemini-helium")`.
* **Mandatory Privacy Flag:** `"store": False` on every request; `schemas.to_gemini_function_tools()` recursively strips `x_effect_contract`.
* **Thinking Budget Guardrail:**
  * `gemini-helium`: defaults to `"minimal"` and supports `"low"` through `"xhigh"`.
  * `gemini-4-neon` / `gemini-4-carbon` / `gemini-4-hydrogen`: clamp `"minimal"`/`"none"` up to `"low"`.
* **Function Calling Modes (`tool_choice`):** `"auto"` (abstention prompts), `"any"`, or `"validated"` (strict schema-constrained decoding).
* **Pooling, Timeouts & Retries:** Per-event-loop `asyncio.Semaphore(4)` and pooled `httpx.AsyncClient` (closed via `aclose()`). Bounded retry (max `2` retries) on HTTP `429`/`500`/`502`/`503`/`504`, honoring `Retry-After` capped to the remaining timeout budget.
* **Strict Parsing & Redaction:** Accepts only `interaction.status` in `("completed", "requires_action")`; rejects `error`/`errors`, empty structured JSON (`empty_structured_output`), malformed non-object arguments, and `bool` values in `usage`. Redacts URL-encoded keys, `AIza...` tokens, and `x-goog-api-key` headers.
* **Optional BYOK Header:** `X-Gemini-Api-Key` is used in memory for that request only and bypasses the shared daily cap.

## 4. API Endpoint Contracts

### 4.1 ToolClash Workbench (`main.py`)
| Method & Path | Purpose |
| :--- | :--- |
| `GET /api/health` (`/healthz` local alias) | Returns `gemini_configured`, `model`, `revision`, `verified_live_calls`, `daily_calls_used`, `daily_call_cap` (use `/api/health` on Cloud Run because GFE reserves `/healthz`) |
| `GET /api/bootstrap` | Built-in manifests, 16 multilingual requests, 4 domain presets, offline fixtures, backend migration candidates |
| `GET /api/traces/{trace_id}` | Rate-limited (`RATE_LIMIT_TRACES`, default `60/min`), `Cache-Control: no-store`, validates opaque 144-bit ID, wraps `TraceStoreError` to `503`, returns validated `HandoffTracePayload` plus **authoritative backend `evaluation`** (`A->A` and `A->B` only; never fabricates `B->A`/`B->B`) |
| `POST /api/compare` | Live 2-call dual-catalog comparison (`case_id`, `pair`, `tool_choice_mode`), returning `source: "live"`, real `latency_ms`, `usage`, `raw`/`pinned`, `proof`, and `mixed_decision` |
| `POST /api/explore` | Bring Your Own Prompt (EN/HI/TE/TE-EN) with independent expected intent/tool/target (preserves falsy `0`/`False`) on built-in or custom manifests |
| `POST /api/suite` | Runs up to 16 cases concurrently with `Semaphore(4)` (32 calls for full suite) |
| `POST /api/audit-custom` | Deterministic schema diff (incl. unsupported-keyword `UNVERIFIED` checks) + optional blind semantic-drift scan & 4-probe dual-catalog replay |
| `POST /api/remediate-description` | Description-only remediation preserving exact `inputSchema`, verified against separate holdout probes |
| `POST /api/retest-remediation` | Before/after remediation retest returning separate `schema_validation`, `contract_compatibility`, `behavioral_verification` (never `PASS` on 0 replays), and `unverified_assumptions` |
| `POST /api/generate-regression` | Compile-verified standalone Python `unittest` script + portable JSON evidence (`0` Gemini calls; supports single-capture `capture_b=None` packs) |
| `POST /api/gate` | Authoritative release gate returning `decision` (`HOLD`/`UNVERIFIED`/`PASS_TESTED`), `exit_code` (`2`/`1`/`0`), `gateway_policy`, `pr_markdown`, `sarif`, and embedded `ExportBundle` |

### 4.2 BazaarAI Shopping Assistant (`shop/app.py`)
| Method & Path | Purpose |
| :--- | :--- |
| `GET /api/health` | Revision, `gemini_configured`, `trace_backend`, `budget_scope` (`"per_instance_memory"`), `daily_call_cap`, `toolclash_url` |
| `GET /api/state` | Current session cart, catalog (`SKU-101`–`SKU-106`), active handler version (`V1`/`V2`/`V3`), `toolclashUrl` |
| `POST /api/version` | Switches active handler version (with generation token) and clears stale `last_trace` when version changes |
| `POST /api/chat` | Blind Gemini call against V1 caller schema, worst-first multi-call execution on active handler, cart delta + telemetry (`_infer_expected_effect` handles negations & ambiguous `UNKNOWN`; `_extract_sku` matches `SKU-\d+`) |
| `POST /api/replay` | Deterministic replay of captured immutable tool calls (or explicit `arguments`) across `V1`, `V2`, and `V3` against clean `{}` carts (`0` Gemini calls) plus V3 `dual_field_conflict_check` (handler-enforced) |
| `POST /api/cart/update` | Per-session locked manual cart adjustment |
| `POST /api/reset` | Resets session cart, version, and `last_trace` (increments `reset_gen` to block stale in-flight merges) |
| `POST /api/handoff` | Validates and persists `HandoffTracePayload` (`<900 KiB`) under a 144-bit opaque `trace_id` (`30`-min TTL) and returns `${TOOLCLASH_URL}/?trace=<trace_id>` |

## 5. Rate Limiting, Security & Persistence Guardrails

* **Per-IP Sliding Window (env-configurable, defaults):**
  * `toolclash`: `compare=30`, `suite=10`, `audit=10`, `gate=20`, `traces=60`, `generate_regression=30` req/min.
  * `toolclash-shop`: `chat=30`, `handoff=20`, `cart=60`, `version=30`, `reset=20`, `replay=30` req/min.
* **Per-Instance Daily Call Cap:** `DAILY_CALL_CAP=250` on `toolclash` and `200` on `toolclash-shop` (UTC reset, `try/finally` refund on exceptions, bypassed via `X-Gemini-Api-Key`). In-memory per instance; use Cloud Armor / API Gateway for distributed global quotas.
* **Shared Trace & Session Store (`trace_store.py`):** Defaults to `firestore` when `K_SERVICE` is set, else `memory` (LRU-bounded at `1000` entries). `toolclash_handoff_traces` TTL is `1800s` (30 min); `toolclash_shop_sessions` TTL is `7200s` (2 h). Session cookie `bazaar_sid` sets `httponly=True`. Both apps enforce streaming 262 KB request-body caps (`400` invalid `Content-Length`, `413` oversized) and `Cache-Control: no-store` on API responses.
* **Strict CSP & Bundle Sync:** `bundle.py --check` enforces byte-for-byte sync between `web/` and `static/` (`6` files), cache-busts `index.html`, `replay.html`, and `shop/web/index.html` with SHA-256 `?v=<sha8>` query parameters, and performs a strict CSP sink scan over `web/*` and `shop/web/*`. Non-API HTML/static responses send `Cache-Control: no-cache` so browsers always revalidate ETag hashes.

## 6. Cloud Run Deployment (`asia-south1`) & CI/CD

* **Containers:** Both `Dockerfile` (`toolclash`, explicit `COPY` list so `cloudbuild.shop.yaml` can read `shop/`) and `shop/Dockerfile` (`toolclash-shop`) use `python:3.12-slim` with non-root `USER 65532:65532` and `uvicorn`.
* **Scaling & Secrets:** Deployed in `asia-south1` with `--allow-unauthenticated`, `min-instances=0`, `max-instances=2`, and `GEMINI_API_KEY` injected via GCP Secret Manager (`TOOLCLASH_URL` configured on `toolclash-shop` via `--update-env-vars` to preserve secret bindings).
* **CI Verification Gate (`.github/workflows/toolclash-gate.yml`):** Runs `bundle.py --check`, `node --check` on `web/app.js`, `static/replay.js`, `web/replay.js`, and `shop/web/app.js`, `node --test tests/replay.test.cjs tests/app.test.cjs`, `examples/sms/check_sms.py`, `python -m unittest discover -s tests -v`, offline `AC=0` / `AB=2` controls, and PR `--git-diff` SARIF/Markdown artifacts.
