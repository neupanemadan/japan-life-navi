"""Access tokens: JWTs signed by the identity provider, checked against its JWKS (ADR-014).

Checked: signature (RS256 only, key by `kid`), issuer, audience, expiry, issued-at, subject.
The JWKS is cached and fetched again when a token names an unknown key (at most every 30 s).
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

ALGORITHMS = ["RS256"]
JWKS_TTL_SECONDS = 600.0
JWKS_REFETCH_SECONDS = 30.0
LEEWAY_SECONDS = 30

JwksFetcher = Callable[[], Awaitable[dict[str, Any]]]


def _clock() -> float:  # patched in tests
    return time.monotonic()


@dataclass(frozen=True)
class Principal:
    subject: str  # the user id (`sub`)
    client_id: str  # the app that holds the token (`azp`)
    scopes: frozenset[str]
    roles: frozenset[str]  # realm roles
    expires_at: int | None = None  # `exp`, seconds since the epoch


class InvalidTokenError(Exception):
    """The token is malformed, expired, for someone else, or not signed by the issuer."""


class JwksUnavailableError(Exception):
    """The issuer's keys could not be loaded."""


def http_jwks(client: httpx.AsyncClient, url: str) -> JwksFetcher:
    async def fetch() -> dict[str, Any]:
        try:
            response = await client.get(url)
            response.raise_for_status()
            data: dict[str, Any] = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise JwksUnavailableError(str(exc)) from exc
        return data

    return fetch


class TokenVerifier:
    def __init__(self, fetch_jwks: JwksFetcher, issuer: str, audience: str) -> None:
        self._fetch = fetch_jwks
        self._issuer = issuer
        self._audience = audience
        self._keys: dict[str, jwt.PyJWK] = {}
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()

    async def _load(self) -> None:
        data = await self._fetch()
        keys = {}
        for raw in data.get("keys", []):
            if raw.get("use", "sig") != "sig" or raw.get("alg", "RS256") not in ALGORITHMS:
                continue
            try:
                keys[raw["kid"]] = jwt.PyJWK(raw)
            except (KeyError, jwt.PyJWKError):
                continue
        self._keys = keys
        self._loaded_at = _clock()

    async def _key(self, kid: str) -> jwt.PyJWK:
        age = _clock() - self._loaded_at
        if kid not in self._keys or age > JWKS_TTL_SECONDS:
            async with self._lock:
                age = _clock() - self._loaded_at
                stale = age > JWKS_TTL_SECONDS
                if stale or (kid not in self._keys and age > JWKS_REFETCH_SECONDS):
                    await self._load()
        key = self._keys.get(kid)
        if key is None:
            raise InvalidTokenError("unknown signing key")
        return key

    async def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidTokenError("malformed token") from exc
        if header.get("alg") not in ALGORITHMS or not isinstance(header.get("kid"), str):
            raise InvalidTokenError("unsupported token algorithm")
        key = await self._key(header["kid"])
        try:
            claims = jwt.decode(
                token,
                key=key.key,
                algorithms=ALGORITHMS,
                audience=self._audience,
                issuer=self._issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise InvalidTokenError("token expired") from exc
        except jwt.PyJWTError as exc:
            raise InvalidTokenError(f"invalid token: {type(exc).__name__}") from exc
        roles = (claims.get("realm_access") or {}).get("roles") or []
        return Principal(
            subject=str(claims["sub"]),
            client_id=str(claims.get("azp") or claims.get("client_id") or "unknown"),
            scopes=frozenset(str(claims.get("scope", "")).split()),
            roles=frozenset(str(r) for r in roles),
            expires_at=int(claims["exp"]),
        )
