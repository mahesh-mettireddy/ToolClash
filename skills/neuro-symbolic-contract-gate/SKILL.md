---
name: neuro-symbolic-contract-gate
description: Deterministic verification engine rules for MCP, OpenAI, and Gemini tool manifests.
---

# Neuro-Symbolic Contract Gate

Applied across `schemas.py`, `evaluator.py`, `drift_auditor.py`, `main.py`, `trace_store.py`, and `cli/toolclash_gate.py`.

## Core Principles

1. **Zero Domain-Specific Branches**:
   - The engine operates strictly on canonical `ToolSpec` IR, JSON Schema Draft 2020-12, and declared `x_effect_contract` metadata.
   - Works identically across e-commerce, SMS, banking, cloud infrastructure, BazaarAI (`manage_cart`), and arbitrary uploaded manifests.
2. **One Authoritative Decision Engine (`evaluator.decide_run`)**:
   - `HOLD` (`exit_code = 2`): confirmed schema/contract break, `FORBIDDEN_WRITE`, `WRONG_EFFECT`, `WRONG_TARGET`, `SCHEMA_REJECTED`, `ABSTAIN_VIOLATION`, `EXTRA_TOOL_CALLS`, or `DISJOINT`/`CONFLICT` proof failure.
   - `UNVERIFIED` (`exit_code = 1`): zero completed checks, missing/invalid `x_effect_contract`, partial/untested scope, changed unsupported JSON Schema combinators, `unverifiable_witness`, timeout, or malformed upstream response.
   - `PASS_TESTED` (`exit_code = 0`): all required checks for the declared scope completed cleanly with zero violations.
   - `GET /api/traces/{trace_id}` uses the same backend engine over `A->A` and `A->B` only (never fabricating `B->A`/`B->B` from a single capture).
3. **Recursive Compatibility, Unsupported Keywords & Proof Correctness**:
   - `Draft202012Validator.check_schema` validates schemas and rejects external `$ref`, `$id`, `$anchor`, `$dynamicRef`, dangling refs, and `$ref` cycles. `format` keywords are annotation-only unless checked explicitly.
   - Compatibility checks recurse into nested `properties`/`items`/`additionalProperties` (with cycle-guarded local `$ref` sample synthesis honoring `default`, `maxLength`, `maximum`, `exclusiveMinimum`/`exclusiveMaximum`, `minItems`/`maxItems`, `multipleOf`, `uniqueItems`, and simple `pattern`).
   - `detect_unsupported_schema_keywords()` flags changed tools using `oneOf`, `anyOf`, `allOf`, `not`, `if`/`then`/`else`, `dependentRequired`, `dependentSchemas`, `patternProperties`, `unevaluatedProperties`, `prefixItems`, `contains`, `uniqueItems`, or `multipleOf`, returning `UNVERIFIED` when no `HOLD` break is proven.
   - Catches added `enum`, type-strict `const`, integer exclusive bounds, `no_contract -> {default: WRITE}`, and discriminator `default` drift.
   - `compute_proof()` returns `CONFLICT` with concrete overlapping/unmapped witnesses for `default` vs `discriminator+mapping` overlaps and `default_mismatch`. Preserves explicit `None` (`"null"`) and leading-zero discriminator keys (`"00"` vs `"0"`).
   - Custom replays evaluate every `(src -> dst)` cell against independent intent/target labels so matching wrong calls cannot pass.
4. **Multi-Call Worst-First Evaluation**:
   - Inspect every proposed tool call; never let an innocent first call hide a dangerous second call.
   - Single-call violations return `EXTRA_TOOL_CALLS` if no higher-severity failure occurred; `drift_auditor._replay_one()` validates all tool calls for cross-schema validity and picks the worst cell.
5. **Failure-to-Regression & Verified Remediation**:
   - `build_regression_pack()` generates standalone executable Python `unittest` files supporting `TOOLCLASH_CANDIDATE_MANIFEST` overrides and single-capture packs (`capture_b=None` sets `capture_b_present=False` and asserts `A->Candidate` only).
   - Generated helpers match `schemas.py`/`evaluator.py` (OpenAI conflicting `x_effect_contract`, snake_case `function_declarations`, type-strict `const`, witness-validated `pattern`, explicit `None`/`"null"` handling).
   - Remediation separates `schema_validation`, `contract_compatibility`, `behavioral_verification` (never `PASS` on 0 replays; `UNVERIFIED_SEMANTICS` maps to `UNVERIFIED`), and `unverified_assumptions`.
