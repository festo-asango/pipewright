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
