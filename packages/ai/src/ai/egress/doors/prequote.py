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
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Large bound lists written by the door itself, in chunks, as psycopg2 writes them (Doors Audit DA-11, Status).

psycopg2 writes a bound list (``ARRAY[...]``) in one C call that holds the
interpreter for all of it: one execute of ``[[0] * 30_000_000]`` held it for
19.5 s, and every other tenant's door call in the process waited. A list
with :data:`PREQUOTE_ELEMENTS` elements or more (counted through nested
lists) is written here instead, in Python, element by element, giving up the
interpreter every :data:`PREQUOTE_CHUNK` elements and looking at the
operation's deadline, into the exact bytes psycopg2 would have written. The
result is a :class:`PreQuoted`, which psycopg2 puts in place as it stands
(its ``__conform__``): its own work on the value is one copy.

The bytes are psycopg2's own (2.9: ``ARRAY[...]``, a negative number after a
space, ``'NaN'::float`` and the infinities, ``'NaN'::numeric`` for every
non-finite Decimal, ``'{}'`` for an empty list and ``ARRAY[]`` inside one,
``'{NULL,...}'`` for a list of only NULLs at any depth). Numbers, bools and
NULL are written here; every other element (a string, bytes, a date, JSON)
goes through psycopg2's own adapter prepared on the connection, so its
quoting and encoding are the driver's own. The tests hold the two writings to
byte equality.

Nothing is refused for its size: a list costs its own operation its own
time, within its deadline, and no other operation any. Every step yields and
looks at the deadline at the same pace, the NULL-literal pass (one pass,
bottom-up, no recursion) as much as the writing (Review 327i M3). A list
nested past :data:`MAX_LIST_DEPTH` levels (PostgreSQL's array dimensions) is
refused in words before anything is written, at any size.
"""

import math
import time
from decimal import Decimal
from typing import Any, Callable, List, Optional, Set

#: A bound list is written here once it holds this many elements in all (nested lists counted): below it psycopg2's
#: own call is short enough to hold the interpreter.
PREQUOTE_ELEMENTS = 10_000

#: Elements written between giving up the interpreter and looking at the deadline.
PREQUOTE_CHUNK = 10_000

#: The plain scalar types written here; any other element goes through psycopg2's adapter.
_PLAIN = (bool, int, float, Decimal, type(None))


class PreQuoted:
    """
    A bound list already written as psycopg2 writes it: psycopg2 puts :attr:`quoted` in place as it stands.

    Attributes:
        quoted: The list's bytes in the statement.
        standin: The bytes the wire re-check reads in its place, or None to read :attr:`quoted` itself: a list of
            only numbers, bools and NULLs is read as its first element alone (its length cannot change the
            statement's shape; ``wire_check_values``).
    """

    __slots__ = ('quoted', 'standin')

    def __init__(self, quoted: bytes, standin: Optional[bytes]) -> None:
        """Keep the bytes and the re-check's stand-in."""
        self.quoted = quoted
        self.standin = standin

    def __conform__(self, protocol: Any) -> 'PreQuoted':
        """psycopg2's adaptation protocol: this object is its own adapter."""
        return self

    def getquoted(self) -> bytes:
        """The bytes psycopg2 puts in the statement."""
        return self.quoted


def count_elements(value: Any, limit: int = PREQUOTE_ELEMENTS) -> int:
    """
    The elements of a list, nested lists counted through, up to ``limit`` (the count stops once it is reached).

    Args:
        value: The bound value.
        limit: Where counting stops.

    Returns:
        The count, at most ``limit``; 0 for a value that is not a list.
    """
    if type(value) is not list:
        return 0
    total = 0
    stack = [value]
    while stack and total < limit:
        current = stack.pop()
        total += len(current)
        stack.extend(item for item in current if type(item) is list)
    return min(total, limit)


def _number(value: Any) -> str:
    """A number, bool or NULL as psycopg2 writes it."""
    if value is None:
        return 'NULL'
    if value is True:
        return 'true'
    if value is False:
        return 'false'
    if type(value) is float:
        if math.isnan(value):
            return "'NaN'::float"
        if math.isinf(value):
            return "'Infinity'::float" if value > 0 else "'-Infinity'::float"
        text = repr(value)
    elif type(value) is Decimal:
        if not value.is_finite():
            return "'NaN'::numeric"
        text = str(value)
    else:
        text = str(value)
    # psycopg2 puts a space before a minus, so "- -1" never becomes a comment
    return ' ' + text if text.startswith('-') else text


#: The most levels a bound list may nest: a PostgreSQL array has at most 6 dimensions (MAXDIM), so a deeper list can
#: never be taken by the server. Checked before anything is written or sent, on every bound list whatever its size
#: (:func:`prequote_values`), without recursion, so no depth reaches the interpreter's recursion limit (Review 327i M3).
MAX_LIST_DEPTH = 6

#: The words of a list past :data:`MAX_LIST_DEPTH`.
TOO_DEEP = (
    f'A bound list nests more than {MAX_LIST_DEPTH} levels deep, and a PostgreSQL array has at most '
    f"{MAX_LIST_DEPTH} dimensions (MAX_LIST_DEPTH, the server's MAXDIM): nothing was sent."
)


def check_depth(value: Any) -> None:
    """
    Refuse a bound list nested past :data:`MAX_LIST_DEPTH`, walking its lists without recursion.

    For a list below :data:`PREQUOTE_ELEMENTS` elements (at most that many
    lists to walk); a larger one is checked by :func:`prequote`'s own pass,
    which yields and looks at the deadline as it goes.

    Args:
        value: The bound value; anything that is no list passes.

    Raises:
        ValueError: The list nests too deep (:data:`TOO_DEEP`).
    """
    if type(value) is not list:
        return
    stack = [(value, 1)]
    while stack:
        items, depth = stack.pop()
        for item in items:
            if type(item) is list:
                if depth + 1 > MAX_LIST_DEPTH:
                    raise ValueError(TOO_DEEP)
                stack.append((item, depth + 1))


def _null_lists(value: List[Any], tick: Callable[[], None]) -> Set[int]:
    """
    Every list under ``value`` (itself included) psycopg2 writes as ``'{NULL,...}'``, by identity, in one pass.

    psycopg2's rule, at each list: non-empty, and each element NULL or a
    list it writes that way (an empty list inside makes it ``ARRAY[...]``).
    The pass visits each element once, bottom-up, with no recursion
    (Review 327i M3: the earlier scan ran again at every nesting level, with
    no deadline), calling ``tick`` at each element and refusing a list past
    :data:`MAX_LIST_DEPTH`.

    Args:
        value: The bound list.
        tick: Called once an element; yields and looks at the deadline every chunk.

    Returns:
        The ids of the lists written as NULL literals.

    Raises:
        ValueError: The list nests too deep (:data:`TOO_DEEP`).
    """
    nulls: Set[int] = set()
    # A frame: the list, the next element's index, its depth, and whether it is a NULL literal so far
    stack: List[List[Any]] = [[value, 0, 1, bool(value)]]
    while stack:
        frame = stack[-1]
        items, index = frame[0], frame[1]
        if index < len(items):
            frame[1] = index + 1
            item = items[index]
            tick()
            if type(item) is list:
                if frame[2] + 1 > MAX_LIST_DEPTH:
                    raise ValueError(TOO_DEEP)
                stack.append([item, 0, frame[2] + 1, bool(item)])
            elif item is not None:
                frame[3] = False
            continue
        # The list ends: a NULL literal is one in its parent's eyes too; anything else makes the parent ARRAY[...]
        stack.pop()
        if frame[3]:
            nulls.add(id(items))
        elif stack:
            stack[-1][3] = False
    return nulls


def prequote(value: List[Any], connection: Any, check: Callable[[], None]) -> PreQuoted:
    """
    Write a bound list as psycopg2 writes it, giving up the interpreter every :data:`PREQUOTE_CHUNK` elements.

    Args:
        value: The list (a Python ``list``; a tuple psycopg2 writes as ``(...)`` and is never passed here).
        connection: The psycopg2 connection the statement goes on (each non-plain element is prepared on it).
        check: Called every chunk; raises to stop (the operation's deadline).

    Returns:
        The list's bytes, and the re-check's stand-in when the list holds only numbers, bools and NULLs.
    """
    from psycopg2.extensions import adapt

    written = [0]
    plain = [True]
    # The whole list's pieces, joined a chunk at a time into ``done`` (Doors Audit: one join of 30 million pieces
    # held the interpreter for about a second; a chunk's join is short, and the last join is of a few thousand)
    pieces: List[bytes] = []
    done: List[bytes] = []

    def tick(out: List[bytes]) -> None:
        # Every chunk: the whole list's pieces so far joined, the interpreter given up to any thread waiting for
        # it, and the deadline looked at
        written[0] += 1
        if written[0] % PREQUOTE_CHUNK == 0:
            if out is pieces:
                done.append(b''.join(pieces))
                pieces.clear()
            time.sleep(0)
            check()

    def element(item: Any) -> bytes:
        if type(item) in _PLAIN:
            return _number(item).encode('ascii')
        plain[0] = False
        adapted = adapt(item)
        prepare = getattr(adapted, 'prepare', None)
        if prepare is not None:
            prepare(connection)
        return adapted.getquoted()

    def write(value: List[Any], nulls: Set[int], out: List[bytes]) -> None:
        # psycopg2's three shapes of a list: empty ('{}' at the top, ARRAY[] inside), only NULLs ('{NULL,...}', its
        # inner lists' braces unquoted inside it, quoted inside an ARRAY[...]), or ARRAY[...] of its elements. A
        # frame: the list, the next element's index, whether it is inside a NULL literal, and what closes it
        stack: List[List[Any]] = []

        def open_list(items: List[Any], top: bool, in_null: bool) -> None:
            if in_null:
                out.append(b'{')
                stack.append([items, 0, True, b'}'])
            elif not items:
                out.append(b"'{}'" if top else b'ARRAY[]')
            elif id(items) in nulls:
                out.append(b"'{")
                stack.append([items, 0, True, b"}'"])
            else:
                out.append(b'ARRAY[')
                stack.append([items, 0, False, b']'])

        open_list(value, True, False)
        while stack:
            frame = stack[-1]
            items, index, in_null = frame[0], frame[1], frame[2]
            if index == len(items):
                out.append(frame[3])
                stack.pop()
                continue
            frame[1] = index + 1
            if index:
                out.append(b',')
            item = items[index]
            if type(item) is list:
                open_list(item, False, in_null)
            else:
                out.append(b'NULL' if in_null else element(item))
            tick(out)

    # Step 1: which lists are NULL literals, in one pass that yields and looks at the deadline (and the depth)
    nulls = _null_lists(value, lambda: tick(done))
    # Step 2: the whole list, then the re-check's stand-in for a list of only plain scalars
    write(value, nulls, pieces)
    done.append(b''.join(pieces))
    quoted = b''.join(done)
    standin = None
    if plain[0]:
        first: List[bytes] = []
        path = _first_path(value)
        write(path, _null_lists(path, lambda: None), first)
        standin = b''.join(first)
    return PreQuoted(quoted, standin)


def _first_path(value: List[Any]) -> List[Any]:
    """A plain list stood in for by its first element at every level, as ``wire_check_values`` stands lists in."""
    if value and type(value[0]) is list:
        return [_first_path(value[0])]
    return value[:1]


def prequote_values(values: Any, connection: Any, check: Callable[[], None]) -> Any:
    """
    The bound values with each large list written here (:func:`prequote`); every other value as it is.

    Args:
        values: The driver's values: a dict (``{'pN': value}``), a sequence, or None.
        connection: The psycopg2 connection.
        check: Called every chunk; raises to stop.

    Returns:
        The values to send, of the same shape.

    Raises:
        ValueError: A list nests past :data:`MAX_LIST_DEPTH` (:data:`TOO_DEEP`); nothing is sent.
    """

    def one(value: Any) -> Any:
        if count_elements(value) >= PREQUOTE_ELEMENTS:
            return prequote(value, connection, check)
        # A smaller list goes to psycopg2's own adapter, which recurses per level: its depth is held here first
        check_depth(value)
        return value

    if values is None:
        return None
    if isinstance(values, dict):
        return {key: one(value) for key, value in values.items()}
    if isinstance(values, (list, tuple)):
        return type(values)(one(value) for value in values)
    return values


def wire_values(values: Any) -> Any:
    """
    The values as the wire re-check reads them: a :class:`PreQuoted` of only plain scalars is read as its stand-in.

    Args:
        values: The values to send (:func:`prequote_values`).

    Returns:
        The values to mogrify for the check.
    """

    def one(value: Any) -> Any:
        if isinstance(value, PreQuoted) and value.standin is not None:
            return PreQuoted(value.standin, None)
        return value

    if isinstance(values, dict):
        return {key: one(value) for key, value in values.items()}
    if isinstance(values, (list, tuple)):
        return type(values)(one(value) for value in values)
    return values


__all__ = [
    'MAX_LIST_DEPTH',
    'PREQUOTE_CHUNK',
    'PREQUOTE_ELEMENTS',
    'TOO_DEEP',
    'PreQuoted',
    'check_depth',
    'count_elements',
    'prequote',
    'prequote_values',
    'wire_values',
]
