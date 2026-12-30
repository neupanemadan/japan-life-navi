"""Test tokens: a local RSA key, its JWKS, and signed JWTs shaped like Keycloak's."""

import time
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.auth.deps import Authenticator
from app.auth.tokens import Principal, TokenVerifier

ISSUER = "http://localhost:8180/realms/jln"
AUDIENCE = "japan-life-navi-api"
KID = "test-key-1"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk(key: rsa.RSAPrivateKey = PRIVATE_KEY, kid: str = KID) -> dict[str, Any]:
    public = RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**public, "kid": kid, "use": "sig", "alg": "RS256"}


def token(
    sub: str = "alice",
    scope: str = "read plan",
    roles: tuple[str, ...] = (),
    *,
    key: rsa.RSAPrivateKey = PRIVATE_KEY,
    kid: str | None = KID,
    algorithm: str = "RS256",
    **claims: Any,
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": sub,
        "azp": "jln-web",
        "scope": scope,
        "realm_access": {"roles": list(roles)},
        "iat": now,
        "exp": now + 300,
        **claims,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    headers = {"kid": kid} if kid else {}
    signing_key: Any = key if algorithm == "RS256" else "a-shared-secret-of-32-bytes-long!"
    return jwt.encode(payload, signing_key, algorithm=algorithm, headers=headers)


class FakeJwks:
    """A JWKS endpoint: counts fetches, can rotate keys or go down."""

    def __init__(self, *keys: dict[str, Any]) -> None:
        self.keys = list(keys) or [jwk()]
        self.calls = 0
        self.down = False

    async def __call__(self) -> dict[str, Any]:
        from app.auth.tokens import JwksUnavailableError

        self.calls += 1
        if self.down:
            raise JwksUnavailableError("connection refused")
        return {"keys": self.keys}


def verifier(jwks: FakeJwks | None = None) -> TokenVerifier:
    return TokenVerifier(jwks or FakeJwks(), ISSUER, AUDIENCE)


def authenticator(jwks: FakeJwks | None = None) -> Authenticator:
    return Authenticator(verifier(jwks))


def bearer(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


__all__ = ["Principal"]
