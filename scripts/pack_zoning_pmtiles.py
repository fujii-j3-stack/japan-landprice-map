import os
import shutil
import time
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
PUB_TILES = os.path.join(REPO_ROOT, "public", "tiles")
TMP_ZONING = os.path.join(DATA_ROOT, "tmp_tiles_zoning")
OUT_FILE = os.path.join(PUB_TILES, "japan_zoning.pmtiles")
os.makedirs(PUB_TILES, exist_ok=True)

t0 = time.time()
entries = []
for z_str in os.listdir(TMP_ZONING):
    z_path = os.path.join(TMP_ZONING, z_str)
    if not os.path.isdir(z_path):
        continue
    z = int(z_str)
    for x_str in os.listdir(z_path):
        x_path = os.path.join(z_path, x_str)
        if not os.path.isdir(x_path):
            continue
        x = int(x_str)
        for fn in os.listdir(x_path):
            if not fn.endswith(".pbf.gz"):
                continue
            y = int(fn[:-7])
            entries.append((zxy_to_tileid(z, x, y), os.path.join(x_path, fn)))

entries.sort(key=lambda e: e[0])
print(f"Packing {len(entries):,} zoning tiles -> {OUT_FILE}...", flush=True)

with open(OUT_FILE, "wb") as f:
    writer = Writer(f)
    for tid, fpath in entries:
        with open(fpath, "rb") as tf:
            writer.write_tile(tid, tf.read())
    writer.finalize(
        {
            "tile_type": TileType.MVT,
            "tile_compression": Compression.GZIP,
            "min_zoom": 8,
            "max_zoom": 13,
            "min_lon_e7": int(122.5 * 1e7),
            "min_lat_e7": int(24.0 * 1e7),
            "max_lon_e7": int(146.0 * 1e7),
            "max_lat_e7": int(46.0 * 1e7),
            "center_zoom": 11,
            "center_lon_e7": int(139.745 * 1e7),
            "center_lat_e7": int(35.685 * 1e7),
        },
        {
            "name": "zoning",
            "description": "2024 Nationwide Urban Planning Use Districts (MLIT A55-24)",
            "format": "pbf",
            "type": "overlay",
            "vector_layers": [{"id": "zoning", "minzoom": 8, "maxzoom": 13}],
        },
    )

mb = os.path.getsize(OUT_FILE) / 1024 / 1024
print(f"[OK] {OUT_FILE}: {mb:.2f} MB in {time.time()-t0:.1f}s", flush=True)
shutil.rmtree(TMP_ZONING, ignore_errors=True)
print("Cleaned up temporary zoning tile directory.", flush=True)
