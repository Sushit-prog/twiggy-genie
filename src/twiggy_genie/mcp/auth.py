from __future__ import annotations

import uuid

from mcp.server.auth.provider import AccessToken, TokenVerifier

from twiggy_genie.commerce.auth_tokens import verify_bearer_token
from twiggy_genie.commerce.errors import AuthError


class TwiggyTokenVerifier(TokenVerifier):
    """Validates existing Twiggy bearer tokens for MCP HTTP requests."""

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token:
            return None
        try:
            user_id: uuid.UUID = verify_bearer_token(token)
        except AuthError:
            return None
        subject = str(user_id)
        return AccessToken(token=token, client_id=subject, scopes=[], subject=subject)


def authenticated_user_id(access_token: AccessToken | None) -> uuid.UUID:
    if access_token is None or not access_token.subject:
        raise AuthError("missing bearer token")
    try:
        return uuid.UUID(access_token.subject)
    except (TypeError, ValueError) as exc:
        raise AuthError("invalid bearer token") from exc
