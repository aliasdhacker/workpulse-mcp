"""Bearer-token authentication for the HTTP transports (Streamable HTTP / SSE).

This module protects the MCP endpoint itself. It is unrelated to
``workpulse_mcp.auth``, which handles the server's *outbound* login to the
WorkPulse REST API. The two credential domains never mix:

* The MCP client (Claude Desktop, Claude Code, a custom agent) presents an
  OAuth bearer token to *this* server.
* This server holds the WorkPulse username/password in environment variables
  and exchanges them for a WorkPulse JWT. The MCP client never sees them.

Three verifier implementations plug into the ``mcp`` SDK's ``TokenVerifier``
protocol, so the SDK's own ``BearerAuthBackend`` / ``RequireAuthMiddleware``
enforce them and publish RFC 9728 protected-resource metadata:

``StaticTokenVerifier``
    Development mode. Accepts exactly one pre-shared token from
    ``MCP_BEARER_TOKEN`` (constant-time comparison).

``JWTTokenVerifier``
    Production mode. Validates a signed JWT locally using the authorization
    server's JWKS (discovered from ``MCP_OAUTH_ISSUER`` or given explicitly via
    ``MCP_OAUTH_JWKS_URL``), checking signature, ``iss``, ``aud``, ``exp``.

``IntrospectionTokenVerifier``
    Production mode for opaque tokens. Calls the authorization server's
    RFC 7662 introspection endpoint (``MCP_OAUTH_INTROSPECTION_URL``) with
    optional client credentials.

Mode selection is done by :func:`build_auth_from_env`.
"""

from __future__ import annotations

import hmac
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings

logger = logging.getLogger(__name__)

AUTH_MODES = ("static", "jwt", "introspection", "none")


class AuthConfigError(RuntimeError):
    """Raised when the HTTP auth environment is missing or inconsistent."""


def _split_scopes(value: str | None) -> list[str]:
    if not value:
        return []
    # Accept either space- or comma-separated scope lists.
    return [s for s in value.replace(",", " ").split() if s]


def _scopes_from_claims(claims: Mapping[str, Any]) -> list[str]:
    scope = claims.get("scope")
    if isinstance(scope, str):
        return _split_scopes(scope)
    scp = claims.get("scp") or claims.get("scopes")
    if isinstance(scp, list):
        return [str(s) for s in scp]
    if isinstance(scp, str):
        return _split_scopes(scp)
    return []


def _audience_matches(aud: Any, expected: str) -> bool:
    """RFC 7519 ``aud`` may be a string or a list of strings."""
    if aud is None:
        return False
    if isinstance(aud, str):
        return _urls_equal(aud, expected)
    if isinstance(aud, (list, tuple)):
        return any(isinstance(a, str) and _urls_equal(a, expected) for a in aud)
    return False


def _urls_equal(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


# --------------------------------------------------------------------------- #
# Verifiers
# --------------------------------------------------------------------------- #


class StaticTokenVerifier:
    """Accepts a single pre-shared bearer token. For local development only."""

    def __init__(self, token: str, resource: str, scopes: list[str] | None = None, client_id: str = "static-client"):
        if not token or len(token) < 16:
            raise AuthConfigError("MCP_BEARER_TOKEN must be at least 16 characters")
        self._token = token
        self._resource = resource
        self._scopes = list(scopes or [])
        self._client_id = client_id

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or not hmac.compare_digest(token.encode(), self._token.encode()):
            return None
        return AccessToken(
            token=token,
            client_id=self._client_id,
            scopes=self._scopes,
            resource=self._resource,
            subject=self._client_id,
        )


class JWTTokenVerifier:
    """Validates RS256/ES256-style JWTs against the issuer's JWKS.

    The JWKS URL is either given explicitly or discovered from the issuer's
    ``/.well-known/oauth-authorization-server`` (RFC 8414) or
    ``/.well-known/openid-configuration`` document on first use. Keys are
    cached by ``PyJWKClient`` (with a bounded lifetime) so a key rotation is
    picked up without a restart.
    """

    def __init__(
        self,
        issuer: str,
        audience: str,
        jwks_url: str | None = None,
        algorithms: list[str] | None = None,
        leeway: int = 30,
        http_timeout: float = 10.0,
    ):
        self.issuer = issuer.rstrip("/")
        self.audience = audience
        self._jwks_url = jwks_url
        self._algorithms = algorithms or ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256"]
        self._leeway = leeway
        self._http_timeout = http_timeout
        self._jwk_client: Any = None

    async def _discover_jwks_url(self) -> str:
        if self._jwks_url:
            return self._jwks_url
        candidates = [
            f"{self.issuer}/.well-known/oauth-authorization-server",
            f"{self.issuer}/.well-known/openid-configuration",
        ]
        async with httpx.AsyncClient(timeout=self._http_timeout) as client:
            for url in candidates:
                try:
                    resp = await client.get(url)
                except httpx.HTTPError as e:
                    logger.debug("Discovery %s failed: %s", url, e)
                    continue
                if resp.status_code != 200:
                    continue
                try:
                    jwks_uri = resp.json().get("jwks_uri")
                except ValueError:
                    continue
                if jwks_uri:
                    self._jwks_url = jwks_uri
                    logger.info("Discovered JWKS URL %s via %s", jwks_uri, url)
                    return jwks_uri
        raise AuthConfigError(
            f"Could not discover jwks_uri from {self.issuer}; set MCP_OAUTH_JWKS_URL explicitly"
        )

    async def _get_jwk_client(self) -> Any:
        if self._jwk_client is None:
            import jwt  # PyJWT, imported lazily so stdio-only installs never need it at import time

            jwks_url = await self._discover_jwks_url()
            self._jwk_client = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=300, timeout=self._http_timeout)
        return self._jwk_client

    async def verify_token(self, token: str) -> AccessToken | None:
        import jwt
        from jwt.exceptions import PyJWTError

        if not token:
            return None
        try:
            jwk_client = await self._get_jwk_client()
            signing_key = jwk_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=self._algorithms,
                issuer=self.issuer,
                audience=self.audience,
                leeway=self._leeway,
                options={"require": ["exp", "iss", "aud"]},
            )
        except AuthConfigError:
            raise
        except PyJWTError as e:
            logger.info("Rejected JWT: %s", e)
            return None
        except Exception as e:  # network or key-fetch failure: fail closed
            logger.warning("JWT verification error: %s", e)
            return None

        # PyJWT already enforced iss/aud/exp; surface them for the SDK middleware.
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or claims.get("azp") or claims.get("sub") or "unknown"),
            scopes=_scopes_from_claims(claims),
            expires_at=int(claims["exp"]) if claims.get("exp") is not None else None,
            resource=self.audience,
            subject=str(claims["sub"]) if claims.get("sub") is not None else None,
            claims=dict(claims),
        )


class IntrospectionTokenVerifier:
    """Validates opaque tokens via RFC 7662 token introspection."""

    def __init__(
        self,
        introspection_url: str,
        audience: str,
        client_id: str | None = None,
        client_secret: str | None = None,
        http_timeout: float = 10.0,
    ):
        self.introspection_url = introspection_url
        self.audience = audience
        self._client_id = client_id
        self._client_secret = client_secret
        self._http_timeout = http_timeout

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token:
            return None
        auth = (self._client_id, self._client_secret) if self._client_id and self._client_secret else None
        try:
            async with httpx.AsyncClient(timeout=self._http_timeout) as client:
                resp = await client.post(
                    self.introspection_url,
                    data={"token": token, "token_type_hint": "access_token"},
                    auth=auth,
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as e:
            logger.warning("Introspection request failed: %s", e)
            return None
        if resp.status_code != 200:
            logger.warning("Introspection returned HTTP %s", resp.status_code)
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        if not data.get("active"):
            return None

        exp = data.get("exp")
        if exp is not None and int(exp) < int(time.time()):
            return None
        if not _audience_matches(data.get("aud"), self.audience):
            logger.info("Rejected token: aud %r does not match %s", data.get("aud"), self.audience)
            return None

        return AccessToken(
            token=token,
            client_id=str(data.get("client_id") or data.get("sub") or "unknown"),
            scopes=_scopes_from_claims(data),
            expires_at=int(exp) if exp is not None else None,
            resource=self.audience,
            subject=str(data["sub"]) if data.get("sub") is not None else None,
            claims=dict(data),
        )


# --------------------------------------------------------------------------- #
# Environment-driven factory
# --------------------------------------------------------------------------- #


@dataclass
class HttpAuthConfig:
    mode: str
    token_verifier: TokenVerifier | None
    auth_settings: AuthSettings | None

    @property
    def enabled(self) -> bool:
        return self.token_verifier is not None


def _default_resource_url(env: Mapping[str, str]) -> str:
    host = env.get("MCP_HOST", "127.0.0.1")
    if host in ("0.0.0.0", "::", "[::]"):
        host = "localhost"
    port = env.get("MCP_PORT", "8888")
    path = env.get("MCP_PATH", "/mcp")
    return f"http://{host}:{port}{path}"


def build_auth_from_env(env: Mapping[str, str] | None = None) -> HttpAuthConfig:
    """Build the HTTP auth configuration from environment variables.

    Variables:
        MCP_AUTH_MODE            static | jwt | introspection | none
                                 (auto-detected if unset: static when MCP_BEARER_TOKEN is set,
                                 introspection when MCP_OAUTH_INTROSPECTION_URL is set,
                                 jwt when MCP_OAUTH_ISSUER is set; otherwise an error)
        MCP_RESOURCE_URL         Public URL of this MCP endpoint, used as the OAuth resource
                                 identifier / expected audience. Default http://<host>:<port>/mcp
        MCP_OAUTH_ISSUER         Authorization server issuer URL (jwt / introspection)
        MCP_OAUTH_AUDIENCE       Expected `aud` claim. Default: MCP_RESOURCE_URL
        MCP_OAUTH_JWKS_URL       Explicit JWKS URL (jwt). Default: discovered from issuer
        MCP_OAUTH_ALGORITHMS     Comma-separated allowed JWT algorithms (jwt)
        MCP_OAUTH_INTROSPECTION_URL   RFC 7662 endpoint (introspection)
        MCP_OAUTH_CLIENT_ID / MCP_OAUTH_CLIENT_SECRET   Credentials for the introspection call
        MCP_OAUTH_REQUIRED_SCOPES     Scopes every token must carry (space/comma separated)
        MCP_BEARER_TOKEN         Pre-shared token (static mode, development only)

    Raises:
        AuthConfigError: if the configuration is incomplete. The server refuses to
        expose an unauthenticated HTTP endpoint unless MCP_AUTH_MODE=none is set
        explicitly (fail closed).
    """
    env = os.environ if env is None else env

    resource_url = env.get("MCP_RESOURCE_URL") or _default_resource_url(env)
    audience = env.get("MCP_OAUTH_AUDIENCE") or resource_url
    required_scopes = _split_scopes(env.get("MCP_OAUTH_REQUIRED_SCOPES"))
    issuer = env.get("MCP_OAUTH_ISSUER")

    mode = (env.get("MCP_AUTH_MODE") or "").strip().lower()
    if not mode:
        if env.get("MCP_BEARER_TOKEN"):
            mode = "static"
        elif env.get("MCP_OAUTH_INTROSPECTION_URL"):
            mode = "introspection"
        elif issuer:
            mode = "jwt"
        else:
            raise AuthConfigError(
                "HTTP transport requires authentication. Set MCP_BEARER_TOKEN (dev), "
                "MCP_OAUTH_ISSUER (JWT), MCP_OAUTH_INTROSPECTION_URL (introspection), "
                "or MCP_AUTH_MODE=none to explicitly disable auth."
            )
    if mode not in AUTH_MODES:
        raise AuthConfigError(f"MCP_AUTH_MODE must be one of {', '.join(AUTH_MODES)}; got {mode!r}")

    if mode == "none":
        logger.warning("MCP_AUTH_MODE=none: HTTP endpoint is UNAUTHENTICATED. Do not expose it publicly.")
        return HttpAuthConfig(mode="none", token_verifier=None, auth_settings=None)

    verifier: TokenVerifier
    if mode == "static":
        token = env.get("MCP_BEARER_TOKEN", "")
        verifier = StaticTokenVerifier(token, resource=resource_url, scopes=required_scopes)
        # There is no real authorization server in static mode; advertise the
        # resource itself as issuer so the metadata document is still well-formed.
        issuer_for_metadata = issuer or resource_url
    elif mode == "jwt":
        if not issuer:
            raise AuthConfigError("MCP_AUTH_MODE=jwt requires MCP_OAUTH_ISSUER")
        algs = _split_scopes(env.get("MCP_OAUTH_ALGORITHMS")) or None
        verifier = JWTTokenVerifier(
            issuer=issuer,
            audience=audience,
            jwks_url=env.get("MCP_OAUTH_JWKS_URL") or None,
            algorithms=algs,
        )
        issuer_for_metadata = issuer
    else:  # introspection
        url = env.get("MCP_OAUTH_INTROSPECTION_URL")
        if not url:
            raise AuthConfigError("MCP_AUTH_MODE=introspection requires MCP_OAUTH_INTROSPECTION_URL")
        if not issuer:
            raise AuthConfigError("MCP_AUTH_MODE=introspection requires MCP_OAUTH_ISSUER (for metadata)")
        verifier = IntrospectionTokenVerifier(
            introspection_url=url,
            audience=audience,
            client_id=env.get("MCP_OAUTH_CLIENT_ID") or None,
            client_secret=env.get("MCP_OAUTH_CLIENT_SECRET") or None,
        )
        issuer_for_metadata = issuer

    # Pass plain strings: AuthSettings preserves an empty path (no trailing slash),
    # which RFC 8414 issuer comparison depends on. Pre-building AnyHttpUrl would
    # normalise "https://issuer" to "https://issuer/".
    settings = AuthSettings(
        issuer_url=issuer_for_metadata,  # type: ignore[arg-type]
        resource_server_url=resource_url,  # type: ignore[arg-type]
        required_scopes=required_scopes or None,
        # Every verifier above sets AccessToken.resource to the audience it checked,
        # so let the SDK middleware double-check it against resource_server_url.
        validate_token_resource=_urls_equal(audience, resource_url),
    )
    logger.info("HTTP auth mode=%s resource=%s issuer=%s", mode, resource_url, issuer_for_metadata)
    return HttpAuthConfig(mode=mode, token_verifier=verifier, auth_settings=settings)
