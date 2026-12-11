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

YOUTO_FILE_RE = re.compile(r"(?:^|/)\d+_youto\.gml$", re.IGNORECASE)


def lon2tile(lon, z):
    return int(((lon + 180.0) / 360.0) * (1 << z))


def lat2tile(lat, z):
    rad = math.radians(lat)
    return int(((1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0) * (1 << z))


def download_pref(pref_code):
    fname = f"A55-24_{pref_code:02d}000_GML.zip"
    out_path = os.path.join(RAW_A55_DIR, fname)
    if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
        return pref_code, out_path, True
    url = f"https://nlftp.mlit.go.jp/ksj/gml/data/A55/A55-24/{fname}"
    tmp_path = out_path + ".part"
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp, open(tmp_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
            os.replace(tmp_path, out_path)
            return pref_code, out_path, False
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            if attempt == 2:
                raise RuntimeError(f"Failed downloading {url}: {e}") from e
            time.sleep(1.5 * (attempt + 1))


def parse_poslist(text):
    if not text:
        return None
    nums = text.split()
    n = len(nums)
    if n < 9:
        return None
    # EPSG:6697 3D coordinates: lat lon h ...
    ring = []
    prev = None
    for i in range(0, n - 2, 3):
        lat = round(float(nums[i]), 5)
        lon = round(float(nums[i + 1]), 5)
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
    return ring


def parse_bcr(text):
    if not text:
        return None
    try:
        v = float(text.strip())
    except ValueError:
        return None
    if 0.1 <= v <= 1.0:
        return int(round(v * 100))
    if 10 <= v <= 100:
        return int(round(v))
    return None


def parse_far(text):
    if not text:
        return None
    try:
        v = float(text.strip())
    except ValueError:
        return None
    if 0.45 <= v <= 20.0:
        return int(round(v * 100))
    if 50 <= v <= 2000:
        return int(round(v))
    return None


def parse_pref_zip(args):
    pref_code, zip_path = args
    features = []
    muni_count = 0
    with zipfile.ZipFile(zip_path) as zf:
        gml_names = [n for n in zf.namelist() if YOUTO_FILE_RE.search(n)]
        for name in gml_names:
            muni_count += 1
            try:
                root = ET.fromstring(zf.read(name))
            except ET.ParseError:
                continue
            for ud in root.findall(".//urf:UseDistrict", NS):
                fn_txt = (ud.findtext("urf:function", "", NS) or "").strip()
                if not fn_txt.isdigit():
                    continue
                code = int(fn_txt)
                if code < 1 or code > 13:
                    continue
                bcr = parse_bcr(ud.findtext("urf:buildingCoverageRate", "", NS))
                far = parse_far(ud.findtext("urf:floorAreaRate", "", NS))
                props = {"c": code}
                if bcr is not None:
                    props["b"] = bcr
                if far is not None:
                    props["f"] = far

                for poly in ud.findall(".//gml:Polygon", NS):
                    ext_el = poly.find("gml:exterior/gml:LinearRing/gml:posList", NS)
                    if ext_el is None or not ext_el.text:
                        continue
                    ext_ring = parse_poslist(ext_el.text)
                    if not ext_ring:
                        continue
                    rings = [ext_ring]
                    for int_el in poly.findall("gml:interior/gml:LinearRing/gml:posList", NS):
                        if int_el.text:
                            ir = parse_poslist(int_el.text)
                            if ir:
                                rings.append(ir)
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
    return pref_code, muni_count, features


def main():
    t0 = time.time()
    print("=== 1. Downloading A55-24 (47 prefectures) ===", flush=True)
    zip_paths = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for pref_code, path, cached in ex.map(download_pref, range(1, 48)):
            zip_paths.append((pref_code, path))
            if not cached or pref_code % 15 == 0:
                mb = os.path.getsize(path) / 1024 / 1024
                tag = "CACHED" if cached else "OK"
                print(f"  [{tag}] pref {pref_code:02d}: {mb:.1f} MB", flush=True)
    print(f"All 47 prefectures ready in {time.time() - t0:.1f}s!", flush=True)

    print("=== 2. Extracting UseDistrict polygons into z8 chunks ===", flush=True)
    if os.path.exists(CHUNKS_DIR):
        for fn in os.listdir(CHUNKS_DIR):
            os.remove(os.path.join(CHUNKS_DIR, fn))
    os.makedirs(CHUNKS_DIR, exist_ok=True)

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
                os.path.join(CHUNKS_DIR, f"z{CHUNK_Z}_{tx}_{ty}.ndjson"),
                "a",
                encoding="utf-8",
                buffering=65536,
            )
            open_files[key] = fh
        return fh

    t1 = time.time()
    total_polys = 0
    total_munis = 0
    empty_prefs = []

    with concurrent.futures.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
        for pref_code, muni_cnt, feats in ex.map(parse_pref_zip, zip_paths):
            total_munis += muni_cnt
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
                    f"  parsed pref {pref_code:02d}/47 | munis={total_munis:,} | polys={total_polys:,} [{time.time()-t1:.1f}s]",
                    flush=True,
                )

    for fh in open_files.values():
        fh.close()

    chunk_files = [f for f in os.listdir(CHUNKS_DIR) if f.endswith(".ndjson")]
    total_mb = sum(os.path.getsize(os.path.join(CHUNKS_DIR, f)) for f in chunk_files) / 1024 / 1024
    print(
        f"Done in {time.time()-t0:.1f}s! {total_munis:,} municipalities -> {total_polys:,} zoning polygons in {len(chunk_files)} z8 chunks ({total_mb:.1f} MB)",
        flush=True,
    )
    if empty_prefs:
        print(f"WARNING: prefectures with 0 polygons: {empty_prefs}", flush=True)


if __name__ == "__main__":
    main()
