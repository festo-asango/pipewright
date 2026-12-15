"""Builtin scalar functions of the SQL engine.

Functions are registered in :data:`BUILTINS` with :func:`sql_function`,
which derives the accepted argument count from the Python signature.
*Strict* functions return NULL for any NULL argument without being called.
Unknown names are looked up at call time in
:data:`pipewright.core.registry.FUNCTIONS`, so functions registered by other
packages are callable from SQL as well.
"""

from __future__ import annotations

import dataclasses
import decimal
import inspect
import math
import random
from typing import Any, Callable, Sequence

from ..core.errors import QueryError, suggest
from ..core.registry import FUNCTIONS
from ..core.types import DataType, common_supertype, is_null, type_of
from .ast import FunctionCall, Node, SubqueryExpr
from .values import compare, equals, modulo, to_text

__all__ = ["BUILTINS", "SqlFunction", "function_names", "is_volatile", "lookup_function", "sql_function"]

ReturnRule = DataType | Callable[[Sequence[DataType]], DataType] | None


@dataclasses.dataclass(frozen=True)
class SqlFunction:
    """A callable scalar function together with its calling convention.

    ``returns`` is a fixed :class:`DataType`, a rule computing the result
    type from the argument types, or ``None`` for "same as the first
    argument".
    """

    name: str
    impl: Callable[..., Any]
    min_args: int = 0
    max_args: int | None = None
    strict: bool = True
    deterministic: bool = True
    returns: ReturnRule = None

    def check_arity(self, count: int, *, source: str | None = None, position: int | None = None) -> None:
        """Raise :class:`QueryError` if ``count`` arguments are not accepted."""
        if count < self.min_args or (self.max_args is not None and count > self.max_args):
            if self.max_args is None:
                expected = f"at least {self.min_args}"
            elif self.min_args == self.max_args:
                expected = str(self.min_args)
            else:
                expected = f"{self.min_args} to {self.max_args}"
            raise QueryError(
                f"function {self.name}() takes {expected} argument(s), got {count}",
                source=source,
                position=position,
            )

    def result_type(self, arg_types: Sequence[DataType]) -> DataType:
        if isinstance(self.returns, DataType):
            return self.returns
        if self.returns is None:
            return arg_types[0] if arg_types else DataType.ANY
        return self.returns(arg_types)

    def invoke(self, args: Sequence[Any]) -> Any:
        """Call the implementation, short-circuiting NULLs for strict functions."""
        if self.strict:
            for arg in args:
                if is_null(arg):
                    return None
        return self.impl(*args)


BUILTINS: dict[str, SqlFunction] = {}


def _arity(fn: Callable[..., Any]) -> tuple[int, int | None]:
    minimum = 0
    maximum: int | None = 0
    for param in inspect.signature(fn).parameters.values():
        if param.kind is param.VAR_POSITIONAL:
            maximum = None
        elif param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
            if param.default is param.empty:
                minimum += 1
            if maximum is not None:
                maximum += 1
    return minimum, maximum


def sql_function(
    *names: str,
    strict: bool = True,
    deterministic: bool = True,
    returns: ReturnRule = None,
    min_args: int | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register the decorated callable under one or more SQL names."""

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        low, high = _arity(fn)
        spec = SqlFunction(
            name=names[0],
            impl=fn,
            min_args=low if min_args is None else min_args,
            max_args=high,
            strict=strict,
            deterministic=deterministic,
            returns=returns,
        )
        for name in names:
            BUILTINS[name.lower()] = spec
        return fn

    return decorator


def lookup_function(name: str) -> SqlFunction | None:
    """Find a builtin, then a function registered in ``FUNCTIONS``."""
    key = name.lower()
    builtin = BUILTINS.get(key)
    if builtin is not None:
        return builtin
    entry = FUNCTIONS.find(key)
    if entry is None or isinstance(entry, type) or not callable(entry):
        return None
    deterministic = getattr(entry, "deterministic", False) is True
    return SqlFunction(key, entry, 0, None, strict=False, deterministic=deterministic, returns=DataType.ANY)


def is_volatile(expr: Node) -> bool:
    """True if ``expr`` contains a subquery or a non-deterministic function.

    Volatile expressions must be evaluated exactly where the query puts
    them, so the optimizer neither folds nor moves them.
    """
    for node in expr.walk():
        if isinstance(node, SubqueryExpr):
            return True
        if isinstance(node, FunctionCall):
            function = lookup_function(node.name)
            if function is None or not function.deterministic:
                return True
    return False


def function_names() -> list[str]:
    """Every scalar function name callable from SQL."""
    return sorted(set(BUILTINS) | set(FUNCTIONS.names()))


def unknown_function_error(name: str, extra: Sequence[str] = (), *, source: str | None = None, position: int | None = None) -> QueryError:
    """Build a "no such function" error with a spelling suggestion."""
    hint = suggest(name, [*function_names(), *extra])
    message = f"unknown function {name}()"
    if hint:
        message += f"; did you mean {hint}()?"
    return QueryError(message, source=source, position=position)


def _common(types: Sequence[DataType]) -> DataType:
    result = DataType.NULL
    for dtype in types:
        result = common_supertype(result, dtype)
    return DataType.ANY if result is DataType.NULL else result


def _int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, decimal.Decimal)):
        raise QueryError(f"{what} must be an integer, got {value!r}")
    if value != int(value):
        raise QueryError(f"{what} must be an integer, got {value!r}")
    return int(value)


def _number(value: Any, fn: str) -> int | float | decimal.Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, decimal.Decimal)):
        raise QueryError(f"{fn}() expects a number, got {type_of(value).value} {value!r}")
    return value


# -- strings ----------------------------------------------------------------


@sql_function("upper", "ucase", returns=DataType.STRING)
def _upper(value: Any) -> str:
    return to_text(value).upper()


@sql_function("lower", "lcase", returns=DataType.STRING)
def _lower(value: Any) -> str:
    return to_text(value).lower()


@sql_function("length", "len", "char_length", "character_length", returns=DataType.INT)
def _length(value: Any) -> int:
    if isinstance(value, (bytes, list, dict)):
        return len(value)
    return len(to_text(value))


@sql_function("substr", "substring", returns=DataType.STRING)
def _substr(value: Any, start: Any, count: Any = None) -> str:
    text = to_text(value)
    begin = _int(start, "substring start") - 1
    end: int | None = None
    if count is not None:
        length = _int(count, "substring length")
        if length < 0:
            raise QueryError(f"negative substring length {length} is not allowed")
        end = begin + length
    if end is not None and end <= max(begin, 0):
        return ""
    return text[max(begin, 0):end]


@sql_function("left", returns=DataType.STRING)
def _left(value: Any, count: Any) -> str:
    return to_text(value)[: _int(count, "left() length")]


@sql_function("right", returns=DataType.STRING)
def _right(value: Any, count: Any) -> str:
    text = to_text(value)
    n = _int(count, "right() length")
    if n >= 0:
        return text[max(len(text) - n, 0):]
    return text[-n:]


@sql_function("trim", "btrim", returns=DataType.STRING)
def _trim(value: Any, characters: Any = None) -> str:
    return to_text(value).strip(None if characters is None else to_text(characters))


@sql_function("ltrim", returns=DataType.STRING)
def _ltrim(value: Any, characters: Any = None) -> str:
    return to_text(value).lstrip(None if characters is None else to_text(characters))


@sql_function("rtrim", returns=DataType.STRING)
def _rtrim(value: Any, characters: Any = None) -> str:
    return to_text(value).rstrip(None if characters is None else to_text(characters))


@sql_function("replace", returns=DataType.STRING)
def _replace(value: Any, old: Any, new: Any) -> str:
    old_text = to_text(old)
    if not old_text:
        return to_text(value)
    return to_text(value).replace(old_text, to_text(new))


@sql_function("concat", strict=False, returns=DataType.STRING, min_args=1)
def _concat(*values: Any) -> str:
    return "".join(to_text(v) for v in values if not is_null(v))


@sql_function("strpos", "instr", returns=DataType.INT)
def _strpos(value: Any, needle: Any) -> int:
    return to_text(value).find(to_text(needle)) + 1


# -- numbers ------------------------------------------------------------------


@sql_function("abs")
def _abs(value: Any) -> Any:
    return abs(_number(value, "abs"))


def _quantize(value: Any, digits: int, rounding: str) -> Any:
    exponent = decimal.Decimal(1).scaleb(-digits)
    if isinstance(value, decimal.Decimal):
        return value.quantize(exponent, rounding=rounding)
    result = decimal.Decimal(repr(value) if isinstance(value, float) else value).quantize(exponent, rounding=rounding)
    if isinstance(value, int):
        return int(result)
    return float(result)


@sql_function("round")
def _round(value: Any, digits: Any = 0) -> Any:
    number = _number(value, "round")
    if isinstance(number, float) and not math.isfinite(number):
        return number
    return _quantize(number, _int(digits, "round() digits"), decimal.ROUND_HALF_UP)


@sql_function("floor")
def _floor(value: Any) -> Any:
    number = _number(value, "floor")
    if isinstance(number, decimal.Decimal):
        return number.to_integral_value(rounding=decimal.ROUND_FLOOR)
    return number if isinstance(number, int) else float(math.floor(number))


@sql_function("ceil", "ceiling")
def _ceil(value: Any) -> Any:
    number = _number(value, "ceil")
    if isinstance(number, decimal.Decimal):
        return number.to_integral_value(rounding=decimal.ROUND_CEILING)
    return number if isinstance(number, int) else float(math.ceil(number))


@sql_function("sqrt", returns=DataType.FLOAT)
def _sqrt(value: Any) -> float:
    number = float(_number(value, "sqrt"))
    if number < 0:
        raise QueryError(f"cannot take the square root of a negative number ({value!r})")
    return math.sqrt(number)


@sql_function("power", "pow", returns=DataType.FLOAT)
def _power(base: Any, exponent: Any) -> float:
    try:
        return math.pow(float(_number(base, "power")), float(_number(exponent, "power")))
    except (ValueError, OverflowError) as exc:
        raise QueryError(f"power({base!r}, {exponent!r}) is undefined: {exc}") from None


@sql_function("mod")
def _mod(a: Any, b: Any) -> Any:
    return modulo(_number(a, "mod"), _number(b, "mod"))


@sql_function("random", deterministic=False, returns=DataType.FLOAT)
def _random() -> float:
    return random.random()


def _extreme(values: Sequence[Any], direction: int) -> Any:
    best: Any = None
    for value in values:
        if is_null(value):
            continue
        if best is None or (compare(value, best) or 0) * direction > 0:
            best = value
    return best


@sql_function("greatest", strict=False, returns=_common, min_args=1)
def _greatest(*values: Any) -> Any:
    return _extreme(values, 1)


@sql_function("least", strict=False, returns=_common, min_args=1)
def _least(*values: Any) -> Any:
    return _extreme(values, -1)


# -- NULL handling and conditionals ------------------------------------------


@sql_function("coalesce", strict=False, returns=_common, min_args=1)
def _coalesce(*values: Any) -> Any:
    for value in values:
        if not is_null(value):
            return value
    return None


@sql_function("ifnull", "nvl", strict=False, returns=_common)
def _ifnull(value: Any, fallback: Any) -> Any:
    return fallback if is_null(value) else value


@sql_function("nullif", strict=False)
def _nullif(value: Any, other: Any) -> Any:
    return None if equals(value, other) is True else value
