from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

EXPECTED_TOOLS = frozenset(
    {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
)


class MCPConnectionError(RuntimeError):
    """Raised when the remote MCP server cannot be reached or initialized."""


@dataclass(frozen=True)
class ToolCallOutcome:
    ok: bool
    tool: str
    data: dict[str, Any] | None
    error: dict[str, Any] | None
    raw_text: str = ""


def parse_tool_error(raw_text: str) -> dict[str, Any]:
    start = raw_text.find("{")
    if start >= 0:
        try:
            payload = json.loads(raw_text[start:])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
            return {
                "code": str(error.get("code") or "internal_error"),
                "message": str(error.get("message") or "Tool request failed"),
                "details": error.get("details"),
            }
    code = (
        "authentication_error"
        if "401" in raw_text or "unauthorized" in raw_text.lower()
        else "internal_error"
    )
    message = "The commerce tool rejected the request."
    return {"code": code, "message": message, "details": None}


class MCPToolClient:
    """Remote MCP client using the official Python SDK over Streamable HTTP."""

    def __init__(
        self,
        *,
        url: str,
        token: str,
        transport: Any | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.url = url
        self.token = token
        self.transport = transport
        self.timeout_seconds = timeout_seconds
        self._http_client: httpx2.AsyncClient | None = None
        self._stream_cm: Any = None
        self._session_cm: Any = None
        self.session: ClientSession | None = None
        self.available_tools: list[str] = []

    async def __aenter__(self) -> MCPToolClient:
        try:
            if self.transport is not None:
                self._http_client = httpx2.AsyncClient(
                    transport=self.transport,
                    base_url="http://testserver",
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=self.timeout_seconds,
                )
            else:
                self._http_client = httpx2.AsyncClient(
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=self.timeout_seconds,
                )
            self._stream_cm = streamable_http_client(self.url, http_client=self._http_client)
            streams = await self._stream_cm.__aenter__()
            read_stream, write_stream = streams[0], streams[1]
            self._session_cm = ClientSession(read_stream, write_stream)
            self.session = await self._session_cm.__aenter__()
            await self.session.initialize()
            tool_list = await self.session.list_tools()
            self.available_tools = [tool.name for tool in tool_list.tools]
            missing = EXPECTED_TOOLS - set(self.available_tools)
            if missing:
                raise MCPConnectionError(f"MCP server is missing required tools: {sorted(missing)}")
            return self
        except Exception as exc:
            await self.__aexit__(None, None, None)
            if isinstance(exc, MCPConnectionError):
                raise
            raise MCPConnectionError(
                "Could not connect to the MCP server with the current user token."
            ) from exc

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._session_cm is not None:
            try:
                await self._session_cm.__aexit__(exc_type, exc, tb)
            finally:
                self._session_cm = None
        if self._stream_cm is not None:
            try:
                await self._stream_cm.__aexit__(exc_type, exc, tb)
            finally:
                self._stream_cm = None
        if self._http_client is not None:
            try:
                await self._http_client.aclose()
            finally:
                self._http_client = None
        self.session = None

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> ToolCallOutcome:
        if name not in EXPECTED_TOOLS:
            return ToolCallOutcome(
                ok=False,
                tool=name,
                data=None,
                error={"code": "invalid_input", "message": "Unsupported MCP tool", "details": None},
            )
        if self.session is None:
            raise MCPConnectionError("MCP client is not connected.")
        try:
            result = await self.session.call_tool(name, arguments or {})
        except Exception as exc:
            raise MCPConnectionError(
                "The MCP tool call failed because the server connection was interrupted."
            ) from exc
        raw_text = ""
        if getattr(result, "content", None):
            raw_text = " ".join(
                str(getattr(part, "text", ""))
                for part in result.content
                if getattr(part, "text", None)
            )
        if bool(getattr(result, "is_error", False)):
            return ToolCallOutcome(
                ok=False,
                tool=name,
                data=None,
                error=parse_tool_error(raw_text),
                raw_text=raw_text,
            )
        data = getattr(result, "structured_content", None)
        if data is None:
            try:
                data = json.loads(raw_text) if raw_text else {}
            except json.JSONDecodeError:
                data = {"text": raw_text}
        if not isinstance(data, dict):
            data = {"value": data}
        return ToolCallOutcome(
            ok=True, tool=name, data=copy.deepcopy(data), error=None, raw_text=raw_text
        )
