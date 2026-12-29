import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import geojsonvt from 'geojson-vt';
import vtpbf from 'vt-pbf';

const DATA_ROOT =
  process.env.DATA_ROOT ||
  'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data';
const IN_FILE = path.join(DATA_ROOT, 'processed', 'japan_outperformers.geojson');
const TMP_OUT = path.join(DATA_ROOT, 'tmp_tiles_outperformers');

const MIN_Z = 5;
const MAX_Z = 11; // Point geometries overzoom cleanly to z18 (~4.8m precision at z11) while keeping archive compact
const JP_BBOX = [122.5, 24.0, 146.0, 46.0];

function lon2tile(lon, z) {
  return Math.floor(((lon + 180) / 360) * (1 << z));
}
function lat2tile(lat, z) {
  const rad = (lat * Math.PI) / 180;
  return Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * (1 << z));
}

console.log(`=== Building nationwide outperformer vector tiles (z=${MIN_Z}..${MAX_Z}) ===`);
if (fs.existsSync(TMP_OUT)) fs.rmSync(TMP_OUT, { recursive: true, force: true });
fs.mkdirSync(TMP_OUT, { recursive: true });

const gj = JSON.parse(fs.readFileSync(IN_FILE, 'utf8'));

// For wide zooms (z5..z8), omit the annual 27-year history string `h`/`hy` to keep tile payload
// small and fast on mobile; clicks still have b00/b10/b15/b20/p for a 5-point trend chart.
const wideFeatures = gj.features.map((f) => {
  const { h, hy, ...rest } = f.properties;
  return { type: 'Feature', geometry: f.geometry, properties: rest };
});

const vtOpts = {
  maxZoom: MAX_Z,
  indexMaxZoom: 9,
  indexMaxPoints: 100000,
  tolerance: 2,
  extent: 4096,
  buffer: 64,
};

const wideIdx = geojsonvt({ type: 'FeatureCollection', features: wideFeatures }, vtOpts);
const detailIdx = geojsonvt(gj, vtOpts);

let tileCount = 0;
let totalBytes = 0;
const t0 = Date.now();

for (let z = MIN_Z; z <= MAX_Z; z++) {
  const activeIdx = z <= 8 ? wideIdx : detailIdx;
  const xMin = lon2tile(JP_BBOX[0], z);
  const xMax = lon2tile(JP_BBOX[2], z);
  const yMin = lat2tile(JP_BBOX[3], z);
  const yMax = lat2tile(JP_BBOX[1], z);
  let zCnt = 0;

  for (let x = xMin; x <= xMax; x++) {
    for (let y = yMin; y <= yMax; y++) {
      const tile = activeIdx.getTile(z, x, y);
      if (!tile || !tile.features || tile.features.length === 0) continue;
      const gz = zlib.gzipSync(Buffer.from(vtpbf.fromGeojsonVt({ outperformers: tile }, { version: 2 })));
      const dir = path.join(TMP_OUT, String(z), String(x));
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, `${y}.pbf.gz`), gz);
      zCnt++;
      tileCount++;
      totalBytes += gz.length;
    }
  }
  console.log(`  z=${z}: ${zCnt.toLocaleString()} tiles (cum ${(totalBytes / 1024 / 1024).toFixed(2)} MB)`);
}

console.log(
  `Outperformer tiles done in ${((Date.now() - t0) / 1000).toFixed(1)}s: ${tileCount.toLocaleString()} tiles (${(totalBytes / 1024 / 1024).toFixed(2)} MB gzipped)`
);
