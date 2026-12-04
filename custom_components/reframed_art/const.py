"""Constants for the Reframed Art integration."""

from __future__ import annotations

DOMAIN = "reframed_art"
VERSION = "1.3.1"

STORAGE_KEY = "reframed_art"
STORAGE_VERSION = 1

CONF_TV_ENTITY = "tv_entity"
CONF_ART_MODE_SWITCH = "art_mode_switch"
CONF_DEFAULT_MATTE = "default_matte"

DEFAULT_TV_ENTITY = "media_player.living_room_samsung_tv"
DEFAULT_ART_MODE_SWITCH = "switch.living_room_samsung_tv_art_mode"
DEFAULT_MATTE = "none"
DEFAULT_PLAYLIST_NAME = "My Slideshow"
DEFAULT_INTERVAL = "1 hour"

INTERVALS: dict[str, int] = {
    "5 min": 300,
    "15 min": 900,
    "30 min": 1800,
    "1 hour": 3600,
    "3 hours": 10800,
    "6 hours": 21600,
    "12 hours": 43200,
    "Daily": 86400,
}

MATTES: list[str] = [
    "none",
    "shadowbox_polar",
    "shadowbox_warm",
    "shadowbox_black",
    "modern_polar",
    "modern_warm",
    "modern_neutral",
    "modernthin_polar",
    "flexible_polar",
]

CARD_FILENAME = "reframed-art-card.js"
CARD_URL = f"/api/{DOMAIN}/{CARD_FILENAME}"
CARD_RESOURCE_URL = f"{CARD_URL}?v={VERSION}"

PLATFORMS: list[str] = ["switch", "select", "button", "sensor"]

CACHE_MAX_FILES = 60
TV_POOL_MIN_SLOTS = 10
TV_POOL_MAX_SLOTS = 50
