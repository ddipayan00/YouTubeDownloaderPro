# YouTube Downloader Pro

A YouTube downloader built with **PySide6 (Qt)** and **yt-dlp** for Windows, macOS and Linux,
plus an **Android app**. Download one video, a batch of links, or whole playlists, several
at once through a single shared queue — with live per-video progress, speed and ETA, and
pause/resume.

![Playlist tab](assets/screenshot-playlist.png)

---

## Features

**Playlist downloads, in parallel**
- Fetch any playlist and see every video in a sortable queue before committing to anything.
- Tick and untick individual videos; download only what you want.
- **You choose how many download at the same time** (1–8). The rest wait in a queue and start
  as slots free up, so a 500-video playlist does not spawn 500 threads.
- Change the parallel limit *while a run is in progress* — it applies to everything still queued.
- Fetch more playlists while one is downloading: their videos are added to the list (duplicates
  skipped) and can be queued straight away. Each keeps its own subfolder.
- One dead or region-blocked video fails on its own row and the rest of the run carries on.
- **The window never freezes**, however many downloads run: each one runs in its own process.
- **Downloads share your connection equally.** Left alone, one download that opens several
  connections (HLS) takes several times the bandwidth of a single-stream one; the app evens
  that out every second while keeping the connection full. A download held back by a slow
  server keeps what it gets, and the rest is split between the others.
- Optional playlist subfolder, with files numbered in playlist order.

**Single videos, one or many**
- Fetch info first: thumbnail, title, channel, duration and view count before you download.
- Paste several links at once (spaces, commas or new lines) and *Download* queues them all.
  Press *Download* again while others are running to add more.
- Each video gets a row in the page's queue; the stat tiles show the combined progress,
  size, speed and ETA. *Retry failed* and *Clear finished* tidy up afterwards.
- A playlist link pasted here is handed to the Playlist page and downloaded there.

**One queue for everything**
- The Video and Playlist pages share one download queue, so the **At once** limit (1–8)
  counts every download in the app. Anything past it waits as *Queued*.
- Single videos start ahead of a long playlist backlog, so a quick one-off never waits
  behind 300 playlist items.
- A video paused while still waiting gives its slot to the next one in line.

**Throughout**
- **Pause and resume** a download, a whole playlist run, or one video from its right-click
  menu (`Ctrl+Shift+P`). A paused transfer holds its partial file and carries on from the
  same byte when resumed.
- Cancel cleanly at any point — a whole run, or one video from its right-click menu.
- A translucent glass interface with smooth animations everywhere — page transitions,
  gliding progress bars, smooth wheel scrolling and non-blocking notifications.
- Light, dark, or follow the system — plus seven accent colours.
- Fully responsive: from a small side-by-side window up to full screen, layouts reflow and
  the sidebar collapses to icons instead of anything getting clipped.
- **History** of everything you have downloaded — search it, open the file, show it in its
  folder, copy the link.
- **Drag & drop** a link onto the window, or copy one and switch back to the app — it
  offers to open it. Playlist links go to Playlist, everything else to Video.
- Optional total speed limit (shared equally between running downloads and applied to them
  immediately), embedded title/channel/chapters, and embedded English subtitles.
- Desktop notifications when a download finishes while the app is in the background.
- Filter the playlist queue and retry every failed video with one click.
- A **quality picker** grouped into automatic, fixed-resolution and audio choices, each with
  a badge (4K, FHD, HD, MP3…) and a one-line description. Once a video is loaded it shows
  the resolution and an estimated file size for every choice, and dims the ones the video
  does not go up to.
- Twelve quality presets from 4K down to 144p, plus MP3 and M4A audio extraction.
- Sub-1080p presets prefer **H.264 + AAC**, so the files play on anything. 1440p/4K take the
  best available stream, since YouTube only publishes those as VP9/AV1.
- An activity log you can open when something goes wrong.
- Your folder, quality, theme and parallel limit are remembered between sessions.

| Video | Light theme |
|---|---|
| ![Single video tab](assets/screenshot-single.png) | ![Light theme](assets/screenshot-light.png) |

---

## Install

Requires **Python 3.10+**.

```bash
git clone https://github.com/ddipayan00/YouTubeDownloaderPro.git
cd YouTubeDownloaderPro

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python run.py
```

### ffmpeg is required

This is not optional in practice. **YouTube now publishes video and audio as separate
streams** — a typical video has *zero* combined formats — so ffmpeg has to merge them.
Without it you are limited to whatever single-file format a video happens to offer, and
most offer none. Audio extraction to MP3 also needs it.

The app finds ffmpeg in either of two places:

1. **On your PATH** — the normal system install:
   ```bash
   sudo apt install ffmpeg        # Debian / Ubuntu
   brew install ffmpeg            # macOS
   winget install Gyan.FFmpeg     # Windows
   ```
2. **In this project's `bin/` folder** — drop `ffmpeg` (and `ffprobe`) there and the app
   picks them up with no system install. This is also what gets bundled into a build.
   `bin/` is gitignored, so the binaries never end up in the repository.

The status bar tells you which state you are in on every launch.

### A JavaScript runtime is recommended

YouTube now hides its video streams behind JavaScript challenges. yt-dlp solves them with the
bundled `yt-dlp-ejs` scripts, but it needs a JavaScript runtime to run them: install
**[Deno](https://deno.com)** (preferred) or **Node.js**. Bun and QuickJS also work.

The app finds a runtime on your `PATH` and in the usual per-user install folders (nvm,
`~/.deno`, `~/.bun`, Homebrew) that a desktop launcher does not see, and logs which one it
uses at startup. Without one, some qualities can be missing and downloads fail with
HTTP 403 more often.

### "Sign in to confirm you're not a bot"

YouTube sometimes demands a sign-in from a whole network (often VPNs, shared or cloud IPs).
Fix it under **Settings → Downloads → Sign-in cookies**: pick a browser where you are signed in
to YouTube (Firefox, Chrome, Brave, Edge, …), or a `cookies.txt` file exported from one. The
cookies are read on your machine and only sent to YouTube. When the error appears, its
*Set up cookies* button takes you straight there. Chromium-based browsers can lock their cookie
database while open; if reading fails, close the browser or use Firefox.

On Linux, Chrome, Brave, Edge and other Chromium browsers encrypt their cookies with a key kept
in your desktop keyring (GNOME Keyring or KWallet); the app unlocks it the way the browser
does. If cookies cannot be read for any reason, the app carries on without them and says
why once, instead of failing every download.

### HTTP 403 Forbidden

YouTube sometimes refuses a freshly signed stream link. A download that hits a 403 is retried
automatically, up to twice, with newly extracted links, which is usually enough. If it still
fails, wait a few minutes and use *Retry failed*.

---

### Linux: add it to your applications menu

The Linux download is a folder with the program inside. To get a menu entry with the app's
icon, run the installer that sits next to it (no root needed):

```bash
tar xzf youtube-downloader-pro-linux-x86_64.tar.gz
cd youtube-downloader-pro
./install.sh              # ./install.sh --uninstall removes it again
```

---

## Android

Download `youtube-downloader-pro-android.apk` from the
[latest release](https://github.com/ddipayan00/YouTubeDownloaderPro/releases/latest) on
your phone and open it. Android asks once to allow installing apps from your browser or file
manager. Needs Android 7 or newer.

- Paste a link, or **share** a video to the app straight from the YouTube app.
- Pick 1080p, 720p, 480p, 360p or audio only; each shows its size before you download.
- Pause, resume and cancel. Files go to `Download/YouTube Downloader Pro` and show up in
  your gallery and music apps.

Phones have no ffmpeg, so the app downloads the H.264 video and the AAC audio separately and
joins them with Android's own `MediaMuxer`. That keeps files playable everywhere and caps
video at 1080p, the highest YouTube serves in H.264.

The source is in [`mobile/`](mobile), built with [Briefcase](https://briefcase.readthedocs.io)
and [Toga](https://toga.readthedocs.io):

```bash
cd mobile
pip install briefcase
briefcase run android        # builds, then starts it on an emulator or a connected phone
```

---

## Using it

**Videos** — paste a link (or drop it on the window), optionally hit *Fetch* to confirm it
is the right video, pick a quality and folder, then *Download*. Paste several links to queue
them all in one go, and keep adding more while they download.

**A playlist** — paste a playlist link and hit *Fetch*. Every video appears in the queue
(fetching another playlist adds its videos to the same list; the bin icon clears it).
Untick anything you do not want, set **At once** (parallel downloads), then *Download
selected*. Type in the filter box to find a video in a long playlist; *Retry failed* re-queues
everything that failed or was cancelled.

Right-click any row in either queue to pause, resume or cancel just that video, download it
again, copy its link, open it in a browser, or copy the error if it failed. Finished downloads are listed under **History**.

**Settings** holds the theme, accent colour, default folder/quality/parallel limit, speed
limit, metadata and subtitle embedding, and notification/clipboard behaviour.

### Choosing a parallel limit

3 is a sensible default. Higher is faster on a fast connection, but YouTube will start
throttling or rejecting requests if you push it, and failures cost more time than the extra
parallelism saves. If you see videos failing in bursts, lower it.

### Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+1` … `Ctrl+4` | Video / Playlist / History / Settings |
| `Ctrl+D` / `Ctrl+P` | Video / Playlist |
| `Ctrl+,` | Settings |
| `Ctrl+Shift+P` | Pause or resume downloads |
| `Ctrl+L` | Show or hide the activity log |
| `Ctrl+T` | Toggle dark / light theme |
| `Ctrl+Q` | Quit |

### Cancelled downloads

Cancelling leaves yt-dlp's `.part` files in the download folder on purpose — resuming picks
up where it stopped. Delete them by hand if you do not intend to resume.

---

## Building standalone executables

**PyInstaller cannot cross-compile.** There is no flag that turns a Linux machine into a
Windows build host: the bootloader it stamps into the output is a native binary for the OS
that ran it, and it bundles that machine's Python and Qt libraries. A `.exe` has to be built
on Windows, a `.app` on macOS, an ELF binary on Linux.

That leaves two honest options — build on each OS, or let CI do it for you.

### Option 1 — build for the machine you are on

```bash
pip install -e ".[dev]"
python tools/fetch_ffmpeg.py          # static ffmpeg + ffprobe into bin/
pyinstaller --noconfirm youtube-downloader-pro.spec
python tools/smoke_test.py            # launches the result and checks it works
```

| Host | Output |
|---|---|
| Linux | `dist/youtube-downloader-pro/` (run the binary inside) |
| Windows | `dist/youtube-downloader-pro/youtube-downloader-pro.exe` |
| macOS | `dist/YouTube Downloader Pro.app` |

`tools/fetch_ffmpeg.py` pulls a **static** build on purpose. Copying your package
manager's ffmpeg would bundle a binary dynamically linked against your machine's
libraries, and it would fail to start on anyone else's.

### Option 2 — build all four at once in CI

`.github/workflows/build.yml` runs the same steps on four runners — Linux, Windows,
macOS Apple Silicon and macOS Intel — and uploads one archive per platform. This is the
only way to produce every executable without owning every machine.

```bash
git tag v1.2.1 && git push origin v1.2.1
```

The same workflow also builds and signs the Android APK. Pushing a `v*` tag attaches all
five to a GitHub release. Pushes and PRs to
`main` build the same artifacts without releasing, so packaging breakage shows up as a red
check rather than as a surprise on release day.

### Icons

`tools/make_icons.py` renders the logo the app draws at runtime into `assets/icon.ico`
(Windows, embedded in the `.exe`), `assets/icon.icns` (the macOS `.app`), `assets/icon.png`
(Linux, installed by `install.sh`) and the Android launcher icons. Rerun it after changing
the artwork.

### What the build includes

Anything in `bin/` is bundled, so the app runs on a machine with no Python and no ffmpeg.
The runtime looks for ffmpeg in `sys._MEIPASS/bin`, next to the executable, and in
`Contents/Resources/bin` on macOS, which covers every layout the spec can produce.

The spec strips Qt modules a widgets-only app never loads (Qml, Quick, Pdf, VirtualKeyboard).
Listing them under `excludes` is not enough — PyInstaller pulls them in as binary
dependencies of Qt plugins, so they are filtered out of the collected trees after analysis.
UPX is deliberately off: it trips Windows SmartScreen and AV heuristics and invalidates
macOS code signatures.

Expect roughly **315 MB** on disk, about half of which is ffmpeg and ffprobe. Dropping
ffprobe from the spec saves ~76 MB if you are willing to require a system ffmpeg.

### Signing

The builds are unsigned. Windows shows a SmartScreen warning; macOS refuses to open the app
until you right-click → Open, or clear the quarantine flag:

```bash
xattr -dr com.apple.quarantine "YouTube Downloader Pro.app"
```

Signing needs a paid Apple Developer ID or an Authenticode certificate — add the signing
step to the workflow once you have one.

---

## Project layout

```
ytdpro/
├── app.py                 Entry point: QApplication setup
├── settings.py            Persisted preferences (QSettings)
├── core/                  No Qt imports — usable from a script or a test
│   ├── engine.py          yt-dlp wrapper: metadata, download, ffmpeg discovery
│   ├── child.py           Runs yt-dlp work in a child process and relays its messages
│   ├── bandwidth.py       Fair sharing of bandwidth between running downloads
│   ├── formats.py         Quality presets and their format selectors
│   ├── tasks.py           DownloadTask / Progress / TaskStatus + formatting
│   ├── history.py         Persistent download history (JSON)
│   └── workers.py         QRunnable workers and the app-wide DownloadPool (the one Qt module)
└── ui/
    ├── main_window.py     Shell: backdrop, sidebar, pages, drawer, toasts, drag & drop
    ├── sidebar.py         Collapsible navigation with a sliding selection
    ├── single_tab.py      Video page
    ├── playlist_tab.py    Playlist page
    ├── playlist_model.py  Queue table model + progress-bar delegate
    ├── queue.py           QueueController: one page's share of the shared download queue
    ├── history_page.py    History page
    ├── settings_page.py   Settings page
    ├── theme.py           Glass palettes, accents and the generated stylesheet
    ├── effects.py         Backdrop, animated progress, smooth scrolling, toasts
    ├── widgets.py         Responsive rows, segmented control, toggle switch, …
    ├── icons.py           Inline SVG icon set, tinted per theme
    └── common.py          Shared widgets (Card, StatRow) and link helpers

mobile/                    Android app (Briefcase + Toga)
└── src/youtubedownloaderpro/
    ├── app.py             The screen: link, preview, quality, progress
    ├── downloader.py      Plans and runs a download: H.264 video + AAC audio, pause/cancel
    └── android_bridge.py  Shared storage, MediaMuxer merge, gallery scan, shared links

packaging/linux/install.sh Adds the Linux build to the applications menu

tools/
├── fetch_ffmpeg.py        Downloads a static ffmpeg/ffprobe for this platform
├── make_icons.py          Renders the app icon for every platform
└── smoke_test.py          Launches a packaged build and verifies it starts
```

**How the threading works.** Every yt-dlp call (download, video info, playlist) runs in a
child process started by `core/child.py`. yt-dlp does a lot of pure-Python work, and a
thread doing it holds Python's interpreter lock and stalls every other thread, the window's
included; a separate process has its own lock. Measured with six real downloads, the longest
event-loop delay fell from 3.5 s to 10 ms (and total throughput rose from about 13 to 28 MB/s
in that test, the downloads no longer competing for the lock). Each child is
driven by a `QRunnable` on a `QThreadPool` that only relays its progress and log messages
(at most ten a second); results come back as Qt signals, which are delivered on the GUI
thread, so no widget is ever touched from a worker. Children are started with `spawn` on
every platform (forking a Qt process is unsafe), which is why `run.py` calls
`multiprocessing.freeze_support()` before importing anything else, and why `--self-test`
starts one. Both pages submit to one `DownloadPool`, whose "at
once" limit is `QThreadPool.setMaxThreadCount()` — submitted work beyond that limit queues
instead of running, ordered by priority (single videos first) and then first-in, first-out.
A download paused before it got a thread "parks" and is re-submitted on resume, so a paused
item never holds a slot that queued work could use. Pause and cancel are events shared with
the child, which its yt-dlp progress hook checks on every block; a child that does not stop
within a few seconds of a cancel is terminated, and quitting the app terminates them all.

**How bandwidth is shared.** The parent tracks every running download's speed, and once a
second hands each child a cap that it enforces from its progress hook, a token bucket that
sleeps the transferring thread. Capping in the hook works for fragmented (HLS) downloads too,
where yt-dlp's own `ratelimit` is copied per fragment thread. The caps are max-min fair:
downloads held back by something else (a slow server) keep what they use, and the rest is
split equally. With no limit set, the governor tells a slow-server download from one that is
merely crowded out by watching whether it takes up bandwidth that frees up; it only probes for
more when every download uses its whole share. See `core/bandwidth.py` and the simulations in
`tests/test_bandwidth.py`.

`core/` deliberately imports no Qt, so the download engine can be driven from a plain script:

```python
from pathlib import Path
from ytdpro.core.engine import download, fetch_playlist
from ytdpro.core.formats import preset_by_label

title, tasks = fetch_playlist("https://www.youtube.com/playlist?list=…")
download(tasks[0], Path("~/Downloads").expanduser(), preset_by_label("1080p (Full HD)"))
```

## Tests

```bash
pip install pytest
python -m pytest
```

Covers the pure logic — format selection and its ffmpeg fallback, byte/duration/speed
formatting, task state, error translation, folder-name sanitisation, download extras,
history persistence, link classification, theme colour maths, pausing, the quality
picker's size estimates and the Android app's download planning. No network needed.

The design and rationale behind the current interface are in
[docs/UI_REVAMP_PLAN.md](docs/UI_REVAMP_PLAN.md).

---

## History

This started life as a college project: a single-file Tkinter GUI over `pytube`
(`ytvd.py`, credited to Aditya Bagad), later reworked into a `ttkbootstrap` app whose
playlist tab never got finished. Version 2 is a ground-up rewrite on Qt, and the playlist
feature is the part that finally landed.

## Legal

For downloading content you have the right to download — your own uploads, Creative Commons
material, or anything the copyright holder permits. Downloading copyrighted video may breach
YouTube's Terms of Service. That is on you.

## License

MIT — see [LICENSE](LICENSE).
Version: 1.2.1
