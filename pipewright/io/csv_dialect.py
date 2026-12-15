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


@dataclasses.dataclass(frozen=True)
class DialectOptions:
    """Validated keyword arguments for :func:`csv.reader` and :func:`csv.writer`."""

    delimiter: str = ","
    quotechar: str | None = '"'
    escapechar: str | None = None
    doublequote: bool = True
    skipinitialspace: bool = False
    quoting: int = csv.QUOTE_MINIMAL
    lineterminator: str = "\n"
    strict: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "delimiter", parse_delimiter(self.delimiter))
        if self.quotechar is not None and len(self.quotechar) != 1:
            raise ConfigError(f"quotechar must be a single character, got {self.quotechar!r}")
        if self.escapechar is not None and len(self.escapechar) != 1:
            raise ConfigError(f"escapechar must be a single character, got {self.escapechar!r}")
        if self.quotechar is not None and self.quotechar == self.delimiter:
            raise ConfigError("quotechar and delimiter must differ")
        if self.quotechar is None and self.quoting != csv.QUOTE_NONE:
            raise ConfigError("quotechar may only be omitted with quoting='none'")
        if self.quoting == csv.QUOTE_NONE and self.escapechar is None and not self.doublequote:
            # The writer needs an escape character when a value contains the delimiter.
            object.__setattr__(self, "escapechar", "\\")
        if self.lineterminator not in ("\n", "\r\n", "\r"):
            raise ConfigError(f"unsupported lineterminator {self.lineterminator!r}")

    @classmethod
    def create(
        cls,
        *,
        delimiter: str = ",",
        quotechar: str | None = '"',
        escapechar: str | None = None,
        doublequote: bool = True,
        skipinitialspace: bool = False,
        quoting: str | int = "minimal",
        lineterminator: str = "\n",
        strict: bool = False,
    ) -> "DialectOptions":
        """Build options from user-facing values (quoting given by name)."""
        return cls(
            delimiter=delimiter,
            quotechar=quotechar,
            escapechar=escapechar,
            doublequote=doublequote,
            skipinitialspace=skipinitialspace,
            quoting=parse_quoting(quoting),
            lineterminator=lineterminator,
            strict=strict,
        )

    def reader_kwargs(self) -> dict[str, Any]:
        """Arguments for :func:`csv.reader`."""
        kwargs = dataclasses.asdict(self)
        kwargs.pop("lineterminator")
        if self.quoting == csv.QUOTE_NONNUMERIC:
            # Reading with QUOTE_NONNUMERIC would turn unquoted fields into floats;
            # typing is handled by schema inference instead.
            kwargs["quoting"] = csv.QUOTE_MINIMAL
        return kwargs

    def writer_kwargs(self) -> dict[str, Any]:
        """Arguments for :func:`csv.writer`."""
        kwargs = dataclasses.asdict(self)
        kwargs.pop("strict")
        return kwargs

    def with_delimiter(self, delimiter: str) -> "DialectOptions":
        return dataclasses.replace(self, delimiter=delimiter)

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        data["quoting"] = quoting_name(self.quoting)
        return data
