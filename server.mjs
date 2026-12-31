import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { pipeline } from 'node:stream';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PUBLIC_DIR = path.resolve(__dirname, 'public');
const PUBLIC_REAL_DIR = fs.realpathSync(PUBLIC_DIR);
const PORT = Number(process.env.PORT || 8765);

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.geojson': 'application/geo+json; charset=utf-8',
  '.pbf': 'application/x-protobuf',
  '.pmtiles': 'application/octet-stream',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
};

const COMPRESSIBLE_EXTS = new Set(['.pbf', '.geojson', '.html', '.js', '.css', '.json', '.svg']);

function isInsideDir(baseDir, targetPath) {
  const rel = path.relative(baseDir, targetPath);
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel));
}

function acceptsGzip(headerVal) {
  if (!headerVal) return false;
  let gzipQ = null;
  let starQ = null;
  for (const part of String(headerVal).split(',')) {
    const segs = part.trim().toLowerCase().split(';');
    const enc = segs[0].trim();
    let q = 1;
    for (let i = 1; i < segs.length; i++) {
      const m = segs[i].trim().match(/^q=(\d*(?:\.\d+)?)$/);
      if (m) q = Number(m[1]);
    }
    if (enc === 'gzip' || enc === 'x-gzip') gzipQ = q;
    else if (enc === '*') starQ = q;
  }
  if (gzipQ !== null) return gzipQ > 0;
  return starQ !== null && starQ > 0;
}

function parseSingleByteRange(rangeHeader, fileSize) {
  const m = String(rangeHeader).trim().match(/^bytes=(\d*)-(\d*)$/);
  if (!m) return { kind: 'ignore' };
  const startStr = m[1];
  const endStr = m[2];
  if (startStr === '' && endStr === '') return { kind: 'ignore' };
  if (fileSize <= 0) return { kind: 'unsatisfiable' };

  if (startStr === '') {
    // Suffix byte range: bytes=-N returns the last N bytes
    const suffixLen = Number.parseInt(endStr, 10);
    if (!Number.isFinite(suffixLen) || suffixLen <= 0) return { kind: 'unsatisfiable' };
    const start = Math.max(0, fileSize - suffixLen);
    return { kind: 'ok', start, end: fileSize - 1 };
  }

  const start = Number.parseInt(startStr, 10);
  const end = endStr === '' ? fileSize - 1 : Math.min(Number.parseInt(endStr, 10), fileSize - 1);
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start >= fileSize || start > end) {
    return { kind: 'unsatisfiable' };
  }
  return { kind: 'ok', start, end };
}

function streamToResponse(streams, res) {
  pipeline(...streams, res, (err) => {
    if (!err) return;
    if (err.code === 'ERR_STREAM_PREMATURE_CLOSE' || err.code === 'ECONNRESET' || err.code === 'EPIPE') return;
    console.error('Stream delivery error:', err.message);
    if (!res.headersSent) {
      res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Internal Server Error');
    } else if (!res.destroyed) {
      res.destroy();
    }
  });
}

const server = http.createServer((req, res) => {
  const rawPath = (req.url || '/').split('?')[0];
  let urlPath;
  try {
    urlPath = decodeURIComponent(rawPath);
  } catch {
    res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('Bad Request');
    return;
  }
  if (urlPath.includes('\0')) {
    res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('Bad Request');
    return;
  }

  const relPath = urlPath === '/' ? 'index.html' : urlPath.replace(/^\/+/, '');
  const fullPath = path.resolve(PUBLIC_DIR, relPath);

  if (!isInsideDir(PUBLIC_DIR, fullPath)) {
    res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('Forbidden');
    return;
  }

  fs.realpath(fullPath, (rpErr, realPath) => {
    if (rpErr) {
      if (relPath.startsWith('tiles/') && relPath.endsWith('.pbf')) {
        res.writeHead(204, { 'Access-Control-Allow-Origin': '*' });
        res.end();
        return;
      }
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Not Found');
      return;
    }

    if (!isInsideDir(PUBLIC_REAL_DIR, realPath)) {
      res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Forbidden');
      return;
    }

    fs.stat(realPath, (err, st) => {
      if (err || !st.isFile()) {
        res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
        res.end('Not Found');
        return;
      }

      const ext = path.extname(realPath).toLowerCase();
      const contentType = MIME[ext] || 'application/octet-stream';
      const baseHeaders = {
        'Content-Type': contentType,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Headers': 'Range',
        'Access-Control-Expose-Headers': 'Accept-Ranges, Content-Range, Content-Length, ETag',
        'Accept-Ranges': 'bytes',
        'Cache-Control': ext === '.pmtiles' || ext === '.pbf' ? 'public, max-age=3600' : 'no-cache',
      };
      if (COMPRESSIBLE_EXTS.has(ext)) {
        baseHeaders.Vary = 'Accept-Encoding';
      }

      const willGzip = COMPRESSIBLE_EXTS.has(ext) && acceptsGzip(req.headers['accept-encoding']);

      if (req.method === 'HEAD') {
        if (willGzip) {
          res.writeHead(200, { ...baseHeaders, 'Content-Encoding': 'gzip' });
        } else {
          res.writeHead(200, { ...baseHeaders, 'Content-Length': st.size });
        }
        res.end();
        return;
      }

      const range = req.headers.range;
      if (range) {
        const parsed = parseSingleByteRange(range, st.size);
        if (parsed.kind === 'unsatisfiable') {
          res.writeHead(416, { ...baseHeaders, 'Content-Range': `bytes */${st.size}` });
          res.end();
          return;
        }
        if (parsed.kind === 'ok') {
          const { start, end } = parsed;
          res.writeHead(206, {
            ...baseHeaders,
            'Content-Range': `bytes ${start}-${end}/${st.size}`,
            'Content-Length': end - start + 1,
          });
          streamToResponse([fs.createReadStream(realPath, { start, end })], res);
          return;
        }
      }

      if (willGzip) {
        res.writeHead(200, { ...baseHeaders, 'Content-Encoding': 'gzip' });
        streamToResponse([fs.createReadStream(realPath), zlib.createGzip()], res);
      } else {
        res.writeHead(200, { ...baseHeaders, 'Content-Length': st.size });
        streamToResponse([fs.createReadStream(realPath)], res);
      }
    });
  });
});

server.listen(PORT, '127.0.0.1', () => {
  console.log(`Japan Land Price Map running at http://127.0.0.1:${PORT}`);
});
