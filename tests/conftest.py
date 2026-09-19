"""Shared fixtures for the WorkPulse MCP test suite."""

import json
import time

import pytest


@pytest.fixture
def rsa_keypair():
    """Generate a throwaway RSA key and the JWKS document that publishes it."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": "test-key-1", "use": "sig", "alg": "RS256"})
    return {"private_pem": private_pem, "kid": "test-key-1", "jwks": {"keys": [jwk]}}


@pytest.fixture
def make_jwt(rsa_keypair):
    """Factory that signs a JWT with the test key. Override any claim via kwargs."""
    import jwt

    def _make(**overrides):
        now = int(time.time())
        claims = {
            "iss": "https://auth.example.com",
            "aud": "http://127.0.0.1:8888/mcp",
            "sub": "user-42",
            "client_id": "claude-desktop",
            "scope": "workpulse:read workpulse:write",
            "iat": now,
            "exp": now + 600,
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, rsa_keypair["private_pem"], algorithm="RS256", headers={"kid": rsa_keypair["kid"]})

    return _make
