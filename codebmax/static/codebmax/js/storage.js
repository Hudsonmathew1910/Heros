// Browser storage for drafts and the last opened folder. The database name includes
// a per-user scope, so accounts on a shared browser don't see each other's drafts.
// Storage can be missing (private windows, blocked site data), so every call fails
// quietly and the editor keeps working without recovery.
import { LIMITS } from './config.js';

const DRAFTS = 'drafts';
const META = 'meta';
const WORKSPACES = 'workspaces';
const LAST_FOLDER = 'last-folder';
const SESSION = 'session';
const RECENTS = 'recents';
const LEDGER = 'ledger';
const HISTORY = 'history'; // Replaced by the two stores below.
const VERSIONS = 'versions'; // Small records: path, label, time, size and hash.
const VERSION_TEXT = 'versionText'; // The full text, read only when a version is opened.

// Resolves when a transaction has finished writing.
function finished(transaction) {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error);
    transaction.onabort = () => reject(transaction.error);
  });
}

async function digest(text) {
  if (!globalThis.crypto?.subtle) return null;
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(hash)].map((value) => value.toString(16).padStart(2, '0')).join('');
}

function promisify(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export class EditorStorage {
  constructor(scope) {
    this.databaseName = `codebmax-${scope}`;
    this.database = null;
  }

  async open() {
    try {
      const request = indexedDB.open(this.databaseName, 4);
      request.onupgradeneeded = (event) => {
        const { result } = request;
        if (event.oldVersion < 1) {
          result.createObjectStore(DRAFTS);
          result.createObjectStore(META);
        }
        if (event.oldVersion < 2) result.createObjectStore(WORKSPACES);
        if (event.oldVersion < 4) {
          // The first Rewind format kept full text in every record and was never released.
          if (result.objectStoreNames.contains(HISTORY)) result.deleteObjectStore(HISTORY);
          const versions = result.createObjectStore(VERSIONS, { keyPath: 'id', autoIncrement: true });
          versions.createIndex('byWorkspace', 'workspaceId');
          versions.createIndex('byFile', ['workspaceId', 'path']);
          result.createObjectStore(VERSION_TEXT);
        }
      };
      this.database = await promisify(request);
      await this.#pruneDrafts();
      await this.#pruneHistory();
    } catch (error) {
      this.database = null;
    }
  }

  get available() {
    return this.database !== null;
  }

  #store(name, mode = 'readonly') {
    return this.database.transaction(name, mode).objectStore(name);
  }

  async #safely(action, fallback) {
    if (!this.database) return fallback;
    try {
      return await action();
    } catch (error) {
      return fallback;
    }
  }

  #draftKey(workspaceId, path) {
    return `${workspaceId}\u0000${path}`;
  }

  async saveDraft(workspaceId, path, text, baseModified) {
    if (text.length > LIMITS.maxDraftBytes) return false;
    return this.#safely(async () => {
      const record = { workspaceId, path, text, baseModified, savedAt: Date.now() };
      await promisify(this.#store(DRAFTS, 'readwrite').put(record, this.#draftKey(workspaceId, path)));
      return true;
    }, false);
  }

  getDraft(workspaceId, path) {
    return this.#safely(() => promisify(this.#store(DRAFTS).get(this.#draftKey(workspaceId, path))), undefined);
  }

  deleteDraft(workspaceId, path) {
    return this.#safely(() => promisify(this.#store(DRAFTS, 'readwrite').delete(this.#draftKey(workspaceId, path))), undefined);
  }

  async draftsFor(workspaceId) {
    const all = await this.#safely(() => promisify(this.#store(DRAFTS).getAll()), []);
    return all.filter((draft) => draft.workspaceId === workspaceId);
  }

  async #pruneDrafts() {
    const keys = await promisify(this.#store(DRAFTS).getAllKeys());
    const values = await promisify(this.#store(DRAFTS).getAll());
    const oldest = Date.now() - LIMITS.draftMaxAgeMs;
    const expired = keys.filter((_, index) => values[index].savedAt < oldest);
    if (expired.length === 0) return;
    const store = this.#store(DRAFTS, 'readwrite');
    await Promise.all(expired.map((key) => promisify(store.delete(key))));
  }

  saveLastFolder(handle) {
    return this.#safely(() => promisify(this.#store(META, 'readwrite').put(handle, LAST_FOLDER)), undefined);
  }

  getLastFolder() {
    return this.#safely(() => promisify(this.#store(META).get(LAST_FOLDER)), undefined);
  }

  // ── Rewind ──

  #deleteVersions(ids) {
    if (ids.length === 0) return Promise.resolve();
    const transaction = this.database.transaction([VERSIONS, VERSION_TEXT], 'readwrite');
    ids.forEach((id) => {
      transaction.objectStore(VERSIONS).delete(id);
      transaction.objectStore(VERSION_TEXT).delete(id);
    });
    return finished(transaction);
  }

  // Drops versions older than the limit, then the oldest ones while the total is too large.
  async #pruneHistory() {
    const all = await promisify(this.#store(VERSIONS).getAll());
    all.sort((a, b) => a.savedAt - b.savedAt);
    const oldest = Date.now() - LIMITS.historyMaxAgeMs;
    let total = all.reduce((sum, item) => sum + item.size, 0);
    const doomed = [];
    for (const item of all) {
      if (item.savedAt >= oldest && total <= LIMITS.maxHistoryTotalBytes) break;
      doomed.push(item.id);
      total -= item.size;
    }
    await this.#deleteVersions(doomed);
  }

  // Keeps a version of a file. Identical versions in a row are skipped, by comparing
  // hashes, so a save never has to read old file contents.
  async addHistory(workspaceId, path, text, label) {
    if (text.length > LIMITS.maxHistoryBytes) return false;
    const hash = await digest(text);
    return this.#safely(async () => {
      const versions = await promisify(this.#store(VERSIONS).index('byFile').getAll([workspaceId, path]));
      versions.sort((a, b) => a.savedAt - b.savedAt);
      const last = versions.at(-1);
      if (last && (hash ? last.hash === hash : (await this.getVersionText(last.id)) === text)) return false;

      const transaction = this.database.transaction([VERSIONS, VERSION_TEXT], 'readwrite');
      const record = {
        workspaceId, path, label, hash, savedAt: Date.now(), size: text.length, lines: text.split('\n').length,
      };
      const request = transaction.objectStore(VERSIONS).add(record);
      request.onsuccess = () => transaction.objectStore(VERSION_TEXT).put(text, request.result);
      const extra = versions.length + 1 - LIMITS.maxHistoryPerFile;
      versions.slice(0, Math.max(extra, 0)).forEach((item) => {
        transaction.objectStore(VERSIONS).delete(item.id);
        transaction.objectStore(VERSION_TEXT).delete(item.id);
      });
      await finished(transaction);
      return true;
    }, false);
  }

  // Version details without their text, which is what lists need.
  historyForWorkspace(workspaceId) {
    return this.#safely(() => promisify(this.#store(VERSIONS).index('byWorkspace').getAll(workspaceId)), []);
  }

  getVersionText(id) {
    return this.#safely(() => promisify(this.#store(VERSION_TEXT).get(id)), undefined).then((text) => text ?? null);
  }

  // ── Recent projects and the privacy ledger ──

  getRecents() {
    return this.#safely(() => promisify(this.#store(META).get(RECENTS)), undefined).then((value) => value ?? []);
  }

  saveRecents(recents) {
    return this.#safely(() => promisify(this.#store(META, 'readwrite').put(recents, RECENTS)), undefined);
  }

  getLedger() {
    return this.#safely(() => promisify(this.#store(META).get(LEDGER)), undefined);
  }

  saveLedger(entries) {
    return this.#safely(() => promisify(this.#store(META, 'readwrite').put(entries, LEDGER)), undefined);
  }

  // Environment variables for one project's terminal.
  getEnv(workspaceId) {
    return this.#safely(() => promisify(this.#store(META).get(`env:${workspaceId}`)), undefined).then((value) => value ?? '');
  }

  saveEnv(workspaceId, text) {
    return this.#safely(() => promisify(this.#store(META, 'readwrite').put(text, `env:${workspaceId}`)), undefined);
  }

  // Which workspace to return to next time.
  saveSession(session) {
    return this.#safely(() => promisify(this.#store(META, 'readwrite').put(session, SESSION)), undefined);
  }

  getSession() {
    return this.#safely(() => promisify(this.#store(META).get(SESSION)), undefined);
  }

  // Per workspace: open tabs, cursor, expanded folders and uncommitted GitHub changes.
  saveWorkspaceState(workspaceId, state) {
    return this.#safely(async () => {
      await promisify(this.#store(WORKSPACES, 'readwrite').put(state, workspaceId));
      return true;
    }, false);
  }

  getWorkspaceState(workspaceId) {
    return this.#safely(() => promisify(this.#store(WORKSPACES).get(workspaceId)), undefined);
  }
}

// For small preferences such as panel state. localStorage can throw when blocked.
export const preferences = {
  get(key, fallback) {
    try {
      const value = localStorage.getItem(`codebmax.${key}`);
      return value === null ? fallback : value;
    } catch (error) {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(`codebmax.${key}`, String(value));
    } catch (error) {
      // The preference simply won't persist.
    }
  },
};
