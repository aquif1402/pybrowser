#!/usr/bin/env python3
"""Lightweight proxy wrapper in front of WebOne for Nokia 5233 (PyBrowser).

Listens on 127.0.0.1:8081 (forwarded from phone 127.0.0.1:8080 via symdb reverse).
- Normal HTTP/HTTPS proxy requests are forwarded verbatim to WebOne (192.168.2.5:8080).
- Requests to /__nokia_media?url=...&fmt=mp4|mp3&dur=...&start=... transcode the
  upstream video/audio via ffmpeg into Nokia 5233-compatible MPEG-4 SP + AAC (.mp4)
  or MP3 (.mp3) with Content-Length and +faststart so RealPlayer plays smoothly.
"""

import hashlib
import os
import re
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.parse

def _detect_webone_target():
    host = os.environ.get("WEBONE_HOST", "").strip()
    port = os.environ.get("WEBONE_PORT", "").strip()
    if not host or not port:
        try:
            with open("/etc/webone.conf", "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    s = line.strip()
                    if not host and s.lower().startswith("ip="):
                        v = s.split("=", 1)[1].strip()
                        if v and v not in ("0.0.0.0", "::", "*"):
                            host = v
                    elif not port and s.lower().startswith("port="):
                        v = s.split("=", 1)[1].strip()
                        if v.isdigit():
                            port = v
        except OSError:
            pass
    return host or "127.0.0.1", int(port or "8080")


LISTEN_HOST = os.environ.get("SYMBIAN_PROXY_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("SYMBIAN_PROXY_PORT", "8081"))
WEBONE_HOST, WEBONE_PORT = _detect_webone_target()
FFMPEG_TIMEOUT = 180
CACHE_TTL_S = 1800
_CACHE_LOCK = threading.Lock()


def _parse_time_arg(val):
    val = (val or "0").strip()
    if not val:
        return 0
    if ":" in val:
        parts = val.split(":")
        try:
            if len(parts) == 2:
                return max(0, int(parts[0]) * 60 + int(parts[1]))
            if len(parts) == 3:
                return max(0, int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
        except ValueError:
            return 0
    try:
        return max(0, int(float(val)))
    except ValueError:
        return 0


def _read_http_head(conn):
    buf = b""
    while len(buf) < 65536:
        sep = buf.find(b"\r\n\r\n")
        sep_len = 4
        if sep < 0:
            sep = buf.find(b"\n\n")
            sep_len = 2
        if sep >= 0:
            return buf[:sep], buf[sep + sep_len:]
        blk = conn.recv(4096)
        if not blk:
            break
        buf += blk
    return buf, b""


def _cleanup_cache():
    now = time.time()
    tdir = tempfile.gettempdir()
    try:
        for fn in os.listdir(tdir):
            if fn.startswith("symbian_cache_"):
                fp = os.path.join(tdir, fn)
                try:
                    if now - os.path.getmtime(fp) > CACHE_TTL_S:
                        os.remove(fp)
                except Exception:
                    pass
    except Exception:
        pass


def _parse_range_header(head_raw):
    m = re.search(rb"^Range:\s*bytes=(\d+)-(\d*)", head_raw, re.IGNORECASE | re.MULTILINE)
    if m:
        try:
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else None
            return start, end
        except ValueError:
            return None, None
    return None, None


def _handle_nokia_media(conn, req_target, head_raw=b""):
    qpos = req_target.find("?")
    qs = req_target[qpos + 1:] if qpos >= 0 else ""
    params = urllib.parse.parse_qs(qs, keep_blank_values=True)
    raw_url = (params.get("url") or [""])[0].strip()
    fmt = (params.get("fmt") or ["mp4"])[0].strip().lower()
    if fmt not in ("mp4", "mp3"):
        fmt = "mp4"
    dur = _parse_time_arg((params.get("dur") or ["180"])[0])
    start = _parse_time_arg((params.get("start") or ["0"])[0])
    name_hint = (params.get("name") or ["video"])[0].strip()
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name_hint).strip("._") or "video"
    safe_name = safe_name[:40]

    if not (raw_url.startswith("http://") or raw_url.startswith("https://")):
        msg = b"Invalid media URL"
        conn.sendall(
            b"HTTP/1.0 400 Bad Request\r\nContent-Type: text/plain\r\n"
            + ("Content-Length: %d\r\nConnection: close\r\n\r\n" % len(msg)).encode()
            + msg
        )
        return

    ctype = "audio/mpeg" if fmt == "mp3" else "video/mp4"
    key = hashlib.md5(f"{raw_url}|{fmt}|{dur}|{start}".encode("utf-8")).hexdigest()[:16]
    cache_path = os.path.join(tempfile.gettempdir(), f"symbian_cache_{key}.{fmt}")

    try:
        with _CACHE_LOCK:
            _cleanup_cache()
            need_build = not (os.path.exists(cache_path) and os.path.getsize(cache_path) > 0)
            if need_build:
                tmp_path = os.path.join(tempfile.gettempdir(), f"symbian_tmp_{key}.{fmt}")
                cmd = ["ffmpeg", "-y", "-nostdin", "-loglevel", "error"]
                if start > 0:
                    cmd.extend(["-ss", str(start)])
                cmd.extend(["-i", raw_url])
                if dur > 0:
                    cmd.extend(["-t", str(dur)])
                if fmt == "mp3":
                    cmd.extend(["-vn", "-c:a", "libmp3lame", "-b:a", "64k", "-ar", "22050", "-ac", "1", tmp_path])
                else:
                    cmd.extend([
                        "-vf", "scale=320:-2",
                        "-c:v", "mpeg4", "-b:v", "160k", "-profile:v", "0",
                        "-c:a", "aac", "-ar", "22050", "-ac", "1", "-b:a", "32k",
                        "-movflags", "+faststart",
                        tmp_path,
                    ])

                proc = subprocess.run(cmd, capture_output=True, timeout=FFMPEG_TIMEOUT)
                if proc.returncode != 0 or not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
                    try:
                        if os.path.exists(tmp_path):
                            os.remove(tmp_path)
                    except Exception:
                        pass
                    err = proc.stderr or b"ffmpeg transcode failed"
                    conn.sendall(
                        b"HTTP/1.0 502 Bad Gateway\r\nContent-Type: text/plain\r\n"
                        + ("Content-Length: %d\r\nConnection: close\r\n\r\n" % len(err)).encode()
                        + err
                    )
                    return
                os.replace(tmp_path, cache_path)
            else:
                os.utime(cache_path, None)

        size = os.path.getsize(cache_path)
        fname = "%s.%s" % (safe_name, fmt)
        r_start, r_end = _parse_range_header(head_raw)
        if r_start is not None and 0 <= r_start < size:
            actual_end = size - 1 if r_end is None else min(size - 1, max(r_start, r_end))
            rem = (actual_end - r_start) + 1
            hdr = (
                "HTTP/1.0 206 Partial Content\r\n"
                "Content-Type: %s\r\n"
                "Accept-Ranges: bytes\r\n"
                "Content-Range: bytes %d-%d/%d\r\n"
                "Content-Length: %d\r\n"
                "Content-Disposition: attachment; filename=\"%s\"\r\n"
                "Connection: close\r\n\r\n"
                % (ctype, r_start, actual_end, size, rem, fname)
            ).encode("ascii")
            offset = r_start
        else:
            rem = size
            hdr = (
                "HTTP/1.0 200 OK\r\n"
                "Content-Type: %s\r\n"
                "Accept-Ranges: bytes\r\n"
                "Content-Length: %d\r\n"
                "Content-Disposition: attachment; filename=\"%s\"\r\n"
                "Connection: close\r\n\r\n"
                % (ctype, size, fname)
            ).encode("ascii")
            offset = 0

        conn.sendall(hdr)
        left = rem
        with open(cache_path, "rb") as fh:
            if offset:
                fh.seek(offset)
            while left > 0:
                blk = fh.read(min(32768, left))
                if not blk:
                    break
                conn.sendall(blk)
                left -= len(blk)
    except Exception as exc:
        err = str(exc).encode("utf-8", "replace")
        try:
            conn.sendall(
                b"HTTP/1.0 502 Bad Gateway\r\nContent-Type: text/plain\r\n"
                + ("Content-Length: %d\r\nConnection: close\r\n\r\n" % len(err)).encode()
                + err
            )
        except Exception:
            pass


def _relay(src, dst, stop_evt=None, shutdown_on_eof=True):
    try:
        while True:
            if stop_evt is not None and stop_evt.is_set():
                break
            try:
                blk = src.recv(16384)
            except socket.timeout:
                # Keep long-lived downloads alive while the opposite direction flows.
                continue
            if not blk:
                if shutdown_on_eof:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except Exception:
                        pass
                break
            dst.sendall(blk)
    except Exception:
        pass


class ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        conn = self.request
        conn.settimeout(60)
        head_raw, rest = _read_http_head(conn)
        if not head_raw:
            return
        first_line = head_raw.split(b"\r\n", 1)[0].split(b"\n", 1)[0].decode("latin-1", "replace")
        parts = first_line.split(" ", 2)
        if len(parts) >= 2 and "/__nokia_media" in parts[1]:
            _handle_nokia_media(conn, parts[1], head_raw)
            return

        upstream = socket.create_connection((WEBONE_HOST, WEBONE_PORT), timeout=20)
        stop_evt = threading.Event()
        try:
            upstream.settimeout(120)
            conn.settimeout(120)
            upstream.sendall(head_raw + b"\r\n\r\n" + rest)
            t1 = threading.Thread(target=_relay, args=(conn, upstream, stop_evt, False), daemon=True)
            t2 = threading.Thread(target=_relay, args=(upstream, conn, stop_evt, True), daemon=True)
            t1.start()
            t2.start()
            t2.join()
            stop_evt.set()
            t1.join(timeout=1.0)
        finally:
            stop_evt.set()
            try:
                upstream.close()
            except Exception:
                pass


class ThreadedProxyServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    print(f"Symbian proxy listening on {LISTEN_HOST}:{LISTEN_PORT} -> WebOne {WEBONE_HOST}:{WEBONE_PORT}")
    with ThreadedProxyServer((LISTEN_HOST, LISTEN_PORT), ProxyHandler) as srv:
        srv.serve_forever()
