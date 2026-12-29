# Skills & Engineering Methodologies Used to Build ToolClash

This directory documents the skills, standards, and review workflows applied while engineering, hardening, and verifying **ToolClash**.

## Provenance Matrix (Installed vs. Pattern-Applied)

To keep provenance strictly honest, we distinguish between skills actually installed and executed in this Antigravity environment versus upstream public reference guidelines whose principles were applied directly (NOT installed locally).

| Folder / Skill | Status in Environment | Role in ToolClash |
| --- | --- | --- |
| [`gemini-api-dev/`](./gemini-api-dev/SKILL.md) | **Installed** (`gemini-api-dev` plugin skill); local rules summary in folder | Gemini Interactions API v1 (`v1/interactions`, default model ID `gemini-helium`), `store=False`, `thinking_level`, `tool_choice` (`auto`/`any`/`validated`), bounded 429/5xx retries, pooled `httpx.AsyncClient`, URL-encoded secret redaction, and strict `status`/`steps` parsing |
| [`neuro-symbolic-contract-gate/`](./neuro-symbolic-contract-gate/SKILL.md) | **Project Skill (Authored)** | Single authoritative decision engine (`HOLD=2` / `UNVERIFIED=1` / `PASS_TESTED=0`), recursive Draft 2020-12 compatibility + unsupported-keyword `UNVERIFIED` guard, normalized `x_effect_contract`, single-capture `capture_b=None` regression packs, and authoritative `A->A`/`A->B` trace evaluation |
| [`ui-motion-and-accessibility/`](./ui-motion-and-accessibility/SKILL.md) | **Pattern-Applied** (upstream UI packs NOT installed locally: `frontend-design`, `Impeccable`, `frontend-ui-engineering`, `web-design-guidelines`, `emil-design-eng`, `Playwright`; audited via installed `gsd-ui-review` & `egm-review-loop`) | Incorporates strict `:root` token system (`#f5f5f7`/`#0071e3`/`#1d1d1f`, `0` color leaks, 5-step type scale, 4px grid), Dark Obsidian dual-conduit packet simulator, BazaarAI 4-node live pipeline + 6 SVG product cards, `1120px`/`768px`/`420px`/`360px` responsive states, `prefers-reduced-motion`, WCAG AA/AAA contrast, and strict-CSP hygiene |
| [`verification-and-council/`](./verification-and-council/SKILL.md) | **Project Skill (Authored) + Installed Skills** (`gravitas*`, `gsd-*`, `egm-*` subagents) | GSD phased execution, `gravitas` evidence-backed verification, Karpathy-inspired minimal surgical diffs, Elephant–Goldfish blind design critique (`egm-*`), and 5-persona blind LLM Council review |

## Upstream References

- [Gemini API Development Skill](https://github.com/google-gemini/gemini-skills/blob/main/skills/gemini-api-dev/SKILL.md)
- [frontend-design](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md) (principles applied; not installed locally)
- [Impeccable](https://github.com/pbakaus/impeccable) (principles applied; not installed locally)
- [frontend-ui-engineering](https://github.com/addyosmani/agent-skills/blob/main/skills/frontend-ui-engineering/SKILL.md) (principles applied; not installed locally)
- [emil-design-eng](https://github.com/emilkowalski/skills/blob/main/skills/emil-design-eng/SKILL.md) (principles applied; not installed locally)
- [web-design-guidelines](https://github.com/vercel-labs/agent-skills/blob/main/skills/web-design-guidelines/SKILL.md) (principles applied; not installed locally)
- [Playwright](https://playwright.dev/) (visual verification pattern reference; not installed as an Antigravity skill)
- [GSD Core](https://github.com/open-gsd/gsd-core)
- [Google Elephant–Goldfish Model](https://github.com/google/elephant-goldfish-model)
- [LLM Council](https://github.com/karpathy/llm-council)
- [Karpathy-inspired Guidelines](https://github.com/multica-ai/andrej-karpathy-skills)
