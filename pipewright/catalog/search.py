"""Dataset search with a small query language.

``sales "monthly report" tag:finance -tag:deprecated owner:ana format:csv``

* bare words and quoted phrases must each match the name, description or a
  tag (case-insensitive substring match on name and description)
* ``name:x`` matches the name only
* ``tag:x`` requires a tag, ``-tag:x`` excludes it
* ``owner:x`` and ``format:x`` filter exactly
* ``-word`` excludes datasets whose name or description contains ``word``

Results are ranked: exact name matches first, then name prefixes, name
substrings, tag matches and finally description matches.
"""

from __future__ import annotations

import dataclasses
import shlex
from typing import Any

from ..core.errors import CatalogError, suggest
from .datasets import DatasetStore, normalize_tag
from .models import DatasetRecord

_KEYS = ("tag", "owner", "format", "name")
_ESCAPE = "\\"


@dataclasses.dataclass(frozen=True)
class SearchQuery:
    """Parsed search criteria."""

    terms: tuple[str, ...] = ()
    name_terms: tuple[str, ...] = ()
    exclude_terms: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    exclude_tags: tuple[str, ...] = ()
    owner: str | None = None
    format: str | None = None

    @classmethod
    def parse(cls, text: str) -> "SearchQuery":
        try:
            tokens = shlex.split(text)
        except ValueError as exc:
            raise CatalogError(f"invalid search query {text!r}: {exc}", details={"query": text}) from exc
        values: dict[str, Any] = {
            "terms": [], "name_terms": [], "exclude_terms": [], "tags": [], "exclude_tags": [], "owner": None, "format": None,
        }
        for token in tokens:
            negated = token.startswith("-") and len(token) > 1
            body = token[1:] if negated else token
            key, sep, value = body.partition(":")
            if sep and key.lower() in _KEYS:
                cls._apply(values, key.lower(), value, negated, text)
            elif sep and key.isalpha() and value:
                hint = suggest(key.lower(), _KEYS)
                message = f"unknown search field {key!r}"
                if hint:
                    message += f"; did you mean {hint!r}?"
                raise CatalogError(message, details={"query": text})
            elif negated:
                values["exclude_terms"].append(body.lower())
            elif body:
                values["terms"].append(body.lower())
        return cls(**{k: tuple(v) if isinstance(v, list) else v for k, v in values.items()})

    @staticmethod
    def _apply(values: dict[str, Any], key: str, value: str, negated: bool, text: str) -> None:
        if not value:
            raise CatalogError(f"search field {key!r} needs a value", details={"query": text})
        if key == "tag":
            values["exclude_tags" if negated else "tags"].append(normalize_tag(value))
            return
        if negated:
            raise CatalogError(f"search field {key!r} cannot be negated", details={"query": text})
        if key == "name":
            values["name_terms"].append(value.lower())
        else:
            values[key] = value
