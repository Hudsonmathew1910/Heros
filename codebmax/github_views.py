"""GitHub sign-in and the JSON API the editor uses. CSRF protection stays on for all of it."""

import json
import logging
import secrets
from datetime import timedelta
from functools import wraps
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_GET, require_POST
from django_ratelimit.core import is_ratelimited

from backend.models import ActivityLog, User
from backend.usage_tracker import get_guest_ip

from . import github_client as github
from . import github_validation as validate
from .github_client import GitHubAuthError, GitHubError, path_part, ref_path
from .github_validation import ValidationFailed
from .models import GitHubConnection
from .security import codebmax_headers

logger = logging.getLogger("hero_ai.views")

STATE_KEY = "codebmax_github_state"
READ_RATE = "600/m"
WRITE_RATE = "30/m"
MAX_TREE_ENTRIES = 20000
MAX_CODE_LENGTH = 200
MAX_REPO_PAGES = 10
MAX_LISTED_ITEMS = 50
# Renew a GitHub App token this long before it expires, so a request never uses a dead one.
REFRESH_MARGIN = timedelta(minutes=5)
MAX_INSTALLATIONS = 10
MAX_INSTALLATION_PAGES = 5
BLAME_QUERY = """
query($owner: String!, $name: String!, $branch: String!, $path: String!) {
  repository(owner: $owner, name: $name) {
    object(expression: $branch) {
      ... on Commit {
        blame(path: $path) {
          ranges {
            startingLine
            endingLine
            commit { oid messageHeadline committedDate author { name } }
          }
        }
      }
    }
  }
}
"""


# Browsers send Sec-Fetch-Site. Only requests made by CodeBmax itself may use the API.
SAME_SITE_VALUES = {"same-origin", "none"}


def _cross_site(request):
    site = request.headers.get("Sec-Fetch-Site")
    return site is not None and site not in SAME_SITE_VALUES


def _audit(request, user, action, details):
    """Records a GitHub change for the Heros admin. Never includes file contents or tokens."""
    try:
        ActivityLog.objects.create(
            user=user,
            action=f"CODEBMAX_{action}",
            details=details[:500],
            ip_address=get_guest_ip(request)[:45],
        )
    except DatabaseError as exc:
        # The GitHub change has already happened, so a logging failure mustn't hide that.
        logger.warning("CodeBmax could not write an audit record: %s", type(exc).__name__)


def _fail(message, status, code="error", **extra):
    return JsonResponse({"status": "fail", "message": message, "code": code, **extra}, status=status)


def _configured():
    return bool(settings.GITHUB_CLIENT_ID and settings.GITHUB_CLIENT_SECRET)


def _current_user(request):
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    try:
        return User.objects.filter(user_id=user_id).first()
    except ValidationError:
        return None


def _limited(request, user, group, rate):
    return is_ratelimited(
        request, group=f"codebmax.github.{group}", key=lambda *_: f"user:{user.user_id}", rate=rate, increment=True,
    )


def github_api(group, rate, *, needs_connection=True):
    """Wrap an API view with the login check, rate limit and error handling."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            try:
                if _cross_site(request):
                    return _fail("This request has to come from CodeBmax.", 403, "cross_site")
                user = _current_user(request)
                if user is None:
                    return _fail("Please sign in.", 401, "signed_out")
                if _limited(request, user, group, rate):
                    return _fail("Too many requests. Please wait a minute.", 429, "rate_limited")
                request.codebmax_user = user
                request.github_connection = GitHubConnection.objects.filter(user=user).first()
                if needs_connection and request.github_connection is None:
                    return _fail("Connect GitHub first.", 403, "not_connected")
                return view(request, *args, **kwargs)
            except ValidationFailed as exc:
                return _fail(exc.message, 400, "invalid")
            except GitHubAuthError as exc:
                # The token is dead, so don't keep it.
                GitHubConnection.objects.filter(user=request.codebmax_user).delete()
                return _fail(exc.message, exc.status, exc.code)
            except GitHubError as exc:
                return _fail(exc.message, exc.status, exc.code)
            except DatabaseError as exc:
                logger.exception("CodeBmax GitHub database error: %s", type(exc).__name__)
                return _fail("Something went wrong. Please try again.", 503, "database")
            except Exception as exc:  # A safe JSON error instead of a stack trace.
                logger.exception("CodeBmax GitHub unexpected error: %s", type(exc).__name__)
                return _fail("Something went wrong. Please try again.", 500, "unexpected")

        return wrapper

    return decorator


def _json_body(request):
    try:
        body = json.loads(request.body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationFailed("That request isn't valid.") from exc
    if not isinstance(body, dict):
        raise ValidationFailed("That request isn't valid.")
    return body


def _repo_path(owner, repo):
    return f"/repos/{path_part(owner)}/{path_part(repo)}"


def _expires(seconds):
    return timezone.now() + timedelta(seconds=seconds) if seconds else None


def _apply_tokens(connection, tokens):
    connection.access_token = tokens["access_token"]
    connection.refresh_token = tokens["refresh_token"]
    connection.token_expires_at = _expires(tokens["expires_in"])
    connection.refresh_expires_at = _expires(tokens["refresh_expires_in"])
    if tokens["scopes"]:
        connection.scopes = tokens["scopes"]


def _needs_refresh(connection):
    expires = connection.token_expires_at
    return expires is not None and expires - REFRESH_MARGIN <= timezone.now()


def _refresh(connection):
    """Renews an expiring token. Locks the row, because two requests refreshing at once
    would invalidate each other's tokens and sign the user out."""
    with transaction.atomic():
        current = GitHubConnection.objects.select_for_update().get(pk=connection.pk)
        if not _needs_refresh(current):
            return current  # Another request already renewed it.
        if not current.refresh_token or (current.refresh_expires_at and current.refresh_expires_at <= timezone.now()):
            raise GitHubAuthError()
        _apply_tokens(current, github.refresh_access_token(current.refresh_token))
        current.save()
        return current


def _token(request):
    connection = request.github_connection
    if _needs_refresh(connection):
        connection = _refresh(connection)
        request.github_connection = connection
    return connection.access_token


def _callback_url(request):
    return request.build_absolute_uri(reverse("codebmax_github_callback"))


def _editor_redirect(result):
    return redirect(f"{reverse('codebmax_editor')}?github={result}")


# ── Sign-in ──────────────────────────────────────────────────────────────────

@codebmax_headers
@require_GET
def connect(request):
    user = _current_user(request)
    if user is None:
        return redirect("/?action=login")
    if _cross_site(request):
        return _editor_redirect("error")
    if not _configured():
        return _editor_redirect("unavailable")
    if _limited(request, user, "connect", "10/m"):
        return _editor_redirect("error")
    state = secrets.token_urlsafe(32)
    request.session[STATE_KEY] = state
    return redirect(github.authorize_url(state, _callback_url(request)))


@codebmax_headers
@require_GET
def callback(request):
    user = _current_user(request)
    if user is None:
        return redirect("/?action=login")

    # One use only, so a leaked callback URL can't be replayed.
    expected = request.session.pop(STATE_KEY, None)
    state = request.GET.get("state", "")
    if not expected or not state or not constant_time_compare(expected, state):
        logger.warning("CodeBmax rejected a GitHub callback with a bad state")
        return _editor_redirect("error")
    if request.GET.get("error"):
        return _editor_redirect("denied")
    code = request.GET.get("code", "")
    if not code or len(code) > MAX_CODE_LENGTH or not _configured():
        return _editor_redirect("error")

    try:
        tokens = github.exchange_code(code, _callback_url(request))
        profile = github.api(tokens["access_token"], "GET", "/user")
        connection = GitHubConnection.objects.filter(user=user).first() or GitHubConnection(user=user)
        _apply_tokens(connection, tokens)
        connection.scopes = tokens["scopes"]
        connection.github_login = str(profile["login"])[:39]
        connection.github_id = int(profile["id"])
        connection.save()
    except (GitHubError, KeyError, TypeError, ValueError, DatabaseError) as exc:
        logger.warning("CodeBmax GitHub sign-in failed: %s", type(exc).__name__)
        return _editor_redirect("error")
    _audit(request, user, "GITHUB_CONNECTED", f"GitHub account {str(profile['login'])[:39]}")
    return _editor_redirect("connected")


# ── API ──────────────────────────────────────────────────────────────────────

@codebmax_headers
@require_GET
@github_api("read", READ_RATE, needs_connection=False)
def status(request):
    connection = request.github_connection
    return JsonResponse({
        "status": "success",
        "configured": _configured(),
        "connected": connection is not None,
        "login": connection.github_login if connection else None,
        "app": github.is_app(),
        "install_url": github.install_url() if github.is_app() else None,
    })


@codebmax_headers
@require_POST
@github_api("write", WRITE_RATE, needs_connection=False)
def disconnect(request):
    connection = request.github_connection
    if connection is None:
        return JsonResponse({"status": "success", "revoked": True})
    revoked = github.revoke_grant(connection.access_token) if _configured() else False
    # The local copy goes even if GitHub couldn't be reached.
    connection.delete()
    _audit(request, request.codebmax_user, "GITHUB_DISCONNECTED", f"Revoked at GitHub: {revoked}")
    return JsonResponse({"status": "success", "revoked": revoked})


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def repos(request):
    try:
        page = min(max(int(request.GET.get("page", 1)), 1), MAX_REPO_PAGES)
    except ValueError as exc:
        raise ValidationFailed("That page number isn't valid.") from exc
    if github.is_app():
        return JsonResponse({"status": "success", "has_more": False, "repos": _app_repos(_token(request))})
    data = github.api(
        _token(request), "GET", "/user/repos",
        params={"per_page": 100, "sort": "pushed", "page": page},
    )
    return JsonResponse({
        "status": "success",
        "has_more": len(data) == 100 and page < MAX_REPO_PAGES,
        "repos": [_repo_summary(repo) for repo in data],
    })


def _app_repos(token):
    """Only the repositories the user granted to the GitHub App. /user/repos would also
    list repositories the app can't reach, which would fail when opened."""
    installations = github.api(token, "GET", "/user/installations", params={"per_page": 100})
    found = []
    for installation in installations.get("installations", [])[:MAX_INSTALLATIONS]:
        for page in range(1, MAX_INSTALLATION_PAGES + 1):
            data = github.api(
                token, "GET", f"/user/installations/{int(installation['id'])}/repositories",
                params={"per_page": 100, "page": page},
            )
            batch = data.get("repositories", [])
            found.extend(_repo_summary(repo) for repo in batch)
            if len(batch) < 100:
                break
    return found


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def branches(request):
    owner = validate.owner(request.GET.get("owner"))
    repo = validate.repo(request.GET.get("repo"))
    data = github.api(
        _token(request), "GET", f"{_repo_path(owner, repo)}/branches", params={"per_page": 100},
    )
    return JsonResponse({"status": "success", "branches": [item["name"] for item in data]})


def _head_sha(token, owner, repo, branch):
    data = github.api(token, "GET", f"{_repo_path(owner, repo)}/git/ref/heads/{ref_path(branch)}")
    return data["object"]["sha"]


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def tree(request):
    owner = validate.owner(request.GET.get("owner"))
    repo = validate.repo(request.GET.get("repo"))
    branch = validate.branch(request.GET.get("branch"))
    token = _token(request)
    try:
        head = _head_sha(token, owner, repo, branch)
    except GitHubError as exc:
        # GitHub answers 409 for a repository with no commits at all.
        if exc.status == 409:
            raise GitHubError(
                "This repository is empty. Add a first commit on GitHub, then open it here.", 409, "empty_repo",
            ) from exc
        raise
    data = github.api(
        token, "GET", f"{_repo_path(owner, repo)}/git/trees/{head}", params={"recursive": 1},
    )
    blobs = [item for item in data.get("tree", []) if item.get("type") == "blob"]
    return JsonResponse({
        "status": "success",
        "head_sha": head,
        "truncated": bool(data.get("truncated")) or len(blobs) > MAX_TREE_ENTRIES,
        "entries": [
            {"path": item["path"], "sha": item["sha"], "size": item.get("size", 0), "mode": item.get("mode", "100644")}
            for item in blobs[:MAX_TREE_ENTRIES]
        ],
    })


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def blob(request):
    owner = validate.owner(request.GET.get("owner"))
    repo = validate.repo(request.GET.get("repo"))
    sha = validate.sha(request.GET.get("sha"))
    data = github.get_blob(_token(request), owner, repo, sha)
    if data.get("encoding") != "base64":
        raise GitHubError("This file is too large to open here.", 413, "too_large")
    return JsonResponse({"status": "success", "content": data.get("content", "")})


@codebmax_headers
@require_POST
@github_api("write", WRITE_RATE)
def commit(request):
    body = _json_body(request)
    owner = validate.owner(body.get("owner"))
    repo = validate.repo(body.get("repo"))
    branch = validate.branch(body.get("branch"))
    base_sha = validate.sha(body.get("base_sha"))
    message = validate.message(body.get("message"))
    entries = validate.commit_changes(body.get("files"), body.get("deletes"))
    new_branch = body.get("new_branch")
    new_branch = validate.branch(new_branch) if new_branch else None

    token = _token(request)
    repo_path = _repo_path(owner, repo)

    # Never overwrite work someone else pushed after this editor loaded the branch.
    if _head_sha(token, owner, repo, branch) != base_sha:
        return _fail("This branch has changed on GitHub. Refresh, then try again.", 409, "stale")

    base_commit = github.api(token, "GET", f"{repo_path}/git/commits/{base_sha}")
    new_tree = github.api(
        token, "POST", f"{repo_path}/git/trees",
        json={"base_tree": base_commit["tree"]["sha"], "tree": entries},
    )
    new_commit = github.api(
        token, "POST", f"{repo_path}/git/commits",
        json={"message": message, "tree": new_tree["sha"], "parents": [base_sha]},
    )
    if new_branch:
        github.api(
            token, "POST", f"{repo_path}/git/refs",
            json={"ref": f"refs/heads/{new_branch}", "sha": new_commit["sha"]},
        )
    else:
        github.api(
            token, "PATCH", f"{repo_path}/git/refs/heads/{ref_path(branch)}",
            json={"sha": new_commit["sha"], "force": False},
        )
    _audit(
        request, request.codebmax_user, "COMMIT",
        f"{owner}/{repo} {new_branch or branch} {str(new_commit['sha'])[:12]}: {len(entries)} files",
    )
    return JsonResponse({
        "status": "success",
        "commit_sha": new_commit["sha"],
        "branch": new_branch or branch,
    })


@codebmax_headers
@require_POST
@github_api("write", WRITE_RATE)
def pull_request(request):
    body = _json_body(request)
    owner = validate.owner(body.get("owner"))
    repo = validate.repo(body.get("repo"))
    head = validate.branch(body.get("head"))
    base = validate.branch(body.get("base"))
    title = validate.message(body.get("title"))[:256]
    if head == base:
        raise ValidationFailed("Choose two different branches.")
    data = github.api(
        _token(request), "POST", f"{_repo_path(owner, repo)}/pulls",
        json={"title": title, "head": head, "base": base},
    )
    _audit(request, request.codebmax_user, "PULL_REQUEST", f"{owner}/{repo} #{int(data['number'])} {head} into {base}")
    # Build the link here so the page never opens a URL taken from a response.
    url = f"https://github.com/{path_part(owner)}/{path_part(repo)}/pull/{int(data['number'])}"
    return JsonResponse({"status": "success", "number": int(data["number"]), "url": url})


def _repo_from_query(request):
    return validate.owner(request.GET.get("owner")), validate.repo(request.GET.get("repo"))


def _repo_summary(repo):
    return {
        "owner": repo["owner"]["login"],
        "name": repo["name"],
        "private": bool(repo.get("private")),
        "default_branch": repo.get("default_branch"),
        "can_push": bool((repo.get("permissions") or {}).get("push")),
    }


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def repo_info(request):
    owner, repo = _repo_from_query(request)
    return JsonResponse({
        "status": "success",
        "repo": _repo_summary(github.api(_token(request), "GET", _repo_path(owner, repo))),
    })


@codebmax_headers
@require_GET
@github_api("search", "10/m")
def search(request):
    """GitHub's code search, which covers the default branch only."""
    owner, repo = _repo_from_query(request)
    query = validate.search_query(request.GET.get("q"))
    data = github.api(
        _token(request), "GET", "/search/code",
        params={"q": f"{query} repo:{owner}/{repo}", "per_page": MAX_LISTED_ITEMS},
        accept="application/vnd.github.text-match+json",
    )
    return JsonResponse({
        "status": "success",
        "total": int(data.get("total_count", 0)),
        "items": [
            {
                "path": item["path"],
                "fragments": [match.get("fragment", "") for match in item.get("text_matches", [])][:5],
            }
            for item in data.get("items", [])
        ],
    })


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def commits(request):
    owner, repo = _repo_from_query(request)
    params = {"sha": validate.branch(request.GET.get("branch")), "per_page": MAX_LISTED_ITEMS}
    if request.GET.get("path"):
        params["path"] = validate.file_path(request.GET.get("path"))
    data = github.api(_token(request), "GET", f"{_repo_path(owner, repo)}/commits", params=params)
    return JsonResponse({
        "status": "success",
        "commits": [
            {
                "sha": item["sha"],
                "message": str(item["commit"]["message"]).split("\n", 1)[0][:200],
                "author": ((item["commit"].get("author") or {}).get("name") or "Unknown")[:100],
                "date": (item["commit"].get("author") or {}).get("date"),
            }
            for item in data
        ],
    })


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def file_at(request):
    """A file as it was at one commit, for comparing with the current version."""
    owner, repo = _repo_from_query(request)
    ref = validate.sha(request.GET.get("sha"))
    path = validate.file_path(request.GET.get("path"))
    try:
        data = github.api(
            _token(request), "GET", f"{_repo_path(owner, repo)}/contents/{quote(path, safe='/')}",
            params={"ref": ref},
        )
    except GitHubError as exc:
        if exc.status == 404:
            # The file didn't exist yet at this commit.
            return JsonResponse({"status": "success", "content": "", "missing": True})
        raise
    if not isinstance(data, dict) or data.get("encoding") != "base64":
        raise GitHubError("This file is too large to compare here.", 413, "too_large")
    return JsonResponse({"status": "success", "content": data.get("content", "")})


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def blame(request):
    owner, repo = _repo_from_query(request)
    variables = {
        "owner": owner,
        "name": repo,
        "branch": validate.branch(request.GET.get("branch")),
        "path": validate.file_path(request.GET.get("path")),
    }
    data = github.api(_token(request), "POST", "/graphql", json={"query": BLAME_QUERY, "variables": variables})
    target = ((data.get("data") or {}).get("repository") or {}).get("object") or {}
    if data.get("errors") or "blame" not in target:
        raise GitHubError("GitHub has no blame for this file. It may not be committed yet.", 404, "not_found")
    return JsonResponse({
        "status": "success",
        "ranges": [
            {
                "start": item["startingLine"],
                "end": item["endingLine"],
                "sha": item["commit"]["oid"],
                "message": str(item["commit"]["messageHeadline"])[:120],
                "date": item["commit"]["committedDate"],
                "author": ((item["commit"].get("author") or {}).get("name") or "Unknown")[:100],
            }
            for item in target["blame"]["ranges"]
        ],
    })


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def pulls(request):
    owner, repo = _repo_from_query(request)
    data = github.api(
        _token(request), "GET", f"{_repo_path(owner, repo)}/pulls",
        params={"state": "open", "per_page": MAX_LISTED_ITEMS},
    )
    return JsonResponse({
        "status": "success",
        "pulls": [
            {
                "number": int(item["number"]),
                "title": str(item["title"])[:256],
                "author": (item.get("user") or {}).get("login") or "Unknown",
                "head": item["head"]["ref"],
                "base": item["base"]["ref"],
                "draft": bool(item.get("draft")),
            }
            for item in data
        ],
    })


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def pull_detail(request):
    owner, repo = _repo_from_query(request)
    number = validate.number(request.GET.get("number"))
    token = _token(request)
    base = _repo_path(owner, repo)
    pull = github.api(token, "GET", f"{base}/pulls/{number}")
    files = github.api(token, "GET", f"{base}/pulls/{number}/files", params={"per_page": MAX_LISTED_ITEMS})
    comments = github.api(token, "GET", f"{base}/issues/{number}/comments", params={"per_page": MAX_LISTED_ITEMS})
    return JsonResponse({
        "status": "success",
        "number": number,
        "title": str(pull["title"])[:256],
        "body": str(pull.get("body") or "")[:20000],
        "author": (pull.get("user") or {}).get("login") or "Unknown",
        "head": pull["head"]["ref"],
        "base": pull["base"]["ref"],
        "url": f"https://github.com/{path_part(owner)}/{path_part(repo)}/pull/{number}",
        "files": [
            {
                "path": item["filename"],
                "status": item.get("status", ""),
                "additions": int(item.get("additions", 0)),
                "deletions": int(item.get("deletions", 0)),
                "patch": str(item.get("patch") or "")[:30000],
            }
            for item in files
        ],
        "comments": [
            {
                "author": (item.get("user") or {}).get("login") or "Unknown",
                "body": str(item.get("body") or "")[:20000],
                "date": item.get("created_at"),
            }
            for item in comments
        ],
    })


@codebmax_headers
@require_POST
@github_api("write", WRITE_RATE)
def pull_comment(request):
    body = _json_body(request)
    owner = validate.owner(body.get("owner"))
    repo = validate.repo(body.get("repo"))
    number = validate.number(body.get("number"))
    text = validate.comment_body(body.get("body"))
    github.api(
        _token(request), "POST", f"{_repo_path(owner, repo)}/issues/{number}/comments", json={"body": text},
    )
    _audit(request, request.codebmax_user, "PULL_COMMENT", f"{owner}/{repo} #{number}")
    return JsonResponse({"status": "success"})


@codebmax_headers
@require_POST
@github_api("write", WRITE_RATE)
def create_repo(request):
    body = _json_body(request)
    name = validate.repo(body.get("name"))
    data = github.api(
        _token(request), "POST", "/user/repos",
        json={
            "name": name,
            "description": validate.description(body.get("description")),
            "private": body.get("private") is not False,
            "auto_init": True,
        },
    )
    _audit(request, request.codebmax_user, "REPO_CREATED", f"{data['owner']['login']}/{data['name']}")
    return JsonResponse({"status": "success", "repo": _repo_summary(data)})


@codebmax_headers
@require_POST
@github_api("write", WRITE_RATE)
def create_branch(request):
    body = _json_body(request)
    owner = validate.owner(body.get("owner"))
    repo = validate.repo(body.get("repo"))
    name = validate.branch(body.get("name"))
    source = validate.sha(body.get("sha"))
    github.api(
        _token(request), "POST", f"{_repo_path(owner, repo)}/git/refs",
        json={"ref": f"refs/heads/{name}", "sha": source},
    )
    _audit(request, request.codebmax_user, "BRANCH_CREATED", f"{owner}/{repo} {name}")
    return JsonResponse({"status": "success", "branch": name})


@codebmax_headers
@require_POST
@github_api("write", WRITE_RATE)
def delete_branch(request):
    body = _json_body(request)
    owner = validate.owner(body.get("owner"))
    repo = validate.repo(body.get("repo"))
    name = validate.branch(body.get("branch"))
    token = _token(request)
    info = github.api(token, "GET", _repo_path(owner, repo))
    # Checked here because a browser request can claim anything.
    if info.get("default_branch") == name:
        raise ValidationFailed("The default branch can't be deleted.")
    github.api(token, "DELETE", f"{_repo_path(owner, repo)}/git/refs/heads/{ref_path(name)}")
    _audit(request, request.codebmax_user, "BRANCH_DELETED", f"{owner}/{repo} {name}")
    return JsonResponse({"status": "success"})
