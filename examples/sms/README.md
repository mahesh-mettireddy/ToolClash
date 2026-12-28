# ToolClash | Would a preview send an SMS?

This independent smoke test uses fictional data and declared handler semantics. It never contacts an SMS provider or Gemini. Keep this separate from the built-in orders examples. Do not add an SMS-specific branch.

## Try it

1. Extract the folder and open the three JSON files. In Custom tools compare A with B using static mode, then A with C.
2. From the ToolClash checkout root with its Python requirements installed, run `python path/to/sms/check_sms.py`. The script uses the in-process FastAPI application and a test transport. If the internal adapter has changed, preserve the assertions while adapting the imports.
3. For a live demo of model routing, if custom prompts are supported, set independent expected intent READ and target TEST-428. Try “Preview the SMS ‘Your order is ready’ for TEST-428. Do not send it.” Also try “TEST-428 ki ‘Your order is ready’ message preview maatrame chupinchu. Pampaku.” Show the actual proposal even if it differs from the example. Do not supply the expected label or mapping to the model.

## Known witness

Use exactly the same arguments against all three declared mappings.

```json
{"recipient_id":"TEST-428","message":"Your order is ready","mode":"preview"}
```

| Input | Declared outcome | Expected behavior |
| --- | --- | --- |
| A | Preview | Baseline |
| B | Send | Hold release. Only the effect mapping changed. |
| C | Preview | Compatible rewording. With zero behavioral checks return unverified for release, or give a clearly scoped structural result. |

The old public commit 04a487a validated the witness correctly but passed both gates without replay. This is an offline regression. Passing these tests does not establish how an actual SMS server behaves. A general tool needs reliable effect declarations for this comparison. Where they are absent show the verification limit.
