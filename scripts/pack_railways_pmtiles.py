import os
import shutil
import time
from collections import Counter
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

EXPECTED_ZOOMS = set(range(5, 14))

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
PUB_TILES = os.path.join(REPO_ROOT, "public", "tiles")
TMP_RAIL = os.path.join(DATA_ROOT, "tmp_tiles_railways")
OUT_FILE = os.path.join(PUB_TILES, "japan_railways.pmtiles")
os.makedirs(PUB_TILES, exist_ok=True)

if not os.path.isdir(TMP_RAIL):
    raise RuntimeError(f"Temporary tile directory not found: {TMP_RAIL}. Run build_railways_pmtiles.mjs first.")

t0 = time.time()
entries = []
zoom_counts = Counter()
for z_str in os.listdir(TMP_RAIL):
    z_path = os.path.join(TMP_RAIL, z_str)
    if not os.path.isdir(z_path) or not z_str.isdigit():
        continue
    z = int(z_str)
    for x_str in os.listdir(z_path):
        x_path = os.path.join(z_path, x_str)
        if not os.path.isdir(x_path) or not x_str.isdigit():
            continue
        x = int(x_str)
        for fn in os.listdir(x_path):
            if not fn.endswith(".pbf.gz"):
                continue
            y = int(fn[:-7])
            entries.append((zxy_to_tileid(z, x, y), os.path.join(x_path, fn)))
            zoom_counts[z] += 1

if not entries:
    raise RuntimeError(f"No .pbf.gz tiles found in {TMP_RAIL}; aborting without touching {OUT_FILE}.")
zooms_seen = set(zoom_counts.keys())
missing_zooms = sorted(EXPECTED_ZOOMS - zooms_seen)
extra_zooms = sorted(zooms_seen - EXPECTED_ZOOMS)
if missing_zooms or extra_zooms:
    raise RuntimeError(
        f"Invalid zoom coverage (missing={missing_zooms}, extra={extra_zooms}, seen={sorted(zooms_seen)}, expected=5..13); aborting."
    )
min_z, max_z = min(zooms_seen), max(zooms_seen)
zoom_summary = ", ".join(f"z{z}:{zoom_counts[z]}" for z in sorted(zooms_seen))

entries.sort(key=lambda e: e[0])
tmp_out = OUT_FILE + ".tmp"
print(f"Packing {len(entries):,} railway tiles ({zoom_summary}) -> {OUT_FILE}...", flush=True)

try:
    with open(tmp_out, "wb") as f:
        writer = Writer(f)
        for tid, fpath in entries:
            with open(fpath, "rb") as tf:
                writer.write_tile(tid, tf.read())
        writer.finalize(
            {
                "tile_type": TileType.MVT,
                "tile_compression": Compression.GZIP,
                "min_zoom": min_z,
                "max_zoom": max_z,
                "min_lon_e7": int(122.5 * 1e7),
                "min_lat_e7": int(24.0 * 1e7),
                "max_lon_e7": int(146.0 * 1e7),
                "max_lat_e7": int(46.0 * 1e7),
                "center_zoom": 11,
                "center_lon_e7": int(139.745 * 1e7),
                "center_lat_e7": int(35.685 * 1e7),
            },
            {
                "name": "railways",
                "description": "1991-2025 Nationwide Historical Railways, Abandoned Tracks, and Stations (MLIT N05-25, Non-Commercial)",
                "format": "pbf",
                "type": "overlay",
                "vector_layers": [
                    {"id": "railways", "minzoom": min_z, "maxzoom": max_z},
                    {"id": "abandoned", "minzoom": min_z, "maxzoom": max_z},
                    {"id": "stations", "minzoom": 8, "maxzoom": max_z},
                ],
            },
        )
    if os.path.getsize(tmp_out) < 100_000:
        raise RuntimeError(f"Packed PMTiles unexpectedly small ({os.path.getsize(tmp_out)} bytes); aborting.")
    os.replace(tmp_out, OUT_FILE)
except Exception:
    if os.path.exists(tmp_out):
        os.remove(tmp_out)
    raise

mb = os.path.getsize(OUT_FILE) / 1024 / 1024
print(f"[OK] {OUT_FILE}: {mb:.2f} MB in {time.time()-t0:.1f}s", flush=True)
shutil.rmtree(TMP_RAIL, ignore_errors=True)
print("Cleaned up temporary railway tile directory.", flush=True)
