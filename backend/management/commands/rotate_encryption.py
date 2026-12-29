"""
Re-encrypt every stored secret and file with the current ENCRYPTION_KEY.

Changing the key:
  1. Generate a new key:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  2. Set ENCRYPTION_KEY=<new key> and ENCRYPTION_KEYS_OLD=<old key>, restart. Everything still opens.
  3. python manage.py rotate_encryption --dry-run     (shows what would change, changes nothing)
     python manage.py rotate_encryption
  4. When it reports 0 left on old keys, remove ENCRYPTION_KEYS_OLD and restart.

It reads the raw database values, so it never encrypts data twice. If anything cannot be opened with
the keys given (the old key is missing), it stops before changing a single row.
"""
import base64

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from backend.encryption import fernet
from backend.models import EncryptedTextField

# Encrypted columns that are not EncryptedTextField: (app, model, field, kind)
EXTRA = [
    ("backend", "Api", "api_key_encrypted", "text"),
    ("backend", "ExternalProviderKeys", "gemini_key", "text"),
    ("backend", "ExternalProviderKeys", "groq_key", "text"),
    ("backend", "ExternalProviderKeys", "openrouter_key", "text"),
    ("backend", "ExternalProviderKeys", "huggingface_key", "text"),
    ("backend", "ChatFile", "data", "bytes"),
    ("infinsight", "UploadedFile", "data", "bytes"),
]


def _columns():
    for model in apps.get_models():
        for f in model._meta.concrete_fields:
            if isinstance(f, EncryptedTextField):
                yield model, f, "text"
    for app, name, field, kind in EXTRA:
        model = apps.get_model(app, name)
        yield model, model._meta.get_field(field), kind


def _token(value, kind):
    if kind == "bytes":
        return base64.urlsafe_b64encode(bytes(value))
    return value.encode()


def _back(token, kind):
    return base64.urlsafe_b64decode(token) if kind == "bytes" else token.decode()


class Command(BaseCommand):
    help = "Re-encrypt stored secrets and files with the current ENCRYPTION_KEY (see the file for the steps)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Check and count only; change nothing.")

    def handle(self, *args, dry_run=False, **opts):
        f = fernet()
        current = Fernet(settings.ENCRYPTION_KEY)
        plan, unreadable = [], []
        for model, field, kind in _columns():
            table, col, pk = model._meta.db_table, field.column, model._meta.pk.column
            qn = connection.ops.quote_name
            with connection.cursor() as c:
                c.execute(f"SELECT {qn(pk)}, {qn(col)} FROM {qn(table)} WHERE {qn(col)} IS NOT NULL")
                rows = c.fetchall()
            for key, value in rows:
                if value in ("", b""):
                    continue
                token = _token(value, kind)
                try:
                    current.decrypt(token)
                    continue                                    # already on the current key
                except InvalidToken:
                    pass
                try:
                    plan.append((table, col, pk, key, _back(f.rotate(token), kind)))
                except InvalidToken:
                    if kind == "text" and not token.startswith(b"gAAAA"):
                        plan.append((table, col, pk, key, _back(f.encrypt(token), kind)))   # saved unencrypted
                    else:
                        unreadable.append(f"{table}.{col} #{key}")

        if unreadable:
            raise CommandError(
                f"{len(unreadable)} values cannot be opened with ENCRYPTION_KEY or ENCRYPTION_KEYS_OLD, "
                f"so nothing was changed. Add the missing old key to ENCRYPTION_KEYS_OLD. First ones: {unreadable[:5]}"
            )
        by_col = {}
        for table, col, *_ in plan:
            by_col[f"{table}.{col}"] = by_col.get(f"{table}.{col}", 0) + 1
        for name, n in sorted(by_col.items()):
            self.stdout.write(f"  {name}: {n}")
        if dry_run:
            self.stdout.write(self.style.WARNING(f"Dry run: {len(plan)} values would be re-encrypted. Nothing changed."))
            return
        with transaction.atomic(), connection.cursor() as c:
            qn = connection.ops.quote_name
            for table, col, pk, key, new in plan:
                c.execute(f"UPDATE {qn(table)} SET {qn(col)} = %s WHERE {qn(pk)} = %s", [new, key])
        self.stdout.write(self.style.SUCCESS(f"Re-encrypted {len(plan)} values. 0 left on old keys."))
