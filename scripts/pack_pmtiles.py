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

GITHUB_MAX_BYTES = 100 * 1000 * 1000  # 100 MB GitHub file size hard limit
TARGET_SOFT_BYTES = 75 * 1024 * 1024  # 75 MiB recommended target

POINTS_FIELDS = {
    "p": "Number", "r": "Number", "t": "String", "u": "String", "a": "String",
    "s": "String", "d": "Number", "z": "String", "hy": "Number", "h": "String",
    "p91": "Number", "p96": "Number", "p01": "Number", "p06": "Number",
    "p11": "Number", "p16": "Number", "p20": "Number", "p21": "Number", "p23": "Number",
}
ROADS_FIELDS = {
    "p": "Number", "r": "Number",
    "p91": "Number", "p96": "Number", "p01": "Number", "p06": "Number",
    "p11": "Number", "p16": "Number", "p20": "Number", "p21": "Number", "p23": "Number",
    "da00": "Number", "da10": "Number", "da15": "Number", "da20": "Number",
    "du00": "Number", "du10": "Number", "du15": "Number", "du20": "Number",
}


def scan_tiles(src_dir, out_file, min_z, max_z):
    if not os.path.isdir(src_dir):
        raise RuntimeError(f"Tile directory not found: {src_dir}")

    entries = []
    zoom_counts = {}
    for z_str in os.listdir(src_dir):
        z_path = os.path.join(src_dir, z_str)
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
                y_str = fn[:-7]
                if not y_str.isdigit():
                    continue
                y = int(y_str)
                tid = zxy_to_tileid(z, x, y)
                entries.append((tid, os.path.join(x_path, fn)))
                zoom_counts[z] = zoom_counts.get(z, 0) + 1

    if not entries:
        raise RuntimeError(f"No .pbf.gz tiles found in {src_dir}; refusing to overwrite {out_file}.")
    missing_zooms = [z for z in range(min_z, max_z + 1) if zoom_counts.get(z, 0) == 0]
    if missing_zooms:
        raise RuntimeError(f"Missing zoom levels {missing_zooms} in {src_dir}; refusing to overwrite {out_file}.")

    entries.sort(key=lambda e: e[0])
    return entries


def pack_entries(entries, out_file, layer_name, min_z, max_z, desc, fields, enforce_github_limit=False):
    t0 = time.time()
    print(f"Packing {len(entries):,} tiles (zooms {min_z}..{max_z}) -> {out_file}...", flush=True)

    tmp_file = out_file + ".tmp"
    try:
        with open(tmp_file, "wb") as f:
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
                    "vector_layers": [{
                        "id": layer_name,
                        "minzoom": min_z,
                        "maxzoom": max_z,
                        "fields": fields,
                    }],
                },
            )
        size_bytes = os.path.getsize(tmp_file)
        if size_bytes <= 0:
            raise RuntimeError(f"Generated empty archive: {tmp_file}")
        if enforce_github_limit and size_bytes >= GITHUB_MAX_BYTES:
            raise RuntimeError(
                f"{os.path.basename(out_file)} is {size_bytes:,} bytes (>= 100 MB GitHub limit); refusing to replace."
            )
        os.replace(tmp_file, out_file)
    except Exception:
        if os.path.exists(tmp_file):
            os.remove(tmp_file)
        raise

    mib = size_bytes / 1024 / 1024
    warn = " [WARN > 75 MiB]" if (enforce_github_limit and size_bytes > TARGET_SOFT_BYTES) else ""
    print(f"[OK] {out_file}: {mib:.2f} MiB ({size_bytes:,} bytes){warn} in {time.time()-t0:.1f}s", flush=True)


def main():
    roads_only = "--roads-only" in sys.argv
    tmp_points = os.path.join(DATA_ROOT, "tmp_tiles_points")
    tmp_roads = os.path.join(DATA_ROOT, "tmp_tiles_roads")
    out_points = os.path.join(PUB_TILES, "japan_points.pmtiles")
    out_roads = os.path.join(DATA_ROOT, "japan_roads.pmtiles")

    # Pre-validate ALL required tile directories before packing or removing anything
    points_entries = None if roads_only else scan_tiles(tmp_points, out_points, 6, 13)
    roads_entries = scan_tiles(tmp_roads, out_roads, 8, 13)

    if points_entries is not None:
        pack_entries(
            points_entries,
            out_points,
            "points",
            6,
            13,
            "1983-2026 Nationwide Land Price Points (MLIT L01+L02)",
            POINTS_FIELDS,
            enforce_github_limit=True,
        )
    pack_entries(
        roads_entries,
        out_roads,
        "roads",
        8,
        13,
        "1991-2026 Nationwide Estimated Road Land Prices (OSM + MLIT)",
        ROADS_FIELDS,
        enforce_github_limit=False,
    )

    if not roads_only:
        shutil.rmtree(tmp_points, ignore_errors=True)
    shutil.rmtree(tmp_roads, ignore_errors=True)
    print("Cleaned up temporary tile directories.", flush=True)


if __name__ == "__main__":
    main()
