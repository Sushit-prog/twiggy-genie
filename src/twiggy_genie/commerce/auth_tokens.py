from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
import uuid
from typing import Any

from twiggy_genie.commerce.errors import AuthError
from twiggy_genie.config import get_auth_secret, get_auth_token_ttl_seconds

_VERSION = "v1"


def _sign(payload: str, secret: str) -> str:
    digest = hmac.new(secret.encode(), f"{_VERSION}.{payload}".encode(), hashlib.sha256)
    return base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode("ascii")


def issue_bearer_token(
    user_id: uuid.UUID,
    secret: str | None = None,
    *,
    ttl_seconds: int | None = None,
) -> str:
    active_secret = secret if secret is not None else get_auth_secret()
    ttl = get_auth_token_ttl_seconds(ttl_seconds)
    issued_at = int(time.time())
    payload = json.dumps(
        {"uid": str(user_id), "iat": issued_at, "exp": issued_at + ttl, "n": secrets.token_hex(8)},
        separators=(",", ":"),
        sort_keys=True,
    )
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{_VERSION}.{encoded}.{_sign(encoded, active_secret)}"


def verify_bearer_token(token: str, secret: str | None = None) -> uuid.UUID:
    active_secret = secret if secret is not None else get_auth_secret()
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != _VERSION:
        raise AuthError("invalid bearer token")
    _, encoded, signature = parts
    expected = _sign(encoded, active_secret)
    if not hmac.compare_digest(signature, expected):
        raise AuthError("invalid bearer token")
    try:
        padding = "=" * (-len(encoded) % 4)
        payload: dict[str, Any] = json.loads(
            base64.urlsafe_b64decode(encoded + padding).decode("utf-8")
        )
        user_id = uuid.UUID(str(payload["uid"]))
        expires_at = int(payload["exp"])
        issued_at = int(payload["iat"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, binascii.Error) as exc:
        raise AuthError("invalid bearer token") from exc
    now = time.time()
    if expires_at <= now or issued_at > now + 60:
        raise AuthError("bearer token expired")
    return user_id
