import pytest

from webdata.calc import CalcError, calculate, format_number


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("51.77 + 53.74 + 50.10", "155.61"),
        ("round(129 * 0.85, 2)", "109.65"),
        ("avg([4.5, 3.9, 4.8])", "4.4"),
        ("avg(2, 4)", "3"),
        ("max([3, 9, 4]) - min(3, 9, 4)", "6"),
        ("sum([1, 2, 3]) / 4", "1.5"),
        ("2 ** 10", "1024"),
        ("-(7 // 2) % 5", "2"),
        ("sqrt(16)", "4"),
        ("abs(-2.5)", "2.5"),
    ],
)
def test_calculates(expression, expected):
    assert format_number(calculate(expression)) == expected


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('math')",
        "open('notes.txt')",
        "(1).real",
        "x + 1",
        "[1, 2]",
        "lambda: 1",
        "'a' * 3",
        "round(1.5, ndigits=1)",
        "9 ** 999",
        "",
        "1 +",
        "1" * 600,
    ],
)
def test_rejects_anything_but_arithmetic(expression):
    with pytest.raises(CalcError):
        calculate(expression)


def test_division_by_zero_is_a_clear_error():
    with pytest.raises(CalcError, match="Division by zero"):
        calculate("1 / 0")
