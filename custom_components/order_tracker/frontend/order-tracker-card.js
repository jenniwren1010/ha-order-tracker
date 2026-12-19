/**
 * Home Assistant Local Order Tracker Card
 * Zero-dependency ES module custom Lovelace card.
 */

const STATUS_META = {
  ordered: { label: "Ordered", color: "var(--primary-color, #03a9f4)" },
  dispatched: { label: "Dispatched", color: "var(--info-color, #0288d1)" },
  in_transit: { label: "In Transit", color: "var(--primary-color, #1976d2)" },
  out_for_delivery: { label: "Out for Delivery", color: "var(--warning-color, #f57c00)" },
  delayed: { label: "Delayed", color: "var(--error-color, #d32f2f)" },
  cancelled: { label: "Cancelled", color: "var(--secondary-text-color, #757575)" },
  delivered: { label: "Delivered", color: "var(--success-color, #2e7d32)" },
};

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function parseLocalDate(isoDate) {
  if (!isoDate || typeof isoDate !== "string") return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoDate.trim());
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]) - 1;
  const day = Number(match[3]);
  const dt = new Date(year, month, day);
  if (Number.isNaN(dt.getTime())) return null;
  return dt;
}

function getTodayLocal() {
  const now = new Date();
  return new Date(now.getFullYear(), now.getMonth(), now.getDate());
}

function formatDayMonth(dt) {
  return `${dt.getDate()} ${MONTHS[dt.getMonth()]}`;
}

function formatEta(order, referenceToday) {
  if (order.status === "delivered") {
    if (order.delivered_at) {
      const d = new Date(order.delivered_at);
      if (!Number.isNaN(d.getTime())) {
        return { text: `Delivered ${formatDayMonth(d)}`, isOverdue: false, isToday: false };
      }
    }
    return { text: "Delivered", isOverdue: false, isToday: false };
  }
  if (order.status === "cancelled") {
    return { text: "Cancelled", isOverdue: false, isToday: false };
  }

  const eta = parseLocalDate(order.expected_delivery_date);
  if (!eta) {
    if (order.status === "out_for_delivery") {
      return { text: "Today", isOverdue: false, isToday: true };
    }
    return { text: "ETA TBC", isOverdue: false, isToday: false };
  }

  const diffDays = Math.round((eta.getTime() - referenceToday.getTime()) / 86400000);
  if (diffDays === 0) {
    return { text: "Today", isOverdue: false, isToday: true };
  }
  if (diffDays === 1) {
    return { text: "Tomorrow", isOverdue: false, isToday: false };
  }
  if (diffDays < 0) {
    return { text: `Overdue (${formatDayMonth(eta)})`, isOverdue: true, isToday: false };
  }
  return { text: `${WEEKDAYS[eta.getDay()]} ${formatDayMonth(eta)}`, isOverdue: false, isToday: false };
}

function safeHref(url) {
  if (!url || typeof url !== "string") return "";
  const trimmed = url.trim();
  if (/^https?:\/\//i.test(trimmed)) {
    return trimmed;
  }
  return "";
}

class OrderTrackerCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._config = {
      title: "Orders",
      entity: "sensor.order_tracker_active",
      delivered_entity: "sensor.order_tracker_delivered_recent",
      arriving_entity: "sensor.order_tracker_arriving_today",
      compact: false,
    };
    this._activeTab = "active";
    this._showAddForm = false;
    this._isRefreshing = false;
    this._formDraft = {
      retailer: "",
      items_summary: "",
      status: "ordered",
      expected_delivery_date: "",
      carrier: "",
      tracking_url: "",
    };
    this._formError = "";
    this._lastRenderSignature = "";
  }

  static getConfigElement() {
    return document.createElement("order-tracker-card-editor");
  }

  static getStubConfig() {
    return {
      title: "Orders",
      entity: "sensor.order_tracker_active",
      compact: false,
    };
  }

  setConfig(config) {
    if (!config) {
      throw new Error("Invalid configuration");
    }
    this._config = {
      title: config.title || "Orders",
      entity: config.entity || "sensor.order_tracker_active",
      delivered_entity: config.delivered_entity || "sensor.order_tracker_delivered_recent",
      arriving_entity: config.arriving_entity || "sensor.order_tracker_arriving_today",
      compact: Boolean(config.compact),
    };
    this._lastRenderSignature = "";
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const signature = this._computeSignature();
    if (signature !== this._lastRenderSignature) {
      this._lastRenderSignature = signature;
      this._render();
    }
  }

  get hass() {
    return this._hass;
  }

  getCardSize() {
    const orders = this._getFilteredOrders();
    return Math.max(3, Math.min(8, 2 + orders.length));
  }

  _getEntityState(entityId) {
    if (!this._hass || !this._hass.states) return null;
    return this._hass.states[entityId] || null;
  }

  _getActiveOrders() {
    const st = this._getEntityState(this._config.entity);
    const list = st?.attributes?.orders;
    return Array.isArray(list) ? list : [];
  }

  _getDeliveredOrders() {
    const st = this._getEntityState(this._config.delivered_entity);
    const list = st?.attributes?.orders;
    return Array.isArray(list) ? list : [];
  }

  _getArrivingOrders() {
    const st = this._getEntityState(this._config.arriving_entity);
    if (Array.isArray(st?.attributes?.orders)) {
      return st.attributes.orders;
    }
    // Fallback filter over active orders if arriving entity isn't present
    const today = getTodayLocal();
    return this._getActiveOrders().filter((order) => {
      if (order.status === "cancelled") return false;
      if (order.status === "out_for_delivery") return true;
      const eta = parseLocalDate(order.expected_delivery_date);
      if (!eta) return false;
      const diffDays = Math.round((eta.getTime() - today.getTime()) / 86400000);
      return diffDays <= 2;
    });
  }

  _getArrivingSoonOrders() {
    const today = getTodayLocal();
    return this._getActiveOrders().filter((order) => {
      if (order.status === "cancelled") return false;
      if (order.status === "out_for_delivery") return true;
      const eta = parseLocalDate(order.expected_delivery_date);
      if (!eta) return false;
      const diffDays = Math.round((eta.getTime() - today.getTime()) / 86400000);
      return diffDays <= 2;
    });
  }

  _getFilteredOrders() {
    if (this._activeTab === "delivered") return this._getDeliveredOrders();
    if (this._activeTab === "arriving") return this._getArrivingSoonOrders();
    return this._getActiveOrders();
  }

  _computeSignature() {
    const activeSt = this._getEntityState(this._config.entity);
    const delivSt = this._getEntityState(this._config.delivered_entity);
    const arrSt = this._getEntityState(this._config.arriving_entity);
    return JSON.stringify({
      a: activeSt?.attributes || null,
      d: delivSt?.attributes || null,
      r: arrSt?.attributes || null,
      t: this._activeTab,
      f: this._showAddForm,
      c: this._config,
    });
  }

  async _callService(service, data = {}) {
    if (!this._hass || typeof this._hass.callService !== "function") return;
    await this._hass.callService("order_tracker", service, data);
  }

  async _handleRefresh() {
    this._isRefreshing = true;
    this._render();
    try {
      await this._callService("scan_now", {});
    } finally {
      setTimeout(() => {
        this._isRefreshing = false;
        this._render();
      }, 450);
    }
  }

  async _handleAddSubmit(event) {
    event.preventDefault();
    const form = event.target;
    const retailer = form.retailer.value.trim();
    const items_summary = form.items_summary.value.trim();
    if (!retailer || !items_summary) {
      this._formError = "Please enter both a retailer and item summary.";
      this._render();
      return;
    }

    const payload = {
      retailer,
      items_summary,
      status: form.status.value || "ordered",
    };
    const eta = form.expected_delivery_date.value.trim();
    const carrier = form.carrier.value.trim();
    const trackingUrl = form.tracking_url.value.trim();
    if (eta) payload.expected_delivery_date = eta;
    if (carrier) payload.carrier = carrier;
    if (trackingUrl) payload.tracking_url = trackingUrl;

    this._formError = "";
    await this._callService("add_order", payload);
    this._showAddForm = false;
    this._formDraft = {
      retailer: "",
      items_summary: "",
      status: "ordered",
      expected_delivery_date: "",
      carrier: "",
      tracking_url: "",
    };
    this._activeTab = payload.status === "delivered" ? "delivered" : "active";
    this._lastRenderSignature = "";
    this._render();
  }

  _bindEvents() {
    const root = this.shadowRoot;
    const refreshBtn = root.querySelector('[data-action="refresh"]');
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => this._handleRefresh());
    }

    const toggleAddBtn = root.querySelector('[data-action="toggle-add"]');
    if (toggleAddBtn) {
      toggleAddBtn.addEventListener("click", () => {
        this._showAddForm = !this._showAddForm;
        this._formError = "";
        this._lastRenderSignature = "";
        this._render();
        if (this._showAddForm) {
          const firstInput = root.querySelector('input[name="retailer"]');
          if (firstInput) firstInput.focus();
        }
      });
    }

    const cancelAddBtn = root.querySelector('[data-action="cancel-add"]');
    if (cancelAddBtn) {
      cancelAddBtn.addEventListener("click", () => {
        this._showAddForm = false;
        this._formError = "";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const addForm = root.querySelector("#add-order-form");
    if (addForm) {
      addForm.addEventListener("submit", (e) => this._handleAddSubmit(e));
      for (const input of addForm.querySelectorAll("input, select")) {
        input.addEventListener("input", (e) => {
          this._formDraft[e.target.name] = e.target.value;
        });
      }
    }

    for (const tabBtn of root.querySelectorAll("[data-tab]")) {
      tabBtn.addEventListener("click", () => {
        this._activeTab = tabBtn.getAttribute("data-tab") || "active";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    for (const btn of root.querySelectorAll('[data-action="mark-delivered"]')) {
      btn.addEventListener("click", async () => {
        const orderId = btn.getAttribute("data-order-id");
        if (orderId) {
          await this._callService("mark_delivered", { order_id: orderId });
        }
      });
    }

    for (const btn of root.querySelectorAll('[data-action="archive"]')) {
      btn.addEventListener("click", async () => {
        const orderId = btn.getAttribute("data-order-id");
        if (orderId) {
          await this._callService("archive_order", { order_id: orderId });
        }
      });
    }

    for (const btn of root.querySelectorAll('[data-action="track"]')) {
      btn.addEventListener("click", () => {
        const url = safeHref(btn.getAttribute("data-url"));
        if (url) {
          window.open(url, "_blank", "noopener,noreferrer");
        }
      });
    }
  }

  _renderOrderRow(order, today) {
    const meta = STATUS_META[order.status] || STATUS_META.ordered;
    const eta = formatEta(order, today);
    const trackUrl = safeHref(order.tracking_url);
    const secondaryParts = [];
    if (order.carrier) secondaryParts.push(order.carrier);
    if (order.order_number) secondaryParts.push(`#${order.order_number}`);
    if (order.delivery_window) secondaryParts.push(order.delivery_window);
    const secondaryText = secondaryParts.join(" · ");

    const isDelivered = order.status === "delivered";
    const etaClasses = [
      "eta-badge",
      eta.isOverdue ? "eta-overdue" : "",
      eta.isToday ? "eta-today" : "",
    ]
      .filter(Boolean)
      .join(" ");

    return `
      <li class="order-row ${this._config.compact ? "compact" : ""}" data-order-id="${escapeHtml(order.order_id)}">
        <div class="order-main">
          <div class="order-primary">
            <span class="retailer">${escapeHtml(order.retailer)}</span>
            <span class="items" title="${escapeHtml(order.items_summary)}">${escapeHtml(order.items_summary)}</span>
          </div>
          <div class="order-secondary">
            ${secondaryText ? `<span class="meta-text">${escapeHtml(secondaryText)}</span>` : ""}
          </div>
          <div class="order-badges">
            <span class="status-pill" style="--pill-color: ${meta.color};">${escapeHtml(meta.label)}</span>
            <span class="${etaClasses}">${escapeHtml(eta.text)}</span>
          </div>
        </div>
        <div class="order-actions">
          ${
            trackUrl
              ? `<button type="button" class="action-btn track-btn" data-action="track" data-url="${escapeHtml(trackUrl)}" aria-label="Track ${escapeHtml(order.retailer)} order">
                  <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path fill="currentColor" d="M14,3V5H17.59L7.76,14.83L9.17,16.24L19,6.41V10H21V3M19,19H5V5H12V3H5C3.89,3 3,3.9 3,5V19A2,2 0 0,0 5,21H19A2,2 0 0,0 21,19V12H19V19Z"/></svg>
                  <span>Track</span>
                </button>`
              : ""
          }
          ${
            isDelivered
              ? `<button type="button" class="icon-action" data-action="archive" data-order-id="${escapeHtml(order.order_id)}" aria-label="Archive ${escapeHtml(order.retailer)} order" title="Archive">
                  <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M3,3H21V7H3V3M4,8H20V21H4V8M9.5,11A0.5,0.5 0 0,0 9,11.5V13H15V11.5A0.5,0.5 0 0,0 14.5,11H9.5Z"/></svg>
                </button>`
              : `<button type="button" class="icon-action check-action" data-action="mark-delivered" data-order-id="${escapeHtml(order.order_id)}" aria-label="Mark ${escapeHtml(order.retailer)} order as delivered" title="Mark delivered">
                  <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M21,7L9,19L3.5,13.5L4.91,12.09L9,16.17L19.59,5.59L21,7Z"/></svg>
                </button>`
          }
        </div>
      </li>
    `;
  }

  _render() {
    const activeOrders = this._getActiveOrders();
    const arrivingToday = this._getArrivingOrders();
    const deliveredOrders = this._getDeliveredOrders();
    const arrivingSoon = this._getArrivingSoonOrders();
    const filteredOrders = this._getFilteredOrders();

    const activeState = this._getEntityState(this._config.entity);
    const lastError = activeState?.attributes?.last_error;
    const today = getTodayLocal();

    const inTransitCount = activeOrders.filter((o) =>
      ["dispatched", "in_transit", "out_for_delivery", "delayed"].includes(o.status)
    ).length;
    const orderedCount = activeOrders.filter((o) => o.status === "ordered").length;

    const emptyMessages = {
      active: "No active orders right now. You're all caught up.",
      arriving: "No parcels arriving in the next couple of days.",
      delivered: "No recently delivered orders to show.",
    };

    const statusOptions = Object.entries(STATUS_META)
      .map(
        ([key, meta]) =>
          `<option value="${key}" ${this._formDraft.status === key ? "selected" : ""}>${escapeHtml(meta.label)}</option>`
      )
      .join("");

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          font-family: var(--paper-font-body1_-_font-family, Roboto, system-ui, -apple-system, sans-serif);
          color: var(--primary-text-color, #212121);
        }
        ha-card {
          display: block;
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
          border-radius: var(--ha-card-border-radius, 12px);
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
          box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0, 0, 0, 0.06));
          padding: 16px;
          box-sizing: border-box;
          overflow: hidden;
        }
        .header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          flex-wrap: wrap;
          margin-bottom: 12px;
        }
        .title-group {
          display: flex;
          align-items: center;
          gap: 10px;
          flex-wrap: wrap;
          min-width: 0;
        }
        .card-title {
          margin: 0;
          font-size: 1.15rem;
          font-weight: 600;
          color: var(--primary-text-color, #212121);
        }
        .chips {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        .chip {
          font-size: 0.72rem;
          font-weight: 600;
          padding: 3px 8px;
          border-radius: 999px;
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.06));
          color: var(--secondary-text-color, #616161);
          white-space: nowrap;
        }
        .chip.today {
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 15%, transparent);
          color: var(--primary-color, #03a9f4);
        }
        .header-actions {
          display: flex;
          align-items: center;
          gap: 6px;
        }
        button {
          font-family: inherit;
          cursor: pointer;
          border: none;
          background: transparent;
          color: var(--primary-text-color, #212121);
          border-radius: 8px;
          transition: background-color 0.15s ease, color 0.15s ease, opacity 0.15s ease;
        }
        button:focus-visible,
        input:focus-visible,
        select:focus-visible {
          outline: 2px solid var(--primary-color, #03a9f4);
          outline-offset: 2px;
        }
        .hdr-btn {
          display: inline-flex;
          align-items: center;
          gap: 4px;
          padding: 6px 10px;
          font-size: 0.82rem;
          font-weight: 600;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.14));
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
        }
        .hdr-btn:hover {
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.06));
        }
        .hdr-btn.primary {
          background: var(--primary-color, #03a9f4);
          border-color: var(--primary-color, #03a9f4);
          color: #ffffff;
        }
        .hdr-btn.primary:hover {
          opacity: 0.92;
        }
        .icon-only {
          padding: 6px;
          min-width: 34px;
          min-height: 34px;
          justify-content: center;
        }
        .spin {
          animation: spin 0.8s linear infinite;
        }
        @keyframes spin {
          to { transform: rotate(360deg); }
        }
        .error-banner {
          display: flex;
          align-items: center;
          gap: 8px;
          padding: 8px 12px;
          margin-bottom: 12px;
          border-radius: 8px;
          font-size: 0.8rem;
          color: var(--error-color, #d32f2f);
          background: color-mix(in srgb, var(--error-color, #d32f2f) 12%, transparent);
          border: 1px solid color-mix(in srgb, var(--error-color, #d32f2f) 30%, transparent);
        }
        .add-form {
          display: grid;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          gap: 10px;
          padding: 12px;
          margin-bottom: 12px;
          border-radius: 10px;
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.04));
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
        }
        .field {
          display: flex;
          flex-direction: column;
          gap: 4px;
          min-width: 0;
        }
        .field.full {
          grid-column: 1 / -1;
        }
        .field label {
          font-size: 0.72rem;
          font-weight: 600;
          color: var(--secondary-text-color, #616161);
        }
        .field input,
        .field select {
          width: 100%;
          box-sizing: border-box;
          padding: 7px 9px;
          border-radius: 7px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.2));
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
          font-size: 0.85rem;
          font-family: inherit;
        }
        .form-error {
          grid-column: 1 / -1;
          font-size: 0.78rem;
          color: var(--error-color, #d32f2f);
        }
        .form-actions {
          grid-column: 1 / -1;
          display: flex;
          justify-content: flex-end;
          gap: 8px;
          margin-top: 2px;
        }
        .tabs {
          display: flex;
          gap: 4px;
          border-bottom: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
          margin-bottom: 8px;
          overflow-x: auto;
        }
        .tab-btn {
          padding: 8px 12px;
          font-size: 0.84rem;
          font-weight: 600;
          color: var(--secondary-text-color, #616161);
          border-bottom: 2px solid transparent;
          border-radius: 6px 6px 0 0;
          white-space: nowrap;
        }
        .tab-btn:hover {
          color: var(--primary-text-color, #212121);
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.04));
        }
        .tab-btn[aria-selected="true"] {
          color: var(--primary-color, #03a9f4);
          border-bottom-color: var(--primary-color, #03a9f4);
        }
        .order-list {
          list-style: none;
          margin: 0;
          padding: 0;
        }
        .order-row {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          padding: 12px 4px;
          border-bottom: 1px solid var(--divider-color, rgba(0, 0, 0, 0.1));
        }
        .order-row.compact {
          padding: 8px 4px;
        }
        .order-row:last-child {
          border-bottom: none;
        }
        .order-main {
          flex: 1 1 auto;
          min-width: 0;
          display: flex;
          flex-direction: column;
          gap: 4px;
        }
        .order-primary {
          display: flex;
          align-items: baseline;
          gap: 8px;
          min-width: 0;
        }
        .retailer {
          font-weight: 700;
          font-size: 0.94rem;
          white-space: nowrap;
          flex-shrink: 0;
          color: var(--primary-text-color, #212121);
        }
        .items {
          font-size: 0.88rem;
          color: var(--primary-text-color, #212121);
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
          min-width: 0;
        }
        .order-secondary {
          display: flex;
          align-items: center;
          gap: 6px;
          min-width: 0;
        }
        .meta-text {
          font-size: 0.78rem;
          color: var(--secondary-text-color, #616161);
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .order-badges {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
          margin-top: 2px;
        }
        .status-pill {
          display: inline-flex;
          align-items: center;
          font-size: 0.72rem;
          font-weight: 700;
          padding: 2px 8px;
          border-radius: 999px;
          color: var(--pill-color);
          background: color-mix(in srgb, var(--pill-color) 14%, transparent);
          border: 1px solid color-mix(in srgb, var(--pill-color) 32%, transparent);
          white-space: nowrap;
        }
        .eta-badge {
          font-size: 0.74rem;
          font-weight: 600;
          padding: 2px 8px;
          border-radius: 6px;
          color: var(--secondary-text-color, #616161);
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.06));
          white-space: nowrap;
        }
        .eta-badge.eta-today {
          color: var(--primary-color, #03a9f4);
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 14%, transparent);
        }
        .eta-badge.eta-overdue {
          color: var(--error-color, #d32f2f);
          background: color-mix(in srgb, var(--error-color, #d32f2f) 14%, transparent);
          font-weight: 700;
        }
        .order-actions {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-shrink: 0;
        }
        .action-btn {
          display: inline-flex;
          align-items: center;
          gap: 4px;
          padding: 6px 10px;
          font-size: 0.78rem;
          font-weight: 600;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.16));
          color: var(--primary-color, #03a9f4);
          background: var(--card-background-color, #ffffff);
          min-height: 34px;
        }
        .action-btn:hover {
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, transparent);
        }
        .icon-action {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          width: 34px;
          height: 34px;
          border-radius: 50%;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.16));
          color: var(--secondary-text-color, #616161);
        }
        .icon-action:hover {
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.08));
          color: var(--primary-text-color, #212121);
        }
        .icon-action.check-action:hover {
          color: var(--success-color, #2e7d32);
          border-color: var(--success-color, #2e7d32);
          background: color-mix(in srgb, var(--success-color, #2e7d32) 12%, transparent);
        }
        .empty-state {
          text-align: center;
          padding: 28px 16px;
          color: var(--secondary-text-color, #616161);
          font-size: 0.9rem;
        }
        @media (max-width: 520px) {
          ha-card {
            padding: 12px;
          }
          .add-form {
            grid-template-columns: 1fr;
          }
          .order-row {
            align-items: flex-start;
            flex-direction: column;
            gap: 8px;
          }
          .order-primary {
            flex-wrap: wrap;
            gap: 4px;
          }
          .items {
            white-space: normal;
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
          }
          .order-actions {
            width: 100%;
            justify-content: flex-end;
          }
        }
      </style>
      <ha-card>
        <div class="header">
          <div class="title-group">
            <h2 class="card-title">${escapeHtml(this._config.title)}</h2>
            <div class="chips" aria-label="Order summary">
              <span class="chip today">Today: ${arrivingToday.length}</span>
              <span class="chip">In Transit: ${inTransitCount}</span>
              <span class="chip">Ordered: ${orderedCount}</span>
            </div>
          </div>
          <div class="header-actions">
            <button type="button" class="hdr-btn icon-only" data-action="refresh" aria-label="Refresh orders" title="Refresh now">
              <svg class="${this._isRefreshing ? "spin" : ""}" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M17.65,6.35C16.2,4.9 14.21,4 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20C15.73,20 18.84,17.45 19.73,14H17.65C16.83,16.33 14.61,18 12,18A6,6 0 0,1 6,12A6,6 0 0,1 12,6C13.66,6 15.14,6.69 16.22,7.78L13,11H20V4L17.65,6.35Z"/></svg>
            </button>
            <button type="button" class="hdr-btn primary" data-action="toggle-add" aria-label="Add order manually" aria-expanded="${this._showAddForm ? "true" : "false"}">
              + Add
            </button>
          </div>
        </div>

        ${
          lastError
            ? `<div class="error-banner" role="alert">Sync issue: ${escapeHtml(lastError)}</div>`
            : ""
        }

        ${
          this._showAddForm
            ? `
          <form id="add-order-form" class="add-form" novalidate>
            <div class="field">
              <label for="ot-retailer">Retailer *</label>
              <input id="ot-retailer" name="retailer" type="text" placeholder="e.g. John Lewis" value="${escapeHtml(this._formDraft.retailer)}" required />
            </div>
            <div class="field">
              <label for="ot-items">Item summary *</label>
              <input id="ot-items" name="items_summary" type="text" placeholder="e.g. Toaster + 1 more" value="${escapeHtml(this._formDraft.items_summary)}" required />
            </div>
            <div class="field">
              <label for="ot-status">Status</label>
              <select id="ot-status" name="status">${statusOptions}</select>
            </div>
            <div class="field">
              <label for="ot-eta">Expected date</label>
              <input id="ot-eta" name="expected_delivery_date" type="date" value="${escapeHtml(this._formDraft.expected_delivery_date)}" />
            </div>
            <div class="field">
              <label for="ot-carrier">Carrier</label>
              <input id="ot-carrier" name="carrier" type="text" placeholder="e.g. DPD, Royal Mail" value="${escapeHtml(this._formDraft.carrier)}" />
            </div>
            <div class="field">
              <label for="ot-url">Tracking URL</label>
              <input id="ot-url" name="tracking_url" type="url" placeholder="https://..." value="${escapeHtml(this._formDraft.tracking_url)}" />
            </div>
            ${this._formError ? `<div class="form-error" role="alert">${escapeHtml(this._formError)}</div>` : ""}
            <div class="form-actions">
              <button type="button" class="hdr-btn" data-action="cancel-add">Cancel</button>
              <button type="submit" class="hdr-btn primary">Save Order</button>
            </div>
          </form>
        `
            : ""
        }

        <div class="tabs" role="tablist" aria-label="Order filter tabs">
          <button type="button" class="tab-btn" role="tab" data-tab="active" aria-selected="${this._activeTab === "active" ? "true" : "false"}">
            Active (${activeOrders.length})
          </button>
          <button type="button" class="tab-btn" role="tab" data-tab="arriving" aria-selected="${this._activeTab === "arriving" ? "true" : "false"}">
            Arriving Soon (${arrivingSoon.length})
          </button>
          <button type="button" class="tab-btn" role="tab" data-tab="delivered" aria-selected="${this._activeTab === "delivered" ? "true" : "false"}">
            Delivered (${deliveredOrders.length})
          </button>
        </div>

        ${
          filteredOrders.length
            ? `<ul class="order-list">${filteredOrders.map((o) => this._renderOrderRow(o, today)).join("")}</ul>`
            : `<div class="empty-state">${escapeHtml(emptyMessages[this._activeTab] || emptyMessages.active)}</div>`
        }
      </ha-card>
    `;

    this._bindEvents();
  }
}

class OrderTrackerCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
  }

  setConfig(config) {
    this._config = { ...(config || {}) };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
  }

  _emitChange() {
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: this._config },
        bubbles: true,
        composed: true,
      })
    );
  }

  _render() {
    const title = this._config.title ?? "Orders";
    const entity = this._config.entity ?? "sensor.order_tracker_active";
    const compact = Boolean(this._config.compact);

    this.shadowRoot.innerHTML = `
      <style>
        .editor {
          display: flex;
          flex-direction: column;
          gap: 12px;
          padding: 8px 0;
          font-family: inherit;
          color: var(--primary-text-color, #212121);
        }
        label {
          display: flex;
          flex-direction: column;
          gap: 4px;
          font-size: 0.85rem;
          font-weight: 600;
        }
        label.inline {
          flex-direction: row;
          align-items: center;
          gap: 8px;
          font-weight: 500;
        }
        input[type="text"] {
          padding: 8px 10px;
          border-radius: 6px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.2));
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
          font-size: 0.9rem;
        }
      </style>
      <div class="editor">
        <label>
          Card title
          <input type="text" data-field="title" value="${escapeHtml(title)}" />
        </label>
        <label>
          Active orders entity
          <input type="text" data-field="entity" value="${escapeHtml(entity)}" />
        </label>
        <label class="inline">
          <input type="checkbox" data-field="compact" ${compact ? "checked" : ""} />
          Compact mode
        </label>
      </div>
    `;

    for (const input of this.shadowRoot.querySelectorAll("input")) {
      input.addEventListener("change", (e) => {
        const field = e.target.getAttribute("data-field");
        if (field === "compact") {
          this._config = { ...this._config, compact: e.target.checked };
        } else {
          this._config = { ...this._config, [field]: e.target.value };
        }
        this._emitChange();
      });
    }
  }
}

if (!customElements.get("order-tracker-card")) {
  customElements.define("order-tracker-card", OrderTrackerCard);
}
if (!customElements.get("order-tracker-card-editor")) {
  customElements.define("order-tracker-card-editor", OrderTrackerCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "order-tracker-card")) {
  window.customCards.push({
    type: "order-tracker-card",
    name: "Order Tracker Card",
    description: "Displays active, arriving-today, overdue, and recently delivered UK shopping orders.",
    preview: true,
  });
}
