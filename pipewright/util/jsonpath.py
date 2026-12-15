"""Query and update nested JSON-like data with a JSONPath subset.

=========================  ======================================================
``$``                      the root (may be omitted: ``a.b`` means ``$.a.b``)
``.name``, ``['name']``    child member (the quoted form allows any characters)
``[0]``, ``[-1]``          list index (negative counts from the end)
``*``, ``[*]``             every member or element
``..name``, ``..*``        recursive descent
``[0,2]``, ``['a','b']``   union of indexes or names
``[1:5]``, ``[::2]``       slices with optional start, stop and step
``[?(@.price < 10)]``      filters: ``== != < <= > >=``, ``&& || !``, parentheses,
                           existence tests (``[?(@.isbn)]``) and ``$`` references
=========================  ======================================================

``get(order, "$.items[?(@.qty > 1)].sku")`` returns the first match;
``set_value(config, "$.servers[0].port", 8080)`` and ``delete`` update data
in place.
"""

from __future__ import annotations

import dataclasses
import functools
import operator
import re
from typing import Any, Callable, Iterator, Mapping, MutableMapping, MutableSequence, Sequence

from .errors import JSONPathError

__all__ = ["JSONPath", "JSONPathMatch", "compile_path", "delete", "format_path", "get", "get_all", "set_value"]

_MISSING = object()
_NAME_RE = re.compile(r"[A-Za-z_$][\w$-]*")
_INT_RE = re.compile(r"-?\d+")
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_COMPARISONS = (
    ("==", operator.eq), ("!=", operator.ne), ("<=", operator.le), (">=", operator.ge), ("<", operator.lt), (">", operator.gt),
)
PathKey = str | int
Hit = tuple[tuple[PathKey, ...], Any]
Predicate = Callable[[Any, Any], Any]


@dataclasses.dataclass(frozen=True)
class JSONPathMatch:
    """A located value: ``path`` holds the keys and indexes leading to it from the root."""

    path: tuple[PathKey, ...]
    value: Any

    @property
    def location(self) -> str:
        """Normalised path string such as ``$['items'][0]``."""
        return format_path(self.path)


def format_path(path: Sequence[PathKey]) -> str:
    """Render a key/index sequence as a normalised JSONPath."""
    parts = ["$"]
    for key in path:
        if isinstance(key, int):
            parts.append(f"[{key}]")
        else:
            parts.append("['" + key.replace("\\", "\\\\").replace("'", "\\'") + "']")
    return "".join(parts)


def _is_list(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _children(value: Any, path: tuple[PathKey, ...]) -> Iterator[Hit]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield path + (key,), child
    elif _is_list(value):
        for index, child in enumerate(value):
            yield path + (index,), child


def _descend(value: Any, path: tuple[PathKey, ...]) -> Iterator[Hit]:
    yield path, value
    for child_path, child in _children(value, path):
        yield from _descend(child, child_path)


class _Selector:
    singular = False

    def select(self, value: Any, path: tuple[PathKey, ...], root: Any) -> Iterator[Hit]:
        raise NotImplementedError


@dataclasses.dataclass(frozen=True)
class _Name(_Selector):
    name: str
    singular = True

    def select(self, value, path, root):
        if isinstance(value, Mapping) and self.name in value:
            yield path + (self.name,), value[self.name]


@dataclasses.dataclass(frozen=True)
class _Index(_Selector):
    index: int
    singular = True

    def select(self, value, path, root):
        if _is_list(value):
            index = self.index + len(value) if self.index < 0 else self.index
            if 0 <= index < len(value):
                yield path + (index,), value[index]


class _Wildcard(_Selector):
    def select(self, value, path, root):
        return _children(value, path)


@dataclasses.dataclass(frozen=True)
class _Union(_Selector):
    members: tuple[_Selector, ...]

    def select(self, value, path, root):
        for member in self.members:
            yield from member.select(value, path, root)


@dataclasses.dataclass(frozen=True)
class _Slice(_Selector):
    start: int | None
    stop: int | None
    step: int | None

    def select(self, value, path, root):
        if _is_list(value):
            for index in range(len(value))[slice(self.start, self.stop, self.step)]:
                yield path + (index,), value[index]


@dataclasses.dataclass(frozen=True)
class _Filter(_Selector):
    predicate: Predicate

    def select(self, value, path, root):
        for child_path, child in _children(value, path):
            if _truth(self.predicate(child, root)):
                yield child_path, child


@dataclasses.dataclass(frozen=True)
class _Recursive(_Selector):
    inner: _Selector

    def select(self, value, path, root):
        for node_path, node in _descend(value, path):
            yield from self.inner.select(node, node_path, root)


class _Parser:
    """Recursive-descent parser; filter expressions compile to closures ``fn(current, root)``."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def error(self, message: str, position: int | None = None) -> JSONPathError:
        return JSONPathError(message, path=self.text, position=self.pos if position is None else position)

    def peek(self, count: int = 1) -> str:
        return self.text[self.pos : self.pos + count]

    def skip_ws(self) -> None:
        while self.peek().isspace():
            self.pos += 1

    def expect(self, token: str) -> None:
        self.skip_ws()
        if not self.text.startswith(token, self.pos):
            raise self.error(f"expected {token!r}, found {self.peek() or 'end of path'!r}")
        self.pos += len(token)

    def parse_path(self) -> list[_Selector]:
        self.skip_ws()
        if self.peek() == "$":
            self.pos += 1
        elif self.peek() not in (".", "["):
            self.text, self.pos = "$." + self.text[self.pos :], 1
        selectors = self.parse_segments()
        self.skip_ws()
        if self.pos < len(self.text):
            raise self.error(f"unexpected character {self.peek()!r}")
        return selectors

    def parse_segments(self) -> list[_Selector]:
        selectors: list[_Selector] = []
        while True:
            if self.peek(2) == "..":
                self.pos += 2
                selectors.append(_Recursive(self.parse_bracket() if self.peek() == "[" else self.parse_dot_member()))
            elif self.peek() == ".":
                self.pos += 1
                selectors.append(self.parse_dot_member())
            elif self.peek() == "[":
                selectors.append(self.parse_bracket())
            else:
                return selectors

    def parse_dot_member(self) -> _Selector:
        if self.peek() == "*":
            self.pos += 1
            return _Wildcard()
        match = _NAME_RE.match(self.text, self.pos)
        if match is None:
            raise self.error("expected a member name after '.'")
        self.pos = match.end()
        return _Name(match.group(0))

    def parse_bracket(self) -> _Selector:
        start = self.pos
        self.expect("[")
        self.skip_ws()
        if self.peek() == "*":
            self.pos += 1
            self.expect("]")
            return _Wildcard()
        if self.peek() == "?":
            self.pos += 1
            predicate = self.parse_or()
            self.expect("]")
            return _Filter(predicate)
        members: list[_Selector] = []
        while True:
            self.skip_ws()
            members.append(self.parse_bracket_member())
            self.skip_ws()
            if self.peek() == "]":
                self.pos += 1
                break
            if self.peek() != ",":
                raise self.error("expected ',' or ']' in bracket expression")
            self.pos += 1
        if len(members) > 1 and any(isinstance(m, _Slice) for m in members):
            raise self.error("slices cannot be combined with other members", start)
        return members[0] if len(members) == 1 else _Union(tuple(members))

    def parse_bracket_member(self) -> _Selector:
        if self.peek() in ("'", '"'):
            return _Name(self.parse_string())
        start = self.pos
        bounds: list[int | None] = []
        current: int | None = None
        while True:
            self.skip_ws()
            match = _INT_RE.match(self.text, self.pos)
            if match is not None:
                current, self.pos = int(match.group(0)), match.end()
                self.skip_ws()
            if self.peek() != ":":
                break
            bounds.append(current)
            current = None
            self.pos += 1
        if not bounds:
            if current is None:
                raise self.error("expected an index, a quoted name, '*', a slice or a filter", start)
            return _Index(current)
        bounds += [current] + [None] * (2 - len(bounds))
        if len(bounds) > 3:
            raise self.error("a slice has at most three parts", start)
        if bounds[2] == 0:
            raise self.error("slice step cannot be zero", start)
        return _Slice(*bounds)

    def parse_string(self) -> str:
        quote, start = self.text[self.pos], self.pos
        self.pos += 1
        out: list[str] = []
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch == "\\" and self.pos + 1 < len(self.text):
                out.append({"n": "\n", "t": "\t"}.get(self.text[self.pos + 1], self.text[self.pos + 1]))
                self.pos += 2
                continue
            self.pos += 1
            if ch == quote:
                return "".join(out)
            out.append(ch)
        raise self.error("unterminated string", start)

    def _logical(self, token: str, operand: Callable[[], Predicate], combine: Callable[[bool, Callable[[], bool]], bool]) -> Predicate:
        left = operand()
        while True:
            self.skip_ws()
            if self.peek(2) != token:
                return left
            self.pos += 2
            right = operand()
            left = (lambda a, b: lambda cur, root: combine(_truth(a(cur, root)), lambda: _truth(b(cur, root))))(left, right)

    def parse_or(self) -> Predicate:
        return self._logical("||", self.parse_and, lambda a, b: a or b())

    def parse_and(self) -> Predicate:
        return self._logical("&&", self.parse_not, lambda a, b: a and b())

    def parse_not(self) -> Predicate:
        self.skip_ws()
        if self.peek() == "!" and self.peek(2) != "!=":
            self.pos += 1
            inner = self.parse_not()
            return lambda cur, root: not _truth(inner(cur, root))
        return self.parse_comparison()

    def parse_comparison(self) -> Predicate:
        left = self.parse_operand()
        self.skip_ws()
        for token, op in _COMPARISONS:
            if self.text.startswith(token, self.pos):
                self.pos += len(token)
                right = self.parse_operand()
                return lambda cur, root: _compare(op, left(cur, root), right(cur, root))
        return left

    def parse_operand(self) -> Predicate:
        self.skip_ws()
        ch = self.peek()
        if ch in ("@", "$"):
            self.pos += 1
            selectors = self.parse_segments()
            return lambda cur, root: _resolve(root if ch == "$" else cur, selectors, root)
        if ch in ("'", '"'):
            literal = self.parse_string()
            return lambda cur, root: literal
        if ch == "(":
            self.pos += 1
            inner = self.parse_or()
            self.expect(")")
            return inner
        match = _NUMBER_RE.match(self.text, self.pos)
        if match is not None:
            self.pos = match.end()
            text = match.group(0)
            number = float(text) if any(c in text for c in ".eE") else int(text)
            return lambda cur, root: number
        for word, value in (("true", True), ("false", False), ("null", None)):
            if self.text.startswith(word, self.pos):
                self.pos += len(word)
                return lambda cur, root, value=value: value
        raise self.error("expected '@', '$', a literal or '(' in filter expression")


def _walk(value: Any, selectors: Sequence[_Selector], root: Any) -> list[Hit]:
    current: list[Hit] = [((), value)]
    for selector in selectors:
        current = [hit for path, node in current for hit in selector.select(node, path, root)]
        if not current:
            break
    return current


def _resolve(value: Any, selectors: Sequence[_Selector], root: Any) -> Any:
    hits = _walk(value, selectors, root)
    return hits[0][1] if hits else _MISSING


def _truth(value: Any) -> bool:
    return value is not _MISSING and value is not None and value is not False


def _compare(op: Callable[[Any, Any], bool], left: Any, right: Any) -> bool:
    """Compare with JSON semantics: missing values only equal each other, booleans never equal numbers."""
    if left is _MISSING or right is _MISSING:
        both = left is _MISSING and right is _MISSING
        return both if op is operator.eq else (op is operator.ne and not both)
    mixed_bool = isinstance(left, bool) != isinstance(right, bool)
    if op is operator.eq:
        return not mixed_bool and left == right
    if op is operator.ne:
        return mixed_bool or left != right
    try:
        return not mixed_bool and bool(op(left, right))
    except TypeError:
        return False


class JSONPath:
    """A compiled JSONPath expression."""

    def __init__(self, path: str) -> None:
        if not isinstance(path, str) or not path.strip():
            raise JSONPathError("JSONPath must be a non-empty string", path=str(path))
        self.path = path
        self.selectors = tuple(_Parser(path).parse_path())

    @property
    def is_singular(self) -> bool:
        """True when the path can address at most one value (names and indexes only)."""
        return all(s.singular for s in self.selectors)

    def find(self, data: Any) -> list[JSONPathMatch]:
        """All matches in document order."""
        return [JSONPathMatch(path, value) for path, value in _walk(data, self.selectors, data)]

    def values(self, data: Any) -> list[Any]:
        """Values of all matches."""
        return [value for _, value in _walk(data, self.selectors, data)]

    def set(self, data: Any, value: Any, *, create: bool = True) -> int:
        """Assign ``value`` at every match; returns the number of locations written.

        When nothing matches a singular path, missing intermediate objects (or
        lists, when the next step is an index) are created if ``create`` is
        true; an index equal to a list's length appends.
        """
        if not self.selectors:
            raise JSONPathError("cannot replace the root document", path=self.path)
        matches = self.find(data)
        for match in matches:
            _parent(data, match.path)[match.path[-1]] = value
        if matches or not create or not self.is_singular:
            return len(matches)
        node = data
        for selector, following in zip(self.selectors, self.selectors[1:] + (None,)):
            filler = value if following is None else ([] if isinstance(following, _Index) else {})
            if isinstance(selector, _Name) and isinstance(node, MutableMapping):
                key: PathKey = selector.name
                if following is None or key not in node:
                    node[key] = filler
            elif isinstance(selector, _Index) and isinstance(node, MutableSequence):
                key = selector.index + len(node) if selector.index < 0 else selector.index
                if key == len(node):
                    node.append(filler)
                elif not 0 <= key < len(node):
                    raise JSONPathError(f"index {selector.index} is out of range for a list of length {len(node)}", path=self.path)
                elif following is None:
                    node[key] = filler
            else:
                step = f"member {selector.name!r}" if isinstance(selector, _Name) else f"index [{selector.index}]"  # type: ignore[attr-defined]
                raise JSONPathError(f"cannot apply {step} to a {type(node).__name__}", path=self.path)
            node = node[key]
        return 1

    def delete(self, data: Any) -> int:
        """Remove every match; returns the number of values removed."""
        if not self.selectors:
            raise JSONPathError("cannot delete the root document", path=self.path)
        # Deepest and highest-index paths first, so earlier deletions do not shift later ones.
        paths = sorted({m.path for m in self.find(data)}, key=lambda p: [(isinstance(k, str), k) for k in p], reverse=True)
        removed = 0
        for path in paths:
            try:
                del _parent(data, path)[path[-1]]
            except (KeyError, IndexError, TypeError):
                continue
            removed += 1
        return removed

    def __repr__(self) -> str:
        return f"JSONPath({self.path!r})"


def _parent(data: Any, path: tuple[PathKey, ...]) -> Any:
    for key in path[:-1]:
        data = data[key]
    return data


@functools.lru_cache(maxsize=512)
def compile_path(path: str) -> JSONPath:
    """Compile (and cache) a JSONPath expression."""
    return JSONPath(path)


def get(data: Any, path: str, default: Any = _MISSING) -> Any:
    """First value matching ``path``; ``default`` if nothing matches (:class:`KeyError` without one)."""
    hits = _walk(data, compile_path(path).selectors, data)
    if hits:
        return hits[0][1]
    if default is _MISSING:
        raise KeyError(path)
    return default


def get_all(data: Any, path: str) -> list[Any]:
    """Every value matching ``path`` (possibly empty)."""
    return compile_path(path).values(data)


def set_value(data: Any, path: str, value: Any, *, create: bool = True) -> int:
    """Assign ``value`` at ``path`` in place; see :meth:`JSONPath.set`."""
    return compile_path(path).set(data, value, create=create)


def delete(data: Any, path: str) -> int:
    """Remove the values at ``path`` in place; returns how many were removed."""
    return compile_path(path).delete(data)
