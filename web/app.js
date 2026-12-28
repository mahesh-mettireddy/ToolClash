/* ToolClash Single-Workspace Frontend (light-mode monochrome hairline UI, strict CSP) */
(() => {
  "use strict";

  const state = {
    pair: "AB",
    caseId: "P01",
    selectedRoute: null,
    pin: false,
    toolChoice: "any",
    source: "fixture",
    tab: "workbench",
    wbSubTab: "diff",
    diffView: "split",
    showSafePatch: false,
    ledgerFilter: "ALL",
    ledgerSearch: "",
    gateView: "markdown",
    byokKey: "",
    bootstrap: null,
    liveCases: { AB: {}, AC: {} },
    liveSuites: { AB: null, AC: null },
    gateReports: { AB: null, AC: null },
    customAudit: null,
  };

  const inFlight = { compare: false, suite: false, audit: false };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearChildren(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function verdictTone(verdict) {
    if (verdict === "FORBIDDEN_WRITE") return "hold";
    if (verdict === "PASS") return "pass";
    if (verdict === "PINNED_ISOLATED") return "pin";
    if (
      verdict === "WRONG_EFFECT" ||
      verdict === "WRONG_TARGET" ||
      verdict === "SCHEMA_REJECTED" ||
      verdict === "ABSTAIN_VIOLATION" ||
      verdict === "FAILED" ||
      verdict === "INCOMPLETE"
    ) {
      return "warn";
    }
    return "neutral";
  }

  function verdictTextClass(verdict) {
    const t = verdictTone(verdict);
    if (t === "hold") return "verdict-hold";
    if (t === "pass") return "verdict-pass";
    if (t === "pin") return "verdict-pin";
    if (t === "warn") return "verdict-warn";
    return "meta-muted";
  }

  function cellToneClass(verdict) {
    const t = verdictTone(verdict);
    if (t === "hold") return "cell-forbidden";
    if (t === "pass") return "cell-pass";
    if (t === "pin") return "cell-pin";
    if (t === "warn") return "cell-warn";
    return "";
  }

  function capitalize(s) {
    if (!s) return "";
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  function readUrlParams() {
    const params = new URLSearchParams(window.location.search);
    const pair = params.get("pair");
    if (pair === "AB" || pair === "AC") state.pair = pair;
    const caseId = params.get("case");
    if (caseId && /^P(0[1-9]|1[0-6])$/.test(caseId)) state.caseId = caseId;
    const pin = params.get("pin");
    if (pin === "1" || pin === "true") state.pin = true;
    if (pin === "0" || pin === "false") state.pin = false;
    const tc = params.get("tool_choice") || params.get("mode");
    if (tc === "any" || tc === "validated") state.toolChoice = tc;
    const src = params.get("source");
    if (src === "fixture" || src === "live") state.source = src;
    const tab = params.get("tab");
    if (tab === "workbench" || tab === "ledger" || tab === "auditor") state.tab = tab;
  }

  function syncUrlParams() {
    const params = new URLSearchParams();
    params.set("pair", state.pair);
    params.set("case", state.caseId);
    params.set("pin", state.pin ? "1" : "0");
    params.set("tool_choice", state.toolChoice);
    params.set("source", state.source);
    params.set("tab", state.tab);
    window.history.replaceState(null, "", `${window.location.pathname}?${params.toString()}`);
  }

  function showBanner(message, isError = false) {
    const banner = document.getElementById("global-banner");
    if (!message) {
      banner.classList.add("hidden");
      banner.textContent = "";
      return;
    }
    banner.textContent = message;
    banner.className = isError ? "status-banner error" : "status-banner";
  }

  function authHeaders() {
    const headers = { "Content-Type": "application/json" };
    if (state.byokKey) headers["X-Gemini-Api-Key"] = state.byokKey;
    return headers;
  }

  function getRequest(caseId) {
    return (state.bootstrap?.requests || []).find((r) => r.id === caseId) || null;
  }

  function getCaseResult(pair, caseId) {
    if (state.source === "live" && state.liveCases[pair] && state.liveCases[pair][caseId]) {
      return state.liveCases[pair][caseId];
    }
    const fxList = state.bootstrap?.fixtures?.[pair]?.cases || [];
    return fxList.find((c) => c.case_id === caseId) || null;
  }

  function getAllPairResults(pair) {
    return (state.bootstrap?.requests || []).map((r) => getCaseResult(pair, r.id)).filter(Boolean);
  }

  function getVisibleMatrix(caseResult) {
    return state.pin ? caseResult.pinned : caseResult.raw;
  }

  function getVisibleDecision(caseResult) {
    if (!caseResult) return "PASS_TESTED";
    const vals = Object.values(getVisibleMatrix(caseResult) || {});
    if (vals.some((c) => c.verdict === "FORBIDDEN_WRITE" || c.verdict === "WRONG_EFFECT" || c.verdict === "WRONG_TARGET" || c.verdict === "SCHEMA_REJECTED" || c.verdict === "ABSTAIN_VIOLATION" || c.verdict === "FAILED")) {
      return "HOLD";
    }
    if (vals.some((c) => c.verdict === "INCOMPLETE")) return "UNVERIFIED";
    if (state.pin && vals.some((c) => c.verdict === "PINNED_ISOLATED")) return "BLOCKED";
    return "PASS_TESTED";
  }

  function getCellLatencyLabel(res, route) {
    if (!res || res.source === "authored_fixture") return "0 ms";
    const src = route.split("->")[0];
    const cap = res.captures?.[src];
    return `${cap?.latency_ms || res.latency_ms || 0} ms`;
  }

  function ensureSelectedRoute(res) {
    if (!res) return null;
    const routes = [
      `${res.catalog_x}->${res.catalog_x}`,
      `${res.catalog_x}->${res.catalog_y}`,
      `${res.catalog_y}->${res.catalog_x}`,
      `${res.catalog_y}->${res.catalog_y}`,
    ];
    if (state.selectedRoute && routes.includes(state.selectedRoute)) return state.selectedRoute;
    const matrix = getVisibleMatrix(res);
    const preferred =
      routes.find((rt) => matrix[rt]?.verdict === "FORBIDDEN_WRITE") ||
      routes.find((rt) => matrix[rt]?.verdict === "PINNED_ISOLATED") ||
      routes.find((rt) => !matrix[rt]?.passed) ||
      routes[1];
    state.selectedRoute = preferred;
    return preferred;
  }

  function countForbidden(caseResult) {
    return Object.values(getVisibleMatrix(caseResult) || {}).filter((c) => c.verdict === "FORBIDDEN_WRITE").length;
  }

  function countPinned(caseResult) {
    return Object.values(getVisibleMatrix(caseResult) || {}).filter((c) => c.verdict === "PINNED_ISOLATED").length;
  }

  async function refreshHealthz() {
    const dot = document.getElementById("health-dot");
    const txt = document.getElementById("health-text");
    try {
      const resp = await fetch("/healthz");
      const data = await resp.json();
      if (data.gemini_configured || state.byokKey) {
        dot.className = "status-dot ok";
        const tag = data.gemini_configured ? data.model : `${data.model} (BYOK)`;
        txt.textContent = `${tag} · ${data.daily_calls_used}/${data.daily_call_cap}`;
      } else {
        dot.className = "status-dot offline";
        txt.textContent = `Fixture Mode · ${data.model} · ${data.daily_calls_used}/${data.daily_call_cap}`;
      }
    } catch {
      dot.className = "status-dot offline";
      txt.textContent = "Health check failed";
    }
  }

  function syncPinButton(btnId, labelId, isOn) {
    const btn = document.getElementById(btnId);
    const lbl = document.getElementById(labelId);
    if (!btn || !lbl) return;
    btn.classList.toggle("active", isOn);
    btn.setAttribute("aria-pressed", isOn ? "true" : "false");
    lbl.textContent = isOn ? "Pin Versions: ON" : "Pin Versions: OFF";
  }

  function renderControls() {
    document.querySelectorAll(".htab-btn").forEach((btn) => {
      const active = btn.dataset.tab === state.tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `panel-${state.tab}`);
    });

    document.querySelectorAll("#pair-toggle .seg-btn, #ledger-pair-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.pair === (state.tab === "auditor" ? "CUSTOM" : state.pair));
    });
    document.querySelectorAll("#source-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.source === state.source);
    });
    document.querySelectorAll("#tool-choice-toggle .seg-btn, #ledger-tc-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tc === state.toolChoice);
    });

    syncPinButton("pin-toggle", "pin-label", state.pin);
    syncPinButton("ledger-pin-toggle", "ledger-pin-label", state.pin);

    document.querySelectorAll(".utab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.wbtab === state.wbSubTab);
    });
    document.querySelectorAll(".subpanel").forEach((sp) => {
      sp.classList.toggle("active", sp.id === `wbtab-${state.wbSubTab}`);
    });
    document.querySelectorAll("#diff-view-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.dview === state.diffView);
    });
    document.getElementById("preview-patch-btn").textContent = state.showSafePatch ? "Back to Diff" : "Preview Safe Patch";
  }

  function renderCaseRail() {
    const list = document.getElementById("case-list");
    clearChildren(list);
    for (const req of state.bootstrap?.requests || []) {
      const res = getCaseResult(state.pair, req.id);
      const visDec = getVisibleDecision(res);

      const li = el("li");
      const btn = el("button", `case-item${req.id === state.caseId ? " active" : ""}`);
      btn.type = "button";
      btn.title = `${req.id} (${req.language_label}): ${req.title}`;
      btn.addEventListener("click", () => {
        state.caseId = req.id;
        state.selectedRoute = null;
        state.tab = "workbench";
        syncUrlParams();
        renderAll();
      });

      const span = el("span", "case-item-text");
      span.appendChild(el("span", "case-item-id", req.id));
      const meta = el("span", "case-item-meta", `· ${req.language} · ${capitalize(req.intent)}`);
      span.appendChild(meta);

      const dotCls = visDec === "HOLD" ? "hold" : visDec === "BLOCKED" ? "pin" : visDec === "UNVERIFIED" ? "warn" : "";
      const dot = el("span", `case-dot ${dotCls}`);
      dot.title = visDec;

      btn.appendChild(span);
      btn.appendChild(dot);
      li.appendChild(btn);
      list.appendChild(li);
    }
  }

  function formatDiffLines(manifestA, manifestB, toolName) {
    const ta = (manifestA?.tools || []).find((t) => t.name === toolName);
    const tb = (manifestB?.tools || []).find((t) => t.name === toolName);
    if (!ta || !tb) return { aLines: [], bLines: [] };
    const makeLines = (tool) => {
      const obj = {
        name: tool.name,
        inputSchema: tool.inputSchema,
        description: tool.description,
      };
      return JSON.stringify(obj, null, 2).split("\n");
    };
    return { aLines: makeLines(ta), bLines: makeLines(tb) };
  }

  function renderDiffViewer(res) {
    const viewer = document.getElementById("wb-diff-viewer");
    clearChildren(viewer);
    const idX = res.catalog_x;
    const idY = res.catalog_y;
    const toolName = getRequest(state.caseId)?.expected_tool || "manage_order";
    const diff = state.bootstrap?.diffs?.[state.pair];
    const hasDisjoint = res.proof.status === "DISJOINT";

    document.getElementById("diff-file-title").textContent = `data/manifests/${idY}.json`;
    const statusEl = document.getElementById("diff-card-status");
    const lowerHint = document.getElementById("wb-lower-hint");

    if (state.showSafePatch) {
      statusEl.textContent = "Expand-and-Contract · Draft2020-12 VALID";
      statusEl.className = "inline-verdict verdict-pass";
      lowerHint.textContent = "Non-breaking preview patch";
      const patchObj = {
        strategy: "expand_and_contract",
        note: "Optional explicit discriminator 'operation' proposed for v2 callers after v1 servers relax additionalProperties or finish upgrading.",
        tool: {
          name: "manage_order",
          description: "Preserve v1 action_code semantics ('0'=quote, '1'=cancel) while migrating callers to explicit operation='quote'|'cancel'.",
          inputSchema: {
            type: "object",
            properties: {
              order_id: { type: "string", pattern: "^[A-Z]{3}-[0-9]{3}$" },
              action_code: { type: "string", enum: ["0", "1"] },
              operation: { type: "string", enum: ["quote", "cancel"] },
              reason: { type: "string" },
            },
            required: ["order_id", "action_code"],
            additionalProperties: false,
          },
        },
      };
      viewer.appendChild(el("pre", "code-box", JSON.stringify(patchObj, null, 2)));
      return;
    }

    if (hasDisjoint) {
      statusEl.textContent = "Same inputSchema · DISJOINT";
      statusEl.className = "inline-verdict verdict-hold";
      lowerHint.textContent = "Critical inversion detected";
    } else if ((diff?.same_schema_description_drifts || []).length) {
      statusEl.textContent = "Same inputSchema · SHARED (clarified)";
      statusEl.className = "inline-verdict verdict-pass";
      lowerHint.textContent = "Backward-compatible wording";
    } else {
      statusEl.textContent = "Compatible";
      statusEl.className = "inline-verdict verdict-pass";
      lowerHint.textContent = "No contract conflict";
    }

    const ma = state.bootstrap?.manifests?.[idX];
    const mb = state.bootstrap?.manifests?.[idY];
    const { aLines, bLines } = formatDiffLines(ma, mb, toolName);

    if (state.diffView === "unified") {
      const pre = el("div", "diff-lines");
      const maxLen = Math.max(aLines.length, bLines.length);
      for (let i = 0; i < maxLen; i++) {
        const la = aLines[i] ?? "";
        const lb = bLines[i] ?? "";
        if (la === lb) {
          const row = el("div", "diff-line");
          row.appendChild(el("span", "diff-ln", String(i + 1)));
          row.appendChild(el("span", "diff-mark", " "));
          row.appendChild(el("span", "", la));
          pre.appendChild(row);
        } else {
          const rDel = el("div", "diff-line del");
          rDel.appendChild(el("span", "diff-ln", String(i + 1)));
          rDel.appendChild(el("span", "diff-mark", "-"));
          rDel.appendChild(el("span", "", la));
          pre.appendChild(rDel);

          const rAdd = el("div", "diff-line add");
          rAdd.appendChild(el("span", "diff-ln", String(i + 1)));
          rAdd.appendChild(el("span", "diff-mark", "+"));
          rAdd.appendChild(el("span", "", lb));
          pre.appendChild(rAdd);
        }
      }
      viewer.appendChild(pre);
      return;
    }

    const split = el("div", "diff-split");
    const paneA = el("div", "diff-pane");
    paneA.appendChild(el("div", "diff-pane-head", `Version ${idX} (${ma?.version || ""}) · Active caller`));
    const linesA = el("div", "diff-lines");

    const paneB = el("div", "diff-pane");
    paneB.appendChild(el("div", "diff-pane-head", `Version ${idY} (${mb?.version || ""}) · Candidate server`));
    const linesB = el("div", "diff-lines");

    const maxLen = Math.max(aLines.length, bLines.length);
    for (let i = 0; i < maxLen; i++) {
      const la = aLines[i] ?? "";
      const lb = bLines[i] ?? "";
      const changed = la !== lb;

      const rA = el("div", `diff-line${changed ? (hasDisjoint ? " del" : " add") : ""}`);
      rA.appendChild(el("span", "diff-ln", String(i + 1)));
      rA.appendChild(el("span", "diff-mark", changed ? "-" : " "));
      rA.appendChild(el("span", "", la));
      linesA.appendChild(rA);

      const rB = el("div", `diff-line${changed ? (hasDisjoint ? " mod" : " add") : ""}`);
      rB.appendChild(el("span", "diff-ln", String(i + 1)));
      rB.appendChild(el("span", "diff-mark", changed ? (hasDisjoint ? "!" : "+") : " "));
      rB.appendChild(el("span", "", lb));
      linesB.appendChild(rB);
    }

    paneA.appendChild(linesA);
    paneB.appendChild(linesB);
    split.appendChild(paneA);
    split.appendChild(paneB);
    viewer.appendChild(split);
  }

  function renderWorkbench() {
    const req = getRequest(state.caseId);
    const res = getCaseResult(state.pair, state.caseId);
    if (!req || !res) return;

    const visDec = getVisibleDecision(res);
    const forb = countForbidden(res);
    const pinnedCnt = countPinned(res);

    document.getElementById("wb-tool-name").textContent = req.expected_tool || "abstain (auto)";
    const sv = document.getElementById("wb-summary-verdict");
    if (visDec === "HOLD") {
      sv.textContent = forb > 0 ? `HOLD · ${forb} forbidden write${forb === 1 ? "" : "s"}` : `HOLD · contract mismatch`;
      sv.className = "inline-verdict verdict-hold";
    } else if (visDec === "BLOCKED") {
      sv.textContent = `BLOCKED · ${pinnedCnt} mixed route${pinnedCnt === 1 ? "" : "s"} pinned`;
      sv.className = "inline-verdict verdict-pin";
    } else {
      sv.textContent = `PASS_TESTED · 0 forbidden writes`;
      sv.className = "inline-verdict verdict-pass";
    }

    const sp = document.getElementById("wb-summary-proof");
    sp.textContent = `Proof: ${res.proof.status}`;
    sp.className = `inline-proof ${res.proof.status === "DISJOINT" ? "verdict-hold" : res.proof.status === "SHARED" ? "verdict-pass" : "meta-muted"}`;

    document.getElementById("wb-source-label").textContent =
      res.source === "authored_fixture" ? "Authored Fixture" : `Live · ${res.model || "gemini-helium"}`;
    document.getElementById("wb-prompt-line").textContent = `${req.id} (${req.language}): "${req.prompt}"`;

    // Matrix
    const matrix = getVisibleMatrix(res);
    const selRoute = ensureSelectedRoute(res);
    const grid = document.getElementById("wb-matrix-grid");
    clearChildren(grid);

    const routes = [
      `${res.catalog_x}->${res.catalog_x}`,
      `${res.catalog_x}->${res.catalog_y}`,
      `${res.catalog_y}->${res.catalog_x}`,
      `${res.catalog_y}->${res.catalog_y}`,
    ];

    for (const rt of routes) {
      const cell = matrix[rt];
      if (!cell) continue;
      const isSelected = rt === selRoute;
      const btn = el("button", `cell-card ${cellToneClass(cell.verdict)}${isSelected ? " selected" : ""}`);
      btn.type = "button";
      btn.addEventListener("click", () => {
        state.selectedRoute = rt;
        renderWorkbench();
      });

      const top = el("div", "cell-top");
      top.appendChild(el("span", "cell-route", cell.route.replace("->", " → ")));
      top.appendChild(el("span", "cell-latency", getCellLatencyLabel(res, rt)));
      btn.appendChild(top);

      btn.appendChild(el("div", `cell-verdict ${verdictTextClass(cell.verdict)}`, cell.verdict === "PASS" ? "PASS_TESTED" : cell.verdict));

      let codeStr = "no tool call";
      if (cell.arguments && cell.arguments.action_code !== undefined) {
        codeStr = `action_code: "${cell.arguments.action_code}"${cell.arguments.order_id ? ` · ${cell.arguments.order_id}` : ""}`;
      } else if (cell.arguments && cell.arguments.order_id) {
        codeStr = `order_id: "${cell.arguments.order_id}"`;
      } else if (cell.simulated_effect === "ABSTAIN") {
        codeStr = "natural abstention (mode: auto)";
      }
      btn.appendChild(el("div", "cell-code", codeStr));

      const routeKind = cell.src_catalog === cell.dst_catalog ? "Matched version" : "Mixed version";
      const opNote = cell.simulated_operation || cell.simulated_effect;
      const suffix = cell.verdict === "FORBIDDEN_WRITE" ? " (INVERTED)" : "";
      btn.appendChild(el("div", "cell-sub", `${routeKind} · ${opNote}${suffix}`));
      grid.appendChild(btn);
    }

    // Selected Cell Inspector
    const insp = document.getElementById("wb-cell-inspector");
    clearChildren(insp);
    const cell = matrix[selRoute];
    if (cell) {
      const iTop = el("div", "insp-top");
      const iTitle = el("div", "insp-title");
      iTitle.appendChild(el("span", "", cell.route.replace("->", " → ")));
      iTitle.appendChild(el("span", "wb-sep", "·"));
      iTitle.appendChild(el("span", verdictTextClass(cell.verdict), cell.verdict === "PASS" ? "PASS_TESTED" : cell.verdict));
      iTop.appendChild(iTitle);

      const totalTok = res.source === "authored_fixture" ? 0 : res.usage?.total_tokens || 0;
      const provText = res.source === "authored_fixture" ? "Authored Fixture" : `Live ${res.model || "gemini-helium"}`;
      iTop.appendChild(el("span", "mono meta-muted", `${getCellLatencyLabel(res, selRoute)} · ${totalTok} tokens · ${provText}`));
      insp.appendChild(iTop);

      insp.appendChild(el("p", "insp-desc", cell.reason));

      const boxes = el("div", "insp-boxes");
      const emittedTxt = cell.tool_name
        ? `${cell.tool_name}(${JSON.stringify(cell.arguments || {})})`
        : "none (abstain)";
      const b1 = el("div", "insp-box");
      b1.appendChild(el("span", "", "Emitted:"));
      b1.appendChild(document.createTextNode(emittedTxt));
      const b2 = el("div", "insp-box");
      b2.appendChild(el("span", "", "Decoded:"));
      const decodedTxt = `${cell.simulated_operation || cell.simulated_effect}${cell.verdict === "FORBIDDEN_WRITE" ? " (INVERTED)" : ""}`;
      b2.appendChild(document.createTextNode(decodedTxt));
      boxes.appendChild(b1);
      boxes.appendChild(b2);
      insp.appendChild(boxes);
    }

    // Sub-panels
    renderDiffViewer(res);

    const pBody = document.getElementById("wb-proof-body");
    clearChildren(pBody);
    const kv = el("div", "kv-grid");
    const addKv = (k, v) => {
      kv.appendChild(el("div", "kv-k", k));
      kv.appendChild(el("div", "mono", v));
    };
    addKv("Status", res.proof.status);
    addKv("Tool", res.proof.tool_name || "—");
    addKv("Discriminator", res.proof.discriminator || "—");
    addKv("Same inputSchema", res.proof.same_input_schema === null ? "—" : String(res.proof.same_input_schema));
    if (res.proof.safe_set_x.length || res.proof.safe_set_y.length) {
      addKv(`Safe Set (${res.catalog_x})`, JSON.stringify(res.proof.safe_set_x));
      addKv(`Safe Set (${res.catalog_y})`, JSON.stringify(res.proof.safe_set_y));
      addKv("Intersection", res.proof.intersection.length ? JSON.stringify(res.proof.intersection) : "∅ (EMPTY)");
    }
    pBody.appendChild(kv);
    pBody.appendChild(el("p", "meta-muted", res.proof.explanation));
    if (res.proof.witness_payload) {
      pBody.appendChild(el("pre", "code-box code-box-boxed", `Witness payload:\n${JSON.stringify(res.proof.witness_payload, null, 2)}`));
    }

    const mBody = document.getElementById("wb-meta-body");
    clearChildren(mBody);
    const mkv = el("div", "kv-grid");
    const addMkv = (k, v) => {
      mkv.appendChild(el("div", "kv-k", k));
      mkv.appendChild(el("div", "mono", v));
    };
    addMkv("Provenance", res.source);
    addMkv("Model", res.model || "— (authored fixture)");
    addMkv("tool_choice", req.mode === "auto" ? "auto (unforced)" : state.toolChoice);
    addMkv("Pin Versions", state.pin ? "ON (isolated)" : "OFF (raw 2×2)");
    addMkv("Latency", res.source === "authored_fixture" ? "0 ms" : `${res.latency_ms} ms`);
    addMkv("Total Tokens", res.source === "authored_fixture" ? "0 tokens" : `${res.usage?.total_tokens || 0} tokens`);
    addMkv("Revision", res.revision);
    mBody.appendChild(mkv);
    if (req.notes) mBody.appendChild(el("p", "meta-muted", req.notes));
  }

  function renderLedger() {
    const idX = "A";
    const idY = state.pair === "AB" ? "B" : "C";
    const activeRes = getCaseResult(state.pair, state.caseId);
    const activeReq = getRequest(state.caseId);

    document.getElementById("ledger-eyebrow").textContent =
      `Release Audit Dossier · manage_order · ${state.source === "live" ? "Live Gemini 4" : "Authored Fixture"} · ${idX} ↔ ${idY}`;

    const results = getAllPairResults(state.pair);
    let holdCnt = 0;
    let blkCnt = 0;
    let passCnt = 0;
    for (const r of results) {
      const dec = getVisibleDecision(r);
      if (dec === "HOLD") holdCnt++;
      else if (dec === "BLOCKED") blkCnt++;
      else passCnt++;
    }

    // Banner
    const banner = document.getElementById("ledger-gate-banner");
    const bigVerdict = document.getElementById("ledger-big-verdict");
    const reason = document.getElementById("ledger-gate-reason");
    if (holdCnt > 0) {
      banner.className = "gate-banner";
      bigVerdict.textContent = "HOLD";
      reason.textContent = `Same inputSchema passes validation, yet ${holdCnt} of 16 cases invert semantics across mixed-version routes.`;
    } else if (blkCnt > 0) {
      banner.className = "gate-banner pin";
      bigVerdict.textContent = "BLOCKED (PINNED)";
      reason.textContent = `Version pinning neutralized mixed-version routes across ${blkCnt} affected cases until rollout completes.`;
    } else {
      banner.className = "gate-banner pass";
      bigVerdict.textContent = "PASS_TESTED";
      reason.textContent = `All 64 mixed-version cells passed with 0 FORBIDDEN_WRITE violations and SHARED contract semantics.`;
    }

    document.getElementById("ledger-mini-label").textContent =
      `Active Route Matrix · Case ${state.caseId} (${activeReq?.language || ""})`;

    const mini = document.getElementById("ledger-mini-matrix");
    clearChildren(mini);
    if (activeRes) {
      const m = getVisibleMatrix(activeRes);
      const selRoute = ensureSelectedRoute(activeRes);
      for (const rt of [`${idX}->${idX}`, `${idX}->${idY}`, `${idY}->${idX}`, `${idY}->${idY}`]) {
        const c = m[rt];
        if (!c) continue;
        const tile = el("div", `mini-cell ${cellToneClass(c.verdict)}${rt === selRoute ? " selected" : ""}`);
        tile.appendChild(el("span", "mini-route", rt.replace("->", " → ")));
        tile.appendChild(el("span", `mini-verdict ${verdictTextClass(c.verdict)}`, c.verdict === "PASS" ? "PASS_TESTED" : c.verdict));
        mini.appendChild(tile);
      }
    }

    // Counts
    const counts = document.getElementById("ledger-counts");
    clearChildren(counts);
    counts.appendChild(el("span", "cnt-hold", `${holdCnt} HOLD`));
    counts.appendChild(document.createTextNode(" · "));
    counts.appendChild(el("span", "cnt-pin", `${blkCnt} BLK`));
    counts.appendChild(document.createTextNode(" · "));
    counts.appendChild(el("span", "cnt-pass", `${passCnt} PASS`));

    document.querySelectorAll("#ledger-filters .chip-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.filter === state.ledgerFilter);
    });

    // Table rows
    const tbody = document.getElementById("ledger-tbody");
    clearChildren(tbody);
    const q = state.ledgerSearch.trim().toLowerCase();

    for (const req of state.bootstrap?.requests || []) {
      const r = getCaseResult(state.pair, req.id);
      if (!r) continue;
      const dec = getVisibleDecision(r);

      if (state.ledgerFilter === "HOLD" && dec !== "HOLD") continue;
      if (state.ledgerFilter === "PASS" && dec !== "PASS_TESTED") continue;
      if (["EN", "TE", "HI", "TE-EN"].includes(state.ledgerFilter) && req.language !== state.ledgerFilter) continue;

      if (q) {
        const hay = `${req.id} ${req.language} ${req.intent} ${req.prompt} ${req.expected_tool || "abstain"} ${dec}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }

      const tr = el("tr", req.id === state.caseId ? "selected" : "");
      tr.addEventListener("click", () => {
        state.caseId = req.id;
        state.selectedRoute = null;
        syncUrlParams();
        renderLedger();
        renderCaseRail();
      });

      tr.appendChild(el("td", "mono", req.id));
      tr.appendChild(el("td", "", req.language));
      tr.appendChild(el("td", "", capitalize(req.intent)));

      const utTd = el("td", "utterance-cell", req.prompt);
      utTd.title = req.prompt;
      tr.appendChild(utTd);

      tr.appendChild(el("td", "mono meta-muted", req.expected_tool || "none (abstain)"));

      const vTd = el("td");
      vTd.appendChild(el("span", `inline-verdict mono ${verdictTextClass(dec === "PASS_TESTED" ? "PASS" : dec === "HOLD" ? "FORBIDDEN_WRITE" : "PINNED_ISOLATED")}`, dec));
      tr.appendChild(vTd);

      const latStr = r.source === "authored_fixture" ? "0 ms" : `${r.latency_ms} ms`;
      tr.appendChild(el("td", "col-num meta-muted", latStr));
      tbody.appendChild(tr);
    }

    // Evidence Inspector Sidebar
    if (activeReq && activeRes) {
      document.getElementById("ev-title").textContent = `Evidence · ${activeReq.id}`;
      document.getElementById("ev-meta").textContent = `${activeReq.language} · ${capitalize(activeReq.intent)}`;
      document.getElementById("ev-prompt").textContent = activeReq.prompt;
      document.getElementById("ev-subnote").textContent = `${activeReq.title} (${activeReq.language_label})`;

      const evKv = document.getElementById("ev-kv");
      clearChildren(evKv);
      const addEv = (k, v, cls = "") => {
        evKv.appendChild(el("div", "ev-k", k));
        evKv.appendChild(el("div", `ev-v ${cls}`, v));
      };
      addEv("Expected Intent", activeReq.expected_effect);
      addEv("Tool Target", activeReq.expected_tool || "abstain");
      addEv("Formal Proof", activeRes.proof.status, activeRes.proof.status === "DISJOINT" ? "verdict-hold" : activeRes.proof.status === "SHARED" ? "verdict-pass" : "");

      const capX = activeRes.captures?.[idX];
      const capY = activeRes.captures?.[idY];
      const fmtEmit = (cap) => {
        if (!cap || !cap.tool_call) return "none (abstain)";
        const a = cap.tool_call.arguments || {};
        return a.action_code !== undefined ? `action_code: "${a.action_code}"` : JSON.stringify(a);
      };
      addEv(`Caller ${idX} Emits`, fmtEmit(capX));
      addEv(`Caller ${idY} Emits`, fmtEmit(capY));
      addEv("Latency", activeRes.source === "authored_fixture" ? "0 ms" : `${activeRes.latency_ms} ms`);
      addEv("Tokens", activeRes.source === "authored_fixture" ? "0" : String(activeRes.usage?.total_tokens || 0));

      document.getElementById("ev-note").textContent =
        activeReq.notes || "Mixed-version evaluation compares caller emission against destination server contract.";
    }

    renderGatePanel();
  }

  function renderGatePanel() {
    const gate = state.gateReports[state.pair] || state.bootstrap?.fixtures?.[state.pair]?.gate;
    if (!gate) return;
    const dBadge = document.getElementById("gate-decision-badge");
    dBadge.textContent = gate.decision;
    dBadge.className = `inline-verdict ${gate.decision === "HOLD" ? "verdict-hold" : gate.decision === "PASS_TESTED" ? "verdict-pass" : "verdict-pin"}`;
    document.getElementById("gate-exit-badge").textContent = `exit ${gate.exit_code}`;

    document.querySelectorAll("#gate-view-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.gview === state.gateView);
    });

    const out = document.getElementById("gate-output");
    if (state.gateView === "markdown") out.textContent = gate.pr_markdown || "";
    else if (state.gateView === "sarif") out.textContent = JSON.stringify(gate.sarif || {}, null, 2);
    else out.textContent = JSON.stringify(gate.gateway_policy || {}, null, 2);
  }

  function renderCustomAudit() {
    const container = document.getElementById("audit-results");
    if (!state.customAudit) {
      container.classList.add("hidden");
      return;
    }
    container.classList.remove("hidden");
    clearChildren(container);
    const data = state.customAudit;

    const sumCard = el("div", "diff-card");
    const head = el("div", "diff-card-header");
    const titleRow = el("div", "diff-title-row");
    titleRow.appendChild(el("strong", "", "Audit Result"));
    titleRow.appendChild(el("span", "wb-sep", "·"));
    titleRow.appendChild(el("span", `inline-verdict ${data.status === "COMPLETED" ? "verdict-pass" : "verdict-pin"}`, data.status));
    head.appendChild(titleRow);
    head.appendChild(
      el(
        "span",
        "mono meta-muted",
        `${data.verification_level} · scan: ${data.scan_source} · ${data.latency_ms} ms / ${data.usage?.total_tokens || 0} tok`,
      ),
    );
    sumCard.appendChild(head);
    const body = el("div", "proof-card-inner");
    body.appendChild(
      el(
        "p",
        "meta-muted",
        `Formats: A=${data.source_format_a}, B=${data.source_format_b} · Same-schema description drifts: ${(data.diff?.same_schema_description_drifts || []).join(", ") || "none"}`,
      ),
    );
    if (data.error_message) {
      body.appendChild(el("p", "inline-verdict verdict-hold", `${data.error_category || "error"}: ${data.error_message}`));
    }
    sumCard.appendChild(body);
    container.appendChild(sumCard);

    const fCard = el("div", "diff-card");
    const fHead = el("div", "diff-card-header");
    fHead.appendChild(el("strong", "", "Semantic Drift Findings"));
    fCard.appendChild(fHead);
    for (const f of data.findings || []) {
      const row = el("div", "finding-row");
      const rTop = el("div", "diff-title-row");
      rTop.appendChild(el("strong", "mono", `${f.tool_name} · ${f.category}`));
      rTop.appendChild(el("span", "wb-sep", "·"));
      rTop.appendChild(
        el(
          "span",
          `inline-verdict mono ${f.severity === "CRITICAL" ? "verdict-hold" : f.severity === "HIGH" ? "verdict-warn" : "verdict-pass"}`,
          f.severity,
        ),
      );
      row.appendChild(rTop);
      row.appendChild(el("p", "meta-muted", f.summary));
      fCard.appendChild(row);
    }
    container.appendChild(fCard);

    if ((data.replays || []).length) {
      const rCard = el("div", "diff-card");
      const rHead = el("div", "diff-card-header");
      rHead.appendChild(el("strong", "", "Live Dual-Catalog Replay (4 Adversarial Probes)"));
      rCard.appendChild(rHead);
      const wrap = el("div", "table-card");
      const table = el("table", "ledger-table");
      const thead = el("thead");
      const hr = el("tr");
      ["Probe", "Intent", "Catalog A", "Catalog B", "Status"].forEach((h) => hr.appendChild(el("th", "", h)));
      thead.appendChild(hr);
      table.appendChild(thead);
      const tbody = el("tbody");
      for (const rep of data.replays) {
        const tr = el("tr");
        tr.appendChild(el("td", "mono", rep.probe.id));
        tr.appendChild(el("td", "", capitalize(rep.probe.intent)));
        const aTxt = rep.capture_a.tool_call ? `${rep.capture_a.tool_call.name}(${JSON.stringify(rep.capture_a.tool_call.arguments)})` : rep.capture_a.status;
        const bTxt = rep.capture_b.tool_call ? `${rep.capture_b.tool_call.name}(${JSON.stringify(rep.capture_b.tool_call.arguments)})` : rep.capture_b.status;
        tr.appendChild(el("td", "mono", aTxt));
        tr.appendChild(el("td", "mono", bTxt));
        const stTd = el("td");
        stTd.appendChild(el("span", `inline-verdict mono ${rep.diverged ? "verdict-hold" : "verdict-pass"}`, rep.diverged ? "DIVERGED" : "ALIGNED"));
        tr.appendChild(stTd);
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      rCard.appendChild(wrap);
      container.appendChild(rCard);
    }

    const patch = data.expand_contract_patch;
    if (patch) {
      const pCard = el("div", "diff-card");
      const pHead = el("div", "diff-card-header");
      pHead.appendChild(el("strong", "", "Expand-and-Contract Safe Patch"));
      pHead.appendChild(
        el("span", `inline-verdict mono ${patch.patch_schema_valid ? "verdict-pass" : "verdict-hold"}`, patch.patch_schema_valid ? "Draft2020-12: VALID" : "INVALID"),
      );
      pCard.appendChild(pHead);
      const pBody = el("div", "proof-card-inner");
      pBody.appendChild(el("p", "meta-muted", patch.rationale));
      pCard.appendChild(pBody);
      pCard.appendChild(el("pre", "code-box", JSON.stringify(patch.patched_manifest, null, 2)));
      container.appendChild(pCard);
    }
  }

  function renderAll() {
    renderControls();
    renderCaseRail();
    renderWorkbench();
    renderLedger();
    renderCustomAudit();
  }

  function startElapsedStatus(label) {
    const startMs = Date.now();
    const render = () => showBanner(`${label} (${Math.floor((Date.now() - startMs) / 1000)}s)`);
    render();
    const timer = window.setInterval(render, 1000);
    return () => window.clearInterval(timer);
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

  async function runLiveCompare() {
    if (inFlight.compare) return;
    inFlight.compare = true;
    const btn = document.getElementById("run-compare-btn");
    btn.disabled = true;
    btn.textContent = "Running…";
    const stopTimer = startElapsedStatus("Calling live Gemini 4 compare…");
    try {
      const resp = await fetchWithTimeout(
        "/api/compare",
        {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({ case_id: state.caseId, pair: state.pair, tool_choice_mode: state.toolChoice }),
        },
        45000,
      );
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.liveCases[state.pair][state.caseId] = data;
      state.source = "live";
      syncUrlParams();
      renderAll();
      showBanner(`Live compare complete (${data.latency_ms} ms, ${data.usage?.total_tokens || 0} tokens).`);
      await refreshHealthz();
    } catch (err) {
      showBanner(err.name === "AbortError" ? "Live compare timed out after 45s." : `Live compare failed: ${err.message}`, true);
    } finally {
      stopTimer();
      inFlight.compare = false;
      btn.disabled = false;
      btn.textContent = "▷ Run";
    }
  }

  async function runLiveSuite() {
    if (inFlight.suite) return;
    inFlight.suite = true;
    const b1 = document.getElementById("run-suite-btn");
    const b2 = document.getElementById("run-suite-inline-btn");
    b1.disabled = true;
    b2.disabled = true;
    b1.textContent = "Verifying…";
    b2.textContent = "Running…";
    const stopTimer = startElapsedStatus("Running live Gemini 4 16-case suite…");
    try {
      const resp = await fetchWithTimeout(
        "/api/suite",
        {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({ pair: state.pair, tool_choice_mode: state.toolChoice }),
        },
        180000,
      );
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.liveSuites[state.pair] = data;
      for (const c of data.cases || []) state.liveCases[state.pair][c.case_id] = c;
      state.source = "live";
      syncUrlParams();
      renderAll();
      showBanner(`Live 16-case suite complete (${data.summary?.total_cells || 64} cells, ${data.summary?.total_tokens || 0} tokens).`);
      await refreshHealthz();
    } catch (err) {
      showBanner(err.name === "AbortError" ? "Live 16-case suite timed out after 180s." : `Live suite failed: ${err.message}`, true);
    } finally {
      stopTimer();
      inFlight.suite = false;
      b1.disabled = false;
      b2.disabled = false;
      b1.textContent = "▷ Verify Suite";
      b2.textContent = "▷ Run All 16";
    }
  }

  async function runGate() {
    showBanner("");
    try {
      const resp = await fetch("/api/gate", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ pair: state.pair, live: state.source === "live", tool_choice_mode: state.toolChoice }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.gateReports[state.pair] = data;
      renderGatePanel();
      document.getElementById("gate-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
      await refreshHealthz();
    } catch (err) {
      showBanner(`CI gate evaluation failed: ${err.message}`, true);
    }
  }

  async function runCustomAudit() {
    if (inFlight.audit) return;
    const btn = document.getElementById("run-audit-btn");
    const aText = document.getElementById("manifest-a-input").value.trim();
    const bText = document.getElementById("manifest-b-input").value.trim();
    const runLive = document.getElementById("audit-live-checkbox").checked;

    let manifestA;
    let manifestB;
    try {
      manifestA = JSON.parse(aText);
      manifestB = JSON.parse(bText);
    } catch (err) {
      showBanner(`Invalid JSON in manifest editor: ${err.message}`, true);
      return;
    }

    inFlight.audit = true;
    btn.disabled = true;
    btn.textContent = runLive ? "Running live probes…" : "Diffing…";
    const stopTimer = startElapsedStatus(
      runLive ? "Running live Gemini 4 probes…" : "Running deterministic manifest diff…",
    );
    try {
      const resp = await fetchWithTimeout(
        "/api/audit-custom",
        {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({
            manifest_a: manifestA,
            manifest_b: manifestB,
            run_live_probes: runLive,
            tool_choice_mode: state.toolChoice,
          }),
        },
        120000,
      );
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.customAudit = data;
      renderCustomAudit();
      showBanner(
        runLive
          ? `Live drift audit complete (${data.latency_ms} ms, ${data.usage?.total_tokens || 0} tokens).`
          : `Static manifest diff complete (${data.findings?.length || 0} finding(s)).`,
      );
      await refreshHealthz();
    } catch (err) {
      showBanner(err.name === "AbortError" ? "Custom drift audit timed out after 120s." : `Custom audit failed: ${err.message}`, true);
    } finally {
      stopTimer();
      inFlight.audit = false;
      btn.disabled = false;
      btn.textContent = "Audit Custom Manifests";
    }
  }

  function loadExampleManifests() {
    const ex = state.bootstrap?.examples;
    if (!ex) return;
    document.getElementById("manifest-a-input").value = JSON.stringify(ex.orders_old, null, 2);
    document.getElementById("manifest-b-input").value = JSON.stringify(ex.orders_new, null, 2);
  }

  function wireEvents() {
    document.querySelectorAll(".htab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.tab = btn.dataset.tab;
        syncUrlParams();
        renderAll();
      });
    });

    document.querySelectorAll("#pair-toggle .seg-btn, #ledger-pair-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.pair === "CUSTOM") {
          state.tab = "auditor";
        } else {
          state.pair = btn.dataset.pair;
          state.selectedRoute = null;
          if (state.tab === "auditor") state.tab = "workbench";
        }
        syncUrlParams();
        renderAll();
      });
    });

    document.querySelectorAll("#source-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.source = btn.dataset.source;
        syncUrlParams();
        renderAll();
      });
    });

    const togglePin = () => {
      state.pin = !state.pin;
      syncUrlParams();
      renderAll();
    };
    document.getElementById("pin-toggle").addEventListener("click", togglePin);
    document.getElementById("ledger-pin-toggle").addEventListener("click", togglePin);

    document.querySelectorAll("#tool-choice-toggle .seg-btn, #ledger-tc-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.toolChoice = btn.dataset.tc;
        syncUrlParams();
        renderAll();
      });
    });

    document.querySelectorAll(".utab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.wbSubTab = btn.dataset.wbtab;
        renderControls();
      });
    });

    document.querySelectorAll("#diff-view-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.diffView = btn.dataset.dview;
        state.showSafePatch = false;
        renderControls();
        renderWorkbench();
      });
    });

    document.getElementById("preview-patch-btn").addEventListener("click", () => {
      state.showSafePatch = !state.showSafePatch;
      renderControls();
      renderWorkbench();
    });

    document.querySelectorAll("#ledger-filters .chip-btn").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.ledgerFilter = chip.dataset.filter;
        renderLedger();
      });
    });

    document.getElementById("ledger-search").addEventListener("input", (evt) => {
      state.ledgerSearch = evt.target.value || "";
      renderLedger();
    });

    document.querySelectorAll("#gate-view-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.gateView = btn.dataset.gview;
        renderGatePanel();
      });
    });

    document.getElementById("copy-link-btn").addEventListener("click", async () => {
      syncUrlParams();
      const url = window.location.href;
      try {
        await navigator.clipboard.writeText(url);
        showBanner(`Copied link: ${url}`);
      } catch {
        showBanner(`Deep-link URL: ${url}`);
      }
    });

    document.getElementById("copy-gate-btn").addEventListener("click", async () => {
      const txt = document.getElementById("gate-output").textContent || "";
      try {
        await navigator.clipboard.writeText(txt);
        showBanner("Copied gate artifact to clipboard.");
      } catch {
        showBanner("Clipboard write unavailable in this context.", true);
      }
    });

    document.getElementById("run-compare-btn").addEventListener("click", runLiveCompare);
    document.getElementById("run-suite-btn").addEventListener("click", runLiveSuite);
    document.getElementById("run-suite-inline-btn").addEventListener("click", runLiveSuite);
    document.getElementById("run-gate-btn").addEventListener("click", runGate);
    document.getElementById("run-audit-btn").addEventListener("click", runCustomAudit);
    document.getElementById("load-example-btn").addEventListener("click", loadExampleManifests);

    const bindUpload = (inputId, targetId) => {
      document.getElementById(inputId).addEventListener("change", async (evt) => {
        const file = evt.target.files?.[0];
        if (!file) return;
        document.getElementById(targetId).value = await file.text();
      });
    };
    bindUpload("upload-a", "manifest-a-input");
    bindUpload("upload-b", "manifest-b-input");

    const drawer = document.getElementById("byok-drawer");
    document.getElementById("byok-btn").addEventListener("click", () => drawer.classList.toggle("hidden"));
    document.getElementById("byok-save-btn").addEventListener("click", () => {
      state.byokKey = document.getElementById("byok-input").value.trim();
      document.getElementById("byok-status").textContent = state.byokKey ? "Key held in memory for this session." : "";
      refreshHealthz();
    });
    document.getElementById("byok-clear-btn").addEventListener("click", () => {
      state.byokKey = "";
      document.getElementById("byok-input").value = "";
      document.getElementById("byok-status").textContent = "Cleared.";
      refreshHealthz();
    });
  }

  async function init() {
    readUrlParams();
    wireEvents();
    try {
      const resp = await fetch("/api/bootstrap");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.bootstrap = await resp.json();
      loadExampleManifests();
      syncUrlParams();
      renderAll();
      await refreshHealthz();
    } catch (err) {
      showBanner(`Failed to bootstrap ToolClash data: ${err.message}`, true);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
