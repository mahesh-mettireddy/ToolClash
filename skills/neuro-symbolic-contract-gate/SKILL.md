---
name: neuro-symbolic-contract-gate
description: Deterministic verification engine rules for MCP, OpenAI, and Gemini tool manifests.
---

# Neuro-Symbolic Contract Gate

Applied across `schemas.py`, `evaluator.py`, `drift_auditor.py`, `main.py`, and `cli/toolclash_gate.py`.

## Core Principles

1. **Zero Domain-Specific Branches**:
   - The engine operates strictly on canonical `ToolSpec` IR, JSON Schema Draft 2020-12, and declared `x_effect_contract` metadata.
   - Works identically across e-commerce, SMS, banking, cloud infrastructure, and arbitrary uploaded manifests.
2. **One Authoritative Decision Engine (`evaluator.decide_run`)**:
   - `HOLD` (`exit_code = 2`): confirmed schema/contract break, `FORBIDDEN_WRITE`, `WRONG_EFFECT`, `WRONG_TARGET`, `SCHEMA_REJECTED`, `ABSTAIN_VIOLATION`, `EXTRA_TOOL_CALLS`, or `DISJOINT` proof.
   - `UNVERIFIED` (`exit_code = 1`): zero completed checks, missing/invalid `x_effect_contract`, partial/untested scope, timeout, or malformed upstream response.
   - `PASS_TESTED` (`exit_code = 0`): all required checks for the declared scope completed cleanly with zero violations.
3. **Never Trust Schema Alone — Never Trust Agreement Alone**:
   - `Draft202012Validator.check_schema` validates schemas and rejects external `$ref`, `$id`, `$anchor`, `$dynamicRef`, dangling refs, and `$ref` cycles.
   - Compatibility checks prove removed tools, new required fields, tightened `additionalProperties`, removed closed-schema props, narrowed enums, incompatible type changes (e.g. `number -> integer` with `1.5`), and `x_effect_contract` changes.
   - Custom replays evaluate every `(src -> dst)` cell against independent intent/target labels so matching wrong calls cannot pass.
4. **Multi-Call Worst-First Evaluation**:
   - Inspect every proposed tool call; never let an innocent first call hide a dangerous second call.
   - Single-call violations return `EXTRA_TOOL_CALLS` if no higher-severity failure occurred.
5. **Failure-to-Regression & Verified Remediation**:
   - Generate standalone executable Python `unittest` files supporting `TOOLCLASH_CANDIDATE_MANIFEST` overrides so failures are proven reproducible (fail on incompatible candidate, pass on compatible candidate).
   - Remediation separates `schema_validation`, `contract_compatibility`, `behavioral_verification`, and `unverified_assumptions`, preserving original failure evidence side by side.
