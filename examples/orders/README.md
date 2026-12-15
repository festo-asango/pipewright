# Orders example

A small end-to-end pipeline over two CSV files:

| File                              | Contents                                  |
|-----------------------------------|-------------------------------------------|
| `data/orders.csv`                 | 20 orders: id, customer, time, status, amount, currency |
| `data/customers.csv`              | 10 customers with their name, region and signup date |
| `pipeline.toml`                   | the pipeline described below               |
| `contracts/orders.contract.toml`  | a data contract for the raw orders         |
| `queries.sql`                     | a similar revenue summary written as SQL   |

## The pipeline

```
orders ──> paid ──> checked ──┐
                              ├──> enriched ──> by_region ──> sorted ──> write_summary
customers ────────────────────┘        └──────────────────────────────> write_orders
```

1. `orders` and `customers` read the CSV files; column types are inferred.
2. `paid` keeps paid orders at or above the `min_amount` parameter.
3. `checked` validates the result and stops the run if a rule fails.
4. `enriched` left-joins the customers on `customer_id`.
5. `by_region` counts orders and sums and averages revenue per region,
   and `sorted` orders the regions by revenue.
6. Two sinks write `out/revenue_by_region.csv` and `out/paid_orders.jsonl`.

## Running it

From the repository root:

```python
from pipewright.pipeline import run_pipeline

result = run_pipeline("examples/orders/pipeline.toml",
                      params={"min_amount": 50, "out_dir": "out"})
print(result.status)
```

Relative paths in the file, including `out_dir`, are resolved against the
folder that holds `pipeline.toml`, so the output lands in
`examples/orders/out/` (ignored by git).

## Checking the contract

```python
from pipewright.io import read_table
from pipewright.validate import Contract

orders = read_table("examples/orders/data/orders.csv")
report = Contract.load("examples/orders/contracts/orders.contract.toml").validate(orders)
print(report.to_text())
```

## Querying with SQL

```python
from pipewright.io import read_table
from pipewright.sql import query

tables = {
    "orders": read_table("examples/orders/data/orders.csv"),
    "customers": read_table("examples/orders/data/customers.csv"),
}
print(query(open("examples/orders/queries.sql").read(), tables=tables).pretty())
```
