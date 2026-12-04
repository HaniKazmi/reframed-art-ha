"""Core playlist storage, cache, and rotating-slot slideshow engine."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
from pathlib import Path
import random
import tempfile
from typing import Any

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
)
from homeassistant.helpers.storage import Store

from .catalog import ReframedCatalog, build_urls
from .const import (
    CACHE_MAX_FILES,
    CONF_ART_MODE_SWITCH,
    CONF_DEFAULT_MATTE,
    CONF_TV_ENTITY,
    DEFAULT_ART_MODE_SWITCH,
    DEFAULT_INTERVAL,
    DEFAULT_MATTE,
    DEFAULT_PLAYLIST_NAME,
    DEFAULT_TV_ENTITY,
    INTERVALS,
    MATTES,
    STORAGE_KEY,
    STORAGE_VERSION,
    TV_POOL_MAX_SLOTS,
    TV_POOL_MIN_SLOTS,
)

_LOGGER = logging.getLogger(__name__)

MAX_DELETE_RETRIES = 5
MAX_IMAGE_BYTES = 30 * 1024 * 1024
_TV_PERSONAL_CATEGORY_ID = "MY-C0002"
_UNSET = object()


def _default_state(default_matte: str) -> dict[str, Any]:
    return {
        "playlists": {DEFAULT_PLAYLIST_NAME: []},
        "active_playlist": DEFAULT_PLAYLIST_NAME,
        "slideshow_enabled": False,
        "interval": DEFAULT_INTERVAL,
        "shuffle": True,
        "matte_id": default_matte,
        "current_index": -1,
        "current_artwork": None,
        "managed_content_id": None,
        "managed_slots": {},
        "pending_delete_ids": [],
        "last_rotated_at": None,
    }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ReframedArtManager:
    """Manages playlists, rotating TV slots, scheduling, and entity notifications."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.catalog = ReframedCatalog(hass)
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, Any] = _default_state(self.default_matte)
        self._listeners: list[Callable[[], None]] = []
        self._rotate_lock = asyncio.Lock()
        self._unsub_timer: Callable[[], None] | None = None
        self._unsub_art_mode: Callable[[], None] | None = None
        self._unsub_resume: Callable[[], None] | None = None
        self._unsub_delete: Callable[[], None] | None = None
        self._prefetch_task: asyncio.Task[None] | None = None
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._stopped: bool = False
        self._prefetched_key: str | None = None
        self._inflight_downloads: dict[str, asyncio.Task[tuple[Path, str]]] = {}
        self._next_rotation_at: datetime | None = None
        self._busy: bool = False
        self._last_error: str | None = None
        self._delete_retry_counts: dict[str, int] = {}
        self._cache_dir = Path(hass.config.path(".reframed_art_cache"))

    @property
    def tv_entity(self) -> str:
        return self.entry.options.get(
            CONF_TV_ENTITY,
            self.entry.data.get(CONF_TV_ENTITY, DEFAULT_TV_ENTITY),
        )

    @property
    def art_mode_switch(self) -> str:
        return self.entry.options.get(
            CONF_ART_MODE_SWITCH,
            self.entry.data.get(CONF_ART_MODE_SWITCH, DEFAULT_ART_MODE_SWITCH),
        )

    @property
    def default_matte(self) -> str:
        return self.entry.options.get(
            CONF_DEFAULT_MATTE,
            self.entry.data.get(CONF_DEFAULT_MATTE, DEFAULT_MATTE),
        )

    @property
    def playlists(self) -> dict[str, list[dict[str, Any]]]:
        return self._data["playlists"]

    @property
    def active_playlist(self) -> str:
        return self._data["active_playlist"]

    @property
    def slideshow_enabled(self) -> bool:
        return bool(self._data["slideshow_enabled"])

    @property
    def interval(self) -> str:
        return self._data["interval"]

    @property
    def shuffle(self) -> bool:
        return bool(self._data["shuffle"])

    @property
    def matte_id(self) -> str:
        return self._data.get("matte_id") or self.default_matte

    @property
    def current_artwork(self) -> dict[str, Any] | None:
        return self._data.get("current_artwork")

    @property
    def managed_content_id(self) -> str | None:
        return self._data.get("managed_content_id")

    @property
    def managed_slots(self) -> dict[str, dict[str, Any]]:
        slots = self._data.get("managed_slots")
        if not isinstance(slots, dict):
            slots = {}
            self._data["managed_slots"] = slots
        return slots

    @property
    def tv_pool_limit(self) -> int:
        """Dynamic TV slot cache size: matches active playlist length within bounds."""
        active_len = len(self.playlists.get(self.active_playlist, []))
        return min(TV_POOL_MAX_SLOTS, max(TV_POOL_MIN_SLOTS, active_len))

    @property
    def is_busy(self) -> bool:
        return self._busy

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def next_rotation_at(self) -> str | None:
        return self._next_rotation_at.isoformat() if self._next_rotation_at else None

    def is_art_mode_on(self) -> bool:
        """Return True if the target Samsung TV is currently in Art Mode."""
        sw = self.hass.states.get(self.art_mode_switch)
        if sw is not None:
            return sw.state == "on"
        tv = self.hass.states.get(self.tv_entity)
        return bool(tv and tv.attributes.get("art_mode_status") == "on")

    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Register an entity update callback."""
        self._listeners.append(cb)

        def _remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _remove

    def _notify(self) -> None:
        if self._stopped:
            return
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Reframed Art listener error")

    async def async_start(self) -> None:
        """Load persisted playlists/state and arm scheduler + Art Mode listener."""
        self._stopped = False
        saved = await self._store.async_load()
        if isinstance(saved, dict):
            merged = _default_state(self.default_matte)
            merged.update(saved)
            if not merged.get("playlists"):
                merged["playlists"] = {DEFAULT_PLAYLIST_NAME: []}
            if merged.get("active_playlist") not in merged["playlists"]:
                merged["active_playlist"] = next(iter(merged["playlists"]))
            if merged.get("interval") not in INTERVALS:
                merged["interval"] = DEFAULT_INTERVAL
            migrated = False
            if not isinstance(merged.get("managed_slots"), dict):
                merged["managed_slots"] = {}
                migrated = True
            # Adopt any existing single managed slot into the LRU pool on upgrade
            cur_id = merged.get("managed_content_id")
            cur_art = merged.get("current_artwork")
            if (
                cur_id
                and isinstance(cur_art, dict)
                and cur_art.get("r2_key")
                and cur_art["r2_key"] not in merged["managed_slots"]
            ):
                merged["managed_slots"][cur_art["r2_key"]] = {
                    "content_id": str(cur_id),
                    "matte_id": merged.get("matte_id") or self.default_matte,
                    "last_used": merged.get("last_rotated_at") or _now_iso(),
                }
                migrated = True
            self._data = merged
            if migrated:
                await self._async_save()
        else:
            self._data = _default_state(self.default_matte)
            await self._async_save()

        await self.hass.async_add_executor_job(
            lambda: self._cache_dir.mkdir(parents=True, exist_ok=True)
        )

        watched_entities = list(
            dict.fromkeys(e for e in (self.art_mode_switch, self.tv_entity) if e)
        )
        self._unsub_art_mode = async_track_state_change_event(
            self.hass,
            watched_entities,
            self._handle_art_mode_change,
        )
        self._reschedule_timer()
        if self._data.get("pending_delete_ids"):
            self._schedule_background_delete(delay=10.0)
        self._schedule_prefetch()
        self._notify()

    def _create_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any] | None:
        """Spawn a tracked background task unless the manager has been stopped."""
        if self._stopped:
            coro.close()
            return None
        task = self.hass.async_create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def async_stop(self) -> None:
        """Cancel timers, background tasks, downloads, and state listeners."""
        self._stopped = True
        for attr in ("_unsub_timer", "_unsub_art_mode", "_unsub_resume", "_unsub_delete"):
            unsub = getattr(self, attr, None)
            if unsub:
                unsub()
                setattr(self, attr, None)
        tasks_to_cancel: set[asyncio.Task[Any]] = set()
        if self._prefetch_task and not self._prefetch_task.done():
            self._prefetch_task.cancel()
            tasks_to_cancel.add(self._prefetch_task)
        self._prefetch_task = None
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
                tasks_to_cancel.add(task)
        self._background_tasks.clear()
        for task in list(self._inflight_downloads.values()):
            if not task.done():
                task.cancel()
                tasks_to_cancel.add(task)
        self._inflight_downloads.clear()
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)
        self._next_rotation_at = None

    async def _async_save(self) -> None:
        if self._stopped:
            return
        await self._store.async_save(self._data)

    @callback
    def _handle_art_mode_change(self, event: Event) -> None:
        """React to Art Mode / TV state changes: refresh state, drain deletes, catch up overdue."""
        if self._stopped:
            return
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")

        if entity_id == self.art_mode_switch:
            new_on = bool(new_state and new_state.state == "on")
            old_on = bool(old_state and old_state.state == "on")
        else:
            # tv_entity changed: drain pending deletes when TV comes online,
            # and handle Art Mode fallback when no dedicated art_mode_switch exists.
            tv_came_on = bool(new_state and new_state.state == "on") and not bool(
                old_state and old_state.state == "on"
            )
            if tv_came_on and self._data.get("pending_delete_ids"):
                self._schedule_background_delete(delay=15.0)
            if self.hass.states.get(self.art_mode_switch) is not None:
                return
            new_on = bool(
                new_state and new_state.attributes.get("art_mode_status") == "on"
            )
            old_on = bool(
                old_state and old_state.attributes.get("art_mode_status") == "on"
            )

        if new_on != old_on:
            self._notify()
        if not new_on or old_on:
            return
        # Drain any pending old slots that couldn't be deleted while the TV was off
        if self._data.get("pending_delete_ids"):
            self._schedule_background_delete(delay=15.0)
        if not self.slideshow_enabled:
            return
        items = self.playlists.get(self.active_playlist, [])
        if not items:
            return

        # Check if overdue (or never rotated)
        overdue = True
        last_iso = self._data.get("last_rotated_at")
        if last_iso:
            try:
                last_dt = datetime.fromisoformat(last_iso)
                elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
                overdue = elapsed >= INTERVALS.get(self.interval, 3600)
            except ValueError:
                overdue = True

        if overdue:
            if self._unsub_resume:
                self._unsub_resume()
                self._unsub_resume = None
            # Give the TV's Art Mode 6 seconds to settle before swapping
            self._unsub_resume = async_call_later(
                self.hass,
                6.0,
                self._on_resume_tick,
            )

    @callback
    def _cancel_timers(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        if self._unsub_resume:
            self._unsub_resume()
            self._unsub_resume = None

    @callback
    def _reschedule_timer(self) -> None:
        self._cancel_timers()
        self._next_rotation_at = None

        if self._stopped or not self.slideshow_enabled:
            return

        secs = INTERVALS.get(self.interval, 3600)
        self._next_rotation_at = datetime.now(timezone.utc) + timedelta(seconds=secs)
        self._unsub_timer = async_call_later(self.hass, secs, self._on_timer_tick)

    @callback
    def _on_timer_tick(self, _now: Any) -> None:
        self._unsub_timer = None
        self._cancel_timers()
        self._create_task(self._async_timer_rotate())

    @callback
    def _on_resume_tick(self, _now: Any) -> None:
        self._unsub_resume = None
        self._cancel_timers()
        self._create_task(self._async_timer_rotate())

    async def _async_timer_rotate(self) -> None:
        """Execute a scheduled slideshow tick (never wakes TV)."""
        try:
            if not self._stopped and self.slideshow_enabled and self.is_art_mode_on():
                await self.async_next(wake=False)
        finally:
            if not self._stopped:
                self._reschedule_timer()
                self._notify()

    def get_state_payload(self) -> dict[str, Any]:
        """Return full JSON state for the Lovelace frontend."""
        return {
            "playlists": self.playlists,
            "active_playlist": self.active_playlist,
            "slideshow_enabled": self.slideshow_enabled,
            "interval": self.interval,
            "intervals": list(INTERVALS.keys()),
            "shuffle": self.shuffle,
            "matte_id": self.matte_id,
            "mattes": MATTES,
            "current_artwork": self.current_artwork,
            "managed_content_id": self.managed_content_id,
            "managed_slot_count": len(self.managed_slots),
            "cached_keys": list(self.managed_slots.keys()),
            "tv_pool_limit": self.tv_pool_limit,
            "pending_delete_count": len(self._data.get("pending_delete_ids", [])),
            "last_rotated_at": self._data.get("last_rotated_at"),
            "next_rotation_at": self.next_rotation_at,
            "is_busy": self._busy,
            "last_error": self._last_error,
            "tv_art_mode_on": self.is_art_mode_on(),
            "slideshow_paused_by_tv": self.slideshow_enabled and not self.is_art_mode_on(),
            "tv_entity": self.tv_entity,
            "art_mode_switch": self.art_mode_switch,
        }

    # --- Settings & Playlist mutations ---

    async def async_set_slideshow(self, enabled: bool) -> None:
        self._data["slideshow_enabled"] = bool(enabled)
        self._reschedule_timer()
        await self._async_save()
        self._notify()

    async def async_set_shuffle(self, enabled: bool) -> None:
        self._data["shuffle"] = bool(enabled)
        self._prefetched_key = None
        await self._async_save()
        self._schedule_prefetch()
        self._notify()

    async def async_set_interval(self, interval: str) -> None:
        if interval not in INTERVALS:
            raise ValueError(f"Unsupported interval: {interval}")
        self._data["interval"] = interval
        self._reschedule_timer()
        await self._async_save()
        self._notify()

    def _is_tv_service_ok(self, resp: Any) -> tuple[bool, str | None, bool]:
        """Inspect a samsungtv_smart service response -> (ok, reason, skipped)."""
        payload = resp.get(self.tv_entity) if isinstance(resp, dict) else resp
        if isinstance(payload, dict):
            if payload.get("skipped"):
                return False, str(payload.get("reason") or "TV is not in Art Mode"), True
            if payload.get("error"):
                return False, str(payload["error"]), False
            if "success" in payload:
                ok = bool(payload["success"])
                return (
                    ok,
                    None if ok else str(payload.get("reason") or "TV command failed"),
                    False,
                )
        return True, None, False

    async def _async_call_tv_service(
        self,
        service: str,
        service_data: dict[str, Any],
        *,
        timeout: float = 30.0,
    ) -> Any:
        """Call a samsungtv_smart service with a bounded timeout."""
        async with asyncio.timeout(timeout):
            return await self.hass.services.async_call(
                "samsungtv_smart",
                service,
                service_data,
                blocking=True,
                return_response=True,
            )

    async def _async_apply_matte_to_slot(self, content_id: str, matte_id: str) -> bool:
        """Apply a matte style to an uploaded TV slot; returns True only on success."""
        try:
            resp = await self._async_call_tv_service(
                "art_change_matte",
                {
                    "entity_id": self.tv_entity,
                    "content_id": content_id,
                    "matte_id": matte_id,
                    "wake": False,
                },
                timeout=20.0,
            )
            ok, reason, _ = self._is_tv_service_ok(resp)
            if not ok:
                _LOGGER.debug(
                    "Reframed Art: matte change rejected for %s: %s",
                    content_id,
                    reason,
                )
            return ok
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Reframed Art: matte change failed for %s: %s",
                content_id,
                err,
            )
            return False

    async def async_set_matte(self, matte_id: str) -> None:
        matte = (matte_id or DEFAULT_MATTE).strip()
        self._data["matte_id"] = matte
        await self._async_save()
        # Apply immediately to the currently displayed managed slot if Art Mode is on
        cur_id = self.managed_content_id
        if cur_id and self.is_art_mode_on() and not self._rotate_lock.locked():
            async with self._rotate_lock:
                if self.is_art_mode_on() and self.managed_content_id == cur_id:
                    applied = await self._async_apply_matte_to_slot(cur_id, matte)
                    if applied:
                        for slot in self.managed_slots.values():
                            if str(slot.get("content_id")) == str(cur_id):
                                slot["matte_id"] = matte
                        await self._async_save()
        self._notify()

    def _trim_tv_pool(self) -> None:
        """Evict excess managed TV slots if the dynamic pool limit shrank."""
        cur_r2 = (self.current_artwork or {}).get("r2_key")
        evicted = self._evict_excess_tv_slots(keep_r2_key=cur_r2)
        if not evicted:
            return
        pending = list(dict.fromkeys(list(self._data.get("pending_delete_ids", [])) + evicted))
        self._data["pending_delete_ids"] = pending
        self._schedule_background_delete(delay=25.0)

    async def async_select_playlist(self, name: str) -> None:
        if name not in self.playlists:
            raise ValueError(f"Unknown playlist: {name}")
        self._data["active_playlist"] = name
        self._data["current_index"] = -1
        self._prefetched_key = None
        await self._async_save()
        self._schedule_prefetch()
        self._notify()

    async def async_create_playlist(self, name: str) -> None:
        clean = name.strip()
        if not clean:
            raise ValueError("Playlist name cannot be empty")
        if clean in self.playlists:
            raise ValueError(f"Playlist '{clean}' already exists")
        self.playlists[clean] = []
        self._data["active_playlist"] = clean
        self._data["current_index"] = -1
        self._prefetched_key = None
        await self._async_save()
        self._notify()

    async def async_rename_playlist(self, old_name: str, new_name: str) -> None:
        clean = new_name.strip()
        if not clean:
            raise ValueError("New playlist name cannot be empty")
        if old_name not in self.playlists:
            raise ValueError(f"Unknown playlist: {old_name}")
        if clean != old_name and clean in self.playlists:
            raise ValueError(f"Playlist '{clean}' already exists")
        items = self.playlists.pop(old_name)
        self.playlists[clean] = items
        if self._data["active_playlist"] == old_name:
            self._data["active_playlist"] = clean
        await self._async_save()
        self._notify()

    async def async_delete_playlist(self, name: str) -> None:
        if name not in self.playlists:
            raise ValueError(f"Unknown playlist: {name}")
        if len(self.playlists) <= 1:
            # Keep at least one playlist; just clear it
            self.playlists[name] = []
            self._data["current_index"] = -1
        else:
            del self.playlists[name]
            if self._data["active_playlist"] == name:
                self._data["active_playlist"] = next(iter(self.playlists))
                self._data["current_index"] = -1
        self._trim_tv_pool()
        await self._async_save()
        self._notify()

    @staticmethod
    def _sanitize_page_url(url: str, allowed_prefixes: tuple[str, ...]) -> str:
        clean = str(url or "").strip()
        if clean and clean.startswith(allowed_prefixes):
            return clean
        return ""

    def _sanitize_item(self, item: dict[str, Any]) -> dict[str, Any]:
        r2_key = str(item.get("r2_key") or "").lstrip("/")
        if r2_key.startswith("originals/"):
            urls = build_urls(r2_key)
            href = str(item.get("href") or "")
            if href and not href.startswith("/"):
                href = ""
            return {
                "id": str(item.get("id") or r2_key),
                "r2_key": r2_key,
                "source": "reframed",
                "artist": str(item.get("artist") or "Unknown Artist"),
                "title": str(item.get("title") or "Untitled"),
                "href": href,
                "page_url": f"https://www.reframed.gallery{href}" if href else "",
                "orientation": str(item.get("orientation") or "landscape"),
                **urls,
            }

        if r2_key.startswith("wallhaven:"):
            orig = str(item.get("original_url") or "")
            thumb = str(item.get("thumb_url") or orig)
            preview = str(item.get("preview_url") or orig)
            allowed = ("https://w.wallhaven.cc/", "https://th.wallhaven.cc/")
            if not orig.startswith("https://w.wallhaven.cc/"):
                raise ValueError("Invalid Wallhaven artwork URL")
            if not thumb.startswith(allowed):
                thumb = orig
            if not preview.startswith(allowed):
                preview = orig
            page_url = self._sanitize_page_url(
                str(item.get("page_url") or ""),
                ("https://wallhaven.cc/", "https://whvn.cc/"),
            )
            return {
                "id": r2_key,
                "r2_key": r2_key,
                "source": "wallhaven",
                "artist": str(item.get("artist") or "Wallhaven"),
                "title": str(item.get("title") or r2_key),
                "href": "",
                "page_url": page_url,
                "orientation": "landscape",
                "thumb_url": thumb,
                "preview_url": preview,
                "original_url": orig,
            }

        if r2_key.startswith("framearthub:"):
            orig = str(item.get("original_url") or "")
            thumb = str(item.get("thumb_url") or orig)
            preview = str(item.get("preview_url") or orig)
            allowed = ("https://downloads.framearthub.com/", "https://framearthub.com/")
            if not orig.startswith(allowed):
                raise ValueError("Invalid Frame Art Hub artwork URL")
            if not thumb.startswith(allowed):
                thumb = orig
            if not preview.startswith(allowed):
                preview = orig
            page_url = self._sanitize_page_url(
                str(item.get("page_url") or ""),
                ("https://framearthub.com/",),
            )
            return {
                "id": r2_key,
                "r2_key": r2_key,
                "source": "framearthub",
                "artist": str(item.get("artist") or "Frame Art Hub"),
                "title": str(item.get("title") or r2_key),
                "href": "",
                "page_url": page_url,
                "orientation": "landscape",
                "thumb_url": thumb,
                "preview_url": preview,
                "original_url": orig,
            }

        raise ValueError(f"Unsupported artwork key: {r2_key}")

    async def async_add_items(
        self, playlist: str, items: list[dict[str, Any]]
    ) -> int:
        if playlist not in self.playlists:
            raise ValueError(f"Unknown playlist: {playlist}")
        target = self.playlists[playlist]
        existing = {x["r2_key"] for x in target}
        added = 0
        for raw in items:
            clean = self._sanitize_item(raw)
            if clean["r2_key"] not in existing:
                target.append(clean)
                existing.add(clean["r2_key"])
                added += 1
        if added:
            await self._async_save()
            if playlist == self.active_playlist:
                self._schedule_prefetch()
            self._notify()
        return added

    async def async_remove_item(self, playlist: str, r2_key: str) -> bool:
        if playlist not in self.playlists:
            raise ValueError(f"Unknown playlist: {playlist}")
        target = self.playlists[playlist]
        removed_indices = [i for i, x in enumerate(target) if x["r2_key"] == r2_key]
        if not removed_indices:
            return False
        self.playlists[playlist] = [x for x in target if x["r2_key"] != r2_key]
        if playlist == self.active_playlist:
            cur_idx = self._data.get("current_index", -1)
            if cur_idx >= 0:
                shift = sum(1 for i in removed_indices if i <= cur_idx)
                self._data["current_index"] = max(-1, cur_idx - shift)
            if self._prefetched_key == r2_key or not self.shuffle:
                self._prefetched_key = None
            self._trim_tv_pool()
            self._schedule_prefetch()
        await self._async_save()
        self._notify()
        return True

    async def async_clear_playlist(self, playlist: str) -> None:
        if playlist not in self.playlists:
            raise ValueError(f"Unknown playlist: {playlist}")
        self.playlists[playlist] = []
        if self._data["active_playlist"] == playlist:
            self._data["current_index"] = -1
            self._trim_tv_pool()
        await self._async_save()
        self._notify()

    async def async_reorder_item(
        self, playlist: str, r2_key: str, direction: int
    ) -> None:
        if playlist not in self.playlists:
            raise ValueError(f"Unknown playlist: {playlist}")
        target = self.playlists[playlist]
        idx = next((i for i, x in enumerate(target) if x["r2_key"] == r2_key), None)
        if idx is None:
            return
        new_idx = idx + (-1 if direction < 0 else 1)
        if 0 <= new_idx < len(target):
            target[idx], target[new_idx] = target[new_idx], target[idx]
            if playlist == self.active_playlist:
                self._prefetched_key = None
                self._schedule_prefetch()
            await self._async_save()
            self._notify()

    # --- Rotating-slot download, upload, select, delete ---

    async def _async_ensure_cached(self, artwork: dict[str, Any]) -> tuple[Path, str]:
        """Download full-res 4K artwork to local HA cache (deduplicated & LRU-bounded)."""
        r2_key = artwork["r2_key"]
        existing_task = self._inflight_downloads.get(r2_key)
        if existing_task and not existing_task.done():
            return await asyncio.shield(existing_task)

        task = self.hass.async_create_task(self._async_download_to_cache(artwork))
        self._inflight_downloads[r2_key] = task

        def _cleanup(done_task: asyncio.Task[tuple[Path, str]]) -> None:
            if self._inflight_downloads.get(r2_key) is done_task:
                self._inflight_downloads.pop(r2_key, None)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    _LOGGER.debug(
                        "Reframed Art background download failed for %s: %s",
                        r2_key,
                        exc,
                    )

        task.add_done_callback(_cleanup)
        return await asyncio.shield(task)

    async def _async_download_to_cache(self, artwork: dict[str, Any]) -> tuple[Path, str]:
        """Perform the actual cached lookup or atomic download."""
        r2_key = artwork["r2_key"]
        url = artwork.get("original_url") or build_urls(r2_key)["original_url"]
        digest = hashlib.sha256(r2_key.encode("utf-8")).hexdigest()[:16]

        def _find_cached() -> tuple[Path, str] | None:
            for cand_ext, cand_type in ((".jpg", "jpg"), (".png", "png")):
                cand_path = self._cache_dir / f"{digest}{cand_ext}"
                try:
                    st = cand_path.stat()
                    if st.st_size < 4096:
                        cand_path.unlink(missing_ok=True)
                        continue
                    os.utime(cand_path, None)
                    return cand_path, cand_type
                except FileNotFoundError:
                    continue
            return None

        cached_hit = await self.hass.async_add_executor_job(_find_cached)
        if cached_hit is not None:
            return cached_hit

        session = async_get_clientsession(self.hass)
        urls_to_try = [url]
        preview = artwork.get("preview_url")
        if preview and preview != url:
            urls_to_try.append(preview)

        data: bytes | None = None
        chosen_url = url
        chosen_ct = ""
        last_err: Exception | None = None
        for candidate in urls_to_try:
            try:
                async with asyncio.timeout(45):
                    async with session.get(
                        candidate,
                        headers={"User-Agent": "HomeAssistant/ReframedArt"},
                    ) as resp:
                        resp.raise_for_status()
                        cl_header = resp.headers.get("Content-Length")
                        if cl_header is not None:
                            try:
                                if int(cl_header) > MAX_IMAGE_BYTES:
                                    raise ValueError(
                                        f"Artwork exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit"
                                    )
                            except ValueError as err:
                                if "limit" in str(err):
                                    raise
                        buf = bytearray()
                        async for chunk in resp.content.iter_chunked(65536):
                            buf.extend(chunk)
                            if len(buf) > MAX_IMAGE_BYTES:
                                raise ValueError(
                                    f"Artwork exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit"
                                )
                        data = bytes(buf)
                        chosen_url = candidate
                        chosen_ct = (resp.headers.get("Content-Type") or "").lower()
                        break
            except (TimeoutError, ClientError, ValueError) as err:
                last_err = err
                continue

        if data is None or len(data) < 4096:
            raise RuntimeError(f"Failed downloading artwork: {last_err or 'empty response'}")

        is_png = (
            "image/png" in chosen_ct
            or data[:8] == b"\x89PNG\r\n\x1a\n"
            or chosen_url.lower().split("?")[0].endswith(".png")
        )
        ext = ".png" if is_png else ".jpg"
        file_type = "png" if is_png else "jpg"
        path = self._cache_dir / f"{digest}{ext}"

        def _write_and_prune() -> None:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=self._cache_dir,
                    prefix=f".{digest}_",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    tmp_file.write(data)
                os.replace(tmp_path, path)
                tmp_path = None
            finally:
                if tmp_path:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            entries: list[tuple[float, Path]] = []
            for p in self._cache_dir.iterdir():
                if p.suffix not in (".jpg", ".png"):
                    continue
                try:
                    entries.append((p.stat().st_mtime, p))
                except FileNotFoundError:
                    continue
            entries.sort(key=lambda item: item[0])
            while len(entries) > CACHE_MAX_FILES:
                _, victim = entries.pop(0)
                try:
                    victim.unlink(missing_ok=True)
                except OSError:
                    pass

        await self.hass.async_add_executor_job(_write_and_prune)
        return path, file_type

    def _get_tv_entry_id(self) -> str | None:
        """Return the Samsung TV config_entry_id from HA state (event-loop safe)."""
        tv_state = self.hass.states.get(self.tv_entity)
        tv_entry_id = tv_state.attributes.get("config_entry_id") if tv_state else None
        return str(tv_entry_id) if tv_entry_id else None

    def _is_tv_online(self) -> bool:
        """Return True when the target Samsung TV entity is on or in Art Mode."""
        if self.is_art_mode_on():
            return True
        tv_state = self.hass.states.get(self.tv_entity)
        return tv_state is not None and tv_state.state == "on"

    def _remove_tv_thumbnail_file(
        self, content_id: str, tv_entry_id: str | None = None
    ) -> None:
        """Remove stale local thumbnail file for a deleted managed slot."""
        entry_id = tv_entry_id
        if not entry_id:
            return
        # samsungtv_smart >= 9.6.0 stores Frame Art thumbnails under
        # .storage/samsungtv_smart/frame_art/; check legacy www/frame_art/ too.
        candidates = (
            Path(
                self.hass.config.path(
                    ".storage",
                    "samsungtv_smart",
                    "frame_art",
                    entry_id,
                    "personal",
                    f"{content_id}.jpg",
                )
            ),
            Path(
                self.hass.config.path(
                    "www", "frame_art", entry_id, "personal", f"{content_id}.jpg"
                )
            ),
        )
        for thumb in candidates:
            try:
                thumb.unlink(missing_ok=True)
            except OSError:
                pass

    async def _async_get_tv_personal_ids(self) -> set[str] | None:
        """Return the TV's live personal-photo MY_* content IDs, or None if inconclusive."""
        if not self._is_tv_online():
            return None
        try:
            resp = await self._async_call_tv_service(
                "art_available",
                {
                    "entity_id": self.tv_entity,
                    "category_id": _TV_PERSONAL_CATEGORY_ID,
                },
                timeout=20.0,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Reframed Art: could not query TV personal photo list: %s", err
            )
            return None

        payload = resp.get(self.tv_entity) if isinstance(resp, dict) else resp
        if not isinstance(payload, dict) or payload.get("error"):
            return None
        artwork = payload.get("artwork")
        # samsungtv_smart.art_available returns [] on a silent/failed TV read;
        # treat an empty or unpopulated list as inconclusive so we never drop IDs falsely.
        if not isinstance(artwork, list) or not artwork:
            return None
        ids = {
            str(item["content_id"])
            for item in artwork
            if isinstance(item, dict)
            and isinstance(item.get("content_id"), str)
            and item["content_id"].startswith("MY")
        }
        return ids or None

    async def _async_delete_tv_slots(self, content_ids: list[str]) -> list[str]:
        """Delete managed MY_* slots on the TV; return any that failed so we retry."""
        valid_ids = [
            str(cid)
            for cid in dict.fromkeys(content_ids)
            if cid and str(cid).startswith("MY")
        ]
        if not valid_ids:
            return []
        if not self._is_tv_online():
            return valid_ids

        tv_entry_id = self._get_tv_entry_id()
        tv_personal_ids: set[str] | None | object = _UNSET
        remaining: list[str] = []

        for cid in valid_ids:
            if not self._is_tv_online():
                remaining.append(cid)
                continue

            failure_detail: Any = None
            try:
                resp = await self._async_call_tv_service(
                    "art_delete",
                    {"entity_id": self.tv_entity, "content_id": cid},
                    timeout=20.0,
                )
                payload = resp.get(self.tv_entity) if isinstance(resp, dict) else resp
                if isinstance(payload, dict) and payload.get("success"):
                    _LOGGER.info("Reframed Art: deleted old TV slot %s", cid)
                    self._delete_retry_counts.pop(cid, None)
                    if tv_entry_id:
                        await self.hass.async_add_executor_job(
                            self._remove_tv_thumbnail_file, cid, tv_entry_id
                        )
                    continue
                failure_detail = payload
            except Exception as err:  # noqa: BLE001
                failure_detail = err

            # Do not drop or burn retries if the TV went offline mid-request.
            if not self._is_tv_online():
                remaining.append(cid)
                continue

            # Lazily inspect the TV's live personal photo list once per batch:
            # if the slot is already gone from the TV, drop it cleanly.
            if tv_personal_ids is _UNSET:
                tv_personal_ids = await self._async_get_tv_personal_ids()
            if isinstance(tv_personal_ids, set) and cid not in tv_personal_ids:
                _LOGGER.info(
                    "Reframed Art: TV slot %s is no longer present on the TV; "
                    "removing from pending delete queue",
                    cid,
                )
                self._delete_retry_counts.pop(cid, None)
                if tv_entry_id:
                    await self.hass.async_add_executor_job(
                        self._remove_tv_thumbnail_file, cid, tv_entry_id
                    )
                continue

            attempts = self._delete_retry_counts.get(cid, 0) + 1
            if attempts >= MAX_DELETE_RETRIES:
                _LOGGER.warning(
                    "Reframed Art: giving up deleting TV slot %s after %d failed "
                    "attempts (%s); removing from pending delete queue",
                    cid,
                    attempts,
                    failure_detail,
                )
                self._delete_retry_counts.pop(cid, None)
                continue

            self._delete_retry_counts[cid] = attempts
            _LOGGER.warning(
                "Reframed Art: TV did not confirm delete of %s (%s) "
                "(attempt %d/%d); will retry",
                cid,
                failure_detail,
                attempts,
                MAX_DELETE_RETRIES,
            )
            remaining.append(cid)

        return remaining

    def _evict_excess_tv_slots(self, *, keep_r2_key: str | None = None) -> list[str]:
        """Evict LRU managed TV slots above tv_pool_limit; return evicted content_ids."""
        slots = self.managed_slots
        limit = self.tv_pool_limit
        if len(slots) <= limit:
            return []

        active_keys = {
            x["r2_key"] for x in self.playlists.get(self.active_playlist, [])
        }
        active_cid = self._data.get("managed_content_id")

        evictable = [
            (r2, meta)
            for r2, meta in slots.items()
            if r2 != keep_r2_key and meta.get("content_id") != active_cid
        ]
        # Evict slots outside the active playlist first, then oldest-used first
        evictable.sort(
            key=lambda kv: (kv[0] in active_keys, str(kv[1].get("last_used") or ""))
        )

        evicted_ids: list[str] = []
        excess = len(slots) - limit
        for r2, meta in evictable[:excess]:
            slots.pop(r2, None)
            cid = meta.get("content_id")
            if cid and cid != active_cid:
                evicted_ids.append(str(cid))
        return evicted_ids

    async def async_cleanup_managed_slot(self) -> dict[str, Any]:
        """Manually delete all managed TV cache slots currently stored on the TV."""
        async with self._rotate_lock:
            if not self._is_tv_online():
                return {
                    "skipped": True,
                    "reason": "TV is offline — turn TV on or enter Art Mode to clear slots",
                }
            to_delete: list[str] = list(self._data.get("pending_delete_ids", []))
            for meta in self.managed_slots.values():
                if meta.get("content_id"):
                    to_delete.append(str(meta["content_id"]))
            if self._data.get("managed_content_id"):
                to_delete.append(str(self._data["managed_content_id"]))
            to_delete = list(dict.fromkeys(to_delete))
            batch_set = set(to_delete)
            remaining = await self._async_delete_tv_slots(to_delete)
            if self._stopped:
                return {"skipped": True, "reason": "Integration stopped"}
            # Merge any IDs queued concurrently during the delete await
            newly_queued = [
                cid
                for cid in self._data.get("pending_delete_ids", [])
                if cid and cid not in batch_set
            ]
            merged_pending = list(dict.fromkeys(remaining + newly_queued))
            merged_set = set(merged_pending)
            self._data["pending_delete_ids"] = merged_pending
            self._delete_retry_counts = {
                k: v for k, v in self._delete_retry_counts.items() if k in merged_set
            }
            # Clear managed pool entries so remaining slots can be drained in background
            self._data["managed_slots"] = {}
            self._data["managed_content_id"] = None
            self._data["current_artwork"] = None
            await self._async_save()
            self._notify()
            if merged_pending and self._is_tv_online():
                self._schedule_background_delete(delay=30.0)
            deleted = len(to_delete) - len(remaining)
            res: dict[str, Any] = {"deleted": deleted, "remaining": remaining}
            if remaining:
                res["error"] = (
                    f"Deleted {deleted} slot(s); {len(remaining)} could not be deleted and will retry"
                )
            return res

    @callback
    def _schedule_background_delete(self, delay: float = 25.0) -> None:
        """Debounce old-slot deletion so it never blocks UI or TV thumbnailing."""
        if self._unsub_delete:
            self._unsub_delete()
            self._unsub_delete = None
        if self._stopped:
            return

        @callback
        def _fire(_now: Any) -> None:
            self._unsub_delete = None
            self._create_task(self._async_drain_pending_deletes())

        self._unsub_delete = async_call_later(self.hass, delay, _fire)

    async def _async_drain_pending_deletes(self) -> None:
        """Delete queued old managed TV slots in the background when TV is reachable."""
        if self._stopped or not self._is_tv_online():
            # Wait until TV wakes / enters Art Mode rather than burning timeouts
            return
        if self._rotate_lock.locked():
            self._schedule_background_delete(delay=10.0)
            return
        async with self._rotate_lock:
            if self._stopped:
                return
            protected = {
                str(meta["content_id"])
                for meta in self.managed_slots.values()
                if meta.get("content_id")
            }
            if self._data.get("managed_content_id"):
                protected.add(str(self._data["managed_content_id"]))
            to_delete = list(
                dict.fromkeys(
                    cid
                    for cid in self._data.get("pending_delete_ids", [])
                    if cid and cid not in protected
                )
            )
            if not to_delete:
                self._data["pending_delete_ids"] = []
                self._delete_retry_counts.clear()
                await self._async_save()
                return
            batch_set = set(to_delete)
            remaining = await self._async_delete_tv_slots(to_delete)
            if self._stopped:
                return
            current_protected = {
                str(meta["content_id"])
                for meta in self.managed_slots.values()
                if meta.get("content_id")
            }
            if self._data.get("managed_content_id"):
                current_protected.add(str(self._data["managed_content_id"]))
            newly_queued = [
                cid
                for cid in self._data.get("pending_delete_ids", [])
                if cid and cid not in batch_set and cid not in current_protected
            ]
            merged_pending = list(dict.fromkeys(remaining + newly_queued))
            merged_set = set(merged_pending)
            self._data["pending_delete_ids"] = merged_pending
            self._delete_retry_counts = {
                k: v for k, v in self._delete_retry_counts.items() if k in merged_set
            }
            await self._async_save()
            self._notify()
            if merged_pending and self._is_tv_online():
                self._schedule_background_delete(delay=60.0)

    def _pick_next_index(self, items: list[dict[str, Any]], *, use_prefetched: bool = False) -> int:
        """Choose the next artwork index in the active playlist."""
        if len(items) <= 1:
            return 0
        current_r2 = (self.current_artwork or {}).get("r2_key")
        if use_prefetched and self._prefetched_key:
            for i, x in enumerate(items):
                if x["r2_key"] == self._prefetched_key and x["r2_key"] != current_r2:
                    return i
        if self.shuffle:
            candidates = [i for i, x in enumerate(items) if x["r2_key"] != current_r2]
            return random.choice(candidates or [0])
        if current_r2:
            cur_pos = next(
                (i for i, x in enumerate(items) if x["r2_key"] == current_r2),
                None,
            )
            if cur_pos is not None:
                return (cur_pos + 1) % len(items)
        cur_idx = self._data.get("current_index", -1)
        return (cur_idx + 1) % len(items)

    @callback
    def _schedule_prefetch(self) -> None:
        """Pre-download the next artwork in the active playlist into local cache."""
        if self._stopped:
            return
        items = self.playlists.get(self.active_playlist, [])
        if not items:
            self._prefetched_key = None
            return
        next_idx = self._pick_next_index(items, use_prefetched=False)
        next_art = items[next_idx]
        self._prefetched_key = next_art["r2_key"]

        # Already cached on the TV itself — no need to pre-download to HA disk
        if next_art["r2_key"] in self.managed_slots:
            return

        if self._prefetch_task and not self._prefetch_task.done():
            self._prefetch_task.cancel()

        async def _prefetch() -> None:
            try:
                clean = self._sanitize_item(next_art)
                await self._async_ensure_cached(clean)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Reframed Art prefetch skipped for %s: %s", next_art.get("r2_key"), err)

        self._prefetch_task = self._create_task(_prefetch())

    async def async_next(self, *, wake: bool = False) -> dict[str, Any]:
        """Advance the active playlist by one artwork."""
        if self._rotate_lock.locked():
            return {"skipped": True, "reason": "Another artwork swap is in progress"}
        items = self.playlists.get(self.active_playlist, [])
        if not items:
            self._last_error = f"Playlist '{self.active_playlist}' is empty"
            self._notify()
            return {"skipped": True, "reason": self._last_error}

        next_idx = self._pick_next_index(items, use_prefetched=True)
        artwork = items[next_idx]
        self._prefetched_key = None
        result = await self.async_show_artwork(
            artwork, wake=wake, playlist_index=next_idx
        )
        if result.get("success") and not self._stopped:
            if self.slideshow_enabled:
                self._reschedule_timer()
            self._notify()
        return result

    async def async_show_artwork(
        self,
        artwork: dict[str, Any],
        *,
        wake: bool = False,
        playlist_index: int | None = None,
    ) -> dict[str, Any]:
        """Upload artwork to TV, display it, and delete the previous managed slot."""
        clean_art = self._sanitize_item(artwork)

        if self._rotate_lock.locked():
            return {"skipped": True, "reason": "Another artwork swap is in progress"}

        async with self._rotate_lock:
            if self._stopped:
                return {"skipped": True, "reason": "Integration stopped"}
            if not wake and not self.is_art_mode_on():
                return {"skipped": True, "reason": "TV is not in Art Mode"}

            self._busy = True
            self._last_error = None
            self._notify()

            try:
                r2_key = clean_art["r2_key"]
                cached_slot = self.managed_slots.get(r2_key)
                if cached_slot and cached_slot.get("content_id"):
                    cached_id = str(cached_slot["content_id"])
                    sel_resp = await self._async_call_tv_service(
                        "art_select_image",
                        {
                            "entity_id": self.tv_entity,
                            "content_id": cached_id,
                            "show": True,
                            "wake": wake,
                        },
                        timeout=30.0,
                    )
                    sel_payload = (
                        sel_resp.get(self.tv_entity)
                        if isinstance(sel_resp, dict)
                        else sel_resp
                    )
                    if isinstance(sel_payload, dict) and sel_payload.get("skipped"):
                        return {
                            "skipped": True,
                            "reason": sel_payload.get("reason") or "TV is not in Art Mode",
                        }
                    if isinstance(sel_payload, dict) and sel_payload.get("success"):
                        # Update matte in-place if user changed matte preference
                        if cached_slot.get("matte_id") != self.matte_id:
                            if await self._async_apply_matte_to_slot(cached_id, self.matte_id):
                                cached_slot["matte_id"] = self.matte_id
                        now = _now_iso()
                        cached_slot["last_used"] = now
                        self._data["managed_content_id"] = cached_id
                        self._data["current_artwork"] = clean_art
                        self._data["last_rotated_at"] = now
                        if playlist_index is not None:
                            self._data["current_index"] = playlist_index
                        await self._async_save()
                        self._notify()
                        self._schedule_prefetch()
                        _LOGGER.debug(
                            "Reframed Art: TV cache hit '%s' -> %s",
                            clean_art["title"],
                            cached_id,
                        )
                        return {
                            "success": True,
                            "cached": True,
                            "content_id": cached_id,
                            "artwork": clean_art,
                        }
                    # Slot was missing/deleted on TV — drop stale entry and re-upload
                    _LOGGER.info(
                        "Reframed Art: cached TV slot %s failed (%s); re-uploading",
                        cached_id,
                        sel_payload,
                    )
                    self.managed_slots.pop(r2_key, None)

                file_path, file_type = await self._async_ensure_cached(clean_art)

                # Re-check in case user exited Art Mode during download
                if not wake and not self.is_art_mode_on():
                    return {"skipped": True, "reason": "TV left Art Mode during download"}

                # 1. Upload the new artwork to a managed MY_* TV cache slot
                upload_resp = await self._async_call_tv_service(
                    "art_upload",
                    {
                        "entity_id": self.tv_entity,
                        "file_path": str(file_path),
                        "matte_id": self.matte_id,
                        "file_type": file_type,
                        "show": False,
                    },
                    timeout=60.0,
                )
                payload = (
                    upload_resp.get(self.tv_entity)
                    if isinstance(upload_resp, dict)
                    else upload_resp
                )
                if not isinstance(payload, dict) or not payload.get("content_id"):
                    err = (
                        payload.get("error")
                        if isinstance(payload, dict)
                        else "Unknown upload failure"
                    )
                    raise RuntimeError(f"TV upload failed: {err}")

                new_id = str(payload["content_id"])
                _LOGGER.info(
                    "Reframed Art: uploaded '%s' by %s as %s",
                    clean_art["title"],
                    clean_art["artist"],
                    new_id,
                )

                # Re-check before displaying if wake=False — keep the uploaded slot in the TV cache!
                if not wake and not self.is_art_mode_on():
                    self.managed_slots[r2_key] = {
                        "content_id": new_id,
                        "matte_id": self.matte_id,
                        "last_used": _now_iso(),
                    }
                    evicted_ids = self._evict_excess_tv_slots(keep_r2_key=r2_key)
                    if evicted_ids:
                        pending = list(
                            dict.fromkeys(
                                [
                                    cid
                                    for cid in self._data.get("pending_delete_ids", [])
                                    if cid and cid != new_id
                                ]
                                + evicted_ids
                            )
                        )
                        self._data["pending_delete_ids"] = pending
                        self._schedule_background_delete(delay=25.0)
                    await self._async_save()
                    self._notify()
                    return {"skipped": True, "reason": "TV left Art Mode during upload"}

                # 2. Display the new artwork on the TV
                sel_resp = await self._async_call_tv_service(
                    "art_select_image",
                    {
                        "entity_id": self.tv_entity,
                        "content_id": new_id,
                        "show": True,
                        "wake": wake,
                    },
                    timeout=30.0,
                )
                sel_ok, sel_reason, sel_skipped = self._is_tv_service_ok(sel_resp)

                # 3. Record slot in managed TV LRU pool & evict only if above dynamic limit
                now = _now_iso()
                self.managed_slots[r2_key] = {
                    "content_id": new_id,
                    "matte_id": self.matte_id,
                    "last_used": now,
                }
                evicted_ids = self._evict_excess_tv_slots(keep_r2_key=r2_key)
                to_delete = list(
                    dict.fromkeys(
                        [
                            cid
                            for cid in self._data.get("pending_delete_ids", [])
                            if cid and cid != new_id
                        ]
                        + evicted_ids
                    )
                )
                self._data["pending_delete_ids"] = to_delete

                if not sel_ok:
                    await self._async_save()
                    if to_delete:
                        self._schedule_background_delete(delay=25.0)
                    self._notify()
                    if sel_skipped:
                        return {"skipped": True, "reason": sel_reason or "TV is not in Art Mode"}
                    raise RuntimeError(f"TV select failed: {sel_reason or 'Unknown error'}")

                self._data["managed_content_id"] = new_id
                self._data["current_artwork"] = clean_art
                self._data["last_rotated_at"] = now
                if playlist_index is not None:
                    self._data["current_index"] = playlist_index
                await self._async_save()
                self._notify()

                # Debounce evicted slot deletions by 25s so they never stall the UI
                # or collide with samsungtv_smart's post-upload thumbnail fetch.
                if to_delete:
                    self._schedule_background_delete(delay=25.0)
                self._schedule_prefetch()

                return {
                    "success": True,
                    "cached": False,
                    "content_id": new_id,
                    "artwork": clean_art,
                }
            except Exception as err:  # noqa: BLE001
                self._last_error = str(err)
                _LOGGER.error("Reframed Art swap failed: %s", err)
                return {"error": str(err)}
            finally:
                self._busy = False
                if not self._stopped:
                    self._notify()
