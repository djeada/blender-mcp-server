"""Luminance statistics for lighting previews: numbers and heuristics on known images."""

import importlib.util
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

_spec = importlib.util.spec_from_file_location(
    "image_stats", Path(__file__).resolve().parents[2] / "addon" / "image_stats.py"
)
image_stats = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(image_stats)


def _image(value, size=32):
    return np.full((size, size, 3), value, dtype=np.float32)


def _mask(size=32):
    mask = np.zeros((size, size), dtype=bool)
    mask[8:24, 8:24] = True
    return mask


def test_a_dark_subject_on_a_bright_background_reads_dark_and_separated():
    display, linear = _image(0.9), _image(0.8)
    mask = _mask()
    display[mask], linear[mask] = 0.08, 0.01
    report = image_stats.analyze(np, display, linear, mask, "AgX")
    assert report["subject"]["pixels"] == 256
    assert report["subject_coverage"] == 0.25
    assert report["subject"]["display_mean"] == pytest.approx(0.08, abs=1e-4)
    assert report["background"]["display_mean"] == pytest.approx(0.9, abs=1e-4)
    assert any("dark" in hint for hint in report["hints"])
    assert not any("separate" in hint for hint in report["hints"])
    assert sum(report["histogram"]) == pytest.approx(1.0, abs=1e-3)


def test_clipping_is_attributed_to_the_view_transform_only_when_linear_light_exceeds_one():
    display, linear = _image(1.0), _image(4.0)
    mask = _mask()
    standard = image_stats.analyze(np, display, linear, mask, "Standard")
    assert standard["subject"]["clipped_fraction"] == 1.0
    assert standard["subject"]["above_one_fraction"] == 1.0
    assert any("clipping view transform" in hint for hint in standard["hints"])
    saturated = image_stats.analyze(np, display, _image(0.9), mask, "Standard")
    assert any("bright or saturated" in hint for hint in saturated["hints"])


def test_flat_lighting_and_poor_separation_are_hinted():
    display, linear = _image(0.5), _image(0.2)
    report = image_stats.analyze(np, display, linear, _mask(), "AgX")
    assert report["subject"]["dynamic_range_stops"] == 0.0
    assert any("flat" in hint for hint in report["hints"])
    assert any("separate" in hint for hint in report["hints"])
    assert all(hint.startswith("Heuristic") for hint in report["hints"])


def test_dynamic_range_spans_the_subject_in_stops():
    linear = np.ones((32, 32, 3), dtype=np.float32)
    linear[:, :16] = 1 / 64
    report = image_stats.summarize(np, np.clip(linear, 0, 1), linear)
    assert report["dynamic_range_stops"] == pytest.approx(6.0, abs=0.01)
    assert report["linear_max"] == pytest.approx(1.0)


def test_an_empty_subject_reports_no_pixels():
    mask = np.zeros((8, 8), dtype=bool)
    report = image_stats.analyze(np, _image(0.5, 8), _image(0.2, 8), mask, "AgX")
    assert report["subject"] == {"pixels": 0}
    assert report["hints"] == ["The subject covers no pixel; statistics describe only the background"]
