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


def to_utc(moment: _dt.datetime, tz: _dt.tzinfo = UTC) -> _dt.datetime:
    """Convert ``moment`` to an aware UTC datetime.

    Naive datetimes are interpreted as wall-clock time in ``tz`` (first
    occurrence when ambiguous).
    """
    if moment.tzinfo is None or moment.utcoffset() is None:
        moment = moment.replace(tzinfo=tz)
    return moment.astimezone(UTC)


def local_wall(instant: _dt.datetime, tz: _dt.tzinfo) -> tuple[_dt.datetime, int]:
    """Return the naive wall-clock time of ``instant`` in ``tz`` and its fold."""
    local = to_utc(instant).astimezone(tz)
    return local.replace(tzinfo=None), local.fold


def classify_wall(wall: _dt.datetime, tz: _dt.tzinfo) -> WallKind:
    """Tell whether a naive wall time is normal, skipped (gap) or repeated."""
    first = wall.replace(tzinfo=tz, fold=0)
    second = wall.replace(tzinfo=tz, fold=1)
    if first.utcoffset() == second.utcoffset():
        return WallKind.NORMAL
    roundtrip = first.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
    return WallKind.GAP if roundtrip != wall else WallKind.OVERLAP


def gap_end(wall: _dt.datetime, tz: _dt.tzinfo) -> _dt.datetime:
    """Return the UTC instant at which the gap containing ``wall`` ends.

    That is the transition instant itself: the first moment whose local time
    lies after the skipped interval.  Found by bisection over whole seconds
    between the two candidate interpretations of ``wall``.
    """
    a = wall.replace(tzinfo=tz, fold=0).astimezone(UTC)
    b = wall.replace(tzinfo=tz, fold=1).astimezone(UTC)
    lo, hi = min(a, b), max(a, b)
    after_offset = hi.astimezone(tz).utcoffset()
    while (hi - lo) > _dt.timedelta(seconds=1):
        mid = lo + _dt.timedelta(seconds=((hi - lo).total_seconds() // 2))
        if mid.astimezone(tz).utcoffset() == after_offset:
            hi = mid
        else:
            lo = mid
    return hi


def overlap_shift(wall: _dt.datetime, tz: _dt.tzinfo) -> _dt.timedelta:
    """Length of the repeated interval that contains ``wall`` (zero if none)."""
    first = wall.replace(tzinfo=tz, fold=0).utcoffset()
    second = wall.replace(tzinfo=tz, fold=1).utcoffset()
    if first is None or second is None:
        return _dt.timedelta(0)
    return max(first - second, _dt.timedelta(0))


def resolve_wall(
    wall: _dt.datetime,
    tz: _dt.tzinfo,
    *,
    in_gap: str = "shift",
    in_overlap: str = "first",
) -> list[_dt.datetime]:
    """Map a naive wall time to the UTC instants at which it should fire.

    ``in_gap``: ``"shift"`` fires at the end of the gap, ``"skip"`` drops the
    time.  ``in_overlap``: ``"first"`` fires on the first occurrence only,
    ``"both"`` on both occurrences, ``"last"`` on the second only.
    """
    kind = classify_wall(wall, tz)
    if kind is WallKind.NORMAL:
        return [wall.replace(tzinfo=tz).astimezone(UTC)]
    if kind is WallKind.GAP:
        if in_gap == "skip":
            return []
        if in_gap != "shift":
            raise SchedulerError(f"unknown gap policy {in_gap!r}; expected 'shift' or 'skip'")
        return [gap_end(wall, tz)]
    first = wall.replace(tzinfo=tz, fold=0).astimezone(UTC)
    second = wall.replace(tzinfo=tz, fold=1).astimezone(UTC)
    if in_overlap == "first":
        return [first]
    if in_overlap == "last":
        return [second]
    if in_overlap == "both":
        return sorted({first, second})
    raise SchedulerError(f"unknown overlap policy {in_overlap!r}; expected 'first', 'last' or 'both'")
