"""Rules about the textual shape and the type of column values."""

from __future__ import annotations

import decimal
import re
from typing import Any, Sequence

from ..core.errors import ConfigError, TypeCoercionError
from ..core.table import Row, Table
from ..core.types import DataType, coerce, is_null, type_of
from .rule import CheckResult, RowRule, register_rule
from .values import check_number_option, resolve_columns

_FLAG_NAMES = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL, "x": re.VERBOSE, "a": re.ASCII}


@register_rule("regex", aliases=("pattern", "matches"))
class RegexRule(RowRule):
    """Values match a regular expression.

    ``full_match`` (default) anchors the pattern to the whole value; set it
    to false for "contains" semantics.  ``invert`` turns the rule into "must
    not match", useful for rejecting placeholder or test data.  Non-string
    values are converted with ``str()`` unless ``strings_only`` is set, in
    which case they fail.  ``flags`` takes letters such as ``"i"`` (ignore
    case), ``"m"``, ``"s"`` and ``"x"``.
    """

    name = "regex"

    def __init__(
        self,
        column: str,
        *,
        pattern: str,
        full_match: bool = True,
        invert: bool = False,
        flags: str = "",
        strings_only: bool = False,
        allow_null: bool = True,
        **common: Any,
    ) -> None:
        if not isinstance(pattern, str) or not pattern:
            raise ConfigError("regex: 'pattern' must be a non-empty string", details={"column": column})
        compiled_flags = 0
        for letter in flags:
            if letter.lower() not in _FLAG_NAMES:
                raise ConfigError(f"regex: unknown flag {letter!r}; use any of i, m, s, x, a", details={"flags": flags})
            compiled_flags |= _FLAG_NAMES[letter.lower()]
        try:
            self._regex = re.compile(pattern, compiled_flags)
        except re.error as exc:
            raise ConfigError(f"regex: invalid pattern {pattern!r}: {exc}", details={"pattern": pattern}) from exc
        self._columns = resolve_columns(column, None, rule=self.name)
        self.pattern = pattern
        self.full_match = bool(full_match)
        self.invert = bool(invert)
        self.flags = flags
        self.strings_only = bool(strings_only)
        self.allow_null = bool(allow_null)
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def row_passes(self, row: Row) -> bool:
        value = row[self._columns[0]]
        if is_null(value):
            return self.allow_null
        if not isinstance(value, str):
            if self.strings_only:
                return False
            value = str(value)
        matcher = self._regex.fullmatch if self.full_match else self._regex.search
        return (matcher(value) is not None) != self.invert

    def describe_failure(self, failing: int, checked: int) -> str:
        verb = "match" if self.invert else "do not match"
        return f"{failing} of {checked} values of {self._columns[0]} {verb} /{self.pattern}/"

    def describe_success(self, checked: int) -> str:
        verb = "avoid" if self.invert else "match"
        return f"all values of {self._columns[0]} {verb} /{self.pattern}/"


@register_rule("length", aliases=("string_length", "str_length"))
class LengthRule(RowRule):
    """The length of each value lies within bounds.

    Strings, bytes and lists are measured with ``len``; other values are
    measured on their ``str()`` form.  ``equals`` requires an exact length.
    ``strip`` ignores surrounding whitespace in strings.
    """

    name = "length"

    def __init__(
        self,
        column: str,
        *,
        min: int | None = None,
        max: int | None = None,
        equals: int | None = None,
        strip: bool = False,
        allow_null: bool = True,
        **common: Any,
    ) -> None:
        for option, value in (("min", min), ("max", max), ("equals", equals)):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ConfigError(f"length: {option!r} must be a non-negative integer, got {value!r}", details={option: value})
        if min is None and max is None and equals is None:
            raise ConfigError("length requires 'min', 'max' or 'equals'", details={"column": column})
        if equals is not None and (min is not None or max is not None):
            raise ConfigError("length: 'equals' cannot be combined with 'min' or 'max'")
        if min is not None and max is not None and min > max:
            raise ConfigError(f"length: min {min} is greater than max {max}")
        self._columns = resolve_columns(column, None, rule=self.name)
        self.min = min
        self.max = max
        self.equals = equals
        self.strip = bool(strip)
        self.allow_null = bool(allow_null)
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def measure(self, value: Any) -> int:
        if isinstance(value, str):
            return len(value.strip() if self.strip else value)
        if isinstance(value, (bytes, bytearray, list, tuple, dict, set)):
            return len(value)
        return len(str(value))

    def row_passes(self, row: Row) -> bool:
        value = row[self._columns[0]]
        if is_null(value):
            return self.allow_null
        size = self.measure(value)
        if self.equals is not None:
            return size == self.equals
        if self.min is not None and size < self.min:
            return False
        return self.max is None or size <= self.max

    def offending_value(self, row: Row) -> Any:
        value = row[self._columns[0]]
        return value if is_null(value) else (value, self.measure(value))

    def expected_text(self) -> str:
        if self.equals is not None:
            return f"exactly {self.equals}"
        if self.min is not None and self.max is not None:
            return f"between {self.min} and {self.max}"
        if self.min is not None:
            return f"at least {self.min}"
        return f"at most {self.max}"

    def describe_failure(self, failing: int, checked: int) -> str:
        return f"{failing} of {checked} values of {self._columns[0]} have a length not {self.expected_text()}"

    def describe_success(self, checked: int) -> str:
        return f"all lengths of {self._columns[0]} are {self.expected_text()}"

    def examples_in_message(self) -> bool:
        return True

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        result = super().evaluate(table, indices)
        result.expected = self.expected_text()
        return result


@register_rule("type", aliases=("type_check", "dtype", "coercible"))
class TypeRule(RowRule):
    """Values are of, or convertible to, a :class:`DataType`.

    By default a value passes if :func:`pipewright.core.types.coerce` can
    convert it (so ``"42"`` is a valid ``int``).  ``strict`` uses strict
    coercion, rejecting lossy conversions such as ``"1.5"`` to ``int``.
    ``exact`` requires values to already be of the target type, which is the
    right check after parsing with an explicit schema.
    """

    name = "type"

    def __init__(
        self,
        column: str,
        *,
        dtype: DataType | str,
        strict: bool = False,
        exact: bool = False,
        **common: Any,
    ) -> None:
        try:
            self._dtype = DataType.parse(dtype)
        except TypeCoercionError:
            raise ConfigError(f"type: unknown data type {dtype!r}", details={"dtype": dtype}) from None
        self._columns = resolve_columns(column, None, rule=self.name)
        self.dtype = self._dtype.value
        self.strict = bool(strict)
        self.exact = bool(exact)
        self._last_error: str | None = None
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    def conforms(self, value: Any) -> bool:
        """Whether a single non-null value satisfies the type requirement."""
        target = self._dtype
        if target is DataType.ANY:
            return True
        if self.exact:
            actual = type_of(value)
            if actual is target:
                return True
            # ints are acceptable where floats or decimals are expected.
            return actual is DataType.INT and target in (DataType.FLOAT, DataType.DECIMAL)
        try:
            coerce(value, target, strict=self.strict)
        except TypeCoercionError as exc:
            self._last_error = exc.message
            return False
        return True

    def row_passes(self, row: Row) -> bool:
        value = row[self._columns[0]]
        return is_null(value) or self.conforms(value)

    def describe_failure(self, failing: int, checked: int) -> str:
        how = "of type" if self.exact else "convertible to"
        return f"{failing} of {checked} values of {self._columns[0]} are not {how} {self.dtype}"

    def describe_success(self, checked: int) -> str:
        return f"all values of {self._columns[0]} are valid {self.dtype}"

    def evaluate(self, table: Table, indices: Sequence[int]) -> CheckResult:
        self._last_error = None
        result = super().evaluate(table, indices)
        result.expected = self.dtype
        if result.failed and self._last_error:
            result.details["first_error"] = self._last_error
        return result


@register_rule("numeric_precision", aliases=("decimal_places",))
class PrecisionRule(RowRule):
    """Numbers have at most ``max_decimals`` digits after the decimal point.

    Typical for currency amounts.  Floats are judged on their shortest
    ``repr``, so ``0.1`` has one decimal; numeric strings on their text.
    Other values and infinities fail.
    """

    name = "numeric_precision"

    def __init__(self, column: str, *, max_decimals: int, **common: Any) -> None:
        if check_number_option(max_decimals, "max_decimals", self.name) is None or int(max_decimals) < 0:
            raise ConfigError("numeric_precision: 'max_decimals' must be a non-negative integer")
        self._columns = resolve_columns(column, None, rule=self.name)
        self.max_decimals = int(max_decimals)
        super().__init__(**common)

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    @staticmethod
    def decimals(value: Any) -> int | None:
        """Digits after the decimal point, or ``None`` for non-numbers and infinities."""
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return 0
        if isinstance(value, decimal.Decimal):
            number = value
        elif isinstance(value, (float, str)):
            try:
                number = decimal.Decimal(repr(value) if isinstance(value, float) else value.strip())
            except decimal.InvalidOperation:
                return None
        else:
            return None
        exponent = number.normalize().as_tuple().exponent
        if not isinstance(exponent, int):
            return None
        return max(0, -exponent)

    def row_passes(self, row: Row) -> bool:
        value = row[self._columns[0]]
        if is_null(value):
            return True
        places = self.decimals(value)
        return places is not None and places <= self.max_decimals

    def describe_failure(self, failing: int, checked: int) -> str:
        return f"{failing} of {checked} values of {self._columns[0]} have more than {self.max_decimals} decimals"

    def describe_success(self, checked: int) -> str:
        return f"all values of {self._columns[0]} have at most {self.max_decimals} decimals"
