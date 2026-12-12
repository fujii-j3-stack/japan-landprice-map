import json
import math
import os
import re
import time
from pmtiles.reader import MmapSource, all_tiles
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
PUB_TILES = os.path.join(REPO_ROOT, "public", "tiles")
INDEX_HTML = os.path.join(REPO_ROOT, "public", "index.html")
SRC_ROADS = os.path.join(DATA_ROOT, "japan_roads.pmtiles")


def tile2lon(x, z):
    return x / (1 << z) * 360.0 - 180.0


def tile2lat(y, z):
    n = math.pi * (1.0 - 2.0 * y / (1 << z))
    return math.degrees(math.atan(math.sinh(n)))


# Remove any old part files
for fn in os.listdir(PUB_TILES):
    if fn.startswith("japan_roads_") and fn.endswith(".pmtiles"):
        os.remove(os.path.join(PUB_TILES, fn))

t0 = time.time()
# Group all tiles by their z=8 ancestor tile so every region has complete z=8..13 pyramid (zero overzoom overlap!)
groups = {}  # (x8, y8) -> list of (z, x, y, data)
group_bytes = {}

with open(SRC_ROADS, "rb") as rf:
    src = MmapSource(rf)
    for (z, x, y), data in all_tiles(src):
        shift = max(0, z - 8)
        key = (x >> shift, y >> shift)
        groups.setdefault(key, []).append((z, x, y, data))
        group_bytes[key] = group_bytes.get(key, 0) + len(data)

# Sort geographic z8 blocks west-to-east (by x8, then y8) and pack into <=75MB parts
MAX_PART_BYTES = 75 * 1024 * 1024
sorted_keys = sorted(groups.keys())

parts = []
cur_keys = []
cur_bytes = 0
for k in sorted_keys:
    b = group_bytes[k]
    if cur_bytes + b > MAX_PART_BYTES and cur_keys:
        parts.append(cur_keys)
        cur_keys = []
        cur_bytes = 0
    cur_keys.append(k)
    cur_bytes += b
if cur_keys:
    parts.append(cur_keys)

part_bounds = []
for idx, keys in enumerate(parts):
    tiles = []
    for k in keys:
        tiles.extend(groups[k])
    tiles.sort(key=lambda t: zxy_to_tileid(t[0], t[1], t[2]))

    min_x8 = min(x for x, _ in keys)
    max_x8 = max(x for x, _ in keys)
    min_y8 = min(y for _, y in keys)
    max_y8 = max(y for _, y in keys)
    # Round bounds slightly inward (1e-5 deg ≈ 1m) so floating-point rounding never spills into adjacent empty z8 tile rows/columns
    eps = 1e-5
    min_lon = math.ceil((max(122.5, tile2lon(min_x8, 8)) + eps) * 1e5) / 1e5
    max_lon = math.floor((min(146.0, tile2lon(max_x8 + 1, 8)) - eps) * 1e5) / 1e5
    min_lat = math.ceil((max(24.0, tile2lat(max_y8 + 1, 8)) + eps) * 1e5) / 1e5
    max_lat = math.floor((min(46.0, tile2lat(min_y8, 8)) - eps) * 1e5) / 1e5
    bounds = [min_lon, min_lat, max_lon, max_lat]
    part_bounds.append(bounds)

    center_lon = (min_lon + max_lon) / 2.0
    center_lat = (min_lat + max_lat) / 2.0

    out_path = os.path.join(PUB_TILES, f"japan_roads_{idx}.pmtiles")
    with open(out_path, "wb") as wf:
        wr = Writer(wf)
        for z, x, y, data in tiles:
            wr.write_tile(zxy_to_tileid(z, x, y), data)
        wr.finalize(
            {
                "tile_type": TileType.MVT,
                "tile_compression": Compression.GZIP,
                "min_zoom": 8,
                "max_zoom": 13,
                "min_lon_e7": round(min_lon * 1e7),
                "min_lat_e7": round(min_lat * 1e7),
                "max_lon_e7": round(max_lon * 1e7),
                "max_lat_e7": round(max_lat * 1e7),
                "center_zoom": 11,
                "center_lon_e7": round(center_lon * 1e7),
                "center_lat_e7": round(center_lat * 1e7),
            },
            {
                "name": "roads",
                "description": f"Japan 1991-2026 estimated road land prices region {idx}",
                "format": "pbf",
                "type": "overlay",
                "vector_layers": [{"id": "roads", "minzoom": 8, "maxzoom": 13}],
            },
        )
    mb = os.path.getsize(out_path) / 1024 / 1024
    print(f"[OK] japan_roads_{idx}.pmtiles: {mb:.2f} MB ({len(tiles):,} tiles, {len(keys)} z8 blocks, bounds={bounds})", flush=True)

manifest_path = os.path.join(PUB_TILES, "roads_manifest.json")
manifest = {
    "parts": [
        {"file": f"japan_roads_{i}.pmtiles", "bounds": b}
        for i, b in enumerate(part_bounds)
    ]
}
with open(manifest_path, "w", encoding="utf-8") as mf:
    json.dump(manifest, mf, indent=2)
    mf.write("\n")

# Auto-sync embedded ROAD_PART_BOUNDS in public/index.html so frontend never drifts from split archives
if not os.path.exists(INDEX_HTML):
    raise RuntimeError(f"Expected frontend file not found: {INDEX_HTML}")
with open(INDEX_HTML, "r", encoding="utf-8") as hf:
    html = hf.read()
formatted_bounds = "[\n" + ",\n".join(f"      {json.dumps(b)}" for b in part_bounds) + "\n    ]"
replacement = f"/* ROAD_PART_BOUNDS_START */{formatted_bounds}/* ROAD_PART_BOUNDS_END */"
new_html, n_sub = re.subn(
    r"/\* ROAD_PART_BOUNDS_START \*/.*?/\* ROAD_PART_BOUNDS_END \*/",
    replacement,
    html,
    flags=re.S,
)
if n_sub != 1:
    raise RuntimeError(
        f"Failed to sync ROAD_PART_BOUNDS in {INDEX_HTML} (matched {n_sub} marker blocks)."
    )
with open(INDEX_HTML, "w", encoding="utf-8", newline="") as hf:
    hf.write(new_html)

print(f"Synced {manifest_path} and {INDEX_HTML} with {len(part_bounds)} regional bounds.", flush=True)
print("ROAD_PART_BOUNDS =", json.dumps(part_bounds), flush=True)
print(f"Regional split complete: {len(parts)} parts in {time.time()-t0:.1f}s", flush=True)
