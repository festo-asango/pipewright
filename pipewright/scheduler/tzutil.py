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


def parse_time_of_day(text: str) -> _dt.time:
    """Parse ``HH:MM``, ``HH:MM:SS``, ``9am`` or ``9:30pm`` into a time."""
    match = _TIME_RE.fullmatch(text.strip().lower())
    if not match:
        raise SchedulerError(f"invalid time of day {text!r}; expected HH:MM", details={"value": text})
    hour = int(match.group("h"))
    minute = int(match.group("m") or 0)
    second = int(match.group("s") or 0)
    meridiem = match.group("ampm")
    if meridiem:
        if not 1 <= hour <= 12:
            raise SchedulerError(f"invalid 12-hour time {text!r}", details={"value": text})
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    if hour > 23 or minute > 59 or second > 59:
        raise SchedulerError(f"time of day out of range: {text!r}", details={"value": text})
    return _dt.time(hour, minute, second)


_TIME_RE = re.compile(r"(?P<h>\d{1,2})(?::(?P<m>\d{2})(?::(?P<s>\d{2}))?)?\s*(?P<ampm>am|pm)?")


def parse_moment(text: str, tz: _dt.tzinfo = UTC) -> _dt.datetime:
    """Parse an ISO-8601 date or datetime; naive values are local to ``tz``.

    Returns an aware UTC datetime.  A trailing ``Z`` is accepted.
    """
    raw = text.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        value = _dt.datetime.fromisoformat(raw.replace(" ", "T", 1) if " " in raw else raw)
    except ValueError:
        raise SchedulerError(f"invalid date/time {text!r}; expected ISO-8601", details={"value": text}) from None
    return to_utc(value, tz)


WallSource = Callable[[_dt.datetime], Iterator[_dt.datetime]]

_ONE_SECOND = _dt.timedelta(seconds=1)
MAX_CANDIDATES = 200_000


def next_instant(
    walls_from: WallSource,
    after: _dt.datetime,
    tz: _dt.tzinfo,
    *,
    in_gap: str = "shift",
    in_overlap: str = "first",
) -> _dt.datetime | None:
    """First instant strictly after ``after`` produced by a wall-time source.

    ``walls_from(cursor)`` must yield matching whole-second wall times
    ``>= cursor`` in increasing order.  Each wall is resolved with
    :func:`resolve_wall`; because the earliest instant of successive walls
    never decreases, the search stops as soon as a wall cannot improve on the
    best instant found.  When ``after`` lies in the first pass of a repeated
    hour the search starts one shift earlier so that second occurrences of
    earlier walls are not missed.
    """
    after_utc = to_utc(after, tz)
    wall, fold = local_wall(after_utc, tz)
    cursor = wall.replace(microsecond=0) + _ONE_SECOND
    if fold == 0 and in_overlap in ("both", "last"):
        shift = overlap_shift(wall, tz)
        if shift:
            cursor = wall.replace(microsecond=0) - shift
    best: _dt.datetime | None = None
    for count, candidate in enumerate(walls_from(cursor)):
        if count >= MAX_CANDIDATES:
            break
        instants = resolve_wall(candidate, tz, in_gap=in_gap, in_overlap=in_overlap)
        if instants and best is not None and instants[0] >= best:
            break
        for instant in instants:
            if instant > after_utc and (best is None or instant < best):
                best = instant
    return best


def previous_instant(
    walls_before: WallSource,
    before: _dt.datetime,
    tz: _dt.tzinfo,
    *,
    in_gap: str = "shift",
    in_overlap: str = "first",
) -> _dt.datetime | None:
    """Last instant strictly before ``before``; mirror of :func:`next_instant`.

    ``walls_before(cursor)`` must yield matching wall times ``<= cursor`` in
    decreasing order.
    """
    before_utc = to_utc(before, tz)
    wall, fold = local_wall(before_utc, tz)
    cursor = (wall - _dt.timedelta(microseconds=1)).replace(microsecond=0)
    if fold == 1 and in_overlap in ("both", "first"):
        shift = overlap_shift(wall, tz)
        if shift:
            cursor = wall.replace(microsecond=0) + shift
    best: _dt.datetime | None = None
    for count, candidate in enumerate(walls_before(cursor)):
        if count >= MAX_CANDIDATES:
            break
        instants = resolve_wall(candidate, tz, in_gap=in_gap, in_overlap=in_overlap)
        if instants and best is not None and instants[-1] <= best:
            break
        for instant in instants:
            if instant < before_utc and (best is None or instant > best):
                best = instant
    return best
