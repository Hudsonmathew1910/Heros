// The Python terminal: a line editor in xterm.js connected to Python in the sandbox.
// Python runs on a separate origin (see sandbox.py), in a hidden frame, so code from a
// project can't use this page's Heros session. The two talk only over a private message port.
const PROMPT = '>>> ';
const CONTINUE = '... ';
const MAX_PENDING_INPUT = 64 * 1024;
const SANDBOX_TIMEOUT_MS = 30000;
const PACKAGE_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?([<>=!~]=?[A-Za-z0-9._*-]+)?$/;
// Lines that look like terminal commands instead of Python: python file.py, flask run, and so on.
const PYTHON_FILE = /^\s*python3?\s+(-m\s+\S+|\S+\.py)(\s.*)?$/;
const WEB_TOOL = /^\s*(flask|uvicorn|fastapi)(\s.*)?$/;
const CHANGE_FOLDER = /^\s*cd(\s+(\S+))?\s*$/;

const toTerminalText = (text) => text.replace(/\r?\n/g, '\r\n');
// "DJANGO_SECRET_KEY must be set", "Set the API_KEY environment variable", "KeyError: 'API_KEY'"
const MISSING_SETTING = /\b([A-Z][A-Z0-9_]{2,60})\b[^\n]{0,40}\b(must be set|is not set|is required|is missing|environment variable)/;
const MISSING_KEY = /KeyError: '([A-Z][A-Z0-9_]{2,60})'/;

// Splits a command line into words, keeping quoted words together.
export function splitCommand(line) {
  const words = [];
  const pattern = /"([^"]*)"|'([^']*)'|(\S+)/g;
  for (const match of line.matchAll(pattern)) words.push(match[1] ?? match[2] ?? match[3]);
  return words;
}

function openSandbox(previewOrigin) {
  return new Promise((resolve, reject) => {
    const frame = document.createElement('iframe');
    frame.hidden = true;
    frame.title = 'Python sandbox';
    frame.setAttribute('aria-hidden', 'true');
    frame.setAttribute('allow', 'cross-origin-isolated');
    // The sandbox can run scripts and keep its own origin, but can't navigate this page or open windows.
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
    const timer = window.setTimeout(() => {
      cleanup();
      frame.remove();
      reject(new Error('The Python sandbox did not start.'));
    }, SANDBOX_TIMEOUT_MS);
    const onMessage = (event) => {
      if (event.source !== frame.contentWindow || event.origin !== previewOrigin) return;
      if (event.data?.type !== 'codebmax-sandbox-ready' || !event.ports[0]) return;
      cleanup();
      resolve({ frame, port: event.ports[0], previews: Boolean(event.data.previews) });
    };
    const cleanup = () => {
      window.clearTimeout(timer);
      window.removeEventListener('message', onMessage);
    };
    window.addEventListener('message', onMessage);
    const url = new URL('/__codebmax/bridge/', previewOrigin);
    url.searchParams.set('parent', window.location.origin);
    frame.src = url.href;
    document.body.append(frame);
  });
}

export class PythonSession {
  constructor({ terminal, previewOrigin }) {
    this.terminal = terminal;
    this.previewOrigin = previewOrigin;
    this.frame = null;
    this.port = null;
    this.previews = false;
    this.pending = new Map();
    this.nextId = 1;
    this.line = '';
    this.source = '';
    this.history = [];
    this.historyIndex = 0;
    this.busy = true;
    this.ready = false;
    this.pendingInput = '';
    this.draining = false;
    this.serverPort = null;
    this.dataListener = terminal.onData((data) => this.#handleInput(data));
  }

  async start() {
    if (!this.previewOrigin) throw new Error('The Python sandbox address is not set up on this server.');
    const sandbox = await openSandbox(this.previewOrigin);
    this.frame = sandbox.frame;
    this.port = sandbox.port;
    this.previews = sandbox.previews;
    this.port.onmessage = ({ data }) => this.#handleMessage(data);

    const { version } = await this.#call('init', {});
    this.ready = true;
    this.busy = false;
    this.terminal.writeln(`Python ${version}, running in this browser. Press Ctrl+C to stop a running script.`);
    this.terminal.writeln('Your files stay in this browser. Type pip install <package> to add packages, which downloads them.');
    this.terminal.writeln(this.previews
      ? 'Django, Flask and FastAPI apps run too: python manage.py runserver, flask run, or uvicorn main:app.'
      : "This browser blocked the sandbox's service worker, so Python web apps can't be previewed.");
    this.#prompt();
    this.#drainInput();
  }

  stop() {
    this.dataListener.dispose();
    this.#failAll('Python was restarted.');
    this.port?.close();
    this.frame?.remove();
    if (this.serverPort !== null) this.onServer?.({ state: 'stopped', port: this.serverPort });
    this.serverPort = null;
  }

  mount(files) {
    return this.#call('mount', { files });
  }

  // Runs a line as if it were typed here, after anything still running or waiting.
  submitLine(text) {
    this.#handleInput(`${String(text).replace(/[\r\n]+/g, ' ')}\r`);
  }

  remove(path) {
    return this.#call('remove', { path });
  }

  // Run on a file: a Django project's manage.py starts its server, and anything else runs as
  // a script, so a Flask or FastAPI app that starts its own server shows in the preview.
  async runFile(path) {
    if (!this.ready || this.busy) return false;
    const argv = /(^|\/)manage\.py$/.test(path) ? [path, 'runserver'] : [path];
    this.terminal.write(`\x1b[2K\r\x1b[90m$ python ${argv.join(' ')}\x1b[0m\r\n`);
    await this.#runCommand(argv, '/project');
    return true;
  }

  async #runCommand(argv, cwd = null) {
    this.busy = true;
    try {
      // The project's environment variables from Settings, as a shell would pass them.
      const env = (await this.getEnv?.().catch(() => null)) ?? {};
      await this.#call('command', { argv, cwd, env });
    } catch (error) {
      this.terminal.writeln(`\x1b[31m${error.message}\x1b[0m`);
    } finally {
      this.busy = false;
      this.source = '';
      this.line = '';
      this.#prompt();
      this.#drainInput();
    }
  }

  #call(type, payload) {
    return new Promise((resolve, reject) => {
      if (!this.port) {
        reject(new Error('Python is not running.'));
        return;
      }
      const id = this.nextId;
      this.nextId += 1;
      this.pending.set(id, { resolve, reject });
      this.port.postMessage({ ...payload, type, id });
    });
  }

  // Projects often refuse to start without settings that live in their .env file, which
  // CodeBmax never copies because it holds secrets. Say once where to add them instead.
  #explainMissingSetting(text) {
    const named = MISSING_SETTING.exec(text) ?? MISSING_KEY.exec(text);
    if (!named) return;
    const name = named[1];
    this.explained ??= new Set();
    if (this.explained.has(name)) return;
    this.explained.add(name);
    const debug = /DEBUG/.test(text) ? ' Turning on the project\'s debug setting, such as DJANGO_DEBUG=True, is often enough while you try it here.' : '';
    this.terminal.writeln(`\x1b[33mCodeBmax: this project needs ${name}. Its .env file isn't copied, to keep secrets safe. `
      + `Add it in Settings > Environment variables, then run the command again.${debug}\x1b[0m`);
  }

  #failAll(message) {
    this.pending.forEach(({ reject }) => reject(new Error(message)));
    this.pending.clear();
  }

  // Everything from the sandbox is treated as untrusted: it's shown as text, or checked first.
  #handleMessage(data) {
    if (!data || typeof data !== 'object') return;
    if (data.type === 'output') {
      const text = toTerminalText(String(data.text ?? ''));
      this.terminal.write(data.stream === 'notice' ? `\x1b[90m${text}\x1b[0m` : text);
      this.#explainMissingSetting(String(data.text ?? ''));
      return;
    }
    if (data.type === 'server') {
      const port = Number(data.port);
      if (data.state === 'started' && Number.isInteger(port) && port > 0 && port < 65536) {
        this.serverPort = port;
        this.onServer?.({ state: 'started', port, origin: this.previewOrigin });
      } else if (data.state === 'stopped') {
        const stopped = this.serverPort;
        this.serverPort = null;
        if (stopped !== null) this.onServer?.({ state: 'stopped', port: stopped });
      }
      return;
    }
    if (data.type === 'files') {
      if (Array.isArray(data.files)) this.onFilesChanged?.(data.files);
      return;
    }
    if (data.type !== 'reply') return;
    const entry = this.pending.get(data.id);
    if (!entry) return;
    this.pending.delete(data.id);
    if (data.error) entry.reject(new Error(data.error));
    else entry.resolve(data.result);
  }

  #prompt() {
    this.terminal.write(this.source ? CONTINUE : PROMPT);
  }

  async #submit() {
    const line = this.line;
    this.terminal.write('\r\n');
    this.line = '';
    this.source = this.source ? `${this.source}\n${line}` : line;
    if (line.trim()) {
      this.history.push(line);
      if (this.history.length > 200) this.history.shift();
    }
    this.historyIndex = this.history.length;

    if (!this.source.trim()) {
      this.source = '';
      this.#prompt();
      return;
    }
    const command = this.source.includes('\n') ? '' : this.source;
    if (PYTHON_FILE.test(command) || WEB_TOOL.test(command)) {
      const words = splitCommand(command);
      const argv = /^python3?$/.test(words[0]) ? words.slice(1) : words;
      await this.#runCommand(argv);
      return;
    }
    const folder = CHANGE_FOLDER.exec(command);
    if (folder) {
      this.source = '';
      await this.#runLine(`import os; os.chdir(${JSON.stringify(folder[2] ?? '/project')}); print(os.getcwd())`);
      return;
    }
    this.busy = true;
    try {
      const pip = /^\s*%?pip3?\s+install\s+(.+?)\s*$/.exec(command);
      if (pip) {
        await this.#pip(splitCommand(pip[1]));
        this.source = '';
        this.busy = false;
        this.#prompt();
        return;
      }
      const { state } = await this.#call('line', { source: this.source });
      if (state !== 'more') this.source = '';
    } catch (error) {
      this.terminal.writeln(`\x1b[31m${error.message}\x1b[0m`);
      this.source = '';
    } finally {
      this.busy = false;
    }
    this.#prompt();
  }

  async #runLine(source) {
    this.busy = true;
    try {
      await this.#call('line', { source });
    } catch (error) {
      this.terminal.writeln(`\x1b[31m${error.message}\x1b[0m`);
    } finally {
      this.busy = false;
    }
    this.#prompt();
  }

  // pip install name ..., or pip install -r requirements.txt.
  async #pip(words) {
    const requirements = words[0] === '-r' ? words[1] : null;
    if (requirements !== null) {
      if (!requirements || words.length > 2 || !/^[\w./-]+$/.test(requirements)) {
        throw new Error('Use pip install -r requirements.txt');
      }
      this.onPackageInstall?.([`the packages in ${requirements}`]);
      this.#pipSummary(await this.#call('pip', { requirements }));
      return;
    }
    if (!words.length || !words.every((name) => PACKAGE_NAME.test(name))) {
      throw new Error('Those package names are not valid.');
    }
    this.onPackageInstall?.(words);
    this.#pipSummary(await this.#call('pip', { names: words }));
  }

  #pipSummary({ installed = [], skipped = [], unavailable = [], failed = [] }) {
    const list = (names) => names.join(', ');
    if (skipped.length) {
      this.terminal.writeln(`\x1b[90mSkipped ${list(skipped)}: they need a real server and aren't needed to run here.\x1b[0m`);
    }
    if (installed.length) this.terminal.writeln(`\x1b[32mInstalled ${list(installed)}.\x1b[0m`);
    if (unavailable.length) {
      this.terminal.writeln(`\x1b[33mNot available in the browser: ${list(unavailable)}. They have no version that runs here, `
        + 'so code that imports them will fail. Run the project in Codespaces or on your computer to use them.\x1b[0m');
    }
    if (failed.length) this.terminal.writeln(`\x1b[31mCouldn't install ${list(failed)}. See the messages above.\x1b[0m`);
    if (!installed.length && !unavailable.length && !failed.length) this.terminal.writeln('Nothing was installed.');
  }

  async #stopServer() {
    try {
      await this.#call('stop-server', {});
    } catch (error) {
      // Python has gone, so the server has too.
    }
    const stopped = this.serverPort;
    this.serverPort = null;
    if (stopped !== null) this.onServer?.({ state: 'stopped', port: stopped });
  }

  #replaceLine(text) {
    this.terminal.write(`\x1b[2K\r${this.source ? CONTINUE : PROMPT}${text}`);
    this.line = text;
  }

  #handleInput(data) {
    if (data === '\x03') {
      this.pendingInput = '';
      if (this.busy) {
        this.#call('interrupt', {}).then(({ restarted }) => {
          if (restarted) this.terminal.writeln('\r\n\x1b[90mPython was stopped and started again.\x1b[0m');
        }, () => {});
      } else if (this.serverPort !== null && !this.line && !this.source) {
        // As with runserver: Ctrl+C stops the server.
        this.terminal.write('^C\r\n');
        this.#stopServer().then(() => {
          this.terminal.writeln('\x1b[90mThe server stopped.\x1b[0m');
          this.#prompt();
        });
      } else {
        this.terminal.write('^C\r\n');
        this.line = '';
        this.source = '';
        this.#prompt();
      }
      return;
    }
    // Keys pressed while Python is busy wait their turn, so fast typing isn't lost.
    if (this.pendingInput.length < MAX_PENDING_INPUT) this.pendingInput += data;
    if (!this.busy) this.#drainInput();
  }

  async #drainInput() {
    if (this.draining) return;
    this.draining = true;
    try {
      while (this.pendingInput && !this.busy) {
        const data = this.pendingInput;
        this.pendingInput = '';
        await this.#processInput(data);
      }
    } finally {
      this.draining = false;
    }
  }

  async #processInput(data) {
    if (data === '\x1b[A' || data === '\x1b[B') {
      const step = data === '\x1b[A' ? -1 : 1;
      const next = this.historyIndex + step;
      if (next < 0 || next > this.history.length) return;
      this.historyIndex = next;
      this.#replaceLine(this.history[next] ?? '');
      return;
    }
    if (data === '\x0c') {
      this.terminal.clear();
      return;
    }
    if (data.startsWith('\x1b')) return;

    // Pasted text can hold many lines, so they're submitted one at a time.
    const parts = data.replace(/\r\n|\n/g, '\r').split('\r');
    for (let index = 0; index < parts.length; index += 1) {
      for (const character of parts[index]) {
        if (character === '\x7f') {
          if (this.line) {
            this.line = this.line.slice(0, -1);
            this.terminal.write('\b \b');
          }
        } else if (character >= ' ') {
          this.line += character;
          this.terminal.write(character);
        }
      }
      if (index < parts.length - 1) await this.#submit();
    }
  }
}
