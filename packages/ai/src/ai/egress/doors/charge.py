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
What a reply's bytes cost the doors' byte pool, and how long they stay counted (Doors Audit DA-13).

The pool (:mod:`.memory`) bounds what it counts; DA-13 measured that it
counted a third of what a large row really held. So, for a row the chunk
guard sends in parts, the door reserves the row's measured cost when the
row's FIRST part arrives, from the lengths the guard declares, before a
byte of it is decoded (:func:`row_charge`); and a reply keeps its bytes
counted until its frame is WRITTEN to the socket, not until the door's
operation ends (:class:`Reply`, :class:`Charge`).

The factors are the bytes the door holds at once while it turns one value
of the column's type from the guard's text into the reply's JSON, per byte
of that text, measured after the copies DA-13 named were removed (see each
constant). A value of a type not measured is charged at the json factor,
the largest.

The reply's charge (:class:`Charge`) is the operation's reservation moved,
at the operation's end, from its gate's holder to the reply
(:meth:`~.memory.DoorMemory.hand_over`): counted under the same org,
person and owner, given back when the listener has written the frame
(``DoorsService._write``) or, for a reply no listener writes (the
in-process ``answer``, a test that drives a backend), when the reply is
garbage-collected.
"""

from __future__ import annotations

import threading
from typing import Any, Iterable, List, Optional, Tuple

#: Bytes held at once per byte of a text (or other plain-string) value's guard text, while it is shaped: the
#: column's own buffer and its JSON string's UTF-8 bytes, written from it with no str (327j H1), then those bytes
#: and the row's RawJSON: two copies at any moment. With nothing json escapes in it; what escaping adds is counted
#: exactly before a byte of the JSON is written (:data:`ESCAPE_RATE`), so the charge holds for any text.
CHARGE_TEXT = 2.0

#: The same for a json or jsonb value read from its UTF-8 bytes (``database._json_json_bytes``, 327j H1): the
#: column's buffer, the tokenizer's copy of its largest token and the JSON written, then the JSON's pieces and their
#: join: three copies at once, of bytes, whatever its characters. What the JSON grows past the text's length (a
#: number json writes longer, a tag's ``{"$object":...}``) is counted as it is written (:data:`GROWTH_RATE`). A value
#: with an escape json writes otherwise is read as a str, as before, at :func:`json_text_cost`.
CHARGE_JSON = 3.0

#: The same for a bytea value, per byte of its hex text (two text bytes a value byte): the column's buffer and the
#: unhexlified bytes (1.5), then the bytes and their base64 (about 1.2), then the base64 and the row's RawJSON (1.33).
#: Each column of a chunked row has a buffer of its own (327j M2), so no column's buffer outlives its shaping.
CHARGE_BYTEA = 1.5

#: What each byte json's escaping adds to a text value costs (327j H1): it is written once into the JSON string,
#: and held once more when the row's bytes are joined.
ESCAPE_RATE = 2

#: What each byte a json value's JSON grows past its text's length costs: held in the written pieces and their join.
GROWTH_RATE = 2

#: The least a value's growth is counted by at a time (:data:`GROWTH_RATE`), so a long value's growth is a few
#: reservations, never one per piece.
GROWTH_STEP = 64 * 1024


def json_text_cost(length: int, chars: int, width_in: int, width_out: int) -> int:
    """
    What a json value read as a str costs at most while it is shaped (327j H1): ``database._json_json`` on its text.

    Held at once at worst: the column's buffer and its UTF-8 bytes once
    encoded (``2 x length``), the decoded str and the tokenizer's copy of its
    largest string (``2 x chars x width_in``), and the JSON written: an
    escaped string read and written again, the pieces and their join
    (``3 x chars x width_out``). CPython keeps a str at 1, 2 or 4 bytes a
    character by its widest one, which its UTF-8 lead bytes tell
    (``width_in``), or, for what the json's ``\\u`` escapes make, those
    escapes (``width_out``).

    Args:
        length: The value's UTF-8 bytes.
        chars: Its characters.
        width_in: The bytes a character of its str (1, 2 or 4).
        width_out: The bytes a character of what it is written as (at least ``width_in``).

    Returns:
        Bytes.
    """
    return 2 * length + 2 * chars * width_in + 3 * chars * max(width_in, width_out)


#: Bytes held at once per byte of a vector door reply's JSON (``list``, ``paths``): the reply's Python objects
#: (about 1.1 times its JSON) and the frame's pieces as they are written.
CHARGE_VECTOR = 2.25

#: What one row charged at its first part adds beside its values: the gate's batch in libpq and psycopg2 (about one
#: FETCH of parts, a few MiB, already reserved by the gate) is not counted again; this covers the row's own objects.
ROW_OVERHEAD = 64 * 1024

#: The factor of each of the door's column families (``database._Plan.family``); any other is :data:`CHARGE_JSON`.
FAMILY_FACTORS = {
    'text': CHARGE_TEXT,
    'int': CHARGE_TEXT,
    'float': CHARGE_TEXT,
    'bool': CHARGE_TEXT,
    'uuid': CHARGE_TEXT,
    'decimal': CHARGE_TEXT,
    'bytea': CHARGE_BYTEA,
    'json': CHARGE_JSON,
    'jsonb': CHARGE_JSON,
}


def row_charge(columns: Iterable[Tuple[Optional[str], int]]) -> int:
    """
    What one row costs the pool while it is shaped and until its reply is written, from its columns' guard lengths.

    Args:
        columns: Each column's family (None: a plain string) and its declared length in bytes (below 0: NULL).

    Returns:
        Bytes.
    """
    total = 0.0
    for family, length in columns:
        if length > 0:
            total += FAMILY_FACTORS.get(family or 'text', CHARGE_JSON) * length
    return int(total) + ROW_OVERHEAD


class Charge:
    """
    A reply's bytes in the pool, counted under its holder's three parties, until :meth:`release` (once).

    Attributes:
        size: The bytes still counted.
    """

    __slots__ = ('_pool', '_party', '_person', '_owner', 'size', '_lock')

    def __init__(self, pool: Any, party: str, person: str, owner: str, size: int) -> None:
        """Hold ``size`` bytes the pool already counts under the parties (:meth:`~.memory.DoorMemory.hand_over`)."""
        self._pool = pool
        self._party = party
        self._person = person
        self._owner = owner
        self.size = max(0, int(size))
        self._lock = threading.Lock()

    @property
    def parties(self) -> Tuple[str, str, str]:
        """The org, person and owner the bytes are counted under."""
        return (self._party, self._person, self._owner)

    def release(self) -> int:
        """Give the bytes back to the pool; idempotent, any thread. Returns the bytes given back."""
        with self._lock:
            size, self.size = self.size, 0
        if size:
            self._pool.release_parked(self._party, size, person=self._person, owner=self._owner)
        return size

    def absorb(self, other: 'Charge') -> None:
        """Take another charge's bytes into this one (the same parties'); one of other parties is released instead."""
        if other is self:
            return
        if other.parties != self.parties:
            other.release()
            return
        with other._lock:
            size, other.size = other.size, 0
        with self._lock:
            self.size += size

    def grow(self, size: int) -> bool:
        """
        Count ``size`` more bytes here, taken from the pool at once under the same parties, or not at all (327j M3).

        A reply larger than what its gate held (rows kept as JSON larger
        than the gate reserved for them) is topped up so, never handed over
        with less counted: refused when the pool, or a party's cap, cannot
        take them now (``reserve_parked``).

        Returns:
            True when counted.
        """
        size = max(0, int(size))
        if not size:
            return True
        if not self._pool.reserve_parked(self._party, size, person=self._person, owner=self._owner):
            return False
        with self._lock:
            self.size += size
        return True

    def limit(self, size: int) -> str:
        """The limit that would hold back ``size`` more bytes under this charge's parties now (rule 8 of the pool)."""
        return self._pool.limit_of(self._party, max(0, int(size)), person=self._person, owner=self._owner)

    def detach(self, size: int) -> int:
        """
        Stop counting up to ``size`` bytes here without giving them back: another keeper now counts them as its own.

        The listener's parked pages are counted under the same parties
        (``reserve_parked``); the rows it parks out of a charged reply keep
        their bytes counted, and give them back with ``release_parked`` when
        they are read, dropped or expired.

        Returns:
            The bytes detached.
        """
        with self._lock:
            moved = max(0, min(int(size), self.size))
            self.size -= moved
        return moved


def _release_cell(cell: List[Optional[Charge]]) -> None:
    """A reply garbage-collected: the charge it still holds goes back."""
    charge, cell[0] = cell[0], None
    if charge is not None:
        charge.release()


class Reply(dict):
    """
    A door's reply body that keeps its bytes counted in the pool (:class:`Charge`) while it lives.

    A plain ``dict`` to everything that reads it (JSON, equality, the
    listener's paging). Its charge goes back when the listener has written
    its frame (:func:`release_reply`), or when it is garbage-collected,
    whichever comes first.
    """

    __slots__ = ('_cell',)

    @classmethod
    def of(cls, body: Any, charge: Optional[Charge]) -> Any:
        """
        ``body`` as a reply keeping ``charge``; a body that is no dict is returned as it is, and the charge goes back.

        Args:
            body: The reply body.
            charge: Its bytes in the pool, or None.

        Returns:
            The reply.
        """
        if not isinstance(body, dict):
            if charge is not None:
                charge.release()
            return body
        reply = cls(body)
        reply._cell = [charge]
        return reply

    def __del__(self) -> None:
        """
        A reply no listener wrote, garbage-collected: its rows let go FIRST, then its charge given back.

        In that order, so the pool never counts less than the process holds
        (a weakref callback would give the charge back before the rows are freed).
        """
        cell = getattr(self, '_cell', None)
        if not cell or cell[0] is None:
            return
        try:
            self.clear()
        except Exception:  # noqa: BLE001 - a reply that cannot be cleared still gives its charge back
            pass
        _release_cell(cell)

    @property
    def charge(self) -> Optional[Charge]:
        """Its charge, or None once taken or given back."""
        cell = getattr(self, '_cell', None)
        return cell[0] if cell else None

    def take_charge(self) -> Optional[Charge]:
        """Take the charge off this reply (it no longer gives it back): moved to the reply built from this one."""
        cell = getattr(self, '_cell', None)
        if not cell:
            return None
        charge, cell[0] = cell[0], None
        return charge


def release_reply(body: Any) -> int:
    """
    Give back a reply's charge, once its frame is written; nothing for a body that has none.

    Args:
        body: The reply body (a :class:`Reply`, or anything else).

    Returns:
        The bytes given back.
    """
    if body.__class__ is not Reply:
        return 0
    charge = body.take_charge()
    if charge is None:
        return 0
    # Written: its rows are let go first (the reply is done with), then the charge, so the pool never counts less
    # than the process holds
    body.clear()
    return charge.release()


__all__ = [
    'CHARGE_BYTEA',
    'CHARGE_JSON',
    'CHARGE_TEXT',
    'CHARGE_VECTOR',
    'ESCAPE_RATE',
    'FAMILY_FACTORS',
    'GROWTH_RATE',
    'GROWTH_STEP',
    'ROW_OVERHEAD',
    'Charge',
    'Reply',
    'json_text_cost',
    'release_reply',
    'row_charge',
]
