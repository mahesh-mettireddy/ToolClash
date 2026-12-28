# Skills & Engineering Methodologies Used to Build ToolClash

This directory documents the skills, standards, and review workflows applied while engineering, hardening, and verifying **ToolClash**.

## Provenance Matrix (Installed vs. Pattern-Applied)

To keep provenance strictly honest, we distinguish between skills actually installed and executed in this Antigravity environment versus upstream public reference guidelines whose principles were applied directly.

| Folder / Skill | Status in Environment | Role in ToolClash |
| --- | --- | --- |
| [`gemini-api-dev/`](./gemini-api-dev/SKILL.md) | **Installed Plugin** (`gemini-api`); local rules summary in folder | Gemini Interactions API v1 (`v1/interactions`, default model `gemini-helium`), `store=False`, `thinking_level`, `tool_choice` (`auto`/`any`/`validated`), and strict `status`/`steps` response parsing |
| [`neuro-symbolic-contract-gate/`](./neuro-symbolic-contract-gate/SKILL.md) | **Project Skill (Authored)** | Single authoritative decision engine (`HOLD=2` / `UNVERIFIED=1` / `PASS_TESTED=0`), Draft 2020-12 compatibility proofs, normalized `x_effect_contract`, multi-call worst-first evaluation, and failure-to-regression code generation |
| [`ui-motion-and-accessibility/`](./ui-motion-and-accessibility/SKILL.md) | **Pattern-Applied** (upstream UI packs not installed locally) | Incorporates hierarchy, responsive states, motion restraint, and accessibility auditing inspired by `frontend-design`, `frontend-ui-engineering`, `emil-design-eng`, and `web-design-guidelines` |
| [`verification-and-council/`](./verification-and-council/SKILL.md) | **Project Skill (Authored) + Installed Subagents** | GSD phased execution, Karpathy-inspired minimal surgical diffs, Elephant–Goldfish blind design critique (`egm-design`), and 5-persona blind LLM Council review |

## Upstream References

- [Gemini API Development Skill](https://github.com/google-gemini/gemini-skills/blob/main/skills/gemini-api-dev/SKILL.md)
- [frontend-design](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md) (principles applied)
- [frontend-ui-engineering](https://github.com/addyosmani/agent-skills/blob/main/skills/frontend-ui-engineering/SKILL.md) (principles applied)
- [emil-design-eng](https://github.com/emilkowalski/skills/blob/main/skills/emil-design-eng/SKILL.md) (principles applied)
- [web-design-guidelines](https://github.com/vercel-labs/agent-skills/blob/main/skills/web-design-guidelines/SKILL.md) (principles applied)
- [GSD Core](https://github.com/open-gsd/gsd-core)
- [Google Elephant–Goldfish Model](https://github.com/google/elephant-goldfish-model)
- [LLM Council](https://github.com/karpathy/llm-council)
- [Karpathy-inspired Guidelines](https://github.com/multica-ai/andrej-karpathy-skills)
