"""Loading pipelines from TOML or JSON files and writing them back.

A pipeline file looks like this::

    name = "orders"
    extends = "base.toml"              # optional, relative to this file

    [params]
    date = { type = "date", required = true }
    env = { type = "string", default = "dev", choices = ["dev", "prod"] }
    limit = 100                        # shorthand: default with inferred type

    [settings]
    retry = { max_attempts = 3, backoff = "exponential", delay = "1s" }

    [defaults.source]                  # options for every source step
    encoding = "utf-8"

    [[steps]]
    id = "raw"
    source = "csv"                     # shorthand for kind = "source", type = "csv"
    path = "data/${param.date}.csv"    # any other key is a component option

    [[steps]]
    id = "paid"
    kind = "transform"
    type = "filter"
    input = "raw"
    where = "status == 'paid'"
    when = "env == 'prod'"

Environment variables (``${HOME}``, ``${VAR:-default}``) are expanded at
load time; ``${param.NAME}`` placeholders stay in place until a run supplies
parameter values.  Options whose names clash with step settings go into an
explicit ``options`` table.

With ``extends`` the base file is loaded first.  Parameters, defaults,
settings and metadata merge recursively; a step with an existing id merges
into the inherited step (``replace = true`` replaces it instead), new steps
are appended, and ``remove_steps`` drops inherited ones.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from ..core.config import deep_merge, interpolate, load_file, loads
from ..core.errors import ConfigError, PipewrightError, suggest
from .model import Pipeline
from .step import Step, StepKind
from .validation import validate_pipeline

TOP_LEVEL_KEYS = ("name", "description", "extends", "params", "defaults", "settings", "metadata", "steps", "remove_steps")
STEP_KEYS = (
    "id",
    "kind",
    "type",
    "input",
    "inputs",
    "options",
    "retry",
    "timeout",
    "cache",
    "condition",
    "when",
    "tags",
    "description",
    "enabled",
    "replace",
)
KIND_KEYS = tuple(k.value for k in StepKind)
_CANONICAL_STEP_KEYS = ("id", "kind", "type", "inputs", "options", "retry", "timeout", "cache", "condition", "tags", "description", "enabled")


def _where(origin: str) -> str:
    return f" in {origin}" if origin and not origin.startswith("<") else ""


def normalize_step_entry(entry: Any, index: int, origin: str = "<dict>", *, partial: bool = False) -> dict[str, Any]:
    """Turn one ``[[steps]]`` table into canonical form.

    Resolves the ``source = "csv"`` shorthand, the ``input``/``when``
    aliases and inline options.  The result only contains keys understood by
    :meth:`Step.from_dict` (plus ``replace`` when present).  ``partial``
    entries (overrides in a file that ``extends`` another) may omit the kind.
    """
    if not isinstance(entry, Mapping):
        raise ConfigError(f"steps[{index}]{_where(origin)} must be a table", details={"origin": origin, "index": index})
    if "id" not in entry:
        raise ConfigError(f"steps[{index}]{_where(origin)} is missing 'id'", details={"origin": origin, "index": index})
    step_id = entry["id"]
    label = f"step {step_id!r}{_where(origin)}"
    details = {"origin": origin, "step": step_id}
    data = dict(entry)
    result: dict[str, Any] = {"id": step_id}

    if "kind" in data:
        result["kind"] = data.pop("kind")
        if "type" in data:
            result["type"] = data.pop("type")
    else:
        shorthands = [k for k in KIND_KEYS if k in data]
        if len(shorthands) > 1:
            raise ConfigError(
                f"{label}: ambiguous kind, both {shorthands[0]!r} and {shorthands[1]!r} are given",
                details={**details, "option": "kind"},
            )
        if not shorthands and partial:
            kind = None
        elif not shorthands:
            raise ConfigError(
                f"{label} is missing 'kind' (or a shorthand such as source = \"csv\")", details={**details, "option": "kind"}
            )
        else:
            kind = shorthands[0]
        if kind is not None:
            result["kind"] = kind
            result["type"] = data.pop(kind)
            if "type" in data:
                raise ConfigError(
                    f"{label}: give the type either as {kind!r} or 'type', not both", details={**details, "option": "type"}
                )
            if not isinstance(result["type"], str):
                raise ConfigError(f"{label}: {kind!r} must name a component type", details={**details, "option": kind})
        elif "type" in data:
            result["type"] = data.pop("type")

    for alias, canonical in (("input", "inputs"), ("when", "condition")):
        if alias in data:
            if canonical in data:
                raise ConfigError(
                    f"{label}: use either {alias!r} or {canonical!r}, not both", details={**details, "option": alias}
                )
            data[canonical] = data.pop(alias)
    if isinstance(data.get("condition"), bool):
        data["condition"] = "true" if data["condition"] else "false"

    options = data.pop("options", {})
    if not isinstance(options, Mapping):
        raise ConfigError(f"{label}: 'options' must be a table", details={**details, "option": "options"})
    options = dict(options)
    for key in list(data):
        if key in _CANONICAL_STEP_KEYS or key == "replace":
            result[key] = data.pop(key)
    for key, value in data.items():
        if key in options:
            raise ConfigError(
                f"{label}: option {key!r} is given both inline and in the options table", details={**details, "option": key}
            )
        options[key] = value
    if options:
        result["options"] = options
    return result


def _merge_steps(base: list[dict[str, Any]], child: list[dict[str, Any]], remove: Any, origin: str) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {entry["id"]: entry for entry in base}
    if isinstance(remove, str):
        remove = [remove]
    if not isinstance(remove, list):
        raise ConfigError(f"remove_steps{_where(origin)} must be a list of step ids", details={"origin": origin})
    for step_id in remove:
        if step_id not in merged:
            hint = suggest(str(step_id), merged)
            message = f"remove_steps{_where(origin)} names unknown inherited step {step_id!r}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise ConfigError(message, details={"origin": origin, "step": step_id})
        del merged[step_id]
    for entry in child:
        entry = dict(entry)
        replace = bool(entry.pop("replace", False))
        current = merged.get(entry["id"])
        if current is None or replace:
            merged[entry["id"]] = entry
        else:
            merged[entry["id"]] = deep_merge(current, entry)
    return list(merged.values())


def merge_configs(base: Mapping[str, Any], child: Mapping[str, Any], *, origin: str = "<dict>") -> dict[str, Any]:
    """Apply ``child`` on top of an inherited ``base`` configuration (both normalised)."""
    result = dict(base)
    for key in ("name", "description"):
        if key in child:
            result[key] = child[key]
    for key in ("params", "defaults", "settings", "metadata"):
        if key in child:
            result[key] = deep_merge(base.get(key, {}), child[key])
    result["steps"] = _merge_steps(list(base.get("steps", [])), list(child.get("steps", [])), child.get("remove_steps", []), origin)
    return result


def normalize_config(data: Mapping[str, Any], *, origin: str = "<dict>") -> dict[str, Any]:
    """Check top-level keys and normalise every step table."""
    if not isinstance(data, Mapping):
        raise ConfigError(f"pipeline definition{_where(origin)} must be a table", details={"origin": origin})
    for key in data:
        if key not in TOP_LEVEL_KEYS:
            hint = suggest(key, TOP_LEVEL_KEYS)
            message = f"unknown top-level key {key!r}{_where(origin)}"
            if hint:
                message += f"; did you mean {hint!r}?"
            raise ConfigError(message, details={"origin": origin, "option": key})
    result = dict(data)
    steps = data.get("steps", [])
    if not isinstance(steps, list):
        raise ConfigError(f"'steps'{_where(origin)} must be an array of tables ([[steps]])", details={"origin": origin})
    partial = bool(data.get("extends"))
    result["steps"] = [normalize_step_entry(entry, i, origin, partial=partial) for i, entry in enumerate(steps)]
    ids = [entry["id"] for entry in result["steps"]]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ConfigError(f"step id {duplicates[0]!r} is defined twice{_where(origin)}", details={"origin": origin, "step": duplicates[0]})
    for key in ("params", "defaults", "settings", "metadata"):
        if key in result and not isinstance(result[key], Mapping):
            raise ConfigError(f"'{key}'{_where(origin)} must be a table", details={"origin": origin, "option": key})
    return result


def read_config(path: str | os.PathLike[str], *, env: Mapping[str, str] | None = None, _chain: tuple[Path, ...] = ()) -> dict[str, Any]:
    """Load a pipeline file, resolve ``extends`` and return the merged normalised dictionary."""
    resolved = Path(path).resolve()
    if resolved in _chain:
        chain = " -> ".join(p.name for p in (*_chain, resolved))
        raise ConfigError(f"circular extends: {chain}", details={"path": str(resolved)})
    raw = interpolate(load_file(resolved), env)
    return _apply_extends(raw, origin=str(resolved), base_dir=resolved.parent, env=env, chain=(*_chain, resolved))


def _apply_extends(raw: Mapping[str, Any], *, origin: str, base_dir: Path, env: Mapping[str, str] | None, chain: tuple[Path, ...]) -> dict[str, Any]:
    data = normalize_config(raw, origin=origin)
    extends = data.pop("extends", None)
    if extends is None:
        if data.pop("remove_steps", None):
            raise ConfigError(f"'remove_steps'{_where(origin)} requires 'extends'", details={"origin": origin})
        return data
    parents = [extends] if isinstance(extends, str) else extends
    if not isinstance(parents, list) or not all(isinstance(p, str) for p in parents):
        raise ConfigError(f"'extends'{_where(origin)} must be a path or a list of paths", details={"origin": origin})
    base: dict[str, Any] = {}
    for parent in parents:
        parent_path = Path(parent).expanduser()
        if not parent_path.is_absolute():
            parent_path = base_dir / parent_path
        inherited = read_config(parent_path, env=env, _chain=chain)
        base = merge_configs(base, inherited, origin=origin) if base else inherited
    merged = merge_configs(base, data, origin=origin)
    merged.pop("remove_steps", None)
    return merged


def pipeline_from_dict(data: Mapping[str, Any], *, origin: str = "<dict>", normalized: bool = False) -> Pipeline:
    """Build a :class:`Pipeline` from a (possibly non-normalised) configuration dictionary."""
    config = dict(data) if normalized else normalize_config(data, origin=origin)
    if config.get("extends"):
        raise ConfigError("'extends' is only supported by load_pipeline() and loads_pipeline()", details={"origin": origin})
    if config.get("remove_steps"):
        raise ConfigError(f"'remove_steps'{_where(origin)} requires 'extends'", details={"origin": origin})
    if "name" not in config:
        raise ConfigError(f"pipeline definition{_where(origin)} is missing 'name'", details={"origin": origin})
    steps: list[Step] = []
    for entry in config.get("steps", []):
        entry = {k: v for k, v in entry.items() if k != "replace"}
        if "kind" not in entry:
            raise ConfigError(
                f"step {entry.get('id')!r}{_where(origin)} is missing 'kind' and does not override an inherited step",
                details={"origin": origin, "step": entry.get("id"), "option": "kind"},
            )
        try:
            steps.append(Step.from_dict(entry))
        except ConfigError as exc:
            if origin and not origin.startswith("<"):
                exc.details.setdefault("origin", origin)
            raise
    try:
        pipeline = Pipeline(
            config["name"],
            config.get("description", ""),
            params=config.get("params"),
            defaults=config.get("defaults"),
            settings=config.get("settings"),
            metadata=config.get("metadata"),
            steps=steps,
        )
    except ConfigError as exc:
        exc.details.setdefault("origin", origin)
        raise
    if origin and not origin.startswith("<"):
        pipeline.source_path = origin
    return pipeline


def load_pipeline(
    path: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
    validate: bool = True,
    check_components: bool = True,
) -> Pipeline:
    """Load and (by default) validate a pipeline file.

    Validation errors raise :class:`ConfigError` (or :class:`CycleError`)
    naming the step and option; ``check_components=False`` skips checks
    against registered component classes.
    """
    config = read_config(path, env=env)
    origin = str(Path(path).resolve())
    pipeline = pipeline_from_dict(config, origin=origin, normalized=True)
    if validate:
        _validate(pipeline, check_components, origin)
    return pipeline


def loads_pipeline(
    text: str,
    fmt: str = "toml",
    *,
    base_dir: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    validate: bool = True,
    check_components: bool = True,
) -> Pipeline:
    """Parse pipeline text; ``base_dir`` anchors relative ``extends`` paths."""
    raw = interpolate(loads(text, fmt=fmt), env)
    directory = Path(base_dir) if base_dir is not None else Path.cwd()
    config = _apply_extends(raw, origin="<string>", base_dir=directory, env=env, chain=())
    pipeline = pipeline_from_dict(config, origin="<string>", normalized=True)
    if validate:
        _validate(pipeline, check_components, "<string>")
    return pipeline


def _validate(pipeline: Pipeline, check_components: bool, origin: str) -> None:
    report = validate_pipeline(pipeline, check_components=check_components)
    try:
        report.raise_for_errors()
    except PipewrightError as exc:
        if not origin.startswith("<"):
            exc.details.setdefault("origin", origin)
        raise


def dump_pipeline(pipeline: Pipeline, *, inline_options: bool = True) -> dict[str, Any]:
    """Configuration dictionary that :func:`pipeline_from_dict` reads back.

    With ``inline_options`` component options sit directly in each step
    table, except names that clash with step settings.
    """
    data = pipeline.to_dict()
    steps = []
    for entry in data["steps"]:
        entry = dict(entry)
        if "inputs" in entry and isinstance(entry["inputs"], str):
            entry["input"] = entry.pop("inputs")
        if inline_options and "options" in entry:
            options = entry.pop("options")
            kept = {k: v for k, v in options.items() if k in STEP_KEYS or k in KIND_KEYS}
            for key, value in options.items():
                if key not in kept:
                    entry[key] = value
            if kept:
                entry["options"] = kept
        steps.append(entry)
    data["steps"] = steps
    return data


def dumps_pipeline(pipeline: Pipeline, fmt: str = "toml") -> str:
    """Serialise ``pipeline`` as TOML or JSON text."""
    data = dump_pipeline(pipeline)
    fmt = fmt.lower()
    if fmt == "json":
        return json.dumps(data, indent=2, default=_json_default) + "\n"
    if fmt == "toml":
        return toml_dumps(data)
    raise ConfigError(f"unsupported pipeline format {fmt!r}; use 'toml' or 'json'")


def save_pipeline(pipeline: Pipeline, path: str | os.PathLike[str]) -> Path:
    """Write ``pipeline`` to ``path``; the suffix selects TOML or JSON."""
    target = Path(path)
    fmt = target.suffix.lstrip(".").lower() or "toml"
    target.write_text(dumps_pipeline(pipeline, fmt), encoding="utf-8")
    return target


def _json_default(value: Any) -> Any:
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    return str(value)


_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(key: str) -> str:
    return key if _BARE_KEY_RE.match(key) else json.dumps(key, ensure_ascii=False)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value != value:
            return "nan"
        if isinstance(value, float) and value in (float("inf"), float("-inf")):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, Mapping):
        items = [f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in value.items() if v is not None]
        return "{" + ", ".join(items) + "}" if items else "{}"
    if value is None:
        raise ConfigError("TOML cannot represent null values inside arrays")
    return json.dumps(str(value), ensure_ascii=False)


def toml_dumps(data: Mapping[str, Any]) -> str:
    """Write a pipeline-shaped dictionary as TOML.

    Top-level scalars come first, then tables (a table whose values are all
    tables becomes ``[outer.inner]`` sections), then ``[[steps]]``-style
    arrays of tables.  Deeper nesting uses inline tables.
    """
    lines: list[str] = []
    tables: list[tuple[str, Mapping[str, Any]]] = []
    arrays: list[tuple[str, list[Mapping[str, Any]]]] = []
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, Mapping):
            tables.append((key, value))
        elif isinstance(value, list) and value and all(isinstance(v, Mapping) for v in value):
            arrays.append((key, value))
        else:
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    for key, table in tables:
        if table and all(isinstance(v, Mapping) for v in table.values()):
            for inner, sub in table.items():
                lines.extend(["", f"[{_toml_key(key)}.{_toml_key(str(inner))}]"])
                lines.extend(f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in sub.items() if v is not None)
        else:
            lines.extend(["", f"[{_toml_key(key)}]"])
            lines.extend(f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in table.items() if v is not None)
    for key, items in arrays:
        for item in items:
            lines.extend(["", f"[[{_toml_key(key)}]]"])
            lines.extend(f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in item.items() if v is not None)
    return "\n".join(lines).lstrip("\n") + "\n"
