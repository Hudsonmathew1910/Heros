// Opening local folders and files, and uploads for browsers without folder access.
import { LIMITS, SKIPPED_DIRECTORIES } from './config.js';
import { baseName, joinPath, normalizePath, parentPath } from './paths.js';
import { byId, toast } from './ui.js';
import {
  FolderWorkspace, MemoryWorkspace, supportsFilePicker, supportsFolderAccess, WorkspaceError,
} from './workspace.js';

const countFiles = (count) => `${count} ${count === 1 ? 'file' : 'files'}`;

function uniquePath(target, path) {
  if (!target.files.has(path)) return path;
  const name = baseName(path);
  const dot = name.lastIndexOf('.');
  const stem = dot > 0 ? name.slice(0, dot) : name;
  const extension = dot > 0 ? name.slice(dot) : '';
  for (let copy = 2; ; copy += 1) {
    const candidate = joinPath(parentPath(path), `${stem} (${copy})${extension}`);
    if (!target.files.has(candidate)) return candidate;
  }
}

function checkUploadSize(files) {
  const total = files.reduce((sum, file) => sum + file.size, 0);
  if (files.length > LIMITS.maxUploadFiles) {
    throw new WorkspaceError(`Upload up to ${LIMITS.maxUploadFiles.toLocaleString()} files at a time.`);
  }
  if (total > LIMITS.maxUploadBytes) {
    throw new WorkspaceError('Upload up to 200 MB at a time.');
  }
}

// ctx: { storage, workspace, explorer, guard, switchWorkspace, openFile }
export function createOpening(ctx) {
  async function renderReopenButton() {
    const button = byId('reopenFolderBtn');
    const handle = supportsFolderAccess ? await ctx.storage.getLastFolder() : null;
    button.hidden = !handle;
    if (handle) button.textContent = `Reopen ${handle.name}`;
  }

  // Individually opened files need a memory workspace to live in.
  async function memoryWorkspaceForFiles() {
    if (ctx.workspace.kind === 'memory') return ctx.workspace;
    const next = new MemoryWorkspace('Opened files', 'opened-files');
    return (await ctx.switchWorkspace(next)) ? next : null;
  }

  async function handleFileUpload(event) {
    const files = [...event.target.files];
    event.target.value = '';
    if (files.length === 0) return;
    checkUploadSize(files);
    const target = await memoryWorkspaceForFiles();
    if (!target) return;
    const paths = [];
    let skipped = 0;
    for (const file of files) {
      const path = uniquePath(target, file.name);
      if (target.addFile(path, { file })) paths.push(path);
      else skipped += 1;
    }
    await ctx.explorer.refresh();
    if (skipped > 0) toast(`Skipped ${countFiles(skipped)} with names that aren't valid.`, 'warning');
    if (paths.length > 0) await ctx.openFile(paths[0]);
  }

  async function handleFolderUpload(event) {
    const all = [...event.target.files];
    event.target.value = '';
    if (all.length === 0) return;

    const entries = [];
    let skipped = 0;
    let invalid = 0;
    for (const file of all) {
      const segments = file.webkitRelativePath.split('/').slice(1);
      if (segments.some((segment) => SKIPPED_DIRECTORIES.has(segment))) {
        skipped += 1;
      } else {
        const path = normalizePath(segments.join('/'));
        if (path) entries.push({ path, file });
        else invalid += 1;
      }
    }
    checkUploadSize(entries.map((entry) => entry.file));

    const folderName = all[0].webkitRelativePath.split('/')[0] || 'Upload';
    const next = new MemoryWorkspace(folderName, `upload:${folderName}`);
    entries.forEach(({ path, file }) => next.addFile(path, { file }));
    if (!(await ctx.switchWorkspace(next))) return;
    if (skipped > 0) toast(`Skipped ${countFiles(skipped)} in folders like node_modules and .git.`);
    if (invalid > 0) toast(`Skipped ${countFiles(invalid)} with names that aren't valid.`, 'warning');
  }

  return {
    renderReopenButton,

    async openFolder() {
      if (!supportsFolderAccess) {
        byId('uploadFolderInput').click();
        return;
      }
      const handle = await window.showDirectoryPicker({ mode: 'readwrite' });
      if (await ctx.switchWorkspace(new FolderWorkspace(handle))) {
        await ctx.storage.saveLastFolder(handle);
        await renderReopenButton();
      }
    },

    async reopenFolder() {
      const handle = await ctx.storage.getLastFolder();
      if (!handle) return;
      const candidate = new FolderWorkspace(handle);
      if (!(await candidate.ensurePermission())) {
        toast('The browser needs your permission to open this folder.', 'error');
        return;
      }
      await ctx.switchWorkspace(candidate);
    },

    async openFiles() {
      if (!supportsFilePicker) {
        byId('uploadFilesInput').click();
        return;
      }
      const handles = await window.showOpenFilePicker({ multiple: true });
      const target = await memoryWorkspaceForFiles();
      if (!target) return;
      const paths = [];
      for (const handle of handles) {
        const path = uniquePath(target, handle.name);
        const file = await handle.getFile();
        if (target.addFile(path, { file }, handle)) paths.push(path);
      }
      await ctx.explorer.refresh();
      if (paths.length > 0) await ctx.openFile(paths[0]);
    },

    attach() {
      byId('uploadFilesInput').addEventListener('change', (event) => ctx.guard(() => handleFileUpload(event)));
      byId('uploadFolderInput').addEventListener('change', (event) => ctx.guard(() => handleFolderUpload(event)));
    },
  };
}
