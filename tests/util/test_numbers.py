import pytest

from pipewright.util.numbers import humanize_bytes, parse_size, round_half_even, round_half_up


@pytest.mark.parametrize(
    ("size", "options", "expected"),
    [(1023, {}, "1023 B"), (1536, {}, "1.5 KiB"), (1048575, {}, "1 MiB"), (1500, {"binary": False}, "1.5 kB")],
)
def test_humanize_bytes(size, options, expected):
    assert humanize_bytes(size, **options) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [("2048", 2048), ("10MB", 10_000_000), ("1.5 GiB", 1610612736), ("512k", 512_000), ("1,024 bytes", 1024)],
)
def test_parse_size(text, expected):
    assert parse_size(text) == expected


@pytest.mark.parametrize(
    ("value", "ndigits", "half_up", "half_even"),
    [(0.5, 0, 1.0, 0.0), (2.5, 0, 3.0, 2.0), (-2.5, 0, -3.0, -2.0), (2.675, 2, 2.68, 2.68)],
)
def test_rounding_modes(value, ndigits, half_up, half_even):
    assert round_half_up(value, ndigits) == half_up
    assert round_half_even(value, ndigits) == half_even
