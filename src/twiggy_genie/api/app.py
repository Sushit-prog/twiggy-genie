from __future__ import annotations

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from twiggy_genie.api.errors import register_exception_handlers
from twiggy_genie.api.routes_cart import router as cart_router
from twiggy_genie.api.routes_catalog import router as catalog_router
from twiggy_genie.api.routes_eval import router as eval_router
from twiggy_genie.api.routes_orders import router as orders_router


def create_app(*, session_factory: async_sessionmaker[AsyncSession] | None = None) -> FastAPI:
    application = FastAPI(
        title="Twiggy Genie Commerce API",
        version="1.0.0",
        docs_url="/docs",
        redoc_url=None,
    )
    if session_factory is not None:
        application.state.session_factory = session_factory
    register_exception_handlers(application)
    application.include_router(eval_router)
    application.include_router(catalog_router)
    application.include_router(cart_router)
    application.include_router(orders_router)
    return application


app = create_app()
