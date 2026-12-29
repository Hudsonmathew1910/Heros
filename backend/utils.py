# backend/utils.py

from django.http import JsonResponse
import traceback
import logging
import uuid

# encrypt_api_key / decrypt_api_key live in backend/encryption.py (one place, with key rotation)


def clean_title(value, max_length=200):
    """A chat name typed by the user: one line, no extra spaces. Empty when it is not usable."""
    return " ".join(value.split())[:max_length] if isinstance(value, str) else ""


def safe_error_response(request, logger, context, exception, status=500):
    """
    Standardized error handler for API views.
    The full traceback goes to the server log only, never to the browser (it can hold provider
    URLs with API keys in them). Everyone gets a reference code; superusers also get the error type,
    so they can find the log entry.
    """
    ref = uuid.uuid4().hex[:8]
    user_id = getattr(request, 'session', {}).get('user_id', 'anonymous')
    logger.error(
        "Exception in %s | ref %s | User: %s | Error: %s\n%s",
        context, ref, user_id, str(exception), traceback.format_exc()
    )

    is_superuser = getattr(getattr(request, 'user_obj', None), 'is_superuser', False)
    message = "Something went wrong. Please try again later."
    if is_superuser:
        message = f"{context} failed ({type(exception).__name__}). Server log reference: {ref}"
    return JsonResponse({"status": "fail", "message": message, "ref": ref}, status=status)


def is_greeting_or_smalltalk(text: str) -> bool:
    """
    Returns True if the query is a simple greeting or short small talk
    to prevent fetching search results for simple conversational words.
    """
    if not text:
        return True
    clean = text.strip().lower().rstrip('?!.')
    greetings = {
        'hey', 'hello', 'hi', 'yo', 'sup', 'hola', 'hey buddy', 'hey bro', 'hey there',
        'hi there', 'hello there', 'good morning', 'good afternoon', 'good evening',
        'hows it going', 'how are you', 'whats up', 'what up', 'greetings', 'test',
        'hey baymax', 'hey halo', 'hey hero', 'hi baymax', 'hi halo', 'hello baymax',
        'hello halo', 'ok', 'okay', 'hey heros', 'hey buddy heros', 'heros', 'susila'
    }
    return clean in greetings