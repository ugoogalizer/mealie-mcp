"""Offline tests: a fake Mealie (httpx.MockTransport) and a locally signed Access JWT."""

from __future__ import annotations

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

import re

from mealie_mcp.access import AccessJWTMiddleware
from mealie_mcp.mealie import Mealie
from mealie_mcp.server import Recipes, build_server

ME = {"id": "u-claude", "groupSlug": "home", "householdSlug": "family"}
OLD_PHOTO, NEW_PHOTO = b"old-webp", b"new-webp"


class FakeMealie:
    def __init__(self):
        self.recipes = {
            "lasagne": {
                "id": "r-lasagne", "slug": "lasagne", "name": "Lasagne", "userId": "u-human", "tags": [],
                "updatedAt": "2026-11-01T10:00:00", "image": "abc",
                "recipeCategory": [{"id": "c5", "name": "Pasta", "slug": "pasta"}],
                "recipeIngredient": [
                    {"referenceId": "i-mince", "quantity": 500, "unit": {"id": "un-g", "name": "gram"},
                     "food": {"id": "f-mince", "name": "beef mince"}, "note": "", "display": "500 gram beef mince"},
                    {"referenceId": "i-cream", "quantity": 1, "unit": {"id": "un-cup", "name": "cup"},
                     "food": {"id": "f-cream", "name": "cream"}, "note": "", "display": "1 cup cream"},
                ],
                "recipeInstructions": [{"text": "Brown the mince", "ingredientReferences": [{"referenceId": "i-mince"}]},
                                       {"text": "Add cream", "ingredientReferences": [{"referenceId": "i-cream"}]}],
            },
        }
        self.photos = {"r-lasagne": OLD_PHOTO}
        self.tags = [{"id": "t1", "name": "Dinner", "slug": "dinner"}]
        self.tools = [
            {"id": "k1", "name": "Slow Cooker", "slug": "slow-cooker", "householdsWithTool": ["family", "granny"], "recipeCount": 3},
            {"id": "k2", "name": "Ice Cream Maker", "slug": "ice-cream-maker", "householdsWithTool": ["granny"]},
        ]
        self.categories = [{"id": f"c{n}", "name": c, "slug": c.lower().replace(" ", "-")} for n, c in
                           enumerate(["Breakfast", "Desserts", "Dinner", "Low FODMAP", "Lunch", "Pasta"])]
        self.foods = [
            {"id": "f-mince", "name": "beef mince", "aliases": [{"name": "ground beef"}]},
            {"id": "f-cream", "name": "cream", "aliases": []},
            {"id": "f-cilantro", "name": "cilantro", "pluralName": None, "aliases": [], "labelId": None},
            {"id": "f-oil", "name": "olive oil", "aliases": []},
        ]
        self.units = [
            {"id": "un-g", "name": "gram", "abbreviation": "g", "aliases": []},
            {"id": "un-cup", "name": "cup", "pluralName": "cups", "aliases": []},
            {"id": "un-tbsp", "name": "tablespoon", "abbreviation": "tbsp", "aliases": []},
        ]
        self.events: dict[str, dict] = {}
        self.event_photos: dict[str, bytes] = {}
        self.calls: list[tuple[str, str, object]] = []
        self.timeline_fails = False
        self.image_put_fails = False
        self.asset_files: dict[tuple[str, str], bytes] = {}
        self.reject_id_filter = False
        self.ticks = 0

    def _touch(self, slug):
        self.ticks += 1
        self.recipes[slug]["updatedAt"] = f"2026-11-30T10:00:{self.ticks:02d}"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        ctype = request.headers.get("content-type", "")
        body = json.loads(request.content) if request.content and "json" in ctype else None
        self.calls.append((method, path, body))
        if path == "/api/users/self":
            return httpx.Response(200, json=ME)
        if path == "/api/foods":
            if method == "POST":
                food = {"id": f"f-{len(self.foods)}", **body}
                self.foods.append(food)
                return httpx.Response(201, json=food)
            return httpx.Response(200, json={"items": self.foods})
        if path.startswith("/api/foods/") and method == "PUT":
            fid = path.split("/")[3]
            i = next(n for n, f in enumerate(self.foods) if f["id"] == fid)
            self.foods[i] = {**body, "id": fid}
            return httpx.Response(200, json=self.foods[i])
        if path == "/api/units":
            if method == "POST":
                unit = {"id": f"un-{len(self.units)}", **body}
                self.units.append(unit)
                return httpx.Response(201, json=unit)
            return httpx.Response(200, json={"items": self.units})
        if path == "/api/recipes" and method == "POST":
            slug = body["name"].lower().replace(" ", "-")
            self.recipes[slug] = {"id": f"r-{slug}", "slug": slug, "name": body["name"], "userId": ME["id"],
                                  "updatedAt": "2026-11-30T09:00:00"}
            return httpx.Response(201, json=slug)
        if path == "/api/recipes" and method == "GET":
            return httpx.Response(200, json={"items": list(self.recipes.values())})
        if path == "/api/organizers/categories":
            if method == "POST":
                cat = {"id": f"c{len(self.categories)}", "name": body["name"], "slug": body["name"].lower()}
                self.categories.append(cat)
                return httpx.Response(201, json=cat)
            return httpx.Response(200, json={"items": self.categories})
        for kind, items in (("categories", self.categories), ("tags", self.tags)):
            if path.startswith(f"/api/organizers/{kind}/") and method == "PUT":
                item = next(i for i in items if i["id"] == path.rsplit("/", 1)[1])
                item.update(name=body["name"], slug=body["name"].lower().replace(" ", "-"))
                return httpx.Response(200, json=item)
        if path == "/api/organizers/tools":
            if method == "POST":
                tool = {"id": f"k{len(self.tools) + 1}", "slug": body["name"].lower().replace(" ", "-"), **body}
                self.tools.append(tool)
                return httpx.Response(201, json=tool)
            return httpx.Response(200, json={"items": self.tools})
        if path.startswith("/api/organizers/tools/") and method == "PUT":
            tool = next(i for i in self.tools if i["id"] == path.rsplit("/", 1)[1])
            tool.update(body, slug=body["name"].lower().replace(" ", "-"))
            return httpx.Response(200, json=tool)
        if path == "/api/organizers/tags" and method == "GET":
            return httpx.Response(200, json={"items": self.tags})
        if path == "/api/organizers/tags" and method == "POST":
            tag = {"id": f"t{len(self.tags) + 1}", "name": body["name"], "slug": body["name"].lower()}
            self.tags.append(tag)
            return httpx.Response(201, json=tag)
        if path == "/api/recipes/timeline/events":
            if method == "POST":
                if self.timeline_fails:
                    return httpx.Response(403, json={"detail": "forbidden"})
                event = {"id": f"e{len(self.events) + 1}", **body}
                self.events[event["id"]] = event
                return httpx.Response(201, json=event)
            if 'recipeId="' in request.url.params.get("queryFilter", "") and self.reject_id_filter:
                return httpx.Response(400, json={"detail": "invalid filter"})
            items = sorted(self.events.values(), key=lambda e: e["timestamp"], reverse=True)
            return httpx.Response(200, json={"items": items})
        if path.startswith("/api/recipes/timeline/events/"):
            parts = path.split("/")
            if len(parts) == 7 and parts[6] == "image":
                self.event_photos[parts[5]] = _upload(request)
                return httpx.Response(200, json={})
            return httpx.Response(200, json=self.events[parts[5]])
        if path.startswith("/api/media/recipes/"):
            parts = path.split("/")  # /api/media/recipes/<id>/images/(original.webp|timeline/<event>/original.webp)
            data = self.event_photos.get(parts[7]) if parts[6] == "timeline" else self.photos.get(parts[4])
            return httpx.Response(200, content=data) if data else httpx.Response(404)
        if path == "/api/recipes/test-scrape-url":
            if "nophoto" in body["url"]:
                return httpx.Response(200, json={"name": "x", "image": None})
            return httpx.Response(200, json={"url": body["url"], "orgURL": body["url"],
                                             "recipe": {"name": "x", "image": [{"url": "https://cdn.example/a.jpg"}]}})
        if path.endswith("/duplicate"):
            src = self.recipes[path.split("/")[3]]
            slug = body["name"].lower().replace(" ", "-")
            self.recipes[slug] = {**src, "id": f"r-{slug}", "slug": slug, "name": body["name"], "userId": ME["id"]}
            return httpx.Response(201, json=self.recipes[slug])
        if path.endswith("/assets") and method == "POST":
            slug = path.split("/")[3]
            field = lambda k: re.search(rb'name="%s"\r\n\r\n([^\r]*)' % k.encode(), request.content).group(1).decode()
            asset = {"name": field("name"), "icon": field("icon"), "fileName": f"{field('name')}.{field('extension')}"}
            self.asset_files[(self.recipes[slug]["id"], asset["fileName"])] = _upload(request)
            self.recipes[slug].setdefault("assets", []).append(asset)
            self._touch(slug)
            return httpx.Response(200, json=asset)
        if path.endswith("/image") and method == "DELETE":
            slug = path.split("/")[3]
            self.photos.pop(self.recipes[slug]["id"], None)
            self.recipes[slug]["image"] = None
            self._touch(slug)
            return httpx.Response(200, json={})
        if path.endswith("/image") and method == "PUT" and self.image_put_fails:
            return httpx.Response(500, json={"detail": "disk full"})
        if path.endswith("/image"):
            slug = path.split("/")[3]
            rid = self.recipes[slug]["id"]
            self.photos[rid] = NEW_PHOTO if method == "POST" else _upload(request)
            self.recipes[slug]["image"] = "new"
            self._touch(slug)
            return httpx.Response(200, json={})
        if path.startswith("/api/recipes/"):
            slug = path.split("/")[3]
            if slug not in self.recipes:
                return httpx.Response(404, json={"detail": "not found"})
            if method == "PATCH":
                self.recipes[slug].update(body)
                self._touch(slug)
                if "name" in body:  # Mealie re-slugs a renamed recipe
                    new = body["name"].lower().replace(" ", "-")
                    self.recipes[new] = {**self.recipes.pop(slug), "slug": new}
                    slug = new
            return httpx.Response(200, json=self.recipes[slug])
        return httpx.Response(404)


def _upload(request: httpx.Request) -> bytes:
    """The file part of a multipart upload (enough for these tests)."""
    raw = request.content
    for payload in (OLD_PHOTO, NEW_PHOTO):
        if payload in raw:
            return payload
    return b"?"


@pytest.fixture
def fake():
    return FakeMealie()


@pytest.fixture
def guide(tmp_path):
    path = tmp_path / "house-guide.md"
    path.write_text("Categories: the type of dish, singular.\n")
    return path


@pytest.fixture
def server(fake, guide):
    mealie = Mealie("http://mealie", "tok", transport=httpx.MockTransport(fake))
    return build_server(Recipes(mealie, "https://mealie.example", require_category=True), guide)


@pytest.fixture
def plain_server(fake):
    """No house guide, no category requirement: the defaults."""
    mealie = Mealie("http://mealie", "tok", transport=httpx.MockTransport(fake))
    return build_server(Recipes(mealie, "https://mealie.example"))


async def call(server, name, args):
    return await server.call_tool(name, args)


def payload(result):
    """Return the structured tool output regardless of the SDK's exact return shape."""
    if isinstance(result, tuple):
        result = result[1]
    if hasattr(result, "structured_content"):
        result = result.structured_content
    if isinstance(result, dict) and set(result) == {"result"}:
        result = result["result"]
    return result


def patches(fake):
    return [c[2] for c in fake.calls if c[0] == "PATCH"]


def claude_events(fake):
    return [e for e in fake.events.values() if e["subject"] == "Changed by Claude"]


async def test_tool_list_has_no_delete(server):
    names = {t.name for t in await server.list_tools()}
    assert names == {
        "search_recipes", "get_recipe", "match_ingredients", "get_house_guide", "list_categories", "list_tags",
        "list_kitchen_tools", "create_kitchen_tool", "update_kitchen_tool", "get_recipe_history", "rename_category", "rename_tag",
        "add_recipe_photo", "update_recipe_photo", "remove_recipe_photo",
        "find_photo_on_page", "create_recipe", "copy_recipe", "create_category",
        "update_recipe", "set_recipe_image_from_url", "undo_change", "create_food", "update_food", "create_unit",
    }
    assert not [n for n in names if "delete" in n]


async def test_create_structured_recipe_with_step_links(server, fake):
    out = payload(await call(server, "create_recipe", {
        "name": "Pancakes", "categories": ["breakfast", "Dinner"],
        "ingredients": [
            {"quantity": 2, "unit": "Tbsp", "food": "Olive Oil", "note": "extra virgin"},
            {"quantity": 250, "unit": "g", "food": "ground beef", "section": "Filling"},
            "salt, to taste",
        ],
        "instructions": [{"text": "Heat the oil", "ingredients": [1]}, {"text": "Brown it", "ingredients": [2, 1]}],
        "servings": 4, "prep_minutes": 10, "tags": ["dinner", "Breakfast"],
        "notes": [{"title": "Tip", "text": "Rest the batter"}],
    }))
    body = patches(fake)[-1]
    oil, mince, salt = body["recipeIngredient"]
    assert oil["unit"]["id"] == "un-tbsp" and oil["food"]["id"] == "f-oil" and oil["quantity"] == 2
    assert oil["display"] == "2 tablespoon olive oil, extra virgin"
    assert mince["food"]["id"] == "f-mince" and mince["title"] == "Filling"  # matched on alias
    assert salt["food"] is None and salt["note"] == "salt, to taste" and salt["quantity"] is None
    steps = body["recipeInstructions"]
    assert steps[0]["ingredientReferences"] == [{"referenceId": oil["referenceId"]}]
    assert [r["referenceId"] for r in steps[1]["ingredientReferences"]] == [mince["referenceId"], oil["referenceId"]]
    assert body["prepTime"] == "10 minutes"
    assert [t["name"] for t in body["tags"]] == ["Dinner", "Breakfast"]
    assert [c["id"] for c in body["recipeCategory"]] == ["c0", "c2"]  # matched ignoring case
    assert out["categories"] == ["Breakfast", "Dinner"]
    assert out["url"] == "https://mealie.example/g/home/r/pancakes"
    assert out["instructions"][1]["ingredients"] == [2, 1]
    assert out["ingredients"][0]["unit"] == "tablespoon" and out["created_by_me"] is True


async def test_create_refuses_unknown_food_or_unit_and_creates_nothing(server, fake):
    with pytest.raises(Exception, match="units not in Mealie: bunch.*foods not in Mealie: coriander"):
        await call(server, "create_recipe", {
            "name": "Salsa", "categories": ["Dinner"], "ingredients": [{"quantity": 1, "unit": "bunch", "food": "coriander"}],
            "instructions": ["Chop"],
        })
    assert "salsa" not in fake.recipes and not patches(fake)


async def test_create_needs_an_existing_category(server, fake):
    base = {"name": "Chimichurri", "ingredients": ["parsley"], "instructions": ["Chop"]}
    with pytest.raises(Exception, match="requires at least one category"):
        await call(server, "create_recipe", {**base, "categories": []})
    with pytest.raises(Exception, match="requires at least one category"):
        await call(server, "create_recipe", base)
    with pytest.raises(Exception, match="Categories not in Mealie: Sauce. Existing: Breakfast, Desserts"):
        await call(server, "create_recipe", {**base, "categories": ["Sauce"]})
    assert "chimichurri" not in fake.recipes
    assert payload(await call(server, "create_category", {"name": "Sauce"})) == {"created_category": "Sauce"}
    with pytest.raises(Exception, match="already exists"):
        await call(server, "create_category", {"name": "sauce"})
    with pytest.raises(Exception, match="looks like the existing category 'Sauce'.*Ask the user"):
        await call(server, "create_category", {"name": "Sauces"})
    with pytest.raises(Exception, match="looks like the existing category 'Desserts'"):
        await call(server, "create_category", {"name": "Dessert"})
    # The user decides: with their confirmation, a similar category can be created.
    assert payload(await call(server, "create_category", {"name": "Dessert", "user_confirmed_similar": True})) == {
        "created_category": "Dessert"}
    assert "Sauce" in payload(await call(server, "list_categories", {}))
    out = payload(await call(server, "create_recipe", {**base, "categories": ["Sauce"]}))
    assert out["categories"] == ["Sauce"]


async def test_update_categories_and_warn_when_missing(server, fake):
    fake.recipes["lasagne"]["recipeCategory"] = []  # an older recipe without a category
    out = payload(await call(server, "update_recipe", {
        "slug": "lasagne", "version": "2026-11-01T10:00:00", "change_summary": "x", "description": "Rich"}))
    assert any("no category" in w for w in out["warnings"])
    with pytest.raises(Exception, match="requires at least one category"):
        await call(server, "update_recipe", {
            "slug": "lasagne", "version": out["version"], "change_summary": "x", "categories": []})
    out = payload(await call(server, "update_recipe", {
        "slug": "lasagne", "version": out["version"], "change_summary": "Categorised", "categories": ["Pasta", "Dinner"]}))
    assert out["categories"] == ["Pasta", "Dinner"] and "warnings" not in out
    history = payload(await call(server, "get_recipe_history", {"slug": "lasagne"}))
    assert history[0]["replaced"] == {"categories": []}


async def test_rename_category_and_tag(server, fake):
    fake.recipes["lasagne"]["recipeCategory"] = [fake.categories[1]]  # Desserts, by reference
    out = payload(await call(server, "rename_category", {"name": "desserts", "new_name": "Dessert"}))
    assert out["renamed"] and out["was"] == "Desserts" and out["category"] == "Dessert"
    assert "Dessert" in payload(await call(server, "list_categories", {}))  # cache invalidated
    assert payload(await call(server, "get_recipe", {"slug": "lasagne"}))["categories"] == ["Dessert"]
    with pytest.raises(Exception, match="already exists; renaming can't merge"):
        await call(server, "rename_category", {"name": "Lunch", "new_name": "dinner"})
    with pytest.raises(Exception, match="No category named 'Mains'. Existing: Breakfast"):
        await call(server, "rename_category", {"name": "Mains", "new_name": "Main"})
    with pytest.raises(Exception, match="looks like the existing category 'Pasta'"):
        await call(server, "rename_category", {"name": "Lunch", "new_name": "Pastas"})
    assert payload(await call(server, "rename_category", {"name": "Lunch", "new_name": "Pastas",
                                                          "user_confirmed_similar": True}))["renamed"]
    # Changing only the case of its own name is fine.
    assert payload(await call(server, "rename_category", {"name": "Low FODMAP", "new_name": "Low Fodmap"}))["renamed"]

    out = payload(await call(server, "rename_tag", {"name": "dinner", "new_name": "Weeknight"}))
    assert out == {"renamed": True, "was": "Dinner", "tag": "Weeknight",
                   "note": "Every recipe with this tag now shows the new name. To undo, rename it back."}
    assert payload(await call(server, "list_tags", {})) == ["Weeknight"]


async def test_kitchen_tools_list_create_and_update(server, fake):
    assert payload(await call(server, "list_kitchen_tools", {})) == [
        {"name": "Ice Cream Maker", "on_hand": False, "recipes": 0},
        {"name": "Slow Cooker", "on_hand": True, "recipes": 3}]
    out = payload(await call(server, "create_kitchen_tool", {"name": " Stick Blender ", "on_hand": True}))
    assert out == {"created_kitchen_tool": {"name": "Stick Blender", "on_hand": True}}
    assert fake.tools[-1]["householdsWithTool"] == ["family"]
    with pytest.raises(Exception, match="The kitchen tool 'Slow Cooker' already exists"):
        await call(server, "create_kitchen_tool", {"name": "slow cooker"})
    with pytest.raises(Exception, match="looks like the existing kitchen tool 'Stick Blender'"):
        await call(server, "create_kitchen_tool", {"name": "Stick Blenders"})

    # Renaming keeps who has it on hand, including other households.
    out = payload(await call(server, "update_kitchen_tool", {"name": "ice cream maker", "new_name": "Ice-Cream Machine"}))
    assert out["changed"] and out["kitchen_tool"] == {"name": "Ice-Cream Machine", "on_hand": False}
    assert fake.tools[1]["householdsWithTool"] == ["granny"]
    # on_hand only changes this household's entry.
    payload(await call(server, "update_kitchen_tool", {"name": "Ice-Cream Machine", "on_hand": True}))
    assert sorted(fake.tools[1]["householdsWithTool"]) == ["family", "granny"]
    payload(await call(server, "update_kitchen_tool", {"name": "Slow Cooker", "on_hand": False}))
    assert fake.tools[0]["householdsWithTool"] == ["granny"]
    assert payload(await call(server, "update_kitchen_tool", {"name": "Slow Cooker", "on_hand": False}))["changed"] is False
    with pytest.raises(Exception, match="already exists; renaming can't merge"):
        await call(server, "update_kitchen_tool", {"name": "Slow Cooker", "new_name": "stick blender"})
    with pytest.raises(Exception, match="No kitchen tool named 'Wok'"):
        await call(server, "update_kitchen_tool", {"name": "Wok", "on_hand": True})
    with pytest.raises(Exception, match="Give new_name, on_hand or both"):
        await call(server, "update_kitchen_tool", {"name": "Slow Cooker"})


async def test_recipe_kitchen_tools_and_undo_after_a_rename(server, fake):
    with pytest.raises(Exception, match="Kitchen tools not in Mealie: Wok. Existing: Ice Cream Maker, Slow Cooker"):
        await call(server, "create_recipe", {"name": "Stir Fry", "categories": ["Dinner"], "ingredients": ["rice"],
                                             "instructions": ["Fry"], "kitchen_tools": ["Wok"]})
    assert "stir-fry" not in fake.recipes
    out = payload(await call(server, "create_recipe", {"name": "Ragu", "categories": ["Dinner"], "ingredients": ["beef"],
                                                       "instructions": ["Cook slowly"], "kitchen_tools": ["slow cooker"]}))
    assert out["kitchen_tools"] == ["Slow Cooker"]
    # Only id, name and slug go to Mealie (it copies every field given into the tool itself).
    assert patches(fake)[-1]["tools"] == [{"id": "k1", "name": "Slow Cooker", "slug": "slow-cooker"}]

    out = payload(await call(server, "update_recipe", {"slug": "ragu", "version": out["version"], "change_summary": "Oven",
                                                       "kitchen_tools": []}))
    assert out["kitchen_tools"] == []
    history = payload(await call(server, "get_recipe_history", {"slug": "ragu"}))
    assert history[0]["replaced"] == {"kitchen_tools": ["Slow Cooker"]}
    await call(server, "update_kitchen_tool", {"name": "Slow Cooker", "new_name": "Crock Pot"})
    out = payload(await call(server, "undo_change", {"slug": "ragu", "event_id": history[0]["event_id"],
                                                     "version": out["version"]}))
    assert out["kitchen_tools"] == ["Crock Pot"]  # the undo didn't put the old name back
    assert patches(fake)[-1]["tools"] == [{"id": "k1", "name": "Crock Pot", "slug": "crock-pot"}]


async def test_extra_photos_add_update_remove_and_undo(server, fake):
    out = payload(await call(server, "add_recipe_photo", {
        "slug": "lasagne", "image_url": "https://img.example/plated.jpg", "name": "Plated"}))
    plated = fake.recipes["lasagne"]["assets"][0]
    assert plated["name"] == "Plated" and re.fullmatch(r"photo-[0-9a-f]{12}\.webp", plated["fileName"])
    assert fake.asset_files[("r-lasagne", plated["fileName"])] == NEW_PHOTO  # what Mealie downloaded
    assert fake.photos["r-lasagne"] == OLD_PHOTO  # the borrowed main photo was put back
    assert ("POST", "/api/recipes/lasagne/image", {"url": "https://img.example/plated.jpg"}) in fake.calls
    path = f"/api/media/recipes/r-lasagne/assets/{plated['fileName']}"
    assert out["added_photo"] == {"name": "Plated", "url": "https://mealie.example" + path,
                                  "embed": f'<img src="{path}" alt="Plated" width="100%">'}
    assert [p["name"] for p in out["extra_photos"]] == ["Plated"] and "warnings" not in out

    await call(server, "add_recipe_photo", {"slug": "lasagne", "image_url": "https://img.example/step.png", "name": "Layering"})
    out = payload(await call(server, "update_recipe_photo", {
        "slug": "lasagne", "photo": "plated", "new_name": "Served", "image_url": "https://img.example/step.png"}))
    assets = fake.recipes["lasagne"]["assets"]
    assert [a["name"] for a in assets] == ["Served", "Layering"]  # kept its place
    assert assets[0]["fileName"] != plated["fileName"]
    assert ("r-lasagne", plated["fileName"]) in fake.asset_files  # the old file is never overwritten

    with pytest.raises(Exception, match="No extra photos match 'Nope'. This recipe has: 'Served', 'Layering'"):
        await call(server, "remove_recipe_photo", {"slug": "lasagne", "photo": "Nope"})
    out = payload(await call(server, "remove_recipe_photo", {"slug": "lasagne", "photo": "Served"}))
    assert [p["name"] for p in out["extra_photos"]] == ["Layering"]

    history = payload(await call(server, "get_recipe_history", {"slug": "lasagne"}))
    assert history[0]["summary"] == "Removed the photo 'Served'"
    assert history[0]["replaced"] == {"extra_photos": ["Served", "Layering"]}
    recipe = payload(await call(server, "get_recipe", {"slug": "lasagne"}))
    await call(server, "undo_change", {"slug": "lasagne", "event_id": history[0]["event_id"], "version": recipe["version"]})
    assert [a["name"] for a in fake.recipes["lasagne"]["assets"]] == ["Served", "Layering"]
    # Undo the replace: the original "Plated" image comes back.
    recipe = payload(await call(server, "get_recipe", {"slug": "lasagne"}))
    history = payload(await call(server, "get_recipe_history", {"slug": "lasagne"}))
    replace = next(h for h in history if h["summary"].startswith("Renamed and replaced"))
    await call(server, "undo_change", {"slug": "lasagne", "event_id": replace["event_id"], "version": recipe["version"]})
    assert fake.recipes["lasagne"]["assets"][0] == plated
    # Undoing the first add leaves no extra photos.
    recipe = payload(await call(server, "get_recipe", {"slug": "lasagne"}))
    first = payload(await call(server, "get_recipe_history", {"slug": "lasagne", "limit": 20}))[-1]
    assert first["summary"] == "Added the photo 'Plated'" and first["replaced"] == {"extra_photos": []}
    assert fake.photos["r-lasagne"] == OLD_PHOTO


async def test_extra_photo_on_a_recipe_without_main_photo_leaves_none(server, fake):
    fake.recipes["lasagne"]["image"] = None
    fake.photos.pop("r-lasagne")
    await call(server, "add_recipe_photo", {"slug": "lasagne", "image_url": "https://img.example/a.jpg", "name": "A"})
    assert fake.recipes["lasagne"]["image"] is None and "r-lasagne" not in fake.photos
    assert len(fake.recipes["lasagne"]["assets"]) == 1


async def test_extra_photo_when_main_photo_cant_be_put_back(server, fake):
    fake.image_put_fails = True
    out = payload(await call(server, "add_recipe_photo", {"slug": "lasagne", "image_url": "https://img.example/a.jpg", "name": "A"}))
    assert "main photo couldn't be put back" in out["warnings"][0]
    assert len(fake.recipes["lasagne"]["assets"]) == 1  # the extra photo was still added
    history = payload(await call(server, "get_recipe_history", {"slug": "lasagne"}))
    mistake = next(h for h in history if h["summary"].startswith("Main photo changed by mistake"))
    fake.image_put_fails = False
    recipe = payload(await call(server, "get_recipe", {"slug": "lasagne"}))
    await call(server, "undo_change", {"slug": "lasagne", "event_id": mistake["event_id"], "version": recipe["version"]})
    assert fake.photos["r-lasagne"] == OLD_PHOTO


async def test_extra_photo_only_from_web_links(server, fake):
    with pytest.raises(Exception, match="http or https"):
        await call(server, "add_recipe_photo", {"slug": "lasagne", "image_url": "file:///etc/passwd", "name": "x"})
    assert not [c for c in fake.calls if c[0] != "GET"]


async def test_house_guide(server, guide):
    assert server.instructions.endswith("Categories: the type of dish, singular.")
    assert "take precedence" in server.instructions
    assert payload(await call(server, "get_house_guide", {})) == {
        "house_guide": "Categories: the type of dish, singular.", "require_category": True}
    guide.write_text("Tags: main protein and cooking method.")  # edits apply without a restart
    assert payload(await call(server, "get_house_guide", {}))["house_guide"] == "Tags: main protein and cooking method."


async def test_defaults_have_no_guide_and_no_category_requirement(plain_server, fake):
    assert "House guide" not in plain_server.instructions
    assert payload(await call(plain_server, "get_house_guide", {})) == {"house_guide": None, "require_category": False}
    out = payload(await call(plain_server, "create_recipe", {"name": "Toast", "ingredients": ["bread"], "instructions": ["Toast"]}))
    assert out["categories"] == []
    fake.recipes["lasagne"]["recipeCategory"] = []
    out = payload(await call(plain_server, "update_recipe", {
        "slug": "lasagne", "version": "2026-11-01T10:00:00", "change_summary": "x", "description": "Rich"}))
    assert "warnings" not in out


async def test_server_code_has_no_household_conventions():
    """Household conventions belong in the house guide, not in this public code."""
    import mealie_mcp.server as srv
    text = srv.INSTRUCTIONS.casefold()
    for word in ("australia", "coriander", "fodmap", "singular", "tbsp = 20"):
        assert word not in text


async def test_match_ingredients(server):
    out = payload(await call(server, "match_ingredients", {"items": [
        {"food": "ground beef", "unit": "TBSP"}, {"food": "cilantr"}, {"unit": "bunch"},
    ]}))
    assert out[0] == {"food": {"asked": "ground beef", "match": "beef mince"},
                      "unit": {"asked": "TBSP", "match": "tablespoon"}}
    assert out[1]["food"]["match"] is None and "cilantro" in out[1]["food"]["candidates"]
    assert out[2]["unit"]["match"] is None


async def test_update_food_renames_and_keeps_old_name_as_alias(server, fake):
    out = payload(await call(server, "update_food", {"food": "cilantro", "new_name": "coriander"}))
    assert out["food"] == "coriander" and out["aliases"] == ["cilantro"]
    put = [c[2] for c in fake.calls if c[0] == "PUT" and c[1].startswith("/api/foods/")][-1]
    assert set(put) <= {"id", "name", "pluralName", "description", "extras", "labelId", "aliases",
                        "substitutions", "householdsWithIngredientFood"}
    match = payload(await call(server, "match_ingredients", {"items": [{"food": "Cilantro"}]}))
    assert match[0]["food"]["match"] == "coriander"  # cache was invalidated


async def test_create_food_and_unit_refuse_duplicates(server, fake):
    with pytest.raises(Exception, match="already exists as the food 'beef mince'"):
        await call(server, "create_food", {"name": "Ground Beef"})
    with pytest.raises(Exception, match="already exists as the unit 'tablespoon'"):
        await call(server, "create_unit", {"name": "tbsp"})
    out = payload(await call(server, "create_food", {"name": "capsicum", "plural_name": "capsicums"}))
    assert out["created_food"] == "capsicum"
    unit = payload(await call(server, "create_unit", {"name": "bunch", "plural_name": "bunches"}))
    assert unit["created_unit"] == "bunch"


async def test_update_in_place_records_before_and_undo_restores(server, fake):
    current = payload(await call(server, "get_recipe", {"slug": "lasagne"}))
    assert current["version"] == "2026-11-01T10:00:00" and current["instructions"][1]["ingredients"] == [2]
    mince_id = current["ingredients"][0]["id"]
    out = payload(await call(server, "update_recipe", {
        "slug": "lasagne", "version": current["version"], "change_summary": "Oil instead of cream",
        "ingredients": [{"id": mince_id, "quantity": 500, "unit": "g", "food": "beef mince"},
                        {"quantity": 1, "unit": "tbsp", "food": "olive oil"}],
    }))
    assert out["instructions"][0]["ingredients"] == [1]  # kept id, kept link
    assert out["warnings"] == ["Step 2 lost its link to 1 removed ingredient(s)."]
    assert set(patches(fake)[-1]) == {"recipeIngredient", "recipeInstructions"}

    history = payload(await call(server, "get_recipe_history", {"slug": "lasagne"}))
    assert history[0]["summary"] == "Oil instead of cream"
    assert history[0]["replaced"]["ingredients"] == ["500 gram beef mince", "1 cup cream"]

    undone = payload(await call(server, "undo_change", {
        "slug": "lasagne", "event_id": history[0]["event_id"], "version": out["version"],
    }))
    assert [i["text"] for i in undone["ingredients"]] == ["500 gram beef mince", "1 cup cream"]
    assert undone["instructions"][1]["ingredients"] == [2]  # link restored
    assert fake.recipes["lasagne"]["recipeIngredient"][1]["unit"]["name"] == "cup"
    assert len(claude_events(fake)) == 2 and claude_events(fake)[-1]["eventMessage"].startswith("Undid: Oil")


async def test_rename_reports_new_address_and_history_falls_back(server, fake):
    fake.reject_id_filter = True  # if Mealie rejects our filter, use the one its web page uses
    out = payload(await call(server, "update_recipe", {
        "slug": "lasagne", "version": "2026-11-01T10:00:00", "change_summary": "Renamed", "name": "Beef Lasagne",
    }))
    assert out["slug"] == "beef-lasagne"
    assert "changed from 'lasagne' to 'beef-lasagne'" in out["warnings"][0]
    history = payload(await call(server, "get_recipe_history", {"slug": "beef-lasagne"}))
    assert history[0]["replaced"] == {"name": "Lasagne"}
    filters = [c for c in fake.calls if c[1] == "/api/recipes/timeline/events" and c[0] == "GET"]
    assert len(filters) == 2


async def test_update_refused_when_recipe_changed_since_read(server, fake):
    with pytest.raises(Exception, match="changed since you read it"):
        await call(server, "update_recipe", {
            "slug": "lasagne", "version": "2026-10-01T00:00:00", "change_summary": "x", "description": "x",
        })
    assert not patches(fake)


async def test_update_needs_a_field(server):
    with pytest.raises(Exception, match="Nothing to change"):
        await call(server, "update_recipe", {"slug": "lasagne", "version": "2026-11-01T10:00:00", "change_summary": "x"})


async def test_update_saved_even_if_timeline_fails(server, fake):
    fake.timeline_fails = True
    out = payload(await call(server, "update_recipe", {
        "slug": "lasagne", "version": "2026-11-01T10:00:00", "change_summary": "x", "description": "Rich",
    }))
    assert fake.recipes["lasagne"]["description"] == "Rich"
    assert "undo record" in out["warnings"][0]


async def test_photo_from_url_keeps_old_photo_and_undo_restores_it(server, fake):
    with pytest.raises(Exception, match="http or https"):
        await call(server, "set_recipe_image_from_url", {"slug": "lasagne", "image_url": "file:///etc/passwd"})
    out = payload(await call(server, "set_recipe_image_from_url", {
        "slug": "lasagne", "image_url": "https://example.com/lasagne.jpg"}))
    assert fake.photos["r-lasagne"] == NEW_PHOTO and out["has_photo"]
    event = claude_events(fake)[-1]
    assert fake.event_photos[event["id"]] == OLD_PHOTO
    history = payload(await call(server, "get_recipe_history", {"slug": "lasagne"}))
    assert history[0]["replaced"] == {"photo": "previous photo saved"}
    await call(server, "undo_change", {"slug": "lasagne", "event_id": event["id"], "version": out["version"]})
    assert fake.photos["r-lasagne"] == OLD_PHOTO
    assert fake.event_photos[claude_events(fake)[-1]["id"]] == NEW_PHOTO  # the undo can itself be undone


async def test_undo_photo_added_where_there_was_none_removes_it(server, fake):
    fake.recipes["lasagne"]["image"] = None
    fake.photos.pop("r-lasagne")
    out = payload(await call(server, "set_recipe_image_from_url", {
        "slug": "lasagne", "image_url": "https://example.com/lasagne.jpg"}))
    added = claude_events(fake)[-1]
    assert added["id"] not in fake.event_photos  # nothing to keep: there was no photo
    undone = payload(await call(server, "undo_change", {"slug": "lasagne", "event_id": added["id"], "version": out["version"]}))
    assert undone["has_photo"] is False and "r-lasagne" not in fake.photos
    assert fake.event_photos[claude_events(fake)[-1]["id"]] == NEW_PHOTO  # the removed photo is kept
    redo = payload(await call(server, "undo_change", {
        "slug": "lasagne", "event_id": claude_events(fake)[-1]["id"], "version": undone["version"]}))
    assert redo["has_photo"] is True and fake.photos["r-lasagne"] == NEW_PHOTO  # and the undo can be undone


async def test_find_photo_on_page(server, fake):
    out = payload(await call(server, "find_photo_on_page", {"page_url": "https://recipes.example/lasagne"}))
    assert out == {"photo_url": "https://cdn.example/a.jpg"}
    out = payload(await call(server, "find_photo_on_page", {"page_url": "https://recipes.example/nophoto"}))
    assert out["photo_url"] is None
    with pytest.raises(Exception, match="http or https"):
        await call(server, "find_photo_on_page", {"page_url": "javascript:alert(1)"})
    assert not patches(fake)  # nothing saved


async def test_undo_rejects_foreign_events(server, fake):
    fake.events["x1"] = {"id": "x1", "recipeId": "r-lasagne", "subject": "Made it", "eventMessage": "yum",
                         "timestamp": "2026-11-01T00:00:00"}
    with pytest.raises(Exception, match="not a change Claude made"):
        await call(server, "undo_change", {"slug": "lasagne", "event_id": "x1", "version": "2026-11-01T10:00:00"})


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
