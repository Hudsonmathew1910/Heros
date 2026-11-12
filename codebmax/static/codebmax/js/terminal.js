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
import { settings } from './settings.js';
import { byId, showDialog, toast } from './ui.js';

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

// Errors that look like bugs in the user's project but come from running in the browser.
// Each gets a plain explanation once per shell, printed after the tool's own output.
const KNOWN_PROBLEMS = [
  {
    id: 'next-app-router',
    pattern: /Expected (workStore to be initialized|workUnitAsyncStorage to have a store)/,
    text: "CodeBmax: Next.js's App Router (the app/ folder) can't run in the browser terminal. "
      + 'Its engine loses AsyncLocalStorage values, which the App Router needs. Projects that use the '
      + 'Pages Router (the pages/ folder) run. You can still edit this project here and commit it.',
  },
  {
    id: 'turbopack',
    pattern: /Turbopack is not supported on this platform/,
    text: 'CodeBmax: use npm run dev -- --webpack. The -- matters: without it npm keeps --webpack and Next.js never sees it. '
      + "Turbopack needs native code the browser terminal can't load.",
  },
  {
    id: 'next-no-build',
    pattern: /Could not find a production build in the '\.next' directory/,
    text: 'CodeBmax: build first with npm run build -- --webpack, or use npm run dev for a development server.',
  },
];

// The shell's pip: it asks CodeBmax, through an escape sequence the terminal doesn't show,
// to run the same command in the Python terminal.
const COMMANDS_DIR = '.codebmax/bin';
const PIP_COMMAND = `#!/usr/bin/env node
const argv = ['pip', ...process.argv.slice(2)];
console.log('\\x1b[90mpip runs in the Python terminal, which has your packages. Switching to it...\\x1b[0m');
process.stdout.write('\\x1b]1337;CodeBmax=' + Buffer.from(JSON.stringify(argv)).toString('base64') + '\\x07');
`;
const HAND_OVER = /\x1b\]1337;CodeBmax=([A-Za-z0-9+/=]{1,4000})\x07/;
const SAFE_WORD = /^[\w@./:=<>!~,[\]+-]{1,300}$/;
const MISSING_MODULE = /No module named '(django|flask|fastapi|uvicorn|numpy|pandas|requests|sklearn|scipy|pydantic|[\w.]+)'|Couldn't import Django/;

// The command on the last prompt line, such as "python manage.py migrate".
function lastShellCommand(terminal) {
  const buffer = terminal.buffer.active;
  for (let index = buffer.length - 1; index >= Math.max(0, buffer.length - 200); index -= 1) {
    const text = buffer.getLine(index)?.translateToString(true) ?? '';
    const at = text.indexOf('❯ ');
    if (at > -1 && text.slice(at + 2).trim()) return text.slice(at + 2).trim();
  }
  return null;
}

function explainKnownProblem(terminal, data, hinted) {
  const text = typeof data === 'string' ? data : '';
  for (const problem of KNOWN_PROBLEMS) {
    if (hinted.has(problem.id) || !problem.pattern.test(text)) continue;
    hinted.add(problem.id);
    terminal.write(`\r\n\x1b[33m${problem.text}\x1b[0m\r\n`);
  }
}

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
    this.nextShellNumber = 1;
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
    return this.active ? this.show(this.active) : this.defaultKind().then((kind) => this.show(kind));
  }

  // A Python project (manage.py, requirements.txt or pyproject.toml, and no package.json)
  // opens in the Python terminal, which has pip and runs Django, Flask and FastAPI.
  async defaultKind() {
    if (!this.urls.previewOrigin) return 'node';
    const files = await this.app.getWorkspace().listAllFiles().catch(() => []);
    const names = new Set(files.filter((path) => !path.includes('/')));
    const python = ['manage.py', 'requirements.txt', 'pyproject.toml'].some((name) => names.has(name));
    return python && !names.has('package.json') ? 'python' : 'node';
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
    this.renderShellTabs();
    if (needsConsent) {
      byId('nodeTerminal').hidden = true;
      this.setStatus('');
      return Promise.resolve();
    }
    this.app.layoutEditor();
    const session = this.sessions[kind];
    if (session) {
      this.fit();
      this.paneOf(session).terminal.focus();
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

  // A node session has several shells, and a Python session is a single pane.
  paneOf(session) {
    return session.kind === 'node' ? session.activeShell : session;
  }

  // Makes file:line references and web addresses in terminal output clickable.
  addLinks(terminal) {
    terminal.registerLinkProvider({
      provideLinks: (lineNumber, callback) => {
        this.findLinks(terminal, lineNumber).then(callback, () => callback([]));
      },
    });
  }

  // A server in this terminal runs inside the browser, so the localhost address it prints
  // isn't on the user's computer. Those links open the preview for that port instead.
  openAddress(address) {
    let url;
    try {
      url = new URL(address);
    } catch (error) {
      return;
    }
    const local = ['localhost', '127.0.0.1', '0.0.0.0', '[::1]'].includes(url.hostname);
    if (!local) {
      window.open(url.href, '_blank', 'noopener,noreferrer');
      return;
    }
    const port = Number(url.port || (url.protocol === 'https:' ? 443 : 80));
    if (this.preview?.ports.has(port)) {
      this.preview.show(port, `${url.pathname.replace(/^\//, '')}${url.search}${url.hash}`);
    } else {
      toast(`Nothing is running on port ${port} in this terminal yet. When a server starts, it opens in the Preview panel.`);
    }
  }

  async findLinks(terminal, lineNumber) {
    const text = terminal.buffer.active.getLine(lineNumber - 1)?.translateToString(true) ?? '';
    const links = [];
    const add = (start, length, activate) => {
      links.push({
        text: text.slice(start, start + length),
        range: { start: { x: start + 1, y: lineNumber }, end: { x: start + length, y: lineNumber } },
        activate,
      });
    };
    for (const match of text.matchAll(/https?:\/\/[^\s'"<>)]+/g)) {
      add(match.index, match[0].length, () => this.openAddress(match[0]));
    }
    const candidates = [
      // Python tracebacks: File "app.py", line 12
      ...[...text.matchAll(/File "([^"]+)", line (\d+)/g)],
      // Node and most compilers: src/app.js:12:5
      ...[...text.matchAll(/((?:\/?[\w@.-]+\/)*[\w@.-]+\.[A-Za-z0-9]+):(\d+)(?::\d+)?/g)],
    ];
    const workspace = this.app.getWorkspace();
    for (const match of candidates) {
      const path = this.projectPath(match[1]);
      // Only real project files become links, so version numbers and the like don't.
      if (path && !text.slice(0, match.index).endsWith('//') && await workspace.exists(path)) {
        add(match.index, match[0].length, () => this.app.openFile(path, Number(match[2])));
      }
    }
    return links;
  }

  // Turns a path printed by a program into a project path, or null.
  projectPath(raw) {
    const prefix = `/home/${folderNameFor(this.app.getWorkspace())}/`;
    let path = raw.replace(/^file:\/\//, '');
    if (path.startsWith(prefix)) path = path.slice(prefix.length);
    path = path.replace(/^\.\//, '').replace(/^\/project\//, '');
    return normalizePath(path) === path ? path : null;
  }

  async createTerminal(hostId) {
    const [{ Terminal }, { FitAddon }] = await this.loadLibraries();
    const terminal = new Terminal({
      convertEol: false,
      cursorBlink: true,
      fontFamily: 'ui-monospace, "Cascadia Code", "SF Mono", Menlo, Consolas, monospace',
      fontSize: settings.get('terminalFontSize'),
      scrollback: 5000,
      theme: THEME,
    });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    const host = typeof hostId === 'string' ? byId(hostId) : hostId;
    if (typeof hostId === 'string') host.replaceChildren();
    terminal.open(host);
    fit.fit();
    this.addLinks(terminal);
    return { terminal, fit };
  }

  fit() {
    if (!this.isOpen || !this.active) return;
    const session = this.sessions[this.active];
    if (!session) return;
    try {
      const pane = this.paneOf(session);
      pane.fit.fit();
      pane.onResize?.(pane.terminal.cols, pane.terminal.rows);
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
      byId('nodeTerminal').replaceChildren();
      session.shells = [];
      session.deleted = new Set();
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
      this.app.ledger.add('StackBlitz terminal engine', `Copied ${collected.files.length} files from ${workspace.name}. ${collected.secrets} secret-looking files were kept out`);

      session.container.on('server-ready', (port, serverUrl) => this.serverReady(session, port, serverUrl));
      session.container.on('port', (port, type) => {
        if (type === 'close') this.preview?.serverClosed(port);
      });
      session.container.on('error', (error) => {
        console.error('CodeBmax terminal error', error);
        this.showError('The terminal hit an error. Use Restart to try again.');
      });
      this.watchFiles(session);
      await this.installCommands(session);
      session.binPath = `/home/${folder}/${COMMANDS_DIR}`;
      const first = await this.addShell(session);
      first.terminal.writeln('\x1b[90mA private copy of your project. node, npm, pip and python work here.\x1b[0m');
      first.terminal.writeln('\x1b[90mChanged files return to the editor. For git, use Commit & push.\x1b[0m');
      first.terminal.writeln('');
      this.sessions.node = session;
      session.statusText = `~/${folder}`;
      this.renderShellTabs();
      if (this.active === 'node') {
        this.setStatus(session.statusText);
        first.terminal.focus();
      }
    } catch (error) {
      console.error('CodeBmax could not start the terminal', error);
      session.shells?.forEach((shell) => shell.terminal.dispose());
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

  // ── Shell tabs ─────────────────────────────────────────────────────────────

  async addShell(session, label = null) {
    const host = document.createElement('div');
    host.className = 'cb-term-pane';
    byId('nodeTerminal').append(host);
    session.shells.forEach((other) => {
      other.host.hidden = true;
    });
    const pane = { host, id: this.nextShellNumber, label: label ?? `Shell ${this.nextShellNumber}` };
    this.nextShellNumber += 1;
    Object.assign(pane, await this.createTerminal(host));
    session.shells.push(pane);
    session.activeShell = pane;
    await this.spawnShell(session, pane);
    this.renderShellTabs();
    return pane;
  }

  selectShell(session, pane) {
    session.shells.forEach((other) => {
      other.host.hidden = other !== pane;
    });
    session.activeShell = pane;
    this.renderShellTabs();
    this.fit();
    pane.terminal.focus();
  }

  closeShell(session, pane) {
    if (session.shells.length === 1) {
      toast('This is the last shell. Use Restart for a new one, or close the panel.');
      return;
    }
    pane.closing = true;
    pane.inputListener?.dispose();
    pane.process?.kill();
    pane.terminal.dispose();
    pane.host.remove();
    const index = session.shells.indexOf(pane);
    session.shells.splice(index, 1);
    if (session.activeShell === pane) this.selectShell(session, session.shells[Math.max(index - 1, 0)]);
    else this.renderShellTabs();
  }

  renderShellTabs() {
    const host = byId('terminalTabs');
    const session = this.sessions.node;
    if (this.active !== 'node' || !session) {
      host.replaceChildren();
      return;
    }
    const tabs = session.shells.map((pane) => {
      const tab = document.createElement('span');
      tab.className = `cb-shell-tab${pane === session.activeShell ? ' is-active' : ''}`;
      const select = document.createElement('button');
      select.type = 'button';
      select.textContent = pane.label;
      select.addEventListener('click', () => this.selectShell(session, pane));
      tab.append(select);
      if (session.shells.length > 1) {
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'cb-shell-close';
        close.textContent = '\u00d7';
        close.setAttribute('aria-label', `Close ${pane.label}`);
        close.addEventListener('click', () => this.closeShell(session, pane));
        tab.append(close);
      }
      return tab;
    });
    const add = document.createElement('button');
    add.type = 'button';
    add.className = 'cb-shell-add';
    add.textContent = '+';
    add.title = 'New shell';
    add.setAttribute('aria-label', 'New shell');
    add.id = 'terminalAddShell';
    add.addEventListener('click', () => this.addShell(session).then((pane) => pane.terminal.focus()));
    host.replaceChildren(...tabs, add);
  }

  // ── Project scripts ────────────────────────────────────────────────────────

  async projectScripts() {
    let text;
    try {
      text = await this.app.readFile('package.json');
    } catch (error) {
      return null;
    }
    if (text === null) return null;
    try {
      const scripts = JSON.parse(text).scripts ?? {};
      return Object.keys(scripts).filter((name) => /^[\w:.-]+$/.test(name));
    } catch (error) {
      toast("package.json couldn't be read. Check it for errors.", 'warning');
      return [];
    }
  }

  // Next.js 16 builds with Turbopack by default, which needs native code the browser terminal
  // can't load. Its Webpack mode works, so a plain `next dev` or `next build` gets --webpack.
  async needsWebpack(name) {
    try {
      const pkg = JSON.parse(await this.app.readFile('package.json'));
      const script = String(pkg.scripts?.[name] ?? '');
      if (!/\bnext\s+(dev|build)\b/.test(script) || /--(webpack|turbo|turbopack)\b/.test(script)) return false;
      const range = String(pkg.dependencies?.next ?? pkg.devDependencies?.next ?? '');
      const major = Number(range.match(/\d+/)?.[0]);
      return !Number.isFinite(major) || major >= 16;
    } catch (error) {
      return false;
    }
  }

  // The App Router lives in app/ or src/app/. The Pages Router, which runs, uses pages/.
  async usesAppRouter() {
    const files = await this.app.getWorkspace().listAllFiles().catch(() => []);
    return files.some((path) => /^(src\/)?app\/(.*\/)?(page|layout)\.(jsx?|tsx?|mdx)$/.test(path));
  }

  // Each script gets its own shell, so a dev server doesn't block other commands.
  async runScript(name) {
    if (!/^[\w:.-]+$/.test(name)) return;
    if (!(await this.app.saveAll())) return;
    await this.show('node');
    const session = this.sessions.node;
    if (!session) {
      if (!byId('nodeConsent').hidden) toast('Start the terminal, then run the script again.');
      return;
    }
    let installed = true;
    try {
      await session.container.fs.readdir('node_modules');
    } catch (error) {
      installed = false;
    }
    const webpack = await this.needsWebpack(name);
    const extra = webpack ? ' -- --webpack' : '';
    if (webpack && (await this.usesAppRouter())) {
      toast("This Next.js project uses the App Router (the app/ folder), which can't run in the browser terminal. "
        + 'It will stop with "Expected workStore to be initialized". To run it, use Open in Codespaces in the GitHub tab, or your computer.', 'warning', 12000);
    }
    const command = `${installed ? '' : 'npm install && '}npm run ${name}${extra}\n`;
    const label = `npm ${name}`;
    const existing = session.shells.find((pane) => pane.label === label);
    if (existing) {
      this.selectShell(session, existing);
      await existing.send('\x03');
      window.setTimeout(() => existing.send(command), 400);
      return;
    }
    const pane = await this.addShell(session, label);
    pane.terminal.focus();
    await pane.send(command);
  }

  // ── Python from the shell ──────────────────────────────────────────────────
  // The shell's own python can't install packages, and has no Django or Flask. So pip, and a
  // python command that fails for a missing module, run in the Python terminal instead,
  // which has pip and runs web apps. To the user it's one terminal that works.

  async installCommands(session) {
    const { container } = session;
    await container.fs.mkdir(COMMANDS_DIR, { recursive: true });
    for (const name of ['pip', 'pip3']) {
      await container.fs.writeFile(`${COMMANDS_DIR}/${name}`, PIP_COMMAND);
    }
    const chmod = await container.spawn('chmod', ['+x', `${COMMANDS_DIR}/pip`, `${COMMANDS_DIR}/pip3`], { output: false });
    await chmod.exit;
  }

  watchForPython(pane, data) {
    if (typeof data !== 'string') return;
    // pip asked for its command to run in the Python terminal.
    const handOver = HAND_OVER.exec(data);
    if (handOver) {
      let argv = null;
      try {
        argv = JSON.parse(atob(handOver[1]));
      } catch (error) {
        return;
      }
      if (Array.isArray(argv) && argv.every((word) => typeof word === 'string' && SAFE_WORD.test(word))) {
        this.runInPythonTerminal(argv.join(' '));
      }
      return;
    }
    // The shell's python failed for a module only the Python terminal has, such as django.
    if (!MISSING_MODULE.test(data)) return;
    const command = lastShellCommand(pane.terminal);
    if (!command || !/^python3?\s+\S/.test(command) || command === pane.lastHandedOver) return;
    pane.lastHandedOver = command;
    pane.terminal.writeln('\r\n\x1b[90mCodeBmax: running this in the Python terminal, which has pip and runs Django, Flask and FastAPI.\x1b[0m');
    this.runInPythonTerminal(command);
  }

  async runInPythonTerminal(line) {
    if (!this.urls.previewOrigin) return;
    await this.show('python');
    this.sessions.python?.python.submitLine(line);
  }

  // ── A shell's process ──────────────────────────────────────────────────────

  async spawnShell(session, pane) {
    const { terminal } = pane;
    const { container } = session;
    const env = {
      ...(await this.app.getProjectEnv()),
      // CodeBmax's own commands, such as pip, come first.
      PATH: `${session.binPath}:/bin:/usr/bin:/usr/local/bin`,
      // Next.js 16 defaults to Turbopack, which can't run here. This makes every
      // next dev and next build use Webpack, however they're started.
      IS_WEBPACK_TEST: '1',
    };
    const shell = await container.spawn('jsh', { env, terminal: { cols: terminal.cols, rows: terminal.rows } });
    const writer = shell.input.getWriter();
    const hinted = new Set();
    shell.output.pipeTo(new WritableStream({
      write: (data) => {
        terminal.write(data);
        explainKnownProblem(terminal, data, hinted);
        this.watchForPython(pane, data);
      },
    })).catch(() => {});
    // One write at a time, with bursts sent together, because separate messages
    // for each key can scramble fast typing and pasted text.
    let pendingInput = '';
    let sending = false;
    pane.send = async (data) => {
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
    pane.inputListener?.dispose();
    pane.inputListener = terminal.onData((data) => {
      pane.send(data);
    });
    pane.onResize = (cols, rows) => shell.resize({ cols, rows });
    pane.process = shell;
    // Restarting aborts the process, which rejects this promise, and that's expected.
    shell.exit.then(() => {
      if (this.sessions.node === session && !pane.closing) {
        terminal.writeln('\r\nThis shell exited. Open a new one with +.');
      }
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
    this.renderDeleted();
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
      session.deleted.delete(path);
    } catch (error) {
      // Deleted in the terminal. The project keeps it until the user reviews the deletion.
      if (await workspace.exists(path)) session.deleted.add(path);
      return false;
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

  renderDeleted() {
    const button = byId('terminalDeleted');
    const count = this.sessions.node?.deleted.size ?? 0;
    button.hidden = count === 0;
    button.textContent = `${count} deleted here: review`;
  }

  async reviewDeleted() {
    const session = this.sessions.node;
    if (!session || session.deleted.size === 0) return;
    const paths = [...session.deleted];
    const choice = await showDialog({
      title: 'Files deleted in the terminal',
      message: `${paths.slice(0, 20).join(', ')}${paths.length > 20 ? `, and ${paths.length - 20} more` : ''}. These are still in your project. Rewind keeps a copy if you delete them.`,
      buttons: [
        { label: 'Keep them', value: 'keep' },
        { label: 'Delete from my project', value: 'delete', kind: 'danger' },
      ],
    });
    if (choice === null) return;
    session.deleted.clear();
    this.renderDeleted();
    if (choice === 'delete') await this.app.applyTerminalDeletions(paths);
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
    session.shells.forEach((pane) => {
      pane.closing = true;
      pane.inputListener?.dispose();
      pane.terminal.dispose();
    });
    byId('nodeTerminal').replaceChildren();
    this.renderShellTabs();
    this.renderDeleted();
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
        previewOrigin: this.urls.previewOrigin,
      });
      session.python.onPackageInstall = (names) => {
        this.app.ledger.add('Python package sites', `Downloaded ${names.join(', ')}. No project files were sent`);
      };
      session.python.getEnv = () => this.app.getProjectEnv();
      session.python.onServer = ({ state, port, origin }) => {
        if (state === 'started') this.preview?.serverReady(port, origin, { python: true });
        else this.preview?.serverClosed(port);
      };
      session.python.onFilesChanged = (files) => {
        this.applyPythonFiles(files).catch((error) => console.error('CodeBmax could not bring back Python files', error));
      };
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
      this.showError(this.urls.previewOrigin
        ? 'Python could not start. Check your connection and use Restart to try again.'
        : "Python isn't available on this server yet: it needs its sandbox address (CODEBMAX_PREVIEW_ORIGIN).");
    } finally {
      this.startingPython = false;
    }
  }

  // Files Python made or changed, such as Django migrations, come back to the project.
  // They come from the sandbox, so each one is checked as carefully as a terminal file.
  async applyPythonFiles(files) {
    const workspace = this.app.getWorkspace();
    let applied = 0;
    for (const file of files.slice(0, MAX_SYNC_BATCH)) {
      const path = typeof file?.path === 'string' ? normalizePath(file.path) : '';
      const bytes = file?.bytes instanceof Uint8Array ? file.bytes : null;
      if (!path || path !== file.path || !bytes || isSecretPath(path)) continue;
      if (bytes.length > LIMITS.maxTerminalFileBytes) continue;
      if (path.split('/').some((part) => SKIPPED_DIRECTORIES.has(part))) continue;
      try {
        const current = await workspace.read(path);
        if (current.bytes.length === bytes.length && current.bytes.every((value, index) => value === bytes[index])) continue;
      } catch (error) {
        // It's new to the project.
      }
      try {
        if (await this.app.applyTerminalChange(path, bytes)) applied += 1;
      } catch (error) {
        console.error('CodeBmax could not save a file from Python', error);
        toast(`${path} changed in Python but couldn't be saved to your project.`, 'warning');
      }
    }
    if (applied > 0) await this.app.afterTerminalSync();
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
    // Python in the sandbox has pip and runs Django, Flask and FastAPI apps. A web app always
    // goes there; a plain script runs in the shell when that's the terminal being used.
    const webApp = isPython && (/(^|\/)manage\.py$/.test(file.path) || /\b(Flask|FastAPI)\s*\(|uvicorn\.run\s*\(/.test(file.text ?? ''));
    const useSandbox = this.urls.previewOrigin && (webApp || !this.sessions.node || this.active !== 'node');
    if (isPython && (this.active === 'python' || useSandbox)) {
      await this.show('python');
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
      await session.activeShell.send(`${isPython ? 'python' : 'node'} ${shellQuote(file.path)}\n`);
    } else if (isPython && !byId('terminalError').hidden) {
      await this.show('python');
      await this.runInPython(file);
    }
  }

  async runInPython(file) {
    const session = this.sessions.python;
    if (!session) return;
    const ran = await session.python.runFile(file.path);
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
