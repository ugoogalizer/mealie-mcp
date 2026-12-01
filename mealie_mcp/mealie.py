"""Small async client for the parts of the Mealie API (tested against v3.31) this server needs.

Every call is made as the dedicated, non-admin Mealie user whose API token the server holds.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

CACHE_SECONDS = 300  # foods and units change rarely; our own creates and renames invalidate it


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
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            resp = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise MealieError(f"Mealie unreachable: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise MealieError(f"Mealie {method} {path} returned {resp.status_code}: {resp.text[:500]}")
        return resp

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = await self._send(method, path, **kwargs)
        return resp.json() if resp.content else None

    # --- user, recipes ------------------------------------------------------------------------

    async def me(self) -> dict[str, Any]:
        """The Mealie user this server acts as (cached): its id and group slug are used below."""
        if self._self is None:
            self._self = await self._request("GET", "/api/users/self")
        return self._self

    async def search(self, query: str, limit: int) -> list[dict[str, Any]]:
        data = await self._request("GET", "/api/recipes", params={"search": query, "page": 1, "perPage": limit})
        return data.get("items", [])

    async def get(self, slug: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/recipes/{slug}")

    async def create(self, name: str) -> str:
        return str(await self._request("POST", "/api/recipes", json={"name": name}))

    async def patch(self, slug: str, fields: dict[str, Any]) -> dict[str, Any]:
        return await self._request("PATCH", f"/api/recipes/{slug}", json=fields)

    async def duplicate(self, slug: str, name: str | None) -> dict[str, Any]:
        return await self._request("POST", f"/api/recipes/{slug}/duplicate", json={"name": name})

    async def tag(self, name: str) -> dict[str, Any]:
        """Return the existing tag with this name (case-insensitive), creating it if missing."""
        data = await self._request("GET", "/api/organizers/tags", params={"search": name, "page": 1, "perPage": 50})
        for tag in data.get("items", []):
            if tag["name"].casefold() == name.casefold():
                return tag
        self._cache.pop("/api/organizers/tags", None)
        return await self._request("POST", "/api/organizers/tags", json={"name": name})

    # --- images -------------------------------------------------------------------------------

    async def recipe_image(self, recipe_id: str) -> bytes | None:
        """The recipe's current photo (Mealie stores it as original.webp), or None."""
        try:
            resp = await self._send("GET", f"/api/media/recipes/{recipe_id}/images/original.webp")
        except MealieError:
            return None
        return resp.content or None

    async def scrape_image(self, slug: str, url: str) -> None:
        """Mealie downloads the image at url and makes it the recipe's photo."""
        await self._request("POST", f"/api/recipes/{slug}/image", json={"url": url})

    async def read_page(self, url: str) -> Any:
        """Mealie's recipe importer reads the page (from Mealie, which has internet access) without saving."""
        return await self._request("POST", "/api/recipes/test-scrape-url", json={"url": url, "useOpenAI": False})

    async def upload_image(self, slug: str, data: bytes) -> None:
        await self._request(
            "PUT", f"/api/recipes/{slug}/image",
            files={"image": ("original.webp", data, "image/webp")}, data={"extension": "webp"},
        )

    async def delete_image(self, slug: str) -> None:
        """Used only by undo, to go back to "no photo"; the removed photo is kept on the timeline first."""
        await self._request("DELETE", f"/api/recipes/{slug}/image")

    async def upload_asset(self, slug: str, name: str, extension: str, data: bytes) -> dict[str, Any]:
        """Mealie stores the file as <slugified name>.<extension> (overwriting one of that name) and appends it to
        the recipe's asset list."""
        return await self._request(
            "POST", f"/api/recipes/{slug}/assets",
            files={"file": (f"upload.{extension}", data, "application/octet-stream")},
            data={"name": name, "icon": "mdi-file-image", "extension": extension},
        )

    # --- timeline -----------------------------------------------------------------------------

    async def timeline(self, recipe_id: str, subject: str, message: str) -> dict[str, Any]:
        """Add an info entry to the recipe's timeline (shown on the recipe page in Mealie)."""
        return await self._request(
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

    async def timeline_event(self, event_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/recipes/timeline/events/{event_id}")

    async def timeline_events(self, recipe_id: str, slug: str, limit: int) -> list[dict[str, Any]]:
        """Newest first. Tries a filter on the recipe id, then the one Mealie's own web page uses (by slug)."""
        params = {"page": 1, "perPage": limit, "orderBy": "timestamp", "orderDirection": "desc"}
        try:
            data = await self._request(
                "GET", "/api/recipes/timeline/events", params={**params, "queryFilter": f'recipeId="{recipe_id}"'}
            )
        except MealieError:
            data = await self._request(
                "GET", "/api/recipes/timeline/events", params={**params, "queryFilter": f'recipe.slug="{slug}"'}
            )
        return [e for e in data.get("items", []) if str(e.get("recipeId")) == str(recipe_id)]

    async def set_timeline_image(self, event_id: str, data: bytes) -> None:
        await self._request(
            "PUT", f"/api/recipes/timeline/events/{event_id}/image",
            files={"image": ("original.webp", data, "image/webp")}, data={"extension": "webp"},
        )

    async def timeline_image(self, recipe_id: str, event_id: str) -> bytes | None:
        try:
            resp = await self._send("GET", f"/api/media/recipes/{recipe_id}/images/timeline/{event_id}/original.webp")
        except MealieError:
            return None
        return resp.content or None

    # --- foods and units ----------------------------------------------------------------------

    async def _all(self, path: str) -> list[dict[str, Any]]:
        hit = self._cache.get(path)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
        data = await self._request("GET", path, params={"page": 1, "perPage": -1})
        items = data.get("items", [])
        self._cache[path] = (time.monotonic(), items)
        return items

    async def foods(self) -> list[dict[str, Any]]:
        return await self._all("/api/foods")

    async def units(self) -> list[dict[str, Any]]:
        return await self._all("/api/units")

    async def create_food(self, body: dict[str, Any]) -> dict[str, Any]:
        self._cache.pop("/api/foods", None)
        return await self._request("POST", "/api/foods", json=body)

    async def update_food(self, food_id: str, body: dict[str, Any]) -> dict[str, Any]:
        self._cache.pop("/api/foods", None)
        return await self._request("PUT", f"/api/foods/{food_id}", json=body)

    async def categories(self) -> list[dict[str, Any]]:
        return await self._all("/api/organizers/categories")

    async def create_category(self, name: str) -> dict[str, Any]:
        self._cache.pop("/api/organizers/categories", None)
        return await self._request("POST", "/api/organizers/categories", json={"name": name})

    async def tags(self) -> list[dict[str, Any]]:
        return await self._all("/api/organizers/tags")

    async def rename_organizer(self, kind: str, item_id: str, name: str) -> dict[str, Any]:
        """Rename a category or tag (kind "categories" / "tags"); recipes refer to it by id, so they all follow."""
        self._cache.pop(f"/api/organizers/{kind}", None)
        return await self._request("PUT", f"/api/organizers/{kind}/{item_id}", json={"name": name})

    async def tools(self) -> list[dict[str, Any]]:
        """Kitchen tools (Mealie's "tools": equipment such as a slow cooker); shared by the group."""
        return await self._all("/api/organizers/tools")

    async def save_tool(self, tool_id: str | None, name: str, households: list[str]) -> dict[str, Any]:
        """Create (tool_id None) or update a kitchen tool. households: slugs of the households that have it on
        hand; Mealie replaces the whole list, so pass the current one when only renaming."""
        self._cache.pop("/api/organizers/tools", None)
        body = {"name": name, "householdsWithTool": households}
        if tool_id is None:
            return await self._request("POST", "/api/organizers/tools", json=body)
        return await self._request("PUT", f"/api/organizers/tools/{tool_id}", json=body)

    async def create_unit(self, body: dict[str, Any]) -> dict[str, Any]:
        self._cache.pop("/api/units", None)
        return await self._request("POST", "/api/units", json=body)
