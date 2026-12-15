import pytest

from pipewright.core import ColumnNotFoundError, Table, TransformError
from pipewright.transforms.sort import Sort


def scores() -> Table:
    return Table.from_rows(
        [
            {"name": "bea", "team": "red", "points": 7},
            {"name": "Al", "team": "blue", "points": None},
            {"name": "cy", "team": "red", "points": 9},
            {"name": "Dee", "team": None, "points": 7},
            {"name": "eve", "team": "blue", "points": 3},
        ]
    )
