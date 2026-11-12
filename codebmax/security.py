"""Security headers for CodeBmax pages. These apply only to this app's routes."""

from functools import wraps

# Monaco sets styles at runtime, so style-src needs 'unsafe-inline'.
# Inline scripts stay blocked by script-src.
def build_content_security_policy(preview_origin=""):
    """The editor's policy, with the Python sandbox's origin allowed as a frame when there is one."""
    if not preview_origin:
        return CONTENT_SECURITY_POLICY
    return CONTENT_SECURITY_POLICY.replace(
        "frame-src https://stackblitz.com https://*.webcontainer-api.io",
        f"frame-src https://stackblitz.com https://*.webcontainer-api.io {preview_origin}",
    )


CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'none'",
    # Python runs as WebAssembly. This doesn't allow JavaScript eval.
    "script-src 'self' 'wasm-unsafe-eval'",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self' data:",
    "img-src 'self' data: blob:",
    # Python and its packages run in the sandbox frame (see sandbox.py), not on this page.
    # 127.0.0.1 is the CodeBmax Connect helper on the user's own computer, which needs its
    # own random code for every request.
    "connect-src 'self' http://127.0.0.1:*",
    # Monaco starts its workers from blob: URLs. Without this they run on the main
    # thread, which can freeze the page. Only scripts on this page can create them.
    "worker-src 'self' blob:",
    "manifest-src 'none'",
    "media-src 'none'",
    "object-src 'none'",
    # The terminal's engine runs in a stackblitz.com iframe, and previews of running
    # projects come from webcontainer-api.io. Both are separate origins that can't read
    # this page, and neither exists until the user starts the terminal.
    "frame-src https://stackblitz.com https://*.webcontainer-api.io",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
    # Strings can't be written into the page as HTML or script. This blocks most DOM XSS.
    "require-trusted-types-for 'script'",
])

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    # COOP and COEP also give the page cross-origin isolation, which the
    # planned WebContainers terminal requires.
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    # StackBlitz refuses the Node terminal's frame without a Referer. This setting
    # sends only the site's origin, never the page path, and only over HTTPS.
    "Referrer-Policy": "strict-origin",
    "Permissions-Policy": (
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), hid=(), "
        "bluetooth=(), midi=(), display-capture=(), publickey-credentials-get=()"
    ),
    "X-Robots-Tag": "noindex, nofollow",
    "Cache-Control": "no-store, private",
}


def codebmax_headers(view):
    """Set the CodeBmax security headers on every response from a view."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        for name, value in SECURITY_HEADERS.items():
            response[name] = value
        # The Python sandbox runs in a frame from its own origin (see sandbox.py).
        preview_origin = getattr(request, "codebmax_preview_origin", "")
        if preview_origin:
            response["Content-Security-Policy"] = build_content_security_policy(preview_origin)
        return response

    return wrapper
