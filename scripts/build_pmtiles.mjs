import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import geojsonvt from 'geojson-vt';
import vtpbf from 'vt-pbf';

const DATA_ROOT =
  process.env.DATA_ROOT ||
  'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data';
const CHUNKS_DIR = path.join(DATA_ROOT, 'chunks');
const POINTS_FILE = path.join(DATA_ROOT, 'processed', 'japan_points.geojson');
const TMP_ROADS = path.join(DATA_ROOT, 'tmp_tiles_roads');
const TMP_POINTS = path.join(DATA_ROOT, 'tmp_tiles_points');

const CHUNK_Z = 8;
const MIN_ROAD_Z = 8;
const MAX_ROAD_Z = 13;
const ROADS_ONLY = process.argv.includes('--roads-only');

// 1. Build nationwide points vector tiles (z=6..13)
if (!ROADS_ONLY) {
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
}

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

  let featuresAll = [];
  let featuresMid = [];   // cls >= 1 (z10: trunk, primary, secondary, tertiary)
  let featuresMajor = []; // cls >= 2 (z8..9: trunk, primary, secondary)
  {
    const raw = fs.readFileSync(path.join(CHUNKS_DIR, fname), 'utf8');
    const lines = raw.split('\n');
    for (const line of lines) {
      if (line.length <= 2) continue;
      const feat = JSON.parse(line);
      const cls = feat.properties.c;
      if (cls !== 0 && cls !== 1 && cls !== 2) {
        throw new Error(
          `Missing or invalid road class 'c' (${cls}) in ${fname}. Run 'python scripts/extract_japan_roads.py' (full OSM extraction) to regenerate classified chunks.`
        );
      }
      delete feat.properties.c; // strip temp class to avoid MVT property bloat
      featuresAll.push(feat);
      if (cls >= 1) featuresMid.push(feat);
      if (cls >= 2) featuresMajor.push(feat);
    }
  }
  const totalRoadsInChunk = featuresAll.length;
  if (totalRoadsInChunk === 0) continue;

  const vtOpts = {
    maxZoom: MAX_ROAD_Z,
    indexMaxZoom: 11,
    indexMaxPoints: 100000,
    tolerance: 3,
    extent: 4096,
    buffer: 64,
  };

  let cTiles = 0;
  function emitZoomRange(features, zMin, zMax, idxMaxZ) {
    if (features.length === 0) return;
    // Keep maxZoom at MAX_ROAD_Z so geojson-vt preserves tolerance simplification at intermediate zooms (z9, z10)
    const srcIdx = geojsonvt(
      { type: 'FeatureCollection', features },
      { ...vtOpts, indexMaxZoom: idxMaxZ }
    );
    for (let z = zMin; z <= zMax; z++) {
      const scale = 1 << (z - CHUNK_Z);
      const xStart = tx * scale;
      const xEnd = xStart + scale;
      const yStart = ty * scale;
      const yEnd = yStart + scale;
      for (let x = xStart; x < xEnd; x++) {
        for (let y = yStart; y < yEnd; y++) {
          const tile = srcIdx.getTile(z, x, y);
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
  }

  emitZoomRange(featuresMajor, MIN_ROAD_Z, 9, 9);
  featuresMajor = null;
  emitZoomRange(featuresMid, 10, 10, 10);
  featuresMid = null;
  emitZoomRange(featuresAll, 11, MAX_ROAD_Z, 11);
  featuresAll = null;

  if ((ci + 1) % 15 === 0 || ci === chunkFiles.length - 1) {
    const sec = ((Date.now() - t0) / 1000).toFixed(1);
    console.log(`  chunk ${ci + 1}/${chunkFiles.length} (${fname}, ${totalRoadsInChunk.toLocaleString()} roads -> ${cTiles} tiles) | total ${roadTileCount.toLocaleString()} tiles (${(roadBytes / 1024 / 1024).toFixed(1)} MB) [${sec}s]`);
  }
}

console.log(`Road tiles done! ${roadTileCount.toLocaleString()} tiles (${(roadBytes / 1024 / 1024).toFixed(2)} MB gzipped)`);
