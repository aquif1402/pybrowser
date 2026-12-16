# PyBrowser Complete Guide, Structure & Known Bugs

**Target Device:** Nokia 5233 (`RM-625`, Symbian S60 5th Edition / PyS60 2.0.0 Python 2.5.4)  
**Latest Build:** `pybrowser.py` (`4367` lines, `155713` bytes)  
**Companion Proxy:** `symbian_proxy.py` + WebOne (`0.19.0`, `/etc/webone.conf` or `127.0.0.1:8080`)

---

## 1. File Locations

### In This Repository (PC)
- Browser script: `./pybrowser.py`
- PC proxy & media transcoder: `./symbian_proxy.py`
- Reverse tether launcher: `./reverse_tether.sh`
- Replication guide: `./docs/Symbian_Reverse_Proxy_Guide.md`
- This guide: `./docs/PyBrowser_Guide.md`

### On Nokia 5233 (`E:\`)
- Installed script: `E:\data\python\pybrowser.py`
- Bookmarks file (TSV): `E:\data\python\pybrowser_bookmarks.txt`
- History file (TSV, max 100): `E:\data\python\pybrowser_history.txt`
- Settings file (TSV): `E:\data\python\pybrowser_settings.txt` (`max_concurrent_dl`)
- Crash log (created only on caught exceptions): `E:\data\python\pybrowser_crash.log`
- Downloaded files & media: `E:\Downloads\` (fallback `C:\Data\Downloads`, `E:\Others`, `C:\Data`)

---

## 2. Reverse Tether & Proxy Architecture

```text
Nokia 5233 (PyBrowser)
  └─ TCP 127.0.0.1:8080
       │
       ▼  SymbioLink Tunnel (`symdb reverse tcp:8080 tcp:127.0.0.1:8081 -v`)
          ├─ USB:       symdb -s usb:/dev/ttyACM1 reverse tcp:8080 tcp:127.0.0.1:8081 -v
          └─ Bluetooth: symdb -s bt:<PHONE_BT_MAC>/1 reverse tcp:8080 tcp:127.0.0.1:8081 -v
       │
       ▼  Ubuntu PC (`symbian_proxy.py` listening on 127.0.0.1:8081)
          ├─ Path `/__nokia_media?...` -> PC `ffmpeg` transcode + cached Range serve
          └─ All normal HTTP/HTTPS proxy requests -> WebOne (`192.168.2.5:8080`)
```

### How to Start the PC Side
1. Ensure WebOne is running (`systemctl status webone` → `192.168.2.5:8080`).
2. Start the wrapper proxy:
   ```bash
   python3 $HOME/Downloads/symbian_proxy.py
   ```
3. Start the reverse tunnel (pick **USB** or **Bluetooth**):
   - **USB:**
     ```bash
     symdb -s usb:/dev/ttyACM1 reverse tcp:8080 tcp:127.0.0.1:8081 -v
     ```
   - **Bluetooth** *(with SymbioLink `Options > Bluetooth` enabled on phone)*:
     ```bash
     symdb -s bt:<PHONE_BT_MAC>/1 reverse tcp:8080 tcp:127.0.0.1:8081 -v
     ```
4. **VPN Usage:** Running a VPN (`PureVPN`, `openvpn`, `wg-quick`) on the Ubuntu PC routes WebOne and `ffmpeg` traffic through the VPN automatically. *(If a VPN kill-switch blocks `192.168.2.5`, change `IP=127.0.0.1` in `/etc/webone.conf` and `WEBONE_HOST = "127.0.0.1"` in `symbian_proxy.py`.)*

---

## 3. Code Structure (`pybrowser.py`)

### Configuration Constants (`lines 42-135`)
- `PROXY_HOST = "127.0.0.1"`, `PROXY_PORT = 8080`
- `MAX_PAGE_BYTES = 393216` (384 KB max HTML/text per page)
- `MAX_DOWNLOAD_BYTES = 33554432` (32 MB file download cap)
- `MAX_ITEMS = 900`, `MAX_LINKS = 180`
- `MAX_AUTO_IMAGES = 10`, `MAX_IMAGE_BYTES = 131072` (128 KB per inline image)
- `TIMEOUT_S = 18` (page socket timeout), `IMG_TIMEOUT_S = 6` (async image timeout)
- `ZOOM_LEVELS = [11, 13, 15, 18, 22, 26]`, `DEFAULT_ZOOM_IDX = 2` (15 px)
- `MAX_HISTORY_ITEMS = 100`, `DEFAULT_MAX_CONCURRENT_DL = 2`

### Parsing, URL & Persistence Helpers (`lines 136-1041`)
- **Text/Encoding:** `_as_bytes`, `to_unicode`, `decode_entities`, `gunzip_bytes`, `clean_text`
- **URLs:** `_url_quote`, `_url_unquote`, `_unwrap_ddg_url`, `url_split`, `url_join`
- **HTML Engine (`parse_html_items`, `lines 358-591`):** Streams tags (`<form>`, `<input>`, `<button>`, `<a>`, `<img>`, headings, lists, blocks) into structured items: `(kind, text_u, payload, idx)` plus extracted `links` and `forms`.
- **HTTP Sync Client:** `http_open` (follows up to 5 HTTP 30x redirects via proxy), `read_body_bytes`, `_parse_headers`, `_decode_chunked`
- **File & Settings Persistence:** `_data_file_path`, `_load_kv_pairs`, `_save_kv_pairs`, `load_bookmarks`/`save_bookmarks`, `load_visit_history`/`save_visit_history`, `load_max_dl`/`save_max_dl`, `_download_dir`, `_unique_download_path`, `_log_crash`

### Async Streaming & Background Download Engine (`lines 1042-1544`)
- `_ChunkDecoder`: Incremental HTTP chunked transfer decoder for `BgDownload`.
- `BgDownload`: Non-blocking downloader (`select` + `settimeout(0)` on PyS60 2.0.0 OpenC, or `sock.recv` callback fallback on PyS60 1.4.5):
  - **States:** `"queued"`, `"connecting"`, `"headers"`, `"downloading"`, `"paused"`, `"done"`, `"cancelled"`, `"error"`.
  - **Modes:** Disk streaming (`mem_mode = 0`) for downloads, and in-memory mode (`mem_mode = 1`, `max_mem = MAX_IMAGE_BYTES`) for non-blocking inline images.
  - **Resume:** Sends HTTP `Range: bytes=<size>-` when resuming paused/partial files if server supports ranges / `Content-Length`.
  - **Speed/Progress:** Tracks rolling `speed_bps`, `written`, `clen`, and emits `progress_str()` / `short_badge()`.

### Main Application Class: `PyBrowser` (`lines 1545-3838`)
- **Canvas Tabs & Overlay Views:**
  - `tab == 0` (**Page**): Wrapped HTML text, links, clickable forms/search boxes, inline images (`draw_page`, `_rewrap`, `_tap_content`). Bottom toolbar: `URL | BM | < | Up | Dn | Z- | Z+ | DL | OPT`.
  - `tab == 1` (**Links**): Canvas card list (`draw_links_page`). Toolbar: `Page | Open# | Up | Dn | OPT`.
  - `tab == 2` (**Bookmarks**): Canvas card list (`draw_bookmarks_page`). Toolbar: `Page | +Add | Up | Dn | OPT`.
  - `tab == 3` (**Downloads**): Card UI (`draw_downloads_page`, `_tap_downloads`) with progress bars, speeds, `Pause/Resume/Open`, `Cancel/Remove`, and `[max N]` indicator. Toolbar: `Page | +URL | PauseAll | ResAll | OPT`.
  - `hist_view == 1` (**History**, opened from `OPT → History`): Shared card list (`draw_history_page`). Toolbar: `Back | Clear | Up | Dn | OPT`.
- **Shared List & Scroll Framework:** `_draw_cards_list`, `_tap_cards_list`, `_get_tab_scroll`, `_set_tab_scroll`, `_redraw_active_tab`, `on_canvas_event` (touch drag scroll + tap + hardware keys: Arrows, Volume Up/Down scroll, `*` / `#` zoom, `0` fullscreen).
- **Non-blocking Image Queue (`lines 2681-2938`):** `_start_autoload_images` → `_tick_img_queue` (`e32.Ao_timer`), `img_url_cache` deduplication, `_decode_img_bytes` (writes temp image, opens + resizes with `graphics.Image` to max `220x110`), defers work while `drag_active`, `hist_view`, or `tab != 0`.
- **Download Queue Manager (`lines 3184-3410`):** `_active_dl_count`, `_start_or_queue_dl`, `_pump_download_queue`, `_on_dl_tick`, `ask_max_concurrent_dl`, `pause_all_downloads`, `resume_all_downloads`.
- **Navigation (`navigate`, `lines 3714-3827`):** Opens URL via `http_open`, prompts to background-download non-HTML/binary responses (`_is_download_response`), checks `<meta http-equiv="refresh">` (max 2 hops + visited-URL loop guard), detects JS/anti-bot interstitials without looping, parses HTML, records history (`_record_visit`), and starts async image loading.

### PC Companion (`symbian_proxy.py`)
- Listens on `127.0.0.1:8081`, relays normal requests to WebOne (`192.168.2.5:8080`) with `20s` connect / `25s` socket timeouts.
- Intercepts `/__nokia_media?fmt=mp4|mp3&dur=...&start=...&name=...&url=...`: runs `ffmpeg` (320px wide MPEG-4 SP `160k` + AAC `32k` `+faststart`, or MP3 `64k`), caches output in `/tmp/symbian_cache_<md5>.<fmt>` (`CACHE_TTL_S = 1800`s), and serves with `Content-Length` + `Accept-Ranges: bytes` (`206 Partial Content`) so downloads and RealPlayer playback work reliably.

---

## 4. Controls Quick Reference

- **Touch scroll:** Drag anywhere in the content area (or tap right-edge margin top/bottom half; or use `Up` / `Dn` toolbar buttons).
- **Hardware keys:** D-pad Up/Down or Volume keys = page scroll; Left = Back (or return to `Page` tab from Links/Bookmarks/Downloads/History); Right = Forward; `*` / `#` = Zoom Out/In; `0` = Fullscreen toggle.
- **Top bar:** Tap left side = enter URL (on `Page`) or return to `Page` (other tabs); tap top-right `FULL` / `EXIT` = toggle fullscreen.
- **Media links / Invidious videos:** Tapping a video/audio/stream link opens `Watch 3 min`, `Watch 10 min`, `Watch Full Video`, `Custom start MM:SS`, `Play Audio Only (MP3)`, or `Download Raw File`.
- **OPT button (bottom-right):** Access `Fullscreen`, `History`, `Max parallel DLs`, `Page Search / Form`, `Downloads page`, `Images ON/OFF`, `Proxy settings`, `Clear finished DLs`, etc.

---

## 5. Known Bugs & Limitations

### Fixed in Current Build (`3838` lines)
- **Freeze on multi-image pages (`dedomil.net`):** Fixed by replacing blocking synchronous image loops with `_tick_img_queue` (`BgDownload` `mem_mode`, 6s timeout, URL deduplication).
- **Half-screen landscape/portrait corruption:** Fixed via `appuifw.app.orientation = "portrait"`.
- **`Error: 'dict' object has no attribute 'cancel'` on navigation:** Fixed in `_clear_page_imgs` (`self._img_fetcher.get("dl").cancel()`).
- **Links & Bookmarks tabs not updating on touch scroll:** Fixed by replacing `appuifw.Listbox` with custom `self.canvas` card views.
- **Infinite `<meta http-equiv="refresh">` hangs:** Capped at 2 hops with cycle detection and suppressed on `"checking your browser"` challenge pages.

### Remaining Known Bugs & Platform Limitations
1. **No JavaScript / Anti-Bot Checks (`"Checking your browser"`):** PyBrowser uses regex HTML parsing (`parse_html_items`) with no JS engine or cookie jar. Sites protected by Cloudflare/JS challenges or heavy SPAs cannot pass browser checks here (e.g., `mobile.phoneky.com` works on plain HTTP, whereas `phoneky.com` redirects to HTTPS `500` and triggers slow WebOne Archive.org lookups, and challenge-gated pages will stop with a blocked notice).
2. **Upstream Server / WebOne Hang Quirks:**
   - Sites like `http://frogfind.com/` return `Internet connection error` from their own server.
   - When a site returns `500` or `403`, WebOne (`0.19.0`) automatically searches **Archive.org**, which can stall a single page request for ~15–60s+ until timeout (`TIMEOUT_S = 18`).
   - WebOne sometimes holds `Connection: Keep-Alive` sockets open after sending the body (`symbian_proxy.py` closes after `25s`; `read_body_bytes` breaks early when `Content-Length` is known, otherwise waits for chunk terminator or socket timeout).
3. **Download Queue & Resume Limits:**
   - Lowering `Max parallel DLs` lets already-running transfers finish rather than forcibly pausing them; queuing applies to newly started, resumed, or `Resume All` transfers.
   - `MAX_DOWNLOAD_BYTES = 33554432` (32 MB hard cap per file in `BgDownload`).
   - Pausing/resuming transfers without `Content-Length` (or chunked transfers without `Accept-Ranges: bytes`) restarts from `0` bytes cleanly rather than corrupting the file, because HTTP `Range` isn't supported on those streams.
   - Non-ASCII filenames or unusual `Content-Disposition` formats fall back to sanitized ASCII filenames via `_safe_filename`.
4. **Media Transcoding (`/__nokia_media`):**
   - `FFMPEG_TIMEOUT = 180`s in `symbian_proxy.py`: long HD videos with `dur=0` (Watch Full Video) can exceed 180s if upstream download + transcode takes >3 minutes (`502 Bad Gateway`); use `3 min`, `10 min`, or `Custom start MM:SS` for long videos.
   - Seeking inside a video requires choosing `Custom start MM:SS` (which passes `-ss <start>` to `ffmpeg`).
5. **HTML Rendering & Forms Limits:**
   - Regex-based parser does not run CSS layouts, tables, frames/iframes, cookies (`Set-Cookie` is not stored across requests), or `<select>`/`<textarea>`/`checkbox` form controls (supports text/search inputs + submit buttons).
   - Pages >384 KB (`MAX_PAGE_BYTES`), >900 items (`MAX_ITEMS`), or >180 links (`MAX_LINKS`) are truncated.
   - Inline images >128 KB (`MAX_IMAGE_BYTES`), WebP/SVG formats (Nokia `graphics.Image` supports JPEG/PNG/GIF/BMP), or images beyond the 10th unique image (`MAX_AUTO_IMAGES = 10`) show `[IMG]` placeholders (tap `[IMG]` placeholder to load manually).
6. **SymbioLink Connection Constraint:**
   - Only **one** `symdb` session can use the phone at a time (`usb:` or `bt:`). Running any `symdb` shell/screencap/push command terminates an active `symdb reverse` tunnel.
   - Bluetooth RFCOMM (`bt:<PHONE_BT_MAC>/1`) works well for browsing but is noticeably slower than USB (`usb:/dev/ttyACM1`) for large downloads/videos.

### In-App Streaming & Downloaded Media Player
- **Stream Online Video:** Open any `.mp4`/video link and select **Stream Inside PyBrowser**, or use **Options → Download → Stream Video URL...**. The PC proxy (`symbian_proxy.py`) slices media via `ffmpeg` into `10s` `PYV1` segments (`/__nokia_stream_info`, `/__nokia_stream_seg` with background next-segment lookahead).
- **Quality Presets:** Defaults to **Balanced 320p** (`320px @ 8fps`, `q=7`); tap top-left title or bottom-right preset button (or `#` / `Q`) to cycle **BT Saver 240p** (`240px @ 6fps`) and **USB Smooth 320p** (`320px @ 10fps`).
- **Player Controls:**
  - **Play / Pause:** Tap viewport or **PLAY/PAUSE** button (`Select` / `Space` / `5`).
  - **Seek:** Tap anywhere on timeline bar, **<<10s** / **10s>>** buttons, or Left/Right arrow keys (`4`/`6`).
  - **Volume (`0–100%`):** **V-** / **V+** buttons, hardware Volume Up/Down keys, or D-Pad Up/Down (`2`/`8`).
  - **Fullscreen:** **FULL/NORM** button or `0`.
  - **Close Player:** Top-right **X** button or softkey Back.
- **Downloaded Media Playback:** Tap any completed file in **Downloads** or open **Options → Download → Play Downloaded Media...**. Downloaded audio plays offline inside PyBrowser; downloaded video offers **Play in RealPlayer (Offline)** or **Stream Inside PyBrowser (via PC)** (`POST /__nokia_stream_upload`).
