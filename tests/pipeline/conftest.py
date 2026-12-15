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


class ToyFlaky(Transform):
    """Fails ``failures`` times (per instance) before passing its input through."""

    name = "toy_flaky"

    def __init__(self, failures=1, error="ValueError", sleep=0.0):
        self.failures = failures
        self.error = {"ValueError": ValueError, "KeyError": KeyError, "RuntimeError": RuntimeError}[error]
        self.sleep = sleep
        self.calls = 0

    def apply(self, table, ctx=None):
        self.calls += 1
        if self.sleep:
            time.sleep(self.sleep)
        if self.calls <= self.failures:
            raise self.error(f"failure {self.calls}")
        return table


class ToyCheck(Transform):
    name = "toy_check"

    def __init__(self, column):
        self.column = column

    def apply(self, table, ctx=None):
        bad = [row for row in table if row[self.column] is None]
        if bad:
            raise ValidationFailed(f"{len(bad)} null value(s) in {self.column}", bad)
        return table


class ToyNotNullRule:
    name = "toy_not_null"

    def __init__(self, column):
        self.column = column

    def check(self, table):
        return [row for row in table if row[self.column] is None]


class ToyMemory(Sink):
    name = "toy_memory"
    store: dict = {}

    def __init__(self, key="out"):
        self.key = key

    def write(self, table, ctx=None):
        type(self).store[self.key] = table
        return WriteResult(len(table), target=f"memory:{self.key}")


@pytest.fixture
def toys():
    """Register the toy components; yields the memory sink's store."""
    with SOURCES.snapshot(), TRANSFORMS.snapshot(), SINKS.snapshot(), RULES.snapshot():
        SOURCES.add("toy_rows", ToyRows)
        for cls in (ToyFilter, ToyJoin, ToyFlaky, ToyCheck):
            TRANSFORMS.add(cls.name, cls)
        RULES.add("toy_not_null", ToyNotNullRule)
        SINKS.add("toy_memory", ToyMemory)
        ToyMemory.store.clear()
        yield ToyMemory.store
