"""Base entity class for Reframed Art."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, VERSION
from .manager import ReframedArtManager


class ReframedArtEntity(Entity):
    """Shared base entity wired to ReframedArtManager notifications."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: ReframedArtManager, key: str) -> None:
        self._manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}_{key}"
        self._unsub: Callable[[], None] | None = None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._manager.entry.entry_id)},
            name="Reframed Art",
            manufacturer="Reframed Gallery",
            model="Rotating Art Mode Slideshow",
            sw_version=VERSION,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        self._unsub = self._manager.add_listener(self._handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()
