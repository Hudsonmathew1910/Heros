"""Records a SHA-256 fingerprint for every vendored library file.

Run this after deliberately updating a library in static/codebmax/vendor/. A test then
fails if any of those files changes without the manifest being updated with it.
"""

import hashlib
import json
from pathlib import Path

from django.core.management.base import BaseCommand

APP_DIR = Path(__file__).resolve().parents[2]
VENDOR = APP_DIR / "static" / "codebmax" / "vendor"
MANIFEST = APP_DIR / "vendor-manifest.json"


class Command(BaseCommand):
    help = "Writes codebmax/vendor-manifest.json with a SHA-256 hash of every vendored file."

    def handle(self, *args, **options):
        files = {
            path.relative_to(VENDOR).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(VENDOR.rglob("*"))
            if path.is_file()
        }
        MANIFEST.write_text(json.dumps({"files": files}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        self.stdout.write(f"Recorded {len(files)} files in {MANIFEST.name}.")
