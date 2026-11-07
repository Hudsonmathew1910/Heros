// Runs Python in a worker so a long-running script can't freeze the page.
const PYTHON_SETUP = `
import codeop, os, sys, traceback

_namespace = {"__name__": "__main__"}

def _report():
    kind, error, trace = sys.exc_info()
    if isinstance(error, SystemExit):
        return
    traceback.print_exception(kind, error, trace.tb_next if trace else None)

def _run_line(source):
    try:
        code = codeop.compile_command(source, "<stdin>", "single")
    except (SyntaxError, OverflowError, ValueError):
        traceback.print_exc(limit=0)
        return "done"
    if code is None:
        return "more"
    try:
        exec(code, _namespace)
    except BaseException:
        _report()
    return "done"

def _run_file(source, path):
    scope = {"__name__": "__main__", "__file__": path}
    try:
        exec(compile(source, path, "exec"), scope)
    except BaseException:
        _report()

def _enter_project():
    os.makedirs("/project", exist_ok=True)
    os.chdir("/project")
    if "/project" not in sys.path:
        sys.path.insert(0, "/project")

_enter_project()
`;

let pyodide = null;
const decoder = new TextDecoder();

function outputWriter(stream) {
  return {
    write(bytes) {
      self.postMessage({ type: 'output', stream, text: decoder.decode(bytes, { stream: true }) });
      return bytes.length;
    },
  };
}

function writeProjectFile(path, bytes) {
  const fullPath = `/project/${path}`;
  pyodide.FS.mkdirTree(fullPath.slice(0, fullPath.lastIndexOf('/')));
  pyodide.FS.writeFile(fullPath, bytes);
}

const handlers = {
  async init({ pyodideUrl, indexUrl, interruptBuffer }) {
    const { loadPyodide } = await import(pyodideUrl);
    pyodide = await loadPyodide({ indexURL: indexUrl });
    pyodide.setStdout(outputWriter('stdout'));
    pyodide.setStderr(outputWriter('stderr'));
    pyodide.setInterruptBuffer(interruptBuffer);
    pyodide.runPython(PYTHON_SETUP);
    return { version: pyodide.runPython('sys.version.split()[0]') };
  },
  line({ source }) {
    const run = pyodide.globals.get('_run_line');
    try {
      return { state: run(source) };
    } finally {
      run.destroy();
    }
  },
  file({ source, path }) {
    const run = pyodide.globals.get('_run_file');
    try {
      run(source, path);
    } finally {
      run.destroy();
    }
    return {};
  },
  mount({ files }) {
    files.forEach(({ path, bytes }) => writeProjectFile(path, bytes));
    return {};
  },
  remove({ path }) {
    const fullPath = `/project/${path}`;
    try {
      const { mode } = pyodide.FS.stat(fullPath);
      if (pyodide.FS.isDir(mode)) {
        pyodide.runPython(`import shutil; shutil.rmtree(${JSON.stringify(fullPath)}, ignore_errors=True)`);
      } else {
        pyodide.FS.unlink(fullPath);
      }
    } catch (error) {
      // It was never copied here, so there's nothing to remove.
    }
    return {};
  },
};

self.onmessage = async ({ data }) => {
  try {
    const result = await handlers[data.type](data);
    self.postMessage({ type: 'reply', id: data.id, result });
  } catch (error) {
    self.postMessage({ type: 'reply', id: data.id, error: String(error?.message ?? error) });
  }
};
