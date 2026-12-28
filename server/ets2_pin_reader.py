"""
ETS2 Save-File GPS Pin Reader (Pure Python + Windows CNG bcrypt.dll)
Reads user-placed custom free-roam M-map pins (stored_gps_ahead_waypoints)
from the newest ETS2 save game (autosave / quicksave / manual save).
Handles ScsC (AES-256-CBC + zlib), BSII binary, and plain-text SiiNunit.
Zero external dependencies, zero game memory access, read-only.
"""

import ctypes
import ctypes.wintypes as wt
import os
import re
import struct
import zlib
from pathlib import Path
from typing import List, Optional, Tuple

# Public community-standard AES-256-CBC key for ETS2/ATS ScsC save files (SII_Decrypt).
_SCS_SII_KEY = bytes([
    0x2A, 0x5F, 0xCB, 0x17, 0x91, 0xD2, 0x2F, 0xB6,
    0x02, 0x45, 0xB3, 0xD8, 0x36, 0x9E, 0xD0, 0xB2,
    0xC2, 0x73, 0x71, 0x56, 0x3F, 0xBF, 0x1F, 0x3C,
    0x9E, 0xDF, 0x6B, 0x11, 0x82, 0x5A, 0x5D, 0x0A,
])

_bcrypt = ctypes.WinDLL("bcrypt")
_BCRYPT_AES_ALG = ctypes.c_wchar_p("AES")
_BCRYPT_CHAIN_MODE_PROP = ctypes.c_wchar_p("ChainingMode")
_BCRYPT_CHAIN_MODE_CBC = ("ChainingModeCBC\0").encode("utf-16-le")
_BCRYPT_KEY_DATA_BLOB = ctypes.c_wchar_p("KeyDataBlob")
_BCRYPT_BLOCK_PADDING = 0x00000001


def _aes256_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    h_alg = ctypes.c_void_p()
    st = _bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), _BCRYPT_AES_ALG, None, 0)
    if st != 0:
        raise OSError(f"BCryptOpenAlgorithmProvider failed: {hex(st)}")
    try:
        st = _bcrypt.BCryptSetProperty(
            h_alg, _BCRYPT_CHAIN_MODE_PROP, _BCRYPT_CHAIN_MODE_CBC, len(_BCRYPT_CHAIN_MODE_CBC), 0
        )
        if st != 0:
            raise OSError(f"BCryptSetProperty failed: {hex(st)}")
        h_key = ctypes.c_void_p()
        blob = struct.pack("<III", 0x4D42444B, 1, len(key)) + key
        st = _bcrypt.BCryptImportKey(
            h_alg, None, _BCRYPT_KEY_DATA_BLOB, ctypes.byref(h_key), None, 0, blob, len(blob), 0
        )
        if st != 0:
            raise OSError(f"BCryptImportKey failed: {hex(st)}")
        try:
            ct_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
            iv_buf1 = ctypes.create_string_buffer(iv, len(iv))
            out_len = wt.ULONG(0)
            st = _bcrypt.BCryptDecrypt(
                h_key, ct_buf, len(ciphertext), None, iv_buf1, len(iv),
                None, 0, ctypes.byref(out_len), _BCRYPT_BLOCK_PADDING,
            )
            if st != 0:
                raise OSError(f"BCryptDecrypt size failed: {hex(st)}")
            out_buf = ctypes.create_string_buffer(out_len.value)
            iv_buf2 = ctypes.create_string_buffer(iv, len(iv))
            st = _bcrypt.BCryptDecrypt(
                h_key, ct_buf, len(ciphertext), None, iv_buf2, len(iv),
                out_buf, out_len.value, ctypes.byref(out_len), _BCRYPT_BLOCK_PADDING,
            )
            if st != 0:
                raise OSError(f"BCryptDecrypt failed: {hex(st)}")
            return out_buf.raw[: out_len.value]
        finally:
            _bcrypt.BCryptDestroyKey(h_key)
    finally:
        _bcrypt.BCryptCloseAlgorithmProvider(h_alg, 0)


def _read_bsii_id(buf: bytes, p: int) -> Tuple[Tuple[str, object], int]:
    l = buf[p]
    p += 1
    if l == 0xFF:
        return ("nameless", struct.unpack_from("<Q", buf, p)[0]), p + 8
    if l == 0:
        return ("null", 0), p
    return ("tok", tuple(struct.unpack_from("<Q", buf, p + 8 * i)[0] for i in range(l))), p + 8 * l


def _skip_bsii_val(buf: bytes, p: int, ft: int) -> int:
    if ft == 0x01:
        return p + 4 + struct.unpack_from("<I", buf, p)[0]
    if ft == 0x02:
        c = struct.unpack_from("<I", buf, p)[0]
        p += 4
        for _ in range(c):
            p += 4 + struct.unpack_from("<I", buf, p)[0]
        return p
    if ft == 0x03:
        return p + 8
    if ft == 0x04:
        return p + 4 + 8 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x05:
        return p + 4
    if ft == 0x06:
        return p + 4 + 4 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x07:
        return p + 8
    if ft == 0x08:
        return p + 4 + 8 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x09:
        return p + 12
    if ft == 0x0A:
        return p + 4 + 12 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x11:
        return p + 12
    if ft == 0x12:
        return p + 4 + 12 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x17:
        return p + 16
    if ft == 0x18:
        return p + 4 + 16 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x19:
        return p + 28
    if ft == 0x1A:
        return p + 4 + 28 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x1B:
        return p + 32
    if ft == 0x1C:
        return p + 4 + 32 * struct.unpack_from("<I", buf, p)[0]
    if ft in (0x25, 0x27, 0x2F, 0x37):
        return p + 4
    if ft in (0x26, 0x28, 0x30):
        return p + 4 + 4 * struct.unpack_from("<I", buf, p)[0]
    if ft in (0x2B, 0x31, 0x33):
        return p + 8
    if ft in (0x2C, 0x32, 0x34):
        return p + 4 + 8 * struct.unpack_from("<I", buf, p)[0]
    if ft == 0x35:
        return p + 1
    if ft == 0x36:
        return p + 4 + struct.unpack_from("<I", buf, p)[0]
    if ft == 0x39:
        _, p = _read_bsii_id(buf, p)
        return p
    if ft == 0x3A:
        c = struct.unpack_from("<I", buf, p)[0]
        p += 4
        for _ in range(c):
            _, p = _read_bsii_id(buf, p)
        return p
    raise ValueError(f"Unknown BSII field type {hex(ft)}")


def _parse_bsii_waypoints(data: bytes) -> List[List[float]]:
    p = 8
    structs = {}
    while p + 5 <= len(data):
        bid = struct.unpack_from("<I", data, p)[0]
        if bid != 0:
            break
        p += 4
        valid = data[p]
        p += 1
        if not valid:
            break
        sid = struct.unpack_from("<I", data, p)[0]
        p += 4
        nl = struct.unpack_from("<I", data, p)[0]
        p += 4
        name = data[p : p + nl].decode("utf-8", "ignore")
        p += nl
        fields = []
        while True:
            ft = struct.unpack_from("<I", data, p)[0]
            p += 4
            if ft == 0:
                break
            fl = struct.unpack_from("<I", data, p)[0]
            p += 4
            fn = data[p : p + fl].decode("utf-8", "ignore")
            p += fl
            if ft == 0x37:
                ec = struct.unpack_from("<I", data, p)[0]
                p += 4
                for _ in range(ec):
                    p += 4
                    el = struct.unpack_from("<I", data, p)[0]
                    p += 4 + el
            fields.append((ft, fn))
        structs[sid] = (name, fields)

    econ_sid = next((sid for sid, (nm, _) in structs.items() if nm == "economy"), None)
    wp_sid = next((sid for sid, (nm, _) in structs.items() if nm == "gps_waypoint_storage"), None)
    if econ_sid is None or wp_sid is None:
        return []

    rec_sid = struct.unpack_from("<I", data, p)[0]
    p += 4
    if rec_sid != econ_sid:
        return []
    _, p = _read_bsii_id(data, p)

    ahead_ids: List[int] = []
    for ft, fn in structs[econ_sid][1]:
        if fn == "stored_gps_ahead_waypoints" and ft == 0x3A:
            c = struct.unpack_from("<I", data, p)[0]
            p += 4
            for _ in range(c):
                ident, p = _read_bsii_id(data, p)
                if ident[0] == "nameless":
                    ahead_ids.append(int(ident[1]))
            break
        p = _skip_bsii_val(data, p, ft)

    if not ahead_ids:
        return []

    wp_sig = struct.pack("<IB", wp_sid, 0xFF)
    out: List[List[float]] = []
    for oid in ahead_ids:
        needle = wp_sig + struct.pack("<Q", oid)
        idx = data.find(needle, p)
        if idx == -1:
            continue
        xi, _yi, zi = struct.unpack_from("<iii", data, idx + len(needle))
        if xi == 0x7FFFFFFF or zi == 0x7FFFFFFF:
            continue
        out.append([round(xi / 256.0, 1), round(zi / 256.0, 1)])
    return out


def _parse_text_waypoints(data: bytes) -> List[List[float]]:
    txt = data.decode("utf-8", errors="ignore")
    ahead_ids = re.findall(r"stored_gps_ahead_waypoints\[\d+\]:\s*(_nameless\.[0-9a-fA-F.]+)", txt)
    if not ahead_ids:
        return []
    out: List[List[float]] = []
    for uid in ahead_ids:
        m = re.search(
            rf"gps_waypoint_storage\s*:\s*{re.escape(uid)}\s*\{{[^}}]*nav_node_position:\s*\(([^,]+),\s*([^,]+),\s*([^)]+)\)",
            txt,
            re.DOTALL,
        )
        if not m:
            continue
        try:
            def _pf(s: str) -> float:
                s = s.strip()
                if s.startswith("&"):
                    return struct.unpack("<f", struct.pack("<I", int(s[1:], 16)))[0]
                return float(s)

            out.append([round(_pf(m.group(1)), 1), round(_pf(m.group(3)), 1)])
        except Exception:
            continue
    return out


def find_newest_save() -> Optional[Path]:
    """Find the most recently modified ETS2 game.sii across Steam Cloud and Documents."""
    candidates: List[Path] = []
    roots = [
        Path(r"C:\Program Files (x86)\Steam\userdata"),
        Path(r"D:\Steam\userdata"),
        Path.home() / "Documents" / "Euro Truck Simulator 2" / "steam_profiles",
        Path.home() / "Documents" / "Euro Truck Simulator 2" / "profiles",
    ]
    for root in roots:
        if not root.exists():
            continue
        if root.name == "userdata":
            for g in root.glob("*/227300/remote/profiles/*/save/*/game.sii"):
                if "multiplayer_backup" not in g.parent.name:
                    candidates.append(g)
        else:
            for g in root.glob("*/save/*/game.sii"):
                if "multiplayer_backup" not in g.parent.name:
                    candidates.append(g)
    if not candidates:
        return None
    best = None
    best_mt = -1.0
    for g in candidates:
        try:
            mt = os.stat(g).st_mtime
            if mt > best_mt:
                best_mt = mt
                best = g
        except OSError:
            continue
    return best


def read_ets2_pin(path: Optional[Path] = None) -> dict:
    """Return {'ok': bool, 'waypoints': [[x,z],...], 'mtime': float, 'source': str}."""
    target = path or find_newest_save()
    if target is None or not target.exists():
        return {"ok": False, "waypoints": [], "mtime": 0.0, "source": ""}
    try:
        mt = os.stat(target).st_mtime
        raw = target.read_bytes()
        if raw[:4] == b"ScsC":
            dec = _aes256_cbc_decrypt(raw[56:], _SCS_SII_KEY, raw[36:52])
            data = zlib.decompress(dec)
        elif raw[:4] == b"3nK\x01":
            return {"ok": False, "waypoints": [], "mtime": mt, "source": target.parent.name}
        else:
            data = raw

        if data[:4] == b"BSII":
            wps = _parse_bsii_waypoints(data)
        else:
            wps = _parse_text_waypoints(data)
        return {
            "ok": True,
            "waypoints": wps,
            "mtime": mt,
            "source": target.parent.name,
        }
    except Exception:
        return {"ok": False, "waypoints": [], "mtime": 0.0, "source": target.parent.name}


if __name__ == "__main__":
    import time
    t0 = time.monotonic()
    res = read_ets2_pin()
    print(f"{(time.monotonic() - t0) * 1000:.1f}ms -> {res}")
