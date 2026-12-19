"""RGPD art. 17: POST /api/v1/users/{id}/erase revoca en cada marca y borra el usuario.

Las marcas van simuladas (httpx parcheado): nunca se llama a una API real.
"""

from unittest.mock import MagicMock, patch
from uuid import UUID

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import ApiKey, User, UserConnection
from tests.factories import UserConnectionFactory
from tests.utils import api_key_headers


def _ok() -> MagicMock:
    r = MagicMock()
    r.raise_for_status.return_value = None
    return r


def _fail(status: int) -> MagicMock:
    r = MagicMock()
    r.raise_for_status.side_effect = httpx.HTTPStatusError(
        "x", request=MagicMock(), response=MagicMock(status_code=status)
    )
    return r


def _connections(db: Session, user_id: UUID) -> list[UserConnection]:
    return db.query(UserConnection).filter(UserConnection.user_id == user_id).all()


class TestEraseUser:
    def test_revoca_en_cada_marca_y_borra(
        self, client: TestClient, db: Session, api_key: ApiKey, user: User, api_v1_prefix: str
    ) -> None:
        UserConnectionFactory(user=user, provider="garmin")
        UserConnectionFactory(user=user, provider="polar")
        UserConnectionFactory(user=user, provider="oura")
        google = UserConnectionFactory(user=user, provider="google")
        UserConnectionFactory(user=user, provider="apple", access_token=None, refresh_token=None)
        refresh_google = google.refresh_token
        user_id = user.id

        with patch("httpx.delete", return_value=_ok()) as delete, patch("httpx.post", return_value=_ok()) as post:
            res = client.post(f"{api_v1_prefix}/users/{user_id}/erase", headers=api_key_headers(api_key.id))

        assert res.status_code == 200
        body = res.json()
        assert body["deleted"] is True
        assert sorted(body["revoked"]) == ["garmin", "google", "oura", "polar"]
        assert body["pending"] == []
        urls = [c.args[0] for c in delete.call_args_list] + [c.args[0] for c in post.call_args_list]
        assert any("partner-gateway/rest/user/registration" in u for u in urls)
        assert any("/v3/users/" in u for u in urls)
        assert any("oauth2.googleapis.com/revoke" in u for u in urls)
        # Google se revoca con el refresh token (quita el permiso entero).
        google_call = next(c for c in post.call_args_list if "googleapis" in c.args[0])
        assert google_call.kwargs["data"] == {"token": refresh_google}
        db.expire_all()
        assert db.get(User, user_id) is None
        assert _connections(db, user_id) == []

    def test_marca_caida_no_borra_y_da_502(
        self, client: TestClient, db: Session, api_key: ApiKey, user: User, api_v1_prefix: str
    ) -> None:
        UserConnectionFactory(user=user, provider="polar")
        user_id = user.id
        with patch("httpx.delete", return_value=_fail(503)):
            res = client.post(f"{api_v1_prefix}/users/{user_id}/erase", headers=api_key_headers(api_key.id))
        assert res.status_code == 502
        assert res.json()["pending"] == ["polar"]
        db.expire_all()
        assert db.get(User, user_id) is not None
        assert len(_connections(db, user_id)) == 1

    def test_force_borra_aunque_la_marca_falle(
        self, client: TestClient, db: Session, api_key: ApiKey, user: User, api_v1_prefix: str
    ) -> None:
        UserConnectionFactory(user=user, provider="polar")
        user_id = user.id
        with patch("httpx.delete", side_effect=httpx.ConnectError("caida")):
            res = client.post(f"{api_v1_prefix}/users/{user_id}/erase?force=true", headers=api_key_headers(api_key.id))
        assert res.status_code == 200
        assert res.json()["deleted"] is True
        assert res.json()["not_revoked"] == [{"provider": "polar", "reason": "provider_unavailable"}]
        db.expire_all()
        assert db.get(User, user_id) is None

    def test_token_ya_invalido_no_bloquea(
        self, client: TestClient, db: Session, api_key: ApiKey, user: User, api_v1_prefix: str
    ) -> None:
        UserConnectionFactory(user=user, provider="oura", refresh_token=None)
        user_id = user.id
        with patch("httpx.post", return_value=_fail(400)):
            res = client.post(f"{api_v1_prefix}/users/{user_id}/erase", headers=api_key_headers(api_key.id))
        assert res.status_code == 200
        assert res.json()["not_revoked"] == [{"provider": "oura", "reason": "rejected_400"}]
        db.expire_all()
        assert db.get(User, user_id) is None

    def test_idempotente_si_ya_no_existe(self, client: TestClient, api_key: ApiKey, api_v1_prefix: str) -> None:
        res = client.post(
            f"{api_v1_prefix}/users/00000000-0000-0000-0000-000000000000/erase", headers=api_key_headers(api_key.id)
        )
        assert res.status_code == 200
        assert res.json() == {"deleted": False, "not_found": True, "revoked": [], "not_revoked": [], "pending": []}

    def test_exige_api_key(self, client: TestClient, user: User, api_v1_prefix: str) -> None:
        res = client.post(f"{api_v1_prefix}/users/{user.id}/erase")
        assert res.status_code == 401
