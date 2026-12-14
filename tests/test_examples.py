"""Tests for optional example recipes and demo runners."""

import ast
import importlib.util
import json
import math
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
LIBRARY = EXAMPLES / "library"
DEMOS = EXAMPLES / "demos"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES.parent / "scripts"))
    spec = importlib.util.spec_from_file_location("run_dam_break", DEMOS / "run_dam_break.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("path", sorted(EXAMPLES.rglob("*.py")), ids=lambda path: str(path.relative_to(EXAMPLES)))
def test_example_parses(path):
    ast.parse(path.read_text(), filename=str(path))


LANDSCAPE_SCRIPTS = (
    "terrain",
    "terrain_material",
    "scatter_on_surface",
    "ocean_surface",
    "vegetation",
    "rock_variants",
)


def _top_level_source(script, name):
    source = (LIBRARY / f"{script}.py").read_text()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == name:
            return ast.get_source_segment(source, node)
    return None


@pytest.mark.parametrize("helper", ["number", "triangle_count"])
def test_landscape_scripts_keep_their_copied_helpers_identical(helper):
    """Recipes are standalone scripts, so shared helpers are copied. The copies must not drift apart."""
    copies = {script: _top_level_source(script, helper) for script in LANDSCAPE_SCRIPTS}
    copies = {script: source for script, source in copies.items() if source is not None}
    assert len(copies) >= 2, helper
    assert len(set(copies.values())) == 1, {script: hash(source) for script, source in copies.items()}


# Every recipe that can replace its own earlier output carries the same copy of the ownership helpers.
OWNING_SCRIPTS = (*LANDSCAPE_SCRIPTS, "cloud_layer")
OWNERSHIP_HELPERS = [
    "run_hash",
    "read_on_exists",
    "plain",
    "settings_of",
    "edit_signature",
    "mark_owned",
    "earlier_output",
    "drop_object",
    "remove_earlier",
    "replaced_report",
]


def _top_level_assignment(script, name):
    source = (LIBRARY / f"{script}.py").read_text()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = [node.target] if isinstance(node, ast.AugAssign) else node.targets
            if any(isinstance(target, ast.Name) and target.id == name for target in targets):
                return ast.get_source_segment(source, node)
    return None


@pytest.mark.parametrize("helper", OWNERSHIP_HELPERS)
def test_recipes_that_replace_their_output_share_one_copy_of_the_ownership_helpers(helper):
    copies = {script: _top_level_source(script, helper) for script in OWNING_SCRIPTS}
    assert all(copies.values()), {script: source is not None for script, source in copies.items()}
    assert len(set(copies.values())) == 1, {script: hash(source) for script, source in copies.items()}


@pytest.mark.parametrize("name", ["OWNER", "UNSTABLE"])
def test_recipes_that_replace_their_output_share_the_ownership_constants(name):
    copies = {script: _top_level_assignment(script, name) for script in OWNING_SCRIPTS}
    assert all(copies.values()), {script: source is not None for script, source in copies.items()}
    assert len(set(copies.values())) == 1, copies


@pytest.mark.parametrize("script", [*LANDSCAPE_SCRIPTS, "cloud_layer"])
def test_recipes_that_replace_their_output_list_on_exists_in_the_manifest_and_the_docstring(script):
    recipe_id = script.replace("_", "-")
    manifest = json.loads((ROOT / "src/blender_mcp_server/recipes.json").read_text())
    entry = next(item for item in manifest["recipes"] if item["id"] == recipe_id)
    assert entry["input_schema"]["properties"]["on_exists"]["enum"] == ["error", "replace"]
    assert "replaced" in entry["output_schema"]["properties"]
    assert "on_exists (str)" in ast.get_docstring(ast.parse((LIBRARY / f"{script}.py").read_text()))


@pytest.mark.parametrize("script", LANDSCAPE_SCRIPTS)
def test_landscape_scripts_stand_alone(script):
    """Only the documented injected helpers may be used without a definition, and nothing is imported from the repo."""
    tree = ast.parse((LIBRARY / f"{script}.py").read_text())
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    } | {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert not {name for name in imported if name.startswith(("blender_mcp", "addon", "scripts", "tests"))}, script


class TestDamBreakDemo:
    def test_demo_scripts_avoid_mesh_primitive_operators(self):
        for filename in ("dam_break_scene.py", "run_dam_break.py"):
            assert "bpy.ops.mesh.primitive_" not in (DEMOS / filename).read_text()

    def test_runner_builds_correct_steps(self, runner):
        steps = runner.build_steps(str(LIBRARY))
        assert len(steps) >= 11
        labels = [step["label"].lower() for step in steps]
        for label in ("frame range", "fluid domain", "camera", "collider", "rigid"):
            assert any(label in actual for actual in labels)
        assert any("keyframe" in actual or "dolly" in actual for actual in labels)

    def test_runner_script_paths_exist(self, runner):
        for step in runner.build_steps(str(LIBRARY)):
            if step["method"] == "script":
                assert Path(step["script_path"]).is_file()

    def test_runner_stops_on_inner_script_error(self, runner):
        with patch.object(runner, "exec_inline", return_value={"success": True, "result": {"error": "boom"}}):
            assert runner.run_demo("127.0.0.1", 9876, str(LIBRARY), dry_run=False) == 1

    def test_exec_script_sends_inline_code(self, runner, tmp_path):
        script = tmp_path / "sample.py"
        script.write_text("__result__ = {'ok': True}\n")
        with patch.object(runner, "send_command", return_value={"success": True}) as send:
            runner.exec_script(str(script), {"x": 1})
        send.assert_called_once_with("python.execute", {"code": script.read_text(), "args": {"x": 1}})


@pytest.fixture
def example_bpy(monkeypatch):
    bpy = MagicMock()
    source = SimpleNamespace(name="Cube", rotation_euler=(0, 0, 0), scale=(1, 1, 1), data=object())
    source.copy = lambda: SimpleNamespace(data=source.data)
    bpy.data.objects.get.side_effect = lambda name: source if name == "Cube" else None
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    return bpy


def execute_recipe(filename, args):
    return runpy.run_path(str(LIBRARY / filename), init_globals={"args": args})["__result__"]


class TestScatterExample:
    def test_scatter_stays_in_disk_and_shares_mesh(self, example_bpy):
        result = execute_recipe("scatter_objects.py", {"source": "Cube", "count": 5, "radius": 2.0, "seed": 1})
        assert result["source"] == "Cube"
        assert result["count"] == 5
        assert len(set(result["names"])) == 5
        copies = [call.args[0] for call in example_bpy.context.scene.collection.objects.link.call_args_list]
        assert len(copies) == 5
        for obj in copies:
            assert math.hypot(*obj.location[:2]) <= 2.0
            assert obj.location[2] == 0
            assert obj.data is example_bpy.data.objects.get("Cube").data

    @pytest.mark.parametrize(
        "args",
        [
            {"count": 501},
            {"count": 0},
            {"scale_min": 2.0, "scale_max": 1.0},
            {"radius": -1},
            {"radius": float("nan")},
            {"source": "Missing"},
        ],
    )
    def test_invalid_input_creates_no_copies(self, example_bpy, args):
        with pytest.raises(ValueError):
            execute_recipe("scatter_objects.py", {"source": "Cube", **args})
        example_bpy.context.scene.collection.objects.link.assert_not_called()


class TestEmissiveMaterialExample:
    def test_material_color_and_strength(self, example_bpy):
        example_bpy.data.materials.new.return_value.name = "Glow"
        result = execute_recipe("create_emissive_material.py", {"emission_color": [0, 1, 1], "emission_strength": 8})
        assert result == {"name": "Glow", "emission_color": [0, 1, 1, 1], "emission_strength": 8}
        bsdf = example_bpy.data.materials.new.return_value.node_tree.nodes.get.return_value
        assert bsdf.inputs.get.return_value.default_value == [0, 1, 1, 1]
        assert bsdf.inputs["Emission Strength"].default_value == 8


def _marked_block(path, name):
    text = path.read_text(encoding="utf-8")
    start, end = f"# --- {name}: begin\n", f"# --- {name}: end\n"
    assert text.count(start) == 1 and text.count(end) == 1, (path.name, name)
    return text[text.index(start) : text.index(end) + len(end)]


@pytest.mark.parametrize(
    ("addon_file", "name"), [("render_estimate.py", "estimate"), ("resources.py", "memory")], ids=["estimate", "memory"]
)
def test_render_frames_carries_an_identical_copy_of_the_memory_code(addon_file, name):
    """The recipe runs alone in a fresh Blender, so it holds its own copy of what the add-on measures with."""
    addon = _marked_block(ROOT / "addon" / addon_file, name)
    recipe = _marked_block(LIBRARY / "render_frames.py", name)
    assert recipe == addon, f"the {name} block in render_frames.py has drifted from addon/{addon_file}"
