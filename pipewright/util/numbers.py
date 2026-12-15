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
