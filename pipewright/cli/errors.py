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


def exit_code_for(exc: BaseException) -> ExitCode:
    """Exit status for ``exc``, chosen by the most specific known base class."""
    for klass in type(exc).__mro__:
        code = EXIT_CODES.get(klass)
        if code is not None:
            return code
    return ExitCode.INTERNAL


def caret_pointer(exc: ExpressionError) -> str:
    """The source line of an expression error with a caret (or ``^~~``) under the problem.

    Returns an empty string when the error carries no source or position.
    """
    pointer = exc.pointer()
    if not pointer:
        return ""
    line, caret = pointer.split("\n", 1)
    end = getattr(exc, "end", None)
    if isinstance(end, int) and exc.position is not None and end - exc.position > 1:
        room = len(line) - (len(caret) - 1)
        caret += "~" * (max(1, min(end - exc.position, room)) - 1)
    return f"{line}\n{caret}"


def _describe_detail(value: Any) -> str:
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [str(v) for v in value]
        shown = ", ".join(items[:_MAX_LISTED])
        return shown + (f", ... ({len(items) - _MAX_LISTED} more)" if len(items) > _MAX_LISTED else "")
    if isinstance(value, Mapping):
        return ", ".join(f"{k}={v!r}" for k, v in value.items())
    return repr(value) if isinstance(value, str) else str(value)


def format_error(exc: BaseException, *, color: bool = False, verbose: bool = False) -> str:
    """Render ``exc`` for a terminal.

    The first line is ``error: <message>``.  Expression and SQL errors add
    the source line with a caret, errors with a ``hint`` detail add a
    ``hint:`` line and, with ``verbose``, every other detail is listed.
    Unexpected exceptions are labelled ``internal error`` with their type.
    """
    if isinstance(exc, PipewrightError):
        label, message = "error", exc.message
    elif isinstance(exc, KeyboardInterrupt):
        label, message = "interrupted", "stopped by the user"
    elif isinstance(exc, OSError) and exc.filename is not None:
        label, message = "error", f"{exc.strerror or exc}: {exc.filename}"
    else:
        label, message = "internal error", f"{type(exc).__name__}: {exc}"
    lines = [f"{style(label + ':', 'red', bold=True, enabled=color)} {message}"]
    if isinstance(exc, ExpressionError):
        pointer = caret_pointer(exc)
        if pointer:
            source_line, caret = pointer.split("\n", 1)
            lines.append("  " + source_line)
            lines.append("  " + style(caret, "red", enabled=color))
    if isinstance(exc, PipewrightError):
        hint = exc.details.get("hint")
        if hint:
            lines.append(f"{style('hint:', 'cyan', enabled=color)} {hint}")
        if verbose:
            for key, value in sorted(exc.details.items()):
                if key not in _REDUNDANT_DETAILS:
                    lines.append(f"  {key}: {_describe_detail(value)}")
            if isinstance(exc, NotFoundError) and exc.available:
                lines.append(f"  available: {_describe_detail(exc.available)}")
    return "\n".join(lines)


def error_payload(exc: BaseException) -> dict[str, Any]:
    """JSON document describing ``exc`` for ``--json`` output."""
    if isinstance(exc, PipewrightError):
        payload = exc.to_dict()
        if isinstance(exc, ExpressionError) and exc.source is not None:
            payload["source"] = exc.source
    else:
        payload = {"code": "internal_error", "message": str(exc), "type": type(exc).__name__}
    payload["exit_code"] = int(exit_code_for(exc))
    return {"error": payload}
