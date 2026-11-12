"""Tests for the Python sandbox origin (sandbox.py)."""

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from backend.models import User

from .tests import PLAIN_STATIC

SITE = "https://heros.example.test"
SANDBOX = "https://sandbox.example.test"
HOSTS = ["heros.example.test", "sandbox.example.test", "testserver"]
BRIDGE = "/__codebmax/bridge/"
WORKER = "/__codebmax/sw.js"


@override_settings(
    SITE_URL=SITE, CODEBMAX_PREVIEW_ORIGIN=SANDBOX, ALLOWED_HOSTS=HOSTS,
    STORAGES=PLAIN_STATIC, SECURE_SSL_REDIRECT=False,
)
class SandboxHostTests(TestCase):
    def sandbox_get(self, path, **extra):
        return self.client.get(path, HTTP_HOST="sandbox.example.test", **extra)

    def test_bridge_is_served_to_the_heros_site(self):
        response = self.sandbox_get(BRIDGE, data={"parent": SITE})
        self.assertEqual(response.status_code, 200)
        csp = response["Content-Security-Policy"]
        self.assertIn(f"frame-ancestors {SITE}", csp)
        self.assertIn(f"script-src {SITE} 'wasm-unsafe-eval'", csp)
        self.assertIn("default-src 'none'", csp)
        self.assertEqual(response["Cross-Origin-Embedder-Policy"], "require-corp")
        self.assertEqual(response["Cross-Origin-Resource-Policy"], "cross-origin")
        self.assertNotIn("X-Frame-Options", response)
        self.assertContains(response, f'src="{SITE}/static/codebmax/js/sandbox-bridge.js"')

    def test_bridge_refuses_other_sites(self):
        for parent in ["https://evil.example", "", "javascript:alert(1)", f"{SITE}/path", SANDBOX]:
            with self.subTest(parent=parent):
                response = self.sandbox_get(BRIDGE, data={"parent": parent})
                self.assertEqual(response.status_code, 400)

    def test_sandbox_host_sets_no_cookies(self):
        response = self.sandbox_get(BRIDGE, data={"parent": SITE})
        self.assertEqual(response.cookies, {})

    def test_service_worker_can_serve_the_whole_sandbox(self):
        response = self.sandbox_get(WORKER)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Service-Worker-Allowed"], "/")
        self.assertTrue(response["Content-Type"].startswith("text/javascript"))
        self.assertIn(b"codebmax-http", response.content)

    def test_sandbox_host_refuses_everything_else(self):
        for path in ["/", "/codebmax/", "/admin/", "/codebmax/github/api/status/", "/api/anything/"]:
            with self.subTest(path=path):
                response = self.sandbox_get(path)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.cookies, {})

    def test_sandbox_refuses_unsafe_methods(self):
        response = self.client.post(BRIDGE + f"?parent={SITE}", HTTP_HOST="sandbox.example.test")
        self.assertEqual(response.status_code, 405)

    def test_heros_host_refuses_the_sandbox_files(self):
        for path in [BRIDGE + f"?parent={SITE}", WORKER]:
            with self.subTest(path=path):
                response = self.client.get(path, HTTP_HOST="heros.example.test")
                self.assertEqual(response.status_code, 404)


@override_settings(SITE_URL=SITE, ALLOWED_HOSTS=HOSTS, STORAGES=PLAIN_STATIC)
class EditorSandboxTests(TestCase):
    def setUp(self):
        cache.clear()
        user = User.objects.create(name="Ada", email="ada@example.com", password_hash="unused")
        session = self.client.session
        session["user_id"] = str(user.user_id)
        session.save()

    def get_editor(self):
        return self.client.get(reverse("codebmax_editor"), HTTP_HOST="heros.example.test")

    @override_settings(CODEBMAX_PREVIEW_ORIGIN=SANDBOX)
    def test_editor_may_embed_only_the_sandbox(self):
        response = self.get_editor()
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"https://*.webcontainer-api.io {SANDBOX}", response["Content-Security-Policy"])
        self.assertContains(response, f'data-preview-origin="{SANDBOX}"')

    @override_settings(CODEBMAX_PREVIEW_ORIGIN="")
    def test_python_stays_off_without_a_sandbox_in_production(self):
        response = self.get_editor()
        self.assertContains(response, 'data-preview-origin=""')
        self.assertNotIn("sandbox.example.test", response["Content-Security-Policy"])

    @override_settings(CODEBMAX_PREVIEW_ORIGIN="https://heros.example.test")
    def test_sandbox_never_shares_the_heros_host(self):
        response = self.get_editor()
        self.assertContains(response, 'data-preview-origin=""')

    @override_settings(CODEBMAX_PREVIEW_ORIGIN="https://sandbox.example.test/path?x=1")
    def test_a_malformed_sandbox_address_is_ignored(self):
        response = self.get_editor()
        self.assertContains(response, 'data-preview-origin=""')
