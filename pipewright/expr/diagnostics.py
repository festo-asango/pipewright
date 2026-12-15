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


def line_and_column(source: str, position: int) -> tuple[int, int]:
    """Return the 1-based ``(line, column)`` of ``position`` in ``source``."""
    position = max(0, min(position, len(source)))
    line = source.count("\n", 0, position) + 1
    line_start = source.rfind("\n", 0, position) + 1
    return line, position - line_start + 1


def make_error(
    message: str,
    source: str | None,
    position: int | None,
    *,
    hint: str | None = None,
    end: int | None = None,
    **details: Any,
) -> ExpressionError:
    """Build an :class:`ExpressionError` with location details.

    ``details`` always receives the 0-based ``position``; multi-line sources
    additionally get ``line`` and ``column``.  ``end`` marks the end of the
    offending span so :func:`render` can underline more than one character.
    """
    merged: dict[str, Any] = dict(details)
    if source is not None and position is not None and "\n" in source:
        line, column = line_and_column(source, position)
        merged["line"] = line
        merged["column"] = column
    if hint:
        merged["hint"] = hint
    error = ExpressionError(message, source=source, position=position, details=merged)
    error.end = end  # type: ignore[attr-defined]
    return error


def did_you_mean(name: str, candidates: Iterable[str]) -> str | None:
    """Return a ``did you mean ...?`` hint for a misspelt name, if any."""
    best = suggest(name, candidates)
    return f"did you mean {best!r}?" if best and best != name else None


def render(error: ExpressionError) -> str:
    """Render ``error`` as a message followed by the source line and a caret.

    Spans longer than one character (when the error carries ``end``) are
    underlined with ``^~~~``.
    """
    lines = [error.message]
    pointer = error.pointer()
    if pointer:
        end = getattr(error, "end", None)
        if end is not None and error.position is not None and end - error.position > 1:
            source_line, caret = pointer.split("\n", 1)
            available = len(source_line) - (len(caret) - 1)
            width = max(1, min(end - error.position, available))
            caret = caret + "~" * (width - 1)
            pointer = f"{source_line}\n{caret}"
        lines.extend("  " + part for part in pointer.split("\n"))
    hint = error.details.get("hint")
    if hint:
        lines.append(f"hint: {hint}")
    return "\n".join(lines)


def locate(error: ExpressionError, source: str | None, position: int | None, end: int | None = None) -> ExpressionError:
    """Give a position to an error raised without one (e.g. by a runtime helper).

    Errors that already carry a position are returned unchanged, so the
    innermost failing sub-expression wins.
    """
    if error.position is not None or position is None or position < 0:
        return error
    located = make_error(error.message, source, position, end=end if end is not None and end >= 0 else None)
    for key, value in error.details.items():
        located.details.setdefault(key, value)
    return located
