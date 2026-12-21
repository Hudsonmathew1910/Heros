/* ════════════════════════════════════════════════════════════════
   Heros Chat — viewer.js: a picture or video of the chat in large, with zoom, download and delete
   Opened by anything with data-view (chat.js) or data-view-stored (storage.js).
   ════════════════════════════════════════════════════════════════ */

const _ZOOM = { min: 1, max: 6, step: 1.4 };
let _viewed = null;         // { id, name, zoom, from } of what is open

/* `kind` is "image", "video" or "audio" */
function openMedia({ src, name, id, kind }, from) {
  let box = $('mediaViewer');
  if (!box) box = _makeViewer();
  _viewed = { id, name, zoom: 1, from, kind };
  const stage = box.querySelector('.viewer-stage');
  stage.innerHTML = '';
  const media = document.createElement({ video: 'video', audio: 'audio' }[kind] || 'img');
  if (kind !== 'image') { media.controls = true; media.playsInline = true; media.autoplay = true; }
  else { media.alt = name; media.draggable = false; }
  media.src = src;
  stage.appendChild(media);
  box.querySelector('.viewer-name').textContent = name;
  const link = box.querySelector('a[download]');
  link.href = src; link.download = name;
  box.querySelectorAll('[data-zoom]').forEach(b => b.classList.toggle('hidden', kind !== 'image'));
  box.querySelector('[data-remove]').classList.toggle('hidden', !id);       // a temporary chat stores nothing
  box.classList.add('active');
  _zoomTo(1);
  box.querySelector('[data-close]').focus();
}

function closeMedia() {
  const box = $('mediaViewer');
  if (!box?.classList.contains('active')) return;
  box.classList.remove('active');
  box.querySelector('.viewer-stage').innerHTML = '';                        // stops the video
  if (_viewed?.from?.isConnected) _viewed.from.focus();
  _viewed = null;
}

/* 1 = the whole picture fits. `at` is the point that stays in its place, the middle by default. */
function _zoomTo(zoom, at) {
  const box = $('mediaViewer'), stage = box.querySelector('.viewer-stage'), img = stage.querySelector('img');
  if (!img) return;
  zoom = Math.min(_ZOOM.max, Math.max(_ZOOM.min, zoom));
  const area = stage.getBoundingClientRect(), before = img.getBoundingClientRect();
  const x = (at?.x ?? area.left + area.width / 2), y = (at?.y ?? area.top + area.height / 2);
  const across = (x - before.left) / (before.width || 1), down = (y - before.top) / (before.height || 1);
  _viewed.zoom = zoom;
  if (zoom === 1) { img.style.width = img.style.height = ''; }
  else {
    if (!_viewed.width) _viewed.width = before.width;                       // as it fits into the window
    img.style.width = `${_viewed.width * zoom}px`;
    img.style.height = 'auto';
  }
  stage.classList.toggle('zoomed', zoom > 1);
  const after = img.getBoundingClientRect();
  stage.scrollLeft += after.left + across * after.width - x;
  stage.scrollTop += after.top + down * after.height - y;
  box.querySelector('[data-zoom="fit"]').textContent = `${Math.round(zoom * 100)}%`;
  box.querySelector('[data-zoom="in"]').disabled = zoom >= _ZOOM.max;
  box.querySelector('[data-zoom="out"]').disabled = zoom <= _ZOOM.min;
}

function _zoomBy(way, at) {
  _zoomTo(way === 'fit' ? 1 : _viewed.zoom * (way === 'in' ? _ZOOM.step : 1 / _ZOOM.step), at);
}

function _makeViewer() {
  const box = document.createElement('div');
  box.id = 'mediaViewer';
  box.className = 'media-viewer';
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  box.setAttribute('aria-label', 'Open file');
  box.innerHTML = `
    <div class="viewer-bar">
      <span class="viewer-name"></span>
      <button type="button" data-zoom="out" title="Zoom out" aria-label="Zoom out"><i class="fa-solid fa-magnifying-glass-minus"></i></button>
      <button type="button" data-zoom="fit" title="Fit to the window" aria-label="Fit to the window">100%</button>
      <button type="button" data-zoom="in" title="Zoom in" aria-label="Zoom in"><i class="fa-solid fa-magnifying-glass-plus"></i></button>
      <a download title="Download" aria-label="Download"><i class="fa-solid fa-download"></i></a>
      <button type="button" data-remove title="Delete" aria-label="Delete"><i class="fa-regular fa-trash-can"></i></button>
      <button type="button" data-close title="Close" aria-label="Close"><i class="fa-solid fa-xmark"></i></button>
    </div>
    <div class="viewer-stage"></div>`;
  document.body.appendChild(box);
  const stage = box.querySelector('.viewer-stage');

  box.addEventListener('click', async (e) => {
    const btn = e.target.closest('button');
    if (btn?.dataset.zoom) _zoomBy(btn.dataset.zoom);
    else if (btn?.hasAttribute('data-close') || e.target === stage) closeMedia();
    else if (btn?.hasAttribute('data-remove')) {
      const { id } = _viewed;
      if (!await _deleteStored([id])) return;
      closeMedia();
      if ($('spanel-storage')?.classList.contains('active')) renderStoragePanel();
    }
  });
  stage.addEventListener('dblclick', (e) => { if (e.target.tagName === 'IMG') _zoomTo(_viewed.zoom > 1 ? 1 : 2.5, e); });
  stage.addEventListener('wheel', (e) => {
    if (_viewed?.kind !== 'image') return;
    e.preventDefault();
    _zoomTo(_viewed.zoom * (e.deltaY < 0 ? 1.15 : 1 / 1.15), e);
  }, { passive: false });

  // Drag a zoomed picture with the mouse. Fingers scroll by themselves
  let drag = null;
  stage.addEventListener('pointerdown', (e) => {
    if (e.pointerType !== 'mouse' || e.button || _viewed.zoom === 1) return;
    drag = { x: e.clientX + stage.scrollLeft, y: e.clientY + stage.scrollTop };
    stage.setPointerCapture(e.pointerId);
  });
  stage.addEventListener('pointermove', (e) => {
    if (drag) { stage.scrollLeft = drag.x - e.clientX; stage.scrollTop = drag.y - e.clientY; }
  });
  ['pointerup', 'pointercancel'].forEach(name => stage.addEventListener(name, () => { drag = null; }));

  document.addEventListener('keydown', (e) => {
    if (!box.classList.contains('active') || document.querySelector('.custom-confirm-overlay')) return;
    if (e.key === 'Escape') { e.stopImmediatePropagation(); closeMedia(); }
    else if (e.key === 'Tab') {                                             // stays inside
      const all = [...box.querySelectorAll('button:not(.hidden):not(:disabled), a')], at = all.indexOf(document.activeElement);
      e.preventDefault();
      all[(at + (e.shiftKey ? -1 : 1) + all.length) % all.length].focus();
    } else if (_viewed.kind === 'image' && ['+', '=', '-', '0'].includes(e.key)) _zoomBy({ '-': 'out', 0: 'fit' }[e.key] || 'in');
  }, true);
  return box;
}

document.addEventListener('click', (e) => {
  const btn = e.target.closest?.('[data-view], [data-view-stored]');
  if (!btn) return;
  if (btn.dataset.viewStored) {
    const f = _stored.files.find(f => f.id === btn.dataset.viewStored);
    openMedia({ src: `/api/files/${f.id}`, name: f.name, id: f.id, kind: f.type.split('/')[0] }, btn);
    return;
  }
  const holder = btn.closest('[data-file]'), video = btn.parentElement.querySelector(':scope > video');
  video?.pause();
  openMedia({ src: (video || btn.querySelector('img')).src, name: btn.dataset.view, id: holder?.dataset.file, kind: video ? 'video' : 'image' }, btn);
});
