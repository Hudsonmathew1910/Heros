// A small web server, copied into the terminal's sandbox so Run can show HTML files.
// It runs there with Node, never on the Heros server.
export const STATIC_SERVER_PATH = '.codebmax/static-server.mjs';
export const STATIC_SERVER_PORT = 8377;

export const STATIC_SERVER_SOURCE = `
import { createReadStream, statSync } from 'node:fs';
import { createServer } from 'node:http';
import { extname, join, resolve, sep } from 'node:path';

const root = resolve(process.cwd());
const types = {
  '.html': 'text/html; charset=utf-8', '.htm': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8', '.json': 'application/json',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
  '.webp': 'image/webp', '.ico': 'image/x-icon', '.woff2': 'font/woff2', '.txt': 'text/plain; charset=utf-8',
};

function fail(response, status, message) {
  response.writeHead(status, { 'Content-Type': 'text/plain; charset=utf-8' });
  response.end(message);
}

createServer((request, response) => {
  let target;
  try {
    target = resolve(join(root, decodeURIComponent(new URL(request.url, 'http://x').pathname)));
  } catch (error) {
    fail(response, 400, 'Bad request');
    return;
  }
  if (target !== root && !target.startsWith(root + sep)) {
    fail(response, 403, 'Forbidden');
    return;
  }
  try {
    if (statSync(target).isDirectory()) target = join(target, 'index.html');
    statSync(target);
  } catch (error) {
    fail(response, 404, 'Not found');
    return;
  }
  response.writeHead(200, {
    'Content-Type': types[extname(target).toLowerCase()] ?? 'application/octet-stream',
    'Cache-Control': 'no-store',
  });
  createReadStream(target).on('error', () => response.destroy()).pipe(response);
}).listen(${STATIC_SERVER_PORT});
`;
