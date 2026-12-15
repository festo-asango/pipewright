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
