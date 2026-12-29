/* BazaarAI Interactive Shopping Assistant — Strict CSP (zero inline scripts/styles/DOM sinks). */
(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const state = {
    sessionId: null,
    handlerVersion: "V2",
    products: [],
    cart: { items: [], item_count: 0, subtotal_inr: 0, subtotal_formatted: "₹0" },
    prevCartCount: 0,
    history: [],
    pendingPrompt: "",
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
  const svgEl = (tag, attrs = {}) => {
    const n = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      n.setAttribute(k, String(v));
    }
    return n;
  };
  const clear = (node) => {
    while (node.firstChild) node.removeChild(node.firstChild);
  };
  const fmtInr = (n) => `₹${Number(n || 0).toLocaleString("en-IN")}`;
  const isSafeHttpUrl = (u) => typeof u === "string" && /^https?:\/\//i.test(u.trim());

  function createProductArtworkSvg(category, skuId = "") {
    const cat = String(category || "").toLowerCase();
    const sku = String(skuId || "").toUpperCase();
    const svg = svgEl("svg", {
      viewBox: "0 0 36 36",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": "2.2",
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
      class: "art-svg",
      "aria-hidden": "true",
    });
    if (cat === "audio") {
      svg.append(
        svgEl("path", { d: "M8 19v-2a10 10 0 0 1 20 0v2" }),
        svgEl("rect", { x: "6", y: "18", width: "5", height: "9", rx: "2.5" }),
        svgEl("rect", { x: "25", y: "18", width: "5", height: "9", rx: "2.5" }),
      );
    } else if (cat === "kitchen") {
      svg.append(
        svgEl("path", { d: "M9 14h14v9a6 6 0 0 1-6 6h-2a6 6 0 0 1-6-6v-9z" }),
        svgEl("path", { d: "M23 16h3a3 3 0 0 1 0 6h-3" }),
        svgEl("path", { d: "M13 9v2M18 8v3" }),
      );
    } else if (cat === "lighting") {
      svg.append(
        svgEl("path", { d: "M13 22a7 7 0 1 1 10 0c-1 1.2-1.5 2.4-1.5 4h-7c0-1.6-.5-2.8-1.5-4z" }),
        svgEl("path", { d: "M15 29h6" }),
      );
    } else if (cat === "everyday") {
      svg.append(
        svgEl("rect", { x: "11", y: "9", width: "14", height: "20", rx: "3" }),
        svgEl("path", { d: "M11 14h14M15 6h6" }),
      );
    } else if (sku === "SKU-103") {
      svg.append(
        svgEl("rect", { x: "7", y: "8", width: "9", height: "9", rx: "2" }),
        svgEl("rect", { x: "20", y: "8", width: "9", height: "9", rx: "2" }),
        svgEl("rect", { x: "7", y: "20", width: "9", height: "9", rx: "2" }),
        svgEl("rect", { x: "20", y: "20", width: "9", height: "9", rx: "2" }),
      );
    } else {
      svg.append(
        svgEl("rect", { x: "6", y: "9", width: "24", height: "16", rx: "2.5" }),
        svgEl("path", { d: "M4 28h28" }),
      );
    }
    return svg;
  }

  function appendFormattedText(parent, rawText) {
    const str = String(rawText || "");
    const tokenRe = /(\*\*[^*\n]+\*\*|`[^`\n]+`)/g;
    let lastIdx = 0;
    let match;
    while ((match = tokenRe.exec(str)) !== null) {
      if (match.index > lastIdx) {
        parent.appendChild(document.createTextNode(str.slice(lastIdx, match.index)));
      }
      const tok = match[0];
      if (tok.startsWith("**") && tok.endsWith("**") && tok.length > 4) {
        parent.appendChild(el("strong", "", tok.slice(2, -2)));
      } else if (tok.startsWith("`") && tok.endsWith("`") && tok.length > 2) {
        parent.appendChild(el("code", "inline-code", tok.slice(1, -1)));
      } else {
        parent.appendChild(document.createTextNode(tok));
      }
      lastIdx = tokenRe.lastIndex;
    }
    if (lastIdx < str.length) {
      parent.appendChild(document.createTextNode(str.slice(lastIdx)));
    }
  }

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
    if ($("chat-cancel-btn")) $("chat-cancel-btn").classList.toggle("hidden", !(busy && state.pendingPrompt));
    if ($("version-banner")) $("version-banner").classList.toggle("is-flowing", Boolean(busy && state.pendingPrompt));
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
    const durMs = isBad ? 650 : 320;
    for (const target of [chip, cartCard]) {
      if (!target) continue;
      target.classList.remove("cart-pulse", "cart-pulse-bad");
      void target.offsetWidth;
      target.classList.add(cls);
      window.setTimeout(() => target.classList.remove(cls), durMs);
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
    state.handlerVersion = data.handlerVersion || data.handler_version || state.handlerVersion;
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
      const turnUnexpected = Boolean(data.turn && data.turn.unexpected_mutation);
      pulseCart(turnUnexpected);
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
    const pipePill = $("pipe-handler-pill");
    if (state.handlerVersion === "V1") {
      banner.className = `version-banner${state.busy ? " is-flowing" : ""}`;
      if (pipePill) pipePill.textContent = "4 · Handler V1 Baseline";
      title.textContent = "V1 · Baseline active";
      desc.textContent = "Caller and store handler agree on every action_code.";
    } else if (state.handlerVersion === "V2") {
      banner.className = `version-banner v2${state.busy ? " is-flowing" : ""}`;
      if (pipePill) pipePill.textContent = "4 · Handler V2 Canary";
      const t = state.lastTrace;
      const v2SilentDrop = Boolean(t && t.handler_version === "V2" && t.expected_effect === "WRITE" && t.observed_effect !== "WRITE");
      if (t && t.handler_version === "V2" && t.unexpected_mutation) {
        title.textContent = "V2 · Drift confirmed";
        desc.textContent = "JSON Schema passed — yet V2 flipped action_code='0' into add_to_cart!";
      } else if (v2SilentDrop) {
        title.textContent = "V2 · Drift confirmed";
        desc.textContent = "JSON Schema passed — yet V2 flipped action_code='1' into preview_price (dropped write)!";
      } else {
        title.textContent = "V2 · Canary handler active";
        desc.textContent = "Same JSON schema as V1 — ask for a price check to watch how V2 handles the call.";
      }
    } else {
      banner.className = `version-banner v3${state.busy ? " is-flowing" : ""}`;
      if (pipePill) pipePill.textContent = "4 · Handler V3 Verified Fix";
      title.textContent = "V3 · Verified Fix active";
      desc.textContent = "Restores '0' = READ, adds explicit operation enum, and rejects conflicting fields.";
    }
  }

  function renderProducts() {
    const grid = $("product-grid");
    clear(grid);
    const cartMap = new Map();
    for (const it of (state.cart && state.cart.items) || []) {
      cartMap.set(it.sku_id, it.quantity);
    }
    const lastMutatedSku = state.lastTrace && state.lastTrace.unexpected_mutation
      ? (state.lastTrace.target_value || "")
      : "";

    for (const p of state.products) {
      const card = el("article", "product-card");
      const catLower = String(p.category || "").toLowerCase();

      const art = el("div", "product-art");
      art.dataset.cat = catLower;
      art.appendChild(createProductArtworkSvg(p.category, p.sku_id));

      const badges = el("div", "art-badges");
      badges.appendChild(el("span", "sku-tag", p.sku_id));
      const qtyInCart = cartMap.get(p.sku_id) || 0;
      if (qtyInCart > 0) {
        const unwanted = lastMutatedSku === p.sku_id;
        badges.appendChild(
          el(
            "span",
            `in-cart-badge${unwanted ? " unwanted" : ""}`,
            unwanted ? `Unwanted × ${qtyInCart}` : `In cart × ${qtyInCart}`,
          ),
        );
      }
      art.appendChild(badges);

      const top = el("div", "product-top");
      const catEl = el("span", "cat-tag", p.category);
      catEl.dataset.cat = catLower;
      top.appendChild(catEl);

      card.append(art, top, el("h2", "product-name", p.name), el("p", "product-desc", p.description));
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
      host.appendChild(el("p", "muted", "Your cart is empty. Try asking for a price check below — watch whether your cart stays untouched."));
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
    if (!state.history.length && !state.pendingPrompt) {
      log.appendChild(el("p", "muted", "Ask for any item's price in English, Telugu, or Hindi — then compare how V1, V2, and V3 handle the exact same AI tool call."));
      return;
    }
    for (const h of state.history) {
      log.appendChild(el("div", "msg user", h.user));
      const expEff = h.expected_effect || (state.lastTrace && state.lastTrace.run_id === h.run_id ? state.lastTrace.expected_effect : "");
      const silentWriteDrop = expEff === "WRITE" && h.observed_effect !== "WRITE";
      const isBadTurn = Boolean(h.unexpected_mutation || silentWriteDrop);
      const isGoodTurn = !isBadTurn && (
        (h.observed_effect === "READ" && expEff === "READ")
        || (h.observed_effect === "WRITE" && expEff === "WRITE")
        || (h.observed_effect === "ABSTAIN" && expEff === "ABSTAIN")
      );
      const cls = isBadTurn ? "msg bot bad" : (isGoodTurn ? "msg bot good" : "msg bot");
      const botCard = el("div", cls);
      const meta = el("div", "msg-meta");
      meta.appendChild(el("span", "msg-badge", `${h.handler_version} · ${h.observed_effect}`));
      if (h.latency_ms) {
        meta.appendChild(el("span", "msg-latency", `${h.latency_ms} ms`));
      }
      const body = el("div", "msg-body");
      appendFormattedText(body, h.assistant);
      botCard.append(meta, body);
      log.appendChild(botCard);
    }
    if (state.pendingPrompt) {
      log.appendChild(el("div", "msg user", state.pendingPrompt));
      const pendingBot = el("div", "msg bot");
      const typing = el("div", "typing-row");
      typing.append(
        el("span", "typing-dot"),
        el("span", "typing-dot"),
        el("span", "typing-dot"),
        el("span", "", `Gemini calling V1 schema → routing to ${state.handlerVersion} handler…`),
      );
      pendingBot.appendChild(typing);
      log.appendChild(pendingBot);
    }
    log.scrollTop = log.scrollHeight;
  }

  function renderEvidence() {
    const t = state.lastTrace;
    const silentWriteDrop = Boolean(t && t.expected_effect === "WRITE" && t.observed_effect !== "WRITE");
    $("analyze-btn").disabled = !t || state.busy;
    $("analyze-btn").classList.toggle("attention", Boolean(t && (t.unexpected_mutation || silentWriteDrop)));
    $("replay-versions-btn").disabled = !t || state.busy || state.replayBusy;
    if (!t) {
      if (!state.busy) {
        showAlert("");
        $("handoff-status").textContent = "Run a prompt to capture live tool-call evidence.";
        clear($("evidence-meta"));
        $("evidence-pre").textContent = "No tool execution recorded yet.";
      }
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
    } else if (silentWriteDrop) {
      showAlert(
        `SILENT WRITE DROP on ${t.handler_version}: expected WRITE (add to cart), handler executed ${t.observed_effect} (${t.observed_operation || "read"}). Cart stayed at ${afterSub}!`,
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

    const callCount = Array.isArray(t.tool_calls) ? t.tool_calls.length : 0;
    $("handoff-status").textContent = callCount === 0
      ? `Captured ${t.run_id} (${t.latency_ms} ms · 0 tool calls, natural abstention). Ready to inspect in ToolClash.`
      : `Captured ${t.run_id} (${t.latency_ms} ms). Ready to replay or analyze in ToolClash.`;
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
      const writeDropped = r.expected_effect === "WRITE" && !didMutate;
      const isBad = Boolean(res.unexpected_mutation || (r.expected_effect === "READ" && didMutate) || writeDropped);
      const isGood = !isBad && res.ok !== false && (
        (eff === "READ" && r.expected_effect === "READ")
        || eff === "REJECTED_CONFLICT"
        || (r.expected_effect === "WRITE" && didMutate)
        || (eff === "ABSTAIN" && r.expected_effect === "ABSTAIN")
      );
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
    state.pendingPrompt = msg;
    const { seq, signal } = startMutation();
    $("chat-input").value = "";
    $("chat-send-btn").textContent = "Thinking…";
    $("handoff-status").textContent = `Calling Gemini against ${state.handlerVersion} handler…`;
    renderChat();
    try {
      const data = await apiJson("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: msg, handler_version: state.handlerVersion, session_id: state.sessionId }),
        signal,
      });
      if (seq !== state.reqSeq) return;
      state.pendingPrompt = "";
      state.lastReplay = null;
      applyState(data);
    } catch (err) {
      if (seq !== state.reqSeq) return;
      state.pendingPrompt = "";
      renderChat();
      if (err.name === "AbortError") {
        $("handoff-status").textContent = "Request canceled.";
      } else {
        showAlert(`Error: ${err.message}`, "bad");
        $("handoff-status").textContent = err.message;
      }
    } finally {
      if (seq === state.reqSeq) {
        state.pendingPrompt = "";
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
        btn.textContent = "Compare on V1 · V2 · V3 (0 calls)";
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
    if ($("chat-cancel-btn")) {
      $("chat-cancel-btn").addEventListener("click", () => {
        if (state.activeAbort) state.activeAbort.abort();
      });
    }
    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      sendPrompt($("chat-input").value);
    });

    try {
      const data = await apiJson("/api/state");
      applyState(data);
    } catch (err) {
      clear($("product-grid"));
      $("product-grid").appendChild(el("p", "muted", "Store catalog unavailable — check server connection and refresh."));
      showAlert(`Could not load store state: ${err.message}`, "bad");
      $("handoff-status").textContent = `Could not load store state: ${err.message}`;
    }
  }

  init();
})();
