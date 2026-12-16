#!/usr/bin/env python3
"""
Pure-Python Symbian 9 (.sis) packager for PyBrowser and PyBrowser_Mega.

Builds:
  1. dist/PyBrowser.sis       - Standalone S60v5/v3 launcher app (UID 0xE1234B01)
                                running pybrowser.py on PyS60 2.0.0.
  2. dist/PyBrowser_Mega.sis  - Single mega-SIS embedding:
                                  - PythonForS60_1_4_5_3rdEd.sis (0x2000b1a0)
                                  - SymbioLink.sis               (0xe7a3d601)
                                  - Python_20-441756-mobiles24.sisx (0x20022ee8)
                                  - PyBrowser standalone app     (0xE1234B01)

Note: Explicitly excludes gamepad_bridge.py / gamepad_mgr.py per user scope.
"""

import argparse
import datetime
import hashlib
import os
import struct
import subprocess
import tempfile
import zlib

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

DEFAULT_SOURCES = {
    "pys60_145": "/home/aqif/Downloads/PythonForS60_1_4_5_3rdEd.sis",
    "symbiolink": "/home/aqif/Downloads/SymbioLink.sis",
    "python_20": "/home/aqif/Downloads/Python_20-441756-mobiles24.sisx",
    "pss_template": "/home/aqif/Downloads/PyS60_2.0.0/PythonScriptShell v2.00(0).sisx",
    "pybrowser_py": os.path.join(REPO_ROOT, "pybrowser.py"),
}

PYBROWSER_UID = 0xE1234B01
PYBROWSER_NAME = "PyBrowser"
PYBROWSER_SHORT_NAME = "PyBrowser"
PYBROWSER_VENDOR = "PyBrowser"
# Self-signable capabilities on stock S60v5:
# LocalServices (1<<12) | ReadUserData (1<<13) | WriteUserData (1<<14) |
# NetworkServices (1<<5) | UserEnvironment (1<<17) = 0x00027020
SELF_SIGNABLE_CAPS = 0x00027020


# ---------------------------------------------------------------------------
# Symbian CRC helpers
# ---------------------------------------------------------------------------

def crc16_ccitt_symbian(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def symbian_uid_crc(u1: int, u2: int, u3: int) -> int:
    raw = struct.pack("<3I", u1, u2, u3)
    even = bytes(raw[0::2])
    odd = bytes(raw[1::2])
    return (crc16_ccitt_symbian(odd) << 16) | crc16_ccitt_symbian(even)


def e32_header_crc(exe_bytes: bytes) -> int:
    code_off = struct.unpack_from("<I", exe_bytes, 0x64)[0]
    buf = bytearray(exe_bytes[:code_off])
    struct.pack_into("<I", buf, 0x14, 0xC90FDAA2)
    return (zlib.crc32(buf, 0xFFFFFFFF) ^ 0xFFFFFFFF) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Symbian 9 SIS binary field primitives
# ---------------------------------------------------------------------------

def sis_field_len_prefix(length: int) -> bytes:
    if length < 0x80000000:
        return struct.pack("<I", length)
    lo = (length & 0x7FFFFFFF) | 0x80000000
    hi = length >> 31
    return struct.pack("<II", lo, hi)


def sis_pad(data: bytes) -> bytes:
    rem = len(data) & 3
    return data if rem == 0 else data + (b"\x00" * (4 - rem))


def sis_field(ftype: int, payload: bytes) -> bytes:
    return sis_pad(struct.pack("<I", ftype) + sis_field_len_prefix(len(payload)) + payload)


def sis_array(elem_type: int, raw_elems: list[bytes]) -> bytes:
    parts = [struct.pack("<I", elem_type)]
    for epay in raw_elems:
        parts.append(sis_pad(sis_field_len_prefix(len(epay)) + epay))
    return sis_field(2, b"".join(parts))


def sis_str(text: str) -> bytes:
    return sis_field(1, text.encode("utf-16-le"))


def sis_uid(uid: int) -> bytes:
    return sis_field(9, struct.pack("<I", uid))


def sis_compressed(data: bytes, compress: bool = True) -> bytes:
    if compress:
        comp = zlib.compress(data, 9)
        hdr = struct.pack("<IQ", 1, len(data))
        return sis_field(3, hdr + comp)
    hdr = struct.pack("<IQ", 0, len(data))
    return sis_field(3, hdr + data)


def read_sis_field(data: bytes, pos: int):
    ftype, flen = struct.unpack_from("<II", data, pos)
    hdr = 8
    if flen & 0x80000000:
        hi = struct.unpack_from("<I", data, pos + 8)[0]
        flen = (flen & 0x7FFFFFFF) | (hi << 31)
        hdr = 12
    start = pos + hdr
    end = start + flen
    return ftype, start, end, (end + 3) & ~3


def parse_sis_components(sis_path: str):
    """Return (decompressed_ctrl_bytes, data_units_raw_payloads) from a SIS9 file."""
    raw = open(sis_path, "rb").read()
    if raw[:4] != b"\x7a\x1a\x20\x10":
        raise ValueError(f"Not a Symbian 9 SIS file: {sis_path}")
    ftype, start, end, _ = read_sis_field(raw, 16)
    if ftype != 12:
        raise ValueError(f"Expected SISContents (12), got {ftype} in {sis_path}")
    ctrl = None
    data_units = []
    pos = start
    while pos < end:
        ft, fs, fe, pos = read_sis_field(raw, pos)
        if ft == 3:
            algo, _orig = struct.unpack_from("<IQ", raw, fs)
            body = raw[fs + 12 : fe]
            ctrl = zlib.decompress(body) if algo == 1 else body
        elif ft == 30:
            at, a_s, a_e, _ = read_sis_field(raw, fs)
            if at != 2:
                raise ValueError(f"Expected SISArray (2) in SISData, got {at}")
            elem_type = struct.unpack_from("<I", raw, a_s)[0]
            if elem_type != 31:
                raise ValueError(f"Expected SISDataUnit (31) array, got {elem_type}")
            ap = a_s + 4
            while ap < a_e:
                el = struct.unpack_from("<I", raw, ap)[0]
                hdr = 4
                if el & 0x80000000:
                    hi = struct.unpack_from("<I", raw, ap + 4)[0]
                    el = (el & 0x7FFFFFFF) | (hi << 31)
                    hdr = 8
                es = ap + hdr
                ee = es + el
                data_units.append(raw[es:ee])
                ap = (ee + 3) & ~3
    if ctrl is None:
        raise ValueError(f"No controller found in {sis_path}")
    return ctrl, data_units


def extract_sis_files(sis_path: str):
    """Extract outer package files as dict {target_lower: bytes} and list of (target, bytes)."""
    ctrl, data_units = parse_sis_components(sis_path)
    _, cs, ce, _ = read_sis_field(ctrl, 0)
    targets = []
    cp = cs
    while cp < ce:
        ft, fs, fe, cp = read_sis_field(ctrl, cp)
        if ft == 28:  # SISInstallBlock
            _, fas, fae, _ = read_sis_field(ctrl, fs)
            ap = fas + 4
            while ap < fae:
                el = struct.unpack_from("<I", ctrl, ap)[0]
                _, ts, te, _ = read_sis_field(ctrl, ap + 4)
                targets.append(ctrl[ts:te].decode("utf-16-le"))
                ap = ((ap + 4 + el) + 3) & ~3
    unit0 = data_units[0]
    _, fas, fae, _ = read_sis_field(unit0, 0)
    ap = fas + 4
    files = []
    idx = 0
    while ap < fae and idx < len(targets):
        el = struct.unpack_from("<I", unit0, ap)[0]
        ft, fs, fe, _ = read_sis_field(unit0, ap + 4)
        if ft == 3:
            algo, _ = struct.unpack_from("<IQ", unit0, fs)
            body = unit0[fs + 12 : fe]
            dec = zlib.decompress(body) if algo == 1 else body
            files.append((targets[idx], dec))
        ap = ((ap + 4 + el) + 3) & ~3
        idx += 1
    return files


def remap_controller_data_index(ctrl_field: bytes, base_index: int, total_units: int) -> bytes:
    """
    Given a raw SISController field (type=13, including 8B header),
    rewrite its trailing SISDataIndex (type=40) and recursively any embedded
    SISControllers inside its SISInstallBlock (type=28).
    """
    ft, cs, ce, _ = read_sis_field(ctrl_field, 0)
    if ft != 13:
        raise ValueError(f"Expected SISController (13), got {ft}")

    def _rewrite_elem_payload(buf: bytes, start: int, end: int, next_idx_ref: list[int]) -> bytes:
        out = []
        p = start
        while p < end:
            cft, cfs, cfe, p = read_sis_field(buf, p)
            if cft == 40:
                new_idx = next_idx_ref[0]
                next_idx_ref[0] += 1
                out.append(sis_field(40, struct.pack("<I", new_idx)))
            elif cft == 28:
                out.append(sis_field(28, _rewrite_install_block(buf, cfs, cfe, next_idx_ref)))
            else:
                out.append(sis_field(cft, buf[cfs:cfe]))
        return b"".join(out)

    def _rewrite_install_block(buf: bytes, start: int, end: int, next_idx_ref: list[int]) -> bytes:
        out = []
        p = start
        while p < end:
            ift, ifs, ife, p = read_sis_field(buf, p)
            if ift == 2:
                et = struct.unpack_from("<I", buf, ifs)[0]
                if et == 13:
                    elems = []
                    ap = ifs + 4
                    while ap < ife:
                        el = struct.unpack_from("<I", buf, ap)[0]
                        elems.append(_rewrite_elem_payload(buf, ap + 4, ap + 4 + el, next_idx_ref))
                        ap = ((ap + 4 + el) + 3) & ~3
                    out.append(sis_array(13, elems))
                else:
                    out.append(sis_field(2, buf[ifs:ife]))
            else:
                out.append(sis_field(ift, buf[ifs:ife]))
        return b"".join(out)

    # Note: In SIS9, SISDataIndex (40) is inside the controller *payload*; check order:
    # Actually let's set the outer controller's index FIRST if parent owns base_index,
    # and embedded controllers after. Wait: inspect PythonScriptShell: outer had 0, embedded had 1!
    out = []
    p = cs
    # Find children before 28 vs 28 vs 40 cleanly:
    child_idx_start = base_index + 1
    next_ref = [child_idx_start]
    while p < ce:
        cft, cfs, cfe, p = read_sis_field(ctrl_field, p)
        if cft == 40:
            out.append(sis_field(40, struct.pack("<I", base_index)))
        elif cft == 28:
            out.append(sis_field(28, _rewrite_install_block(ctrl_field, cfs, cfe, next_ref)))
        else:
            out.append(sis_field(cft, ctrl_field[cfs:cfe]))
    consumed = next_ref[0] - base_index
    if consumed != total_units:
        raise ValueError(f"Expected {total_units} data units for controller, remapped {consumed}")
    return sis_field(13, b"".join(out))


# ---------------------------------------------------------------------------
# Standalone App Binary / RSC Builders
# ---------------------------------------------------------------------------

def patch_e32_exe(exe_template: bytes, new_uid3: int, new_caps_low: int | None = None) -> bytes:
    buf = bytearray(exe_template)
    u1, u2 = struct.unpack_from("<II", buf, 0)
    struct.pack_into("<I", buf, 0x08, new_uid3)
    struct.pack_into("<I", buf, 0x0C, symbian_uid_crc(u1, u2, new_uid3))
    struct.pack_into("<I", buf, 0x80, new_uid3)  # SID = new_uid3
    if new_caps_low is not None:
        struct.pack_into("<II", buf, 0x88, new_caps_low, 0)
    struct.pack_into("<I", buf, 0x14, e32_header_crc(buf))
    return bytes(buf)


def build_reg_rsc(app_uid: int, app_exe_base: str, loc_path: str) -> bytes:
    """Build Symbian S60 *_reg.rsc matching SymbioLink/PythonScriptShell byte layout."""
    u1, u2 = 0x101F4A6B, 0x101F8021
    uid_hdr = struct.pack("<4I", u1, u2, app_uid, symbian_uid_crc(u1, u2, app_uid))

    def ltext(s: str) -> bytes:
        return bytes([len(s), 0xAB]) + s.encode("utf-16-le")

    body = (
        b"\x00" * 8
        + ltext(app_exe_base)
        + b"\x00" * 4
        + ltext(loc_path)
        + b"\x01"
        + b"\x00" * 19
    )
    mid_hdr = b"\x00" + struct.pack("<H", len(body)) + b"\x00"
    tail = struct.pack("<HH", 20, 20 + len(body))
    return uid_hdr + mid_hdr + body + tail


def build_loc_r01(short_cap: str, long_cap: str, mif_path: str) -> bytes:
    """Build Symbian S60 *_loc.r01 matching SymbioLink/PythonScriptShell byte layout."""
    u1, u2, u3 = 0x101F4A6B, 0x00000000, 0x00000000
    uid_hdr = struct.pack("<4I", u1, u2, u3, symbian_uid_crc(u1, u2, u3))

    def ltext(s: str) -> bytes:
        return bytes([len(s), 0xAB]) + s.encode("utf-16-le")

    body = (
        b"\x00" * 8
        + ltext(short_cap)
        + b"\x00" * 8
        + ltext(long_cap)
        + b"\x01\x00"
        + ltext(mif_path)
        + b"\x00\x00\x00"
    )
    mid_hdr = b"\x01" + struct.pack("<H", len(body)) + b"\x00"
    tail = struct.pack("<HH", 20, 20 + len(body))
    return uid_hdr + mid_hdr + body + tail


def generate_self_signed_cert_and_key():
    with tempfile.TemporaryDirectory() as td:
        key_p = os.path.join(td, "key.pem")
        cert_p = os.path.join(td, "cert.der")
        subprocess.check_call(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:1024", "-nodes",
                "-keyout", key_p, "-out", cert_p, "-outform", "DER",
                "-sha1", "-days", "3650", "-subj", "/CN=PyBrowser/O=PyBrowser Project",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        key = serialization.load_pem_private_key(open(key_p, "rb").read(), password=None)
        cert_der = open(cert_p, "rb").read()
    return key, cert_der


# ---------------------------------------------------------------------------
# SIS Builder
# ---------------------------------------------------------------------------

def build_sis_file(
    out_path: str,
    outer_uid: int,
    pkg_name: str,
    vendor: str,
    version: tuple[int, int, int],
    dependencies: list[tuple[int, tuple[int, int, int], tuple[int, int, int], str]],
    app_files: list[tuple[str, bytes, int | None]],
    embedded_sis_paths: list[str] | None = None,
):
    uid_hex = f"0x{outer_uid:08x}"

    # Build SISInfo (14)
    now = datetime.datetime.now(datetime.timezone.utc)
    date_part = sis_field(6, struct.pack("<HBB", now.year, now.month - 1, now.day))
    time_part = sis_field(7, struct.pack("<BBB", now.hour, now.minute, now.second))
    sis_datetime = sis_field(8, date_part + time_part)

    sis_info = sis_field(14, b"".join([
        sis_uid(outer_uid),
        sis_str(vendor),
        sis_array(1, [pkg_name.encode("utf-16-le")]),
        sis_array(1, [vendor.encode("utf-16-le")]),
        sis_field(4, struct.pack("<3I", *version)),
        sis_datetime,
        b"\x00\x00",  # installType (SA=0), installFlags (0)
    ]))

    sis_options = sis_field(16, sis_array(33, []))  # SISSupportedOptions (empty)
    sis_langs = sis_field(15, sis_array(11, [struct.pack("<I", 1)]))  # English (1)

    def _encode_dep_list(items):
        elems = []
        for dep_uid, vfrom, vto, dep_name in items:
            ver_parts = [sis_field(4, struct.pack("<3i", *vfrom))]
            if vto is not None:
                ver_parts.append(sis_field(4, struct.pack("<3i", *vto)))
            ver_range = sis_field(5, b"".join(ver_parts))
            elems.append(b"".join([
                sis_uid(dep_uid),
                ver_range,
                sis_array(1, [dep_name.encode("utf-16-le")]),
            ]))
        return sis_array(18, elems)

    # SISPrerequisites (17) contains TWO Array(18): targetDevices, then dependencies!
    target_devices, pkg_deps = dependencies
    sis_deps = sis_field(17, _encode_dep_list(target_devices) + _encode_dep_list(pkg_deps))
    sis_props = sis_field(19, sis_array(20, []))  # empty SISProperties

    # Outer files -> SISFileDescription + SISFileData
    file_descs = []
    file_data_elems = []
    for idx, (target, raw_data, caps_mask) in enumerate(app_files):
        sha1 = hashlib.sha1(raw_data).digest()
        comp_field = sis_compressed(raw_data, compress=True)
        # Extract compressed length (or uncompressed if compressed larger? zlib always fits):
        # Actually SISFileDescription len = compressed payload length inside SISFileData!
        # Read length of compressed field:
        _, cs, ce, _ = read_sis_field(comp_field, 0)
        comp_payload_len = ce - cs - 12  # wait: is comp_len in SISFileDescription the compressed data len AFTER <algo, origLen>?
        # Let's check: in FileDesc[0] earlier: rsc raw=355, zlib_compress(355)=145, FileDesc had (145, 355)!
        # Yes! comp_payload_len IS len(zlib.compress(raw_data))!
        file_data_elems.append(comp_field)

        desc_parts = [
            sis_str(target),
            sis_str(""),
        ]
        if caps_mask is not None:
            desc_parts.append(sis_field(41, struct.pack("<I", caps_mask)))
        hash_field = sis_field(25, struct.pack("<I", 1) + sis_field(37, sha1))
        desc_parts.append(hash_field)
        desc_parts.append(struct.pack("<IIQQI", 1, 0, comp_payload_len, len(raw_data), idx))
        file_descs.append(b"".join(desc_parts))

    # Embedded packages
    embedded_ctrl_payloads = []
    all_data_units = [sis_array(32, file_data_elems)]
    next_data_idx = 1
    for emb_path in (embedded_sis_paths or []):
        ectrl, edunits = parse_sis_components(emb_path)
        remapped = remap_controller_data_index(ectrl, next_data_idx, len(edunits))
        _, rcs, rce, _ = read_sis_field(remapped, 0)
        embedded_ctrl_payloads.append(remapped[rcs:rce])
        all_data_units.extend(edunits)
        next_data_idx += len(edunits)

    install_block = sis_field(28, b"".join([
        sis_array(24, file_descs),
        sis_array(13, embedded_ctrl_payloads),
        sis_array(26, []),
    ]))

    signable_body = b"".join([
        sis_info,
        sis_options,
        sis_langs,
        sis_deps,
        sis_props,
        install_block,
    ])

    key, cert_der = generate_self_signed_cert_and_key()
    sig_bytes = key.sign(signable_body, padding.PKCS1v15(), hashes.SHA1())
    sig_alg = sis_field(38, sis_str("1.2.840.113549.1.1.5"))
    sig_elem = sig_alg + sis_field(37, sig_bytes)
    sig_cert_chain = sis_field(39, b"".join([
        sis_array(36, [sig_elem]),
        sis_field(22, sis_field(37, cert_der)),
    ]))
    data_index = sis_field(40, struct.pack("<I", 0))

    ctrl_bytes = sis_field(13, signable_body + sig_cert_chain + data_index)
    compressed_ctrl = sis_compressed(ctrl_bytes, compress=True)
    sis_data = sis_field(30, sis_array(31, all_data_units))

    ctrl_crc = crc16_ccitt_symbian(compressed_ctrl)
    data_crc = crc16_ccitt_symbian(sis_data)

    contents = sis_field(12, b"".join([
        sis_field(34, struct.pack("<H", ctrl_crc)),
        sis_field(35, struct.pack("<H", data_crc)),
        compressed_ctrl,
        sis_data,
    ]))

    header = struct.pack("<4I", 0x10201A7A, 0x0, outer_uid, symbian_uid_crc(0x10201A7A, 0x0, outer_uid))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as fh:
        fh.write(header + contents)
    return out_path


def make_pybrowser_files(pss_sisx: str, pybrowser_py: str, uid: int = PYBROWSER_UID, caps: int = SELF_SIGNABLE_CAPS):
    pss_map = {t.lower(): data for t, data in extract_sis_files(pss_sisx)}
    uid_low = f"{uid:08x}"
    uid_pref = f"0x{uid_low}"
    exe_base = f"{PYBROWSER_NAME}_{uid_pref}"

    exe_raw = pss_map["!:\\sys\\bin\\pythonscriptshell_0x20022ee9.exe"]
    patched_exe = patch_e32_exe(exe_raw, uid, new_caps_low=caps)

    rsc_raw = pss_map["!:\\resource\\apps\\pythonscriptshell_0x20022ee9.rsc"]
    reg_rsc = build_reg_rsc(uid, exe_base, f"\\resource\\apps\\{exe_base}_loc")
    loc_r01 = build_loc_r01(PYBROWSER_SHORT_NAME, PYBROWSER_NAME, f"\\resource\\apps\\{exe_base}_aif.mif")
    mif_raw = pss_map["!:\\resource\\apps\\pythonscriptshell_0x20022ee9_aif.mif"]
    launcher_py = pss_map["!:\\private\\20022ee9\\launcher.py"]
    lib_zip = pss_map["!:\\private\\20022ee9\\lib.zip"]
    iad_dll = pss_map["!:\\sys\\bin\\kf_py_iad_client_0x20022ee9.dll"]
    default_py = open(pybrowser_py, "rb").read()

    # Wait: include kf_Py_iad_client ONLY if PythonScriptShell_0x20022ee9.exe imports it?
    # Better yet: test without conflicting filename if possible, OR include a patched-header copy / keep original name?
    # Note: we'll check on live device whether PythonScriptShell_0x20022ee9.exe runs without kf_Py_iad_client_0x20022ee9.dll first,
    # and handle cleanly via CLI flag --with-iad-dll if needed!
    files = [
        (f"!:\\resource\\apps\\{exe_base}.rsc", rsc_raw, None),
        (f"!:\\private\\10003a3f\\import\\apps\\{exe_base}_reg.rsc", reg_rsc, None),
        (f"!:\\resource\\apps\\{exe_base}_loc.r01", loc_r01, None),
        (f"!:\\resource\\apps\\{exe_base}_aif.mif", mif_raw, None),
        (f"!:\\private\\{uid_low}\\launcher.py", launcher_py, None),
        (f"!:\\private\\{uid_low}\\default.py", default_py, None),
        (f"!:\\private\\{uid_low}\\lib.zip", lib_zip, None),
        (f"!:\\sys\\bin\\{exe_base}.exe", patched_exe, caps),
    ]
    return files


def main():
    ap = argparse.ArgumentParser(description="Build standalone PyBrowser.sis and PyBrowser_Mega.sis")
    ap.add_argument("--out-dir", default=os.path.join(REPO_ROOT, "dist"))
    ap.add_argument("--pys60-145", default=DEFAULT_SOURCES["pys60_145"])
    ap.add_argument("--symbiolink", default=DEFAULT_SOURCES["symbiolink"])
    ap.add_argument("--python-20", default=DEFAULT_SOURCES["python_20"])
    ap.add_argument("--pss-template", default=DEFAULT_SOURCES["pss_template"])
    ap.add_argument("--pybrowser-py", default=DEFAULT_SOURCES["pybrowser_py"])
    ap.add_argument("--mega-only", action="store_true")
    ap.add_argument("--with-iad-dll", action="store_true")
    args = ap.parse_args()

    app_files = make_pybrowser_files(args.pss_template, args.pybrowser_py)
    if args.with_iad_dll:
        pss_map = {t.lower(): data for t, data in extract_sis_files(args.pss_template)}
        app_files.append(("!:\\sys\\bin\\kf_Py_iad_client_0x20022ee9.dll", pss_map["!:\\sys\\bin\\kf_py_iad_client_0x20022ee9.dll"], SELF_SIGNABLE_CAPS))

    target_devices = [
        (0x101F7961, (0, 0, 0), None, "Series60ProductID"),
        (0x1028315F, (0, 0, 0), None, "Series60ProductID"),
    ]
    pkg_deps = [
        (0x20022EE8, (2, 0, 0), None, "Python runtime"),
    ]
    deps = (target_devices, pkg_deps)

    if not args.mega_only:
        standalone_path = os.path.join(args.out_dir, "PyBrowser.sis")
        build_sis_file(
            out_path=standalone_path,
            outer_uid=PYBROWSER_UID,
            pkg_name="PyBrowser",
            vendor=PYBROWSER_VENDOR,
            version=(1, 0, 0),
            dependencies=deps,
            app_files=app_files,
            embedded_sis_paths=[],
        )
        print(f"Built {standalone_path} ({os.path.getsize(standalone_path)} bytes)")

    mega_path = os.path.join(args.out_dir, "PyBrowser_Mega.sis")
    build_sis_file(
        out_path=mega_path,
        outer_uid=PYBROWSER_UID,
        pkg_name="PyBrowser Suite",
        vendor=PYBROWSER_VENDOR,
        version=(1, 0, 0),
        dependencies=deps,
        app_files=app_files,
        embedded_sis_paths=[args.pys60_145, args.symbiolink, args.python_20],
    )
    print(f"Built {mega_path} ({os.path.getsize(mega_path)} bytes)")


if __name__ == "__main__":
    main()
