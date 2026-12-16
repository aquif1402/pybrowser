#!/usr/bin/env python3
"""Lightweight proxy wrapper in front of WebOne for Nokia 5233 (PyBrowser).

Listens on 127.0.0.1:8081 (forwarded from phone 127.0.0.1:8080 via symdb reverse).
- Normal HTTP/HTTPS proxy requests are forwarded verbatim to WebOne (192.168.2.5:8080).
- Requests to /__nokia_media?url=...&fmt=mp4|mp3&dur=...&start=... transcode the
  upstream video/audio via ffmpeg into Nokia 5233-compatible MPEG-4 SP + AAC (.mp4)
  or MP3 (.mp3) with Content-Length and +faststart so RealPlayer plays smoothly.
"""

import hashlib
import json
import os
import re
import shutil
import socket
import socketserver
import struct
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
STREAM_SEG_TIMEOUT = 45
CACHE_TTL_S = 1800
_CACHE_LOCK = threading.Lock()
_STREAM_LOCKS = {}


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
            if fn.startswith(("symbian_cache_", "symbian_stream_")):
                fp = os.path.join(tdir, fn)
                try:
                    if now - os.path.getmtime(fp) > CACHE_TTL_S:
                        if os.path.isdir(fp):
                            shutil.rmtree(fp, ignore_errors=True)
                        else:
                            os.remove(fp)
                except Exception:
                    pass
    except Exception:
        pass


def _send_http(conn, status_line, ctype, body_bytes, extra_headers=b""):
    hdr = (
        f"HTTP/1.0 {status_line}\r\n"
        f"Content-Type: {ctype}\r\n"
        f"Content-Length: {len(body_bytes)}\r\n"
    ).encode("ascii") + extra_headers + b"Connection: close\r\n\r\n"
    conn.sendall(hdr + body_bytes)


def _stream_lock_for(key):
    with _CACHE_LOCK:
        lk = _STREAM_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _STREAM_LOCKS[key] = lk
        return lk


def _stream_dir(url_key):
    digest = hashlib.md5(url_key.encode("utf-8", "replace")).hexdigest()[:16]
    d = os.path.join(tempfile.gettempdir(), f"symbian_stream_{digest}")
    os.makedirs(d, exist_ok=True)
    return d


def _upload_dir():
    d = os.path.join(tempfile.gettempdir(), "symbian_stream_uploads")
    os.makedirs(d, exist_ok=True)
    return d


def _resolve_stream_source(raw_url):
    if raw_url.startswith("local://"):
        tag = raw_url[8:].strip()
        if not re.fullmatch(r"[0-9a-fA-F]{16,32}", tag):
            return None
        cand = os.path.join(_upload_dir(), f"{tag}.media")
        return cand if os.path.isfile(cand) else None
    if raw_url.startswith(("http://", "https://")):
        return raw_url
    return None


def _jpeg_size(data):
    i = 2
    n = len(data)
    if n < 4 or data[:2] != b"\xff\xd8":
        return 0, 0
    while i + 4 < n:
        if data[i] != 0xFF:
            break
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack_from(">H", data, i)[0]
        if marker in (0xC0, 0xC1, 0xC2) and i + 7 <= n:
            h, w = struct.unpack_from(">HH", data, i + 3)
            return w, h
        i += seg_len
    return 0, 0


def _probe_stream_meta(raw_url, seg_dur):
    src = _resolve_stream_source(raw_url)
    if not src:
        return {"ok": False, "error": "Invalid media source"}
    sdir = _stream_dir(raw_url)
    meta_path = os.path.join(sdir, "meta.json")
    lk = _stream_lock_for(f"meta:{raw_url}")
    with lk:
        if os.path.isfile(meta_path):
            try:
                os.utime(meta_path, None)
                with open(meta_path, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                cached["seg_dur"] = seg_dur
                dur_ms = int(cached.get("duration_ms") or 0)
                cached["total_segs"] = ((dur_ms + seg_dur * 1000 - 1) // (seg_dur * 1000)) if dur_ms > 0 else 0
                return cached
            except Exception:
                pass
        cmd = [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_format", "-show_streams", src,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=25)
            info = json.loads((proc.stdout or b"{}").decode("utf-8", "replace"))
        except Exception as exc:
            info = {}
            probe_err = str(exc)
        else:
            probe_err = ""

        fmt_info = info.get("format") or {}
        dur_s = 0.0
        try:
            dur_s = float(fmt_info.get("duration") or 0.0)
        except (TypeError, ValueError):
            dur_s = 0.0
        vw = vh = 0
        has_v = False
        has_a = False
        for st in info.get("streams") or []:
            st_type = st.get("codec_type")
            if st_type == "video" and not has_v:
                has_v = True
                vw = int(st.get("width") or 0)
                vh = int(st.get("height") or 0)
            elif st_type == "audio":
                has_a = True
            if dur_s <= 0.0:
                try:
                    dur_s = float(st.get("duration") or 0.0)
                except (TypeError, ValueError):
                    pass

        dur_ms = max(0, int(dur_s * 1000))
        total_segs = ((dur_ms + seg_dur * 1000 - 1) // (seg_dur * 1000)) if dur_ms > 0 else 0
        meta = {
            "ok": bool(info) or not probe_err,
            "duration_ms": dur_ms,
            "total_segs": total_segs,
            "width": vw,
            "height": vh,
            "has_video": has_v,
            "has_audio": has_a,
            "seg_dur": seg_dur,
        }
        if probe_err:
            meta["error"] = probe_err
        try:
            with open(meta_path, "w", encoding="utf-8") as fh:
                json.dump(meta, fh)
        except Exception:
            pass
        return meta


def _build_stream_segment(raw_url, seg_idx, seg_dur, fps, width, jpeg_q):
    src = _resolve_stream_source(raw_url)
    if not src:
        raise ValueError("Invalid media source")
    sdir = _stream_dir(raw_url)
    seg_name = f"seg_{seg_idx}_d{seg_dur}_f{fps}_w{width}_q{jpeg_q}.pyv"
    seg_path = os.path.join(sdir, seg_name)
    lk = _stream_lock_for(f"{raw_url}:{seg_name}")
    with lk:
        if os.path.isfile(seg_path):
            os.utime(seg_path, None)
            return seg_path
        work_dir = tempfile.mkdtemp(prefix=f"work_{seg_idx}_", dir=sdir)
        try:
            start_s = seg_idx * seg_dur
            frame_pat = os.path.join(work_dir, "f_%04d.jpg")
            audio_out = os.path.join(work_dir, "audio.mp3")

            def _run_seg_ffmpeg(fast_seek=True):
                c = ["ffmpeg", "-y", "-nostdin", "-loglevel", "error"]
                if not fast_seek:
                    c.extend(["-seekable", "0"])
                elif start_s > 0:
                    c.extend(["-ss", str(start_s)])
                c.extend(["-i", src])
                if not fast_seek and start_s > 0:
                    c.extend(["-ss", str(start_s)])
                c.extend([
                    "-t", str(seg_dur),
                    "-map", "0:v:0?",
                    "-vf", f"fps={fps},scale={width}:-2",
                    "-q:v", str(jpeg_q),
                    "-pix_fmt", "yuvj420p",
                    frame_pat,
                    "-map", "0:a:0?",
                    "-t", str(seg_dur),
                    "-vn", "-c:a", "libmp3lame", "-ar", "22050", "-ac", "1", "-b:a", "48k",
                    audio_out,
                ])
                return subprocess.run(c, capture_output=True, timeout=STREAM_SEG_TIMEOUT)

            def _collect_outputs():
                out_frames = []
                for fn in sorted(os.listdir(work_dir)):
                    if fn.startswith("f_") and fn.endswith(".jpg"):
                        with open(os.path.join(work_dir, fn), "rb") as fh:
                            out_frames.append(fh.read())
                out_audio = b""
                if os.path.isfile(audio_out):
                    with open(audio_out, "rb") as fh:
                        out_audio = fh.read()
                return out_frames, out_audio

            proc = _run_seg_ffmpeg(fast_seek=True)
            frames, audio_bytes = _collect_outputs()

            if proc.returncode != 0 and not frames and not audio_bytes and src.startswith(("http://", "https://")):
                for fn in os.listdir(work_dir):
                    try:
                        os.remove(os.path.join(work_dir, fn))
                    except Exception:
                        pass
                proc = _run_seg_ffmpeg(fast_seek=False)
                frames, audio_bytes = _collect_outputs()

            if proc.returncode != 0 and not frames and not audio_bytes:
                err = (proc.stderr or b"ffmpeg segment failed").decode("utf-8", "replace").strip()
                raise RuntimeError(err or "ffmpeg segment failed")

            fw, fh_dim = _jpeg_size(frames[0]) if frames else (0, 0)
            seg_ms = 0
            if audio_bytes:
                try:
                    pr = subprocess.run(
                        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                         "-of", "default=nw=1:nk=1", audio_out],
                        capture_output=True, timeout=5,
                    )
                    adur = float((pr.stdout or b"0").decode().strip() or "0")
                    seg_ms = max(seg_ms, int(adur * 1000))
                except Exception:
                    pass
            if frames:
                seg_ms = max(seg_ms, int(len(frames) * 1000.0 / max(1, fps)))

            if not frames and seg_ms < 200 and seg_idx > 0:
                hdr = struct.pack("<4sHHHHII", b"PYV1", 100, 0, 0, 0, 0, 0)
                tmp_seg = seg_path + ".tmp"
                with open(tmp_seg, "wb") as out:
                    out.write(hdr)
                os.replace(tmp_seg, seg_path)
                return seg_path

            meta_path = os.path.join(sdir, "meta.json")
            observed_ms = seg_idx * seg_dur * 1000 + seg_ms
            if observed_ms > 0 and os.path.isfile(meta_path):
                try:
                    with open(meta_path, "r", encoding="utf-8") as mf:
                        mdata = json.load(mf)
                    if int(mdata.get("duration_ms") or 0) < observed_ms:
                        mdata["duration_ms"] = observed_ms
                        mdata["total_segs"] = (observed_ms + seg_dur * 1000 - 1) // (seg_dur * 1000)
                        with open(meta_path, "w", encoding="utf-8") as mf:
                            json.dump(mdata, mf)
                except Exception:
                    pass

            hdr = struct.pack(
                "<4sHHHHII",
                b"PYV1",
                int(fps * 100),
                fw,
                fh_dim,
                len(frames),
                len(audio_bytes),
                seg_ms,
            )
            tmp_seg = seg_path + ".tmp"
            with open(tmp_seg, "wb") as out:
                out.write(hdr)
                if audio_bytes:
                    out.write(audio_bytes)
                for jb in frames:
                    out.write(struct.pack("<I", len(jb)))
                    out.write(jb)
            os.replace(tmp_seg, seg_path)
            return seg_path
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)


def _handle_stream_info(conn, req_target):
    qpos = req_target.find("?")
    qs = req_target[qpos + 1:] if qpos >= 0 else ""
    params = urllib.parse.parse_qs(qs, keep_blank_values=True)
    raw_url = (params.get("url") or [""])[0].strip()
    try:
        seg_dur = max(5, min(15, int((params.get("seg_dur") or ["10"])[0])))
    except ValueError:
        seg_dur = 10
    _cleanup_cache()
    meta = _probe_stream_meta(raw_url, seg_dur)
    status = "200 OK" if meta.get("ok") else "400 Bad Request"
    _send_http(conn, status, "application/json", json.dumps(meta).encode("utf-8"))


def _handle_stream_seg(conn, req_target):
    qpos = req_target.find("?")
    qs = req_target[qpos + 1:] if qpos >= 0 else ""
    params = urllib.parse.parse_qs(qs, keep_blank_values=True)
    raw_url = (params.get("url") or [""])[0].strip()

    def _int_param(name, default, lo, hi):
        try:
            return max(lo, min(hi, int((params.get(name) or [str(default)])[0])))
        except ValueError:
            return default

    seg_idx = _int_param("seg", 0, 0, 50000)
    seg_dur = _int_param("seg_dur", 10, 5, 15)
    fps = _int_param("fps", 8, 4, 12)
    width = _int_param("w", 320, 160, 360)
    width = width - (width % 2)
    jpeg_q = _int_param("q", 7, 4, 20)
    prefetch = _int_param("prefetch", 1, 0, 1)

    try:
        seg_path = _build_stream_segment(raw_url, seg_idx, seg_dur, fps, width, jpeg_q)
        with open(seg_path, "rb") as fh:
            blob = fh.read()
        _send_http(conn, "200 OK", "application/octet-stream", blob)

        if prefetch and len(blob) > 20:
            def _bg_next():
                try:
                    _build_stream_segment(raw_url, seg_idx + 1, seg_dur, fps, width, jpeg_q)
                except Exception:
                    pass
            threading.Thread(target=_bg_next, daemon=True).start()
    except Exception as exc:
        _send_http(conn, "502 Bad Gateway", "text/plain", str(exc).encode("utf-8", "replace"))


def _handle_stream_upload(conn, head_raw, rest):
    m = re.search(rb"^Content-Length:\s*(\d+)", head_raw, re.IGNORECASE | re.MULTILINE)
    if not m:
        _send_http(conn, "411 Length Required", "application/json", b'{"ok":false,"error":"Missing Content-Length"}')
        return
    clen = int(m.group(1))
    if clen <= 0 or clen > 268435456:
        _send_http(conn, "413 Payload Too Large", "application/json", b'{"ok":false,"error":"Invalid upload size"}')
        return

    hasher = hashlib.md5()
    tmp_path = os.path.join(_upload_dir(), f"up_{threading.get_ident()}_{int(time.time() * 1000)}.tmp")
    written = 0
    try:
        with open(tmp_path, "wb") as out:
            if rest:
                chunk = rest[:clen]
                out.write(chunk)
                hasher.update(chunk)
                written += len(chunk)
            while written < clen:
                blk = conn.recv(min(32768, clen - written))
                if not blk:
                    break
                out.write(blk)
                hasher.update(blk)
                written += len(blk)
        if written < clen:
            raise EOFError(f"Short upload: {written}/{clen}")
        digest = hasher.hexdigest()[:16]
        final_path = os.path.join(_upload_dir(), f"{digest}.media")
        os.replace(tmp_path, final_path)
        payload = json.dumps({"ok": True, "url": f"local://{digest}", "size": written}).encode("utf-8")
        _send_http(conn, "200 OK", "application/json", payload)
    except Exception as exc:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        payload = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8", "replace")
        _send_http(conn, "500 Internal Server Error", "application/json", payload)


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
        if len(parts) >= 2:
            tgt = parts[1]
            if "/__nokia_stream_info" in tgt:
                _handle_stream_info(conn, tgt)
                return
            if "/__nokia_stream_seg" in tgt:
                _handle_stream_seg(conn, tgt)
                return
            if "/__nokia_stream_upload" in tgt:
                _handle_stream_upload(conn, head_raw, rest)
                return
            if "/__nokia_media" in tgt:
                _handle_nokia_media(conn, tgt, head_raw)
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
