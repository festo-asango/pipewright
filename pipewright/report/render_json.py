"""JSON renderer: a structured, lossless-as-possible dump of a report.

The output wraps :meth:`Report.to_dict` in an envelope with a format tag
and version so consumers (the HTTP API, dashboards) can detect it.  Values
JSON cannot represent natively are converted: dates and times to ISO 8601
strings, durations to seconds, decimals to strings (so no precision is
lost), bytes to hex and non-finite floats to ``null``.  :func:`load_report`
reverses the dump.
"""

from __future__ import annotations

import base64
import datetime as _dt
import decimal
import json
import math
from typing import Any, Mapping

from ..core.errors import ConfigError
from ..core.registry import RENDERERS
from .base import Renderer
from .colfmt import format_rows, header_labels
from .document import Report, TableBlock

FORMAT_TAG = "pipewright.report"
FORMAT_VERSION = 1
BYTES_ENCODINGS = ("hex", "base64")
