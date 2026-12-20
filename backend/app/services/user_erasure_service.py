"""Supresion de un usuario (RGPD art. 17), pedida por Welabox al borrar la cuenta en Hebos.

Antes de borrar, revoca el permiso en cada marca con sus tokens (Garmin: deregistration;
Polar: DELETE /v3/users; Fitbit, Google, Oura, Strava, Whoop, Wahoo...: revoke). Despues
borra el usuario y, en cascada, sus conexiones (con los tokens) y todos sus datos.

- Fallo pasajero de una marca (red, 5xx, 429): NO se borra nada y se responde 502, para que
  Welabox lo reintente con los tokens aun guardados. Con ``force`` se borra igual y la marca
  queda en ``not_revoked`` para hacerla a mano.
- 4xx definitivo (token ya invalido, permiso ya quitado) o marca sin API de revocacion: no
  bloquea; queda en ``not_revoked`` con el motivo.
- Idempotente: un usuario que ya no existe responde ``deleted: false, not_found: true``.
- Logs sin datos personales ni tokens: solo id interno, marca y codigo HTTP (la URL de Oura
  lleva el token, por eso nunca se registra el texto de la excepcion).
"""

from dataclasses import dataclass, field
from logging import getLogger
from uuid import UUID

import httpx

from app.database import DbSession
from app.models import UserConnection
from app.services.providers.factory import ProviderFactory
from app.services.providers.garmin.backfill_state import force_release_backfill_lock
from app.services.providers.templates.base_oauth import BaseOAuthTemplate
from app.services.sync_coordination import release_stale_primary
from app.services.user_connection_service import user_connection_service
from app.services.user_service import user_service
from app.utils.structured_logging import log_structured

logger = getLogger(__name__)

# Marcas cuyo endpoint de revoke acepta el refresh token: revocarlo quita el permiso entero
# y funciona aunque el access token haya caducado.
REVOKE_ACCEPTS_REFRESH = {"google", "fitbit"}


@dataclass
class ErasureResult:
    deleted: bool = False
    not_found: bool = False
    revoked: list[str] = field(default_factory=list)
    not_revoked: list[dict[str, str]] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)


def _status(e: Exception) -> int | None:
    if isinstance(e, httpx.HTTPStatusError):
        return e.response.status_code
    return getattr(e, "status_code", None)


def _is_transient(e: Exception) -> bool:
    if isinstance(e, ValueError):
        return False  # p. ej. Polar sin provider_user_id: no hay con que revocar
    status = _status(e)
    if status is None:
        return True  # red, timeout, DNS
    return status in (408, 429) or status >= 500


def _supports_revoke(oauth: BaseOAuthTemplate) -> bool:
    return type(oauth).deregister_user is not BaseOAuthTemplate.deregister_user


def _revoke(db: DbSession, oauth: BaseOAuthTemplate, conn: UserConnection) -> tuple[str, int | None]:
    """Revoca una conexion. Devuelve (``revoked`` | ``rejected`` | ``transient``, codigo HTTP)."""
    token = conn.access_token or ""
    if conn.provider in REVOKE_ACCEPTS_REFRESH and conn.refresh_token:
        token = conn.refresh_token
    try:
        oauth.deregister_user(token, provider_user_id=conn.provider_user_id)
        return "revoked", None
    except Exception as e:  # noqa: BLE001
        status = _status(e)
        if status != 401 or not conn.refresh_token or conn.provider in REVOKE_ACCEPTS_REFRESH:
            return ("transient" if _is_transient(e) else "rejected"), status
    # 401 con el access token: se renueva una vez y se repite.
    try:
        fresh = oauth.refresh_access_token(db, conn.user_id, conn.refresh_token)
        oauth.deregister_user(fresh.access_token, provider_user_id=conn.provider_user_id)
        return "revoked", None
    except Exception as e:  # noqa: BLE001
        return ("transient" if _is_transient(e) else "rejected"), _status(e)


def erase_user(db: DbSession, user_id: UUID, force: bool = False) -> ErasureResult:
    result = ErasureResult()
    user = user_service.get(db, user_id, raise_404=False)
    if not user:
        result.not_found = True
        return result

    factory = ProviderFactory()
    connections = list(user_connection_service.get_connections_by_user(db, user.id))
    for conn in connections:
        if not conn.access_token and not conn.refresh_token:
            continue  # SDK (Apple, Samsung...) o ya revocada: no hay permiso OAuth que quitar
        try:
            oauth = factory.get_provider(conn.provider).oauth
        except Exception:  # noqa: BLE001
            oauth = None
        if not oauth or not _supports_revoke(oauth):
            result.not_revoked.append({"provider": conn.provider, "reason": "unsupported"})
            continue
        outcome, status = _revoke(db, oauth, conn)
        log_structured(
            logger,
            "info" if outcome == "revoked" else "warning",
            "Erasure: provider revocation",
            provider=conn.provider,
            task="erase_user",
            user_id=str(user.id),
            outcome=outcome,
            status_code=status,
        )
        if outcome == "revoked":
            result.revoked.append(conn.provider)
        elif outcome == "transient":
            result.pending.append(conn.provider)
        else:
            result.not_revoked.append({"provider": conn.provider, "reason": f"rejected_{status or 'error'}"})

    if result.pending and not force:
        return result
    for provider in result.pending:
        result.not_revoked.append({"provider": provider, "reason": "provider_unavailable"})
    result.pending = []

    try:
        for conn in connections:
            if conn.provider_user_id:
                for scope in ("pull", "backfill"):
                    release_stale_primary(conn.provider, conn.provider_user_id, scope=scope)
        force_release_backfill_lock(user.id)
    except Exception:  # noqa: BLE001
        log_structured(logger, "warning", "Erasure: could not release locks", task="erase_user", user_id=str(user.id))

    user_service.crud.delete(db, user)
    result.deleted = True
    log_structured(logger, "info", "Erasure: user deleted", task="erase_user", user_id=str(user.id))
    return result
