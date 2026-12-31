import json
import math
import os
import time

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
OUTPERFORMERS_FILE = os.path.join(DATA_ROOT, "processed", "japan_outperformers.geojson")
CHUNKS_DIR = os.path.join(DATA_ROOT, "chunks")

DIFF_KEYS = ("da00", "da10", "da15", "da20", "du00", "du10", "du15", "du20")
NUM_KEYS = len(DIFF_KEYS)

BIN_DEG = 0.045          # ~5.0 km latitude bin width
NEAR_DIST_KM = 2.5
FALLBACK_DIST_KM = 4.5
NEAR_DIST_KM2 = NEAR_DIST_KM ** 2
FALLBACK_DIST_KM2 = FALLBACK_DIST_KM ** 2
K_NEAREST = 6
IDW_SMOOTH = 0.015       # matches extract_japan_roads.py smoothing parameter
GRID_SCALE = 500         # 0.002 deg (~180-220m) spatial cache cell


def polyline_midpoint(coords):
    """Return geometric arc-length midpoint [lon, lat] (0-ULP symmetric under reversal)."""
    n = len(coords)
    if n == 0:
        return None
    if n == 1:
        return coords[0]
    if n == 2:
        return [(coords[0][0] + coords[1][0]) * 0.5, (coords[0][1] + coords[1][1]) * 0.5]
    # Canonicalize traversal direction lexicographically so forward and reversed inputs run identical FP ops
    rev = list(reversed(coords))
    pts = rev if rev < coords else coords
    seg_lens = []
    total_len = 0.0
    for i in range(n - 1):
        cos_lat = max(0.2, math.cos(math.radians((pts[i][1] + pts[i + 1][1]) * 0.5)))
        dx = (pts[i + 1][0] - pts[i][0]) * cos_lat
        dy = pts[i + 1][1] - pts[i][1]
        d = math.hypot(dx, dy)
        seg_lens.append(d)
        total_len += d
    if total_len <= 0.0:
        return pts[0]
    half = total_len * 0.5
    acc = 0.0
    for i, d in enumerate(seg_lens):
        if acc + d >= half and d > 0.0:
            t = (half - acc) / d
            return [
                pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t,
                pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t,
            ]
        acc += d
    return pts[-1]


def parse_finite(v):
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def load_outperformer_bins():
    if not os.path.exists(OUTPERFORMERS_FILE):
        raise RuntimeError(
            f"Outperformer GeoJSON not found: {OUTPERFORMERS_FILE}. "
            "Run 'python scripts/build_japan_outperformers.py' first."
        )
    with open(OUTPERFORMERS_FILE, "r", encoding="utf-8") as f:
        gj = json.load(f)

    bins = {}
    count = 0
    for feat in gj["features"]:
        lon, lat = feat["geometry"]["coordinates"][:2]
        pr = feat["properties"]
        vals = tuple(parse_finite(pr.get(k)) for k in DIFF_KEYS)
        if not any(v is not None for v in vals):
            continue
        bx = math.floor(lon / BIN_DEG)
        by = math.floor(lat / BIN_DEG)
        bins.setdefault((bx, by), []).append((lon, lat, vals))
        count += 1
    return bins, count


def make_interpolator(bins):
    cache = {}

    def interp_cell(gx, gy):
        key = (gx, gy)
        res = cache.get(key)
        if res is not None:
            return res

        lon = gx / GRID_SCALE
        lat = gy / GRID_SCALE
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        lon_deg = FALLBACK_DIST_KM / (111.32 * cos_lat)
        lat_deg = FALLBACK_DIST_KM / 110.57
        bx_min = math.floor((lon - lon_deg) / BIN_DEG)
        bx_max = math.floor((lon + lon_deg) / BIN_DEG)
        by_min = math.floor((lat - lat_deg) / BIN_DEG)
        by_max = math.floor((lat + lat_deg) / BIN_DEG)

        cands = []
        for bx in range(bx_min, bx_max + 1):
            for by in range(by_min, by_max + 1):
                lst = bins.get((bx, by))
                if not lst:
                    continue
                for plon, plat, vals in lst:
                    dkm_x = (lon - plon) * 111.32 * cos_lat
                    dkm_y = (lat - plat) * 110.57
                    d2 = dkm_x * dkm_x + dkm_y * dkm_y
                    if d2 <= FALLBACK_DIST_KM2:
                        cands.append((d2, vals))

        if not cands:
            cache[key] = ()
            return ()

        cands.sort(key=lambda x: x[0])

        out_pairs = []
        for idx in range(NUM_KEYS):
            # Prefer up to K_NEAREST valid points within 2.5 km; if none exist, average up to K_NEAREST within 4.5 km
            near = []
            far = []
            for d2, vals in cands:
                v = vals[idx]
                if v is None:
                    continue
                if d2 <= NEAR_DIST_KM2:
                    near.append((d2, v))
                    if len(near) >= K_NEAREST:
                        break
                elif not near:
                    far.append((d2, v))
                    if len(far) >= K_NEAREST:
                        break
            chosen = near if near else far
            if chosen:
                w_sum = 0.0
                v_sum = 0.0
                for d2, v in chosen:
                    w = 1.0 / (d2 + IDW_SMOOTH)
                    w_sum += w
                    v_sum += w * v
                out_pairs.append((DIFF_KEYS[idx], int(round(v_sum / w_sum))))

        res_tuple = tuple(out_pairs)
        cache[key] = res_tuple
        return res_tuple

    return interp_cell, cache


def main():
    t0 = time.time()
    bins, pt_count = load_outperformer_bins()
    print(f"Indexed {pt_count:,} benchmarked outperformer points into {len(bins):,} bins.", flush=True)

    chunk_files = sorted(f for f in os.listdir(CHUNKS_DIR) if f.endswith(".ndjson"))
    if not chunk_files:
        raise RuntimeError(f"No chunk NDJSON files found in {CHUNKS_DIR}.")
    print(f"Enriching {len(chunk_files)} road chunks in {CHUNKS_DIR}...", flush=True)

    interp_cell, cache = make_interpolator(bins)

    total_roads = 0
    key_hits = {k: 0 for k in DIFF_KEYS}

    for ci, fname in enumerate(chunk_files):
        fpath = os.path.join(CHUNKS_DIR, fname)
        tmp_path = fpath + ".tmp"
        chunk_roads = 0

        try:
            with open(fpath, "r", encoding="utf-8") as rf, open(tmp_path, "w", encoding="utf-8", newline="\n") as wf:
                for line in rf:
                    if len(line) <= 2:
                        continue
                    feat = json.loads(line)
                    props = feat["properties"]
                    # Strip any prior diff fields for idempotent re-runs
                    for dk in DIFF_KEYS:
                        props.pop(dk, None)

                    coords = feat["geometry"]["coordinates"]
                    mid = polyline_midpoint(coords)
                    gx = int(round(mid[0] * GRID_SCALE))
                    gy = int(round(mid[1] * GRID_SCALE))
                    pairs = interp_cell(gx, gy)
                    for k, v in pairs:
                        props[k] = v
                        key_hits[k] += 1

                    wf.write(json.dumps(feat, ensure_ascii=False, separators=(",", ":")) + "\n")
                    chunk_roads += 1
                    total_roads += 1

            os.replace(tmp_path, fpath)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

        if (ci + 1) % 15 == 0 or ci == len(chunk_files) - 1:
            print(
                f"  chunk {ci + 1}/{len(chunk_files)} ({fname}, {chunk_roads:,} roads) | "
                f"total {total_roads:,} roads | cache {len(cache):,} cells [{time.time()-t0:.1f}s]",
                flush=True,
            )

    print(f"Done in {time.time()-t0:.1f}s! Enriched {total_roads:,} roads across {len(chunk_files)} chunks:")
    for k in DIFF_KEYS:
        pct = (key_hits[k] / total_roads * 100.0) if total_roads else 0.0
        print(f"  {k}: {key_hits[k]:,} roads ({pct:.1f}%)")


if __name__ == "__main__":
    main()
