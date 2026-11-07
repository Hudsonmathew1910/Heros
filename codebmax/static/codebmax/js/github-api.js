// Calls the Heros GitHub API. The GitHub token stays on the server and never reaches this page.
const REQUEST_TIMEOUT_MS = 30000;

export class GitHubApiError extends Error {
  constructor(message, code = 'error', status = 0) {
    super(message);
    this.name = 'GitHubApiError';
    this.code = code;
    this.status = status;
  }
}

const baseUrl = () => document.getElementById('cbApp').dataset.githubBase;
const csrfToken = () => document.querySelector('meta[name="csrf-token"]').content;

async function request(path, options = {}) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  let response;
  try {
    response = await fetch(`${baseUrl()}api/${path}`, {
      credentials: 'same-origin',
      signal: controller.signal,
      ...options,
    });
  } catch (error) {
    throw new GitHubApiError(
      error?.name === 'AbortError' ? 'GitHub took too long to respond. Please try again.' : 'Check your connection and try again.',
      'network',
    );
  } finally {
    window.clearTimeout(timer);
  }

  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    // A proxy or error page can return something other than JSON.
  }
  if (!response.ok || data === null) {
    throw new GitHubApiError(data?.message ?? 'Something went wrong. Please try again.', data?.code ?? 'error', response.status);
  }
  return data;
}

function get(path, params = {}) {
  const query = new URLSearchParams(params).toString();
  return request(query ? `${path}/?${query}` : `${path}/`);
}

function post(path, body) {
  return request(`${path}/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
    body: JSON.stringify(body),
  });
}

export const githubApi = {
  connectUrl: () => `${baseUrl()}connect/`,
  status: () => get('status'),
  disconnect: () => post('disconnect', {}),
  repos: (page = 1) => get('repos', { page }),
  branches: (owner, repo) => get('branches', { owner, repo }),
  tree: (owner, repo, branch) => get('tree', { owner, repo, branch }),
  blob: (owner, repo, sha) => get('blob', { owner, repo, sha }),
  commit: (body) => post('commit', body),
  pullRequest: (body) => post('pull', body),
};
