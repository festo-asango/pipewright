import pytest

from pipewright.core import ColumnNotFoundError, Table, TransformError
from pipewright.transforms.projection import Drop, Rename, Select


def people() -> Table:
    return Table.from_rows(
        [
            {"id": 1, "firstName": "Ada", "lastName": "Lovelace", "score_math": 9, "score_art": 7},
            {"id": 2, "firstName": "Alan", "lastName": "Turing", "score_math": 10, "score_art": 5},
        ]
    )
