// Shows images, PDFs and Markdown over the editor area.
import { renderMarkdown } from './markdown.js';
import { baseName } from './paths.js';
import { scriptUrl } from './trusted.js';
import { byId, createElement, downloadBlob, toast } from './ui.js';

const IMAGE_TYPES = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  gif: 'image/gif',
  webp: 'image/webp',
  bmp: 'image/bmp',
  ico: 'image/x-icon',
  avif: 'image/avif',
  svg: 'image/svg+xml',
};
const MAX_VIEW_BYTES = 25 * 1024 * 1024;
const MAX_PDF_PAGES = 50;

const extensionOf = (path) => baseName(path).split('.').pop().toLowerCase();
export const isImagePath = (path) => extensionOf(path) in IMAGE_TYPES;
export const isPdfPath = (path) => extensionOf(path) === 'pdf';
export const isSvgPath = (path) => extensionOf(path) === 'svg';
export const isMarkdownPath = (path) => ['md', 'markdown'].includes(extensionOf(path));

export class FileViewer {
  constructor({ onEditSource }) {
    this.root = byId('fileViewer');
    this.body = byId('fileViewerBody');
    this.onEditSource = onEditSource;
    this.objectUrl = null;
    this.run = 0;
    this.pdfUrl = byId('cbApp').dataset.pdfjsUrl;
    this.pdfWorkerUrl = byId('cbApp').dataset.pdfjsWorkerUrl;
  }

  get isOpen() {
    return !this.root.hidden;
  }

  close() {
    this.run += 1;
    this.root.hidden = true;
    this.body.replaceChildren();
    if (this.objectUrl) URL.revokeObjectURL(this.objectUrl);
    this.objectUrl = null;
  }

  #open(path, { bytes = null, editable = false }) {
    this.close();
    this.root.hidden = false;
    byId('fileViewerTitle').textContent = path;
    byId('fileViewerEdit').hidden = !editable;
    this.editPath = path;
    this.downloadBytes = bytes;
    byId('fileViewerDownload').hidden = !bytes;
    return this.run;
  }

  download() {
    if (this.downloadBytes) downloadBlob(new Blob([this.downloadBytes]), baseName(this.editPath));
  }

  editSource() {
    const path = this.editPath;
    this.close();
    this.onEditSource(path);
  }

  showImage(path, bytes) {
    if (bytes.length > MAX_VIEW_BYTES) throw new Error('too large');
    this.#open(path, { bytes, editable: isSvgPath(path) });
    // An SVG shown through an image element can't run its scripts.
    this.objectUrl = URL.createObjectURL(new Blob([bytes], { type: IMAGE_TYPES[extensionOf(path)] }));
    const image = createElement('img', {
      className: 'cb-viewer-image',
      attributes: { src: this.objectUrl, alt: baseName(path) },
    });
    image.addEventListener('error', () => {
      this.body.replaceChildren(createElement('p', { className: 'cb-viewer-note', text: "This image couldn't be displayed." }));
    });
    this.body.append(image);
  }

  showMarkdown(path, text) {
    this.#open(path, { editable: true });
    const article = createElement('article', { className: 'cb-markdown' });
    article.append(renderMarkdown(text));
    this.body.append(article);
  }

  async showPdf(path, bytes) {
    if (bytes.length > MAX_VIEW_BYTES) throw new Error('too large');
    const run = this.#open(path, { bytes });
    const status = createElement('p', { className: 'cb-viewer-note', text: 'Loading PDF...' });
    this.body.append(status);
    try {
      const pdfjs = await import(new URL(this.pdfUrl, window.location.href).href);
      if (!pdfjs.GlobalWorkerOptions.workerPort) {
        // A worker loaded straight from its file is refused on this isolated page, so
        // start it from a same-origin blob, which inherits the page's isolation headers.
        // Otherwise PDF.js falls back to parsing on the main thread and the page stalls.
        const workerUrl = new URL(this.pdfWorkerUrl, window.location.href).href;
        const blob = new Blob([`import ${JSON.stringify(workerUrl)};`], { type: 'text/javascript' });
        const blobUrl = URL.createObjectURL(blob);
        pdfjs.GlobalWorkerOptions.workerPort = new Worker(scriptUrl(blobUrl), { type: 'module' });
        URL.revokeObjectURL(blobUrl);
      }
      const document_ = await pdfjs.getDocument({ data: bytes.slice(), isEvalSupported: false }).promise;
      status.remove();
      const pages = Math.min(document_.numPages, MAX_PDF_PAGES);
      for (let number = 1; number <= pages && run === this.run; number += 1) {
        const page = await document_.getPage(number);
        const viewport = page.getViewport({ scale: 1.3 });
        const canvas = createElement('canvas', { className: 'cb-viewer-page' });
        canvas.width = viewport.width;
        canvas.height = viewport.height;
        this.body.append(canvas);
        await page.render({ canvas, canvasContext: canvas.getContext('2d'), viewport }).promise;
      }
      if (document_.numPages > pages && run === this.run) {
        this.body.append(createElement('p', {
          className: 'cb-viewer-note',
          text: `Showing the first ${pages} of ${document_.numPages} pages. Use Download for the rest.`,
        }));
      }
    } catch (error) {
      if (run !== this.run) return;
      console.error('CodeBmax could not show a PDF', error);
      status.textContent = "This PDF couldn't be displayed. Use Download to open it elsewhere.";
      if (!status.isConnected) this.body.append(status);
      toast("This PDF couldn't be displayed.", 'warning');
    }
  }
}
