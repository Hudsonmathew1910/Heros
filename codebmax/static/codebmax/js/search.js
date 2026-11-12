// Search across files, GitHub's whole-repository search, and Replace all.
import { LIMITS } from './config.js';
import { githubApi } from './github-api.js';
import { encodeFile } from './text.js';
import { byId, confirmDialog, createElement, toast } from './ui.js';

const countFiles = (count) => `${count} ${count === 1 ? 'file' : 'files'}`;
const SEARCH_DELAY_MS = 300;

function clipLine(line, column) {
  const start = Math.max(0, column - 40);
  const clipped = line.slice(start, start + LIMITS.maxSearchLineLength).trim();
  return start > 0 ? `...${clipped}` : clipped;
}

// ctx: { storage, workspace, explorer, terminal, githubPanel, githubPanelVisible, guard, fileText,
//        openFile, activateTab, tabFor, captureVersion, replaceContent, saveTab, isScratch, scheduleSessionSave }
export function createSearch(ctx) {
  let run = 0;
  let timer = null;
  // The files the last search matched, which Replace all works on.
  let last = null;

  function renderGroup(path, matches) {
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
        ctx.guard(() => ctx.openFile(path, { lineNumber, column: column + 1 }));
      });
      group.append(row);
    });
    return group;
  }

  async function runSearch() {
    const current = ++run;
    const { workspace } = ctx;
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
    last = { query, matchCase, paths: [] };
    let total = 0;
    let unread = 0;
    let scanned = 0;

    for (const path of files) {
      if (current !== run) return;
      let text;
      try {
        text = await ctx.fileText(path);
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
        if (matches.length > 0) {
          results.append(renderGroup(path, matches));
          last.paths.push(path);
        }
      }
      scanned += 1;
      if (total >= LIMITS.maxSearchResults) break;
      // Yield now and then, so a big project doesn't freeze the page.
      if (scanned % 25 === 0) await new Promise((resolve) => { window.setTimeout(resolve, 0); });
    }
    if (current !== run) return;

    const capped = total >= LIMITS.maxSearchResults ? ` Showing the first ${total}.` : '';
    const skippedNote = unread > 0 ? ` Skipped ${countFiles(unread)} that were large or not text.` : '';
    const limitNote = workspace.searchIsLimited
      ? " This covers files you've opened or changed. Press Enter to search the whole repository."
      : '';
    status.textContent = `${total} ${total === 1 ? 'match' : 'matches'} in ${countFiles(scanned)}.${capped}${skippedNote}${limitNote}`;
    byId('replaceAllBtn').disabled = total === 0;
  }

  // GitHub's own search, which reaches files that haven't been downloaded.
  async function searchWholeRepository() {
    const { workspace } = ctx;
    if (workspace.kind !== 'github') return;
    const query = byId('searchInput').value.trim();
    if (!query) return;
    const status = byId('searchStatus');
    status.textContent = 'Searching the repository on GitHub...';
    const { items, total } = await githubApi.search(workspace.owner, workspace.repo, query);
    const results = byId('searchResults');
    const shown = new Set(last?.paths ?? []);
    items.filter((item) => !shown.has(item.path)).forEach((item) => {
      const group = createElement('div', { className: 'cb-search-group' });
      group.append(createElement('div', { className: 'cb-search-file', text: item.path, attributes: { title: item.path } }));
      (item.fragments.length ? item.fragments : ['']).forEach((fragment) => {
        const row = createElement('button', { className: 'cb-search-row', attributes: { type: 'button' } });
        row.append(createElement('span', {
          className: 'cb-search-text',
          text: fragment.replace(/\s+/g, ' ').slice(0, LIMITS.maxSearchLineLength),
        }));
        row.addEventListener('click', () => ctx.guard(async () => {
          const tab = await ctx.openFile(item.path);
          const match = tab?.model.findMatches(query, false, false, false, null, false)[0];
          if (match) ctx.activateTab(tab, { lineNumber: match.range.startLineNumber, column: match.range.startColumn });
        }));
        group.append(row);
      });
      results.append(group);
      last?.paths.push(item.path);
    });
    byId('replaceAllBtn').disabled = (last?.paths.length ?? 0) === 0;
    status.textContent = `GitHub found ${total} ${total === 1 ? 'file' : 'files'}. GitHub searches the default branch, and new changes can take a while to appear.`;
  }

  // Replaces in every file the last search found, after a review.
  async function replaceAll() {
    if (!last || last.paths.length === 0) return;
    const { workspace } = ctx;
    const { query, matchCase, paths } = last;
    const replacement = byId('replaceInput').value;
    const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), matchCase ? 'g' : 'gi');
    const changes = [];
    for (const path of paths) {
      const text = await ctx.fileText(path).catch(() => null);
      const count = text === null ? 0 : (text.match(pattern) ?? []).length;
      if (count > 0) changes.push({ path, text, count });
    }
    const total = changes.reduce((sum, change) => sum + change.count, 0);
    if (total === 0) {
      toast('Nothing to replace.');
      return;
    }
    const listed = changes.slice(0, 15).map((change) => `${change.path}: ${change.count}`).join('\n');
    const confirmed = await confirmDialog(
      `Replace ${total} ${total === 1 ? 'match' : 'matches'}?`,
      `"${query}" becomes "${replacement}" in ${countFiles(changes.length)}:\n${listed}${changes.length > 15 ? `\nand ${changes.length - 15} more` : ''}\nRewind keeps the old versions.`,
      'Replace all',
    );
    if (!confirmed) return;
    if (workspace.kind === 'folder' && !(await workspace.ensurePermission())) return;
    let done = 0;
    for (const { path, text } of changes) {
      await ctx.captureVersion(path, text, 'Before replace all');
      // A function, so $& and similar in the replacement stay literal.
      const updated = text.replace(pattern, () => replacement);
      const tab = ctx.tabFor(path);
      if (tab) {
        ctx.replaceContent(tab, updated);
        if (await ctx.saveTab(tab)) done += 1;
      } else {
        const bytes = encodeFile(updated, false);
        const { lastModified } = await workspace.write(path, bytes);
        if (ctx.isScratch()) await ctx.storage.saveDraft(workspace.id, path, updated, lastModified);
        await ctx.terminal?.fileSaved(path, bytes);
        done += 1;
      }
    }
    await ctx.explorer.refresh();
    if (ctx.githubPanelVisible()) ctx.githubPanel.render();
    ctx.scheduleSessionSave();
    toast(`Replaced in ${countFiles(done)}.`);
    await runSearch();
  }

  return {
    runSearch,
    replaceAll,
    attach() {
      byId('searchInput').addEventListener('input', () => {
        window.clearTimeout(timer);
        timer = window.setTimeout(() => ctx.guard(runSearch), SEARCH_DELAY_MS);
      });
      byId('searchCase').addEventListener('change', () => ctx.guard(runSearch));
      byId('searchInput').addEventListener('keydown', (event) => {
        if (event.key === 'Enter') ctx.guard(searchWholeRepository);
      });
    },
  };
}
