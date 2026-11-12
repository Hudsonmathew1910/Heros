// Shows a server running in the terminal, in a panel beside the code. The page comes from
// a separate webcontainer-api.io origin, so it can't read Heros, and the sandbox stops it
// from navigating Heros away.
import { preferences } from './storage.js';
import { byId, createElement, toast } from './ui.js';

const PREVIEW_HOST = /^[a-z0-9-]+(--[a-z0-9-]+)*\.[a-z0-9-]+\.webcontainer-api\.io$/i;
// Python web apps are shown from CodeBmax's own sandbox origin (see sandbox.py).
const sandboxOrigin = (() => {
  try {
    return new URL(document.getElementById('cbApp')?.dataset.previewOrigin ?? '').origin;
  } catch (error) {
    return '';
  }
})();

export function isPreviewUrl(value) {
  try {
    const url = new URL(value);
    if (sandboxOrigin && url.origin === sandboxOrigin && url.origin !== window.location.origin) return true;
    return url.protocol === 'https:' && PREVIEW_HOST.test(url.hostname);
  } catch (error) {
    return false;
  }
}

export class PreviewPanel {
  constructor(app) {
    this.app = app;
    this.panel = byId('previewPanel');
    this.frameHost = byId('previewFrameHost');
    this.frame = null;
    this.ports = new Map(); // port > base URL
    // Python previews depend on a service worker that only works inside this page,
    // so they can't open in a tab of their own.
    this.pythonPorts = new Set();
    this.current = null;
    this.setupResizer();
    byId('previewDevice').addEventListener('change', (event) => {
      this.frameHost.dataset.device = event.target.value;
      preferences.set('previewDevice', event.target.value);
    });
    const device = preferences.get('previewDevice', 'desktop');
    byId('previewDevice').value = device;
    this.frameHost.dataset.device = device;
    byId('previewPort').addEventListener('change', (event) => {
      const port = Number(event.target.value);
      this.show(port, '');
    });
  }

  get isOpen() {
    return !this.panel.hidden;
  }

  // A server started listening on a port.
  serverReady(port, url, { python = false } = {}) {
    if (!isPreviewUrl(url)) {
      console.error('CodeBmax refused an unexpected preview address');
      toast("The running server's address wasn't recognized, so it can't be previewed.", 'warning');
      return;
    }
    if (python) this.pythonPorts.add(port);
    else this.pythonPorts.delete(port);
    this.ports.set(port, url);
    this.renderPorts();
    this.show(port, '');
  }

  // A server stopped listening.
  serverClosed(port) {
    this.ports.delete(port);
    this.pythonPorts.delete(port);
    this.renderPorts();
    if (this.current?.port !== port) return;
    const next = [...this.ports.keys()].pop();
    if (next === undefined) this.showStopped();
    else this.show(next, '');
  }

  // Everything stopped because the terminal restarted or the workspace changed.
  reset() {
    this.ports.clear();
    this.pythonPorts.clear();
    this.current = null;
    this.removeFrame();
    this.renderPorts();
    this.setOpen(false);
  }

  show(port, path) {
    const base = this.ports.get(port);
    if (!base) return;
    const url = new URL(path, `${base}/`).href;
    this.current = { port, path, url };
    this.setOpen(true);
    byId('previewPort').value = String(port);
    byId('previewExternal').href = url;
    byId('previewExternal').hidden = this.pythonPorts.has(port);
    byId('previewStopped').hidden = true;
    this.load(url);
  }

  showStopped() {
    this.current = null;
    this.removeFrame();
    byId('previewExternal').hidden = true;
    byId('previewStopped').hidden = false;
  }

  load(url) {
    this.removeFrame();
    const frame = createElement('iframe', {
      className: 'cb-preview-frame',
      attributes: {
        title: 'Preview of your running project',
        allow: 'cross-origin-isolated',
        sandbox: 'allow-scripts allow-same-origin allow-forms allow-modals allow-popups allow-downloads',
        referrerpolicy: 'no-referrer',
      },
    });
    frame.src = url;
    this.frameHost.append(frame);
    this.frame = frame;
  }

  removeFrame() {
    this.frame?.remove();
    this.frame = null;
  }

  reload() {
    if (this.current) this.load(this.current.url);
  }

  renderPorts() {
    const select = byId('previewPort');
    select.replaceChildren(...[...this.ports.keys()].map((port) => (
      createElement('option', { text: `Port ${port}`, attributes: { value: String(port) } })
    )));
    select.hidden = this.ports.size === 0;
    byId('previewToggle').hidden = this.ports.size === 0 && !this.isOpen;
  }

  setOpen(open) {
    this.panel.hidden = !open;
    byId('previewResizer').hidden = !open;
    byId('previewToggle').setAttribute('aria-pressed', String(open));
    byId('previewToggle').hidden = !open && this.ports.size === 0;
    this.app.layoutEditor();
  }

  toggle() {
    this.setOpen(!this.isOpen);
    if (this.isOpen && !this.frame && this.current) this.load(this.current.url);
  }

  setupResizer() {
    const handle = byId('previewResizer');
    const apply = (width) => {
      const area = this.panel.parentElement.offsetWidth;
      const clamped = Math.min(Math.max(width, 240), Math.max(area - 240, 240));
      this.panel.style.setProperty('--cb-preview-w', `${clamped}px`);
      return clamped;
    };
    handle.addEventListener('pointerdown', (event) => {
      handle.setPointerCapture(event.pointerId);
      const start = event.clientX;
      const startWidth = this.panel.offsetWidth;
      // The frame would otherwise swallow the pointer while dragging over it.
      this.frameHost.style.pointerEvents = 'none';
      const onMove = (move) => {
        preferences.set('previewWidth', apply(startWidth + start - move.clientX));
      };
      const onUp = () => {
        this.frameHost.style.pointerEvents = '';
        handle.removeEventListener('pointermove', onMove);
        handle.removeEventListener('pointerup', onUp);
      };
      handle.addEventListener('pointermove', onMove);
      handle.addEventListener('pointerup', onUp);
    });
    const stored = Number(preferences.get('previewWidth', 0));
    if (stored > 0) this.panel.style.setProperty('--cb-preview-w', `${stored}px`);
  }
}
