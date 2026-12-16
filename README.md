# PyBrowser for Symbian S60 + Reverse Tether Proxy

A standalone **Python for S60 (PyS60)** web browser, background download manager, and PC reverse-tether proxy stack built and tested on a **Nokia 5233 (`RM-625`, Symbian S60v5)** with **Ubuntu Linux**.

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
- **Media Streaming & Transcoding (`symbian_proxy.py` + `ffmpeg`):**
  - Video/audio links offer `Watch 3 min`, `Watch 10 min`, `Watch Full Video`, `Custom start MM:SS`, `Play Audio Only (MP3)`, or `Download Raw File`, converted on PC to Nokia 5233-playable `.mp4` / `.mp3` with `+faststart`.

---

## Repository Files

- `pybrowser.py` — PyS60 browser & multithreaded download client (install to `E:\data\python\pybrowser.py` on phone)
- `symbian_proxy.py` — PC wrapper proxy & `ffmpeg` media transcoder (`127.0.0.1:8081` → WebOne)
- `reverse_tether.sh` — Ubuntu helper script to verify WebOne, start `symbian_proxy.py`, launch SymbioLink app on phone, and open `symdb reverse`
- `docs/Symbian_Reverse_Proxy_Guide.md` — Complete replication guide, blockers encountered on Nokia 5233, and exact bypasses
- `docs/PyBrowser_Guide.md` — Internal architecture, controls, and known limitations

---

## Quick Start

### 1. PC Setup (Ubuntu / Linux)
- Install **SymbioLink** (`pipx install symbiolink && symdb setup-udev --install`)
- Install **WebOne** (`0.19.0`, configured with `Port=8080`, `SslEnable=yes`, `AllowNonHttpsCONNECT=true`) and **`ffmpeg`**
- Install **PyS60** (`1.4.5` for SymbioLink, `2.0.0` recommended for `PyBrowser`) and **`SymbioLink.sis`** on your phone

### 2. Deploy & Connect
```bash
# Push browser to Nokia 5233
symdb push pybrowser.py E:\\data\\python\\pybrowser.py

# Start WebOne + symbian_proxy.py + USB reverse tunnel
./reverse_tether.sh
```
On the phone, open **Python** (`PythonScriptShell`) and run **`e:pybrowser.py`**.
