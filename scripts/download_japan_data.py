import os
import time
import urllib.error
import urllib.request
import zipfile

DATA_ROOT = os.environ.get(
    "DATA_ROOT",
    r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data",
)
RAW_DIR = os.path.join(DATA_ROOT, "raw")
os.makedirs(RAW_DIR, exist_ok=True)
HEADERS = {"User-Agent": "japan-landprice-map/2.0"}


def validate_file(path, required_member=None, min_bytes=100_000, format_name=None):
    if not os.path.exists(path) or os.path.getsize(path) < min_bytes:
        return False
    check_name = format_name or path.removesuffix(".part")
    if check_name.endswith(".zip"):
        try:
            with zipfile.ZipFile(path) as zf:
                if required_member and required_member not in set(zf.namelist()):
                    return False
                return True
        except (zipfile.BadZipFile, OSError):
            return False
    if check_name.endswith(".osm.pbf"):
        try:
            with open(path, "rb") as f:
                head = f.read(64)
            return b"OSMHeader" in head
        except OSError:
            return False
    return True


def stream_download(url, out_path, label, required_member=None, min_bytes=100_000):
    if validate_file(out_path, required_member=required_member, min_bytes=min_bytes):
        mib = os.path.getsize(out_path) / 1024 / 1024
        print(f"[CACHED] {label}: {out_path} ({mib:.1f} MiB)", flush=True)
        return True
    tmp_path = out_path + ".part"
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            t0 = time.time()
            last_log = t0
            with open(tmp_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 1024)  # 1 MiB
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    now = time.time()
                    if now - last_log >= 5.0:
                        mib = got / 1024 / 1024
                        tot_mib = total / 1024 / 1024 if total else 0
                        speed = mib / max(now - t0, 0.1)
                        pct = (got / total * 100) if total else 0
                        print(f"  {label}: {mib:.1f} / {tot_mib:.1f} MiB ({pct:.1f}%) @ {speed:.1f} MiB/s", flush=True)
                        last_log = now
        if total > 0 and got != total:
            raise RuntimeError(f"Truncated response from {url}: got {got} != Content-Length {total}")
        if not validate_file(tmp_path, required_member=required_member, min_bytes=min_bytes):
            raise RuntimeError(f"Integrity validation failed for {url} (expected member={required_member})")
        os.replace(tmp_path, out_path)
        print(f"[OK] {label}: {os.path.getsize(out_path)/1024/1024:.1f} MiB in {time.time()-t0:.1f}s", flush=True)
        return True
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as e:
        print(f"[FAIL] {url}: {e}", flush=True)
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        return False


def download_first(candidates, out_name, label, required_member=None, min_bytes=100_000):
    out_path = os.path.join(RAW_DIR, out_name)
    for url in candidates:
        if stream_download(url, out_path, label, required_member=required_member, min_bytes=min_bytes):
            return out_path
    raise RuntimeError(f"Failed to download valid {label} from all candidates.")


def main():
    # 1. Nationwide L01 (2026 only — never fall back silently to L01-25 under a 2026 filename)
    download_first(
        [
            "https://nlftp.mlit.go.jp/ksj/gml/data/L01/L01-26/L01-26_GML.zip",
            "https://nlftp.mlit.go.jp/ksj/gml/data/L01/L01-26/L01-26_00_GML.zip",
        ],
        "L01-26_nationwide.zip",
        "MLIT L01-26 (地価公示 全国)",
        required_member="L01-26_GML/L01-26.geojson",
    )

    # 2. Nationwide L02 (2026 only — never fall back silently to L02-25 under a 2026 filename)
    download_first(
        [
            "https://nlftp.mlit.go.jp/ksj/gml/data/L02/L02-26/L02-26_GML.zip",
            "https://nlftp.mlit.go.jp/ksj/gml/data/L02/L02-26/L02-26_00_GML.zip",
        ],
        "L02-26_nationwide.zip",
        "MLIT L02-26 (都道府県地価調査 全国)",
        required_member="L02-26.geojson",
    )

    # 3. Geofabrik Japan OSM PBF
    download_first(
        [
            "https://download.geofabrik.de/asia/japan-latest.osm.pbf",
        ],
        "japan-latest.osm.pbf",
        "Geofabrik Japan OSM PBF",
        min_bytes=100_000_000,
    )

    print("All 3 nationwide files verified and ready!", flush=True)


if __name__ == "__main__":
    main()
