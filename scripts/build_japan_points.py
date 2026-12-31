import json
import math
import os
import zipfile
from collections import Counter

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
    # Prioritize official MLIT L01_002 / L02_001 land-use division codes:
    # 000=住宅地, 003=宅地見込地, 005=商業地, 009=工業地, 013=現況林地 (L01), 020=林地 (L02, excluded)
    c = str(code or "").strip()
    if c == "000":
        return "住宅"
    if c == "005":
        return "商業"
    if c == "009":
        return "工業"
    if c in ("003", "013", "020"):
        return "その他"
    # Fallback to text only when official code is missing/unrecognized
    t = str(text or "")
    if "住宅" in t or "住居" in t:
        return "住宅"
    if "商業" in t or "店舗" in t or "事務所" in t:
        return "商業"
    if "工業" in t or "工場" in t or "倉庫" in t:
        return "工業"
    return "その他"


def clean_str(v):
    if v is None:
        return ""
    s = str(v).replace("\u3000", " ").strip()
    return "" if s == "_" else s


def parse_float(v):
    try:
        val = float(v)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def yen_to_k(yen):
    """Convert yen/m2 to thousand-yen/m2 preserving exact 1-yen precision."""
    v = round(yen / 1000.0, 3)
    return int(v) if v == int(v) else v


def fmt_k(yen):
    """Format yen/m2 as compact thousand-yen/m2 string preserving 1-yen precision."""
    v = round(yen / 1000.0, 3)
    if v == int(v):
        return str(int(v))
    return f"{v:.3f}".rstrip("0").rstrip(".")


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
        yen_to_k(vals[idx]) if vals[idx] > 0 else None
        for idx in MILESTONE_IDXS
    ]
    return hy, h_str, milestones


def valid_japan_coords(lon, lat):
    return (
        lon is not None
        and lat is not None
        and 120.0 <= lon <= 155.0
        and 20.0 <= lat <= 48.0
    )


def write_json_atomic(path, obj, ensure_ascii=True):
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=ensure_ascii, separators=(",", ":"))
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def main():
    compact = []
    features = []
    prices = []
    milestone_counts = [0] * len(MILESTONE_YEARS)
    use_counts = Counter()
    excluded_forestry = 0
    omitted_yoy = 0

    # 1. L01-26 (全国 地価公示)
    with zipfile.ZipFile(os.path.join(RAW_DIR, "L01-26_nationwide.zip")) as zf:
        gj = json.loads(zf.read("L01-26_GML/L01-26.geojson").decode("utf-8"))
        for f in gj["features"]:
            pr = f["properties"]
            yen = parse_float(pr.get("L01_008"))
            if not yen or yen <= 0:
                continue
            coords = f["geometry"]["coordinates"]
            lon, lat = parse_float(coords[0]), parse_float(coords[1])
            if not valid_japan_coords(lon, lat):
                continue
            lon_r, lat_r = round(lon, 5), round(lat, 5)
            p = yen_to_k(yen)
            prev_yen = parse_float(pr.get("L01_104"))
            rate = parse_float(pr.get("L01_009"))
            if prev_yen is not None and prev_yen > 0 and rate is not None:
                r_val = round(rate, 1)
            else:
                r_val = None
                omitted_yoy += 1
            addr = clean_str(pr.get("L01_025"))
            station = clean_str(pr.get("L01_048"))
            dist = parse_float(pr.get("L01_050"))
            zoning = clean_str(pr.get("L01_051"))
            use = classify_use(pr.get("L01_002"), pr.get("L01_028"))
            use_counts[use] += 1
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
            use_code = str(pr.get("L02_001") or "").strip()
            muni_code = str(pr.get("L02_020") or "").strip()
            # Exclude MLIT L02 forestry points (code 020 / xx900): priced in yen/10a (1000x larger than yen/m2)
            if use_code == "020" or muni_code.endswith("900"):
                excluded_forestry += 1
                continue
            yen = parse_float(pr.get("L02_006"))
            if not yen or yen <= 0:
                continue
            coords = f["geometry"]["coordinates"]
            lon, lat = parse_float(coords[0]), parse_float(coords[1])
            if not valid_japan_coords(lon, lat):
                continue
            lon_r, lat_r = round(lon, 5), round(lat, 5)
            p = yen_to_k(yen)
            prev_yen = parse_float(pr.get("L02_098"))
            rate = parse_float(pr.get("L02_007"))
            if prev_yen is not None and prev_yen > 0 and rate is not None:
                r_val = round(rate, 1)
            else:
                r_val = None
                omitted_yoy += 1
            addr = clean_str(pr.get("L02_022"))
            station = clean_str(pr.get("L02_045"))
            dist = parse_float(pr.get("L02_046"))
            zoning = clean_str(pr.get("L02_047"))
            use = classify_use(use_code, pr.get("L02_025"))
            use_counts[use] += 1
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

    if not compact:
        raise RuntimeError("No valid land price points extracted from L01/L02.")

    prices.sort()
    print(f"Total nationwide points: {len(compact):,} (excluded L02 forestry: {excluded_forestry:,}, omitted YoY w/o prev price: {omitted_yoy:,})")
    print(f"Use distribution: {dict(use_counts)}")
    print(
        f"Price (thousand yen/m2): min={prices[0]}, p10={prices[int(len(prices)*0.1)]}, "
        f"median={prices[len(prices)//2]}, p90={prices[int(len(prices)*0.9)]}, max={prices[-1]}"
    )
    for y, c in zip(MILESTONE_YEARS, milestone_counts):
        print(f"  {y}: {c:,} points ({c / len(compact) * 100:.1f}%)")

    compact_path = os.path.join(PROC_DIR, "japan_points_compact.json")
    write_json_atomic(compact_path, compact, ensure_ascii=True)
    print(f"Wrote {compact_path} ({os.path.getsize(compact_path)/1024/1024:.2f} MB)")

    pts_gj_path = os.path.join(PROC_DIR, "japan_points.geojson")
    write_json_atomic(
        pts_gj_path,
        {"type": "FeatureCollection", "features": features},
        ensure_ascii=False,
    )
    print(f"Wrote {pts_gj_path} ({os.path.getsize(pts_gj_path)/1024/1024:.2f} MB)")


if __name__ == "__main__":
    main()
