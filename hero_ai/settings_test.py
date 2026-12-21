"""Settings for automated tests, locally and on GitHub Actions.

Uses SQLite and a test-only key, so tests never touch the Neon database or real secrets.
Run with: python manage.py test backend infinsight zuno --settings=hero_ai.settings_test
"""
import os

os.environ["DEBUG"] = "True"
os.environ.setdefault("SECRET_KEY", "test-only-key-not-for-any-real-deployment")
# A fixed, valid Fernet key, used only in tests.
os.environ.setdefault("ENCRYPTION_KEY", "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=")

# Fake AI keys, set before .env is read, so tests act the same with and without a .env
# and never use a real key. The live model checks are the one thing that needs real keys.
if not os.environ.get("RUN_LIVE_MODEL_CHECKS"):
    for _name in ("Gemini_K", "Groq_", "Openrouter_k", "HF_TOKEN_"):
        for _number in (1, 2, 3):
            os.environ[f"{_name}{_number}"] = "test-only-key"
    for _name in ("Cloudflare_Test", "Pollinations_Test", "Nvidia_Test", "Wavespeed_Test"):
        os.environ[_name] = "test-only-key"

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
# The tests empty the default cache before each test, and the counters of the rate limits must start again too.
RATELIMIT_USE_CACHE = "default"
