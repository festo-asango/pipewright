"""Progress bars and spinners for long-running command-line work.

Interactive terminals are redrawn in place; redirected output (logs, CI) gets
a plain line at every 10% step and only the start and end of a spinner.
"""

from __future__ import annotations

import itertools
import sys
import threading
import time
from typing import IO, Any, Callable, Iterable, Iterator, TypeVar

from ..core.errors import ConfigError
from .numbers import compact_number, format_duration
from .terminal import Style, pad, supports_color, terminal_width, truncate_visible, visible_width

__all__ = ["ProgressBar", "Spinner", "track"]

T = TypeVar("T")

SPINNER_FRAMES = {"dots": "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "line": "-\\|/", "arc": "◜◠◝◞◡◟"}


def _isatty(stream: IO[str]) -> bool:
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except ValueError:  # closed stream
        return False
