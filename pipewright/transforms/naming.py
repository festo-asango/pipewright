"""Column naming helpers: case styles, de-duplication and prefixes.

``split_words`` understands snake_case, kebab-case, camelCase, PascalCase,
acronyms (``HTTPServer`` -> ``http``, ``server``) and digit boundaries, so
every case style can be converted to every other one.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Iterable

from ..core.errors import TransformError

_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z0-9])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_SEPARATORS_RE = re.compile(r"[\s_\-./:]+")
