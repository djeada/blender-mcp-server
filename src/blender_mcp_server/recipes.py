"""The catalog of reviewed recipe scripts shipped with the package.

A recipe is a script from `examples/library/` plus a manifest entry describing its
arguments, results and side effects. IDs are looked up in the manifest only; no part of
a request is ever turned into a file path.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from blender_mcp_server.shared import protocol

_PACKAGED = Path(__file__).with_name("_recipes")
# Editable installs read the scripts from the checkout, so there is one copy of each.
RECIPE_PATH = _PACKAGED if _PACKAGED.is_dir() else Path(__file__).resolve().parents[2] / "examples" / "library"
MANIFEST = Path(__file__).with_name("recipes.json")
ASSETS = Path(__file__).with_name("assets.json")


@dataclass(frozen=True)
class Recipe:
    id: str
    version: int
    file: str
    category: str
    title: str
    description: str
    tags: tuple[str, ...]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    blender_min: str
    side_effects: tuple[str, ...]
    prerequisites: tuple[str, ...]
    examples: tuple[dict[str, Any], ...]
    # Assets are recipes with fixed arguments and provenance: see assets.json.
    fixed: dict[str, Any] | None = None
    asset: dict[str, Any] | None = None

    @property
    def path(self) -> Path:
        return RECIPE_PATH / self.file

    def source(self) -> str:
        return self.path.read_text(encoding="utf-8")

    @property
    def reports_progress(self) -> bool:
        """Whether the script reads _progress_file, the name a background job uses for per-step reports."""
        return "_progress_file" in self.source()

    def arguments(self, supplied: dict[str, Any]) -> dict[str, Any]:
        """Validate arguments and fill in the manifest's defaults."""
        _require_finite(supplied)
        errors = sorted(Draft202012Validator(self.input_schema).iter_errors(supplied), key=lambda e: list(e.path))
        if errors:
            problems = "; ".join(
                f"{'.'.join(map(str, error.path)) or 'arguments'}: {error.message[:120]}" for error in errors[:5]
            )
            raise protocol.InvalidArgumentsError(f"Invalid arguments for recipe {self.id}. {problems}")
        defaults = {
            name: spec["default"] for name, spec in self.input_schema["properties"].items() if "default" in spec
        }
        return {**defaults, **supplied, **(self.fixed or {})}


def _require_finite(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise protocol.InvalidArgumentsError("Recipe arguments must be finite JSON values")
    for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        _require_finite(item)


def _recipe(entry: dict[str, Any]) -> Recipe:
    fields: dict[str, Any] = {key: tuple(value) if isinstance(value, list) else value for key, value in entry.items()}
    return Recipe(**fields)


def _asset(entry: dict[str, Any], defaults: dict[str, Any], base: Recipe) -> Recipe:
    """An asset runs its base recipe with fixed arguments; only the listed parameters stay open."""
    kind = entry["type"]
    properties = {name: base.input_schema["properties"][name] for name in entry["parameters"]}
    for name, value in entry["arguments"].items():
        if name in properties:  # a preset default, still open to change
            properties[name] = {**properties[name], "default": value}
    open_names = set(properties)
    fixed = {name: value for name, value in entry["arguments"].items() if name not in open_names}
    required = [name for name in base.input_schema.get("required", []) if name in open_names]
    example = {name: value for name, value in entry["arguments"].items() if name in open_names}
    metadata = {
        "type": kind,
        "built_by": base.id,
        "license": defaults["license"],
        "source": defaults["source"],
        "attribution": defaults["attribution"],
        "units": defaults["units"],
        "orientation": defaults["orientation"],
        "budget": defaults["budgets"][kind],
        "readiness_profile": defaults["profiles"][kind],
        "compatible_rigs": defaults["compatible_rigs"][kind],
    }
    return Recipe(
        id=f"asset-{entry['id']}",
        version=base.version,
        file=base.file,
        category="asset",
        title=entry["title"],
        description=entry["description"],
        tags=tuple(entry["tags"]),
        input_schema={**base.input_schema, "properties": properties, "required": required},
        output_schema=base.output_schema,
        blender_min=base.blender_min,
        side_effects=base.side_effects,
        prerequisites=base.prerequisites,
        examples=(example,),
        fixed=fixed,
        asset=metadata,
    )


@cache
def catalog() -> dict[str, Recipe]:
    entries = json.loads(MANIFEST.read_text(encoding="utf-8"))["recipes"]
    recipes = {entry["id"]: _recipe(entry) for entry in entries}
    assets = json.loads(ASSETS.read_text(encoding="utf-8"))
    for entry in assets["assets"]:
        made = _asset(entry, assets["defaults"], recipes[entry["recipe"]])
        recipes[made.id] = made
    return recipes


def get_recipe(recipe_id: str) -> Recipe:
    recipe = catalog().get(recipe_id)
    if recipe is None:
        raise protocol.BridgeError("not_found", "Unknown recipe; use blender_recipe_search to find recipe IDs")
    return recipe
