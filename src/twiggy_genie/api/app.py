from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from twiggy_genie.agent.config import AgentConfig
from twiggy_genie.agent.executor import AgentService
from twiggy_genie.agent.store import ConversationStore
from twiggy_genie.api.deps import get_app_engine
from twiggy_genie.api.errors import register_exception_handlers
from twiggy_genie.api.routes_agent import router as agent_router
from twiggy_genie.api.routes_auth import router as auth_router
from twiggy_genie.api.routes_cart import router as cart_router
from twiggy_genie.api.routes_catalog import router as catalog_router
from twiggy_genie.api.routes_eval import router as eval_router
from twiggy_genie.api.routes_orders import router as orders_router
from twiggy_genie.commerce.simulator import run_order_simulator
from twiggy_genie.config import get_sim_step_seconds, validate_startup_config
from twiggy_genie.mcp.server import create_mcp_http_app


def create_app(*, session_factory: async_sessionmaker[AsyncSession] | None = None) -> FastAPI:
    mcp_app = create_mcp_http_app(session_factory=session_factory)

    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncIterator[None]:
        validate_startup_config(require_database_urls=session_factory is None)
        owned_engine = None
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                sim_factory = session_factory or getattr(mcp_app.state, "session_factory", None)
                if sim_factory is None:
                    engine = getattr(mcp_app.state, "engine", None)
                    if engine is None:
                        engine = get_app_engine()
                        owned_engine = engine
                    sim_factory = async_sessionmaker(engine, expire_on_commit=False)
                stop_event = asyncio.Event()
                sim_task = asyncio.create_task(
                    run_order_simulator(sim_factory, get_sim_step_seconds(), stop_event)
                )
                try:
                    yield
                finally:
                    stop_event.set()
                    sim_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await sim_task
        finally:
            if owned_engine is not None:
                await owned_engine.dispose()
            engine = getattr(mcp_app.state, "engine", None)
            if engine is not None:
                await engine.dispose()

    application = FastAPI(
        title="Twiggy Genie Commerce API",
        version="1.0.0",
        docs_url="/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    if session_factory is not None:
        application.state.session_factory = session_factory
    register_exception_handlers(application)

    @application.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    application.include_router(auth_router)
    application.include_router(eval_router)
    application.include_router(catalog_router)
    application.include_router(cart_router)
    application.include_router(orders_router)
    application.include_router(agent_router)
    application.state.agent_service = AgentService(
        store=ConversationStore(), config=AgentConfig.from_env()
    )

    web_dir = Path(__file__).resolve().parents[1] / "web"
    if web_dir.is_dir():
        @application.get("/", include_in_schema=False)
        async def genie_home() -> RedirectResponse:
            return RedirectResponse("/ui/")

        application.mount("/ui", StaticFiles(directory=str(web_dir), html=True), name="genie-ui")

    # Mount last so existing REST routes keep precedence. The MCP app exposes "/mcp".
    application.mount("/", mcp_app)
    application.state.mcp_app = mcp_app
    return application


app = create_app()
