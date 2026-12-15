"""Cron expressions, calendars, job stores and the scheduler loop.

Typical use::

    from pipewright.scheduler import Scheduler, TARGETS

    @TARGETS.register("nightly_refresh")
    def refresh(table: str) -> None: ...

    scheduler = Scheduler()
    scheduler.schedule("nightly_refresh", "0 2 * * *", params={"table": "sales"})
    scheduler.start()

Submodules are imported on first use (PEP 562), so ``import pipewright.scheduler``
stays cheap for command-line start-up while ``from pipewright.scheduler import
Scheduler`` works as usual.
"""

from __future__ import annotations

import importlib
from typing import Any

#: Public name -> submodule that defines it.
_EXPORTS: dict[str, str] = {
    "BusinessDayCalendar": "calendars",
    "Calendar": "calendars",
    "calendar_from_dict": "calendars",
    "CalendarSchedule": "calendars",
    "CombinedCalendar": "calendars",
    "DateRangeCalendar": "calendars",
    "easter_sunday": "calendars",
    "EasterRule": "calendars",
    "FixedDateRule": "calendars",
    "HolidayCalendar": "calendars",
    "NthWeekdayRule": "calendars",
    "WeekendCalendar": "calendars",
    "Clock": "clock",
    "FakeClock": "clock",
    "SystemClock": "clock",
    "CronExpression": "cron",
    "MACROS": "cron",
    "describe_cron": "describe",
    "ExecutionHistory": "history",
    "ExecutionRecord": "history",
    "HistoryStats": "history",
    "CatchUpPolicy": "jobs",
    "Job": "jobs",
    "JobState": "jobs",
    "RunStatus": "jobs",
    "InlineRunner": "runner",
    "resolve_target": "runner",
    "Runner": "runner",
    "TARGETS": "runner",
    "ThreadPoolRunner": "runner",
    "PlannedRun": "scheduler",
    "Scheduler": "scheduler",
    "coerce_schedule": "schedules",
    "CronSchedule": "schedules",
    "IntervalSchedule": "schedules",
    "OneOffSchedule": "schedules",
    "parse_interval": "schedules",
    "parse_period": "schedules",
    "parse_schedule": "schedules",
    "register_schedule_type": "schedules",
    "Schedule": "schedules",
    "schedule_from_dict": "schedules",
    "JobStore": "store",
    "JsonFileJobStore": "store",
    "MemoryJobStore": "store",
    "get_timezone": "tzutil",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    """Import the submodule defining ``name`` on first access (PEP 562)."""
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
