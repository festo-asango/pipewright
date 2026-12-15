"""Parsing and evaluation of individual cron fields.

A cron expression is made of whitespace separated fields (seconds, minutes,
hours, day of month, month, day of week).  Each field is a comma separated
list of *items*:

* ``*`` or ``?`` - any value (``?`` only in the two day fields)
* ``5``, ``mon``, ``jan`` - a single value or name
* ``1-5``, ``mon-fri``, ``22-2`` - inclusive ranges, wrapping when start > end
* ``*/15``, ``10-40/10``, ``5/20`` - stepped ranges
* day of month only: ``L`` (last day), ``L-3`` (three days before the last
  day), ``15W`` (weekday nearest the 15th), ``LW`` (last weekday)
* day of week only: ``5L`` / ``friL`` (last Friday), ``fri#2`` (second
  Friday), ``L`` alone (Saturday, the last day of the week)

Day of week values use cron numbering: 0 and 7 are Sunday, 1 is Monday.
"""

from __future__ import annotations

import bisect
import calendar
import dataclasses
import datetime as _dt
import re
from typing import Iterable, Mapping

from ..core.errors import SchedulerError, suggest

MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
DAY_NAMES = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")


def _aliases(names: Iterable[str], first: int) -> dict[str, int]:
    table: dict[str, int] = {}
    for offset, name in enumerate(names):
        table[name] = first + offset
        table[name[:3]] = first + offset
    return table


MONTH_ALIASES: Mapping[str, int] = _aliases(MONTH_NAMES, 1)
DAY_ALIASES: Mapping[str, int] = _aliases(DAY_NAMES, 0)


@dataclasses.dataclass(frozen=True)
class FieldSpec:
    """Static description of one cron field position."""

    name: str
    minimum: int
    maximum: int
    aliases: Mapping[str, int] = dataclasses.field(default_factory=dict)
    special: frozenset[str] = frozenset()

    @property
    def span(self) -> int:
        return self.maximum - self.minimum + 1


SECOND = FieldSpec("second", 0, 59)
MINUTE = FieldSpec("minute", 0, 59)
HOUR = FieldSpec("hour", 0, 23)
DAY_OF_MONTH = FieldSpec("day of month", 1, 31, special=frozenset({"?", "L", "W"}))
MONTH = FieldSpec("month", 1, 12, aliases=MONTH_ALIASES)
DAY_OF_WEEK = FieldSpec("day of week", 0, 7, aliases=DAY_ALIASES, special=frozenset({"?", "L", "#"}))


@dataclasses.dataclass(frozen=True)
class FieldItem:
    """One element of a field's comma separated list.

    ``kind`` is one of ``any``, ``range`` (which also covers single values and
    steps), ``last_day``, ``nearest_weekday``, ``last_weekday``, ``nth`` and
    ``last_dow``.  ``start``/``end``/``step`` carry the numbers; for ``nth``
    ``start`` is the weekday and ``end`` the occurrence (1-5); for
    ``last_day`` ``start`` is the offset before the last day.
    """

    kind: str
    start: int | None = None
    end: int | None = None
    step: int = 1
    text: str = ""

    @property
    def is_single(self) -> bool:
        return self.kind == "range" and self.start == self.end and self.step == 1


class CronField:
    """A parsed cron field: plain values plus special day items."""

    def __init__(self, spec: FieldSpec, text: str, items: tuple[FieldItem, ...], values: frozenset[int]) -> None:
        self.spec = spec
        self.text = text
        self.items = items
        self.values = values
        self.sorted_values: tuple[int, ...] = tuple(sorted(values))
        self.specials: tuple[FieldItem, ...] = tuple(i for i in items if i.kind not in ("any", "range"))

    @property
    def is_wildcard(self) -> bool:
        """True when the field places no restriction (``*`` or ``?``)."""
        return any(item.kind == "any" and item.step == 1 for item in self.items)

    def __contains__(self, value: object) -> bool:
        return value in self.values

    def __repr__(self) -> str:
        return f"CronField({self.spec.name}={self.text!r})"

    def next_value(self, value: int) -> int | None:
        """Smallest plain value ``>= value`` or ``None``."""
        index = bisect.bisect_left(self.sorted_values, value)
        return self.sorted_values[index] if index < len(self.sorted_values) else None

    def previous_value(self, value: int) -> int | None:
        """Largest plain value ``<= value`` or ``None``."""
        index = bisect.bisect_right(self.sorted_values, value)
        return self.sorted_values[index - 1] if index else None


def parse_field(text: str, spec: FieldSpec) -> CronField:
    """Parse ``text`` according to ``spec`` and return a :class:`CronField`."""
    raw = text.strip()
    if not raw:
        raise _error(spec, text, "is empty")
    items: list[FieldItem] = []
    values: set[int] = set()
    for part in raw.split(","):
        if not part:
            raise _error(spec, text, "contains an empty list element")
        item = _parse_item(part, spec, text)
        items.append(item)
        if item.kind == "any" or item.kind == "range":
            values.update(_expand(item, spec))
    if spec is DAY_OF_WEEK:
        values = {v % 7 for v in values}
    return CronField(spec, raw, tuple(items), frozenset(values))


_NUMBER = r"(?:\d+|[a-z]+)"
_RANGE_RE = re.compile(rf"(?P<start>{_NUMBER})(?:-(?P<end>{_NUMBER}))?(?:/(?P<step>\d+))?")
_ANY_RE = re.compile(r"[*?](?:/(?P<step>\d+))?")
