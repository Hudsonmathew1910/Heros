/* ════════════════════════════════════════════════════════════════
   Heros Chat — storage.js: the file manager in Settings, the box to add stored files to a message ("+" > Files),
   and the card in the chat when the storage is full.
   Two spaces: what Heros made (pictures, videos, sounds) and what the user uploaded.
   Uses the helpers of chat.js, tools.js and viewer.js ($, escHtml, showConfirm, _toolsPost …) at run time.
   ════════════════════════════════════════════════════════════════ */

const _SPACES = { made: { title: 'Created by Heros' }, uploads: { title: 'Uploads' } };
const _KINDS = {
  image: { title: 'Pictures', icon: 'fa-image' }, video: { title: 'Videos', icon: 'fa-film' },
  audio: { title: 'Sounds', icon: 'fa-microphone-lines' }, document: { title: 'Documents', icon: 'fa-file-lines' }
};
const _SORTS = {
  newest: ['Newest first', (a, b) => b.date.localeCompare(a.date)], oldest: ['Oldest first', (a, b) => a.date.localeCompare(b.date)],
  biggest: ['Biggest first', (a, b) => b.size - a.size], name: ['Name', (a, b) => a.name.localeCompare(b.name)]
};
let _stored = { spaces: {}, files: [] };

const _kindOf = f => { const kind = (f.type || '').split('/')[0]; return _KINDS[kind] ? kind : 'document'; };
const _mb = bytes => bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

async function _loadStorage() {
  const data = await getJsonResponse(await fetch('/api/storage', { credentials: 'include' }));
  if (data.status !== 'success') throw new Error(data.message);
  return (_stored = data);
}

function _spaceBar(used, limit) {
  const percent = Math.min(100, Math.round(used * 100 / limit));
  return `<div class="space-bar${percent >= 90 ? ' full' : ''}" role="progressbar" aria-label="Used space" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="width:${percent}%"></span></div>`;
}

/* One file in the card of the chat */
function _storedRow(f) {
  const name = f.about || f.name, icon = _KINDS[_kindOf(f)].icon;
  return `<div class="stored-file" data-stored="${f.id}">
    ${_kindOf(f) === 'document' ? `<span class="file-badge-icon"><i class="fa-solid ${icon}"></i></span>`
      : `<button type="button" class="file-badge-icon" data-view-stored="${f.id}" title="Open" aria-label="Open ${escHtml(name)}"><i class="fa-solid ${icon}"></i></button>`}
    <div class="stored-text"><div class="stored-name" title="${escHtml(name)}">${escHtml(name)}</div>
      <div class="help-desc">${_mb(f.size)}, ${new Date(f.date).toLocaleDateString()}</div></div>
    <button type="button" class="msg-action" data-delete-file="${f.id}" title="Delete" aria-label="Delete ${escHtml(name)}"><i class="fa-regular fa-trash-can"></i></button>
  </div>`;
}

/* ── The file manager ── */
/* Draws the stored files into `box`, with search, kinds and sorting. `most` is how many can be chosen.
   `onChoose(files)` is called when the choice changes. Gives { reload, choose }. */
function _fileManager(box, { most = Infinity, onChoose, pick = false }) {
  const view = { word: '', kind: '', sort: 'newest', chosen: new Set() };
  box.innerHTML = `
    <div class="fm-bar">
      <input class="auth-input" type="search" placeholder="Search files" aria-label="Search files" />
      <select class="auth-input" aria-label="Sort files">${Object.entries(_SORTS).map(([id, s]) => `<option value="${id}">${s[0]}</option>`).join('')}</select>
    </div>
    <div class="fm-kinds" role="group" aria-label="Kind of file"></div>
    <div class="fm-grid"></div>`;
  const grid = box.querySelector('.fm-grid'), kinds = box.querySelector('.fm-kinds');
  const chosen = () => _stored.files.filter(f => view.chosen.has(f.id));

  const card = (f) => {
    const kind = _kindOf(f), on = view.chosen.has(f.id), name = escHtml(f.name);
    const face = kind === 'image' ? `<img src="/api/files/${f.id}" alt="" loading="lazy">` : `<i class="fa-solid ${_KINDS[kind].icon}"></i>`;
    // In the box of the message a click chooses. In Settings it opens, and the corner chooses
    const main = pick ? `data-choose="${f.id}" aria-pressed="${on}" aria-label="Choose ${name}"`
      : kind === 'document' ? `data-download="${f.id}" aria-label="Download ${name}"` : `data-view-stored="${f.id}" aria-label="Open ${name}"`;
    return `<div class="fm-file${on ? ' chosen' : ''}">
      <button type="button" class="fm-face" ${main} title="${escHtml(f.about || f.name)}">${face}</button>
      ${pick ? '<span class="fm-check"><i class="fa-solid fa-check"></i></span>'
        : `<button type="button" class="fm-check" data-choose="${f.id}" aria-pressed="${on}" aria-label="Choose ${name}"><i class="fa-solid fa-check"></i></button>`}
      <div class="fm-name" title="${name}">${name}</div>
      <div class="fm-about"><span>${_mb(f.size)}, ${new Date(f.date).toLocaleDateString()}</span>
        ${pick ? '' : `<button type="button" class="msg-action" data-open-chat="${f.chat}" title="Open the chat" aria-label="Open the chat of ${name}"><i class="fa-regular fa-message"></i></button>`}</div>
    </div>`;
  };

  const draw = () => {
    const count = kind => _stored.files.filter(f => _kindOf(f) === kind).length;
    kinds.innerHTML = [['', 'All', _stored.files.length], ...Object.entries(_KINDS).map(([id, k]) => [id, k.title, count(id)])]
      .filter(([id, , n]) => n || !id).map(([id, title, n]) => `<button type="button" class="chip" data-kind="${id}" aria-pressed="${view.kind === id}">${title} <span>${n}</span></button>`).join('');
    const files = _stored.files.filter(f => (!view.kind || _kindOf(f) === view.kind) && `${f.name} ${f.about}`.toLowerCase().includes(view.word))
      .sort(_SORTS[view.sort][1]);
    grid.innerHTML = files.map(card).join('') || `<p class="memory-empty">${_stored.files.length ? 'No file matches.'
      : 'No files yet. What you upload and what Heros makes for you shows up here.'}</p>`;
  };
  const choose = (ids) => { view.chosen = new Set(ids); draw(); onChoose?.(chosen()); };

  box.querySelector('input').oninput = (e) => { view.word = e.target.value.trim().toLowerCase(); draw(); };
  box.querySelector('select').onchange = (e) => { view.sort = e.target.value; draw(); };
  box.onclick = (e) => {
    const btn = e.target.closest('button');
    if (!btn) return;
    const { kind, choose: id, download } = btn.dataset;
    if (kind !== undefined) { view.kind = view.kind === kind ? '' : kind; draw(); kinds.querySelector(`[data-kind="${kind}"]`)?.focus(); }
    else if (id) {
      if (!view.chosen.delete(id)) {
        if (view.chosen.size >= most) { showNotification(`You can add ${most} file${most === 1 ? '' : 's'} at most`, 'info'); return; }
        view.chosen.add(id);
      }
      // Only this card changes: the pictures of the others are not loaded again
      const on = view.chosen.has(id);
      btn.setAttribute('aria-pressed', on);
      btn.closest('.fm-file').classList.toggle('chosen', on);
      onChoose?.(chosen());
    } else if (download) {
      const a = document.createElement('a');
      a.href = `/api/files/${download}`; a.download = _stored.files.find(f => f.id === download).name;
      a.click();
    }
  };
  return {
    choose,
    async reload() {
      HerosShell.fillSkeleton(grid, 'cards');
      try { await _loadStorage(); } catch (_) { grid.innerHTML = '<p class="memory-empty">Could not load. Please try again.</p>'; return false; }
      choose([...view.chosen].filter(id => _stored.files.some(f => f.id === id)));
      return true;
    }
  };
}

/* ── Settings > File manager ── */
let _manager = null;

async function renderStoragePanel() {
  const box = $('storageSpaces');
  if (!box) return;
  if (!currentUser) { _manager = null; box.innerHTML = '<p class="panel-lede">Log in to see your files.</p>'; return; }
  if (!_manager || !box.querySelector('.fm')) {
    box.innerHTML = `<div class="fm-spaces"></div>
      <div class="fm"></div>
      <div class="fm-actions hidden"><span role="status"></span>
        <button type="button" class="btn btn-sm btn-ghost" data-none>Cancel</button>
        <button type="button" class="btn btn-sm btn-outline" data-delete-chosen>Delete</button>
        <button type="button" class="btn btn-sm" data-send-chosen>Add to message</button></div>`;
    const actions = box.querySelector('.fm-actions');
    let chosen = [];
    _manager = _fileManager(box.querySelector('.fm'), { onChoose(files) {
      chosen = files;
      actions.classList.toggle('hidden', !files.length);
      actions.querySelector('span').textContent = `${files.length} chosen, ${_mb(files.reduce((sum, f) => sum + f.size, 0))}`;
    } });
    actions.onclick = async (e) => {
      if (e.target.closest('[data-none]')) _manager.choose([]);
      else if (e.target.closest('[data-send-chosen]')) { if (attachStored(chosen)) { _manager.choose([]); closeModal('personalizationModal'); $('chatInput')?.focus(); } }
      else if (e.target.closest('[data-delete-chosen]') && await _deleteStored(chosen.map(f => f.id))) renderStoragePanel();
    };
  }
  if (!await _manager.reload()) return;
  box.querySelector('.fm-spaces').innerHTML = Object.entries(_SPACES).map(([id, s]) => {
    const space = _stored.spaces[id];
    return `<div class="fm-space"><div><strong>${s.title}</strong> <span>${space.used ? _mb(space.used) : '0 KB'} of ${_mb(space.limit)}</span></div>${_spaceBar(space.used, space.limit)}</div>`;
  }).join('');
}

/* ── "+" > Files: choose stored files for the message ── */
const _MAX_FILES = 5;

/* Put stored files next to the message box. False when there are too many. */
function attachStored(files) {
  files = files.filter(f => !attachedFiles.some(a => a.id === f.id));
  if (attachedFiles.length + files.length > _MAX_FILES) { showNotification(`A message can have ${_MAX_FILES} files at most`, 'warning'); return false; }
  files.forEach(f => {
    const item = { id: f.id, name: f.name, type: f.type || '', size: f.size, available: true };
    attachedFiles.push(item);
    renderChip(item);
  });
  toggleSendBtn();
  return true;
}

function openFilePicker() {
  closePlusMenu();
  if (requireLogin('Your files')) return;
  let modal = $('filePicker');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'filePicker';
    modal.className = 'modal-overlay';
    modal.innerHTML = `
      <div class="modal-panel file-picker" role="dialog" aria-modal="true" aria-label="Choose files">
        <div class="modal-head"><div class="modal-title">Files</div><button type="button" class="modal-close" aria-label="Close"><i class="fa-solid fa-xmark"></i></button></div>
        <div class="modal-body"><div class="fm"></div></div>
        <div class="fm-actions"><button type="button" class="btn btn-sm btn-ghost" data-manage>File manager</button><span></span>
          <button type="button" class="btn btn-sm" data-add disabled>Add</button></div>
      </div>`;
    document.body.appendChild(modal);
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') modal.classList.remove('active'); });
  }
  const add = modal.querySelector('[data-add]'), room = _MAX_FILES - attachedFiles.length;
  let chosen = [];
  add.disabled = true; add.textContent = 'Add';
  const manager = _fileManager(modal.querySelector('.fm'), { pick: true, most: room, onChoose(files) {
    chosen = files;
    add.disabled = !files.length;
    add.textContent = files.length ? `Add ${files.length} file${files.length === 1 ? '' : 's'}` : 'Add';
  } });
  const close = () => { modal.classList.remove('active'); $('chatInput')?.focus(); };
  modal.onclick = (e) => {
    if (e.target === modal || e.target.closest('.modal-close')) close();
    else if (e.target.closest('[data-manage]')) { modal.classList.remove('active'); openSettings('storage'); }
    else if (e.target.closest('[data-add]') && attachStored(chosen)) close();
  };
  modal.classList.add('active');
  modal.querySelector('input').focus();
  manager.reload();
}

/* Ask, delete, and show it everywhere. Gives false when the user does not want to. */
function _deleteStored(ids) {
  return new Promise(done => showConfirm(
    ids.length > 1 ? `Delete these ${ids.length} files? This cannot be undone.` : 'Delete this file? This cannot be undone.',
    async () => {
      try {
        await _toolsPost('/api/files/delete', { ids });
        _fileGone(ids);
        $$('.storage-card').forEach(card => card.refresh());
        done(true);
      } catch (err) { showNotification(err.message, 'error', null, 5000); done(false); }
    }, () => done(false), 'Delete', 'Cancel'));
}

/* The open chat shows at once that a file is gone */
function _fileGone(ids) {
  ids.forEach(id => $$(`.attach-chip[data-id="${id}"] .rm-chip`).forEach(x => x.click()));
  messages.forEach(m => (m.files || []).forEach(f => { if (ids.includes(f.id)) { f.available = false; delete f.dataUrl; } }));
  ids.forEach(id => $$(`#messages [data-file="${id}"]`).forEach(el => {
    const file = messages.flatMap(m => m.files || []).find(f => f.id === id);
    if (file) el.replaceWith(_filesRow([file]).firstElementChild);
  }));
}

/* ── The card in the chat ── */
/* `full` is what the server says: { space, used, limit, needed }. `msg.failed` means that the message was not sent. */
function storageCard(full) {
  const card = document.createElement('div');
  card.className = 'storage-card';
  const upload = full.space === 'uploads';
  const tooBig = full.needed > full.limit;
  let used = full.used;
  const again = (saveFiles) => {
    const msg = messages.findLast(m => m.role === 'user');
    if (!msg || !_resendLastMessage(msg, msg.content, saveFiles)) showNotification('This is no longer the last message. Please send it again.', 'info', null, 5000);
  };
  card.innerHTML = `
    <div class="storage-card-title"><i class="fa-solid fa-hard-drive"></i> ${tooBig ? 'Too big to store' : 'Not enough storage'}</div>
    <p>${tooBig ? `These files need ${_mb(full.needed)}, and your upload storage holds ${_mb(full.limit)}.` : ''}<span class="storage-need"></span></p>
    <div class="space-place"></div>
    <div class="stored-list"></div>
    <div class="panel-actions">
      ${tooBig ? '' : '<button type="button" class="btn btn-sm" data-again disabled>Try again</button>'}
      ${upload ? '<button type="button" class="btn btn-sm btn-outline" data-unsaved>Send without saving</button>' : ''}
      ${tooBig ? '' : '<button type="button" class="btn btn-sm btn-ghost" data-all>All files</button>'}
    </div>`;
  const draw = () => {
    const missing = used + full.needed - full.limit;
    card.querySelector('.storage-need').textContent = missing > 0
      ? `${_SPACES[full.space].title}: ${_mb(used)} of ${_mb(full.limit)} used. Delete at least ${_mb(missing)} to go on.`
      : 'There is enough space now.';
    card.querySelector('.space-place').innerHTML = _spaceBar(used, full.limit);
    card.querySelector('[data-again]').disabled = missing > 0;
    const files = _stored.files.filter(f => f.space === full.space).slice(0, 5);
    card.querySelector('.stored-list').innerHTML = files.map(_storedRow).join('');
  };
  const load = async () => {
    try { used = (await _loadStorage()).spaces[full.space].used; draw(); }
    catch (_) { card.querySelector('.stored-list').textContent = 'Could not load your files. Open Settings > File manager.'; }
  };
  card.addEventListener('click', (e) => {
    const del = e.target.closest('[data-delete-file]');
    if (del) _deleteStored([del.dataset.deleteFile]);
    else if (e.target.closest('[data-again]')) again(true);
    else if (e.target.closest('[data-unsaved]')) again(false);
    else if (e.target.closest('[data-all]')) openSettings('storage');
  });
  // The list makes the card taller, and its buttons must not end up behind the message box
  if (!tooBig) load().then(() => $('messages')?.scrollTo({ top: $('messages').scrollHeight, behavior: 'smooth' }));
  card.refresh = () => { if (!tooBig) load(); };
  return card;
}

(function initStorage() {
  document.getElementById('storageSpaces')?.addEventListener('click', (e) => {
    const chat = e.target.closest('[data-open-chat]');
    if (chat) { closeModal('personalizationModal'); loadChatMessages(chat.dataset.openChat); }
  });
})();
