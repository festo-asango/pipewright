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


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


class Template:
    """A compiled template.

    ``name`` appears in error messages and ``filters`` adds or overrides
    filters (``name -> callable(value, *args)``).  With ``strict`` missing
    variables raise :class:`~pipewright.util.errors.TemplateError` instead of
    rendering as empty strings (unless a ``default`` filter is applied).
    ``autoescape`` HTML-escapes ``{{ }}`` output.
    """

    def __init__(self, source: str, *, name: str = "<template>", filters: Mapping[str, Callable[..., Any]] | None = None,
                 strict: bool = False, autoescape: bool = True) -> None:
        self.source = source
        self.name = name
        self.filters = {**DEFAULT_FILTERS, **(filters or {})}
        self.strict = strict
        self.autoescape = autoescape
        self._nodes = self._parse(_tokenize(source, name))

    def _error(self, message: str, line: int | None = None, column: int | None = None) -> TemplateError:
        return TemplateError(message, name=self.name, line=line, column=column)

    def _parse(self, tokens: Sequence[_Token]) -> list[Any]:
        root: list[Any] = []
        stack: list[tuple[_Token, list[Any]]] = []
        current = root
        for token in tokens:
            if token.kind == "text":
                current.append(token.value)
            elif token.kind in ("var", "raw"):
                current.append(_Var(self._parse_expr(token), escape=token.kind == "var" and self.autoescape))
            elif token.kind in ("section", "inverted"):
                children: list[Any] = []
                current.append(_Section(self._parse_expr(token), token.kind == "inverted", children))
                stack.append((token, current))
                current = children
            elif token.kind == "close":
                if not stack:
                    raise self._error(f"closing tag {{{{/ {token.value} }}}} has no open section", token.line, token.column)
                opened, parent = stack.pop()
                if token.value not in (opened.value, _split_pipes(opened.value)[0].strip()):
                    message = f"closing tag {{{{/ {token.value} }}}} does not match section {opened.value!r} opened at line {opened.line}"
                    raise self._error(message, token.line, token.column)
                current = parent
        if stack:
            opened = stack[-1][0]
            raise self._error(f"section {opened.value!r} is never closed", opened.line, opened.column)
        return root

    def _parse_expr(self, token: _Token) -> _Expr:
        parts = _split_pipes(token.value)
        path = parts[0].strip()
        if not _PATH_RE.match(path):
            raise self._error(f"invalid variable name {path!r}", token.line, token.column)
        filters = []
        for raw in parts[1:]:
            name, _, arg_text = raw.strip().partition(":")
            name = name.strip()
            fn = self.filters.get(name)
            if fn is None:
                known = ", ".join(sorted(self.filters))
                raise self._error(f"unknown filter {name!r} (known filters: {known})", token.line, token.column)
            filters.append(_Filter(name, fn, self._parse_args(arg_text, token) if arg_text.strip() else ()))
        return _Expr(path, tuple(filters), token.line, token.column)

    def _parse_args(self, text: str, token: _Token) -> tuple[tuple[str, Any], ...]:
        args: list[tuple[str, Any]] = []
        pos = 0
        while pos < len(text):
            match = _ARG_RE.match(text, pos)
            if match is None or match.end() == pos:
                raise self._error(f"invalid filter argument near {text[pos:]!r}", token.line, token.column)
            quoted = match.group("dq") if match.group("dq") is not None else match.group("sq")
            if quoted is not None:
                args.append(("lit", _unescape(quoted)))
            elif match.group("num") is not None:
                number = match.group("num")
                args.append(("lit", float(number) if "." in number else int(number)))
            elif match.group("const") is not None:
                args.append(("lit", {"true": True, "false": False}.get(match.group("const"))))
            else:
                args.append(("path", match.group("path")))
            pos = match.end()
            if match.group("sep") == "" and pos < len(text):
                raise self._error(f"expected ',' between filter arguments in {text!r}", token.line, token.column)
        return tuple(args)

    def render(self, context: Mapping[str, Any] | Any = None, /, **values: Any) -> str:
        """Render with ``context`` (a mapping or object) plus keyword ``values`` (which take precedence)."""
        stack: list[Any] = []
        if context is not None:
            stack.append(context)
        if values:
            stack.append(values)
        out: list[str] = []
        self._render(self._nodes, stack, [], out)
        return "".join(out)

    __call__ = render

    def _render(self, nodes: list[Any], stack: list[Any], loops: list[dict[str, Any]], out: list[str]) -> None:
        for node in nodes:
            if isinstance(node, str):
                out.append(node)
            elif isinstance(node, _Var):
                value = self._evaluate(node.expr, stack, loops)
                if value is None:
                    continue
                text = _to_text(value)
                out.append(html.escape(text, quote=True) if node.escape else text)
            else:
                self._render_section(node, stack, loops, out)

    def _render_section(self, node: _Section, stack: list[Any], loops: list[dict[str, Any]], out: list[str]) -> None:
        value = self._evaluate(node.expr, stack, loops, allow_missing=True)
        items = _as_items(value)
        if node.inverted:
            if not items:
                self._render(node.children, stack, loops, out)
            return
        if not items:
            return
        if value is True or not isinstance(value, (list, tuple)) and not _is_iterable(value):
            pushed = [] if value is True else [value]
            self._render(node.children, stack + pushed, loops, out)
            return
        count = len(items)
        for index, item in enumerate(items):
            meta = {"@index": index, "@number": index + 1, "@first": index == 0, "@last": index == count - 1}
            self._render(node.children, stack + [item], loops + [meta], out)

    def _lookup(self, path: str, stack: list[Any], loops: list[dict[str, Any]]) -> Any:
        if path == ".":
            return stack[-1] if stack else _MISSING
        if path.startswith("@"):
            return loops[-1].get(path, _MISSING) if loops else _MISSING
        head, *rest = path.split(".")
        for frame in reversed(stack):
            value = _get(frame, head)
            if value is not _MISSING:
                for segment in rest:
                    value = _get(value, segment)
                    if value is _MISSING:
                        return _MISSING
                return value
        return _MISSING

    def _evaluate(self, expr: _Expr, stack: list[Any], loops: list[dict[str, Any]], *, allow_missing: bool = False) -> Any:
        value = self._lookup(expr.path, stack, loops)
        if value is _MISSING:
            if self.strict and not allow_missing and not expr.has_default:
                raise self._error(f"undefined variable {expr.path!r}", expr.line, expr.column)
            value = None
        for flt in expr.filters:
            args = [arg if kind == "lit" else self._lookup(arg, stack, loops) for kind, arg in flt.args]
            args = [None if arg is _MISSING else arg for arg in args]
            if value is None and flt.name != "default":
                continue
            try:
                value = flt.fn(value, *args)
            except Exception as exc:  # noqa: BLE001 - user filters may raise anything
                raise self._error(f"filter {flt.name!r} failed on {_preview(value)}: {exc}", expr.line, expr.column) from exc
        return value


def _split_pipes(text: str) -> list[str]:
    parts, current, quote = [], [], ""
    escaped = False
    for ch in text:
        if escaped:
            current.append(ch)
            escaped = False
            continue
        if ch == "\\" and quote:
            escaped = True
            current.append(ch)
            continue
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "|":
            parts.append("".join(current))
            current = []
            continue
        current.append(ch)
    parts.append("".join(current))
    return parts


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, Mapping):
        if key in obj:
            return obj[key]
        if key.isdigit() and int(key) in obj:
            return obj[int(key)]
        return _MISSING
    if isinstance(obj, (list, tuple)) and (key.isdigit() or key.startswith("-") and key[1:].isdigit()):
        index = int(key)
        return obj[index] if -len(obj) <= index < len(obj) else _MISSING
    if key.startswith("_") or obj is None or isinstance(obj, (str, int, float, bool)):
        return _MISSING
    return getattr(obj, key, _MISSING)


def _is_iterable(value: Any) -> bool:
    return not isinstance(value, (str, bytes, Mapping)) and hasattr(value, "__iter__")


def _as_items(value: Any) -> list[Any]:
    """Normalise a section value: ``[]`` means "do not render"."""
    if value is None or value is False:
        return []
    if isinstance(value, (list, tuple)) or _is_iterable(value):
        return list(value)
    return [value] if value else []


def _to_text(value: Any) -> str:
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


def _preview(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


@functools.lru_cache(maxsize=256)
def _compiled(source: str) -> Template:
    return Template(source)


def render(source: str, context: Mapping[str, Any] | Any = None, /, **values: Any) -> str:
    """Compile (with caching of recent sources) and render ``source`` with default settings."""
    return _compiled(source).render(context, **values)
