/**
 * reframed-art-card.js
 *
 * Registers two custom Lovelace cards backed by the `reframed_art` integration:
 *   1. custom:reframed-art-controls-card  — compact slideshow controls + Browse link
 *   2. custom:reframed-art-card           — full Reframed Gallery browser & playlist manager
 */

const API_BASE = "/api/reframed_art";

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

async function apiFetch(hass, path, options = {}) {
  const url = `${API_BASE}${path}`;
  const init = {
    method: options.method || "GET",
    headers: { ...(options.headers || {}) },
  };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  const resp = hass.fetchWithAuth
    ? await hass.fetchWithAuth(url, init)
    : await fetch(url, {
        ...init,
        headers: {
          ...init.headers,
          ...(hass.auth?.data?.access_token
            ? { Authorization: `Bearer ${hass.auth.data.access_token}` }
            : {}),
        },
      });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.message || data.error || `HTTP ${resp.status}`);
  }
  return data;
}

function navigateTo(path) {
  if (!path) return;
  window.history.pushState(null, "", path);
  window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
}

function formatMatte(m) {
  return String(m || "none")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function formatNextRotation(iso) {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "";
  const diffSec = Math.round((ms - Date.now()) / 1000);
  if (diffSec <= 0) return "Next soon";
  if (diffSec < 60) return "Next <1 min";
  const mins = Math.round(diffSec / 60);
  if (mins < 60) return `Next in ${mins} min`;
  const hrs = Math.floor(mins / 60);
  const rem = mins % 60;
  return rem ? `Next in ${hrs}h ${rem}m` : `Next in ${hrs}h`;
}

function sourceLabel(art) {
  const src = String(art?.source || "").toLowerCase();
  const key = String(art?.r2_key || "");
  if (src === "wallhaven" || key.startsWith("wallhaven:")) return "Wallhaven";
  if (src === "framearthub" || key.startsWith("framearthub:")) return "Frame Art Hub";
  return "Reframed";
}

/* ============================================================================
 * 1. Compact Controls Card (for TV Art Tab)
 * ========================================================================== */

class ReframedArtControlsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._state = null;
    this._pendingPosts = 0;
    this._msg = "";
    this._loaded = false;
    this._lastSensorSig = "";
    this._stateSeq = 0;
    this._postSeq = 0;
    this._clockTimer = null;
  }

  connectedCallback() {
    this._startClock();
  }

  disconnectedCallback() {
    if (this._clockTimer) {
      clearInterval(this._clockTimer);
      this._clockTimer = null;
    }
  }

  _startClock() {
    if (this._clockTimer) return;
    this._clockTimer = setInterval(() => {
      if (this._state?.slideshow_enabled && this._state?.tv_art_mode_on && this._state?.next_rotation_at) {
        this._updateSubtitle();
      }
    }, 30000);
  }

  setConfig(config) {
    this._config = {
      browse_path: "/my-home/reframed",
      title: "Reframed Slideshow",
      ...(config || {}),
    };
  }

  _computeSensorSig(hass) {
    const artSw = this._state?.art_mode_switch || "switch.living_room_samsung_tv_art_mode";
    return [
      hass.states["switch.reframed_art_slideshow"]?.state,
      hass.states["switch.reframed_art_shuffle"]?.state,
      hass.states["select.reframed_art_playlist"]?.state,
      hass.states["select.reframed_art_interval"]?.state,
      hass.states["sensor.reframed_art_current_artwork"]?.state,
      hass.states["sensor.reframed_art_current_artwork"]?.attributes?.busy,
      hass.states["sensor.reframed_art_current_artwork"]?.attributes?.playlist_count,
      hass.states[artSw]?.state,
    ].join("|");
  }

  set hass(hass) {
    this._hass = hass;
    const sig = this._computeSensorSig(hass);
    if (!this._loaded) {
      this._loaded = true;
      this._lastSensorSig = sig;
      this._renderSkeleton();
      this._loadState();
      return;
    }
    if (sig !== this._lastSensorSig) {
      this._lastSensorSig = sig;
      this._loadState();
    }
  }

  getCardSize() {
    return 2;
  }

  async _loadState() {
    if (!this._hass) return;
    const seq = ++this._stateSeq;
    try {
      const state = await apiFetch(this._hass, "/state");
      if (seq !== this._stateSeq) return;
      this._state = state;
      this._updateView();
    } catch (err) {
      if (seq !== this._stateSeq) return;
      this._msg = err.message;
      this._updateView();
    }
  }

  async _post(endpoint, body) {
    if (!this._hass) return;
    const postSeq = ++this._postSeq;
    this._stateSeq++;
    this._pendingPosts += 1;
    this._msg = "";
    this._updateView();
    try {
      const res = await apiFetch(this._hass, endpoint, { method: "POST", body });
      if (postSeq === this._postSeq) {
        this._stateSeq++;
        this._state = res.state || res;
      }
      if (res.result?.error) {
        this._msg = res.result.error;
      } else if (res.result?.skipped) {
        this._msg = res.result.reason || "Skipped";
      }
    } catch (err) {
      this._msg = err.message;
    } finally {
      this._pendingPosts = Math.max(0, this._pendingPosts - 1);
      this._updateView();
    }
  }

  _renderSkeleton() {
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        .card {
          background: var(--ha-card-background, var(--card-background-color, #1c1c1e));
          border: 1px solid var(--ha-card-border-color, var(--divider-color, rgba(255,255,255,0.08)));
          border-radius: var(--ha-card-border-radius, 20px);
          padding: 12px 14px;
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, inherit);
          display: flex;
          flex-direction: column;
          gap: 10px;
          box-sizing: border-box;
        }
        .top {
          display: flex;
          align-items: center;
          gap: 10px;
        }
        .top-link {
          display: flex;
          align-items: center;
          gap: 10px;
          flex: 1;
          min-width: 0;
          cursor: pointer;
          border-radius: 10px;
          transition: opacity 0.15s ease;
        }
        .top-link:hover { opacity: 0.86; }
        .thumb {
          width: 56px;
          height: 32px;
          border-radius: 8px;
          background: var(--secondary-background-color, rgba(128,128,128,0.16));
          overflow: hidden;
          flex-shrink: 0;
          display: flex;
          align-items: center;
          justify-content: center;
          color: var(--secondary-text-color);
        }
        .thumb img {
          width: 100%;
          height: 100%;
          object-fit: cover;
          display: block;
        }
        .meta {
          flex: 1;
          min-width: 0;
        }
        .title {
          font-size: 13.5px;
          font-weight: 600;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
          line-height: 1.25;
        }
        .sub {
          font-size: 12px;
          color: var(--secondary-text-color);
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
          line-height: 1.25;
          margin-top: 2px;
        }
        .browse-btn {
          border: none;
          border-radius: 999px;
          padding: 7px 12px;
          background: var(--primary-color);
          color: var(--text-primary-color, #fff);
          font-size: 12.5px;
          font-weight: 600;
          cursor: pointer;
          display: inline-flex;
          align-items: center;
          gap: 5px;
          flex-shrink: 0;
          transition: opacity 0.15s ease;
        }
        .browse-btn:hover { opacity: 0.9; }
        .row {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        select {
          background: var(--secondary-background-color, rgba(128,128,128,0.14));
          color: var(--primary-text-color);
          border: 1px solid var(--divider-color, rgba(255,255,255,0.08));
          border-radius: 999px;
          padding: 6px 10px;
          font-size: 12.5px;
          outline: none;
          cursor: pointer;
          min-width: 0;
        }
        select.pl { flex: 1 1 120px; }
        select.iv { flex: 0 1 92px; }
        .pill {
          border: 1px solid var(--divider-color, rgba(255,255,255,0.08));
          background: var(--secondary-background-color, rgba(128,128,128,0.14));
          color: var(--primary-text-color);
          border-radius: 999px;
          height: 32px;
          padding: 0 10px;
          font-size: 12.5px;
          font-weight: 500;
          cursor: pointer;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          gap: 4px;
          transition: background 0.15s ease, opacity 0.15s ease;
        }
        .pill.active {
          background: var(--primary-color);
          color: var(--text-primary-color, #fff);
          border-color: transparent;
        }
        .pill.standby {
          background: rgba(255, 167, 38, 0.16);
          color: #ffb74d;
          border-color: rgba(255, 167, 38, 0.35);
        }
        .pill:disabled { opacity: 0.45; cursor: not-allowed; }
        .pill ha-icon, .browse-btn ha-icon { --mdc-icon-size: 16px; }
        .err {
          font-size: 11.5px;
          color: var(--error-color, #ef5350);
          margin-top: -2px;
        }
      </style>
      <div class="card">
        <div class="top">
          <div class="top-link" id="open-gallery" title="Open Reframed Gallery">
            <div class="thumb" id="thumb"><ha-icon icon="mdi:palette-swatch"></ha-icon></div>
            <div class="meta">
              <div class="title" id="title">Reframed Slideshow</div>
              <div class="sub" id="sub">Loading…</div>
            </div>
          </div>
          <button class="browse-btn" id="browse">
            <ha-icon icon="mdi:image-search-outline"></ha-icon>
            <span>Browse</span>
          </button>
        </div>
        <div class="row">
          <select class="pl" id="pl"></select>
          <select class="iv" id="iv"></select>
          <button class="pill" id="play" title="Toggle slideshow">
            <ha-icon id="play-icon" icon="mdi:play"></ha-icon>
          </button>
          <button class="pill" id="next" title="Next artwork now">
            <ha-icon icon="mdi:skip-next"></ha-icon>
          </button>
          <button class="pill" id="shuf" title="Shuffle">
            <ha-icon icon="mdi:shuffle-variant"></ha-icon>
          </button>
        </div>
        <div class="err" id="err" style="display:none"></div>
      </div>
    `;

    const $ = (id) => this.shadowRoot.getElementById(id);
    $("open-gallery").addEventListener("click", () => navigateTo(this._config.browse_path));
    $("browse").addEventListener("click", () => navigateTo(this._config.browse_path));
    $("pl").addEventListener("change", (e) =>
      this._post("/playlist", { action: "select", name: e.target.value })
    );
    $("iv").addEventListener("change", (e) =>
      this._post("/control", { action: "set_interval", interval: e.target.value })
    );
    $("play").addEventListener("click", () => {
      if (!this._state) return;
      this._post("/control", {
        action: "set_slideshow",
        enabled: !this._state.slideshow_enabled,
      });
    });
    $("next").addEventListener("click", () =>
      this._post("/control", { action: "next", wake: false })
    );
    $("shuf").addEventListener("click", () => {
      if (!this._state) return;
      this._post("/control", {
        action: "set_shuffle",
        enabled: !this._state.shuffle,
      });
    });
  }

  _updateSubtitle() {
    const subEl = this.shadowRoot?.getElementById("sub");
    const s = this._state;
    if (!subEl || !s) return;

    const busy = this._pendingPosts > 0 || s.is_busy;
    const activePl = s.active_playlist;
    const count = (s.playlists?.[activePl] || []).length;
    const cur = s.current_artwork;
    const enabled = Boolean(s.slideshow_enabled);
    const artOn = Boolean(s.tv_art_mode_on);
    const activelyRunning = enabled && artOn;
    const pausedByTv = enabled && !artOn;
    const nextIn = activelyRunning ? formatNextRotation(s.next_rotation_at) : "";
    const statusLabel = activelyRunning
      ? `${s.interval}${nextIn ? ` · ${nextIn}` : ""}`
      : pausedByTv
      ? "Paused (Art Mode off)"
      : "Paused";

    if (cur?.thumb_url) {
      subEl.textContent = `${cur.artist || ""}${
        cur.artist ? " · " : ""
      }${statusLabel}${busy ? " · Updating…" : ""}`;
    } else {
      subEl.textContent = `${count} ${count === 1 ? "artwork" : "artworks"} in ${activePl} · ${
        activelyRunning ? `Every ${statusLabel}` : statusLabel
      }${busy ? " · Updating…" : ""}`;
    }
  }

  _updateView() {
    const $ = (id) => this.shadowRoot.getElementById(id);
    const s = this._state;
    if (!s) return;

    const busy = this._pendingPosts > 0 || s.is_busy;
    const activePl = s.active_playlist;
    const count = (s.playlists?.[activePl] || []).length;
    const cur = s.current_artwork;
    const enabled = Boolean(s.slideshow_enabled);
    const artOn = Boolean(s.tv_art_mode_on);
    const activelyRunning = enabled && artOn;
    const pausedByTv = enabled && !artOn;

    if (cur?.thumb_url) {
      $("thumb").innerHTML = `<img src="${esc(cur.thumb_url)}" alt="">`;
      $("title").textContent = cur.title || this._config.title;
    } else {
      $("thumb").innerHTML = `<ha-icon icon="mdi:palette-swatch"></ha-icon>`;
      $("title").textContent = this._config.title;
    }
    this._updateSubtitle();

    const plSel = $("pl");
    const names = Object.keys(s.playlists || {});
    plSel.innerHTML = names
      .map(
        (n) =>
          `<option value="${esc(n)}" ${n === activePl ? "selected" : ""}>${esc(n)} (${
            (s.playlists[n] || []).length
          })</option>`
      )
      .join("");

    const ivSel = $("iv");
    ivSel.innerHTML = (s.intervals || [])
      .map(
        (iv) =>
          `<option value="${esc(iv)}" ${iv === s.interval ? "selected" : ""}>${esc(iv)}</option>`
      )
      .join("");

    const playBtn = $("play");
    playBtn.classList.toggle("active", activelyRunning);
    playBtn.classList.toggle("standby", pausedByTv);
    playBtn.title = activelyRunning
      ? "Slideshow running — click to pause"
      : pausedByTv
      ? "Slideshow paused (Art Mode is off) — click to disable"
      : "Slideshow paused — click to start";
    $("play-icon").setAttribute(
      "icon",
      activelyRunning ? "mdi:pause" : pausedByTv ? "mdi:pause-circle-outline" : "mdi:play"
    );
    $("shuf").classList.toggle("active", Boolean(s.shuffle));
    const nextBtn = $("next");
    nextBtn.disabled = busy || count === 0 || !artOn;
    nextBtn.title = !artOn
      ? "TV Art Mode is off — tap Browse to wake TV"
      : count === 0
      ? "Active playlist is empty"
      : "Next artwork now";
    playBtn.disabled = busy;

    const errText = this._msg || s.last_error || "";
    $("err").textContent = errText;
    $("err").style.display = errText ? "block" : "none";
  }
}

/* ============================================================================
 * 2. Full Reframed Gallery Browser & Playlist Manager Card
 * ========================================================================== */

class ReframedArtCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._state = null;
    this._tab = "collections"; // playlist | collections | recent | artists | search
    this._collections = null;
    this._artists = null;
    this._recent = null;
    this._drill = null; // { kind: 'collection'|'artist', path, name, artworks }
    this._searchResults = null;
    this._searchQuery = "";
    this._filterText = "";
    // Wallhaven state
    this._whData = null;
    this._whQuery = "concept art";
    this._whSort = "favorites";
    this._whRange = "1y";
    this._whCats = "100";
    this._whPage = 1;
    // Frame Art Hub state
    this._fahData = null;
    this._fahCategory = "";
    this._fahQuery = "";
    this._fahPage = 1;
    this._loading = false;
    this._pendingPosts = 0;
    this._toast = "";
    this._toastIsErr = false;
    this._lightbox = null; // artwork object
    this._lightboxList = [];
    this._lightboxIdx = -1;
    this._initialized = false;
    this._lastSensorSig = "";
    this._reqSeq = 0;
    this._stateSeq = 0;
    this._postSeq = 0;
    this._dialogResolve = null;
    this._clockTimer = null;
    this._onKeyDown = (e) => {
      if (this._dialogResolve) {
        if (e.key === "Escape") {
          e.preventDefault();
          this._closeDialog(null);
        }
        return;
      }
      if (!this._lightbox) return;
      if (e.key === "Escape") {
        e.preventDefault();
        this._closeLightbox();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        this._stepLightbox(-1);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        this._stepLightbox(1);
      }
    };
  }

  connectedCallback() {
    window.addEventListener("keydown", this._onKeyDown);
    if (!this._clockTimer) {
      this._clockTimer = setInterval(() => {
        const badge = this.shadowRoot?.getElementById("h-next-in");
        if (badge && this._state?.slideshow_enabled && this._state?.tv_art_mode_on && this._state?.next_rotation_at) {
          badge.textContent = formatNextRotation(this._state.next_rotation_at);
        }
      }, 30000);
    }
  }

  disconnectedCallback() {
    window.removeEventListener("keydown", this._onKeyDown);
    clearTimeout(this._toastTimer);
    if (this._clockTimer) {
      clearInterval(this._clockTimer);
      this._clockTimer = null;
    }
    if (this._dialogResolve) {
      this._dialogResolve(null);
      this._dialogResolve = null;
    }
  }

  setConfig(config) {
    this._config = {
      title: "Reframed Gallery",
      ...(config || {}),
    };
  }

  _computeSensorSig(hass) {
    const artSw = this._state?.art_mode_switch || "switch.living_room_samsung_tv_art_mode";
    return [
      hass.states["switch.reframed_art_slideshow"]?.state,
      hass.states["select.reframed_art_playlist"]?.state,
      hass.states["sensor.reframed_art_current_artwork"]?.state,
      hass.states["sensor.reframed_art_current_artwork"]?.attributes?.busy,
      hass.states["sensor.reframed_art_current_artwork"]?.attributes?.managed_slot_count,
      hass.states[artSw]?.state,
    ].join("|");
  }

  set hass(hass) {
    this._hass = hass;
    const sig = this._computeSensorSig(hass);
    if (!this._initialized) {
      this._initialized = true;
      this._lastSensorSig = sig;
      this._mount();
      this._bootstrap();
      return;
    }
    if (sig !== this._lastSensorSig) {
      this._lastSensorSig = sig;
      this._refreshStateOnly();
    }
  }

  getCardSize() {
    return 10;
  }

  async _bootstrap() {
    await this._refreshStateOnly();
    // Default to playlist tab if user already picked artworks, otherwise Collections
    const active = this._state?.active_playlist;
    const count = (this._state?.playlists?.[active] || []).length;
    this._tab = count > 0 ? "playlist" : "collections";
    this._renderHeader();
    this._renderTabs();
    await this._ensureTabData();
  }

  async _refreshStateOnly() {
    if (!this._hass) return;
    const seq = ++this._stateSeq;
    try {
      const state = await apiFetch(this._hass, "/state");
      if (seq !== this._stateSeq) return;
      this._state = state;
      this._renderHeader();
      this._renderTabs();
      if (this._tab === "playlist") this._renderContent();
      else this._syncSelectionBadges();
    } catch (err) {
      if (seq !== this._stateSeq) return;
      this._showToast(err.message, true);
    }
  }

  _showToast(msg, isErr = false) {
    this._toast = msg;
    this._toastIsErr = isErr;
    const el = this.shadowRoot.getElementById("toast");
    if (!el) return;
    el.textContent = msg;
    el.className = `toast ${isErr ? "err" : "ok"} ${msg ? "show" : ""}`;
    clearTimeout(this._toastTimer);
    if (msg) {
      this._toastTimer = setTimeout(() => {
        el.classList.remove("show");
      }, isErr ? 5500 : 3000);
    }
  }

  _activePlaylistSet() {
    const pl = this._state?.active_playlist;
    const items = this._state?.playlists?.[pl] || [];
    return new Set(items.map((x) => x.r2_key));
  }

  async _post(endpoint, body, successMsg = "") {
    if (!this._hass) return null;
    const postSeq = ++this._postSeq;
    this._stateSeq++;
    this._pendingPosts += 1;
    this._renderHeader();
    try {
      const res = await apiFetch(this._hass, endpoint, { method: "POST", body });
      if (postSeq === this._postSeq) {
        this._stateSeq++;
        this._state = res.state || res;
      }
      if (res.result?.error) {
        this._showToast(res.result.error, true);
      } else if (res.result?.skipped) {
        this._showToast(res.result.reason || "Skipped", false);
      } else if (successMsg) {
        this._showToast(successMsg, false);
      }
      if (postSeq === this._postSeq) {
        this._renderTabs();
        if (this._tab === "playlist") this._renderContent();
        else this._syncSelectionBadges();
        if (this._lightbox) this._renderLightbox();
      }
      return res;
    } catch (err) {
      this._showToast(err.message, true);
      return null;
    } finally {
      this._pendingPosts = Math.max(0, this._pendingPosts - 1);
      this._renderHeader();
    }
  }

  _scrollToTabs() {
    const tabs = this.shadowRoot?.getElementById("tabs");
    if (tabs) {
      tabs.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  _closeLightbox() {
    this._lightbox = null;
    this._lightboxList = [];
    this._lightboxIdx = -1;
    this._renderLightbox();
  }

  _stepLightbox(delta) {
    if (!this._lightboxList || this._lightboxList.length <= 1) return;
    const len = this._lightboxList.length;
    this._lightboxIdx = (this._lightboxIdx + delta + len) % len;
    this._lightbox = this._lightboxList[this._lightboxIdx];
    this._renderLightbox();
  }

  async _ensureTabData() {
    this._renderContent();
    if (this._tab === "collections" && !this._collections) {
      const seq = ++this._reqSeq;
      this._loading = true;
      this._renderContent();
      try {
        const res = await apiFetch(this._hass, "/collections");
        if (seq !== this._reqSeq) return;
        this._collections = res.collections || [];
      } catch (err) {
        if (seq === this._reqSeq) this._showToast(err.message, true);
      } finally {
        if (seq === this._reqSeq) {
          this._loading = false;
          this._renderContent();
        }
      }
    } else if (this._tab === "artists" && !this._artists) {
      const seq = ++this._reqSeq;
      this._loading = true;
      this._renderContent();
      try {
        const res = await apiFetch(this._hass, "/artists");
        if (seq !== this._reqSeq) return;
        this._artists = res.artists || [];
      } catch (err) {
        if (seq === this._reqSeq) this._showToast(err.message, true);
      } finally {
        if (seq === this._reqSeq) {
          this._loading = false;
          this._renderContent();
        }
      }
    } else if (this._tab === "recent" && !this._recent) {
      const seq = ++this._reqSeq;
      this._loading = true;
      this._renderContent();
      try {
        const res = await apiFetch(this._hass, "/browse?path=/recent");
        if (seq !== this._reqSeq) return;
        this._recent = res.artworks || [];
      } catch (err) {
        if (seq === this._reqSeq) this._showToast(err.message, true);
      } finally {
        if (seq === this._reqSeq) {
          this._loading = false;
          this._renderContent();
        }
      }
    } else if (this._tab === "wallhaven" && !this._whData) {
      await this._loadWallhaven();
    } else if (this._tab === "framearthub" && !this._fahData) {
      await this._loadFrameArtHub();
    }
  }

  async _loadWallhaven() {
    const seq = ++this._reqSeq;
    this._loading = true;
    this._renderContent();
    try {
      const params = new URLSearchParams({
        q: this._whQuery,
        sorting: this._whSort,
        topRange: this._whRange,
        categories: this._whCats,
        page: String(this._whPage),
      });
      const data = await apiFetch(this._hass, `/wallhaven?${params.toString()}`);
      if (seq !== this._reqSeq) return;
      this._whData = data;
    } catch (err) {
      if (seq === this._reqSeq) this._showToast(err.message, true);
    } finally {
      if (seq === this._reqSeq) {
        this._loading = false;
        this._renderContent();
      }
    }
  }

  async _loadFrameArtHub() {
    const seq = ++this._reqSeq;
    this._loading = true;
    this._renderContent();
    try {
      const params = new URLSearchParams({
        page: String(this._fahPage),
      });
      if (this._fahCategory) params.set("category", String(this._fahCategory));
      if (this._fahQuery.trim()) params.set("q", this._fahQuery.trim());
      const data = await apiFetch(this._hass, `/framearthub?${params.toString()}`);
      if (seq !== this._reqSeq) return;
      this._fahData = data;
    } catch (err) {
      if (seq === this._reqSeq) this._showToast(err.message, true);
    } finally {
      if (seq === this._reqSeq) {
        this._loading = false;
        this._renderContent();
      }
    }
  }

  async _openDrill(kind, path, name) {
    const seq = ++this._reqSeq;
    this._drill = { kind, path, name, artworks: null };
    this._loading = true;
    this._renderContent();
    try {
      const res = await apiFetch(
        this._hass,
        `/browse?path=${encodeURIComponent(path)}`
      );
      if (seq !== this._reqSeq) return;
      this._drill = { kind, path, name, artworks: res.artworks || [] };
    } catch (err) {
      if (seq === this._reqSeq) {
        this._showToast(err.message, true);
        this._drill = null;
      }
    } finally {
      if (seq === this._reqSeq) {
        this._loading = false;
        this._renderContent();
      }
    }
  }

  async _runSearch(q) {
    const trimmed = q.trim();
    this._searchQuery = trimmed;
    if (trimmed.length < 2) {
      this._reqSeq++;
      this._loading = false;
      this._searchResults = null;
      this._renderContent();
      return;
    }
    const seq = ++this._reqSeq;
    this._loading = true;
    this._renderContent();
    try {
      const res = await apiFetch(
        this._hass,
        `/search?q=${encodeURIComponent(trimmed)}&limit=28`
      );
      if (seq !== this._reqSeq) return;
      this._searchResults = res;
    } catch (err) {
      if (seq === this._reqSeq) this._showToast(err.message, true);
    } finally {
      if (seq === this._reqSeq) {
        this._loading = false;
        this._renderContent();
      }
    }
  }

  async _toggleArtwork(art) {
    const inPl = this._activePlaylistSet().has(art.r2_key);
    const pl = this._state.active_playlist;
    if (inPl) {
      await this._post(
        "/playlist",
        { action: "remove_item", playlist: pl, r2_key: art.r2_key },
        `Removed "${art.title}"`
      );
    } else {
      await this._post(
        "/playlist",
        { action: "add_item", playlist: pl, item: art },
        `Added "${art.title}" to ${pl}`
      );
    }
  }

  _mount() {
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        * { box-sizing: border-box; }
        .shell {
          display: flex;
          flex-direction: column;
          gap: 14px;
          color: var(--primary-text-color);
          font-family: var(--paper-font-body1_-_font-family, inherit);
        }
        .panel {
          background: var(--ha-card-background, var(--card-background-color, #1c1c1e));
          border: 1px solid var(--ha-card-border-color, var(--divider-color, rgba(255,255,255,0.08)));
          border-radius: var(--ha-card-border-radius, 20px);
          padding: 16px;
        }
        .hdr-top {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          flex-wrap: wrap;
        }
        .now {
          display: flex;
          align-items: center;
          gap: 12px;
          min-width: 0;
          flex: 1 1 240px;
        }
        .now-thumb {
          width: 84px;
          height: 47px;
          border-radius: 10px;
          background: var(--secondary-background-color, rgba(128,128,128,0.16));
          overflow: hidden;
          flex-shrink: 0;
          display: flex;
          align-items: center;
          justify-content: center;
          color: var(--secondary-text-color);
        }
        .now-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
        .now-meta { min-width: 0; }
        .now-title {
          font-size: 16px;
          font-weight: 600;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
        }
        .now-sub {
          font-size: 12.5px;
          color: var(--secondary-text-color);
          margin-top: 2px;
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
        }
        .badge {
          font-size: 11px;
          padding: 2px 8px;
          border-radius: 999px;
          background: var(--secondary-background-color, rgba(128,128,128,0.18));
          color: var(--primary-text-color);
        }
        .badge.on {
          background: rgba(76, 175, 80, 0.22);
          color: #81c784;
        }
        .controls-grid {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
          margin-top: 12px;
          padding-top: 12px;
          border-top: 1px solid var(--divider-color, rgba(255,255,255,0.08));
        }
        select, input[type="text"], input[type="search"] {
          background: var(--secondary-background-color, rgba(128,128,128,0.14));
          color: var(--primary-text-color);
          border: 1px solid var(--divider-color, rgba(255,255,255,0.1));
          border-radius: 999px;
          padding: 7px 12px;
          font-size: 13px;
          outline: none;
          min-width: 0;
          max-width: 100%;
        }
        .controls-grid select { min-width: 0; max-width: 100%; }
        select:focus, input:focus { border-color: var(--primary-color); }
        .btn {
          border: 1px solid var(--divider-color, rgba(255,255,255,0.1));
          background: var(--secondary-background-color, rgba(128,128,128,0.14));
          color: var(--primary-text-color);
          border-radius: 999px;
          padding: 7px 12px;
          font-size: 13px;
          font-weight: 500;
          cursor: pointer;
          display: inline-flex;
          align-items: center;
          gap: 5px;
          transition: background 0.15s ease, opacity 0.15s ease;
        }
        .btn:hover:not(:disabled) { filter: brightness(1.12); }
        .btn:disabled { opacity: 0.45; cursor: not-allowed; }
        .btn.primary, .btn.active {
          background: var(--primary-color);
          color: var(--text-primary-color, #fff);
          border-color: transparent;
        }
        .btn.standby {
          background: rgba(255, 167, 38, 0.16);
          color: #ffb74d;
          border-color: rgba(255, 167, 38, 0.35);
        }
        .btn.danger { color: var(--error-color, #ef5350); }
        .btn.icon-only { padding: 7px; }
        .btn ha-icon { --mdc-icon-size: 17px; }
        .spacer { flex: 1; }

        .tabs {
          display: flex;
          gap: 10px;
          flex-wrap: wrap;
          align-items: center;
        }
        .tab-group {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          flex-wrap: wrap;
          padding: 4px 6px 4px 10px;
          border-radius: 16px;
          background: var(--secondary-background-color, rgba(128,128,128,0.09));
          border: 1px solid var(--divider-color, rgba(255,255,255,0.08));
        }
        .tab-group-label {
          font-size: 10.5px;
          font-weight: 700;
          letter-spacing: 0.06em;
          text-transform: uppercase;
          color: var(--secondary-text-color);
          opacity: 0.8;
          margin-right: 4px;
          user-select: none;
        }
        .tab {
          border: none;
          background: var(--secondary-background-color, rgba(128,128,128,0.14));
          color: var(--secondary-text-color);
          border-radius: 999px;
          padding: 7px 13px;
          font-size: 13px;
          font-weight: 600;
          cursor: pointer;
          display: inline-flex;
          align-items: center;
          gap: 6px;
        }
        .tab-group .tab {
          background: transparent;
          padding: 6px 11px;
        }
        .tab-group .tab:hover:not(.active) {
          background: rgba(128,128,128,0.14);
          color: var(--primary-text-color);
        }
        .tab.active {
          background: var(--primary-color);
          color: var(--text-primary-color, #fff);
        }
        .tab ha-icon { --mdc-icon-size: 16px; }

        .toolbar {
          display: flex;
          align-items: center;
          gap: 10px;
          margin-bottom: 14px;
          flex-wrap: wrap;
        }
        .search-input {
          flex: 1 1 220px;
          max-width: 440px;
        }

        .grid {
          display: grid;
          grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
          gap: 12px;
        }
        @media (max-width: 600px) {
          .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
          .panel { padding: 12px; }
        }

        .tile {
          position: relative;
          border-radius: 14px;
          overflow: hidden;
          background: var(--secondary-background-color, rgba(128,128,128,0.14));
          border: 2px solid transparent;
          transition: transform 0.14s ease, border-color 0.14s ease;
          display: flex;
          flex-direction: column;
        }
        .tile.selected { border-color: var(--primary-color); }
        .tile.on-tv { border-color: #66bb6a; }
        .tile-media {
          position: relative;
          aspect-ratio: 16 / 9;
          background: rgba(0, 0, 0, 0.25);
          cursor: pointer;
          overflow: hidden;
        }
        .tile-status {
          position: absolute;
          top: 8px;
          left: 8px;
          font-size: 10.5px;
          font-weight: 600;
          padding: 3px 8px;
          border-radius: 999px;
          background: rgba(18, 18, 22, 0.76);
          color: #e0e0e0;
          backdrop-filter: blur(6px);
          display: inline-flex;
          align-items: center;
          gap: 4px;
          pointer-events: none;
        }
        .tile-status.live {
          background: rgba(46, 125, 50, 0.88);
          color: #fff;
        }
        .tile-status ha-icon { --mdc-icon-size: 13px; }
        .tile-source {
          position: absolute;
          bottom: 8px;
          left: 8px;
          font-size: 10px;
          font-weight: 600;
          padding: 2px 7px;
          border-radius: 999px;
          background: rgba(0, 0, 0, 0.62);
          color: rgba(255, 255, 255, 0.88);
          backdrop-filter: blur(4px);
          pointer-events: none;
        }
        .tile-media img {
          width: 100%;
          height: 100%;
          object-fit: cover;
          display: block;
          transition: transform 0.25s ease;
        }
        .tile:hover .tile-media img { transform: scale(1.03); }
        .tile-check {
          position: absolute;
          top: 8px;
          right: 8px;
          width: 32px;
          height: 32px;
          border-radius: 999px;
          border: none;
          background: rgba(18, 18, 22, 0.72);
          color: #fff;
          backdrop-filter: blur(6px);
          cursor: pointer;
          display: flex;
          align-items: center;
          justify-content: center;
          transition: background 0.15s ease, transform 0.12s ease;
        }
        .tile-check:hover { transform: scale(1.08); }
        .tile-check.in { background: var(--primary-color); }
        .tile-check ha-icon { --mdc-icon-size: 18px; }
        .tile-count {
          position: absolute;
          bottom: 8px;
          right: 8px;
          font-size: 11px;
          font-weight: 600;
          padding: 2px 8px;
          border-radius: 999px;
          background: rgba(0, 0, 0, 0.65);
          color: #fff;
          backdrop-filter: blur(4px);
        }
        .tile-info {
          padding: 9px 10px;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 6px;
        }
        .tile-text { min-width: 0; flex: 1; }
        .tile-title {
          font-size: 13px;
          font-weight: 600;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
        }
        .tile-sub {
          font-size: 11.5px;
          color: var(--secondary-text-color);
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
          margin-top: 1px;
        }
        .tile-actions {
          display: flex;
          gap: 3px;
          flex-shrink: 0;
        }
        .mini-btn {
          width: 28px;
          height: 28px;
          border-radius: 999px;
          border: none;
          background: rgba(128, 128, 128, 0.16);
          color: var(--primary-text-color);
          cursor: pointer;
          display: inline-flex;
          align-items: center;
          justify-content: center;
        }
        .mini-btn:hover:not(:disabled) { background: var(--primary-color); color: #fff; }
        .mini-btn.danger:hover:not(:disabled) { background: var(--error-color, #ef5350); color: #fff; }
        .mini-btn:disabled { opacity: 0.3; cursor: not-allowed; }
        .mini-btn ha-icon { --mdc-icon-size: 15px; }

        .chips {
          display: flex;
          flex-wrap: wrap;
          gap: 8px;
          margin-bottom: 14px;
        }
        .chip {
          border: 1px solid var(--divider-color, rgba(255,255,255,0.1));
          background: var(--secondary-background-color, rgba(128,128,128,0.14));
          color: var(--primary-text-color);
          border-radius: 999px;
          padding: 6px 12px;
          font-size: 12.5px;
          cursor: pointer;
          display: inline-flex;
          align-items: center;
          gap: 5px;
        }
        .chip:hover { border-color: var(--primary-color); }

        .empty {
          text-align: center;
          padding: 42px 16px;
          color: var(--secondary-text-color);
          font-size: 14px;
        }
        .empty ha-icon {
          --mdc-icon-size: 40px;
          opacity: 0.45;
          display: block;
          margin: 0 auto 10px;
        }

        .toast {
          position: fixed;
          bottom: 20px;
          left: 50%;
          transform: translateX(-50%) translateY(20px);
          padding: 10px 18px;
          border-radius: 999px;
          font-size: 13px;
          font-weight: 500;
          color: #fff;
          background: rgba(24, 24, 28, 0.94);
          box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
          opacity: 0;
          pointer-events: none;
          transition: opacity 0.2s ease, transform 0.2s ease;
          z-index: 9999;
        }
        .toast.err { background: #c62828; }
        .toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }

        .modal-bg {
          position: fixed;
          inset: 0;
          background: rgba(0, 0, 0, 0.78);
          backdrop-filter: blur(8px);
          display: none;
          align-items: center;
          justify-content: center;
          padding: 16px;
          z-index: 9998;
        }
        .modal-bg.open { display: flex; }
        .modal {
          background: var(--ha-card-background, var(--card-background-color, #1c1c1e));
          border-radius: 20px;
          max-width: 820px;
          width: 100%;
          overflow: hidden;
          box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55);
          border: 1px solid rgba(255, 255, 255, 0.12);
        }
        .modal-media {
          position: relative;
          background: #000;
        }
        .modal img {
          width: 100%;
          aspect-ratio: 16 / 9;
          object-fit: cover;
          display: block;
          background: #000;
        }
        .modal-nav {
          position: absolute;
          top: 50%;
          transform: translateY(-50%);
          width: 40px;
          height: 40px;
          border-radius: 999px;
          border: 1px solid rgba(255, 255, 255, 0.2);
          background: rgba(18, 18, 22, 0.68);
          color: #fff;
          backdrop-filter: blur(6px);
          cursor: pointer;
          display: flex;
          align-items: center;
          justify-content: center;
          transition: background 0.15s ease, transform 0.12s ease;
        }
        .modal-nav:hover { background: rgba(18, 18, 22, 0.92); transform: translateY(-50%) scale(1.06); }
        .modal-nav.prev { left: 12px; }
        .modal-nav.next { right: 12px; }
        .modal-nav ha-icon { --mdc-icon-size: 22px; }
        .modal-pos {
          position: absolute;
          bottom: 10px;
          right: 12px;
          font-size: 11.5px;
          font-weight: 600;
          padding: 3px 9px;
          border-radius: 999px;
          background: rgba(18, 18, 22, 0.74);
          color: #fff;
          backdrop-filter: blur(4px);
        }
        .modal-body {
          padding: 16px;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          flex-wrap: wrap;
        }
        .modal-title { font-size: 16px; font-weight: 600; }
        .modal-artist { font-size: 13px; color: var(--secondary-text-color); margin-top: 2px; }
        .modal-actions { display: flex; gap: 8px; flex-wrap: wrap; }
        .dialog {
          background: var(--ha-card-background, var(--card-background-color, #1c1c1e));
          border-radius: 18px;
          max-width: 420px;
          width: 100%;
          padding: 18px;
          box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55);
          border: 1px solid rgba(255, 255, 255, 0.12);
          display: flex;
          flex-direction: column;
          gap: 12px;
        }
        .dialog-msg { font-size: 13.5px; color: var(--secondary-text-color); line-height: 1.45; }
        .dialog input { width: 100%; border-radius: 12px; padding: 9px 12px; }
        .dialog-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px; }
      </style>

      <div class="shell">
        <div class="panel" id="header"></div>
        <div class="panel">
          <div class="tabs" id="tabs"></div>
          <div id="content" style="margin-top:14px"></div>
        </div>
      </div>

      <div class="modal-bg" id="modal-bg">
        <div class="modal" id="modal"></div>
      </div>
      <div class="modal-bg" id="dialog-bg">
        <div class="dialog" id="dialog"></div>
      </div>
      <div class="toast" id="toast"></div>
    `;

    this.shadowRoot.getElementById("modal-bg").addEventListener("click", (e) => {
      if (e.target.id === "modal-bg") {
        this._closeLightbox();
      }
    });
    this.shadowRoot.getElementById("dialog-bg").addEventListener("click", (e) => {
      if (e.target.id === "dialog-bg") {
        this._closeDialog(null);
      }
    });
  }

  _closeDialog(value) {
    const bg = this.shadowRoot.getElementById("dialog-bg");
    const box = this.shadowRoot.getElementById("dialog");
    if (bg) bg.classList.remove("open");
    if (box) box.innerHTML = "";
    const resolve = this._dialogResolve;
    this._dialogResolve = null;
    if (resolve) resolve(value);
  }

  _openDialog({
    title = "",
    message = "",
    input = false,
    inputValue = "",
    placeholder = "",
    confirmText = "OK",
    cancelText = "Cancel",
    danger = false,
  }) {
    if (this._dialogResolve) this._closeDialog(null);
    return new Promise((resolve) => {
      this._dialogResolve = resolve;
      const bg = this.shadowRoot.getElementById("dialog-bg");
      const box = this.shadowRoot.getElementById("dialog");
      box.innerHTML = `
        <div class="modal-title">${esc(title)}</div>
        ${message ? `<div class="dialog-msg">${esc(message)}</div>` : ""}
        ${
          input
            ? `<input type="text" id="dlg-in" value="${esc(inputValue)}" placeholder="${esc(
                placeholder
              )}">`
            : ""
        }
        <div class="dialog-actions">
          <button class="btn" id="dlg-cancel">${esc(cancelText)}</button>
          <button class="btn ${danger ? "danger" : "primary"}" id="dlg-ok">${esc(
            confirmText
          )}</button>
        </div>
      `;
      const finish = () => {
        if (input) {
          const val = box.querySelector("#dlg-in").value.trim();
          this._closeDialog(val || null);
        } else {
          this._closeDialog(true);
        }
      };
      box.querySelector("#dlg-cancel").addEventListener("click", () => this._closeDialog(null));
      box.querySelector("#dlg-ok").addEventListener("click", finish);
      const inp = box.querySelector("#dlg-in");
      if (inp) {
        inp.addEventListener("keydown", (e) => {
          if (e.key === "Enter") finish();
          else if (e.key === "Escape") this._closeDialog(null);
        });
      }
      bg.classList.add("open");
      if (inp) {
        requestAnimationFrame(() => {
          inp.focus();
          inp.select();
        });
      }
    });
  }

  _renderHeader() {
    const el = this.shadowRoot.getElementById("header");
    if (!el) return;
    const s = this._state;
    if (!s) {
      el.innerHTML = `<div class="now-sub">Connecting to Reframed Art…</div>`;
      return;
    }

    const busy = this._pendingPosts > 0 || s.is_busy;
    const plNames = Object.keys(s.playlists || {});
    const activePl = s.active_playlist;
    const activeCount = (s.playlists?.[activePl] || []).length;
    const cur = s.current_artwork;
    const enabled = Boolean(s.slideshow_enabled);
    const artOn = Boolean(s.tv_art_mode_on);
    const activelyRunning = enabled && artOn;
    const pausedByTv = enabled && !artOn;
    const slotCount = Number(s.managed_slot_count || 0);
    const poolLimit = Number(s.tv_pool_limit || 10);
    const nextIn = activelyRunning ? formatNextRotation(s.next_rotation_at) : "";

    el.innerHTML = `
      <div class="hdr-top">
        <div class="now">
          <button class="btn icon-only" id="h-back" title="Back">
            <ha-icon icon="mdi:arrow-left"></ha-icon>
          </button>
          <div class="now-thumb">
            ${
              cur?.thumb_url
                ? `<img src="${esc(cur.thumb_url)}" alt="">`
                : `<ha-icon icon="mdi:palette-swatch"></ha-icon>`
            }
          </div>
          <div class="now-meta">
            <div class="now-title">${esc(
              cur ? cur.title : "Reframed Art Slideshow"
            )}</div>
            <div class="now-sub">
              <span>${esc(
                cur
                  ? cur.artist
                  : `${activeCount} ${activeCount === 1 ? "artwork" : "artworks"} in "${activePl}"`
              )}</span>
              <span class="badge ${artOn ? "on" : ""}">TV Art Mode ${
                artOn ? "On" : "Off"
              }</span>
              ${nextIn ? `<span class="badge" id="h-next-in">${esc(nextIn)}</span>` : ""}
              <span class="badge" title="Managed Reframed artworks cached on TV">TV Cache ${slotCount}/${poolLimit}</span>
              ${
                s.managed_content_id
                  ? `<span class="badge">Slot ${esc(s.managed_content_id)}</span>`
                  : ""
              }
              ${busy ? `<span class="badge on">Uploading…</span>` : ""}
            </div>
          </div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <button class="btn ${
            activelyRunning ? "active" : pausedByTv ? "standby" : ""
          }" id="h-play" ${busy ? "disabled" : ""} title="${
            activelyRunning
              ? "Slideshow running — click to pause"
              : pausedByTv
              ? "Paused while TV Art Mode is off — click to disable slideshow"
              : "Slideshow paused — click to enable"
          }">
            <ha-icon icon="${
              activelyRunning
                ? "mdi:pause"
                : pausedByTv
                ? "mdi:pause-circle-outline"
                : "mdi:play"
            }"></ha-icon>
            <span>${
              activelyRunning ? "Running" : pausedByTv ? "Paused (Art off)" : "Paused"
            }</span>
          </button>
          <button class="btn" id="h-next" ${busy || activeCount === 0 ? "disabled" : ""}>
            <ha-icon icon="mdi:skip-next"></ha-icon>
            <span>Next</span>
          </button>
          <button class="btn ${s.shuffle ? "active" : ""}" id="h-shuf" title="Shuffle">
            <ha-icon icon="mdi:shuffle-variant"></ha-icon>
          </button>
          ${
            slotCount > 0 || s.managed_content_id
              ? `<button class="btn" id="h-clean" title="Clear all cached Reframed slots from TV" ${
                  busy ? "disabled" : ""
                }><ha-icon icon="mdi:broom"></ha-icon></button>`
              : ""
          }
        </div>
      </div>

      <div class="controls-grid">
        <select id="h-pl" title="Active playlist">
          ${plNames
            .map(
              (n) =>
                `<option value="${esc(n)}" ${n === activePl ? "selected" : ""}>${esc(n)} (${
                  (s.playlists[n] || []).length
                })</option>`
            )
            .join("")}
        </select>
        <button class="btn icon-only" id="h-new" title="New playlist">
          <ha-icon icon="mdi:playlist-plus"></ha-icon>
        </button>
        <button class="btn icon-only" id="h-ren" title="Rename playlist">
          <ha-icon icon="mdi:pencil-outline"></ha-icon>
        </button>
        <button class="btn icon-only danger" id="h-del" title="Delete or clear playlist">
          <ha-icon icon="mdi:trash-can-outline"></ha-icon>
        </button>
        <span class="spacer"></span>
        <select id="h-iv" title="Rotation interval">
          ${(s.intervals || [])
            .map(
              (iv) =>
                `<option value="${esc(iv)}" ${iv === s.interval ? "selected" : ""}>Every ${esc(
                  iv
                )}</option>`
            )
            .join("")}
        </select>
        <select id="h-matte" title="Matte style">
          ${(s.mattes || [])
            .map(
              (m) =>
                `<option value="${esc(m)}" ${m === s.matte_id ? "selected" : ""}>Matte: ${esc(
                  formatMatte(m)
                )}</option>`
            )
            .join("")}
        </select>
      </div>
    `;

    const $ = (id) => el.querySelector(`#${id}`);
    $("h-back").addEventListener("click", () => {
      if (this._drill) {
        this._drill = null;
        this._renderContent();
        return;
      }
      if (this._config?.back_path) {
        navigateTo(this._config.back_path);
      } else if (window.history.length > 1) {
        window.history.back();
      } else {
        navigateTo("/my-home");
      }
    });
    $("h-play").addEventListener("click", () =>
      this._post(
        "/control",
        { action: "set_slideshow", enabled: !s.slideshow_enabled },
        s.slideshow_enabled ? "Slideshow paused" : "Slideshow enabled"
      )
    );
    $("h-next").addEventListener("click", async () => {
      let wake = false;
      if (!s.tv_art_mode_on) {
        wake = Boolean(
          await this._openDialog({
            title: "Wake TV into Art Mode?",
            message:
              "TV is not currently in Art Mode. Wake it into Art Mode to show the next artwork?",
            confirmText: "Wake & Show",
          })
        );
        if (!wake) return;
      }
      this._post("/control", { action: "next", wake }, "Switched artwork on TV");
    });
    $("h-shuf").addEventListener("click", () =>
      this._post("/control", { action: "set_shuffle", enabled: !s.shuffle })
    );
    $("h-clean")?.addEventListener("click", async () => {
      if (slotCount > 1) {
        const ok = await this._openDialog({
          title: "Clear TV Cache Slots?",
          message: `Remove all ${slotCount} managed Reframed slots cached on your TV? (Your other personal photos are never touched.)`,
          confirmText: "Clear TV Cache",
          danger: true,
        });
        if (!ok) return;
      }
      this._post("/control", { action: "cleanup_slot" }, "Cleared managed TV slots");
    });
    $("h-pl").addEventListener("change", (e) =>
      this._post("/playlist", { action: "select", name: e.target.value })
    );
    $("h-iv").addEventListener("change", (e) =>
      this._post("/control", { action: "set_interval", interval: e.target.value })
    );
    $("h-matte").addEventListener("change", (e) =>
      this._post(
        "/control",
        { action: "set_matte", matte_id: e.target.value },
        artOn && s.managed_content_id ? "Matte applied to TV" : "Matte style updated"
      )
    );
    $("h-new").addEventListener("click", async () => {
      const name = await this._openDialog({
        title: "New Playlist",
        input: true,
        placeholder: "e.g. Evening Moody, Landscapes…",
        confirmText: "Create",
      });
      if (name) {
        this._post("/playlist", { action: "create", name }, `Created "${name}"`);
      }
    });
    $("h-ren").addEventListener("click", async () => {
      const name = await this._openDialog({
        title: "Rename Playlist",
        input: true,
        inputValue: activePl,
        confirmText: "Rename",
      });
      if (name && name !== activePl) {
        this._post(
          "/playlist",
          { action: "rename", old_name: activePl, new_name: name },
          `Renamed to "${name}"`
        );
      }
    });
    $("h-del").addEventListener("click", async () => {
      const ok = await this._openDialog({
        title: plNames.length > 1 ? "Delete Playlist" : "Clear Playlist",
        message:
          plNames.length > 1
            ? `Delete playlist "${activePl}"?`
            : `Clear all artworks in "${activePl}"?`,
        confirmText: plNames.length > 1 ? "Delete" : "Clear",
        danger: true,
      });
      if (ok) {
        this._post(
          "/playlist",
          { action: "delete", name: activePl },
          plNames.length > 1 ? `Deleted "${activePl}"` : `Cleared "${activePl}"`
        );
      }
    });
  }

  _renderTabs() {
    const el = this.shadowRoot.getElementById("tabs");
    if (!el) return;
    const activePl = this._state?.active_playlist;
    const count = (this._state?.playlists?.[activePl] || []).length;
    const renderBtn = (t) => `
      <button class="tab ${this._tab === t.id ? "active" : ""}" data-tab="${t.id}">
        <ha-icon icon="${t.icon}"></ha-icon>
        <span>${esc(t.label)}</span>
      </button>`;
    const reframedTabs = [
      { id: "collections", label: "Collections", icon: "mdi:view-grid-outline" },
      { id: "recent", label: "Recent", icon: "mdi:clock-outline" },
      { id: "artists", label: "Artists", icon: "mdi:account-outline" },
      { id: "search", label: "Search", icon: "mdi:magnify" },
    ];
    const otherTabs = [
      { id: "wallhaven", label: "Wallhaven", icon: "mdi:controller" },
      { id: "framearthub", label: "Frame Art Hub", icon: "mdi:image-area" },
    ];
    el.innerHTML = `
      ${renderBtn({ id: "playlist", label: `Playlist (${count})`, icon: "mdi:playlist-check" })}
      <div class="tab-group">
        <span class="tab-group-label">Reframed</span>
        ${reframedTabs.map(renderBtn).join("")}
      </div>
      <div class="tab-group">
        <span class="tab-group-label">Other Sources</span>
        ${otherTabs.map(renderBtn).join("")}
      </div>
    `;
    el.querySelectorAll("[data-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._reqSeq++;
        this._loading = false;
        this._tab = btn.dataset.tab;
        this._drill = null;
        this._filterText = "";
        this._renderTabs();
        this._ensureTabData();
      });
    });
  }

  _syncSelectionBadges() {
    const inPl = this._activePlaylistSet();
    this.shadowRoot.querySelectorAll(".tile[data-r2]").forEach((tile) => {
      const has = inPl.has(tile.dataset.r2);
      tile.classList.toggle("selected", has);
      const btn = tile.querySelector(".tile-check");
      if (btn) {
        btn.classList.toggle("in", has);
        btn.innerHTML = `<ha-icon icon="${has ? "mdi:check" : "mdi:plus"}"></ha-icon>`;
      }
    });
  }

  _renderArtworksGrid(artworks, { isPlaylist = false } = {}) {
    const inPl = this._activePlaylistSet();
    const curKey = this._state?.current_artwork?.r2_key || "";
    const cachedSet = new Set(this._state?.cached_keys || []);
    if (!artworks || artworks.length === 0) {
      return `<div class="empty">
        <ha-icon icon="mdi:image-off-outline"></ha-icon>
        ${
          isPlaylist
            ? "This playlist is empty — browse <b>Collections</b>, <b>Recent</b>, <b>Artists</b>, <b>Search</b>, <b>Wallhaven</b>, or <b>Frame Art Hub</b> to pick artworks."
            : "No landscape artworks found here."
        }
      </div>`;
    }
    return `
      <div class="grid">
        ${artworks
          .map((art, idx) => {
            const has = inPl.has(art.r2_key);
            const isOnTv = Boolean(curKey && art.r2_key === curKey);
            const isCached = cachedSet.has(art.r2_key);
            const statusPill = isOnTv
              ? `<span class="tile-status live" title="Currently displayed on TV"><ha-icon icon="mdi:television-shimmer"></ha-icon>On TV</span>`
              : isCached
              ? `<span class="tile-status" title="Cached on TV for instant switching"><ha-icon icon="mdi:lightning-bolt"></ha-icon>Cached</span>`
              : "";
            const tileClasses = [
              "tile",
              isOnTv ? "on-tv" : has && !isPlaylist ? "selected" : "",
            ]
              .filter(Boolean)
              .join(" ");
            return `
            <div class="${tileClasses}" data-r2="${esc(art.r2_key)}" data-idx="${idx}">
              <div class="tile-media" data-preview="${idx}">
                <img src="${esc(art.thumb_url)}" alt="${esc(art.title)}" loading="lazy">
                ${statusPill}
                ${
                  isPlaylist
                    ? `<span class="tile-source">${esc(sourceLabel(art))}</span>`
                    : `<button class="tile-check ${has ? "in" : ""}" data-toggle="${idx}" title="${
                        has ? "Remove from playlist" : "Add to playlist"
                      }">
                         <ha-icon icon="${has ? "mdi:check" : "mdi:plus"}"></ha-icon>
                       </button>`
                }
              </div>
              <div class="tile-info">
                <div class="tile-text">
                  <div class="tile-title" title="${esc(art.title)}">${esc(art.title)}</div>
                  <div class="tile-sub" title="${esc(art.artist)}">${esc(art.artist)}</div>
                </div>
                <div class="tile-actions">
                  <button class="mini-btn" data-show="${idx}" title="Show on TV now">
                    <ha-icon icon="mdi:television-play"></ha-icon>
                  </button>
                  ${
                    isPlaylist
                      ? `
                    <button class="mini-btn" data-up="${idx}" title="Move earlier" ${
                      idx === 0 ? "disabled" : ""
                    }>
                      <ha-icon icon="mdi:chevron-left"></ha-icon>
                    </button>
                    <button class="mini-btn" data-down="${idx}" title="Move later" ${
                      idx === artworks.length - 1 ? "disabled" : ""
                    }>
                      <ha-icon icon="mdi:chevron-right"></ha-icon>
                    </button>
                    <button class="mini-btn danger" data-remove="${idx}" title="Remove">
                      <ha-icon icon="mdi:close"></ha-icon>
                    </button>`
                      : ""
                  }
                </div>
              </div>
            </div>`;
          })
          .join("")}
      </div>`;
  }

  _bindArtworkActions(container, artworks) {
    container.querySelectorAll("[data-preview]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("[data-toggle]")) return;
        const idx = Number(el.dataset.preview);
        this._lightboxList = artworks;
        this._lightboxIdx = idx;
        this._lightbox = artworks[idx];
        this._renderLightbox();
      });
    });
    container.querySelectorAll("[data-toggle]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        this._toggleArtwork(artworks[Number(btn.dataset.toggle)]);
      });
    });
    container.querySelectorAll("[data-show]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        this._showArtworkOnTv(artworks[Number(btn.dataset.show)]);
      });
    });
    container.querySelectorAll("[data-remove]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const art = artworks[Number(btn.dataset.remove)];
        this._post(
          "/playlist",
          {
            action: "remove_item",
            playlist: this._state.active_playlist,
            r2_key: art.r2_key,
          },
          `Removed "${art.title}"`
        );
      });
    });
    container.querySelectorAll("[data-up]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const art = artworks[Number(btn.dataset.up)];
        this._post("/playlist", {
          action: "reorder",
          playlist: this._state.active_playlist,
          r2_key: art.r2_key,
          direction: -1,
        });
      });
    });
    container.querySelectorAll("[data-down]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const art = artworks[Number(btn.dataset.down)];
        this._post("/playlist", {
          action: "reorder",
          playlist: this._state.active_playlist,
          r2_key: art.r2_key,
          direction: 1,
        });
      });
    });
  }

  async _showArtworkOnTv(art) {
    if (!art || !this._state) return;
    let wake = false;
    if (!this._state.tv_art_mode_on) {
      wake = Boolean(
        await this._openDialog({
          title: "Wake TV into Art Mode?",
          message: `TV is not currently in Art Mode. Wake it into Art Mode to display "${art.title}"?`,
          confirmText: "Wake & Show",
        })
      );
      if (!wake) return;
    }
    this._post(
      "/control",
      { action: "show_now", item: art, wake },
      `Displayed "${art.title}" on TV`
    );
  }

  _renderContent() {
    const el = this.shadowRoot.getElementById("content");
    if (!el || !this._state) return;

    // 1. Drill-down view (inside a collection or artist)
    if (this._drill) {
      const arts = this._drill.artworks;
      el.innerHTML = `
        <div class="toolbar">
          <button class="btn" id="back-btn">
            <ha-icon icon="mdi:arrow-left"></ha-icon>
            <span>Back</span>
          </button>
          <strong style="font-size:15px">${esc(this._drill.name)}</strong>
          ${arts ? `<span class="badge">${arts.length} landscape works</span>` : ""}
          <span class="spacer"></span>
          ${
            arts && arts.length
              ? `<button class="btn primary" id="add-all-btn">
                   <ha-icon icon="mdi:playlist-plus"></ha-icon>
                   <span>Add all to "${esc(this._state.active_playlist)}"</span>
                 </button>`
              : ""
          }
        </div>
        ${
          this._loading
            ? `<div class="empty">Loading artworks from Reframed Gallery…</div>`
            : this._renderArtworksGrid(arts || [])
        }
      `;
      el.querySelector("#back-btn").addEventListener("click", () => {
        this._drill = null;
        this._renderContent();
      });
      el.querySelector("#add-all-btn")?.addEventListener("click", () => {
        this._post(
          "/playlist",
          {
            action: "add_many",
            playlist: this._state.active_playlist,
            items: arts,
          },
          `Added artworks from ${this._drill.name}`
        );
      });
      if (arts && !this._loading) this._bindArtworkActions(el, arts);
      return;
    }

    // 2. Active Playlist tab
    if (this._tab === "playlist") {
      const activePl = this._state.active_playlist;
      const items = this._state.playlists?.[activePl] || [];
      el.innerHTML = `
        ${
          items.length
            ? `<div class="toolbar">
                 <span style="font-size:13px;color:var(--secondary-text-color)">
                   Click a painting to preview, <ha-icon icon="mdi:television-play" style="--mdc-icon-size:15px;vertical-align:middle"></ha-icon> to show now.
                 </span>
                 <span class="spacer"></span>
                 <button class="btn danger" id="clear-pl">
                   <ha-icon icon="mdi:delete-sweep-outline"></ha-icon>
                   <span>Clear playlist</span>
                 </button>
               </div>`
            : ""
        }
        ${this._renderArtworksGrid(items, { isPlaylist: true })}
      `;
      el.querySelector("#clear-pl")?.addEventListener("click", async () => {
        const ok = await this._openDialog({
          title: "Clear Playlist",
          message: `Clear all ${items.length} artworks from "${activePl}"?`,
          confirmText: "Clear",
          danger: true,
        });
        if (ok) {
          this._post("/playlist", { action: "clear", playlist: activePl }, "Playlist cleared");
        }
      });
      this._bindArtworkActions(el, items);
      return;
    }

    // 3. Recent tab
    if (this._tab === "recent") {
      if (this._loading) {
        el.innerHTML = `<div class="empty">Loading recent Reframed artworks…</div>`;
        return;
      }
      const arts = this._recent || [];
      el.innerHTML = this._renderArtworksGrid(arts);
      this._bindArtworkActions(el, arts);
      return;
    }

    // 4. Collections or Artists tab
    if (this._tab === "collections" || this._tab === "artists") {
      const isCol = this._tab === "collections";
      const list = isCol ? this._collections : this._artists;
      if (this._loading || !list) {
        el.innerHTML = `<div class="empty">Loading ${this._tab} from Reframed Gallery…</div>`;
        return;
      }

      el.innerHTML = `
        <div class="toolbar">
          <input class="search-input" type="search" id="filter-box"
            placeholder="Filter ${list.length} ${this._tab}…" value="${esc(this._filterText)}">
        </div>
        <div class="grid" id="filter-grid"></div>
      `;

      const renderFilteredGrid = () => {
        const q = this._filterText.trim().toLowerCase();
        const filtered = q ? list.filter((x) => x.name.toLowerCase().includes(q)) : list;
        const grid = el.querySelector("#filter-grid");
        grid.innerHTML = filtered
          .map(
            (item, idx) => `
          <div class="tile" data-open="${idx}" style="cursor:pointer">
            <div class="tile-media">
              <img src="${esc(item.thumb_url)}" alt="${esc(item.name)}" loading="lazy">
              ${item.count ? `<span class="tile-count">${item.count}</span>` : ""}
            </div>
            <div class="tile-info">
              <div class="tile-text">
                <div class="tile-title">${esc(item.name)}</div>
              </div>
              <ha-icon icon="mdi:chevron-right" style="--mdc-icon-size:18px;color:var(--secondary-text-color)"></ha-icon>
            </div>
          </div>`
          )
          .join("");
        grid.querySelectorAll("[data-open]").forEach((card) => {
          card.addEventListener("click", () => {
            const item = filtered[Number(card.dataset.open)];
            this._openDrill(isCol ? "collection" : "artist", item.path, item.name);
          });
        });
      };

      renderFilteredGrid();
      el.querySelector("#filter-box").addEventListener("input", (e) => {
        this._filterText = e.target.value;
        renderFilteredGrid();
      });
      return;
    }

    // 5. Search tab
    if (this._tab === "search") {
      const res = this._searchResults;
      el.innerHTML = `
        <div class="toolbar">
          <input class="search-input" type="search" id="search-box"
            placeholder="Search ~3,300 Reframed artworks, artists, collections (e.g. Monet, Japan, sea)…"
            value="${esc(this._searchQuery)}">
          <button class="btn primary" id="search-go">Search</button>
        </div>
        ${
          this._loading
            ? `<div class="empty">Searching Reframed Gallery…</div>`
            : !res
            ? `<div class="empty"><ha-icon icon="mdi:magnify"></ha-icon>Type an artist, painting, or theme and hit Search.</div>`
            : `
              ${
                (res.collections?.length || 0) + (res.artists?.length || 0) > 0
                  ? `<div class="chips">
                      ${(res.collections || [])
                        .map(
                          (c, i) =>
                            `<button class="chip" data-scol="${i}">
                               <ha-icon icon="mdi:view-grid-outline" style="--mdc-icon-size:14px"></ha-icon>
                               ${esc(c.name)} (${c.count})
                             </button>`
                        )
                        .join("")}
                      ${(res.artists || [])
                        .map(
                          (a, i) =>
                            `<button class="chip" data-sart="${i}">
                               <ha-icon icon="mdi:account-outline" style="--mdc-icon-size:14px"></ha-icon>
                               ${esc(a.name)} (${a.count})
                             </button>`
                        )
                        .join("")}
                     </div>`
                  : ""
              }
              ${this._renderArtworksGrid(res.artworks || [])}
            `
        }
      `;
      const sbox = el.querySelector("#search-box");
      const trigger = () => this._runSearch(sbox.value);
      el.querySelector("#search-go").addEventListener("click", trigger);
      sbox.addEventListener("keydown", (e) => {
        if (e.key === "Enter") trigger();
      });
      if (res && !this._loading) {
        el.querySelectorAll("[data-scol]").forEach((chip) => {
          chip.addEventListener("click", () => {
            const c = res.collections[Number(chip.dataset.scol)];
            this._openDrill("collection", c.path, c.name);
          });
        });
        el.querySelectorAll("[data-sart]").forEach((chip) => {
          chip.addEventListener("click", () => {
            const a = res.artists[Number(chip.dataset.sart)];
            this._openDrill("artist", a.path, a.name);
          });
        });
        this._bindArtworkActions(el, res.artworks || []);
      }
      return;
    }

    // 6. Wallhaven tab (4K 16:9 SFW)
    if (this._tab === "wallhaven") {
      const wh = this._whData;
      const presets = [
        "concept art",
        "fantasy landscape",
        "sci-fi",
        "elden ring",
        "baldurs gate",
        "cyberpunk",
        "nature",
        "space",
      ];
      el.innerHTML = `
        <div class="toolbar">
          <input class="search-input" type="search" id="wh-q"
            placeholder="Search Wallhaven 4K 16:9 (e.g. concept art, Elden Ring, landscape)…"
            value="${esc(this._whQuery)}">
          <select id="wh-sort" title="Sort">
            <option value="favorites" ${this._whSort === "favorites" ? "selected" : ""}>Most Favourited (All time)</option>
            <option value="views" ${this._whSort === "views" ? "selected" : ""}>Most Viewed (All time)</option>
            <option value="toplist" ${this._whSort === "toplist" ? "selected" : ""}>Top (Time range)</option>
            <option value="date_added" ${this._whSort === "date_added" ? "selected" : ""}>Latest</option>
            <option value="random" ${this._whSort === "random" ? "selected" : ""}>Random (All time)</option>
          </select>
          ${
            this._whSort === "toplist"
              ? `<select id="wh-range" title="Top range">
                   <option value="1w" ${this._whRange === "1w" ? "selected" : ""}>Past week</option>
                   <option value="1M" ${this._whRange === "1M" ? "selected" : ""}>Past month</option>
                   <option value="3M" ${this._whRange === "3M" ? "selected" : ""}>Past 3 months</option>
                   <option value="1y" ${this._whRange === "1y" ? "selected" : ""}>Past year</option>
                 </select>`
              : ""
          }
          <select id="wh-cats" title="Category">
            <option value="100" ${this._whCats === "100" ? "selected" : ""}>General</option>
            <option value="110" ${this._whCats === "110" ? "selected" : ""}>General + Anime</option>
            <option value="111" ${this._whCats === "111" ? "selected" : ""}>All SFW</option>
          </select>
          ${
            this._whSort === "random"
              ? `<button class="btn" id="wh-reroll" title="Fetch a new random set">
                   <ha-icon icon="mdi:dice-5-outline"></ha-icon><span>Roll</span>
                 </button>`
              : ""
          }
          <button class="btn primary" id="wh-go">Search</button>
        </div>
        <div class="chips">
          ${presets
            .map(
              (p) =>
                `<button class="chip" data-whp="${esc(p)}" style="${
                  this._whQuery.toLowerCase() === p
                    ? "border-color:var(--primary-color);color:var(--primary-color)"
                    : ""
                }">${esc(p.replace(/\b\w/g, (c) => c.toUpperCase()))}</button>`
            )
            .join("")}
        </div>
        ${
          this._loading || !wh
            ? `<div class="empty">Loading 4K 16:9 artworks from Wallhaven…</div>`
            : `
              ${this._renderArtworksGrid(wh.artworks || [])}
              ${
                wh.last_page > 1
                  ? `<div class="toolbar" style="margin-top:14px;margin-bottom:0;justify-content:center">
                       <button class="btn" id="wh-prev" ${wh.page <= 1 ? "disabled" : ""}>
                         <ha-icon icon="mdi:chevron-left"></ha-icon><span>Prev</span>
                       </button>
                       <span class="badge">Page ${wh.page} of ${wh.last_page} (${wh.total} 4K works)</span>
                       <button class="btn" id="wh-next" ${wh.page >= wh.last_page ? "disabled" : ""}>
                         <span>Next</span><ha-icon icon="mdi:chevron-right"></ha-icon>
                       </button>
                     </div>`
                  : ""
              }
            `
        }
      `;
      const qBox = el.querySelector("#wh-q");
      const run = () => {
        this._whQuery = qBox.value.trim();
        this._whPage = 1;
        this._loadWallhaven();
      };
      el.querySelector("#wh-go").addEventListener("click", run);
      qBox.addEventListener("keydown", (e) => {
        if (e.key === "Enter") run();
      });
      el.querySelector("#wh-sort").addEventListener("change", (e) => {
        this._whSort = e.target.value;
        this._whPage = 1;
        this._loadWallhaven();
      });
      el.querySelector("#wh-range")?.addEventListener("change", (e) => {
        this._whRange = e.target.value;
        this._whPage = 1;
        this._loadWallhaven();
      });
      el.querySelector("#wh-cats").addEventListener("change", (e) => {
        this._whCats = e.target.value;
        this._whPage = 1;
        this._loadWallhaven();
      });
      el.querySelector("#wh-reroll")?.addEventListener("click", () => {
        this._whPage = 1;
        this._loadWallhaven();
      });
      el.querySelectorAll("[data-whp]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const clicked = btn.dataset.whp;
          this._whQuery = this._whQuery.toLowerCase() === clicked.toLowerCase() ? "" : clicked;
          this._whPage = 1;
          this._loadWallhaven();
        });
      });
      el.querySelector("#wh-prev")?.addEventListener("click", () => {
        if (this._whPage > 1) {
          this._whPage -= 1;
          this._scrollToTabs();
          this._loadWallhaven();
        }
      });
      el.querySelector("#wh-next")?.addEventListener("click", () => {
        if (wh && this._whPage < wh.last_page) {
          this._whPage += 1;
          this._scrollToTabs();
          this._loadWallhaven();
        }
      });
      if (wh && !this._loading) this._bindArtworkActions(el, wh.artworks || []);
      return;
    }

    // 7. Frame Art Hub tab (WordPress 4K 16:9 library)
    if (this._tab === "framearthub") {
      const fah = this._fahData;
      const cats = fah?.categories || [];
      const arts = fah?.artworks || [];
      el.innerHTML = `
        <div class="toolbar">
          <input class="search-input" type="search" id="fah-q"
            placeholder="Search Frame Art Hub…" value="${esc(this._fahQuery)}">
          <button class="btn primary" id="fah-go">Search</button>
          <span class="spacer"></span>
          ${
            arts.length && !this._loading
              ? `<button class="btn" id="fah-add-all">
                   <ha-icon icon="mdi:playlist-plus"></ha-icon>
                   <span>Add page to "${esc(this._state.active_playlist)}"</span>
                 </button>`
              : ""
          }
        </div>
        ${
          cats.length
            ? `<div class="chips">
                 <button class="chip" data-fahc="" style="${
                   !this._fahCategory
                     ? "border-color:var(--primary-color);color:var(--primary-color)"
                     : ""
                 }">All</button>
                 ${cats
                   .map(
                     (c) =>
                       `<button class="chip" data-fahc="${c.id}" style="${
                         String(this._fahCategory) === String(c.id)
                           ? "border-color:var(--primary-color);color:var(--primary-color)"
                           : ""
                       }">${esc(c.name)} (${c.count})</button>`
                   )
                   .join("")}
               </div>`
            : ""
        }
        ${
          this._loading || !fah
            ? `<div class="empty">Loading 4K artworks from Frame Art Hub…</div>`
            : `
              ${this._renderArtworksGrid(arts)}
              ${
                fah.last_page > 1
                  ? `<div class="toolbar" style="margin-top:14px;margin-bottom:0;justify-content:center">
                       <button class="btn" id="fah-prev" ${fah.page <= 1 ? "disabled" : ""}>
                         <ha-icon icon="mdi:chevron-left"></ha-icon><span>Prev</span>
                       </button>
                       <span class="badge">Page ${fah.page} of ${fah.last_page} (${fah.total} works)</span>
                       <button class="btn" id="fah-next" ${fah.page >= fah.last_page ? "disabled" : ""}>
                         <span>Next</span><ha-icon icon="mdi:chevron-right"></ha-icon>
                       </button>
                     </div>`
                  : ""
              }
            `
        }
      `;
      const qBox = el.querySelector("#fah-q");
      const run = () => {
        this._fahQuery = qBox.value.trim();
        this._fahPage = 1;
        this._loadFrameArtHub();
      };
      el.querySelector("#fah-go").addEventListener("click", run);
      qBox.addEventListener("keydown", (e) => {
        if (e.key === "Enter") run();
      });
      el.querySelectorAll("[data-fahc]").forEach((btn) => {
        btn.addEventListener("click", () => {
          this._fahCategory = btn.dataset.fahc;
          this._fahPage = 1;
          this._loadFrameArtHub();
        });
      });
      el.querySelector("#fah-add-all")?.addEventListener("click", () => {
        this._post(
          "/playlist",
          {
            action: "add_many",
            playlist: this._state.active_playlist,
            items: arts,
          },
          `Added ${arts.length} Frame Art Hub works`
        );
      });
      el.querySelector("#fah-prev")?.addEventListener("click", () => {
        if (this._fahPage > 1) {
          this._fahPage -= 1;
          this._scrollToTabs();
          this._loadFrameArtHub();
        }
      });
      el.querySelector("#fah-next")?.addEventListener("click", () => {
        if (fah && this._fahPage < fah.last_page) {
          this._fahPage += 1;
          this._scrollToTabs();
          this._loadFrameArtHub();
        }
      });
      if (fah && !this._loading) this._bindArtworkActions(el, arts);
    }
  }

  _renderLightbox() {
    const bg = this.shadowRoot.getElementById("modal-bg");
    const modal = this.shadowRoot.getElementById("modal");
    const art = this._lightbox;
    if (!art) {
      bg.classList.remove("open");
      modal.innerHTML = "";
      return;
    }
    const inPl = this._activePlaylistSet().has(art.r2_key);
    const activePl = this._state?.active_playlist || "";
    const rawExtUrl =
      art.page_url || (art.href?.startsWith("/") ? `https://www.reframed.gallery${art.href}` : "");
    const safeExtUrl = /^https:\/\//i.test(rawExtUrl) ? rawExtUrl : "";
    const hasNav = this._lightboxList && this._lightboxList.length > 1;
    modal.innerHTML = `
      <div class="modal-media">
        <img src="${esc(art.preview_url || art.thumb_url)}" alt="${esc(art.title)}">
        ${
          hasNav
            ? `<button class="modal-nav prev" id="lb-prev" title="Previous (←)">
                 <ha-icon icon="mdi:chevron-left"></ha-icon>
               </button>
               <button class="modal-nav next" id="lb-next" title="Next (→)">
                 <ha-icon icon="mdi:chevron-right"></ha-icon>
               </button>
               <span class="modal-pos">${this._lightboxIdx + 1} / ${this._lightboxList.length}</span>`
            : ""
        }
      </div>
      <div class="modal-body">
        <div>
          <div class="modal-title">${esc(art.title)}</div>
          <div class="modal-artist">${esc(art.artist)}</div>
        </div>
        <div class="modal-actions">
          <button class="btn ${inPl ? "active" : ""}" id="lb-toggle">
            <ha-icon icon="${inPl ? "mdi:check" : "mdi:plus"}"></ha-icon>
            <span>${inPl ? `In "${esc(activePl)}"` : `Add to "${esc(activePl)}"`}</span>
          </button>
          <button class="btn primary" id="lb-show">
            <ha-icon icon="mdi:television-play"></ha-icon>
            <span>Show on TV</span>
          </button>
          ${
            safeExtUrl
              ? `<a class="btn" href="${esc(
                  safeExtUrl
                )}" target="_blank" rel="noopener" style="text-decoration:none">
                   <ha-icon icon="mdi:open-in-new"></ha-icon>
                 </a>`
              : ""
          }
          <button class="btn icon-only" id="lb-close" title="Close (Esc)">
            <ha-icon icon="mdi:close"></ha-icon>
          </button>
        </div>
      </div>
    `;
    modal.querySelector("#lb-prev")?.addEventListener("click", () => this._stepLightbox(-1));
    modal.querySelector("#lb-next")?.addEventListener("click", () => this._stepLightbox(1));
    modal.querySelector("#lb-toggle").addEventListener("click", () => this._toggleArtwork(art));
    modal.querySelector("#lb-show").addEventListener("click", () => this._showArtworkOnTv(art));
    modal.querySelector("#lb-close").addEventListener("click", () => this._closeLightbox());
    bg.classList.add("open");
  }
}

if (!customElements.get("reframed-art-controls-card")) {
  customElements.define("reframed-art-controls-card", ReframedArtControlsCard);
}
if (!customElements.get("reframed-art-card")) {
  customElements.define("reframed-art-card", ReframedArtCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "reframed-art-card")) {
  window.customCards.push(
    {
      type: "reframed-art-card",
      name: "Reframed Gallery Browser & Slideshow",
      description: "Browse Reframed Gallery, curate playlists, and run a rotating-slot Samsung Art Mode slideshow.",
    },
    {
      type: "reframed-art-controls-card",
      name: "Reframed Slideshow Controls",
      description: "Compact slideshow controls and quick link to the Reframed Gallery browser.",
    }
  );
}
