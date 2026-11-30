"""Matching ingredient words to Mealie's foods and units.

A food matches on its name, plural name or any alias; a unit also on its abbreviations. Matching ignores case
and repeated spaces. Saving a recipe only accepts exact matches, so nothing is created by accident: new foods
and units go through their own tools.
"""

from __future__ import annotations

import difflib
from typing import Any


def norm(text: str) -> str:
    return " ".join(text.casefold().split())


def food_names(food: dict[str, Any]) -> list[str]:
    names = [food.get("name"), food.get("pluralName")] + [a.get("name") for a in food.get("aliases") or []]
    return [n for n in names if n]


def unit_names(unit: dict[str, Any]) -> list[str]:
    names = [unit.get("name"), unit.get("pluralName"), unit.get("abbreviation"), unit.get("pluralAbbreviation")]
    names += [a.get("name") for a in unit.get("aliases") or []]
    return [n for n in names if n]


class Index:
    """Exact and fuzzy lookup over one list of foods or units."""

    def __init__(self, items: list[dict[str, Any]], names):
        self.items = items
        self.by_id = {str(i["id"]): i for i in items}
        self.by_name: dict[str, dict[str, Any]] = {}
        for item in items:
            for name in names(item):
                self.by_name.setdefault(norm(name), item)

    def find(self, name: str) -> dict[str, Any] | None:
        return self.by_name.get(norm(name))

    def candidates(self, name: str, limit: int = 5) -> list[str]:
        """Close or overlapping names, as each item's main name, best first."""
        key = norm(name)
        keys = difflib.get_close_matches(key, list(self.by_name), n=limit * 2, cutoff=0.6)
        words = set(key.split())
        keys += [k for k in self.by_name if k not in keys and (key in k or k in key or words & set(k.split()))]
        out: list[str] = []
        for k in keys:
            main = self.by_name[k]["name"]
            if main not in out:
                out.append(main)
            if len(out) == limit:
                break
        return out


class Catalog:
    def __init__(self, foods: list[dict[str, Any]], units: list[dict[str, Any]]):
        self.foods = Index(foods, food_names)
        self.units = Index(units, unit_names)

    def match(self, food: str | None, unit: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for label, name, index in (("food", food, self.foods), ("unit", unit, self.units)):
            if not name:
                continue
            hit = index.find(name)
            out[label] = {"asked": name, "match": hit["name"] if hit else None}
            if not hit:
                out[label]["candidates"] = index.candidates(name)
        return out
