# UI Revamp Plan — Glass design, smoothness, responsiveness, new features

Status: **implemented** (see "Delivery checklist" at the bottom).

## 1. Goals

1. **A new visual language.** Frosted, translucent glass surfaces floating over a soft
   gradient backdrop, large corner radii, hairline highlight borders, a calm accent colour,
   and a sidebar navigation. The app carries no reference to any OS or vendor design system —
   it is simply "the look of the app".
2. **Smoothness.** Every state change animates (page switches, the nav indicator, progress,
   panels, notifications), wheel scrolling glides, and the GUI thread never does work it
   does not have to.
3. **Responsiveness.** The window works from ~560 px wide up to full screen. Layouts reflow
   instead of clipping, and the content scrolls when the window is short.
4. **New features** that make the downloader nicer to live with day to day.

## 2. Visual design

| Element | Treatment |
|---|---|
| Window backdrop | Painted once per resize/theme into a cached pixmap: a vertical base gradient plus three large, heavily blurred colour blooms tinted from the accent. Costs nothing per frame. |
| Glass surfaces (cards, sidebar, header) | Semi-transparent fill (`rgba`) over the backdrop, 1 px light top-weighted border, 16–18 px radius. |
| Controls | Pill-shaped inputs and buttons, filled accent primary button, quiet "ghost" buttons, soft focus ring in accent. |
| Typography | System UI font stack (Segoe UI Variable / SF Pro / Inter / Cantarell / sans), semibold titles, muted secondary text. |
| Icons | Small line icons as inline SVG, tinted at runtime to the theme. No image assets to ship. |
| Themes | Light, Dark, and **System** (follows the OS colour scheme live). |
| Accent | User-selectable: Blue (default), Violet, Pink, Red, Orange, Green, Teal. |

## 3. Smoothness ("butter smooth")

- **Animated progress bars** — value changes tween with an ease-out curve instead of jumping.
- **Page transitions** — sidebar switches cross-fade + slide the new page in (180 ms).
- **Sliding nav indicator** — the selected pill in the sidebar glides between items.
- **Smooth wheel scrolling** — mouse-wheel steps animate the scrollbar (touchpad pixel
  scrolling passes through untouched, it is already smooth). Tables scroll per-pixel.
- **Animated activity drawer** — the log panel eases open/closed.
- **Toasts instead of modal pop-ups** for "download complete", "playlist finished" and fetch
  errors — they slide in, never block the UI, and fade out on their own.
- **Coalesced UI updates** — the playlist summary/overall progress is recalculated at most
  every 100 ms (a timer) rather than on every progress signal from up to 8 workers.
- **Cheap painting** — the backdrop is a cached pixmap; the progress delegate caches its
  colours; High-DPI rounding uses pass-through for crisp fractional scaling.

## 4. Responsiveness

- New minimum window size **560 × 520** (was 940 × 660).
- **Sidebar collapses** to an icon rail below 860 px wide (labels become tooltips).
- **`ResponsiveRow`** — option rows switch from horizontal to stacked below a breakpoint.
- **Single video preview** stacks the thumbnail above the details when narrow.
- **Playlist table** hides Size / Speed / ETA / Length columns progressively as width shrinks.
- Each page lives in a scroll area, so a short window scrolls instead of squashing widgets.
- Header subtitle hides on narrow windows.

## 5. New features

| Feature | Detail |
|---|---|
| **History page** | Every completed download is recorded (title, URL, file path, quality, date, size) in a JSON file in the app-data folder. Search, open file, show in folder, copy URL, remove, clear all. |
| **Settings page** | Theme (System/Light/Dark), accent colour, speed limit, embed metadata & chapters, download + embed English subtitles, completion notifications, clipboard link detection, default quality, parallel limit, download folder. |
| **Drag & drop** | Drop a link anywhere on the window; playlist links go to Playlist, others to Video, and fetching starts automatically. |
| **Clipboard detection** | When the window regains focus and the clipboard holds a new video/playlist link, a toast offers to use it (toggle in Settings). |
| **Desktop notifications** | When the window is not focused, completion is announced through the system tray. |
| **Queue filter** | Type to filter the playlist queue by title. |
| **Retry failed** | One click re-queues every failed/cancelled video of the last run. |
| **Keyboard** | `Ctrl+1..4` jump to Video / Playlist / History / Settings, `Ctrl+L` log, `Ctrl+T` theme, `Ctrl+Q` quit. |
| **App icon** | A generated icon so the window/taskbar/tray are never blank. |

Engine additions (no Qt, unit-tested): `DownloadExtras` (rate limit, metadata, subtitles)
merged into the yt-dlp options; `HistoryStore` (load/add/remove/clear/search, corrupt-file
tolerant); `classify_url` (video vs playlist).

## 6. Architecture changes

```
ytdpro/
  core/
    engine.py        + DownloadExtras, applied in build_download_options()
    history.py       NEW  HistoryStore / HistoryEntry (pure Python, JSON)
    workers.py       DownloadWorker accepts extras
  ui/
    theme.py         rewritten: glass palettes, accents, System mode, QSS
    icons.py         NEW  inline SVG icon set, tinted per theme
    effects.py       NEW  GlassBackdrop, AnimatedProgressBar, SmoothScroller,
                          FadeStack, Toast/ToastHost, ResponsiveRow
    sidebar.py       NEW  collapsible navigation with sliding indicator
    common.py        Card/StatRow restyled, classify_url
    single_tab.py    responsive preview, toasts, history hook
    playlist_tab.py  filter proxy, retry failed, coalesced updates, responsive columns
    playlist_model.py cached delegate colours
    history_page.py  NEW
    settings_page.py NEW
    main_window.py   rewritten shell: backdrop, sidebar, fade stack, drawer, DnD,
                     clipboard watch, tray notifications
  settings.py        new keys: theme_mode, accent, speed_limit, embed_metadata,
                     embed_subtitles, notify, watch_clipboard
```

## 7. Risks and mitigations

- *Real OS blur is not portable in Qt Widgets* → a painted, cached backdrop gives the
  glass look identically on every platform with zero per-frame cost.
- *Stylesheet `rgba` surfaces need a painted parent* → the backdrop widget is the central
  widget; every page/scroll area is transparent.
- *Proxy model breaks row-based lookups* → context menu and checks map through the proxy.
- *Old `theme` setting* → migrated into `theme_mode` on first read.
- *Self-test in CI* prints the sections instead of tab names; still exits 0/1 on ffmpeg.

## 8. Delivery checklist

- [x] Plan written (this file)
- [x] Theme, icons, effects, sidebar
- [x] Shell rewritten (backdrop, nav, transitions, drawer, toasts, DnD, clipboard, tray)
- [x] Video and Playlist pages restyled and made responsive
- [x] History and Settings pages
- [x] Engine extras + history store + tests
- [x] Offscreen render check at several window sizes, test suite green
