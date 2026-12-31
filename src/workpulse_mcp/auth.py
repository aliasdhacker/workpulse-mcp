"""JWT authentication manager for WorkPulse API."""

import logging
from datetime import datetime, timedelta, timezone

from .client import WorkPulseClient, APIError

logger = logging.getLogger(__name__)


class AuthError(Exception):
    pass


class AuthManager:
    """Manages JWT login, token refresh, and automatic re-auth."""

    def __init__(self, client: WorkPulseClient):
        self.client = client
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at: datetime | None = None
        self._username: str | None = None
        self._password: str | None = None

    def is_authenticated(self) -> bool:
        return self._access_token is not None

    def is_token_expired(self) -> bool:
        if not self._expires_at:
            return True
        return datetime.now(timezone.utc) >= (self._expires_at - timedelta(seconds=30))

    async def login(self, username: str, password: str):
        """Login and store tokens. Saves credentials for re-login on refresh failure."""
        self._username = username
        self._password = password
        try:
            response = await self.client.post("/api/auth/login", body={
                "username": username,
                "password": password,
            }, retry=True)
            self._store_tokens(response)
            logger.info(f"Authenticated as {username}")
        except APIError as e:
            raise AuthError(f"Login failed: {e}") from e

    async def ensure_authenticated(self):
        """Refresh token if expired. Call before each API request."""
        if not self.is_authenticated():
            if self._username and self._password:
                await self.login(self._username, self._password)
            else:
                raise AuthError("Not authenticated and no credentials available")
            return

        if self.is_token_expired():
            await self._refresh()

    async def _refresh(self):
        """Attempt token refresh. Falls back to full re-login on failure."""
        if not self._refresh_token:
            if self._username and self._password:
                await self.login(self._username, self._password)
            else:
                raise AuthError("No refresh token and no credentials for re-login")
            return

        try:
            response = await self.client.post("/api/auth/refresh", body={
                "refresh_token": self._refresh_token,
            }, retry=True)
            self._store_tokens(response)
            logger.info("Token refreshed")
        except APIError:
            logger.warning("Token refresh failed, attempting full re-login")
            if self._username and self._password:
                await self.login(self._username, self._password)
            else:
                raise AuthError("Token refresh failed and no credentials for re-login")

    def _store_tokens(self, response: dict):
        access_token = (
            response.get("access_token")
            or response.get("accessToken")
            or response.get("token")
        )
        refresh_token = response.get("refresh_token") or response.get("refreshToken")

        if not access_token:
            raise AuthError("No access token in response")

        self._access_token = access_token
        if refresh_token:
            self._refresh_token = refresh_token

        # Parse expiry
        expires_in = response.get("expires_in") or response.get("expiresIn")
        expires_at_str = response.get("expiresAt")
        if expires_at_str:
            try:
                self._expires_at = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                self._expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        elif expires_in:
            self._expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        else:
            self._expires_at = datetime.now(timezone.utc) + timedelta(hours=1)

        self.client.set_auth_token(access_token)
