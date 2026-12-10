"""Checks for the Heros-wide security settings."""
import io
from contextlib import redirect_stdout

from django.conf import settings
from django.test import TestCase


class SecuritySettingsTests(TestCase):
    def test_cors_is_limited_to_the_api(self):
        api = self.client.options(
            "/api/auth/check-session",
            headers={"Origin": "https://example.com", "Access-Control-Request-Method": "GET"},
        )
        self.assertIn("access-control-allow-origin", api.headers)
        page = self.client.get("/infinsight/", headers={"Origin": "https://example.com"})
        self.assertNotIn("access-control-allow-origin", page.headers)

    def test_cors_never_allows_credentials(self):
        self.assertFalse(settings.CORS_ALLOW_CREDENTIALS)

    def test_session_keys_are_not_printed(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.client.get("/api/auth/check-session", headers={"X-Session-Id": "secret-session-key-123"})
        self.assertNotIn("secret-session-key-123", output.getvalue())

    def test_the_insecure_fallback_key_is_gone(self):
        self.assertNotEqual(settings.SECRET_KEY, "django-insecure-fallback-key-change-in-production")
