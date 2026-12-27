#!/usr/bin/env python3
"""Print one share of the Blender integration tests, for CI to run on its own machine.

Usage: integration_part.py 2/4

Files stay whole because the tests in one file share a Blender process. The
shares together hold every test file, including ones added after SECONDS was
measured.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests" / "integration"

# Seconds on a GitHub runner, for the slowest Blender version. They only balance
# the shares; anything missing counts as DEFAULT.
DEFAULT = 5
SECONDS = {
    "test_asset_recipes": 138,
    "test_blender_bridge": 130,
    "test_cloud_cumulus": 116,
    "test_pipeline_asset_tool": 50,
    "test_pipeline": 47,
    "test_humanoid_retarget": 41,
    "test_level_layout": 40,
    "test_humanoid_sockets": 33,
    "test_sky_recipes": 27,
    "test_sky_bake": 24,
    "test_sprites": 23,
    "test_environment_recipes": 22,
    "test_combat_motions": 19,
    "test_sculpting": 19,
    "test_pipeline_panel": 16,
    "test_scene_recipes": 14,
    "test_mesh_recipes": 12,
    "test_animation_check": 11,
    "test_render_memory": 10,
    "test_street_recipes": 10,
    "test_node_generator": 9,
}


def shares(count: int, names: list[str]) -> list[list[str]]:
    """Give the longest file left to the share with the least work so far."""
    parts: list[list[str]] = [[] for _ in range(count)]
    totals = [0] * count
    for name in sorted(names, key=lambda n: (-SECONDS.get(n, DEFAULT), n)):
        lightest = totals.index(min(totals))
        parts[lightest].append(name)
        totals[lightest] += SECONDS.get(name, DEFAULT)
    return [sorted(part) for part in parts]


def main(argv: list[str]) -> int:
    index, _, count = argv[0].partition("/") if len(argv) == 1 else ("", "", "")
    if not (index.isdecimal() and count.isdecimal() and 1 <= int(index) <= int(count)):
        print(__doc__, file=sys.stderr)
        return 2
    names = [path.stem for path in TESTS.glob("test_*.py")]
    for name in shares(int(count), names)[int(index) - 1]:
        print(f"tests/integration/{name}.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
