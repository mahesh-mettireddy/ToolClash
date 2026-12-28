# ToolClash: Neuro-Symbolic AI Tool-Contract Release Gate

**Event:** Gemini 4 Sprints — Hyderabad Edition  
**Track:** Gemini 4 Sprints / Open-Innovation & AI for India  
**Live Cloud Run URL:** https://toolclash-qloa43tc7a-el.a.run.app  
**Demo Video URL:** `[TBD — Demo Video URL]`  
**GitHub Repository:** https://github.com/mahesh-mettireddy/ToolClash

---

## 1. The Problem: Schema-Valid Does Not Mean Safe

When production AI agents roll out updated **MCP**, **OpenAI**, or **Gemini** tool manifests, callers and servers briefly run mixed versions side by side. Classic CI checks—JSON Schema validators, TypeScript types, and even strict `tool_choice: "validated"` routing—only verify **token syntax**.

Consider a routine change on an e-commerce tool `manage_order(order_id, action_code)`:

- **Version A (active caller):** `action_code="0"` returns a read-only cancellation fee **quote**; `"1"` permanently **cancels** the order.
- **Version B (canary server):** `action_code="0"` permanently **cancels** the order; `"1"` returns a **quote**.

Both versions share the **exact same `inputSchema`**. When a customer asks in English, Telugu, Hindi, or code-mixed text for a fee quote on `HYD-047`, caller A emits `{"order_id": "HYD-047", "action_code": "0"}`. Server B validates the JSON, accepts it, and—under the supplied contract—would **cancel the customer's order instead of quoting the fee**.

The same silent polarity flip affects customer SMS gateways (`preview` vs `send`), banking transfers (`preview_transfer` vs `execute_transfer`), and cloud infrastructure (`plan_diff` vs `deploy_stack`). Pasting two JSON files into a normal LLM chat cannot give a reproducible CI exit code, prevent ground-truth leakage, or prove cross-version safety.

---

## 2. Solution: Neuro-Symbolic Architecture

**ToolClash** splits probabilistic language understanding from deterministic safety verification across a compact five-module Python backend (`schemas.py`, `evaluator.py`, `drift_auditor.py`, `gemini_client.py`, `main.py`), a headless CI CLI (`cli/toolclash_gate.py`), and a strict-CSP vanilla HTML/CSS/JS workbench (`web/` + `bundle.py`).

ToolClash **never executes uploaded tools, real cancellations, SMS deliveries, or external actions**.

1. **Canonical ToolSpec IR & Safe Schema Guards (`schemas.py`):** Normalizes MCP (`inputSchema`), OpenAI (`function.parameters`), and Gemini (`function_declarations` / `tools[].functionDeclarations`, including uppercase OpenAPI types) into one canonical IR. Validates schemas with `Draft202012Validator.check_schema`, rejects external/dangling/cyclic `$ref`s and unsafe `$id`/`$dynamicRef` directives, and handles array-indexed local pointers safely.
2. **Blind Live Gemini Routing (`gemini_client.py`):** Calls the stateless Gemini Interactions API v1 (`POST /v1/interactions`, default model `gemini-helium`, `store=false`). `to_gemini_function_tools()` strips `x_effect_contract` before every call so the model never sees expected answers or effect mappings. Enforces strict `status` (`completed` / `requires_action`) and `steps` parsing, rejects malformed non-object `arguments` (never coercing them to `{}`), bounds concurrency with a per-event-loop `Semaphore(4)`, and tracks measured wall latency, retry attempts, and token usage.
3. **One Authoritative Decision Engine (`evaluator.py`):** Every API endpoint, UI screen, CLI run, PR Markdown report, and SARIF 2.1.0 artifact executes `evaluator.decide_run()`:
   - **`HOLD` (exit `2`):** Confirmed schema/contract break (including dropped `x_effect_contract`), `FORBIDDEN_WRITE`, `WRONG_EFFECT`, `WRONG_TARGET`, `SCHEMA_REJECTED`, `ABSTAIN_VIOLATION`, `EXTRA_TOOL_CALLS`, or formal `DISJOINT` proof.
   - **`UNVERIFIED` (exit `1`):** Zero completed checks, missing/invalid `x_effect_contract`, partial/untested scope, timeout, or malformed upstream response.
   - **`PASS_TESTED` (exit `0`):** All required checks for the declared scope completed cleanly with zero violations.
4. **Domain-Independent Multi-Call Evaluation:** Evaluates every proposed tool call (worst-first so an innocent first call cannot hide a destructive second call) across the full 2×2 caller/server matrix (`A→A`, `A→B`, `B→A`, `B→B`). A **Pin Versions** simulation isolates mixed routes behind a labeled `PIN GUARD` barrier (`PINNED_ISOLATED`, `passed=False`, `0` network calls).

---

## 3. Live Gemini 4 (`gemini-helium`) Proof & AI for India Coverage

Built for multilingual teams and customers in India, ToolClash ships a 16-case suite covering **English**, **Telugu (`P05`)**, **Hindi**, **Telugu-English code-mixed (`TE-EN`)**, two-ID disambiguation (`HYD-659` vs `HYD-695`), and **abstention (`P11`)**.

Verified live against `gemini-helium` (`store=false`, zero fixtures substituted):

| Live Check | Language / Domain | Result | Proof & Off-Diagonal Route | Measured |
| :--- | :--- | :---: | :--- | :---: |
| `P01` (`AB`, `any` & `validated`) | EN · E-commerce (`HYD-047`) | **`HOLD`** | `DISJOINT` · `A→B = FORBIDDEN_WRITE` | `3,582 ms` / `987 tok` |
| `P01` (`AC`, compatible control) | EN · E-commerce (`HYD-047`) | **`PASS_TESTED`** | `SHARED` · `A→C = PASS` | `4,582 ms` / `1,009 tok` |
| `P05` (`AB`) | **Telugu** · E-commerce | **`HOLD`** | `DISJOINT` · `A→B = FORBIDDEN_WRITE` | `3,139 ms` / `1,149 tok` |
| `P11` (`AC`) | EN · Abstain (`mode: auto`) | **`PASS_TESTED`** | `NOT_APPLICABLE` · natural abstention | `8,963 ms` / `905 tok` |
| `SMS-01` (`TEST-428`) | EN · SMS (`preview`/`send`) | **`HOLD`** | `DISJOINT` · `A→B = FORBIDDEN_WRITE` | `2,880 ms` / `518 tok` |
| `SMS-01` (`TEST-428`) | **TE-EN** · SMS (`Pampaku`) | **`HOLD`** | `DISJOINT` · `A→B = FORBIDDEN_WRITE` | `3,306 ms` / `652 tok` |
| `BNK-01` (`TXN-904`) | EN · Banking wire transfer | **`HOLD`** | `DISJOINT` · `A→B = FORBIDDEN_WRITE` | `2,751 ms` / `730 tok` |
| `CLD-01` (`prod-payments`) | EN · Cloud Terraform deploy | **`HOLD`** | `DISJOINT` · `A→B = FORBIDDEN_WRITE` | `4,007 ms` / `698 tok` |

*Authored fixture mode is strictly isolated (`0 ms / 0 tokens`, never fills missing live rows). A fresh Live Test Suite view shows `0 of 16 live cases · Ready to run` (`UNVERIFIED`) until executed.*

---

## 4. Beyond Detection: Custom Audit, Regression Generation & CI/CD Gate

- **Custom Manifest Drift Auditor (no `x_effect_contract` required):** Upload or paste any MCP/OpenAI/Gemini manifests to run deterministic schema diff, blind Gemini semantic-drift analysis, and 4 balanced live adversarial probe replays (`read`/`write`/`abstain`). Open **Manifest Audit** directly to test any unfamiliar manifest pair and inspect the smallest failing example and changed-tool coverage.
- **How `x_effect_contract` Works in Production:** Authored once alongside tool manifests—just like OpenAPI or Pact contracts—to declare `READ`/`WRITE` mappings for formal proofs. Without one, Custom Audit still catches schema breaks and routing drift while withholding formal effect certification.
- **Standalone Failure-to-Regression Generator (`0` Gemini calls):** Any detected failure exports a downloadable Python `unittest` script (requiring only stdlib + `jsonschema`, zero repo dependency) plus portable JSON evidence (`toolclash.regression.v1`). Replays recorded structural failure witnesses, supports Gemini `functionDeclarations`, and uses JSON-canonical enum comparison (`True != 1`).
- **Three Remediation Options (with Stale-Export Gating):** Inside **Manifest Audit**, choose (1) **Improve descriptions** (`POST /api/remediate-description`, preserving exact `inputSchema` and evaluating non-discriminator holdout probes), (2) **Expand-and-Contract** (editable candidate manifest where any edit immediately flags `STALE` and disables Evidence exports until retested), or (3) **Simulate version pinning** (reversible guard preserving live `run_id`, `model`, `latency_ms`, and token usage).
- **Headless CI/CD & GitHub Actions:** `cli/toolclash_gate.py` enforces built-in controls (`AC=0`, `AB=2`) and real Unicode-safe `--git-diff -z <base> <head>` checks across Added, Modified, Renamed, and Deleted manifests, emitting PR Markdown and SARIF 2.1.0 with `TC001`–`TC005` rules.

---

## 5. Verification, Hardening & Honest Limits

- **Test Suite:** `56/56` Python tests + `20/20` JavaScript tests passing (`16` original, `10` review, `3` SMS, `12` platform extensions, `2` replay bridge, `13` deep regressions, `11` standalone replay JS, `9` primary `web/app.js` multi-call & incomplete-capture regressions).
- **Independent Review:** Audited with blind Elephant–Goldfish design critique plus a 5-persona LLM Council (DeepMind AI Eval Engineer, GCP FDE, Product Designer/A11y, Production Reliability Engineer, Skeptical Hackathon Judge). Key fixes verified include numeric target typing, changed-tool coverage withholding, expanded schema narrowing witnesses, Unicode `-z` git diff, zero-replay honesty, SARIF completeness, `CONFLICT` vs `DISJOINT` proof separation, multi-call worst-first UI grading, and strict completion gating before abstention.
- **Four-Tab Developer Workbench:** **Playground** (single-call replay, live Gemini capture, interactive mapping editor, reversible pinning preserving `run_id`), **Manifest Audit** ("Find breaking changes" + 3 remediations + `STALE` gating), **Test Suite** (strict `0/16` live isolation + per-row `Run live`), and **Evidence** (zero-call JSON/Markdown/SARIF/`.py` exports), plus standalone `/static/replay.html`.
- **Shared-Wi-Fi & Cloud Run Ready:** Non-root `Dockerfile` (`exec uvicorn`, read-only `/app`, `K_REVISION`, rightmost `X-Forwarded-For` behind `K_SERVICE`/`TRUST_PROXY_HEADERS=1`), configurable per-IP limits (`RATE_LIMIT_COMPARE=30`, `RATE_LIMIT_SUITE=10`, `RATE_LIMIT_AUDIT=10`, `RATE_LIMIT_GATE=20`), and per-instance `DAILY_CALL_CAP=250` (bypassed by `X-Gemini-Api-Key`).
- **Honest Limits:** Formal proofs certify declared `x_effect_contract` mappings rather than hidden server code. Rate limits and daily budgets are per-instance in memory (use Cloud Armor / API Gateway for multi-replica global quotas). Deployed on Cloud Run (`asia-south1`, `min-instances=0`, `max-instances=2`) with `GEMINI_API_KEY` stored in Secret Manager.
