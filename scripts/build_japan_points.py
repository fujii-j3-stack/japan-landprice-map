import json
import os
import zipfile

RAW_DIR = r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data\raw"
PROC_DIR = r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data\processed"
PUB_DATA_DIR = r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\public\data"
os.makedirs(PROC_DIR, exist_ok=True)
os.makedirs(PUB_DATA_DIR, exist_ok=True)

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

compact = []
features = []
prices = []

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
        p = round(yen / 1000, 1)
        rate = parse_float(pr.get("L01_009"))
        r_val = round(rate, 1) if rate is not None else None
        addr = clean_str(pr.get("L01_025"))
        station = clean_str(pr.get("L01_048"))
        dist = parse_float(pr.get("L01_050"))
        zoning = clean_str(pr.get("L01_051"))
        use = classify_use(pr.get("L01_002"), pr.get("L01_028"))

        compact.append([lon_r, lat_r, p, r_val])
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
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon_r, lat_r]}, "properties": props})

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
        p = round(yen / 1000, 1)
        rate = parse_float(pr.get("L02_007"))
        r_val = round(rate, 1) if rate is not None else None
        addr = clean_str(pr.get("L02_022"))
        station = clean_str(pr.get("L02_045"))
        dist = parse_float(pr.get("L02_046"))
        zoning = clean_str(pr.get("L02_047"))
        use = classify_use(pr.get("L02_001"), pr.get("L02_025"))

        compact.append([lon_r, lat_r, p, r_val])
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
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon_r, lat_r]}, "properties": props})

prices.sort()
print(f"Total nationwide points: {len(compact):,}")
print(f"Price (thousand yen/m2): min={prices[0]}, p10={prices[int(len(prices)*0.1)]}, p25={prices[int(len(prices)*0.25)]}, median={prices[len(prices)//2]}, p75={prices[int(len(prices)*0.75)]}, p90={prices[int(len(prices)*0.9)]}, max={prices[-1]}")

compact_path = os.path.join(PROC_DIR, "japan_points_compact.json")
with open(compact_path, "w", encoding="utf-8") as f:
    json.dump(compact, f, separators=(",", ":"))
print(f"Wrote {compact_path} ({os.path.getsize(compact_path)/1024/1024:.2f} MB)")

pub_path = os.path.join(PUB_DATA_DIR, "japan_points.geojson")
with open(pub_path, "w", encoding="utf-8") as f:
    json.dump({"type": "FeatureCollection", "features": features}, f, ensure_ascii=False, separators=(",", ":"))
print(f"Wrote {pub_path} ({os.path.getsize(pub_path)/1024/1024:.2f} MB)")
