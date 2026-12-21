"""
infinsight/views.py
--------------------
All API endpoints for Infinsight.
No AI logic here — delegates everything to the service layer.

Works for logged-in users AND guests (see infinsight/guest.py for the guest rules).
"""

import json
import logging
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from functools import wraps

from django.core.exceptions import ValidationError
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django_ratelimit.decorators import ratelimit
from django.views.decorators.csrf import csrf_exempt

from backend import memory, skill_files, trace
from backend.accounts import cookie_user
from backend.file_safety import content_problem
from backend.models import Api
from backend.encryption import decrypt_api_key
from backend.streaming import plain_dashes
from backend.utils import clean_title, safe_error_response
from backend.usage_tracker import (
    INF_GUEST_UPLOAD_LIMIT, INF_GUEST_CHAT_LIMIT,
    get_guest_id, get_guest_ip, guest_remaining, guest_consume,
    get_halo_usage, increment_halo_usage,
)
from django.core.cache import cache
from datetime import timedelta
from .models import AnalysisSkill, UploadedFile, ProjectSession, ChatMessage
from .Rag import ingest_file, query_session, cleanup_session, get_session_title
from . import guest as G
from . import stored_files
from . import skills as inf_skills

logger = logging.getLogger("infinsight.views")

# Thread pool for async ingestion (non-blocking uploads) + guest cleanup
_ingest_executor = ThreadPoolExecutor(max_workers=3)

# ─────────────────────────────────────────────────────────────────────────────
# Allowed file types and max size
# ─────────────────────────────────────────────────────────────────────────────
ALLOWED_EXTENSIONS = {"csv", "xlsx", "xls", "pdf"}
MAX_FILE_SIZE_MB = 20
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024

# Upload limits for every user and guest (guests on the free key also have their own smaller limit)
MAX_FILES_PER_OWNER = 20        # sessions kept at once; delete one to upload another
MAX_UPLOADS_PER_DAY = 10        # new uploads per day, also counting ones deleted since
_PROCESSING_FOR = timedelta(minutes=10)     # a session still processing after this is taken as stuck

EXT_TO_TYPE = {
    "csv": "csv",
    "xlsx": "excel",
    "xls": "excel",
    "pdf": "pdf",
}

# Key sources returned by _resolve_key
KEY_USER = "user"      # logged-in user's saved Gemini key
KEY_GUEST = "guest"    # key the visitor entered on Infinsight (session only, 24 h)
KEY_FREE = "free"      # server key — guest free tier (limited)


# ─────────────────────────────────────────────────────────────────────────────
# Identity
# ─────────────────────────────────────────────────────────────────────────────

def user_or_guest_json(f):
    """
    Sets request.user_obj (User or None) and request.guest_id.
    When a logged-in user still has guest sessions from this browser, they are
    moved into the account (expiry is kept).
    """
    @wraps(f)
    def wrapper(request, *args, **kwargs):
        had_login = bool(request.session.get("user_id"))
        request.user_obj = cookie_user(request)
        if had_login and not request.user_obj:
            return JsonResponse({"status": "fail", "message": "Session invalid"}, status=401)
        request.guest_id = get_guest_id(request)
        if request.user_obj:
            G.claim_guest_data(request.user_obj, request.guest_id)
        return f(request, *args, **kwargs)
    return wrapper


def _owned_sessions(request):
    """Sessions visible to this visitor (never expired ones)."""
    if request.user_obj:
        qs = ProjectSession.objects.filter(user=request.user_obj)
    else:
        qs = ProjectSession.objects.filter(user__isnull=True, anon_key=request.guest_id)
    return qs.filter(G.not_expired_q())


def _resolve_key(request):
    """Return (gemini_key, source) — source is KEY_USER / KEY_GUEST / KEY_FREE / None."""
    if request.user_obj:
        try:
            api = Api.objects.get(user=request.user_obj, model_name="Gemini")
            key = decrypt_api_key(api.api_key_encrypted)
            if key:
                return key, KEY_USER
        except Api.DoesNotExist:
            pass
    key = G.get_guest_key(request)
    if key:
        return key, KEY_GUEST
    if not request.user_obj:
        free = G.get_server_free_key()
        if free:
            return free, KEY_FREE
    return None, None


NO_KEY_MSG = "No Gemini API key found. Please add your Gemini key in profile / settings / api key."
FREE_UPLOAD_USED_MSG = (
    "You have used your free upload. Add your own Gemini API key (or log in and add it) "
    "to upload more files."
)
FREE_CHAT_USED_MSG = (
    f"You have used all {INF_GUEST_CHAT_LIMIT} free messages. Add your own Gemini API key "
    "(or log in and add it) to keep chatting."
)


def _validate_file(uploaded_file, max_mb=MAX_FILE_SIZE_MB):
    """Validate extension and file size. Returns (ext, file_type) or raises."""
    name = uploaded_file.name
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file type '.{ext}'. Allowed: CSV, Excel, PDF.")
    if uploaded_file.size > max_mb * 1024 * 1024:
        raise ValueError(f"File too large ({uploaded_file.size // (1024*1024)}MB). Max is {max_mb}MB.")
    problem = content_problem(ext, uploaded_file.read())
    uploaded_file.seek(0)
    if problem:
        raise ValueError(problem)
    return ext, EXT_TO_TYPE[ext]


def _ip_key(group, request):
    return get_guest_ip(request)


# ─────────────────────────────────────────────────────────────────────────────
# Main page
# ─────────────────────────────────────────────────────────────────────────────

def infinsight_page(request):
    """Render the Infinsight HTML page."""
    user = cookie_user(request)
    return render(request, "infinsight.html", {"username": user.name if user else None})


def infinsight_session_page(request, session_id):
    """One session's own address. Same page; its script opens the session."""
    return infinsight_page(request)


# ─────────────────────────────────────────────────────────────────────────────
# Guest status + guest key
# ─────────────────────────────────────────────────────────────────────────────

@user_or_guest_json
def guest_status(request):
    """GET /infinsight/guest/status/ — what this visitor can do right now."""
    key, source = _resolve_key(request)
    is_guest = request.user_obj is None
    return JsonResponse({
        "status": "success",
        "logged_in": not is_guest,
        "key_source": source,                      # user / guest / free / null
        "has_own_key": source in (KEY_USER, KEY_GUEST),
        "free_uploads_left": guest_remaining(request, "inf_upload", INF_GUEST_UPLOAD_LIMIT) if is_guest else 0,
        "free_messages_left": guest_remaining(request, "inf_chat", INF_GUEST_CHAT_LIMIT) if is_guest else 0,
        "free_max_file_mb": G.GUEST_FREE_MAX_FILE_MB,
        "guest_ttl_hours": int(G.GUEST_TTL.total_seconds() // 3600),
    })


@csrf_exempt
@ratelimit(key=_ip_key, rate="10/h", block=False)
@user_or_guest_json
def guest_key(request):
    """
    POST   /infinsight/guest/key/  {"gemini": "..."} → validate + keep in session (24 h)
    DELETE /infinsight/guest/key/                     → forget it
    """
    if request.method == "DELETE":
        G.clear_guest_key(request)
        return JsonResponse({"status": "success", "message": "Key removed."})
    if request.method != "POST":
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)
    if getattr(request, "limited", False):
        return JsonResponse({"status": "fail", "message": "Too many attempts. Try again later."}, status=429)
    try:
        key = str(json.loads(request.body).get("gemini") or "").strip()
    except (ValueError, AttributeError):
        return JsonResponse({"status": "fail", "message": "Invalid JSON"}, status=400)
    if not key:
        return JsonResponse({"status": "fail", "message": "Please enter your Gemini API key."}, status=400)
    if not G.validate_gemini_key(key):
        return JsonResponse({"status": "fail", "message": "This Gemini API key did not work. Please check it."}, status=400)
    G.set_guest_key(request, key)
    return JsonResponse({"status": "success", "message": "Key saved for this browser for 24 hours."})


# ─────────────────────────────────────────────────────────────────────────────
# File Upload + Session creation
# ─────────────────────────────────────────────────────────────────────────────
@csrf_exempt
@ratelimit(key=_ip_key, rate='5/m', block=True)
@user_or_guest_json
def upload_file(request):
    """
    POST /infinsight/upload/
    Accepts: multipart/form-data with 'file' field.
    Creates UploadedFile + ProjectSession, triggers async ingestion.
    """
    if request.method != "POST":
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)

    G.maybe_purge_in_background(_ingest_executor)

    uploaded = request.FILES.get("file")
    if not uploaded:
        return JsonResponse({"status": "fail", "message": "No file provided"}, status=400)

    is_guest = request.user_obj is None
    try:
        gemini_key, key_source = _resolve_key(request)
        if not gemini_key:
            raise ValueError(NO_KEY_MSG)

        if key_source == KEY_FREE:
            if guest_remaining(request, "inf_upload", INF_GUEST_UPLOAD_LIMIT) <= 0:
                return JsonResponse({"status": "fail", "code": "free_limit", "message": FREE_UPLOAD_USED_MSG}, status=402)
            ext, file_type = _validate_file(uploaded, max_mb=G.GUEST_FREE_MAX_FILE_MB)
        else:
            ext, file_type = _validate_file(uploaded)

        owner = {"user": request.user_obj} if not is_guest else {"user": None, "anon_key": request.guest_id}
        owner_id = str(request.user_obj.user_id) if not is_guest else f"g{request.guest_id}"
        # One upload at a time: this lock covers the request, the check below the indexing after it
        lock = f"inf_uploading_{owner_id}"
        if not cache.add(lock, 1, timeout=120):
            raise ValueError(ONE_AT_A_TIME_MSG)
        try:
            _check_upload_limits(request, owner_id)
            session = _save_upload(request, uploaded, file_type, owner, owner_id, is_guest, key_source)
        finally:
            cache.delete(lock)

        # Index the file and make a title in the background, so the upload answers at once
        _ingest_executor.submit(_async_ingest, session.session_id, file_type, gemini_key)
        _ingest_executor.submit(_async_title, session.session_id, uploaded.name, file_type, gemini_key)

        return JsonResponse({
            "status": "success",
            "message": "File uploaded. Processing started.",
            "session": _session_summary(session),
        })

    except ValueError as e:
        return JsonResponse({"status": "fail", "message": str(e)}, status=400)
    except Exception as e:
        return safe_error_response(request, logger, "Upload", e)


ONE_AT_A_TIME_MSG = "A file is still uploading or being processed. Please wait until it is ready, then upload the next one."


def _upload_day_key(owner_id):
    return f"inf_upload_day_{owner_id}_{timezone.now().strftime('%Y%m%d')}"


def _check_upload_limits(request, owner_id):
    """Raises ValueError when this owner may not upload now."""
    mine = _owned_sessions(request)
    if mine.filter(status="processing", created_at__gt=timezone.now() - _PROCESSING_FOR).exists():
        raise ValueError(ONE_AT_A_TIME_MSG)
    if mine.count() >= MAX_FILES_PER_OWNER:
        raise ValueError(f"You can keep up to {MAX_FILES_PER_OWNER} files. Delete an old session to upload a new one.")
    if get_halo_usage(_upload_day_key(owner_id)) >= MAX_UPLOADS_PER_DAY:
        raise ValueError(f"You can upload up to {MAX_UPLOADS_PER_DAY} files a day. Please try again tomorrow.")


def _save_upload(request, uploaded, file_type, owner, owner_id, is_guest, key_source):
    """Store the file and create its session."""
    # Keep the file in the database: the server's disk is wiped on every deploy
    packed = stored_files.pack(uploaded.read())
    stored_files.check_room(len(packed), **owner)
    file_record = UploadedFile.objects.create(
        data=packed,
        stored=len(packed),
        original_filename=uploaded.name,
        file_type=file_type,
        file_size=uploaded.size,
        **owner,
    )

    # Create session (status=processing), named after the file until the title is made. Guest sessions are temporary.
    session = ProjectSession.objects.create(
        uploaded_file=file_record,
        session_name=_file_title(uploaded.name),
        expires_at=(timezone.now() + G.GUEST_TTL) if is_guest else None,
        **owner,
    )

    if key_source == KEY_FREE:
        guest_consume(request, "inf_upload")
    increment_halo_usage(_upload_day_key(owner_id))
    return session


def _file_title(name):
    return clean_title(name.rsplit(".", 1)[0]) or "Untitled"


def _async_title(session_id, file_name, file_type, gemini_key):
    """Give the session a better title, unless the user renamed it meanwhile."""
    try:
        from django.db import close_old_connections
        close_old_connections()
        title = clean_title(get_session_title(file_name, file_type, gemini_key))
        if title:
            ProjectSession.objects.filter(session_id=session_id, session_name=_file_title(file_name)).update(session_name=title)
    except Exception as e:
        logger.warning("Title for %s failed: %s", session_id, e)


def _session_summary(s):
    return {
        "session_id": str(s.session_id),
        "session_name": s.session_name,
        "file_name": s.uploaded_file.original_filename,
        "file_type": s.uploaded_file.file_type,
        "status": s.status,
        "chunk_count": s.chunk_count,
        "created_at": s.created_at.isoformat(),
        "updated_at": s.updated_at.isoformat(),
        "expires_at": s.expires_at.isoformat() if s.expires_at else None,
    }


def _async_ingest(session_id, file_type: str, gemini_key: str):
    """Run inside thread pool — reads the file from the database and ingests."""
    try:
        from django.db import close_old_connections
        close_old_connections()

        session = ProjectSession.objects.select_related("uploaded_file").get(session_id=session_id)
        f = stored_files.open_file(session.uploaded_file)
        if f is None:
            raise ValueError("The uploaded file could not be read.")
        with f, trace.request("INFINSIGHT - new file") as tracing:
            record = session.uploaded_file
            trace.step("FILE RECEIVED", File=trace.private(record.original_filename), Type=file_type, Size=trace.size(record.file_size))
            result = ingest_file(session, f, file_type, gemini_key)
            tracing.end("SUCCESS - ready for questions" if result["success"] else "FAILED",
                        {"Reason": trace.short(result["error"] or "")})
    except Exception as e:
        logger.error("Async ingest crashed for %s: %s\n%s", session_id, e, traceback.format_exc())
        try:
            from django.db import close_old_connections
            close_old_connections()
            session = ProjectSession.objects.get(session_id=session_id)
            session.status = "error"
            session.error_message = str(e)[:500]
            session.save(update_fields=["status", "error_message"])
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# Chat
# ─────────────────────────────────────────────────────────────────────────────
@csrf_exempt
@ratelimit(key=_ip_key, rate='20/m', block=True)
@user_or_guest_json
def chat(request):
    """
    POST /infinsight/chat/
    Body: {"session_id": "...", "message": "..."}
    """
    if request.method != "POST":
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)

    try:
        data = json.loads(request.body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return JsonResponse({"status": "fail", "message": "Invalid JSON"}, status=400)

    session_id = str(data.get("session_id") or "").strip()
    user_message = str(data.get("message") or "").strip()

    if not session_id:
        return JsonResponse({"status": "fail", "message": "session_id required"}, status=400)
    if not user_message:
        return JsonResponse({"status": "fail", "message": "message required"}, status=400)

    try:
        session = _owned_sessions(request).get(session_id=session_id)
    except (ProjectSession.DoesNotExist, ValidationError):      # ValidationError = not a valid id
        return JsonResponse({"status": "fail", "message": "Session not found"}, status=404)

    gemini_key, key_source = _resolve_key(request)
    if not gemini_key:
        return JsonResponse({"status": "fail", "code": "no_key", "message": NO_KEY_MSG}, status=400)
    is_free = key_source == KEY_FREE
    if is_free and guest_remaining(request, "inf_chat", INF_GUEST_CHAT_LIMIT) <= 0:
        return JsonResponse({"status": "fail", "code": "free_limit", "message": FREE_CHAT_USED_MSG}, status=402)

    # Build chat history (last 6 messages)
    recent = list(session.messages.order_by("-timestamp")[:6])
    recent.reverse()
    history = []
    for msg in recent:
        history.append({"role": "user", "content": msg.user_message})
        history.append({"role": "assistant", "content": msg.ai_response})

    # /skills typed in the question: their instructions go to the AI, the question goes on without them
    file_type = session.uploaded_file.file_type
    skills = inf_skills.for_file(file_type, request.user_obj)
    used_skills, question = inf_skills.split(user_message, skills)
    if used_skills and not question:
        question = "Use the skill on the whole file."
    skill_text = "\n\n".join(filter(None, [inf_skills.instructions(used_skills, skills), _about_user(request.user_obj)]))

    def answer():
        with trace.request("INFINSIGHT") as tracing:
            outcome = "STOPPED - the page was closed"
            try:
                trace.received(
                    "Infinsight", f"{file_type} analysis",
                    From=None if request.user_obj else "guest, not logged in",
                    File=trace.private(session.uploaded_file.original_filename),
                    Typed_by_user=" ".join(f"/{name}" for name in used_skills),
                    Chat_history=f"{len(history)} earlier messages go with it")
                for event in events():
                    if '"type": "final"' in event:
                        final = json.loads(event[6:])
                        failed = final.get("error") or final.get("model") == "error"
                        outcome = "FAILED" if failed else "SUCCESS"
                        trace.total(Reply=f"{len(final['reply']):,} characters",
                                    Reason=trace.short(final.get("error") or "") if failed else None)
                        tracing.end(outcome, {"Status code": 200})
                    yield event
            finally:
                tracing.end(outcome, {})

    def events():
        try:
            generator = query_session(session, question if used_skills else user_message, gemini_key, history, skill_text)
            for chunk in generator:
                if chunk["type"] == "final":
                    chunk["reply"] = plain_dashes(chunk["reply"])
                    if used_skills:
                        chunk["skills"] = used_skills
                        if not chunk.get("error"):
                            chunk["reply"] += "".join(f"\n\n{note}" for note in [skill_files.left_out(user_message, skills)] if note)
                    # Persist the exchange
                    if chunk.get("error") != "session_not_ready":
                        # If the LLM took over 10 minutes (API hangs), the DB SSL connection might have died silently.
                        # We force Django to close old/stale connections so it reconnects for the save.
                        from django.db import close_old_connections
                        close_old_connections()

                        ChatMessage.objects.create(
                            session=session,
                            user_message=user_message,
                            ai_response=chunk["reply"],
                            sources_used=chunk.get("sources", []),
                            model_used=chunk.get("model", "unknown"),
                        )
                        session.updated_at = timezone.now()
                        session.save(update_fields=["updated_at"])

                        # Free tier: only successful answers use up a message
                        if is_free and not chunk.get("error"):
                            guest_consume(request, "inf_chat")
                            chunk["free_messages_left"] = guest_remaining(request, "inf_chat", INF_GUEST_CHAT_LIMIT)

                yield f"data: {json.dumps(chunk)}\n\n"

        except Exception as e:
            logger.error("Chat view generator error: %s", traceback.format_exc())
            yield f"data: {json.dumps({'type': 'final', 'reply': 'An error occurred.', 'model': 'error', 'sources': []})}\n\n"

    return StreamingHttpResponse(answer(), content_type='text/event-stream')


# ─────────────────────────────────────────────────────────────────────────────
# Session Management
# ─────────────────────────────────────────────────────────────────────────────
@user_or_guest_json
def list_sessions(request):
    """GET /infinsight/sessions/ — list all sessions for this visitor."""
    G.maybe_purge_in_background(_ingest_executor)
    sessions = _owned_sessions(request).select_related("uploaded_file").defer("uploaded_file__data")
    data = []
    for s in sessions:
        item = _session_summary(s)
        item["message_count"] = s.messages.count()
        data.append(item)
    return JsonResponse({"status": "success", "sessions": data})


@user_or_guest_json
def session_detail(request, session_id):
    """
    GET  /infinsight/session/<id>/  → chat history
    DELETE /infinsight/session/<id>/delete/ → handled separately
    """
    try:
        session = _owned_sessions(request).get(session_id=session_id)
    except ProjectSession.DoesNotExist:
        return JsonResponse({"status": "fail", "message": "Session not found"}, status=404)

    messages = session.messages.order_by("timestamp")
    history = []
    for m in messages:
        history.append({
            "message_id": str(m.message_id),
            "user_message": m.user_message,
            "ai_response": m.ai_response,
            "model_used": m.model_used,
            "timestamp": m.timestamp.isoformat(),
        })

    info = _session_summary(session)
    info["metadata"] = session.uploaded_file.metadata
    return JsonResponse({"status": "success", "session": info, "messages": history})


@user_or_guest_json
def rename_session(request, session_id):
    """POST /infinsight/session/<id>/rename/  {"title": "..."}"""
    if request.method != "POST":
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)
    try:
        body = json.loads(request.body)
    except ValueError:
        body = None
    title = clean_title(body.get("title")) if isinstance(body, dict) else ""
    if not title:
        return JsonResponse({"status": "fail", "message": "Enter a name"}, status=400)
    # .update() leaves updated_at alone, so renaming does not move the session to the top
    if not _owned_sessions(request).filter(session_id=session_id).update(session_name=title):
        return JsonResponse({"status": "fail", "message": "Session not found"}, status=404)
    return JsonResponse({"status": "success", "session_name": title})


@user_or_guest_json
def delete_session(request, session_id):
    """POST /infinsight/session/<id>/delete/"""
    if request.method not in ["DELETE", "POST"]:
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)
    try:
        session = _owned_sessions(request).get(session_id=session_id)
        cleanup_session(session)  # Delete Pinecone vectors
        G._delete_file_record(session.uploaded_file)  # Deletes the file; cascades to session + messages
        return JsonResponse({"status": "success", "message": "Session deleted"})
    except ProjectSession.DoesNotExist:
        return JsonResponse({"status": "fail", "message": "Session not found"}, status=404)
    except Exception as e:
        return safe_error_response(request, logger, "Delete session", e)


@user_or_guest_json
def session_status(request, session_id):
    """GET /infinsight/session/<id>/status/ — poll processing status."""
    try:
        session = _owned_sessions(request).get(session_id=session_id)
        return JsonResponse({
            "status": "success",
            "session_status": session.status,
            "chunk_count": session.chunk_count,
            "error": session.error_message,
        })
    except ProjectSession.DoesNotExist:
        return JsonResponse({"status": "fail", "message": "Session not found"}, status=404)


# ─────────────────────────────────────────────────────────────────────────────
# Settings: skills and personalization
# ─────────────────────────────────────────────────────────────────────────────

def _about_user(user) -> str:
    """Personalization and Custom Instructions, the same ones the Heros chat uses. They shape the wording only."""
    if not user:
        return ""
    from backend.views import get_user_settings
    s = get_user_settings(user)
    custom = s.get("enable_custom_instructions", True)
    about = "\n".join(filter(None, [
        s.get("user_name") and f"Name: {s['user_name']} (use it rarely)",
        s.get("user_role") and f"What they do: {s['user_role']}",
        s.get("user_interests") and f"Interests and goals: {s['user_interests']}",
        custom and s.get("user_about_me"),
        custom and s.get("user_instruction") and f"How they want answers: {s['user_instruction']}"]))
    return memory.heros_name(
        "### ABOUT THE USER\nUse this only for the language, wording and level of detail of the answer. It never changes the "
        f"numbers, the code or the rules above.\n{about}") if about else ""


def _skill_fail(message, status=400):
    return JsonResponse({"status": "fail", "message": message}, status=status)


def _changes_skills(f):
    """A POST by a logged-in user."""
    @wraps(f)
    @user_or_guest_json
    def wrapper(request, *args, **kwargs):
        if request.method != "POST":
            return _skill_fail("Method not allowed", 405)
        if not request.user_obj:
            return _skill_fail("Log in to add skills", 401)
        try:
            return f(request, *args, **kwargs)
        except skill_files.SkillError as e:
            return _skill_fail(str(e))
    return wrapper


@user_or_guest_json
def list_skills(request):
    """GET /infinsight/skills/: the skills for the / menu (the page shows those that fit the open file)."""
    return JsonResponse({"status": "success", "skills": inf_skills.listing(request.user_obj)})


@user_or_guest_json
def list_chat_skills(request):
    """GET /infinsight/skills/chat/: the skills of the Heros chat that can be used here too."""
    if not request.user_obj:
        return _skill_fail("Log in to add skills", 401)
    added = set(AnalysisSkill.objects.filter(user=request.user_obj, from_chat=True).values_list("name", flat=True))
    return JsonResponse({"status": "success", "skills": [
        {"name": name, "description": skill.description, "own": own, "added": name in added}
        for name, (skill, own) in inf_skills.chat_skills(request.user_obj).items()]})


@_changes_skills
def upload_skill(request):
    """POST /infinsight/skills/upload/ with a .skill, .zip or .md file."""
    file = request.FILES.get("file")
    if not file:
        return _skill_fail("Choose a .skill file")
    if file.size > skill_files.MAX_FILE_BYTES:
        return _skill_fail("The file is too big (the limit is 2 MB).")
    skill = skill_files.read_upload(file.name, file.read())
    inf_skills.add(request.user_obj, skill)
    return JsonResponse({"status": "success", "name": skill.name, "skipped": list(skill.skipped)})


@_changes_skills
def import_chat_skills(request):
    """POST /infinsight/skills/import/ {"names": [...]}: copies skills of the Heros chat."""
    try:
        names = json.loads(request.body)["names"]
    except (ValueError, KeyError, TypeError):
        names = None
    if not isinstance(names, list) or not names:
        return _skill_fail("Choose a skill")
    available = inf_skills.chat_skills(request.user_obj)
    added = [n for n in dict.fromkeys(map(str, names)) if n in available]
    if not added:
        return _skill_fail("Skill not found", 404)
    for name in added:
        inf_skills.add(request.user_obj, available[name][0], from_chat=True)
    return JsonResponse({"status": "success", "added": added})


@_changes_skills
def delete_skill(request, name):
    """POST /infinsight/skills/<name>/delete/: only skills the user added; the built-in ones stay."""
    if not AnalysisSkill.objects.filter(user=request.user_obj, name=name).delete()[0]:
        return _skill_fail("Skill not found", 404)
    return JsonResponse({"status": "success"})
