# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
One graph row's agtype text written straight to the row's reply JSON, without parsing it into Python objects.

The graph door's reply is each row's JSON (``RawJSON``). The old path
parsed every value into Python objects (``decode_row``), wrote them in
the reply's form (``encode_rows``) and dumped that (``json.dumps``): up to
25 times a value's text at once, which the door had to refuse for a large
value. This writes the same bytes from the text as it is read:

* A **plain value** (JSON, which is what AGE prints for scalars and lists
  and maps of them) is tokenized by one compiled pattern and written a
  token at a time: whitespace dropped, a string without a backslash copied
  as it is and one with escapes decoded and written again by ``json``'s own
  C functions, an integer copied (``-0`` written ``0``), a float written as
  ``json.dumps`` writes ``float(token)``, a dense run of numbers in a list
  written in one piece, and a map of one key that would read as a tag
  wrapped in ``{"$object": ...}`` as :func:`~.values.encode_value` wraps it.
* An **annotated value** (``::vertex``, ``::edge``, ``::path``,
  ``::numeric``) is parsed by the same pattern into the objects the vendored
  visitor builds (no ANTLR) and written by the same functions as before
  (``_to_plain``, :func:`~.values.encode_value`, ``json.dumps``). It is held
  to ``MAX_AGTYPE_VALUE_BYTES`` as before, so what it builds stays small.

What this is not sure gives the same answer the old path gives: it raises
:class:`Fallback`, and the door shapes the row the old way (its reply or its
error). The triggers, each pinned by a test: text that is not agtype, a map
with a repeated key, an integer past Python's digit limit, a lone surrogate,
an annotation on a value of the wrong shape (and the annotated bounds), and
nesting deeper than ``json``'s own parser goes.

Memory (:class:`_Out`, measured with tracemalloc): each value's text is
charged before it is written at what its output can hold, by the widest
character the output can have (its kind) and the most UTF-8 bytes such a
character takes, and the whole row at its widest: a row of a long ASCII
value and one emoji is joined into a str of four bytes a character.
``grow`` is called with more bytes before the output passes what it
reserved; one that refuses with :class:`OverBound` leaves the row to the
old path, which asks for its own bound. The reply cap is checked on the
output before the final copy.
"""

from __future__ import annotations

import json
import operator
from itertools import repeat
import re
import sys
from decimal import Decimal
from json.decoder import scanstring
from json.encoder import encode_basestring
from typing import Any, Callable, List, Optional, Sequence, Tuple

from ai.common.graph.age._agtype import Edge, Path, Vertex
from ai.common.graph.age.decode import MAX_AGTYPE_TOKENS, AgtypeTooLarge, _check_value_bytes, _to_plain

from . import RawJSON
from .values import ESCAPE, ESCAPED_KEYS, encode_value

#: Pieces gathered before they are joined into one chunk: what bounds the small strs alive at once.
_PIECES = 4096

#: Chunks written since the last gathering past which the small ones are gathered: what bounds the small strs a row
#: of many wrapped maps (each wrap splits a chunk) keeps alive.
_CHUNKS = 256

#: The characters small chunks are gathered into one up to; a chunk longer than it is kept as it is, never copied.
_GATHERED = 64 * 1024

#: What one more str in the chunk list holds beside its characters: its header (80 bytes at most) and its slot.
_CHUNK_BYTES = 96

#: The escape a map of one key that reads as a tag is written inside: what is inserted where the map began.
_WRAP = '{' + encode_basestring(ESCAPE) + ':'

#: The numbers one run token may hold: a list of numbers is written a run at a time, each run one piece.
_RUN = 8192

#: The pairs one pair-run token may hold: what bounds the keys a run lists to check their order.
_PAIR_RUN = 512

#: Nesting past which ``json.loads`` would stop for recursion: such a value takes the old path, which answers it.
MAX_DEPTH = 500

#: The keys of a map held to find a repeated one; past them, AGE's own order (jsonb's) proves none repeats.
KEYS_KEPT = 64

#: Tokens between two checks of the caller's deadline.
_CHECK_EVERY = 1024

_WS = r'[ \t\n\r]*+'
_NUM = r'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?'
_STRING = r'"[^"\\\x00-\x1f]*(?:\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})[^"\\\x00-\x1f]*)*+"'
_SCALARS = (
    r'|(?P<s>' + _STRING + r')'
    r'|(?P<n>' + _NUM + r')'
    r'|(?P<k>true|false|null|NaN|-?Infinity)'
    r'|(?P<a>::[A-Z_a-z][$0-9A-Z_a-z]*)'
    r'|(?P<p>[{}\[\],:])'
    r'|(?P<bad>.)'
)

#: A key, or a string value, with nothing to escape: written as it is.
_SIMPLE_STRING = r'"[^"\\\x00-\x1f]*"'

#: A pair's value a pair run takes: an integer (never a float's start), a string with nothing to escape, a constant.
_SIMPLE_VALUE = r'(?:-?(?:0|[1-9][0-9]*)(?![.eE0-9])|' + _SIMPLE_STRING + r'|true|false|null)'

#: The longest key a pair run takes. A map keeps its first keys (:data:`KEYS_KEPT`) and its last key's UTF-8 to its
#: end, beside a run's text, its pieces and their join: a longer key is written as a token of its own, so what a run
#: keeps past those three copies stays small
_PAIR_KEY = 256

_PAIR = r'"[^"\\\x00-\x1f]{0,' + str(_PAIR_KEY) + r'}+"' + _WS + ':' + _WS + _SIMPLE_VALUE

#: A plain value's tokens: a run of numbers in a list (``1, 2, 3`` as one token), a run of simple pairs in a map
#: (``"a": 1, "b": "x"``), then single tokens.
_PLAIN = re.compile(
    _WS
    + r'(?:(?P<run>'
    + _NUM
    + r'(?:'
    + _WS
    + ','
    + _WS
    + _NUM
    + r'){1,'
    + str(_RUN)
    + r'}+)|(?P<pairs>'
    + _PAIR
    + r'(?:'
    + _WS
    + ','
    + _WS
    + _PAIR
    + r'){1,'
    + str(_PAIR_RUN)
    + r'}+)'
    + _SCALARS
    + r')',
    re.S,
)

#: One pair of a pair run, its key's text captured: the run's keys, in order.
_PAIR_KEYS = re.compile(r'"([^"\\\x00-\x1f]*)"' + _WS + ':' + _WS + _SIMPLE_VALUE + _WS + ',?' + _WS)

#: The whitespace a pair run's text between its strings may hold, deleted (``str.translate``).
_DROP_WHITESPACE = str.maketrans('', '', ' \t\n\r')

#: Digits past the integer limit (``%d`` filled in).
_LONG_DIGITS = '[0-9]{%d}'

#: The text between two strings of a compact pair run that is an integer ``-0`` value, and how it is written: the
#: value after a key with the next key's comma, or the run's last value.
_PAIR_NEGATIVE_ZERO = {':-0,': ':0,', ':-0': ':0'}

#: An annotated value's tokens: single tokens only (an annotation may follow any one number).
_ANNOTATED = re.compile(_WS + r'(?:' + _SCALARS[1:] + r')', re.S)

_WHITESPACE = re.compile(r'[ \t\n\r]+')
_NEGATIVE_ZERO = re.compile(r'(?<![0-9.])-0(?![0-9.eE])')
_SURROGATE = re.compile('[\ud800-\udfff]')
_SEPARATORS = (',', ':')

#: The widths of a str by its widest character: the bytes a character in the str (its kind), and the most UTF-8
#: bytes one character of that kind takes (what ``str.encode`` allocates a character before it trims)
_ASCII = (1, 1)
_LATIN1 = (1, 2)
_BMP = (2, 3)
_ASTRAL = (4, 4)

_PAST_LATIN1 = re.compile('[\u0100-\U0010ffff]')
_PAST_BMP = re.compile('[\U00010000-\U0010ffff]')

#: A ``\u`` escape's text whose character is a surrogate (half of a character past the BMP), past Latin-1, or past
#: ASCII. Each starts with its literal ``\u``, so it is searched at C speed; what it finds may be no escape (an escaped
#: backslash before ``u00e9``), which :func:`_escapes` tells by the backslashes before it
_ESCAPE_ASTRAL = re.compile(r'\\u[dD][89abAB][0-9a-fA-F]{2}')
_ESCAPE_BMP = re.compile(r'\\u(?!00)[0-9a-fA-F]{4}')
_ESCAPE_LATIN1 = re.compile(r'\\u00[89a-fA-F][0-9a-fA-F]')

#: Look-alikes of an escape (or backslashes before one) past which one is taken to be there, which errs high
_ESCAPE_TRIES = 64


class Fallback(Exception):
    """This path is not sure of the answer: the row is shaped the old way, which gives it (its reply or its error)."""


class OverBound(Fallback):
    """
    What the writer would hold for the row was refused as more than one operation may hold: the old path's own bound decides.

    ``grow`` raises it (the door turns its too-large refusal into this), so
    a row the old path's bound fits is answered the old way, as it was
    before this writer, and one it does not fit is refused there in the same words.
    """


class _Annotated(Exception):
    """A plain value's tokens met an annotation: the value is parsed as an annotated one."""


def _digits_limit() -> int:
    """The longest integer text Python converts (0: no limit)."""
    get = getattr(sys, 'get_int_max_str_digits', None)
    return get() if get is not None else 0


def _float_json(token: str) -> str:
    """A float token as ``json.dumps`` writes ``float(token)``."""
    value = float(token)
    if value != value:
        return 'NaN'
    if value == float('inf'):
        return 'Infinity'
    if value == float('-inf'):
        return '-Infinity'
    return float.__repr__(value)


def _number_json(token: str, limit: int) -> str:
    """A number token as ``json.dumps(json.loads(token))`` writes it."""
    if '.' in token or 'e' in token or 'E' in token:
        return _float_json(token)
    if limit and len(token.lstrip('-')) > limit:
        # int() refuses it: the old path answers with its error
        raise Fallback('an integer past the digit limit')
    return '0' if token == '-0' else token


def _string_value(token: str) -> str:
    """A string token's value, as ``json.loads`` reads it; a lone surrogate (which no reply can encode) falls back."""
    if '\\' not in token:
        return token[1:-1]
    value = scanstring(token, 1, True)[0]
    if _SURROGATE.search(value):
        raise Fallback('a lone surrogate')
    return value


def _string_json(token: str) -> str:
    """A string token as ``json.dumps(json.loads(token), ensure_ascii=False)`` writes it."""
    if '\\' not in token:
        return token
    return encode_basestring(_string_value(token))


class _Out:
    """
    The row's JSON as it is written: small pieces gathered into chunks, its length kept, its memory reserved ahead.

    What is reserved (:meth:`plan`) is the most of five peaks, each measured
    with tracemalloc, for the ``M`` characters planned, each value's ``n``
    characters at its own kind ``w`` and UTF-8 width ``u``, and the row's
    widest ``W`` and ``U``:

    * ``3 * sum(n * w)``: a value being written, beside what is written
      before it: a pair run's text, its pieces and their join, or a string's
      text, its decoded value and that written again.
    * ``sum(n * w) + M * W``: the chunks and their join, one str of the
      row's widest kind (an ASCII value beside one emoji is held at four
      bytes a character).
    * ``M * (W + U)``: that str and its UTF-8, which ``str.encode``
      allocates at ``U`` bytes a character before it trims.
    * ``2 * sum(n * u)``: the UTF-8 and the ``RawJSON`` copied from it.
    * ``2 * sum(n * w) + sum(n * u)``: a map's key being checked, beside
      what is written before it: its text, its value (kept to the map's
      end) and its UTF-8 (AGE's order); a CJK key holds 7 bytes a character.

    Attributes:
        length: The characters written.
        tentative: The value being written may be read again as an annotated one, whose reply can be shorter: past
            the reply cap, :class:`Fallback` (the value is read again), never the cap's refusal.
    """

    __slots__ = (
        '_pieces',
        '_pending',
        '_chunks',
        '_gathered',
        'length',
        'tentative',
        '_planned',
        '_narrow',
        '_utf8',
        '_kind',
        '_encoded',
        '_held',
        '_reserved',
        '_grow',
        '_room',
        '_over',
    )

    def __init__(self, grow: Callable[[int], None], room: int, over: Callable[[], Exception]) -> None:
        self._pieces: List[str] = []
        # The characters of the pieces not yet joined into a chunk
        self._pending = 0
        self._chunks: List[str] = []
        # The chunks before this one were gathered (:meth:`_gather`)
        self._gathered = 0
        self.length = 0
        self.tentative = False
        # Characters planned (M); bytes of them at each value's own kind (sum n * w) and UTF-8 width (sum n * u);
        # the row's widest kind (W) and UTF-8 width (U); bytes held beside the output (an annotated parse)
        self._planned = 0
        self._narrow = 0
        self._utf8 = 0
        self._kind = 1
        self._encoded = 1
        self._held = 0
        self._reserved = 0
        self._grow = grow
        self._room = room
        self._over = over

    def plan(self, chars: int, widths: Tuple[int, int]) -> None:
        """
        Reserve for ``chars`` more characters of output of the given widths (kind, UTF-8), before they are written.

        The whole row is charged at its widest kind as soon as any value is
        that wide, the characters planned before it included.
        """
        kind, encoded = widths
        self._planned += chars
        self._narrow += chars * kind
        self._utf8 += chars * encoded
        if kind > self._kind:
            self._kind = kind
        if encoded > self._encoded:
            self._encoded = encoded
        self._reserve()

    def hold(self, size: int) -> None:
        """Reserve ``size`` bytes held beside the output while the row is written (an annotated value's parse)."""
        self._held += size
        self._reserve()

    def _reserve(self) -> None:
        planned, narrow = self._planned, self._narrow
        want = self._held + max(
            3 * narrow,
            narrow + planned * self._kind,
            planned * (self._kind + self._encoded),
            2 * self._utf8,
            2 * narrow + self._utf8,
        )
        if want > self._reserved:
            self._grow(want - self._reserved)
            self._reserved = want

    def add(self, piece: str) -> None:
        """Write a piece; past what was planned, plan a quarter more first, at the row's widest; past the reply cap, refuse."""
        size = len(piece)
        self.length += size
        if self.length > self._planned:
            self.plan(max(self.length - self._planned, self._planned // 4, 64 * 1024), (self._kind, self._encoded))
        if self.length > self._room:
            raise self._past_room()
        # Joined by their characters too, never by their count only: a wrap's split copies at most _GATHERED
        # characters, and a longer piece is a chunk of its own, which a split never copies (a map starts between
        # pieces, so a cut in it lands at its edge)
        if self._pending + size > _GATHERED:
            self._flush()
        pieces = self._pieces
        pieces.append(piece)
        self._pending += size
        if len(pieces) >= _PIECES or self._pending > _GATHERED:
            self._flush()

    def _past_room(self) -> Exception:
        """What passing the reply cap raises: the cap's refusal, or :class:`Fallback` while the value is tentative."""
        return Fallback('past the reply room, as plain text') if self.tentative else self._over()

    def _flush(self) -> None:
        if self._pieces:
            self._chunks.append(''.join(self._pieces))
            self._pieces.clear()
            self._pending = 0

    def insert(self, at: int, piece: str) -> None:
        """Write ``piece`` at character ``at`` of what is written (an object's ``$object`` wrap, found at its close)."""
        self._flush()
        # Walked from the end: the point is where the object that just closed began, so it lies in the last chunks
        # and a row of many wrapped objects is written in linear time. Once flushed, the chunks hold all ``length``
        # characters written.
        offset = self.length
        chunks = self._chunks
        for index in range(len(chunks) - 1, -1, -1):
            chunk = chunks[index]
            offset -= len(chunk)
            if offset <= at:
                if index < self._gathered:
                    # In what was gathered: its two more strs are held to the row's end, so they are reserved first
                    self.hold(2 * _CHUNK_BYTES)
                    self._gathered += 2
                cut = at - offset
                chunks[index : index + 1] = [chunk[:cut], piece, chunk[cut:]]
                break
        else:
            chunks.insert(0, piece)
        self.length += len(piece)
        if self.length > self._room:
            raise self._past_room()
        if len(chunks) - self._gathered >= _CHUNKS:
            self._gather()

    def _gather(self) -> None:
        """
        Join the small chunks written since the last gathering into chunks of up to :data:`_GATHERED` characters.

        Each wrap splits a chunk in three, so a row of many wrapped maps
        would keep about three small strs a map alive to its end, each
        holding more than its characters. A chunk longer than
        :data:`_GATHERED` is kept as it is (never copied); each character of
        the rest is copied once.
        """
        chunks = self._chunks
        gathered: List[str] = []
        group: List[str] = []
        size = 0
        for chunk in chunks[self._gathered :]:
            if group and size + len(chunk) > _GATHERED:
                gathered.append(''.join(group))
                group = []
                size = 0
            group.append(chunk)
            size += len(chunk)
        if group:
            gathered.append(''.join(group))
        del group
        chunks[self._gathered :] = gathered
        self._gathered = len(chunks)

    def truncate(self, at: int) -> None:
        """Drop what was written past character ``at`` (a value read again as an annotated one)."""
        self._flush()
        kept: List[str] = []
        offset = 0
        for chunk in self._chunks:
            if offset + len(chunk) <= at:
                kept.append(chunk)
            else:
                kept.append(chunk[: at - offset])
                break
            offset += len(chunk)
        self._chunks = kept
        self._gathered = min(self._gathered, len(kept))
        self.length = at

    def finish(self) -> RawJSON:
        """
        The row's JSON, its UTF-8 length checked against the reply cap before the copy that makes it.

        Raises:
            Exception: ``over()``, the reply cap's refusal.
        """
        self._flush()
        chunks, self._chunks = self._chunks, []
        size = sum(len(chunk) if chunk.isascii() else len(chunk.encode('utf-8', 'surrogatepass')) for chunk in chunks)
        if size > self._room:
            raise self._over()
        text = ''.join(chunks)
        del chunks
        # Encoded first, the str let go, then copied once into the RawJSON: RawJSON(text, 'utf-8') would hold the
        # str, a temporary bytes and the RawJSON at once (a bytes subclass is built by copying a bytes)
        raw = text.encode('utf-8')
        del text
        return RawJSON(raw)


def _plain(text: str, out: _Out, check: Optional[Callable[[], None]], limit: int) -> None:
    """
    Write one plain value (JSON) as the reply writes ``json.loads(text)``.

    Raises:
        _Annotated: An annotation outside a string: the value is an annotated one.
        Fallback: Text that is not JSON, a repeated key, an integer past the digit limit, a lone surrogate, nesting
            past :data:`MAX_DEPTH`.
    """
    # Each open container: [is_map, entries, keys seen (the first KEYS_KEPT), where it started, its first key, its
    # last key's order, whether its keys came in order so far]
    stack: List[list] = []
    # 0 a value, 1 a value or ']', 2 a key or '}', 3 a key, 4 ':', 5 ',' or the close, 6 nothing (the end)
    expect = 0
    tokens = 0
    due = _CHECK_EVERY
    for match in _PLAIN.finditer(text):
        kind = match.lastgroup
        token = match.group(kind)
        # A run counts each number or pair it holds (a comma in a pair's string counts too, which checks sooner), so
        # a long list of numbers is checked as often as the same list token by token
        tokens += token.count(',') + 1 if kind == 'run' or kind == 'pairs' else 1
        if check is not None and tokens >= due:
            check()
            due = tokens + _CHECK_EVERY
        if kind == 'a':
            raise _Annotated()
        if expect == 4:
            if token != ':' or kind != 'p':
                raise Fallback('not agtype')
            out.add(':')
            expect = 0
            continue
        if expect in (2, 3):
            if kind == 's':
                if len(token) > _PAIR_KEY + 2 and '\\' in token:
                    # A long key with an escape holds its text, its value (kept by its map), its UTF-8, a second
                    # value and that written again at once, past what was reserved: the old path's bound decides
                    raise Fallback('a long key with an escape')
                frame = stack[-1]
                key = _string_value(token)
                _unique(frame, key)
                if not frame[1]:
                    frame[4] = key
                out.add(_string_json(token))
                expect = 4
                continue
            if kind == 'pairs':
                out.add(_pairs_json(stack[-1], token, limit))
                expect = 5
                continue
            if expect == 2 and token == '}' and kind == 'p':
                stack.pop()
                out.add('}')
                expect = _closed(stack)
                continue
            raise Fallback('not agtype')
        if expect == 5:
            frame = stack[-1]
            if kind == 'p' and token == ',':
                out.add(',')
                expect = 3 if frame[0] else 0
                continue
            if kind == 'p' and token == ('}' if frame[0] else ']'):
                stack.pop()
                if frame[0] and frame[1] == 1 and frame[4] in ESCAPED_KEYS:
                    # A map of one key that reads as a tag: written inside the escape, as encode_value writes it
                    out.insert(frame[3], _WRAP)
                    out.add('}}')
                else:
                    out.add(token)
                expect = _closed(stack)
                continue
            raise Fallback('not agtype')
        if expect == 6:
            raise Fallback('not agtype')
        # A value (expect 0, or 1 in a list that may close)
        if kind == 'p':
            if token == '{' or token == '[':
                if len(stack) >= MAX_DEPTH:
                    raise Fallback('nested too deeply')
                is_map = token == '{'
                stack.append([is_map, 0, set() if is_map else None, out.length, None, None, True])
                out.add(token)
                expect = 2 if is_map else 1
                continue
            if token == ']' and expect == 1:
                stack.pop()
                out.add(']')
                expect = _closed(stack)
                continue
            raise Fallback('not agtype')
        if kind == 's':
            out.add(_string_json(token))
        elif kind == 'n':
            out.add(_number_json(token, limit))
        elif kind == 'k':
            out.add(token)
        elif kind == 'run':
            if not stack or stack[-1][0]:
                raise Fallback('not agtype')
            out.add(_run_json(token, limit))
        else:
            raise Fallback('not agtype')
        expect = _closed(stack)
    if expect != 6:
        raise Fallback('not agtype')


def _key_order(key: str) -> tuple:
    """A key's place in an agtype map's order (jsonb's): its UTF-8 length, then its bytes."""
    raw = key.encode('utf-8', 'surrogatepass')
    return (len(raw), raw)


def _unique(frame: list, key: str) -> None:
    """
    Refuse a map's repeated key, in memory that does not grow with the map.

    AGE writes a map's keys in jsonb's order (length, then bytes), each once,
    so a map in that order can repeat none: past the first :data:`KEYS_KEPT`
    keys only that order is kept. The first keys are held too, so a map
    written in any order (a test's, a hand-made value's) is still checked;
    one past them out of order is not sure, and falls back.

    Raises:
        Fallback: A repeated key, or a map out of order past the keys held.
    """
    order = _key_order(key)
    last = frame[5]
    if last is not None and not order > last:
        frame[6] = False
    frame[5] = order
    seen = frame[2]
    if seen is not None:
        if key in seen:
            raise Fallback('a repeated key')
        if len(seen) < KEYS_KEPT:
            seen.add(key)
            return
        if not frame[6]:
            raise Fallback('a large map out of order')
        frame[2] = None
        return
    if not frame[6]:
        raise Fallback('a large map out of order')


def _pairs_json(frame: list, run: str, limit: int) -> str:
    """
    A run of simple pairs in a map (``"a": 1, "b": "x"``) as the reply writes them, in one piece.

    The keys are checked as one at a time would check them (:func:`_unique`):
    the map's first keys one by one while they are held, the rest for AGE's
    order at C speed (each key's length, zero-padded, then the key, compared
    with the next).

    The run is written from its structure, never from a pattern over its
    whole text: its strings hold no quote and no backslash, so split at the
    quotes, the odd pieces are the strings (copied as they are) and the even
    pieces are what lies between them, which is all a value that is not a
    string can be: the run's start (``''``), a key's colon before a string
    value (``:``), a string value's comma before the next key (``,``), a
    key's colon, its value and the next key's comma (``:1,``), or the last
    value (``:1``). The even pieces lose their whitespace, and one that is
    exactly ``:-0,`` or ``:-0`` (an integer ``-0``) is written ``:0,`` or
    ``:0``. A string's text (a key's or a value's) is never changed, even
    one that begins ``:-0,``.

    Raises:
        Fallback: A repeated key, a large map out of order, an integer past the digit limit.
    """
    keys = _PAIR_KEYS.findall(run)
    if not frame[1]:
        frame[4] = keys[0]
    index = 0
    while frame[2] is not None and index < len(keys):
        _unique(frame, keys[index])
        index += 1
    rest = keys[index:] if index else keys
    if rest:
        if not frame[6]:
            raise Fallback('a large map out of order')
        if run.isascii():
            if frame[5] is not None and not _key_order(rest[0]) > frame[5]:
                raise Fallback('a large map out of order')
            ordered = list(map(operator.add, map('{:010d}'.format, map(len, rest)), rest))
            if not all(map(operator.lt, ordered, ordered[1:])):
                raise Fallback('a large map out of order')
            del ordered
            frame[5] = _key_order(rest[-1])
        else:
            for key in rest:
                _unique(frame, key)
    frame[1] += len(keys)
    del keys, rest
    if limit and re.search(_LONG_DIGITS % (limit + 1), run):
        raise Fallback('an integer past the digit limit')
    parts = run.split('"')
    if '\t' in run or '\n' in run or '\r' in run:
        # A run's strings hold no control character, so a tab or a line break is between strings
        between = [part.translate(_DROP_WHITESPACE) for part in parts[0::2]]
    else:
        # AGE writes single spaces: str.replace drops them faster
        between = list(map(str.replace, parts[0::2], repeat(' '), repeat('')))
    if '-0' in run:
        zero = _PAIR_NEGATIVE_ZERO.get
        between = [zero(part, part) for part in between]
    parts[0::2] = between
    del between
    written = '"'.join(parts)
    del parts
    return written


def _closed(stack: List[list]) -> int:
    """A value is complete: counted in its container, and what may follow it."""
    if not stack:
        return 6
    stack[-1][1] += 1
    return 5


def _run_json(token: str, limit: int) -> str:
    """A run of numbers in a list (``1, 2, 3``) as the reply writes them, in one piece."""
    run = _WHITESPACE.sub('', token)
    if '.' in run or 'e' in run or 'E' in run:
        return ','.join(_number_json(number, limit) for number in run.split(','))
    if limit and re.search(_LONG_DIGITS % (limit + 1), run):
        raise Fallback('an integer past the digit limit')
    return _NEGATIVE_ZERO.sub('0', run)


def _annotated(text: str, check: Optional[Callable[[], None]], limit: int) -> Any:
    """
    Parse one annotated value into the objects the vendored visitor builds (``Vertex``, ``Edge``, ``Path``, ``Decimal``).

    Raises:
        Fallback: Over the annotated bounds, text that is not agtype, an annotation on a value of the wrong shape,
            an integer past the digit limit, a lone surrogate, nesting past :data:`MAX_DEPTH`.
    """
    try:
        _check_value_bytes(text)
    except AgtypeTooLarge:
        raise Fallback('over the annotated bound') from None
    # Each open container: [value (dict or list), the pending key, its text pieces (for ::numeric), ...]
    stack: List[list] = []
    expect = 0
    # The value just complete and its text, which an annotation may still change
    pending: Optional[list] = None
    tokens = 0
    due = _CHECK_EVERY
    top: List[Any] = []
    for match in _ANNOTATED.finditer(text):
        kind = match.lastgroup
        token = match.group(kind)
        # ANTLR's count: '-Infinity' and '::name' are two tokens each
        tokens += 2 if (kind == 'a' or (kind == 'k' and token == '-Infinity')) else 1
        if tokens >= MAX_AGTYPE_TOKENS - _CHECK_EVERY:
            raise Fallback('over the annotated token bound')
        # Reached or passed: a two-token step can pass a checkpoint without landing on it
        if check is not None and tokens >= due:
            check()
            due = tokens + _CHECK_EVERY
        if kind == 'a':
            if pending is None or pending[2]:
                raise Fallback('not agtype')
            pending[0] = _annotate(token[2:], pending)
            pending[2] = True
            continue
        if pending is not None:
            _place(stack, top, pending[0])
            pending = None
            expect = 6 if not stack else 5
        if expect == 4:
            if token != ':' or kind != 'p':
                raise Fallback('not agtype')
            expect = 0
            continue
        if expect in (2, 3):
            if kind == 's':
                stack[-1][1] = _string_value(token)
                expect = 4
                continue
            if expect == 2 and token == '}' and kind == 'p':
                pending = [stack.pop()[0], None, False, True]
                continue
            raise Fallback('not agtype')
        if expect == 5:
            is_map = isinstance(stack[-1][0], dict)
            if kind == 'p' and token == ',':
                expect = 3 if is_map else 0
                continue
            if kind == 'p' and token == ('}' if is_map else ']'):
                pending = [stack.pop()[0], None, False, True]
                continue
            raise Fallback('not agtype')
        if expect == 6:
            raise Fallback('not agtype')
        if kind == 'p':
            if token in '{[':
                if len(stack) >= MAX_DEPTH:
                    raise Fallback('nested too deeply')
                stack.append([{} if token == '{' else [], None])
                expect = 2 if token == '{' else 1
                continue
            if token == ']' and expect == 1:
                pending = [stack.pop()[0], None, False, True]
                continue
            raise Fallback('not agtype')
        if kind == 's':
            pending = [_string_value(token), None, False, True]
        elif kind == 'n':
            if '.' in token or 'e' in token or 'E' in token:
                pending = [float(token), token, False, False]
            else:
                if limit and len(token.lstrip('-')) > limit:
                    raise Fallback('an integer past the digit limit')
                pending = [int(token), token, False, False]
        elif kind == 'k':
            number = {'NaN': float('nan'), 'Infinity': float('inf'), '-Infinity': float('-inf')}.get(token)
            if number is not None:
                pending = [number, token, False, False]
            else:
                pending = [{'true': True, 'false': False, 'null': None}[token], None, False, True]
        else:
            raise Fallback('not agtype')
    if pending is not None:
        _place(stack, top, pending[0])
        expect = 6 if not stack else 5
    if expect != 6 or len(top) != 1:
        raise Fallback('not agtype')
    return top[0]


def _place(stack: List[list], top: List[Any], value: Any) -> None:
    """A complete value into its container (a map's pending key: its last value, in its first place), or the top."""
    if not stack:
        top.append(value)
        return
    frame = stack[-1]
    if isinstance(frame[0], dict):
        frame[0][frame[1]] = value
    else:
        frame[0].append(value)


def _annotate(name: str, pending: list) -> Any:
    """What the vendored visitor makes of a value annotated ``name`` (``handleAnnotatedValue``); a wrong shape falls back."""
    value, number_text = pending[0], pending[1]
    if name == 'numeric':
        if number_text is None:
            raise Fallback('::numeric on a value that is not a number')
        return Decimal(number_text)
    if name == 'vertex':
        if not isinstance(value, dict):
            raise Fallback('::vertex on a value that is not a map')
        vertex = Vertex()
        vertex.id = value.get('id')
        vertex.label = value.get('label')
        vertex.properties = value.get('properties') or {}
        return vertex
    if name == 'edge':
        if not isinstance(value, dict):
            raise Fallback('::edge on a value that is not a map')
        edge = Edge()
        edge.id = value.get('id')
        edge.label = value.get('label')
        edge.end_id = value.get('end_id')
        edge.start_id = value.get('start_id')
        edge.properties = value.get('properties') or {}
        return edge
    if name == 'path':
        if not isinstance(value, list):
            raise Fallback('::path on a value that is not a list')
        return Path(value)
    return value


def _escapes(pattern: re.Pattern, text: str) -> bool:
    """
    Whether ``text`` holds an escape ``pattern`` finds: one whose backslash is not itself escaped (an even run before it).

    Past :data:`_ESCAPE_TRIES` look-alikes, or that many backslashes before
    one, an escape is taken to be there (the output is charged wider, never
    narrower).
    """
    for tries, match in enumerate(pattern.finditer(text)):
        if tries >= _ESCAPE_TRIES:
            return True
        start = at = match.start()
        while at and text[at - 1] == '\\':
            at -= 1
            if start - at > _ESCAPE_TRIES:
                return True
        if not (start - at) % 2:
            return True
    return False


def _widths(text: str) -> Tuple[int, int]:
    """
    The widths (kind, UTF-8) of the output written from ``text``: its own widest character, or a ``\\u`` escape's.

    The output's characters are the text's own and those its ``\\u``
    escapes decode to (``json``'s writer leaves every character from U+007F
    up as it is). ``isascii`` is a flag; the rest are searches in C, only
    for text that holds such a character or the two characters ``\\u``. An
    escaped backslash before a ``u`` (``C:\\users``) is no escape.
    """
    if text.isascii():
        widths = _ASCII
    elif _PAST_BMP.search(text):
        return _ASTRAL
    elif _PAST_LATIN1.search(text):
        widths = _BMP
    else:
        widths = _LATIN1
    if '\\u' not in text:
        return widths
    if _escapes(_ESCAPE_ASTRAL, text):
        return _ASTRAL
    if widths[0] == 1 and _escapes(_ESCAPE_BMP, text):
        return _BMP
    if widths is _ASCII and _escapes(_ESCAPE_LATIN1, text):
        return _LATIN1
    return widths


def _value(text: str, out: _Out, check: Optional[Callable[[], None]], limit: int, bound: Callable[[str], int]) -> None:
    """Write one column's agtype text: plain when it is JSON, else annotated; :class:`Fallback` when not sure."""
    start = out.length
    out.plan(len(text), _widths(text))
    if '::' in text:
        # Tentative: an annotated value's reply can be shorter than its plain text (a long integer ::numeric is
        # Infinity), so the reply cap is checked on what it is written as, never on this pass
        out.tentative = True
        try:
            _plain(text, out, check, limit)
            return
        except OverBound:
            # Refused for its size: the old path's own bound decides, never the annotated parse
            raise
        except (_Annotated, Fallback):
            # An annotation, or what the plain writer is not sure of in a text that may hold one: read as agtype
            # (JSON reads the same there), which is held to the annotated bounds and falls back itself when not sure
            out.truncate(start)
        finally:
            out.tentative = False
    else:
        _plain(text, out, check, limit)
        return
    # Annotated: what the old path's parse built, now without ANTLR (bounded: MAX_AGTYPE_VALUE_BYTES); held twice, the
    # objects and what writes them, beside the output planned for its text
    out.hold(2 * bound(text))
    value = _annotated(text, check, limit)
    written = json.dumps(encode_value(_to_plain(value)), separators=_SEPARATORS, ensure_ascii=False, default=str)
    del value
    if _SURROGATE.search(written):
        raise Fallback('a lone surrogate')
    out.add(written)


def row_json(
    names: Sequence[str],
    values: Sequence[Any],
    *,
    grow: Callable[[int], None],
    room: int,
    over: Callable[[], Exception],
    bound: Callable[[str], int],
    check: Optional[Callable[[], None]] = None,
) -> RawJSON:
    """
    One graph row's reply JSON from its values' agtype text: the bytes the old path writes, or :class:`Fallback`.

    The row is ``{column: value}`` as ``decode_row`` names its columns
    (``col<i>`` past the plan's names), written as
    ``json.dumps(encode_rows([decode_row(...)])[0])`` writes it, compact.

    Args:
        names: The plan's column names.
        values: The row's values as the cursor gave them: agtype text, or None for NULL.
        grow: Called with more bytes before the output passes what it reserved. It may refuse by raising:
            :class:`OverBound` for more than one operation may hold (the row goes to the old path, whose own bound
            decides), anything else as it is (a wait that ran out).
        room: The reply bytes the result has left under its cap.
        over: The reply cap's refusal, raised when the row passes ``room``.
        bound: The most an annotated value's parse holds, from its text (the door's shaping bound).
        check: The caller's deadline, run every 1,024 tokens.

    Returns:
        The row's JSON.

    Raises:
        Fallback: Not sure of the answer, or :class:`OverBound` from ``grow``: the caller shapes the row the old way.
    """
    limit = _digits_limit()
    columns = [names[index] if index < len(names) else f'col{index}' for index in range(len(values))]
    if len(set(columns)) != len(columns):
        raise Fallback('a repeated column name')
    out = _Out(grow, room, over)
    # The row's braces, and its escape when its one column is named as a tag, planned as they are (the growth past
    # what was planned is a quarter more at the least, for a value written longer than its text)
    wrap = _WRAP if len(columns) == 1 and columns[0] in ESCAPED_KEYS else ''
    out.plan(2 + (len(wrap) + 1 if wrap else 0), _ASCII)
    out.add('{')
    for index, (column, text) in enumerate(zip(columns, values)):
        name = ('{}:' if not index else ',{}:').format(encode_basestring(column))
        # A column's name is output too: an emoji alias makes the whole row four bytes a character
        out.plan(len(name), _widths(name))
        out.add(name)
        if text is None:
            out.plan(4, _ASCII)
            out.add('null')
        elif text.__class__ is str:
            _value(text, out, check, limit, bound)
        else:
            raise Fallback('a value that is not text')
    out.add('}')
    if wrap:
        out.insert(0, wrap)
        out.add('}')
    return out.finish()


__all__ = ['KEYS_KEPT', 'MAX_DEPTH', 'Fallback', 'OverBound', 'row_json']
