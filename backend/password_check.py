"""
backend/password_check.py
-------------------------
Is a password in a known data breach? Asks the free Have I Been Pwned "Pwned Passwords" service.

Only the first 5 characters of the password's SHA-1 hash leave the server (k-anonymity); the service
answers with every breached hash that starts the same way, and the match is made here. The password
itself is never sent. If the service cannot be reached, the password is allowed: a sign-up never
fails because another website is down. Turn off with PASSWORD_BREACH_CHECK=False.
"""
import hashlib
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

URL = "https://api.pwnedpasswords.com/range/"
TIMEOUT = 3


def times_breached(password: str) -> int:
    """How often the password appears in known breaches. 0 when not found or when the check is off or fails."""
    if not getattr(settings, "PASSWORD_BREACH_CHECK", True) or not password:
        return 0
    digest = hashlib.sha1(password.encode("utf-8")).hexdigest().upper()
    prefix, rest = digest[:5], digest[5:]
    try:
        r = requests.get(URL + prefix, timeout=TIMEOUT,
                         headers={"Add-Padding": "true", "User-Agent": "Heros-password-check"})
        r.raise_for_status()
    except requests.RequestException as e:
        logger.warning("Breached-password check skipped: %s", type(e).__name__)
        return 0
    for line in r.text.splitlines():
        found, _, count = line.partition(":")
        if found.strip() == rest:
            return int(count.strip() or 0)      # padding lines have count 0
    return 0
