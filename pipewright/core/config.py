"""Settings and configuration file loading.

Configuration files may be TOML (``.toml``) or JSON (``.json``).  String
values support ``${VAR}`` / ``${VAR:-default}`` environment interpolation and
``${param.NAME}`` run-parameter interpolation (resolved later by the
pipeline loader).
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any, Mapping

from .errors import ConfigError

ENV_PREFIX = "PIPEWRIGHT_"
_VAR_RE = re.compile(r"\$\{(?P<name>[A-Za-z_][A-Za-z0-9_.]*)(?::-(?P<default>[^}]*))?\}")


def load_file(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Parse a TOML or JSON file into a dictionary."""
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"configuration file not found: {path}", details={"path": str(path)})
    text = path.read_text(encoding="utf-8")
    return loads(text, fmt=path.suffix.lstrip(".") or "toml", origin=str(path))


def loads(text: str, *, fmt: str = "toml", origin: str = "<string>") -> dict[str, Any]:
    fmt = fmt.lower()
    try:
        if fmt == "toml":
            return tomllib.loads(text)
        if fmt == "json":
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ConfigError("top-level JSON configuration must be an object", details={"origin": origin})
            return data
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {origin}: {exc}", details={"origin": origin}) from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"invalid JSON in {origin}: {exc.msg}", details={"origin": origin, "line": exc.lineno, "column": exc.colno}
        ) from exc
    raise ConfigError(f"unsupported configuration format {fmt!r}", details={"origin": origin})


def interpolate(value: Any, env: Mapping[str, str] | None = None, *, params: Mapping[str, Any] | None = None, strict: bool = False) -> Any:
    """Recursively expand ``${VAR}`` references in strings.

    ``${param.X}`` placeholders are substituted only when ``params`` is
    given; otherwise they are left intact for a later pass.
    """
    env = os.environ if env is None else env

    def replace(match: re.Match[str]) -> str:
        name = match.group("name")
        default = match.group("default")
        if name.startswith("param."):
            if params is None:
                return match.group(0)
            key = name[6:]
            if key in params:
                return str(params[key])
        elif name in env:
            return env[name]
        if default is not None:
            return default
        if strict:
            raise ConfigError(f"undefined variable {name!r}", details={"variable": name})
        return match.group(0)

    if isinstance(value, str):
        # A string that is exactly one parameter reference keeps the param's type.
        whole = _VAR_RE.fullmatch(value)
        if whole and params is not None and whole.group("name").startswith("param."):
            key = whole.group("name")[6:]
            if key in params:
                return params[key]
        return _VAR_RE.sub(replace, value)
    if isinstance(value, dict):
        return {k: interpolate(v, env, params=params, strict=strict) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env, params=params, strict=strict) for v in value]
    return value


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Merge ``override`` into ``base`` recursively (dicts merge, others replace)."""
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), Mapping):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def get_path(data: Mapping[str, Any], dotted: str, default: Any = None) -> Any:
    """Look up ``a.b.c`` in nested dictionaries."""
    node: Any = data
    for part in dotted.split("."):
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return default
    return node


def _coerce_env(raw: str, current: Any) -> Any:
    if isinstance(current, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, Path):
        return Path(raw).expanduser()
    return raw


def default_home() -> Path:
    return Path(os.environ.get(ENV_PREFIX + "HOME", Path.home() / ".pipewright")).expanduser()


@dataclasses.dataclass
class Settings:
    """Process-wide settings.

    Resolution order (later wins): defaults, ``$PIPEWRIGHT_HOME/config.toml``,
    an explicit config file, ``PIPEWRIGHT_*`` environment variables, then
    keyword overrides.
    """

    home: Path = dataclasses.field(default_factory=default_home)
    catalog_path: Path | None = None
    log_level: str = "INFO"
    log_format: str = "text"
    max_workers: int = 4
    default_batch_size: int = 10_000
    color: bool = True
    timezone: str = "UTC"
    server_host: str = "127.0.0.1"
    server_port: int = 8765
    plugin_paths: list[str] = dataclasses.field(default_factory=list)
    extra: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def catalog_file(self) -> Path:
        return self.catalog_path or (self.home / "catalog.sqlite3")

    @property
    def runs_dir(self) -> Path:
        return self.home / "runs"

    @property
    def cache_dir(self) -> Path:
        return self.home / "cache"

    @classmethod
    def load(
        cls,
        path: str | os.PathLike[str] | None = None,
        *,
        env: Mapping[str, str] | None = None,
        **overrides: Any,
    ) -> "Settings":
        env = os.environ if env is None else env
        settings = cls()
        home_file = settings.home / "config.toml"
        if home_file.exists():
            settings = settings.updated(load_file(home_file).get("settings", {}))
        if path is not None:
            settings = settings.updated(load_file(path).get("settings", {}))
        env_values: dict[str, Any] = {}
        for f in dataclasses.fields(cls):
            key = ENV_PREFIX + f.name.upper()
            if key in env and f.name not in ("extra", "plugin_paths"):
                env_values[f.name] = _coerce_env(env[key], getattr(settings, f.name))
        if ENV_PREFIX + "PLUGIN_PATHS" in env:
            env_values["plugin_paths"] = [p for p in env[ENV_PREFIX + "PLUGIN_PATHS"].split(os.pathsep) if p]
        settings = settings.updated(env_values)
        return settings.updated(overrides)

    def updated(self, values: Mapping[str, Any]) -> "Settings":
        known = {f.name for f in dataclasses.fields(self)}
        clean: dict[str, Any] = {}
        extra = dict(self.extra)
        for key, value in values.items():
            if key in known:
                if key in ("home", "catalog_path") and value is not None:
                    value = Path(value).expanduser()
                clean[key] = value
            else:
                extra[key] = value
        clean["extra"] = extra
        result = dataclasses.replace(self, **clean)
        result.validate()
        return result

    def validate(self) -> None:
        if self.max_workers < 1:
            raise ConfigError("max_workers must be at least 1", details={"max_workers": self.max_workers})
        if self.default_batch_size < 1:
            raise ConfigError("default_batch_size must be positive")
        if self.log_level.upper() not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ConfigError(f"invalid log level {self.log_level!r}")
        if self.log_format not in ("text", "json"):
            raise ConfigError(f"invalid log format {self.log_format!r}")
        if not 0 < self.server_port < 65536:
            raise ConfigError(f"invalid server port {self.server_port}")

    def to_dict(self) -> dict[str, Any]:
        data = dataclasses.asdict(self)
        for key, value in list(data.items()):
            if isinstance(value, Path):
                data[key] = str(value)
        return data

    def ensure_dirs(self) -> None:
        for directory in (self.home, self.runs_dir, self.cache_dir):
            directory.mkdir(parents=True, exist_ok=True)
