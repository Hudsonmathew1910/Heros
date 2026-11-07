// Shared UI helpers. All text reaches the page through textContent, never as HTML,
// because file names and error messages can contain anything.

export const byId = (id) => document.getElementById(id);

export function createElement(tag, { className, text, attributes = {} } = {}) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  Object.entries(attributes).forEach(([name, value]) => element.setAttribute(name, value));
  return element;
}

export function toast(message, kind = 'info', durationMs = 5000) {
  const item = createElement('div', {
    className: `cb-toast cb-toast-${kind}`,
    text: message,
    attributes: { role: kind === 'error' ? 'alert' : 'status' },
  });
  byId('toasts').append(item);
  window.setTimeout(() => item.remove(), durationMs);
}

// Turns a browser or file error into a message a person can act on.
export function describeError(error) {
  switch (error?.name) {
    case 'UnsupportedFileError':
    case 'WorkspaceError':
    case 'GitHubApiError':
      return error.message;
    case 'NotAllowedError':
    case 'SecurityError':
      return 'The browser denied access. Allow access to the file or folder and try again.';
    case 'NotFoundError':
      return 'That file or folder no longer exists. It may have been moved or deleted.';
    case 'NoModificationAllowedError':
    case 'InvalidModificationError':
      return 'The file is locked or read-only, so the change was not made.';
    case 'QuotaExceededError':
      return 'There is not enough storage space to finish that.';
    case 'TypeMismatchError':
      return 'A file and a folder have the same name, so that could not be completed.';
    case 'NotReadableError':
      return "The file couldn't be read. It may be in use by another program.";
    default:
      return 'Something went wrong. Your open files have not been changed.';
  }
}

export const isCancelled = (error) => error?.name === 'AbortError';

// Dialogs resolve with the chosen button's value, or null when dismissed.
export function showDialog({ title, message = '', input = null, placeholder = '', validate = null, buttons }) {
  const dialog = byId('dialog');
  const inputEl = byId('dialogInput');
  const errorEl = byId('dialogError');
  const actions = byId('dialogActions');

  byId('dialogTitle').textContent = title;
  byId('dialogMessage').textContent = message;
  byId('dialogMessage').hidden = !message;
  errorEl.hidden = true;
  inputEl.hidden = input === null;
  inputEl.value = input ?? '';
  inputEl.placeholder = placeholder;
  actions.replaceChildren();

  return new Promise((resolve) => {
    const finish = (value) => {
      dialog.removeEventListener('cancel', onCancel);
      inputEl.removeEventListener('keydown', onKeydown);
      dialog.close();
      resolve(value);
    };
    const onCancel = (event) => {
      event.preventDefault();
      finish(null);
    };
    const submit = () => {
      const value = inputEl.value.trim();
      const problem = validate ? validate(value) : null;
      if (problem) {
        errorEl.textContent = problem;
        errorEl.hidden = false;
        return;
      }
      finish(value);
    };
    const onKeydown = (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        submit();
      }
    };

    buttons.forEach(({ label, value, kind = 'outline' }) => {
      const button = createElement('button', {
        className: `cb-btn ${kind === 'outline' ? 'cb-btn-outline' : ''} ${kind === 'danger' ? 'cb-btn-danger' : ''}`,
        text: label,
        attributes: { type: 'button' },
      });
      button.addEventListener('click', () => {
        if (input !== null && value === 'submit') submit();
        else finish(value);
      });
      actions.append(button);
    });

    dialog.addEventListener('cancel', onCancel);
    inputEl.addEventListener('keydown', onKeydown);
    dialog.showModal();
    if (input !== null) {
      inputEl.focus();
      const dot = inputEl.value.lastIndexOf('.');
      inputEl.setSelectionRange(0, dot > 0 ? dot : inputEl.value.length);
    }
  });
}

export function confirmDialog(title, message, confirmLabel = 'OK', kind = 'primary') {
  return showDialog({
    title,
    message,
    buttons: [
      { label: 'Cancel', value: false },
      { label: confirmLabel, value: true, kind },
    ],
  }).then((value) => value === true);
}

export function promptDialog(title, initialValue, validate, confirmLabel = 'OK') {
  return showDialog({
    title,
    input: initialValue,
    validate,
    buttons: [
      { label: 'Cancel', value: null },
      { label: confirmLabel, value: 'submit', kind: 'primary' },
    ],
  });
}

export function downloadBlob(blob, fileName) {
  const url = URL.createObjectURL(blob);
  const link = createElement('a', { attributes: { href: url, download: fileName } });
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10000);
}
