# Complete Symbian Reverse Proxy & Reverse Tether Implementation Guide

**Verified Hardware & Environment:** Tested end-to-end on **Nokia 5233 (`RM-625`, Symbian S60 5th Edition / Symbian^1)** running **Python for S60 (`PyS60` 1.4.5 & 2.0.0)** paired with an **Ubuntu Linux PC** (`Python 3.12`, `WebOne 0.19.0`, `ffmpeg`, `SymbioLink 0.6.1`).

---

## 1. Architecture Overview

Symbian phones (especially S60v3/S60v5 devices without Wi-Fi or working cellular data) cannot natively browse the modern HTTPS/TLS 1.3 web or play modern H.264/VP9/Opus streams. This architecture solves both networking and compatibility by chaining a **SymbioLink reverse TCP tunnel**, a **media-transcoding wrapper proxy**, **WebOne**, and a **custom PyS60 loopback browser**:

```text
[Nokia 5233 — Symbian S60v5]
  PyBrowser (E:\data\python\pybrowser.py)
    └─ Direct TCP socket -> 127.0.0.1:8080 (bypasses Symbian RConnection / IAP)
         │
         ▼  SymbioLink SL/1 Multiplexed Tunnel (max 4 concurrent channels)
            ├─ USB (Fast):       usb:/dev/ttyACM1  (PC Suite CDC-ACM + symbiolink_usb.exe)
            └─ Bluetooth (Slow): bt:<MAC>/1        (RFCOMM serial channel 1)
         │
[Ubuntu PC]
  symdb reverse tcp:8080 tcp:127.0.0.1:8081
    └─ Listens on phone 127.0.0.1:8080, forwards to PC 127.0.0.1:8081
         │
         ▼  symbian_proxy.py (127.0.0.1:8081)
            ├─ /__nokia_media?... -> ffmpeg transcode to 320px MPEG-4 SP + AAC (.mp4) or MP3
            │                        cached in /tmp/symbian_cache_<md5>, served w/ Range 206
            └─ All HTTP/HTTPS proxy traffic -> WebOne (127.0.0.1:8080, or IP from /etc/webone.conf)
                                                 └─ Terminates TLS 1.2/1.3 & HTTP/2 -> HTTP/1.0
```

### Core Components Used in This Implementation
| Component | Path | Size | Role |
|---|---|---|---|
| **PyBrowser** | `E:\data\python\pybrowser.py` (`./pybrowser.py`) | `4367` lines | Symbian client (`PyS60`), non-blocking `select` HTTP/1.0 proxy browser & multithreaded downloader |
| **PC Proxy Wrapper** | `./symbian_proxy.py` | — | Relays HTTP/HTTPS to WebOne (auto-reads `/etc/webone.conf` or `127.0.0.1:8080`); runs `ffmpeg` + `206` Range caching |
| **WebOne** | `/usr/local/bin/webone` (`/etc/webone.conf`) | `0.19.0` | HTTPS/TLS termination & HTTP/1.0 downgrade proxy (`github.com/atauenis/webone`) |
| **SymbioLink** | `symdb` + `SymbioLink.sis` (`0xe7a3d601`) | `0.6.1` | USB/BT/Wi-Fi bridge exposing `chan.listen` reverse TCP tunneling |
| **Launcher Script** | `./reverse_tether.sh` | — | One-command startup/status/stop script on Linux |

---

## 2. Step-by-Step Replication Guide

### Option A: Single-Package Install (Recommended)

#### 1. PC Side (`pybrowser-tether_1.0.0_all.deb`)
From this repository on Ubuntu/Debian:
```bash
./packaging/phone/build_sis.py
./packaging/pc/build_deb.sh
sudo ./packaging/pc/install-pc.sh --webone-deb /path/to/webone.linux-amd64.deb
```
This installs `pybrowser-proxy` (`symbian_proxy.py` as `pybrowser-proxy.service`), `pybrowser-tether` (`reverse_tether.sh`), vendored `symdb` (`symbiolink` CLI without PyQt dependency), `/lib/udev/rules.d/70-symbiolink.rules`, `dialout` group membership, and phone `.sis` files under `/usr/share/pybrowser/phone/`.

#### 2. Phone Side (`PyBrowser_Mega.sis`)
Copy `/usr/share/pybrowser/phone/PyBrowser_Mega.sis` (`dist/PyBrowser_Mega.sis`) to the phone and install it once. This single mega-`.sis` embeds and installs:
- `PythonForS60_1_4_5_3rdEd.sis` (`0x2000b1a0`)
- `SymbioLink.sis` (`0xe7a3d601`)
- `Python_20-441756-mobiles24.sisx` (`0x20022ee8`)
- `PyBrowser` standalone launcher app (`0xe1234b01`, with its own Applications icon running `pybrowser.py`)

If `SymbioLink` is already installed on the phone, you can also run `pybrowser-tether --install-phone E`.

### Option B: Manual Setup

#### Step 1: Prepare the Symbian Phone
1. **Allow high-capability / unsigned `.sis` packages (recommended):**
   - SymbioLink (`SwEvent`, `AllFiles`, `PowerMgmt`, `TrustedUI`) and high-capability PyS60 shells require either a **hacked Symbian phone** (e.g. ROMPatcher+ `InstallServer` patch) or **DevCert signing**.
2. **Install Python for S60 (`PyS60`):**
   - **PyS60 1.4.5** is required by `SymbioLink.sis` (`https://github.com/manojanasuri16/SymbioLink/raw/main/phone/vendor/PythonForS60_1_4_5_3rdEd.sis`).
   - **PyS60 2.0.0** (`Python_2.0.0.sis` + `PythonScriptShell` `0x20022ee9` + OpenC `pips`/`ssl` libs) is recommended for running `pybrowser.py` because its OpenC socket implementation supports `select` + non-blocking `setblocking(0)`. *(PyS60 1.4.5 callback fallback is also supported.)*
3. **Install & Pair `SymbioLink.sis` on the Phone:**
   - Locate the bundled SIS via `symdb sis-path`, transfer `SymbioLink.sis` to the phone via Bluetooth or Mass Storage (or `symdb install-app` if upgrading), and install it.
   - Start **SymbioLink** on the phone (`0xe7a3d601`).
   - Over **USB (`PC Suite` mode)**, SymbioLink trusts the cable automatically (`trusted (USB)`). Over **Bluetooth** (`Options → Bluetooth` on phone) or **Wi-Fi**, run `symdb -s bt:<PHONE_BT_MAC> pair` (or `symdb pair <ip>`) once.

### Step 2: Prepare the Linux PC

#### A. Install SymbioLink CLI & USB udev Rules
```bash
pipx install symbiolink
symdb setup-udev --install
```
Verify `/etc/udev/rules.d/70-symbiolink.rules` exists and reload udev:
```bash
sudo udevadm control --reload-rules && sudo udevadm trigger
```
Make sure your Linux user is in the serial group (`dialout` on Ubuntu, or `uucp` where applicable):
```bash
sudo usermod -aG dialout "$USER"
```

#### B. Install and Configure `WebOne` + `ffmpeg`
1. Install `ffmpeg` (for video/audio playback compatibility):
   ```bash
   sudo apt update && sudo apt install -y ffmpeg
   ```
2. Install **WebOne** (`https://github.com/atauenis/webone`) and ensure `/etc/webone.conf` has HTTP/1.0 + SSL proxy termination enabled:
   ```ini
   [Server]
   Port=8080
   IP=127.0.0.1
   HideClientErrors=yes
   ConnectionTimeout=30

   [SecureProxy]
   SslEnable=yes
   AllowNonHttpsCONNECT=true
   ```
   *(`symbian_proxy.py` and `reverse_tether.sh` automatically read `IP=` / `Port=` from `/etc/webone.conf` and fall back to `127.0.0.1:8080`, or you can override via `WEBONE_HOST` / `WEBONE_PORT` env vars.)*
3. Start WebOne:
   ```bash
   sudo systemctl enable --now webone
   ```

#### C. Clone Repo & Push `pybrowser.py`
1. Clone this repository:
   ```bash
   git clone https://github.com/aquif1402/pybrowser.git
   cd pybrowser
   ```
2. Connect the phone via USB cable and choose **PC Suite** mode on the phone.
3. Verify `symdb` sees the phone and push `pybrowser.py`:
   ```bash
   symdb devices
   symdb push pybrowser.py E:\\data\\python\\pybrowser.py
   ```
   *(Pass `-s usb:/dev/ttyACM1` explicitly if multiple devices are attached.)*

### Step 3: Start the Reverse Tether Stack
Run the helper script from inside the repo:
```bash
./reverse_tether.sh
```
Or manually:
```bash
# 1. Start PC proxy wrapper
python3 ./symbian_proxy.py

# 2. Ensure the full SymbioLink app (not only boot symbiolinkd) is running on the phone
symdb daemon app

# 3. Start reverse TCP tunnel (phone 127.0.0.1:8080 -> PC 127.0.0.1:8081)
symdb reverse tcp:8080 tcp:127.0.0.1:8081 -v
```
For **Bluetooth** instead of USB:
```bash
./reverse_tether.sh -s bt:<PHONE_BT_MAC>/1
```
Then open **Python** (`Python2.0.0` / `PythonScriptShell`) on the phone and run **`e:pybrowser.py`**.

---

## 3. Blockers Encountered & How Each Was Bypassed

### Blocker 1: Symbian Offline Mode & `RConnection` / Access Point Rejection
- **Symptom:** Native Symbian apps and built-in Browser fail with *"Unable to use network, phone is currently in offline mode"* or *"Connection not available"* even when `127.0.0.1` proxy Access Points are configured.
- **Cause:** Standard S60 networking forces `RConnection` / IAP selection (`socket.select_access_point()`). Phones without Wi-Fi (like Nokia 5233) or in Offline mode abort before opening any TCP connection—even to loopback `127.0.0.1`.
- **Bypass:** Built **`PyBrowser`** on PyS60 to open raw `socket.socket(socket.AF_INET, socket.SOCK_STREAM)` directly to `("127.0.0.1", 8080)` without calling `RConnection` or `select_access_point()`. Works in **Offline mode** and **without a SIM card**.

### Blocker 2: `symbiolinkd 0.6.1 has no port forwarding (0.6.0+)`
- **Symptom:** Running `symdb reverse ...` right after plugging in USB fails with `symbiolinkd 0.6.1 has no port forwarding`.
- **Cause:** At phone boot, `symbiolinkd.exe` (`0xe7a3d5fb`) handles core RPC (`fs`, `screen`, `input`), whereas `chan.listen` / `chan.open` (forward & reverse tunneling) is only implemented in the full PyS60 **SymbioLink** application (`0xe7a3d601`).
- **Bypass:** Run `symdb -s <target> daemon app` and poll `symdb caps` until `"forward"` appears (~10–15 seconds) before invoking `symdb reverse`. (`reverse_tether.sh` does this automatically.)

### Blocker 3: Linux `cdc_acm` Skips Nokia's SymbioLink USB Port
- **Symptom:** Phone is plugged in under **PC Suite** mode, `/dev/ttyACM0` appears (Nokia modem), `symdb devices` sees nothing, or fails with `Permission denied`.
- **Cause:** The second CDC-ACM interface used by `symbiolink_usb.exe` (`0xe7a3d5f8`) advertises a vendor-specific subclass/protocol, so Linux `cdc_acm` ignores it unless the USB VID/PID is registered dynamically, and `/dev/ttyACM*` lacks user permissions.
- **Bypass:** SymbioLink's `70-symbiolink.rules` injects `echo 0421 $attr{idProduct} 02 > /sys/bus/usb/drivers/cdc_acm/new_id` on USB attach and adds `TAG+="uaccess"` (`MODE="0660", GROUP="uucp"`).

### Blocker 4: Single-Session Lockout & 4-Channel Multiplexer Limit
- **Symptom:** Running `symdb devices`, `symdb screencap`, `symdb push`, or connecting PC gamepad tools kills the active reverse tether (`connection closed by peer` / tunnel hangs). Starting too many simultaneous requests drops pages/downloads.
- **Cause:** SymbioLink holds **one active PC control session** at a time (`usb:` or `bt:`), and `chan.listen` allows at most **`max_channels: 4`** concurrent forwarded TCP connections (`window 65536`).
- **Bypass:**
  1. Never run `symdb` commands while browsing (`reverse_tether.sh --status` inspects only local sockets/PIDs so it won't kill an active tunnel).
  2. Added `Max parallel DLs` (default `2`) and `DL threads (multi)` (presets `1–4`, default `2`) in `PyBrowser` so downloads stay within SymbioLink's 4-channel ceiling and leave free channels for page browsing.

### Blocker 5: Modern HTTPS / TLS 1.2–1.3 / HTTP/2 Failure on S60v5
- **Symptom:** Direct HTTPS sites fail SSL handshake or return garbled/HTTP2 responses on Symbian.
- **Cause:** Symbian S60v5 predates TLS 1.2/1.3, SNI, modern ECC ciphers, and HTTP/2.
- **Bypass:** `PyBrowser` sends **plain `HTTP/1.0` proxy requests** (`GET https://... HTTP/1.0`) over the tunnel to **WebOne**, which performs full modern HTTPS/TLS/HTTP2 requests on Ubuntu and downgrades responses cleanly to `HTTP/1.0` (with optional `gzip` decompression or `identity`).

### Blocker 6: Modern Video/Audio Playback Failure in Symbian RealPlayer
- **Symptom:** Downloading or streaming `.mp4`/`.webm`/YouTube-Invidious videos on Nokia 5233 fails to play (*"Unable to play media"*), lacks `Content-Length`, or cannot stream without downloading the entire file first.
- **Cause:** Modern streams use H.264 High Profile, VP9, Opus, or fragmented/unseekable containers (`moov` atom at end) unsupported by Nokia 5233's hardware decoder (`MPEG-4 SP` / low-bitrate baseline).
- **Bypass:** Placed **`symbian_proxy.py`** (`127.0.0.1:8081`) in front of WebOne (`192.168.2.5:8080`). Any `/__nokia_media?url=...&fmt=mp4|mp3&dur=...&start=...` request is transcoded on PC via `ffmpeg` (`-vf scale=320:-2 -c:v mpeg4 -b:v 160k -profile:v 0 -c:a aac -ar 22050 -ac 1 -b:a 32k -movflags +faststart`, or mono `64k` MP3), cached in `/tmp/symbian_cache_<hash>` (`CACHE_TTL_S = 1800`s), and served with `Content-Length` + `Accept-Ranges: bytes` (`206 Partial Content`).

### Blocker 7: WebOne `Keep-Alive` Socket Hangs & Slow Archive.org Fallbacks
- **Symptom:** Pages appear loaded in proxy logs yet `PyBrowser` stalls for 20–60 seconds before displaying, or HTTP 403/500 pages hang indefinitely.
- **Cause:** WebOne frequently holds `Connection: Keep-Alive` sockets open after sending the body, and when `SearchInArchive=yes` is enabled in `/etc/webone.conf`, WebOne queries `archive.org` on origin errors.
- **Bypass:** `PyBrowser`'s `read_body_bytes()` breaks immediately once `Content-Length` bytes (or chunked `0\r\n\r\n` terminator) are received, enforces `TIMEOUT_S = 18` (`IMG_TIMEOUT_S = 6`), and `symbian_proxy.py` caps idle upstream sockets at `25` seconds. *(Set `SearchInArchive=no` in `/etc/webone.conf` if you prefer fast error responses over Wayback Machine lookups.)*

### Blocker 8: PC Multi-Interface IPv4 Routing Trap & VPN Kill-Switches
- **Symptom:** Tunnel and proxy are running, yet IPv4-only sites (e.g., `68k.news`) time out while dual-stack/IPv6 sites (`google.com`) succeed; or a PC VPN kill-switch breaks connection to `192.168.2.5:8080`.
- **Cause:** When an offline Ethernet interface (`enp5s0`) has a lower NetworkManager route metric (`20100`) than a live mobile USB tether (`enx...`, metric `20101`), Linux routes all IPv4 traffic into the offline Ethernet gateway while IPv6 uses the tether. Additionally, Android/carrier APNs set to `IPv6-only` drop PC IPv4 forwarding altogether.
- **Bypass:**
  - Lower the active internet interface's IPv4 metric (`nmcli connection modify "<name>" ipv4.route-metric 50`).
  - Set mobile hotspot/tether APN protocol to **`IPv4/IPv6`**.
  - When using a strict VPN kill-switch on PC, bind WebOne to `127.0.0.1` instead of the LAN IP.

### Blocker 9: Symbian Phone Freezes, UI Scroll Bugs, & FAT32 File Seeking Stalls
- **Symptom:** Opening image-heavy pages or downloading large files freezes the phone UI; `appuifw.Listbox` tabs don't update on touch drag; Cloudflare `"Checking your browser"` meta-refresh pages loop infinitely; multithreaded `seek()` writes past EOF stall Symbian FAT32 SD cards.
- **Bypass in `PyBrowser`:**
  - Replaced blocking loops with non-blocking `select` + `e32.Ao_timer` polling (`BgDownload`, `_DlPart`, `_tick_img_queue`), keeping browsing responsive during active downloads.
  - Replaced `Listbox` views with custom `appuifw.Canvas` card views (`Links`, `Bookmarks`, `Downloads`, `History`).
  - Capped `<meta http-equiv="refresh">` at 2 hops with cycle detection and challenge-page guards.
  - For multithreaded downloads (`DL threads > 1`), each Range segment streams sequentially to its own `.p0`, `.p1`, ... file on `E:\Downloads\` and merges sequentially on completion—avoiding FAT32 sparse-file `seek()` stalls and enabling full Pause/Resume per part (with automatic `200 OK` fallback if the origin ignores `Range`).

---

## 4. Quick Verification & Troubleshooting Commands

| Check | Command | Expected Result |
|---|---|---|
| Check tunnel & proxies | `~/reverse_tether.sh --status` | WebOne `UP`, `symbian_proxy` `UP`, Tunnel `RUNNING` |
| Test proxy chain from PC | `curl -I --proxy http://127.0.0.1:8081 http://example.com/` | `HTTP/1.0 200 OK` + `Via: HTTP/1.0 WebOne/0.19.0.0` |
| Test HTTP Range (for multi-DL) | `curl -s -D - -o /dev/null --http1.0 -r 0-99 --proxy http://127.0.0.1:8081 http://www.python.org/static/img/python-logo.png` | `HTTP/1.0 206 Partial Content`, `Content-Length: 100` |
| Check SymbioLink device (stops tunnel) | `symdb devices` | Lists `usb:/dev/ttyACM1` (`trusted (USB)`) |
| Check phone IPv4 vs IPv6 on PC | `curl -4 -I -m 5 http://example.com/` | Must succeed (`HTTP/1.1 200 OK`) for IPv4-only sites |
| Check phone crash logs | `E:\data\python\pybrowser_crash.log` | Empty/absent unless a Python exception occurred |
