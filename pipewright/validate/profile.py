"""Column and table profiling.

:func:`profile_table` summarises every column of a table: completeness,
cardinality, extremes, the most frequent values, and depending on the
column's content numeric statistics (mean, spread, quantiles, histogram) or
string statistics (lengths, shape patterns such as ``"AAA-999"``, semantic
classes such as ``email``).  Profiles serialise to plain dictionaries so a
profile from yesterday's run can be stored and compared with today's (see
:mod:`pipewright.validate.drift`) or used to suggest rules (see
:mod:`pipewright.validate.suggest`).
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
from collections import Counter
from typing import Any, Mapping, Sequence

from ..core.errors import ColumnNotFoundError, ConfigError
from ..core.table import Table, hashable
from ..core.types import DataType, compare_values, infer_type, is_null, type_of
from . import stats
from .patterns import semantic_summary, top_patterns
from .stats import Bin
from .values import as_float, format_value, jsonable


@dataclasses.dataclass
class ProfileOptions:
    """Knobs of :func:`profile_table`.

    ``sample_rows`` profiles an evenly spaced subset of the rows;
    ``keep_sample`` stores up to that many numeric values per column so
    distribution tests (KS, PSI) can later run on stored profiles.
    """

    top_k: int = 10
    bins: int = 10
    quantiles: tuple[float, ...] = (0.05, 0.25, 0.5, 0.75, 0.95)
    patterns: bool = True
    max_patterns: int = 5
    collapse_patterns: bool = False
    keep_sample: int = 0
    sample_rows: int | None = None
    columns: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        for option in ("top_k", "bins", "max_patterns", "keep_sample"):
            value = getattr(self, option)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ConfigError(f"profile option {option!r} must be a non-negative integer, got {value!r}")
        if self.bins < 1:
            raise ConfigError("profile option 'bins' must be at least 1")
        if self.sample_rows is not None and (not isinstance(self.sample_rows, int) or self.sample_rows < 1):
            raise ConfigError("profile option 'sample_rows' must be a positive integer")
        self.quantiles = tuple(float(q) for q in self.quantiles)
        if any(not 0.0 <= q <= 1.0 for q in self.quantiles):
            raise ConfigError("profile quantiles must lie between 0 and 1", details={"quantiles": list(self.quantiles)})
        if self.columns is not None:
            self.columns = (self.columns,) if isinstance(self.columns, str) else tuple(self.columns)

    @classmethod
    def from_mapping(cls, options: "ProfileOptions | Mapping[str, Any] | None") -> "ProfileOptions":
        if options is None:
            return cls()
        if isinstance(options, ProfileOptions):
            return options
        known = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(options) - known)
        if unknown:
            raise ConfigError(f"unknown profile option(s): {', '.join(unknown)}", details={"allowed": sorted(known)})
        return cls(**dict(options))


@dataclasses.dataclass
class ColumnProfile:
    """Summary statistics of one column."""

    name: str
    dtype: str
    count: int
    nulls: int
    distinct: int
    min: Any = None
    max: Any = None
    top_values: list[tuple[Any, int]] = dataclasses.field(default_factory=list)
    value_types: dict[str, int] = dataclasses.field(default_factory=dict)
    mean: float | None = None
    std: float | None = None
    sum: float | None = None
    skewness: float | None = None
    kurtosis: float | None = None
    zeros: int | None = None
    negatives: int | None = None
    quantiles: dict[str, float | None] = dataclasses.field(default_factory=dict)
    histogram: list[Bin] = dataclasses.field(default_factory=list)
    min_length: int | None = None
    max_length: int | None = None
    mean_length: float | None = None
    blanks: int | None = None
    patterns: list[tuple[str, int]] = dataclasses.field(default_factory=list)
    semantic_types: dict[str, int] = dataclasses.field(default_factory=dict)
    inferred_type: str | None = None
    sample: list[float] = dataclasses.field(default_factory=list)

    @property
    def non_null(self) -> int:
        return self.count - self.nulls

    @property
    def null_ratio(self) -> float:
        return self.nulls / self.count if self.count else 0.0

    @property
    def completeness(self) -> float:
        return 1.0 - self.null_ratio if self.count else 1.0

    @property
    def distinct_ratio(self) -> float:
        """Distinct values per non-null value (1.0 means every value is unique)."""
        return self.distinct / self.non_null if self.non_null else 0.0

    @property
    def is_unique(self) -> bool:
        return self.non_null > 0 and self.distinct == self.non_null

    @property
    def is_numeric(self) -> bool:
        return self.mean is not None

    @property
    def is_text(self) -> bool:
        return self.min_length is not None

    def quantile(self, q: float) -> float | None:
        return self.quantiles.get(_quantile_key(q))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "dtype": self.dtype,
            "count": self.count,
            "nulls": self.nulls,
            "null_ratio": round(self.null_ratio, 6),
            "distinct": self.distinct,
            "distinct_ratio": round(self.distinct_ratio, 6),
            "min": jsonable(self.min),
            "max": jsonable(self.max),
            "top_values": [[jsonable(v), c] for v, c in self.top_values],
            "value_types": dict(self.value_types),
        }
        optional = {
            "mean": self.mean, "std": self.std, "sum": self.sum, "skewness": self.skewness,
            "kurtosis": self.kurtosis, "zeros": self.zeros, "negatives": self.negatives,
            "min_length": self.min_length, "max_length": self.max_length, "mean_length": self.mean_length,
            "blanks": self.blanks, "inferred_type": self.inferred_type,
        }
        data.update({k: jsonable(v) for k, v in optional.items() if v is not None})
        if self.quantiles:
            data["quantiles"] = dict(self.quantiles)
        if self.histogram:
            data["histogram"] = [b.to_dict() for b in self.histogram]
        if self.patterns:
            data["patterns"] = [[p, c] for p, c in self.patterns]
        if self.semantic_types:
            data["semantic_types"] = dict(self.semantic_types)
        if self.sample:
            data["sample"] = list(self.sample)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ColumnProfile":
        try:
            return cls(
                name=str(data["name"]),
                dtype=str(data.get("dtype", "any")),
                count=int(data["count"]),
                nulls=int(data.get("nulls", 0)),
                distinct=int(data.get("distinct", 0)),
                min=data.get("min"),
                max=data.get("max"),
                top_values=[(v, int(c)) for v, c in data.get("top_values", [])],
                value_types={str(k): int(v) for k, v in data.get("value_types", {}).items()},
                mean=data.get("mean"),
                std=data.get("std"),
                sum=data.get("sum"),
                skewness=data.get("skewness"),
                kurtosis=data.get("kurtosis"),
                zeros=data.get("zeros"),
                negatives=data.get("negatives"),
                quantiles={str(k): v for k, v in data.get("quantiles", {}).items()},
                histogram=[Bin.from_dict(b) for b in data.get("histogram", [])],
                min_length=data.get("min_length"),
                max_length=data.get("max_length"),
                mean_length=data.get("mean_length"),
                blanks=data.get("blanks"),
                patterns=[(str(p), int(c)) for p, c in data.get("patterns", [])],
                semantic_types={str(k): int(v) for k, v in data.get("semantic_types", {}).items()},
                inferred_type=data.get("inferred_type"),
                sample=[float(v) for v in data.get("sample", [])],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"invalid column profile: {exc}", details={"column": data.get("name")}) from exc


@dataclasses.dataclass
class TableProfile:
    """Profiles of every column of a table plus table-level facts."""

    row_count: int
    columns: dict[str, ColumnProfile]
    name: str | None = None
    profiled_rows: int | None = None
    created_at: _dt.datetime = dataclasses.field(default_factory=lambda: _dt.datetime.now(tz=_dt.timezone.utc))

    def column(self, name: str) -> ColumnProfile:
        try:
            return self.columns[name]
        except KeyError:
            raise ColumnNotFoundError(name, self.columns) from None

    __getitem__ = column

    def __iter__(self) -> Any:
        return iter(self.columns.values())

    def __len__(self) -> int:
        return len(self.columns)

    @property
    def column_names(self) -> list[str]:
        return list(self.columns)

    @property
    def schema_types(self) -> dict[str, str]:
        return {name: profile.dtype for name, profile in self.columns.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "row_count": self.row_count,
            "profiled_rows": self.profiled_rows,
            "created_at": self.created_at.isoformat(),
            "columns": [profile.to_dict() for profile in self.columns.values()],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TableProfile":
        try:
            columns = [ColumnProfile.from_dict(c) for c in data["columns"]]
            created = data.get("created_at")
            return cls(
                row_count=int(data["row_count"]),
                columns={c.name: c for c in columns},
                name=data.get("name"),
                profiled_rows=data.get("profiled_rows"),
                created_at=_dt.datetime.fromisoformat(created) if created else _dt.datetime.now(tz=_dt.timezone.utc),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"invalid table profile: {exc}") from exc

    @classmethod
    def from_json(cls, text: str) -> "TableProfile":
        try:
            return cls.from_dict(json.loads(text))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid table profile JSON: {exc.msg}") from exc

    def to_text(self) -> str:
        """Compact overview: one line per column."""
        title = f"profile of {self.name}" if self.name else "table profile"
        sampled = f", {self.profiled_rows} profiled" if self.profiled_rows not in (None, self.row_count) else ""
        lines = [f"{title}: {self.row_count} rows{sampled}, {len(self.columns)} columns"]
        width = max((len(n) for n in self.columns), default=0)
        for profile in self.columns.values():
            parts = [f"{profile.dtype:<8}", f"nulls {profile.null_ratio:6.1%}", f"distinct {profile.distinct:>6}"]
            if profile.is_numeric:
                parts.append(f"mean {profile.mean:.4g} std {profile.std or 0:.4g}")
            if profile.min is not None:
                parts.append(f"range {format_value(profile.min, 20)} .. {format_value(profile.max, 20)}")
            if profile.patterns:
                parts.append(f"pattern {profile.patterns[0][0]!r}")
            lines.append(f"  {profile.name.ljust(width)}  " + "  ".join(parts))
        return "\n".join(lines)


def profile_column(
    name: str,
    values: Sequence[Any],
    dtype: DataType | str = DataType.ANY,
    options: ProfileOptions | Mapping[str, Any] | None = None,
) -> ColumnProfile:
    """Profile a single column of values."""
    opts = ProfileOptions.from_mapping(options)
    dtype = DataType.parse(dtype)
    present = [v for v in values if not is_null(v)]
    counts: Counter[Any] = Counter()
    originals: dict[Any, Any] = {}
    type_counts: Counter[str] = Counter()
    for value in present:
        key = hashable(value)
        counts[key] += 1
        originals.setdefault(key, value)
        type_counts[type_of(value).value] += 1
    resolved = dtype if dtype is not DataType.ANY else infer_type(present)
    profile = ColumnProfile(
        name=name,
        dtype=(resolved if resolved is not DataType.NULL else DataType.ANY).value,
        count=len(values),
        nulls=len(values) - len(present),
        distinct=len(counts),
        top_values=[(originals[k], c) for k, c in counts.most_common(opts.top_k)] if opts.top_k else [],
        value_types=dict(type_counts.most_common()),
    )
    if present:
        low = high = present[0]
        for value in present[1:]:
            if compare_values(value, low) < 0:
                low = value
            if compare_values(value, high) > 0:
                high = value
        profile.min, profile.max = low, high
    numbers = [as_float(v) for v in present]
    if present and all(n is not None for n in numbers):
        _numeric_profile(profile, [n for n in numbers if n is not None], opts)
    texts = [v for v in present if isinstance(v, str)]
    if texts and len(texts) == len(present):
        _text_profile(profile, texts, opts)
    return profile


def _numeric_profile(profile: ColumnProfile, numbers: list[float], opts: ProfileOptions) -> None:
    summary = stats.moments(numbers)
    assert summary is not None
    profile.mean = summary.mean
    profile.std = summary.std
    profile.sum = sum(numbers)
    profile.skewness = summary.skewness
    profile.kurtosis = summary.kurtosis
    profile.zeros = sum(1 for n in numbers if n == 0)
    profile.negatives = sum(1 for n in numbers if n < 0)
    ordered = sorted(numbers)
    profile.quantiles = {_quantile_key(q): stats.quantile_sorted(ordered, q) for q in opts.quantiles}
    profile.histogram = stats.histogram(ordered, opts.bins)
    if opts.keep_sample:
        profile.sample = stats.systematic_sample(ordered, opts.keep_sample)


def _text_profile(profile: ColumnProfile, texts: list[str], opts: ProfileOptions) -> None:
    lengths = stats.length_stats(texts)
    assert lengths is not None
    profile.min_length = int(lengths["min"])
    profile.max_length = int(lengths["max"])
    profile.mean_length = lengths["mean"]
    profile.blanks = sum(1 for t in texts if not t.strip())
    if opts.patterns and opts.max_patterns:
        profile.patterns = top_patterns(texts, opts.max_patterns, collapse=opts.collapse_patterns)
        profile.semantic_types = semantic_summary(texts)
    inferred = infer_type(texts, parse_strings=True)
    if inferred not in (DataType.STRING, DataType.NULL):
        profile.inferred_type = inferred.value


def profile_table(
    table: Table,
    options: ProfileOptions | Mapping[str, Any] | None = None,
    *,
    name: str | None = None,
) -> TableProfile:
    """Profile every column (or ``options.columns``) of ``table``."""
    opts = ProfileOptions.from_mapping(options)
    columns = list(opts.columns) if opts.columns is not None else table.columns
    table.schema.require(columns)
    rows = table.rows
    if opts.sample_rows is not None and len(rows) > opts.sample_rows:
        rows = stats.systematic_sample(rows, opts.sample_rows)
    profiles = {}
    for column in columns:
        values = [row[column] for row in rows]
        profiles[column] = profile_column(column, values, table.schema.dtype_of(column), opts)
    return TableProfile(
        row_count=table.num_rows,
        columns=profiles,
        name=name,
        profiled_rows=len(rows),
    )


def _quantile_key(q: float) -> str:
    """``0.05`` -> ``"p5"``, ``0.5`` -> ``"p50"``, ``0.999`` -> ``"p99.9"``."""
    percent = round(q * 100, 6)
    return f"p{percent:g}"
