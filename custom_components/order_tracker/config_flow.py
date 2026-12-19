"""Config Flow and Options Flow for Home Assistant Order Tracker."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, OptionsFlow
from homeassistant.core import callback

from .const import (
    AI_MODES,
    CONF_AI_API_KEY,
    CONF_AI_ENDPOINT,
    CONF_AI_MODE,
    CONF_AI_MODEL,
    CONF_AUTO_ARCHIVE_DAYS,
    CONF_CUSTOM_RULES,
    CONF_EMAIL,
    CONF_FOLDER,
    CONF_IGNORED_SENDERS,
    CONF_IMAP_HOST,
    CONF_IMAP_PORT,
    CONF_LOOKBACK_DAYS,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_AI_MODE,
    DEFAULT_AUTO_ARCHIVE_DAYS,
    DEFAULT_CUSTOM_RULES,
    DEFAULT_FOLDER,
    DEFAULT_IGNORED_SENDERS,
    DEFAULT_IMAP_HOST,
    DEFAULT_IMAP_PORT,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .imap_client import (
    ImapAuthError,
    ImapConnectionError,
    ImapEmailClient,
    ImapFolderError,
)

_LOGGER = logging.getLogger(__name__)


class OrderTrackerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle initial setup of the Order Tracker integration."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Handle the user IMAP connection setup step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input[CONF_IMAP_HOST]).strip()
            port = int(user_input[CONF_IMAP_PORT])
            email_addr = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])
            folder = str(user_input[CONF_FOLDER]).strip() or DEFAULT_FOLDER

            unique_id = f"{email_addr.lower()}:{folder.lower()}"
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            client = ImapEmailClient(
                host=host,
                port=port,
                email_addr=email_addr,
                password=password,
                folder=folder,
            )

            try:
                resolved_folder = await client.async_test_connection(self.hass)
            except ImapAuthError:
                errors["base"] = "invalid_auth"
            except ImapFolderError:
                errors["base"] = "invalid_folder"
            except ImapConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during Order Tracker IMAP validation")
                errors["base"] = "unknown"
            else:
                data = {
                    CONF_IMAP_HOST: host,
                    CONF_IMAP_PORT: port,
                    CONF_EMAIL: email_addr,
                    CONF_PASSWORD: password,
                    CONF_FOLDER: resolved_folder or folder,
                }
                return self.async_create_entry(
                    title=f"Orders ({email_addr} / {data[CONF_FOLDER]})",
                    data=data,
                )

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_IMAP_HOST, default=defaults.get(CONF_IMAP_HOST, DEFAULT_IMAP_HOST)): str,
                vol.Required(CONF_IMAP_PORT, default=defaults.get(CONF_IMAP_PORT, DEFAULT_IMAP_PORT)): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_EMAIL, default=defaults.get(CONF_EMAIL, "")): str,
                vol.Required(CONF_PASSWORD, default=defaults.get(CONF_PASSWORD, "")): str,
                vol.Required(CONF_FOLDER, default=defaults.get(CONF_FOLDER, DEFAULT_FOLDER)): str,
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Return the options flow handler."""
        return OrderTrackerOptionsFlow()


class OrderTrackerOptionsFlow(OptionsFlow):
    """Handle runtime options for Order Tracker (HA 2026.x compatible)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Manage integration options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options = dict(self.config_entry.options or {})
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=5, max=1440)),
                vol.Optional(
                    CONF_LOOKBACK_DAYS,
                    default=options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=180)),
                vol.Optional(
                    CONF_AUTO_ARCHIVE_DAYS,
                    default=options.get(CONF_AUTO_ARCHIVE_DAYS, DEFAULT_AUTO_ARCHIVE_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=90)),
                vol.Optional(
                    CONF_AI_MODE,
                    default=options.get(CONF_AI_MODE, DEFAULT_AI_MODE),
                ): vol.In(AI_MODES),
                vol.Optional(
                    CONF_AI_ENDPOINT,
                    default=options.get(CONF_AI_ENDPOINT, ""),
                ): str,
                vol.Optional(
                    CONF_AI_MODEL,
                    default=options.get(CONF_AI_MODEL, ""),
                ): str,
                vol.Optional(
                    CONF_AI_API_KEY,
                    default=options.get(CONF_AI_API_KEY, ""),
                ): str,
                vol.Optional(
                    CONF_IGNORED_SENDERS,
                    default=options.get(CONF_IGNORED_SENDERS, DEFAULT_IGNORED_SENDERS),
                ): str,
                vol.Optional(
                    CONF_CUSTOM_RULES,
                    default=options.get(CONF_CUSTOM_RULES, DEFAULT_CUSTOM_RULES),
                ): str,
            }
        )

        return self.async_show_form(step_id="init", data_schema=schema)
