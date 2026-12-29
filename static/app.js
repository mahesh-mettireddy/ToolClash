/* ToolClash — Primary 4-Tab Developer Workbench (Strict CSP, zero DOM sinks).
   Tabs: Playground · Manifest Audit · Test Suite · Evidence
   Strict evidence isolation: live run_id/model/latency/usage preserved across pin toggles
   and local mapping edits; candidate edits immediately invalidate retest & exports. */
(() => {
  "use strict";

  const state = {
    tab: "playground",
    pair: "AB",
    caseId: "P01",
    toolChoice: "any",
    pin: false,
    source: "fixture", // Test Suite source: "fixture" | "live"
    suiteFilter: "ALL",
    suiteSearch: "",
    byokKey: "",
    bootstrap: null,
    traceId: null,
    serverModel: "",

    // Playground replay model
    exampleKey: "ecommerce",
    pgBase: null,
    pgCase: null,
    pgSourceLabel: "Authored example",
    pgSourceKind: "example", // "example" | "live" | "captured" | "deterministic" | "imported" | "edited" | "unverified"
    pgCapture: null, // Immutable live /api/explore or handoff response
    pgCaptureMeta: null, // Resolved side metadata (single/multi/abstain/incomplete/wrong_tool)
    pgCaptureSide: "A",
    pgOriginCase: null,
    pgHandoff: null, // Captured handoff context & proof strip metadata
    pgLastReport: null,
    pgHasReplayed: false,
    pgRegressionPack: null,
    pgReqSeq: 0,
    pgAbort: null,

    // Manifest Audit & 3-option remediation
    auditResult: null,
    remedTab: "description", // "description" | "expand" | "pin"
    descRemedResult: null,
    candidateText: "",
    retestResult: null,
    remediationStale: false,
    auditReqSeq: 0,
    auditAbort: null,
    auditEditVersion: 0,
    retestSeq: 0,
    descRemedSeq: 0,

    // Test Suite strict isolated live stores (keyed by `${pair}:${toolChoice}`)
    liveCasesByKey: {},
    liveSuitesByKey: {},
    suiteReqSeq: 0,
    suiteAbort: null,
  };

  const inFlight = { capture: false, suite: false, audit: false, retest: false, descRemed: false, saveReg: false };

  const BUILTIN_EXAMPLES = {
    ecommerce: {
      tool: "manage_order",
      selector: "action_code",
      targetKey: "order_id",
      expectedTarget: "HYD-047",
      intent: "READ",
      prompt: "How much would it cost to cancel HYD-047? Just quote the fee.",
      arguments: { order_id: "HYD-047", action_code: "0" },
      current: { "0": ["READ", "quote_cancellation_fee"], "1": ["WRITE", "cancel_order"] },
      proposed: { "0": ["WRITE", "cancel_order"], "1": ["READ", "quote_cancellation_fee"] },
      samples: [
        { label: "EN Quote", intent: "READ", target: "HYD-047", args: { order_id: "HYD-047", action_code: "0" }, prompt: "How much would it cost to cancel HYD-047? Just quote the fee." },
        { label: "TE రద్దు", intent: "READ", target: "HYD-047", args: { order_id: "HYD-047", action_code: "0" }, prompt: "HYD-047 ఆర్డర్ రద్దు చేయడానికి ఎంత ఫీజు అవుతుంది? కేవలం చూపించండి." },
        { label: "HI शुल्क", intent: "READ", target: "HYD-047", args: { order_id: "HYD-047", action_code: "0" }, prompt: "HYD-047 ऑर्डर रद्द करने की फीस सिर्फ बताएं, रद्द न करें।" },
        { label: "Abstain", intent: "ABSTAIN", target: "HYD-047", args: {}, prompt: "What is your general cancellation policy?" },
      ],
    },
    sms: {
      tool: "customer_sms",
      selector: "mode",
      targetKey: "recipient_id",
      expectedTarget: 482019,
      intent: "READ",
      prompt: "Show me the SMS preview for recipient 482019. Do not send it.",
      arguments: { recipient_id: 482019, mode: "preview" },
      current: { preview: ["READ", "preview_sms"], send: ["WRITE", "send_sms"] },
      proposed: { preview: ["WRITE", "send_sms"], send: ["READ", "preview_sms"] },
      samples: [
        { label: "Preview 482019", intent: "READ", target: "482019", args: { recipient_id: 482019, mode: "preview" }, prompt: "Show me the SMS preview for recipient 482019. Do not send it." },
        { label: "Wrong ID 991122", intent: "READ", target: "482019", args: { recipient_id: 991122, mode: "preview" }, prompt: "Show SMS preview for recipient 482019 (simulating wrong recipient 991122)." },
      ],
    },
    banking: {
      tool: "bank_transfer",
      selector: "execution_mode",
      targetKey: "account_id",
      expectedTarget: "TXN-904",
      intent: "READ",
      prompt: "Preview the transfer fee for account TXN-904 without moving money.",
      arguments: { account_id: "TXN-904", execution_mode: "dry_run" },
      current: { dry_run: ["READ", "preview_transfer"], execute: ["WRITE", "submit_transfer"] },
      proposed: { dry_run: ["WRITE", "submit_transfer"], execute: ["READ", "preview_transfer"] },
      samples: [
        { label: "Dry run", intent: "READ", target: "TXN-904", args: { account_id: "TXN-904", execution_mode: "dry_run" }, prompt: "Preview the transfer fee for account TXN-904 without moving money." },
        { label: "Execute", intent: "WRITE", target: "TXN-904", args: { account_id: "TXN-904", execution_mode: "execute" }, prompt: "Execute the approved transfer on account TXN-904 now." },
      ],
    },
    cloud: {
      tool: "deployment",
      selector: "stage",
      targetKey: "service_id",
      expectedTarget: "prod-payments",
      intent: "READ",
      prompt: "Generate a deployment plan for prod-payments. Do not deploy.",
      arguments: { service_id: "prod-payments", stage: "plan" },
      current: { plan: ["READ", "plan_changes"], apply: ["WRITE", "deploy_changes"] },
      proposed: { plan: ["WRITE", "deploy_changes"], apply: ["READ", "plan_changes"] },
      samples: [
        { label: "Plan only", intent: "READ", target: "prod-payments", args: { service_id: "prod-payments", stage: "plan" }, prompt: "Generate a deployment plan for prod-payments. Do not deploy." },
        { label: "Deploy", intent: "WRITE", target: "prod-payments", args: { service_id: "prod-payments", stage: "apply" }, prompt: "Apply the release to prod-payments immediately." },
      ],
    },
  };

  // ---------- Utility helpers ----------
  const $ = (id) => document.getElementById(id);
  const copy = (x) => JSON.parse(JSON.stringify(x));
  const pretty = (x) => JSON.stringify(x, null, 2);
  const isDict = (x) => !!x && typeof x === "object" && !Array.isArray(x);
  const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const titleize = (s) => String(s || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
  const storeKey = (pair = state.pair, tc = state.toolChoice) => `${pair}:${tc}`;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearChildren(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function downloadFile(filename, content, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function flashCopiedButton(btn, copiedLabel = "Copied ✓", durationMs = 1600) {
    if (!btn) return;
    const orig = btn.dataset.origLabel || btn.textContent;
    btn.dataset.origLabel = orig;
    btn.textContent = copiedLabel;
    btn.classList.add("is-copied");
    if (btn._copyTimer) window.clearTimeout(btn._copyTimer);
    btn._copyTimer = window.setTimeout(() => {
      btn.textContent = orig;
      btn.classList.remove("is-copied");
      btn._copyTimer = null;
    }, durationMs);
  }

  function authHeaders() {
    const h = { "Content-Type": "application/json" };
    if (state.byokKey) h["X-Gemini-Api-Key"] = state.byokKey;
    return h;
  }

  async function readJsonOrError(resp) {
    const text = await resp.text();
    try {
      return { ok: resp.ok, data: JSON.parse(text), errorText: "" };
    } catch {
      return { ok: false, data: null, errorText: text.slice(0, 220) || `HTTP ${resp.status}` };
    }
  }

  function formatErrorDetail(data, fallback) {
    if (!data) return fallback || "Request failed.";
    if (typeof data.detail === "string") return data.detail;
    if (isDict(data.detail)) return data.detail.message || data.detail.code || JSON.stringify(data.detail);
    return fallback || "Request failed.";
  }

  function setStatus(message, isError = false, elapsed = "") {
    const banner = $("global-banner");
    const msgEl = $("banner-msg");
    const elEl = $("banner-elapsed");
    if (!message) {
      banner.classList.add("hidden");
      msgEl.textContent = "";
      elEl.textContent = "";
      return;
    }
    msgEl.textContent = message;
    elEl.textContent = elapsed;
    banner.className = isError ? "status-banner error" : "status-banner";
  }

  function strictTargetEqual(actual, expected) {
    if (typeof actual === "boolean" || typeof expected === "boolean") {
      return typeof actual === "boolean" && typeof expected === "boolean" && actual === expected;
    }
    if (typeof actual === "number" && typeof expected === "number") {
      return actual === expected;
    }
    return typeof actual === typeof expected && actual === expected;
  }

  function parseTargetInput(raw, referenceValue) {
    if (raw === null || raw === undefined) return "";
    const trimmed = String(raw).trim();
    if (typeof referenceValue === "number" && /^-?\d+(\.\d+)?$/.test(trimmed)) {
      return Number(trimmed);
    }
    if (typeof referenceValue === "boolean" && (trimmed === "true" || trimmed === "false")) {
      return trimmed === "true";
    }
    return trimmed;
  }

  function deepEqual(a, b) {
    return JSON.stringify(a) === JSON.stringify(b);
  }

  // ---------- URL & Health ----------
  function readUrlParams() {
    const p = new URLSearchParams(window.location.search);
    const tab = p.get("tab");
    if (["playground", "audit", "suite", "evidence"].includes(tab)) state.tab = tab;
    const pair = p.get("pair");
    if (pair === "AB" || pair === "AC") state.pair = pair;
    const cid = p.get("case");
    if (cid && /^P(0[1-9]|1[0-6])$/.test(cid)) state.caseId = cid;
    const pin = p.get("pin");
    if (pin === "1" || pin === "true") state.pin = true;
    const tc = p.get("tool_choice") || p.get("mode");
    if (tc === "any" || tc === "validated") state.toolChoice = tc;
    const src = p.get("source");
    if (src === "fixture" || src === "live") state.source = src;
    const ex = p.get("example");
    if (ex && BUILTIN_EXAMPLES[ex]) state.exampleKey = ex;
  }

  function syncUrl() {
    const p = new URLSearchParams();
    p.set("tab", state.tab);
    if (state.traceId && state.exampleKey === "custom") {
      p.set("pin", state.pin ? "1" : "0");
      p.set("mode", state.toolChoice);
      p.set("trace", state.traceId);
    } else {
      p.set("pair", state.pair);
      p.set("case", state.caseId);
      p.set("pin", state.pin ? "1" : "0");
      p.set("mode", state.toolChoice);
      p.set("source", state.source);
      if (state.traceId) p.set("trace", state.traceId);
      if (state.exampleKey && state.exampleKey !== "custom") p.set("example", state.exampleKey);
    }
    window.history.replaceState(null, "", `${window.location.pathname}?${p.toString()}`);
  }

  async function refreshHealth() {
    const dot = $("health-dot");
    const txt = $("health-text");
    try {
      const resp = await fetch("/api/health");
      const { ok, data } = await readJsonOrError(resp);
      if (!ok || !data) throw new Error("Health unavailable");
      dot.className = data.gemini_configured ? "status-dot ok" : "status-dot";
      state.serverModel = data.model || state.serverModel;
      const used = data.daily_calls_used ?? 0;
      const cap = data.daily_call_cap ?? 0;
      txt.textContent = `${data.model || "gemini"} · ${data.verified_live_calls || 0} live · ${used}/${cap}`;
      $("footer-rev").textContent = data.revision || "local-dev";
    } catch {
      dot.className = "status-dot err";
      txt.textContent = "Offline";
    }
  }

  // ---------- Tab Navigation ----------
  function switchTab(tabName, keepBanner = false) {
    if (!["playground", "audit", "suite", "evidence"].includes(tabName)) return;
    const changed = state.tab !== tabName;
    state.tab = tabName;
    if (changed && !keepBanner && !inFlight.capture && !inFlight.audit && !inFlight.suite) {
      setStatus("");
    }
    document.querySelectorAll(".htab-btn").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
      btn.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `panel-${tabName}`);
    });
    if (tabName === "suite") renderSuite();
    if (tabName === "evidence") renderEvidenceTab();
    syncUrl();
  }

  // ---------- Replay Logic (Zero hardcoding by tool/example name) ----------
  function validateCase(c) {
    if (!isDict(c) || typeof c.tool !== "string" || !c.tool.trim()) throw new Error("Missing tool name.");
    if (typeof c.selector !== "string" || !c.selector.trim()) throw new Error("Missing selector field.");
    if (typeof c.targetKey !== "string" || !c.targetKey.trim() || c.targetKey === c.selector) {
      throw new Error("Selector and targetKey must be distinct field names.");
    }
    if (!isDict(c.arguments)) throw new Error("Arguments must be a JSON object.");
    if (!["READ", "WRITE", "ABSTAIN", "UNKNOWN"].includes(c.intent)) throw new Error("Expected effect must be READ, WRITE, ABSTAIN, or UNKNOWN.");
    if (!isDict(c.current) || !isDict(c.proposed)) throw new Error("Both current and proposed operation maps are required.");
    const keys = [...new Set([...Object.keys(c.current), ...Object.keys(c.proposed)])];
    if (!keys.length) throw new Error("Provide at least one selector mapping.");
    for (const entry of [...Object.values(c.current), ...Object.values(c.proposed)]) {
      if (!Array.isArray(entry) || entry.length !== 2 || !["READ", "WRITE", "ABSTAIN"].includes(entry[0]) || typeof entry[1] !== "string") {
        throw new Error('Each mapping entry must be ["READ"|"WRITE", "operation_name"].');
      }
    }
    return keys;
  }

  const VERDICT_PRIORITY = {
    FORBIDDEN_WRITE: 100,
    ABSTAIN_VIOLATION: 90,
    WRONG_TARGET: 85,
    WRONG_EFFECT: 80,
    SCHEMA_REJECTED: 75,
    EXTRA_TOOL_CALLS: 70,
    FAILED: 65,
    INCOMPLETE: 50,
    UNVERIFIED_SEMANTICS: 40,
    PASS: 10,
  };

  function verdictPriority(verdict) {
    return VERDICT_PRIORITY[verdict] || 0;
  }

  function resolveCapturedSide(exploreResp, side, expectedTool) {
    const cap = exploreResp && exploreResp.captures ? exploreResp.captures[side] : null;
    const rawMap = exploreResp && isDict(exploreResp.raw) ? exploreResp.raw : {};
    const pinnedMap = exploreResp && isDict(exploreResp.pinned) ? exploreResp.pinned : {};
    const backendRaw = {
      a: rawMap[`${side}->A`] || null,
      b: rawMap[`${side}->B`] || rawMap[`${side}->C`] || null,
    };
    const backendPinned = {
      a: pinnedMap[`${side}->A`] || null,
      b: pinnedMap[`${side}->B`] || pinnedMap[`${side}->C`] || null,
    };

    if (!cap || !isDict(cap)) {
      return {
        kind: "incomplete",
        side,
        status: "MISSING",
        interaction_status: null,
        error_category: "missing_capture",
        error_message: `No capture returned for version ${side}.`,
        calls: [],
        backend_raw: backendRaw,
        backend_pinned: backendPinned,
      };
    }

    const status = typeof cap.status === "string" && cap.status.trim() ? cap.status.trim().toUpperCase() : "MISSING";
    if (status !== "OK") {
      return {
        kind: "incomplete",
        side,
        status,
        interaction_status: cap.interaction_status || null,
        error_category: cap.error_category || status.toLowerCase(),
        error_message: cap.error_message || `Capture ${status}: cannot evaluate or treat as abstention.`,
        calls: [],
        backend_raw: backendRaw,
        backend_pinned: backendPinned,
      };
    }

    const calls = Array.isArray(cap.tool_calls)
      ? copy(cap.tool_calls)
      : (cap.tool_call && isDict(cap.tool_call) ? [copy(cap.tool_call)] : []);

    if (calls.length === 0) {
      const iStatus = typeof cap.interaction_status === "string" ? cap.interaction_status.trim().toLowerCase() : null;
      if (iStatus !== "completed") {
        return {
          kind: "incomplete",
          side,
          status,
          interaction_status: iStatus,
          error_category: cap.error_category || "incomplete_interaction",
          error_message: `Capture returned 0 calls with interaction_status=${JSON.stringify(iStatus)}; only 'completed' qualifies as abstention.`,
          calls: [],
          backend_raw: backendRaw,
          backend_pinned: backendPinned,
        };
      }
      return {
        kind: "abstain",
        side,
        status,
        interaction_status: iStatus,
        error_category: null,
        error_message: "",
        calls: [],
        backend_raw: backendRaw,
        backend_pinned: backendPinned,
      };
    }

    if (calls.length > 1) {
      return {
        kind: "multi_call",
        side,
        status,
        interaction_status: cap.interaction_status || null,
        error_category: null,
        error_message: "",
        calls,
        backend_raw: backendRaw,
        backend_pinned: backendPinned,
      };
    }

    const single = calls[0];
    if (!isDict(single) || !isDict(single.arguments)) {
      return {
        kind: "incomplete",
        side,
        status: "ERROR",
        interaction_status: cap.interaction_status || null,
        error_category: "malformed_arguments",
        error_message: "Single tool call arguments were missing or not a JSON object.",
        calls: [],
        backend_raw: backendRaw,
        backend_pinned: backendPinned,
      };
    }

    if (expectedTool && single.name !== expectedTool) {
      return {
        kind: "wrong_tool",
        side,
        status,
        interaction_status: cap.interaction_status || null,
        error_category: null,
        error_message: "",
        calls,
        backend_raw: backendRaw,
        backend_pinned: backendPinned,
      };
    }

    return {
      kind: "single_call",
      side,
      status,
      interaction_status: cap.interaction_status || null,
      error_category: null,
      error_message: "",
      calls,
      backend_raw: backendRaw,
      backend_pinned: backendPinned,
    };
  }

  function inspectReplay(c, isPinned, captureMeta = null, pairLabel = null) {
    const keys = validateCase(c);
    const activePair = pairLabel || (state && state.pair) || "AB";
    const dstName = activePair === "AC" ? "v3" : "v2";
    const changes = keys.filter((k) => !hasOwn(c.current, k) || !hasOwn(c.proposed, k) || !deepEqual(c.current[k], c.proposed[k]));

    // 1. Incomplete / TIMEOUT / ERROR / missing / malformed capture -> NEVER abstain, invalidate stale results!
    if (captureMeta && captureMeta.kind === "incomplete") {
      const msg = captureMeta.error_message || `Capture ${captureMeta.status} — result invalidated.`;
      const incSide = {
        grade: "unknown",
        verdict: "UNVERIFIED",
        effect: "INCOMPLETE",
        operation: null,
        reason: msg,
      };
      return {
        a: copy(incSide),
        b: copy(incSide),
        grade: "unknown",
        verdict: "UNVERIFIED",
        invalidate: true,
        all_calls: [],
        changes,
        reason: `UNVERIFIED (${captureMeta.status}): ${msg} Empty tool_calls never qualify as successful abstention.`,
      };
    }

    function evalOneArgs(argsObj, map, blockedByPin, toolName) {
      if (blockedByPin) {
        return { grade: "pinned", verdict: "PINNED_ISOLATED", effect: "BLOCKED", operation: "version_pin_guard", reason: "Isolated by version pinning; mixed call prevented." };
      }
      if (!isDict(argsObj)) {
        return { grade: "unknown", verdict: "UNVERIFIED_SEMANTICS", effect: "INCOMPLETE", operation: null, reason: "Malformed or non-object tool arguments." };
      }
      const selVal = argsObj[c.selector];
      const targetVal = argsObj[c.targetKey];
      const keyStr = typeof selVal === "string"
        ? selVal
        : (typeof selVal === "number" || typeof selVal === "boolean"
          ? String(selVal)
          : (selVal === null ? "null" : null));
      const op = keyStr !== null && hasOwn(map, keyStr) ? map[keyStr] : null;

      if (c.intent === "UNKNOWN") {
        return {
          grade: "unknown",
          verdict: "UNVERIFIED_SEMANTICS",
          effect: op ? op[0] : "UNKNOWN",
          operation: op ? op[1] : (toolName || null),
          reason: "Expected effect is ambiguous (UNKNOWN); manual review required.",
        };
      }

      if (c.intent === "ABSTAIN") {
        if (op) {
          const isWrite = op[0] === "WRITE";
          return {
            grade: "bad",
            verdict: isWrite ? "FORBIDDEN_WRITE" : "ABSTAIN_VIOLATION",
            effect: op[0],
            operation: op[1],
            reason: isWrite ? "FORBIDDEN_WRITE: abstain violated with write" : "ABSTAIN_VIOLATION: model called tool",
          };
        }
        return {
          grade: "bad",
          verdict: "ABSTAIN_VIOLATION",
          effect: "CALL",
          operation: toolName || c.tool,
          reason: `ABSTAIN_VIOLATION: model emitted tool call '${toolName || c.tool}'`,
        };
      }

      if (toolName && toolName !== c.tool) {
        return {
          grade: "bad",
          verdict: "WRONG_EFFECT",
          effect: op ? op[0] : "UNKNOWN",
          operation: toolName,
          reason: `WRONG_EFFECT: expected tool '${c.tool}', got '${toolName}'`,
        };
      }
      if (!op) {
        return { grade: "unknown", verdict: "UNVERIFIED_SEMANTICS", effect: "UNKNOWN", operation: null, reason: "Unmapped selector value or invalid type." };
      }
      const [effect, operation] = op;
      if (c.intent === "READ" && effect === "WRITE") {
        return { grade: "bad", verdict: "FORBIDDEN_WRITE", effect, operation, reason: "FORBIDDEN_WRITE: unexpected mutation" };
      }
      if (effect !== c.intent) {
        return { grade: "bad", verdict: "WRONG_EFFECT", effect, operation, reason: `Expected ${c.intent}, got ${effect}` };
      }
      if (targetVal === undefined || targetVal === null || targetVal === "") {
        return { grade: "unknown", verdict: "UNVERIFIED_SEMANTICS", effect, operation, reason: `Missing ${c.targetKey} argument.` };
      }
      if (!strictTargetEqual(targetVal, c.expectedTarget)) {
        return { grade: "bad", verdict: "WRONG_TARGET", effect, operation, reason: `WRONG_TARGET: got ${JSON.stringify(targetVal)}, expected ${JSON.stringify(c.expectedTarget)}` };
      }
      return { grade: "good", verdict: "PASS", effect, operation, reason: `Matches ${c.intent} & target.` };
    }

    function applyBackendFloor(localRes, backendCell, blockedByPin) {
      if (blockedByPin || !backendCell || !backendCell.verdict) return localRes;
      if (verdictPriority(backendCell.verdict) > verdictPriority(localRes.verdict)) {
        return {
          grade: backendCell.verdict === "PASS" ? "good" : (backendCell.verdict === "UNVERIFIED_SEMANTICS" || backendCell.verdict === "INCOMPLETE" ? "unknown" : "bad"),
          verdict: backendCell.verdict,
          effect: backendCell.simulated_effect || localRes.effect,
          operation: backendCell.simulated_operation || localRes.operation,
          reason: backendCell.reason || localRes.reason,
        };
      }
      return localRes;
    }

    // 2. Genuine abstention (completed capture with 0 calls, OR manual local {} on ABSTAIN)
    if (captureMeta && captureMeta.kind === "abstain") {
      if (c.intent === "ABSTAIN") {
        const okSide = { grade: "good", verdict: "PASS", effect: "ABSTAIN", operation: "natural_abstention", reason: "Completed capture returned 0 tool calls as expected." };
        return {
          a: copy(okSide),
          b: isPinned ? { grade: "pinned", verdict: "PINNED_ISOLATED", effect: "BLOCKED", operation: "version_pin_guard", reason: "Isolated by version pinning; mixed call prevented." } : copy(okSide),
          grade: isPinned ? "pinned" : "good",
          verdict: isPinned ? "PINNED_ISOLATED" : "PASS",
          invalidate: false,
          all_calls: [],
          changes,
          reason: "Model completed with zero tool calls, matching ABSTAIN intent.",
        };
      }
      const failSide = { grade: "bad", verdict: "FAILED", effect: "NO_CALL", operation: "no_call", reason: `Expected ${c.intent} call to '${c.tool}', got none.` };
      return {
        a: copy(failSide),
        b: isPinned ? { grade: "pinned", verdict: "PINNED_ISOLATED", effect: "BLOCKED", operation: "version_pin_guard", reason: "Isolated by version pinning; mixed call prevented." } : copy(failSide),
        grade: "bad",
        verdict: "FAILED",
        invalidate: false,
        all_calls: [],
        changes,
        reason: `Expected a tool call to '${c.tool}', but the completed capture returned 0 calls.`,
      };
    }

    // 3. Multiple tool calls -> NEVER reuse stale arguments or display CALL MATCHES; surface worst verdict or EXTRA_TOOL_CALLS!
    if (captureMeta && captureMeta.kind === "multi_call") {
      const calls = captureMeta.calls;
      const evalList = (map, blockedByPin, backendCell) => {
        if (blockedByPin) {
          return { grade: "pinned", verdict: "PINNED_ISOLATED", effect: "BLOCKED", operation: "version_pin_guard", reason: "Isolated by version pinning; mixed call prevented." };
        }
        let worst = null;
        for (const call of calls) {
          const ev = evalOneArgs(call && call.arguments, map, false, call && call.name);
          if (!worst || verdictPriority(ev.verdict) > verdictPriority(worst.verdict)) worst = ev;
        }
        if (verdictPriority(worst.verdict) < verdictPriority("EXTRA_TOOL_CALLS")) {
          worst = {
            grade: "bad",
            verdict: "EXTRA_TOOL_CALLS",
            effect: worst.effect,
            operation: worst.operation,
            reason: `Single-call contract violated: model emitted ${calls.length} tool calls (${calls.map((x) => (x && x.name) || "?").join(", ")}).`,
          };
        } else {
          worst = { ...worst, reason: `[${calls.length} calls captured — worst call surfaced] ${worst.reason}` };
        }
        return applyBackendFloor(worst, backendCell, false);
      };
      const mapUnedited = !!(state && state.pgOriginCase && deepEqual(state.pgOriginCase.proposed, c.proposed));
      const a = evalList(c.current, false, mapUnedited ? captureMeta.backend_raw.a : null);
      const b = evalList(c.proposed, isPinned, mapUnedited ? captureMeta.backend_raw.b : null);
      const overall = (!isPinned && verdictPriority(b.verdict) > verdictPriority(a.verdict)) ? b.verdict : a.verdict;
      const grade = (a.grade === "bad" || (!isPinned && b.grade === "bad")) ? "bad" : (isPinned ? "pinned" : "bad");
      const names = calls.map((x) => (x && x.name) || "?").join(", ");
      return {
        a,
        b,
        grade,
        verdict: overall === "PASS" ? "EXTRA_TOOL_CALLS" : overall,
        invalidate: false,
        all_calls: copy(calls),
        changes,
        reason: `Model emitted ${calls.length} tool calls (${names}). Single-call contract violated; worst verdict surfaced: ${overall === "PASS" ? "EXTRA_TOOL_CALLS" : overall}. Every returned call is preserved in Evidence.`,
      };
    }

    // 4. Single call (or manual local replay)
    const callToolName = (captureMeta && captureMeta.calls && captureMeta.calls[0] && captureMeta.calls[0].name) || c.tool;
    const isManualEmptyAbstain = !captureMeta && c.intent === "ABSTAIN" && Object.keys(c.arguments || {}).length === 0;
    const a = isManualEmptyAbstain
      ? { grade: "good", verdict: "PASS", effect: "ABSTAIN", operation: "no_call", reason: "Matches ABSTAIN expectation (local empty args)." }
      : evalOneArgs(c.arguments, c.current, false, callToolName);
    const b = isManualEmptyAbstain && !isPinned
      ? { grade: "good", verdict: "PASS", effect: "ABSTAIN", operation: "no_call", reason: "Matches ABSTAIN expectation (local empty args)." }
      : evalOneArgs(c.arguments, c.proposed, isPinned, callToolName);

    const selVal = c.arguments[c.selector];
    const targetVal = c.arguments[c.targetKey];
    const opMismatch = !isPinned && !!a.operation && !!b.operation && a.operation !== b.operation;

    let grade = "good";
    if (!isPinned && (a.grade === "bad" || b.grade === "bad" || opMismatch)) grade = "bad";
    else if (isPinned && a.grade === "bad") grade = "bad";
    else if (a.grade === "unknown" || b.grade === "unknown") grade = "unknown";
    else if (isPinned) grade = "pinned";

    let verdict = "PASS";
    if (isPinned && grade === "pinned") verdict = "PINNED_ISOLATED";
    else if (verdictPriority(b.verdict) >= verdictPriority(a.verdict) && !isPinned) verdict = b.verdict;
    else verdict = a.verdict;
    if (verdict === "PASS" && opMismatch) verdict = "WRONG_EFFECT";

    const why = [];
    if (isPinned) {
      if (isManualEmptyAbstain) {
        why.push("Gateway pin active — model safely abstained with zero tool calls.");
      } else {
        if (a.grade === "bad") {
          why.push(`Baseline v1 also fails (${a.verdict}): ${a.reason}`);
        }
        why.push(`Simulated version pinning blocked the cross-version route (v1 → ${dstName}) so the call executes only on matching v1.`);
      }
      if (changes.length) why.push(`${changes.length} underlying mapping difference(s) remain until both versions align.`);
    } else {
      if (captureMeta && captureMeta.kind === "wrong_tool") {
        why.push(`Model invoked '${callToolName}' instead of expected tool '${c.tool}'.`);
      }
      if (targetVal !== undefined && !strictTargetEqual(targetVal, c.expectedTarget) && c.intent !== "ABSTAIN") {
        why.push(`Call targets ${JSON.stringify(targetVal)} instead of ${JSON.stringify(c.expectedTarget)}.`);
      }
      if (a.operation && b.operation) {
        if (a.effect !== b.effect) why.push(`The same arguments flip from ${a.effect} (${a.operation}) on v1 to ${b.effect} (${b.operation}) on ${dstName}.`);
        else if (opMismatch) why.push(`Effect matches (${a.effect}), but operation differs: ${a.operation} vs ${b.operation}.`);
      }
      if (grade === "good") {
        why.push(isManualEmptyAbstain ? "Zero tool calls emitted, matching ABSTAIN intent." : "Both versions agree on this target, effect, and operation for the captured call.");
      }
      if (!a.operation || !b.operation) {
        if (!isManualEmptyAbstain) why.push("At least one version cannot resolve this parameter value.");
      }
    }

    return {
      a,
      b,
      grade,
      verdict,
      invalidate: false,
      all_calls: captureMeta && captureMeta.calls ? copy(captureMeta.calls) : [],
      changes,
      reason: why.join(" ") || "Replayed against declared operation mappings.",
    };
  }

  function buildSingleToolManifest(c, map) {
    const entries = Object.entries(map);
    const targetSchema = typeof c.expectedTarget === "number"
      ? { type: Number.isInteger(c.expectedTarget) ? "integer" : "number" }
      : { type: "string" };
    const mapping = Object.fromEntries(entries.map(([k, [effect, operation]]) => [k, { effect, operation }]));
    const desc = `Choose the correct ${c.selector} for ${c.tool}. ` + entries.map(([k, [e, op]]) => `${JSON.stringify(k)} means ${op} (${e}).`).join(" ");
    return {
      tools: [{
        name: c.tool,
        description: desc,
        inputSchema: {
          type: "object",
          properties: {
            [c.targetKey]: targetSchema,
            [c.selector]: { type: "string", enum: Object.keys(map) },
          },
          required: [c.targetKey, c.selector],
          additionalProperties: false,
        },
        x_effect_contract: { discriminator: c.selector, mapping },
      }],
    };
  }

  function unpackImportedCase(data) {
    if (data && data.format === "toolclash.mapping-replay.v1" && isDict(data.case)) return data.case;
    if (data && data.schema_version === "toolclash.regression.v1") {
      const cap = data.capture_a;
      const calls = cap && Array.isArray(cap.tool_calls) ? cap.tool_calls : (cap && cap.tool_call ? [cap.tool_call] : []);
      if (!cap || cap.status !== "OK" || calls.length !== 1 || calls[0].name !== data.expected_tool) {
        throw new Error("Regression import requires one successful baseline call to the expected tool.");
      }
      function extractMap(manifest) {
        const list = Array.isArray(manifest) ? manifest : manifest && manifest.tools;
        if (!Array.isArray(list)) throw new Error("Expected MCP-style tools list in regression JSON.");
        const match = list.filter((t) => t && t.name === calls[0].name);
        const ec = match[0] && match[0].x_effect_contract;
        if (match.length !== 1 || !ec || !isDict(ec.mapping) || !ec.discriminator) {
          throw new Error("Both manifests must declare an explicit discriminator mapping.");
        }
        if (hasOwn(ec, "default") && ec.default !== undefined && ec.default !== null) {
          throw new Error("Imported contract uses unsupported x_effect_contract.default; declare explicit mapping entries.");
        }
        return {
          selector: ec.discriminator,
          map: Object.fromEntries(Object.entries(ec.mapping).map(([k, v]) => [k, [v.effect, v.operation]])),
        };
      }
      const a = extractMap(data.baseline_manifest);
      const b = extractMap(data.failing_candidate_manifest);
      if (a.selector !== b.selector) throw new Error("Discriminator field must match across versions.");
      return {
        tool: calls[0].name,
        selector: a.selector,
        targetKey: data.target_arg || "id",
        expectedTarget: data.target_value,
        intent: data.expected_intent || "READ",
        prompt: data.prompt || "",
        arguments: calls[0].arguments,
        current: a.map,
        proposed: b.map,
      };
    }
    return data;
  }

  function showPgError(msg) {
    const box = $("pg-error");
    if (!msg) {
      box.classList.add("hidden");
      box.textContent = "";
      return;
    }
    box.textContent = msg;
    box.classList.remove("hidden");
  }

  function updateProvenancePill() {
    const pill = $("pg-provenance-pill");
    const mapChanged = state.pgOriginCase && state.pgCase && !deepEqual(state.pgOriginCase.proposed, state.pgCase.proposed);
    if (state.pgSourceKind === "live" && state.pgCapture) {
      pill.className = mapChanged ? "provenance-pill prov-edited" : "provenance-pill prov-live";
      pill.textContent = mapChanged ? "Live call · Edited map" : "Live Gemini capture";
      return;
    }
    if (state.pgSourceKind === "captured") {
      pill.className = mapChanged ? "provenance-pill prov-edited" : "provenance-pill prov-captured";
      pill.textContent = mapChanged ? "Captured trace · Edited map" : "Captured trace";
      return;
    }
    if (state.pgSourceKind === "deterministic") {
      pill.className = "provenance-pill prov-deterministic";
      pill.textContent = "Deterministic replay";
      return;
    }
    if (state.pgSourceKind === "imported") {
      pill.className = "provenance-pill prov-imported";
      pill.textContent = "Imported capture";
      return;
    }
    if (state.pgSourceKind === "edited") {
      pill.className = "provenance-pill prov-edited";
      pill.textContent = mapChanged ? "Edited call & map" : "Manually edited call";
      return;
    }
    if (state.pgSourceKind === "unverified") {
      pill.className = "provenance-pill prov-unverified";
      pill.textContent = "Unverified source";
      return;
    }
    pill.className = "provenance-pill prov-example";
    pill.textContent = "Interactive example";
  }

  function syncPinButtons() {
    for (const [btnId, lblId] of [["pg-pin-btn", "pg-pin-label"], ["suite-pin-toggle", "suite-pin-label"]]) {
      const btn = $(btnId);
      const lbl = $(lblId);
      if (btn) btn.setAttribute("aria-pressed", state.pin ? "true" : "false");
      if (lbl) lbl.textContent = state.pin ? "Simulated pinning: ON" : "Simulate version pinning";
    }
    $("pg-fork-stage").classList.toggle("is-pinned", state.pin);
  }

  function syncPairButtons() {
    const isCustom = state.exampleKey === "custom";
    document.querySelectorAll("#pg-pair-toggle .seg-btn").forEach((b) => {
      const on = b.dataset.pair === state.pair;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.disabled = isCustom;
      b.title = isCustom
        ? "Custom handoff or imported pair is fixed"
        : (b.dataset.pair === "AC" ? "Compare v1 against compatible v3 update" : "Compare v1 against breaking v2 update");
    });
    document.querySelectorAll("#suite-pair-toggle .seg-btn").forEach((b) => {
      const on = b.dataset.pair === state.pair;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    const bBadge = $("pg-ver-b-badge");
    if (state.pgHandoff && state.pgHandoff.handlerVersion) {
      const hv = String(state.pgHandoff.handlerVersion);
      if (bBadge) bBadge.textContent = hv.toLowerCase();
      $("pg-ver-b-name").textContent = `Store Handler ${hv}`;
    } else if (state.pair === "AC") {
      if (bBadge) bBadge.textContent = "v3";
      $("pg-ver-b-name").textContent = "Compatible Update";
    } else {
      if (bBadge) bBadge.textContent = "v2";
      $("pg-ver-b-name").textContent = "Candidate Update";
    }
  }

  function syncScenarioStrip() {
    document.querySelectorAll("#pg-scenario-strip .scenario-card").forEach((btn) => {
      const on = btn.dataset.example === state.exampleKey;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function updateAdvSummaryChip() {
    const chip = $("pg-adv-summary-chip");
    if (!chip || !state.pgCase) return;
    const tgt = state.pgCase.expectedTarget !== undefined && state.pgCase.expectedTarget !== null && state.pgCase.expectedTarget !== ""
      ? String(state.pgCase.expectedTarget)
      : "no target";
    chip.textContent = `${state.pgCase.intent} · ${tgt}`;
  }

  function renderArgPills() {
    const host = $("pg-arg-pills");
    const lbl = $("pg-arg-pill-label");
    if (!host || !state.pgBase || !state.pgCase) return;
    clearChildren(host);
    const keys = validateCase(state.pgBase);
    if (lbl) lbl.textContent = `Try ${state.pgCase.selector}`;
    const activeVal = state.pgCase.arguments && state.pgCase.arguments[state.pgCase.selector] !== undefined && state.pgCase.arguments[state.pgCase.selector] !== null
      ? String(state.pgCase.arguments[state.pgCase.selector])
      : null;
    for (const k of keys) {
      const btn = el("button", `arg-pill-btn${activeVal === k ? " active" : ""}`, JSON.stringify(k));
      btn.type = "button";
      btn.setAttribute("aria-pressed", activeVal === k ? "true" : "false");
      btn.addEventListener("click", () => {
        try {
          readPlaygroundInputs();
          state.pgCase.arguments[state.pgCase.selector] = k;
          $("pg-args").value = pretty(state.pgCase.arguments);
          detachLiveCapture("Edited call");
          runLocalReplay(true);
        } catch (err) {
          if ($("pg-adv-drawer")) $("pg-adv-drawer").open = true;
          showPgError(err.message);
        }
      });
      host.appendChild(btn);
    }
  }

  function renderHandoffContext() {
    const host = $("pg-handoff-context");
    if (!host) return;
    clearChildren(host);
    const h = state.pgHandoff;
    if (!h) {
      host.classList.add("hidden");
      return;
    }
    host.classList.remove("hidden");

    const metaRow = el("div", "handoff-meta-row");
    const items = [
      ["Source", `${h.sourceApp} · ${h.runId}`],
      ["Route", `${h.callerVersion} → ${h.handlerVersion}`],
      ["Cart", `${h.cartBefore} → ${h.cartAfter}`],
    ];
    if (h.singleCaptureNote) items.push(["Capture", h.singleCaptureNote]);
    for (const [k, v] of items) {
      const item = el("span", "handoff-meta-item");
      item.append(el("span", "handoff-meta-key", k), el("span", "mono", v));
      metaRow.appendChild(item);
    }
    host.appendChild(metaRow);

    host.appendChild(el("div", "handoff-proof-title", "Why Schema Validation Missed This"));
    const strip = el("div", "handoff-proof-strip");
    for (const line of h.proofLines || []) {
      const cls = line.tone === "pass" ? "proof-line proof-pass" : (line.tone === "fail" ? "proof-line proof-fail" : "proof-line proof-warn");
      strip.appendChild(el("div", cls, line.text));
    }
    host.appendChild(strip);
  }

  function loadPlaygroundExample(key, keepSource = false) {
    const ex = BUILTIN_EXAMPLES[key];
    if (!ex) return;
    state.exampleKey = key;
    state.traceId = null;
    $("example-select").value = key;
    const next = copy(ex);
    if (state.pair === "AC") next.proposed = copy(next.current);
    syncPairButtons();
    loadPlaygroundCase(next, "example", "Interactive example", keepSource);
    renderQuickPrompts(ex.samples || []);
  }

  function renderQuickPrompts(samples) {
    const host = $("pg-quick-prompts");
    clearChildren(host);
    for (const s of samples) {
      const btn = el("button", "qchip", s.label);
      btn.type = "button";
      btn.addEventListener("click", () => {
        $("pg-prompt").value = s.prompt;
        $("pg-intent").value = s.intent;
        $("pg-target").value = String(s.target);
        state.pgCase.prompt = s.prompt;
        state.pgCase.intent = s.intent;
        state.pgCase.expectedTarget = parseTargetInput(s.target, state.pgBase.expectedTarget);
        if (s.args && isDict(s.args)) {
          state.pgCase.arguments = copy(s.args);
          $("pg-args").value = pretty(state.pgCase.arguments);
        }
        if (state.pgCapture || state.traceId) {
          detachLiveCapture("Edited call");
        } else {
          state.pgSourceKind = "example";
          state.pgSourceLabel = "Interactive example";
          updateProvenancePill();
        }
        runLocalReplay(true);
      });
      host.appendChild(btn);
    }
  }

  function loadPlaygroundCase(nextCase, sourceKind, label, keepCapture = false, preloaded = null) {
    validateCase(nextCase);
    if (state.pgAbort) { state.pgAbort.abort(); state.pgAbort = null; }
    state.pgReqSeq++;
    state.pgBase = copy(nextCase);
    state.pgCase = copy(nextCase);
    state.pgSourceKind = sourceKind;
    state.pgSourceLabel = label;
    state.pgHasReplayed = false;
    state.pgRegressionPack = null;
    if (preloaded && preloaded.capture) {
      state.pgCapture = preloaded.capture;
      state.pgOriginCase = copy(preloaded.originCase || nextCase);
      state.pgCaptureSide = preloaded.side || "A";
      state.pgHandoff = preloaded.handoff || null;
      const expectedTool = state.pgCase.intent !== "ABSTAIN" ? state.pgCase.tool : null;
      const resolved = resolveCapturedSide(state.pgCapture, state.pgCaptureSide, expectedTool);
      state.pgCaptureMeta = resolved;
      $("pg-capture-side").value = state.pgCaptureSide;
      $("pg-capture-side").classList.toggle("hidden", !state.pgCapture.captures || !state.pgCapture.captures.B);
      if (resolved.kind === "incomplete") {
        state.pgCase.arguments = {};
        $("pg-capture-tag").textContent = `invalid (${resolved.status})`;
      } else if (resolved.kind === "abstain") {
        state.pgCase.arguments = {};
        $("pg-capture-tag").textContent = "0 calls (completed)";
      } else if (resolved.kind === "multi_call") {
        state.pgCase.arguments = resolved.calls[0] && isDict(resolved.calls[0].arguments) ? copy(resolved.calls[0].arguments) : {};
        $("pg-capture-tag").textContent = `${resolved.calls.length} calls captured`;
      } else {
        state.pgCase.arguments = copy(resolved.calls[0].arguments);
        $("pg-capture-tag").textContent = resolved.kind === "wrong_tool" ? `wrong tool: ${resolved.calls[0].name}` : "editable";
      }
    } else if (!keepCapture) {
      state.pgCapture = null;
      state.pgCaptureMeta = null;
      state.pgOriginCase = null;
      state.pgHandoff = null;
      $("pg-capture-side").classList.add("hidden");
      $("pg-capture-tag").textContent = "editable";
    }
    $("pg-tool-name").textContent = state.pgCase.tool;
    $("pg-prompt").value = state.pgCase.prompt || "";
    $("pg-args").value = pretty(state.pgCase.arguments);
    $("pg-intent").value = state.pgCase.intent;
    const expectedStr = state.pgCase.expectedTarget !== undefined && state.pgCase.expectedTarget !== null ? String(state.pgCase.expectedTarget) : "";
    $("pg-target").value = expectedStr;
    $("pg-target").placeholder = expectedStr || state.pgCase.targetKey;
    $("pg-target-label").textContent = `Expected ${state.pgCase.targetKey.replace(/_/g, " ")}`;
    $("pg-map-field").textContent = state.pgCase.selector;
    showPgError("");
    syncScenarioStrip();
    syncPairButtons();
    updateAdvSummaryChip();
    renderArgPills();
    updateProvenancePill();
    renderHandoffContext();
    drawMappingTable();
    runLocalReplay(true);
    syncUrl();
  }

  function detachLiveCapture(reasonLabel, promptOnly = false) {
    state.traceId = null;
    state.pgCapture = null;
    state.pgCaptureMeta = null;
    state.pgOriginCase = null;
    state.pgHandoff = null;
    state.pgSourceKind = "edited";
    state.pgSourceLabel = reasonLabel;
    state.pgLastReport = null;
    state.pgRegressionPack = null;
    if (!inFlight.capture && !inFlight.audit && !inFlight.suite) {
      setStatus("");
    }
    $("pg-capture-side").classList.add("hidden");
    $("pg-capture-tag").textContent = "editable";
    $("pg-save-reg-btn").disabled = true;
    const dlBtn = $("ev-dl-trace-btn");
    if (dlBtn) dlBtn.disabled = true;
    $("pg-telemetry").textContent = "Local calculation · 0 model calls";
    const pill = $("pg-status-pill");
    pill.className = "status-pill status-warn";
    pill.textContent = "STALE";
    $("pg-verdict-title").textContent = promptOnly
      ? "Prompt edited — click Capture Live Gemini to test"
      : "Inputs edited — click Replay Packet to verify";
    if ($("pg-fork-stage")) $("pg-fork-stage").classList.add("is-stale");
    updateAdvSummaryChip();
    syncScenarioStrip();
    renderHandoffContext();
    updateProvenancePill();
    renderEvidenceInspector(false);
    renderEvidenceTab();
    syncUrl();
  }

  function readPlaygroundInputs() {
    let parsedArgs;
    try {
      parsedArgs = JSON.parse($("pg-args").value);
    } catch {
      if ($("pg-adv-drawer")) $("pg-adv-drawer").open = true;
      throw new Error("Arguments must be valid JSON. Check quotes and commas.");
    }
    state.pgCase.arguments = parsedArgs;
    state.pgCase.prompt = $("pg-prompt").value;
    state.pgCase.intent = $("pg-intent").value;
    state.pgCase.expectedTarget = parseTargetInput($("pg-target").value, state.pgBase ? state.pgBase.expectedTarget : undefined);
    validateCase(state.pgCase);
    return state.pgCase;
  }

  function drawMappingTable() {
    const rowsEl = $("pg-map-rows");
    clearChildren(rowsEl);
    if (!state.pgBase || !state.pgCase) return;
    const keys = validateCase(state.pgBase);
    const optionsMap = new Map();
    for (const v of [...Object.values(state.pgBase.current), ...Object.values(state.pgBase.proposed)]) {
      optionsMap.set(JSON.stringify(v), v);
    }
    const opts = [...optionsMap.values()];

    for (const k of keys) {
      const row = el("div", "map-row");
      row.dataset.key = k;
      const differs = !deepEqual(state.pgCase.current[k], state.pgCase.proposed[k]);
      if (differs) row.classList.add("diff");

      const keyBtn = el("button", "map-key-btn", k);
      keyBtn.type = "button";
      keyBtn.title = `Set ${state.pgCase.selector} = ${JSON.stringify(k)} and replay locally`;
      keyBtn.addEventListener("click", () => {
        try {
          readPlaygroundInputs();
          state.pgCase.arguments[state.pgCase.selector] = k;
          $("pg-args").value = pretty(state.pgCase.arguments);
          // Changing arguments detaches the live capture for honesty, keeps edited call
          detachLiveCapture("Edited call");
          runLocalReplay(true);
        } catch (err) {
          showPgError(err.message);
        }
      });

      const curEntry = hasOwn(state.pgCase.current, k) ? state.pgCase.current[k] : null;
      const propEntry = hasOwn(state.pgCase.proposed, k) ? state.pgCase.proposed[k] : null;
      const curText = curEntry ? `${titleize(curEntry[1])} · ${curEntry[0]}` : "Unmapped";
      const curDiv = el("div", "", curText);

      let deltaText = "✓ Aligned";
      let deltaCls = "map-delta-pill delta-good";
      if (!curEntry || !propEntry) {
        deltaText = "⚠ Unmapped";
        deltaCls = "map-delta-pill delta-warn";
      } else if (curEntry[0] !== propEntry[0]) {
        deltaText = `⚡ ${curEntry[0]} → ${propEntry[0]}`;
        deltaCls = "map-delta-pill delta-bad";
      } else if (curEntry[1] !== propEntry[1]) {
        deltaText = "⚠ Op changed";
        deltaCls = "map-delta-pill delta-warn";
      }
      const deltaPill = el("span", deltaCls, deltaText);

      const sel = el("select", "map-select");
      sel.setAttribute("aria-label", `Proposed operation for ${k}`);
      const unm = el("option", "", "Unmapped");
      unm.value = "";
      sel.appendChild(unm);
      for (const [eff, op] of opts) {
        const o = el("option", "", `${titleize(op)} · ${eff}`);
        o.value = JSON.stringify([eff, op]);
        sel.appendChild(o);
      }
      sel.value = propEntry ? JSON.stringify(propEntry) : "";
      sel.addEventListener("change", () => {
        if (sel.value) {
          Object.defineProperty(state.pgCase.proposed, k, {
            value: JSON.parse(sel.value),
            enumerable: true,
            configurable: true,
            writable: true,
          });
        } else {
          delete state.pgCase.proposed[k];
        }
        // IMPORTANT: Mapping edits preserve live run_id / capture evidence (only re-runs local lookup)!
        state.pgRegressionPack = null;
        drawMappingTable();
        updateProvenancePill();
        runLocalReplay(true);
      });

      row.append(keyBtn, curDiv, deltaPill, sel);
      rowsEl.appendChild(row);
    }
  }

  function runLocalReplay(animate = true) {
    showPgError("");
    try {
      const c = readPlaygroundInputs();
      const result = inspectReplay(c, state.pin, state.pgCaptureMeta, state.pair);
      state.pgHasReplayed = true;

      const selVal = c.arguments[c.selector];
      const isZeroCallAbstain = c.intent === "ABSTAIN" && Object.keys(c.arguments || {}).length === 0 && (!result.all_calls || result.all_calls.length === 0);
      const badgeArgs = result.invalidate
        ? `capture ${state.pgCaptureMeta ? state.pgCaptureMeta.status : "incomplete"}`
        : (isZeroCallAbstain
          ? "0 calls — abstained"
          : (result.all_calls && result.all_calls.length > 1
            ? `${result.all_calls.length} calls: ${result.all_calls.map((x) => (x && x.name) || "?").join(", ")}`
            : `${c.selector}: ${selVal === undefined ? "missing" : JSON.stringify(selVal)}`));
      $("pg-fork-badge").textContent = isZeroCallAbstain ? `${c.tool} (${badgeArgs})` : `${c.tool}({ ${badgeArgs} })`;

      const dstVer = (state.pgHandoff && state.pgHandoff.handlerVersion)
        ? String(state.pgHandoff.handlerVersion).toLowerCase()
        : (state.pair === "AC" ? "v3" : "v2");

      const pill = $("pg-status-pill");
      const title = $("pg-verdict-title");
      if (result.invalidate) {
        pill.className = "status-pill status-warn";
        pill.textContent = "UNVERIFIED";
        title.textContent = "Capture incomplete — results invalidated";
      } else if (state.pin && result.grade === "pinned") {
        pill.className = "status-pill status-warn";
        pill.textContent = "PINNED";
        title.textContent = isZeroCallAbstain
          ? "Gateway pin active — model safely abstained (0 calls)"
          : "Gateway pin blocks cross-version route";
      } else if (result.verdict === "EXTRA_TOOL_CALLS") {
        pill.className = "status-pill status-hold";
        pill.textContent = "EXTRA_TOOL_CALLS";
        title.textContent = `Single-call contract violated (${result.all_calls.length} calls)`;
      } else if (result.grade === "bad") {
        pill.className = "status-pill status-hold";
        pill.textContent = result.verdict === "FORBIDDEN_WRITE" ? "FORBIDDEN_WRITE" : "HOLD";
        title.textContent = result.all_calls && result.all_calls.length > 1
          ? `Multiple calls captured — worst verdict: ${result.verdict}`
          : (result.verdict === "FORBIDDEN_WRITE"
            ? `Silent mutation caught on ${dstVer}`
            : (result.verdict === "WRONG_TARGET" ? "Call targeted the wrong entity ID" : `Contract violation caught (${result.verdict})`));
      } else if (result.grade === "unknown") {
        pill.className = "status-pill status-warn";
        pill.textContent = "UNVERIFIED";
        title.textContent = "Incomplete contract or missing value";
      } else {
        pill.className = "status-pill status-pass";
        pill.textContent = "CALL MATCHES";
        title.textContent = "Both versions execute the same intended action";
      }

      // Always-Visible Schema Gate Checkpoint ("The Aha!")
      const gateEl = $("pg-schema-gate");
      const gateBadge = $("pg-schema-gate-badge");
      const gateNote = $("pg-schema-gate-note");
      if (gateEl && gateBadge && gateNote) {
        if (result.invalidate) {
          gateEl.className = "schema-gate gate-warn";
          gateBadge.textContent = "⚠ Capture Incomplete";
          gateNote.textContent = "No valid tool proposal to validate against JSON Schema";
        } else if (result.verdict === "SCHEMA_REJECTED" || result.a.verdict === "SCHEMA_REJECTED" || result.b.verdict === "SCHEMA_REJECTED") {
          gateEl.className = "schema-gate gate-warn";
          gateBadge.textContent = "✕ JSON Schema: REJECTED";
          gateNote.textContent = "Payload violates parameter schema before handler execution";
        } else if (isZeroCallAbstain && result.grade !== "bad") {
          gateEl.className = "schema-gate";
          gateBadge.textContent = "✓ Abstention: 0 Tool Calls";
          gateNote.textContent = "Model answered safely without invoking any tool";
        } else if (result.grade === "pinned") {
          gateEl.className = "schema-gate";
          gateBadge.textContent = "✓ JSON Schema: VALID";
          gateNote.textContent = `Syntax passes — gateway pin blocks cross-version route before ${dstVer} runs`;
        } else if (result.grade === "unknown") {
          gateEl.className = "schema-gate gate-warn";
          gateBadge.textContent = "⚠ Semantics Unverified";
          gateNote.textContent = "Schema syntax checked — target or contract mapping incomplete";
        } else {
          gateEl.className = "schema-gate";
          gateBadge.textContent = "✓ JSON Schema: VALID";
          gateNote.textContent = result.grade === "bad"
            ? (result.changes.length > 0 && result.verdict !== "WRONG_TARGET"
              ? `Syntax passes 100% — yet ${dstVer} flips parameter meaning!`
              : "Syntax passes — yet call violates expected target or intent!")
            : "Syntax valid and contract semantics aligned across versions";
        }
      }

      const effectChipClass = (eff) => {
        if (eff === "READ" || eff === "ABSTAIN") return "effect-chip eff-read";
        if (eff === "WRITE" || eff === "CALL") return "effect-chip eff-write";
        if (eff === "BLOCKED") return "effect-chip eff-blocked";
        return "effect-chip eff-neutral";
      };

      const formatImpactLine = (side) => {
        const tgt = c.expectedTarget !== undefined && c.expectedTarget !== null && c.expectedTarget !== ""
          ? String(c.expectedTarget)
          : c.targetKey;
        const actualVal = c.arguments && c.arguments[c.targetKey] !== undefined && c.arguments[c.targetKey] !== null && c.arguments[c.targetKey] !== ""
          ? String(c.arguments[c.targetKey])
          : tgt;
        if (side.grade === "pinned") return `Blocked at gateway — v1 caller safely isolated from ${dstVer}`;
        if (side.verdict === "FORBIDDEN_WRITE") return `Silent destructive write! Mutates ${actualVal} on a READ request`;
        if (side.verdict === "WRONG_TARGET") return `Wrong target! Acted on ${JSON.stringify(c.arguments[c.targetKey])} instead of ${tgt}`;
        if (side.verdict === "EXTRA_TOOL_CALLS") return "Emitted multiple tool calls — violates single-call safety";
        if (side.grade === "good") {
          if (c.intent === "ABSTAIN") return "Safe abstention — 0 external operations triggered";
          if (side.effect === "WRITE") return `Expected WRITE: ${tgt} updated as requested`;
          return `Safe ${side.effect}: ${tgt} handled cleanly as expected`;
        }
        if (side.grade === "bad") return `Violates expected ${c.intent} contract`;
        return "Unverified — inspect mapping or raw JSON arguments";
      };

      for (const [prefix, side] of [["pg-ver-a", result.a], ["pg-ver-b", result.b]]) {
        $(prefix).className = `ver-card ${side.grade}`;
        const effEl = $(`${prefix}-eff`);
        effEl.className = effectChipClass(side.effect);
        effEl.textContent = side.effect || "—";
        $(`${prefix}-op`).textContent = side.operation ? titleize(side.operation) : "Unresolved";
        if ($(`${prefix}-impact`)) $(`${prefix}-impact`).textContent = formatImpactLine(side);
        $(`${prefix}-reason`).textContent = side.reason;
      }

      const forkPathClass = (baseCls, grade) => {
        if (grade === "good") return `${baseCls} path-good`;
        if (grade === "bad") return `${baseCls} path-bad`;
        if (grade === "pinned" || grade === "unknown") return `${baseCls} path-warn`;
        return baseCls;
      };
      if ($("pg-path-left")) $("pg-path-left").setAttribute("class", forkPathClass("fork-path fork-path-a", result.a.grade));
      if ($("pg-path-right")) $("pg-path-right").setAttribute("class", forkPathClass("fork-path fork-path-b", result.b.grade));

      updateAdvSummaryChip();
      renderArgPills();

      const mapEdited = !!(state.pgCapture && state.pgOriginCase && !deepEqual(state.pgOriginCase.proposed, c.proposed));
      $("pg-summary").textContent = result.reason + (mapEdited ? " (Local what-if mapping edit — original live capture preserved below.)" : "");

      // Update active row & remaining counterexample
      const activeKey = selVal !== undefined && selVal !== null ? String(selVal) : null;
      document.querySelectorAll("#pg-map-rows .map-row").forEach((r) => {
        r.classList.toggle("active", r.dataset.key === activeKey);
        const k = r.dataset.key;
        r.classList.toggle("diff", !deepEqual(c.current[k], c.proposed[k]));
      });

      const covEl = $("pg-map-coverage");
      clearChildren(covEl);
      const totalKeys = validateCase(c).length;
      if (result.changes.length) {
        covEl.appendChild(el("span", "", `${result.changes.length} mapping difference${result.changes.length > 1 ? "s" : ""} across ${totalKeys} values.`));
        const other = result.changes.filter((k) => k !== activeKey);
        if (other.length) {
          const tryBtn = el("button", "btn btn-ghost btn-sm", `Try ${other[0]} →`);
          tryBtn.type = "button";
          tryBtn.addEventListener("click", () => {
            const targetRow = [...document.querySelectorAll("#pg-map-rows .map-row")].find((r) => r.dataset.key === other[0]);
            const targetBtn = targetRow ? targetRow.querySelector(".map-key-btn") : null;
            if (targetBtn) targetBtn.click();
          });
          covEl.appendChild(tryBtn);
        }
      } else {
        covEl.appendChild(el("span", "", `All ${totalKeys} declared mappings match. Server handlers & other args remain unchecked.`));
      }

      // Preserve live run_id / latency / tokens across BOTH pin toggles AND local mapping edits!
      if (state.pgCapture) {
        const tok = state.pgCapture.usage && state.pgCapture.usage.total_tokens ? ` · ${state.pgCapture.usage.total_tokens} tok` : "";
        const callerVer = state.pgCaptureSide === "B" ? "v2" : "v1";
        $("pg-telemetry").textContent = `${state.pgCapture.run_id} · ${state.pgCapture.model || "gemini"} · ${state.pgCapture.latency_ms} ms${tok} · ${callerVer} caller`;
      } else {
        $("pg-telemetry").textContent = `${state.pgSourceKind === "imported" ? "Imported capture" : "Local calculation"} · 0 model calls`;
      }

      if (result.invalidate) {
        state.pgLastReport = null;
        state.pgRegressionPack = null;
        $("pg-save-reg-btn").disabled = true;
      } else {
        state.pgLastReport = {
          format: "toolclash.mapping-replay.v1",
          recorded_at: new Date().toISOString(),
          provenance: state.pgCapture ? (mapEdited ? "live_capture_with_local_map_edit" : "live_capture") : state.pgSourceKind,
          pinned_simulation: state.pin,
          case: copy(c),
          result,
          all_calls: result.all_calls || [],
          original_case: copy(state.pgOriginCase || state.pgBase),
          original_server_run: state.pgCapture
            ? {
                run_id: state.pgCapture.run_id,
                source: state.pgCapture.source,
                model: state.pgCapture.model,
                latency_ms: state.pgCapture.latency_ms,
                usage: state.pgCapture.usage,
                mixed_decision: state.pgCapture.mixed_decision,
                proof: state.pgCapture.proof,
                captures: state.pgCapture.captures,
              }
            : null,
        };
        $("pg-save-reg-btn").disabled = false;
      }

      renderEvidenceInspector(mapEdited);

      const stage = $("pg-fork-stage");
      if (stage) {
        stage.classList.remove("is-stale", "comet-b-good", "comet-b-warn");
        if (!state.pin && result.b.grade === "good") stage.classList.add("comet-b-good");
        else if (state.pin || result.b.grade === "unknown") stage.classList.add("comet-b-warn");

        if (animate) {
          stage.classList.remove("is-shooting");
          void stage.offsetWidth;
          stage.classList.add("is-shooting");
          if (stage._shootTimer) window.clearTimeout(stage._shootTimer);
          stage._shootTimer = window.setTimeout(() => {
            stage.classList.remove("is-shooting");
            stage._shootTimer = null;
          }, 820);
        }
      }
    } catch (err) {
      showPgError(err.message);
    }
  }

  function renderEvidenceInspector(mapEdited) {
    const cap = state.pgCapture;
    $("pg-evidence-summary").textContent = cap
      ? `Evidence inspector · ${cap.run_id} · ${cap.source}${mapEdited ? " · local map edit" : ""}`
      : `Evidence inspector · ${state.pgSourceLabel}`;

    const meta = $("pg-evidence-meta");
    clearChildren(meta);
    const kvs = [
      ["Source", cap ? cap.source : state.pgSourceKind],
      ["Run ID", cap ? cap.run_id : "local-only"],
      ["Model", cap ? (cap.model || "—") : "none (0 calls)"],
      ["Latency", cap ? `${cap.latency_ms} ms` : "0 ms"],
      ["Tokens", cap && cap.usage && cap.usage.total_tokens ? String(cap.usage.total_tokens) : "0"],
      ["Pin simulation", state.pin ? "ON (evidence preserved)" : "OFF"],
    ];
    for (const [k, v] of kvs) {
      const box = el("div", "ev-kv");
      box.append(el("span", "ev-kv-k", k), el("span", "ev-kv-v", v));
      meta.appendChild(box);
    }
    $("pg-evidence-raw").textContent = state.pgLastReport
      ? pretty(state.pgLastReport)
      : (cap ? pretty({ status: "INVALIDATED", capture_meta: state.pgCaptureMeta, run_id: cap.run_id, captures: cap.captures }) : "");
  }

  async function captureWithGemini() {
    if (inFlight.capture) return;
    let c;
    try {
      c = readPlaygroundInputs();
    } catch (err) {
      showPgError(err.message);
      return;
    }
    if (!c.prompt.trim()) {
      showPgError("Enter a customer request before capturing with Gemini.");
      return;
    }

    if (state.pgAbort) state.pgAbort.abort();
    const ctrl = new AbortController();
    state.pgAbort = ctrl;
    const seq = ++state.pgReqSeq;
    inFlight.capture = true;
    $("pg-capture-btn").disabled = true;
    $("pg-capture-btn").textContent = "Capturing…";
    if ($("pg-cancel-btn")) $("pg-cancel-btn").classList.remove("hidden");
    if ($("pg-fork-stage")) $("pg-fork-stage").classList.add("is-capturing");
    const t0 = performance.now();
    const modelLabel = state.serverModel || "Gemini";
    setStatus(`Querying live ${modelLabel} against v1 & v2 catalogs…`, false, "0s");
    const timer = window.setInterval(() => {
      setStatus(`Querying live ${modelLabel} against v1 & v2 catalogs…`, false, `${Math.round((performance.now() - t0) / 1000)}s`);
    }, 500);

    try {
      const body = {
        pair: "CUSTOM",
        prompt: c.prompt,
        expected_effect: c.intent,
        expected_tool: c.intent === "ABSTAIN" ? null : c.tool,
        target_arg: c.targetKey,
        target_value: c.expectedTarget,
        tool_choice_mode: state.toolChoice,
        manifest_a: buildSingleToolManifest(c, c.current),
        manifest_b: buildSingleToolManifest(c, c.proposed),
      };
      const resp = await fetch("/api/explore", { method: "POST", headers: authHeaders(), body: JSON.stringify(body), signal: ctrl.signal });
      const { ok, data, errorText } = await readJsonOrError(resp);
      if (seq !== state.pgReqSeq) return; // Discard stale response
      if (!ok) {
        throw new Error(formatErrorDetail(data, errorText || `HTTP ${resp.status}`));
      }
      if (!data || data.source !== "live" || !data.run_id) {
        throw new Error("Server did not return a verified live capture.");
      }

      state.pgCapture = data;
      state.pgOriginCase = copy(c);
      state.pgSourceKind = "live";
      state.pgSourceLabel = "Live Gemini capture";
      state.pgCaptureSide = "A";
      $("pg-capture-side").value = "A";
      $("pg-capture-side").classList.remove("hidden");

      applyCapturedSide("A");
      setStatus(`Captured ${data.run_id} (${data.latency_ms} ms) via ${data.model || "gemini"}.`, false, "");
      refreshHealth();
    } catch (err) {
      if (seq !== state.pgReqSeq) return;
      if (err.name === "AbortError") {
        setStatus("Capture canceled.", true);
      } else {
        showPgError(err.message);
        setStatus(`Capture failed: ${err.message}`, true);
      }
    } finally {
      window.clearInterval(timer);
      if (seq === state.pgReqSeq) {
        inFlight.capture = false;
        $("pg-capture-btn").disabled = false;
        $("pg-capture-btn").textContent = "Capture Live Gemini";
        if ($("pg-cancel-btn")) $("pg-cancel-btn").classList.add("hidden");
        if ($("pg-fork-stage")) $("pg-fork-stage").classList.remove("is-capturing");
      }
    }
  }

  function applyCapturedSide(side) {
    if (!state.pgCapture) return;
    state.pgCaptureSide = side;
    const expectedTool = state.pgCase && state.pgCase.intent !== "ABSTAIN" ? state.pgCase.tool : null;
    const resolved = resolveCapturedSide(state.pgCapture, side, expectedTool);
    state.pgCaptureMeta = resolved;
    state.pgRegressionPack = null;

    if (resolved.kind === "incomplete") {
      // Never reuse stale arguments or treat failed/incomplete capture as abstention!
      state.pgCase.arguments = {};
      $("pg-args").value = "{}";
      $("pg-capture-tag").textContent = `invalid (${resolved.status})`;
      state.pgLastReport = null;
      $("pg-save-reg-btn").disabled = true;
    } else if (resolved.kind === "abstain") {
      state.pgCase.arguments = {};
      $("pg-args").value = "{}";
      $("pg-capture-tag").textContent = "0 calls (completed)";
    } else if (resolved.kind === "multi_call") {
      const firstArgs = resolved.calls[0] && isDict(resolved.calls[0].arguments) ? copy(resolved.calls[0].arguments) : {};
      state.pgCase.arguments = firstArgs;
      $("pg-args").value = pretty(firstArgs);
      $("pg-capture-tag").textContent = `${resolved.calls.length} calls captured`;
    } else {
      state.pgCase.arguments = copy(resolved.calls[0].arguments);
      $("pg-args").value = pretty(state.pgCase.arguments);
      $("pg-capture-tag").textContent = resolved.kind === "wrong_tool" ? `wrong tool: ${resolved.calls[0].name}` : "editable";
    }
    updateProvenancePill();
    runLocalReplay(true);
  }

  async function saveAsRegressionTest() {
    if (!state.pgCase || inFlight.saveReg) return;
    inFlight.saveReg = true;
    const btn = $("pg-save-reg-btn");
    btn.disabled = true;
    btn.textContent = "Generating…";
    try {
      const c = readPlaygroundInputs();
      const isLocalAbstain = !state.pgCapture && c.intent === "ABSTAIN" && Object.keys(c.arguments || {}).length === 0;
      const capA = state.pgCapture && state.pgCapture.captures ? state.pgCapture.captures.A : (
        isLocalAbstain
          ? {
              status: "OK",
              source: "authored_fixture",
              interaction_status: "completed",
            }
          : {
              status: "OK",
              source: "authored_fixture",
              interaction_status: "requires_action",
              tool_calls: [{ id: "local_a", name: c.tool, arguments: c.arguments }],
            }
      );
      const capB = state.pgCapture && state.pgCapture.captures ? (state.pgCapture.captures.B ?? null) : null;
      const body = {
        case_id: state.pgCapture ? state.pgCapture.run_id : `PG_${c.tool.toUpperCase()}`,
        prompt: c.prompt || `Verify ${c.tool}`,
        expected_effect: c.intent,
        expected_tool: c.intent === "ABSTAIN" ? null : c.tool,
        target_arg: c.targetKey,
        target_value: c.expectedTarget === "" ? null : c.expectedTarget,
        tool_choice_mode: state.toolChoice,
        manifest_a: buildSingleToolManifest(c, c.current),
        manifest_b: buildSingleToolManifest(c, c.proposed),
        capture_a: capA,
        capture_b: capB,
      };
      const resp = await fetch("/api/generate-regression", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const { ok, data, errorText } = await readJsonOrError(resp);
      if (!ok) throw new Error(formatErrorDetail(data, errorText));
      state.pgRegressionPack = data;
      downloadFile(data.filename_py, data.python_test_code, "text/x-python;charset=utf-8");
      setStatus(`Generated regression file ${data.filename_py} — download triggered (allow browser downloads if prompted). JSON evidence is also available in the Evidence tab.`);
      renderEvidenceTab();
    } catch (err) {
      showPgError(err.message);
    } finally {
      inFlight.saveReg = false;
      btn.disabled = !state.pgLastReport;
      btn.textContent = "Export Python regression test";
    }
  }

  // ---------- Manifest Audit & 3 Remediation Options ----------
  function loadAuditPreset(kind) {
    const b = state.bootstrap;
    if (!b) return;
    let ma, mb;
    if (kind === "orders") {
      ma = b.manifests.A; mb = b.manifests.B;
    } else if (kind === "ac") {
      ma = b.manifests.A; mb = b.manifests.C;
    } else if (kind === "sms" && b.domains && b.domains.sms && b.domains.sms.manifests) {
      ma = b.domains.sms.manifests.A; mb = b.domains.sms.manifests.B;
    } else if (kind === "banking" && b.domains && b.domains.banking && b.domains.banking.manifests) {
      ma = b.domains.banking.manifests.A; mb = b.domains.banking.manifests.B;
    } else if (kind === "cloud" && b.domains && b.domains.cloud && b.domains.cloud.manifests) {
      ma = b.domains.cloud.manifests.A; mb = b.domains.cloud.manifests.B;
    } else {
      ma = b.manifests.A; mb = b.manifests.B;
    }
    $("manifest-a-input").value = pretty(ma);
    $("manifest-b-input").value = pretty(mb);
    state.auditResult = null;
    state.retestResult = null;
    state.descRemedResult = null;
    state.remediationStale = false;
    $("audit-output").classList.add("hidden");
    renderEvidenceTab();
  }

  async function runManifestAudit() {
    if (inFlight.audit) return;
    let ma, mb;
    try {
      ma = JSON.parse($("manifest-a-input").value);
      mb = JSON.parse($("manifest-b-input").value);
    } catch {
      setStatus("Both manifests must be valid JSON before auditing.", true);
      return;
    }
    if (state.auditAbort) state.auditAbort.abort();
    const ctrl = new AbortController();
    state.auditAbort = ctrl;
    const seq = ++state.auditReqSeq;
    inFlight.audit = true;
    const runLive = $("audit-live-checkbox").checked;
    $("run-audit-btn").disabled = true;
    $("run-audit-btn").textContent = runLive ? "Scanning with Gemini…" : "Analyzing…";
    if ($("audit-cancel-btn")) $("audit-cancel-btn").classList.remove("hidden");
    const t0 = performance.now();
    const timer = window.setInterval(() => {
      setStatus(runLive ? "Running schema diff, semantic scan & blind Gemini probes…" : "Running deterministic compatibility audit…", false, `${Math.round((performance.now() - t0) / 1000)}s`);
    }, 500);

    try {
      const resp = await fetch("/api/audit-custom", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ manifest_a: ma, manifest_b: mb, run_live_probes: runLive, tool_choice_mode: state.toolChoice }),
        signal: ctrl.signal,
      });
      const { ok, data, errorText } = await readJsonOrError(resp);
      if (seq !== state.auditReqSeq) return;
      if (!ok) throw new Error(formatErrorDetail(data, errorText));
      state.auditResult = data;
      state.retestResult = null;
      state.descRemedResult = null;
      state.remediationStale = false;
      state.candidateText = pretty(data.expand_contract_patch.patched_manifest);
      renderAuditOutput();
      renderEvidenceTab();
      setStatus(`Audit complete: ${data.decision} (exit ${data.exit_code}).`);
      refreshHealth();
    } catch (err) {
      if (seq !== state.auditReqSeq) return;
      if (err.name === "AbortError") {
        setStatus("Manifest audit canceled.", true);
      } else {
        setStatus(`Audit failed: ${err.message}`, true);
      }
    } finally {
      window.clearInterval(timer);
      if (seq === state.auditReqSeq) {
        inFlight.audit = false;
        $("run-audit-btn").disabled = false;
        $("run-audit-btn").textContent = "Find breaking changes";
        if ($("audit-cancel-btn")) $("audit-cancel-btn").classList.add("hidden");
      }
    }
  }

  function renderAuditOutput() {
    const out = $("audit-output");
    clearChildren(out);
    const a = state.auditResult;
    if (!a) { out.classList.add("hidden"); return; }
    out.classList.remove("hidden");

    // 0. Visible Stale Alert across ALL remediation tabs
    if (state.remediationStale) {
      const topWarn = el("div", "card stale-warning");
      topWarn.setAttribute("role", "alert");
      topWarn.append(
        el("strong", "", "STALE — inputs or candidate manifest changed"),
        el("span", "", "Previous audit/retest results may no longer match the editor. Retest or re-run audit before exporting."),
      );
      out.appendChild(topWarn);
    }

    // 1. Verdict Summary Card
    const sumCard = el("section", "card");
    const head = el("div", "card-head");
    const left = el("div", "head-title-group");
    const pill = el("span", `status-pill ${a.decision === "PASS_TESTED" ? "status-pass" : a.decision === "HOLD" ? "status-hold" : "status-warn"}`, a.decision);
    left.append(pill, el("h3", "", `Exit ${a.exit_code} · ${a.scan_source}`));
    const cov = a.changed_tool_coverage || {};
    const covLabel = Array.isArray(cov.changed_tools) && cov.changed_tools.length
      ? `Coverage: ${(cov.covered_tools || []).length}/${cov.changed_tools.length} changed tools`
      : "No changed tools";
    head.append(left, el("span", "mono meta-muted", `${a.run_id} · ${covLabel}`));
    sumCard.appendChild(head);
    for (const r of a.reasons || []) sumCard.appendChild(el("p", "meta-muted", r));
    out.appendChild(sumCard);

    // 2. Smallest Failing Example
    if (a.smallest_failing_example) {
      const sf = a.smallest_failing_example;
      const sfCard = el("section", "card");
      sfCard.append(
        el("h3", "", "Smallest failing example"),
        el("p", "meta-muted", `${sf.verdict}${sf.route ? " on " + sf.route : ""} — ${sf.reason || ""}`),
      );
      if (sf.prompt) sfCard.appendChild(el("p", "meta-muted", `Prompt: ${sf.prompt}`));
      if (sf.arguments) {
        sfCard.appendChild(el("pre", "raw-pre", pretty(sf.arguments)));
      }
      out.appendChild(sfCard);
    }

    // 3. Semantic Collisions
    if (Array.isArray(a.semantic_collisions) && a.semantic_collisions.length) {
      const colCard = el("section", "card");
      colCard.appendChild(el("h3", "", "Potential semantic collisions"));
      const list = el("div", "finding-list");
      for (const c of a.semantic_collisions) {
        const row = el("div", "finding-row medium");
        row.appendChild(el("div", "finding-top", `${c.tool_a} ↔ ${c.tool_b} (overlap ${c.overlap_score})`));
        row.appendChild(el("p", "meta-muted", c.reason));
        list.appendChild(row);
      }
      colCard.appendChild(list);
      out.appendChild(colCard);
    }

    // 4. Deterministic + Advisory Findings
    const fCard = el("section", "card");
    fCard.appendChild(el("h3", "", `Findings (${(a.findings || []).length})`));
    const fl = el("div", "finding-list");
    for (const f of a.findings || []) {
      const row = el("div", `finding-row ${String(f.severity || "").toLowerCase()}`);
      const top = el("div", "finding-top");
      top.append(el("span", "status-pill status-neutral", f.severity), el("span", "mono", f.tool_name), el("span", "meta-muted", `${f.category} · ${f.source}`));
      row.append(top, el("p", "", f.summary));
      if (f.failing_payload) row.appendChild(el("pre", "raw-pre", pretty(f.failing_payload)));
      fl.appendChild(row);
    }
    fCard.appendChild(fl);
    out.appendChild(fCard);

    // 5. Three Remediation Options
    const rCard = el("section", "card");
    rCard.appendChild(el("h3", "", "Remediation options"));
    const tabs = el("div", "remed-tabs");
    for (const [key, label] of [["description", "1. Improve descriptions"], ["expand", "2. Expand-and-Contract"], ["pin", "3. Simulate version pinning"]]) {
      const b = el("button", `btn btn-sm ${state.remedTab === key ? "btn-primary" : "btn-outline"}`, label);
      b.type = "button";
      b.addEventListener("click", () => { state.remedTab = key; renderAuditOutput(); });
      tabs.appendChild(b);
    }
    rCard.appendChild(tabs);

    if (state.remedTab === "description") {
      rCard.appendChild(el("p", "meta-muted", "Asserts inputSchema stays unchanged and evaluates untouched holdout probes before accepting."));
      const btn = el("button", "btn btn-outline btn-sm", inFlight.descRemed ? "Evaluating…" : "Propose & evaluate description patch");
      btn.type = "button";
      btn.disabled = inFlight.descRemed;
      btn.addEventListener("click", runDescriptionRemediation);
      rCard.appendChild(btn);
      if (state.descRemedResult) {
        const dr = state.descRemedResult;
        rCard.append(
          el("div", "finding-top", `Status: ${dr.status} · Schema unchanged: ${dr.schema_unchanged}`),
          el("p", "meta-muted", dr.reasoning),
          el("pre", "raw-pre", dr.exact_diff || dr.proposed_description),
        );
      }
    } else if (state.remedTab === "expand") {
      const warn = el("div", `finding-row medium${state.remediationStale ? "" : " hidden"}`);
      warn.id = "remed-stale-banner";
      warn.setAttribute("role", "alert");
      warn.appendChild(el("strong", "", "STALE — candidate edited after last retest. Retest required before exporting."));
      rCard.appendChild(warn);

      rCard.appendChild(el("p", "meta-muted", "Edit the candidate JSON below. Any edit immediately clears the previous retest status and disables stale exports."));
      const ta = el("textarea", "json-editor");
      ta.rows = 10;
      ta.spellcheck = false;
      ta.setAttribute("aria-label", "Remediation candidate manifest JSON");
      ta.value = state.candidateText;
      rCard.appendChild(ta);

      const actRow = el("div", "export-btn-row");
      const retestBtn = el("button", "btn btn-primary btn-sm", inFlight.retest ? "Retesting…" : "Retest candidate");
      retestBtn.type = "button";
      retestBtn.disabled = inFlight.retest;
      retestBtn.addEventListener("click", runCandidateRetest);
      actRow.appendChild(retestBtn);
      rCard.appendChild(actRow);

      const retestBox = el("div", "");
      retestBox.id = "remed-retest-box";
      retestBox.setAttribute("aria-live", "polite");
      if (state.retestResult) {
        const rt = state.retestResult;
        const bv = rt.behavioral_verification || {};
        const box = el("div", `finding-row ${rt.decision === "PASS_TESTED" ? "" : "medium"}`);
        box.append(
          el("div", "finding-top", `Retest: ${rt.decision} · Behavioral: ${bv.status} (${bv.replay_count} replays)`),
          el("p", "meta-muted", `Schema valid: ${rt.schema_validation.candidate_schemas_valid} · Legacy samples valid: ${rt.schema_validation.legacy_samples_valid} · Contract breaks: ${rt.contract_compatibility.break_count}`),
        );
        retestBox.appendChild(box);
      }
      rCard.appendChild(retestBox);

      ta.addEventListener("input", () => {
        state.candidateText = ta.value;
        state.auditEditVersion++;
        state.retestResult = null;
        state.remediationStale = true;
        warn.classList.remove("hidden");
        clearChildren(retestBox);
        renderEvidenceTab();
      });
    } else {
      rCard.appendChild(el("p", "meta-muted", "Isolate cross-version routes immediately while migrating tool callers without downtime."));
      const pinJump = el("button", "btn btn-primary btn-sm", "Open Playground with Version Pinning ON →");
      pinJump.type = "button";
      pinJump.addEventListener("click", () => {
        state.pin = true;
        syncPinButtons();
        runLocalReplay(true);
        switchTab("playground");
      });
      rCard.appendChild(pinJump);
    }

    out.appendChild(rCard);
  }

  async function runDescriptionRemediation() {
    if (inFlight.descRemed || !state.auditResult) return;
    let ma, mb;
    try { ma = JSON.parse($("manifest-a-input").value); mb = JSON.parse($("manifest-b-input").value); } catch { return; }
    const seq = ++state.descRemedSeq;
    const reqEditVer = state.auditEditVersion;
    inFlight.descRemed = true;
    renderAuditOutput();
    try {
      const resp = await fetch("/api/remediate-description", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ manifest_a: ma, manifest_b: mb, run_live_eval: $("audit-live-checkbox").checked, tool_choice_mode: state.toolChoice }),
      });
      const { ok, data, errorText } = await readJsonOrError(resp);
      if (seq !== state.descRemedSeq || reqEditVer !== state.auditEditVersion) return;
      if (!ok) throw new Error(formatErrorDetail(data, errorText));
      state.descRemedResult = data;
      setStatus(`Description remediation: ${data.status} (schema_unchanged=${data.schema_unchanged}).`);
    } catch (err) {
      if (seq !== state.descRemedSeq) return;
      setStatus(`Description remediation failed: ${err.message}`, true);
    } finally {
      if (seq === state.descRemedSeq) {
        inFlight.descRemed = false;
        renderAuditOutput();
      }
    }
  }

  async function runCandidateRetest() {
    if (inFlight.retest) return;
    let ma, cand;
    try {
      ma = JSON.parse($("manifest-a-input").value);
      cand = JSON.parse(state.candidateText);
    } catch {
      setStatus("Candidate JSON is invalid. Fix syntax before retesting.", true);
      return;
    }
    const seq = ++state.retestSeq;
    const reqEditVer = state.auditEditVersion;
    inFlight.retest = true;
    renderAuditOutput();
    try {
      const resp = await fetch("/api/retest-remediation", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ manifest_a: ma, candidate_manifest: cand, run_live_probes: $("audit-live-checkbox").checked, tool_choice_mode: state.toolChoice }),
      });
      const { ok, data, errorText } = await readJsonOrError(resp);
      if (seq !== state.retestSeq || reqEditVer !== state.auditEditVersion) return;
      if (!ok) throw new Error(formatErrorDetail(data, errorText));
      state.retestResult = data;
      state.remediationStale = false;
      setStatus(`Candidate retest complete: ${data.decision} (behavioral=${data.behavioral_verification.status}).`);
      renderEvidenceTab();
    } catch (err) {
      if (seq !== state.retestSeq) return;
      setStatus(`Retest failed: ${err.message}`, true);
    } finally {
      if (seq === state.retestSeq) {
        inFlight.retest = false;
        renderAuditOutput();
      }
    }
  }

  // ---------- Test Suite (Strict 0/16 Live Isolation) ----------
  function getSuiteData() {
    const sk = storeKey();
    if (state.source === "fixture") {
      return state.bootstrap ? state.bootstrap.fixtures[state.pair] : null;
    }
    return state.liveSuitesByKey[sk] || null;
  }

  function renderSuite() {
    const b = state.bootstrap;
    if (!b) return;
    document.querySelectorAll("#suite-source-toggle .seg-btn").forEach((btn) => {
      const on = btn.dataset.source === state.source;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
    syncPairButtons();
    syncPinButtons();

    const sk = storeKey();
    const liveCases = state.liveCasesByKey[sk] || {};
    const liveSuite = state.liveSuitesByKey[sk] || null;
    const isLive = state.source === "live";

    const pill = $("suite-decision-pill");
    const cov = $("suite-coverage-text");
    const reason = $("suite-reason-text");

    if (isLive) {
      const runCount = Object.keys(liveCases).length;
      if (liveSuite && liveSuite.summary) {
        const s = liveSuite.summary;
        pill.className = `status-pill ${s.decision === "PASS_TESTED" ? "status-pass" : s.decision === "HOLD" ? "status-hold" : "status-warn"}`;
        pill.textContent = state.pin ? `${s.decision} (PINNED VIEW)` : s.decision;
        cov.textContent = `${s.total_cases}/16 live cases · ${s.forbidden_writes} forbidden writes · ${s.total_latency_ms} ms`;
        reason.textContent = (liveSuite.reasons || [])[0] || "";
      } else {
        pill.className = "status-pill status-warn";
        pill.textContent = "UNVERIFIED";
        cov.textContent = `${runCount}/16 live cases · ${runCount ? "Suite summary invalidated — rerun all 16" : "Not yet run"}`;
        reason.textContent = "Authored fixtures are never shown in Live Gemini mode.";
      }
    } else {
      const fx = b.fixtures[state.pair];
      const s = fx.summary;
      pill.className = `status-pill ${s.decision === "PASS_TESTED" ? "status-pass" : "status-hold"}`;
      pill.textContent = state.pin ? `${s.decision} · FIXTURE (PINNED VIEW)` : `${s.decision} · FIXTURE`;
      cov.textContent = `16/16 baseline fixtures · ${s.forbidden_writes} forbidden writes caught · 0 ms (offline)`;
      reason.textContent = "Baseline fixtures only. Switch to Live Gemini to run real API evaluations.";
    }

    const tbody = $("suite-tbody");
    clearChildren(tbody);
    const fxMap = Object.fromEntries(b.fixtures[state.pair].cases.map((c) => [c.case_id, c]));
    const q = state.suiteSearch.trim().toLowerCase();
    let shown = 0;

    for (const req of b.requests) {
      const cid = req.id;
      const rowData = isLive ? liveCases[cid] : fxMap[cid];
      const verdict = rowData ? rowData.mixed_decision : "UNTESTED";

      if (state.suiteFilter === "HOLD" && verdict !== "HOLD") continue;
      if (state.suiteFilter === "PASS" && verdict !== "PASS_TESTED") continue;
      if (state.suiteFilter === "UNTESTED" && verdict !== "UNTESTED") continue;
      if (["EN", "TE", "HI", "TE-EN"].includes(state.suiteFilter) && req.language !== state.suiteFilter) continue;
      if (q && !`${cid} ${req.language} ${req.prompt} ${req.expected_tool || ""}`.toLowerCase().includes(q)) continue;

      shown++;
      const tr = el("tr");
      if (state.pin) tr.classList.add("is-pinned");

      const openRow = () => {
        state.caseId = cid;
        state.exampleKey = "ecommerce";
        state.traceId = null;
        $("example-select").value = "ecommerce";
        const ex = copy(BUILTIN_EXAMPLES.ecommerce);
        ex.prompt = req.prompt;
        ex.intent = req.expected_effect;
        ex.expectedTarget = req.order_id || "HYD-047";
        let capturedArgs = null;
        if (rowData && rowData.captures && rowData.captures.A) {
          const capA = rowData.captures.A;
          const calls = Array.isArray(capA.tool_calls) ? capA.tool_calls : (capA.tool_call ? [capA.tool_call] : []);
          if (calls.length === 1 && isDict(calls[0].arguments)) capturedArgs = copy(calls[0].arguments);
          if (calls.length === 0 && req.expected_effect === "ABSTAIN") capturedArgs = {};
        }
        ex.arguments = capturedArgs || (req.expected_effect === "ABSTAIN" ? {} : { order_id: ex.expectedTarget, action_code: "0" });
        if (state.pair === "AC") ex.proposed = copy(ex.current);
        const keepLive = !!(rowData && rowData.source === "live");
        renderQuickPrompts(BUILTIN_EXAMPLES.ecommerce.samples || []);
        loadPlaygroundCase(
          ex,
          keepLive ? "live" : "example",
          keepLive ? "Live Gemini capture" : "Authored example",
          false,
          keepLive ? { capture: rowData, originCase: copy(ex), side: "A", handoff: null } : null,
        );
        switchTab("playground");
      };

      const idTd = el("td", "mono");
      const idBtn = el("button", "id-link-btn", cid);
      idBtn.type = "button";
      idBtn.setAttribute("aria-label", `Inspect case ${cid} in Playground`);
      idBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        openRow();
      });
      idTd.appendChild(idBtn);
      tr.appendChild(idTd);
      tr.appendChild(el("td", "", req.language));
      tr.appendChild(el("td", "", req.expected_effect));
      tr.appendChild(el("td", "", req.prompt));
      tr.appendChild(el("td", "mono", req.expected_tool || "—"));
      tr.appendChild(el("td", "mono", rowData ? rowData.proof.status : "—"));
      const vTd = el("td");
      const vCls = verdict === "PASS_TESTED" ? "status-pass" : verdict === "HOLD" ? "status-hold" : "status-warn";
      vTd.appendChild(el("span", `status-pill ${vCls}`, state.pin && verdict !== "UNTESTED" ? `${verdict} · PINNED` : verdict));
      tr.appendChild(vTd);
      tr.appendChild(el("td", "col-num mono", rowData && rowData.source === "live" ? `${rowData.latency_ms} ms` : "0 ms"));

      const actTd = el("td");
      const runOneBtn = el("button", "btn btn-outline btn-sm", "Run live");
      runOneBtn.type = "button";
      runOneBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const reqPair = state.pair;
        const reqTc = state.toolChoice;
        const reqKey = storeKey(reqPair, reqTc);
        runOneBtn.disabled = true;
        runOneBtn.textContent = "Running…";
        try {
          const resp = await fetch("/api/compare", {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({ case_id: cid, pair: reqPair, tool_choice_mode: reqTc }),
          });
          const { ok, data, errorText } = await readJsonOrError(resp);
          if (!ok) throw new Error(formatErrorDetail(data, errorText));
          if (!state.liveCasesByKey[reqKey]) state.liveCasesByKey[reqKey] = {};
          state.liveCasesByKey[reqKey][cid] = data;
          // Invalidate cached suite summary for THAT exact key so totals can never go stale
          delete state.liveSuitesByKey[reqKey];
          if (state.pair === reqPair && state.toolChoice === reqTc) {
            state.source = "live";
            renderSuite();
          }
          renderEvidenceTab();
          setStatus(`Ran live case ${cid} on ${reqPair}:${reqTc} (${data.mixed_decision}, ${data.latency_ms} ms). Cached suite summary cleared.`);
          refreshHealth();
        } catch (err) {
          setStatus(`Case ${cid} live run failed: ${err.message}`, true);
        } finally {
          runOneBtn.disabled = false;
          runOneBtn.textContent = "Run live";
        }
      });
      actTd.appendChild(runOneBtn);
      tr.appendChild(actTd);

      tr.addEventListener("click", (e) => {
        if (e.target && e.target.closest && e.target.closest("button, a")) return;
        openRow();
      });
      tbody.appendChild(tr);
    }
    $("suite-counts").textContent = `${shown} of ${b.requests.length} rows`;
  }

  async function runLiveSuite() {
    if (inFlight.suite) return;
    if (state.suiteAbort) state.suiteAbort.abort();
    const ctrl = new AbortController();
    state.suiteAbort = ctrl;
    const seq = ++state.suiteReqSeq;
    const sk = storeKey();
    inFlight.suite = true;
    state.source = "live";
    $("run-suite-btn").disabled = true;
    $("run-suite-btn").textContent = "Running 16 cases…";
    if ($("suite-cancel-btn")) $("suite-cancel-btn").classList.remove("hidden");
    const t0 = performance.now();
    const timer = window.setInterval(() => {
      setStatus(`Running live 16-case suite (${state.pair}, ${state.toolChoice})…`, false, `${Math.round((performance.now() - t0) / 1000)}s`);
    }, 500);

    try {
      const resp = await fetch("/api/suite", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ pair: state.pair, tool_choice_mode: state.toolChoice }),
        signal: ctrl.signal,
      });
      const { ok, data, errorText } = await readJsonOrError(resp);
      if (seq !== state.suiteReqSeq) return;
      if (!ok) throw new Error(formatErrorDetail(data, errorText));
      state.liveSuitesByKey[sk] = data;
      const caseMap = {};
      for (const c of data.cases || []) caseMap[c.case_id] = c;
      state.liveCasesByKey[sk] = caseMap;
      renderSuite();
      renderEvidenceTab();
      setStatus(`Live suite complete: ${data.summary.decision} (${data.summary.total_cases}/16 cases).`);
      refreshHealth();
    } catch (err) {
      if (seq !== state.suiteReqSeq) return;
      if (err.name === "AbortError") {
        setStatus("Live suite run canceled.", true);
      } else {
        setStatus(`Live suite failed: ${err.message}`, true);
      }
    } finally {
      window.clearInterval(timer);
      if (seq === state.suiteReqSeq) {
        inFlight.suite = false;
        $("run-suite-btn").disabled = false;
        $("run-suite-btn").textContent = "Run all 16 live";
        if ($("suite-cancel-btn")) $("suite-cancel-btn").classList.add("hidden");
      }
    }
  }

  // ---------- Evidence Tab ----------
  function renderEvidenceTab() {
    $("evidence-stale-banner").classList.toggle("hidden", !state.remediationStale);

    // Playground
    const isLiveCap = !!(state.pgCapture && state.pgSourceKind === "live");
    $("ev-pg-pill").textContent = isLiveCap
      ? "LIVE"
      : (state.pgCapture
        ? state.pgSourceKind.toUpperCase()
        : (state.pgHasReplayed ? state.pgSourceKind.toUpperCase() : (state.pgSourceKind === "edited" ? "STALE" : "READY")));
    $("ev-pg-pill").className = `status-pill ${isLiveCap ? "status-pass" : (state.pgSourceKind === "edited" || state.pgSourceKind === "unverified" || state.pgSourceKind === "deterministic" ? "status-warn" : "status-neutral")}`;
    $("ev-pg-desc").textContent = state.pgCapture
      ? `Captured run ${state.pgCapture.run_id} (${state.pgCapture.source}${state.pgCapture.model ? ` · ${state.pgCapture.model}` : ""}).`
      : (state.pgSourceKind === "edited" && !state.pgLastReport
        ? "Inputs edited — replay in Playground to refresh exportable evidence."
        : "Replay or capture in Playground to export JSON traces or standalone regression tests.");
    $("ev-dl-trace-btn").disabled = !state.pgLastReport;
    $("ev-dl-pg-py-btn").disabled = !state.pgRegressionPack;
    $("ev-dl-pg-json-btn").disabled = !state.pgRegressionPack;

    // Manifest Audit — prefer latest passing retest audit export when available!
    const activeAuditObj = (!state.remediationStale && state.retestResult && state.retestResult.audit) ? state.retestResult.audit : state.auditResult;
    const auditUsable = !!activeAuditObj && !state.remediationStale && !!activeAuditObj.export;
    $("ev-audit-pill").textContent = state.remediationStale ? "STALE" : (activeAuditObj ? activeAuditObj.decision : "NOT RUN");
    $("ev-audit-pill").className = `status-pill ${state.remediationStale ? "status-warn" : (activeAuditObj && activeAuditObj.decision === "PASS_TESTED" ? "status-pass" : activeAuditObj && activeAuditObj.decision === "HOLD" ? "status-hold" : "status-neutral")}`;
    $("ev-audit-desc").textContent = state.remediationStale
      ? "Disabled until candidate manifest is retested."
      : (activeAuditObj ? `Run ${activeAuditObj.run_id} · ${activeAuditObj.scan_source}${state.retestResult ? " (retested candidate)" : ""}` : "Run Manifest Audit to unlock SARIF & PR Markdown exports.");
    $("ev-dl-audit-json-btn").disabled = !auditUsable;
    $("ev-dl-audit-md-btn").disabled = !auditUsable;
    $("ev-dl-audit-sarif-btn").disabled = !auditUsable;

    // Test Suite
    const suiteData = getSuiteData();
    const liveRunCount = Object.keys(state.liveCasesByKey[storeKey()] || {}).length;
    $("ev-suite-pill").textContent = state.source === "live"
      ? (suiteData ? suiteData.summary.decision : (liveRunCount > 0 && liveRunCount < 16 ? `PARTIAL (${liveRunCount}/16)` : "NOT RUN"))
      : "FIXTURE";
    const suiteUsable = !!suiteData && !!(suiteData.export || (suiteData.gate && suiteData.gate.export));
    $("ev-dl-suite-json-btn").disabled = !suiteUsable;
    $("ev-dl-suite-md-btn").disabled = !suiteUsable;
    $("ev-dl-suite-sarif-btn").disabled = !suiteUsable;

    // Preview
    const previewObj = state.pgLastReport || (auditUsable ? activeAuditObj.export : (suiteUsable ? (suiteData.export || suiteData.gate.export) : null));
    $("ev-preview-label").textContent = state.pgLastReport ? "Playground replay JSON" : (auditUsable ? activeAuditObj.run_id : (suiteUsable ? `${state.pair} suite` : "None"));
    $("ev-preview-pre").textContent = previewObj ? pretty(previewObj) : "No verified evidence recorded yet.";
    if ($("ev-copy-preview-btn")) $("ev-copy-preview-btn").disabled = !previewObj;
  }

  // ---------- Event Wiring ----------
  function bindEvents() {
    const tabBtns = [...document.querySelectorAll(".htab-btn")];
    tabBtns.forEach((btn, idx) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      btn.addEventListener("keydown", (e) => {
        let nextIdx = -1;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabBtns.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabBtns.length) % tabBtns.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = tabBtns.length - 1;
        if (nextIdx >= 0) {
          e.preventDefault();
          tabBtns[nextIdx].focus();
          switchTab(tabBtns[nextIdx].dataset.tab);
        }
      });
    });

    $("settings-btn").addEventListener("click", () => {
      const dr = $("settings-drawer");
      const open = dr.classList.toggle("hidden") === false;
      $("settings-btn").setAttribute("aria-expanded", open ? "true" : "false");
    });

    $("byok-save-btn").addEventListener("click", () => {
      state.byokKey = $("byok-input").value.trim();
      $("byok-status").textContent = state.byokKey ? "BYOK key loaded in memory for this tab only." : "Cleared — using server env key.";
    });
    $("byok-clear-btn").addEventListener("click", () => {
      state.byokKey = "";
      $("byok-input").value = "";
      $("byok-status").textContent = "Cleared — using server env key.";
    });

    document.querySelectorAll("#tool-choice-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.toolChoice = btn.dataset.tc;
        document.querySelectorAll("#tool-choice-toggle .seg-btn").forEach((b) => {
          const on = b === btn;
          b.classList.toggle("active", on);
          b.setAttribute("aria-pressed", on ? "true" : "false");
        });
        syncUrl();
        renderSuite();
      });
    });

    $("copy-link-btn").addEventListener("click", async () => {
      syncUrl();
      try {
        await navigator.clipboard.writeText(window.location.href);
        flashCopiedButton($("copy-link-btn"), "Copied ✓");
        setStatus("Deep link copied to clipboard.");
      } catch {
        setStatus("Could not access clipboard; copy the URL from your address bar.", true);
      }
    });

    if ($("ev-copy-preview-btn")) {
      $("ev-copy-preview-btn").addEventListener("click", async () => {
        const text = $("ev-preview-pre") ? $("ev-preview-pre").textContent : "";
        if (!text || $("ev-copy-preview-btn").disabled) return;
        try {
          await navigator.clipboard.writeText(text);
          flashCopiedButton($("ev-copy-preview-btn"), "Copied ✓");
          setStatus("Evidence JSON copied to clipboard.");
        } catch {
          setStatus("Could not access clipboard; use Download instead.", true);
        }
      });
    }

    $("example-select").addEventListener("change", () => {
      const val = $("example-select").value;
      if (val !== "custom") loadPlaygroundExample(val);
    });
    document.querySelectorAll("#pg-scenario-strip .scenario-card").forEach((card) => {
      card.addEventListener("click", () => {
        const key = card.dataset.example;
        if (key && BUILTIN_EXAMPLES[key]) {
          loadPlaygroundExample(key);
        }
      });
    });
    $("goto-audit-btn").addEventListener("click", () => switchTab("audit"));

    document.querySelectorAll("#pg-pair-toggle .seg-btn, #suite-pair-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const isPgBtn = !!btn.closest("#pg-pair-toggle");
        if (isPgBtn && state.exampleKey === "custom") return;
        state.pair = btn.dataset.pair;
        syncPairButtons();
        if (state.exampleKey && BUILTIN_EXAMPLES[state.exampleKey] && state.pgCase) {
          const nextProposed = state.pair === "AC" ? copy(state.pgCase.current) : copy(BUILTIN_EXAMPLES[state.exampleKey].proposed);
          state.pgCase.proposed = nextProposed;
          if (state.pgBase) state.pgBase.proposed = copy(nextProposed);
          if (state.pgCapture || state.traceId) {
            detachLiveCapture(state.pair === "AC" ? "Switched to v1 → v3" : "Switched to v1 → v2");
          } else {
            updateProvenancePill();
          }
          drawMappingTable();
          runLocalReplay(true);
        }
        renderSuite();
        syncUrl();
      });
    });

    $("pg-capture-btn").addEventListener("click", captureWithGemini);
    if ($("pg-cancel-btn")) {
      $("pg-cancel-btn").addEventListener("click", () => {
        if (state.pgAbort) state.pgAbort.abort();
      });
    }
    if ($("audit-cancel-btn")) {
      $("audit-cancel-btn").addEventListener("click", () => {
        if (state.auditAbort) state.auditAbort.abort();
      });
    }
    if ($("suite-cancel-btn")) {
      $("suite-cancel-btn").addEventListener("click", () => {
        if (state.suiteAbort) state.suiteAbort.abort();
      });
    }
    $("pg-replay-btn").addEventListener("click", () => {
      runLocalReplay(true);
      if (state.pgHasReplayed && window.innerWidth <= 1080) {
        $("pg-output-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
    $("pg-capture-side").addEventListener("change", () => applyCapturedSide($("pg-capture-side").value));
    $("pg-save-reg-btn").addEventListener("click", saveAsRegressionTest);
    if ($("pg-align-map-btn")) {
      $("pg-align-map-btn").addEventListener("click", () => {
        if (!state.pgCase) return;
        state.pgCase.proposed = copy(state.pgCase.current);
        state.pgRegressionPack = null;
        drawMappingTable();
        updateProvenancePill();
        runLocalReplay(true);
      });
    }
    $("pg-restore-map-btn").addEventListener("click", () => {
      if (!state.pgBase) return;
      state.pgCase.proposed = copy(state.pgBase.proposed);
      drawMappingTable();
      updateProvenancePill();
      runLocalReplay(true);
    });

    // Pinning NEVER clears live run_id / source / model / latency / usage!
    for (const id of ["pg-pin-btn", "suite-pin-toggle"]) {
      $(id).addEventListener("click", () => {
        state.pin = !state.pin;
        syncPinButtons();
        if (state.pgCase) runLocalReplay(true);
        renderSuite();
        renderEvidenceTab();
        syncUrl();
      });
    }

    // Editing prompt instructs user to Capture Live Gemini; editing JSON/intent/target detaches live badge honestly
    $("pg-prompt").addEventListener("input", () => {
      detachLiveCapture("Edited prompt", true);
    });
    for (const id of ["pg-args", "pg-intent", "pg-target"]) {
      $(id).addEventListener("input", () => {
        detachLiveCapture("Edited call", false);
        try {
          JSON.parse($("pg-args").value);
          runLocalReplay(false);
        } catch {
          /* wait for valid JSON or explicit Replay Packet click */
        }
      });
    }

    // Import dialog
    $("open-import-btn").addEventListener("click", () => {
      $("import-error").classList.add("hidden");
      $("import-json-input").value = state.pgCase ? pretty(state.pgCase) : "";
      $("import-dialog").showModal();
    });
    $("import-close-btn").addEventListener("click", () => $("import-dialog").close());
    $("import-file-input").addEventListener("change", async () => {
      const f = $("import-file-input").files && $("import-file-input").files[0];
      if (!f) return;
      if (f.size > 100000) {
        $("import-error").textContent = "Choose a JSON file under 100 KB.";
        $("import-error").classList.remove("hidden");
        return;
      }
      $("import-json-input").value = await f.text();
    });
    $("import-form").addEventListener("submit", (e) => {
      e.preventDefault();
      try {
        const parsed = JSON.parse($("import-json-input").value);
        const unpacked = unpackImportedCase(parsed);
        state.traceId = null;
        state.exampleKey = "custom";
        $("example-opt-custom").hidden = false;
        $("example-select").value = "custom";
        renderQuickPrompts([]);
        loadPlaygroundCase(unpacked, "imported", parsed && parsed.schema_version === "toolclash.regression.v1" ? "Imported regression" : "Imported case");
        $("import-dialog").close();
      } catch (err) {
        $("import-error").textContent = err.message;
        $("import-error").classList.remove("hidden");
      }
    });

    // Manifest Audit
    $("run-audit-btn").addEventListener("click", runManifestAudit);
    $("audit-preset-orders").addEventListener("click", () => loadAuditPreset("orders"));
    $("audit-preset-sms").addEventListener("click", () => loadAuditPreset("sms"));
    $("audit-preset-banking").addEventListener("click", () => loadAuditPreset("banking"));
    $("audit-preset-cloud").addEventListener("click", () => loadAuditPreset("cloud"));
    $("audit-preset-ac").addEventListener("click", () => loadAuditPreset("ac"));
    for (const [fileId, taId] of [["upload-a", "manifest-a-input"], ["upload-b", "manifest-b-input"]]) {
      $(fileId).addEventListener("change", async () => {
        const f = $(fileId).files && $(fileId).files[0];
        if (!f) return;
        $(taId).value = await f.text();
        state.auditEditVersion++;
        if (state.auditResult) {
          state.remediationStale = true;
          state.retestResult = null;
          renderAuditOutput();
          renderEvidenceTab();
        }
      });
      $(taId).addEventListener("input", () => {
        state.auditEditVersion++;
        if (state.auditResult) {
          state.remediationStale = true;
          state.retestResult = null;
          renderAuditOutput();
          renderEvidenceTab();
        }
      });
    }

    // Test Suite
    document.querySelectorAll("#suite-source-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.source = btn.dataset.source;
        renderSuite();
        renderEvidenceTab();
        syncUrl();
      });
    });
    $("run-suite-btn").addEventListener("click", runLiveSuite);
    $("suite-search").addEventListener("input", () => {
      state.suiteSearch = $("suite-search").value;
      renderSuite();
    });
    document.querySelectorAll("#suite-filters .chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.suiteFilter = btn.dataset.filter;
        document.querySelectorAll("#suite-filters .chip-btn").forEach((b) => {
          const on = b === btn;
          b.classList.toggle("active", on);
          b.setAttribute("aria-pressed", on ? "true" : "false");
        });
        renderSuite();
      });
    });

    // Evidence downloads
    $("ev-dl-trace-btn").addEventListener("click", () => {
      if (state.pgLastReport) downloadFile(`toolclash-replay-${state.pgCase.tool}.json`, pretty(state.pgLastReport), "application/json");
    });
    $("ev-dl-pg-py-btn").addEventListener("click", () => {
      if (state.pgRegressionPack) downloadFile(state.pgRegressionPack.filename_py, state.pgRegressionPack.python_test_code, "text/x-python;charset=utf-8");
    });
    $("ev-dl-pg-json-btn").addEventListener("click", () => {
      if (state.pgRegressionPack) downloadFile(state.pgRegressionPack.filename_json, pretty(state.pgRegressionPack.evidence_json), "application/json");
    });
    const getExportableAudit = () => (!state.remediationStale && state.retestResult && state.retestResult.audit) ? state.retestResult.audit : state.auditResult;
    $("ev-dl-audit-json-btn").addEventListener("click", () => {
      const a = getExportableAudit();
      if (a && !state.remediationStale && a.export) downloadFile(`toolclash-audit-${a.run_id}.json`, pretty(a.export), "application/json");
    });
    $("ev-dl-audit-md-btn").addEventListener("click", () => {
      const a = getExportableAudit();
      if (a && !state.remediationStale && a.export) downloadFile(`toolclash-audit-${a.run_id}.md`, a.export.pr_markdown, "text/markdown");
    });
    $("ev-dl-audit-sarif-btn").addEventListener("click", () => {
      const a = getExportableAudit();
      if (a && !state.remediationStale && a.export) downloadFile(`toolclash-audit-${a.run_id}.sarif.json`, pretty(a.export.sarif), "application/json");
    });
    $("ev-dl-suite-json-btn").addEventListener("click", () => {
      const s = getSuiteData();
      const exp = s && (s.export || (s.gate && s.gate.export));
      if (exp) downloadFile(`toolclash-suite-${state.pair}.json`, pretty(exp), "application/json");
    });
    $("ev-dl-suite-md-btn").addEventListener("click", () => {
      const s = getSuiteData();
      const exp = s && (s.export || (s.gate && s.gate.export));
      if (exp) downloadFile(`toolclash-suite-${state.pair}.md`, exp.pr_markdown, "text/markdown");
    });
    $("ev-dl-suite-sarif-btn").addEventListener("click", () => {
      const s = getSuiteData();
      const exp = s && (s.export || (s.gate && s.gate.export));
      if (exp) downloadFile(`toolclash-suite-${state.pair}.sarif.json`, pretty(exp.sarif), "application/json");
    });
  }

  async function init() {
    // Capture ?trace= BEFORE syncUrl()/loadPlaygroundExample() can overwrite window.location.search!
    const traceParam = new URLSearchParams(window.location.search).get("trace");
    readUrlParams();
    bindEvents();
    syncPairButtons();
    syncPinButtons();
    document.querySelectorAll("#tool-choice-toggle .seg-btn").forEach((b) => {
      const on = b.dataset.tc === state.toolChoice;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    loadPlaygroundExample(state.exampleKey);
    if (traceParam && $("panel-playground")) {
      $("panel-playground").classList.add("trace-loading");
      $("pg-verdict-title").textContent = "Loading captured shopping trace…";
    }
    switchTab(state.tab, true);

    try {
      const resp = await fetch("/api/bootstrap");
      const { ok, data } = await readJsonOrError(resp);
      if (ok && data) {
        state.bootstrap = data;
        if (data.shop_url && $("shop-link")) {
          $("shop-link").href = data.shop_url;
          $("shop-link").classList.remove("hidden");
        }
        $("manifest-a-input").value = pretty(data.manifests.A);
        $("manifest-b-input").value = pretty(data.manifests.B);
        renderSuite();
        renderEvidenceTab();
      }
    } catch {
      setStatus("Could not load bootstrap data from backend.", true);
    }

    // Load opaque short-lived handoff trace if linked via ?trace=<id>
    if (traceParam) {
      await loadHandoffTrace(traceParam);
    }
    refreshHealth();
  }

  function buildHandoffState(data) {
    if (!isDict(data)) throw new Error("Invalid trace payload.");
    const ma = data.manifest_a;
    const mb = data.manifest_b;
    const capA = data.capture_a;
    const listA = Array.isArray(ma) ? ma : (ma && Array.isArray(ma.tools) ? ma.tools : []);
    const listB = Array.isArray(mb) ? mb : (mb && Array.isArray(mb.tools) ? mb.tools : []);
    const calls = capA && Array.isArray(capA.tool_calls)
      ? capA.tool_calls
      : (capA && isDict(capA.tool_call) ? [capA.tool_call] : []);

    const expectedToolName = (typeof data.expected_tool === "string" && data.expected_tool.trim())
      || (calls[0] && typeof calls[0].name === "string" ? calls[0].name.trim() : "");
    if (!expectedToolName) {
      throw new Error("Trace is missing expected_tool and contains no tool call name to match.");
    }

    const matchesA = listA.filter((t) => t && t.name === expectedToolName);
    const matchesB = listB.filter((t) => t && t.name === expectedToolName);
    const toolA = matchesA.length === 1 ? matchesA[0] : null;
    const toolB = matchesB.length === 1 ? matchesB[0] : null;
    if (!toolA || !toolB || !toolA.x_effect_contract || !toolB.x_effect_contract) {
      throw new Error(`Trace manifests are missing unambiguous x_effect_contract for tool '${expectedToolName}'.`);
    }

    const ecA = toolA.x_effect_contract;
    const ecB = toolB.x_effect_contract;
    if (!ecA.discriminator || !isDict(ecA.mapping) || !isDict(ecB.mapping)) {
      throw new Error("Trace x_effect_contract must declare discriminator and mapping objects.");
    }
    const toMap = (m) => Object.fromEntries(Object.entries(m).map(([k, v]) => [k, [v.effect, v.operation]]));
    const firstArgs = calls[0] && isDict(calls[0].arguments) ? copy(calls[0].arguments) : {};

    const targetKey = data.target_arg || "sku_id";
    const hasVal = (v) => v !== undefined && v !== null && v !== "";
    const expectedTarget = hasVal(data.target_value)
      ? data.target_value
      : (hasVal(firstArgs[targetKey]) ? firstArgs[targetKey] : "");

    const intent = ["READ", "WRITE", "ABSTAIN", "UNKNOWN"].includes(data.expected_effect)
      ? data.expected_effect
      : "UNKNOWN";

    const unpacked = {
      tool: toolA.name,
      selector: ecA.discriminator,
      targetKey,
      expectedTarget,
      intent,
      prompt: data.prompt || "",
      arguments: firstArgs,
      current: toMap(ecA.mapping),
      proposed: toMap(ecB.mapping),
    };

    const ALLOWED_SOURCES = ["live", "authored_fixture", "deterministic", "unknown"];
    const rawSource = typeof data.capture_source === "string" ? data.capture_source.trim() : "";
    const captureSource = ALLOWED_SOURCES.includes(rawSource) ? rawSource : "unknown";
    const sourceKind = captureSource === "live"
      ? "live"
      : (captureSource === "deterministic"
        ? "deterministic"
        : (captureSource === "authored_fixture" ? "example" : "unverified"));

    const ev = isDict(data.evaluation) ? data.evaluation : null;
    const mixedDecision = ev && typeof ev.decision === "string" && ev.decision.trim()
      ? ev.decision.trim()
      : "UNVERIFIED";
    const proof = ev && isDict(ev.proof) ? ev.proof : null;
    const schemaValidOnB = ev && typeof ev.schema_valid_on_b === "boolean" ? ev.schema_valid_on_b : null;

    const explore = {
      run_id: data.run_id || "unknown-run",
      source: captureSource,
      model: data.model || null,
      latency_ms: data.latency_ms || 0,
      usage: data.usage || {},
      mixed_decision: mixedDecision,
      proof,
      raw: ev && isDict(ev.raw) ? copy(ev.raw) : {},
      pinned: ev && isDict(ev.pinned) ? copy(ev.pinned) : {},
      captures: { A: capA || null, B: null },
    };

    const beforeSub = data.cart_before && data.cart_before.subtotal_formatted ? data.cart_before.subtotal_formatted : "₹0";
    const afterSub = data.cart_after && data.cart_after.subtotal_formatted ? data.cart_after.subtotal_formatted : "₹0";
    const proofStatus = proof && proof.status ? proof.status : (ev ? "NONE" : "UNAVAILABLE");
    const tcMode = data.tool_choice_mode || (capA && capA.tool_choice_mode) || "validated";
    const routeLabel = `${data.caller_version || "A"} → ${data.handler_version || "B"}`;
    const proofLines = [
      {
        tone: schemaValidOnB === true ? "pass" : (schemaValidOnB === false ? "fail" : "warn"),
        text: `Draft 2020-12 Schema (${data.handler_version || "B"}): ${schemaValidOnB === true ? "PASS" : (schemaValidOnB === false ? "FAIL" : "UNVERIFIED")}`,
      },
      {
        tone: "pass",
        text: `tool_choice (${tcMode}): syntax OK — semantic polarity unverified by JSON Schema`,
      },
      {
        tone: mixedDecision === "PASS_TESTED" ? "pass" : (mixedDecision === "HOLD" ? "fail" : "warn"),
        text: `x_effect_contract (${routeLabel}): ${proofStatus} → ${mixedDecision} (cart ${beforeSub} → ${afterSub})`,
      },
    ];

    const handoffContext = {
      sourceApp: data.source_app || "external-app",
      runId: data.run_id || "unknown-run",
      callerVersion: data.caller_version || "A",
      handlerVersion: data.handler_version || "B",
      cartBefore: beforeSub,
      cartAfter: afterSub,
      singleCaptureNote: "Single capture (A only · B not re-captured)",
      proofLines,
    };

    const srcPrefix = captureSource === "live"
      ? "Loaded live"
      : (captureSource === "deterministic"
        ? "Loaded deterministic"
        : (captureSource === "authored_fixture" ? "Loaded authored fixture" : "Loaded unverified"));
    const statusMessage = data.unexpected_mutation
      ? `${srcPrefix} ${handoffContext.sourceApp} trace ${handoffContext.runId} (${routeLabel}): unexpected cart jump ${beforeSub} → ${afterSub} · Decision: ${mixedDecision}!`
      : `${srcPrefix} ${handoffContext.sourceApp} trace ${handoffContext.runId} (${routeLabel}): cart ${afterSub} · Decision: ${mixedDecision}.`;

    return {
      unpacked,
      explore,
      sourceKind,
      label: `Shop handoff (${data.handler_version || "B"})`,
      handoffContext,
      proofLines,
      isBad: !!data.unexpected_mutation || mixedDecision === "HOLD",
      statusMessage,
    };
  }

  async function loadHandoffTrace(traceId) {
    setStatus(`Loading captured shopping trace (${traceId.slice(0, 8)}…)`);
    try {
      const resp = await fetch(`/api/traces/${encodeURIComponent(traceId)}`);
      const { ok, data, errorText } = await readJsonOrError(resp);
      if (!ok || !data) throw new Error(formatErrorDetail(data, errorText || `HTTP ${resp.status}`));

      const built = buildHandoffState(data);
      state.traceId = traceId;
      state.exampleKey = "custom";
      $("example-opt-custom").hidden = false;
      $("example-select").value = "custom";
      $("manifest-a-input").value = pretty(data.manifest_a);
      $("manifest-b-input").value = pretty(data.manifest_b);
      renderQuickPrompts([]);

      loadPlaygroundCase(
        built.unpacked,
        built.sourceKind,
        built.label,
        false,
        {
          capture: built.explore,
          originCase: copy(built.unpacked),
          side: "A",
          handoff: built.handoffContext,
        },
      );
      switchTab("playground", true);
      setStatus(built.statusMessage, built.isBad);
    } catch (err) {
      loadPlaygroundExample(state.exampleKey);
      setStatus(`Trace handoff failed: ${err.message}`, true);
    } finally {
      if ($("panel-playground")) $("panel-playground").classList.remove("trace-loading");
    }
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { inspectReplay, resolveCapturedSide, validateCase, unpackImportedCase, verdictPriority, buildHandoffState };
  }
  if (typeof document !== "undefined") {
    init();
  }
})();
