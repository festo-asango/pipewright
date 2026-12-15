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


def test_custom_transforms_register_in_a_snapshot():
    with TRANSFORMS.snapshot():

        @TRANSFORMS.register
        class Double(TableTransform):
            name = "double_rows"

            def process(self, table: Table, ctx: Any = None) -> Table:
                return table.concat(table)

        assert build_transform("double_rows").apply(Table.from_rows([{"a": 1}])).num_rows == 2
    assert "double_rows" not in TRANSFORMS
