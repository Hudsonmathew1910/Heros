// The GitHub sidebar: connect, choose a repo and branch, commit, and open pull requests.
import { GitHubApiError, githubApi } from './github-api.js';
import { isSecretPath } from './terminal-files.js';
import { byId, confirmDialog, createElement, describeError, showDialog, toast } from './ui.js';
import { GitHubWorkspace } from './workspace-github.js';
import { MemoryWorkspace } from './workspace.js';

const AUTH_CODES = new Set(['reconnect', 'not_connected']);

const CALLBACK_MESSAGES = {
  connected: ['GitHub is connected.', 'info'],
  denied: ['GitHub access was declined, so nothing was connected.', 'warning'],
  unavailable: ["GitHub isn't set up on this server yet.", 'warning'],
  error: ["GitHub couldn't be connected. Please try again.", 'error'],
};

function button(label, onClick, className = 'cb-btn cb-btn-outline') {
  const element = createElement('button', { className, text: label, attributes: { type: 'button' } });
  element.addEventListener('click', onClick);
  return element;
}

export class GitHubPanel {
  constructor(app) {
    this.app = app;
    this.root = byId('githubView');
    this.status = null;
    this.repos = [];
    this.nextPage = 1;
    this.hasMore = false;
    this.filter = '';
    this.loaded = false;
    this.lastPullUrl = null;
  }

  get workspace() {
    const current = this.app.getWorkspace();
    return current instanceof GitHubWorkspace ? current : null;
  }

  // Reports the result of a sign-in redirect, then removes it from the address bar.
  handleCallbackResult() {
    const url = new URL(window.location.href);
    const result = url.searchParams.get('github');
    if (!result) return false;
    url.searchParams.delete('github');
    window.history.replaceState({}, document.title, url.pathname + url.search);
    const message = CALLBACK_MESSAGES[result];
    if (message) toast(message[0], message[1]);
    return Boolean(message);
  }

  async run(action) {
    try {
      return await action();
    } catch (error) {
      if (error instanceof GitHubApiError && AUTH_CODES.has(error.code)) {
        this.status = { ...(this.status ?? {}), connected: false, configured: true };
        this.repos = [];
        this.render();
      } else if (!(error instanceof GitHubApiError) && error?.name !== 'WorkspaceError') {
        console.error('CodeBmax GitHub action failed', error);
      }
      toast(error instanceof GitHubApiError ? error.message : describeError(error), 'error', 8000);
      return undefined;
    }
  }

  // Reopens the repository from the last visit. Returns false if that isn't possible.
  async restore(repo) {
    try {
      this.status = await githubApi.status();
      this.loaded = true;
      if (!this.status.connected) return false;
      try {
        await this.openRepo(repo, repo.branch);
      } catch (error) {
        if (error?.status !== 404 || repo.branch === repo.default_branch) throw error;
        toast(`The branch ${repo.branch} no longer exists, so ${repo.default_branch} was opened.`, 'warning', 8000);
        await this.openRepo(repo, repo.default_branch);
      }
      return Boolean(this.workspace);
    } catch (error) {
      toast(`${repo.name} couldn't be reopened. ${describeError(error)}`, 'warning', 8000);
      return false;
    }
  }

  // The Commit & push button above the editor.
  async quickCommit() {
    await this.run(async () => {
      const workspace = this.workspace;
      if (!workspace) {
        toast('Open a repository from the GitHub tab to commit and push.');
        await this.app.showGitHub();
        return;
      }
      if (!workspace.canPush) {
        toast("You don't have write access to this repository. Use Export as ZIP to keep your changes.", 'warning', 8000);
        return;
      }
      if (!(await this.app.saveAll())) return;
      const count = workspace.listChanges().length;
      if (count === 0) {
        toast('There are no changes to commit.');
        return;
      }
      const message = await showDialog({
        title: 'Commit & push',
        message: `${count} ${count === 1 ? 'file' : 'files'} will go to ${workspace.branch} on GitHub.`,
        input: '',
        placeholder: 'What did you change?',
        validate: (value) => (value ? null : 'Enter a commit message.'),
        buttons: [
          { label: 'Cancel', value: null },
          { label: 'Commit & push', value: 'submit', kind: 'primary' },
        ],
      });
      if (message !== null) await this.commit(message, null, true);
    });
  }

  async open() {
    if (this.loaded) {
      this.render();
      return;
    }
    this.showMessage('Loading...');
    await this.run(async () => {
      this.status = await githubApi.status();
      this.loaded = true;
      this.render();
    });
    if (!this.loaded) this.showMessage("GitHub couldn't be reached. Open this tab again to retry.");
  }

  showMessage(text) {
    this.root.replaceChildren(createElement('p', { className: 'cb-gh-note', text }));
  }

  render() {
    if (!this.status?.configured) {
      this.showMessage("GitHub isn't set up on this server yet.");
    } else if (!this.status.connected) {
      this.renderConnect();
    } else if (this.workspace) {
      this.renderRepository();
    } else {
      this.renderRepoList();
    }
  }

  renderConnect() {
    const link = createElement('a', {
      className: 'cb-btn',
      text: 'Connect GitHub',
      attributes: { href: githubApi.connectUrl() },
    });
    this.root.replaceChildren(
      createElement('p', {
        className: 'cb-gh-note',
        text: 'Connect your account to open repositories, commit changes and create pull requests.',
      }),
      createElement('p', {
        className: 'cb-gh-note',
        text: 'GitHub will ask for read and write access to your repositories, including private ones. CodeBmax only acts on them when you commit or open a pull request, and your token is stored encrypted on the Heros server.',
      }),
      link,
    );
  }

  accountHeader() {
    const header = createElement('div', { className: 'cb-gh-account' });
    header.append(
      createElement('span', { className: 'cb-gh-login', text: this.status.login ?? '' }),
      button('Disconnect', () => this.disconnect(), 'cb-btn cb-btn-quiet cb-btn-small'),
    );
    return header;
  }

  async disconnect() {
    const confirmed = await confirmDialog(
      'Disconnect GitHub?',
      'CodeBmax will lose access to your repositories until you connect again.',
      'Disconnect',
      'danger',
    );
    if (!confirmed) return;
    if (this.workspace && !(await this.app.switchWorkspace(new MemoryWorkspace()))) return;
    await this.run(async () => {
      const { revoked } = await githubApi.disconnect();
      if (!revoked) {
        toast('Heros deleted its copy of your token, but GitHub could not be reached. You can also remove access in your GitHub settings under Applications.', 'warning', 10000);
      }
      this.status = { ...this.status, connected: false, login: null };
      this.repos = [];
      this.nextPage = 1;
      this.render();
    });
  }

  // ── Repository list ────────────────────────────────────────────────────────

  async loadRepos() {
    if (this.loadingRepos) return;
    this.loadingRepos = true;
    try {
      const page = this.nextPage;
      const { repos, has_more: hasMore } = await githubApi.repos(page);
      this.repos.push(...repos);
      this.hasMore = hasMore;
      this.nextPage = page + 1;
    } finally {
      this.loadingRepos = false;
    }
    if (!this.workspace && this.status?.connected) this.renderRepoList();
  }

  renderRepoList() {
    if (this.repos.length === 0 && this.nextPage === 1) {
      this.root.replaceChildren(this.accountHeader(), createElement('p', { className: 'cb-gh-note', text: 'Loading repositories...' }));
      this.run(() => this.loadRepos());
      return;
    }
    const input = createElement('input', {
      attributes: { type: 'search', placeholder: 'Filter repositories', 'aria-label': 'Filter repositories', maxlength: '140', autocomplete: 'off', spellcheck: 'false' },
    });
    input.value = this.filter;
    const list = createElement('div', { className: 'cb-gh-repos' });
    const renderList = () => {
      const query = this.filter.toLowerCase();
      const matches = this.repos.filter((repo) => `${repo.owner}/${repo.name}`.toLowerCase().includes(query));
      list.replaceChildren(...matches.map((repo) => this.repoRow(repo)));
      if (matches.length === 0) {
        list.append(createElement('p', { className: 'cb-gh-note', text: 'No matching repositories.' }));
      }
    };
    input.addEventListener('input', () => {
      this.filter = input.value;
      renderList();
    });
    renderList();
    this.root.replaceChildren(this.accountHeader(), createElement('div', { className: 'cb-gh-filter' }), list);
    this.root.querySelector('.cb-gh-filter').append(input);
    if (this.hasMore) {
      this.root.append(button('Load more', () => this.run(() => this.loadRepos())));
    }
  }

  repoRow(repo) {
    const row = createElement('button', {
      className: 'cb-gh-repo',
      attributes: { type: 'button', title: `${repo.owner}/${repo.name}` },
    });
    row.append(createElement('span', { className: 'cb-gh-repo-name', text: `${repo.owner}/${repo.name}` }));
    const labels = [repo.private ? 'Private' : '', repo.can_push ? '' : 'Read only'].filter(Boolean).join(', ');
    if (labels) row.append(createElement('span', { className: 'cb-gh-tag', text: labels }));
    row.addEventListener('click', () => this.run(async () => {
      await this.openRepo(repo);
      if (!this.workspace) return;
      // The files are what people expect to see next, and they live in the Explorer.
      await this.app.showExplorer();
      toast(`Opened ${repo.name}. Edit and save here, then use Commit & push to send it to GitHub.`);
    }));
    return row;
  }

  async openRepo(repo, branch = repo.default_branch) {
    this.showMessage('Opening repository...');
    try {
      const [tree, branches] = await Promise.all([
        githubApi.tree(repo.owner, repo.name, branch),
        githubApi.branches(repo.owner, repo.name),
      ]);
      const workspace = new GitHubWorkspace({
        owner: repo.owner,
        repo: repo.name,
        branch,
        defaultBranch: repo.default_branch,
        canPush: repo.can_push,
        tree,
      });
      this.branches = branches.branches;
      await this.app.switchWorkspace(workspace);
    } finally {
      this.render();
    }
    if (this.workspace?.truncated) {
      toast('This repository is very large, so GitHub listed only part of it.', 'warning', 8000);
    }
  }

  // ── Open repository ────────────────────────────────────────────────────────

  renderRepository() {
    const workspace = this.workspace;
    this.root.replaceChildren(this.accountHeader());

    const title = createElement('p', { className: 'cb-gh-title', text: `${workspace.owner}/${workspace.repo}` });
    const select = createElement('select', { attributes: { 'aria-label': 'Branch' } });
    const names = new Set([...(this.branches ?? []), workspace.branch]);
    names.forEach((name) => {
      const option = createElement('option', { text: name, attributes: { value: name } });
      option.selected = name === workspace.branch;
      select.append(option);
    });
    select.addEventListener('change', () => this.run(() => this.changeBranch(select.value)));

    const tools = createElement('div', { className: 'cb-gh-tools' });
    tools.append(
      button('Refresh', () => this.run(() => this.refresh()), 'cb-btn cb-btn-quiet cb-btn-small'),
      button('Other repo', () => this.leaveRepository(), 'cb-btn cb-btn-quiet cb-btn-small'),
      createElement('a', {
        className: 'cb-btn cb-btn-quiet cb-btn-small',
        text: 'Open in Codespaces',
        attributes: {
          href: `https://codespaces.new/${encodeURIComponent(workspace.owner)}/${encodeURIComponent(workspace.repo)}?ref=${encodeURIComponent(workspace.branch)}`,
          target: '_blank',
          rel: 'noopener noreferrer',
          title: 'A full Linux terminal, using the free allowance on your GitHub account',
        },
      }),
    );
    this.root.append(title, select, tools);
    this.renderChanges();
    this.renderPullRequest();
  }

  renderChanges() {
    const workspace = this.workspace;
    const changes = workspace.listChanges();
    const section = createElement('section', { className: 'cb-gh-section' });
    section.append(createElement('h3', { text: changes.length ? `Changes (${changes.length})` : 'Changes' }));

    if (changes.length === 0) {
      section.append(createElement('p', { className: 'cb-gh-note', text: 'No changes yet. Save a file to see it here.' }));
      this.root.append(section);
      return;
    }

    const list = createElement('ul', { className: 'cb-gh-changes' });
    changes.forEach(({ path, status }) => {
      const item = createElement('li', { attributes: { title: `${status}: ${path}` } });
      item.append(
        createElement('span', { className: 'cb-gh-change-status', text: status[0], attributes: { 'aria-label': status } }),
        createElement('span', { className: 'cb-gh-change-path', text: path }),
      );
      list.append(item);
    });
    section.append(list);

    if (!workspace.canPush) {
      section.append(createElement('p', {
        className: 'cb-gh-note',
        text: "You don't have write access to this repository. Use Export as ZIP to keep your changes.",
      }));
      this.root.append(section);
      return;
    }

    const message = createElement('textarea', {
      attributes: { rows: '3', maxlength: '5000', placeholder: 'Commit message', 'aria-label': 'Commit message' },
    });
    const newBranchCheck = createElement('input', { attributes: { type: 'checkbox' } });
    const newBranchLabel = createElement('label', { className: 'cb-check' });
    newBranchLabel.append(newBranchCheck, ' Commit to a new branch');
    const newBranchName = createElement('input', {
      attributes: { type: 'text', placeholder: 'New branch name', 'aria-label': 'New branch name', maxlength: '200', autocomplete: 'off', spellcheck: 'false' },
    });
    newBranchName.hidden = true;
    newBranchCheck.addEventListener('change', () => {
      newBranchName.hidden = !newBranchCheck.checked;
      if (newBranchCheck.checked) newBranchName.focus();
    });
    const discard = button('Discard all changes', () => this.run(() => this.discard()), 'cb-btn cb-btn-quiet cb-btn-small');
    const commit = button('Commit & push', () => this.run(async () => {
      commit.disabled = true;
      try {
        await this.commit(message.value, newBranchCheck.checked ? newBranchName.value.trim() : null);
      } finally {
        commit.disabled = false;
      }
    }), 'cb-btn');
    section.append(message, newBranchLabel, newBranchName, commit, discard);
    this.root.append(section);
  }

  async discard() {
    const confirmed = await confirmDialog(
      'Discard all changes?',
      'Your uncommitted changes in this branch will be permanently removed.',
      'Discard',
      'danger',
    );
    if (!confirmed) return;
    await this.app.discardGitHubChanges();
    this.render();
  }

  renderPullRequest() {
    const workspace = this.workspace;
    if (!workspace.canPush || workspace.branch === workspace.defaultBranch) return;
    const section = createElement('section', { className: 'cb-gh-section' });
    section.append(createElement('h3', { text: 'Pull request' }));
    const title = createElement('input', {
      attributes: { type: 'text', placeholder: 'Pull request title', 'aria-label': 'Pull request title', maxlength: '256', autocomplete: 'off' },
    });
    const create = button(`Create into ${workspace.defaultBranch}`, () => this.run(async () => {
      if (!title.value.trim()) {
        toast('Enter a pull request title.', 'warning');
        return;
      }
      const { number, url } = await githubApi.pullRequest({
        owner: workspace.owner,
        repo: workspace.repo,
        head: workspace.branch,
        base: workspace.defaultBranch,
        title: title.value.trim(),
      });
      this.lastPullUrl = { number, url };
      this.render();
    }));
    section.append(title, create);
    if (this.lastPullUrl) {
      section.append(createElement('a', {
        className: 'cb-gh-link',
        text: `Open pull request #${this.lastPullUrl.number}`,
        attributes: { href: this.lastPullUrl.url, target: '_blank', rel: 'noopener noreferrer' },
      }));
    }
    this.root.append(section);
  }

  async leaveRepository() {
    const left = await this.app.switchWorkspace(new MemoryWorkspace());
    if (!left) return;
    this.lastPullUrl = null;
    this.render();
  }

  async changeBranch(branch) {
    const workspace = this.workspace;
    const repo = {
      owner: workspace.owner,
      name: workspace.repo,
      default_branch: workspace.defaultBranch,
      can_push: workspace.canPush,
    };
    this.lastPullUrl = null;
    await this.openRepo(repo, branch);
  }

  async refresh() {
    const workspace = this.workspace;
    if (!(await this.app.saveAll())) return;
    const conflicts = await workspace.refresh();
    const { branches } = await githubApi.branches(workspace.owner, workspace.repo);
    this.branches = branches;
    await this.app.syncTabs();
    this.render();
    if (conflicts.length > 0) {
      await showDialog({
        title: 'These files also changed on GitHub',
        message: `${conflicts.join(', ')}. Your version is still here. If you commit, it replaces the version on GitHub, so compare them first.`,
        buttons: [{ label: 'OK', value: true, kind: 'primary' }],
      });
    } else {
      toast('The branch is up to date.');
    }
  }

  async commit(rawMessage, newBranch, targetConfirmed = false) {
    const workspace = this.workspace;
    const message = rawMessage.trim();
    if (!message) {
      toast('Enter a commit message.', 'warning');
      return;
    }
    if (newBranch === '') {
      toast('Enter a name for the new branch.', 'warning');
      return;
    }
    if (!(await this.app.saveAll())) return;

    const { files, deletes } = workspace.commitPayload();
    if (files.length + deletes.length === 0) {
      toast('There are no changes to commit.');
      this.render();
      return;
    }

    const secrets = files.map((file) => file.path).filter(isSecretPath);
    if (secrets.length > 0) {
      const proceed = await confirmDialog(
        'This may contain secrets',
        `${secrets.join(', ')} looks like a secret file. Anyone who can read this repository could see it.`,
        'Commit anyway',
        'danger',
      );
      if (!proceed) return;
    }
    if (!targetConfirmed && !newBranch && workspace.branch === workspace.defaultBranch) {
      const count = files.length + deletes.length;
      const proceed = await confirmDialog(
        `Commit directly to ${workspace.branch}?`,
        `${count} ${count === 1 ? 'file' : 'files'} will change on the default branch right away.`,
        'Commit',
      );
      if (!proceed) return;
    }

    const result = await githubApi.commit({
      owner: workspace.owner,
      repo: workspace.repo,
      branch: workspace.branch,
      base_sha: workspace.headSha,
      message,
      files,
      deletes,
      ...(newBranch ? { new_branch: newBranch } : {}),
    });

    // The commit has landed, so a failed reload below mustn't look like a failed commit.
    workspace.clearChanges();
    await this.app.saveSession();
    toast(`Committed and pushed to ${result.branch}.`);
    try {
      await workspace.switchToBranch(result.branch);
      const { branches } = await githubApi.branches(workspace.owner, workspace.repo);
      this.branches = branches;
    } catch (error) {
      toast('Your commit worked, but the file list could not reload. Use Refresh.', 'warning', 8000);
    }
    await this.app.afterCommit();
    await this.app.syncTabs();
    this.render();
  }
}
