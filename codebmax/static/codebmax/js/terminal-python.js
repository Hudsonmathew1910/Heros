// The Python terminal: a line editor in xterm.js connected to the Pyodide worker.
const PROMPT = '>>> ';
const CONTINUE = '... ';
const INTERRUPT_SIGNAL = 2; // SIGINT, which Pyodide raises as KeyboardInterrupt.
const MAX_PENDING_INPUT = 64 * 1024;

const toTerminalText = (text) => text.replace(/\r?\n/g, '\r\n');

export class PythonSession {
  constructor({ terminal, workerUrl, pyodideUrl }) {
    this.terminal = terminal;
    this.workerUrl = new URL(workerUrl, window.location.href).href;
    this.pyodideUrl = new URL(pyodideUrl, window.location.href).href;
    this.worker = null;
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
    this.interruptBuffer = new Uint8Array(new SharedArrayBuffer(1));
    this.dataListener = terminal.onData((data) => this.#handleInput(data));
  }

  async start() {
    // A worker started from a blob: URL inherits this page's isolation headers.
    const blob = new Blob([`import ${JSON.stringify(this.workerUrl)};`], { type: 'text/javascript' });
    const blobUrl = URL.createObjectURL(blob);
    this.worker = new Worker(blobUrl, { type: 'module' });
    URL.revokeObjectURL(blobUrl);
    this.worker.onmessage = ({ data }) => this.#handleMessage(data);
    this.worker.onerror = (event) => this.#failAll(event.message || 'The Python worker stopped.');

    const { version } = await this.#call('init', {
      pyodideUrl: this.pyodideUrl,
      indexUrl: new URL('.', this.pyodideUrl).href,
      interruptBuffer: this.interruptBuffer,
    });
    this.ready = true;
    this.busy = false;
    this.terminal.writeln(`Python ${version}, running in this browser. Press Ctrl+C to stop a running script.`);
    this.terminal.writeln('The standard library is available. pip, network access and input() are not.');
    this.#prompt();
    this.#drainInput();
  }

  stop() {
    this.worker?.terminate();
    this.dataListener.dispose();
    this.#failAll('Python was restarted.');
  }

  mount(files) {
    return this.#call('mount', { files });
  }

  remove(path) {
    return this.#call('remove', { path });
  }

  async runFile(path, source) {
    if (!this.ready || this.busy) return false;
    this.busy = true;
    this.terminal.write(`\x1b[2K\r\x1b[90m$ python ${path}\x1b[0m\r\n`);
    try {
      this.interruptBuffer[0] = 0;
      await this.#call('file', { path, source });
    } finally {
      this.busy = false;
      this.source = '';
      this.line = '';
      this.#prompt();
      this.#drainInput();
    }
    return true;
  }

  #call(type, payload) {
    return new Promise((resolve, reject) => {
      const id = this.nextId;
      this.nextId += 1;
      this.pending.set(id, { resolve, reject });
      this.worker.postMessage({ ...payload, type, id });
    });
  }

  #failAll(message) {
    this.pending.forEach(({ reject }) => reject(new Error(message)));
    this.pending.clear();
  }

  #handleMessage(data) {
    if (data.type === 'output') {
      this.terminal.write(toTerminalText(data.text));
      return;
    }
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
    this.busy = true;
    this.interruptBuffer[0] = 0;
    try {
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

  #replaceLine(text) {
    this.terminal.write(`\x1b[2K\r${this.source ? CONTINUE : PROMPT}${text}`);
    this.line = text;
  }

  #handleInput(data) {
    if (data === '\x03') {
      this.pendingInput = '';
      if (this.busy) {
        this.interruptBuffer[0] = INTERRUPT_SIGNAL;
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
