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
