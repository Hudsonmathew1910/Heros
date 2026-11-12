// Loads the self-hosted Monaco build and applies the Heros themes.
import { LIMITS } from './config.js';
import { scriptUrl } from './trusted.js';

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = scriptUrl(src);
    script.onload = resolve;
    script.onerror = () => reject(new Error('The Monaco loader could not be downloaded.'));
    document.head.append(script);
  });
}

function defineThemes(monaco) {
  monaco.editor.defineTheme('heros-dark', {
    base: 'vs-dark',
    inherit: true,
    rules: [
      { token: 'comment', foreground: '7f8576', fontStyle: 'italic' },
      { token: 'keyword', foreground: 'a9bf8c' },
      { token: 'string', foreground: 'd9c48f' },
      { token: 'number', foreground: '8fb8d1' },
      { token: 'type', foreground: '9fc5b0' },
    ],
    colors: {
      'editor.background': '#141713',
      'editor.foreground': '#eceee3',
      'editorLineNumber.foreground': '#5f6558',
      'editorLineNumber.activeForeground': '#cdd1c2',
      'editor.selectionBackground': '#46593a99',
      'editor.lineHighlightBackground': '#ffffff08',
      'editorCursor.foreground': '#a9bf8c',
      'editorWidget.background': '#22261f',
      'editorWidget.border': '#434a3d',
    },
  });
  monaco.editor.defineTheme('heros-light', {
    base: 'vs',
    inherit: true,
    rules: [
      { token: 'comment', foreground: '74796d', fontStyle: 'italic' },
      { token: 'keyword', foreground: '46593a', fontStyle: 'bold' },
      { token: 'string', foreground: '8a5a12' },
      { token: 'number', foreground: '3b6782' },
      { token: 'type', foreground: '2f6b58' },
    ],
    colors: {
      'editor.background': '#fdfdf9',
      'editor.foreground': '#1e221b',
      'editorLineNumber.foreground': '#a7aa9d',
      'editorLineNumber.activeForeground': '#454c3f',
      'editor.selectionBackground': '#a9bf8c80',
      'editor.lineHighlightBackground': '#353b3008',
      'editorCursor.foreground': '#46593a',
      'editorWidget.background': '#f6f6ef',
      'editorWidget.border': '#c8cbbb',
    },
  });
}

export const monacoThemeFor = (theme) => (theme === 'dark' ? 'heros-dark' : 'heros-light');

export async function loadMonaco(loaderUrl) {
  const baseUrl = new URL('.', new URL(loaderUrl, window.location.href)).href.replace(/\/$/, '');

  const load = (async () => {
    await loadScript(loaderUrl);
    window.require.config({ paths: { vs: baseUrl } });
    return new Promise((resolve, reject) => {
      window.require(['vs/editor/editor.main'], () => resolve(window.monaco), reject);
    });
  })();

  const timeout = new Promise((_, reject) => {
    window.setTimeout(() => reject(new Error('Monaco took too long to load.')), LIMITS.monacoLoadTimeoutMs);
  });

  const monaco = await Promise.race([load, timeout]);
  if (!monaco?.editor) throw new Error('Monaco loaded without its editor API.');
  defineThemes(monaco);
  return monaco;
}
