import json
import math
import os
import re
import shutil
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

MAX_PART_BYTES = 75 * 1024 * 1024      # 75 MiB packing target
GITHUB_MAX_BYTES = 100 * 1000 * 1000   # 100 MB GitHub per-file hard limit
SITE_MAX_BYTES = 1000 * 1000 * 1000    # 1 GB GitHub Pages site target

ROADS_FIELDS = {
    "p": "Number", "r": "Number",
    "p91": "Number", "p96": "Number", "p01": "Number", "p06": "Number",
    "p11": "Number", "p16": "Number", "p20": "Number", "p21": "Number", "p23": "Number",
    "da00": "Number", "da10": "Number", "da15": "Number", "da20": "Number",
    "du00": "Number", "du10": "Number", "du15": "Number", "du20": "Number",
}


def tile2lon(x, z):
    return x / (1 << z) * 360.0 - 180.0


def tile2lat(y, z):
    n = math.pi * (1.0 - 2.0 * y / (1 << z))
    return math.degrees(math.atan(math.sinh(n)))


def main():
    t0 = time.time()
    if not os.path.exists(SRC_ROADS):
        raise RuntimeError(f"Source road PMTiles not found: {SRC_ROADS}")
    if not os.path.exists(INDEX_HTML):
        raise RuntimeError(f"Expected frontend file not found: {INDEX_HTML}")

    with open(INDEX_HTML, "r", encoding="utf-8") as hf:
        orig_html = hf.read()
    marker_re = re.compile(r"/\* ROAD_PART_BOUNDS_START \*/.*?/\* ROAD_PART_BOUNDS_END \*/", flags=re.S)
    if len(marker_re.findall(orig_html)) != 1:
        raise RuntimeError(f"ROAD_PART_BOUNDS marker missing or duplicated in {INDEX_HTML}; aborting before modifying tiles.")

    backup_dir = os.path.join(PUB_TILES, ".split_backup_tmp")
    if os.path.isdir(backup_dir) and os.listdir(backup_dir):
        raise RuntimeError(
            f"Unrecovered backup directory exists at {backup_dir}. "
            "Restore files from it (or inspect and remove it) before re-running split_for_github.py."
        )

    # Group all tiles by their z=8 ancestor tile so every region has complete z=8..13 pyramid (zero overzoom overlap!)
    groups = {}  # (x8, y8) -> list of (z, x, y, data)
    group_bytes = {}
    zooms_seen = set()

    with open(SRC_ROADS, "rb") as rf:
        src = MmapSource(rf)
        for (z, x, y), data in all_tiles(src):
            zooms_seen.add(z)
            shift = max(0, z - 8)
            key = (x >> shift, y >> shift)
            groups.setdefault(key, []).append((z, x, y, data))
            group_bytes[key] = group_bytes.get(key, 0) + len(data)

    if not groups:
        raise RuntimeError(f"No tiles found in {SRC_ROADS}; aborting.")
    missing_zooms = [z for z in range(8, 14) if z not in zooms_seen]
    if missing_zooms:
        raise RuntimeError(f"Source {SRC_ROADS} missing zoom levels {missing_zooms}; aborting.")

    # Sort geographic z8 blocks west-to-east (by x8, then y8) and pack into <=75 MiB parts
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

    # Stage all new archives in a temporary directory and verify sizes BEFORE replacing public/tiles/
    stage_dir = os.path.join(PUB_TILES, ".split_stage_tmp")
    if os.path.exists(stage_dir):
        shutil.rmtree(stage_dir)
    os.makedirs(stage_dir, exist_ok=True)

    part_bounds = []
    staged_files = []
    total_road_bytes = 0
    try:
        for idx, keys in enumerate(parts):
            tiles = []
            for k in keys:
                tiles.extend(groups[k])
            tiles.sort(key=lambda t: zxy_to_tileid(t[0], t[1], t[2]))

            min_x8 = min(x for x, _ in keys)
            max_x8 = max(x for x, _ in keys)
            min_y8 = min(y for _, y in keys)
            max_y8 = max(y for _, y in keys)
            # Round bounds slightly inward (1e-5 deg ≈ 1m) so floating-point rounding never spills into adjacent empty z8 tiles
            eps = 1e-5
            min_lon = math.ceil((max(122.5, tile2lon(min_x8, 8)) + eps) * 1e5) / 1e5
            max_lon = math.floor((min(146.0, tile2lon(max_x8 + 1, 8)) - eps) * 1e5) / 1e5
            min_lat = math.ceil((max(24.0, tile2lat(max_y8 + 1, 8)) + eps) * 1e5) / 1e5
            max_lat = math.floor((min(46.0, tile2lat(min_y8, 8)) - eps) * 1e5) / 1e5
            bounds = [min_lon, min_lat, max_lon, max_lat]
            part_bounds.append(bounds)

            center_lon = (min_lon + max_lon) / 2.0
            center_lat = (min_lat + max_lat) / 2.0

            fname = f"japan_roads_{idx}.pmtiles"
            stage_path = os.path.join(stage_dir, fname)
            with open(stage_path, "wb") as wf:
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
                        "vector_layers": [{
                            "id": "roads",
                            "minzoom": 8,
                            "maxzoom": 13,
                            "fields": ROADS_FIELDS,
                        }],
                    },
                )
            sz = os.path.getsize(stage_path)
            if sz <= 0:
                raise RuntimeError(f"Generated empty archive: {fname}")
            if sz >= GITHUB_MAX_BYTES:
                raise RuntimeError(
                    f"{fname} is {sz:,} bytes (>= 100 MB GitHub file limit). Split strategy must be refined before publishing."
                )
            mib = sz / 1024 / 1024
            warn = " [WARN > 75 MiB]" if sz > MAX_PART_BYTES else ""
            print(f"[OK] {fname}: {mib:.2f} MiB ({sz:,} bytes){warn} ({len(tiles):,} tiles, {len(keys)} z8 blocks, bounds={bounds})", flush=True)
            staged_files.append((fname, stage_path))
            total_road_bytes += sz

        # Stage updated manifest & HTML before committing replacement
        manifest = {
            "parts": [
                {"file": f"japan_roads_{i}.pmtiles", "bounds": b}
                for i, b in enumerate(part_bounds)
            ]
        }
        formatted_bounds = "[\n" + ",\n".join(f"      {json.dumps(b)}" for b in part_bounds) + "\n    ]"
        replacement = f"/* ROAD_PART_BOUNDS_START */{formatted_bounds}/* ROAD_PART_BOUNDS_END */"
        new_html, n_sub = marker_re.subn(replacement, orig_html)
        if n_sub != 1:
            raise RuntimeError(f"Failed to sync ROAD_PART_BOUNDS in {INDEX_HTML} (matched {n_sub}).")

        manifest_path = os.path.join(PUB_TILES, "roads_manifest.json")
        manifest_stage = os.path.join(stage_dir, "roads_manifest.json")
        with open(manifest_stage, "w", encoding="utf-8") as mf:
            json.dump(manifest, mf, indent=2)
            mf.write("\n")

        html_stage = os.path.join(stage_dir, "index.html")
        with open(html_stage, "w", encoding="utf-8", newline="") as hf:
            hf.write(new_html)

        # Verify total public/ site footprint (recursive) stays below 1 GB
        public_root = os.path.join(REPO_ROOT, "public")
        stage_abs = os.path.abspath(stage_dir)
        backup_abs = os.path.abspath(backup_dir)
        manifest_abs = os.path.abspath(manifest_path)
        html_abs = os.path.abspath(INDEX_HTML)
        other_site_bytes = 0
        for root, dirs, files in os.walk(public_root):
            root_abs = os.path.abspath(root)
            if root_abs == stage_abs or root_abs == backup_abs:
                dirs[:] = []
                continue
            for fn in files:
                fp = os.path.abspath(os.path.join(root, fn))
                if fp == manifest_abs or fp == html_abs:
                    continue
                if root_abs == os.path.abspath(PUB_TILES) and fn.startswith("japan_roads_") and fn.endswith(".pmtiles"):
                    continue
                other_site_bytes += os.path.getsize(fp)

        projected_site_bytes = (
            other_site_bytes
            + total_road_bytes
            + os.path.getsize(manifest_stage)
            + os.path.getsize(html_stage)
        )
        if projected_site_bytes >= SITE_MAX_BYTES:
            raise RuntimeError(
                f"Projected public/ site size {projected_site_bytes:,} bytes exceeds 1 GB limit; aborting replacement."
            )

        # Transactional swap with rollback backup; preserve backup_dir on any restore failure
        os.makedirs(backup_dir, exist_ok=True)
        existing_road_files = sorted(
            fn for fn in os.listdir(PUB_TILES)
            if fn.startswith("japan_roads_") and fn.endswith(".pmtiles")
        )
        backups = []   # (live_path, backup_path)
        replaced = []  # live_paths written from stage
        swap_succeeded = False
        rollback_errors = []
        try:
            for fn in existing_road_files:
                live_p = os.path.join(PUB_TILES, fn)
                bak_p = os.path.join(backup_dir, fn)
                os.replace(live_p, bak_p)
                backups.append((live_p, bak_p))
            if os.path.exists(manifest_path):
                bak_m = os.path.join(backup_dir, "roads_manifest.json")
                os.replace(manifest_path, bak_m)
                backups.append((manifest_path, bak_m))
            if os.path.exists(INDEX_HTML):
                bak_h = os.path.join(backup_dir, "index.html")
                os.replace(INDEX_HTML, bak_h)
                backups.append((INDEX_HTML, bak_h))

            for fname, stage_path in staged_files:
                dst_p = os.path.join(PUB_TILES, fname)
                os.replace(stage_path, dst_p)
                replaced.append(dst_p)
            os.replace(manifest_stage, manifest_path)
            replaced.append(manifest_path)
            os.replace(html_stage, INDEX_HTML)
            replaced.append(INDEX_HTML)
            swap_succeeded = True
        except Exception as swap_err:
            for dst_p in replaced:
                if os.path.exists(dst_p):
                    try:
                        os.remove(dst_p)
                    except OSError as rm_err:
                        rollback_errors.append(f"remove {dst_p}: {rm_err}")
            for live_p, bak_p in backups:
                if os.path.exists(bak_p):
                    try:
                        os.replace(bak_p, live_p)
                    except OSError as rest_err:
                        rollback_errors.append(f"restore {bak_p} -> {live_p}: {rest_err}")
            if rollback_errors:
                raise RuntimeError(
                    f"Swap failed ({swap_err}) AND rollback had errors ({'; '.join(rollback_errors)}). "
                    f"Backup preserved intact at: {backup_dir}"
                ) from swap_err
            raise
        finally:
            if (swap_succeeded or not rollback_errors) and os.path.exists(backup_dir):
                shutil.rmtree(backup_dir, ignore_errors=True)
    finally:
        if os.path.exists(stage_dir):
            shutil.rmtree(stage_dir, ignore_errors=True)

    print(f"Synced {manifest_path} and {INDEX_HTML} with {len(part_bounds)} regional bounds.", flush=True)
    print("ROAD_PART_BOUNDS =", json.dumps(part_bounds), flush=True)
    print(f"Regional split complete: {len(parts)} parts ({total_road_bytes/1024/1024:.2f} MiB total) in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
