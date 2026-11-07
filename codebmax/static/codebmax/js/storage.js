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
      const request = indexedDB.open(this.databaseName, 2);
      request.onupgradeneeded = (event) => {
        const { result } = request;
        if (event.oldVersion < 1) {
          result.createObjectStore(DRAFTS);
          result.createObjectStore(META);
        }
        if (event.oldVersion < 2) result.createObjectStore(WORKSPACES);
      };
      this.database = await promisify(request);
      await this.#pruneDrafts();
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
