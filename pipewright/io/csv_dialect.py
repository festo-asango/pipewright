"""CSV dialect options and sniffing.

:class:`DialectOptions` collects the knobs of the :mod:`csv` module in a
validated, serialisable form.  :func:`sniff_dialect` guesses the delimiter
and quoting of a sample using :class:`csv.Sniffer`, falling back to a
consistency heuristic (the candidate delimiter that splits most lines into
the same number of fields) when the sniffer gives up.
"""

from __future__ import annotations

import csv
import dataclasses
from typing import Any, Sequence

from ..core.errors import ConfigError

#: Readable names accepted for common delimiters.
DELIMITER_ALIASES: dict[str, str] = {
    "comma": ",",
    "tab": "\t",
    "\\t": "\t",
    "pipe": "|",
    "semicolon": ";",
    "colon": ":",
    "space": " ",
}

#: Delimiters considered when sniffing, in order of preference on ties.
SNIFF_DELIMITERS = (",", "\t", ";", "|", ":")

_QUOTING: dict[str, int] = {
    "minimal": csv.QUOTE_MINIMAL,
    "all": csv.QUOTE_ALL,
    "nonnumeric": csv.QUOTE_NONNUMERIC,
    "none": csv.QUOTE_NONE,
}
# QUOTE_STRINGS and QUOTE_NOTNULL exist from Python 3.12 on.
for _name in ("strings", "notnull"):
    _value = getattr(csv, f"QUOTE_{_name.upper()}", None)
    if _value is not None:
        _QUOTING[_name] = _value


def parse_delimiter(value: str) -> str:
    """Resolve a delimiter option, accepting names such as ``tab`` or ``pipe``."""
    if not isinstance(value, str) or not value:
        raise ConfigError(f"delimiter must be a one-character string, got {value!r}")
    resolved = DELIMITER_ALIASES.get(value.lower(), value)
    if len(resolved) != 1:
        raise ConfigError(f"delimiter must be a single character, got {value!r}")
    if resolved in ("\r", "\n"):
        raise ConfigError("delimiter cannot be a line break")
    return resolved


def parse_quoting(value: str | int) -> int:
    """Resolve a quoting style name (``minimal``, ``all``, ``nonnumeric``, ``none`` ...)."""
    if isinstance(value, int) and not isinstance(value, bool):
        if value not in _QUOTING.values():
            raise ConfigError(f"invalid quoting constant {value!r}")
        return value
    key = str(value).strip().lower().replace("quote_", "")
    try:
        return _QUOTING[key]
    except KeyError:
        allowed = ", ".join(sorted(_QUOTING))
        raise ConfigError(f"unknown quoting style {value!r}; expected one of {allowed}") from None


def quoting_name(value: int) -> str:
    """Inverse of :func:`parse_quoting`."""
    for name, constant in _QUOTING.items():
        if constant == value:
            return name
    return str(value)
