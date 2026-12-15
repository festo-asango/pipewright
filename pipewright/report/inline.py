"""Inline markup used inside paragraphs, list items and callouts.

The syntax is a small, predictable subset of Markdown:

* ``**strong**`` and ``*emphasis*`` / ``_emphasis_``
* ```code``` (use a longer backtick run, ````a ` b````, to include backticks)
* ``[label](https://example.com)`` links
* ``\\`` escapes the next character

Unmatched markers are kept as literal text, so arbitrary user data never
fails to parse.  :func:`escape_inline` makes a string safe to embed.
"""

from __future__ import annotations

import dataclasses
from typing import Callable
from urllib.parse import urlsplit

SPAN_KINDS = ("text", "em", "strong", "code", "link")
SAFE_SCHEMES = ("http", "https", "mailto", "")
_SPECIAL = "\\`*_["
