"""Signierte Test-JWTs im Format der EVE-SSO-Access-Tokens (eigener Schlüssel, nur für Tests)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

CLIENT_ID = "test-client-id"
ISSUER = "https://login.eveonline.com"


def make_jwks_and_signer() -> tuple[dict[str, Any], Callable[..., str]]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "test", "alg": "RS256", "use": "sig"})
    jwks = {"keys": [jwk], "SkipUnresolvedJsonWebKeys": True}

    def sign(
        character_id: int,
        name: str,
        *,
        scopes: list[str] | str | None = None,
        aud: list[str] | None = None,
        iss: str = ISSUER,
        exp_in: int = 1200,
        iat_in: int = 0,
        kid: str = "test",
    ) -> str:
        now = int(time.time())
        claims = {
            "scp": scopes if scopes is not None else ["publicData"],
            "jti": "test-jti",
            "kid": kid,
            "sub": f"CHARACTER:EVE:{character_id}",
            "azp": CLIENT_ID,
            "tenant": "tranquility",
            "tier": "live",
            "region": "world",
            "aud": aud if aud is not None else [CLIENT_ID, "EVE Online"],
            "name": name,
            "owner": "test-owner-hash",
            "exp": now + exp_in,
            "iat": now + iat_in,
            "iss": iss,
        }
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})

    return jwks, sign
