from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status
from fastapi.responses import JSONResponse

from app.database import DbSession
from app.schemas.model_crud.user_management import (
    UserCreate,
    UserQueryParams,
    UserRead,
    UserUpdate,
)
from app.schemas.utils import OldPaginatedResponse
from app.services import ApiKeyDep, DeveloperDep, user_service
from app.services.user_erasure_service import erase_user

router = APIRouter()


@router.get("/users", response_model=OldPaginatedResponse[UserRead])
async def list_users(
    db: DbSession,
    _api_key: ApiKeyDep,
    query_params: Annotated[UserQueryParams, Query()],
):
    """List users with pagination, sorting, and search."""
    return user_service.get_users_paginated(db, query_params)


@router.get(
    "/users/{user_id}",
    response_model=UserRead,
    responses={
        401: {
            "description": "Authentication required",
            "content": {
                "application/json": {"example": {"detail": "Authentication required: provide JWT token or API key"}}
            },
        },
        404: {
            "description": "User not found",
            "content": {
                "application/json": {
                    "example": {"detail": "User with ID: 123e4567-e89b-12d3-a456-426614174000 not found."}
                }
            },
        },
        400: {
            "description": "Validation error",
            "content": {"application/json": {"example": {"detail": "Input should be a valid UUID"}}},
        },
    },
)
def get_user(user_id: UUID, db: DbSession, _api_key: ApiKeyDep):
    return user_service.get(db, user_id, raise_404=True)


@router.post("/users", status_code=status.HTTP_201_CREATED, response_model=UserRead)
def create_user(payload: UserCreate, db: DbSession, _api_key: ApiKeyDep):
    return user_service.create(db, payload)


@router.delete("/users/{user_id}", response_model=UserRead)
def delete_user(user_id: UUID, db: DbSession, _developer: DeveloperDep):
    return user_service.delete(db, user_id, raise_404=True)


@router.patch("/users/{user_id}", response_model=UserRead)
def update_user(user_id: UUID, payload: UserUpdate, db: DbSession, _developer: DeveloperDep):
    return user_service.update(db, user_id, payload, raise_404=True)


@router.post("/users/{user_id}/erase")
def erase_user_endpoint(user_id: UUID, db: DbSession, _api_key: ApiKeyDep, force: bool = False) -> JSONResponse:
    """RGPD art. 17: revoca el permiso en cada marca y borra el usuario con todos sus datos.

    502 si alguna marca no responde (no se borra nada, para reintentar con los tokens);
    con ``force=true`` se borra igual. Idempotente: un usuario que no existe da 200.
    """
    r = erase_user(db, user_id, force=force)
    body = {
        "deleted": r.deleted,
        "not_found": r.not_found,
        "revoked": r.revoked,
        "not_revoked": r.not_revoked,
        "pending": r.pending,
    }
    return JSONResponse(status_code=status.HTTP_502_BAD_GATEWAY if r.pending else status.HTTP_200_OK, content=body)
