"""Which driver expressions are accepted: arithmetic of numbers, the frame, variables and listed math functions only."""

import importlib

import pytest


@pytest.fixture
def check(addon_module, mock_bpy):
    return importlib.import_module("addon.drivers").check_expression


@pytest.mark.parametrize(
    "text",
    [
        "frame / 24",
        "frame * 0.5 + 2",
        "-frame",
        "sin(frame * 0.1) * 2",
        "max(0, min(1, (frame - 10) / 20))",
        "a * 2 + b",
        "1 if frame > 10 else 0",
        "frame % 24 < 12 and a",
        "pi * 2 + pow(2, 3)",
        "  frame  ",
    ],
)
def test_arithmetic_of_the_frame_numbers_variables_and_math_functions_is_accepted(check, text):
    check(text, {"a", "b"})


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("__import__('os').system('ls')", "may only call"),
        ("open('/etc/passwd')", "may only call"),
        ("eval('1')", "may only call"),
        ("frame.real", "not Attribute"),
        ("a[0]", "not Subscript"),
        ("[1, 2]", "not List"),
        ("(1, 2)", "not Tuple"),
        ("{1: 2}", "not Dict"),
        ("lambda: 1", "not Lambda"),
        ("(lambda: 1)()", "may only call"),
        ("'text'", "may only contain numbers"),
        ("None", "may only contain numbers"),
        ("1j", "may only contain numbers"),
        ("frame if (x := 1) else 0", "not NamedExpr"),
        ("[i for i in range(3)]", "not ListComp"),
        ("sin(x=1)", "may only call"),
        ("a.b()", "may only call"),
        ("unknown + 1", "'unknown' is not frame or a variable"),
        ("sin", "'sin' is a function: call it"),
        ("frame +", "is not valid"),
        ("", "must be text"),
        ("frame; 1", "is not valid"),
        ("1 +" * 200, "over 300 characters"),
        (None, "must be text"),
    ],
)
def test_anything_that_could_run_code_or_reach_outside_is_refused(check, text, message):
    with pytest.raises(ValueError, match=message):
        check(text, {"a"})


def test_a_variable_must_be_declared_to_be_used(check):
    with pytest.raises(ValueError, match="'speed' is not frame or a variable"):
        check("speed * frame", set())
    check("speed * frame", {"speed"})
