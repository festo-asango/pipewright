"""A small logic-less template engine in the spirit of Mustache.

Syntax:

``{{ name }}``
    Insert a value, HTML-escaped by default.  Dotted names (``user.name``,
    ``items.0``) walk mappings, attributes and list indexes; ``{{ . }}`` is
    the current item.
``{{{ name }}}`` / ``{{& name }}``
    Insert without escaping.
``{{ name | upper }}``, ``{{ price | number:2 }}``, ``{{ x | default:"n/a" | upper }}``
    Pipe values through filters; arguments are literals or names.
``{{# section }}...{{/ section }}``
    Repeat for each item of a list, render once with a mapping or object
    pushed onto the context, or render once if the value is truthy.  Inside
    loops ``@index`` (0-based), ``@number`` (1-based), ``@first`` and
    ``@last`` are available.
``{{^ section }}...{{/ section }}``
    Render only if the value is missing, falsy or an empty list.
``{{! comment }}``
    Ignored.

Section and comment tags that stand alone on a line remove that
line from the output, so templates can be laid out readably.  Templates are
compiled once and rendered many times; errors carry line and column
numbers.
"""

from __future__ import annotations

import bisect
import dataclasses
import functools
import html
import json
import re
from typing import Any, Callable, Mapping, Sequence

from .errors import TemplateError
from .inflect import plural_phrase, pluralize
from .numbers import format_number, format_percent, humanize_bytes
from .text import slugify, truncate

__all__ = ["DEFAULT_FILTERS", "Template", "render"]

_MISSING = object()
_PATH_RE = re.compile(r"^(?:\.|@[a-z]+|[A-Za-z_][\w-]*(?:\.[\w-]+)*)$")
_ARG_RE = re.compile(
    r"""\s*(?:
        "(?P<dq>(?:[^"\\]|\\.)*)"
      | '(?P<sq>(?:[^'\\]|\\.)*)'
      | (?P<num>-?\d+(?:\.\d+)?)
      | (?P<const>true|false|null|none)\b
      | (?P<path>\.|@[a-z]+|[A-Za-z_][\w-]*(?:\.[\w-]+)*)
    )\s*(?P<sep>,|$)""",
    re.VERBOSE,
)
_STANDALONE = frozenset({"section", "inverted", "close", "comment"})
_SIGILS = {"#": "section", "^": "inverted", "/": "close", "!": "comment", "&": "raw"}


def _f_default(value: Any, fallback: Any = "") -> Any:
    return fallback if value is None or value == "" else value


def _f_join(value: Any, separator: str = ", ") -> str:
    return separator.join("" if v is None else str(v) for v in value)


def _f_items(value: Mapping[Any, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": v} for k, v in value.items()]


def _f_plural(value: Any, word: str | None = None) -> str:
    return pluralize(str(value)) if word is None else plural_phrase(value, word)


DEFAULT_FILTERS: dict[str, Callable[..., Any]] = {
    "upper": lambda v: str(v).upper(),
    "lower": lambda v: str(v).lower(),
    "title": lambda v: str(v).title(),
    "capitalize": lambda v: str(v).capitalize(),
    "strip": lambda v: str(v).strip(),
    "length": len,
    "default": _f_default,
    "join": _f_join,
    "sort": sorted,
    "items": _f_items,
    "truncate": lambda v, width=40, ellipsis="…": truncate(str(v), int(width), ellipsis=ellipsis),
    "round": lambda v, ndigits=0: round(v, int(ndigits)),
    "number": lambda v, precision=None: format_number(v, precision=None if precision is None else int(precision)),
    "percent": lambda v, precision=1: format_percent(v, precision=int(precision)),
    "bytes": lambda v: humanize_bytes(v),
    "json": lambda v: json.dumps(v, default=str, ensure_ascii=False),
    "slugify": lambda v: slugify(str(v)),
    "date": lambda v, fmt="%Y-%m-%d": v.strftime(fmt),
    "pluralize": _f_plural,
}


@dataclasses.dataclass(frozen=True)
class _Filter:
    name: str
    fn: Callable[..., Any]
    args: tuple[tuple[str, Any], ...]  # ("lit", value) or ("path", path)


@dataclasses.dataclass(frozen=True)
class _Expr:
    path: str
    filters: tuple[_Filter, ...]
    line: int
    column: int

    @property
    def has_default(self) -> bool:
        return any(f.name == "default" for f in self.filters)


@dataclasses.dataclass
class _Var:
    expr: _Expr
    escape: bool


@dataclasses.dataclass
class _Section:
    expr: _Expr
    inverted: bool
    children: list[Any]


@dataclasses.dataclass
class _Token:
    kind: str
    value: str
    line: int
    column: int


class _Positions:
    """Maps source offsets to 1-based line and column numbers."""

    def __init__(self, source: str) -> None:
        self._newlines = [i for i, ch in enumerate(source) if ch == "\n"]

    def at(self, offset: int) -> tuple[int, int]:
        index = bisect.bisect_left(self._newlines, offset)
        line_start = self._newlines[index - 1] + 1 if index else 0
        return index + 1, offset - line_start + 1


def _tokenize(source: str, name: str) -> list[_Token]:
    positions = _Positions(source)
    tokens: list[_Token] = []
    pos = text_start = 0
    while True:
        start = source.find("{{", pos)
        if start == -1:
            break
        triple = source.startswith("{{{", start)
        opener, closer = ("{{{", "}}}") if triple else ("{{", "}}")
        end = source.find(closer, start + len(opener))
        line, column = positions.at(start)
        if end == -1:
            raise TemplateError(f"unclosed tag; expected {closer!r}", name=name, line=line, column=column)
        inner = source[start + len(opener) : end].strip()
        tag_end = end + len(closer)
        if triple:
            kind, content = "raw", inner
        elif inner[:1] in _SIGILS:
            kind, content = _SIGILS[inner[0]], inner[1:].strip()
        else:
            kind, content = "var", inner
        if not content and kind != "comment":
            raise TemplateError("empty tag", name=name, line=line, column=column)
        text_end = start
        if kind in _STANDALONE:
            line_start = source.rfind("\n", 0, start) + 1
            line_end = source.find("\n", tag_end)
            rest = source[tag_end : len(source) if line_end == -1 else line_end]
            if not source[line_start:start].strip() and not rest.strip():
                text_end = max(line_start, text_start)
                tag_end = len(source) if line_end == -1 else line_end + 1
        if text_end > text_start:
            tokens.append(_Token("text", source[text_start:text_end], *positions.at(text_start)))
        if kind != "comment":
            tokens.append(_Token(kind, content, line, column))
        pos = text_start = tag_end
    if text_start < len(source):
        tokens.append(_Token("text", source[text_start:], *positions.at(text_start)))
    return tokens
