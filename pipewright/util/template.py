"""A small logic-less template engine in the spirit of Mustache.

Syntax:

``{{ name }}``
    Insert a value, HTML-escaped by default.  Dotted names (``user.name``,
    ``items.0``) walk mappings, attributes and list indexes; ``{{ . }}`` is
    the current item.
``{{{ name }}}`` / ``{{& name }}``
    Insert without escaping.
``{{ name | upper }}``, ``{{ price | number:2 }}``, ``{{ x | default:"n/a" | upper }}``
    Pipe values through filters; arguments are literals or names.
``{{# section }}...{{/ section }}``
    Repeat for each item of a list, render once with a mapping or object
    pushed onto the context, or render once if the value is truthy.  Inside
    loops ``@index`` (0-based), ``@number`` (1-based), ``@first`` and
    ``@last`` are available.
``{{^ section }}...{{/ section }}``
    Render only if the value is missing, falsy or an empty list.
``{{! comment }}``
    Ignored.

Section and comment tags that stand alone on a line remove that
line from the output, so templates can be laid out readably.  Templates are
compiled once and rendered many times; errors carry line and column
numbers.
"""

from __future__ import annotations

import bisect
import dataclasses
import functools
import html
import json
import re
from typing import Any, Callable, Mapping, Sequence

from .errors import TemplateError
from .inflect import plural_phrase, pluralize
from .numbers import format_number, format_percent, humanize_bytes
from .text import slugify, truncate

__all__ = ["DEFAULT_FILTERS", "Template", "render"]

_MISSING = object()
_PATH_RE = re.compile(r"^(?:\.|@[a-z]+|[A-Za-z_][\w-]*(?:\.[\w-]+)*)$")
_ARG_RE = re.compile(
    r"""\s*(?:
        "(?P<dq>(?:[^"\\]|\\.)*)"
      | '(?P<sq>(?:[^'\\]|\\.)*)'
      | (?P<num>-?\d+(?:\.\d+)?)
      | (?P<const>true|false|null|none)\b
      | (?P<path>\.|@[a-z]+|[A-Za-z_][\w-]*(?:\.[\w-]+)*)
    )\s*(?P<sep>,|$)""",
    re.VERBOSE,
)
_STANDALONE = frozenset({"section", "inverted", "close", "comment"})
_SIGILS = {"#": "section", "^": "inverted", "/": "close", "!": "comment", "&": "raw"}


def _f_default(value: Any, fallback: Any = "") -> Any:
    return fallback if value is None or value == "" else value
