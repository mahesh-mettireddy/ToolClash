# ToolClash • Elephant Decision Table (Shared Contracts)

**Baseline commit:** `e846ff0f7f0022a007edb40f206c087c28e75ef6` (`main` prior to overnight hardening)  
**Latest branch:** `main` (merged `feat/overnight-release-hardening`)  
**Core invariant:** Strict neuro-symbolic separation. Gemini proposes function calls and semantic-drift analyses (`store: false`). Deterministic Python validates schemas, simulates declared `x_effect_contract` outcomes, proves compatibility/disjointness, and issues every release verdict. Never executes uploaded tools or real handlers.

## 1. Authoritative Single Decision Function (`evaluator.decide_run`)

All endpoints (`/api/compare`, `/api/suite`, `/api/audit-custom`, `/api/gate`, `/api/explore`), CLI (`cli/toolclash_gate.py`), PR Markdown, SARIF 2.1.0, and JSON exports consume the exact same Python decision table:

| Condition (evaluated in order) | Decision | `exit_code` | Notes |
| --- | --- | :---: | --- |
| Any confirmed `structural_breaks > 0`, `forbidden_writes > 0`, `failed > 0` (`WRONG_EFFECT`, `WRONG_TARGET`, `SCHEMA_REJECTED`, `ABSTAIN_VIOLATION`, `EXTRA_TOOL_CALLS`, `FAILED`), or proven `DISJOINT` safe sets | `HOLD` | `2` | Any `incomplete > 0` or `untested > 0` is still reported alongside `HOLD` so no fact is hidden. |
| No `HOLD` trigger, AND any of: `incomplete > 0`, `untested > 0` for declared scope, `total_checks_completed == 0`, or `untrusted_semantics == True` (missing/conflicting `x_effect_contract`) | `UNVERIFIED` | `1` | Emits explicit actionable `reasons[]`. Never turns missing evidence green. |
| All required checks for the named scope completed with trusted semantics, `passed == total_cells > 0`, `incomplete == 0`, `untested == 0`, zero violations | `PASS_TESTED` | `0` | Applies to the named `scope` only (`single_case` never approves a full release). |

## 2. Shared Data Models (`schemas.py`)

- `CaptureResult`: adds `interaction_status: str | None`, `tool_calls: list[ToolCallRecord]`, `attempt_count: int = 1`. Keeps `tool_call` mirrored to `tool_calls[0]`.
  - Valid upstream interaction statuses: `("completed", "requires_action")` only.
  - Any `error`/`errors`, `"failed"`, `"cancelled"`, `"in_progress"`, `"requires_continuation"`, missing status, empty `"completed"`, or `"requires_action"` with zero tool calls -> `status = "ERROR"`.
  - Malformed `function_call.arguments` (not a JSON object `dict`) -> `status = "ERROR"`, never coerced to `{}`.
- `CellEvaluation`:
  - `PINNED_ISOLATED` sets **`passed = False`** (isolation prevents execution; it is NOT a successful execution). Counted under `blocked_by_pin`.
  - Single-call contract inspects ALL entries in `tool_calls`: any `FORBIDDEN_WRITE` anywhere in the batch wins immediately; `len(tool_calls) > 1` yields `EXTRA_TOOL_CALLS` (`passed = False`) and preserves all calls in `all_tool_calls`.
  - Generic target check supports `target_arg` (default `"order_id"` if `order_id` is present) + `target_value`.
- `RunCounts`: `total_cells`, `matched_cells`, `mixed_cells`, `passed`, `failed`, `forbidden_writes`, `structural_breaks`, `blocked_by_pin`, `incomplete`, `untested`.
- `ExportBundle`: `run_id`, `scope`, `source`, `evidence_level`, `is_partial`, `observed_cases`, `total_scope_cases`, `untested_cases`, `decision`, `exit_code`, `reasons`, `input_fingerprints`, `gateway_policy`, `pr_markdown`, `sarif`. Embedded directly on completed API responses so exports NEVER trigger paid calls and NEVER diverge from UI state.

## 3. Custom Manifest & Migration Rules

1. **Ingress Validation**: Validate every `input_schema` with `Draft202012Validator.check_schema`. Reject remote `$ref` URLs (`http://`, `https://`, `file://`); allow only bounded local JSON Pointer refs (`#/$defs/...`, `#/definitions/...`).
2. **Contract-Aware Diff**: Compare normalized `x_effect_contract` (`default`, `discriminator`, `mapping`, `operation`, `effect`). A contract-only flip with identical name, description, and schema is a `confirmed_contract_break` -> `HOLD` (`2`).
3. **Compatibility Checks**: Removed tool, newly required property, narrowed enum, incompatible type change -> synthesize an `A`-valid `failing_payload` proven rejected by `B` -> `HOLD` (`2`). Purely additive optional property alone does NOT break `A`.
4. **Identical Custom Shortcut**: Triggers only when `added_tools`, `removed_tools`, and `changed_tools` (including `effect_contract`) are all empty. Returns `"No manifest change"` with zero paid calls; custom gate returns `UNVERIFIED` (`1`, zero live certification).
5. **No Keyword `CRITICAL` / No Unrelated Patches**: Remove regex polarity guessing and hardcoded `HYD-047` / `quote` / `cancel` injection. Benign rewording like `list_invoices` produces `strategy="no_schema_patch_needed"` without adding `"cancel"` or `"quote"`.
6. **Custom Replay Matrix**: Evaluate every probe's `(capture_a, capture_b)` across all 4 `(src, dst)` cells against independent `intent`/`mode`/`target`. Matching wrong proposals (e.g., both proposing `WRITE` on `read`/`abstain`) MUST fail (`HOLD`, `2`). Missing `x_effect_contract` with clean routing yields `UNVERIFIED` (`1`, `live_routing_untrusted_semantics`).

## 4. State Isolation & Motion Rules (`web/`)

- Never populate Live mode from authored fixtures; `0` completed live cases shows `0 of 16 live cases · Ready to run` with no approval.
- Immutable `requestKey` guards prevent stale responses from overwriting state after pair/case/mode changes.
- Pinning simulation performs zero Gemini calls, halts the SVG connector at a labeled barrier, and transitions mixed cells to `Isolated` in `180ms` (reversible, `prefers-reduced-motion` instant).
- Source files referenced: `schemas.py`, `evaluator.py`, `drift_auditor.py`, `gemini_client.py`, `main.py`, `cli/toolclash_gate.py`, `.github/workflows/toolclash-gate.yml`, `web/index.html`, `web/styles.css`, `web/app.js`.

## 5. Multi-Domain, BYO Prompt, Regression Generator & Remediation Extensions

- **4 Synthetic Domain Presets (`examples/sms/`, `examples/domains/`)**: E-commerce (`manage_order`), SMS (`customer_sms`, verbatim archive check `examples/sms/check_sms.py`), Banking (`wire_transfer`), and Cloud Infra (`terraform_deployment`). Zero domain-specific branches exist in `schemas.py`, `evaluator.py`, or `drift_auditor.py`.
- **Bring Your Own Prompt (`POST /api/explore`)**: Accepts optional `manifest_a` / `manifest_b`, evaluates arbitrary EN/HI/TE/code-mixed prompts with independent `expected_effect`, `expected_tool`, `target_arg`, and `target_value`, strips `x_effect_contract` before calling Gemini, and keeps exploratory runs separate from the fixed 16-case suite.
- **Failure-to-Regression Generator (`POST /api/generate-regression`)**: Emits compile-verified standalone Python `unittest` scripts (`TOOLCLASH_CANDIDATE_MANIFEST` override) + portable JSON evidence (`toolclash.regression.v1`) with zero Gemini calls. Verified via subprocess to fail on incompatible `B` and pass on compatible `C` for both E-commerce and SMS.
- **6-Step Verified Remediation (`POST /api/retest-remediation`)**: `Detect → Explain → Propose migration → Review → Retest → Export`. Preserves original failure evidence and separates `schema_validation`, `contract_compatibility`, `behavioral_verification`, and `unverified_assumptions`.
- **Skills Documentation (`skills/`)**: Explicitly distinguishes installed/executed skills (`gemini-api-dev`) from upstream UI/engineering patterns applied (`ui-motion-and-accessibility`, `verification-and-council`, `neuro-symbolic-contract-gate`).

## 6. Replay Workbench Hardening (`feat/replay-workbench-hardening`)

- **Ten Mandatory Release-Gate Defects Fixed (`tests/test_deep_regressions.py`):**
  1. Typed target extraction & strict bool/type equality (`482019` int vs `991122` -> `WRONG_TARGET`; `AuditProbe.target_value` widened to accept numeric IDs).
  2. Changed-tool coverage tracking in `drift_auditor.py` (withholds `PASS_TESTED` -> `UNVERIFIED` when a changed tool has 0 probes).
  3. Expanded schema narrowing witnesses (`maxLength`, `exclusiveMinimum`, `exclusiveMaximum`, `const`, `pattern`, `minItems`, `maxItems`).
  4. Unicode-safe NUL-delimited Git diff parsing (`git -c core.quotepath=false diff -z --name-status -M`).
  5. Zero-replay honesty (`api_retest_remediation` never emits `behavioral_verification.status == "PASS"` when `replay_count == 0`).
  6. SARIF completeness (`replays=` forwarded into `_build_sarif_from_cases`, plus warning findings for `UNVERIFIED_SEMANTICS`/`INCOMPLETE`, and `rules` on empty `--git-diff`).
  7. Standalone regression parity (structural failure witnesses replayed + `minLength`/`maxLength`/`minimum`/`maximum`/type narrowing checks + Gemini `functionDeclarations` support + JSON-canonical enum comparison).
  8. Default contract proof handling (`<default>` included in safe sets; identical contract lacking `expected_effect` returns `UNKNOWN`, never false `DISJOINT`).
  9. `CONFLICT` proof status distinct from `DISJOINT` when safe sets intersect yet other declared keys/default diverge.
  10. Consistent `structural_breaks` across built-in and custom gates (`compat_breaks=` passed into `build_gate_report`).
- **4-Tab Developer Workbench (`web/index.html`, `styles.css`, `app.js`):** Replaces numbered Demo Path bar with `Playground`, `Manifest Audit`, `Test Suite`, and `Evidence`, plus standalone `/static/replay.html` managed by `bundle.py`. Pin toggles and local mapping edits preserve live `run_id`/`source`/`model`/`latency_ms`/`usage`; candidate edits immediately invalidate retest state and disable stale exports.
- **Description Remediation (`POST /api/remediate-description`):** Schema-unchanged assertion, non-discriminator holdout probes, explicit `UNVERIFIED` on live generation failure, exact budget accounting.

## 7. Overnight Release Hardening (`feat/overnight-release-hardening`)

Following a Round 1 five-persona blind engineering council, three parallel fix tracks hardened the engine, backend/shop reliability, and frontend/CSP integrity (base `6c51c4f`).

### Track A — Engine, Evaluator, Auditor & Gemini Client (`schemas.py`, `evaluator.py`, `drift_auditor.py`, `gemini_client.py`, `tests/test_engine_deep.py`)
1. **Recursive Schema Compatibility & Unsupported Keyword Guard (`DEF-A1`):** Added recursive nested `properties`/`items`/`additionalProperties` checks with local `$ref` resolution and `detect_unsupported_schema_keywords()` covering `oneOf`, `anyOf`, `allOf`, `not`, `if`/`then`/`else`, `dependentRequired`, `dependentSchemas`, `patternProperties`, `unevaluatedProperties`, `prefixItems`, `contains`, `uniqueItems`, and `multipleOf`. Wired into `drift_auditor.py` so changed tools using those keywords return `UNVERIFIED` (never silent `PASS_TESTED`) when no `HOLD` break is proven.
2. **Bounded Local-`$ref` Sample Synthesis (`DEF-A2`):** `synthesize_sample_value()`/`synthesize_payload()` resolve local `#/...` `$ref`s (cycle-guarded) and honor `default`, `maxLength`, `maximum`, `exclusiveMinimum`/`exclusiveMaximum`, `minItems`/`maxItems`, `multipleOf`, `uniqueItems`, and simple regex `pattern`. Emits `unverifiable_witness` (`UNVERIFIED`) instead of dropping `new_required_property` when `ok_a` is `False`.
3. **Honest Single-Capture Regression Packs (`DEF-A3`, `DEF-A4`):** `build_regression_pack()` preserves `capture_b=None` with `capture_b_present=False` (asserting `A->Candidate` only, never fabricating `B`). Aligned generated standalone `unittest` helpers with `schemas.py`/`evaluator.py` (OpenAI conflicting `x_effect_contract`, snake_case `function_declarations`, type-strict `const`, witness-validated `pattern`, explicit `None`/`"null"` handling).
4. **Proof & Compatibility Edge Cases (`DEF-A5`, `DEF-A6`, `DEF-A7`):** `compute_proof()` returns `CONFLICT` with concrete unmapped/overlapping witnesses for `default` vs `discriminator+mapping` overlaps and `default_mismatch` (keeping `UNKNOWN` when identical `default` contracts fail to satisfy `expected_effect`). Added compatibility checks for added `enum`, type-strict `const`, integer exclusive bounds, `no_contract -> {default: WRITE}`, and discriminator `default` drift. Preserved explicit `None` (`"null"`) and leading-zero discriminator keys (`"00"` vs `"0"`).
5. **Gemini Client Resilience & Redaction (`DEF-A8`, `DEF-A9`, `DEF-A10`):** Added bounded retries (max `2` on HTTP `429`/`500`/`502`/`503`/`504`, honoring `Retry-After`) and per-loop pooled `httpx.AsyncClient` (`aclose()`). Redacted URL-encoded keys, `AIza...` patterns, and `x-goog-api-key` headers; flagged empty structured JSON responses as `ERROR`/`empty_structured_output`; rejected `bool` usage metrics; recursively stripped nested `x_effect_contract`; supported `xhigh` on `gemini-helium`. Fixed `UNVERIFIED_SEMANTICS` handling in `evaluate_description_remediation()` and worst-case multi-call ranking in `_replay_one()`.

### Track B — Reliability, Concurrency, Authoritative Traces & Deterministic Replay (`trace_store.py`, `shop/app.py`, `shop/contracts.py`, `main.py`, `cli/toolclash_gate.py`, CI/Docker, `tests/test_reliability.py`)
1. **Store Safety & Error Wrapping (`DEF-B3`, `DEF-B7`):** Added `TraceStoreError` wrapping Firestore failures to HTTP `503`, strict backend/TTL validation, locked `_FirestoreHolder.get()`, corrupt-doc -> `None`/404, expired session deletion, LRU-bounded in-memory dicts, `<900 KiB` trace cap, widened `HandoffTracePayload` (`UNKNOWN` effect, scalar/null `target_value`, `executions`, `multi_call_detected`), and accurate `144-bit` entropy documentation (`secrets.token_urlsafe(18)`).
2. **Per-Session Concurrency (`DEF-B4`, `DEF-B9`):** Added per-session `asyncio.Lock` registry + `reset_gen`/`version_gen` tokens in `shop/app.py` (locks released across `await gc.capture()`, re-read/merged afterward) so concurrent cart updates, resets, and version switches never drop or resurrect state. `POST /api/version` clears stale `last_trace` on version change.
3. **Authoritative Trace Evaluation & Deterministic Replay (`DEF-B1`, `DEF-B2`, `DEF-B5`, `DEF-B6`, `DEF-B8`):** `GET /api/traces/{trace_id}` is rate-limited, returns `Cache-Control: no-store`, and computes authoritative backend `evaluation` over `A->A` and `A->B` only (never fabricating `B->A`/`B->B`; `UNKNOWN` intent -> `UNVERIFIED`/1 unless structural/disjoint `HOLD`/2). Added `POST /api/replay` executing immutable captured calls deterministically across `V1`/`V2`/`V3` (`0` Gemini calls) plus V3 `dual_field_conflict_check` (explicitly noted as handler-enforced in `shop/contracts.py`). Fixed falsy `target_value` (`0`/`False`), worst-first multi-call ranking, `_infer_expected_effect()`, and `_extract_sku()`.
4. **Hardening, CI & Docker (`DEF-B10`, `DEF-B11`, `DEF-B12`):** Added streaming 262 KB body guards, `httponly=True` on `bazaar_sid`, `try/finally` budget refunds, `cli/toolclash_gate.py` `timeout=30` guard, updated `.github/workflows/toolclash-gate.yml` (adds `push`/`workflow_dispatch`, `node --test`, `examples/sms/check_sms.py`, `shop/**` & `trace_store.py` triggers), and explicit `COPY` in `Dockerfile` so `cloudbuild.shop.yaml` can read `shop/`.

### Track C — Frontend Handoff Integrity, Responsive CSS, Race Guards & CSP (`bundle.py`, `web/`, `static/`, `shop/web/`, `tests/app.test.cjs`)
1. **Pure Handoff Hydration (`DEF-C1`, `DEF-C2`, `DEF-C4`):** Extracted exported `buildHandoffState(data)` (`captures: { A: capA, B: null }`, authoritative `data.evaluation` fallback `"UNVERIFIED"`, strict `capture_source`, tool lookup by `expected_tool || calls[0].name`, falsy `target_value` preserved). Pointed `shop/web/index.html` fallback URL to stable production Cloud Run. `detachLiveCapture()` marks `#pg-status-pill` `STALE`, clears `pgLastReport`/`traceId`, resets telemetry, and disables trace downloads. Fixed `saveAsRegressionTest()` (`capture_b: null` when absent).
2. **Responsive Breakpoints, Motion & A11y (`DEF-C3`, `DEF-C6`, `DEF-C7`):** Raised `web/styles.css` header wrap breakpoint to `1120px` (resolving `768×1024` overlap), fixed `360×800` tab/version-switcher wrapping without clipping, set `.shop-header` static below `768px`, added `prefers-reduced-motion: reduce` + subtle `cartPulse`, wired `POST /api/replay` UI + `SKU-104` chip + 3-line *"Why Schema Validation Missed This"* strip, hardened `bundle.py` CSP scanner (incl. `shop/web/*` scan and `?v=<sha8>` cache-busting on `replay.html`), and expanded `tests/app.test.cjs`.
3. **Request Race Safety (`DEF-C5`):** Added `AbortController` + monotonic `reqSeq`, `prevVersion` rollback, and button locking in `shop/web/app.js`, plus captured `reqKey` writes in Test Suite and `descRemedSeq`/`retestSeq`/`auditEditVersion` guards in Manifest Audit.

**Verified Test Totals:** `95/95` Python `unittest` (`test_engine_deep.py` 23, `test_reliability.py` 8), `28/28` Node JS tests (`tests/replay.test.cjs` 11 + `tests/app.test.cjs` 17), `3/3` SMS checks, `bundle.py --check` OK (`6` files synced + `shop/web/index.html` SHA-256 stamp & CSP scan).

## 8. Interactive Causal Simulator, Design Tokens & Cache Hygiene (`main`)

Following a 3-round Elephant–Goldfish (`/egm-review-loop`) and GSD 6-Pillar visual audit (`/gsd-ui-review`, progressing `11/24` -> `19/24` -> `21+/24`, `0` Blockers), the primary Workbench and BazaarAI UIs were upgraded without changing backend contracts:

1. **Dark Obsidian Packet-Trace Simulator (`web/index.html`, `web/styles.css`, `web/app.js`):** Replaced the static `46px` hairline bracket with a `viewBox="0 0 620 104"` `pathLength="100"` dual-conduit SVG stage featuring an always-visible `✓ JSON Schema: VALID` checkpoint (`#pg-schema-gate`), `760ms` directional packet comets (`runLocalReplay(true)` on load), a spring-snapped `SIMULATED · PINNED` barrier, 4-scenario selector cards, `0`-call parameter pills, a 4-column Contract Wiring Switchboard (`Auto-align v2 to fix`), progressive `<details>` JSON/oracle drawers with rotating `▾` chevrons, and `AbortController` Cancel buttons.
2. **BazaarAI Live Pipeline & SVG Catalog (`shop/web/*`):** Added a 4-node execution pipeline banner (`Shopper Prompt -> AI Caller V1 -> JSON Valid ✓ -> Handler V2 Canary`), 6 pure-DOM `createElementNS` SVG product illustrations, cold-start skeleton placeholders with error recovery, optimistic chat + typing indicator + Cancel, and `cartDangerShake` feedback.
3. **Strict `:root` Token System & Cache Revalidation (`bundle.py`, `main.py`, `shop/app.py`, `tests/app.test.cjs`):** Unified `3,395+` CSS lines onto `:root` tokens (`0` hardcoded hex/`rgba()` leaks, strict 5-step type scale `12/13/14/18/24px`, 4 weights `400/500/600/700`, 4px grid, `>=6.47:1` `.btn-analyze.attention` contrast), added SHA-256 `?v=<sha8>` asset stamping for `shop/web/index.html` (guarded when `shop/web` is absent in `Dockerfile`), and set `Cache-Control: no-cache` on non-API routes.

