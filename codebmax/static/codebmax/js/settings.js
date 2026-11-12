// Editor preferences, kept in this browser.
import { preferences } from './storage.js';
import { byId, createElement } from './ui.js';

const DEFAULTS = Object.freeze({
  fontSize: 14,
  tabSize: 2,
  wordWrap: 'off',
  minimap: true,
  lineNumbers: 'on',
  stickyScroll: true,
  formatOnSave: false,
  autoSave: false,
  terminalFontSize: 13,
});

const FIELDS = [
  { key: 'fontSize', label: 'Editor font size', type: 'number', min: 10, max: 28 },
  { key: 'tabSize', label: 'Tab size for new files', type: 'number', min: 1, max: 8 },
  { key: 'terminalFontSize', label: 'Terminal font size', type: 'number', min: 10, max: 24 },
  { key: 'wordWrap', label: 'Word wrap', type: 'select', options: [['off', 'Off'], ['on', 'On']] },
  { key: 'lineNumbers', label: 'Line numbers', type: 'select', options: [['on', 'On'], ['relative', 'Relative'], ['off', 'Off']] },
  { key: 'minimap', label: 'Show minimap', type: 'check' },
  { key: 'stickyScroll', label: 'Keep the current function in view', type: 'check' },
  { key: 'formatOnSave', label: 'Format with Prettier on save', type: 'check' },
  { key: 'autoSave', label: 'Save automatically after a pause', type: 'check' },
];

function load() {
  try {
    return { ...DEFAULTS, ...JSON.parse(preferences.get('settings', '{}')) };
  } catch (error) {
    return { ...DEFAULTS };
  }
}

function clampField(field, raw) {
  if (field.type === 'check') return raw === true;
  if (field.type === 'number') {
    const value = Number(raw);
    return Number.isFinite(value) ? Math.min(Math.max(Math.round(value), field.min), field.max) : DEFAULTS[field.key];
  }
  return field.options.some(([value]) => value === raw) ? raw : DEFAULTS[field.key];
}

export const settings = {
  values: load(),
  get(key) {
    return this.values[key];
  },
  update(key, raw) {
    const field = FIELDS.find((item) => item.key === key);
    this.values[key] = clampField(field, raw);
    preferences.set('settings', JSON.stringify(this.values));
  },
  editorOptions() {
    return {
      fontSize: this.values.fontSize,
      wordWrap: this.values.wordWrap,
      lineNumbers: this.values.lineNumbers,
      minimap: { enabled: this.values.minimap && window.innerWidth > 1100 },
      stickyScroll: { enabled: this.values.stickyScroll },
      tabSize: this.values.tabSize,
    };
  },
};

// ── Project environment variables ────────────────────────────────────────────

const ENV_LINE = /^([A-Za-z_][A-Za-z0-9_]*)=(.*)$/;

// Returns { env, error }. Blank lines and # comments are ignored.
export function parseEnv(text) {
  const env = {};
  const lines = text.split(/\r?\n/);
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index].trim();
    if (line && !line.startsWith('#')) {
      const match = ENV_LINE.exec(line);
      if (!match) return { env: {}, error: `Line ${index + 1} should look like NAME=value.` };
      env[match[1]] = match[2];
    }
  }
  return { env, error: null };
}

// ── The dialog ───────────────────────────────────────────────────────────────

function buildField(field, onChange) {
  const value = settings.get(field.key);
  const row = createElement('label', { className: field.type === 'check' ? 'cb-setting cb-setting-check' : 'cb-setting' });
  let input;
  if (field.type === 'select') {
    input = createElement('select');
    field.options.forEach(([optionValue, text]) => {
      const option = createElement('option', { text, attributes: { value: optionValue } });
      option.selected = optionValue === value;
      input.append(option);
    });
  } else if (field.type === 'check') {
    input = createElement('input', { attributes: { type: 'checkbox' } });
    input.checked = value;
  } else {
    input = createElement('input', { attributes: { type: 'number', min: String(field.min), max: String(field.max) } });
    input.value = String(value);
  }
  input.dataset.setting = field.key;
  input.addEventListener('change', () => {
    settings.update(field.key, field.type === 'check' ? input.checked : input.value);
    if (field.type === 'number') input.value = String(settings.get(field.key));
    onChange();
  });
  const label = createElement('span', { text: field.label });
  if (field.type === 'check') row.append(input, label);
  else row.append(label, input);
  return row;
}

// { onChange, getEnv, saveEnv, workspaceName }
export async function openSettings({ onChange, getEnv, saveEnv, workspaceName }) {
  const dialog = byId('settingsDialog');
  const host = byId('settingsFields');
  host.replaceChildren(...FIELDS.map((field) => buildField(field, onChange)));

  const envInput = byId('settingsEnv');
  const envError = byId('settingsEnvError');
  byId('settingsEnvLabel').textContent = `Environment variables for ${workspaceName}`;
  envInput.value = await getEnv();
  envError.hidden = true;

  byId('settingsClose').onclick = async () => {
    const { error } = parseEnv(envInput.value);
    if (error) {
      envError.textContent = error;
      envError.hidden = false;
      return;
    }
    await saveEnv(envInput.value);
    dialog.close();
  };
  dialog.showModal();
}
