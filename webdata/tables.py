"""Validate the tables the agent saves for the user to download."""

from __future__ import annotations

MAX_ROWS = 200
MAX_COLUMNS = 20
MAX_CELL = 500


def _clean(value) -> str:
    return " ".join(str(value).split())


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return value
    return _clean(value)[:MAX_CELL]


def normalize_table(title: str, columns: list, rows: list) -> dict:
    """Return a clean table; rows of the wrong width are padded or cut, and the counts say how many."""
    if not isinstance(columns, list) or not columns:
        raise ValueError("columns must be a non-empty list of column names.")
    if not isinstance(rows, list):
        raise ValueError("rows must be a list of rows.")
    names = [_clean(name)[:60] or f"Column {i + 1}" for i, name in enumerate(columns[:MAX_COLUMNS])]
    width = len(names)
    clean_rows, reshaped = [], 0
    for row in rows[:MAX_ROWS]:
        if isinstance(row, dict):
            values = [row.get(name, "") for name in names]
        elif isinstance(row, (list, tuple)):
            values = list(row)
        else:
            values = [row]
        if len(values) != width:
            reshaped += 1
        clean_rows.append([_cell(v) for v in (values + [""] * width)[:width]])
    return {
        "title": _clean(title)[:120] or "Results",
        "columns": names,
        "rows": clean_rows,
        "row_count": len(clean_rows),
        "dropped_rows": max(0, len(rows) - MAX_ROWS),
        "reshaped_rows": reshaped,
    }
