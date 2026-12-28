# ToolClash • Elephant Decision Table (Shared Contracts)

**Baseline commit:** `04a487aca230f0e6748c8b2b5e27cec90c326218` (`main`)  
**Implementation branch:** `feat/carbon-high-hardening`  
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
