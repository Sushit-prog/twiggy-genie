from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from twiggy_genie.commerce.auth_tokens import verify_bearer_token
from twiggy_genie.commerce.errors import AuthError
from twiggy_genie.commerce.profile import EvalProfile, load_profile
from twiggy_genie.config import get_app_database_url

bearer_scheme = HTTPBearer(auto_error=False)


def get_app_engine(url: str | None = None) -> AsyncEngine:
    return create_async_engine(url or get_app_database_url(), pool_pre_ping=True)


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is not None:
        return factory
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        engine = get_app_engine()
        request.app.state.engine = engine
    factory = async_sessionmaker(engine, expire_on_commit=False)
    request.app.state.session_factory = factory
    return factory


async def get_session(
    request: Request,
    factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        yield session


async def get_current_user_id(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> uuid.UUID:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthError("missing bearer token")
    return verify_bearer_token(credentials.credentials)


async def get_current_profile(
    session: AsyncSession = Depends(get_session),
    user_id: uuid.UUID = Depends(get_current_user_id),
) -> EvalProfile:
    return await load_profile(session, user_id)
