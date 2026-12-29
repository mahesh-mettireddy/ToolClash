---
name: verification-and-council
description: GSD execution discipline, Gravitas verification, Karpathy-inspired minimal changes, Elephant-Goldfish critique, and blind 5-persona LLM Council review.
---

# Verification, GSD & Blind Council Workflow

Applied throughout the ToolClash hardening cycles (including `feat/overnight-release-hardening`).

## Installed vs. Authored Basis
- **Installed skills used:** `gravitas*`, `gsd-*`, `egm-*` critique patterns, and `gemini-api-dev`.
- **Authored workflow summary:** This file documents how those disciplines were combined with Karpathy-inspired minimal surgical diffs and blind multi-agent review.

## Discipline

1. **GSD Phased Execution & Parallel Fix Tracks**:
   - Baseline reproduction first (`16/16` original -> `60/60` pre-council -> Round 1 Council findings -> 3 parallel isolated-worktree tracks: Track A engine, Track B backend/shop reliability, Track C frontend/CSP -> fresh independent Round 2 verifier).
   - Verified totals after Round 1, Round 2, and interactive simulator UI hardening: **`95/95`** Python `unittest` tests (`test_engine_deep.py` 23, `test_reliability.py` 8), **`28/28`** Node JS tests (`tests/replay.test.cjs` 11 + `tests/app.test.cjs` 17), **`3/3`** SMS checks, `bundle.py --check` OK (`6` files synced + `shop/web/index.html` SHA-256 stamp & CSP scan).
2. **Karpathy-Inspired & Gravitas Engineering**:
   - Explicit assumptions and Section 7 hardening log in `docs/ARCHITECTURE_DECISIONS.md`.
   - Keep existing FastAPI + Pydantic v2 + `httpx` + `jsonschema` + Firestore + vanilla HTML/CSS/JS stack; no unnecessary frameworks or speculative abstractions.
   - Every defect is verified with a failing test, minimal fix, and passing rerun.
3. **Elephant–Goldfish Review**:
   - Elephant writes the concise decision table in `docs/ARCHITECTURE_DECISIONS.md`.
   - Blind Goldfish reviewers audit the design and code without seeing builder conclusions.
4. **Blind 5-Persona LLM Council**:
   - Five isolated read-only agents independently challenge:
     1. Principal Engineer & Architect
     2. Gemini & Evaluation Engineer
     3. Senior Frontend & Product Designer
     4. QA, SRE & Cloud Engineer
     5. Skeptical Hackathon Judge & Customer Engineer
   - Substantiated findings are fixed, retested, and independently verified. No invented scores, live runs, or unverified claims.
