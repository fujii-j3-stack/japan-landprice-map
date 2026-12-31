import json
import math
import os
import re
import statistics
import time
import zipfile
from collections import Counter, defaultdict

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
RAW_DIR = os.path.join(DATA_ROOT, "raw")
PROC_DIR = os.path.join(DATA_ROOT, "processed")
os.makedirs(PROC_DIR, exist_ok=True)

START_YEAR = 1983
END_YEAR = 2026
NUM_YEARS = END_YEAR - START_YEAR + 1  # 44 (1983..2026)

BASE_YEARS = [2000, 2010, 2015, 2020]
MIN_GROUP_SIZE = 3

L01_HIST_KEYS = [f"L01_{i:03d}" for i in range(62, 62 + NUM_YEARS)]
L02_HIST_KEYS = [f"L02_{i:03d}" for i in range(56, 56 + NUM_YEARS)]

# 20 ordinance-designated cities whose administrative wards correspond to 5-digit JIS municipality codes
DESIGNATED_CITIES = (
    "札幌市", "仙台市", "さいたま市", "千葉市", "横浜市", "川崎市", "相模原市",
    "新潟市", "静岡市", "浜松市", "名古屋市", "京都市", "大阪市", "堺市",
    "神戸市", "岡山市", "広島市", "北九州市", "福岡市", "熊本市",
)

# Municipalities whose name contains an interior 市/町/村 before the final suffix
SPECIAL_MUNIS = ("四日市市", "野々市市", "廿日市市", "大町町", "玉村町")

PREF_RE = re.compile(r"^(北海道|東京都|京都府|大阪府|[^\s　]{2,3}県)[\s　]+(.*)$")
DESIG_WARD_RE = re.compile(r"^(" + "|".join(DESIGNATED_CITIES) + r")(.+?区)")
TOKYO_WARD_RE = re.compile(r"^(.+?区)")
SPECIAL_MUNI_RE = re.compile(r"^(" + "|".join(SPECIAL_MUNIS) + r")")
GUN_RE = re.compile(r"^([^郡]+?郡)(.*)$")
CITY_RE = re.compile(r"^(.+?市)")
TOWN_VILL_RE = re.compile(r"^(.+?[町村])")


def extract_muni_name(code, addr):
    s = str(addr or "").strip()
    m = PREF_RE.match(s)
    if not m:
        return ""
    pref, rest = m.group(1), m.group(2).lstrip(" \u3000")
    sub = int(code[2:]) if (len(code) == 5 and code.isdigit()) else -1

    # 1. Tokyo 23 special wards (13101..13123)
    if code.startswith("131") and 101 <= sub <= 123:
        mw = TOKYO_WARD_RE.match(rest)
        if mw:
            return f"{pref} {mw.group(1)}"
    # 2. Ordinance-designated city wards (xx1xx)
    if 100 <= sub < 200:
        md = DESIG_WARD_RE.match(rest)
        if md:
            return f"{pref} {md.group(1)}{md.group(2)}"
    # 3. Cities (xx2xx)
    if 200 <= sub < 300:
        ms = SPECIAL_MUNI_RE.match(rest)
        if ms:
            return f"{pref} {ms.group(1)}"
        mc = CITY_RE.match(rest)
        if mc:
            return f"{pref} {mc.group(1)}"
    # 4. Towns / villages (with optional 郡)
    mg = GUN_RE.match(rest)
    if mg:
        gun, after_gun = mg.group(1), mg.group(2)
        ms = SPECIAL_MUNI_RE.match(after_gun)
        if ms:
            return f"{pref} {gun}{ms.group(1)}"
        mt = TOWN_VILL_RE.match(after_gun)
        if mt:
            return f"{pref} {gun}{mt.group(1)}"
    ms = SPECIAL_MUNI_RE.match(rest)
    if ms:
        return f"{pref} {ms.group(1)}"
    mt = TOWN_VILL_RE.match(rest)
    if mt:
        return f"{pref} {mt.group(1)}"
    return pref


def classify_use(code, text):
    # Prioritize official MLIT L01_002 / L02_001 land-use division codes:
    # 000=住宅地, 003=宅地見込地, 005=商業地, 009=工業地, 013=現況林地 (L01), 020=林地 (L02, excluded earlier)
    c = str(code or "").strip()
    if c == "000":
        return "住宅"
    if c == "005":
        return "商業"
    if c == "009":
        return "工業"
    if c in ("003", "013", "020"):
        return "その他"
    # Fallback to text only when official code is missing/unrecognized
    t = str(text or "")
    if "住宅" in t or "住居" in t:
        return "住宅"
    if "商業" in t or "店舗" in t or "事務所" in t:
        return "商業"
    if "工業" in t or "工場" in t or "倉庫" in t:
        return "工業"
    return "その他"


def clean_str(v):
    if v is None:
        return ""
    s = str(v).replace("\u3000", " ").strip()
    return "" if s == "_" else s


def parse_float(v):
    try:
        val = float(v)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def r1(v):
    x = round(v, 1)
    return 0.0 if x == 0 else x


def fmt_k(yen):
    v = r1(yen / 1000.0)
    return str(int(v)) if v == int(v) else f"{v:.1f}"


def extract_history(pr, hist_keys):
    vals = []
    for k in hist_keys:
        yen = parse_float(pr.get(k))
        vals.append(yen if (yen and yen > 0) else 0.0)
    base_prices_yen = {}
    for yr in BASE_YEARS:
        v = vals[yr - START_YEAR]
        if v > 0:
            base_prices_yen[yr] = v
    if not base_prices_yen:
        return None, "", {}
    # Store compact annual history from 2000..2026 (27 years) for popup SVG chart
    chart_start = 2000
    sub_vals = vals[chart_start - START_YEAR:]
    first_rel = None
    for idx, v in enumerate(sub_vals):
        if v > 0:
            first_rel = idx
            break
    if first_rel is None:
        return None, "", base_prices_yen
    hy = chart_start + first_rel
    h_str = ",".join(fmt_k(v) if v > 0 else "" for v in sub_vals[first_rel:])
    return hy, h_str, base_prices_yen


def main():
    t0 = time.time()
    records = []
    muni_name_votes = defaultdict(Counter)

    sources = [
        (
            "地価公示",
            "L01-26_nationwide.zip",
            "L01-26_GML/L01-26.geojson",
            "L01_008",
            "L01_001",
            "L01_002",
            "L01_028",
            "L01_025",
            "L01_048",
            "L01_050",
            "L01_051",
            L01_HIST_KEYS,
        ),
        (
            "地価調査",
            "L02-26_nationwide.zip",
            "L02-26.geojson",
            "L02_006",
            "L02_020",
            "L02_001",
            "L02_025",
            "L02_022",
            "L02_045",
            "L02_046",
            "L02_047",
            L02_HIST_KEYS,
        ),
    ]

    excluded_forestry = 0
    for kind, zname, gname, pk, mk, uk, u2k, ak, sk, dk, zk, hkeys in sources:
        zpath = os.path.join(RAW_DIR, zname)
        with zipfile.ZipFile(zpath) as zf:
            gj = json.loads(zf.read(gname).decode("utf-8"))
        for f in gj["features"]:
            pr = f["properties"]
            use_code = str(pr.get(uk) or "").strip()
            # Exclude MLIT L02 forestry points (code 020): priced in yen/10a (not yen/m2)
            # and tagged with prefecture-wide dummy municipality codes (xx900).
            if kind == "地価調査" and use_code == "020":
                excluded_forestry += 1
                continue
            yen26 = parse_float(pr.get(pk))
            if not yen26 or yen26 <= 0:
                continue
            code = str(pr.get(mk) or "").strip()
            if len(code) != 5 or not code.isdigit() or code.endswith("900"):
                continue
            hy, h_str, base_prices_yen = extract_history(pr, hkeys)
            if not base_prices_yen:
                continue
            lon, lat = parse_float(f["geometry"]["coordinates"][0]), parse_float(f["geometry"]["coordinates"][1])
            if lon is None or lat is None or not (120.0 <= lon <= 155.0 and 20.0 <= lat <= 48.0):
                continue
            p26 = r1(yen26 / 1000.0)
            addr = clean_str(pr.get(ak))
            mname = extract_muni_name(code, addr)
            if mname:
                muni_name_votes[code][mname] += 1
            use = classify_use(use_code, pr.get(u2k))
            station = clean_str(pr.get(sk))
            dist = parse_float(pr.get(dk))
            zoning = clean_str(pr.get(zk))
            # Compute growth rates from exact raw yen values before any display rounding
            rates = {
                yr: ((yen26 / by) - 1.0) * 100.0
                for yr, by in base_prices_yen.items()
                if by > 0
            }
            if not rates:
                continue
            base_prices_disp = {yr: r1(by / 1000.0) for yr, by in base_prices_yen.items()}
            records.append(
                {
                    "lon": round(float(lon), 5),
                    "lat": round(float(lat), 5),
                    "code": code,
                    "p": p26,
                    "t": kind,
                    "u": use,
                    "a": addr,
                    "s": station,
                    "d": int(dist) if dist and dist > 0 else None,
                    "z": zoning,
                    "hy": hy,
                    "h": h_str,
                    "bp": base_prices_disp,
                    "rates": rates,
                }
            )

    # Canonical municipality name per 5-digit JIS code (most frequent clean name)
    muni_canonical = {
        code: votes.most_common(1)[0][0]
        for code, votes in muni_name_votes.items()
    }

    # Compute municipality all-use & same-use benchmark averages and ranks for each base year
    all_stats = {}   # (yr, code) -> (avg, n, sorted_desc_rates)
    use_stats = {}   # (yr, code, use) -> (avg, n, sorted_desc_rates)

    for yr in BASE_YEARS:
        by_muni = defaultdict(list)
        by_muni_use = defaultdict(list)
        for rec in records:
            if yr not in rec["rates"]:
                continue
            r = rec["rates"][yr]
            by_muni[rec["code"]].append(r)
            by_muni_use[(rec["code"], rec["u"])].append(r)

        for code, rs in by_muni.items():
            if len(rs) >= MIN_GROUP_SIZE:
                rs_sorted = sorted(rs, reverse=True)
                all_stats[(yr, code)] = (statistics.mean(rs), len(rs), rs_sorted)
        for key, rs in by_muni_use.items():
            if len(rs) >= MIN_GROUP_SIZE:
                rs_sorted = sorted(rs, reverse=True)
                use_stats[(yr, key[0], key[1])] = (statistics.mean(rs), len(rs), rs_sorted)

    def calc_rank(val, sorted_desc):
        # Standard competition ranking (1 = highest rate)
        lo, hi = 0, len(sorted_desc)
        while lo < hi:
            mid = (lo + hi) // 2
            if sorted_desc[mid] > val + 1e-9:
                lo = mid + 1
            else:
                hi = mid
        return lo + 1

    features = []
    yr_valid_all = Counter()
    yr_valid_use = Counter()

    for rec in records:
        props = {
            "p": rec["p"],
            "t": rec["t"],
            "u": rec["u"],
            "m": muni_canonical.get(rec["code"], ""),
            "a": rec["a"],
        }
        if rec["s"]:
            props["s"] = rec["s"]
        if rec["d"] is not None:
            props["d"] = rec["d"]
        if rec["z"]:
            props["z"] = rec["z"]
        if rec["hy"] is not None and rec["h"]:
            props["hy"] = rec["hy"]
            props["h"] = rec["h"]

        has_any_bench = False
        for yr in BASE_YEARS:
            if yr not in rec["rates"]:
                continue
            yy = str(yr)[2:]
            r = rec["rates"][yr]
            props[f"b{yy}"] = rec["bp"][yr]
            props[f"r{yy}"] = r1(r)

            st_a = all_stats.get((yr, rec["code"]))
            if st_a is not None:
                avg_a, n_a, sorted_a = st_a
                props[f"da{yy}"] = r1(r - avg_a)
                props[f"ma{yy}"] = r1(avg_a)
                props[f"ka{yy}"] = calc_rank(r, sorted_a)
                props[f"na{yy}"] = n_a
                yr_valid_all[yr] += 1
                has_any_bench = True

            st_u = use_stats.get((yr, rec["code"], rec["u"]))
            if st_u is not None:
                avg_u, n_u, sorted_u = st_u
                props[f"du{yy}"] = r1(r - avg_u)
                props[f"mu{yy}"] = r1(avg_u)
                props[f"ku{yy}"] = calc_rank(r, sorted_u)
                props[f"nu{yy}"] = n_u
                yr_valid_use[yr] += 1
                has_any_bench = True

        if not has_any_bench:
            continue

        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [rec["lon"], rec["lat"]]},
                "properties": props,
            }
        )

    out_path = os.path.join(PROC_DIR, "japan_outperformers.geojson")
    tmp_path = out_path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(
                {"type": "FeatureCollection", "features": features},
                f,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        os.replace(tmp_path, out_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    mb = os.path.getsize(out_path) / 1024 / 1024
    use_counts = Counter(f["properties"]["u"] for f in features)
    print(f"Done in {time.time()-t0:.1f}s! Wrote {len(features):,} benchmarked points -> {out_path} ({mb:.2f} MB)")
    print(f"  Excluded L02 forestry (020, yen/10a, xx900): {excluded_forestry:,} pts")
    print(f"  Use distribution: {dict(use_counts)}")
    for yr in BASE_YEARS:
        print(f"  {yr}->2026: all-use={yr_valid_all[yr]:,} pts | same-use={yr_valid_use[yr]:,} pts")


if __name__ == "__main__":
    main()
