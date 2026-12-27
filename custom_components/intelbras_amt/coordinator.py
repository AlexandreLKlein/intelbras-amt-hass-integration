"""DataUpdateCoordinator for Intelbras AMT integration."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .proxy import AMTProxy, PanelEvent
from .server import AMTServer, AMTServerError
from .const import (
    DATA_CONNECTED,
    DATA_ZONES_OPEN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_BUS_NAME,
    MAX_PARTITIONS,
    MAX_PARTITIONS_PROXY,
    MAX_PGMS,
    MAX_PGMS_PROXY,
)

_LOGGER = logging.getLogger(__name__)


class AMTCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator for AMT alarm panel data."""

    def __init__(
        self,
        hass: HomeAssistant,
        server: AMTServer,
        scan_interval: int = DEFAULT_SCAN_INTERVAL,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval) if scan_interval else None,
        )
        self.server = server
        self._last_data: dict[str, Any] = {DATA_CONNECTED: False}

        self.is_proxy = isinstance(server, AMTProxy)
        self.max_partitions = MAX_PARTITIONS_PROXY if self.is_proxy else MAX_PARTITIONS
        self.max_pgms = MAX_PGMS_PROXY if self.is_proxy else MAX_PGMS
        # Value of binary data not received yet: unknown in proxy mode
        self.missing: bool | None = None if self.is_proxy else False
        self.event_listeners: list[Callable[[PanelEvent], None]] = []
        if isinstance(server, AMTProxy):
            self.data = self._last_data = server.initial_status
            server.set_callbacks(self._handle_push, self._handle_event)

    @callback
    def _handle_push(self, data: dict[str, Any], refresh_wanted: bool) -> None:
        """Publish a state the proxy saw, and confirm it with the panel."""
        self._last_data = data
        self.async_set_updated_data(data)
        if refresh_wanted:
            self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _handle_event(self, event: PanelEvent) -> None:
        """Publish a Contact ID event."""
        self.hass.bus.async_fire(EVENT_BUS_NAME, event.as_dict())
        for listener in self.event_listeners:
            listener(event)

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from AMT alarm panel."""
        try:
            if not self.server.connected:
                _LOGGER.debug("Panel not connected, waiting for connection...")
                # Return last known data with connected=False
                self._last_data[DATA_CONNECTED] = False
                return self._last_data

            data = await self.server.get_status()
            self._last_data = data
            return data

        except AMTServerError as err:
            _LOGGER.warning("Error communicating with AMT: %s", err)
            # Return last known data with connected=False
            self._last_data[DATA_CONNECTED] = False
            raise UpdateFailed(f"Error communicating with AMT: {err}") from err

    async def async_shutdown(self) -> None:
        """Shutdown the coordinator."""
        await self.server.stop()

    async def async_arm(self, code: str | None = None) -> None:
        """Arm the alarm panel."""
        await self.server.arm(code)
        await self.async_request_refresh()

    async def async_disarm(self, code: str | None = None) -> None:
        """Disarm the alarm panel."""
        await self.server.disarm(code)
        await self.async_request_refresh()

    async def async_arm_stay(self, code: str | None = None) -> None:
        """Arm in stay mode."""
        await self.server.arm_stay(code)
        await self.async_request_refresh()

    async def async_arm_partition(self, partition: str, code: str | None = None) -> None:
        """Arm a specific partition."""
        await self.server.arm_partition(partition, code)
        await self.async_request_refresh()

    async def async_arm_stay_partition(self, partition: str, code: str | None = None) -> None:
        """Arm a specific partition in stay mode."""
        await self.server.arm_stay_partition(partition, code)
        await self.async_request_refresh()

    async def async_disarm_partition(self, partition: str, code: str | None = None) -> None:
        """Disarm a specific partition."""
        await self.server.disarm_partition(partition, code)
        await self.async_request_refresh()

    async def async_activate_pgm(self, pgm_number: int) -> None:
        """Activate a PGM output."""
        await self.server.activate_pgm(pgm_number)
        await self.async_request_refresh()

    async def async_deactivate_pgm(self, pgm_number: int) -> None:
        """Deactivate a PGM output."""
        await self.server.deactivate_pgm(pgm_number)
        await self.async_request_refresh()

    async def async_bypass_open_zones(self) -> None:
        """Bypass all currently open zones."""
        if self.data and DATA_CONNECTED in self.data:
            open_zones = self.data.get(DATA_ZONES_OPEN, [])
            await self.server.bypass_open_zones(open_zones)
            await self.async_request_refresh()

    async def async_siren_on(self) -> None:
        """Turn siren on."""
        await self.server.siren_on()
        await self.async_request_refresh()

    async def async_siren_off(self) -> None:
        """Turn siren off."""
        await self.server.siren_off()
        await self.async_request_refresh()
