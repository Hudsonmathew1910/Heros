"""
backend/accounts.py
-------------------
Who a request belongs to. Every page and API asks here, so one rule holds everywhere: a session ends when the
account is banned, deleted, or gets another password.
"""

from django.contrib.sessions.backends.db import SessionStore
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import User

_MAX_HEADER_SESSIONS = 5


def _mark(user) -> str:
    """Changes with the password. Only this mark is in the session, never the hash."""
    return salted_hmac("heros.session", user.password_hash, algorithm="sha256").hexdigest()


def bind(session, user):
    """Tie the session to the current password of this user."""
    session["auth_mark"] = _mark(user)


def session_user(session):
    """The user of a session, or None."""
    uid = session.get("user_id")
    user = User.objects.filter(user_id=uid).first() if uid else None
    if not user or user.is_banned:
        return None
    if "auth_mark" not in session:      # logged in before this rule existed
        bind(session, user)
    return user if constant_time_compare(session["auth_mark"], _mark(user)) else None


def cookie_user(request):
    """The user logged in with the cookie, or None. A session that is no longer valid is emptied."""
    user = session_user(request.session)
    if not user and request.session.get("user_id"):
        request.session.flush()
    return user


def find_user(request):
    """
    (user, session) from the cookie, or else from the X-Session-Id header, which the Zeno extension sends when the
    browser blocks its cookies. (None, None) for a guest.
    """
    if not hasattr(request, "_found_user"):
        found = cookie_user(request), request.session
        if not found[0]:
            found = None, None
            for key in request.headers.get("X-Session-Id", "").split(",")[:_MAX_HEADER_SESSIONS]:
                session = SessionStore(session_key=key.strip()) if key.strip() else None
                user = session_user(session) if session is not None else None
                if user:
                    found = user, session
                    break
        request._found_user = found
    return request._found_user
