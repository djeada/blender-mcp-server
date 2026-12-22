"""Controlled variants of an asset: chosen parameters vary within bounds, everything else stays locked."""

from __future__ import annotations

import itertools
import math
import random
from typing import TYPE_CHECKING, Any

from blender_mcp_server.pipeline import compiler
from blender_mcp_server.pipeline.store import canonical, conflict, require_id
from blender_mcp_server.shared import protocol

if TYPE_CHECKING:
    from blender_mcp_server.pipeline.store import Registry

MAX_VARIANTS = 24
TAG = "variant"
KEYS = {"id", "axes", "count", "seed", "locked", "max_mb", "note"}


def _invalid(message: str) -> protocol.InvalidArgumentsError:
    return protocol.InvalidArgumentsError(message)


def _axis(name: str, spec: Any, schema: dict) -> dict:
    """An axis is a list of choices, or a range with an optional number of steps."""
    if isinstance(spec, list) and spec:
        return {"choices": spec}
    if isinstance(spec, dict) and set(spec) <= {"min", "max", "steps"} and {"min", "max"} <= set(spec):
        low, high = spec["min"], spec["max"]
        numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (low, high))
        if not numbers or low >= high:
            raise _invalid(f"Axis '{name}' needs 'min' below 'max'")
        steps = spec.get("steps")
        whole = schema.get("type") == "integer"
        if steps is None and whole and high - low < 64:
            return {"choices": list(range(math.ceil(low), math.floor(high) + 1))}
        if steps is None:
            return {"min": low, "max": high, "whole": whole}
        if isinstance(steps, bool) or not isinstance(steps, int) or not 2 <= steps <= 64:
            raise _invalid(f"Axis '{name}': 'steps' is a whole number from 2 to 64")
        values = [low + (high - low) * index / (steps - 1) for index in range(steps)]
        return {"choices": list(dict.fromkeys(round(v) if whole else round(v, 6) for v in values))}
    raise _invalid(f"Axis '{name}' is a list of choices or {{min, max, steps}}")


def sample(axes: dict[str, dict], count: int, seed: int) -> list[dict]:
    """Distinct combinations, the same for the same request: the full grid if it fits, else a seeded spread."""
    names = sorted(axes)
    generator = random.Random(f"{seed}:{canonical(axes)}")
    if all("choices" in axes[name] for name in names):
        size = math.prod(len(axes[name]["choices"]) for name in names)
        if size <= 20_000:
            grid = [
                dict(zip(names, values, strict=True))
                for values in itertools.product(*(axes[name]["choices"] for name in names))
            ]
            return grid if size <= count else [grid[index] for index in sorted(generator.sample(range(size), count))]
    # Each axis is cut into `count` equal parts, used once each, so few samples still cover the whole range.
    columns = {}
    for name in names:
        order = list(range(count))
        generator.shuffle(order)
        axis = axes[name]
        if "choices" in axis:
            columns[name] = [axis["choices"][index % len(axis["choices"])] for index in order]
        else:
            low, high = axis["min"], axis["max"]
            values = [low + (high - low) * (index + generator.random()) / count for index in order]
            columns[name] = [round(v) if axis["whole"] else round(v, 6) for v in values]
    found: dict[str, dict] = {}
    for index in range(count):
        chosen = {name: columns[name][index] for name in names}
        found.setdefault(canonical(chosen), chosen)
    return list(found.values())


def create(registry: Registry, asset_id: str, data: Any) -> tuple[str, list[str]]:
    """Define the variants, checking every one against the template before any exists."""
    if not isinstance(data, dict) or set(data) - KEYS:
        raise _invalid(f"'data' takes {', '.join(sorted(KEYS))}")
    parent = registry.get("asset", asset_id)
    template = compiler.template_parameters(registry, parent["data"]["template"])
    raw = data.get("axes")
    if not isinstance(raw, dict) or not raw:
        raise _invalid("'axes' maps parameter names to choices or a range")
    if unknown := sorted(set(raw) - set(template)):
        raise _invalid(f"The template has no parameter '{unknown[0]}'. It has: {', '.join(template)}")
    locked = data.get("locked", [])
    if not isinstance(locked, list) or (unknown := sorted(set(locked) - set(template))):
        raise _invalid(
            f"'locked' lists template parameters, not '{unknown[0] if isinstance(locked, list) else locked}'"
        )
    if both := sorted(set(locked) & set(raw)):
        raise _invalid(f"Parameter '{both[0]}' is locked, so it cannot vary")
    count, seed = data.get("count", 12), data.get("seed", 0)
    if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= MAX_VARIANTS:
        raise _invalid(f"'count' is a whole number from 2 to {MAX_VARIANTS}")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise _invalid("'seed' is a whole number")
    axes = {name: _axis(name, spec, template[name]) for name, spec in raw.items()}
    prefix = require_id(data.get("id") or f"{asset_id[:48]}-x{len(registry.records('exploration')) + 1}", "id")
    if len(prefix) > 60:
        raise _invalid("'id' may use at most 60 characters")
    samples = sample(axes, count, seed)
    if len(samples) < 2:
        raise _invalid("These axes give fewer than 2 different variants")
    base = parent["data"]
    definitions = []
    for number, values in enumerate(samples, 1):
        definition = {
            **base,
            "title": f"{asset_id} variant {number}",
            "parameters": {**base.get("parameters", {}), **values},
        }
        variant_id = f"{prefix}-{number:02d}"
        try:
            compiler.compile_plan(registry, asset=(variant_id, definition))
        except protocol.InvalidArgumentsError as exc:
            raise _invalid(f"Variant {number} ({canonical(values)[:120]}) does not fit the template: {exc}") from None
        definitions.append((variant_id, definition, values))
    existing = set(registry.ids("asset"))
    if taken := [item[0] for item in definitions if item[0] in existing]:
        raise conflict(f"'{taken[0]}' already exists; give the exploration another 'id'")
    for variant_id, definition, _ in definitions:
        registry.create_entity("asset", variant_id, definition, [TAG])
    document = {
        "asset": asset_id,
        "parent_version": parent["version"],
        "axes": axes,
        "seed": seed,
        "locked": sorted(set(template) - set(raw)),
        "max_mb": data.get("max_mb"),
        "note": str(data.get("note", ""))[:500],
        "variants": [
            {"number": number, "asset": variant_id, "values": values, "verdict": "open"}
            for number, (variant_id, _, values) in enumerate(definitions, 1)
        ],
    }
    record = registry.add_record("exploration", f"asset:{asset_id}", document)
    return record, [item[0] for item in definitions]


def ids(registry: Registry) -> set[str]:
    """Assets that exist only as variants: they are not rebuilt or listed with the project's own."""
    return {
        item["asset"]
        for record in registry.records("exploration")
        for item in record["data"]["variants"]
        if item["verdict"] != "promoted"
    }


def judge(registry: Registry, record: dict, verdicts: Any) -> dict:
    """Record 'approved', 'rejected' or a rank per variant number."""
    if not isinstance(verdicts, dict) or not verdicts:
        raise _invalid("'data.verdicts' maps variant numbers to approved, rejected or a rank")
    known = {str(item["number"]): item for item in record["data"]["variants"]}
    for number, verdict in verdicts.items():
        if number not in known:
            raise _invalid(f"There is no variant {number}; they are 1 to {len(known)}")
        if verdict in ("approved", "rejected"):
            known[number]["verdict"] = verdict
        elif isinstance(verdict, int) and not isinstance(verdict, bool) and verdict >= 1:
            known[number]["rank"] = verdict
        else:
            raise _invalid("A verdict is 'approved', 'rejected' or a rank from 1")
    return registry.update_record(record)
