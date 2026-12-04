"""The Reframed Art integration."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, Event, HomeAssistant

from .const import CARD_FILENAME, CARD_RESOURCE_URL, CARD_URL, DOMAIN, PLATFORMS
from .http_api import async_register_views
from .manager import ReframedArtManager

_LOGGER = logging.getLogger(__name__)


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Serve reframed-art-card.js and register/update it as a Lovelace module resource."""
    js_file = Path(__file__).parent / "www" / CARD_FILENAME
    if not await hass.async_add_executor_job(js_file.exists):
        _LOGGER.warning("Reframed Art card JS not found at %s", js_file)
        return

    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(js_file), cache_headers=False)]
    )

    async def _register_resource(_event: Event | None = None) -> None:
        try:
            lovelace_data = hass.data.get("lovelace")
            resources = getattr(lovelace_data, "resources", None)
            if (
                resources is None
                or not hasattr(resources, "async_create_item")
                or not hasattr(resources, "async_update_item")
            ):
                return
            await resources.async_get_info()
            existing = list(resources.async_items())
            match = next(
                (r for r in existing if str(r.get("url", "")).split("?")[0] == CARD_URL),
                None,
            )
            if match is None:
                await resources.async_create_item(
                    {"res_type": "module", "url": CARD_RESOURCE_URL}
                )
                _LOGGER.info("Registered %s as Lovelace module resource", CARD_RESOURCE_URL)
            elif match.get("url") != CARD_RESOURCE_URL:
                await resources.async_update_item(
                    match["id"], {"res_type": "module", "url": CARD_RESOURCE_URL}
                )
                _LOGGER.info("Updated Lovelace resource URL to %s", CARD_RESOURCE_URL)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not register Lovelace resource %s: %s", CARD_URL, err)

    if hass.state is CoreState.running:
        await _register_resource()
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _register_resource)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry when options are updated via OptionsFlow."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up HTTP views and frontend card once."""
    hass.data.setdefault(DOMAIN, {})
    if not hass.data[DOMAIN].get("_http_registered"):
        async_register_views(hass)
        await _async_register_frontend(hass)
        hass.data[DOMAIN]["_http_registered"] = True
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Reframed Art from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    if not hass.data[DOMAIN].get("_http_registered"):
        async_register_views(hass)
        await _async_register_frontend(hass)
        hass.data[DOMAIN]["_http_registered"] = True

    manager = ReframedArtManager(hass, entry)
    await manager.async_start()
    hass.data[DOMAIN][entry.entry_id] = manager

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Reframed Art config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    manager: ReframedArtManager | None = hass.data[DOMAIN].pop(entry.entry_id, None)
    if manager:
        await manager.async_stop()
    return unload_ok
