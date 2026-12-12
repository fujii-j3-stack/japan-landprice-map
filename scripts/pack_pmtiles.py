import os
import shutil
import sys
import time
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
PUB_TILES = os.path.join(REPO_ROOT, "public", "tiles")
os.makedirs(PUB_TILES, exist_ok=True)

def pack_dir(src_dir, out_file, layer_name, min_z, max_z, desc):
    t0 = time.time()
    entries = []
    for z_str in os.listdir(src_dir):
        z_path = os.path.join(src_dir, z_str)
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
                tid = zxy_to_tileid(z, x, y)
                entries.append((tid, os.path.join(x_path, fn)))

    entries.sort(key=lambda e: e[0])
    print(f"Packing {len(entries):,} tiles -> {out_file}...", flush=True)

    with open(out_file, "wb") as f:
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
                "name": layer_name,
                "description": desc,
                "format": "pbf",
                "type": "overlay",
                "vector_layers": [{"id": layer_name, "minzoom": min_z, "maxzoom": max_z}],
            },
        )
    mb = os.path.getsize(out_file) / 1024 / 1024
    print(f"[OK] {out_file}: {mb:.2f} MB in {time.time()-t0:.1f}s", flush=True)

roads_only = "--roads-only" in sys.argv
tmp_points = os.path.join(DATA_ROOT, "tmp_tiles_points")
tmp_roads = os.path.join(DATA_ROOT, "tmp_tiles_roads")

if not roads_only:
    pack_dir(tmp_points, os.path.join(PUB_TILES, "japan_points.pmtiles"), "points", 6, 13, "1983-2026 Nationwide Land Price Points (MLIT L01+L02)")
    shutil.rmtree(tmp_points, ignore_errors=True)
pack_dir(tmp_roads, os.path.join(DATA_ROOT, "japan_roads.pmtiles"), "roads", 8, 13, "1991-2026 Nationwide Estimated Road Land Prices (OSM + MLIT)")
shutil.rmtree(tmp_roads, ignore_errors=True)
print("Cleaned up temporary tile directories.", flush=True)
