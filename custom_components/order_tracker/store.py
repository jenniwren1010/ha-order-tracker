"""Persistent storage, deduplication, and lifecycle engine for orders."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import re
from typing import Any
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    ALL_STATUSES,
    DEFAULT_AUTO_ARCHIVE_DAYS,
    EXCEPTION_STATUSES,
    FALLBACK_MATCH_DAYS,
    KNOWN_CARRIERS,
    MAX_EMAIL_HISTORY_PER_ORDER,
    MAX_PROCESSED_IDS,
    STATUS_CANCELLED,
    STATUS_DELAYED,
    STATUS_DELIVERED,
    STATUS_ORDERED,
    STATUS_RANK,
    STORAGE_KEY,
    STORAGE_VERSION,
    UPDATE_STATUSES,
)
from .parser.models import (
    EmailParseResult,
    Order,
    build_tracking_url,
    coerce_iso_datetime,
    is_bad_tracking_url,
    normalize_order_number,
    normalize_retailer,
    normalize_tracking_number,
    utc_now_iso,
)

_CARRIER_NAMES_NORM = {normalize_retailer(c) for c in KNOWN_CARRIERS if c}


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _is_generic_items(items_summary: str | None) -> bool:
    if not items_summary:
        return True
    return items_summary.strip().lower() in ("order items", "unknown item", "parcel", "")


def _extract_sender_email(sender: str | None) -> str:
    if not sender:
        return ""
    m = re.search(r"<([^>]+)>", sender)
    addr = m.group(1) if m else sender
    return addr.strip().lower()


def _merge_email_history(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for entry in [*existing, *incoming]:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("email_id") or f"{entry.get('date')}|{entry.get('subject')}")
        prev = by_key.get(key)
        if prev is None:
            by_key[key] = dict(entry)
        else:
            merged = dict(prev)
            for field in ("date", "sender", "subject", "snippet", "detected_status", "extracted_items", "order_total"):
                val = entry.get(field)
                if val and (not merged.get(field) or (field == "extracted_items" and _is_generic_items(merged.get(field)))):
                    merged[field] = val
            by_key[key] = merged
    items = sorted(by_key.values(), key=lambda e: str(e.get("date") or ""))
    return items[-MAX_EMAIL_HISTORY_PER_ORDER:]


def resolve_status_transition(
    current_status: str,
    incoming_status: str,
    *,
    incoming_is_newer: bool,
) -> str:
    """Apply monotonic status progression rules with delayed/cancelled support."""
    if current_status == incoming_status:
        return current_status

    # Always allow delayed / cancelled flags unless already delivered and receiving delayed
    if incoming_status == STATUS_CANCELLED:
        return STATUS_CANCELLED
    if incoming_status == STATUS_DELAYED:
        if current_status == STATUS_DELIVERED:
            return current_status
        return STATUS_DELAYED

    # Recovering from delayed when a newer progressive status arrives
    if current_status == STATUS_DELAYED:
        if incoming_status in STATUS_RANK and incoming_is_newer:
            return incoming_status
        return current_status

    # Cancelled orders stay cancelled unless manually changed
    if current_status == STATUS_CANCELLED:
        return current_status

    # Monotonic rank comparison
    cur_rank = STATUS_RANK.get(current_status, 0)
    inc_rank = STATUS_RANK.get(incoming_status, 0)
    if inc_rank > cur_rank:
        return incoming_status
    return current_status


class OrderStore:
    """Manages persistent orders and processed email IDs."""

    def __init__(
        self,
        hass: HomeAssistant | None,
        *,
        storage_key: str = STORAGE_KEY,
        storage_version: int = STORAGE_VERSION,
        store: Any | None = None,
    ) -> None:
        self._store = store if store is not None else Store(hass, storage_version, storage_key)
        self.orders: dict[str, Order] = {}
        self.processed_ids: list[str] = []
        self._processed_set: set[str] = set()
        self.retry_counts: dict[str, int] = {}
        self.dismissed_email_ids: list[str] = []
        self._dismissed_email_set: set[str] = set()
        self.dismissed_senders: list[str] = []
        self._dismissed_sender_set: set[str] = set()
        self.last_scan: str | None = None
        self.last_error: str | None = None

    async def async_load(self) -> None:
        """Load orders and state from Home Assistant storage."""
        data = await self._store.async_load()
        if not isinstance(data, dict):
            return
        self.orders = {}
        for raw_order in data.get("orders", []):
            if isinstance(raw_order, dict):
                order = Order.from_dict(raw_order)
                self.orders[order.order_id] = order
        self.processed_ids = [str(i) for i in data.get("processed_ids", []) if i][-MAX_PROCESSED_IDS:]
        self._processed_set = set(self.processed_ids)
        raw_retries = data.get("retry_counts")
        self.retry_counts = (
            {str(k): int(v) for k, v in raw_retries.items()}
            if isinstance(raw_retries, dict)
            else {}
        )
        self.dismissed_email_ids = [
            str(i) for i in data.get("dismissed_email_ids", []) if i
        ][-MAX_PROCESSED_IDS:]
        self._dismissed_email_set = set(self.dismissed_email_ids)
        self.dismissed_senders = [
            str(s).strip().lower() for s in data.get("dismissed_senders", []) if s and str(s).strip()
        ]
        self._dismissed_sender_set = set(self.dismissed_senders)
        self.last_scan = data.get("last_scan")
        self.last_error = data.get("last_error")

    async def async_save(self) -> None:
        """Persist orders and state to Home Assistant storage."""
        payload = {
            "orders": [order.to_dict() for order in self.orders.values()],
            "processed_ids": self.processed_ids[-MAX_PROCESSED_IDS:],
            "retry_counts": self.retry_counts,
            "dismissed_email_ids": self.dismissed_email_ids[-MAX_PROCESSED_IDS:],
            "dismissed_senders": self.dismissed_senders,
            "last_scan": self.last_scan,
            "last_error": self.last_error,
        }
        await self._store.async_save(payload)

    def is_dismissed_email(self, dedup_key: str) -> bool:
        """Return True if an email was dismissed by the user as 'Not an order'."""
        return bool(dedup_key) and dedup_key in self._dismissed_email_set

    def is_dismissed_sender(self, sender: str | None) -> bool:
        """Return True if a sender was ignored via Dismiss."""
        if not sender or not self._dismissed_sender_set:
            return False
        s_low = sender.lower()
        return any(pat in s_low for pat in self._dismissed_sender_set)

    def is_processed(self, dedup_key: str) -> bool:
        """Return True if an email key has already been processed."""
        return dedup_key in self._processed_set

    def mark_processed(self, dedup_key: str) -> None:
        """Record an email key as processed (bounded FIFO)."""
        if not dedup_key or dedup_key in self._processed_set:
            return
        self.processed_ids.append(dedup_key)
        self._processed_set.add(dedup_key)
        if len(self.processed_ids) > MAX_PROCESSED_IDS:
            removed = self.processed_ids.pop(0)
            self._processed_set.discard(removed)

    def deduplicate_orders(self) -> int:
        """Merge duplicate orders sharing an email_id, order_number+retailer, or tracking_number."""
        if len(self.orders) < 2:
            return 0

        def _merge_pair(target: Order, dup: Order) -> None:
            # Prefer non-generic item summaries, preserve nickname & order_total
            if not target.nickname and dup.nickname:
                target.nickname = dup.nickname
            if _is_generic_items(target.items_summary) and not _is_generic_items(dup.items_summary):
                target.items_summary = dup.items_summary
            if (not target.retailer or target.retailer == "Unknown Retailer") and dup.retailer:
                target.retailer = dup.retailer
            if not target.order_number and dup.order_number:
                target.order_number = dup.order_number
            if not target.order_total and dup.order_total:
                target.order_total = dup.order_total
            if not target.carrier and dup.carrier:
                target.carrier = dup.carrier
            if not target.tracking_number and dup.tracking_number:
                target.tracking_number = dup.tracking_number
            if not target.tracking_url and dup.tracking_url:
                target.tracking_url = dup.tracking_url
            elif not target.tracking_url and target.carrier and target.tracking_number:
                target.tracking_url = build_tracking_url(target.carrier, target.tracking_number)
            if not target.expected_delivery_date and dup.expected_delivery_date:
                target.expected_delivery_date = dup.expected_delivery_date
            if not target.delivery_window and dup.delivery_window:
                target.delivery_window = dup.delivery_window

            # Status progression (never downgrade)
            dup_dt = _parse_iso_dt(dup.last_email_date or dup.updated_at)
            tgt_dt = _parse_iso_dt(target.last_email_date or target.updated_at)
            dup_newer = tgt_dt is None or (dup_dt is not None and dup_dt >= tgt_dt)
            target.status = resolve_status_transition(
                target.status,
                dup.status,
                incoming_is_newer=dup_newer,
            )
            if not target.delivered_at and dup.delivered_at:
                target.delivered_at = dup.delivered_at
            if dup.receipt_confirmed:
                target.receipt_confirmed = True
                if not target.receipt_confirmed_at and dup.receipt_confirmed_at:
                    target.receipt_confirmed_at = dup.receipt_confirmed_at
            if dup.archived:
                target.archived = True

            for eid in dup.source_email_ids:
                if eid and eid not in target.source_email_ids:
                    target.source_email_ids.append(eid)
            if dup.email_history:
                target.email_history = _merge_email_history(target.email_history, dup.email_history)

            if dup_dt is not None and (tgt_dt is None or dup_dt > tgt_dt):
                target.last_email_date = dup.last_email_date
            if dup.updated_at and (not target.updated_at or dup.updated_at > target.updated_at):
                target.updated_at = dup.updated_at
            if dup.created_at and (not target.created_at or dup.created_at < target.created_at):
                target.created_at = dup.created_at

        # Process oldest-created first so original order_ids are kept stable
        ordered = sorted(self.orders.values(), key=lambda o: o.created_at or "")
        by_email: dict[str, Order] = {}
        by_order_no: dict[tuple[str, str], Order] = {}
        by_tracking: dict[str, Order] = {}
        removed_ids: list[str] = []

        for order in ordered:
            canonical: Order | None = None
            for eid in order.source_email_ids:
                if eid in by_email:
                    canonical = by_email[eid]
                    break
            norm_no = normalize_order_number(order.order_number)
            norm_ret = normalize_retailer(order.retailer)
            if canonical is None and norm_no:
                canonical = by_order_no.get((norm_ret, norm_no))
            norm_trk = normalize_tracking_number(order.tracking_number)
            if canonical is None and norm_trk:
                canonical = by_tracking.get(norm_trk)

            if canonical is not None and canonical.order_id != order.order_id:
                _merge_pair(canonical, order)
                removed_ids.append(order.order_id)
                target = canonical
            else:
                target = order

            for eid in target.source_email_ids:
                if eid:
                    by_email[eid] = target
            t_no = normalize_order_number(target.order_number)
            t_ret = normalize_retailer(target.retailer)
            if t_no:
                by_order_no[(t_ret, t_no)] = target
            t_trk = normalize_tracking_number(target.tracking_number)
            if t_trk:
                by_tracking[t_trk] = target

        for oid in removed_ids:
            self.orders.pop(oid, None)

        # Clean up any legacy bad tracking URLs (e.g. ad pixels or bare carrier homepages)
        cleaned_urls = 0
        for order in self.orders.values():
            if order.tracking_url and is_bad_tracking_url(order.tracking_url):
                order.tracking_url = build_tracking_url(order.carrier, order.tracking_number)
                cleaned_urls += 1
        return len(removed_ids) + cleaned_urls

    def clear_processed_ids(self) -> None:
        """Clear processed email IDs so the next scan re-parses emails cleanly."""
        self.processed_ids.clear()
        self._processed_set.clear()
        self.retry_counts.clear()

    def record_retry(self, dedup_key: str) -> int:
        """Increment and return the retry count for a transiently failed email."""
        count = self.retry_counts.get(dedup_key, 0) + 1
        self.retry_counts[dedup_key] = count
        return count

    def clear_retry(self, dedup_key: str) -> None:
        """Remove retry tracking for an email that succeeded or was permanently skipped."""
        self.retry_counts.pop(dedup_key, None)

    def requeue_generic_item_emails(self) -> int:
        """Re-queue source emails of non-archived orders that still say 'Order items'."""
        requeued: set[str] = set()
        for order in self.orders.values():
            if order.archived or not _is_generic_items(order.items_summary):
                continue
            for eid in order.source_email_ids:
                if eid:
                    requeued.add(eid)
        if not requeued:
            return 0
        self.processed_ids = [pid for pid in self.processed_ids if pid not in requeued]
        self._processed_set.difference_update(requeued)
        for eid in requeued:
            self.retry_counts.pop(eid, None)
        return len(requeued)

    def _find_matching_order(
        self,
        result: EmailParseResult,
        email_id: str | None = None,
    ) -> Order | None:
        """Find an existing order using the 4-step matching cascade."""
        norm_retailer = normalize_retailer(result.retailer)
        norm_order_no = normalize_order_number(result.order_number)
        norm_tracking = normalize_tracking_number(result.tracking_number)

        # 0. Exact source email match (prevents duplicates on re-scan / retry)
        if email_id:
            for order in self.orders.values():
                if email_id in order.source_email_ids:
                    return order

        # 1. Strongest content match: normalized order_number + normalized retailer
        if norm_order_no:
            for order in self.orders.values():
                if (
                    normalize_order_number(order.order_number) == norm_order_no
                    and normalize_retailer(order.retailer) == norm_retailer
                ):
                    return order
            # If retailer is generic/unknown, still allow unique order_number match
            if not norm_retailer or norm_retailer in ("unknown retailer", "other"):
                for order in self.orders.values():
                    if normalize_order_number(order.order_number) == norm_order_no:
                        return order

        # 2. Match by tracking_number
        if norm_tracking:
            for order in self.orders.values():
                if normalize_tracking_number(order.tracking_number) == norm_tracking:
                    return order

        # 3. Active order from same retailer within 14 days for update emails without order_number
        if not norm_order_no and norm_retailer and result.status in UPDATE_STATUSES:
            incoming_dt = _parse_iso_dt(result.source_email_date) or datetime.now(timezone.utc)
            candidates: list[tuple[datetime, Order]] = []
            for order in self.orders.values():
                if order.archived or order.status in (STATUS_DELIVERED, STATUS_CANCELLED):
                    continue
                if normalize_retailer(order.retailer) != norm_retailer:
                    continue
                existing_trk = normalize_tracking_number(order.tracking_number)
                # Never fuzzy-merge two parcels that have different tracking numbers
                if norm_tracking and existing_trk and existing_trk != norm_tracking:
                    continue
                # Never fuzzy-merge a tracked courier-only parcel into an untracked courier-only one
                if norm_tracking and norm_retailer in _CARRIER_NAMES_NORM and not existing_trk:
                    continue
                ref_dt = _parse_iso_dt(order.last_email_date or order.updated_at or order.created_at)
                if ref_dt is None:
                    continue
                if abs((incoming_dt - ref_dt).days) <= FALLBACK_MATCH_DAYS:
                    candidates.append((ref_dt, order))
            if candidates:
                candidates.sort(key=lambda pair: pair[0], reverse=True)
                return candidates[0][1]

        return None

    def can_split_conflicting_carrier_email(self, order: Order, result: EmailParseResult) -> bool:
        """Return True if an active courier-only order accidentally merged two different tracking numbers."""
        if order.archived or order.receipt_confirmed or order.nickname or order.order_number:
            return False
        if normalize_retailer(order.retailer) not in _CARRIER_NAMES_NORM:
            return False
        existing_trk = normalize_tracking_number(order.tracking_number)
        incoming_trk = normalize_tracking_number(result.tracking_number)
        return bool(existing_trk and incoming_trk and existing_trk != incoming_trk)

    def upsert_from_parse_result(
        self,
        result: EmailParseResult,
        email_id: str | None = None,
        email_history_entry: dict[str, Any] | None = None,
    ) -> tuple[Order | None, str | None, bool]:
        """Insert or merge a parsed email result.

        Returns `(order, old_status, status_changed)`.
        For newly created orders, `old_status` is `None` and `status_changed` is `True`.
        Returns `(None, None, False)` if the email was dismissed as 'Not an order'.
        """
        if email_id and self.is_dismissed_email(email_id):
            return None, None, False

        now_iso = utc_now_iso()
        email_iso = coerce_iso_datetime(result.source_email_date)
        incoming_dt = _parse_iso_dt(email_iso) or datetime.now(timezone.utc)
        history_list = [email_history_entry] if email_history_entry else []

        clean_tracking_url = (
            result.tracking_url
            if result.tracking_url and not is_bad_tracking_url(result.tracking_url)
            else None
        )

        existing = self._find_matching_order(result, email_id=email_id)
        if existing is None:
            new_order = Order(
                order_id=str(uuid.uuid4()),
                retailer=result.retailer or "Unknown Retailer",
                items_summary=result.items_summary or "Order items",
                order_number=result.order_number,
                order_total=result.order_total,
                status=result.status if result.status in ALL_STATUSES else STATUS_ORDERED,
                expected_delivery_date=result.expected_delivery_date,
                delivery_window=result.delivery_window,
                carrier=result.carrier,
                tracking_number=result.tracking_number,
                tracking_url=clean_tracking_url or build_tracking_url(result.carrier, result.tracking_number),
                created_at=email_iso,
                updated_at=now_iso,
                delivered_at=email_iso if result.status == STATUS_DELIVERED else None,
                archived=False,
                source_email_ids=[email_id] if email_id else [],
                email_history=history_list,
                last_email_date=email_iso,
            )
            self.orders[new_order.order_id] = new_order
            return new_order, None, True

        # Merge into existing order (never un-archive already archived orders)
        old_status = existing.status
        if existing.archived:
            if email_id and email_id not in existing.source_email_ids:
                existing.source_email_ids.append(email_id)
            if history_list:
                existing.email_history = _merge_email_history(existing.email_history, history_list)
            if not existing.order_total and result.order_total:
                existing.order_total = result.order_total
            return existing, old_status, False

        existing_dt = _parse_iso_dt(existing.last_email_date)
        incoming_is_newer = existing_dt is None or incoming_dt >= existing_dt

        new_status = resolve_status_transition(
            existing.status,
            result.status,
            incoming_is_newer=incoming_is_newer,
        )
        existing.status = new_status

        if new_status == STATUS_DELIVERED and not existing.delivered_at:
            existing.delivered_at = email_iso
        elif new_status == STATUS_DELIVERED and incoming_is_newer and old_status != STATUS_DELIVERED:
            existing.delivered_at = email_iso

        # Preserve richer existing fields while filling blanks & updating newer metadata
        if _is_generic_items(existing.items_summary) and not _is_generic_items(result.items_summary):
            existing.items_summary = result.items_summary

        if not existing.order_number and result.order_number:
            existing.order_number = result.order_number

        if not existing.order_total and result.order_total:
            existing.order_total = result.order_total

        if (not existing.retailer or existing.retailer == "Unknown Retailer") and result.retailer:
            existing.retailer = result.retailer

        if result.carrier and (not existing.carrier or incoming_is_newer):
            existing.carrier = result.carrier

        if result.tracking_number and (not existing.tracking_number or incoming_is_newer):
            existing.tracking_number = result.tracking_number

        if existing.tracking_url and is_bad_tracking_url(existing.tracking_url):
            existing.tracking_url = None
        if clean_tracking_url and (not existing.tracking_url or incoming_is_newer):
            existing.tracking_url = clean_tracking_url
        elif not existing.tracking_url and existing.carrier and existing.tracking_number:
            existing.tracking_url = build_tracking_url(existing.carrier, existing.tracking_number)

        if result.expected_delivery_date and (not existing.expected_delivery_date or incoming_is_newer):
            existing.expected_delivery_date = result.expected_delivery_date

        if result.delivery_window and (not existing.delivery_window or incoming_is_newer):
            existing.delivery_window = result.delivery_window

        if email_id and email_id not in existing.source_email_ids:
            existing.source_email_ids.append(email_id)

        if history_list:
            existing.email_history = _merge_email_history(existing.email_history, history_list)

        if incoming_is_newer:
            existing.last_email_date = email_iso

        existing.updated_at = now_iso
        return existing, old_status, (new_status != old_status)

    def auto_archive_delivered(
        self,
        archive_after_days: int = DEFAULT_AUTO_ARCHIVE_DAYS,
        now: datetime | None = None,
    ) -> int:
        """Archive delivered orders ONLY if the user has confirmed receipt."""
        if archive_after_days < 0:
            return 0
        ref_now = now or datetime.now(timezone.utc)
        cutoff = ref_now - timedelta(days=archive_after_days)
        archived_count = 0
        for order in self.orders.values():
            if order.archived or order.status != STATUS_DELIVERED or not order.receipt_confirmed:
                continue
            confirmed_dt = _parse_iso_dt(
                order.receipt_confirmed_at or order.delivered_at or order.updated_at
            )
            if confirmed_dt is not None and confirmed_dt <= cutoff:
                order.archived = True
                order.updated_at = ref_now.isoformat()
                archived_count += 1
        return archived_count

    def add_manual_order(
        self,
        *,
        retailer: str,
        items_summary: str,
        status: str = STATUS_ORDERED,
        expected_delivery_date: str | None = None,
        delivery_window: str | None = None,
        carrier: str | None = None,
        tracking_number: str | None = None,
        tracking_url: str | None = None,
        order_number: str | None = None,
    ) -> Order:
        """Create and store a manually entered order."""
        now_iso = utc_now_iso()
        clean_status = status if status in ALL_STATUSES else STATUS_ORDERED
        url = tracking_url or build_tracking_url(carrier, tracking_number)
        order = Order(
            order_id=str(uuid.uuid4()),
            retailer=retailer.strip() or "Manual Order",
            items_summary=items_summary.strip() or "Order items",
            order_number=(order_number or "").strip() or None,
            status=clean_status,
            expected_delivery_date=(expected_delivery_date or "").strip() or None,
            delivery_window=(delivery_window or "").strip() or None,
            carrier=(carrier or "").strip() or None,
            tracking_number=(tracking_number or "").strip() or None,
            tracking_url=(url or "").strip() or None,
            created_at=now_iso,
            updated_at=now_iso,
            delivered_at=now_iso if clean_status == STATUS_DELIVERED else None,
            receipt_confirmed=(clean_status == STATUS_DELIVERED),
            receipt_confirmed_at=now_iso if clean_status == STATUS_DELIVERED else None,
            archived=False,
            source_email_ids=[],
            last_email_date=now_iso,
        )
        self.orders[order.order_id] = order
        return order

    def update_order(
        self,
        order_id: str,
        *,
        status: str | None = None,
        items_summary: str | None = None,
        nickname: str | None = None,
        order_total: str | None = None,
        expected_delivery_date: str | None = None,
        carrier: str | None = None,
        tracking_url: str | None = None,
        delivery_window: str | None = None,
    ) -> tuple[Order | None, str | None]:
        """Manually update an existing order. Returns (order, old_status)."""
        order = self.orders.get(order_id)
        if order is None:
            return None, None
        old_status = order.status
        now_iso = utc_now_iso()

        if status is not None and status in ALL_STATUSES:
            order.status = status
            if status == STATUS_DELIVERED and not order.delivered_at:
                order.delivered_at = now_iso
            elif status != STATUS_DELIVERED:
                order.delivered_at = None
                order.receipt_confirmed = False
                order.receipt_confirmed_at = None
        if items_summary is not None:
            order.items_summary = items_summary.strip() or order.items_summary
        if nickname is not None:
            order.nickname = nickname.strip() or None
        if order_total is not None:
            order.order_total = order_total.strip() or None
        if expected_delivery_date is not None:
            order.expected_delivery_date = expected_delivery_date.strip() or None
        if carrier is not None:
            order.carrier = carrier.strip() or None
        if tracking_url is not None:
            order.tracking_url = tracking_url.strip() or None
        if delivery_window is not None:
            order.delivery_window = delivery_window.strip() or None

        order.updated_at = now_iso
        return order, old_status

    def merge_orders(
        self,
        source_order_id: str,
        target_order_id: str,
    ) -> tuple[Order | None, str | None]:
        """Manually merge source_order_id into target_order_id and delete source."""
        if not source_order_id or not target_order_id or source_order_id == target_order_id:
            return None, None
        source = self.orders.get(source_order_id)
        target = self.orders.get(target_order_id)
        if source is None or target is None:
            return None, None

        old_status = target.status
        if not target.nickname and source.nickname:
            target.nickname = source.nickname
        if _is_generic_items(target.items_summary) and not _is_generic_items(source.items_summary):
            target.items_summary = source.items_summary
        if (not target.retailer or target.retailer == "Unknown Retailer") and source.retailer:
            target.retailer = source.retailer
        if not target.order_number and source.order_number:
            target.order_number = source.order_number
        if not target.order_total and source.order_total:
            target.order_total = source.order_total
        if not target.carrier and source.carrier:
            target.carrier = source.carrier
        if not target.tracking_number and source.tracking_number:
            target.tracking_number = source.tracking_number
        if not target.tracking_url and source.tracking_url:
            target.tracking_url = source.tracking_url
        elif not target.tracking_url and target.carrier and target.tracking_number:
            target.tracking_url = build_tracking_url(target.carrier, target.tracking_number)
        if not target.expected_delivery_date and source.expected_delivery_date:
            target.expected_delivery_date = source.expected_delivery_date
        if not target.delivery_window and source.delivery_window:
            target.delivery_window = source.delivery_window

        src_dt = _parse_iso_dt(source.last_email_date or source.updated_at)
        tgt_dt = _parse_iso_dt(target.last_email_date or target.updated_at)
        src_newer = tgt_dt is None or (src_dt is not None and src_dt >= tgt_dt)
        target.status = resolve_status_transition(
            target.status,
            source.status,
            incoming_is_newer=src_newer,
        )
        if not target.delivered_at and source.delivered_at:
            target.delivered_at = source.delivered_at
        if source.receipt_confirmed:
            target.receipt_confirmed = True
            if not target.receipt_confirmed_at and source.receipt_confirmed_at:
                target.receipt_confirmed_at = source.receipt_confirmed_at
        for eid in source.source_email_ids:
            if eid and eid not in target.source_email_ids:
                target.source_email_ids.append(eid)
        if source.email_history:
            target.email_history = _merge_email_history(target.email_history, source.email_history)
        if src_dt is not None and (tgt_dt is None or src_dt > tgt_dt):
            target.last_email_date = source.last_email_date
        target.updated_at = utc_now_iso()

        self.orders.pop(source_order_id, None)
        return target, old_status

    def dismiss_order(
        self,
        order_id: str,
        *,
        ignore_sender: bool = False,
    ) -> Order | None:
        """Dismiss a false-positive item as 'Not an order' so its emails never re-appear."""
        order = self.orders.pop(order_id, None)
        if order is None:
            return None
        email_ids = list(order.source_email_ids)
        for entry in order.email_history:
            eid = entry.get("email_id")
            if eid and eid not in email_ids:
                email_ids.append(str(eid))
        for eid in email_ids:
            if eid and eid not in self._dismissed_email_set:
                self.dismissed_email_ids.append(eid)
                self._dismissed_email_set.add(eid)
            self.mark_processed(eid)
            self.clear_retry(eid)

        if ignore_sender:
            for entry in order.email_history:
                addr = _extract_sender_email(entry.get("sender"))
                if addr and addr not in self._dismissed_sender_set:
                    self.dismissed_senders.append(addr)
                    self._dismissed_sender_set.add(addr)
        return order

    def unarchive_order(self, order_id: str) -> Order | None:
        """Restore an archived order back to the main list."""
        order = self.orders.get(order_id)
        if order is None or not order.archived:
            return None
        order.archived = False
        order.updated_at = utc_now_iso()
        return order

    def confirm_received(
        self,
        order_id: str,
        *,
        archive_immediately: bool = False,
    ) -> tuple[Order | None, str | None]:
        """Confirm that the user physically received an order (enables archiving)."""
        order = self.orders.get(order_id)
        if order is None:
            return None, None
        old_status = order.status
        now_iso = utc_now_iso()
        order.status = STATUS_DELIVERED
        order.delivered_at = order.delivered_at or now_iso
        order.receipt_confirmed = True
        order.receipt_confirmed_at = now_iso
        if archive_immediately:
            order.archived = True
        order.updated_at = now_iso
        return order, old_status

    def confirm_and_archive_bulk(
        self,
        order_ids: list[str],
    ) -> list[tuple[Order, str | None]]:
        """Confirm receipt and archive multiple orders at once."""
        results: list[tuple[Order, str | None]] = []
        seen: set[str] = set()
        for oid in order_ids:
            if not oid or oid in seen:
                continue
            seen.add(oid)
            order, old_status = self.confirm_received(oid, archive_immediately=True)
            if order is not None:
                results.append((order, old_status))
        return results

    def mark_delivered(self, order_id: str) -> tuple[Order | None, str | None]:
        """Mark an order as delivered and confirm receipt."""
        return self.confirm_received(order_id)

    def archive_order(self, order_id: str) -> Order | None:
        """Archive a single order by ID ONLY if receipt has been confirmed."""
        order = self.orders.get(order_id)
        if order is None or not order.receipt_confirmed:
            return None
        order.archived = True
        order.updated_at = utc_now_iso()
        return order

    def clear_delivered(self) -> int:
        """Archive all delivered orders where receipt has been confirmed."""
        now_iso = utc_now_iso()
        count = 0
        for order in self.orders.values():
            if not order.archived and order.status == STATUS_DELIVERED and order.receipt_confirmed:
                order.archived = True
                order.updated_at = now_iso
                count += 1
        return count

    def get_active_orders(self) -> list[Order]:
        """Return active (non-delivered, non-archived) orders sorted by ETA ascending."""
        active = [
            o for o in self.orders.values()
            if not o.archived and o.status != STATUS_DELIVERED
        ]
        active.sort(
            key=lambda o: (
                o.expected_delivery_date is None,
                o.expected_delivery_date or "9999-12-31",
                o.retailer.lower(),
            )
        )
        return active

    def get_arriving_today(self, today: date | None = None) -> list[Order]:
        """Return active orders due today or currently out for delivery."""
        target = (today or date.today()).isoformat()
        matching = [
            o for o in self.get_active_orders()
            if o.status != STATUS_CANCELLED
            and (o.expected_delivery_date == target or o.status == "out_for_delivery")
        ]
        return matching

    def get_delivered_recent(self) -> list[Order]:
        """Return delivered (non-archived) orders sorted by delivered_at descending."""
        delivered = [
            o for o in self.orders.values()
            if not o.archived and o.status == STATUS_DELIVERED
        ]
        delivered.sort(
            key=lambda o: o.delivered_at or o.updated_at or "",
            reverse=True,
        )
        return delivered

    def get_archived_orders(self) -> list[Order]:
        """Return archived orders sorted by receipt_confirmed_at/updated_at descending."""
        archived = [o for o in self.orders.values() if o.archived]
        archived.sort(
            key=lambda o: o.receipt_confirmed_at or o.delivered_at or o.updated_at or "",
            reverse=True,
        )
        return archived

    def get_counts_by_status(self) -> dict[str, int]:
        """Return counts of non-archived orders grouped by status."""
        counts: dict[str, int] = {status: 0 for status in ALL_STATUSES}
        for order in self.orders.values():
            if order.archived:
                continue
            counts[order.status] = counts.get(order.status, 0) + 1
        return counts

    def build_snapshot(self, today: date | None = None) -> dict[str, Any]:
        """Build the coordinator data snapshot dictionary."""
        return {
            "active": [o.to_dict() for o in self.get_active_orders()],
            "arriving_today": [o.to_dict() for o in self.get_arriving_today(today=today)],
            "delivered_recent": [o.to_dict() for o in self.get_delivered_recent()],
            "archived": [o.to_dict() for o in self.get_archived_orders()],
            "counts_by_status": self.get_counts_by_status(),
            "last_scan": self.last_scan,
            "last_error": self.last_error,
        }
