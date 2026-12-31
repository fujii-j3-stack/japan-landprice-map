import concurrent.futures
import csv
import io
import json
import math
import os
import shutil
import struct
import time
import urllib.error
import urllib.request
import zipfile
from collections import Counter, defaultdict

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
RAW_M500_DIR = os.path.join(DATA_ROOT, "raw", "mesh500r6")
RAW_ESTAT_DIR = os.path.join(DATA_ROOT, "raw", "estat_500m")
CHUNKS_DIR = os.path.join(DATA_ROOT, "chunks_pop500m")
COARSE_OUT = os.path.join(DATA_ROOT, "processed", "japan_pop_coarse.geojson")
MACRO_OUT = os.path.join(DATA_ROOT, "processed", "japan_pop_macro.geojson")
os.makedirs(RAW_M500_DIR, exist_ok=True)
os.makedirs(RAW_ESTAT_DIR, exist_ok=True)
os.makedirs(os.path.dirname(COARSE_OUT), exist_ok=True)

HEADERS = {"User-Agent": "japan-landprice-map/2.0"}
CHUNK_Z = 8

# e-Stat 500m (4th-order) census mesh statistics (1995-2020, 5-year intervals)
# Official national census totals used as strict integrity assertions against missing mesh1 archives.
ESTAT_YEARS = [
    (1995, "p95", "T000752", 125_570_246),
    (2000, "p00", "T000386", 126_925_843),
    (2005, "p05", "T000387", 127_767_994),
    (2010, "p10", "T000609", 128_057_352),
    (2015, "p15", "T000847", 127_094_745),
    (2020, "p20", "T001101", 126_146_099),
]
EXPECTED_MLIT_MESH1_COUNT = 151
EXPECTED_MLIT_PTN_2020 = 126_146_099

# MLIT mesh500r6 future population projection years (2020 base + 2025..2050)
FUTURE_YEARS = [
    (2020, "f20", "PTN_2020"),
    (2025, "f25", "PTN_2025"),
    (2030, "f30", "PTN_2030"),
    (2035, "f35", "PTN_2035"),
    (2040, "f40", "PTN_2040"),
    (2045, "f45", "PTN_2045"),
    (2050, "f50", "PTN_2050"),
]


def lon2tile(lon, z):
    return int(((lon + 180.0) / 360.0) * (1 << z))


def lat2tile(lat, z):
    rad = math.radians(lat)
    return int(((1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0) * (1 << z))


def mesh500_bbox(code):
    """Exact JIS X 0410 4th-order (500m / half-grid) mesh bounding box (w, s, e, n) in WGS84/JGD2011 degrees."""
    if len(code) != 9 or not code.isdigit():
        raise ValueError(f"Invalid 500m mesh code: {code!r}")
    p1 = int(code[0:2])
    p2 = int(code[2:4])
    q1 = int(code[4])
    q2 = int(code[5])
    r1 = int(code[6])
    r2 = int(code[7])
    h = int(code[8])
    if h not in (1, 2, 3, 4):
        raise ValueError(f"Invalid 4th-order quadrant in mesh code: {code!r}")

    lat_s = p1 * (2.0 / 3.0) + q1 * (5.0 / 60.0) + r1 * (30.0 / 3600.0) + ((h - 1) // 2) * (15.0 / 3600.0)
    lon_w = (p2 + 100.0) + q2 * (7.5 / 60.0) + r2 * (45.0 / 3600.0) + ((h - 1) % 2) * (22.5 / 3600.0)
    lat_n = lat_s + (15.0 / 3600.0)
    lon_e = lon_w + (22.5 / 3600.0)
    return lon_w, lat_s, lon_e, lat_n


def coarse_key_from_mesh500(code):
    """Aggregate 4x4 500m cells (= 2x2 1km cells, ~2km square) for smooth z5..z8 overview rendering."""
    # Prefix: 1st(4) + 2nd(2) + (r1//2)(1) + (r2//2)(1)
    r1 = int(code[6]) // 2
    r2 = int(code[7]) // 2
    return f"{code[0:6]}{r1}{r2}"


def coarse_bbox(ckey):
    """Exact bounding box (w, s, e, n) of 2x2 3rd-order (~2km) coarse cell."""
    p1 = int(ckey[0:2])
    p2 = int(ckey[2:4])
    q1 = int(ckey[4])
    q2 = int(ckey[5])
    c1 = int(ckey[6])
    c2 = int(ckey[7])
    lat_s = p1 * (2.0 / 3.0) + q1 * (5.0 / 60.0) + (c1 * 2) * (30.0 / 3600.0)
    lon_w = (p2 + 100.0) + q2 * (7.5 / 60.0) + (c2 * 2) * (45.0 / 3600.0)
    lat_n = lat_s + (60.0 / 3600.0)
    lon_e = lon_w + (90.0 / 3600.0)
    return lon_w, lat_s, lon_e, lat_n


def macro_bbox(mkey):
    """Exact bounding box (w, s, e, n) of 2nd-order (~10km) macro cell (6-digit mesh code)."""
    p1 = int(mkey[0:2])
    p2 = int(mkey[2:4])
    q1 = int(mkey[4])
    q2 = int(mkey[5])
    lat_s = p1 * (2.0 / 3.0) + q1 * (5.0 / 60.0)
    lon_w = (p2 + 100.0) + q2 * (7.5 / 60.0)
    lat_n = lat_s + (5.0 / 60.0)
    lon_e = lon_w + (7.5 / 60.0)
    return lon_w, lat_s, lon_e, lat_n


def bbox_area_km2(w, s, e, n):
    """Geodesic-approximated area of a small lat/lon rectangle in km^2."""
    mid_lat_rad = math.radians((s + n) * 0.5)
    h_km = (n - s) * 110.574
    w_km = (e - w) * 111.320 * math.cos(mid_lat_rad)
    return h_km * w_km


def rect_polygon_coords(w, s, e, n):
    """RFC 7946 CCW rectangle ring rounded to 6 decimals."""
    w6, s6, e6, n6 = round(w, 6), round(s, 6), round(e, 6), round(n, 6)
    return [[[w6, s6], [e6, s6], [e6, n6], [w6, n6], [w6, s6]]]


def is_valid_zip(path, suffix):
    if not os.path.exists(path) or os.path.getsize(path) < 100:
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            return any(n.lower().endswith(suffix) for n in zf.namelist())
    except (zipfile.BadZipFile, OSError):
        return False


def download_mlit_pref(pref_code):
    fname = f"500m_mesh_2024_{pref_code:02d}_SHP.zip"
    out_path = os.path.join(RAW_M500_DIR, fname)
    if is_valid_zip(out_path, ".dbf"):
        return pref_code, out_path, True
    url = f"https://nlftp.mlit.go.jp/ksj/gml/data/m500r6/m500r6-24/{fname}"
    tmp_path = out_path + ".part"
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(4):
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
                raise RuntimeError(f"Truncated download for {fname}: got {got} != {expected_len}")
            if not is_valid_zip(tmp_path, ".dbf"):
                raise RuntimeError(f"Invalid MLIT ZIP archive: {fname}")
            os.replace(tmp_path, out_path)
            return pref_code, out_path, False
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            if attempt == 3:
                raise RuntimeError(f"Failed downloading {url}: {e}") from e
            time.sleep(1.5 * (attempt + 1))


def download_estat_mesh(year, sid, mesh1):
    """Download one e-Stat 1st-order mesh CSV ZIP. Never silently skips or caches 404 failures."""
    fname = f"{sid}_H{mesh1}.zip"
    out_path = os.path.join(RAW_ESTAT_DIR, fname)
    if is_valid_zip(out_path, ".txt"):
        return year, mesh1, out_path, "cached"

    url = f"https://www.e-stat.go.jp/gis/statmap-search/data?statsId={sid}&code={mesh1}&downloadType=2"
    tmp_path = out_path + ".part"
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                got = 0
                with open(tmp_path, "wb") as f:
                    while True:
                        chunk = resp.read(512 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
            if not is_valid_zip(tmp_path, ".txt"):
                raise RuntimeError(f"Invalid e-Stat ZIP for {sid}/{mesh1} ({got} B)")
            os.replace(tmp_path, out_path)
            return year, mesh1, out_path, "downloaded"
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            if attempt == 3:
                raise RuntimeError(f"Failed downloading {url}: {e}") from e
            time.sleep(2.0 * (attempt + 1))


def parse_mlit_pref_dbf(zip_path, verify_shp_geometry=False):
    """Read MESH_ID, PTN_2020..2050, PT00_2025/2050, PTC_2025/2050, and HITOKU2025/2050 from MLIT mesh500r6 DBF."""
    num_cols = [
        "PTN_2020", "PTN_2025", "PTN_2030", "PTN_2035", "PTN_2040", "PTN_2045", "PTN_2050",
        "PT00_2025", "PTC_2025", "PT00_2050", "PTC_2050",
    ]
    str_cols = ["MESH_ID", "HITOKU2025", "HITOKU2050"]
    want_cols = str_cols + num_cols
    rows = []
    with zipfile.ZipFile(zip_path) as zf:
        dbf_name = [n for n in zf.namelist() if n.lower().endswith(".dbf")][0]
        d = zf.read(dbf_name)
        num_rec, hdr_len, rec_len = struct.unpack("<IHH", d[4:12])
        pos, off, offsets = 32, 1, {}
        while pos < hdr_len and d[pos] != 0x0D:
            name = d[pos : pos + 11].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
            flen = d[pos + 16]
            offsets[name] = (off, flen)
            off += flen
            pos += 32

        missing_cols = [c for c in want_cols if c not in offsets]
        if missing_cols:
            raise RuntimeError(f"Missing expected columns {missing_cols} in {zip_path}")

        mid_s0, mid_s1 = offsets["MESH_ID"][0], offsets["MESH_ID"][0] + offsets["MESH_ID"][1]
        h25_s0, h25_s1 = offsets["HITOKU2025"][0], offsets["HITOKU2025"][0] + offsets["HITOKU2025"][1]
        h50_s0, h50_s1 = offsets["HITOKU2050"][0], offsets["HITOKU2050"][0] + offsets["HITOKU2050"][1]
        num_spans = [(offsets[c][0], offsets[c][0] + offsets[c][1]) for c in num_cols]

        first_valid_idx = None
        first_valid_mid = None
        for i in range(num_rec):
            base = hdr_len + i * rec_len
            if base + rec_len > len(d):
                raise RuntimeError(f"Truncated DBF in {zip_path} at record {i}/{num_rec}")
            if d[base] == 0x2A:
                continue
            mid_s = d[base + mid_s0 : base + mid_s1].decode("ascii", errors="ignore").strip()
            if len(mid_s) != 9 or not mid_s.isdigit():
                continue
            if first_valid_idx is None:
                first_valid_idx = i
                first_valid_mid = mid_s
            h25 = d[base + h25_s0 : base + h25_s1].decode("ascii", errors="ignore").strip()
            h50 = d[base + h50_s0 : base + h50_s1].decode("ascii", errors="ignore").strip()
            vals = []
            for s0, s1 in num_spans:
                raw = d[base + s0 : base + s1].decode("ascii", errors="ignore").strip()
                v = float(raw) if raw else 0.0
                if not math.isfinite(v) or v < 0:
                    raise RuntimeError(f"Invalid negative/non-finite value {raw!r} in {zip_path} mid={mid_s}")
                vals.append(v)
            # Store [f20..f50 (7), pt00_25, ptc_25, pt00_50, ptc_50, star25_flag, star50_flag]
            vals.append(1.0 if h25 == "*" else 0.0)
            vals.append(1.0 if h50 == "*" else 0.0)
            rows.append((mid_s, vals))

        # Verify our exact JIS X 0410 bbox formula matches MLIT SHP geometry to < 1e-5 deg
        if verify_shp_geometry and first_valid_idx is not None:
            shp_name = [n for n in zf.namelist() if n.lower().endswith(".shp")][0]
            shx_name = [n for n in zf.namelist() if n.lower().endswith(".shx")][0]
            shp = zf.read(shp_name)
            shx = zf.read(shx_name)
            off_w, _len_w = struct.unpack(">ii", shx[100 + first_valid_idx * 8 : 108 + first_valid_idx * 8])
            body = off_w * 2 + 8
            sx0, sy0, sx1, sy1 = struct.unpack("<4d", shp[body + 4 : body + 36])
            cx0, cy0, cx1, cy1 = mesh500_bbox(first_valid_mid)
            max_err = max(abs(sx0 - cx0), abs(sy0 - cy0), abs(sx1 - cx1), abs(sy1 - cy1))
            if max_err > 1e-5:
                raise RuntimeError(
                    f"JIS bbox mismatch vs SHP for {first_valid_mid}: err={max_err:.8f} "
                    f"shp={(sx0, sy0, sx1, sy1)} calc={(cx0, cy0, cx1, cy1)}"
                )
            print(f"  [OK] Verified JIS X 0410 bbox formula vs MLIT SHP ({first_valid_mid}, max_err={max_err:.2e} deg)", flush=True)
    return rows


def parse_estat_zip(zip_path, sid, suppressed_counter=None):
    """Parse one e-Stat 500m mesh CSV ZIP and return dict[mesh_code] = int_pop."""
    out = {}
    pop_col_name = f"{sid}001"
    with zipfile.ZipFile(zip_path) as zf:
        txt_names = [n for n in zf.namelist() if n.lower().endswith(".txt") or n.lower().endswith(".csv")]
        if not txt_names:
            raise RuntimeError(f"No .txt/.csv found in e-Stat ZIP: {zip_path}")
        raw = zf.read(txt_names[0]).decode("cp932", errors="replace")
        reader = csv.reader(io.StringIO(raw))
        header = next(reader, None)
        if not header:
            raise RuntimeError(f"Empty CSV in e-Stat ZIP: {zip_path}")
        header_clean = [h.strip().lstrip("\ufeff") for h in header]
        if "KEY_CODE" not in header_clean or pop_col_name not in header_clean:
            raise RuntimeError(f"Unexpected e-Stat header in {zip_path}: {header_clean[:8]}")
        key_idx = header_clean.index("KEY_CODE")
        pop_idx = header_clean.index(pop_col_name)
        # Skip Japanese label row (row 2)
        next(reader, None)
        for row in reader:
            if len(row) <= key_idx:
                continue
            code = row[key_idx].strip()
            if len(code) != 9 or not code.isdigit() or code[8] not in "1234":
                continue
            if len(row) <= pop_idx:
                raise RuntimeError(f"Truncated CSV row missing population column in {zip_path} code={code}: {row!r}")
            pop_s = row[pop_idx].strip()
            if not pop_s or pop_s in ("*", "-", "X"):
                if suppressed_counter is not None:
                    suppressed_counter[sid] += 1
                continue
            try:
                v = int(pop_s)
            except ValueError:
                raise RuntimeError(f"Non-integer total pop {pop_s!r} in {zip_path} code={code}")
            if v < 0:
                raise RuntimeError(f"Negative total pop {v} in {zip_path} code={code}")
            out[code] = v
    return out


def calc_aging_pct(ptc, pt00, context_label):
    """Compute 65+ ratio strictly using age-matched denominator PT00 (never PTN). Rejects out-of-range ratios."""
    if pt00 < 1.0:
        return None
    ratio = ptc / pt00
    if ratio < 0.0 or ratio > 1.005:
        raise RuntimeError(f"Aging ratio out of range for {context_label}: ptc={ptc} / pt00={pt00} = {ratio:.4f}")
    return max(0, min(100, int(round(ratio * 100.0))))


def atomic_swap_dir(src_dir, dst_dir):
    bak_dir = dst_dir + ".bak"
    if os.path.exists(bak_dir):
        raise RuntimeError(f"Unrecovered backup directory exists: {bak_dir}. Inspect and remove manually before retrying.")
    if os.path.exists(dst_dir):
        os.rename(dst_dir, bak_dir)
    try:
        os.rename(src_dir, dst_dir)
    except Exception:
        if os.path.exists(bak_dir) and not os.path.exists(dst_dir):
            os.rename(bak_dir, dst_dir)
        raise
    if os.path.exists(bak_dir):
        shutil.rmtree(bak_dir, ignore_errors=True)


def main():
    t0 = time.time()
    print("=== Step 1: Downloading MLIT mesh500r6 (47 prefectures, CC BY 4.0) ===", flush=True)
    mlit_zips = {}
    cached, dl = 0, 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(download_mlit_pref, p) for p in range(1, 48)]
        for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            p, zp, was_c = fut.result()
            mlit_zips[p] = zp
            if was_c:
                cached += 1
            else:
                dl += 1
            if idx % 10 == 0 or idx == 47:
                print(f"  MLIT progress {idx}/47 (cached={cached}, downloaded={dl}) [{time.time()-t0:.1f}s]", flush=True)

    print("=== Step 2: Aggregating MLIT mesh500r6 by MESH_ID (summing cross-boundary splits) ===", flush=True)
    # mesh_future[mid] = [f20, f25, f30, f35, f40, f45, f50, ptc25, ptc50]
    mesh_future = {}
    mlit_raw_rows = 0
    mesh1_set = set()
    for p in range(1, 48):
        rows = parse_mlit_pref_dbf(mlit_zips[p], verify_shp_geometry=(p == 13))
        mlit_raw_rows += len(rows)
        for mid, vals in rows:
            mesh1_set.add(mid[:4])
            acc = mesh_future.get(mid)
            if acc is None:
                mesh_future[mid] = vals
            else:
                for j in range(len(vals)):
                    acc[j] += vals[j]

    sum_f20 = sum(v[0] for v in mesh_future.values())
    sum_f25 = sum(v[1] for v in mesh_future.values())
    sum_f50 = sum(v[6] for v in mesh_future.values())
    print(
        f"  MLIT aggregated: {mlit_raw_rows:,} rows -> {len(mesh_future):,} unique 500m meshes "
        f"across {len(mesh1_set)} 1st-order meshes | "
        f"PTN_2020={sum_f20:,.0f}, PTN_2025={sum_f25:,.0f}, PTN_2050={sum_f50:,.0f} [{time.time()-t0:.1f}s]",
        flush=True,
    )
    if len(mesh1_set) != EXPECTED_MLIT_MESH1_COUNT:
        raise RuntimeError(f"MLIT 1st-order mesh count {len(mesh1_set)} != expected {EXPECTED_MLIT_MESH1_COUNT}")
    if abs(round(sum_f20) - EXPECTED_MLIT_PTN_2020) > 5:
        raise RuntimeError(f"MLIT PTN_2020 total {sum_f20:,.1f} != expected {EXPECTED_MLIT_PTN_2020:,}")

    mesh1_list = sorted(mesh1_set)
    jobs = [(yr, sid, m1) for yr, _k, sid, _exp in ESTAT_YEARS for m1 in mesh1_list]
    print(
        f"=== Step 3: Downloading e-Stat 500m census meshes ({len(ESTAT_YEARS)} years x {len(mesh1_list)} mesh1 = {len(jobs)} ZIPs) ===",
        flush=True,
    )
    estat_zips = {}
    st_counts = Counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(download_estat_mesh, yr, sid, m1) for yr, sid, m1 in jobs]
        for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            yr, m1, zp, st = fut.result()
            st_counts[st] += 1
            estat_zips[(yr, m1)] = zp
            if idx % 150 == 0 or idx == len(jobs):
                print(f"  e-Stat progress {idx}/{len(jobs)} ({dict(st_counts)}) [{time.time()-t0:.1f}s]", flush=True)

    print("=== Step 4: Parsing e-Stat 1995-2020 census meshes ===", flush=True)
    # mesh_hist[mid] = dict(p95=..., p00=..., ..., p20=...)
    mesh_hist = defaultdict(dict)
    suppressed_counts = Counter()
    for yr, prop_key, sid, expected_total in ESTAT_YEARS:
        y_tot = 0
        y_cells = 0
        y_zips = 0
        for m1 in mesh1_list:
            zp = estat_zips.get((yr, m1))
            if not zp:
                raise RuntimeError(f"Missing e-Stat ZIP for {yr}/{m1}; aborting.")
            y_zips += 1
            d = parse_estat_zip(zp, sid, suppressed_counts)
            for mid, pop in d.items():
                if pop > 0:
                    mesh_hist[mid][prop_key] = pop
                    y_tot += pop
                    y_cells += 1
        print(f"  e-Stat {yr} ({sid}): {y_zips}/{len(mesh1_list)} ZIPs, {y_cells:,} populated 500m cells | total_pop={y_tot:,} (expected={expected_total:,})", flush=True)
        if y_zips != len(mesh1_list):
            raise RuntimeError(f"e-Stat {yr} ZIP count mismatch: {y_zips} != {len(mesh1_list)}")
        if y_tot != expected_total:
            raise RuntimeError(f"e-Stat {yr} national total mismatch: got {y_tot:,} != expected {expected_total:,}")
    if suppressed_counts:
        raise RuntimeError(f"Unexpected suppressed total-population cells in e-Stat: {dict(suppressed_counts)}")

    print("=== Step 5: Merging 1995-2050 into z8 chunks (500m) + 2km/10km overview ===", flush=True)
    all_mids = sorted(set(mesh_future.keys()) | set(mesh_hist.keys()))
    tmp_chunks = CHUNKS_DIR + ".tmp"
    if os.path.exists(tmp_chunks):
        shutil.rmtree(tmp_chunks)
    os.makedirs(tmp_chunks, exist_ok=True)

    chunk_buffers = defaultdict(list)
    # Coarse 2km accumulator (z7..z8) and Macro 10km accumulator (z5..z6)
    coarse_acc = {}
    macro_acc = {}

    def add_to_acc(acc_map, key, hist, fut):
        ca = acc_map.get(key)
        if ca is None:
            ca = {
                "p95": 0, "p00": 0, "p05": 0, "p10": 0, "p15": 0, "p20": 0,
                "f20": 0.0, "f25": 0.0, "f30": 0.0, "f35": 0.0, "f40": 0.0, "f45": 0.0, "f50": 0.0,
                "pt00_25": 0.0, "ptc_25": 0.0, "pt00_50": 0.0, "ptc_50": 0.0,
            }
            acc_map[key] = ca
        if hist:
            for k, v in hist.items():
                ca[k] += v
        if fut:
            ca["f20"] += fut[0]
            ca["f25"] += fut[1]
            ca["f30"] += fut[2]
            ca["f35"] += fut[3]
            ca["f40"] += fut[4]
            ca["f45"] += fut[5]
            ca["f50"] += fut[6]
            ca["pt00_25"] += fut[7]
            ca["ptc_25"] += fut[8]
            ca["pt00_50"] += fut[9]
            ca["ptc_50"] += fut[10]

    emitted_500 = 0
    suppressed_o25 = 0
    suppressed_o50 = 0
    for mid in all_mids:
        hist = mesh_hist.get(mid)
        fut = mesh_future.get(mid)
        props = {}
        has_any = False

        if hist:
            for k, v in hist.items():
                if v > 0:
                    props[k] = v
                    has_any = True

        if fut:
            f_ints = [int(round(fut[j])) for j in range(7)]
            for j, (_yr, fkey, _col) in enumerate(FUTURE_YEARS):
                if f_ints[j] > 0:
                    props[fkey] = f_ints[j]
                    has_any = True
            # Aging rate (65+ %) computed strictly with age-matched PT00 denominator;
            # omit when any split record was suppressed (HITOKU='*') or PT00 < 1.0.
            pt00_25, ptc_25, pt00_50, ptc_50, star25, star50 = fut[7], fut[8], fut[9], fut[10], fut[11], fut[12]
            if star25 == 0.0 and pt00_25 >= 1.0:
                props["o25"] = calc_aging_pct(ptc_25, pt00_25, f"500m {mid} 2025")
            elif fut[1] >= 1.0:
                suppressed_o25 += 1
            if star50 == 0.0 and pt00_50 >= 1.0:
                props["o50"] = calc_aging_pct(ptc_50, pt00_50, f"500m {mid} 2050")
            elif fut[6] >= 1.0:
                suppressed_o50 += 1

        if not has_any:
            continue

        w, s, e, n = mesh500_bbox(mid)
        area_km2 = bbox_area_km2(w, s, e, n)
        props["m"] = mid
        props["a"] = round(area_km2, 3)

        feat_str = json.dumps(
            {
                "type": "Feature",
                "properties": props,
                "geometry": {"type": "Polygon", "coordinates": rect_polygon_coords(w, s, e, n)},
            },
            separators=(",", ":"),
        )
        # Assign to all z8 chunks intersecting cell bbox (usually 1, rarely 2 on z8 border)
        tx0, tx1 = lon2tile(w, CHUNK_Z), lon2tile(e, CHUNK_Z)
        ty0, ty1 = lat2tile(n, CHUNK_Z), lat2tile(s, CHUNK_Z)
        for tx in range(tx0, tx1 + 1):
            for ty in range(ty0, ty1 + 1):
                chunk_buffers[(tx, ty)].append(feat_str)
        emitted_500 += 1

        # Accumulate into 2km coarse overview cell and 10km macro overview cell
        add_to_acc(coarse_acc, coarse_key_from_mesh500(mid), hist, fut)
        add_to_acc(macro_acc, mid[:6], hist, fut)

    for (tx, ty), lines in sorted(chunk_buffers.items()):
        cpath = os.path.join(tmp_chunks, f"z{CHUNK_Z}_{tx}_{ty}.ndjson")
        with open(cpath, "w", encoding="utf-8") as cf:
            cf.write("\n".join(lines))
            cf.write("\n")

    def build_agg_features(acc_map, bbox_fn):
        out_feats = []
        for akey, ca in sorted(acc_map.items()):
            cprops = {}
            has_any = False
            for k in ("p95", "p00", "p05", "p10", "p15", "p20"):
                if ca[k] > 0:
                    cprops[k] = int(ca[k])
                    has_any = True
            for k in ("f20", "f25", "f30", "f35", "f40", "f45", "f50"):
                iv = int(round(ca[k]))
                if iv > 0:
                    cprops[k] = iv
                    has_any = True
            if not has_any:
                continue
            if ca["pt00_25"] >= 1.0:
                cprops["o25"] = calc_aging_pct(ca["ptc_25"], ca["pt00_25"], f"agg {akey} 2025")
            if ca["pt00_50"] >= 1.0:
                cprops["o50"] = calc_aging_pct(ca["ptc_50"], ca["pt00_50"], f"agg {akey} 2050")
            w, s, e, n = bbox_fn(akey)
            cprops["m"] = akey
            cprops["a"] = round(bbox_area_km2(w, s, e, n), 3)
            out_feats.append(
                {
                    "type": "Feature",
                    "properties": cprops,
                    "geometry": {"type": "Polygon", "coordinates": rect_polygon_coords(w, s, e, n)},
                }
            )
        return out_feats

    coarse_feats = build_agg_features(coarse_acc, coarse_bbox)
    macro_feats = build_agg_features(macro_acc, macro_bbox)

    tmp_coarse = COARSE_OUT + ".tmp"
    with open(tmp_coarse, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": coarse_feats}, f, separators=(",", ":"))
    os.replace(tmp_coarse, COARSE_OUT)

    tmp_macro = MACRO_OUT + ".tmp"
    with open(tmp_macro, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": macro_feats}, f, separators=(",", ":"))
    os.replace(tmp_macro, MACRO_OUT)

    atomic_swap_dir(tmp_chunks, CHUNKS_DIR)

    print(
        f"[OK] Built {emitted_500:,} 500m cells ({len(chunk_buffers)} z8 chunks; omitted aging on suppressed cells: "
        f"2025={suppressed_o25:,}, 2050={suppressed_o50:,}) + "
        f"{len(coarse_feats):,} 2km cells + {len(macro_feats):,} 10km cells in {time.time()-t0:.1f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
