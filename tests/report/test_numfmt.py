import decimal

import pytest

from pipewright.report import numfmt


@pytest.mark.parametrize(
    ("value", "decimals", "expected"),
    [
        (1234567, None, "1,234,567"),
        (1234567.891, None, "1,234,567.891"),
        (2.675, 2, "2.68"),
        (-1234.5, 1, "-1,234.5"),
        (-0.001, 2, "0.00"),
        (0.1 + 0.2, None, "0.3"),
        (decimal.Decimal("1.50"), None, "1.50"),
        (999, 0, "999"),
    ],
)
def test_format_number(value, decimals, expected):
    assert numfmt.format_number(value, decimals) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(999, "999"), (1234, "1.2k"), (5_600_000, "5.6M"), (-12_345, "-12.3k"), (999_960, "1M"), (2_000_000_000, "2B")],
)
def test_format_compact(value, expected):
    assert numfmt.format_compact(value) == expected
