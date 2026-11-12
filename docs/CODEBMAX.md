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
| 3c. Upgrades | Rewind, Secret Guard, diffs, conflicts, staging, viewers, Prettier, split view, Problems, project scripts, shell tabs, pip, templates and more. See "Features" | Built |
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
    Python         > Pyodide in a hidden frame on a separate sandbox origin, with pip.
                     Runs Django, Flask and FastAPI apps into the preview (see "The Python sandbox")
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
| Python terminal | Stays in the browser, on the sandbox origin. `pip install` downloads packages from PyPI and jsDelivr |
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

## Features

### What sets CodeBmax apart

| Feature | What it does |
|---|---|
| Rewind | Keeps every save, plus the version before a terminal command, Replace all or a delete overwrites a file. Compare any version with the current one, restore it, or bring back a deleted file. Stored in this browser for 30 days, up to 50 versions a file |
| Secret Guard | Flags things that look like live keys (GitHub, AWS, Google, Stripe, OpenAI, Anthropic, Groq, Hugging Face, private keys and passwords in connection strings) while you type, and blocks a commit until you review them. It shows only a masked preview |
| Privacy ledger | The status bar shows when code left this browser and where it went: the terminal engine, GitHub through Heros, or Python package downloads |
| Terminal deletion review | A file deleted by a terminal command stays in the project until you approve the deletion |
| Clickable errors | `file:line` references and Python tracebacks in the terminal open that file at that line. Only real project files become links. A `localhost` address a server prints opens in the Preview panel, because that server runs inside the browser, not on your computer |
| Next.js | Next.js 16 uses Turbopack by default, which needs native code the browser terminal can't load. The Project button adds `--webpack` to `next dev` and `next build` scripts. When typing commands yourself, use `npm run dev -- --webpack`. Only the Pages Router runs: WebContainers loses `AsyncLocalStorage` values after an `await`, so App Router pages fail with "Expected workStore to be initialized". The terminal prints an explanation under that error, under the Turbopack error, and under "Could not find a production build" |
| Repository links | `/codebmax/gh/<owner>/<repo>/` opens a repository directly, and Copy link in the GitHub tab produces one |
| Device preview | The preview panel switches between full width, tablet and phone |

### Editing

| Feature | How |
|---|---|
| Image, SVG and PDF viewer | Click the file. An SVG shows as an image, so its scripts can't run, and Edit source opens its text. PDFs show up to 50 pages |
| Markdown preview | Preview button above the editor. Rendered without any HTML, so a file can't inject anything |
| Format with Prettier | Format button, Shift+Alt+F, or format on save in Settings. Undo reverts it |
| Split editor | Split button. Each side can show a different file |
| Problems | Problems tab and the status bar count, for syntax errors and Secret Guard warnings in open files |
| Find and replace | Search tab. Replace all shows every file and count for review first, and Rewind keeps the old versions |
| Code intelligence | Go to definition (F12) and autocomplete across up to 300 JavaScript and TypeScript files in local and browser projects |
| Settings | File > Settings: font sizes, tab size, word wrap, line numbers, minimap, sticky scroll, format on save and auto-save |
| Command palette | F1 lists CodeBmax commands as well as Monaco's |

### Projects

| Feature | How |
|---|---|
| Templates | The welcome screen creates a React, Express, HTML or Python project in this browser |
| Recent projects | The welcome screen and File > Recent projects. Folders may ask for permission again |
| Close | **Close** at the top of the Explorer, or File > Close folder or repository, returns to the Welcome screen to open something else. It asks about unsaved changes first, deletes nothing, and the project stays in Recent projects |
| Project scripts | Project button: lists `package.json` scripts and runs each in its own shell tab, installing dependencies first if needed. Without `package.json` it previews `index.html` |
| Shell tabs | The + in the terminal header opens another shell, so a server and other commands run side by side |
| Environment variables | File > Settings, per project, passed to new shells. Stored unencrypted in this browser and visible to the terminal engine |
| Python packages | In the Python-only terminal, `pip install <name>` downloads packages such as NumPy from jsDelivr and PyPI. Project files aren't sent |

### GitHub

| Feature | How |
|---|---|
| Diff before commit | Click a file under Changes to compare it with GitHub |
| Staging | Untick files to leave them out of the next commit. They stay pending |
| Conflict resolution | Files that also changed on GitHub show Conflict. Compare, edit your side to merge, then Keep this version or Use GitHub's version |
| Whole-repository search | Press Enter in Search. GitHub searches the default branch, allows 10 searches a minute, and can lag behind recent pushes |
| File history and blame | File history compares the open file with past commits. Blame shows the author and commit on each line |
| Pull requests | List open PRs, read their files and comments, and add a comment. Merging happens on GitHub |
| Repositories and branches | New repository (private by default), New branch, and Delete branch. The server refuses to delete the default branch |

### Not built, and why

| Idea | Why not |
|---|---|
| `git` inside the terminal | The terminal's shell can't add new commands. Testing showed added programs fail with a permission error. Commit & push and Codespaces cover this |
| Live collaboration | Needs always-on connections the current Heros hosting doesn't provide |
| VS Code extensions | Monaco can't run them, so this would mean a different editor base |
| Server-side containers for any language | Costs money and means running strangers' code on Heros. Codespaces covers this for free |
| Sync across devices | Would store users' code on the Heros server. Committing to a branch already moves work between devices |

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
| Python scripts, with `pip` packages such as numpy and pandas | Yes, tested | Run, or the Python terminal |
| Django | Yes, tested | `pip install -r requirements.txt`, `python manage.py migrate`, then `python manage.py runserver` or Run on `manage.py`. SQLite only |
| Flask | Yes, tested | `pip install flask`, then Run on a file that calls `app.run()`, or `flask run` |
| FastAPI | Yes, tested | `pip install fastapi`, then `uvicorn main:app`, or Run on a file that calls `uvicorn.run(app)` |
| Next.js App Router (`app/`) | Not in the browser | The terminal's engine loses `AsyncLocalStorage` values. Use Your computer, or Codespaces |
| Anything installed on the user's computer: Java, Go, Docker, PostgreSQL, `git` | Yes, through Your computer | See "Your computer (CodeBmax Connect)" |
| Java, C, C++, Go, Rust, PHP | No | Open in Codespaces |
| Real databases, such as Postgres and MySQL | No | Open in Codespaces |

Other npm tools aren't tested. Packages that need native binaries may not work, because everything runs in the browser.

Start one server at a time, and press Ctrl+C to stop it. `&` doesn't run a command in the background in this shell, so a server keeps the terminal until it's stopped.

### The preview panel

A server started in the terminal opens in a panel beside the code. When several are running, a menu switches between them, and New tab opens the page separately. The panel closes when the terminal restarts, and shows a message if the server stops.

The page loads from a separate `webcontainer-api.io` address, and the address is checked before it's shown. It can't read the Heros page, and its sandbox stops it from navigating Heros away. A test confirms both.

### Your computer (CodeBmax Connect)

For anything the browser can't run (the Next.js App Router, real databases, Docker, Java, `git`), the terminal's **Your computer** mode runs commands on the user's own computer. Nothing runs on Heros, so it costs nothing and uses no server memory.

1. The user downloads the helper from the terminal panel (`/codebmax/connect/codebmax-connect.mjs`) into their project folder. It's one file that needs only Node.js 18 or newer.
2. They run `node codebmax-connect.mjs` there. It prints a link, `<site>/codebmax/#connect=<port>.<code>`, and the same code to paste.
3. Opening the link connects that tab. Typing `exit`, or Ctrl+C in the helper's window, disconnects.

Commands run one at a time per terminal, through the computer's normal shell (`cmd.exe` on Windows, `$SHELL` elsewhere), in the folder the helper started in. `cd` changes folder. Typing while a program runs sends the text to that program, and Ctrl+C stops it with everything it started. Run and the Project button use this mode when it's active, without `--webpack`, because Turbopack works natively. `localhost` links open in a new tab, because the server is really on the computer.

**Security** (`codebmax/connect_agent.mjs`, `js/local-terminal.js`):

| Control | How it's done |
|---|---|
| Reach | Listens only on `127.0.0.1`, so other computers can't connect |
| Who may use it | A random 256-bit code, made fresh each time the helper starts and compared in constant time. After 50 wrong codes it stops |
| Which websites | Only the Heros origin written into the file when it was downloaded. Any other `Origin` is refused before anything else happens, with no CORS headers |
| DNS rebinding | The `Host` header must be `127.0.0.1:<port>` or `localhost:<port>` |
| The code in the browser | Taken out of the address as soon as the page loads, and kept in `sessionStorage` for that tab only. It's sent only to `127.0.0.1`, which the CSP allows as `connect-src http://127.0.0.1:*` |
| Visibility | The helper prints every command it runs |
| Limits | 8 terminals, 64 KB requests, 8 KB commands, 1 MB of buffered output |

Commands run with the user's permissions and can change any file they can, and the steps say so. Full-screen programs such as `vim` and `top` don't work, because there's no PTY. Chrome may ask the user to allow the site to reach devices on their network the first time. The page's `connect-src` no longer lists PyPI or jsDelivr, since Python runs only in the sandbox.

### The Python sandbox

Python runs on its own origin, `CODEBMAX_PREVIEW_ORIGIN`. Locally that's `http://preview.localhost:<port>`, which browsers send to this computer, so it needs no setup.

**Why:** Python code from a project can be untrusted, for example a repository someone shared. Run on the Heros origin, it could use the browser's `fetch` with the visitor's Heros cookies, read the CSRF token from the CodeBmax page, and act on their GitHub through CodeBmax's API. The sandbox origin has no Heros cookies, and the browser stops it from reading Heros responses. A test checks this from inside Python.

```text
CodeBmax page (Heros origin)
  └ hidden frame: /__codebmax/bridge/ on the sandbox origin
       ├ Python's worker: Pyodide, pip, the project's files
       └ service worker /__codebmax/sw.js: answers the preview's requests
  └ Preview panel frame: any other path on the sandbox origin, which is the Python app
```

- **Web apps:** a browser can't open a listening port. So `runserver`, `app.run()`, `flask run` and `uvicorn` hand the app to CodeBmax instead, and each preview request becomes a WSGI or ASGI call. Django's static files, forms with CSRF tokens, sessions, redirects and FastAPI's `/docs` work. Requests look like they come from `http://localhost:<port>`, as with runserver, so the app's own settings need no changes.
- **Cookies:** a service worker's responses can't set cookies, so the bridge keeps the app's cookies and sends them with each request.
- **Editing:** saving a file restarts the server with fresh copies of the code, after about 0.7 seconds. The database and installed packages carry over. Variables typed at `>>>` don't.
- **Files Python makes**, such as Django migrations, come back to the project. Databases (`*.sqlite3`, `*.db`) and `__pycache__` stay in the sandbox.
- **`pip install -r requirements.txt`** installs packages one at a time and skips those that only make sense on a real server, such as `gunicorn` and `psycopg2`. When a package needs a newer version of something Pyodide ships, such as `idna`, only that one is upgraded and the install is tried again. Packages with no browser version are listed at the end.
- **Each command starts fresh**, like a new process on a computer: the project's code and pure-Python packages load again, so edits take effect and a failed command can't break the next one. Compiled packages such as numpy stay loaded.
- **Databases:** a Django project set up for PostgreSQL, MySQL or Oracle gets a SQLite database kept in the browser instead (`db.codebmax-default.sqlite3`), with a notice. The project's files don't change. Run `python manage.py migrate` to create its tables.
- **Environment variables** from the project's Settings reach Python, as a shell would pass them. `.env` files are never copied, so set what the project needs there, for example `DEBUG=True`.
- **Ctrl+C** stops running Python, or stops the server when nothing is running.
- **Limits:**
  - SQLite only.
  - Packages with native code work only if Pyodide provides them, as it does for numpy and pandas.
  - A Python preview can't open in a tab of its own, because Chrome keeps a frame's service worker separate, so the New tab button is hidden.
  - Brave and browsers that block third-party storage may block the service worker. Python still runs, but web apps can't be previewed.

The sandbox host serves only `/__codebmax/bridge/` and `/__codebmax/sw.js`. Every other path there is refused, and the Heros host refuses those two (`codebmax/sandbox.py`, `PreviewHostMiddleware`). The bridge answers only the Heros origin given in `SITE_URL` (plus localhost when `DEBUG` is on), and its `frame-ancestors` lets only that page show it.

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

CodeBmax works with either a GitHub App or an OAuth app. **Use a GitHub App**: users choose which repositories CodeBmax can reach, and tokens expire after 8 hours and renew automatically. An OAuth app is simpler to set up, but it asks for access to all of a user's repositories. CodeBmax uses GitHub App mode whenever `GITHUB_APP_SLUG` is set.

### GitHub App (recommended)

1. On GitHub, go to **Settings > Developer settings > GitHub Apps > New GitHub App**.
2. Fill in:
   - **Homepage URL:** `https://hero-s-ai.alwaysdata.net/`
   - **Callback URLs:** `https://hero-s-ai.alwaysdata.net/codebmax/github/callback/`, plus `http://localhost:8000/codebmax/github/callback/` and `http://127.0.0.1:8000/codebmax/github/callback/` for local testing.
   - **Expire user authorization tokens:** on.
   - **Request user authorization (OAuth) during installation:** **off**. If it's on, GitHub sends users to the callback without CodeBmax's security check value, and sign-in fails.
   - **Setup URL:** `https://hero-s-ai.alwaysdata.net/codebmax/`, so users return to the editor after choosing repositories.
   - **Webhook:** off. CodeBmax doesn't use one.
3. Repository permissions:
   - **Contents:** read and write (files and commits).
   - **Pull requests:** read and write.
   - **Issues:** read and write (pull request comments use this).
   - **Metadata:** read-only (always required).
   - **Workflows:** read and write, only if users should be able to change `.github/workflows`.
   - **Administration:** read and write, only if users should be able to create repositories from CodeBmax.
4. **Where can this app be installed:** "Any account", so other Heros users can install it.
5. Create the app, then copy the **Client ID**, generate a **client secret**, and note the app's URL name, the `<slug>` in `github.com/apps/<slug>`.
6. Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` and `GITHUB_APP_SLUG` in `.env` and on the host.
7. Run `python manage.py migrate codebmax`, which adds the token expiry columns.

After connecting, users click **Choose repositories** in the GitHub tab to pick what CodeBmax can reach. A repository created from CodeBmax is reachable only if the user granted the app all their repositories, or adds it afterwards.

Existing OAuth app connections stop working when you switch, because the client ID changes. Users connect again once.

### OAuth app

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
| Python | Runs on the separate sandbox origin, never on Heros, so project code can't use the visitor's Heros session. Messages from the sandbox arrive only on a private port, are shown as text or checked before use, and files it sends back pass the same path and secret checks as terminal files. Without `CODEBMAX_PREVIEW_ORIGIN`, Python stays off in production. |
| Secret files | `.env`, private keys and similar files are never copied to either terminal, and never come back from it (`terminal-files.js`). Committing one needs extra confirmation. |
| Terminal changes | Commands can create or change project files, including in a real local folder, so the notice says to use the terminal only with trusted code. Deletions never come back. |
| GitHub token | Encrypted in the database, never sent to the browser, never logged, and deleted if GitHub rejects it. Disconnect also revokes it at GitHub. In GitHub App mode the token expires after 8 hours and is renewed five minutes early, with the database row locked so two requests can't renew it at once and invalidate each other. A failed renewal signs the user out cleanly. |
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

### Hardening

| Control | How it's done |
|---|---|
| Trusted Types | The CSP includes `require-trusted-types-for 'script'`, so the browser refuses plain strings at HTML-writing and script-loading points. `js/trusted.js` allows script addresses only from `/static/codebmax/` or same-origin `blob:` addresses, and allows no HTML at all |
| Cross-site requests | The GitHub API routes refuse requests whose `Sec-Fetch-Site` header says another site sent them. Browsers that don't send the header are still allowed |
| Audit log | GitHub connects, disconnects, commits, pull requests, comments, new repositories and branch changes are written to `ActivityLog` with the action prefix `CODEBMAX_`. Records hold the repository, branch and file count, never file contents or tokens. A logging failure doesn't hide a change that already happened |
| Library integrity | `codebmax/vendor-manifest.json` holds a SHA-256 hash of every vendored file, and a test fails if any file changes, appears or disappears without it |
| HTTPS | `theme-init.js` moves `http://` visits to `https://` in the browser before anything loads. It's done in the browser rather than on the server, so a proxy can't cause a redirect loop. `localhost` and `127.0.0.1` are exempt |
| Permissions-Policy | Camera, microphone, location, payment, USB, serial, HID, Bluetooth, MIDI, screen capture and passkey prompts are all off |

### Performance

| Area | What was done | Measured |
|---|---|---|
| Static files | WhiteNoise compression is on, through `STORAGES`. Django 5.1 removed `STATICFILES_STORAGE`, so the old setting did nothing | First visit 5.0 MB down to 1.5 MB with gzip. Brotli does better in production |
| Caching | Library folders carry their version, so `WHITENOISE_IMMUTABLE_FILE_TEST` lets browsers keep them for a year | Repeat visits download nothing |
| Rewind | Version details and file text are kept in separate stores. Saves compare SHA-256 hashes, and the panel loads text only when a version is opened. The total is capped at 150 MB | A save no longer reads up to 50 old copies of the file |
| Session saves | Uncommitted GitHub changes are written only when they change, not on every cursor move | |
| PDF viewer | The PDF worker starts from a same-origin `blob:`, because the isolated page refuses a worker loaded straight from its file | PDFs render off the main thread instead of stalling the page |
| Small fixes | The Source control count left the cursor-move path, and the Problems list redraws at most four times a second | |

Compression adds about 13 MB of `.gz` files to `collectstatic`, plus Brotli copies in production.

### Allowed exceptions

Each of these relaxes the CSP or a header for a specific reason:

- `style-src 'unsafe-inline'`: Monaco and xterm.js set styles at runtime. This can't run scripts, and inline scripts stay blocked.
- `worker-src blob:`: Monaco starts its workers from `blob:` URLs. Removing it was tested, and the workers fell back to the main thread, which can freeze the page.
- `script-src 'wasm-unsafe-eval'`: Python runs as WebAssembly. This doesn't allow JavaScript `eval`.
- `frame-src https://stackblitz.com https://*.webcontainer-api.io`: the terminal's engine and project previews. Neither frame exists until the user starts the terminal.
- `connect-src https://cdn.jsdelivr.net https://pypi.org https://files.pythonhosted.org`: Python packages for `pip install`. Scripts still load only from Heros, but this does widen where code on the page could send data, so it's limited to these three package hosts.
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
  sandbox.py, sandbox_urls.py  The Python sandbox origin: its two files and the host guard
  connect_agent.mjs          The CodeBmax Connect helper, served with this site's address filled in
  test_sandbox.py            Tests for the sandbox host
  github_views.py            GitHub sign-in and JSON API
  github_client.py           The only code that talks to GitHub
  github_validation.py       Checks all browser input for GitHub requests
  migrations/                The GitHubConnection table
  templates/codebmax/        editor.html, error.html
  static/codebmax/
    css/editor.css
    js/app.js                Tabs, saving, workspaces, commands and startup
    js/search.js             Search, whole-repository search and Replace all
    js/quick-open.js         Go to file (Ctrl+P)
    js/projects.js           Recent projects and templates
    js/opening.js            Opening folders and files, and uploads
    js/trusted.js            Trusted Types policies, loaded first
    js/workspace.js          Local folder and in-memory workspaces
    js/workspace-github.js   A GitHub branch as a workspace
    js/github-api.js         Calls the Heros GitHub API
    js/github-panel.js       The GitHub sidebar
    js/terminal.js           Terminal panel, the shell and two-way file sync
    js/preview.js            Panel showing a running project
    js/static-server.js      Small server for Run on HTML, runs in the sandbox
    js/terminal-python.js    Line editor for the Python terminal, and its link to the sandbox
    js/sandbox-bridge.js     Runs on the sandbox origin: Python's worker, restarts and cookies
    js/local-terminal.js     The Your computer terminal, talking to the helper on 127.0.0.1
    js/sandbox-sw.js         The sandbox's service worker, served at /__codebmax/sw.js
    js/python-worker.js      Pyodide, pip, and running WSGI and ASGI apps
    js/terminal-files.js     Chooses files for terminals and filters secrets
    js/explorer.js           File tree
    js/agent.js              Reserved agent panel
    js/storage.js            Drafts and the last opened folder
    js/monaco-loader.js      Loads and themes Monaco
    js/config.js, paths.js, text.js, ui.js, zip.js, theme-init.js
    js/diff-view.js          Side-by-side comparisons
    js/side-panels.js        Problems, Rewind and the privacy ledger
    js/secret-scan.js        Secret Guard
    js/viewers.js, markdown.js  Image, PDF and Markdown viewers
    js/formatter.js          Prettier, loaded on first use
    js/code-intel.js         Project-wide definitions and autocomplete
    js/settings.js           Settings and project environment variables
    js/templates.js          Starter projects
    vendor/                  Pinned libraries, about 42 MB in total
```

## Updating a vendored library

1. Run `npm pack <package>@<version>` in an empty folder outside the repo and check its hash against `npm view <package>@<version> dist.integrity`.
2. Copy the needed files to `static/codebmax/vendor/<name>-<version>/`. **Avoid folder names such as `dist`, `build` and `lib`, because `.gitignore` skips them and they'd never be deployed.** This is why the WebContainers files are in `esm/`.
3. Update the version constant in `codebmax/views.py` and remove the old folder.
4. Run `python manage.py codebmax_vendor_manifest` to record the new files' hashes, and review the change to `codebmax/vendor-manifest.json`.
5. Run the tests and try the feature in a browser, then check the console for CSP and Trusted Types errors.

| Library | Version | Licence |
|---|---|---|
| monaco-editor | 0.57.0 | MIT |
| @xterm/xterm | 6.0.0 | MIT |
| @xterm/addon-fit | 0.11.0 | MIT |
| @webcontainer/api | 1.6.4 | MIT for the wrapper, with the StackBlitz terms above for the engine |
| pyodide | 314.0.7 | MPL-2.0 |
| prettier | 3.9.10 | MIT |
| pdfjs-dist | 6.4.299 | Apache-2.0 |

## Testing

Tests run on SQLite with test-only secrets from `hero_ai/settings_test.py`, so they never touch the live Neon database:

```text
python manage.py test codebmax backend infinsight zuno --settings=hero_ai.settings_test
```

`.github/workflows/tests.yml` runs the same command on every push and pull request, plus a JavaScript syntax check and a missing-migration check. It needs no repository secrets. Name the apps as above: `test_upload.py` at the top level is a manual script, not a test, and it fails when discovered.

The browser tests used during development run in real Chrome against a local server, and they aren't in the repository yet.

### How the editor code is organized

`app.js` holds the shared editor state: the workspace, open tabs and the Monaco editors. Self-contained areas live in their own modules and receive a `ctx` object from `app.js`. Its getters always return the current workspace and panels, so a module never holds a stale copy. To move another area out, add what it needs to `ctx` and follow `search.js`.

## Deploying

1. Run `python manage.py migrate codebmax`. This creates one new table and changes nothing else.
2. Run `collectstatic` as usual.
3. Set the GitHub variables if you want GitHub on.
4. Check the host's free disk space, because the vendored libraries add about 42 MB, plus compressed copies if WhiteNoise compression is turned on.
5. **For Python, add the sandbox address.** It costs nothing and uses no extra memory, because the same Django site answers it:
   1. In the alwaysdata admin, open **Web > Sites**, edit the Heros site, and add a second address that alwaysdata allows on the account. It must be a different host from the site itself, not a path on it.
      - **If the new address is a subdomain of the Heros address** (such as `preview.hero-s-ai.alwaysdata.net`), code in the sandbox could set cookies for Heros. Before turning Python on, rename the Heros cookies with the `__Host-` prefix, which subdomains can't set: `SESSION_COOKIE_NAME = "__Host-sessionid"` and `CSRF_COOKIE_NAME = "__Host-csrftoken"`. This needs HTTPS, which production already uses, and signs everyone out once.
      - An address that isn't a subdomain of the Heros address doesn't need this.
   2. Make sure HTTPS works on the new address (alwaysdata issues the certificate).
   3. Set `CODEBMAX_PREVIEW_ORIGIN=https://<the new address>` in the environment, and restart the site. Django adds the host to `ALLOWED_HOSTS` itself.
   4. Check that `https://<the new address>/` says "This address only works inside CodeBmax", then open CodeBmax and start the Python terminal.

   Until it's set, Python is off in production and the terminal says why. The Node terminal isn't affected.
