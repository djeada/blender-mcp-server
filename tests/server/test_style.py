"""Style summaries, proposals and comparisons: arithmetic on measurements, without Blender."""

import copy

import pytest

from blender_mcp_server.pipeline import compiler, library, resources, schemas, style
from blender_mcp_server.pipeline.store import Registry
from blender_mcp_server.shared import policy, protocol

ANY_PATH = resources.authorizer(policy.Policy())


def asset(name, *, size=1.0, triangles=500, density=100.0, bevelled=0.9, color="#7a5230", roughness=0.7, **extra):
    return {
        "name": name,
        "dimensions": [size, size * 0.8, size * 0.9],
        "triangles": triangles,
        "triangles_per_m2": density,
        "bevel": {"bevelled_share": bevelled, "relative_width": 0.03, "median_width": 0.03 * size},
        "materials": [{"name": "Wood", "color": color, "roughness": roughness, "metallic": 0.0, "share": 1.0}],
        "palette": [{"hex": color, "share": 1.0}],
        "texel_density": None,
        "naming": {"name": name, "convention": "Prefix_Name", "prefix": "Prop", "suffix": None},
        "rig": None,
        "missing": ["texel_density: no image textures"],
        **extra,
    }


COHERENT = [
    asset("Prop_Crate", triangles=480, density=95),
    asset("Prop_Barrel", size=1.1, triangles=520, density=105, bevelled=0.95, color="#7c5432"),
    asset("Prop_Stool", size=0.9, triangles=500, density=100, bevelled=0.88),
    asset("Prop_Cart", size=1.2, triangles=560, density=98, color="#785030"),
    asset("Prop_Bench", size=1.05, triangles=510, density=102, roughness=0.72),
]
MIXED = [
    asset("crate", triangles=12, density=2, bevelled=0.0, color="#ff0000", roughness=0.1),
    asset("Statue", size=9, triangles=90_000, density=3000, bevelled=0.95, color="#c0c0c0", roughness=0.9),
    asset("neon-sign", size=2, triangles=700, density=60, bevelled=0.4, color="#00ffcc", roughness=0.3),
]
for item, kind in zip(MIXED, ("lower", "PascalCase", "kebab-case"), strict=True):
    item["naming"]["convention"] = kind


def test_a_summary_keeps_facts_inferences_and_gaps_apart():
    found = style.summarize({"format": style.FORMAT, "assets": COHERENT})
    assert found["facts"]["distributions"]["triangles"] == {
        "measured": 5, "of": 5, "min": 480, "median": 510, "max": 560,
    }  # fmt: skip
    assert found["facts"]["outliers"] == [] and len(found["facts"]["palette"]) == 1  # three near browns are one
    assert found["facts"]["palette"][0]["used_by"] == 5
    statements = {item["statement"]: item["confidence"] for item in found["inferences"]}
    assert statements["Corners are bevelled"] == 1 and statements["The assets share a palette"] == 1
    assert found["unmeasured"] == ["texel_density"]
    assert {"asset": "Prop_Cart", "what": "texel_density: no image textures"} in found["missing"]
    assert found["needs_review"]


def test_an_odd_asset_is_an_outlier_and_does_not_widen_the_limits():
    odd = asset("Prop_Hero", triangles=40_000, density=9000, bevelled=0.05)
    found = style.summarize([*COHERENT, odd])["facts"]["outliers"]
    assert {(item["asset"], item["feature"]) for item in found} == {
        ("Prop_Hero", "triangles"), ("Prop_Hero", "triangles_per_m2"), ("Prop_Hero", "bevelled_share"),
    }  # fmt: skip
    proposal = style.propose([*COHERENT, odd], "Props")
    assert proposal["profile"]["settings"]["budgets"]["triangles"] == 700  # 560 * 1.25, not 40,000
    assert proposal["provenance"]["outliers_left_out"] == ["Prop_Hero"]


def test_few_assets_say_that_outliers_cannot_be_judged():
    found = style.summarize(COHERENT[:3])
    assert found["facts"]["outliers"] == []
    assert any(item["what"].startswith("outliers: needs 4") for item in found["missing"])


def test_a_coherent_set_is_trusted_and_a_mixed_one_is_not():
    coherent, mixed = style.propose(COHERENT, "Village props"), style.propose(MIXED, "Mixed bag")
    assert coherent["confidence"]["level"] == "high" and coherent["warnings"] == []
    assert mixed["confidence"]["level"] == "low" and "do not agree" in mixed["warnings"][0]
    assert mixed["confidence"]["overall"] < 0.3 < 0.8 < coherent["confidence"]["overall"]
    assert coherent["profile"]["settings"]["naming"] == {"convention": "Prefix_Name"}
    assert "naming" not in mixed["profile"]["settings"]
    assert coherent["adopted"] is False and coherent["provenance"]["model_used"] is None


def test_the_same_measurements_give_the_same_proposal_whatever_their_origin_order():
    first = style.propose(copy.deepcopy(COHERENT), "Props")
    assert first == style.propose(COHERENT, "Props")
    assert first["profile"]["settings"] == style.propose(COHERENT[::-1], "Props")["profile"]["settings"]


@pytest.mark.parametrize("assets", [COHERENT, MIXED, COHERENT[:1]])
def test_a_proposal_is_valid_and_can_be_adopted_in_a_project(tmp_path, assets):
    proposal = style.propose(assets, "Village props!")
    schemas.validate("profile", proposal["profile"])
    schemas.validate("template", proposal["template"])
    registry = Registry.create(tmp_path / "project")
    ids = proposal["ids"]
    library.create(registry, "profile", ids["profile"], proposal["profile"], None, ANY_PATH)
    library.create(registry, "template", ids["template"], proposal["template"], None, ANY_PATH)
    model = tmp_path / "crate.glb"
    model.write_bytes(b"glTF")
    library.create(registry, "resource", "crate-model", {"kind": "mesh", "file": str(model)}, None, ANY_PATH)
    definition = {
        "template": ids["template"], "parameters": {"object": "Crate"}, "resources": {"model": "crate-model"},
    }  # fmt: skip
    plan = compiler.compile_plan(registry, asset=("crate", definition))
    limits = next(step for step in plan["steps"] if step["id"] == "budget")["arguments"]["overrides"]
    assert limits["max_triangles"] == proposal["profile"]["settings"]["budgets"]["triangles"]


def test_a_held_out_asset_is_compared_by_numbers_and_taste_is_left_open():
    settings = style.propose(COHERENT, "Props")["profile"]["settings"]
    good = style.compare(settings, asset("Prop_Box", triangles=505))
    assert good["matches"] and good["deviations"] == [] and "palette" in good["within"]
    assert good["needs_visual_judgment"] and good["not_measured"] == []
    bad = style.compare(settings, {"format": style.FORMAT, "assets": [MIXED[1]]})
    found = {item["feature"]: item for item in bad["deviations"]}
    assert {"triangles", "triangles_per_m2", "largest_dimension", "palette", "naming"} <= set(found)
    assert found["triangles"]["direction"] == "above" and found["triangles"]["times_limit"] == pytest.approx(
        128.6, 1e-2
    )
    assert found["palette"]["value"] == "#c0c0c0" and found["palette"]["distance"] > 40
    assert not bad["matches"]


def test_what_was_not_measured_is_reported_not_passed():
    settings = style.propose(COHERENT, "Props")["profile"]["settings"]
    bare = asset("Prop_Bare")
    bare["materials"], bare["palette"] = [], []
    bare["bevel"] = {"bevelled_share": None, "relative_width": None}
    found = style.compare(settings, bare)
    assert set(found["not_measured"]) == {
        "bevelled_share", "bevel_relative_width", "material_count", "roughness", "metallic_share", "palette",
    }  # fmt: skip
    assert not set(found["within"]) & set(found["not_measured"])


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda: style.summarize([]), "no measured assets"),
        (lambda: style.summarize({"format": "other/1", "assets": COHERENT}), "Expected the result of style-measure"),
        (lambda: style.summarize([COHERENT[0], COHERENT[0]]), "same name"),
        (lambda: style.summarize([{"name": "A"}]), "name and dimensions"),
        (lambda: style.propose(COHERENT, " "), "title"),
        (lambda: style.compare({"palette": []}, COHERENT[0]), "to compare with"),
        (lambda: style.compare({"palette": ["#000000"]}, {"format": style.FORMAT, "assets": COHERENT}), "one asset"),
    ],
)
def test_bad_input_is_named(call, message):
    with pytest.raises(protocol.InvalidArgumentsError, match=message):
        call()
