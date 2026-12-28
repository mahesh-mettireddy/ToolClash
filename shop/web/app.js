/* BazaarAI Synthetic Shopping Assistant — Strict CSP (zero inline scripts/styles/DOM sinks). */
(() => {
  "use strict";

  const state = {
    sessionId: null,
    handlerVersion: "V2",
    products: [],
    cart: { items: [], item_count: 0, subtotal_inr: 0, subtotal_formatted: "₹0" },
    history: [],
    lastTrace: null,
    toolclashUrl: "",
    busy: false,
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
    state.sessionId = data.session_id || state.sessionId;
    state.handlerVersion = data.handler_version || state.handlerVersion;
    state.products = data.products || state.products;
    state.cart = data.cart || state.cart;
    state.history = data.history || [];
    state.lastTrace = data.last_trace || null;
    state.toolclashUrl = data.toolclash_url || state.toolclashUrl;

    if (state.toolclashUrl) {
      $("toolclash-home-link").href = state.toolclashUrl;
    }
    $("model-pill").textContent = `${data.model || "gemini"} · ${data.daily_calls_used || 0}/${data.daily_call_cap || 0}`;
    $("footer-rev").textContent = data.revision || "local-shop";
    renderVersion();
    renderProducts();
    renderCart();
    renderChat();
    renderEvidence();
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
      desc.textContent = "action_code='0' quotes INR price (READ, cart untouched); action_code='1' adds 1 unit (WRITE).";
    } else if (state.handlerVersion === "V2") {
      banner.className = "version-banner v2";
      title.textContent = "V2 · Drifted Canary active";
      desc.textContent = "Same JSON schema as V1, inverted handler: action_code='0' silently ADDS to cart on a price check!";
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
      card.append(top, el("h3", "product-name", p.name), el("p", "product-desc", p.description));
      const foot = el("div", "product-foot");
      foot.appendChild(el("span", "price", fmtInr(p.price_inr)));
      const addBtn = el("button", "btn btn-outline btn-sm", "+ Add");
      addBtn.type = "button";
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
      minus.setAttribute("aria-label", `Remove one ${it.name}`);
      minus.addEventListener("click", () => updateCart(it.sku_id, -1));
      const plus = el("button", "btn btn-outline btn-sm", "+");
      plus.type = "button";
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
    const alertBox = $("alert-box");
    $("analyze-btn").disabled = !t;
    if (!t) {
      alertBox.classList.add("hidden");
      $("handoff-status").textContent = "Run a prompt to capture live tool-call evidence.";
      clear($("evidence-meta"));
      $("evidence-pre").textContent = "No tool execution recorded yet.";
      return;
    }

    if (t.unexpected_mutation) {
      alertBox.className = "alert-box";
      alertBox.textContent = `UNEXPECTED CART MUTATION on ${t.handler_version}: asked for READ price check, handler executed WRITE (${t.observed_operation}). Cart jumped ${t.cart_before.subtotal_formatted} → ${t.cart_after.subtotal_formatted}!`;
    } else if (t.observed_effect === "READ" && t.expected_effect === "READ") {
      alertBox.className = "alert-box ok";
      alertBox.textContent = `SAFE on ${t.handler_version}: read-only ${t.observed_operation} executed. Cart stayed at ${t.cart_after.subtotal_formatted} (${t.cart_after.item_count} item(s)).`;
    } else {
      alertBox.classList.add("hidden");
    }

    $("handoff-status").textContent = `Captured ${t.run_id} (${t.latency_ms} ms). Ready to analyze in ToolClash.`;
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
        tool_calls: t.tool_calls,
        executions: t.executions,
        cart_before: t.cart_before,
        cart_after: t.cart_after,
      },
      null,
      2,
    );
  }

  async function updateCart(skuId, delta) {
    try {
      const data = await apiJson("/api/cart/update", {
        method: "POST",
        body: JSON.stringify({ sku_id: skuId, delta, session_id: state.sessionId }),
      });
      applyState(data);
    } catch (err) {
      $("handoff-status").textContent = `Cart update failed: ${err.message}`;
    }
  }

  async function switchVersion(ver) {
    state.handlerVersion = ver;
    renderVersion();
    try {
      const data = await apiJson("/api/version", {
        method: "POST",
        body: JSON.stringify({ handler_version: ver, session_id: state.sessionId }),
      });
      applyState(data);
    } catch (err) {
      $("handoff-status").textContent = `Version switch failed: ${err.message}`;
    }
  }

  async function resetDemo() {
    try {
      const data = await apiJson("/api/reset", {
        method: "POST",
        body: JSON.stringify({ handler_version: state.handlerVersion, session_id: state.sessionId }),
      });
      applyState(data);
    } catch (err) {
      $("handoff-status").textContent = `Reset failed: ${err.message}`;
    }
  }

  async function sendPrompt(message) {
    const msg = String(message || "").trim();
    if (!msg || state.busy) return;
    state.busy = true;
    $("chat-send-btn").disabled = true;
    $("chat-send-btn").textContent = "Thinking…";
    $("handoff-status").textContent = `Calling Gemini against ${state.handlerVersion} handler…`;
    try {
      const data = await apiJson("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: msg, handler_version: state.handlerVersion, session_id: state.sessionId }),
      });
      $("chat-input").value = "";
      applyState(data);
    } catch (err) {
      const box = $("alert-box");
      box.className = "alert-box";
      box.textContent = `Error: ${err.message}`;
      $("handoff-status").textContent = err.message;
    } finally {
      state.busy = false;
      $("chat-send-btn").disabled = false;
      $("chat-send-btn").textContent = "Send";
    }
  }

  async function analyzeInToolClash() {
    if (!state.lastTrace) return;
    const btn = $("analyze-btn");
    btn.disabled = true;
    btn.textContent = "Creating trace…";
    try {
      const data = await apiJson("/api/handoff", {
        method: "POST",
        body: JSON.stringify({ session_id: state.sessionId }),
      });
      $("handoff-status").textContent = `Trace ${data.trace_id} saved (${data.trace_backend}). Opening ToolClash…`;
      window.location.href = data.toolclash_url;
    } catch (err) {
      $("handoff-status").textContent = `Handoff failed: ${err.message}`;
      btn.disabled = false;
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
    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      sendPrompt($("chat-input").value);
    });

    try {
      const data = await apiJson("/api/state");
      applyState(data);
    } catch (err) {
      $("handoff-status").textContent = `Could not load store state: ${err.message}`;
    }
  }

  init();
})();
