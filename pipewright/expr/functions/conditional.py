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
