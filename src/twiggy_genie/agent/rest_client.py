from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class RestOutcome:
    ok: bool
    data: dict[str, Any] | None
    error: dict[str, Any] | None
    status_code: int


class RestClient:
    """Calls existing REST cart/lifecycle endpoints that have no MCP tool equivalent."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        transport: Any | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.transport = transport
        self.timeout_seconds = timeout_seconds

    def _client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "headers": {"Authorization": f"Bearer {self.token}"},
            "timeout": self.timeout_seconds,
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.AsyncClient(**kwargs)

    async def _request(
        self, method: str, path: str, *, json_body: dict[str, Any] | None = None
    ) -> RestOutcome:
        try:
            async with self._client() as client:
                response = await client.request(method, path, json=json_body)
        except httpx.HTTPError:
            return RestOutcome(
                ok=False,
                data=None,
                error={
                    "code": "service_unavailable",
                    "message": "The commerce API is unavailable.",
                },
                status_code=0,
            )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            if isinstance(payload, dict) and "code" in payload:
                error = {
                    "code": str(payload.get("code")),
                    "message": str(payload.get("message") or "Request failed"),
                    "details": payload.get("details"),
                }
            else:
                error = {"code": "http_error", "message": "Request failed", "details": None}
            return RestOutcome(ok=False, data=None, error=error, status_code=response.status_code)
        return RestOutcome(
            ok=True,
            data=payload if isinstance(payload, dict) else {},
            error=None,
            status_code=response.status_code,
        )

    async def update_cart_item(self, item_id: str, quantity: int) -> RestOutcome:
        return await self._request(
            "PATCH", f"/api/cart/items/{item_id}", json_body={"quantity": quantity}
        )

    async def remove_cart_item(self, item_id: str) -> RestOutcome:
        return await self._request("DELETE", f"/api/cart/items/{item_id}")

    async def clear_cart(self) -> RestOutcome:
        return await self._request("DELETE", "/api/cart")

    async def advance_order(self, order_id: str, status: str) -> RestOutcome:
        return await self._request(
            "POST", f"/api/orders/{order_id}/advance", json_body={"status": status}
        )
