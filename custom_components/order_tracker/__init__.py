"""Home Assistant Local Order Tracker integration."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall

from .const import (
    ALL_STATUSES,
    CARD_STATIC_DIR,
    CARD_URL,
    DOMAIN,
    PLATFORMS,
    SERVICE_ADD_ORDER,
    SERVICE_ARCHIVE_ORDER,
    SERVICE_CLEAR_DELIVERED,
    SERVICE_CONFIRM_AND_ARCHIVE_BULK,
    SERVICE_CONFIRM_RECEIVED,
    SERVICE_DISMISS_ORDER,
    SERVICE_MARK_DELIVERED,
    SERVICE_MERGE_ORDERS,
    SERVICE_SCAN_NOW,
    SERVICE_UNARCHIVE_ORDER,
    SERVICE_UPDATE_ORDER,
    STATUS_ORDERED,
    VERSION,
)
from .coordinator import OrderTrackerCoordinator

_LOGGER = logging.getLogger(__name__)

_STATIC_REGISTERED_KEY = f"{DOMAIN}_static_registered"

ADD_ORDER_SCHEMA = vol.Schema(
    {
        vol.Required("retailer"): str,
        vol.Required("items_summary"): str,
        vol.Optional("status", default=STATUS_ORDERED): vol.In(ALL_STATUSES),
        vol.Optional("expected_delivery_date"): vol.Any(str, None),
        vol.Optional("carrier"): vol.Any(str, None),
        vol.Optional("tracking_url"): vol.Any(str, None),
        vol.Optional("tracking_number"): vol.Any(str, None),
        vol.Optional("order_number"): vol.Any(str, None),
        vol.Optional("delivery_window"): vol.Any(str, None),
    }
)

UPDATE_ORDER_SCHEMA = vol.Schema(
    {
        vol.Required("order_id"): str,
        vol.Optional("status"): vol.In(ALL_STATUSES),
        vol.Optional("items_summary"): str,
        vol.Optional("nickname"): vol.Any(str, None),
        vol.Optional("order_total"): vol.Any(str, None),
        vol.Optional("expected_delivery_date"): vol.Any(str, None),
        vol.Optional("carrier"): vol.Any(str, None),
        vol.Optional("tracking_url"): vol.Any(str, None),
        vol.Optional("delivery_window"): vol.Any(str, None),
    }
)

SCAN_NOW_SCHEMA = vol.Schema(
    {
        vol.Optional("force_rescan", default=False): bool,
        vol.Optional("enrich_missing_items", default=False): bool,
        vol.Optional("backfill_history", default=False): bool,
    }
)

ORDER_ID_SCHEMA = vol.Schema({vol.Required("order_id"): str})
MERGE_ORDERS_SCHEMA = vol.Schema(
    {
        vol.Required("source_order_id"): str,
        vol.Required("target_order_id"): str,
    }
)
DISMISS_ORDER_SCHEMA = vol.Schema(
    {
        vol.Required("order_id"): str,
        vol.Optional("ignore_sender", default=False): bool,
    }
)
CONFIRM_RECEIVED_SCHEMA = vol.Schema(
    {
        vol.Required("order_id"): str,
        vol.Optional("archive_immediately", default=False): bool,
    }
)
CONFIRM_BULK_SCHEMA = vol.Schema(
    {
        vol.Required("order_ids"): [str],
    }
)


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Serve the bundled Lovelace card over HTTP and register it as a JS resource."""
    if hass.data.get(_STATIC_REGISTERED_KEY):
        return
    card_path = Path(__file__).parent / CARD_STATIC_DIR / "order-tracker-card.js"
    if not card_path.exists():
        _LOGGER.warning("Order Tracker frontend card not found at %s", card_path)
        return
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(card_path), cache_headers=False)]
    )
    add_extra_js_url(hass, f"{CARD_URL}?v={VERSION}")
    hass.data[_STATIC_REGISTERED_KEY] = True


def _get_coordinators(hass: HomeAssistant) -> list[OrderTrackerCoordinator]:
    entries: dict[str, Any] = hass.data.get(DOMAIN, {})
    return [c for c in entries.values() if isinstance(c, OrderTrackerCoordinator)]


def _register_services(hass: HomeAssistant) -> None:
    """Register Order Tracker services once."""
    if hass.services.has_service(DOMAIN, SERVICE_SCAN_NOW):
        return

    async def handle_scan_now(call: ServiceCall) -> None:
        force_rescan = bool(call.data.get("force_rescan", False))
        enrich_missing_items = bool(call.data.get("enrich_missing_items", False))
        backfill_history = bool(call.data.get("backfill_history", False))
        for coordinator in _get_coordinators(hass):
            await coordinator.async_scan_now(
                force_rescan=force_rescan,
                enrich_missing_items=enrich_missing_items,
                backfill_history=backfill_history,
            )

    async def handle_add_order(call: ServiceCall) -> None:
        coordinators = _get_coordinators(hass)
        if not coordinators:
            return
        await coordinators[0].async_add_order(
            retailer=call.data["retailer"],
            items_summary=call.data["items_summary"],
            status=call.data.get("status", STATUS_ORDERED),
            expected_delivery_date=call.data.get("expected_delivery_date"),
            delivery_window=call.data.get("delivery_window"),
            carrier=call.data.get("carrier"),
            tracking_number=call.data.get("tracking_number"),
            tracking_url=call.data.get("tracking_url"),
            order_number=call.data.get("order_number"),
        )

    async def handle_update_order(call: ServiceCall) -> None:
        order_id = call.data["order_id"]
        for coordinator in _get_coordinators(hass):
            updated = await coordinator.async_update_order(
                order_id,
                status=call.data.get("status"),
                items_summary=call.data.get("items_summary"),
                nickname=call.data.get("nickname"),
                order_total=call.data.get("order_total"),
                expected_delivery_date=call.data.get("expected_delivery_date"),
                carrier=call.data.get("carrier"),
                tracking_url=call.data.get("tracking_url"),
                delivery_window=call.data.get("delivery_window"),
            )
            if updated is not None:
                return

    async def handle_merge_orders(call: ServiceCall) -> None:
        source_id = call.data["source_order_id"]
        target_id = call.data["target_order_id"]
        for coordinator in _get_coordinators(hass):
            merged = await coordinator.async_merge_orders(source_id, target_id)
            if merged is not None:
                return

    async def handle_dismiss_order(call: ServiceCall) -> None:
        order_id = call.data["order_id"]
        ignore_sender = bool(call.data.get("ignore_sender", False))
        for coordinator in _get_coordinators(hass):
            removed = await coordinator.async_dismiss_order(order_id, ignore_sender=ignore_sender)
            if removed is not None:
                return

    async def handle_unarchive_order(call: ServiceCall) -> None:
        order_id = call.data["order_id"]
        for coordinator in _get_coordinators(hass):
            restored = await coordinator.async_unarchive_order(order_id)
            if restored is not None:
                return

    async def handle_confirm_received(call: ServiceCall) -> None:
        order_id = call.data["order_id"]
        archive_immediately = bool(call.data.get("archive_immediately", False))
        for coordinator in _get_coordinators(hass):
            updated = await coordinator.async_confirm_received(
                order_id,
                archive_immediately=archive_immediately,
            )
            if updated is not None:
                return

    async def handle_confirm_and_archive_bulk(call: ServiceCall) -> None:
        order_ids = list(call.data.get("order_ids") or [])
        if not order_ids:
            return
        for coordinator in _get_coordinators(hass):
            await coordinator.async_confirm_and_archive_bulk(order_ids)

    async def handle_mark_delivered(call: ServiceCall) -> None:
        order_id = call.data["order_id"]
        for coordinator in _get_coordinators(hass):
            updated = await coordinator.async_mark_delivered(order_id)
            if updated is not None:
                return

    async def handle_archive_order(call: ServiceCall) -> None:
        order_id = call.data["order_id"]
        for coordinator in _get_coordinators(hass):
            updated = await coordinator.async_archive_order(order_id)
            if updated is not None:
                return

    async def handle_clear_delivered(_call: ServiceCall) -> None:
        for coordinator in _get_coordinators(hass):
            await coordinator.async_clear_delivered()

    hass.services.async_register(DOMAIN, SERVICE_SCAN_NOW, handle_scan_now, schema=SCAN_NOW_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_ADD_ORDER, handle_add_order, schema=ADD_ORDER_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_UPDATE_ORDER, handle_update_order, schema=UPDATE_ORDER_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_CONFIRM_RECEIVED, handle_confirm_received, schema=CONFIRM_RECEIVED_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_CONFIRM_AND_ARCHIVE_BULK, handle_confirm_and_archive_bulk, schema=CONFIRM_BULK_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_MARK_DELIVERED, handle_mark_delivered, schema=ORDER_ID_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_ARCHIVE_ORDER, handle_archive_order, schema=ORDER_ID_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_UNARCHIVE_ORDER, handle_unarchive_order, schema=ORDER_ID_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_MERGE_ORDERS, handle_merge_orders, schema=MERGE_ORDERS_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_DISMISS_ORDER, handle_dismiss_order, schema=DISMISS_ORDER_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_CLEAR_DELIVERED, handle_clear_delivered)


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload entry when options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Order Tracker from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    await _async_register_frontend(hass)

    coordinator = OrderTrackerCoordinator(hass, entry)
    await coordinator.async_initialize()
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator
    _register_services(hass)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an Order Tracker config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and DOMAIN in hass.data:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
