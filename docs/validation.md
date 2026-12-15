# Data validation

`pipewright.validate` checks tables against rules, data contracts and
earlier profiles. It is used on its own from Python, as the `validate`
pipeline transform, and by `pipewright validate` on the command line.

## Rules and suites

A rule is a configured check: `not_null`, `unique`, `range`,
`allowed_values`, `regex`, `row_count`, `expression`, `freshness`,
`reference` (foreign keys) and others. There are 24 rules; the
[component reference](reference.md#validation-rules-24) lists each one with
its options and aliases.

Every rule accepts the common options `id`, `severity` (`error`, `warning`
or `info`, default `error`), `description`, `tags`, `sample_size` (how many
failing values to keep in the report) and `where` (an
[expression](expressions.md) that limits the rule to some rows).

A `Suite` is a named list of rules:

```python
from pipewright.io import read_table
from pipewright.validate import Suite, Validator

orders = read_table("examples/orders/data/orders.csv")

suite = Suite.from_config([
    {"type": "not_null", "column": "order_id"},
    {"type": "unique", "column": "order_id"},
    {"type": "range", "column": "amount", "min": 0, "severity": "warning"},
    {"type": "expression", "expression": "status != 'refunded' or amount > 0"},
])

report = Validator(suite, fail_on="never").validate(orders)
print(report.to_text())
```

```
Validation PASSED: suite 'suite' (20 rows, 0.2 ms)
  rules: 4  passed: 4  failed: 0
  error 0/3 failed, warning 0/1 failed
```

### Failure policy

`fail_on` decides when `Validator.validate` raises `ValidationFailed`:

| Policy    | Raises when                           |
|-----------|---------------------------------------|
| `error`   | an error-severity rule fails (default) |
| `warning` | an error or warning rule fails        |
| `info`    | any rule fails                        |
| `never`   | never; inspect the report instead     |

`ValidationReport.passed` is true when no error-severity rule failed;
`clean` is true when every rule passed; `passes(policy)` applies any policy.
Reports also render as JSON (`to_dict`) and HTML through
`pipewright.report`.

`fail_fast=True` stops at the first failed error-severity rule.

## In a pipeline

The `validate` transform takes `rules`, a `contract` (a path or a contract
document), or both, and a `mode`:

* `fail` (default): pass the table through unchanged and raise according
  to `fail_on`.
* `annotate`: add a boolean `_valid` column and an `_errors` list column
  naming the row-level rules each row failed.
* `filter`: drop rows that fail a row-level rule at or above `filter_on`
  severity. Dropped rows are kept for quarantine. Table-level failures,
  such as row counts or freshness, still raise.

```toml
[[steps]]
id = "checked"
transform = "validate"
input = "orders"
mode = "filter"
rules = [
  { type = "not_null", column = "customer_id" },
  { type = "range", column = "amount", min = 0 },
]
```

## Data contracts

A contract describes what a dataset promises: its schema, per-field
constraints, extra rules and a service level. Contracts are TOML or JSON
files; see `examples/orders/contracts/orders.contract.toml`.

```toml
dataset = "orders"
version = "1.0.0"
owner = "sales-data"

[schema]
strict = true          # extra columns are an error

[[fields]]
name = "order_id"
type = "int"
nullable = false
unique = true

[[fields]]
name = "status"
type = "string"
allowed = ["paid", "pending", "cancelled", "refunded"]

[sla]
min_rows = 1
freshness = "1d"
freshness_column = "ordered_at"

[[rules]]
type = "expression"
expression = "status != 'refunded' or amount > 0"
severity = "warning"
```

Field constraints are `nullable`, `required`, `unique`, `min`, `max`,
`exclusive_min`, `exclusive_max`, `allowed` (or `enum`), `pattern`,
`min_length`, `max_length`, `severity` and `checks` (a list of extra rules
for that column). The `sla` table accepts `freshness`, `freshness_column`,
`min_rows`, `max_rows` and `severity`.

```python
from pipewright.validate import Contract

contract = Contract.load("examples/orders/contracts/orders.contract.toml")
report = contract.validate(orders)          # 11 rules for the example
clean = contract.conform(orders)            # cast columns to the contract types
```

### Comparing versions

`diff_contracts(old, new)` lists what changed between two versions of a
contract, marks breaking changes (a column removed, a constraint
tightened) and suggests a semantic-version bump. `is_compatible(old, new)`
is true when nothing breaking changed. `ContractDiff.to_text()` prints the
changes, one per line, with breaking ones marked `!`.

## Profiling and suggestions

`profile_table` computes per-column statistics: counts, nulls, distinct
values, min and max, mean and standard deviation, quantiles, string
lengths, top values and detected patterns.

```python
from pipewright.validate import profile_table, suggest_for_table, draft_contract

profile = profile_table(orders)
amount = profile.column("amount")
amount.null_ratio, amount.distinct_ratio, amount.quantile(0.5)

suite = suggest_for_table(orders)                 # rules that hold today
contract = draft_contract(profile, "orders")      # a first contract to edit
print(contract.to_toml())
```

Suggestions are a starting point: they describe the data you have, not
the data you should have, so review them before relying on them.

## Drift and anomalies

* `compare_tables(reference, current)` returns a `DriftReport` with schema
  changes (added, removed and retyped columns) and, per column, shifts in
  distinct counts and means plus a population stability index (PSI) over
  categories or numeric bins. Numeric columns also get a two-sample
  Kolmogorov–Smirnov test. `DriftThresholds` sets the levels that count as
  drift.
* The `anomaly` rule compares a metric, such as the row count or a
  column's mean, with its history (`MetricHistory`) using z-scores or the
  interquartile range, so a sudden drop in volume fails the run.
