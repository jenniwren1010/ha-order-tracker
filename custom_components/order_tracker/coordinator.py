"""DataUpdateCoordinator for Home Assistant Order Tracker."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_AI_API_KEY,
    CONF_AI_ENDPOINT,
    CONF_AI_MODE,
    CONF_AI_MODEL,
    CONF_AUTO_ARCHIVE_DAYS,
    CONF_CUSTOM_RULES,
    CONF_EMAIL,
    CONF_IGNORED_SENDERS,
    CONF_LOOKBACK_DAYS,
    CONF_SCAN_INTERVAL,
    DEFAULT_AI_MODE,
    DEFAULT_AUTO_ARCHIVE_DAYS,
    DEFAULT_CUSTOM_RULES,
    DEFAULT_IGNORED_SENDERS,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_STATUS_CHANGED,
    MAX_LLM_CALLS_PER_SCAN,
    MAX_LLM_RETRIES,
    STATUS_ORDERED,
    STATUS_RANK,
)
from .imap_client import ImapEmailClient, ImapError, build_client_from_config
from .parser import parse_email
from .parser.models import (
    Order,
    build_email_history_entry,
    build_tracking_url,
    is_bad_tracking_url,
    utc_now_iso,
)
from .store import OrderStore, _merge_email_history

_LOGGER = logging.getLogger(__name__)


class OrderTrackerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinates scheduled IMAP scans, parsing, persistence, and events."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        store: OrderStore | None = None,
        imap_client: ImapEmailClient | None = None,
        http_post: Any | None = None,
    ) -> None:
        self.entry = entry
        self.options = dict(entry.options or {})
        scan_minutes = int(self.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(minutes=max(1, scan_minutes)),
        )

        self.store = store if store is not None else OrderStore(hass)
        self.imap_client = imap_client if imap_client is not None else build_client_from_config(entry.data)
        self._http_post = http_post
        self._initialized = False
        self._backfill_history_once = False

    async def async_initialize(self) -> None:
        """Load persistent state once before first refresh."""
        if self._initialized:
            return
        await self.store.async_load()
        dedup_removed = self.store.deduplicate_orders()
        if dedup_removed > 0:
            _LOGGER.info("Order Tracker merged %d duplicate order(s) on startup", dedup_removed)
            await self.store.async_save()
        self.store.auto_archive_delivered(self._auto_archive_days)
        self._initialized = True
        self.data = self.store.build_snapshot()

    @property
    def _lookback_days(self) -> int:
        return int(self.options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS))

    @property
    def _auto_archive_days(self) -> int:
        return int(self.options.get(CONF_AUTO_ARCHIVE_DAYS, DEFAULT_AUTO_ARCHIVE_DAYS))

    def _fire_status_changed(self, order: Order, old_status: str | None) -> None:
        payload = {
            "order_id": order.order_id,
            "retailer": order.retailer,
            "items_summary": order.items_summary,
            "old_status": old_status,
            "new_status": order.status,
            "expected_delivery_date": order.expected_delivery_date,
            "carrier": order.carrier,
            "tracking_url": order.tracking_url,
        }
        self.hass.bus.async_fire(EVENT_STATUS_CHANGED, payload)

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch new emails, run 3-tier parsing, merge into store, and emit events."""
        await self.async_initialize()

        backfill_mode = self._backfill_history_once
        self._backfill_history_once = False
        fetch_processed = set() if backfill_mode else set(self.store.processed_ids)

        try:
            emails = await self.imap_client.async_fetch_new_emails(
                self.hass,
                lookback_days=self._lookback_days,
                processed_ids=fetch_processed,
            )
        except (ImapError, TimeoutError, OSError) as err:
            _LOGGER.warning("Order Tracker IMAP scan error: %s", err)
            self.store.last_error = str(err)
            self.store.last_scan = utc_now_iso()
            await self.store.async_save()
            return self.store.build_snapshot()
        except Exception as err:
            _LOGGER.exception("Unexpected Order Tracker scan failure: %s", err)
            self.store.last_error = f"Unexpected scan error: {err}"
            self.store.last_scan = utc_now_iso()
            await self.store.async_save()
            return self.store.build_snapshot()

        session = None
        ai_mode = str(self.options.get(CONF_AI_MODE, DEFAULT_AI_MODE))
        if ai_mode != DEFAULT_AI_MODE and self._http_post is None:
            try:
                session = async_get_clientsession(self.hass)
            except Exception:
                session = None

        ai_endpoint = str(self.options.get(CONF_AI_ENDPOINT, ""))
        ai_model = str(self.options.get(CONF_AI_MODEL, ""))
        ai_api_key = str(self.options.get(CONF_AI_API_KEY, ""))
        ignored_senders = str(self.options.get(CONF_IGNORED_SENDERS, DEFAULT_IGNORED_SENDERS))
        custom_rules = str(self.options.get(CONF_CUSTOM_RULES, DEFAULT_CUSTOM_RULES))
        self_email = str(self.entry.data.get(CONF_EMAIL, ""))

        # Process newest-first for LLM call budget allocation while merging chronologically
        llm_calls_used = 0
        consecutive_transient = 0
        circuit_open = False
        unprocessed_emails = [m for m in emails if not self.store.is_processed(m.dedup_key)]
        newest_first_keys = (
            {m.dedup_key for m in unprocessed_emails[-MAX_LLM_CALLS_PER_SCAN:]}
            if len(unprocessed_emails) > MAX_LLM_CALLS_PER_SCAN
            else {m.dedup_key for m in unprocessed_emails}
        )

        status_events: list[tuple[Order, str | None]] = []

        for email_msg in emails:
            dedup_key = email_msg.dedup_key
            if self.store.is_dismissed_email(dedup_key) or self.store.is_dismissed_sender(email_msg.sender):
                self.store.mark_processed(dedup_key)
                continue

            already_processed = self.store.is_processed(dedup_key)
            if already_processed and not backfill_mode:
                continue

            # During backfill, never spend Gemini quota on already-processed emails
            allow_llm = (
                not already_processed
                and ai_mode != DEFAULT_AI_MODE
                and not circuit_open
                and llm_calls_used < MAX_LLM_CALLS_PER_SCAN
                and dedup_key in newest_first_keys
            )
            meta: dict[str, Any] = {}
            try:
                result = await parse_email(
                    email_msg,
                    ai_mode=ai_mode,
                    ai_endpoint=ai_endpoint,
                    ai_model=ai_model,
                    ai_api_key=ai_api_key,
                    ignored_senders=ignored_senders,
                    custom_rules=custom_rules,
                    self_email=self_email,
                    allow_llm=allow_llm,
                    meta=meta,
                    session=session,
                    http_post=self._http_post,
                )
            except Exception as err:
                _LOGGER.warning("Failed parsing email '%s': %s", email_msg.subject, err)
                if not already_processed:
                    self.store.clear_retry(dedup_key)
                    self.store.mark_processed(dedup_key)
                continue

            if meta.get("llm_called"):
                llm_calls_used += 1
                if meta.get("llm_rate_limited"):
                    circuit_open = True
                    _LOGGER.warning(
                        "Gemini rate limit (429) reached; pausing AI calls for remainder of scan"
                    )
                elif meta.get("llm_transient_error"):
                    consecutive_transient += 1
                    if consecutive_transient >= 3:
                        circuit_open = True
                        _LOGGER.warning(
                            "Pausing Gemini calls for remainder of scan after %d consecutive transient errors",
                            consecutive_transient,
                        )
                else:
                    consecutive_transient = 0
                if session is not None and not circuit_open and llm_calls_used < MAX_LLM_CALLS_PER_SCAN:
                    await asyncio.sleep(1.5)

            history_entry = build_email_history_entry(email_msg, result)

            if already_processed and backfill_mode:
                # Attach email history + repair deterministic metadata without spending Gemini quota
                existing = None
                for ord_obj in self.store.orders.values():
                    if dedup_key in ord_obj.source_email_ids:
                        existing = ord_obj
                        break
                if existing is None and result is not None:
                    existing = self.store._find_matching_order(result, email_id=dedup_key)

                if (
                    existing is not None
                    and result is not None
                    and self.store.can_split_conflicting_carrier_email(existing, result)
                ):
                    # Un-merge a courier-only parcel whose tracking number differs from the existing order
                    existing.source_email_ids = [
                        eid for eid in existing.source_email_ids if eid != dedup_key
                    ]
                    existing.email_history = [
                        e for e in existing.email_history if e.get("email_id") != dedup_key
                    ]
                    order, old_status, changed = self.store.upsert_from_parse_result(
                        result,
                        email_id=dedup_key,
                        email_history_entry=history_entry,
                    )
                    if order is not None and changed:
                        status_events.append((order, old_status))
                    continue

                if existing is not None:
                    existing.email_history = _merge_email_history(existing.email_history, [history_entry])
                    if result is not None:
                        if not existing.order_total and result.order_total:
                            existing.order_total = result.order_total
                        if not existing.expected_delivery_date and result.expected_delivery_date:
                            existing.expected_delivery_date = result.expected_delivery_date
                        if not existing.delivery_window and result.delivery_window:
                            existing.delivery_window = result.delivery_window
                        if not existing.tracking_url or is_bad_tracking_url(existing.tracking_url):
                            clean_url = (
                                result.tracking_url
                                if result.tracking_url and not is_bad_tracking_url(result.tracking_url)
                                else None
                            )
                            existing.tracking_url = clean_url or build_tracking_url(
                                existing.carrier, existing.tracking_number
                            )
                        if (
                            not existing.archived
                            and STATUS_RANK.get(result.status, 0) > STATUS_RANK.get(existing.status, 0)
                        ):
                            existing.status = result.status
                continue

            if result is not None:
                order, old_status, changed = self.store.upsert_from_parse_result(
                    result,
                    email_id=dedup_key,
                    email_history_entry=history_entry,
                )
                if order is not None and changed:
                    status_events.append((order, old_status))

            if meta.get("llm_deferred"):
                # Rate-limit (429) and cap/circuit deferrals stay queued without burning a retry
                if meta.get("llm_transient_error") and not meta.get("llm_rate_limited"):
                    retries = self.store.record_retry(dedup_key)
                    if retries >= MAX_LLM_RETRIES:
                        self.store.clear_retry(dedup_key)
                        self.store.mark_processed(dedup_key)
            else:
                self.store.clear_retry(dedup_key)
                self.store.mark_processed(dedup_key)

        self.store.auto_archive_delivered(self._auto_archive_days)
        self.store.last_scan = utc_now_iso()
        self.store.last_error = None
        await self.store.async_save()

        for order, old_status in status_events:
            self._fire_status_changed(order, old_status)

        return self.store.build_snapshot()

    async def async_scan_now(
        self,
        *,
        force_rescan: bool = False,
        enrich_missing_items: bool = False,
        backfill_history: bool = False,
    ) -> None:
        """Trigger an immediate IMAP scan."""
        await self.async_initialize()
        if force_rescan:
            self.store.clear_processed_ids()
        elif enrich_missing_items:
            self.store.requeue_generic_item_emails()
        if backfill_history:
            self._backfill_history_once = True
        await self.async_refresh()

    async def async_add_order(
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
        """Manually add an order and notify listeners."""
        await self.async_initialize()
        order = self.store.add_manual_order(
            retailer=retailer,
            items_summary=items_summary,
            status=status,
            expected_delivery_date=expected_delivery_date,
            delivery_window=delivery_window,
            carrier=carrier,
            tracking_number=tracking_number,
            tracking_url=tracking_url,
            order_number=order_number,
        )
        await self.store.async_save()
        self._fire_status_changed(order, None)
        self.async_set_updated_data(self.store.build_snapshot())
        return order

    async def async_update_order(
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
    ) -> Order | None:
        """Manually update an existing order."""
        await self.async_initialize()
        order, old_status = self.store.update_order(
            order_id,
            status=status,
            items_summary=items_summary,
            nickname=nickname,
            order_total=order_total,
            expected_delivery_date=expected_delivery_date,
            carrier=carrier,
            tracking_url=tracking_url,
            delivery_window=delivery_window,
        )
        if order is None:
            return None
        await self.store.async_save()
        if old_status != order.status:
            self._fire_status_changed(order, old_status)
        self.async_set_updated_data(self.store.build_snapshot())
        return order

    async def async_merge_orders(
        self,
        source_order_id: str,
        target_order_id: str,
    ) -> Order | None:
        """Manually merge source order into target order."""
        await self.async_initialize()
        merged, old_status = self.store.merge_orders(source_order_id, target_order_id)
        if merged is None:
            return None
        await self.store.async_save()
        if old_status != merged.status:
            self._fire_status_changed(merged, old_status)
        self.async_set_updated_data(self.store.build_snapshot())
        return merged

    async def async_dismiss_order(
        self,
        order_id: str,
        *,
        ignore_sender: bool = False,
    ) -> Order | None:
        """Dismiss a non-order item permanently."""
        await self.async_initialize()
        removed = self.store.dismiss_order(order_id, ignore_sender=ignore_sender)
        if removed is None:
            return None
        await self.store.async_save()
        self.async_set_updated_data(self.store.build_snapshot())
        return removed

    async def async_unarchive_order(self, order_id: str) -> Order | None:
        """Restore an archived order."""
        await self.async_initialize()
        restored = self.store.unarchive_order(order_id)
        if restored is None:
            return None
        await self.store.async_save()
        self.async_set_updated_data(self.store.build_snapshot())
        return restored

    async def async_confirm_received(
        self,
        order_id: str,
        *,
        archive_immediately: bool = False,
    ) -> Order | None:
        """Confirm that the user received an order (required before archiving)."""
        await self.async_initialize()
        order, old_status = self.store.confirm_received(
            order_id,
            archive_immediately=archive_immediately,
        )
        if order is None:
            return None
        await self.store.async_save()
        if old_status != order.status:
            self._fire_status_changed(order, old_status)
        self.async_set_updated_data(self.store.build_snapshot())
        return order

    async def async_confirm_and_archive_bulk(self, order_ids: list[str]) -> int:
        """Confirm receipt and archive multiple orders at once."""
        await self.async_initialize()
        results = self.store.confirm_and_archive_bulk(order_ids)
        if not results:
            return 0
        await self.store.async_save()
        for order, old_status in results:
            if old_status != order.status:
                self._fire_status_changed(order, old_status)
        self.async_set_updated_data(self.store.build_snapshot())
        return len(results)

    async def async_mark_delivered(self, order_id: str) -> Order | None:
        """Mark an order as delivered and confirm receipt."""
        return await self.async_confirm_received(order_id)

    async def async_archive_order(self, order_id: str) -> Order | None:
        """Archive a single order."""
        await self.async_initialize()
        order = self.store.archive_order(order_id)
        if order is None:
            return None
        await self.store.async_save()
        self.async_set_updated_data(self.store.build_snapshot())
        return order

    async def async_clear_delivered(self) -> int:
        """Archive all delivered orders."""
        await self.async_initialize()
        count = self.store.clear_delivered()
        await self.store.async_save()
        self.async_set_updated_data(self.store.build_snapshot())
        return count
