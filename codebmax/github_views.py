"""GitHub sign-in and the JSON API the editor uses. CSRF protection stays on for all of it."""

import json
import logging
import secrets
from functools import wraps

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_GET, require_POST
from django_ratelimit.core import is_ratelimited

from backend.models import User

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


def _token(request):
    return request.github_connection.access_token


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
        token, scopes = github.exchange_code(code, _callback_url(request))
        profile = github.api(token, "GET", "/user")
        GitHubConnection.objects.update_or_create(
            user=user,
            defaults={
                "access_token": token,
                "github_login": str(profile["login"])[:39],
                "github_id": int(profile["id"]),
                "scopes": scopes,
            },
        )
    except (GitHubError, KeyError, TypeError, ValueError, DatabaseError) as exc:
        logger.warning("CodeBmax GitHub sign-in failed: %s", type(exc).__name__)
        return _editor_redirect("error")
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
    return JsonResponse({"status": "success", "revoked": revoked})


@codebmax_headers
@require_GET
@github_api("read", READ_RATE)
def repos(request):
    try:
        page = min(max(int(request.GET.get("page", 1)), 1), MAX_REPO_PAGES)
    except ValueError as exc:
        raise ValidationFailed("That page number isn't valid.") from exc
    data = github.api(
        _token(request), "GET", "/user/repos",
        params={"per_page": 100, "sort": "pushed", "page": page},
    )
    return JsonResponse({
        "status": "success",
        "has_more": len(data) == 100 and page < MAX_REPO_PAGES,
        "repos": [
            {
                "owner": repo["owner"]["login"],
                "name": repo["name"],
                "private": bool(repo.get("private")),
                "default_branch": repo.get("default_branch"),
                "can_push": bool((repo.get("permissions") or {}).get("push")),
            }
            for repo in data
        ],
    })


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
    # Build the link here so the page never opens a URL taken from a response.
    url = f"https://github.com/{path_part(owner)}/{path_part(repo)}/pull/{int(data['number'])}"
    return JsonResponse({"status": "success", "number": int(data["number"]), "url": url})
