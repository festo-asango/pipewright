"""Transparent compression for file connectors.

The codec is chosen from the file extension (``.gz``, ``.bz2``, ``.xz``,
``.zip``), from an explicit option, or by sniffing the first bytes of an
existing file.  Zip archives are supported when they contain a single data
member (or when the member is named explicitly).
"""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import zipfile
from pathlib import Path
from typing import IO, Any, BinaryIO

from ..core.errors import ConfigError, ConnectorError

NONE = "none"
GZIP = "gzip"
BZ2 = "bz2"
XZ = "xz"
ZIP = "zip"

#: Every supported codec name.
COMPRESSIONS: tuple[str, ...] = (NONE, GZIP, BZ2, XZ, ZIP)

_EXTENSIONS: dict[str, str] = {
    ".gz": GZIP,
    ".gzip": GZIP,
    ".bz2": BZ2,
    ".bz": BZ2,
    ".xz": XZ,
    ".lzma": XZ,
    ".zip": ZIP,
}

_SUFFIXES: dict[str, str] = {GZIP: ".gz", BZ2: ".bz2", XZ: ".xz", ZIP: ".zip", NONE: ""}

_ALIASES: dict[str, str] = {
    "none": NONE,
    "": NONE,
    "uncompressed": NONE,
    "gz": GZIP,
    "gzip": GZIP,
    "bz2": BZ2,
    "bzip2": BZ2,
    "xz": XZ,
    "lzma": XZ,
    "zip": ZIP,
}

_INFER = frozenset({"infer", "auto", "detect"})

_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x1f\x8b", GZIP),
    (b"BZh", BZ2),
    (b"\xfd7zXZ\x00", XZ),
    (b"PK\x03\x04", ZIP),
)


def normalize_compression(name: str | None) -> str | None:
    """Canonical codec name, or ``None`` meaning "infer from the path".

    Raises :class:`ConfigError` for unknown names.
    """
    if name is None:
        return None
    key = str(name).strip().lower()
    if key in _INFER:
        return None
    try:
        return _ALIASES[key]
    except KeyError:
        allowed = ", ".join(COMPRESSIONS)
        raise ConfigError(f"unknown compression {name!r}; expected infer or one of {allowed}") from None


def compression_from_path(path: str | Path) -> str:
    """Codec implied by the last suffix of ``path`` (``none`` if not compressed)."""
    return _EXTENSIONS.get(Path(path).suffix.lower(), NONE)


def split_compression_suffix(path: str | Path) -> tuple[Path, str]:
    """Return ``(path without compression suffix, codec)``.

    ``data.csv.gz`` becomes ``(data.csv, "gzip")``; uncompressed paths are
    returned unchanged with ``"none"``.
    """
    path = Path(path)
    codec = compression_from_path(path)
    if codec == NONE:
        return path, NONE
    return path.with_suffix(""), codec


def compression_suffix(codec: str) -> str:
    """File suffix conventionally used for ``codec`` (empty for ``none``)."""
    return _SUFFIXES[normalize_compression(codec) or NONE]


def sniff_compression(prefix: bytes) -> str:
    """Identify a codec from magic bytes at the start of a file."""
    for magic, codec in _MAGIC:
        if prefix.startswith(magic):
            return codec
    return NONE


def sniff_file_compression(path: Path) -> str:
    """Read the first bytes of ``path`` and identify its codec."""
    try:
        with open(path, "rb") as handle:
            return sniff_compression(handle.read(8))
    except OSError:
        return NONE


def resolve_compression(path: str | Path, option: str | None = "infer", *, sniff: bool = True) -> str:
    """Decide the codec for ``path`` given a user option.

    With ``infer`` the extension decides; when the extension says nothing and
    ``sniff`` is true, an existing file's magic bytes are inspected so that
    compressed files without a telling extension still open correctly.
    """
    explicit = normalize_compression(option)
    if explicit is not None:
        return explicit
    codec = compression_from_path(path)
    if codec == NONE and sniff and Path(path).is_file():
        return sniff_file_compression(Path(path))
    return codec


def _zip_member_name(archive: zipfile.ZipFile, member: str | None, path: Path) -> str:
    names = [info.filename for info in archive.infolist() if not info.is_dir()]
    if member is not None:
        if member not in names:
            raise ConnectorError(
                f"member {member!r} not found in {path}", details={"path": str(path), "members": names}
            )
        return member
    data_names = [n for n in names if not Path(n).name.startswith((".", "_")) and not n.startswith("__MACOSX/")]
    if len(data_names) == 1:
        return data_names[0]
    if not data_names:
        raise ConnectorError(f"zip archive {path} contains no files", details={"path": str(path)})
    raise ConnectorError(
        f"zip archive {path} contains {len(data_names)} files; pass 'member' to choose one",
        details={"path": str(path), "members": data_names},
    )


def open_binary_reader(path: Path, codec: str, *, member: str | None = None) -> BinaryIO:
    """Open ``path`` for reading, decompressing on the fly.

    The returned stream supports ``peek`` for every codec, which the encoding
    detection relies on.
    """
    try:
        if codec == NONE:
            return open(path, "rb")
        if codec == GZIP:
            return gzip.open(path, "rb")  # type: ignore[return-value]
        if codec == BZ2:
            return bz2.open(path, "rb")  # type: ignore[return-value]
        if codec == XZ:
            return lzma.open(path, "rb")  # type: ignore[return-value]
        if codec == ZIP:
            archive = zipfile.ZipFile(path)
            try:
                name = _zip_member_name(archive, member, path)
                # The member keeps the underlying file open after the archive
                # object is closed; closing the member releases it.
                return archive.open(name)  # type: ignore[return-value]
            finally:
                archive.close()
    except FileNotFoundError:
        raise ConnectorError(f"file not found: {path}", details={"path": str(path)}) from None
    except (OSError, zipfile.BadZipFile, lzma.LZMAError) as exc:
        raise ConnectorError(f"cannot open {path} as {codec}: {exc}", details={"path": str(path)}) from exc
    raise ConfigError(f"unsupported compression {codec!r}")


class _FinishingWriter(io.BufferedIOBase):
    """Binary writer whose ``close`` finalises compression but keeps the raw file open.

    The caller owns the raw handle (typically a temporary file that is renamed
    into place afterwards) and closes it separately.  ``inner`` is either the
    raw handle itself (``close_inner=False``) or a compressor wrapping it;
    compressors built on a file object never close that object.
    """

    def __init__(self, inner: IO[bytes], *, close_inner: bool = True, closers: tuple[Any, ...] = ()) -> None:
        super().__init__()
        self._inner = inner
        self._close_inner = close_inner
        self._closers = closers

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:  # type: ignore[override]
        if self.closed:
            raise ValueError("write to closed stream")
        return self._inner.write(data)

    def flush(self) -> None:
        if not self.closed:
            self._inner.flush()

    def close(self) -> None:
        if self.closed:
            return
        # IOBase.close flushes first, so finish the inner stream afterwards.
        super().close()
        if self._close_inner:
            self._inner.close()
        else:
            self._inner.flush()
        for closer in self._closers:
            closer.close()


def wrap_binary_writer(raw: BinaryIO, codec: str, *, member_name: str = "data", level: int | None = None) -> BinaryIO:
    """Wrap an open binary handle so that writes are compressed with ``codec``.

    Closing the returned stream finishes the compressed stream (trailers,
    zip central directory) without closing ``raw``.
    """
    if codec == NONE:
        return _FinishingWriter(raw, close_inner=False)  # type: ignore[return-value]
    if codec == GZIP:
        # mtime=0 keeps output byte-for-byte reproducible.
        inner: Any = gzip.GzipFile(filename=member_name, fileobj=raw, mode="wb", compresslevel=9 if level is None else level, mtime=0)
        return _FinishingWriter(inner)  # type: ignore[return-value]
    if codec == BZ2:
        return _FinishingWriter(bz2.BZ2File(raw, "wb", compresslevel=9 if level is None else level))  # type: ignore[return-value]
    if codec == XZ:
        preset = None if level is None else level
        return _FinishingWriter(lzma.LZMAFile(raw, "wb", preset=preset))  # type: ignore[return-value]
    if codec == ZIP:
        archive = zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=level)
        member = archive.open(member_name, "w", force_zip64=True)
        return _FinishingWriter(member, closers=(archive,))  # type: ignore[return-value]
    raise ConfigError(f"unsupported compression {codec!r}")


def decompress_bytes(data: bytes, codec: str | None = None) -> bytes:
    """Decompress an in-memory payload; ``None`` sniffs the codec."""
    codec = sniff_compression(data[:8]) if codec is None else codec
    try:
        if codec == NONE:
            return data
        if codec == GZIP:
            return gzip.decompress(data)
        if codec == BZ2:
            return bz2.decompress(data)
        if codec == XZ:
            return lzma.decompress(data)
        if codec == ZIP:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                return archive.read(_zip_member_name(archive, None, Path("<memory>")))
    except (OSError, EOFError, zipfile.BadZipFile, lzma.LZMAError) as exc:
        raise ConnectorError(f"cannot decompress {codec} payload: {exc}") from exc
    raise ConfigError(f"unsupported compression {codec!r}")
