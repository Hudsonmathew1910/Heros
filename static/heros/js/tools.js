/* ════════════════════════════════════════════════════════════════
   Heros Chat — tools.js: skills (/), connectors and MCP servers (@)
   The menu above the message box, the steps and files in a reply, and Settings > Skills & Connectors.
   Loaded before chat.js and uses its helpers ($, escHtml, showNotification …) at run time.
   ════════════════════════════════════════════════════════════════ */

/* ════════ DATA ════════ */
let _tools = null;          // { skills, connectors, mcp }
let _toolsFor = null;       // the account it was loaded for

async function loadTools(fresh = false) {
  const who = currentUser?.email || 'guest';
  if (!_tools || fresh || _toolsFor !== who) {
    const data = await getJsonResponse(await fetch('/api/tools', { credentials: 'include' }));
    _tools = data;
    _toolsFor = who;
  }
  return _tools;
}

/* ════════ THE / AND @ MENU ════════ */
let _menuItems = [];
let _menuIndex = 0;
let _menuStart = 0;         // where the / or @ is in the text
let _menuAsked = 0;

/* The /word or @word being typed at the cursor, anywhere in the message. */
function _toolWordAtCursor(inp) {
  const before = inp.value.slice(0, inp.selectionStart);
  const typed = before.match(/(?:^|\s)([/@])([a-z0-9-]*)$/i);
  if (!typed) return null;
  return { kind: typed[1] === '/' ? 'skill' : 'connector', word: typed[2].toLowerCase(), start: before.length - typed[2].length - 1 };
}

async function updateToolMenu() {
  const inp = $('chatInput');
  if (!inp || !_toolWordAtCursor(inp)) { closeToolMenu(); return; }
  const asked = ++_menuAsked;
  let tools;
  try { tools = await loadTools(); } catch (_) { return; }
  const at = _toolWordAtCursor(inp);               // the text may have changed while loading
  if (asked !== _menuAsked || !at) return;

  _menuStart = at.start;
  if (at.kind === 'skill') {
    _menuItems = tools.skills.map(s => ({
      insert: `/${s.name} `, title: `/${s.name}`, text: s.description, icon: 'fa-solid fa-wand-magic-sparkles', find: s.name }));
  } else if (!currentUser) {
    _menuItems = [{ title: 'Log in to use connectors', text: 'Weather, GitHub, Notion and more', icon: 'fa-solid fa-right-to-bracket', find: '', run: showAuthScreen }];
    at.word = '';
  } else {
    // One that is not connected or turned off can be picked too: the reply then has a card to do it
    const item = (c, tag) => ({ insert: `@${c.id} `, title: `@${c.id}`, text: c.description, icon: c.icon, find: `${c.id} ${c.name.toLowerCase()}`, tag });
    _menuItems = [
      ...tools.mcp.filter(s => s.own && s.enabled).map(s => item(s, 'MCP')),
      ...tools.connectors.map(c => item(c, c.ready ? '' : 'Connect')),
      ...tools.mcp.filter(s => !s.own && s.enabled).map(s => item(s, 'MCP')),
      ...tools.mcp.filter(s => !s.enabled).map(s => item(s, 'Turn on'))
    ];
  }
  // Names that start with what was typed come first
  _menuItems = _menuItems.filter(i => i.find.includes(at.word))
    .sort((a, b) => b.find.startsWith(at.word) - a.find.startsWith(at.word));
  _menuIndex = 0;
  _drawToolMenu();
}

function _drawToolMenu() {
  const menu = $('toolMenu');
  if (!menu) return;
  if (!_menuItems.length) { closeToolMenu(); return; }
  menu.innerHTML = _menuItems.map((item, i) => `
    <button type="button" class="tool-item${i === _menuIndex ? ' selected' : ''}" role="option" aria-selected="${i === _menuIndex}" data-index="${i}" tabindex="-1">
      <i class="${escHtml(item.icon)}"></i>
      <span class="tool-item-title">${escHtml(item.title)}</span>
      <span class="tool-item-text">${escHtml(item.text)}</span>
      ${item.tag ? `<span class="badge">${escHtml(item.tag)}</span>` : ''}
    </button>`).join('');
  menu.classList.add('open');
  menu.querySelector('.selected')?.scrollIntoView({ block: 'nearest' });
}

function closeToolMenu() {
  _menuAsked++;
  _menuItems = [];
  $('toolMenu')?.classList.remove('open');
}

function _pickTool(index) {
  const item = _menuItems[index], inp = $('chatInput');
  if (!item || !inp) return;
  const start = _menuStart, end = inp.selectionStart;
  closeToolMenu();
  inp.setRangeText(item.insert || '', start, end, 'end');
  // No double space when the name is put in front of text
  if (item.insert && inp.value[inp.selectionStart] === ' ') inp.setRangeText('', inp.selectionStart, inp.selectionStart + 1, 'end');
  autoResize(inp); toggleSendBtn(); inp.focus();
  if (!item.insert) item.run();
}

/* Called first by handleKey(). True when the menu used the key. */
function toolMenuKey(e) {
  if (!_menuItems.length || e.isComposing) return false;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    _menuIndex = (_menuIndex + (e.key === 'ArrowDown' ? 1 : -1) + _menuItems.length) % _menuItems.length;
    _drawToolMenu();
  } else if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
    const item = _menuItems[_menuIndex], inp = $('chatInput');
    // The whole name is already there: Enter sends the message as usual
    if (e.key === 'Enter' && item.insert && inp.value.slice(_menuStart, inp.selectionStart).toLowerCase() === item.insert.trim()) {
      closeToolMenu();
      return false;
    }
    _pickTool(_menuIndex);
  } else if (e.key === 'Escape') {
    closeToolMenu();
  } else return false;
  e.preventDefault();
  return true;
}

(function initToolMenu() {
  const menu = document.getElementById('toolMenu'), inp = document.getElementById('chatInput');
  if (!menu || !inp) return;
  menu.addEventListener('mousedown', (e) => e.preventDefault());      // keeps the cursor in the box
  menu.addEventListener('click', (e) => {
    const item = e.target.closest('.tool-item');
    if (item) _pickTool(Number(item.dataset.index));
  });
  inp.addEventListener('input', updateToolMenu);
  inp.addEventListener('click', updateToolMenu);
  inp.addEventListener('blur', () => setTimeout(closeToolMenu, 120));
})();

/* ════════ STEPS: what Heros did between a message and its reply ════════ */
const _STEP_NAMES = { skill: 'Skill', connector: 'Connector', mcp: 'MCP', search: 'Search', memory: 'Memory', picture: 'Image', video: 'Video', voice: 'Voice', sound: 'Sound', studio: 'Studio' };

function _stepHTML(s) {
  const running = s.state === 'running';
  const mark = running ? '<span class="step-spinner" role="img" aria-label="Working"></span>'
    : s.state === 'done' ? '<i class="fa-solid fa-check step-ok" role="img" aria-label="Done"></i>'
      : '<i class="fa-solid fa-triangle-exclamation step-bad" role="img" aria-label="Found nothing"></i>';
  const calls = (s.calls || []).map(c => `
    <div class="step-call${c.ok === false ? ' failed' : ''}"><i class="fa-solid fa-wrench"></i><code>${escHtml(c.tool)}</code>
      <span>${escHtml(JSON.stringify(c.input || {}).slice(0, 300))}</span></div>`).join('');
  const result = s.result ? `<pre class="step-result">${escHtml(s.result.replace(/^=== .* ===\n+/, ''))}</pre>` : '';
  const head = `
    <span class="step-icon"><i class="${escHtml(s.icon)}"></i></span>
    <span class="step-kind">${_STEP_NAMES[s.kind] || ''}</span>
    <span class="step-title">${s.kind === 'skill' ? '/' : ''}${escHtml(s.title)}</span>
    <span class="step-input">${escHtml(s.input)}</span>${mark}`;
  if (!calls && !result) return `<div class="step"><div class="step-head">${head}</div></div>`;
  return `<details class="step"><summary class="step-head">${head}</summary><div class="step-body">${calls}${result}</div></details>`;
}

/* "Used 2 skills, 1 connector, 5 searches" */
function _stepsSummary(steps) {
  const count = (kinds, one, many) => {
    const n = new Set(steps.filter(s => kinds.includes(s.kind)).map(s => s.kind === 'search' ? s.id : s.title)).size;
    return n ? [`${n} ${n > 1 ? many : one}`] : [];
  };
  const used = [...count(['skill'], 'skill', 'skills'), ...count(['connector'], 'connector', 'connectors'),
    ...count(['mcp'], 'MCP server', 'MCP servers'), ...count(['search'], 'web search', 'web searches')];
  const memory = steps.findLast(s => s.kind === 'memory');
  const made = steps.filter(s => s.kind === 'picture' && s.state === 'done').length;
  const tried = steps.some(s => s.kind === 'picture');
  const film = steps.find(s => s.kind === 'video');
  const video = film ? (film.state === 'done' ? 'Made a video' : 'Could not make the video') : '';
  const said = steps.filter(s => s.kind === 'voice');
  const voice = said.length ? (said.some(s => s.state === 'done') ? 'Made a voice-over' : 'Could not make the voice-over') : '';
  const effect = steps.find(s => s.kind === 'sound');
  const sound = effect ? (effect.state === 'done' ? 'Made a sound effect' : 'Could not make the sound effect') : '';
  const studio = steps.filter(s => s.kind === 'studio').map(s => s.state === 'done' ? s.made : `Could not make the ${s.what}`);
  const picture = made ? `Made ${made > 1 ? made + ' pictures' : 'a picture'}` : tried ? 'Could not make the picture' : '';
  return [picture, video, voice, sound, ...new Set(studio), used.length ? `Used ${used.join(', ')}` : '', memory ? `Memory: ${memory.title.toLowerCase()}` : ''].filter(Boolean).join(' · ');
}

/* The row that stands between the user's message and the reply. While Heros works every step shows; with the
   finished reply they are folded behind one button. */
function stepsRow(steps, folded = false) {
  const row = document.createElement('div');
  row.className = 'msg-row steps-row';
  row.innerHTML = folded
    ? `<details class="steps-fold"><summary><i class="fa-solid fa-screwdriver-wrench"></i><span>${escHtml(_stepsSummary(steps))}</span><i class="fa-solid fa-chevron-down steps-arrow"></i></summary><div class="steps"></div></details>`
    : '<div class="steps" role="status"></div>';
  updateSteps(row, steps);
  return row;
}

function updateSteps(row, steps) {
  const box = row.querySelector('.steps');
  // Only the steps that changed are drawn again, so an opened one stays open
  steps.forEach((s, i) => {
    const key = JSON.stringify([s.state, s.calls]);
    const old = box.children[i];
    if (old?.dataset.key === key) return;
    const holder = document.createElement('div');
    holder.innerHTML = _stepHTML(s);
    const step = holder.firstElementChild;
    step.dataset.key = key;
    if (old) { step.open = old.open; old.replaceWith(step); } else box.appendChild(step);
  });
}

/* ════════ FILES in a reply: <heros-file name="report.docx">…</heros-file> ════════ */
const _fileTypes = {
  docx: ['Word document', 'fa-file-word'], pdf: ['PDF', 'fa-file-pdf'], xlsx: ['Excel spreadsheet', 'fa-file-excel'],
  pptx: ['PowerPoint presentation', 'fa-file-powerpoint'], csv: ['CSV table', 'fa-file-csv'], html: ['Web page', 'fa-file-code'],
  skill: ['Heros skill', 'fa-wand-magic-sparkles']
};
const _files = new Map();       // id → { name, content }, for the buttons of the cards
const _fileIds = new Map();     // the same file keeps its id when a message is drawn again

const FILE_TAG = /<heros-file name="([^"\n]*)">\n?([\s\S]*?)(<\/heros-file>|$)/g;

function fileCard(name, content, closed, streaming) {
  const ext = name.split('.').pop().toLowerCase();
  const [type, icon] = _fileTypes[ext] || [`${ext.toUpperCase()} file`, 'fa-file-lines'];
  const open = (text, buttons) => `<div class="file-card"><span class="file-card-icon"><i class="fa-solid ${icon}"></i></span>
    <span class="file-card-text"><span class="file-card-name">${escHtml(name)}</span><span class="file-card-type">${text}</span></span>${buttons}</div>`;
  if (!closed && streaming) {
    return open(`Writing… ${content.split(/\s+/).length} words`, '<span class="step-spinner"></span>');
  }
  const key = `${name}\n${content}`;
  if (!_fileIds.has(key)) {
    _fileIds.set(key, _fileIds.size);
    _files.set(_fileIds.get(key), { name, content });
  }
  const id = _fileIds.get(key);
  return open(closed ? type : `${type}, may be incomplete`, `
    <span class="file-card-btns">
      <button type="button" class="btn btn-sm btn-ghost" onclick="previewFile(${id})">Preview</button>
      ${ext === 'skill' ? `<button type="button" class="btn btn-sm" onclick="addMadeSkill(${id})">Add to my skills</button>` : ''}
      <button type="button" class="btn btn-sm${ext === 'skill' ? ' btn-outline' : ''}" onclick="downloadFile(${id}, this)"><i class="fa-solid fa-download"></i> Download</button>
    </span>`);
}

async function downloadFile(id, btn) {
  const file = _files.get(id);
  btn.disabled = true;
  try {
    const res = await fetch('/api/files/make', {
      method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
      body: JSON.stringify(file)
    });
    if (!res.ok || !(res.headers.get('content-disposition') || '').startsWith('attachment')) {
      throw new Error((await getJsonResponse(res)).message || 'Could not make the file');
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(await res.blob());
    a.download = file.name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  } catch (err) { showNotification(err.message, 'error', null, 5000); }
  btn.disabled = false;
}

function previewFile(id) {
  const { name, content } = _files.get(id);
  let modal = $('filePreviewModal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'filePreviewModal';
    modal.className = 'modal-overlay';
    modal.innerHTML = `
      <div class="modal-panel wide file-preview" role="dialog" aria-modal="true" aria-label="Preview">
        <div class="modal-head"><div class="modal-title"></div><button type="button" class="modal-close" aria-label="Close"><i class="fa-solid fa-xmark"></i></button></div>
        <div class="modal-body"></div>
      </div>`;
    document.body.appendChild(modal);
    const close = () => { modal.classList.remove('active'); modal.querySelector('.modal-body').innerHTML = ''; };
    modal.addEventListener('click', (e) => { if (e.target === modal || e.target.closest('.modal-close')) close(); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && modal.classList.contains('active')) close(); });
  }
  const body = modal.querySelector('.modal-body');
  const ext = name.split('.').pop().toLowerCase();
  modal.querySelector('.modal-title').textContent = name;
  body.innerHTML = '';
  if (ext === 'html') {
    const frame = document.createElement('iframe');
    frame.sandbox = 'allow-scripts allow-forms allow-modals';     // without allow-same-origin it cannot touch Heros or the account
    frame.title = name;
    frame.srcdoc = content;
    body.appendChild(frame);
  } else if (['docx', 'pdf', 'pptx', 'xlsx', 'md'].includes(ext)) {
    body.innerHTML = `<div class="bubble">${formatContent(content.replace(/^(Accent|Chart):.*$/gmi, ''))}</div>`;
  } else {
    body.innerHTML = '<pre class="step-result"></pre>';
    body.firstChild.textContent = content;
  }
  modal.classList.add('active');
  modal.querySelector('.modal-close').focus();
}

function addMadeSkill(id) {
  _sendSkill(new File([_files.get(id).content], 'SKILL.md', { type: 'text/markdown' }));
}

/* "+" menu: open Settings > Skills & Connectors on the chosen tab */
function openToolsSettings(tab) {
  closePlusMenu();
  openSettings('tools');
  switchToolsTab(tab);
}

/* ════════ SETTINGS > SKILLS & CONNECTORS ════════ */
function switchToolsTab(name) {
  ['skills', 'connectors', 'mcp'].forEach(n => {
    const on = n === name;
    $('toolPane-' + n)?.classList.toggle('active', on);
    $('toolTab-' + n)?.setAttribute('aria-selected', on);
    if ($('toolTab-' + n)) $('toolTab-' + n).tabIndex = on ? 0 : -1;
  });
}

document.querySelector('#spanel-tools .sub-tabs')?.addEventListener('keydown', (e) => {
  const tabs = [...e.currentTarget.children], at = tabs.indexOf(document.activeElement);
  const to = { ArrowRight: at + 1, ArrowLeft: at - 1 }[e.key];
  if (to === undefined || at < 0) return;
  const tab = tabs[(to + tabs.length) % tabs.length];
  tab.click(); tab.focus();
});

async function renderToolsPanel() {
  if (!document.querySelector('.tool-pane.active')) switchToolsTab('skills');
  const skillBox = $('skillList'), connectorBox = $('connectorList'), mcpBox = $('mcpList');
  if (!skillBox || !connectorBox || !mcpBox) return;
  const boxes = [skillBox, connectorBox, mcpBox];
  boxes.forEach(box => HerosShell.fillSkeleton(box, 'cards'));
  let tools;
  try { tools = await loadTools(true); }
  catch (_) { boxes.forEach(box => { box.textContent = 'Could not load. Please try again.'; }); return; }

  skillBox.innerHTML = tools.skills.map(s => `
    <div class="help-item">
      <div class="help-icon"><i class="fa-solid fa-wand-magic-sparkles"></i></div>
      <div class="help-text-group"><div class="help-title">/${escHtml(s.name)}</div><div class="help-desc">${escHtml(s.description)}</div></div>
      ${s.own ? `<button type="button" class="btn btn-sm btn-outline" data-delete-skill="${escHtml(s.name)}">Delete</button>` : '<span class="badge">Built in</span>'}
    </div>`).join('');

  connectorBox.innerHTML = currentUser ? tools.connectors.map(c => {
    let action = c.ready ? '<span class="badge">Ready</span>' : '<span class="badge">Needs an account</span>';
    if (c.connected) action = `<button type="button" class="btn btn-sm btn-outline" data-disconnect="${c.id}">Disconnect</button>`;
    else if (c.account) action = `<button type="button" class="btn btn-sm" data-connect="${c.id}">Connect</button>`;
    return `
    <div class="help-item" data-connector="${c.id}">
      <div class="help-icon"><i class="${escHtml(c.icon)}"></i></div>
      <div class="help-text-group"><div class="help-title">${escHtml(c.name)} <span class="tool-handle">@${c.id}</span></div><div class="help-desc">${escHtml(c.description)}</div></div>
      ${action}
    </div>`;
  }).join('') : '<p class="panel-lede">Log in to use connectors.</p>';

  mcpBox.innerHTML = currentUser ? tools.mcp.map(s => {
    const unused = s.own ? s.tools.filter(t => !t.used).length : 0;
    const about = !s.own ? escHtml(s.description) : `${escHtml(s.description)}<br>${escHtml(s.host)}, ${s.tools.length} tool${s.tools.length === 1 ? '' : 's'}` +
      (unused ? `. ${unused} can change things and ${unused === 1 ? 'is' : 'are'} not used. <button type="button" class="link-btn" data-allow="${s.id}">Allow all</button>`
        : s.allow_all ? '. All allowed. ' + `<button type="button" class="link-btn" data-restrict="${s.id}">Only reading</button>` : '');
    return `
    <div class="help-item">
      <div class="help-icon"><i class="${escHtml(s.icon)}"></i></div>
      <div class="help-text-group"><div class="help-title">${escHtml(s.name)} <span class="tool-handle">@${s.id}</span></div><div class="help-desc">${about}</div></div>
      ${s.own ? `<button type="button" class="btn btn-sm btn-outline" data-delete-mcp="${s.id}">Delete</button>` : ''}
      <input type="checkbox" class="mcp-switch" role="switch" data-mcp="${s.id}" ${s.enabled ? 'checked' : ''} aria-label="Use ${escHtml(s.name)}" />
    </div>`;
  }).join('') : '<p class="panel-lede">Log in to use MCP servers.</p>';
}

async function _toolsPost(url, body) {
  const options = { method: 'POST', credentials: 'include', headers: { 'X-CSRFToken': getCsrfToken() } };
  if (body instanceof FormData) options.body = body;
  else if (body) { options.body = JSON.stringify(body); options.headers['Content-Type'] = 'application/json'; }
  const data = await getJsonResponse(await fetch(url, options));
  if (data.status !== 'success') throw new Error(data.message || 'Something went wrong');
  return data;
}

function uploadSkill(input) {
  const file = input.files[0];
  input.value = '';                     // so the same file can be chosen again
  if (file) _sendSkill(file);
}

async function _sendSkill(file) {
  if (!currentUser) { showNotification('Log in to add your own skills', 'info'); return; }
  const form = new FormData();
  form.append('file', file);
  try {
    const data = await _toolsPost('/api/skills/upload', form);
    const left = data.skipped.length ? ` Not used: ${data.skipped.slice(0, 3).join(', ')}${data.skipped.length > 3 ? '…' : ''}` : '';
    showNotification(`Skill added. Heros uses it when it fits, or type /${data.name}.${left}`, 'success', null, left ? 7000 : 4500);
    loadTools(true).catch(() => {});
    renderToolsPanel();
  } catch (err) { showNotification(err.message, 'error', null, 6000); }
}

/* A form for the key of a connector or the token of an MCP server. `c` is one of /api/tools, or of the card below. */
function _tokenForm(c, onDone) {
  const form = document.createElement('form');
  form.className = 'token-form';
  const link = c.token_url ? ` <a href="${escHtml(c.token_url)}" target="_blank" rel="noopener">Open ${escHtml(c.name)}</a>` : '';
  form.innerHTML = `
    <p>${escHtml(c.token_help || `Paste the token that ${c.name} gave you.`)}${link}</p>
    <div class="token-form-row">
      <input type="password" class="auth-input" placeholder="Paste the key here" autocomplete="off" aria-label="${escHtml(c.name)} key" />
      <button type="submit" class="btn btn-sm">Connect</button>
    </div>
    <p class="form-error" role="alert"></p>`;
  form.onsubmit = async (e) => {
    e.preventDefault();
    const btn = form.querySelector('button'), problem = form.querySelector('.form-error');
    btn.disabled = true; btn.textContent = 'Checking…'; problem.textContent = '';
    try {
      await _toolsPost(c.mcp ? `/api/mcp/${c.id}/update` : `/api/connectors/${c.id}/connect`, { token: form.querySelector('input').value });
      showNotification(`${c.name} connected`, 'success');
      onDone();
    } catch (err) { problem.textContent = err.message; }
    btn.disabled = false; btn.textContent = 'Connect';
  };
  return form;
}

function _showTokenForm(id) {
  const row = document.querySelector(`[data-connector="${id}"]`);
  if (!row || row.nextElementSibling?.classList.contains('token-form')) return;
  const form = _tokenForm(_tools.connectors.find(c => c.id === id), renderToolsPanel);
  row.after(form);
  form.querySelector('input').focus();
}

/* ── The card in the chat: connect what the message needs, then send it again ── */
/* `options` is what the server says: [{ id, name, icon, description, mcp, action, again, token_help, token_url }]. */
function connectCard(options) {
  const card = document.createElement('div');
  card.className = 'connect-card';
  const done = () => {
    loadTools(true).catch(() => {});
    const msg = messages.findLast(m => m.role === 'user');
    if (msg && _resendLastMessage(msg, msg.content)) return;
    card.innerHTML = '<p><i class="fa-solid fa-check step-ok"></i> Connected. Send your message again.</p>';
  };
  options.forEach(c => {
    const row = document.createElement('div');
    row.className = 'connect-option';
    row.innerHTML = `<div class="help-icon"><i class="${escHtml(c.icon)}"></i></div>
      <div class="help-text-group"><div class="help-title">${escHtml(c.name)} <span class="tool-handle">@${escHtml(c.id)}</span></div><div class="help-desc">${escHtml(c.description)}</div></div>
      <button type="button" class="btn btn-sm">${c.action === 'on' ? 'Turn on' : c.again ? 'Connect again' : 'Connect'}</button>`;
    card.appendChild(row);
    const btn = row.querySelector('button');
    const open = () => {
      card.querySelectorAll('.token-form').forEach(f => f.remove());
      const form = _tokenForm(c, done);
      row.after(form);
      return form;
    };
    btn.onclick = async () => {
      if (c.action !== 'on') { open().querySelector('input').focus(); return; }
      btn.disabled = true;
      try { await _toolsPost(`/api/mcp/${c.id}/update`, { enabled: true }); done(); }
      catch (err) { btn.disabled = false; showNotification(err.message, 'error', null, 5000); }
    };
    if (options.length === 1 && c.action !== 'on') { open(); btn.remove(); }
  });
  return card;
}

document.getElementById('spanel-tools')?.addEventListener('click', async (e) => {
  const btn = e.target.closest('button');
  if (!btn) return;
  const { deleteSkill, connect, disconnect, deleteMcp, allow, restrict } = btn.dataset;
  if (connect) { _showTokenForm(connect); return; }
  const [url, done, body] =
    deleteSkill ? [`/api/skills/${deleteSkill}/delete`, 'Skill deleted']
      : disconnect ? [`/api/connectors/${disconnect}/disconnect`, 'Disconnected']
        : deleteMcp ? [`/api/mcp/${deleteMcp}/delete`, 'MCP server deleted']
          : allow ? [`/api/mcp/${allow}/update`, 'Heros may now use all its tools, also those that change things', { allow_all: true }]
            : restrict ? [`/api/mcp/${restrict}/update`, 'Heros only uses tools that read', { allow_all: false }] : [];
  if (!url) return;
  btn.disabled = true;
  try {
    await _toolsPost(url, body);
    showNotification(done, 'success');
    renderToolsPanel();
  } catch (err) { btn.disabled = false; showNotification(err.message, 'error'); }
});

document.getElementById('mcpList')?.addEventListener('change', async (e) => {
  const box = e.target, id = box.dataset.mcp;
  if (!id) return;
  box.disabled = true;
  try {
    await _toolsPost(`/api/mcp/${id}/update`, { enabled: box.checked });
    _tools.mcp.find(s => s.id === id).enabled = box.checked;
  } catch (err) { box.checked = !box.checked; showNotification(err.message, 'error'); }
  box.disabled = false;
});

document.getElementById('mcpForm')?.addEventListener('submit', async (e) => {
  e.preventDefault();
  const form = e.target, btn = form.querySelector('[type=submit]');
  const { name, url, token, description, allow_all } = form.elements;
  btn.disabled = true;
  btn.textContent = 'Connecting…';
  try {
    const data = await _toolsPost('/api/mcp/add', {
      name: name.value, url: url.value, token: token.value, description: description.value, allow_all: allow_all.checked });
    const usable = allow_all.checked ? data.tools : data.reading;
    showNotification(usable ? `Added with ${usable} usable tool${usable === 1 ? '' : 's'}. Type @${data.id} to use it.`
      : 'Added, but none of its tools says that it only reads. Press "Allow all" if you trust it.', usable ? 'success' : 'info', null, 7000);
    form.reset();
    $('mcpAdd').open = false;
    renderToolsPanel();
  } catch (err) { showNotification(err.message, 'error', null, 7000); }
  btn.disabled = false;
  btn.textContent = 'Connect';
});
