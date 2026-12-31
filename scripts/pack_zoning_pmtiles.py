import json
import os
import shutil
import time
from collections import Counter
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

EXPECTED_ZOOMS = set(range(8, 14))
GITHUB_MAX_BYTES = 100 * 1000 * 1000

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
PUB_TILES = os.path.join(REPO_ROOT, "public", "tiles")
TMP_ZONING = os.path.join(DATA_ROOT, "tmp_tiles_zoning")
OUT_FILE = os.path.join(PUB_TILES, "japan_zoning.pmtiles")
os.makedirs(PUB_TILES, exist_ok=True)


def main():
    if not os.path.isdir(TMP_ZONING):
        raise RuntimeError(f"Temporary tile directory not found: {TMP_ZONING}. Run build_zoning_pmtiles.mjs first.")

    t0 = time.time()
    entries = []
    zoom_counts = Counter()
    for z_str in os.listdir(TMP_ZONING):
        z_path = os.path.join(TMP_ZONING, z_str)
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
                entries.append((zxy_to_tileid(z, x, y), os.path.join(x_path, fn)))
                zoom_counts[z] += 1

    if not entries:
        raise RuntimeError(f"No .pbf.gz tiles found in {TMP_ZONING}; aborting without touching {OUT_FILE}.")
    zooms_seen = set(zoom_counts.keys())
    missing_zooms = sorted(EXPECTED_ZOOMS - zooms_seen)
    extra_zooms = sorted(zooms_seen - EXPECTED_ZOOMS)
    if missing_zooms or extra_zooms:
        raise RuntimeError(
            f"Invalid zoning zoom coverage (missing={missing_zooms}, extra={extra_zooms}, expected=8..13); aborting."
        )

    manifest_path = os.path.join(TMP_ZONING, "tile_manifest.json")
    if not os.path.exists(manifest_path):
        raise RuntimeError(f"Required tile_manifest.json not found in {TMP_ZONING}; build_zoning_pmtiles.mjs may have aborted.")
    with open(manifest_path, encoding="utf-8") as mf:
        manifest = json.load(mf)
    exp_total = int(manifest.get("totalTiles", -1))
    if exp_total != len(entries):
        raise RuntimeError(f"Tile count mismatch vs tile_manifest.json: scanned={len(entries)} != expected={exp_total}")
    manifest_zcounts = {int(k): int(v) for k, v in (manifest.get("zoomCounts") or {}).items()}
    if set(manifest_zcounts.keys()) != EXPECTED_ZOOMS:
        raise RuntimeError(f"Manifest zoom keys {sorted(manifest_zcounts.keys())} != expected {sorted(EXPECTED_ZOOMS)}")
    for z, exp_cnt in manifest_zcounts.items():
        if zoom_counts[z] != exp_cnt:
            raise RuntimeError(f"Zoom z{z} count mismatch: scanned={zoom_counts[z]} != expected={exp_cnt}")

    min_z, max_z = min(zooms_seen), max(zooms_seen)
    zoom_summary = ", ".join(f"z{z}:{zoom_counts[z]}" for z in sorted(zooms_seen))
    entries.sort(key=lambda e: e[0])
    tmp_out = OUT_FILE + ".tmp"
    print(f"Packing {len(entries):,} zoning tiles ({zoom_summary}) -> {OUT_FILE}...", flush=True)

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
                    "name": "zoning",
                    "description": "2024 Nationwide Urban Planning Use Districts (MLIT A55-24)",
                    "format": "pbf",
                    "type": "overlay",
                    "vector_layers": [{
                        "id": "zoning",
                        "minzoom": min_z,
                        "maxzoom": max_z,
                        "fields": {"c": "Number", "b": "Number", "f": "Number"},
                    }],
                },
            )
        sz = os.path.getsize(tmp_out)
        if sz < 100_000:
            raise RuntimeError(f"Packed zoning PMTiles unexpectedly small ({sz} bytes); aborting.")
        if sz >= GITHUB_MAX_BYTES:
            raise RuntimeError(f"Packed zoning PMTiles exceeds 100 MB GitHub limit ({sz:,} bytes); aborting.")
        os.replace(tmp_out, OUT_FILE)
    except Exception:
        if os.path.exists(tmp_out):
            os.remove(tmp_out)
        raise

    mib = sz / 1024 / 1024
    print(f"[OK] {OUT_FILE}: {mib:.2f} MiB ({sz:,} bytes) in {time.time()-t0:.1f}s", flush=True)
    shutil.rmtree(TMP_ZONING, ignore_errors=True)
    print("Cleaned up temporary zoning tile directory.", flush=True)


if __name__ == "__main__":
    main()
