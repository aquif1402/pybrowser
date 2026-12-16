#!/usr/bin/env bash
# One-command PC installer for PyBrowser Reverse Tether + WebOne on Ubuntu/Debian.
# Usage: sudo ./packaging/pc/install-pc.sh [--webone-deb /path/to/webone.deb]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DIST_DIR="$REPO_ROOT/dist"
TETHER_DEB="$DIST_DIR/pybrowser-tether_1.0.0_all.deb"
WEBONE_DEB=""

while [ $# -gt 0 ]; do
    case "$1" in
        --webone-deb)
            WEBONE_DEB="${2:-}"
            shift 2
            ;;
        -h|--help)
            sed -n '2,3p' "$0"
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 2
            ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run with sudo: sudo $0 $*" >&2
    exit 1
fi

TARGET_USER="${SUDO_USER:-$USER}"

# 1. Build pybrowser-tether .deb if missing
if [ ! -f "$TETHER_DEB" ]; then
    bash "$SCRIPT_DIR/build_deb.sh"
fi

# 2. Check / install WebOne
if ! dpkg -s webone >/dev/null 2>&1; then
    if [ -z "$WEBONE_DEB" ]; then
        for cand in "$HOME/Downloads"/webone*.deb "/home/$TARGET_USER/Downloads"/webone*.deb; do
            if [ -f "$cand" ]; then
                WEBONE_DEB="$cand"
                break
            fi
        done
    fi
    if [ -n "$WEBONE_DEB" ] && [ -f "$WEBONE_DEB" ]; then
        echo "Installing WebOne from $WEBONE_DEB..."
        apt-get update -qq || true
        apt-get install -y "$WEBONE_DEB"
    else
        echo "Warning: WebOne is not installed and no webone*.deb was found." >&2
        echo "Download webone_*.linux-amd64.deb and install it, or pass --webone-deb <path>." >&2
    fi
else
    echo "WebOne is already installed."
fi

# 3. Install pybrowser-tether .deb
echo "Installing $TETHER_DEB..."
apt-get update -qq || true
apt-get install -y "$TETHER_DEB"

# 4. Ensure user belongs to dialout for USB CDC ACM (/dev/ttyACM*)
if [ -n "$TARGET_USER" ] && [ "$TARGET_USER" != "root" ]; then
    if ! id -nG "$TARGET_USER" | tr ' ' '\n' | grep -qx dialout; then
        usermod -aG dialout "$TARGET_USER"
        echo "Added $TARGET_USER to dialout group (re-login or run 'newgrp dialout' to apply)."
    fi
fi

# 5. Start services if systemd is active
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    dpkg -s webone >/dev/null 2>&1 && systemctl enable --now webone.service || true
    systemctl enable --now pybrowser-proxy.service || true
fi

echo ""
echo "=== PC Installation Complete ==="
echo "Next steps:"
echo "  1. Plug your Nokia 5233 over USB in 'PC Suite' mode."
echo "  2. On a fresh phone, copy & install ONE file once:"
echo "       /usr/share/pybrowser/phone/PyBrowser_Mega.sis"
echo "     (Or if SymbioLink is already running: pybrowser-tether --install-phone E)"
echo "  3. Start reverse tethering anytime with:"
echo "       pybrowser-tether"
