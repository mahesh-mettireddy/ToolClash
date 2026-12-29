---
name: ui-motion-and-accessibility
description: Design hierarchy, evidence-driven motion, responsive layout, and CSP accessibility rules for ToolClash.
---

# UI, Motion & Accessibility (Pattern-Applied)

Upstream skill packs (`frontend-design`, `Impeccable`, `frontend-ui-engineering`, `emil-design-eng`, `web-design-guidelines`, `Playwright`) were **NOT installed** in this environment; their principles were applied directly to `web/`, `static/`, and `shop/web/`.

## Rules Enforced

1. **Five-Second Comprehension & Strict `:root` Design Tokens (`web/styles.css`, `shop/web/styles.css`)**:
   - Neutral Apple-HIG developer surface (`#f5f5f7` `--bg`, `#ffffff` `--surface`, `#1d1d1f` `--ink`, `#0071e3` `--primary`) paired with a Dark Obsidian causal packet stage (`#0b1120`–`#111827`) and **zero** hardcoded hex/`rgba()` literals outside `:root` across `3,395+` CSS lines.
   - Strict 5-step typographic scale (`12px` / `13px` / `14px` / `18px` / `24px`), 4 standard weights (`400`/`500`/`600`/`700`), 4px spatial grid (`--space-1`..`--space-8`), `tabular-nums`, and Telugu/Devanagari fallbacks.
   - Always-visible `✓ JSON Schema: VALID` checkpoint (`#pg-schema-gate`) on 100% of Playground runs plus a 4-column Contract Wiring Switchboard (`Auto-align v2 to fix`) and progressive `<details>` drawers with rotating `▾` chevrons.
2. **Evidence-Driven Causal Motion**:
   - `viewBox="0 0 620 104"` `pathLength="100"` dual-conduit SVG stage firing `760ms` directional packet comets on load and replay, plus a spring-snapped `SIMULATED · PINNED` barrier halting the candidate comet with zero network calls.
   - BazaarAI 4-node live execution pipeline (`Shopper Prompt -> AI Caller V1 -> JSON Valid ✓ -> Handler V2 Canary`), 6 custom pure-DOM SVG product illustrations, optimistic chat + typing indicator + `AbortController` Cancel buttons, and `cartDangerShake` feedback on unintended `V2` writes.
   - Full `@media (prefers-reduced-motion: reduce)` overrides on **both** `web/styles.css` and `shop/web/styles.css`.
3. **Strict Live vs. Fixture Separation, Handoff Integrity & Race Safety**:
   - `buildHandoffState(data)` consumes authoritative backend `evaluation` (fallback `"UNVERIFIED"`), keeps `captures: { A: capA, B: null }` (never fabricating `B`), distinguishes `capture_source` strictly, preserves falsy `target_value` (`0`/`false`), and matches tools by `expected_tool || calls[0].name`.
   - `detachLiveCapture()` resets telemetry, clears `pgLastReport`/`traceId`, marks `#pg-status-pill` `STALE`, and disables `#ev-dl-trace-btn`.
   - `shop/web/app.js` uses `AbortController` + monotonic `reqSeq`, `prevVersion` rollback, and button locking; `web/app.js` captures `reqKey` before `await` in Test Suite and guards Manifest Audit with `descRemedSeq`/`retestSeq`/`auditEditVersion`.
4. **Accessibility, Strict CSP & Responsive Layout**:
   - Strict CSP (`script-src 'self'; style-src 'self'`), zero inline scripts/styles, zero `innerHTML`/`new Function`/`eval` sinks. `bundle.py --check` verifies byte-for-byte sync (`6` files), stamps SHA-256 `?v=<sha8>` hashes across `index.html`, `replay.html`, and `shop/web/index.html`, and runs a strict CSP scan over `web/*` and `shop/web/*`.
   - Semantic `<button>` inside Suite table ID cells (no `role="button"` on `<tr>`), `aria-pressed` on segmented/filter groups, `aria-live="polite"` on dynamic outputs (`#audit-output`, `#remed-retest-box`, `#cart-items`), `>=6.47:1` WCAG AA/AAA `.btn-analyze.attention` contrast, proper heading hierarchy (`<h1>` -> `<h2>`), and icon + text status pills (never color alone).
   - Responsive breakpoints handle `1440×900`, `1366×768`, `1280×720`, `768×1024` (header wrap at `max-width: 1120px`; `.shop-header` static below `768px`), `420px` (`2×2` tab bar), `390×844`, and `360×800` (no clipped tabs or version-switcher micro-scrollbars).
