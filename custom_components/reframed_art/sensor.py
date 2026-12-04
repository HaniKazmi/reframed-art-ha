"""Sensor platform for Reframed Art."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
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
    async_add_entities([ReframedCurrentSensor(manager)])


class ReframedCurrentSensor(ReframedArtEntity, SensorEntity):
    """Current artwork and slideshow metadata sensor."""

    _attr_name = "Current artwork"
    _attr_icon = "mdi:image-frame"

    def __init__(self, manager: ReframedArtManager) -> None:
        super().__init__(manager, "current")

    @property
    def native_value(self) -> str:
        art = self._manager.current_artwork
        if not art:
            return "Idle"
        title = art.get("title") or "Untitled"
        artist = art.get("artist") or ""
        val = f"{title} — {artist}" if artist else title
        return val if len(val) <= 255 else f"{val[:254]}…"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        art = self._manager.current_artwork or {}
        active = self._manager.active_playlist
        items = self._manager.playlists.get(active, [])
        return {
            "title": art.get("title"),
            "artist": art.get("artist"),
            "thumb_url": art.get("thumb_url"),
            "r2_key": art.get("r2_key"),
            "playlist": active,
            "playlist_count": len(items),
            "playlist_names": list(self._manager.playlists.keys()),
            "managed_content_id": self._manager.managed_content_id,
            "managed_slot_count": len(self._manager.managed_slots),
            "tv_pool_limit": self._manager.tv_pool_limit,
            "tv_art_mode_on": self._manager.is_art_mode_on(),
            "slideshow_paused_by_tv": (
                self._manager.slideshow_enabled and not self._manager.is_art_mode_on()
            ),
            "next_rotation_at": self._manager.next_rotation_at,
            "busy": self._manager.is_busy,
            "last_error": self._manager.last_error,
        }
