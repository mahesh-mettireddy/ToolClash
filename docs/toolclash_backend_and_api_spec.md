# ToolClash · Backend, Gemini 4 API, CI/CD Gate & Cloud Run Engineering Spec

**Target Builder:** Antigravity (`Orchestrator Gemini Neon High`, `teamwork` parallel tracks) with local `gemini-api-dev` skill (`google-gemini/gemini-skills`)  
**Runtime:** Python 3.12 · FastAPI · Pydantic v2 · `httpx` · `jsonschema` (`Draft202012Validator`) · Google Cloud Run (`asia-south1`)  
**Core Invariant:** Strict neuro-symbolic separation—Gemini 4 *only* proposes function calls and semantic-drift analyses; deterministic Python validates schemas, simulates state transitions, computes formal proofs, and issues release gate verdicts. Zero backend tool execution. Zero data retention (`store: false`).

## 1. Target 5-Module Directory Architecture

Refactor the existing `ToolClash` repo into clean, single-responsibility modules so parallel agents can work without file conflicts:

| File | Responsibility | I/O Policy |
| :--- | :--- | :--- |
| `schemas.py` | Pydantic v2 request/response models + Canonical `ToolSpec` IR normalizer (MCP `inputSchema`, OpenAI `function.parameters`, Gemini `parameters`) | Pure, zero I/O |
| `evaluator.py` | Pure 2×2 rollout matrix (`raw`, `pinned`), `Draft202012Validator` checks, formal `proof()` (`DISJOINT` / `SHARED`), and gate decision engine (`HOLD` / `PASS_TESTED` / `UNVERIFIED`) | Pure, zero I/O |
| `gemini_client.py` | Async Gemini 4 Interactions API client (`gemini-helium` default, optional `gemini-4-neon`), `thinking_level`, `tool_choice` (`auto` / `any` / `validated`), `steps` parser, and optional BYOK key passthrough | Async `httpx` only |
| `drift_auditor.py` | Custom manifest audit pipeline: deterministic schema diff + Gemini 4 semantic-drift scan + adversarial probe generation + live dual-catalog replay + Expand-and-Contract patch (re-validated by `Draft202012Validator`) | Uses `gemini_client` + `schemas` |
| `main.py` | Thin FastAPI router, per-IP sliding-window + daily-cap rate limiter, CSP & security headers, `/healthz`, `/docs`, `/api/compare`, `/api/suite`, `/api/audit-custom`, `/api/gate` | HTTP boundary |
| `cli/toolclash_gate.py` | Headless CI/CD CLI calling local evaluator or live `/api/gate`, returning exit code `0` (`PASS_TESTED`) or `2` (`HOLD`) | CLI entrypoint |
| `.github/workflows/toolclash-gate.yml` | Copy-paste enterprise GitHub Actions workflow example gating PRs on manifest changes | CI config |
| `tests/test_toolclash.py` | Full unit + async `MockTransport` tests covering all 128 authored cells, `validated` mode, `/api/suite`, `/api/audit-custom`, `/api/gate`, and rate limiting | `unittest` |

## 2. Canonical `ToolSpec` IR (`schemas.py`)

Normalize all uploaded or built-in tool declarations at ingress into one internal structure:

```python
class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict
    source_format: Literal["mcp", "openai", "gemini", "unknown"]
    metadata: dict = Field(default_factory=dict)
```

Normalization rules:
* **MCP:** `{"tools": [{"name", "description", "inputSchema"}]}`
* **OpenAI:** `{"tools": [{"type": "function", "function": {"name", "description", "parameters"}}]}` or bare list
* **Gemini:** `{"function_declarations": [{"name", "description", "parameters"}]}` or `{"tools": [{"type": "function", "name", "description", "parameters"}]}`
* Reject malformed JSON, duplicate tool names within a single manifest, or payloads exceeding `100 KB` / `40` tools for live LLM routes (`600 KB` / `400` tools for local-only browser diff).

## 3. Gemini 4 Interactions API Contract (`gemini_client.py`)

Verify exact wire details against the locally installed `gemini-api-dev` skill before coding.

* **Endpoint:** `https://generativelanguage.googleapis.com/v1beta/interactions` (or GA `/v1/interactions` per `gemini-api-dev`).
* **Default Model:** `os.getenv("GEMINI_MODEL", "gemini-helium")`
* **Mandatory Privacy Flag:** `"store": False` on every call.
* **Thinking Budget Guardrail:**
  * On `gemini-helium`: set `generation_config.thinking_level = "minimal"` (or `"low"`) for consistent `1–3s` live latency.
  * On `gemini-4-neon` / `gemini-4-carbon` / `gemini-4-hydrogen`: **never** pass `"minimal"` or `"none"` (causes HTTP 400); use `"low"`.
* **Function Calling Modes (`tool_choice`):**
  * `P11`, `P12` (`mode == "auto"`): omit forced `allowed_tools` so the model can abstain naturally.
  * `P01`–`P10`, `P13`–`P16`: support caller-selected `tool_choice_mode: Literal["any", "validated"] = "any"`. When `"validated"` is selected, pass `tool_choice: "validated"` (or Interactions API validated config per `gemini-api-dev`) so judges can verify live that strict schema-constrained decoding still triggers `FORBIDDEN_WRITE` on same-schema semantic inversion.
* **Timeouts & Error Handling:** `httpx.Timeout(25.0, connect=5.0)` wrapped in `asyncio.timeout(28)`. Never fall back to authored fixtures on failure—return `status: "TIMEOUT"` or `"ERROR"` with an honest `error_category`, causing `evaluator.py` to mark `mixed_decision = "UNVERIFIED"`.
* **Optional BYOK Header:** If the request includes `X-Gemini-Api-Key`, use it for that request in memory only; never log, cache, or return it.

## 4. API Endpoint Contracts (`main.py`)

### 4.1 `GET /healthz`
Returns `{"gemini_configured": bool, "model": str | None, "revision": str, "daily_calls_used": int, "daily_call_cap": int}`.

### 4.2 `GET /docs`
Re-enable FastAPI Swagger UI (`docs_url="/docs"`) so enterprise judges can inspect and test endpoints directly from the live Cloud Run URL.

### 4.3 `POST /api/compare`
* **Request:** `{"case_id": "P01".."P16", "pair": "AB" | "AC", "tool_choice_mode": "any" | "validated"}`
* **Behavior:** Runs `capture()` in parallel across the two catalogs in `pair`, evaluates via `evaluator.evaluate()`, and returns `source: "live"`, real `latency_ms`, real token `usage`, `raw` (2×2), `pinned` (2×2), `proof`, `mixed_decision`, `created_at`, `revision`.

### 4.4 `POST /api/suite`
* **Request:** `{"pair": "AB" | "AC", "tool_choice_mode": "any" | "validated", "case_ids": list[str] | None}` (defaults to all 16 cases `P01`–`P16`).
* **Behavior:** Executes all requested cases concurrently with `asyncio.Semaphore(4)` (32 total Interactions API calls for full suite).
* **Response:** `{"source": "live", "pair", "model", "tool_choice_mode", "summary": {"total_cells", "passed", "failed", "forbidden_writes", "incomplete", "total_latency_ms", "total_tokens"}, "cases": [...]}`.

### 4.5 `POST /api/audit-custom`
* **Request:** `{"manifest_a": dict | list, "manifest_b": dict | list, "run_live_probes": bool = True, "tool_choice_mode": "any" | "validated"}`
* **Pipeline (`drift_auditor.py`):**
  1. **Deterministic Schema Diff:** Normalizes both manifests to `ToolSpec`, computes added/removed/changed tools, identifies **same-schema description changes** (`same_input_schema: true, description_changed: true`).
  2. **Gemini 4 Semantic Drift Scan:** Prompts Gemini 4 (structured JSON output) to flag parameter polarity flips, enum inversions, and destructive side-effect shifts, plus generate `4` targeted test prompts (`2` read/safe intent, `1` write intent, `1` abstain intent).
  3. **Live Dual-Catalog Replay (when `run_live_probes=True`):** Runs the generated probes against `manifest_a` and `manifest_b` via Interactions API and records exact argument/tool divergences.
  4. **Expand-and-Contract Safe Patch:** Proposes a backward-compatible JSON patch (e.g., replacing ambiguous `action_code: "0"|"1"` with explicit `operation: "quote"|"cancel"` or versioned tool name) and validates the patched schema deterministically with `Draft202012Validator`.
* **Honesty Rule:** Label custom upload results explicitly as `verification_level: "semantic_drift_and_live_replay"` (never claim formal state-transition proof when no backend effect contract was supplied).

### 4.6 `POST /api/gate` (Enterprise CI/CD Gate)
* **Request:** Built-in `{"pair": "AB" | "AC", "live": bool = False, "tool_choice_mode": "any" | "validated"}` OR custom `{"manifest_a": ..., "manifest_b": ..., "live": bool = True}`.
* **Response:**
  * `decision`: `"HOLD"` | `"PASS_TESTED"` | `"UNVERIFIED"`
  * `exit_code`: `2` (on `HOLD`), `1` (on `UNVERIFIED`), `0` (on `PASS_TESTED`)
  * `forbidden_writes`: `int`
  * `gateway_policy`: `{"require_version_pinning": bool, "blocked_routes": ["A->B", "B->A"], "recommended_action": "pin_or_expand_contract"}`
  * `pr_markdown`: Ready-to-post GitHub PR comment table
  * `sarif`: Minimal valid SARIF 2.1.0 snippet flagging `FORBIDDEN_WRITE` / `DISJOINT` rules

## 5. Rate Limiting, Security & Provenance Guardrails

* **Per-IP Sliding Window:** `15` requests/min on `/api/compare`, `3` requests/min on `/api/suite` and `/api/audit-custom`, `10` requests/min on `/api/gate` (respecting `X-Forwarded-For` from Cloud Run).
* **Global Daily Budget Cap:** Server-side `DAILY_CALL_CAP` (default `500` live Gemini calls/day, UTC reset) so public Devpost/judge traffic cannot exhaust API quota. BYOK `X-Gemini-Api-Key` requests bypass the shared cap.
* **Zero Fake Telemetry:** Authored fixtures MUST return `latency_ms: 0`, `usage: {}`, and `source: "authored_fixture"`. Only real Gemini 4 HTTP responses populate `latency_ms > 0` and token `usage`.

## 6. Public Cloud Run Deployment & Verification Checklist

* **Container (`Dockerfile`):** `python:3.12-slim`, non-root `USER 65532:65532`, `uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}`.
* **Deploy Command (`asia-south1`):**
  ```bash
  gcloud run deploy toolclash \
    --source . \
    --region asia-south1 \
    --allow-unauthenticated \
    --min-instances=1 \
    --max-instances=3 \
    --concurrency=20 \
    --memory=512Mi \
    --set-env-vars "GEMINI_MODEL=gemini-helium,DAILY_CALL_CAP=500" \
    --set-secrets "GEMINI_API_KEY=GEMINI_API_KEY:latest"
  ```
* **Pre-Demo Smoke Checklist (Must All Pass):**
  1. `python3 -m unittest discover -s tests -v` — 100% green.
  2. Open deployed Cloud Run URL in an **Incognito browser** — zero login redirect, zero 404, `/healthz` shows `gemini_configured: true` and `model: "gemini-helium"`.
  3. Live `/api/compare` succeeds on `P01` (English `FORBIDDEN_WRITE`), `P05` (Telugu), `P11` (Abstain), and `P01` with `mode: validated` (`Pin Versions: OFF` still catches `FORBIDDEN_WRITE`).
  4. Live `/api/audit-custom` succeeds on `examples/orders-old.json` vs. `examples/orders-new.json`.
  5. Live `curl -X POST https://<url>/api/gate` returns `exit_code: 2` (`HOLD`) for `AB` and `exit_code: 0` (`PASS_TESTED`) for `AC`.
