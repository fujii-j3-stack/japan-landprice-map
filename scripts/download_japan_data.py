import os
import time
import urllib.error
import urllib.request

RAW_DIR = r"C:\Users\jun\.gemini\antigravity\scratch\japan-landprice-map\data\raw"
os.makedirs(RAW_DIR, exist_ok=True)
HEADERS = {"User-Agent": "japan-landprice-map/2.0"}

def stream_download(url, out_path, label):
    if os.path.exists(out_path) and os.path.getsize(out_path) > 100_000:
        print(f"[CACHED] {label}: {out_path} ({os.path.getsize(out_path)/1024/1024:.1f} MB)", flush=True)
        return True
    tmp_path = out_path + ".part"
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            t0 = time.time()
            last_log = t0
            with open(tmp_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 1024)  # 1MB
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    now = time.time()
                    if now - last_log >= 5.0:
                        mb = got / 1024 / 1024
                        tot_mb = total / 1024 / 1024 if total else 0
                        speed = mb / max(now - t0, 0.1)
                        pct = (got / total * 100) if total else 0
                        print(f"  {label}: {mb:.1f} / {tot_mb:.1f} MB ({pct:.1f}%) @ {speed:.1f} MB/s", flush=True)
                        last_log = now
        os.replace(tmp_path, out_path)
        print(f"[OK] {label}: {os.path.getsize(out_path)/1024/1024:.1f} MB in {time.time()-t0:.1f}s", flush=True)
        return True
    except urllib.error.HTTPError as e:
        print(f"[HTTP {e.code}] {url}", flush=True)
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        return False

def download_first(candidates, out_name, label):
    out_path = os.path.join(RAW_DIR, out_name)
    for url in candidates:
        if stream_download(url, out_path, label):
            return out_path
    raise RuntimeError(f"Failed to download {label}")

# 1. Nationwide L01 (2026)
download_first(
    [
        "https://nlftp.mlit.go.jp/ksj/gml/data/L01/L01-26/L01-26_GML.zip",
        "https://nlftp.mlit.go.jp/ksj/gml/data/L01/L01-26/L01-26_00_GML.zip",
        "https://nlftp.mlit.go.jp/ksj/gml/data/L01/L01-25/L01-25_GML.zip",
    ],
    "L01-26_nationwide.zip",
    "MLIT L01 (地価公示 全国)",
)

# 2. Nationwide L02 (2026)
download_first(
    [
        "https://nlftp.mlit.go.jp/ksj/gml/data/L02/L02-26/L02-26_GML.zip",
        "https://nlftp.mlit.go.jp/ksj/gml/data/L02/L02-26/L02-26_00_GML.zip",
        "https://nlftp.mlit.go.jp/ksj/gml/data/L02/L02-25/L02-25_GML.zip",
    ],
    "L02-26_nationwide.zip",
    "MLIT L02 (都道府県地価調査 全国)",
)

# 3. Geofabrik Japan OSM PBF
download_first(
    [
        "https://download.geofabrik.de/asia/japan-latest.osm.pbf",
    ],
    "japan-latest.osm.pbf",
    "Geofabrik Japan OSM PBF",
)

print("All 3 nationwide files ready!", flush=True)
