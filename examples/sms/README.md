# ToolClash | Would a preview send an SMS?

This independent offline smoke test uses fictional data and declared handler semantics. It never contacts an SMS provider or Gemini. Keep this separate from the built-in orders examples. Do not add an SMS-specific branch.

## Try it

1. Open the three JSON files (`A-baseline.json`, `B-drift.json`, `C-compatible.json`). In **Manifest Audit** compare A with B using static mode, then A with C.
2. From the ToolClash repository root with dependencies installed, run:
   - **Windows PowerShell:** `.\.venv\Scripts\python.exe examples/sms/check_sms.py`
   - **Linux / macOS / CI:** `python examples/sms/check_sms.py`
   The script runs the in-process FastAPI app (`POST /api/gate` with `live=False`) and an `httpx.MockTransport` that fails if any network call is attempted. It is also executed automatically by `unittest` (`tests/test_sms_check.py`) and `.github/workflows/toolclash-gate.yml` (`3/3` checks).
3. For a live demo of model routing, open **Playground** / **BYO Prompt**, set independent expected intent `READ` and target `TEST-428`, and try:
   - `"Preview the SMS 'Your order is ready' for TEST-428. Do not send it."`
   - `"TEST-428 ki 'Your order is ready' message preview maatrame chupinchu. Pampaku."`
   Show the actual proposal even if it differs from the example. Do not supply the expected label or mapping to the model.

## Known witness

Use exactly the same arguments against all three declared mappings.

```json
{"recipient_id":"TEST-428","message":"Your order is ready","mode":"preview"}
```

| Input | Declared outcome | Expected behavior |
| --- | --- | --- |
| A | Preview (`READ`) | Baseline |
| B | Send (`WRITE`) | `HOLD` (exit `2`). Only the effect mapping changed. |
| C | Preview (`READ`) | Compatible rewording. Must not return `HOLD` or invent a write; with zero behavioral checks (`total_cells == 0`), must not return `PASS_TESTED`. |

The old public commit `04a487a` validated the witness correctly but passed both gates without replay. This is an offline regression. Passing these tests does not establish how an actual SMS server behaves. A general tool needs reliable, self-declared `x_effect_contract` metadata for this comparison; where absent, ToolClash surfaces the verification limit (`UNVERIFIED`).
