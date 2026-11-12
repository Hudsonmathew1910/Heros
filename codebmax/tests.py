import re
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse

from backend.models import User

from . import views
from .security import SECURITY_HEADERS

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static" / "codebmax"
PLAIN_STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(STORAGES=PLAIN_STATIC)
class EditorPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("codebmax_editor")
        self.user = User.objects.create(name="Ada", email="ada@example.com", password_hash="unused")

    def sign_in(self, user=None):
        session = self.client.session
        session["user_id"] = str((user or self.user).user_id)
        session.save()

    def test_guest_is_sent_to_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, views.LOGIN_URL, fetch_redirect_response=False)

    def test_session_for_deleted_user_is_cleared(self):
        self.sign_in()
        self.user.delete()
        response = self.client.get(self.url)
        self.assertRedirects(response, views.LOGIN_URL, fetch_redirect_response=False)
        self.assertNotIn("user_id", self.client.session)

    def test_malformed_session_user_id_is_treated_as_signed_out(self):
        session = self.client.session
        session["user_id"] = "not-a-uuid"
        session.save()
        response = self.client.get(self.url)
        self.assertRedirects(response, views.LOGIN_URL, fetch_redirect_response=False)
        self.assertNotIn("user_id", self.client.session)

    def test_session_key_header_is_not_accepted(self):
        self.sign_in()
        session_key = self.client.session.session_key
        self.client.cookies.clear()
        response = self.client.get(self.url, headers={"X-Session-Id": session_key})
        self.assertEqual(response.status_code, 302)

    def test_signed_in_user_gets_the_editor(self):
        self.sign_in()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "codebmax/editor.html")
        self.assertContains(response, 'id="agentPanel"')

    def test_only_safe_methods_are_allowed(self):
        self.sign_in()
        for method in (self.client.post, self.client.put, self.client.delete):
            self.assertEqual(method(self.url).status_code, 405)

    def test_security_headers_on_every_response(self):
        guest = self.client.get(self.url)
        self.sign_in()
        signed_in = self.client.get(self.url)
        rejected = self.client.post(self.url)
        for response in (guest, signed_in, rejected):
            for name, value in SECURITY_HEADERS.items():
                self.assertEqual(response[name], value)

    def test_csp_blocks_inline_scripts_and_other_sites(self):
        csp = SECURITY_HEADERS["Content-Security-Policy"]
        directives = dict(part.split(" ", 1) for part in csp.split("; "))
        self.assertEqual(directives["default-src"], "'none'")
        self.assertEqual(directives["script-src"], "'self' 'wasm-unsafe-eval'")
        self.assertEqual(
            directives["connect-src"],
            "'self' http://127.0.0.1:*",
        )
        self.assertEqual(directives["frame-ancestors"], "'none'")
        # StackBlitz's engine and project previews are the only other sites, and only as frames.
        self.assertEqual(directives["frame-src"], "https://stackblitz.com https://*.webcontainer-api.io")
        # The two frames above, and the Connect helper on 127.0.0.1.
        self.assertEqual(csp.count("http"), 3)
        self.assertNotIn(" 'unsafe-eval'", csp)

    def test_csp_requires_trusted_types(self):
        self.assertIn("require-trusted-types-for 'script'", SECURITY_HEADERS["Content-Security-Policy"])

    def test_versioned_libraries_are_cached_for_a_year(self):
        from django.conf import settings as django_settings
        immutable = django_settings.WHITENOISE_IMMUTABLE_FILE_TEST
        self.assertTrue(immutable("", "/static/codebmax/vendor/monaco-editor-0.57.0/vs/loader.js"))
        self.assertTrue(immutable("", "/static/codebmax/vendor/pyodide-314.0.7/pyodide.mjs"))
        self.assertFalse(immutable("", "/static/codebmax/js/app.js"))
        self.assertFalse(immutable("", "/static/heros/css/tokens.css"))

    def test_page_loads_nothing_from_other_sites(self):
        self.sign_in()
        html = self.client.get(self.url).content.decode()
        sources = re.findall(r'(?:src|href)="([^"]+)"', html)
        self.assertTrue(sources)
        for source in sources:
            self.assertFalse(source.startswith(("http:", "https:", "//")), source)

    def test_page_has_no_inline_scripts_or_handlers(self):
        self.sign_in()
        html = self.client.get(self.url).content.decode()
        for attributes, body in re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S):
            self.assertIn("src=", attributes)
            self.assertEqual(body.strip(), "")
        self.assertIsNone(re.search(r"\son[a-z]+=", html))

    def test_page_does_not_expose_the_user(self):
        self.sign_in()
        html = self.client.get(self.url).content.decode()
        self.assertNotIn(str(self.user.user_id), html)
        self.assertNotIn(self.user.email, html)

    def test_storage_scope_is_per_user(self):
        other = User.objects.create(name="Bo", email="bo@example.com", password_hash="unused")
        self.assertNotEqual(views._storage_scope(self.user), views._storage_scope(other))
        self.assertNotIn(str(self.user.user_id), views._storage_scope(self.user))

    def test_rate_limit_returns_429(self):
        self.sign_in()
        for _ in range(120):
            self.assertEqual(self.client.get(self.url).status_code, 200)
        with self.assertLogs("hero_ai.views", level="WARNING"):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "60")
        self.assertEqual(response["X-Frame-Options"], "DENY")

    def test_database_error_shows_a_safe_page(self):
        self.sign_in()
        with patch.object(views.User.objects, "filter", side_effect=DatabaseError("secret host detail")):
            with self.assertLogs("hero_ai.views", level="ERROR"):
                response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)
        self.assertTemplateUsed(response, "codebmax/error.html")
        self.assertNotContains(response, "secret host detail", status_code=503)

    def test_repo_link_redirects_to_the_editor(self):
        response = self.client.get("/codebmax/gh/ada/site/")
        self.assertRedirects(response, f"{self.url}?repo=ada%2Fsite", fetch_redirect_response=False)

    def test_bad_repo_link_goes_to_the_plain_editor(self):
        response = self.client.get("/codebmax/gh/bad%40owner/site/")
        self.assertRedirects(response, self.url, fetch_redirect_response=False)

    def test_home_page_links_to_codebmax(self):
        self.assertContains(self.client.get(reverse("home")), f'href="{self.url}"')


class ShippedAssetTests(TestCase):
    def test_monaco_is_self_hosted_at_the_pinned_version(self):
        vendor = STATIC_DIR / "vendor" / f"monaco-editor-{views.MONACO_VERSION}"
        for name in ("LICENSE", "vs/loader.js", "vs/editor/editor.main.js"):
            self.assertTrue((vendor / name).is_file(), name)

    def test_app_javascript_avoids_dangerous_sinks(self):
        banned = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function")
        scripts = list((STATIC_DIR / "js").glob("*.js"))
        self.assertTrue(scripts)
        for script in scripts:
            self.assertIsNone(banned.search(script.read_text(encoding="utf-8")), script.name)

    def test_only_the_github_module_makes_network_calls(self):
        # local-terminal.js talks to the CodeBmax Connect helper, and only on 127.0.0.1 (below).
        banned = re.compile(r"\bfetch\(|XMLHttpRequest|WebSocket|sendBeacon|EventSource")
        for script in (STATIC_DIR / "js").glob("*.js"):
            if script.name not in ("github-api.js", "local-terminal.js"):
                self.assertIsNone(banned.search(script.read_text(encoding="utf-8")), script.name)

    def test_the_connect_terminal_only_talks_to_this_computer(self):
        source = (STATIC_DIR / "js" / "local-terminal.js").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"\bfetch\(", source)), 1)
        self.assertIn("fetch(`http://127.0.0.1:${this.port}", source)
        self.assertEqual(re.findall(r"https?://[\w.-]+", source), ["http://127.0.0.1"] * source.count("http://127.0.0.1"))

    def test_connect_helper_trusts_only_this_site(self):
        response = self.client.get(reverse("codebmax_connect_helper"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="codebmax-connect.mjs"')
        source = response.content.decode()
        self.assertNotIn("__CODEBMAX_", source)
        self.assertIn('const ALLOWED_ORIGINS = new Set(["', source)
        self.assertIn("server.listen(port, '127.0.0.1'", source)

    def test_vendored_files_match_their_recorded_fingerprints(self):
        # Catches a library file being changed, added or removed without updating the
        # manifest. Run manage.py codebmax_vendor_manifest after a deliberate update.
        import hashlib
        import json

        manifest = json.loads((APP_DIR / "vendor-manifest.json").read_text(encoding="utf-8"))
        vendor = STATIC_DIR / "vendor"
        on_disk = {
            path.relative_to(vendor).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in vendor.rglob("*") if path.is_file()
        }
        self.assertEqual(sorted(on_disk), sorted(manifest["files"]))
        changed = [name for name, digest in on_disk.items() if manifest["files"][name] != digest]
        self.assertEqual(changed, [])

    def test_all_vendored_libraries_are_present(self):
        vendor = STATIC_DIR / "vendor"
        expected = [
            f"xterm-{views.XTERM_VERSION}/xterm.mjs",
            f"xterm-{views.XTERM_VERSION}/xterm.css",
            f"xterm-addon-fit-{views.XTERM_FIT_VERSION}/addon-fit.mjs",
            f"webcontainer-api-{views.WEBCONTAINER_VERSION}/esm/index.js",
            f"pyodide-{views.PYODIDE_VERSION}/pyodide.mjs",
            f"pyodide-{views.PYODIDE_VERSION}/pyodide.asm.wasm",
            f"pyodide-{views.PYODIDE_VERSION}/python_stdlib.zip",
            f"prettier-{views.PRETTIER_VERSION}/standalone.mjs",
            f"prettier-{views.PRETTIER_VERSION}/plugins/babel.mjs",
            f"pdfjs-{views.PDFJS_VERSION}/pdf.min.mjs",
            f"pdfjs-{views.PDFJS_VERSION}/pdf.worker.min.mjs",
        ]
        for name in expected:
            self.assertTrue((vendor / name).is_file(), name)

    def test_vendored_files_avoid_folder_names_git_ignores(self):
        # .gitignore skips these names, so files under them would never be deployed.
        ignored = {"dist", "build", "lib", "scripts", "env", "venv", "media", "logs"}
        for path in (STATIC_DIR / "vendor").rglob("*"):
            if path.is_dir():
                self.assertNotIn(path.name.lower(), ignored, str(path))

    def test_app_is_installed(self):
        self.assertIn("codebmax", settings.INSTALLED_APPS)
