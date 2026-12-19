"""OAuth tokens in user_connection are encrypted at rest with MASTER_KEY (GDPR audit B-41)."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Settings, settings
from app.models import UserConnection
from app.utils.config_utils import EnvironmentType, FakeFernet
from app.utils.token_encryption import decrypt_token, encrypt_token
from tests.factories import UserConnectionFactory

_MIGRATION = next(
    (Path(__file__).resolve().parents[2] / "migrations" / "versions").glob("*_encrypt_user_connection_tokens.py")
)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("encrypt_user_connection_tokens", _MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def cipher(monkeypatch: pytest.MonkeyPatch) -> Fernet:
    fernet = Fernet(Fernet.generate_key())
    monkeypatch.setattr(settings, "fernet_decryptor", fernet)
    return fernet


def _raw(db: Session, connection_id: object) -> tuple[str | None, str | None]:
    row = db.execute(
        text("SELECT access_token, refresh_token FROM user_connection WHERE id = :id"), {"id": connection_id}
    ).one()
    return row[0], row[1]


def _set_raw(db: Session, connection_id: object, access: str | None, refresh: str | None) -> None:
    db.execute(
        text("UPDATE user_connection SET access_token = :a, refresh_token = :r WHERE id = :id"),
        {"a": access, "r": refresh, "id": connection_id},
    )


def test_round_trip_stores_ciphertext(db: Session, cipher: Fernet) -> None:
    conn = UserConnectionFactory(access_token="acc-123", refresh_token="ref-456")
    db.flush()

    raw_access, raw_refresh = _raw(db, conn.id)
    assert raw_access != "acc-123"
    assert raw_refresh != "ref-456"
    assert cipher.decrypt(raw_access.encode()).decode() == "acc-123"
    assert cipher.decrypt(raw_refresh.encode()).decode() == "ref-456"

    db.expire_all()
    reloaded = db.get(UserConnection, conn.id)
    assert reloaded.access_token == "acc-123"
    assert reloaded.refresh_token == "ref-456"


def test_null_tokens_stay_null(db: Session, cipher: Fernet) -> None:
    conn = UserConnectionFactory(access_token=None, refresh_token=None)
    db.flush()
    assert _raw(db, conn.id) == (None, None)


def test_legacy_plaintext_is_readable_and_reencrypted_on_write(db: Session, cipher: Fernet) -> None:
    conn = UserConnectionFactory()
    db.flush()
    _set_raw(db, conn.id, "legacy-access", "legacy-refresh")
    db.expire_all()

    reloaded = db.get(UserConnection, conn.id)
    assert reloaded.access_token == "legacy-access"
    assert reloaded.refresh_token == "legacy-refresh"

    reloaded.access_token = "new-access"
    db.flush()
    raw_access, _ = _raw(db, conn.id)
    assert cipher.decrypt(raw_access.encode()).decode() == "new-access"


def test_migration_encrypts_plaintext_rows_idempotently(db: Session, cipher: Fernet) -> None:
    migration = _load_migration()
    plain = UserConnectionFactory()
    partial = UserConnectionFactory(access_token="already-encrypted-acc", refresh_token=None)
    db.flush()
    _set_raw(db, plain.id, "plain-acc", "plain-ref")
    already_encrypted = _raw(db, partial.id)[0]

    migration.encrypt_rows(db.connection(), cipher)

    raw_access, raw_refresh = _raw(db, plain.id)
    assert cipher.decrypt(raw_access.encode()).decode() == "plain-acc"
    assert cipher.decrypt(raw_refresh.encode()).decode() == "plain-ref"
    assert _raw(db, partial.id) == (already_encrypted, None)  # untouched, not double-encrypted

    assert migration.encrypt_rows(db.connection(), cipher) == 0

    db.expire_all()
    assert db.get(UserConnection, plain.id).access_token == "plain-acc"

    migration.decrypt_rows(db.connection(), cipher)
    assert _raw(db, plain.id) == ("plain-acc", "plain-ref")


def test_without_master_key_tokens_pass_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "fernet_decryptor", FakeFernet())
    assert encrypt_token("abc") == "abc"
    assert decrypt_token("abc") == "abc"


def test_decrypt_with_wrong_key_returns_value_unchanged() -> None:
    token = encrypt_token("secret", Fernet(Fernet.generate_key()))
    assert decrypt_token(token, Fernet(Fernet.generate_key())) == token


def test_production_requires_master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MASTER_KEY", raising=False)
    with pytest.raises(ValidationError, match="MASTER_KEY is required in production"):
        Settings(environment=EnvironmentType.PRODUCTION)


def test_non_production_works_without_master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MASTER_KEY", raising=False)
    assert isinstance(Settings(environment=EnvironmentType.LOCAL).fernet_decryptor, FakeFernet)


def test_production_with_master_key_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MASTER_KEY", Fernet.generate_key().decode())
    assert isinstance(Settings(environment=EnvironmentType.PRODUCTION).fernet_decryptor, Fernet)
