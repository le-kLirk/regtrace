"""Encrypting secrets before they go into the database (webhook links are never stored as plain text).

Uses Fernet from the `cryptography` library: AES encryption plus a check that the text was not changed.
The key is made from SECRET_KEY in .env, so no key is ever stored in the code or the database.
If SECRET_KEY changes, saved webhook links can no longer be read and the leader must enter them again.

    token = encrypt("https://discord.com/api/webhooks/...")   # store this
    decrypt(token)                                             # -> the link, or None if it cannot be read
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from regtrace.config import settings


def _fernet() -> Fernet:
    digest = hashlib.sha256(("regtrace-webhook:" + settings.secret_key).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return None
