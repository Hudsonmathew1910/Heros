# CodeBmax

CodeBmax is the code editor inside Heros, at `/codebmax/`. **CodeBmax** is also the name of its future AI agent, in the same way Baymax is the Heros chat model.

The source lives in the `codebmax` Django app. Python app names are lowercase by convention (see `infinsight` and `zuno`).

## Status

| Phase | Scope | Status |
|---|---|---|
| 1. Editor | Monaco, file tree, tabs, local folders, upload and download, search, draft recovery | Built |
| 2. Terminal | One shell with node, npm and python, opened in a project folder. Python-only fallback | Built |
| 3. GitHub | Sign-in, encrypted token, repos and branches, Commit & push, PRs, Open in Codespaces | Built. Sign-in and browsing tested live. A real commit still needs testing |
| 3b. Remembered work | Reopens the last workspace with its tabs, cursor, folders and uncommitted changes | Built |
| 4. CodeBmax agent | Reads and searches files, proposes diffs, user approves each change | Panel reserved. Comes last |

## How it works

The editor and terminals run in the user's browser. Django serves the page, keeps the GitHub token and relays GitHub calls. **No user code ever runs on the Heros server.**

```text
Browser, /codebmax/
  Monaco editor, tabs, explorer, search, reserved agent panel
  Workspaces:
    Local folder   > File System Access API, saves straight to disk
    Scratch/upload > kept in the browser, leaves through Download or ZIP export
    GitHub branch  > files download when opened, saved changes wait for a commit
  Terminal:
    Shell          > WebContainers, engine in a stackblitz.com iframe. Has node, npm and python
    Python only    > Pyodide in a worker, self-hosted, no network. The fallback
  Memory:
    IndexedDB      > drafts, open tabs, cursor, folders and uncommitted GitHub changes

Django, codebmax app
  Login checks, rate limits and security headers
  GitHub token, encrypted in the database
  GitHub API relay, the only route to api.github.com
```

### Where files go

| Action | Where the data goes |
|---|---|
| Editing a local folder, scratch files or uploads | Stays in the browser |
| Python-only terminal | Stays in the browser |
| Terminal | Copied into the StackBlitz iframe, in the browser. npm and other commands use the internet |
| Remembered work | Stored in this browser only, on this device. Nothing is stored on the Heros server |
| GitHub | File contents and commits pass through the Heros server to GitHub, and aren't stored on the way |

## Using the editor

| Task | How |
|---|---|
| Open a folder | File menu > Open folder (saves to disk in Chrome and Edge) |
| Open without folder access | File menu > Upload folder or Upload files |
| Save | Ctrl+S (all files: Ctrl+Alt+S) |
| Quick open a file | Ctrl+P |
| Search files | Ctrl+Shift+F (plain text, not regex) |
| Show or hide the file list | Files button or Ctrl+B |
| Show or hide the terminal | Terminal button or Ctrl+` |
| Save and run the open Python, JavaScript or HTML file | Run button above the editor |
| See a running project | Preview panel, which opens by itself when a server starts |
| Send saved changes to GitHub | Commit & push button above the editor |
| Throw away uncommitted changes | GitHub tab > Discard all changes |
| New file / close tab | Alt+N / Alt+W |
| Monaco commands | F1 |
| Get files out of the browser | File menu > Download file or Export as ZIP |
| Work with a repository | GitHub tab in the sidebar |

## How the terminal works

There's one terminal. It opens in a folder named after the project, such as `~/heros_ai`, and `node`, `npm` and `python` all work there.

It isn't a shell on the user's computer, because a web page isn't allowed to run commands there. It's a Linux-like environment inside the browser, with a private copy of the project:

- Saving in the editor updates the terminal's copy.
- Files that commands create or change come back to the project, and open tabs update unless they have unsaved edits.
- **Deletions don't come back**, so a stray `rm -rf` can't wipe a real folder or uncommitted work. Delete files in the explorer instead.
- `node_modules`, `.git`, build folders and secret-looking files don't come back.
- `git` isn't available, so use Commit & push.

For a full Linux machine with real `git` and any language, use Open in Codespaces from the GitHub tab.

### What can run

| Project | Runs in CodeBmax? | How |
|---|---|---|
| Plain HTML, CSS and JS | Yes, tested | Open an `.html` file and click Run. The preview refreshes on save |
| JavaScript and Node scripts | Yes, tested | Run, or the terminal |
| Node web servers | Yes, tested | Start it in the terminal, and it opens in the preview |
| React with Vite | Yes, tested | `npm install`, then `npm run dev`. Saving updates the preview |
| Express | Yes, tested | `npm install`, then `node yourfile.js` |
| Python scripts using the standard library | Yes, tested | Run, or the terminal |
| Python needing `pip`, such as Django, Flask and pandas | No | Open in Codespaces |
| Java, C, C++, Go, Rust, PHP | No | Open in Codespaces |
| Real databases, such as Postgres and MySQL | No | Open in Codespaces |

Other npm tools aren't tested. Packages that need native binaries may not work, because everything runs in the browser.

Start one server at a time, and press Ctrl+C to stop it. `&` doesn't run a command in the background in this shell, so a server keeps the terminal until it's stopped.

### The preview panel

A server started in the terminal opens in a panel beside the code. When several are running, a menu switches between them, and New tab opens the page separately. The panel closes when the terminal restarts, and shows a message if the server stops.

The page loads from a separate `webcontainer-api.io` address, and the address is checked before it's shown. It can't read the Heros page, and its sandbox stops it from navigating Heros away. A test confirms both.

## How remembered work behaves

| Workspace | What happens on return |
|---|---|
| GitHub repository | Reopens by itself with its tabs, cursor, folders, saved changes and unsaved typing |
| Local folder | Reopens by itself if the browser still has permission, otherwise through the Reopen button on the welcome screen |
| Scratch | Comes back with its files. These expire 30 days after their last save |
| Uploads and individually opened files | Not remembered, because the browser doesn't keep access to them. The app warns before they're lost |

Each repository branch keeps its own state, so moving between them doesn't mix up work. If a file with uncommitted changes also changed on GitHub while the user was away, a warning names it, and the user's version is kept.

Saved changes aren't on GitHub until they're committed. They live in this browser, so clearing site data removes them, and they don't follow the user to another computer.

## Setting up GitHub

GitHub stays off until these steps are done. Everything else works without them.

1. On GitHub, go to **Settings > Developer settings > OAuth Apps > New OAuth App**.
2. Set the homepage URL to the site's address, and add `https://<your-site>/codebmax/github/callback/` as a redirect URI. For local testing, also add `http://localhost:8000/codebmax/github/callback/` and `http://127.0.0.1:8000/codebmax/github/callback/`. Heros sends the address you're browsing on, and Google sign-in returns you to `SITE_URL`, which is often `localhost` in a local `.env`. Leave wildcard matching, device flow and expiring tokens off. CodeBmax has no refresh-token flow, so with expiring tokens users would have to reconnect each time one expires.
3. Add `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` to `.env` and to the host's environment.
4. Run `python manage.py migrate codebmax` to create the connection table.

`ENCRYPTION_KEY` must also be set, because it encrypts the token. Changing it later makes stored tokens unusable, so users would need to connect again.

## Limits

These are set in `static/codebmax/js/config.js` and `codebmax/github_validation.py`.

| Limit | Value | Reason |
|---|---|---|
| Largest file opened in the editor | 5 MB | Keeps the tab responsive |
| Largest file included in search | 1 MB | Keeps search fast |
| Largest file saved as a draft | 2 MB | Protects browser storage |
| Open tabs | 30 | Protects memory |
| Upload | 5,000 files, 200 MB | Upload data stays in memory |
| Copied to a terminal | 2,000 files (300 from GitHub), 100 MB, 5 MB each | Keeps startup reasonable |
| One commit | 200 files, 8 MB of text | Keeps each request under the server timeout |
| GitHub reads / writes | 600 / 30 per minute per user | Protects the server and the user's GitHub quota |
| Drafts are kept for | 30 days | Old drafts are deleted at startup |

## Known limits

- **Text files only:** only UTF-8 text opens. Binary files and other encodings show a clear message instead of being opened and damaged on save.
- **Mixed line endings:** a file that mixes CRLF and LF is normalized to whichever is more common when it's saved.
- **Scratch files:** these live in browser storage, so they're lost if the browser's site data is cleared. They expire 30 days after their last save. Scratch files over 2 MB aren't kept.
- **Uploads:** an uploaded workspace exists only in the current tab. The app warns before you leave with changes that haven't been exported.
- **Python in the terminal:** this is RustPython 3.11. The standard library, `input()` and the `python` prompt work, but there's no `pip`, so third-party packages aren't available. The shell also rejects parentheses in `python -c "..."`, so run a file or use the prompt instead.
- **The terminal's shell:** it's a small shell called jsh, so some Bash syntax doesn't work. Keys sent with no delay just as a command finishes can arrive out of order. Normal typing and pasted text stayed in order across 10 of 10 test rounds each, and the Run button isn't known to be affected.
- **Renaming folders:** on a local folder this isn't offered, because browsers have no safe way to do it. Files can be renamed.
- **Deleting:** a local delete is permanent and skips the Recycle Bin, so the app asks for confirmation first.
- **Browsers:** direct saving to disk needs the File System Access API, available in Chrome and Edge on desktop. Other browsers use upload and download.
- **The terminal's engine:** needs stackblitz.com to be reachable. StackBlitz describes Chromium support as working, and Firefox and Safari as beta or alpha. Brave's Shields and blocked third-party cookies in Chrome can stop it, and the error message explains this and offers Python only.
- **Python-only terminal:** standard library only. There's no pip, no network and no `input()`, and files it creates don't come back to the editor.
- **Binary files from the terminal:** these don't come back to GitHub or scratch workspaces, because those only handle text.
- **GitHub search:** covers files already opened or changed, so a search doesn't download the whole repository. Quick open still lists every file.
- **GitHub commits:** text files only. Files with names browsers can't handle safely stay hidden in the file tree, and they're left untouched by commits.
- **GitHub Actions files:** the sign-in doesn't request the `workflow` scope, so GitHub refuses changes to `.github/workflows`, and the app explains this.
- **Rate limiting:** limits are counted per server process, because Heros uses a local memory cache. They stop abuse of one process but aren't exact global counts.

## Security

| Control | How it's done |
|---|---|
| Login | Every route checks `session['user_id']` and that the user still exists. `X-Session-Id` is not accepted in this app. |
| Content-Security-Policy | `default-src 'none'`, scripts only from Heros, no inline scripts, connections only to Heros (`codebmax/security.py`) |
| Third-party code | All libraries are stored in the repo at pinned versions, verified against npm's published hashes. The one exception is the StackBlitz engine below. |
| Terminal | Loads only after the user sees a notice and clicks to start. It runs in a cross-origin iframe, so it can't read the Heros page, cookies or token. |
| Secret files | `.env`, private keys and similar files are never copied to either terminal, and never come back from it (`terminal-files.js`). Committing one needs extra confirmation. |
| Terminal changes | Commands can create or change project files, including in a real local folder, so the notice says to use the terminal only with trusted code. Deletions never come back. |
| GitHub token | Encrypted in the database, never sent to the browser, never logged, and deleted if GitHub rejects it. Disconnect also revokes it at GitHub. |
| GitHub sign-in | A random one-use `state` value stored in the session protects the callback. |
| GitHub requests | Every owner, repo, branch, path and SHA is validated before use. Hosts are fixed and redirects are off, so a token can't reach another URL. |
| Commits | CSRF protected. The server refuses a commit if the branch moved since it was loaded, and never force-pushes. `.git` paths are rejected. Committing to the default branch needs confirmation. |
| Isolation | Sends COOP, COEP and CORP headers, which the terminals need for `SharedArrayBuffer`. |
| Clickjacking and sniffing | `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` |
| Caching and search engines | `Cache-Control: no-store`, `X-Robots-Tag: noindex` |
| XSS | File names, repo names and contents only reach the page through `textContent`, Monaco or xterm.js. A test fails if `innerHTML`, `eval` or similar appears in the app's JavaScript. |
| Network calls | A test fails if any app script other than `github-api.js` makes a network request. |
| Path safety | Every file and folder name is validated. Local access goes through handles the user granted, so `..` can't escape the folder, and ZIP export uses validated paths only. |
| Saving | Local writes are atomic, so a failed save leaves the old file in place. The app warns before overwriting a file changed outside the editor. |
| Shared browsers | Drafts and remembered work are stored per Heros user, using a value derived from the user ID with HMAC. They're not encrypted against someone with direct access to the device. |

### Allowed exceptions

Each of these relaxes the CSP or a header for a specific reason:

- `style-src 'unsafe-inline'`: Monaco and xterm.js set styles at runtime. This can't run scripts, and inline scripts stay blocked.
- `worker-src blob:`: Monaco starts its workers from `blob:` URLs. Removing it was tested, and the workers fell back to the main thread, which can freeze the page.
- `script-src 'wasm-unsafe-eval'`: Python runs as WebAssembly. This doesn't allow JavaScript `eval`.
- `frame-src https://stackblitz.com https://*.webcontainer-api.io`: the terminal's engine and project previews. Neither frame exists until the user starts the terminal.
- `Referrer-Policy: strict-origin`: StackBlitz refuses its frame without a `Referer`. This sends only the site's origin, never the page path.

### Trust in StackBlitz

The terminal runs StackBlitz's code on the user's project files. The browser isolates it from Heros, but it can see whatever is copied into it, which is why secret files stay out and why the terminal needs a click to start.

StackBlitz requires a [commercial licence](https://webcontainers.io/enterprise) for production use in a for-profit setting. Heros is non-commercial today. If that changes, get a licence or remove this terminal.

### Rules for the agent phase

- Treat repo contents as untrusted data, because a file can contain instructions meant to hijack the agent.
- Each file change and command needs user approval. Skip secret files with `isSecretPath`, and enforce a step limit.
- Add model names only to `backend/llm_models.json`, never to code.
- Use one short request per step with the browser running the loop, because the default gunicorn sync worker has a 30-second timeout.

## Adding the agent

The reserved panel is `#agentPanel` in `templates/codebmax/editor.html`. `static/codebmax/js/agent.js` owns it and receives an `app` object with these methods:

| Method | Returns or does |
|---|---|
| `app.getActiveFile()` | The path, language and current text of the open file, or `null` |
| `app.listFiles()` | Every file path in the workspace, up to the limit |
| `app.readFile(path)` | The text of a file |
| `app.openFile(path, line)` | Opens a file at a line for the user |

Proposed edits should go through a diff review step that the user approves, and shouldn't write to files directly.

## Files

```text
codebmax/
  views.py, urls.py, apps.py, models.py, tests.py, test_github.py
  security.py                Security headers and CSP
  github_views.py            GitHub sign-in and JSON API
  github_client.py           The only code that talks to GitHub
  github_validation.py       Checks all browser input for GitHub requests
  migrations/                The GitHubConnection table
  templates/codebmax/        editor.html, error.html
  static/codebmax/
    css/editor.css
    js/app.js                Tabs, saving, search and shortcuts
    js/workspace.js          Local folder and in-memory workspaces
    js/workspace-github.js   A GitHub branch as a workspace
    js/github-api.js         Calls the Heros GitHub API
    js/github-panel.js       The GitHub sidebar
    js/terminal.js           Terminal panel, the shell and two-way file sync
    js/preview.js            Panel showing a running project
    js/static-server.js      Small server for Run on HTML, runs in the sandbox
    js/terminal-python.js    Line editor for the Python-only terminal
    js/python-worker.js      Runs Pyodide in a worker
    js/terminal-files.js     Chooses files for terminals and filters secrets
    js/explorer.js           File tree
    js/agent.js              Reserved agent panel
    js/storage.js            Drafts and the last opened folder
    js/monaco-loader.js      Loads and themes Monaco
    js/config.js, paths.js, text.js, ui.js, zip.js, theme-init.js
    vendor/                  Pinned libraries, about 38 MB in total
```

## Updating a vendored library

1. Run `npm pack <package>@<version>` in an empty folder outside the repo and check its hash against `npm view <package>@<version> dist.integrity`.
2. Copy the needed files to `static/codebmax/vendor/<name>-<version>/`. **Avoid folder names such as `dist`, `build` and `lib`, because `.gitignore` skips them and they'd never be deployed.** This is why the WebContainers files are in `esm/`.
3. Update the version constant in `codebmax/views.py` and remove the old folder.
4. Run the tests and try the feature in a browser, then check the console for CSP errors.

| Library | Version | Licence |
|---|---|---|
| monaco-editor | 0.57.0 | MIT |
| @xterm/xterm | 6.0.0 | MIT |
| @xterm/addon-fit | 0.11.0 | MIT |
| @webcontainer/api | 1.6.4 | MIT for the wrapper, with the StackBlitz terms above for the engine |
| pyodide | 314.0.7 | MPL-2.0 |

## Testing

Tests must run on SQLite, never on the live Neon database. Use a local settings file outside the repo that imports `hero_ai.settings` and replaces `DATABASES` with SQLite:

```text
python manage.py test codebmax --settings=<your_sqlite_settings>
```

## Deploying

1. Run `python manage.py migrate codebmax`. This creates one new table and changes nothing else.
2. Run `collectstatic` as usual.
3. Set the GitHub variables if you want GitHub on.
4. Check the host's free disk space, because the vendored libraries add about 38 MB, plus compressed copies if WhiteNoise compression is turned on.
