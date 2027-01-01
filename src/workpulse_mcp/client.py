"""Async HTTP client for WorkPulse REST API."""

import asyncio
import logging
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Errors raised before any bytes of the request leave this machine.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

_MAY_HAVE_SAVED = "The record may have been saved; check WorkPulse before creating it again."


class APIError(Exception):
    """API request error with optional status code and details."""

    def __init__(self, message: str, status_code: int | None = None, details: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.details = details or {}


class WorkPulseClient:
    """HTTP client for WorkPulse REST API with retry and bearer auth."""

    def __init__(self, base_url: str, timeout: float = 30.0, max_retries: int = 3):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self._access_token: str | None = None
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        logger.info(f"WorkPulse client initialized with base_url: {self.base_url}")

    async def close(self):
        await self._client.aclose()

    def set_auth_token(self, token: str):
        self._access_token = token

    def clear_auth_token(self):
        self._access_token = None

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        return headers

    def _url(self, endpoint: str) -> str:
        return f"{self.base_url}/{endpoint.lstrip('/')}"

    async def _request(self, method: str, url: str, *, retry: bool = True, **kwargs) -> httpx.Response:
        """Send a request with backoff.

        With ``retry=False`` the request is only re-sent if it never reached the
        server, so a create can't be applied twice.
        """
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                start = time.monotonic()
                response = await self._client.request(method, url, **kwargs)
                elapsed = time.monotonic() - start
                logger.debug(f"{method} {url} -> {response.status_code} ({elapsed:.2f}s)")

                if response.status_code >= 500 and retry and attempt < self.max_retries - 1:
                    backoff = 2 ** attempt
                    logger.warning(f"Server error {response.status_code}, retrying in {backoff}s")
                    await asyncio.sleep(backoff)
                    continue

                return response

            except (httpx.NetworkError, httpx.TimeoutException) as e:
                last_exc = e
                if not retry and not isinstance(e, _NEVER_SENT):
                    raise APIError(f"Network error: {e!r}. {_MAY_HAVE_SAVED}") from e
                if attempt < self.max_retries - 1:
                    backoff = 2 ** attempt
                    logger.warning(f"Network error: {e}, retrying in {backoff}s")
                    await asyncio.sleep(backoff)
                else:
                    raise APIError(f"Network error after {self.max_retries} attempts: {e}") from e

        raise APIError(f"Request failed after {self.max_retries} attempts") from last_exc

    def _raise_for_error(self, response: httpx.Response, note: str = ""):
        if response.status_code < 400:
            return
        try:
            data = response.json()
            message = data.get("message", response.text)
        except Exception:
            message = response.text or f"HTTP {response.status_code}"
        if note:
            message = f"{message} {note}"
        raise APIError(message, status_code=response.status_code)

    def _json(self, response: httpx.Response, note: str = "") -> Any:
        """Parse a successful reply. A page from a proxy or login screen is an APIError."""
        try:
            return response.json()
        except ValueError as e:
            message = f"WorkPulse sent a reply that is not JSON (HTTP {response.status_code})."
            if note:
                message = f"{message} {note}"
            raise APIError(message, status_code=response.status_code) from e

    async def get(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
        url = self._url(endpoint)
        response = await self._request("GET", url, headers=self._headers(), params=params)
        self._raise_for_error(response)
        if response.status_code == 204:
            return None
        return self._json(response)

    async def post(self, endpoint: str, body: dict[str, Any] | None = None, *, retry: bool = False) -> Any:
        """POST. Pass ``retry=True`` only for calls that are safe to repeat (auth)."""
        url = self._url(endpoint)
        response = await self._request("POST", url, retry=retry, headers=self._headers(), json=body)
        unsure = not retry and response.status_code >= 500
        self._raise_for_error(response, note=_MAY_HAVE_SAVED if unsure else "")
        if response.status_code == 204:
            return None
        return self._json(response, note="" if retry else _MAY_HAVE_SAVED)

    async def put(self, endpoint: str, body: dict[str, Any] | None = None) -> Any:
        url = self._url(endpoint)
        response = await self._request("PUT", url, headers=self._headers(), json=body)
        self._raise_for_error(response)
        if response.status_code == 204:
            return None
        return self._json(response)

    async def delete(self, endpoint: str) -> Any:
        url = self._url(endpoint)
        response = await self._request("DELETE", url, headers=self._headers())
        self._raise_for_error(response)
        if response.status_code == 204:
            return None
        return self._json(response)
