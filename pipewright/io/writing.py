"""Atomic file output with compression and encoding.

Overwrites go to a temporary file in the target directory that is renamed
over the target only after everything was written, so readers never observe
a half-written file and a failed write leaves the previous version intact.
Appends write in place (a rename cannot append).
"""

from __future__ import annotations

import contextlib
import io
import os
import secrets
from pathlib import Path
from typing import BinaryIO, Iterator, TextIO

from ..core.errors import ConnectorError
from .compression import NONE, ZIP, resolve_compression, wrap_binary_writer
from .encoding import validate_errors, writer_encoding
from .paths import WriteMode, will_append

_TEMP_ATTEMPTS = 16


def _create_temp(target: Path) -> tuple[int, Path]:
    """Create an exclusive temporary file next to ``target``.

    ``os.open`` with mode ``0o666`` lets the process umask decide the final
    permissions, unlike :func:`tempfile.mkstemp` which always uses ``0o600``.
    """
    for _ in range(_TEMP_ATTEMPTS):
        candidate = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
        except FileExistsError:
            continue
        return fd, candidate
    raise ConnectorError(f"could not create a temporary file next to {target}", details={"path": str(target)})


@contextlib.contextmanager
def atomic_file(target: Path, *, fsync: bool = False) -> Iterator[BinaryIO]:
    """Yield a binary handle whose content replaces ``target`` on success.

    An existing target keeps its permission bits.  On any exception the
    temporary file is removed and ``target`` is left untouched.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = _create_temp(target)
    handle = os.fdopen(fd, "wb")
    try:
        yield handle
        handle.flush()
        if fsync:
            os.fsync(handle.fileno())
        handle.close()
        if target.exists():
            os.chmod(temp, target.stat().st_mode & 0o7777)
        os.replace(temp, target)
    except BaseException:
        handle.close()
        with contextlib.suppress(OSError):
            temp.unlink()
        raise
