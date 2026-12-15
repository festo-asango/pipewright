# Pipelines

A pipeline is a directed acyclic graph of steps. Each step is a *source*
(produces a table), a *transform* (turns one or more tables into another), a
*sink* (writes a table) or a *custom* Python function. Steps name their
inputs; the runner orders them topologically and passes tables along the
edges.

## Defining a pipeline in TOML

```toml
name = "orders"
description = "Paid orders per region"

[params]
date = { type = "date", required = true }
env = { type = "string", default = "dev", choices = ["dev", "prod"] }
limit = 100                          # shorthand: default value, type inferred

[settings]
retry = { max_attempts = 3, backoff = "exponential", delay = "1s" }

[defaults.source]                    # merged into every source step
encoding = "utf-8"

[[steps]]
id = "raw"
source = "csv"                       # shorthand for kind = "source", type = "csv"
path = "data/${param.date}.csv"

[[steps]]
id = "paid"
kind = "transform"
type = "filter"
input = "raw"
where = "status == 'paid'"
when = "env == 'prod'"               # condition on parameters; skipped otherwise

[[steps]]
id = "out"
sink = "jsonl"
input = "paid"
path = "out/paid.jsonl"
cache = true
```

* Any key that is not a step setting is passed to the component as an
  option. Options that clash with setting names go into an explicit
  `options = { ... }` table.
* Multi-input transforms take named inputs:
  `inputs = { left = "orders", right = "customers" }`.
* `${VAR}` and `${VAR:-default}` expand environment variables when the file
  is loaded; `${param.NAME}` is substituted when a run supplies parameters.
  A value that is exactly one parameter reference keeps the parameter's type.
* `extends = "base.toml"` inherits parameters, defaults, settings and steps
  from another file. Steps with the same id merge (or `replace = true`), and
  `remove_steps = ["id"]` drops inherited steps.
* Paths are resolved relative to the pipeline file.

The loader validates the whole file before anything runs and names the step
and option in every error, with "did you mean" suggestions for misspelled
component types, inputs and options.

## Defining a pipeline in Python

```python
from pipewright.pipeline import Pipeline, run_pipeline

p = Pipeline("orders")
p.source("raw", "csv", path="orders.csv")
p.transform("paid", "filter", input="raw", where="status == 'paid'")
p.sink("out", "jsonl", input="paid", path="paid.jsonl")

result = run_pipeline(p)
```

Arbitrary Python functions can be steps through the `@step` decorator; they
receive their input tables and return a table.

## Running

```python
result = run_pipeline(
    "pipeline.toml",
    params={"date": "2026-11-30"},
    executor="threaded",       # or "sequential" (default)
    max_workers=4,
    cache_dir=".pipewright/cache",
    run_dir=".pipewright/runs",
    select=["+paid"],          # only `paid` and its upstream steps
)
result.raise_for_status()
print(result.summary())
```

Step failures do not raise; inspect `result.status` or call
`result.raise_for_status()`. With fail-fast (the default) the run stops at the
first failure and the remaining steps are reported as skipped; with
`fail_fast=False` only steps downstream of a failure are skipped.

### Selecting steps

| Selector        | Meaning                                    |
|-----------------|--------------------------------------------|
| `clean`         | the step `clean` (`*` and `?` wildcards)   |
| `+clean`        | `clean` and everything upstream of it      |
| `clean+`        | `clean` and everything downstream of it    |
| `+clean+`       | both directions                            |
| `tag:nightly`   | every step tagged `nightly`                |
| `kind:sink`     | every sink                                 |
| `type:csv`      | every step using the `csv` component       |

### Retries and timeouts

`retry` may be set per step or under `[settings]`:

| Option         | Default   | Meaning                                             |
|----------------|-----------|-----------------------------------------------------|
| `max_attempts` | `1`       | total attempts including the first                  |
| `backoff`      | `fixed`   | `fixed`, `linear` or `exponential`                  |
| `delay`        | `0`       | first delay (`"500ms"`, `"2s"`, `"1m"` or seconds)  |
| `max_delay`    | none      | cap for growing delays                              |
| `multiplier`   | `2.0`     | growth factor for exponential backoff               |
| `jitter`       | `0.0`     | random fraction added to each delay                 |
| `retry_on`     | all       | exception class names that should be retried        |
| `give_up_on`   | none      | exception class names that should never be retried  |

`timeout = "30s"` fails a step that runs longer than the limit.

### Caching and resume

Steps with `cache = true` store their output under `cache_dir`, keyed by a
hash of the step configuration and the fingerprints of its input tables.
A later run with identical inputs reuses the stored table.

With `run_dir`, every completed step output is checkpointed. If a run fails,
`run_pipeline(..., run_dir=..., resume="<run id>")` continues it, skipping
the steps that already completed.

### Events

The runner publishes `run.started`, `step.started`, `step.finished`,
`step.failed`, `step.skipped`, `step.retry` and `run.finished` on the run
context's event bus. The catalog's `CatalogRecorder` subscribes to these to
record runs, step metrics and lineage; the CLI uses them for progress output.

## Planning without running

`pipewright plan pipeline.toml` prints the execution order, the parallel
levels and the steps that would be skipped, and can export the graph as
Graphviz DOT or Mermaid.
