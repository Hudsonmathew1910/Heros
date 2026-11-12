// Secret Guard: finds things that look like live credentials in text, before they're committed.
const MAX_SCAN_CHARS = 2 * 1024 * 1024;
const MAX_LINE_CHARS = 5000;
const MAX_FINDINGS = 50;

const RULES = [
  ['AWS access key', /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/],
  ['GitHub token', /\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b/],
  ['Google API key', /\bAIza[0-9A-Za-z_-]{35}\b/],
  ['Slack token', /\bxox[abprs]-[0-9A-Za-z-]{10,}\b/],
  ['Stripe live key', /\b[sr]k_live_[0-9A-Za-z]{16,}\b/],
  ['Anthropic API key', /\bsk-ant-[0-9A-Za-z_-]{20,}\b/],
  ['OpenAI API key', /\bsk-(?:proj-)?[0-9A-Za-z_-]{32,}\b/],
  ['Groq API key', /\bgsk_[0-9A-Za-z]{20,}\b/],
  ['Hugging Face token', /\bhf_[0-9A-Za-z]{30,}\b/],
  ['Private key', /-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----/],
  ['Password in a connection string', /\b[a-z][a-z0-9+.-]*:\/\/[^\s:/@'"]+:[^\s:/@'"]{6,}@/i],
];

// Assignments such as api_key = "abc123". Reads as a warning, because it can be a false alarm.
const ASSIGNMENT = /\b(?:password|passwd|secret|api[_-]?key|auth[_-]?token|access[_-]?token|private[_-]?key)\w*["']?\s*[:=]\s*["']([^"'\s]{8,})["']/i;
const PLACEHOLDER = /^(?:your|my|example|sample|test|dummy|fake|placeholder|changeme|change-me|xxx|none|null|undefined|\$|<|\{|%|process\.|os\.)/i;

function mask(value) {
  return value.length <= 8 ? '****' : `${value.slice(0, 4)}...${value.slice(-2)}`;
}

// Returns [{ line, column, length, rule, preview }], with the value itself masked.
export function scanText(text) {
  if (typeof text !== 'string' || text.length > MAX_SCAN_CHARS) return [];
  const findings = [];
  const lines = text.split(/\r?\n/);
  for (let index = 0; index < lines.length && findings.length < MAX_FINDINGS; index += 1) {
    const line = lines[index];
    if (line.length > 0 && line.length <= MAX_LINE_CHARS) {
      let found = false;
      for (const [rule, pattern] of RULES) {
        const match = pattern.exec(line);
        if (match) {
          findings.push({ line: index + 1, column: match.index + 1, length: match[0].length, rule, preview: mask(match[0]) });
          found = true;
          break;
        }
      }
      if (!found) {
        const match = ASSIGNMENT.exec(line);
        if (match && !PLACEHOLDER.test(match[1])) {
          findings.push({
            line: index + 1,
            column: match.index + 1,
            length: match[0].length,
            rule: 'Possible hard-coded secret',
            preview: mask(match[1]),
          });
        }
      }
    }
  }
  return findings;
}

// files: [{ path, content }]. Files without text content, such as renames, are skipped.
export function scanFiles(files) {
  const results = [];
  files.forEach(({ path, content }) => {
    scanText(content).forEach((finding) => results.push({ path, ...finding }));
  });
  return results;
}
