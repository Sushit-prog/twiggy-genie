from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from twiggy_genie.config import (
    get_active_confirmation_key_id,
    get_confirmation_peppers,
    get_confirmation_ttl_seconds,
)
from twiggy_genie.services.errors import ConfigurationError, ConfirmationInvalidError

_TOKEN_PATTERN = re.compile(
    r"^v1\.([A-Za-z0-9_-]{1,64})\.([0-9a-fA-F-]{36})\.([A-Za-z0-9_-]{43})$"
)
_NONCE_BYTES = 32


class ConfirmationKeyProvider(Protocol):
    def active_key_id(self) -> str: ...

    def pepper_for(self, key_id: str) -> str: ...


@dataclass(frozen=True)
class EnvConfirmationKeyProvider:
    peppers: dict[str, str]
    active_key: str

    @classmethod
    def from_env(cls) -> EnvConfirmationKeyProvider:
        peppers = get_confirmation_peppers()
        active_key = get_active_confirmation_key_id(peppers)
        return cls(peppers=peppers, active_key=active_key)

    def active_key_id(self) -> str:
        return self.active_key

    def pepper_for(self, key_id: str) -> str:
        return self.peppers[key_id]


@dataclass(frozen=True)
class ParsedToken:
    confirmation_id: uuid.UUID
    key_id: str
    token_hash: str
    nonce: bytes


@dataclass(frozen=True)
class IssuedToken:
    raw_token: str
    token_hash: str
    key_id: str
    expires_at: datetime


def get_key_provider(provider: ConfirmationKeyProvider | None = None) -> ConfirmationKeyProvider:
    return provider if provider is not None else EnvConfirmationKeyProvider.from_env()


def derive_token_hash(raw_token: str, key_id: str, provider: ConfirmationKeyProvider) -> str:
    try:
        pepper = provider.pepper_for(key_id)
    except KeyError as exc:
        raise ConfirmationInvalidError("P2: invalid confirmation token") from exc
    return hmac.new(
        pepper.encode("utf-8"), raw_token.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def parse_token(raw_token: str, provider: ConfirmationKeyProvider) -> ParsedToken:
    match = _TOKEN_PATTERN.match(raw_token)
    if match is None:
        raise ConfirmationInvalidError("P2: invalid token format")
    key_id, confirmation_text, encoded_nonce = match.groups()
    token_hash = derive_token_hash(raw_token, key_id, provider)
    try:
        confirmation_id = uuid.UUID(confirmation_text)
        nonce = base64.urlsafe_b64decode(encoded_nonce + "=")
    except (ValueError, binascii.Error) as exc:
        raise ConfirmationInvalidError("P2: invalid token format") from exc
    if len(nonce) != _NONCE_BYTES:
        raise ConfirmationInvalidError("P2: invalid token format")
    return ParsedToken(
        confirmation_id=confirmation_id,
        key_id=key_id,
        token_hash=token_hash,
        nonce=nonce,
    )


def parse_confirmation_identifier(
    confirmation_id: str,
    provider: ConfirmationKeyProvider | None = None,
    confirmation_token: str | None = None,
) -> ParsedToken:
    if confirmation_token is not None and confirmation_token != confirmation_id:
        raise ConfirmationInvalidError("P2: invalid confirmation token")
    return parse_token(confirmation_id, get_key_provider(provider))


def issue_token(
    confirmation_id: uuid.UUID,
    provider: ConfirmationKeyProvider | None = None,
    ttl_seconds: int | str | None = None,
) -> IssuedToken:
    active_provider = get_key_provider(provider)
    try:
        ttl = get_confirmation_ttl_seconds(ttl_seconds)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(str(exc)) from exc
    key_id = active_provider.active_key_id()
    try:
        pepper = active_provider.pepper_for(key_id)
    except KeyError as exc:
        raise ConfigurationError("P2: active confirmation key is not configured") from exc
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id):
        raise ConfigurationError("P2: confirmation key id is invalid")
    if len(pepper.encode("utf-8")) < 32:
        raise ConfigurationError("P2: confirmation pepper is too short")
    nonce = base64.urlsafe_b64encode(secrets.token_bytes(_NONCE_BYTES))
    nonce_text = nonce.rstrip(b"=").decode("ascii")
    raw_token = f"v1.{key_id}.{confirmation_id}.{nonce_text}"
    token_hash = derive_token_hash(raw_token, key_id, active_provider)
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
    return IssuedToken(
        raw_token=raw_token, token_hash=token_hash, key_id=key_id, expires_at=expires_at
    )
