// CodeBmax's Python sandbox bridge. This page runs on the sandbox origin (see sandbox.py),
// which has no Heros cookies, so Python code from a project can't act as the user on Heros.
// It runs Python in a worker, talks to the CodeBmax page only through a private message port,
// and answers the preview's requests for Python web apps through the service worker.
const PACKAGE_BASE_URL = 'https://cdn.jsdelivr.net/pyodide/v314.0.7/full/';
const INTERRUPT_SIGNAL = 2;
const RESTART_DELAY_MS = 700;
// Files Python makes that don't belong in the project: databases and bytecode.
const LOCAL_ONLY = /(^|\/)__pycache__\/|\.(pyc|sqlite3?|db)$/i;

const config = document.body.dataset;
const parentOrigin = config.parent;
const isolated = self.crossOriginIsolated && typeof SharedArrayBuffer === 'function';

let port = null; // To the CodeBmax page.
let worker = null;
let interruptBuffer = null;
let nextId = 1;
const pending = new Map();
const mounts = new Map(); // path > bytes, so a restart can put the project back.
const generated = new Map(); // Files Python made, such as db.sqlite3, kept across restarts.
const packages = new Set();
const cookies = new Map();
let server = null; // { argv, port }
let restartTimer = null;
let restarting = null;
let initOptions = null;
let lastEnv = {}; // The project's environment variables, kept for server restarts.

const toParent = (message, transfer = []) => port?.postMessage(message, transfer);
const notice = (text) => toParent({ type: 'output', stream: 'notice', text: `${text}\n` });

// ── Python's worker ──────────────────────────────────────────────────────────

function workerCall(type, payload = {}, transfer = []) {
  return new Promise((resolve, reject) => {
    const id = nextId;
    nextId += 1;
    pending.set(id, { resolve, reject });
    worker.postMessage({ ...payload, type, id }, transfer);
  });
}

function failPending(message) {
  pending.forEach(({ reject }) => reject(new Error(message)));
  pending.clear();
}

async function startWorker() {
  // A worker started from a blob: URL inherits this page's isolation, and can import
  // Heros's static files because they're sent with a CORS header.
  const source = `import ${JSON.stringify(config.workerUrl)};`;
  const url = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
  worker = new Worker(url, { type: 'module' });
  URL.revokeObjectURL(url);
  worker.onmessage = ({ data }) => {
    if (data.type === 'reply') {
      const entry = pending.get(data.id);
      if (!entry) return;
      pending.delete(data.id);
      if (data.error) entry.reject(new Error(data.error));
      else entry.resolve(data.result);
    } else if (data.type === 'output') {
      toParent({ type: 'output', stream: data.stream, text: data.text });
    } else if (data.type === 'server') {
      serverEvent(data);
    }
  };
  worker.onerror = (event) => failPending(event.message || 'Python stopped.');
  interruptBuffer = isolated ? new Uint8Array(new SharedArrayBuffer(1)) : null;
  const pyodideUrl = config.pyodideUrl;
  return workerCall('init', {
    pyodideUrl,
    indexUrl: new URL('.', pyodideUrl).href,
    interruptBuffer,
    packageBaseUrl: PACKAGE_BASE_URL,
  });
}

function serverEvent({ state, port: serverPort, argv }) {
  if (state === 'started') {
    server = { argv: argv ?? server?.argv, port: serverPort };
    toParent({ type: 'server', state, port: serverPort, origin: self.location.origin });
  } else {
    server = null;
    toParent({ type: 'server', state: 'stopped', port: serverPort });
  }
}

// Files Python created or changed go back to the editor, except databases and bytecode.
async function reportChanges() {
  let changed;
  try {
    changed = await workerCall('changes');
  } catch (error) {
    return;
  }
  const files = [];
  for (const file of changed) {
    if (LOCAL_ONLY.test(file.path)) {
      generated.set(file.path, file.bytes);
    } else {
      mounts.set(file.path, file.bytes);
      files.push(file);
    }
  }
  // Copied, not transferred: the bridge keeps its own copy for restarts.
  if (files.length) toParent({ type: 'files', files });
}

// Restarting gives Python fresh copies of every module, which is how edits take effect.
async function restartServer() {
  if (!server || restarting) return;
  const { argv } = server;
  restarting = (async () => {
    notice('Restarting the server with your changes...');
    try {
      await reportChanges();
      worker.terminate();
      failPending('Python was restarted.');
      await startWorker();
      await workerCall('mount', { files: [...mounts, ...generated].map(([path, bytes]) => ({ path, bytes })) });
      if (packages.size) await workerCall('pip', { names: [...packages] });
      await workerCall('command', { argv, env: lastEnv });
    } catch (error) {
      notice(`The server couldn't restart: ${error.message}`);
      server = null;
      toParent({ type: 'server', state: 'stopped' });
    } finally {
      restarting = null;
    }
  })();
  await restarting;
}

function sameBytes(a, b) {
  return a && b && a.length === b.length && a.every((value, index) => value === b[index]);
}

// ── Requests from the CodeBmax page ─────────────────────────────────────────

const handlers = {
  async init() {
    initOptions = await startWorker();
    return { ...initOptions, isolated };
  },
  async mount({ files }) {
    const changed = files.filter(({ path, bytes }) => !sameBytes(mounts.get(path), bytes));
    changed.forEach(({ path, bytes }) => mounts.set(path, bytes));
    if (changed.length) await workerCall('mount', { files: changed });
    if (server && changed.some(({ path }) => !LOCAL_ONLY.test(path))) {
      clearTimeout(restartTimer);
      restartTimer = setTimeout(restartServer, RESTART_DELAY_MS);
    }
    return {};
  },
  async remove({ path }) {
    mounts.delete(path);
    return workerCall('remove', { path });
  },
  async pip(payload) {
    const result = await workerCall('pip', payload);
    result.installed.forEach((name) => packages.add(name));
    return result;
  },
  async line(payload) {
    const result = await workerCall('line', payload);
    if (result.state !== 'more') await reportChanges();
    return result;
  },
  async file(payload) {
    const result = await workerCall('file', payload);
    await reportChanges();
    return result;
  },
  async command(payload) {
    lastEnv = payload.env ?? {};
    const result = await workerCall('command', payload);
    await reportChanges();
    return result;
  },
  async 'stop-server'() {
    clearTimeout(restartTimer);
    const stopped = server?.port;
    await workerCall('stop-server');
    server = null;
    return { port: stopped };
  },
  interrupt() {
    if (interruptBuffer) {
      interruptBuffer[0] = INTERRUPT_SIGNAL;
      return { restarted: false };
    }
    // Without isolation, the only way to stop running Python is to start it again.
    worker.terminate();
    failPending('Python was stopped.');
    server = null;
    return startWorker()
      .then(() => workerCall('mount', { files: [...mounts, ...generated].map(([path, bytes]) => ({ path, bytes })) }))
      .then(() => ({ restarted: true }));
  },
};

async function handleParent({ data }) {
  const { type, id, ...payload } = data ?? {};
  // A Ctrl+C from before must not stop the next thing that runs.
  if (interruptBuffer && ['line', 'file', 'command', 'pip'].includes(type)) interruptBuffer[0] = 0;
  const handler = Object.hasOwn(handlers, type) ? handlers[type] : null;
  if (!handler) {
    toParent({ type: 'reply', id, error: 'Unknown request.' });
    return;
  }
  try {
    if (restarting && type !== 'interrupt') await restarting;
    const result = await handler(payload);
    toParent({ type: 'reply', id, result });
  } catch (error) {
    toParent({ type: 'reply', id, error: String(error?.message ?? error) });
  }
}

// ── Requests from the preview, through the service worker ──────────────────

// The app's cookies live here, because a service worker's responses can't set cookies.
function storeCookie(header) {
  const [pair, ...attributes] = header.split(';');
  const index = pair.indexOf('=');
  if (index <= 0) return;
  const name = pair.slice(0, index).trim();
  const value = pair.slice(index + 1).trim();
  let expired = false;
  for (const attribute of attributes) {
    const [key, raw = ''] = attribute.split('=');
    const lower = key.trim().toLowerCase();
    if (lower === 'max-age' && Number(raw) <= 0) expired = true;
    if (lower === 'expires' && Date.parse(raw) < Date.now()) expired = true;
  }
  if (expired) cookies.delete(name);
  else cookies.set(name, value);
}

function localAddress(value, appPort) {
  try {
    const url = new URL(value);
    if (url.origin !== self.location.origin) return value;
    return `http://localhost:${appPort}${url.pathname}${url.search}`;
  } catch (error) {
    return value;
  }
}

async function handleHttp(request) {
  if (restarting) await restarting;
  if (!server) {
    return {
      status: 503,
      error: 'No Python server is running. Start one in the CodeBmax terminal, for example python manage.py runserver.',
    };
  }
  const appPort = server.port;
  const headers = request.headers.filter(([name]) => !['cookie', 'host', 'origin', 'referer'].includes(name));
  if (cookies.size) headers.push(['cookie', [...cookies].map(([name, value]) => `${name}=${value}`).join('; ')]);
  // To the app, requests look like they come from its own localhost address, as with runserver.
  if (!['GET', 'HEAD'].includes(request.method)) headers.push(['origin', `http://localhost:${appPort}`]);
  if (request.referrer) headers.push(['referer', localAddress(request.referrer, appPort)]);

  let reply;
  try {
    reply = await workerCall('http', {
      method: request.method,
      path: request.path,
      query: request.query,
      headers,
      body: request.body ? new Uint8Array(request.body) : null,
    });
  } catch (error) {
    return { status: 502, error: `The Python app stopped: ${error.message}` };
  }
  const out = [];
  for (const [name, value] of reply.headers) {
    const lower = name.toLowerCase();
    if (lower === 'set-cookie') storeCookie(value);
    else if (lower === 'location') out.push([name, value.replace(new RegExp(`^https?://(localhost|127\\.0\\.0\\.1|0\\.0\\.0\\.0):${appPort}`), self.location.origin)]);
    else out.push([name, value]);
  }
  return { status: reply.status, statusText: reply.statusText, headers: out, body: reply.body };
}

// ── Start ───────────────────────────────────────────────────────────────────

async function startServiceWorker() {
  try {
    const registration = await navigator.serviceWorker.register('/__codebmax/sw.js', { scope: '/' });
    await navigator.serviceWorker.ready;
    const active = registration.active ?? (await navigator.serviceWorker.ready).active;
    active?.postMessage({ type: 'codebmax-bridge-hello' });
    navigator.serviceWorker.addEventListener('message', async (event) => {
      if (event.data?.type !== 'codebmax-http' || !event.ports[0]) return;
      const reply = await handleHttp(event.data.request);
      event.ports[0].postMessage(reply, reply.body?.buffer ? [reply.body.buffer] : []);
    });
    return true;
  } catch (error) {
    console.error('CodeBmax sandbox could not start its service worker', error);
    return false;
  }
}

async function main() {
  // The server checked ?parent= already, and only that page can show this one.
  if (!parentOrigin || window.parent === window) return;
  const previews = await startServiceWorker();
  const channel = new MessageChannel();
  port = channel.port1;
  port.onmessage = handleParent;
  window.parent.postMessage({ type: 'codebmax-sandbox-ready', previews, isolated }, parentOrigin, [channel.port2]);
}

main();
