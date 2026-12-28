"""
Compile TruckDash/truckermudgeon europe-graph.json + nodes + cities + companies
into a compact, ultra-fast Python routing index (ets2_router.pkl).
Also exports cities_162.json with all 374 real ETS2 1.62 cities.
"""

import heapq
import json
import math
import pickle
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PARSED = ROOT / "downloads" / "ets2_parsed"
GRAPH_JSON = ROOT / "server" / "graph" / "europe-graph.json"
OUT_PKL = ROOT / "server" / "ets2_router.pkl"
OUT_CITIES = ROOT / "server" / "cities.json"

CELL_SIZE = 500.0


def main() -> None:
    t0 = time.monotonic()
    print("[1/5] Loading europe-graph.json ...")
    with open(GRAPH_JSON, "r", encoding="utf-8") as f:
        raw_g = json.load(f)
    graph_entries = raw_g["graph"]
    del raw_g

    uid_to_idx = {}
    for i, (uid, _) in enumerate(graph_entries):
        uid_to_idx[uid] = i
    n = len(graph_entries)
    print(f"      {n:,} graph nodes")

    print("[2/5] Loading europe-nodes.json coordinates ...")
    node_x = [0.0] * n
    node_z = [0.0] * n
    with open(PARSED / "europe-nodes.json", "r", encoding="utf-8") as f:
        nodes = json.load(f)
    matched = 0
    for nd in nodes:
        idx = uid_to_idx.get(nd["uid"])
        if idx is not None:
            node_x[idx] = float(nd["x"])
            node_z[idx] = float(nd["y"])  # 2D map y == telemetry posZ
            matched += 1
    del nodes
    print(f"      matched {matched:,} / {n:,} node coordinates")

    print("[3/5] Building compact adjacency list & spatial grid ...")
    adj = [[] for _ in range(n)]
    edge_count = 0
    grid = defaultdict(list)
    for u, (_, entry) in enumerate(graph_entries):
        ux, uz = node_x[u], node_z[u]
        if ux != 0.0 or uz != 0.0:
            grid[(int(ux // CELL_SIZE), int(uz // CELL_SIZE))].append(u)
        seen = {}
        for side in ("forward", "backward"):
            for e in entry.get(side, ()):
                v = uid_to_idx.get(e["nodeUid"])
                if v is None or v == u:
                    continue
                dur = float(e.get("duration") or e.get("distance") or 1.0)
                dist = float(e.get("distance") or 1.0)
                # Keep fastest edge if parallel
                prev = seen.get(v)
                if prev is None or dur < prev[0]:
                    seen[v] = (dur, dist)
        if seen:
            adj[u] = [(v, d, m) for v, (d, m) in seen.items()]
            edge_count += len(adj[u])
    del graph_entries
    print(f"      {edge_count:,} directed edges, {len(grid):,} spatial cells")

    def snap(x: float, z: float) -> int:
        cx, cz = int(x // CELL_SIZE), int(z // CELL_SIZE)
        best = -1
        best_d2 = float("inf")
        for radius in (1, 3, 7, 15):
            for gx in range(cx - radius, cx + radius + 1):
                for gz in range(cz - radius, cz + radius + 1):
                    bucket = grid.get((gx, gz))
                    if not bucket:
                        continue
                    for idx in bucket:
                        if not adj[idx]:
                            continue
                        dx = node_x[idx] - x
                        dz = node_z[idx] - z
                        d2 = dx * dx + dz * dz
                        if d2 < best_d2:
                            best_d2 = d2
                            best = idx
            if best != -1:
                return best
        return best

    print("[4/5] Loading 374 cities & company yard nodes ...")
    with open(PARSED / "europe-cities.json", "r", encoding="utf-8") as f:
        raw_cities = json.load(f)
    cities = {}
    cities_export = []
    for c in raw_cities:
        tok = str(c["token"]).strip().lower()
        name = str(c["name"])
        cx, cz = float(c["x"]), float(c["y"])
        snapped = snap(cx, cz)
        cities[tok] = {"name": name, "x": cx, "z": cz, "node": snapped}
        cities_export.append({
            "gameName": tok,
            "realName": name,
            "country": str(c.get("countryToken", "")),
            "x": str(round(cx, 1)),
            "y": "0",
            "z": str(round(cz, 1)),
        })

    with open(PARSED / "europe-companies.json", "r", encoding="utf-8") as f:
        raw_comps = json.load(f)
    companies = {}
    for cp in raw_comps:
        ct = str(cp.get("cityToken", "")).strip().lower()
        kt = str(cp.get("token", "")).strip().lower()
        if not ct or not kt:
            continue
        cx, cz = float(cp["x"]), float(cp["y"])
        idx = uid_to_idx.get(cp.get("nodeUid"))
        if idx is None or not adj[idx]:
            idx = snap(cx, cz)
        companies[f"{ct}|{kt}"] = (cx, cz, idx)
    print(f"      {len(cities):,} cities, {len(companies):,} company yards")

    print("[5/5] Saving ets2_router.pkl & updated cities.json ...")
    OUT_CITIES.write_text(json.dumps({"citiesList": cities_export}), encoding="utf-8")
    payload = {
        "cellSize": CELL_SIZE,
        "nodeX": node_x,
        "nodeZ": node_z,
        "adj": adj,
        "grid": dict(grid),
        "cities": cities,
        "companies": companies,
    }
    with open(OUT_PKL, "wb") as f:
        pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
    mb = OUT_PKL.stat().st_size / (1024 * 1024)
    print(f"Saved {OUT_PKL.name} ({mb:.1f} MB) in {time.monotonic() - t0:.1f}s")

    # Quick A* self-test: Berlin A10/E30/E55 -> Amsterdam
    def astar(s_idx: int, g_idx: int):
        gx, gz = node_x[g_idx], node_z[g_idx]
        # Heuristic: distance / 32 m/s (115 km/h max speed -> admissible!)
        inv_v = 1.0 / 32.0
        pq = [(0.0, s_idx)]
        g_cost = {s_idx: 0.0}
        parent = {}
        while pq:
            _, u = heapq.heappop(pq)
            if u == g_idx:
                path = []
                cur = g_idx
                while cur in parent:
                    path.append([round(node_x[cur], 1), round(node_z[cur], 1)])
                    cur = parent[cur]
                path.append([round(node_x[s_idx], 1), round(node_z[s_idx], 1)])
                path.reverse()
                return path
            gu = g_cost[u]
            for v, dur, dist in adj[u]:
                ng = gu + dur
                if ng < g_cost.get(v, float("inf")):
                    g_cost[v] = ng
                    parent[v] = u
                    h = math.hypot(node_x[v] - gx, node_z[v] - gz) * inv_v
                    heapq.heappush(pq, (ng + h, v))
        return []

    t1 = time.monotonic()
    s_n = snap(11200.0, -7200.0)
    g_n = cities["amsterdam"]["node"]
    path = astar(s_n, g_n)
    print(f"A* TEST Berlin -> Amsterdam: {len(path)} road waypoints in {(time.monotonic()-t1)*1000:.0f}ms")


if __name__ == "__main__":
    main()
