# ToolClash — Neuro-Symbolic AI Tool-Contract Release Gate

> **ToolClash catches breaking AI tool updates where a request still passes JSON Schema validation—like a fee quote silently flipping into a cancellation or SMS send—by proving contract mismatches and replaying Gemini function calls without ever executing a real tool.**

- **Live Cloud Run URL (rollback `toolclash-00002-llz`, `main` at `ed939dc`):** https://toolclash-qloa43tc7a-el.a.run.app
- **Demo Video URL:** `[TBD — Demo Video URL]`
- **GitHub Repository:** https://github.com/mahesh-mettireddy/ToolClash
- **Workbench UI:** 4-tab workspace (`Playground`, `Manifest Audit`, `Test Suite`, `Evidence`) plus standalone single-call bench at `/static/replay.html`.

**ToolClash** detects silent semantic drift, parameter polarity flips, schema breaks, and cross-version hazards across **MCP**, **OpenAI**, and **Gemini** function-calling manifests — **before** a rollout reaches production, and **without ever executing a real tool or external action**.

## How `x_effect_contract` Works in Production

- **Authored once, versioned with your tools:** Like OpenAPI or Pact consumer-driven contracts, teams declare a small `x_effect_contract` mapping (`discriminator`, `READ`/`WRITE` effects, `operation`) once alongside each tool manifest and update it in PRs.
- **Never leaked to the model:** `schemas.to_gemini_function_tools()` strips `x_effect_contract` before every Gemini Interactions API call so routing behavior stays blind and realistic.
- **Optional for onboarding:** Custom Manifest Audit works **without** `x_effect_contract` — running deterministic schema diff plus live Gemini 4 semantic-drift detection and dual-catalog probe replay (withholding formal effect certification until a contract is supplied).

## Why ToolClash Exists (Beyond Pasting JSON Into Chat)

JSON Schema and `tool_choice: "validated"` only check syntax. When a server swaps `action_code="0"` (quote) and `action_code="1"` (cancel), the payload remains 100% schema-valid while flipping a read-only customer quote into an irreversible cancellation.

Unlike a chat prompt, ToolClash provides:
1. **Formal Neuro-Symbolic Proofs** — validates Draft 2020-12 schemas (rejecting unsafe external/cyclic `$ref`s), proves `DISJOINT` vs `SHARED` effect sets over declared `x_effect_contract` mappings, and emits concrete witness payloads.
2. **Real Gemini Function-Calling Replays** — calls the stateless Gemini Interactions API v1 (`POST /v1/interactions`, default model `gemini-helium`, `store=false`) across both catalogs **without ever leaking `x_effect_contract` or expected labels** to the model.
3. **One Authoritative Decision Engine** — `evaluator.decide_run()` drives identical verdicts across API, UI, CLI, PR Markdown, and SARIF 2.1.0:
   - `HOLD` (exit `2`) — confirmed schema/contract break, `FORBIDDEN_WRITE`, `WRONG_EFFECT`, `WRONG_TARGET`, `SCHEMA_REJECTED`, `ABSTAIN_VIOLATION`, `EXTRA_TOOL_CALLS`, `DISJOINT`, or `CONFLICT` proof.
   - `UNVERIFIED` (exit `1`) — zero completed checks, missing `x_effect_contract`, untested changed tools, partial/untested scope, timeout, or malformed upstream response.
   - `PASS_TESTED` (exit `0`) — all required checks for the named scope completed with zero violations.
4. **Failure-to-Regression Generator** — turn any failure into a downloadable, standalone executable Python `unittest` script + portable JSON evidence (`toolclash.regression.v1`) that **fails against the incompatible version** and **passes against a compatible version** via `TOOLCLASH_CANDIDATE_MANIFEST`.
5. **Three Remediation Options (with Stale-Export Gating)** — In **Manifest Audit**: (1) **Improve descriptions** (`POST /api/remediate-description`, preserving exact `inputSchema` + holdout probes), (2) **Expand-and-Contract** (editable candidate manifest where any edit immediately marks `STALE` and disables stale exports until retested), and (3) **Simulate version pinning** (reversible `180ms` barrier preserving live `run_id`, `model`, `latency_ms`, and token usage).

---

## Quick Start (Local)

```bash
# 1. Create venv & install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt   # Linux/macOS: .venv/bin/python

# 2. Configure local environment (optional — offline examples & static checks work without a key)
cp .env.example .env
# Set GEMINI_API_KEY=... and GEMINI_MODEL=gemini-helium in .env

# 3. Verify static bundle matches web/ source & run all tests
.\.venv\Scripts\python.exe bundle.py --check
node --check web/app.js
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 4. Run ToolClash locally
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8080
```

Open **http://127.0.0.1:8080** (interactive OpenAPI docs at **http://127.0.0.1:8080/docs**).

---

## Supported Domains (Zero Domain-Specific Engine Branches)

| Domain Preset | Baseline / Drift / Control Files | Hazard Demonstrated |
| --- | --- | --- |
| **E-commerce** (16 multilingual cases: EN, TE, HI, TE-EN) | `data/manifests/{A,B,C}.json` | `manage_order`: `action_code="0"` fee quote vs `"1"` irreversible cancellation |
| **SMS** (standalone check included) | `examples/sms/{A-baseline,B-drift,C-compatible}.json` | `customer_sms`: `mode="preview"` vs `"send"` on `TEST-428` |
| **Banking** (synthetic) | `examples/domains/banking-{A,B,C}.json` | `wire_transfer`: `stage="0"` fee preview vs `"1"` execute transfer on `TXN-904` |
| **Cloud Infra** (synthetic) | `examples/domains/cloud-{A,B,C}.json` | `terraform_deployment`: `run_code="0"` plan diff vs `"1"` live deploy on `prod-payments` |

Run the standalone SMS regression script directly:
```bash
.\.venv\Scripts\python.exe examples/sms/check_sms.py
```

---

## Architecture & Module Map

| File | Responsibility |
| --- | --- |
| `schemas.py` | Pydantic v2 contracts, canonical `ToolSpec` IR (MCP/OpenAI/Gemini), Draft 2020-12 & local `$ref` safety guards, `normalize_effect_contract`, `to_gemini_function_tools` (strips `x_effect_contract`) |
| `evaluator.py` | Pure neuro-symbolic engine: `evaluate_cell` (multi-call worst-first), `compute_proof`, `check_manifest_compatibility`, `compute_manifest_diff`, `decide_run`, `build_export_bundle`, `build_regression_pack` |
| `drift_auditor.py` | Custom manifest auditor: deterministic findings, Gemini advisory semantic scan, 4-probe dual-catalog replay against independent labels, domain-specific migration candidates |
| `gemini_client.py` | Async Gemini 4 Interactions API client (`store=False`, `thinking_level` clamping, per-event-loop `Semaphore(4)`, strict `status`/`steps` parsing, zero secret leakage) |
| `main.py` | Thin FastAPI gateway, strict CSP headers, per-IP sliding-window rate limiter, per-instance daily call budget (BYOK bypass), and static bundle mount |
| `cli/toolclash_gate.py` | Headless CI/CD CLI (`--pair`, `--manifest-a`/`--manifest-b`, `--git-diff <base> <head>`, JSON/Markdown/SARIF outputs) |
| `web/` & `bundle.py` | Vanilla HTML/CSS/JS frontend (`bundle.py --check` enforces byte-for-byte sync with `static/`), strict CSP, single-proposal SVG split + `180ms` reversible pinning barrier, `@media (prefers-reduced-motion: reduce)` |
| `skills/` | Documented skills and methodologies used to build and audit ToolClash |

---

## HTTP API Endpoints

| Method & Path | Purpose |
| --- | --- |
| `GET /api/health` (`/healthz` local alias) | Model name, `gemini_configured`, `verified_live_calls`, per-instance daily call usage/cap (use `/api/health` on Cloud Run because GFE reserves `/healthz`) |
| `GET /api/bootstrap` | Built-in manifests, 16 requests, 4 domain presets, offline fixtures, backend migration candidates |
| `POST /api/compare` | Live Gemini 2-call dual-catalog comparison for a built-in case (`AB`/`AC`, `any`/`validated`) |
| `POST /api/explore` | **Bring Your Own Prompt** (EN/HI/TE/code-mixed) with independent expected intent/tool/target on built-in or arbitrary custom manifests |
| `POST /api/suite` | Live Gemini 16-case multilingual suite (`32` calls, `Semaphore(4)`) |
| `POST /api/audit-custom` | Custom manifest static diff + optional live 4-probe semantic drift audit (up to `9` calls) |
| `POST /api/remediate-description` | Description-only remediation preserving exact `inputSchema`, evaluated against separate holdout probes |
| `POST /api/retest-remediation` | Before-and-after remediation retest returning separate `schema_validation`, `contract_compatibility`, `behavioral_verification` (never `PASS` on 0 replays), and `unverified_assumptions` |
| `POST /api/generate-regression` | Generates standalone compile-verified Python `unittest` script + portable JSON evidence (`0` Gemini calls) |
| `POST /api/gate` | Authoritative release gate returning `decision`, `exit_code`, `gateway_policy`, `pr_markdown`, `sarif`, and full `ExportBundle` |

## Verification Counts

- **Python unit & deep regression suite:** `56/56 PASS` (`tests/test_toolclash.py` 16, `tests/test_toolclash_review.py` 10, `tests/test_sms_check.py` 3, `tests/test_platform_extensions.py` 12, `tests/test_replay_bridge.py` 2, `tests/test_deep_regressions.py` 13)
- **JavaScript tests:** `11/11 PASS` (`tests/replay.test.cjs`) + `9/9 PASS` (`tests/app.test.cjs` against primary `web/app.js` & `static/app.js`)
- **Strict-CSP bundle check:** `bundle.py --check` OK (6 files synced byte-for-byte between `web/` and `static/`)
- **CLI release gate:** `AC -> exit 0`, `AB -> exit 2`, Unicode-safe `--git-diff -z`

---

## CI/CD Release Gate & GitHub Actions

```bash
# Built-in controls
.\.venv\Scripts\python.exe cli/toolclash_gate.py --pair AC    # exits 0 (PASS_TESTED)
.\.venv\Scripts\python.exe cli/toolclash_gate.py --pair AB    # exits 2 (HOLD canary)

# Real PR manifest diff (handles Added, Modified, Renamed, Deleted)
.\.venv\Scripts\python.exe cli/toolclash_gate.py \
  --git-diff <base_sha> <head_sha> \
  --manifest-glob "data/manifests/*.json" \
  --format markdown \
  --sarif-out toolclash-pr.sarif
```

See [`.github/workflows/toolclash-gate.yml`](.github/workflows/toolclash-gate.yml) — runs with `permissions: contents: read`, `fetch-depth: 0`, verifies `bundle.py --check`, `node --check web/app.js`, all offline unit tests, explicit `AC=0` / `AB=2` control assertions, and real `--git-diff` gating on PR manifests.

---

## Container & Cloud Run Deployment (Hardened for `asia-south1`)

The repo ships a non-root `Dockerfile` and `.dockerignore` (excluding `.env`, `.venv`, and local scratch files). When deploying to your own authorized GCP project:

```bash
# Deploy hardened service in asia-south1 (cost-safe for $5 credits + Secret Manager)
gcloud run deploy toolclash \
  --project toolclash \
  --region asia-south1 \
  --source . \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=2 \
  --concurrency=20 \
  --memory=512Mi \
  --cpu=1 \
  --timeout=180 \
  --set-env-vars "GEMINI_MODEL=gemini-helium,DAILY_CALL_CAP=250,RATE_LIMIT_COMPARE=30,RATE_LIMIT_SUITE=10,RATE_LIMIT_AUDIT=10,RATE_LIMIT_GATE=20" \
  --set-secrets GEMINI_API_KEY=GEMINI_API_KEY:latest

# Optional zero-traffic tagged canary rollout before promoting
gcloud run deploy toolclash \
  --project toolclash \
  --region asia-south1 \
  --source . \
  --no-traffic \
  --tag candidate \
  --min-instances=0 \
  --max-instances=2 \
  --concurrency=20 \
  --memory=512Mi \
  --cpu=1 \
  --timeout=180 \
  --set-env-vars "GEMINI_MODEL=gemini-helium,DAILY_CALL_CAP=250,RATE_LIMIT_COMPARE=30,RATE_LIMIT_SUITE=10,RATE_LIMIT_AUDIT=10,RATE_LIMIT_GATE=20" \
  --set-secrets GEMINI_API_KEY=GEMINI_API_KEY:latest

# Smoke test the candidate revision URL (use /api/health — Cloud Run GFE reserves /healthz)
curl -fsS https://<CANDIDATE_HOST>/api/health

# Promote only after passing checks
gcloud run services update-traffic toolclash --to-tags candidate=100 --project toolclash --region asia-south1

# Instant rollback to previous revision
gcloud run services update-traffic toolclash --to-revisions <PREVIOUS_REVISION>=100 --project toolclash --region asia-south1
```

Configurable per-IP rate limits (defaults tuned for shared office Wi-Fi NAT behind Cloud Run):
`RATE_LIMIT_COMPARE=30`, `RATE_LIMIT_SUITE=10`, `RATE_LIMIT_AUDIT=10`, `RATE_LIMIT_GATE=20` (requests/min/IP). `DAILY_CALL_CAP=250` per instance (`500` total across `--max-instances=2`) acts as the real quota guardrail and is bypassed when callers supply `X-Gemini-Api-Key`.

---

## Known Verification Limits (Honest Disclosure)

- **Declared contracts vs. hidden server code**: ToolClash proves compatibility and disjointness strictly over JSON Schema Draft 2020-12 and declared `x_effect_contract` metadata. Without a valid `x_effect_contract`, ToolClash reports `UNVERIFIED` / `live_routing_untrusted_semantics` rather than guessing backend behavior.
- **Per-instance call budget & proxy headers**: `DailyCallBudget` and `SlidingWindowRateLimiter` live in process memory (`budget_scope: "per_instance_memory"`). Set `TRUST_PROXY_HEADERS=1` only behind a trusted reverse proxy (Cloud Run enables rightmost `X-Forwarded-For` parsing automatically via `K_SERVICE`). On multi-instance Cloud Run deployments, enforce shared quotas at Cloud Armor / API Gateway.
- **Hosted CI & Cloud Run**: Verify `.github/workflows/toolclash-gate.yml` on an actual GitHub PR and deploy Cloud Run only to an authorized project using Secret Manager. No external SMS, banking, cloud, or order-cancellation handlers are ever executed.
- **Deterministic vs. stochastic model calls**: Authored fixture mode (`0 ms / 0 tokens`) is strictly isolated from live Gemini calls and never fills missing live rows.
