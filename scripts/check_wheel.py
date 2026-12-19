"""Smoke-test an installed wheel: packaged data must load without the source checkout.

Usage (with the wheel installed in the interpreter that runs this): python scripts/check_wheel.py
"""

import json
import sys
from pathlib import Path

from blender_mcp_server import acquire, knowledge, recipes
from blender_mcp_server.pipeline import library
from blender_mcp_server.server import mcp
from blender_mcp_server.shared import ADDON_PATH

REPOSITORY = Path(__file__).resolve().parents[1]


def main() -> int:
    installed = Path(knowledge.__file__).resolve()
    if installed.is_relative_to(REPOSITORY / "src"):
        print("Install the wheel first; this imported the source checkout.", file=sys.stderr)
        return 1
    guides = knowledge.guides()
    layouts = json.loads((installed.parent / "lighting_rigs.json").read_text(encoding="utf-8"))
    for flow in knowledge.workflows()["workflows"]:
        for stage in flow["stages"]:
            for args in stage.get("suggested_arguments", {}).values():
                if "rig" in args:
                    assert args["rig"] in layouts
            for link in stage["guides"]:
                guide, section = link.split("#")
                assert guides[guide].sections[section].text
    assert any(recipe.category == "asset" for recipe in recipes.catalog().values()), "assets.json is not packaged"
    for recipe in recipes.catalog().values():
        assert recipe.path.is_relative_to(installed.parent.parent), recipe.path
        compile(recipe.source(), recipe.file, "exec")
        recipe.arguments(recipe.examples[0])
    assert (ADDON_PATH / "script_source.py").is_file()
    assert (ADDON_PATH / "job_state.py").is_file()
    assert (ADDON_PATH / "mesh.py").is_file()
    assert (ADDON_PATH / "pipeline.py").is_file()
    assert library.example_names(), "pipeline examples are not packaged"
    assert {"polyhaven", "manifest"} <= set(acquire.PROVIDERS), "the acquisition providers are not packaged"
    for name in library.example_names():
        assert library.example(name, None)["definitions"]
    print(
        f"OK: {len(guides)} guides, {len(recipes.catalog())} recipes and {len(mcp._tool_manager._tools)} tools "
        f"load from {installed.parent.parent}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
