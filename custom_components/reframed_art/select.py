"""Select platform for Reframed Art."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, INTERVALS, MATTES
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
            ReframedPlaylistSelect(manager),
            ReframedIntervalSelect(manager),
            ReframedMatteSelect(manager),
        ]
    )


class ReframedPlaylistSelect(ReframedArtEntity, SelectEntity):
    """Select the active curated Reframed Art playlist."""

    _attr_name = "Playlist"
    _attr_icon = "mdi:playlist-play"

    def __init__(self, manager: ReframedArtManager) -> None:
        super().__init__(manager, "playlist")

    @property
    def options(self) -> list[str]:
        return list(self._manager.playlists.keys())

    @property
    def current_option(self) -> str:
        return self._manager.active_playlist

    async def async_select_option(self, option: str) -> None:
        await self._manager.async_select_playlist(option)


class ReframedIntervalSelect(ReframedArtEntity, SelectEntity):
    """Select how often the slideshow rotates to a new artwork."""

    _attr_name = "Interval"
    _attr_icon = "mdi:timer-outline"

    def __init__(self, manager: ReframedArtManager) -> None:
        super().__init__(manager, "interval")

    @property
    def options(self) -> list[str]:
        return list(INTERVALS.keys())

    @property
    def current_option(self) -> str:
        return self._manager.interval

    async def async_select_option(self, option: str) -> None:
        await self._manager.async_set_interval(option)


class ReframedMatteSelect(ReframedArtEntity, SelectEntity):
    """Select the matte style applied when uploading rotating artworks."""

    _attr_name = "Matte"
    _attr_icon = "mdi:border-outside"

    def __init__(self, manager: ReframedArtManager) -> None:
        super().__init__(manager, "matte")

    @property
    def options(self) -> list[str]:
        cur = self._manager.matte_id
        opts = list(MATTES)
        if cur and cur not in opts:
            opts.append(cur)
        return opts

    @property
    def current_option(self) -> str:
        return self._manager.matte_id

    async def async_select_option(self, option: str) -> None:
        await self._manager.async_set_matte(option)
