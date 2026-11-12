// The "Your computer" terminal: commands run on the user's own computer, through the
// CodeBmax Connect helper they started there (codebmax/connect_agent.mjs). It only ever
// talks to 127.0.0.1, with the helper's random code, and the code is kept for this tab only.
const PAIRING_KEY = 'codebmax.connect';
const CODE = /^(\d{4,5})\.([A-Za-z0-9_-]{43})$/;
const MAX_LINE = 8 * 1024;

const toTerminalText = (text) => text.replace(/\r?\n/g, '\r\n');

// Accepts the code the helper prints, or the whole link it prints.
export function parsePairing(text) {
  const raw = String(text ?? '').trim();
  const fromLink = /#connect=([^&\s]+)/.exec(raw);
  const match = CODE.exec(fromLink ? fromLink[1] : raw);
  if (!match) return null;
  const port = Number(match[1]);
  return port >= 1024 && port <= 65535 ? { port, token: match[2] } : null;
}

export function readPairing() {
  try {
    return parsePairing(sessionStorage.getItem(PAIRING_KEY));
  } catch (error) {
    return null;
  }
}

export function savePairing({ port, token }) {
  try {
    sessionStorage.setItem(PAIRING_KEY, `${port}.${token}`);
  } catch (error) {
    // Private browsing can refuse storage. The connection still works until a reload.
  }
}

export function clearPairing() {
  try {
    sessionStorage.removeItem(PAIRING_KEY);
  } catch (error) {
    // Nothing was stored.
  }
}

// The helper's link opens /codebmax/#connect=<port>.<code>. The code is taken out of the
// address straight away, so it isn't left in the history or shared by copying the link.
export function takePairingFromAddress() {
  if (!window.location.hash.startsWith('#connect=')) return null;
  const pairing = parsePairing(window.location.hash);
  window.history.replaceState(null, document.title, window.location.pathname + window.location.search);
  if (pairing) savePairing(pairing);
  return pairing;
}

export class LocalSession {
  constructor({ terminal, port, token }) {
    this.terminal = terminal;
    this.port = port;
    this.token = token;
    this.id = null;
    this.folder = '';
    this.cwd = '';
    this.running = false;
    this.closed = false;
    this.line = '';
    this.inputLine = '';
    this.history = [];
    this.historyIndex = 0;
    this.queue = [];
    this.reader = null;
    this.dataListener = terminal.onData((data) => this.#handleInput(data));
  }

  async #request(method, path, body) {
    const response = await fetch(`http://127.0.0.1:${this.port}${path}`, {
      method,
      headers: { authorization: `Bearer ${this.token}`, ...(body ? { 'content-type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'omit',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
    });
    if (!response.ok) {
      const error = new Error(response.status === 401 ? 'The code was wrong. Copy it again from the helper window.' : `The helper answered ${response.status}.`);
      error.status = response.status;
      throw error;
    }
    return response;
  }

  async start(env) {
    const info = await (await this.#request('GET', '/info')).json();
    this.folder = String(info.folder ?? '');
    const session = await (await this.#request('POST', '/sessions', { env })).json();
    this.id = session.id;
    this.cwd = String(session.cwd ?? '');
    this.#readEvents();
    this.terminal.writeln(`\x1b[32mConnected to your computer\x1b[0m: ${this.cwd} (Node ${info.node}, ${info.platform})`);
    this.terminal.writeln('\x1b[90mCommands run on your computer with your permissions. Type exit to disconnect.\x1b[0m');
    this.#prompt();
  }

  stop() {
    this.closed = true;
    this.dataListener.dispose();
    this.reader?.cancel().catch(() => {});
    if (this.id) this.#request('DELETE', `/sessions/${this.id}`).catch(() => {});
  }

  // Runs a command typed somewhere else, such as by Run or the Project button.
  runCommand(command) {
    if (this.running) return false;
    this.terminal.write(`${command}\r\n`);
    this.#run(command);
    return true;
  }

  async #readEvents() {
    let pending = '';
    const decoder = new TextDecoder();
    try {
      const response = await this.#request('GET', `/sessions/${this.id}/events`);
      this.reader = response.body.getReader();
      for (;;) {
        const { value, done } = await this.reader.read();
        if (done) break;
        pending += decoder.decode(value, { stream: true });
        const lines = pending.split('\n');
        pending = lines.pop();
        lines.filter(Boolean).forEach((line) => this.#event(JSON.parse(line)));
      }
    } catch (error) {
      // Handled below: the helper stopped or the connection dropped.
    }
    if (!this.closed) {
      this.terminal.writeln('\r\n\x1b[31mDisconnected from your computer. Start the helper again, then click Restart.\x1b[0m');
      this.running = false;
      this.onDisconnect?.();
    }
  }

  #event(event) {
    if (event.t === 'out') {
      this.terminal.write(toTerminalText(String(event.d ?? '')));
    } else if (event.t === 'exit') {
      this.running = false;
      this.cwd = String(event.cwd ?? this.cwd);
      if (event.code) this.terminal.writeln(`\x1b[90m(exit code ${Number(event.code)})\x1b[0m`);
      const next = this.queue.shift();
      if (next !== undefined) {
        this.terminal.write(`${this.#promptText()}${next}\r\n`);
        this.#run(next);
      } else {
        this.#prompt();
      }
    }
  }

  #promptText() {
    const parts = this.cwd.split(/[\\/]/).filter(Boolean);
    return `\x1b[36m${parts.at(-1) ?? this.cwd}\x1b[0m \x1b[90m❯\x1b[0m `;
  }

  #prompt() {
    this.line = '';
    this.terminal.write(this.#promptText());
  }

  async #run(command) {
    const trimmed = command.trim();
    if (!trimmed) {
      this.#prompt();
      return;
    }
    this.history.push(command);
    if (this.history.length > 200) this.history.shift();
    this.historyIndex = this.history.length;
    if (/^(clear|cls)$/i.test(trimmed)) {
      this.terminal.clear();
      this.#prompt();
      return;
    }
    if (/^exit$/i.test(trimmed)) {
      this.onExit?.();
      return;
    }
    this.running = true;
    try {
      await this.#request('POST', `/sessions/${this.id}/run`, { command: trimmed });
    } catch (error) {
      this.running = false;
      this.terminal.writeln(`\x1b[31m${error.status === 409 ? 'A command is still running. Press Ctrl+C to stop it.' : error.message}\x1b[0m`);
      this.#prompt();
    }
  }

  #handleInput(data) {
    if (this.closed) return;
    if (data === '\x03') {
      this.queue = [];
      if (this.running) {
        this.terminal.write('^C\r\n');
        this.#request('POST', `/sessions/${this.id}/stop`).catch(() => {});
      } else {
        this.terminal.write('^C\r\n');
        this.#prompt();
      }
      return;
    }
    if (data === '\x1b[A' || data === '\x1b[B') {
      if (this.running) return;
      const next = this.historyIndex + (data === '\x1b[A' ? -1 : 1);
      if (next < 0 || next > this.history.length) return;
      this.historyIndex = next;
      this.line = this.history[next] ?? '';
      this.terminal.write(`\x1b[2K\r${this.#promptText()}${this.line}`);
      return;
    }
    if (data.startsWith('\x1b')) return;
    // Pasted text can hold several lines: the first runs, the rest wait their turn.
    const parts = data.replace(/\r\n|\n/g, '\r').split('\r');
    parts.forEach((part, index) => {
      for (const character of part) this.#type(character);
      if (index < parts.length - 1) this.#enter();
    });
  }

  #type(character) {
    const key = this.running ? 'inputLine' : 'line';
    if (character === '\x7f') {
      if (this[key]) {
        this[key] = this[key].slice(0, -1);
        this.terminal.write('\b \b');
      }
    } else if (character >= ' ' && this[key].length < MAX_LINE) {
      this[key] += character;
      this.terminal.write(character);
    }
  }

  #enter() {
    this.terminal.write('\r\n');
    if (this.running) {
      // A running program asking a question gets the answer on its input.
      const data = `${this.inputLine}\n`;
      this.inputLine = '';
      this.#request('POST', `/sessions/${this.id}/input`, { data }).catch(() => {});
      return;
    }
    const command = this.line;
    this.line = '';
    if (this.running || this.queue.length) this.queue.push(command);
    else this.#run(command);
  }
}
