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
