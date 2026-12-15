"""Parse and load ``.env`` files.

The accepted syntax follows the conventions shared by Docker Compose,
``python-dotenv`` and most shells:

* ``KEY=value`` lines, optionally prefixed with ``export``; blank lines and
  ``#`` comments are ignored;
* unquoted values are trimmed and an inline comment starts at `` #``;
* ``'single quoted'`` values are literal;
* ``"double quoted"`` values support ``\\n \\t \\r \\" \\\\ \\$`` escapes, may
  span several lines and are expanded;
* ``${VAR}``, ``$VAR``, ``${VAR:-default}``, ``${VAR-default}`` and
  ``${VAR:?message}`` reference earlier keys in the file first, then the
  process environment.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Mapping, MutableMapping

from .errors import EnvFileError

__all__ = ["find_env_file", "load_env", "parse_env"]

_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_REFERENCE_RE = re.compile(
    r"\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<op>:?[-?])(?P<arg>[^}]*))?\}|(?P<bare>[A-Za-z_][A-Za-z0-9_]*))"
)
# An escaped dollar is parked as NUL during expansion so it is never treated as a reference.
_LITERAL_DOLLAR = "\0"
_DOUBLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "$": _LITERAL_DOLLAR}


def _expand(value: str, resolved: Mapping[str, str], environ: Mapping[str, str], *, line: int, origin: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group("braced") or match.group("bare")
        current = resolved[name] if name in resolved else environ.get(name)
        op = match.group("op")
        if op is None:
            return current or ""
        empty_counts = op.startswith(":")
        unset = current is None or (empty_counts and current == "")
        if op.endswith("-"):
            return _expand(match.group("arg"), resolved, environ, line=line, origin=origin) if unset else current  # type: ignore[return-value]
        if unset:
            message = match.group("arg") or f"variable {name!r} is required"
            raise EnvFileError(f"{name}: {message}", line=line, origin=origin)
        return current  # type: ignore[return-value]

    return _REFERENCE_RE.sub(replace, value)


def _parse_double_quoted(text: str, start: int, line: int, origin: str) -> tuple[str, int]:
    """Return the raw (escape-processed, unexpanded) value and the index after the closing quote."""
    out: list[str] = []
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            out.append(_DOUBLE_ESCAPES.get(nxt, "\\" + nxt))
            i += 2
            continue
        if ch == '"':
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    raise EnvFileError("unterminated double-quoted value", line=line, origin=origin)


def parse_env(text: str, *, environ: Mapping[str, str] | None = None, expand: bool = True, origin: str = "<string>") -> dict[str, str]:
    """Parse ``.env`` content into an ordered dictionary of strings.

    ``environ`` (default: ``os.environ``) supplies values for references to
    keys not defined earlier in the file.  With ``expand=False`` references
    are kept verbatim.  Later duplicate keys override earlier ones.
    """
    env = os.environ if environ is None else environ
    result: dict[str, str] = {}
    pos = 0
    line = 1
    length = len(text)
    while pos < length:
        line_end = text.find("\n", pos)
        if line_end == -1:
            line_end = length
        raw_line = text[pos:line_end]
        stripped = raw_line.strip()
        start_line = line
        if not stripped or stripped.startswith("#"):
            pos = line_end + 1
            line += 1
            continue
        body = stripped
        if body.startswith("export ") or body.startswith("export\t"):
            body = body[7:].lstrip()
        key_match = _KEY_RE.match(body)
        if key_match is None:
            raise EnvFileError(f"invalid line {stripped!r}; expected KEY=value", line=line, origin=origin)
        key = key_match.group(0)
        rest = body[key_match.end() :].lstrip()
        if not rest.startswith("="):
            raise EnvFileError(f"missing '=' after key {key!r}", line=line, origin=origin)
        rest = rest[1:].lstrip()
        offset = pos + raw_line.find(body) + (len(body) - len(rest))
        if rest[:1] in ("'", '"'):
            if rest[0] == '"':
                value, after = _parse_double_quoted(text, offset + 1, line, origin)
                if expand:
                    value = _expand(value, result, env, line=start_line, origin=origin)
                value = value.replace(_LITERAL_DOLLAR, "$")
            else:
                after = text.find("'", offset + 1) + 1
                if not after:
                    raise EnvFileError("unterminated single-quoted value", line=line, origin=origin)
                value = text[offset + 1 : after - 1]
            line += text.count("\n", offset, after)
            trailing_end = text.find("\n", after)
            trailing_end = length if trailing_end == -1 else trailing_end
            _check_trailing(text[after:trailing_end], line, origin)
            pos = trailing_end + 1
            line += 1
        else:
            value = re.split(r"\s+#", rest, maxsplit=1)[0].strip().replace("\\$", _LITERAL_DOLLAR)
            if expand:
                value = _expand(value, result, env, line=line, origin=origin)
            value = value.replace(_LITERAL_DOLLAR, "$")
            pos = line_end + 1
            line += 1
        result[key] = value
    return result


def _check_trailing(trailing: str, line: int, origin: str) -> None:
    trailing = trailing.strip()
    if trailing and not trailing.startswith("#"):
        raise EnvFileError(f"unexpected text after closing quote: {trailing!r}", line=line, origin=origin)


def find_env_file(start: str | os.PathLike[str] = ".", name: str = ".env", *, max_levels: int = 32) -> Path | None:
    """Search ``start`` and its parents for ``name``; returns the first match or ``None``."""
    current = Path(start).resolve()
    if current.is_file():
        current = current.parent
    for _ in range(max_levels):
        candidate = current / name
        if candidate.is_file():
            return candidate
        if current.parent == current:
            return None
        current = current.parent
    return None


def load_env(path: str | os.PathLike[str] | None = None, *, override: bool = False, environ: MutableMapping[str, str] | None = None,
             missing_ok: bool = True, expand: bool = True) -> dict[str, str]:
    """Read a ``.env`` file into ``environ`` (default ``os.environ``).

    Without ``path`` the nearest ``.env`` in the current directory or its
    parents is used.  Existing variables are kept unless ``override`` is
    true.  Returns the variables that were actually set.
    """
    target = os.environ if environ is None else environ
    file_path = Path(path) if path is not None else find_env_file()
    if file_path is None or not file_path.is_file():
        if missing_ok:
            return {}
        raise EnvFileError("environment file not found", origin=str(file_path or ".env"))
    values = parse_env(file_path.read_text(encoding="utf-8"), environ=target, expand=expand, origin=str(file_path))
    applied: dict[str, str] = {}
    for key, value in values.items():
        if override or key not in target:
            target[key] = value
            applied[key] = value
    return applied
