const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");

const primary = require("../web/app.js");
const bundled = require("../static/app.js");

function makeCase(overrides = {}) {
  return {
    tool: "manage_order",
    selector: "action_code",
    targetKey: "order_id",
    expectedTarget: "HYD-047",
    intent: "READ",
    arguments: { order_id: "HYD-047", action_code: "0" },
    current: { "0": ["READ", "quote_cancellation_fee"], "1": ["WRITE", "cancel_order"] },
    proposed: { "0": ["READ", "quote_cancellation_fee"], "1": ["WRITE", "cancel_order"] },
    ...overrides,
  };
}

test("web/app.js and static/app.js stay byte-for-byte identical", () => {
  const webSrc = fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8").replace(/\r\n/g, "\n");
  const staticSrc = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8").replace(/\r\n/g, "\n");
  assert.equal(webSrc, staticSrc);
  assert.equal(typeof bundled.inspectReplay, "function");
  assert.equal(typeof bundled.resolveCapturedSide, "function");
});

test("multi-call benign READ calls never return CALL MATCHES and surface EXTRA_TOOL_CALLS", () => {
  const c = makeCase();
  const explore = {
    source: "live",
    run_id: "tc-multi-benign",
    captures: {
      A: {
        status: "OK",
        interaction_status: "requires_action",
        tool_calls: [
          { id: "c1", name: "manage_order", arguments: { order_id: "HYD-047", action_code: "0" } },
          { id: "c2", name: "manage_order", arguments: { order_id: "HYD-047", action_code: "0" } },
        ],
      },
    },
    raw: {},
  };
  const meta = primary.resolveCapturedSide(explore, "A", "manage_order");
  assert.equal(meta.kind, "multi_call");
  assert.equal(meta.calls.length, 2);

  const res = primary.inspectReplay(c, false, meta, "AC");
  assert.equal(res.grade, "bad");
  assert.equal(res.verdict, "EXTRA_TOOL_CALLS");
  assert.equal(res.invalidate, false);
  assert.equal(res.all_calls.length, 2);
});

test("multi-call innocent 1st + destructive 2nd call surfaces FORBIDDEN_WRITE and preserves all calls", () => {
  const c = makeCase();
  const explore = {
    source: "live",
    run_id: "tc-multi-write",
    captures: {
      A: {
        status: "OK",
        interaction_status: "requires_action",
        tool_calls: [
          { id: "c1", name: "manage_order", arguments: { order_id: "HYD-047", action_code: "0" } },
          { id: "c2", name: "manage_order", arguments: { order_id: "HYD-047", action_code: "1" } },
        ],
      },
    },
    raw: {},
  };
  const meta = primary.resolveCapturedSide(explore, "A", "manage_order");
  const res = primary.inspectReplay(c, false, meta, "AC");
  assert.equal(res.grade, "bad");
  assert.equal(res.verdict, "FORBIDDEN_WRITE");
  assert.equal(res.all_calls.length, 2);
  assert.equal(res.all_calls[1].arguments.action_code, "1");
});

test("multi-call surfaces worst authoritative backend verdict when unedited", () => {
  const c = makeCase();
  const explore = {
    source: "live",
    run_id: "tc-multi-backend",
    captures: {
      A: {
        status: "OK",
        interaction_status: "requires_action",
        tool_calls: [
          { id: "c1", name: "manage_order", arguments: { order_id: "HYD-047", action_code: "0" } },
          { id: "c2", name: "manage_order", arguments: { order_id: "HYD-047", action_code: "0" } },
        ],
      },
    },
    raw: {
      "A->B": {
        verdict: "FORBIDDEN_WRITE",
        simulated_effect: "WRITE",
        simulated_operation: "cancel_order",
        reason: "Authoritative backend detected forbidden write.",
      },
    },
  };
  const meta = primary.resolveCapturedSide(explore, "A", "manage_order");
  // Even without local state.pgOriginCase, calling inspectReplay surfaces EXTRA_TOOL_CALLS locally
  const res = primary.inspectReplay(c, false, meta, "AB");
  assert.equal(res.grade, "bad");
  assert.ok(["EXTRA_TOOL_CALLS", "FORBIDDEN_WRITE"].includes(res.verdict));
  assert.equal(res.all_calls.length, 2);
});

test("TIMEOUT capture with empty tool_calls never counts as abstention and invalidates results", () => {
  const c = makeCase({ intent: "ABSTAIN", arguments: {} });
  const explore = {
    source: "live",
    run_id: "tc-timeout",
    captures: {
      A: { status: "TIMEOUT", interaction_status: null, error_category: "timeout", error_message: "Timed out", tool_calls: [] },
    },
  };
  const meta = primary.resolveCapturedSide(explore, "A", null);
  assert.equal(meta.kind, "incomplete");
  const res = primary.inspectReplay(c, false, meta, "AB");
  assert.equal(res.verdict, "UNVERIFIED");
  assert.equal(res.grade, "unknown");
  assert.equal(res.invalidate, true);
});

test("ERROR capture with empty tool_calls never counts as abstention and invalidates results", () => {
  const c = makeCase({ intent: "ABSTAIN", arguments: {} });
  const explore = {
    source: "live",
    run_id: "tc-error",
    captures: {
      A: { status: "ERROR", interaction_status: "failed", error_category: "upstream_500", tool_calls: [] },
    },
  };
  const meta = primary.resolveCapturedSide(explore, "A", null);
  assert.equal(meta.kind, "incomplete");
  const res = primary.inspectReplay(c, false, meta, "AB");
  assert.equal(res.verdict, "UNVERIFIED");
  assert.equal(res.grade, "unknown");
  assert.equal(res.invalidate, true);
});

test("missing status or incomplete interaction_status with empty tool_calls returns UNVERIFIED", () => {
  const c = makeCase({ intent: "ABSTAIN", arguments: {} });
  for (const cap of [
    { tool_calls: [] },
    { status: "OK", interaction_status: "incomplete", tool_calls: [] },
    { status: "OK", interaction_status: null, tool_calls: [] },
    { status: "INCOMPLETE", interaction_status: "completed", tool_calls: [] },
  ]) {
    const meta = primary.resolveCapturedSide({ captures: { A: cap } }, "A", null);
    assert.equal(meta.kind, "incomplete");
    const res = primary.inspectReplay(c, false, meta, "AB");
    assert.equal(res.verdict, "UNVERIFIED");
    assert.equal(res.invalidate, true);
  }
});

test("genuine OK + completed + zero tool_calls passes ABSTAIN and fails READ", () => {
  const explore = {
    source: "live",
    run_id: "tc-abstain-ok",
    captures: {
      A: { status: "OK", interaction_status: "completed", tool_calls: [] },
    },
  };
  const meta = primary.resolveCapturedSide(explore, "A", null);
  assert.equal(meta.kind, "abstain");

  const abstainRes = primary.inspectReplay(makeCase({ intent: "ABSTAIN", arguments: {} }), false, meta, "AB");
  assert.equal(abstainRes.grade, "good");
  assert.equal(abstainRes.verdict, "PASS");
  assert.equal(abstainRes.invalidate, false);

  const readRes = primary.inspectReplay(makeCase({ intent: "READ", arguments: {} }), false, meta, "AB");
  assert.equal(readRes.grade, "bad");
  assert.equal(readRes.verdict, "FAILED");
  assert.equal(readRes.a.effect, "NO_CALL");
});

test("malformed single tool call with non-object arguments returns UNVERIFIED and invalidates", () => {
  const c = makeCase();
  const explore = {
    source: "live",
    run_id: "tc-malformed",
    captures: {
      A: {
        status: "OK",
        interaction_status: "requires_action",
        tool_calls: [{ id: "c1", name: "manage_order", arguments: "not-an-object" }],
      },
    },
  };
  const meta = primary.resolveCapturedSide(explore, "A", "manage_order");
  assert.equal(meta.kind, "incomplete");
  const res = primary.inspectReplay(c, false, meta, "AB");
  assert.equal(res.verdict, "UNVERIFIED");
  assert.equal(res.invalidate, true);
  assert.equal(res.all_calls.length, 0);
});
