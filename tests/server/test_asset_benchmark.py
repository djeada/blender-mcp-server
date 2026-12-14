"""The asset benchmark: briefs, result contract and the deterministic rubric, without Blender."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("asset_benchmark", ROOT / "scripts" / "asset_benchmark.py")
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def test_committed_briefs_and_results_are_consistent():
    assert bench.validate() == []
    results = [json.loads(path.read_text()) for path in bench.RESULTS.glob("*.json")]
    covered = {(r["brief"], r["variant"]) for r in results}
    categories = {bench.briefs()[brief]["category"] for brief, _ in covered}
    assert {"organic", "hard_surface", "lighting"} <= categories
    for brief, variant in covered:
        if variant == "enhanced":
            assert (brief, "baseline") in covered, brief


def test_the_briefs_cover_the_requested_cases():
    known = bench.briefs()
    assert len(known) >= 11
    assert {
        "stylized-sword",
        "barrel",
        "humanoid-head",
        "low-poly-orc",
        "rigged-humanoid",
        "medieval-house",
        "procedural-tree",
        "material-chart",
        "reflective-product",
    } <= set(known)
    for brief in known.values():
        if brief["scripted"]:
            assert bench.workflow(brief["id"], "baseline")[0] and bench.workflow(brief["id"], "enhanced")[0]


def _result(name):
    return json.loads((bench.RESULTS / name).read_text())


def test_a_tampered_score_or_unknown_brief_is_reported(tmp_path):
    result = _result("barrel-enhanced.json")
    tampered = copy.deepcopy(result)
    tampered["score"]["total"] = 100.0
    unknown = {**copy.deepcopy(result), "brief": "space-ship"}
    wrong_shape = copy.deepcopy(result)
    wrong_shape["metrics"]["triangles"] = -1
    for index, data in enumerate((tampered, unknown, wrong_shape)):
        (tmp_path / f"{index}.json").write_text(json.dumps(data))
    problems = bench.validate(sorted(tmp_path.glob("*.json")))
    assert any("differs from the rubric" in p for p in problems)
    assert any("unknown brief" in p for p in problems)
    assert any(p.startswith("2.json") for p in problems)


def test_asset_scores_follow_the_rubric():
    brief = bench.briefs()["rigged-humanoid"]
    perfect = {
        "objects": 1,
        "triangles": 5000,
        "closed_fraction": 1,
        "uv_fraction": 1,
        "material_fraction": 1,
        "materials": 1,
        "rigged": True,
        "readiness": {"pass": 10, "warn": 0, "fail": 0, "not_checked": 2, "exception": 0},
    }
    assert bench.score(brief, perfect)["total"] == 100.0
    unrigged = bench.score(brief, {**perfect, "rigged": False})
    assert unrigged["total"] == pytest.approx(100 - 10 / 1.0, abs=0.1)
    heavy = bench.score(brief, {**perfect, "triangles": 80_000})
    assert heavy["parts"]["budget"] == 0.5
    warned = bench.score(
        brief, {**perfect, "readiness": {"pass": 5, "warn": 5, "fail": 0, "not_checked": 0, "exception": 0}}
    )
    assert warned["parts"]["readiness"] == 0.75
    prop = bench.briefs()["barrel"]
    assert "rig" not in bench.score(prop, {**perfect, "materials": 2})["parts"]


def test_lighting_scores_follow_the_rubric():
    brief = bench.briefs()["material-chart"]
    good = {"display_mean": 0.4, "stops": 5.0, "clipped": 0.0, "separation": 1.6, "coverage": 0.1, "hints": []}
    assert bench.score(brief, good)["total"] == 100.0
    dark = bench.score(brief, {**good, "display_mean": 0.125})
    assert dark["parts"]["exposure"] == 0.5
    assert bench.score(brief, {**good, "separation": 1.0})["parts"]["separation"] == 0.0
    assert bench.score(brief, {**good, "separation": None})["parts"]["separation"] == 1.0
    assert bench.score(brief, {**good, "clipped": 0.12})["parts"]["clipping"] == 0.0


def test_runs_against_blender_need_an_explicit_live_flag(capsys):
    with pytest.raises(SystemExit):
        bench.parse_arguments(["run"])
    with pytest.raises(SystemExit):
        bench.parse_arguments(["model", "--live"])
    assert bench.parse_arguments(["run", "--live"]).variants == "baseline,enhanced"


# -- scene briefs: streets and an island ------------------------------------------------------------------

SCENES = ("street-day", "street-night-wet", "tropical-island")
scenes = bench._scenes()


def _tools():
    import asyncio

    from blender_mcp_server.server import mcp

    return {tool.name: tool for tool in asyncio.run(mcp.list_tools())}


def _recipes():
    data = json.loads((ROOT / "src" / "blender_mcp_server" / "recipes.json").read_text())
    return {item["id"]: item for item in data["recipes"]}


def test_the_scene_briefs_are_versioned_and_complete():
    known = bench.briefs()
    assert set(SCENES) <= set(known)
    for name in SCENES:
        brief = known[name]
        assert brief["kind"] == "scene" and brief["revision"] >= 1 and brief["scripted"]
        assert {"location", "look_at", "lens"} <= set(brief["camera"])  # the fixed camera is part of the brief
        assert brief["look"]["requires"] and brief["render"]["resolution"]
        assert scenes.check_brief(brief) == []
    assert "shore" in known["tropical-island"]["criteria"] and "shore" not in known["street-day"]["criteria"]
    assert known["street-night-wet"]["look"]["wetness"][0] > known["street-day"]["look"]["wetness"][1]


def test_a_malformed_scene_brief_is_reported():
    brief = copy.deepcopy(bench.briefs()["street-day"])
    brief["criteria"]["budgets"]["triangles"] = [5, 5]
    brief["criteria"]["visible"]["road"]["match"] = "("
    brief["criteria"]["scale"][0]["axis"] = "w"
    del brief["camera"]["lens"]
    problems = scenes.check_brief(brief)
    assert any("triangles range is empty" in p for p in problems)
    assert any("not a regular expression" in p for p in problems)
    assert any("scale rule" in p for p in problems)
    assert any("camera needs" in p for p in problems)
    assert any(
        "criteria lack 'exposure'" in p
        for p in scenes.check_brief({"id": "x", "criteria": {"budgets": {}}, "camera": {}, "render": {}})
    )


@pytest.mark.parametrize("name", SCENES)
@pytest.mark.parametrize("variant", ["baseline", "enhanced"])
def test_scripted_sequences_are_staged_deterministic_and_use_real_tools(name, variant):
    from jsonschema import Draft202012Validator

    brief = bench.briefs()[name]
    stages = scenes.sequence(brief, variant)
    assert [stage for stage, _ in stages] == list(scenes.STAGES)
    assert json.dumps(stages, sort_keys=True) == json.dumps(scenes.sequence(brief, variant), sort_keys=True)
    flat, extra = bench.workflow(name, variant)
    assert flat == [call for _, calls in stages for call in calls] and sum(n for _, n in extra["stages"]) == len(flat)
    tools, recipes = _tools(), _recipes()
    for tool, arguments in [scenes.camera_call(brief), *flat]:
        assert tool in tools, tool
        assert not list(Draft202012Validator(tools[tool].inputSchema).iter_errors(arguments)), (tool, arguments)
        if (
            tool == "blender_recipe_run"
        ):  # the recipe's own contract, so a recipe change cannot silently break a sequence
            recipe = recipes[arguments["recipe"]]
            errors = list(Draft202012Validator(recipe["input_schema"]).iter_errors(arguments["arguments"]))
            assert not errors, (arguments["recipe"], errors[:1])
    seeds = scenes.manifest(brief, variant)["seeds"]
    assert bool(seeds) == (variant == "enhanced")  # recipes are seeded; typed baseline tools have nothing to seed


def _recipe_calls(brief, variant):
    return [c for _, calls in scenes.sequence(brief, variant) for c in calls if c[0] == "blender_recipe_run"]


def test_the_enhanced_scenes_use_the_recipe_catalog_and_the_baselines_do_not():
    for name in SCENES:
        brief = bench.briefs()[name]
        assert _recipe_calls(brief, "baseline") == [] and len(_recipe_calls(brief, "enhanced")) >= 5
    island = {
        c[1]["recipe"]
        for _, calls in scenes.sequence(bench.briefs()["tropical-island"], "enhanced")
        for c in calls
        if c[0] == "blender_recipe_run"
    }
    assert {"terrain", "terrain-material", "ocean-surface", "scatter-on-surface", "sky-weather"} <= island


def test_the_measurement_scripts_are_valid_python_with_their_data_filled_in():
    for name in SCENES:
        code = scenes.measure_code(bench.briefs()[name])
        compile(code, name, "exec")
        assert "__SPEC__" not in code and name not in code
    compile(scenes.exposure_code("/tmp/render.png"), "exposure", "exec")
    compile(scenes.RESET, "reset", "exec")


GOOD = {
    "objects": 100,
    "triangles": 200_000,
    "materials": 8,
    "material_fraction": 1.0,
    "image_fraction": 1.0,
    "image_megapixels": 4.0,
    "uv_required": 3,
    "uv_fraction": 1.0,
    "contact": {"tolerance": 0.06, "groups": {"Furniture": {"objects": 20, "touching": 20, "median_gap": 0.0}}},
    "shore": None,
    "camera": {
        "present": True,
        "groups": {
            "road": {"objects": 1, "visible": 1},
            "buildings": {"objects": 10, "visible": 8},
            "furniture": {"objects": 20, "visible": 15},
        },
    },
    "scale": [
        {"match": "^Street", "axis": "x", "extent": 15.0},
        {"match": "^(Right|Left|End)", "axis": "z", "extent": 30.0},
    ],
    "exposure": {"display_mean": 0.4, "stops": 5.0, "clipped": 0.0, "crushed": 0.01},
    "reproducible": True,
    "digest": "abc",
}


def _scene_score(**changes):
    brief = bench.briefs()["street-day"]
    metrics = {**copy.deepcopy(GOOD), **changes}
    return bench.score(brief, metrics)


def test_scene_scores_follow_the_rubric_and_every_check_can_fail():
    assert _scene_score()["total"] == 100.0
    parts = _scene_score()["parts"]
    assert "shore" not in parts  # not asked for, so not given for free
    floating = _scene_score(
        contact={"tolerance": 0.06, "groups": {"Furniture": {"objects": 20, "touching": 10, "median_gap": 0.5}}}
    )
    assert floating["parts"]["contact"] == 0.5 and floating["total"] < 100
    assert (
        _scene_score(contact={"tolerance": 0.06, "groups": {}})["parts"]["contact"] == 0.0
    )  # nothing placed is not contact
    no_road = copy.deepcopy(GOOD["camera"])
    no_road["groups"]["road"] = {"objects": 0, "visible": 0}
    assert _scene_score(camera=no_road)["parts"]["camera"] == pytest.approx(2 / 3, abs=1e-3)
    assert _scene_score(camera={"present": False, "groups": {}})["parts"]["camera"] == 0.0
    assert _scene_score(triangles=100)["parts"]["budget"] < 0.01
    assert _scene_score(triangles=30_000_000)["parts"]["budget"] < 0.1
    assert _scene_score(image_megapixels=128.0)["parts"]["budget"] == 0.5
    assert (
        _scene_score(scale=[{"match": "^Street", "axis": "x", "extent": 40.0}, GOOD["scale"][1]])["parts"]["scale"]
        == 0.5
    )
    assert (
        _scene_score(scale=[{"match": "^Street", "axis": "x", "extent": None}, GOOD["scale"][1]])["parts"]["scale"]
        == 0.5
    )
    assert _scene_score(material_fraction=0.5)["parts"]["materials"] == 0.75
    assert _scene_score(uv_fraction=0.5)["parts"]["uv"] == 0.5
    assert "uv" not in _scene_score(uv_required=0, uv_fraction=1.0)["parts"]  # procedural materials need no UVs
    bright = _scene_score(exposure={"display_mean": 0.95, "stops": 5.0, "clipped": 0.3, "crushed": 0.0})
    assert bright["parts"]["exposure"] == 0.0 and bright["parts"]["clipping"] == 0.0
    assert (
        _scene_score(exposure={"display_mean": 0.4, "stops": 0.0, "clipped": 0.0, "crushed": 0.0})["parts"]["contrast"]
        == 0.0
    )
    assert _scene_score(reproducible=False)["parts"]["reproducible"] == 0.0
    assert "reproducible" not in _scene_score(reproducible=None)["parts"]  # a model's run cannot be replayed


def test_the_island_brief_checks_water_and_shore():
    brief = bench.briefs()["tropical-island"]
    metrics = {
        **copy.deepcopy(GOOD),
        "triangles": 900_000,
        "contact": {"tolerance": 0.4, "groups": {"Palms": {"objects": 10, "touching": 10, "median_gap": 0.0}}},
        "camera": {"present": True, "groups": {k: {"objects": 5, "visible": 5} for k in ("island", "ocean", "palms")}},
        "scale": [{"match": "^Isle$", "axis": "x", "extent": 420.0}, {"match": "^Palms$", "axis": "z", "extent": 9.0}],
        "shore": {"water": True, "spans": True, "covers": True, "land_fraction": 0.4},
    }
    assert bench.score(brief, metrics)["parts"]["shore"] == 1.0
    for change, expected in (
        ({"water": False}, 0.75),
        ({"spans": False}, 0.75),
        ({"covers": False}, 0.75),
        ({"land_fraction": 0.95}, 0.75),
    ):
        assert bench.score(brief, {**metrics, "shore": {**metrics["shore"], **change}})["parts"]["shore"] == expected
    assert bench.score(brief, {**metrics, "shore": None})["parts"]["shore"] == 0.0


def test_committed_scene_results_are_paired_scripted_and_reproducible():
    known = bench.briefs()
    for name in SCENES:
        pair = {v: _result(f"{name}-{v}.json") for v in ("baseline", "enhanced")}
        for result in pair.values():
            assert result["kind"] == "scene" and result["autonomy"] == {"mode": "scripted", "python": "recipe-only"}
            assert (
                result["metrics"]["reproducible"] is True
                and result["manifest"]["brief_revision"] == known[name]["revision"]
            )
            assert [p["stage"] for p in result["previews"]] == list(scenes.STAGES)
            assert result["render_settings"]["engine"] == "CYCLES" and result["calls"] > 0
            assert result["visual_review"]["status"] in ("unreviewed", "reviewed")
        assert pair["enhanced"]["calls"] < pair["baseline"]["calls"] or name == "street-day"  # recipes need fewer calls
        assert pair["enhanced"]["metrics"]["triangles"] > pair["baseline"]["metrics"]["triangles"]
        assert pair["enhanced"]["score"]["total"] >= pair["baseline"]["score"]["total"]


def test_a_changed_manifest_render_or_review_is_reported(tmp_path):
    result = _result("street-day-enhanced.json")
    changed = copy.deepcopy(result)
    changed["manifest"]["stages"][0]["calls"][0]["arguments"]["arguments"]["length"] = 99
    swapped = copy.deepcopy(result)
    swapped["render_sha256"][swapped["renders"][0]] = "0" * 64
    missing = copy.deepcopy(result)
    missing["render_sha256"].pop(missing["previews"][0]["path"])
    stale = copy.deepcopy(result)
    stale["manifest"]["brief_revision"] = 7
    liar = copy.deepcopy(result)
    liar["autonomy"]["mode"] = "autonomous"
    brief = bench.briefs()["street-day"]
    for broken, text in (
        (changed, "manifest is not what"),
        (swapped, "not the render that was measured"),
        (missing, "render_sha256 does not list"),
        (stale, "manifest is not what"),
        (liar, "autonomy.mode"),
    ):
        assert any(text in p for p in scenes.check_result(brief, broken, bench.BENCH)), text


def test_a_visual_review_must_match_the_render_it_judged():
    result = _result("street-day-enhanced.json")
    brief = bench.briefs()["street-day"]
    final = result["renders"][0]
    scales = [s for s in scenes.REVIEW_SCALES if s != "vegetation"]
    review = {
        "status": "reviewed",
        "reviewer": "a person",
        "final_sha256": result["render_sha256"][final],
        "scores": dict.fromkeys(scales, 2),
    }
    good = {**copy.deepcopy(result), "visual_review": review}
    assert scenes.check_result(brief, good, bench.BENCH) == []
    for change, text in (
        ({"final_sha256": "1" * 64}, "different render"),
        ({"reviewer": ""}, "names its reviewer"),
        ({"scores": dict.fromkeys(scales[:-1], 2)}, "must score exactly"),
        ({"scores": {**dict.fromkeys(scales, 2), "vegetation": 3}}, "must score exactly"),
    ):
        bad = {**copy.deepcopy(result), "visual_review": {**review, **change}}
        assert any(text in p for p in scenes.check_result(brief, bad, bench.BENCH)), change
    island = bench.briefs()["tropical-island"]
    needed = {**review, "scores": dict.fromkeys(scenes.REVIEW_SCALES, 2)}
    island_result = _result("tropical-island-enhanced.json")
    needed["final_sha256"] = island_result["render_sha256"][island_result["renders"][0]]
    assert (
        scenes.check_result(island, {**island_result, "visual_review": needed}, bench.BENCH) == []
    )  # vegetation counts here


def test_scene_results_are_validated_through_the_schema(tmp_path):
    result = _result("tropical-island-enhanced.json")
    broken = copy.deepcopy(result)
    del broken["visual_review"]
    odd = copy.deepcopy(result)
    odd["visual_review"] = {"status": "approved"}
    stats = copy.deepcopy(result)
    stats["metrics"]["exposure"]["clipped"] = 2
    for index, data in enumerate((broken, odd, stats)):
        (tmp_path / f"{index}.json").write_text(json.dumps(data))
    problems = bench.validate(sorted(tmp_path.glob("*.json")))
    assert len([p for p in problems if p.startswith(("0.json", "1.json", "2.json"))]) >= 3


def test_the_default_run_includes_the_scene_briefs_and_runs_stay_opt_in():
    scripted = [name for name, brief in bench.briefs().items() if brief["scripted"]]
    assert set(SCENES) <= set(scripted)
    assert bench.parse_arguments(["run", "--briefs", "street-day", "--live"]).briefs == "street-day"
