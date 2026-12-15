# Command line

Installing pipewright adds a `pipewright` command; `python -m pipewright`
does the same. `pipewright COMMAND --help` describes every option.

## Projects

```bash
pipewright init demo          # pipewright.toml, pipelines/example.toml, data/sample.csv
cd demo
pipewright run example
```

Commands look for the nearest `pipewright.toml` in the current directory
or its parents. Its `[settings]` table sets the home directory (catalog,
checkpoints, caches and schedules, default `.pipewright`), the pipelines
directory, logging and worker counts. `--config FILE` picks another file,
and `PIPEWRIGHT_*` environment variables override single settings.

Global options, accepted before or after the command:

| Option | Effect |
|--------|--------|
| `--json` | machine-readable output |
| `--log-level LEVEL`, `--log-format text\|json` | logging on standard error |
| `--no-color` | plain output |
| `--config FILE` | settings file |

## Running pipelines

```bash
pipewright plan orders                      # levels, skipped steps, parameters
pipewright run orders -p min_amount=50      # run with a parameter
pipewright run orders --select +enriched    # a step and everything upstream
pipewright run orders --executor threaded --workers 8
pipewright run orders --resume latest       # continue the last failed run
pipewright run orders --show-output sorted  # print a step's output table
```

A pipeline argument is a file path or the name of a file in the pipelines
directory. Selectors are the same as in [pipelines](pipelines.md#selecting-steps):
an id, `+id` (with upstream steps), `id+` (with downstream steps),
`tag:x` and `kind:sink`. Runs are recorded in the catalog unless
`--no-catalog` is given; `--no-cache` ignores cached step outputs.

## Working with data files

Every command that reads data accepts a file, a glob, a directory or a
URL. The format comes from the extension; `--from FORMAT` overrides it and
`-I KEY=VALUE` passes source options (`-O` for sink options).

```bash
pipewright head data/orders.csv -n 3
pipewright schema data/customers.csv
pipewright profile data/orders.csv
pipewright convert data/orders.csv out/orders.jsonl --columns order_id,amount
pipewright diff old.csv new.csv --key order_id --exit-code
```

### SQL

```bash
pipewright query "SELECT region, count(*) AS n FROM customers GROUP BY region" \
    -t customers=data/customers.csv
pipewright query @queries.sql -t orders=data/orders.csv -t customers=data/customers.csv --format csv
```

`-t NAME=PATH` binds a table name to a file; names not bound this way are
looked up in the catalog. `--explain` prints the query plan instead of
running it, and `--format` chooses text, markdown, json, jsonl, csv or tsv.

### Expressions

```bash
pipewright expr "upper(name) || '!'" --set name=ada      # ADA!
pipewright expr "amount * 2" --check                     # type and columns only
```

### Validation

```bash
pipewright validate data/orders.csv --contract contracts/orders.contract.toml
pipewright validate data/orders.csv --rules rules.toml --fail-on warning --format markdown
```

The exit status is 1 when the [validation](validation.md) policy fails, so
the command can gate a CI job.
