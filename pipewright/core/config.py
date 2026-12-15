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
