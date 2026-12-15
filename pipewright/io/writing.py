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


@contextlib.contextmanager
def open_binary_output(
    path: Path,
    *,
    mode: WriteMode = WriteMode.OVERWRITE,
    compression: str | None = "infer",
    atomic: bool = True,
    member_name: str | None = None,
    compresslevel: int | None = None,
    fsync: bool = False,
) -> Iterator[BinaryIO]:
    """Open ``path`` for binary output honouring mode, compression and atomicity.

    In append mode the data is added at the end of the existing file; for
    gzip, bz2 and xz this produces a multi-member stream that every reader
    decompresses transparently.  Zip archives cannot be appended to.
    """
    codec = resolve_compression(path, compression, sniff=mode is WriteMode.APPEND)
    member = member_name or (path.with_suffix("").name if codec != NONE else path.name)
    if mode is WriteMode.APPEND:
        if codec == ZIP and path.exists():
            raise ConnectorError(f"cannot append to zip archive {path}", details={"path": str(path)})
        with open(path, "ab") as raw:
            writer = wrap_binary_writer(raw, codec, member_name=member, level=compresslevel)
            try:
                yield writer
            finally:
                writer.close()
            if fsync:
                raw.flush()
                os.fsync(raw.fileno())
        return
    if atomic:
        with atomic_file(path, fsync=fsync) as raw:
            writer = wrap_binary_writer(raw, codec, member_name=member, level=compresslevel)
            try:
                yield writer
            finally:
                writer.close()
        return
    with open(path, "wb") as raw:
        writer = wrap_binary_writer(raw, codec, member_name=member, level=compresslevel)
        try:
            yield writer
        finally:
            writer.close()


@contextlib.contextmanager
def open_text_output(
    path: Path,
    *,
    mode: WriteMode = WriteMode.OVERWRITE,
    encoding: str = "utf-8",
    errors: str = "strict",
    bom: bool = False,
    newline: str | None = "",
    compression: str | None = "infer",
    atomic: bool = True,
    member_name: str | None = None,
    compresslevel: int | None = None,
    fsync: bool = False,
) -> Iterator[TextIO]:
    """Text counterpart of :func:`open_binary_output`.

    ``newline=""`` writes line endings exactly as given (what the csv module
    expects); ``None`` translates ``\\n`` to the platform separator.
    """
    validate_errors(errors)
    appending = will_append(path, mode)
    codec_name = writer_encoding(encoding, bom=bom, appending=appending)
    with open_binary_output(
        path,
        mode=mode,
        compression=compression,
        atomic=atomic,
        member_name=member_name,
        compresslevel=compresslevel,
        fsync=fsync,
    ) as binary:
        text = io.TextIOWrapper(binary, encoding=codec_name, errors=errors, newline=newline, write_through=False)
        try:
            yield text
            text.flush()
        finally:
            # Detach so that the binary writer is finalised by its own context.
            with contextlib.suppress(ValueError):
                text.detach()


def write_text_file(path: Path, text: str, *, encoding: str = "utf-8", atomic: bool = True) -> int:
    """Write a small text file in one go; returns the number of bytes written."""
    with open_text_output(path, encoding=encoding, atomic=atomic, compression=NONE) as handle:
        handle.write(text)
    return path.stat().st_size
