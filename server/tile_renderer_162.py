"""
Native ETS2 1.62 Vector-to-Tile Renderer (Mercedes Actros 5 Dark Theme)
Renders exact 512x512 transparent RGBA map tiles directly from the user's
installed ETS2 1.62.4.2 data (ets2_router.pkl + europe-pois.json + europe-cities.json).
Guarantees sub-pixel alignment with live telemetry truck position, trail, and A* routes.
Includes collision-aware de-overlapping for shields, POIs, and city labels.
"""

import io
import json
import math
import re
import threading
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFont

MAP_X1 = -94621.8047
MAP_X2 = 79370.13
MAP_Y1 = -80209.1641
MAP_Y2 = 93782.77
TILE_SIZE = 512
CELL = 2000.0  # spatial grid cell size (meters)

_BASE_DIR = Path(__file__).resolve().parent.parent
_PARSED_DIR = _BASE_DIR / "downloads" / "ets2_parsed"


def _load_font(size: int, bold: bool = True):
    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
    ]
    for c in candidates:
        try:
            return ImageFont.truetype(c, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _parse_shield_label(icon: str) -> Tuple[str, str]:
    """Convert ETS2 road icon token (e.g. 'd_e55', 'f_a6', 'd_a10') to (label, kind)."""
    tok = (icon or "").strip().lower()
    if not tok:
        return "", ""
    # Strip country prefix like d_, f_, nl_, pl_, uk_, it_, s_, n_, etc.
    m = re.match(r"^[a-z]{1,4}_([a-z]{0,2}\d+[a-z]?)$", tok)
    raw = m.group(1) if m else tok
    if raw.startswith("e") and raw[1:].isdigit():
        return raw.upper(), "e"
    if raw.startswith("a") and raw[1:].isdigit():
        return raw.upper(), "a"
    if raw.isdigit():
        return raw, "n"
    if re.match(r"^[a-z]\d+$", raw) and len(raw) <= 4:
        return raw.upper(), "r"
    return "", ""


class ETS2TileRenderer:
    """Fast thread-safe native ETS2 1.62 Actros-style map tile renderer."""

    def __init__(self, router) -> None:
        self.ready = False
        self._lock = threading.Lock()
        self.seg_grid: Dict[Tuple[int, int], List[int]] = {}
        self.segs: List[Tuple[float, float, float, float, bool]] = []  # (x1,z1,x2,z2,is_ferry)
        self.poi_grid: Dict[Tuple[int, int], List[Tuple[float, float, str, str]]] = {}
        self.shield_grid: Dict[Tuple[int, int], List[Tuple[float, float, str, str]]] = {}
        self.cities: List[Tuple[float, float, str, int]] = []
        self._fonts = {
            "city_sm": _load_font(22, True),
            "city_md": _load_font(28, True),
            "city_lg": _load_font(34, True),
            "shield": _load_font(18, True),
            "poi": _load_font(16, True),
        }
        if not router or not getattr(router, "ready", False):
            return
        self._build_index(router)

    def _build_index(self, router) -> None:
        nx, nz, adj = router.node_x, router.node_z, router.adj
        seen = set()
        for u in range(len(nx)):
            ux, uz = nx[u], nz[u]
            for v, _dur, kind in adj[u]:
                key = (u, v) if u < v else (v, u)
                if key in seen:
                    continue
                seen.add(key)
                vx, vz = nx[v], nz[v]
                is_ferry = kind == "ferry"
                idx = len(self.segs)
                self.segs.append((ux, uz, vx, vz, is_ferry))
                # Insert into every grid cell touched by the segment bbox
                gx0, gx1 = int(min(ux, vx) // CELL), int(max(ux, vx) // CELL)
                gz0, gz1 = int(min(uz, vz) // CELL), int(max(uz, vz) // CELL)
                for gx in range(gx0, gx1 + 1):
                    for gz in range(gz0, gz1 + 1):
                        self.seg_grid.setdefault((gx, gz), []).append(idx)

        # Cities (sorted by population desc so major cities win label collisions)
        cities_file = _PARSED_DIR / "europe-cities.json"
        if cities_file.exists():
            raw_c = json.loads(cities_file.read_text(encoding="utf-8"))
            for c in raw_c:
                nm = str(c.get("name", "")).strip()
                if not nm:
                    continue
                pop = int(c.get("population", 0) or 0)
                self.cities.append((float(c.get("x", 0)), float(c.get("y", 0)), nm, pop))
            self.cities.sort(key=lambda t: t[3], reverse=True)

        # POIs & highway shields
        pois_file = _PARSED_DIR / "europe-pois.json"
        if pois_file.exists():
            raw_p = json.loads(pois_file.read_text(encoding="utf-8"))
            for p in raw_p:
                pt = str(p.get("type", "")).lower()
                ico = str(p.get("icon", "")).lower()
                px, pz = float(p.get("x", 0)), float(p.get("y", 0))
                cell = (int(px // CELL), int(pz // CELL))
                if pt == "road":
                    lbl, kind = _parse_shield_label(ico)
                    if lbl:
                        self.shield_grid.setdefault(cell, []).append((px, pz, lbl, kind))
                elif pt == "facility":
                    if "gas" in ico:
                        self.poi_grid.setdefault(cell, []).append((px, pz, "gas", "F"))
                    elif "parking" in ico or "rest" in ico:
                        self.poi_grid.setdefault(cell, []).append((px, pz, "rest", "P"))
                    elif "service" in ico:
                        self.poi_grid.setdefault(cell, []).append((px, pz, "service", "S"))
                    elif "garage" in ico:
                        self.poi_grid.setdefault(cell, []).append((px, pz, "garage", "G"))
                    elif "dealer" in ico:
                        self.poi_grid.setdefault(cell, []).append((px, pz, "dealer", "D"))
                elif pt == "ferry":
                    self.poi_grid.setdefault(cell, []).append((px, pz, "ferry", "B"))
        self.ready = True

    def render_tile_png(self, z: int, tx: int, ty: int) -> bytes:
        if not self.ready:
            buf = io.BytesIO()
            Image.new("RGBA", (TILE_SIZE, TILE_SIZE), (0, 0, 0, 0)).save(buf, format="PNG")
            return buf.getvalue()

        wp = TILE_SIZE * (1 << z)
        inv_dx = wp / (MAP_X2 - MAP_X1)
        inv_dy = wp / (MAP_Y2 - MAP_Y1)
        off_x = tx * TILE_SIZE
        off_y = ty * TILE_SIZE

        pad = 36
        w_min_x = MAP_X1 + ((off_x - pad) / wp) * (MAP_X2 - MAP_X1)
        w_max_x = MAP_X1 + ((off_x + TILE_SIZE + pad) / wp) * (MAP_X2 - MAP_X1)
        w_min_z = MAP_Y1 + ((off_y - pad) / wp) * (MAP_Y2 - MAP_Y1)
        w_max_z = MAP_Y1 + ((off_y + TILE_SIZE + pad) / wp) * (MAP_Y2 - MAP_Y1)

        gx0, gx1 = int(w_min_x // CELL), int(w_max_x // CELL)
        gz0, gz1 = int(w_min_z // CELL), int(w_max_z // CELL)

        # Gather unique segments inside tile bbox
        seg_ids = set()
        for gx in range(gx0, gx1 + 1):
            for gz in range(gz0, gz1 + 1):
                lst = self.seg_grid.get((gx, gz))
                if lst:
                    seg_ids.update(lst)

        # Fast empty ocean/margin tile
        if not seg_ids:
            buf = io.BytesIO()
            Image.new("RGBA", (TILE_SIZE, TILE_SIZE), (0, 0, 0, 0)).save(buf, format="PNG")
            return buf.getvalue()

        # 2x supersample for crisp, silky anti-aliased Mercedes Actros lines
        S = 2
        im = Image.new("RGBA", (TILE_SIZE * S, TILE_SIZE * S), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im, "RGBA")

        # Zoom-scaled road widths (in 2x supersampled px)
        if z <= 2:
            w_case, w_core, w_hi = 4, 2, 0
        elif z == 3:
            w_case, w_core, w_hi = 6, 3, 1
        elif z == 4:
            w_case, w_core, w_hi = 8, 4, 1
        elif z == 5:
            w_case, w_core, w_hi = 10, 5, 2
        elif z == 6:
            w_case, w_core, w_hi = 14, 8, 2
        else:
            w_case, w_core, w_hi = 18, 11, 3

        roads_px = []
        ferries_px = []
        segs = self.segs
        for sid in seg_ids:
            ux, uz, vx, vz, is_ferry = segs[sid]
            x1 = (ux - MAP_X1) * inv_dx - off_x
            y1 = (uz - MAP_Y1) * inv_dy - off_y
            x2 = (vx - MAP_X1) * inv_dx - off_x
            y2 = (vz - MAP_Y1) * inv_dy - off_y
            if is_ferry:
                ferries_px.append((x1 * S, y1 * S, x2 * S, y2 * S))
            else:
                roads_px.append((x1 * S, y1 * S, x2 * S, y2 * S))

        # 1) Dashed subtle ferry lines
        if ferries_px and z >= 1:
            for x1, y1, x2, y2 in ferries_px:
                dist = math.hypot(x2 - x1, y2 - y1)
                if dist < 1:
                    continue
                dash, gap = 14.0, 12.0
                steps = int(dist / (dash + gap)) + 1
                dx, dy = (x2 - x1) / dist, (y2 - y1) / dist
                for k in range(steps):
                    s0 = k * (dash + gap)
                    s1 = min(dist, s0 + dash)
                    if s1 <= s0:
                        break
                    dr.line(
                        [(x1 + dx * s0, y1 + dy * s0), (x1 + dx * s1, y1 + dy * s1)],
                        fill=(148, 178, 212, 160),
                        width=3 if z >= 4 else 2,
                    )

        # 2) Dark sapphire outer casing
        for x1, y1, x2, y2 in roads_px:
            dr.line([(x1, y1), (x2, y2)], fill=(24, 52, 84, 235), width=w_case)
        # 3) Cool Mercedes Actros steel-blue road core
        for x1, y1, x2, y2 in roads_px:
            dr.line([(x1, y1), (x2, y2)], fill=(90, 146, 204, 255), width=w_core)
        # 4) Soft ice-blue center highlight
        if w_hi > 0:
            for x1, y1, x2, y2 in roads_px:
                dr.line([(x1, y1), (x2, y2)], fill=(156, 202, 245, 195), width=w_hi)

        # Collision boxes in 1x tile pixels (x0, y0, x1, y1) to guarantee ZERO merged legends!
        boxes: List[Tuple[float, float, float, float]] = []

        def collides(bx0: float, by0: float, bx1: float, by1: float) -> bool:
            for ax0, ay0, ax1, ay1 in boxes:
                if bx0 < ax1 and bx1 > ax0 and by0 < ay1 and by1 > ay0:
                    return True
            return False

        # 5) Highway shields (z >= 4, clean non-overlapping!)
        if z >= 4:
            sh_min_pad = 30.0 if z == 4 else (24.0 if z == 5 else 18.0)
            sh_font = self._fonts["shield"]
            for gx in range(gx0, gx1 + 1):
                for gz in range(gz0, gz1 + 1):
                    lst = self.shield_grid.get((gx, gz))
                    if not lst:
                        continue
                    for px, pz, lbl, kind in lst:
                        sx = (px - MAP_X1) * inv_dx - off_x
                        sy = (pz - MAP_Y1) * inv_dy - off_y
                        if not (14 <= sx <= TILE_SIZE - 14 and 10 <= sy <= TILE_SIZE - 10):
                            continue
                        bw = 10 + len(lbl) * 6.5
                        bh = 15
                        if collides(sx - bw / 2 - sh_min_pad, sy - bh / 2 - sh_min_pad * 0.6,
                                    sx + bw / 2 + sh_min_pad, sy + bh / 2 + sh_min_pad * 0.6):
                            continue
                        boxes.append((sx - bw / 2 - 4, sy - bh / 2 - 4, sx + bw / 2 + 4, sy + bh / 2 + 4))
                        bg = (22, 118, 72, 240) if kind == "e" else ((172, 42, 42, 240) if kind == "a" else (30, 74, 148, 240))
                        dr.rounded_rectangle(
                            ((sx - bw / 2) * S, (sy - bh / 2) * S, (sx + bw / 2) * S, (sy + bh / 2) * S),
                            radius=6,
                            fill=bg,
                            outline=(226, 238, 250, 210),
                            width=2,
                        )
                        dr.text((sx * S, sy * S), lbl, font=sh_font, fill=(248, 250, 252, 255), anchor="mm")

        # 6) Facility POI badges (z >= 5, collision-free!)
        if z >= 5:
            poi_font = self._fonts["poi"]
            poi_colors = {
                "gas": (22, 148, 78, 238),
                "rest": (37, 99, 205, 238),
                "service": (212, 92, 20, 238),
                "garage": (212, 92, 20, 238),
                "dealer": (212, 92, 20, 238),
                "ferry": (76, 98, 128, 238),
            }
            poi_pri = {"gas": 0, "rest": 1, "ferry": 2, "service": 3, "garage": 4, "dealer": 5}
            cand = []
            for gx in range(gx0, gx1 + 1):
                for gz in range(gz0, gz1 + 1):
                    lst = self.poi_grid.get((gx, gz))
                    if lst:
                        for item in lst:
                            sx = (item[0] - MAP_X1) * inv_dx - off_x
                            sy = (item[1] - MAP_Y1) * inv_dy - off_y
                            if 10 <= sx <= TILE_SIZE - 10 and 10 <= sy <= TILE_SIZE - 10:
                                cand.append((poi_pri.get(item[2], 9), sx, sy, item[2], item[3]))
            cand.sort(key=lambda t: t[0])
            pr = 7.5 if z == 5 else 8.5
            pmarg = 6 if z == 5 else 4
            for _pri, sx, sy, pkind, plet in cand:
                if collides(sx - pr - pmarg, sy - pr - pmarg, sx + pr + pmarg, sy + pr + pmarg):
                    continue
                boxes.append((sx - pr - 2, sy - pr - 2, sx + pr + 2, sy + pr + 2))
                dr.rounded_rectangle(
                    ((sx - pr) * S, (sy - pr) * S, (sx + pr) * S, (sy + pr) * S),
                    radius=5,
                    fill=poi_colors.get(pkind, (60, 80, 100, 235)),
                    outline=(240, 246, 255, 215),
                    width=2,
                )
                dr.text((sx * S, sy * S), plet, font=poi_font, fill=(255, 255, 255, 255), anchor="mm")

        # 7) City names (population priority, clean halo, zero overlap!)
        if z >= 2:
            cfont = self._fonts["city_sm"] if z <= 3 else (self._fonts["city_md"] if z <= 5 else self._fonts["city_lg"])
            min_pop = 350000 if z == 2 else (120000 if z == 3 else 0)
            for cx, cz, nm, pop in self.cities:
                if pop < min_pop:
                    continue
                sx = (cx - MAP_X1) * inv_dx - off_x
                sy = (cz - MAP_Y1) * inv_dy - off_y
                if not (-110 <= sx <= TILE_SIZE + 110 and -30 <= sy <= TILE_SIZE + 30):
                    continue
                tw = len(nm) * (5.5 if z <= 3 else 7.2)
                th = 12
                if collides(sx - tw / 2 - 4, sy - th / 2 - 4, sx + tw / 2 + 4, sy + th / 2 + 4):
                    continue
                boxes.append((sx - tw / 2, sy - th / 2, sx + tw / 2, sy + th / 2))
                dr.text((sx * S + 2, sy * S + 2), nm, font=cfont, fill=(8, 12, 20, 230), anchor="mm")
                dr.text((sx * S, sy * S), nm, font=cfont, fill=(230, 238, 248, 248), anchor="mm")

        out = im.resize((TILE_SIZE, TILE_SIZE), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        out.save(buf, format="PNG", optimize=False)
        return buf.getvalue()
