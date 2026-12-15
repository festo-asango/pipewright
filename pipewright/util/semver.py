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
