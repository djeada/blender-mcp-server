"""JSON Schemas of the definitions an asset project stores."""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator

from blender_mcp_server.shared import protocol

_NAME = {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]{0,47}$"}
_REF = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]{0,63}(@[1-9][0-9]{0,8})?$"}
_TEXT = {"type": "string", "maxLength": 4000}
_OBJECT = {"type": "object"}
# A resource is named directly or chosen by tags; either way a plan pins the version and file hashes.
_SELECTOR = {
    "anyOf": [
        _REF,
        {
            "type": "object",
            "properties": {"tags": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8}},
            "required": ["tags"],
            "additionalProperties": False,
        },
    ]
}
_LOCKED = {
    "type": "array",
    "items": {"type": "string", "pattern": r"^(settings|resources|parameters)\.[A-Za-z0-9_.-]+$"},
    "maxItems": 64,
}
RESOURCE_KINDS = ("texture", "material", "mesh", "skeleton", "clip", "nodes", "layout", "reference")
CLIP_FORMAT = "blender-mcp-clip/1"  # what the animation-clips recipe exports
LAYOUT_FORMAT = "blender-mcp-layout/1"  # what the level-layout recipe exports
# What a file is for. An output with a role becomes a tracked representation of its asset.
ROLES = (
    "source",
    "high_poly",
    "game_mesh",
    "lod",
    "collider",
    "texture_set",
    "sprite_atlas",
    "tileset",
    "icon",
    "portrait",
    "flipbook",
    "animation",
    "layout",
    "preview",
    "damaged",
    "export",
)
FILE_NAME = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"
OUTPUT_FILE = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,79}){0,3}$"


def _named(value: dict) -> dict:
    return {"type": "object", "propertyNames": _NAME, "additionalProperties": value, "maxProperties": 64}


_STEP = {
    "type": "object",
    "properties": {
        "id": _NAME,
        "needs": {"type": "array", "items": _NAME, "maxItems": 16},
        "recipe": {"type": "string"},
        "arguments": _OBJECT,
        "command": {"type": "string"},
        "params": _OBJECT,
        "material": _NAME,
        "generate": _REF,
        "values": _OBJECT,
        "materials": _named(_NAME),
        "append": _NAME,
        "weights": {"enum": ["auto", "keep"]},
        "objects": {"type": "array", "minItems": 1, "maxItems": 64},
        "name": {},
        "export": {"enum": ["glb", "gltf", "obj", "fbx"]},
        "render": {"enum": ["still"]},
        "save": {"type": "boolean"},
        "file": {"type": "string", "pattern": FILE_NAME},
        "checkpoint": _NAME,
        "expect": _OBJECT,
    },
    "required": ["id"],
    "additionalProperties": False,
}

SCHEMAS: dict[str, dict[str, Any]] = {
    "profile": {
        "type": "object",
        "properties": {
            "title": _TEXT,
            "description": _TEXT,
            "extends": _REF,
            "settings": _OBJECT,
            "resources": _named(_SELECTOR),
            "locked": _LOCKED,
        },
        "additionalProperties": False,
    },
    "template": {
        "type": "object",
        "properties": {
            "title": _TEXT,
            "description": _TEXT,
            "extends": _REF,
            "profile": _REF,
            "parameters": _named(_OBJECT),
            "values": _named({}),
            "settings": _OBJECT,
            "resources": _named(
                {
                    "type": "object",
                    "properties": {
                        "kind": {"enum": list(RESOURCE_KINDS)},
                        "resource": _SELECTOR,
                        "required": {"type": "boolean"},
                        "overridable": {"type": "boolean"},
                        "maps": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
                    },
                    "additionalProperties": False,
                }
            ),
            "prompts": _named(
                {
                    "type": "object",
                    "properties": {
                        "text": _TEXT,
                        "references": {"type": "array", "items": _NAME, "maxItems": 16},
                        "reviewer": {"enum": ["human", "agent", "any"]},
                    },
                    "required": ["text"],
                    "additionalProperties": False,
                }
            ),
            "steps": {"type": "array", "items": _STEP, "maxItems": 64},
            "outputs": _named(
                {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string", "pattern": OUTPUT_FILE},
                        "required": {"type": "boolean"},
                        "role": {"enum": list(ROLES)},
                        "variant": _NAME,
                    },
                    "required": ["file"],
                    "additionalProperties": False,
                }
            ),
            "locked": _LOCKED,
        },
        "additionalProperties": False,
    },
    # Produces geometry from parameters. A template decides which values are allowed for its assets.
    "generator": {
        "type": "object",
        "properties": {
            "title": _TEXT,
            "description": _TEXT,
            "source": {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "type": {"const": "recipe"},
                            "recipe": {"type": "string"},
                            "arguments": _OBJECT,
                        },
                        "required": ["type", "recipe"],
                        "additionalProperties": False,
                    },
                    {
                        "type": "object",
                        "properties": {
                            "type": {"const": "nodes"},
                            "resource": _REF,
                            "group": {"type": "string", "minLength": 1, "maxLength": 63},
                            "name": {"type": "string", "minLength": 1, "maxLength": 63},
                        },
                        "required": ["type", "resource", "group"],
                        "additionalProperties": False,
                    },
                ]
            },
            # A JSON Schema per name, plus 'argument': the recipe argument or node group input it sets.
            "parameters": _named(_OBJECT),
            "seed": _NAME,
            "materials": _named(
                {
                    "type": "object",
                    "properties": {"required": {"type": "boolean"}},
                    "additionalProperties": False,
                }
            ),
            "output": _OBJECT,
            "deterministic": {"type": "boolean"},
            "license": _TEXT,
            "origin": _TEXT,
        },
        "required": ["source"],
        "additionalProperties": False,
    },
    "asset": {
        "type": "object",
        "properties": {
            "title": _TEXT,
            "template": _REF,
            "profile": _REF,
            "parameters": _named({}),
            "resources": _named(_SELECTOR),
            "settings": _OBJECT,
            "override_reason": {"type": "string", "minLength": 1, "maxLength": 500},
        },
        "required": ["template"],
        "additionalProperties": False,
    },
    # What a client sends to register a resource; the stored form records managed copies and hashes.
    "resource": {
        "type": "object",
        "properties": {
            "kind": {"enum": list(RESOURCE_KINDS)},
            "title": _TEXT,
            "file": {"type": "string", "minLength": 1},
            "files": _named({"type": "string", "minLength": 1}),
            "datablock": {"type": "string", "minLength": 1, "maxLength": 63},
            "names": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 64},
            "color": {
                "type": "array",
                "items": {"type": "number", "minimum": 0, "maximum": 1},
                "minItems": 3,
                "maxItems": 4,
            },
            "license": _TEXT,
            "source": _TEXT,
            "data": _OBJECT,
        },
        "required": ["kind"],
        "additionalProperties": False,
    },
}


def validate(kind: str, data: Any) -> None:
    errors = sorted(Draft202012Validator(SCHEMAS[kind]).iter_errors(data), key=lambda error: str(list(error.path)))
    if errors:
        problems = "; ".join(f"{'.'.join(map(str, error.path)) or kind}: {error.message[:140]}" for error in errors[:5])
        raise protocol.InvalidArgumentsError(f"Invalid {kind}. {problems}")
