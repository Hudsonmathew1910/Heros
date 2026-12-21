import logging
import time
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.http import Http404, JsonResponse
from django_ratelimit.exceptions import Ratelimited

logger = logging.getLogger('django.request')
metrics_logger = logging.getLogger('hero_ai.metrics')      # only in logs/hero_ai.log, not on the console

class RequestSizeLimitMiddleware:
    """
    Blocks requests that exceed a certain size to prevent DoS.
    Defaults to 20MB.
    """
    def __init__(self, get_response):
        self.get_response = get_response
        self.max_bytes = 20 * 1024 * 1024  # 20MB

    def __call__(self, request):
        content_length = request.META.get('CONTENT_LENGTH')
        if content_length and int(content_length) > self.max_bytes:
            return JsonResponse({
                'status': 'fail', 'error': 'Payload too large',
                'message': 'The files are too big to send. Please use smaller files, or fewer at once.'}, status=413)
        return self.get_response(request)

class CrossSiteRequestMiddleware:
    """
    Stops other websites from acting with a visitor's login (CSRF). Most API views are csrf_exempt, because the Zeno
    extension calls them too, so the Origin header, which every browser sends with such a request, is checked here.
    Calls without cookies stay open to all sites: guest chat and the developer API.
    """
    SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS', 'TRACE')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in self.SAFE_METHODS and self._from_another_site(request) and (
                settings.SESSION_COOKIE_NAME in request.COOKIES or request.path.startswith('/api/auth/')):
            return JsonResponse({'status': 'fail', 'message': 'Requests from other websites are not allowed.'}, status=403)
        return self.get_response(request)

    @staticmethod
    def _from_another_site(request) -> bool:
        origin = request.headers.get('Origin')
        if not origin:                                          # not a browser
            return False
        site = urlsplit(origin)
        if site.scheme and site.scheme not in ('http', 'https'):        # a browser extension
            return False
        return site.netloc != request.META.get('HTTP_HOST', request.META.get('SERVER_NAME')) \
            and origin not in settings.CSRF_TRUSTED_ORIGINS


class SecurityHeadersMiddleware:
    """
    Adds a Content-Security-Policy. It has no script-src: the pages use inline scripts, and the preview of web pages
    made by the AI (a sandboxed frame) inherits the policy and loads libraries from any site.
    """
    POLICY = "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault('Content-Security-Policy', self.POLICY)
        return response


class GlobalExceptionHandlerMiddleware:
    """
    Turns an unhandled view error on an API path into safe JSON.
    Pages keep Django's own error pages. (Django converts view errors to responses before
    __call__ could catch them, so this must be process_exception.)
    """
    API_PREFIXES = ('/api/', '/infinsight/', '/zuno/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if not request.path.startswith(self.API_PREFIXES):
            return None
        if isinstance(exception, Ratelimited):
            return JsonResponse(
                {'status': 'fail', 'message': 'Too many requests. Please wait a minute and try again.'}, status=429)
        if isinstance(exception, (Http404, PermissionDenied, SuspiciousOperation)):
            return None
        logger.error("Unhandled Exception: %s", exception, exc_info=exception,
                     extra={'status_code': 500, 'request': request})
        return JsonResponse(
            {'status': 'fail', 'message': 'Something went wrong. Please try again later.'}, status=500)

class RequestMetricsMiddleware:
    """
    Logs request durations and status codes.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start_time = time.time()
        response = self.get_response(request)
        duration = time.time() - start_time
        
        # Log response metrics
        if not request.path.startswith('/static/'):
            metrics_logger.info("Response metrics | path=%s | method=%s | status=%s | duration=%.3fs",
                                request.path, request.method, response.status_code, duration)
        
        return response
