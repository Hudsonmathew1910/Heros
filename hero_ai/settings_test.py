"""Settings for automated tests, locally and on GitHub Actions.

Uses SQLite and a test-only key, so tests never touch the Neon database or real secrets.
Run with: python manage.py test codebmax backend infinsight zuno --settings=hero_ai.settings_test
"""
import os

os.environ["DEBUG"] = "True"
os.environ.setdefault("SECRET_KEY", "test-only-key-not-for-any-real-deployment")
# A fixed, valid Fernet key, used only in tests.
os.environ.setdefault("ENCRYPTION_KEY", "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=")

from .settings import *  # noqa: E402,F401,F403
from .settings import BASE_DIR  # noqa: E402

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "test-db.sqlite3",
    }
}
# Plain storage, so tests don't need collectstatic to have run.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
# Fixed GitHub values, so a local .env can't switch the tests between OAuth app and
# GitHub App mode. The GitHub App tests turn app mode on themselves.
GITHUB_CLIENT_ID = "test-client"
GITHUB_CLIENT_SECRET = "test-secret"
GITHUB_APP_SLUG = ""
