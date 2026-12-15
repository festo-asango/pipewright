import datetime as dt

from pipewright.scheduler.schedules import CronSchedule, IntervalSchedule, parse_schedule

UTC = dt.timezone.utc


def at(*args):
    return dt.datetime(*args, tzinfo=UTC)


def test_every_fifteen_minutes():
    schedule = parse_schedule("every 15m")
    assert isinstance(schedule, IntervalSchedule)
    assert schedule.upcoming(2, at(2024, 1, 1, 10, 7)) == [at(2024, 1, 1, 10, 15), at(2024, 1, 1, 10, 30)]


def test_cron_text_becomes_cron_schedule():
    assert isinstance(parse_schedule("0 9 * * mon-fri"), CronSchedule)
