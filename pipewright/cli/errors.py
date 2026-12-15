"""Exit codes and error rendering for the command-line interface.

Every failure the CLI reports goes through :func:`exit_code_for` and
:func:`format_error`, so all commands behave the same way: a
:class:`~pipewright.core.errors.PipewrightError` becomes a one-line message,
expressions and SQL get the offending line with a caret under the error
position, hints are shown on their own line, and the process exits with a
documented status.
"""

from __future__ import annotations

import enum
from typing import Any, Mapping

from ..core.errors import (
    Cancelled,
    CatalogError,
    ConfigError,
    ConnectorError,
    DuplicateError,
    ExpressionError,
    NotFoundError,
    PipelineError,
    PipewrightError,
    PluginError,
    SchedulerError,
    SchemaError,
    ValidationFailed,
)
from ..util.terminal import style


class ExitCode(enum.IntEnum):
    """Process exit statuses of the ``pipewright`` command."""

    OK = 0
    #: A check did not pass: validation errors, a failed run, differences found.
    FAILURE = 1
    #: Invalid command line (argparse uses the same status).
    USAGE = 2
    #: Configuration files, parameters, plugins or conflicting definitions.
    CONFIG = 3
    #: Unknown dataset, pipeline, job, component or file.
    NOT_FOUND = 4
    #: Data that cannot be read, written or does not fit its schema.
    DATA = 5
    #: Expressions and SQL that do not parse, type check or evaluate.
    EXPRESSION = 6
    #: Invalid pipeline definitions and failing steps.
    PIPELINE = 7
    #: The catalog or the scheduler could not do their job.
    SERVICE = 8
    #: An unexpected exception (``EX_SOFTWARE``).
    INTERNAL = 70
    #: Interrupted with Ctrl-C or cancelled.
    INTERRUPTED = 130


class UsageError(PipewrightError):
    """A command was invoked with options that do not make sense together."""

    code = "usage_error"


#: Exception classes and their exit codes; the most specific class in the
#: exception's MRO wins, so subclasses may override their parent's status.
EXIT_CODES: dict[type[BaseException], ExitCode] = {
    ValidationFailed: ExitCode.FAILURE,
    UsageError: ExitCode.USAGE,
    ConfigError: ExitCode.CONFIG,
    PluginError: ExitCode.CONFIG,
    DuplicateError: ExitCode.CONFIG,
    NotFoundError: ExitCode.NOT_FOUND,
    FileNotFoundError: ExitCode.NOT_FOUND,
    SchemaError: ExitCode.DATA,
    ConnectorError: ExitCode.DATA,
    OSError: ExitCode.DATA,
    ExpressionError: ExitCode.EXPRESSION,
    PipelineError: ExitCode.PIPELINE,
    CatalogError: ExitCode.SERVICE,
    SchedulerError: ExitCode.SERVICE,
    Cancelled: ExitCode.INTERRUPTED,
    KeyboardInterrupt: ExitCode.INTERRUPTED,
    PipewrightError: ExitCode.FAILURE,
}

#: Detail keys that are already part of the message and not worth repeating.
_REDUNDANT_DETAILS = frozenset({"position", "hint", "line", "column", "kind", "name"})
_MAX_LISTED = 12
