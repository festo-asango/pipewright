# Contributing to pipewright

## Development setup

```bash
python -m venv .venv
. .venv/bin/activate
make install
make test
```

pipewright has no runtime dependencies. Please keep it that way: new features
must use only the Python standard library. `pytest` and `pytest-cov` are the
only development dependencies.

## Layout

See [docs/architecture.md](docs/architecture.md) for the package map and the
contracts between subsystems. In short:

* `pipewright/core` holds the data model and shared infrastructure. Other
  packages may depend on it; it depends on nothing else.
* Components (sources, sinks, transforms, rules, functions, renderers) are
  registered by name in the registries in `pipewright/core/registry.py`.
* Each package's `__init__.py` declares its components lazily with
  `declare_components` and re-exports names with `lazy_exports`. When you add
  a component, add its name to the declaration as well; the consistency test
  in `tests/core/test_lazy.py` fails otherwise.

## Workflow

1. Branch from `main` using `<area>/<short-description>`, e.g.
   `transforms/rolling-windows`.
2. Keep pull requests focused (roughly 200-800 lines) and prefix titles with
   the area: `io: add fixed-width sink`.
3. Add tests under `tests/<area>/` for behaviour you add or change.
4. Run `make test` before opening the pull request.
5. Pull requests are merged with merge commits so the branch history stays
   visible.

## Style

* Type hints on public functions and classes.
* Docstrings explaining behaviour and edge cases, not restating the code.
* Raise subclasses of `pipewright.core.errors.PipewrightError` with messages
  that name the offending column, option or step.
