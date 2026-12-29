import json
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

N02_VER = "25"
ZIP_PATH = os.path.join(RAW_DIR, f"N02-{N02_VER}_GML.zip")
N02_URL = f"https://nlftp.mlit.go.jp/ksj/gml/data/N02/N02-{N02_VER}/N02-{N02_VER}_GML.zip"
OUT_RAILWAYS = os.path.join(PROC_DIR, "japan_railways.geojson")
OUT_STATIONS = os.path.join(PROC_DIR, "japan_stations.geojson")

HEADERS = {"User-Agent": "japan-landprice-map/2.0"}

# Operators classified as operator_class=4 (private) in MLIT N02 but universally recognized as Metro/Subway
SUBWAY_OPERATORS = {
    "東京地下鉄",
    "大阪市高速電気軌道",
}

RAIL_KIND_LABELS = {
    "11": "普通鉄道（JR）",
    "12": "普通鉄道",
    "13": "鋼索鉄道（ケーブルカー）",
    "14": "懸垂式モノレール",
    "15": "跨座式モノレール",
    "16": "案内軌条式鉄道",
    "17": "無軌条電車",
    "21": "軌道（路面電車等）",
    "22": "懸垂式モノレール",
    "23": "跨座式モノレール",
    "24": "案内軌条式軌道（新交通）",
    "25": "浮上式鉄道（リニア）",
}


def download_n02():
    if os.path.exists(ZIP_PATH) and os.path.getsize(ZIP_PATH) > 1_000_000:
        mb = os.path.getsize(ZIP_PATH) / 1024 / 1024
        print(f"[CACHED] {ZIP_PATH} ({mb:.2f} MB)", flush=True)
        return
    print(f"Downloading {N02_URL} ...", flush=True)
    tmp_path = ZIP_PATH + ".part"
    req = urllib.request.Request(N02_URL, headers=HEADERS)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp, open(tmp_path, "wb") as f:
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
                raise RuntimeError(f"Failed downloading {N02_URL}: {e}") from e
            time.sleep(1.5 * (attempt + 1))


def classify_railway(c1, c2, operator):
    """Map MLIT N02_001/N02_002/operator into 4 clear display categories:
    1: 新幹線 (Shinkansen)
    2: JR在来線 (JR Conventional)
    3: 地下鉄・公営 (Subway / Public Metro)
    4: 私鉄・第三セクター等 (Private / 3rd sector / Monorail / Tram)
    """
    if c2 == "1":
        return 1
    if c2 == "2":
        return 2
    if c2 == "3" or operator in SUBWAY_OPERATORS:
        return 3
    return 4


def round_coords(coords):
    out = []
    prev = None
    for pt in coords:
        p = [round(float(pt[0]), 5), round(float(pt[1]), 5)]
        if p != prev:
            out.append(p)
            prev = p
    return out


def linestring_midpoint(coords):
    if not coords:
        return None
    if len(coords) == 1:
        return [float(coords[0][0]), float(coords[0][1])]
    # Walk to half of total polyline length
    segs = []
    total = 0.0
    for i in range(len(coords) - 1):
        dx = float(coords[i + 1][0]) - float(coords[i][0])
        dy = float(coords[i + 1][1]) - float(coords[i][1])
        d = (dx * dx + dy * dy) ** 0.5
        segs.append((d, coords[i], coords[i + 1]))
        total += d
    if total == 0.0:
        return [float(coords[0][0]), float(coords[0][1])]
    half = total * 0.5
    acc = 0.0
    for d, a, b in segs:
        if acc + d >= half and d > 0:
            t = (half - acc) / d
            return [
                float(a[0]) + (float(b[0]) - float(a[0])) * t,
                float(a[1]) + (float(b[1]) - float(a[1])) * t,
            ]
        acc += d
    return [float(coords[-1][0]), float(coords[-1][1])]


def merge_contiguous_polylines(segments):
    """Merge LineStrings that share exact endpoints within the same (cat, operator, line, kind) group.
    Prevents geojson-vt from dropping short station-to-station segments at wide zooms (z5-z6).
    """
    chains = [list(seg) for seg in segments if len(seg) >= 2]
    if len(chains) <= 1:
        return chains

    endpoint_map = defaultdict(set)

    def pt_key(pt):
        return (pt[0], pt[1])

    def register(idx):
        c = chains[idx]
        endpoint_map[pt_key(c[0])].add(idx)
        endpoint_map[pt_key(c[-1])].add(idx)

    def unregister(idx):
        c = chains[idx]
        endpoint_map[pt_key(c[0])].discard(idx)
        endpoint_map[pt_key(c[-1])].discard(idx)

    for i in range(len(chains)):
        register(i)

    active = [True] * len(chains)
    for i in range(len(chains)):
        if not active[i]:
            continue
        merged = True
        while merged:
            merged = False
            c = chains[i]
            # Avoid turning closed loops into weird self-joins
            if c[0] == c[-1]:
                break
            for end_is_tail in (True, False):
                ep = pt_key(c[-1] if end_is_tail else c[0])
                candidates = [j for j in endpoint_map[ep] if j != i and active[j]]
                if not candidates:
                    continue
                j = candidates[0]
                other = chains[j]
                unregister(i)
                unregister(j)
                if end_is_tail:
                    if pt_key(other[0]) == ep:
                        chains[i] = c + other[1:]
                    else:
                        chains[i] = c + list(reversed(other[:-1]))
                else:
                    if pt_key(other[-1]) == ep:
                        chains[i] = other[:-1] + c
                    else:
                        chains[i] = list(reversed(other[1:])) + c
                active[j] = False
                register(i)
                merged = True
                break

    return [chains[i] for i in range(len(chains)) if active[i]]


def main():
    t0 = time.time()
    download_n02()

    with zipfile.ZipFile(ZIP_PATH) as zf:
        rs_raw = json.loads(zf.read(f"N02-{N02_VER}_GML/UTF-8/N02-{N02_VER}_RailroadSection.geojson"))
        st_raw = json.loads(zf.read(f"N02-{N02_VER}_GML/UTF-8/N02-{N02_VER}_Station.geojson"))

    # 1. Process & merge contiguous railway sections by (cat, operator, line_name, kind_lbl)
    grouped_segs = defaultdict(list)
    raw_seg_count = 0
    for feat in rs_raw["features"]:
        geom = feat.get("geometry") or {}
        if geom.get("type") != "LineString":
            continue
        coords = round_coords(geom.get("coordinates") or [])
        if len(coords) < 2:
            continue
        pr = feat.get("properties") or {}
        c1 = str(pr.get("N02_001") or "").strip()
        c2 = str(pr.get("N02_002") or "").strip()
        line_name = str(pr.get("N02_003") or "").strip()
        operator = str(pr.get("N02_004") or "").strip()
        cat = classify_railway(c1, c2, operator)
        kind_lbl = "新幹線" if cat == 1 else RAIL_KIND_LABELS.get(c1, "鉄道")
        grouped_segs[(cat, operator, line_name, kind_lbl)].append(coords)
        raw_seg_count += 1

    rail_features = []
    cat_counts = defaultdict(int)
    for (cat, operator, line_name, kind_lbl), segs in grouped_segs.items():
        merged_lines = merge_contiguous_polylines(segs)
        for coords in merged_lines:
            cat_counts[cat] += 1
            rail_features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": coords},
                    "properties": {
                        "c": cat,
                        "l": line_name,
                        "o": operator,
                        "k": kind_lbl,
                    },
                }
            )

    # 2. Aggregate station segments by (group_code, station_name) into deduplicated station points
    groups = {}
    for feat in st_raw["features"]:
        geom = feat.get("geometry") or {}
        if geom.get("type") != "LineString":
            continue
        mid = linestring_midpoint(geom.get("coordinates") or [])
        if not mid:
            continue
        pr = feat.get("properties") or {}
        c1 = str(pr.get("N02_001") or "").strip()
        c2 = str(pr.get("N02_002") or "").strip()
        line_name = str(pr.get("N02_003") or "").strip()
        operator = str(pr.get("N02_004") or "").strip()
        st_name = str(pr.get("N02_005") or "").strip()
        st_code = str(pr.get("N02_005c") or "").strip()
        st_group = str(pr.get("N02_005g") or "").strip() or st_code
        if not st_name:
            continue
        cat = classify_railway(c1, c2, operator)
        key = (st_group, st_name) if st_group else (st_name, round(mid[0], 3), round(mid[1], 3))
        g = groups.get(key)
        if g is None:
            g = {
                "name": st_name,
                "pts": [],
                "cats": set(),
                "lines": [],
                "line_seen": set(),
                "ops": [],
                "op_seen": set(),
            }
            groups[key] = g
        g["pts"].append(mid)
        g["cats"].add(cat)
        if line_name and (operator, line_name) not in g["line_seen"]:
            g["line_seen"].add((operator, line_name))
            g["lines"].append((cat, line_name))
        if operator and operator not in g["op_seen"]:
            g["op_seen"].add(operator)
            g["ops"].append((cat, operator))

    station_features = []
    for g in groups.values():
        lon = round(sum(p[0] for p in g["pts"]) / len(g["pts"]), 5)
        lat = round(sum(p[1] for p in g["pts"]) / len(g["pts"]), 5)
        cats_sorted = sorted(g["cats"])
        # Order lines and operators by category priority (Shinkansen -> JR -> Subway -> Private)
        lines_sorted = [ln for _, ln in sorted(g["lines"], key=lambda x: x[0])]
        ops_sorted = [op for _, op in sorted(g["ops"], key=lambda x: x[0])]
        props = {
            "s": g["name"],
            "c": cats_sorted[0],
            "n": len(lines_sorted),
            "l": " ／ ".join(lines_sorted),
            "o": " ／ ".join(ops_sorted),
        }
        for c in cats_sorted:
            props[f"c{c}"] = 1
        station_features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": props,
            }
        )

    with open(OUT_RAILWAYS, "w", encoding="utf-8") as f:
        json.dump(
            {"type": "FeatureCollection", "features": rail_features},
            f,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    with open(OUT_STATIONS, "w", encoding="utf-8") as f:
        json.dump(
            {"type": "FeatureCollection", "features": station_features},
            f,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    r_mb = os.path.getsize(OUT_RAILWAYS) / 1024 / 1024
    s_mb = os.path.getsize(OUT_STATIONS) / 1024 / 1024
    print(
        f"Done in {time.time()-t0:.1f}s!\n"
        f"  Railways: {raw_seg_count:,} raw segments -> {len(rail_features):,} merged polylines ({r_mb:.2f} MB) | cats={dict(sorted(cat_counts.items()))}\n"
        f"  Stations: {len(station_features):,} unique stations ({s_mb:.2f} MB)",
        flush=True,
    )


if __name__ == "__main__":
    main()
