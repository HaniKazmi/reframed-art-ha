"""Authenticated HTTP endpoints for the Reframed Art Lovelace cards."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .manager import ReframedArtManager

_LOGGER = logging.getLogger(__name__)


def _get_manager(hass: HomeAssistant) -> ReframedArtManager | None:
    entries = hass.data.get(DOMAIN, {})
    for val in entries.values():
        if isinstance(val, ReframedArtManager):
            return val
    return None


class _BaseReframedView(HomeAssistantView):
    """Base view resolving the active ReframedArtManager."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    def _manager(self) -> ReframedArtManager | None:
        return _get_manager(self._hass)


class ReframedStateView(_BaseReframedView):
    url = f"/api/{DOMAIN}/state"
    name = f"api:{DOMAIN}:state"

    async def get(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        return self.json(mgr.get_state_payload())


class ReframedCollectionsView(_BaseReframedView):
    url = f"/api/{DOMAIN}/collections"
    name = f"api:{DOMAIN}:collections"

    async def get(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        force = request.query.get("force") == "1"
        try:
            items = await mgr.catalog.async_get_collections(force=force)
            return self.json({"collections": items})
        except Exception as err:  # noqa: BLE001
            return self.json_message(f"Failed to load collections: {err}", 502)


class ReframedArtistsView(_BaseReframedView):
    url = f"/api/{DOMAIN}/artists"
    name = f"api:{DOMAIN}:artists"

    async def get(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        force = request.query.get("force") == "1"
        try:
            items = await mgr.catalog.async_get_artists(force=force)
            return self.json({"artists": items})
        except Exception as err:  # noqa: BLE001
            return self.json_message(f"Failed to load artists: {err}", 502)


class ReframedBrowseView(_BaseReframedView):
    url = f"/api/{DOMAIN}/browse"
    name = f"api:{DOMAIN}:browse"

    async def get(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        path = request.query.get("path", "/recent").strip()
        include_portrait = request.query.get("portrait") == "1"
        force = request.query.get("force") == "1"
        try:
            artworks = await mgr.catalog.async_get_page_artworks(
                path,
                include_portrait=include_portrait,
                force=force,
            )
            return self.json({"path": path, "artworks": artworks})
        except ValueError as err:
            return self.json_message(str(err), 400)
        except Exception as err:  # noqa: BLE001
            return self.json_message(f"Failed to browse {path}: {err}", 502)


class ReframedSearchView(_BaseReframedView):
    url = f"/api/{DOMAIN}/search"
    name = f"api:{DOMAIN}:search"

    async def get(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        query = request.query.get("q", "").strip()
        try:
            limit = min(40, max(1, int(request.query.get("limit", "24"))))
        except ValueError:
            limit = 24
        try:
            res = await mgr.catalog.async_search(query, limit=limit)
            return self.json(res)
        except Exception as err:  # noqa: BLE001
            return self.json_message(f"Search failed: {err}", 502)


class WallhavenBrowseView(_BaseReframedView):
    url = f"/api/{DOMAIN}/wallhaven"
    name = f"api:{DOMAIN}:wallhaven"

    async def get(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        query = request.query.get("q", "").strip()
        sorting = request.query.get("sorting", "toplist").strip()
        top_range = request.query.get("topRange", "1y").strip()
        categories = request.query.get("categories", "100").strip()
        try:
            page = int(request.query.get("page", "1"))
        except ValueError:
            page = 1
        try:
            res = await mgr.catalog.async_wallhaven_search(
                query=query,
                sorting=sorting,
                top_range=top_range,
                categories=categories,
                page=page,
            )
            return self.json(res)
        except Exception as err:  # noqa: BLE001
            return self.json_message(f"Wallhaven request failed: {err}", 502)


class FrameArtHubBrowseView(_BaseReframedView):
    url = f"/api/{DOMAIN}/framearthub"
    name = f"api:{DOMAIN}:framearthub"

    async def get(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        query = request.query.get("q", "").strip()
        cat_raw = request.query.get("category", "").strip()
        category_id = int(cat_raw) if cat_raw.isdigit() else None
        try:
            page = int(request.query.get("page", "1"))
        except ValueError:
            page = 1
        try:
            res = await mgr.catalog.async_framearthub_browse(
                category_id=category_id,
                query=query,
                page=page,
            )
            return self.json(res)
        except Exception as err:  # noqa: BLE001
            return self.json_message(f"Frame Art Hub request failed: {err}", 502)


class ReframedPlaylistView(_BaseReframedView):
    url = f"/api/{DOMAIN}/playlist"
    name = f"api:{DOMAIN}:playlist"

    async def post(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        try:
            body: dict[str, Any] = await request.json()
        except Exception:  # noqa: BLE001
            return self.json_message("Invalid JSON body", 400)

        action = body.get("action")
        try:
            if action == "create":
                await mgr.async_create_playlist(str(body.get("name", "")))
            elif action == "rename":
                await mgr.async_rename_playlist(
                    str(body.get("old_name", "")),
                    str(body.get("new_name", "")),
                )
            elif action == "delete":
                await mgr.async_delete_playlist(str(body.get("name", "")))
            elif action == "select":
                await mgr.async_select_playlist(str(body.get("name", "")))
            elif action == "add_item":
                playlist = str(body.get("playlist") or mgr.active_playlist)
                await mgr.async_add_items(playlist, [body["item"]])
            elif action == "add_many":
                playlist = str(body.get("playlist") or mgr.active_playlist)
                await mgr.async_add_items(playlist, list(body.get("items") or []))
            elif action == "remove_item":
                playlist = str(body.get("playlist") or mgr.active_playlist)
                await mgr.async_remove_item(playlist, str(body.get("r2_key", "")))
            elif action == "clear":
                playlist = str(body.get("playlist") or mgr.active_playlist)
                await mgr.async_clear_playlist(playlist)
            elif action == "reorder":
                playlist = str(body.get("playlist") or mgr.active_playlist)
                await mgr.async_reorder_item(
                    playlist,
                    str(body.get("r2_key", "")),
                    int(body.get("direction", 0)),
                )
            else:
                return self.json_message(f"Unknown action: {action}", 400)
        except (KeyError, ValueError) as err:
            return self.json_message(str(err), 400)

        return self.json(mgr.get_state_payload())


class ReframedControlView(_BaseReframedView):
    url = f"/api/{DOMAIN}/control"
    name = f"api:{DOMAIN}:control"

    async def post(self, request: web.Request) -> web.Response:
        mgr = self._manager()
        if not mgr:
            return self.json_message("Reframed Art not configured", 503)
        try:
            body: dict[str, Any] = await request.json()
        except Exception:  # noqa: BLE001
            return self.json_message("Invalid JSON body", 400)

        action = body.get("action")
        try:
            if action == "set_slideshow":
                await mgr.async_set_slideshow(bool(body.get("enabled")))
                return self.json(mgr.get_state_payload())
            if action == "set_shuffle":
                await mgr.async_set_shuffle(bool(body.get("enabled")))
                return self.json(mgr.get_state_payload())
            if action == "set_interval":
                await mgr.async_set_interval(str(body.get("interval", "")))
                return self.json(mgr.get_state_payload())
            if action == "set_matte":
                await mgr.async_set_matte(str(body.get("matte_id", "none")))
                return self.json(mgr.get_state_payload())
            if action == "next":
                wake = bool(body.get("wake", True))
                res = await mgr.async_next(wake=wake)
                return self.json({"result": res, "state": mgr.get_state_payload()})
            if action == "show_now":
                wake = bool(body.get("wake", True))
                res = await mgr.async_show_artwork(body["item"], wake=wake)
                return self.json({"result": res, "state": mgr.get_state_payload()})
            if action == "cleanup_slot":
                res = await mgr.async_cleanup_managed_slot()
                return self.json({"result": res, "state": mgr.get_state_payload()})
            return self.json_message(f"Unknown action: {action}", 400)
        except (KeyError, ValueError) as err:
            return self.json_message(str(err), 400)
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("Reframed control action '%s' failed", action)
            return self.json_message(str(err), 500)


def async_register_views(hass: HomeAssistant) -> None:
    """Register all Reframed Art HTTP views."""
    hass.http.register_view(ReframedStateView(hass))
    hass.http.register_view(ReframedCollectionsView(hass))
    hass.http.register_view(ReframedArtistsView(hass))
    hass.http.register_view(ReframedBrowseView(hass))
    hass.http.register_view(ReframedSearchView(hass))
    hass.http.register_view(WallhavenBrowseView(hass))
    hass.http.register_view(FrameArtHubBrowseView(hass))
    hass.http.register_view(ReframedPlaylistView(hass))
    hass.http.register_view(ReframedControlView(hass))
