from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.api.deps import get_session
from twiggy_genie.api.schemas import (
    EvalProfileResponse,
    EvalTokenRequest,
    EvalTokenResponse,
)
from twiggy_genie.commerce.auth_tokens import issue_bearer_token
from twiggy_genie.commerce.order_service import provision_eval_user
from twiggy_genie.models.catalog import Allergen, City, ProfileDiet

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/token", status_code=status.HTTP_201_CREATED, response_model=EvalTokenResponse)
async def create_eval_token(
    payload: EvalTokenRequest,
    session: AsyncSession = Depends(get_session),
) -> EvalTokenResponse:
    provisioned = await provision_eval_user(
        session,
        payload.diet.value,
        [item.value for item in payload.allergens],
        payload.city.value,
        payload.budget,
    )
    user_id = uuid.UUID(str(provisioned["user_id"]))
    token = issue_bearer_token(user_id)
    profile = EvalProfileResponse(
        diet=ProfileDiet(str(provisioned["diet"])),
        allergens=[Allergen(str(item)) for item in (provisioned["allergens"] or [])],
        city=City(str(provisioned["city"])),
        budget=None if provisioned["budget"] is None else int(provisioned["budget"]),
    )
    return EvalTokenResponse(token=token, token_type="bearer", user_id=user_id, profile=profile)
