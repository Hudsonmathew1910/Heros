// A side-by-side comparison over the editor area, used for commits, conflicts and Rewind.
import { byId, createElement } from './ui.js';

let nextModelId = 1;

export class DiffView {
  constructor(getMonaco) {
    this.getMonaco = getMonaco;
    this.root = byId('diffView');
    this.editor = null;
    this.models = [];
    this.resolve = null;
    byId('diffClose').addEventListener('click', () => this.close());
  }

  get isOpen() {
    return !this.root.hidden;
  }

  #model(text, path) {
    const monaco = this.getMonaco();
    // The file name goes in the address so Monaco picks the right colors.
    const uri = monaco.Uri.from({ scheme: 'codebmax-diff', path: `/${nextModelId}/${path}` });
    nextModelId += 1;
    return monaco.editor.createModel(text, undefined, uri);
  }

  // actions: [{ label, kind, run(modifiedText) }]. Each closes the view after running.
  // Resolves when the view closes, so callers can wait for the user's decision.
  open({ title, path, original, modified, leftLabel, rightLabel, editable = false, actions = [] }) {
    this.close();
    const monaco = this.getMonaco();
    this.root.hidden = false;
    byId('diffTitle').textContent = title;
    byId('diffLeftLabel').textContent = leftLabel;
    byId('diffRightLabel').textContent = rightLabel;

    this.editor = monaco.editor.createDiffEditor(byId('diffBody'), {
      automaticLayout: true,
      readOnly: !editable,
      originalEditable: false,
      // Side by side whenever there's room, rather than Monaco's default switch at 900px.
      renderSideBySide: byId('diffBody').offsetWidth > 700,
      useInlineViewWhenSpaceIsLimited: false,
      scrollBeyondLastLine: false,
      minimap: { enabled: false },
      fontFamily: 'ui-monospace, "Cascadia Code", "SF Mono", Menlo, Consolas, monospace',
      fontSize: 13,
    });
    const originalModel = this.#model(original, path);
    const modifiedModel = this.#model(modified, path);
    this.models = [originalModel, modifiedModel];
    this.editor.setModel({ original: originalModel, modified: modifiedModel });

    const host = byId('diffActions');
    host.replaceChildren(...actions.map(({ label, kind = 'outline', run }) => {
      const className = `cb-btn cb-btn-small ${kind === 'outline' ? 'cb-btn-outline' : ''} ${kind === 'danger' ? 'cb-btn-danger' : ''}`;
      const button = createElement('button', { className, text: label, attributes: { type: 'button' } });
      button.addEventListener('click', async () => {
        const text = modifiedModel.getValue();
        button.disabled = true;
        try {
          await run(text);
          this.close();
        } finally {
          button.disabled = false;
        }
      });
      return button;
    }));
    return new Promise((resolve) => {
      this.resolve = resolve;
    });
  }

  close() {
    if (this.root.hidden && !this.editor) return;
    this.root.hidden = true;
    this.editor?.setModel(null);
    this.editor?.dispose();
    this.editor = null;
    this.models.forEach((model) => model.dispose());
    this.models = [];
    byId('diffBody').replaceChildren();
    this.resolve?.();
    this.resolve = null;
  }
}
