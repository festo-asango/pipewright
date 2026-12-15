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
