// Recent projects and starter templates.
import { TEMPLATES } from './templates.js';
import { byId, createElement, toast } from './ui.js';
import { FolderWorkspace, MemoryWorkspace } from './workspace.js';

const RECENT_KINDS = { github: 'GitHub', folder: 'Local folder', browser: 'In this browser' };
const MAX_RECENTS = 12;

const recentKey = (item) => (item.kind === 'github'
  ? `github:${item.github.owner}/${item.github.name}`
  : `${item.kind}:${item.id ?? item.name}`);

function recentLabel(item) {
  if (item.kind === 'github') return `${item.github.owner}/${item.github.name}`;
  return item.name;
}

// ctx: { storage, scratchId, workspace, githubPanel, explorer, guard, switchWorkspace, showSidebarView, openFile }
export function createProjects(ctx) {
  async function open(item) {
    if (item.kind === 'github') {
      if (!(await ctx.githubPanel.restore(item.github))) await ctx.showSidebarView('github');
    } else if (item.kind === 'folder') {
      const candidate = new FolderWorkspace(item.handle);
      if (await candidate.ensurePermission()) {
        await ctx.switchWorkspace(candidate);
        await ctx.storage.saveLastFolder(item.handle);
      } else {
        toast('The browser needs your permission to open this folder.', 'error');
      }
    } else {
      await ctx.switchWorkspace(new MemoryWorkspace(item.name, item.id));
    }
  }

  async function renderRecents() {
    const recents = await ctx.storage.getRecents();
    byId('recentSection').hidden = recents.length === 0;
    byId('recentProjects').replaceChildren(...recents.map((item) => {
      const row = createElement('button', { className: 'cb-recent', attributes: { type: 'button' } });
      row.append(
        createElement('span', { className: 'cb-recent-name', text: recentLabel(item) }),
        createElement('span', { className: 'cb-recent-kind', text: RECENT_KINDS[item.kind] }),
      );
      row.addEventListener('click', () => ctx.guard(() => open(item)));
      return row;
    }));
  }

  return {
    renderRecents,

    // Puts the current project at the top of the recent list.
    async remember(session) {
      if (session.kind === 'browser' && session.id === ctx.scratchId) return;
      const { workspace } = ctx;
      const item = session.kind === 'folder'
        ? { kind: 'folder', name: workspace.name, handle: workspace.root }
        : session;
      const recents = await ctx.storage.getRecents();
      if (recents[0] && recentKey(recents[0]) === recentKey(item)) return;
      const others = recents.filter((other) => recentKey(other) !== recentKey(item));
      await ctx.storage.saveRecents([item, ...others].slice(0, MAX_RECENTS));
      await renderRecents();
    },

    async showMenu(event) {
      const recents = await ctx.storage.getRecents();
      if (recents.length === 0) {
        toast('Projects you open will be listed here.');
        return;
      }
      const box = byId('fileMenuBtn').getBoundingClientRect();
      ctx.explorer.showMenu(
        recents.map((item) => [recentLabel(item), () => ctx.guard(() => open(item))]),
        event?.clientX ?? box.left,
        event?.clientY ?? box.bottom,
      );
    },

    isTemplate: (key) => Object.hasOwn(TEMPLATES, key),

    async createFromTemplate(key) {
      const template = TEMPLATES[key];
      if (!template) return;
      const recents = await ctx.storage.getRecents();
      const taken = new Set(recents.map((item) => item.id));
      let name = template.name;
      for (let copy = 2; taken.has(`project:${name}`); copy += 1) name = `${template.name}-${copy}`;
      const id = `project:${name}`;
      await Promise.all(Object.entries(template.files).map(
        ([path, text]) => ctx.storage.saveDraft(id, path, text, Date.now()),
      ));
      if (await ctx.switchWorkspace(new MemoryWorkspace(name, id))) {
        await ctx.openFile(template.main);
        toast(`${template.label} is ready. It's stored in this browser.`);
      }
    },
  };
}
