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
