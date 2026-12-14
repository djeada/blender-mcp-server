"""Argument checks for scene.query. The geometry itself runs against a real Blender in tests/integration."""

import pytest


def test_the_query_is_read_only_and_allowed_in_a_batch(handler):
    assert "scene.query" not in handler.mutation_commands
    from addon import batch

    assert "scene.query" in batch.BATCH_COMMANDS


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({}, "Missing required parameter: operation"),
        ({"operation": "teleport"}, "Unknown operation 'teleport'. Choose from: surface_sample, project"),
        ({"operation": "surface_sample", "surfaces": ["Ground"]}, "'points' must list 1 to 2000 \\[x, y\\] pairs"),
        ({"operation": "surface_sample", "points": [[1, 2, 3]], "surfaces": ["G"]}, "points\\[1\\] must be 2 finite"),
        ({"operation": "surface_sample", "points": [[1, "a"]], "surfaces": ["G"]}, "points\\[1\\] must be 2 finite"),
        ({"operation": "surface_sample", "points": [[1, float("inf")]], "surfaces": ["G"]}, "must be 2 finite"),
        ({"operation": "surface_sample", "points": [[0, 0]] * 2001, "surfaces": ["G"]}, "1 to 2000"),
        ({"operation": "surface_sample", "points": [[0, 0]]}, "'surfaces' is required"),
        ({"operation": "surface_sample", "points": [[0, 0]], "surfaces": []}, "'surfaces' must list 1 to 500"),
        ({"operation": "surface_sample", "points": [[0, 0]], "surfaces": [3]}, "'surfaces' must list 1 to 500"),
        ({"operation": "clearance", "points": [[0, 0, 0]], "objects": ["A"]}, "must list 2 to 2000"),
        ({"operation": "bounds"}, "'objects' is required"),
        ({"operation": "bounds", "objects": "Cube"}, "must be a list"),
        ({"operation": "bounds", "objects": ["A"], "limit": 0}, "'limit' must be greater than 0"),
        ({"operation": "clearance", "points": [[0, 0, 0], [1, 0, 0]], "margin": -1}, "'margin' must be at least 0"),
        ({"operation": "clearance", "points": [[0, 0, 0], [1, 0, 0]], "step": 0}, "'step' must be greater than 0"),
        ({"operation": "bounds", "objects": ["A"], "colour": 1}, "Unknown parameters: 'colour'"),
    ],
)
def test_bad_arguments_are_rejected_with_the_reason_before_anything_is_read(handler, params, message):
    with pytest.raises(ValueError, match=message):
        handler.handle("scene.query", params)
