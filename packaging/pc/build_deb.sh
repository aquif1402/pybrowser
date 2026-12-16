#!/usr/bin/env bash
# Build single Debian package: dist/pybrowser-tether_1.0.0_all.deb
# Explicitly excludes gamepad_bridge.py / gamepad_mgr.py.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
PKG_NAME="pybrowser-tether"
PKG_VER="1.0.0"
PKG_ARCH="all"
OUT_DIR="$REPO_ROOT/dist"
OUT_DEB="$OUT_DIR/${PKG_NAME}_${PKG_VER}_${PKG_ARCH}.deb"

# Locate symbiolink site-packages (from pipx venv or python3 import)
SYMBIOLINK_DIR="${SYMBIOLINK_DIR:-}"
if [ -z "$SYMBIOLINK_DIR" ]; then
    for cand in \
        "/home/aqif/.local/share/pipx/venvs/symbiolink/lib/python3.12/site-packages/symbiolink" \
        "$HOME/.local/share/pipx/venvs/symbiolink/lib/python3.12/site-packages/symbiolink" \
        "/usr/share/pybrowser/symbiolink"; do
        if [ -d "$cand" ]; then
            SYMBIOLINK_DIR="$cand"
            break
        fi
    done
fi
if [ -z "$SYMBIOLINK_DIR" ]; then
    SYMBIOLINK_DIR="$(python3 -c 'import symbiolink, os; print(os.path.dirname(symbiolink.__file__))' 2>/dev/null || true)"
fi
if [ -z "$SYMBIOLINK_DIR" ] || [ ! -d "$SYMBIOLINK_DIR" ]; then
    echo "Error: Could not locate symbiolink package directory. Set SYMBIOLINK_DIR=/path/to/symbiolink." >&2
    exit 1
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p \
    "$STAGE/DEBIAN" \
    "$STAGE/usr/share/pybrowser/symbiolink/data" \
    "$STAGE/usr/share/pybrowser/phone" \
    "$STAGE/usr/share/applications" \
    "$STAGE/usr/bin" \
    "$STAGE/lib/udev/rules.d" \
    "$STAGE/lib/systemd/system"

# Core PyBrowser reverse-tether scripts (explicitly excluding gamepad_bridge.py / gamepad_mgr.py)
install -m 0644 "$REPO_ROOT/symbian_proxy.py" "$STAGE/usr/share/pybrowser/symbian_proxy.py"
install -m 0644 "$REPO_ROOT/pybrowser.py" "$STAGE/usr/share/pybrowser/pybrowser.py"
install -m 0755 "$REPO_ROOT/pybrowser_gui.py" "$STAGE/usr/share/pybrowser/pybrowser_gui.py"
install -m 0755 "$REPO_ROOT/reverse_tether.sh" "$STAGE/usr/share/pybrowser/reverse_tether.sh"

# Phone SIS artifacts (build if not already present and python3 build_sis succeeds)
if [ ! -f "$OUT_DIR/PyBrowser_Mega.sis" ] || [ ! -f "$OUT_DIR/PyBrowser.sis" ]; then
    if [ -f "$REPO_ROOT/packaging/phone/build_sis.py" ]; then
        python3 "$REPO_ROOT/packaging/phone/build_sis.py" --out-dir "$OUT_DIR" || true
    fi
fi
for sis in PyBrowser.sis PyBrowser_Mega.sis; do
    if [ -f "$OUT_DIR/$sis" ]; then
        install -m 0644 "$OUT_DIR/$sis" "$STAGE/usr/share/pybrowser/phone/$sis"
    fi
done

# Vendor CLI modules of symbiolink (exclude PyQt GUI mirror.py / symcast.py and caches)
for mod in __init__.py auth.py cli.py device.py events.py featurecli.py framebuf.py linkcli.py proto.py targets.py transport.py tunnel.py; do
    if [ -f "$SYMBIOLINK_DIR/$mod" ]; then
        install -m 0644 "$SYMBIOLINK_DIR/$mod" "$STAGE/usr/share/pybrowser/symbiolink/$mod"
    fi
done
if [ -d "$SYMBIOLINK_DIR/data" ]; then
    for df in "$SYMBIOLINK_DIR/data"/*; do
        [ -f "$df" ] && install -m 0644 "$df" "$STAGE/usr/share/pybrowser/symbiolink/data/$(basename "$df")"
    done
fi

# udev & systemd unit
if [ -f "$SYMBIOLINK_DIR/data/70-symbiolink.rules" ]; then
    install -m 0644 "$SYMBIOLINK_DIR/data/70-symbiolink.rules" "$STAGE/lib/udev/rules.d/70-symbiolink.rules"
fi
install -m 0644 "$SCRIPT_DIR/pybrowser-proxy.service" "$STAGE/lib/systemd/system/pybrowser-proxy.service"

# Executables in /usr/bin
cat > "$STAGE/usr/bin/pybrowser-proxy" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/share/pybrowser/symbian_proxy.py "$@"
EOF
chmod 0755 "$STAGE/usr/bin/pybrowser-proxy"

cat > "$STAGE/usr/bin/pybrowser-tether" <<'EOF'
#!/usr/bin/env bash
exec /usr/share/pybrowser/reverse_tether.sh "$@"
EOF
chmod 0755 "$STAGE/usr/bin/pybrowser-tether"

cat > "$STAGE/usr/bin/pybrowser-gui" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/share/pybrowser/pybrowser_gui.py "$@"
EOF
chmod 0755 "$STAGE/usr/bin/pybrowser-gui"

cat > "$STAGE/usr/share/applications/pybrowser-tether.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=PyBrowser Reverse Tether
Comment=Check dependencies, discover Nokia S60 phone, and connect reverse tether
Exec=/usr/bin/pybrowser-gui
Icon=network-wired
Terminal=false
Categories=Network;Utility;
EOF
chmod 0644 "$STAGE/usr/share/applications/pybrowser-tether.desktop"

cat > "$STAGE/usr/bin/symdb" <<'EOF'
#!/usr/bin/env python3
import os
import sys

PKG_PARENT = "/usr/share/pybrowser"
if PKG_PARENT not in sys.path:
    sys.path.insert(0, PKG_PARENT)

from symbiolink.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
EOF
chmod 0755 "$STAGE/usr/bin/symdb"

# Safety check: ensure excluded gamepad modules are not inside package
if find "$STAGE" -name 'gamepad_*' | grep -q .; then
    echo "Error: Excluded gamepad_* file found in Debian staging directory!" >&2
    exit 1
fi

# Fix Debian directory permissions (mktemp defaults STAGE to 0700)
chmod 0755 "$STAGE"
find "$STAGE/usr" "$STAGE/lib" -type d -exec chmod 0755 {} +

INSTALLED_KB="$(du -sk "$STAGE/usr" "$STAGE/lib" | awk '{sum+=$1} END{print sum}')"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $PKG_VER
Section: net
Priority: optional
Architecture: $PKG_ARCH
Maintainer: PyBrowser Contributors <noreply@example.com>
Depends: python3 (>= 3.10), python3-serial, python3-gi, gir1.2-gtk-3.0, ffmpeg
Recommends: webone
Installed-Size: $INSTALLED_KB
Description: PyBrowser Reverse Tether & Proxy Suite for Symbian S60
 Single-package PC companion for Nokia 5233 / Symbian S60 reverse tethering.
 Installs the symbian_proxy media wrapper, symdb (SymbioLink CLI),
 pybrowser-tether launcher, udev USB rules, systemd proxy service, and
 phone-side PyBrowser / PyBrowser_Mega SIS packages.
EOF

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules >/dev/null 2>&1 || true
    udevadm trigger >/dev/null 2>&1 || true
fi
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl enable --now pybrowser-proxy.service >/dev/null 2>&1 || true
fi
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postinst"

cat > "$STAGE/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "remove" ] || [ "$1" = "purge" ]; then
    if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
        systemctl disable --now pybrowser-proxy.service >/dev/null 2>&1 || true
    fi
fi
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/prerm"

mkdir -p "$OUT_DIR"
dpkg-deb --build --root-owner-group "$STAGE" "$OUT_DEB"
echo "Built $OUT_DEB ($(stat -c%s "$OUT_DEB") bytes)"
