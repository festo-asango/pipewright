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
