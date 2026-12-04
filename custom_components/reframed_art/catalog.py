"""Async catalog client and TTL cache for reframed.gallery."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
import urllib.parse
from typing import Any

from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.reframed.gallery"
CDN_BASE = "https://cdn.reframed.gallery"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# TTLs in seconds
_TTL_COLLECTIONS = 6 * 3600
_TTL_ARTISTS = 6 * 3600
_TTL_RECENT = 1800
_TTL_PAGE = 2 * 3600
_TTL_SITEMAP = 12 * 3600

# Regex matching collection / artist tile HTML on reframed.gallery
_TILE_RE = re.compile(
    r'class="[^"]*__link[^"]*"\s+href="(?P<href>/(?:collections/)?[a-z0-9-]+)"[^>]*>.*?'
    r'<img[^>]+src="(?P<img>https://cdn\.reframed\.gallery/[^"]+)"[^>]*>.*?'
    r'<span[^>]*class="[^"]*__name[^"]*"[^>]*>(?P<name>.*?)</span>'
    r'(?:<span[^>]*class="[^"]*__count[^"]*"[^>]*>(?P<count>\d+)</span>)?',
    re.S,
)

# Regexes matching Next.js RSC artwork payload entries (both JS-escaped \" and raw ")
_JSON_STR = r'(?:[^"\\]|\\.)*'
_RSC_ESC_STR = r'(?:[^"\\]|\\\\\\\\|\\\\\\"|\\\\[^"\\]|\\[^"\\])*'


def _compile_rsc_art_re(quote: str, val: str) -> re.Pattern[str]:
    return re.compile(
        rf'\{{{quote}id{quote}:{quote}(?P<id>{val}){quote},'
        rf'{quote}r2Key{quote}:{quote}(?P<r2>originals/{val}){quote}'
        rf'(?:,{quote}cfImageId{quote}:{quote}{val}{quote})?'
        rf',{quote}alt{quote}:{quote}(?P<alt>{val}){quote}'
        rf',{quote}href{quote}:{quote}(?P<href>/{val}){quote}'
        rf'(?:,{quote}orientation{quote}:{quote}(?P<orient>{val}){quote})?'
    )


_RSC_ART_RES: tuple[tuple[re.Pattern[str], bool], ...] = (
    (_compile_rsc_art_re(r'\\"', _RSC_ESC_STR), True),
    (_compile_rsc_art_re(r'"', _JSON_STR), False),
)


def _decode_rsc_str(raw: str, js_escaped: bool) -> str:
    """Decode JSON/RSC escape sequences without corrupting UTF-8."""
    val = raw
    if "\\" in val:
        try:
            val = json.loads(f'"{val}"')
        except json.JSONDecodeError:
            pass
        if js_escaped and "\\" in val:
            try:
                val = json.loads(f'"{val}"')
            except json.JSONDecodeError:
                pass
    return html.unescape(val)

_SITEMAP_LOC_RE = re.compile(r"<loc>(https://www\.reframed\.gallery/([^<]+))</loc>")
_ORIG_URL_RE = re.compile(r'originals/[^"\\<>\s)]+\.(?:jpg|jpeg|png)', re.I)
_TITLE_TAG_RE = re.compile(r"<title>(.*?)</title>", re.S | re.I)

_SKIP_TOP_PATHS = {
    "recent",
    "artists",
    "collections",
    "verticals",
    "colors",
    "what-is-reframed",
    "chrome-extension",
    "faq",
    "contact",
}


def _quote_r2_key(r2_key: str) -> str:
    """Percent-encode an r2Key path segment while preserving slashes."""
    # Unquote first so we never double-encode
    clean = urllib.parse.unquote(r2_key).lstrip("/")
    return urllib.parse.quote(clean, safe="/")


def build_urls(r2_key: str) -> dict[str, str]:
    """Build thumbnail, preview, and full 4K original URLs for an r2Key."""
    encoded = _quote_r2_key(r2_key)
    return {
        "thumb_url": f"{CDN_BASE}/cdn-cgi/image/width=480,quality=80,format=auto/{encoded}",
        "preview_url": f"{CDN_BASE}/cdn-cgi/image/width=1200,quality=85,format=auto/{encoded}",
        "original_url": f"{CDN_BASE}/{encoded}",
    }


def _parse_artist_title_from_r2(r2_key: str, alt: str = "", href: str = "") -> tuple[str, str]:
    """Extract clean (artist, title) from an r2Key and optional alt/href."""
    filename = urllib.parse.unquote(r2_key.rsplit("/", 1)[-1])
    stem = re.sub(r"\.(?:jpg|jpeg|png)$", "", filename, flags=re.I)
    # Strip trailing "- reframed" or "- reframed-178988..."
    stem = re.sub(r"\s*-\s*reframed(?:-\d+)?$", "", stem, flags=re.I)
    stem = re.sub(r"\s*-\s*portrait$", "", stem, flags=re.I).strip()

    parts = [p.strip() for p in stem.split(" - ") if p.strip()]
    if len(parts) >= 2:
        artist = parts[0]
        title = alt.strip() if alt.strip() else " - ".join(parts[1:])
    elif href and href.count("/") >= 2:
        segs = href.strip("/").split("/")
        artist = segs[0].replace("-", " ").title()
        title = alt.strip() if alt.strip() else segs[1].replace("-", " ").title()
    else:
        artist = "Unknown Artist"
        title = alt.strip() or stem
    return artist, title


def _normalize_artwork(
    *,
    art_id: str,
    r2_key: str,
    alt: str,
    href: str,
    orientation: str = "landscape",
) -> dict[str, Any]:
    """Build a canonical artwork dictionary."""
    clean_r2 = urllib.parse.unquote(r2_key).lstrip("/")
    artist, title = _parse_artist_title_from_r2(clean_r2, alt=alt, href=href)
    urls = build_urls(clean_r2)
    return {
        "id": art_id or href.strip("/"),
        "r2_key": clean_r2,
        "artist": artist,
        "title": title,
        "href": href,
        "orientation": orientation or "landscape",
        **urls,
    }


class ReframedCatalog:
    """Fetches and caches collections, artists, artworks, and search results."""

    _MAX_CACHE_ENTRIES = 200
    _MAX_ART_PAGE_CACHE = 1000
    _MAX_LOCKS = 200

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._cache: dict[str, tuple[float, Any]] = {}
        self._art_page_cache: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            if len(self._locks) >= self._MAX_LOCKS:
                for k, lk in list(self._locks.items()):
                    if not lk.locked():
                        del self._locks[k]
                        if len(self._locks) < self._MAX_LOCKS:
                            break
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _cache_get(self, key: str, ttl: float) -> Any | None:
        entry = self._cache.get(key)
        if entry is None:
            return None
        if (time.monotonic() - entry[0]) < ttl:
            # Refresh LRU order
            self._cache[key] = self._cache.pop(key)
            return entry[1]
        self._cache.pop(key, None)
        return None

    def _cache_set(self, key: str, value: Any) -> Any:
        self._cache.pop(key, None)
        self._cache[key] = (time.monotonic(), value)
        while len(self._cache) > self._MAX_CACHE_ENTRIES:
            self._cache.pop(next(iter(self._cache)))
        return value

    def _art_cache_put(self, href: str, art: dict[str, Any]) -> None:
        if not href:
            return
        self._art_page_cache.pop(href, None)
        self._art_page_cache[href] = art
        while len(self._art_page_cache) > self._MAX_ART_PAGE_CACHE:
            self._art_page_cache.pop(next(iter(self._art_page_cache)))

    async def _fetch_text(self, url: str, timeout: float = 20.0) -> str:
        session = async_get_clientsession(self._hass)
        try:
            async with asyncio.timeout(timeout):
                async with session.get(url, headers=_HEADERS) as resp:
                    resp.raise_for_status()
                    return await resp.text()
        except (TimeoutError, ClientError) as err:
            _LOGGER.warning("Reframed fetch failed for %s: %s", url, err)
            raise

    async def async_get_collections(self, force: bool = False) -> list[dict[str, Any]]:
        """Return all Reframed Gallery collections."""
        key = "collections"
        if not force and (cached := self._cache_get(key, _TTL_COLLECTIONS)) is not None:
            return cached

        async with self._get_lock(key):
            if not force and (cached := self._cache_get(key, _TTL_COLLECTIONS)) is not None:
                return cached
            text = await self._fetch_text(f"{BASE_URL}/collections")
            items: list[dict[str, Any]] = []
            seen: set[str] = set()
            for m in _TILE_RE.finditer(text):
                href = m.group("href")
                if not href.startswith("/collections/"):
                    continue
                slug = href.removeprefix("/collections/")
                if slug in seen:
                    continue
                seen.add(slug)
                img = html.unescape(m.group("img")).replace("width=700", "width=480")
                name = html.unescape(re.sub(r"<[^>]+>", "", m.group("name"))).strip()
                count = int(m.group("count")) if m.group("count") else 0
                items.append(
                    {
                        "slug": slug,
                        "path": href,
                        "name": name,
                        "count": count,
                        "thumb_url": img,
                    }
                )
            items.sort(key=lambda x: x["name"].lower())
            if not items:
                _LOGGER.warning("Reframed collections scrape returned 0 items; skipping cache")
                return items
            return self._cache_set(key, items)

    async def async_get_artists(self, force: bool = False) -> list[dict[str, Any]]:
        """Return all Reframed Gallery artists."""
        key = "artists"
        if not force and (cached := self._cache_get(key, _TTL_ARTISTS)) is not None:
            return cached

        async with self._get_lock(key):
            if not force and (cached := self._cache_get(key, _TTL_ARTISTS)) is not None:
                return cached
            text = await self._fetch_text(f"{BASE_URL}/artists")
            items: list[dict[str, Any]] = []
            seen: set[str] = set()
            for m in _TILE_RE.finditer(text):
                href = m.group("href")
                if href.startswith("/collections/") or href.strip("/") in _SKIP_TOP_PATHS:
                    continue
                slug = href.strip("/")
                if slug in seen:
                    continue
                seen.add(slug)
                img = html.unescape(m.group("img")).replace("width=700", "width=480")
                name = html.unescape(re.sub(r"<[^>]+>", "", m.group("name"))).strip()
                count = int(m.group("count")) if m.group("count") else 0
                items.append(
                    {
                        "slug": slug,
                        "path": href,
                        "name": name,
                        "count": count,
                        "thumb_url": img,
                    }
                )
            items.sort(key=lambda x: x["name"].lower())
            if not items:
                _LOGGER.warning("Reframed artists scrape returned 0 items; skipping cache")
                return items
            return self._cache_set(key, items)

    async def async_get_page_artworks(
        self,
        path: str,
        *,
        include_portrait: bool = False,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """Scrape artworks from a collection, artist, or /recent page."""
        norm_path = "/" + path.strip("/")
        if not re.fullmatch(r"/[a-z0-9/_-]+", norm_path):
            raise ValueError(f"Invalid Reframed path: {path}")

        ttl = _TTL_RECENT if norm_path == "/recent" else _TTL_PAGE
        cache_key = f"page:{norm_path}"
        all_items: list[dict[str, Any]] | None = None
        if not force:
            all_items = self._cache_get(cache_key, ttl)

        if all_items is None:
            async with self._get_lock(cache_key):
                if not force:
                    all_items = self._cache_get(cache_key, ttl)
                if all_items is None:
                    text = await self._fetch_text(f"{BASE_URL}{norm_path}")
                    all_items = self._parse_artworks_from_html(text)
                    if all_items:
                        self._cache_set(cache_key, all_items)
                        for art in all_items:
                            self._art_cache_put(art.get("href") or "", art)
                    else:
                        _LOGGER.warning(
                            "Reframed page scrape for %s returned 0 artworks; skipping cache",
                            norm_path,
                        )

        if include_portrait:
            return list(all_items)
        return [
            a
            for a in all_items
            if a.get("orientation") != "portrait"
            and "- portrait -" not in a.get("r2_key", "").lower()
        ]

    def _parse_artworks_from_html(self, text: str) -> list[dict[str, Any]]:
        """Extract artwork objects from Next.js RSC payload (with fallback)."""
        items: list[dict[str, Any]] = []
        seen_r2: set[str] = set()

        for pattern, js_escaped in _RSC_ART_RES:
            for m in pattern.finditer(text):
                r2 = _decode_rsc_str(m.group("r2"), js_escaped)
                clean_r2 = urllib.parse.unquote(r2).lstrip("/")
                if clean_r2 in seen_r2:
                    continue
                seen_r2.add(clean_r2)

                alt = _decode_rsc_str(m.group("alt") or "", js_escaped)
                href = _decode_rsc_str(m.group("href") or "", js_escaped)
                art_id = _decode_rsc_str(m.group("id") or "", js_escaped)
                orient = _decode_rsc_str(m.group("orient") or "", js_escaped) or (
                    "portrait" if "- portrait -" in clean_r2.lower() else "landscape"
                )
                items.append(
                    _normalize_artwork(
                        art_id=art_id,
                        r2_key=clean_r2,
                        alt=alt,
                        href=href,
                        orientation=orient,
                    )
                )

        if items:
            return items

        # Fallback: scan raw originals/ paths in HTML
        for raw in _ORIG_URL_RE.findall(text):
            clean_r2 = urllib.parse.unquote(html.unescape(raw)).lstrip("/")
            if clean_r2 in seen_r2:
                continue
            seen_r2.add(clean_r2)
            orient = "portrait" if "- portrait -" in clean_r2.lower() else "landscape"
            items.append(
                _normalize_artwork(
                    art_id=clean_r2,
                    r2_key=clean_r2,
                    alt="",
                    href="",
                    orientation=orient,
                )
            )
        return items

    async def _async_get_sitemap_entries(self) -> list[dict[str, str]]:
        """Parse and cache all individual artwork URLs from sitemap.xml."""
        key = "sitemap"
        if (cached := self._cache_get(key, _TTL_SITEMAP)) is not None:
            return cached

        async with self._get_lock(key):
            if (cached := self._cache_get(key, _TTL_SITEMAP)) is not None:
                return cached
            text = await self._fetch_text(f"{BASE_URL}/sitemap.xml", timeout=25.0)
            entries: list[dict[str, str]] = []
            for m in _SITEMAP_LOC_RE.finditer(text):
                rel = m.group(2).strip("/")
                if "/" not in rel or rel.startswith("collections/"):
                    continue
                artist_slug, work_slug = rel.split("/", 1)
                if artist_slug in _SKIP_TOP_PATHS or "/" in work_slug:
                    continue
                entries.append(
                    {
                        "href": f"/{rel}",
                        "search_blob": f"{artist_slug} {work_slug}".replace("-", " ").lower(),
                    }
                )
            if not entries:
                _LOGGER.warning("Reframed sitemap scrape returned 0 entries; skipping cache")
                return entries
            return self._cache_set(key, entries)

    async def _async_resolve_artwork_page(self, href: str) -> dict[str, Any] | None:
        """Fetch an individual artwork page to resolve its r2Key and title."""
        if href in self._art_page_cache:
            return self._art_page_cache[href]
        try:
            text = await self._fetch_text(f"{BASE_URL}{href}", timeout=12.0)
        except Exception:  # noqa: BLE001
            return None

        m = _ORIG_URL_RE.search(text)
        if not m:
            return None
        r2_key = urllib.parse.unquote(html.unescape(m.group(0))).lstrip("/")
        if "- portrait -" in r2_key.lower():
            return None

        title_alt = ""
        tm = _TITLE_TAG_RE.search(text)
        if tm:
            raw_title = html.unescape(tm.group(1)).split("|")[0].strip()
            if " by " in raw_title:
                title_alt = raw_title.split(" by ", 1)[0].strip()
            else:
                title_alt = raw_title

        art = _normalize_artwork(
            art_id=href.strip("/"),
            r2_key=r2_key,
            alt=title_alt,
            href=href,
            orientation="landscape",
        )
        self._art_cache_put(href, art)
        return art

    async def async_search(self, query: str, limit: int = 24) -> dict[str, Any]:
        """Search collections, artists, and all ~3,300 artworks from sitemap."""
        q = query.strip().lower()
        tokens = [t for t in re.split(r"\s+", q) if t]
        if not tokens:
            return {"collections": [], "artists": [], "artworks": []}

        collections, artists, sitemap = await asyncio.gather(
            self.async_get_collections(),
            self.async_get_artists(),
            self._async_get_sitemap_entries(),
        )

        matched_cols = [
            c
            for c in collections
            if all(t in c["name"].lower() or t in c["slug"] for t in tokens)
        ][:12]
        matched_artists = [
            a
            for a in artists
            if all(t in a["name"].lower() or t in a["slug"] for t in tokens)
        ][:12]

        # Match artworks in cached pages first (instant)
        matched_arts: list[dict[str, Any]] = []
        seen_hrefs: set[str] = set()
        for art in list(self._art_page_cache.values()):
            blob = f"{art.get('artist', '')} {art.get('title', '')}".lower()
            if all(t in blob for t in tokens) and art.get("orientation") != "portrait":
                matched_arts.append(art)
                if art.get("href"):
                    seen_hrefs.add(art["href"])
                if len(matched_arts) >= limit:
                    break

        # Resolve remaining matches from sitemap concurrently (refill if portraits drop out)
        if len(matched_arts) < limit:
            all_candidates = [
                e["href"]
                for e in sitemap
                if e["href"] not in seen_hrefs
                and all(t in e["search_blob"] for t in tokens)
            ]

            sem = asyncio.Semaphore(8)

            async def _fetch_one(href: str) -> dict[str, Any] | None:
                async with sem:
                    return await self._async_resolve_artwork_page(href)

            cursor = 0
            for _ in range(3):
                needed = limit - len(matched_arts)
                if needed <= 0 or cursor >= len(all_candidates):
                    break
                batch = all_candidates[cursor : cursor + needed]
                cursor += len(batch)
                resolved = await asyncio.gather(*(_fetch_one(h) for h in batch))
                for art in resolved:
                    if art is not None:
                        matched_arts.append(art)

        return {
            "collections": matched_cols,
            "artists": matched_artists,
            "artworks": matched_arts[:limit],
        }

    # --- Wallhaven API (official public JSON API, 4K 16:9 SFW) ---

    async def _fetch_json(self, url: str, timeout: float = 20.0) -> tuple[Any, dict[str, str]]:
        session = async_get_clientsession(self._hass)
        try:
            async with asyncio.timeout(timeout):
                async with session.get(
                    url,
                    headers={
                        "User-Agent": "HomeAssistant/ReframedArt",
                        "Accept": "application/json",
                    },
                ) as resp:
                    resp.raise_for_status()
                    data = await resp.json(content_type=None)
                    return data, dict(resp.headers)
        except (TimeoutError, ClientError) as err:
            _LOGGER.warning("Catalog JSON fetch failed for %s: %s", url, err)
            raise

    async def async_wallhaven_search(
        self,
        *,
        query: str = "",
        sorting: str = "toplist",
        top_range: str = "1y",
        categories: str = "100",
        page: int = 1,
    ) -> dict[str, Any]:
        """Search/browse 4K 16:9 SFW artworks from Wallhaven's official public API."""
        allowed_sort = {"toplist", "favorites", "views", "date_added", "relevance", "random"}
        sort = sorting if sorting in allowed_sort else "toplist"
        allowed_range = {"1d", "3d", "1w", "1M", "3M", "6M", "1y"}
        tr = top_range if top_range in allowed_range else "1y"
        cats = categories if re.fullmatch(r"[01]{3}", categories or "") else "100"
        pg = max(1, min(100, int(page)))

        params: dict[str, str] = {
            "atleast": "3840x2160",
            "ratios": "16x9",
            "purity": "100",
            "categories": cats,
            "sorting": sort,
            "page": str(pg),
        }
        if sort == "toplist":
            params["topRange"] = tr
        if query.strip():
            params["q"] = query.strip()

        cache_key = f"wh:{urllib.parse.urlencode(sorted(params.items()))}"
        if sort != "random" and (cached := self._cache_get(cache_key, 900)) is not None:
            return cached

        url = f"https://wallhaven.cc/api/v1/search?{urllib.parse.urlencode(params)}"
        raw, _ = await self._fetch_json(url, timeout=20.0)
        artworks: list[dict[str, Any]] = []
        for item in raw.get("data") or []:
            wid = str(item.get("id") or "")
            orig = str(item.get("path") or "")
            thumbs = item.get("thumbs") or {}
            thumb = str(thumbs.get("large") or thumbs.get("original") or orig)
            if not wid or not orig.startswith("https://w.wallhaven.cc/"):
                continue
            res_str = str(item.get("resolution") or "3840x2160")
            cat_label = str(item.get("category") or "general").title()
            q_label = query.strip().title() if query.strip() else cat_label
            artworks.append(
                {
                    "id": f"wallhaven:{wid}",
                    "r2_key": f"wallhaven:{wid}",
                    "source": "wallhaven",
                    "title": f"{q_label} #{wid}",
                    "artist": f"Wallhaven · {res_str}",
                    "href": "",
                    "page_url": str(item.get("url") or f"https://wallhaven.cc/w/{wid}"),
                    "orientation": "landscape",
                    "thumb_url": thumb,
                    "preview_url": orig,
                    "original_url": orig,
                }
            )

        meta = raw.get("meta") or {}
        result = {
            "artworks": artworks,
            "page": int(meta.get("current_page") or pg),
            "last_page": int(meta.get("last_page") or 1),
            "total": int(meta.get("total") or len(artworks)),
        }
        if sort != "random":
            self._cache_set(cache_key, result)
        return result

    # --- Frame Art Hub (WordPress REST API, 4K 16:9 Frame TV artworks) ---

    async def async_framearthub_categories(self, force: bool = False) -> list[dict[str, Any]]:
        """Fetch Frame Art Hub categories via WordPress REST API."""
        key = "fah:categories"
        if not force and (cached := self._cache_get(key, _TTL_COLLECTIONS)) is not None:
            return cached

        async with self._get_lock(key):
            if not force and (cached := self._cache_get(key, _TTL_COLLECTIONS)) is not None:
                return cached
            raw, _ = await self._fetch_json(
                "https://framearthub.com/wp-json/wp/v2/categories?per_page=100"
            )
            cats: list[dict[str, Any]] = []
            for c in raw or []:
                count = int(c.get("count") or 0)
                if count <= 0 or c.get("slug") == "uncategorized":
                    continue
                cats.append(
                    {
                        "id": int(c["id"]),
                        "slug": str(c.get("slug") or ""),
                        "name": html.unescape(str(c.get("name") or "")).strip(),
                        "count": count,
                    }
                )
            cats.sort(key=lambda x: x["name"].lower())
            return self._cache_set(key, cats)

    async def async_framearthub_browse(
        self,
        *,
        category_id: int | None = None,
        query: str = "",
        page: int = 1,
        per_page: int = 40,
    ) -> dict[str, Any]:
        """Browse or search Frame Art Hub 4K artworks via WordPress REST API."""
        cats = await self.async_framearthub_categories()
        cat_map = {c["id"]: c["name"] for c in cats}

        pg = max(1, int(page))
        pp = max(1, min(100, int(per_page)))
        params: dict[str, str] = {
            "_embed": "wp:featuredmedia",
            "per_page": str(pp),
            "page": str(pg),
        }
        if category_id:
            params["categories"] = str(int(category_id))
        if query.strip():
            params["search"] = query.strip()

        cache_key = f"fah:posts:{urllib.parse.urlencode(sorted(params.items()))}"
        if (cached := self._cache_get(cache_key, 3600)) is not None:
            return cached

        url = f"https://framearthub.com/wp-json/wp/v2/posts?{urllib.parse.urlencode(params)}"
        posts, headers = await self._fetch_json(url, timeout=20.0)
        artworks: list[dict[str, Any]] = []
        for p in posts or []:
            pid = p.get("id")
            media_list = (p.get("_embedded") or {}).get("wp:featuredmedia") or []
            if not pid or not media_list:
                continue
            media = media_list[0]
            source_url = str(media.get("source_url") or "")
            if not source_url.startswith("https://"):
                continue

            sizes = ((media.get("media_details") or {}).get("sizes") or {})
            thumb = str(
                (sizes.get("medium_large") or {}).get("source_url")
                or (sizes.get("large") or {}).get("source_url")
                or source_url
            )
            preview = str((sizes.get("large") or {}).get("source_url") or source_url)
            # WordPress generates -scaled.jpg (2560x1440); strip -scaled for the 4K original
            original = re.sub(r"-scaled(\.[a-zA-Z0-9]+)$", r"\1", source_url)

            title = html.unescape(
                re.sub(r"<[^>]+>", "", str((p.get("title") or {}).get("rendered") or ""))
            ).strip()
            post_cats = [cat_map[cid] for cid in (p.get("categories") or []) if cid in cat_map]
            artist = f"Frame Art Hub · {post_cats[0]}" if post_cats else "Frame Art Hub"

            artworks.append(
                {
                    "id": f"framearthub:{pid}",
                    "r2_key": f"framearthub:{pid}",
                    "source": "framearthub",
                    "title": title or f"Artwork #{pid}",
                    "artist": artist,
                    "href": "",
                    "page_url": str(p.get("link") or "https://framearthub.com"),
                    "orientation": "landscape",
                    "thumb_url": thumb,
                    "preview_url": preview,
                    "original_url": original,
                }
            )

        total_pages = int(headers.get("X-WP-TotalPages") or headers.get("x-wp-totalpages") or 1)
        total = int(headers.get("X-WP-Total") or headers.get("x-wp-total") or len(artworks))
        result = {
            "categories": cats,
            "artworks": artworks,
            "page": pg,
            "last_page": total_pages,
            "total": total,
        }
        return self._cache_set(cache_key, result)
