"""CodeBmax views. Phase 1 serves one page, and the editor itself runs in the browser."""

import json
import logging
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_safe
from django_ratelimit.decorators import ratelimit

from backend.models import User
from backend.usage_tracker import get_guest_ip

from .github_validation import ValidationFailed
from .github_validation import owner as valid_owner
from .github_validation import repo as valid_repo
from .security import codebmax_headers

logger = logging.getLogger("hero_ai.views")

# These also name the folders under static/codebmax/vendor/.
MONACO_VERSION = "0.57.0"
XTERM_VERSION = "6.0.0"
XTERM_FIT_VERSION = "0.11.0"
WEBCONTAINER_VERSION = "1.6.4"
PYODIDE_VERSION = "314.0.7"
PRETTIER_VERSION = "3.9.10"
PDFJS_VERSION = "6.4.299"
LOGIN_URL = "/?action=login"


def _rate_key(group, request):
    user_id = request.session.get("user_id")
    return f"user:{user_id}" if user_id else f"ip:{get_guest_ip(request)}"


def _error_page(request, status, title, message):
    return render(
        request,
        "codebmax/error.html",
        {"title": title, "message": message},
        status=status,
    )


def _storage_scope(user):
    """Return an opaque per-user ID that keeps browser drafts apart between accounts."""
    return salted_hmac("codebmax.storage-scope", str(user.user_id)).hexdigest()[:32]


@codebmax_headers
@require_safe
@ensure_csrf_cookie
@ratelimit(key=_rate_key, rate="120/m", block=False)
def editor(request):
    """Render the editor for a signed-in user, and send anyone else to log in."""
    if getattr(request, "limited", False):
        logger.warning("CodeBmax rate limit reached | path=%s", request.path)
        response = _error_page(
            request,
            429,
            "Too many requests",
            "Please wait a minute, then reload the page.",
        )
        response["Retry-After"] = "60"
        return response

    user_id = request.session.get("user_id")
    if not user_id:
        return redirect(LOGIN_URL)

    try:
        user = User.objects.filter(user_id=user_id).first()
    except ValidationError:
        user = None  # A malformed ID can't belong to any account.
    except DatabaseError as exc:
        logger.exception("CodeBmax could not load the signed-in user: %s", type(exc).__name__)
        return _error_page(
            request,
            503,
            "CodeBmax is unavailable",
            "We couldn't reach the database. Please try again in a moment.",
        )

    if user is None:
        # The account no longer exists, so the session is no longer valid.
        request.session.flush()
        return redirect(LOGIN_URL)

    from .sandbox import preview_origin  # sandbox.py imports this module's versions

    request.codebmax_preview_origin = preview_origin(request)
    return render(
        request,
        "codebmax/editor.html",
        {
            "storage_scope": _storage_scope(user),
            "preview_origin": request.codebmax_preview_origin,
            "monaco_loader": f"codebmax/vendor/monaco-editor-{MONACO_VERSION}/vs/loader.js",
            "xterm_module": f"codebmax/vendor/xterm-{XTERM_VERSION}/xterm.mjs",
            "xterm_css": f"codebmax/vendor/xterm-{XTERM_VERSION}/xterm.css",
            "xterm_fit_module": f"codebmax/vendor/xterm-addon-fit-{XTERM_FIT_VERSION}/addon-fit.mjs",
            "webcontainer_module": f"codebmax/vendor/webcontainer-api-{WEBCONTAINER_VERSION}/esm/index.js",
            "pyodide_module": f"codebmax/vendor/pyodide-{PYODIDE_VERSION}/pyodide.mjs",
            "prettier_module": f"codebmax/vendor/prettier-{PRETTIER_VERSION}/standalone.mjs",
            "pdfjs_module": f"codebmax/vendor/pdfjs-{PDFJS_VERSION}/pdf.min.mjs",
            "pdfjs_worker": f"codebmax/vendor/pdfjs-{PDFJS_VERSION}/pdf.worker.min.mjs",
        },
    )


CONNECT_AGENT_FILE = Path(__file__).resolve().parent / "connect_agent.mjs"


def _site_origin(request):
    """This site's origin: SITE_URL in production, or the address in use while developing."""
    if settings.DEBUG:
        return f"{request.scheme}://{request.get_host()}"
    parts = urlsplit(settings.SITE_URL)
    return f"{parts.scheme}://{parts.netloc}"


@codebmax_headers
@require_safe
@ratelimit(key=_rate_key, rate="30/m", block=False)
def connect_helper(request):
    """The CodeBmax Connect helper, set to trust only this site. It holds no secrets."""
    if getattr(request, "limited", False):
        return HttpResponse("Too many requests.", status=429, content_type="text/plain")
    site = _site_origin(request)
    source = CONNECT_AGENT_FILE.read_text(encoding="utf-8")
    source = source.replace("'__CODEBMAX_SITE__'", json.dumps(site))
    source = source.replace("__CODEBMAX_ORIGINS__", json.dumps([site]))
    response = HttpResponse(source, content_type="text/javascript; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="codebmax-connect.mjs"'
    return response


@codebmax_headers
@require_safe
def open_repo_link(request, owner, repo):
    """A shareable link such as /codebmax/gh/owner/repo/, which opens that repository."""
    target = reverse("codebmax_editor")
    try:
        query = urlencode({"repo": f"{valid_owner(owner)}/{valid_repo(repo)}"})
    except ValidationFailed:
        return redirect(target)
    return redirect(f"{target}?{query}")
