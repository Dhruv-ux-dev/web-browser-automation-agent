import pytest

from webdata import tables
from webdata.tables import normalize_table


def test_rows_are_padded_cut_and_counted():
    table = normalize_table("  Books  ", ["Title", " Price "], [["A", "1"], ["B"], ["C", "3", "extra"]])
    assert table["title"] == "Books"
    assert table["columns"] == ["Title", "Price"]
    assert table["rows"] == [["A", "1"], ["B", ""], ["C", "3"]]
    assert table["row_count"] == 3 and table["reshaped_rows"] == 2 and table["dropped_rows"] == 0


def test_dict_rows_and_cell_types():
    table = normalize_table("", ["name", "n"], [{"name": "x", "n": 2}, {"name": None, "n": True}])
    assert table["title"] == "Results"
    assert table["rows"] == [["x", 2], ["", "True"]]


def test_limits(monkeypatch):
    monkeypatch.setattr(tables, "MAX_ROWS", 2)
    table = normalize_table("t", ["a"], [["1"], ["2"], ["3"]])
    assert table["row_count"] == 2 and table["dropped_rows"] == 1


@pytest.mark.parametrize(("columns", "rows"), [([], [["x"]]), ("abc", [["x"]]), (["a"], "rows")])
def test_rejects_malformed_input(columns, rows):
    with pytest.raises(ValueError):
        normalize_table("t", columns, rows)
