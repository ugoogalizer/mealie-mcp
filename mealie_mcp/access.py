"""ASGI middleware: accept only requests that Cloudflare Access has authenticated.

Cloudflare Access (Managed OAuth) authenticates the MCP client and forwards a signed JWT in the
`Cf-Access-Jwt-Assertion` header. Cloudflare's docs require the origin to validate it, so a request
that reaches the pod some other way (another pod, a misrouted tunnel hostname) is rejected.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

import anyio.to_thread
import jwt

log = logging.getLogger(__name__)

Scope = dict[str, Any]
ASGIApp = Callable[[Scope, Callable[..., Awaitable[Any]], Callable[..., Awaitable[Any]]], Awaitable[None]]

HEADER = b"cf-access-jwt-assertion"


class AccessJWTMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        team_domain: str,
        audience: str,
        allowed_emails: set[str],
        open_paths: frozenset[str] = frozenset({"/healthz"}),
        jwks_client: jwt.PyJWKClient | None = None,
    ):
        self.app = app
        self.issuer = f"https://{team_domain}"
        self.audience = audience
        self.allowed_emails = {e.casefold() for e in allowed_emails}
        self.open_paths = open_paths
        self.jwks = jwks_client or jwt.PyJWKClient(f"{self.issuer}/cdn-cgi/access/certs", cache_keys=True)

    def _verify(self, token: str) -> dict[str, Any]:
        key = self.jwks.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=self.audience,
            issuer=self.issuer,
            options={"require": ["exp", "iat", "aud", "iss"]},
        )

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] in self.open_paths:
            await self.app(scope, receive, send)
            return
        token = dict(scope.get("headers") or []).get(HEADER)
        if not token:
            await _deny(send, "missing Access assertion")
            return
        try:
            claims = await anyio.to_thread.run_sync(self._verify, token.decode("ascii"))
        except Exception as exc:  # any failure to verify is a denial
            log.warning("Access JWT rejected: %s", exc.__class__.__name__)
            await _deny(send, "invalid Access assertion")
            return
        email = str(claims.get("email", "")).casefold()
        if self.allowed_emails and email not in self.allowed_emails:
            log.warning("Access JWT for a non-allowed identity rejected")
            await _deny(send, "identity not allowed")
            return
        await self.app(scope, receive, send)


async def _deny(send: Any, reason: str) -> None:
    body = f"forbidden: {reason}\n".encode()
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})
