import json
import math
import os
import sys
import time

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
POINTS_FILE = os.path.join(DATA_ROOT, "processed", "japan_points_compact.json")
OSM_FILE = os.path.join(DATA_ROOT, "raw", "japan-latest.osm.pbf")
CHUNKS_DIR = os.path.join(DATA_ROOT, "chunks")

MILESTONE_YEARS = [1991, 1996, 2001, 2006, 2011, 2016, 2020, 2021, 2023]
MILESTONE_KEYS = [f"p{str(y)[2:]}" for y in MILESTONE_YEARS]
NUM_HIST = len(MILESTONE_YEARS)

TARGET_HIGHWAYS = {
    "trunk", "primary", "secondary", "tertiary",
    "unclassified", "residential", "living_street",
}

# Road hierarchy class for zoom-dependent thinning in build_pmtiles.mjs:
#   2 = major arterials (shown from z8+)
#   1 = collector roads (shown from z10+)
#   0 = residential / local roads (shown from z11+)
HIGHWAY_CLASS = {
    "trunk": 2,
    "primary": 2,
    "secondary": 2,
    "tertiary": 1,
    "unclassified": 0,
    "residential": 0,
    "living_street": 0,
}

BIN_DEG = 0.025        # ~2.5km for 2026 price interpolation
MAX_DIST_KM = 1.6
K_NEAREST = 8
HIST_BIN_DEG = 0.05    # ~5km for matched-point historical ratio interpolation
MAX_HIST_DIST_KM = 6.0
K_HIST = 8
RATIO_GRID_SCALE = 500  # 0.002 deg (~180m) cache for smooth ratio field
CHUNK_Z = 8


def lon2tile(lon, z):
    return int(((lon + 180.0) / 360.0) * (1 << z))


def lat2tile(lat, z):
    rad = math.radians(lat)
    return int(((1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0) * (1 << z))


# Load & index 47,021 nationwide points (with historical ratios)
print("Loading nationwide land price points...", flush=True)
with open(POINTS_FILE, "r", encoding="utf-8") as f:
    pts = json.load(f)

bins = {}
hist_bins = {}
for item in pts:
    lon, lat, p, r = item[0], item[1], item[2], item[3]
    milestones = item[4] if len(item) > 4 else [None] * NUM_HIST
    if p <= 0:
        continue
    logp = math.log(p)
    bx = int(lon / BIN_DEG)
    by = int(lat / BIN_DEG)
    bins.setdefault((bx, by), []).append((lon, lat, logp, r))

    log_ratios = [
        math.log(mv / p) if (mv is not None and mv > 0) else None
        for mv in milestones
    ]
    if any(lr is not None for lr in log_ratios):
        hbx = int(lon / HIST_BIN_DEG)
        hby = int(lat / HIST_BIN_DEG)
        hist_bins.setdefault((hbx, hby), []).append((lon, lat, log_ratios))

print(
    f"Indexed {len(pts):,} points into {len(bins):,} price bins and {len(hist_bins):,} history bins.",
    flush=True,
)


def interpolate_current(lon, lat):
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
    return max(1, round(math.exp(lp_sum / w_sum))), (round(r_sum / r_w_sum, 1) if r_w_sum > 0 else 0.0)


ratio_cache = {}
MAX_HIST_D2 = MAX_HIST_DIST_KM * MAX_HIST_DIST_KM


def interpolate_hist_ratios(lon, lat):
    """Return tuple of 9 historical ratios (p_Y / p_2026) using matched-point IDW."""
    gk = (round(lon * RATIO_GRID_SCALE), round(lat * RATIO_GRID_SCALE))
    cached = ratio_cache.get(gk)
    if cached is not None:
        return cached

    qlon = gk[0] / RATIO_GRID_SCALE
    qlat = gk[1] / RATIO_GRID_SCALE
    hbx0 = int(qlon / HIST_BIN_DEG)
    hby0 = int(qlat / HIST_BIN_DEG)
    cos_lat = math.cos(math.radians(qlat))

    cands = []
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            lst = hist_bins.get((hbx0 + dx, hby0 + dy))
            if not lst:
                continue
            for plon, plat, log_ratios in lst:
                dkm_x = (qlon - plon) * 111.32 * cos_lat
                dkm_y = (qlat - plat) * 110.57
                d2 = dkm_x * dkm_x + dkm_y * dkm_y
                if d2 <= MAX_HIST_D2:
                    cands.append((d2, log_ratios))

    if not cands:
        res = (None,) * NUM_HIST
        ratio_cache[gk] = res
        return res

    cands.sort(key=lambda x: x[0])

    # Accumulate top K_HIST matched points independently per milestone year
    cnts = [0] * NUM_HIST
    w_sums = [0.0] * NUM_HIST
    lr_sums = [0.0] * NUM_HIST
    done_years = 0

    for d2, log_ratios in cands:
        w = 1.0 / (d2 + 0.025)
        for i in range(NUM_HIST):
            if cnts[i] >= K_HIST:
                continue
            lr = log_ratios[i]
            if lr is not None:
                w_sums[i] += w
                lr_sums[i] += w * lr
                cnts[i] += 1
                if cnts[i] == K_HIST:
                    done_years += 1
        if done_years == NUM_HIST:
            break

    res = tuple(
        math.exp(lr_sums[i] / w_sums[i]) if w_sums[i] > 0.0 else None
        for i in range(NUM_HIST)
    )
    ratio_cache[gk] = res
    return res


def attach_history_props(props, p, lon, lat):
    ratios = interpolate_hist_ratios(lon, lat)
    for key, ratio in zip(MILESTONE_KEYS, ratios):
        if ratio is not None:
            props[key] = max(1, round(p * ratio))


def enrich_existing_chunks():
    """Fast path: enrich existing z8_*.ndjson chunks in-place with historical prices."""
    chunk_files = sorted(f for f in os.listdir(CHUNKS_DIR) if f.endswith(".ndjson"))
    print(f"Enriching {len(chunk_files)} existing z8 chunks with historical prices...", flush=True)
    t0 = time.time()
    total_roads = 0
    for idx, fname in enumerate(chunk_files):
        src_path = os.path.join(CHUNKS_DIR, fname)
        tmp_path = src_path + ".tmp"
        count = 0
        with open(src_path, "r", encoding="utf-8") as fin, open(
            tmp_path, "w", encoding="utf-8", buffering=262144
        ) as fout:
            for line in fin:
                if len(line) <= 2:
                    continue
                feat = json.loads(line)
                coords = feat["geometry"]["coordinates"]
                mid = coords[len(coords) // 2]
                props = feat["properties"]
                if props.get("c") not in (0, 1, 2):
                    raise RuntimeError(
                        f"Chunk {fname} lacks road class 'c'. Run full OSM extraction (without --enrich-only) first."
                    )
                p = props["p"]
                attach_history_props(props, p, mid[0], mid[1])
                fout.write(json.dumps(feat, separators=(",", ":")) + "\n")
                count += 1
        os.replace(tmp_path, src_path)
        total_roads += count
        if (idx + 1) % 10 == 0 or idx == len(chunk_files) - 1:
            elapsed = time.time() - t0
            print(
                f"  [{idx+1}/{len(chunk_files)}] {fname} ({count:,} roads) | total {total_roads:,} | cache {len(ratio_cache):,} cells [{elapsed:.1f}s]",
                flush=True,
            )
    total_mb = sum(os.path.getsize(os.path.join(CHUNKS_DIR, f)) for f in chunk_files) / 1024 / 1024
    print(f"Enrichment complete in {time.time()-t0:.1f}s! {total_roads:,} roads ({total_mb:.1f} MB)", flush=True)


def extract_from_osm():
    import osmium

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
                print(
                    f"  scanned {self.seen_highways:,} roads -> kept {self.kept:,} ({elapsed:.1f}s)",
                    flush=True,
                )

            coords = []
            for n in w.nodes:
                if n.location.valid():
                    coords.append([round(n.location.lon, 5), round(n.location.lat, 5)])
            if len(coords) < 2:
                return

            mid = coords[len(coords) // 2]
            est = interpolate_current(mid[0], mid[1])
            if est is None:
                return
            p, r = est
            props = {"p": p, "r": r, "c": HIGHWAY_CLASS.get(hw, 0)}
            attach_history_props(props, p, mid[0], mid[1])

            lons = [c[0] for c in coords]
            lats = [c[1] for c in coords]
            x0, x1 = lon2tile(min(lons), CHUNK_Z), lon2tile(max(lons), CHUNK_Z)
            y0, y1 = lat2tile(max(lats), CHUNK_Z), lat2tile(min(lats), CHUNK_Z)

            line = (
                json.dumps(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": coords},
                        "properties": props,
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )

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
    print(
        f"Done in {elapsed:.1f}s! Scanned {handler.seen_highways:,} roads -> kept {handler.kept:,} in {len(chunk_files)} z8 chunks ({total_mb:.1f} MB)",
        flush=True,
    )


if __name__ == "__main__":
    if "--enrich-only" in sys.argv:
        enrich_existing_chunks()
    else:
        extract_from_osm()
