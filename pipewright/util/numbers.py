"""Formatting and parsing of numbers the way people write them.

Byte sizes (``"1.5 GiB"``, ``"10MB"``), SI and "k/M/B" suffixes, percentages,
ordinals and durations.  :func:`round_half_up` / :func:`round_half_even`
round exactly via :class:`~decimal.Decimal`, so ``round_half_up(2.675, 2)``
is ``2.68`` even though the float ``2.675`` is slightly below that value.
"""

from __future__ import annotations

import decimal
import math
import re
from typing import Union

from ..core.errors import ConfigError
from .errors import ParseError

__all__ = [
    "compact_number", "format_duration", "format_number", "format_percent", "humanize_bytes", "ordinal", "ordinal_suffix",
    "parse_human_number", "parse_size", "round_half_even", "round_half_up", "safe_round", "si_format",
]

Number = Union[int, float, decimal.Decimal]

_BINARY_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB", "ZiB", "YiB")
_DECIMAL_UNITS = ("B", "kB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB")
_SIZE_PREFIXES = "kmgtpezy"

_SI_LARGE = ("", "k", "M", "G", "T", "P", "E", "Z", "Y")
_SI_SMALL = ("", "m", "µ", "n", "p", "f", "a", "z", "y")

_COMPACT_SUFFIXES = ("", "k", "M", "B", "T")
_HUMAN_MULTIPLIERS = {"": 1, "k": 10**3, "thousand": 10**3, "m": 10**6, "mm": 10**6, "mn": 10**6, "million": 10**6, "b": 10**9,
                      "bn": 10**9, "g": 10**9, "billion": 10**9, "t": 10**12, "tn": 10**12, "trillion": 10**12}

_SIZE_RE = re.compile(
    r"^\s*(?P<num>[+-]?(?:\d[\d_,]*(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*"
    r"(?P<unit>(?:[kmgtpezy](?:i)?)?(?:b|bytes?|o)?)\s*$",
    re.IGNORECASE,
)
_HUMAN_NUMBER_RE = re.compile(
    r"^\s*(?P<sign>[+-])?\s*(?P<cur>[$€£¥])?\s*(?P<num>(?:\d[\d_,' ]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*"
    r"(?P<suffix>[A-Za-z]*)\s*$"
)


def _check_precision(precision: int) -> None:
    if precision < 0:
        raise ConfigError("precision must be non-negative", details={"precision": precision})


def humanize_bytes(size: Number, *, binary: bool = True, precision: int = 1, strip_zeros: bool = True) -> str:
    """Format a byte count: ``1536`` -> ``"1.5 KiB"`` (or ``"1.5 kB"`` with ``binary=False``).

    Values below one kilobyte are printed as whole bytes.  ``strip_zeros``
    drops a trailing ``.0`` so that ``2048`` renders as ``"2 KiB"``.
    """
    _check_precision(precision)
    base = 1024 if binary else 1000
    units = _BINARY_UNITS if binary else _DECIMAL_UNITS
    value = float(size)
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value < base:
        return f"{sign}{int(value)} B"
    exponent = min(int(math.log(value, base)), len(units) - 1)
    scaled = value / base**exponent
    if round(scaled, precision) >= base and exponent < len(units) - 1:
        exponent += 1
        scaled = value / base**exponent
    return f"{sign}{_fixed(scaled, precision, strip_zeros)} {units[exponent]}"


def parse_size(text: str | int, *, binary_ambiguous: bool = False) -> int:
    """Parse a size such as ``"10MB"``, ``"1.5 GiB"``, ``"512k"`` or ``"2048"`` into bytes.

    ``KiB``/``MiB``... are always powers of 1024 and ``kB``/``MB``...
    powers of 1000.  Bare prefixes like ``"512k"`` or ``"4G"`` follow the
    decimal convention unless ``binary_ambiguous`` is true, matching what
    tools such as ``dd`` and container runtimes do.  Fractional results are
    rounded to the nearest byte.
    """
    if isinstance(text, int):
        return text
    match = _SIZE_RE.match(text)
    if match is None:
        raise ParseError(f"cannot parse size {text!r}", text=text)
    number = decimal.Decimal(match.group("num").replace("_", "").replace(",", ""))
    unit = match.group("unit").lower()
    multiplier = 1
    if unit and unit[0] in _SIZE_PREFIXES:
        binary = unit[1:2] == "i" or (binary_ambiguous and len(unit) == 1)
        multiplier = (1024 if binary else 1000) ** (_SIZE_PREFIXES.index(unit[0]) + 1)
    return int((number * multiplier).to_integral_value(decimal.ROUND_HALF_UP))


def _fixed(value: float, precision: int, strip_zeros: bool) -> str:
    text = f"{value:.{precision}f}"
    return text.rstrip("0").rstrip(".") if strip_zeros and "." in text else text


def si_format(value: Number, unit: str = "", *, precision: int = 1, strip_zeros: bool = True) -> str:
    """Format with an SI prefix: ``si_format(0.0042, "s")`` -> ``"4.2 ms"``, ``si_format(12500, "Hz")`` -> ``"12.5 kHz"``."""
    _check_precision(precision)
    number = float(value)
    if number == 0 or not math.isfinite(number):
        body = "0" if number == 0 else str(number)
        return f"{body} {unit}".strip()
    exponent = math.floor(math.log10(abs(number)) / 3)
    exponent = max(-(len(_SI_SMALL) - 1), min(exponent, len(_SI_LARGE) - 1))
    scaled = number / 1000**exponent
    if abs(round(scaled, precision)) >= 1000 and exponent < len(_SI_LARGE) - 1:
        exponent += 1
        scaled = number / 1000**exponent
    prefix = _SI_LARGE[exponent] if exponent >= 0 else _SI_SMALL[-exponent]
    return f"{_fixed(scaled, precision, strip_zeros)} {prefix}{unit}".rstrip()


def compact_number(value: Number, *, precision: int = 1) -> str:
    """Short human form of large counts: ``1234`` -> ``"1.2k"``, ``2_500_000`` -> ``"2.5M"``."""
    _check_precision(precision)
    number = scaled = float(value)
    exponent = 0
    while abs(round(scaled, precision)) >= 1000 and exponent < len(_COMPACT_SUFFIXES) - 1:
        scaled /= 1000
        exponent += 1
    if exponent == 0 and number.is_integer():
        return str(int(number))
    return f"{_fixed(scaled, precision, True)}{_COMPACT_SUFFIXES[exponent]}"


def parse_human_number(text: str | Number) -> float | int:
    """Parse ``"1.2k"``, ``"3.4 million"``, ``"$1,250"``, ``"2.5bn"`` or ``"-7"``.

    Thousands separators (``,``, ``_``, ``'`` and spaces) and a leading
    currency symbol are ignored.  Suffixes are case-insensitive (``m`` is
    million, never milli).  Integral results are returned as ``int``.
    """
    if isinstance(text, (int, float)):
        return text
    if isinstance(text, decimal.Decimal):
        return float(text)
    match = _HUMAN_NUMBER_RE.match(text)
    if match is None:
        raise ParseError(f"cannot parse number {text!r}", text=text)
    suffix = match.group("suffix")
    multiplier = _HUMAN_MULTIPLIERS.get(suffix.lower())
    if multiplier is None:
        raise ParseError(f"unknown number suffix {suffix!r} in {text!r}", text=text)
    digits = re.sub(r"[,_' ]", "", match.group("num"))
    number = decimal.Decimal(digits) * multiplier
    if match.group("sign") == "-":
        number = -number
    if number == number.to_integral_value():
        return int(number)
    return float(number)


def format_number(value: Number, *, precision: int | None = None, thousands: str = ",", decimal_point: str = ".") -> str:
    """Group thousands and set the number of decimals: ``1234567.891`` -> ``"1,234,567.89"`` (precision 2)."""
    if precision is not None:
        _check_precision(precision)
        text = f"{value:,.{precision}f}"
    else:
        text = f"{value:,}"
    return text.replace(",", "\0").replace(".", decimal_point).replace("\0", thousands)


def format_percent(value: Number, *, precision: int = 1, ratio: bool = True, signed: bool = False, strip_zeros: bool = False) -> str:
    """Format a percentage: ``0.256`` -> ``"25.6%"``.

    With ``ratio=False`` the value is already in percent.  ``signed`` adds a
    ``+`` to positive values (useful for changes).
    """
    _check_precision(precision)
    number = float(value) * (100 if ratio else 1)
    sign = "+" if signed and number > 0 else ""
    return f"{sign}{_fixed(number, precision, strip_zeros)}%"


def _quantize(value: Number, ndigits: int, rounding: str) -> decimal.Decimal:
    number = value if isinstance(value, decimal.Decimal) else decimal.Decimal(repr(value) if isinstance(value, float) else value)
    exponent = decimal.Decimal(1).scaleb(-ndigits)
    return number.quantize(exponent, rounding=rounding)


def _restore_type(original: Number, rounded: decimal.Decimal) -> Number:
    if isinstance(original, decimal.Decimal):
        return rounded
    if isinstance(original, int):
        return int(rounded)
    return float(rounded)


def round_half_up(value: Number, ndigits: int = 0) -> Number:
    """Round with ties away from zero, using the shortest decimal repr of floats.

    ``round_half_up(0.5) == 1.0``, ``round_half_up(-2.5) == -3.0`` and
    ``round_half_up(2.675, 2) == 2.68``.  Negative ``ndigits`` round to tens,
    hundreds and so on.  The result has the input's type.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return value
    return _restore_type(value, _quantize(value, ndigits, decimal.ROUND_HALF_UP))


def round_half_even(value: Number, ndigits: int = 0) -> Number:
    """Banker's rounding (ties to even) on the decimal value: ``2.5 -> 2.0``, ``3.5 -> 4.0``."""
    if isinstance(value, float) and not math.isfinite(value):
        return value
    return _restore_type(value, _quantize(value, ndigits, decimal.ROUND_HALF_EVEN))


def safe_round(value: Number | None, ndigits: int = 0, *, mode: str = "half_even") -> Number | None:
    """Round ``value`` with the named ``mode`` (``"half_even"`` or ``"half_up"``); ``None`` passes through."""
    if value is None:
        return None
    if mode == "half_even":
        return round_half_even(value, ndigits)
    if mode == "half_up":
        return round_half_up(value, ndigits)
    raise ConfigError(f"unknown rounding mode {mode!r}; expected 'half_even' or 'half_up'", details={"mode": mode})


def ordinal_suffix(n: int) -> str:
    """English ordinal suffix: ``1 -> "st"``, ``12 -> "th"``, ``23 -> "rd"``."""
    n = abs(int(n))
    if 11 <= n % 100 <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def ordinal(n: int) -> str:
    """``ordinal(21)`` -> ``"21st"``."""
    return f"{n}{ordinal_suffix(n)}"


def format_duration(seconds: float | None, *, always_hours: bool = False) -> str:
    """Clock-style duration: ``75`` -> ``"01:15"``, ``3725`` -> ``"1:02:05"``, ``None`` -> ``"--:--"``.

    Durations of a day or more are prefixed with the number of days
    (``"2d 03:00:00"``).
    """
    if seconds is None or not math.isfinite(seconds):
        return "--:--"
    sign = "-" if seconds < 0 else ""
    total = int(round(abs(seconds)))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{sign}{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    if hours or always_hours:
        return f"{sign}{hours}:{minutes:02d}:{secs:02d}"
    return f"{sign}{minutes:02d}:{secs:02d}"
