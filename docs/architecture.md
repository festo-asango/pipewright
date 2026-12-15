# pipewright architecture

pipewright is a dependency-free (standard library only) Python toolkit for
building, validating, querying and scheduling data pipelines.

## Package map

| Package                   | Responsibility                                                       |
|---------------------------|----------------------------------------------------------------------|
| `pipewright.core`         | Data model (`DataType`, `Field`, `Schema`, `Table`), errors, registries, component interfaces, run context, events, config, logging, aggregates |
| `pipewright.expr`         | Row-level expression language: lexer, parser, type checker, evaluator, optimiser, scalar function library |
| `pipewright.sql`          | Mini SQL engine: `SELECT` with joins, grouping, ordering, subqueries over in-memory tables |
| `pipewright.io`           | Sources and sinks: CSV, JSON, JSON Lines, SQLite, fixed width, XML, INI, Markdown/HTML tables, compression, globbing |
| `pipewright.transforms`   | Table transforms: filter, select, derive, cast, sort, dedupe, joins, aggregation, windows, pivots, reshaping, text cleanup |
| `pipewright.validate`     | Validation rules, data contracts, column profiling, anomaly detection |
| `pipewright.pipeline`     | Pipeline model, TOML/JSON config loader, DAG planning, executors, retries, caching, checkpoints |
| `pipewright.scheduler`    | Cron expressions, calendars, job store and scheduler loop            |
| `pipewright.catalog`      | SQLite metadata catalog: datasets, runs, lineage                     |
| `pipewright.report`       | Text, Markdown and HTML reports, ASCII and SVG charts                |
| `pipewright.util`         | General helpers: text, dates, fuzzy matching, retry, caching, files, terminal output, templates |
| `pipewright.cli`          | `pipewright` command-line interface                                  |
| `pipewright.server`       | HTTP API and dashboard built on `http.server`                        |

## Core contracts

### Data model

* `DataType` (`pipewright/core/types.py`) is the logical column type. Values
  are plain Python objects; `coerce(value, dtype)` converts input.
* `Field` and `Schema` (`pipewright/core/schema.py`) describe columns.
* `Table` (`pipewright/core/table.py`) is an immutable list of row dicts that
  share a schema. Every row has exactly the schema's keys in schema order.
  Table methods return new tables and never mutate rows.

### Components

`pipewright/core/interfaces.py` defines the abstract base classes:

* `Source.read(ctx) -> Table`, optional `iter_batches`, `schema()`.
* `Sink.write(table, ctx) -> WriteResult`.
* `Transform.apply(table, ctx) -> Table`, optional `output_schema`.
* `MultiInputTransform.apply_many({"left": t1, "right": t2}, ctx)`.

All of them inherit `Configurable.from_options(dict)` which validates
keyword options against the constructor signature. Each concrete class sets a
`name` class attribute and is registered in a registry from
`pipewright/core/registry.py`:

| Registry     | Owner package           | Example names                         |
|--------------|-------------------------|---------------------------------------|
| `SOURCES`    | `io`                    | `csv`, `jsonl`, `sqlite`              |
| `SINKS`      | `io`                    | `csv`, `jsonl`, `sqlite`              |
| `TRANSFORMS` | `transforms` (plus `sql` registers `sql`, `validate` registers `validate`) | `filter`, `join`, `aggregate` |
| `FUNCTIONS`  | `expr`                  | `upper`, `date_trunc`, `regex_match`  |
| `AGGREGATES` | `core` (`core/aggregates.py`) | `sum`, `avg`, `median`          |
| `RULES`      | `validate`              | `not_null`, `unique`, `range`         |
| `RENDERERS`  | `report`                | `text`, `markdown`, `html`            |

Importing a package *declares* its components: the package `__init__`
tells each registry which names exist and which submodule defines them
(`declare_components`), and re-exports public names lazily
(`lazy_exports`). A submodule is imported the first time one of its
components or names is used, so start-up cost does not grow with the number
of built-in components. `tests/core/test_lazy.py` checks in a fresh
interpreter that every package declares exactly what its modules register.

### Expressions

`pipewright.expr.compile_expr(source, schema=None) -> CompiledExpr` with
`.source`, `.columns` (frozenset of referenced columns), `.output_type`
(`DataType`), `.evaluate(row)` and `__call__(row)`.
`pipewright.expr.evaluate(source, row)` evaluates once.

Baseline syntax: integer/float literals, `'single'` or `"double"` quoted
strings, `true`, `false`, `null`; column names as identifiers or
`` `back ticked` ``; `+ - * / %`, unary `-`, `||` concatenation;
`= == != <> < <= > >=`; `and`, `or`, `not`; `x is [not] null`;
function calls `name(arg, ...)`. Null semantics follow SQL: arithmetic and
comparisons with `null` yield `null`; division by zero yields `null`.

### Run context

`RunContext` (`pipewright/core/context.py`) carries the run id, parameters,
logger, `Metrics`, an `EventBus`, a `CancelToken` and the working directory.
Components accept `ctx=None` and must work without one.

### Errors

Every intentional error derives from `PipewrightError`
(`pipewright/core/errors.py`) and supports `to_dict()` for the CLI and HTTP
API.
