# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""agtype decoding: AGE result text -> plain Python values.

Two paths, one result:

- **Plain values** (scalars, and lists and maps of them) are JSON as AGE
  prints them, and decode with one ``json.loads``. agtype is JSON plus a
  ``::vertex``/``::edge``/``::path``/``::numeric`` suffix after a value
  (``agtype_put_escaped_value``); AGE writes integers with ``int8out``,
  floats with ``float8out`` (``NaN``, ``Infinity``, ``-Infinity``, exponent
  forms, ``.0`` added to an integral one), and strings with JSON's escapes.
  A suffix outside a string is never valid JSON, so ``json.loads`` refuses
  every annotated value, and a ``::`` inside a string is read as the string
  it is. What ``json.loads`` accepts the grammar accepts too, with the same
  value: the same string escapes (the vendored visitor decodes its strings
  with ``json.loads`` itself), the same number forms read by ``int`` and
  ``float``, ``NaN``/``Infinity`` to the same floats, a repeated key's last
  value in its first place. ``test_age_decode.py`` holds the two paths equal.
- **Annotated values** go to the vendored Apache AGE driver decoder
  (``_agtype/``, ANTLR-based), bounded: refused over
  :data:`MAX_AGTYPE_VALUE_BYTES` before the parse and over
  :data:`MAX_AGTYPE_TOKENS` inside it, checked against the caller's deadline
  as it runs, and every object it built freed when it returns.

Graph entities are flattened to plain dicts so rows survive the node layer's
JSON sanitisation:

- vertex -> ``{'id', 'label', 'properties'}``
- edge   -> ``{'id', 'label', 'start_id', 'end_id', 'properties'}``
- path   -> list of those, in traversal order

With ``graph`` (the ``read_query`` tool), they become ``GraphNode``,
``GraphRelationship`` and ``GraphPath`` instead, so a path stays a path.
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from typing import Any, Callable, Optional

from antlr4 import CommonTokenStream, InputStream
from antlr4.error.ErrorListener import ErrorListener

from ._agtype import Edge, Path, Vertex
from ._agtype.builder import ResultVisitor
from ._agtype.exceptions import AGTypeError
from ._agtype.gen.AgtypeLexer import AgtypeLexer
from ._agtype.gen.AgtypeParser import AgtypeParser
from .errors import AgeTranslationError

#: The bytes (UTF-8, as the server sized them) one annotated agtype value may hold: a value over it is refused
#: before the parse. Plain values take the json path and are not held to it. The one constant
#: that sets what the parsed path takes and costs. Measured on the vendored parser (antlr4 4.13, CPython 3.12)
#: per MiB of annotated text: 125-180 MiB of server memory at its peak and 6-7.5 s for graph values (vertices,
#: edges, paths, numerics), at most about 310 MiB and 12 s at the token budget below.
MAX_AGTYPE_VALUE_BYTES = 1024 * 1024

#: The tokens one agtype value may hold on the parsed path, counted as the lexer hands them to the parser: a
#: value past it is refused there, before the rest is lexed. A parse costs about 600 bytes of
#: server memory and 22-27 us a token, so memory follows tokens, not bytes; AGE's graph values run 3.5-4 bytes
#: a token, and its densest output (one-digit ints, ``1, ``) 1.5. Two bytes a token of the byte bound: never
#: reached by a graph value under the bound, and it holds the densest text to the memory of the typical.
MAX_AGTYPE_TOKENS = MAX_AGTYPE_VALUE_BYTES // 2

#: How many tokens (or values, in the visit) pass between two checks of the caller's deadline and the budget.
_CHECK_EVERY = 1024

_OVER_TOKENS = (
    'a result value is too large to decode: it is over {tokens:,} agtype tokens; return fewer or smaller values '
    '(a LIMIT, or the properties needed instead of whole nodes, relationships or paths)'
)


_OVER_BYTES = (
    'a result value is too large to decode: it holds graph nodes, relationships or paths and is over {mib:g} MiB; '
    'return fewer or smaller values (a LIMIT, or the properties needed instead of whole nodes, relationships or '
    'paths)'
)


class AgtypeTooLarge(AgeTranslationError):
    """One agtype value is over what the decoder takes (its bytes, or its tokens): refused, nothing decoded."""


def _check_value_bytes(text: str) -> None:
    """
    Refuse an annotated value over :data:`MAX_AGTYPE_VALUE_BYTES`, before anything parses it.

    Its UTF-8 length, counted only when it could matter: a character is one
    to four bytes, so an ASCII text's length is its bytes, and a text of more
    characters than the bound is over it already.

    Raises:
        AgtypeTooLarge: The value is over the bound.
    """
    over = len(text) > MAX_AGTYPE_VALUE_BYTES or (
        not text.isascii()
        and len(text) * 4 > MAX_AGTYPE_VALUE_BYTES
        and len(text.encode('utf-8', 'surrogatepass')) > MAX_AGTYPE_VALUE_BYTES
    )
    if over:
        raise AgtypeTooLarge(_OVER_BYTES.format(mib=MAX_AGTYPE_VALUE_BYTES / (1024 * 1024)))


class _Guard:
    """
    The caller's check as the parse runs it, remembering whether it was what raised.

    What the check raises passes up through the parser untouched, and
    :func:`decode_agtype` raises it again as it is (never wrapped: a wrapper
    holding it would tie the two exceptions in a cycle, and with them every
    frame of the stopped parse).
    """

    __slots__ = ('check', 'stopped')

    def __init__(self, check: Optional[Callable[[], None]]) -> None:
        self.check = check
        self.stopped = False

    def tick(self) -> None:
        """Run the check; ``stopped`` stays True when it raised."""
        if self.check is not None:
            self.stopped = True
            self.check()
            self.stopped = False


class _BoundedTokenStream(CommonTokenStream):
    """
    The parser's token stream, checking the budget and the caller's deadline as tokens arrive.

    ANTLR's Python parser pulls tokens one at a time through ``fetch`` while
    it builds the tree (the lexer runs on demand), so every
    :data:`_CHECK_EVERY` tokens this is inside the parse loop: a value over
    :data:`MAX_AGTYPE_TOKENS` stops there, and so does an operation whose
    time ran out.
    """

    __slots__ = ('_guard', '_next', 'parser', 'root')

    def __init__(self, lexer: AgtypeLexer, guard: _Guard) -> None:
        super().__init__(lexer)
        self._guard = guard
        self._next = _CHECK_EVERY
        # The parser reading this stream, and the root of the tree it is building, found at the first check: a
        # parse stopped here returns no tree, and its nodes are still to be unlinked (_dismantle)
        self.parser: Any = None
        self.root: Any = None

    def fetch(self, n: int) -> int:
        got = super().fetch(n)
        count = len(self.tokens)
        if count >= self._next:
            self._next = count + _CHECK_EVERY
            if self.root is None and self.parser is not None:
                node = self.parser._ctx
                while node is not None and node.parentCtx is not None:
                    node = node.parentCtx
                self.root = node
            if count > MAX_AGTYPE_TOKENS:
                raise AgtypeTooLarge(_OVER_TOKENS.format(tokens=MAX_AGTYPE_TOKENS))
            self._guard.tick()
        return got


class _CheckedVisitor(ResultVisitor):
    """The vendored visitor, checking the caller's deadline every :data:`_CHECK_EVERY` values it builds."""

    def __init__(self, guard: _Guard) -> None:
        super().__init__(None)
        self._guard = guard
        self._seen = 0

    def visitAgValue(self, ctx: AgtypeParser.AgValueContext) -> Any:  # noqa: N802 (ANTLR API)
        self._seen += 1
        if not self._seen % _CHECK_EVERY:
            self._guard.tick()
        return super().visitAgValue(ctx)

    def visitPair(self, ctx: AgtypeParser.PairContext) -> Any:  # noqa: N802 (ANTLR API)
        """
        A map entry's key and its value's node, the value built once (by :meth:`visitObj`).

        The vendored ``visitPair`` first visits its children, building the
        value and dropping it, and ``visitObj`` then builds it again: each
        level of nested maps doubled the work, so a short value nested deep
        enough cost time exponential in its depth, under every byte and token
        bound. Same key,
        same value node, same errors, without the first build.
        """
        key = ctx.STRING()
        value = ctx.agValue()
        if key is None:
            raise AGTypeError(ctx.getText(), 'Missing key in object pair')
        if value is None:
            raise AGTypeError(ctx.getText(), 'Missing value in object pair')
        return (self._stripStringDelimiters(key), value)


class _StrictErrorListener(ErrorListener):
    """Fail loud on malformed agtype (the vendored default error-recovers silently)."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def syntaxError(self, recognizer, offendingSymbol, line, column, msg, e):  # noqa: N802 (ANTLR API)
        self.errors.append(f'line {line}:{column} {msg}')


def _dismantle(root: Any, lexer: Any, parser: Any, stream: Any, source: InputStream) -> None:
    """
    Break every reference cycle one parse built, so all of it is freed when the call returns.

    The ANTLR objects are cyclic: each tree node lists its children and each
    child points at its parent, the parser and its ATN simulator point at each
    other (so do the lexer and its own), and the lexer holds a tuple of
    itself. Left alone, a parse of a 7.5 MiB value kept about 520 MiB alive
    after the call until a full ``gc.collect()``. Clearing the tree's links
    walks it once (iteratively: a nested value is deep), and clearing the
    recognizers' back-references lets reference counting free the token list
    the moment the last local goes. The input's code points (a list of one
    int per character, eight times the text) are dropped outright: a parse
    stopped by an exception leaves frames in its traceback whose locals
    still hold the input stream and a token or two. The tests
    ``test_a_decode_leaves_no_cyclic_garbage`` and its stopped-parse sibling
    hold this to the antlr4 runtime in use: a new back-reference shows there
    as garbage.
    """
    stack = [root] if root is not None else []
    while stack:
        node = stack.pop()
        children = getattr(node, 'children', None)
        if children:
            stack.extend(children)
            node.children = None
        node.parentCtx = None
    stream.tokens = []
    stream.tokenSource = None
    stream.parser = None
    stream.root = None
    parser._interp = None
    parser._input = None
    parser._ctx = None
    # The error strategy keeps the last context it synced at (nextTokensContext), whose .parser is this parser
    parser._errHandler = None
    lexer._interp = None
    lexer._input = None
    lexer._token = None
    lexer._tokenFactorySourcePair = None
    source.data = []


def _parse_agtype_strict(text: str, guard: Optional[_Guard] = None) -> Any:
    """
    Parse agtype text with the vendored grammar, raising on syntax errors; nothing it built outlives the call.

    ``guard`` runs the caller's check every :data:`_CHECK_EVERY` tokens of
    the parse and values of the visit; the token budget is checked with it.
    """
    if guard is None:
        guard = _Guard(None)
    listener = _StrictErrorListener()
    source = InputStream(text)
    lexer = AgtypeLexer(source)
    lexer.removeErrorListeners()
    lexer.addErrorListener(listener)
    stream = _BoundedTokenStream(lexer, guard)
    parser = AgtypeParser(stream)
    parser.removeErrorListeners()
    parser.addErrorListener(listener)
    stream.parser = parser
    tree = None
    try:
        tree = parser.agType()
        if listener.errors:
            raise AgeTranslationError('agtype syntax error: ' + '; '.join(listener.errors[:3]))
        return tree.accept(_CheckedVisitor(guard))
    finally:
        # A parse stopped by the budget or the deadline returned no tree: the stream found its root
        _dismantle(tree if tree is not None else stream.root, lexer, parser, stream, source)


def _to_graph(value: Any) -> Any:
    # Imported here so this package still loads on its own, outside ai.common.graph.
    from ..graph_result import GraphNode, GraphPath, GraphRelationship

    if isinstance(value, Vertex):
        return GraphNode(value.id, [value.label] if value.label else [], _to_plain(value.properties or {}))
    if isinstance(value, Edge):
        return GraphRelationship(value.id, value.label, value.start_id, value.end_id, _to_plain(value.properties or {}))
    if isinstance(value, Path):
        # A path alternates vertex, edge, vertex, ... in traversal order.
        entities = [_to_graph(entity) for entity in value]
        return GraphPath(entities[0::2], entities[1::2])
    if isinstance(value, dict):
        return {k: _to_graph(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_graph(v) for v in value]
    return _to_plain(value)


def _to_plain(value: Any) -> Any:
    if isinstance(value, Vertex):
        return {
            'id': value.id,
            'label': value.label,
            'properties': _to_plain(value.properties or {}),
        }
    if isinstance(value, Edge):
        return {
            'id': value.id,
            'label': value.label,
            'start_id': getattr(value, 'start_id', None),
            'end_id': getattr(value, 'end_id', None),
            'properties': _to_plain(value.properties or {}),
        }
    if isinstance(value, Path):
        return [_to_plain(entity) for entity in value]
    if isinstance(value, Decimal):
        # agtype numerics parse to Decimal; JSON layers downstream want floats.
        return float(value)
    if isinstance(value, dict):
        return {k: _to_plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_plain(v) for v in value]
    return value


def decode_agtype(text: Any, *, check: Optional[Callable[[], None]] = None, graph: bool = False) -> Any:
    """Decode one agtype column value into a plain Python value.

    psycopg2 returns agtype columns as ``str`` (no registered adapter); SQL
    NULL arrives as ``None`` and passes through.

    Args:
        text: The column's text.
        check: Called every :data:`_CHECK_EVERY` tokens of the parse and values of the visit; what it raises
            (an operation past its deadline) is raised as it is, and the parse stops there.
        graph: Return vertices, edges and paths as the ``graph_result`` types (``read_query``) instead of
            plain dicts. A plain value (the json path) holds none, so it is the same either way.

    Raises:
        AgtypeTooLarge: An annotated value over :data:`MAX_AGTYPE_VALUE_BYTES` or :data:`MAX_AGTYPE_TOKENS`.
        AgeTranslationError: The text is not agtype.
    """
    convert = _to_graph if graph else _to_plain
    if text is None:
        return None
    if not isinstance(text, str):
        # Defensive: an adapter already produced a Python value.
        return convert(text)
    try:
        # A plain value: one C call, the same value the grammar gives (the module's docstring)
        return json.loads(text)
    except RecursionError:
        # Deeper than json's C parser goes; the grammar (several Python frames a level) goes less deep
        raise AgeTranslationError('Failed to decode agtype value: it is nested too deeply') from None
    except ValueError:
        # Annotated (::vertex, ::edge, ::path, ::numeric), or not agtype at all: the grammar decides
        pass
    _check_value_bytes(text)
    guard = _Guard(check)
    try:
        return convert(_parse_agtype_strict(text, guard))
    except AgeTranslationError:
        raise
    except Exception:
        if guard.stopped:
            # The caller's own exception, raised as it was (bound to no local: no cycle through this frame)
            raise
        failure = sys.exc_info()[1]
        raise AgeTranslationError(f'Failed to decode agtype value: {failure}') from failure
