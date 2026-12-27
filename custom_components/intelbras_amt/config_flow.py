"""Config flow for Intelbras AMT integration."""

from __future__ import annotations

from ipaddress import IPv4Address
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_PORT
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import (
    CONF_MODE,
    CONF_PANEL_IP,
    CONF_SCAN_INTERVAL,
    CONF_UPSTREAM_HOST,
    CONF_UPSTREAM_PORT,
    DEFAULT_PORT,
    DEFAULT_PROXY_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_UPSTREAM_HOST,
    DEFAULT_UPSTREAM_PORT,
    DOMAIN,
    MODE_PROXY,
    MODE_SERVER,
)

_LOGGER = logging.getLogger(__name__)

# Server mode: only need port and password
# The panel connects TO Home Assistant, so no host needed
STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
        vol.Required(CONF_PASSWORD): str,
    }
)

# Proxy mode: the panel's original server is also needed
STEP_PROXY_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_UPSTREAM_HOST, default=DEFAULT_UPSTREAM_HOST): str,
        vol.Required(CONF_UPSTREAM_PORT, default=DEFAULT_UPSTREAM_PORT): int,
        vol.Optional(CONF_PANEL_IP): str,
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_PROXY_SCAN_INTERVAL): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=300)
        ),
    }
)


class AMTConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Intelbras AMT."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let the user choose the mode."""
        return self.async_show_menu(
            step_id="user", menu_options=[MODE_PROXY, MODE_SERVER]
        )

    async def async_step_proxy(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the proxy mode setup."""
        errors: dict[str, str] = {}

        if user_input is not None:
            port = user_input[CONF_PORT]
            password = user_input[CONF_PASSWORD]
            panel_ip = user_input.get(CONF_PANEL_IP, "").strip()
            user_input[CONF_UPSTREAM_HOST] = user_input[CONF_UPSTREAM_HOST].strip()

            if not 1 <= port <= 65535:
                errors[CONF_PORT] = "invalid_port"
            if not 1 <= user_input[CONF_UPSTREAM_PORT] <= 65535:
                errors[CONF_UPSTREAM_PORT] = "invalid_port"
            if not (password.isascii() and password.isdigit() and 4 <= len(password) <= 6):
                errors[CONF_PASSWORD] = "invalid_password"
            if panel_ip:
                try:
                    user_input[CONF_PANEL_IP] = str(IPv4Address(panel_ip))
                except ValueError:
                    errors[CONF_PANEL_IP] = "invalid_ip"
            else:
                user_input.pop(CONF_PANEL_IP, None)

            if not errors:
                await self.async_set_unique_id(f"amt_server_{port}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"AMT proxy (porta {port})",
                    data={**user_input, CONF_MODE: MODE_PROXY},
                )

        return self.async_show_form(
            step_id="proxy",
            data_schema=self.add_suggested_values_to_schema(
                STEP_PROXY_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_server(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the server mode setup."""
        errors: dict[str, str] = {}

        if user_input is not None:
            port = user_input[CONF_PORT]
            password = user_input[CONF_PASSWORD]

            # Validate port
            if not 1 <= port <= 65535:
                errors["port"] = "invalid_port"
            elif len(password) < 4:
                errors["password"] = "invalid_password"
            else:
                # Check if port is already configured
                await self.async_set_unique_id(f"amt_server_{port}")
                self._abort_if_unique_id_configured()

                # Add default scan interval
                user_input[CONF_SCAN_INTERVAL] = DEFAULT_SCAN_INTERVAL

                return self.async_create_entry(
                    title=f"AMT (porta {port})",
                    data=user_input,
                )

        return self.async_show_form(
            step_id="server",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
            description_placeholders={
                "default_port": str(DEFAULT_PORT),
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Get the options flow for this handler."""
        return AMTOptionsFlow(config_entry)


class AMTOptionsFlow(OptionsFlow):
    """Handle options flow for Intelbras AMT."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        is_proxy = self._config_entry.data.get(CONF_MODE) == MODE_PROXY
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=self._config_entry.options.get(
                            CONF_SCAN_INTERVAL,
                            self._config_entry.data.get(
                                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                            ),
                        ),
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=0, max=300)
                        if is_proxy
                        else vol.Range(min=1, max=60),
                    ),
                }
            ),
        )
