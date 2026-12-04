"""Button platform for Reframed Art."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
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
    async_add_entities([ReframedNextButton(manager)])


class ReframedNextButton(ReframedArtEntity, ButtonEntity):
    """Advance immediately to the next artwork in the active playlist."""

    _attr_name = "Next artwork"
    _attr_icon = "mdi:skip-next"

    def __init__(self, manager: ReframedArtManager) -> None:
        super().__init__(manager, "next")

    async def async_press(self) -> None:
        await self._manager.async_next(wake=False)
