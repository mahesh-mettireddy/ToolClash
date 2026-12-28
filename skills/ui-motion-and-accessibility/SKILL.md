---
name: ui-motion-and-accessibility
description: Design hierarchy, evidence-driven motion, responsive layout, and CSP accessibility rules for ToolClash.
---

# UI, Motion & Accessibility (Pattern-Applied)

Upstream skill packs (`frontend-design`, `Impeccable`, `frontend-ui-engineering`, `emil-design-eng`, `web-design-guidelines`, `Playwright`) were **NOT installed** in this environment; their principles were applied directly to `web/`, `static/`, and `shop/web/`.

## Rules Enforced

1. **Five-Second Comprehension & Actual Design Tokens (`web/styles.css`)**:
   - Cool neutral developer-workbench surface: `#f6f7f9` canvas (`--bg`), `#ffffff` cards (`--surface`), `#dce2ea` borders (`--border`), `#141c2b` ink (`--ink`), `#234eda` primary CTA (`--primary`, hover `#1a3fb8`), semantic pass/hold/warn pills (`#0f6848` / `#9f221b` / `#8a520b`).
   - `14.5px` body copy (`Inter` stack), monospace (`JetBrains Mono` stack) restricted to payloads, IDs, code blocks, and telemetry.
   - Handoff cards display a **Captured Handoff Context** + 3-line **Why Schema Validation Missed This** strip (`Draft 2020-12 Schema`, `tool_choice: validated`, `x_effect_contract -> Decision`).
2. **Evidence-Driven Motion**:
   - `180ms` (`--dur: 180ms`) reversible `Simulate version pinning` transition dimming mixed routes behind a `PIN GUARD` barrier with zero network calls.
   - Subtle `cartPulse` (`~220ms`) feedback on BazaarAI cart changes; zero continuous glows, particles, fake progress timers, or decorative dashboards.
   - Full `@media (prefers-reduced-motion: reduce)` overrides on **both** `web/styles.css` and `shop/web/styles.css`.
3. **Strict Live vs. Fixture Separation, Handoff Integrity & Race Safety**:
   - `buildHandoffState(data)` consumes authoritative backend `evaluation` (fallback `"UNVERIFIED"`), keeps `captures: { A: capA, B: null }` (never fabricating `B`), distinguishes `capture_source` strictly, preserves falsy `target_value` (`0`/`false`), and matches tools by `expected_tool || calls[0].name`.
   - `detachLiveCapture()` resets telemetry, clears `pgLastReport`/`traceId`, marks `#pg-status-pill` `STALE`, and disables `#ev-dl-trace-btn`.
   - `shop/web/app.js` uses `AbortController` + monotonic `reqSeq`, `prevVersion` rollback, and button locking; `web/app.js` captures `reqKey` before `await` in Test Suite and guards Manifest Audit with `descRemedSeq`/`retestSeq`/`auditEditVersion`.
4. **Accessibility, Strict CSP & Responsive Layout**:
   - Strict CSP (`script-src 'self'; style-src 'self'`), zero inline scripts/styles, zero `innerHTML`/`new Function`/`eval` sinks. `bundle.py --check` verifies byte-for-byte sync (`6` files), cache-busts `replay.html`, and runs a read-only CSP scan over `shop/web/*`.
   - Semantic `<button>` inside Suite table ID cells (no `role="button"` on `<tr>`), `aria-pressed` on segmented/filter groups, `aria-live="polite"` on dynamic outputs (`#audit-output`, `#remed-retest-box`, `#cart-items`), proper heading hierarchy (`<h1>` -> `<h2>`), and icon + text status pills (never color alone).
   - Responsive breakpoints handle `1440×900`, `1366×768`, `1280×720`, `768×1024` (header wrap raised to `max-width: 1120px`; `.shop-header` static below `768px`), `390×844`, and `360×800` (no clipped tabs or version-switcher micro-scrollbars).
