"""Run conditions: expressions over pipeline parameters.

A step's ``condition`` (``when`` in config files) is an expression in the
pipewright expression language whose identifiers are parameter names, e.g.
``env == 'prod' and full_refresh``.  It is evaluated once per run, before any
step executes; a false or null result skips the step and everything
downstream of it.
"""

from __future__ import annotations

import threading
from typing import Any, Iterable, Mapping

from ..core.errors import ConfigError, ExpressionError, PipelineError, suggest
from ..expr import CompiledExpr, compile_expr

_LITERALS = {"true": True, "false": False}


class Condition:
    """A compiled run condition bound to the step that owns it."""

    __slots__ = ("source", "step", "_compiled", "_constant")

    def __init__(self, source: str | bool, *, step: str | None = None) -> None:
        self.step = step
        if isinstance(source, bool):
            source = "true" if source else "false"
        self.source = source.strip()
        self._constant: bool | None = _LITERALS.get(self.source.lower())
        self._compiled: CompiledExpr | None = None
        if self._constant is None:
            try:
                self._compiled = compile_expr(self.source)
            except ExpressionError as exc:
                raise ConfigError(
                    f"{self._where()}: invalid condition {self.source!r}: {exc.message}",
                    details={"step": step, "option": "condition", "position": exc.position},
                ) from None

    def _where(self) -> str:
        return f"step {self.step!r}" if self.step else "condition"

    @property
    def params(self) -> frozenset[str]:
        """Parameter names the condition refers to."""
        return self._compiled.columns if self._compiled is not None else frozenset()

    @property
    def is_constant(self) -> bool:
        return self._constant is not None

    def undeclared(self, declared: Iterable[str]) -> list[str]:
        """Referenced names that are not among ``declared``."""
        known = set(declared)
        return sorted(name for name in self.params if name not in known)

    def evaluate(self, params: Mapping[str, Any]) -> bool:
        """Evaluate against parameter values; ``null`` counts as false."""
        if self._constant is not None:
            return self._constant
        assert self._compiled is not None
        missing = [name for name in sorted(self.params) if name not in params]
        if missing:
            hint = suggest(missing[0], params)
            message = f"{self._where()}: condition {self.source!r} references unknown parameter {missing[0]!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise PipelineError(message, details={"step": self.step, "option": "condition", "param": missing[0]})
        try:
            value = self._compiled.evaluate(params)
        except ExpressionError as exc:
            raise PipelineError(
                f"{self._where()}: condition {self.source!r} failed: {exc.message}",
                details={"step": self.step, "option": "condition"},
            ) from None
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise PipelineError(
                f"{self._where()}: condition {self.source!r} failed: {exc}",
                details={"step": self.step, "option": "condition"},
            ) from None
        return bool(value) if value is not None else False

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Condition):
            return NotImplemented
        return self.source == other.source

    def __hash__(self) -> int:
        return hash(self.source)

    def __repr__(self) -> str:
        return f"Condition({self.source!r})"


_cache: dict[tuple[str, str | None], Condition] = {}
_cache_lock = threading.Lock()


def compile_condition(source: str | bool, *, step: str | None = None) -> Condition:
    """Compile (and memoise) a condition for ``step``."""
    key = (str(source), step)
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached
    condition = Condition(source, step=step)
    with _cache_lock:
        if len(_cache) > 512:
            _cache.clear()
        _cache[key] = condition
    return condition


def evaluate_condition(source: str | bool | None, params: Mapping[str, Any], *, step: str | None = None) -> bool:
    """True when ``source`` is empty or evaluates truthy against ``params``."""
    if source is None or (isinstance(source, str) and not source.strip()):
        return True
    return compile_condition(source, step=step).evaluate(params)
