// CodeBmax editor. Coordinates the workspace, tabs, saving, search and shortcuts.
// Must load first: it sets up the Trusted Types policies before any library runs.
import './trusted.js';
import { setupAgentPanel } from './agent.js';
import { LIMITS } from './config.js';
import { CodeIntel } from './code-intel.js';
import { DiffView } from './diff-view.js';
import { Explorer } from './explorer.js';
import { canFormat, formatText } from './formatter.js';
import { GitHubApiError } from './github-api.js';
import { GitHubPanel } from './github-panel.js';
import { createOpening } from './opening.js';
import { createProjects } from './projects.js';
import { createQuickOpen } from './quick-open.js';
import { createSearch } from './search.js';
import { loadMonaco, monacoThemeFor } from './monaco-loader.js';
import { PreviewPanel } from './preview.js';
import { baseName, joinPath, parentPath, validateName } from './paths.js';
import { scanText } from './secret-scan.js';
import { openSettings, parseEnv, settings } from './settings.js';
import { PrivacyLedger, ProblemsPanel, RewindPanel } from './side-panels.js';
import { EditorStorage, preferences } from './storage.js';
import { TerminalPanel } from './terminal.js';
import { decodeFile, encodeFile, UnsupportedFileError } from './text.js';
import {
  byId, confirmDialog, createElement, describeError, downloadBlob, isCancelled, promptDialog, showDialog, toast,
} from './ui.js';
import {
  FolderWorkspace, MemoryWorkspace, supportsFolderAccess, WorkspaceError,
} from './workspace.js';
import {
  FileViewer, isImagePath, isMarkdownPath, isPdfPath, isSvgPath,
} from './viewers.js';
import { createZip } from './zip.js';
import { takePairingFromAddress } from './local-terminal.js';

const SCRATCH_ID = 'scratch';
const appRoot = byId('cbApp');
const storage = new EditorStorage(appRoot.dataset.storageScope);

let monaco = null;
// The editor with focus. The second one exists only while the view is split.
let editor = null;
let primaryEditor = null;
let secondaryEditor = null;
let blameDecorations = null;
let codeIntel = null;
let workspace = new MemoryWorkspace();
let tabs = [];
let activeTab = null;
let agentPanel = null;
let terminal = null;
let githubPanel = null;
let previewPanel = null;
let problemsPanel = null;
let rewindPanel = null;
const ledger = new PrivacyLedger(storage);
const diffView = new DiffView(() => monaco);
const viewer = new FileViewer({ onEditSource: (path) => guard(() => openFile(path)) });
const opening = new Map();
let externalCheckRunning = false;

// Scratch and template projects keep their files in browser storage.
const isBrowserProject = (target) => target.id === SCRATCH_ID || String(target.id).startsWith('project:');
const isScratch = () => isBrowserProject(workspace);
const forEachEditor = (action) => [primaryEditor, secondaryEditor].filter(Boolean).forEach(action);
const detachModel = (model) => forEachEditor((item) => {
  if (item.getModel() === model) item.setModel(null);
});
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
  renderCloseButton();

  const position = editor?.getPosition();
  const hasFile = Boolean(activeTab && position);
  byId('statusPosition').textContent = hasFile ? `Ln ${position.lineNumber}, Col ${position.column}` : '';
  byId('statusLanguage').textContent = hasFile ? activeTab.model.getLanguageId() : '';
  byId('statusEol').textContent = hasFile ? (activeTab.model.getEOL() === '\r\n' ? 'CRLF' : 'LF') : '';
  byId('statusEncoding').textContent = hasFile ? (activeTab.bom ? 'UTF-8 with BOM' : 'UTF-8') : '';
  const previewable = Boolean(activeTab && (isMarkdownPath(activeTab.path) || isSvgPath(activeTab.path)));
  byId('filePreviewBtn').hidden = !previewable;
}

// Kept out of renderStatus, which runs on every cursor move.
function renderChangeBadge() {
  const changed = workspace.kind === 'github' ? workspace.listChanges().length : 0;
  setBadge('githubBadge', changed, `${changed} uncommitted ${changed === 1 ? 'change' : 'changes'}`);
}

function setBadge(id, count, label) {
  const badge = byId(id);
  badge.hidden = count === 0;
  badge.textContent = count === 0 ? '' : (count > 99 ? '99+' : String(count));
  const button = badge.parentElement;
  button.setAttribute('aria-label', count ? `${button.title}, ${label}` : button.title);
}

const setSaveStatus = (message) => {
  byId('statusSave').textContent = message;
};

function renderPanels() {
  const hasTabs = tabs.length > 0;
  byId('editor').hidden = !hasTabs;
  byId('editor2').hidden = !hasTabs || !secondaryEditor;
  byId('welcome').hidden = hasTabs;
  byId('tabBar').hidden = !hasTabs;
  renderTabs();
  renderStatus();
  renderChangeBadge();
  scheduleSessionSave();
}

// ── Tabs ─────────────────────────────────────────────────────────────────────

function activateTab(tab, position = null) {
  if (!editor) return;
  if (activeTab && activeTab !== tab) activeTab.viewState = editor.saveViewState();
  activeTab = tab;
  viewer.close();
  diffView.close();
  clearBlame();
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
  if (rewindPanel?.isVisible) guard(() => rewindPanel.render());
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
  const uri = monaco.Uri.from({ scheme: 'file', path: `/${path}` });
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
    scheduleSecretScan(tab);
    if (settings.get('autoSave')) {
      window.clearTimeout(tab.autoSaveTimer);
      tab.autoSaveTimer = window.setTimeout(() => {
        if (tabs.includes(tab) && isDirty(tab)) guard(() => saveTab(tab));
      }, LIMITS.autoSaveDelayMs);
    }
  });
  scheduleSecretScan(tab);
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

// ── Secret Guard ─────────────────────────────────────────────────────────────

function scheduleSecretScan(tab) {
  window.clearTimeout(tab.secretTimer);
  tab.secretTimer = window.setTimeout(() => {
    if (!tabs.includes(tab)) return;
    monaco.editor.setModelMarkers(tab.model, 'secret-guard', scanText(tab.model.getValue()).map((finding) => ({
      severity: monaco.MarkerSeverity.Warning,
      source: 'Secret Guard',
      message: `${finding.rule}. Don't commit this. Use an environment variable instead.`,
      startLineNumber: finding.line,
      startColumn: finding.column,
      endLineNumber: finding.line,
      endColumn: finding.column + finding.length,
    })));
  }, 400);
}

function disposeTab(tab) {
  window.clearTimeout(tab.draftTimer);
  window.clearTimeout(tab.secretTimer);
  window.clearTimeout(tab.autoSaveTimer);
  const index = tabs.indexOf(tab);
  if (index === -1) return;
  tabs.splice(index, 1);
  if (activeTab === tab) {
    activeTab = null;
    detachModel(tab.model);
    const next = tabs[Math.min(index, tabs.length - 1)] ?? null;
    tab.model.dispose();
    activateTab(next);
  } else {
    detachModel(tab.model);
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
    if (settings.get('formatOnSave') && canFormat(tab.path)) await formatTab(tab, false);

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
    await captureVersion(tab.path, tab.model.getValue(), 'Saved');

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
    renderChangeBadge();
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

async function captureVersion(path, text, label) {
  await storage.addHistory(workspace.id, path, text, label);
  if (rewindPanel?.isVisible) await rewindPanel.render();
}

// Formats through an edit, so Undo brings the old text back.
async function formatTab(tab, reportErrors = true) {
  try {
    const text = tab.model.getValue();
    const formatted = await formatText(tab.path, text, tab.model.getOptions().tabSize);
    if (formatted !== text && tabs.includes(tab)) replaceContent(tab, formatted);
    return true;
  } catch (error) {
    if (reportErrors) toast(`${baseName(tab.path)} couldn't be formatted. Check it for syntax errors.`, 'warning');
    return false;
  }
}

async function formatActive() {
  if (!activeTab) {
    toast('Open a file first.');
  } else if (!canFormat(activeTab.path)) {
    toast("Prettier doesn't handle this type of file.");
  } else {
    await formatTab(activeTab);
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
// Uncommitted GitHub changes can hold whole files, so they're written only when they change.
const savedChangeFingerprints = new Map();
const changesKey = (id) => `${id}\u0000changes`;

function scheduleSessionSave() {
  if (restoringSession) return;
  window.clearTimeout(sessionTimer);
  sessionTimer = window.setTimeout(() => guard(saveSession), LIMITS.sessionSaveDelayMs);
}

async function saveSession() {
  if (restoringSession) return;
  const remembered = isScratch() || workspace.kind === 'folder' || workspace.kind === 'github';
  if (!remembered) return;
  const position = editor?.getPosition();
  await storage.saveWorkspaceState(workspace.id, {
    tabs: tabs.map((tab) => tab.path),
    active: activeTab?.path ?? null,
    position: position ? { lineNumber: position.lineNumber, column: position.column } : null,
    expanded: [...explorer.expanded],
  });
  const fingerprint = workspace.changeFingerprint?.();
  if (fingerprint !== undefined && fingerprint !== savedChangeFingerprints.get(workspace.id)) {
    const saved = await storage.saveWorkspaceState(changesKey(workspace.id), workspace.snapshot());
    if (saved) savedChangeFingerprints.set(workspace.id, fingerprint);
    else if (storage.available && workspace.hasUnexportedChanges) {
      toast("Your changes couldn't be saved to browser storage. Commit them soon.", 'warning', 8000);
    }
  }
  const session = sessionDescriptor();
  await storage.saveSession(session);
  await projects.remember(session);
}

function sessionDescriptor() {
  if (workspace.kind === 'github') return { kind: 'github', github: workspace.descriptor() };
  if (workspace.kind === 'folder') return { kind: 'folder' };
  return { kind: 'browser', id: workspace.id, name: workspace.name };
}

// ── Split view ───────────────────────────────────────────────────────────────

function focusEditor(target) {
  editor = target;
  const tab = tabs.find((item) => item.model === target.getModel());
  if (tab && tab !== activeTab) {
    activeTab = tab;
    renderTabs();
    renderStatus();
    explorer.select(tab.path);
  }
}

function toggleSplit() {
  if (secondaryEditor) {
    const model = secondaryEditor.getModel();
    secondaryEditor.dispose();
    secondaryEditor = null;
    editor = primaryEditor;
    byId('editorArea').classList.remove('is-split');
    byId('editor2').hidden = true;
    if (!primaryEditor.getModel() && model) primaryEditor.setModel(model);
    focusEditor(primaryEditor);
    byId('splitBtn').setAttribute('aria-pressed', 'false');
    return;
  }
  byId('editorArea').classList.add('is-split');
  byId('editor2').hidden = tabs.length === 0;
  secondaryEditor = makeEditor(byId('editor2'));
  secondaryEditor.setModel(activeTab?.model ?? null);
  secondaryEditor.focus();
  editor = secondaryEditor;
  byId('splitBtn').setAttribute('aria-pressed', 'true');
}

// ── Compare, restore and blame ───────────────────────────────────────────────

async function compare({ title, path, original, modified, leftLabel, rightLabel, editable = false, actions = [] }) {
  const current = modified ?? (await fileText(path)) ?? '';
  viewer.close();
  await diffView.open({ title, path, original, modified: current, leftLabel, rightLabel, editable, actions });
}

// Puts text into the editor as an unsaved, undoable change.
async function restoreText(path, text) {
  const tab = await openFile(path);
  if (!tab) return;
  await captureVersion(path, tab.model.getValue(), 'Before restoring');
  replaceContent(tab, text);
  setSaveStatus('Restored. Save to keep it, or undo');
}

async function restoreAndSave(path, text) {
  const tab = await openFile(path);
  if (!tab) return;
  replaceContent(tab, text);
  await saveTab(tab);
}

async function restoreDeleted(version) {
  const text = await storage.getVersionText(version.id);
  if (text === null) {
    toast('This version is no longer stored.', 'warning');
    return;
  }
  const item = { path: version.path, text };
  const bytes = encodeFile(item.text, false);
  if (workspace.kind === 'folder' && !(await workspace.ensurePermission())) return;
  const { lastModified } = await workspace.write(item.path, bytes);
  if (isScratch()) await storage.saveDraft(workspace.id, item.path, item.text, lastModified);
  await terminal?.fileSaved(item.path, bytes);
  await explorer.refresh();
  await openFile(item.path);
  await rewindPanel.render();
  toast(`Restored ${baseName(item.path)}.`);
}

function clearBlame() {
  if (!blameDecorations) return false;
  blameDecorations.clear();
  blameDecorations = null;
  return true;
}

function showBlame(ranges) {
  const model = editor.getModel();
  if (!model) return;
  clearBlame();
  const decorations = ranges
    .filter((range) => range.start <= model.getLineCount())
    .map((range) => ({
      range: new monaco.Range(range.start, 1, range.start, model.getLineMaxColumn(range.start)),
      options: {
        showIfCollapsed: true,
        after: {
          content: `    ${range.author}, ${new Date(range.date).toLocaleDateString()}: ${range.message}`,
          inlineClassName: 'cb-blame',
        },
      },
    }));
  blameDecorations = editor.createDecorationsCollection(decorations);
  toast('Click Blame again to hide it.');
}

async function hydrateScratch(target) {
  const drafts = await storage.draftsFor(target.id);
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
    const drafts = isBrowserProject(next) ? await hydrateScratch(next) : [];
    const state = await storage.getWorkspaceState(next.id);
    if (next.restoreSnapshot) {
      // Older saves kept the changes inside the main state record.
      const changes = (await storage.getWorkspaceState(changesKey(next.id))) ?? state?.snapshot;
      conflicts = next.restoreSnapshot(changes);
      savedChangeFingerprints.set(next.id, next.changeFingerprint());
    }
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
  codeIntel?.load(next).catch((error) => console.error('CodeBmax could not index the project', error));
  if (rewindPanel?.isVisible) await rewindPanel.render();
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
  viewer.close();
  diffView.close();
  clearBlame();
  // Detach first, because Monaco logs errors if a model goes away while it's in use.
  forEachEditor((item) => item.setModel(null));
  if (secondaryEditor) editor = primaryEditor;
  [...tabs].forEach((tab) => {
    window.clearTimeout(tab.draftTimer);
    window.clearTimeout(tab.secretTimer);
    window.clearTimeout(tab.autoSaveTimer);
    tab.model.dispose();
  });
  tabs = [];
  activeTab = null;
  workspace = next;
  setSaveStatus('');
  await enterWorkspace(next);
  // Saved straight away, so reopening the page right after this still finds the project.
  window.clearTimeout(sessionTimer);
  await saveSession();
  await terminal?.workspaceChanged();
  return true;
}

const isEmptyWorkspace = () => workspace.id === SCRATCH_ID;

// The Explorer's Close button shows only while a folder, repository or project is open.
function renderCloseButton() {
  byId('closeWorkspaceBtn').hidden = isEmptyWorkspace() || byId('explorerView').hidden;
}

// Closes the open folder, repository or project and goes back to the Welcome screen,
// where another one can be opened. Nothing is deleted: it stays in Recent projects.
async function closeWorkspace() {
  if (isEmptyWorkspace()) {
    toast('No folder or repository is open.');
    return;
  }
  const name = workspace.name;
  if (!(await switchWorkspace(new MemoryWorkspace()))) return;
  // The empty project may have tabs of its own from before, so the Welcome screen needs them closed.
  for (const tab of [...tabs]) await closeTab(tab);
  renderPanels();
  toast(`Closed ${name}. Open another folder, or pick a repository in the GitHub tab.`);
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
  if (session?.kind === 'browser' && session.id !== SCRATCH_ID) {
    if (await switchWorkspace(new MemoryWorkspace(session.name, session.id))) return;
  }
  await enterWorkspace(workspace);
}

// A link such as /codebmax/?repo=owner/name opens that repository, or ?template=react.
async function openFromAddress() {
  const url = new URL(window.location.href);
  const repo = url.searchParams.get('repo');
  const branch = url.searchParams.get('branch');
  const template = url.searchParams.get('template');
  if (!repo && !template) return false;
  url.searchParams.delete('repo');
  url.searchParams.delete('branch');
  url.searchParams.delete('template');
  window.history.replaceState({}, document.title, url.pathname + url.search);
  if (template && projects.isTemplate(template)) {
    await enterWorkspace(workspace);
    await projects.createFromTemplate(template);
    return true;
  }
  const [owner, name, extra] = (repo ?? '').split('/');
  if (!owner || !name || extra !== undefined) return false;
  return githubPanel.openFromLink(owner, name, branch);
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
  if (decoded) {
    // A command can overwrite anything, so keep what was there first.
    const before = await fileText(path).catch(() => null);
    if (before !== null) await captureVersion(path, before, 'Before a terminal command');
  }
  const result = await workspace.write(path, bytes);
  if (decoded) await captureVersion(path, decoded.text, 'From the terminal');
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
  renderChangeBadge();
  await explorer.refresh();
  if (githubPanelVisible()) githubPanel.render();
  scheduleSessionSave();
}

async function applyTerminalDeletions(paths) {
  if (workspace.kind === 'folder' && !(await workspace.ensurePermission())) return;
  for (const path of paths) {
    await captureBeforeDelete(path);
    await workspace.remove(path, 'file');
    await storage.deleteDraft(workspace.id, path);
    const tab = tabFor(path);
    if (tab) disposeTab(tab);
  }
  await explorer.refresh();
  if (githubPanelVisible()) githubPanel.render();
  scheduleSessionSave();
  toast(`Deleted ${countFiles(paths.length)}. Rewind can bring them back.`);
}

async function captureBeforeDelete(path) {
  const text = await fileText(path).catch(() => null);
  if (text !== null) await captureVersion(path, text, 'Before deleting');
}

async function runFile() {
  await terminal?.runActiveFile();
}

async function runProject(event) {
  const scripts = await terminal.projectScripts();
  if (scripts === null) {
    const files = await workspace.listAllFiles();
    const page = files.find((path) => /(^|\/)index\.html?$/i.test(path));
    if (page) {
      await openFile(page);
      await terminal.runActiveFile();
    } else {
      toast('This project has no package.json or index.html. Open a file and use Run.');
    }
    return;
  }
  if (scripts.length === 0) {
    toast('package.json has no scripts to run.');
    return;
  }
  // The development server is what people usually want, so it comes first. A production
  // start script (next start, vite preview) fails until the project has been built.
  const order = ['dev', 'start', 'serve', 'build'];
  const rank = (name) => (order.includes(name) ? order.indexOf(name) : order.length);
  const sorted = [...scripts].sort((a, b) => rank(a) - rank(b));
  const hasBuild = scripts.includes('build');
  const label = (name) => {
    if (name === 'dev') return 'npm run dev (development server)';
    if (hasBuild && (name === 'start' || name === 'preview')) return `npm run ${name} (run build first)`;
    return `npm run ${name}`;
  };
  const box = byId('runProjectBtn').getBoundingClientRect();
  explorer.showMenu(
    sorted.map((name) => [label(name), () => guard(() => terminal.runScript(name))]),
    event?.clientX ?? box.left,
    event?.clientY ?? box.bottom,
  );
}

function showFilePreview() {
  if (!activeTab) return;
  if (isMarkdownPath(activeTab.path)) viewer.showMarkdown(activeTab.path, activeTab.model.getValue());
  else if (isSvgPath(activeTab.path)) viewer.showImage(activeTab.path, encodeFile(activeTab.model.getValue(), false));
}

// Opens a file in the right viewer. Images and PDFs don't go in editor tabs.
async function openAny(path) {
  if (isImagePath(path) || isPdfPath(path)) {
    const { bytes } = await workspace.read(path);
    diffView.close();
    if (isPdfPath(path)) await viewer.showPdf(path, bytes);
    else viewer.showImage(path, bytes);
    return;
  }
  await openFile(path);
}

async function showSettings() {
  await openSettings({
    onChange: applySettings,
    getEnv: () => storage.getEnv(workspace.id),
    saveEnv: (text) => storage.saveEnv(workspace.id, text),
    workspaceName: workspace.name,
  });
}

function applySettings() {
  forEachEditor((item) => item.updateOptions(settings.editorOptions()));
}

// Passed to terminal shells. Stored in this browser, and visible to the terminal's engine.
async function getProjectEnv() {
  return parseEnv(await storage.getEnv(workspace.id)).env;
}

// Moves to a branch that was just created, keeping uncommitted work.
async function moveToBranch(branch) {
  if (!(await saveAll())) return;
  const previousId = workspace.id;
  await workspace.reloadBranch(branch);
  await forgetBranchState(previousId);
  await saveSession();
  renderStatus();
}

// Stops a branch's old state from bringing back work that has moved on.
async function forgetBranchState(id) {
  savedChangeFingerprints.delete(id);
  await storage.saveWorkspaceState(changesKey(id), null);
  await storage.saveWorkspaceState(id, {});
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
    ? `${entry.path}: this ${what} will be permanently deleted from your computer. It won't go to the Recycle Bin, but Rewind keeps a copy of text files.`
    : `${entry.path}: this ${what} will be removed from the workspace.`;
  if (!(await confirmDialog(`Delete ${entry.name}?`, message, 'Delete', 'danger'))) return;

  const doomed = entry.kind === 'file'
    ? [entry.path]
    : (await workspace.listAllFiles()).filter((path) => path.startsWith(`${entry.path}/`));
  for (const path of doomed.slice(0, LIMITS.maxOpenTabs * 10)) await captureBeforeDelete(path);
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

// ── Reading files ────────────────────────────────────────────────────────────

// The open tab's text if there is one, otherwise the file. Null for large files.
async function fileText(path) {
  const tab = tabFor(path);
  if (tab) return tab.model.getValue();
  const details = await workspace.stat(path);
  if (details.size > LIMITS.maxSearchFileBytes) return null;
  return decodeFile((await workspace.read(path)).bytes).text;
}

const githubPanelVisible = () => !byId('githubView').hidden;

const SIDEBAR_TITLES = {
  explorer: 'Explorer',
  search: 'Search',
  github: 'Source control',
  problems: 'Problems',
  rewind: 'Rewind',
};

// Clicking the icon of the view that's already open hides the sidebar, as in VS Code.
function activityClick(view, event) {
  const fromBar = Boolean(event?.target?.closest?.('.cb-activity'));
  const open = !byId('workbench').classList.contains('sidebar-hidden');
  if (fromBar && open && byId(`${view}Tab`).getAttribute('aria-selected') === 'true') {
    toggleSidebar();
    return undefined;
  }
  return showSidebarView(view);
}

function showSidebarView(view) {
  ['explorer', 'search', 'github', 'problems', 'rewind'].forEach((name) => {
    byId(`${name}View`).hidden = name !== view;
    byId(`${name}Tab`).setAttribute('aria-selected', String(name === view));
  });
  byId('sideTitle').textContent = SIDEBAR_TITLES[view];
  renderCloseButton();
  byId('workbench').classList.remove('sidebar-hidden');
  if (view === 'search') byId('searchInput').focus();
  if (view === 'github') return githubPanel.open();
  if (view === 'problems') problemsPanel?.render();
  if (view === 'rewind') return rewindPanel?.render();
  return undefined;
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
  'open-folder': () => opener.openFolder(),
  'open-files': () => opener.openFiles(),
  'upload-folder': () => byId('uploadFolderInput').click(),
  'upload-files': () => byId('uploadFilesInput').click(),
  'reopen-folder': () => opener.reopenFolder(),
  'close-workspace': closeWorkspace,
  save: async () => {
    if (activeTab) await saveTab(activeTab);
  },
  'save-all': saveAll,
  download: downloadCurrent,
  'export-zip': exportZip,
  'quick-open': () => quickOpen.show(),
  'toggle-agent': () => agentPanel?.toggle(),
  'toggle-sidebar': toggleSidebar,
  'toggle-terminal': () => terminal?.toggle(),
  'toggle-preview': () => previewPanel?.toggle(),
  'preview-reload': () => previewPanel?.reload(),
  'terminal-switch': () => terminal?.switchMode(),
  'terminal-python': () => terminal?.show('python'),
  'terminal-local': () => terminal?.show('local'),
  'local-connect': () => terminal?.connectFromInput(),
  'terminal-accept-node': () => terminal?.acceptNode(),
  'terminal-restart': () => terminal?.restart(),
  'run-file': runFile,
  'commit-push': () => githubPanel.quickCommit(),
  'toggle-theme': toggleTheme,
  'show-explorer': (event) => activityClick('explorer', event),
  'show-search': (event) => activityClick('search', event),
  'show-github': (event) => activityClick('github', event),
  'show-problems': (event) => activityClick('problems', event),
  'show-rewind': (event) => activityClick('rewind', event),
  'run-project': runProject,
  format: formatActive,
  split: toggleSplit,
  settings: showSettings,
  'file-preview': showFilePreview,
  'viewer-close': () => viewer.close(),
  'viewer-edit': () => viewer.editSource(),
  'viewer-download': () => viewer.download(),
  'open-recent': (event) => projects.showMenu(event),
  'template-react': () => projects.createFromTemplate('react'),
  'template-express': () => projects.createFromTemplate('express'),
  'template-site': () => projects.createFromTemplate('site'),
  'template-python': () => projects.createFromTemplate('python'),
  'replace-all': () => search.replaceAll(),
  'privacy-ledger': () => ledger.show(),
  'terminal-review-deleted': () => terminal?.reviewDeleted(),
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
    if (trigger) guard(() => actions[trigger.dataset.action]?.(event));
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

  opener.attach();
  search.attach();
  quickOpen.attach();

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
  onOpenFile: (path) => guard(() => openAny(path)),
  onRename: (entry) => guard(() => renameEntry(entry)),
  onDelete: (entry) => guard(() => deleteEntry(entry)),
  onNewFile: (directory) => guard(() => newFile(directory)),
  onNewFolder: (directory) => guard(() => newFolder(directory)),
});

// What the extracted modules need. Getters, because these values change over time.
const ctx = {
  storage,
  scratchId: SCRATCH_ID,
  get workspace() { return workspace; },
  get explorer() { return explorer; },
  get terminal() { return terminal; },
  get githubPanel() { return githubPanel; },
  githubPanelVisible: () => githubPanelVisible(),
  guard,
  fileText,
  openFile,
  openAny,
  activateTab,
  tabFor,
  captureVersion,
  replaceContent,
  saveTab,
  isScratch,
  switchWorkspace,
  showSidebarView,
  scheduleSessionSave,
};
const search = createSearch(ctx);
const quickOpen = createQuickOpen(ctx);
const projects = createProjects(ctx);
const opener = createOpening(ctx);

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
  setBadge,
  renderChangeBadge,
  showExplorer: () => showSidebarView('explorer'),
  showGitHub: () => showSidebarView('github'),
  switchWorkspace,
  saveAll,
  syncTabs,
  saveSession,
  ledger,
  compare,
  restoreText,
  restoreAndSave,
  captureVersion,
  showBlame,
  clearBlame,
  moveToBranch,
  forgetBranchState,
  getProjectEnv,
  applyTerminalDeletions,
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

// Commands that also appear in Monaco's F1 list.
const PALETTE = [
  ['Run the open file', 'run-file'],
  ['Close folder or repository', 'close-workspace'],
  ['Run a project script', 'run-project'],
  ['Commit and push', 'commit-push'],
  ['Format with Prettier', 'format'],
  ['Split the editor', 'split'],
  ['Show Rewind', 'show-rewind'],
  ['Show Problems', 'show-problems'],
  ['Open settings', 'settings'],
  ['Show where your code went', 'privacy-ledger'],
];

function makeEditor(host) {
  const created = monaco.editor.create(host, {
    model: null,
    theme: monacoThemeFor(currentTheme()),
    automaticLayout: true,
    fontFamily: 'ui-monospace, "Cascadia Code", "SF Mono", Menlo, Consolas, monospace',
    scrollBeyondLastLine: false,
    renderWhitespace: 'selection',
    bracketPairColorization: { enabled: true },
    // Flags hidden and look-alike characters, which can disguise malicious code.
    unicodeHighlight: { ambiguousCharacters: true, invisibleCharacters: true },
    ...settings.editorOptions(),
  });
  created.onDidChangeCursorPosition(() => {
    if (created === editor) {
      renderStatus();
      scheduleSessionSave();
    }
  });
  created.onDidChangeModel(renderStatus);
  created.onDidFocusEditorText(() => focusEditor(created));
  PALETTE.forEach(([label, action]) => {
    created.addAction({
      id: `codebmax.${action}`,
      label: `CodeBmax: ${label}`,
      run: () => guard(() => actions[action]()),
    });
  });
  return created;
}

function createEditor() {
  codeIntel = new CodeIntel(monaco);
  primaryEditor = makeEditor(byId('editor'));
  editor = primaryEditor;
  problemsPanel = new ProblemsPanel({
    getMonaco: () => monaco,
    pathForUri: (uri) => (tabFor(uri.path.slice(1)) ? uri.path.slice(1) : null),
    onOpen: (path, position) => guard(() => openFile(path, position)),
    setBadge,
  });
  // Markers change on almost every keystroke, so redraw the list at most a few times a second.
  let problemsTimer = null;
  monaco.editor.onDidChangeMarkers(() => {
    window.clearTimeout(problemsTimer);
    problemsTimer = window.setTimeout(() => problemsPanel.render(), 250);
  });
  problemsPanel.render();

  // Go to definition can land in a file that isn't open yet.
  monaco.editor.registerEditorOpener({
    openCodeEditor(source, resource, selection) {
      if (resource.scheme !== 'file') return false;
      const line = selection?.startLineNumber ?? selection?.lineNumber ?? 1;
      const column = selection?.startColumn ?? selection?.column ?? 1;
      guard(() => openFile(resource.path.slice(1), { lineNumber: line, column }));
      return true;
    },
  });

  // Shift+Alt+F, using Prettier for the languages it knows.
  const formatProvider = {
    provideDocumentFormattingEdits: async (model, options) => {
      const path = model.uri.path.slice(1);
      if (!canFormat(path)) return [];
      try {
        const text = await formatText(path, model.getValue(), options.tabSize);
        return [{ range: model.getFullModelRange(), text }];
      } catch (error) {
        toast(`${baseName(path)} couldn't be formatted. Check it for syntax errors.`, 'warning');
        return [];
      }
    },
  };
  ['javascript', 'typescript', 'json', 'css', 'scss', 'less', 'html', 'markdown', 'yaml'].forEach((language) => {
    monaco.languages.registerDocumentFormattingEditProvider(language, formatProvider);
  });
}

async function start() {
  // The CodeBmax Connect helper's link carries its code in the address. It's taken out first.
  const connectPairing = takePairingFromAddress();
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
  rewindPanel = new RewindPanel({
    storage,
    getWorkspaceId: () => workspace.id,
    getActivePath: () => activeTab?.path ?? null,
    pathExists: (path) => workspace.exists(path),
    onCompare: (version) => guard(async () => {
      const text = await storage.getVersionText(version.id);
      if (text === null) {
        toast('This version is no longer stored.', 'warning');
        return;
      }
      await compare({
        title: version.path,
        path: version.path,
        original: text,
        leftLabel: `${version.label}, ${new Date(version.savedAt).toLocaleString()}`,
        rightLabel: 'Your current version',
        actions: [{ label: 'Restore this version', kind: 'primary', run: () => restoreText(version.path, text) }],
      });
    }),
    onRestoreDeleted: (item) => guard(() => restoreDeleted(item)),
  });
  byId('browserNote').hidden = supportsFolderAccess;
  renderStatus();

  await storage.open();
  if (!storage.available) {
    toast('Browser storage is unavailable, so unsaved work can\'t be recovered after closing this tab.', 'warning', 8000);
  }
  await ledger.load();
  await guard(() => projects.renderRecents());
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

  await guard(() => opener.renderReopenButton());
  if (!(await guard(openFromAddress))) await guard(restoreLastSession);
  if (githubPanel.handleCallbackResult()) await guard(() => showSidebarView('github'));
  byId('connectCode').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') guard(() => terminal.connectFromInput());
  });
  if (connectPairing) await guard(() => terminal.show('local'));
  // The helper's link may be opened in a tab that already shows CodeBmax. Only the part
  // after # changes then, which doesn't reload the page.
  window.addEventListener('hashchange', () => {
    if (!window.location.hash.startsWith('#connect=')) return;
    if (takePairingFromAddress()) {
      terminal.stopLocal();
      guard(() => terminal.show('local'));
    }
  });
}

start();
