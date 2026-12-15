"""Job stores: where job definitions and their runtime state live.

:class:`MemoryJobStore` keeps everything in process; :class:`JsonFileJobStore`
persists to a single JSON document written atomically (temporary file plus
``os.replace``) so a crash never leaves a half-written file behind.
"""

from __future__ import annotations

import abc
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from ..core.errors import DuplicateError, NotFoundError, PipewrightError, SchedulerError
from .jobs import Job, JobState

FILE_FORMAT = "pipewright-jobs"
FILE_VERSION = 1
