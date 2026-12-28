---
name: verification-and-council
description: GSD execution discipline, Karpathy-inspired minimal changes, Elephant-Goldfish critique, and blind 5-persona LLM Council review.
---

# Verification, GSD & Blind Council Workflow

Applied throughout the ToolClash hardening cycle.

## Discipline

1. **GSD Phased Execution**:
   - Baseline reproduction first (`16/16` original passing, `2/10` review passing -> reproduced exact `8` failures before editing).
   - Sliced execution: Contracts (`schemas.py`, `evaluator.py`, `drift_auditor.py`) -> Integration (`gemini_client.py`, `main.py`, `cli/`, CI) -> Extensions (multi-domain, BYO prompt, regression generator, remediation retest) -> Experience (`web/` + `bundle.py`) -> Verification -> Council -> Merge.
2. **Karpathy-Inspired Engineering**:
   - Explicit assumptions in `docs/ARCHITECTURE_DECISIONS.md`.
   - Keep existing FastAPI + Pydantic v2 + httpx + jsonschema + vanilla HTML/CSS/JS stack; no unnecessary frameworks, databases, or speculative abstractions.
   - Every defect is verified with a failing test, minimal fix, and passing rerun.
3. **Elephant–Goldfish Review**:
   - Elephant writes the concise decision table in `docs/ARCHITECTURE_DECISIONS.md`.
   - A fresh blind Goldfish reviewer (`egm-design` subagent) audits the design and code without seeing builder conclusions; all 8 concrete blockers/majors are incorporated.
4. **Blind 5-Persona LLM Council**:
   - Five isolated read-only subagents independently challenge:
     1. Google DeepMind AI Evaluation Engineer
     2. Google Cloud Forward Deployed Engineer
     3. Senior Product Designer & Accessibility Reviewer
     4. Production Reliability & Delivery Engineer
     5. Skeptical Gemini Hackathon Judge
   - Substantiated findings are fixed, retested, and verified with concrete evidence. No invented scores or unrun approvals.
