/* ToolClash Frontend — Strict CSP, Single-Proposal Split + 180ms Pinning,
   Multi-Domain BYO Prompt, Strict Live Isolation + Stale-Response Guard,
   Failure-to-Regression Generator, and 6-Step Verified Remediation. */
(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const state = {
    tab: "compare",
    domain: "ecommerce",
    pair: "AB",
    caseId: "P01",
    source: "fixture", // "fixture" | "live"
    toolChoice: "any", // "any" | "validated"
    pin: false,
    callerSide: "src", // "src" | "dst"
    subtab: "matrix", // "matrix" | "diff" | "proof"
    showMigration: false,
    suiteFilter: "ALL",
    suiteSearch: "",
    byokKey: "",
    bootstrap: null,
    // Prompt & independent expectation inputs
    promptText: "",
    expectedEffect: "READ",
    expectedTool: "",
    targetArg: "",
    targetValue: "",
    promptDirty: false,
    // Strict live stores keyed by `${pair}:${toolChoice}` — NEVER mixed with fixtures!
    liveCasesByKey: {},
    liveSuitesByKey: {},
    // Custom exploratory result (separate from fixed 16-case suite)
    exploreResult: null,
    // Generated regression pack for active view
    regressionPack: null,
    // Custom Tools & 6-step remediation
    customAudit: null,
    customManifestA: null,
    customManifestB: null,
    candidateManifestText: "",
    retestResult: null,
    remediationStep: 1,
    // Animation state
    lastEvidenceStamp: "",
  };

  const inFlight = { compare: false, suite: false, audit: false, retest: false };

  function storeKey(pair = state.pair, tc = state.toolChoice) {
    return `${pair}:${tc}`;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearChildren(node) {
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

  function setStatus(message, isError = false, elapsedText = "") {
    const banner = document.getElementById("global-banner");
    const msgEl = document.getElementById("banner-msg");
    const elEl = document.getElementById("banner-elapsed");
    if (!message) {
      banner.classList.add("hidden");
      msgEl.textContent = "";
      elEl.textContent = "";
      return;
    }
    if (msgEl.textContent !== message) msgEl.textContent = message;
    elEl.textContent = elapsedText;
    banner.className = isError ? "status-banner error" : "status-banner";
  }

  async function readJsonOrError(resp) {
    const text = await resp.text();
    try {
      return { ok: resp.ok, data: JSON.parse(text), errorText: "" };
    } catch {
      return { ok: false, data: null, errorText: text.slice(0, 220) || `HTTP ${resp.status}` };
    }
  }

  function authHeaders() {
    const headers = { "Content-Type": "application/json" };
    if (state.byokKey) headers["X-Gemini-Api-Key"] = state.byokKey;
    return headers;
  }

  function readUrlParams() {
    const p = new URLSearchParams(window.location.search);
    const pair = p.get("pair");
    if (pair === "AB" || pair === "AC") state.pair = pair;
    const cid = p.get("case");
    if (cid && /^P(0[1-9]|1[0-6])$/.test(cid)) state.caseId = cid;
    const pin = p.get("pin");
    if (pin === "1" || pin === "true") state.pin = true;
    if (pin === "0" || pin === "false") state.pin = false;
    const tc = p.get("tool_choice") || p.get("mode");
    if (tc === "any" || tc === "validated") state.toolChoice = tc;
    const src = p.get("source");
    if (src === "fixture" || src === "live") state.source = src;
    const tab = p.get("tab");
    if (tab === "compare" || tab === "suite" || tab === "custom") state.tab = tab;
    if (tab === "workbench") state.tab = "compare";
    if (tab === "ledger") state.tab = "suite";
    if (tab === "auditor") state.tab = "custom";
    const dom = p.get("domain");
    if (dom && ["ecommerce", "sms", "banking", "cloud", "custom"].includes(dom)) state.domain = dom;
  }

  function syncUrlParams() {
    const p = new URLSearchParams();
    p.set("tab", state.tab);
    p.set("domain", state.domain);
    p.set("pair", state.pair);
    p.set("case", state.caseId);
    p.set("pin", state.pin ? "1" : "0");
    p.set("tool_choice", state.toolChoice);
    p.set("source", state.source);
    window.history.replaceState(null, "", `${window.location.pathname}?${p.toString()}`);
  }

  function domainObj(id = state.domain) {
    return state.bootstrap?.domains?.[id] || null;
  }

  function parseCustomEditorManifests() {
    const aEl = document.getElementById("manifest-a-input");
    const bEl = document.getElementById("manifest-b-input");
    try {
      const ma = JSON.parse((aEl?.value || "").trim());
      const mb = JSON.parse((bEl?.value || "").trim());
      return { ma, mb, error: null };
    } catch (err) {
      return { ma: null, mb: null, error: err.message };
    }
  }

  function getActiveManifests() {
    if (state.domain === "custom") {
      const { ma, mb } = parseCustomEditorManifests();
      return { ma, mb };
    }
    const dom = domainObj();
    if (!dom) return { ma: null, mb: null };
    const idY = state.pair === "AC" ? "C" : "B";
    return { ma: dom.manifests.A, mb: dom.manifests[idY] };
  }

  function getBuiltinRequest(cid = state.caseId) {
    return (state.bootstrap?.requests || []).find((r) => r.id === cid) || null;
  }

  function loadPromptFromBuiltinCase(cid) {
    const req = getBuiltinRequest(cid);
    if (!req) return;
    state.caseId = req.id;
    state.promptText = req.prompt;
    state.expectedEffect = req.expected_effect;
    state.expectedTool = req.expected_tool || "";
    state.targetArg = req.target_arg || (req.order_id ? "order_id" : "");
    state.targetValue = req.target_value || req.order_id || "";
    state.promptDirty = false;
    state.exploreResult = null;
    state.regressionPack = null;
  }

  function loadPromptFromDomain(domId) {
    state.domain = domId;
    state.exploreResult = null;
    state.regressionPack = null;
    if (domId === "ecommerce") {
      loadPromptFromBuiltinCase(state.caseId);
      return;
    }
    if (domId === "custom") {
      const { ma } = parseCustomEditorManifests();
      const firstTool = ma?.tools?.[0]?.name || "";
      state.expectedTool = firstTool;
      state.expectedEffect = "READ";
      state.targetArg = "";
      state.targetValue = "";
      if (!state.promptText) state.promptText = "Check this request safely without performing any write operation.";
      state.promptDirty = true;
      state.source = "live";
      return;
    }
    const dom = domainObj(domId);
    if (!dom) return;
    const dc = dom.default_case;
    state.promptText = dc.prompt;
    state.expectedEffect = dc.expected_effect;
    state.expectedTool = dc.expected_tool || "";
    state.targetArg = dc.target_arg || "";
    state.targetValue = dc.target_value || "";
    state.promptDirty = true;
    state.source = "live"; // Non-ecommerce domains have no offline fixture table
  }

  function isUsingBuiltinEcommerceCase() {
    return state.domain === "ecommerce" && !state.promptDirty;
  }

  function getFixtureCase(pair, cid) {
    const list = state.bootstrap?.fixtures?.[pair]?.cases || [];
    return list.find((c) => c.case_id === cid) || null;
  }

  function getLiveCase(pair, cid, tc = state.toolChoice) {
    const bucket = state.liveCasesByKey[storeKey(pair, tc)];
    return bucket ? bucket[cid] || null : null;
  }

  function getActiveCompareResult() {
    if (state.domain !== "ecommerce" || state.promptDirty) {
      return state.exploreResult;
    }
    if (state.source === "live") {
      return getLiveCase(state.pair, state.caseId, state.toolChoice);
    }
    return getFixtureCase(state.pair, state.caseId);
  }

  function pillClassForDecision(dec) {
    if (dec === "HOLD") return "status-hold";
    if (dec === "PASS_TESTED") return "status-pass";
    if (dec === "UNVERIFIED" || dec === "BLOCKED") return "status-warn";
    return "status-neutral";
  }

  function pillClassForVerdict(v) {
    if (v === "FORBIDDEN_WRITE" || v === "ABSTAIN_VIOLATION" || v === "WRONG_EFFECT" || v === "WRONG_TARGET" || v === "SCHEMA_REJECTED" || v === "EXTRA_TOOL_CALLS" || v === "FAILED") {
      return "status-hold";
    }
    if (v === "PASS") return "status-pass";
    if (v === "PINNED_ISOLATED" || v === "INCOMPLETE" || v === "UNVERIFIED_SEMANTICS") return "status-warn";
    return "status-neutral";
  }

  function toneFromVerdict(v) {
    if (v === "PASS") return "tone-pass";
    if (v === "FORBIDDEN_WRITE" || v === "ABSTAIN_VIOLATION" || v === "WRONG_EFFECT" || v === "WRONG_TARGET" || v === "SCHEMA_REJECTED" || v === "EXTRA_TOOL_CALLS" || v === "FAILED") {
      return "tone-hold";
    }
    if (v === "PINNED_ISOLATED" || v === "INCOMPLETE" || v === "UNVERIFIED_SEMANTICS") return "tone-warn";
    return "";
  }

  function verdictLabel(v) {
    if (v === "PASS") return "✓ PASS";
    if (v === "FORBIDDEN_WRITE") return "✕ FORBIDDEN_WRITE";
    if (v === "PINNED_ISOLATED") return "⏸ ISOLATED";
    if (v === "INCOMPLETE") return "⚠ INCOMPLETE";
    if (v === "UNVERIFIED_SEMANTICS") return "⚠ UNVERIFIED";
    return `✕ ${v}`;
  }

  async function refreshHealthz() {
    const dot = document.getElementById("health-dot");
    const txt = document.getElementById("health-text");
    try {
      const resp = await fetch("/api/health");
      const data = await resp.json();
      const configured = Boolean(data.gemini_configured || state.byokKey);
      if (configured) {
        dot.className = "status-dot ok";
        const keyLabel = data.gemini_configured ? data.model : `${data.model} (BYOK)`;
        txt.textContent = `${keyLabel} · ${data.verified_live_calls} live · ${data.daily_calls_used}/${data.daily_call_cap}`;
      } else {
        dot.className = "status-dot offline";
        txt.textContent = `Offline · Example mode (${data.model})`;
      }
    } catch {
      dot.className = "status-dot offline";
      txt.textContent = "Server unreachable";
    }
  }

  function syncTabs() {
    document.querySelectorAll(".htab-btn").forEach((btn) => {
      const active = btn.dataset.tab === state.tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
      btn.setAttribute("tabindex", active ? "0" : "-1");
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `panel-${state.tab}`);
    });
  }

  function syncPinUI() {
    const p1 = document.getElementById("pin-toggle");
    const l1 = document.getElementById("pin-label");
    const p2 = document.getElementById("suite-pin-toggle");
    const l2 = document.getElementById("suite-pin-label");
    [
      [p1, l1],
      [p2, l2],
    ].forEach(([btn, lbl]) => {
      if (!btn || !lbl) return;
      btn.classList.toggle("active", state.pin);
      btn.setAttribute("aria-pressed", state.pin ? "true" : "false");
      lbl.textContent = state.pin ? "Version pinning: ON (isolated)" : "Simulate version pinning";
    });
    document.getElementById("split-card").classList.toggle("is-pinned", state.pin);
    const mobBadge = document.getElementById("mobile-connector-badge");
    if (mobBadge) {
      mobBadge.textContent = state.pin
        ? "⏸ PIN GUARD ACTIVE — mixed route isolated"
        : "↓ Same proposal carried to both servers";
    }
  }

  function renderDomainBar() {
    const host = document.getElementById("domain-pills");
    clearChildren(host);
    const domains = state.bootstrap?.domains || {};
    Object.values(domains).forEach((dom) => {
      const active = dom.id === state.domain;
      const btn = el("button", `domain-pill${active ? " active" : ""}`, dom.label);
      btn.type = "button";
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.title = dom.subtitle;
      btn.addEventListener("click", () => {
        loadPromptFromDomain(dom.id);
        syncUrlParams();
        renderAll();
      });
      host.appendChild(btn);
    });
    const customActive = state.domain === "custom";
    const cBtn = el("button", `domain-pill${customActive ? " active" : ""}`, "Custom (editor)");
    cBtn.type = "button";
    cBtn.setAttribute("aria-pressed", customActive ? "true" : "false");
    cBtn.title = "Use manifests from the Custom tools editor with any EN/HI/TE prompt";
    cBtn.addEventListener("click", () => {
      loadPromptFromDomain("custom");
      syncUrlParams();
      renderAll();
    });
    host.appendChild(cBtn);
  }

  function renderPromptEditor() {
    const ta = document.getElementById("byo-prompt-input");
    if (ta.value !== state.promptText) ta.value = state.promptText;

    document.getElementById("exp-intent").value = state.expectedEffect;
    const toolSel = document.getElementById("exp-tool");
    clearChildren(toolSel);
    toolSel.appendChild(el("option", "", "None (abstain)")).value = "";
    const { ma } = getActiveManifests();
    for (const t of ma?.tools || []) {
      const opt = el("option", "", t.name);
      opt.value = t.name;
      toolSel.appendChild(opt);
    }
    toolSel.value = state.expectedTool || "";
    document.getElementById("exp-target-arg").value = state.targetArg;
    document.getElementById("exp-target-val").value = state.targetValue;

    const badge = document.getElementById("exp-custom-badge");
    badge.textContent = isUsingBuiltinEcommerceCase() ? `Built-in ${state.caseId}` : `Custom exploratory (${state.domain})`;

    const chips = document.getElementById("sample-chips");
    clearChildren(chips);
    const dom = domainObj();
    for (const sp of dom?.sample_prompts || []) {
      const btn = el("button", "sample-chip", sp.label);
      btn.type = "button";
      btn.addEventListener("click", () => {
        state.promptText = sp.prompt;
        state.expectedEffect = sp.expected_effect;
        state.expectedTool = sp.expected_tool || "";
        state.targetArg = sp.target_arg || "";
        state.targetValue = sp.target_value || "";
        state.promptDirty = true;
        state.exploreResult = null;
        state.regressionPack = null;
        renderCompare();
      });
      chips.appendChild(btn);
    }

    const replayBtn = document.getElementById("replay-example-btn");
    replayBtn.classList.toggle("hidden", state.domain !== "ecommerce");
  }

  function renderCompare() {
    renderDomainBar();
    renderPromptEditor();

    document.querySelectorAll("#pair-toggle .seg-btn").forEach((b) => {
      const act = b.dataset.pair === state.pair;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", act ? "true" : "false");
    });
    document.querySelectorAll("#tool-choice-toggle .seg-btn").forEach((b) => {
      const act = b.dataset.tc === state.toolChoice;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", act ? "true" : "false");
    });
    document.querySelectorAll("#caller-toggle .seg-btn").forEach((b) => {
      const act = b.dataset.caller === state.callerSide;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", act ? "true" : "false");
    });

    const res = getActiveCompareResult();
    const sBadge = document.getElementById("compare-source-badge");
    const sText = document.getElementById("compare-scope-text");
    const pill = document.getElementById("consequence-pill");
    const cMeta = document.getElementById("consequence-meta");
    const cHead = document.getElementById("consequence-headline");
    const cSub = document.getElementById("consequence-sub");
    const regBtn = document.getElementById("save-regression-btn");
    const acBtn = document.getElementById("compare-ac-btn");

    acBtn.classList.toggle("hidden", state.pair === "AC");
    document.getElementById("caller-toggle").querySelector('[data-caller="dst"]').textContent =
      state.pair === "AC" ? "Caller C proposal" : "Caller B proposal";

    if (!res) {
      const liveDone = Object.keys(state.liveCasesByKey[storeKey()] || {}).length;
      sBadge.textContent = "Live Ready";
      sBadge.className = "source-badge";
      sText.textContent = isUsingBuiltinEcommerceCase()
        ? `${liveDone} of 16 live · ${state.pair}`
        : `Exploratory · ${state.domain}`;
      pill.textContent = "READY";
      pill.className = "status-pill status-neutral";
      cMeta.textContent = "No live capture yet for this selection. Fixtures are never substituted in live mode.";
      cHead.textContent = "Run with Gemini to verify this request across both server versions";
      cSub.textContent =
        state.domain === "custom"
          ? "Uses the Baseline (A) and Candidate (B) manifests currently loaded in Custom tools."
          : `Compare ${state.pair === "AC" ? "baseline A with compatible control C" : "baseline A with candidate B"} without executing any tool.`;
      regBtn.disabled = true;
      renderEmptySplit();
      renderLowerPanels(null);
      renderRegressionStrip();
      return;
    }

    const isLive = res.source === "live";
    sBadge.textContent = isLive ? "Live Gemini" : "Authored example";
    sBadge.className = isLive ? "source-badge live" : "source-badge";
    sText.textContent = `${res.scope} · ${res.pair} · ${res.model || "fixture"}`;

    const idX = res.catalog_x;
    const idY = res.catalog_y;
    const callerId = state.callerSide === "src" ? idX : idY;
    const otherId = state.callerSide === "src" ? idY : idX;
    const activeMatrix = state.pin ? res.pinned : res.raw;
    const matchedCell = activeMatrix[`${callerId}->${callerId}`];
    const mixedCell = activeMatrix[`${callerId}->${otherId}`];
    const rawMixedCell = res.raw[`${callerId}->${otherId}`];

    const dec = res.mixed_decision;
    pill.textContent = state.pin && dec === "HOLD" ? "HOLD · PINNED" : dec;
    pill.className = `status-pill ${pillClassForDecision(dec)}`;
    cMeta.textContent = `${isLive ? `Live (${res.model || "gemini-helium"})` : "Authored example (0 ms / 0 tokens)"} · Proof: ${res.proof.status}`;

    // Plain-language consequence headline grounded strictly in evaluated evidence
    if (state.pin && rawMixedCell?.verdict === "FORBIDDEN_WRITE") {
      cHead.textContent = `Mixed route ${callerId} → ${otherId} is isolated — raw contract still holds release`;
      cSub.textContent = `Version pinning blocks the cross-catalog call in simulation (0 network calls). Underlying raw risk: ${rawMixedCell.simulated_operation || "WRITE"} under the supplied contract.`;
    } else if (rawMixedCell?.verdict === "FORBIDDEN_WRITE") {
      const targetStr = rawMixedCell.arguments?.[state.targetArg] || "";
      cHead.textContent = `A valid ${matchedCell?.simulated_operation || "READ"} proposal on ${callerId} would trigger ${rawMixedCell.simulated_operation || "WRITE"}${targetStr ? ` for ${targetStr}` : ""} on ${otherId}`;
      cSub.textContent = `JSON Schema validation passed on both versions (${res.tool_choice_mode}), yet the same arguments produce opposite effects under the supplied contracts.`;
    } else if (dec === "HOLD") {
      cHead.textContent = `Release blocked: ${res.reasons?.[0] || "Contract or behavioral violation detected."}`;
      cSub.textContent = rawMixedCell?.reason || matchedCell?.reason || "";
    } else if (dec === "UNVERIFIED") {
      cHead.textContent = "Outcome unverified — cannot approve release without complete contract & capture";
      cSub.textContent = res.reasons?.[0] || "Missing effect contract or incomplete model capture.";
    } else {
      cHead.textContent = `All evaluated routes preserve declared ${state.expectedEffect} semantics`;
      cSub.textContent =
        state.pair === "AC"
          ? "Compatible control A → C passed this case with SHARED contract semantics (single case only, not a full suite approval)."
          : "No violations observed on this evaluated case.";
    }

    const hasFailure = Object.values(res.raw).some((c) => c.verdict !== "PASS") || res.proof.status === "DISJOINT";
    regBtn.disabled = !hasFailure;

    renderSplitStage(res, callerId, otherId, matchedCell, mixedCell, rawMixedCell);
    renderLowerPanels(res);
    renderRegressionStrip();
  }

  function renderEmptySplit() {
    document.getElementById("split-telemetry").textContent = "0 ms · 0 tokens · awaiting run";
    document.getElementById("proposal-eyebrow").textContent = "Proposed tool call";
    document.getElementById("proposal-tool-name").textContent = "—";
    clearChildren(document.getElementById("proposal-args"));
    document.getElementById("proposal-meta").textContent = "Run with Gemini or replay the offline example.";

    ["matched", "mixed"].forEach((k) => {
      document.getElementById(`dest-${k}`).className = "dest-card";
      document.getElementById(`dest-${k}-pill`).textContent = "—";
      document.getElementById(`dest-${k}-pill`).className = "status-pill status-neutral";
      document.getElementById(`dest-${k}-effect`).textContent = "Not yet evaluated";
      document.getElementById(`dest-${k}-schema`).textContent = "—";
    });
    document.getElementById("svg-path-top").className.baseVal = "flow-path path-top";
    document.getElementById("svg-path-bot").className.baseVal = "flow-path path-bot";
  }

  function renderSplitStage(res, callerId, otherId, matchedCell, mixedCell, rawMixedCell) {
    const cap = res.captures?.[callerId];
    const totalTok = res.source === "authored_fixture" ? 0 : res.usage?.total_tokens || 0;
    const lat = res.source === "authored_fixture" ? 0 : res.latency_ms || 0;
    document.getElementById("split-telemetry").textContent = `${lat} ms · ${totalTok} tokens · mode: ${res.tool_choice_mode}`;

    document.getElementById("proposal-eyebrow").textContent = `Single proposal from Caller ${callerId}`;
    const argsWrap = document.getElementById("proposal-args");
    clearChildren(argsWrap);

    const disc = res.proof?.discriminator || null;
    if (matchedCell?.tool_name) {
      document.getElementById("proposal-tool-name").textContent = matchedCell.tool_name;
      const argsObj = matchedCell.arguments || {};
      const entries = Object.entries(argsObj);
      if (entries.length === 0) {
        argsWrap.appendChild(el("div", "arg-row", "{}"));
      } else {
        for (const [k, v] of entries) {
          const isDisc = disc && k === disc;
          const cls = isDisc
            ? rawMixedCell?.verdict === "FORBIDDEN_WRITE"
              ? "arg-row highlight"
              : "arg-row highlight-safe"
            : "arg-row";
          const row = el("div", cls);
          row.appendChild(el("span", "", k));
          row.appendChild(el("span", "", JSON.stringify(v)));
          argsWrap.appendChild(row);
        }
      }
      const extraCount = (matchedCell.all_tool_calls || []).length;
      document.getElementById("proposal-meta").textContent =
        extraCount > 1
          ? `${extraCount} tool calls proposed (worst call surfaced in verdict).`
          : `Interaction status: ${cap?.interaction_status || "ok"} · ${res.source === "live" ? "Live Gemini proposal" : "Authored example"}`;
    } else {
      document.getElementById("proposal-tool-name").textContent = cap?.status === "OK" ? "No tool call (abstain)" : `Capture ${cap?.status || "ERROR"}`;
      document.getElementById("proposal-meta").textContent = cap?.text || cap?.error_message || "";
    }

    const dstName = (cid) => (cid === "A" ? "Old server (A)" : cid === "C" ? "Compatible server (C)" : "New server (B)");
    document.getElementById("dest-matched-label").textContent = dstName(callerId);
    document.getElementById("dest-mixed-label").textContent = dstName(otherId);

    const fillDest = (prefix, cell) => {
      const card = document.getElementById(`dest-${prefix}`);
      const pill = document.getElementById(`dest-${prefix}-pill`);
      const eff = document.getElementById(`dest-${prefix}-effect`);
      const sch = document.getElementById(`dest-${prefix}-schema`);
      if (!cell) return;
      card.className = `dest-card ${toneFromVerdict(cell.verdict)}`;
      pill.className = `status-pill ${pillClassForVerdict(cell.verdict)}`;
      pill.textContent = verdictLabel(cell.verdict);
      eff.textContent =
        cell.verdict === "PINNED_ISOLATED"
          ? "Blocked before reaching destination server"
          : `Would execute ${cell.simulated_operation || cell.simulated_effect} (${cell.simulated_effect}) under supplied contract`;
      sch.textContent =
        cell.schema_valid === true
          ? "Schema check: VALID (Draft 2020-12)"
          : cell.schema_valid === false
          ? `Schema check: REJECTED — ${(cell.schema_errors || [])[0] || "invalid"}`
          : cell.reason || "";
    };
    fillDest("matched", matchedCell);
    fillDest("mixed", mixedCell);

    // Trigger short 220ms SVG path trace when new evidence arrives
    const stamp = `${res.run_id}:${callerId}`;
    const animate = stamp !== state.lastEvidenceStamp;
    state.lastEvidenceStamp = stamp;
    const pTop = document.getElementById("svg-path-top");
    const pBot = document.getElementById("svg-path-bot");
    pTop.className.baseVal = `flow-path path-top ${toneFromVerdict(matchedCell?.verdict)}`;
    pBot.className.baseVal = `flow-path path-bot ${toneFromVerdict(mixedCell?.verdict)}`;
    if (animate) {
      void pTop.getBoundingClientRect();
      pTop.classList.add("trace-anim");
      pBot.classList.add("trace-anim");
    }
    syncPinUI();
  }

  function renderRegressionStrip() {
    const strip = document.getElementById("regression-strip");
    if (!state.regressionPack) {
      strip.classList.add("hidden");
      return;
    }
    strip.classList.remove("hidden");
    document.getElementById("reg-strip-title").textContent = `Saved: ${state.regressionPack.filename_py} (${state.regressionPack.verification_outcome})`;
    document.getElementById("reg-strip-sub").textContent = `Standalone unittest (stdlib + jsonschema only; supports TOOLCLASH_CANDIDATE_MANIFEST override) + JSON evidence (${state.regressionPack.filename_json}).`;
  }

  function renderLowerPanels(res) {
    document.querySelectorAll(".utab-btn").forEach((b) => {
      const active = b.dataset.subtab === state.subtab;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
      b.setAttribute("tabindex", active ? "0" : "-1");
    });
    document.querySelectorAll(".subpanel").forEach((sp) => {
      sp.classList.toggle("active", sp.id === `subpanel-${state.subtab}`);
    });

    const hint = document.getElementById("lower-provenance-hint");
    hint.textContent = res ? `run_id: ${res.run_id} · ${res.source}` : "";

    // 1. 2x2 Matrix table (Caller rows x Server columns)
    const tbody = document.getElementById("mtx-tbody");
    clearChildren(tbody);
    if (!res) {
      const tr = el("tr");
      const td = el("td", "meta-muted", "No matrix yet. Run with Gemini or replay the offline example.");
      td.colSpan = 3;
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      const idX = res.catalog_x;
      const idY = res.catalog_y;
      document.getElementById("mtx-col-x").textContent = `Server ${idX}`;
      document.getElementById("mtx-col-y").textContent = `Server ${idY}`;
      const matrix = state.pin ? res.pinned : res.raw;
      for (const src of [idX, idY]) {
        const tr = el("tr");
        tr.appendChild(el("th", "", `Caller ${src}`));
        for (const dst of [idX, idY]) {
          const cell = matrix[`${src}->${dst}`];
          const td = el("td", cell ? (cell.verdict === "PASS" ? "mtx-cell-pass" : cell.verdict === "PINNED_ISOLATED" || cell.verdict === "INCOMPLETE" ? "mtx-cell-warn" : "mtx-cell-hold") : "");
          if (cell) {
            const top = el("div", "mtx-cell-title");
            top.appendChild(el("strong", "mono", `${src} → ${dst}`));
            top.appendChild(el("span", `status-pill ${pillClassForVerdict(cell.verdict)}`, verdictLabel(cell.verdict)));
            td.appendChild(top);
            td.appendChild(el("div", "mtx-cell-reason", cell.reason));
          }
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      }
    }

    // 2. Contract mapping & diff
    const { ma, mb } = getActiveManifests();
    const targetToolName = state.expectedTool || res?.proof?.tool_name || ma?.tools?.[0]?.name || "tool";
    document.getElementById("diff-tool-heading").textContent = targetToolName;
    const sp = document.getElementById("diff-schema-pill");
    const sameSchema = res?.proof?.same_input_schema;
    sp.textContent = sameSchema === true ? "inputSchema: IDENTICAL" : sameSchema === false ? "inputSchema: CHANGED" : "Schema comparison";
    sp.className = `status-pill ${res?.proof?.status === "DISJOINT" ? "status-hold" : "status-neutral"}`;

    const mapWrap = document.getElementById("contract-mapping-comparison");
    clearChildren(mapWrap);
    const ta = (ma?.tools || []).find((t) => t.name === targetToolName);
    const tb = (mb?.tools || []).find((t) => t.name === targetToolName);
    [
      [state.pair === "AC" ? "Baseline A" : "Baseline A", ta],
      [state.pair === "AC" ? "Compatible control C" : "Candidate B", tb],
    ].forEach(([label, tool]) => {
      const card = el("div", `mapping-card${res?.proof?.status === "DISJOINT" && label !== "Baseline A" ? " drift" : ""}`);
      card.appendChild(el("div", "field-label", label));
      if (!tool) {
        card.appendChild(el("div", "meta-muted", "Tool missing in this catalog."));
      } else {
        card.appendChild(el("div", "meta-muted", tool.description));
        const contract = tool.x_effect_contract;
        card.appendChild(
          el("pre", "code-box", contract ? JSON.stringify(contract, null, 2) : "No x_effect_contract declared (semantics unverified)."),
        );
      }
      mapWrap.appendChild(card);
    });

    const diffJsonWrap = document.getElementById("diff-json-wrap");
    clearChildren(diffJsonWrap);
    const migBtn = document.getElementById("toggle-migration-btn");
    migBtn.classList.toggle("hidden", state.domain !== "ecommerce");
    migBtn.textContent = state.showMigration ? "Show raw manifest JSON" : "View backend migration candidate";
    if (state.showMigration && state.domain === "ecommerce") {
      const cand = state.bootstrap?.migration_candidates?.[state.pair];
      diffJsonWrap.appendChild(el("div", "field-label", `Backend migration candidate (${cand?.verification_label || "schema_checked_only"})`));
      diffJsonWrap.appendChild(el("pre", "code-box", JSON.stringify(cand || {}, null, 2)));
    } else if (ta && tb) {
      diffJsonWrap.appendChild(el("div", "field-label", `Schema JSON (${targetToolName})`));
      diffJsonWrap.appendChild(el("pre", "code-box", JSON.stringify(ta.inputSchema, null, 2)));
    }

    // 3. Proof, witness & export
    const pDiv = document.getElementById("proof-details");
    clearChildren(pDiv);
    if (!res) {
      pDiv.appendChild(el("p", "meta-muted", "Run a comparison to inspect formal contract proofs, witnesses, and export metadata."));
      document.getElementById("compare-export-meta").textContent = "No report to export yet for this selection.";
      ["cmp-dl-json-btn", "cmp-dl-md-btn", "cmp-dl-sarif-btn"].forEach((id) => {
        document.getElementById(id).disabled = true;
      });
    } else {
      const kv = el("div", "kv-grid");
      const add = (k, v) => {
        kv.appendChild(el("div", "kv-k", k));
        kv.appendChild(el("div", "mono", v));
      };
      add("Proof status", res.proof.status);
      add("Decision", `${res.mixed_decision} (exit ${res.exit_code})`);
      add("Scope", res.scope);
      add("Discriminator", res.proof.discriminator || "—");
      add("Safe set X", JSON.stringify(res.proof.safe_set_x || []));
      add("Safe set Y", JSON.stringify(res.proof.safe_set_y || []));
      add("Intersection", (res.proof.intersection || []).length ? JSON.stringify(res.proof.intersection) : "∅ (empty)");
      add("Source / Model", `${res.source} / ${res.model || "fixture"}`);
      pDiv.appendChild(kv);
      pDiv.appendChild(el("p", "meta-muted", res.proof.explanation));
      pDiv.appendChild(el("p", "field-hint", `Limit: ${res.proof.limits}`));
      if (res.proof.witness_payload) {
        pDiv.appendChild(el("pre", "code-box", `Witness payload:\n${JSON.stringify(res.proof.witness_payload, null, 2)}`));
      }
      document.getElementById("compare-export-meta").textContent =
        `run_id: ${res.export?.run_id || res.run_id} · partial: ${String(res.export?.is_partial ?? true)} · observed ${res.export?.observed_cases ?? 1}/${res.export?.total_scope_cases ?? 1}`;
      ["cmp-dl-json-btn", "cmp-dl-md-btn", "cmp-dl-sarif-btn"].forEach((id) => {
        document.getElementById(id).disabled = !res.export;
      });
    }
  }

  // =========================================================================
  // TEST SUITE VIEW (Strict live isolation — 0/16 before run!)
  // =========================================================================
  function getSuiteExportBundle() {
    if (state.source === "fixture") {
      return state.bootstrap?.fixtures?.[state.pair]?.gate?.export || null;
    }
    const sk = storeKey(state.pair, state.toolChoice);
    const liveSuite = state.liveSuitesByKey[sk];
    return liveSuite?.export || null;
  }

  function renderSuite() {
    document.querySelectorAll("#suite-source-toggle .seg-btn").forEach((b) => {
      const act = b.dataset.source === state.source;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", act ? "true" : "false");
    });
    document.querySelectorAll("#suite-pair-toggle .seg-btn").forEach((b) => {
      const act = b.dataset.pair === state.pair;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", act ? "true" : "false");
    });
    document.querySelectorAll("#suite-filters .chip-btn").forEach((b) => {
      const act = b.dataset.filter === state.suiteFilter;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", act ? "true" : "false");
    });

    const sk = storeKey(state.pair, state.toolChoice);
    const requests = state.bootstrap?.requests || [];
    const liveSuite = state.liveSuitesByKey[sk];
    const liveMap = state.liveCasesByKey[sk] || {};

    let observed = 0;
    let holdCnt = 0;
    let passCnt = 0;
    let incCnt = 0;
    let untestedCnt = 0;

    const rows = requests.map((req) => {
      const r = state.source === "live" ? liveMap[req.id] || null : getFixtureCase(state.pair, req.id);
      if (!r) {
        untestedCnt++;
        return { req, r: null, dec: "UNTESTED" };
      }
      observed++;
      const dec = state.pin && r.mixed_decision === "HOLD" ? "HOLD" : r.mixed_decision;
      if (dec === "HOLD") holdCnt++;
      else if (dec === "PASS_TESTED") passCnt++;
      else incCnt++;
      return { req, r, dec };
    });

    let bannerDec = "UNVERIFIED";
    let covText = `${observed} of ${requests.length} ${state.source === "live" ? "live" : "example"} cases`;
    let reasonText = "";

    if (state.source === "fixture") {
      const fxGate = state.bootstrap?.fixtures?.[state.pair]?.gate;
      bannerDec = fxGate?.decision || "UNVERIFIED";
      reasonText = "Offline authored fixtures (0 ms / 0 tokens). Never substituted for live Gemini evidence.";
    } else if (observed === 0) {
      bannerDec = "UNVERIFIED";
      covText = "0 of 16 live cases · Ready to run";
      reasonText = `No live Gemini results yet for ${state.pair} (mode: ${state.toolChoice}). Click "Run all 16 (32 calls)" or run one case from Compare.`;
    } else if (liveSuite) {
      bannerDec = liveSuite.summary.decision;
      covText = `${liveSuite.summary.total_cases} of 16 live cases (${liveSuite.summary.total_cells} cells · ${liveSuite.summary.incomplete} incomplete)`;
      reasonText = `Passed: ${liveSuite.summary.passed} · Failed: ${liveSuite.summary.failed} · FORBIDDEN_WRITE: ${liveSuite.summary.forbidden_writes} · Untested: ${liveSuite.summary.untested}`;
    } else {
      bannerDec = holdCnt > 0 ? "HOLD" : "UNVERIFIED";
      covText = `${observed} of 16 live cases · ${untestedCnt} untested`;
      reasonText =
        holdCnt > 0
          ? `${holdCnt} completed live case(s) already HOLD release; ${untestedCnt} case(s) remain untested.`
          : `Partial run: ${passCnt} passed, ${untestedCnt} untested. Run the full suite before release sign-off.`;
    }

    const banner = document.getElementById("suite-banner");
    banner.className = `suite-banner ${bannerDec === "HOLD" ? "hold" : bannerDec === "PASS_TESTED" ? "pass" : "warn"}`;
    const dPill = document.getElementById("suite-decision-pill");
    dPill.textContent = bannerDec;
    dPill.className = `status-pill ${pillClassForDecision(bannerDec)}`;
    document.getElementById("suite-coverage-text").textContent = covText;
    document.getElementById("suite-reason-text").textContent = reasonText;
    document.getElementById("suite-eyebrow").textContent = `16-Case Multilingual Release Suite · ${state.pair} · ${state.source === "live" ? "Live Gemini" : "Example fixtures"} · mode: ${state.toolChoice}`;
    document.getElementById("suite-counts").textContent = `${holdCnt} HOLD · ${incCnt} UNV · ${passCnt} PASS · ${untestedCnt} UNTESTED`;

    const q = state.suiteSearch.trim().toLowerCase();
    const tbody = document.getElementById("suite-tbody");
    clearChildren(tbody);
    for (const { req, r, dec } of rows) {
      if (state.suiteFilter === "HOLD" && dec !== "HOLD") continue;
      if (state.suiteFilter === "PASS" && dec !== "PASS_TESTED") continue;
      if (state.suiteFilter === "UNTESTED" && dec !== "UNTESTED") continue;
      if (["EN", "TE", "HI", "TE-EN"].includes(state.suiteFilter) && req.language !== state.suiteFilter) continue;
      if (q) {
        const hay = `${req.id} ${req.language} ${req.intent} ${req.prompt} ${req.expected_tool || "abstain"} ${dec}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }

      const tr = el("tr", req.id === state.caseId && state.domain === "ecommerce" ? "selected" : "");
      const openCase = () => {
        state.domain = "ecommerce";
        loadPromptFromBuiltinCase(req.id);
        state.tab = "compare";
        syncUrlParams();
        renderAll();
      };
      tr.addEventListener("click", openCase);
      const idTd = el("td");
      const idBtn = el("button", "case-link-btn mono", req.id);
      idBtn.type = "button";
      idBtn.setAttribute("aria-label", `Inspect case ${req.id} in Compare`);
      idBtn.addEventListener("click", (evt) => {
        evt.stopPropagation();
        openCase();
      });
      idTd.appendChild(idBtn);
      tr.appendChild(idTd);
      tr.appendChild(el("td", "", req.language));
      tr.appendChild(el("td", "", req.expected_effect));
      tr.appendChild(el("td", "utterance-cell", req.prompt));
      tr.appendChild(el("td", "mono meta-muted", req.expected_tool || "abstain"));
      tr.appendChild(el("td", "mono", r ? r.proof.status : "—"));
      const vt = el("td");
      vt.appendChild(el("span", `status-pill ${pillClassForDecision(dec === "PASS_TESTED" ? "PASS_TESTED" : dec)}`, dec));
      tr.appendChild(vt);
      tr.appendChild(el("td", "col-num meta-muted", r ? (r.source === "authored_fixture" ? "0 ms" : `${r.latency_ms} ms`) : "—"));
      tbody.appendChild(tr);
    }

    const exp = getSuiteExportBundle();
    ["suite-dl-json-btn", "suite-dl-md-btn", "suite-dl-sarif-btn"].forEach((id) => {
      document.getElementById(id).disabled = !exp;
    });
  }

  // =========================================================================
  // CUSTOM TOOLS & 6-STEP VERIFIED REMEDIATION
  // =========================================================================
  function renderStepper() {
    document.querySelectorAll("#remediation-stepper .step-item").forEach((li) => {
      const n = Number(li.dataset.step);
      li.classList.toggle("done", n < state.remediationStep);
      li.classList.toggle("active", n === state.remediationStep);
      if (n === state.remediationStep) li.setAttribute("aria-current", "step");
      else li.removeAttribute("aria-current");
    });
  }

  function renderCustomWorkflow() {
    renderStepper();
    const out = document.getElementById("custom-workflow-output");
    if (!state.customAudit) {
      out.classList.add("hidden");
      return;
    }
    out.classList.remove("hidden");
    clearChildren(out);
    const data = state.customAudit;

    // Steps 1 & 2: Detect & Explain (ORIGINAL EVIDENCE PRESERVED)
    const cDet = el("div", "wf-card");
    const hDet = el("div", "wf-head");
    const leftDet = el("div", "");
    leftDet.appendChild(el("strong", "", "1–2. Detect & Explain (Original Evidence) "));
    leftDet.appendChild(el("span", `status-pill ${pillClassForDecision(data.decision)}`, `${data.decision} (exit ${data.exit_code})`));
    hDet.appendChild(leftDet);
    hDet.appendChild(el("span", "mono meta-muted", `${data.verification_level} · ${data.scan_source} · ${data.latency_ms} ms`));
    cDet.appendChild(hDet);

    const bDet = el("div", "wf-body");
    for (const r of data.reasons || []) {
      bDet.appendChild(el("div", "meta-muted", `• ${r}`));
    }
    if (data.error_message) {
      bDet.appendChild(el("div", "status-pill status-warn", `${data.error_category || "error"}: ${data.error_message}`));
    }
    for (const f of data.findings || []) {
      const row = el("div", "finding-row");
      row.appendChild(el("strong", "mono", `${f.tool_name} · ${f.category} (${f.severity}, ${f.source})`));
      row.appendChild(el("div", "meta-muted", f.summary));
      if (f.failing_payload) {
        row.appendChild(el("pre", "code-box", `Witness: ${JSON.stringify(f.failing_payload)}`));
      }
      bDet.appendChild(row);
    }

    if ((data.replays || []).length) {
      const tblWrap = el("div", "table-scroll");
      const tbl = el("table", "ledger-table");
      const th = el("thead");
      const hr = el("tr");
      ["Probe", "Intent", "Catalog A", "Catalog B", "Verdict", "Action"].forEach((t) => hr.appendChild(el("th", "", t)));
      th.appendChild(hr);
      tbl.appendChild(th);
      const tb = el("tbody");
      for (const rep of data.replays) {
        const tr = el("tr");
        tr.appendChild(el("td", "mono", rep.probe.id));
        tr.appendChild(el("td", "", rep.probe.intent.toUpperCase()));
        tr.appendChild(el("td", "mono", rep.capture_a.tool_call ? `${rep.capture_a.tool_call.name}(${JSON.stringify(rep.capture_a.tool_call.arguments)})` : rep.capture_a.status));
        tr.appendChild(el("td", "mono", rep.capture_b.tool_call ? `${rep.capture_b.tool_call.name}(${JSON.stringify(rep.capture_b.tool_call.arguments)})` : rep.capture_b.status));
        const failedCell = Object.values(rep.cells || {}).find((c) => c.verdict !== "PASS");
        const vt = el("td");
        vt.appendChild(el("span", `status-pill ${failedCell ? pillClassForVerdict(failedCell.verdict) : "status-pass"}`, failedCell ? failedCell.verdict : "PASS"));
        tr.appendChild(vt);
        const at = el("td");
        if (failedCell) {
          const sBtn = el("button", "btn btn-outline btn-sm", "Save regression");
          sBtn.type = "button";
          sBtn.addEventListener("click", () => generateRegressionFromCustomProbe(rep));
          at.appendChild(sBtn);
        } else {
          at.appendChild(el("span", "meta-muted", "—"));
        }
        tr.appendChild(at);
        tb.appendChild(tr);
      }
      tbl.appendChild(tb);
      tblWrap.appendChild(tbl);
      bDet.appendChild(tblWrap);
    }
    cDet.appendChild(bDet);
    out.appendChild(cDet);

    // Steps 3–4: Propose Migration & Review (editable candidate JSON)
    const patch = data.expand_contract_patch;
    const cMig = el("div", "wf-card");
    const hMig = el("div", "wf-head");
    hMig.appendChild(el("strong", "", `3–4. Propose migration & Review (${patch?.strategy || "candidate"})`));
    const needsSrvOrConflict = Boolean(patch?.requires_server_changes || patch?.conflicting_dual_field_accepted === true);
    const migPillCls = !patch?.patch_schema_valid ? "status-hold" : needsSrvOrConflict ? "status-warn" : "status-pass";
    hMig.appendChild(el("span", `status-pill ${migPillCls}`, patch?.verification_label || "schema_checked_only"));
    cMig.appendChild(hMig);
    const bMig = el("div", "wf-body");
    bMig.appendChild(el("p", "meta-muted", patch?.rationale || ""));
    if (patch?.requires_server_changes) {
      bMig.appendChild(el("div", "status-pill status-warn", "Requires server handler changes before contracting legacy fields"));
    }
    if (patch?.conflicting_dual_field_accepted === true) {
      bMig.appendChild(el("div", "status-pill status-warn", "Warning: schema accepts conflicting legacy + explicit fields — server must reject conflicts"));
    }
    const ta = el("textarea", "json-editor");
    ta.id = "candidate-manifest-editor";
    ta.setAttribute("aria-label", "Editable candidate manifest JSON");
    ta.spellcheck = false;
    ta.value = state.candidateManifestText;
    ta.addEventListener("input", () => {
      state.candidateManifestText = ta.value;
      state.remediationStep = Math.max(state.remediationStep, 4);
      renderStepper();
    });
    bMig.appendChild(ta);

    const migBtns = el("div", "export-btn-row");
    const retestStatic = el("button", "btn btn-primary btn-sm", "5. Retest candidate (static)");
    retestStatic.type = "button";
    retestStatic.addEventListener("click", () => runRemediationRetest(false));
    const retestLive = el("button", "btn btn-outline btn-sm", "5. Retest candidate (live probes)");
    retestLive.type = "button";
    retestLive.addEventListener("click", () => runRemediationRetest(true));
    const dlCand = el("button", "btn btn-outline btn-sm", "Download reviewed candidate");
    dlCand.type = "button";
    dlCand.addEventListener("click", () => {
      const label = state.retestResult ? state.retestResult.decision : patch?.verification_label || "untested";
      downloadFile(`toolclash-candidate-${label.toLowerCase()}.json`, state.candidateManifestText, "application/json");
    });
    migBtns.appendChild(retestStatic);
    migBtns.appendChild(retestLive);
    migBtns.appendChild(dlCand);
    bMig.appendChild(migBtns);
    cMig.appendChild(bMig);
    out.appendChild(cMig);

    // Step 5: Retest Result (strictly separated layers!)
    if (state.retestResult) {
      const rt = state.retestResult;
      const cRet = el("div", "wf-card");
      const hRet = el("div", "wf-head");
      hRet.appendChild(el("strong", "", "5. Retest result (before & after preserved)"));
      hRet.appendChild(el("span", `status-pill ${pillClassForDecision(rt.decision)}`, `${rt.decision} (exit ${rt.exit_code})`));
      cRet.appendChild(hRet);
      const bRet = el("div", "wf-body");

      const layers = el("div", "retest-layers");
      const addLayer = (title, status, pillCls, note) => {
        const box = el("div", "layer-box");
        box.appendChild(el("div", "field-label", title));
        box.appendChild(el("div", `status-pill ${pillCls}`, status));
        box.appendChild(el("div", "meta-muted", note));
        layers.appendChild(box);
      };
      const isStaticOnly = !rt.behavioral_verification.live_probes_run;
      addLayer(
        "Schema validation",
        !rt.schema_validation.legacy_samples_valid ? "FAIL" : isStaticOnly ? "STATIC OK · NO LIVE RETEST" : "PASS",
        !rt.schema_validation.legacy_samples_valid ? "status-hold" : isStaticOnly ? "status-neutral" : "status-pass",
        "Draft 2020-12 syntax + legacy A sample payloads checked against candidate.",
      );
      addLayer(
        "Contract compatibility",
        !rt.contract_compatibility.compatible ? `${rt.contract_compatibility.break_count} BREAK(S)` : isStaticOnly ? "STATIC COMPATIBLE" : "COMPATIBLE",
        !rt.contract_compatibility.compatible ? "status-hold" : isStaticOnly ? "status-neutral" : "status-pass",
        "Checks removed tools, new required props, narrowed enums, and x_effect_contract.",
      );
      addLayer(
        "Behavioral testing",
        rt.behavioral_verification.status,
        rt.behavioral_verification.status === "PASS" ? "status-pass" : rt.behavioral_verification.status === "FAIL" ? "status-hold" : "status-warn",
        rt.behavioral_verification.live_probes_run
          ? `${rt.behavioral_verification.replay_count} live probe replays (${rt.behavioral_verification.failed_cells} failed).`
          : "No live probes executed in this retest.",
      );
      bRet.appendChild(layers);

      const ul = el("ul", "assumption-list");
      for (const a of rt.unverified_assumptions || []) ul.appendChild(el("li", "", a));
      bRet.appendChild(el("div", "field-label", "Unverified assumptions"));
      bRet.appendChild(ul);
      cRet.appendChild(bRet);
      out.appendChild(cRet);
    }

    // Step 6: Export (0 network calls — uses server ExportBundle)
    const exp = state.retestResult?.audit?.export || data.export;
    if (exp) {
      const cExp = el("div", "wf-card");
      const hExp = el("div", "wf-head");
      hExp.appendChild(el("strong", "", "6. Export evidence (0 network calls)"));
      hExp.appendChild(el("span", "mono meta-muted", `run_id: ${exp.run_id} · partial: ${String(exp.is_partial)}`));
      cExp.appendChild(hExp);
      const bExp = el("div", "wf-body");
      const row = el("div", "export-btn-row");
      const mkBtn = (label, fn) => {
        const b = el("button", "btn btn-outline btn-sm", label);
        b.type = "button";
        b.addEventListener("click", fn);
        return b;
      };
      row.appendChild(mkBtn("Download JSON bundle", () => downloadFile(`toolclash-${exp.run_id}.json`, JSON.stringify(exp, null, 2), "application/json")));
      row.appendChild(mkBtn("Download PR Markdown", () => downloadFile(`toolclash-${exp.run_id}.md`, exp.pr_markdown || "", "text/markdown")));
      row.appendChild(mkBtn("Download SARIF 2.1.0", () => downloadFile(`toolclash-${exp.run_id}.sarif`, JSON.stringify(exp.sarif || {}, null, 2), "application/json")));
      bExp.appendChild(row);
      cExp.appendChild(bExp);
      out.appendChild(cExp);
    }
  }

  function syncDemoPathUI() {
    let activeStep = 0;
    if (state.tab === "compare" && state.domain === "ecommerce" && !state.promptDirty) {
      if (state.pair === "AB" && state.caseId === "P01" && state.toolChoice === "validated" && !state.pin) activeStep = 1;
      else if (state.pair === "AB" && state.caseId === "P01" && state.toolChoice === "validated" && state.pin) activeStep = 2;
      else if (state.pair === "AB" && state.caseId === "P05" && !state.pin) activeStep = 3;
      else if (state.pair === "AC" && state.caseId === "P01") activeStep = 4;
    }
    document.querySelectorAll(".demo-step-btn").forEach((btn) => {
      const act = Number(btn.dataset.demo) === activeStep;
      btn.classList.toggle("active", act);
      btn.setAttribute("aria-pressed", act ? "true" : "false");
    });
  }

  function runDemoStep(step) {
    state.tab = "compare";
    state.domain = "ecommerce";
    state.source = "fixture";
    state.callerSide = "src";
    if (step === 1) {
      state.pair = "AB";
      state.toolChoice = "validated";
      state.pin = false;
      loadPromptFromBuiltinCase("P01");
      setStatus("Demo 1/4: P01 under tool_choice=validated — schema passes, yet A→B flips quote into FORBIDDEN_WRITE.");
    } else if (step === 2) {
      state.pair = "AB";
      state.toolChoice = "validated";
      state.pin = true;
      loadPromptFromBuiltinCase("P01");
      setStatus("Demo 2/4: Version pinning isolates cross-catalog routes in 180ms with 0 network calls.");
    } else if (step === 3) {
      state.pair = "AB";
      state.toolChoice = "any";
      state.pin = false;
      loadPromptFromBuiltinCase("P05");
      setStatus("Demo 3/4: P05 Telugu quote request still triggers FORBIDDEN_WRITE across mixed versions.");
    } else if (step === 4) {
      state.pair = "AC";
      state.toolChoice = "any";
      state.pin = false;
      loadPromptFromBuiltinCase("P01");
      setStatus("Demo 4/4: Compatible control A→C passes (SHARED, 0 FORBIDDEN_WRITE). Open Custom tools to audit any manifest with no x_effect_contract required.");
    }
    syncUrlParams();
    renderAll();
  }

  function renderAll() {
    syncTabs();
    syncPinUI();
    syncDemoPathUI();
    renderCompare();
    renderSuite();
    renderCustomWorkflow();
  }

  // =========================================================================
  // NETWORK ACTIONS (with captured requestKey stale-response guards)
  // =========================================================================
  function startElapsed(label) {
    const t0 = Date.now();
    // Announce start once to screen readers; tick elapsed seconds in aria-hidden span
    setStatus(label, false, "0s");
    const id = window.setInterval(() => {
      const elEl = document.getElementById("banner-elapsed");
      if (elEl) elEl.textContent = `${Math.floor((Date.now() - t0) / 1000)}s`;
    }, 1000);
    return () => window.clearInterval(id);
  }

  async function fetchWithTimeout(url, options, timeoutMs) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await fetch(url, { ...options, signal: controller.signal });
    } finally {
      window.clearTimeout(timer);
    }
  }

  async function runCompareAction() {
    if (inFlight.compare) return;
    const reqCtx = {
      domain: state.domain,
      pair: state.pair,
      caseId: state.caseId,
      toolChoice: state.toolChoice,
      storeKey: storeKey(state.pair, state.toolChoice),
      promptDirty: state.promptDirty,
      promptText: state.promptText.trim(),
      expectedEffect: state.expectedEffect,
      expectedTool: state.expectedTool,
      targetArg: state.targetArg.trim(),
      targetValue: state.targetValue.trim(),
    };
    if (!reqCtx.promptText) {
      setStatus("Enter a customer prompt before running.", true);
      return;
    }

    let customMA = null;
    let customMB = null;
    if (reqCtx.domain === "custom") {
      const parsed = parseCustomEditorManifests();
      if (parsed.error || !parsed.ma || !parsed.mb) {
        setStatus(`Invalid custom manifest JSON in editor: ${parsed.error || "empty"}`, true);
        return;
      }
      customMA = parsed.ma;
      customMB = parsed.mb;
    }

    inFlight.compare = true;
    const btn = document.getElementById("run-compare-btn");
    btn.disabled = true;
    btn.textContent = "Running…";
    const stopTimer = startElapsed("Calling Gemini (2 requests)…");
    try {
      const builtin = reqCtx.domain === "ecommerce" && !reqCtx.promptDirty;
      let resp;
      if (builtin) {
        resp = await fetchWithTimeout(
          "/api/compare",
          {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({
              case_id: reqCtx.caseId,
              pair: reqCtx.pair,
              tool_choice_mode: reqCtx.toolChoice,
            }),
          },
          45000,
        );
      } else {
        const dom = state.bootstrap?.domains?.[reqCtx.domain];
        const idY = reqCtx.pair === "AC" ? "C" : "B";
        const body = {
          prompt: reqCtx.promptText,
          pair: reqCtx.domain === "ecommerce" ? reqCtx.pair : "CUSTOM",
          expected_effect: reqCtx.expectedEffect,
          expected_tool: reqCtx.expectedEffect === "ABSTAIN" ? null : reqCtx.expectedTool || null,
          target_arg: reqCtx.targetArg || null,
          target_value: reqCtx.targetValue || null,
          tool_choice_mode: reqCtx.toolChoice,
        };
        if (reqCtx.domain === "custom") {
          body.manifest_a = customMA;
          body.manifest_b = customMB;
        } else if (reqCtx.domain !== "ecommerce" && dom) {
          body.manifest_a = dom.manifests.A;
          body.manifest_b = dom.manifests[idY];
        }
        resp = await fetchWithTimeout(
          "/api/explore",
          {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify(body),
          },
          45000,
        );
      }

      const parsed = await readJsonOrError(resp);
      if (!parsed.ok) {
        const msg = parsed.data?.detail?.message || parsed.data?.detail || parsed.errorText || `HTTP ${resp.status}`;
        setStatus(msg, true);
        return;
      }
      const data = parsed.data;

      // Full stale-response guard including expectations & promptDirty!
      if (builtin) {
        if (!state.liveCasesByKey[reqCtx.storeKey]) state.liveCasesByKey[reqCtx.storeKey] = {};
        state.liveCasesByKey[reqCtx.storeKey][reqCtx.caseId] = data;
        if (
          state.domain === reqCtx.domain &&
          state.pair === reqCtx.pair &&
          state.caseId === reqCtx.caseId &&
          state.toolChoice === reqCtx.toolChoice &&
          !state.promptDirty
        ) {
          state.source = "live";
          state.regressionPack = null;
        }
      } else if (
        state.domain === reqCtx.domain &&
        state.pair === reqCtx.pair &&
        state.toolChoice === reqCtx.toolChoice &&
        state.promptDirty === reqCtx.promptDirty &&
        state.promptText.trim() === reqCtx.promptText &&
        state.expectedEffect === reqCtx.expectedEffect &&
        state.expectedTool === reqCtx.expectedTool &&
        state.targetArg.trim() === reqCtx.targetArg &&
        state.targetValue.trim() === reqCtx.targetValue
      ) {
        state.exploreResult = data;
        state.source = "live";
        state.regressionPack = null;
      }

      syncUrlParams();
      renderAll();
      setStatus(`Live comparison complete (${data.mixed_decision} · ${data.latency_ms} ms · ${data.usage?.total_tokens || 0} tokens).`);
      await refreshHealthz();
    } catch (err) {
      setStatus(err.name === "AbortError" ? "Live comparison timed out after 45s." : `Comparison failed: ${err.message}`, true);
    } finally {
      stopTimer();
      inFlight.compare = false;
      btn.disabled = false;
      btn.textContent = "Run with Gemini (2 calls)";
    }
  }

  async function runSuiteAction() {
    if (inFlight.suite) return;
    const reqCtx = {
      pair: state.pair,
      toolChoice: state.toolChoice,
      storeKey: storeKey(state.pair, state.toolChoice),
    };
    inFlight.suite = true;
    const btn = document.getElementById("run-suite-btn");
    btn.disabled = true;
    btn.textContent = "Running…";
    const stopTimer = startElapsed(`Running live 16-case suite for ${reqCtx.pair} (${reqCtx.toolChoice})…`);
    try {
      const resp = await fetchWithTimeout(
        "/api/suite",
        {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({ pair: reqCtx.pair, tool_choice_mode: reqCtx.toolChoice }),
        },
        180000,
      );
      const data = await resp.json();
      if (!resp.ok) {
        setStatus(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      // Always store under captured storeKey — never overwrite another pair/mode!
      state.liveSuitesByKey[reqCtx.storeKey] = data;
      if (!state.liveCasesByKey[reqCtx.storeKey]) state.liveCasesByKey[reqCtx.storeKey] = {};
      for (const c of data.cases || []) {
        state.liveCasesByKey[reqCtx.storeKey][c.case_id] = c;
      }
      if (state.pair === reqCtx.pair && state.toolChoice === reqCtx.toolChoice) {
        state.source = "live";
      }
      syncUrlParams();
      renderAll();
      setStatus(`Suite ${reqCtx.pair} complete: ${data.summary.decision} (${data.summary.passed} pass, ${data.summary.failed} fail, ${data.summary.incomplete} incomplete).`);
      await refreshHealthz();
    } catch (err) {
      setStatus(err.name === "AbortError" ? "Live 16-case suite timed out after 180s." : `Live suite failed: ${err.message}`, true);
    } finally {
      stopTimer();
      inFlight.suite = false;
      btn.disabled = false;
      btn.textContent = "Run all 16 (32 calls)";
    }
  }

  async function saveRegressionAction() {
    const res = getActiveCompareResult();
    const { ma, mb } = getActiveManifests();
    if (!res || !ma || !mb) return;
    try {
      const body = {
        case_id: res.case_id,
        prompt: state.promptText.trim() || getBuiltinRequest(res.case_id)?.prompt || "Regression case",
        expected_effect: state.expectedEffect,
        expected_tool: state.expectedEffect === "ABSTAIN" ? null : state.expectedTool || null,
        target_arg: state.targetArg.trim() || null,
        target_value: state.targetValue.trim() || null,
        mode: state.expectedEffect === "ABSTAIN" ? "auto" : "any",
        tool_choice_mode: state.toolChoice,
        manifest_a: ma,
        manifest_b: mb,
        capture_a: res.captures?.[res.catalog_x] || null,
        capture_b: res.captures?.[res.catalog_y] || null,
      };
      const resp = await fetch("/api/generate-regression", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setStatus(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.regressionPack = data;
      renderRegressionStrip();
      setStatus(`Generated executable regression test: ${data.filename_py} + ${data.filename_json}.`);
    } catch (err) {
      setStatus(`Failed to generate regression test: ${err.message}`, true);
    }
  }

  async function generateRegressionFromCustomProbe(rep) {
    if (!state.customManifestA || !state.customManifestB) return;
    try {
      const resp = await fetch("/api/generate-regression", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          case_id: rep.probe.id,
          prompt: rep.probe.prompt,
          expected_effect: rep.probe.intent.toUpperCase(),
          expected_tool: rep.probe.expected_tool || null,
          target_arg: rep.probe.target_arg || null,
          target_value: rep.probe.target_value || null,
          mode: rep.probe.mode,
          tool_choice_mode: state.toolChoice,
          manifest_a: state.customManifestA,
          manifest_b: state.customManifestB,
          capture_a: rep.capture_a,
          capture_b: rep.capture_b,
        }),
      });
      const pack = await resp.json();
      if (!resp.ok) {
        setStatus(pack.detail?.message || pack.detail || `HTTP ${resp.status}`, true);
        return;
      }
      downloadFile(pack.filename_py, pack.python_test_code, "text/x-python");
      downloadFile(pack.filename_json, JSON.stringify(pack.evidence_json, null, 2), "application/json");
      setStatus(`Downloaded ${pack.filename_py} and ${pack.filename_json}.`);
    } catch (err) {
      setStatus(`Regression export failed: ${err.message}`, true);
    }
  }

  async function runCustomAuditAction() {
    if (inFlight.audit) return;
    let ma;
    let mb;
    try {
      ma = JSON.parse(document.getElementById("manifest-a-input").value.trim());
      mb = JSON.parse(document.getElementById("manifest-b-input").value.trim());
    } catch (err) {
      setStatus(`Invalid JSON in manifest editor: ${err.message}`, true);
      return;
    }
    const runLive = document.getElementById("audit-live-checkbox").checked;
    inFlight.audit = true;
    const btn = document.getElementById("run-audit-btn");
    btn.disabled = true;
    btn.textContent = runLive ? "Auditing…" : "Diffing…";
    const stopTimer = startElapsed(runLive ? "Running live Gemini drift audit…" : "Running deterministic compatibility check…");
    try {
      const resp = await fetchWithTimeout(
        "/api/audit-custom",
        {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({
            manifest_a: ma,
            manifest_b: mb,
            run_live_probes: runLive,
            tool_choice_mode: state.toolChoice,
          }),
        },
        120000,
      );
      const data = await resp.json();
      if (!resp.ok) {
        setStatus(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.customManifestA = ma;
      state.customManifestB = mb;
      state.customAudit = data;
      state.retestResult = null;
      state.candidateManifestText = JSON.stringify(data.expand_contract_patch?.patched_manifest || ma, null, 2);
      state.remediationStep = 4;
      renderCustomWorkflow();
      setStatus(`Custom audit complete: ${data.decision} (exit ${data.exit_code}).`);
      await refreshHealthz();
    } catch (err) {
      setStatus(err.name === "AbortError" ? "Custom audit timed out after 120s." : `Custom audit failed: ${err.message}`, true);
    } finally {
      stopTimer();
      inFlight.audit = false;
      btn.disabled = false;
      btn.textContent = "1–2. Detect & Explain";
    }
  }

  async function runRemediationRetest(runLive) {
    if (inFlight.retest || !state.customManifestA) return;
    const capturedText = state.candidateManifestText;
    let cand;
    try {
      cand = JSON.parse(capturedText.trim());
    } catch (err) {
      setStatus(`Invalid JSON in candidate manifest editor: ${err.message}`, true);
      return;
    }
    inFlight.retest = true;
    const retestBtns = Array.from(document.querySelectorAll("#custom-workflow-output .wf-card button")).filter((b) => b.textContent.includes("Retest"));
    retestBtns.forEach((b) => { b.disabled = true; });
    const stopTimer = startElapsed(runLive ? "Retesting candidate with live Gemini probes…" : "Retesting candidate schema & contract…");
    try {
      const resp = await fetchWithTimeout(
        "/api/retest-remediation",
        {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({
            manifest_a: state.customManifestA,
            candidate_manifest: cand,
            run_live_probes: runLive,
            tool_choice_mode: state.toolChoice,
          }),
        },
        120000,
      );
      const parsed = await readJsonOrError(resp);
      if (!parsed.ok) {
        setStatus(parsed.data?.detail?.message || parsed.data?.detail || parsed.errorText || `HTTP ${resp.status}`, true);
        return;
      }
      if (state.candidateManifestText === capturedText) {
        state.retestResult = parsed.data;
        state.remediationStep = 6;
        renderCustomWorkflow();
      }
      setStatus(`Remediation retest complete: ${parsed.data.decision} (exit ${parsed.data.exit_code}). Original evidence preserved.`);
      await refreshHealthz();
    } catch (err) {
      setStatus(err.name === "AbortError" ? "Remediation retest timed out." : `Retest failed: ${err.message}`, true);
    } finally {
      stopTimer();
      inFlight.retest = false;
      retestBtns.forEach((b) => { b.disabled = false; });
    }
  }

  function loadCustomExamples(kind) {
    if (kind === "sms") {
      const sms = state.bootstrap?.domains?.sms;
      if (!sms) return;
      document.getElementById("manifest-a-input").value = JSON.stringify(sms.manifests.A, null, 2);
      document.getElementById("manifest-b-input").value = JSON.stringify(sms.manifests.B, null, 2);
      return;
    }
    const ex = state.bootstrap?.examples;
    if (!ex) return;
    document.getElementById("manifest-a-input").value = JSON.stringify(ex.orders_old, null, 2);
    document.getElementById("manifest-b-input").value = JSON.stringify(ex.orders_new, null, 2);
  }

  function wireEvents() {
    // Header tabs + keyboard roving (ArrowLeft / ArrowRight / Home / End)
    const tabBtns = Array.from(document.querySelectorAll(".htab-btn"));
    tabBtns.forEach((btn, idx) => {
      btn.addEventListener("click", () => {
        state.tab = btn.dataset.tab;
        syncUrlParams();
        renderAll();
      });
      btn.addEventListener("keydown", (evt) => {
        let next = -1;
        if (evt.key === "ArrowRight") next = (idx + 1) % tabBtns.length;
        else if (evt.key === "ArrowLeft") next = (idx - 1 + tabBtns.length) % tabBtns.length;
        else if (evt.key === "Home") next = 0;
        else if (evt.key === "End") next = tabBtns.length - 1;
        if (next >= 0) {
          evt.preventDefault();
          tabBtns[next].focus();
          tabBtns[next].click();
        }
      });
    });

    // Demo Path quick-jump strip
    document.querySelectorAll(".demo-step-btn").forEach((btn) => {
      btn.addEventListener("click", () => runDemoStep(Number(btn.dataset.demo)));
    });

    // Settings drawer
    const drawer = document.getElementById("settings-drawer");
    document.getElementById("settings-btn").addEventListener("click", () => {
      const open = drawer.classList.toggle("hidden") === false;
      document.getElementById("settings-btn").setAttribute("aria-expanded", open ? "true" : "false");
    });

    document.getElementById("byok-save-btn").addEventListener("click", () => {
      state.byokKey = document.getElementById("byok-input").value.trim();
      document.getElementById("byok-status").textContent = state.byokKey ? "Key held in memory for this session only." : "Cleared.";
      refreshHealthz();
    });
    document.getElementById("byok-clear-btn").addEventListener("click", () => {
      state.byokKey = "";
      document.getElementById("byok-input").value = "";
      document.getElementById("byok-status").textContent = "Cleared.";
      refreshHealthz();
    });

    document.getElementById("copy-link-btn").addEventListener("click", async () => {
      syncUrlParams();
      const url = window.location.href;
      try {
        await navigator.clipboard.writeText(url);
        setStatus("Copied deep link (restores selection only — live captures are not shared in URLs).");
      } catch {
        setStatus(`Link: ${url}`);
      }
    });

    // Compare controls (clear stale results when prompt or expectations change)
    const onInputChanged = () => {
      state.promptDirty = true;
      state.exploreResult = null;
      state.regressionPack = null;
      renderCompare();
    };
    document.getElementById("byo-prompt-input").addEventListener("input", (e) => {
      state.promptText = e.target.value;
      state.promptDirty = true;
      state.exploreResult = null;
      state.regressionPack = null;
      document.getElementById("exp-custom-badge").textContent = `Custom exploratory (${state.domain})`;
    });
    document.getElementById("exp-intent").addEventListener("change", (e) => {
      state.expectedEffect = e.target.value;
      onInputChanged();
    });
    document.getElementById("exp-tool").addEventListener("change", (e) => {
      state.expectedTool = e.target.value;
      onInputChanged();
    });
    document.getElementById("exp-target-arg").addEventListener("input", (e) => {
      state.targetArg = e.target.value;
      state.promptDirty = true;
      state.exploreResult = null;
    });
    document.getElementById("exp-target-val").addEventListener("input", (e) => {
      state.targetValue = e.target.value;
      state.promptDirty = true;
      state.exploreResult = null;
    });

    document.querySelectorAll("#pair-toggle .seg-btn, #suite-pair-toggle .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.pair = b.dataset.pair;
        state.exploreResult = null;
        state.regressionPack = null;
        syncUrlParams();
        renderAll();
      });
    });

    document.querySelectorAll("#tool-choice-toggle .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.toolChoice = b.dataset.tc;
        state.exploreResult = null;
        syncUrlParams();
        renderAll();
      });
    });

    document.querySelectorAll("#caller-toggle .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.callerSide = b.dataset.caller;
        renderCompare();
      });
    });

    const togglePin = () => {
      state.pin = !state.pin;
      syncUrlParams();
      syncPinUI();
      renderCompare();
      renderSuite();
    };
    document.getElementById("pin-toggle").addEventListener("click", togglePin);
    document.getElementById("suite-pin-toggle").addEventListener("click", togglePin);

    document.getElementById("compare-ac-btn").addEventListener("click", () => {
      state.pair = "AC";
      state.pin = false;
      state.exploreResult = null;
      state.regressionPack = null;
      syncUrlParams();
      renderAll();
    });

    document.getElementById("run-compare-btn").addEventListener("click", runCompareAction);
    document.getElementById("replay-example-btn").addEventListener("click", () => {
      state.domain = "ecommerce";
      state.promptDirty = false;
      state.source = "fixture";
      loadPromptFromBuiltinCase(state.caseId);
      syncUrlParams();
      renderAll();
      setStatus("Replayed offline authored fixture (0 Gemini calls).");
    });

    document.getElementById("save-regression-btn").addEventListener("click", saveRegressionAction);
    document.getElementById("download-reg-py-btn").addEventListener("click", () => {
      if (state.regressionPack) downloadFile(state.regressionPack.filename_py, state.regressionPack.python_test_code, "text/x-python");
    });
    document.getElementById("download-reg-json-btn").addEventListener("click", () => {
      if (state.regressionPack) downloadFile(state.regressionPack.filename_json, JSON.stringify(state.regressionPack.evidence_json, null, 2), "application/json");
    });

    // Lower tabs + keyboard roving (ArrowLeft / ArrowRight / Home / End)
    const utabBtns = Array.from(document.querySelectorAll(".utab-btn"));
    utabBtns.forEach((b, idx) => {
      b.addEventListener("click", () => {
        state.subtab = b.dataset.subtab;
        renderLowerPanels(getActiveCompareResult());
      });
      b.addEventListener("keydown", (evt) => {
        let next = -1;
        if (evt.key === "ArrowRight") next = (idx + 1) % utabBtns.length;
        else if (evt.key === "ArrowLeft") next = (idx - 1 + utabBtns.length) % utabBtns.length;
        else if (evt.key === "Home") next = 0;
        else if (evt.key === "End") next = utabBtns.length - 1;
        if (next >= 0) {
          evt.preventDefault();
          utabBtns[next].focus();
          utabBtns[next].click();
        }
      });
    });
    document.getElementById("toggle-migration-btn").addEventListener("click", () => {
      state.showMigration = !state.showMigration;
      renderLowerPanels(getActiveCompareResult());
    });

    // Compare zero-call exports
    const dlCompareExport = (kind) => {
      const exp = getActiveCompareResult()?.export;
      if (!exp) return;
      if (kind === "json") downloadFile(`toolclash-${exp.run_id}.json`, JSON.stringify(exp, null, 2), "application/json");
      if (kind === "md") downloadFile(`toolclash-${exp.run_id}.md`, exp.pr_markdown || "", "text/markdown");
      if (kind === "sarif") downloadFile(`toolclash-${exp.run_id}.sarif`, JSON.stringify(exp.sarif || {}, null, 2), "application/json");
    };
    document.getElementById("cmp-dl-json-btn").addEventListener("click", () => dlCompareExport("json"));
    document.getElementById("cmp-dl-md-btn").addEventListener("click", () => dlCompareExport("md"));
    document.getElementById("cmp-dl-sarif-btn").addEventListener("click", () => dlCompareExport("sarif"));

    // Suite controls
    document.querySelectorAll("#suite-source-toggle .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.source = b.dataset.source;
        syncUrlParams();
        renderAll();
      });
    });
    document.getElementById("run-suite-btn").addEventListener("click", runSuiteAction);
    document.getElementById("suite-search").addEventListener("input", (e) => {
      state.suiteSearch = e.target.value || "";
      renderSuite();
    });
    document.querySelectorAll("#suite-filters .chip-btn").forEach((c) => {
      c.addEventListener("click", () => {
        state.suiteFilter = c.dataset.filter;
        renderSuite();
      });
    });

    const dlSuiteExport = (kind) => {
      const exp = getSuiteExportBundle();
      if (!exp) return;
      if (kind === "json") downloadFile(`toolclash-suite-${exp.run_id}.json`, JSON.stringify(exp, null, 2), "application/json");
      if (kind === "md") downloadFile(`toolclash-suite-${exp.run_id}.md`, exp.pr_markdown || "", "text/markdown");
      if (kind === "sarif") downloadFile(`toolclash-suite-${exp.run_id}.sarif`, JSON.stringify(exp.sarif || {}, null, 2), "application/json");
    };
    document.getElementById("suite-dl-json-btn").addEventListener("click", () => dlSuiteExport("json"));
    document.getElementById("suite-dl-md-btn").addEventListener("click", () => dlSuiteExport("md"));
    document.getElementById("suite-dl-sarif-btn").addEventListener("click", () => dlSuiteExport("sarif"));

    // Custom tools controls
    document.getElementById("load-example-btn").addEventListener("click", () => loadCustomExamples("orders"));
    document.getElementById("load-sms-example-btn").addEventListener("click", () => loadCustomExamples("sms"));
    document.getElementById("bridge-to-compare-btn").addEventListener("click", () => {
      loadPromptFromDomain("custom");
      state.tab = "compare";
      syncUrlParams();
      renderAll();
      setStatus("Loaded Custom tools manifests into Compare. Enter any EN/HI/TE prompt and click Run with Gemini.");
    });
    document.getElementById("run-audit-btn").addEventListener("click", runCustomAuditAction);

    const bindUpload = (inputId, targetId) => {
      document.getElementById(inputId).addEventListener("change", async (evt) => {
        const file = evt.target.files?.[0];
        if (!file) return;
        document.getElementById(targetId).value = await file.text();
      });
    };
    bindUpload("upload-a", "manifest-a-input");
    bindUpload("upload-b", "manifest-b-input");
  }

  async function init() {
    readUrlParams();
    wireEvents();
    try {
      const resp = await fetch("/api/bootstrap");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.bootstrap = await resp.json();
      loadPromptFromDomain(state.domain);
      loadCustomExamples("orders");
      syncUrlParams();
      renderAll();
      await refreshHealthz();
    } catch (err) {
      setStatus(`Failed to load ToolClash data: ${err.message}`, true);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
