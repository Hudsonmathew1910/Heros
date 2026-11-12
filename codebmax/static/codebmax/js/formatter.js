// Formats code with Prettier, loaded only the first time it's needed.
import { byId } from './ui.js';

const LANGUAGES = {
  js: ['babel', ['babel', 'estree']],
  jsx: ['babel', ['babel', 'estree']],
  mjs: ['babel', ['babel', 'estree']],
  cjs: ['babel', ['babel', 'estree']],
  ts: ['typescript', ['typescript', 'estree']],
  tsx: ['typescript', ['typescript', 'estree']],
  json: ['json', ['babel', 'estree']],
  css: ['css', ['postcss']],
  scss: ['scss', ['postcss']],
  less: ['less', ['postcss']],
  html: ['html', ['html', 'babel', 'estree', 'postcss']],
  htm: ['html', ['html', 'babel', 'estree', 'postcss']],
  md: ['markdown', ['markdown']],
  yml: ['yaml', ['yaml']],
  yaml: ['yaml', ['yaml']],
};

const languageFor = (path) => LANGUAGES[path.split('.').pop().toLowerCase()] ?? null;
export const canFormat = (path) => languageFor(path) !== null;

let prettierModule = null;
const plugins = new Map();

function moduleUrl(relative) {
  return new URL(relative, new URL(byId('cbApp').dataset.prettierUrl, window.location.href)).href;
}

async function loadPlugin(name) {
  if (!plugins.has(name)) plugins.set(name, import(moduleUrl(`plugins/${name}.mjs`)));
  return plugins.get(name);
}

// Throws if the code has a syntax error, because Prettier can't format that.
export async function formatText(path, text, tabWidth) {
  const language = languageFor(path);
  if (!language) return text;
  prettierModule ??= import(moduleUrl('standalone.mjs'));
  const prettier = await prettierModule;
  const loaded = await Promise.all(language[1].map(loadPlugin));
  return prettier.format(text, { parser: language[0], plugins: loaded, tabWidth, filepath: path });
}
