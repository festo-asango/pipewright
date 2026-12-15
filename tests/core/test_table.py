import pytest

from pipewright.core.errors import ColumnNotFoundError, SchemaError
from pipewright.core.schema import Schema
from pipewright.core.table import Table
from pipewright.core.types import DataType


@pytest.fixture
def people():
    return Table.from_rows(
        [
            {"id": 1, "name": "ada", "team": "red", "score": 9.5},
            {"id": 2, "name": "bo", "team": "blue", "score": None},
            {"id": 3, "name": "cy", "team": "red", "score": 7.0},
            {"id": 4, "name": "di", "team": "blue", "score": 8.25},
        ]
    )
