"""Encrypt OAuth tokens in user_connection with MASTER_KEY (GDPR audit B-41)

Data-only migration: access_token and refresh_token stay TEXT; existing plaintext
values are encrypted with Fernet. Values that already decrypt with the current key
are left alone, so the migration is idempotent and safe to re-run.

Without MASTER_KEY (local/dev) nothing is done; production cannot start without it.
Downgrade decrypts back to plaintext.

Revision ID: a9c4e2f17b30
Revises: f1a2b3c4d5e6

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.engine import Connection

# revision identifiers, used by Alembic.
revision: str = "a9c4e2f17b30"
down_revision: Union[str, None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TOKEN_COLUMNS = ("access_token", "refresh_token")


def _cipher() -> Fernet | None:
    from app.config import settings

    decryptor = settings.fernet_decryptor
    return decryptor if isinstance(decryptor, Fernet) else None


def _decrypt_or_none(cipher: Fernet, value: str) -> str | None:
    try:
        return cipher.decrypt(value.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


def encrypt_rows(conn: Connection, cipher: Fernet) -> int:
    """Encrypt plaintext tokens; returns the number of rows updated."""
    rows = conn.execute(sa.text("SELECT id, access_token, refresh_token FROM user_connection")).mappings().all()
    updated = 0
    for row in rows:
        changes = {
            col: cipher.encrypt(row[col].encode("utf-8")).decode("ascii")
            for col in TOKEN_COLUMNS
            if row[col] is not None and _decrypt_or_none(cipher, row[col]) is None
        }
        if changes:
            sets = ", ".join(f"{col} = :{col}" for col in changes)
            conn.execute(sa.text(f"UPDATE user_connection SET {sets} WHERE id = :id"), {"id": row["id"], **changes})
            updated += 1
    return updated


def decrypt_rows(conn: Connection, cipher: Fernet) -> int:
    """Decrypt tokens back to plaintext; returns the number of rows updated."""
    rows = conn.execute(sa.text("SELECT id, access_token, refresh_token FROM user_connection")).mappings().all()
    updated = 0
    for row in rows:
        changes = {}
        for col in TOKEN_COLUMNS:
            if row[col] is not None and (plain := _decrypt_or_none(cipher, row[col])) is not None:
                changes[col] = plain
        if changes:
            sets = ", ".join(f"{col} = :{col}" for col in changes)
            conn.execute(sa.text(f"UPDATE user_connection SET {sets} WHERE id = :id"), {"id": row["id"], **changes})
            updated += 1
    return updated


def upgrade() -> None:
    cipher = _cipher()
    if cipher is None:
        print("MASTER_KEY not set: user_connection tokens left as-is")
        return
    print(f"Encrypted OAuth tokens in {encrypt_rows(op.get_bind(), cipher)} user_connection rows")


def downgrade() -> None:
    cipher = _cipher()
    if cipher is None:
        return
    print(f"Decrypted OAuth tokens in {decrypt_rows(op.get_bind(), cipher)} user_connection rows")
