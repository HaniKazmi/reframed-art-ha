# Reframed Art

Browse [Reframed Gallery](https://www.reframed.gallery), curate playlists, and run a rotating Art Mode slideshow on a Samsung The Frame TV via [SamsungTV Smart](https://github.com/HaniKazmi/ha-samsungtv-smart).

## Features

- **Gallery browser & playlist manager:** Bundled Lovelace cards (`custom:reframed-art-card` and `custom:reframed-art-controls-card`), automatically served and registered as a Lovelace module resource.
- **Rotating TV artwork pool:** Uploads artwork on demand, manages a bounded pool of slots on the TV, and pauses rotation automatically while the TV is out of Art Mode.
- **Native Home Assistant entities:**
  - `sensor` — Current artwork (title, artist, playlist metadata, next rotation time, pool status)
  - `switch` — Slideshow, Shuffle
  - `select` — Playlist, Interval (`5 min` through `Daily`), Matte style
  - `button` — Next artwork

## Installing

Add this repository to Home Assistant Marketplace / HACS as a custom repository of type **Integration**, install it, and restart Home Assistant.

Then add **Reframed Art** from **Settings → Devices & Services** and select your Samsung TV `media_player` entity, its Art Mode `switch` entity, and your preferred default matte style.

## Dashboard cards

The integration registers its frontend module automatically. Add either card to a dashboard:

```yaml
type: custom:reframed-art-card
```

or the compact controls card:

```yaml
type: custom:reframed-art-controls-card
```
