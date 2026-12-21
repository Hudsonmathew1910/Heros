"""
backend/chat_files.py
---------------------
Files that users upload in a chat. They are kept with their message (compressed and encrypted, in our own database),
so they are still there after a page reload and Heros can still read them in later messages. The pictures that Heros
makes (`made`) are kept in the same way, with the reply.

Once a file is saved the page only sends its id. Files that the AI writes are not here: those are text inside the
reply (see make_files.py).
"""

import base64
import hashlib
import logging
import os
import tempfile
import uuid
import zlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.cache import cache
from django.db.models import BooleanField, ExpressionWrapper, Q, Sum

from backend import media_router
from backend.models import ChatFile

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024       # a bigger file is still read, but not kept
MAX_USER_BYTES = 25 * 1024 * 1024       # of all files of one user; then the oldest go. The free database holds 500 MB
_MAX_TEXT = 60_000                      # characters of one file, with later messages
_MAX_HISTORY_TEXT = 90_000              # of all files together
_TYPES = {".pdf": "pdf", ".docx": "docx", ".doc": "docx", ".txt": "txt"}


def _pack(data: bytes) -> bytes:
    return base64.urlsafe_b64decode(Fernet(settings.ENCRYPTION_KEY).encrypt(zlib.compress(data)))


def read(row) -> bytes | None:
    """The file itself, or None when it is no longer kept."""
    try:
        return zlib.decompress(Fernet(settings.ENCRYPTION_KEY).decrypt(base64.urlsafe_b64encode(bytes(row.data)))) if row.data else None
    except (InvalidToken, zlib.error):
        logger.error("Chat file %s cannot be read", row.id)
        return None


def _bytes_of(file) -> bytes | None:
    """The content of a file the page sent as a data URL."""
    url = file.get("dataUrl")
    if not isinstance(url, str) or "," not in url:
        return None
    try:
        return base64.b64decode(url.split(",", 1)[1])
    except ValueError:
        return None


def _id(file):
    try:
        return uuid.UUID(str(file.get("id")))
    except ValueError:
        return None


def _rows(user, files, defer=()) -> dict:
    """{id: ChatFile} for the files that only have an id. Only this user's own."""
    ids = {_id(f) for f in files if not f.get("dataUrl")} - {None}
    return {r.id: r for r in ChatFile.objects.filter(user=user, id__in=ids).defer(*defer)} if user and ids else {}


def fill(user, files) -> list[dict]:
    """The files of the current message with their content, also when the page only sent the id."""
    files = [f for f in files if isinstance(f, dict)] if isinstance(files, list) else []
    rows = _rows(user, files)
    out = []
    for f in files:
        row = rows.get(_id(f))
        data = read(row) if row else None
        if data:
            mime = row.mime or "application/octet-stream"
            f = {"id": str(row.id), "name": row.name, "type": mime,
                 "dataUrl": f"data:{mime};base64,{base64.b64encode(data).decode()}"}
        out.append(f)
    return out


def keep(user, chat_id, files) -> list[dict]:
    """
    Save the files of a message. `files` is what the message has now, so after an edit the others are deleted.
    Returns the files for the page in the same order; one that was not kept has no id.
    """
    here = set(ChatFile.objects.filter(chat_id=chat_id, made=False).values_list("id", flat=True))
    out, used = [], set()
    for f in files[:10]:
        data, file_id = _bytes_of(f), _id(f)
        name, mime = str(f.get("name") or "file")[:200], str(f.get("type") or "")[:100]
        if file_id not in here:
            file_id = None
            if data and len(data) <= MAX_FILE_BYTES:
                packed = _pack(data)
                file_id = ChatFile.objects.create(user=user, chat_id=chat_id, name=name, mime=mime, size=len(data),
                                                  data=packed, stored=len(packed)).id
        if file_id:
            used.add(file_id)
        out.append({"id": str(file_id) if file_id else None, "name": name, "type": mime, "available": bool(file_id)})
    ChatFile.objects.filter(chat_id=chat_id).exclude(id__in=used).delete()
    _make_room(user)
    return out


def keep_pictures(user, chat_id, pictures):
    """Save what Heros drew for a reply. The description is its text, so "make it blue" works in the next message."""
    for p in pictures:
        packed = _pack(p["data"])
        ChatFile.objects.create(id=p["id"], user=user, chat_id=chat_id, name=p["name"], mime=p["type"], size=len(p["data"]),
                                data=packed, stored=len(packed), text=p["prompt"], made=True)
    if pictures:
        _make_room(user)


def _make_room(user):
    """Drop the content of the oldest files. Their text stays, if a later question already needed it."""
    mine = ChatFile.objects.filter(user=user, stored__gt=0)
    too_much = (mine.aggregate(total=Sum("stored"))["total"] or 0) - MAX_USER_BYTES
    if too_much <= 0:
        return
    for file_id, size in list(mine.order_by("created_at").values_list("id", "stored")):
        ChatFile.objects.filter(id=file_id).update(data=None, stored=0)
        too_much -= size
        if too_much <= 0:
            return


def of_chats(chat_ids, made=False) -> dict:
    """{message id: its files}, for showing a saved chat. With `made`, the pictures of the replies."""
    out = {}
    rows = ChatFile.objects.filter(chat_id__in=chat_ids, made=made).order_by("created_at").annotate(
        available=ExpressionWrapper(Q(stored__gt=0), output_field=BooleanField()))
    for r in rows.values("id", "chat_id", "name", "mime", "available"):
        out.setdefault(r["chat_id"], []).append(
            {"id": str(r["id"]), "name": r["name"], "type": r["mime"], "available": r["available"]})
    return out


# ── Files of earlier messages ────────────────────────────────────────────────

def _extract(name, data) -> str:
    """The text of a file. A scanned PDF has none."""
    from backend.handle_file import FileHandler
    ext = os.path.splitext(name)[1].lower()
    if data and FileHandler.TYPES.get(ext) == "picture":
        return media_router.see(data)       # an error goes on: the text must not be saved as empty
    if not data or ext not in _TYPES:
        return ""
    key = "file_text_" + hashlib.sha256(data).hexdigest()
    text = cache.get(key)
    if text is None:
        with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as temp:
            temp.write(data)
        try:
            handler = FileHandler()
            text = handler._clean_text(handler._extract_text(temp.name, _TYPES[ext]))[:_MAX_TEXT]
        finally:
            os.remove(temp.name)
        cache.set(key, text, 3600)
    return text


def _text_of(file, row) -> str:
    if not row:
        return _extract(str(file.get("name") or ""), _bytes_of(file))
    if row.text is None:                                    # the first question after the upload
        row.text = _extract(row.name, read(row))
        ChatFile.objects.filter(id=row.id).update(text=row.text)
    return row.text


def in_history(user, history) -> list[dict]:
    """The history with the text of the attached files in it, so that every model can read them, not only Gemini."""
    def files_of(message):
        return [f for f in message["files"] if isinstance(f, dict)] if isinstance(message.get("files"), list) else []

    sent = [f for m in history for f in files_of(m)]
    if not sent:
        return history
    rows = _rows(user, sent, defer=["data"])
    room, out = _MAX_HISTORY_TEXT, []
    for message in reversed(history):                       # the newest files matter most
        parts, unread = [message.get("content") or ""], []
        for f in files_of(message):
            row = rows.get(_id(f))
            name = row.name if row else str(f.get("name") or "file")[:200]
            if message.get("role") == "assistant":
                if row and row.made:
                    what = {"video": "video", "audio": "voice-over"}.get(row.mime.split("/")[0], "picture")
                    parts.append(f"[You made a {what} here: {row.text}]")
                continue
            try:
                text = _text_of(f, row)
            except Exception as e:
                logger.warning("Could not read an earlier file: %s", type(e).__name__)
                text = ""
            if not text:
                unread += fill(user, [f])                   # a scan: Gemini can look at the pages
                parts.append(f"[The user attached the file {name}. Its text could not be read.]")
            elif room > 0:
                parts.append(f"[The user attached the file {name}:]\n{text[:room]}\n[End of {name}]")
                room -= len(text)
        out.append({**message, "content": "\n\n".join(p for p in parts if p),
                    "files": [f for f in unread if f.get("dataUrl")]})
    return out[::-1]
