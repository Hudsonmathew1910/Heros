"""
backend/chat_files.py
---------------------
Files that users upload in a chat. They are kept with their message (compressed and encrypted, in our own database),
so they are still there after a page reload and Heros can still read them in later messages. The pictures that Heros
makes (`made`) are kept in the same way, with the reply.

Each user has two spaces, one for uploads and one for what Heros makes. When one is full, nothing is thrown away: the page
shows a card where the user deletes files (storage.js).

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
from django.db import transaction
from django.db.models import BooleanField, ExpressionWrapper, Q, Sum

from backend import media_router
from backend.models import ChatFile

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024       # a bigger file is still read, but not kept
# What one user can store: what Heros made for them, and what they uploaded. Then they have to delete something.
# The free database holds 500 MB, so these can only grow when the files move somewhere else.
MAX_SPACE = {True: 20 * 1024 * 1024, False: 10 * 1024 * 1024}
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


def used(user) -> dict:
    """{made: bytes}: how much of each of the two spaces is taken."""
    rows = ChatFile.objects.filter(user=user, stored__gt=0).values("made").annotate(total=Sum("stored")).order_by()
    return {False: 0, True: 0, **{r["made"]: r["total"] for r in rows}}


def taken_by_others(user, made, replacing=None) -> int:
    """Bytes in a space, without the files of the message `replacing`: those go when it gets its new reply."""
    rows = ChatFile.objects.filter(user=user, made=made)
    return (rows.exclude(chat_id=replacing) if replacing else rows).aggregate(total=Sum("stored"))["total"] or 0


def full(taken, made, needed) -> dict | None:
    """What the page needs to show when `needed` bytes do not fit next to the `taken` ones, or None."""
    if taken + needed <= MAX_SPACE[made]:
        return None
    return {"space": "made" if made else "uploads", "used": taken, "limit": MAX_SPACE[made], "needed": needed}


def uploads_full(user, files, chat_id=None) -> dict | None:
    """Like full(), for the files of a message that is about to be sent. `chat_id`: the message it replaces."""
    here = dict(ChatFile.objects.filter(user=user, chat_id=chat_id, made=False).values_list("id", "stored")) if chat_id else {}
    needed, new = 0, False
    for f in files[:10]:
        if _id(f) in here:                                  # it stays, so it still needs its place
            needed += here[_id(f)]
            continue
        data = _bytes_of(f)
        if data and len(data) <= MAX_FILE_BYTES:
            new = True
            needed += len(_pack(data))
    return full(taken_by_others(user, False, chat_id), False, needed) if new else None


def keep(user, chat_id, files, save_new=True) -> list[dict]:
    """
    Save the files of a message. `files` is what the message has now, so after an edit the others are deleted.
    Returns the files for the page in the same order; one that was not kept has no id, and says `why`.
    """
    out = []
    with transaction.atomic():
        here = set(ChatFile.objects.filter(chat_id=chat_id, made=False).values_list("id", flat=True))
        ChatFile.objects.filter(chat_id=chat_id).exclude(id__in=here & {_id(f) for f in files[:10]}).delete()
        room = MAX_SPACE[False] - used(user)[False]
        for f in files[:10]:
            data, file_id, why = _bytes_of(f), _id(f), ""
            name, mime = str(f.get("name") or "file")[:200], str(f.get("type") or "")[:100]
            if file_id not in here:
                file_id = None
                packed = _pack(data) if data and save_new and len(data) <= MAX_FILE_BYTES else b""
                if packed and len(packed) <= room:
                    room -= len(packed)
                    file_id = ChatFile.objects.create(user=user, chat_id=chat_id, name=name, mime=mime, size=len(data),
                                                      data=packed, stored=len(packed)).id
                else:
                    why = "choice" if not save_new else "full" if packed else "size"
            out.append({"id": str(file_id) if file_id else None, "name": name, "type": mime, "available": bool(file_id),
                        **({"why": why} if why else {})})
    return out


def keep_pictures(user, chat_id, pictures):
    """
    Save what Heros made for a reply. The description is its text, so "make it blue" works in the next message.
    There was room when it was started (see full), so it is kept even when it came out a little bigger: it may have cost money.
    """
    for p in pictures:
        packed = _pack(p["data"])
        ChatFile.objects.create(id=p["id"], user=user, chat_id=chat_id, name=p["name"], mime=p["type"], size=len(p["data"]),
                                data=packed, stored=len(packed), text=p["prompt"], made=True)


def recordings(user, session, files, history=()) -> list[dict]:
    """
    The sounds and videos that a tool can work on, the newest first: of this message, else of the chat, also what Heros
    made. {"name", "data", "new"}; `history` has the files of a temporary chat, which are nowhere else.
    """
    def is_one(mime):
        return str(mime or "").startswith(("audio/", "video/"))

    def sent(files, new):
        for f in files or ():
            data = _bytes_of(f) if isinstance(f, dict) else None
            if data and is_one(media_router.media_type(data)):
                yield {"name": str(f.get("name") or "recording")[:100], "data": data, "new": new}

    found = list(sent(files, True))
    if session:
        rows = ChatFile.objects.filter(user=user, chat__session=session, stored__gt=0).filter(
            Q(mime__startswith="audio/") | Q(mime__startswith="video/")).order_by("-created_at", "-made")[:3]     # both are saved at the end of a turn
        found += [{"name": r.name, "data": data, "new": False} for r in rows if (data := read(r))]
    else:
        found += [f for m in reversed(history) for f in sent(m.get("files"), False)][:3]
    return found


def listing(user) -> list[dict]:
    """The stored files of a user, the biggest first."""
    rows = ChatFile.objects.filter(user=user, stored__gt=0).order_by("-stored").defer("data").select_related("chat")
    return [{"id": str(r.id), "name": r.name, "type": r.mime, "size": r.stored, "date": r.created_at.isoformat(),
             "space": "made" if r.made else "uploads", "chat": str(r.chat.session_id),
             "about": (r.text or "")[:120] if r.made else ""} for r in rows]


def erase(user, ids) -> int:
    """Delete the content of files. The message stays and shows that the file is gone; so does what a picture was about."""
    mine = ChatFile.objects.filter(user=user, id__in=ids, stored__gt=0)
    mine.filter(made=False).update(text="")
    return mine.update(data=None, stored=0)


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

def _extract(name, data, see=media_router.see) -> str:
    """The text of a file. A scanned PDF has none. `see` looks at a picture, with the keys of the user."""
    from backend.handle_file import FileHandler
    ext = os.path.splitext(name)[1].lower()
    if data and FileHandler.TYPES.get(ext) in ("picture", "recording"):
        return see(data)                    # an error goes on: the text must not be saved as empty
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


def _text_of(file, row, see) -> str:
    if not row:
        return _extract(str(file.get("name") or ""), _bytes_of(file), see)
    if row.text is None:                                    # the first question after the upload
        row.text = _extract(row.name, read(row), see)
        ChatFile.objects.filter(id=row.id).update(text=row.text)
    return row.text


def in_history(user, history, see=media_router.see) -> list[dict]:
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
                    what = {"video": "video", "audio": "sound file"}.get(row.mime.split("/")[0], "picture")
                    parts.append(f"[You made a {what} here: {row.text}]")
                continue
            try:
                text = _text_of(f, row, see)
            except Exception as e:
                logger.warning("Could not read an earlier file: %s", type(e).__name__)
                text = ""
            if row and not row.stored and not text:
                parts.append(f"[The user attached the file {name}, and has deleted it since.]")
            elif not text:
                unread += fill(user, [f])                   # a scan: Gemini can look at the pages
                parts.append(f"[The user attached the file {name}. Its text could not be read.]")
            elif room > 0:
                parts.append(f"[The user attached the file {name}:]\n{text[:room]}\n[End of {name}]")
                room -= len(text)
        out.append({**message, "content": "\n\n".join(p for p in parts if p),
                    "files": [f for f in unread if f.get("dataUrl")]})
    return out[::-1]
