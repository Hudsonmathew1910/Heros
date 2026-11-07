// Validates file names and workspace paths. A path is always relative, uses
// forward slashes, and contains only names that pass validateName.

const WINDOWS_RESERVED = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i;
const FORBIDDEN_CHARS = /[<>:"/\\|?*\u0000-\u001f\u007f]/;

// Returns an error message for an invalid name, or null when it's valid.
export function validateName(name) {
  if (typeof name !== 'string' || name.length === 0) return 'Enter a name.';
  if (name.length > 255) return 'That name is too long. Use 255 characters or fewer.';
  if (name === '.' || name === '..') return "That name isn't allowed.";
  if (FORBIDDEN_CHARS.test(name)) return 'Names can\'t contain < > : " / \\ | ? * or control characters.';
  if (name !== name.trim() || name.endsWith('.')) return "Names can't start or end with a space, or end with a dot.";
  if (WINDOWS_RESERVED.test(name)) return 'That name is reserved by Windows.';
  return null;
}

// Returns a clean path, or null if any segment is invalid.
export function normalizePath(path) {
  if (typeof path !== 'string') return null;
  const segments = path.split(/[\\/]+/).filter(Boolean);
  if (segments.length === 0) return null;
  if (segments.some((segment) => validateName(segment) !== null)) return null;
  return segments.join('/');
}

export function joinPath(directory, name) {
  return directory ? `${directory}/${name}` : name;
}

export function parentPath(path) {
  const index = path.lastIndexOf('/');
  return index === -1 ? '' : path.slice(0, index);
}

export function baseName(path) {
  return path.slice(path.lastIndexOf('/') + 1);
}
