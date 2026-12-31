import concurrent.futures
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
RAW_A55_DIR = os.path.join(DATA_ROOT, "raw", "a55")
CHUNKS_DIR = os.path.join(DATA_ROOT, "chunks_zoning")
os.makedirs(RAW_A55_DIR, exist_ok=True)

HEADERS = {"User-Agent": "japan-landprice-map/2.0"}
CHUNK_Z = 8
NS = {
    "urf": "https://www.geospatial.jp/iur/urf/3.0",
    "gml": "http://www.opengis.net/gml",
}

YOUTO_FILE_RE = re.compile(r"(?:^|/)(\d+)_youto\.gml$", re.IGNORECASE)

# Verified A55-24 source anomaly: Yokosuka City (14201) stores urf:floorAreaRate scaled by 1/10
# (e.g., 0.08=80%, 0.2=200%, 0.6=600%, 0.8=800% across 311 polygons; all other 1,213 municipalities are normal).
KNOWN_FAR_10X_MUNIS_A55_24 = {"14201"}


def lon2tile(lon, z):
    return int(((lon + 180.0) / 360.0) * (1 << z))


def lat2tile(lat, z):
    rad = math.radians(lat)
    return int(((1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0) * (1 << z))


def is_valid_zip(path):
    if not os.path.exists(path) or os.path.getsize(path) <= 10_000:
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            return any(YOUTO_FILE_RE.search(n) for n in zf.namelist())
    except (zipfile.BadZipFile, OSError):
        return False


def download_pref(pref_code):
    fname = f"A55-24_{pref_code:02d}000_GML.zip"
    out_path = os.path.join(RAW_A55_DIR, fname)
    if is_valid_zip(out_path):
        return pref_code, out_path, True
    url = f"https://nlftp.mlit.go.jp/ksj/gml/data/A55/A55-24/{fname}"
    tmp_path = out_path + ".part"
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                expected_len = int(resp.headers.get("Content-Length") or 0)
                got = 0
                with open(tmp_path, "wb") as f:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
            if expected_len > 0 and got != expected_len:
                raise RuntimeError(f"Truncated download for {fname}: got {got} != expected {expected_len}")
            if not is_valid_zip(tmp_path):
                raise RuntimeError(f"Downloaded file {fname} is not a valid A55-24 GML archive")
            os.replace(tmp_path, out_path)
            return pref_code, out_path, False
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            if attempt == 2:
                raise RuntimeError(f"Failed downloading {url}: {e}") from e
            time.sleep(1.5 * (attempt + 1))


def ring_signed_area2_scaled(ring):
    """Exact integer-scaled 2x signed area (1e-6 deg grid) avoiding floating-point cancellation on collinear points."""
    x0 = round(ring[0][0] * 1_000_000)
    y0 = round(ring[0][1] * 1_000_000)
    area2 = 0
    for i in range(len(ring) - 1):
        ax = round(ring[i][0] * 1_000_000) - x0
        ay = round(ring[i][1] * 1_000_000) - y0
        bx = round(ring[i + 1][0] * 1_000_000) - x0
        by = round(ring[i + 1][1] * 1_000_000) - y0
        area2 += ax * by - bx * ay
    return area2


def parse_poslist(el, default_dim=3):
    if el is None or not el.text:
        return None
    dim_attr = el.attrib.get("srsDimension")
    dim = int(dim_attr) if (dim_attr and dim_attr.isdigit()) else default_dim
    if dim not in (2, 3):
        return None
    nums = el.text.split()
    n = len(nums)
    if n < dim * 3 or (n % dim) != 0:
        return None
    # EPSG:6697 coordinates: lat lon [h] ... (6 decimal places ≈ 0.1m prevents narrow-polygon collapse)
    ring = []
    prev = None
    for i in range(0, n, dim):
        try:
            lat_f = float(nums[i])
            lon_f = float(nums[i + 1])
        except ValueError:
            return None
        if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
            return None
        if not (120.0 <= lon_f <= 155.0 and 20.0 <= lat_f <= 48.0):
            return None
        lat = round(lat_f, 6)
        lon = round(lon_f, 6)
        pt = [lon, lat]
        if pt != prev:
            ring.append(pt)
            prev = pt
    if len(ring) < 3:
        return None
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    if len(ring) < 4:
        return None
    if ring_signed_area2_scaled(ring) == 0:
        return None
    return ring


def parse_bcr(text):
    if not text or not text.strip():
        return None, False
    try:
        v = float(text.strip())
    except ValueError:
        return None, True
    if not math.isfinite(v) or v <= 0:
        return None, True
    if 0.1 <= v <= 1.0:
        return int(round(v * 100)), False
    if 10 <= v <= 100:
        return int(round(v)), False
    return None, True


def parse_far(text, muni_code=""):
    if not text or not text.strip():
        return None, False
    try:
        v = float(text.strip())
    except ValueError:
        return None, True
    if not math.isfinite(v) or v <= 0:
        return None, True
    # Verified A55-24 unit anomaly for Yokosuka City (14201): values stored as 1/10 of multiplier
    if muni_code in KNOWN_FAR_10X_MUNIS_A55_24 and 0.05 <= v <= 2.0:
        return int(round(v * 1000)), False
    if 0.45 <= v <= 20.0:
        return int(round(v * 100)), False
    if 50 <= v <= 2000:
        return int(round(v)), False
    return None, True


def parse_pref_zip(args):
    pref_code, zip_path = args
    features = []
    stats = {
        "gml_found": 0,
        "gml_parsed": 0,
        "gml_errors": 0,
        "skipped_code": 0,
        "degenerate_ext": 0,
        "degenerate_int": 0,
        "weird_bcr": 0,
        "weird_far": 0,
    }
    with zipfile.ZipFile(zip_path) as zf:
        gml_names = sorted(n for n in zf.namelist() if YOUTO_FILE_RE.search(n))
        stats["gml_found"] = len(gml_names)
        for name in gml_names:
            m = YOUTO_FILE_RE.search(name)
            muni_code = m.group(1) if m else ""
            try:
                root = ET.fromstring(zf.read(name))
            except ET.ParseError:
                stats["gml_errors"] += 1
                continue
            stats["gml_parsed"] += 1

            # Inspect envelope srsDimension if present (EPSG:6697 is 3D)
            env = root.find(".//gml:Envelope", NS)
            default_dim = 3
            if env is not None:
                sd = env.attrib.get("srsDimension")
                if sd and sd.isdigit():
                    default_dim = int(sd)

            for ud in root.findall(".//urf:UseDistrict", NS):
                fn_txt = (ud.findtext("urf:function", "", NS) or "").strip()
                if not fn_txt.isdigit():
                    stats["skipped_code"] += 1
                    continue
                code = int(fn_txt)
                if code < 1 or code > 13:
                    stats["skipped_code"] += 1
                    continue
                bcr, bad_b = parse_bcr(ud.findtext("urf:buildingCoverageRate", "", NS))
                far, bad_f = parse_far(ud.findtext("urf:floorAreaRate", "", NS), muni_code)
                if bad_b:
                    stats["weird_bcr"] += 1
                if bad_f:
                    stats["weird_far"] += 1
                props = {"c": code}
                if bcr is not None:
                    props["b"] = bcr
                if far is not None:
                    props["f"] = far

                for poly in ud.findall(".//gml:Polygon", NS):
                    ext_el = poly.find("gml:exterior/gml:LinearRing/gml:posList", NS)
                    ext_ring = parse_poslist(ext_el, default_dim)
                    if not ext_ring:
                        stats["degenerate_ext"] += 1
                        continue
                    rings = [ext_ring]
                    for int_el in poly.findall("gml:interior/gml:LinearRing/gml:posList", NS):
                        ir = parse_poslist(int_el, default_dim)
                        if ir:
                            rings.append(ir)
                        else:
                            stats["degenerate_int"] += 1
                    lons = [pt[0] for pt in ext_ring]
                    lats = [pt[1] for pt in ext_ring]
                    x0, x1 = lon2tile(min(lons), CHUNK_Z), lon2tile(max(lons), CHUNK_Z)
                    y0, y1 = lat2tile(max(lats), CHUNK_Z), lat2tile(min(lats), CHUNK_Z)
                    line = json.dumps(
                        {
                            "type": "Feature",
                            "geometry": {"type": "Polygon", "coordinates": rings},
                            "properties": props,
                        },
                        separators=(",", ":"),
                    )
                    features.append((x0, x1, y0, y1, line))
    return pref_code, stats, features


def main():
    t0 = time.time()
    print("=== 1. Downloading A55-24 (47 prefectures) ===", flush=True)
    zip_paths = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for pref_code, path, cached in ex.map(download_pref, range(1, 48)):
            zip_paths.append((pref_code, path))
            if not cached or pref_code % 15 == 0:
                mib = os.path.getsize(path) / 1024 / 1024
                tag = "CACHED" if cached else "OK"
                print(f"  [{tag}] pref {pref_code:02d}: {mib:.1f} MiB", flush=True)
    print(f"All 47 prefectures ready in {time.time() - t0:.1f}s!", flush=True)

    print("=== 2. Extracting UseDistrict polygons into z8 chunks ===", flush=True)
    bak_chunks = CHUNKS_DIR + "_bak"
    if os.path.isdir(bak_chunks) and os.listdir(bak_chunks):
        raise RuntimeError(
            f"Unrecovered backup directory exists at {bak_chunks}. "
            "Restore or remove it before re-running build_japan_zoning.py."
        )
    tmp_chunks = CHUNKS_DIR + "_tmp"
    if os.path.exists(tmp_chunks):
        for fn in os.listdir(tmp_chunks):
            os.remove(os.path.join(tmp_chunks, fn))
    os.makedirs(tmp_chunks, exist_ok=True)

    open_files = {}

    def get_fh(tx, ty):
        key = (tx, ty)
        fh = open_files.get(key)
        if fh is None:
            if len(open_files) >= 128:
                k0, f0 = next(iter(open_files.items()))
                f0.close()
                del open_files[k0]
            fh = open(
                os.path.join(tmp_chunks, f"z{CHUNK_Z}_{tx}_{ty}.ndjson"),
                "a",
                encoding="utf-8",
                buffering=65536,
            )
            open_files[key] = fh
        return fh

    t1 = time.time()
    total_polys = 0
    agg = {
        "gml_found": 0, "gml_parsed": 0, "gml_errors": 0,
        "skipped_code": 0, "degenerate_ext": 0, "degenerate_int": 0,
        "weird_bcr": 0, "weird_far": 0,
    }
    empty_prefs = []

    try:
        with concurrent.futures.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
            for pref_code, stats, feats in ex.map(parse_pref_zip, zip_paths):
                for k in agg:
                    agg[k] += stats[k]
                total_polys += len(feats)
                if len(feats) == 0:
                    empty_prefs.append(pref_code)
                for x0, x1, y0, y1, line in feats:
                    out = line + "\n"
                    for tx in range(x0, x1 + 1):
                        for ty in range(y0, y1 + 1):
                            get_fh(tx, ty).write(out)
                if pref_code % 10 == 0 or pref_code == 47:
                    print(
                        f"  parsed pref {pref_code:02d}/47 | munis={agg['gml_parsed']:,}/{agg['gml_found']:,} | polys={total_polys:,} [{time.time()-t1:.1f}s]",
                        flush=True,
                    )
    finally:
        for fh in open_files.values():
            fh.close()

    if agg["gml_errors"] > 0 or empty_prefs:
        raise RuntimeError(
            f"A55-24 parse failed validation: gml_errors={agg['gml_errors']}, empty_prefs={empty_prefs}. "
            f"Existing chunks at {CHUNKS_DIR} were NOT overwritten."
        )

    # Swap staged chunks directory atomically via backup with rollback on error
    moved_old = False
    swap_ok = False
    try:
        if os.path.exists(CHUNKS_DIR):
            os.replace(CHUNKS_DIR, bak_chunks)
            moved_old = True
        os.replace(tmp_chunks, CHUNKS_DIR)
        swap_ok = True
    except Exception as swap_err:
        if moved_old and not os.path.exists(CHUNKS_DIR) and os.path.exists(bak_chunks):
            try:
                os.replace(bak_chunks, CHUNKS_DIR)
                moved_old = False
            except OSError as rest_err:
                raise RuntimeError(
                    f"Chunk swap failed ({swap_err}) AND rollback failed ({rest_err}). Backup preserved at {bak_chunks}."
                ) from swap_err
        raise
    finally:
        if swap_ok and moved_old and os.path.exists(bak_chunks):
            import shutil
            shutil.rmtree(bak_chunks, ignore_errors=True)

    chunk_files = [f for f in os.listdir(CHUNKS_DIR) if f.endswith(".ndjson")]
    total_mib = sum(os.path.getsize(os.path.join(CHUNKS_DIR, f)) for f in chunk_files) / 1024 / 1024
    print(
        f"Done in {time.time()-t0:.1f}s! {agg['gml_parsed']:,}/{agg['gml_found']:,} municipalities -> "
        f"{total_polys:,} zoning polygons in {len(chunk_files)} z8 chunks ({total_mib:.1f} MiB)\n"
        f"  QA stats: gml_errors={agg['gml_errors']}, skipped_code={agg['skipped_code']}, "
        f"degenerate_ext={agg['degenerate_ext']}, degenerate_int={agg['degenerate_int']}, "
        f"weird_bcr={agg['weird_bcr']}, weird_far={agg['weird_far']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
