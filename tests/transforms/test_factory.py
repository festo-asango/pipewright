from typing import Any

from pipewright.core import TRANSFORMS, Table
from pipewright.transforms import Filter, TableTransform, build_transform


def test_build_transform_from_mapping_and_aliases():
    step = build_transform({"type": "where", "where": "x > 1"})
    assert isinstance(step, Filter)
    nested = build_transform({"type": "filter", "options": {"where": "x > 1", "mode": "drop"}})
    assert nested.mode == "drop"
    table = Table.from_rows([{"x": 1}, {"x": 2}])
    assert step.apply(table).column("x") == [2]
