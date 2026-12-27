from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.commerce.errors import ProfileMissingError
from twiggy_genie.models.catalog import City, ProfileDiet


@dataclass(frozen=True)
class EvalProfile:
    user_id: uuid.UUID
    diet: ProfileDiet
    allergens: tuple[str, ...]
    city: City
    budget: int | None
    address: str | None = None


async def load_profile(session: AsyncSession, user_id: uuid.UUID) -> EvalProfile:
    result = await session.execute(
        text(
            "SELECT diet, allergens, city, address, budget "
            "FROM public.user_profiles WHERE user_id = :user_id"
        ),
        {"user_id": user_id},
    )
    row = result.mappings().first()
    if row is None:
        raise ProfileMissingError(f"no eval profile provisioned for user {user_id}")
    raw_allergens = row["allergens"]
    return EvalProfile(
        user_id=user_id,
        diet=ProfileDiet(str(row["diet"])),
        allergens=tuple(str(item) for item in (raw_allergens or [])),
        city=City(str(row["city"])),
        budget=None if row["budget"] is None else int(row["budget"]),
        address=None if row["address"] is None else str(row["address"]),
    )
