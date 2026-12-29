from django_ratelimit.decorators import ratelimit
"""
views.py — Heros Django views
backend/view.py

Changes from original:
  • Structured logging via Python's `logging` module (replaces bare print calls)
  • Temporary-chat support:
      - Frontend sends `temporary_chat: true` in the JSON body
      - A fresh session is created but chat turns are NEVER saved to the DB
      - Session ID is still returned so the client can keep the conversation
        alive for the current browser tab, but nothing persists server-side
  • Superuser-aware error handling in chat_api:
      - request.user_obj.is_superuser == True  → full traceback in response
      - False                                  → generic safe message
  • All existing endpoints and signatures are preserved
"""

import base64
import logging
import io
import json
import os
import re
import secrets
import time
from urllib.parse import quote_plus, urlencode
import requests
import traceback
import uuid
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from functools import wraps

from django.shortcuts import render, redirect
from django.http import JsonResponse, HttpResponse
from django.contrib.auth.hashers import make_password, check_password
from django.contrib.auth.password_validation import CommonPasswordValidator
from django.conf import settings as django_settings
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from django.db import connections, close_old_connections
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils.crypto import constant_time_compare
from django.utils.crypto import get_random_string
from django_ratelimit.core import is_ratelimited
from .accounts import bind, cookie_user, find_user
from .models import User, Api, Chat, Setting, ChatSession, ExternalProviderKeys, UserMcpServer, UserSkill
from .encryption import encrypt_api_key, decrypt_api_key
from .hero_model import Baymax
from .Nlp import preprocess, resolve_mode
from . import chat_files, company, elevenlabs, make_files, media_router, memory, skill_files, trace
from .connectors import CONNECTORS
from .mcp_servers import PRESETS, McpServer
from .toolbox import Toolbox, split_mentions
from .streaming import plain_dashes, stream_response
from .utils import clean_title, safe_error_response
from . import llm_registry
from .usage_tracker import (
    GUEST_CHAT_LIMIT, get_guest_id, get_guest_ip, guest_remaining, guest_consume,
)

# ---------------------------------------------------------------------------
# Module-level logger
# ---------------------------------------------------------------------------
logger = logging.getLogger("hero_ai.views")

# Modes a non-logged-in guest may use on /api/chat (plain conversation only).
HALO_V22 = 'Halo v2.2'              # our own model, on its own server (llm_registry.own_server)
HALO_NAMES = ('Halo', HALO_V22)
GUEST_ALLOWED_MODES = {'text', 'Voice Chat', 'voice_message', 'zeno_eco', 'zeno_voice'}


def _is_logged_in(request) -> bool:
    return find_user(request)[0] is not None


def _guest_rate(rate):
    """django-ratelimit rate callable: limit guests only, logged-in users unlimited."""
    def _rate(group, request):
        return None if _is_logged_in(request) else rate
    return _rate


def _guest_ip_key(group, request):
    return get_guest_ip(request)


def user_key(group, request):
    """For limit_posts below login_required_json: counts per account."""
    return str(request.user_obj.user_id)


def limit_posts(*rates, key=_guest_ip_key):
    """At most this many POSTs, such as '10/m', for one address (or one `key`). Then the answer is 429."""
    def decorator(f):
        @wraps(f)
        def wrapper(request, *args, **kwargs):
            # A list, not a generator: every rate must count this request
            if any([is_ratelimited(request, group=f.__qualname__, key=key, rate=rate, method='POST', increment=True)
                    for rate in rates]):
                return too_many_tries()
            return f(request, *args, **kwargs)
        return wrapper
    return decorator


def too_many_tries():
    message = "Too many tries. Please wait a while and try again."
    return JsonResponse({"status": "fail", "message": message, "error": message}, status=429)

# Reusable thread pool for async DB writes
_db_executor = ThreadPoolExecutor(max_workers=4)
_memory_executor = ThreadPoolExecutor(max_workers=4)


# =============================================================================
# HELPERS (unchanged unless noted)
# =============================================================================

def db_thread_task(f):
    """
    Decorator to ensure database connections are properly managed in
    manually-created threads (like ThreadPoolExecutor).
    """
    @wraps(f)
    def wrapper(*args, **kwargs):
        close_old_connections()
        try:
            return f(*args, **kwargs)
        finally:
            close_old_connections()
    return wrapper


@db_thread_task
def get_user_api_keys(user):
    cache_key = f"api_keys_{user.user_id}"
    keys = cache.get(cache_key)
    if keys is not None:
        return keys['Gemini'], keys['OpenRouter'], keys['Groq']

    keys = {'Gemini': None, 'OpenRouter': None, 'Groq': None}
    for api in Api.objects.filter(user=user, model_name__in=keys):
        keys[api.model_name] = decrypt_api_key(api.api_key_encrypted)
        
    cache.set(cache_key, keys, timeout=3600 * 24)
    return keys['Gemini'], keys['OpenRouter'], keys['Groq']


@db_thread_task
def get_user_settings(user):
    cache_key = f"settings_{user.user_id}"
    sett = cache.get(cache_key)
    if sett is not None:
        return sett

    try:
        s = Setting.objects.get(user=user)
        sett = {
            'user_instruction':           s.user_instruction,
            'user_about_me':              s.user_about_me,
            'user_name':                  s.user_name,
            'user_role':                  s.user_role,
            'user_interests':             s.user_interests,
            'enable_custom_instructions': getattr(s, 'enable_custom_instructions', True),
            'memory_enabled':             s.memory_enabled,
        }
    except Setting.DoesNotExist:
        sett = {
            'user_instruction':           None,
            'user_about_me':              None,
            'user_name':                  None,
            'user_role':                  None,
            'user_interests':             None,
            'enable_custom_instructions': True,
            'memory_enabled':             True,
        }
    
    cache.set(cache_key, sett, timeout=3600 * 24)
    return sett


get_memories = db_thread_task(memory.load)


@db_thread_task
def get_user_tools(user):
    """(skills by name, the user's connector tokens by connector id, the MCP servers that are on, the ones that are off)"""
    skills = dict(skill_files.built_in())
    if not user:
        return skills, {}, [], []
    for s in UserSkill.objects.filter(user=user):
        skills[s.name] = skill_files.Skill(s.name, s.description, s.instructions, auto=s.auto)
    ids = {c.key_name: c.id for c in CONNECTORS.values() if c.account}
    tokens = {ids[a.model_name]: decrypt_api_key(a.api_key_encrypted)
              for a in Api.objects.filter(user=user, model_name__in=ids)}
    saved = {s.handle: s for s in UserMcpServer.objects.filter(user=user)}
    servers = [(p, saved[p.id].enabled if p.id in saved else p.default_on) for p in PRESETS.values()]
    servers += [(McpServer(s.handle, s.name, s.description, s.url, custom=True, allow_all=s.allow_all, token=s.token or ""), s.enabled)
                for s in saved.values() if s.url and s.handle not in PRESETS]
    return skills, tokens, [s for s, on in servers if on], [s for s, on in servers if not on]


def _history_key(user, session_id) -> str:
    """Cache key of a chat's recent messages. The user is part of it, so nobody can read another user's chat."""
    return f"history_{user.user_id}_{session_id}"


def get_session_history(session_id_str, user, limit=5):
    if not session_id_str:
        return []
    
    cache_key = _history_key(user, session_id_str)
    cached_buffer = cache.get(cache_key)
    
    if cached_buffer is None:
        try:
            session = ChatSession.objects.get(session_id=session_id_str, user=user)
            # Load max base chunk for the buffer (5 turns = 10 messages)
            chats = list(session.messages.order_by('-timestamp')[:5])
            chats.reverse()
            cached_buffer = []
            for chat in chats:
                if not chat.input_text or not chat.output_text:
                    continue
                cached_buffer.append({"role": "user",      "content": chat.input_text.strip()})
                cached_buffer.append({"role": "assistant", "content": chat.output_text.strip()})
            
            cache.set(cache_key, cached_buffer, timeout=3600 * 2)
        except (ChatSession.DoesNotExist, Exception):
            cached_buffer = []

    # Slicing logic: limit is in turns, buffer holds messages (2 per turn)
    if limit:
        return cached_buffer[-(limit*2):] if len(cached_buffer) >= (limit*2) else cached_buffer
    return cached_buffer


def _auto_title(message):
    """Name of a new chat: the start of its first message."""
    return message[:50] + ('...' if len(message) > 50 else '')


def _edited_message_id(value):
    """The id of the saved message being edited, or None for a normal message."""
    try:
        return uuid.UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


@db_thread_task
def _get_or_create_session(user, session_id_str, message):
    """
    Return (session, is_new).
    For temporary chats the caller passes session_id_str=None so a fresh
    session is always created; the title is prefixed with '[Temp]' as a hint.
    """
    if session_id_str:
        try:
            return ChatSession.objects.get(session_id=session_id_str, user=user), False
        except (ChatSession.DoesNotExist, ValidationError):
            pass
    return ChatSession.objects.create(user=user, title=_auto_title(message)), True


# About how big what Heros makes gets, to know before it is made (and paid) that it can be kept
_PICTURE_BYTES, _VIDEO_BYTES, _VIDEO_SECOND, _SPOKEN_LETTER, _SOUND_BYTES = 400_000, 1_500_000, 1_100_000, 4_000, 400_000


@db_thread_task
def _made_space(user, replacing):
    return chat_files.taken_by_others(user, True, replacing)


def _room_for(request, replacing):
    """
    A check that there is room for something of about `size` bytes. When not, the page shows the card to delete files.
    The space is looked up next to the reply: nobody waits for it, and the threads of the tools need no database.
    """
    space = _db_executor.submit(_made_space, request.user_obj, replacing)

    def check(size):
        problem = chat_files.full(space.result(), True, size)
        if problem:
            request.storage_full = problem
            raise media_router.MediaError(
                "Your storage for things that Heros makes is full. Delete some files in the card below, then press Try again.")
    return check


def _made_name(word, mime) -> str:
    """'heros-fox-x7k2pq.jpg'"""
    ending = {"video/mp4": "mp4", "audio/wav": "wav", "audio/mpeg": "mp3", "image/png": "png", "image/webp": "webp",
              "audio/flac": "flac", "audio/ogg": "ogg", "audio/mp4": "m4a", "video/quicktime": "mov"}.get(mime, "jpg")
    return f"heros-{word or 'file'}-{get_random_string(6, 'abcdefghijklmnopqrstuvwxyz0123456789')}.{ending}"


@db_thread_task
def _recordings(*args):
    return chat_files.recordings(*args)


def _maker(room, keys, recordings=list):
    """
    Makes pictures, videos and sounds with the accounts the user connected (`keys`), when there is room to keep them.
    `recordings()` gives the sounds and videos of the chat, for the tools of ElevenLabs that work on one.
    """
    def studio(kind, text, sound, seconds, name, asked):
        if kind in elevenlabs.KINDS:
            media_router.check_connected(kind, keys, "elevenlabs")
        else:
            media_router.check(kind, text, keys, "elevenlabs")
        files = recordings() if kind in elevenlabs.NEEDS_RECORDING else []
        elevenlabs.check(kind, text, name, asked, files)
        if kind not in elevenlabs.WRITTEN:
            room(16_000 * elevenlabs.music_seconds(text, asked) if kind == "music" else _VIDEO_SECOND * seconds if kind == "video"
                 else max([_PICTURE_BYTES, *(len(f["data"]) for f in files[:1])]))
        return elevenlabs.make(kind, text, keys, name, asked, files, sound, seconds)

    def make(kind, text, only="", sound=False, seconds=5, name="", asked=""):
        if kind in elevenlabs.KINDS or only == "elevenlabs" and (name or kind in ("image", "video")):
            return studio(kind, text, sound, seconds, name, asked)
        media_router.check(kind, text, keys, only)
        room({"image": _PICTURE_BYTES, "photo": _PICTURE_BYTES, "footage": media_router.MAX_FOOTAGE, "sound": _SOUND_BYTES, "voice": _SPOKEN_LETTER * len(text),
              "video": _VIDEO_SECOND * min(seconds, media_router.MAX_SECONDS) if sound or seconds > 5 else _VIDEO_BYTES}[kind])
        return media_router.make(kind, text, keys, only, sound, seconds)
    return make


@db_thread_task
def _save_chat_async(user, session, mode, model, message, reply, intent=None, message_id=None, steps=None, files=(), pictures=(), save_files=True):
    """
    Persist a chat turn to the database. Returns its uploaded files for the page (see chat_files.keep).

    When `message_id` is already saved in this chat (the user edited that message),
    the new message and reply replace the old ones.

    This function must NOT be called for temporary-chat turns — the caller
    (chat_api) is responsible for skipping the submit() call when
    `temporary_chat` is True.
    """
    try:
        from django.db import close_old_connections
        close_old_connections()
        
        task_type = intent if (mode == "text" and intent) else mode
        turn = dict(task_type=task_type, model_used=model, input_text=message, output_text=reply,
                    steps=json.dumps(steps, ensure_ascii=False) if steps else None)
        old = Chat.objects.filter(history_id=message_id).first() if message_id else None
        if old and old.session_id == session.session_id:
            # A chat still named after the old text gets the new text as its name; a renamed chat keeps its name
            ChatSession.objects.filter(
                session_id=session.session_id, title=_auto_title(old.input_text)
            ).update(title=_auto_title(message))
            Chat.objects.filter(history_id=message_id).update(**turn)
        else:
            # An id that is taken by another chat is never reused
            old, message_id = None, uuid.uuid4() if old or not message_id else message_id
            Chat.objects.create(history_id=message_id, user=user, session=session, **turn)
        session.updated_at = timezone.now()
        session.save(update_fields=['updated_at'])
        saved = chat_files.keep(user, message_id, files, save_files) if files or old else []
        chat_files.keep_pictures(user, message_id, pictures)
        return saved
    except Exception as e:
        logger.error("[BG SAVE ERROR] %s", e, exc_info=True)
    return []


# =============================================================================
# VALIDATION (unchanged)
# =============================================================================

def _log_in(request, user):
    """Store the user in the session under a new session key (stops session fixation)."""
    request.session.cycle_key()
    request.session.update({
        'user_id':    str(user.user_id),
        'user_email': user.email,
        'user_name':  user.name,
    })
    bind(request.session, user)
    request.session.set_expiry(1209600)


BANNED_MESSAGE = "This account has been suspended. Please contact support."


def is_valid_email(email):
    return bool(re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email))


PASSWORD_MIN, PASSWORD_MAX = 10, 128     # the most stops a huge password from slowing the server down


def validate_password(password, email=""):
    if len(password) < PASSWORD_MIN:           return f"Password must be at least {PASSWORD_MIN} characters"
    if len(password) > PASSWORD_MAX:           return f"Password must be at most {PASSWORD_MAX} characters"
    name = email.split("@")[0].lower() if email else ""
    if len(name) >= 4 and name in password.lower():
        return "Password must not contain your email name"
    if not any(c.isupper() for c in password): return "Password must contain uppercase letter"
    if not any(c.isdigit() for c in password): return "Password must contain a number"
    try:
        CommonPasswordValidator().validate(password)
    except ValidationError:
        return "This password is too common. Choose another one"
    from .password_check import times_breached
    if times_breached(password):
        return "This password has appeared in a data breach, so attackers try it first. Choose another one"
    return None


# =============================================================================
# DECORATORS (unchanged)
# =============================================================================

def login_required_json(f):
    @wraps(f)
    def wrapper(request, *args, **kwargs):
        user, session = find_user(request)
        # Fallback to standard Django authentication if logged in via Admin
        if not user and getattr(request, 'user', None) and request.user.is_authenticated and request.user.email:
            user, session = User.objects.filter(email=request.user.email, is_banned=False).first(), request.session

        if not user:
            return JsonResponse({"status": "fail", "message": "Authentication required"}, status=401)
        request.user_obj, request.session = user, session
        return f(request, *args, **kwargs)
    return wrapper

def optional_login_json(f):
    @wraps(f)
    def wrapper(request, *args, **kwargs):
        request.user_obj, session = find_user(request)
        if session is not None:
            request.session = session
        return f(request, *args, **kwargs)
    return wrapper

from django.shortcuts import redirect

@ensure_csrf_cookie
def platform_view(request):
    """
    Renders the Developer Platform dashboard HTML template with logged in user and setting context.
    """
    user = cookie_user(request)
    if not user:
        return redirect('/?login=platform')     # the home page says why and opens the sign-in dialog
    
    setting, _ = Setting.objects.get_or_create(user=user)
    
    from backend.models import Project
    projects = Project.objects.filter(user=user).order_by('created_at')
    if not projects.exists():
        Project.objects.create(user=user, name="Default Project")
        projects = Project.objects.filter(user=user).order_by('created_at')
        
    return render(request, 'platform.html', {
        'user': user, 
        'setting': setting,
        'projects': projects
    })

def privacy_view(request):
    """
    Renders the terms of service and privacy policy page.
    """
    return render(request, 'terms_and_privacy.html')



def json_only(f):
    @wraps(f)
    def wrapper(request, *args, **kwargs):
        if request.method != "POST":
            return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)
        try:
            data = json.loads(request.body)
        except ValueError:
            return JsonResponse({"status": "fail", "message": "Invalid JSON"}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({"status": "fail", "message": "Invalid JSON"}, status=400)
        # null means "not given", so every .get() default below applies
        request.json_data = {k: v for k, v in data.items() if v is not None}
        return f(request, *args, **kwargs)
    return wrapper


# =============================================================================
# VIEWS
# =============================================================================

def home(request):
    username = None
    email = None
    user = cookie_user(request)
    if user:
        try:
            email = user.email
            settings = Setting.objects.get(user=user)
            if settings.user_name:
                username = settings.user_name
        except Exception:
            pass

    if not username:
        username = request.session.get('user_name')

    return render(request, 'home.html', {
        'username': username, 'email': email,
        'dev_models': llm_registry.developer_mode_models(),  # Developer mode picker
        'guest_chat_limit': GUEST_CHAT_LIMIT,
        'halo_v22': bool(llm_registry.own_server('halo_v22')),  # in the model menu once its server is set
    })


def chat_page(request, chat_id):
    """One chat's own address. The page is the home page; its script opens the chat."""
    return home(request)


def landing(request):
    """Public landing / marketing page."""
    is_authenticated = cookie_user(request) is not None
    return render(request, 'landing.html', {'is_authenticated': is_authenticated})


def hagglab(request):
    """The company behind Heros. The page is made from the company file (see company.py)."""
    return render(request, 'hagglab.html', {'lab': company.page()})


# ── Auth ──────────────────────────────────────────────────────────────────────
@csrf_exempt
@limit_posts('10/m', '30/h')
@json_only
def signup_view(request):
    d = request.json_data
    name     = str(d.get('name', '')).strip()[:150]
    email    = str(d.get('email', '')).strip().lower()
    password = str(d.get('password', ''))

    if not all([name, email, password]):
        return JsonResponse({"status": "fail", "message": "All fields required"}, status=400)
    if not is_valid_email(email):
        return JsonResponse({"status": "fail", "message": "Invalid email format"}, status=400)
    err = validate_password(password, email)
    if err:
        return JsonResponse({"status": "fail", "message": err}, status=400)
    if User.objects.filter(email=email).exists():
        return JsonResponse({"status": "fail", "message": "Email already registered"}, status=409)

    try:
        user = User.objects.create(
            name=name, email=email, password_hash=make_password(password)
        )
        Setting.objects.create(user=user)
        _log_in(request, user)
        from backend.usage_tracker import log_activity
        log_activity(user=user, action="ACCOUNT_CREATED", details=f"User signed up: {user.email}", request=request)
        return JsonResponse({
            "status": "success",
            "message": "Account created",
            "user": {
                "user_id":      str(user.user_id),
                "name":         user.name,
                "email":        user.email,
                "has_api_keys": False,
                "has_groq_key": False,
            },
        })
    except Exception as e:
        return safe_error_response(request, logger, "Signup", e)
@csrf_exempt
@limit_posts('10/m', '60/h')
@json_only
def login_view(request):
    d        = request.json_data
    email    = str(d.get('email', '')).strip().lower()
    password = str(d.get('password', ''))

    if not all([email, password]):
        return JsonResponse({"status": "fail", "message": "Email and password required"}, status=400)
    if not is_valid_email(email):
        return JsonResponse({"status": "fail", "message": "Invalid email format"}, status=400)

    # Wrong passwords also count per account, because guesses can come from many addresses
    failures = dict(group='login_failures', key=lambda group, request: email, rate='20/15m')
    if is_ratelimited(request, increment=False, **failures):
        return too_many_tries()

    try:
        from backend.usage_tracker import log_activity
        user = User.objects.filter(email=email).first()
        if not user:
            make_password(password)         # as slow as a check, so the time does not tell who has an account
        def upgrade(raw):
            # An older hash (PBKDF2) is saved again as Argon2id. Other browsers of this user are logged out once.
            user.password_hash = make_password(raw)
            user.save(update_fields=["password_hash"])
        if not user or not check_password(password, user.password_hash, setter=upgrade):
            is_ratelimited(request, increment=True, **failures)
            if user:
                log_activity(user=user, action="LOGIN_FAILED", details="Wrong password", request=request)
            return JsonResponse({"status": "fail", "message": "Invalid credentials"}, status=401)
        if user.is_banned:
            return JsonResponse({"status": "fail", "message": BANNED_MESSAGE}, status=403)

        _log_in(request, user)
        log_activity(user=user, action="LOGIN_SUCCESS", details=f"User logged in: {user.email}", request=request)
        has_keys = Api.objects.filter(user=user, model_name__in=['Gemini', 'OpenRouter']).exists()
        has_groq = Api.objects.filter(user=user, model_name='Groq').exists()
        return JsonResponse({
            "status": "success",
            "message": "Login successful",
            "user": {
                "user_id":      str(user.user_id),
                "name":         user.name,
                "email":        user.email,
                "has_api_keys": has_keys,
                "has_groq_key": has_groq,
            },
        })
    except Exception as e:
        return safe_error_response(request, logger, "Login", e)
@csrf_exempt
def logout_view(request):
    if request.method != "POST":
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)
    request.session.flush()
    return JsonResponse({"status": "success", "message": "Logged out"})
@csrf_exempt
@optional_login_json
def check_session(request):
    if not getattr(request, 'user_obj', None):
        return JsonResponse({"status": "fail", "logged_in": False, "authenticated": False})
    
    try:
        user = request.user_obj
        has_keys = Api.objects.filter(user=user, model_name__in=['Gemini', 'OpenRouter']).exists()
        has_groq = Api.objects.filter(user=user, model_name='Groq').exists()
        return JsonResponse({
            "status":    "success",
            "logged_in": True,
            "authenticated": True,
            "user": {
                "user_id":      str(user.user_id),
                "name":         user.name,
                "email":        user.email,
                "has_api_keys": has_keys,
                "has_groq_key": has_groq,
            },
        })
    except Exception as e:
        return JsonResponse({"status": "fail", "logged_in": False, "authenticated": False})
# ── Google OAuth ──────────────────────────────────────────────────────────────

def _safe_next(request, url) -> str:
    """Only allow redirects back to this site."""
    if url and url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return url
    return '/'


def google_login(request):
    flow = 'signup' if request.GET.get('flow') == 'signup' else 'signin'
    next_url = _safe_next(request, request.GET.get('next'))
    state = secrets.token_urlsafe(24)
    request.session['oauth_flow'] = flow
    request.session['oauth_next'] = next_url
    request.session['oauth_state'] = state

    logger.info("Initiating Google Login: flow=%s, next=%s", flow, next_url)
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        'client_id':     django_settings.GOOGLE_CLIENT_ID,
        'redirect_uri':  f"{django_settings.SITE_URL}/auth/google/callback",
        'response_type': 'code',
        'scope':         'openid email profile',
        'access_type':   'offline',
        'state':         state,
    }))


def _google_setup(request, user, next_url):
    """The last step of a new Google account: the home page asks for a name and a password."""
    request.session['setup_user_id'] = str(user.user_id)
    # Preserve next_url for the final step
    return redirect('/?' + urlencode({'action': 'google_setup', 'next': next_url}) if next_url != '/' else '/?action=google_setup')


def google_callback(request):
    code = request.GET.get('code')
    if not code:
        return render(request, 'home.html', {'error': 'Google login failed'})
    # The answer must belong to the login this browser started.
    state = request.session.pop('oauth_state', None)
    if not state or not constant_time_compare(state, request.GET.get('state', '')):
        return render(request, 'home.html', {'error': 'Google login expired. Please try again.'})
    try:
        redirect_uri = f"{django_settings.SITE_URL}/auth/google/callback"
        token = requests.post('https://oauth2.googleapis.com/token', data={
            'code':          code,
            'client_id':     django_settings.GOOGLE_CLIENT_ID,
            'client_secret': django_settings.GOOGLE_CLIENT_SECRET,
            'redirect_uri':  redirect_uri,
            'grant_type':    'authorization_code',
        }, timeout=15).json()

        access_token = token.get('access_token')
        if not access_token:
            return render(request, 'home.html', {'error': 'Failed to authenticate'})

        info = requests.get(
            'https://www.googleapis.com/oauth2/v2/userinfo',
            headers={'Authorization': f'Bearer {access_token}'}, timeout=15,
        ).json()
        email     = (info.get('email') or '').strip().lower()
        if not email or info.get('verified_email') is False:
            return render(request, 'home.html', {'error': 'Your Google account has no verified email'})
        name      = info.get('name') or email.split('@')[0]
        google_id = info.get('id')

        flow = request.session.get('oauth_flow', 'signin')
        next_url = request.session.get('oauth_next', '/')

        try:
            user = User.objects.get(email=email)
            # Email exists
            if user.is_banned:
                return render(request, 'home.html', {'error': BANNED_MESSAGE})
            if not user.google_id:
                user.google_id = google_id
                # Signing up with a password does not prove who owns the address, and Google just did. Whoever made
                # this account may be someone else, so their password and sessions end, and the owner chooses a new one.
                had_password, user.password_hash = bool(user.password_hash), ''
                user.save()
                if had_password:
                    return _google_setup(request, user, next_url)
            
            # Whether signin or signup, if user exists, just log them in directly
            _log_in(request, user)
            
            # Clean up session
            if 'oauth_next' in request.session: del request.session['oauth_next']
            
            return redirect(next_url)
        except User.DoesNotExist:
            # Always fall back to account creation if user doesn't exist,
            # so both 'signin' and 'signup' flows lead to a seamless experience.
            user = User.objects.create(
                email=email,
                name=name,
                google_id=google_id,
                password_hash=''  # No password yet
            )
            Setting.objects.create(user=user)

            return _google_setup(request, user, next_url)

    except Exception as e:
        logger.exception("Google OAuth callback error")
        return redirect('/?error=Login+failed')
@csrf_exempt
@json_only
def complete_google_signup(request):
    setup_user_id = request.session.get('setup_user_id')
    if not setup_user_id:
        return JsonResponse({"status": "fail", "message": "Invalid session"}, status=400)
        
    d = request.json_data
    username = str(d.get('username', '')).strip()[:150]
    password = str(d.get('password', ''))
    
    if not username or not password:
        return JsonResponse({"status": "fail", "message": "Username and password required"}, status=400)
    
    err = validate_password(password)
    if err:
        return JsonResponse({"status": "fail", "message": err}, status=400)
        
    try:
        user = User.objects.get(user_id=setup_user_id, is_banned=False)
        user.name = username
        user.password_hash = make_password(password)
        user.save()
        
        # Mark setup as complete and log in
        del request.session['setup_user_id']
        _log_in(request, user)
        
        # Get next URL from session if available
        next_url = request.session.get('oauth_next', '/')
        if 'oauth_next' in request.session: del request.session['oauth_next']
        
        return JsonResponse({
            "status": "success",
            "message": "Account setup complete",
            "redirect_url": next_url,
            "user": {
                "user_id":      str(user.user_id),
                "name":         user.name,
                "email":        user.email,
                "has_api_keys": Api.objects.filter(user=user, model_name__in=['Gemini', 'OpenRouter']).exists(),
                "has_groq_key": Api.objects.filter(user=user, model_name='Groq').exists(),
            },
        })
    except User.DoesNotExist:
        return JsonResponse({"status": "fail", "message": "User not found"}, status=404)
    except Exception as e:
        return safe_error_response(request, logger, "complete_google_signup", e)


# ── API Keys ──────────────────────────────────────────────────────────────────
@csrf_exempt
@login_required_json
@json_only
def save_api_keys(request):
    d          = request.json_data
    # A blank field means "keep the key I saved before". It never deletes one.
    keys = {name: str(d.get(field, '')).strip() for field, name in (
        ('gemini', 'Gemini'), ('openrouter', 'OpenRouter'), ('groq', 'Groq'), ('huggingface', 'HuggingFace'))}
    keys = {name: key for name, key in keys.items() if key}

    if not keys:
        return JsonResponse({"status": "fail", "message": "Please enter at least one API key"}, status=400)
    try:
        # The platform page reads its own table, so both must hold the same keys.
        platform_keys, _ = ExternalProviderKeys.objects.get_or_create(user=request.user_obj)
        for name, key in keys.items():
            encrypted = encrypt_api_key(key)
            Api.objects.update_or_create(
                user=request.user_obj, model_name=name,
                defaults={'api_key_encrypted': encrypted, 'is_mandatory': name in ('Gemini', 'OpenRouter')},
            )
            setattr(platform_keys, f"{name.lower()}_key", encrypted)
        platform_keys.save()

        cache.delete(f"api_keys_{request.user_obj.user_id}")
        
        return JsonResponse({"status": "success", "message": "API keys saved"})
    except Exception as e:
        return safe_error_response(request, logger, "save_api_keys", e)
@login_required_json
def check_api_keys(request):
    keys = {
        n: Api.objects.filter(user=request.user_obj, model_name=n).exists()
        for n in ['Gemini', 'OpenRouter', 'Groq', 'HuggingFace']
    }
    return JsonResponse({
        "status":      "success",
        "has_api_keys": keys['Gemini'] or keys['OpenRouter'],
        "has_groq_key": keys['Groq'],
        "has_hf_key":   keys['HuggingFace'],
        "keys":         {k.lower(): v for k, v in keys.items()},
    })


# ── Chat ──────────────────────────────────────────────────────────────────────
def _trace_title(request):
    d = request.json_data
    if str(d.get('mode', '')).startswith('zeno_'):
        return "ZENO"
    return "DEVELOPER MODE" if d.get('is_developer') else f"HEROS CHAT - {str(d.get('model', 'Baymax'))[:30]}"


def _trace_files(files):
    """'report.pdf' (240 KB), ... for the console"""
    return ", ".join(f"{trace.private(f.get('name'))} ({trace.size(len(str(f.get('dataUrl') or '')) * 3 // 4)})"
                     for f in files if isinstance(f, dict))


@csrf_exempt
@ratelimit(key=_guest_ip_key, rate=_guest_rate('10/m'), block=False)
@optional_login_json
@json_only
@trace.traced(_trace_title)
def chat_api(request):
    """
    Main chat endpoint.

    Additions vs original:
      • Reads `temporary_chat` (bool) from the request body.
        - True  → history is NOT loaded from DB, reply is NOT saved to DB.
        - False → normal behaviour (load history, save reply).
      • Passes `is_superuser` to Baymax so error verbosity matches user role.
      • Uses logger instead of print() for all diagnostic output.
      • Wraps the entire handler body in a structured try/except that returns
        full details to superusers and a safe message to everyone else.
    """
    t0 = time.time()
    d  = request.json_data
    req_id = d.get('req_id')

    if getattr(request, 'limited', False):
        return JsonResponse({
            "status": "success",
            "reply": "You're sending messages too quickly. Please wait a minute and try again.",
            "session_id": d.get('session_id'),
            "is_new_chat": False,
            "temporary": True,
        })

    raw_message    = str(d.get('message', '')).strip()
    sent_files = d.get('files') if isinstance(d.get('files'), list) else []
    trace.received(
        str(d.get('model', 'Baymax'))[:40], d.get('mode', 'text'),
        From=None if getattr(request, 'user_obj', None) else "guest, not logged in",
        Files=f"{len(sent_files)} - {_trace_files(sent_files)}" if sent_files else None,
        Turned_on=", ".join(filter(None, [
            d.get('is_fast') and "fast mode", d.get('temporary_chat') and "temporary chat",
            d.get('edit_message_id') and "edited message"])))
    model          = d.get('model', 'Baymax')
    mode           = str(d.get('mode', 'text'))
    session_id_str = d.get('session_id')
    send_history   = d.get('send_history', [])
    if not isinstance(send_history, list):
        send_history = []
    send_history   = [m for m in send_history if isinstance(m, dict) and 'role' in m and isinstance(m.get('content'), str)]

    # Set when the user edited their last message: this turn then replaces the saved one,
    # and `send_history` (which the page sends without the old message) is the only history used.
    edit_id = _edited_message_id(d.get('edit_message_id'))

    # ── NEW: read temporary-chat flag from the request ────────────────────────
    temporary_chat: bool = bool(d.get('temporary_chat', False))
    is_fast: bool = bool(d.get('is_fast', False))
    
    is_developer = bool(d.get('is_developer', False))
    dev_provider = d.get('dev_provider', '')
    dev_model_name = d.get('dev_model_name', '')

    # ── Determine whether this user has superuser privileges ──────────────────
    # A user is a superuser if their is_superuser flag is set to True.
    is_superuser: bool = getattr(request.user_obj, 'is_superuser', False) if getattr(request, 'user_obj', None) else False
    
    is_guest = not getattr(request, 'user_obj', None)
    if is_guest:
        # Guests: Baymax only, plain chat only, 5 messages, nothing saved.
        temporary_chat = True
        is_fast = False
        if mode == 'voice_search':      # the search button is on by default; guests get plain voice chat
            mode = 'Voice Chat'

        def _guest_reply(text, **extra):
            return JsonResponse({
                "status": "success",
                "reply": text,
                "session_id": session_id_str,
                "is_new_chat": False,
                "temporary": True,
                "login_required": True,
                **extra,
            })

        if is_developer:
            return _guest_reply("**Login Required**\n\nDeveloper mode is only available after you log in.")
        if model in HALO_NAMES:
            return _guest_reply("**Login Required**\n\nHalo is only available after you log in. You can keep chatting with Baymax.")
        if mode not in GUEST_ALLOWED_MODES:
            return _guest_reply(
                "**Login Required**\n\nWeb search, coding, file upload and Fast mode are only available "
                "after you log in and add your API keys. You can keep chatting normally."
            )
        model = 'Baymax'

        if guest_remaining(request, 'baymax', GUEST_CHAT_LIMIT) <= 0:
            return _guest_reply(
                "**Free limit reached**\n\nYou have used all "
                f"{GUEST_CHAT_LIMIT} free messages. Please **log in** and add your API keys "
                "(Gemini, OpenRouter or Groq) in settings to keep chatting.",
                limit_reached=True,
                guest_remaining=0,
            )

    if mode.startswith('zeno_'):
        model = 'Baymax'

    files = d['files'] = [] if is_guest else chat_files.fill(request.user_obj, d.get('files'))
    # A .skill file sent in a chat is added to the user's skills, not read as a document
    skill_notes, skills_added = [], []
    if files:
        files, skill_notes, skills_added = _take_skill_files(request.user_obj, files)
        d['files'] = files
        if not files:
            mode = _WITHOUT_FILES.get(mode, mode)
            raw_message = raw_message or "Add this skill"
    if not raw_message and not files:
        return JsonResponse({"status": "fail", "message": "Message required"}, status=400)
        
    # The page can show the card to delete files. The others (voice chat, Zeno) just do not keep what has no room
    save_files = d.get('save_files')
    if save_files is True and files and not (temporary_chat or is_developer):
        no_room = chat_files.uploads_full(request.user_obj, files, edit_id)
        if no_room:
            return JsonResponse({"status": "fail", "message": "There is not enough room in your upload storage, so this message was not sent.",
                                 "storage_full": no_room}, status=409)

    if not raw_message and files:
        raw_message = "Read and wait for user Query about the file"

    # Note: Usage limits and tracking are strictly reserved for Heros API Key requests (/api/v1/chat/completions),
    # not for web interface/playground requests (/api/chat).



    custom_temp = d.get('temperature')
    custom_tokens = d.get('max_tokens')

    try:
        # ── Developer Bypass ──────────────────────────────────────────────────
        if is_developer:
            from .hero_model import Developer
            dev_client = Developer(request.user_obj, dev_provider, dev_model_name, temperature=custom_temp, max_tokens=custom_tokens)
            
            clean_history = []
            if isinstance(send_history, list):
                for msg in send_history:
                    if isinstance(msg, dict) and "role" in msg and "content" in msg:
                        clean_history.append({"role": msg["role"], "content": msg["content"]})
            
            # Limit history to match Baymax's standard text behavior (10 messages = 5 turns)
            clean_history = clean_history[-10:]
            
            custom_sys = str(d.get('system_prompt', '')).strip()
            if custom_sys:
                system_prompt = custom_sys
            else:
                system_prompt = dev_client.build_system_prompt(mode)
            messages_payload = [{"role": "system", "content": system_prompt}] + clean_history
            messages_payload.append({"role": "user", "content": raw_message})
            
            t0 = time.time()
            result = dev_client.generate(messages_payload)
            time_taken = round(time.time() - t0, 2)
            
            reply = result.get('reply') or ""
            status_code = result.get('status_code', 500)
            error_msg = result.get('error')
            
            is_new_session = False
            if not temporary_chat and reply and not error_msg:
                chat_session, is_new_session = _get_or_create_session(request.user_obj, session_id_str, raw_message)
                
                active_buffer = cache.get(_history_key(request.user_obj, chat_session.session_id))
                if active_buffer is None:
                    active_buffer = list(send_history)
                
                active_buffer.append({"role": "user", "content": raw_message.strip()})
                active_buffer.append({"role": "assistant", "content": reply.strip()})
                active_buffer = active_buffer[-10:]
                cache.set(_history_key(request.user_obj, chat_session.session_id), active_buffer, timeout=3600 * 2)
                
                _save_chat_async(request.user_obj, chat_session, 'developer', dev_model_name, raw_message, reply)
                

            return JsonResponse({
                "status": "success",
                "reply": reply,
                "status_code": status_code,
                "error": error_msg,
                "dev_model": dev_model_name,
                "time_taken": time_taken,
                "session_id": str(chat_session.session_id) if not temporary_chat and 'chat_session' in locals() else session_id_str,
                "is_new_chat": is_new_session,
                "temporary": temporary_chat,
            })

        # ── NLP pre-processing ────────────────────────────────────────────────
        if mode in ['coding', 'websearch', 'Voice Chat', 'voice_message', 'zeno_shadow', 'search_code', 'search_file', 'code_file', 'search_code_file', 'voice_search', 'voice_search_file', 'voice_code', 'voice_code_file', 'voice_search_code', 'voice_search_code_file']:
            nlp_result = {"clean_text": raw_message, "intent": "direct", "metadata": {}}
        else:
            nlp_result = preprocess(raw_message, source=mode)
            
        message    = nlp_result["clean_text"] or raw_message
        mode       = resolve_mode(nlp_result, mode)
        nlp_intent = nlp_result["intent"]
        if is_guest and mode not in GUEST_ALLOWED_MODES:
            # NLP may route to search/coding/etc. — guests stay on plain chat.
            mode = 'text'
        if mode == 'file_handle' and not files:
            # "Summarize this text: ..." names a document but nothing is attached
            mode = 'text'
        if mode in ('zeno_eco', 'zeno_plus') and files:
            # A file attached in Zeno is read like one attached in Heros
            mode = 'file_handle'

        if nlp_intent == "play_song" and not re.search(r'(?<!\S)[/@][a-z]', message, re.IGNORECASE):
            try:
                from ytmusicapi import YTMusic
                
                # Extract the query
                query = re.sub(r'^(?:hey\s+zuno\s+|zuno\s+)?(?:play|listen\s+to|search\s+artist)\s+', '', raw_message, flags=re.IGNORECASE).strip()
                if not query:
                    query = raw_message

                ytmusic = YTMusic()
                results = ytmusic.search(query, filter="songs")
                
                if results and len(results) > 0:
                    video_id = results[0].get("videoId")
                    if video_id:
                        return JsonResponse({
                            "status": "play_extension",
                            "url": f"https://www.youtube.com/watch?v={video_id}",
                            "intent": "play_song",
                            "message": f"Playing '{results[0].get('title', query)}' on YouTube."
                        })
                
                return JsonResponse({
                    "status": "play_extension",
                    "url": f"https://www.youtube.com/results?search_query={quote_plus(query + ' official audio')}",
                    "intent": "play_song",
                    "message": f"Playing '{query}' on YouTube."
                })
            except Exception as e:
                logger.error(f"Music intent failure in chat_api: {e}")
                # If ytmusicapi fails, fallback to standard LLM response
                pass

        # ── Parallel DB lookups ───────────────────────────────────────────────
        if getattr(request, 'user_obj', None):
            with ThreadPoolExecutor(max_workers=5) as pool:
                f_keys = pool.submit(get_user_api_keys,      request.user_obj)
                f_sett = pool.submit(get_user_settings,      request.user_obj)
                f_tool = pool.submit(get_user_tools,         request.user_obj)
                # Temporary chats neither use nor change the memory
                f_memo = None if temporary_chat else pool.submit(get_memories, request.user_obj)
                # Temporary chats leave nothing in the database, not even a title.
                f_sess = None if temporary_chat else pool.submit(
                    _get_or_create_session, request.user_obj, session_id_str, message)

                gemini_key, openrouter_key, groq_key = f_keys.result()
                user_settings                        = f_sett.result()
                skills, connector_tokens, mcp_servers, mcp_off = f_tool.result()
                chat_session, is_new_session         = f_sess.result() if f_sess else (None, False)
                memories                             = f_memo.result() if f_memo else []
        else:
            gemini_key, openrouter_key, groq_key = None, None, None
            user_settings = {}
            chat_session, is_new_session, memories = None, True, []
            skills, connector_tokens, mcp_servers, mcp_off = get_user_tools(None)

        # "/skill" and "@connector" work anywhere. `message` stays as typed: it is what gets saved.
        skill_names, request_text = skill_files.split_commands(message, skills)
        skills_left_out = skill_files.left_out(message, skills)
        skill, *more_skills = [skills[name] for name in skill_names] or [None]
        tool_names = set() if is_guest else {*CONNECTORS, *(s.id for s in (*mcp_servers, *mcp_off))}
        picked, user_text = split_mentions(request_text, tool_names)
        if skill:
            ai_text = skill_files.apply(skill, user_text)
            # A skill decides itself how long the answer is, so "/study-plan python" is not a "short message"
            nlp_result = {**nlp_result, "metadata": {**nlp_result["metadata"], "is_short": False}}
        else:
            # No skill, or an unknown /word, which is normal text
            ai_text = user_text or message
        if skill_notes:
            ai_text += ("\n\n(Note from Heros, not written by the user: " + " ".join(skill_notes)
                        + " Tell the user this in one or two sentences. Do not say the file is not supported.)")

        use_memory = not temporary_chat and user_settings.get('memory_enabled', True)
        memory_prompt = ""
        if not temporary_chat:
            memory_prompt = memory.prompt(
                memory.pick(request.user_obj, memories, user_text, gemini_key) if use_memory else None)
        # Only for a question about Heros or HaggLab: what the company file says
        company_facts = company.prompt(user_text or message, send_history, gemini_key)
        memory_prompt = "\n\n".join(filter(None, [memory_prompt, company_facts]))
        saved_settings = user_settings
        if not user_settings.get('enable_custom_instructions', True):
            user_settings = {**user_settings, 'user_instruction': None, 'user_about_me': None}
        custom_sys = str(d.get('system_prompt', '')).strip()
        if custom_sys:
            user_settings = {**user_settings, 'user_instruction': custom_sys}
        # From the Personalization page: what they do, and their interests
        about_user = "\n".join(filter(None, [
            user_settings.get('user_about_me'),
            user_settings.get('user_role') and f"What they do: {user_settings['user_role']}",
            user_settings.get('user_interests') and f"Interests and goals: {user_settings['user_interests']}"]))

        if mode == 'zeno_plus' and not groq_key:
            return JsonResponse({
                "status": "success",
                "reply": "**Groq API Key Required**\n\nPlease configure your Groq API Key in account settings to use Zeno Plus.",
                "session_id": session_id_str,
                "is_new_chat": False,
                "temporary": True
            })

        # ── Session history ───────────────────────────────────────────────────
        history_limit = None      # messages; None = all that the page sent (temporary chats)
        if temporary_chat:
            # Temporary chats have no persisted history — use whatever the
            # frontend sent in this request (in-memory context only).
            chat_history = send_history
        else:
            # Determine base history turn limit (1 turn = 2 messages: User + AI)
            # Base limits doubled (x2): Text = 6 turns (12 msgs), Coding/Voice = 4 turns (8 msgs)
            history_limits = {
                'text':                   6,
                'coding':                 4,
                'Voice Chat':             4,
                'voice_message':          4,
                'file_handle':            2,
                'websearch':              4,
                'zeno_eco':               4,
                'zeno_plus':              8,
                'zeno_voice':             4,
                'zeno_shadow':            0,
                'voice_search':           4,
                'voice_search_file':      2,
                'voice_code':             4,
                'voice_code_file':        2,
                'voice_search_code':      4,
                'voice_search_code_file': 2,
            }
            base_turn_limit = history_limits.get(mode, 4)

            # Check for remember_history setting or file reference NLP detection
            remember_hist = d.get('remember_history', False)
            if not remember_hist and request.user_obj:
                try:
                    user_setting = Setting.objects.get(user=request.user_obj)
                    remember_hist = user_setting.remember_history
                except Exception:
                    pass

            file_keywords = r'\b(file|document|pdf|attachment|uploaded|textfile|image|csv|codefile|datafile|file_handle|attached)\b'
            has_file_ref = bool(re.search(file_keywords, raw_message, re.IGNORECASE))
            if not has_file_ref and send_history:
                for msg in send_history:
                    c = str(msg.get('content', ''))
                    m = str(msg.get('mode', ''))
                    if msg.get('files') or 'file' in m.lower() or re.search(file_keywords, c, re.IGNORECASE):
                        has_file_ref = True
                        break

            if remember_hist or has_file_ref:
                # x3 history length multiplier if remember_history enabled or referencing a file
                turn_limit = int(base_turn_limit * 3)
            else:
                # Default x2 base turn limit
                turn_limit = base_turn_limit
            history_limit = turn_limit * 2

            if send_history or edit_id:
                max_msgs = turn_limit * 2
                chat_history = send_history[-max_msgs:] if len(send_history) > max_msgs else send_history
            else:
                chat_history = get_session_history(session_id_str, request.user_obj, turn_limit)

        plain_history = [{'role': m['role'], 'content': m['content']} for m in chat_history]
        if not is_guest:
            chat_history = chat_files.in_history(
                request.user_obj, chat_history, lambda data: media_router.see(data, "", [gemini_key] if gemini_key else (), connector_tokens))

        db_lookup_time = time.time() - t0
        asked_mode = d.get('mode', 'text')
        trace.step(
            "PREPROCESSING",
            Task_changed=f"{asked_mode} -> {mode}" + (" (a file is attached)" if mode == 'file_handle' else f" (the words look like: {nlp_intent})")
                         if mode != asked_mode else None,
            Typed_by_user=" ".join([f"/{s.name}" for s in filter(None, [skill, *more_skills])] + [f"@{name}" for name in picked]),
            Not_used=re.sub(r"^.*: |[.*]+$", "", skills_left_out) + f" (only {skill_files.MAX_TYPED} skills per message)"
                     if skills_left_out else None,
            Fast_mode="not used with files" if is_fast and 'file' in mode else "not used with web search"
                      if is_fast and mode == 'websearch' else None,
            Skill_files=f"{len(skills_added)} added" if skills_added else None,
            Chat_history=f"{len(chat_history)} earlier messages go with it",
            Time=f"{db_lookup_time:.2f}s")

        try:
            if model in HALO_NAMES:
                from .usage_tracker import get_halo_usage, increment_halo_usage, HALO_MAX_LIMIT
                
                has_hf_key = False
                hf_key = None
                if request.user_obj:
                    try:
                        api_obj = Api.objects.get(user=request.user_obj, model_name='HuggingFace')
                        hf_key = decrypt_api_key(api_obj.api_key_encrypted)
                        has_hf_key = True
                    except Api.DoesNotExist:
                        pass
                
                own_server = llm_registry.own_server('halo_v22') if model == HALO_V22 else None
                if model == HALO_V22 and not own_server:
                    return JsonResponse({
                        "status": "success",
                        "reply": "**Halo v2.2 is not available yet**\n\nIts server has not been connected. Please use Halo 3.6 or Baymax for now.",
                        "session_id": session_id_str,
                        "is_new_chat": False,
                        "temporary": True
                    })
                # The Hugging Face rules below protect shared credits, which v2.2 does not use.
                free_halo = not has_hf_key and not own_server

                # Guests are rejected before reaching here, so a user always exists.
                user_key = f"user_{request.user_obj.user_id}"

                # Block coding and file handling tasks for Halo if user has no Hugging Face API key
                coding_and_file_modes = {
                    'coding', 'file_handle', 'search_code', 'search_file', 
                    'code_file', 'search_code_file', 'voice_file', 'voice_search_file', 'voice_code',
                    'voice_code_file', 'voice_search_code', 'voice_search_code_file'
                }
                if mode in coding_and_file_modes and free_halo:
                    return JsonResponse({
                        "status": "success",
                        "reply": "**Access Restricted**\n\nTo use coding or file handling features in Halo, please log in and add your Hugging Face API key in settings.",
                        "session_id": session_id_str,
                        "is_new_chat": False,
                        "temporary": True
                    })
                
                if free_halo:
                    current_usage = get_halo_usage(user_key)
                    if current_usage >= HALO_MAX_LIMIT:
                        return JsonResponse({
                            "status": "success",
                            "reply": "**Limit Reached**\n\nYou have reached the maximum message limit for Halo. To continue using Halo, please log in and add your Hugging Face API key in settings. You can also log in and configure a Gemini API key to get access to Baymax, our flagship AI assistant.",
                            "session_id": session_id_str,
                            "is_new_chat": False,
                            "temporary": True
                        })

                # Hugging Face's free credits run out every month. Halo then answers through the user's
                # own keys, or (on the free messages only, which are capped above) the server's Gemini key.
                backup_keys = [('groq', groq_key), ('gemini', gemini_key), ('openrouter', openrouter_key)]
                if free_halo:
                    backup_keys += [('gemini', os.getenv(n, '').strip("'\" ")) for n in ('Gemini_K1', 'Gemini_K2')]

                from .halo import Halo
                baymax = Halo(
                    chat_history=chat_history,
                    temporary=temporary_chat,
                    is_superuser=is_superuser,
                    is_fast=is_fast,
                    db_lookup_time=db_lookup_time,
                    hf_key=hf_key,
                    backup_keys=backup_keys,
                    own_server=own_server,
                )
                baymax.user_context = memory.heros_name("\n\n".join(filter(None, [
                    user_settings.get('user_name') and f"User Name: {user_settings['user_name']} (use it rarely)",
                    about_user and f"About the User (only use this when it helps):\n{about_user}",
                    user_settings.get('user_instruction') and f"User Instructions:\n{user_settings['user_instruction']}",
                    memory_prompt])))
            else:
                has_user_keys = bool(gemini_key or openrouter_key or groq_key)
                # Guests were already quota-checked at the top (counted on success below).
                if not has_user_keys and not is_guest:
                    from .usage_tracker import get_baymax_usage, increment_baymax_usage, BAYMAX_MAX_LIMIT
                    user_key = f"user_{request.user_obj.user_id}"

                    current_usage = get_baymax_usage(user_key)
                    if current_usage >= BAYMAX_MAX_LIMIT:
                        if mode.startswith('zeno_'):
                            limit_msg = "**Limit Reached**\n\nYou have reached the maximum message limit for Zeno. To continue, please log in and configure your own API keys (Gemini and Groq) in account."
                        else:
                            limit_msg = "**Limit Reached**\n\nYou have reached the maximum message limit for Baymax. To continue, please log in and configure your own API keys (Gemini, OpenRouter, or Groq) in settings."
                        return JsonResponse({
                            "status": "success",
                            "reply": limit_msg,
                            "session_id": session_id_str,
                            "is_new_chat": False,
                            "temporary": True
                        })
                    increment_baymax_usage(user_key)

                baymax = Baymax(
                    gemini_key=gemini_key,
                    openrouter_key=openrouter_key,
                    groq_key=groq_key,
                    user_instruction=user_settings.get('user_instruction'),
                    user_about_me=about_user,
                    user_name=user_settings.get('user_name'),
                    chat_history=chat_history,
                    nlp_result=nlp_result,
                    # Pass new flags so Baymax behaves correctly
                    temporary=temporary_chat,
                    is_superuser=is_superuser,
                    is_fast=is_fast,
                    db_lookup_time=db_lookup_time,
                    custom_temperature=custom_temp,
                    custom_max_tokens=custom_tokens,
                    allow_search=not is_guest,
                    history_limit=history_limit,
                )
                baymax.user_memory = memory_prompt
        except ImportError as e:
            missing = str(e).replace("No module named ", "").strip("'")
            return JsonResponse({
                "status": "success",
                "reply": f"Missing library: **{missing}** is not installed on the server.\n\nTo fix this, run:\n```\npip install {missing}\n```",
                "session_id": session_id_str,
                "is_new_chat": False,
                "temporary": True
            })
        except Exception as e:
            logger.exception("Could not set up the %s model", model)
            return JsonResponse({
                "status": "success",
                "reply": f"Server Configuration Error: {e}" if is_superuser else "Something went wrong. Please try again later.",
                "session_id": session_id_str,
                "is_new_chat": False,
                "temporary": True
            })

        # ── Memory: decided next to the reply, so nobody waits for it ─────────
        learning = None
        if use_memory and memory.worth_a_look(user_text, memories):
            learning = _memory_executor.submit(trace.carry(memory.learn, "what to remember (runs next to the reply)"), baymax.quick_ask, user_text, memories, saved_settings, plain_history)

        # ── Handler dispatch ──────────────────────────────────────────────────
        handler_ok = False
        try:
            baymax.stream = getattr(request, 'reply_stream', None)
            # Voice wants a short, quick answer and cannot show files. Zeno's text modes can (its popup shows file cards)
            quick = mode in ('Voice Chat', 'voice_message', 'zeno_voice', 'zeno_shadow') or mode.startswith('voice_')
            room = (lambda size: None) if temporary_chat or quick else _room_for(request, edit_id)     # these keep nothing
            has_card = not (quick or mode.startswith('zeno_'))
            baymax.tools = Toolbox(
                connectors=not is_guest, tokens=connector_tokens, servers=mcp_servers, off=mcp_off, skills={} if quick else skills,
                skill=skill, forced=picked, user_text=user_text, can_search=not is_guest,
                make=_maker(room, connector_tokens, lambda: _db_executor.submit(
                    _recordings, request.user_obj, chat_session, files, send_history).result()) if has_card and not is_guest else None, card=has_card,
                ask=getattr(baymax, 'quick_ask', None), on_step=baymax.stream.step if baymax.stream else None,
                **({'rounds': 1} if quick else {}))
            baymax.tools.history = list(plain_history)
            if use_memory:
                baymax.tools.known = memory.about(memories, user_text)
                baymax.tools.user_name = user_settings.get('user_name') or ''
            for extra in more_skills:
                baymax.tools.add_skill(extra)
                ai_text = skill_files.apply(baymax.tools.skill, user_text)
            if baymax.tools.add_file_skill():
                ai_text = skill_files.apply(baymax.tools.skill, user_text)
            from backend.multiple_task import MultipleTask
            mt = MultipleTask(baymax)
            handlers = {
                'coding':        lambda: baymax.handle_coding(ai_text),
                'websearch':     lambda: baymax.handle_websearch(ai_text),
                'Voice Chat':    lambda: baymax.handle_voice_chat(ai_text),
                'voice_message': lambda: baymax.handle_voice_message(ai_text),
                'file_handle':   lambda: mt.handle_file(ai_text, d.get('files', [])),
                'live_display':  lambda: baymax.handle_live_display(ai_text),
                'zeno_eco':      lambda: baymax.handle_zeno_eco(ai_text),
                'zeno_plus':     lambda: baymax.handle_zeno_plus(ai_text),
                'zeno_voice':    lambda: baymax.handle_zeno_voice(ai_text),
                'zeno_shadow':   lambda: baymax.handle_zeno_shadow(ai_text),
                'search_code':   lambda: mt.handle_search_code(ai_text),
                'search_file':   lambda: mt.handle_search_file(ai_text, d.get('files', [])),
                'code_file':     lambda: mt.handle_code_file(ai_text, d.get('files', [])),
                'search_code_file': lambda: mt.handle_search_code_file(ai_text, d.get('files', [])),
                'voice_file':    lambda: (mt.handle_voice_search_file if picked else mt.handle_voice_file)(
                    ai_text, d.get('files', [])),
                'voice_search':  lambda: mt.handle_voice_search(ai_text),
                'voice_search_file': lambda: mt.handle_voice_search_file(ai_text, d.get('files', [])),
                'voice_code':    lambda: baymax.handle_coding(ai_text),
                'voice_code_file': lambda: mt.handle_code_file(ai_text, d.get('files', [])),
                'voice_search_code': lambda: mt.handle_search_code(ai_text),
                'voice_search_code_file': lambda: mt.handle_search_code_file(ai_text, d.get('files', [])),
                'infinsight':    lambda: __import__('infinsight.Llm', fromlist=['']).generate_analyst_response(ai_text, [], gemini_key, chat_history)[0],
            }
            reply = baymax.tools.ask_back(bool(files)) or handlers.get(mode, lambda: baymax.handle_text(ai_text))()
            handler_ok = bool(reply) and not getattr(baymax, 'failed', False)
            if model in HALO_NAMES and handler_ok and free_halo and not baymax.tools.connect:
                increment_halo_usage(user_key)      # a failed answer does not use up a free message
        except ImportError as e:
            logger.error("Handler [mode=%s] needs a library that is not installed: %s", mode, e)
            reply = "This feature is not available right now. Please try again later."
        except Exception as e:
            # Per-handler errors: full detail for superusers, safe message otherwise
            tb = traceback.format_exc()
            logger.error("Handler error [mode=%s]: %s\n%s", mode, e, tb)
            if is_superuser:
                # The traceback stays in the log: this reply is saved in the chat
                reply = f"**[Superuser]** Handler `{mode}` failed ({type(e).__name__}). Details are in the server log."
            else:
                reply = "Something went wrong. Please try again later."

        if not reply:
            reply = "Something went wrong. Please try again later."
            
        # Strip LLM-generated citation artifacts (e.g. 【DuckDuckGo†Result 3】)
        reply = plain_dashes(re.sub(r'【.*?】', '', reply))
        reply = make_files.tidy(reply)
        if handler_ok:
            made = baymax.tools.skill and make_files.skill_makes(baymax.tools.skill.instructions)
            reply = "\n\n".join([make_files.rescue(reply, made or baymax.tools.file), *baymax.tools.papers])
            if skills_left_out and not quick:       # a voice reply is read aloud
                reply += f"\n\n{skills_left_out}"
            
        trace.total(ok=handler_ok)
        # ── Update Active Memory Buffer ───────────────────────────────────────
        is_aborted = False
        if req_id and cache.get(f"abort_{req_id}"):
            is_aborted = True

        # A failed or stopped answer to an edited message must not wipe the good one already saved
        save_turn = not temporary_chat and not is_aborted and (handler_ok or not edit_id)
        message_id = edit_id or uuid.uuid4()
        saved_files = []
        pictures = []
        for p in baymax.tools.pictures:
            kind = media_router.media_type(p["data"])
            pictures.append({**p, "id": uuid.uuid4(), "type": kind,
                             "name": _made_name(p.get("word") or p.get("kind"), kind)})

        trace.total(Chat_saved="yes" if save_turn else "no, " + (
            "temporary chat" if temporary_chat else "stopped by the user" if is_aborted else "the edited message keeps its old reply"))
        if save_turn and learning:
            try:
                decision = learning.result(timeout=8)
                saved = memory.save(request.user_obj, user_text, decision)
                if not saved and decision.get('failed') and memory.is_command(user_text):
                    saved = ["Not done: the free AIs are busy. Try again, or change it in Settings > Memory."]
                baymax.tools.remember(saved)
            except FutureTimeout:       # all free AIs are busy: the reply is done, so this is saved later, without a step
                learning.add_done_callback(lambda done: _save_memory_later(request.user_obj, user_text, done))
                if memory.is_command(user_text):
                    baymax.tools.remember(["Not done: the free AIs are slow now. Look in Settings > Memory in a minute."])
            except Exception as e:
                logger.error("Memory was not saved: %s", e, exc_info=True)

        if save_turn:
            active_buffer = None if edit_id else cache.get(_history_key(request.user_obj, chat_session.session_id))
            if active_buffer is None:
                active_buffer = plain_history
            
            active_buffer.append({"role": "user", "content": message.strip()})
            active_buffer.append({"role": "assistant", "content": reply.strip()})
            
            # Enforce max buffer size to 5 turns (10 messages)
            active_buffer = active_buffer[-10:]
            cache.set(_history_key(request.user_obj, chat_session.session_id), active_buffer, timeout=3600 * 2)

        # ── Persist (skipped for temporary chats) ─────────────────────────────
        if save_turn:
            saving = _db_executor.submit(
                _save_chat_async,
                request.user_obj, chat_session, mode, model, message, reply, nlp_intent, message_id, baymax.tools.steps,
                files, pictures, save_files is not False,
            )
            if edit_id or files:
                # The page needs the ids of the files, or reloads the chat list, where the name may have changed
                saved_files = saving.result()

        response_data = {
            "status":      "success",
            "reply":       reply,
            **({"skills_added": skills_added} if skills_added else {}),
            "session_id":  str(chat_session.session_id) if chat_session else session_id_str,
            "is_new_chat": is_new_session,
            # Let the frontend know whether this was a temporary session so it
            # can avoid storing the session_id in its own history list.
            "temporary":   temporary_chat,
            # Lets the page edit this message later
            "message_id":  str(message_id) if save_turn else None,
        }
        if getattr(request, 'storage_full', None):
            response_data["storage_full"] = request.storage_full
        elif baymax.tools.connect:
            response_data["connect"] = baymax.tools.connect
        if saved_files:
            response_data["files"] = saved_files
        if pictures:
            response_data["pictures"] = [{
                "id": str(p["id"]) if save_turn else None, "name": p["name"], "type": p["type"], "available": save_turn,
                "dataUrl": f"data:{p['type']};base64," + base64.b64encode(p["data"]).decode()} for p in pictures]
        
        if baymax.tools.evidence:
            response_data["web_evidence"] = baymax.tools.evidence
        if baymax.tools.steps:
            response_data["steps"] = baymax.tools.steps

        # Guests: only successful replies use up a free message.
        if is_guest:
            if handler_ok and not is_aborted:
                guest_consume(request, 'baymax')
            response_data["guest_remaining"] = guest_remaining(request, 'baymax', GUEST_CHAT_LIMIT)

        return JsonResponse(response_data)

    except Exception as e:
        return safe_error_response(request, logger, "chat_api", e)

@db_thread_task
def _save_memory_later(user, text, decision):
    try:
        memory.save(user, text, decision.result())
    except Exception as e:
        logger.error("Memory was not saved: %s", e, exc_info=True)


@csrf_exempt
@optional_login_json
@json_only
def chat_stream_api(request):
    """Same as chat_api, but the page sees the reply while it is being written."""
    if not request.user_obj:
        get_guest_id(request)       # a new guest's id must be in the session before the response starts
    req_id = request.json_data.get('req_id')
    return stream_response(request, chat_api, lambda: bool(req_id and cache.get(f"abort_{req_id}")))


# Modes the page picks when a message has files, and the same mode without them
_WITHOUT_FILES = {'file_handle': 'text', 'search_file': 'websearch', 'code_file': 'coding',
                  'search_code_file': 'search_code', 'voice_file': 'voice_message', 'voice_search_file': 'voice_search',
                  'voice_code_file': 'voice_code', 'voice_search_code_file': 'voice_search_code'}


def _take_skill_files(user, files):
    """Adds the skill files among `files` to the user's skills. Returns the other files, notes for the AI and the names added."""
    import base64
    rest, notes, added = [], [], []
    for f in files:
        name = str(f.get('name') or '')
        if not skill_files.is_skill_file(name):
            rest.append(f)
            continue
        try:
            data = base64.b64decode(str(f.get('dataUrl') or '').split(',', 1)[-1])
            skill = skill_files.save_upload(user, name, data)
        except (skill_files.SkillError, ValueError) as e:
            notes.append(f"The skill file {name} could not be added: {e}")
            continue
        added.append(skill.name)
        skipped = f" Parts it cannot use were left out: {', '.join(skill.skipped[:3])}." if skill.skipped else ""
        notes.append(f"The skill file {name} was added to the user's skills as /{skill.name} ({skill.description[:150]})."
                     f" Heros uses it by itself when it fits, or they can type /{skill.name}; it is in Settings > Skills.{skipped}")
    return rest, notes, added


@csrf_exempt
def abort_chat_api(request):
    if request.method == "POST":
        import json
        try:
            data = json.loads(request.body)
            req_id = data.get("req_id")
            if req_id:
                cache.set(f"abort_{req_id}", True, timeout=60)
            return JsonResponse({"status": "success"})
        except Exception:
            return JsonResponse({"status": "error"})
    return JsonResponse({"status": "error"})


# ── Profile & Settings (unchanged) ────────────────────────────────────────────
@login_required_json
def get_user_profile(request):
    try:
        s = Setting.objects.get(user=request.user_obj)
        settings_data = {
            "user_instruction":           s.user_instruction,
            "user_about_me":              s.user_about_me,
            "user_name":                  s.user_name,
            "user_role":                  getattr(s, 'user_role', ''),
            "user_interests":             getattr(s, 'user_interests', ''),
            "enable_custom_instructions": getattr(s, 'enable_custom_instructions', True),
            "memory_enabled":             s.memory_enabled,
        }
    except Setting.DoesNotExist:
        settings_data = {
            "user_instruction":           None,
            "user_about_me":              None,
            "user_name":                  None,
            "user_role":                  '',
            "user_interests":             '',
            "enable_custom_instructions": True,
            "memory_enabled":             True,
        }

    return JsonResponse({
        "status": "success",
        "user": {
            "user_id":    str(request.user_obj.user_id),
            "name":       request.user_obj.name,
            "email":      request.user_obj.email,
            "created_at": request.user_obj.created_at.isoformat(),
            "chat_count": Chat.objects.filter(user=request.user_obj).count(),
        },
        "settings": settings_data,
    })
@csrf_exempt
@login_required_json
@json_only
def save_user_settings(request):
    d = request.json_data
    try:
        # Update User model name if provided
        new_name = d.get('name') or d.get('user_name')
        if new_name and new_name.strip():
            request.user_obj.name = new_name.strip()
            request.user_obj.save()

        s, _ = Setting.objects.get_or_create(user=request.user_obj)
        if 'user_instruction' in d: s.user_instruction = d.get('user_instruction', '').strip() or None
        if 'user_about_me' in d: s.user_about_me = d.get('user_about_me', '').strip() or None
        if 'user_name' in d or 'name' in d: s.user_name = (d.get('user_name') or d.get('name') or '').strip() or None
        if 'user_role' in d: s.user_role = d.get('user_role', '').strip()[:150] or None
        if 'company_name' in d: s.company_name = d.get('company_name', '').strip() or None
        if 'user_interests' in d: s.user_interests = d.get('user_interests', '').strip() or None
        if 'enable_custom_instructions' in d: s.enable_custom_instructions = d.get('enable_custom_instructions', True)
        if 'memory_enabled' in d: s.memory_enabled = d.get('memory_enabled') is True
        if 'notify_daily_usage' in d: s.notify_daily_usage = bool(d.get('notify_daily_usage'))
        if 'notify_quota_alerts' in d: s.notify_quota_alerts = bool(d.get('notify_quota_alerts'))
        if 'notify_product_updates' in d: s.notify_product_updates = bool(d.get('notify_product_updates'))
        s.save()
        
        cache.delete(f"settings_{request.user_obj.user_id}")
        
        return JsonResponse({"status": "success", "message": "Settings saved successfully", "user_name": request.user_obj.name})
    except Exception as e:
        return safe_error_response(request, logger, "save_user_settings", e)


# ── Chat History ──────────────────────────────────────────────────────────────
from django.db.models import OuterRef, Subquery

@login_required_json
def get_chat_history(request):
    try:
        first_task_type = Chat.objects.filter(
            session=OuterRef('pk')
        ).order_by('timestamp').values('task_type')[:1]
        
        first_model = Chat.objects.filter(
            session=OuterRef('pk')
        ).order_by('timestamp').values('model_used')[:1]

        sessions = ChatSession.objects.filter(user=request.user_obj).annotate(
            first_task_type=Subquery(first_task_type),
            first_model=Subquery(first_model)
        ).order_by('-updated_at')
        
        chat_list = []
        for sess in sessions:
            if not sess.first_task_type:
                continue
            chat_list.append({
                'chat_id':    str(sess.session_id),
                'session_id': str(sess.session_id),
                'preview':    sess.title,
                'is_pinned':  sess.is_pinned,
                'task_type':  sess.first_task_type,
                'model_used': sess.first_model,
                'created_at': sess.created_at.isoformat(),
                'date':       sess.updated_at.strftime('%Y-%m-%d'),
            })
        return JsonResponse({"status": "success", "chats": chat_list})
    except Exception as e:
        return safe_error_response(request, logger, "get_chat_history", e)
@login_required_json
def get_chat_messages(request, chat_id):
    try:
        sess  = ChatSession.objects.get(session_id=chat_id, user=request.user_obj)
        qs    = sess.messages.order_by('timestamp')
        limit = request.GET.get('limit')
        if limit:
            try:
                limit = int(limit)
                qs    = qs[max(0, qs.count() - limit):]
            except ValueError:
                pass

        msgs, last = [], None
        qs    = list(qs)
        files = chat_files.of_chats([chat.history_id for chat in qs])
        pictures = chat_files.of_chats([chat.history_id for chat in qs], made=True)
        for chat in qs:
            msgs.append({'role': 'user',      'content': chat.input_text,  'timestamp': chat.timestamp.isoformat(), 'id': str(chat.history_id),
                         'files': files.get(chat.history_id, [])})
            msgs.append({'role': 'assistant', 'content': chat.output_text, 'timestamp': chat.timestamp.isoformat(),
                         'files': pictures.get(chat.history_id, []),
                         'steps': json.loads(chat.steps) if chat.steps else None})
            last = chat

        if not msgs:
            return JsonResponse({"status": "success", "messages": []})

        return JsonResponse({
            "status":    "success",
            "messages":  msgs,
            "chat_info": {
                'chat_id':    str(sess.session_id),
                'session_id': str(sess.session_id),
                'task_type':  last.task_type,
                'model_used': last.model_used,
                'created_at': sess.created_at.isoformat(),
                'is_developer_session': getattr(last, 'task_type', '') == 'developer',
            },
        })
    except ChatSession.DoesNotExist:
        return JsonResponse({"status": "fail", "message": "Chat not found"}, status=404)
    except Exception as e:
        return safe_error_response(request, logger, "get_chat_messages", e)
@login_required_json
def get_recent_messages(request, chat_id):
    try:
        sess  = ChatSession.objects.get(session_id=chat_id, user=request.user_obj)
        total = sess.messages.count()
        qs    = sess.messages.order_by('timestamp')[max(0, total - 5):]
        msgs, last = [], None
        for chat in qs:
            msgs.append({'role': 'user',      'content': chat.input_text,  'timestamp': chat.timestamp.isoformat()})
            msgs.append({'role': 'assistant', 'content': chat.output_text, 'timestamp': chat.timestamp.isoformat()})
            last = chat
        return JsonResponse({
            "status":           "success",
            "messages":         msgs,
            "total_in_session": total,
            "returned":         len(msgs) // 2,
            "chat_info": {
                'chat_id':    str(sess.session_id),
                'session_id': str(sess.session_id),
                'task_type':  last.task_type  if last else None,
                'model_used': last.model_used if last else None,
            },
        })
    except ChatSession.DoesNotExist:
        return JsonResponse({"status": "fail", "message": "Chat not found"}, status=404)
    except Exception as e:
        return safe_error_response(request, logger, "get_recent_messages", e)
def _update_chat_session(request, chat_id, **fields):
    """Change a chat of this user. .update() leaves updated_at alone, so the chat keeps its place in the list."""
    if not ChatSession.objects.filter(session_id=chat_id, user=request.user_obj).update(**fields):
        return JsonResponse({"status": "fail", "message": "Chat not found"}, status=404)
    return JsonResponse({"status": "success", **fields})


@login_required_json
@json_only
def rename_chat(request, chat_id):
    title = clean_title(request.json_data.get('title'))
    if not title:
        return JsonResponse({"status": "fail", "message": "Enter a name"}, status=400)
    return _update_chat_session(request, chat_id, title=title)


@login_required_json
@json_only
def pin_chat(request, chat_id):
    return _update_chat_session(request, chat_id, is_pinned=request.json_data.get('pinned') is True)


@csrf_exempt
@login_required_json
def delete_chat(request, chat_id):
    if request.method not in ["DELETE", "POST"]:
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)
    try:
        ChatSession.objects.get(session_id=chat_id, user=request.user_obj).delete()
        cache.delete(_history_key(request.user_obj, chat_id))
        return JsonResponse({"status": "success", "message": "Chat deleted successfully"})
    except ChatSession.DoesNotExist:
        return JsonResponse({"status": "fail", "message": "Chat not found"}, status=404)
    except Exception as e:
        return safe_error_response(request, logger, "delete_chat", e)

# =============================================================================
# Voice (the providers are in media_router.py)
# =============================================================================
@csrf_exempt
@optional_login_json
@ratelimit(key=_guest_ip_key, rate=_guest_rate('30/h'), block=False)
def tts_api(request):
    if getattr(request, 'limited', False):
        return JsonResponse({"status": "fail", "message": "Too many voice requests. Please log in for unlimited voice."}, status=429)
    if request.method not in ["GET", "POST"]:
        return JsonResponse({"status": "fail", "message": "Method not allowed"}, status=405)
    
    params = request.GET
    if request.method == "POST":
        try:
            params = json.loads(request.body.decode('utf-8'))
            params = params if isinstance(params, dict) else {}
        except ValueError:
            params = request.POST

    text = str(params.get("text") or "").strip()[:1500]
    voice = str(params.get("voice") or media_router.DEFAULT_VOICE)
    # A conversation needs a quick voice, and guests do not use up the small free limits of the best ones
    live = bool(params.get("live")) or not getattr(request, "user_obj", None)
    if not text:
        return JsonResponse({"status": "fail", "message": "No text provided"}, status=400)

    try:
        sound, kind = media_router.speak(text, voice, live)
        return HttpResponse(sound, content_type=kind)
    except media_router.MediaError:             # why is in the log already
        return JsonResponse({"status": "error", "message": "Voice is not available right now."}, status=503)


@csrf_exempt
@login_required_json
@trace.traced("VOICE TYPING")
def transcribe_audio(request):
    # Server-side speech-to-text uses Groq/Gemini keys → login only.
    # (Guests on Chrome/Edge still have free in-browser voice recognition.)
    
    if request.method != 'POST':
        return JsonResponse({'status': 'fail', 'message': 'Only POST method is allowed'}, status=405)
        
    try:
        if request.content_type == 'application/json':
            import json
            import base64
            from django.core.files.uploadedfile import SimpleUploadedFile
            
            data = json.loads(request.body.decode('utf-8'))
            audio_base64 = data.get('audio')
            if not audio_base64:
                logger.warning("No audio key found in JSON body")
                return JsonResponse({'status': 'fail', 'message': 'No audio data provided'}, status=400)
                
            audio_bytes = base64.b64decode(audio_base64)
            audio_file = SimpleUploadedFile("voice.webm", audio_bytes, content_type="audio/webm")
        else:
            if 'audio' not in request.FILES:
                logger.warning("No audio key found in request.FILES")
                return JsonResponse({'status': 'fail', 'message': 'No audio file provided'}, status=400)
            audio_file = request.FILES['audio']
            
        audio_file.seek(0)
    except Exception as e:
        logger.error(f"Transcribe request parsing failed: {e}")
        return JsonResponse({'status': 'fail', 'message': 'The audio could not be read.'}, status=400)
    
    gemini_key, _, groq_key = get_user_api_keys(request.user_obj)
    if not groq_key and not gemini_key:
        return JsonResponse({
            'status': 'fail',
            'message': 'Voice typing needs a Groq or Gemini key. Add one in profile / settings / api key.',
        }, status=400)

    audio = audio_file.read()
    mime = (audio_file.content_type or "audio/webm").split(";")[0]
    trace.step("AUDIO RECEIVED", Size=trace.size(len(audio)), Type=mime)
    call = trace.AiCall("speech to text")
    for name, key, transcribe in (("Groq", groq_key, _transcribe_groq), ("Gemini", gemini_key, _transcribe_gemini)):
        if not key:
            continue
        call.trying(name, llm_registry.get(name.lower(), "transcribe"), "user key")
        try:
            text = transcribe(key, audio_file.name, audio, mime)
            call.won(text)
            return JsonResponse({'status': 'success', 'text': text})
        except Exception as e:
            call.failed(e)
    call.gave_up()
    # 502 and not the provider's own code: a 401 here would look like a Heros logout.
    return JsonResponse({'status': 'fail', 'message': 'Could not understand the audio. Please try again.'}, status=502)


def _transcribe_groq(key, filename, audio, mime) -> str:
    r = requests.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": (filename, audio, mime)},
        data={"model": llm_registry.get("groq", "transcribe")},
        timeout=30,
    )
    r.raise_for_status()
    return r.json().get("text", "").strip()


def _transcribe_gemini(key, filename, audio, mime) -> str:
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=key, http_options={"timeout": 30_000})
    response = client.models.generate_content(
        model=llm_registry.get("gemini", "transcribe"),
        contents=[
            types.Part.from_bytes(data=audio, mime_type=mime),
            "Transcribe this audio. Output only the spoken words. If there is no speech, output nothing.",
        ],
    )
    return (response.text or "").strip()


# =============================================================================
# Custom 404 Error Handler
# =============================================================================
def custom_404(request, exception=None):
    return render(request, "404.html", status=404)
