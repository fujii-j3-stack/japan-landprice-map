import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import geojsonvt from 'geojson-vt';
import vtpbf from 'vt-pbf';

const DATA_ROOT =
  process.env.DATA_ROOT ||
  'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data';
const CHUNKS_DIR = path.join(DATA_ROOT, 'chunks_pop500m');
const MACRO_FILE = path.join(DATA_ROOT, 'processed', 'japan_pop_macro.geojson');
const COARSE_FILE = path.join(DATA_ROOT, 'processed', 'japan_pop_coarse.geojson');
const TMP_POP = path.join(DATA_ROOT, 'tmp_tiles_pop500m');

const CHUNK_Z = 8;
const MACRO_MIN_Z = 5;
const MACRO_MAX_Z = 6;
const COARSE_MIN_Z = 7;
const COARSE_MAX_Z = 8;
const FINE_MIN_Z = 9;
const FINE_MAX_Z = 11;
const JP_BBOX = [122.5, 24.0, 146.0, 46.0];

function lon2tile(lon, z) {
  return Math.floor(((lon + 180) / 360) * (1 << z));
}
function lat2tile(lat, z) {
  const rad = (lat * Math.PI) / 180;
  return Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * (1 << z));
}

console.log('=== Building nationwide 500m population mesh vector tiles (z5..6 10km, z7..8 2km, z9..11 500m) ===');
if (!fs.existsSync(MACRO_FILE) || !fs.existsSync(COARSE_FILE) || !fs.existsSync(CHUNKS_DIR)) {
  throw new Error('Input files not found. Run build_japan_pop500m.py first.');
}
if (fs.existsSync(TMP_POP)) fs.rmSync(TMP_POP, { recursive: true, force: true });
fs.mkdirSync(TMP_POP, { recursive: true });

let tileCount = 0;
let totalBytes = 0;
const zoomCounts = {};
const layerZoomCounts = { pop_macro: {}, pop_coarse: {}, pop500: {} };
const t0 = Date.now();

function buildGlobalLayer(filePath, layerName, minZ, maxZ) {
  const gj = JSON.parse(fs.readFileSync(filePath, 'utf8'));
  console.log(`Loaded ${gj.features.length.toLocaleString()} ${layerName} cells.`);
  const idx = geojsonvt(gj, {
    maxZoom: maxZ,
    indexMaxZoom: maxZ,
    indexMaxPoints: 100000,
    tolerance: 1.5,
    extent: 4096,
    buffer: 16,
  });
  for (let z = minZ; z <= maxZ; z++) {
    const xMin = lon2tile(JP_BBOX[0], z);
    const xMax = lon2tile(JP_BBOX[2], z);
    const yMin = lat2tile(JP_BBOX[3], z);
    const yMax = lat2tile(JP_BBOX[1], z);
    let zCnt = 0;
    for (let x = xMin; x <= xMax; x++) {
      for (let y = yMin; y <= yMax; y++) {
        const tile = idx.getTile(z, x, y);
        if (!tile || !tile.features || tile.features.length === 0) continue;
        const gz = zlib.gzipSync(Buffer.from(vtpbf.fromGeojsonVt({ [layerName]: tile }, { version: 2 })));
        const dir = path.join(TMP_POP, String(z), String(x));
        fs.mkdirSync(dir, { recursive: true });
        fs.writeFileSync(path.join(dir, `${y}.pbf.gz`), gz);
        zCnt++;
        tileCount++;
        zoomCounts[z] = (zoomCounts[z] || 0) + 1;
        layerZoomCounts[layerName][z] = (layerZoomCounts[layerName][z] || 0) + 1;
        totalBytes += gz.length;
      }
    }
    console.log(`  z=${z} (${layerName}): ${zCnt.toLocaleString()} tiles (cum ${(totalBytes / 1024 / 1024).toFixed(2)} MiB)`);
  }
}

// 1. Macro 10km tiles (z=5..6) & Coarse 2km tiles (z=7..8)
buildGlobalLayer(MACRO_FILE, 'pop_macro', MACRO_MIN_Z, MACRO_MAX_Z);
buildGlobalLayer(COARSE_FILE, 'pop_coarse', COARSE_MIN_Z, COARSE_MAX_Z);

// 2. Fine 500m tiles (z=9..11) from z8 spatial chunks
const chunkFiles = fs.readdirSync(CHUNKS_DIR).filter((f) => f.endsWith('.ndjson')).sort();
console.log(`Processing ${chunkFiles.length} z8 chunks for 500m cells (z=${FINE_MIN_Z}..${FINE_MAX_Z})...`);

for (let ci = 0; ci < chunkFiles.length; ci++) {
  const fname = chunkFiles[ci];
  const m = fname.match(/^z(\d+)_(\d+)_(\d+)\.ndjson$/);
  if (!m) continue;
  const tx = Number(m[2]);
  const ty = Number(m[3]);

  const raw = fs.readFileSync(path.join(CHUNKS_DIR, fname), 'utf8');
  const lines = raw.split('\n');
  const features = [];
  for (const line of lines) {
    if (line.length > 2) features.push(JSON.parse(line));
  }
  if (features.length === 0) continue;

  const idx = geojsonvt(
    { type: 'FeatureCollection', features },
    {
      maxZoom: FINE_MAX_Z,
      indexMaxZoom: FINE_MAX_Z,
      indexMaxPoints: 100000,
      tolerance: 1,
      extent: 4096,
      buffer: 16,
    }
  );

  let cTiles = 0;
  for (let z = FINE_MIN_Z; z <= FINE_MAX_Z; z++) {
    const scale = 1 << (z - CHUNK_Z);
    const xStart = tx * scale;
    const xEnd = xStart + scale;
    const yStart = ty * scale;
    const yEnd = yStart + scale;
    for (let x = xStart; x < xEnd; x++) {
      for (let y = yStart; y < yEnd; y++) {
        const tile = idx.getTile(z, x, y);
        if (!tile || !tile.features || tile.features.length === 0) continue;
        const gz = zlib.gzipSync(Buffer.from(vtpbf.fromGeojsonVt({ pop500: tile }, { version: 2 })));
        const dir = path.join(TMP_POP, String(z), String(x));
        fs.mkdirSync(dir, { recursive: true });
        fs.writeFileSync(path.join(dir, `${y}.pbf.gz`), gz);
        cTiles++;
        tileCount++;
        zoomCounts[z] = (zoomCounts[z] || 0) + 1;
        layerZoomCounts.pop500[z] = (layerZoomCounts.pop500[z] || 0) + 1;
        totalBytes += gz.length;
      }
    }
  }

  if ((ci + 1) % 20 === 0 || ci === chunkFiles.length - 1) {
    const sec = ((Date.now() - t0) / 1000).toFixed(1);
    console.log(
      `  chunk ${ci + 1}/${chunkFiles.length} (${fname}, ${features.length.toLocaleString()} cells -> ${cTiles} tiles) | total ${tileCount.toLocaleString()} tiles (${(totalBytes / 1024 / 1024).toFixed(2)} MiB) [${sec}s]`
    );
  }
}

fs.writeFileSync(
  path.join(TMP_POP, 'tile_manifest.json'),
  JSON.stringify(
    { minZoom: MACRO_MIN_Z, maxZoom: FINE_MAX_Z, totalTiles: tileCount, zoomCounts, layerZoomCounts },
    null,
    2
  ),
  'utf8'
);
console.log(
  `500m population tiles done in ${((Date.now() - t0) / 1000).toFixed(1)}s: ${tileCount.toLocaleString()} tiles (${(totalBytes / 1024 / 1024).toFixed(2)} MiB gzipped)`
);
