import json
import math
import os
import time
import urllib.request
import zipfile
from collections import defaultdict

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
RAW_DIR = os.path.join(DATA_ROOT, "raw")
PROC_DIR = os.path.join(DATA_ROOT, "processed")
os.makedirs(RAW_DIR, exist_ok=True)
os.makedirs(PROC_DIR, exist_ok=True)

N05_VER = "25"
ZIP_PATH = os.path.join(RAW_DIR, f"N05-{N05_VER}_GML.zip")
N05_URL = f"https://nlftp.mlit.go.jp/ksj/gml/data/N05/N05-{N05_VER}/N05-{N05_VER}_GML.zip"
OUT_RAILWAYS = os.path.join(PROC_DIR, "japan_railways.geojson")
OUT_ABANDONED = os.path.join(PROC_DIR, "japan_railways_abandoned.geojson")
OUT_STATIONS = os.path.join(PROC_DIR, "japan_stations.geojson")

MIN_TIMELINE_YEAR = 1991
MAX_DATA_YEAR = 2025
HEADERS = {"User-Agent": "japan-landprice-map/2.0"}

# Private-class (N05_001='4') operators universally recognized as Metro/Subway (including pre-2004 Eidan)
SUBWAY_OPERATORS = {
    "帝都高速度交通営団",
    "東京地下鉄",
    "大阪市高速電気軌道",
}

BIZ_KIND_LABELS = {
    "1": "新幹線",
    "2": "JR在来線",
    "3": "公営鉄道・地下鉄",
    "4": "民営鉄道",
    "5": "第三セクター等",
}

# Spatial parameters for geometric subtraction of genuine post-1991 abandoned tracks
GRID_CELL_DEG = 0.002       # ~200m spatial bin
ACTIVE_SNAP_M = 120.0       # tracks within 120m of an active line in year (e+1) are treated as transferred/relocated
MIN_ABANDONED_KM = 0.4      # ignore tiny <400m alignment tweaks
STATION_CLUSTER_M = 400.0   # merge multi-line platforms sharing a station name within 400m
STATION_MAX_DIAM_M = 500.0  # hard diameter cap so sequential chaining never merges distant stations (>500m)


def is_valid_n05_zip(path):
    if not os.path.exists(path) or os.path.getsize(path) <= 10_000_000:
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            return (
                f"N05-{N05_VER}_GML/UTF-8/N05-{N05_VER}_RailroadSection2.geojson" in names
                and f"N05-{N05_VER}_GML/UTF-8/N05-{N05_VER}_Station2.geojson" in names
            )
    except (zipfile.BadZipFile, OSError):
        return False


def download_n05():
    if is_valid_n05_zip(ZIP_PATH):
        mib = os.path.getsize(ZIP_PATH) / 1024 / 1024
        print(f"[CACHED] {ZIP_PATH} ({mib:.2f} MiB)", flush=True)
        return
    print(f"Downloading {N05_URL} ...", flush=True)
    tmp_path = ZIP_PATH + ".part"
    req = urllib.request.Request(N05_URL, headers=HEADERS)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                expected_len = int(resp.headers.get("Content-Length") or 0)
                got = 0
                with open(tmp_path, "wb") as f:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
            if expected_len > 0 and got != expected_len:
                raise RuntimeError(f"Truncated N05 download: got {got} != expected {expected_len}")
            if not is_valid_n05_zip(tmp_path):
                raise RuntimeError("Downloaded N05 file failed ZIP/member validation")
            os.replace(tmp_path, ZIP_PATH)
            mib = os.path.getsize(ZIP_PATH) / 1024 / 1024
            print(f"[OK] Downloaded {ZIP_PATH} ({mib:.2f} MiB)", flush=True)
            return
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            if attempt == 2:
                raise RuntimeError(f"Failed downloading {N05_URL}: {e}") from e
            time.sleep(1.5 * (attempt + 1))


def parse_year(val, sentinel_unknown=None):
    s = str(val or "").strip()
    if s.isdigit():
        n = int(s)
        if n == 999:
            return sentinel_unknown
        return n
    return sentinel_unknown


def classify_railway(biz_code, operator):
    """Map MLIT N05_001 + operator into 4 clear display categories:
    1: 新幹線 (Shinkansen)
    2: JR在来線 (JR Conventional)
    3: 地下鉄・公営 (Subway / Public Metro)
    4: 私鉄・第三セクター等 (Private / 3rd sector / Monorail / Tram)
    """
    if biz_code == "1":
        return 1
    if biz_code == "2":
        return 2
    if biz_code == "3" or operator in SUBWAY_OPERATORS:
        return 3
    return 4


def kind_label_for(biz_code, operator):
    if operator in SUBWAY_OPERATORS:
        return "地下鉄"
    return BIZ_KIND_LABELS.get(biz_code, "鉄道")


def round_coords(coords):
    out = []
    prev = None
    for pt in coords:
        lon, lat = float(pt[0]), float(pt[1])
        if not (math.isfinite(lon) and math.isfinite(lat)):
            continue
        p = [round(lon, 5), round(lat, 5)]
        if p != prev:
            out.append(p)
            prev = p
    return out


def seg_len_km(coords):
    tot = 0.0
    for i in range(len(coords) - 1):
        x0, y0 = coords[i][0], coords[i][1]
        x1, y1 = coords[i + 1][0], coords[i + 1][1]
        cos_lat = math.cos(math.radians((y0 + y1) * 0.5))
        tot += math.hypot((x1 - x0) * 111.32 * cos_lat, (y1 - y0) * 110.57)
    return tot


def sample_polyline(coords, step_deg=0.0007):
    out = []
    for i in range(len(coords) - 1):
        x0, y0 = coords[i][0], coords[i][1]
        x1, y1 = coords[i + 1][0], coords[i + 1][1]
        d = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(math.ceil(d / step_deg)))
        for k in range(n):
            t = k / n
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
    if coords:
        out.append((coords[-1][0], coords[-1][1]))
    return out


def subdivide_polyline(coords, step_deg=0.0009):
    """Subdivide long LineString segments (~100m max) so midpoints of long straight edges are accurately tested."""
    if len(coords) < 2:
        return coords
    out = [coords[0]]
    for i in range(len(coords) - 1):
        x0, y0 = coords[i][0], coords[i][1]
        x1, y1 = coords[i + 1][0], coords[i + 1][1]
        d = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(math.ceil(d / step_deg)))
        for k in range(1, n):
            t = k / n
            out.append([round(x0 + (x1 - x0) * t, 5), round(y0 + (y1 - y0) * t, 5)])
        out.append(coords[i + 1])
    return out


def dist_m(lon1, lat1, lon2, lat2):
    cos_lat = max(0.2, math.cos(math.radians((lat1 + lat2) * 0.5)))
    return math.hypot((lon1 - lon2) * 111320.0 * cos_lat, (lat1 - lat2) * 110574.0)


def build_abandoned_tracks(rs_records):
    """For every line snapshot ending in 1990..(MAX_DATA_YEAR - 1), subtract parts covered by any active line
    in year (ey + 1) to extract estimated abandoned track segments (>= MIN_ABANDONED_KM), distinguish full closure
    vs partial closure cleanly (using N05_006 / newly transferred snapshots rather than unrelated junction approaches),
    and detect reopened stretches (e.g. Kabe Line 2017) with explicit 're' end year.
    """
    grid_cache = {}
    new_start_grid_cache = {}

    def get_active_grid(yr):
        g = grid_cache.get(yr)
        if g is not None:
            return g
        g = defaultdict(list)
        for rec in rs_records:
            if rec["sy"] <= yr <= rec["ey"]:
                for x, y in sample_polyline(rec["coords"]):
                    g[(math.floor(x / GRID_CELL_DEG), math.floor(y / GRID_CELL_DEG))].append((x, y))
        grid_cache[yr] = g
        return g

    def get_new_start_grid(yr):
        """Points on lines whose snapshot starts in exact year `yr` (new openings / reopenings / operator transfers)."""
        g = new_start_grid_cache.get(yr)
        if g is not None:
            return g
        g = defaultdict(list)
        for rec in rs_records:
            if rec["sy"] == yr and rec["ey"] >= yr:
                for x, y in sample_polyline(rec["coords"]):
                    g[(math.floor(x / GRID_CELL_DEG), math.floor(y / GRID_CELL_DEG))].append((x, y))
        new_start_grid_cache[yr] = g
        return g

    def is_near_grid(x, y, grid):
        if not grid:
            return False
        cx, cy = math.floor(x / GRID_CELL_DEG), math.floor(y / GRID_CELL_DEG)
        cos_lat = max(0.2, math.cos(math.radians(y)))
        t2 = ACTIVE_SNAP_M * ACTIVE_SNAP_M
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for ax, ay in grid.get((cx + dx, cy + dy), ()):
                    dmx = (x - ax) * 111320.0 * cos_lat
                    dmy = (y - ay) * 110574.0
                    if dmx * dmx + dmy * dmy <= t2:
                        return True
        return False

    by_gid = defaultdict(list)
    for rec in rs_records:
        if rec["gid"]:
            by_gid[rec["gid"]].append(rec)

    abandoned_features = []

    for rec in rs_records:
        ey = rec["ey"]
        # Strictly bound ey < MAX_DATA_YEAR so ey==2025 never generates phantom ab=2026
        if not (MIN_TIMELINE_YEAR - 1 <= ey < MAX_DATA_YEAR):
            continue
        coords = rec["coords"]
        total_km = seg_len_km(coords)
        if total_km <= 0.0:
            continue

        ab_year = ey + 1
        grid_next = get_active_grid(ab_year)
        sub_coords = subdivide_polyline(coords)
        runs = []
        cur = []
        for i in range(len(sub_coords) - 1):
            a, b = sub_coords[i], sub_coords[i + 1]
            mx = (a[0] + b[0]) * 0.5
            my = (a[1] + b[1]) * 0.5
            if not is_near_grid(mx, my, grid_next):
                if not cur:
                    cur = [a, b]
                else:
                    cur.append(b)
            else:
                if len(cur) >= 2:
                    runs.append(cur)
                cur = []
        if len(cur) >= 2:
            runs.append(cur)

        kept = [r for r in runs if seg_len_km(r) >= MIN_ABANDONED_KM]
        if not kept:
            continue

        # Determine full closure (ab) vs partial closure (pa) using line identity / genuine transfer,
        # NOT incidental 120m proximity to an already-existing junction trunk line (fixes 深名線, ふるさと銀河線, 三江線 etc.)
        same_gid_continues = bool(
            rec["gid"]
            and any(
                other is not rec and other["sy"] <= ab_year <= other["ey"]
                for other in by_gid[rec["gid"]]
            )
        )
        other_gids_continue = False
        for og in rec["other_gids"]:
            if any(other["sy"] <= ab_year <= other["ey"] for other in by_gid.get(og, ())):
                other_gids_continue = True
                break

        transferred_km = 0.0
        if not same_gid_continues and not other_gids_continue:
            new_grid = get_new_start_grid(ab_year)
            if new_grid:
                for i in range(len(sub_coords) - 1):
                    a, b = sub_coords[i], sub_coords[i + 1]
                    mx = (a[0] + b[0]) * 0.5
                    my = (a[1] + b[1]) * 0.5
                    if is_near_grid(mx, my, new_grid):
                        transferred_km += seg_len_km([a, b])

        if same_gid_continues or other_gids_continue or transferred_km >= MIN_ABANDONED_KM:
            rec["pa"] = ab_year
        else:
            rec["ab"] = ab_year

        # Split kept abandoned segments by reopening year ONLY when the same/related line reopens
        # (matches same N05_006, N05_010, or same line name — never unrelated intersecting Shinkansen!)
        rel_gids = set(rec["other_gids"])
        if rec["gid"]:
            rel_gids.add(rec["gid"])
        reopen_candidates = []
        for other in rs_records:
            if other is rec or not (ab_year < other["sy"] <= MAX_DATA_YEAR) or other["ey"] < other["sy"]:
                continue
            if (other["gid"] and other["gid"] in rel_gids) or (other["l"] and other["l"] == rec["l"]):
                reopen_candidates.append(other)
        reopen_by_year = defaultdict(list)
        for other in reopen_candidates:
            reopen_by_year[other["sy"]].append(other)
        reopen_grids = {}
        for ry, orecs in sorted(reopen_by_year.items()):
            rg = defaultdict(list)
            for orec in orecs:
                for x, y in sample_polyline(orec["coords"]):
                    rg[(math.floor(x / GRID_CELL_DEG), math.floor(y / GRID_CELL_DEG))].append((x, y))
            reopen_grids[ry] = rg
        candidate_reopen_years = sorted(reopen_grids.keys())

        for rcoords in kept:
            if not candidate_reopen_years:
                re_runs = [(None, rcoords)]
            else:
                re_runs = []
                cur_re = None
                cur_pts = []
                for i in range(len(rcoords) - 1):
                    a, b = rcoords[i], rcoords[i + 1]
                    mx = (a[0] + b[0]) * 0.5
                    my = (a[1] + b[1]) * 0.5
                    seg_re = None
                    for ry in candidate_reopen_years:
                        if is_near_grid(mx, my, reopen_grids[ry]):
                            seg_re = ry
                            break
                    if cur_pts and seg_re == cur_re:
                        cur_pts.append(b)
                    else:
                        if len(cur_pts) >= 2:
                            re_runs.append((cur_re, cur_pts))
                        cur_re = seg_re
                        cur_pts = [a, b]
                if len(cur_pts) >= 2:
                    re_runs.append((cur_re, cur_pts))

            for re_yr, seg_pts in re_runs:
                if len(seg_pts) < 2:
                    continue
                props = {
                    "c": rec["c"],
                    "l": rec["l"],
                    "o": rec["o"],
                    "k": rec["k"],
                    "ab": ab_year,
                }
                if rec["op"] is not None:
                    props["op"] = rec["op"]
                if re_yr is not None:
                    props["re"] = re_yr
                abandoned_features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": seg_pts},
                        "properties": props,
                    }
                )

    return abandoned_features


def fix_overlapping_gid_renames(all_recs):
    """Detect and repair N05 source anomalies where the same station N05_006 has overlapping [sy, ey]
    across a rename (e.g., EB03_14417006 Haneda Airport Domestic Terminal 2010..2019 vs Terminal 1&2 2010..9999).
    Clamps the newer record's start year to (older.ey + 1) so old & new names never duplicate on the map.
    """
    by_gid = defaultdict(list)
    for rec in all_recs:
        if rec["gid"]:
            by_gid[rec["gid"]].append(rec)

    fixed_count = 0
    for gid, recs in by_gid.items():
        # Group by station name within this gid
        by_name_gid = defaultdict(list)
        for r in recs:
            by_name_gid[r["name"]].append(r)
        if len(by_name_gid) < 2:
            continue
        # Sort records deterministically by (ey, sy, name)
        recs_sorted = sorted(recs, key=lambda r: (r["ey"], r["sy"], r["name"]))
        for i in range(len(recs_sorted)):
            older = recs_sorted[i]
            if older["ey"] >= 9999:
                continue
            for j in range(i + 1, len(recs_sorted)):
                newer = recs_sorted[j]
                if newer["name"] == older["name"]:
                    continue
                # Overlapping different names on identical N05_006 where older terminates earlier
                if newer["sy"] <= older["ey"] < newer["ey"]:
                    new_sy = older["ey"] + 1
                    if new_sy <= newer["ey"]:
                        newer["sy"] = new_sy
                        fixed_count += 1
    return fixed_count


def build_station_slices(st_raw):
    """Aggregate Station2 point records into spatially clustered, non-overlapping atomic time-slices
    over [1991, 9999] with deterministic clustering, per-contiguous-run event attribution,
    and repaired N05_006 rename overlap dates.
    """
    all_recs = []
    valid_count = 0

    for feat in st_raw["features"]:
        geom = feat.get("geometry") or {}
        if geom.get("type") != "Point":
            continue
        coords = geom.get("coordinates") or []
        if len(coords) < 2:
            continue
        lon, lat = float(coords[0]), float(coords[1])
        if not (math.isfinite(lon) and math.isfinite(lat)):
            continue
        pr = feat.get("properties") or {}
        st_name = str(pr.get("N05_011") or "").strip()
        if not st_name:
            continue
        ey = parse_year(pr.get("N05_005e"), None)
        if ey is None or ey < MIN_TIMELINE_YEAR:
            continue
        op = parse_year(pr.get("N05_004"), None)
        sy = parse_year(pr.get("N05_005b"), None)
        if sy is None:
            sy = max(1950, op) if op is not None else 1950
        if sy > ey:
            continue

        biz = str(pr.get("N05_001") or "").strip()
        line_name = str(pr.get("N05_002") or "").strip()
        operator = str(pr.get("N05_003") or "").strip()
        gid = str(pr.get("N05_006") or "").strip()
        cat = classify_railway(biz, operator)
        rec = {
            "name": st_name,
            "lon": lon,
            "lat": lat,
            "cat": cat,
            "line": line_name,
            "op_name": operator,
            "gid": gid,
            "open_yr": op,
            "sy": sy,
            "ey": ey,
        }
        all_recs.append(rec)
        valid_count += 1

    # Repair overlapping N05_006 rename records BEFORE indexing and clustering
    repaired_overlaps = fix_overlapping_gid_renames(all_recs)
    if repaired_overlaps:
        print(f"  Repaired {repaired_overlaps} overlapping station N05_006 rename start year(s).", flush=True)

    by_name = defaultdict(list)
    by_gid = defaultdict(list)
    st_grid = defaultdict(list)
    for rec in all_recs:
        by_name[rec["name"]].append(rec)
        if rec["gid"]:
            by_gid[rec["gid"]].append(rec)
        st_grid[(math.floor(rec["lon"] / GRID_CELL_DEG), math.floor(rec["lat"] / GRID_CELL_DEG))].append(rec)

    def has_related_nearby_active_after(run_recs, lon, lat, yr):
        """Check whether an operator-transferred / relocated station continues in yr+1.
        Requires either same operator/line within 150m OR any active station within 80m (same station footprint)
        so an unrelated station 100-150m away cannot suppress a genuine closure.
        """
        cx, cy = math.floor(lon / GRID_CELL_DEG), math.floor(lat / GRID_CELL_DEG)
        next_yr = yr + 1
        ops_set = {r["op_name"] for r in run_recs if r["op_name"]}
        lines_set = {r["line"] for r in run_recs if r["line"]}
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in st_grid.get((cx + dx, cy + dy), ()):
                    if other["sy"] <= next_yr <= other["ey"]:
                        d = dist_m(lon, lat, other["lon"], other["lat"])
                        if d <= 80.0:
                            return True
                        if d <= 150.0 and (other["op_name"] in ops_set or other["line"] in lines_set):
                            return True
        return False

    # Deterministic spatial clustering within each station name (400m centroid + 500m max diameter cap)
    clusters = []
    for st_name in sorted(by_name.keys()):
        recs = sorted(
            by_name[st_name],
            key=lambda r: (round(r["lon"], 5), round(r["lat"], 5), r["sy"], r["ey"], r["gid"], r["line"], r["op_name"]),
        )
        sub_clusters = []  # list of [sum_lon, sum_lat, count, list_of_recs]
        for r in recs:
            placed = False
            for cl in sub_clusters:
                cx = cl[0] / cl[2]
                cy = cl[1] / cl[2]
                if dist_m(r["lon"], r["lat"], cx, cy) <= STATION_CLUSTER_M and all(
                    dist_m(r["lon"], r["lat"], m["lon"], m["lat"]) <= STATION_MAX_DIAM_M for m in cl[3]
                ):
                    cl[0] += r["lon"]
                    cl[1] += r["lat"]
                    cl[2] += 1
                    cl[3].append(r)
                    placed = True
                    break
            if not placed:
                sub_clusters.append([r["lon"], r["lat"], 1, [r]])
        for cl in sub_clusters:
            clusters.append((st_name, cl[3]))

    # Slice each cluster into disjoint atomic time intervals, attributing events per contiguous operating run
    station_features = []
    for st_name, recs in clusters:
        boundaries = {MIN_TIMELINE_YEAR, MAX_DATA_YEAR + 2}
        for r in recs:
            s_clamped = max(MIN_TIMELINE_YEAR, r["sy"])
            if s_clamped <= MAX_DATA_YEAR + 1:
                boundaries.add(s_clamped)
            if r["ey"] < 9999:
                e_next = r["ey"] + 1
                if MIN_TIMELINE_YEAR <= e_next <= MAX_DATA_YEAR + 2:
                    boundaries.add(e_next)
        pts = sorted(boundaries)

        merged_slices = []
        for i in range(len(pts) - 1):
            a = pts[i]
            b = pts[i + 1] - 1
            if a > b:
                continue
            active = [r for r in recs if r["sy"] <= a and r["ey"] >= a]
            if not active:
                continue
            slice_ey = 9999 if (b >= MAX_DATA_YEAR + 1 and any(r["ey"] == 9999 for r in active)) else b

            cats_sorted = sorted({r["cat"] for r in active})
            line_pairs = {}
            op_pairs = {}
            for r in active:
                if r["line"]:
                    prev_c = line_pairs.get(r["line"])
                    if prev_c is None or r["cat"] < prev_c:
                        line_pairs[r["line"]] = r["cat"]
                if r["op_name"]:
                    prev_c = op_pairs.get(r["op_name"])
                    if prev_c is None or r["cat"] < prev_c:
                        op_pairs[r["op_name"]] = r["cat"]

            lines_sorted = [ln for ln, _ in sorted(line_pairs.items(), key=lambda kv: (kv[1], kv[0]))]
            ops_sorted = [opn for opn, _ in sorted(op_pairs.items(), key=lambda kv: (kv[1], kv[0]))]
            # Deterministic coordinate average independent of float accumulation order
            active_sorted = sorted(active, key=lambda r: (r["lon"], r["lat"], r["gid"], r["line"]))
            lon = round(math.fsum(r["lon"] for r in active_sorted) / len(active_sorted), 5)
            lat = round(math.fsum(r["lat"] for r in active_sorted) / len(active_sorted), 5)

            sig = (tuple(cats_sorted), tuple(lines_sorted), tuple(ops_sorted), lon, lat)
            if merged_slices and merged_slices[-1]["sig"] == sig and merged_slices[-1]["ey"] + 1 == a:
                merged_slices[-1]["ey"] = slice_ey
                merged_slices[-1]["recs"].extend(active)
            else:
                merged_slices.append(
                    {
                        "sig": sig,
                        "sy": a,
                        "ey": slice_ey,
                        "lon": lon,
                        "lat": lat,
                        "cats": cats_sorted,
                        "lines": lines_sorted,
                        "ops": ops_sorted,
                        "recs": list(active),
                    }
                )

        # Group merged_slices into contiguous operating runs (separated by suspension/closure gaps)
        runs = []
        for sl in merged_slices:
            if runs and runs[-1][-1]["ey"] < 9999 and runs[-1][-1]["ey"] + 1 == sl["sy"]:
                runs[-1].append(sl)
            else:
                runs.append([sl])

        for run_slices in runs:
            run_recs = [r for sl in run_slices for r in sl["recs"]]
            run_sy = run_slices[0]["sy"]
            run_ey = run_slices[-1]["ey"]
            valid_opens = [r["open_yr"] for r in run_recs if r["open_yr"] is not None]
            # If this run started after a prior gap (reopened), use its own records' open year or run_sy
            run_open = min(valid_opens) if valid_opens else None
            if len(runs) > 1 and run_slices is not runs[0]:
                run_open = run_sy

            station_ab = None
            renamed_to = None
            renamed_yr = None
            # Only attribute closure/rename when strictly inside dataset window (< MAX_DATA_YEAR)
            if run_ey < MAX_DATA_YEAR:
                next_yr = run_ey + 1
                ending_recs = [r for r in run_recs if r["ey"] == run_ey]
                continued_via_gid = False
                for r in ending_recs:
                    if not r["gid"]:
                        continue
                    for other in by_gid[r["gid"]]:
                        if other["sy"] <= next_yr <= other["ey"]:
                            continued_via_gid = True
                            if other["name"] != st_name:
                                cand_ry = max(other["sy"], next_yr)
                                if renamed_yr is None or cand_ry < renamed_yr:
                                    renamed_to = other["name"]
                                    renamed_yr = cand_ry
                if not continued_via_gid:
                    mean_lon = math.fsum(r["lon"] for r in ending_recs) / len(ending_recs)
                    mean_lat = math.fsum(r["lat"] for r in ending_recs) / len(ending_recs)
                    if not has_related_nearby_active_after(ending_recs, mean_lon, mean_lat, run_ey):
                        station_ab = next_yr

            for sl in run_slices:
                props = {
                    "s": st_name,
                    "c": sl["cats"][0],
                    "n": len(sl["lines"]) or 1,
                    "l": " ／ ".join(sl["lines"]),
                    "o": " ／ ".join(sl["ops"]),
                    "sy": sl["sy"],
                    "ey": sl["ey"],
                }
                for c in sl["cats"]:
                    props[f"c{c}"] = 1
                if run_open is not None:
                    props["op"] = run_open
                if station_ab is not None:
                    props["ab"] = station_ab
                if renamed_to is not None and renamed_yr is not None:
                    props["rn"] = renamed_to
                    props["ry"] = renamed_yr
                station_features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [sl["lon"], sl["lat"]]},
                        "properties": props,
                    }
                )

    return station_features, len(clusters), valid_count


def write_geojson_atomic(path, features):
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(
                {"type": "FeatureCollection", "features": features},
                f,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def main():
    t0 = time.time()
    download_n05()

    with zipfile.ZipFile(ZIP_PATH) as zf:
        rs_raw = json.loads(zf.read(f"N05-{N05_VER}_GML/UTF-8/N05-{N05_VER}_RailroadSection2.geojson"))
        st_raw = json.loads(zf.read(f"N05-{N05_VER}_GML/UTF-8/N05-{N05_VER}_Station2.geojson"))

    # 1. Parse all 1990..2025 railway snapshots (1990-ended snapshots retained solely to extract 1991 closures)
    rs_records = []
    for feat in rs_raw["features"]:
        geom = feat.get("geometry") or {}
        if geom.get("type") != "LineString":
            continue
        coords = round_coords(geom.get("coordinates") or [])
        if len(coords) < 2:
            continue
        pr = feat.get("properties") or {}
        ey = parse_year(pr.get("N05_005e"), None)
        if ey is None or ey < MIN_TIMELINE_YEAR - 1:
            continue
        op = parse_year(pr.get("N05_004"), None)
        sy = parse_year(pr.get("N05_005b"), None)
        if sy is None:
            sy = max(1950, op) if op is not None else 1950
        if sy > ey:
            continue

        biz = str(pr.get("N05_001") or "").strip()
        line_name = str(pr.get("N05_002") or "").strip()
        operator = str(pr.get("N05_003") or "").strip()
        gid = str(pr.get("N05_006") or "").strip()
        raw_other = str(pr.get("N05_010") or "").strip()
        other_gids = [tok.strip() for tok in raw_other.replace("、", ",").split(",") if tok.strip()] if raw_other else []
        cat = classify_railway(biz, operator)
        kind_lbl = kind_label_for(biz, operator)
        rs_records.append(
            {
                "coords": coords,
                "c": cat,
                "l": line_name,
                "o": operator,
                "k": kind_lbl,
                "gid": gid,
                "other_gids": other_gids,
                "op": op,
                "sy": sy,
                "ey": ey,
                "ab": None,
                "pa": None,
            }
        )

    # 2. Extract genuine post-1991 abandoned track segments (including 1991 closures from ey==1990)
    abandoned_features = build_abandoned_tracks(rs_records)

    # 3. Emit active railway features overlapping [MIN_TIMELINE_YEAR, 9999]
    rail_features = []
    cat_counts = defaultdict(int)
    ab_cnt = pa_cnt = 0
    for rec in rs_records:
        if rec["ey"] < MIN_TIMELINE_YEAR:
            continue
        cat_counts[rec["c"]] += 1
        props = {
            "c": rec["c"],
            "l": rec["l"],
            "o": rec["o"],
            "k": rec["k"],
            "sy": rec["sy"],
            "ey": rec["ey"],
        }
        if rec["op"] is not None:
            props["op"] = rec["op"]
        if rec["ab"] is not None:
            props["ab"] = rec["ab"]
            ab_cnt += 1
        if rec["pa"] is not None:
            props["pa"] = rec["pa"]
            pa_cnt += 1
        rail_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": rec["coords"]},
                "properties": props,
            }
        )

    # 4. Build deduplicated atomic time-slice stations
    station_features, cluster_cnt, raw_st_cnt = build_station_slices(st_raw)

    for out_path, feats in (
        (OUT_RAILWAYS, rail_features),
        (OUT_ABANDONED, abandoned_features),
        (OUT_STATIONS, station_features),
    ):
        write_geojson_atomic(out_path, feats)

    r_mib = os.path.getsize(OUT_RAILWAYS) / 1024 / 1024
    a_mib = os.path.getsize(OUT_ABANDONED) / 1024 / 1024
    s_mib = os.path.getsize(OUT_STATIONS) / 1024 / 1024
    reopen_cnt = sum(1 for f in abandoned_features if "re" in f["properties"])
    print(
        f"Done in {time.time()-t0:.1f}s!\n"
        f"  Railways (1991-2025): {len(rail_features):,} snapshots ({r_mib:.2f} MiB) | cats={dict(sorted(cat_counts.items()))} | full_ab={ab_cnt}, partial_pa={pa_cnt}\n"
        f"  Abandoned (>=0.4km):  {len(abandoned_features):,} genuine abandoned segments ({a_mib:.2f} MiB, reopened_splits={reopen_cnt})\n"
        f"  Stations (1991-2025): {raw_st_cnt:,} raw -> {cluster_cnt:,} clusters -> {len(station_features):,} atomic slices ({s_mib:.2f} MiB)",
        flush=True,
    )


if __name__ == "__main__":
    main()
