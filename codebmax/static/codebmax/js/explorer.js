// The file tree. Folders load when expanded, so large projects open quickly.
import { byId, createElement, describeError, toast } from './ui.js';

export class Explorer {
  constructor({ onOpenFile, onRename, onDelete, onNewFile, onNewFolder }) {
    this.tree = byId('fileTree');
    this.contextMenu = byId('contextMenu');
    this.handlers = { onOpenFile, onRename, onDelete, onNewFile, onNewFolder };
    this.workspace = null;
    this.expanded = new Set();
    this.selectedPath = null;
    this.renderToken = 0;

    this.tree.addEventListener('click', (event) => this.#handleClick(event));
    this.tree.addEventListener('keydown', (event) => this.#handleKeydown(event));
    this.tree.addEventListener('contextmenu', (event) => this.#handleContextMenu(event));
    document.addEventListener('click', () => this.#hideContextMenu());
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') this.#hideContextMenu();
    });
  }

  setWorkspace(workspace) {
    this.workspace = workspace;
    this.expanded.clear();
    this.selectedPath = null;
    return this.refresh();
  }

  async refresh() {
    if (!this.workspace) return;
    const token = ++this.renderToken;
    const fragment = document.createDocumentFragment();
    const count = await this.#appendDirectory(fragment, '', 0, token);
    if (token !== this.renderToken) return; // A newer refresh has started.
    this.tree.replaceChildren(fragment);
    if (count === 0) {
      this.tree.append(createElement('p', { className: 'cb-tree-empty', text: 'No files yet.' }));
    }
    this.#setRovingFocus();
  }

  async #appendDirectory(parent, directory, depth, token) {
    let entries;
    try {
      entries = await this.workspace.list(directory);
    } catch (error) {
      parent.append(createElement('p', { className: 'cb-tree-empty', text: describeError(error) }));
      return 0;
    }
    for (const entry of entries) {
      if (token !== this.renderToken) return 0;
      parent.append(this.#row(entry, depth));
      if (entry.kind === 'directory' && this.expanded.has(entry.path)) {
        await this.#appendDirectory(parent, entry.path, depth + 1, token);
      }
    }
    return entries.length;
  }

  #row(entry, depth) {
    const isDirectory = entry.kind === 'directory';
    const row = createElement('div', {
      className: `cb-tree-row ${isDirectory ? 'is-directory' : 'is-file'}`,
      attributes: { role: 'treeitem', tabindex: '-1', title: entry.path, 'aria-level': String(depth + 1) },
    });
    row.dataset.path = entry.path;
    row.dataset.kind = entry.kind;
    row.dataset.name = entry.name;
    row.style.setProperty('--depth', String(depth));
    if (isDirectory) {
      const open = this.expanded.has(entry.path);
      row.setAttribute('aria-expanded', String(open));
      row.classList.toggle('is-open', open);
    }
    if (entry.path === this.selectedPath) {
      row.classList.add('is-selected');
      row.setAttribute('aria-selected', 'true');
    }
    row.append(
      createElement('span', { className: 'cb-tree-chevron', attributes: { 'aria-hidden': 'true' } }),
      createElement('span', { className: 'cb-tree-name', text: entry.name }),
    );
    return row;
  }

  select(path) {
    this.selectedPath = path;
    this.tree.querySelectorAll('.cb-tree-row').forEach((row) => {
      const selected = row.dataset.path === path;
      row.classList.toggle('is-selected', selected);
      if (selected) row.setAttribute('aria-selected', 'true');
      else row.removeAttribute('aria-selected');
    });
    this.#setRovingFocus();
  }

  // Keeps Tab landing on one row, and arrow keys move between rows.
  #setRovingFocus() {
    const rows = [...this.tree.querySelectorAll('.cb-tree-row')];
    rows.forEach((row) => row.setAttribute('tabindex', '-1'));
    const current = rows.find((row) => row.dataset.path === this.selectedPath) ?? rows[0];
    if (current) current.setAttribute('tabindex', '0');
  }

  async #toggleDirectory(path) {
    if (this.expanded.has(path)) this.expanded.delete(path);
    else this.expanded.add(path);
    await this.refresh();
    this.tree.querySelector(`[data-path="${CSS.escape(path)}"]`)?.focus();
  }

  #activate(row) {
    this.select(row.dataset.path);
    if (row.dataset.kind === 'directory') {
      this.#toggleDirectory(row.dataset.path).catch((error) => toast(describeError(error), 'error'));
    } else {
      this.handlers.onOpenFile(row.dataset.path);
    }
  }

  #handleClick(event) {
    const row = event.target.closest('.cb-tree-row');
    if (row) this.#activate(row);
  }

  #handleKeydown(event) {
    const row = event.target.closest('.cb-tree-row');
    if (!row) return;
    const rows = [...this.tree.querySelectorAll('.cb-tree-row')];
    const index = rows.indexOf(row);
    const entry = { path: row.dataset.path, kind: row.dataset.kind, name: row.dataset.name };
    const isDirectory = entry.kind === 'directory';
    const moveTo = (target) => {
      if (!target) return;
      rows.forEach((item) => item.setAttribute('tabindex', '-1'));
      target.setAttribute('tabindex', '0');
      target.focus();
    };

    switch (event.key) {
      case 'Enter':
      case ' ':
        this.#activate(row);
        break;
      case 'ArrowDown':
        moveTo(rows[index + 1]);
        break;
      case 'ArrowUp':
        moveTo(rows[index - 1]);
        break;
      case 'ArrowRight':
        if (isDirectory && !this.expanded.has(entry.path)) this.#activate(row);
        else return;
        break;
      case 'ArrowLeft':
        if (isDirectory && this.expanded.has(entry.path)) this.#activate(row);
        else return;
        break;
      case 'F2':
        this.handlers.onRename(entry);
        break;
      case 'Delete':
        this.handlers.onDelete(entry);
        break;
      default:
        return;
    }
    event.preventDefault();
  }

  #handleContextMenu(event) {
    event.preventDefault();
    const row = event.target.closest('.cb-tree-row');
    const entry = row
      ? { path: row.dataset.path, kind: row.dataset.kind, name: row.dataset.name }
      : null;
    const directory = entry ? (entry.kind === 'directory' ? entry.path : null) : '';
    const items = [];
    if (directory !== null) {
      items.push(['New file', () => this.handlers.onNewFile(directory)]);
      items.push(['New folder', () => this.handlers.onNewFolder(directory)]);
    }
    if (entry) {
      if (entry.kind === 'file' || this.workspace.canRenameDirectories) {
        items.push(['Rename', () => this.handlers.onRename(entry)]);
      }
      items.push(['Delete', () => this.handlers.onDelete(entry)]);
    }
    this.#showContextMenu(items, event.clientX, event.clientY);
  }

  showMenu(items, x, y) {
    this.#showContextMenu(items, x, y);
  }

  #showContextMenu(items, x, y) {
    this.contextMenu.replaceChildren(...items.map(([label, action]) => {
      const button = createElement('button', { text: label, attributes: { type: 'button', role: 'menuitem' } });
      button.addEventListener('click', action);
      return button;
    }));
    this.contextMenu.hidden = false;
    const { offsetWidth: width, offsetHeight: height } = this.contextMenu;
    this.contextMenu.style.left = `${Math.min(x, window.innerWidth - width - 8)}px`;
    this.contextMenu.style.top = `${Math.min(y, window.innerHeight - height - 8)}px`;
    this.contextMenu.querySelector('button')?.focus();
  }

  #hideContextMenu() {
    this.contextMenu.hidden = true;
  }
}
