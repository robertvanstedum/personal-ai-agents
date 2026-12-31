// lib/static.mjs - zero-dependency static server bound to 127.0.0.1.
// Mounts: /pkg/ -> the package folder, /viewer/ -> the kit viewer. GET/HEAD only, no directory listings, no traversal.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';

const MIME = { '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8', '.json': 'application/json; charset=utf-8', '.md': 'text/markdown; charset=utf-8',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.svg': 'image/svg+xml', '.webp': 'image/webp',
  '.gif': 'image/gif', '.woff2': 'font/woff2', '.woff': 'font/woff', '.txt': 'text/plain; charset=utf-8', '.ico': 'image/x-icon' };

/** mounts: {'/pkg': '/abs/dir', '/viewer': '/abs/dir'} */
export function createServer(mounts) {
  const roots = Object.entries(mounts).map(([p, dir]) => [p.replace(/\/$/, ''), path.resolve(dir)]);
  return http.createServer((req, res) => {
    const send = (code, body, type = 'text/plain; charset=utf-8', extra = {}) => { res.writeHead(code, { 'content-type': type, 'cache-control': 'no-store', ...extra }); res.end(req.method === 'HEAD' ? undefined : body); };
    if (req.method !== 'GET' && req.method !== 'HEAD') return send(405, 'method not allowed');
    let url;
    try { url = new URL(req.url, 'http://127.0.0.1'); } catch { return send(400, 'bad request'); }
    let pathname;
    try { pathname = decodeURIComponent(url.pathname); } catch { return send(400, 'bad path'); }
    if (pathname === '/favicon.ico') return send(204, '');
    if (pathname === '/') return send(302, '', 'text/plain', { location: '/viewer/index.html?pkg=/pkg/' });
    for (const [prefix, root] of roots) {
      if (pathname !== prefix && !pathname.startsWith(prefix + '/')) continue;
      if (pathname === prefix) return send(302, '', 'text/plain', { location: prefix + '/' });
      let file = path.resolve(root, '.' + pathname.slice(prefix.length));
      if (file !== root && !file.startsWith(root + path.sep)) return send(403, 'forbidden');
      try { if (fs.statSync(file).isDirectory()) file = path.join(file, 'index.html'); } catch { return send(404, 'not found'); }
      let data;
      try { data = fs.readFileSync(file); } catch { return send(404, 'not found'); }
      return send(200, data, MIME[path.extname(file).toLowerCase()] || 'application/octet-stream');
    }
    return send(404, 'not found');
  });
}

/** Listen on 127.0.0.1. port 0 = pick a free port. Returns {server, port, origin, close()}. */
export function listen(server, port) {
  return new Promise((resolve, reject) => {
    server.once('error', (e) => reject(e.code === 'EADDRINUSE' ? new Error(`Port ${port} is in use. Set PORT=<free port> (or PORT=0 for any).`) : e));
    server.listen(port, '127.0.0.1', () => {
      const p = server.address().port;
      resolve({ server, port: p, origin: `http://127.0.0.1:${p}`, close: () => new Promise((r) => { server.close(() => r()); server.closeAllConnections?.(); }) });
    });
  });
}
