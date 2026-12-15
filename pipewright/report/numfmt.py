"""Number formatting for reports.

Every formatter accepts ``int``, ``float`` and :class:`decimal.Decimal`
values.  Rounding is done in decimal arithmetic with *round half up* so that
``2.675`` displays as ``2.68`` the way a reader expects, rather than the
``2.67`` produced by binary floating point.  Punctuation (thousands and
decimal separators) comes from a :class:`NumberStyle`.
"""

from __future__ import annotations

import dataclasses
import decimal
import math
from typing import Any, Sequence

from ..core.errors import ConfigError, TypeCoercionError

Number = int | float | decimal.Decimal


@dataclasses.dataclass(frozen=True)
class NumberStyle:
    """Punctuation and special-value spelling shared by the number formatters."""

    thousands: str = ","
    decimal_point: str = "."
    group_size: int = 3
    minus: str = "-"
    nan: str = "NaN"
    infinity: str = "∞"

    def __post_init__(self) -> None:
        if self.group_size < 1:
            raise ConfigError("group_size must be at least 1", details={"group_size": self.group_size})
        if self.thousands and self.thousands == self.decimal_point:
            raise ConfigError("thousands and decimal separators must differ", details={"separator": self.thousands})


DEFAULT_STYLE = NumberStyle()

#: Common regional conventions, selectable by name in format specs.
STYLES: dict[str, NumberStyle] = {
    "en": DEFAULT_STYLE,
    "de": NumberStyle(thousands=".", decimal_point=","),
    "fr": NumberStyle(thousands=" ", decimal_point=","),
    "ch": NumberStyle(thousands="'", decimal_point="."),
    "plain": NumberStyle(thousands=""),
}

SHORT_UNITS: tuple[str, ...] = ("", "k", "M", "B", "T", "Q")
SI_UNITS: tuple[str, ...] = ("", "k", "M", "G", "T", "P", "E")

#: Currency code -> (symbol, default decimals, symbol placed after the amount)
CURRENCIES: dict[str, tuple[str, int, bool]] = {
    "USD": ("$", 2, False),
    "EUR": ("€", 2, True),
    "GBP": ("£", 2, False),
    "JPY": ("¥", 0, False),
    "CHF": ("CHF ", 2, False),
    "INR": ("₹", 2, False),
    "CNY": ("¥", 2, False),
}


def get_style(style: NumberStyle | str | None) -> NumberStyle:
    """Resolve a style object or a registered style name."""
    if style is None:
        return DEFAULT_STYLE
    if isinstance(style, NumberStyle):
        return style
    try:
        return STYLES[style.lower()]
    except KeyError:
        raise ConfigError(f"unknown number style {style!r}", details={"available": sorted(STYLES)}) from None
