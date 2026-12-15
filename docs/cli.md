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

## Components

```bash
pipewright components                    # everything, grouped by kind
pipewright components transform --filter join
pipewright components function round     # one component with its options
```

Listing reads the registries' declarations, so it does not import every
component module; asking for one component (or `--details`) loads it.

## Catalog

```bash
pipewright catalog datasets list
pipewright catalog datasets register orders --location data/orders.csv --infer-schema --tag sales
pipewright catalog runs list
pipewright catalog runs show RUN_ID
pipewright catalog lineage by_region --upstream --format dot
```

Each pipeline step's output is recorded as a dataset named after the step,
with lineage edges to the steps it read from.

## Scheduling

```bash
pipewright schedule add orders "0 6 * * mon-fri" --timezone Europe/Berlin
pipewright schedule add refresh "every 15m" --catch-up run_once
pipewright schedule list
pipewright schedule next
pipewright schedule run-due          # run what is due now and exit (for cron)
pipewright schedule daemon           # keep running in the foreground
```

Schedules are cron expressions, intervals (`every 15m`) or one-off times
(`once at 2027-01-04 09:00`). `--catch-up` decides what happens to fire
times missed while nothing was running: `skip`, `run_once` or `run_all`.

## HTTP API and dashboard

```bash
pipewright serve --port 8750 --token "$PIPEWRIGHT_TOKEN"
```

The server binds to `127.0.0.1` by default and serves a dashboard at `/`
and a JSON API under `/api`: pipelines (with their plan and a Mermaid
diagram), runs (`POST /api/pipelines/{name}/runs` starts one), datasets
and lineage, components, schedules, `POST /api/query`, `POST /api/validate`
and a server-sent event stream at `/api/events`. With a token, every API
request needs `Authorization: Bearer TOKEN`. `--max-runs` limits how many
runs execute at the same time.

## Shell completion

```bash
pipewright completion bash > ~/.local/share/bash-completion/completions/pipewright
pipewright completion zsh > "${fpath[1]}/_pipewright"
```

## Exit status

| Code | Meaning |
|------|---------|
| 0 | success |
| 1 | a check failed (validation, `diff --exit-code`) |
| 2 | usage error |
| 3 | configuration error |
| 4 | not found |
| 5 | data error |
| 6 | expression or SQL error |
| 7 | pipeline failure |
| 8 | catalog or scheduler error |
| 70 | internal error |
| 130 | interrupted |
