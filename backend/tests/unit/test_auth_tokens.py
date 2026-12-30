"""Token checks (ADR-014): signature, issuer, audience, expiry and the JWKS cache."""

import time

import pytest

from app.auth.tokens import InvalidTokenError, JwksUnavailableError
from tests.auth import OTHER_KEY, FakeJwks, jwk, token, verifier


async def test_valid_token_gives_principal() -> None:
    p = await verifier().verify(token("alice", "read plan admin", ("admin",)))
    assert p.subject == "alice" and p.client_id == "jln-web"
    assert p.scopes == {"read", "plan", "admin"} and p.roles == {"admin"}


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"exp": int(time.time()) - 120}, "expired"),
        ({"aud": "some-other-api"}, "InvalidAudience"),
        ({"iss": "http://evil.example/realms/jln"}, "InvalidIssuer"),
        ({"sub": None}, "MissingRequiredClaim"),
        ({"iat": None}, "MissingRequiredClaim"),
    ],
)
async def test_rejected_claims(claims: dict[str, object], reason: str) -> None:
    with pytest.raises(InvalidTokenError, match=reason):
        await verifier().verify(token(**claims))  # type: ignore[arg-type]


async def test_small_clock_skew_is_allowed() -> None:
    p = await verifier().verify(token(exp=int(time.time()) - 10))
    assert p.subject == "alice"


async def test_signed_by_another_key_is_rejected() -> None:
    with pytest.raises(InvalidTokenError, match="InvalidSignature"):
        await verifier().verify(token(key=OTHER_KEY))


@pytest.mark.parametrize("bad", ["", "not-a-jwt", "a.b.c"])
async def test_malformed(bad: str) -> None:
    with pytest.raises(InvalidTokenError, match="malformed"):
        await verifier().verify(bad)


async def test_hs256_and_missing_kid_are_refused() -> None:
    with pytest.raises(InvalidTokenError, match="algorithm"):
        await verifier().verify(token(algorithm="HS256"))
    with pytest.raises(InvalidTokenError, match="algorithm"):
        await verifier().verify(token(kid=None))


async def test_unsigned_token_is_refused() -> None:
    import base64
    import json

    def part(d: dict[str, str]) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    unsigned = f"{part({'alg': 'none', 'kid': 'test-key-1'})}.{part({'sub': 'x'})}."
    with pytest.raises(InvalidTokenError, match="algorithm"):
        await verifier().verify(unsigned)


async def test_jwks_is_cached() -> None:
    jwks = FakeJwks()
    v = verifier(jwks)
    for _ in range(3):
        await v.verify(token())
    assert jwks.calls == 1


async def test_key_rotation_refetches_but_not_too_often(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("app.auth.tokens._clock", lambda: clock[0])
    jwks = FakeJwks()
    v = verifier(jwks)
    await v.verify(token())
    # A token from a new key just after a fetch: no refetch (at most every 30 s).
    with pytest.raises(InvalidTokenError, match="unknown signing key"):
        await v.verify(token(key=OTHER_KEY, kid="new-key"))
    assert jwks.calls == 1
    # The issuer rotated; 31 s later the new key is fetched.
    jwks.keys.append(jwk(OTHER_KEY, "new-key"))
    clock[0] += 31
    assert (await v.verify(token(key=OTHER_KEY, kid="new-key"))).subject == "alice"
    assert jwks.calls == 2
    # After the TTL the keys are fetched again even for a known kid.
    clock[0] += 601
    await v.verify(token())
    assert jwks.calls == 3


async def test_keys_for_other_uses_are_ignored() -> None:
    enc = {**jwk(), "use": "enc"}
    with pytest.raises(InvalidTokenError, match="unknown signing key"):
        await verifier(FakeJwks(enc)).verify(token())


async def test_jwks_down() -> None:
    jwks = FakeJwks()
    jwks.down = True
    with pytest.raises(JwksUnavailableError):
        await verifier(jwks).verify(token())
