/* Twiggy Genie web client: vanilla JS, no build step required. */
(function () {
  "use strict";

  const ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];
  const LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];

  const state = {
    token: null,
    sessionId: null,
    profile: null,
    cart: null,
    preview: null,
    awaitingApproval: false,
    awaitingHighValue: false,
    pendingHighValue: null,
    lastOrder: null,
    lastOrderId: null,
    streaming: false,
    actionBusy: false,
    turnSawOrder: false,
    currentTurn: null,
  };

  const $ = (id) => document.getElementById(id);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  async function parseResponse(response) {
    let payload = null;
    try {
      payload = await response.json();
    } catch (_err) {
      payload = null;
    }
    if (!response.ok) {
      const message = payload && (payload.message || payload.detail)
        ? String(payload.message || payload.detail)
        : "Request failed (HTTP " + response.status + ")";
      const error = new Error(message);
      error.status = response.status;
      error.code = payload && payload.code ? payload.code : "http_error";
      throw error;
    }
    return payload || {};
  }

  async function api(path, options) {
    const opts = Object.assign({ method: "GET", headers: {} }, options || {});
    opts.headers = Object.assign({}, opts.headers || {});
    if (state.token) opts.headers.Authorization = "Bearer " + state.token;
    if (opts.body !== undefined && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const response = await fetch(path, opts);
    return parseResponse(response);
  }

  function showError(message) {
    const banner = $("error-banner");
    if (!message) {
      banner.classList.add("hidden");
      banner.textContent = "";
      return;
    }
    banner.textContent = message;
    banner.classList.remove("hidden");
  }

  function setStatus(phase, text) {
    const bar = $("status-bar");
    bar.className = "status-bar " + (phase || "idle");
    bar.textContent = text || "Ready";
  }

  function updateProvider(provider, model, fallback, note) {
    const badge = $("provider-badge");
    let label = "Provider: " + (provider || "unknown");
    if (model) label += " / " + model;
    if (fallback) label += " (fallback)";
    badge.textContent = label;
    badge.title = note || "";
  }

  function scrollMessages() {
    const box = $("messages");
    box.scrollTop = box.scrollHeight;
  }

  function addUserMessage(text) {
    const box = $("messages");
    const msg = el("div", "message user");
    msg.appendChild(el("div", "message-role", "You"));
    msg.appendChild(el("div", "message-text", text));
    box.appendChild(msg);
    scrollMessages();
  }

  function addAssistantMessage(text) {
    const box = $("messages");
    const msg = el("div", "message assistant");
    msg.appendChild(el("div", "message-role", "Genie"));
    msg.appendChild(el("div", "message-text", text));
    box.appendChild(msg);
    scrollMessages();
    return msg;
  }

  function createAssistantTurn() {
    const box = $("messages");
    const msg = el("div", "message assistant");
    msg.appendChild(el("div", "message-role", "Genie"));
    const trace = el("div", "tool-trace");
    const statusLine = el("div", "tool-meta");
    const text = el("div", "message-text");
    msg.appendChild(trace);
    msg.appendChild(statusLine);
    msg.appendChild(text);
    box.appendChild(msg);
    scrollMessages();
    const turn = { el: msg, trace, statusLine, textEl: text, text: "", tools: new Map() };
    state.currentTurn = turn;
    return turn;
  }

  function ensureTurn() {
    if (state.currentTurn) return state.currentTurn;
    return createAssistantTurn();
  }

  function addToolStart(turn, data) {
    const item = el("div", "tool-event running");
    const title = el("div", "tool-title");
    title.appendChild(el("span", "tool-name", data.tool + " (" + (data.source || "mcp") + ")"));
    title.appendChild(el("span", "badge run", "running"));
    item.appendChild(title);
    if (data.arguments && Object.keys(data.arguments).length) {
      item.appendChild(el("div", "tool-args", JSON.stringify(data.arguments)));
    }
    turn.trace.appendChild(item);
    turn.tools.set(data.call_id, item);
    scrollMessages();
  }

  function addToolResult(turn, data) {
    let item = turn.tools.get(data.call_id);
    if (!item) {
      item = el("div", "tool-event");
      turn.trace.appendChild(item);
    }
    item.className = "tool-event " + (data.ok ? "success" : "failed");
    clear(item);
    const title = el("div", "tool-title");
    title.appendChild(el("span", "tool-name", data.tool + " (" + (data.source || "mcp") + ")"));
    title.appendChild(el("span", "badge " + (data.ok ? "ok" : "fail"), data.ok ? "success" : "failed"));
    item.appendChild(title);
    item.appendChild(el("div", "tool-meta", data.summary || ""));
    if (data.error && data.error.message) {
      item.appendChild(el("div", "tool-meta", data.error.code + ": " + data.error.message));
    }
    scrollMessages();
  }

  function renderProfileBar() {
    const bar = $("profile-bar");
    if (!bar) return;
    clear(bar);
    const p = state.profile;
    if (!p) return;
    bar.appendChild(el("span", "profile-chip", "Diet: " + p.diet));
    bar.appendChild(el("span", "profile-chip", "City: " + p.city));
    bar.appendChild(el("span", "profile-chip", "Allergens: " + (p.allergens && p.allergens.length ? p.allergens.join(", ") : "none")));
    bar.appendChild(el("span", "profile-chip", "Budget: " + (p.budget ? "₹" + p.budget : "not set")));
    updateProvider(p.provider, p.model, false, "");
  }

  function renderCart(cart) {
    const safeCart = cart || null;
    $("cart-empty").classList.toggle("hidden", !!(safeCart && safeCart.items && safeCart.items.length));
    const box = $("cart-items");
    clear(box);
    const items = safeCart && safeCart.items ? safeCart.items : [];
    const restaurant = safeCart && safeCart.restaurant ? safeCart.restaurant : null;
    $("cart-restaurant").textContent = restaurant
      ? restaurant.name
      : (safeCart && safeCart.restaurant_id ? safeCart.restaurant_id : "");
    items.forEach((item) => {
      const row = el("div", "cart-item");
      const info = el("div");
      info.appendChild(el("div", "cart-item-name", item.name));
      info.appendChild(el("div", "cart-item-sub", "₹" + item.unit_price + " each · line ₹" + item.line_total));
      row.appendChild(info);
      const controls = el("div", "cart-item-controls");
      const qty = el("input", "qty-input");
      qty.type = "number";
      qty.min = "1";
      qty.max = "99";
      qty.value = String(item.quantity);
      qty.setAttribute("aria-label", "Quantity for " + item.name);
      qty.addEventListener("change", () => {
        const value = parseInt(qty.value, 10);
        if (!Number.isFinite(value) || value < 1 || value > 99) {
          showError("Quantity must be between 1 and 99.");
          renderCart(state.cart);
          return;
        }
        mutateCart(item.id, value, false);
      });
      const remove = el("button", "button small danger", "Remove");
      remove.type = "button";
      remove.addEventListener("click", () => mutateCart(item.id, null, true));
      controls.appendChild(qty);
      controls.appendChild(remove);
      row.appendChild(controls);
      box.appendChild(row);
    });
    $("cart-total").textContent = "₹" + (safeCart && safeCart.total_amount ? safeCart.total_amount : "0.00");
    state.cart = safeCart;
  }

  function renderPreview(preview) {
    const box = $("preview-box");
    const badge = $("preview-state");
    clear(box);
    if (!preview) {
      box.className = "empty";
      box.textContent = "Ask Genie to preview your order after adding dishes.";
      badge.classList.add("hidden");
      return;
    }
    box.className = "";
    badge.classList.remove("hidden");
    badge.className = "badge wait";
    badge.textContent = "Preview ready";
    const restaurant = preview.restaurant ? preview.restaurant.name : preview.restaurant_id;
    box.appendChild(el("div", "approval-title", restaurant || "Your order"));
    const lines = el("div", "preview-lines");
    (preview.items || []).forEach((item) => {
      const line = el("div", "preview-line");
      line.appendChild(el("span", "", item.name + " × " + item.quantity));
      line.appendChild(el("span", "", "₹" + item.line_total));
      lines.appendChild(line);
    });
    box.appendChild(lines);
    const total = el("div", "preview-total");
    total.appendChild(el("span", "", "Total"));
    total.appendChild(el("span", "", "₹" + preview.total_amount + " " + (preview.currency || "INR")));
    box.appendChild(total);
    const meta = el("div", "preview-meta");
    meta.textContent = preview.eta_minutes != null
      ? "Estimated ETA: " + preview.eta_minutes + " minutes · Expires: " + preview.expires_at
      : "ETA unavailable without delivery coordinates · Expires: " + preview.expires_at;
    box.appendChild(meta);
  }

  function clearApproval() {
    const box = $("approval-box");
    clear(box);
    box.classList.add("hidden");
  }

  function renderApproval(kind, message) {
    const box = $("approval-box");
    clear(box);
    if (!kind) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    box.className = "approval-box" + (kind === "order" ? " final" : "");
    box.appendChild(el("div", "approval-title", kind === "high_value" ? "Explicit high-value approval needed" : "Waiting for your explicit approval"));
    box.appendChild(el("div", "small", message || ""));
    if (kind === "high_value" && state.pendingHighValue && state.pendingHighValue.dish) {
      const dish = state.pendingHighValue.dish;
      box.appendChild(el("div", "small", dish.name + " × " + state.pendingHighValue.quantity + " · estimated total ₹" + state.pendingHighValue.total_estimate));
    }
    const actions = el("div", "approval-actions");
    const button = el("button", "button primary", kind === "high_value" ? "Approve above ₹2,000" : "Approve and place order");
    button.type = "button";
    button.disabled = state.actionBusy;
    button.addEventListener("click", () => runApproval(kind));
    actions.appendChild(button);
    box.appendChild(actions);
  }

  function renderRecommendations(restaurants, dishes) {
    const rBox = $("restaurant-recs");
    clear(rBox);
    (restaurants || []).forEach((r) => {
      const card = el("div", "rec-card");
      card.appendChild(el("div", "rec-name", r.name));
      card.appendChild(el("div", "rec-sub", r.cuisine + " · " + r.city));
      card.appendChild(el("div", "rec-sub", "★ " + r.rating + " · band " + r.price_band + (r.is_open === false ? " · closed" : "")));
      rBox.appendChild(card);
    });
    const dBox = $("dish-recs");
    clear(dBox);
    (dishes || []).forEach((d) => {
      const row = el("div", "dish-row");
      const top = el("div", "dish-row-top");
      top.appendChild(el("span", "", d.name));
      top.appendChild(el("span", "", "₹" + d.price));
      row.appendChild(top);
      const tags = [d.veg_type, d.jain_friendly ? "jain" : null, "spice " + d.spice_level, "★ " + d.rating];
      row.appendChild(el("div", "dish-tags", tags.filter(Boolean).join(" · ")));
      if (d.allergens && d.allergens.length) {
        row.appendChild(el("div", "dish-tags", "Allergens: " + d.allergens.join(", ")));
      }
      dBox.appendChild(row);
    });
  }

  function renderOrder(order) {
    const box = $("order-box");
    clear(box);
    if (!order) {
      box.className = "empty";
      box.textContent = "No order placed yet.";
      return;
    }
    box.className = "";
    const card = el("div", "order-card");
    const status = order.lifecycle_status || order.status || "PLACED";
    card.appendChild(el("div", "approval-title", "Order " + status));
    card.appendChild(el("div", "order-id", order.id || order.order_id || ""));
    const totalValue = order.total_amount != null ? "₹" + order.total_amount : "";
    card.appendChild(el("div", "", "Total: " + totalValue + " " + (order.currency || "INR")));
    const items = order.items || [];
    if (items.length) {
      const lines = el("div", "preview-lines");
      items.forEach((item) => {
        const line = el("div", "preview-line");
        const name = item.name_snapshot || item.name || item.dish_id_snapshot || item.dish_id;
        line.appendChild(el("span", "", name + " × " + item.quantity));
        line.appendChild(el("span", "", "₹" + item.line_total));
        lines.appendChild(line);
      });
      card.appendChild(lines);
    }
    const events = order.lifecycle_events || [];
    const lifecycle = el("div", "lifecycle");
    const statuses = events.length ? events.map((e) => e.status) : [status];
    const currentIndex = LIFECYCLE.indexOf(statuses[statuses.length - 1]);
    LIFECYCLE.forEach((step, index) => {
      const chip = el("span", "life-step" + (index <= currentIndex && currentIndex >= 0 ? " done" : ""), step);
      lifecycle.appendChild(chip);
    });
    card.appendChild(lifecycle);
    const actions = el("div", "order-actions");
    const trackBtn = el("button", "button small", "Track order");
    trackBtn.type = "button";
    trackBtn.addEventListener("click", trackOrder);
    actions.appendChild(trackBtn);
    const nextStatus = nextLifecycleStatus(status);
    if (nextStatus) {
      const advanceBtn = el("button", "button small", "Simulate next: " + nextStatus);
      advanceBtn.type = "button";
      advanceBtn.addEventListener("click", () => advanceOrder(nextStatus));
      actions.appendChild(advanceBtn);
    }
    card.appendChild(actions);
    box.appendChild(card);
  }

  function nextLifecycleStatus(current) {
    const index = LIFECYCLE.indexOf(current);
    if (index < 0 || index >= LIFECYCLE.length - 1) return null;
    return LIFECYCLE[index + 1];
  }

  function setActionBusy(busy) {
    state.actionBusy = busy;
    const buttons = document.querySelectorAll("#approval-box button");
    buttons.forEach((btn) => { btn.disabled = busy; });
  }

  function applyEvent(eventType, data, turn) {
    const activeTurn = turn || ensureTurn();
    if (eventType === "status") {
      setStatus(data.phase, data.message || (data.phase === "thinking" ? "Thinking..." : "Processing..."));
      activeTurn.statusLine.textContent = data.message || "";
    } else if (eventType === "meta") {
      updateProvider(data.provider, data.model, data.fallback_used, data.provider_note);
      if (data.provider_note) activeTurn.statusLine.textContent = data.provider_note;
    } else if (eventType === "tool_start") {
      addToolStart(activeTurn, data);
      setStatus("processing", "Running tool: " + data.tool);
    } else if (eventType === "tool_result") {
      addToolResult(activeTurn, data);
      if (data.ok) setStatus("processing", "Tool finished: " + data.tool);
      else setStatus("error", "Tool failed: " + data.tool);
    } else if (eventType === "cart") {
      renderCart(data.cart);
    } else if (eventType === "recommendations") {
      renderRecommendations(data.restaurants, data.dishes);
    } else if (eventType === "preview") {
      state.preview = data.preview;
      renderPreview(state.preview);
    } else if (eventType === "preview_cleared") {
      state.preview = null;
      state.awaitingApproval = false;
      state.awaitingHighValue = false;
      state.pendingHighValue = null;
      renderPreview(null);
      clearApproval();
    } else if (eventType === "approval_required") {
      if (data.kind === "high_value") {
        state.awaitingHighValue = true;
        state.awaitingApproval = false;
        state.pendingHighValue = data.pending_high_value || state.pendingHighValue;
        if (data.preview) {
          state.preview = data.preview;
          renderPreview(state.preview);
        }
        renderApproval("high_value", data.message);
        setStatus("waiting", "Waiting for explicit high-value approval");
      } else {
        state.awaitingApproval = true;
        state.awaitingHighValue = false;
        state.pendingHighValue = null;
        if (data.preview) {
          state.preview = data.preview;
          renderPreview(state.preview);
        }
        renderApproval("order", data.message);
        setStatus("waiting", "Waiting for explicit order approval");
      }
    } else if (eventType === "order") {
      const order = data.order || {};
      state.lastOrder = order;
      state.lastOrderId = order.order_id || order.id || state.lastOrderId;
      state.preview = null;
      state.awaitingApproval = false;
      state.awaitingHighValue = false;
      state.pendingHighValue = null;
      state.turnSawOrder = true;
      renderPreview(null);
      clearApproval();
      renderOrder(order);
      setStatus("ok", "Order placed and confirmed by backend");
    } else if (eventType === "order_tracked") {
      const order = data.order || {};
      state.lastOrder = order;
      state.lastOrderId = order.id || state.lastOrderId;
      renderOrder(order);
    } else if (eventType === "order_cancelled") {
      const order = data.order || {};
      if (state.lastOrder && state.lastOrder.id === order.id) {
        state.lastOrder = Object.assign({}, state.lastOrder, order);
      }
    } else if (eventType === "assistant_delta") {
      activeTurn.text += data.text || "";
      activeTurn.textEl.textContent = activeTurn.text;
      scrollMessages();
    } else if (eventType === "error") {
      showError(data.message || "An error occurred.");
      setStatus("error", data.message || "Error");
      activeTurn.statusLine.textContent = data.message || "";
    } else if (eventType === "done") {
      if (data.pending_preview && !state.preview) {
        state.preview = data.pending_preview;
        renderPreview(state.preview);
      }
      if (data.pending_high_value) state.pendingHighValue = data.pending_high_value;
      state.awaitingApproval = !!data.awaiting_approval;
      state.awaitingHighValue = !!data.awaiting_high_value;
      if (data.last_order_id) state.lastOrderId = data.last_order_id;
      if (state.awaitingHighValue) {
        renderApproval("high_value", "Explicit high-value approval is required before the order can be placed.");
        setStatus("waiting", "Waiting for explicit high-value approval");
      } else if (state.awaitingApproval) {
        renderApproval("order", "Review the cart preview and explicitly approve the order.");
        setStatus("waiting", "Waiting for explicit order approval");
      } else if (!data.failed && !state.turnSawOrder) {
        setStatus("idle", "Ready");
      }
      if (data.provider_note) updateProvider(data.provider, data.model, data.fallback_used, data.provider_note);
      if (state.turnSawOrder) {
        state.turnSawOrder = false;
        refreshSessionState();
      }
    }
  }

  function parseSseBlock(block) {
    let eventType = "message";
    const dataLines = [];
    block.split("\n").forEach((line) => {
      if (line.startsWith("event:")) eventType = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    });
    if (!dataLines.length) return null;
    try {
      return { type: eventType, data: JSON.parse(dataLines.join("\n")) };
    } catch (_err) {
      return { type: eventType, data: { message: dataLines.join("\n") } };
    }
  }

  async function streamChat(message) {
    if (state.streaming || !state.sessionId) return;
    state.streaming = true;
    $("send-button").disabled = true;
    showError("");
    state.turnSawOrder = false;
    renderRecommendations([], []);
    addUserMessage(message);
    const turn = createAssistantTurn();
    setStatus("thinking", "Thinking...");
    const messageId = (crypto.randomUUID && crypto.randomUUID()) || String(Date.now()) + "-" + Math.random();
    try {
      const response = await fetch("/api/genie/sessions/" + state.sessionId + "/messages", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: "Bearer " + state.token,
        },
        body: JSON.stringify({ message: message, message_id: messageId }),
      });
      if (!response.ok) {
        const err = await parseResponse(response);
        throw new Error(err.message || "Could not send message");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        let boundary = buffer.indexOf("\n\n");
        while (boundary >= 0) {
          const block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const parsed = parseSseBlock(block);
          if (parsed) applyEvent(parsed.type, parsed.data, turn);
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (buffer.trim()) {
        const parsed = parseSseBlock(buffer);
        if (parsed) applyEvent(parsed.type, parsed.data, turn);
      }
    } catch (error) {
      showError(error.message || "The chat request failed.");
      setStatus("error", error.message || "Chat failed");
      turn.statusLine.textContent = "Request failed. You can try again.";
    } finally {
      state.streaming = false;
      $("send-button").disabled = false;
      state.currentTurn = null;
      if (!state.awaitingApproval && !state.awaitingHighValue && !state.lastOrder) setStatus("idle", "Ready");
    }
  }

  function appendActionMessage(message, events, turn) {
    events.forEach((event) => applyEvent(event.type, event.data || {}, turn));
    if (message) {
      const text = el("div", "message-text", message);
      turn.el.appendChild(text);
      scrollMessages();
    }
  }

  async function runApproval(kind) {
    if (state.actionBusy || !state.sessionId) return;
    setActionBusy(true);
    const actionId = (crypto.randomUUID && crypto.randomUUID()) || String(Date.now()) + "-" + Math.random();
    showError("");
    const turn = createAssistantTurn();
    setStatus("processing", kind === "high_value" ? "Recording high-value approval..." : "Placing order after explicit approval...");
    try {
      const response = await api("/api/genie/sessions/" + state.sessionId + "/approve", {
        method: "POST",
        body: { action_id: actionId, kind: kind },
      });
      appendActionMessage(response.message || "", response.events || [], turn);
      state.awaitingApproval = !!response.awaiting_approval;
      state.awaitingHighValue = !!response.awaiting_high_value;
      state.pendingHighValue = response.pending_high_value || null;
      state.preview = response.pending_preview || state.preview;
      if (response.last_order_id) state.lastOrderId = response.last_order_id;
      if (response.last_order) state.lastOrder = response.last_order;
      if (state.awaitingHighValue) {
        renderApproval("high_value", "Explicit high-value approval is required before the order can be placed.");
        setStatus("waiting", "Waiting for explicit high-value approval");
      } else if (state.awaitingApproval) {
        renderPreview(state.preview);
        renderApproval("order", "High-value amount approved. Now explicitly approve placing the order.");
        setStatus("waiting", "Waiting for explicit order approval");
      } else {
        renderPreview(state.preview);
        clearApproval();
        if (response.ok) setStatus("ok", "Approval processed by backend");
      }
      await refreshSessionState();
    } catch (error) {
      showError(error.message || "Approval request failed.");
      setStatus("error", error.message || "Approval failed");
      turn.statusLine.textContent = "Approval failed. No order success was shown.";
    } finally {
      setActionBusy(false);
      state.currentTurn = null;
      if (!state.awaitingApproval && !state.awaitingHighValue && !state.lastOrder) setStatus("idle", "Ready");
    }
  }

  async function mutateCart(itemId, quantity, remove) {
    if (state.actionBusy || !state.sessionId) return;
    state.actionBusy = true;
    showError("");
    const turn = createAssistantTurn();
    setStatus("processing", remove ? "Removing cart item..." : "Updating cart quantity...");
    try {
      let response;
      if (remove) {
        response = await api("/api/genie/sessions/" + state.sessionId + "/cart/items/" + encodeURIComponent(itemId), { method: "DELETE" });
      } else {
        response = await api("/api/genie/sessions/" + state.sessionId + "/cart/items/" + encodeURIComponent(itemId), {
          method: "PATCH",
          body: { quantity: quantity },
        });
      }
      appendActionMessage(response.message || "", response.events || [], turn);
      state.awaitingApproval = !!response.awaiting_approval;
      state.awaitingHighValue = !!response.awaiting_high_value;
      state.pendingHighValue = response.pending_high_value || null;
      state.preview = response.pending_preview || null;
      if (!state.preview) {
        renderPreview(null);
        clearApproval();
      }
      if (response.cart) renderCart(response.cart);
      if (!response.ok) {
        setStatus("error", "Cart update failed");
      } else {
        setStatus("idle", "Cart updated; preview invalidated");
        await refreshSessionState();
      }
    } catch (error) {
      showError(error.message || "Cart update failed.");
      setStatus("error", error.message || "Cart update failed");
      turn.statusLine.textContent = "Cart update failed.";
    } finally {
      state.actionBusy = false;
      state.currentTurn = null;
    }
  }

  async function trackOrder() {
    if (state.actionBusy || !state.sessionId || !state.lastOrderId) return;
    state.actionBusy = true;
    showError("");
    const turn = createAssistantTurn();
    setStatus("processing", "Tracking order...");
    try {
      const response = await api("/api/genie/sessions/" + state.sessionId + "/orders/" + encodeURIComponent(state.lastOrderId));
      appendActionMessage(response.message || "", response.events || [], turn);
      if (response.order) {
        state.lastOrder = response.order;
        renderOrder(response.order);
      }
      setStatus(response.ok ? "ok" : "error", response.ok ? "Order tracking updated" : "Tracking failed");
    } catch (error) {
      showError(error.message || "Could not track order.");
      setStatus("error", error.message || "Tracking failed");
    } finally {
      state.actionBusy = false;
      state.currentTurn = null;
    }
  }

  async function advanceOrder(status) {
    if (state.actionBusy || !state.sessionId || !state.lastOrderId) return;
    state.actionBusy = true;
    showError("");
    const turn = createAssistantTurn();
    setStatus("processing", "Simulating lifecycle status " + status + "...");
    try {
      const response = await api(
        "/api/genie/sessions/" + state.sessionId + "/orders/" + encodeURIComponent(state.lastOrderId) + "/advance",
        { method: "POST", body: { status: status } },
      );
      appendActionMessage(response.message || "", response.events || [], turn);
      if (response.order) {
        state.lastOrder = response.order;
        renderOrder(response.order);
      }
      setStatus(response.ok ? "ok" : "error", response.ok ? "Order status advanced" : "Advance failed");
    } catch (error) {
      showError(error.message || "Could not advance order.");
      setStatus("error", error.message || "Advance failed");
    } finally {
      state.actionBusy = false;
      state.currentTurn = null;
    }
  }

  async function refreshSessionState(renderMessages) {
    if (!state.sessionId || !state.token) return false;
    try {
      const snapshot = await api("/api/genie/sessions/" + state.sessionId);
      state.profile = Object.assign({}, state.profile || {}, {
        provider: snapshot.provider || (state.profile && state.profile.provider),
        model: snapshot.model || (state.profile && state.profile.model),
      });
      renderProfileBar();
      if (renderMessages) {
        const box = $("messages");
        clear(box);
        (snapshot.messages || []).forEach((m) => {
          if (m.role === "user") addUserMessage(m.content);
          else addAssistantMessage(m.content);
        });
      }
      if (snapshot.cart !== undefined) renderCart(snapshot.cart);
      if (snapshot.cart_error) showError(snapshot.cart_error.message || "Cart refresh failed.");
      state.preview = snapshot.pending_preview || null;
      state.awaitingApproval = !!snapshot.awaiting_approval;
      state.awaitingHighValue = !!snapshot.awaiting_high_value;
      state.pendingHighValue = snapshot.pending_high_value || null;
      state.lastOrderId = snapshot.last_order_id || state.lastOrderId;
      state.lastOrder = snapshot.last_order || state.lastOrder;
      renderPreview(state.preview);
      if (state.awaitingHighValue) {
        renderApproval("high_value", "This order is above ₹2,000. Explicit high-value approval is required first.");
        setStatus("waiting", "Waiting for explicit high-value approval");
      } else if (state.awaitingApproval) {
        renderApproval("order", "Review the preview and use the approval action to place the order.");
        setStatus("waiting", "Waiting for explicit order approval");
      } else {
        clearApproval();
      }
      if (state.lastOrder) renderOrder(state.lastOrder);
      if (snapshot.recommendations) {
        renderRecommendations(snapshot.recommendations.restaurants || [], snapshot.recommendations.dishes || []);
      }
      return true;
    } catch (error) {
      if (error.status === 404) {
        state.sessionId = null;
        sessionStorage.removeItem("twiggy_session_id");
        return false;
      }
      if (error.status === 401) {
        resetToSetup();
        return false;
      }
      showError(error.message || "Could not load the conversation.");
      return false;
    }
  }

  async function initWithToken(existingToken) {
    state.token = existingToken;
    sessionStorage.setItem("twiggy_token", existingToken);
    const profile = await api("/api/genie/profile");
    state.profile = profile;
    renderProfileBar();
    if (state.sessionId) {
      sessionStorage.setItem("twiggy_session_id", state.sessionId);
      const loaded = await refreshSessionState(true);
      if (loaded) return;
    }
    const created = await api("/api/genie/sessions", { method: "POST" });
    state.sessionId = created.session_id;
    sessionStorage.setItem("twiggy_session_id", state.sessionId);
    await refreshSessionState(true);
  }

  function showChatView() {
    $("setup-panel").classList.add("hidden");
    $("auth-panel").classList.add("hidden");
    $("chat-area").classList.remove("hidden");
    renderProfileBar();
    renderCart(state.cart);
    renderPreview(state.preview);
  }

  function resetToSetup() {
    sessionStorage.removeItem("twiggy_token");
    sessionStorage.removeItem("twiggy_session_id");
    state.token = null;
    state.sessionId = null;
    state.profile = null;
    state.cart = null;
    state.preview = null;
    state.lastOrder = null;
    state.lastOrderId = null;
    state.awaitingApproval = false;
    state.awaitingHighValue = false;
    state.pendingHighValue = null;
    clear($("messages"));
    renderCart(null);
    renderPreview(null);
    clearApproval();
    renderOrder(null);
    renderRecommendations([], []);
    showError("");
    $("chat-area").classList.add("hidden");
    $("setup-panel").classList.add("hidden");
    $("auth-panel").classList.remove("hidden");
    $("setup-error").textContent = "";
    $("auth-error").textContent = "";
    $("issued-token").textContent = "";
    $("issued-token-box").classList.add("hidden");
    setAuthMode("signup");
  }

  function setupAllergenBoxes(boxId) {
    const box = $(boxId);
    ALLERGENS.forEach((allergen) => {
      const label = el("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.name = "allergens";
      input.value = allergen;
      label.appendChild(input);
      label.appendChild(document.createTextNode(allergen));
      box.appendChild(label);
    });
  }

  let authMode = "signup";

  function setAuthMode(mode) {
    authMode = mode;
    const signup = mode === "signup";
    $("signup-profile-fields").classList.toggle("hidden", !signup);
    $("auth-submit").textContent = signup ? "Create account" : "Log in";
    $("auth-password").autocomplete = signup ? "new-password" : "current-password";
    $("auth-password").minLength = signup ? 8 : 1;
    $("mode-signup").className = signup ? "button primary" : "button ghost";
    $("mode-login").className = signup ? "button ghost" : "button primary";
    $("auth-error").textContent = "";
  }

  function showIssuedToken(token) {
    $("issued-token").textContent = token;
    $("issued-token-box").classList.remove("hidden");
  }

  async function handleAuthSubmit(event) {
    event.preventDefault();
    $("auth-error").textContent = "";
    const email = $("auth-email").value.trim();
    const password = $("auth-password").value;
    const body = { email: email, password: password };
    let path = "/api/auth/login";
    if (authMode === "signup") {
      const allergens = Array.from(
        document.querySelectorAll('#auth-allergen-boxes input:checked')
      ).map((i) => i.value);
      const budgetValue = $("auth-budget").value.trim();
      body.diet = $("auth-diet").value;
      body.city = $("auth-city").value;
      body.address = $("auth-address").value.trim();
      body.allergens = allergens;
      if (budgetValue) {
        const budget = parseInt(budgetValue, 10);
        if (!Number.isFinite(budget) || budget <= 0) {
          $("auth-error").textContent = "Budget must be a positive whole number.";
          return;
        }
        body.budget = budget;
      }
      path = "/api/auth/signup";
    }
    $("auth-submit").disabled = true;
    try {
      const result = await api(path, { method: "POST", body: body });
      await initWithToken(result.token);
      showIssuedToken(result.token);
      showChatView();
      setStatus("idle", "Ready");
      $("chat-input").focus();
    } catch (error) {
      $("auth-error").textContent = error.message || "Could not complete authentication.";
    } finally {
      $("auth-submit").disabled = false;
    }
  }

  async function handleSetupSubmit(event) {
    event.preventDefault();
    $("setup-error").textContent = "";
    const token = $("setup-token").value.trim();
    $("start-button").disabled = true;
    try {
      if (!token) {
        const allergens = Array.from(document.querySelectorAll('#allergen-boxes input:checked')).map((i) => i.value);
        const budgetValue = $("setup-budget").value.trim();
        const body = {
          diet: $("setup-diet").value,
          allergens: allergens,
          city: $("setup-city").value,
        };
        if (budgetValue) {
          const budget = parseInt(budgetValue, 10);
          if (!Number.isFinite(budget) || budget <= 0) throw new Error("Budget must be a positive whole number.");
          body.budget = budget;
        }
        const result = await api("/api/eval/token", { method: "POST", body: body });
        await initWithToken(result.token);
      } else {
        await initWithToken(token);
      }
      showChatView();
      setStatus("idle", "Ready");
      $("chat-input").focus();
    } catch (error) {
      $("setup-error").textContent = error.message || "Could not start a session.";
    } finally {
      $("start-button").disabled = false;
    }
  }

  function handleSseMessage(event) {
    // Placeholder retained for compatibility with older EventSource clients.
    void event;
  }

  async function init() {
    setupAllergenBoxes("allergen-boxes");
    setupAllergenBoxes("auth-allergen-boxes");
    setAuthMode("signup");
    $("setup-form").addEventListener("submit", handleSetupSubmit);
    $("auth-form").addEventListener("submit", handleAuthSubmit);
    $("mode-signup").addEventListener("click", () => setAuthMode("signup"));
    $("mode-login").addEventListener("click", () => setAuthMode("login"));
    $("show-eval").addEventListener("click", () => {
      $("auth-panel").classList.add("hidden");
      $("setup-panel").classList.remove("hidden");
      $("setup-error").textContent = "";
    });
    $("show-auth").addEventListener("click", () => {
      $("setup-panel").classList.add("hidden");
      $("auth-panel").classList.remove("hidden");
      $("auth-error").textContent = "";
    });
    $("copy-token-button").addEventListener("click", async () => {
      const token = $("issued-token").textContent;
      if (!token) return;
      try {
        await navigator.clipboard.writeText(token);
        $("copy-token-button").textContent = "Copied";
        setTimeout(() => { $("copy-token-button").textContent = "Copy token"; }, 1500);
      } catch (_error) {
        $("copy-token-button").textContent = "Select and copy";
      }
    });
    $("chat-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const input = $("chat-input");
      const message = input.value.trim();
      if (!message) return;
      input.value = "";
      streamChat(message);
    });
    $("reset-button").addEventListener("click", () => {
      resetToSetup();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    renderCart(null);
    renderPreview(null);
    renderOrder(null);
    renderRecommendations([], []);
    void handleSseMessage;

    const savedToken = sessionStorage.getItem("twiggy_token");
    const savedSession = sessionStorage.getItem("twiggy_session_id");
    if (savedToken) {
      state.sessionId = savedSession || null;
      try {
        await initWithToken(savedToken);
        showIssuedToken(savedToken);
        showChatView();
        setStatus("idle", "Ready");
      } catch (_error) {
        resetToSetup();
      }
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
