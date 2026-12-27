"""Event entity for Intelbras AMT integration (proxy mode)."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, ENTITY_PREFIX
from .coordinator import AMTCoordinator
from .proxy import EVENT_TYPES, PanelEvent


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the event entity from a config entry."""
    coordinator: AMTCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    if coordinator.is_proxy:
        async_add_entities([AMTPanelEvent(coordinator, entry)])


class AMTPanelEvent(EventEntity):
    """Last Contact ID event reported by the panel."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_name = "Evento"
    _attr_event_types = EVENT_TYPES

    def __init__(self, coordinator: AMTCoordinator, entry: ConfigEntry) -> None:
        """Initialize the event entity."""
        self._coordinator = coordinator
        self._attr_unique_id = f"{entry.entry_id}_event"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"{ENTITY_PREFIX.upper()} (porta {entry.data[CONF_PORT]})",
            manufacturer="Intelbras",
        )

    async def async_added_to_hass(self) -> None:
        """Start listening to panel events."""
        self._coordinator.event_listeners.append(self._handle_event)
        self.async_on_remove(
            lambda: self._coordinator.event_listeners.remove(self._handle_event)
        )

    @callback
    def _handle_event(self, event: PanelEvent) -> None:
        attributes = event.as_dict()
        self._trigger_event(attributes.pop("type"), attributes)
        self.async_write_ha_state()
