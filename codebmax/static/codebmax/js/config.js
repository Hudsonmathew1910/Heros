// Limits for the editor. docs/CODEBMAX.md explains each one.
const MB = 1024 * 1024;

export const LIMITS = Object.freeze({
  maxEditableBytes: 5 * MB,
  maxSearchFileBytes: 1 * MB,
  maxDraftBytes: 2 * MB,
  maxOpenTabs: 30,
  maxUploadFiles: 5000,
  maxUploadBytes: 200 * MB,
  maxListedFiles: 20000,
  maxSearchResults: 500,
  maxQuickOpenResults: 50,
  maxSearchLineLength: 200,
  draftMaxAgeMs: 30 * 24 * 60 * 60 * 1000,
  draftDelayMs: 1200,
  monacoLoadTimeoutMs: 45000,
  maxTerminalFiles: 2000,
  maxTerminalFileBytes: 5 * MB,
  maxTerminalBytes: 100 * MB,
  terminalBootTimeoutMs: 60000,
  staticServerTimeoutMs: 20000,
  sessionSaveDelayMs: 500,
  autoSaveDelayMs: 1200,
  maxHistoryBytes: 2 * MB,
  maxHistoryPerFile: 50,
  maxHistoryTotalBytes: 150 * MB,
  historyMaxAgeMs: 30 * 24 * 60 * 60 * 1000,
});

// Skipped by search and quick open. Still shown in the file tree.
export const SKIPPED_DIRECTORIES = new Set([
  '.git', 'node_modules', '__pycache__', '.venv', 'venv', 'dist', 'build', '.next', '.cache', '.codebmax',
]);
