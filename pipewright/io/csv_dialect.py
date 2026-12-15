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


def _consistency_score(lines: Sequence[str], delimiter: str, quotechar: str) -> tuple[int, int]:
    """(number of lines agreeing on the modal field count, that field count)."""
    counts: dict[int, int] = {}
    reader = csv.reader(lines, delimiter=delimiter, quotechar=quotechar)
    try:
        for row in reader:
            if row:
                counts[len(row)] = counts.get(len(row), 0) + 1
    except csv.Error:
        return 0, 0
    if not counts:
        return 0, 0
    width, agreeing = max(counts.items(), key=lambda item: (item[1], item[0]))
    return (agreeing if width > 1 else 0), width


def guess_delimiter(sample: str, candidates: Sequence[str] = SNIFF_DELIMITERS, quotechar: str = '"') -> str | None:
    """Pick the delimiter producing the most consistent multi-field rows."""
    lines = [line for line in sample.splitlines()[:50] if line.strip()]
    if not lines:
        return None
    best: tuple[int, int] = (0, 0)
    choice: str | None = None
    for delimiter in candidates:
        score = _consistency_score(lines, delimiter, quotechar)
        if score > best:
            best, choice = score, delimiter
    return choice


def sniff_dialect(sample: str, base: DialectOptions | None = None, *, candidates: Sequence[str] = SNIFF_DELIMITERS) -> DialectOptions:
    """Guess delimiter, quote character and spacing for ``sample``.

    ``base`` supplies the options that are not sniffed (line terminator,
    escape character, strictness).  Single-column data falls back to the base
    delimiter.
    """
    base = base or DialectOptions()
    if not sample.strip():
        return base
    sniffer = csv.Sniffer()
    try:
        sniffed = sniffer.sniff(sample, delimiters="".join(candidates))
    except csv.Error:
        sniffed = None
    if sniffed is not None and sniffed.delimiter in candidates:
        heuristic = guess_delimiter(sample, candidates, sniffed.quotechar or '"')
        delimiter = sniffed.delimiter
        # The sniffer occasionally prefers a delimiter that appears inside values;
        # trust the consistency heuristic when it disagrees strongly.
        if heuristic and heuristic != delimiter:
            lines = [line for line in sample.splitlines()[:50] if line.strip()]
            if _consistency_score(lines, heuristic, '"') > _consistency_score(lines, delimiter, '"'):
                delimiter = heuristic
        return dataclasses.replace(
            base,
            delimiter=delimiter,
            quotechar=sniffed.quotechar or base.quotechar,
            skipinitialspace=bool(sniffed.skipinitialspace),
            doublequote=bool(sniffed.doublequote) if sniffed.quotechar else base.doublequote,
        )
    guessed = guess_delimiter(sample, candidates)
    return base.with_delimiter(guessed) if guessed else base


def sniff_header(sample: str, dialect: DialectOptions) -> bool:
    """Guess whether the first row of ``sample`` is a header.

    Uses :meth:`csv.Sniffer.has_header` and, when that fails, checks whether
    the first row is entirely non-numeric while later rows contain numbers.
    """
    if not sample.strip():
        return False
    try:
        return csv.Sniffer().has_header(sample)
    except csv.Error:
        pass
    rows = list(csv.reader(sample.splitlines()[:20], **dialect.reader_kwargs()))
    if len(rows) < 2:
        return True

    def numeric(cell: str) -> bool:
        try:
            float(cell.replace(",", ""))
        except ValueError:
            return False
        return True

    if any(numeric(cell) for cell in rows[0] if cell.strip()):
        return False
    body_numeric = any(numeric(cell) for row in rows[1:] for cell in row if cell.strip())
    return body_numeric or len(set(rows[0])) == len(rows[0])
