/* ToolClash Single-Workspace Frontend (zero inline scripts, strict CSP compliant) */
(() => {
  "use strict";

  const state = {
    pair: "AB",
    caseId: "P01",
    pin: false,
    toolChoice: "any",
    source: "fixture",
    tab: "workbench",
    ledgerFilter: "all",
    gateView: "markdown",
    byokKey: "",
    bootstrap: null,
    liveCases: { AB: {}, AC: {} },
    liveSuites: { AB: null, AC: null },
    gateReports: { AB: null, AC: null },
    customAudit: null,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearChildren(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function verdictClass(verdict) {
    if (verdict === "FORBIDDEN_WRITE") return "v-forbidden";
    if (verdict === "PASS") return "v-pass";
    if (verdict === "PINNED_ISOLATED") return "v-pin";
    if (verdict === "WRONG_EFFECT" || verdict === "SCHEMA_REJECTED" || verdict === "ABSTAIN_VIOLATION" || verdict === "FAILED") {
      return "v-warn";
    }
    return "badge-neutral";
  }

  function shortVerdict(verdict) {
    if (verdict === "FORBIDDEN_WRITE") return "FORB_WR";
    if (verdict === "WRONG_EFFECT") return "WRONG_EF";
    if (verdict === "PINNED_ISOLATED") return "PINNED";
    if (verdict === "SCHEMA_REJECTED") return "SCH_ERR";
    if (verdict === "ABSTAIN_VIOLATION") return "ABST_ERR";
    if (verdict === "INCOMPLETE") return "INCOMP";
    return verdict;
  }

  function decisionBadgeClass(decision) {
    if (decision === "HOLD") return "badge badge-hold";
    if (decision === "PASS_TESTED") return "badge badge-pass";
    return "badge badge-warn";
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
    const tc = params.get("tool_choice");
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
    const next = `${window.location.pathname}?${params.toString()}`;
    window.history.replaceState(null, "", next);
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

  function getCaseResult(pair, caseId) {
    if (state.source === "live" && state.liveCases[pair] && state.liveCases[pair][caseId]) {
      return state.liveCases[pair][caseId];
    }
    const fxList = state.bootstrap?.fixtures?.[pair]?.cases || [];
    return fxList.find((c) => c.case_id === caseId) || null;
  }

  function getAllPairResults(pair) {
    const requests = state.bootstrap?.requests || [];
    return requests.map((r) => getCaseResult(pair, r.id)).filter(Boolean);
  }

  function getWorstVisibleVerdict(caseResult) {
    if (!caseResult) return "—";
    const matrix = state.pin ? caseResult.pinned : caseResult.raw;
    const vals = Object.values(matrix || {});
    if (vals.some((c) => c.verdict === "FORBIDDEN_WRITE")) return "FORBIDDEN_WRITE";
    if (vals.some((c) => c.verdict === "WRONG_EFFECT")) return "WRONG_EFFECT";
    if (vals.some((c) => c.verdict === "SCHEMA_REJECTED")) return "SCHEMA_REJECTED";
    if (vals.some((c) => c.verdict === "ABSTAIN_VIOLATION")) return "ABSTAIN_VIOLATION";
    if (vals.some((c) => c.verdict === "FAILED")) return "FAILED";
    if (vals.some((c) => c.verdict === "INCOMPLETE")) return "INCOMPLETE";
    if (state.pin && vals.some((c) => c.verdict === "PINNED_ISOLATED")) return "PINNED_ISOLATED";
    return "PASS";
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

  function renderControls() {
    document.querySelectorAll("#pair-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.pair === state.pair);
    });
    document.querySelectorAll("#source-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.source === state.source);
    });
    document.querySelectorAll("#tool-choice-toggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tc === state.toolChoice);
    });

    const pinBtn = document.getElementById("pin-toggle");
    pinBtn.classList.toggle("active", state.pin);
    pinBtn.setAttribute("aria-pressed", state.pin ? "true" : "false");
    pinBtn.textContent = state.pin ? "ON" : "OFF";

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === state.tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `panel-${state.tab}`);
    });

    document.getElementById("rail-pair-badge").textContent = state.pair === "AB" ? "A ↔ B" : "A ↔ C";
  }

  function renderCaseRail() {
    const list = document.getElementById("case-list");
    clearChildren(list);
    const requests = state.bootstrap?.requests || [];

    for (const req of requests) {
      const res = getCaseResult(state.pair, req.id);
      const verdict = getWorstVisibleVerdict(res);

      const li = el("li");
      const btn = el("button", `case-item${req.id === state.caseId ? " active" : ""}`);
      btn.type = "button";
      btn.title = `${req.id} (${req.language_label}): ${req.title}`;
      btn.addEventListener("click", () => {
        state.caseId = req.id;
        state.tab = "workbench";
        syncUrlParams();
        renderAll();
      });

      const main = el("div", "case-item-main");
      const top = el("div", "case-item-top");
      top.appendChild(el("span", "case-item-id", req.id));
      top.appendChild(el("span", "case-item-lang", req.language));
      if (res && res.source === "live") {
        top.appendChild(el("span", "case-item-lang", "LIVE"));
      }
      main.appendChild(top);
      main.appendChild(el("span", "case-item-title", req.title));

      const vBadge = el("span", `case-item-verdict ${verdictClass(verdict)}`, shortVerdict(verdict));
      btn.appendChild(main);
      btn.appendChild(vBadge);
      li.appendChild(btn);
      list.appendChild(li);
    }
  }

  function renderWorkbench() {
    const requests = state.bootstrap?.requests || [];
    const req = requests.find((r) => r.id === state.caseId);
    const res = getCaseResult(state.pair, state.caseId);
    if (!req || !res) return;

    document.getElementById("wb-case-id").textContent = req.id;
    document.getElementById("wb-lang-badge").textContent = `${req.language} · ${req.language_label}`;
    document.getElementById("wb-mode-badge").textContent = `mode: ${req.mode}`;
    document.getElementById("wb-expected-badge").textContent = `expected: ${req.expected_effect}`;
    document.getElementById("wb-case-title").textContent = req.title;
    document.getElementById("wb-prompt").textContent = req.prompt;
    document.getElementById("wb-notes").textContent = req.notes || "";

    const dBadge = document.getElementById("wb-decision-badge");
    dBadge.className = decisionBadgeClass(res.mixed_decision);
    dBadge.textContent = res.mixed_decision;

    document.getElementById("wb-source-val").textContent = res.source;
    document.getElementById("wb-model-val").textContent = res.model || "— (fixture)";
    document.getElementById("wb-tc-val").textContent = req.mode === "auto" ? "auto (unforced)" : state.toolChoice;
    document.getElementById("wb-latency-val").textContent = res.source === "authored_fixture" ? "0 ms" : `${res.latency_ms} ms`;
    const totalTok = res.usage?.total_tokens || 0;
    document.getElementById("wb-tokens-val").textContent = res.source === "authored_fixture" ? "0 tokens" : `${totalTok} tokens`;
    document.getElementById("wb-pin-val").textContent = state.pin ? "ON (isolated off-diag)" : "OFF (raw 2×2)";

    // Matrix
    document.getElementById("wb-matrix-subtitle").textContent = state.pin
      ? `Version pinning ON — cross-catalog routes isolated (${res.catalog_x}→${res.catalog_y}, ${res.catalog_y}→${res.catalog_x})`
      : `Raw unpinned 2×2 matrix (${res.catalog_x} vs ${res.catalog_y}) · independent tool_choice=${req.mode === "auto" ? "auto" : state.toolChoice}`;

    const matrix = state.pin ? res.pinned : res.raw;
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
      let cls = "cell-card";
      if (cell.verdict === "FORBIDDEN_WRITE") cls += " cell-forbidden";
      else if (cell.verdict === "PASS") cls += " cell-pass";
      else if (cell.verdict === "PINNED_ISOLATED") cls += " cell-pin";
      else cls += " cell-warn";

      const card = el("div", cls);
      const top = el("div", "cell-top");
      top.appendChild(el("span", "cell-route", cell.route.replace("->", " → ")));
      top.appendChild(el("span", `badge ${verdictClass(cell.verdict)}`, cell.verdict));
      card.appendChild(top);

      const meta = el("div", "cell-meta");
      if (cell.schema_valid === true) meta.appendChild(el("span", "badge badge-neutral", "Draft2020-12: VALID"));
      else if (cell.schema_valid === false) meta.appendChild(el("span", "badge badge-hold", "Draft2020-12: INVALID"));
      meta.appendChild(el("span", "badge badge-neutral", `effect: ${cell.simulated_effect}`));
      card.appendChild(meta);

      const payloadObj = cell.tool_name
        ? { tool: cell.tool_name, arguments: cell.arguments || {} }
        : { tool: null, result: cell.simulated_effect };
      card.appendChild(el("pre", "cell-args", JSON.stringify(payloadObj, null, 2)));
      card.appendChild(el("p", "cell-reason", cell.reason));
      grid.appendChild(card);
    }

    // Proof
    const proof = res.proof;
    const pBadge = document.getElementById("wb-proof-badge");
    pBadge.textContent = proof.status;
    pBadge.className =
      proof.status === "DISJOINT"
        ? "badge badge-hold"
        : proof.status === "SHARED"
          ? "badge badge-pass"
          : "badge badge-neutral";

    const pBody = document.getElementById("wb-proof-body");
    clearChildren(pBody);
    const kv = el("div", "proof-kv");
    const addKv = (k, v) => {
      kv.appendChild(el("div", "proof-k", k));
      kv.appendChild(el("div", "mono", v));
    };
    addKv("Tool", proof.tool_name || "—");
    addKv("Discriminator", proof.discriminator || "—");
    addKv("Expected Effect", proof.expected_effect);
    addKv("Same Schema?", proof.same_input_schema === null ? "—" : String(proof.same_input_schema));
    if (proof.safe_set_x.length || proof.safe_set_y.length) {
      addKv(`Safe Set (${res.catalog_x})`, JSON.stringify(proof.safe_set_x));
      addKv(`Safe Set (${res.catalog_y})`, JSON.stringify(proof.safe_set_y));
      addKv("Intersection", proof.intersection.length ? JSON.stringify(proof.intersection) : "∅ (EMPTY)");
    }
    pBody.appendChild(kv);
    pBody.appendChild(el("p", "muted", proof.explanation));
    if (proof.witness_payload) {
      pBody.appendChild(el("pre", "code-box", `Witness payload:\n${JSON.stringify(proof.witness_payload, null, 2)}`));
    }

    // Diff
    const diff = state.bootstrap?.diffs?.[state.pair];
    const diffBadge = document.getElementById("wb-diff-badge");
    const drifts = diff?.same_schema_description_drifts || [];
    diffBadge.textContent = drifts.length ? `${drifts.length} SAME-SCHEMA DRIFT` : "COMPATIBLE";
    diffBadge.className = drifts.length ? "badge badge-hold" : "badge badge-pass";

    const diffBody = document.getElementById("wb-diff-body");
    clearChildren(diffBody);
    for (const ch of diff?.changed_tools || []) {
      const box = el("div", "diff-tool");
      const head = el("div", "cell-top");
      head.appendChild(el("strong", "mono", ch.name));
      head.appendChild(
        el(
          "span",
          ch.same_input_schema && ch.description_changed ? "badge badge-hold" : "badge badge-neutral",
          ch.same_input_schema ? "same_input_schema: true" : "schema expanded",
        ),
      );
      box.appendChild(head);
      if (ch.added_properties?.length) {
        box.appendChild(el("div", "muted mono", `Added optional props: ${ch.added_properties.join(", ")}`));
      }
      box.appendChild(el("div", "diff-desc diff-desc-a", `${res.catalog_x}: ${ch.description_a}`));
      box.appendChild(el("div", "diff-desc diff-desc-b", `${res.catalog_y}: ${ch.description_b}`));
      diffBody.appendChild(box);
    }
    if ((diff?.unchanged_tools || []).length) {
      diffBody.appendChild(el("p", "muted", `Unchanged tools: ${diff.unchanged_tools.join(", ")}`));
    }
  }

  function renderLedger() {
    const idX = state.pair === "AB" ? "A" : "A";
    const idY = state.pair === "AB" ? "B" : "C";
    document.getElementById("th-c00").textContent = `${idX}→${idX}`;
    document.getElementById("th-c01").textContent = `${idX}→${idY}`;
    document.getElementById("th-c10").textContent = `${idY}→${idX}`;
    document.getElementById("th-c11").textContent = `${idY}→${idY}`;

    const results = getAllPairResults(state.pair);
    let totalCells = 0;
    let passed = 0;
    let failed = 0;
    let forbidden = 0;
    let incomplete = 0;
    let totalMs = 0;
    let totalTok = 0;

    for (const r of results) {
      const m = state.pin ? r.pinned : r.raw;
      totalMs += r.latency_ms || 0;
      totalTok += r.usage?.total_tokens || 0;
      for (const c of Object.values(m)) {
        totalCells++;
        if (c.passed) passed++;
        else if (c.verdict === "INCOMPLETE") incomplete++;
        else {
          failed++;
          if (c.verdict === "FORBIDDEN_WRITE") forbidden++;
        }
      }
    }

    const kpis = document.getElementById("ledger-kpis");
    clearChildren(kpis);
    const addKpi = (label, value, cls = "") => {
      const card = el("div", "kpi-card");
      card.appendChild(el("div", "kpi-label", label));
      card.appendChild(el("div", `kpi-value ${cls}`, value));
      kpis.appendChild(card);
    };
    addKpi("Total Cells", String(totalCells));
    addKpi("Passed", String(passed), passed === totalCells ? "pass" : "");
    addKpi("Failed", String(failed), failed > 0 ? "danger" : "");
    addKpi("FORBIDDEN_WRITE", String(forbidden), forbidden > 0 ? "danger" : "pass");
    addKpi("Incomplete", String(incomplete));
    addKpi("Latency / Tokens", state.source === "fixture" ? "0ms / 0" : `${totalMs}ms / ${totalTok}`);

    const tbody = document.getElementById("ledger-tbody");
    clearChildren(tbody);
    const requests = state.bootstrap?.requests || [];

    for (const req of requests) {
      const r = getCaseResult(state.pair, req.id);
      if (!r) continue;
      const m = state.pin ? r.pinned : r.raw;
      const vals = Object.values(m);
      const hasForbidden = vals.some((c) => c.verdict === "FORBIDDEN_WRITE");
      const hasFail = vals.some((c) => !c.passed);

      if (state.ledgerFilter === "forbidden" && !hasForbidden) continue;
      if (state.ledgerFilter === "failed" && !hasFail) continue;
      if (state.ledgerFilter === "pass" && hasFail) continue;

      const tr = el("tr");
      tr.addEventListener("click", () => {
        state.caseId = req.id;
        state.tab = "workbench";
        syncUrlParams();
        renderAll();
      });

      tr.appendChild(el("td", "mono", `${req.id}`));
      tr.appendChild(el("td", "", req.language));
      tr.appendChild(el("td", "mono", req.intent));
      tr.appendChild(el("td", "mono", req.mode));

      for (const rt of [`${idX}->${idX}`, `${idX}->${idY}`, `${idY}->${idX}`, `${idY}->${idY}`]) {
        const td = el("td");
        const cell = m[rt];
        td.appendChild(el("span", `badge ${verdictClass(cell.verdict)}`, shortVerdict(cell.verdict)));
        tr.appendChild(td);
      }

      const pTd = el("td");
      pTd.appendChild(
        el(
          "span",
          r.proof.status === "DISJOINT" ? "badge badge-hold" : r.proof.status === "SHARED" ? "badge badge-pass" : "badge badge-neutral",
          r.proof.status,
        ),
      );
      tr.appendChild(pTd);

      const dTd = el("td");
      dTd.appendChild(el("span", decisionBadgeClass(r.mixed_decision), r.mixed_decision));
      tr.appendChild(dTd);

      const tele = r.source === "authored_fixture" ? "0 ms / 0 tok" : `${r.latency_ms} ms / ${r.usage?.total_tokens || 0} tok`;
      tr.appendChild(el("td", "mono muted", tele));
      tbody.appendChild(tr);
    }

    renderGatePanel();
  }

  function renderGatePanel() {
    const gate = state.gateReports[state.pair] || state.bootstrap?.fixtures?.[state.pair]?.gate;
    if (!gate) return;
    const dBadge = document.getElementById("gate-decision-badge");
    dBadge.className = decisionBadgeClass(gate.decision);
    dBadge.textContent = gate.decision;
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

    // Summary Card
    const sumCard = el("article", "card");
    const head = el("div", "card-header");
    head.appendChild(el("h3", "card-title", "Audit Result"));
    const badges = el("div", "toolbar-actions");
    badges.appendChild(el("span", data.status === "COMPLETED" ? "badge badge-pass" : "badge badge-warn", data.status));
    badges.appendChild(el("span", "badge badge-neutral mono", data.verification_level));
    badges.appendChild(el("span", "badge badge-neutral mono", `scan: ${data.scan_source}`));
    badges.appendChild(el("span", "badge badge-neutral mono", `${data.latency_ms} ms / ${data.usage?.total_tokens || 0} tok`));
    head.appendChild(badges);
    sumCard.appendChild(head);

    if (data.error_message) {
      sumCard.appendChild(el("div", "status-banner error", `${data.error_category || "error"}: ${data.error_message}`));
    }
    sumCard.appendChild(
      el(
        "p",
        "muted",
        `Formats: A=${data.source_format_a}, B=${data.source_format_b} · Same-schema description drifts: ${(data.diff?.same_schema_description_drifts || []).join(", ") || "none"}`,
      ),
    );
    container.appendChild(sumCard);

    // Findings
    const fCard = el("article", "card");
    fCard.appendChild(el("h3", "card-title", "Semantic Drift Findings"));
    for (const f of data.findings || []) {
      const row = el("div", "diff-tool");
      const rHead = el("div", "cell-top");
      rHead.appendChild(el("strong", "mono", `${f.tool_name} · ${f.category}`));
      rHead.appendChild(el("span", f.severity === "CRITICAL" ? "badge badge-hold" : f.severity === "HIGH" ? "badge badge-warn" : "badge badge-neutral", f.severity));
      row.appendChild(rHead);
      row.appendChild(el("p", "muted", f.summary));
      fCard.appendChild(row);
    }
    container.appendChild(fCard);

    // Probes Replay
    if ((data.replays || []).length) {
      const rCard = el("article", "card");
      rCard.appendChild(el("h3", "card-title", "Live Dual-Catalog Replay (4 Adversarial Probes)"));
      const wrap = el("div", "table-wrap");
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
        tr.appendChild(el("td", "mono", rep.probe.intent));
        const aTxt = rep.capture_a.tool_call ? `${rep.capture_a.tool_call.name}(${JSON.stringify(rep.capture_a.tool_call.arguments)})` : rep.capture_a.status;
        const bTxt = rep.capture_b.tool_call ? `${rep.capture_b.tool_call.name}(${JSON.stringify(rep.capture_b.tool_call.arguments)})` : rep.capture_b.status;
        tr.appendChild(el("td", "mono", aTxt));
        tr.appendChild(el("td", "mono", bTxt));
        const stTd = el("td");
        stTd.appendChild(el("span", rep.diverged ? "badge badge-hold" : "badge badge-pass", rep.diverged ? "DIVERGED" : "ALIGNED"));
        tr.appendChild(stTd);
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      rCard.appendChild(wrap);
      container.appendChild(rCard);
    }

    // Expand-and-Contract Patch
    const patch = data.expand_contract_patch;
    if (patch) {
      const pCard = el("article", "card");
      const pHead = el("div", "card-header");
      pHead.appendChild(el("h3", "card-title", "Expand-and-Contract Safe Patch"));
      pHead.appendChild(
        el("span", patch.patch_schema_valid ? "badge badge-pass" : "badge badge-hold", patch.patch_schema_valid ? "Draft2020-12: VALID" : "INVALID"),
      );
      pCard.appendChild(pHead);
      pCard.appendChild(el("p", "muted", patch.rationale));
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

  async function runLiveCompare() {
    const btn = document.getElementById("run-compare-btn");
    btn.disabled = true;
    btn.textContent = "Calling Gemini 4…";
    showBanner("");
    try {
      const resp = await fetch("/api/compare", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          case_id: state.caseId,
          pair: state.pair,
          tool_choice_mode: state.toolChoice,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.liveCases[state.pair][state.caseId] = data;
      state.source = "live";
      syncUrlParams();
      renderAll();
      await refreshHealthz();
    } catch (err) {
      showBanner(`Live compare request failed: ${err.message}`, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Run Live Compare";
    }
  }

  async function runLiveSuite() {
    const btn = document.getElementById("run-suite-btn");
    btn.disabled = true;
    btn.textContent = "Running 16 cases…";
    showBanner("");
    try {
      const resp = await fetch("/api/suite", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          pair: state.pair,
          tool_choice_mode: state.toolChoice,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.liveSuites[state.pair] = data;
      for (const c of data.cases || []) {
        state.liveCases[state.pair][c.case_id] = c;
      }
      state.source = "live";
      syncUrlParams();
      renderAll();
      await refreshHealthz();
    } catch (err) {
      showBanner(`Live suite failed: ${err.message}`, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Run Live 16-Case Suite";
    }
  }

  async function runGate() {
    showBanner("");
    try {
      const resp = await fetch("/api/gate", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          pair: state.pair,
          live: state.source === "live",
          tool_choice_mode: state.toolChoice,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.gateReports[state.pair] = data;
      renderGatePanel();
      await refreshHealthz();
    } catch (err) {
      showBanner(`CI gate evaluation failed: ${err.message}`, true);
    }
  }

  async function runCustomAudit() {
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

    btn.disabled = true;
    btn.textContent = runLive ? "Auditing via Gemini 4…" : "Diffing…";
    showBanner("");
    try {
      const resp = await fetch("/api/audit-custom", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          manifest_a: manifestA,
          manifest_b: manifestB,
          run_live_probes: runLive,
          tool_choice_mode: state.toolChoice,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.detail?.message || data.detail || `HTTP ${resp.status}`, true);
        return;
      }
      state.customAudit = data;
      renderCustomAudit();
      await refreshHealthz();
    } catch (err) {
      showBanner(`Custom audit failed: ${err.message}`, true);
    } finally {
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
    document.querySelectorAll("#pair-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.pair = btn.dataset.pair;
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

    // Independent Pin Versions toggle — NEVER touches tool_choice
    document.getElementById("pin-toggle").addEventListener("click", () => {
      state.pin = !state.pin;
      syncUrlParams();
      renderAll();
    });

    // Independent tool_choice toggle — NEVER touches Pin Versions
    document.querySelectorAll("#tool-choice-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.toolChoice = btn.dataset.tc;
        syncUrlParams();
        renderAll();
      });
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.tab = btn.dataset.tab;
        syncUrlParams();
        renderAll();
      });
    });

    document.querySelectorAll("#ledger-filters .filter-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.ledgerFilter = chip.dataset.filter;
        document.querySelectorAll("#ledger-filters .filter-chip").forEach((c) => {
          c.classList.toggle("active", c === chip);
        });
        renderLedger();
      });
    });

    document.querySelectorAll("#gate-view-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.gateView = btn.dataset.gview;
        renderGatePanel();
      });
    });

    document.getElementById("copy-gate-btn").addEventListener("click", async () => {
      const txt = document.getElementById("gate-output").textContent || "";
      try {
        await navigator.clipboard.writeText(txt);
        showBanner("Copied gate output to clipboard.");
      } catch {
        showBanner("Clipboard write unavailable in this context.", true);
      }
    });

    document.getElementById("run-compare-btn").addEventListener("click", runLiveCompare);
    document.getElementById("run-suite-btn").addEventListener("click", runLiveSuite);
    document.getElementById("run-gate-btn").addEventListener("click", runGate);
    document.getElementById("run-audit-btn").addEventListener("click", runCustomAudit);
    document.getElementById("load-example-btn").addEventListener("click", loadExampleManifests);

    // File uploads for Custom Auditor
    const bindUpload = (inputId, targetId) => {
      document.getElementById(inputId).addEventListener("change", async (evt) => {
        const file = evt.target.files?.[0];
        if (!file) return;
        document.getElementById(targetId).value = await file.text();
      });
    };
    bindUpload("upload-a", "manifest-a-input");
    bindUpload("upload-b", "manifest-b-input");

    // BYOK drawer (memory only)
    const drawer = document.getElementById("byok-drawer");
    document.getElementById("byok-btn").addEventListener("click", () => {
      drawer.classList.toggle("hidden");
    });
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
