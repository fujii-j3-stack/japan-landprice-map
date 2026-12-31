import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import geojsonvt from 'geojson-vt';
import vtpbf from 'vt-pbf';

const DATA_ROOT =
  process.env.DATA_ROOT ||
  'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data';
const CHUNKS_DIR = path.join(DATA_ROOT, 'chunks_zoning');
const TMP_ZONING = path.join(DATA_ROOT, 'tmp_tiles_zoning');

const CHUNK_Z = 8;
const MIN_Z = 8;
const MAX_Z = 13;

console.log('=== Building nationwide zoning vector tiles (z=8..13) ===');
if (fs.existsSync(TMP_ZONING)) fs.rmSync(TMP_ZONING, { recursive: true, force: true });
fs.mkdirSync(TMP_ZONING, { recursive: true });

const chunkFiles = fs.readdirSync(CHUNKS_DIR).filter((f) => f.endsWith('.ndjson')).sort();
console.log(`Found ${chunkFiles.length} z8 zoning chunks.`);

let tileCount = 0;
let totalBytes = 0;
const zoomCounts = {};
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
      maxZoom: MAX_Z,
      indexMaxZoom: 11,
      indexMaxPoints: 100000,
      tolerance: 3,
      extent: 4096,
      buffer: 64,
    }
  );

  let cTiles = 0;
  for (let z = MIN_Z; z <= MAX_Z; z++) {
    const scale = 1 << (z - CHUNK_Z);
    const xStart = tx * scale;
    const xEnd = xStart + scale;
    const yStart = ty * scale;
    const yEnd = yStart + scale;
    for (let x = xStart; x < xEnd; x++) {
      for (let y = yStart; y < yEnd; y++) {
        const tile = idx.getTile(z, x, y);
        if (!tile || !tile.features || tile.features.length === 0) continue;
        const gz = zlib.gzipSync(Buffer.from(vtpbf.fromGeojsonVt({ zoning: tile }, { version: 2 })));
        const dir = path.join(TMP_ZONING, String(z), String(x));
        fs.mkdirSync(dir, { recursive: true });
        fs.writeFileSync(path.join(dir, `${y}.pbf.gz`), gz);
        cTiles++;
        tileCount++;
        zoomCounts[z] = (zoomCounts[z] || 0) + 1;
        totalBytes += gz.length;
      }
    }
  }

  if ((ci + 1) % 15 === 0 || ci === chunkFiles.length - 1) {
    const sec = ((Date.now() - t0) / 1000).toFixed(1);
    console.log(
      `  chunk ${ci + 1}/${chunkFiles.length} (${fname}, ${features.length.toLocaleString()} polys -> ${cTiles} tiles) | total ${tileCount.toLocaleString()} tiles (${(totalBytes / 1024 / 1024).toFixed(1)} MB) [${sec}s]`
    );
  }
}

fs.writeFileSync(
  path.join(TMP_ZONING, 'tile_manifest.json'),
  JSON.stringify({ totalTiles: tileCount, zoomCounts }, null, 2),
  'utf8'
);
console.log(`Zoning tiles done! ${tileCount.toLocaleString()} tiles (${(totalBytes / 1024 / 1024).toFixed(2)} MiB gzipped)`);
