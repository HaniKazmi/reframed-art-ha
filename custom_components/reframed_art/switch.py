"""Switch platform for Reframed Art."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import ReframedArtEntity
from .manager import ReframedArtManager


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    manager: ReframedArtManager = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            ReframedSlideshowSwitch(manager),
            ReframedShuffleSwitch(manager),
        ]
    )


class ReframedSlideshowSwitch(ReframedArtEntity, SwitchEntity):
    """Enable or disable the rotating-slot Reframed Art slideshow."""

    _attr_name = "Slideshow"
    _attr_icon = "mdi:play-box-multiple"

    def __init__(self, manager: ReframedArtManager) -> None:
        super().__init__(manager, "slideshow")

    @property
    def is_on(self) -> bool:
        return self._manager.slideshow_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._manager.async_set_slideshow(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._manager.async_set_slideshow(False)


class ReframedShuffleSwitch(ReframedArtEntity, SwitchEntity):
    """Toggle shuffle mode for the Reframed Art slideshow."""

    _attr_name = "Shuffle"
    _attr_icon = "mdi:shuffle-variant"

    def __init__(self, manager: ReframedArtManager) -> None:
        super().__init__(manager, "shuffle")

    @property
    def is_on(self) -> bool:
        return self._manager.shuffle

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._manager.async_set_shuffle(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._manager.async_set_shuffle(False)
