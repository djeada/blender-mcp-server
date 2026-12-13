"""Drivers: a property that follows an expression of the frame number and named variables.

Only a simple expression is accepted: numbers, the frame, named variables, arithmetic, comparisons and a short list of
math functions. It is parsed, not run, and anything else (attribute access, indexing, strings, calls to anything not
listed) is refused, so a driver made here cannot run arbitrary Python. Variables read one property of a datablock by
its data path. Blender evaluates such an expression itself, without Python, which is why it also works when script
auto-execution is off.
"""

from __future__ import annotations

import ast
import re

import bpy

from .paging import paginate
from .protocol import MissingResourceError

ID_TYPES = {
    "OBJECT": "objects",
    "MATERIAL": "materials",
    "WORLD": "worlds",
    "CAMERA": "cameras",
    "LIGHT": "lights",
    "SCENE": "scenes",
    "MESH": "meshes",
}
FUNCTIONS = {
    "abs", "min", "max", "round", "floor", "ceil", "trunc", "fmod", "pow", "radians", "degrees", "sin", "cos", "tan",
    "asin", "acos", "atan", "atan2", "sinh", "cosh", "tanh", "exp", "log", "sqrt", "clamp", "lerp", "smoothstep",
}  # fmt: skip
CONSTANTS = {"frame", "pi", "True", "False"}
MAX_EXPRESSION = 300
MAX_VARIABLES = 8
PATH = re.compile(r"""^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[(?:\d+|"[^"\\]*"|'[^'\\]*')\])*$""")
NAME = re.compile(r"^[A-Za-z_]\w{0,30}$")
ALLOWED_NODES = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call, ast.Name, ast.Load,
    ast.Constant, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.Pow, ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or,
    ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq,
)  # fmt: skip


def check_expression(text: object, variables: set[str]) -> None:
    """Refuse anything but arithmetic on numbers, the frame, named variables and a few math functions."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("'expression' must be text such as 'frame / 24'")
    if len(text) > MAX_EXPRESSION:
        raise ValueError(f"'expression' is over {MAX_EXPRESSION} characters")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as error:
        raise ValueError(f"'expression' is not valid: {error.msg}") from error
    callees = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED_NODES):
            raise ValueError(
                f"'expression' may only use numbers, frame, variables, arithmetic and math functions, not "
                f"{type(node).__name__}"
            )
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):  # bool is an int
            raise ValueError("'expression' may only contain numbers")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS or node.keywords:
                raise ValueError(f"'expression' may only call: {', '.join(sorted(FUNCTIONS))}")
        elif isinstance(node, ast.Name) and id(node) not in callees:
            if node.id in FUNCTIONS:
                raise ValueError(f"'{node.id}' is a function: call it, as in {node.id}(frame)")
            if node.id not in CONSTANTS | variables:
                raise ValueError(f"'{node.id}' is not frame or a variable; define it in 'variables'")


def _collection(id_type: str):
    if id_type not in ID_TYPES:
        raise ValueError(f"'id_type' must be one of {', '.join(ID_TYPES)}")
    return getattr(bpy.data, ID_TYPES[id_type])


def _datablock(id_type: str, name: str):
    block = _collection(id_type).get(name)
    if block is None:
        raise MissingResourceError(f"No {id_type.lower()} named '{name}'")
    return block


def _path(path) -> str:
    if not isinstance(path, str) or not PATH.match(path) or len(path) > 200:
        raise ValueError("'path' must be a data path such as 'location[2]' or 'modifiers[\"Ocean\"].time'")
    return path


def _owner_and_path(block, path: str):
    """The datablock a driver on this path lives on: shader and world node trees are separate datablocks."""
    if path.startswith("node_tree.") and getattr(block, "node_tree", None) is not None:
        return block.node_tree, path[len("node_tree.") :]
    return block, path


def _describe(owner, fcurve, shown_path: str | None = None) -> dict:
    driver = fcurve.driver
    variables = []
    for variable in driver.variables:
        target = variable.targets[0]
        variables.append(
            {
                "name": variable.name,
                "id_type": target.id_type,
                "id": target.id.name if target.id is not None else None,
                "path": target.data_path,
                "valid": bool(variable.is_name_valid and target.id is not None),
            }
        )
    return {
        "id_type": getattr(owner, "type", None) if not hasattr(owner, "bl_rna") else owner.bl_rna.identifier.upper(),
        "id": owner.name,
        "path": shown_path or fcurve.data_path,
        "index": fcurve.array_index,
        "type": driver.type,
        "expression": driver.expression,
        "variables": variables,
        "valid": bool(driver.is_valid),
        "simple": bool(driver.is_simple_expression),
        "muted": bool(fcurve.mute),
    }


def _all_drivers():
    for kind, collection_name in ID_TYPES.items():
        for block in sorted(getattr(bpy.data, collection_name), key=lambda item: item.name):
            owners = [(block, "")]
            tree = getattr(block, "node_tree", None)
            if tree is not None:
                owners.append((tree, "node_tree."))
            for owner, prefix in owners:
                data = owner.animation_data
                if data is None:
                    continue
                for fcurve in data.drivers:
                    item = _describe(block, fcurve, prefix + fcurve.data_path)
                    item["id_type"] = kind
                    yield item


def get(params: dict) -> dict:
    wanted = params.get("name")
    items = [item for item in _all_drivers() if wanted is None or item["id"] == wanted]
    if params.get("id_type") is not None:
        _collection(params["id_type"])
        items = [item for item in items if item["id_type"] == params["id_type"]]
    page, metadata = paginate(items, params)
    return {"drivers": page, "total": len(items), **{k: v for k, v in metadata.items() if k != "total"}}


def _variables(spec) -> list[dict]:
    if spec is None:
        return []
    if not isinstance(spec, list) or len(spec) > MAX_VARIABLES:
        raise ValueError(f"'variables' must be a list of at most {MAX_VARIABLES}")
    found, names = [], set()
    for item in spec:
        if not isinstance(item, dict) or set(item) - {"name", "id_type", "id", "path"}:
            raise ValueError("Each variable is {name, id, path} with an optional id_type (default OBJECT)")
        name = item.get("name")
        if not isinstance(name, str) or not NAME.match(name) or name in FUNCTIONS | CONSTANTS:
            raise ValueError(f"Variable name {name!r} must be a plain identifier that is not frame or a function")
        if name in names:
            raise ValueError(f"Variable '{name}' is defined twice")
        names.add(name)
        id_type = str(item.get("id_type", "OBJECT")).upper()
        block = _datablock(id_type, item.get("id") or "")
        found.append({"name": name, "id_type": id_type, "block": block, "path": _path(item.get("path"))})
    return found


def _several_numbers(value) -> bool | None:
    """False for one number, True for a vector or color of numbers, None for anything a driver cannot control."""
    if isinstance(value, (bool, int, float)):
        return False
    if isinstance(value, str) or not hasattr(value, "__len__"):
        return None
    try:
        items = list(value)
    except TypeError:
        return None
    return True if items and all(isinstance(item, (int, float)) for item in items) else None


def update(params: dict) -> dict:
    operation = params["operation"]
    id_type = str(params["id_type"]).upper()
    block = _datablock(id_type, params["name"])
    owner, path = _owner_and_path(block, _path(params["path"]))
    index = params.get("index")
    if operation == "remove":
        data = owner.animation_data
        existing = [f for f in (data.drivers if data else []) if f.data_path == path and index in (None, f.array_index)]
        if not existing:
            raise MissingResourceError(f"No driver on {id_type.lower()} '{params['name']}' at {params['path']}")
        owner.driver_remove(path, -1 if index is None else index)
        return {"removed": len(existing), "id_type": id_type, "id": params["name"], "path": params["path"]}
    if operation != "add":
        raise ValueError("'operation' must be add or remove")
    variables = _variables(params.get("variables"))
    check_expression(params.get("expression"), {item["name"] for item in variables})
    try:
        current = owner.path_resolve(path)
    except ValueError as error:
        raise ValueError(f"'{params['path']}' is not a property of that {id_type.lower()}") from error
    several = _several_numbers(current)
    if several is None:
        raise ValueError(f"'{params['path']}' is not a number, so a driver cannot control it")
    if several and index is None:
        raise ValueError(f"'{params['path']}' has several values; give 'index' for the one to drive")
    if not several and index is not None:
        raise ValueError(f"'{params['path']}' is a single value, so it takes no 'index'")
    data = owner.animation_data
    clash = [f for f in (data.drivers if data else []) if f.data_path == path and f.array_index == (index or 0)]
    if clash and not params.get("replace"):
        raise ValueError(f"{params['path']} already has a driver; pass replace to change it")
    if clash:
        owner.driver_remove(path, index or 0)
    fcurve = owner.driver_add(path, -1 if index is None else index)
    fcurve = fcurve if not isinstance(fcurve, list) else fcurve[0]
    driver = fcurve.driver
    try:
        driver.type = "SCRIPTED"
        driver.expression = params["expression"].strip()
        for item in variables:
            variable = driver.variables.new()
            variable.name = item["name"]
            variable.type = "SINGLE_PROP"
            target = variable.targets[0]
            target.id_type = item["id_type"]
            target.id = item["block"]
            target.data_path = item["path"]
        if not driver.is_simple_expression:
            raise ValueError("Blender would need Python to evaluate that expression; keep it to simple arithmetic")
        if not driver.is_valid:
            raise ValueError("Blender reports the driver invalid: check the variables' paths")
        for variable in driver.variables:
            if variable.targets[0].id is None or not variable.is_name_valid:
                raise ValueError(f"Variable '{variable.name}' is not valid")
    except (ValueError, RuntimeError, TypeError):
        owner.driver_remove(path, -1 if index is None else index)
        raise
    return {"added": _describe(block, fcurve, params["path"]), "replaced": bool(clash)}
