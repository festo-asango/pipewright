"""High-level entry points: :func:`parse`, :func:`compile_expr`, :func:`evaluate`.

``compile_expr`` runs the whole pipeline once per expression::

    source --lexer/parser--> tree --type checker--> (errors, output type)
           --optimizer--> plan --compiler--> row -> value closure

and returns a :class:`CompiledExpr` that is cheap to call for every row.
Parsed trees are immutable and cached by source text, so compiling the same
expression repeatedly (for example via :func:`evaluate` in a loop) does not
re-parse it.
"""

from __future__ import annotations

import functools
from typing import Any, Callable, Iterable, Iterator, Mapping

from ..core.errors import ExpressionError
from ..core.schema import Schema
from ..core.types import DataType
from .analysis import bind_parameters
from .analysis import referenced_columns as _tree_columns
from .compiler import Compiler
from .diagnostics import render
from .evaluator import Evaluator
from .nodes import Node
from .optimizer import Optimizer, is_deterministic
from .parser import Parser
from .printer import to_source
from .runtime import truth
from .typecheck import TypeReport, check

Row = Mapping[str, Any]
MODES = ("compiled", "interpreted")


@functools.lru_cache(maxsize=2048)
def _parse_cached(source: str) -> Node:
    return Parser(source).parse()


def parse(source: str) -> Node:
    """Parse ``source`` into an (immutable, shareable) expression tree."""
    if not isinstance(source, str):
        raise ExpressionError(f"expression must be a string, not {type(source).__name__}")
    return _parse_cached(source)


def _tree_and_text(source: str | Node) -> tuple[Node, str]:
    if isinstance(source, Node):
        return source, to_source(source)
    return parse(source), source


class CompiledExpr:
    """A parsed, checked and compiled expression ready for repeated evaluation.

    Attributes:
        source: the expression text.
        tree: the tree as parsed; ``plan`` is the optimized tree actually run.
        columns: frozenset of referenced column names.
        output_type: inferred :class:`DataType` of the result (``any`` when unknown).
        warnings: non-fatal diagnostics from type checking.
        deterministic: whether every function used is deterministic.
    """

    __slots__ = (
        "source",
        "tree",
        "plan",
        "columns",
        "output_type",
        "warnings",
        "deterministic",
        "schema",
        "params",
        "mode",
        "optimized",
        "rules",
        "_fn",
    )

    def __init__(
        self,
        source: str,
        tree: Node,
        plan: Node,
        fn: Callable[[Row], Any],
        *,
        output_type: DataType = DataType.ANY,
        warnings: list[ExpressionError] | None = None,
        schema: Schema | None = None,
        params: Mapping[str, Any] | None = None,
        mode: str = "compiled",
        optimized: bool = True,
        rules: list[str] | None = None,
    ) -> None:
        self.source = source
        self.tree = tree
        self.plan = plan
        self._fn = fn
        self.columns: frozenset[str] = _tree_columns(tree)
        self.output_type = output_type
        self.warnings = list(warnings or [])
        self.deterministic = is_deterministic(tree)
        self.schema = schema
        self.params = dict(params or {})
        self.mode = mode
        self.optimized = optimized
        self.rules = list(rules or [])

    def evaluate(self, row: Row | None = None) -> Any:
        """Evaluate against one row (a mapping of column name to value)."""
        return self._fn(row if row is not None else {})

    def __call__(self, row: Row | None = None) -> Any:
        return self._fn(row if row is not None else {})

    def evaluate_many(self, rows: Iterable[Row]) -> list[Any]:
        """Evaluate against every row, returning the results in order."""
        fn = self._fn
        return [fn(row) for row in rows]

    def test(self, row: Row) -> bool:
        """Predicate form: ``True`` only when the result is true (null counts as false)."""
        return truth(self._fn(row)) is True

    def filter(self, rows: Iterable[Row]) -> Iterator[Row]:
        """Yield the rows for which the expression is true."""
        fn = self._fn
        for row in rows:
            if truth(fn(row)) is True:
                yield row

    def explain(self) -> str:
        """Multi-line description: source, optimized plan, type, columns and rewrites."""
        lines = [f"expression: {self.source}"]
        try:
            plan_text = to_source(self.plan)
        except ExpressionError:
            plan_text = "(plan contains values without a literal form)"
        if plan_text != self.source:
            lines.append(f"optimized:  {plan_text}")
        lines.append(f"type:       {self.output_type.value}")
        lines.append(f"columns:    {', '.join(sorted(self.columns)) or '(none)'}")
        lines.append(f"mode:       {self.mode}{'' if self.deterministic else ' (non-deterministic)'}")
        if self.rules:
            lines.append(f"rewrites:   {', '.join(dict.fromkeys(self.rules))}")
        for warning in self.warnings:
            lines.append(f"warning:    {warning.message}")
        return "\n".join(lines)

    def __reduce__(self) -> tuple[Any, ...]:
        # Closures cannot be pickled; rebuild from the source instead so
        # compiled expressions can travel to worker processes.
        return (_rebuild, (self.source, self.schema, self.params, self.optimized, self.mode))

    def __repr__(self) -> str:
        return f"CompiledExpr({self.source!r})"


def _rebuild(source: str, schema: Schema | None, params: dict[str, Any], optimized: bool, mode: str) -> CompiledExpr:
    return compile_expr(source, schema, params=params, optimize=optimized, mode=mode)


def compile_expr(
    source: str | Node,
    schema: Schema | None = None,
    *,
    params: Mapping[str, Any] | None = None,
    optimize: bool = True,
    mode: str = "compiled",
    strict: bool = False,
) -> CompiledExpr:
    """Parse, type check, optimize and compile ``source``.

    ``schema`` supplies column types; columns missing from it raise
    :class:`~pipewright.core.errors.ColumnNotFoundError`.  ``params`` binds
    ``$name`` placeholders to constant values.  ``mode`` selects the closure
    compiler (default) or the tree-walking interpreter.  With ``strict``
    type-checking warnings are raised as errors too.
    """
    if mode not in MODES:
        raise ExpressionError(f"unknown evaluation mode {mode!r}; use one of {', '.join(MODES)}")
    tree, text = _tree_and_text(source)
    if params:
        tree = bind_parameters(tree, params, source=text)
    report = check(tree, schema, source=text)
    report.raise_first()
    if strict and report.warnings:
        raise report.warnings[0]
    rules: list[str] = []
    plan = tree
    if optimize:
        optimizer = Optimizer(schema)
        plan = optimizer.optimize(tree)
        rules = optimizer.applied
    if mode == "compiled":
        fn = Compiler(text).compile(plan)
    else:
        fn = functools.partial(Evaluator(text).evaluate, plan)
    return CompiledExpr(
        text,
        tree,
        plan,
        fn,
        output_type=report.output_type,
        warnings=report.warnings,
        schema=schema,
        params=params,
        mode=mode,
        optimized=optimize,
        rules=rules,
    )


def evaluate(source: str | Node, row: Row | None = None, *, params: Mapping[str, Any] | None = None) -> Any:
    """Compile ``source`` and evaluate it once against ``row``."""
    return compile_expr(source, params=params).evaluate(row if row is not None else {})


def type_check(source: str | Node, schema: Schema | None = None) -> TypeReport:
    """Type check without raising; inspect ``errors``, ``warnings`` and ``output_type``."""
    tree, text = _tree_and_text(source)
    return check(tree, schema, source=text)


def referenced_columns(source: str | Node) -> frozenset[str]:
    """Columns read by an expression, without type checking or compiling it."""
    tree = source if isinstance(source, Node) else parse(source)
    return _tree_columns(tree)


def validate(source: str | Node, schema: Schema | None = None) -> list[str]:
    """Human-readable problems (errors and warnings) with caret pointers; empty if valid."""
    try:
        report = type_check(source, schema)
    except ExpressionError as exc:
        return [render(exc)]
    messages = []
    for problem in [*report.errors, *report.warnings]:
        messages.append(render(problem) if isinstance(problem, ExpressionError) else str(problem))
    return messages
