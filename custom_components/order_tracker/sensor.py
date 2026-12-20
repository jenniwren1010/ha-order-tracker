"""Sensor platform for Home Assistant Order Tracker."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import OrderTrackerCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Order Tracker sensor entities for a config entry."""
    coordinator: OrderTrackerCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        OrderTrackerActiveSensor(coordinator, entry),
        OrderTrackerArrivingTodaySensor(coordinator, entry),
        OrderTrackerDeliveredRecentSensor(coordinator, entry),
        OrderTrackerArchivedSensor(coordinator, entry),
    ]
    async_add_entities(entities)


class _OrderTrackerBaseSensor(CoordinatorEntity[OrderTrackerCoordinator], SensorEntity):
    """Base entity for Order Tracker sensors."""

    _attr_has_entity_name = False
    _attr_native_unit_of_measurement = "orders"
    _unrecorded_attributes = frozenset({"orders"})

    def __init__(self, coordinator: OrderTrackerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry


class OrderTrackerActiveSensor(_OrderTrackerBaseSensor):
    """Count and list of active (non-delivered, non-archived) orders."""

    _attr_name = "Order Tracker Active"
    _attr_icon = "mdi:package-variant-closed"

    def __init__(self, coordinator: OrderTrackerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_active"

    @property
    def native_value(self) -> int:
        data = self.coordinator.data or {}
        return len(data.get("active", []))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {
            "orders": data.get("active", []),
            "last_scan": data.get("last_scan"),
            "last_error": data.get("last_error"),
            "counts_by_status": data.get("counts_by_status", {}),
        }


class OrderTrackerArrivingTodaySensor(_OrderTrackerBaseSensor):
    """Count and list of orders arriving today or out for delivery."""

    _attr_name = "Order Tracker Arriving Today"
    _attr_icon = "mdi:truck-delivery"

    def __init__(self, coordinator: OrderTrackerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_arriving_today"

    @property
    def native_value(self) -> int:
        data = self.coordinator.data or {}
        return len(data.get("arriving_today", []))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {
            "orders": data.get("arriving_today", []),
        }


class OrderTrackerDeliveredRecentSensor(_OrderTrackerBaseSensor):
    """Count and list of recently delivered (non-archived) orders."""

    _attr_name = "Order Tracker Delivered Recent"
    _attr_icon = "mdi:package-variant-closed-check"

    def __init__(self, coordinator: OrderTrackerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_delivered_recent"

    @property
    def native_value(self) -> int:
        data = self.coordinator.data or {}
        return len(data.get("delivered_recent", []))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {
            "orders": data.get("delivered_recent", []),
        }


class OrderTrackerArchivedSensor(_OrderTrackerBaseSensor):
    """Count and list of archived orders for history & receipt lookup."""

    _attr_name = "Order Tracker Archived"
    _attr_icon = "mdi:archive-outline"

    def __init__(self, coordinator: OrderTrackerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_archived"

    @property
    def native_value(self) -> int:
        data = self.coordinator.data or {}
        return len(data.get("archived", []))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {
            "orders": data.get("archived", []),
        }
