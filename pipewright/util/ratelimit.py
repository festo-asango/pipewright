"""Thread-safe rate limiters with injectable clocks.

:class:`TokenBucket` allows bursts up to ``capacity`` and refills at ``rate``
tokens per second; :class:`SlidingWindowLimiter` allows at most ``limit``
events in any ``window`` seconds.  :func:`rate_limited` wraps a function.
"""

from __future__ import annotations

import abc
import collections
import functools
import threading
import time
from typing import Any, Callable

from ..core.errors import ConfigError
from .errors import RateLimitExceeded

__all__ = ["Limiter", "SlidingWindowLimiter", "TokenBucket", "rate_limited"]
