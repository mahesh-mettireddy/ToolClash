---
name: ui-motion-and-accessibility
description: Design hierarchy, evidence-driven motion, responsive layout, and CSP accessibility rules for ToolClash.
---

# UI, Motion & Accessibility (Pattern-Applied)

Upstream skill packs (`frontend-design`, `frontend-ui-engineering`, `emil-design-eng`, `web-design-guidelines`) were not installed in this environment; their principles were applied directly to `web/index.html`, `web/styles.css`, and `web/app.js`.

## Rules Enforced

1. **Five-Second Comprehension**:
   - Warm neutral hairline surface (`#faf9f7` canvas, `#ffffff` cards, `#e6e4dd` borders, `#141413` ink, `#1d4ed8` primary CTA).
   - `15px` body copy, `26px` plain-language consequence headline, monospace restricted to payloads/IDs/metrics.
   - Clearly states *"would execute under the supplied contract"* — never claims a real external tool ran.
2. **Evidence-Driven Motion**:
   - `220ms` SVG path trace when new proposal evidence arrives.
   - `180ms` reversible `Simulate version pinning` transition dimming mixed routes behind a `PIN GUARD` barrier with zero network calls.
   - Zero continuous glows, particles, fake progress timers, or decorative dashboards.
   - Full `@media (prefers-reduced-motion: reduce)` override collapsing animations/transitions to instantaneous updates.
3. **Strict Live vs. Fixture Separation & Race Safety**:
   - Live mode shows `"0 of 16 live cases · Ready to run"` before execution and `"1 of 16 live cases · 15 untested"` after one case.
   - All live results live in `storeKey = "${pair}:${toolChoice}"`; async responses write only to their captured request slot so mid-flight switches never corrupt active views or exports.
   - Exports use server-returned `ExportBundle` objects already in memory (zero extra Gemini calls).
4. **Accessibility & Responsive Layout**:
   - Strict CSP (`script-src 'self'; style-src 'self'`), zero inline scripts/styles, zero `innerHTML` injection.
   - ARIA `tablist` with `ArrowLeft`/`ArrowRight`/`Home`/`End` keyboard roving, `aria-live="polite"` status announcements, semantic icon + text status pills (never color alone).
   - Clean responsive flow at both `1366×768` laptop and `390×844` mobile with zero header overlap.
