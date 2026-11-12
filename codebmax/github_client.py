"""The only code that talks to GitHub. Hosts are fixed, and tokens are never logged."""

import logging
from urllib.parse import quote, urlencode

import requests
from django.conf import settings

logger = logging.getLogger("hero_ai.views")

API_BASE = "https://api.github.com"
OAUTH_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
OAUTH_TOKEN_URL = "https://github.com/login/oauth/access_token"
OAUTH_SCOPES = "repo read:user"
# Connect, then read. The read limit stays under gunicorn's 30-second worker timeout.
TIMEOUT = (5, 20)
API_VERSION = "2022-11-28"
# Base64 makes a 5 MB file about 6.7 MB, plus a little JSON.
MAX_BLOB_RESPONSE_BYTES = 7 * 1024 * 1024


class GitHubError(Exception):
    """A failure with a message that's safe to show the user."""

    def __init__(self, message, status=502, code="github_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class GitHubAuthError(GitHubError):
    """GitHub rejected the token, so the user has to connect again."""

    def __init__(self):
        super().__init__(
            "GitHub no longer accepts this connection. Please connect again.",
            status=401,
            code="reconnect",
        )


def path_part(value):
    """Encode one URL path segment, including any slash."""
    return quote(str(value), safe="")


def ref_path(branch):
    """Encode a branch name, whose slashes are part of the API path."""
    return quote(branch, safe="/")


def _raise_for_response(response):
    status = response.status_code
    if status == 401:
        raise GitHubAuthError()
    if status in (403, 429):
        if response.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in response.headers:
            raise GitHubError("GitHub's rate limit was reached. Please try again later.", 429, "rate_limited")
        detail = _error_text(response).lower()
        if "workflow" in detail:
            raise GitHubError(
                "GitHub doesn't allow this connection to change workflow files in .github/workflows.",
                403,
                "workflow_scope",
            )
        raise GitHubError("GitHub refused this request. You may not have access.", 403, "forbidden")
    if status in (301, 302, 307, 308):
        raise GitHubError("This repository has moved. Reload your repository list.", 404, "moved")
    if status == 404:
        raise GitHubError("GitHub couldn't find that, or you don't have access to it.", 404, "not_found")
    if status == 409:
        raise GitHubError("This branch has changed on GitHub. Refresh, then try again.", 409, "conflict")
    if status == 422:
        raise GitHubError("GitHub rejected this change. Check the names and try again.", 422, "rejected")
    if status >= 400:
        logger.warning("GitHub returned an unexpected status: %s", status)
        raise GitHubError("GitHub had a problem. Please try again.", 502, "upstream")


def _error_text(response):
    try:
        return str(response.json().get("message", ""))
    except ValueError:
        return ""


def _send(method, url, **kwargs):
    # Redirects stay off so a token can't be carried to a URL this code didn't choose.
    try:
        return requests.request(method, url, timeout=TIMEOUT, allow_redirects=False, **kwargs)
    except requests.Timeout as exc:
        raise GitHubError("GitHub took too long to respond. Please try again.", 504, "timeout") from exc
    except requests.RequestException as exc:
        logger.warning("Could not reach GitHub: %s", type(exc).__name__)
        raise GitHubError("Couldn't reach GitHub. Please try again.", 502, "unreachable") from exc


def _headers(token, accept="application/vnd.github+json"):
    return {
        "Accept": accept,
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": "Heros-CodeBmax",
    }


def _parse_json(response):
    try:
        return response.json()
    except ValueError as exc:
        raise GitHubError("GitHub sent an unreadable response. Please try again.", 502, "upstream") from exc


def api(token, method, path, *, params=None, json=None, accept="application/vnd.github+json"):
    """Call the GitHub API and return its decoded JSON."""
    url = f"{API_BASE}{path}"
    if params:
        url = f"{url}?{urlencode(params)}"
    response = _send(method, url, headers=_headers(token, accept), json=json)
    _raise_for_response(response)
    return None if response.status_code == 204 or not response.content else _parse_json(response)


def get_blob(token, owner, repo, sha):
    """Fetch a file's base64 content, stopping early if it's too large for the editor."""
    url = f"{API_BASE}/repos/{path_part(owner)}/{path_part(repo)}/git/blobs/{sha}"
    response = _send("GET", url, headers=_headers(token), stream=True)
    try:
        _raise_for_response(response)
        total = 0
        chunks = []
        for chunk in response.iter_content(64 * 1024):
            total += len(chunk)
            if total > MAX_BLOB_RESPONSE_BYTES:
                raise GitHubError("This file is larger than 5 MB, so it can't be opened.", 413, "too_large")
            chunks.append(chunk)
        response._content = b"".join(chunks)
        return _parse_json(response)
    except requests.RequestException as exc:
        raise GitHubError("Couldn't reach GitHub. Please try again.", 502, "unreachable") from exc
    finally:
        response.close()


def is_app():
    """True when CodeBmax uses a GitHub App rather than an OAuth app."""
    return bool(settings.GITHUB_APP_SLUG)


def install_url():
    """Where a user picks which repositories the GitHub App may use."""
    return f"https://github.com/apps/{quote(settings.GITHUB_APP_SLUG, safe='')}/installations/new"


def authorize_url(state, redirect_uri):
    params = {
        "client_id": settings.GITHUB_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "state": state,
        "allow_signup": "false",
    }
    # A GitHub App's access comes from its permissions and installations, not scopes.
    if not is_app():
        params["scope"] = OAUTH_SCOPES
    return f"{OAUTH_AUTHORIZE_URL}?{urlencode(params)}"


def _token_request(fields, failure_status):
    """Posts to GitHub's token endpoint. Returns the token details as a dict."""
    response = _send(
        "POST",
        OAUTH_TOKEN_URL,
        headers={"Accept": "application/json", "User-Agent": "Heros-CodeBmax"},
        json={"client_id": settings.GITHUB_CLIENT_ID, "client_secret": settings.GITHUB_CLIENT_SECRET, **fields},
    )
    if response.status_code != 200:
        raise GitHubError("GitHub sign-in failed. Please try again.", 502, "oauth_failed")
    # GitHub reports problems such as an expired code with status 200 and an error field.
    data = _parse_json(response)
    token = data.get("access_token") if isinstance(data, dict) else None
    if not token:
        raise GitHubError("GitHub sign-in failed. Please try again.", failure_status, "oauth_failed")
    return {
        "access_token": token,
        "scopes": str(data.get("scope", ""))[:255],
        "refresh_token": data.get("refresh_token") or "",
        "expires_in": _seconds(data.get("expires_in")),
        "refresh_expires_in": _seconds(data.get("refresh_token_expires_in")),
    }


def _seconds(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def exchange_code(code, redirect_uri):
    """Swaps a sign-in code for tokens."""
    return _token_request({"code": code, "redirect_uri": redirect_uri}, 400)


def refresh_access_token(refresh_token):
    """Renews an expiring GitHub App token. GitHub then invalidates the old pair."""
    try:
        return _token_request({"grant_type": "refresh_token", "refresh_token": refresh_token}, 401)
    except GitHubError as exc:
        # The refresh token was revoked or has expired, so the user has to connect again.
        raise GitHubAuthError() from exc


def revoke_grant(token):
    """Ask GitHub to remove this app's access. Returns False if that failed."""
    url = f"{API_BASE}/applications/{path_part(settings.GITHUB_CLIENT_ID)}/grant"
    try:
        response = _send(
            "DELETE",
            url,
            auth=(settings.GITHUB_CLIENT_ID, settings.GITHUB_CLIENT_SECRET),
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "Heros-CodeBmax",
            },
            json={"access_token": token},
        )
    except GitHubError:
        return False
    return response.status_code in (204, 404)
