"""Conditional functions: ``coalesce``, ``nullif``, ``if``, ``ifnull``/``nvl``, ``nvl2``.

Except for ``nullif`` these are *lazy*: they receive argument thunks and only
evaluate the branch they return, so ``if(x = 0, 0, 100 / x)`` or
``coalesce(a, cast(b as int))`` never evaluate the unused arguments.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from ...core.types import DataType
from ..runtime import eq, truth
from .base import common_from, common_type, scalar

Thunk = Callable[[], Any]


def _first_type(arg_types: Sequence[DataType]) -> DataType:
    return arg_types[0] if arg_types else DataType.ANY


@scalar(
    "coalesce",
    "values:any...",
    returns=common_type,
    category="conditional",
    propagate_nulls=False,
    lazy=True,
)
def coalesce(*values: Thunk) -> Any:
    """First non-null argument, or null when all are null."""
    for thunk in values:
        value = thunk()
        if value is not None:
            return value
    return None


@scalar(
    "if",
    "condition:any",
    "then:any",
    "otherwise:any?",
    returns=common_from(1),
    category="conditional",
    aliases=("iif",),
    propagate_nulls=False,
    lazy=True,
)
def if_(condition: Thunk, then: Thunk, otherwise: Thunk | None = None) -> Any:
    """``then`` when the condition is true, else ``otherwise`` (null if omitted).

    A null condition counts as false.
    """
    if truth(condition()):
        return then()
    return otherwise() if otherwise is not None else None


@scalar(
    "ifnull",
    "value:any",
    "default:any",
    returns=common_type,
    category="conditional",
    aliases=("nvl",),
    propagate_nulls=False,
    lazy=True,
)
def ifnull(value: Thunk, default: Thunk) -> Any:
    """``value`` unless it is null, in which case ``default``."""
    result = value()
    return default() if result is None else result


@scalar(
    "nvl2",
    "value:any",
    "if_not_null:any",
    "if_null:any",
    returns=common_from(1),
    category="conditional",
    propagate_nulls=False,
    lazy=True,
)
def nvl2(value: Thunk, if_not_null: Thunk, if_null: Thunk) -> Any:
    """``if_not_null`` when ``value`` is not null, otherwise ``if_null``."""
    return if_not_null() if value() is not None else if_null()


@scalar(
    "nullif",
    "value:any",
    "other:any",
    returns=_first_type,
    category="conditional",
    propagate_nulls=False,
)
def nullif(value: Any, other: Any) -> Any:
    """Null when ``value`` equals ``other``, otherwise ``value``."""
    if value is None:
        return None
    return None if eq(value, other) is True else value
