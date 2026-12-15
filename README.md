# pipewright

A dependency-free Python toolkit for building, validating, querying and
scheduling data pipelines.

pipewright reads data from files and databases into simple in-memory tables,
transforms them with composable steps, checks them against validation rules
and data contracts, and writes the results back out. Pipelines can be written
in Python or declared in TOML, planned as a dependency graph, run sequentially
or in parallel, cached, resumed after failure, recorded in a metadata catalog
and scheduled with cron expressions. Everything is built on the Python
standard library.

```
             +-----------+     +------------+     +-----------+     +---------+
 CSV / JSON  |  sources  | --> | transforms | --> | validate  | --> |  sinks  |  CSV / JSONL / SQLite ...
 SQLite ...  +-----------+     +------------+     +-----------+     +---------+
                    \                |                  |                /
                     +------- pipeline runner (DAG, retries, cache) ----+
                                     |
                        catalog (runs, datasets, lineage)  <-- scheduler (cron)
```

## Features

* **Core data model**: typed `Schema`, immutable `Table`, value coercion for
  14 logical types, schema inference from CSV text.
* **Connectors**: CSV/TSV/PSV, JSON, JSON Lines, SQLite, fixed width, XML,
  HTML and Markdown tables, HTTP endpoints, partitioned directories, in-memory
  tables. Transparent gzip/bz2/xz/zip handling and atomic writes.
* **Transforms**: 59 built-in operations: filter, select, derive, cast, joins
  (inner/left/right/full/semi/anti), group-by aggregation, window functions,
  pivots, deduplication, text and date cleanup, binning, scaling and more.
* **Expression language** with SQL null semantics, `case`, `in`, `between`,
  `like`, regular expressions, typed literals, a type checker, an optimiser
  and 134 functions.
* **SQL engine**: `SELECT` with joins, grouping, window functions, CTEs, set
  operations and subqueries, plus `CREATE`/`INSERT`/`UPDATE`/`DELETE` on an
  in-memory database, and `EXPLAIN`.
* **Validation**: 24 rule types, rule suites, data contracts with schema and
  service levels, column profiling, drift detection (PSI, Kolmogorov-Smirnov)
  and anomaly detection.
* **Pipelines**: Python builder or TOML/JSON files with parameters,
  inheritance, conditional steps, retries with backoff, timeouts, caching,
  checkpoints and resume, sequential or threaded execution.
* **Scheduling**: cron expressions (including `L`, `W` and `#`), intervals,
  business-day calendars, time zones with correct DST handling.
* **Catalog**: SQLite-backed record of datasets, versions, runs and lineage.
* **Reports**: text, Markdown, HTML and JSON output with ASCII and SVG charts.
* **CLI and HTTP API** for running pipelines, querying data and browsing the
  catalog.

## Installation

```bash
pip install -e .            # from a checkout
pip install -e ".[dev]"     # with pytest and pytest-cov
```

Python 3.11 or newer is required. There are no runtime dependencies.

## Quick start

### Python API

```python
from pipewright.io import open_source
from pipewright.transforms import build_transform

orders = open_source("data/orders.csv").read()          # schema inferred from the text

paid = build_transform({"type": "filter", "where": "status == 'paid' and amount > 50"}).apply(orders)
summary = build_transform({
    "type": "aggregate",
    "by": "customer_id",
    "aggregations": {"orders": "count(*)", "spent": "sum(amount)"},
}).apply(paid)

print(summary.sort_by("spent", descending=True).head(3).pretty())
```

```
+-------------+--------+--------+
| customer_id | orders | spent  |
+-------------+--------+--------+
| C05         | 2      | 715.45 |
| C01         | 3      | 385.35 |
| C10         | 1      | 150.0  |
+-------------+--------+--------+
```

### Declarative pipelines

```toml
name = "orders"

[params]
min_amount = { type = "float", default = 0.0 }

[[steps]]
id = "orders"
source = "csv"
path = "data/orders.csv"

[[steps]]
id = "paid"
kind = "transform"
type = "filter"
input = "orders"
where = "status == 'paid' and amount >= ${param.min_amount}"

[[steps]]
id = "by_customer"
kind = "transform"
type = "aggregate"
input = "paid"
by = "customer_id"
aggregations = { orders = "count(*)", revenue = "sum(amount)" }

[[steps]]
id = "write"
sink = "csv"
input = "by_customer"
path = "out/revenue.csv"
```

```python
from pipewright.pipeline import run_pipeline

result = run_pipeline("pipeline.toml", params={"min_amount": 20})
print(result.summary())
```

A complete example with joins, validation, a data contract and SQL lives in
[`examples/orders`](examples/orders).

### Expressions

```python
from pipewright.expr import compile_expr

price = compile_expr("round(amount * 1.2, 2)")
price({"amount": 10})        # 12.0
```

### SQL

```python
from pipewright.sql import query

query(
    "SELECT status, count(*) AS n FROM orders GROUP BY status ORDER BY n DESC",
    tables={"orders": orders},
)
```

### Validation

```python
from pipewright.validate import Suite, Validator

suite = Suite.from_config([
    {"type": "not_null", "column": "order_id"},
    {"type": "unique", "column": "order_id"},
    {"type": "allowed_values", "column": "status", "values": ["paid", "pending", "cancelled", "refunded"]},
])
report = Validator(suite).validate(orders)
print(report.to_text())
```

### Command line

```bash
pipewright init demo && cd demo     # project with an example pipeline
pipewright run example -p min_amount=100
pipewright query "SELECT region, count(*) AS n FROM orders GROUP BY region" -t orders=data/sample.csv
pipewright validate data/sample.csv --rules rules.toml   # rules.toml holds a [[rules]] list
pipewright serve                    # dashboard and HTTP API on 127.0.0.1:8750
```

## Documentation

* [Architecture](docs/architecture.md): packages, contracts and registries
* [Pipelines](docs/pipelines.md): configuration format, execution, caching
* [Expressions](docs/expressions.md): syntax, null semantics and functions
* [Validation](docs/validation.md): rules, suites, contracts and profiling
* [Command line](docs/cli.md): every `pipewright` command
* [Component reference](docs/reference.md): generated list of every built-in
  source, sink, transform, function, aggregate, rule and renderer

## Development

```bash
make install     # editable install with dev dependencies
make test        # run the test suite
make cov         # test coverage report
python scripts/gen_reference.py   # regenerate docs/reference.md
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow and conventions.

## License

MIT
