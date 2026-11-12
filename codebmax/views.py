"""CodeBmax views. Phase 1 serves one page, and the editor itself runs in the browser."""

import logging
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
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


PREVIEW_CONNECT_POLICY = "; ".join([
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'unsafe-inline'",
    "frame-src https://stackblitz.com",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
])


@require_safe
def preview_connect(request, token):
    """Links a terminal preview opened in its own tab back to its terminal (WebContainers).

    It reads no session and sends no data of its own: its script only passes messages
    between the preview tab that opened it and StackBlitz. It deliberately has no
    Cross-Origin-Opener-Policy, because that would cut the link to the preview tab.
    """
    response = render(request, "codebmax/preview_connect.html")
    response["Content-Security-Policy"] = PREVIEW_CONNECT_POLICY
    # Django adds same-origin by default, which would cut the link to the preview tab.
    response["Cross-Origin-Opener-Policy"] = "unsafe-none"
    response["X-Frame-Options"] = "DENY"
    response["X-Content-Type-Options"] = "nosniff"
    # StackBlitz needs to see which site embeds it, but never the page path.
    response["Referrer-Policy"] = "strict-origin"
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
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
