/**
 * Home Assistant Local Order Tracker Card (v1.3.1)
 * Zero-dependency ES module custom Lovelace cards:
 * - custom:order-tracker-card (full tracker: search, sort, filter, detail view, email history, nicknames, merge, dismiss, archived tab)
 * - custom:order-tracker-summary-card (next 3 upcoming arrivals + click-through native top-layer pop-up)
 */

const STATUS_META = {
  ordered: { label: "Ordered", color: "var(--primary-color, #03a9f4)", rank: 1 },
  dispatched: { label: "Dispatched", color: "var(--info-color, #0288d1)", rank: 2 },
  in_transit: { label: "In Transit", color: "var(--primary-color, #1976d2)", rank: 3 },
  out_for_delivery: { label: "Out for Delivery", color: "var(--warning-color, #f57c00)", rank: 4 },
  delayed: { label: "Delayed", color: "var(--error-color, #d32f2f)", rank: 0 },
  delivered: { label: "Delivered", color: "var(--success-color, #2e7d32)", rank: 5 },
  cancelled: { label: "Cancelled", color: "var(--secondary-text-color, #757575)", rank: 6 },
};

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const COURIER_RETAILERS = new Set([
  "royal mail",
  "evri",
  "hermes",
  "dpd",
  "yodel",
  "dhl",
  "ups",
  "fedex",
  "inpost",
  "amazon logistics",
]);

function isGenericItems(summary) {
  const low = String(summary || "").trim().toLowerCase();
  return !low || low === "order items" || low === "unknown item" || low === "parcel";
}

function isMysteryCourierOrder(order) {
  if (!order || order.archived) return false;
  if ((order.nickname || "").trim()) return false;
  if (!isGenericItems(order.items_summary)) return false;
  const retLow = String(order.retailer || "").trim().toLowerCase();
  return COURIER_RETAILERS.has(retLow);
}

function orderRefDateMs(order) {
  for (const field of ["expected_delivery_date", "last_email_date", "created_at", "updated_at"]) {
    const val = order?.[field];
    if (!val) continue;
    const d = field === "expected_delivery_date" ? parseLocalDate(val) : new Date(val);
    if (d && !Number.isNaN(d.getTime())) return d.getTime();
  }
  return null;
}

function findLikelyMatches(order, allOrders) {
  if (!order || order.archived) return [];
  const targetCarrier = String(order.carrier || (COURIER_RETAILERS.has(String(order.retailer || "").toLowerCase()) ? order.retailer : "")).trim().toLowerCase();
  const targetEta = parseLocalDate(order.expected_delivery_date);
  const targetRefMs = orderRefDateMs(order);
  const targetOrderNo = String(order.order_number || "").replace(/[\s#]+/g, "").toUpperCase();
  const targetTrack = String(order.tracking_number || "").replace(/[\s\-]+/g, "").toUpperCase();
  const snippetBlob = Array.isArray(order.email_history)
    ? order.email_history.map((e) => `${e?.subject || ""} ${e?.snippet || ""}`).join(" ").toUpperCase()
    : "";

  const scored = [];
  for (const cand of allOrders) {
    if (!cand || cand.archived || cand.order_id === order.order_id) continue;
    if (cand.status === "cancelled") continue;

    let score = 0;
    const reasons = [];

    const candOrderNo = String(cand.order_number || "").replace(/[\s#]+/g, "").toUpperCase();
    const candTrack = String(cand.tracking_number || "").replace(/[\s\-]+/g, "").toUpperCase();
    if (candOrderNo && candOrderNo.length >= 5 && (candOrderNo === targetOrderNo || snippetBlob.includes(candOrderNo))) {
      score += 50;
      reasons.push("Order # clue");
    }
    if (candTrack && candTrack.length >= 8 && (candTrack === targetTrack || snippetBlob.includes(candTrack))) {
      score += 50;
      reasons.push("Tracking # clue");
    }

    const candCarrier = String(cand.carrier || "").trim().toLowerCase();
    if (targetCarrier && candCarrier && targetCarrier === candCarrier) {
      score += 40;
      reasons.push(`Same carrier (${cand.carrier})`);
    }

    const candEta = parseLocalDate(cand.expected_delivery_date);
    if (targetEta && candEta) {
      const diff = Math.abs(Math.round((candEta.getTime() - targetEta.getTime()) / 86400000));
      if (diff === 0) {
        score += 35;
        reasons.push("Same due date");
      } else if (diff <= 2) {
        score += 25;
        reasons.push(`Due within ${diff}d`);
      }
    } else if (targetRefMs !== null) {
      const candRefMs = orderRefDateMs(cand);
      if (candRefMs !== null) {
        const diffDays = Math.round((targetRefMs - candRefMs) / 86400000);
        if (diffDays >= 0 && diffDays <= 7) {
          score += 20;
          reasons.push(diffDays === 0 ? "Same day" : `Ordered ${diffDays}d earlier`);
        }
      }
    }

    if (["dispatched", "in_transit", "ordered", "delayed"].includes(cand.status)) {
      score += 15;
      if (cand.status === "dispatched" || cand.status === "in_transit") {
        reasons.push(STATUS_META[cand.status]?.label || cand.status);
      }
    }

    if (!isGenericItems(cand.items_summary) || (cand.nickname || "").trim()) {
      score += 10;
    }

    // Prefer real shop names over another mystery courier row
    if (!COURIER_RETAILERS.has(String(cand.retailer || "").trim().toLowerCase())) {
      score += 10;
    }

    if (score >= 35) {
      scored.push({
        order: cand,
        score,
        reason: reasons.slice(0, 3).join(" · "),
      });
    }
  }

  scored.sort((a, b) => b.score - a.score);
  return scored.slice(0, 3);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function getDisplayTitle(order) {
  const nick = (order?.nickname || "").trim();
  if (nick) return nick;
  return order?.items_summary || "Order items";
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

function getDaysDiff(order, referenceToday) {
  const eta = parseLocalDate(order.expected_delivery_date);
  if (!eta) return null;
  return Math.round((eta.getTime() - referenceToday.getTime()) / 86400000);
}

function formatDayMonth(dt) {
  return `${dt.getDate()} ${MONTHS[dt.getMonth()]}`;
}

function formatDateTimeUk(isoString) {
  if (!isoString) return "";
  const dt = new Date(isoString);
  if (Number.isNaN(dt.getTime())) return String(isoString);
  const hh = String(dt.getHours()).padStart(2, "0");
  const mm = String(dt.getMinutes()).padStart(2, "0");
  return `${dt.getDate()} ${MONTHS[dt.getMonth()]} ${dt.getFullYear()}, ${hh}:${mm}`;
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
      archived_entity: "sensor.order_tracker_archived",
      compact: false,
    };
    this._activeTab = "active";
    this._searchQuery = "";
    this._filterStatus = "all";
    this._filterCompany = "all";
    this._filterDue = "all";
    this._sortBy = "eta_asc";
    this._showAddForm = false;
    this._isRefreshing = false;
    this._confirmingBulk = false;
    this._selectedOrderId = null;
    this._detailNicknameDraft = "";
    this._detailMergeTargetId = "";
    this._confirmingMerge = false;
    this._confirmingDismiss = false;
    this._dismissIgnoreSender = false;
    this._detailNotice = "";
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
      archived_entity: config.archived_entity || "sensor.order_tracker_archived",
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
    return Math.max(3, Math.min(9, 3 + orders.length));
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

  _getArchivedOrders() {
    const st = this._getEntityState(this._config.archived_entity);
    const list = st?.attributes?.orders;
    return Array.isArray(list) ? list : [];
  }

  _getAllNonArchivedOrders() {
    const seen = new Set();
    const combined = [];
    for (const order of [...this._getActiveOrders(), ...this._getDeliveredOrders()]) {
      if (!order || order.archived) continue;
      const key = order.order_id || `${order.retailer}-${order.order_number}-${order.items_summary}`;
      if (seen.has(key)) continue;
      seen.add(key);
      combined.push(order);
    }
    return combined;
  }

  _findOrderById(orderId) {
    if (!orderId) return null;
    for (const list of [this._getActiveOrders(), this._getDeliveredOrders(), this._getArchivedOrders()]) {
      const found = list.find((o) => o && o.order_id === orderId);
      if (found) return found;
    }
    return null;
  }

  _getArrivingOrders() {
    const st = this._getEntityState(this._config.arriving_entity);
    if (Array.isArray(st?.attributes?.orders)) {
      return st.attributes.orders;
    }
    const today = getTodayLocal();
    return this._getActiveOrders().filter((order) => {
      if (order.status === "cancelled") return false;
      if (order.status === "out_for_delivery") return true;
      const diffDays = getDaysDiff(order, today);
      return diffDays !== null && diffDays === 0;
    });
  }

  _getArrivingSoonOrders() {
    const today = getTodayLocal();
    return this._getActiveOrders().filter((order) => {
      if (order.status === "cancelled") return false;
      if (order.status === "out_for_delivery") return true;
      const diffDays = getDaysDiff(order, today);
      return diffDays !== null && diffDays <= 2;
    });
  }

  _getTabBaseOrders() {
    if (this._activeTab === "all") return this._getAllNonArchivedOrders();
    if (this._activeTab === "delivered") return this._getDeliveredOrders();
    if (this._activeTab === "arriving") return this._getArrivingSoonOrders();
    if (this._activeTab === "archived") return this._getArchivedOrders();
    return this._getActiveOrders();
  }

  _matchesSearch(order, queryLow) {
    if (!queryLow) return true;
    const hayParts = [
      order.retailer,
      order.nickname,
      order.items_summary,
      order.order_number,
      order.order_total,
      order.carrier,
      order.tracking_number,
      order.status,
    ];
    if (Array.isArray(order.email_history)) {
      for (const h of order.email_history) {
        if (!h) continue;
        hayParts.push(h.subject, h.sender, h.snippet);
      }
    }
    return hayParts.some((part) => part && String(part).toLowerCase().includes(queryLow));
  }

  _matchesFilters(order, today) {
    const queryLow = this._searchQuery.trim().toLowerCase();
    if (queryLow && !this._matchesSearch(order, queryLow)) {
      return false;
    }
    if (this._filterStatus !== "all" && order.status !== this._filterStatus) {
      return false;
    }
    if (this._filterCompany !== "all" && String(order.retailer || "") !== this._filterCompany) {
      return false;
    }
    if (this._filterDue !== "all") {
      const diffDays = getDaysDiff(order, today);
      const isDone = order.status === "delivered" || order.status === "cancelled";
      if (this._filterDue === "overdue") {
        if (isDone || diffDays === null || diffDays >= 0) return false;
      } else if (this._filterDue === "today") {
        if (isDone) return false;
        if (diffDays !== 0 && order.status !== "out_for_delivery") return false;
      } else if (this._filterDue === "next_3") {
        if (isDone || diffDays === null || diffDays < 0 || diffDays > 3) return false;
      } else if (this._filterDue === "this_week") {
        if (isDone || diffDays === null || diffDays < 0 || diffDays > 7) return false;
      } else if (this._filterDue === "tbc") {
        if (isDone || order.expected_delivery_date) return false;
      }
    }
    return true;
  }

  _sortOrders(list) {
    const copy = [...list];
    const cmpEtaAsc = (a, b) => {
      const da = a.expected_delivery_date || "";
      const db = b.expected_delivery_date || "";
      if (!da && !db) return (a.retailer || "").localeCompare(b.retailer || "");
      if (!da) return 1;
      if (!db) return -1;
      return da.localeCompare(db) || (a.retailer || "").localeCompare(b.retailer || "");
    };
    const cmpEtaDesc = (a, b) => {
      const da = a.expected_delivery_date || "";
      const db = b.expected_delivery_date || "";
      if (!da && !db) return (a.retailer || "").localeCompare(b.retailer || "");
      if (!da) return 1;
      if (!db) return -1;
      return db.localeCompare(da) || (a.retailer || "").localeCompare(b.retailer || "");
    };

    if (this._sortBy === "eta_desc") {
      copy.sort(cmpEtaDesc);
    } else if (this._sortBy === "company_asc") {
      copy.sort((a, b) => (a.retailer || "").localeCompare(b.retailer || "") || cmpEtaAsc(a, b));
    } else if (this._sortBy === "status") {
      copy.sort((a, b) => {
        const ra = STATUS_META[a.status]?.rank ?? 99;
        const rb = STATUS_META[b.status]?.rank ?? 99;
        return ra - rb || cmpEtaAsc(a, b);
      });
    } else if (this._sortBy === "updated_desc") {
      copy.sort((a, b) => {
        const ua = a.updated_at || a.last_email_date || a.delivered_at || a.created_at || "";
        const ub = b.updated_at || b.last_email_date || b.delivered_at || b.created_at || "";
        return ub.localeCompare(ua) || (a.retailer || "").localeCompare(b.retailer || "");
      });
    } else {
      copy.sort(cmpEtaAsc);
    }
    return copy;
  }

  _getFilteredOrders() {
    const today = getTodayLocal();
    const base = this._getTabBaseOrders();
    const filtered = base.filter((order) => this._matchesFilters(order, today));
    return this._sortOrders(filtered);
  }

  _getCompanyOptions() {
    const companies = new Set();
    const pool =
      this._activeTab === "archived"
        ? this._getArchivedOrders()
        : this._getAllNonArchivedOrders();
    for (const order of pool) {
      if (order.retailer) companies.add(String(order.retailer));
    }
    return Array.from(companies).sort((a, b) => a.localeCompare(b));
  }

  _hasActiveFilters() {
    return (
      Boolean(this._searchQuery.trim()) ||
      this._filterStatus !== "all" ||
      this._filterCompany !== "all" ||
      this._filterDue !== "all"
    );
  }

  _computeSignature() {
    const activeSt = this._getEntityState(this._config.entity);
    const delivSt = this._getEntityState(this._config.delivered_entity);
    const arrSt = this._getEntityState(this._config.arriving_entity);
    const archSt = this._getEntityState(this._config.archived_entity);
    return JSON.stringify({
      a: activeSt?.attributes || null,
      d: delivSt?.attributes || null,
      r: arrSt?.attributes || null,
      ar: archSt?.attributes || null,
      t: this._activeTab,
      q: this._searchQuery,
      fs: this._filterStatus,
      fc: this._filterCompany,
      fd: this._filterDue,
      sb: this._sortBy,
      cb: this._confirmingBulk,
      sel: this._selectedOrderId,
      cm: this._confirmingMerge,
      cd: this._confirmingDismiss,
      dis: this._dismissIgnoreSender,
      dn: this._detailNotice,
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

  _openOrderDetail(orderId) {
    const order = this._findOrderById(orderId);
    if (!order) return;
    this._selectedOrderId = orderId;
    this._detailNicknameDraft = order.nickname || "";
    this._detailMergeTargetId = "";
    this._confirmingMerge = false;
    this._confirmingDismiss = false;
    this._dismissIgnoreSender = false;
    this._detailNotice = "";
    this._lastRenderSignature = "";
    this._render();
  }

  _closeOrderDetail() {
    this._selectedOrderId = null;
    this._confirmingMerge = false;
    this._confirmingDismiss = false;
    this._detailNotice = "";
    this._lastRenderSignature = "";
    this._render();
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
        this._selectedOrderId = null;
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

    // Detail view bindings
    const backBtn = root.querySelector('[data-action="detail-back"]');
    if (backBtn) {
      backBtn.addEventListener("click", () => this._closeOrderDetail());
    }

    const nickForm = root.querySelector("#nickname-form");
    if (nickForm) {
      const nickInput = nickForm.querySelector('input[name="nickname"]');
      if (nickInput) {
        nickInput.addEventListener("input", (e) => {
          this._detailNicknameDraft = e.target.value;
        });
      }
      nickForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!this._selectedOrderId) return;
        await this._callService("update_order", {
          order_id: this._selectedOrderId,
          nickname: this._detailNicknameDraft.trim(),
        });
        this._detailNotice = this._detailNicknameDraft.trim() ? "Nickname saved." : "Nickname cleared.";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const mergeSelect = root.querySelector("#merge-target-select");
    if (mergeSelect) {
      mergeSelect.addEventListener("change", (e) => {
        this._detailMergeTargetId = e.target.value || "";
        this._confirmingMerge = false;
      });
    }

    const mergeStartBtn = root.querySelector('[data-action="merge-start"]');
    if (mergeStartBtn) {
      mergeStartBtn.addEventListener("click", () => {
        if (!this._detailMergeTargetId) {
          this._detailNotice = "Pick a target order first.";
          this._lastRenderSignature = "";
          this._render();
          return;
        }
        this._confirmingMerge = true;
        this._detailNotice = "";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const mergeCancelBtn = root.querySelector('[data-action="merge-cancel"]');
    if (mergeCancelBtn) {
      mergeCancelBtn.addEventListener("click", () => {
        this._confirmingMerge = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const mergeConfirmBtn = root.querySelector('[data-action="merge-confirm"]');
    if (mergeConfirmBtn) {
      mergeConfirmBtn.addEventListener("click", async () => {
        const srcId = this._selectedOrderId;
        const tgtId = this._detailMergeTargetId;
        if (!srcId || !tgtId || srcId === tgtId) return;
        await this._callService("merge_orders", {
          source_order_id: srcId,
          target_order_id: tgtId,
        });
        this._selectedOrderId = tgtId;
        const merged = this._findOrderById(tgtId);
        this._detailNicknameDraft = merged?.nickname || "";
        this._detailMergeTargetId = "";
        this._confirmingMerge = false;
        this._detailNotice = "Merged into this order.";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const dismissStartBtn = root.querySelector('[data-action="dismiss-start"]');
    if (dismissStartBtn) {
      dismissStartBtn.addEventListener("click", () => {
        this._confirmingDismiss = true;
        this._detailNotice = "";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const dismissCancelBtn = root.querySelector('[data-action="dismiss-cancel"]');
    if (dismissCancelBtn) {
      dismissCancelBtn.addEventListener("click", () => {
        this._confirmingDismiss = false;
        this._dismissIgnoreSender = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const dismissIgnoreChk = root.querySelector("#dismiss-ignore-sender");
    if (dismissIgnoreChk) {
      dismissIgnoreChk.addEventListener("change", (e) => {
        this._dismissIgnoreSender = Boolean(e.target.checked);
      });
    }

    const dismissConfirmBtn = root.querySelector('[data-action="dismiss-confirm"]');
    if (dismissConfirmBtn) {
      dismissConfirmBtn.addEventListener("click", async () => {
        const oid = this._selectedOrderId;
        if (!oid) return;
        await this._callService("dismiss_order", {
          order_id: oid,
          ignore_sender: this._dismissIgnoreSender,
        });
        this._closeOrderDetail();
      });
    }

    // Tabs & Search/Filter bindings
    for (const tabBtn of root.querySelectorAll("[data-tab]")) {
      tabBtn.addEventListener("click", () => {
        this._activeTab = tabBtn.getAttribute("data-tab") || "active";
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const searchInput = root.querySelector("#order-search");
    if (searchInput) {
      searchInput.addEventListener("input", (e) => {
        const pos = e.target.selectionStart;
        this._searchQuery = e.target.value;
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
        const nextInput = this.shadowRoot.querySelector("#order-search");
        if (nextInput) {
          nextInput.focus();
          if (typeof pos === "number") {
            nextInput.setSelectionRange(pos, pos);
          }
        }
      });
    }

    const clearSearchBtn = root.querySelector('[data-action="clear-search"]');
    if (clearSearchBtn) {
      clearSearchBtn.addEventListener("click", () => {
        this._searchQuery = "";
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const filterStatus = root.querySelector("#filter-status");
    if (filterStatus) {
      filterStatus.addEventListener("change", (e) => {
        this._filterStatus = e.target.value || "all";
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const filterCompany = root.querySelector("#filter-company");
    if (filterCompany) {
      filterCompany.addEventListener("change", (e) => {
        this._filterCompany = e.target.value || "all";
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const filterDue = root.querySelector("#filter-due");
    if (filterDue) {
      filterDue.addEventListener("change", (e) => {
        this._filterDue = e.target.value || "all";
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const sortBy = root.querySelector("#sort-by");
    if (sortBy) {
      sortBy.addEventListener("change", (e) => {
        this._sortBy = e.target.value || "eta_asc";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const clearFiltersBtn = root.querySelector('[data-action="clear-filters"]');
    if (clearFiltersBtn) {
      clearFiltersBtn.addEventListener("click", () => {
        this._searchQuery = "";
        this._filterStatus = "all";
        this._filterCompany = "all";
        this._filterDue = "all";
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const bulkStartBtn = root.querySelector('[data-action="bulk-start"]');
    if (bulkStartBtn) {
      bulkStartBtn.addEventListener("click", () => {
        this._confirmingBulk = true;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const bulkCancelBtn = root.querySelector('[data-action="bulk-cancel"]');
    if (bulkCancelBtn) {
      bulkCancelBtn.addEventListener("click", () => {
        this._confirmingBulk = false;
        this._lastRenderSignature = "";
        this._render();
      });
    }

    const bulkConfirmBtn = root.querySelector('[data-action="bulk-confirm"]');
    if (bulkConfirmBtn) {
      bulkConfirmBtn.addEventListener("click", async () => {
        const ids = this._getFilteredOrders().map((o) => o.order_id).filter(Boolean);
        this._confirmingBulk = false;
        if (ids.length) {
          await this._callService("confirm_and_archive_bulk", { order_ids: ids });
        }
        this._lastRenderSignature = "";
        this._render();
      });
    }

    for (const btn of root.querySelectorAll('[data-action="quick-merge"]')) {
      btn.addEventListener("click", async () => {
        const srcId = this._selectedOrderId;
        const tgtId = btn.getAttribute("data-target-id");
        if (!srcId || !tgtId || srcId === tgtId) return;
        await this._callService("merge_orders", {
          source_order_id: srcId,
          target_order_id: tgtId,
        });
        this._selectedOrderId = tgtId;
        const merged = this._findOrderById(tgtId);
        this._detailNicknameDraft = merged?.nickname || "";
        this._detailMergeTargetId = "";
        this._confirmingMerge = false;
        this._detailNotice = "Linked & merged into this order.";
        this._lastRenderSignature = "";
        this._render();
      });
    }

    for (const btn of root.querySelectorAll('[data-action="open-detail"]')) {
      btn.addEventListener("click", () => {
        const orderId = btn.getAttribute("data-order-id");
        if (orderId) this._openOrderDetail(orderId);
      });
    }

    for (const btn of root.querySelectorAll('[data-action="confirm-received"]')) {
      btn.addEventListener("click", async () => {
        const orderId = btn.getAttribute("data-order-id");
        if (orderId) {
          await this._callService("confirm_received", { order_id: orderId });
        }
      });
    }

    for (const btn of root.querySelectorAll('[data-action="archive"]')) {
      btn.addEventListener("click", async () => {
        const orderId = btn.getAttribute("data-order-id");
        if (orderId) {
          await this._callService("archive_order", { order_id: orderId });
          if (this._selectedOrderId === orderId) {
            this._closeOrderDetail();
          }
        }
      });
    }

    for (const btn of root.querySelectorAll('[data-action="unarchive"]')) {
      btn.addEventListener("click", async () => {
        const orderId = btn.getAttribute("data-order-id");
        if (orderId) {
          await this._callService("unarchive_order", { order_id: orderId });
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
    const displayTitle = getDisplayTitle(order);
    const hasNickname = Boolean((order.nickname || "").trim());
    const emailCount = Array.isArray(order.email_history) ? order.email_history.length : 0;

    const secondaryParts = [];
    if (order.carrier) secondaryParts.push(order.carrier);
    if (order.order_number) secondaryParts.push(`#${order.order_number}`);
    if (order.delivery_window) secondaryParts.push(order.delivery_window);
    const secondaryText = secondaryParts.join(" · ");

    const isArchived = order.archived === true;
    const isConfirmed = order.receipt_confirmed === true;
    const isCourierDeliveredUnconfirmed = order.status === "delivered" && !isConfirmed && !isArchived;
    const isMystery = isMysteryCourierOrder(order);
    const matchCount = isMystery ? findLikelyMatches(order, this._getAllNonArchivedOrders()).length : 0;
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
          <button type="button" class="row-title-btn" data-action="open-detail" data-order-id="${escapeHtml(order.order_id)}" aria-label="View details for ${escapeHtml(order.retailer)} ${escapeHtml(displayTitle)}">
            <span class="retailer">${escapeHtml(order.retailer)}</span>
            <span class="items ${hasNickname ? "is-nickname" : ""}" title="${escapeHtml(displayTitle)}">${escapeHtml(displayTitle)}</span>
          </button>
          <div class="order-secondary">
            ${secondaryText ? `<span class="meta-text">${escapeHtml(secondaryText)}</span>` : ""}
          </div>
          <div class="order-badges">
            <span class="status-pill" style="--pill-color: ${meta.color};">${escapeHtml(meta.label)}</span>
            <span class="${etaClasses}">${escapeHtml(eta.text)}</span>
            ${
              isMystery
                ? `<button type="button" class="mystery-badge" data-action="open-detail" data-order-id="${escapeHtml(order.order_id)}" title="Open details to inspect email clues or match with an order">${
                    matchCount > 0
                      ? `★ ${matchCount} possible match${matchCount === 1 ? "" : "es"}`
                      : "Mystery parcel · tap to match"
                  }</button>`
                : ""
            }
            ${
              isConfirmed && !isArchived
                ? `<span class="confirm-badge confirmed" aria-label="Receipt confirmed">✓ Confirmed</span>`
                : isCourierDeliveredUnconfirmed
                  ? `<span class="confirm-badge awaiting">Awaiting confirmation</span>`
                  : ""
            }
          </div>
        </div>
        <div class="order-actions">
          <button type="button" class="action-btn detail-btn" data-action="open-detail" data-order-id="${escapeHtml(order.order_id)}" aria-label="Details and email history for ${escapeHtml(order.retailer)}">
            <span>Details${emailCount > 0 ? ` (${emailCount})` : ""}</span>
          </button>
          ${
            trackUrl
              ? `<button type="button" class="action-btn track-btn" data-action="track" data-url="${escapeHtml(trackUrl)}" aria-label="Track ${escapeHtml(order.retailer)} order">
                  <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path fill="currentColor" d="M14,3V5H17.59L7.76,14.83L9.17,16.24L19,6.41V10H21V3M19,19H5V5H12V3H5C3.89,3 3,3.9 3,5V19A2,2 0 0,0 5,21H19A2,2 0 0,0 21,19V12H19V19Z"/></svg>
                  <span>Track</span>
                </button>`
              : ""
          }
          ${
            isArchived
              ? `<button type="button" class="action-btn archive-btn" data-action="unarchive" data-order-id="${escapeHtml(order.order_id)}" aria-label="Unarchive ${escapeHtml(order.retailer)} order">
                  <span>Unarchive</span>
                </button>`
              : isConfirmed
                ? `<button type="button" class="action-btn archive-btn" data-action="archive" data-order-id="${escapeHtml(order.order_id)}" aria-label="Archive ${escapeHtml(order.retailer)} order" title="Archive confirmed order">
                    <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M3,3H21V7H3V3M4,8H20V21H4V8M9.5,11A0.5,0.5 0 0,0 9,11.5V13H15V11.5A0.5,0.5 0 0,0 14.5,11H9.5Z"/></svg>
                    <span>Archive</span>
                  </button>`
                : `<button type="button" class="action-btn received-btn" role="checkbox" aria-checked="false" data-action="confirm-received" data-order-id="${escapeHtml(order.order_id)}" aria-label="Confirm ${escapeHtml(order.retailer)} order received" title="Tick when you have received this order">
                    <span class="checkbox-box" aria-hidden="true"></span>
                    <span>Received</span>
                  </button>`
          }
        </div>
      </li>
    `;
  }

  _renderDetailView(order, today) {
    const meta = STATUS_META[order.status] || STATUS_META.ordered;
    const eta = formatEta(order, today);
    const trackUrl = safeHref(order.tracking_url);
    const displayTitle = getDisplayTitle(order);
    const history = Array.isArray(order.email_history) ? [...order.email_history] : [];
    history.sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")));

    const allNonArchived = this._getAllNonArchivedOrders();
    const isMysteryOrGeneric = !order.archived && (isMysteryCourierOrder(order) || isGenericItems(order.items_summary));
    const likelyMatches = isMysteryOrGeneric ? findLikelyMatches(order, allNonArchived) : [];
    const likelyIds = new Set(likelyMatches.map((m) => m.order.order_id));

    const otherCandidates = allNonArchived
      .filter((o) => o && o.order_id && o.order_id !== order.order_id && !likelyIds.has(o.order_id))
      .sort((a, b) => (a.retailer || "").localeCompare(b.retailer || ""));

    const formatMergeOpt = (o, prefix = "") => {
      const label = `${prefix}${o.retailer} — ${getDisplayTitle(o)}${o.order_number ? ` (#${o.order_number})` : ""}`;
      const truncated = label.length > 74 ? `${label.slice(0, 71)}...` : label;
      return `<option value="${escapeHtml(o.order_id)}" ${this._detailMergeTargetId === o.order_id ? "selected" : ""}>${escapeHtml(truncated)}</option>`;
    };

    const mergeCandidatesCount = likelyMatches.length + otherCandidates.length;
    const mergeOptionsHtml = [
      likelyMatches.length
        ? `<optgroup label="★ Likely matches">${likelyMatches.map((m) => formatMergeOpt(m.order, "★ ")).join("")}</optgroup>`
        : "",
      otherCandidates.length
        ? `<optgroup label="${likelyMatches.length ? "All other orders" : "Orders"}">${otherCandidates.map((o) => formatMergeOpt(o)).join("")}</optgroup>`
        : "",
    ].join("");

    const likelyPanelHtml = likelyMatches.length
      ? `
        <div class="likely-panel">
          <div class="likely-title">★ Possible Matches — Could this be one of these?</div>
          <ul class="likely-list">
            ${likelyMatches
              .map(({ order: cand, reason }) => {
                const cMeta = STATUS_META[cand.status] || STATUS_META.ordered;
                const cEta = formatEta(cand, today);
                return `
                  <li class="likely-item">
                    <div class="likely-main">
                      <div class="likely-head">
                        <span class="retailer">${escapeHtml(cand.retailer)}</span>
                        <span class="items">${escapeHtml(getDisplayTitle(cand))}</span>
                      </div>
                      <div class="likely-meta">
                        <span class="status-pill" style="--pill-color: ${cMeta.color};">${escapeHtml(cMeta.label)}</span>
                        <span class="eta-badge">${escapeHtml(cEta.text)}</span>
                        ${reason ? `<span class="likely-reason">${escapeHtml(reason)}</span>` : ""}
                      </div>
                    </div>
                    <button type="button" class="hdr-btn primary quick-merge-btn" data-action="quick-merge" data-target-id="${escapeHtml(cand.order_id)}">Link &amp; Merge</button>
                  </li>
                `;
              })
              .join("")}
          </ul>
        </div>
      `
      : "";

    const historyHtml = history.length
      ? history
          .map((entry) => {
            const stMeta = entry.detected_status ? STATUS_META[entry.detected_status] : null;
            return `
              <div class="email-card">
                <div class="email-card-head">
                  <span class="email-date">${escapeHtml(formatDateTimeUk(entry.date))}</span>
                  <div class="email-tags">
                    ${stMeta ? `<span class="status-pill" style="--pill-color: ${stMeta.color};">${escapeHtml(stMeta.label)}</span>` : ""}
                    ${entry.order_total ? `<span class="total-pill">${escapeHtml(entry.order_total)}</span>` : ""}
                  </div>
                </div>
                <div class="email-subject">${escapeHtml(entry.subject || "(No subject)")}</div>
                <div class="email-sender">From: ${escapeHtml(entry.sender || "Unknown sender")}</div>
                ${
                  entry.snippet
                    ? `<pre class="email-snippet">${escapeHtml(entry.snippet)}</pre>`
                    : `<div class="email-empty-snippet">No text preview captured for this email.</div>`
                }
              </div>
            `;
          })
          .join("")
      : `<div class="detail-empty">No email history saved yet for this order. Run a scan with "Backfill email history" enabled to attach previews from your mailbox.</div>`;

    return `
      <div class="detail-view">
        <div class="detail-topbar">
          <button type="button" class="hdr-btn" data-action="detail-back" aria-label="Back to orders list">← Back to list</button>
          <div class="detail-top-actions">
            ${
              trackUrl
                ? `<button type="button" class="action-btn track-btn" data-action="track" data-url="${escapeHtml(trackUrl)}">Track</button>`
                : ""
            }
            ${
              order.archived
                ? `<button type="button" class="action-btn archive-btn" data-action="unarchive" data-order-id="${escapeHtml(order.order_id)}">Unarchive</button>`
                : order.receipt_confirmed
                  ? `<button type="button" class="action-btn archive-btn" data-action="archive" data-order-id="${escapeHtml(order.order_id)}">Archive</button>`
                  : `<button type="button" class="action-btn received-btn" role="checkbox" aria-checked="false" data-action="confirm-received" data-order-id="${escapeHtml(order.order_id)}"><span class="checkbox-box" aria-hidden="true"></span><span>Received</span></button>`
            }
          </div>
        </div>

        <div class="detail-summary">
          <div class="detail-heading">
            <span class="detail-retailer">${escapeHtml(order.retailer)}</span>
            <span class="detail-title">${escapeHtml(displayTitle)}</span>
          </div>
          <div class="order-badges">
            <span class="status-pill" style="--pill-color: ${meta.color};">${escapeHtml(meta.label)}</span>
            <span class="eta-badge ${eta.isOverdue ? "eta-overdue" : eta.isToday ? "eta-today" : ""}">${escapeHtml(eta.text)}</span>
            ${order.order_total ? `<span class="total-pill">Total: ${escapeHtml(order.order_total)}</span>` : ""}
            ${order.receipt_confirmed ? `<span class="confirm-badge confirmed">✓ Confirmed</span>` : ""}
            ${order.archived ? `<span class="chip">Archived</span>` : ""}
          </div>
          <div class="detail-meta-grid">
            <div><strong>Original item:</strong> ${escapeHtml(order.items_summary || "Order items")}</div>
            ${order.order_number ? `<div><strong>Order #:</strong> ${escapeHtml(order.order_number)}</div>` : ""}
            ${order.carrier ? `<div><strong>Carrier:</strong> ${escapeHtml(order.carrier)}</div>` : ""}
            ${order.tracking_number ? `<div><strong>Tracking #:</strong> ${escapeHtml(order.tracking_number)}</div>` : ""}
            ${order.delivery_window ? `<div><strong>Delivery slot:</strong> ${escapeHtml(order.delivery_window)}</div>` : ""}
            <div class="detail-id"><strong>Order ID:</strong> <code>${escapeHtml(order.order_id)}</code></div>
          </div>
        </div>

        ${this._detailNotice ? `<div class="detail-notice" role="status">${escapeHtml(this._detailNotice)}</div>` : ""}

        ${likelyPanelHtml}

        <div class="detail-section">
          <h3>Friendly Nickname</h3>
          <form id="nickname-form" class="inline-row">
            <input type="text" name="nickname" placeholder="e.g. Mum's birthday gift (leave blank to use item name)" value="${escapeHtml(this._detailNicknameDraft)}" aria-label="Friendly nickname" />
            <button type="submit" class="hdr-btn primary">Save</button>
          </form>
        </div>

        ${
          !order.archived && mergeCandidatesCount > 0
            ? `
          <div class="detail-section">
            <h3>Merge into Another Order</h3>
            <div class="inline-row">
              <select id="merge-target-select" aria-label="Choose target order to merge into">
                <option value="">Choose an existing order…</option>
                ${mergeOptionsHtml}
              </select>
              ${
                this._confirmingMerge
                  ? `<button type="button" class="hdr-btn" data-action="merge-cancel">Cancel</button>
                     <button type="button" class="hdr-btn primary" data-action="merge-confirm">Confirm Merge</button>`
                  : `<button type="button" class="hdr-btn" data-action="merge-start">Merge</button>`
              }
            </div>
          </div>
        `
            : ""
        }

        <div class="detail-section danger-section">
          <h3>Not an Order?</h3>
          ${
            this._confirmingDismiss
              ? `
            <div class="dismiss-confirm-box">
              <label class="inline-check">
                <input type="checkbox" id="dismiss-ignore-sender" ${this._dismissIgnoreSender ? "checked" : ""} />
                Also ignore future emails from this sender
              </label>
              <div class="inline-row">
                <button type="button" class="hdr-btn" data-action="dismiss-cancel">Cancel</button>
                <button type="button" class="hdr-btn danger-btn" data-action="dismiss-confirm">Yes, dismiss permanently</button>
              </div>
            </div>
          `
              : `<button type="button" class="hdr-btn danger-outline" data-action="dismiss-start">Dismiss as "Not an order"</button>`
          }
        </div>

        <div class="detail-section">
          <h3>Email History (${history.length})</h3>
          <div class="email-history-list">${historyHtml}</div>
        </div>
      </div>
    `;
  }

  _render() {
    const allOrders = this._getAllNonArchivedOrders();
    const activeOrders = this._getActiveOrders();
    const arrivingToday = this._getArrivingOrders();
    const deliveredOrders = this._getDeliveredOrders();
    const archivedOrders = this._getArchivedOrders();
    const arrivingSoon = this._getArrivingSoonOrders();
    const filteredOrders = this._getFilteredOrders();
    const companyOptions = this._getCompanyOptions();

    const activeState = this._getEntityState(this._config.entity);
    const lastError = activeState?.attributes?.last_error;
    const today = getTodayLocal();

    const inTransitCount = activeOrders.filter((o) =>
      ["dispatched", "in_transit", "out_for_delivery", "delayed"].includes(o.status)
    ).length;
    const orderedCount = activeOrders.filter((o) => o.status === "ordered").length;
    const unconfirmedDeliveredCount = deliveredOrders.filter((o) => o.receipt_confirmed !== true).length;

    const selectedOrder = this._selectedOrderId ? this._findOrderById(this._selectedOrderId) : null;
    if (this._selectedOrderId && !selectedOrder) {
      this._selectedOrderId = null;
    }

    const hasFilters = this._hasActiveFilters();
    const emptyMessages = {
      all: "No orders to show right now.",
      active: "No active orders right now. You're all caught up.",
      arriving: "No parcels arriving in the next couple of days.",
      delivered: "No recently delivered orders to show.",
      archived: "No archived orders yet.",
    };
    const emptyText = hasFilters
      ? "No orders match your current search or filters."
      : emptyMessages[this._activeTab] || emptyMessages.active;

    const statusOptions = Object.entries(STATUS_META)
      .map(
        ([key, meta]) =>
          `<option value="${key}" ${this._formDraft.status === key ? "selected" : ""}>${escapeHtml(meta.label)}</option>`
      )
      .join("");

    const filterStatusOptions = Object.entries(STATUS_META)
      .map(
        ([key, meta]) =>
          `<option value="${key}" ${this._filterStatus === key ? "selected" : ""}>${escapeHtml(meta.label)}</option>`
      )
      .join("");

    if (this._filterCompany !== "all" && !companyOptions.includes(this._filterCompany)) {
      this._filterCompany = "all";
    }

    const companyOptionHtml = companyOptions
      .map(
        (company) =>
          `<option value="${escapeHtml(company)}" ${this._filterCompany === company ? "selected" : ""}>${escapeHtml(company)}</option>`
      )
      .join("");

    const showBulkArchive = this._activeTab !== "archived" && filteredOrders.length > 0;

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
        .chip.awaiting {
          background: color-mix(in srgb, var(--warning-color, #f57c00) 15%, transparent);
          color: var(--warning-color, #f57c00);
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
          transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease, opacity 0.15s ease;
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
          white-space: nowrap;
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
        .hdr-btn.danger-outline {
          color: var(--error-color, #d32f2f);
          border-color: color-mix(in srgb, var(--error-color, #d32f2f) 40%, transparent);
        }
        .hdr-btn.danger-outline:hover {
          background: color-mix(in srgb, var(--error-color, #d32f2f) 10%, transparent);
        }
        .hdr-btn.danger-btn {
          background: var(--error-color, #d32f2f);
          border-color: var(--error-color, #d32f2f);
          color: #ffffff;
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
          margin-bottom: 10px;
          overflow-x: auto;
        }
        .tab-btn {
          padding: 8px 11px;
          font-size: 0.82rem;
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
        .search-bar {
          display: flex;
          align-items: center;
          gap: 6px;
          margin-bottom: 8px;
          padding: 6px 10px;
          border-radius: 9px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.16));
          background: var(--card-background-color, #ffffff);
        }
        .search-bar input {
          flex: 1 1 auto;
          min-width: 0;
          border: none;
          background: transparent;
          color: var(--primary-text-color, #212121);
          font-size: 0.86rem;
          font-family: inherit;
          outline: none;
        }
        .search-clear {
          font-size: 0.8rem;
          padding: 2px 6px;
          color: var(--secondary-text-color, #616161);
        }
        .controls-bar {
          display: grid;
          grid-template-columns: repeat(4, minmax(0, 1fr));
          gap: 8px;
          align-items: end;
          margin-bottom: 10px;
          padding: 10px;
          border-radius: 10px;
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.04));
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.08));
        }
        .control-group {
          display: flex;
          flex-direction: column;
          gap: 3px;
          min-width: 0;
        }
        .control-group label {
          font-size: 0.68rem;
          font-weight: 700;
          text-transform: uppercase;
          letter-spacing: 0.03em;
          color: var(--secondary-text-color, #616161);
        }
        .control-group select {
          width: 100%;
          box-sizing: border-box;
          padding: 6px 8px;
          border-radius: 7px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.18));
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
          font-size: 0.8rem;
          font-family: inherit;
        }
        .controls-footer {
          grid-column: 1 / -1;
          display: flex;
          align-items: center;
          justify-content: space-between;
          flex-wrap: wrap;
          gap: 8px;
          font-size: 0.76rem;
          color: var(--secondary-text-color, #616161);
        }
        .footer-right {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        .bulk-btn {
          font-size: 0.74rem;
          font-weight: 600;
          padding: 4px 8px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.16));
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
        }
        .bulk-btn:hover {
          border-color: var(--success-color, #2e7d32);
          color: var(--success-color, #2e7d32);
        }
        .bulk-btn.confirm-danger {
          background: var(--success-color, #2e7d32);
          border-color: var(--success-color, #2e7d32);
          color: #ffffff;
        }
        .clear-link {
          font-size: 0.76rem;
          font-weight: 600;
          color: var(--primary-color, #03a9f4);
          padding: 2px 6px;
        }
        .clear-link:hover {
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, transparent);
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
        .row-title-btn {
          display: flex;
          align-items: baseline;
          gap: 8px;
          min-width: 0;
          max-width: 100%;
          padding: 0;
          text-align: left;
          border-radius: 4px;
        }
        .row-title-btn:hover .retailer,
        .row-title-btn:hover .items {
          color: var(--primary-color, #03a9f4);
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
        .items.is-nickname {
          font-weight: 600;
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
          gap: 6px;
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
        .total-pill {
          font-size: 0.72rem;
          font-weight: 700;
          padding: 2px 8px;
          border-radius: 6px;
          color: var(--primary-text-color, #212121);
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.08));
          white-space: nowrap;
        }
        .confirm-badge {
          font-size: 0.7rem;
          font-weight: 700;
          padding: 2px 8px;
          border-radius: 999px;
          white-space: nowrap;
        }
        .confirm-badge.awaiting {
          color: var(--warning-color, #f57c00);
          background: color-mix(in srgb, var(--warning-color, #f57c00) 15%, transparent);
          border: 1px solid color-mix(in srgb, var(--warning-color, #f57c00) 35%, transparent);
        }
        .confirm-badge.confirmed {
          color: var(--success-color, #2e7d32);
          background: color-mix(in srgb, var(--success-color, #2e7d32) 14%, transparent);
          border: 1px solid color-mix(in srgb, var(--success-color, #2e7d32) 32%, transparent);
        }
        .order-actions {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-shrink: 0;
          flex-wrap: wrap;
        }
        .action-btn {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          padding: 6px 9px;
          font-size: 0.76rem;
          font-weight: 600;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.16));
          color: var(--primary-text-color, #212121);
          background: var(--card-background-color, #ffffff);
          min-height: 32px;
          white-space: nowrap;
        }
        .detail-btn:hover {
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.06));
        }
        .track-btn {
          color: var(--primary-color, #03a9f4);
        }
        .track-btn:hover {
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, transparent);
        }
        .received-btn:hover {
          color: var(--success-color, #2e7d32);
          border-color: var(--success-color, #2e7d32);
          background: color-mix(in srgb, var(--success-color, #2e7d32) 10%, transparent);
        }
        .checkbox-box {
          display: inline-block;
          width: 14px;
          height: 14px;
          border-radius: 3px;
          border: 2px solid currentColor;
          box-sizing: border-box;
          flex-shrink: 0;
        }
        .archive-btn {
          color: var(--secondary-text-color, #616161);
        }
        .archive-btn:hover {
          color: var(--primary-text-color, #212121);
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.08));
        }
        .empty-state {
          text-align: center;
          padding: 28px 16px;
          color: var(--secondary-text-color, #616161);
          font-size: 0.9rem;
        }

        /* Detail Panel */
        .detail-view {
          display: flex;
          flex-direction: column;
          gap: 14px;
        }
        .detail-topbar {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          flex-wrap: wrap;
        }
        .detail-top-actions {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        .detail-summary {
          padding: 12px;
          border-radius: 10px;
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.04));
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.1));
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .detail-heading {
          display: flex;
          flex-direction: column;
          gap: 2px;
        }
        .detail-retailer {
          font-size: 0.82rem;
          font-weight: 700;
          text-transform: uppercase;
          letter-spacing: 0.03em;
          color: var(--secondary-text-color, #616161);
        }
        .detail-title {
          font-size: 1.08rem;
          font-weight: 700;
          color: var(--primary-text-color, #212121);
          word-break: break-word;
        }
        .detail-meta-grid {
          display: grid;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          gap: 6px 12px;
          font-size: 0.82rem;
          color: var(--secondary-text-color, #616161);
        }
        .detail-meta-grid strong {
          color: var(--primary-text-color, #212121);
        }
        .detail-id {
          grid-column: 1 / -1;
          font-size: 0.75rem;
          word-break: break-all;
        }
        .detail-notice {
          padding: 8px 12px;
          border-radius: 8px;
          font-size: 0.82rem;
          font-weight: 600;
          color: var(--primary-color, #03a9f4);
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 12%, transparent);
        }
        .mystery-badge {
          font-size: 0.7rem;
          font-weight: 700;
          padding: 2px 8px;
          border-radius: 999px;
          color: var(--warning-color, #f57c00);
          background: color-mix(in srgb, var(--warning-color, #f57c00) 14%, transparent);
          border: 1px dashed color-mix(in srgb, var(--warning-color, #f57c00) 55%, transparent);
          white-space: nowrap;
        }
        .mystery-badge:hover {
          background: color-mix(in srgb, var(--warning-color, #f57c00) 24%, transparent);
        }
        .likely-panel {
          padding: 12px;
          border-radius: 10px;
          border: 1px solid color-mix(in srgb, var(--warning-color, #f57c00) 45%, transparent);
          background: color-mix(in srgb, var(--warning-color, #f57c00) 8%, transparent);
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .likely-title {
          font-size: 0.84rem;
          font-weight: 700;
          color: var(--warning-color, #e65100);
        }
        .likely-list {
          list-style: none;
          margin: 0;
          padding: 0;
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .likely-item {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
          padding: 8px 10px;
          border-radius: 8px;
          background: var(--card-background-color, #ffffff);
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
          flex-wrap: wrap;
        }
        .likely-main {
          flex: 1 1 200px;
          min-width: 0;
          display: flex;
          flex-direction: column;
          gap: 4px;
        }
        .likely-head {
          display: flex;
          align-items: baseline;
          gap: 6px;
          min-width: 0;
          flex-wrap: wrap;
        }
        .likely-meta {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        .likely-reason {
          font-size: 0.72rem;
          color: var(--secondary-text-color, #616161);
        }
        .quick-merge-btn {
          font-size: 0.76rem;
          padding: 6px 10px;
        }
        .detail-section {
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .detail-section h3 {
          margin: 0;
          font-size: 0.82rem;
          font-weight: 700;
          text-transform: uppercase;
          letter-spacing: 0.03em;
          color: var(--secondary-text-color, #616161);
        }
        .inline-row {
          display: flex;
          gap: 8px;
          align-items: center;
          flex-wrap: wrap;
        }
        .inline-row input,
        .inline-row select {
          flex: 1 1 200px;
          min-width: 0;
          padding: 7px 10px;
          border-radius: 7px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.2));
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
          font-size: 0.85rem;
          font-family: inherit;
        }
        .dismiss-confirm-box {
          display: flex;
          flex-direction: column;
          gap: 8px;
          padding: 10px;
          border-radius: 8px;
          border: 1px solid color-mix(in srgb, var(--error-color, #d32f2f) 35%, transparent);
          background: color-mix(in srgb, var(--error-color, #d32f2f) 7%, transparent);
        }
        .inline-check {
          display: inline-flex;
          align-items: center;
          gap: 8px;
          font-size: 0.84rem;
          cursor: pointer;
        }
        .email-history-list {
          display: flex;
          flex-direction: column;
          gap: 10px;
        }
        .email-card {
          padding: 10px 12px;
          border-radius: 9px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.14));
          background: var(--card-background-color, #ffffff);
          display: flex;
          flex-direction: column;
          gap: 4px;
        }
        .email-card-head {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          flex-wrap: wrap;
        }
        .email-date {
          font-size: 0.74rem;
          font-weight: 600;
          color: var(--secondary-text-color, #616161);
        }
        .email-tags {
          display: flex;
          gap: 6px;
          align-items: center;
          flex-wrap: wrap;
        }
        .email-subject {
          font-size: 0.88rem;
          font-weight: 700;
          color: var(--primary-text-color, #212121);
          word-break: break-word;
        }
        .email-sender {
          font-size: 0.76rem;
          color: var(--secondary-text-color, #616161);
          word-break: break-word;
        }
        .email-snippet {
          margin: 6px 0 0;
          padding: 8px 10px;
          border-radius: 6px;
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.04));
          color: var(--primary-text-color, #212121);
          font-family: inherit;
          font-size: 0.8rem;
          line-height: 1.4;
          white-space: pre-wrap;
          word-break: break-word;
          max-height: 200px;
          overflow-y: auto;
        }
        .email-empty-snippet,
        .detail-empty {
          font-size: 0.82rem;
          color: var(--secondary-text-color, #616161);
          padding: 6px 0;
        }
        @media (max-width: 640px) {
          .controls-bar {
            grid-template-columns: repeat(2, minmax(0, 1fr));
          }
          .detail-meta-grid {
            grid-template-columns: 1fr;
          }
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
          .row-title-btn {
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
              ${
                unconfirmedDeliveredCount > 0
                  ? `<span class="chip awaiting">To Confirm: ${unconfirmedDeliveredCount}</span>`
                  : ""
              }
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
          selectedOrder
            ? this._renderDetailView(selectedOrder, today)
            : `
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
            <button type="button" class="tab-btn" role="tab" data-tab="all" aria-selected="${this._activeTab === "all" ? "true" : "false"}">
              All (${allOrders.length})
            </button>
            <button type="button" class="tab-btn" role="tab" data-tab="active" aria-selected="${this._activeTab === "active" ? "true" : "false"}">
              Active (${activeOrders.length})
            </button>
            <button type="button" class="tab-btn" role="tab" data-tab="arriving" aria-selected="${this._activeTab === "arriving" ? "true" : "false"}">
              Arriving Soon (${arrivingSoon.length})
            </button>
            <button type="button" class="tab-btn" role="tab" data-tab="delivered" aria-selected="${this._activeTab === "delivered" ? "true" : "false"}">
              Delivered (${deliveredOrders.length})
            </button>
            <button type="button" class="tab-btn" role="tab" data-tab="archived" aria-selected="${this._activeTab === "archived" ? "true" : "false"}">
              Archived (${archivedOrders.length})
            </button>
          </div>

          <div class="search-bar">
            <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M9.5,3A6.5,6.5 0 0,1 16,9.5C16,11.11 15.41,12.59 14.44,13.73L14.71,14H15.5L20.5,19L19,20.5L14,15.5V14.71L13.73,14.44C12.59,15.41 11.11,16 9.5,16A6.5,6.5 0 0,1 3,9.5A6.5,6.5 0 0,1 9.5,3M9.5,5C7,5 5,7 5,9.5C5,12 7,14 9.5,14C12,14 14,12 14,9.5C14,7 12,5 9.5,5Z"/></svg>
            <input id="order-search" type="search" placeholder="Search nickname, shop, item, order #, or email…" value="${escapeHtml(this._searchQuery)}" aria-label="Search orders" />
            ${
              this._searchQuery
                ? `<button type="button" class="search-clear" data-action="clear-search" aria-label="Clear search">✕</button>`
                : ""
            }
          </div>

          <div class="controls-bar" role="region" aria-label="Sort and filter orders">
            <div class="control-group">
              <label for="filter-status">Status</label>
              <select id="filter-status">
                <option value="all" ${this._filterStatus === "all" ? "selected" : ""}>All statuses</option>
                ${filterStatusOptions}
              </select>
            </div>
            <div class="control-group">
              <label for="filter-company">Company</label>
              <select id="filter-company">
                <option value="all" ${this._filterCompany === "all" ? "selected" : ""}>All companies</option>
                ${companyOptionHtml}
              </select>
            </div>
            <div class="control-group">
              <label for="filter-due">Due date</label>
              <select id="filter-due">
                <option value="all" ${this._filterDue === "all" ? "selected" : ""}>Any date</option>
                <option value="overdue" ${this._filterDue === "overdue" ? "selected" : ""}>Overdue</option>
                <option value="today" ${this._filterDue === "today" ? "selected" : ""}>Today</option>
                <option value="next_3" ${this._filterDue === "next_3" ? "selected" : ""}>Next 3 days</option>
                <option value="this_week" ${this._filterDue === "this_week" ? "selected" : ""}>This week</option>
                <option value="tbc" ${this._filterDue === "tbc" ? "selected" : ""}>ETA TBC</option>
              </select>
            </div>
            <div class="control-group">
              <label for="sort-by">Sort by</label>
              <select id="sort-by">
                <option value="eta_asc" ${this._sortBy === "eta_asc" ? "selected" : ""}>Due date (soonest)</option>
                <option value="eta_desc" ${this._sortBy === "eta_desc" ? "selected" : ""}>Due date (latest)</option>
                <option value="company_asc" ${this._sortBy === "company_asc" ? "selected" : ""}>Company (A–Z)</option>
                <option value="status" ${this._sortBy === "status" ? "selected" : ""}>Status (stage)</option>
                <option value="updated_desc" ${this._sortBy === "updated_desc" ? "selected" : ""}>Recently updated</option>
              </select>
            </div>
            ${
              hasFilters || showBulkArchive
                ? `<div class="controls-footer">
                    <span>Showing ${filteredOrders.length} order${filteredOrders.length === 1 ? "" : "s"}</span>
                    <div class="footer-right">
                      ${hasFilters ? `<button type="button" class="clear-link" data-action="clear-filters">Clear filters</button>` : ""}
                      ${
                        showBulkArchive
                          ? this._confirmingBulk
                            ? `<button type="button" class="bulk-btn" data-action="bulk-cancel">Cancel</button>
                               <button type="button" class="bulk-btn confirm-danger" data-action="bulk-confirm">Confirm: Archive ${filteredOrders.length} order${filteredOrders.length === 1 ? "" : "s"}?</button>`
                            : `<button type="button" class="bulk-btn" data-action="bulk-start" title="Mark all currently shown orders as received and archive them">Confirm &amp; Archive all (${filteredOrders.length})</button>`
                          : ""
                      }
                    </div>
                  </div>`
                : ""
            }
          </div>

          ${
            filteredOrders.length
              ? `<ul class="order-list">${filteredOrders.map((o) => this._renderOrderRow(o, today)).join("")}</ul>`
              : `<div class="empty-state">${escapeHtml(emptyText)}</div>`
          }
        `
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

class OrderTrackerSummaryCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._config = {
      title: "Orders",
      entity: "sensor.order_tracker_active",
      delivered_entity: "sensor.order_tracker_delivered_recent",
      arriving_entity: "sensor.order_tracker_arriving_today",
      archived_entity: "sensor.order_tracker_archived",
      max_items: 3,
      navigation_path: "",
    };
    this._modalCard = null;
    this._dialogEl = null;
    this._isOpen = false;
    this._lastRenderSignature = "";
  }

  static getConfigElement() {
    return document.createElement("order-tracker-summary-card-editor");
  }

  static getStubConfig() {
    return {
      title: "Orders",
      entity: "sensor.order_tracker_active",
      max_items: 3,
    };
  }

  setConfig(config) {
    if (!config) {
      throw new Error("Invalid configuration");
    }
    const maxItems = Number(config.max_items);
    this._config = {
      title: config.title || "Orders",
      entity: config.entity || "sensor.order_tracker_active",
      delivered_entity: config.delivered_entity || "sensor.order_tracker_delivered_recent",
      arriving_entity: config.arriving_entity || "sensor.order_tracker_arriving_today",
      archived_entity: config.archived_entity || "sensor.order_tracker_archived",
      max_items: Number.isFinite(maxItems) && maxItems >= 1 ? Math.min(10, Math.round(maxItems)) : 3,
      navigation_path: typeof config.navigation_path === "string" ? config.navigation_path.trim() : "",
    };
    if (this._modalCard) {
      this._modalCard.setConfig({
        title: this._config.title,
        entity: this._config.entity,
        delivered_entity: this._config.delivered_entity,
        arriving_entity: this._config.arriving_entity,
        archived_entity: this._config.archived_entity,
        compact: false,
      });
    }
    this._lastRenderSignature = "";
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._modalCard) {
      this._modalCard.hass = hass;
    }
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
    return 3;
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

  _getArrivingTodayCount() {
    const st = this._getEntityState(this._config.arriving_entity);
    if (Array.isArray(st?.attributes?.orders)) {
      return st.attributes.orders.length;
    }
    const today = getTodayLocal();
    return this._getActiveOrders().filter((order) => {
      if (order.status === "cancelled") return false;
      if (order.status === "out_for_delivery") return true;
      return getDaysDiff(order, today) === 0;
    }).length;
  }

  _getNextExpectedOrders() {
    const today = getTodayLocal();
    const candidates = this._getActiveOrders().filter(
      (order) => order && !order.archived && order.status !== "delivered" && order.status !== "cancelled"
    );

    const upcoming = [];
    const tbc = [];
    const overdue = [];

    for (const order of candidates) {
      const diff = getDaysDiff(order, today);
      if (diff !== null && diff >= 0) {
        upcoming.push({ order, diff });
      } else if (diff === null && order.status === "out_for_delivery") {
        upcoming.push({ order, diff: 0 });
      } else if (diff === null) {
        tbc.push(order);
      } else {
        overdue.push({ order, diff });
      }
    }

    upcoming.sort((a, b) => a.diff - b.diff || (a.order.retailer || "").localeCompare(b.order.retailer || ""));
    tbc.sort((a, b) => (a.retailer || "").localeCompare(b.retailer || ""));
    overdue.sort((a, b) => b.diff - a.diff || (a.order.retailer || "").localeCompare(b.order.retailer || ""));

    const prioritized = [...upcoming.map((x) => x.order), ...tbc, ...overdue.map((x) => x.order)];
    return prioritized.slice(0, this._config.max_items);
  }

  _getOverdueCount() {
    const today = getTodayLocal();
    return this._getActiveOrders().filter((order) => {
      if (!order || order.archived || order.status === "delivered" || order.status === "cancelled") {
        return false;
      }
      const diff = getDaysDiff(order, today);
      return diff !== null && diff < 0;
    }).length;
  }

  _computeSignature() {
    const activeSt = this._getEntityState(this._config.entity);
    const delivSt = this._getEntityState(this._config.delivered_entity);
    const arrSt = this._getEntityState(this._config.arriving_entity);
    const archSt = this._getEntityState(this._config.archived_entity);
    return JSON.stringify({
      a: activeSt?.attributes || null,
      d: delivSt?.attributes || null,
      r: arrSt?.attributes || null,
      ar: archSt?.attributes || null,
      c: this._config,
    });
  }

  _openFullView() {
    if (this._config.navigation_path) {
      window.history.pushState(null, "", this._config.navigation_path);
      window.dispatchEvent(new CustomEvent("location-changed", { composed: true }));
      return;
    }

    const dialog = this.shadowRoot.querySelector("dialog.ot-modal");
    const mount = this.shadowRoot.querySelector(".ot-modal-body");
    if (!dialog || !mount) return;

    if (!this._modalCard) {
      this._modalCard = document.createElement("order-tracker-card");
      this._modalCard.setConfig({
        title: this._config.title,
        entity: this._config.entity,
        delivered_entity: this._config.delivered_entity,
        arriving_entity: this._config.arriving_entity,
        archived_entity: this._config.archived_entity,
        compact: false,
      });
    }
    if (this._hass) {
      this._modalCard.hass = this._hass;
    }
    if (this._modalCard.parentElement !== mount) {
      mount.innerHTML = "";
      mount.appendChild(this._modalCard);
    }

    if (!dialog.open) {
      this._isOpen = true;
      dialog.showModal();
    }
  }

  _closeFullView() {
    const dialog = this.shadowRoot.querySelector("dialog.ot-modal");
    this._isOpen = false;
    if (dialog && dialog.open) {
      dialog.close();
    }
  }

  _render() {
    if (this._isOpen && this._dialogEl && this._dialogEl.open) {
      this._updateSummaryContent();
      return;
    }

    const existingModalCard = this._modalCard;

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          font-family: var(--paper-font-body1_-_font-family, Roboto, system-ui, -apple-system, sans-serif);
          color: var(--primary-text-color, #212121);
        }
        ha-card.summary-card {
          display: block;
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
          border-radius: var(--ha-card-border-radius, 12px);
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
          box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0, 0, 0, 0.06));
          padding: 14px 16px;
          box-sizing: border-box;
          cursor: pointer;
          transition: border-color 0.15s ease, box-shadow 0.15s ease;
        }
        ha-card.summary-card:hover {
          border-color: var(--primary-color, #03a9f4);
        }
        ha-card.summary-card:focus-visible {
          outline: 2px solid var(--primary-color, #03a9f4);
          outline-offset: 2px;
        }
        .sum-header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
          flex-wrap: wrap;
          margin-bottom: 10px;
        }
        .sum-title {
          margin: 0;
          font-size: 1.05rem;
          font-weight: 600;
          color: var(--primary-text-color, #212121);
        }
        .sum-chips {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        .chip {
          font-size: 0.7rem;
          font-weight: 600;
          padding: 2px 8px;
          border-radius: 999px;
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.06));
          color: var(--secondary-text-color, #616161);
          white-space: nowrap;
        }
        .chip.today {
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 15%, transparent);
          color: var(--primary-color, #03a9f4);
        }
        .chip.awaiting {
          background: color-mix(in srgb, var(--warning-color, #f57c00) 15%, transparent);
          color: var(--warning-color, #f57c00);
        }
        .chip.overdue {
          background: color-mix(in srgb, var(--error-color, #d32f2f) 15%, transparent);
          color: var(--error-color, #d32f2f);
        }
        .sum-list {
          list-style: none;
          margin: 0;
          padding: 0;
        }
        .sum-row {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
          padding: 8px 0;
          border-bottom: 1px solid var(--divider-color, rgba(0, 0, 0, 0.08));
        }
        .sum-row:last-child {
          border-bottom: none;
        }
        .sum-row-main {
          flex: 1 1 auto;
          min-width: 0;
          display: flex;
          flex-direction: column;
          gap: 2px;
        }
        .sum-line {
          display: flex;
          align-items: baseline;
          gap: 6px;
          min-width: 0;
        }
        .retailer {
          font-weight: 700;
          font-size: 0.88rem;
          color: var(--primary-text-color, #212121);
          white-space: nowrap;
          flex-shrink: 0;
        }
        .items {
          font-size: 0.84rem;
          color: var(--secondary-text-color, #616161);
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
          min-width: 0;
        }
        .sum-meta {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        .status-pill {
          display: inline-flex;
          align-items: center;
          font-size: 0.68rem;
          font-weight: 700;
          padding: 1px 7px;
          border-radius: 999px;
          color: var(--pill-color);
          background: color-mix(in srgb, var(--pill-color) 14%, transparent);
          border: 1px solid color-mix(in srgb, var(--pill-color) 32%, transparent);
          white-space: nowrap;
        }
        .slot-text {
          font-size: 0.72rem;
          color: var(--secondary-text-color, #616161);
          white-space: nowrap;
        }
        .eta-badge {
          font-size: 0.74rem;
          font-weight: 600;
          padding: 3px 8px;
          border-radius: 6px;
          color: var(--secondary-text-color, #616161);
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.06));
          white-space: nowrap;
          flex-shrink: 0;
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
        .sum-empty {
          padding: 14px 0;
          font-size: 0.86rem;
          color: var(--secondary-text-color, #616161);
          text-align: center;
        }
        .sum-footer {
          display: flex;
          justify-content: flex-end;
          margin-top: 8px;
          padding-top: 8px;
          border-top: 1px solid var(--divider-color, rgba(0, 0, 0, 0.08));
        }
        .open-btn {
          display: inline-flex;
          align-items: center;
          gap: 4px;
          font-family: inherit;
          font-size: 0.8rem;
          font-weight: 600;
          color: var(--primary-color, #03a9f4);
          background: transparent;
          border: none;
          padding: 4px 6px;
          border-radius: 6px;
          cursor: pointer;
        }
        .open-btn:hover {
          background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, transparent);
        }
        .open-btn:focus-visible,
        .close-btn:focus-visible {
          outline: 2px solid var(--primary-color, #03a9f4);
          outline-offset: 2px;
        }
        dialog.ot-modal {
          width: min(900px, calc(100vw - 24px));
          max-height: calc(100vh - 32px);
          padding: 0;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.16));
          border-radius: 14px;
          background: var(--primary-background-color, var(--card-background-color, #ffffff));
          color: var(--primary-text-color, #212121);
          box-shadow: 0 20px 60px rgba(0, 0, 0, 0.35);
          overflow: hidden;
        }
        dialog.ot-modal::backdrop {
          background: rgba(0, 0, 0, 0.55);
          backdrop-filter: blur(2px);
        }
        dialog.ot-modal[open] {
          display: flex;
          flex-direction: column;
        }
        .ot-modal-header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          padding: 12px 16px;
          background: var(--card-background-color, #ffffff);
          border-bottom: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
        }
        .ot-modal-title {
          margin: 0;
          font-size: 1rem;
          font-weight: 700;
          color: var(--primary-text-color, #212121);
        }
        .close-btn {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          width: 34px;
          height: 34px;
          border-radius: 50%;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.16));
          background: var(--card-background-color, #ffffff);
          color: var(--primary-text-color, #212121);
          font-size: 1rem;
          cursor: pointer;
        }
        .close-btn:hover {
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.08));
        }
        .ot-modal-body {
          padding: 12px;
          overflow-y: auto;
          flex: 1 1 auto;
        }
        @media (max-width: 480px) {
          ha-card.summary-card {
            padding: 12px;
          }
          dialog.ot-modal {
            width: calc(100vw - 12px);
            max-height: calc(100vh - 16px);
          }
          .ot-modal-body {
            padding: 8px;
          }
        }
      </style>
      <ha-card class="summary-card" role="button" tabindex="0" aria-label="Open full ${escapeHtml(this._config.title)} tracker">
        <div class="sum-content"></div>
        <div class="sum-footer">
          <button type="button" class="open-btn" data-action="open-modal">
            Open full Order Tracker →
          </button>
        </div>
      </ha-card>
      <dialog class="ot-modal" aria-label="${escapeHtml(this._config.title)} full tracker">
        <div class="ot-modal-header">
          <h3 class="ot-modal-title">${escapeHtml(this._config.title)}</h3>
          <button type="button" class="close-btn" data-action="close-modal" aria-label="Close Order Tracker">✕</button>
        </div>
        <div class="ot-modal-body"></div>
      </dialog>
    `;

    this._dialogEl = this.shadowRoot.querySelector("dialog.ot-modal");
    if (existingModalCard) {
      this._modalCard = existingModalCard;
    }

    this._updateSummaryContent();
    this._bindSummaryEvents();
  }

  _updateSummaryContent() {
    const container = this.shadowRoot.querySelector(".sum-content");
    if (!container) return;

    const today = getTodayLocal();
    const nextOrders = this._getNextExpectedOrders();
    const activeCount = this._getActiveOrders().length;
    const todayCount = this._getArrivingTodayCount();
    const overdueCount = this._getOverdueCount();
    const unconfirmedCount = this._getDeliveredOrders().filter((o) => o.receipt_confirmed !== true).length;

    const rowsHtml = nextOrders
      .map((order) => {
        const meta = STATUS_META[order.status] || STATUS_META.ordered;
        const eta = formatEta(order, today);
        const displayTitle = getDisplayTitle(order);
        const etaClasses = [
          "eta-badge",
          eta.isOverdue ? "eta-overdue" : "",
          eta.isToday ? "eta-today" : "",
        ]
          .filter(Boolean)
          .join(" ");

        return `
          <li class="sum-row">
            <div class="sum-row-main">
              <div class="sum-line">
                <span class="retailer">${escapeHtml(order.retailer)}</span>
                <span class="items" title="${escapeHtml(displayTitle)}">${escapeHtml(displayTitle)}</span>
              </div>
              <div class="sum-meta">
                <span class="status-pill" style="--pill-color: ${meta.color};">${escapeHtml(meta.label)}</span>
                ${order.delivery_window ? `<span class="slot-text">${escapeHtml(order.delivery_window)}</span>` : ""}
              </div>
            </div>
            <span class="${etaClasses}">${escapeHtml(eta.text)}</span>
          </li>
        `;
      })
      .join("");

    const emptyText = unconfirmedCount > 0
      ? `No active parcels expected. ${unconfirmedCount} delivered order${unconfirmedCount === 1 ? "" : "s"} awaiting your confirmation.`
      : "No upcoming deliveries right now.";

    container.innerHTML = `
      <div class="sum-header">
        <h2 class="sum-title">${escapeHtml(this._config.title)}</h2>
        <div class="sum-chips">
          <span class="chip today">Today: ${todayCount}</span>
          ${overdueCount > 0 ? `<span class="chip overdue">Overdue: ${overdueCount}</span>` : ""}
          <span class="chip">Active: ${activeCount}</span>
          ${unconfirmedCount > 0 ? `<span class="chip awaiting">To Confirm: ${unconfirmedCount}</span>` : ""}
        </div>
      </div>
      ${
        nextOrders.length
          ? `<ul class="sum-list">${rowsHtml}</ul>`
          : `<div class="sum-empty">${escapeHtml(emptyText)}</div>`
      }
    `;
  }

  _bindSummaryEvents() {
    const card = this.shadowRoot.querySelector("ha-card.summary-card");
    if (card) {
      card.addEventListener("click", (e) => {
        if (e.target.closest('[data-action="open-modal"]')) {
          e.stopPropagation();
        }
        this._openFullView();
      });
      card.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          this._openFullView();
        }
      });
    }

    const closeBtn = this.shadowRoot.querySelector('[data-action="close-modal"]');
    if (closeBtn) {
      closeBtn.addEventListener("click", () => this._closeFullView());
    }

    const dialog = this._dialogEl;
    if (dialog) {
      dialog.addEventListener("click", (e) => {
        if (e.target === dialog) {
          this._closeFullView();
        }
      });
      dialog.addEventListener("close", () => {
        this._isOpen = false;
      });
    }
  }
}

class OrderTrackerSummaryCardEditor extends HTMLElement {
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
    const maxItems = this._config.max_items ?? 3;
    const navigationPath = this._config.navigation_path ?? "";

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
        input {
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
        <label>
          Items shown in summary
          <input type="number" min="1" max="10" data-field="max_items" value="${escapeHtml(maxItems)}" />
        </label>
        <label>
          Optional navigation path (leave blank for pop-up)
          <input type="text" data-field="navigation_path" placeholder="/dashboard-office/orders" value="${escapeHtml(navigationPath)}" />
        </label>
      </div>
    `;

    for (const input of this.shadowRoot.querySelectorAll("input")) {
      input.addEventListener("change", (e) => {
        const field = e.target.getAttribute("data-field");
        if (field === "max_items") {
          const val = Number(e.target.value);
          this._config = {
            ...this._config,
            max_items: Number.isFinite(val) && val >= 1 ? Math.min(10, Math.round(val)) : 3,
          };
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
if (!customElements.get("order-tracker-summary-card")) {
  customElements.define("order-tracker-summary-card", OrderTrackerSummaryCard);
}
if (!customElements.get("order-tracker-summary-card-editor")) {
  customElements.define("order-tracker-summary-card-editor", OrderTrackerSummaryCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "order-tracker-card")) {
  window.customCards.push({
    type: "order-tracker-card",
    name: "Order Tracker Card",
    description: "Displays UK shopping orders with search, sort/filter, email history, nicknames, merge/dismiss, and archived history.",
    preview: true,
  });
}
if (!window.customCards.some((card) => card.type === "order-tracker-summary-card")) {
  window.customCards.push({
    type: "order-tracker-summary-card",
    name: "Order Tracker Summary Card",
    description: "Shows the next 3 upcoming arrivals and opens the full Order Tracker pop-up screen when clicked.",
    preview: true,
  });
}
