import datetime as dt

import pytest

from pipewright.core.errors import SchedulerError
from pipewright.scheduler import cron_fields as cf
from pipewright.scheduler.cron import CronExpression

UTC = dt.timezone.utc


def at(*args):
    return dt.datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "spec", "expected"),
    [
        ("*/15", cf.MINUTE, [0, 15, 30, 45]),
        ("1-3,7", cf.HOUR, [1, 2, 3, 7]),
        ("mon-fri", cf.DAY_OF_WEEK, [1, 2, 3, 4, 5]),
    ],
)
def test_field_values(text, spec, expected):
    assert sorted(cf.parse_field(text, spec).values) == expected


def test_next_fire_times():
    assert CronExpression("*/15 * * * *").next_n(3, at(2024, 1, 1, 0, 7)) == [
        at(2024, 1, 1, 0, 15),
        at(2024, 1, 1, 0, 30),
        at(2024, 1, 1, 0, 45),
    ]
    # 2024-03-01 is a Friday: the next weekday 09:00 is Monday
    assert CronExpression("0 9 * * mon-fri").next(at(2024, 3, 1, 12)) == at(2024, 3, 4, 9)


def test_previous_fire_time():
    assert CronExpression("30 6 * * *").previous(at(2024, 1, 2, 6, 30)) == at(2024, 1, 1, 6, 30)


@pytest.mark.parametrize(("text", "message"), [("* * * *", "has 4 field"), ("61 * * * *", "out of range 0-59")])
def test_invalid_expressions(text, message):
    with pytest.raises(SchedulerError, match=message):
        CronExpression(text)
