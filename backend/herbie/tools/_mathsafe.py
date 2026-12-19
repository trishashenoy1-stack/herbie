"""Safe parsing of math typed by a user (or invented by a model).

Two jobs, both whitelist-only; anything unexpected is rejected, never "fixed":

* :func:`safe_eval` evaluates plain arithmetic by walking the Python AST. Only numbers,
  a handful of operators and a fixed list of math functions are allowed.
* :func:`sanitize_symbolic` turns an algebra expression into a string that is safe to hand
  to SymPy's parser (which uses ``eval``): numbers, single-letter variables, a few named
  functions and operators. No attribute access, no strings, no calls to anything else.

No sympy import here: the worker process imports it, the main process stays light.
"""

from __future__ import annotations

import ast
import math
import operator
import re
from collections.abc import Callable
from typing import Any

MAX_EXPRESSION = 200
MAX_EXPONENT = 1000
MAX_RESULT_DIGITS = 300


class MathInputError(ValueError):
    """The input isn't something we'll evaluate. ``str(e)`` is user-safe."""


# ----------------------------------------------------------------------- arithmetic

_BINARY: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type, Callable[[Any], Any]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _factorial(n: float) -> int:
    if n != int(n) or not 0 <= n <= 170:
        raise MathInputError("factorial needs a whole number from 0 to 170")
    return math.factorial(int(n))


_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "exp": math.exp, "ln": math.log, "log": math.log, "log10": math.log10, "log2": math.log2,
    "abs": abs, "floor": math.floor, "ceil": math.ceil, "round": round,
    "radians": math.radians, "degrees": math.degrees, "factorial": _factorial,
    "min": min, "max": max,
}  # fmt: skip


def _prepare(text: str) -> str:
    text = text.strip().rstrip("=?").strip()
    text = text.replace("\u00d7", "*").replace("\u00f7", "/").replace("^", "**")
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)  # 1,000,000 -> 1000000
    # "15% of 80" -> "(15/100)*80"
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s*", r"(\1/100)*", text, flags=re.IGNORECASE)
    return text


def _check_power(base: Any, exponent: Any) -> None:
    if abs(exponent) > MAX_EXPONENT:
        raise MathInputError("that exponent is too big for me")
    big_ints = isinstance(base, int) and isinstance(exponent, int) and base not in (0, 1, -1)
    if big_ints and exponent * math.log10(abs(base)) > MAX_RESULT_DIGITS:
        raise MathInputError("that number would be enormous")


def _eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, int | float):
            raise MathInputError("I only do numbers")
        return node.value
    if isinstance(node, ast.Name):
        if node.id.lower() in _CONSTANTS:
            return _CONSTANTS[node.id.lower()]
        raise MathInputError(f"I don't know '{node.id}'")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            _check_power(left, right)
        return _BINARY[type(node.op)](left, right)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise MathInputError("I only know plain math functions")
        fn = _FUNCTIONS.get(node.func.id.lower())
        if fn is None:
            raise MathInputError(f"I don't know the function '{node.func.id}'")
        if not 1 <= len(node.args) <= 4:
            raise MathInputError("wrong number of arguments")
        return fn(*[_eval(a) for a in node.args])
    raise MathInputError("I can't read that as arithmetic")


def safe_eval(text: str) -> int | float:
    """Evaluate plain arithmetic. Raises MathInputError for anything else."""
    if len(text) > MAX_EXPRESSION:
        raise MathInputError("that expression is too long")
    try:
        tree = ast.parse(_prepare(text), mode="eval")
    except SyntaxError:
        raise MathInputError("I can't read that as arithmetic") from None
    if sum(1 for _ in ast.walk(tree)) > 120:
        raise MathInputError("that expression is too complicated")
    try:
        value = _eval(tree)
    except ZeroDivisionError:
        raise MathInputError("you can't divide by zero") from None
    except OverflowError:
        raise MathInputError("that number is too big") from None
    except (ValueError, TypeError):
        raise MathInputError("that has no real answer") from None
    if isinstance(value, float) and not math.isfinite(value):
        raise MathInputError("that has no real answer")
    if isinstance(value, int) and len(str(abs(value))) > MAX_RESULT_DIGITS:
        raise MathInputError("that number is too big")
    return value


def format_number(value: int | float) -> str:
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return f"{value:.10g}"
    return str(value)


# ----------------------------------------------------------------------- symbolic

SYMBOLIC_FUNCTIONS = frozenset(
    [
        "sin",
        "cos",
        "tan",
        "asin",
        "acos",
        "atan",
        "sinh",
        "cosh",
        "tanh",
        "exp",
        "log",
        "ln",
        "sqrt",
        "abs",
    ]
)
SYMBOLIC_CONSTANTS = frozenset({"pi", "e"})
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z]+)|(\*\*|[-+*/^(),=]))")


def sanitize_symbolic(text: str) -> str:
    """Return a SymPy-safe version of ``text`` or raise MathInputError."""
    text = text.strip()
    if not text:
        raise MathInputError("there's no expression")
    if len(text) > MAX_EXPRESSION:
        raise MathInputError("that expression is too long")
    tokens: list[str] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None or m.end() == pos:
            if text[pos:].strip() == "":
                break
            raise MathInputError(f"I can't use the character {text[pos:].strip()[0]!r}")
        number, word, op = m.groups()
        if number is not None:
            if len(number) > 12:
                raise MathInputError("that number is too long")
            tokens.append(number)
        elif word is not None:
            low = word.lower()
            if low in SYMBOLIC_FUNCTIONS or low in SYMBOLIC_CONSTANTS:
                tokens.append(low)
            elif len(word) == 1:
                tokens.append(word)  # a one-letter variable
            else:
                raise MathInputError(f"I don't know '{word}' (variables are one letter)")
        else:
            tokens.append("**" if op == "^" else op)
        pos = m.end()
    if tokens.count("=") > 1:
        raise MathInputError("only one '=' please")
    for i, tok in enumerate(tokens):
        if tok != "**":
            continue
        for j in range(i + 1, min(i + 4, len(tokens))):
            if tokens[j] == "(":
                break
            if tokens[j] == "**":
                raise MathInputError("powers of powers need brackets")
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if nxt.replace(".", "", 1).isdigit() and float(nxt) > MAX_EXPONENT:
            raise MathInputError("that exponent is too big for me")
    return " ".join(tokens)
