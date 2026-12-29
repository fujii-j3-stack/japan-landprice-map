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
        vals = tuple(
            float(pr[k]) if (k in pr and pr[k] is not None) else None
            for k in DIFF_KEYS
        )
        if not any(v is not None for v in vals):
            continue
        bx = int(lon / BIN_DEG)
        by = int(lat / BIN_DEG)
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
        bx0 = int(lon / BIN_DEG)
        by0 = int(lat / BIN_DEG)
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        # Scale bin search radius with latitude so FALLBACK_DIST_KM is always 100% covered even in northern Hokkaido
        dx_span = max(1, math.ceil((FALLBACK_DIST_KM / (111.32 * cos_lat)) / BIN_DEG))
        dy_span = max(1, math.ceil((FALLBACK_DIST_KM / 110.57) / BIN_DEG))

        cands = []
        for dx in range(-dx_span, dx_span + 1):
            for dy in range(-dy_span, dy_span + 1):
                lst = bins.get((bx0 + dx, by0 + dy))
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
            # Prefer points within 2.5 km; fall back to up to 4.5 km if none exist for that base year
            w_sum = 0.0
            v_sum = 0.0
            n_used = 0
            for d2, vals in cands:
                if d2 > NEAR_DIST_KM2 and n_used > 0:
                    break
                v = vals[idx]
                if v is None:
                    continue
                w = 1.0 / (d2 + IDW_SMOOTH)
                w_sum += w
                v_sum += w * v
                n_used += 1
                if n_used >= K_NEAREST:
                    break
            if w_sum > 0.0:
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
                    mid = coords[len(coords) // 2]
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
