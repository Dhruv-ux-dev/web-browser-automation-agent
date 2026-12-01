"""Safe arithmetic for the model: language models are unreliable at maths, and eval() would run any code."""

from __future__ import annotations

import ast
import math
import operator

MAX_LENGTH = 500
MAX_EXPONENT = 100


class CalcError(ValueError):
    """The expression is not allowed or cannot be evaluated."""


def _avg(*values):
    items = values[0] if len(values) == 1 and isinstance(values[0], list) else list(values)
    if not items:
        raise CalcError("avg() needs at least one value.")
    return sum(items) / len(items)


BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
FUNCTIONS = {"round": round, "min": min, "max": max, "sum": sum, "abs": abs, "sqrt": math.sqrt, "avg": _avg}
ALLOWED = "numbers, + - * / // % **, parentheses, lists and round/min/max/sum/abs/sqrt/avg"


def _eval(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > MAX_EXPONENT or abs(left) > 1e9):
            raise CalcError("Power is too large.")
        return BINARY[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY:
        return UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval(item) for item in node.elts]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS:
        if node.keywords:
            raise CalcError("Keyword arguments are not supported.")
        return FUNCTIONS[node.func.id](*[_eval(arg) for arg in node.args])
    raise CalcError(f"Not allowed: only {ALLOWED}.")


def calculate(expression: str) -> int | float:
    expression = expression.strip()
    if not expression:
        raise CalcError("The expression is empty.")
    if len(expression) > MAX_LENGTH:
        raise CalcError(f"The expression is longer than {MAX_LENGTH} characters.")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as err:
        raise CalcError(f"Invalid expression: {err.msg}.") from err
    try:
        result = _eval(tree.body)
    except CalcError:
        raise
    except ZeroDivisionError as err:
        raise CalcError("Division by zero.") from err
    except (TypeError, ValueError, OverflowError) as err:
        raise CalcError(f"Cannot evaluate: {err}.") from err
    if isinstance(result, list):
        raise CalcError("The result is a list; wrap it in sum(), min(), max() or avg().")
    return result


def format_number(value: int | float) -> str:
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return f"{value:.10g}"
    return str(value)
