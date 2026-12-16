# -*- coding: utf-8 -*-
# PyBrowser for Symbian S60 (Nokia 5233 / PyS60 2.0 & 1.4.5)
# Connects directly to 127.0.0.1:8080 (WebOne / SymbioLink reverse)
# without requiring a Symbian Access Point (RConnection).
# Features: Canvas touch-drag & key scrolling, font zoom, direct tap links,
# streaming file downloads to E:\Downloads\.

import os
import re
import socket
import struct
import sys
import time

try:
    import select
except ImportError:
    select = None

try:
    import traceback
except ImportError:
    traceback = None

try:
    import zlib
except ImportError:
    zlib = None

try:
    import audio
except ImportError:
    audio = None

try:
    import appuifw
    import e32
    import graphics
    import key_codes
    IN_S60 = 1
except ImportError:
    appuifw = None
    e32 = None
    graphics = None
    key_codes = None
    IN_S60 = 0

PROXY_HOST = "127.0.0.1"
PROXY_PORT = 8080
MAX_PAGE_BYTES = 393216
MAX_DOWNLOAD_BYTES = 536870912
MAX_AUTO_RESUME_RETRIES = 15
MAX_PART_RETRIES = 8
MAX_ITEMS = 900
MAX_LINKS = 180
MAX_AUTO_IMAGES = 10
MAX_IMAGE_BYTES = 131072
TIMEOUT_S = 18
IMG_TIMEOUT_S = 6
STREAM_SEG_DUR = 10
MAX_STREAM_SEG_BYTES = 2097152
STREAM_PRESETS = (
    (u"BT Saver 240p", 240, 6, 9),
    (u"Balanced 320p", 320, 8, 7),
    (u"USB Smooth 320p", 320, 10, 6),
)
DEFAULT_STREAM_PRESET = 1
AUDIO_EXTS = (".mp3", ".aac", ".m4a", ".wav", ".amr")
VIDEO_EXTS = (".mp4", ".3gp", ".avi", ".wmv", ".mpeg", ".mpg", ".flv", ".ogv", ".webm", ".mkv", ".m4v")

ZOOM_LEVELS = [11, 13, 15, 18, 22, 26]
DEFAULT_ZOOM_IDX = 2  # 15px

# Pointer event codes from PyS60 2.0 key_codes.py
PTR_DOWN = 0x101
PTR_UP = 0x102
PTR_DRAG = 0x107

DEFAULT_BOOKMARKS = [
    (u"Invidious (YouTube)", "https://inv.muellers-software.org/"),
    (u"DuckDuckGo Lite", "https://lite.duckduckgo.com/lite/"),
    (u"FrogFind (Retro)", "http://frogfind.com/"),
    (u"68k News", "http://68k.news/"),
    (u"Waptrick Games", "http://waptrick.com/en/game/"),
    (u"Wikipedia (Nokia 5233)", "https://en.m.wikipedia.org/wiki/Nokia_5233"),
    (u"Example Domain", "http://example.com/"),
]

ENTITIES = {
    "amp": "&",
    "lt": "<",
    "gt": ">",
    "quot": '"',
    "apos": "'",
    "nbsp": " ",
    "mdash": "--",
    "ndash": "-",
    "hellip": "...",
    "laquo": "<<",
    "raquo": ">>",
    "copy": "(c)",
    "reg": "(R)",
    "bull": "*",
    "middot": ".",
}

DOWNLOAD_EXTS = (
    ".sis", ".sisx", ".jar", ".jad", ".zip", ".rar", ".7z", ".gz",
    ".mp3", ".aac", ".wav", ".ogg", ".mp4", ".3gp", ".avi",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".pdf", ".doc", ".apk",
)

CTYPE_EXTS = {
    "video/mp4": ".mp4",
    "video/3gpp": ".3gp",
    "video/x-msvideo": ".avi",
    "video/mpeg": ".mpg",
    "video/ogg": ".ogv",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/wav": ".wav",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
}

_RE_ENTITY = re.compile(r"&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z]+);")
_RE_SKIP_BLOCK = re.compile(
    r"<(script|style|noscript|svg|head|title)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_RE_TITLE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_RE_META_REFRESH = re.compile(
    r"<meta\b[^>]*http-equiv\s*=\s*['\"]?refresh['\"]?[^>]*content\s*=\s*['\"]?[^'\">]*url=([^'\">\s;]+)",
    re.IGNORECASE,
)
_RE_CHARSET = re.compile(r"charset\s*=\s*['\"]?([a-zA-Z0-9_\-]+)", re.IGNORECASE)
_RE_CD_FNAME = re.compile(r"""filename\*?=(?:UTF-8'')?["']?([^"';\r\n]+)["']?""", re.IGNORECASE)
_RE_TAG = re.compile(r"<[^>]+>", re.DOTALL)
_RE_ATTR = re.compile(
    r"""([a-zA-Z0-9_\-:]+)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\s/>]+)))?"""
)
_RE_A_HREF = re.compile(
    r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
    re.IGNORECASE,
)
_RE_WS = re.compile(r"[ \t\r\f\v]+")


def _as_bytes(s):
    if type(s) is type(u""):
        return s.encode("utf-8")
    return s


def to_unicode(raw, charset="utf-8"):
    if type(raw) is type(u""):
        return raw
    for enc in (charset, "utf-8", "latin-1"):
        if not enc:
            continue
        try:
            return unicode(raw, enc, "replace")
        except Exception:
            pass
    out = []
    for ch in raw:
        o = ord(ch)
        if o < 128:
            out.append(unichr(o))
        else:
            out.append(u"?")
    return u"".join(out)


def decode_entities(text):
    def repl(m):
        name = m.group(1)
        if name[:2].lower() == "#x":
            try:
                return unichr(int(name[2:], 16))
            except Exception:
                return u""
        if name[:1] == "#":
            try:
                return unichr(int(name[1:]))
            except Exception:
                return u""
        val = ENTITIES.get(name.lower())
        if val is not None:
            return to_unicode(val, "latin-1")
        return m.group(0)

    return _RE_ENTITY.sub(repl, text)


def _url_quote(s):
    s = _as_bytes(s)
    safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"
    out = []
    for ch in s:
        if ch in safe:
            out.append(ch)
        elif ch == " ":
            out.append("+")
        else:
            out.append("%%%02X" % ord(ch))
    return "".join(out)


def _url_unquote(s):
    out = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "%" and i + 2 < n:
            hx = s[i + 1:i + 3]
            try:
                out.append(chr(int(hx, 16)))
                i = i + 3
                continue
            except Exception:
                pass
        elif ch == "+":
            out.append(" ")
            i = i + 1
            continue
        out.append(ch)
        i = i + 1
    return "".join(out)


def _unwrap_ddg_url(url):
    u = _as_bytes(url)
    low = u.lower()
    if low.find("duckduckgo.com/l/?") >= 0:
        pos = u.find("uddg=")
        if pos >= 0:
            val = u[pos + 5:].split("&", 1)[0]
            decoded = _url_unquote(val)
            if decoded.lower()[:4] == "http":
                return decoded
    return u


def url_split(url):
    url = _as_bytes(url).strip()
    scheme = ""
    i = url.find("://")
    if i > 0:
        scheme = url[:i].lower()
        rest = url[i + 3:]
    else:
        rest = url
    slash = rest.find("/")
    q = rest.find("?")
    cut = -1
    if slash >= 0 and q >= 0:
        cut = min(slash, q)
    elif slash >= 0:
        cut = slash
    elif q >= 0:
        cut = q
    if cut >= 0:
        netloc = rest[:cut]
        path = rest[cut:]
        if path[:1] == "?":
            path = "/" + path
    else:
        netloc = rest
        path = "/"
    return scheme, netloc, path


def url_join(base, rel):
    rel = _as_bytes(rel).strip()
    base = _as_bytes(base).strip()
    if not rel:
        return base
    low = rel.lower()
    if low[:7] == "http://" or low[:8] == "https://":
        return rel
    b_scheme, b_netloc, b_path = url_split(base)
    if not b_scheme:
        b_scheme = "http"
    if rel[:2] == "//":
        return b_scheme + ":" + rel
    if rel[:1] == "/":
        return b_scheme + "://" + b_netloc + rel
    if rel[:1] == "?":
        q = b_path.find("?")
        if q >= 0:
            b_path = b_path[:q]
        return b_scheme + "://" + b_netloc + b_path + rel
    q = b_path.find("?")
    if q >= 0:
        b_path = b_path[:q]
    slash = b_path.rfind("/")
    if slash >= 0:
        b_dir = b_path[:slash + 1]
    else:
        b_dir = "/"
    segs = (b_dir + rel).split("/")
    stack = []
    for seg in segs:
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            if stack:
                stack.pop()
        else:
            stack.append(seg)
    return b_scheme + "://" + b_netloc + "/" + "/".join(stack)


def gunzip_bytes(data):
    if zlib is None or len(data) < 10:
        return data
    if data[:2] != "\x1f\x8b":
        return data
    try:
        return zlib.decompress(data, 16 + zlib.MAX_WBITS)
    except Exception:
        pass
    try:
        flags = ord(data[3])
        pos = 10
        if flags & 4:
            xlen = ord(data[pos]) | (ord(data[pos + 1]) << 8)
            pos = pos + 2 + xlen
        if flags & 8:
            pos = data.find("\x00", pos) + 1
        if flags & 16:
            pos = data.find("\x00", pos) + 1
        if flags & 2:
            pos = pos + 2
        return zlib.decompress(data[pos:], -15)
    except Exception:
        return data


def clean_text(s):
    s = decode_entities(s)
    s = _RE_WS.sub(u" ", s)
    return s.strip()


def _parse_tag_attrs(tag_raw):
    attrs = {}
    parts = tag_raw.split(None, 1)
    if len(parts) < 2:
        return attrs
    rest = parts[1]
    if rest[-1:] == "/":
        rest = rest[:-1].strip()
    for m in _RE_ATTR.finditer(rest):
        k = m.group(1).lower()
        v = m.group(2)
        if v is None:
            v = m.group(3)
        if v is None:
            v = m.group(4)
        if v is None:
            v = u""
        else:
            v = decode_entities(v)
        attrs[k] = v
    return attrs


def parse_html_items(html_text, base_url):
    """Parse HTML into structured items: (kind, text_u, payload, idx)."""
    title = u""
    tm = _RE_TITLE.search(html_text)
    if tm:
        title = clean_text(_RE_TAG.sub(u" ", tm.group(1)))

    body = _RE_SKIP_BLOCK.sub(u" ", html_text)
    links = []
    forms = []
    seen_urls = {}
    items = []
    cur_buf = []

    def flush_text(kind):
        if not cur_buf:
            return
        t = _RE_WS.sub(u" ", u"".join(cur_buf)).strip()
        del cur_buf[:]
        if t and len(items) < MAX_ITEMS:
            items.append((kind, t, None, 0))

    pos = 0
    in_link = 0
    link_href = None
    link_buf = []
    link_has_img = 0
    link_img_emitted = 0
    link_img_alt = u""
    img_counter = 0
    heading_mode = 0
    cur_form = None
    in_button = 0
    btn_buf = []
    btn_name = u""
    btn_val = u""

    for m in _RE_TAG.finditer(body):
        chunk = body[pos:m.start()]
        pos = m.end()
        if chunk:
            txt = decode_entities(_RE_WS.sub(u" ", chunk))
            if in_link:
                link_buf.append(txt)
            elif in_button:
                btn_buf.append(txt)
            else:
                cur_buf.append(txt)

        tag_raw = m.group(0)[1:-1].strip()
        if not tag_raw or tag_raw[:1] == "!":
            continue
        is_close = tag_raw[:1] == "/"
        if is_close:
            name_part = tag_raw[1:]
        else:
            name_part = tag_raw
        tag_name = name_part.split(None, 1)[0].lower()
        if tag_name[-1:] == "/":
            tag_name = tag_name[:-1]

        if not is_close and tag_name == "form":
            flush_text(heading_mode and "heading" or "text")
            attrs = _parse_tag_attrs(tag_raw)
            action = _as_bytes(attrs.get("action", "")).strip()
            abs_action = action and url_join(base_url, action) or base_url
            method = _as_bytes(attrs.get("method", "get")).strip().lower()
            if method not in ("get", "post"):
                method = "get"
            cur_form = {
                "action": abs_action,
                "method": method,
                "hidden": [],
                "inputs": [],
                "submits": [],
            }
        elif is_close and tag_name == "form":
            flush_text(heading_mode and "heading" or "text")
            cur_form = None
            in_button = 0
            btn_buf = []
        elif not is_close and tag_name == "input":
            attrs = _parse_tag_attrs(tag_raw)
            itype = _as_bytes(attrs.get("type", "text")).strip().lower()
            iname = attrs.get("name", u"")
            ival = attrs.get("value", u"")
            iplace = attrs.get("placeholder", u"")
            if itype == "hidden":
                if cur_form is not None and iname:
                    cur_form["hidden"].append((iname, ival))
            elif itype in ("", "text", "search", "url", "email", "tel", "number", "password"):
                flush_text(heading_mode and "heading" or "text")
                form_ref = cur_form
                if form_ref is None:
                    form_ref = {
                        "action": base_url,
                        "method": "get",
                        "hidden": [],
                        "inputs": [],
                        "submits": [],
                    }
                fidx = len(form_ref["inputs"])
                form_ref["inputs"].append((iname, ival, iplace))
                hint = ival or iplace or iname or u"Search"
                low_h = hint.lower()
                low_n = iname.lower()
                if itype == "search" or low_n == "q" or low_n == "query" or low_h.find("search") >= 0:
                    lbl = u"[Search: %s]" % hint[:40]
                else:
                    lbl = u"[Input %s: %s]" % (iname or u"text", hint[:36])
                if len(items) < MAX_ITEMS:
                    items.append(("input", lbl, form_ref, fidx))
                forms.append(("input", lbl, form_ref, fidx))
            elif itype in ("submit", "button", "image"):
                btn_lbl = ival or attrs.get("alt", u"") or u"Submit"
                if cur_form is not None:
                    sidx = len(cur_form["submits"])
                    cur_form["submits"].append((iname, ival, btn_lbl))
                    if not cur_form["inputs"]:
                        flush_text(heading_mode and "heading" or "text")
                        lbl = u"[%s]" % btn_lbl[:36]
                        if len(items) < MAX_ITEMS:
                            items.append(("formbtn", lbl, cur_form, sidx))
                        forms.append(("formbtn", lbl, cur_form, sidx))
        elif not is_close and tag_name == "button":
            attrs = _parse_tag_attrs(tag_raw)
            btype = _as_bytes(attrs.get("type", "submit")).strip().lower()
            if cur_form is not None and btype in ("", "submit"):
                in_button = 1
                btn_buf = []
                btn_name = attrs.get("name", u"")
                btn_val = attrs.get("value", u"")
        elif is_close and tag_name == "button" and in_button:
            btxt = _RE_WS.sub(u" ", u"".join(btn_buf)).strip() or btn_val or u"Submit"
            in_button = 0
            btn_buf = []
            if cur_form is not None:
                sidx = len(cur_form["submits"])
                cur_form["submits"].append((btn_name, btn_val or btxt, btxt))
                if not cur_form["inputs"]:
                    flush_text(heading_mode and "heading" or "text")
                    lbl = u"[%s]" % btxt[:36]
                    if len(items) < MAX_ITEMS:
                        items.append(("formbtn", lbl, cur_form, sidx))
                    forms.append(("formbtn", lbl, cur_form, sidx))
        elif not is_close and tag_name == "img":
            attrs = _parse_tag_attrs(tag_raw)
            alt = attrs.get("alt", u"").strip()
            src = _as_bytes(attrs.get("src", u"")).strip()
            abs_src = ""
            if src and src.lower()[:5] != "data:":
                abs_src = url_join(base_url, src)
            if in_link:
                link_has_img = 1
                if alt and not link_img_alt:
                    link_img_alt = alt
            if abs_src and len(items) < MAX_ITEMS:
                img_counter = img_counter + 1
                ilabel = alt and (u"[IMG] %s" % alt[:32]) or u"[IMG #%d]" % img_counter
                payload_href = in_link and link_href or None
                items.append(("img", ilabel, (abs_src, payload_href), img_counter))
                if in_link:
                    link_img_emitted = 1
            elif (not in_link) and alt:
                cur_buf.append(u"[%s] " % alt[:30])
        elif not is_close and tag_name == "a":
            hm = _RE_A_HREF.search(tag_raw)
            href = ""
            if hm:
                href = hm.group(1) or hm.group(2) or hm.group(3) or ""
            href = decode_entities(href).strip()
            if href and href[:1] != "#" and href.lower()[:11] != "javascript:":
                flush_text(heading_mode and "heading" or "text")
                abs_url = _unwrap_ddg_url(url_join(base_url, href))
                in_link = 1
                link_href = abs_url
                link_buf = []
                link_has_img = 0
                link_img_emitted = 0
                link_img_alt = u""
        elif is_close and tag_name == "a" and in_link:
            label = _RE_WS.sub(u" ", u"".join(link_buf)).strip()
            if not label and link_img_emitted:
                # Image link already emitted as tappable inline image; still register in links list
                if len(links) < MAX_LINKS and seen_urls.get(link_href) is None:
                    links.append((link_img_alt[:80] or u"[Image link]", link_href))
                    seen_urls[link_href] = len(links)
            else:
                if not label:
                    if link_img_alt:
                        label = link_img_alt
                    elif link_has_img:
                        label = u"[Thumb]"
                    else:
                        label = to_unicode(link_href, "utf-8")
                if len(links) < MAX_LINKS:
                    idx = seen_urls.get(link_href)
                    if idx is None:
                        links.append((label[:80], link_href))
                        idx = len(links)
                        seen_urls[link_href] = idx
                    if len(items) < MAX_ITEMS:
                        items.append(("link", u"[%d] %s" % (idx, label), link_href, idx))
                else:
                    cur_buf.append(label)
            in_link = 0
            link_href = None
            link_buf = []
            link_has_img = 0
            link_img_emitted = 0
            link_img_alt = u""
        elif tag_name in ("h1", "h2", "h3", "h4"):
            if not is_close:
                flush_text("text")
                heading_mode = 1
            else:
                flush_text("heading")
                heading_mode = 0
        elif tag_name in ("br", "hr", "p", "div", "tr", "blockquote", "section", "article"):
            flush_text(heading_mode and "heading" or "text")
        elif tag_name == "li" and not is_close:
            flush_text("text")
            cur_buf.append(u"* ")
        elif tag_name in ("td", "th") and not is_close:
            if cur_buf:
                cur_buf.append(u" | ")

    tail = body[pos:]
    if tail:
        cur_buf.append(decode_entities(_RE_WS.sub(u" ", tail)))
    flush_text(heading_mode and "heading" or "text")
    return title, items, links, forms


def _parse_headers(head_raw):
    head_lines = head_raw.splitlines()
    status = 200
    if head_lines:
        sp = head_lines[0].split(None, 2)
        if len(sp) >= 2:
            try:
                status = int(sp[1])
            except Exception:
                pass
    headers = {}
    for hl in head_lines[1:]:
        c = hl.find(":")
        if c > 0:
            headers[hl[:c].strip().lower()] = hl[c + 1:].strip()
    return status, headers


def _parse_content_range(cr_val):
    """Parse 'bytes START-END/TOTAL' -> (start_int_or_None, end_int_or_None, total_int_or_None)."""
    if not cr_val:
        return None, None, None
    s = cr_val.strip().lower()
    if s.startswith("bytes"):
        s = s[5:].strip()
    sl = s.find("/")
    if sl >= 0:
        span_s = s[:sl].strip()
        tot_s = s[sl + 1:].strip()
    else:
        span_s = s
        tot_s = "*"
    tot = None
    if tot_s and tot_s != "*":
        try:
            tot = int(tot_s)
        except Exception:
            tot = None
    dash = span_s.find("-")
    if dash < 0:
        return None, None, tot
    try:
        r_start = int(span_s[:dash].strip())
        end_str = span_s[dash + 1:].strip()
        r_end = end_str and int(end_str) or None
        return r_start, r_end, tot
    except Exception:
        return None, None, tot


def _decode_chunked(data):
    out = []
    pos = 0
    n = len(data)
    while pos < n:
        nl = data.find("\r\n", pos)
        if nl < 0:
            break
        size_line = data[pos:nl].split(";", 1)[0].strip()
        try:
            sz = int(size_line, 16)
        except Exception:
            break
        pos = nl + 2
        if sz == 0:
            return "".join(out), 1
        if pos + sz > n:
            out.append(data[pos:])
            return "".join(out), 0
        out.append(data[pos:pos + sz])
        pos = pos + sz + 2
    return "".join(out), 0


def _guess_filename(url, headers):
    cd = headers.get("content-disposition", "")
    fn = ""
    if cd:
        m = _RE_CD_FNAME.search(cd)
        if m:
            fn = _url_unquote(m.group(1).strip())
    if not fn:
        _sch, _net, path = url_split(url)
        path = path.split("?", 1)[0]
        seg = path.split("/")[-1]
        fn = _url_unquote(seg).strip()
    if not fn:
        fn = "download"
    fn = _safe_filename(fn)
    if fn.find(".") < 0:
        ctype = headers.get("content-type", "").lower().split(";", 1)[0].strip()
        ext = CTYPE_EXTS.get(ctype)
        if ext:
            fn = fn + ext
        elif fn == "download":
            fn = "download.bin"
    return fn


def _safe_filename(name):
    bad = '\\/:*?"<>|\r\n\t'
    out = []
    for ch in name:
        if ch in bad or ord(ch) < 32:
            out.append("_")
        else:
            out.append(ch)
    res = "".join(out).strip(". ")
    if not res:
        res = "download.bin"
    return res[:80]


def _is_download_response(url, headers):
    cd = headers.get("content-disposition", "").lower()
    if cd.find("attachment") >= 0:
        return 1
    ctype = headers.get("content-type", "").lower().split(";", 1)[0].strip()
    if ctype:
        if ctype in ("text/html", "application/xhtml+xml", "text/plain", "text/xml", "application/xml"):
            return 0
        if ctype[:5] == "text/":
            return 0
        return 1
    _sch, _net, path = url_split(url)
    lowp = path.split("?", 1)[0].lower()
    for ext in DOWNLOAD_EXTS:
        if lowp[-len(ext):] == ext:
            return 1
    return 0


def _detect_img_ext(data, ctype=""):
    if data[:3] == "\xff\xd8\xff":
        return ".jpg"
    if data[:4] == "\x89PNG":
        return ".png"
    if data[:4] == "GIF8":
        return ".gif"
    if data[:2] == "BM":
        return ".bmp"
    ct = (ctype or "").lower().split(";", 1)[0].strip()
    if ct == "image/png":
        return ".png"
    if ct == "image/gif":
        return ".gif"
    if ct == "image/bmp":
        return ".bmp"
    return ".jpg"


def _is_media_link(url):
    u = _as_bytes(url).lower()
    _sch, _net, path = url_split(u)
    base = path.split("?", 1)[0]
    for ext in AUDIO_EXTS + VIDEO_EXTS:
        if base[-len(ext):] == ext:
            return 1
    if base.find("/latest_version") >= 0:
        return 1
    if base.find("/proxy/") >= 0:
        for tail in ("/merged", "/single", "/wmv", "/mpeg", "/avi", "/ogv", "/mjpeg", "/mp3", "/aac", "/raw"):
            if base[-len(tail):] == tail:
                return 1
    return 0


def _parse_json_flat(raw):
    res = {}
    if not raw:
        return res
    s = _as_bytes(raw).strip()
    for m in re.finditer(r'"([A-Za-z0-9_]+)"\s*:\s*("(?:\\.|[^"])*"|true|false|null|-?\d+(?:\.\d+)?)', s):
        k = m.group(1)
        v = m.group(2)
        if v[:1] == '"' and v[-1:] == '"':
            res[k] = v[1:-1].replace('\\"', '"').replace('\\\\', '\\')
        elif v == "true":
            res[k] = 1
        elif v == "false":
            res[k] = 0
        elif v == "null":
            res[k] = None
        elif v.find(".") >= 0:
            try:
                res[k] = float(v)
            except Exception:
                res[k] = 0.0
        else:
            try:
                res[k] = int(v)
            except Exception:
                res[k] = 0
    return res


def _parse_pyv1(blob):
    if not blob or len(blob) < 20 or blob[:4] != "PYV1":
        return None
    fps_x100, fw, fh, frame_cnt, audio_len, seg_ms = struct.unpack("<HHHHII", blob[4:20])
    pos = 20
    if pos + audio_len > len(blob):
        return None
    audio_bytes = blob[pos:pos + audio_len]
    pos = pos + audio_len
    frames = []
    i = 0
    while i < frame_cnt and pos + 4 <= len(blob):
        flen = struct.unpack("<I", blob[pos:pos + 4])[0]
        pos = pos + 4
        if pos + flen > len(blob):
            break
        frames.append((pos, flen))
        pos = pos + flen
        i = i + 1
    return {
        "fps_x100": max(100, fps_x100),
        "fw": fw,
        "fh": fh,
        "audio": audio_bytes,
        "frames": frames,
        "seg_ms": seg_ms,
        "blob": blob,
    }


def _fmt_mmss(ms):
    sec = max(0, int(ms / 1000))
    m = int(sec / 60)
    s = sec % 60
    if m >= 60:
        h = int(m / 60)
        m = m % 60
        return "%d:%02d:%02d" % (h, m, s)
    return "%02d:%02d" % (m, s)


def _stream_frame_tmp_path():
    for d in ("D:\\pyb_stream", "C:\\Data\\pyb_stream", "E:\\data\\python\\pyb_stream"):
        if os.path.exists(d[:3]):
            try:
                if not os.path.isdir(d):
                    os.makedirs(d)
                p = d + "\\f.jpg"
                fh = open(p, "wb")
                fh.close()
                return p
            except Exception:
                pass
    return "pyb_f.jpg"


def _stream_audio_dir():
    for d in ("E:\\data\\python\\pyb_stream", "C:\\Data\\pyb_stream"):
        if os.path.exists(d[:3]):
            try:
                if not os.path.isdir(d):
                    os.makedirs(d)
                return d
            except Exception:
                pass
    return "C:\\Data"


def _scan_local_media():
    dirs = ("E:\\Downloads", "E:\\Videos", "C:\\Data\\Downloads", "C:\\Data\\Videos", "E:\\Sounds", "E:\\Music")
    exts = AUDIO_EXTS + VIDEO_EXTS
    seen = {}
    found = []
    for d in dirs:
        if not os.path.isdir(d):
            continue
        try:
            names = os.listdir(d)
        except Exception:
            continue
        for fn in names:
            low = fn.lower()
            ok = 0
            for ext in exts:
                if low[-len(ext):] == ext:
                    ok = 1
                    break
            if not ok:
                continue
            full = d + "\\" + fn
            low_full = full.lower()
            if seen.has_key(low_full):
                continue
            seen[low_full] = 1
            try:
                st = os.stat(full)
                found.append((st[8], full, fn, st[6]))
            except Exception:
                found.append((0, full, fn, 0))
    found.sort()
    found.reverse()
    return found


def _format_size(n):
    if n is None:
        return "unknown size"
    if n < 1024:
        return "%d B" % n
    if n < 1048576:
        return "%.1f KB" % (n / 1024.0)
    return "%.2f MB" % (n / 1048576.0)


def _format_speed(bps):
    if not bps or bps <= 0:
        return "0 B/s"
    if bps < 1024:
        return "%d B/s" % int(bps)
    if bps < 1048576:
        return "%.1f KB/s" % (bps / 1024.0)
    return "%.2f MB/s" % (bps / 1048576.0)


def _download_dir():
    for base in ("E:\\Downloads", "C:\\Data\\Downloads", "E:\\Others", "C:\\Data"):
        drive = base[:3]
        if os.path.exists(drive):
            try:
                if not os.path.isdir(base):
                    os.makedirs(base)
                return base
            except Exception:
                pass
    return "C:\\Data"


MAX_HISTORY_ITEMS = 100
DEFAULT_MAX_CONCURRENT_DL = 2
DEFAULT_DL_THREADS = 2
MAX_DL_THREADS = 8
MIN_MT_BYTES = 65536


def _data_file_path(filename):
    for d in ("E:\\data\\python", "C:\\Data\\python", "C:\\Data"):
        if os.path.exists(d[:3]):
            try:
                if not os.path.isdir(d):
                    os.makedirs(d)
                return d + "\\" + filename
            except Exception:
                pass
    return filename


def _bookmarks_path():
    return _data_file_path("pybrowser_bookmarks.txt")


def _load_kv_pairs(filename):
    path = _data_file_path(filename)
    items = []
    if not os.path.exists(path):
        return items
    try:
        fh = open(path, "rb")
        try:
            raw = fh.read()
        finally:
            fh.close()
        for ln in raw.splitlines():
            ln = ln.strip()
            if not ln or ln[:1] == "#":
                continue
            if ln.find("\t") >= 0:
                left, right = ln.split("\t", 1)
                left_u = to_unicode(left.strip(), "utf-8")
                right_s = right.strip()
                if right_s:
                    items.append((left_u or to_unicode(right_s, "utf-8"), right_s))
    except Exception:
        return []
    return items


def _save_kv_pairs(filename, pairs):
    path = _data_file_path(filename)
    lines = []
    for left, right in pairs:
        l_s = _as_bytes(left).replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
        r_s = _as_bytes(right).replace("\t", "").replace("\r", "").replace("\n", "").strip()
        if r_s:
            lines.append("%s\t%s\n" % (l_s or r_s, r_s))
    try:
        fh = open(path, "wb")
        try:
            fh.write("".join(lines))
        finally:
            fh.close()
        return 1
    except Exception:
        return 0


def load_bookmarks():
    items = _load_kv_pairs("pybrowser_bookmarks.txt")
    return items or list(DEFAULT_BOOKMARKS)


def save_bookmarks(bookmarks):
    return _save_kv_pairs("pybrowser_bookmarks.txt", bookmarks)


def load_visit_history():
    return _load_kv_pairs("pybrowser_history.txt")[:MAX_HISTORY_ITEMS]


def save_visit_history(entries):
    return _save_kv_pairs("pybrowser_history.txt", entries[:MAX_HISTORY_ITEMS])


def load_settings():
    res = {"max_concurrent_dl": DEFAULT_MAX_CONCURRENT_DL, "dl_threads": DEFAULT_DL_THREADS}
    for k, v in _load_kv_pairs("pybrowser_settings.txt"):
        if k == u"max_concurrent_dl":
            try:
                val = int(v)
                if 0 <= val <= 20:
                    res["max_concurrent_dl"] = val
            except Exception:
                pass
        elif k == u"dl_threads":
            try:
                val = int(v)
                if 1 <= val <= MAX_DL_THREADS:
                    res["dl_threads"] = val
            except Exception:
                pass
    return res


def save_settings(max_dl, dl_threads):
    return _save_kv_pairs("pybrowser_settings.txt", [
        (u"max_concurrent_dl", str(int(max_dl))),
        (u"dl_threads", str(max(1, min(MAX_DL_THREADS, int(dl_threads))))),
    ])


def load_max_dl():
    return load_settings()["max_concurrent_dl"]


def save_max_dl(val):
    st = load_settings()
    return save_settings(val, st["dl_threads"])


def http_open(url, proxy_host=PROXY_HOST, proxy_port=PROXY_PORT, accept_gzip=1, method="GET", post_data=None):
    """Open URL through proxy, follow up to 5 HTTP redirects, return (sock, status, headers, initial_body, final_url)."""
    cur_url = _unwrap_ddg_url(_as_bytes(url))
    cur_method = (method or "GET").upper()
    cur_body = post_data
    hops = 0
    while hops < 5:
        hops = hops + 1
        scheme, netloc, _path = url_split(cur_url)
        if not scheme:
            scheme = "http"
            cur_url = "http://" + cur_url
        if not netloc:
            raise ValueError("Invalid URL: %s" % cur_url)

        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            try:
                s.settimeout(TIMEOUT_S)
            except Exception:
                pass
            s.connect((proxy_host, int(proxy_port)))
            enc_hdr = "identity"
            if accept_gzip and zlib is not None:
                enc_hdr = "gzip, identity"
            extra_hdrs = ""
            if cur_method == "POST" and cur_body is not None:
                body_b = _as_bytes(cur_body)
                extra_hdrs = (
                    "Content-Type: application/x-www-form-urlencoded\r\n"
                    "Content-Length: %d\r\n" % len(body_b)
                )
            else:
                body_b = ""
            req = (
                "%s %s HTTP/1.0\r\n"
                "Host: %s\r\n"
                "User-Agent: Mozilla/5.0 (SymbianOS/9.4; U; Nokia5233) PyBrowser/1.2\r\n"
                "Accept: text/html, application/xhtml+xml, */*;q=0.8\r\n"
                "Accept-Encoding: %s\r\n"
                "%s"
                "Proxy-Connection: close\r\n"
                "Connection: close\r\n\r\n"
                % (cur_method, cur_url, netloc, enc_hdr, extra_hdrs)
            )
            s.sendall(req)
            if body_b:
                s.sendall(body_b)

            buf = []
            buf_len = 0
            got_head = 0
            raw_head = ""
            rest = ""
            while buf_len < 32768:
                blk = s.recv(4096)
                if not blk:
                    break
                buf.append(blk)
                buf_len = buf_len + len(blk)
                joined = "".join(buf)
                sep = joined.find("\r\n\r\n")
                sep_len = 4
                if sep < 0:
                    sep = joined.find("\n\n")
                    sep_len = 2
                if sep >= 0:
                    got_head = 1
                    raw_head = joined[:sep]
                    rest = joined[sep + sep_len:]
                    break

            if not got_head:
                return s, 200, {}, "".join(buf), cur_url

            status, headers = _parse_headers(raw_head)
            if status in (301, 302, 303, 307, 308):
                loc = headers.get("location")
                if loc:
                    try:
                        s.close()
                    except Exception:
                        pass
                    cur_url = _unwrap_ddg_url(url_join(cur_url, loc))
                    if status in (301, 302, 303):
                        cur_method = "GET"
                        cur_body = None
                    continue
            return s, status, headers, rest, cur_url
        except Exception:
            try:
                s.close()
            except Exception:
                pass
            raise

    raise IOError("Too many redirects")


def read_body_bytes(sock, headers, rest, max_bytes=MAX_PAGE_BYTES):
    clen = None
    if headers.get("content-length"):
        try:
            clen = int(headers.get("content-length"))
        except Exception:
            clen = None
    chunked = headers.get("transfer-encoding", "").lower().find("chunked") >= 0

    buf = [rest]
    buf_len = len(rest)
    chunked_body = None

    while buf_len < max_bytes:
        if clen is not None and buf_len >= clen:
            break
        if chunked:
            dec, done = _decode_chunked("".join(buf))
            if done:
                chunked_body = dec
                break
        try:
            blk = sock.recv(8192)
        except Exception, e:
            if buf_len > 0:
                break
            raise e
        if not blk:
            break
        buf.append(blk)
        buf_len = buf_len + len(blk)

    if chunked:
        if chunked_body is not None:
            body = chunked_body
        else:
            body, _done = _decode_chunked("".join(buf))
    else:
        body = "".join(buf)
        if clen is not None and len(body) > clen:
            body = body[:clen]

    if headers.get("content-encoding", "").lower().find("gzip") >= 0 or body[:2] == "\x1f\x8b":
        body = gunzip_bytes(body)
    return body


def _log_crash(where):
    try:
        path = "E:\\data\\python\\pybrowser_crash.log"
        if not os.path.exists("E:\\"):
            path = "C:\\Data\\pybrowser_crash.log"
        msg = "=== %s ===\n" % where
        if traceback is not None:
            import StringIO
            sio = StringIO.StringIO()
            traceback.print_exc(file=sio)
            msg = msg + sio.getvalue() + "\n"
        else:
            msg = msg + str(sys.exc_info()[1]) + "\n"
        fh = open(path, "ab")
        try:
            fh.write(msg)
        finally:
            fh.close()
    except Exception:
        pass


def _unique_download_path(fname):
    ddir = _download_dir()
    path = ddir + "\\" + fname
    dot = path.rfind(".")
    slash = path.rfind("\\")
    if dot > slash:
        base = path[:dot]
        ext = path[dot:]
    else:
        base = path
        ext = ""
    n = 1
    while os.path.exists(path):
        path = "%s_(%d)%s" % (base, n, ext)
        n = n + 1
    return path


class _ChunkDecoder:
    def __init__(self):
        self.mode = "size"
        self.buf = ""
        self.rem = 0
        self.done = 0

    def feed(self, data):
        out = []
        self.buf = self.buf + data
        while not self.done and self.buf:
            if self.mode == "size":
                nl = self.buf.find("\r\n")
                if nl < 0:
                    break
                line = self.buf[:nl].split(";", 1)[0].strip()
                self.buf = self.buf[nl + 2:]
                if not line:
                    continue
                try:
                    sz = int(line, 16)
                except Exception:
                    self.done = 1
                    break
                if sz == 0:
                    self.done = 1
                    break
                self.rem = sz
                self.mode = "data"
            elif self.mode == "data":
                take = min(self.rem, len(self.buf))
                if take > 0:
                    out.append(self.buf[:take])
                    self.buf = self.buf[take:]
                    self.rem = self.rem - take
                if self.rem == 0:
                    self.mode = "crlf"
            else:
                if len(self.buf) < 2:
                    break
                if self.buf[:2] == "\r\n":
                    self.buf = self.buf[2:]
                self.mode = "size"
        return "".join(out)


class _DlPart:
    """One non-blocking HTTP Range segment for multithreaded BgDownload."""

    def __init__(self, parent, part_idx, url, proxy_host, proxy_port, start_byte, end_byte, path):
        self.parent = parent
        self.part_idx = part_idx
        self.cur_url = _unwrap_ddg_url(_as_bytes(url))
        self.proxy_host = proxy_host
        self.proxy_port = int(proxy_port)
        self.start_byte = int(start_byte)
        self.end_byte = int(end_byte)
        self.path = path
        self.written = 0
        self.state = "paused"
        self.sock = None
        self.fh = None
        self.head_buf = ""
        self.hops = 0
        self.retries = 0
        self.retry_at = 0.0
        self._conn_gen = 0
        self.nb_mode = parent.nb_mode
        self.err = ""

    def target_len(self):
        return max(0, (self.end_byte - self.start_byte) + 1)

    def _close_io(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        if self.fh is not None:
            try:
                self.fh.close()
            except Exception:
                pass
            self.fh = None

    def _fail(self, msg):
        self._close_io()
        if self.retries < MAX_PART_RETRIES and self.parent.state not in ("cancelled", "paused", "done", "error"):
            self.retries = self.retries + 1
            self.hops = 0
            self.err = str(msg)
            self.retry_at = time.time() + min(8.0, 1.5 * self.retries)
            self.state = "retrying"
            return
        self.err = str(msg)
        self.state = "error"
        if not self.nb_mode:
            self.parent._sync_parts()

    def _finish(self):
        self._close_io()
        self.state = "done"
        if not self.nb_mode:
            self.parent._sync_parts()

    def pause(self):
        if self.state in ("done", "cancelled"):
            return
        self._conn_gen = self._conn_gen + 1
        self.retry_at = 0.0
        self.state = "paused"
        self._close_io()

    def cancel(self):
        self._conn_gen = self._conn_gen + 1
        self.retry_at = 0.0
        self.state = "cancelled"
        self._close_io()

    def adopt_open(self, sock, cur_url, rest):
        self._conn_gen = self._conn_gen + 1
        self.cur_url = cur_url
        self.sock = sock
        self.nb_mode = (select is not None) and hasattr(sock, "settimeout")
        if self.nb_mode:
            try:
                self.sock.setblocking(0)
            except Exception:
                pass
        self.fh = open(self.path, "wb", 65536)
        self.written = 0
        self.state = "downloading"
        if rest:
            self._write_chunk(rest)
        if self.state == "downloading":
            if self.written >= self.target_len():
                self._finish()
            else:
                self._schedule_next_recv()

    def resume(self):
        if self.path and os.path.exists(self.path):
            try:
                self.written = os.path.getsize(self.path)
            except Exception:
                pass
        else:
            self.written = 0
        if self.written >= self.target_len():
            self.written = self.target_len()
            self._finish()
            return
        self.hops = 0
        self.err = ""
        self._start_hop()

    def _start_hop(self):
        if self.state in ("cancelled", "done") or self.parent.state in ("cancelled", "paused", "done", "error"):
            return
        self._conn_gen = self._conn_gen + 1
        gen = self._conn_gen
        self.hops = self.hops + 1
        if self.hops > 5:
            self._fail("Too many redirects")
            return
        self.head_buf = ""
        self.state = "connecting"
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.nb_mode = (select is not None) and hasattr(self.sock, "settimeout")
            if self.nb_mode:
                self.sock.setblocking(0)
                try:
                    self.sock.connect((self.proxy_host, self.proxy_port))
                    self._on_conn(None, gen)
                except Exception, ce:
                    err_no = 0
                    try:
                        err_no = ce.args[0]
                    except Exception:
                        pass
                    if err_no not in (11, 35, 36, 115, 10035, 10036):
                        self._fail(ce)
            else:
                self.sock.connect((self.proxy_host, self.proxy_port), lambda e=None, g=gen: self._on_conn(e, g))
        except Exception, e:
            self._fail(e)

    def _schedule_next_recv(self):
        if not self.nb_mode and self.sock is not None and self.state in ("headers", "downloading"):
            gen = self._conn_gen
            self.sock.recv(32768, 0, lambda d, g=gen: self._on_recv(d, g))

    def poll_step(self):
        if not self.nb_mode or self.sock is None or select is None:
            return
        if self.state not in ("connecting", "headers", "downloading"):
            return
        try:
            if self.state == "connecting":
                _r, w, _x = select.select([], [self.sock], [], 0)
                if w:
                    err = 0
                    try:
                        err = self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    except Exception:
                        err = 0
                    if err:
                        self._fail("Connect error %d" % err)
                    else:
                        self._on_conn(None)
                return
            loops = 0
            while loops < 24 and self.state in ("headers", "downloading") and self.sock is not None:
                loops = loops + 1
                r, _w, _x = select.select([self.sock], [], [], 0)
                if not r:
                    break
                try:
                    blk = self.sock.recv(32768)
                except Exception, rexc:
                    err_no = 0
                    try:
                        err_no = rexc.args[0]
                    except Exception:
                        pass
                    if err_no in (11, 35, 10035):
                        break
                    self._fail(rexc)
                    break
                self._on_recv(blk)
                if not blk:
                    break
        except Exception, e:
            self._fail(e)

    def _on_conn(self, err=None, gen=None):
        if (gen is not None and gen != self._conn_gen) or self.state in ("cancelled", "paused", "done", "error"):
            return
        if err:
            self._fail("Connect error: %s" % str(err))
            return
        try:
            _sch, netloc, _p = url_split(self.cur_url)
            cur_pos = self.start_byte + self.written
            range_hdr = "Range: bytes=%d-%d\r\n" % (cur_pos, self.end_byte)
            req = (
                "GET %s HTTP/1.0\r\n"
                "Host: %s\r\n"
                "User-Agent: Mozilla/5.0 (SymbianOS/9.4; U; Nokia5233) PyBrowser/1.4\r\n"
                "Accept: */*\r\n"
                "Accept-Encoding: identity\r\n"
                "%s"
                "Proxy-Connection: close\r\n"
                "Connection: close\r\n\r\n"
                % (self.cur_url, netloc, range_hdr)
            )
            self.sock.sendall(req)
            self.state = "headers"
            self._schedule_next_recv()
        except Exception, e:
            self._fail(e)

    def _write_chunk(self, blk):
        need = self.target_len() - self.written
        if need <= 0:
            self._finish()
            return
        if len(blk) > need:
            blk = blk[:need]
        if blk and self.fh is not None:
            self.fh.write(blk)
            self.written = self.written + len(blk)
        if self.written >= self.target_len():
            self._finish()

    def _begin_body(self, status, headers, rest):
        if status in (301, 302, 303, 307, 308):
            loc = headers.get("location")
            if loc:
                self._close_io()
                self.cur_url = _unwrap_ddg_url(url_join(self.cur_url, loc))
                self._start_hop()
                return
        if status >= 400:
            self._fail("HTTP %d" % status)
            return
        expected_start = self.start_byte + self.written
        cr_start, _cr_end, _cr_tot = _parse_content_range(headers.get("content-range", ""))
        if self.part_idx > 0:
            if status != 206 or cr_start != expected_start:
                self._close_io()
                self.parent._on_part_no_range(self)
                return
        elif self.written > 0:
            if status != 206 or cr_start != expected_start:
                if status == 200 or cr_start == 0:
                    self.written = 0
                else:
                    self._close_io()
                    self.parent._on_part_no_range(self)
                    return
        if self.written > 0 and status == 206 and cr_start == expected_start and self.path and os.path.exists(self.path):
            self.fh = open(self.path, "ab", 65536)
        else:
            self.written = 0
            self.fh = open(self.path, "wb", 65536)
        self.retries = 0
        self.retry_at = 0.0
        self.state = "downloading"
        if rest:
            self._write_chunk(rest)
        if self.state == "downloading":
            self._schedule_next_recv()

    def _on_recv(self, data, gen=None):
        if (gen is not None and gen != self._conn_gen) or self.state in ("cancelled", "paused", "done", "error"):
            return
        try:
            if isinstance(data, tuple) or data == "":
                if self.state == "downloading":
                    if self.written >= self.target_len():
                        self._finish()
                    else:
                        self._fail("Part #%d short read" % (self.part_idx + 1))
                else:
                    if self.head_buf:
                        st, hdrs = _parse_headers(self.head_buf)
                        self._begin_body(st, hdrs, "")
                    else:
                        self._fail("Part #%d closed" % (self.part_idx + 1))
                return
            if self.state == "headers":
                self.head_buf = self.head_buf + data
                sep = self.head_buf.find("\r\n\r\n")
                sep_len = 4
                if sep < 0:
                    sep = self.head_buf.find("\n\n")
                    sep_len = 2
                if sep >= 0:
                    raw_head = self.head_buf[:sep]
                    rest = self.head_buf[sep + sep_len:]
                    self.head_buf = ""
                    st, hdrs = _parse_headers(raw_head)
                    self._begin_body(st, hdrs, rest)
                    return
                if len(self.head_buf) > 32768:
                    self._fail("Header too large")
                    return
                self._schedule_next_recv()
                return
            if self.state == "downloading":
                self._write_chunk(data)
                if self.state == "downloading":
                    self._schedule_next_recv()
        except Exception, e:
            self._fail(e)


class BgDownload:
    def __init__(self, dl_id, url, proxy_host, proxy_port, auto_open=0, dl_threads=1):
        self.id = dl_id
        self.orig_url = _as_bytes(url)
        self.cur_url = _unwrap_ddg_url(self.orig_url)
        self.proxy_host = proxy_host
        self.proxy_port = int(proxy_port)
        self.auto_open = auto_open
        self.dl_threads = max(1, min(MAX_DL_THREADS, int(dl_threads)))
        self.mt_count = 1
        self.parts = []

        self.state = "connecting"
        self.nb_mode = (select is not None) and hasattr(socket, "has_ipv6")
        try:
            tmp_s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.nb_mode = (select is not None) and hasattr(tmp_s, "settimeout")
            tmp_s.close()
        except Exception:
            pass
        self.notified = 0
        self.hops = 0
        self._conn_gen = 0
        self.sock = None
        self.head_buf = ""
        self.status = 0
        self.headers = {}
        self.clen = None
        self.chunked = 0
        self.chunk_dec = None

        self.fh = None
        self.path = ""
        self.fname = _guess_filename(self.cur_url, {})
        self.written = 0
        self.resume_from = 0
        self.can_resume = 0
        self.speed_bps = 0.0
        self._spd_t = time.time()
        self._spd_bytes = 0
        self.mem_mode = 0
        self.mem_chunks = []
        self.max_mem = MAX_IMAGE_BYTES
        self.auto_retries = 0
        self.retry_at = 0.0
        self.err = ""

    def progress_str(self):
        if self.state == "queued":
            return u"Queued (waiting slot)"
        if self.state == "connecting":
            return u"Connecting..."
        if self.state == "headers":
            return u"Waiting / transcoding..."
        if self.state == "paused":
            if self.clen:
                pct = min(100, int((self.written * 100.0) / max(1, self.clen)))
                return u"Paused %d%% (%s / %s)" % (
                    pct,
                    to_unicode(_format_size(self.written), "utf-8"),
                    to_unicode(_format_size(self.clen), "utf-8"),
                )
            return u"Paused (%s)" % to_unicode(_format_size(self.written), "utf-8")
        if self.state == "downloading":
            spd = to_unicode(_format_speed(self.speed_bps), "utf-8")
            if self.clen:
                pct = min(100, int((self.written * 100.0) / max(1, self.clen)))
                return u"%d%% (%s / %s) %s" % (
                    pct,
                    to_unicode(_format_size(self.written), "utf-8"),
                    to_unicode(_format_size(self.clen), "utf-8"),
                    spd,
                )
            return u"%s (%s)" % (to_unicode(_format_size(self.written), "utf-8"), spd)
        if self.state == "retrying":
            rem_s = max(0, int(self.retry_at - time.time()))
            if self.clen:
                pct = min(100, int((self.written * 100.0) / max(1, self.clen)))
                return u"Retry %d/%d (%ds) %d%%" % (self.auto_retries, MAX_AUTO_RESUME_RETRIES, rem_s, pct)
            return u"Retry %d/%d (%ds)" % (self.auto_retries, MAX_AUTO_RESUME_RETRIES, rem_s)
        if self.state == "done":
            return u"Done (%s)" % to_unicode(_format_size(self.written), "utf-8")
        if self.state == "cancelled":
            return u"Cancelled"
        return u"Error: %s" % to_unicode(self.err[:30], "utf-8")

    def short_badge(self):
        if self.state in ("connecting", "headers"):
            return u"DL%d:..." % self.id
        if self.state == "retrying":
            if self.clen:
                pct = min(100, int((self.written * 100.0) / max(1, self.clen)))
                return u"DL%d:R%d%%" % (self.id, pct)
            return u"DL%d:Retry" % self.id
        if self.state == "downloading":
            if self.clen:
                pct = min(100, int((self.written * 100.0) / max(1, self.clen)))
                return u"DL%d:%d%%" % (self.id, pct)
            return u"DL%d:%s" % (self.id, to_unicode(_format_size(self.written), "utf-8").replace(u" ", u""))
        return u""

    def _cleanup_parts(self):
        for p in self.parts:
            p.cancel()
            if p.path and os.path.exists(p.path):
                try:
                    os.remove(p.path)
                except Exception:
                    pass
        self.parts = []
        self.mt_count = 1

    def _close_io(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        if self.fh is not None:
            try:
                self.fh.close()
            except Exception:
                pass
            self.fh = None
        for p in self.parts:
            p._close_io()

    def _fail(self, msg):
        self._close_io()
        self.speed_bps = 0.0
        self.err = str(msg)
        if (not self.mem_mode and self.can_resume and self.written > 0
                and self.auto_retries < MAX_AUTO_RESUME_RETRIES):
            self.auto_retries = self.auto_retries + 1
            self.retry_at = time.time() + min(10.0, 2.0 * self.auto_retries)
            self.state = "retrying"
            return
        self.state = "error"

    def _finish(self):
        self._close_io()
        self.speed_bps = 0.0
        self.retry_at = 0.0
        self.state = "done"

    def pause(self):
        if self.state not in ("connecting", "headers", "downloading", "retrying"):
            return
        self._conn_gen = self._conn_gen + 1
        self.retry_at = 0.0
        self.state = "paused"
        self.speed_bps = 0.0
        self.notified = 0
        for p in self.parts:
            p.pause()
        self._close_io()

    def resume(self):
        if self.state not in ("paused", "error", "cancelled", "queued", "retrying"):
            return
        if self.state != "retrying":
            self.auto_retries = 0
        self.retry_at = 0.0
        self.hops = 0
        self.err = ""
        self.notified = 0
        self.speed_bps = 0.0
        if self.parts:
            tot = 0
            for p in self.parts:
                if p.path and os.path.exists(p.path):
                    try:
                        p.written = min(p.target_len(), os.path.getsize(p.path))
                    except Exception:
                        pass
                tot = tot + p.written
            self.written = tot
            self._spd_t = time.time()
            self._spd_bytes = self.written
            self.state = "downloading"
            for p in self.parts:
                if p.written >= p.target_len():
                    p.state = "done"
                else:
                    p.retries = 0
                    p.resume()
            self._sync_parts()
            return
        if self.path and os.path.exists(self.path) and self.written > 0:
            try:
                self.written = os.path.getsize(self.path)
            except Exception:
                pass
            self.resume_from = self.written
        else:
            self.written = 0
            self.resume_from = 0
        self._spd_t = time.time()
        self._spd_bytes = self.resume_from
        self.state = "connecting"
        self._start_hop()

    def cancel(self):
        self._conn_gen = self._conn_gen + 1
        self.retry_at = 0.0
        self.state = "cancelled"
        self.speed_bps = 0.0
        self.notified = 1
        self._cleanup_parts()
        self._close_io()

    def update_speed_idle(self, now):
        if self.state == "downloading" and (now - self._spd_t) >= 1.5:
            dt = now - self._spd_t
            delta = self.written - self._spd_bytes
            if delta <= 0:
                self.speed_bps = 0.0
            else:
                self.speed_bps = delta * 1.0 / dt
            self._spd_t = now
            self._spd_bytes = self.written

    def start(self):
        self._spd_t = time.time()
        self._spd_bytes = 0
        self._start_hop()

    def adopt(self, sock, status, headers, rest, final_url):
        self._conn_gen = self._conn_gen + 1
        self.cur_url = final_url
        self.sock = sock
        self.nb_mode = (select is not None) and hasattr(sock, "settimeout")
        if self.nb_mode:
            try:
                self.sock.setblocking(0)
            except Exception:
                pass
        self._begin_body(status, headers, rest)

    def _start_hop(self):
        if self.state in ("cancelled", "paused", "done", "error"):
            return
        self._conn_gen = self._conn_gen + 1
        gen = self._conn_gen
        self.hops = self.hops + 1
        if self.hops > 5:
            self._fail("Too many redirects")
            return
        scheme, netloc, _p = url_split(self.cur_url)
        if not scheme:
            self.cur_url = "http://" + self.cur_url
            scheme, netloc, _p = url_split(self.cur_url)
        if not netloc:
            self._fail("Invalid URL")
            return
        self.head_buf = ""
        self.state = "connecting"
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.nb_mode = (select is not None) and hasattr(self.sock, "settimeout")
            if self.nb_mode:
                self.sock.setblocking(0)
                try:
                    self.sock.connect((self.proxy_host, self.proxy_port))
                    self._on_conn(None, gen)
                except Exception, ce:
                    err_no = 0
                    try:
                        err_no = ce.args[0]
                    except Exception:
                        pass
                    # Symbian OpenC EINPROGRESS=36, Linux EINPROGRESS=115, EWOULDBLOCK=11/35/10035
                    if err_no in (11, 35, 36, 115, 10035, 10036):
                        pass
                    else:
                        self._fail(ce)
            else:
                self.sock.connect((self.proxy_host, self.proxy_port), lambda e=None, g=gen: self._on_conn(e, g))
        except Exception, e:
            self._fail(e)

    def _schedule_next_recv(self):
        if not self.nb_mode and self.sock is not None and self.state in ("headers", "downloading"):
            gen = self._conn_gen
            self.sock.recv(32768, 0, lambda d, g=gen: self._on_recv(d, g))

    def _on_part_no_range(self, bad_part):
        if self.state in ("cancelled", "paused", "done", "error") or not self.parts:
            return
        p0 = self.parts[0]
        can_keep_p0 = (p0.state in ("connecting", "headers", "downloading") and p0.sock is not None)
        for p in self.parts[1:]:
            p.cancel()
            if p.path and os.path.exists(p.path):
                try:
                    os.remove(p.path)
                except Exception:
                    pass
        if can_keep_p0:
            self.parts = [p0]
            self.mt_count = 1
            p0.end_byte = max(0, (self.clen or 1) - 1)
        else:
            self._cleanup_parts()
            self.dl_threads = 1
            self.resume_from = 0
            self.written = 0
            if self.path and os.path.exists(self.path):
                try:
                    os.remove(self.path)
                except Exception:
                    pass
            self.hops = 0
            self._start_hop()

    def _merge_parts(self):
        try:
            out = open(self.path, "wb", 65536)
            total = 0
            try:
                for p in self.parts:
                    if p.path and os.path.exists(p.path):
                        pf = open(p.path, "rb", 65536)
                        try:
                            while 1:
                                blk = pf.read(65536)
                                if not blk:
                                    break
                                out.write(blk)
                                total = total + len(blk)
                        finally:
                            pf.close()
                        try:
                            os.remove(p.path)
                        except Exception:
                            pass
            finally:
                out.close()
            self.parts = []
            self.written = total
            self._finish()
        except Exception, me:
            self._fail("Merge: %s" % str(me))

    def _sync_parts(self):
        if not self.parts or self.state != "downloading":
            return
        now = time.time()
        tot = 0
        done_cnt = 0
        err_msg = ""
        for p in self.parts:
            if p.state == "retrying" and now >= p.retry_at:
                p.resume()
            tot = tot + p.written
            if p.state == "done":
                done_cnt = done_cnt + 1
            elif p.state == "error" and not err_msg:
                err_msg = p.err or ("Part #%d error" % (p.part_idx + 1))
        self.written = tot
        dt = now - self._spd_t
        if dt >= 0.45:
            inst = (self.written - self._spd_bytes) * 1.0 / dt
            if self.speed_bps > 0:
                self.speed_bps = 0.5 * self.speed_bps + 0.5 * inst
            else:
                self.speed_bps = inst
            self._spd_t = now
            self._spd_bytes = self.written
        if err_msg:
            for p in self.parts:
                if p.state in ("connecting", "headers", "downloading", "retrying"):
                    p.pause()
            self._fail(err_msg)
            return
        if done_cnt == len(self.parts):
            self._merge_parts()

    def poll_step(self):
        if self.parts:
            if self.state == "downloading":
                for p in list(self.parts):
                    if p.nb_mode and p.state in ("connecting", "headers", "downloading"):
                        p.poll_step()
                self._sync_parts()
            return
        if not self.nb_mode or self.sock is None or select is None:
            return
        if self.state not in ("connecting", "headers", "downloading"):
            return
        try:
            if self.state == "connecting":
                _r, w, _x = select.select([], [self.sock], [], 0)
                if w:
                    err = 0
                    try:
                        err = self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    except Exception:
                        err = 0
                    if err:
                        self._fail("Connect error %d" % err)
                    else:
                        self._on_conn(None)
                return
            loops = 0
            while loops < 24 and self.state in ("headers", "downloading") and self.sock is not None:
                loops = loops + 1
                r, _w, _x = select.select([self.sock], [], [], 0)
                if not r:
                    break
                try:
                    blk = self.sock.recv(32768)
                except Exception, rexc:
                    err_no = 0
                    try:
                        err_no = rexc.args[0]
                    except Exception:
                        pass
                    if err_no in (11, 35, 10035):
                        break
                    self._fail(rexc)
                    break
                self._on_recv(blk)
                if not blk:
                    break
        except Exception, e:
            self._fail(e)

    def _on_conn(self, err=None, gen=None):
        if (gen is not None and gen != self._conn_gen) or self.state in ("cancelled", "paused", "done", "error"):
            return
        if err:
            self._fail("Connect error: %s" % str(err))
            return
        try:
            _sch, netloc, _p = url_split(self.cur_url)
            range_hdr = ""
            if self.resume_from > 0:
                range_hdr = "Range: bytes=%d-\r\n" % self.resume_from
            req = (
                "GET %s HTTP/1.0\r\n"
                "Host: %s\r\n"
                "User-Agent: Mozilla/5.0 (SymbianOS/9.4; U; Nokia5233) PyBrowser/1.4\r\n"
                "Accept: */*\r\n"
                "Accept-Encoding: identity\r\n"
                "%s"
                "Proxy-Connection: close\r\n"
                "Connection: close\r\n\r\n"
                % (self.cur_url, netloc, range_hdr)
            )
            self.sock.sendall(req)
            self.state = "headers"
            self._schedule_next_recv()
        except Exception, e:
            self._fail(e)

    def _begin_body(self, status, headers, rest):
        self.status = status
        self.headers = headers
        if status in (301, 302, 303, 307, 308):
            loc = headers.get("location")
            if loc:
                try:
                    self.sock.close()
                except Exception:
                    pass
                self.sock = None
                self.cur_url = _unwrap_ddg_url(url_join(self.cur_url, loc))
                self._start_hop()
                return
        if status >= 400:
            self._fail("HTTP %d" % status)
            return

        body_clen = None
        if headers.get("content-length"):
            try:
                body_clen = int(headers.get("content-length"))
            except Exception:
                body_clen = None
        self.chunked = headers.get("transfer-encoding", "").lower().find("chunked") >= 0
        self.chunk_dec = self.chunked and _ChunkDecoder() or None
        ar = headers.get("accept-ranges", "").lower()

        resumed_ok = 0
        cr_start, _cr_end, cr_tot = _parse_content_range(headers.get("content-range", ""))
        if self.mem_mode:
            if body_clen is not None and body_clen > self.max_mem:
                self._fail("too large")
                return
            self.clen = body_clen
            self.fh = None
            self.mem_chunks = []
            self.written = 0
            self.resume_from = 0
            self.can_resume = 0
        elif (self.resume_from > 0 and status == 206 and cr_start == self.resume_from
              and self.path and os.path.exists(self.path)):
            resumed_ok = 1
            if cr_tot is not None:
                self.clen = cr_tot
            elif body_clen is not None:
                self.clen = self.resume_from + body_clen
            self.fh = open(self.path, "ab", 65536)
            self.written = self.resume_from
            self.can_resume = 1
        else:
            if not self.path:
                self.fname = _guess_filename(self.cur_url, headers)
                self.path = _unique_download_path(self.fname)
            if cr_tot is not None and status == 206:
                self.clen = cr_tot
            else:
                self.clen = body_clen
            if self.resume_from > 0 and (status == 200 or cr_start == 0):
                # Server ignored our Range resume offset; disable further Range auto-resume on this job.
                self.can_resume = 0
            else:
                self.can_resume = (ar.find("bytes") >= 0) or (body_clen is not None and not self.chunked)
            can_split = (
                self.dl_threads > 1
                and self.resume_from == 0
                and body_clen is not None
                and body_clen >= MIN_MT_BYTES
                and not self.chunked
                and ar != "none"
                and self.can_resume
            )
            if can_split:
                # SymbioLink caps total concurrent phone channels at 4 (MAX_CHANNELS = 4).
                k = min(self.dl_threads, 4, max(1, int(body_clen / 32768)))
                if k > 1:
                    self._spd_t = time.time()
                    self._spd_bytes = 0
                    self.speed_bps = 0.0
                    self.written = 0
                    self.resume_from = 0
                    self.can_resume = 1
                    self.mt_count = k
                    self.state = "downloading"
                    step = int(body_clen / k)
                    self.parts = []
                    i = 0
                    while i < k:
                        sb = i * step
                        eb = (i == k - 1) and (body_clen - 1) or ((i + 1) * step - 1)
                        ppath = "%s.p%d" % (self.path, i)
                        self.parts.append(_DlPart(self, i, self.cur_url, self.proxy_host, self.proxy_port, sb, eb, ppath))
                        i = i + 1
                    primary_sock = self.sock
                    self.sock = None
                    self.fh = None
                    self.parts[0].adopt_open(primary_sock, self.cur_url, rest)
                    j = 1
                    while j < k:
                        self.parts[j].resume()
                        j = j + 1
                    self._sync_parts()
                    return
            self.fh = open(self.path, "wb", 65536)
            self.written = 0
            self.resume_from = 0

        self._spd_t = time.time()
        self._spd_bytes = self.written
        self.speed_bps = 0.0
        self.state = "downloading"
        if rest:
            self._write_body_chunk(rest)
        if self.state == "downloading":
            limit = self.mem_mode and self.max_mem or MAX_DOWNLOAD_BYTES
            if self.written >= limit or (self.clen is not None and self.written >= self.clen) or (self.chunk_dec is not None and self.chunk_dec.done):
                self._finish()
                return
            self._schedule_next_recv()

    def _write_body_chunk(self, blk):
        out_blk = ""
        if self.chunk_dec is not None:
            dec = self.chunk_dec.feed(blk)
            if dec:
                out_blk = dec
        else:
            if self.clen is not None and self.written + len(blk) > self.clen:
                blk = blk[:self.clen - self.written]
            if blk:
                out_blk = blk
        if out_blk:
            if self.mem_mode:
                if self.written + len(out_blk) > self.max_mem:
                    out_blk = out_blk[:max(0, self.max_mem - self.written)]
                if out_blk:
                    self.mem_chunks.append(out_blk)
                    self.written = self.written + len(out_blk)
            else:
                self.fh.write(out_blk)
                self.written = self.written + len(out_blk)
        now = time.time()
        dt = now - self._spd_t
        if dt >= 0.45:
            inst = (self.written - self._spd_bytes) * 1.0 / dt
            if self.speed_bps > 0:
                self.speed_bps = 0.5 * self.speed_bps + 0.5 * inst
            else:
                self.speed_bps = inst
            self._spd_t = now
            self._spd_bytes = self.written

    def _on_recv(self, data, gen=None):
        if (gen is not None and gen != self._conn_gen) or self.state in ("cancelled", "paused", "done", "error"):
            return
        try:
            if isinstance(data, tuple) or data == "":
                if self.state == "downloading":
                    if self.clen is not None and self.written < self.clen:
                        self._fail("Short read %s/%s" % (_format_size(self.written), _format_size(self.clen)))
                    elif self.written > 0 or self.clen == 0:
                        self._finish()
                    else:
                        self._fail("Empty response")
                else:
                    if self.head_buf:
                        st, hdrs = _parse_headers(self.head_buf)
                        self._begin_body(st, hdrs, "")
                        if self.state == "downloading":
                            self._finish()
                    else:
                        self._fail("Closed before headers")
                return

            if self.state == "headers":
                self.head_buf = self.head_buf + data
                sep = self.head_buf.find("\r\n\r\n")
                sep_len = 4
                if sep < 0:
                    sep = self.head_buf.find("\n\n")
                    sep_len = 2
                if sep >= 0:
                    raw_head = self.head_buf[:sep]
                    rest = self.head_buf[sep + sep_len:]
                    self.head_buf = ""
                    st, hdrs = _parse_headers(raw_head)
                    self._begin_body(st, hdrs, rest)
                    return
                if len(self.head_buf) > 32768:
                    self._fail("Header too large")
                    return
                self._schedule_next_recv()
                return

            if self.state == "downloading":
                self._write_body_chunk(data)
                limit = self.mem_mode and self.max_mem or MAX_DOWNLOAD_BYTES
                if self.written >= limit or (self.clen is not None and self.written >= self.clen) or (self.chunk_dec is not None and self.chunk_dec.done):
                    self._finish()
                    return
                self._schedule_next_recv()
        except Exception, e:
            self._fail(e)


class PyBrowser:
    def __init__(self):
        self.proxy_host = PROXY_HOST
        self.proxy_port = PROXY_PORT
        self.zoom_idx = DEFAULT_ZOOM_IDX
        self.fullscreen = 0
        self.bookmarks = load_bookmarks()
        self.visit_history = load_visit_history()
        st = load_settings()
        self.max_concurrent_dl = st["max_concurrent_dl"]
        self.dl_threads = st["dl_threads"]
        self.downloads = []
        self._dl_seq = 0
        self._dl_timer = e32.Ao_timer()
        self._dl_timer_on = 0
        self._dl_ui_ticks = 0
        self._quitting = 0
        self.canvas = None
        self.history = []
        self.hist_pos = -1
        self.cur_url = ""
        self.cur_title = u"PyBrowser"
        self.cur_items = []
        self.cur_links = []
        self.cur_forms = []
        self.images_enabled = 1
        self.page_imgs = {}
        self.img_url_cache = {}
        self.img_errors = {}
        self.page_gen = 0
        self._img_timer = e32.Ao_timer()
        self._img_timer_on = 0
        self._img_queue = []
        self._img_fetcher = None
        self.wrapped = []  # [(text_u, kind, payload, idx)]
        self.row_tops = []
        self.row_heights = []
        self.total_h = 0
        self.scroll_y = 0
        self.max_scroll = 0
        self.links_scroll_y = 0
        self.links_max_scroll = 0
        self.bm_scroll_y = 0
        self.bm_max_scroll = 0
        self.hist_view = 0
        self.hist_scroll_y = 0
        self.hist_max_scroll = 0
        self.dl_scroll_y = 0
        self.dl_max_scroll = 0
        self.status_msg = u""

        self.player_view = 0
        self.pl_url = ""
        self.pl_title = u"Media Player"
        self.pl_local_audio = ""
        self.pl_preset_idx = DEFAULT_STREAM_PRESET
        self.pl_vol_pct = 80
        self.pl_paused = 0
        self.pl_loading = 0
        self.pl_status = u""
        self.pl_total_ms = 0
        self.pl_total_segs = 0
        self.pl_cur_seg = 0
        self.pl_cur_data = None
        self.pl_prefetch_seg = -1
        self.pl_prefetch_data = None
        self.pl_cur_dl = None
        self.pl_prefetch_dl = None
        self.pl_snd = None
        self.pl_snd_unit = 0
        self.pl_snd_gen = 0
        self.pl_snd_ended = 0
        self.pl_snd_started = 0
        self.pl_vimg = None
        self.pl_vimg_size = (0, 0)
        self.pl_last_fidx = -1
        self.pl_seg_t0 = 0.0
        self.pl_pause_ms = 0
        self.pl_last_ui_ms = -1
        self._pl_timer = e32.Ao_timer()
        self._pl_timer_on = 0
        self._pl_jpg_path = ""
        self._pl_jpg_dir = ""
        self._pl_audio_dir = ""

        self.tab = 0
        self.lock = e32.Ao_lock()
        self.img = None
        self.canvas_w = 360
        self.canvas_h = 560
        self.header_h = 28
        self.toolbar_h = 46

        self.drag_active = 0
        self.drag_in_toolbar = 0
        self.drag_start_y = 0
        self.drag_last_y = 0
        self.drag_moved = 0

        try:
            appuifw.app.directional_pad = False
        except Exception:
            pass
        try:
            appuifw.app.orientation = "portrait"
        except Exception:
            pass
        appuifw.app.title = u"PyBrowser"
        appuifw.app.screen = "normal"

        self.canvas = appuifw.Canvas(
            redraw_callback=self.on_redraw,
            event_callback=self.on_canvas_event,
            resize_callback=self.on_resize,
        )

        appuifw.app.set_tabs([u"Page", u"Links", u"Bookmarks", u"Downloads"], self.on_tab)
        appuifw.app.exit_key_handler = self.on_back_or_exit
        self._set_menu()
        self._show_home()

    def _font_px(self):
        return ZOOM_LEVELS[self.zoom_idx]

    def _font_spec(self, bold=0):
        px = self._font_px()
        if bold and hasattr(appuifw, "STYLE_BOLD"):
            return ("normal", px, appuifw.STYLE_BOLD)
        return ("normal", px)

    def _line_h(self):
        return self._font_px() + 6

    def _set_menu(self):
        appuifw.app.menu = [
            (u"Fullscreen: Toggle", self.toggle_fullscreen),
            (u"Go to URL", self.ask_url),
            (u"Page Search / Form", self.ask_page_form),
            (u"Search web (DDG)", self.ask_search),
            (u"Bookmarks", (
                (u"Open Bookmarks tab", self.open_bookmarks_tab),
                (u"Bookmark current page", self.add_bookmark),
                (u"Add URL to bookmarks", self.add_custom_bookmark),
                (u"Rename bookmark", self.rename_bookmark),
                (u"Delete bookmark", self.delete_bookmark),
                (u"Reset default bookmarks", self.reset_bookmarks),
            )),
            (u"Home", self._show_home),
            (u"History", self.open_history_view),
            (u"Images: Toggle", self.toggle_images),
            (u"Zoom In (+)", self.zoom_in),
            (u"Zoom Out (-)", self.zoom_out),
            (u"Scroll", (
                (u"Page Down", self.page_down),
                (u"Page Up", self.page_up),
                (u"Top", self.scroll_top),
                (u"Bottom", self.scroll_bottom),
            )),
            (u"Download", (
                (u"Downloads page", self.open_downloads_tab),
                (u"Stream Video URL...", self.ask_stream_url),
                (u"Play Downloaded Media...", self.open_local_media_picker),
                (u"Download URL", self.ask_download_url),
                (u"Download link #", self.ask_download_link),
                (u"Max parallel DLs", self.ask_max_concurrent_dl),
                (u"DL threads (multi)", self.ask_dl_threads),
            )),
            (u"Open link #", self.ask_link_num),
            (u"Back", self.go_back),
            (u"Forward", self.go_forward),
            (u"Reload", self.reload_page),
            (u"Proxy settings", self.ask_proxy),
            (u"Exit", self.quit_app),
        ]

    def on_tab(self, idx):
        if self._quitting:
            return
        try:
            if self.player_view:
                self._player_cleanup()
                self.player_view = 0
            self.hist_view = 0
            self.tab = idx
            appuifw.app.screen = self.fullscreen and "full" or "normal"
            appuifw.app.body = self.canvas
            self._ensure_img()
            if idx == 0:
                self.on_resize()
            else:
                self._redraw_active_tab()
        except Exception:
            _log_crash("on_tab")

    def _switch_tab(self, idx):
        appuifw.app.activate_tab(idx)
        self.on_tab(idx)

    def _ensure_img(self):
        if self._quitting or self.canvas is None:
            return
        try:
            w, h = self.canvas.size
        except Exception:
            w, h = (360, 560)
        if w < 100 or h < 100:
            w, h = (360, 560)
        if self.img is None or self.canvas_w != w or self.canvas_h != h:
            self.canvas_w = w
            self.canvas_h = h
            self.img = graphics.Image.new((w, h))

    def on_resize(self, _rect=None):
        if self._quitting or self.canvas is None:
            return
        try:
            old_w = self.canvas_w
            self._ensure_img()
            if self.player_view:
                self.draw_player()
            elif self.tab == 0:
                if self.canvas_w != old_w or not self.wrapped:
                    self._rewrap(keep_ratio=1)
                self.draw_page()
            else:
                self._redraw_active_tab()
        except Exception:
            _log_crash("on_resize")

    def _measure_w(self, txt, font):
        try:
            box = self.img.measure_text(txt, font=font)[0]
            return box[2] - box[0]
        except Exception:
            return len(txt) * (self._font_px() * 6 / 10)

    def _wrap_one_item(self, text_u, max_w, font):
        if self._measure_w(text_u, font) <= max_w:
            return [text_u]
        words = text_u.split(u" ")
        lines = []
        cur = u""
        for word in words:
            if not cur:
                cand = word
            else:
                cand = cur + u" " + word
            if self._measure_w(cand, font) <= max_w:
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                    cur = word
                else:
                    # Single long token (like URL): hard-split
                    part = u""
                    for ch in word:
                        if self._measure_w(part + ch, font) > max_w and part:
                            lines.append(part)
                            part = ch
                        else:
                            part = part + ch
                    cur = part
        if cur:
            lines.append(cur)
        return lines

    def _rewrap(self, keep_ratio=0):
        self._ensure_img()
        old_max = self.max_scroll
        old_y = self.scroll_y
        max_w = self.canvas_w - 18
        if max_w < 80:
            max_w = 80
        lh = self._line_h()
        f_norm = self._font_spec(0)
        f_bold = self._font_spec(1)
        wrapped = []
        row_tops = []
        row_heights = []
        cur_y = 0

        def add_row(txt, knd, pay, idx, rh):
            wrapped.append((txt, knd, pay, idx))
            row_tops.append(cur_y)
            row_heights.append(rh)

        for kind, text_u, link_url, link_idx in self.cur_items:
            if kind == "sep":
                add_row(u"", "sep", None, 0, lh)
                cur_y = cur_y + lh
                continue
            if kind == "img":
                loaded = self.page_imgs.get(link_idx)
                if loaded is not None:
                    _bmp, _bw, bh = loaded
                    rh = bh + 8
                    add_row(u"", "img", link_url, link_idx, rh)
                    cur_y = cur_y + rh
                else:
                    lbl = text_u
                    if self.img_errors.get(link_idx):
                        lbl = text_u + u" (tap to retry)"
                    parts = self._wrap_one_item(lbl, max_w, f_norm)
                    for p in parts:
                        add_row(p, "img_ph", link_url, link_idx, lh)
                        cur_y = cur_y + lh
                continue
            font = (kind == "heading") and f_bold or f_norm
            parts = self._wrap_one_item(text_u, max_w, font)
            for p in parts:
                add_row(p, kind, link_url, link_idx, lh)
                cur_y = cur_y + lh
            if kind == "heading":
                add_row(u"", "sep", None, 0, lh)
                cur_y = cur_y + lh

        self.wrapped = wrapped
        self.row_tops = row_tops
        self.row_heights = row_heights
        self.total_h = cur_y + 12
        view_h = self.canvas_h - self.header_h - self.toolbar_h
        self.max_scroll = max(0, self.total_h - view_h)
        if keep_ratio and old_max > 0:
            self.scroll_y = int((old_y * 1.0 / old_max) * self.max_scroll)
        if self.scroll_y > self.max_scroll:
            self.scroll_y = self.max_scroll
        if self.scroll_y < 0:
            self.scroll_y = 0

    def on_redraw(self, _rect=None):
        if self._quitting or self.canvas is None:
            return
        try:
            self._redraw_active_tab()
        except Exception:
            _log_crash("on_redraw")

    def _redraw_active_tab(self):
        if self.player_view:
            self.draw_player()
        elif self.hist_view:
            self.draw_history_page()
        elif self.tab == 0:
            self.draw_page()
        elif self.tab == 1:
            self.draw_links_page()
        elif self.tab == 2:
            self.draw_bookmarks_page()
        elif self.tab == 3:
            self.draw_downloads_page()

    def _get_tab_scroll(self):
        if self.hist_view:
            return self.hist_scroll_y, self.hist_max_scroll
        if self.tab == 1:
            return self.links_scroll_y, self.links_max_scroll
        if self.tab == 2:
            return self.bm_scroll_y, self.bm_max_scroll
        if self.tab == 3:
            return self.dl_scroll_y, self.dl_max_scroll
        return self.scroll_y, self.max_scroll

    def _set_tab_scroll(self, val):
        if self.hist_view:
            self.hist_scroll_y = max(0, min(self.hist_max_scroll, val))
        elif self.tab == 1:
            self.links_scroll_y = max(0, min(self.links_max_scroll, val))
        elif self.tab == 2:
            self.bm_scroll_y = max(0, min(self.bm_max_scroll, val))
        elif self.tab == 3:
            self.dl_scroll_y = max(0, min(self.dl_max_scroll, val))
        else:
            self.scroll_y = max(0, min(self.max_scroll, val))

    def _draw_cards_list(self, tab_idx, hdr_txt, entries, scroll_y, empty_title, empty_sub, tb_labels, tb_colors):
        if self._quitting or self.canvas is None:
            return scroll_y, 0
        if tab_idx == 4:
            if not self.hist_view:
                return scroll_y, 0
        elif self.hist_view or self.tab != tab_idx:
            return scroll_y, 0
        self._ensure_img()
        if self.img is None:
            return scroll_y, 0
        w = self.canvas_w
        h = self.canvas_h
        img = self.img
        img.clear(0xf8fafc)

        hh = self.header_h
        th = self.toolbar_h
        view_top = hh
        view_bot = h - th
        view_h = view_bot - view_top

        card_h = 54
        total_h = max(0, len(entries) * card_h + 12)
        max_scroll = max(0, total_h - view_h)
        if scroll_y > max_scroll:
            scroll_y = max_scroll
        if scroll_y < 0:
            scroll_y = 0

        if hasattr(appuifw, "STYLE_BOLD"):
            f_title = ("normal", 13, appuifw.STYLE_BOLD)
        else:
            f_title = ("normal", 13)
        f_sm = ("normal", 11)
        f_btn = ("normal", 11)

        if not entries:
            img.text((16, view_top + 48), empty_title, fill=0x1f2937, font=f_title)
            img.text((16, view_top + 72), empty_sub, fill=0x6b7280, font=f_sm)
        else:
            idx = 0
            n_ent = len(entries)
            while idx < n_ent:
                cy = view_top + 6 + idx * card_h - scroll_y
                if cy + card_h >= view_top and cy <= view_bot:
                    lbl_u, url_b = entries[idx]
                    img.rectangle((8, cy, w - 10, cy + card_h - 4), outline=0xcbd5e1, fill=0xffffff)
                    t_txt = u"[%d] %s" % (idx + 1, lbl_u)
                    while self._measure_w(t_txt, f_title) > w - 30 and len(t_txt) > 8:
                        t_txt = t_txt[:-2] + u"..."
                    u_txt = to_unicode(url_b, "utf-8")
                    while self._measure_w(u_txt, f_sm) > w - 30 and len(u_txt) > 10:
                        u_txt = u_txt[:-2] + u"..."
                    img.text((14, cy + 20), t_txt, fill=0x111827, font=f_title)
                    img.text((14, cy + 39), u_txt, fill=0x2563eb, font=f_sm)
                idx = idx + 1

        if max_scroll > 0:
            sb_x = w - 6
            img.rectangle((sb_x, view_top + 2, w - 2, view_bot - 2), fill=0xe5e7eb)
            thumb_h = max(18, int((view_h * 1.0 / max(1, total_h)) * (view_h - 4)))
            thumb_y = view_top + 2 + int((scroll_y * 1.0 / max_scroll) * (view_h - 4 - thumb_h))
            img.rectangle((sb_x, thumb_y, w - 2, thumb_y + thumb_h), fill=0x4b5563)

        img.rectangle((0, 0, w, hh), fill=0x1f2937)
        fs_w = 50
        fs_x0 = w - fs_w - 2
        fs_fill = self.fullscreen and 0x2563eb or 0x374151
        img.rectangle((fs_x0, 2, w - 2, hh - 2), outline=0x60a5fa, fill=fs_fill)
        fs_lbl = self.fullscreen and u"EXIT" or u"FULL"
        try:
            f_hdr = ("normal", 12)
            img.text((6, 20), hdr_txt, fill=0xffffff, font=f_hdr)
            flw = self._measure_w(fs_lbl, f_hdr)
            img.text((fs_x0 + max(2, (fs_w - flw) / 2), 20), fs_lbl, fill=0xffffff, font=f_hdr)
        except Exception:
            pass

        img.rectangle((0, view_bot, w, h), fill=0x111827)
        bw = w / len(tb_labels)
        bi = 0
        while bi < len(tb_labels):
            bx0 = bi * bw + 1
            bx1 = (bi + 1) * bw - 1
            if bi == len(tb_labels) - 1:
                bx1 = w - 1
            img.rectangle((bx0, view_bot + 4, bx1, h - 4), outline=0x4b5563, fill=tb_colors[bi])
            lbl = tb_labels[bi]
            lw = self._measure_w(lbl, f_btn)
            lx = bx0 + max(2, (bx1 - bx0 - lw) / 2)
            ly = view_bot + (th + 11) / 2
            img.text((lx, ly), lbl, fill=0xffffff, font=f_btn)
            bi = bi + 1

        self.canvas.blit(img)
        return scroll_y, max_scroll

    def _tap_cards_list(self, x, y, scroll_y, n_items, on_pick):
        view_top = self.header_h
        view_bot = self.canvas_h - self.toolbar_h
        if y < view_top:
            if x >= self.canvas_w - 56:
                self.toggle_fullscreen()
            else:
                self._switch_tab(0)
            return
        if y >= view_bot:
            return
        if x >= self.canvas_w - 26:
            if y < (view_top + view_bot) / 2:
                self.page_up()
            else:
                self.page_down()
            return
        card_h = 54
        rel_y = scroll_y + (y - view_top) - 6
        if rel_y < 0:
            return
        idx = int(rel_y / card_h)
        if 0 <= idx < n_items:
            on_pick(idx)

    def draw_links_page(self):
        self.links_scroll_y, self.links_max_scroll = self._draw_cards_list(
            1,
            u"Links (%d)" % len(self.cur_links),
            self.cur_links,
            self.links_scroll_y,
            u"No links on this page",
            u"Open a webpage to list its links here.",
            (u"Page", u"Open#", u"Up", u"Dn", u"OPT"),
            (0x2563eb, 0x0f766e, 0x374151, 0x374151, 0x4b5563),
        )

    def draw_bookmarks_page(self):
        self.bm_scroll_y, self.bm_max_scroll = self._draw_cards_list(
            2,
            u"Bookmarks (%d)" % len(self.bookmarks),
            self.bookmarks,
            self.bm_scroll_y,
            u"No bookmarks saved",
            u"Tap +Add below to bookmark a site.",
            (u"Page", u"+Add", u"Up", u"Dn", u"OPT"),
            (0x2563eb, 0x059669, 0x374151, 0x374151, 0x4b5563),
        )

    def _links_toolbar_hit(self, x):
        idx = int(x * 5 / max(1, self.canvas_w))
        if idx == 0:
            self._switch_tab(0)
        elif idx == 1:
            self.ask_link_num()
        elif idx == 2:
            self.page_up()
        elif idx == 3:
            self.page_down()
        else:
            self.open_quick_menu()

    def _bm_toolbar_hit(self, x):
        idx = int(x * 5 / max(1, self.canvas_w))
        if idx == 0:
            self._switch_tab(0)
        elif idx == 1:
            if self.cur_url:
                self.add_bookmark()
            else:
                self.add_custom_bookmark()
        elif idx == 2:
            self.page_up()
        elif idx == 3:
            self.page_down()
        else:
            self.ask_bookmark_menu()

    def draw_history_page(self):
        self.hist_scroll_y, self.hist_max_scroll = self._draw_cards_list(
            4,
            u"History (%d)" % len(self.visit_history),
            self.visit_history,
            self.hist_scroll_y,
            u"No browsing history",
            u"Visited pages will appear here.",
            (u"Back", u"Clear", u"Up", u"Dn", u"OPT"),
            (0x2563eb, 0xdc2626, 0x374151, 0x374151, 0x4b5563),
        )

    def _hist_toolbar_hit(self, x):
        idx = int(x * 5 / max(1, self.canvas_w))
        if idx == 0:
            self.hist_view = 0
            self._redraw_active_tab()
        elif idx == 1:
            self.clear_visit_history()
        elif idx == 2:
            self.page_up()
        elif idx == 3:
            self.page_down()
        else:
            self.open_quick_menu()

    def open_history_view(self):
        self.hist_view = 1
        self.hist_scroll_y = 0
        appuifw.app.screen = self.fullscreen and "full" or "normal"
        appuifw.app.body = self.canvas
        self._ensure_img()
        self.draw_history_page()

    def _open_history_idx(self, idx):
        if 0 <= idx < len(self.visit_history):
            url = self.visit_history[idx][1]
            self.hist_view = 0
            self.navigate(url)

    def clear_visit_history(self):
        if not self.visit_history:
            appuifw.note(u"History already empty", "info")
            return
        if appuifw.query(u"Clear all history?", "query"):
            self.visit_history = []
            save_visit_history([])
            self.hist_scroll_y = 0
            if self.hist_view:
                self.draw_history_page()
            appuifw.note(u"History cleared", "conf")

    def _record_visit(self, title_u, url_b):
        if not url_b:
            return
        t_u = title_u or to_unicode(url_b, "utf-8")
        kept = [(t_u, url_b)]
        for old_t, old_u in self.visit_history:
            if old_u != url_b:
                kept.append((old_t, old_u))
                if len(kept) >= MAX_HISTORY_ITEMS:
                    break
        self.visit_history = kept
        save_visit_history(self.visit_history)

    def draw_downloads_page(self):
        if self._quitting or self.canvas is None or self.hist_view or self.tab != 3:
            return
        self._ensure_img()
        if self.img is None:
            return
        w = self.canvas_w
        h = self.canvas_h
        img = self.img
        img.clear(0xf8fafc)

        hh = self.header_h
        th = self.toolbar_h
        view_top = hh
        view_bot = h - th
        view_h = view_bot - view_top

        card_h = 86
        total_h = max(0, len(self.downloads) * card_h + 12)
        self.dl_max_scroll = max(0, total_h - view_h)
        if self.dl_scroll_y > self.dl_max_scroll:
            self.dl_scroll_y = self.dl_max_scroll
        if self.dl_scroll_y < 0:
            self.dl_scroll_y = 0

        f_title = ("normal", 13, hasattr(appuifw, "STYLE_BOLD") and appuifw.STYLE_BOLD or 0)
        if not hasattr(appuifw, "STYLE_BOLD"):
            f_title = ("normal", 13)
        f_sm = ("normal", 12)
        f_btn = ("normal", 11)

        if not self.downloads:
            img.text((16, view_top + 48), u"No downloads yet", fill=0x1f2937, font=f_title)
            img.text((16, view_top + 72), u"Tap +URL below or tap a video / file link.", fill=0x6b7280, font=f_sm)
        else:
            idx = 0
            while idx < len(self.downloads):
                dl = self.downloads[idx]
                cy = view_top + 6 + idx * card_h - self.dl_scroll_y
                if cy + card_h >= view_top and cy <= view_bot:
                    if dl.state == "done":
                        border_c = 0x16a34a
                        bar_c = 0x16a34a
                        st_txt = u"Done"
                    elif dl.state == "queued":
                        border_c = 0x7c3aed
                        bar_c = 0x7c3aed
                        st_txt = u"Queued"
                    elif dl.state == "retrying":
                        border_c = 0xd97706
                        bar_c = 0xf59e0b
                        st_txt = u"Retry %d/%d" % (dl.auto_retries, MAX_AUTO_RESUME_RETRIES)
                    elif dl.state == "paused":
                        border_c = 0xd97706
                        bar_c = 0xf59e0b
                        st_txt = u"Paused"
                    elif dl.state in ("error", "cancelled"):
                        border_c = 0xdc2626
                        bar_c = 0xdc2626
                        st_txt = dl.state == "cancelled" and u"Cancelled" or u"Error"
                    else:
                        border_c = 0x2563eb
                        bar_c = 0x2563eb
                        st_txt = dl.state == "downloading" and u"Downloading" or u"Preparing"

                    img.rectangle((6, cy, w - 10, cy + 78), outline=border_c, fill=0xffffff)
                    name_u = u"#%d %s" % (dl.id, to_unicode(dl.fname[:22], "utf-8"))
                    img.text((12, cy + 16), name_u, fill=0x111827, font=f_title)
                    sw = self._measure_w(st_txt, f_sm)
                    img.text((max(12, w - 16 - sw), cy + 16), st_txt, fill=border_c, font=f_sm)

                    # Progress bar
                    bx0 = 12
                    bx1 = w - 16
                    by0 = cy + 21
                    by1 = cy + 34
                    bw = max(10, bx1 - bx0)
                    img.rectangle((bx0, by0, bx1, by1), outline=0x9ca3af, fill=0xe5e7eb)
                    if dl.state == "done":
                        pct = 100
                        fw = bw - 2
                    elif dl.clen and dl.clen > 0:
                        pct = min(100, int((dl.written * 100.0) / dl.clen))
                        fw = max(0, int(((bw - 2) * pct) / 100.0))
                    elif dl.state in ("connecting", "headers", "downloading"):
                        pct = -1
                        seg_w = max(24, bw / 4)
                        off = int((time.time() * 80) % max(1, bw - seg_w))
                        img.rectangle((bx0 + 1 + off, by0 + 1, bx0 + 1 + off + seg_w, by1 - 1), fill=bar_c)
                        fw = 0
                    else:
                        pct = 0
                        fw = 0
                    if fw > 0:
                        img.rectangle((bx0 + 1, by0 + 1, bx0 + 1 + fw, by1 - 1), fill=bar_c)

                    # Stats line: size / total | speed | %
                    sz_s = to_unicode(_format_size(dl.written), "utf-8")
                    if dl.clen:
                        tot_s = to_unicode(_format_size(dl.clen), "utf-8")
                        stat_u = u"%s / %s (%d%%)" % (sz_s, tot_s, max(0, pct))
                    else:
                        stat_u = sz_s
                    if dl.state == "downloading":
                        stat_u = stat_u + u"  " + to_unicode(_format_speed(dl.speed_bps), "utf-8")
                        if dl.mt_count > 1:
                            stat_u = stat_u + (u" [%dT]" % dl.mt_count)
                    elif dl.state == "paused" and dl.mt_count > 1:
                        stat_u = stat_u + (u" [%dT]" % dl.mt_count)
                    elif dl.state == "queued":
                        stat_u = stat_u + u"  Queued"
                    elif dl.state == "retrying":
                        rem_s = max(0, int(dl.retry_at - time.time()))
                        stat_u = stat_u + (u"  Retry %ds" % rem_s)
                    elif dl.state == "error" and dl.err:
                        stat_u = to_unicode(dl.err[:34], "utf-8")
                    img.text((12, cy + 48), stat_u, fill=0x374151, font=f_sm)

                    # Card buttons (row y = cy+52..cy+73)
                    mid_x = (w - 4) / 2
                    if dl.state in ("connecting", "headers", "downloading", "queued", "retrying"):
                        b1_lbl, b1_fill = u"Pause", 0xd97706
                        b2_lbl, b2_fill = u"Cancel", 0xdc2626
                    elif dl.state == "paused":
                        b1_lbl, b1_fill = u"Resume", 0x2563eb
                        b2_lbl, b2_fill = u"Cancel", 0xdc2626
                    elif dl.state == "done":
                        b1_lbl, b1_fill = u"Open / Play", 0x16a34a
                        b2_lbl, b2_fill = u"Remove", 0x6b7280
                    else:
                        b1_lbl, b1_fill = u"Retry", 0x2563eb
                        b2_lbl, b2_fill = u"Remove", 0x6b7280

                    img.rectangle((12, cy + 53, mid_x - 4, cy + 74), outline=0x374151, fill=b1_fill)
                    lw1 = self._measure_w(b1_lbl, f_btn)
                    img.text((12 + max(2, (mid_x - 16 - lw1) / 2), cy + 68), b1_lbl, fill=0xffffff, font=f_btn)

                    img.rectangle((mid_x + 4, cy + 53, w - 16, cy + 74), outline=0x374151, fill=b2_fill)
                    lw2 = self._measure_w(b2_lbl, f_btn)
                    img.text((mid_x + 4 + max(2, (w - 20 - mid_x - lw2) / 2), cy + 68), b2_lbl, fill=0xffffff, font=f_btn)
                idx = idx + 1

        if self.dl_max_scroll > 0:
            sb_x = w - 6
            img.rectangle((sb_x, view_top + 2, w - 2, view_bot - 2), fill=0xe5e7eb)
            thumb_h = max(18, int((view_h * 1.0 / max(1, total_h)) * (view_h - 4)))
            thumb_y = view_top + 2 + int((self.dl_scroll_y * 1.0 / self.dl_max_scroll) * (view_h - 4 - thumb_h))
            img.rectangle((sb_x, thumb_y, w - 2, thumb_y + thumb_h), fill=0x4b5563)

        # Header
        img.rectangle((0, 0, w, hh), fill=0x1f2937)
        fs_w = 50
        fs_x0 = w - fs_w - 2
        fs_fill = self.fullscreen and 0x2563eb or 0x374151
        img.rectangle((fs_x0, 2, w - 2, hh - 2), outline=0x60a5fa, fill=fs_fill)
        fs_lbl = self.fullscreen and u"EXIT" or u"FULL"
        lim_s = self.max_concurrent_dl and (u"max %d" % self.max_concurrent_dl) or u"unlim"
        hdr_txt = u"Downloads (%d) [%s | %dT]" % (len(self.downloads), lim_s, self.dl_threads)
        try:
            f_hdr = ("normal", 12)
            img.text((6, 20), hdr_txt, fill=0xffffff, font=f_hdr)
            flw = self._measure_w(fs_lbl, f_hdr)
            img.text((fs_x0 + max(2, (fs_w - flw) / 2), 20), fs_lbl, fill=0xffffff, font=f_hdr)
        except Exception:
            pass

        # Bottom toolbar for Downloads page
        img.rectangle((0, view_bot, w, h), fill=0x111827)
        labels = (u"Page", u"+URL", u"PauseAll", u"ResAll", u"OPT")
        bw = w / len(labels)
        bi = 0
        while bi < len(labels):
            bx0 = bi * bw + 1
            bx1 = (bi + 1) * bw - 1
            if bi == len(labels) - 1:
                bx1 = w - 1
            fill_c = (bi == 0) and 0x2563eb or ((bi == 1) and 0x059669 or 0x374151)
            img.rectangle((bx0, view_bot + 4, bx1, h - 4), outline=0x4b5563, fill=fill_c)
            lbl = labels[bi]
            lw = self._measure_w(lbl, f_btn)
            lx = bx0 + max(2, (bx1 - bx0 - lw) / 2)
            ly = view_bot + (th + 11) / 2
            img.text((lx, ly), lbl, fill=0xffffff, font=f_btn)
            bi = bi + 1

        self.canvas.blit(img)

    def _dl_toolbar_hit(self, x):
        idx = int(x * 5 / max(1, self.canvas_w))
        if idx == 0:
            self._switch_tab(0)
        elif idx == 1:
            self.ask_download_url()
        elif idx == 2:
            self.pause_all_downloads()
        elif idx == 3:
            self.resume_all_downloads()
        else:
            self.open_quick_menu()

    def _tap_downloads(self, x, y):
        view_top = self.header_h
        view_bot = self.canvas_h - self.toolbar_h
        if y < view_top:
            if x >= self.canvas_w - 56:
                self.toggle_fullscreen()
            else:
                self._switch_tab(0)
            return
        if y >= view_bot:
            return
        card_h = 86
        rel_y = self.dl_scroll_y + (y - view_top) - 6
        if rel_y < 0:
            return
        idx = int(rel_y / card_h)
        in_card_y = rel_y - idx * card_h
        if not (0 <= idx < len(self.downloads)):
            return
        if in_card_y < 48 or in_card_y > 78:
            return
        dl = self.downloads[idx]
        mid_x = (self.canvas_w - 4) / 2
        if x < mid_x:
            if dl.state in ("connecting", "headers", "downloading", "retrying"):
                dl.pause()
                self._pump_download_queue()
                self.draw_downloads_page()
            elif dl.state == "queued":
                dl.state = "paused"
                dl.speed_bps = 0.0
                self.draw_downloads_page()
            elif dl.state == "done" and dl.path:
                self.open_downloaded_item(dl)
            else:
                self._start_or_queue_dl(dl)
                self._schedule_dl_ui()
                self.draw_downloads_page()
        else:
            if dl.state in ("connecting", "headers", "downloading", "paused", "queued", "retrying"):
                dl.cancel()
                self._pump_download_queue()
            else:
                del self.downloads[idx]
            self.draw_downloads_page()

    def draw_page(self):
        if self._quitting or self.canvas is None or self.hist_view or self.tab != 0:
            return
        self._ensure_img()
        if self.img is None:
            return
        w = self.canvas_w
        h = self.canvas_h
        img = self.img
        img.clear(0xffffff)

        hh = self.header_h
        th = self.toolbar_h
        view_top = hh
        view_bot = h - th
        view_h = view_bot - view_top
        lh = self._line_h()
        px = self._font_px()
        f_norm = self._font_spec(0)
        f_bold = self._font_spec(1)

        n_rows = len(self.wrapped)
        i = 0
        min_vis = self.scroll_y - 4
        max_vis = self.scroll_y + view_h + 4
        while i < n_rows:
            rt = self.row_tops[i]
            rh = self.row_heights[i]
            if rt + rh >= min_vis:
                if rt > max_vis:
                    break
                txt, kind, payload, lidx = self.wrapped[i]
                row_top = view_top + 4 + rt - self.scroll_y
                y = row_top + px
                if kind == "img":
                    loaded = self.page_imgs.get(lidx)
                    if loaded is not None:
                        bmp, bw, bh = loaded
                        try:
                            img.blit(bmp, target=(8, row_top + 4))
                            if payload and payload[1]:
                                img.rectangle((7, row_top + 3, 9 + bw, row_top + 5 + bh), outline=0x2563eb)
                        except Exception:
                            pass
                elif txt and y > view_top - 4 and y < view_bot + lh:
                    if kind == "img_ph":
                        bx1 = max(80, w - 12)
                        img.rectangle((6, row_top, bx1, row_top + lh - 2), outline=0x9ca3af, fill=0xf3f4f6)
                        img.text((10, y - 1), txt, fill=0x4b5563, font=f_norm)
                    elif kind == "input":
                        bx1 = max(80, w - 12)
                        img.rectangle((6, row_top, bx1, row_top + lh - 2), outline=0x2563eb, fill=0xeff6ff)
                        img.text((10, y - 1), txt, fill=0x1e3a8a, font=f_norm)
                    elif kind == "formbtn":
                        tw = self._measure_w(txt, f_bold)
                        bx1 = min(w - 12, 18 + tw)
                        img.rectangle((6, row_top, bx1, row_top + lh - 2), outline=0x374151, fill=0xe5e7eb)
                        img.text((10, y - 1), txt, fill=0x111827, font=f_bold)
                    elif kind == "link":
                        img.text((8, y), txt, fill=0x0044bb, font=f_norm)
                    elif kind == "heading":
                        img.text((8, y), txt, fill=0x111111, font=f_bold)
                    else:
                        img.text((8, y), txt, fill=0x222222, font=f_norm)
            i = i + 1

        # Scrollbar on right edge
        if self.max_scroll > 0:
            sb_x = w - 6
            img.rectangle((sb_x, view_top + 2, w - 2, view_bot - 2), fill=0xe5e7eb)
            total_h = max(1, self.total_h)
            thumb_h = max(18, int((view_h * 1.0 / total_h) * (view_h - 4)))
            thumb_y = view_top + 2 + int((self.scroll_y * 1.0 / self.max_scroll) * (view_h - 4 - thumb_h))
            img.rectangle((sb_x, thumb_y, w - 2, thumb_y + thumb_h), fill=0x4b5563)

        # Header bar (tap left to enter URL, top-right button to toggle Fullscreen)
        img.rectangle((0, 0, w, hh), fill=0x1f2937)
        pct = 0
        if self.max_scroll > 0:
            pct = int((self.scroll_y * 100) / self.max_scroll)
        zoom_pct = int((px * 100) / 15)
        fs_w = 50
        fs_x0 = w - fs_w - 2
        fs_fill = self.fullscreen and 0x2563eb or 0x374151
        img.rectangle((fs_x0, 2, w - 2, hh - 2), outline=0x60a5fa, fill=fs_fill)
        fs_lbl = self.fullscreen and u"EXIT" or u"FULL"
        dl_badges = []
        for dl in self.downloads:
            b = dl.short_badge()
            if b:
                dl_badges.append(b)
        if dl_badges:
            info_txt = dl_badges[0]
            hdr_txt = self.cur_title[:14]
        else:
            info_txt = u"Z:%d%% %d%%" % (zoom_pct, pct)
            hdr_txt = self.cur_title[:16]
        try:
            f_hdr = ("normal", 12)
            img.text((6, 20), hdr_txt, fill=0xffffff, font=f_hdr)
            iw = self._measure_w(info_txt, f_hdr)
            ix = max(6, fs_x0 - iw - 6)
            img.text((ix, 20), info_txt, fill=dl_badges and 0x34d399 or 0x93c5fd, font=f_hdr)
            flw = self._measure_w(fs_lbl, f_hdr)
            img.text((fs_x0 + max(2, (fs_w - flw) / 2), 20), fs_lbl, fill=0xffffff, font=f_hdr)
        except Exception:
            pass

        # Bottom touch toolbar (9 buttons so all controls work in Fullscreen)
        img.rectangle((0, view_bot, w, h), fill=0x111827)
        labels = (u"URL", u"BM", u"<", u"Up", u"Dn", u"Z-", u"Z+", u"DL", u"OPT")
        bw = w / len(labels)
        f_btn = ("normal", 11)
        bi = 0
        while bi < len(labels):
            bx0 = bi * bw + 1
            bx1 = (bi + 1) * bw - 1
            if bi == len(labels) - 1:
                bx1 = w - 1
            if bi == 0:
                fill_c = 0x2563eb
            elif bi == 1:
                fill_c = 0x0f766e
            elif bi == 7 and dl_badges:
                fill_c = 0x059669
            elif bi == 8:
                fill_c = 0x4b5563
            else:
                fill_c = 0x374151
            img.rectangle((bx0, view_bot + 4, bx1, h - 4), outline=0x4b5563, fill=fill_c)
            lbl = labels[bi]
            lw = self._measure_w(lbl, f_btn)
            lx = bx0 + max(2, (bx1 - bx0 - lw) / 2)
            ly = view_bot + (th + 11) / 2
            img.text((lx, ly), lbl, fill=0xffffff, font=f_btn)
            bi = bi + 1

        self.canvas.blit(img)

    def _toolbar_hit(self, x):
        idx = int(x * 9 / max(1, self.canvas_w))
        if idx == 0:
            self.ask_url()
        elif idx == 1:
            self.ask_bookmark_menu()
        elif idx == 2:
            self.go_back()
        elif idx == 3:
            self.page_up()
        elif idx == 4:
            self.page_down()
        elif idx == 5:
            self.zoom_out()
        elif idx == 6:
            self.zoom_in()
        elif idx == 7:
            self.open_downloads_tab()
        else:
            self.open_quick_menu()

    def _tap_content(self, x, y):
        view_top = self.header_h
        view_bot = self.canvas_h - self.toolbar_h
        if y < view_top:
            if x >= self.canvas_w - 56:
                self.toggle_fullscreen()
            else:
                self.ask_url()
            return
        if y >= view_bot:
            return
        # Tap right edge margin for quick page up / down
        if x >= self.canvas_w - 30:
            if y < (view_top + view_bot) / 2:
                self.page_up()
            else:
                self.page_down()
            return
        target_y = self.scroll_y + (y - view_top) - 4
        hit = -1
        i = 0
        n_rows = len(self.wrapped)
        while i < n_rows:
            rt = self.row_tops[i]
            rh = self.row_heights[i]
            if rt <= target_y < rt + rh:
                hit = i
                break
            i = i + 1
        if 0 <= hit < n_rows:
            txt, kind, payload, idx = self.wrapped[hit]
            if kind == "link" and payload:
                self._open_link(payload, txt)
            elif kind == "img" and payload:
                img_url, link_href = payload
                if link_href:
                    self._open_link(link_href, txt)
                else:
                    self.download_url(img_url)
            elif kind == "img_ph" and payload:
                img_url, link_href = payload
                if link_href:
                    pick = appuifw.popup_menu([u"Open link", u"Load image"], u"Image Link")
                    if pick == 0:
                        self._open_link(link_href, txt)
                    elif pick == 1:
                        self._load_one_image(img_url, idx, redraw=1)
                else:
                    self._load_one_image(img_url, idx, redraw=1)
            elif kind == "input" and payload:
                self._activate_input(payload, idx)
            elif kind == "formbtn" and payload:
                self._activate_form_button(payload, idx)

    def on_canvas_event(self, ev):
        if self._quitting or self.canvas is None:
            return
        try:
            self._handle_canvas_event(ev)
        except Exception:
            _log_crash("on_canvas_event")

    def _handle_canvas_event(self, ev):
        if self.player_view:
            self._handle_player_event(ev)
            return
        etype = ev.get("type")
        if ev.has_key("pos"):
            x, y = ev["pos"]
            view_bot = self.canvas_h - self.toolbar_h
            if etype == PTR_DOWN:
                self.drag_active = 1
                self.drag_start_y = y
                self.drag_last_y = y
                self.drag_moved = 0
                self.drag_in_toolbar = (y >= view_bot)
                if self.drag_in_toolbar:
                    if self.hist_view:
                        self._hist_toolbar_hit(x)
                    elif self.tab == 1:
                        self._links_toolbar_hit(x)
                    elif self.tab == 2:
                        self._bm_toolbar_hit(x)
                    elif self.tab == 3:
                        self._dl_toolbar_hit(x)
                    else:
                        self._toolbar_hit(x)
                return
            if etype == PTR_DRAG and self.drag_active and not self.drag_in_toolbar:
                dy = self.drag_last_y - y
                if abs(y - self.drag_start_y) > 8:
                    self.drag_moved = 1
                cur_sy, cur_max = self._get_tab_scroll()
                if abs(dy) >= 4 and cur_max > 0:
                    self._set_tab_scroll(cur_sy + dy)
                    self.drag_last_y = y
                    self._redraw_active_tab()
                return
            if etype == PTR_UP and self.drag_active:
                was_tb = self.drag_in_toolbar
                moved = self.drag_moved
                self.drag_active = 0
                self.drag_in_toolbar = 0
                if not was_tb and not moved:
                    if self.hist_view:
                        self._tap_cards_list(
                            x, y, self.hist_scroll_y, len(self.visit_history),
                            self._open_history_idx
                        )
                    elif self.tab == 1:
                        self._tap_cards_list(
                            x, y, self.links_scroll_y, len(self.cur_links),
                            lambda i: self._open_link(self.cur_links[i][1], self.cur_links[i][0])
                        )
                    elif self.tab == 2:
                        self._tap_cards_list(
                            x, y, self.bm_scroll_y, len(self.bookmarks),
                            lambda i: self.navigate(self.bookmarks[i][1])
                        )
                    elif self.tab == 3:
                        self._tap_downloads(x, y)
                    else:
                        self._tap_content(x, y)
                return
            return

        if etype == appuifw.EEventKey:
            kc = ev.get("keycode")
            if kc in (key_codes.EKeyDownArrow, key_codes.EKeyPageDown, key_codes.EKeyDecVolume):
                self.page_down()
            elif kc in (key_codes.EKeyUpArrow, key_codes.EKeyPageUp, key_codes.EKeyIncVolume):
                self.page_up()
            elif kc == key_codes.EKeyLeftArrow:
                if self.hist_view:
                    self.hist_view = 0
                    self._redraw_active_tab()
                elif self.tab != 0:
                    self._switch_tab(0)
                else:
                    self.go_back()
            elif kc == key_codes.EKeyRightArrow:
                self.go_forward()
            elif kc == ord("*"):
                self.zoom_out()
            elif kc == ord("#"):
                self.zoom_in()
            elif kc == ord("0"):
                self.toggle_fullscreen()

    def page_down(self):
        step = max(60, (self.canvas_h - self.header_h - self.toolbar_h) - self._line_h() * 2)
        cur_sy, _cur_max = self._get_tab_scroll()
        self._set_tab_scroll(cur_sy + step)
        self._redraw_active_tab()

    def page_up(self):
        step = max(60, (self.canvas_h - self.header_h - self.toolbar_h) - self._line_h() * 2)
        cur_sy, _cur_max = self._get_tab_scroll()
        self._set_tab_scroll(cur_sy - step)
        self._redraw_active_tab()

    def scroll_top(self):
        self._set_tab_scroll(0)
        self._redraw_active_tab()

    def scroll_bottom(self):
        _cur_sy, cur_max = self._get_tab_scroll()
        self._set_tab_scroll(cur_max)
        self._redraw_active_tab()

    def zoom_in(self):
        if self.zoom_idx + 1 < len(ZOOM_LEVELS):
            self.zoom_idx = self.zoom_idx + 1
            self._rewrap(keep_ratio=1)
            self.draw_page()

    def zoom_out(self):
        if self.zoom_idx > 0:
            self.zoom_idx = self.zoom_idx - 1
            self._rewrap(keep_ratio=1)
            self.draw_page()

    def _clear_page_imgs(self):
        try:
            self._img_timer.cancel()
        except Exception:
            pass
        self._img_timer_on = 0
        self._img_queue = []
        if self._img_fetcher is not None:
            try:
                dl = self._img_fetcher.get("dl")
                if dl is not None:
                    dl.cancel()
            except Exception:
                pass
            self._img_fetcher = None
        seen_bmps = {}
        for k in self.page_imgs.keys():
            try:
                bmp = self.page_imgs[k][0]
                if hasattr(bmp, "close") and not seen_bmps.has_key(id(bmp)):
                    seen_bmps[id(bmp)] = 1
                    bmp.close()
            except Exception:
                pass
        for k in self.img_url_cache.keys():
            try:
                bmp = self.img_url_cache[k][0]
                if hasattr(bmp, "close") and not seen_bmps.has_key(id(bmp)):
                    seen_bmps[id(bmp)] = 1
                    bmp.close()
            except Exception:
                pass
        self.page_imgs = {}
        self.img_url_cache = {}
        self.img_errors = {}

    def _img_tmp_path(self, ext):
        for d in ("E:\\data\\python", "C:\\Data\\python", "C:\\Data"):
            if os.path.exists(d[:3]):
                try:
                    if not os.path.isdir(d):
                        os.makedirs(d)
                    return d + "\\pyb_tmp" + ext
                except Exception:
                    pass
        return "pyb_tmp" + ext

    def toggle_images(self):
        self.images_enabled = not self.images_enabled
        if self.images_enabled:
            appuifw.note(u"Images: ON", "conf")
            self._start_autoload_images(self.page_gen)
        else:
            self._clear_page_imgs()
            self._rewrap(keep_ratio=1)
            self.draw_page()
            appuifw.note(u"Images: OFF", "info")

    def _decode_img_bytes(self, raw, ctype):
        if not raw or len(raw) < 16:
            return None
        ext = _detect_img_ext(raw, ctype)
        tmp_path = self._img_tmp_path(ext)
        try:
            fh = open(tmp_path, "wb")
            try:
                fh.write(raw)
            finally:
                fh.close()
            im = graphics.Image.open(to_unicode(tmp_path, "utf-8"))
            try:
                iw, ih = im.size
                max_w = max(80, min(self.canvas_w - 22, 220))
                max_h = 110
                nw, nh = iw, ih
                if iw > max_w and iw > 0:
                    nh = max(1, int(ih * 1.0 * max_w / iw))
                    nw = max_w
                if nh > max_h and nh > 0:
                    nw = max(1, int(nw * 1.0 * max_h / nh))
                    nh = max_h
                if nw != iw or nh != ih:
                    scaled = im.resize((nw, nh))
                else:
                    scaled = im
                    im = None
            finally:
                if im is not None and hasattr(im, "close"):
                    try:
                        im.close()
                    except Exception:
                        pass
            return (scaled, nw, nh)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    def _apply_cached_img(self, img_url, decoded):
        for kind, _txt, payload, idx in self.cur_items:
            if kind == "img" and payload and payload[0] == img_url:
                self.page_imgs[idx] = decoded
                if self.img_errors.has_key(idx):
                    del self.img_errors[idx]

    def _load_one_image(self, img_url, img_idx, redraw=1, gen=None):
        if gen is None:
            gen = self.page_gen
        if self.page_imgs.get(img_idx) is not None:
            return 1
        cached = self.img_url_cache.get(img_url)
        if cached is not None:
            self._apply_cached_img(img_url, cached)
            if redraw:
                self._rewrap(keep_ratio=1)
                self.draw_page()
            return 1
        sock = None
        try:
            try:
                sock, status, headers, rest, _final = http_open(
                    img_url, self.proxy_host, self.proxy_port, accept_gzip=1
                )
                if status >= 400:
                    self.img_errors[img_idx] = "HTTP %d" % status
                    return 0
                clen = headers.get("content-length")
                if clen:
                    try:
                        if int(clen) > MAX_IMAGE_BYTES:
                            self.img_errors[img_idx] = "too large"
                            return 0
                    except Exception:
                        pass
                raw = read_body_bytes(sock, headers, rest, MAX_IMAGE_BYTES)
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
            if self.page_gen != gen or not raw or len(raw) < 16:
                return 0
            decoded = self._decode_img_bytes(raw, headers.get("content-type", ""))
            if decoded is None:
                return 0
            if self.page_gen != gen:
                if hasattr(decoded[0], "close"):
                    try:
                        decoded[0].close()
                    except Exception:
                        pass
                return 0
            self.img_url_cache[img_url] = decoded
            self._apply_cached_img(img_url, decoded)
            if redraw:
                self._rewrap(keep_ratio=1)
                self.draw_page()
            return 1
        except Exception, e:
            self.img_errors[img_idx] = str(e)
            if redraw and self.page_gen == gen:
                self._rewrap(keep_ratio=1)
                self.draw_page()
            return 0

    def _start_autoload_images(self, gen):
        if not self.images_enabled or not self.cur_items or self.page_gen != gen:
            return
        self._img_queue = []
        queued_urls = {}
        for kind, _txt, payload, idx in self.cur_items:
            if kind == "img" and payload:
                u = payload[0]
                if self.img_url_cache.has_key(u):
                    self.page_imgs[idx] = self.img_url_cache[u]
                elif not queued_urls.has_key(u) and len(self._img_queue) < MAX_AUTO_IMAGES:
                    queued_urls[u] = 1
                    self._img_queue.append((u, idx))
        if self._img_queue:
            self._schedule_img_timer(0.06)

    def _schedule_img_timer(self, delay):
        if self._quitting or self._img_timer_on:
            return
        self._img_timer_on = 1
        try:
            self._img_timer.after(delay, self._tick_img_queue)
        except Exception:
            self._img_timer_on = 0

    def _tick_img_queue(self):
        self._img_timer_on = 0
        if self._quitting or not self.images_enabled:
            return
        try:
            if self.drag_active or self.hist_view or self.tab != 0:
                if self._img_fetcher is not None or self._img_queue:
                    self._schedule_img_timer(0.25)
                return

            if self._img_fetcher is not None:
                f = self._img_fetcher
                if f["gen"] != self.page_gen:
                    f["dl"].cancel()
                    self._img_fetcher = None
                    return
                dl = f["dl"]
                if dl.nb_mode and dl.state in ("connecting", "headers", "downloading"):
                    dl.poll_step()
                if dl.state in ("connecting", "headers", "downloading"):
                    if time.time() - f["t0"] > IMG_TIMEOUT_S:
                        dl.cancel()
                        self.img_errors[f["idx"]] = "timeout"
                        self._img_fetcher = None
                    else:
                        self._schedule_img_timer(0.06)
                        return
                elif dl.state == "done":
                    raw = "".join(dl.mem_chunks)
                    ctype = dl.headers.get("content-type", "")
                    if dl.headers.get("content-encoding", "").lower().find("gzip") >= 0 or raw[:2] == "\x1f\x8b":
                        raw = gunzip_bytes(raw)
                    try:
                        decoded = self._decode_img_bytes(raw, ctype)
                        if decoded is not None and self.page_gen == f["gen"]:
                            self.img_url_cache[f["url"]] = decoded
                            self._apply_cached_img(f["url"], decoded)
                            self._rewrap(keep_ratio=1)
                            if not self.player_view and self.tab == 0 and not self.hist_view:
                                self.draw_page()
                    except Exception, de:
                        self.img_errors[f["idx"]] = str(de)
                    self._img_fetcher = None
                else:
                    self.img_errors[f["idx"]] = dl.err or "err"
                    self._img_fetcher = None

            while self._img_queue and self._img_fetcher is None:
                u, idx = self._img_queue.pop(0)
                if self.img_url_cache.has_key(u):
                    self._apply_cached_img(u, self.img_url_cache[u])
                    continue
                dl = BgDownload(0, u, self.proxy_host, self.proxy_port, auto_open=0)
                dl.mem_mode = 1
                dl.mem_chunks = []
                dl.max_mem = MAX_IMAGE_BYTES
                dl.start()
                self._img_fetcher = {"dl": dl, "url": u, "idx": idx, "gen": self.page_gen, "t0": time.time()}
                self._schedule_img_timer(0.06)
                return

            if self._img_queue:
                self._schedule_img_timer(0.06)
        except Exception:
            _log_crash("_tick_img_queue")

    def _set_items(self, title, url, items, links, forms=None):
        self.page_gen = self.page_gen + 1
        self._clear_page_imgs()
        self.cur_title = title
        self.cur_url = url
        self.cur_items = items
        self.cur_links = links
        self.cur_forms = forms or []
        self.scroll_y = 0
        self.links_scroll_y = 0
        appuifw.app.title = self.cur_title[:32]
        self._rewrap(keep_ratio=0)
        if self.player_view:
            return
        if self.tab == 1:
            self.draw_links_page()
        else:
            self.draw_page()

    def _show_home(self):
        items = [
            ("heading", u"PyBrowser (USB Reverse Tether)", None, 0),
            ("text", u"Proxy: %s:%d | Images: %s" % (
                self.proxy_host, self.proxy_port, self.images_enabled and "ON" or "OFF"
            ), None, 0),
            ("text", u"Drag to scroll. Tap images, search boxes, links, or BM.", None, 0),
            ("text", u"Toolbar: URL | BM | < | Up/Dn | Z-/Z+ | DL", None, 0),
            ("sep", u"", None, 0),
            ("heading", u"Quick Bookmarks", None, 0),
        ]
        links = []
        i = 0
        while i < len(self.bookmarks):
            lbl, u = self.bookmarks[i]
            links.append((lbl, u))
            items.append(("link", u"[%d] %s" % (i + 1, lbl), u, i + 1))
            i = i + 1
        self._set_items(u"PyBrowser Ready", "", items, links, [])
        self._switch_tab(0)

    def _open_link(self, url, label=u""):
        if _is_media_link(url):
            self.open_media_choice(url, label)
        else:
            self.navigate(url)

    def open_media_choice(self, url, label=u""):
        choices = [
            u"Stream Inside PyBrowser",
            u"Watch 3 min (Nokia MP4)",
            u"Watch 10 min (Nokia MP4)",
            u"Watch Full Video (Nokia MP4)",
            u"Custom start MM:SS (MP4)",
            u"Play Audio Only (MP3)",
            u"Download Raw File",
        ]
        pick = appuifw.popup_menu(choices, u"Play / Stream Video")
        if pick is None:
            return
        if pick == 0:
            self.play_stream_url(url, label or self.cur_title or u"Video Stream")
            return
        if pick == 6:
            self.download_url(url)
            return
        fmt = "mp4"
        dur = 180
        start = "0"
        if pick == 1:
            dur = 180
        elif pick == 2:
            dur = 600
        elif pick == 3:
            dur = 0
        elif pick == 4:
            st = appuifw.query(u"Start time (MM:SS or sec):", "text", u"03:00")
            if st is None:
                return
            start = st.encode("utf-8").strip() or "0"
            dur = 180
        elif pick == 5:
            fmt = "mp3"
            dur = 0
        title_u = self.cur_title or label or u"video"
        if type(title_u) is not type(u""):
            title_u = to_unicode(title_u, "utf-8")
        name_hint = _as_bytes(title_u[:32])
        trans_url = (
            "http://%s:%d/__nokia_media?fmt=%s&dur=%d&start=%s&name=%s&url=%s"
            % (self.proxy_host, self.proxy_port, fmt, dur,
               _url_quote(start), _url_quote(name_hint), _url_quote(url))
        )
        self.download_url(trans_url, auto_open=1, status_label=u"Transcoding on PC & loading %s..." % to_unicode(fmt.upper(), "utf-8"))

    def ask_url(self):
        default = to_unicode(self.cur_url or "http://", "utf-8")
        res = appuifw.query(u"Enter URL:", "text", default)
        if res:
            u = res.encode("utf-8").strip()
            if u.find("://") < 0:
                u = "http://" + u
            self.navigate(u)

    def ask_search(self):
        q = appuifw.query(u"Search (DuckDuckGo):", "text")
        if q:
            enc = _url_quote(q.encode("utf-8").strip())
            self.navigate("https://lite.duckduckgo.com/lite/?q=" + enc)

    def _build_form_pairs(self, form_dict, override_name=None, override_val=None, submit_idx=None):
        pairs = []
        for hk, hv in form_dict.get("hidden", []):
            pairs.append((_as_bytes(hk), _as_bytes(hv)))
        replaced = 0
        for ik, iv, _ip in form_dict.get("inputs", []):
            if override_name is not None and ik == override_name and not replaced:
                pairs.append((_as_bytes(ik), _as_bytes(override_val or u"")))
                replaced = 1
            elif ik:
                pairs.append((_as_bytes(ik), _as_bytes(iv or u"")))
        if override_name and not replaced:
            pairs.append((_as_bytes(override_name), _as_bytes(override_val or u"")))
        if submit_idx is not None:
            subs = form_dict.get("submits", [])
            if 0 <= submit_idx < len(subs):
                sk, sv, _sl = subs[submit_idx]
                if sk:
                    pairs.append((_as_bytes(sk), _as_bytes(sv)))
        return pairs

    def _submit_form(self, form_dict, override_name=None, override_val=None, submit_idx=0):
        action = _as_bytes(form_dict.get("action") or self.cur_url)
        method = (form_dict.get("method") or "get").lower()
        pairs = self._build_form_pairs(form_dict, override_name, override_val, submit_idx)
        encoded = []
        for k, v in pairs:
            if k:
                encoded.append("%s=%s" % (_url_quote(k), _url_quote(v)))
        qs = "&".join(encoded)
        if method == "post":
            self.navigate(action, push=1, method="POST", post_data=qs)
        else:
            if qs:
                sep = (action.find("?") >= 0) and "&" or "?"
                target = action + sep + qs
            else:
                target = action
            self.navigate(target)

    def _activate_input(self, form_dict, field_idx):
        inputs = form_dict.get("inputs", [])
        if not (0 <= field_idx < len(inputs)):
            return
        iname, ival, iplace = inputs[field_idx]
        prompt = iplace or iname or u"Search / Input"
        res = appuifw.query(prompt + u":", "text", ival or u"")
        if res is None:
            return
        inputs[field_idx] = (iname, res, iplace)
        self._submit_form(form_dict, override_name=iname, override_val=res, submit_idx=0)

    def _activate_form_button(self, form_dict, submit_idx):
        self._submit_form(form_dict, submit_idx=submit_idx)

    def ask_page_form(self):
        if not self.cur_forms:
            appuifw.note(u"No search box or form on page", "info")
            return
        if len(self.cur_forms) == 1:
            kind, _lbl, form_dict, idx = self.cur_forms[0]
        else:
            labels = [f[1] for f in self.cur_forms]
            pick = appuifw.popup_menu(labels, u"Page Forms")
            if pick is None:
                return
            kind, _lbl, form_dict, idx = self.cur_forms[pick]
        if kind == "input":
            self._activate_input(form_dict, idx)
        else:
            self._activate_form_button(form_dict, idx)

    def ask_link_num(self):
        if not self.cur_links:
            appuifw.note(u"No links on page", "info")
            return
        n = appuifw.query(u"Link number (1-%d):" % len(self.cur_links), "number")
        if n is not None and 1 <= n <= len(self.cur_links):
            self._open_link(self.cur_links[n - 1][1], self.cur_links[n - 1][0])

    def toggle_fullscreen(self):
        self.fullscreen = not self.fullscreen
        if self.fullscreen:
            appuifw.app.screen = "full"
        else:
            appuifw.app.screen = "normal"
        self.on_resize()

    def open_quick_menu(self):
        lim_lbl = self.max_concurrent_dl and str(self.max_concurrent_dl) or u"Unlim"
        choices = [
            self.fullscreen and u"Exit Fullscreen" or u"Fullscreen",
            u"History (%d)" % len(self.visit_history),
            u"Max parallel DLs: %s" % to_unicode(lim_lbl, "utf-8"),
            u"DL threads: %d" % self.dl_threads,
            u"Page Search / Form",
            u"Stream Video URL...",
            u"Play Downloaded Media...",
            u"Downloads page (%d)" % len(self.downloads),
            u"Download URL...",
            u"Page tab",
            u"Links tab",
            u"Bookmarks tab",
            u"Home",
            self.images_enabled and u"Images: OFF" or u"Images: ON",
            u"Clear finished DLs",
            u"Reload",
            u"Forward",
            u"Proxy settings",
            u"Exit PyBrowser",
        ]
        pick = appuifw.popup_menu(choices, u"Menu")
        if pick is None:
            return
        sel = choices[pick]
        if sel in (u"Fullscreen", u"Exit Fullscreen"):
            self.toggle_fullscreen()
        elif sel[:7] == u"History":
            self.open_history_view()
        elif sel[:16] == u"Max parallel DLs":
            self.ask_max_concurrent_dl()
        elif sel[:10] == u"DL threads":
            self.ask_dl_threads()
        elif sel == u"Page Search / Form":
            self.ask_page_form()
        elif sel == u"Stream Video URL...":
            self.ask_stream_url()
        elif sel == u"Play Downloaded Media...":
            self.open_local_media_picker()
        elif sel[:9] == u"Downloads":
            self.open_downloads_tab()
        elif sel == u"Download URL...":
            self.ask_download_url()
        elif sel == u"Page tab":
            self._switch_tab(0)
        elif sel == u"Links tab":
            self._switch_tab(1)
        elif sel == u"Bookmarks tab":
            self._switch_tab(2)
        elif sel == u"Home":
            self._show_home()
        elif sel[:7] == u"Images:":
            self.toggle_images()
        elif sel == u"Clear finished DLs":
            self.clear_finished_downloads()
        elif sel == u"Reload":
            self.reload_page()
        elif sel == u"Forward":
            self.go_forward()
        elif sel == u"Proxy settings":
            self.ask_proxy()
        elif sel == u"Exit PyBrowser":
            self.quit_app()

    def ask_max_concurrent_dl(self):
        choices = [
            u"1 download at a time",
            u"2 downloads (default)",
            u"3 downloads",
            u"4 downloads",
            u"Unlimited (no limit)",
            u"Custom number...",
        ]
        pick = appuifw.popup_menu(choices, u"Max Simultaneous DLs")
        if pick is None:
            return
        vals = (1, 2, 3, 4, 0)
        if pick < len(vals):
            new_lim = vals[pick]
        else:
            q = appuifw.query(u"Max parallel DLs (0 = unlimited):", "number", self.max_concurrent_dl)
            if q is None:
                return
            new_lim = max(0, min(20, int(q)))
        self.max_concurrent_dl = new_lim
        save_settings(self.max_concurrent_dl, self.dl_threads)
        self._pump_download_queue()
        if not self.hist_view:
            if self.tab == 3:
                self.draw_downloads_page()
            elif self.tab == 0:
                self.draw_page()
        lbl = new_lim and (u"%d" % new_lim) or u"Unlimited"
        appuifw.note(u"Max parallel DLs: %s" % lbl, "conf")

    def ask_dl_threads(self):
        choices = [
            u"1 thread (Single / Off)",
            u"2 threads (Safe w/ browse)",
            u"3 threads (Fast)",
            u"4 threads (Max USB tunnel)",
            u"Custom threads (1-8)...",
        ]
        pick = appuifw.popup_menu(choices, u"Multithreaded DL Splits")
        if pick is None:
            return
        vals = (1, 2, 3, 4)
        if pick < len(vals):
            new_t = vals[pick]
        else:
            q = appuifw.query(u"Threads per download (1-8):", "number", self.dl_threads)
            if q is None:
                return
            new_t = max(1, min(MAX_DL_THREADS, int(q)))
        self.dl_threads = new_t
        save_settings(self.max_concurrent_dl, self.dl_threads)
        if not self.hist_view and self.tab == 3:
            self.draw_downloads_page()
        appuifw.note(u"DL threads: %d (new DLs)" % new_t, "conf")

    def _active_dl_count(self):
        cnt = 0
        for dl in self.downloads:
            if dl.state in ("connecting", "headers", "downloading", "retrying"):
                cnt = cnt + 1
        return cnt

    def _start_or_queue_dl(self, dl):
        lim = self.max_concurrent_dl
        if lim > 0 and self._active_dl_count() >= lim:
            dl.state = "queued"
            dl.speed_bps = 0.0
            dl.notified = 0
            return 0
        dl.resume()
        return 1

    def _pump_download_queue(self):
        lim = self.max_concurrent_dl
        started = 0
        running = self._active_dl_count()
        for dl in self.downloads:
            if lim > 0 and running >= lim:
                break
            if dl.state == "queued":
                dl.resume()
                running = running + 1
                started = started + 1
        if started:
            self._schedule_dl_ui()
        return started

    def open_downloads_tab(self):
        self._switch_tab(3)

    def pause_all_downloads(self):
        cnt = 0
        for dl in self.downloads:
            if dl.state in ("connecting", "headers", "downloading", "retrying"):
                dl.pause()
                cnt = cnt + 1
            elif dl.state == "queued":
                dl.state = "paused"
                dl.speed_bps = 0.0
                cnt = cnt + 1
        if not self.hist_view:
            if self.tab == 3:
                self.draw_downloads_page()
            elif self.tab == 0:
                self.draw_page()
        appuifw.note(u"Paused %d" % cnt, "info")

    def resume_all_downloads(self):
        queued = 0
        for dl in self.downloads:
            if dl.state == "paused":
                dl.state = "queued"
                dl.speed_bps = 0.0
                dl.notified = 0
                queued = queued + 1
        started = self._pump_download_queue()
        if not self.hist_view:
            if self.tab == 3:
                self.draw_downloads_page()
            elif self.tab == 0:
                self.draw_page()
        if queued > started:
            appuifw.note(u"Started %d, queued %d" % (started, queued - started), "info")
        else:
            appuifw.note(u"Resumed %d" % started, "info")

    def clear_finished_downloads(self):
        kept = []
        for dl in self.downloads:
            if dl.state in ("connecting", "headers", "downloading", "paused", "queued", "retrying"):
                kept.append(dl)
        self.downloads = kept
        if not self.hist_view:
            if self.tab == 3:
                self.draw_downloads_page()
            elif self.tab == 0:
                self.draw_page()

    def _schedule_dl_ui(self):
        if self._quitting or self._dl_timer_on:
            return
        has_nb = 0
        for dl in self.downloads:
            if dl.nb_mode and dl.state in ("connecting", "headers", "downloading"):
                has_nb = 1
                break
        interval = has_nb and 0.02 or 0.4
        self._dl_timer_on = 1
        try:
            self._dl_timer.after(interval, self._on_dl_tick)
        except Exception:
            self._dl_timer_on = 0

    def _on_dl_tick(self):
        self._dl_timer_on = 0
        if self._quitting:
            return
        try:
            now = time.time()
            active = 0
            has_nb = 0
            notify_done = []
            notify_err = []
            for dl in self.downloads:
                if dl.state == "retrying" and now >= dl.retry_at:
                    dl.resume()
                elif dl.nb_mode and dl.state in ("connecting", "headers", "downloading"):
                    dl.poll_step()
                elif dl.parts and dl.state == "downloading":
                    dl._sync_parts()
                if dl.state in ("connecting", "headers", "downloading", "retrying"):
                    dl.update_speed_idle(now)
                    active = active + 1
                    if dl.nb_mode and dl.state != "retrying":
                        has_nb = 1
                elif dl.state == "done" and not dl.notified:
                    dl.notified = 1
                    notify_done.append(dl)
                elif dl.state == "error" and not dl.notified:
                    dl.notified = 1
                    notify_err.append(dl)

            started = self._pump_download_queue()
            if started:
                active = active + started

            self._dl_ui_ticks = self._dl_ui_ticks + 1
            should_draw = (not has_nb) or (self._dl_ui_ticks % 25 == 0) or notify_done or notify_err or started
            if should_draw and not self.drag_active and not self.hist_view and not self.player_view:
                if self.tab == 0:
                    self.draw_page()
                elif self.tab == 3:
                    self.draw_downloads_page()

            for dl in notify_done:
                fn_u = to_unicode(os.path.basename(dl.path or dl.fname), "utf-8")
                sz_u = to_unicode(_format_size(dl.written), "utf-8")
                if dl.auto_open:
                    if appuifw.query(u"Ready! Play %s (%s)?" % (fn_u, sz_u), "query"):
                        try:
                            appuifw.Content_handler().open(to_unicode(dl.path, "utf-8"))
                        except Exception, oe:
                            appuifw.note(u"Open failed: %s" % to_unicode(str(oe), "utf-8"), "error")
                else:
                    appuifw.note(u"Downloaded %s (%s)" % (fn_u, sz_u), "conf")

            for dl in notify_err:
                appuifw.note(u"DL #%d failed: %s" % (dl.id, to_unicode(dl.err[:40], "utf-8")), "error")

            if active > 0:
                self._schedule_dl_ui()
        except Exception:
            _log_crash("_on_dl_tick")

    def start_download(self, url, auto_open=0):
        self._dl_seq = self._dl_seq + 1
        dl = BgDownload(self._dl_seq, url, self.proxy_host, self.proxy_port, auto_open=auto_open, dl_threads=self.dl_threads)
        dl.state = "queued"
        self.downloads.append(dl)
        started = self._start_or_queue_dl(dl)
        self._schedule_dl_ui()
        if not self.hist_view and not self.player_view:
            if self.tab == 3:
                self.draw_downloads_page()
            elif self.tab == 0:
                self.draw_page()
        if started:
            appuifw.note(u"DL #%d started (%dT)" % (dl.id, self.dl_threads), "info")
        else:
            appuifw.note(u"DL #%d queued (limit %d)" % (dl.id, self.max_concurrent_dl), "info")

    def _adopt_download(self, sock, status, headers, rest, final_url):
        self._dl_seq = self._dl_seq + 1
        dl = BgDownload(self._dl_seq, final_url, self.proxy_host, self.proxy_port, auto_open=0, dl_threads=self.dl_threads)
        self.downloads.append(dl)
        lim = self.max_concurrent_dl
        if lim > 0 and self._active_dl_count() >= lim:
            try:
                sock.close()
            except Exception:
                pass
            dl.state = "queued"
            msg = u"DL #%d queued (limit %d)" % (dl.id, lim)
        else:
            dl.adopt(sock, status, headers, rest, final_url)
            msg = u"DL #%d started in background" % dl.id
        self._schedule_dl_ui()
        if not self.hist_view and not self.player_view:
            if self.tab == 3:
                self.draw_downloads_page()
            elif self.tab == 0:
                self.draw_page()
        appuifw.note(msg, "info")

    def ask_downloads_list(self):
        self.open_downloads_tab()

    def ask_download_choice(self):
        choices = [u"Downloads page (%d)" % len(self.downloads), u"Download URL..."]
        if self.cur_links:
            choices.append(u"Download link #...")
        if self.cur_url:
            choices.append(u"Download current page")
        idx = appuifw.popup_menu(choices, u"Download")
        if idx is None:
            return
        sel = choices[idx]
        if sel[:14] == u"Downloads page":
            self.open_downloads_tab()
        elif sel == u"Download URL...":
            self.ask_download_url()
        elif sel == u"Download link #...":
            self.ask_download_link()
        else:
            self.download_url(self.cur_url)

    def ask_download_url(self):
        default = to_unicode(self.cur_url or "http://", "utf-8")
        res = appuifw.query(u"Download URL:", "text", default)
        if res:
            u = res.encode("utf-8").strip()
            if u.find("://") < 0:
                u = "http://" + u
            self.download_url(u)

    def ask_download_link(self):
        if not self.cur_links:
            appuifw.note(u"No links on page", "info")
            return
        n = appuifw.query(u"Download link # (1-%d):" % len(self.cur_links), "number")
        if n is not None and 1 <= n <= len(self.cur_links):
            self.download_url(self.cur_links[n - 1][1])

    def _save_and_refresh_bookmarks(self):
        save_bookmarks(self.bookmarks)
        if not self.cur_url:
            self._show_home()
        elif self.tab == 2:
            self.draw_bookmarks_page()

    def open_bookmarks_tab(self):
        self._switch_tab(2)

    def ask_bookmark_menu(self):
        choices = [u"Open Bookmarks tab"]
        if self.cur_url:
            choices.append(u"Bookmark current page")
        choices.append(u"Add custom URL bookmark...")
        if self.bookmarks:
            choices.append(u"Delete bookmark...")
        choices.append(u"Go to Home")
        pick = appuifw.popup_menu(choices, u"Bookmarks")
        if pick is None:
            return
        sel = choices[pick]
        if sel == u"Open Bookmarks tab":
            self.open_bookmarks_tab()
        elif sel == u"Bookmark current page":
            self.add_bookmark()
        elif sel == u"Add custom URL bookmark...":
            self.add_custom_bookmark()
        elif sel == u"Delete bookmark...":
            self.delete_bookmark()
        elif sel == u"Go to Home":
            self._show_home()

    def add_bookmark(self):
        if not self.cur_url:
            appuifw.note(u"Open a page first", "info")
            return
        name = appuifw.query(u"Bookmark name:", "text", self.cur_title[:40] or u"Page")
        if name:
            self.bookmarks.append((name.strip(), self.cur_url))
            self._save_and_refresh_bookmarks()
            appuifw.note(u"Bookmark saved", "conf")

    def add_custom_bookmark(self):
        default = to_unicode(self.cur_url or "https://", "utf-8")
        u_in = appuifw.query(u"Bookmark URL:", "text", default)
        if not u_in:
            return
        u = u_in.encode("utf-8").strip()
        if u.find("://") < 0:
            u = "http://" + u
        name = appuifw.query(u"Bookmark name:", "text", to_unicode(u[:32], "utf-8"))
        if name:
            self.bookmarks.append((name.strip(), u))
            self._save_and_refresh_bookmarks()
            appuifw.note(u"Bookmark saved", "conf")

    def rename_bookmark(self):
        if not self.bookmarks:
            appuifw.note(u"No bookmarks", "info")
            return
        labels = [b[0] for b in self.bookmarks]
        idx = appuifw.popup_menu(labels, u"Rename bookmark")
        if idx is None:
            return
        old_name, url = self.bookmarks[idx]
        new_name = appuifw.query(u"New name:", "text", old_name)
        if new_name:
            self.bookmarks[idx] = (new_name.strip(), url)
            self._save_and_refresh_bookmarks()
            appuifw.note(u"Bookmark renamed", "conf")

    def delete_bookmark(self):
        if not self.bookmarks:
            appuifw.note(u"No bookmarks", "info")
            return
        labels = [b[0] for b in self.bookmarks]
        idx = appuifw.popup_menu(labels, u"Delete bookmark")
        if idx is None:
            return
        removed = self.bookmarks[idx][0]
        del self.bookmarks[idx]
        self._save_and_refresh_bookmarks()
        appuifw.note(u"Deleted: %s" % removed[:24], "conf")

    def reset_bookmarks(self):
        if appuifw.query(u"Reset bookmarks to defaults?", "query"):
            self.bookmarks = list(DEFAULT_BOOKMARKS)
            self._save_and_refresh_bookmarks()
            appuifw.note(u"Defaults restored", "conf")

    def ask_proxy(self):
        cur = to_unicode("%s:%d" % (self.proxy_host, self.proxy_port), "utf-8")
        val = appuifw.query(u"Proxy host:port:", "text", cur)
        if val:
            s = val.encode("utf-8").strip()
            if s.find(":") >= 0:
                h, p = s.split(":", 1)
                try:
                    self.proxy_port = int(p)
                    self.proxy_host = h.strip()
                    appuifw.note(u"Proxy updated", "conf")
                except Exception:
                    appuifw.note(u"Invalid port", "error")

    def go_back(self):
        if self.hist_pos > 0:
            self.hist_pos = self.hist_pos - 1
            self.navigate(self.history[self.hist_pos], push=0)
        else:
            appuifw.note(u"At oldest page", "info")

    def go_forward(self):
        if self.hist_pos + 1 < len(self.history):
            self.hist_pos = self.hist_pos + 1
            self.navigate(self.history[self.hist_pos], push=0)
        else:
            appuifw.note(u"At newest page", "info")

    def reload_page(self):
        if self.cur_url:
            self.navigate(self.cur_url, push=0)

    def on_back_or_exit(self):
        if self.player_view:
            self.player_close()
            return
        if self.hist_view:
            self.hist_view = 0
            self._redraw_active_tab()
            return
        if self.tab != 0:
            self._switch_tab(0)
            return
        if self.hist_pos > 0:
            self.go_back()
            return
        self.quit_app()

    def quit_app(self):
        self._quitting = 1
        self._player_cleanup()
        try:
            self._dl_timer.cancel()
        except Exception:
            pass
        for dl in self.downloads:
            if dl.state in ("connecting", "headers", "downloading"):
                dl.cancel()
        self.canvas = None
        try:
            appuifw.app.screen = "normal"
            appuifw.app.set_tabs([], None)
        except Exception:
            pass
        self._clear_page_imgs()
        self.lock.signal()

    # ------------------------------------------------------------------
    # In-App Video / Audio Player & Local Media Support
    # ------------------------------------------------------------------

    def _ext_lower(self, path):
        if not path:
            return ""
        base = os.path.basename(_as_bytes(path)).lower()
        dot = base.rfind(".")
        if dot >= 0:
            return base[dot:]
        return ""

    def ask_stream_url(self):
        default = to_unicode(self.cur_url or "http://", "utf-8")
        res = appuifw.query(u"Stream Video URL:", "text", default)
        if not res:
            return
        u = res.encode("utf-8").strip()
        if u.find("://") < 0:
            u = "http://" + u
        self.play_stream_url(u, u"Video Stream")

    def open_local_media_picker(self):
        items = _scan_local_media()
        if not items:
            appuifw.note(u"No media in E:\\Downloads or E:\\Videos", "info")
            return
        labels = []
        for _mt, _full, fn, sz in items:
            labels.append(u"%s (%s)" % (
                to_unicode(fn, "utf-8"),
                to_unicode(_format_size(sz), "utf-8"),
            ))
        pick = appuifw.popup_menu(labels, u"Downloaded Media")
        if pick is None:
            return
        _mt, full, fn, _sz = items[pick]
        title_u = to_unicode(fn, "utf-8")
        ext = self._ext_lower(full)
        if ext in AUDIO_EXTS:
            self.play_local_audio(full, title_u)
        else:
            self._open_local_video_choice(full, title_u)

    def open_downloaded_item(self, dl):
        path = dl.path
        if not path or not os.path.exists(path):
            appuifw.note(u"File not found on disk", "error")
            return
        title_u = to_unicode(os.path.basename(path or dl.fname), "utf-8")
        ext = self._ext_lower(path)
        if ext in AUDIO_EXTS:
            self.play_local_audio(path, title_u)
        elif ext in VIDEO_EXTS:
            self._open_local_video_choice(path, title_u)
        else:
            try:
                appuifw.Content_handler().open(to_unicode(path, "utf-8"))
            except Exception, oe:
                appuifw.note(u"Open failed: %s" % to_unicode(str(oe), "utf-8"), "error")

    def _open_local_video_choice(self, path, title_u):
        choices = [
            u"Play in RealPlayer (Offline)",
            u"Stream Inside PyBrowser (via PC)",
        ]
        pick = appuifw.popup_menu(choices, title_u[:28])
        if pick is None:
            return
        if pick == 0:
            try:
                appuifw.Content_handler().open(to_unicode(path, "utf-8"))
            except Exception, oe:
                appuifw.note(u"RealPlayer failed: %s" % to_unicode(str(oe), "utf-8"), "error")
            return
        stream_url = self._upload_local_media_to_proxy(path, title_u)
        if stream_url:
            self.play_stream_url(stream_url, title_u)

    def _upload_local_media_to_proxy(self, path, title_u=u"Local Video"):
        self._player_cleanup()
        self.player_view = 1
        self.pl_title = title_u
        self.pl_loading = 1
        self.pl_status = u"Uploading to PC..."
        self._ensure_img()
        self.draw_player()
        sock = None
        fh = None
        try:
            try:
                total_sz = os.path.getsize(path)
                if total_sz <= 0:
                    appuifw.note(u"Empty file", "error")
                    self.player_close()
                    return ""
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    sock.settimeout(60)
                except Exception:
                    pass
                sock.connect((self.proxy_host, int(self.proxy_port)))
                fname = os.path.basename(path)
                hdr = (
                    "POST http://%s:%d/__nokia_stream_upload?name=%s HTTP/1.0\r\n"
                    "Host: %s:%d\r\n"
                    "Content-Length: %d\r\n"
                    "Connection: close\r\n\r\n"
                    % (self.proxy_host, self.proxy_port, _url_quote(fname),
                       self.proxy_host, self.proxy_port, total_sz)
                )
                sock.sendall(hdr)
                fh = open(path, "rb")
                sent = 0
                last_draw = time.time()
                while sent < total_sz and self.player_view and not self._quitting:
                    blk = fh.read(32768)
                    if not blk:
                        break
                    sock.sendall(blk)
                    sent = sent + len(blk)
                    now = time.time()
                    if now - last_draw >= 0.4:
                        pct = min(100, int((sent * 100.0) / max(1, total_sz)))
                        self.pl_status = u"Uploading to PC: %d%% (%s)" % (
                            pct, to_unicode(_format_size(sent), "utf-8")
                        )
                        self.draw_player()
                        last_draw = now
                    try:
                        e32.ao_yield()
                    except Exception:
                        pass
                if not self.player_view or self._quitting:
                    return ""
                self.pl_status = u"PC indexing video..."
                self.draw_player()
                chunks = []
                while 1:
                    rb = sock.recv(8192)
                    if not rb:
                        break
                    chunks.append(rb)
                raw_resp = "".join(chunks)
                sep = raw_resp.find("\r\n\r\n")
                if sep >= 0:
                    body = raw_resp[sep + 4:]
                else:
                    body = raw_resp
                meta = _parse_json_flat(body)
                if meta.get("ok") and meta.get("url"):
                    return _as_bytes(meta.get("url"))
                err = meta.get("error") or "Upload rejected"
                appuifw.note(u"Upload error: %s" % to_unicode(err, "utf-8"), "error")
                self.player_close()
                return ""
            except Exception, e:
                appuifw.note(u"Upload failed: %s" % to_unicode(str(e)[:50], "utf-8"), "error")
                self.player_close()
                return ""
        finally:
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    def _pl_stop_sound(self):
        self.pl_snd_gen = self.pl_snd_gen + 1
        if self.pl_snd is not None:
            try:
                self.pl_snd.stop()
            except Exception:
                pass
            try:
                self.pl_snd.close()
            except Exception:
                pass
            self.pl_snd = None
        self.pl_snd_started = 0
        self.pl_snd_ended = 0

    def _pl_apply_volume(self):
        if self.pl_vol_pct < 0:
            self.pl_vol_pct = 0
        if self.pl_vol_pct > 100:
            self.pl_vol_pct = 100
        if self.pl_snd is None:
            return
        try:
            mx = self.pl_snd.max_volume()
            if mx <= 0:
                mx = 10
            if self.pl_vol_pct == 0:
                vol = 0
            else:
                vol = int((mx * self.pl_vol_pct + 50) / 100)
                if vol < 1:
                    vol = 1
            self.pl_snd.set_volume(vol)
        except Exception:
            pass

    def _pl_on_snd_cb(self, prev, cur, err, gen=None):
        try:
            if gen is not None and gen != self.pl_snd_gen:
                return
            if err != 0:
                self.pl_snd_ended = 1
                return
            if audio is not None and prev == audio.EPlaying and cur == audio.EOpen:
                self.pl_snd_ended = 1
        except Exception:
            pass

    def _pl_open_and_play_audio(self, path, expected_ms=0, seek_ms=0, start_play=1):
        self._pl_stop_sound()
        if audio is None or not path or not os.path.exists(path):
            return 0
        try:
            self.pl_snd_gen = self.pl_snd_gen + 1
            gen = self.pl_snd_gen
            self.pl_snd = audio.Sound.open(to_unicode(path, "utf-8"))
            raw_dur = 0
            try:
                raw_dur = int(self.pl_snd.duration())
            except Exception:
                raw_dur = 0
            # PyS60 audio.Sound returns microseconds on S60; handle ms fallback cleanly.
            if expected_ms > 0:
                if raw_dur > expected_ms * 50:
                    self.pl_snd_unit = 1000
                elif IN_S60 and raw_dur <= 0:
                    self.pl_snd_unit = 1000
                else:
                    self.pl_snd_unit = 1
            else:
                self.pl_snd_unit = (IN_S60 or raw_dur > 600000) and 1000 or 1
                if raw_dur > 0:
                    self.pl_total_ms = int(raw_dur / self.pl_snd_unit)
            self._pl_apply_volume()
            if seek_ms > 0:
                try:
                    self.pl_snd.set_position(int(seek_ms * self.pl_snd_unit))
                except Exception:
                    pass
            self.pl_seg_t0 = time.time() - (seek_ms / 1000.0)
            self.pl_pause_ms = seek_ms
            if start_play:
                self.pl_snd_ended = 0
                self.pl_snd_started = 1
                self.pl_snd.play(1, 0, lambda pr, cu, er, g=gen: self._pl_on_snd_cb(pr, cu, er, g))
                self._pl_apply_volume()
            return 1
        except Exception:
            self._pl_stop_sound()
            return 0

    def _pl_cancel_downloads(self):
        if self.pl_cur_dl is not None:
            try:
                self.pl_cur_dl.cancel()
            except Exception:
                pass
            self.pl_cur_dl = None
        if self.pl_prefetch_dl is not None:
            try:
                self.pl_prefetch_dl.cancel()
            except Exception:
                pass
            self.pl_prefetch_dl = None

    def _pl_cancel_timer(self):
        try:
            self._pl_timer.cancel()
        except Exception:
            pass
        self._pl_timer_on = 0

    def _pl_schedule_timer(self, delay_s=0.06):
        self._pl_cancel_timer()
        if not self.player_view or self._quitting:
            return
        try:
            self._pl_timer_on = 1
            self._pl_timer.after(delay_s, self._pl_tick)
        except Exception:
            self._pl_timer_on = 0

    def _player_cleanup(self):
        self._pl_cancel_timer()
        self._pl_stop_sound()
        self._pl_cancel_downloads()
        if self.pl_vimg is not None:
            try:
                if hasattr(self.pl_vimg, "close"):
                    self.pl_vimg.close()
            except Exception:
                pass
            self.pl_vimg = None
        self.pl_vimg_size = (0, 0)
        self.pl_cur_data = None
        self.pl_prefetch_data = None
        self.pl_prefetch_seg = -1
        self.pl_local_audio = ""
        self.pl_url = ""
        self.pl_loading = 0
        self.pl_paused = 0
        self.pl_last_fidx = -1
        self.pl_last_ui_ms = -1

    def player_close(self):
        self._player_cleanup()
        self.player_view = 0
        if not self._quitting:
            try:
                appuifw.app.screen = self.fullscreen and "full" or "normal"
            except Exception:
                pass
            self.on_resize()

    def play_local_audio(self, path, title=u"Audio"):
        self._player_cleanup()
        self.player_view = 1
        self.pl_local_audio = path
        self.pl_title = to_unicode(title or os.path.basename(path), "utf-8")
        self.pl_paused = 0
        self.pl_loading = 0
        self.pl_total_ms = 0
        self.pl_status = u"Offline Audio"
        self._ensure_img()
        ok = self._pl_open_and_play_audio(path, expected_ms=0, seek_ms=0, start_play=1)
        if not ok:
            self.pl_status = u"Cannot play audio file"
            self.pl_paused = 1
        self.draw_player()
        if ok:
            self._pl_schedule_timer(0.2)

    def play_stream_url(self, url, title=u"Video Stream"):
        self._player_cleanup()
        self.player_view = 1
        self.pl_url = _unwrap_ddg_url(_as_bytes(url))
        self.pl_title = to_unicode(title or u"Video Stream", "utf-8")
        self.pl_paused = 0
        self.pl_loading = 1
        self.pl_status = u"Probing video on PC..."
        self.pl_total_ms = 0
        self.pl_total_segs = 0
        self.pl_cur_seg = 0
        self._pl_jpg_path = _stream_frame_tmp_path()
        self._pl_jpg_dir = os.path.dirname(self._pl_jpg_path)
        self._pl_audio_dir = _stream_audio_dir()
        self._ensure_img()
        self.draw_player()

        info_url = (
            "http://%s:%d/__nokia_stream_info?url=%s&seg_dur=%d"
            % (self.proxy_host, self.proxy_port, _url_quote(self.pl_url), STREAM_SEG_DUR)
        )
        sock = None
        try:
            try:
                sock, status, headers, rest, _final = http_open(
                    info_url, self.proxy_host, self.proxy_port, accept_gzip=0
                )
                body = read_body_bytes(sock, headers, rest, 32768)
            except Exception, e:
                self.pl_loading = 0
                self.pl_status = u"Probe error: %s" % to_unicode(str(e)[:40], "utf-8")
                self.draw_player()
                return
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

        if not self.player_view or self._quitting:
            return
        meta = _parse_json_flat(body)
        if not meta.get("ok"):
            err = meta.get("error") or ("HTTP %d" % status)
            self.pl_loading = 0
            self.pl_status = u"Error: %s" % to_unicode(err[:42], "utf-8")
            self.draw_player()
            return
        self.pl_total_ms = int(meta.get("duration_ms") or 0)
        self.pl_total_segs = int(meta.get("total_segs") or 0)
        if self.pl_total_segs == 0 and self.pl_total_ms > 0:
            seg_ms = STREAM_SEG_DUR * 1000
            self.pl_total_segs = int((self.pl_total_ms + seg_ms - 1) / seg_ms)
        self._pl_load_seg(0, seek_in_seg_ms=0)

    def _pl_seg_url(self, seg_idx):
        _pname, pw, pf, pq = STREAM_PRESETS[self.pl_preset_idx]
        return (
            "http://%s:%d/__nokia_stream_seg?url=%s&seg=%d&seg_dur=%d&fps=%d&w=%d&q=%d&prefetch=1"
            % (self.proxy_host, self.proxy_port, _url_quote(self.pl_url),
               seg_idx, STREAM_SEG_DUR, pf, pw, pq)
        )

    def _pl_start_dl(self, url):
        dl = BgDownload(0, url, self.proxy_host, self.proxy_port, auto_open=0)
        dl.mem_mode = 1
        dl.mem_chunks = []
        dl.max_mem = MAX_STREAM_SEG_BYTES
        dl.start()
        return dl

    def _pl_load_seg(self, seg_idx, seek_in_seg_ms=0):
        self._pl_stop_sound()
        if self.pl_cur_dl is not None:
            try:
                self.pl_cur_dl.cancel()
            except Exception:
                pass
            self.pl_cur_dl = None
        self.pl_cur_seg = seg_idx
        self.pl_pending_seek_ms = max(0, int(seek_in_seg_ms))
        if self.pl_prefetch_seg == seg_idx and self.pl_prefetch_data is not None:
            data = self.pl_prefetch_data
            self.pl_prefetch_data = None
            self.pl_prefetch_seg = -1
            self._pl_activate_seg(seg_idx, data, self.pl_pending_seek_ms)
            return
        if self.pl_prefetch_seg == seg_idx and self.pl_prefetch_dl is not None:
            self.pl_cur_dl = self.pl_prefetch_dl
            self.pl_prefetch_dl = None
            self.pl_prefetch_seg = -1
        else:
            self.pl_cur_dl = self._pl_start_dl(self._pl_seg_url(seg_idx))
        self.pl_cur_data = None
        self.pl_loading = 1
        self.pl_status = u"Buffering seg %d..." % (seg_idx + 1)
        self.draw_player()
        self._pl_schedule_timer(0.05)

    def _pl_start_prefetch(self, next_seg):
        if self.pl_total_segs > 0 and next_seg >= self.pl_total_segs:
            return
        if self.pl_prefetch_seg == next_seg and (
            self.pl_prefetch_data is not None or self.pl_prefetch_dl is not None
        ):
            return
        if self.pl_prefetch_dl is not None:
            try:
                self.pl_prefetch_dl.cancel()
            except Exception:
                pass
            self.pl_prefetch_dl = None
        self.pl_prefetch_data = None
        self.pl_prefetch_seg = next_seg
        self.pl_prefetch_dl = self._pl_start_dl(self._pl_seg_url(next_seg))

    def _pl_render_frame(self, parsed, fidx):
        frames = parsed.get("frames")
        if not frames:
            return
        if fidx < 0:
            fidx = 0
        if fidx >= len(frames):
            fidx = len(frames) - 1
        if fidx == self.pl_last_fidx:
            return
        off, flen = frames[fidx]
        jpg_bytes = parsed["blob"][off:off + flen]
        fw = parsed["fw"]
        fh = parsed["fh"]
        if self._pl_jpg_dir:
            jpath = os.path.join(self._pl_jpg_dir, "f_%d.jpg" % (fidx % 2))
        else:
            jpath = self._pl_jpg_path
        try:
            out = open(jpath, "wb")
            try:
                out.write(jpg_bytes)
            finally:
                out.close()
            if self.pl_vimg is None or self.pl_vimg_size != (fw, fh):
                if self.pl_vimg is not None and hasattr(self.pl_vimg, "close"):
                    try:
                        self.pl_vimg.close()
                    except Exception:
                        pass
                self.pl_vimg = graphics.Image.new((fw, fh), mode="RGB16")
                self.pl_vimg_size = (fw, fh)
            self.pl_vimg.load(to_unicode(jpath, "utf-8"))
            self.pl_last_fidx = fidx
        except Exception:
            pass

    def _pl_activate_seg(self, seg_idx, parsed, seek_in_seg_ms=0):
        self.pl_cur_seg = seg_idx
        self.pl_cur_data = parsed
        self.pl_loading = 0
        self.pl_status = u""
        self.pl_last_fidx = -1
        raw_seg_ms = int(parsed.get("seg_ms") or 0)
        if (not parsed.get("frames")) and ((not parsed.get("audio")) or raw_seg_ms < 200):
            self._pl_stop_sound()
            self.pl_paused = 1
            self.pl_pause_ms = 0
            self.pl_status = u"Finished"
            self.draw_player()
            return
        seg_ms = max(1000, raw_seg_ms or (STREAM_SEG_DUR * 1000))
        # Repair underestimated ffprobe header durations (e.g. fragmented streams reporting 3.04s)
        if seg_ms >= (STREAM_SEG_DUR * 1000) - 1500:
            if self.pl_total_segs <= seg_idx + 1:
                self.pl_total_segs = seg_idx + 2
            min_ms = (seg_idx + 1) * STREAM_SEG_DUR * 1000
            if self.pl_total_ms < min_ms:
                self.pl_total_ms = min_ms
        if seek_in_seg_ms >= seg_ms:
            seek_in_seg_ms = max(0, seg_ms - 250)
        fidx = int((seek_in_seg_ms * parsed["fps_x100"]) / 100000)
        self._pl_render_frame(parsed, fidx)

        audio_bytes = parsed.get("audio") or ""
        if audio_bytes:
            apath = os.path.join(self._pl_audio_dir, "pyv_a_%d.mp3" % (seg_idx % 2))
            try:
                afh = open(apath, "wb")
                try:
                    afh.write(audio_bytes)
                finally:
                    afh.close()
                self._pl_open_and_play_audio(
                    apath, expected_ms=seg_ms, seek_ms=seek_in_seg_ms,
                    start_play=(not self.pl_paused)
                )
            except Exception:
                self.pl_seg_t0 = time.time() - (seek_in_seg_ms / 1000.0)
                self.pl_pause_ms = seek_in_seg_ms
        else:
            self.pl_seg_t0 = time.time() - (seek_in_seg_ms / 1000.0)
            self.pl_pause_ms = seek_in_seg_ms

        self.draw_player()
        self._pl_start_prefetch(seg_idx + 1)
        if (not self.pl_paused) or (self.pl_prefetch_dl is not None):
            self._pl_schedule_timer(0.06)

    def _pl_cur_pos_in_seg_ms(self):
        if self.pl_paused:
            return self.pl_pause_ms
        if self.pl_snd is not None and self.pl_snd_unit > 0:
            try:
                p = int(self.pl_snd.current_position())
                if p >= 0:
                    return int(p / self.pl_snd_unit)
            except Exception:
                pass
        return max(0, int((time.time() - self.pl_seg_t0) * 1000))

    def _pl_pump_dl(self, dl, max_steps=6):
        if dl is None:
            return 0
        for _i in range(max_steps):
            if dl.state in ("done", "error", "cancelled", "paused"):
                break
            if not dl.poll_step():
                break
        return dl.state in ("done", "error")

    def _pl_tick(self):
        self._pl_timer_on = 0
        if not self.player_view or self._quitting:
            return
        try:
            # 1. Poll active segment download
            if self.pl_cur_dl is not None:
                self._pl_pump_dl(self.pl_cur_dl, max_steps=8)
                if self.pl_cur_dl.state == "done":
                    blob = "".join(self.pl_cur_dl.mem_chunks)
                    self.pl_cur_dl = None
                    parsed = _parse_pyv1(blob)
                    if parsed is None:
                        self.pl_loading = 0
                        self.pl_status = u"Invalid stream segment"
                        self.draw_player()
                        return
                    self._pl_activate_seg(self.pl_cur_seg, parsed, getattr(self, "pl_pending_seek_ms", 0))
                    return
                if self.pl_cur_dl.state == "error":
                    err = self.pl_cur_dl.err or "download error"
                    self.pl_cur_dl = None
                    self.pl_loading = 0
                    self.pl_status = u"Stream error: %s" % to_unicode(err[:36], "utf-8")
                    self.draw_player()
                    return
                if self.pl_cur_dl.written > 0:
                    self.pl_status = u"Buffering seg %d (%s)..." % (
                        self.pl_cur_seg + 1,
                        to_unicode(_format_size(self.pl_cur_dl.written), "utf-8"),
                    )
                    self.draw_player()
                self._pl_schedule_timer(0.06)
                return

            # 2. Poll prefetch segment download in background
            if self.pl_prefetch_dl is not None:
                self._pl_pump_dl(self.pl_prefetch_dl, max_steps=4)
                if self.pl_prefetch_dl.state == "done":
                    blob = "".join(self.pl_prefetch_dl.mem_chunks)
                    self.pl_prefetch_dl = None
                    self.pl_prefetch_data = _parse_pyv1(blob)
                elif self.pl_prefetch_dl.state == "error":
                    self.pl_prefetch_dl = None

            # 3. Local offline audio mode
            if self.pl_local_audio:
                pos_ms = self._pl_cur_pos_in_seg_ms()
                if not self.pl_paused and (
                    self.pl_snd_ended or (self.pl_total_ms > 0 and pos_ms >= self.pl_total_ms - 80)
                ):
                    self._pl_stop_sound()
                    self.pl_paused = 1
                    self.pl_pause_ms = self.pl_total_ms
                    self.pl_status = u"Finished"
                    self.draw_player()
                    return
                sec = int(pos_ms / 1000)
                if sec != self.pl_last_ui_ms:
                    self.pl_last_ui_ms = sec
                    self.draw_player()
                if not self.pl_paused:
                    self._pl_schedule_timer(0.25)
                return

            # 4. Streaming video mode A/V frame sync
            if self.pl_paused or self.pl_cur_data is None:
                if self.pl_prefetch_dl is not None:
                    self._pl_schedule_timer(0.10)
                return

            pos_ms = self._pl_cur_pos_in_seg_ms()
            seg_ms = max(1000, int(self.pl_cur_data.get("seg_ms") or (STREAM_SEG_DUR * 1000)))
            if self.pl_snd_ended or pos_ms >= seg_ms - 80:
                next_seg = self.pl_cur_seg + 1
                is_short_end = (seg_ms < (STREAM_SEG_DUR * 1000) - 1500)
                if is_short_end or (self.pl_total_segs > 1 and next_seg >= self.pl_total_segs and seg_ms < (STREAM_SEG_DUR * 1000) - 500):
                    self._pl_stop_sound()
                    self.pl_paused = 1
                    self.pl_pause_ms = seg_ms
                    self.pl_status = u"Finished"
                    self.draw_player()
                    return
                self._pl_load_seg(next_seg, 0)
                return

            fidx = int((pos_ms * self.pl_cur_data["fps_x100"]) / 100000)
            need_draw = 0
            if fidx != self.pl_last_fidx:
                self._pl_render_frame(self.pl_cur_data, fidx)
                need_draw = 1
            sec = int(pos_ms / 1000)
            if sec != self.pl_last_ui_ms:
                self.pl_last_ui_ms = sec
                need_draw = 1
            if need_draw:
                self.draw_player()
            self._pl_schedule_timer(0.06)
        except Exception:
            _log_crash("_pl_tick")

    def pl_toggle_pause(self):
        if self.pl_loading:
            return
        if self.pl_paused:
            self.pl_paused = 0
            self.pl_status = self.pl_local_audio and u"Offline Audio" or u""
            resume_ms = self.pl_pause_ms
            if self.pl_local_audio:
                self._pl_open_and_play_audio(
                    self.pl_local_audio, expected_ms=0, seek_ms=resume_ms, start_play=1
                )
            elif self.pl_cur_data is not None:
                seg_ms = max(1000, int(self.pl_cur_data.get("seg_ms") or (STREAM_SEG_DUR * 1000)))
                if resume_ms >= seg_ms - 100:
                    resume_ms = 0
                apath = os.path.join(self._pl_audio_dir, "pyv_a_%d.mp3" % (self.pl_cur_seg % 2))
                if os.path.exists(apath):
                    self._pl_open_and_play_audio(apath, expected_ms=seg_ms, seek_ms=resume_ms, start_play=1)
                else:
                    self.pl_seg_t0 = time.time() - (resume_ms / 1000.0)
            self.draw_player()
            self._pl_schedule_timer(self.pl_local_audio and 0.25 or 0.06)
        else:
            self.pl_pause_ms = self._pl_cur_pos_in_seg_ms()
            self.pl_paused = 1
            self._pl_stop_sound()
            self.draw_player()

    def _pl_global_pos_ms(self):
        if self.pl_local_audio:
            return self._pl_cur_pos_in_seg_ms()
        return self.pl_cur_seg * STREAM_SEG_DUR * 1000 + self._pl_cur_pos_in_seg_ms()

    def pl_seek_abs_ms(self, target_ms):
        if target_ms < 0:
            target_ms = 0
        if self.pl_total_ms > 0 and target_ms > self.pl_total_ms:
            target_ms = max(0, self.pl_total_ms - 500)
        if self.pl_local_audio:
            self.pl_pause_ms = int(target_ms)
            if not self.pl_paused:
                self._pl_open_and_play_audio(
                    self.pl_local_audio, expected_ms=0, seek_ms=self.pl_pause_ms, start_play=1
                )
                self._pl_schedule_timer(0.25)
            self.draw_player()
            return
        if not self.pl_url:
            return
        seg_ms = STREAM_SEG_DUR * 1000
        new_seg = int(target_ms / seg_ms)
        if self.pl_total_segs > 0 and new_seg >= self.pl_total_segs:
            new_seg = self.pl_total_segs - 1
        in_seg_ms = int(target_ms - new_seg * seg_ms)
        if new_seg == self.pl_cur_seg and self.pl_cur_data is not None and not self.pl_loading:
            self.pl_pause_ms = in_seg_ms
            self.pl_last_fidx = -1
            fidx = int((in_seg_ms * self.pl_cur_data["fps_x100"]) / 100000)
            self._pl_render_frame(self.pl_cur_data, fidx)
            if not self.pl_paused:
                apath = os.path.join(self._pl_audio_dir, "pyv_a_%d.mp3" % (new_seg % 2))
                cseg_ms = max(1000, int(self.pl_cur_data.get("seg_ms") or seg_ms))
                if os.path.exists(apath):
                    self._pl_open_and_play_audio(apath, expected_ms=cseg_ms, seek_ms=in_seg_ms, start_play=1)
                else:
                    self.pl_seg_t0 = time.time() - (in_seg_ms / 1000.0)
                self._pl_schedule_timer(0.06)
            self.draw_player()
        else:
            if self.pl_prefetch_seg != new_seg:
                if self.pl_prefetch_dl is not None:
                    try:
                        self.pl_prefetch_dl.cancel()
                    except Exception:
                        pass
                    self.pl_prefetch_dl = None
                self.pl_prefetch_data = None
                self.pl_prefetch_seg = -1
            self._pl_load_seg(new_seg, in_seg_ms)

    def pl_seek_ms(self, delta_ms):
        self.pl_seek_abs_ms(self._pl_global_pos_ms() + delta_ms)

    def pl_adjust_volume(self, delta_pct):
        self.pl_vol_pct = max(0, min(100, self.pl_vol_pct + delta_pct))
        self._pl_apply_volume()
        self.draw_player()

    def pl_cycle_quality(self):
        if self.pl_local_audio or not self.pl_url:
            return
        cur_global = self._pl_global_pos_ms()
        self.pl_preset_idx = (self.pl_preset_idx + 1) % len(STREAM_PRESETS)
        if self.pl_prefetch_dl is not None:
            try:
                self.pl_prefetch_dl.cancel()
            except Exception:
                pass
            self.pl_prefetch_dl = None
        self.pl_prefetch_data = None
        self.pl_prefetch_seg = -1
        seg_ms = STREAM_SEG_DUR * 1000
        new_seg = int(cur_global / seg_ms)
        in_seg_ms = int(cur_global - new_seg * seg_ms)
        self._pl_load_seg(new_seg, in_seg_ms)

    def _pl_preset_short_label(self):
        if self.pl_local_audio:
            return self.fullscreen and u"NORM" or u"FULL"
        if self.pl_preset_idx == 0:
            return u"240p"
        if self.pl_preset_idx == 1:
            return u"320p"
        return u"USB"

    def draw_player(self):
        if self._quitting or self.canvas is None or not self.player_view:
            return
        self._ensure_img()
        img = self.img
        w = self.canvas_w
        h = self.canvas_h
        top_h = 26
        ctrl_h = 68
        vid_top = top_h
        vid_bot = max(vid_top + 40, h - ctrl_h)
        vid_h = vid_bot - vid_top

        img.clear(0x0f172a)

        # Top HUD bar
        img.rectangle((0, 0, w, top_h), fill=0x1e293b)
        img.line((0, top_h - 1, w, top_h - 1), outline=0x334155)
        f_top = ("normal", 13)
        f_sm = ("normal", 11)
        x_w = 28
        full_w = 42
        vol_txt = u"V:%d%%" % self.pl_vol_pct
        vol_w = self._measure_w(vol_txt, f_sm) + 8
        right_start = w - x_w - full_w - vol_w
        title_max_px = max(60, right_start - 10)
        t_u = self.pl_title or u"Player"
        if self._measure_w(t_u, f_top) > title_max_px:
            while len(t_u) > 3 and self._measure_w(t_u + u"...", f_top) > title_max_px:
                t_u = t_u[:-1]
            t_u = t_u + u"..."
        img.text((6, 18), t_u, fill=0xf8fafc, font=f_top)
        img.text((right_start + 2, 18), vol_txt, fill=0x93c5fd, font=f_sm)

        fx0 = w - x_w - full_w
        img.rectangle((fx0 + 1, 3, fx0 + full_w - 2, top_h - 3), fill=0x334155, outline=0x475569)
        flbl = self.fullscreen and u"NORM" or u"FULL"
        fw_px = self._measure_w(flbl, f_sm)
        img.text((fx0 + max(2, (full_w - fw_px) / 2), 18), flbl, fill=0xffffff, font=f_sm)

        xx0 = w - x_w
        img.rectangle((xx0 + 1, 3, w - 2, top_h - 3), fill=0x991b1b, outline=0xdc2626)
        xw_px = self._measure_w(u"X", f_sm)
        img.text((xx0 + max(2, (x_w - xw_px) / 2), 18), u"X", fill=0xffffff, font=f_sm)

        # Video viewport or offline audio card
        if self.pl_local_audio:
            card_top = vid_top + max(10, (vid_h - 140) / 2)
            img.rectangle((14, card_top, w - 14, card_top + 140), fill=0x1e293b, outline=0x3b82f6)
            lbl1 = self.pl_paused and u"OFFLINE AUDIO (PAUSED)" or u"OFFLINE AUDIO (PLAYING)"
            lw1 = self._measure_w(lbl1, f_sm)
            img.text((max(20, (w - lw1) / 2), card_top + 28), lbl1, fill=0x60a5fa, font=f_sm)
            pos_ms = self._pl_cur_pos_in_seg_ms()
            tm_u = u"%s / %s" % (
                to_unicode(_fmt_mmss(pos_ms), "utf-8"),
                to_unicode(self.pl_total_ms > 0 and _fmt_mmss(self.pl_total_ms) or "--:--", "utf-8"),
            )
            f_big = ("normal", 18)
            tw = self._measure_w(tm_u, f_big)
            img.text((max(20, (w - tw) / 2), card_top + 72), tm_u, fill=0xffffff, font=f_big)
            vw_u = u"Volume: %d%%" % self.pl_vol_pct
            vw_px = self._measure_w(vw_u, f_top)
            img.text((max(20, (w - vw_px) / 2), card_top + 110), vw_u, fill=0x93c5fd, font=f_top)
        elif self.pl_vimg is not None and self.pl_vimg_size[0] > 0 and self.pl_vimg_size[1] > 0:
            vw0, vh0 = self.pl_vimg_size
            if vw0 <= w and vh0 <= vid_h and not self.fullscreen:
                dw, dh = vw0, vh0
            else:
                dw = w
                dh = max(1, int(vh0 * 1.0 * w / vw0))
                if dh > vid_h:
                    dh = vid_h
                    dw = max(1, int(vw0 * 1.0 * vid_h / vh0))
            vx = max(0, int((w - dw) / 2))
            vy = vid_top + max(0, int((vid_h - dh) / 2))
            if dw == vw0 and dh == vh0:
                try:
                    img.blit(self.pl_vimg, target=(vx, vy))
                except Exception:
                    pass
            else:
                try:
                    img.blit(self.pl_vimg, target=(vx, vy, vx + dw, vy + dh), scale=1)
                except Exception:
                    vx2 = max(0, int((w - vw0) / 2))
                    vy2 = vid_top + max(0, int((vid_h - vh0) / 2))
                    try:
                        img.blit(self.pl_vimg, target=(vx2, vy2))
                    except Exception:
                        pass

        # Overlay status pill
        if self.pl_status:
            st_u = self.pl_status[:44]
            sw = min(w - 16, self._measure_w(st_u, f_sm) + 16)
            sx0 = max(8, int((w - sw) / 2))
            sy0 = vid_bot - 26
            img.rectangle((sx0, sy0, sx0 + sw, vid_bot - 4), fill=0x000000, outline=0x475569)
            img.text((sx0 + 8, vid_bot - 10), st_u, fill=0xfef08a, font=f_sm)

        # Controls bar: Row 1 = Timeline scrub (24px), Row 2 = 6 buttons (44px)
        img.rectangle((0, vid_bot, w, h), fill=0x1e293b)
        img.line((0, vid_bot, w, vid_bot), outline=0x334155)

        cur_ms = self._pl_global_pos_ms()
        tot_ms = self.pl_total_ms
        t_left = to_unicode(_fmt_mmss(cur_ms), "utf-8")
        t_right = to_unicode(tot_ms > 0 and _fmt_mmss(tot_ms) or "--:--", "utf-8")
        img.text((6, vid_bot + 16), t_left, fill=0xe2e8f0, font=f_sm)
        rw = self._measure_w(t_right, f_sm)
        img.text((w - rw - 6, vid_bot + 16), t_right, fill=0xe2e8f0, font=f_sm)

        bar_x0 = self._measure_w(t_left, f_sm) + 12
        bar_x1 = max(bar_x0 + 20, w - rw - 12)
        bar_y0 = vid_bot + 7
        bar_y1 = vid_bot + 17
        img.rectangle((bar_x0, bar_y0, bar_x1, bar_y1), fill=0x334155, outline=0x475569)
        if tot_ms > 0:
            frac = min(1.0, max(0.0, cur_ms * 1.0 / tot_ms))
            fill_x = bar_x0 + int((bar_x1 - bar_x0) * frac)
            if fill_x > bar_x0:
                img.rectangle((bar_x0, bar_y0, fill_x, bar_y1), fill=0x3b82f6)

        btn_y0 = vid_bot + 24
        btn_y1 = h - 2
        btns = [
            (u"<<10s", 0x334155),
            (self.pl_paused and u"PLAY" or u"PAUSE", self.pl_paused and 0x15803d or 0x1d4ed8),
            (u"10s>>", 0x334155),
            (u"V-", 0x334155),
            (u"V+", 0x334155),
            (self._pl_preset_short_label(), 0x0f766e),
        ]
        f_btn = ("normal", 12)
        n_btns = len(btns)
        bi = 0
        while bi < n_btns:
            bx0 = int(bi * w / n_btns) + 1
            bx1 = int((bi + 1) * w / n_btns) - 1
            lbl, bg = btns[bi]
            img.rectangle((bx0, btn_y0, bx1, btn_y1), fill=bg, outline=0x64748b)
            lw = self._measure_w(lbl, f_btn)
            lx = bx0 + max(2, int((bx1 - bx0 - lw) / 2))
            ly = btn_y0 + int((btn_y1 - btn_y0 + 10) / 2)
            img.text((lx, ly), lbl, fill=0xffffff, font=f_btn)
            bi = bi + 1

        self.canvas.blit(img)

    def _tap_player(self, x, y):
        w = self.canvas_w
        h = self.canvas_h
        top_h = 26
        ctrl_h = 68
        vid_bot = max(top_h + 40, h - ctrl_h)
        if y < top_h:
            x_w = 28
            full_w = 42
            if x >= w - x_w:
                self.player_close()
            elif x >= w - x_w - full_w:
                self.toggle_fullscreen()
            else:
                self.pl_cycle_quality()
            return
        if y < vid_bot:
            if not self.pl_loading:
                self.pl_toggle_pause()
            return
        if y < vid_bot + 24:
            if self.pl_total_ms > 0:
                f_sm = ("normal", 11)
                bar_x0 = self._measure_w(u"00:00", f_sm) + 12
                bar_x1 = max(bar_x0 + 20, w - self._measure_w(u"00:00", f_sm) - 12)
                frac = (x - bar_x0) * 1.0 / max(1, bar_x1 - bar_x0)
                frac = max(0.0, min(1.0, frac))
                self.pl_seek_abs_ms(int(self.pl_total_ms * frac))
            return
        idx = int(x * 6 / max(1, w))
        if idx == 0:
            self.pl_seek_ms(-10000)
        elif idx == 1:
            self.pl_toggle_pause()
        elif idx == 2:
            self.pl_seek_ms(10000)
        elif idx == 3:
            self.pl_adjust_volume(-10)
        elif idx == 4:
            self.pl_adjust_volume(10)
        elif idx == 5:
            if self.pl_local_audio:
                self.toggle_fullscreen()
            else:
                self.pl_cycle_quality()

    def _handle_player_event(self, ev):
        etype = ev.get("type")
        if ev.has_key("pos"):
            x, y = ev["pos"]
            if etype == PTR_DOWN:
                self.drag_start_y = y
                return
            if etype == PTR_UP:
                self._tap_player(x, y)
                return
            return
        if etype == appuifw.EEventKey:
            kc = ev.get("keycode")
            if kc in (key_codes.EKeySelect, ord(" "), ord("5")):
                self.pl_toggle_pause()
            elif kc in (key_codes.EKeyLeftArrow, ord("4")):
                self.pl_seek_ms(-10000)
            elif kc in (key_codes.EKeyRightArrow, ord("6")):
                self.pl_seek_ms(10000)
            elif kc in (key_codes.EKeyIncVolume, key_codes.EKeyUpArrow, ord("2")):
                self.pl_adjust_volume(10)
            elif kc in (key_codes.EKeyDecVolume, key_codes.EKeyDownArrow, ord("8")):
                self.pl_adjust_volume(-10)
            elif kc == ord("0"):
                self.toggle_fullscreen()
            elif kc in (ord("#"), ord("q"), ord("Q")):
                self.pl_cycle_quality()

    def _stream_to_disk(self, sock, headers, rest, final_url):
        fname = _guess_filename(final_url, headers)
        ddir = _download_dir()
        path = ddir + "\\" + fname
        # Avoid overwriting an existing file
        dot = path.rfind(".")
        slash = path.rfind("\\")
        if dot > slash:
            base = path[:dot]
            ext = path[dot:]
        else:
            base = path
            ext = ""
        n = 1
        while os.path.exists(path):
            path = "%s_(%d)%s" % (base, n, ext)
            n = n + 1

        clen = None
        if headers.get("content-length"):
            try:
                clen = int(headers.get("content-length"))
            except Exception:
                clen = None
        chunked = headers.get("transfer-encoding", "").lower().find("chunked") >= 0

        fh = open(path, "wb")
        written = 0
        try:
            if chunked:
                buf = rest
                while written < MAX_DOWNLOAD_BYTES:
                    dec, done = _decode_chunked(buf)
                    if done:
                        fh.write(dec)
                        written = written + len(dec)
                        break
                    blk = sock.recv(8192)
                    if not blk:
                        fh.write(dec)
                        written = written + len(dec)
                        break
                    buf = buf + blk
            else:
                if rest:
                    chunk = rest
                    if clen is not None and len(chunk) > clen:
                        chunk = chunk[:clen]
                    fh.write(chunk)
                    written = written + len(chunk)
                last_ui = written
                while written < MAX_DOWNLOAD_BYTES:
                    if clen is not None and written >= clen:
                        break
                    try:
                        blk = sock.recv(8192)
                    except Exception, e:
                        if written > 0:
                            break
                        raise e
                    if not blk:
                        break
                    if clen is not None and written + len(blk) > clen:
                        blk = blk[:clen - written]
                    fh.write(blk)
                    written = written + len(blk)
                    if written - last_ui >= 16384:
                        last_ui = written
                        self._draw_status_msg(u"Downloading %s...\n%s / %s" % (
                            to_unicode(fname, "utf-8"),
                            to_unicode(_format_size(written), "utf-8"),
                            to_unicode(_format_size(clen), "utf-8"),
                        ))
                        e32.ao_yield()
        finally:
            fh.close()
        return path, written

    def _draw_status_msg(self, msg):
        if self.tab != 0:
            return
        self._ensure_img()
        w = self.canvas_w
        h = self.canvas_h
        img = self.img
        img.clear(0xffffff)
        img.rectangle((0, 0, w, self.header_h), fill=0x1f2937)
        try:
            img.text((6, 20), u"PyBrowser", fill=0xffffff, font=("normal", 13))
        except Exception:
            pass
        y = self.header_h + 24
        for line in msg.splitlines():
            for part in self._wrap_one_item(line, max(80, w - 16), ("normal", 14)):
                if y < h - 20:
                    img.text((8, y), part, fill=0x111827, font=("normal", 14))
                    y = y + 20
        self.canvas.blit(img)

    def _show_status(self, msg):
        items = [("heading", u"PyBrowser", None, 0)]
        for line in msg.splitlines():
            items.append(("text", line, None, 0))
        self.cur_items = items
        self.scroll_y = 0
        self._rewrap(keep_ratio=0)
        self.draw_page()

    def download_url(self, url, auto_open=0, status_label=None):
        self.start_download(url, auto_open=auto_open)

    def navigate(self, url, push=1, method="GET", post_data=None, refresh_hops=0, _seen_refresh=None):
        self._switch_tab(0)
        self._draw_status_msg(u"Loading:\n%s\n\nvia %s:%d ..." % (
            to_unicode(url, "utf-8"), self.proxy_host, self.proxy_port
        ))
        e32.ao_yield()
        sock = None
        try:
            try:
                sock, status, headers, rest, final_url = http_open(
                    url, self.proxy_host, self.proxy_port, accept_gzip=1,
                    method=method, post_data=post_data
                )
                if _is_download_response(final_url, headers):
                    fname = _guess_filename(final_url, headers)
                    ctype_low = headers.get("content-type", "").lower()
                    is_av = (ctype_low[:6] in ("video/", "audio/") or _is_media_link(final_url))
                    clen = None
                    if headers.get("content-length"):
                        try:
                            clen = int(headers.get("content-length"))
                        except Exception:
                            clen = None
                    if is_av:
                        pick = appuifw.popup_menu([
                            u"Stream Inside PyBrowser",
                            u"Download in background",
                            u"Cancel",
                        ], u"%s (%s)" % (to_unicode(fname[:24], "utf-8"), to_unicode(_format_size(clen), "utf-8")))
                        if pick == 0:
                            try:
                                sock.close()
                            except Exception:
                                pass
                            sock = None
                            self.play_stream_url(final_url, to_unicode(fname, "utf-8"))
                            return
                        elif pick == 1:
                            self._adopt_download(sock, status, headers, rest, final_url)
                            sock = None
                        else:
                            self.draw_page()
                        return
                    if appuifw.query(u"Download %s (%s) in background?" % (
                        to_unicode(fname, "utf-8"), to_unicode(_format_size(clen), "utf-8")
                    ), "query"):
                        self._adopt_download(sock, status, headers, rest, final_url)
                        sock = None
                    else:
                        self.draw_page()
                    return

                raw = read_body_bytes(sock, headers, rest, MAX_PAGE_BYTES)
                try:
                    sock.close()
                except Exception:
                    pass
                sock = None

                ctype = headers.get("content-type", "text/html")
                charset = "utf-8"
                cm = _RE_CHARSET.search(ctype)
                if cm:
                    charset = cm.group(1)
                elif raw[:4096]:
                    cm2 = _RE_CHARSET.search(raw[:4096])
                    if cm2:
                        charset = cm2.group(1)

                low_snip = raw[:4096].lower()
                is_challenge = (
                    low_snip.find("checking your browser") >= 0 or
                    low_snip.find("just a moment") >= 0 or
                    low_snip.find("cf-browser-verification") >= 0
                )
                # Follow <meta http-equiv="refresh" ... url=...> safely (capped, never loop on challenges)
                mr = _RE_META_REFRESH.search(raw[:4096])
                if mr and len(raw) < 16384 and not is_challenge and refresh_hops < 2:
                    seen = _seen_refresh and dict(_seen_refresh) or {}
                    seen[final_url] = 1
                    next_u = _unwrap_ddg_url(url_join(final_url, mr.group(1)))
                    if next_u != final_url and not seen.has_key(next_u):
                        seen[next_u] = 1
                        self.navigate(next_u, push=push, refresh_hops=refresh_hops + 1, _seen_refresh=seen)
                        return

                text_u = to_unicode(raw, charset)
                low_c = ctype.lower()
                low_head = text_u[:512].lower()
                if (low_c.find("html") >= 0 or low_head.find("<html") >= 0 or
                        low_head.find("<body") >= 0 or low_head.find("<!doctype") >= 0):
                    title, items, links, forms = parse_html_items(text_u, final_url)
                else:
                    title = to_unicode(final_url, "utf-8")
                    items = []
                    for ln in text_u.splitlines()[:MAX_ITEMS]:
                        items.append(("text", ln, None, 0))
                    links = []
                    forms = []

                if push:
                    if self.hist_pos + 1 < len(self.history):
                        self.history = self.history[:self.hist_pos + 1]
                    self.history.append(final_url)
                    self.hist_pos = len(self.history) - 1

                page_title = title or to_unicode(final_url, "utf-8")
                self._record_visit(page_title, final_url)

                head_items = [
                    ("heading", u"[%d] %s" % (status, page_title), None, 0),
                    ("text", to_unicode(final_url, "utf-8"), None, 0),
                    ("sep", u"", None, 0),
                ]
                if is_challenge:
                    head_items.append((
                        "text",
                        u"[Blocked: site requires browser/JS anti-bot check, unsupported in PyBrowser]",
                        None,
                        0,
                    ))
                self._set_items(page_title, final_url, head_items + items, links, forms)
                self._start_autoload_images(self.page_gen)
            except Exception, e:
                self._show_status(
                    u"Failed to load %s\n\nError: %s\n\nCheck:\n- symdb reverse running on PC\n- WebOne running on port 8080" % (
                        to_unicode(url, "utf-8"), to_unicode(str(e), "utf-8")
                    )
                )
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    def run(self):
        self.lock.wait()


if __name__ == "__main__":
    if IN_S60:
        try:
            PyBrowser().run()
        except Exception:
            _log_crash("main")
            raise
