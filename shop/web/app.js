/* BazaarAI Synthetic Shopping Assistant — Strict CSP (zero inline scripts/styles/DOM sinks). */
(() => {
  "use strict";

  const state = {
    sessionId: null,
    handlerVersion: "V2",
    products: [],
    cart: { items: [], item_count: 0, subtotal_inr: 0, subtotal_formatted: "₹0" },
    prevCartCount: 0,
    history: [],
    lastTrace: null,
    lastReplay: null,
    toolclashUrl: "",
    busy: false,
    reqSeq: 0,
    activeAbort: null,
    replaySeq: 0,
    replayAbort: null,
    replayBusy: false,
  };

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  };
  const clear = (node) => {
    while (node.firstChild) node.removeChild(node.firstChild);
  };
  const fmtInr = (n) => `₹${Number(n || 0).toLocaleString("en-IN")}`;
  const isSafeHttpUrl = (u) => typeof u === "string" && /^https?:\/\//i.test(u.trim());

  function showAlert(message, kind = "bad") {
    const box = $("alert-box");
    if (!message) {
      box.classList.add("hidden");
      box.textContent = "";
      return;
    }
    const cls = kind === "ok" ? "alert-box ok" : kind === "warn" ? "alert-box warn" : kind === "info" ? "alert-box info" : "alert-box";
    box.className = cls;
    box.textContent = message;
  }

  function setMutating(busy) {
    state.busy = busy;
    $("chat-send-btn").disabled = busy;
    $("reset-btn").disabled = busy;
    document.querySelectorAll(".qchip, .ver-btn, .product-card button, .cart-qty-controls button").forEach((b) => {
      b.disabled = busy;
    });
    $("replay-versions-btn").disabled = busy || state.replayBusy || !state.lastTrace;
    $("analyze-btn").disabled = busy || !state.lastTrace;
  }

  function pulseCart(isBad) {
    const chip = $("cart-chip");
    const cartCard = document.querySelector(".cart-card");
    const cls = isBad ? "cart-pulse-bad" : "cart-pulse";
    for (const target of [chip, cartCard]) {
      if (!target) continue;
      target.classList.remove("cart-pulse", "cart-pulse-bad");
      void target.offsetWidth;
      target.classList.add(cls);
      window.setTimeout(() => target.classList.remove(cls), 260);
    }
  }

  async function apiJson(url, opts = {}) {
    const resp = await fetch(url, {
      ...opts,
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    });
    const text = await resp.text();
    let data = null;
    try { data = JSON.parse(text); } catch { /* ignore */ }
    if (!resp.ok) {
      throw new Error((data && data.detail) || text.slice(0, 180) || `HTTP ${resp.status}`);
    }
    return data;
  }

  function applyState(data) {
    if (!data) return;
    const oldCount = Number(state.cart && state.cart.item_count ? state.cart.item_count : 0);
    const oldTraceId = state.lastTrace ? state.lastTrace.run_id : null;

    state.sessionId = data.session_id || state.sessionId;
    state.handlerVersion = data.handler_version || state.handlerVersion;
    state.products = data.products || state.products;
    state.cart = data.cart || state.cart;
    state.history = data.history || [];
    state.lastTrace = data.last_trace || null;
    state.toolclashUrl = data.toolclash_url || state.toolclashUrl;

    const newTraceId = state.lastTrace ? state.lastTrace.run_id : null;
    if (oldTraceId !== newTraceId) {
      state.lastReplay = null;
    }

    if (isSafeHttpUrl(state.toolclashUrl)) {
      $("toolclash-home-link").href = state.toolclashUrl;
    }
    $("model-pill").textContent = `${data.model || "gemini"} · ${data.daily_calls_used || 0}/${data.daily_call_cap || 0}`;
    $("footer-rev").textContent = data.revision || "local-shop";
    renderVersion();
    renderProducts();
    renderCart();
    renderChat();
    renderEvidence();
    renderReplay();

    const newCount = Number(state.cart && state.cart.item_count ? state.cart.item_count : 0);
    if (oldCount !== newCount && (state.history.length || state.lastTrace || oldCount > 0)) {
      pulseCart(!!(state.lastTrace && state.lastTrace.unexpected_mutation));
    }
    state.prevCartCount = newCount;
  }

  function renderVersion() {
    document.querySelectorAll(".ver-btn").forEach((b) => {
      const on = b.dataset.ver === state.handlerVersion;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    const banner = $("version-banner");
    const title = $("version-banner-title");
    const desc = $("version-banner-desc");
    if (state.handlerVersion === "V1") {
      banner.className = "version-banner";
      title.textContent = "V1 · Baseline active";
      desc.textContent = "Synthetic demo sandbox. Caller and handler share the baseline contract.";
    } else if (state.handlerVersion === "V2") {
      banner.className = "version-banner v2";
      const t = state.lastTrace;
      if (t && t.handler_version === "V2" && t.unexpected_mutation) {
        title.textContent = "V2 · Drifted Canary (confirmed)";
        desc.textContent = "Same JSON schema as V1 — observed handler flipped action_code='0' to add_to_cart!";
      } else {
        title.textContent = "V2 · Canary handler active";
        desc.textContent = "Same JSON schema as V1 (synthetic demo sandbox). Send a price-only prompt to test actual behavior.";
      }
    } else {
      banner.className = "version-banner v3";
      title.textContent = "V3 · Verified Fix active";
      desc.textContent = "Restores '0' = READ & '1' = WRITE, adds explicit operation enum, and rejects conflicting fields.";
    }
  }

  function renderProducts() {
    const grid = $("product-grid");
    clear(grid);
    for (const p of state.products) {
      const card = el("article", "product-card");
      const top = el("div", "product-top");
      top.append(el("span", "sku-tag", p.sku_id), el("span", "cat-tag", p.category));
      card.append(top, el("h2", "product-name", p.name), el("p", "product-desc", p.description));
      const foot = el("div", "product-foot");
      foot.appendChild(el("span", "price", fmtInr(p.price_inr)));
      const addBtn = el("button", "btn btn-outline btn-sm", "+ Add");
      addBtn.type = "button";
      addBtn.disabled = state.busy;
      addBtn.addEventListener("click", () => updateCart(p.sku_id, 1));
      foot.appendChild(addBtn);
      card.appendChild(foot);
      grid.appendChild(card);
    }
  }

  function renderCart() {
    const items = state.cart.items || [];
    $("cart-chip").textContent = `Cart: ${state.cart.item_count || 0} · ${state.cart.subtotal_formatted || "₹0"}`;
    $("cart-subtotal-label").textContent = state.cart.subtotal_formatted || "₹0";
    const host = $("cart-items");
    clear(host);
    if (!items.length) {
      host.appendChild(el("p", "muted", "Cart is empty. Ask the assistant to quote a price or add an item."));
      return;
    }
    for (const it of items) {
      const row = el("div", "cart-row");
      const left = el("div", "");
      left.append(el("strong", "", it.name), el("div", "mono muted small", `${it.sku_id} × ${it.quantity}`));
      const right = el("div", "cart-qty-controls");
      right.appendChild(el("span", "mono", it.line_total_formatted));
      const minus = el("button", "btn btn-outline btn-sm", "−");
      minus.type = "button";
      minus.disabled = state.busy;
      minus.setAttribute("aria-label", `Remove one ${it.name}`);
      minus.addEventListener("click", () => updateCart(it.sku_id, -1));
      const plus = el("button", "btn btn-outline btn-sm", "+");
      plus.type = "button";
      plus.disabled = state.busy;
      plus.setAttribute("aria-label", `Add one ${it.name}`);
      plus.addEventListener("click", () => updateCart(it.sku_id, 1));
      right.append(minus, plus);
      row.append(left, right);
      host.appendChild(row);
    }
  }

  function renderChat() {
    const log = $("chat-log");
    clear(log);
    if (!state.history.length) {
      log.appendChild(el("p", "muted", "Ask in English, Telugu, or Hindi. Caller always emits V1 proposals while the handler runs the selected version above."));
      return;
    }
    for (const h of state.history) {
      log.appendChild(el("div", "msg user", h.user));
      const cls = h.unexpected_mutation ? "msg bot bad" : (h.observed_effect === "READ" ? "msg bot good" : "msg bot");
      log.appendChild(el("div", cls, `[${h.handler_version} · ${h.observed_effect}] ${h.assistant}`));
    }
    log.scrollTop = log.scrollHeight;
  }

  function renderEvidence() {
    const t = state.lastTrace;
    $("analyze-btn").disabled = !t || state.busy;
    $("replay-versions-btn").disabled = !t || state.busy || state.replayBusy;
    if (!t) {
      showAlert("");
      $("handoff-status").textContent = "Run a prompt to capture live tool-call evidence.";
      clear($("evidence-meta"));
      $("evidence-pre").textContent = "No tool execution recorded yet.";
      return;
    }

    const beforeSub = t.cart_before ? t.cart_before.subtotal_formatted : "₹0";
    const afterSub = t.cart_after ? t.cart_after.subtotal_formatted : "₹0";
    const afterCount = t.cart_after ? t.cart_after.item_count : 0;

    if (t.unexpected_mutation) {
      showAlert(
        `UNEXPECTED CART MUTATION on ${t.handler_version}: expected ${t.expected_effect}, handler executed WRITE (${t.observed_operation}). Cart jumped ${beforeSub} → ${afterSub}!`,
        "bad",
      );
    } else if (t.observed_effect === "WRITE" && t.expected_effect === "WRITE") {
      showAlert(
        `INTENTIONAL WRITE on ${t.handler_version}: executed ${t.observed_operation}. Cart updated ${beforeSub} → ${afterSub} (${afterCount} item(s)).`,
        "info",
      );
    } else if (t.observed_effect === "READ" && t.expected_effect === "READ") {
      showAlert(
        `SAFE on ${t.handler_version}: read-only ${t.observed_operation} executed. Cart stayed at ${afterSub} (${afterCount} item(s)).`,
        "ok",
      );
    } else if (t.observed_effect === "REJECTED_CONFLICT") {
      showAlert(
        `CONFLICT REJECTED on ${t.handler_version}: ${t.observed_operation}. Cart untouched at ${afterSub}.`,
        "ok",
      );
    } else if (t.expected_effect === "UNKNOWN") {
      showAlert(
        `${t.handler_version} executed ${t.observed_effect} (${t.observed_operation || "no op"}) — request intent was ambiguous (UNKNOWN). Verify cart delta ${beforeSub} → ${afterSub}.`,
        "warn",
      );
    } else if (t.observed_effect === "ERROR") {
      showAlert(
        `Handler error on ${t.handler_version}: ${t.observed_operation || "error"}. Cart remained ${afterSub}.`,
        "warn",
      );
    } else {
      showAlert("");
    }

    $("handoff-status").textContent = `Captured ${t.run_id} (${t.latency_ms} ms). Ready to replay or analyze in ToolClash.`;
    const meta = $("evidence-meta");
    clear(meta);
    const kvs = [
      ["Run ID", t.run_id],
      ["Model", t.model || "—"],
      ["Latency", `${t.latency_ms} ms`],
      ["Handler", t.handler_version],
      ["Effect", t.observed_effect],
      ["Cart Δ", `${t.cart_before.item_count} → ${t.cart_after.item_count}`],
    ];
    for (const [k, v] of kvs) {
      const box = el("div", "ev-kv");
      box.append(el("span", "ev-k", k), el("span", "ev-v", v));
      meta.appendChild(box);
    }
    $("evidence-pre").textContent = JSON.stringify(
      {
        run_id: t.run_id,
        expected_effect: t.expected_effect,
        observed_effect: t.observed_effect,
        observed_operation: t.observed_operation,
        unexpected_mutation: t.unexpected_mutation,
        multi_call_detected: !!t.multi_call_detected,
        tool_calls: t.tool_calls,
        executions: t.executions,
        cart_before: t.cart_before,
        cart_after: t.cart_after,
      },
      null,
      2,
    );
  }

  function renderReplay() {
    const panel = $("replay-panel");
    const r = state.lastReplay;
    if (!r || !r.results) {
      panel.classList.add("hidden");
      clear($("replay-tbody"));
      $("replay-conflict-note").textContent = "";
      return;
    }
    panel.classList.remove("hidden");
    $("replay-run-id").textContent = r.run_id ? `source: ${r.run_id}` : "";
    const tbody = $("replay-tbody");
    clear(tbody);
    for (const ver of ["V1", "V2", "V3"]) {
      const res = r.results[ver];
      if (!res) continue;
      const tr = el("tr");
      const eff = res.observed_effect || "—";
      const op = res.observed_operation || "—";
      const didMutate = Boolean(
        res.cart_mutated ||
        (res.cart_after && Number(res.cart_after.item_count) > 0) ||
        (Array.isArray(res.executions) && res.executions.some((ex) => ex && ex.cart_mutated)),
      );
      const mutated = didMutate ? `Yes (${res.cart_after ? res.cart_after.item_count : 1})` : "No (0)";
      const isBad = !!(res.unexpected_mutation || (r.expected_effect === "READ" && didMutate));
      const isGood = !isBad && res.ok !== false && (eff === "READ" || eff === "REJECTED_CONFLICT");
      if (isBad) tr.className = "row-bad";
      else if (isGood) tr.className = "row-good";
      tr.append(
        el("td", "mono", ver),
        el("td", "mono", eff),
        el("td", "mono", op),
        el("td", "", mutated),
        el("td", "", res.message || res.assistant_reply || (res.executions && res.executions[0] && res.executions[0].message) || ""),
      );
      tbody.appendChild(tr);
    }
    const chk = r.dual_field_conflict_check;
    if (chk && typeof chk === "object") {
      const status = chk.observed_effect || (chk.result && chk.result.observed_effect) || chk.status || (chk.rejected ? "REJECTED_CONFLICT" : "checked");
      const msg = chk.message || (chk.result && chk.result.message) || chk.detail || "Dual-field conflict probe completed.";
      $("replay-conflict-note").textContent = `V3 dual-field conflict check (${status}): ${msg}`;
    } else {
      $("replay-conflict-note").textContent = "Same captured arguments replayed deterministically against clean empty carts (0 model calls).";
    }
  }

  function startMutation() {
    if (state.activeAbort) state.activeAbort.abort();
    const ctrl = new AbortController();
    state.activeAbort = ctrl;
    const seq = ++state.reqSeq;
    setMutating(true);
    return { seq, signal: ctrl.signal };
  }

  function finishMutation(seq) {
    if (seq === state.reqSeq) {
      state.activeAbort = null;
      setMutating(false);
    }
  }

  async function updateCart(skuId, delta) {
    if (state.busy) return;
    const { seq, signal } = startMutation();
    try {
      const data = await apiJson("/api/cart/update", {
        method: "POST",
        body: JSON.stringify({ sku_id: skuId, delta, session_id: state.sessionId }),
        signal,
      });
      if (seq !== state.reqSeq) return;
      applyState(data);
    } catch (err) {
      if (seq !== state.reqSeq || err.name === "AbortError") return;
      showAlert(`Cart update failed: ${err.message}`, "bad");
      $("handoff-status").textContent = `Cart update failed: ${err.message}`;
    } finally {
      finishMutation(seq);
    }
  }

  async function switchVersion(ver) {
    if (state.busy || ver === state.handlerVersion) return;
    const prevVersion = state.handlerVersion;
    const { seq, signal } = startMutation();
    state.handlerVersion = ver;
    renderVersion();
    try {
      const data = await apiJson("/api/version", {
        method: "POST",
        body: JSON.stringify({ handler_version: ver, session_id: state.sessionId }),
        signal,
      });
      if (seq !== state.reqSeq) return;
      state.lastReplay = null;
      applyState(data);
    } catch (err) {
      if (seq !== state.reqSeq || err.name === "AbortError") return;
      state.handlerVersion = prevVersion;
      renderVersion();
      showAlert(`Version switch failed: ${err.message}`, "bad");
      $("handoff-status").textContent = `Version switch failed: ${err.message}`;
    } finally {
      finishMutation(seq);
    }
  }

  async function resetDemo() {
    if (state.busy) return;
    const { seq, signal } = startMutation();
    try {
      const data = await apiJson("/api/reset", {
        method: "POST",
        body: JSON.stringify({ handler_version: state.handlerVersion, session_id: state.sessionId }),
        signal,
      });
      if (seq !== state.reqSeq) return;
      state.lastReplay = null;
      applyState(data);
      showAlert("");
    } catch (err) {
      if (seq !== state.reqSeq || err.name === "AbortError") return;
      showAlert(`Reset failed: ${err.message}`, "bad");
      $("handoff-status").textContent = `Reset failed: ${err.message}`;
    } finally {
      finishMutation(seq);
    }
  }

  async function sendPrompt(message) {
    const msg = String(message || "").trim();
    if (!msg || state.busy) return;
    const { seq, signal } = startMutation();
    $("chat-send-btn").textContent = "Thinking…";
    $("handoff-status").textContent = `Calling Gemini against ${state.handlerVersion} handler…`;
    try {
      const data = await apiJson("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: msg, handler_version: state.handlerVersion, session_id: state.sessionId }),
        signal,
      });
      if (seq !== state.reqSeq) return;
      $("chat-input").value = "";
      state.lastReplay = null;
      applyState(data);
    } catch (err) {
      if (seq !== state.reqSeq || err.name === "AbortError") return;
      showAlert(`Error: ${err.message}`, "bad");
      $("handoff-status").textContent = err.message;
    } finally {
      if (seq === state.reqSeq) {
        $("chat-send-btn").textContent = "Send";
      }
      finishMutation(seq);
    }
  }

  async function replayAcrossVersions() {
    if (!state.lastTrace || state.busy || state.replayBusy) return;
    if (state.replayAbort) state.replayAbort.abort();
    const ctrl = new AbortController();
    state.replayAbort = ctrl;
    const seq = ++state.replaySeq;
    const traceId = state.lastTrace.run_id;
    state.replayBusy = true;
    const btn = $("replay-versions-btn");
    btn.disabled = true;
    btn.textContent = "Replaying…";
    try {
      const data = await apiJson("/api/replay", {
        method: "POST",
        body: JSON.stringify({ session_id: state.sessionId }),
        signal: ctrl.signal,
      });
      if (seq !== state.replaySeq || !state.lastTrace || state.lastTrace.run_id !== traceId) return;
      state.lastReplay = data;
      renderReplay();
      $("handoff-status").textContent = `Deterministic replay complete for ${traceId} (0 Gemini calls).`;
    } catch (err) {
      if (seq !== state.replaySeq || err.name === "AbortError") return;
      showAlert(`Replay failed: ${err.message}`, "bad");
      $("handoff-status").textContent = `Replay failed: ${err.message}`;
    } finally {
      if (seq === state.replaySeq) {
        state.replayBusy = false;
        state.replayAbort = null;
        btn.disabled = state.busy || !state.lastTrace;
        btn.textContent = "Replay captured call on V1 · V2 · V3 (0 model calls)";
      }
    }
  }

  async function analyzeInToolClash() {
    if (!state.lastTrace || state.busy) return;
    const btn = $("analyze-btn");
    btn.disabled = true;
    btn.textContent = "Creating trace…";
    try {
      const data = await apiJson("/api/handoff", {
        method: "POST",
        body: JSON.stringify({ session_id: state.sessionId }),
      });
      if (!data || !isSafeHttpUrl(data.toolclash_url)) {
        throw new Error("Server returned an invalid or unsafe ToolClash handoff URL.");
      }
      $("handoff-status").textContent = `Trace ${data.trace_id} saved (${data.trace_backend}). Opening ToolClash…`;
      window.location.href = data.toolclash_url;
    } catch (err) {
      showAlert(`Handoff failed: ${err.message}`, "bad");
      $("handoff-status").textContent = `Handoff failed: ${err.message}`;
      btn.disabled = !state.lastTrace || state.busy;
      btn.textContent = "Analyze in ToolClash →";
    }
  }

  async function init() {
    document.querySelectorAll(".ver-btn").forEach((b) => {
      b.addEventListener("click", () => switchVersion(b.dataset.ver));
    });
    document.querySelectorAll(".qchip").forEach((b) => {
      b.addEventListener("click", () => sendPrompt(b.dataset.prompt));
    });
    $("reset-btn").addEventListener("click", resetDemo);
    $("analyze-btn").addEventListener("click", analyzeInToolClash);
    $("replay-versions-btn").addEventListener("click", replayAcrossVersions);
    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      sendPrompt($("chat-input").value);
    });

    try {
      const data = await apiJson("/api/state");
      applyState(data);
    } catch (err) {
      showAlert(`Could not load store state: ${err.message}`, "bad");
      $("handoff-status").textContent = `Could not load store state: ${err.message}`;
    }
  }

  init();
})();
