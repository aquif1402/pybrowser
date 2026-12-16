# PyBrowser & Reverse Tether — First-Time User Guide (S60v3 / S60v5 / Symbian)

Browse the modern HTTPS web and stream/download files on your Symbian phone using your PC's internet connection — **no SIM card, no cellular data, and no phone Wi-Fi needed** (even works in **Offline mode**).

Tested on **Nokia 5233 (`RM-625`, Symbian S60v5)** and compatible with supported S60v3 / S60v5 / Symbian^3 devices running **SymbioLink** + **PyS60**.

---

## Before You Start (What You Need)
- A supported Symbian phone (S60v3 / S60v5 / Symbian^1 / Symbian^3)
- A **USB data cable** (recommended, fastest) **or Bluetooth**
- A **Linux PC (Ubuntu / Debian)** with internet access

---

## Step 1: Install on Your Phone (`PyBrowser_Mega.sis`)

1. Download **`PyBrowser_Mega.sis`** from Wunderland Store (or transfer it to your phone memory / SD card `E:`).
2. Make sure third-party / self-signed apps are allowed on your phone:
   - Open **Menu → Settings → Application mgr. → Installation settings**
   - Set **Software installation** to **All**
   - *(Note: If your phone firmware rejects unsigned/high-capability embedded packages such as `SymbioLink` or `PyS60`, apply your phone's standard `InstallServer` patch via ROMPatcher+ before installing.)*
3. Open **`PyBrowser_Mega.sis`** in File Manager and tap **Yes / Continue** through each prompt (install to **`E:` Memory card** if available).
   - This single mega-package automatically installs:
     - **Python for S60 (`1.4.5`)** — needed by SymbioLink
     - **SymbioLink (`0xe7a3d601`)** — the USB/Bluetooth bridge daemon
     - **Python for S60 (`2.0.0`)** — faster Python 2.5 runtime + `select`/`zlib` for PyBrowser
     - **PyBrowser (`0xe1234b01`)** — standalone browser icon in your Applications menu

*(Already have `SymbioLink` and `PyS60 2.0.0` installed? Install the smaller **`PyBrowser.sis`** instead!)*

---

## Step 2: Install on Your Ubuntu / Debian PC

> **No Nokia PC Suite software is needed on Linux.** The built-in Linux `cdc_acm` driver handles USB automatically after installing our `.deb` package.

1. Download **`webone_*.linux-amd64.deb`** (WebOne HTTP/1.0 HTTPS downgrade proxy from `github.com/atauenis/webone`) and **`pybrowser-tether_1.0.0_all.deb`**.
2. Install both packages (or run the included helper script):
   ```bash
   sudo apt update
   sudo apt install -y /path/to/webone_*.linux-amd64.deb
   sudo apt install -y /path/to/pybrowser-tether_1.0.0_all.deb
   ```
   *(Or from the repo folder: `sudo ./packaging/pc/install-pc.sh --webone-deb /path/to/webone_*.deb`)*
3. Ensure WebOne allows HTTPS proxying in `/etc/webone.conf`:
   ```ini
   [Server]
   Port=8080
   IP=127.0.0.1

   [SecureProxy]
   SslEnable=yes
   AllowNonHttpsCONNECT=true
   ```
   Then start WebOne (if needed):
   ```bash
   sudo systemctl enable --now webone
   ```
4. Launch the PC companion app from your app menu (**PyBrowser Reverse Tether**) or terminal:
   ```bash
   pybrowser-gui
   ```
   Make sure the top **PC Dependencies & Services** table shows **`OK`** for WebOne Proxy, SymbioLink (`symdb`), PySerial, Media Proxy (`8081`), FFmpeg, USB Permissions, and Bluetooth.

---

## Step 3: Connect Your Phone to the PC

### Option A: USB Cable (Recommended — Fastest & Plug-and-Play)
1. Plug the USB cable between your phone and PC.
2. When the phone asks **"Select USB mode"**, choose **`PC Suite`** *(required — Mass Storage / Media Transfer modes do not expose the serial bridge)*.
3. Open **SymbioLink** on your phone (if it didn't start automatically at boot).
4. In **`pybrowser-gui`** on PC:
   - Keep interface on **USB (PC Suite)** and click **Discover Devices**.
   - Select your phone (`usb:/dev/ttyACM1` → `trusted (USB)`).
   - Click **Connect & Start Reverse Tether**.
5. *(Alternative CLI)*: Just run `pybrowser-tether` in a terminal.

### Option B: Bluetooth (Wireless — No Cable Needed)
1. Turn **Bluetooth ON** on both your phone and PC, and pair them once in Ubuntu **Bluetooth Settings**.
2. On your phone, open **SymbioLink → Options → Bluetooth → On** (shows `RFCOMM channel 1`).
3. **One-time SymbioLink pairing** (required once over Bluetooth/Wi-Fi; USB is auto-trusted):
   - Either plug in USB once and run `symdb -s usb pair`, **OR**
   - In **`pybrowser-gui`**, select **Bluetooth** → **Discover Devices** → select your phone (`bt:<MAC>`) → click **Pair Device** and type the **6-digit code** shown on your phone screen.
4. Click **Connect & Start Reverse Tether** *(or CLI: `pybrowser-tether -s bt:<PHONE_MAC>`)*.

### Option C: Wi-Fi *(Untested / Experimental)*
1. Connect phone and PC to the same Wi-Fi network and start **SymbioLink** on your phone.
2. If Ubuntu's firewall (`ufw`) is active, allow discovery announcements (`sudo ufw allow 47021/udp`) or enter `<phone-ip>:47020` manually in **`pybrowser-gui`**.
3. Select **Wi-Fi (not tested)** → **Discover Devices** → **Pair Device** (first time) → **Connect & Start Reverse Tether**.

---

## Step 4: Browse on Your Phone!

1. Open **PyBrowser** from your phone's Applications menu (you can stay in **Offline** mode!).
2. On the home screen, tap **`[1] Invidious (YouTube)`**, or use the bottom toolbar / **Options**:
   - **Tabs (`Page` | `Links` | `Bookmarks` | `Downloads`):** switch between rendered page, numbered links, bookmarks, and background downloads.
   - **Scrolling:** Touch-drag on screen (S60v5), D-Pad Up/Down, Volume +/- keys, or tap right margin.
   - **Zoom:** Press `*` / `#` (or toolbar `Z-` / `Z+`).
   - **Fullscreen:** Press `0` (or `Options → Fullscreen: Toggle` / `FULL` button).
   - **Videos & Audio:** Tapping media links lets you **Stream Inside PyBrowser** directly (with timeline seek, Play/Pause, `V-`/`V+` & side Volume keys, quality switch `240p`/`320p`/`USB`, and Fullscreen), download PC-converted `3 min / 10 min / Full / Custom start` `.mp4`/`.mp3`, or **Download Raw File**.
   - **Play Downloaded Files:** Tap any finished card in **Downloads** or choose **Options → Download → Play Downloaded Media...** to play offline audio in PyBrowser or watch downloaded video in RealPlayer / streamed inside PyBrowser.
   - **Downloads:** Saved to `E:\Downloads\` (or `C:\Data\Downloads\`) with background multi-thread (`Range`) support, Pause/Resume, and live speed.

---

## Troubleshooting First-Time Issues

| Problem | Fix |
|---|---|
| Phone says *"Certificate error"* or *"Unable to install"* | Set **Software installation = All** in Application Manager; for high-capability `SymbioLink` / `PyS60` on strict firmware, enable ROMPatcher+ `InstallServer`. |
| **`No Nokia USB devices found`** | Pick **`PC Suite`** on the phone's USB prompt (not Mass Storage), start **SymbioLink** on phone, and check `USB Permissions` is `OK` in `pybrowser-gui`. |
| **Bluetooth connects/disconnects 3–4 times then quits** | Your PC isn't paired in SymbioLink yet (`symdb pair` / **Pair Device** button), or you're using an older `reverse_tether.sh` — update to the latest `pybrowser-tether` `.deb` and pair once. |
| **Pages fail to load / `Connection refused`** | Confirm **`pybrowser-tether` / Reverse Tether is Connected**, **WebOne** is `OK` in `pybrowser-gui` (`127.0.0.1:8080` or LAN IP from `/etc/webone.conf`), and `symbian_proxy` is running on `8081`. |
| **Permission denied on `/dev/ttyACM*` over SSH** | Add your user to `dialout`: `sudo usermod -aG dialout "$USER"` and log out/in. |
