"""Runs one SymPy operation in a separate process (stdin JSON -> stdout JSON).

Isolated so a runaway expression can be killed on a timeout without taking Herbie with it.
The input is re-sanitized here too: this process never trusts its caller.
"""

from __future__ import annotations

import json
import resource
import sys

from herbie.tools._mathsafe import MathInputError, sanitize_symbolic

OPERATIONS = ("simplify", "expand", "factor", "solve", "diff", "integrate")


def _run(request: dict) -> str:
    import sympy
    from sympy.parsing.sympy_parser import (
        implicit_multiplication,
        parse_expr,
        standard_transformations,
    )

    transformations = (*standard_transformations, implicit_multiplication)
    names: dict = {chr(c): sympy.Symbol(chr(c)) for c in [*range(97, 123), *range(65, 91)]}
    names.update(
        {
            "pi": sympy.pi, "e": sympy.E, "ln": sympy.log, "log": sympy.log, "abs": sympy.Abs,
            "sin": sympy.sin, "cos": sympy.cos, "tan": sympy.tan, "asin": sympy.asin,
            "acos": sympy.acos, "atan": sympy.atan, "sinh": sympy.sinh, "cosh": sympy.cosh,
            "tanh": sympy.tanh, "exp": sympy.exp, "sqrt": sympy.sqrt,
        }
    )  # fmt: skip

    def parse(text: str):
        return parse_expr(
            sanitize_symbolic(text), local_dict=names, transformations=transformations
        )

    op = request["op"]
    if op not in OPERATIONS:
        raise MathInputError("unknown operation")
    text = request["expression"]
    if op == "solve" and "=" in text:
        left, _, right = text.partition("=")
        expr = sympy.Eq(parse(left), parse(right))
    else:
        expr = parse(text)

    free = sorted(expr.free_symbols, key=lambda s: s.name)
    var = None
    if request.get("variable"):
        var = names[sanitize_symbolic(request["variable"])]
    elif len(free) == 1:
        var = free[0]
    elif free:
        var = names["x"] if names["x"] in free else free[0]
    if op in ("solve", "diff", "integrate") and var is None:
        raise MathInputError("there's no variable in that")

    if op == "simplify":
        return sympy.sstr(sympy.simplify(expr))
    if op == "expand":
        return sympy.sstr(sympy.expand(expr))
    if op == "factor":
        return sympy.sstr(sympy.factor(expr))
    if op == "diff":
        return sympy.sstr(sympy.diff(expr, var))
    if op == "integrate":
        if request.get("lower") and request.get("upper"):
            return sympy.sstr(
                sympy.integrate(expr, (var, parse(request["lower"]), parse(request["upper"])))
            )
        return sympy.sstr(sympy.integrate(expr, var)) + " + C"
    solutions = sympy.solve(expr, var)
    if not solutions:
        return "no solution"
    return ", ".join(f"{var} = {sympy.sstr(s)}" for s in solutions)


def main() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
    try:
        request = json.loads(sys.stdin.read())
        out = {"ok": True, "result": _run(request).replace("**", "^")[:400]}
    except MathInputError as e:
        out = {"ok": False, "error": str(e)}
    except Exception as e:  # SymPy raises many kinds of errors for things it can't do
        out = {"ok": False, "error": f"I couldn't work that out ({type(e).__name__})"}
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
