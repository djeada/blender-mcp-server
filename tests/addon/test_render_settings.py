"""Engine-specific guidance from render.settings_set."""

from types import SimpleNamespace

import pytest


@pytest.fixture
def scene(mock_bpy):
    scene = mock_bpy.context.scene
    scene.render = SimpleNamespace(
        engine="BLENDER_EEVEE",
        film_transparent=False,
        threads_mode="AUTO",
        threads=4,
        bl_rna=SimpleNamespace(
            properties={
                "film_transparent": SimpleNamespace(type="BOOLEAN"),
                "threads": SimpleNamespace(type="INT", hard_min=1, hard_max=1024),
            }
        ),
    )
    scene.eevee = SimpleNamespace(
        taa_render_samples=16,
        bl_rna=SimpleNamespace(
            properties={"taa_render_samples": SimpleNamespace(type="INT", hard_min=1, hard_max=4096)}
        ),
    )
    scene.cycles = SimpleNamespace(
        max_bounces=12,
        bl_rna=SimpleNamespace(properties={"max_bounces": SimpleNamespace(type="INT", hard_min=0, hard_max=1024)}),
    )
    return scene


@pytest.mark.parametrize("settings", [{"film_transparent": True}, {"threads": 2}, {"samples": 64}])
def test_eevee_omits_note_for_render_and_eevee_settings(handler, scene, settings):
    result = handler.handle("render.settings_set", {"settings": settings})

    assert result["now"] == settings
    assert "note" not in result


@pytest.mark.parametrize("settings", [{"max_bounces": 6}, {"max_bounces": 6, "film_transparent": True}])
def test_eevee_notes_cycles_settings_even_in_a_mixed_update(handler, scene, settings):
    result = handler.handle("render.settings_set", {"settings": settings})

    assert result["now"] == settings
    assert "Cycles" in result["note"]


def test_cycles_omits_note_for_its_own_settings(handler, scene):
    scene.render.engine = "CYCLES"
    result = handler.handle("render.settings_set", {"settings": {"max_bounces": 6}})

    assert scene.cycles.max_bounces == 6
    assert "note" not in result
