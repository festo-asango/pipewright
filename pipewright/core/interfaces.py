"""Abstract base classes every pluggable component implements.

These contracts are intentionally small.  Concrete implementations live in
``pipewright.io`` (sources and sinks), ``pipewright.transforms`` and
``pipewright.validate``; the pipeline runner only depends on what is defined
here.
"""

from __future__ import annotations

import abc
import dataclasses
import inspect
from typing import Any, ClassVar, Iterator, Mapping

from .errors import ConfigError
from .schema import Schema
from .table import Table
