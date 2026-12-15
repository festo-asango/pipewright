"""Toy components shared by the pipeline tests.

The ``toys`` fixture registers them inside registry snapshots so nothing
leaks into other tests.  Built-in component packages are never imported by
these tests (``OPTIONAL_PACKAGES`` is emptied) so the suite does not depend
on the state of sibling packages.
"""

import time

import pytest

from pipewright.core.errors import ValidationFailed
from pipewright.core.interfaces import MultiInputTransform, Sink, Source, Transform, WriteResult
from pipewright.core.registry import RULES, SINKS, SOURCES, TRANSFORMS
from pipewright.core.table import Table
from pipewright.expr import compile_expr
from pipewright.pipeline import components


@pytest.fixture(autouse=True)
def _isolated_component_packages(monkeypatch):
    monkeypatch.setattr(components, "OPTIONAL_PACKAGES", ())


class ToyRows(Source):
    name = "toy_rows"

    def __init__(self, rows=None, count=3):
        self.rows = rows if rows is not None else [{"id": i, "status": "paid" if i % 2 else "open"} for i in range(count)]

    def read(self, ctx=None):
        return Table.from_rows(self.rows)


class ToyFilter(Transform):
    name = "toy_filter"

    def __init__(self, where):
        self.expr = compile_expr(where)

    def apply(self, table, ctx=None):
        return table.filter(lambda row: bool(self.expr(row)))


class ToyJoin(MultiInputTransform):
    name = "toy_join"
    inputs = ("left", "right")

    def __init__(self, on):
        self.on = on

    def apply_many(self, tables, ctx=None):
        right = {row[self.on]: row for row in tables["right"]}
        rows = [{**row, **right[row[self.on]]} for row in tables["left"] if row[self.on] in right]
        return Table.from_rows(rows)
