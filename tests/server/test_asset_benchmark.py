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
