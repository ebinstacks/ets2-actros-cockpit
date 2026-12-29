"""
ETS2 Cockpit Dashboard - PC Telemetry & Control Bridge Server
Reads RenCloud scs-sdk-plugin V.1.12.1 shared memory (Local\\SCSTelemetry)
and streams live telemetry to connected phone clients over WebSocket.
Also injects hardware scan-code key inputs into ETS2 via Windows SendInput.
"""

import asyncio
import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import hashlib
import heapq
import io
import json
import logging
import math
import os
import pickle
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Set

from aiohttp import WSMsgType, web
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageGrab, ImageOps

import ets2_pin_reader
import tile_renderer_162

APP_DIR = Path(__file__).resolve().parent
DASHBOARD_HTML = APP_DIR / "dashboard.html"
LOG_FILE = APP_DIR / "server.log"
GET_MEDIA_PS1 = APP_DIR / "get_media.ps1"
VOLUME_PS1 = APP_DIR / "volume.ps1"
TILE_CACHE_DIR = APP_DIR / "tile_cache"
TILE_ALPHA_DIR = APP_DIR / "tile_cache_alpha"
TILE_ACTROS_DIR = APP_DIR / "tile_cache_actros"
TILE_V162_DIR = APP_DIR / "tile_cache_v162"
ACTROS_BG_PNG = APP_DIR / "actros_bg.png"
TILE_REMOTE_BASE = "https://raw.githubusercontent.com/Unicor-p/SCS_Map_Tiles/master/ets2/latest/Tiles"
TILE_MAP_INFO = {
    "maxX": 131072,
    "maxY": 131072,
    "x1": -94621.8047,
    "x2": 79370.13,
    "y1": -80209.1641,
    "y2": 93782.77,
    "tileSize": 512,
    "minZoom": 0,
    "maxZoom": 8,
}
TILE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
TILE_ALPHA_DIR.mkdir(parents=True, exist_ok=True)
TILE_ACTROS_DIR.mkdir(parents=True, exist_ok=True)
TILE_V162_DIR.mkdir(parents=True, exist_ok=True)

CITIES_FILE = APP_DIR / "cities.json"
CITY_COORDS: Dict[str, dict] = {}
if CITIES_FILE.exists():
    try:
        _raw_cities = json.loads(CITIES_FILE.read_text(encoding="utf-8"))
        for _c in _raw_cities.get("citiesList", []):
            _k = str(_c.get("gameName", "")).strip().lower()
            _rn = str(_c.get("realName", "")).strip().lower()
            _entry = {
                "name": str(_c.get("realName", "")),
                "x": float(_c.get("x", 0.0)),
                "z": float(_c.get("z", 0.0)),
            }
            if _k:
                CITY_COORDS[_k] = _entry
            if _rn and _rn not in CITY_COORDS:
                CITY_COORDS[_rn] = _entry
    except Exception as _exc:
        log.warning("Failed to load cities.json: %s", _exc)

ROUTER_PKL = APP_DIR / "ets2_router.pkl"


class ETS2Router:
    """Fast in-memory A* road-network router built from user's ETS2 1.62 game files."""

    def __init__(self, path: Path) -> None:
        self.ready = False
        self.cell_size = 500.0
        self.node_x = []
        self.node_z = []
        self.adj = []
        self.grid = {}
        self.cities = {}
        self.companies = {}
        if not path.exists():
            log.warning("Router index not found at %s", path)
            return
        try:
            t0 = time.monotonic()
            with open(path, "rb") as f:
                data = pickle.load(f)
            self.cell_size = data["cellSize"]
            self.node_x = data["nodeX"]
            self.node_z = data["nodeZ"]
            self.adj = data["adj"]
            self.grid = data["grid"]
            self.cities = data["cities"]
            self.companies = data["companies"]
            self.ready = True
            log.info(
                "ETS2 A* router loaded: %d nodes, %d cities, %d companies (%.2fs)",
                len(self.node_x),
                len(self.cities),
                len(self.companies),
                time.monotonic() - t0,
            )
        except Exception as exc:
            log.warning("Failed to load router index: %s", exc)

    def snap(self, x: float, z: float) -> int:
        if not self.ready:
            return -1
        cs = self.cell_size
        cx, cz = int(x // cs), int(z // cs)
        best = -1
        best_d2 = float("inf")
        for radius in (1, 3, 7, 15):
            for gx in range(cx - radius, cx + radius + 1):
                for gz in range(cz - radius, cz + radius + 1):
                    bucket = self.grid.get((gx, gz))
                    if not bucket:
                        continue
                    for idx in bucket:
                        if not self.adj[idx]:
                            continue
                        dx = self.node_x[idx] - x
                        dz = self.node_z[idx] - z
                        d2 = dx * dx + dz * dz
                        if d2 < best_d2:
                            best_d2 = d2
                            best = idx
            if best != -1:
                return best
        return best

    def resolve_dest(self, city_id: str, city_name: str, comp_id: str):
        ck = (city_id or "").strip().lower()
        cn = (city_name or "").strip().lower()
        mk = (comp_id or "").strip().lower()
        for ckey in (ck, cn):
            if ckey and mk:
                comp = self.companies.get(f"{ckey}|{mk}")
                if comp:
                    return comp[2], comp[0], comp[1], (city_name or ckey.title())
        for ckey in (ck, cn):
            if ckey and ckey in self.cities:
                ct = self.cities[ckey]
                return ct["node"], ct["x"], ct["z"], ct["name"]
        # Fallback partial match on display name
        if cn:
            for k, ct in self.cities.items():
                if ct["name"].lower() == cn:
                    return ct["node"], ct["x"], ct["z"], ct["name"]
        return -1, 0.0, 0.0, city_name or city_id

    def _solve_astar(self, s_idx: int, g_idx: int, dx: float, dz: float, dst_label: str) -> dict:
        t0 = time.monotonic()
        node_x, node_z, adj = self.node_x, self.node_z, self.adj
        gx, gz = node_x[g_idx], node_z[g_idx]
        inv_v = 1.0 / 32.0
        pq = [(0.0, s_idx)]
        g_cost = {s_idx: 0.0}
        parent = {}
        found = False
        iters = 0
        while pq and iters < 250000:
            iters += 1
            _, u = heapq.heappop(pq)
            if u == g_idx:
                found = True
                break
            gu = g_cost[u]
            for v, dur, _ in adj[u]:
                ng = gu + dur
                if ng < g_cost.get(v, float("inf")):
                    g_cost[v] = ng
                    parent[v] = u
                    h = math.hypot(node_x[v] - gx, node_z[v] - gz) * inv_v
                    heapq.heappush(pq, (ng + h, v))

        if not found:
            return {"ok": False, "points": [], "error": "No road path found"}

        pts = []
        dist_m = 0.0
        cur = g_idx
        prev = None
        while cur in parent:
            cx, cz = node_x[cur], node_z[cur]
            pts.append([round(cx, 1), round(cz, 1)])
            if prev is not None:
                dist_m += math.hypot(cx - prev[0], cz - prev[1])
            prev = (cx, cz)
            cur = parent[cur]
        sx_n, sz_n = node_x[s_idx], node_z[s_idx]
        if prev is not None:
            dist_m += math.hypot(sx_n - prev[0], sz_n - prev[1])
        pts.append([round(sx_n, 1), round(sz_n, 1)])
        pts.reverse()
        return {
            "ok": True,
            "points": pts,
            "dstName": dst_label,
            "dstX": round(dx, 1),
            "dstZ": round(dz, 1),
            "distKm": round(dist_m / 1000.0, 1),
            "ms": round((time.monotonic() - t0) * 1000, 1),
        }

    def route(self, sx: float, sz: float, city_id: str, city_name: str = "", comp_id: str = "") -> dict:
        if not self.ready:
            return {"ok": False, "points": [], "error": "Router not loaded"}
        g_idx, dx, dz, dst_label = self.resolve_dest(city_id, city_name, comp_id)
        if g_idx < 0:
            return {"ok": False, "points": [], "error": f"Unknown city: {city_id or city_name}"}
        s_idx = self.snap(sx, sz)
        if s_idx < 0:
            return {"ok": False, "points": [], "error": "Could not snap start to road"}
        return self._solve_astar(s_idx, g_idx, dx, dz, dst_label)

    def route_xy(self, sx: float, sz: float, dx: float, dz: float, label: str = "Custom Pin") -> dict:
        if not self.ready:
            return {"ok": False, "points": [], "error": "Router not loaded"}
        s_idx = self.snap(sx, sz)
        if s_idx < 0:
            return {"ok": False, "points": [], "error": "Could not snap start to road"}
        g_idx = self.snap(dx, dz)
        if g_idx < 0:
            return {"ok": False, "points": [], "error": "No road near tapped point"}
        return self._solve_astar(s_idx, g_idx, self.node_x[g_idx], self.node_z[g_idx], label)


_BLANK_TILE_BUF = io.BytesIO()
Image.new("RGBA", (512, 512), (0, 0, 0, 0)).save(_BLANK_TILE_BUF, format="PNG")
BLANK_TILE_PNG = _BLANK_TILE_BUF.getvalue()

_log_handlers = [logging.FileHandler(LOG_FILE, encoding="utf-8")]
if sys.stderr is not None:
    _log_handlers.append(logging.StreamHandler(sys.stderr))

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=_log_handlers,
    force=True,
)
log = logging.getLogger("ets2-cockpit")
ROUTER = ETS2Router(ROUTER_PKL)
TILE_RENDERER = tile_renderer_162.ETS2TileRenderer(ROUTER)
log.info(
    "Native ETS2 1.62 tile renderer ready: %d segments, %d cities",
    len(TILE_RENDERER.segs),
    len(TILE_RENDERER.cities),
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
HOST = "0.0.0.0"
PORT = 18765
MMF_NAME = "Local\\SCSTelemetry"
MMF_SIZE = 32 * 1024
SEND_HZ = 30.0

# ---------------------------------------------------------------------------
# Windows Shared Memory Reader (read-only open, never creates empty mapping)
# ---------------------------------------------------------------------------
FILE_MAP_READ = 0x0004
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenFileMappingW.restype = wintypes.HANDLE
kernel32.MapViewOfFile.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
]
kernel32.MapViewOfFile.restype = ctypes.c_void_p
kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
kernel32.UnmapViewOfFile.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


class _Cursor:
    """Byte cursor matching RenCloud SCSSdkConvert.cs exactly."""

    def __init__(self, buf: bytes):
        self.buf = buf
        self.pos = 0

    def seek(self, offset: int) -> None:
        self.pos = offset

    def skip(self, n: int) -> None:
        self.pos += n

    def align4(self) -> None:
        rem = self.pos % 4
        if rem:
            self.pos += 4 - rem

    def read_bool(self) -> bool:
        val = self.buf[self.pos] != 0
        self.pos += 1
        return val

    def read_bools(self, n: int) -> list:
        res = [self.buf[self.pos + i] != 0 for i in range(n)]
        self.pos += n
        return res

    def read_u32(self) -> int:
        self.align4()
        val = struct.unpack_from("<I", self.buf, self.pos)[0]
        self.pos += 4
        return val

    def read_u32s(self, n: int) -> list:
        self.align4()
        vals = list(struct.unpack_from(f"<{n}I", self.buf, self.pos))
        self.pos += 4 * n
        return vals

    def read_i32(self) -> int:
        self.align4()
        val = struct.unpack_from("<i", self.buf, self.pos)[0]
        self.pos += 4
        return val

    def read_i32s(self, n: int) -> list:
        self.align4()
        vals = list(struct.unpack_from(f"<{n}i", self.buf, self.pos))
        self.pos += 4 * n
        return vals

    def read_u64(self) -> int:
        val = struct.unpack_from("<Q", self.buf, self.pos)[0]
        self.pos += 8
        return val

    def read_i64(self) -> int:
        val = struct.unpack_from("<q", self.buf, self.pos)[0]
        self.pos += 8
        return val

    def read_f32(self) -> float:
        self.align4()
        val = struct.unpack_from("<f", self.buf, self.pos)[0]
        self.pos += 4
        if not math.isfinite(val):
            return 0.0
        return val

    def read_f32s(self, n: int) -> list:
        self.align4()
        vals = struct.unpack_from(f"<{n}f", self.buf, self.pos)
        self.pos += 4 * n
        return [v if math.isfinite(v) else 0.0 for v in vals]

    def read_str(self, length: int = 64) -> str:
        raw = self.buf[self.pos : self.pos + length]
        self.pos += length
        nul = raw.find(b"\x00")
        if nul != -1:
            raw = raw[:nul]
        return raw.decode("utf-8", errors="ignore").strip()


def parse_scs_telemetry(data: bytes) -> dict:
    """Parse RenCloud scs-sdk-plugin V.1.12.1 shared memory into compact JSON."""
    c = _Cursor(data)

    # Zone 0 (offset 0)
    sdk_active = c.read_bool()
    c.skip(3)
    paused = c.read_bool()
    c.skip(3)
    timestamp = c.read_u64()

    # Zone 1 (offset 40)
    c.seek(40)
    dll_version = c.read_u32()
    game_ver_major = c.read_u32()
    game_ver_minor = c.read_u32()
    game_id = c.read_u32()  # 0=unknown, 1=ETS2, 2=ATS
    c.read_u32()  # telemetry major
    c.read_u32()  # telemetry minor
    game_time = c.read_u32()
    forward_gears = c.read_u32()
    reverse_gears = c.read_u32()
    retarder_steps = c.read_u32()
    wheel_count = c.read_u32()
    c.read_u32()  # selector count
    delivery_time = c.read_u32()
    c.read_u32()  # max trailer count
    c.read_u32()  # unit count
    planned_dist_km = c.read_u32()
    c.read_u32()  # shifter slot
    retarder_brake = c.read_u32()

    # Zone 2 (offset 500)
    c.seek(500)
    rest_stop = c.read_i32()
    gear = c.read_i32()
    gear_dashboard = c.read_i32()

    # Zone 3 (offset 700)
    c.seek(700)
    c.read_f32()  # scale
    fuel_capacity = c.read_f32()
    c.read_f32()  # fuel warning factor
    adblue_capacity = c.read_f32()
    c.read_f32()  # adblue warning factor
    c.read_f32()  # air pressure warning
    c.read_f32()  # air pressure emergency
    c.read_f32()  # oil pressure warning
    c.read_f32()  # water temp warning
    c.read_f32()  # battery voltage warning
    rpm_max = c.read_f32()
    c.read_f32()  # gear differential
    cargo_mass = c.read_f32()
    wheel_radii = c.read_f32s(16)
    c.read_f32s(24)  # gear ratios forward
    c.read_f32s(8)  # gear ratios reverse
    c.read_f32()  # unit mass

    speed_ms = c.read_f32()  # m/s
    rpm = c.read_f32()
    user_steer = c.read_f32()
    user_throttle = c.read_f32()
    user_brake = c.read_f32()
    user_clutch = c.read_f32()
    c.read_f32s(4)  # game steer/throttle/brake/clutch
    cruise_speed_ms = c.read_f32()
    air_pressure = c.read_f32()
    brake_temp = c.read_f32()
    fuel = c.read_f32()
    fuel_avg = c.read_f32()
    fuel_range = c.read_f32()
    adblue = c.read_f32()
    oil_pressure = c.read_f32()
    oil_temp = c.read_f32()
    water_temp = c.read_f32()
    battery_voltage = c.read_f32()
    dash_backlight = c.read_f32()
    wear_engine = c.read_f32()
    wear_trans = c.read_f32()
    wear_cabin = c.read_f32()
    wear_chassis = c.read_f32()
    wear_wheels = c.read_f32()
    odometer = c.read_f32()
    route_distance = c.read_f32()  # meters
    route_time = c.read_f32()  # seconds
    speed_limit_ms = c.read_f32()  # m/s
    c.read_f32s(16)  # wheel suspDeflection
    c.read_f32s(16)  # wheel velocity
    wheel_steer = c.read_f32s(16)
    c.read_f32s(16)  # wheel rotation
    wheel_lift = c.read_f32s(16)
    wheel_lift_off = c.read_f32s(16)
    c.read_f32()  # JobDelivered.CargoDamage
    c.read_f32()  # JobDelivered.DistanceKm
    c.read_f32()  # RefuelEvent.Amount
    cargo_damage = c.read_f32()  # JobValues.CargoValues.CargoDamage

    # Zone 4 (offset 1500)
    c.seek(1500)
    w_bools = c.read_bools(64)  # steerable[16], simulated[16], powered[16], liftable[16]
    w_steerable = w_bools[0:16]
    w_powered = w_bools[32:48]
    w_liftable = w_bools[48:64]
    cargo_loaded = c.read_bool()
    c.read_bool()  # special job
    park_brake = c.read_bool()
    motor_brake = c.read_bool()
    warn_air = c.read_bool()
    warn_air_em = c.read_bool()
    warn_fuel = c.read_bool()
    warn_adblue = c.read_bool()
    warn_oil = c.read_bool()
    warn_water = c.read_bool()
    warn_battery = c.read_bool()
    electric_on = c.read_bool()
    engine_on = c.read_bool()
    wipers = c.read_bool()
    blinker_l_active = c.read_bool()
    blinker_r_active = c.read_bool()
    blinker_l_on = c.read_bool()
    blinker_r_on = c.read_bool()
    lights_parking = c.read_bool()
    lights_low = c.read_bool()
    lights_high = c.read_bool()
    lights_beacon = c.read_bool()
    lights_brake = c.read_bool()
    lights_reverse = c.read_bool()
    lights_hazard = c.read_bool()
    cruise_on = c.read_bool()
    c.read_bools(16)  # wheels on ground
    c.read_bools(2)  # shifter toggle
    diff_lock = c.read_bool()
    lift_axle = c.read_bool()
    lift_axle_ind = c.read_bool()
    trailer_lift_axle = c.read_bool()
    trailer_lift_axle_ind = c.read_bool()

    # Zone 6 (offset 1640) - exact truck hook & 3D wheel positions
    truck_wheels = []
    truck_hook = [0.0, 0.0, 0.0]
    if len(data) >= 1872:
        hx, hy, hz = struct.unpack_from("<fff", data, 1664)
        if math.isfinite(hx) and math.isfinite(hy) and math.isfinite(hz):
            truck_hook = [round(hx, 3), round(hy, 3), round(hz, 3)]
        wx_arr = struct.unpack_from("<16f", data, 1676)
        wy_arr = struct.unpack_from("<16f", data, 1740)
        wz_arr = struct.unpack_from("<16f", data, 1804)
        wc = max(0, min(16, int(wheel_count)))
        for i in range(wc):
            wx, wy, wz = wx_arr[i], wy_arr[i], wz_arr[i]
            if not (math.isfinite(wx) and math.isfinite(wy) and math.isfinite(wz)):
                continue
            wr = wheel_radii[i] if (math.isfinite(wheel_radii[i]) and 0.2 <= wheel_radii[i] <= 1.2) else 0.52
            lift_val = wheel_lift[i] if math.isfinite(wheel_lift[i]) else 0.0
            lift_off = wheel_lift_off[i] if math.isfinite(wheel_lift_off[i]) else 0.0
            st_val = wheel_steer[i] if math.isfinite(wheel_steer[i]) else 0.0
            # Compact tuple: [x, y, z, r, steerTurns, lift(0..1), liftOff, liftable, powered, steerable]
            truck_wheels.append([
                round(wx, 3), round(wy, 3), round(wz, 3), round(wr, 3),
                round(st_val, 3), round(max(0.0, min(1.0, lift_val)), 3),
                round(lift_off, 3), 1 if w_liftable[i] else 0,
                1 if w_powered[i] else 0, 1 if w_steerable[i] else 0,
            ])

    # Zone 7 (offset 2200) - truck world placement (double x 6)
    c.seek(2200)
    pos_x = struct.unpack_from("<d", data, 2200)[0]
    pos_y = struct.unpack_from("<d", data, 2208)[0]
    pos_z = struct.unpack_from("<d", data, 2216)[0]
    rot_x = struct.unpack_from("<d", data, 2224)[0]  # heading turns [0..1)
    if not math.isfinite(pos_x):
        pos_x = 0.0
    if not math.isfinite(pos_y):
        pos_y = 0.0
    if not math.isfinite(pos_z):
        pos_z = 0.0
    if not math.isfinite(rot_x):
        rot_x = 0.0
    heading_deg = (rot_x * 360.0) % 360.0

    # Zone 8 (offset 2300) - strings
    c.seek(2300)
    c.read_str(64)  # truck brand id
    truck_brand = c.read_str(64)
    c.read_str(64)  # truck id
    truck_name = c.read_str(64)
    c.read_str(64)  # cargo id
    cargo_name = c.read_str(64)
    city_dst_id = c.read_str(64)  # city dst id
    city_dst = c.read_str(64)
    comp_dst_id = c.read_str(64)  # comp dst id
    c.read_str(64)  # comp dst
    city_src_id = c.read_str(64)  # city src id
    city_src = c.read_str(64)

    # Zone 9 (offset 4000) - job income
    c.seek(4000)
    job_income = c.read_u64()

    # Zone 11 (offset 4300) - special events
    c.seek(4300)
    on_job = c.read_bool()

    # Zone 14 (offset 6000) - trailer 0 attached flag, damage, exact wheels & world placement
    trailer_attached = data[6000 + 80] != 0 if len(data) > 6080 else False
    trl_dmg_cargo = trl_dmg_chassis = trl_dmg_wheels = trl_dmg_body = 0.0
    trl_wheels = []
    trl_hook = [0.0, 0.0, 0.0]
    if trailer_attached and len(data) >= 6168:
        tc, tch, tw, tb = struct.unpack_from("<ffff", data, 6152)
        trl_dmg_cargo = tc if math.isfinite(tc) else 0.0
        trl_dmg_chassis = tch if math.isfinite(tch) else 0.0
        trl_dmg_wheels = tw if math.isfinite(tw) else 0.0
        trl_dmg_body = tb if math.isfinite(tb) else 0.0
    if trailer_attached and len(data) >= 6872:
        t_liftable = [data[6000 + 48 + i] != 0 for i in range(16)]
        t_steerable = [data[6000 + i] != 0 for i in range(16)]
        t_wc = struct.unpack_from("<I", data, 6148)[0]
        t_steer = struct.unpack_from("<16f", data, 6296)
        t_lift = struct.unpack_from("<16f", data, 6424)
        t_lift_off = struct.unpack_from("<16f", data, 6488)
        t_rad = struct.unpack_from("<16f", data, 6552)
        thx, thy, thz = struct.unpack_from("<fff", data, 6664)
        if math.isfinite(thx) and math.isfinite(thy) and math.isfinite(thz):
            trl_hook = [round(thx, 3), round(thy, 3), round(thz, 3)]
        twx = struct.unpack_from("<16f", data, 6676)
        twy = struct.unpack_from("<16f", data, 6740)
        twz = struct.unpack_from("<16f", data, 6804)
        t_wc_c = max(0, min(16, int(t_wc)))
        for i in range(t_wc_c):
            wx, wy, wz = twx[i], twy[i], twz[i]
            if not (math.isfinite(wx) and math.isfinite(wy) and math.isfinite(wz)):
                continue
            wr = t_rad[i] if (math.isfinite(t_rad[i]) and 0.2 <= t_rad[i] <= 1.2) else 0.49
            lv = t_lift[i] if math.isfinite(t_lift[i]) else 0.0
            lo = t_lift_off[i] if math.isfinite(t_lift_off[i]) else 0.0
            sv = t_steer[i] if math.isfinite(t_steer[i]) else 0.0
            trl_wheels.append([
                round(wx, 3), round(wy, 3), round(wz, 3), round(wr, 3),
                round(sv, 3), round(max(0.0, min(1.0, lv)), 3),
                round(lo, 3), 1 if t_liftable[i] else 0, 0,
                1 if t_steerable[i] else 0,
            ])
    trl_x = trl_z = trl_heading_deg = trailer_angle_deg = 0.0
    if trailer_attached and len(data) >= 6920:
        tx = struct.unpack_from("<d", data, 6872)[0]
        tz = struct.unpack_from("<d", data, 6888)[0]
        trx = struct.unpack_from("<d", data, 6896)[0]
        if math.isfinite(tx) and math.isfinite(tz) and math.isfinite(trx):
            trl_x = tx
            trl_z = tz
            trl_heading_deg = (trx * 360.0) % 360.0
            diff = (trl_heading_deg - heading_deg + 540.0) % 360.0 - 180.0
            trailer_angle_deg = round(diff, 1)

    speed_kmh = abs(speed_ms) * 3.6
    limit_kmh = max(0.0, speed_limit_ms * 3.6)
    cruise_kmh = max(0.0, cruise_speed_ms * 3.6)
    damage_pct = max(wear_engine, wear_trans, wear_cabin, wear_chassis, wear_wheels) * 100.0

    if rpm_max <= 100:
        rpm_max = 2500.0

    if (abs(pos_x) < 1.0 and abs(pos_z) < 1.0):
        pos_valid = False
    else:
        pos_valid = True

    return {
        "type": "telemetry",
        "connected": True,
        "demo": False,
        "sdkActive": sdk_active,
        "paused": paused,
        "posValid": pos_valid,
        "game": "ETS2" if game_id == 1 else ("ATS" if game_id == 2 else "ETS2"),
        "gameVer": f"{game_ver_major}.{game_ver_minor}",
        "dllVer": dll_version,
        "ts": timestamp,
        "gameTime": game_time,
        "speed": round(speed_kmh, 1),
        "speedLimit": round(limit_kmh, 0),
        "rpm": round(max(0.0, rpm), 0),
        "rpmMax": round(rpm_max, 0),
        "gear": gear,
        "gearDash": gear_dashboard,
        "fwdGears": forward_gears,
        "revGears": reverse_gears,
        "throttle": round(max(0.0, min(1.0, user_throttle)), 2),
        "brake": round(max(0.0, min(1.0, user_brake)), 2),
        "clutch": round(max(0.0, min(1.0, user_clutch)), 2),
        "steer": round(user_steer, 2),
        "fuel": round(fuel, 1),
        "fuelCap": round(max(1.0, fuel_capacity), 1),
        "fuelRange": round(max(0.0, fuel_range), 0),
        "fuelAvg": round(max(0.0, fuel_avg * 100.0), 1),  # L/100km
        "adblue": round(adblue, 1),
        "adblueCap": round(max(1.0, adblue_capacity), 1),
        "airPsi": round(air_pressure, 1),
        "waterTemp": round(water_temp, 1),
        "oilTemp": round(oil_temp, 1),
        "oilPsi": round(oil_pressure, 1),
        "batteryV": round(battery_voltage, 1),
        "brakeTemp": round(brake_temp, 1),
        "odometer": round(odometer, 0),
        "damage": round(max(0.0, min(100.0, damage_pct)), 1),
        "wearEngine": round(max(0.0, min(100.0, wear_engine * 100.0)), 1),
        "wearTrans": round(max(0.0, min(100.0, wear_trans * 100.0)), 1),
        "wearCabin": round(max(0.0, min(100.0, wear_cabin * 100.0)), 1),
        "wearChassis": round(max(0.0, min(100.0, wear_chassis * 100.0)), 1),
        "wearWheels": round(max(0.0, min(100.0, wear_wheels * 100.0)), 1),
        "trlDmgCargo": round(max(0.0, min(100.0, trl_dmg_cargo * 100.0)), 1),
        "trlDmgChassis": round(max(0.0, min(100.0, trl_dmg_chassis * 100.0)), 1),
        "trlDmgWheels": round(max(0.0, min(100.0, trl_dmg_wheels * 100.0)), 1),
        "trlDmgBody": round(max(0.0, min(100.0, trl_dmg_body * 100.0)), 1),
        "cargoDamage": round(max(0.0, min(100.0, max(cargo_damage, trl_dmg_cargo) * 100.0)), 1),
        "electric": electric_on,
        "engine": engine_on,
        "parkBrake": park_brake,
        "motorBrake": motor_brake,
        "retarder": retarder_brake,
        "retarderSteps": retarder_steps,
        "wipers": wipers,
        "blinkerL": blinker_l_on,
        "blinkerR": blinker_r_on,
        "blinkerLAct": blinker_l_active,
        "blinkerRAct": blinker_r_active,
        "lightsPark": lights_parking,
        "lightsLow": lights_low,
        "lightsHigh": lights_high,
        "beacon": lights_beacon,
        "hazard": lights_hazard,
        "lightsBrake": lights_brake,
        "lightsRev": lights_reverse,
        "cruise": cruise_on,
        "cruiseSpeed": round(cruise_kmh, 0),
        "diffLock": diff_lock,
        "liftAxle": lift_axle,
        "trailerLiftAxle": trailer_lift_axle,
        "trailerAttached": trailer_attached,
        "warnFuel": warn_fuel,
        "warnAir": warn_air or warn_air_em,
        "warnOil": warn_oil,
        "warnWater": warn_water,
        "warnBattery": warn_battery,
        "warnAdblue": warn_adblue,
        "truckBrand": truck_brand,
        "truckName": truck_name,
        "wheelCount": len(truck_wheels),
        "truckWheels": truck_wheels,
        "truckHook": truck_hook,
        "trlWheelCount": len(trl_wheels),
        "trlWheels": trl_wheels,
        "trlHook": trl_hook,
        "onJob": bool(on_job or cargo_loaded or city_dst_id or (city_dst and route_distance > 1.0)),
        "cargo": cargo_name,
        "cargoMass": round(cargo_mass / 1000.0, 1),  # tons
        "citySrc": city_src,
        "cityDst": city_dst,
        "citySrcId": city_src_id,
        "cityDstId": city_dst_id,
        "compDstId": comp_dst_id,
        "routeDistKm": round(max(0.0, route_distance / 1000.0), 1),
        "routeTimeMin": round(max(0.0, route_time / 60.0), 0),
        "jobIncome": int(job_income),
        "plannedDistKm": planned_dist_km,
        "restStopMin": rest_stop,
        "deliveryTime": delivery_time,
        "posX": round(pos_x, 1),
        "posY": round(pos_y, 1),
        "posZ": round(pos_z, 1),
        "heading": round(heading_deg, 1),
        "trlX": round(trl_x, 1),
        "trlZ": round(trl_z, 1),
        "trlHeading": round(trl_heading_deg, 1),
        "trlAngle": trailer_angle_deg,
    }


class SCSMemoryReader:
    def __init__(self) -> None:
        self._handle = None
        self._view = None
        self._buf = ctypes.create_string_buffer(MMF_SIZE)

    def _try_open(self) -> bool:
        if self._view:
            return True
        handle = kernel32.OpenFileMappingW(FILE_MAP_READ, False, MMF_NAME)
        if not handle:
            return False
        view = kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, MMF_SIZE)
        if not view:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        self._view = view
        log.info("Attached to ETS2 shared memory (%s)", MMF_NAME)
        return True

    def read(self) -> Optional[dict]:
        if not self._try_open():
            return None
        try:
            ctypes.memmove(self._buf, self._view, MMF_SIZE)
            raw = self._buf.raw
            parsed = parse_scs_telemetry(raw)
            if not parsed["sdkActive"]:
                return parsed
            return parsed
        except Exception as exc:
            log.warning("Telemetry read error: %s", exc)
            self.close()
            return None

    def close(self) -> None:
        if self._view:
            kernel32.UnmapViewOfFile(self._view)
            self._view = None
        if self._handle:
            kernel32.CloseHandle(self._handle)
            self._handle = None


# ---------------------------------------------------------------------------
# Hardware Scan Code Key Injection (DirectInput / ETS2 Compatible)
# ---------------------------------------------------------------------------
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

# Exact keybindings read from user's ETS2 profile (your ETS2 profile controls.sii)
# Format: action -> (scan_code, extended, label, default_key)
ACTION_KEYS: Dict[str, tuple] = {
    "engine": (0x12, False, "Engine Start/Stop", "E"),
    "wipers": (0x19, False, "Wipers", "P"),
    "light": (0x26, False, "Headlights", "L"),
    "hblight": (0x25, False, "High Beam", "K"),
    "lighthorn": (0x24, False, "Light Flash", "J"),
    "lblinker": (0x1A, False, "Left Blinker", "["),
    "rblinker": (0x1B, False, "Right Blinker", "]"),
    "hazard": (0x21, False, "Hazard 4-Way", "F"),
    "parkbrake": (0x39, False, "Parking Brake", "Space"),
    "cruise": (0x2E, False, "Cruise Control", "C"),
    "horn": (0x23, False, "Horn", "H"),
    "airhorn": (0x31, False, "Air Horn", "N"),
    "beacon": (0x18, False, "Beacon", "O"),
    "diflock": (0x2F, False, "Diff Lock", "V"),
    "liftaxle": (0x16, False, "Lift Axle", "U"),
    "attach": (0x14, False, "Trailer Attach", "T"),
    "motorbrake": (0x30, False, "Engine Brake", "B"),
    "retarderup": (0x27, False, "Retarder +", ";"),
    "retarderdown": (0x28, False, "Retarder -", "'"),
    "display": (0x17, False, "Dash Info", "I"),
    "mirrors": (0x3C, False, "Mirrors HUD", "F2"),
    "hud": (0x3D, False, "Route Advisor", "F3"),
    "map": (0x32, False, "World Map", "M"),
    "radio": (0x13, False, "Radio", "R"),
    "cam1": (0x02, False, "Interior Cam", "1"),
    "cam2": (0x03, False, "Chase Cam", "2"),
    "cam3": (0x04, False, "Top Cam", "3"),
    "cam4": (0x05, False, "Roof Cam", "4"),
    "cam5": (0x06, False, "Window/Rear Cam", "5"),
    "screenshot": (0x44, False, "Screenshot", "F10"),
    "escape": (0x01, False, "Pause / Menu", "Esc"),
    "quickpark": (0x10, False, "Quick Park", "Q"),
    "quicksave": (0x46, False, "Quicksave Pin Sync", "ScrollLock"),
    "service": (0x41, False, "Service / Tow", "F7"),
}


def send_scancode(scan: int, extended: bool, key_up: bool) -> None:
    flags = KEYEVENTF_SCANCODE
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    inp = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# Windows virtual keys for global PC media & volume control
MEDIA_VKS: Dict[str, tuple] = {
    "playpause": (0xB3, "Play / Pause"),
    "next": (0xB0, "Next Track"),
    "prev": (0xB1, "Previous Track"),
    "stop": (0xB2, "Stop"),
    "volup": (0xAF, "Volume +"),
    "voldown": (0xAE, "Volume -"),
    "volmute": (0xAD, "Mute"),
}


def send_vk(vk: int, extended: bool = True) -> bool:
    """Press and release a Windows virtual key (global media/volume keys)."""
    flags_dn = KEYEVENTF_EXTENDEDKEY if extended else 0
    flags_up = flags_dn | KEYEVENTF_KEYUP
    dn = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags_dn, time=0, dwExtraInfo=0)
        ),
    )
    up = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags_up, time=0, dwExtraInfo=0)
        ),
    )
    r1 = user32.SendInput(1, ctypes.byref(dn), ctypes.sizeof(INPUT))
    r2 = user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))
    return (r1 == 1) and (r2 == 1)


def _read_media_smtc() -> dict:
    """Query active Windows SMTC media session via get_media.ps1 (no console flash)."""
    empty = {
        "ok": True,
        "active": False,
        "app": "",
        "title": "",
        "artist": "",
        "album": "",
        "status": "Closed",
        "pos": 0.0,
        "dur": 0.0,
        "canPause": False,
        "canPlay": False,
        "canNext": False,
        "canPrev": False,
        "canStop": False,
        "thumb": "",
    }
    if not GET_MEDIA_PS1.exists():
        empty["err"] = "get_media.ps1 missing"
        return empty
    try:
        creationflags = 0x08000000  # CREATE_NO_WINDOW
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(GET_MEDIA_PS1),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            creationflags=creationflags,
        )
        out = (proc.stdout or "").strip()
        if not out:
            return empty
        # Parse last JSON line in case PowerShell emitted warnings
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                data = json.loads(line)
                if isinstance(data, dict):
                    return data
        return empty
    except Exception as exc:
        log.debug("SMTC media read failed: %s", exc)
        return empty


def _run_volume_ps(action: str = "get", level: int = -1) -> dict:
    """Get/set Windows master volume via CoreAudio (no console flash)."""
    if not VOLUME_PS1.exists():
        return {"ok": False}
    try:
        args = [
            "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(VOLUME_PS1), "-Action", action,
        ]
        if action == "set" and 0 <= level <= 100:
            args.extend(["-Level", str(int(level))])
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4.0,
            creationflags=0x08000000,
        )
        out = (proc.stdout or "").strip()
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                return json.loads(line)
    except Exception as exc:
        log.debug("CoreAudio volume call failed: %s", exc)
    return {"ok": False}


# ---------------------------------------------------------------------------
# Demo Telemetry Simulator (for instant preview before launching ETS2)
# ---------------------------------------------------------------------------
class DemoSimulator:
    def __init__(self) -> None:
        self.t = 0.0
        self.engine = True
        self.electric = True
        self.park_brake = False
        self.wipers = False
        self.lights_mode = 2  # 0=off, 1=park, 2=low
        self.lights_high = False
        self.beacon = False
        self.blinker_l = False
        self.blinker_r = False
        self.hazard = False
        self.cruise = False
        self.diff_lock = False
        self.lift_axle = False
        self.motor_brake = False
        self.retarder = 0
        self.trailer = True
        self.odometer = 128432.0
        self.fuel = 812.0
        self.reversing = False
        self.pos_x = 11300.0
        self.pos_z = -6900.0
        self.heading = 12.0
        self.trl_heading = 12.0
        # Drive DEMO smoothly along the REAL ETS2 1.62 Berlin -> Amsterdam road polyline!
        self._demo_path = []
        self._demo_seg = 0
        self._demo_s = 0.0
        self._init_demo_path()

    def _init_demo_path(self) -> None:
        try:
            # Start right on real ETS2 1.62 A13 south of Berlin heading straight toward Amsterdam!
            r = ROUTER.route(11380.0, -7250.0, "amsterdam", "Amsterdam", "")
            if r.get("ok") and len(r.get("points", [])) > 10:
                self._demo_path = r["points"]
                self._demo_seg = 0
                self._demo_s = 0.0
                self.pos_x, self.pos_z = float(self._demo_path[0][0]), float(self._demo_path[0][1])
                nx, nz = float(self._demo_path[1][0]), float(self._demo_path[1][1])
                self.heading = (math.degrees(math.atan2(-(nx - self.pos_x), -(nz - self.pos_z)))) % 360.0
                self.trl_heading = self.heading
        except Exception as exc:
            log.warning("Demo path init failed: %s", exc)

    def handle_action(self, action: str) -> None:
        if action == "engine":
            self.engine = not self.engine
            if self.engine:
                self.electric = True
        elif action == "parkbrake":
            self.park_brake = not self.park_brake
        elif action == "wipers":
            self.wipers = not self.wipers
        elif action == "light":
            self.lights_mode = (self.lights_mode + 1) % 3
            if self.lights_mode == 0:
                self.lights_high = False
        elif action == "hblight":
            if self.lights_mode >= 2:
                self.lights_high = not self.lights_high
        elif action == "beacon":
            self.beacon = not self.beacon
        elif action == "lblinker":
            self.blinker_l = not self.blinker_l
            if self.blinker_l:
                self.blinker_r = False
        elif action == "rblinker":
            self.blinker_r = not self.blinker_r
            if self.blinker_r:
                self.blinker_l = False
        elif action == "hazard":
            self.hazard = not self.hazard
        elif action == "cruise":
            self.cruise = not self.cruise
        elif action == "diflock":
            self.diff_lock = not self.diff_lock
        elif action == "liftaxle":
            self.lift_axle = not self.lift_axle
        elif action == "motorbrake":
            self.motor_brake = not self.motor_brake
        elif action == "retarderup":
            self.retarder = min(5, self.retarder + 1)
        elif action == "retarderdown":
            self.retarder = max(0, self.retarder - 1)
        elif action == "attach":
            self.trailer = not self.trailer
        elif action == "demo_rev":
            self.reversing = not self.reversing
            if self.reversing:
                self.engine = True
                self.park_brake = False
                self.cruise = False

    def step(self, dt: float) -> dict:
        self.t += dt
        steer = 0.15 * math.sin(self.t * 0.5)
        if not self.engine or self.park_brake:
            speed = 0.0
            rpm = 620.0 if self.engine else 0.0
            gear = 0
            throttle = 0.0
            brake = 1.0 if self.park_brake else 0.0
            lights_rev = False
        elif self.reversing:
            speed = 7.5 + 2.5 * math.sin(self.t * 0.8)
            rpm = 950.0 + 280.0 * (0.5 + 0.5 * math.sin(self.t * 0.8))
            gear = -1
            throttle = 0.28
            brake = 0.0
            steer = 0.45 * math.sin(self.t * 0.65)
            lights_rev = True
            self.heading = (self.heading - steer * 14.0 * dt) % 360.0
            rad = math.radians(self.heading)
            self.pos_x += math.sin(rad) * (speed / 3.6) * dt
            self.pos_z += math.cos(rad) * (speed / 3.6) * dt
            target_diff = steer * 42.0
            cur_diff = (self.trl_heading - self.heading + 540.0) % 360.0 - 180.0
            cur_diff += (target_diff - cur_diff) * min(1.0, dt * 1.4)
            self.trl_heading = (self.heading + cur_diff) % 360.0
        else:
            wave = 0.5 + 0.5 * math.sin(self.t * 0.28 - 0.8)
            speed = 86.0 if self.cruise else (24.0 + 68.0 * wave)
            gear = max(1, min(12, int(speed / 7.8) + 1))
            gear_base = (gear - 1) * 7.8
            gear_frac = max(0.0, min(1.0, (speed - gear_base) / 7.8))
            rpm = 1050.0 + gear_frac * 920.0 + 40.0 * math.sin(self.t * 3.1)
            throttle = 0.35 + 0.55 * max(0.0, math.cos(self.t * 0.28 - 0.8))
            brake = 0.0 if throttle > 0.2 else 0.35
            lights_rev = False
            self.odometer += (speed / 3600.0) * dt
            self.fuel = max(80.0, self.fuel - (0.012 + throttle * 0.02) * dt)
            # Advance smoothly along the real ETS2 1.62 road polyline (never flies off-road!)
            if len(self._demo_path) > 2:
                step_m = (speed / 3.6) * dt
                while step_m > 0.0 and self._demo_seg < len(self._demo_path) - 1:
                    p0 = self._demo_path[self._demo_seg]
                    p1 = self._demo_path[self._demo_seg + 1]
                    seg_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                    if seg_len < 0.01:
                        self._demo_seg += 1
                        self._demo_s = 0.0
                        continue
                    rem = seg_len - self._demo_s
                    if step_m < rem:
                        self._demo_s += step_m
                        step_m = 0.0
                    else:
                        step_m -= rem
                        self._demo_seg += 1
                        self._demo_s = 0.0
                if self._demo_seg >= len(self._demo_path) - 1:
                    self._demo_seg = 0
                    self._demo_s = 0.0
                p0 = self._demo_path[self._demo_seg]
                p1 = self._demo_path[min(self._demo_seg + 1, len(self._demo_path) - 1)]
                seg_len = max(0.01, math.hypot(p1[0] - p0[0], p1[1] - p0[1]))
                frac = min(1.0, self._demo_s / seg_len)
                self.pos_x = p0[0] + (p1[0] - p0[0]) * frac
                self.pos_z = p0[1] + (p1[1] - p0[1]) * frac
                target_hdg = (math.degrees(math.atan2(-(p1[0] - p0[0]), -(p1[1] - p0[1])))) % 360.0
                hdg_diff = (target_hdg - self.heading + 540.0) % 360.0 - 180.0
                self.heading = (self.heading + hdg_diff * min(1.0, dt * 8.0)) % 360.0
            else:
                self.heading = (self.heading + steer * 18.0 * dt) % 360.0
                rad = math.radians(self.heading)
                self.pos_x -= math.sin(rad) * (speed / 3.6) * dt
                self.pos_z -= math.cos(rad) * (speed / 3.6) * dt
            cur_diff = (self.trl_heading - self.heading + 540.0) % 360.0 - 180.0
            cur_diff *= max(0.0, 1.0 - dt * 2.5)
            self.trl_heading = (self.heading + cur_diff) % 360.0

        trl_rad = math.radians(self.trl_heading)
        trl_x = self.pos_x + math.sin(trl_rad) * 8.5
        trl_z = self.pos_z + math.cos(trl_rad) * 8.5
        trl_angle = (self.trl_heading - self.heading + 540.0) % 360.0 - 180.0

        blink_phase = (int(self.t * 2.0) % 2) == 0
        bl_on = (self.blinker_l or self.hazard) and blink_phase
        br_on = (self.blinker_r or self.hazard) and blink_phase

        return {
            "type": "telemetry",
            "connected": True,
            "demo": True,
            "sdkActive": True,
            "paused": False,
            "game": "ETS2 DEMO",
            "gameVer": "demo",
            "dllVer": 12,
            "ts": int(time.time() * 1000),
            "gameTime": 814 + int(self.t / 15),
            "speed": round(speed, 1),
            "speedLimit": 80,
            "rpm": round(rpm, 0),
            "rpmMax": 2500,
            "gear": gear,
            "gearDash": gear,
            "fwdGears": 12,
            "revGears": 2,
            "throttle": round(throttle, 2),
            "brake": round(brake, 2),
            "clutch": 0.0,
            "steer": round(steer, 2),
            "fuel": round(self.fuel, 1),
            "fuelCap": 1000.0,
            "fuelRange": round(self.fuel * 3.1, 0),
            "fuelAvg": 31.4,
            "adblue": 94.0,
            "adblueCap": 120.0,
            "airPsi": round(122.0 + 3.0 * math.sin(self.t * 0.4), 1),
            "waterTemp": round(87.0 + 2.0 * math.sin(self.t * 0.15), 1),
            "oilTemp": 93.0,
            "oilPsi": round(48.0 + (rpm / 2500.0) * 26.0, 1),
            "batteryV": 27.8 if self.engine else 24.4,
            "brakeTemp": 68.0,
            "odometer": round(self.odometer, 0),
            "damage": 12.4,
            "wearEngine": 4.2,
            "wearTrans": 1.8,
            "wearCabin": 2.5,
            "wearChassis": 0.8,
            "wearWheels": 12.4,
            "trlDmgCargo": 0.4,
            "trlDmgChassis": 1.1,
            "trlDmgWheels": 6.3,
            "trlDmgBody": 0.6,
            "cargoDamage": 0.4,
            "electric": self.electric,
            "engine": self.engine,
            "parkBrake": self.park_brake,
            "motorBrake": self.motor_brake,
            "retarder": self.retarder,
            "retarderSteps": 5,
            "wipers": self.wipers,
            "blinkerL": bl_on,
            "blinkerR": br_on,
            "blinkerLAct": self.blinker_l or self.hazard,
            "blinkerRAct": self.blinker_r or self.hazard,
            "lightsPark": self.lights_mode >= 1,
            "lightsLow": self.lights_mode >= 2,
            "lightsHigh": self.lights_high,
            "beacon": self.beacon,
            "hazard": self.hazard,
            "lightsBrake": brake > 0.1,
            "lightsRev": lights_rev,
            "cruise": self.cruise,
            "cruiseSpeed": 86 if self.cruise else 0,
            "diffLock": self.diff_lock,
            "liftAxle": self.lift_axle,
            "trailerLiftAxle": False,
            "trailerAttached": self.trailer,
            "warnFuel": self.fuel < 150,
            "warnAir": False,
            "warnOil": False,
            "warnWater": False,
            "warnBattery": False,
            "warnAdblue": False,
            "truckBrand": "Scania",
            "truckName": "S 730 V8",
            "wheelCount": 6,
            "truckHook": [0.0, 1.0, 1.25],
            "truckWheels": [
                [-1.06, 0.54, -2.52, 0.54, round(-steer * 0.12, 3), 0.0, 0.16, 0, 0, 1],
                [1.06, 0.54, -2.52, 0.54, round(-steer * 0.12, 3), 0.0, 0.16, 0, 0, 1],
                [-1.02, 0.54, 0.65, 0.54, 0.0, 0.0, 0.16, 0, 1, 0],
                [1.02, 0.54, 0.65, 0.54, 0.0, 0.0, 0.16, 0, 1, 0],
                [-1.02, 0.54, 1.85, 0.54, 0.0, 1.0 if self.lift_axle else 0.0, 0.18, 1, 0, 0],
                [1.02, 0.54, 1.85, 0.54, 0.0, 1.0 if self.lift_axle else 0.0, 0.18, 1, 0, 0],
            ],
            "trlWheelCount": 6 if self.trailer else 0,
            "trlHook": [0.0, 1.0, -5.2],
            "trlWheels": [
                [-1.06, 0.49, 0.15, 0.49, 0.0, 0.0, 0.16, 0, 0, 0],
                [1.06, 0.49, 0.15, 0.49, 0.0, 0.0, 0.16, 0, 0, 0],
                [-1.06, 0.49, 1.08, 0.49, 0.0, 0.0, 0.16, 0, 0, 0],
                [1.06, 0.49, 1.08, 0.49, 0.0, 0.0, 0.16, 0, 0, 0],
                [-1.06, 0.49, 2.00, 0.49, 0.0, 0.0, 0.16, 1, 0, 0],
                [1.06, 0.49, 2.00, 0.49, 0.0, 0.0, 0.16, 1, 0, 0],
            ] if self.trailer else [],
            "onJob": True,
            "cargo": "Electronics",
            "cargoMass": 18.4,
            "citySrc": "Berlin",
            "cityDst": "Amsterdam",
            "citySrcId": "berlin",
            "cityDstId": "amsterdam",
            "compDstId": "",
            "routeDistKm": round(max(0.0, 248.6 - (self.odometer - 128432.0)), 1),
            "routeTimeMin": 184,
            "jobIncome": 24650,
            "plannedDistKm": 642,
            "restStopMin": 412,
            "deliveryTime": 0,
            "posX": round(self.pos_x, 1),
            "posY": 12.0,
            "posZ": round(self.pos_z, 1),
            "heading": round(self.heading, 1),
            "trlX": round(trl_x, 1),
            "trlZ": round(trl_z, 1),
            "trlHeading": round(self.trl_heading, 1),
            "trlAngle": round(trl_angle, 1),
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_lan_ips() -> list:
    ips = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip not in ips and not ip.startswith("127."):
            ips.insert(0, ip)
    except Exception:
        pass
    return ips or ["127.0.0.1"]


def _make_tile_transparent(raw_png: bytes) -> bytes:
    """Key out flat ETS2 #303030 tile background to smooth transparent RGBA."""
    try:
        img = Image.open(io.BytesIO(raw_png)).convert("RGBA")
        arr = np.array(img, dtype=np.int16)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        dist = np.maximum(np.maximum(np.abs(r - 48), np.abs(g - 48)), np.abs(b - 48))
        gray_spread = np.maximum(np.maximum(np.abs(r - g), np.abs(g - b)), np.abs(r - b))
        is_bg = (dist <= 6) & (gray_spread <= 4)
        out = arr.astype(np.uint8)
        out[is_bg, 3] = 0
        feather = (dist > 6) & (dist <= 14) & (gray_spread <= 5)
        out[feather, 3] = np.clip((dist[feather] - 6) * 31, 0, 255).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(out, mode="RGBA").save(buf, format="PNG", optimize=False)
        return buf.getvalue()
    except Exception:
        return raw_png


def _style_tile_actros(raw_png: bytes) -> bytes:
    """Restyle ETS2 tile to Mercedes Actros 5 dark cockpit theme (steel-blue roads, transparent bg)."""
    try:
        img = Image.open(io.BytesIO(raw_png)).convert("RGBA")
        arr = np.array(img, dtype=np.float32)
        r, g, b, a = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]

        dist_bg = np.maximum(np.maximum(np.abs(r - 48.0), np.abs(g - 48.0)), np.abs(b - 48.0))
        spread = np.maximum(np.maximum(np.abs(r - g), np.abs(g - b)), np.abs(r - b))
        is_bg = (dist_bg <= 6.0) & (spread <= 4.0)

        out_a = a.copy()
        out_a[is_bg] = 0.0
        feather = (dist_bg > 6.0) & (dist_bg <= 14.0) & (spread <= 5.0)
        out_a[feather] = np.clip((dist_bg[feather] - 6.0) * 31.0, 0.0, 255.0)

        warmth = np.minimum(r, g) - b
        is_road = (warmth > 8.0) & (r > b + 6.0) & (g > b + 4.0) & (~is_bg) & (r >= 52.0)

        out_r, out_g, out_b = r.copy(), g.copy(), b.copy()
        lum = np.clip((0.6 * r + 0.4 * g - 48.0) / 185.0, 0.0, 1.0)
        road_r = 56.0 + lum * 72.0
        road_g = 96.0 + lum * 90.0
        road_b = 136.0 + lum * 102.0
        blend = np.clip((warmth - 8.0) / 28.0, 0.0, 1.0)
        out_r[is_road] = r[is_road] * (1.0 - blend[is_road]) + road_r[is_road] * blend[is_road]
        out_g[is_road] = g[is_road] * (1.0 - blend[is_road]) + road_g[is_road] * blend[is_road]
        out_b[is_road] = b[is_road] * (1.0 - blend[is_road]) + road_b[is_road] * blend[is_road]

        is_neutral = (spread <= 14.0) & (~is_bg) & (r > 130.0)
        out_r[is_neutral] = np.clip(r[is_neutral] * 0.90, 0, 255)
        out_g[is_neutral] = np.clip(g[is_neutral] * 0.94, 0, 255)
        out_b[is_neutral] = np.clip(b[is_neutral] * 1.00, 0, 255)

        road_mask = np.where(is_road & (lum > 0.25), np.clip(lum * 255.0, 0, 255), 0.0).astype(np.uint8)
        mask_img = Image.fromarray(road_mask, mode="L")
        casing_img = mask_img.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(radius=1.1))
        casing = np.array(casing_img, dtype=np.float32) * 0.62

        fg = np.stack([
            np.clip(out_r, 0, 255),
            np.clip(out_g, 0, 255),
            np.clip(out_b, 0, 255),
            np.clip(out_a, 0, 255),
        ], axis=-1).astype(np.uint8)
        fg_img = Image.fromarray(fg, mode="RGBA")

        glow = np.zeros_like(fg)
        glow[:, :, 0] = 36
        glow[:, :, 1] = 74
        glow[:, :, 2] = 114
        glow[:, :, 3] = np.clip(casing, 0, 175).astype(np.uint8)
        glow_img = Image.fromarray(glow, mode="RGBA")

        comp = Image.alpha_composite(glow_img, fg_img)
        buf = io.BytesIO()
        comp.save(buf, format="PNG", optimize=False)
        return buf.getvalue()
    except Exception:
        return raw_png


def _fetch_ets2_tile(z: int, x: int, y: int) -> bytes:
    """Return exact native ETS2 1.62 Actros-styled transparent tile PNG (cached on disk)."""
    v162_path = TILE_V162_DIR / str(z) / str(x) / f"{y}.png"
    if v162_path.exists():
        return v162_path.read_bytes()
    if TILE_RENDERER.ready:
        png = TILE_RENDERER.render_tile_png(z, x, y)
        v162_path.parent.mkdir(parents=True, exist_ok=True)
        v162_path.write_bytes(png)
        return png
    return BLANK_TILE_PNG


def _grab_jpeg(mode: str) -> bytes:
    """Capture screen region as compact JPEG bytes (runs in worker thread)."""
    try:
        img = ImageGrab.grab()
        w, h = img.size
        if mode == "map":
            # Bottom-right ETS2 Route Advisor minimap (exact road-following red GPS route!)
            box = (int(w * 0.72), int(h * 0.635), int(w * 0.992), int(h * 0.945))
            img = img.crop(box).resize((520, 340), Image.Resampling.BILINEAR)
            qual = 78
        elif mode == "split3":
            # 3-panel side-by-side: LEFT MIRROR | REAR/BACK VIEW | RIGHT MIRROR (aspect-preserved!)
            lm_raw = img.crop((int(w * 0.004), int(h * 0.04), int(w * 0.185), int(h * 0.64)))
            rm_raw = img.crop((int(w * 0.815), int(h * 0.04), int(w * 0.996), int(h * 0.64)))
            left_m = ImageOps.pad(lm_raw, (250, 380), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            center_r = ImageOps.pad(
                img.crop((int(w * 0.22), int(h * 0.16), int(w * 0.78), int(h * 0.92))),
                (456, 380), method=Image.Resampling.BILINEAR, color=(6, 10, 18)
            )
            right_m = ImageOps.pad(rm_raw, (250, 380), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            canvas = Image.new("RGB", (960, 380), (6, 10, 18))
            canvas.paste(left_m, (0, 0))
            canvas.paste(center_r, (252, 0))
            canvas.paste(right_m, (710, 0))
            dr = ImageDraw.Draw(canvas)
            dr.line([(251, 0), (251, 380)], fill=(56, 189, 248), width=2)
            dr.line([(709, 0), (709, 380)], fill=(56, 189, 248), width=2)
            img = canvas
            qual = 72
        elif mode == "mirrors":
            # Full side-by-side F2 virtual mirrors (left vehicle mirror on LEFT, right vehicle mirror on RIGHT)
            lm_raw = img.crop((int(w * 0.004), int(h * 0.015), int(w * 0.178), int(h * 0.52)))
            rm_raw = img.crop((int(w * 0.822), int(h * 0.015), int(w * 0.996), int(h * 0.52)))
            left_m = ImageOps.pad(lm_raw, (478, 440), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            right_m = ImageOps.pad(rm_raw, (478, 440), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            canvas = Image.new("RGB", (960, 440), (6, 10, 18))
            canvas.paste(left_m, (0, 0))
            canvas.paste(right_m, (482, 0))
            img = canvas
            qual = 78
        elif mode == "mirrors_mid":
            # Tight mid-height crop strictly for vanilla ETS2 F2 virtual mirror placement
            lm_raw = img.crop((int(w * 0.004), int(h * 0.14), int(w * 0.175), int(h * 0.72)))
            rm_raw = img.crop((int(w * 0.825), int(h * 0.14), int(w * 0.996), int(h * 0.72)))
            left_m = ImageOps.pad(lm_raw, (478, 440), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            right_m = ImageOps.pad(rm_raw, (478, 440), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            canvas = Image.new("RGB", (960, 440), (6, 10, 18))
            canvas.paste(left_m, (0, 0))
            canvas.paste(right_m, (482, 0))
            img = canvas
            qual = 76
        elif mode == "cabmirrors":
            # Physical cab mirrors calibrated to user's Scania & Kenworth 1366x768 screenshots
            lm_raw = img.crop((0, int(h * 0.05), int(w * 0.185), int(h * 0.82)))
            rm_raw = img.crop((int(w * 0.72), int(h * 0.16), int(w * 0.996), int(h * 0.74)))
            left_m = ImageOps.pad(lm_raw, (478, 440), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            right_m = ImageOps.pad(rm_raw, (478, 440), method=Image.Resampling.BILINEAR, color=(6, 10, 18))
            canvas = Image.new("RGB", (960, 440), (6, 10, 18))
            canvas.paste(left_m, (0, 0))
            canvas.paste(right_m, (482, 0))
            img = canvas
            qual = 76
        elif mode == "wide":
            box = (int(w * 0.05), int(h * 0.25), int(w * 0.95), int(h * 0.92))
            img = img.crop(box).resize((640, 340), Image.Resampling.BILINEAR)
            qual = 60
        else:
            img = img.resize((640, 360), Image.Resampling.BILINEAR)
            qual = 58
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=qual, optimize=False)
        return buf.getvalue()
    except Exception as exc:
        log.debug("Screen grab failed (%s): %s", mode, exc)
        fallback = Image.new("RGB", (640, 360), (10, 14, 22))
        dr = ImageDraw.Draw(fallback)
        dr.rectangle((14, 14, 626, 346), outline=(56, 189, 248), width=2)
        dr.text((195, 165), "LIVE CAPTURE UNAVAILABLE", fill=(226, 232, 240))
        dr.text((165, 190), "Switch to TOP RADAR or borderless mode", fill=(148, 163, 184))
        buf = io.BytesIO()
        fallback.save(buf, format="JPEG", quality=60)
        return buf.getvalue()


class CockpitServer:
    def __init__(self) -> None:
        self.reader = SCSMemoryReader()
        self.demo = DemoSimulator()
        self.demo_mode = False
        self.clients: Set[web.WebSocketResponse] = set()
        self.held_keys: Dict[web.WebSocketResponse, Set[str]] = {}
        self.last_ets2_active = False
        self.trail: deque = deque(maxlen=450)
        self._last_trail_pos: Optional[tuple] = None
        self._cap_exec = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cap")
        # Live ETS2 M-map pin watcher (save-file waypoints + auto quicksave sync)
        self.ets2_pin_wps: list = []
        self.ets2_pin_mtime: float = 0.0
        self.ets2_pin_source: str = ""
        self._last_pin_check: float = 0.0
        self._pin_reading: bool = False
        self._last_quicksave_ts: float = 0.0
        self._last_free_dist_km: float = 0.0
        self._pending_sync_at: float = 0.0
        self._manual_sync_req: bool = False
        self._was_paused: bool = False
        # Cached Windows SMTC Now-Playing metadata (polled on-demand only!)
        self._media_cache: dict = {"ok": True, "active": False, "status": "Closed", "coverKey": "", "history": [], "volume": -1, "muted": False}
        self._media_ts: float = 0.0
        self._media_reading: bool = False
        self._cover_bytes: bytes = b""
        self._cover_ct: str = "image/jpeg"
        self._cover_key: str = ""
        self._cover_track_sig: str = ""
        self._cover_store: Dict[str, tuple] = {}  # coverKey -> (bytes, ct)
        self._media_history: deque = deque(maxlen=6)
        self._cover_miss_sigs: Set[str] = set()
        self._volume_level: int = -1
        self._volume_muted: bool = False
        self._volume_ts: float = 0.0

    def config_payload(self) -> dict:
        return {
            "type": "config",
            "host": socket.gethostname(),
            "ips": get_lan_ips(),
            "port": PORT,
            "demo": self.demo_mode,
            "actions": {
                k: {"label": v[2], "key": v[3]} for k, v in ACTION_KEYS.items()
            },
        }

    async def broadcast(self, payload: dict) -> None:
        if not self.clients:
            return
        msg = json.dumps(payload, separators=(",", ":"))
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_str(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._cleanup_client(ws)

    def _cleanup_client(self, ws: web.WebSocketResponse) -> None:
        held = self.held_keys.pop(ws, set())
        for action in held:
            if action in ACTION_KEYS:
                scan, ext, _, _ = ACTION_KEYS[action]
                send_scancode(scan, ext, True)
        self.clients.discard(ws)

    async def _poll_ets2_pin(self, payload: dict) -> None:
        now = time.monotonic()
        if self.demo_mode:
            return

        on_job = bool(payload.get("onJob"))
        dist_km = float(payload.get("routeDistKm") or 0.0)
        active = bool(payload.get("sdkActive")) and not bool(payload.get("paused"))

        # Clear cached pin if user deleted their ETS2 pin
        if not on_job and dist_km <= 0.1 and active:
            if self.ets2_pin_wps:
                self.ets2_pin_wps = []
                log.info("ETS2 map pin cleared")
            self._last_free_dist_km = 0.0
            self._pending_sync_at = 0.0
            return

        # Detect returning from pause/M-map OR new/changed free-roam pin dropped on PC
        unpaused = self._was_paused and active
        self._was_paused = not active
        if not on_job and dist_km > 0.2 and active:
            dist_changed = abs(dist_km - self._last_free_dist_km) >= 0.8
            missing_pin = len(self.ets2_pin_wps) == 0
            if (unpaused or dist_changed or missing_pin) and (now - self._last_quicksave_ts > 8.0):
                if self._pending_sync_at == 0.0:
                    self._pending_sync_at = now + 0.45
            self._last_free_dist_km = dist_km

        # Trigger single clean ScrollLock quicksave when requested or pin changed while driving
        want_save = self._manual_sync_req or (self._pending_sync_at > 0.0 and now >= self._pending_sync_at)
        if want_save and active and (now - self._last_quicksave_ts > 3.0 if self._manual_sync_req else now - self._last_quicksave_ts > 8.0):
            self._manual_sync_req = False
            self._pending_sync_at = 0.0
            self._last_quicksave_ts = now
            scan, ext, _, _ = ACTION_KEYS["quicksave"]
            log.info("SYNC PIN: sending Quicksave (ScrollLock) for routeDist=%.1fkm", dist_km)
            send_scancode(scan, ext, False)
            await asyncio.sleep(0.06)
            send_scancode(scan, ext, True)

        # Poll newest game.sii mtime every 0.5s (lightweight stat check)
        if not self._pin_reading and (now - self._last_pin_check >= 0.5):
            self._last_pin_check = now
            best = ets2_pin_reader.find_newest_save()
            if best is not None:
                try:
                    mt = os.stat(best).st_mtime
                except OSError:
                    mt = 0.0
                if mt > self.ets2_pin_mtime:
                    self._pin_reading = True
                    loop = asyncio.get_running_loop()
                    try:
                        res = await loop.run_in_executor(self._cap_exec, ets2_pin_reader.read_ets2_pin, best)
                        if res.get("ok"):
                            self.ets2_pin_mtime = float(res.get("mtime") or mt)
                            self.ets2_pin_source = str(res.get("source") or "")
                            self.ets2_pin_wps = list(res.get("waypoints") or [])
                            log.info(
                                "ETS2 pin read from %s: %d waypoint(s) -> %s",
                                self.ets2_pin_source,
                                len(self.ets2_pin_wps),
                                self.ets2_pin_wps,
                            )
                    finally:
                        self._pin_reading = False

    async def telemetry_loop(self) -> None:
        interval = 1.0 / SEND_HZ
        last_t = time.monotonic()
        while True:
            now = time.monotonic()
            dt = max(0.005, min(0.2, now - last_t))
            last_t = now

            if self.clients:
                if self.demo_mode:
                    payload = self.demo.step(dt)
                else:
                    data = self.reader.read()
                    if data is None:
                        self.last_ets2_active = False
                        payload = {
                            "type": "telemetry",
                            "connected": False,
                            "demo": False,
                            "sdkActive": False,
                            "paused": False,
                            "game": "ETS2",
                            "status": "Waiting for ETS2...",
                        }
                    else:
                        self.last_ets2_active = bool(data.get("sdkActive"))
                        payload = data

                if payload.get("sdkActive") and "posX" in payload:
                    px, pz = float(payload["posX"]), float(payload["posZ"])
                    if self._last_trail_pos is None:
                        self.trail.append([round(px, 1), round(pz, 1)])
                        self._last_trail_pos = (px, pz)
                    else:
                        dx = px - self._last_trail_pos[0]
                        dz = pz - self._last_trail_pos[1]
                        dist = math.hypot(dx, dz)
                        if dist > 600.0:
                            # Fast travel / teleport / reset
                            self.trail.clear()
                            self.trail.append([round(px, 1), round(pz, 1)])
                            self._last_trail_pos = (px, pz)
                        elif dist >= 4.0:
                            self.trail.append([round(px, 1), round(pz, 1)])
                            self._last_trail_pos = (px, pz)

                await self._poll_ets2_pin(payload)
                if (not self.demo_mode) and (not payload.get("onJob")) and float(payload.get("routeDistKm") or 0.0) > 0.1 and self.ets2_pin_wps:
                    payload["pinWps"] = self.ets2_pin_wps
                    payload["pinSrc"] = self.ets2_pin_source

                await self.broadcast(payload)

            elapsed = time.monotonic() - now
            await asyncio.sleep(max(0.005, interval - elapsed))

    async def handle_index(self, request: web.Request) -> web.Response:
        if DASHBOARD_HTML.exists():
            return web.FileResponse(DASHBOARD_HTML)
        return web.Response(text="ETS2 Cockpit Server Running", content_type="text/plain")

    async def handle_status(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "ets2-cockpit",
                "ips": get_lan_ips(),
                "port": PORT,
                "clients": len(self.clients),
                "demo": self.demo_mode,
                "ets2Active": self.last_ets2_active,
                "trailPoints": len(self.trail),
            },
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def handle_trail(self, request: web.Request) -> web.Response:
        return web.json_response(
            {"points": list(self.trail)},
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def handle_clear_trail(self, request: web.Request) -> web.Response:
        self.trail.clear()
        self._last_trail_pos = None
        return web.json_response(
            {"ok": True},
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def handle_mapinfo(self, request: web.Request) -> web.Response:
        return web.json_response(
            TILE_MAP_INFO,
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def handle_cities(self, request: web.Request) -> web.Response:
        return web.json_response(
            CITY_COORDS,
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def handle_route(self, request: web.Request) -> web.Response:
        try:
            sx = float(request.query.get("x", "0"))
            sz = float(request.query.get("z", "0"))
        except Exception:
            return web.json_response({"ok": False, "points": [], "error": "Bad coords"}, status=400, headers={"Access-Control-Allow-Origin": "*"})
        if abs(sx) < 1.0 and abs(sz) < 1.0:
            return web.json_response(
                {"ok": False, "points": [], "error": "Waiting for truck spawn position"},
                headers={"Access-Control-Allow-Origin": "*"},
            )
        city_id = request.query.get("city", "")
        city_name = request.query.get("cityName", "")
        comp_id = request.query.get("comp", "")
        loop = asyncio.get_running_loop()
        res = await loop.run_in_executor(self._cap_exec, ROUTER.route, sx, sz, city_id, city_name, comp_id)
        log.info(
            "ROUTE (%.0f,%.0f) -> %s/%s (%s): ok=%s pts=%d %sms",
            sx, sz, city_id or city_name, comp_id or "-",
            "demo" if self.demo_mode else "live",
            res.get("ok"), len(res.get("points", [])), res.get("ms", "-"),
        )
        return web.json_response(res, headers={"Access-Control-Allow-Origin": "*"})

    async def handle_route_xy(self, request: web.Request) -> web.Response:
        try:
            sx = float(request.query.get("x", "0"))
            sz = float(request.query.get("z", "0"))
            dx = float(request.query.get("dx", "0"))
            dz = float(request.query.get("dz", "0"))
        except Exception:
            return web.json_response({"ok": False, "points": [], "error": "Bad coords"}, status=400, headers={"Access-Control-Allow-Origin": "*"})
        if abs(sx) < 1.0 and abs(sz) < 1.0:
            return web.json_response(
                {"ok": False, "points": [], "error": "Waiting for truck spawn position"},
                headers={"Access-Control-Allow-Origin": "*"},
            )
        label = request.query.get("label", "Map Pin").strip() or "Map Pin"
        loop = asyncio.get_running_loop()
        res = await loop.run_in_executor(self._cap_exec, ROUTER.route_xy, sx, sz, dx, dz, label)
        log.info(
            "ROUTE_XY (%.0f,%.0f) -> (%.0f,%.0f) [%s]: ok=%s pts=%d %.1fkm %sms",
            sx, sz, dx, dz, label,
            res.get("ok"), len(res.get("points", [])), res.get("distKm", 0.0), res.get("ms", "-"),
        )
        return web.json_response(res, headers={"Access-Control-Allow-Origin": "*"})

    async def handle_sync_pin(self, request: web.Request) -> web.Response:
        self._manual_sync_req = True
        self._last_pin_check = 0.0
        return web.json_response(
            {"ok": True, "waypoints": self.ets2_pin_wps, "source": self.ets2_pin_source},
            headers={"Access-Control-Allow-Origin": "*"},
        )

    def _fetch_itunes_cover(self, title: str, artist: str) -> tuple:
        """Fallback album art lookup via iTunes Search API when SMTC thumbnail is empty."""
        q = f"{title} {artist}".strip()
        if not q:
            return b"", ""
        try:
            url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
                {"term": q, "entity": "song", "limit": "1"}
            )
            req = urllib.request.Request(url, headers={"User-Agent": "ETS2Cockpit/1.1"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            items = data.get("results") or []
            if not items:
                return b"", ""
            art_url = str(items[0].get("artworkUrl100") or "")
            if not art_url:
                return b"", ""
            art_url = art_url.replace("100x100bb", "600x600bb")
            req2 = urllib.request.Request(art_url, headers={"User-Agent": "ETS2Cockpit/1.1"})
            with urllib.request.urlopen(req2, timeout=3.5) as r2:
                ct = r2.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
                raw = r2.read()
                if len(raw) > 200:
                    return raw, ct
        except Exception as exc:
            log.debug("Fallback cover lookup failed for %r: %s", q, exc)
        return b"", ""

    def _remember_cover(self, key: str, raw: bytes, ct: str) -> None:
        self._cover_bytes = raw
        self._cover_ct = ct or "image/jpeg"
        self._cover_key = key
        self._cover_store[key] = (raw, self._cover_ct)
        if len(self._cover_store) > 12:
            oldest = next(iter(self._cover_store))
            self._cover_store.pop(oldest, None)

    def _record_history(self, sig: str, title: str, artist: str, cover_key: str) -> None:
        if not title:
            return
        # Remove any existing entry for same track so order stays fresh
        filtered = [h for h in self._media_history if h.get("sig") != sig]
        filtered.insert(0, {"sig": sig, "title": title, "artist": artist, "coverKey": cover_key})
        self._media_history.clear()
        for item in filtered[:6]:
            self._media_history.append(item)

    def _update_cover_from_media(self, res: dict) -> None:
        if not res.get("active"):
            self._cover_bytes = b""
            self._cover_key = ""
            self._cover_track_sig = ""
            res["coverKey"] = ""
            res["history"] = [
                {"title": h["title"], "artist": h["artist"], "coverKey": h["coverKey"]}
                for h in list(self._media_history)[:2]
            ]
            return

        title = str(res.get("title", "") or "").strip()
        artist = str(res.get("artist", "") or "").strip()
        sig = f"{title}|{artist}"
        thumb = str(res.pop("thumb", "") or "")
        cover_key = ""

        if thumb.startswith("data:") and ";base64," in thumb:
            try:
                head, b64 = thumb.split(";base64,", 1)
                ct = head[5:] or "image/jpeg"
                raw = base64.b64decode(b64)
                if len(raw) > 100:
                    cover_key = hashlib.sha1(raw[:4096] + sig.encode("utf-8", errors="ignore")).hexdigest()[:12]
                    self._remember_cover(cover_key, raw, ct)
                    self._cover_track_sig = sig
            except Exception as exc:
                log.debug("SMTC cover decode failed: %s", exc)

        if not cover_key and sig and sig == self._cover_track_sig and self._cover_bytes:
            cover_key = self._cover_key

        if not cover_key and sig and sig not in self._cover_miss_sigs and title:
            raw, ct = self._fetch_itunes_cover(title, artist)
            if raw:
                cover_key = hashlib.sha1(raw[:4096] + sig.encode("utf-8", errors="ignore")).hexdigest()[:12]
                self._remember_cover(cover_key, raw, ct or "image/jpeg")
                self._cover_track_sig = sig
                log.info("Cover art fetched via fallback for %r (%d bytes)", sig, len(raw))
            else:
                self._cover_miss_sigs.add(sig)
                if len(self._cover_miss_sigs) > 64:
                    self._cover_miss_sigs.clear()

        if not cover_key and sig != self._cover_track_sig:
            self._cover_bytes = b""
            self._cover_key = ""
            self._cover_track_sig = sig

        res["coverKey"] = cover_key
        if title:
            self._record_history(sig, title, artist, cover_key)
        res["history"] = [
            {"title": h["title"], "artist": h["artist"], "coverKey": h["coverKey"]}
            for h in self._media_history
            if h.get("sig") != sig
        ][:2]

    async def handle_media_cover(self, request: web.Request) -> web.Response:
        k = request.query.get("k", "").strip()
        if k and k in self._cover_store:
            raw, ct = self._cover_store[k]
            return web.Response(
                body=raw,
                content_type=ct,
                headers={"Cache-Control": "public, max-age=3600", "Access-Control-Allow-Origin": "*"},
            )
        if not self._cover_bytes:
            return web.Response(status=404, text="No cover", headers={"Access-Control-Allow-Origin": "*"})
        return web.Response(
            body=self._cover_bytes,
            content_type=self._cover_ct or "image/jpeg",
            headers={
                "Cache-Control": "public, max-age=3600",
                "Access-Control-Allow-Origin": "*",
            },
        )

    async def handle_media_get(self, request: web.Request) -> web.Response:
        force = request.query.get("force", "0") == "1"
        now = time.monotonic()
        if (force or (now - self._media_ts >= 1.8)) and not self._media_reading:
            self._media_reading = True
            loop = asyncio.get_running_loop()
            try:
                res = await loop.run_in_executor(self._cap_exec, _read_media_smtc)
                if isinstance(res, dict):
                    await loop.run_in_executor(self._cap_exec, self._update_cover_from_media, res)
                    if force or (now - self._volume_ts >= 4.0) or self._volume_level < 0:
                        vres = await loop.run_in_executor(self._cap_exec, _run_volume_ps, "get", -1)
                        if vres.get("ok"):
                            self._volume_level = int(vres.get("volume", -1))
                            self._volume_muted = bool(vres.get("muted", False))
                            self._volume_ts = time.monotonic()
                    res["volume"] = self._volume_level
                    res["muted"] = self._volume_muted
                    self._media_cache = res
                    self._media_ts = time.monotonic()
            finally:
                self._media_reading = False
        return web.json_response(
            self._media_cache,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store",
            },
        )

    async def handle_media_volume(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        loop = asyncio.get_running_loop()
        if body.get("action") == "mute":
            vres = await loop.run_in_executor(self._cap_exec, _run_volume_ps, "mute", -1)
        else:
            lvl = max(0, min(100, int(body.get("level", 50))))
            vres = await loop.run_in_executor(self._cap_exec, _run_volume_ps, "set", lvl)
        if vres.get("ok"):
            self._volume_level = int(vres.get("volume", self._volume_level))
            self._volume_muted = bool(vres.get("muted", self._volume_muted))
            self._volume_ts = time.monotonic()
            self._media_cache["volume"] = self._volume_level
            self._media_cache["muted"] = self._volume_muted
        return web.json_response(vres, headers={"Access-Control-Allow-Origin": "*"})

    async def handle_media_action(self, request: web.Request) -> web.Response:
        action = request.match_info.get("action", "").lower().strip()
        if action not in MEDIA_VKS:
            return web.json_response(
                {"ok": False, "error": f"Unknown media action: {action}"},
                status=400,
                headers={"Access-Control-Allow-Origin": "*"},
            )
        vk, label = MEDIA_VKS[action]
        ok = send_vk(vk, extended=True)
        self._media_ts = 0.0  # force quick refresh on next poll
        log.info("MEDIA %-14s (VK 0x%02X) ok=%s", label, vk, ok)
        return web.json_response(
            {"ok": ok, "action": action, "label": label},
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def handle_actros_bg(self, request: web.Request) -> web.Response:
        if ACTROS_BG_PNG.exists():
            return web.FileResponse(
                ACTROS_BG_PNG,
                headers={
                    "Cache-Control": "public, max-age=604800",
                    "Access-Control-Allow-Origin": "*",
                },
            )
        return web.Response(status=404, text="Not found")

    async def handle_static_asset(self, request: web.Request) -> web.Response:
        name = request.match_info.get("name", "")
        if name not in ("three.min.js", "dmg3d.js"):
            return web.Response(status=404, text="Not found")
        fp = APP_DIR / name
        if fp.exists():
            return web.FileResponse(
                fp,
                headers={
                    "Content-Type": "application/javascript; charset=utf-8",
                    "Cache-Control": "public, max-age=86400",
                    "Access-Control-Allow-Origin": "*",
                },
            )
        return web.Response(status=404, text="Not found")

    async def handle_tile(self, request: web.Request) -> web.Response:
        try:
            z = int(request.match_info["z"])
            x = int(request.match_info["x"])
            y = int(request.match_info["y"])
        except Exception:
            return web.Response(status=400, text="Bad tile coords")
        if z < 0 or z > 8 or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
            return web.Response(
                body=BLANK_TILE_PNG,
                content_type="image/png",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(self._cap_exec, _fetch_ets2_tile, z, x, y)
        return web.Response(
            body=data,
            content_type="image/png",
            headers={
                "Cache-Control": "public, max-age=604800",
                "Access-Control-Allow-Origin": "*",
            },
        )

    async def _mjpeg_stream(self, request: web.Request, mode: str, fps: float) -> web.StreamResponse:
        resp = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "multipart/x-mixed-replace; boundary=frame",
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Access-Control-Allow-Origin": "*",
            },
        )
        await resp.prepare(request)
        loop = asyncio.get_running_loop()
        interval = 1.0 / max(1.0, fps)
        try:
            while True:
                t0 = time.monotonic()
                jpeg = await loop.run_in_executor(self._cap_exec, _grab_jpeg, mode)
                header = (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpeg)).encode("ascii")
                    + b"\r\n\r\n"
                )
                await resp.write(header + jpeg + b"\r\n")
                elapsed = time.monotonic() - t0
                await asyncio.sleep(max(0.02, interval - elapsed))
        except (ConnectionResetError, asyncio.CancelledError, BrokenPipeError, RuntimeError):
            pass
        except Exception:
            pass
        return resp

    async def handle_stream_rear(self, request: web.Request) -> web.StreamResponse:
        mode = request.query.get("mode", "mirrors")
        if mode not in ("split3", "mirrors", "mirrors_mid", "cabmirrors", "full", "wide"):
            mode = "mirrors"
        return await self._mjpeg_stream(request, mode, fps=10.0)

    async def handle_stream_map(self, request: web.Request) -> web.StreamResponse:
        return await self._mjpeg_stream(request, "map", fps=6.0)

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30.0)
        await ws.prepare(request)
        self.clients.add(ws)
        self.held_keys[ws] = set()
        peer = request.remote
        log.info("Phone connected: %s (total clients: %d)", peer, len(self.clients))

        await ws.send_str(json.dumps(self.config_payload()))

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue

                cmd = data.get("cmd")
                action = data.get("action", "")

                if cmd == "ping":
                    await ws.send_str(
                        json.dumps({"type": "pong", "t": data.get("t", 0)})
                    )
                elif cmd == "demo":
                    self.demo_mode = bool(data.get("enabled", False))
                    self.trail.clear()
                    self._last_trail_pos = None
                    log.info("Demo mode: %s", "ON" if self.demo_mode else "OFF")
                    await self.broadcast(self.config_payload())
                elif cmd == "demo_rev":
                    self.demo.handle_action("demo_rev")
                elif cmd == "clear_trail":
                    self.trail.clear()
                    self._last_trail_pos = None
                elif cmd == "sync_pin":
                    self._manual_sync_req = True
                    self._last_pin_check = 0.0
                    log.info("Phone requested manual ETS2 pin sync")
                elif cmd == "media" and action in MEDIA_VKS:
                    vk, label = MEDIA_VKS[action]
                    ok = send_vk(vk, extended=True)
                    self._media_ts = 0.0
                    log.info("MEDIA %-14s (VK 0x%02X) ok=%s", label, vk, ok)
                    await ws.send_str(
                        json.dumps({"type": "ack", "action": action, "cmd": "media", "ok": ok})
                    )
                elif cmd == "tap" and action in ACTION_KEYS:
                    if self.demo_mode:
                        self.demo.handle_action(action)
                    else:
                        scan, ext, label, key = ACTION_KEYS[action]
                        log.info("TAP  %-14s (%s)", label, key)
                        send_scancode(scan, ext, False)
                        await asyncio.sleep(0.05)
                        send_scancode(scan, ext, True)
                    await ws.send_str(
                        json.dumps({"type": "ack", "action": action, "cmd": "tap"})
                    )
                elif cmd == "down" and action in ACTION_KEYS:
                    if self.demo_mode:
                        self.demo.handle_action(action)
                    elif action not in self.held_keys[ws]:
                        scan, ext, label, key = ACTION_KEYS[action]
                        self.held_keys[ws].add(action)
                        log.info("DOWN %-14s (%s)", label, key)
                        send_scancode(scan, ext, False)
                elif cmd == "up" and action in ACTION_KEYS:
                    if not self.demo_mode and action in self.held_keys[ws]:
                        scan, ext, label, key = ACTION_KEYS[action]
                        self.held_keys[ws].discard(action)
                        log.info("UP   %-14s (%s)", label, key)
                        send_scancode(scan, ext, True)
        finally:
            self._cleanup_client(ws)
            log.info("Phone disconnected: %s (total clients: %d)", peer, len(self.clients))

        return ws


async def on_startup(app: web.Application) -> None:
    srv: CockpitServer = app["srv"]
    app["telemetry_task"] = asyncio.create_task(srv.telemetry_loop())


async def on_cleanup(app: web.Application) -> None:
    task = app.get("telemetry_task")
    if task:
        task.cancel()
    srv: CockpitServer = app["srv"]
    srv.reader.close()
    srv._cap_exec.shutdown(wait=False)


def create_app() -> web.Application:
    srv = CockpitServer()
    app = web.Application()
    app["srv"] = srv
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", srv.handle_index)
    app.router.add_get("/api/status", srv.handle_status)
    app.router.add_get("/api/trail", srv.handle_trail)
    app.router.add_post("/api/trail/clear", srv.handle_clear_trail)
    app.router.add_get("/api/mapinfo", srv.handle_mapinfo)
    app.router.add_get("/api/cities", srv.handle_cities)
    app.router.add_get("/api/route", srv.handle_route)
    app.router.add_get("/api/route_xy", srv.handle_route_xy)
    app.router.add_post("/api/sync_pin", srv.handle_sync_pin)
    app.router.add_get("/api/media", srv.handle_media_get)
    app.router.add_get("/api/media/cover", srv.handle_media_cover)
    app.router.add_post("/api/media/volume", srv.handle_media_volume)
    app.router.add_post("/api/media/{action}", srv.handle_media_action)
    app.router.add_get("/api/actros_bg.png", srv.handle_actros_bg)
    app.router.add_get("/{name:three\\.min\\.js|dmg3d\\.js}", srv.handle_static_asset)
    app.router.add_get("/api/tile/{z}/{x}/{y}.png", srv.handle_tile)
    app.router.add_get("/stream/rear", srv.handle_stream_rear)
    app.router.add_get("/stream/map", srv.handle_stream_map)
    app.router.add_get("/ws", srv.handle_ws)
    return app


def main() -> None:
    ips = get_lan_ips()
    if sys.stdout is not None:
        print("=" * 60)
        print("  ETS2 COCKPIT DASHBOARD SERVER")
        print("=" * 60)
        for ip in ips:
            print(f"  Wi-Fi URL : http://{ip}:{PORT}")
            print(f"  Wi-Fi WS  : ws://{ip}:{PORT}/ws")
        print(f"  USB WS    : ws://127.0.0.1:{PORT}/ws  (via adb reverse)")
        print("-" * 60)
        print("  Keep this window open while playing ETS2.")
        print("  Press Ctrl+C to stop.")
        print("=" * 60)
    log.info("Starting ETS2 Cockpit Server on %s:%d (LAN: %s)", HOST, PORT, ", ".join(ips))
    if "--demo" in sys.argv:
        app = create_app()
        app["srv"].demo_mode = True
    else:
        app = create_app()
    web.run_app(app, host=HOST, port=PORT, print=None)


if __name__ == "__main__":
    main()
