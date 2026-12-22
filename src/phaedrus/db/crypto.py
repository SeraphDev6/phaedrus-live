"""Phone numbers are stored encrypted, and looked up by a keyed hash."""

from __future__ import annotations

import hashlib
import hmac

from cryptography.fernet import Fernet


class PhoneVault:
    def __init__(self, encryption_key: str, hash_key: str):
        if not encryption_key or not hash_key:
            raise ValueError("PHONE_ENCRYPTION_KEY and PHONE_HASH_KEY must both be set")
        self._fernet = Fernet(encryption_key.encode())
        self._hash_key = hash_key.encode()

    def encrypt(self, phone: str) -> bytes:
        return self._fernet.encrypt(phone.encode())

    def decrypt(self, token: bytes) -> str:
        return self._fernet.decrypt(bytes(token)).decode()

    def hash(self, phone: str) -> str:
        return hmac.new(self._hash_key, phone.encode(), hashlib.sha256).hexdigest()
