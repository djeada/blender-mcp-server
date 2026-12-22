"""Turn style measurements of existing assets into a proposed art-direction profile, and check assets against one.

The input is what the `style-measure` recipe reports. Everything here is arithmetic on those numbers: the same
measurements always give the same answer, nothing is sent anywhere, and nothing is adopted. A proposal is a definition
for a person to approve and create.
"""

from __future__ import annotations

import math
import re
from statistics import median
from typing import Any

from blender_mcp_server.pipeline.store import digest
from blender_mcp_server.shared import protocol

FORMAT = "blender-mcp-style/1"
# A robust distance from the median (in scaled median deviations) past which a value is an outlier.
OUTLIER = 3.5
MIN_ASSETS_FOR_OUTLIERS = 4
# How far apart values may be, relative to their median, for a feature to count as fully (1) or not at all (0) shared.
TIGHT, LOOSE = 0.15, 1.0
COLOR_MATCH = 40.0  # display levels between a colour and the nearest palette entry
MAX_COLORS = 12

# feature -> (where it is in a measurement, whether it is compared as a ratio)
FEATURES: dict[str, tuple[tuple[str, ...], bool]] = {
    "largest_dimension": (("dimensions",), True),
    "triangles": (("triangles",), True),
    "triangles_per_m2": (("triangles_per_m2",), True),
    "bevelled_share": (("bevel", "bevelled_share"), False),
    "bevel_relative_width": (("bevel", "relative_width"), True),
    "material_count": (("materials",), False),
    "roughness": (("materials",), False),
    "metallic_share": (("materials",), False),
    "texel_density": (("texel_density",), True),
}
VISUAL = [
    "Silhouette and shape language: do the outlines belong to the same family?",
    "Proportion and exaggeration: does it look right beside the reference assets?",
    "Surface treatment: does the amount and kind of detail match?",
    "Colour harmony under the game's lighting, not only the distance between hex values",
]


def _assets(measurements: Any) -> list[dict]:
    if isinstance(measurements, dict):
        if measurements.get("format") != FORMAT:
            raise protocol.InvalidArgumentsError(f"Expected the result of style-measure ({FORMAT})")
        measurements = measurements.get("assets")
    if not isinstance(measurements, list) or not measurements:
        raise protocol.InvalidArgumentsError("There are no measured assets")
    for item in measurements:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or "dimensions" not in item:
            raise protocol.InvalidArgumentsError("Each measured asset needs at least a name and dimensions")
    names = [item["name"] for item in measurements]
    if len(set(names)) != len(names):
        raise protocol.InvalidArgumentsError("Two measured assets have the same name")
    return measurements


def feature(asset: dict, name: str) -> float | None:
    """One number of an asset, or None when it was not measured."""
    path, _ = FEATURES[name]
    value: Any = asset
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    if name == "largest_dimension":
        return float(max(value))
    if name == "material_count":
        return float(len(value)) if value else None
    if name in ("roughness", "metallic_share"):
        key = "roughness" if name == "roughness" else "metallic"
        known = [(m[key], m.get("share", 1.0)) for m in value or [] if m.get(key) is not None]
        weight = sum(share for _, share in known)
        if not weight:
            return None
        if name == "metallic_share":
            return float(sum(share for amount, share in known if amount >= 0.5) / weight)
        return float(sum(amount * share for amount, share in known) / weight)
    return None if value is None else float(value)


def _round(value: float) -> float:
    return float(f"{value:.4g}")


def _spread(values: list[float], ratio: bool) -> tuple[float, float]:
    """Median, and the scaled median deviation from it (in logarithms for features compared as a ratio)."""
    space = [math.log(max(value, 1e-9)) for value in values] if ratio else values
    middle = median(space)
    return middle, 1.4826 * median(abs(value - middle) for value in space)


def _distribution(name: str, assets: list[dict]) -> dict | None:
    known = [(asset["name"], value) for asset in assets if (value := feature(asset, name)) is not None]
    if not known:
        return None
    values = [value for _, value in known]
    return {
        "measured": len(known),
        "of": len(assets),
        "min": _round(min(values)),
        "median": _round(median(values)),
        "max": _round(max(values)),
    }


def _outliers(name: str, assets: list[dict]) -> list[dict]:
    known = [(asset["name"], value) for asset in assets if (value := feature(asset, name)) is not None]
    if len(known) < MIN_ASSETS_FOR_OUTLIERS:
        return []
    ratio = FEATURES[name][1]
    middle, deviation = _spread([value for _, value in known], ratio)
    # Nearly equal values would make any small difference look extreme, so a real difference is also required.
    floor = 0.12 if ratio else 0.08 if name != "material_count" else 0.5
    found = []
    for asset, value in known:
        distance = abs((math.log(max(value, 1e-9)) if ratio else value) - middle) / max(deviation, floor)
        if distance > OUTLIER:
            typical = math.exp(middle) if ratio else middle
            found.append(
                {"asset": asset, "feature": name, "value": _round(value), "typical": _round(typical),
                 "distance": round(distance, 1)}
            )  # fmt: skip
    return found


def _agreement(name: str, assets: list[dict]) -> float:
    """0 to 1: how alike the assets are in a feature, reduced when few of them could be measured."""
    values = [value for asset in assets if (value := feature(asset, name)) is not None]
    if len(values) < 2:
        return 0.0
    middle, deviation = _spread(values, FEATURES[name][1])
    if FEATURES[name][1]:
        width = math.exp(deviation) - 1
    elif name == "material_count":
        width = deviation / max(middle, 1.0)
    else:
        width = deviation * 2  # shares and roughness run from 0 to 1
    alike = 1 - min(1.0, max(0.0, (width - TIGHT) / (LOOSE - TIGHT)))
    enough = min(1.0, len(values) / 5)
    return round(alike * (len(values) / len(assets)) * enough, 3)


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _distance(first: str, second: str) -> float:
    return math.dist(_rgb(first), _rgb(second))


def _palette(assets: list[dict]) -> list[dict]:
    """Colours across the assets, close ones joined. Every asset weighs the same, whatever its size."""
    weights: dict[str, float] = {}
    users: dict[str, set[str]] = {}
    for asset in assets:
        for entry in asset.get("palette") or []:
            weights[entry["hex"]] = weights.get(entry["hex"], 0.0) + entry["share"] / len(assets)
            users.setdefault(entry["hex"], set()).add(asset["name"])
    joined: list[dict] = []
    for color in sorted(weights, key=lambda item: (-weights[item], item)):
        near = next((entry for entry in joined if _distance(entry["hex"], color) < COLOR_MATCH), None)
        if near:
            near["share"] += weights[color]
            near["assets"] |= users[color]
        else:
            joined.append({"hex": color, "share": weights[color], "assets": set(users[color])})
    return [{"hex": e["hex"], "share": round(e["share"], 4), "used_by": len(e["assets"])} for e in joined[:MAX_COLORS]]


def _share_of(values: list[Any]) -> tuple[Any, float]:
    """The commonest value and the share of the list that has it."""
    best = max(sorted(set(values), key=str), key=values.count)
    return best, values.count(best) / len(values)


def summarize(measurements: Any) -> dict:
    """Distributions and outliers as facts, readings of them as inferences, and what the evidence does not cover."""
    assets = _assets(measurements)
    distributions = {name: found for name in FEATURES if (found := _distribution(name, assets))}
    outliers = [item for name in FEATURES for item in _outliers(name, assets)]
    palette = _palette(assets)
    conventions = [asset["naming"]["convention"] for asset in assets if asset.get("naming")]
    inferences = []

    def infer(statement: str, confidence: float, basis: str) -> None:
        inferences.append({"statement": statement, "confidence": round(confidence, 2), "basis": basis})

    bevelled = distributions.get("bevelled_share")
    if bevelled and bevelled["measured"] >= 2:
        middle, agree = bevelled["median"], _agreement("bevelled_share", assets)
        kind = "bevelled" if middle >= 0.6 else "left sharp" if middle <= 0.2 else "a mix of bevelled and sharp"
        infer(f"Corners are {kind}", agree, "median bevelled share")
    density = distributions.get("triangles_per_m2")
    if density and density["measured"] >= 2:
        infer(
            f"About {density['median']:g} triangles per square metre",
            _agreement("triangles_per_m2", assets),
            "spread of triangles_per_m2",
        )
    if palette:
        shared = sum(entry["share"] for entry in palette if entry["used_by"] >= max(2, len(assets) / 2))
        infer(
            "The assets share a palette" if shared >= 0.6 else "The assets do not share one palette",
            shared if shared >= 0.6 else 1 - shared,
            "surface share of colours used by at least half of the assets",
        )
    if conventions:
        name, share = _share_of(conventions)
        if share >= 0.6 and len(conventions) >= 2:
            infer(f"Names follow {name}", share, "names of the measured assets")
    missing = [{"asset": asset["name"], "what": what} for asset in assets for what in asset.get("missing") or []]
    unmeasured = [name for name in FEATURES if name not in distributions]
    if len(assets) < MIN_ASSETS_FOR_OUTLIERS:
        missing.append({"asset": "*", "what": f"outliers: needs {MIN_ASSETS_FOR_OUTLIERS} assets, got {len(assets)}"})
    return {
        "assets": [asset["name"] for asset in assets],
        "facts": {
            "distributions": distributions,
            "palette": palette,
            "naming": {name: conventions.count(name) for name in sorted(set(conventions))},
            "rigged": sum(asset.get("rig") is not None for asset in assets),
            "outliers": outliers,
        },
        "inferences": inferences,
        "missing": missing,
        "unmeasured": unmeasured,
        "needs_review": VISUAL,
    }


def _limits(name: str, assets: list[dict]) -> dict | None:
    """The accepted range of a feature: what the assets span, a little wider, without the outliers."""
    outside = {item["asset"] for item in _outliers(name, assets)}
    values = [value for a in assets if a["name"] not in outside and (value := feature(a, name)) is not None]
    if not values:
        return None
    low, high = min(values), max(values)
    if FEATURES[name][1]:
        low, high = low / 1.25, high * 1.25
    elif name == "material_count":
        low, high = 1, high
    else:
        low, high = max(0.0, low - 0.1), min(1.0, high + 0.1)
    return {"min": _round(low), "target": _round(median(values)), "max": _round(high)}


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "style"


def propose(measurements: Any, title: str) -> dict:
    """A profile definition, a template that checks its budgets, and how far the evidence supports each part.

    Nothing is stored: create the definitions to adopt them. `ids` suggests names for them.
    """
    if not isinstance(title, str) or not title.strip():
        raise protocol.InvalidArgumentsError("Give the profile a title")
    assets = _assets(measurements)
    summary = summarize(assets)
    limits = {name: found for name in FEATURES if (found := _limits(name, assets))}
    palette = summary["facts"]["palette"]
    confidence = {name: _agreement(name, assets) for name in limits}
    if palette:
        shared = sum(entry["share"] for entry in palette if entry["used_by"] >= max(2, len(assets) / 2))
        confidence["palette"] = round(shared * min(1.0, len(assets) / 5), 3)
    style: dict[str, Any] = {"limits": limits}
    settings: dict[str, Any] = {"style": style}
    if palette:
        settings["palette"] = [entry["hex"] for entry in palette]
    if "triangles" in limits:
        settings["budgets"] = {"triangles": int(limits["triangles"]["max"])}
        if "material_count" in limits:
            settings["budgets"]["materials"] = int(limits["material_count"]["max"])
    conventions = [asset["naming"]["convention"] for asset in assets if asset.get("naming")]
    if conventions:
        name, share = _share_of(conventions)
        if share >= 0.6:
            settings["naming"] = {"convention": name}
            confidence["naming"] = round(share * min(1.0, len(conventions) / 5), 3)
    overall = round(sum(confidence.values()) / len(confidence), 3) if confidence else 0.0
    slug = _slug(title)
    names = [asset["name"] for asset in assets]
    provenance = {
        "method": "style-measure",
        "assets": names,
        "measurements_sha256": digest(assets),
        "outliers_left_out": sorted({item["asset"] for item in summary["facts"]["outliers"]}),
        "model_used": None,
    }
    profile = {
        "title": title.strip()[:200],
        "description": (
            f"Proposed from measurements of {len(assets)} assets ({', '.join(names)[:300]}); "
            f"overall confidence {overall}. Limits are the measured range, slightly widened, not a rule anyone chose."
        ),
        "settings": settings,
    }
    template = None
    if "budgets" in settings:
        arguments: dict[str, Any] = {
            "objects": [{"$param": "object"}],
            "profile": "custom",
            "overrides": {"max_triangles": {"$setting": "budgets.triangles"}},
        }
        if "materials" in settings["budgets"]:
            arguments["overrides"]["max_materials"] = {"$setting": "budgets.materials"}
        template = {
            "title": f"{title.strip()[:150]}: checked model",
            "description": "Imports a finished model, checks it against the measured budgets and exports it.",
            "profile": f"{slug}",
            "parameters": {"object": {"type": "string", "minLength": 1, "maxLength": 63}},
            "resources": {"model": {"kind": "mesh"}},
            "steps": [
                {"id": "load", "command": "import.file", "params": {"filepath": {"$resource": "model"}}},
                {
                    "id": "budget",
                    "recipe": "game-readiness",
                    "arguments": arguments,
                    "expect": {"status": {"in": ["pass", "warn"]}},
                },
                {"id": "export", "export": "glb", "file": "model.glb"},
            ],
            "outputs": {"model": {"file": "model.glb"}},
        }
    level = "high" if overall >= 0.7 else "medium" if overall >= 0.4 else "low"
    warnings = []
    if level == "low":
        warnings.append(
            "These assets do not agree on a style; measure a more coherent set, or choose the limits by hand"
        )
    if len(assets) < 5:
        warnings.append(f"Only {len(assets)} assets were measured; confidence is reduced below 5")
    return {
        "ids": {"profile": slug, "template": f"{slug}-model"},
        "profile": profile,
        "template": template,
        "confidence": {"overall": overall, "level": level, "by_feature": confidence},
        "provenance": provenance,
        "warnings": warnings,
        "needs_review": VISUAL,
        "adopted": False,
    }


def compare(profile_settings: Any, measurement: Any) -> dict:
    """Where one measured asset leaves the limits of a profile. Objective only; what needs eyes is listed apart."""
    if not isinstance(profile_settings, dict):
        raise protocol.InvalidArgumentsError("Pass the settings of a profile")
    style = profile_settings.get("style")
    limits = style.get("limits", {}) if isinstance(style, dict) else {}
    palette = profile_settings.get("palette") or []
    if not limits and not palette:
        raise protocol.InvalidArgumentsError("The profile has no 'style.limits' or 'palette' to compare with")
    if isinstance(measurement, dict) and "assets" in measurement:
        measured = _assets(measurement)
        if len(measured) != 1:
            raise protocol.InvalidArgumentsError("Compare one asset at a time")
        asset = measured[0]
    else:
        asset = _assets([measurement])[0]
    deviations, within, unknown = [], [], []
    for name in FEATURES:
        limit = limits.get(name)
        if not isinstance(limit, dict):
            continue
        value = feature(asset, name)
        if value is None:
            unknown.append(name)
        elif limit["min"] <= value <= limit["max"]:
            within.append(name)
        else:
            bound = limit["min"] if value < limit["min"] else limit["max"]
            deviations.append(
                {
                    "feature": name,
                    "value": _round(value),
                    "allowed": [limit["min"], limit["max"]],
                    "times_limit": _round(value / bound) if bound else None,
                    "direction": "below" if value < limit["min"] else "above",
                }
            )
    colors = [color for color in palette if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color)]
    if colors:
        used = asset.get("palette") or []
        if not used:
            unknown.append("palette")
        for entry in used:
            nearest = min(colors, key=lambda color: (_distance(color, entry["hex"]), color))
            distance = _distance(nearest, entry["hex"])
            if distance > COLOR_MATCH:
                deviations.append(
                    {
                        "feature": "palette",
                        "value": entry["hex"],
                        "surface_share": entry["share"],
                        "nearest": nearest,
                        "distance": round(distance, 1),
                        "allowed": COLOR_MATCH,
                    }
                )
        if used and not any(item["feature"] == "palette" for item in deviations):
            within.append("palette")
    naming = profile_settings.get("naming")
    wanted = naming.get("convention") if isinstance(naming, dict) else None
    found = (asset.get("naming") or {}).get("convention")
    if wanted and found:
        if found == wanted:
            within.append("naming")
        else:
            deviations.append({"feature": "naming", "value": found, "allowed": [wanted], "name": asset["name"]})
    return {
        "asset": asset["name"],
        "matches": not deviations,
        "deviations": deviations,
        "within": within,
        "not_measured": unknown,
        "needs_visual_judgment": VISUAL,
    }
