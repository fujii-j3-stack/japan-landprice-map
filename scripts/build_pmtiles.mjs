import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import geojsonvt from 'geojson-vt';
import vtpbf from 'vt-pbf';

const CHUNKS_DIR = 'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data\\chunks';
const POINTS_FILE = 'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\public\\data\\japan_points.geojson';
const TMP_ROADS = 'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data\\tmp_tiles_roads';
const TMP_POINTS = 'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data\\tmp_tiles_points';

const CHUNK_Z = 8;
const MIN_ROAD_Z = 8;
const MAX_ROAD_Z = 13;

// 1. Build nationwide points vector tiles (z=6..13)
console.log('=== Building nationwide points tiles (z=6..13) ===');
if (fs.existsSync(TMP_POINTS)) fs.rmSync(TMP_POINTS, { recursive: true, force: true });
fs.mkdirSync(TMP_POINTS, { recursive: true });

const ptsGj = JSON.parse(fs.readFileSync(POINTS_FILE, 'utf8'));
const ptIndex = geojsonvt(ptsGj, {
  maxZoom: 13,
  indexMaxZoom: 10,
  indexMaxPoints: 50000,
  tolerance: 2,
  extent: 4096,
  buffer: 64,
});

function lon2tile(lon, z) { return Math.floor(((lon + 180) / 360) * (1 << z)); }
function lat2tile(lat, z) {
  const rad = (lat * Math.PI) / 180;
  return Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * (1 << z));
}

let ptTileCount = 0;
let ptBytes = 0;
const JP_BBOX = [122.5, 24.0, 146.0, 46.0];
for (let z = 6; z <= 13; z++) {
  const xMin = lon2tile(JP_BBOX[0], z);
  const xMax = lon2tile(JP_BBOX[2], z);
  const yMin = lat2tile(JP_BBOX[3], z);
  const yMax = lat2tile(JP_BBOX[1], z);
  let zCnt = 0;
  for (let x = xMin; x <= xMax; x++) {
    for (let y = yMin; y <= yMax; y++) {
      const tile = ptIndex.getTile(z, x, y);
      if (!tile || !tile.features || tile.features.length === 0) continue;
      const gz = zlib.gzipSync(Buffer.from(vtpbf.fromGeojsonVt({ points: tile }, { version: 2 })));
      const dir = path.join(TMP_POINTS, String(z), String(x));
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, `${y}.pbf.gz`), gz);
      zCnt++;
      ptTileCount++;
      ptBytes += gz.length;
    }
  }
  console.log(`  points z=${z}: ${zCnt} tiles`);
}
console.log(`Points tiles done: ${ptTileCount.toLocaleString()} tiles (${(ptBytes / 1024 / 1024).toFixed(2)} MB gzipped)`);

// 2. Build nationwide road tiles chunk-by-chunk (z=8..13)
console.log('=== Building nationwide road tiles (z=8..13) ===');
if (fs.existsSync(TMP_ROADS)) fs.rmSync(TMP_ROADS, { recursive: true, force: true });
fs.mkdirSync(TMP_ROADS, { recursive: true });

const chunkFiles = fs.readdirSync(CHUNKS_DIR).filter((f) => f.endsWith('.ndjson')).sort();
console.log(`Found ${chunkFiles.length} z8 chunks.`);

let roadTileCount = 0;
let roadBytes = 0;
const t0 = Date.now();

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
      maxZoom: MAX_ROAD_Z,
      indexMaxZoom: 11,
      indexMaxPoints: 100000,
      tolerance: 3,
      extent: 4096,
      buffer: 64,
    }
  );

  let cTiles = 0;
  for (let z = MIN_ROAD_Z; z <= MAX_ROAD_Z; z++) {
    const scale = 1 << (z - CHUNK_Z);
    const xStart = tx * scale;
    const xEnd = xStart + scale;
    const yStart = ty * scale;
    const yEnd = yStart + scale;
    for (let x = xStart; x < xEnd; x++) {
      for (let y = yStart; y < yEnd; y++) {
        const tile = idx.getTile(z, x, y);
        if (!tile || !tile.features || tile.features.length === 0) continue;
        const gz = zlib.gzipSync(Buffer.from(vtpbf.fromGeojsonVt({ roads: tile }, { version: 2 })));
        const dir = path.join(TMP_ROADS, String(z), String(x));
        fs.mkdirSync(dir, { recursive: true });
        fs.writeFileSync(path.join(dir, `${y}.pbf.gz`), gz);
        cTiles++;
        roadTileCount++;
        roadBytes += gz.length;
      }
    }
  }

  if ((ci + 1) % 15 === 0 || ci === chunkFiles.length - 1) {
    const sec = ((Date.now() - t0) / 1000).toFixed(1);
    console.log(`  chunk ${ci + 1}/${chunkFiles.length} (${fname}, ${features.length.toLocaleString()} roads -> ${cTiles} tiles) | total ${roadTileCount.toLocaleString()} tiles (${(roadBytes / 1024 / 1024).toFixed(1)} MB) [${sec}s]`);
  }
}

console.log(`Road tiles done! ${roadTileCount.toLocaleString()} tiles (${(roadBytes / 1024 / 1024).toFixed(2)} MB gzipped)`);
