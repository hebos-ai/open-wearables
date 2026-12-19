"""Encryption at rest for OAuth provider tokens (GDPR audit B-41).

Tokens are encrypted with Fernet using MASTER_KEY (``settings.fernet_decryptor``).
The column type is transparent: the ORM always sees plaintext.

Rollout tolerance: a stored value that is not a valid Fernet token for the current
key is treated as legacy plaintext and returned as-is; it is re-encrypted the next
time it is written (and the Alembic migration encrypts all existing rows).

Without MASTER_KEY (local/dev/tests) values are stored as-is. Production refuses to
start without MASTER_KEY (see ``Settings.require_master_key_in_production``).
"""

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import Text
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


def _cipher() -> Fernet | None:
    from app.config import settings

    decryptor = settings.fernet_decryptor
    return decryptor if isinstance(decryptor, Fernet) else None


def encrypt_token(value: str, cipher: Fernet | None = None) -> str:
    cipher = cipher or _cipher()
    if cipher is None:
        return value
    return cipher.encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_token(value: str, cipher: Fernet | None = None) -> str:
    """Decrypt a stored token; legacy plaintext values are returned unchanged."""
    cipher = cipher or _cipher()
    if cipher is None:
        return value
    try:
        return cipher.decrypt(value.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        return value


def is_encrypted(value: str, cipher: Fernet) -> bool:
    try:
        cipher.decrypt(value.encode("utf-8"))
    except (InvalidToken, ValueError):
        return False
    return True


class EncryptedText(TypeDecorator[str]):
    """TEXT column whose value is Fernet-encrypted in the database."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return encrypt_token(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return decrypt_token(value)
