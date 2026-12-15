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
