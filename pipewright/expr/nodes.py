"""Abstract syntax tree for row expressions.

Nodes are frozen dataclasses: they compare by structure (source positions are
ignored) and can be shared freely between trees.  Each class lists the names
of its child-bearing fields in ``_children`` so that generic traversal
(:meth:`Node.children`, :meth:`Node.replace_children`, :func:`walk`) and the
:class:`NodeVisitor` / :class:`NodeTransformer` bases work for every node
type without per-class boilerplate.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, ClassVar, Generic, Iterator, TypeVar

from ..core.types import DataType, type_of

T = TypeVar("T")

ARITHMETIC_OPS = frozenset({"+", "-", "*", "/", "%"})
BINARY_OPS = ARITHMETIC_OPS | {"||"}
COMPARISON_OPS = frozenset({"=", "!=", "<", "<=", ">", ">="})
#: Comparison spelled with its operands swapped (``a < b`` == ``b > a``).
FLIPPED_COMPARISON = {"=": "=", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
#: Logical complement of each comparison under three-valued logic.
NEGATED_COMPARISON = {"=": "!=", "!=": "=", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}


@dataclasses.dataclass(frozen=True)
class Node:
    """Base class of all expression nodes.

    ``pos`` and ``end`` delimit the source span the node was parsed from
    (``-1`` for synthesised nodes); they do not take part in equality.
    """

    pos: int = dataclasses.field(default=-1, compare=False, repr=False, kw_only=True)
    end: int = dataclasses.field(default=-1, compare=False, repr=False, kw_only=True)

    _children: ClassVar[tuple[str, ...]] = ()

    def children(self) -> tuple["Node", ...]:
        """Direct child nodes in evaluation order."""
        result: list[Node] = []
        for name in self._children:
            value = getattr(self, name)
            if isinstance(value, tuple):
                result.extend(value)
            elif value is not None:
                result.append(value)
        return tuple(result)

    def replace_children(self, fn: Callable[["Node"], "Node"]) -> "Node":
        """Return a copy with ``fn`` applied to every child (``self`` if unchanged)."""
        changes: dict[str, Any] = {}
        for name in self._children:
            value = getattr(self, name)
            if isinstance(value, tuple):
                new_items = tuple(fn(item) for item in value)
                if any(a is not b for a, b in zip(new_items, value)):
                    changes[name] = new_items
            elif value is not None:
                new_value = fn(value)
                if new_value is not value:
                    changes[name] = new_value
        return dataclasses.replace(self, **changes) if changes else self

    def at(self, pos: int, end: int) -> "Node":
        """Return a copy carrying the given source span."""
        return dataclasses.replace(self, pos=pos, end=end)

    def __str__(self) -> str:
        from .printer import to_source

        return to_source(self)


@dataclasses.dataclass(frozen=True)
class Literal(Node):
    """A constant: number, string, boolean, null, temporal value or list."""

    value: Any

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Literal):
            return NotImplemented
        return type(self.value) is type(other.value) and self.value == other.value

    def __hash__(self) -> int:
        try:
            return hash((type(self.value), self.value))
        except TypeError:
            return hash((type(self.value), repr(self.value)))

    @property
    def dtype(self) -> DataType:
        return type_of(self.value)

    @property
    def is_null(self) -> bool:
        return self.value is None


@dataclasses.dataclass(frozen=True)
class Column(Node):
    """Reference to a column of the current row."""

    name: str


@dataclasses.dataclass(frozen=True)
class Parameter(Node):
    """Named placeholder ``$name`` replaced by a value before evaluation."""

    name: str


@dataclasses.dataclass(frozen=True)
class Unary(Node):
    """Arithmetic sign: ``-x`` or ``+x``."""

    op: str
    operand: Node
    _children: ClassVar[tuple[str, ...]] = ("operand",)


@dataclasses.dataclass(frozen=True)
class Not(Node):
    """Logical negation under three-valued logic."""

    operand: Node
    _children: ClassVar[tuple[str, ...]] = ("operand",)


@dataclasses.dataclass(frozen=True)
class BinaryOp(Node):
    """Arithmetic (``+ - * / %``) or string concatenation (``||``)."""

    op: str
    left: Node
    right: Node
    _children: ClassVar[tuple[str, ...]] = ("left", "right")


@dataclasses.dataclass(frozen=True)
class Comparison(Node):
    """``= != < <= > >=``; ``==`` and ``<>`` are normalised by the parser."""

    op: str
    left: Node
    right: Node
    _children: ClassVar[tuple[str, ...]] = ("left", "right")


@dataclasses.dataclass(frozen=True)
class BoolOp(Node):
    """N-ary ``and`` / ``or`` with SQL three-valued logic."""

    op: str
    operands: tuple[Node, ...]
    _children: ClassVar[tuple[str, ...]] = ("operands",)


@dataclasses.dataclass(frozen=True)
class IsNull(Node):
    """``x is null`` / ``x is not null``."""

    operand: Node
    negated: bool = False
    _children: ClassVar[tuple[str, ...]] = ("operand",)


@dataclasses.dataclass(frozen=True)
class IsBool(Node):
    """``x is [not] true`` / ``x is [not] false``; never returns null."""

    operand: Node
    value: bool
    negated: bool = False
    _children: ClassVar[tuple[str, ...]] = ("operand",)


@dataclasses.dataclass(frozen=True)
class IsDistinct(Node):
    """Null-safe comparison ``a is [not] distinct from b``."""

    left: Node
    right: Node
    negated: bool = False
    _children: ClassVar[tuple[str, ...]] = ("left", "right")


@dataclasses.dataclass(frozen=True)
class InList(Node):
    """``x [not] in (a, b, ...)``."""

    operand: Node
    items: tuple[Node, ...]
    negated: bool = False
    _children: ClassVar[tuple[str, ...]] = ("operand", "items")


@dataclasses.dataclass(frozen=True)
class Between(Node):
    """``x [not] between low and high`` (inclusive bounds)."""

    operand: Node
    low: Node
    high: Node
    negated: bool = False
    _children: ClassVar[tuple[str, ...]] = ("operand", "low", "high")


@dataclasses.dataclass(frozen=True)
class Like(Node):
    """``x [not] like pattern`` / ``ilike`` with ``%`` and ``_`` wildcards."""

    operand: Node
    pattern: Node
    negated: bool = False
    case_insensitive: bool = False
    _children: ClassVar[tuple[str, ...]] = ("operand", "pattern")


@dataclasses.dataclass(frozen=True)
class RegexMatch(Node):
    """``x ~ pattern`` (``~*`` case-insensitive, ``!~`` negated); searches anywhere."""

    operand: Node
    pattern: Node
    negated: bool = False
    case_insensitive: bool = False
    _children: ClassVar[tuple[str, ...]] = ("operand", "pattern")


@dataclasses.dataclass(frozen=True)
class Member(Node):
    """Field access ``a.b`` on maps (and a few temporal attributes)."""

    operand: Node
    name: str
    _children: ClassVar[tuple[str, ...]] = ("operand",)


@dataclasses.dataclass(frozen=True)
class Index(Node):
    """Subscript ``a[0]`` on lists/strings or ``m['key']`` on maps."""

    operand: Node
    index: Node
    _children: ClassVar[tuple[str, ...]] = ("operand", "index")


@dataclasses.dataclass(frozen=True)
class Call(Node):
    """Scalar function call; ``name`` is lower-cased."""

    name: str
    args: tuple[Node, ...] = ()
    _children: ClassVar[tuple[str, ...]] = ("args",)


@dataclasses.dataclass(frozen=True)
class ListExpr(Node):
    """List constructor ``[a, b, ...]``."""

    items: tuple[Node, ...] = ()
    _children: ClassVar[tuple[str, ...]] = ("items",)


@dataclasses.dataclass(frozen=True)
class When(Node):
    """One ``when ... then ...`` arm of a :class:`Case`."""

    condition: Node
    result: Node
    _children: ClassVar[tuple[str, ...]] = ("condition", "result")


@dataclasses.dataclass(frozen=True)
class Case(Node):
    """``case [operand] when ... then ... [else ...] end``.

    With an ``operand`` (simple form) each ``when`` value is compared for
    equality with it; otherwise (searched form) each condition is tested.
    """

    operand: Node | None
    whens: tuple[When, ...]
    default: Node | None = None
    _children: ClassVar[tuple[str, ...]] = ("operand", "whens", "default")


@dataclasses.dataclass(frozen=True)
class Cast(Node):
    """``cast(x as type)`` / ``x::type``; ``safe`` (``try_cast``) yields null on failure."""

    operand: Node
    target: DataType
    safe: bool = False
    _children: ClassVar[tuple[str, ...]] = ("operand",)


def walk(node: Node) -> Iterator[Node]:
    """Yield ``node`` and all of its descendants in pre-order."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children()))


def count_nodes(node: Node) -> int:
    """Total number of nodes in the tree."""
    return sum(1 for _ in walk(node))


def depth(node: Node) -> int:
    """Height of the tree (a lone literal has depth 1)."""
    children = node.children()
    return 1 + (max(depth(child) for child in children) if children else 0)


class NodeVisitor(Generic[T]):
    """Dispatches ``visit(node)`` to ``visit_<ClassName>(node, *args)``.

    Unhandled node types go to :meth:`generic_visit`, which by default visits
    every child and returns ``None``.  Extra positional and keyword arguments
    are forwarded unchanged, which lets evaluators thread the current row
    through the traversal.
    """

    _method_cache: ClassVar[dict[tuple[type, type], str]] = {}

    def visit(self, node: Node, *args: Any, **kwargs: Any) -> T:
        key = (type(self), type(node))
        name = NodeVisitor._method_cache.get(key)
        if name is None:
            candidate = "visit_" + type(node).__name__
            name = candidate if hasattr(self, candidate) else "generic_visit"
            NodeVisitor._method_cache[key] = name
        return getattr(self, name)(node, *args, **kwargs)

    def generic_visit(self, node: Node, *args: Any, **kwargs: Any) -> Any:
        for child in node.children():
            self.visit(child, *args, **kwargs)
        return None


class NodeTransformer(NodeVisitor[Node]):
    """Visitor that rebuilds the tree.

    The default :meth:`generic_visit` transforms the children and returns a
    copy of the node only if one of them changed, so untouched subtrees are
    shared with the input.
    """

    def generic_visit(self, node: Node, *args: Any, **kwargs: Any) -> Node:
        return node.replace_children(lambda child: self.visit(child, *args, **kwargs))


def lit(value: Any) -> Literal:
    """Shorthand for :class:`Literal`."""
    return Literal(value)


def col(name: str) -> Column:
    """Shorthand for :class:`Column`."""
    return Column(name)


def call(name: str, *args: Node) -> Call:
    """Shorthand for :class:`Call` (the name is lower-cased)."""
    return Call(name.lower(), tuple(args))


def conjunction(nodes: list[Node] | tuple[Node, ...]) -> Node:
    """Combine predicates with ``and`` (``true`` for an empty list)."""
    return _combine("and", nodes, True)


def disjunction(nodes: list[Node] | tuple[Node, ...]) -> Node:
    """Combine predicates with ``or`` (``false`` for an empty list)."""
    return _combine("or", nodes, False)


def _combine(op: str, nodes: list[Node] | tuple[Node, ...], empty: bool) -> Node:
    flat: list[Node] = []
    for node in nodes:
        if isinstance(node, BoolOp) and node.op == op:
            flat.extend(node.operands)
        else:
            flat.append(node)
    if not flat:
        return Literal(empty)
    if len(flat) == 1:
        return flat[0]
    return BoolOp(op, tuple(flat))
