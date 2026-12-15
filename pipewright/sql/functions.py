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
