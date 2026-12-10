"""``calculator`` — evaluate a restricted arithmetic expression.

Implemented with :mod:`ast` and an explicit node whitelist, never ``eval``: only numeric
literals, the usual operators and a small set of math functions are permitted.
"""

from __future__ import annotations

import ast
import math
from typing import Any

from app.tools.context import ToolContext
from app.tools.contracts import ToolContract, ToolExecutionError

CONTRACT = ToolContract(
    name="calculator",
    description="Evaluate a basic arithmetic expression (numbers, + - * / // % ** and "
    "parentheses; functions: sqrt, abs, min, max, round).",
    input_schema={
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "minLength": 1,
                "maxLength": 500,
                "description": "Arithmetic expression, e.g. '(1 + 2) * 3'.",
            }
        },
        "required": ["expression"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {"result": {"type": "number"}},
        "required": ["result"],
    },
    timeout_s=2.0,
    idempotent=True,
    risk_level="low",
)

_ALLOWED_FUNCTIONS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
}

_BINARY_OPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a**b,
}

_UNARY_OPS = {ast.UAdd: lambda a: +a, ast.USub: lambda a: -a}


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPS:
        return _BINARY_OPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_FUNCTIONS:
            raise ToolExecutionError("only the whitelisted math functions may be called")
        if node.keywords:
            raise ToolExecutionError("keyword arguments are not supported")
        return _ALLOWED_FUNCTIONS[node.func.id](*[_eval_node(arg) for arg in node.args])
    raise ToolExecutionError(f"unsupported expression element: {type(node).__name__}")


async def run(_ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    expression = args["expression"]
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ToolExecutionError(f"invalid expression: {exc.msg}") from exc
    try:
        result = _eval_node(tree)
    except ZeroDivisionError as exc:
        raise ToolExecutionError("division by zero") from exc
    except (OverflowError, ValueError) as exc:
        raise ToolExecutionError(f"calculation failed: {exc}") from exc
    if isinstance(result, complex):
        raise ToolExecutionError("complex results are not supported")
    return {"result": result}
