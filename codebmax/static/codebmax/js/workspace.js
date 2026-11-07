// Two kinds of workspace share one interface:
//   FolderWorkspace reads and writes a local folder through the File System Access API.
//   MemoryWorkspace holds scratch files, uploads and individually opened files.
import { LIMITS, SKIPPED_DIRECTORIES } from './config.js';
import { baseName, joinPath, normalizePath, parentPath } from './paths.js';

export const supportsFolderAccess = typeof window.showDirectoryPicker === 'function';
export const supportsFilePicker = typeof window.showOpenFilePicker === 'function';

export class WorkspaceError extends Error {
  constructor(message) {
    super(message);
    this.name = 'WorkspaceError';
  }
}

export function notFound(path) {
  return new DOMException(`${path} was not found`, 'NotFoundError');
}

export function compareEntries(a, b) {
  if (a.kind !== b.kind) return a.kind === 'directory' ? -1 : 1;
  return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });
}

export class BaseWorkspace {
  // Yields every file path except skipped folders, up to the listing limit.
  async listAllFiles() {
    const files = [];
    const pending = [''];
    while (pending.length > 0 && files.length < LIMITS.maxListedFiles) {
      const directory = pending.pop();
      let entries;
      try {
        entries = await this.list(directory);
      } catch (error) {
        continue; // A folder that can't be read shouldn't stop the whole listing.
      }
      for (const entry of entries) {
        if (entry.kind === 'directory') {
          if (!SKIPPED_DIRECTORIES.has(entry.name)) pending.push(entry.path);
        } else if (files.length < LIMITS.maxListedFiles) {
          files.push(entry.path);
        }
      }
    }
    return files.sort((a, b) => a.localeCompare(b));
  }
}

export class FolderWorkspace extends BaseWorkspace {
  constructor(rootHandle) {
    super();
    this.root = rootHandle;
    this.name = rootHandle.name;
    this.id = `folder:${rootHandle.name}`;
    this.kind = 'folder';
    this.savesToDisk = true;
    this.canRenameDirectories = false;
  }

  async ensurePermission() {
    const options = { mode: 'readwrite' };
    if ((await this.root.queryPermission(options)) === 'granted') return true;
    return (await this.root.requestPermission(options)) === 'granted';
  }

  async #directoryHandle(path, create = false) {
    let handle = this.root;
    if (!path) return handle;
    for (const segment of path.split('/')) {
      handle = await handle.getDirectoryHandle(segment, { create });
    }
    return handle;
  }

  #checked(path) {
    const clean = normalizePath(path);
    if (!clean) throw new WorkspaceError("That path isn't valid.");
    return clean;
  }

  async #fileHandle(path, create = false) {
    const clean = this.#checked(path);
    const directory = await this.#directoryHandle(parentPath(clean), create);
    return directory.getFileHandle(baseName(clean), { create });
  }

  async list(directory = '') {
    const handle = await this.#directoryHandle(directory);
    const entries = [];
    for await (const [name, child] of handle.entries()) {
      if (normalizePath(name) === null) continue;
      entries.push({ name, kind: child.kind, path: joinPath(directory, name) });
    }
    return entries.sort(compareEntries);
  }

  async stat(path) {
    const file = await (await this.#fileHandle(path)).getFile();
    return { size: file.size, lastModified: file.lastModified };
  }

  async read(path) {
    const file = await (await this.#fileHandle(path)).getFile();
    return { bytes: new Uint8Array(await file.arrayBuffer()), lastModified: file.lastModified, size: file.size };
  }

  async write(path, bytes) {
    const handle = await this.#fileHandle(path, true);
    // createWritable writes to a temporary file, and the original changes only on close.
    const writable = await handle.createWritable();
    try {
      await writable.write(bytes);
      await writable.close();
    } catch (error) {
      try {
        await writable.abort();
      } catch (abortError) {
        // The write already failed, so report that error instead.
      }
      throw error;
    }
    const file = await handle.getFile();
    return { lastModified: file.lastModified };
  }

  async exists(path) {
    const clean = this.#checked(path);
    const parent = await this.#directoryHandle(parentPath(clean)).catch(() => null);
    if (!parent) return false;
    for await (const name of parent.keys()) {
      if (name === baseName(clean)) return true;
    }
    return false;
  }

  async createFile(path) {
    if (await this.exists(path)) throw new WorkspaceError('Something with that name already exists.');
    await this.#fileHandle(path, true);
  }

  async createDirectory(path) {
    const clean = this.#checked(path);
    if (await this.exists(clean)) throw new WorkspaceError('Something with that name already exists.');
    await this.#directoryHandle(clean, true);
  }

  // Browsers have no general rename, so this copies, checks the copy, then removes the original.
  async rename(path, newPath, kind) {
    if (kind === 'directory') throw new WorkspaceError("Browsers can't safely rename folders on disk.");
    const source = this.#checked(path);
    const target = this.#checked(newPath);
    if (await this.exists(target)) throw new WorkspaceError('Something with that name already exists.');
    const { bytes } = await this.read(source);
    await this.write(target, bytes);
    const copied = await this.stat(target);
    if (copied.size !== bytes.length) {
      throw new WorkspaceError('The renamed copy did not match, so the original file was kept.');
    }
    await this.remove(source, 'file');
  }

  async remove(path, kind) {
    const clean = this.#checked(path);
    const parent = await this.#directoryHandle(parentPath(clean));
    await parent.removeEntry(baseName(clean), { recursive: kind === 'directory' });
  }
}

export class MemoryWorkspace extends BaseWorkspace {
  constructor(name = 'Scratch', id = 'scratch') {
    super();
    this.name = name;
    this.id = id;
    this.kind = 'memory';
    this.savesToDisk = false;
    this.canRenameDirectories = true;
    this.files = new Map(); // path > { file | bytes, handle, lastModified }
    this.directories = new Set();
  }

  #addParents(path) {
    let parent = parentPath(path);
    while (parent) {
      this.directories.add(parent);
      parent = parentPath(parent);
    }
  }

  addFile(path, source, handle = null) {
    const clean = normalizePath(path);
    if (!clean) return false;
    this.files.set(clean, {
      ...source,
      handle,
      lastModified: source.file ? source.file.lastModified : Date.now(),
    });
    this.#addParents(clean);
    return true;
  }

  // True when a saved file also reaches the disk through a granted file handle.
  writesToDisk(path) {
    return Boolean(this.files.get(path)?.handle);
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
      const entryKind = slash === -1 ? kind : 'directory';
      entries.set(name, { name, kind: entryKind, path: prefix + name });
    };
    this.directories.forEach((path) => add(path, 'directory'));
    this.files.forEach((_, path) => add(path, 'file'));
    return [...entries.values()].sort(compareEntries);
  }

  #entry(path) {
    const entry = this.files.get(path);
    if (!entry) throw notFound(path);
    return entry;
  }

  async stat(path) {
    const entry = this.#entry(path);
    if (entry.handle) {
      const file = await entry.handle.getFile();
      return { size: file.size, lastModified: file.lastModified };
    }
    return { size: entry.file ? entry.file.size : entry.bytes.length, lastModified: entry.lastModified };
  }

  async read(path) {
    const entry = this.#entry(path);
    if (entry.handle) {
      const file = await entry.handle.getFile();
      return { bytes: new Uint8Array(await file.arrayBuffer()), lastModified: file.lastModified, size: file.size };
    }
    const bytes = entry.file ? new Uint8Array(await entry.file.arrayBuffer()) : entry.bytes;
    return { bytes, lastModified: entry.lastModified, size: bytes.length };
  }

  async write(path, bytes) {
    const clean = normalizePath(path);
    if (!clean) throw new WorkspaceError("That path isn't valid.");
    const existing = this.files.get(clean);
    let lastModified = Date.now();
    if (existing?.handle) {
      const options = { mode: 'readwrite' };
      if ((await existing.handle.queryPermission(options)) !== 'granted'
        && (await existing.handle.requestPermission(options)) !== 'granted') {
        throw new DOMException('Permission was not granted', 'NotAllowedError');
      }
      const writable = await existing.handle.createWritable();
      try {
        await writable.write(bytes);
        await writable.close();
      } catch (error) {
        try {
          await writable.abort();
        } catch (abortError) {
          // The write already failed, so report that error instead.
        }
        throw error;
      }
      lastModified = (await existing.handle.getFile()).lastModified;
    }
    this.files.set(clean, { bytes, handle: existing?.handle ?? null, lastModified });
    this.#addParents(clean);
    return { lastModified };
  }

  async exists(path) {
    return this.files.has(path) || this.directories.has(path);
  }

  async createFile(path) {
    if (await this.exists(path)) throw new WorkspaceError('Something with that name already exists.');
    if (!this.addFile(path, { bytes: new Uint8Array() })) throw new WorkspaceError("That path isn't valid.");
  }

  async createDirectory(path) {
    const clean = normalizePath(path);
    if (!clean) throw new WorkspaceError("That path isn't valid.");
    if (await this.exists(clean)) throw new WorkspaceError('Something with that name already exists.');
    this.directories.add(clean);
    this.#addParents(clean);
  }

  async rename(path, newPath, kind) {
    const target = normalizePath(newPath);
    if (!target) throw new WorkspaceError("That path isn't valid.");
    if (await this.exists(target)) throw new WorkspaceError('Something with that name already exists.');
    if (kind === 'file') {
      const entry = this.#entry(path);
      this.files.delete(path);
      this.files.set(target, entry);
      this.#addParents(target);
      return;
    }
    const prefix = `${path}/`;
    for (const key of [...this.files.keys()]) {
      if (key.startsWith(prefix)) {
        const entry = this.files.get(key);
        this.files.delete(key);
        this.files.set(target + key.slice(path.length), entry);
      }
    }
    for (const key of [...this.directories]) {
      if (key === path || key.startsWith(prefix)) {
        this.directories.delete(key);
        this.directories.add(target + key.slice(path.length));
      }
    }
    this.#addParents(target);
  }

  // Only removes the workspace's copy. Files opened through a handle stay on disk.
  async remove(path, kind) {
    if (kind === 'file') {
      this.files.delete(path);
      return;
    }
    const prefix = `${path}/`;
    for (const key of [...this.files.keys()]) {
      if (key.startsWith(prefix)) this.files.delete(key);
    }
    for (const key of [...this.directories]) {
      if (key === path || key.startsWith(prefix)) this.directories.delete(key);
    }
  }
}
