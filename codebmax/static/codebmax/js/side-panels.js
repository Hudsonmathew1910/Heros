// Sidebar views for Problems and Rewind, plus the privacy ledger.
import { baseName } from './paths.js';
import { byId, createElement, showDialog } from './ui.js';

function relativeTime(timestamp) {
  const seconds = Math.round((Date.now() - timestamp) / 1000);
  if (seconds < 60) return 'just now';
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  return new Date(timestamp).toLocaleDateString();
}

// ── Problems ─────────────────────────────────────────────────────────────────

export class ProblemsPanel {
  constructor({ getMonaco, pathForUri, onOpen, setBadge }) {
    this.setBadge = setBadge;
    this.getMonaco = getMonaco;
    this.pathForUri = pathForUri;
    this.onOpen = onOpen;
    this.root = byId('problemsView');
  }

  collect() {
    const monaco = this.getMonaco();
    const severity = monaco.MarkerSeverity;
    return monaco.editor.getModelMarkers({})
      .filter((marker) => marker.severity >= severity.Warning)
      .map((marker) => ({ ...marker, path: this.pathForUri(marker.resource) }))
      .filter((marker) => marker.path)
      .sort((a, b) => b.severity - a.severity || a.path.localeCompare(b.path) || a.startLineNumber - b.startLineNumber);
  }

  render() {
    const monaco = this.getMonaco();
    const markers = this.collect();
    const errors = markers.filter((marker) => marker.severity === monaco.MarkerSeverity.Error).length;
    const warnings = markers.length - errors;
    this.setBadge('problemsBadge', markers.length, `${markers.length} ${markers.length === 1 ? 'problem' : 'problems'}`);
    byId('statusProblems').textContent = `${errors} ${errors === 1 ? 'error' : 'errors'}, ${warnings} ${warnings === 1 ? 'warning' : 'warnings'}`;
    if (markers.length === 0) {
      this.root.replaceChildren(createElement('p', { className: 'cb-tree-empty', text: 'No problems in your open files.' }));
      return;
    }
    this.root.replaceChildren(...markers.slice(0, 500).map((marker) => {
      const isError = marker.severity === monaco.MarkerSeverity.Error;
      const row = createElement('button', {
        className: 'cb-problem',
        attributes: { type: 'button', title: marker.message },
      });
      row.append(
        createElement('span', { className: `cb-problem-kind ${isError ? 'is-error' : 'is-warning'}`, text: isError ? 'Error' : 'Warning' }),
        createElement('span', { className: 'cb-problem-text', text: marker.message }),
        createElement('span', { className: 'cb-problem-where', text: `${baseName(marker.path)}:${marker.startLineNumber}` }),
      );
      row.addEventListener('click', () => this.onOpen(marker.path, { lineNumber: marker.startLineNumber, column: marker.startColumn }));
      return row;
    }));
  }
}

// ── Rewind ───────────────────────────────────────────────────────────────────

export class RewindPanel {
  constructor({ storage, getWorkspaceId, getActivePath, pathExists, onCompare, onRestoreDeleted }) {
    Object.assign(this, { storage, getWorkspaceId, getActivePath, pathExists, onCompare, onRestoreDeleted });
    this.root = byId('rewindView');
    this.run = 0;
  }

  get isVisible() {
    return !this.root.hidden;
  }

  async render() {
    const run = ++this.run;
    const workspaceId = this.getWorkspaceId();
    const path = this.getActivePath();
    const all = await this.storage.historyForWorkspace(workspaceId);
    if (run !== this.run) return;

    const parts = [createElement('p', {
      className: 'cb-gh-note',
      text: 'Every save is kept here automatically, in this browser, so you can go back to any version.',
    })];
    if (path) {
      parts.push(createElement('h3', { className: 'cb-rewind-title', text: baseName(path), attributes: { title: path } }));
      const versions = all.filter((item) => item.path === path).sort((a, b) => b.savedAt - a.savedAt);
      if (versions.length === 0) {
        parts.push(createElement('p', { className: 'cb-gh-note', text: 'No saved versions yet. Save this file to start its timeline.' }));
      }
      versions.forEach((version, index) => {
        const older = versions[index + 1];
        const change = older ? version.lines - older.lines : null;
        const row = createElement('button', { className: 'cb-rewind-row', attributes: { type: 'button' } });
        row.append(
          createElement('span', { className: 'cb-rewind-when', text: relativeTime(version.savedAt) }),
          createElement('span', { className: 'cb-rewind-label', text: version.label }),
          createElement('span', {
            className: 'cb-rewind-change',
            text: change === null ? '' : `${change >= 0 ? '+' : ''}${change} lines`,
          }),
        );
        row.addEventListener('click', () => this.onCompare(version));
        parts.push(row);
      });
    } else {
      parts.push(createElement('p', { className: 'cb-gh-note', text: 'Open a file to see its timeline.' }));
    }

    // The newest version of anything that no longer exists can be brought back.
    const latest = new Map();
    all.forEach((item) => {
      if (!latest.has(item.path) || latest.get(item.path).savedAt < item.savedAt) latest.set(item.path, item);
    });
    const gone = [];
    for (const item of latest.values()) {
      if (!(await this.pathExists(item.path))) gone.push(item);
    }
    if (run !== this.run) return;
    if (gone.length > 0) {
      parts.push(createElement('h3', { className: 'cb-rewind-title', text: 'Deleted files' }));
      gone.sort((a, b) => b.savedAt - a.savedAt).forEach((item) => {
        const row = createElement('button', {
          className: 'cb-rewind-row',
          attributes: { type: 'button', title: `Restore ${item.path}` },
        });
        row.append(
          createElement('span', { className: 'cb-rewind-when', text: baseName(item.path) }),
          createElement('span', { className: 'cb-rewind-label', text: 'Restore' }),
        );
        row.addEventListener('click', () => this.onRestoreDeleted(item));
        parts.push(row);
      });
    }
    this.root.replaceChildren(...parts);
  }
}

// ── Privacy ledger ───────────────────────────────────────────────────────────

const MAX_LEDGER = 200;

// An honest record of when code left this browser, and where it went.
export class PrivacyLedger {
  constructor(storage) {
    this.storage = storage;
    this.entries = [];
  }

  async load() {
    this.entries = (await this.storage.getLedger()) ?? [];
    this.render();
  }

  add(where, what) {
    const last = this.entries[0];
    if (last && last.where === where && last.what === what) {
      last.count += 1;
      last.at = Date.now();
    } else {
      this.entries.unshift({ where, what, at: Date.now(), count: 1 });
      this.entries.length = Math.min(this.entries.length, MAX_LEDGER);
    }
    this.storage.saveLedger(this.entries);
    this.render();
  }

  render() {
    byId('statusPrivacy').textContent = this.entries.length
      ? `Privacy: ${this.entries.length} ${this.entries.length === 1 ? 'event' : 'events'}`
      : 'Privacy: nothing has left';
  }

  async show() {
    const lines = this.entries.slice(0, 30).map(({ where, what, at, count }) => (
      `${relativeTime(at)}, ${where}: ${what}${count > 1 ? ` (${count} times)` : ''}`
    ));
    const choice = await showDialog({
      title: 'Where your code went',
      message: lines.length
        ? lines.join('\n')
        : 'Nothing has left this browser. Editing files, Rewind and the Python-only terminal all stay here.',
      buttons: [
        ...(lines.length ? [{ label: 'Clear this list', value: 'clear' }] : []),
        { label: 'Close', value: true, kind: 'primary' },
      ],
    });
    if (choice === 'clear') {
      this.entries = [];
      this.storage.saveLedger(this.entries);
      this.render();
    }
  }
}
