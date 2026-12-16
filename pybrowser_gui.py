#!/usr/bin/env python3
"""PyBrowser PC Companion & Reverse Tether GUI (GTK 3).

Provides:
  1. Dependency & service health checks (WebOne, SymbioLink, symbian_proxy,
     ffmpeg, pyserial, udev rules, serial group permissions).
  2. Interface-scoped phone discovery and connection for USB, Bluetooth,
     and Wi-Fi (labeled untested).
  3. Live managed reverse tunnel (phone 127.0.0.1:8080 -> PC 127.0.0.1:8081
     -> WebOne) plus one-click phone app launch / pairing / SIS install.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import grp
import os
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

# ---------------------------------------------------------------------------
# Locate symbiolink & symbian_proxy in repo, installed /usr/share, or pipx venv
# ---------------------------------------------------------------------------

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
SHARE_DIR = "/usr/share/pybrowser"


def _bootstrap_paths():
    candidates = [SCRIPT_DIR, SHARE_DIR]
    home = os.path.expanduser("~")
    pipx_glob = os.path.join(
        home, ".local", "share", "pipx", "venvs", "symbiolink", "lib", "python*", "site-packages"
    )
    candidates.extend(sorted(glob.glob(pipx_glob)))
    for path in candidates:
        if os.path.isdir(path) and path not in sys.path:
            sys.path.insert(0, path)


_bootstrap_paths()

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

try:
    import symbiolink
    from symbiolink import targets, transport
    from symbiolink.auth import KeyStore
    from symbiolink.device import load_state
except ImportError:
    symbiolink = None
    targets = None
    transport = None
    KeyStore = None
    load_state = None

try:
    from symbian_proxy import _detect_webone_target
except ImportError:
    def _detect_webone_target():
        return "127.0.0.1", 8080


# ---------------------------------------------------------------------------
# Helpers: locating scripts, binaries, ports, and dependency status
# ---------------------------------------------------------------------------

def find_symdb_cmd():
    for cand in (
        shutil.which("symdb"),
        "/usr/bin/symdb",
        os.path.expanduser("~/.local/bin/symdb"),
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def find_proxy_script():
    for cand in (
        os.path.join(SCRIPT_DIR, "symbian_proxy.py"),
        os.path.join(SHARE_DIR, "symbian_proxy.py"),
        os.path.expanduser("~/Downloads/symbian_proxy.py"),
    ):
        if os.path.isfile(cand):
            return cand
    return None


def find_sis_package():
    for cand in (
        os.path.join(SCRIPT_DIR, "dist", "PyBrowser_Mega.sis"),
        os.path.join(SCRIPT_DIR, "dist", "PyBrowser.sis"),
        os.path.join(SHARE_DIR, "phone", "PyBrowser_Mega.sis"),
        os.path.join(SHARE_DIR, "phone", "PyBrowser.sis"),
    ):
        if os.path.isfile(cand):
            return cand
    return None


def is_port_open(host, port, timeout=0.8):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        sock.close()


def _user_in_serial_group():
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        user = os.environ.get("USER", "")
    gids = set(os.getgroups())
    for gname in ("dialout", "uucp"):
        try:
            g = grp.getgrnam(gname)
            if g.gr_gid in gids or user in g.gr_mem:
                return True, gname
        except KeyError:
            continue
    return False, None


def check_dependencies():
    """Return list of (name, status_level, detail) dicts.

    status_level is one of: 'ok', 'warn', 'missing'.
    """
    results = []
    webone_host, webone_port = _detect_webone_target()

    # 1. WebOne binary/package + live port
    webone_bin = shutil.which("webone") or (
        "/usr/share/webone/webone" if os.path.isfile("/usr/share/webone/webone") else None
    )
    webone_up = is_port_open(webone_host, webone_port)
    if webone_up:
        results.append(("WebOne Proxy", "ok", f"Listening on {webone_host}:{webone_port}"))
    elif webone_bin:
        results.append((
            "WebOne Proxy",
            "warn",
            f"Installed ({webone_bin}) but {webone_host}:{webone_port} is DOWN",
        ))
    else:
        results.append((
            "WebOne Proxy",
            "missing",
            f"Not installed and {webone_host}:{webone_port} unreachable",
        ))

    # 2. SymbioLink Python package + symdb CLI
    symdb_path = find_symdb_cmd()
    if symbiolink is not None and symdb_path:
        ver = getattr(symbiolink, "__version__", "unknown")
        results.append(("SymbioLink (symdb)", "ok", f"v{ver} ({symdb_path})"))
    elif symbiolink is not None:
        results.append(("SymbioLink (symdb)", "warn", "Python module OK, symdb executable not in PATH"))
    else:
        results.append(("SymbioLink (symdb)", "missing", "symbiolink module not found"))

    # 3. pyserial
    try:
        import serial  # noqa: F401
        results.append(("PySerial", "ok", "serial module available"))
    except ImportError:
        results.append(("PySerial", "missing", "Install python3-serial (needed for USB)"))

    # 4. symbian_proxy.py wrapper + port 8081
    proxy_script = find_proxy_script()
    proxy_up = is_port_open("127.0.0.1", 8081)
    if proxy_up and proxy_script:
        results.append(("Media Proxy (8081)", "ok", f"Running on 127.0.0.1:8081 ({proxy_script})"))
    elif proxy_script:
        results.append(("Media Proxy (8081)", "warn", f"Stopped — will auto-start from {proxy_script}"))
    else:
        results.append(("Media Proxy (8081)", "missing", "symbian_proxy.py not found"))

    # 5. ffmpeg
    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        results.append(("FFmpeg", "ok", ffmpeg_path))
    else:
        results.append(("FFmpeg", "warn", "Not installed (video/audio transcoding disabled)"))

    # 6. udev + serial group + bluetoothctl
    udev_ok = any(
        os.path.isfile(p)
        for p in (
            "/lib/udev/rules.d/70-symbiolink.rules",
            "/etc/udev/rules.d/70-symbiolink.rules",
            "/usr/lib/udev/rules.d/70-symbiolink.rules",
        )
    )
    in_grp, grp_name = _user_in_serial_group()
    if udev_ok and in_grp:
        results.append(("USB Permissions", "ok", f"udev rule present, user in '{grp_name}'"))
    elif udev_ok or in_grp:
        note = []
        if not udev_ok:
            note.append("missing 70-symbiolink.rules")
        if not in_grp:
            note.append("user not in dialout/uucp")
        results.append(("USB Permissions", "warn", "; ".join(note)))
    else:
        results.append(("USB Permissions", "warn", "Missing udev rule & dialout group"))

    btctl = shutil.which("bluetoothctl")
    if btctl:
        results.append(("Bluetooth (BlueZ)", "ok", btctl))
    else:
        results.append(("Bluetooth (BlueZ)", "warn", "bluetoothctl not found (BT discovery unavailable)"))

    return results


# ---------------------------------------------------------------------------
# Interface-specific device discovery
# ---------------------------------------------------------------------------

def discover_for_interface(iface, wifi_seconds=2.5, probe_timeout=2.5):
    """Discover SymbioLink devices ONLY on the requested interface ('usb'|'bt'|'wifi')."""
    if targets is None or transport is None:
        raise RuntimeError("symbiolink library is not available")

    rows = []
    if iface == "usb":
        ports = transport.find_usb_ports()
        if ports:
            def _probe_usb(dev):
                spec = f"usb:{dev}"
                try:
                    model, pid, state, _srv = targets._probe(spec, probe_timeout)
                    return (spec, "usb", model or "Nokia", pid or "-", state or "ready")
                except PermissionError:
                    return (spec, "usb", "Nokia ACM", "-", "permission denied (dialout/udev)")
                except Exception:
                    return None

            with ThreadPoolExecutor(max_workers=min(8, len(ports))) as pool:
                for res in pool.map(_probe_usb, ports):
                    if res is not None:
                        rows.append(res)
            if not rows:
                for dev in ports:
                    rows.append((
                        f"usb:{dev}",
                        "usb",
                        "Nokia ACM port",
                        "-",
                        "no SymbioLink reply (start SymbioLink on phone)",
                    ))
        else:
            for loc in transport.find_usblib_devices():
                spec = f"usblib:{loc}"
                try:
                    model, pid, state, _srv = targets._probe(spec, probe_timeout)
                    rows.append((spec, "usblib", model or "Nokia", pid or "-", state or "ready"))
                except Exception as exc:
                    rows.append((spec, "usblib", "Nokia USB", "-", f"probe error: {str(exc)[:45]}"))

    elif iface == "bt":
        known = transport.bt_known_devices()
        if known:
            def _probe_bt(item):
                mac, name = item
                spec = f"bt:{mac}"
                try:
                    model, pid, state, _srv = targets._probe(spec, probe_timeout + 2.0)
                    return (spec, "bt", model or name or "?", pid or "-", state or "ok")
                except Exception as exc:
                    return (
                        spec,
                        "bt",
                        name or "Bluetooth device",
                        "-",
                        f"paired in BlueZ; probe: {str(exc)[:48]}",
                    )

            with ThreadPoolExecutor(max_workers=min(6, len(known))) as pool:
                futs = [pool.submit(_probe_bt, item) for item in known]
                for fut in as_completed(futs):
                    rows.append(fut.result())

    elif iface == "wifi":
        store = KeyStore() if KeyStore is not None else None
        for ann in transport.discover(seconds=wifi_seconds):
            spec = f"{ann.host}:{ann.port}"
            pid = ann.info.get("id") or "-"
            model = ann.info.get("model") or "?"
            state = ""
            if ann.info.get("auth") and store is not None:
                state = "paired" if store.key_for(pid) else "unpaired (pair needed)"
            elif ann.info.get("auth"):
                state = "auth required"
            else:
                state = "open"
            rows.append((spec, "wifi (untested)", model, pid, state))

        # Also offer recently used Wi-Fi endpoints remembered by symdb
        if load_state is not None:
            seen_specs = {r[0] for r in rows}
            for remembered in load_state().get("wifi", []) or []:
                if remembered not in seen_specs:
                    rows.append((remembered, "wifi (untested)", "Saved host", "-", "saved — select to connect"))

    else:
        raise ValueError(f"Unknown interface: {iface}")

    return rows


# ---------------------------------------------------------------------------
# GTK 3 Application Window
# ---------------------------------------------------------------------------

STATUS_MARKUP = {
    "ok": '<span foreground="#1b7f37" weight="bold">OK</span>',
    "warn": '<span foreground="#b45309" weight="bold">WARN</span>',
    "missing": '<span foreground="#b91c1c" weight="bold">MISSING</span>',
}


class PyBrowserGuiWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="PyBrowser PC Companion — Symbian Reverse Tether")
        self.set_default_size(820, 650)
        self.set_border_width(12)

        self.selected_iface = "usb"
        self.tunnel_proc = None
        self.owned_proxy_proc = None
        self.discovering = False

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add(root)

        self._build_dep_section(root)
        self._build_discover_section(root)
        self._build_action_bar(root)
        self._build_log_section(root)

        self.connect("destroy", self._on_destroy)

        # Initial dependency check + fast USB scan
        self.on_refresh_deps(None)
        GLib.timeout_add(300, self._initial_scan)

    # -- UI Sections --------------------------------------------------------

    def _build_dep_section(self, parent):
        frame = Gtk.Frame(label=" 1. PC Dependencies & Services ")
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        vbox.set_border_width(8)
        frame.add(vbox)

        # Name, StatusMarkup, Detail
        self.dep_store = Gtk.ListStore(str, str, str)
        view = Gtk.TreeView(model=self.dep_store)
        view.set_headers_visible(True)
        for idx, title, use_markup, expand in (
            (0, "Component", False, False),
            (1, "Status", True, False),
            (2, "Details", False, True),
        ):
            r = Gtk.CellRendererText()
            if use_markup:
                col = Gtk.TreeViewColumn(title, r, markup=idx)
            else:
                col = Gtk.TreeViewColumn(title, r, text=idx)
            col.set_expand(expand)
            view.append_column(col)

        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(155)
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(view)
        vbox.pack_start(sw, True, True, 0)

        btn_row = Gtk.Box(spacing=8)
        self.btn_refresh_deps = Gtk.Button(label="Refresh Checks")
        self.btn_refresh_deps.connect("clicked", self.on_refresh_deps)
        btn_row.pack_start(self.btn_refresh_deps, False, False, 0)

        self.btn_start_webone = Gtk.Button(label="Start WebOne Service")
        self.btn_start_webone.connect("clicked", self.on_start_webone)
        btn_row.pack_start(self.btn_start_webone, False, False, 0)

        self.btn_start_proxy = Gtk.Button(label="Start Media Proxy (8081)")
        self.btn_start_proxy.connect("clicked", self.on_start_proxy_clicked)
        btn_row.pack_start(self.btn_start_proxy, False, False, 0)

        vbox.pack_start(btn_row, False, False, 0)
        parent.pack_start(frame, False, True, 0)

    def _build_discover_section(self, parent):
        frame = Gtk.Frame(label=" 2. Discover & Select Symbian Device ")
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        vbox.set_border_width(8)
        frame.add(vbox)

        top_row = Gtk.Box(spacing=10)
        top_row.pack_start(Gtk.Label(label="Interface:"), False, False, 0)

        self.rb_usb = Gtk.RadioButton.new_with_label_from_widget(None, "USB (PC Suite)")
        self.rb_usb.connect("toggled", self.on_iface_toggled, "usb")
        top_row.pack_start(self.rb_usb, False, False, 0)

        self.rb_bt = Gtk.RadioButton.new_with_label_from_widget(self.rb_usb, "Bluetooth")
        self.rb_bt.connect("toggled", self.on_iface_toggled, "bt")
        top_row.pack_start(self.rb_bt, False, False, 0)

        self.rb_wifi = Gtk.RadioButton.new_with_label_from_widget(self.rb_usb, "Wi-Fi (not tested)")
        self.rb_wifi.connect("toggled", self.on_iface_toggled, "wifi")
        top_row.pack_start(self.rb_wifi, False, False, 0)

        self.spinner = Gtk.Spinner()
        top_row.pack_end(self.spinner, False, False, 0)

        self.btn_discover = Gtk.Button(label="Discover Devices")
        self.btn_discover.get_style_context().add_class("suggested-action")
        self.btn_discover.connect("clicked", self.on_discover)
        top_row.pack_end(self.btn_discover, False, False, 0)

        vbox.pack_start(top_row, False, False, 0)

        # Target table: Spec, Interface, Model, Phone ID, State
        self.dev_store = Gtk.ListStore(str, str, str, str, str)
        self.dev_view = Gtk.TreeView(model=self.dev_store)
        for idx, title, expand in (
            (0, "Target Spec", False),
            (1, "Interface", False),
            (2, "Device / Model", False),
            (3, "Phone ID", False),
            (4, "State", True),
        ):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_expand(expand)
            self.dev_view.append_column(col)

        sel = self.dev_view.get_selection()
        sel.connect("changed", self.on_selection_changed)

        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(125)
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(self.dev_view)
        vbox.pack_start(sw, True, True, 0)

        # Manual spec override (useful for Wi-Fi IP or Bluetooth MAC without probe)
        manual_row = Gtk.Box(spacing=8)
        manual_row.pack_start(Gtk.Label(label="Selected / Manual Target:"), False, False, 0)
        self.entry_target = Gtk.Entry()
        self.entry_target.set_placeholder_text(
            "e.g. usb:/dev/ttyACM1, bt:00:1D:FD:..., or 192.168.1.50:47020 (Wi-Fi not tested)"
        )
        self.entry_target.connect("changed", lambda _w: self._update_action_buttons())
        manual_row.pack_start(self.entry_target, True, True, 0)
        vbox.pack_start(manual_row, False, False, 0)

        parent.pack_start(frame, True, True, 0)

    def _build_action_bar(self, parent):
        row = Gtk.Box(spacing=8)

        self.btn_connect = Gtk.Button(label="Connect & Start Reverse Tether")
        self.btn_connect.get_style_context().add_class("suggested-action")
        self.btn_connect.connect("clicked", self.on_connect_tether)
        row.pack_start(self.btn_connect, False, False, 0)

        self.btn_stop = Gtk.Button(label="Disconnect / Stop")
        self.btn_stop.set_sensitive(False)
        self.btn_stop.connect("clicked", self.on_stop_tether)
        row.pack_start(self.btn_stop, False, False, 0)

        self.btn_pair = Gtk.Button(label="Pair Device")
        self.btn_pair.connect("clicked", self.on_pair_device)
        row.pack_start(self.btn_pair, False, False, 0)

        self.btn_launch_app = Gtk.Button(label="Launch PyBrowser on Phone")
        self.btn_launch_app.connect("clicked", self.on_launch_pybrowser)
        row.pack_start(self.btn_launch_app, False, False, 0)

        self.btn_install_sis = Gtk.Button(label="Install SIS to E:")
        self.btn_install_sis.connect("clicked", self.on_install_sis)
        row.pack_start(self.btn_install_sis, False, False, 0)

        self.lbl_conn_state = Gtk.Label(label="Idle")
        row.pack_end(self.lbl_conn_state, False, False, 6)

        parent.pack_start(row, False, True, 0)
        self._update_action_buttons()

    def _build_log_section(self, parent):
        frame = Gtk.Frame(label=" 3. Connection & Proxy Log ")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(6)
        frame.add(box)

        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.modify_font(Pango.FontDescription("Monospace 9"))
        self.log_buf = self.log_view.get_buffer()

        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(130)
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(self.log_view)
        box.pack_start(sw, True, True, 0)

        parent.pack_start(frame, True, True, 0)

    # -- Logging & state helpers --------------------------------------------

    def log(self, text):
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {text.rstrip()}\n"
        GLib.idle_add(self._append_log_ui, line)

    def _append_log_ui(self, line):
        end_iter = self.log_buf.get_end_iter()
        self.log_buf.insert(end_iter, line)
        mark = self.log_buf.create_mark(None, self.log_buf.get_end_iter(), False)
        self.log_view.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        return False

    def _update_action_buttons(self):
        target = self.entry_target.get_text().strip()
        running = self.tunnel_proc is not None and self.tunnel_proc.poll() is None
        has_target = bool(target)
        self.btn_connect.set_sensitive(has_target and not running)
        self.btn_stop.set_sensitive(running or (self.owned_proxy_proc is not None and self.owned_proxy_proc.poll() is None))
        self.btn_pair.set_sensitive(has_target and not running)
        self.btn_launch_app.set_sensitive(has_target)
        self.btn_install_sis.set_sensitive(has_target and find_sis_package() is not None and not running)

    def _initial_scan(self):
        self.on_discover(None)
        return False

    # -- Dependency checks & services ---------------------------------------

    def on_refresh_deps(self, _widget):
        self.btn_refresh_deps.set_sensitive(False)

        def worker():
            rows = check_dependencies()
            GLib.idle_add(self._apply_dep_rows, rows)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_dep_rows(self, rows):
        self.dep_store.clear()
        for name, level, detail in rows:
            self.dep_store.append([name, STATUS_MARKUP.get(level, level), detail])
        self.btn_refresh_deps.set_sensitive(True)
        return False

    def on_start_webone(self, _widget):
        self.log("Attempting to start WebOne systemd service...")

        def worker():
            cmd = ["systemctl", "start", "webone"]
            if os.geteuid() != 0 and shutil.which("pkexec"):
                cmd = ["pkexec"] + cmd
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                if res.returncode == 0:
                    self.log("WebOne service started.")
                else:
                    msg = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    self.log(f"Could not start WebOne: {msg}")
            except Exception as exc:
                self.log(f"WebOne start failed: {exc}")
            GLib.idle_add(self.on_refresh_deps, None)

        threading.Thread(target=worker, daemon=True).start()

    def _ensure_media_proxy(self):
        if is_port_open("127.0.0.1", 8081):
            self.log("Media proxy already listening on 127.0.0.1:8081.")
            return True
        script = find_proxy_script()
        if not script:
            self.log("Error: symbian_proxy.py not found.")
            return False
        self.log(f"Starting symbian_proxy.py ({script}) on 127.0.0.1:8081...")
        proc = subprocess.Popen(
            [sys.executable, script],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        self.owned_proxy_proc = proc
        threading.Thread(target=self._pump_proc_logs, args=("proxy", proc), daemon=True).start()
        for _ in range(15):
            if proc.poll() is not None:
                self.log(f"symbian_proxy.py exited early with code {proc.returncode}.")
                return False
            if is_port_open("127.0.0.1", 8081, timeout=0.3):
                self.log("Media proxy listening on 127.0.0.1:8081.")
                return True
            time.sleep(0.2)
        self.log("Timed out waiting for 127.0.0.1:8081.")
        return False

    def on_start_proxy_clicked(self, _widget):
        def worker():
            self._ensure_media_proxy()
            GLib.idle_add(self.on_refresh_deps, None)
            GLib.idle_add(self._update_action_buttons)

        threading.Thread(target=worker, daemon=True).start()

    # -- Device discovery ---------------------------------------------------

    def on_iface_toggled(self, radio, iface):
        if radio.get_active():
            self.selected_iface = iface
            self.dev_store.clear()
            if iface == "wifi":
                self.log("Selected Wi-Fi interface (untested). Discovering or enter IP:47020 manually.")

    def on_discover(self, _widget):
        if self.discovering:
            return
        self.discovering = True
        iface = self.selected_iface
        self.btn_discover.set_sensitive(False)
        self.spinner.start()
        self.dev_store.clear()
        self.log(f"Scanning {iface.upper()} interface for SymbioLink devices...")

        def worker():
            try:
                rows = discover_for_interface(iface)
                GLib.idle_add(self._apply_discovered_rows, iface, rows, None)
            except Exception as exc:
                GLib.idle_add(self._apply_discovered_rows, iface, [], str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_discovered_rows(self, iface, rows, err):
        self.discovering = False
        self.spinner.stop()
        self.btn_discover.set_sensitive(True)
        if err:
            self.log(f"Discovery failed ({iface}): {err}")
            return False
        for row in rows:
            self.dev_store.append(list(row))
        if rows:
            self.log(f"Found {len(rows)} candidate(s) on {iface.upper()}.")
            # Auto-select first row
            self.dev_view.get_selection().select_path(Gtk.TreePath.new_first())
        else:
            if iface == "usb":
                self.log("No Nokia USB devices found. Plug cable in PC Suite mode & start SymbioLink.")
            elif iface == "bt":
                self.log("No Bluetooth devices known to BlueZ. Pair phone in system Bluetooth settings first.")
            else:
                self.log("No Wi-Fi SymbioLink broadcasts heard. Enter phone IP:47020 manually if known.")
        return False

    def on_selection_changed(self, selection):
        model, it = selection.get_selected()
        if it is not None:
            spec = model.get_value(it, 0)
            self.entry_target.set_text(spec)
        self._update_action_buttons()

    # -- Connect / reverse tether / phone actions ---------------------------

    def _pump_proc_logs(self, tag, proc):
        try:
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break
                self.log(f"[{tag}] {line.rstrip()}")
        except Exception:
            pass
        rc = proc.wait()
        self.log(f"[{tag}] exited (code {rc})")
        GLib.idle_add(self._on_child_exited)

    def _on_child_exited(self):
        running = self.tunnel_proc is not None and self.tunnel_proc.poll() is None
        if not running:
            self.lbl_conn_state.set_text("Disconnected")
        self._update_action_buttons()
        self.on_refresh_deps(None)
        return False

    def on_connect_tether(self, _widget):
        spec = self.entry_target.get_text().strip()
        symdb = find_symdb_cmd()
        if not spec or not symdb:
            self.log("Missing target spec or symdb executable.")
            return
        if self.selected_iface == "wifi":
            self.log("Note: Wi-Fi transport has not been field-tested yet; attempting connect anyway.")

        self.btn_connect.set_sensitive(False)
        self.lbl_conn_state.set_text(f"Connecting to {spec}...")

        def worker():
            webone_host, webone_port = _detect_webone_target()
            if not is_port_open(webone_host, webone_port):
                self.log(
                    f"Warning: WebOne is not listening on {webone_host}:{webone_port}. "
                    "Browsing will fail until WebOne is started."
                )

            if not self._ensure_media_proxy():
                GLib.idle_add(self._set_conn_status, "Proxy failed")
                return

            # Over USB, ensure full SymbioLink app (forward capability) is active.
            # Over Bluetooth/Wi-Fi, skip extra caps/daemon loops to avoid rapid RFCOMM reconnects.
            if spec.startswith(("usb", "usblib")):
                caps = subprocess.run([symdb, "-s", spec, "caps"], capture_output=True, text=True, timeout=15)
                caps_out = (caps.stdout or "") + (caps.stderr or "")
                if caps.returncode != 0 and "not paired" in caps_out.lower():
                    self.log(f"Device {spec} is not paired. Click 'Pair Device' first.")
                    GLib.idle_add(self._set_conn_status, "Pairing needed")
                    return

                if '"forward"' not in caps_out:
                    self.log("Ensuring full SymbioLink app is running on phone (daemon app)...")
                    subprocess.run([symdb, "-s", spec, "daemon", "app"], capture_output=True, text=True, timeout=20)
                    for _ in range(8):
                        time.sleep(2)
                        c2 = subprocess.run([symdb, "-s", spec, "caps"], capture_output=True, text=True, timeout=10)
                        if '"forward"' in (c2.stdout or ""):
                            break

            self.log(f"Starting reverse tunnel: phone 127.0.0.1:8080 -> PC 127.0.0.1:8081 ({spec})")
            proc = subprocess.Popen(
                [symdb, "-s", spec, "reverse", "tcp:8080", "tcp:127.0.0.1:8081", "-v"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            self.tunnel_proc = proc
            threading.Thread(target=self._pump_proc_logs, args=("tunnel", proc), daemon=True).start()
            GLib.idle_add(self._set_conn_status, f"Connected ({spec})")
            GLib.idle_add(self.on_refresh_deps, None)

        threading.Thread(target=worker, daemon=True).start()

    def _set_conn_status(self, text):
        self.lbl_conn_state.set_text(text)
        self._update_action_buttons()
        return False

    def _terminate_proc(self, proc, name):
        if proc is not None and proc.poll() is None:
            self.log(f"Stopping {name} (PID {proc.pid})...")
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()

    def on_stop_tether(self, _widget):
        self._terminate_proc(self.tunnel_proc, "reverse tunnel")
        self.tunnel_proc = None
        self._terminate_proc(self.owned_proxy_proc, "media proxy")
        self.owned_proxy_proc = None
        self.lbl_conn_state.set_text("Stopped")
        self._update_action_buttons()
        self.on_refresh_deps(None)

    def _run_symdb_oneshot(self, label, args):
        symdb = find_symdb_cmd()
        if not symdb:
            self.log("symdb executable not found.")
            return

        def worker():
            self.log(f"Running: symdb {' '.join(args)}")
            try:
                res = subprocess.run([symdb] + args, capture_output=True, text=True, timeout=120)
                out = ((res.stdout or "") + (res.stderr or "")).strip()
                self.log(f"{label} (exit {res.returncode}): {out or 'ok'}")
            except Exception as exc:
                self.log(f"{label} failed: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def on_pair_device(self, _widget):
        spec = self.entry_target.get_text().strip()
        if not spec:
            return
        if spec.startswith(("usb", "usblib")):
            self._run_symdb_oneshot("Pair", ["-s", spec, "pair"])
            return

        symdb = find_symdb_cmd()
        if not symdb:
            self.log("symdb executable not found.")
            return

        def worker():
            self.log(f"Starting pairing with {spec}...")
            proc = subprocess.Popen(
                [symdb, "-s", spec, "pair"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            prompted = False
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                msg = line.rstrip()
                self.log(f"[pair] {msg}")
                if not prompted and ("6-digit code" in msg.lower() or "type the" in msg.lower()):
                    prompted = True
                    ev = threading.Event()
                    box_holder = [None]

                    def _ask_pin():
                        dlg = Gtk.MessageDialog(
                            transient_for=self,
                            flags=0,
                            message_type=Gtk.MessageType.QUESTION,
                            buttons=Gtk.ButtonsType.OK_CANCEL,
                            text="SymbioLink Pairing Code",
                        )
                        dlg.format_secondary_text(
                            "Enter the 6-digit pairing code shown on your Nokia phone:"
                        )
                        entry = Gtk.Entry()
                        entry.set_activates_default(True)
                        dlg.set_default_response(Gtk.ResponseType.OK)
                        dlg.get_content_area().pack_end(entry, False, False, 6)
                        dlg.show_all()
                        resp = dlg.run()
                        box_holder[0] = entry.get_text().strip() if resp == Gtk.ResponseType.OK else ""
                        dlg.destroy()
                        ev.set()
                        return False

                    GLib.idle_add(_ask_pin)
                    ev.wait(125)
                    pin = box_holder[0] or ""
                    try:
                        proc.stdin.write(pin + "\n")
                        proc.stdin.flush()
                    except OSError:
                        pass
            rc = proc.wait()
            self.log(f"Pair exited (code {rc})")

        threading.Thread(target=worker, daemon=True).start()

    def on_launch_pybrowser(self, _widget):
        spec = self.entry_target.get_text().strip()
        if spec:
            self._run_symdb_oneshot("Launch PyBrowser", ["-s", spec, "shell", "start", "PyBrowser"])

    def on_install_sis(self, _widget):
        spec = self.entry_target.get_text().strip()
        sis = find_sis_package()
        if spec and sis:
            self._run_symdb_oneshot("Install SIS", ["-s", spec, "install", "--drive", "E", sis])

    def _on_destroy(self, _widget):
        self._terminate_proc(self.tunnel_proc, "reverse tunnel")
        self._terminate_proc(self.owned_proxy_proc, "media proxy")
        Gtk.main_quit()


def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    win = PyBrowserGuiWindow()
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
