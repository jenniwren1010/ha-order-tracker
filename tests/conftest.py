"""Pytest configuration and minimal Home Assistant module stubs."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import types
from typing import Any

# Ensure custom_components is importable
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class _FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def async_fire(self, event_type: str, event_data: dict[str, Any] | None = None) -> None:
        self.events.append((event_type, dict(event_data or {})))


class _FakeHass:
    def __init__(self) -> None:
        self.bus = _FakeBus()
        self.data: dict[str, Any] = {}

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class _InMemoryStore:
    def __init__(self, _hass, _version, _key) -> None:
        self._data: dict[str, Any] | None = None

    async def async_load(self) -> dict[str, Any] | None:
        return self._data

    async def async_save(self, data: dict[str, Any]) -> None:
        self._data = data


def _install_ha_stubs() -> None:
    if "homeassistant" in sys.modules:
        return

    ha = types.ModuleType("homeassistant")
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = _FakeHass
    core.ServiceCall = type("ServiceCall", (), {})
    core.callback = lambda fn: fn

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = type("ConfigEntry", (), {})
    config_entries.ConfigFlow = type("ConfigFlow", (), {"__init_subclass__": classmethod(lambda cls, **kw: None)})
    config_entries.OptionsFlow = type("OptionsFlow", (), {})

    helpers = types.ModuleType("homeassistant.helpers")
    storage = types.ModuleType("homeassistant.helpers.storage")
    storage.Store = _InMemoryStore

    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda _hass: None

    entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = Any

    update_coordinator = types.ModuleType("homeassistant.helpers.update_coordinator")

    class _DataUpdateCoordinator:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, hass, logger, *, name: str, update_interval=None) -> None:
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.data: Any = None
            self.last_update_success = True

        def async_set_updated_data(self, data: Any) -> None:
            self.data = data
            self.last_update_success = True

        async def async_refresh(self) -> None:
            self.data = await self._async_update_data()

        async def async_config_entry_first_refresh(self) -> None:
            await self.async_refresh()

    class _CoordinatorEntity:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, coordinator) -> None:
            self.coordinator = coordinator

    update_coordinator.DataUpdateCoordinator = _DataUpdateCoordinator
    update_coordinator.CoordinatorEntity = _CoordinatorEntity

    components = types.ModuleType("homeassistant.components")
    sensor = types.ModuleType("homeassistant.components.sensor")
    sensor.SensorEntity = type("SensorEntity", (), {})
    frontend = types.ModuleType("homeassistant.components.frontend")
    frontend.add_extra_js_url = lambda _hass, _url: None
    http = types.ModuleType("homeassistant.components.http")
    http.StaticPathConfig = type("StaticPathConfig", (), {"__init__": lambda self, *a, **kw: None})

    sys.modules["homeassistant"] = ha
    sys.modules["homeassistant.core"] = core
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.helpers"] = helpers
    sys.modules["homeassistant.helpers.storage"] = storage
    sys.modules["homeassistant.helpers.aiohttp_client"] = aiohttp_client
    sys.modules["homeassistant.helpers.entity_platform"] = entity_platform
    sys.modules["homeassistant.helpers.update_coordinator"] = update_coordinator
    sys.modules["homeassistant.components"] = components
    sys.modules["homeassistant.components.sensor"] = sensor
    sys.modules["homeassistant.components.frontend"] = frontend
    sys.modules["homeassistant.components.http"] = http

    if "voluptuous" not in sys.modules:
        vol = types.ModuleType("voluptuous")
        vol.Schema = lambda schema, **_kw: schema
        vol.Required = lambda key, **_kw: key
        vol.Optional = lambda key, **_kw: key
        vol.In = lambda container: container
        vol.Any = lambda *args: args
        vol.All = lambda *args: args
        vol.Coerce = lambda t: t
        vol.Range = lambda **_kw: None
        sys.modules["voluptuous"] = vol


_install_ha_stubs()


def load_fixture_bytes(filename: str) -> bytes:
    """Read a synthetic .eml fixture as bytes."""
    return (FIXTURES_DIR / filename).read_bytes()


def run_async(coro):
    """Run an async coroutine in a fresh event loop (Python 3.14 safe)."""
    return asyncio.run(coro)
