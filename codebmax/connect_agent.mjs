#!/usr/bin/env node
// CodeBmax Connect: lets the CodeBmax terminal run commands on this computer.
//
// Run it in your project folder:   node codebmax-connect.mjs
// Then click the link it prints. Press Ctrl+C here to disconnect.
//
// How it stays safe:
//   - It listens only on 127.0.0.1, so other computers can't reach it.
//   - Every request needs a random code that's made fresh each time it starts.
//   - It only answers the CodeBmax site it was downloaded from, and refuses other web pages.
//   - It checks the Host header, so a web page can't reach it through a DNS trick.
//   - Every command it runs is printed here, so you can see what CodeBmax does.
// It uses only Node.js itself (version 18 or newer) and installs nothing.

import { execFile, spawn } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';

const SITE = '__CODEBMAX_SITE__';
const ALLOWED_ORIGINS = new Set(__CODEBMAX_ORIGINS__);
const VERSION = 1;
const DEFAULT_PORT = 47821;
const MAX_SESSIONS = 8;
const MAX_BODY_BYTES = 64 * 1024;
const MAX_COMMAND_LENGTH = 8 * 1024;
const MAX_BUFFERED_BYTES = 1024 * 1024;
const MAX_BAD_CODES = 50;
const IS_WINDOWS = process.platform === 'win32';

function option(name) {
  const index = process.argv.indexOf(`--${name}`);
  return index > -1 ? process.argv[index + 1] : undefined;
}

const root = path.resolve(option('folder') ?? process.cwd());
if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
  console.error(`Not a folder: ${root}`);
  process.exit(1);
}
const token = crypto.randomBytes(32).toString('base64url');
const sessions = new Map();
let badCodes = 0;
let port = Number(option('port') ?? DEFAULT_PORT);

const log = (message) => console.log(`\x1b[90m[CodeBmax]\x1b[0m ${message}`);

function sameToken(header) {
  const expected = Buffer.from(`Bearer ${token}`);
  const given = Buffer.from(String(header ?? ''));
  return given.length === expected.length && crypto.timingSafeEqual(given, expected);
}

function send(res, status, body) {
  res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' });
  res.end(JSON.stringify(body));
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        reject(new Error('Too large'));
        req.destroy();
      } else {
        chunks.push(chunk);
      }
    });
    req.on('end', () => {
      try {
        resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {});
      } catch (error) {
        reject(error);
      }
    });
    req.on('error', reject);
  });
}

// ── Sessions: one per terminal tab, each with its own folder and running command ──

function emit(session, event) {
  const line = `${JSON.stringify(event)}\n`;
  if (session.stream && !session.stream.writableEnded) {
    session.stream.write(line);
    return;
  }
  session.buffered.push(line);
  session.bufferedBytes += line.length;
  while (session.bufferedBytes > MAX_BUFFERED_BYTES && session.buffered.length) {
    session.bufferedBytes -= session.buffered.shift().length;
  }
}

function createSession(env) {
  const id = crypto.randomBytes(12).toString('base64url');
  const extra = {};
  for (const [key, value] of Object.entries(env ?? {})) {
    if (/^[A-Za-z_][A-Za-z0-9_]{0,99}$/.test(key) && typeof value === 'string' && value.length < 10000) extra[key] = value;
  }
  const session = { id, cwd: root, env: extra, child: null, stream: null, buffered: [], bufferedBytes: 0 };
  sessions.set(id, session);
  return session;
}

function changeFolder(session, target) {
  const home = os.homedir();
  const raw = (target ?? '').trim().replace(/^\/d\s+/i, '').replace(/^["']|["']$/g, '');
  const next = raw ? path.resolve(session.cwd, raw.replace(/^~(?=$|[\\/])/, home)) : home;
  if (!fs.existsSync(next) || !fs.statSync(next).isDirectory()) {
    emit(session, { t: 'out', d: `cd: no such folder: ${raw}\r\n` });
  } else {
    session.cwd = next;
  }
  emit(session, { t: 'exit', code: 0, cwd: session.cwd });
}

function run(session, command) {
  log(`ran in ${session.cwd}: ${command}`);
  const cd = /^\s*cd(?:\s+(.*))?\s*$/i.exec(command);
  if (cd) {
    changeFolder(session, cd[1]);
    return;
  }
  const env = { ...process.env, ...session.env, FORCE_COLOR: '1', PYTHONUNBUFFERED: '1', CODEBMAX: '1' };
  const child = IS_WINDOWS
    ? spawn(process.env.ComSpec || 'cmd.exe', ['/d', '/s', '/c', `"${command}"`], { cwd: session.cwd, env, windowsVerbatimArguments: true, windowsHide: true })
    : spawn(process.env.SHELL || '/bin/sh', ['-c', command], { cwd: session.cwd, env, detached: true });
  session.child = child;
  const forward = (chunk) => emit(session, { t: 'out', d: chunk.toString('utf8') });
  child.stdout.on('data', forward);
  child.stderr.on('data', forward);
  child.on('error', (error) => emit(session, { t: 'out', d: `${error.message}\r\n` }));
  child.on('close', (code, signal) => {
    if (session.child === child) session.child = null;
    emit(session, { t: 'exit', code: code ?? (signal ? 130 : 1), cwd: session.cwd });
  });
}

// Stops the running command and everything it started, like Ctrl+C in a terminal.
function stop(session) {
  const child = session.child;
  if (!child || child.exitCode !== null) return;
  if (IS_WINDOWS) {
    execFile('taskkill', ['/pid', String(child.pid), '/T', '/F'], () => {});
  } else {
    try {
      process.kill(-child.pid, 'SIGINT');
    } catch (error) {
      child.kill('SIGINT');
    }
    setTimeout(() => {
      if (child.exitCode === null) {
        try { process.kill(-child.pid, 'SIGKILL'); } catch (error) { child.kill('SIGKILL'); }
      }
    }, 3000);
  }
}

function closeSession(session) {
  stop(session);
  session.stream?.end();
  sessions.delete(session.id);
}

// ── HTTP ─────────────────────────────────────────────────────────────────────

async function handle(req, res) {
  // Only this computer's own address, so a web page can't reach here through DNS rebinding.
  const host = String(req.headers.host ?? '').toLowerCase();
  if (host !== `127.0.0.1:${port}` && host !== `localhost:${port}`) {
    send(res, 403, { error: 'Wrong host' });
    return;
  }
  // Only the CodeBmax site. Any other web page is refused before anything else happens.
  const origin = req.headers.origin;
  if (!origin || !ALLOWED_ORIGINS.has(origin)) {
    send(res, 403, { error: 'This helper only answers CodeBmax.' });
    return;
  }
  res.setHeader('Access-Control-Allow-Origin', origin);
  res.setHeader('Vary', 'Origin');
  if (req.method === 'OPTIONS') {
    res.setHeader('Access-Control-Allow-Methods', 'GET, POST, DELETE');
    res.setHeader('Access-Control-Allow-Headers', 'authorization, content-type');
    res.setHeader('Access-Control-Max-Age', '600');
    // Chrome asks before a public site reaches this computer, and needs this answer.
    if (req.headers['access-control-request-private-network']) res.setHeader('Access-Control-Allow-Private-Network', 'true');
    res.writeHead(204);
    res.end();
    return;
  }
  if (!sameToken(req.headers.authorization)) {
    badCodes += 1;
    log(`refused a request with a wrong code (${badCodes})`);
    send(res, 401, { error: 'Wrong code' });
    if (badCodes >= MAX_BAD_CODES) {
      log('Too many wrong codes. Stopping to be safe. Start the helper again to get a new code.');
      process.exit(1);
    }
    return;
  }

  const url = new URL(req.url, `http://${host}`);
  const parts = url.pathname.split('/').filter(Boolean);
  try {
    if (req.method === 'GET' && url.pathname === '/info') {
      send(res, 200, { version: VERSION, folder: path.basename(root), platform: process.platform, node: process.version });
      return;
    }
    if (req.method === 'POST' && url.pathname === '/sessions') {
      if (sessions.size >= MAX_SESSIONS) {
        send(res, 429, { error: 'Too many terminals are open.' });
        return;
      }
      const body = await readJson(req);
      const session = createSession(body.env);
      send(res, 201, { id: session.id, cwd: session.cwd });
      return;
    }
    const session = parts[0] === 'sessions' ? sessions.get(parts[1]) : null;
    if (!session) {
      send(res, 404, { error: 'Not found' });
      return;
    }
    const action = parts[2] ?? '';
    if (req.method === 'GET' && action === 'events') {
      session.stream?.end();
      res.writeHead(200, { 'content-type': 'application/x-ndjson', 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' });
      session.stream = res;
      session.buffered.forEach((line) => res.write(line));
      session.buffered = [];
      session.bufferedBytes = 0;
      const ping = setInterval(() => res.write('{"t":"ping"}\n'), 15000);
      req.on('close', () => {
        clearInterval(ping);
        if (session.stream === res) session.stream = null;
      });
      return;
    }
    if (req.method === 'POST' && action === 'run') {
      const { command } = await readJson(req);
      if (typeof command !== 'string' || !command.trim() || command.length > MAX_COMMAND_LENGTH || /[\r\n\0]/.test(command)) {
        send(res, 400, { error: 'Not a single command' });
        return;
      }
      if (session.child) {
        send(res, 409, { error: 'A command is still running' });
        return;
      }
      run(session, command);
      send(res, 202, {});
      return;
    }
    if (req.method === 'POST' && action === 'input') {
      const { data } = await readJson(req);
      if (typeof data === 'string' && session.child?.stdin.writable) session.child.stdin.write(data);
      send(res, 200, {});
      return;
    }
    if (req.method === 'POST' && action === 'stop') {
      stop(session);
      send(res, 200, {});
      return;
    }
    if (req.method === 'DELETE' && !action) {
      closeSession(session);
      send(res, 200, {});
      return;
    }
    send(res, 404, { error: 'Not found' });
  } catch (error) {
    send(res, 400, { error: 'Bad request' });
  }
}

const server = http.createServer((req, res) => {
  handle(req, res).catch(() => {
    if (!res.headersSent) send(res, 500, { error: 'Something went wrong' });
  });
});
server.requestTimeout = 0; // The events stream stays open.

function listen(attempt = 0) {
  server.once('error', (error) => {
    if (error.code === 'EADDRINUSE' && attempt < 20) {
      port += 1;
      listen(attempt + 1);
    } else {
      console.error(`Couldn't start: ${error.message}`);
      process.exit(1);
    }
  });
  server.listen(port, '127.0.0.1', () => {
    const link = `${SITE}/codebmax/#connect=${port}.${token}`;
    console.log('');
    console.log(`\x1b[1mCodeBmax Connect\x1b[0m is running for ${root}`);
    console.log('');
    console.log('Open this link to connect CodeBmax to this folder:');
    console.log(`  \x1b[36m${link}\x1b[0m`);
    console.log('');
    console.log(`Or paste this code into CodeBmax: ${port}.${token}`);
    console.log('');
    console.log('Commands from CodeBmax run on this computer, with your permissions, and are listed here.');
    console.log('Keep this window open while you work. Press Ctrl+C to disconnect.');
    console.log('');
  });
}

process.on('SIGINT', () => {
  sessions.forEach(closeSession);
  log('Disconnected.');
  process.exit(0);
});

listen();
