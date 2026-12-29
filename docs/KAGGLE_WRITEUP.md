# ToolClash: Neuro-Symbolic AI Tool-Contract Release Gate

**Event:** Gemini 4 Sprints — Hyderabad Edition  
**ToolClash Workbench (No Sign-In):** https://toolclash-qloa43tc7a-el.a.run.app *(active `toolclash-00010-ziw`; rollbacks `toolclash-00008-wum`, `toolclash-00006-gik`)*  
**BazaarAI Shopping Demo (No Sign-In):** https://toolclash-shop-qloa43tc7a-el.a.run.app *(active `toolclash-shop-00008-gox`; rollbacks `toolclash-shop-00006-l6p`, `toolclash-shop-00005-mvf`)*  
**Demo Video URL:** `[TBD — Demo Video URL]`  
**GitHub Repository:** https://github.com/mahesh-mettireddy/ToolClash

> **Synthetic Demo Disclosure:** BazaarAI's `V2 · Drifted Canary` is a **deliberately incompatible synthetic shopping handler** engineered specifically to reproduce silent tool-contract drift safely—with **zero real payments, orders, or third-party mutations**. It is an isolated sandbox fixture, not an actual third-party merchant defect.

---

## 1. Problem Overview, Target Audience & What ToolClash Does

When production AI agents update **MCP**, **OpenAI**, or **Gemini** tool manifests, callers and servers run mixed versions during canary rollouts. JSON Schema validators, TypeScript types, and strict `tool_choice: "validated"` only verify **syntax**, not **semantics**.

If a tool server swaps `action_code="0"` (read-only price or fee preview) and `action_code="1"` (mutating cart write or order cancellation), both manifests share an **identical `inputSchema`**. A caller using Version 1 emits a 100% schema-valid tool call that a drifted Version 2 server silently executes as an unintended write—adding unrequested items to a cart, cancelling an order, sending an SMS, or triggering a cloud deployment.

**Target Audience:**
- **Agentic AI, MCP, and LLM Tool-Platform Engineers** evolving tool schemas across multi-service agent fleets.
- **DevSecOps and Release Engineering Teams** requiring reproducible pre-release CI/CD gates, SARIF 2.1.0 alerts, and executable regression tests before promoting canary tool servers.

**What ToolClash Does & Enterprise Lifecycle Role:** ToolClash pairs blind live Gemini 4 replays with deterministic neuro-symbolic verification to catch silent semantic drift, parameter flips, schema breaks, and **multilingual / code-mixed negation or target-swap errors (`EN`, `TE`, `HI`, `TE-EN`) during the testing phase itself—before rollout and without executing real external MCP or backend actions**. During development and CI/CD, teams prototype tool changes, export zero-call `.py` regressions, and emit machine-readable **`gateway_policy`** (`require_version_pinning`, `blocked_routes`) plus **SARIF 2.1.0** so enterprise MCP routers and API gateways can mediate between AI tool calls and server actions during canary rollouts. One engine (`evaluator.decide_run()`) drives identical verdicts across UI, API, CLI, Markdown, and SARIF: **`HOLD`** (exit `2`), **`UNVERIFIED`** (exit `1`), or **`PASS_TESTED`** (exit `0`).

---

## 2. Technical Breakdown & Architecture

```text
+-------------------------------------------------------------------------+
|                        User / Judge Browser                             |
+----------------+---------------------------------------+----------------+
                 | 1. Price-only prompt                  | 3. /?trace=<id>
                 v                                       v
+------------------------------+         +--------------------------------+
| BazaarAI Demo                |         | ToolClash Workbench            |
| (toolclash-shop)             |         | (toolclash)                    |
| - Blind V1 caller schema     |         | - 4-tab strict-CSP UI + CLI    |
| - Synthetic V1 / V2 / V3     |         | - schemas.py (Canonical IR)    |
| - POST /api/replay (0 calls) |         | - evaluator.py (Decide+Proof)  |
+-------+------------+---------+         +---------+------------+---------+
        |            | 2. POST /api/handoff        | 4. GET     |
        |            |    (opaque 144-bit ID)      | /api/      |
        |            |      +---------------+      | traces/id  |
        |            +----->| Cloud         |<-----+ (A->A/A->B)|
        | Blind V1          | Firestore     |                   | Replay,
        | tools             | (trace_store) |                   | 4-probe
        |                   | TTL: 2h / 30m |                   | audit &
        |                   +---------------+                   | fix
        v                                                       v
+-------------------------------------------------------------------------+
|         Gemini 4 Interactions API v1 (model ID: gemini-helium)          |
|        store=False · Semaphore(4) · x_effect_contract STRIPPED          |
+-------------------------------------------------------------------------+
```

### Core Components
1. **Canonical IR & Safe Schema Guards (`schemas.py`):** Normalizes MCP (`inputSchema`), OpenAI (`function.parameters`), and Gemini (`function_declarations` / `functionDeclarations`) into one `ToolSpec` IR. Validates Draft 2020-12 schemas, checks recursive nested `properties`/`items`/`additionalProperties` (with cycle-guarded local `$ref` resolution), rejects external/dangling/cyclic `$ref`s, and flags changed tools containing unsupported combinators (`oneOf`, `anyOf`, `allOf`, `not`, `if`/`then`/`else`, `dependentRequired`, `dependentSchemas`, `patternProperties`, `unevaluatedProperties`, `prefixItems`, `contains`, `uniqueItems`, `multipleOf`) as `UNVERIFIED` instead of silently passing.
2. **Authoritative Neuro-Symbolic Engine (`evaluator.py`):** Evaluates multi-call proposals worst-first, computes `DISJOINT` / `CONFLICT` / `SHARED` / `UNKNOWN` proofs over declared `x_effect_contract` mappings (preserving explicit `None` and leading-zero keys), and generates standalone executable Python `unittest` regression scripts (`0` Gemini calls; supports single-capture `capture_b=None` packs).
3. **Opaque Firestore Handoff & Deterministic Replay (`trace_store.py`, `shop/`):** BazaarAI persists validated `toolclash.handoff.v1` traces under a **144-bit** opaque `trace_id` (`secrets.token_urlsafe(18)`, `30`-minute TTL, `<900 KiB` cap) with per-session locks and generation tokens. `GET /api/traces/{trace_id}` computes **authoritative backend evaluation** (`A→A` and `A→B` only—never fabricating `B→A`/`B→B`). `POST /api/replay` replays immutable captured calls deterministically across `V1`/`V2`/`V3` (`0` Gemini calls) plus V3 dual-field conflict checking.
4. **Interactive Packet Simulator, Three Remediations & Stale-Export Gating:** A Dark Obsidian dual-conduit SVG packet simulator (`✓ JSON Schema: VALID` gate, `760ms` packet comets, 4-column contract switchboard) pairs with description-only remediation (preserving `inputSchema` with holdout probes), editable Expand-and-Contract manifests (marking `STALE` on edit until retested), and reversible `0`-call version pinning (`SIMULATED · PINNED` SVG shield preserving telemetry).

### Exact Gemini 4 Usage (`gemini_client.py`)
Every model call hits the stateless **Gemini 4 Interactions API v1** (`POST /v1/interactions`) using model ID **`gemini-helium`**, **`store=False`**, bounded retries (`429`/`500`/`502`/`503`/`504`), per-loop pooled `httpx.AsyncClient` + `asyncio.Semaphore(4)`, URL-encoded secret redaction, and strict `status`/`steps` parsing. `to_gemini_function_tools()` **recursively strips `x_effect_contract`** before every call so routing stays blind to ground-truth effects.

Gemini 4 powers **4 live roles**:
1. **Dual-Catalog Function-Call Capture** (`/api/compare`, `/api/explore`, `/api/suite`): Captures live tool calls across English, Hindi, Telugu, and TE-EN code-mixed prompts.
2. **Blind Semantic-Drift Audit & 4-Probe Replay** (`/api/audit-custom`, `/api/retest-remediation`): Audits arbitrary manifests without requiring `x_effect_contract` and replays 4 balanced adversarial probes (`read`/`write`/`abstain`).
3. **Description-Only Remediation** (`/api/remediate-description`): Rewrites ambiguous descriptions while keeping `inputSchema` identical and re-evaluating holdout probes.
4. **BazaarAI Shopping Assistant Routing** (`toolclash-shop` `/api/chat`): Routes shopping prompts against the V1 caller manifest so judges observe live V2 drift and V3 remediation firsthand.

---

## 3. Production Verification Evidence

Verified in clean, unauthenticated Chrome sessions (`2026-12-29 UTC`) across both live Cloud Run revisions (`toolclash-00010-ziw`, `toolclash-shop-00008-gox`):

1. **BazaarAI V2 Live Drift (`shop-V2-92e03964`):** Price-only prompt on `SKU-104` (`gemini-helium`, `2543 ms`) emitted `manage_cart({"action_code": "0", "sku_id": "SKU-104"})`. Synthetic V2 executed **`WRITE` (`add_to_cart`)**, jumping the cart **`₹0 → ₹3,199`**, and enabled **Analyze in ToolClash →** immediately.
2. **Deterministic V1/V2/V3 Replay (`0` calls):** Replayed identical captured arguments across clean carts: `V1=READ (No 0)`, `V2=WRITE (Yes 1)`, `V3=READ (No 0)`, plus V3 dual-field `REJECTED_CONFLICT`.
3. **Firestore Opaque Handoff (`XM56_tblfU_WMAbC3gRY-iNT`):** Navigated to `https://toolclash-qloa43tc7a-el.a.run.app/?trace=XM56_tblfU_WMAbC3gRY-iNT`, preserved exact run ID and cart delta across the Dark Obsidian packet stage (`✓ JSON Schema: VALID`), and verified **`FORBIDDEN_WRITE` / `HOLD`** plus `0`-call **`PINNED` / `BLOCKED`** (`SIMULATED · PINNED` shield).
4. **V3 Safe Verification, Multilingual & `validated` Mode:** Verified V3 safe `READ` (`Cart: 0 · ₹0`) across `SKU-104` (`shop-V3-5ae71ea6`, `2389 ms`), Telugu (`shop-V3-11b735b9`), and `SKU-105` (`shop-V3-c23f115e`); intentional `SKU-102` add (`shop-V3-54a488cc`); and ToolClash `validated` live **`FORBIDDEN_WRITE`** (`tc-CUSTOM-EXPLORE-48fb302b`).

**Automated Verification Suite:** **`95/95`** Python `unittest` tests (`test_engine_deep.py` 23, `test_reliability.py` 8), **`28/28`** Node JS tests, **`3/3`** SMS checks, **`12/12`** responsive viewports (`1440×900` through `360×800`), CLI `AC=0` / `AB=2`, and `bundle.py --check` OK (`6` files + `shop/web/*` SHA-256/CSP check).

---

## 4. Judge Test Instructions & Local Setup

**60-Second Unauthenticated Judge Walkthrough:**
1. Open `https://toolclash-shop-qloa43tc7a-el.a.run.app` and select **`V2 · Drifted Canary`**.
2. Send a price-only request (e.g., the `SKU-104` prompt above) and confirm the cart mutates from `₹0` to `₹3,199`.
3. Click **Analyze in ToolClash →** to open `https://toolclash-qloa43tc7a-el.a.run.app` with preserved `run_id`, arguments, and authoritative **`FORBIDDEN_WRITE`** verdict.
4. Click **Simulate version pinning** to confirm **`PINNED` / `BLOCKED`** with `0` extra model calls.
5. Return to BazaarAI, click **Reset cart & chat**, select **`V3 · Verified Fix`**, and repeat (or run deterministic **`Compare on V1 · V2 · V3 (0 calls)`**) to verify **`READ`** with `Cart: 0 · ₹0`.

**Local Setup Summary (`README.md` has full commands):** Install `requirements.txt` in a Python venv, optionally set `GEMINI_API_KEY` in `.env`, run `unittest`, `node --test`, and `bundle.py --check`, then start `uvicorn main:app --port 8080` (and `uvicorn shop.app:app --port 8081`).

---

## 5. Honest Engineering Limitations

- **Synthetic demo handler vs. real backends:** BazaarAI's `V2` handler is a synthetic showcase fixture; `V3` dual-field conflict rejection is enforced in handler code rather than modeled in `x_effect_contract`.
- **Self-declared contracts & unsupported schema combinators:** `x_effect_contract` is self-declared and does not replace runtime IAM or confirmation checks. Changed tools with unsupported combinators (`oneOf`/`anyOf`/`allOf`/`not`/`if`/`then`/`else`, etc.) return `UNVERIFIED`; `format` is annotation-only unless checked explicitly.
- **LLM non-determinism & model alias:** Model ID `gemini-helium` is stochastic; ToolClash pairs live captures with deterministic neuro-symbolic gating and `0`-call `POST /api/replay`.
- **Per-instance caps, TTL & single region:** Daily call caps (`250` workbench, `200` shop; BYOK bypassed) and rate limits reside in process memory. Handoff traces expire after `30` minutes. Both Cloud Run services run in single-region `asia-south1` (`min-instances=0`, `max-instances=2`), so cold starts add brief latency.
