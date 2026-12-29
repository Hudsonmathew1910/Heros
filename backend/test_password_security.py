"""
Passwords, saved secrets and error replies: the production rules.

  python manage.py test backend.test_password_security --settings=hero_ai.settings_test
"""
import json
import logging

from cryptography.fernet import Fernet
from django.core.cache import caches
from django.contrib.auth.hashers import make_password
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from backend import encryption
from backend.models import User
from backend.utils import safe_error_response
from backend.views import validate_password

ARGON2_FIRST = ["django.contrib.auth.hashers.Argon2PasswordHasher", "django.contrib.auth.hashers.PBKDF2PasswordHasher"]
GOOD = "Blue-Harbor-2026"


class PasswordRules(SimpleTestCase):
    def test_short_password_is_refused(self):
        self.assertIn("at least 10", validate_password("Abcdefgh1"))

    def test_huge_password_is_refused(self):
        self.assertIn("at most 128", validate_password("A1" + "x" * 200))

    def test_password_with_the_email_name_is_refused(self):
        self.assertIn("email name", validate_password("Robertson2026", "robertson@example.com"))

    def test_a_strong_password_passes(self):
        self.assertIsNone(validate_password(GOOD, "alex@example.com"))


@override_settings(PASSWORD_HASHERS=ARGON2_FIRST)
class Argon2Hashing(TestCase):
    def setUp(self):
        caches["default"].clear()

    def login(self, password=GOOD):
        return self.client.post("/api/auth/login", json.dumps({"email": "pw@example.com", "password": password}),
                                content_type="application/json")

    def test_new_passwords_are_argon2id(self):
        self.assertTrue(make_password(GOOD).startswith("argon2$argon2id$"))

    def test_an_old_pbkdf2_hash_still_logs_in_and_is_upgraded(self):
        old = make_password(GOOD, hasher="pbkdf2_sha256")
        user = User.objects.create(name="Pw", email="pw@example.com", password_hash=old)
        self.assertEqual(self.login().status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.password_hash.startswith("argon2$argon2id$"))
        # and the upgraded hash works the next time
        self.client.post("/api/auth/logout")
        self.assertEqual(self.login().status_code, 200)

    def test_a_wrong_password_does_not_change_the_hash(self):
        old = make_password(GOOD, hasher="pbkdf2_sha256")
        user = User.objects.create(name="Pw", email="pw@example.com", password_hash=old)
        self.assertEqual(self.login("Wrong-Password-1").status_code, 401)
        user.refresh_from_db()
        self.assertEqual(user.password_hash, old)


class KeyRotation(SimpleTestCase):
    def test_data_from_the_old_key_opens_and_new_data_uses_the_new_key(self):
        old, new = Fernet.generate_key(), Fernet.generate_key()
        with self.settings(ENCRYPTION_KEY=old, ENCRYPTION_KEYS_OLD=[]):
            saved = encryption.encrypt_api_key("sk-test-123")
        with self.settings(ENCRYPTION_KEY=new, ENCRYPTION_KEYS_OLD=[old]):
            self.assertEqual(encryption.decrypt_api_key(saved), "sk-test-123")
            rotated = encryption.rotate_text(saved)
        with self.settings(ENCRYPTION_KEY=new, ENCRYPTION_KEYS_OLD=[]):
            self.assertEqual(encryption.decrypt_api_key(rotated), "sk-test-123")


class ErrorReplies(SimpleTestCase):
    def test_no_traceback_reaches_the_browser_even_for_a_superuser(self):
        request = RequestFactory().get("/")
        request.session = {}
        request.user_obj = type("U", (), {"is_superuser": True})()
        log = logging.getLogger("test.quiet")
        log.disabled = True
        try:
            raise ValueError("https://provider.example/v1?key=sk-secret-value")
        except ValueError as e:
            body = json.loads(safe_error_response(request, log, "Test", e).content)
        self.assertNotIn("sk-secret-value", body["message"])
        self.assertNotIn("Traceback", body["message"])
        self.assertIn(body["ref"], body["message"])


class BreachedPasswords(SimpleTestCase):
    """The service is faked: tests never go online."""

    def fake(self, password, count):
        import hashlib
        from unittest import mock
        rest = hashlib.sha1(password.encode()).hexdigest().upper()[5:]
        reply = mock.Mock(text=f"0000000000000000000000000000000000A:0\r\n{rest}:{count}\r\n", raise_for_status=lambda: None)
        return mock.patch("backend.password_check.requests.get", return_value=reply)

    def test_a_breached_password_is_refused(self):
        with self.settings(PASSWORD_BREACH_CHECK=True), self.fake(GOOD, 3120) as get:
            self.assertIn("data breach", validate_password(GOOD))
        sent = get.call_args[0][0]
        self.assertTrue(sent.endswith("/range/" + __import__("hashlib").sha1(GOOD.encode()).hexdigest().upper()[:5]))
        self.assertNotIn(GOOD, sent)

    def test_a_padding_line_does_not_count(self):
        with self.settings(PASSWORD_BREACH_CHECK=True), self.fake(GOOD, 0):
            self.assertIsNone(validate_password(GOOD))

    def test_when_the_service_is_down_the_password_is_allowed(self):
        from unittest import mock
        import requests
        with self.settings(PASSWORD_BREACH_CHECK=True), \
                mock.patch("backend.password_check.requests.get", side_effect=requests.ConnectionError):
            self.assertIsNone(validate_password(GOOD))

    def test_switched_off_it_never_calls_out(self):
        from unittest import mock
        with self.settings(PASSWORD_BREACH_CHECK=False), mock.patch("backend.password_check.requests.get") as get:
            self.assertIsNone(validate_password(GOOD))
        get.assert_not_called()
