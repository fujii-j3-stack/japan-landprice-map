import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import geojsonvt from 'geojson-vt';
import vtpbf from 'vt-pbf';

const DATA_ROOT =
  process.env.DATA_ROOT ||
  'C:\\Users\\jun\\.gemini\\antigravity\\scratch\\japan-landprice-map\\data';
const RAILWAYS_FILE = path.join(DATA_ROOT, 'processed', 'japan_railways.geojson');
const ABANDONED_FILE = path.join(DATA_ROOT, 'processed', 'japan_railways_abandoned.geojson');
const STATIONS_FILE = path.join(DATA_ROOT, 'processed', 'japan_stations.geojson');
const TMP_RAIL = path.join(DATA_ROOT, 'tmp_tiles_railways');

const MIN_Z = 5;
const MAX_Z = 13;
const JP_BBOX = [122.5, 24.0, 146.0, 46.0];

function lon2tile(lon, z) {
  return Math.floor(((lon + 180) / 360) * (1 << z));
}
function lat2tile(lat, z) {
  const rad = (lat * Math.PI) / 180;
  return Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * (1 << z));
}

console.log('=== Building nationwide historical railway, abandoned track & station vector tiles (z=5..13) ===');
if (fs.existsSync(TMP_RAIL)) fs.rmSync(TMP_RAIL, { recursive: true, force: true });
fs.mkdirSync(TMP_RAIL, { recursive: true });

const railwaysGj = JSON.parse(fs.readFileSync(RAILWAYS_FILE, 'utf8'));
const abandonedGj = JSON.parse(fs.readFileSync(ABANDONED_FILE, 'utf8'));
const stationsGj = JSON.parse(fs.readFileSync(STATIONS_FILE, 'utf8'));

const vtOpts = {
  maxZoom: MAX_Z,
  indexMaxZoom: 10,
  indexMaxPoints: 100000,
  tolerance: 2.5,
  extent: 4096,
  buffer: 64,
};

const railIdx = geojsonvt(railwaysGj, vtOpts);
const abandonedIdx = geojsonvt(abandonedGj, vtOpts);
const stationIdx = geojsonvt(stationsGj, { ...vtOpts, tolerance: 2 });

let tileCount = 0;
let totalBytes = 0;
const zoomCounts = {};
const layerZoomCounts = { railways: {}, abandoned: {}, stations: {} };
const t0 = Date.now();

for (let z = MIN_Z; z <= MAX_Z; z++) {
  const xMin = lon2tile(JP_BBOX[0], z);
  const xMax = lon2tile(JP_BBOX[2], z);
  const yMin = lat2tile(JP_BBOX[3], z);
  const yMax = lat2tile(JP_BBOX[1], z);
  let zCnt = 0;

  for (let x = xMin; x <= xMax; x++) {
    for (let y = yMin; y <= yMax; y++) {
      const rTile = railIdx.getTile(z, x, y);
      const aTile = abandonedIdx.getTile(z, x, y);
      const sTile = z >= 8 ? stationIdx.getTile(z, x, y) : null;
      const layers = {};
      if (rTile && rTile.features && rTile.features.length > 0) {
        layers.railways = rTile;
        layerZoomCounts.railways[z] = (layerZoomCounts.railways[z] || 0) + 1;
      }
      if (aTile && aTile.features && aTile.features.length > 0) {
        layers.abandoned = aTile;
        layerZoomCounts.abandoned[z] = (layerZoomCounts.abandoned[z] || 0) + 1;
      }
      if (sTile && sTile.features && sTile.features.length > 0) {
        layers.stations = sTile;
        layerZoomCounts.stations[z] = (layerZoomCounts.stations[z] || 0) + 1;
      }
      if (Object.keys(layers).length === 0) continue;

      const gz = zlib.gzipSync(Buffer.from(vtpbf.fromGeojsonVt(layers, { version: 2 })));
      const dir = path.join(TMP_RAIL, String(z), String(x));
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, `${y}.pbf.gz`), gz);
      zCnt++;
      tileCount++;
      zoomCounts[z] = (zoomCounts[z] || 0) + 1;
      totalBytes += gz.length;
    }
  }
  console.log(`  z=${z}: ${zCnt.toLocaleString()} tiles (cum ${(totalBytes / 1024 / 1024).toFixed(2)} MB)`);
}

fs.writeFileSync(
  path.join(TMP_RAIL, 'tile_manifest.json'),
  JSON.stringify({ totalTiles: tileCount, zoomCounts, layerZoomCounts }, null, 2),
  'utf8'
);
console.log(
  `Historical railway tiles done in ${((Date.now() - t0) / 1000).toFixed(1)}s: ${tileCount.toLocaleString()} tiles (${(totalBytes / 1024 / 1024).toFixed(2)} MiB gzipped)`
);
