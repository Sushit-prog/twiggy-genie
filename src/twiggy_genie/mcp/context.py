from __future__ import annotations

from typing import Any

from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.mcpserver import Context
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from twiggy_genie.commerce.errors import AuthError
from twiggy_genie.mcp.auth import authenticated_user_id


class MCPToolError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _request(ctx: Context[Any, Any]):
    req_ctx = ctx.request_context
    request = getattr(req_ctx, "request", None)
    if request is None:
        raise MCPToolError("authentication_error", "MCP request context is unavailable")
    return request


def get_authenticated_user_id(ctx: Context[Any, Any]):
    request = _request(ctx)
    scope = getattr(request, "scope", None)
    user = scope.get("user") if isinstance(scope, dict) else None
    if not isinstance(user, AuthenticatedUser):
        raise MCPToolError("authentication_error", "Authentication is required")
    try:
        return authenticated_user_id(user.access_token)
    except AuthError as exc:
        raise MCPToolError("authentication_error", exc.message) from exc


def get_session_factory(ctx: Context[Any, Any]) -> async_sessionmaker[AsyncSession]:
    request = _request(ctx)
    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    factory = getattr(state, "session_factory", None)
    if factory is None:
        raise MCPToolError("internal_error", "Session factory is not configured")
    return factory
