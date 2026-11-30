import json
import math
import os
import time
import osmium

POINTS_FILE = r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data\processed\japan_points_compact.json"
OSM_FILE = r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data\raw\japan-latest.osm.pbf"
CHUNKS_DIR = r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data\chunks"

TARGET_HIGHWAYS = {
    "trunk", "primary", "secondary", "tertiary",
    "unclassified", "residential", "living_street",
}

BIN_DEG = 0.025  # ~2.5km
MAX_DIST_KM = 1.6
K_NEAREST = 8
CHUNK_Z = 8

def lon2tile(lon, z):
    return int(((lon + 180.0) / 360.0) * (1 << z))

def lat2tile(lat, z):
    rad = math.radians(lat)
    return int(((1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0) * (1 << z))

# Load & index 47,021 nationwide points
print("Loading nationwide land price points...", flush=True)
with open(POINTS_FILE, "r", encoding="utf-8") as f:
    pts = json.load(f)

bins = {}
for lon, lat, p, r in pts:
    if p <= 0:
        continue
    bx = int(lon / BIN_DEG)
    by = int(lat / BIN_DEG)
    bins.setdefault((bx, by), []).append((lon, lat, math.log(p), r))

print(f"Indexed {len(pts):,} points into {len(bins):,} spatial bins.", flush=True)

def interpolate(lon, lat):
    bx0 = int(lon / BIN_DEG)
    by0 = int(lat / BIN_DEG)
    cos_lat = math.cos(math.radians(lat))
    cands = []
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            lst = bins.get((bx0 + dx, by0 + dy))
            if not lst:
                continue
            for plon, plat, logp, rate in lst:
                dkm_x = (lon - plon) * 111.32 * cos_lat
                dkm_y = (lat - plat) * 110.57
                d2 = dkm_x * dkm_x + dkm_y * dkm_y
                if d2 <= 9.0:
                    cands.append((d2, logp, rate))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    if cands[0][0] > MAX_DIST_KM * MAX_DIST_KM:
        return None
    top = cands[:K_NEAREST]
    w_sum = 0.0
    lp_sum = 0.0
    r_w_sum = 0.0
    r_sum = 0.0
    for d2, logp, rate in top:
        w = 1.0 / (d2 + 0.015)
        w_sum += w
        lp_sum += w * logp
        if rate is not None:
            r_w_sum += w
            r_sum += w * rate
    return round(math.exp(lp_sum / w_sum)), (round(r_sum / r_w_sum, 1) if r_w_sum > 0 else 0.0)

# Prepare output chunks directory
if os.path.exists(CHUNKS_DIR):
    for fn in os.listdir(CHUNKS_DIR):
        os.remove(os.path.join(CHUNKS_DIR, fn))
os.makedirs(CHUNKS_DIR, exist_ok=True)

open_files = {}
def get_chunk_file(tx, ty):
    key = (tx, ty)
    fh = open_files.get(key)
    if fh is None:
        if len(open_files) >= 128:
            # Flush & close oldest to keep FD count small
            k0, f0 = next(iter(open_files.items()))
            f0.close()
            del open_files[k0]
        path = os.path.join(CHUNKS_DIR, f"z{CHUNK_Z}_{tx}_{ty}.ndjson")
        fh = open(path, "a", encoding="utf-8", buffering=65536)
        open_files[key] = fh
    return fh

class RoadExtractor(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.seen_highways = 0
        self.kept = 0
        self.t0 = time.time()

    def way(self, w):
        hw = w.tags.get("highway")
        if hw not in TARGET_HIGHWAYS:
            return
        self.seen_highways += 1
        if self.seen_highways % 500000 == 0:
            elapsed = time.time() - self.t0
            print(f"  scanned {self.seen_highways:,} roads -> kept {self.kept:,} ({elapsed:.1f}s)", flush=True)

        coords = []
        for n in w.nodes:
            if n.location.valid():
                coords.append([round(n.location.lon, 5), round(n.location.lat, 5)])
        if len(coords) < 2:
            return

        mid = coords[len(coords) // 2]
        est = interpolate(mid[0], mid[1])
        if est is None:
            return
        p, r = est

        # Assign to all z8 tiles overlapped by this road's bounding box
        lons = [c[0] for c in coords]
        lats = [c[1] for c in coords]
        x0, x1 = lon2tile(min(lons), CHUNK_Z), lon2tile(max(lons), CHUNK_Z)
        y0, y1 = lat2tile(max(lats), CHUNK_Z), lat2tile(min(lats), CHUNK_Z)

        line = json.dumps(
            {"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords}, "properties": {"p": p, "r": r}},
            separators=(",", ":"),
        ) + "\n"

        for tx in range(x0, x1 + 1):
            for ty in range(y0, y1 + 1):
                get_chunk_file(tx, ty).write(line)
        self.kept += 1

print(f"Extracting & pricing roads from {OSM_FILE}...", flush=True)
handler = RoadExtractor()
handler.apply_file(OSM_FILE, locations=True, idx="flex_mem")

for fh in open_files.values():
    fh.close()

elapsed = time.time() - handler.t0
chunk_files = [f for f in os.listdir(CHUNKS_DIR) if f.endswith(".ndjson")]
total_mb = sum(os.path.getsize(os.path.join(CHUNKS_DIR, f)) for f in chunk_files) / 1024 / 1024
print(f"Done in {elapsed:.1f}s! Scanned {handler.seen_highways:,} roads -> kept {handler.kept:,} in {len(chunk_files)} z8 chunks ({total_mb:.1f} MB)", flush=True)
