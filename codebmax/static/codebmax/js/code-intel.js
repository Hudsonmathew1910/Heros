// Lets Monaco see the whole project, for go to definition and autocomplete across files.
import { LIMITS } from './config.js';
import { decodeFile } from './text.js';

const SCRIPT = /\.(?:[cm]?[jt]s|jsx|tsx)$/i;
const MAX_FILES = 300;
const MAX_FILE_BYTES = 256 * 1024;

export class CodeIntel {
  constructor(monaco) {
    this.monaco = monaco;
    this.languages = monaco.typescript ?? monaco.languages.typescript;
    this.libs = [];
    this.run = 0;
    this.available = Boolean(this.languages?.typescriptDefaults);
    if (!this.available) return;
    // There's no node_modules here, so errors about imports would mostly be false.
    const diagnostics = { noSemanticValidation: true, noSyntaxValidation: false };
    const compiler = {
      allowJs: true,
      allowNonTsExtensions: true,
      allowSyntheticDefaultImports: true,
      esModuleInterop: true,
      jsx: this.languages.JsxEmit?.Preserve ?? 1,
      module: this.languages.ModuleKind?.ESNext ?? 99,
      moduleResolution: this.languages.ModuleResolutionKind?.NodeJs ?? 2,
      target: this.languages.ScriptTarget?.ESNext ?? 99,
    };
    [this.languages.typescriptDefaults, this.languages.javascriptDefaults].forEach((defaults) => {
      defaults.setDiagnosticsOptions(diagnostics);
      defaults.setCompilerOptions(compiler);
      defaults.setEagerModelSync(true);
    });
  }

  uriFor(path) {
    return this.monaco.Uri.from({ scheme: 'file', path: `/${path}` });
  }

  clear() {
    this.run += 1;
    this.libs.forEach((lib) => lib.forEach((item) => item.dispose()));
    this.libs = [];
  }

  // Runs in the background, so a large project doesn't slow opening it.
  async load(workspace) {
    this.clear();
    if (!this.available) return 0;
    // GitHub would need a download per file, so only opened files take part there.
    if (workspace.kind === 'github') return 0;
    const run = this.run;
    const paths = (await workspace.listAllFiles()).filter((path) => SCRIPT.test(path)).slice(0, MAX_FILES);
    let loaded = 0;
    for (const path of paths) {
      if (run !== this.run) return loaded;
      try {
        const { size } = await workspace.stat(path);
        if (size <= Math.min(MAX_FILE_BYTES, LIMITS.maxEditableBytes)) {
          const { text } = decodeFile((await workspace.read(path)).bytes);
          if (run !== this.run) return loaded;
          const name = this.uriFor(path).toString();
          this.libs.push([
            this.languages.typescriptDefaults.addExtraLib(text, name),
            this.languages.javascriptDefaults.addExtraLib(text, name),
          ]);
          loaded += 1;
        }
      } catch (error) {
        // A file that can't be read just won't be known to autocomplete.
      }
    }
    return loaded;
  }
}
