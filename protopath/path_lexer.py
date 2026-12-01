"""Independent lexical parser and normalizer for dotted / bracket paths.

The lexer never evaluates expressions. Quoted bracket keys are fully unescaped
before dangerous-segment detection, so an encoded ``__proto__`` cannot bypass
the rules by hiding behind ``\\x5f`` style escapes.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import (
    NegativeIndexError,
    PathDepthError,
    PathSyntaxError,
    UnsafePathError,
)

IDENT_START = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_$"
)
IDENT_PART = IDENT_START | frozenset("0123456789")
SIMPLE_ESCAPES = {
    "'": "'",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


@dataclass(frozen=True)
class Segment:
    key: str
    index: int | None

    @property
    def is_index(self):
        return self.index is not None


@dataclass(frozen=True)
class ParsedPath:
    raw: str
    segments: tuple[Segment, ...]

    def canonical(self):
        return canonical_segments(self.segments)


class PathLexer:
    def __init__(self, raw):
        if not isinstance(raw, str):
            raise PathSyntaxError("path must be a string")
        self.raw = raw
        self.chars = raw
        self.position = 0
        self.segments = []

    def parse(self):
        if not self.chars:
            raise PathSyntaxError("empty path")
        self._parse_head()
        if self.position != len(self.chars):
            raise PathSyntaxError(
                f"unexpected character at position {self.position}"
            )
        if not self.segments:
            raise PathSyntaxError("path must contain at least one segment")
        return ParsedPath(raw=self.raw, segments=tuple(self.segments))

    def _parse_head(self):
        first = self.chars[self.position]
        if first == ".":
            raise PathSyntaxError("path cannot start with a dot")
        if first == "[":
            self._parse_bracket()
        elif first in IDENT_START:
            self._parse_identifier()
        else:
            raise PathSyntaxError(
                f"path cannot start with {first!r} at position {self.position}"
            )
        self._parse_tail()

    def _parse_tail(self):
        while self.position < len(self.chars):
            current = self.chars[self.position]
            if current == ".":
                self.position += 1
                if self.position >= len(self.chars):
                    raise PathSyntaxError("dangling dot at end of path")
                next_char = self.chars[self.position]
                if next_char == ".":
                    raise PathSyntaxError("empty segment between dots")
                if next_char == "[":
                    raise PathSyntaxError(
                        "dot is not allowed before a bracket segment"
                    )
                if next_char not in IDENT_START:
                    raise PathSyntaxError(
                        f"invalid identifier start {next_char!r} at position {self.position}"
                    )
                self._parse_identifier()
            elif current == "[":
                self._parse_bracket()
            else:
                raise PathSyntaxError(
                    f"unexpected character {current!r} at position {self.position}"
                )

    def _parse_identifier(self):
        start = self.position
        self.position += 1
        while (
            self.position < len(self.chars)
            and self.chars[self.position] in IDENT_PART
        ):
            self.position += 1
        key = self.chars[start:self.position]
        self.segments.append(Segment(key=key, index=None))

    def _parse_bracket(self):
        opening = self.position
        self.position += 1
        if self.position >= len(self.chars):
            raise PathSyntaxError("unclosed bracket")
        current = self.chars[self.position]
        if current in ("'", '"'):
            key = self._parse_quoted(current)
            self.segments.append(Segment(key=key, index=None))
            return
        if current == "-":
            raise NegativeIndexError(
                f"negative array index in path {self.raw!r} at position {self.position}"
            )
        if current.isdigit():
            digits = self._parse_digits()
            self._expect_closing_bracket(opening)
            self.segments.append(Segment(key=digits, index=int(digits)))
            return
        raise PathSyntaxError(
            f"bracket contents must be quoted text or a non-negative integer at position {self.position}"
        )

    def _parse_digits(self):
        start = self.position
        while self.position < len(self.chars) and self.chars[self.position].isdigit():
            self.position += 1
        digits = self.chars[start:self.position]
        if not digits:
            raise PathSyntaxError("missing array index")
        return digits

    def _parse_quoted(self, quote):
        start = self.position
        self.position += 1
        decoded = []
        while self.position < len(self.chars):
            current = self.chars[self.position]
            if current == quote:
                self.position += 1
                self._expect_closing_bracket(start)
                return "".join(decoded)
            if current == "\\":
                decoded.append(self._parse_escape())
                continue
            decoded.append(current)
            self.position += 1
        raise PathSyntaxError("unterminated quoted bracket key")

    def _parse_escape(self):
        escape_position = self.position
        self.position += 1
        if self.position >= len(self.chars):
            raise PathSyntaxError("dangling escape at end of path")
        marker = self.chars[self.position]
        if marker in SIMPLE_ESCAPES:
            self.position += 1
            return SIMPLE_ESCAPES[marker]
        if marker == "x":
            return self._parse_hex(escape_position, 2)
        if marker == "u":
            return self._parse_unicode(escape_position)
        raise PathSyntaxError(
            f"unsupported escape sequence at position {escape_position}"
        )

    def _parse_hex(self, escape_position, width):
        self.position += 1
        start = self.position
        end = start + width
        if end > len(self.chars):
            raise PathSyntaxError(
                f"short hexadecimal escape at position {escape_position}"
            )
        digits = self.chars[start:end]
        if not digits or any(char not in "0123456789abcdefABCDEF" for char in digits):
            raise PathSyntaxError(
                f"invalid hexadecimal escape at position {escape_position}"
            )
        self.position = end
        return chr(int(digits, 16))

    def _parse_unicode(self, escape_position):
        if self.position + 1 < len(self.chars) and self.chars[self.position + 1] == "{":
            self.position += 2
            start = self.position
            while self.position < len(self.chars) and self.chars[self.position] != "}":
                self.position += 1
            if self.position >= len(self.chars):
                raise PathSyntaxError("unterminated unicode escape")
            digits = self.chars[start:self.position]
            if not digits or any(
                char not in "0123456789abcdefABCDEF" for char in digits
            ):
                raise PathSyntaxError(
                    f"invalid unicode escape at position {escape_position}"
                )
            code_point = int(digits, 16)
            if code_point > 0x10FFFF:
                raise PathSyntaxError(
                    f"unicode code point out of range at position {escape_position}"
                )
            self.position += 1
            return chr(code_point)
        return self._parse_hex(escape_position, 4)

    def _expect_closing_bracket(self, opening):
        if self.position >= len(self.chars) or self.chars[self.position] != "]":
            raise PathSyntaxError(
                f"missing closing bracket for bracket opened at position {opening}"
            )
        self.position += 1


def canonical_segments(segments):
    parts = []
    for segment in segments:
        if segment.is_index:
            parts.append(f"[{segment.index}]")
        else:
            parts.append("." + segment.key)
    return "".join(parts).lstrip(".") if parts else ""


def render_segment(key):
    escaped = (
        key.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f"['{escaped}']"


def inspect_dangerous(segments, raw=None):
    """Validate already-unescaped segments and return the first violation."""
    for index, segment in enumerate(segments):
        if segment.is_index:
            continue
        key = segment.key
        if key == "__proto__":
            return UnsafePathError(
                f"__proto__ writes are forbidden in path {raw!r}",
                segment=key,
                segment_index=index,
                reason="__proto__",
                raw_path=raw,
            )
        if key == "prototype":
            return UnsafePathError(
                f"prototype writes are forbidden in path {raw!r}",
                segment=key,
                segment_index=index,
                reason="prototype",
                raw_path=raw,
            )
        if key == "constructor":
            following = (
                segments[index + 1].key
                if index + 1 < len(segments)
                and not segments[index + 1].is_index
                else None
            )
            if following == "prototype":
                return UnsafePathError(
                    f"constructor.prototype chains are forbidden in path {raw!r}",
                    segment=key,
                    segment_index=index,
                    reason="constructor.prototype",
                    raw_path=raw,
                )
    return None


def parse_path(raw, max_depth=None):
    parsed = PathLexer(raw).parse()
    violation = inspect_dangerous(parsed.segments, raw=raw)
    if violation is not None:
        raise violation
    if max_depth is not None and len(parsed.segments) > max_depth:
        raise PathDepthError(
            f"path depth {len(parsed.segments)} exceeds limit {max_depth}"
        )
    return parsed
