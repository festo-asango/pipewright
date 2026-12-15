"""Expression-or-callable resolution.

Options such as ``where`` or derived column definitions accept either an
expression string (compiled with :func:`pipewright.expr.compile_expr`) or a
Python callable taking a row dictionary.  :class:`RowExpr` gives both a single
interface: it checks referenced columns against a schema, evaluates rows and
wraps unexpected exceptions in :class:`TransformError` with the row number.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from ..core.errors import ColumnNotFoundError, ExpressionError, PipewrightError, TransformError
from ..core.schema import Schema
from ..core.types import DataType, is_null, type_of
from ..expr import CompiledExpr, compile_expr

RowCallable = Callable[[Mapping[str, Any]], Any]


class RowExpr:
    """A per-row computation given as an expression string, callable or constant.

    ``option`` names the configuration option the expression came from and is
    used in error messages.
    """

    __slots__ = ("spec", "option", "source", "columns", "output_type", "_fn", "_constant", "_is_constant")

    source: str | None
    columns: frozenset[str] | None
    output_type: DataType
    _fn: RowCallable

    def __init__(self, spec: Any, *, option: str = "expression", allow_constant: bool = False) -> None:
        self.spec = spec
        self.option = option
        self._constant: Any = None
        self._is_constant = False
        if isinstance(spec, RowExpr):
            self.source = spec.source
            self.columns = spec.columns
            self.output_type = spec.output_type
            self._fn = spec._fn
            self._constant, self._is_constant = spec._constant, spec._is_constant
        elif isinstance(spec, str):
            compiled = _compile(spec, None, option)
            self.source = spec
            self.columns = compiled.columns
            self.output_type = compiled.output_type
            self._fn = compiled
        elif callable(spec):
            self.source = None
            self.columns = None
            self.output_type = DataType.ANY
            self._fn = spec
        elif allow_constant:
            self.source = None
            self.columns = frozenset()
            self.output_type = type_of(spec) if spec is not None else DataType.ANY
            self._constant, self._is_constant = spec, True
            self._fn = lambda row: spec
        else:
            raise TransformError(
                f"option {option!r} must be an expression string or a callable, got {type(spec).__name__}",
                details={"option": option},
            )

    @property
    def is_callable(self) -> bool:
        return self.source is None and not self._is_constant

    @property
    def is_constant(self) -> bool:
        return self._is_constant

    def bind(self, schema: Schema) -> "RowExpr":
        """Check referenced columns against ``schema`` and refine the output type.

        Raises :class:`ColumnNotFoundError` naming the first unknown column.
        """
        if self.source is None:
            return self
        for name in sorted(self.columns or ()):
            if name not in schema:
                raise ColumnNotFoundError(name, schema.names).with_details(option=self.option, expression=self.source)
        compiled = _compile(self.source, schema, self.option)
        bound = RowExpr(compiled, option=self.option)
        bound.spec = self.spec
        bound.source = self.source
        bound.columns = compiled.columns
        bound.output_type = compiled.output_type
        return bound

    def evaluate(self, row: Mapping[str, Any], index: int | None = None) -> Any:
        """Evaluate against one row, wrapping unexpected errors."""
        try:
            return self._fn(row)
        except PipewrightError as exc:
            if index is not None and "row" not in exc.details:
                exc.with_details(row=index, option=self.option)
            raise
        except Exception as exc:
            where = f" on row {index}" if index is not None else ""
            raise TransformError(
                f"evaluating {self.option} {self.describe()!r} failed{where}: {type(exc).__name__}: {exc}",
                details={"option": self.option, "row": index},
            ) from exc

    __call__ = evaluate

    def test(self, row: Mapping[str, Any], index: int | None = None) -> bool:
        """Evaluate as a condition with SQL semantics (null counts as false)."""
        return truthy(self.evaluate(row, index))

    def describe(self) -> str:
        if self.source is not None:
            return self.source
        if self._is_constant:
            return repr(self._constant)
        return f"<callable {getattr(self._fn, '__name__', type(self._fn).__name__)}>"

    def __repr__(self) -> str:
        return f"RowExpr({self.describe()})"


def _compile(source: str, schema: Schema | None, option: str) -> CompiledExpr:
    try:
        return compile_expr(source, schema)
    except ColumnNotFoundError as exc:
        raise exc.with_details(option=option, expression=source)
    except ExpressionError as exc:
        if "option" not in exc.details:
            exc.with_details(option=option, expression=source)
        raise


def truthy(value: Any) -> bool:
    """SQL-style truth: null and NaN are false, everything else uses ``bool``."""
    if is_null(value):
        return False
    return bool(value)


def resolve(spec: Any, *, option: str = "expression", allow_constant: bool = False) -> RowExpr:
    """Build a :class:`RowExpr` (passing existing instances through)."""
    if isinstance(spec, RowExpr):
        return spec
    return RowExpr(spec, option=option, allow_constant=allow_constant)
