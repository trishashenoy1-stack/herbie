"""Math tools: arithmetic, unit conversion, and symbolic math with SymPy."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from typing import Any

from herbie.tools._mathsafe import (
    MathInputError,
    format_number,
    safe_eval,
    sanitize_symbolic,
)
from herbie.tools.base import Args, InvalidToolCall, Tool, ToolContext, ToolError

SYMPY_TIMEOUT = 10.0


def calc(ctx: ToolContext, args: Args) -> str:
    expression = args["expression"]
    try:
        return f"{expression} = {format_number(safe_eval(expression))}"
    except MathInputError as e:
        raise ToolError(f"I can't work that out: {e}.") from None


# --------------------------------------------------------------------------- units

# Each unit is its size in the dimension's base unit (metre, gram, litre, second, ...).
_UNITS: dict[str, dict[str, float]] = {
    "length": {
        "m": 1, "km": 1000, "cm": 0.01, "mm": 0.001, "mi": 1609.344, "ft": 0.3048,
        "in": 0.0254, "yd": 0.9144, "nmi": 1852,
    },
    "mass": {"kg": 1000, "g": 1, "mg": 0.001, "lb": 453.59237, "oz": 28.349523125, "t": 1e6},
    "volume": {
        "l": 1, "ml": 0.001, "gal": 3.785411784, "qt": 0.946352946, "pt": 0.473176473,
        "cup": 0.2365882365, "floz": 0.0295735295625, "tbsp": 0.01478676478125,
        "tsp": 0.00492892159375,
    },
    "time": {"s": 1, "min": 60, "h": 3600, "d": 86400, "wk": 604800, "ms": 0.001},
    "speed": {"m/s": 1, "km/h": 1 / 3.6, "mph": 0.44704, "kn": 0.514444, "ft/s": 0.3048},
    "data": {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024,
             "mib": 1024**2, "gib": 1024**3, "tib": 1024**4},
    "area": {"m2": 1, "km2": 1e6, "cm2": 1e-4, "ha": 1e4, "acre": 4046.8564224, "ft2": 0.09290304,
             "mi2": 2589988.110336},
}  # fmt: skip

_ALIASES = {
    "meter": "m", "metre": "m", "meters": "m", "metres": "m", "kilometer": "km",
    "kilometers": "km", "kilometre": "km", "kilometres": "km", "centimeter": "cm",
    "centimeters": "cm", "millimeter": "mm", "millimeters": "mm", "mile": "mi", "miles": "mi",
    "foot": "ft", "feet": "ft", "inch": "in", "inches": "in", "yard": "yd", "yards": "yd",
    "kilogram": "kg", "kilograms": "kg", "kilo": "kg", "kilos": "kg", "gram": "g", "grams": "g",
    "milligram": "mg", "milligrams": "mg", "pound": "lb", "pounds": "lb", "lbs": "lb",
    "ounce": "oz", "ounces": "oz", "tonne": "t", "tonnes": "t",
    "liter": "l", "liters": "l", "litre": "l", "litres": "l", "milliliter": "ml",
    "milliliters": "ml", "gallon": "gal", "gallons": "gal", "quart": "qt", "quarts": "qt",
    "pint": "pt", "pints": "pt", "cups": "cup", "tablespoon": "tbsp", "tablespoons": "tbsp",
    "teaspoon": "tsp", "teaspoons": "tsp", "fl oz": "floz",
    "second": "s", "seconds": "s", "sec": "s", "secs": "s", "minute": "min", "minutes": "min",
    "mins": "min", "hour": "h", "hours": "h", "hr": "h", "hrs": "h", "day": "d", "days": "d",
    "week": "wk", "weeks": "wk", "millisecond": "ms", "milliseconds": "ms",
    "kph": "km/h", "kmh": "km/h", "kmph": "km/h", "knot": "kn", "knots": "kn", "fps": "ft/s",
    "byte": "b", "bytes": "b", "kilobyte": "kb", "kilobytes": "kb", "megabyte": "mb",
    "megabytes": "mb", "gigabyte": "gb", "gigabytes": "gb", "terabyte": "tb", "terabytes": "tb",
    "sqm": "m2", "m^2": "m2", "sqkm": "km2", "km^2": "km2", "hectare": "ha", "hectares": "ha",
    "acres": "acre", "sqft": "ft2", "ft^2": "ft2", "sqmi": "mi2",
    "celsius": "c", "centigrade": "c", "°c": "c", "fahrenheit": "f", "°f": "f", "kelvin": "k",
}  # fmt: skip
_TEMPERATURE = {"c", "f", "k"}


def _unit(name: str) -> str:
    key = " ".join(name.lower().replace(".", "").split())
    return _ALIASES.get(key, key)


def _dimension(unit: str) -> str | None:
    if unit in _TEMPERATURE:
        return "temperature"
    return next((dim for dim, units in _UNITS.items() if unit in units), None)


def _temperature(value: float, src: str, dst: str) -> float:
    kelvin = {"c": value + 273.15, "f": (value - 32) * 5 / 9 + 273.15, "k": value}[src]
    return {"c": kelvin - 273.15, "f": (kelvin - 273.15) * 9 / 5 + 32, "k": kelvin}[dst]


def convert(ctx: ToolContext, args: Args) -> str:
    value = float(args["value"])
    src, dst = _unit(args["from_unit"]), _unit(args["to_unit"])
    dim_src, dim_dst = _dimension(src), _dimension(dst)
    for raw, dim in ((args["from_unit"], dim_src), (args["to_unit"], dim_dst)):
        if dim is None:
            raise ToolError(f"I don't know the unit '{raw}'.")
    if dim_src != dim_dst:
        raise ToolError(f"I can't convert {dim_src} to {dim_dst}.")
    if dim_src == "temperature":
        result = _temperature(value, src, dst)
    else:
        result = value * _UNITS[dim_src][src] / _UNITS[dim_src][dst]  # type: ignore[index]
    return f"{format_number(value)} {args['from_unit']} = {format_number(result)} {args['to_unit']}"


# --------------------------------------------------------------------------- symbolic

_OPERATIONS = ["simplify", "expand", "factor", "solve", "diff", "integrate"]


def _symbolic_check(args: Args) -> None:
    for name in ("expression", "lower", "upper"):
        if name in args:
            try:
                for part in str(args[name]).split("=") if name == "expression" else [args[name]]:
                    if part.strip():
                        sanitize_symbolic(part)
            except MathInputError as e:
                raise InvalidToolCall(
                    f"math_symbolic: {name}: {e}",
                    hint=f"I can't use that expression ({e}). Try something like x^2 - 4",
                ) from None
    if args["operation"] != "integrate" and ("lower" in args or "upper" in args):
        raise InvalidToolCall("math_symbolic: lower/upper only go with integrate")
    if ("lower" in args) != ("upper" in args):
        raise InvalidToolCall(
            "math_symbolic: give both lower and upper", hint="What are the limits?"
        )


async def symbolic(ctx: ToolContext, args: Args) -> str:
    request = {
        "op": args["operation"],
        "expression": args["expression"],
        "variable": args.get("variable"),
        "lower": args.get("lower"),
        "upper": args.get("upper"),
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-m",
        "herbie.tools._sympy_worker",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(json.dumps(request).encode()), SYMPY_TIMEOUT
        )
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise ToolError("That one's too hard for me. It took too long.") from None
    try:
        data: dict[str, Any] = json.loads(out.decode())
    except ValueError:
        raise ToolError("I couldn't work that out.") from None
    if not data.get("ok"):
        raise ToolError(f"{data.get('error', 'I could not work that out')}.")
    return f"{args['operation']}({args['expression']}) = {data['result']}"


TOOLS = [
    Tool(
        name="math_calc",
        group="math",
        readonly=True,
        description=(
            "Calculate plain arithmetic exactly: + - * / ^ (), sqrt, sin, cos, log, "
            "pi, '15% of 80'. Trig uses radians."
        ),
        properties={"expression": {"type": "string"}},
        required=("expression",),
        run=calc,
    ),
    Tool(
        name="math_convert",
        group="math",
        readonly=True,
        description="Convert a value between units (length, mass, time, speed, temperature...).",
        properties={
            "value": {"type": "number"},
            "from_unit": {"type": "string", "maxLength": 30},
            "to_unit": {"type": "string", "maxLength": 30},
        },
        required=("value", "from_unit", "to_unit"),
        run=convert,
    ),
    Tool(
        name="math_symbolic",
        group="math",
        readonly=True,
        description=(
            "Algebra and calculus with letters: simplify, expand, factor, solve (use '=' "
            "for equations), diff, integrate (optional lower and upper limits)."
        ),
        properties={
            "operation": {"type": "string", "enum": _OPERATIONS},
            "expression": {"type": "string"},
            "variable": {"type": "string", "maxLength": 1},
            "lower": {"type": "string", "maxLength": 40},
            "upper": {"type": "string", "maxLength": 40},
        },
        required=("operation", "expression"),
        run=symbolic,
        check=_symbolic_check,
    ),
]
