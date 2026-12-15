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


def to_decimal(value: Any) -> decimal.Decimal:
    """Convert a numeric value to ``Decimal`` without binary float artefacts."""
    if isinstance(value, bool):
        raise TypeCoercionError(value, "number", "booleans are not formatted as numbers")
    if isinstance(value, decimal.Decimal):
        return value
    if isinstance(value, int):
        return decimal.Decimal(value)
    if isinstance(value, float):
        # repr() yields the shortest string that round-trips, e.g. 2.675.
        return decimal.Decimal(repr(value))
    raise TypeCoercionError(value, "number")


def _special(value: Any, style: NumberStyle) -> str | None:
    """Spelling for NaN and infinities, or ``None`` for finite values."""
    if isinstance(value, float):
        if math.isnan(value):
            return style.nan
        if math.isinf(value):
            return style.infinity if value > 0 else style.minus + style.infinity
    elif isinstance(value, decimal.Decimal) and not value.is_finite():
        if value.is_nan():
            return style.nan
        return style.infinity if value > 0 else style.minus + style.infinity
    return None


def _default_decimals(value: decimal.Decimal, original: Any) -> int:
    if isinstance(original, int):
        return 0
    if isinstance(original, decimal.Decimal):
        exponent = value.as_tuple().exponent
        return max(0, -exponent) if isinstance(exponent, int) else 0
    if value == value.to_integral_value() and abs(value) < 10**15:
        return 0
    # Up to six decimals for floats, trimmed later.
    return 6


def group_digits(digits: str, separator: str, size: int = 3) -> str:
    """Insert ``separator`` every ``size`` digits counting from the right."""
    if not separator or len(digits) <= size:
        return digits
    head = len(digits) % size or size
    parts = [digits[:head]]
    parts.extend(digits[i : i + size] for i in range(head, len(digits), size))
    return separator.join(parts)


def _assemble(
    quantized: decimal.Decimal,
    decimals: int,
    style: NumberStyle,
    *,
    grouping: bool,
    sign: bool,
    trim: bool,
    min_decimals: int,
) -> str:
    negative = quantized < 0 and quantized != 0
    text = format(abs(quantized), "f")
    integer, _, fraction = text.partition(".")
    fraction = fraction[:decimals].ljust(decimals, "0") if decimals else ""
    if trim and fraction:
        fraction = fraction.rstrip("0")
        if len(fraction) < min_decimals:
            fraction = fraction.ljust(min_decimals, "0")
    if grouping:
        integer = group_digits(integer, style.thousands, style.group_size)
    body = integer + (style.decimal_point + fraction if fraction else "")
    if negative:
        return style.minus + body
    if sign and quantized != 0:
        return "+" + body
    return body
