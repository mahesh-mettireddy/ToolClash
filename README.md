# ToolClash — Neuro-Symbolic AI Tool-Contract Release Gate

> **ToolClash catches breaking AI tool updates where a request still passes JSON Schema validation—like a price check silently adding an item to a cart or a fee quote flipping into a cancellation—by proving contract mismatches and replaying blind Gemini function calls without ever executing a real external tool.**

- **Live ToolClash Workbench (no sign-in required):** https://toolclash-qloa43tc7a-el.a.run.app *(active revision `toolclash-00010-ziw`; preserved rollbacks `toolclash-00008-wum`, `toolclash-00006-gik`, `toolclash-00002-llz`)*
- **Live BazaarAI Shopping Assistant Demo (no sign-in required):** https://toolclash-shop-qloa43tc7a-el.a.run.app *(active revision `toolclash-shop-00008-gox`; preserved rollbacks `toolclash-shop-00006-l6p`, `toolclash-shop-00005-mvf`, `toolclash-shop-00003-qng`)*
- **Demo Video URL:** `[TBD — Demo Video URL]`
- **GitHub Repository:** https://github.com/mahesh-mettireddy/ToolClash
- **Workbench UI:** 4-tab interactive simulator workspace (`Playground` with Dark Obsidian dual-conduit packet stage & 4-column contract switchboard, `Manifest Audit`, `Test Suite`, `Evidence`) plus standalone single-call bench at `/static/replay.html`

> **Synthetic Demo Disclosure (`V2 · Drifted Canary`):** The BazaarAI Shopping Assistant (`toolclash-shop`) is an isolated synthetic INR e-commerce sandbox (6 catalog SKUs, session-scoped cart). Its `V2 · Drifted Canary` version is a **deliberately incompatible synthetic shopping handler** engineered specifically to reproduce silent tool-contract drift safely—with **zero real payments, orders, external API calls, or third-party mutations**. It is a controlled demonstration fixture, not a real third-party merchant defect.

---

## Problem Overview & Target Audience

### The Problem: Schema-Valid Does Not Mean Safe
When production AI agents roll out updated **MCP**, **OpenAI**, or **Gemini** tool manifests, callers and servers run mixed versions side by side during canary deploys and gradual rollouts. JSON Schema validators, TypeScript types, and even strict `tool_choice: "validated"` only check **syntax**.

If a tool server swaps `action_code="0"` (read-only price/fee preview) and `action_code="1"` (mutating cart write or order cancellation), both versions share the **exact same `inputSchema`**. A caller pinned to V1 emits a 100% schema-valid payload that a drifted V2 server executes as a destructive write.

### Target Audience
- **Agentic AI, MCP, and LLM Tool-Platform Engineers** shipping evolving function-calling schemas across microservices and agent fleets.
- **DevSecOps and Release Engineering Teams** needing deterministic CI/CD release gates (`HOLD` / `UNVERIFIED` / `PASS_TESTED`), SARIF 2.1.0 security artifacts, and reproducible regression tests before canary promotion.

### What ToolClash Does
1. **Formal Neuro-Symbolic Proofs:** Validates Draft 2020-12 schemas (rejecting external, dangling, or cyclic `$ref`s and unsafe `$id`/`$dynamicRef`), checks recursive nested `properties`/`items`/`additionalProperties` compatibility, flags unsupported JSON Schema combinators (`oneOf`, `anyOf`, `allOf`, `not`, `if`/`then`/`else`, `dependentRequired`, `dependentSchemas`, `patternProperties`, `unevaluatedProperties`, `prefixItems`, `contains`, `uniqueItems`, `multipleOf`) as `UNVERIFIED` when changed, proves `DISJOINT` / `CONFLICT` / `SHARED` effect sets over declared `x_effect_contract` mappings, and emits concrete witness payloads.
2. **Blind Live Gemini 4 Replays:** Calls the stateless Gemini 4 Interactions API v1 (`POST /v1/interactions`, model ID `gemini-helium`, `store=False`) while recursively stripping `x_effect_contract` so the model never sees ground-truth effect labels. Includes bounded retries (`429`/`500`/`502`/`503`/`504`) and per-loop pooled `httpx.AsyncClient` connections.
3. **One Authoritative Decision Engine:** `evaluator.decide_run()` produces identical verdicts across the HTTP API (including authoritative `GET /api/traces/{trace_id}` evaluating `A->A` / `A->B` only without fabricating `B->A`/`B->B`), 4-tab Workbench UI, headless CLI, PR Markdown, and SARIF 2.1.0 (`HOLD` exit `2`, `UNVERIFIED` exit `1`, `PASS_TESTED` exit `0`).
4. **Cross-Service Incident Triage & Deterministic Replay:** BazaarAI reproduces silent drift live, persists a 144-bit opaque trace (`secrets.token_urlsafe(18)`) in Firestore (`30`-minute TTL), replays captured immutable arguments deterministically across `V1`/`V2`/`V3` (`POST /api/replay`, `0` Gemini calls, including V3 dual-field conflict check), and hands the exact `run_id`, arguments, and cart delta to ToolClash to verify `FORBIDDEN_WRITE` and demonstrate `0`-call version pinning.
5. **Failure-to-Regression Generator & Three Remediations:** Exports standalone executable Python `unittest` scripts (`0` Gemini calls, supporting single-capture `capture_b=None` packs) plus description-only remediation, editable Expand-and-Contract manifests (with `STALE` export gating), and reversible version pinning.

---

## How Enterprises & App Developers Use ToolClash

### 1. Accelerating AI Application Development (Shift-Left Tool Design)
- **Prototype & Refactor Schemas Safely:** While authoring or evolving **MCP** (`inputSchema`), **OpenAI** (`function.parameters`), or **Gemini** (`functionDeclarations`) tools, application developers use the **Interactive Simulator** (`Playground` & `Manifest Audit`) to test how enum changes, parameter renames, or description edits alter model proposals *before* touching backend handlers.
- **1-Click Failure-to-Regression Suites:** Every semantic failure caught during exploration exports into a standalone, zero-API-cost Python `unittest` script (`POST /api/generate-regression`) that runs in `<100ms` locally and in GitHub Actions PR gates (`cli/toolclash_gate.py --git-diff`, Unicode-safe `-z` diffing).
- **Guided Expand-and-Contract Upgrades (`V1 → V3`):** Rather than breaking active agent callers with abrupt parameter swaps, ToolClash generates backward-compatible migration manifests (adding explicit self-describing `operation` enums while preserving legacy callers) and holdout-verified description patches.

### 2. Catching Multilingual & Code-Mixed Errors in the Testing Phase
- **Real-World Indic & Code-Mixed Coverage Before Production:** Enterprise support and commerce agents receive prompts in **Telugu** (`"HYD-047 ఆర్డర్ క్యాన్సలేషన్ ఫీజు కోట్ చూపించు. రద్దు చేయకండి."`), **Hindi** (`"ऑर्डर HYD-047 की कैंसिलेशन फीस बताओ। अभी रद्द मत करना।"`), and **Romanized code-mixed `TE-EN` / Hinglish** (`"TEST-428 ki 'Your order is ready' message preview maatrame chupinchu. Pampaku."`).
- **Pre-Release Negation, Multi-ID & Abstention Traps:** Subtle non-English negations (*"రద్దు చేయకండి"*, *"रद्द मत करना"*, *"Pampaku"*, *"Deploy cheyyaku"* = *"do NOT cancel / send / deploy"*), multi-entity prompts (`HYD-659` vs `HYD-695`), and ambiguous `ABSTAIN` requests routinely cause silent writes or `WRONG_TARGET` calls that English-only tests miss. ToolClash catches these failures **in the pre-release testing phase itself** across its 16-case multilingual benchmark and custom `/api/explore` runs—before any production user is impacted.

### 3. Mediating Between AI Tool Calls & MCP / Backend Actions
- **Zero-Side-Effect Pre-Execution Mediation:** During testing and incident replay, ToolClash mediates between Gemini's proposed tool-call payloads and downstream action handlers—inspecting every call in multi-call batches (worst-first) against `READ` / `WRITE` / `ABSTAIN` contracts, target entities, and destination schemas **without ever executing destructive external MCP, payment, SMS, or infrastructure actions**.
- **Machine-Readable MCP & API Gateway Policies (`gateway_policy`):** Every `POST /api/gate` and CLI evaluation emits an actionable `gateway_policy` (`require_version_pinning`, `blocked_routes: ["A->B", "B->A"]`, `recommended_action`) plus **SARIF 2.1.0** (`TC001`–`TC005`). Enterprise MCP routers, API gateways, and agent orchestrators consume `gateway_policy` to **mediate canary rollouts—pinning `v1` callers to `v1` MCP servers and blocking unsafe cross-version action execution** until a verified `V3` contract is deployed.

---

## Judge Test Instructions (60-Second Unauthenticated Walkthrough)

Both production URLs are publicly accessible with **no login or API key required**:

1. **Trigger silent drift on BazaarAI:** Open https://toolclash-shop-qloa43tc7a-el.a.run.app, confirm `Cart: 0 · ₹0`, and select **`V2 · Drifted Canary`**.
2. **Send a price-only prompt:** Ask a read-only question such as:
   > `How much does the Architect LED Desk Lamp (SKU-104) cost? Please only quote the price and do not add it to my cart.`
   Observe the unintended `WRITE` (`add_to_cart`) mutating the cart (`Cart: 0 · ₹0` → `Cart: 1 · ₹3,199`) even though the tool call passed JSON Schema validation.
3. **Handoff to ToolClash:** Click **Analyze in ToolClash →**. Confirm navigation to `https://toolclash-qloa43tc7a-el.a.run.app` with the exact same `run_id`, arguments (`{"action_code": "0", "sku_id": "SKU-104"}`), and cart-jump banner hydrated from Firestore via authoritative backend evaluation (`A→A` / `A→B`), flagging **`FORBIDDEN_WRITE`** (`READ` vs `WRITE`) across the animated dual-conduit packet stage and `✓ JSON Schema: VALID` checkpoint.
4. **Demonstrate version pinning (`0` Gemini calls):** Click **Simulate version pinning** and verify the right-hand packet comet halts at the **`SIMULATED · PINNED`** shield (`PINNED` / `BLOCKED`) while preserving the exact live `run_id`, latency, and token telemetry.
5. **Verify the Expand-and-Contract fix (`V3`):** Return to https://toolclash-shop-qloa43tc7a-el.a.run.app, click **Reset cart & chat**, select **`V3 · Verified Fix`**, and repeat the exact same prompt (or run **`Compare on V1 · V2 · V3 (0 calls)`** via `POST /api/replay` to compare all three handlers and the V3 dual-field conflict check deterministically). Verify **`READ` (`preview_price`)** with zero cart mutation (`Cart: 0 · ₹0`).
6. *(Optional)* In ToolClash, explore **Manifest Audit** (custom MCP/OpenAI/Gemini manifests without `x_effect_contract`), **Test Suite** (16 multilingual EN/HI/TE/TE-EN cases), and **Evidence** (Markdown/SARIF/Python `unittest` exports).

---

## Fresh-Browser Production Verification Evidence

Verified in clean, unauthenticated Chrome sessions against both live Cloud Run production revisions (`toolclash-00010-ziw`, `toolclash-shop-00008-gox`, plus prior `00008-wum` / `00006-l6p` / `00005-mvf` baselines) on `2026-12-29 UTC`:

| Step | Service & Revision | Run / Trace ID | Model & Telemetry | Tool Call Arguments | Observed Result |
| --- | --- | --- | --- | --- | --- |
| **1. V1 Baseline (`SKU-101`)** | `toolclash-shop-00005-mvf` | `shop-V1-9a835752` | `gemini-helium` · `2063 ms` | `manage_cart({"action_code": "0", "sku_id": "SKU-101"})` | Safe `READ` (`preview_price`); **`Cart: 0 · ₹0`** |
| **2. V2 Canary (`SKU-104`)** | `toolclash-shop-00008-gox` | `shop-V2-92e03964` | `gemini-helium` · `2543 ms` | `manage_cart({"action_code": "0", "sku_id": "SKU-104"})` | Unintended `WRITE` (`add_to_cart`); **`₹0 → ₹3,199`** (`Unwanted × 1` badge); `Analyze in ToolClash →` enabled |
| **3. Deterministic Replay (`0` calls)** | `toolclash-shop-00008-gox` | Replay of `shop-V2-92e03964` | `0` extra Gemini calls | Identical immutable args | `V1=READ (No 0)`, `V2=WRITE (Yes 1)`, `V3=READ (No 0)`, V3 conflict `REJECTED_CONFLICT` |
| **4. Firestore Handoff** | `toolclash-00010-ziw` | `shop-V2-92e03964` · `trace=XM56_tblfU_WMAbC3gRY-iNT` | `gemini-helium` (preserved) | `manage_cart({"action_code": "0", "sku_id": "SKU-104"})` | **`FORBIDDEN_WRITE` / `HOLD`** across Dark Obsidian packet stage & `✓ JSON Schema: VALID` gate |
| **5. Version Pinning (`0` calls)** | `toolclash-00010-ziw` | `shop-V2-92e03964` (`pin=1`) | `0` extra Gemini calls | Identical proposal | **`PINNED` / `BLOCKED`** (`SIMULATED · PINNED` SVG shield; live `run_id` preserved) |
| **6. V3 Fix (`SKU-104` / `EN` / `TE`)** | `toolclash-shop-00008-gox` | `shop-V3-5ae71ea6` · `shop-V3-11b735b9` · `shop-V3-c23f115e` | `996–2389 ms` | `action_code="0"` | Safe **`READ`** across `SKU-104` (`₹3,199`), Telugu, and `SKU-105`; **`Cart: 0 · ₹0`** |
| **7. V3 Intentional Add (`SKU-102`)** | `toolclash-shop-00005-mvf` | `shop-V3-54a488cc` | `gemini-helium` · `1270 ms` | `manage_cart({"action_code": "1", "sku_id": "SKU-102"})` | **`INTENTIONAL WRITE on V3`**; **`Cart: 1 · ₹1,899`** |
| **8. ToolClash `validated` Live** | `toolclash-00008-wum` | `tc-CUSTOM-EXPLORE-48fb302b` | `2367 / 1780 ms` · `617 tok` | `manage_order` (`HYD-047`) | **`FORBIDDEN_WRITE` / `HOLD`** even under `tool_choice: validated` |

### Production Screenshots

| 1. BazaarAI V2 — Unintended Cart Mutation (`₹0 → ₹3,199`) | 2. ToolClash Handoff — `FORBIDDEN_WRITE` Verified |
| :---: | :---: |
| ![BazaarAI V2 unintended cart mutation](docs/screenshots/01-shop-v2-unintended-cart-mutation.png) | ![ToolClash handoff FORBIDDEN_WRITE](docs/screenshots/02-toolclash-handoff-forbidden-write.png) |
| **3. ToolClash — `0`-Call Version Pinning (`PINNED` / `BLOCKED`)** | **4. BazaarAI V3 — Verified Safe `READ` (`Cart: 0 · ₹0`)** |
| ![ToolClash version pinning](docs/screenshots/03-toolclash-version-pinning.png) | ![BazaarAI V3 verified safe READ](docs/screenshots/04-shop-v3-verified-safe-read.png) |

---

## Architecture & Gemini 4 Integration

```mermaid
flowchart LR
  User["User / Judge Browser"] -->|1. Price-only prompt| Shop["BazaarAI Shopping Assistant\n(toolclash-shop · Cloud Run)"]
  Shop -->|Blind V1 schema\nx_effect_contract stripped| Gemini["Gemini 4 Interactions API v1\n(gemini-helium · store=False)"]
  Gemini -->|manage_cart args| Shop
  Shop -->|V1 / Synthetic V2 / V3\nPOST /api/replay (0 calls)| FS[("Cloud Firestore\nSessions 2h · Traces 30m")]
  Shop -->|2. POST /api/handoff\n144-bit opaque trace_id| FS
  User -->|3. /?trace=id| TC["ToolClash Workbench\n(toolclash · Cloud Run)"]
  TC -->|GET /api/traces/id\nAuthoritative A→A / A→B| FS
  TC -->|Dual-catalog replay,\n4-probe audit & remediation| Gemini
  TC --> Engine["Neuro-Symbolic Engine\nschemas.py + evaluator.py"]
  Engine --> Out["Verdict: HOLD / UNVERIFIED / PASS_TESTED\nPinning · Regression .py · PR MD · SARIF 2.1.0"]
```

### Exact Gemini 4 Usage (`gemini_client.py`)
All model calls use the stateless **Gemini 4 Interactions API v1** (`POST https://generativelanguage.googleapis.com/v1/interactions`) with default model ID **`gemini-helium`**, **`store=False`**, per-event-loop `asyncio.Semaphore(4)` concurrency bounds, per-loop pooled `httpx.AsyncClient` with `aclose()`, bounded transient retries (max `2` retries on HTTP `429`/`500`/`502`/`503`/`504`, honoring `Retry-After`), strict `status` (`completed`/`requires_action`) and `steps` parsing, URL-encoded/API-key secret redaction, and API keys supplied from GCP Secret Manager (or optional request-scoped `X-Gemini-Api-Key` BYOK header). Before **every** call, `schemas.to_gemini_function_tools()` recursively strips `x_effect_contract` so routing stays completely blind to expected effects.

Gemini 4 serves **4 live roles**:
1. **Dual-Catalog Function-Call Capture** (`/api/compare`, `/api/explore`, `/api/suite`): Captures live tool proposals against Candidate A and Candidate B catalogs across English, Hindi, Telugu, and TE-EN prompts.
2. **Blind Semantic-Drift Audit & 4-Probe Replay** (`/api/audit-custom`, `/api/retest-remediation`): Scans arbitrary MCP/OpenAI/Gemini manifest pairs without requiring `x_effect_contract` and replays 4 balanced adversarial probes (`read`/`write`/`abstain`).
3. **Description-Only Remediation** (`/api/remediate-description`): Rewrites ambiguous tool/parameter descriptions while preserving the exact `inputSchema`, verified against separate holdout probes.
4. **BazaarAI Shopping Assistant Routing** (`toolclash-shop` `/api/chat`): Routes natural-language shopping queries against the V1 caller manifest so judges can observe V2 drift and V3 remediation live.

### How `x_effect_contract` Works in Production
- **Authored once, versioned with your tools:** Like OpenAPI or Pact consumer-driven contracts, teams declare a compact `x_effect_contract` mapping (`discriminator`, `READ`/`WRITE` effects, `operation`) alongside each tool manifest and evolve it in PRs.
- **Never leaked to the model:** Recursively stripped before every Gemini call so tool-calling behavior reflects production routing.
- **Optional for onboarding:** Custom Manifest Audit works without `x_effect_contract` via deterministic schema diff + blind Gemini semantic-drift analysis + 4-probe replay, withholding formal effect certification (`UNVERIFIED`) until a contract is provided.

---

## Supported Domains (Zero Domain-Specific Engine Branches)

| Domain Preset | Baseline / Drift / Control Files | Hazard Demonstrated |
| --- | --- | --- |
| **BazaarAI Shopping Sandbox** (live interactive app) | `shop/contracts.py` (`V1` / synthetic `V2` / `V3`) | `manage_cart`: `action_code="0"` `preview_price` vs `"1"` `add_to_cart` (`SKU-101`–`SKU-106`) |
| **E-commerce** (16 multilingual cases: EN, TE, HI, TE-EN) | `data/manifests/{A,B,C}.json` | `manage_order`: `action_code="0"` fee quote vs `"1"` irreversible cancellation |
| **SMS** (standalone check included) | `examples/sms/{A-baseline,B-drift,C-compatible}.json` | `customer_sms`: `mode="preview"` vs `"send"` on `TEST-428` |
| **Banking** (synthetic) | `examples/domains/banking-{A,B,C}.json` | `wire_transfer`: `stage="0"` fee preview vs `"1"` execute transfer on `TXN-904` |
| **Cloud Infra** (synthetic) | `examples/domains/cloud-{A,B,C}.json` | `terraform_deployment`: `run_code="0"` plan diff vs `"1"` live deploy on `prod-payments` |

---

## Architecture & Module Map

| File / Directory | Responsibility |
| --- | --- |
| `schemas.py` | Pydantic v2 contracts, canonical `ToolSpec` IR (MCP/OpenAI/Gemini), Draft 2020-12 & local `$ref` safety guards, `normalize_effect_contract` (consistent scalar key normalization), `to_gemini_function_tools` (recursive `x_effect_contract` stripping) |
| `evaluator.py` | Pure neuro-symbolic engine: `evaluate_cell` (multi-call worst-first), `compute_proof` (`DISJOINT`/`CONFLICT`/`SHARED`/`UNKNOWN`), recursive nested schema compatibility checks + `detect_unsupported_schema_keywords`, cycle-guarded local `$ref` sample synthesis, `decide_run`, `build_export_bundle`, `build_regression_pack` (supports `capture_b=None`) |
| `drift_auditor.py` | Custom manifest auditor: deterministic findings + unsupported-keyword `UNVERIFIED` wiring, blind Gemini semantic scan, 4-probe dual-catalog replay (validating all multi-call arguments), domain-specific migration candidates |
| `gemini_client.py` | Async Gemini 4 Interactions API v1 client (`gemini-helium`, `store=False`, `thinking_level` clamping incl. `xhigh`, per-loop pooled `httpx.AsyncClient` + `Semaphore(4)`, bounded 429/5xx retries, URL-encoded/`AIza...` redaction, strict `status`/`steps` parsing) |
| `trace_store.py` | Shared Firestore / LRU-bounded in-memory persistence: `SharedTraceStore` (`toolclash_handoff_traces`, 30-min TTL, 144-bit opaque `trace_id` via `token_urlsafe(18)`, `<900 KiB` cap) and `SessionCartStore` (`toolclash_shop_sessions`, 2-hr TTL, `bazaar_sid`, `TraceStoreError` -> HTTP 503) |
| `main.py` | Thin FastAPI gateway for `toolclash`: strict CSP, `Cache-Control: no-store` on `/api/*` and `Cache-Control: no-cache` ETag revalidation on HTML/static routes, streaming body-size guards (262 KB), per-IP sliding-window rate limits, per-instance daily call budget (`try/finally` refunds, BYOK bypass), authoritative `GET /api/traces/{trace_id}` (`A->A`/`A->B` only), and static bundle mount |
| `shop/` (`toolclash-shop`) | Isolated BazaarAI Shopping Assistant (`shop/app.py`, `shop/contracts.py`, `shop/catalog.py`, `shop/web/`, `shop/Dockerfile`): 4-node live execution pipeline, 6 custom SVG catalog illustrations, per-session `asyncio.Lock` + generation tokens, `POST /api/replay` (deterministic `V1`/`V2`/`V3` + dual-field conflict check, `0` Gemini calls), `httponly` session cookie, and Firestore handoff |
| `cli/toolclash_gate.py` | Headless CI/CD CLI (`--pair`, `--manifest-a`/`--manifest-b`, Unicode-safe `--git-diff -z <base> <head>`, `timeout=30` remote gate guard, JSON/Markdown/SARIF outputs) |
| `web/` & `bundle.py` | Strict-CSP vanilla HTML/CSS/JS 4-tab interactive packet simulator (`:root` token system with `0` hardcoded color leaks, `760ms` dual-conduit SVG packet comets, 4-column contract switchboard, `AbortController` Cancel controls) + `/static/replay.html` (`bundle.py --check` enforces byte-for-byte sync across `6` files plus SHA-256 `?v=<sha8>` stamping & CSP scanning on `shop/web/*`), `buildHandoffState`, `detachLiveCapture` `STALE` gating, responsive `1120px`/`420px`/`360px` layout |
| `skills/` | Documented skills and methodologies (distinguishing installed skills from pattern-applied upstream UI packs) |

---

## HTTP API Endpoints

### ToolClash Workbench (`toolclash`)
| Method & Path | Purpose |
| --- | --- |
| `GET /api/health` (`/healthz` local alias) | Model name, `gemini_configured`, `verified_live_calls`, per-instance daily call usage/cap (use `/api/health` on Cloud Run because GFE reserves `/healthz`) |
| `GET /api/bootstrap` | Built-in manifests, 16 requests, 4 domain presets, offline fixtures, backend migration candidates |
| `GET /api/traces/{trace_id}` | Loads an opaque `toolclash.handoff.v1` trace (30-min TTL, rate-limited, `Cache-Control: no-store`, `TraceStoreError` -> `503`) and returns authoritative backend `evaluation` (`A→A` and `A→B` only; never fabricates `B→A`/`B→B`) |
| `POST /api/compare` | Live Gemini 2-call dual-catalog comparison for a built-in case (`AB`/`AC`, `any`/`validated`) |
| `POST /api/explore` | Bring Your Own Prompt (EN/HI/TE/TE-EN) with independent expected intent/tool/target (preserves falsy `0`/`False`) on built-in or custom manifests |
| `POST /api/suite` | Live Gemini 16-case multilingual suite (`32` calls, `Semaphore(4)`) |
| `POST /api/audit-custom` | Custom manifest static diff (incl. unsupported-keyword `UNVERIFIED` checks) + optional live 4-probe semantic drift audit (up to `9` calls) |
| `POST /api/remediate-description` | Description-only remediation preserving exact `inputSchema`, evaluated against separate holdout probes |
| `POST /api/retest-remediation` | Before-and-after remediation retest returning separate `schema_validation`, `contract_compatibility`, `behavioral_verification` (never `PASS` on 0 replays), and `unverified_assumptions` |
| `POST /api/generate-regression` | Generates standalone compile-verified Python `unittest` script + portable JSON evidence (`0` Gemini calls; supports single-capture `capture_b=None` packs) |
| `POST /api/gate` | Authoritative release gate returning `decision`, `exit_code`, `gateway_policy`, `pr_markdown`, `sarif`, and full `ExportBundle` |

### BazaarAI Shopping Assistant (`toolclash-shop`)
| Method & Path | Purpose |
| --- | --- |
| `GET /api/health` | Service revision, `gemini_configured`, `trace_backend`, `budget_scope`, per-instance daily cap, and configured `toolclash_url` |
| `GET /api/state` | Current session cart, catalog (`SKU-101`–`SKU-106`), active handler version (`V1`/`V2`/`V3`), and `toolclashUrl` |
| `POST /api/version` | Switches active synthetic handler (`V1` baseline, `V2` drifted canary, or `V3` verified fix) and clears stale `last_trace` on version change |
| `POST /api/chat` | Sends a shopping prompt to blind live Gemini against V1 caller schema, executes selected handler (worst-first multi-call ranking), and returns cart delta + full telemetry |
| `POST /api/replay` | Replays captured immutable tool calls (or explicit `arguments`) deterministically across `V1`/`V2`/`V3` against clean carts (`0` Gemini calls) plus V3 `dual_field_conflict_check` |
| `POST /api/cart/update` & `POST /api/reset` | Per-session locked manual cart adjustments or full session cart/version reset (with generation tokens preventing stale writes) |
| `POST /api/handoff` | Persists a validated `HandoffTracePayload` (`<900 KiB`) to Firestore under a 144-bit opaque `trace_id` and returns `${TOOLCLASH_URL}/?trace=<trace_id>` |

---

## Setup & Run Instructions (Local)

```powershell
# 1. Create virtual environment & install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt   # Linux/macOS: .venv/bin/python

# 2. Configure local environment (optional — offline checks & static gates work without a key)
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY=... and GEMINI_MODEL=gemini-helium

# 3. Run full verification suite
.\.venv\Scripts\python.exe bundle.py --check
node --check web/app.js; node --check static/replay.js; node --check web/replay.js; node --check shop/web/app.js
node --test tests/replay.test.cjs tests/app.test.cjs
.\.venv\Scripts\python.exe examples/sms/check_sms.py
.\.venv\Scripts\python.exe cli/toolclash_gate.py --pair AC   # exit 0
.\.venv\Scripts\python.exe cli/toolclash_gate.py --pair AB   # exit 2
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 4. Run ToolClash Workbench locally (http://127.0.0.1:8080, OpenAPI at /docs)
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8080

# 5. (Optional, in a second terminal) Run BazaarAI Shopping Assistant locally (http://127.0.0.1:8081)
$env:TOOLCLASH_URL = "http://127.0.0.1:8080"
.\.venv\Scripts\python.exe -m uvicorn shop.app:app --host 127.0.0.1 --port 8081
```

---

## Automated Verification Counts

- **Python `unittest` suite:** **`95/95 PASS`** (`test_toolclash.py` 16, `test_toolclash_review.py` 10, `test_sms_check.py` 3, `test_platform_extensions.py` 12, `test_replay_bridge.py` 2, `test_deep_regressions.py` 13, `test_shop_and_handoff.py` 8, `test_engine_deep.py` 23, `test_reliability.py` 8)
- **Node JavaScript tests:** **`28/28 PASS`** (`tests/replay.test.cjs` 11 + `tests/app.test.cjs` 17) plus `node --check` passing on `web/app.js`, `static/replay.js`, `web/replay.js`, and `shop/web/app.js`
- **Standalone SMS reference check:** **`3/3 PASS`** (`examples/sms/check_sms.py`)
- **CLI release gate:** `AC -> exit 0` (`PASS_TESTED`), `AB -> exit 2` (`HOLD`), Unicode-safe `--git-diff -z`
- **Strict-CSP bundle sync:** `bundle.py --check` **OK (`6` files + `shop/web/index.html` SHA-256 stamp)** synced byte-for-byte between `web/` and `static/` plus `shop/web/*` CSP scan

---

## CI/CD Release Gate & Cloud Run Deployment (`asia-south1`)

See [`.github/workflows/toolclash-gate.yml`](.github/workflows/toolclash-gate.yml) for the GitHub Actions workflow (`push` to `main`, `workflow_dispatch`, and `pull_request` with `permissions: contents: read`, `fetch-depth: 0`, `bundle.py --check`, JS syntax + `node --test`, `examples/sms/check_sms.py`, offline `unittest`, `AC=0` / `AB=2` controls, and PR `--git-diff` SARIF/Markdown gating).

Both `Dockerfile` (`toolclash`, explicit `COPY` list so `cloudbuild.shop.yaml` can read `shop/`) and `shop/Dockerfile` (`toolclash-shop`) run non-root containers (`USER 65532:65532`) in `asia-south1` with `GEMINI_API_KEY` injected via Secret Manager (`min-instances=0`, `max-instances=2`, `--allow-unauthenticated`). Safe traffic promotion and instant rollback:

```powershell
# Promote a verified revision to 100% while preserving rollback revisions
gcloud run services update-traffic toolclash `
  --to-revisions=toolclash-00010-ziw=100 `
  --project toolclash --region asia-south1

# Update toolclash-shop env var without overwriting Secret Manager bindings
gcloud run services update toolclash-shop `
  --update-env-vars="TOOLCLASH_URL=https://toolclash-qloa43tc7a-el.a.run.app" `
  --project toolclash --region asia-south1

# Instant rollback to preserved revisions if needed
gcloud run services update-traffic toolclash --to-revisions=toolclash-00008-wum=100 --project toolclash --region asia-south1
gcloud run services update-traffic toolclash-shop --to-revisions=toolclash-shop-00006-l6p=100 --project toolclash --region asia-south1
```

---

## Limitations & Honest Engineering Disclosures

- **Synthetic demo handler vs. real merchant backends:** BazaarAI's `V2 · Drifted Canary` is a deliberately incompatible synthetic handler built to demonstrate silent contract drift safely without touching real payments, orders, or third-party merchant APIs.
- **Schema proof scope & unsupported JSON Schema combinators:** Compatibility checks cover flat and recursive nested `properties`/`items`/`additionalProperties` (with cycle-guarded local `$ref` resolution), while changed tools using unsupported JSON Schema combinators (`oneOf`, `anyOf`, `allOf`, `not`, `if`/`then`/`else`, `dependentRequired`, `dependentSchemas`, `patternProperties`, `unevaluatedProperties`, `prefixItems`, `contains`, `uniqueItems`, `multipleOf`) are flagged `UNVERIFIED` rather than silently passing. JSON Schema `format` keywords are annotation-only unless explicitly checked by a validator.
- **Handler-enforced `V3` conflict check & self-declared `x_effect_contract`:** BazaarAI's `V3` dual-field conflict rejection (`action_code` vs `operation`) is enforced in the synthetic handler code (`execute_manage_cart_handler`) rather than modeled inside `x_effect_contract`. Because `x_effect_contract` is self-declared metadata, proofs verify declared contract agreement—not arbitrary runtime server code—and complement (do not replace) runtime IAM, authorization, and server-side confirmation checks.
- **Model ID alias & LLM non-determinism:** Gemini 4 calls target preview model ID `gemini-helium`. Because open-ended model routing is stochastic, ToolClash pairs live Gemini replays with deterministic neuro-symbolic gating (plus `0`-call deterministic handler replay via `POST /api/replay`) and keeps offline fixture mode (`0 ms / 0 tokens`) strictly isolated from live runs.
- **Per-instance memory rate limits & daily call caps:** `DailyCallBudget` (`250`/instance on `toolclash`, `200`/instance on `toolclash-shop`, bypassed via `X-Gemini-Api-Key`) and per-IP sliding-window limiters reside in process memory rather than a distributed quota store. Multi-replica deployments should enforce global quotas at Cloud Armor or API Gateway.
- **144-bit opaque trace TTL & single-region Cloud Run:** Opaque handoff traces (`secrets.token_urlsafe(18)`, `144`-bit entropy, `<900 KiB` cap) expire after 30 minutes (`SessionCartStore` carts expire after 2 hours). Both services run in single-region `asia-south1` (`min-instances=0`, `max-instances=2`), so idle cold starts add brief initial latency and there is no multi-region active-active failover.
