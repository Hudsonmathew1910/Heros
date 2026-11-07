// The terminal panel. It offers one shell, opened in a folder named after the project.
// The shell's engine comes from stackblitz.com, so it starts only after the user has
// seen the notice and clicked to start it. A private Python-only terminal is the
// fallback for when StackBlitz is blocked or the user prefers not to use it.
import { LIMITS, SKIPPED_DIRECTORIES } from './config.js';
import { normalizePath } from './paths.js';
import { preferences } from './storage.js';
import { buildMountTree, collectTerminalFiles, isSecretPath } from './terminal-files.js';
import { PythonSession } from './terminal-python.js';
import { STATIC_SERVER_PATH, STATIC_SERVER_PORT, STATIC_SERVER_SOURCE } from './static-server.js';
import { byId, toast } from './ui.js';

const THEME = {
  background: '#121411',
  foreground: '#e3e6d6',
  cursor: '#a9bf8c',
  selectionBackground: '#46593a99',
};
const SHELL_CONSENT = 'nodeTerminalAccepted';
const SAFE_RUN_PATH = /^[A-Za-z0-9._\-/ ]+$/;
const SYNC_DELAY_MS = 400;
const MAX_SYNC_BATCH = 200;
const shellQuote = (path) => `'${path}'`;

function withTimeout(promise, milliseconds, message) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = window.setTimeout(() => reject(new Error(message)), milliseconds);
  });
  return Promise.race([promise, timeout]).finally(() => window.clearTimeout(timer));
}

function folderNameFor(workspace) {
  const name = String(workspace.repo ?? workspace.name ?? '').replace(/[^A-Za-z0-9._-]/g, '-');
  return /^[.-]*$/.test(name) ? 'project' : name;
}

export class TerminalPanel {
  constructor(app) {
    this.app = app;
    this.urls = byId('cbApp').dataset;
    this.panel = byId('terminalPanel');
    this.active = null;
    this.libraries = null;
    this.sessions = { node: null, python: null };
    this.setupResizer();
    window.addEventListener('resize', () => this.fit());
  }

  get isOpen() {
    return !this.panel.hidden;
  }

  toggle() {
    if (this.isOpen) {
      this.close();
      return undefined;
    }
    this.panel.hidden = false;
    byId('terminalResizer').hidden = false;
    byId('terminalToggle').setAttribute('aria-pressed', 'true');
    return this.show(this.active ?? 'node');
  }

  close() {
    this.panel.hidden = true;
    byId('terminalResizer').hidden = true;
    byId('terminalToggle').setAttribute('aria-pressed', 'false');
    this.app.layoutEditor();
  }

  setStatus(message) {
    byId('terminalStatus').textContent = message;
  }

  switchMode() {
    return this.show(this.active === 'python' ? 'node' : 'python');
  }

  show(kind) {
    if (!this.isOpen) {
      this.panel.hidden = false;
      byId('terminalResizer').hidden = false;
      byId('terminalToggle').setAttribute('aria-pressed', 'true');
    }
    this.active = kind;
    byId('terminalSwitch').textContent = kind === 'python' ? 'Full terminal' : 'Python only';
    byId('nodeTerminal').hidden = kind !== 'node';
    byId('pythonTerminal').hidden = kind !== 'python';
    byId('terminalError').hidden = true;

    const needsConsent = kind === 'node' && !this.sessions.node && preferences.get(SHELL_CONSENT, '') !== 'yes';
    byId('nodeConsent').hidden = !needsConsent;
    if (needsConsent) {
      byId('nodeTerminal').hidden = true;
      this.setStatus('');
      return Promise.resolve();
    }
    this.app.layoutEditor();
    const session = this.sessions[kind];
    if (session) {
      this.fit();
      session.terminal.focus();
      this.setStatus(session.statusText ?? '');
      return Promise.resolve();
    }
    return kind === 'node' ? this.startNode() : this.startPython();
  }

  acceptNode() {
    preferences.set(SHELL_CONSENT, 'yes');
    return this.show('node');
  }

  showError(message) {
    this.setStatus('');
    byId('terminalErrorText').textContent = message;
    byId('terminalError').hidden = false;
  }

  async loadLibraries() {
    if (!this.libraries) {
      this.libraries = Promise.all([
        import(new URL(this.urls.xtermUrl, window.location.href).href),
        import(new URL(this.urls.xtermFitUrl, window.location.href).href),
      ]).catch((error) => {
        this.libraries = null;
        throw error;
      });
    }
    return this.libraries;
  }

  async createTerminal(hostId) {
    const [{ Terminal }, { FitAddon }] = await this.loadLibraries();
    const terminal = new Terminal({
      convertEol: false,
      cursorBlink: true,
      fontFamily: 'ui-monospace, "Cascadia Code", "SF Mono", Menlo, Consolas, monospace',
      fontSize: 13,
      scrollback: 5000,
      theme: THEME,
    });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    const host = byId(hostId);
    host.replaceChildren();
    terminal.open(host);
    fit.fit();
    return { terminal, fit };
  }

  fit() {
    if (!this.isOpen || !this.active) return;
    const session = this.sessions[this.active];
    if (!session) return;
    try {
      session.fit.fit();
      session.onResize?.(session.terminal.cols, session.terminal.rows);
    } catch (error) {
      // The panel can have no size for a moment while it's being toggled.
    }
  }

  reportSkipped({ secrets, skipped }) {
    if (secrets > 0) toast(`Kept ${secrets} secret-looking files, such as .env, out of the terminal.`);
    if (skipped > 0) toast(`${skipped} large files weren't copied to the terminal.`, 'warning');
  }

  // ── Shell ──────────────────────────────────────────────────────────────────

  async startNode() {
    if (this.startingNode) return;
    this.startingNode = true;
    const session = { kind: 'node' };
    const workspace = this.app.getWorkspace();
    const folder = folderNameFor(workspace);
    try {
      this.setStatus('Starting terminal...');
      Object.assign(session, await this.createTerminal('nodeTerminal'));
      const url = new URL(this.urls.webcontainerUrl, window.location.href).href;
      const { WebContainer } = await import(url);
      session.container = await withTimeout(
        WebContainer.boot({ coep: 'require-corp', workdirName: folder }),
        LIMITS.terminalBootTimeoutMs,
        'timeout',
      );
      this.setStatus('Copying files...');
      const collected = await collectTerminalFiles(workspace, (done, total) => {
        this.setStatus(`Copying files ${done} of ${total}...`);
      });
      await session.container.mount(buildMountTree(collected.files));
      this.reportSkipped(collected);

      session.container.on('server-ready', (port, serverUrl) => this.serverReady(session, port, serverUrl));
      session.container.on('port', (port, type) => {
        if (type === 'close') this.preview?.serverClosed(port);
      });
      session.container.on('error', (error) => {
        console.error('CodeBmax terminal error', error);
        this.showError('The terminal hit an error. Use Restart to try again.');
      });
      this.watchFiles(session);
      session.terminal.writeln('\x1b[90mA private copy of your project. node, npm and python work here.\x1b[0m');
      session.terminal.writeln('\x1b[90mChanged files return to the editor. For git, use Commit & push.\x1b[0m');
      session.terminal.writeln('');
      await this.spawnShell(session);
      this.sessions.node = session;
      session.statusText = `~/${folder}`;
      if (this.active === 'node') {
        this.setStatus(session.statusText);
        session.terminal.focus();
      }
    } catch (error) {
      console.error('CodeBmax could not start the terminal', error);
      session.terminal?.dispose();
      await session.container?.teardown?.();
      byId('nodeTerminal').hidden = true;
      this.showError(
        'The terminal could not start. StackBlitz may be unreachable, or your browser may be blocking it. '
        + 'In Brave, turn off Shields for this site. In Chrome, allow third-party cookies for this site. '
        + 'You can also use the Python only terminal, which doesn\'t need StackBlitz.',
      );
    } finally {
      this.startingNode = false;
    }
  }

  async spawnShell(session) {
    const { terminal, container } = session;
    const shell = await container.spawn('jsh', { terminal: { cols: terminal.cols, rows: terminal.rows } });
    const writer = shell.input.getWriter();
    shell.output.pipeTo(new WritableStream({ write: (data) => terminal.write(data) })).catch(() => {});
    // One write at a time, with bursts sent together, because separate messages
    // for each key can scramble fast typing and pasted text.
    let pendingInput = '';
    let sending = false;
    session.send = async (data) => {
      pendingInput += data;
      if (sending) return;
      sending = true;
      try {
        while (pendingInput) {
          const chunk = pendingInput;
          pendingInput = '';
          await writer.write(chunk);
        }
      } catch (error) {
        pendingInput = ''; // The shell has gone, and exit reports that to the user.
      } finally {
        sending = false;
      }
    };
    session.inputListener?.dispose();
    session.inputListener = terminal.onData((data) => {
      session.send(data);
    });
    session.onResize = (cols, rows) => shell.resize({ cols, rows });
    session.shell = shell;
    // Restarting aborts the process, which rejects this promise, and that's expected.
    shell.exit.then(() => {
      if (this.sessions.node === session) terminal.writeln('\r\nThe shell exited. Use Restart for a new one.');
    }, () => {});
  }

  // ── Terminal to editor ─────────────────────────────────────────────────────

  // New and changed files come back to the workspace. Deletions don't, so a stray
  // rm -rf in this sandbox can't wipe the user's real folder or repository changes.
  watchFiles(session) {
    session.changed = new Set();
    session.watcher = session.container.fs.watch('.', { recursive: true }, (_, fileName) => {
      const name = typeof fileName === 'string' ? fileName : new TextDecoder().decode(fileName);
      session.changed.add(name);
      window.clearTimeout(session.syncTimer);
      session.syncTimer = window.setTimeout(() => this.syncFromTerminal(session), SYNC_DELAY_MS);
    });
  }

  async syncFromTerminal(session) {
    if (session.syncing) {
      session.syncTimer = window.setTimeout(() => this.syncFromTerminal(session), SYNC_DELAY_MS);
      return;
    }
    session.syncing = true;
    // Filter before applying the limit, because npm install alone touches thousands
    // of node_modules files, which would crowd out files such as package-lock.json.
    const paths = [...session.changed]
      .map((raw) => normalizePath(raw))
      .filter((path) => path && !isSecretPath(path)
        && !path.split('/').some((segment) => SKIPPED_DIRECTORIES.has(segment)));
    session.changed.clear();
    const workspace = this.app.getWorkspace();
    let applied = 0;
    try {
      for (const path of paths.slice(0, MAX_SYNC_BATCH)) {
        if (await this.syncFile(session, workspace, path)) applied += 1;
      }
      if (paths.length > MAX_SYNC_BATCH) {
        toast(`More than ${MAX_SYNC_BATCH} files changed in the terminal, so only some came back to the editor.`, 'warning');
      }
    } finally {
      session.syncing = false;
    }
    if (applied > 0) await this.app.afterTerminalSync();
  }

  async syncFile(session, workspace, path) {
    // readFile doesn't reliably refuse a folder, and writing one back would create
    // an empty file where the folder should be. Only a real file gets past readdir.
    try {
      await session.container.fs.readdir(path);
      return false;
    } catch (error) {
      // Not a folder, so carry on.
    }
    let bytes;
    try {
      bytes = await session.container.fs.readFile(path);
    } catch (error) {
      return false; // The file has already gone.
    }
    if (bytes.length > LIMITS.maxTerminalFileBytes) return false;
    try {
      const current = await workspace.read(path);
      if (current.bytes.length === bytes.length && current.bytes.every((value, index) => value === bytes[index])) {
        return false; // This is the editor's own save coming back.
      }
    } catch (error) {
      // It's new to the workspace.
    }
    try {
      return await this.app.applyTerminalChange(path, bytes);
    } catch (error) {
      console.error('CodeBmax could not bring back a terminal file', error);
      toast(`${path} changed in the terminal but couldn't be saved to your project.`, 'warning');
      return false;
    }
  }

  serverReady(session, port, url) {
    if (port === STATIC_SERVER_PORT) {
      // Run decides which page to open, so only record the server here.
      this.preview?.ports.set(port, url);
      this.preview?.renderPorts();
      session.resolveStaticServer?.();
      return;
    }
    this.preview?.serverReady(port, url);
  }

  // Starts the built-in web server once, then Run can show any HTML file.
  async ensureStaticServer(session) {
    if (session.staticServer) return session.staticServer;
    session.staticServer = (async () => {
      const ready = new Promise((resolve) => {
        session.resolveStaticServer = resolve;
      });
      await session.container.fs.mkdir('.codebmax', { recursive: true });
      await session.container.fs.writeFile(STATIC_SERVER_PATH, STATIC_SERVER_SOURCE);
      const server = await session.container.spawn('node', [STATIC_SERVER_PATH], { output: false });
      server.exit.catch(() => {}); // Restarting the terminal aborts it.
      await withTimeout(ready, LIMITS.staticServerTimeoutMs, 'The web server took too long to start.');
    })();
    try {
      await session.staticServer;
    } catch (error) {
      session.staticServer = null;
      throw error;
    }
    return session.staticServer;
  }

  async runHtml(file) {
    await this.show('node');
    const session = this.sessions.node;
    if (!session) {
      if (!byId('nodeConsent').hidden) toast('Start the terminal, then click Run again.');
      return;
    }
    session.showingStaticPage = true;
    this.setStatus('Starting preview...');
    await this.ensureStaticServer(session);
    this.setStatus(session.statusText);
    const path = file.path.split('/').map(encodeURIComponent).join('/');
    this.preview.show(STATIC_SERVER_PORT, path);
  }

  async stopNode() {
    const session = this.sessions.node;
    this.sessions.node = null;
    if (!session) return;
    this.preview?.reset();
    window.clearTimeout(session.syncTimer);
    window.clearTimeout(session.previewTimer);
    session.watcher?.close();
    session.inputListener?.dispose();
    session.terminal.dispose();
    try {
      await session.container.teardown();
    } catch (error) {
      console.error('CodeBmax terminal teardown failed', error);
    }
  }

  // ── Python only ────────────────────────────────────────────────────────────

  async startPython() {
    if (this.startingPython) return;
    this.startingPython = true;
    const session = { kind: 'python' };
    try {
      this.setStatus('Starting Python...');
      Object.assign(session, await this.createTerminal('pythonTerminal'));
      session.python = new PythonSession({
        terminal: session.terminal,
        workerUrl: this.urls.pythonWorkerUrl,
        pyodideUrl: this.urls.pyodideUrl,
      });
      await session.python.start();
      this.setStatus('Copying files...');
      const collected = await collectTerminalFiles(this.app.getWorkspace());
      await session.python.mount(collected.files);
      this.reportSkipped(collected);
      this.sessions.python = session;
      session.statusText = 'Python only, stays in this browser';
      if (this.active === 'python') {
        this.setStatus(session.statusText);
        session.terminal.focus();
      }
    } catch (error) {
      console.error('CodeBmax could not start Python', error);
      session.python?.stop();
      session.terminal?.dispose();
      byId('pythonTerminal').hidden = true;
      this.showError('Python could not start. Check your connection and use Restart to try again.');
    } finally {
      this.startingPython = false;
    }
  }

  stopPython() {
    const session = this.sessions.python;
    this.sessions.python = null;
    if (!session) return;
    session.python.stop();
    session.terminal.dispose();
  }

  // ── Actions ────────────────────────────────────────────────────────────────

  async restart() {
    const kind = this.active;
    if (!kind) return;
    if (kind === 'node') await this.stopNode();
    else this.stopPython();
    byId('terminalError').hidden = true;
    await this.show(kind);
  }

  // Saves the open file, then runs it in whichever terminal is available.
  async runActiveFile() {
    const file = this.app.getActiveFile();
    if (!file) {
      toast('Open a file to run it.');
      return;
    }
    const isPython = /\.py$/i.test(file.path);
    if (/\.html?$/i.test(file.path)) {
      if (await this.app.saveActiveFile()) await this.runHtml(file);
      return;
    }
    if (!isPython && !/\.(c|m)?js$/i.test(file.path)) {
      toast('Run works with Python, JavaScript and HTML files. Use the terminal for anything else.');
      return;
    }
    if (!SAFE_RUN_PATH.test(file.path)) {
      toast("This file's name has characters the terminal can't run safely. Rename it first.", 'warning');
      return;
    }
    if (!(await this.app.saveActiveFile())) return;

    const shellAllowed = this.sessions.node || preferences.get(SHELL_CONSENT, '') === 'yes';
    if (isPython && this.active === 'python') {
      await this.runInPython(file);
      return;
    }
    if (isPython && !shellAllowed) {
      await this.show('python');
      await this.runInPython(file);
      return;
    }
    await this.show('node');
    const session = this.sessions.node;
    if (session) {
      await session.send(`${isPython ? 'python' : 'node'} ${shellQuote(file.path)}\n`);
    } else if (isPython && !byId('terminalError').hidden) {
      await this.show('python');
      await this.runInPython(file);
    }
  }

  async runInPython(file) {
    const session = this.sessions.python;
    if (!session) return;
    const ran = await session.python.runFile(file.path, file.text);
    if (!ran) toast('Python is busy. Press Ctrl+C in the terminal to stop it.', 'warning');
  }

  // ── Editor to terminal ─────────────────────────────────────────────────────

  async fileSaved(path, bytes) {
    if (isSecretPath(path)) return;
    const { node, python } = this.sessions;
    try {
      if (node) {
        const directory = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : null;
        if (directory) await node.container.fs.mkdir(directory, { recursive: true });
        await node.container.fs.writeFile(path, bytes);
        // Frameworks like Vite refresh themselves, but the built-in server's pages don't.
        if (node.showingStaticPage && this.preview?.current?.port === STATIC_SERVER_PORT) {
          window.clearTimeout(node.previewTimer);
          node.previewTimer = window.setTimeout(() => this.preview?.reload(), 150);
        }
      }
      if (python) await python.python.mount([{ path, bytes }]);
    } catch (error) {
      console.error('CodeBmax could not update the terminal copy', error);
      toast('The terminal may have an older copy of this file. Use Restart to refresh it.', 'warning');
    }
  }

  async fileRemoved(path) {
    const { node, python } = this.sessions;
    try {
      if (node) await node.container.fs.rm(path, { recursive: true, force: true });
      if (python) await python.python.remove(path);
    } catch (error) {
      console.error('CodeBmax could not remove the terminal copy', error);
    }
  }

  async workspaceChanged() {
    const wasNode = Boolean(this.sessions.node);
    const wasPython = Boolean(this.sessions.python);
    await this.stopNode();
    this.stopPython();
    if (this.isOpen && ((this.active === 'node' && wasNode) || (this.active === 'python' && wasPython))) {
      await this.show(this.active);
    }
  }

  setupResizer() {
    const handle = byId('terminalResizer');
    const apply = (height) => {
      const clamped = Math.min(Math.max(height, 120), Math.max(window.innerHeight - 220, 120));
      this.panel.style.setProperty('--cb-terminal-h', `${clamped}px`);
      return clamped;
    };
    const stored = Number(preferences.get('terminalHeight', 0));
    if (stored > 0) apply(stored);
    handle.addEventListener('pointerdown', (event) => {
      handle.setPointerCapture(event.pointerId);
      const start = event.clientY;
      const startHeight = this.panel.offsetHeight;
      const onMove = (move) => {
        preferences.set('terminalHeight', apply(startHeight + start - move.clientY));
        this.fit();
      };
      const onUp = () => {
        handle.removeEventListener('pointermove', onMove);
        handle.removeEventListener('pointerup', onUp);
      };
      handle.addEventListener('pointermove', onMove);
      handle.addEventListener('pointerup', onUp);
    });
  }
}
