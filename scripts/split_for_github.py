import os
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
SRC_ROADS = os.path.join(DATA_ROOT, "japan_roads.pmtiles")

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

for idx, keys in enumerate(parts):
    tiles = []
    for k in keys:
        tiles.extend(groups[k])
    tiles.sort(key=lambda t: zxy_to_tileid(t[0], t[1], t[2]))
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
                "min_lon_e7": int(122.5 * 1e7),
                "min_lat_e7": int(24.0 * 1e7),
                "max_lon_e7": int(146.0 * 1e7),
                "max_lat_e7": int(46.0 * 1e7),
                "center_zoom": 11,
                "center_lon_e7": int(139.745 * 1e7),
                "center_lat_e7": int(35.685 * 1e7),
            },
            {
                "name": "roads",
                "description": f"Japan 2026 estimated road land prices region {idx}",
                "format": "pbf",
                "type": "overlay",
                "vector_layers": [{"id": "roads", "minzoom": 8, "maxzoom": 13}],
            },
        )
    mb = os.path.getsize(out_path) / 1024 / 1024
    print(f"[OK] japan_roads_{idx}.pmtiles: {mb:.2f} MB ({len(tiles):,} tiles, {len(keys)} z8 blocks)", flush=True)

print(f"Regional split complete: {len(parts)} parts in {time.time()-t0:.1f}s", flush=True)
