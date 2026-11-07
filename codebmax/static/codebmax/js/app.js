// CodeBmax editor. Coordinates the workspace, tabs, saving, search and shortcuts.
import { setupAgentPanel } from './agent.js';
import { LIMITS, SKIPPED_DIRECTORIES } from './config.js';
import { Explorer } from './explorer.js';
import { GitHubApiError } from './github-api.js';
import { GitHubPanel } from './github-panel.js';
import { loadMonaco, monacoThemeFor } from './monaco-loader.js';
import { PreviewPanel } from './preview.js';
import { baseName, joinPath, normalizePath, parentPath, validateName } from './paths.js';
import { EditorStorage, preferences } from './storage.js';
import { TerminalPanel } from './terminal.js';
import { decodeFile, encodeFile, UnsupportedFileError } from './text.js';
import {
  byId, confirmDialog, createElement, describeError, downloadBlob, isCancelled, promptDialog, showDialog, toast,
} from './ui.js';
import {
  FolderWorkspace, MemoryWorkspace, supportsFilePicker, supportsFolderAccess, WorkspaceError,
} from './workspace.js';
import { createZip } from './zip.js';

const SCRATCH_ID = 'scratch';
const appRoot = byId('cbApp');
const storage = new EditorStorage(appRoot.dataset.storageScope);

let monaco = null;
let editor = null;
let workspace = new MemoryWorkspace();
let tabs = [];
let activeTab = null;
let agentPanel = null;
let terminal = null;
let githubPanel = null;
let previewPanel = null;
const opening = new Map();
let externalCheckRunning = false;

const isScratch = () => workspace.id === SCRATCH_ID;
const isDirty = (tab) => tab.model.getAlternativeVersionId() !== tab.savedVersion;
const reachesDisk = (path) => workspace.savesToDisk || Boolean(workspace.writesToDisk?.(path));
const tabFor = (path) => tabs.find((tab) => tab.path === path);
const isInside = (path, directory) => path === directory || path.startsWith(`${directory}/`);
const countFiles = (count) => `${count} ${count === 1 ? 'file' : 'files'}`;
const isPhoneWidth = () => window.innerWidth <= 640;

// Runs an action and turns any failure into a message. A cancelled picker isn't a failure.
async function guard(action) {
  try {
    return await action();
  } catch (error) {
    if (isCancelled(error)) return undefined;
    // Refusals such as a binary file are expected, so only log real failures.
    if (!(error instanceof UnsupportedFileError || error instanceof WorkspaceError || error instanceof GitHubApiError)) {
      console.error('CodeBmax action failed', error);
    }
    toast(describeError(error), 'error');
    return undefined;
  }
}

// ── Rendering ────────────────────────────────────────────────────────────────

function renderTabs() {
  const container = byId('tabs');
  container.replaceChildren(...tabs.map((tab) => {
    const dirty = isDirty(tab);
    const name = baseName(tab.path);
    const element = createElement('div', {
      className: `cb-tab${tab === activeTab ? ' is-active' : ''}${dirty ? ' is-dirty' : ''}`,
      attributes: {
        role: 'tab',
        tabindex: tab === activeTab ? '0' : '-1',
        title: tab.path,
        'aria-selected': String(tab === activeTab),
        'aria-label': dirty ? `${name}, unsaved changes` : name,
      },
    });
    const close = createElement('button', {
      className: 'cb-tab-close',
      text: '×',
      attributes: { type: 'button', tabindex: '-1', 'aria-label': `Close ${name}` },
    });
    close.addEventListener('click', (event) => {
      event.stopPropagation();
      guard(() => closeTab(tab));
    });
    element.append(createElement('span', { className: 'cb-tab-name', text: name }), close);
    element.addEventListener('click', () => activateTab(tab));
    element.addEventListener('auxclick', (event) => {
      if (event.button === 1) guard(() => closeTab(tab));
    });
    element.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') activateTab(tab);
      if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
        const step = event.key === 'ArrowRight' ? 1 : -1;
        const next = tabs[(tabs.indexOf(tab) + step + tabs.length) % tabs.length];
        activateTab(next);
        container.querySelector('.cb-tab.is-active')?.focus();
      }
    });
    return element;
  }));
}

function renderStatus() {
  const locations = { folder: 'Saves to disk', github: 'Saves on commit' };
  byId('statusWorkspace').textContent = locations[workspace.kind] ?? 'Stored in this browser';
  byId('workspaceName').textContent = workspace.name;

  const position = editor?.getPosition();
  const hasFile = Boolean(activeTab && position);
  byId('statusPosition').textContent = hasFile ? `Ln ${position.lineNumber}, Col ${position.column}` : '';
  byId('statusLanguage').textContent = hasFile ? activeTab.model.getLanguageId() : '';
  byId('statusEol').textContent = hasFile ? (activeTab.model.getEOL() === '\r\n' ? 'CRLF' : 'LF') : '';
  byId('statusEncoding').textContent = hasFile ? (activeTab.bom ? 'UTF-8 with BOM' : 'UTF-8') : '';
}

const setSaveStatus = (message) => {
  byId('statusSave').textContent = message;
};

function renderPanels() {
  const hasTabs = tabs.length > 0;
  byId('editor').hidden = !hasTabs;
  byId('welcome').hidden = hasTabs;
  byId('tabBar').hidden = !hasTabs;
  renderTabs();
  renderStatus();
  scheduleSessionSave();
}

// ── Tabs ─────────────────────────────────────────────────────────────────────

function activateTab(tab, position = null) {
  if (!editor) return;
  if (activeTab && activeTab !== tab) activeTab.viewState = editor.saveViewState();
  activeTab = tab;
  renderPanels();
  if (!tab) {
    editor.setModel(null);
    explorer.select(null);
    return;
  }
  editor.setModel(tab.model);
  if (tab.viewState) editor.restoreViewState(tab.viewState);
  if (position) {
    editor.setPosition(position);
    editor.revealPositionInCenter(position);
  }
  editor.focus();
  explorer.select(tab.path);
  // On a phone the file list covers the editor, so get it out of the way.
  if (isPhoneWidth()) byId('workbench').classList.add('sidebar-hidden');
  renderStatus();
}

function replaceContent(tab, text) {
  tab.model.pushEditOperations(
    [],
    [{ range: tab.model.getFullModelRange(), text }],
    () => null,
  );
}

function scheduleDraft(tab) {
  window.clearTimeout(tab.draftTimer);
  tab.draftTimer = window.setTimeout(() => {
    guard(() => persistDraft(tab));
  }, LIMITS.draftDelayMs);
}

// Scratch files live only in drafts, so discarding edits restores the last saved
// text. Other workspaces still have the file, so the draft can simply go.
async function discardDraft(path) {
  if (!isScratch()) {
    await storage.deleteDraft(workspace.id, path);
    return;
  }
  const { bytes, lastModified } = await workspace.read(path);
  await storage.saveDraft(workspace.id, path, decodeFile(bytes).text, lastModified);
}

async function persistDraft(tab) {
  if (!tabs.includes(tab)) return;
  if (!isDirty(tab) && !isScratch()) {
    await storage.deleteDraft(workspace.id, tab.path);
    return;
  }
  const saved = await storage.saveDraft(workspace.id, tab.path, tab.model.getValue(), tab.lastModified);
  if (!saved && storage.available && !tab.warnedDraft) {
    tab.warnedDraft = true;
    toast(`${baseName(tab.path)} is too large for automatic recovery. Save it often.`, 'warning');
  }
}

function createTab(path, fileData, decoded) {
  const uri = monaco.Uri.from({ scheme: 'codebmax', path: `/${path}` });
  monaco.editor.getModel(uri)?.dispose();
  const model = monaco.editor.createModel(decoded.text, undefined, uri);
  // Monaco would use the OS default here, which spreads CRLF into repos from Windows.
  if (!decoded.text.includes('\n')) model.setEOL(monaco.editor.EndOfLineSequence.LF);
  const tab = {
    path,
    model,
    bom: decoded.bom,
    lastModified: fileData.lastModified,
    savedVersion: model.getAlternativeVersionId(),
    viewState: null,
    draftTimer: null,
    saving: false,
    warnedDraft: false,
  };
  model.onDidChangeContent(() => {
    renderTabs();
    scheduleDraft(tab);
  });
  return tab;
}

async function loadTab(path, targetWorkspace, restoring = false) {
  if (tabs.length >= LIMITS.maxOpenTabs) {
    throw new WorkspaceError(`You can have up to ${LIMITS.maxOpenTabs} files open. Close a tab first.`);
  }
  const details = await targetWorkspace.stat(path);
  if (details.size > LIMITS.maxEditableBytes) {
    throw new UnsupportedFileError('This file is larger than 5 MB, so it can\'t be opened in the editor.');
  }
  const fileData = await targetWorkspace.read(path);
  const decoded = decodeFile(fileData.bytes);
  const draft = await storage.getDraft(targetWorkspace.id, path);
  if (targetWorkspace !== workspace) return null; // The workspace changed while the file was loading.

  const tab = createTab(path, fileData, decoded);
  tabs.push(tab);

  if (draft && draft.text !== decoded.text && restoring && draft.baseModified === fileData.lastModified) {
    // Coming back to a session, with the file unchanged since the edit: just continue.
    replaceContent(tab, draft.text);
  } else if (draft && draft.text !== decoded.text) {
    const restore = await showDialog({
      title: 'Recover unsaved changes?',
      message: `${path} has unsaved changes from an earlier session.`,
      buttons: [
        { label: 'Discard them', value: 'discard' },
        { label: 'Recover', value: 'recover', kind: 'primary' },
      ],
    });
    if (restore === 'recover') {
      replaceContent(tab, draft.text);
    } else if (restore === 'discard') {
      await discardDraft(path);
    }
  } else if (draft && !isScratch()) {
    await storage.deleteDraft(targetWorkspace.id, path);
  }
  return tab;
}

async function openFile(path, position = null, restoring = false) {
  const existing = tabFor(path);
  if (existing) {
    activateTab(existing, position);
    return existing;
  }
  if (!editor) throw new WorkspaceError('The editor is still loading.');

  // A double click can request the same file twice, so share one load.
  if (!opening.has(path)) {
    const load = loadTab(path, workspace, restoring).finally(() => opening.delete(path));
    opening.set(path, load);
  }
  const tab = await opening.get(path);
  if (tab) activateTab(tab, position);
  return tab;
}

function disposeTab(tab) {
  window.clearTimeout(tab.draftTimer);
  const index = tabs.indexOf(tab);
  if (index === -1) return;
  tabs.splice(index, 1);
  if (activeTab === tab) {
    activeTab = null;
    editor.setModel(null);
    const next = tabs[Math.min(index, tabs.length - 1)] ?? null;
    tab.model.dispose();
    activateTab(next);
  } else {
    tab.model.dispose();
    renderPanels();
  }
}

async function closeTab(tab) {
  if (isDirty(tab)) {
    const choice = await showDialog({
      title: 'Save your changes?',
      message: `${tab.path} has unsaved changes.`,
      buttons: [
        { label: 'Cancel', value: null },
        { label: "Don't save", value: 'discard', kind: 'danger' },
        { label: 'Save', value: 'save', kind: 'primary' },
      ],
    });
    if (choice === null) return;
    if (choice === 'save' && !(await saveTab(tab))) return;
    if (choice === 'discard') await discardDraft(tab.path);
  }
  disposeTab(tab);
}

// ── Saving ───────────────────────────────────────────────────────────────────

async function confirmOverwrite(tab) {
  let details;
  try {
    details = await workspace.stat(tab.path);
  } catch (error) {
    if (error?.name !== 'NotFoundError') throw error;
    return confirmDialog(
      'File no longer exists',
      `${tab.path} was moved or deleted outside the editor. Save it again at this location?`,
      'Save',
    );
  }
  if (details.lastModified === tab.lastModified) return true;
  return confirmDialog(
    'File changed outside the editor',
    `${tab.path} has changed since you opened it. Saving will replace those changes with yours.`,
    'Replace',
    'danger',
  );
}

// Returns true when the file was saved.
async function saveTab(tab) {
  if (tab.saving) return false;
  tab.saving = true;
  try {
    if (workspace.kind === 'folder' && !(await workspace.ensurePermission())) {
      toast('The browser needs your permission to save to this folder.', 'error');
      return false;
    }
    if (!(await confirmOverwrite(tab))) return false;

    // Editing during the write must leave the file marked as unsaved.
    const version = tab.model.getAlternativeVersionId();
    const bytes = encodeFile(tab.model.getValue(), tab.bom);
    const result = await workspace.write(tab.path, bytes);
    // Wait for this, so Run always executes what was just saved.
    await terminal?.fileSaved(tab.path, bytes);
    tab.savedVersion = version;
    tab.lastModified = result.lastModified;
    window.clearTimeout(tab.draftTimer);
    await persistDraft(tab);

    if (reachesDisk(tab.path)) {
      setSaveStatus(`Saved ${baseName(tab.path)}`);
    } else if (isScratch()) {
      setSaveStatus('Saved in this browser');
    } else if (workspace.kind === 'github') {
      setSaveStatus('Saved in this browser. Not on GitHub until you commit');
      if (githubPanelVisible()) githubPanel.render();
    } else {
      workspace.hasUnexportedChanges = true;
      setSaveStatus('Saved in this tab. Export or download to keep it');
    }
    renderTabs();
    scheduleSessionSave();
    return true;
  } catch (error) {
    console.error('CodeBmax save failed', error);
    toast(`${baseName(tab.path)} wasn't saved. ${describeError(error)}`, 'error', 8000);
    return false;
  } finally {
    tab.saving = false;
  }
}

async function saveAll() {
  const dirty = tabs.filter(isDirty);
  let saved = 0;
  for (const tab of dirty) {
    if (await saveTab(tab)) saved += 1;
  }
  if (dirty.length > 0) setSaveStatus(`Saved ${saved} of ${dirty.length} files`);
  return saved === dirty.length;
}

// Picks up changes made by other programs when the user returns to the tab.
async function checkExternalChanges() {
  if (externalCheckRunning || document.querySelector('dialog[open]')) return;
  externalCheckRunning = true;
  const checkedWorkspace = workspace;
  try {
    for (const tab of [...tabs]) {
      if (isDirty(tab) || tab.saving || !reachesDisk(tab.path)) continue;
      try {
        const details = await checkedWorkspace.stat(tab.path);
        if (details.lastModified === tab.lastModified || checkedWorkspace !== workspace) continue;
        if (details.size > LIMITS.maxEditableBytes) continue;
        const fileData = await checkedWorkspace.read(tab.path);
        const decoded = decodeFile(fileData.bytes);
        if (!tabs.includes(tab) || isDirty(tab)) continue;
        const viewState = tab === activeTab ? editor.saveViewState() : null;
        tab.model.setValue(decoded.text);
        tab.bom = decoded.bom;
        tab.savedVersion = tab.model.getAlternativeVersionId();
        tab.lastModified = fileData.lastModified;
        if (viewState) editor.restoreViewState(viewState);
        renderTabs();
        toast(`${baseName(tab.path)} was updated from disk.`);
      } catch (error) {
        // The file may be gone or locked for now. A save will still warn about it.
      }
    }
  } finally {
    externalCheckRunning = false;
  }
}

// ── Workspaces ───────────────────────────────────────────────────────────────

// Asks about unsaved work before leaving a workspace. Returns false if the user stays.
async function resolveUnsavedWork() {
  const dirty = tabs.filter(isDirty);
  if (dirty.length > 0) {
    const choice = await showDialog({
      title: 'Save your changes?',
      message: `${dirty.length} open ${dirty.length === 1 ? 'file has' : 'files have'} unsaved changes.`,
      buttons: [
        { label: 'Cancel', value: null },
        { label: "Don't save", value: 'discard', kind: 'danger' },
        { label: 'Save all', value: 'save', kind: 'primary' },
      ],
    });
    if (choice === null) return false;
    if (choice === 'save' && !(await saveAll())) return false;
    if (choice === 'discard') {
      await Promise.all(dirty.map((tab) => discardDraft(tab.path)));
    }
  }
  if (workLostOnLeaving()) {
    return confirmDialog(
      workspace.kind === 'github' ? 'Leave without committing?' : 'Leave without exporting?',
      workspace.kind === 'github'
        ? `Browser storage is unavailable, so saved changes in ${workspace.name} will be lost.`
        : `Saved changes in ${workspace.name} exist only in this tab. Use Export as ZIP first if you want to keep them.`,
      'Leave',
      'danger',
    );
  }
  return true;
}

// Uncommitted GitHub changes are remembered, so leaving doesn't lose them.
function workLostOnLeaving() {
  if (!workspace.hasUnexportedChanges) return false;
  return !(workspace.kind === 'github' && storage.available);
}

// ── Remembering work between visits ──────────────────────────────────────────

let sessionTimer = null;
let restoringSession = false;

function scheduleSessionSave() {
  if (restoringSession) return;
  window.clearTimeout(sessionTimer);
  sessionTimer = window.setTimeout(() => guard(saveSession), LIMITS.sessionSaveDelayMs);
}

async function saveSession() {
  if (restoringSession) return;
  const remembered = workspace.id === SCRATCH_ID || workspace.kind === 'folder' || workspace.kind === 'github';
  if (!remembered) return;
  const position = editor?.getPosition();
  const saved = await storage.saveWorkspaceState(workspace.id, {
    tabs: tabs.map((tab) => tab.path),
    active: activeTab?.path ?? null,
    position: position ? { lineNumber: position.lineNumber, column: position.column } : null,
    expanded: [...explorer.expanded],
    snapshot: workspace.snapshot?.() ?? null,
  });
  if (!saved && storage.available && workspace.hasUnexportedChanges) {
    toast("Your changes couldn't be saved to browser storage. Commit them soon.", 'warning', 8000);
  }
  await storage.saveSession(workspace.kind === 'github'
    ? { kind: 'github', github: workspace.descriptor() }
    : { kind: workspace.kind === 'folder' ? 'folder' : 'scratch' });
}

async function hydrateScratch(target) {
  const drafts = await storage.draftsFor(SCRATCH_ID);
  drafts.forEach((draft) => target.addFile(draft.path, { bytes: encodeFile(draft.text, false) }));
  return drafts;
}

async function restoreTabs(state, fallbackPaths) {
  for (const path of state?.tabs ?? fallbackPaths) {
    try {
      await openFile(path, null, true);
    } catch (error) {
      // The file may have gone since last time, which shouldn't stop the others.
    }
  }
  const active = state?.active ? tabFor(state.active) : null;
  if (active) activateTab(active, state.position ?? null);
}

// Loads a workspace and puts back what the user had open there.
async function enterWorkspace(next) {
  restoringSession = true;
  let conflicts = [];
  try {
    const drafts = next.id === SCRATCH_ID ? await hydrateScratch(next) : [];
    const state = await storage.getWorkspaceState(next.id);
    conflicts = next.restoreSnapshot?.(state?.snapshot) ?? [];
    await explorer.setWorkspace(next);
    if (state?.expanded?.length) {
      state.expanded.forEach((path) => explorer.expanded.add(path));
      await explorer.refresh();
    }
    renderPanels();
    if (editor) await restoreTabs(state, drafts.slice(0, 1).map((draft) => draft.path));
  } finally {
    restoringSession = false;
  }
  scheduleSessionSave();
  if (conflicts.length > 0) {
    await showDialog({
      title: 'These files also changed on GitHub',
      message: `${conflicts.join(', ')}. Your version is still here. If you commit, it replaces the version on GitHub, so compare them first.`,
      buttons: [{ label: 'OK', value: true, kind: 'primary' }],
    });
  }
}

async function switchWorkspace(next) {
  if (!(await resolveUnsavedWork())) return false;
  window.clearTimeout(sessionTimer);
  await saveSession();
  // Detach first, because Monaco logs errors if a model goes away while it's in use.
  editor?.setModel(null);
  [...tabs].forEach((tab) => {
    window.clearTimeout(tab.draftTimer);
    tab.model.dispose();
  });
  tabs = [];
  activeTab = null;
  workspace = next;
  setSaveStatus('');
  await enterWorkspace(next);
  await terminal?.workspaceChanged();
  return true;
}

// Returns to the last folder or repository when the page opens.
async function restoreLastSession() {
  const session = await storage.getSession();
  if (session?.kind === 'github' && await githubPanel.restore(session.github)) return;
  if (session?.kind === 'folder' && supportsFolderAccess) {
    const handle = await storage.getLastFolder();
    // Browsers only allow a permission prompt after a click, so this works only if it's still granted.
    if (handle && (await handle.queryPermission({ mode: 'readwrite' })) === 'granted') {
      if (await switchWorkspace(new FolderWorkspace(handle))) return;
    }
  }
  await enterWorkspace(workspace);
}

// ── Terminal changes coming back ─────────────────────────────────────────────

// Returns true when a file the terminal created or changed reached the workspace.
async function applyTerminalChange(path, bytes) {
  const tab = tabFor(path);
  if (tab && isDirty(tab)) {
    toast(`${baseName(path)} changed in the terminal, but you have unsaved edits, so yours were kept.`, 'warning', 8000);
    return false;
  }
  let decoded = null;
  try {
    decoded = decodeFile(bytes);
  } catch (error) {
    // Binary output can't be committed or kept in a draft, so it stays in the terminal.
    if (workspace.kind === 'github' || isScratch()) return false;
  }
  if (workspace.kind === 'folder' && (await workspace.root.queryPermission({ mode: 'readwrite' })) !== 'granted') {
    return false;
  }
  const result = await workspace.write(path, bytes);
  if (isScratch()) await storage.saveDraft(workspace.id, path, decoded.text, result.lastModified);
  else if (!reachesDisk(path) && workspace.kind !== 'github') workspace.hasUnexportedChanges = true;
  if (tab && decoded) {
    tab.model.setValue(decoded.text);
    tab.bom = decoded.bom;
    tab.savedVersion = tab.model.getAlternativeVersionId();
    tab.lastModified = result.lastModified;
  }
  return true;
}

async function afterTerminalSync() {
  renderTabs(); // Tabs updated by the terminal are no longer unsaved.
  await explorer.refresh();
  if (githubPanelVisible()) githubPanel.render();
  scheduleSessionSave();
}

async function runFile() {
  await terminal?.runActiveFile();
}

// Throws away every edit that hasn't been committed to GitHub.
async function discardGitHubChanges() {
  workspace.clearChanges();
  for (const tab of [...tabs]) {
    window.clearTimeout(tab.draftTimer);
    await storage.deleteDraft(workspace.id, tab.path);
    tab.savedVersion = tab.model.getAlternativeVersionId();
  }
  await syncTabs();
  await saveSession();
  setSaveStatus('Changes discarded');
}

// Brings open tabs in line with a workspace whose files changed underneath them.
async function syncTabs() {
  for (const tab of [...tabs]) {
    if (!isDirty(tab)) {
      try {
        const details = await workspace.stat(tab.path);
        const fileData = await workspace.read(tab.path);
        const decoded = decodeFile(fileData.bytes);
        if (decoded.text !== tab.model.getValue()) tab.model.setValue(decoded.text);
        tab.bom = decoded.bom;
        tab.savedVersion = tab.model.getAlternativeVersionId();
        tab.lastModified = details.lastModified;
      } catch (error) {
        if (error?.name === 'NotFoundError') disposeTab(tab);
        else console.error('CodeBmax could not refresh an open file', error);
      }
    }
  }
  await explorer.refresh();
  renderPanels();
}

async function openFolder() {
  if (!supportsFolderAccess) {
    byId('uploadFolderInput').click();
    return;
  }
  const handle = await window.showDirectoryPicker({ mode: 'readwrite' });
  if (await switchWorkspace(new FolderWorkspace(handle))) {
    await storage.saveLastFolder(handle);
    await renderReopenButton();
  }
}

async function reopenFolder() {
  const handle = await storage.getLastFolder();
  if (!handle) return;
  const candidate = new FolderWorkspace(handle);
  if (!(await candidate.ensurePermission())) {
    toast('The browser needs your permission to open this folder.', 'error');
    return;
  }
  await switchWorkspace(candidate);
}

async function renderReopenButton() {
  const button = byId('reopenFolderBtn');
  const handle = supportsFolderAccess ? await storage.getLastFolder() : null;
  button.hidden = !handle;
  if (handle) button.textContent = `Reopen ${handle.name}`;
}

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

// Individually opened files need a memory workspace to live in.
async function memoryWorkspaceForFiles() {
  if (workspace.kind === 'memory') return workspace;
  const next = new MemoryWorkspace('Opened files', 'opened-files');
  return (await switchWorkspace(next)) ? next : null;
}

async function openFiles() {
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
  await explorer.refresh();
  if (paths.length > 0) await openFile(paths[0]);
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
  await explorer.refresh();
  if (skipped > 0) toast(`Skipped ${countFiles(skipped)} with names that aren't valid.`, 'warning');
  if (paths.length > 0) await openFile(paths[0]);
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
  if (!(await switchWorkspace(next))) return;
  if (skipped > 0) toast(`Skipped ${countFiles(skipped)} in folders like node_modules and .git.`);
  if (invalid > 0) toast(`Skipped ${countFiles(invalid)} with names that aren't valid.`, 'warning');
}

// ── File operations ──────────────────────────────────────────────────────────

function selectedDirectory() {
  const selected = explorer.selectedPath;
  if (!selected) return '';
  const row = byId('fileTree').querySelector(`[data-path="${CSS.escape(selected)}"]`);
  return row?.dataset.kind === 'directory' ? selected : parentPath(selected);
}

async function newFile(directory = selectedDirectory()) {
  const name = await promptDialog('New file', '', validateName, 'Create');
  if (name === null) return;
  const path = joinPath(directory, name);
  await workspace.createFile(path);
  if (directory) explorer.expanded.add(directory);
  await explorer.refresh();
  if (isScratch()) await storage.saveDraft(workspace.id, path, '', Date.now());
  await openFile(path);
}

async function newFolder(directory = selectedDirectory()) {
  const name = await promptDialog('New folder', '', validateName, 'Create');
  if (name === null) return;
  const path = joinPath(directory, name);
  await workspace.createDirectory(path);
  if (directory) explorer.expanded.add(directory);
  explorer.expanded.add(path);
  await explorer.refresh();
}

async function moveDrafts(oldPath, newPath) {
  const drafts = await storage.draftsFor(workspace.id);
  for (const draft of drafts) {
    if (isInside(draft.path, oldPath)) {
      const movedPath = newPath + draft.path.slice(oldPath.length);
      await storage.saveDraft(workspace.id, movedPath, draft.text, draft.baseModified);
      await storage.deleteDraft(workspace.id, draft.path);
    }
  }
}

async function syncRenameToTerminal(entry, newPath) {
  if (!terminal) return;
  await terminal.fileRemoved(entry.path);
  const prefix = `${newPath}/`;
  const moved = entry.kind === 'file'
    ? [newPath]
    : (await workspace.listAllFiles()).filter((path) => path.startsWith(prefix));
  for (const path of moved) {
    await terminal.fileSaved(path, (await workspace.read(path)).bytes);
  }
}

async function renameEntry(entry) {
  if (entry.kind === 'directory' && !workspace.canRenameDirectories) {
    toast("Browsers can't safely rename folders on disk. Rename it in your file manager instead.", 'warning');
    return;
  }
  const affected = tabs.filter((tab) => isInside(tab.path, entry.path));
  if (affected.some(isDirty)) {
    toast('Save your changes before renaming this.', 'warning');
    return;
  }
  const name = await promptDialog('Rename', entry.name, validateName, 'Rename');
  if (name === null || name === entry.name) return;

  const newPath = joinPath(parentPath(entry.path), name);
  await workspace.rename(entry.path, newPath, entry.kind);
  await moveDrafts(entry.path, newPath);
  await syncRenameToTerminal(entry, newPath);

  const reopen = affected.map((tab) => newPath + tab.path.slice(entry.path.length));
  const wasActive = affected.includes(activeTab);
  affected.forEach(disposeTab);
  await explorer.refresh();
  for (const path of reopen) await openFile(path);
  if (wasActive && reopen.length > 0) await openFile(reopen[0]);
}

async function deleteEntry(entry) {
  const onDisk = workspace.kind === 'folder';
  const what = entry.kind === 'directory' ? 'folder and everything in it' : 'file';
  const message = onDisk
    ? `${entry.path}: this ${what} will be permanently deleted from your computer. It won't go to the Recycle Bin.`
    : `${entry.path}: this ${what} will be removed from the workspace.`;
  if (!(await confirmDialog(`Delete ${entry.name}?`, message, 'Delete', 'danger'))) return;

  await workspace.remove(entry.path, entry.kind);
  await terminal?.fileRemoved(entry.path);
  tabs.filter((tab) => isInside(tab.path, entry.path)).forEach(disposeTab);
  const drafts = await storage.draftsFor(workspace.id);
  await Promise.all(drafts
    .filter((draft) => isInside(draft.path, entry.path))
    .map((draft) => storage.deleteDraft(workspace.id, draft.path)));
  await explorer.refresh();
  if (githubPanelVisible()) githubPanel.render();
}

function downloadCurrent() {
  if (!activeTab) {
    toast('Open a file first.');
    return;
  }
  const bytes = encodeFile(activeTab.model.getValue(), activeTab.bom);
  downloadBlob(new Blob([bytes], { type: 'application/octet-stream' }), baseName(activeTab.path));
}

async function exportZip() {
  const paths = workspace.exportablePaths?.() ?? await workspace.listAllFiles();
  if (paths.length === 0) {
    toast(workspace.kind === 'github' ? 'There are no changes to export.' : 'There are no files to export yet.');
    return;
  }
  setSaveStatus('Preparing ZIP...');
  const entries = [];
  let total = 0;
  for (const path of paths) {
    const tab = tabFor(path);
    const bytes = tab
      ? encodeFile(tab.model.getValue(), tab.bom)
      : (await workspace.read(path)).bytes;
    total += bytes.length;
    if (total > LIMITS.maxUploadBytes) {
      setSaveStatus('');
      throw new WorkspaceError('This workspace is larger than 200 MB, which is too large to export here.');
    }
    entries.push({ path, bytes });
  }
  downloadBlob(createZip(entries), `${workspace.name}.zip`);
  workspace.hasUnexportedChanges = false;
  setSaveStatus(`Exported ${entries.length} files`);
}

// ── Search ───────────────────────────────────────────────────────────────────

let searchRun = 0;
let searchTimer = null;

async function fileText(path) {
  const tab = tabFor(path);
  if (tab) return tab.model.getValue();
  const details = await workspace.stat(path);
  if (details.size > LIMITS.maxSearchFileBytes) return null;
  return decodeFile((await workspace.read(path)).bytes).text;
}

function clipLine(line, column) {
  const start = Math.max(0, column - 40);
  const clipped = line.slice(start, start + LIMITS.maxSearchLineLength).trim();
  return start > 0 ? `...${clipped}` : clipped;
}

function renderSearchGroup(path, matches) {
  const group = createElement('div', { className: 'cb-search-group' });
  group.append(createElement('div', { className: 'cb-search-file', text: path, attributes: { title: path } }));
  matches.forEach(({ lineNumber, column, line }) => {
    const row = createElement('button', {
      className: 'cb-search-row',
      attributes: { type: 'button', title: `Line ${lineNumber}` },
    });
    row.append(
      createElement('span', { className: 'cb-search-line', text: String(lineNumber) }),
      createElement('span', { className: 'cb-search-text', text: clipLine(line, column) }),
    );
    row.addEventListener('click', () => {
      guard(() => openFile(path, { lineNumber, column: column + 1 }));
    });
    group.append(row);
  });
  return group;
}

async function runSearch() {
  const run = ++searchRun;
  const query = byId('searchInput').value;
  const results = byId('searchResults');
  const status = byId('searchStatus');
  results.replaceChildren();
  if (!query.trim()) {
    status.textContent = '';
    return;
  }
  status.textContent = 'Searching...';

  const matchCase = byId('searchCase').checked;
  const needle = matchCase ? query : query.toLowerCase();
  const files = workspace.searchablePaths?.() ?? await workspace.listAllFiles();
  let total = 0;
  let unread = 0;
  let scanned = 0;

  for (const path of files) {
    if (run !== searchRun) return;
    let text;
    try {
      text = await fileText(path);
    } catch (error) {
      text = null;
    }
    if (text === null) {
      unread += 1;
    } else {
      const matches = [];
      const lines = text.split(/\r?\n/);
      for (let index = 0; index < lines.length && total < LIMITS.maxSearchResults; index += 1) {
        const haystack = matchCase ? lines[index] : lines[index].toLowerCase();
        const column = haystack.indexOf(needle);
        if (column !== -1) {
          matches.push({ lineNumber: index + 1, column, line: lines[index] });
          total += 1;
        }
      }
      if (matches.length > 0) results.append(renderSearchGroup(path, matches));
    }
    scanned += 1;
    if (total >= LIMITS.maxSearchResults) break;
    if (scanned % 25 === 0) await new Promise((resolve) => { window.setTimeout(resolve, 0); });
  }
  if (run !== searchRun) return;

  const capped = total >= LIMITS.maxSearchResults ? ` Showing the first ${total}.` : '';
  const skippedNote = unread > 0 ? ` Skipped ${countFiles(unread)} that were large or not text.` : '';
  const limitNote = workspace.searchIsLimited ? " GitHub search covers files you've opened or changed." : '';
  status.textContent = `${total} ${total === 1 ? 'match' : 'matches'} in ${countFiles(scanned)}.${capped}${skippedNote}${limitNote}`;
}

const githubPanelVisible = () => !byId('githubView').hidden;

function showSidebarView(view) {
  ['explorer', 'search', 'github'].forEach((name) => {
    byId(`${name}View`).hidden = name !== view;
    byId(`${name}Tab`).setAttribute('aria-selected', String(name === view));
  });
  byId('workbench').classList.remove('sidebar-hidden');
  if (view === 'search') byId('searchInput').focus();
  if (view === 'github') return githubPanel.open();
  return undefined;
}

// ── Quick open ───────────────────────────────────────────────────────────────

let quickOpenFiles = [];
let quickOpenIndex = 0;

// Returns a score for a subsequence match, or -1. Names score above folders.
function fuzzyScore(path, query) {
  const lowerPath = path.toLowerCase();
  let position = -1;
  let gaps = 0;
  for (const character of query) {
    const next = lowerPath.indexOf(character, position + 1);
    if (next === -1) return -1;
    if (position !== -1) gaps += next - position - 1;
    position = next;
  }
  const inName = baseName(lowerPath).includes(query) ? 1000 : 0;
  return inName - gaps - path.length / 100;
}

function renderQuickOpen() {
  const query = byId('quickOpenInput').value.trim().toLowerCase();
  const results = query
    ? quickOpenFiles
      .map((path) => ({ path, score: fuzzyScore(path, query) }))
      .filter((item) => item.score !== -1)
      .sort((a, b) => b.score - a.score)
      .map((item) => item.path)
    : quickOpenFiles;
  const shown = results.slice(0, LIMITS.maxQuickOpenResults);
  quickOpenIndex = Math.min(quickOpenIndex, Math.max(shown.length - 1, 0));

  const container = byId('quickOpenResults');
  container.replaceChildren(...shown.map((path, index) => {
    const row = createElement('button', {
      className: `cb-quick-row${index === quickOpenIndex ? ' is-active' : ''}`,
      attributes: { type: 'button', role: 'option', 'aria-selected': String(index === quickOpenIndex), tabindex: '-1' },
    });
    row.dataset.path = path;
    row.append(
      createElement('span', { className: 'cb-quick-name', text: baseName(path) }),
      createElement('span', { className: 'cb-quick-dir', text: parentPath(path) }),
    );
    row.addEventListener('click', () => chooseQuickOpen(path));
    return row;
  }));
  if (shown.length === 0) {
    container.append(createElement('p', { className: 'cb-quick-empty', text: 'No matching files.' }));
  }
  container.querySelector('.is-active')?.scrollIntoView({ block: 'nearest' });
}

function chooseQuickOpen(path) {
  byId('quickOpen').close();
  guard(() => openFile(path));
}

async function showQuickOpen() {
  const dialog = byId('quickOpen');
  const input = byId('quickOpenInput');
  input.value = '';
  quickOpenIndex = 0;
  quickOpenFiles = [];
  renderQuickOpen();
  dialog.showModal();
  input.focus();
  quickOpenFiles = await workspace.listAllFiles();
  if (dialog.open) renderQuickOpen();
}

function handleQuickOpenKeydown(event) {
  const rows = [...byId('quickOpenResults').querySelectorAll('.cb-quick-row')];
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    if (rows.length === 0) return;
    const step = event.key === 'ArrowDown' ? 1 : -1;
    quickOpenIndex = (quickOpenIndex + step + rows.length) % rows.length;
    renderQuickOpen();
  } else if (event.key === 'Enter') {
    event.preventDefault();
    const path = rows[quickOpenIndex]?.dataset.path;
    if (path) chooseQuickOpen(path);
  }
}

// ── Layout and theme ─────────────────────────────────────────────────────────

function setupResizer() {
  const handle = byId('sidebarResizer');
  const workbench = byId('workbench');
  const apply = (width) => {
    const clamped = Math.min(Math.max(width, 160), Math.min(600, window.innerWidth - 240));
    workbench.style.setProperty('--cb-sidebar-w', `${clamped}px`);
    return clamped;
  };
  const stored = Number(preferences.get('sidebarWidth', 0));
  if (stored > 0) apply(stored);

  handle.addEventListener('pointerdown', (event) => {
    handle.setPointerCapture(event.pointerId);
    const onMove = (move) => {
      preferences.set('sidebarWidth', apply(move.clientX));
    };
    const onUp = () => {
      handle.removeEventListener('pointermove', onMove);
      handle.removeEventListener('pointerup', onUp);
    };
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onUp);
  });
}

function toggleSidebar() {
  byId('workbench').classList.toggle('sidebar-hidden');
  layoutEditor();
}

function layoutEditor() {
  editor?.layout();
}

function currentTheme() {
  return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
}

function renderThemeButton() {
  byId('themeToggle').textContent = currentTheme() === 'dark' ? 'Light' : 'Dark';
}

function toggleTheme() {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', next);
  try {
    localStorage.setItem('hero-theme', next);
  } catch (error) {
    // The theme applies to this page even if it can't persist.
  }
  monaco?.editor.setTheme(monacoThemeFor(next));
  renderThemeButton();
}

// ── Commands and shortcuts ───────────────────────────────────────────────────

const actions = {
  'new-file': () => newFile(),
  'new-folder': () => newFolder(),
  'open-folder': openFolder,
  'open-files': openFiles,
  'upload-folder': () => byId('uploadFolderInput').click(),
  'upload-files': () => byId('uploadFilesInput').click(),
  'reopen-folder': reopenFolder,
  save: async () => {
    if (activeTab) await saveTab(activeTab);
  },
  'save-all': saveAll,
  download: downloadCurrent,
  'export-zip': exportZip,
  'quick-open': showQuickOpen,
  'toggle-agent': () => agentPanel?.toggle(),
  'toggle-sidebar': toggleSidebar,
  'toggle-terminal': () => terminal?.toggle(),
  'toggle-preview': () => previewPanel?.toggle(),
  'preview-reload': () => previewPanel?.reload(),
  'terminal-switch': () => terminal?.switchMode(),
  'terminal-python': () => terminal?.show('python'),
  'terminal-accept-node': () => terminal?.acceptNode(),
  'terminal-restart': () => terminal?.restart(),
  'run-file': runFile,
  'commit-push': () => githubPanel.quickCommit(),
  'toggle-theme': toggleTheme,
  'show-explorer': () => showSidebarView('explorer'),
  'show-search': () => showSidebarView('search'),
  'show-github': () => showSidebarView('github'),
  reload: () => window.location.reload(),
};

function setFileMenuOpen(open) {
  byId('fileMenu').hidden = !open;
  byId('fileMenuBtn').setAttribute('aria-expanded', String(open));
}

function setupCommands() {
  document.addEventListener('click', (event) => {
    if (event.target.closest('#fileMenuBtn')) {
      setFileMenuOpen(byId('fileMenu').hidden);
      return;
    }
    setFileMenuOpen(false);
    const trigger = event.target.closest('[data-action]');
    if (trigger) guard(() => actions[trigger.dataset.action]?.());
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') setFileMenuOpen(false);
    const primary = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    let action = null;
    // Inside a terminal, keys such as Ctrl+B and Ctrl+P belong to the shell.
    const inTerminal = Boolean(event.target.closest?.('.cb-terminal'));
    if (primary && key === '`') action = 'toggle-terminal';
    else if (inTerminal) return;
    else if (primary && event.altKey && key === 's') action = 'save-all';
    else if (primary && !event.shiftKey && key === 's') action = 'save';
    else if (primary && !event.shiftKey && key === 'p') action = 'quick-open';
    else if (primary && event.shiftKey && key === 'f') action = 'show-search';
    else if (primary && !event.shiftKey && key === 'b') action = 'toggle-sidebar';
    else if (event.altKey && !primary && key === 'n') action = 'new-file';
    else if (event.altKey && !primary && key === 'w') action = 'close-tab';
    if (!action) return;

    event.preventDefault();
    event.stopPropagation();
    if (document.querySelector('dialog[open]')) return;
    if (action === 'toggle-sidebar') toggleSidebar();
    else if (action === 'close-tab') {
      if (activeTab) guard(() => closeTab(activeTab));
    } else guard(() => actions[action]());
  }, true);

  byId('uploadFilesInput').addEventListener('change', (event) => guard(() => handleFileUpload(event)));
  byId('uploadFolderInput').addEventListener('change', (event) => guard(() => handleFolderUpload(event)));

  byId('searchInput').addEventListener('input', () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => guard(runSearch), 300);
  });
  byId('searchCase').addEventListener('change', () => guard(runSearch));

  byId('quickOpenInput').addEventListener('input', () => {
    quickOpenIndex = 0;
    renderQuickOpen();
  });
  byId('quickOpenInput').addEventListener('keydown', handleQuickOpenKeydown);

  window.addEventListener('focus', () => guard(checkExternalChanges));
  window.addEventListener('beforeunload', (event) => {
    if (tabs.some(isDirty) || workLostOnLeaving()) {
      event.preventDefault();
      event.returnValue = '';
    }
  });
}

// Anything not caught elsewhere gets a calm message, and details stay in the console.
function setupGlobalErrorHandling() {
  let lastShown = 0;
  const report = (error) => {
    if (error?.name === 'Canceled' || isCancelled(error)) return;
    console.error('CodeBmax unexpected error', error);
    if (Date.now() - lastShown < 10000) return;
    lastShown = Date.now();
    toast('Something unexpected happened. Your open files are still here. Save your work.', 'error');
  };
  window.addEventListener('error', (event) => {
    if (event.error) report(event.error);
  });
  window.addEventListener('unhandledrejection', (event) => report(event.reason));
}

// ── Startup ──────────────────────────────────────────────────────────────────

const explorer = new Explorer({
  onOpenFile: (path) => guard(() => openFile(path)),
  onRename: (entry) => guard(() => renameEntry(entry)),
  onDelete: (entry) => guard(() => deleteEntry(entry)),
  onNewFile: (directory) => guard(() => newFile(directory)),
  onNewFolder: (directory) => guard(() => newFolder(directory)),
});

// The CodeBmax agent will use this. See docs/CODEBMAX.md.
const app = {
  layoutEditor,
  getActiveFile() {
    if (!activeTab) return null;
    return {
      path: activeTab.path,
      language: activeTab.model.getLanguageId(),
      text: activeTab.model.getValue(),
    };
  },
  getWorkspace: () => workspace,
  showExplorer: () => showSidebarView('explorer'),
  showGitHub: () => showSidebarView('github'),
  switchWorkspace,
  saveAll,
  syncTabs,
  saveSession,
  discardGitHubChanges,
  applyTerminalChange,
  afterTerminalSync,
  afterCommit: async () => {
    setSaveStatus('Committed and pushed');
    renderStatus();
    await saveSession();
  },
  saveActiveFile: async () => (activeTab && isDirty(activeTab) ? saveTab(activeTab) : true),
  listFiles: () => workspace.listAllFiles(),
  readFile: fileText,
  openFile: (path, line = 1) => openFile(path, { lineNumber: line, column: 1 }),
};

function createEditor() {
  editor = monaco.editor.create(byId('editor'), {
    model: null,
    theme: monacoThemeFor(currentTheme()),
    automaticLayout: true,
    fontFamily: 'ui-monospace, "Cascadia Code", "SF Mono", Menlo, Consolas, monospace',
    fontSize: 14,
    minimap: { enabled: window.innerWidth > 1100 },
    scrollBeyondLastLine: false,
    renderWhitespace: 'selection',
    bracketPairColorization: { enabled: true },
    // Flags hidden and look-alike characters, which can disguise malicious code.
    unicodeHighlight: { ambiguousCharacters: true, invisibleCharacters: true },
  });
  editor.onDidChangeCursorPosition(() => {
    renderStatus();
    scheduleSessionSave();
  });
  editor.onDidChangeModel(renderStatus);

  // There's no project context in the browser, so type errors about imports would be false.
  const typescript = monaco.typescript ?? monaco.languages.typescript;
  const diagnostics = { noSemanticValidation: true, noSyntaxValidation: false };
  typescript?.typescriptDefaults?.setDiagnosticsOptions(diagnostics);
  typescript?.javascriptDefaults?.setDiagnosticsOptions(diagnostics);
}

async function start() {
  setupGlobalErrorHandling();
  setupCommands();
  setupResizer();
  if (isPhoneWidth()) byId('workbench').classList.add('sidebar-hidden');
  renderThemeButton();
  agentPanel = setupAgentPanel(app);
  terminal = new TerminalPanel(app);
  previewPanel = new PreviewPanel(app);
  terminal.preview = previewPanel;
  githubPanel = new GitHubPanel(app);
  byId('browserNote').hidden = supportsFolderAccess;
  renderStatus();

  await storage.open();
  if (!storage.available) {
    toast('Browser storage is unavailable, so unsaved work can\'t be recovered after closing this tab.', 'warning', 8000);
  }
  await explorer.setWorkspace(workspace);

  try {
    monaco = await loadMonaco(appRoot.dataset.monacoLoader);
    createEditor();
  } catch (error) {
    console.error('CodeBmax could not load Monaco', error);
    byId('editorLoading').hidden = true;
    byId('editorFailed').hidden = false;
    return;
  }
  byId('editorLoading').hidden = true;
  renderPanels();

  await guard(renderReopenButton);
  await guard(restoreLastSession);
  if (githubPanel.handleCallbackResult()) await guard(() => showSidebarView('github'));
}

start();
