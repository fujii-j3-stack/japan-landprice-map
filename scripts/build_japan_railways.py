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


def download_n05():
    if os.path.exists(ZIP_PATH) and os.path.getsize(ZIP_PATH) > 10_000_000:
        mb = os.path.getsize(ZIP_PATH) / 1024 / 1024
        print(f"[CACHED] {ZIP_PATH} ({mb:.2f} MB)", flush=True)
        return
    print(f"Downloading {N05_URL} ...", flush=True)
    tmp_path = ZIP_PATH + ".part"
    req = urllib.request.Request(N05_URL, headers=HEADERS)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp, open(tmp_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
            os.replace(tmp_path, ZIP_PATH)
            mb = os.path.getsize(ZIP_PATH) / 1024 / 1024
            print(f"[OK] Downloaded {ZIP_PATH} ({mb:.2f} MB)", flush=True)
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
        p = [round(float(pt[0]), 5), round(float(pt[1]), 5)]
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


def build_abandoned_tracks(rs_records):
    """For every line snapshot ending in 1990..MAX_DATA_YEAR, subtract parts covered by any active line
    in year (ey + 1) to extract estimated abandoned track segments (>= MIN_ABANDONED_KM) while avoiding
    false positives from operator transfers (e.g. Eidan -> Tokyo Metro, JR -> 3rd sector) and line extensions.
    """
    grid_cache = {}

    def get_active_grid(yr):
        g = grid_cache.get(yr)
        if g is not None:
            return g
        g = defaultdict(list)
        for rec in rs_records:
            if rec["sy"] <= yr <= rec["ey"]:
                for x, y in sample_polyline(rec["coords"]):
                    g[(int(x / GRID_CELL_DEG), int(y / GRID_CELL_DEG))].append((x, y))
        grid_cache[yr] = g
        return g

    def is_near_active(x, y, grid):
        cx, cy = int(x / GRID_CELL_DEG), int(y / GRID_CELL_DEG)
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

    abandoned_features = []
    # Index active snapshots by N05_006 (line group ID) to distinguish full closure vs partial closure accurately
    by_gid = defaultdict(list)
    for rec in rs_records:
        if rec["gid"]:
            by_gid[rec["gid"]].append(rec)

    for rec in rs_records:
        ey = rec["ey"]
        # Include ey == MIN_TIMELINE_YEAR - 1 (1990) so lines closed in 1991 (ab=1991) are also extracted
        if not (MIN_TIMELINE_YEAR - 1 <= ey < 9999):
            continue
        coords = rec["coords"]
        total_km = seg_len_km(coords)
        if total_km <= 0.0:
            continue

        grid_next = get_active_grid(ey + 1)
        runs = []
        cur = []
        for i in range(len(coords) - 1):
            a, b = coords[i], coords[i + 1]
            mx = (a[0] + b[0]) * 0.5
            my = (a[1] + b[1]) * 0.5
            if not is_near_active(mx, my, grid_next):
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

        # Compute surviving length against ALL unmatched runs (before the 400m display filter)
        unmatched_km = sum(seg_len_km(r) for r in runs)
        surviving_km = max(0.0, total_km - unmatched_km)
        ab_year = ey + 1
        same_gid_continues = bool(
            rec["gid"]
            and any(
                other is not rec and other["sy"] <= ab_year <= other["ey"]
                for other in by_gid[rec["gid"]]
            )
        )
        # Full closure ONLY when the same N05_006 line does NOT continue next year AND no meaningful section survives
        if not same_gid_continues and surviving_km < MIN_ABANDONED_KM:
            rec["ab"] = ab_year
        else:
            rec["pa"] = ab_year

        for rcoords in kept:
            props = {
                "c": rec["c"],
                "l": rec["l"],
                "o": rec["o"],
                "k": rec["k"],
                "ab": ab_year,
            }
            if rec["op"] is not None:
                props["op"] = rec["op"]
            abandoned_features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": rcoords},
                    "properties": props,
                }
            )

    return abandoned_features


def build_station_slices(st_raw):
    """Aggregate Station2 point records into spatially clustered, non-overlapping atomic time-slices
    over [1991, 9999] so every station renders as exactly one clean marker per year with accurate
    era-specific lines, operators, opening year, rename target (if renamed), and genuine abolition year.
    """
    all_recs = []
    by_name = defaultdict(list)
    by_gid = defaultdict(list)
    # Spatial grid of all station records (for detecting operator-transfer continuity with a new N05_006)
    st_grid = defaultdict(list)
    valid_count = 0

    for feat in st_raw["features"]:
        geom = feat.get("geometry") or {}
        if geom.get("type") != "Point":
            continue
        coords = geom.get("coordinates") or []
        if len(coords) < 2:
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
        lon = float(coords[0])
        lat = float(coords[1])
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
        by_name[st_name].append(rec)
        if gid:
            by_gid[gid].append(rec)
        st_grid[(int(lon / GRID_CELL_DEG), int(lat / GRID_CELL_DEG))].append(rec)
        valid_count += 1

    # Helper: check whether any station record continues operating within 150m in the immediately following year
    def has_nearby_active_after(lon, lat, yr, radius_m=150.0):
        cx, cy = int(lon / GRID_CELL_DEG), int(lat / GRID_CELL_DEG)
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        r2 = radius_m * radius_m
        next_yr = yr + 1
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in st_grid.get((cx + dx, cy + dy), ()):
                    if other["sy"] <= next_yr <= other["ey"]:
                        dmx = (lon - other["lon"]) * 111320.0 * cos_lat
                        dmy = (lat - other["lat"]) * 110574.0
                        if dmx * dmx + dmy * dmy <= r2:
                            return True
        return False

    # Spatial clustering within each station name (400m radius)
    clusters = []
    r2_thresh = STATION_CLUSTER_M * STATION_CLUSTER_M
    for st_name, recs in by_name.items():
        sub_clusters = []  # list of [sum_lon, sum_lat, count, list_of_recs]
        for r in recs:
            placed = False
            for cl in sub_clusters:
                cx = cl[0] / cl[2]
                cy = cl[1] / cl[2]
                cos_lat = max(0.2, math.cos(math.radians(cy)))
                dmx = (r["lon"] - cx) * 111320.0 * cos_lat
                dmy = (r["lat"] - cy) * 110574.0
                if dmx * dmx + dmy * dmy <= r2_thresh:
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

    # Slice each cluster into disjoint atomic time intervals within [MIN_TIMELINE_YEAR, 9999]
    station_features = []
    for st_name, recs in clusters:
        valid_opens = [r["open_yr"] for r in recs if r["open_yr"] is not None]
        earliest_open = min(valid_opens) if valid_opens else None
        max_end = max(r["ey"] for r in recs)

        # Determine genuine closure vs station rename / operator transfer using N05_006 + spatial continuity
        station_ab = None
        renamed_to = None
        renamed_yr = None
        if max_end < 9999:
            next_yr = max_end + 1
            continued_via_gid = False
            for r in recs:
                if not r["gid"]:
                    continue
                for other in by_gid[r["gid"]]:
                    if other["sy"] <= next_yr <= other["ey"]:
                        continued_via_gid = True
                        if other["name"] != st_name and (renamed_yr is None or other["sy"] < renamed_yr):
                            renamed_to = other["name"]
                            renamed_yr = other["sy"]
            if not continued_via_gid:
                mean_lon = sum(r["lon"] for r in recs) / len(recs)
                mean_lat = sum(r["lat"] for r in recs) / len(recs)
                if not has_nearby_active_after(mean_lon, mean_lat, max_end):
                    station_ab = max_end + 1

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
            # If every active record is ongoing (9999) and this slice reaches the top boundary, mark ey=9999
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
            lon = round(sum(r["lon"] for r in active) / len(active), 5)
            lat = round(sum(r["lat"] for r in active) / len(active), 5)

            sig = (tuple(cats_sorted), tuple(lines_sorted), tuple(ops_sorted), lon, lat)
            if merged_slices and merged_slices[-1]["sig"] == sig and merged_slices[-1]["ey"] + 1 == a:
                merged_slices[-1]["ey"] = slice_ey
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
                    }
                )

        for sl in merged_slices:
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
            if earliest_open is not None:
                props["op"] = earliest_open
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
        if rec["pa"] is not None:
            props["pa"] = rec["pa"]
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
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(
                {"type": "FeatureCollection", "features": feats},
                f,
                ensure_ascii=False,
                separators=(",", ":"),
            )

    r_mb = os.path.getsize(OUT_RAILWAYS) / 1024 / 1024
    a_mb = os.path.getsize(OUT_ABANDONED) / 1024 / 1024
    s_mb = os.path.getsize(OUT_STATIONS) / 1024 / 1024
    print(
        f"Done in {time.time()-t0:.1f}s!\n"
        f"  Railways (1991-2025): {len(rail_features):,} snapshots ({r_mb:.2f} MB) | cats={dict(sorted(cat_counts.items()))}\n"
        f"  Abandoned (>=0.4km):  {len(abandoned_features):,} genuine abandoned segments ({a_mb:.2f} MB)\n"
        f"  Stations (1991-2025): {raw_st_cnt:,} raw -> {cluster_cnt:,} clusters -> {len(station_features):,} atomic slices ({s_mb:.2f} MB)",
        flush=True,
    )


if __name__ == "__main__":
    main()
