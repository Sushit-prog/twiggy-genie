from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.api.deps import get_session
from twiggy_genie.api.schemas import (
    AuthTokenResponse,
    EvalProfileResponse,
    LoginRequest,
    SignupRequest,
)
from twiggy_genie.commerce.auth_service import get_user_auth_by_email, register_user
from twiggy_genie.commerce.auth_tokens import issue_bearer_token
from twiggy_genie.commerce.errors import AuthError
from twiggy_genie.commerce.passwords import verify_password
from twiggy_genie.commerce.profile import load_profile
from twiggy_genie.models.catalog import Allergen, City, ProfileDiet

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _profile_response(provisioned: dict[str, object]) -> EvalProfileResponse:
    return EvalProfileResponse(
        diet=ProfileDiet(str(provisioned["diet"])),
        allergens=[Allergen(str(item)) for item in (provisioned["allergens"] or [])],
        city=City(str(provisioned["city"])),
        address=None if provisioned["address"] is None else str(provisioned["address"]),
        budget=None if provisioned["budget"] is None else int(provisioned["budget"]),
    )


@router.post("/signup", status_code=status.HTTP_201_CREATED, response_model=AuthTokenResponse)
async def signup(
    payload: SignupRequest,
    session: AsyncSession = Depends(get_session),
) -> AuthTokenResponse:
    registered = await register_user(
        session,
        email=payload.email,
        password=payload.password,
        diet=payload.diet.value,
        allergens=[item.value for item in payload.allergens],
        city=payload.city.value,
        address=payload.address,
        budget=payload.budget,
    )
    user_id = uuid.UUID(str(registered["user_id"]))
    return AuthTokenResponse(
        token=issue_bearer_token(user_id),
        token_type="bearer",
        user_id=user_id,
        email=str(registered["email"]),
        profile=_profile_response(registered),
    )


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    payload: LoginRequest,
    session: AsyncSession = Depends(get_session),
) -> AuthTokenResponse:
    record = await get_user_auth_by_email(session, payload.email)
    stored_hash = record.get("password_hash") if record is not None else None
    if record is None or stored_hash is None or not verify_password(
        payload.password, str(stored_hash)
    ):
        raise AuthError("invalid credentials")
    user_id = uuid.UUID(str(record["user_id"]))
    profile = await load_profile(session, user_id)
    return AuthTokenResponse(
        token=issue_bearer_token(user_id),
        token_type="bearer",
        user_id=user_id,
        email=str(record["email"]),
        profile=EvalProfileResponse(
            diet=profile.diet,
            allergens=[Allergen(item) for item in profile.allergens],
            city=profile.city,
            address=profile.address,
            budget=profile.budget,
        ),
    )
