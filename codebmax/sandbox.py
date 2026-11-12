"""The Python sandbox: a separate origin where CodeBmax runs Python and previews Python web apps.

Code from a project can be untrusted, for example a repository someone shared. Python run on
the Heros origin could use the browser's fetch with the user's Heros cookies, read the CSRF
token from a page, and act on their GitHub through CodeBmax's API. So Python runs on another
origin instead (CODEBMAX_PREVIEW_ORIGIN), which has no Heros cookies and serves only two
files: the bridge page and its service worker. Everything else on that host is refused.

Locally, http://preview.localhost:<port> is used. Browsers send *.localhost to this computer,
so it needs no setup.
"""

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseNotFound
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_safe

from .views import PYODIDE_VERSION

SANDBOX_PREFIX = "/__codebmax/"
BRIDGE_PATH = f"{SANDBOX_PREFIX}bridge/"
WORKER_PATH = f"{SANDBOX_PREFIX}sw.js"
DEV_PREVIEW_HOST = "preview.localhost"
SERVICE_WORKER_FILE = Path(__file__).resolve().parent / "static" / "codebmax" / "js" / "sandbox-sw.js"


def _origin(scheme, host):
    return f"{scheme}://{host}"


def _clean_origin(value):
    """Return value as scheme://host[:port], or '' if it isn't a plain http(s) origin."""
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        return ""
    return _origin(parts.scheme, parts.netloc.lower())


def configured_preview_origin():
    origin = _clean_origin(getattr(settings, "CODEBMAX_PREVIEW_ORIGIN", "") or "")
    site = _clean_origin(getattr(settings, "SITE_URL", "") or "")
    # Set to the site's own host by mistake, it would share Heros's cookies and take over
    # the whole site, so it's ignored and Python stays off.
    if origin and site and urlsplit(origin).hostname == urlsplit(site).hostname:
        return ""
    return origin


def preview_origin(request):
    """The sandbox origin for the editor page that's being served, or '' if there's none."""
    origin = configured_preview_origin()
    if not origin and settings.DEBUG:
        port = request.get_port()
        origin = _origin("http", f"{DEV_PREVIEW_HOST}:{port}" if port not in ("80", "") else DEV_PREVIEW_HOST)
    if not origin:
        return ""
    # The sandbox must never share a host with Heros, or it would share Heros's cookies.
    if urlsplit(origin).hostname == request.get_host().split(":")[0].lower():
        return ""
    return origin


def is_preview_host(host):
    host = (host or "").lower()
    origin = configured_preview_origin()
    if origin:
        return host == urlsplit(origin).netloc
    return settings.DEBUG and host.split(":")[0] == DEV_PREVIEW_HOST


def allowed_parents(request):
    """The Heros origins allowed to embed the sandbox."""
    parents = {_clean_origin(getattr(settings, "SITE_URL", "") or "")}
    parents.update(_clean_origin(value) for value in getattr(settings, "CODEBMAX_PARENT_ORIGINS", []))
    if settings.DEBUG:
        port = request.get_port()
        suffix = "" if port in ("80", "") else f":{port}"
        parents.update({f"http://localhost{suffix}", f"http://127.0.0.1{suffix}"})
    parents.discard("")
    return parents


class PreviewHostMiddleware:
    """Keeps the sandbox host to its two files, and the sandbox files off the Heros host."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        on_preview_host = is_preview_host(request.META.get("HTTP_HOST", ""))
        in_sandbox_path = request.path.startswith(SANDBOX_PREFIX)
        if on_preview_host and request.path not in (BRIDGE_PATH, WORKER_PATH):
            return _refuse(
                "This address only works inside CodeBmax. Open the Preview panel there to see your app."
            )
        if in_sandbox_path and not on_preview_host:
            return _refuse("Not found.")
        return self.get_response(request)


def _refuse(message):
    response = HttpResponseNotFound(message, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cross-Origin-Resource-Policy"] = "cross-origin"
    return response


def _bridge_policy(parent):
    return "; ".join([
        "default-src 'none'",
        # The bridge and Python's worker load from Heros's static files.
        f"script-src {parent} 'wasm-unsafe-eval'",
        # The service worker comes from this origin, and Python's worker starts from a blob.
        # A module worker's imports count as worker scripts, so Heros's static files are listed too.
        f"worker-src 'self' blob: {parent}",
        f"connect-src {parent} https://cdn.jsdelivr.net https://pypi.org https://files.pythonhosted.org",
        "img-src 'none'",
        "style-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        # Only the CodeBmax page that asked for it can show the bridge.
        f"frame-ancestors {parent}",
    ])


@xframe_options_exempt
@require_safe
def bridge(request):
    """The hidden page that runs Python and answers the preview's requests."""
    parent = _clean_origin(request.GET.get("parent", ""))
    if not parent or parent not in allowed_parents(request):
        return HttpResponseBadRequest("This page only works inside CodeBmax.", content_type="text/plain")
    static = f"{parent}/{settings.STATIC_URL.lstrip('/')}"
    response = render(request, "codebmax/sandbox_bridge.html", {
        "parent": parent,
        "bridge_script": f"{static}codebmax/js/sandbox-bridge.js",
        "worker_url": f"{static}codebmax/js/python-worker.js",
        "pyodide_url": f"{static}codebmax/vendor/pyodide-{PYODIDE_VERSION}/pyodide.mjs",
    })
    response["Content-Security-Policy"] = _bridge_policy(parent)
    # Isolation lets Ctrl+C reach running Python, and CORP lets the CodeBmax page embed it.
    response["Cross-Origin-Embedder-Policy"] = "require-corp"
    response["Cross-Origin-Resource-Policy"] = "cross-origin"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


@lru_cache(maxsize=1)
def _service_worker_source():
    return SERVICE_WORKER_FILE.read_text(encoding="utf-8")


@require_safe
def service_worker(request):
    """Turns the preview's requests into calls to the Python app running in the bridge."""
    response = HttpResponse(_service_worker_source(), content_type="text/javascript; charset=utf-8")
    # The worker lives under /__codebmax/ but serves the whole sandbox origin.
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response
