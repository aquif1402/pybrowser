#!/usr/bin/env bash
# Reverse Tether Launcher for Nokia 5233 (SymbioLink -> symbian_proxy -> WebOne)
# Usage:
#   reverse_tether.sh                    # Auto-detect USB phone & run in foreground (Ctrl+C stops)
#   reverse_tether.sh --bg               # Run in background
#   reverse_tether.sh -s bt:<BT_MAC>     # Specify Bluetooth / USB / Wi-Fi target
#   reverse_tether.sh --install-phone E  # Install PyBrowser_Mega.sis to phone drive (C or E)
#   reverse_tether.sh --status           # Show proxy & tunnel status
#   reverse_tether.sh --stop             # Stop background tunnel & helper proxy

set -u

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
SYMDB="${SYMDB:-$(command -v symdb 2>/dev/null || echo "$HOME/.local/bin/symdb")}"
if [ -z "${PROXY_SCRIPT:-}" ]; then
    if [ -f "$SCRIPT_DIR/symbian_proxy.py" ]; then
        PROXY_SCRIPT="$SCRIPT_DIR/symbian_proxy.py"
    elif [ -f "/usr/share/pybrowser/symbian_proxy.py" ]; then
        PROXY_SCRIPT="/usr/share/pybrowser/symbian_proxy.py"
    else
        PROXY_SCRIPT="$HOME/Downloads/symbian_proxy.py"
    fi
fi
if [ -z "${WEBONE_HOST:-}" ] && [ -f /etc/webone.conf ]; then
    WEBONE_HOST=$(awk -F= '/^[[:space:]]*[Ii][Pp][[:space:]]*=/{gsub(/[[:space:]\r]/,"",$2); if($2!="0.0.0.0" && $2!="::" && $2!="*") print $2; exit}' /etc/webone.conf 2>/dev/null || true)
fi
if [ -z "${WEBONE_PORT:-}" ] && [ -f /etc/webone.conf ]; then
    WEBONE_PORT=$(awk -F= '/^[[:space:]]*[Pp][Oo][Rr][Tt][[:space:]]*=/{gsub(/[[:space:]\r]/,"",$2); if($2 ~ /^[0-9]+$/) print $2; exit}' /etc/webone.conf 2>/dev/null || true)
fi
WEBONE_HOST="${WEBONE_HOST:-127.0.0.1}"
WEBONE_PORT="${WEBONE_PORT:-8080}"
PROXY_PORT="${PROXY_PORT:-8081}"
PHONE_PORT="${PHONE_PORT:-8080}"

STATE_DIR="$HOME/.cache/symbiolink_tether"
TUNNEL_PID_FILE="$STATE_DIR/tunnel.pid"
PROXY_PID_FILE="$STATE_DIR/proxy.pid"
TUNNEL_LOG="$STATE_DIR/tunnel.log"
PROXY_LOG="$STATE_DIR/proxy.log"

SERIAL=""
RUN_BG=0
ACTION="start"
INSTALL_DRIVE="E"

while [ $# -gt 0 ]; do
    case "$1" in
        -s|--serial)
            SERIAL="${2:-}"
            shift 2
            ;;
        --bg)
            RUN_BG=1
            shift
            ;;
        --install-phone)
            ACTION="install_phone"
            if [ $# -ge 2 ] && printf '%s' "$2" | grep -qiE '^[ce]$'; then
                INSTALL_DRIVE="$(printf '%s' "$2" | tr 'ce' 'CE')"
                shift 2
            else
                shift
            fi
            ;;
        --stop)
            ACTION="stop"
            shift
            ;;
        --status)
            ACTION="status"
            shift
            ;;
        -h|--help)
            sed -n '2,9p' "$0"
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 2
            ;;
    esac
done

mkdir -p "$STATE_DIR"

port_open() {
    python3 -c "import socket,sys; s=socket.socket(); s.settimeout(1.0); sys.exit(0 if s.connect_ex((sys.argv[1], int(sys.argv[2])))==0 else 1)" "$1" "$2" 2>/dev/null
}

pid_alive() {
    [ -f "$1" ] || return 1
    local pid
    pid=$(cat "$1" 2>/dev/null || true)
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

stop_services() {
    local stopped=0
    if pid_alive "$TUNNEL_PID_FILE"; then
        local tpid
        tpid=$(cat "$TUNNEL_PID_FILE")
        kill "$tpid" 2>/dev/null || true
        echo "Stopped background tunnel (PID $tpid)."
        stopped=1
    fi
    rm -f "$TUNNEL_PID_FILE"
    if pid_alive "$PROXY_PID_FILE"; then
        local ppid
        ppid=$(cat "$PROXY_PID_FILE")
        kill "$ppid" 2>/dev/null || true
        echo "Stopped symbian_proxy (PID $ppid)."
        stopped=1
    fi
    rm -f "$PROXY_PID_FILE"
    [ "$stopped" -eq 0 ] && echo "No background reverse_tether processes found."
}

show_status() {
    echo "=== Reverse Tether Status ==="
    if port_open "$WEBONE_HOST" "$WEBONE_PORT"; then
        echo "WebOne ($WEBONE_HOST:$WEBONE_PORT): UP"
    else
        echo "WebOne ($WEBONE_HOST:$WEBONE_PORT): DOWN"
    fi
    if port_open "127.0.0.1" "$PROXY_PORT"; then
        echo "symbian_proxy (127.0.0.1:$PROXY_PORT): UP"
    else
        echo "symbian_proxy (127.0.0.1:$PROXY_PORT): DOWN"
    fi
    if pid_alive "$TUNNEL_PID_FILE"; then
        echo "Background tunnel: RUNNING (PID $(cat "$TUNNEL_PID_FILE"))"
        tail -n 3 "$TUNNEL_LOG" 2>/dev/null || true
    elif pgrep -f "symdb.*reverse.*tcp:$PHONE_PORT" >/dev/null 2>&1; then
        echo "Reverse tunnel process: RUNNING ($(pgrep -f "symdb.*reverse.*tcp:$PHONE_PORT" | tr '\n' ' '))"
    else
        echo "Reverse tunnel: NOT RUNNING (in this script's pidfile/pgrep)"
    fi
}

if [ "$ACTION" = "stop" ]; then
    stop_services
    exit 0
fi

if [ "$ACTION" = "status" ]; then
    show_status
    exit 0
fi

if [ "$ACTION" = "install_phone" ]; then
    [ -x "$SYMDB" ] || { echo "Error: symdb not found at $SYMDB" >&2; exit 1; }
    SIS_FILE=""
    for cand in \
        "$SCRIPT_DIR/dist/PyBrowser_Mega.sis" \
        "$SCRIPT_DIR/dist/PyBrowser.sis" \
        "/usr/share/pybrowser/phone/PyBrowser_Mega.sis" \
        "/usr/share/pybrowser/phone/PyBrowser.sis"; do
        if [ -f "$cand" ]; then
            SIS_FILE="$cand"
            break
        fi
    done
    [ -n "$SIS_FILE" ] || { echo "Error: No PyBrowser SIS package found." >&2; exit 1; }
    echo "Installing $SIS_FILE to drive $INSTALL_DRIVE:..."
    if [ -n "$SERIAL" ]; then
        exec "$SYMDB" -s "$SERIAL" install --drive "$INSTALL_DRIVE" "$SIS_FILE"
    else
        exec "$SYMDB" install --drive "$INSTALL_DRIVE" "$SIS_FILE"
    fi
fi

if [ ! -x "$SYMDB" ]; then
    echo "Error: symdb not found at $SYMDB" >&2
    exit 1
fi
if [ ! -f "$PROXY_SCRIPT" ]; then
    echo "Error: proxy script not found at $PROXY_SCRIPT" >&2
    exit 1
fi

# 1. Ensure WebOne is running
if ! port_open "$WEBONE_HOST" "$WEBONE_PORT"; then
    echo "WebOne ($WEBONE_HOST:$WEBONE_PORT) not listening; trying systemctl start webone..."
    if command -v systemctl >/dev/null 2>&1; then
        sudo systemctl start webone || true
        sleep 1
    fi
    if ! port_open "$WEBONE_HOST" "$WEBONE_PORT"; then
        echo "Warning: WebOne still unreachable at $WEBONE_HOST:$WEBONE_PORT" >&2
    fi
fi

# 2. Ensure symbian_proxy.py is running on 127.0.0.1:8081
STARTED_PROXY_PID=""
if ! port_open "127.0.0.1" "$PROXY_PORT"; then
    echo "Starting symbian_proxy.py on 127.0.0.1:$PROXY_PORT..."
    nohup python3 "$PROXY_SCRIPT" >"$PROXY_LOG" 2>&1 &
    STARTED_PROXY_PID=$!
    echo "$STARTED_PROXY_PID" > "$PROXY_PID_FILE"
    sleep 1
    if ! port_open "127.0.0.1" "$PROXY_PORT"; then
        echo "Error: symbian_proxy.py failed to listen on 127.0.0.1:$PROXY_PORT" >&2
        cat "$PROXY_LOG" >&2 || true
        exit 1
    fi
fi

# 3. Pick phone target (default USB if present, else Bluetooth/Wi-Fi)
if [ -z "$SERIAL" ]; then
    DEV_LINE=$("$SYMDB" devices 2>/dev/null | awk '/^\s*usb:/ {print $1; exit}' || true)
    if [ -n "$DEV_LINE" ]; then
        SERIAL="$DEV_LINE"
    else
        DEV_LINE=$("$SYMDB" devices 2>/dev/null | awk 'NR>1 && $1 !~ /^no$/ {print $1; exit}' || true)
        if [ -z "$DEV_LINE" ]; then
            DEV_LINE=$("$SYMDB" devices --bt 2>/dev/null | awk '/^\s*bt:/ && !/no SymbioLink/ {print $1; exit}' || true)
        fi
        SERIAL="$DEV_LINE"
    fi
fi

if [ -z "$SERIAL" ]; then
    echo "No SymbioLink phone detected. Plug USB (PC Suite mode) or enable Bluetooth in SymbioLink." >&2
    exit 1
fi
echo "Target phone: $SERIAL"

# 4. Over USB, ensure full SymbioLink app (not just boot symbiolinkd daemon) is active.
#    Over Bluetooth/Wi-Fi, skip extra caps/daemon probes so RFCOMM doesn't cycle connect/disconnect.
case "$SERIAL" in
    usb|usb:*|usblib|usblib:*)
        CAPS_OUT=$("$SYMDB" -s "$SERIAL" caps 2>&1 || true)
        if printf '%s' "$CAPS_OUT" | grep -qi "not paired"; then
            echo "$CAPS_OUT" >&2
            echo "Run: $SYMDB -s \"$SERIAL\" pair" >&2
            exit 1
        fi
        if ! printf '%s' "$CAPS_OUT" | grep -q '"forward"'; then
            echo "Boot daemon only detected; starting full SymbioLink app on phone..."
            "$SYMDB" -s "$SERIAL" daemon app || true
            echo "Waiting for SymbioLink app to initialize..."
            for _i in 1 2 3 4 5 6 7 8; do
                sleep 2
                CAPS_OUT=$("$SYMDB" -s "$SERIAL" caps 2>&1 || true)
                if printf '%s' "$CAPS_OUT" | grep -q '"forward"'; then
                    break
                fi
            done
        fi
        ;;
esac

cleanup_fg() {
    if [ -n "$STARTED_PROXY_PID" ] && kill -0 "$STARTED_PROXY_PID" 2>/dev/null; then
        kill "$STARTED_PROXY_PID" 2>/dev/null || true
        rm -f "$PROXY_PID_FILE"
    fi
}

# Stop any prior background tunnel managed by this script
if pid_alive "$TUNNEL_PID_FILE"; then
    kill "$(cat "$TUNNEL_PID_FILE")" 2>/dev/null || true
    rm -f "$TUNNEL_PID_FILE"
    sleep 0.5
fi

if [ "$RUN_BG" -eq 1 ]; then
    nohup "$SYMDB" -s "$SERIAL" reverse "tcp:$PHONE_PORT" "tcp:127.0.0.1:$PROXY_PORT" -v >"$TUNNEL_LOG" 2>&1 &
    TPID=$!
    echo "$TPID" > "$TUNNEL_PID_FILE"
    sleep 2
    if kill -0 "$TPID" 2>/dev/null; then
        echo "Reverse tether running in background (PID $TPID)."
        echo "Phone 127.0.0.1:$PHONE_PORT -> PC 127.0.0.1:$PROXY_PORT -> WebOne $WEBONE_HOST:$WEBONE_PORT"
        echo "Check status: $0 --status | Stop: $0 --stop"
        exit 0
    else
        echo "Failed to keep tunnel running. Log:" >&2
        cat "$TUNNEL_LOG" >&2 || true
        rm -f "$TUNNEL_PID_FILE"
        exit 1
    fi
fi

trap cleanup_fg EXIT INT TERM
echo "Starting reverse tether: phone 127.0.0.1:$PHONE_PORT -> PC 127.0.0.1:$PROXY_PORT -> WebOne $WEBONE_HOST:$WEBONE_PORT"
echo "Press Ctrl+C to stop."
"$SYMDB" -s "$SERIAL" reverse "tcp:$PHONE_PORT" "tcp:127.0.0.1:$PROXY_PORT" -v
