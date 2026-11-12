// CodeBmax's Python sandbox service worker. It runs on the sandbox origin, never on Heros.
// Python web apps can't listen on a port in the browser, so each request the preview makes
// is passed to the bridge page, which hands it to the Python app and sends back its answer.
const RESERVED = '/__codebmax/';
const BRIDGE_PATH = '/__codebmax/bridge/';
const REQUEST_TIMEOUT_MS = 120000;
const NULL_BODY_STATUS = new Set([101, 103, 204, 205, 304]);
const REDIRECT_STATUS = new Set([301, 302, 303, 307, 308]);

let bridgeId = null;

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('message', (event) => {
  // The bridge says hello when it starts, so requests go to the newest CodeBmax tab.
  if (event.data?.type === 'codebmax-bridge-hello' && event.source) {
    const path = new URL(event.source.url).pathname;
    if (path === BRIDGE_PATH) bridgeId = event.source.id;
  }
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  // Other sites, and the sandbox's own files, go to the network as usual.
  if (url.origin !== self.location.origin || url.pathname.startsWith(RESERVED)) return;
  event.respondWith(forward(event.request, url));
});

async function findBridge() {
  if (bridgeId) {
    const client = await self.clients.get(bridgeId);
    if (client) return client;
  }
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  const bridges = windows.filter((client) => new URL(client.url).pathname === BRIDGE_PATH);
  const newest = bridges.at(-1) ?? null;
  bridgeId = newest?.id ?? null;
  return newest;
}

const escapeHtml = (text) => String(text).replace(/[&<>"']/g, (character) => `&#${character.charCodeAt(0)};`);

function page(status, rawTitle, rawMessage) {
  const title = escapeHtml(rawTitle);
  const message = escapeHtml(rawMessage);
  const html = `<!doctype html><meta charset="utf-8"><title>${title}</title>`
    + '<body style="font-family:system-ui,sans-serif;max-width:560px;margin:48px auto;padding:0 16px;color:#333">'
    + `<h1 style="font-size:20px">${title}</h1><p>${message}</p></body>`;
  return new Response(html, { status, headers: sandboxHeaders({ 'content-type': 'text/html; charset=utf-8' }) });
}

function sandboxHeaders(init) {
  const headers = new Headers(init);
  // The preview sits inside the CodeBmax page, which is cross-origin isolated.
  headers.set('Cross-Origin-Embedder-Policy', 'credentialless');
  headers.set('Cross-Origin-Resource-Policy', 'cross-origin');
  return headers;
}

async function forward(request, url) {
  const bridge = await findBridge();
  if (!bridge) {
    return page(503, 'CodeBmax is closed', 'Python apps run inside a CodeBmax tab. Open CodeBmax and start the server again.');
  }
  const body = ['GET', 'HEAD'].includes(request.method) ? null : await request.arrayBuffer();
  const message = {
    method: request.method,
    path: url.pathname,
    query: url.search.slice(1),
    headers: [...request.headers],
    referrer: request.referrer,
    body,
  };
  const reply = await new Promise((resolve) => {
    const channel = new MessageChannel();
    const timer = setTimeout(() => resolve({ status: 504, error: 'The Python app took too long to answer.' }), REQUEST_TIMEOUT_MS);
    channel.port1.onmessage = ({ data }) => {
      clearTimeout(timer);
      resolve(data);
    };
    bridge.postMessage({ type: 'codebmax-http', request: message }, [channel.port2, ...(body ? [body] : [])]);
  });

  if (reply.error) return page(reply.status ?? 502, 'The Python app could not answer', reply.error);
  const headers = sandboxHeaders(reply.headers);
  if (REDIRECT_STATUS.has(reply.status) && headers.has('location')) {
    // Built by hand, not with Response.redirect(), so it keeps the isolation headers above.
    // Without them the CodeBmax page refuses to show where the redirect leads.
    headers.set('location', new URL(headers.get('location'), url).href);
    return new Response(null, { status: reply.status, headers });
  }
  const responseBody = NULL_BODY_STATUS.has(reply.status) || request.method === 'HEAD' ? null : reply.body;
  return new Response(responseBody, { status: reply.status, statusText: reply.statusText ?? '', headers });
}
