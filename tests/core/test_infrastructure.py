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


class _Upper(Transform):
    name = "upper"

    def __init__(self, column: str, suffix: str = "") -> None:
        self.column = column
        self.suffix = suffix

    def apply(self, table, ctx=None):
        return table.with_column(self.column, lambda r: r[self.column].upper() + self.suffix)


class TestConfigurable:
    def test_from_options(self):
        transform = _Upper.from_options({"type": "upper", "column": "a"}, suffix="!")
        assert transform(Table.from_rows([{"a": "x"}])).column("a") == ["X!"]

    def test_missing_and_unknown(self):
        with pytest.raises(ConfigError, match="missing"):
            _Upper.from_options({})
        with pytest.raises(ConfigError, match="unknown"):
            _Upper.from_options({"column": "a", "colour": "red"})


class TestConfig:
    def test_loads_toml_and_json(self):
        assert loads("a = 1\n[b]\nc = 'x'") == {"a": 1, "b": {"c": "x"}}
        assert loads('{"a": 1}', fmt="json") == {"a": 1}
        with pytest.raises(ConfigError):
            loads("a = ", origin="x.toml")
        with pytest.raises(ConfigError):
            loads("[1]", fmt="json")
        with pytest.raises(ConfigError):
            loads("", fmt="yaml")

    def test_load_file(self, tmp_path):
        path = tmp_path / "p.json"
        path.write_text(json.dumps({"x": [1, 2]}))
        assert load_file(path) == {"x": [1, 2]}
        with pytest.raises(ConfigError):
            load_file(tmp_path / "missing.toml")

    def test_interpolate(self):
        env = {"USER": "ann"}
        data = {"a": "hi ${USER}", "b": ["${NOPE:-fallback}"], "c": "${param.n}", "d": "n=${param.n}"}
        assert interpolate(data, env) == {"a": "hi ann", "b": ["fallback"], "c": "${param.n}", "d": "n=${param.n}"}
        resolved = interpolate(data, env, params={"n": 3})
        assert resolved["c"] == 3 and resolved["d"] == "n=3"
        with pytest.raises(ConfigError):
            interpolate("${MISSING}", env, strict=True)

    def test_merge_and_get_path(self):
        merged = deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"c": 3}, "d": 4})
        assert merged == {"a": {"b": 1, "c": 3}, "d": 4}
        assert get_path({"a": [{"b": 5}]}, "a.0.b") == 5
        assert get_path({"a": 1}, "a.b", "dflt") == "dflt"

    def test_settings_env_and_overrides(self, tmp_path):
        env = {"PIPEWRIGHT_MAX_WORKERS": "8", "PIPEWRIGHT_COLOR": "false", "PIPEWRIGHT_PLUGIN_PATHS": "a:b"}
        settings = Settings.load(env=env, home=tmp_path, log_level="DEBUG")
        assert settings.max_workers == 8 and settings.color is False
        assert settings.plugin_paths == ["a", "b"]
        assert settings.catalog_file == tmp_path / "catalog.sqlite3"
        assert settings.to_dict()["home"] == str(tmp_path)
        with pytest.raises(ConfigError):
            settings.updated({"max_workers": 0})

    def test_settings_file_and_extra(self, tmp_path):
        path = tmp_path / "cfg.toml"
        path.write_text('[settings]\nserver_port = 9000\nteam = "data"\n')
        settings = Settings.load(path, env={}, home=tmp_path)
        assert settings.server_port == 9000
        assert settings.extra == {"team": "data"}
        settings.ensure_dirs()
        assert settings.runs_dir.is_dir()


class TestContextAndEvents:
    def test_metrics(self):
        metrics = Metrics()
        metrics.incr("rows", 5)
        metrics.incr("rows")
        metrics.gauge("mem", 1.5)
        with metrics.timer("t"):
            pass
        summary = metrics.summary()
        assert summary["counters"]["rows"] == 6
        assert summary["timers"]["t"]["count"] == 1
        other = Metrics()
        other.incr("rows", 4)
        metrics.merge(other, prefix="child.")
        assert metrics.counters["child.rows"] == 4

    def test_child_context(self, tmp_path):
        ctx = RunContext(params={"a": 1}, workdir=tmp_path)
        child = ctx.child("load", b=2).child("parse")
        assert child.path == "load/parse"
        assert child.params == {"a": 1, "b": 2}
        assert child.run_id == ctx.run_id
        assert child.resolve_path("x.csv") == tmp_path / "x.csv"
        assert ctx.with_params({"a": 5}).param("a") == 5

    def test_cancel(self):
        token = CancelToken()
        token.raise_if_cancelled()
        token.cancel("stop")
        assert token.cancelled and token.wait(0)
        with pytest.raises(Cancelled):
            token.raise_if_cancelled()

    def test_event_bus_wildcards_and_errors(self, caplog):
        bus = EventBus(keep_history=2)
        recorder = EventRecorder(bus, "step.*")
        bus.subscribe("step.failed", lambda e: 1 / 0)
        bus.publish("run.started")
        bus.publish("step.started", {"step": "a"})
        bus.publish("step.failed", {"step": "a"})
        assert recorder.kinds() == ["step.started", "step.failed"]
        assert [e.kind for e in bus.history] == ["step.started", "step.failed"]
        assert "failed" in caplog.text
        recorder.stop()
        bus.publish("step.done")
        assert len(recorder.events) == 2

    def test_context_emit(self):
        ctx = RunContext().child("s1")
        seen = []
        ctx.events.subscribe("*", seen.append)
        ctx.emit("step.started", rows=3)
        assert seen[0].payload == {"run_id": ctx.run_id, "step": "s1", "rows": 3}


class TestIdsAndLogging:
    def test_ids_sort_by_time(self):
        first, second = new_id("x_"), new_id("x_")
        assert first.startswith("x_") and len(first) == 28
        assert id_timestamp(first).year >= 2024
        assert first != second

    def test_stable_hash_is_order_insensitive(self):
        assert stable_hash({"a": 1, "b": [1, 2]}) == stable_hash({"b": [1, 2], "a": 1})
        assert stable_hash({"a": 1}) != stable_hash({"a": 2})

    def test_json_logging(self):
        stream = StringIO()
        logger = configure("INFO", "json", stream=stream)
        logger.getChild("x").info("hello", extra={"rows": 3})
        record = json.loads(stream.getvalue().strip())
        assert record["msg"] == "hello" and record["rows"] == 3
        configure("WARNING", "text", stream=StringIO())
        assert logging.getLogger("pipewright").level == logging.WARNING


class TestAggregates:
    def test_basic(self):
        assert aggregate("sum", [1, 2, None]) == 3
        assert aggregate("count", [1, None, 3]) == 2
        assert aggregate("count_all", [1, None, 3]) == 3
        assert aggregate("avg", []) is None
        assert aggregate("min", ["b", "a"]) == "a"
        assert aggregate("max", [1, 5, 2]) == 5
        assert aggregate("first", [None, 4, 5]) == 4
        assert aggregate("last", [4, 5, None]) == 5
        assert aggregate("count_distinct", [1, 1, 2]) == 2
        assert aggregate("mode", ["x", "y", "y"]) == "y"
        assert aggregate("set", [[1], [1], [2]]) == [[1], [2]]
        assert aggregate("string_agg", ["a", "b"], separator="-") == "a-b"
        assert aggregate("bool_and", [True, False]) is False
        assert aggregate("bool_or", [False, True]) is True

    def test_statistics(self):
        assert aggregate("median", [3, 1, 2]) == 2
        assert aggregate("percentile", [1, 2, 3, 4, 5], q=0.25) == 2
        assert aggregate("variance", [1]) is None
        assert aggregate("stddev_pop", [2, 4, 4, 4, 5, 5, 7, 9]) == pytest.approx(2.0)
        assert percentile([], 0.5) is None

    def test_merge_matches_single_pass(self):
        left = make_accumulator("stddev").add_many([1, 2, 3, 4])
        right = make_accumulator("stddev").add_many([10, 20])
        left.merge(right)
        assert left.result() == pytest.approx(aggregate("stddev", [1, 2, 3, 4, 10, 20]))

    def test_errors_and_types(self):
        with pytest.raises(ConfigError):
            make_accumulator("percentile", q=2)
        with pytest.raises(ConfigError):
            make_accumulator("sum", bogus=1)
        assert aggregate_output_type("count", DataType.STRING) is DataType.INT
        assert aggregate_output_type("max", DataType.DATE) is DataType.DATE
