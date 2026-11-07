// Chooses which workspace files reach a terminal. Secret-looking files stay out,
// because the Node terminal runs inside StackBlitz's code.
import { LIMITS } from './config.js';
import { baseName } from './paths.js';

const SECRET_NAMES = /^(\.env(\..*)?|\.npmrc|\.netrc|\.pypirc|\.git-credentials|id_(rsa|dsa|ecdsa|ed25519)|credentials(\.json)?|secrets?\.(json|ya?ml|toml))$/i;
const SECRET_EXTENSIONS = /\.(pem|key|p12|pfx|keystore)$/i;

export function isSecretPath(path) {
  return path.split('/').some((segment) => segment === '.ssh' || segment === '.aws')
    || SECRET_NAMES.test(baseName(path))
    || SECRET_EXTENSIONS.test(path);
}

// Returns { files: [{ path, bytes }], secrets, skipped }.
export async function collectTerminalFiles(workspace, onProgress = () => {}) {
  const allPaths = await workspace.listAllFiles();
  const paths = allPaths.filter((path) => !isSecretPath(path));
  const secrets = allPaths.length - paths.length;
  const fileLimit = workspace.maxTerminalFiles ?? LIMITS.maxTerminalFiles;
  const files = [];
  let skipped = Math.max(paths.length - fileLimit, 0);
  let total = 0;
  let cursor = 0;
  const pending = paths.slice(0, fileLimit);

  const worker = async () => {
    while (cursor < pending.length) {
      const path = pending[cursor];
      cursor += 1;
      try {
        const { size } = await workspace.stat(path);
        if (size > LIMITS.maxTerminalFileBytes || total + size > LIMITS.maxTerminalBytes) {
          skipped += 1;
        } else {
          total += size;
          const { bytes } = await workspace.read(path);
          files.push({ path, bytes });
        }
      } catch (error) {
        skipped += 1;
      }
      onProgress(files.length, pending.length);
    }
  };
  await Promise.all(Array.from({ length: 6 }, worker));
  return { files, secrets, skipped };
}

// Converts a flat file list to the nested tree WebContainers mounts.
export function buildMountTree(files) {
  const root = Object.create(null);
  files.forEach(({ path, bytes }) => {
    const segments = path.split('/');
    const name = segments.pop();
    let level = root;
    segments.forEach((segment) => {
      level[segment] ??= { directory: Object.create(null) };
      level = level[segment].directory;
    });
    level[name] = { file: { contents: bytes } };
  });
  return root;
}
