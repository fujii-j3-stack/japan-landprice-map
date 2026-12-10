import json
import os
import zipfile

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
RAW_DIR = os.path.join(DATA_ROOT, "raw")
PROC_DIR = os.path.join(DATA_ROOT, "processed")
os.makedirs(PROC_DIR, exist_ok=True)

START_YEAR = 1983
END_YEAR = 2026
NUM_YEARS = END_YEAR - START_YEAR + 1  # 44 (1983..2026)

# Milestone years stored as explicit numeric properties for GPU timeline & rate expressions
MILESTONE_YEARS = [1991, 1996, 2001, 2006, 2011, 2016, 2020, 2021, 2023]
MILESTONE_KEYS = [f"p{str(y)[2:]}" for y in MILESTONE_YEARS]
MILESTONE_IDXS = [y - START_YEAR for y in MILESTONE_YEARS]

L01_HIST_KEYS = [f"L01_{i:03d}" for i in range(62, 62 + NUM_YEARS)]
L02_HIST_KEYS = [f"L02_{i:03d}" for i in range(56, 56 + NUM_YEARS)]


def classify_use(code, text):
    c = str(code or "").strip()
    t = str(text or "")
    if c == "000" or "住宅" in t or "住居" in t:
        return "住宅"
    if c == "005" or "商業" in t or "店舗" in t or "事務所" in t:
        return "商業"
    if c == "007" or "工業" in t or "工場" in t or "倉庫" in t:
        return "工業"
    return "その他"


def clean_str(v):
    if v is None:
        return ""
    s = str(v).replace("\u3000", " ").strip()
    return "" if s == "_" else s


def parse_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fmt_k(yen):
    """Format yen/m2 as compact thousand-yen/m2 string (1 decimal max, strip .0)."""
    v = round(yen / 1000.0, 1)
    if v == int(v):
        return str(int(v))
    return f"{v:.1f}"


def extract_history(pr, hist_keys):
    vals = []
    first_idx = None
    for idx, k in enumerate(hist_keys):
        yen = parse_float(pr.get(k))
        if yen and yen > 0:
            vals.append(yen)
            if first_idx is None:
                first_idx = idx
        else:
            vals.append(0.0)
    if first_idx is None:
        return None, "", [None] * len(MILESTONE_YEARS)
    hy = START_YEAR + first_idx
    h_str = ",".join(fmt_k(v) if v > 0 else "" for v in vals[first_idx:])
    milestones = [
        round(vals[idx] / 1000.0, 1) if vals[idx] > 0 else None
        for idx in MILESTONE_IDXS
    ]
    return hy, h_str, milestones


compact = []
features = []
prices = []
milestone_counts = [0] * len(MILESTONE_YEARS)

# 1. L01-26 (全国 地価公示)
with zipfile.ZipFile(os.path.join(RAW_DIR, "L01-26_nationwide.zip")) as zf:
    gj = json.loads(zf.read("L01-26_GML/L01-26.geojson").decode("utf-8"))
    for f in gj["features"]:
        pr = f["properties"]
        yen = parse_float(pr.get("L01_008"))
        if not yen or yen <= 0:
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        lon_r, lat_r = round(lon, 5), round(lat, 5)
        p = round(yen / 1000.0, 1)
        rate = parse_float(pr.get("L01_009"))
        r_val = round(rate, 1) if rate is not None else None
        addr = clean_str(pr.get("L01_025"))
        station = clean_str(pr.get("L01_048"))
        dist = parse_float(pr.get("L01_050"))
        zoning = clean_str(pr.get("L01_051"))
        use = classify_use(pr.get("L01_002"), pr.get("L01_028"))
        hy, h_str, milestones = extract_history(pr, L01_HIST_KEYS)

        compact.append([lon_r, lat_r, p, r_val, milestones])
        prices.append(p)
        props = {"p": p, "t": "地価公示", "u": use, "a": addr}
        if r_val is not None:
            props["r"] = r_val
        if station:
            props["s"] = station
        if dist and dist > 0:
            props["d"] = int(dist)
        if zoning:
            props["z"] = zoning
        if hy is not None and h_str:
            props["hy"] = hy
            props["h"] = h_str
        for i, (mk, mv) in enumerate(zip(MILESTONE_KEYS, milestones)):
            if mv is not None:
                props[mk] = mv
                milestone_counts[i] += 1
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon_r, lat_r]},
                "properties": props,
            }
        )

# 2. L02-26 (全国 都道府県地価調査)
with zipfile.ZipFile(os.path.join(RAW_DIR, "L02-26_nationwide.zip")) as zf:
    gj = json.loads(zf.read("L02-26.geojson").decode("utf-8"))
    for f in gj["features"]:
        pr = f["properties"]
        yen = parse_float(pr.get("L02_006"))
        if not yen or yen <= 0:
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        lon_r, lat_r = round(lon, 5), round(lat, 5)
        p = round(yen / 1000.0, 1)
        rate = parse_float(pr.get("L02_007"))
        r_val = round(rate, 1) if rate is not None else None
        addr = clean_str(pr.get("L02_022"))
        station = clean_str(pr.get("L02_045"))
        dist = parse_float(pr.get("L02_046"))
        zoning = clean_str(pr.get("L02_047"))
        use = classify_use(pr.get("L02_001"), pr.get("L02_025"))
        hy, h_str, milestones = extract_history(pr, L02_HIST_KEYS)

        compact.append([lon_r, lat_r, p, r_val, milestones])
        prices.append(p)
        props = {"p": p, "t": "地価調査", "u": use, "a": addr}
        if r_val is not None:
            props["r"] = r_val
        if station:
            props["s"] = station
        if dist and dist > 0:
            props["d"] = int(dist)
        if zoning:
            props["z"] = zoning
        if hy is not None and h_str:
            props["hy"] = hy
            props["h"] = h_str
        for i, (mk, mv) in enumerate(zip(MILESTONE_KEYS, milestones)):
            if mv is not None:
                props[mk] = mv
                milestone_counts[i] += 1
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon_r, lat_r]},
                "properties": props,
            }
        )

prices.sort()
print(f"Total nationwide points: {len(compact):,}")
print(
    f"Price (thousand yen/m2): min={prices[0]}, p10={prices[int(len(prices)*0.1)]}, "
    f"median={prices[len(prices)//2]}, p90={prices[int(len(prices)*0.9)]}, max={prices[-1]}"
)
for y, c in zip(MILESTONE_YEARS, milestone_counts):
    print(f"  {y}: {c:,} points ({c / len(compact) * 100:.1f}%)")

compact_path = os.path.join(PROC_DIR, "japan_points_compact.json")
with open(compact_path, "w", encoding="utf-8") as f:
    json.dump(compact, f, separators=(",", ":"))
print(f"Wrote {compact_path} ({os.path.getsize(compact_path)/1024/1024:.2f} MB)")

pts_gj_path = os.path.join(PROC_DIR, "japan_points.geojson")
with open(pts_gj_path, "w", encoding="utf-8") as f:
    json.dump({"type": "FeatureCollection", "features": features}, f, ensure_ascii=False, separators=(",", ":"))
print(f"Wrote {pts_gj_path} ({os.path.getsize(pts_gj_path)/1024/1024:.2f} MB)")
