/* ════════════════════════════════════════════════════════════════
   Heros Chat — memory.js: Settings > Memory
   What Heros remembers about the user: see, search, write, change, import and delete it.
   Uses the helpers of chat.js and tools.js ($, escHtml, showNotification, _toolsPost …) at run time.
   ════════════════════════════════════════════════════════════════ */

const _MEMORY_SOURCES = { chat: 'From a chat', manual: 'Written by you', import: 'Imported' };
let _memories = [];

async function renderMemoryPanel() {
  const box = $('memoryList');
  if (!box) return;
  if (!currentUser) { box.innerHTML = '<p class="panel-lede">Log in to use Memory.</p>'; return; }
  HerosShell.fillSkeleton(box, 'cards');
  try {
    const data = await getJsonResponse(await fetch('/api/memory', { credentials: 'include' }));
    _memories = data.memories;
    $('memoryToggle').classList.toggle('on', data.enabled);
    $('memoryToggle').setAttribute('aria-checked', data.enabled);
    $('memoryCount').textContent = `${_memories.length} of ${data.limit}`;
    $('memoryText').maxLength = data.max_chars;
    _drawMemories();
  } catch (_) { box.textContent = 'Could not load. Please try again.'; }
}

function _drawMemories() {
  const find = $('memorySearch').value.trim().toLowerCase();
  const shown = _memories.filter(m => m.text.toLowerCase().includes(find));
  $('memorySearch').classList.toggle('hidden', _memories.length < 8);
  $('memoryClear').classList.toggle('hidden', !_memories.length);
  $('memoryList').innerHTML = shown.map(m => `
    <div class="help-item" data-memory="${m.id}">
      <div class="help-text-group"><div class="memory-text">${escHtml(m.text)}</div>
        <div class="help-desc">${_MEMORY_SOURCES[m.source] || ''}, ${new Date(m.date).toLocaleDateString()}</div></div>
      <button type="button" class="msg-action" data-edit title="Edit" aria-label="Edit"><i class="fa-solid fa-pen"></i></button>
      <button type="button" class="msg-action" data-delete title="Delete" aria-label="Delete"><i class="fa-regular fa-trash-can"></i></button>
    </div>`).join('')
    || `<p class="memory-empty">${_memories.length ? 'Nothing found.' : 'Nothing yet. Tell Heros about yourself in a chat, or write something above.'}</p>`;
}

async function _memoryDo(url, body, done) {
  try {
    const data = await _toolsPost(url, body);
    if (done) showNotification(typeof done === 'function' ? done(data) : done, 'success');
    await renderMemoryPanel();
    return true;
  } catch (err) { showNotification(err.message, 'error', null, 5000); return false; }
}

async function toggleMemory() {
  if (!currentUser) return;
  const on = !$('memoryToggle').classList.contains('on');
  await _memoryDo('/api/user/settings', { memory_enabled: on }, on ? 'Memory is on' : 'Memory is off. What is saved stays here, but is not used.');
}

function _importMemories(text) {
  return _memoryDo('/api/memory/add', { text, import: true },
    d => `${d.added} ${d.added === 1 ? 'memory' : 'memories'} imported${d.skipped ? `, ${d.skipped} left out (already known, or no room)` : ''}`);
}

function _editMemory(row) {
  const memory = _memories.find(m => m.id === row.dataset.memory);
  const form = document.createElement('form');
  form.className = 'memory-edit';
  form.innerHTML = `<textarea class="modal-textarea" aria-label="Memory" maxlength="500"></textarea>
    <div class="panel-actions"><button type="submit" class="btn btn-sm">Save</button><button type="button" class="btn btn-sm btn-ghost">Cancel</button></div>`;
  form.firstElementChild.value = memory.text;
  form.querySelector('[type=button]').onclick = () => form.replaceWith(row);
  form.onsubmit = (e) => { e.preventDefault(); _memoryDo(`/api/memory/${memory.id}/update`, { text: form.firstElementChild.value }); };
  row.replaceWith(form);
  form.firstElementChild.focus();
}

(function initMemory() {
  const panel = document.getElementById('spanel-memory');
  if (!panel) return;
  panel.querySelector('#memoryForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (await _memoryDo('/api/memory/add', { text: $('memoryText').value }, 'Saved')) $('memoryText').value = '';
  });
  panel.querySelector('#memoryImportForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (await _importMemories($('memoryImportText').value)) { $('memoryImportText').value = ''; $('memoryImport').open = false; }
  });
  panel.querySelector('#memoryPromptCopy').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText($('memoryPrompt').textContent);
      showNotification('Prompt copied. Send it to the other AI.', 'success');
    } catch (_) {       // the browser does not allow it: select the text, so that Ctrl+C works
      getSelection().selectAllChildren($('memoryPrompt'));
      showNotification('Press Ctrl+C to copy the selected prompt', 'info');
    }
  });
  panel.querySelector('#memoryFile').addEventListener('change', async (e) => {
    const file = e.target.files[0];
    e.target.value = '';
    if (file && await _importMemories(await file.text())) $('memoryImport').open = false;
  });
  panel.querySelector('#memorySearch').addEventListener('input', _drawMemories);
  panel.querySelector('#memoryList').addEventListener('click', (e) => {
    const row = e.target.closest('[data-memory]');
    if (!row) return;
    if (e.target.closest('[data-edit]')) _editMemory(row);
    else if (e.target.closest('[data-delete]')) _memoryDo(`/api/memory/${row.dataset.memory}/delete`);
  });
  panel.querySelector('#memoryClear').addEventListener('click', () => {
    showConfirm('Delete everything that Heros remembers about you? This cannot be undone.',
      () => _memoryDo('/api/memory/clear', null, 'Heros forgot everything'), null, 'Delete all', 'Cancel');
  });
})();
