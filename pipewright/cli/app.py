"""Per-invocation state of the command-line interface.

:class:`CliApp` resolves settings (the explicit ``--config`` file, else the
``pipewright.toml`` of the enclosing project), sets up logging and output,
and opens the catalog and the job store lazily so commands that do not need
them never touch the disk.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from ..core import log
from ..core.config import Settings
from ..core.errors import NotFoundError
from .output import Output

if TYPE_CHECKING:
    from ..catalog import Catalog
    from ..scheduler import JsonFileJobStore

PROJECT_FILE = "pipewright.toml"
JOBS_FILE = "schedules.json"
PIPELINE_SUFFIXES = (".toml", ".json")


def find_project_file(start: Path) -> Path | None:
    """The nearest ``pipewright.toml`` in ``start`` or one of its parents."""
    current = start.resolve()
    for directory in (current, *current.parents):
        candidate = directory / PROJECT_FILE
        if candidate.is_file():
            return candidate
    return None


def load_settings(config: str | os.PathLike[str] | None, *, cwd: Path | None = None, env: Mapping[str, str] | None = None, **overrides: Any) -> tuple[Settings, Path | None]:
    """Load settings and return them with the config file actually used.

    Without an explicit file the project file is looked up from ``cwd``.
    A relative ``home`` in a config file is taken relative to that file, so
    ``home = ".pipewright"`` keeps catalog and caches inside the project
    whichever subdirectory the command runs from.
    """
    cwd = cwd or Path.cwd()
    path = Path(config).expanduser() if config else find_project_file(cwd)
    clean = {key: value for key, value in overrides.items() if value is not None}
    settings = Settings.load(path, env=env, **clean)
    if path is not None and not settings.home.is_absolute() and "home" not in clean:
        settings = settings.updated({"home": (path.resolve().parent / settings.home)})
    return settings, (path.resolve() if path is not None else None)


@dataclasses.dataclass
class CliApp:
    """Settings, output and lazily opened services for one CLI invocation."""

    settings: Settings
    output: Output
    config_path: Path | None = None
    cwd: Path = dataclasses.field(default_factory=Path.cwd)
    verbose: bool = False
    #: The top-level parser of this invocation (used to generate completion scripts).
    parser: argparse.ArgumentParser | None = dataclasses.field(default=None, repr=False)
    _catalog: "Catalog | None" = dataclasses.field(default=None, repr=False)

    @classmethod
    def create(
        cls,
        *,
        config: str | None = None,
        json_mode: bool = False,
        no_color: bool = False,
        log_level: str | None = None,
        log_format: str | None = None,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> "CliApp":
        """Build the application state from the global command-line options."""
        cwd = cwd or Path.cwd()
        settings, path = load_settings(config, cwd=cwd, env=env, log_level=log_level, log_format=log_format)
        color: bool | None = False if (no_color or not settings.color) else None
        output = Output(json_mode=json_mode, color=color)
        return cls(settings=settings, output=output, config_path=path, cwd=cwd, verbose=settings.log_level.upper() == "DEBUG")

    def configure_logging(self) -> None:
        """Send ``pipewright`` log records to standard error in the configured format."""
        log.configure(self.settings.log_level, self.settings.log_format, stream=self.output.stderr, color=self.output.error_color)

    # Project layout

    @property
    def project_dir(self) -> Path:
        """Directory of the config file in use, else the working directory."""
        return self.config_path.parent if self.config_path is not None else self.cwd

    @property
    def pipelines_dir(self) -> Path:
        """Where pipeline files are looked up by name (setting ``pipelines_dir``)."""
        configured = Path(str(self.settings.extra.get("pipelines_dir", "pipelines"))).expanduser()
        return configured if configured.is_absolute() else self.project_dir / configured

    def list_pipelines(self) -> list[Path]:
        """Pipeline files in :attr:`pipelines_dir`, sorted by name."""
        directory = self.pipelines_dir
        if not directory.is_dir():
            return []
        return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in PIPELINE_SUFFIXES)

    def resolve_pipeline(self, reference: str) -> Path:
        """Find a pipeline file from a path or a name in :attr:`pipelines_dir`."""
        candidate = Path(reference).expanduser()
        if not candidate.is_absolute():
            candidate = self.cwd / candidate
        if candidate.is_file():
            return candidate
        for suffix in ("", *PIPELINE_SUFFIXES):
            named = self.pipelines_dir / f"{reference}{suffix}"
            if named.is_file():
                return named
        raise NotFoundError("pipeline", reference, [p.stem for p in self.list_pipelines()])

    # Services

    @property
    def catalog(self) -> "Catalog":
        """The metadata catalog (opened on first use)."""
        if self._catalog is None:
            from ..catalog import Catalog

            self.settings.home.mkdir(parents=True, exist_ok=True)
            self._catalog = Catalog(self.settings.catalog_file)
        return self._catalog

    @property
    def job_store_path(self) -> Path:
        return Path(str(self.settings.extra.get("jobs_file", self.settings.home / JOBS_FILE))).expanduser()

    def job_store(self) -> "JsonFileJobStore":
        """The persistent store of scheduled jobs."""
        from ..scheduler import JsonFileJobStore

        return JsonFileJobStore(self.job_store_path)

    def close(self) -> None:
        if self._catalog is not None:
            self._catalog.close()
            self._catalog = None
