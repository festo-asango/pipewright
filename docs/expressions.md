# Expressions

Expressions are small formulas evaluated against one row at a time. They are
used by `filter` and `derive` transforms, `case_when` rules, expression
validation rules and step conditions in pipeline files.

```python
from pipewright.expr import compile_expr, evaluate

is_big = compile_expr("status == 'paid' and amount >= 100")
is_big({"status": "paid", "amount": 250})      # True

evaluate("upper(name) || '!'", {"name": "ada"})  # 'ADA!'
```

`compile_expr` parses, type checks (against a `Schema` if you pass one),
optimises and compiles the expression to Python closures once; the result can
be called for many rows. `CompiledExpr.columns` lists the referenced columns
and `CompiledExpr.output_type` the inferred result type.

## Syntax

| Construct              | Examples                                                   |
|------------------------|------------------------------------------------------------|
| Literals               | `42`, `3.5`, `1e-3`, `'text'`, `"text"`, `true`, `null`     |
| Typed literals         | `date '2024-01-31'`, `timestamp '2024-01-31 10:00'`, `interval '5 minutes'` |
| Columns                | `amount`, `` `order date` ``, `address.city`, `tags[0]`, `attrs['k']` |
| Arithmetic             | `+ - * / %`, unary `-`, string concatenation `||`          |
| Comparison             | `= == != <> < <= > >=`                                     |
| Logic                  | `and`, `or`, `not`                                         |
| Membership and ranges  | `x in (1, 2)`, `x not in (...)`, `x between 1 and 5`       |
| Patterns               | `name like 'A%'`, `name ilike '%son'`, `code ~ '^[A-Z]{3}$'` |
| Null tests             | `x is null`, `x is not null`, `flag is true`               |
| Conditionals           | `case when x > 0 then 'pos' else 'neg' end`, `case x when 1 then 'one' end` |
| Casts                  | `cast(x as int)`                                           |
| Lists                  | `[1, 2, 3]`                                                |
| Function calls         | `round(amount, 2)`, `coalesce(a, b, 0)`                    |

Keywords are case-insensitive.

## Null semantics

Expressions follow SQL:

* Arithmetic and comparisons with `null` yield `null` (`null + 1` is `null`).
* `and`, `or` and `not` use three-valued logic: `null and false` is `false`,
  `null and true` is `null`, `not null` is `null`.
* Division or modulo by zero yields `null` instead of raising.
* Filters keep a row only when the condition is `true`; `null` counts as not
  matching.

## Functions

There are 134 built-in functions in seven groups: strings, numbers,
dates and times, conditionals, conversions, collections (lists, maps and
JSON) and hashing. The [component reference](reference.md#expression-functions-134)
lists each one with its signature.

Functions are registered in `pipewright.core.registry.FUNCTIONS`, so plugins
can add their own; the SQL engine resolves unknown function names there too.
Each function declares its argument and return types, which the type checker
uses to report errors such as `abs('x')` or `upper(1, 2, 3)` before any row
is evaluated, and whether it is deterministic, which the optimiser uses for
constant folding.

## Errors

Syntax and type errors raise `ExpressionError`, which carries the source
text, the position of the problem and, where possible, a hint.
`ExpressionError.pointer()` returns the text with a caret under that position:

```
>>> try:
...     compile_expr("amount * * 2")
... except ExpressionError as e:
...     print(e)
...     print(e.pointer())
unexpected '*' (hint="'*' needs an operand on its left", position=9)
amount * * 2
         ^
```

## Analysis helpers

`pipewright.expr` also exposes `parse` / `to_source` (round-trip between
text and syntax trees), `referenced_columns`, `type_check`, `validate`,
`split_conjuncts` and `rename_columns`, which the SQL planner and the
pipeline validator use.
