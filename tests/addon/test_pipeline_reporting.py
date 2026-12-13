"""A pipeline step that reports which operation stopped it, for replaying a journal."""

import importlib
from types import SimpleNamespace

import pytest


@pytest.fixture
def pipeline(addon_module, mock_bpy, monkeypatch):
    module = importlib.import_module("addon.pipeline")
    protocol = importlib.import_module("addon.protocol")
    mock_bpy.app.version_string = "9.9.9"
    saved = []
    monkeypatch.setattr(module.project, "save", lambda params, **kwargs: saved.append(params["filepath"]))
    monkeypatch.setattr(module, "_keep_unused", lambda: None)
    module.saved = saved
    module.protocol = protocol
    return module


def run_with(pipeline, results, request):
    """Run a step whose operations return (or raise) the given outcomes in order."""
    queue = list(results)
    calls = []

    def perform(handler, operation):
        calls.append(operation["name"])
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    pipeline._perform = perform
    request = {"operations": [{"name": f"op{i}", **extra} for i, extra in enumerate(request.pop("extras"))], **request}
    return pipeline.run(SimpleNamespace(policy=None), request), calls


def test_a_step_without_the_flag_raises_as_before(pipeline):
    with pytest.raises(ValueError, match="bad"):
        run_with(pipeline, [{"ok": 1}, ValueError("bad")], {"extras": [{}, {}]})


def test_a_failing_operation_ends_the_step_with_a_report_that_keeps_the_earlier_results(pipeline):
    report, calls = run_with(
        pipeline,
        [{"height_hash": "h", "big": list(range(100))}, ValueError("size is wrong"), {"never": 1}],
        {"extras": [{}, {}, {}], "report_failure": True, "save_to": "/x.blend"},
    )
    assert calls == ["op0", "op1"]  # the third never ran
    assert report["results"] == [{"hashes": {"height_hash": "h"}, "keys": ["big", "height_hash"]}]
    assert report["failed"] == {"operation": 1, "code": "invalid_arguments", "error": "size is wrong"}
    assert pipeline.saved == [] and report["blender_version"] == "9.9.9"


def test_the_error_code_is_the_one_the_operation_would_have_raised_alone(pipeline):
    for exc, code in (
        (PermissionError("outside approved"), "permission_denied"),
        (FileNotFoundError("gone"), "not_found"),
        (RuntimeError("secret internals"), "command_failed"),
    ):
        report, _ = run_with(pipeline, [exc], {"extras": [{}], "report_failure": True})
        assert report["failed"]["code"] == code
    assert "secret internals" not in report["failed"]["error"]  # unexpected errors keep their detail out of the report


def test_an_operation_that_returns_other_values_than_expected_stops_the_step(pipeline):
    report, calls = run_with(
        pipeline,
        [{"height_hash": "new", "placement_hash": "p"}, {"x": 1}],
        {
            "extras": [{"expect": {"height_hash": "old", "placement_hash": "p"}}, {}],
            "report_failure": True,
            "save_to": "/x.blend",
        },
    )
    assert calls == ["op0"]
    assert report["failed"] == {"operation": 0, "code": "diverged", "error": "height_hash: expected old, got new"}
    assert report["results"] == [
        {"hashes": {"height_hash": "new", "placement_hash": "p"}, "keys": ["height_hash", "placement_hash"]}
    ]
    assert pipeline.saved == []


def test_expected_values_that_all_match_let_the_step_finish_and_save(pipeline):
    report, calls = run_with(
        pipeline,
        [{"height_hash": "h", "n": 1}, "not a dict"],
        {"extras": [{"expect": {"height_hash": "h"}}, {}], "report_failure": True, "save_to": "/out.blend"},
    )
    assert calls == ["op0", "op1"] and report["failed"] is None and pipeline.saved == ["/out.blend"]
    assert report["results"][1] == {"type": "str"}


def test_an_operation_with_nothing_to_compare_cannot_meet_an_expectation(pipeline):
    report, _ = run_with(pipeline, ["text"], {"extras": [{"expect": {"height_hash": "h"}}], "report_failure": True})
    assert report["failed"]["code"] == "diverged" and "no fields to compare" in report["failed"]["error"]
    report, _ = run_with(
        pipeline, [{"other": 1}], {"extras": [{"expect": {"height_hash": "h"}}], "report_failure": True}
    )
    assert "height_hash: expected h, got None" in report["failed"]["error"]


def test_start_empty_clears_the_scene_first_in_both_modes(pipeline, mock_bpy):
    for flag in (False, True):
        mock_bpy.ops.wm.read_factory_settings.reset_mock()
        run_with(pipeline, [{}], {"extras": [{}], "start_empty": True, "report_failure": flag})
        mock_bpy.ops.wm.read_factory_settings.assert_called_once_with(use_empty=True)
