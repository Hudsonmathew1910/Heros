// A GitHub branch as a workspace. Files download when needed, and saved changes stay
// in this tab until the user commits them.
import { githubApi } from './github-api.js';
import { baseName, normalizePath } from './paths.js';
import { BaseWorkspace, compareEntries, notFound, WorkspaceError } from './workspace.js';

const MAX_CACHED_BYTES = 100 * 1024 * 1024;
const DEFAULT_MODE = '100644';

function base64ToBytes(encoded) {
  const binary = atob(encoded.replace(/\s/g, ''));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

export { base64ToBytes };

function sameBytes(a, b) {
  return a.length === b.length && a.every((value, index) => value === b[index]);
}

export class GitHubWorkspace extends BaseWorkspace {
  constructor({ owner, repo, branch, defaultBranch, canPush, tree }) {
    super();
    this.owner = owner;
    this.repo = repo;
    this.branch = branch;
    this.defaultBranch = defaultBranch;
    this.canPush = canPush;
    this.kind = 'github';
    this.savesToDisk = false;
    this.canRenameDirectories = true;
    this.maxTerminalFiles = 300; // Each file is a request, so keep the terminal copy small.
    this.searchIsLimited = true;
    this.changes = new Map(); // path > { bytes } or { sha }, plus mode, size and lastModified
    this.deleted = new Set();
    this.emptyDirectories = new Set();
    this.unselected = new Set(); // Changes left out of the next commit.
    this.conflicts = new Set(); // Changed here and on GitHub.
    this.cache = new Map(); // sha > bytes
    this.cachedBytes = 0;
    this.applyTree(tree);
  }

  get id() {
    return `github:${this.owner}/${this.repo}@${this.branch}`;
  }

  get name() {
    return `${this.repo} (${this.branch})`;
  }

  // The app sets this for other workspaces, but here it comes from the pending changes.
  get hasUnexportedChanges() {
    return this.changes.size > 0 || this.deleted.size > 0;
  }

  set hasUnexportedChanges(_) {}

  applyTree(tree) {
    this.headSha = tree.head_sha;
    this.truncated = tree.truncated;
    this.remote = new Map();
    this.hiddenCount = 0;
    tree.entries.forEach((entry) => {
      if (normalizePath(entry.path) === entry.path) this.remote.set(entry.path, entry);
      else this.hiddenCount += 1;
    });
  }

  // Loads the latest branch. Returns local changes whose files also changed on GitHub.
  async refresh() {
    const previous = this.remote;
    const tree = await githubApi.tree(this.owner, this.repo, this.branch);
    this.applyTree(tree);
    const conflicts = [...this.changes.keys(), ...this.deleted]
      .filter((path) => previous.get(path)?.sha !== this.remote.get(path)?.sha);
    conflicts.forEach((path) => this.conflicts.add(path));
    return conflicts;
  }

  // Keeps uncommitted changes, which is what a partial commit needs.
  async reloadBranch(branch) {
    const tree = await githubApi.tree(this.owner, this.repo, branch);
    this.branch = branch;
    this.applyTree(tree);
  }

  // Forgets changes that have reached GitHub.
  markCommitted(paths) {
    paths.forEach((path) => {
      this.changes.delete(path);
      this.deleted.delete(path);
      this.unselected.delete(path);
      this.conflicts.delete(path);
    });
    if (this.changes.size === 0 && this.deleted.size === 0) this.emptyDirectories.clear();
  }

  // Gives up one local change, leaving GitHub's version.
  dropChange(path) {
    this.markCommitted([path]);
  }

  setSelected(path, selected) {
    if (selected) this.unselected.delete(path);
    else this.unselected.add(path);
  }

  // The version on GitHub as text, or null for a file that isn't there.
  async remoteText(path) {
    const entry = this.remote.get(path);
    if (!entry) return null;
    return new TextDecoder('utf-8', { ignoreBOM: true }).decode(await this.#download(entry.sha));
  }

  clearChanges() {
    this.changes.clear();
    this.deleted.clear();
    this.emptyDirectories.clear();
    this.unselected.clear();
    this.conflicts.clear();
  }

  // Cheap to compute, and changes whenever anything the snapshot holds changes.
  changeFingerprint() {
    const changes = [];
    this.changes.forEach((change, path) => changes.push(`${path}:${change.lastModified}:${change.size}:${change.sha ?? ''}`));
    return [changes, [...this.deleted], [...this.unselected], [...this.conflicts], [...this.emptyDirectories]]
      .map((part) => part.join('\u0002'))
      .join('\u0001');
  }

  // What's needed to reopen this repository later.
  descriptor() {
    return {
      owner: this.owner,
      name: this.repo,
      branch: this.branch,
      default_branch: this.defaultBranch,
      can_push: this.canPush,
    };
  }

  snapshot() {
    const remoteShas = {};
    [...this.changes.keys(), ...this.deleted].forEach((path) => {
      remoteShas[path] = this.remote.get(path)?.sha ?? null;
    });
    return {
      changes: [...this.changes.entries()],
      deleted: [...this.deleted],
      emptyDirectories: [...this.emptyDirectories],
      unselected: [...this.unselected],
      conflicts: [...this.conflicts],
      remoteShas,
    };
  }

  // Puts saved changes back. Returns paths that also changed on GitHub in the meantime.
  restoreSnapshot(snapshot) {
    if (!snapshot) return [];
    this.changes = new Map(snapshot.changes);
    this.deleted = new Set(snapshot.deleted);
    this.emptyDirectories = new Set(snapshot.emptyDirectories);
    this.unselected = new Set(snapshot.unselected ?? []);
    this.conflicts = new Set(snapshot.conflicts ?? []);
    const conflicts = Object.entries(snapshot.remoteShas)
      .filter(([path, sha]) => (this.remote.get(path)?.sha ?? null) !== sha)
      .map(([path]) => path);
    conflicts.forEach((path) => this.conflicts.add(path));
    return conflicts;
  }

  #allPaths() {
    const paths = new Set(this.changes.keys());
    this.remote.forEach((_, path) => {
      if (!this.deleted.has(path)) paths.add(path);
    });
    return paths;
  }

  async list(directory = '') {
    const prefix = directory ? `${directory}/` : '';
    const entries = new Map();
    const add = (path, kind) => {
      if (!path.startsWith(prefix)) return;
      const rest = path.slice(prefix.length);
      if (!rest) return;
      const slash = rest.indexOf('/');
      const name = slash === -1 ? rest : rest.slice(0, slash);
      entries.set(name, { name, kind: slash === -1 ? kind : 'directory', path: prefix + name });
    };
    this.emptyDirectories.forEach((path) => add(path, 'directory'));
    this.#allPaths().forEach((path) => add(path, 'file'));
    return [...entries.values()].sort(compareEntries);
  }

  async stat(path) {
    const change = this.changes.get(path);
    if (change) return { size: change.size, lastModified: change.lastModified };
    const remote = this.deleted.has(path) ? null : this.remote.get(path);
    if (!remote) throw notFound(path);
    return { size: remote.size ?? 0, lastModified: 0 };
  }

  #remember(sha, bytes) {
    if (this.cache.has(sha)) return;
    // A Map keeps insertion order, so the oldest files leave first.
    while (this.cachedBytes + bytes.length > MAX_CACHED_BYTES && this.cache.size > 0) {
      const [oldest, value] = this.cache.entries().next().value;
      this.cache.delete(oldest);
      this.cachedBytes -= value.length;
    }
    this.cache.set(sha, bytes);
    this.cachedBytes += bytes.length;
  }

  async #download(sha) {
    const cached = this.cache.get(sha);
    if (cached) return cached;
    const { content } = await githubApi.blob(this.owner, this.repo, sha);
    const bytes = base64ToBytes(content);
    this.#remember(sha, bytes);
    return bytes;
  }

  async read(path) {
    const details = await this.stat(path);
    const change = this.changes.get(path);
    const bytes = change?.bytes ?? await this.#download(change?.sha ?? this.remote.get(path).sha);
    return { bytes, lastModified: details.lastModified, size: bytes.length };
  }

  async write(path, bytes) {
    const clean = normalizePath(path);
    if (!clean) throw new WorkspaceError("That path isn't valid.");
    const remote = this.remote.get(clean);
    const previous = this.changes.get(clean);
    // Undoing an edit by hand shouldn't leave a change to commit.
    const original = remote ? this.cache.get(remote.sha) : null;
    if (original && !this.deleted.has(clean) && sameBytes(original, bytes)) {
      this.changes.delete(clean);
      return { lastModified: 0 };
    }
    const lastModified = Date.now();
    this.changes.set(clean, {
      bytes,
      size: bytes.length,
      mode: previous?.mode ?? remote?.mode ?? DEFAULT_MODE,
      lastModified,
    });
    this.deleted.delete(clean);
    return { lastModified };
  }

  async exists(path) {
    if (this.emptyDirectories.has(path)) return true;
    const prefix = `${path}/`;
    for (const candidate of this.#allPaths()) {
      if (candidate === path || candidate.startsWith(prefix)) return true;
    }
    return false;
  }

  async createFile(path) {
    if (await this.exists(path)) throw new WorkspaceError('Something with that name already exists.');
    await this.write(path, new Uint8Array());
  }

  async createDirectory(path) {
    const clean = normalizePath(path);
    if (!clean) throw new WorkspaceError("That path isn't valid.");
    if (await this.exists(clean)) throw new WorkspaceError('Something with that name already exists.');
    this.emptyDirectories.add(clean);
  }

  #moveFile(path, target) {
    const change = this.changes.get(path);
    const remote = this.remote.get(path);
    const lastModified = Date.now();
    if (change) {
      this.changes.set(target, { ...change, lastModified });
      this.changes.delete(path);
    } else {
      // An untouched file keeps its GitHub content, so it doesn't need downloading.
      this.changes.set(target, { sha: remote.sha, size: remote.size ?? 0, mode: remote.mode, lastModified });
    }
    if (remote) this.deleted.add(path);
    this.deleted.delete(target);
  }

  async rename(path, newPath, kind) {
    const target = normalizePath(newPath);
    if (!target) throw new WorkspaceError("That path isn't valid.");
    if (await this.exists(target)) throw new WorkspaceError('Something with that name already exists.');
    if (kind === 'file') {
      this.#moveFile(path, target);
      return;
    }
    const prefix = `${path}/`;
    [...this.#allPaths()]
      .filter((item) => item.startsWith(prefix))
      .forEach((item) => this.#moveFile(item, target + item.slice(path.length)));
    [...this.emptyDirectories].forEach((item) => {
      if (item === path || item.startsWith(prefix)) {
        this.emptyDirectories.delete(item);
        this.emptyDirectories.add(target + item.slice(path.length));
      }
    });
  }

  async remove(path, kind) {
    const prefix = `${path}/`;
    const targets = kind === 'file' ? [path] : [...this.#allPaths()].filter((item) => item.startsWith(prefix));
    targets.forEach((item) => {
      this.changes.delete(item);
      if (this.remote.has(item)) this.deleted.add(item);
    });
    [...this.emptyDirectories].forEach((item) => {
      if (item === path || item.startsWith(prefix)) this.emptyDirectories.delete(item);
    });
  }

  // Only files already in this tab are searched, so a search doesn't download the repo.
  searchablePaths() {
    const paths = new Set(this.changes.keys());
    this.remote.forEach((entry, path) => {
      if (!this.deleted.has(path) && this.cache.has(entry.sha)) paths.add(path);
    });
    return [...paths].sort((a, b) => a.localeCompare(b));
  }

  // ZIP export covers pending changes, because the rest is already on GitHub.
  exportablePaths() {
    return [...this.changes.keys()].sort((a, b) => a.localeCompare(b));
  }

  listChanges() {
    const changes = [...this.changes.keys()].map((path) => ({
      path,
      status: this.remote.has(path) && !this.deleted.has(path) ? 'Modified' : 'Added',
      selected: !this.unselected.has(path),
      conflict: this.conflicts.has(path),
    }));
    this.deleted.forEach((path) => {
      if (!this.changes.has(path)) {
        changes.push({ path, status: 'Deleted', selected: !this.unselected.has(path), conflict: this.conflicts.has(path) });
      }
    });
    return changes.sort((a, b) => a.path.localeCompare(b.path));
  }

  commitPayload() {
    const decoder = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });
    const files = [...this.changes.entries()].filter(([path]) => !this.unselected.has(path)).map(([path, change]) => {
      const mode = change.mode ?? DEFAULT_MODE;
      if (change.sha) return { path, mode, sha: change.sha };
      try {
        return { path, mode, content: decoder.decode(change.bytes) };
      } catch (error) {
        throw new WorkspaceError(`${baseName(path)} isn't UTF-8 text, so it can't be committed from here.`);
      }
    });
    const deletes = [...this.deleted].filter((path) => !this.changes.has(path) && !this.unselected.has(path));
    return { files, deletes };
  }
}
