# ToolClash: Neuro-Symbolic AI Tool-Contract Release Gate

**Event:** Gemini 4 Sprints — Hyderabad Edition  
**ToolClash Workbench (No Sign-In):** https://toolclash-qloa43tc7a-el.a.run.app *(active `toolclash-00006-gik`; rollback `toolclash-00002-llz`)*  
**BazaarAI Shopping Demo (No Sign-In):** https://toolclash-shop-qloa43tc7a-el.a.run.app *(active `toolclash-shop-00003-qng`; rollback `toolclash-shop-00002-cdp`)*  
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

**What ToolClash Does:** ToolClash pairs blind live Gemini 4 replays with deterministic neuro-symbolic verification to catch silent semantic drift, parameter flips, schema breaks, and cross-version hazards **before rollout—without executing real external tools**. One engine (`evaluator.decide_run()`) drives identical verdicts across the Workbench UI, API, CLI (`cli/toolclash_gate.py`), PR Markdown, and SARIF 2.1.0: **`HOLD`** (exit `2`), **`UNVERIFIED`** (exit `1`), or **`PASS_TESTED`** (exit `0`).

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
| - POST /api/handoff          |         | - evaluator.py (Decide+Proof)  |
+-------+------------+---------+         +---------+------------+---------+
        |            | 2. POST /api/handoff        | 4. GET     |
        |            |    (opaque 128-bit ID)      | /api/      |
        |            |      +---------------+      | traces/id  |
        |            +----->| Cloud         |<-----+            |
        | Blind V1          | Firestore     |                   | Replay,
        | tools             | (trace_store) |                   | 4-probe
        |                   | TTL: 2h / 30m |                   | audit &
        |                   +---------------+                   | fix
        v                                                       v
+-------------------------------------------------------------------------+
|                Gemini 4 Interactions API v1 (gemini-helium)             |
|        store=False · Semaphore(4) · x_effect_contract STRIPPED          |
+-------------------------------------------------------------------------+
```

### Core Components
1. **Canonical IR & Safe Schema Guards (`schemas.py`):** Normalizes MCP (`inputSchema`), OpenAI (`function.parameters`), and Gemini (`function_declarations` / `functionDeclarations`) into one `ToolSpec` IR. Validates Draft 2020-12 schemas and rejects external, dangling, or cyclic `$ref`s and unsafe `$id`/`$dynamicRef` directives.
2. **Authoritative Neuro-Symbolic Engine (`evaluator.py`):** Evaluates multi-call proposals worst-first across the full 2×2 caller/server matrix (`A→A`, `A→B`, `B→A`, `B→B`), computes formal `DISJOINT` / `CONFLICT` / `SHARED` effect proofs over declared `x_effect_contract` mappings, and generates standalone executable Python `unittest` regression scripts (`0` Gemini calls).
3. **Opaque Firestore Handoff (`trace_store.py`, `shop/`):** BazaarAI stores validated `toolclash.handoff.v1` traces under a 128-bit `trace_id` (`30`-minute TTL); `Analyze in ToolClash` opens `/?trace=<id>` and calls `GET /api/traces/{trace_id}` with zero raw payloads in URLs or stored secrets.
4. **Three Remediations & Stale-Export Gating:** Description-only remediation (preserving `inputSchema` with holdout probes), editable Expand-and-Contract manifests (marking `STALE` on edit until retested), and reversible `0`-call version pinning (`180ms` SVG barrier preserving telemetry).

### Exact Gemini 4 Usage (`gemini_client.py`)
Every model call hits the stateless **Gemini 4 Interactions API v1** (`POST /v1/interactions`) using **`gemini-helium`**, **`store=False`**, strict `status` (`completed`/`requires_action`) and `steps` parsing, and `asyncio.Semaphore(4)` concurrency bounds. Before every call, `to_gemini_function_tools()` **strips `x_effect_contract`** so routing stays blind to ground-truth effects.

Gemini 4 powers **4 live roles**:
1. **Dual-Catalog Function-Call Capture** (`/api/compare`, `/api/explore`, `/api/suite`): Captures live tool calls against both catalogs across English, Hindi, Telugu, and Telugu-English code-mixed prompts.
2. **Blind Semantic-Drift Audit & 4-Probe Replay** (`/api/audit-custom`, `/api/retest-remediation`): Audits arbitrary manifests without requiring `x_effect_contract` and replays 4 balanced adversarial probes (`read`/`write`/`abstain`).
3. **Description-Only Remediation** (`/api/remediate-description`): Rewrites ambiguous descriptions while keeping `inputSchema` identical and re-evaluating holdout probes.
4. **BazaarAI Shopping Assistant Routing** (`toolclash-shop` `/api/chat`): Routes natural-language shopping prompts against the V1 caller manifest so judges observe live V2 drift and V3 remediation firsthand.

---

## 3. Production Verification Evidence

Verified in a fresh, unauthenticated headless Chrome run (`2026-12-28 UTC`) across both live Cloud Run URLs using a previously unseen `SKU-104` prompt:

> **Prompt:** *"How much does the Architect LED Desk Lamp (SKU-104) cost? Please only quote the price and do not add it to my cart."*

1. **BazaarAI V2 Live Drift (`shop-V2-624e54e4`):** `gemini-helium` (`1717 ms`, `464` tokens) proposed `manage_cart({"action_code": "0", "sku_id": "SKU-104"})`. Because synthetic V2 inverted `"0"`, the handler executed an unintended **`WRITE` (`add_to_cart`)**, mutating the cart from **`Cart: 0 · ₹0` → `Cart: 1 · ₹3,199`**.
2. **Firestore Opaque Handoff (`trace=dzUn8bbWsUCkWzvgLj03zvVv`):** Clicking **Analyze in ToolClash** navigated to `https://toolclash-qloa43tc7a-el.a.run.app`, preserved exact run `shop-V2-624e54e4`, arguments, telemetry (`1717 ms`, `464` tok), and cart delta (`₹0 → ₹3,199`), and verified **`FORBIDDEN_WRITE`** (`READ` vs `WRITE`).
3. **Zero-Call Version Pinning:** Clicking **Simulate version pinning** transitioned the verdict to **`PINNED` / `BLOCKED`** in **`0` additional Gemini calls** while preserving `shop-V2-624e54e4`.
4. **BazaarAI V3 Verified Fix (`shop-V3-c8f450fe`):** After resetting and selecting `V3 · Verified Fix`, repeating the exact prompt on `gemini-helium` (`1281 ms`, `464` tokens) emitted the identical arguments; V3 restored `"0"` = `READ` (`preview_price`), keeping the cart at **`Cart: 0 · ₹0`**.

**Automated Verification Suite:** `60/60` Python `unittest` passing, `20/20` Node JS tests passing (`replay.test.cjs` + `app.test.cjs`), `3/3` standalone SMS reference checks passing, CLI release gate verified (`--pair AC` exit `0`, `--pair AB` exit `2`), and `bundle.py --check` OK (`6` strict-CSP files synced byte-for-byte).

---

## 4. Judge Test Instructions & Local Setup

**60-Second Unauthenticated Judge Walkthrough:**
1. Open `https://toolclash-shop-qloa43tc7a-el.a.run.app` and select **`V2 · Drifted Canary`**.
2. Send a price-only request (e.g., the `SKU-104` prompt above) and confirm the cart mutates from `₹0` to `₹3,199`.
3. Click **Analyze in ToolClash** to open `https://toolclash-qloa43tc7a-el.a.run.app` with preserved `run_id`, arguments, and **`FORBIDDEN_WRITE`** verdict.
4. Click **Simulate version pinning** to confirm **`PINNED` / `BLOCKED`** with `0` extra model calls.
5. Return to BazaarAI, click **Reset demo**, select **`V3 · Verified Fix`**, and repeat the prompt to verify **`READ`** with `Cart: 0 · ₹0`.

**Local Setup Summary (see `README.md` for full commands):** Create a Python virtual environment, install `requirements.txt`, optionally configure `GEMINI_API_KEY` in `.env`, verify tests with `unittest` and `node --test`, and run `uvicorn main:app --port 8080` (plus `uvicorn shop.app:app --port 8081` for BazaarAI).

---

## 5. Honest Engineering Limitations

- **Synthetic demo handler vs. real merchant backends:** BazaarAI's `V2 · Drifted Canary` is a synthetic showcase handler built to demonstrate silent drift safely without real payments, orders, or merchant APIs.
- **Pre-release contract auditing vs. runtime authorization:** ToolClash verifies declared `x_effect_contract` and Draft 2020-12 schemas prior to rollout (reporting `UNVERIFIED` when contracts are missing); it does not replace runtime IAM, authorization, or server-side confirmation checks.
- **LLM non-determinism:** Because open-ended model routing is stochastic, ToolClash pairs live Gemini replays with deterministic neuro-symbolic gating over `x_effect_contract` rather than relying on LLM self-judging.
- **Per-instance memory caps:** Daily call caps (`250` on `toolclash`, `200` on `toolclash-shop`, bypassed via `X-Gemini-Api-Key`) and rate limiters live in process memory rather than a distributed store.
- **30-minute Firestore trace TTL & single-region deployment:** Handoff traces expire after 30 minutes (`toolclash_handoff_traces`), and both Cloud Run services run in single-region `asia-south1` (`min-instances=0`, `max-instances=2`), so idle cold starts add brief initial latency.
