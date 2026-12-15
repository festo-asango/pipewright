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


def _matching_paren(text: str, open_index: int) -> int:
    depth = 0
    quote: str | None = None
    i = open_index
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote != "`":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise TransformError(f"unbalanced parentheses in {text!r}", details={"spec": text})


def split_args(text: str, *, context: str = "") -> list[str]:
    """Split at top-level commas; an empty argument list yields ``[]``."""
    if not text.strip():
        return []
    args: list[str] = []
    depth = 0
    quote: str | None = None
    current: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            current.append(ch)
            if ch == "\\" and quote != "`" and i + 1 < len(text):
                current.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
            current.append(ch)
        elif ch == "(":
            depth += 1
            current.append(ch)
        elif ch == ")":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    if quote or depth:
        raise TransformError(f"unterminated quote or parenthesis in {context or text!r}", details={"spec": context or text})
    args.append("".join(current).strip())
    if any(not a for a in args):
        raise TransformError(f"empty argument in {context or text!r}", details={"spec": context or text})
    return args


def column_name(text: str) -> str | None:
    """Return the column named by ``text`` if it is an identifier or back-ticked."""
    stripped = text.strip()
    if len(stripped) > 2 and stripped[0] == stripped[-1] == "`":
        return stripped[1:-1]
    if _IDENT_RE.match(stripped) and stripped.lower() not in ("true", "false", "null"):
        return stripped
    return None


def parse_literal(text: str, *, context: str = "") -> Any:
    """Parse a number, quoted string, ``true``/``false`` or ``null`` literal."""
    stripped = text.strip()
    lowered = stripped.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if lowered == "null":
        return None
    if _NUMBER_RE.match(stripped):
        number = float(stripped)
        if re.match(r"^[+-]?\d+$", stripped):
            return int(stripped)
        return number
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in "'\"":
        body = stripped[1:-1]
        return re.sub(r"\\(.)", r"\1", body)
    raise TransformError(
        f"expected a literal (number, quoted string, true, false or null), got {stripped!r}"
        + (f" in {context!r}" if context else ""),
        details={"value": stripped},
    )
