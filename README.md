# PyBrowser for Symbian S60 + Reverse Tether Proxy

A standalone **Python for S60 (PyS60)** web browser, background download manager, and PC reverse-tether proxy stack built and tested on a **Nokia 5233 (`RM-625`, Symbian S60v5)** with **Ubuntu Linux**.

> [!WARNING]
> **BETA / EXPERIMENTAL PROJECT:** PyBrowser is a beta project and is provided as-is. Features may be incomplete, unstable, or device-dependent. Further development is not guaranteed; the project may or may not receive future updates. Use it at your own risk and make backups of important phone data.

Works over **USB (`PC Suite`)** or **Bluetooth RFCOMM** even **without a SIM card**, **without Wi-Fi**, and in **Symbian Offline mode** by connecting directly to `127.0.0.1:8080` over a **SymbioLink** reverse TCP tunnel.

---

## Architecture

```text
Nokia 5233 (PyBrowser on PyS60 2.0.0 / 1.4.5)
  └─ Direct TCP 127.0.0.1:8080 (bypasses Symbian RConnection / IAP)
       │
       ▼  SymbioLink Tunnel (symdb reverse tcp:8080 tcp:127.0.0.1:8081)
          ├─ USB CDC-ACM (usb:/dev/ttyACM1)
          └─ Bluetooth RFCOMM (bt:<MAC>/1)
       │
       ▼  symbian_proxy.py (PC 127.0.0.1:8081)
          ├─ /__nokia_stream_* -> PYV1 segmented video/audio stream & local upload transcode
          ├─ /__nokia_media?... -> ffmpeg transcode (320px MPEG-4 SP + AAC / MP3) + 206 Range cache
          └─ HTTP/HTTPS proxy   -> WebOne (127.0.0.1:8080 or /etc/webone.conf, TLS 1.2/1.3 & HTTP/2 -> HTTP/1.0)
```

---

## Features (`pybrowser.py`)

- **Works in Offline Mode:** Opens loopback sockets to `127.0.0.1:8080` without invoking Symbian `RConnection`.
- **HTML & Form Rendering:** Parses headings, text, links, clickable `<form>` search inputs, and inline images (`JPEG`/`PNG`/`GIF`/`BMP`) resized asynchronously via non-blocking queues.
- **Touch & Hardware Controls:** Touch drag scrolling, right-edge margin page tap, D-pad/Volume key scroll, `*`/`#` zoom, `0` fullscreen toggle, custom `Canvas` card tabs (**Page**, **Links**, **Bookmarks**, **Downloads**, **History**).
- **Non-Blocking Multithreaded Download Manager:**
  - Configurable concurrent downloads (`Max parallel DLs`) and per-file HTTP `Range` splits (`DL threads`: `1–8`, default `2`).
  - Per-segment temp files (`.p0`, `.p1`, ...) merged sequentially on finish (avoids Symbian FAT32 seek stalls), with **Pause**, **Resume (`206`)**, **Cancel**, speed readout, and automatic single-stream fallback when a server ignores `Range`.
- **In-App Streaming & Offline Media Player (`pybrowser.py` + `symbian_proxy.py`):**
  - Video links (including direct `.mp4`, `.3gp`, `.mkv`, `.webm`, `.flv`, or `/watch?v=` links) default to **Stream Inside PyBrowser**, using PC `PYV1` 10-second segments (synchronized JPEG video frames + 48 kbps mono MP3 via `audio.Sound`) with lookahead prefetching (`Balanced 320p@8fps` default, switchable to `BT Saver 240p` or `USB Smooth 320p`).
  - Full in-player controls: Play/Pause, timeline scrub bar, `-10s`/`+10s` seek, live volume (`V-` / `V+`, side Volume keys, D-Pad Up/Down, `0–100%`), `FULL` (`0`), and quality switcher (`#`).
  - **Downloaded Media Playback:** Tap `Done` items in **Downloads** or open **Options → Download → Play Downloaded Media...** (`E:\Downloads`, `E:\Videos`, etc.) to play downloaded audio offline inside PyBrowser or play/stream downloaded video offline via RealPlayer or inside PyBrowser via PC upload (`/__nokia_stream_upload`).
  - Also still supports downloading transcoded `.mp4`/`.mp3` files (`Watch 3 min / 10 min / Full / Custom start MM:SS / Play Audio Only`).

---

## Repository Files

- `pybrowser.py` — PyS60 browser & multithreaded download client (bundled into `PyBrowser.sis` or pushed to `E:\data\python\pybrowser.py`)
- `symbian_proxy.py` — PC wrapper proxy & `ffmpeg` media transcoder (`127.0.0.1:8081` → WebOne)
- `pybrowser_gui.py` — GTK 3 PC companion GUI (`pybrowser-gui`) for dependency checks, USB/Bluetooth/Wi-Fi device discovery, and reverse tether control
- `reverse_tether.sh` — Ubuntu helper script (`pybrowser-tether`) to verify WebOne, start `symbian_proxy.py`, launch SymbioLink app on phone, and open `symdb reverse`
- `packaging/phone/build_sis.py` — Pure-Python Symbian 9 SIS builder creating standalone `PyBrowser.sis` (`0xe1234b01`) and one-file `PyBrowser_Mega.sis` (`PyBrowser` + `PyS60 2.0.0` + `PyS60 1.4.5` + `SymbioLink`)
- `packaging/pc/build_deb.sh`, `packaging/pc/install-pc.sh`, `packaging/pc/pybrowser-proxy.service` — Single-package Ubuntu/Debian builder (`dist/pybrowser-tether_1.0.0_all.deb`) and installer
- `docs/Wunderland_User_Guide.md` — First-time end-user walkthrough for S60v3 / S60v5 (Wunderland Store release)
- `docs/Symbian_Reverse_Proxy_Guide.md` — Complete technical replication guide, blockers encountered on Nokia 5233, and exact bypasses
- `docs/PyBrowser_Guide.md` — Internal architecture, controls, and known limitations

---

## Quick Start

### 1. Single-Package PC Setup (Ubuntu / Debian)
```bash
# Build & install single PC package (pybrowser-tether + symdb CLI + udev + systemd proxy)
./packaging/phone/build_sis.py
./packaging/pc/build_deb.sh
sudo ./packaging/pc/install-pc.sh --webone-deb /path/to/webone.linux-amd64.deb
```
*(Or manual setup: install `symbiolink`, `ffmpeg`, and `WebOne 0.19.0` with `Port=8080`, `SslEnable=yes`, `AllowNonHttpsCONNECT=true`.)*

### 2. Single-File Phone Setup (`PyBrowser_Mega.sis`)
Transfer `/usr/share/pybrowser/phone/PyBrowser_Mega.sis` (or `dist/PyBrowser_Mega.sis`) to the phone and install it once — it installs **PyS60 1.4.5**, **SymbioLink (`0xe7a3d601`)**, **PyS60 2.0.0 (`0x20022ee8`)**, and **PyBrowser (`0xe1234b01`)** as its own app icon.

*(If SymbioLink is already installed & connected over USB, you can run `pybrowser-tether --install-phone E`.)*

### 3. Connect & Browse
```bash
pybrowser-gui             # or ./pybrowser_gui.py (GTK 3 PC GUI)
pybrowser-tether          # or ./reverse_tether.sh (CLI)
```
Plug USB in **PC Suite** mode (or start **SymbioLink** on phone) and open **PyBrowser** directly from the phone menu!

---

## Support PyBrowser

If PyBrowser is useful to you, you can support its continued development with a voluntary donation:

[![Donate with PayPal](https://img.shields.io/badge/Donate-PayPal-00457C?logo=paypal&logoColor=white)](https://paypal.me/AQUIFKHAN)

**PayPal:** https://paypal.me/AQUIFKHAN  
**Contact:** aquif1990@gmail.com

Thank you for supporting development and preservation of software for classic Symbian devices!
