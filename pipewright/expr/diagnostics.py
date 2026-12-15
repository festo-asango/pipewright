"""Error construction and rendering for expression diagnostics.

Every stage reports problems as :class:`~pipewright.core.errors.ExpressionError`
carrying the full source text and a character offset.  The helpers here add
line/column information, an optional hint and render a caret pointer such as::

    price * * 2
            ^
"""

from __future__ import annotations

from typing import Any, Iterable

from ..core.errors import ExpressionError, suggest
