import gzip
import json
import os
import shutil
import time
from collections import Counter, defaultdict
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer


def extract_mvt_layer_names(gz_bytes):
    """Decompress gzipped MVT and extract layer names to verify gzip integrity and actual per-layer presence."""
    raw = gzip.decompress(gz_bytes)
    names = set()
    i = 0
    n = len(raw)

    def read_varint(buf, pos, limit):
        shift = 0
        val = 0
        while True:
            if pos >= limit:
                raise ValueError("Truncated varint in MVT payload")
            b = buf[pos]
            pos += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val, pos
            shift += 7

    while i < n:
        tag, i = read_varint(raw, i, n)
        fn, wt = tag >> 3, tag & 7
        if wt == 2:
            ln, i = read_varint(raw, i, n)
            if i + ln > n:
                raise ValueError(f"Truncated MVT message (declared {ln} bytes, remaining {n - i})")
            sub = raw[i : i + ln]
            i += ln
            if fn == 3:  # Tile.Layer
                j = 0
                m = len(sub)
                while j < m:
                    t2, j = read_varint(sub, j, m)
                    f2, w2 = t2 >> 3, t2 & 7
                    if w2 == 2:
                        l2, j = read_varint(sub, j, m)
                        if j + l2 > m:
                            raise ValueError(f"Truncated MVT layer field (declared {l2} bytes, remaining {m - j})")
                        if f2 == 1:  # Layer.name
                            names.add(sub[j : j + l2].decode("utf-8", "replace"))
                        j += l2
                    elif w2 == 0:
                        _, j = read_varint(sub, j, m)
                    elif w2 == 1:
                        if j + 8 > m:
                            raise ValueError("Truncated 64-bit field in MVT layer")
                        j += 8
                    elif w2 == 5:
                        if j + 4 > m:
                            raise ValueError("Truncated 32-bit field in MVT layer")
                        j += 4
                    else:
                        raise ValueError(f"Unsupported MVT layer wire type {w2}")
        elif wt == 0:
            _, i = read_varint(raw, i, n)
        elif wt == 1:
            if i + 8 > n:
                raise ValueError("Truncated 64-bit field in MVT tile")
            i += 8
        elif wt == 5:
            if i + 4 > n:
                raise ValueError("Truncated 32-bit field in MVT tile")
            i += 4
        else:
            raise ValueError(f"Unsupported MVT tile wire type {wt}")
    return names

EXPECTED_ZOOMS = set(range(5, 14))
GITHUB_MAX_BYTES = 100 * 1000 * 1000

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
PUB_TILES = os.path.join(REPO_ROOT, "public", "tiles")
TMP_RAIL = os.path.join(DATA_ROOT, "tmp_tiles_railways")
OUT_FILE = os.path.join(PUB_TILES, "japan_railways.pmtiles")
os.makedirs(PUB_TILES, exist_ok=True)

RAILWAY_FIELDS = {
    "c": "Number", "l": "String", "o": "String", "k": "String",
    "sy": "Number", "ey": "Number", "op": "Number", "ab": "Number", "pa": "Number",
}
ABANDONED_FIELDS = {
    "c": "Number", "l": "String", "o": "String", "k": "String",
    "ab": "Number", "op": "Number", "re": "Number",
}
STATION_FIELDS = {
    "s": "String", "c": "Number", "n": "Number", "l": "String", "o": "String",
    "sy": "Number", "ey": "Number", "c1": "Number", "c2": "Number", "c3": "Number", "c4": "Number",
    "op": "Number", "ab": "Number", "rn": "String", "ry": "Number",
}


def main():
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
                y_str = fn[:-7]
                if not y_str.isdigit():
                    continue
                y = int(y_str)
                entries.append((zxy_to_tileid(z, x, y), z, os.path.join(x_path, fn)))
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

    manifest_path = os.path.join(TMP_RAIL, "tile_manifest.json")
    if not os.path.exists(manifest_path):
        raise RuntimeError(f"Required tile_manifest.json not found in {TMP_RAIL}; build_railways_pmtiles.mjs may have aborted.")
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
    lzc = manifest.get("layerZoomCounts") or {}
    for lname, req_zooms in (("railways", range(5, 14)), ("abandoned", range(5, 14)), ("stations", range(8, 14))):
        lc = lzc.get(lname) or {}
        miss_l = [z for z in req_zooms if int(lc.get(str(z), 0)) == 0]
        if miss_l:
            raise RuntimeError(f"Layer '{lname}' missing zoom levels {miss_l} in tile_manifest.json; aborting.")

    min_z, max_z = min(zooms_seen), max(zooms_seen)
    zoom_summary = ", ".join(f"z{z}:{zoom_counts[z]}" for z in sorted(zooms_seen))

    entries.sort(key=lambda e: e[0])
    tmp_out = OUT_FILE + ".tmp"
    print(f"Packing & verifying {len(entries):,} railway tiles ({zoom_summary}) -> {OUT_FILE}...", flush=True)

    actual_layer_zoom = defaultdict(Counter)
    try:
        with open(tmp_out, "wb") as f:
            writer = Writer(f)
            for tid, z, fpath in entries:
                with open(fpath, "rb") as tf:
                    gz_bytes = tf.read()
                for lname in extract_mvt_layer_names(gz_bytes):
                    actual_layer_zoom[lname][z] += 1
                writer.write_tile(tid, gz_bytes)
            expected_spec = {
                "railways": set(range(5, 14)),
                "abandoned": set(range(5, 14)),
                "stations": set(range(8, 14)),
            }
            norm_manifest = {
                lname: {int(z_k): int(cnt) for z_k, cnt in (zmap or {}).items() if int(cnt) > 0}
                for lname, zmap in lzc.items()
            }
            norm_actual = {
                lname: {int(z_k): int(cnt) for z_k, cnt in zmap.items() if int(cnt) > 0}
                for lname, zmap in actual_layer_zoom.items()
            }
            if set(norm_manifest.keys()) != set(expected_spec.keys()):
                raise RuntimeError(
                    f"Manifest layer set {sorted(norm_manifest.keys())} != expected {sorted(expected_spec.keys())}"
                )
            for lname, exp_zs in expected_spec.items():
                if set(norm_manifest[lname].keys()) != exp_zs:
                    raise RuntimeError(
                        f"Manifest layer '{lname}' zooms {sorted(norm_manifest[lname].keys())} != expected {sorted(exp_zs)}"
                    )
            if norm_actual != norm_manifest:
                raise RuntimeError(
                    f"Actual MVT layer/zoom counts mismatch vs manifest:\n  actual={norm_actual}\n  manifest={norm_manifest}"
                )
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
                        {"id": "railways", "minzoom": min_z, "maxzoom": max_z, "fields": RAILWAY_FIELDS},
                        {"id": "abandoned", "minzoom": min_z, "maxzoom": max_z, "fields": ABANDONED_FIELDS},
                        {"id": "stations", "minzoom": 8, "maxzoom": max_z, "fields": STATION_FIELDS},
                    ],
                },
            )
        sz = os.path.getsize(tmp_out)
        if sz < 100_000:
            raise RuntimeError(f"Packed PMTiles unexpectedly small ({sz} bytes); aborting.")
        if sz >= GITHUB_MAX_BYTES:
            raise RuntimeError(f"Packed railway PMTiles exceeds 100 MB GitHub limit ({sz:,} bytes); aborting.")
        os.replace(tmp_out, OUT_FILE)
    except Exception:
        if os.path.exists(tmp_out):
            os.remove(tmp_out)
        raise

    mib = sz / 1024 / 1024
    print(f"[OK] {OUT_FILE}: {mib:.2f} MiB ({sz:,} bytes) in {time.time()-t0:.1f}s", flush=True)
    shutil.rmtree(TMP_RAIL, ignore_errors=True)
    print("Cleaned up temporary railway tile directory.", flush=True)


if __name__ == "__main__":
    main()
