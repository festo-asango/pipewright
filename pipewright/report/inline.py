"""Inline markup used inside paragraphs, list items and callouts.

The syntax is a small, predictable subset of Markdown:

* ``**strong**`` and ``*emphasis*`` / ``_emphasis_``
* ```code``` (use a longer backtick run, ````a ` b````, to include backticks)
* ``[label](https://example.com)`` links
* ``\\`` escapes the next character

Unmatched markers are kept as literal text, so arbitrary user data never
fails to parse.  :func:`escape_inline` makes a string safe to embed.
"""

from __future__ import annotations

import dataclasses
from typing import Callable
from urllib.parse import urlsplit

SPAN_KINDS = ("text", "em", "strong", "code", "link")
SAFE_SCHEMES = ("http", "https", "mailto", "")
_SPECIAL = "\\`*_["


@dataclasses.dataclass(frozen=True)
class Span:
    """A run of inline content.

    ``text`` holds the literal text of ``text`` and ``code`` spans;
    ``em``, ``strong`` and ``link`` spans hold nested ``children``.
    """

    kind: str
    text: str = ""
    children: tuple["Span", ...] = ()
    href: str | None = None

    def plain(self) -> str:
        if self.kind in ("text", "code"):
            return self.text
        return "".join(child.plain() for child in self.children)

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {"kind": self.kind}
        if self.kind in ("text", "code"):
            data["text"] = self.text
        else:
            data["children"] = [c.to_dict() for c in self.children]
        if self.href is not None:
            data["href"] = self.href
        return data


def _is_space(text: str, index: int) -> bool:
    return index < 0 or index >= len(text) or text[index].isspace()


def _find_closing(text: str, marker: str, start: int) -> int:
    """Index of a closing ``marker`` not preceded by whitespace, or -1."""
    index = start
    while True:
        index = text.find(marker, index)
        if index == -1:
            return -1
        if text[index - 1] == "\\":
            index += 1
            continue
        if index > start and not text[index - 1].isspace():
            if marker == "**" and text.startswith("***", index):
                return index + 1
            if marker == "_" and not _is_space(text, index + 1) and text[index + 1].isalnum():
                index += 1
                continue
            if marker == "*" and text.startswith("**", index) and not text.startswith("***", index):
                index += 2
                continue
            return index
        index += len(marker)


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.spans: list[Span] = []
        self.buffer: list[str] = []

    def flush(self) -> None:
        if self.buffer:
            self.spans.append(Span("text", "".join(self.buffer)))
            self.buffer = []

    def emit(self, span: Span) -> None:
        self.flush()
        self.spans.append(span)

    def parse(self) -> list[Span]:
        text = self.text
        i = 0
        while i < len(text):
            char = text[i]
            if char == "\\" and i + 1 < len(text) and text[i + 1] in _SPECIAL + "]()":
                self.buffer.append(text[i + 1])
                i += 2
            elif char == "`":
                i = self._code(i)
            elif text.startswith("**", i) and not _is_space(text, i + 2):
                i = self._wrapped(i, "**", "strong")
            elif char in "*_" and not _is_space(text, i + 1) and not (char == "_" and i > 0 and text[i - 1].isalnum()):
                i = self._wrapped(i, char, "em")
            elif char == "[":
                i = self._link(i)
            else:
                self.buffer.append(char)
                i += 1
        self.flush()
        return self.spans

    def _code(self, i: int) -> int:
        text = self.text
        rest = text[i:]
        run = len(rest) - len(rest.lstrip("`"))
        fence = "`" * run
        end = text.find(fence, i + run)
        while end != -1 and text.startswith("`", end + run):
            end = text.find(fence, end + run + 1)
        if end == -1:
            self.buffer.append(fence)
            return i + run
        body = text[i + run : end]
        if body.startswith(" ") and body.endswith(" ") and body.strip():
            body = body[1:-1]
        self.emit(Span("code", body))
        return end + run

    def _wrapped(self, i: int, marker: str, kind: str) -> int:
        start = i + len(marker)
        end = _find_closing(self.text, marker, start)
        if end == -1:
            self.buffer.append(marker)
            return start
        self.emit(Span(kind, children=tuple(parse_inline(self.text[start:end]))))
        return end + len(marker)

    def _link(self, i: int) -> int:
        text = self.text
        depth, j = 0, i
        while j < len(text):
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == "[":
                depth += 1
            elif text[j] == "]":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= len(text) or not text.startswith("(", j + 1):
            self.buffer.append("[")
            return i + 1
        close = text.find(")", j + 2)
        if close == -1:
            self.buffer.append("[")
            return i + 1
        href = text[j + 2 : close].strip()
        self.emit(Span("link", children=tuple(parse_inline(text[i + 1 : j])), href=href))
        return close + 1


def parse_inline(text: str) -> list[Span]:
    """Parse inline markup into a list of :class:`Span` objects."""
    if not any(ch in text for ch in _SPECIAL):
        return [Span("text", text)] if text else []
    return _Parser(text).parse()


def plain_text(text: str) -> str:
    """Text with markup removed (links keep their label only)."""
    return "".join(span.plain() for span in parse_inline(text))


def escape_inline(text: str) -> str:
    """Backslash-escape markup characters so ``text`` renders literally."""
    return "".join("\\" + ch if ch in _SPECIAL + "]" else ch for ch in str(text))


def code(text: str) -> str:
    """Wrap ``text`` in a code span, choosing a backtick fence it does not contain."""
    text = str(text)
    longest = run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def safe_href(href: str) -> str | None:
    """``href`` if its scheme is safe to link to (http, https, mailto or relative), else ``None``."""
    try:
        scheme = urlsplit(href.strip()).scheme.lower()
    except ValueError:
        return None
    return href.strip() if scheme in SAFE_SCHEMES else None


def render_spans(
    spans: list[Span] | tuple[Span, ...],
    *,
    text: Callable[[str], str],
    code: Callable[[str], str],
    em: Callable[[str], str],
    strong: Callable[[str], str],
    link: Callable[[str, str], str],
) -> str:
    """Render spans bottom-up with one callback per span kind.

    ``em``, ``strong`` and ``link`` receive the already-rendered content of
    their children (and ``link`` the target URL).
    """

    def visit(span: Span) -> str:
        if span.kind == "text":
            return text(span.text)
        if span.kind == "code":
            return code(span.text)
        inner = "".join(visit(child) for child in span.children)
        if span.kind == "em":
            return em(inner)
        if span.kind == "strong":
            return strong(inner)
        return link(inner, span.href or "")

    return "".join(visit(span) for span in spans)
