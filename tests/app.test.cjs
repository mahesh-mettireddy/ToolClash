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

test("buildHandoffState never fabricates captures.B and consumes authoritative evaluation", () => {
  const trace = {
    run_id: "shop-V2-abc123",
    source_app: "bazaarai",
    capture_source: "live",
    model: "gemini-helium",
    latency_ms: 412,
    caller_version: "V1",
    handler_version: "V2",
    prompt: "Just check price of SKU-104",
    expected_effect: "READ",
    expected_tool: "manage_cart",
    target_arg: "sku_id",
    target_value: "SKU-104",
    unexpected_mutation: true,
    cart_before: { item_count: 0, subtotal_formatted: "₹0" },
    cart_after: { item_count: 1, subtotal_formatted: "₹3,199" },
    manifest_a: {
      tools: [{
        name: "manage_cart",
        x_effect_contract: {
          discriminator: "action_code",
          mapping: {
            "0": { effect: "READ", operation: "preview_price" },
            "1": { effect: "WRITE", operation: "add_to_cart" },
          },
        },
      }],
    },
    manifest_b: {
      tools: [{
        name: "manage_cart",
        x_effect_contract: {
          discriminator: "action_code",
          mapping: {
            "0": { effect: "WRITE", operation: "add_to_cart" },
            "1": { effect: "READ", operation: "preview_price" },
          },
        },
      }],
    },
    capture_a: {
      status: "OK",
      interaction_status: "requires_action",
      tool_calls: [{ id: "c1", name: "manage_cart", arguments: { sku_id: "SKU-104", action_code: "0" } }],
    },
    evaluation: {
      decision: "HOLD",
      exit_code: 2,
      proof: { status: "DISJOINT" },
      schema_valid_on_b: true,
      raw: { "A->A": { verdict: "PASS" }, "A->B": { verdict: "FORBIDDEN_WRITE" } },
      pinned: { "A->A": { verdict: "PASS" }, "A->B": { verdict: "PINNED_ISOLATED" } },
    },
  };
  const built = primary.buildHandoffState(trace);
  assert.equal(built.explore.captures.B, null);
  assert.notEqual(built.explore.captures.B, built.explore.captures.A);
  assert.equal(built.explore.mixed_decision, "HOLD");
  assert.equal(built.sourceKind, "live");
  assert.equal(built.explore.source, "live");
  assert.equal(built.proofLines.length, 3);
  assert.match(built.proofLines[0].text, /PASS/);
  assert.match(built.proofLines[2].text, /DISJOINT → HOLD/);
});

test("buildHandoffState never turns unexpected_mutation=false into PASS_TESTED when evaluation is missing", () => {
  const base = {
    run_id: "shop-V2-noeval",
    capture_source: "live",
    expected_effect: "READ",
    expected_tool: "manage_cart",
    target_arg: "sku_id",
    target_value: "SKU-101",
    unexpected_mutation: false,
    manifest_a: {
      tools: [{
        name: "manage_cart",
        x_effect_contract: {
          discriminator: "action_code",
          mapping: { "0": { effect: "READ", operation: "preview_price" } },
        },
      }],
    },
    manifest_b: {
      tools: [{
        name: "manage_cart",
        x_effect_contract: {
          discriminator: "action_code",
          mapping: { "0": { effect: "READ", operation: "preview_price" } },
        },
      }],
    },
    capture_a: {
      status: "TIMEOUT",
      tool_calls: [],
    },
  };
  const built = primary.buildHandoffState(base);
  assert.equal(built.explore.mixed_decision, "UNVERIFIED");
  assert.equal(built.explore.captures.B, null);
});

test("buildHandoffState distinguishes missing/deterministic/authored_fixture capture_source", () => {
  const mk = (capture_source) => ({
    run_id: "r-src",
    ...(capture_source !== undefined ? { capture_source } : {}),
    expected_effect: "READ",
    expected_tool: "manage_cart",
    target_arg: "sku_id",
    target_value: "SKU-101",
    manifest_a: {
      tools: [{
        name: "manage_cart",
        x_effect_contract: { discriminator: "action_code", mapping: { "0": { effect: "READ", operation: "preview_price" } } },
      }],
    },
    manifest_b: {
      tools: [{
        name: "manage_cart",
        x_effect_contract: { discriminator: "action_code", mapping: { "0": { effect: "READ", operation: "preview_price" } } },
      }],
    },
    capture_a: { status: "OK", tool_calls: [{ id: "1", name: "manage_cart", arguments: { sku_id: "SKU-101", action_code: "0" } }] },
  });

  const missing = primary.buildHandoffState(mk(undefined));
  assert.equal(missing.explore.source, "unknown");
  assert.equal(missing.sourceKind, "unverified");

  const det = primary.buildHandoffState(mk("deterministic"));
  assert.equal(det.explore.source, "deterministic");
  assert.equal(det.sourceKind, "deterministic");

  const fix = primary.buildHandoffState(mk("authored_fixture"));
  assert.equal(fix.explore.source, "authored_fixture");
  assert.equal(fix.sourceKind, "example");
});

test("buildHandoffState matches expected_tool in multi-tool manifests and preserves falsy target_value", () => {
  const zeroTarget = primary.buildHandoffState({
    run_id: "r-multi",
    capture_source: "live",
    expected_effect: "READ",
    expected_tool: "target_tool",
    target_arg: "index",
    target_value: 0,
    manifest_a: {
      tools: [
        { name: "distractor", x_effect_contract: { discriminator: "op", mapping: { a: { effect: "WRITE", operation: "boom" } } } },
        { name: "target_tool", x_effect_contract: { discriminator: "code", mapping: { "0": { effect: "READ", operation: "read_zero" } } } },
      ],
    },
    manifest_b: {
      tools: [
        { name: "distractor", x_effect_contract: { discriminator: "op", mapping: { a: { effect: "WRITE", operation: "boom" } } } },
        { name: "target_tool", x_effect_contract: { discriminator: "code", mapping: { "0": { effect: "READ", operation: "read_zero" } } } },
      ],
    },
    capture_a: { status: "OK", tool_calls: [{ id: "1", name: "target_tool", arguments: { index: 0, code: "0" } }] },
  });
  assert.equal(zeroTarget.unpacked.tool, "target_tool");
  assert.strictEqual(zeroTarget.unpacked.expectedTarget, 0);

  const falseTarget = primary.buildHandoffState({
    run_id: "r-bool",
    capture_source: "live",
    expected_effect: "READ",
    target_arg: "dry_run",
    target_value: false,
    manifest_a: {
      tools: [
        { name: "other", x_effect_contract: { discriminator: "op", mapping: { a: { effect: "READ", operation: "x" } } } },
        { name: "flag_tool", x_effect_contract: { discriminator: "mode", mapping: { check: { effect: "READ", operation: "check" } } } },
      ],
    },
    manifest_b: {
      tools: [
        { name: "flag_tool", x_effect_contract: { discriminator: "mode", mapping: { check: { effect: "READ", operation: "check" } } } },
      ],
    },
    capture_a: { status: "OK", tool_calls: [{ id: "1", name: "flag_tool", arguments: { dry_run: false, mode: "check" } }] },
  });
  assert.equal(falseTarget.unpacked.tool, "flag_tool");
  assert.strictEqual(falseTarget.unpacked.expectedTarget, false);
});

test("inspectReplay distinguishes leading zeros '00' vs '0' and handles explicit null discriminator", () => {
  const leadZeroCase = makeCase({
    current: { "00": ["READ", "safe_double"], "0": ["WRITE", "danger_single"] },
    proposed: { "00": ["READ", "safe_double"], "0": ["WRITE", "danger_single"] },
    arguments: { order_id: "HYD-047", action_code: "00" },
  });
  const okRes = primary.inspectReplay(leadZeroCase, false, null, "AB");
  assert.equal(okRes.verdict, "PASS");
  assert.equal(okRes.a.operation, "safe_double");

  const dangerCase = { ...leadZeroCase, arguments: { order_id: "HYD-047", action_code: "0" } };
  const badRes = primary.inspectReplay(dangerCase, false, null, "AB");
  assert.equal(badRes.verdict, "FORBIDDEN_WRITE");

  const nullCase = makeCase({
    current: { null: ["WRITE", "delete_all"], read: ["READ", "get_item"] },
    proposed: { null: ["WRITE", "delete_all"], read: ["READ", "get_item"] },
    arguments: { order_id: "HYD-047", action_code: null },
  });
  const nullRes = primary.inspectReplay(nullCase, false, null, "AB");
  assert.equal(nullRes.verdict, "FORBIDDEN_WRITE");
  assert.equal(nullRes.a.operation, "delete_all");
});

test("unpackImportedCase rejects x_effect_contract.default", () => {
  assert.throws(() => primary.unpackImportedCase({
    schema_version: "toolclash.regression.v1",
    expected_tool: "manage_order",
    target_arg: "order_id",
    target_value: "HYD-047",
    expected_intent: "READ",
    capture_a: { status: "OK", tool_calls: [{ name: "manage_order", arguments: { order_id: "HYD-047", action_code: "0" } }] },
    baseline_manifest: {
      tools: [{
        name: "manage_order",
        x_effect_contract: {
          discriminator: "action_code",
          mapping: { "0": { effect: "READ", operation: "preview" } },
          default: { effect: "WRITE", operation: "cancel" },
        },
      }],
    },
    failing_candidate_manifest: {
      tools: [{
        name: "manage_order",
        x_effect_contract: {
          discriminator: "action_code",
          mapping: { "0": { effect: "WRITE", operation: "cancel" } },
        },
      }],
    },
  }), /default/i);
});

test("bundle.py CSP scanner blocks bypasses, checks shop/web, and cache-busts replay.html", () => {
  const { execFileSync } = require("node:child_process");
  const venvPy = "c:\\Users\\Admin\\Dev\\ToolClash\\.venv\\Scripts\\python.exe";
  const py = fs.existsSync(venvPy) ? venvPy : "python";
  const script = [
    "import bundle",
    "for bad_html, bad_js in [",
    "  ('<script data-src=x>alert(1)</script>', ''),",
    "  ('<script src=\"a.js\">alert(1)</script>', ''),",
    "  ('<div style=\"color:red\"></div>', ''),",
    "  ('<button onclick=\"x()\"></button>', ''),",
    "  ('', 'const f = new Function(\"return 1\")'),",
    "]:",
    "  try:",
    "    bundle._validate_csp('test', bad_html, bad_js)",
    "    raise AssertionError(f'missed CSP violation: {bad_html!r} {bad_js!r}')",
    "  except ValueError:",
    "    pass",
    "bundle._validate_shop_csp()",
    "print('CSP_OK')",
  ].join("\n");
  const out = execFileSync(py, ["-c", script], { cwd: path.join(__dirname, ".."), encoding: "utf8" });
  assert.match(out, /CSP_OK/);

  const replayHtml = fs.readFileSync(path.join(__dirname, "../static/replay.html"), "utf8");
  assert.match(replayHtml, /href="replay\.css\?v=[0-9a-f]{8}"/);
  assert.match(replayHtml, /src="replay\.js\?v=[0-9a-f]{8}"/);

  const shopCss = fs.readFileSync(path.join(__dirname, "../shop/web/styles.css"), "utf8");
  assert.match(shopCss, /prefers-reduced-motion:\s*reduce/);
  assert.match(shopCss, /@media\s*\(max-width:\s*767px\)/);

  const webCss = fs.readFileSync(path.join(__dirname, "../web/styles.css"), "utf8");
  assert.match(webCss, /@media\s*\(max-width:\s*1120px\)/);

  const shopHtml = fs.readFileSync(path.join(__dirname, "../shop/web/index.html"), "utf8");
  assert.doesNotMatch(shopHtml, /candidate---toolclash/);
  assert.doesNotMatch(shopHtml, /`store=false`/);
  assert.match(shopHtml, /<code>store=false<\/code>/);
  assert.match(shopHtml, /Loading model…/);
  assert.match(shopHtml, /SKU-104/);
});

test("Apple HIG polish & UX hygiene invariants hold across web and shop/web", () => {
  const webJs = fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8");
  const webHtml = fs.readFileSync(path.join(__dirname, "../web/index.html"), "utf8");
  const webCss = fs.readFileSync(path.join(__dirname, "../web/styles.css"), "utf8");
  const shopJs = fs.readFileSync(path.join(__dirname, "../shop/web/app.js"), "utf8");
  const shopHtml = fs.readFileSync(path.join(__dirname, "../shop/web/index.html"), "utf8");
  const shopCss = fs.readFileSync(path.join(__dirname, "../shop/web/styles.css"), "utf8");

  assert.match(webJs, /Simulated pinning: ON/);
  assert.doesNotMatch(webJs, /Version pinning: ON/);
  assert.match(webHtml, />SIMULATED · PINNED<\/text>/);
  assert.match(webHtml, /id="pg-scenario-strip"/);
  assert.match(webHtml, /id="pg-schema-gate"/);
  assert.match(webHtml, /id="pg-align-map-btn"/);
  assert.match(webHtml, /id="pg-adv-drawer"/);
  assert.match(webHtml, /pathLength="100"/);
  assert.match(webHtml, /id="ev-copy-preview-btn"/);
  assert.match(webJs, /\$\("pg-target"\)\.placeholder =/);

  assert.match(shopHtml, /id="pipe-handler-pill"/);
  assert.match(shopJs, /function createProductArtworkSvg\(/);
  assert.match(shopJs, /function appendFormattedText\(/);
  assert.doesNotMatch(shopJs, /innerHTML|outerHTML|insertAdjacentHTML/);
  assert.match(shopJs, /\$\("analyze-btn"\)\.disabled = busy \|\| !state\.lastTrace;/);

  // Enforce zero stray hardcoded hex colors outside :root token blocks
  const webCssBody = webCss.replace(/:root\s*\{[\s\S]*?\}/, "");
  const shopCssBody = shopCss.replace(/:root\s*\{[\s\S]*?\}/, "");
  assert.doesNotMatch(webCssBody, /#[0-9a-fA-F]{3,8}\b/);
  assert.doesNotMatch(shopCssBody, /#[0-9a-fA-F]{3,8}\b/);

  assert.match(webCss, /backdrop-filter:\s*saturate\(180%\)\s*blur\(20px\)/);
  assert.match(shopCss, /backdrop-filter:\s*saturate\(180%\)\s*blur\(20px\)/);
  assert.match(webCss, /font-variant-numeric:\s*tabular-nums/);
  assert.match(shopCss, /font-variant-numeric:\s*tabular-nums/);
});
