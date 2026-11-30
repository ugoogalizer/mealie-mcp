"""Small async client for the parts of the Mealie API (tested against v3.31) this server needs.

Every call is made as the dedicated, non-admin Mealie user whose API token the pod holds.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError


class MealieError(ToolError):
    """An anticipated failure; as a ToolError its message reaches the model (other exceptions don't)."""


class Mealie:
    def __init__(self, base_url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=httpx.Timeout(30.0),
            transport=transport,
        )
        self._self: dict[str, Any] | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            resp = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise MealieError(f"Mealie unreachable: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            detail = resp.text[:500]
            raise MealieError(f"Mealie {method} {path} returned {resp.status_code}: {detail}")
        if not resp.content:
            return None
        return resp.json()

    async def me(self) -> dict[str, Any]:
        """The Mealie user this server acts as (cached): its id and group slug are used below."""
        if self._self is None:
            self._self = await self._request("GET", "/api/users/self")
        return self._self

    async def search(self, query: str, limit: int) -> list[dict[str, Any]]:
        data = await self._request(
            "GET", "/api/recipes", params={"search": query, "page": 1, "perPage": limit}
        )
        return data.get("items", [])

    async def get(self, slug: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/recipes/{slug}")

    async def create(self, name: str) -> str:
        slug = await self._request("POST", "/api/recipes", json={"name": name})
        return str(slug)

    async def patch(self, slug: str, fields: dict[str, Any]) -> dict[str, Any]:
        return await self._request("PATCH", f"/api/recipes/{slug}", json=fields)

    async def duplicate(self, slug: str, name: str | None) -> dict[str, Any]:
        return await self._request("POST", f"/api/recipes/{slug}/duplicate", json={"name": name})

    async def timeline(self, recipe_id: str, subject: str, message: str) -> None:
        """Add an info entry to the recipe's timeline (shown on the recipe page in Mealie)."""
        await self._request(
            "POST",
            "/api/recipes/timeline/events",
            json={
                "recipeId": recipe_id,
                "subject": subject,
                "eventType": "info",
                "eventMessage": message,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def tag(self, name: str) -> dict[str, Any]:
        """Return the existing tag with this name (case-insensitive), creating it if missing."""
        data = await self._request(
            "GET", "/api/organizers/tags", params={"search": name, "page": 1, "perPage": 50}
        )
        for tag in data.get("items", []):
            if tag["name"].casefold() == name.casefold():
                return tag
        return await self._request("POST", "/api/organizers/tags", json={"name": name})
