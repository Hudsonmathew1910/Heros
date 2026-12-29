"""
backend/encryption.py
---------------------
The one place Heros encrypts saved secrets (users' API keys) and stored files.

New data is always encrypted with ENCRYPTION_KEY. Data encrypted with a key listed in
ENCRYPTION_KEYS_OLD still opens, so the key can be changed without losing anything;
`python manage.py rotate_encryption` then re-encrypts the stored data with the new key.
"""
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings

_cache = {}


def fernet() -> MultiFernet:
    """Encrypts with the current key, decrypts with the current or any old key."""
    keys = (settings.ENCRYPTION_KEY, *getattr(settings, "ENCRYPTION_KEYS_OLD", []))
    if keys not in _cache:
        _cache.clear()
        _cache[keys] = MultiFernet([Fernet(k) for k in keys])
    return _cache[keys]


def encrypt_text(text):
    """Encrypt a short secret for the database."""
    if not text:
        return text
    return fernet().encrypt(text.encode()).decode()


def decrypt_text(encrypted_text):
    """Decrypt a saved secret. Text saved before encryption existed is returned as it is."""
    if not encrypted_text:
        return encrypted_text
    try:
        return fernet().decrypt(encrypted_text.encode()).decode()
    except (InvalidToken, ValueError, TypeError):
        return encrypted_text


def rotate_text(encrypted_text):
    """The same secret, encrypted with the current key (for key rotation)."""
    if not encrypted_text:
        return encrypted_text
    try:
        return fernet().rotate(encrypted_text.encode()).decode()
    except (InvalidToken, ValueError, TypeError):
        return encrypt_text(encrypted_text)     # was saved unencrypted: encrypt it now


def encrypt_api_key(api_key):
    """Encrypt API key before storing in database"""
    return encrypt_text(api_key)


def decrypt_api_key(encrypted_key):
    """Decrypt API key when needed"""
    return decrypt_text(encrypted_key)
