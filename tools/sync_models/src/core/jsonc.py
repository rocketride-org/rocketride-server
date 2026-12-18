# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
JSONC spans: where each value of a services file sits in its text.

json5 turns a services file into data but says nothing about where anything
is. The patcher edits a file in place (one title, one constant, one inserted
branch) and leaves every other byte alone, so it needs the span of each value.

This reader covers what the services files are written in: JSON with ``//``
and ``/* */`` comments and trailing commas, plus the JSON5 forms json5 itself
accepts for a scalar (single quotes, unquoted keys, hex, Infinity). Each
scalar's value is decoded by json5, so a value read here is the value json5
reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

import json5

_WHITESPACE = ' \t\r\n\N{ZERO WIDTH NO-BREAK SPACE}\N{NO-BREAK SPACE}\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}'

# A line terminator, as json5 counts one (in CRLF the CR ends the comment, the LF is whitespace)
TERMINATOR = re.compile('[\n\r\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}]')

# An unquoted key or scalar runs to the next delimiter
_BARE = re.compile(r'[^\s,:\[\]{}/"\']+')


@dataclass
class Node:
    """
    One value of the document and the span of text it occupies.

    Attributes:
        start: Offset of the value's first character
        end: Offset just past its last character
        kind: ``object``, ``array`` or ``scalar``
        value: The decoded value, for a scalar
        members: For an object, ``(key, key_start, value)`` in document order
        items: For an array, its values in document order
    """

    start: int
    end: int
    kind: str
    value: Any = None
    members: List[Tuple[str, int, 'Node']] = field(default_factory=list)
    items: List['Node'] = field(default_factory=list)

    def get(self, key: str) -> Optional['Node']:
        """
        Return the value of ``key`` in an object (the last one, as json5 keeps), or None.

        Args:
            key: Member name

        Returns:
            The member's value node, or None when absent or this is no object
        """
        found = None
        for name, _start, value in self.members:
            if name == key:
                found = value
        return found

    def key_start(self, key: str) -> Optional[int]:
        """
        Return the offset where member ``key`` begins (its opening quote), or None.

        Args:
            key: Member name

        Returns:
            Offset of the key, or None when absent
        """
        found = None
        for name, start, _value in self.members:
            if name == key:
                found = start
        return found

    def data(self) -> Any:
        """Return the plain Python value of this node, as json5 would read it."""
        if self.kind == 'object':
            return {name: value.data() for name, _start, value in self.members}
        if self.kind == 'array':
            return [item.data() for item in self.items]
        return self.value


class JsoncError(ValueError):
    """The text is not a JSONC document this reader understands."""


class _Reader:
    """A recursive-descent reader that records the span of every value."""

    def __init__(self, text: str):
        """
        Args:
            text: The whole document
        """
        self.text = text
        self.pos = 0

    def fail(self, message: str) -> JsoncError:
        """Return an error naming the line the reader stopped on."""
        line = self.text.count('\n', 0, self.pos) + 1
        return JsoncError(f'{message} at line {line}')

    def skip(self) -> None:
        """Skip whitespace and comments."""
        text, size, pos = self.text, len(self.text), self.pos
        while pos < size:
            char = text[pos]
            if char in _WHITESPACE:
                pos += 1
            elif text.startswith('//', pos):
                # A line comment ends at a line terminator: LF or CR, as json5 reads it
                match = TERMINATOR.search(text, pos)
                pos = size if match is None else match.end()
            elif text.startswith('/*', pos):
                close = text.find('*/', pos + 2)
                if close < 0:
                    self.pos = pos
                    raise self.fail('unterminated comment')
                pos = close + 2
            else:
                break
        self.pos = pos

    def peek(self) -> str:
        """Return the next character, or '' at the end."""
        return self.text[self.pos] if self.pos < len(self.text) else ''

    def value(self) -> Node:
        """Read the value at the current position."""
        self.skip()
        char = self.peek()
        if char == '{':
            return self.object()
        if char == '[':
            return self.array()
        if char in ('"', "'"):
            return self.string()
        return self.bare()

    def string(self) -> Node:
        """Read a quoted string; json5 decodes it."""
        start = self.pos
        quote = self.text[start]
        pos = start + 1
        while pos < len(self.text):
            char = self.text[pos]
            if char == '\\':
                pos += 2
                continue
            if char == quote:
                end = pos + 1
                self.pos = end
                return Node(start, end, 'scalar', json5.loads(self.text[start:end]))
            pos += 1
        raise self.fail('unterminated string')

    def bare(self) -> Node:
        """Read an unquoted scalar (number, true, false, null); json5 decodes it."""
        match = _BARE.match(self.text, self.pos)
        if not match:
            raise self.fail(f'unexpected {self.peek()!r}')
        start, end = match.span()
        self.pos = end
        try:
            return Node(start, end, 'scalar', json5.loads(match.group(0)))
        except ValueError as error:
            raise self.fail(f'bad value {match.group(0)!r}') from error

    def key(self) -> Tuple[str, int]:
        """Read an object key, quoted or bare: (name, its offset)."""
        if self.peek() in ('"', "'"):
            node = self.string()
            return str(node.value), node.start
        match = _BARE.match(self.text, self.pos)
        if not match:
            raise self.fail('expected a key')
        self.pos = match.end()
        # An identifier key may spell itself with escapes (custom is custom): decode it as json5 does
        try:
            name = next(iter(json5.loads('{' + match.group(0) + ': 0}')))
        except ValueError as error:
            raise self.fail(f'bad key {match.group(0)!r}') from error
        return str(name), match.start()

    def object(self) -> Node:
        """Read an object, trailing comma allowed."""
        start = self.pos
        self.pos += 1
        members: List[Tuple[str, int, Node]] = []
        while True:
            self.skip()
            if self.peek() == '}':
                self.pos += 1
                return Node(start, self.pos, 'object', members=members)
            name, key_start = self.key()
            self.skip()
            if self.peek() != ':':
                raise self.fail(f'expected ":" after {name!r}')
            self.pos += 1
            members.append((name, key_start, self.value()))
            self.skip()
            if self.peek() == ',':
                self.pos += 1
            elif self.peek() != '}':
                raise self.fail('expected "," or "}"')

    def array(self) -> Node:
        """Read an array, trailing comma allowed."""
        start = self.pos
        self.pos += 1
        items: List[Node] = []
        while True:
            self.skip()
            if self.peek() == ']':
                self.pos += 1
                return Node(start, self.pos, 'array', items=items)
            items.append(self.value())
            self.skip()
            if self.peek() == ',':
                self.pos += 1
            elif self.peek() != ']':
                raise self.fail('expected "," or "]"')


def parse(text: str) -> Node:
    """
    Read a JSONC document into nodes that carry their spans.

    Args:
        text: The whole document

    Returns:
        The root node

    Raises:
        JsoncError: The text is not a single JSONC value
    """
    reader = _Reader(text)
    root = reader.value()
    reader.skip()
    if reader.pos != len(text):
        raise reader.fail('text after the document')
    return root


def line_indent(text: str, offset: int) -> Optional[str]:
    """
    Return the whitespace before ``offset`` on its line, or None when other text precedes it.

    Args:
        text: The whole document
        offset: An offset in it

    Returns:
        The indentation, or None when ``offset`` does not start its line's text
    """
    line_start = (
        max(text.rfind(end, 0, offset) for end in ('\n', '\r', '\N{LINE SEPARATOR}', '\N{PARAGRAPH SEPARATOR}')) + 1
    )
    prefix = text[line_start:offset]
    return prefix if prefix.strip() == '' else None


def apply_edits(text: str, edits: List[Tuple[int, int, str]]) -> str:
    """
    Apply ``(start, end, replacement)`` edits to ``text``; untouched text is kept byte for byte.

    Args:
        text: The whole document
        edits: Non-overlapping replacements; an insertion has ``start == end``

    Returns:
        The edited text

    Raises:
        JsoncError: Two edits overlap
    """
    ordered = sorted(edits, key=lambda edit: (edit[0], edit[1]))
    for (_s1, end1, _r1), (start2, _e2, _r2) in zip(ordered, ordered[1:]):
        if start2 < end1:
            raise JsoncError('overlapping edits')
    out: List[str] = []
    cursor = 0
    for start, end, replacement in ordered:
        out.append(text[cursor:start])
        out.append(replacement)
        cursor = end
    out.append(text[cursor:])
    return ''.join(out)
