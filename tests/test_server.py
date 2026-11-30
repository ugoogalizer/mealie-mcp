"""Offline tests: a fake Mealie (httpx.MockTransport) and a locally signed Access JWT."""

from __future__ import annotations

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from mealie_mcp.access import AccessJWTMiddleware
from mealie_mcp.mealie import Mealie
from mealie_mcp.server import Recipes, build_server

ME = {"id": "u-claude", "groupSlug": "home"}


class FakeMealie:
    def __init__(self):
        self.recipes = {
            "lasagne": {"id": "r-lasagne", "slug": "lasagne", "name": "Lasagne", "userId": "u-human", "tags": [],
                        "updatedAt": "2026-11-01T10:00:00",
                        "recipeIngredient": [{"display": "500 g mince"}], "recipeInstructions": [{"text": "Bake"}]},
        }
        self.tags = [{"id": "t1", "name": "Dinner", "slug": "dinner"}]
        self.calls: list[tuple[str, str, object]] = []
        self.timeline_fails = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path, method = request.url.path, request.method
        self.calls.append((method, path, body))
        if path == "/api/users/self":
            return httpx.Response(200, json=ME)
        if path == "/api/recipes" and method == "POST":
            slug = body["name"].lower().replace(" ", "-")
            self.recipes[slug] = {"id": f"r-{slug}", "slug": slug, "name": body["name"], "userId": ME["id"],
                                  "updatedAt": "2026-11-30T09:00:00"}
            return httpx.Response(201, json=slug)
        if path == "/api/recipes" and method == "GET":
            return httpx.Response(200, json={"items": list(self.recipes.values())})
        if path == "/api/organizers/tags" and method == "GET":
            return httpx.Response(200, json={"items": self.tags})
        if path == "/api/organizers/tags" and method == "POST":
            tag = {"id": f"t{len(self.tags) + 1}", "name": body["name"], "slug": body["name"].lower()}
            self.tags.append(tag)
            return httpx.Response(201, json=tag)
        if path == "/api/recipes/timeline/events" and method == "POST":
            if self.timeline_fails:
                return httpx.Response(403, json={"detail": "forbidden"})
            return httpx.Response(201, json={"id": "e1", **body})
        if path.endswith("/duplicate"):
            src = self.recipes[path.split("/")[3]]
            slug = body["name"].lower().replace(" ", "-")
            self.recipes[slug] = {**src, "slug": slug, "name": body["name"], "userId": ME["id"]}
            return httpx.Response(201, json=self.recipes[slug])
        if path.startswith("/api/recipes/"):
            slug = path.split("/")[3]
            if slug not in self.recipes:
                return httpx.Response(404, json={"detail": "not found"})
            if method == "PATCH":
                self.recipes[slug].update(body)
                self.recipes[slug]["updatedAt"] = f"2026-11-30T10:00:{len(self.calls):02d}"
            return httpx.Response(200, json=self.recipes[slug])
        return httpx.Response(404)


@pytest.fixture
def fake():
    return FakeMealie()


@pytest.fixture
def server(fake):
    mealie = Mealie("http://mealie", "tok", transport=httpx.MockTransport(fake))
    return build_server(Recipes(mealie, "https://mealie.example"))


async def call(server, name, args):
    result = await server.call_tool(name, args)
    return result


def payload(result):
    """Return the structured tool output regardless of the SDK's exact return shape."""
    if isinstance(result, tuple):
        result = result[1]
    if hasattr(result, "structured_content"):
        result = result.structured_content
    if isinstance(result, dict) and set(result) == {"result"}:
        result = result["result"]
    return result


async def test_tool_list_has_no_delete(server):
    names = {t.name for t in await server.list_tools()}
    assert names == {"search_recipes", "get_recipe", "create_recipe", "copy_recipe", "update_recipe"}


async def test_create_recipe_builds_patch(server, fake):
    out = payload(await call(server, "create_recipe", {
        "name": "Pancakes", "ingredients": ["1 cup flour", " ", "1 egg"], "instructions": ["Mix", "Fry"],
        "servings": 4, "prep_minutes": 10, "tags": ["dinner", "Breakfast"],
        "notes": [{"title": "Tip", "text": "Rest the batter"}],
    }))
    patch = [c for c in fake.calls if c[0] == "PATCH"][-1][2]
    assert patch["recipeIngredient"] == [
        {"note": "1 cup flour", "display": "1 cup flour", "originalText": "1 cup flour"},
        {"note": "1 egg", "display": "1 egg", "originalText": "1 egg"},
    ]
    assert [s["text"] for s in patch["recipeInstructions"]] == ["Mix", "Fry"]
    assert patch["prepTime"] == "10 minutes" and patch["prepTimeSeconds"] == 600
    assert [t["name"] for t in patch["tags"]] == ["Dinner", "Breakfast"]  # existing tag reused, new one created
    assert out["url"] == "https://mealie.example/g/home/r/pancakes"
    assert out["created_by_me"] is True


async def test_update_in_place_with_timeline(server, fake):
    current = payload(await call(server, "get_recipe", {"slug": "lasagne"}))
    assert current["version"] == "2026-11-01T10:00:00" and current["created_by_me"] is False
    out = payload(await call(server, "update_recipe", {
        "slug": "lasagne", "version": current["version"], "change_summary": "Swapped cream for oat cream",
        "ingredients": ["500 g mince", "oat cream"],
    }))
    assert out["slug"] == "lasagne" and out["ingredients"] == ["500 g mince", "oat cream"]
    patch = [c for c in fake.calls if c[0] == "PATCH"][-1][2]
    assert set(patch) == {"recipeIngredient"}  # only the fields given
    event = [c for c in fake.calls if c[1] == "/api/recipes/timeline/events"][-1][2]
    assert event["recipeId"] == "r-lasagne" and event["eventType"] == "info"
    assert event["subject"] == "Changed by Claude" and event["eventMessage"] == "Swapped cream for oat cream"
    assert "timeline_warning" not in out


async def test_update_refused_when_recipe_changed_since_read(server, fake):
    with pytest.raises(Exception, match="changed since you read it"):
        await call(server, "update_recipe", {
            "slug": "lasagne", "version": "2026-10-01T00:00:00", "change_summary": "x", "description": "x",
        })
    assert not [c for c in fake.calls if c[0] == "PATCH"]


async def test_update_needs_a_field(server, fake):
    with pytest.raises(Exception, match="Nothing to change"):
        await call(server, "update_recipe", {"slug": "lasagne", "version": "2026-11-01T10:00:00", "change_summary": "x"})


async def test_update_saved_even_if_timeline_fails(server, fake):
    fake.timeline_fails = True
    out = payload(await call(server, "update_recipe", {
        "slug": "lasagne", "version": "2026-11-01T10:00:00", "change_summary": "x", "description": "Rich",
    }))
    assert fake.recipes["lasagne"]["description"] == "Rich"
    assert "timeline entry failed" in out["timeline_warning"]


async def test_copy_leaves_original(server, fake):
    copy = payload(await call(server, "copy_recipe", {"slug": "lasagne", "new_name": "Lasagne dairy free"}))
    assert copy["slug"] == "lasagne-dairy-free" and copy["created_by_me"] is True
    assert fake.recipes["lasagne"]["name"] == "Lasagne"


# --- Access JWT middleware -------------------------------------------------------------------

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class StubJWKS:
    def get_signing_key_from_jwt(self, token):
        class K:
            key = KEY.public_key()
        return K()


def token(**over):
    claims = {"aud": "aud1", "iss": "https://team.cloudflareaccess.com", "email": "me@example.com",
              "iat": int(time.time()), "exp": int(time.time()) + 300, **over}
    return jwt.encode(claims, KEY, algorithm="RS256")


async def ok_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.fixture
def client():
    mw = AccessJWTMiddleware(ok_app, team_domain="team.cloudflareaccess.com", audience="aud1",
                             allowed_emails={"Me@Example.com"}, jwks_client=StubJWKS())
    return TestClient(mw)


@pytest.mark.parametrize("headers,status", [
    ({}, 403),
    ({"Cf-Access-Jwt-Assertion": "garbage"}, 403),
    ({"Cf-Access-Jwt-Assertion": token(aud="other")}, 403),
    ({"Cf-Access-Jwt-Assertion": token(exp=int(time.time()) - 10)}, 403),
    ({"Cf-Access-Jwt-Assertion": token(email="intruder@example.com")}, 403),
    ({"Cf-Access-Jwt-Assertion": token()}, 200),
])
def test_access_jwt(client, headers, status):
    assert client.post("/mcp", headers=headers).status_code == status


def test_healthz_is_open(client):
    assert client.get("/healthz").status_code == 200
