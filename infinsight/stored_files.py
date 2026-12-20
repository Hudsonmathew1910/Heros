"""
infinsight/stored_files.py
--------------------------
The files users upload to Infinsight are kept in our own database (compressed and encrypted), not on the server's
disk: the disk of most hosts is wiped on every deploy or restart. Pinecone keeps only the chunks and their vectors;
questions about CSV and Excel files load the whole file again from here, so answers can use every row.

Files of older uploads that are still on disk are read from there.
"""

import base64
import io
import logging
import os
import zlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db.models import Sum

logger = logging.getLogger(__name__)

MAX_OWNER_BYTES = 25 * 1024 * 1024      # stored (compressed) bytes of all files of one user or guest. The free database holds 500 MB
FULL_MSG = ("Your Infinsight storage is full ({used} of {limit} MB). "
            "Delete an old session to upload a new file.")


def pack(data: bytes) -> bytes:
    return base64.urlsafe_b64decode(Fernet(settings.ENCRYPTION_KEY).encrypt(zlib.compress(data)))


def unpack(data) -> bytes | None:
    try:
        return zlib.decompress(Fernet(settings.ENCRYPTION_KEY).decrypt(base64.urlsafe_b64encode(bytes(data))))
    except (InvalidToken, zlib.error, TypeError):
        return None


def used_bytes(user=None, anon_key="") -> int:
    from infinsight.models import UploadedFile
    mine = UploadedFile.objects.filter(user=user) if user else UploadedFile.objects.filter(user__isnull=True, anon_key=anon_key)
    return mine.aggregate(total=Sum("stored"))["total"] or 0


def check_room(packed_size: int, user=None, anon_key="") -> None:
    """Raises ValueError when this file does not fit in the owner's space."""
    used = used_bytes(user, anon_key)
    if used + packed_size > MAX_OWNER_BYTES:
        mb = 1024 * 1024
        raise ValueError(FULL_MSG.format(used=round(used / mb, 1), limit=MAX_OWNER_BYTES // mb))


def open_file(record):
    """The uploaded file as a file object to read, or None when it is no longer there."""
    if record.data:
        data = unpack(record.data)
        if data is not None:
            return io.BytesIO(data)
        logger.error("Infinsight file %s cannot be read", record.file_id)
    try:
        if record.file and os.path.exists(record.file.path):     # an upload from before the files were in the database
            return open(record.file.path, "rb")
    except (ValueError, OSError):
        pass
    return None
