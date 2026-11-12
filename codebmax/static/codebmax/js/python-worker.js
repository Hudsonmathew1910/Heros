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

// Python web apps. Browsers can't open a listening port, so the commands that would start a
// server (runserver, app.run, flask run, uvicorn) instead hand the app to CodeBmax, and the
// preview's requests are passed to it as WSGI or ASGI calls.
const PYTHON_WEB = String.raw`
import asyncio, importlib, io, json, runpy, shlex, types
from urllib.parse import unquote

# One thread and no other requests in flight, so Django's guard against async code
# touching the database isn't needed here.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

_web = {"app": None, "kind": None, "port": 8000, "argv": None, "lifespan": None, "state": {}}
_seen = {}
_SKIP_DIRS = {"__pycache__", ".git", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache"}

def _serve(app, kind, port):
    import codebmax_host
    _web.update(app=app, kind=kind, port=int(port or 8000), lifespan=None, state={})
    codebmax_host.server_started(_web["port"], json.dumps(_web["argv"] or []))

def _stop_server():
    _web.update(app=None, kind=None, lifespan=None, state={})

def _import_app(target):
    module_name, _, attribute = target.partition(":")
    module = importlib.import_module(module_name)
    app = getattr(module, attribute or "app")
    return app() if attribute.endswith("()") else app

def _find_app(path):
    scope = runpy.run_path(path, run_name="codebmax_app")
    for name in ("app", "application", "api"):
        if name in scope:
            return scope[name]
    raise RuntimeError("No app found in " + path + ". Name it app.")

_baseline = set()
_db_notices = set()

def _mark_baseline():
    _baseline.clear()
    _baseline.update(sys.modules)

def _fresh_process():
    """Each python command starts like a new process, as on a computer: the project's code and
    pure-Python packages load again, so edits take effect and one failed command can't break
    the next. Compiled packages such as numpy stay loaded, because they can't load twice."""
    compiled = {
        name.split(".")[0] for name, module in list(sys.modules.items())
        if str(getattr(module, "__file__", "") or "").endswith(".so")
    }
    for name in list(sys.modules):
        if name in _baseline or name.split(".")[0] in compiled:
            continue
        del sys.modules[name]
    importlib.invalidate_caches()

# A browser can't reach a database server, and drivers like psycopg can't run there.
# So a Django project set up for PostgreSQL, MySQL or Oracle gets a SQLite database instead,
# kept in the browser. Nothing in the project changes.
def _browser_databases(configure):
    def configure_settings(self, databases):
        databases = configure(self, databases)
        for alias, conf in databases.items():
            engine = str(conf.get("ENGINE", ""))
            if engine.startswith("django.db.backends.") and not engine.endswith("sqlite3"):
                conf.update(ENGINE="django.db.backends.sqlite3", NAME="/project/db.codebmax-%s.sqlite3" % alias,
                            OPTIONS={}, HOST="", PORT="", USER="", PASSWORD="")
                if alias not in _db_notices:
                    _db_notices.add(alias)
                    print("\x1b[90mCodeBmax: the %r database uses %s, which a browser can't reach. A SQLite database "
                          "kept in this browser is used instead (db.codebmax-%s.sqlite3). Run python manage.py migrate "
                          "to create its tables.\x1b[0m" % (alias, engine.rsplit(".", 1)[-1], alias), file=sys.stderr)
        return databases
    configure_settings._codebmax = True
    return configure_settings

def _install_server_hooks():
    try:
        import django.db.utils as _db_utils
        handler = _db_utils.ConnectionHandler
        if not getattr(handler.configure_settings, "_codebmax", False):
            handler.configure_settings = _browser_databases(handler.configure_settings)
    except ImportError:
        pass
    try:
        import werkzeug.serving as _serving
        if not getattr(_serving.run_simple, "_codebmax", False):
            def run_simple(hostname, port, application, *args, **kwargs):
                print(" * Running on http://localhost:%s (in the CodeBmax Preview panel)" % port)
                _serve(application, "wsgi", port)
            run_simple._codebmax = True
            _serving.run_simple = run_simple
    except ImportError:
        pass
    try:
        import django.core.management.commands.runserver as _runserver
        if not getattr(_runserver.run, "_codebmax", False):
            def run(addr, port, wsgi_handler, *args, on_bind=None, **kwargs):
                if on_bind:
                    on_bind(port)
                _serve(wsgi_handler, "wsgi", port)
            run._codebmax = True
            _runserver.run = run
    except ImportError:
        pass
    try:
        import uvicorn
    except ImportError:
        uvicorn = types.ModuleType("uvicorn")
        sys.modules["uvicorn"] = uvicorn
    if not getattr(getattr(uvicorn, "run", None), "_codebmax", False):
        def run(app, *args, host="127.0.0.1", port=8000, **kwargs):
            if isinstance(app, str):
                app = _import_app(app)
            print("INFO:     Uvicorn running on http://localhost:%s (in the CodeBmax Preview panel)" % port)
            _serve(app, "asgi", port)
        run._codebmax = True
        uvicorn.run = run

def _option(argv, names, default):
    for index, value in enumerate(argv):
        for name in names:
            if value == name and index + 1 < len(argv):
                return argv[index + 1]
            if value.startswith(name + "="):
                return value.split("=", 1)[1]
    return default

def _positional(argv):
    skip = False
    for value in argv:
        if skip:
            skip = False
            continue
        if value in ("--port", "--host", "-p", "--app"):
            skip = True
            continue
        if not value.startswith("-"):
            return value
    return None

def _run_command(argv_json, cwd, env_json="{}"):
    argv = json.loads(argv_json)
    if cwd:
        os.chdir(cwd)
    # The project's environment variables, from CodeBmax's Settings, as a shell would pass them.
    os.environ.update({str(k): str(v) for k, v in json.loads(env_json).items()})
    _fresh_process()
    _install_server_hooks()
    _web["argv"] = list(argv)
    tool = argv[0]
    old_argv = sys.argv
    try:
        if tool == "flask":
            from flask.cli import main as flask_main
            sys.argv = argv
            flask_main()
        elif tool == "uvicorn":
            target = _positional(argv[1:])
            if not target:
                raise SystemExit("Usage: uvicorn module:app")
            port = _option(argv, ["--port"], 8000)
            print("INFO:     Uvicorn running on http://localhost:%s (in the CodeBmax Preview panel)" % port)
            _serve(_import_app(target), "asgi", port)
        elif tool == "fastapi":
            path = _positional(argv[2:]) or "main.py"
            port = _option(argv, ["--port"], 8000)
            app = _find_app(path)
            print("INFO:     Serving at http://localhost:%s (in the CodeBmax Preview panel)" % port)
            _serve(app, "asgi", port)
        elif tool == "-m":
            sys.argv = argv[1:]
            runpy.run_module(argv[1], run_name="__main__", alter_sys=True)
        else:
            path = os.path.abspath(tool)
            folder = os.path.dirname(path)
            os.chdir(folder)
            if folder not in sys.path:
                sys.path.insert(0, folder)
            if os.path.basename(path) == "manage.py" and "runserver" in argv and "--noreload" not in argv:
                argv.append("--noreload")
            sys.argv = argv
            runpy.run_path(path, run_name="__main__")
    except SystemExit as stop:
        if stop.code not in (None, 0):
            print(stop.code if isinstance(stop.code, str) else "Exited with code %s" % stop.code, file=sys.stderr)
    except BaseException:
        _report()
    finally:
        sys.argv = old_argv

def _wsgi_call(method, path, query, headers, body):
    port = _web["port"]
    environ = {
        "REQUEST_METHOD": method, "SCRIPT_NAME": "",
        "PATH_INFO": unquote(path).encode("utf-8").decode("latin-1"),
        "QUERY_STRING": query, "SERVER_NAME": "localhost", "SERVER_PORT": str(port),
        "SERVER_PROTOCOL": "HTTP/1.1", "REMOTE_ADDR": "127.0.0.1",
        "HTTP_HOST": "localhost:%s" % port,
        "wsgi.version": (1, 0), "wsgi.url_scheme": "http", "wsgi.input": io.BytesIO(body),
        "wsgi.errors": sys.stderr, "wsgi.multithread": False, "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    for name, value in headers:
        if name == "content-type":
            environ["CONTENT_TYPE"] = value
        elif name == "content-length":
            continue
        else:
            key = "HTTP_" + name.upper().replace("-", "_")
            environ[key] = environ[key] + "," + value if key in environ else value
    environ["CONTENT_LENGTH"] = str(len(body))
    captured = {}
    chunks = []
    def start_response(status, response_headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = response_headers
        return chunks.append
    result = _web["app"](environ, start_response)
    try:
        for chunk in result:
            chunks.append(chunk)
    finally:
        close = getattr(result, "close", None)
        if close:
            close()
    code, _, reason = captured.get("status", "500 Internal Server Error").partition(" ")
    return int(code), reason, [(str(k), str(v)) for k, v in captured.get("headers", [])], b"".join(chunks)

async def _asgi_lifespan(app):
    if _web["lifespan"] is not None:
        await _web["lifespan"]
        return
    ready = asyncio.get_event_loop().create_future()
    _web["lifespan"] = ready
    queue = asyncio.Queue()
    await queue.put({"type": "lifespan.startup"})
    async def receive():
        return await queue.get()
    async def send(message):
        if message["type"] == "lifespan.startup.failed":
            print("The app failed to start: %s" % message.get("message", ""), file=sys.stderr)
        if message["type"].startswith("lifespan.startup") and not ready.done():
            ready.set_result(None)
    async def runner():
        try:
            await app({"type": "lifespan", "asgi": {"version": "3.0"}, "state": _web["state"]}, receive, send)
        except BaseException:
            pass  # The app doesn't use lifespan events.
        finally:
            if not ready.done():
                ready.set_result(None)
    asyncio.ensure_future(runner())
    await ready

async def _asgi_call(method, path, query, headers, body):
    app = _web["app"]
    port = _web["port"]
    await _asgi_lifespan(app)
    raw_headers = [(b"host", ("localhost:%s" % port).encode())]
    raw_headers += [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers]
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": unquote(path), "raw_path": path.encode(),
        "query_string": query.encode("latin-1"), "root_path": "", "headers": raw_headers,
        "server": ("localhost", port), "client": ("127.0.0.1", 50000), "state": dict(_web["state"]),
    }
    finished = asyncio.Event()
    sent_body = False
    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        await finished.wait()
        return {"type": "http.disconnect"}
    response = {"status": 500, "headers": [], "chunks": []}
    async def send(message):
        if message["type"] == "http.response.start":
            response["status"] = message["status"]
            response["headers"] = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in message.get("headers", [])]
        elif message["type"] == "http.response.body":
            response["chunks"].append(message.get("body", b""))
            if not message.get("more_body"):
                finished.set()
    try:
        await app(scope, receive, send)
    finally:
        finished.set()
    return response["status"], "", response["headers"], b"".join(response["chunks"])

async def _web_handle(method, path, query, headers_json, body):
    from pyodide.ffi import to_js
    import js
    headers = [(str(k).lower(), str(v)) for k, v in json.loads(headers_json)]
    # JavaScript's null arrives as a JsNull object, not None.
    data = body.to_bytes() if hasattr(body, "to_bytes") else b""
    if _web["app"] is None:
        status, reason, out_headers, out_body = 503, "", [("content-type", "text/plain")], b"No Python server is running."
    else:
        try:
            if _web["kind"] == "asgi":
                status, reason, out_headers, out_body = await _asgi_call(method, path, query, headers, data)
            else:
                status, reason, out_headers, out_body = _wsgi_call(method, path, query, headers, data)
        except BaseException:
            _report()
            status, reason, out_headers, out_body = 500, "", [("content-type", "text/plain")], b"The app raised an error. See the CodeBmax terminal."
    return to_js({
        "status": status, "statusText": reason,
        "headers": [[k, v] for k, v in out_headers],
        "body": out_body,
    }, dict_converter=js.Object.fromEntries)

def _mark_seen(paths_json):
    for path in json.loads(paths_json):
        full = os.path.join("/project", path)
        try:
            info = os.stat(full)
            _seen[path] = (info.st_mtime_ns, info.st_size)
        except OSError:
            _seen.pop(path, None)

def _changed_files(limit=200):
    changed = []
    for root, dirs, files in os.walk("/project"):
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS]
        for name in files:
            full = os.path.join(root, name)
            path = full[len("/project/"):]
            try:
                info = os.stat(full)
            except OSError:
                continue
            stamp = (info.st_mtime_ns, info.st_size)
            if _seen.get(path) != stamp:
                _seen[path] = stamp
                changed.append(path)
                if len(changed) >= limit:
                    return json.dumps(changed)
    return json.dumps(changed)

# Some packages are published only as source code, with no wheel micropip can install.
# Most of those are plain Python, which needs no building: their package folders can be
# copied in as they are. Packages with C, Cython or Rust code still can't run here.
_NATIVE_SOURCE = (".c", ".cc", ".cpp", ".cxx", ".pyx", ".pxd", ".rs", ".f", ".f90", ".go")
_NOT_PACKAGES = {"test", "tests", "testing", "docs", "doc", "examples", "example", "benchmarks", "scripts", "build"}

async def _install_from_source(requirement):
    import io, re, site, tarfile, zipfile
    from pyodide.http import pyfetch
    match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(?:==\s*([A-Za-z0-9._+!-]+))?\s*$", requirement)
    if not match:
        return "unsupported"
    name, version = match.group(1), match.group(2)
    response = await pyfetch("https://pypi.org/pypi/%s/%s/json" % (name, version) if version else "https://pypi.org/pypi/%s/json" % name)
    if not response.ok:
        return "unsupported"
    data = await response.json()
    sources = [item for item in data.get("urls", []) if item.get("packagetype") == "sdist"]
    if not sources:
        return "unsupported"
    archive = await (await pyfetch(sources[0]["url"])).bytes()
    if sources[0]["filename"].endswith(".zip"):
        bundle = zipfile.ZipFile(io.BytesIO(archive))
        members = [(info.filename, (lambda info=info: bundle.read(info))) for info in bundle.infolist() if not info.is_dir()]
    else:
        bundle = tarfile.open(fileobj=io.BytesIO(archive))
        members = [(info.name, (lambda info=info: bundle.extractfile(info).read())) for info in bundle.getmembers() if info.isfile()]
    if any(path.lower().endswith(_NATIVE_SOURCE) for path, _ in members):
        return "native"
    # Paths inside look like name-1.0/package/module.py, or name-1.0/src/package/module.py.
    files = {}
    for path, read in members:
        parts = path.replace("\\", "/").split("/")[1:]
        if parts and parts[0] == "src":
            parts = parts[1:]
        if len(parts) < 2 or any(part in ("", ".", "..") for part in parts):
            continue
        files["/".join(parts)] = read
    packages = {path.split("/")[0] for path in files if path.endswith("/__init__.py") and path.count("/") == 1}
    packages -= _NOT_PACKAGES
    if not packages:
        return "unsupported"
    target = site.getsitepackages()[0]
    for path, read in files.items():
        if path.split("/")[0] in packages:
            full = os.path.join(target, *path.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as handle:
                handle.write(read())
    real_version = data["info"]["version"]
    metadata = os.path.join(target, "%s-%s.dist-info" % (name.replace("-", "_"), real_version))
    os.makedirs(metadata, exist_ok=True)
    with open(os.path.join(metadata, "METADATA"), "w", encoding="utf-8") as handle:
        handle.write("Metadata-Version: 2.1\nName: %s\nVersion: %s\n" % (name, real_version))
    with open(os.path.join(metadata, "INSTALLER"), "w", encoding="utf-8") as handle:
        handle.write("codebmax\n")
    # Its own dependencies, without extras or ones limited to other platforms.
    needs = []
    for line in data["info"].get("requires_dist") or []:
        if ";" in line and "extra" in line.split(";", 1)[1]:
            continue
        needs.append(line.split(";", 1)[0].replace(" ", "").replace("(", "").replace(")", ""))
    return json.dumps({"version": real_version, "needs": needs})

def _requirements(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    names = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.split("#", 1)[0].split(";", 1)[0].strip()
            if line and not line.startswith("-"):
                names.append(line.replace(" ", ""))
    return json.dumps(names)
`;

// Packages that need a real server or native code, and can't run in the browser.
const SKIPPED_REQUIREMENTS = /^(gunicorn|uwsgi|psycopg2(-binary)?|psycopg(\[.*\])?|mysqlclient|uvloop|httptools|watchfiles|daphne|waitress)\b/i;
const MAX_SYNC_BYTES = 5 * 1024 * 1024;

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

function callPython(name, ...args) {
  const fn = pyodide.globals.get(name);
  try {
    return fn(...args);
  } finally {
    fn.destroy();
  }
}

const lastLine = (error) => String(error?.message ?? error).split('\n').map((line) => line.trim()).filter(Boolean).at(-1)
  ?? 'the download failed. Check your connection and try again.';

// "Requested 'idna>=3.18', but idna==3.11 is already installed"
const VERSION_CLASH = /Requested '([^']+)', but [\w.-]+==\S+ is already installed/;
const MAX_UPGRADES = 6;

async function installOne(micropip, name) {
  let error = null;
  for (let attempt = 0; attempt <= MAX_UPGRADES; attempt += 1) {
    try {
      await micropip.install(name);
      return 'installed';
    } catch (caught) {
      error = caught;
    }
    // Pyodide ships some packages at older versions. When a package needs a newer one, only
    // that one is upgraded, then the install is tried again. Reinstalling the whole package
    // instead could remove dependencies others need if it then failed.
    const clash = VERSION_CLASH.exec(String(error?.message ?? error));
    if (!clash) break;
    try {
      await micropip.install.callKwargs([clash[1]], { reinstall: true });
    } catch (upgradeError) {
      error = upgradeError;
      break;
    }
  }
  // Packages published only as source code, or with native code, have no browser version.
  const noWheel = /missing wheels|Can't find a pure Python 3 wheel|No matching distribution/i.test(String(error?.message ?? error));
  if (!noWheel) {
    self.postMessage({ type: 'output', stream: 'stderr', text: `Couldn't install ${name}: ${lastLine(error)}\n` });
    return 'failed';
  }
  return (await installFromSource(micropip, name)) ? 'installed' : 'unavailable';
}

// A package with no browser wheel: if it's plain Python, its source code works as it is.
async function installFromSource(micropip, name) {
  let result;
  try {
    result = await callPython('_install_from_source', name);
  } catch (error) {
    return false;
  }
  if (!String(result).startsWith('{')) return false;
  const { version, needs } = JSON.parse(result);
  for (const need of needs) {
    try {
      await micropip.install(need);
    } catch (error) {
      // A missing dependency shows up clearly when the package is imported.
    }
  }
  self.postMessage({ type: 'output', stream: 'stdout', text: `Installed ${name} ${version} from its source code, because it has no ready-made browser package.\n` });
  return true;
}

const handlers = {
  async pip({ names = [], requirements = null }) {
    let wanted = names;
    const skipped = [];
    if (requirements) {
      try {
        wanted = JSON.parse(callPython('_requirements', requirements));
      } catch (error) {
        throw new Error(`There's no file named ${requirements} here. Use pip install -r requirements.txt for a requirements file, or pip install <package> for one package.`);
      }
      wanted = wanted.filter((name) => {
        if (!SKIPPED_REQUIREMENTS.test(name)) return true;
        skipped.push(name);
        return false;
      });
    }
    await pyodide.loadPackage('micropip', { messageCallback: () => {} });
    const micropip = pyodide.pyimport('micropip');
    const installed = [];
    const unavailable = [];
    const failed = [];
    try {
      // One at a time, so one package that can't run in the browser doesn't stop the rest.
      for (const name of wanted) {
        const result = await installOne(micropip, name);
        if (result === 'installed') installed.push(name);
        else if (result === 'unavailable') unavailable.push(name);
        else failed.push(name);
      }
    } finally {
      micropip.destroy();
    }
    return { installed, skipped, unavailable, failed };
  },
  async init({ pyodideUrl, indexUrl, interruptBuffer, packageBaseUrl }) {
    const { loadPyodide } = await import(pyodideUrl);
    pyodide = await loadPyodide({ indexURL: indexUrl, packageBaseUrl });
    pyodide.setStdout(outputWriter('stdout'));
    pyodide.setStderr(outputWriter('stderr'));
    if (interruptBuffer) pyodide.setInterruptBuffer(interruptBuffer);
    pyodide.registerJsModule('codebmax_host', {
      server_started(port, argvJson) {
        self.postMessage({ type: 'server', state: 'started', port: Number(port), argv: JSON.parse(argvJson) });
      },
    });
    pyodide.runPython(PYTHON_SETUP);
    pyodide.runPython(PYTHON_WEB);
    pyodide.runPython('_mark_baseline()');
    return { version: pyodide.runPython('sys.version.split()[0]') };
  },
  async command({ argv, cwd = null, env = {} }) {
    await callPython('_run_command', JSON.stringify(argv), cwd, JSON.stringify(env ?? {}));
    return {};
  },
  async http({ method, path, query, headers, body }) {
    return callPython('_web_handle', method, path, query, JSON.stringify(headers), body ?? null);
  },
  'stop-server'() {
    callPython('_stop_server');
    return {};
  },
  changes() {
    const paths = JSON.parse(callPython('_changed_files'));
    const files = [];
    for (const path of paths) {
      try {
        const bytes = pyodide.FS.readFile(`/project/${path}`);
        if (bytes.length <= MAX_SYNC_BYTES) files.push({ path, bytes });
      } catch (error) {
        // Gone again already.
      }
    }
    return files;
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
    // The editor's own copies aren't changes to send back to it.
    callPython('_mark_seen', JSON.stringify(files.map(({ path }) => path)));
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
