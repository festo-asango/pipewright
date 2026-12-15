"""Time zone helpers shared by cron, interval and one-off schedules.

Schedules reason about *wall-clock* times (what a clock on the wall in the
schedule's time zone shows) but must hand out *instants* (aware datetimes).
Around daylight saving transitions the mapping between the two is not
one-to-one: a wall time may not exist (the clock jumps forward over a gap) or
may exist twice (the clock is set back and an hour repeats).  The helpers in
this module make those cases explicit so every schedule handles them the same
way.
"""

from __future__ import annotations

import datetime as _dt
import enum
import re
import zoneinfo
from typing import Callable, Iterator

from ..core.errors import SchedulerError

UTC = _dt.timezone.utc


class WallKind(str, enum.Enum):
    """Classification of a naive wall-clock time in a given zone."""

    NORMAL = "normal"
    GAP = "gap"
    OVERLAP = "overlap"


def get_timezone(value: str | _dt.tzinfo | None) -> _dt.tzinfo:
    """Resolve a time zone name or object; ``None`` means UTC.

    Accepts IANA names (``Europe/Berlin``), ``UTC``/``Z`` and fixed offsets
    such as ``+02:00``.
    """
    if value is None:
        return UTC
    if isinstance(value, _dt.tzinfo):
        return value
    if not isinstance(value, str) or not value.strip():
        raise SchedulerError(f"invalid time zone {value!r}", details={"timezone": value})
    name = value.strip()
    if name.upper() in ("UTC", "Z", "GMT"):
        return UTC
    offset = _OFFSET_RE.fullmatch(name)
    if offset:
        sign = -1 if offset.group("sign") == "-" else 1
        delta = _dt.timedelta(hours=int(offset.group("h")), minutes=int(offset.group("m") or 0))
        return _dt.timezone(sign * delta)
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        raise SchedulerError(f"unknown time zone {name!r}", details={"timezone": name}) from None


_OFFSET_RE = re.compile(r"(?P<sign>[+-])(?P<h>\d{1,2})(?::?(?P<m>\d{2}))?")


def zone_name(tz: _dt.tzinfo) -> str:
    """Return a serialisable name for ``tz`` (IANA key, ``UTC`` or an offset)."""
    key = getattr(tz, "key", None)
    if key:
        return str(key)
    if tz is UTC:
        return "UTC"
    offset = tz.utcoffset(None)
    if offset is None:
        return str(tz)
    total = int(offset.total_seconds())
    sign = "-" if total < 0 else "+"
    hours, minutes = divmod(abs(total) // 60, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"
