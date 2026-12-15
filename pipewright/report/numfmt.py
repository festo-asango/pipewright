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


def round_decimal(value: decimal.Decimal, decimals: int) -> decimal.Decimal:
    """Round half up to ``decimals`` places (negative values round to tens, hundreds...)."""
    exponent = decimal.Decimal(1).scaleb(-decimals)
    with decimal.localcontext() as ctx:
        ctx.prec = max(28, len(value.as_tuple().digits) + abs(decimals) + 2)
        return value.quantize(exponent, rounding=decimal.ROUND_HALF_UP)


def format_number(
    value: Number,
    decimals: int | None = None,
    *,
    style: NumberStyle | str | None = None,
    grouping: bool = True,
    sign: bool = False,
    trim: bool = False,
    min_decimals: int = 0,
) -> str:
    """Format a number with thousands separators and fixed decimals.

    ``decimals=None`` keeps integers whole and shows floats with up to six
    decimals (trailing zeros removed).  ``sign=True`` prefixes positive
    values with ``+``; ``trim=True`` drops trailing fractional zeros but
    keeps at least ``min_decimals`` digits.
    """
    resolved = get_style(style)
    special = _special(value, resolved)
    if special is not None:
        return special
    if decimals is not None and decimals < 0:
        raise ConfigError("decimals must not be negative", details={"decimals": decimals})
    exact = to_decimal(value)
    places = _default_decimals(exact, value) if decimals is None else decimals
    if decimals is None and isinstance(value, float):
        trim = True
    return _assemble(
        round_decimal(exact, places),
        places,
        resolved,
        grouping=grouping,
        sign=sign,
        trim=trim,
        min_decimals=min_decimals,
    )


def format_integer(value: Number, *, style: NumberStyle | str | None = None, grouping: bool = True) -> str:
    """Round to the nearest whole number and format it."""
    return format_number(value, 0, style=style, grouping=grouping)


def format_compact(
    value: Number,
    decimals: int = 1,
    *,
    units: Sequence[str] = SHORT_UNITS,
    base: int = 1000,
    style: NumberStyle | str | None = None,
    trim: bool = True,
    sign: bool = False,
) -> str:
    """Abbreviate large magnitudes: ``1234 -> "1.2k"``, ``5_600_000 -> "5.6M"``.

    Values below ``base`` are shown without a suffix and rounded to
    ``decimals`` places.  Rounding that reaches the next unit is promoted,
    so ``999_960`` becomes ``"1M"`` rather than ``"1000k"``.
    """
    resolved = get_style(style)
    special = _special(value, resolved)
    if special is not None:
        return special
    if base < 2:
        raise ConfigError("compact base must be at least 2", details={"base": base})
    exact = to_decimal(value)
    magnitude = abs(exact)
    index = 0
    while index < len(units) - 1 and magnitude >= base ** (index + 1):
        index += 1
    scaled = exact / (decimal.Decimal(base) ** index)
    rounded = round_decimal(scaled, decimals)
    if abs(rounded) >= base and index < len(units) - 1:
        index += 1
        rounded = round_decimal(exact / (decimal.Decimal(base) ** index), decimals)
    if index == 0 and isinstance(value, int):
        return format_number(value, 0, style=resolved, sign=sign)
    body = _assemble(rounded, decimals, resolved, grouping=True, sign=sign, trim=trim, min_decimals=0)
    return body + units[index]


def format_percent(
    value: Number,
    decimals: int = 1,
    *,
    scale: bool = True,
    style: NumberStyle | str | None = None,
    sign: bool = False,
    trim: bool = False,
    floor_small: bool = True,
) -> str:
    """Format a fraction as a percentage: ``0.1234 -> "12.3%"``.

    With ``scale=False`` the value is already a percentage.  When
    ``floor_small`` is set, non-zero values that would round to zero are
    shown as ``"<0.1%"`` so that rare events do not disappear.
    """
    resolved = get_style(style)
    special = _special(value, resolved)
    if special is not None:
        return special + "%"
    exact = to_decimal(value) * (100 if scale else 1)
    rounded = round_decimal(exact, decimals)
    if floor_small and exact != 0 and rounded == 0:
        smallest = _assemble(decimal.Decimal(1).scaleb(-decimals), decimals, resolved, grouping=False, sign=False, trim=False, min_decimals=0)
        return ("<" if exact > 0 else ">" + resolved.minus) + smallest + "%"
    return _assemble(rounded, decimals, resolved, grouping=True, sign=sign, trim=trim, min_decimals=0) + "%"


def format_currency(
    value: Number,
    currency: str = "USD",
    decimals: int | None = None,
    *,
    symbol: str | None = None,
    style: NumberStyle | str | None = None,
    negative: str = "minus",
    code: bool = False,
) -> str:
    """Format a monetary amount, e.g. ``format_currency(-1234.5) == "-$1,234.50"``.

    ``currency`` is an ISO code from :data:`CURRENCIES` (or any code when
    ``symbol`` is given).  ``negative="parens"`` uses accounting notation
    ``($1,234.50)``; ``code=True`` appends the ISO code instead of a symbol.
    """
    if negative not in ("minus", "parens"):
        raise ConfigError("negative must be 'minus' or 'parens'", details={"negative": negative})
    upper = currency.upper()
    default_symbol, default_decimals, suffix = CURRENCIES.get(upper, (None, 2, False))
    if code:
        symbol, suffix = " " + upper, True
    elif symbol is None:
        if default_symbol is None:
            raise ConfigError(f"unknown currency {currency!r}; pass symbol=", details={"available": sorted(CURRENCIES)})
        symbol = default_symbol
    places = default_decimals if decimals is None else decimals
    resolved = get_style(style)
    special = _special(value, resolved)
    if special is not None:
        return special
    exact = to_decimal(value)
    rounded = round_decimal(exact, places)
    body = _assemble(abs(rounded), places, resolved, grouping=True, sign=False, trim=False, min_decimals=0)
    amount = body + symbol if suffix else symbol + body
    if rounded < 0:
        return f"({amount})" if negative == "parens" else resolved.minus + amount
    return amount


def format_bytes(value: Number, decimals: int = 1, *, binary: bool = True, style: NumberStyle | str | None = None) -> str:
    """Human readable size: ``1536 -> "1.5 KiB"`` (or ``"1.5 kB"`` with ``binary=False``)."""
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB") if binary else ("B", "kB", "MB", "GB", "TB", "PB")
    base = 1024 if binary else 1000
    exact = to_decimal(value)
    index = 0
    magnitude = abs(exact)
    while index < len(units) - 1 and magnitude >= base ** (index + 1):
        index += 1
    if index == 0:
        return f"{format_number(exact, 0, style=style)} B"
    scaled = round_decimal(exact / (decimal.Decimal(base) ** index), decimals)
    if abs(scaled) >= base and index < len(units) - 1:
        index += 1
        scaled = round_decimal(exact / (decimal.Decimal(base) ** index), decimals)
    return f"{_assemble(scaled, decimals, get_style(style), grouping=True, sign=False, trim=True, min_decimals=0)} {units[index]}"


def format_delta(
    value: Number,
    decimals: int | None = None,
    *,
    percent: bool = False,
    style: NumberStyle | str | None = None,
) -> str:
    """Signed change, e.g. ``+12``, ``-3.5`` or ``+4.2%`` (``percent=True`` scales fractions)."""
    if percent:
        return format_percent(value, 1 if decimals is None else decimals, sign=True, style=style, floor_small=False)
    return format_number(value, decimals, sign=True, style=style)


def format_significant(value: Number, digits: int = 3, *, style: NumberStyle | str | None = None) -> str:
    """Round to ``digits`` significant figures, e.g. ``0.0012345 -> "0.00123"``."""
    if digits < 1:
        raise ConfigError("significant digits must be at least 1", details={"digits": digits})
    resolved = get_style(style)
    special = _special(value, resolved)
    if special is not None:
        return special
    exact = to_decimal(value)
    if exact == 0:
        return "0"
    exponent = exact.adjusted()
    places = max(0, digits - 1 - exponent)
    rounded = round_decimal(exact, digits - 1 - exponent)
    return _assemble(rounded, places, resolved, grouping=True, sign=False, trim=True, min_decimals=0)


def decimals_for_step(step: float, extra: int = 0) -> int:
    """Number of decimals needed to tell values ``step`` apart (used for axis ticks)."""
    if step <= 0 or not math.isfinite(step):
        return 0
    exact = to_decimal(float(step)).normalize()
    exponent = exact.as_tuple().exponent
    places = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    return min(places + extra, 12)
