// Go to file (Ctrl+P): fuzzy matching over every path in the workspace.
import { LIMITS } from './config.js';
import { baseName, parentPath } from './paths.js';
import { byId, createElement } from './ui.js';

// Returns a score for a subsequence match, or -1. Names score above folders.
export function fuzzyScore(path, query) {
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

// ctx: { workspace, guard, openAny }
export function createQuickOpen(ctx) {
  let files = [];
  let index = 0;

  function choose(path) {
    byId('quickOpen').close();
    ctx.guard(() => ctx.openAny(path));
  }

  function render() {
    const query = byId('quickOpenInput').value.trim().toLowerCase();
    const results = query
      ? files
        .map((path) => ({ path, score: fuzzyScore(path, query) }))
        .filter((item) => item.score !== -1)
        .sort((a, b) => b.score - a.score)
        .map((item) => item.path)
      : files;
    const shown = results.slice(0, LIMITS.maxQuickOpenResults);
    index = Math.min(index, Math.max(shown.length - 1, 0));

    const container = byId('quickOpenResults');
    container.replaceChildren(...shown.map((path, position) => {
      const row = createElement('button', {
        className: `cb-quick-row${position === index ? ' is-active' : ''}`,
        attributes: { type: 'button', role: 'option', 'aria-selected': String(position === index), tabindex: '-1' },
      });
      row.dataset.path = path;
      row.append(
        createElement('span', { className: 'cb-quick-name', text: baseName(path) }),
        createElement('span', { className: 'cb-quick-dir', text: parentPath(path) }),
      );
      row.addEventListener('click', () => choose(path));
      return row;
    }));
    if (shown.length === 0) {
      container.append(createElement('p', { className: 'cb-quick-empty', text: 'No matching files.' }));
    }
    container.querySelector('.is-active')?.scrollIntoView({ block: 'nearest' });
  }

  function handleKeydown(event) {
    const rows = [...byId('quickOpenResults').querySelectorAll('.cb-quick-row')];
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (rows.length === 0) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      index = (index + step + rows.length) % rows.length;
      render();
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const path = rows[index]?.dataset.path;
      if (path) choose(path);
    }
  }

  return {
    async show() {
      const dialog = byId('quickOpen');
      const input = byId('quickOpenInput');
      input.value = '';
      index = 0;
      files = [];
      render();
      dialog.showModal();
      input.focus();
      files = await ctx.workspace.listAllFiles();
      if (dialog.open) render();
    },
    attach() {
      byId('quickOpenInput').addEventListener('input', () => {
        index = 0;
        render();
      });
      byId('quickOpenInput').addEventListener('keydown', handleKeydown);
    },
  };
}
