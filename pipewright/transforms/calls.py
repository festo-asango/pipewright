"""Parser for function-call shorthand used by aggregate and window specs.

Accepted forms::

    count(*)
    sum(amount)
    count(distinct user_id)
    percentile(latency, 0.9)
    string_agg(name, '; ')
    sum(price * quantity)
    sum(amount) filter (where status = 'paid')
    lag(`unit price`, 2, 0)

Arguments are split at top-level commas (quotes, back ticks and nested
parentheses are respected).  The first argument is usually a column or an
expression; further arguments are literals.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from ..core.errors import TransformError

_NAME_RE = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FILTER_RE = re.compile(r"^\s*filter\s*\(\s*where\s+(?P<cond>.+)\)\s*$", re.IGNORECASE | re.DOTALL)
_DISTINCT_RE = re.compile(r"^\s*distinct\s+(?P<rest>.+)$", re.IGNORECASE | re.DOTALL)
_NUMBER_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


@dataclasses.dataclass(frozen=True)
class CallSpec:
    """A parsed ``name(arg, ...)`` call."""

    name: str
    args: tuple[str, ...]
    distinct: bool = False
    filter: str | None = None
    source: str = ""

    def arg(self, index: int, default: str | None = None) -> str | None:
        return self.args[index] if index < len(self.args) else default

    def column_arg(self, index: int = 0) -> str | None:
        """Column name if argument ``index`` is a bare or back-ticked identifier."""
        text = self.arg(index)
        if text is None:
            return None
        return column_name(text)

    def literal_arg(self, index: int, default: Any = None) -> Any:
        """Argument ``index`` parsed as a literal, or ``default`` if absent."""
        text = self.arg(index)
        if text is None:
            return default
        return parse_literal(text, context=self.source)

    def literal_args(self, start: int) -> list[Any]:
        return [parse_literal(a, context=self.source) for a in self.args[start:]]

    @property
    def star(self) -> bool:
        return self.args == ("*",)


def parse_call(text: str) -> CallSpec:
    """Parse ``text`` into a :class:`CallSpec` or raise :class:`TransformError`."""
    if not isinstance(text, str):
        raise TransformError(f"expected a call like 'sum(amount)', got {text!r}")
    match = _NAME_RE.match(text)
    if not match:
        raise TransformError(f"expected a call like 'sum(amount)', got {text!r}", details={"spec": text})
    name = match.group(1).lower()
    open_index = match.end() - 1
    close_index = _matching_paren(text, open_index)
    inner = text[open_index + 1 : close_index]
    rest = text[close_index + 1 :]
    condition: str | None = None
    if rest.strip():
        filtered = _FILTER_RE.match(rest)
        if not filtered:
            raise TransformError(
                f"unexpected text after {name}(...): {rest.strip()!r}; only 'filter (where ...)' may follow",
                details={"spec": text},
            )
        condition = filtered.group("cond").strip()
    distinct = False
    distinct_match = _DISTINCT_RE.match(inner)
    if distinct_match:
        distinct = True
        inner = distinct_match.group("rest")
    args = tuple(split_args(inner, context=text))
    return CallSpec(name=name, args=args, distinct=distinct, filter=condition, source=text.strip())
