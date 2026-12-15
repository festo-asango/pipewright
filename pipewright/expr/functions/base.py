"""Scalar function metadata and registration.

Every built-in function is a :class:`ScalarFunction` registered in
:data:`pipewright.core.registry.FUNCTIONS`.  Besides the implementation it
records a signature (parameter names, accepted type groups, optional and
variadic parameters), a return-type rule, whether it is deterministic and how
it treats nulls.  The type checker uses this metadata to validate calls and
infer result types; the optimizer only folds deterministic functions.

Registered objects are callable with plain values, so other subsystems (the
SQL engine, transforms) can use ``FUNCTIONS.get("upper")("abc")`` directly.
Plain Python callables registered by plugins are also accepted: they are
wrapped by :func:`resolve` with a signature derived from introspection.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any, Callable, Sequence

from ...core.errors import ExpressionError
from ...core.registry import FUNCTIONS
from ...core.types import DataType, common_supertype

#: Type groups usable in parameter specs, mapped to the accepted data types.
#: ``None`` means every type is accepted.
TYPE_GROUPS: dict[str, frozenset[DataType] | None] = {
    "any": None,
    "string": frozenset({DataType.STRING}),
    "text": frozenset(set(DataType) - {DataType.LIST, DataType.MAP}),
    "int": frozenset({DataType.INT, DataType.BOOL}),
    "number": frozenset({DataType.INT, DataType.FLOAT, DataType.DECIMAL, DataType.BOOL}),
    "bool": frozenset({DataType.BOOL, DataType.INT}),
    "date": frozenset({DataType.DATE, DataType.DATETIME, DataType.STRING}),
    "datetime": frozenset({DataType.DATE, DataType.DATETIME, DataType.STRING, DataType.INT, DataType.FLOAT}),
    "time": frozenset({DataType.TIME, DataType.DATETIME, DataType.STRING}),
    "duration": frozenset({DataType.DURATION, DataType.INT, DataType.FLOAT}),
    "list": frozenset({DataType.LIST}),
    "map": frozenset({DataType.MAP, DataType.STRING}),
    "sized": frozenset({DataType.STRING, DataType.LIST, DataType.MAP, DataType.BYTES}),
    "bytes": frozenset({DataType.BYTES, DataType.STRING}),
}

#: Sentinel passed to argument validators for non-constant arguments.
UNKNOWN = object()

ReturnRule = DataType | Callable[[Sequence[DataType]], DataType]


@dataclasses.dataclass(frozen=True)
class Param:
    """One declared parameter of a :class:`ScalarFunction`."""

    name: str
    group: str = "any"
    optional: bool = False
    variadic: bool = False

    @classmethod
    def parse(cls, spec: str) -> "Param":
        """Parse ``"name:group"`` with an optional ``?`` (optional) or ``...`` (variadic) suffix."""
        text = spec.strip()
        variadic = text.endswith("...")
        if variadic:
            text = text[:-3]
        optional = text.endswith("?")
        if optional:
            text = text[:-1]
        name, _, group = text.partition(":")
        group = group or "any"
        if group not in TYPE_GROUPS:
            raise ValueError(f"unknown parameter type group {group!r} in {spec!r}")
        return cls(name.strip(), group, optional, variadic)

    def accepts(self, dtype: DataType) -> bool:
        if dtype in (DataType.ANY, DataType.NULL):
            return True
        allowed = TYPE_GROUPS[self.group]
        return allowed is None or dtype in allowed

    def __str__(self) -> str:
        marker = "..." if self.variadic else "?" if self.optional else ""
        return f"{self.name}{marker}: {self.group}"


@dataclasses.dataclass(eq=False)
class ScalarFunction:
    """A registered scalar function and its signature metadata.

    ``propagate_nulls`` functions return null without calling ``impl`` when
    any argument is null.  ``lazy`` functions receive zero-argument callables
    instead of values so they can skip evaluating unused arguments (``if``,
    ``coalesce``).  ``validator`` receives the constant argument values (or
    :data:`UNKNOWN`) at compile time and returns an error message or ``None``.
    """

    name: str
    impl: Callable[..., Any]
    params: tuple[Param, ...] = ()
    returns: ReturnRule = DataType.ANY
    category: str = "other"
    deterministic: bool = True
    propagate_nulls: bool = True
    lazy: bool = False
    description: str = ""
    validator: Callable[[list[Any]], str | None] | None = None
    min_args: int = dataclasses.field(init=False)
    max_args: int | None = dataclasses.field(init=False)

    def __post_init__(self) -> None:
        self.min_args = sum(1 for p in self.params if not p.optional and not p.variadic)
        self.max_args = None if any(p.variadic for p in self.params) else len(self.params)

    # -- static checks -------------------------------------------------------------

    def arity_error(self, count: int) -> str | None:
        """Describe an arity problem for ``count`` arguments, or return ``None``."""
        if count >= self.min_args and (self.max_args is None or count <= self.max_args):
            return None
        if self.max_args is None:
            expected = f"at least {self.min_args}"
        elif self.min_args == self.max_args:
            expected = str(self.min_args)
        else:
            expected = f"{self.min_args} to {self.max_args}"
        plural = "" if expected == "1" else "s"
        return f"{self.name}() takes {expected} argument{plural} but {count} {'was' if count == 1 else 'were'} given"

    def param_for(self, index: int) -> Param | None:
        if index < len(self.params):
            return self.params[index]
        if self.params and self.params[-1].variadic:
            return self.params[-1]
        return None

    def type_errors(self, arg_types: Sequence[DataType]) -> list[tuple[int, str]]:
        """``(argument index, message)`` for every argument of an unacceptable type."""
        problems = []
        for index, dtype in enumerate(arg_types):
            param = self.param_for(index)
            if param is not None and not param.accepts(dtype):
                problems.append(
                    (index, f"argument {param.name!r} of {self.name}() expects {param.group}, got {dtype.value}")
                )
        return problems

    def return_type(self, arg_types: Sequence[DataType]) -> DataType:
        if isinstance(self.returns, DataType):
            return self.returns
        return self.returns(list(arg_types))

    def signature(self) -> str:
        """Readable signature, e.g. ``substr(s: text, start: int, length?: int) -> string``."""
        params = ", ".join(str(p) for p in self.params)
        returns = self.returns.value if isinstance(self.returns, DataType) else "depends on arguments"
        return f"{self.name}({params}) -> {returns}"

    # -- invocation ------------------------------------------------------------------

    def __call__(self, *args: Any) -> Any:
        if self.lazy:
            return self.call_lazy([_constant(value) for value in args])
        return self.call(args)

    def call(self, args: Sequence[Any]) -> Any:
        """Invoke with evaluated argument values."""
        if self.propagate_nulls:
            for value in args:
                if value is None:
                    return None
        try:
            return self.impl(*args)
        except ExpressionError:
            raise
        except (TypeError, ValueError, ArithmeticError, LookupError) as exc:
            raise ExpressionError(f"{self.name}(): {exc}", details={"function": self.name}) from None

    def call_lazy(self, thunks: Sequence[Callable[[], Any]]) -> Any:
        """Invoke a lazy function with argument thunks."""
        try:
            return self.impl(*thunks)
        except ExpressionError:
            raise
        except (TypeError, ValueError, ArithmeticError, LookupError) as exc:
            raise ExpressionError(f"{self.name}(): {exc}", details={"function": self.name}) from None

    def __repr__(self) -> str:
        return f"<function {self.signature()}>"


def _constant(value: Any) -> Callable[[], Any]:
    return lambda: value


def scalar(
    name: str,
    *params: str,
    returns: ReturnRule,
    category: str,
    aliases: tuple[str, ...] = (),
    deterministic: bool = True,
    propagate_nulls: bool = True,
    lazy: bool = False,
    validator: Callable[[list[Any]], str | None] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator registering ``impl`` as a scalar function in ``FUNCTIONS``.

    ``params`` are specs parsed by :meth:`Param.parse`.  The decorated Python
    function is returned unchanged so modules can reuse it directly.
    """

    def decorator(impl: Callable[..., Any]) -> Callable[..., Any]:
        doc = inspect.getdoc(impl) or ""
        function = ScalarFunction(
            name=name,
            impl=impl,
            params=tuple(Param.parse(spec) for spec in params),
            returns=returns,
            category=category,
            deterministic=deterministic,
            propagate_nulls=propagate_nulls,
            lazy=lazy,
            description=doc.split("\n", 1)[0],
            validator=validator,
        )
        FUNCTIONS.add(name, function, aliases=aliases)
        return impl

    return decorator


_ADAPTED: dict[int, tuple[Any, ScalarFunction]] = {}


def from_callable(name: str, obj: Callable[..., Any]) -> ScalarFunction:
    """Wrap a plain callable registered by a plugin.

    Arity comes from :func:`inspect.signature` when available.  Such
    functions are treated as non-deterministic, return ``any`` and receive
    nulls unchanged.
    """
    cached = _ADAPTED.get(id(obj))
    if cached is not None and cached[0] is obj:
        return cached[1]
    params: list[Param] = []
    try:
        signature = inspect.signature(obj)
    except (TypeError, ValueError):
        params = [Param("args", variadic=True)]
    else:
        for parameter in signature.parameters.values():
            if parameter.kind is parameter.VAR_POSITIONAL:
                params.append(Param(parameter.name, variadic=True))
            elif parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD):
                params.append(Param(parameter.name, optional=parameter.default is not parameter.empty))
    function = ScalarFunction(
        name=name,
        impl=obj,
        params=tuple(params),
        returns=DataType.ANY,
        category="plugin",
        deterministic=False,
        propagate_nulls=False,
        description=(inspect.getdoc(obj) or "").split("\n", 1)[0],
    )
    _ADAPTED[id(obj)] = (obj, function)
    return function


def resolve(name: str) -> ScalarFunction | None:
    """Look up a function by name or alias; ``None`` if it is not registered."""
    entry = FUNCTIONS.find(name)
    if entry is None:
        return None
    if isinstance(entry, ScalarFunction):
        return entry
    if callable(entry):
        return from_callable(FUNCTIONS.canonical_name(name), entry)
    raise ExpressionError(f"function registry entry {name!r} is not callable")


# -- return type rules ----------------------------------------------------------------


def same_as_first(arg_types: Sequence[DataType]) -> DataType:
    """Result has the type of the first argument (``abs``, ``round`` ...)."""
    if not arg_types:
        return DataType.ANY
    first = arg_types[0]
    return DataType.INT if first is DataType.BOOL else first


_NUMERIC_TYPES = frozenset({DataType.BOOL, DataType.INT, DataType.DECIMAL, DataType.FLOAT})


def unify(a: DataType, b: DataType) -> DataType:
    """Type of a value that may come from either type.

    Unlike :func:`~pipewright.core.types.common_supertype` (which widens
    mismatched scalars to ``string`` for storage), unrelated types give
    ``any`` so that later checks do not report errors that depend on which
    branch was taken.
    """
    if a is b or b is DataType.NULL:
        return a
    if a is DataType.NULL:
        return b
    if a in _NUMERIC_TYPES and b in _NUMERIC_TYPES or {a, b} == {DataType.DATE, DataType.DATETIME}:
        return common_supertype(a, b)
    return DataType.ANY


def common_type(arg_types: Sequence[DataType]) -> DataType:
    """Type unifying all arguments (``coalesce``, ``greatest`` ...)."""
    result = DataType.NULL
    for dtype in arg_types:
        result = unify(result, dtype)
    return result


def common_from(start: int) -> Callable[[Sequence[DataType]], DataType]:
    """Common supertype of the arguments from position ``start`` onwards."""

    def rule(arg_types: Sequence[DataType]) -> DataType:
        return common_type(arg_types[start:])

    return rule


def numeric_result(arg_types: Sequence[DataType]) -> DataType:
    """INT stays INT, DECIMAL stays DECIMAL, anything else becomes FLOAT."""
    first = arg_types[0] if arg_types else DataType.ANY
    if first in (DataType.INT, DataType.BOOL):
        return DataType.INT
    if first in (DataType.DECIMAL, DataType.ANY):
        return first
    return DataType.FLOAT


def constant_string(args: list[Any], index: int) -> str | None:
    """The constant string at ``index`` for validators, or ``None`` if unknown/absent."""
    if index < len(args) and isinstance(args[index], str):
        return args[index]
    return None
