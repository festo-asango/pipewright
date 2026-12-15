import json
import logging
from io import StringIO

import pytest

from pipewright.core.aggregates import aggregate, aggregate_output_type, make_accumulator, percentile
from pipewright.core.config import Settings, deep_merge, get_path, interpolate, load_file, loads
from pipewright.core.context import CancelToken, Metrics, RunContext
from pipewright.core.errors import (
    Cancelled,
    ConfigError,
    CycleError,
    DuplicateError,
    ExpressionError,
    NotFoundError,
    StepFailed,
    levenshtein,
    suggest,
)
from pipewright.core.events import EventBus, EventRecorder
from pipewright.core.ids import id_timestamp, new_id, stable_hash
from pipewright.core.interfaces import Transform
from pipewright.core.log import JsonFormatter, configure
from pipewright.core.registry import Registry
from pipewright.core.table import Table
from pipewright.core.types import DataType


class TestErrors:
    def test_to_dict(self):
        err = NotFoundError("transform", "fltr", ["filter", "sort"])
        data = err.to_dict()
        assert data["code"] == "not_found"
        assert "did you mean 'filter'" in data["message"]

    def test_expression_pointer(self):
        err = ExpressionError("bad token", source="a + * b", position=4)
        assert err.pointer() == "a + * b\n    ^"

    def test_cycle_and_step(self):
        assert "a -> b -> a" in str(CycleError(["a", "b", "a"]))
        failed = StepFailed("load", ValueError("boom"), attempts=3)
        assert failed.attempts == 3 and "boom" in failed.message

    def test_suggest(self):
        assert levenshtein("kitten", "sitting") == 3
        assert suggest("colour", ["color", "flavor"]) == "color"
        assert suggest("zzz", ["color"]) is None


class TestRegistry:
    def test_register_and_lookup(self):
        reg: Registry[object] = Registry("thing")

        @reg.register("csv-reader", aliases=("tsv",))
        class Reader:
            pass

        assert reg.get("CSV_READER") is Reader
        assert reg.get("tsv") is Reader
        assert "csv-reader" in reg and len(reg) == 1
        assert reg.aliases_of("csv_reader") == ["tsv"]
        with pytest.raises(DuplicateError):
            reg.add("csv_reader", object())
        with pytest.raises(NotFoundError):
            reg.get("json")
        assert reg.find("json") is None

    def test_bare_decorator_uses_name_attribute(self):
        reg: Registry[object] = Registry("thing")

        @reg.register
        class Named:
            name = "pretty"

        assert reg.get("pretty") is Named

    def test_snapshot_restores(self):
        reg: Registry[object] = Registry("thing")
        reg.add("keep", 1)
        with reg.snapshot():
            reg.add("temp", 2)
            assert "temp" in reg
        assert "temp" not in reg and "keep" in reg

    def test_remove(self):
        reg: Registry[object] = Registry("thing")
        reg.add("x", 1, aliases=["y"])
        reg.remove("y")
        assert "x" not in reg and "y" not in reg
