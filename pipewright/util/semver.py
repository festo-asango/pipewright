"""Semantic versions (SemVer 2.0.0): parsing, precedence, bumping and range matching.

Ranges use the npm/Cargo conventions::

    >>> satisfies("1.4.2", "^1.2")
    True
    >>> satisfies("1.3.0", "~1.2.3")
    False
    >>> max_satisfying(["1.0.0", "1.5.0", "2.0.0"], ">=1.0 <2.0")
    Version('1.5.0')

Supported range syntax: comparators (``=``, ``>``, ``>=``, ``<``, ``<=``)
combined with spaces (and) and ``||`` (or), caret (``^1.2.3``), tilde
(``~1.2``), wildcards (``1.x``, ``1.2.*``, ``*``) and hyphen ranges
(``1.2 - 2.3.4``).  Pre-release versions only satisfy a range when one of
its comparators names the same ``major.minor.patch`` with a pre-release,
unless ``include_prerelease`` is set.
"""

from __future__ import annotations

import dataclasses
import functools
import operator
import re
from typing import Iterable

from .errors import ParseError

__all__ = ["Version", "VersionRange", "compare", "max_satisfying", "parse_version", "satisfies"]

_IDENT = r"[0-9A-Za-z-]+"
_VERSION_RE = re.compile(
    rf"^v?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    rf"(?:-(?P<pre>{_IDENT}(?:\.{_IDENT})*))?(?:\+(?P<build>{_IDENT}(?:\.{_IDENT})*))?$"
)
_LOOSE_RE = re.compile(
    rf"^\s*[v=]?\s*(?P<major>\d+)(?:\.(?P<minor>\d+)(?:\.(?P<patch>\d+))?)?"
    rf"(?:-?(?P<pre>{_IDENT}(?:\.{_IDENT})*))?(?:\+(?P<build>{_IDENT}(?:\.{_IDENT})*))?\s*$"
)
_PARTIAL_RE = re.compile(
    rf"^v?(?P<major>\d+|[xX*])(?:\.(?P<minor>\d+|[xX*])(?:\.(?P<patch>\d+|[xX*]))?)?"
    rf"(?:-(?P<pre>{_IDENT}(?:\.{_IDENT})*))?(?:\+{_IDENT}(?:\.{_IDENT})*)?$"
)


def _pre_key(pre: tuple[str | int, ...]) -> tuple:
    # A release sorts after all of its pre-releases; numeric identifiers sort before alphanumeric ones.
    if not pre:
        return (1,)
    return (0, *((0, part, "") if isinstance(part, int) else (1, 0, part) for part in pre), (-1,))


def _split_identifiers(text: str | None, *, numeric: bool) -> tuple[str | int, ...]:
    if not text:
        return ()
    parts: list[str | int] = []
    for part in text.split("."):
        parts.append(int(part) if numeric and part.isdigit() else part)
    return tuple(parts)


@functools.total_ordering
@dataclasses.dataclass(frozen=True)
class Version:
    """An immutable semantic version ordered by SemVer precedence (build metadata ignored)."""

    major: int
    minor: int = 0
    patch: int = 0
    prerelease: tuple[str | int, ...] = ()
    build: tuple[str, ...] = dataclasses.field(default=(), compare=False)

    @classmethod
    def parse(cls, text: "str | Version", *, loose: bool = False) -> "Version":
        """Parse ``"1.2.3-rc.1+build.5"``; ``loose`` also accepts ``"v1.2"`` or ``"1.2.3rc1"``."""
        if isinstance(text, Version):
            return text
        source = text.strip()
        match = (_LOOSE_RE if loose else _VERSION_RE).match(source)
        if match is None:
            hint = "" if loose else " (pass loose=True to accept partial versions such as 'v1.2')"
            raise ParseError(f"invalid semantic version {text!r}{hint}", text=text)
        pre = match.group("pre")
        if pre and not loose:
            for part in pre.split("."):
                if part.isdigit() and len(part) > 1 and part.startswith("0"):
                    raise ParseError(f"numeric pre-release identifier {part!r} has a leading zero", text=text)
        build = tuple(str(p) for p in _split_identifiers(match.group("build"), numeric=False))
        major, minor, patch = (int(match.group(name) or 0) for name in ("major", "minor", "patch"))
        return cls(major, minor, patch, _split_identifiers(pre, numeric=True), build)

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            text += "-" + ".".join(str(p) for p in self.prerelease)
        if self.build:
            text += "+" + ".".join(self.build)
        return text

    def __repr__(self) -> str:
        return f"Version({str(self)!r})"

    def _key(self) -> tuple:
        return (self.major, self.minor, self.patch, _pre_key(self.prerelease))

    def __lt__(self, other: object) -> bool:
        if isinstance(other, str):
            other = Version.parse(other)
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() < other._key()

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            try:
                other = Version.parse(other)
            except ParseError:
                return False
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)

    @property
    def release(self) -> "Version":
        """This version without pre-release and build metadata."""
        return Version(self.major, self.minor, self.patch)

    def bump(self, part: str, *, prerelease_tag: str = "rc") -> "Version":
        """Return the next version.

        ``part`` is ``"major"``, ``"minor"``, ``"patch"`` or ``"prerelease"``.
        Bumping a pre-release's own level finalises it (``1.2.0-rc.1`` bumped
        by ``minor`` is ``1.2.0``).  ``"prerelease"`` increments the last
        numeric identifier (``1.2.0-rc.1`` -> ``1.2.0-rc.2``) or starts
        ``<next patch>-<tag>.1`` for a release.
        """
        if part == "major":
            if self.prerelease and self.minor == 0 and self.patch == 0:
                return self.release
            return Version(self.major + 1, 0, 0)
        if part == "minor":
            if self.prerelease and self.patch == 0:
                return self.release
            return Version(self.major, self.minor + 1, 0)
        if part == "patch":
            if self.prerelease:
                return self.release
            return Version(self.major, self.minor, self.patch + 1)
        if part == "prerelease":
            if not self.prerelease:
                return Version(self.major, self.minor, self.patch + 1, (prerelease_tag, 1))
            parts = list(self.prerelease)
            for index in range(len(parts) - 1, -1, -1):
                if isinstance(parts[index], int):
                    parts[index] = parts[index] + 1  # type: ignore[operator]
                    return Version(self.major, self.minor, self.patch, tuple(parts))
            return Version(self.major, self.minor, self.patch, (*parts, 1))
        raise ParseError(f"unknown version part {part!r}; expected major, minor, patch or prerelease", text=part)


def parse_version(text: str | Version, *, loose: bool = False) -> Version:
    """Shorthand for :meth:`Version.parse`."""
    return Version.parse(text, loose=loose)


def compare(a: str | Version, b: str | Version) -> int:
    """``-1``, ``0`` or ``1`` according to SemVer precedence."""
    va, vb = Version.parse(a, loose=True), Version.parse(b, loose=True)
    return (va > vb) - (va < vb)


_OPERATORS = {"=": operator.eq, ">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}


@dataclasses.dataclass(frozen=True)
class _Comparator:
    op: str
    version: Version

    def test(self, version: Version) -> bool:
        return _OPERATORS[self.op](version, self.version)

    def __str__(self) -> str:
        return f"{self.op}{self.version}"


def _partial(text: str, source: str) -> tuple[int | None, int | None, int | None, tuple[str | int, ...]]:
    match = _PARTIAL_RE.match(text)
    if match is None:
        raise ParseError(f"invalid version {text!r} in range {source!r}", text=source)

    def number(group: str) -> int | None:
        value = match.group(group)
        return None if value is None or value in ("x", "X", "*") else int(value)

    major, minor, patch = number("major"), number("minor"), number("patch")
    if major is None:
        minor = patch = None
    elif minor is None:
        patch = None
    return major, minor, patch, _split_identifiers(match.group("pre"), numeric=True)


def _expand_comparator(op: str, text: str, source: str) -> list[_Comparator]:
    major, minor, patch, pre = _partial(text, source)
    if op in ("^", "~"):
        if major is None:
            return []
        low = Version(major, minor or 0, patch or 0, pre)
        if op == "~":
            high = Version(major + 1, 0, 0) if minor is None else Version(major, minor + 1, 0)
        elif major > 0 or minor is None:
            high = Version(major + 1, 0, 0)
        elif minor > 0 or patch is None:
            high = Version(0, minor + 1, 0)
        else:
            high = Version(0, 0, patch + 1)
        return [_Comparator(">=", low), _Comparator("<", high)]
    if major is None:
        return [] if op in ("", "=", ">=", "<=") else [_Comparator("<", Version(0, 0, 0))]
    if minor is None or patch is None:
        low = Version(major, minor or 0, 0)
        high = Version(major + 1, 0, 0) if minor is None else Version(major, minor + 1, 0)
        if op in ("", "="):
            return [_Comparator(">=", low), _Comparator("<", high)]
        if op == ">":
            return [_Comparator(">=", high)]
        if op == ">=":
            return [_Comparator(">=", low)]
        if op == "<":
            return [_Comparator("<", low)]
        return [_Comparator("<", high)]
    return [_Comparator(op or "=", Version(major, minor, patch, pre))]


_TOKEN_RE = re.compile(r"(?P<op>\^|~>?|>=|<=|>|<|=)?\s*(?P<version>v?[0-9xX*][0-9A-Za-z.+*-]*)")


class VersionRange:
    """A parsed range expression; test versions with ``in`` or :meth:`test`."""

    def __init__(self, spec: str, *, include_prerelease: bool = False) -> None:
        self.spec = spec
        self.include_prerelease = include_prerelease
        self.alternatives: list[list[_Comparator]] = [self._parse_set(part.strip()) for part in spec.split("||")]

    def _parse_set(self, text: str) -> list[_Comparator]:
        if not text or text in ("*", "x", "X"):
            return []
        hyphen = re.fullmatch(r"(\S+)\s+-\s+(\S+)", text)
        if hyphen is not None:
            low = _expand_comparator(">=", hyphen.group(1), self.spec)
            major, minor, patch, pre = _partial(hyphen.group(2), self.spec)
            if major is None:
                return low
            if minor is None or patch is None:
                return low + _expand_comparator("<=", hyphen.group(2), self.spec)
            return low + [_Comparator("<=", Version(major, minor, patch, pre))]
        comparators: list[_Comparator] = []
        pos = 0
        compact = re.sub(r"(\^|~>?|>=|<=|>|<|=)\s+", r"\1", text)
        while pos < len(compact):
            if compact[pos].isspace() or compact[pos] == ",":
                pos += 1
                continue
            match = _TOKEN_RE.match(compact, pos)
            if match is None:
                raise ParseError(f"invalid range {self.spec!r} near {compact[pos:]!r}", text=self.spec)
            op = match.group("op") or ""
            comparators.extend(_expand_comparator("~" if op == "~>" else op, match.group("version"), self.spec))
            pos = match.end()
        return comparators

    def test(self, version: str | Version) -> bool:
        """True if ``version`` satisfies any alternative of the range."""
        candidate = Version.parse(version, loose=True)
        for comparators in self.alternatives:
            if not all(c.test(candidate) for c in comparators):
                continue
            if candidate.prerelease and not self.include_prerelease:
                same_tuple = any(c.version.prerelease and c.version.release == candidate.release for c in comparators)
                if not same_tuple:
                    continue
            return True
        return False

    def __contains__(self, version: object) -> bool:
        return isinstance(version, (str, Version)) and self.test(version)

    def __str__(self) -> str:
        return " || ".join(" ".join(str(c) for c in alt) or "*" for alt in self.alternatives)

    def __repr__(self) -> str:
        return f"VersionRange({self.spec!r})"


@functools.lru_cache(maxsize=256)
def _range(spec: str, include_prerelease: bool) -> VersionRange:
    return VersionRange(spec, include_prerelease=include_prerelease)


def satisfies(version: str | Version, spec: str, *, include_prerelease: bool = False) -> bool:
    """True if ``version`` is within the range ``spec``."""
    return _range(spec, include_prerelease).test(version)


def max_satisfying(versions: Iterable[str | Version], spec: str, *, include_prerelease: bool = False) -> Version | None:
    """Highest version in ``versions`` that satisfies ``spec`` (unparseable entries are skipped)."""
    matcher = _range(spec, include_prerelease)
    best: Version | None = None
    for item in versions:
        try:
            version = Version.parse(item, loose=True)
        except ParseError:
            continue
        if matcher.test(version) and (best is None or version > best):
            best = version
    return best
