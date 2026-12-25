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
A connection's key goes only where it was entered for: the key guard a keyring checks inside its write.

A connection's sending fields (``credential_types.sending_fields``: every
non-secret field of its form but ``scopes``) are what its node reads beside
the key, so any of them may decide where the key goes. :class:`KeyGuard`
holds an update to two rules, checked by the command on the row it read and
again by a keyring inside its one write, on the row it holds then.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from .credential_types import BLANKS, MODE_FIELD, CredentialType, in_mode

#: The refusal of an update that changes where a stored key goes without the
#: key: ``{}`` is the fields it changes.
KEY_AGAIN = "Changing {} needs the key entered again: a connection's key goes only where it was entered for"

#: The refusal of a key whose stated destination is not where the connection
#: sends it: ``{}`` is the fields that differ. Names only, never a value.
KEY_ELSEWHERE = (
    "This key would go elsewhere than you see: the connection's {} is not what destination says. "
    'Read the connection again, check where it points, and send the key again with its sending fields as destination'
)


class SavedRow(Protocol):
    """What the guard reads of a keyring row: ``AccountRef`` and ``StoredRow`` both are one."""

    @property
    def fields(self) -> Mapping[str, Any]:
        """Its non-secret fields."""
        ...


def _blank(value: Any) -> bool:
    """Whether a field holds no value: missing, None or blank text."""
    return value is None or (isinstance(value, str) and not value.strip())


def effective_fields(ctype: Optional[CredentialType], row: Any) -> Dict[str, Any]:
    """
    A row's fields as they are read: for a type with a ``url`` field, a row that holds no URL reads its saved origin there.

    A row saved before its type had a URL field keeps the address it was
    made for as its ``origin`` (a legacy Qdrant connection, say). The node
    is handed that origin as its URL (``node_credentials``); the listing
    shows it, and the key-again guard compares by it, so all three read the
    same address. A URL the row holds wins.

    Args:
        ctype: The row's type; None reads the row's fields as they are.
        row: The row, as the keyring holds it (``fields``, and ``origin`` when it has one).

    Returns:
        A copy of its fields, with the saved origin in ``url`` where it applies.
    """
    fields = dict(getattr(row, 'fields', None) or {})
    origin = getattr(row, 'origin', None)
    if ctype is not None and 'url' in ctype.fields and _blank(fields.get('url')) and isinstance(origin, str) and origin:
        fields['url'] = origin
    return fields


class KeyNotCarried(ValueError):
    """
    An update a keyring refused inside its write: it moves where the row's stored key goes, without the key.

    Attributes:
        moved: The fields it moves, in the type's order.
        field: The first of them, as the request's argument (``fields.url``).
    """

    def __init__(self, moved: Sequence[str]) -> None:
        """Name the fields moved."""
        self.moved: Tuple[str, ...] = tuple(moved)
        self.field = f'fields.{self.moved[0]}'
        super().__init__(KEY_AGAIN.format(' and '.join(self.moved)))


class KeyElsewhere(ValueError):
    """
    An update carrying a key (or clearing it) refused: the destination it states is not where the connection sends it.

    Attributes:
        differing: The sending fields whose stated value differs, in the type's order.
        field: The first of them, as the request's argument (``destination.url``).
    """

    def __init__(self, differing: Sequence[str]) -> None:
        """Name the fields that differ."""
        self.differing: Tuple[str, ...] = tuple(differing)
        self.field = f'destination.{self.differing[0]}'
        super().__init__(KEY_ELSEWHERE.format(' and '.join(self.differing)))


@dataclass(frozen=True)
class KeyGuard:
    """
    The rules a connection's key is held to, checked against the row a keyring holds AT its write.

    A row's sending fields (``credential_types.sending_fields``) decide where
    its key goes. Two rules:

    - An update that changes one without a new key, while the row holds a
      key, would send that key somewhere it was not entered for: refused
      (:class:`KeyNotCarried`).
    - An update that carries a key, or clears it, states where the person
      sees it go (``destination``: the sending fields as the form showed
      them). Where the row will send it after the update (its fields, or the
      update's own when it writes fields) must be that: else the key would go
      somewhere its owner did not see, as when another member moved the
      connection after the form loaded (plant and wait): refused
      (:class:`KeyElsewhere`).

    The command checks both first, on the row it read; a keyring checks them
    again inside its one write (:meth:`check`), against the fields and key it
    holds then, so no write between the read and the write slips past them.

    Values are compared as a connection's fields are saved: each text value
    without the spaces, tabs, CRs and LFs around it unless its field keeps
    its value exactly (``CredentialType.untrimmed``), and a value missing,
    None or blank text as the field's declared default, so a form sending a
    default the row never stored moves nothing and states the same place. A
    field of a credential mode other than the connection's has neither: its
    key never goes there (``credential_types.in_mode``). The row is read in
    the mode it states, the fields an update writes in the mode they state,
    and a stated destination in the mode of the row after the update, so a
    change of mode from one default to another moves where the key goes.

    Attributes:
        ctype: The row's credential type.
        sending: Its sending fields, in the type's order.
        defaults: Their declared defaults, ``(name, value)``.
        stored: Their values as the update writes them; empty when it writes no fields.
        mode: The credential mode the fields the update writes state (``credential_types.MODE_FIELD``); None
            when it writes none, or for a type with no modes.
        writes_fields: Whether the update writes fields (they replace the row's whole).
        carries_key: Whether it carries a new key (``secretFields`` holding a field).
        stated: The destination it states, ``(name, value)``; None when it
            carries no key and clears none.
        moved_at_write: The sending fields each check inside a keyring's
            write found the update moves on the row it held then
            (:meth:`check_destination`), the latest last: what the write
            moved, for its receipt, whatever another write did since the
            command's read.
    """

    ctype: CredentialType
    sending: Tuple[str, ...]
    defaults: Tuple[Tuple[str, Any], ...] = ()
    stored: Tuple[Tuple[str, Any], ...] = ()
    mode: Any = None
    writes_fields: bool = True
    carries_key: bool = False
    stated: Optional[Tuple[Tuple[str, Any], ...]] = None
    moved_at_write: List[Tuple[str, ...]] = field(default_factory=list, init=False, compare=False, repr=False)

    def _value(self, fields: Mapping[str, Any], name: str) -> Any:
        """
        A field's value as it is read: its own, or its declared default when it holds none.

        Args:
            fields: The fields, the credential mode they state among them.
            name: The sending field.

        Returns:
            The value; None for a field of another credential mode than theirs, whatever it holds or declares.
        """
        if not in_mode(self.ctype, name, fields.get(MODE_FIELD)):
            return None
        found = fields.get(name)
        if _blank(found):
            return dict(self.defaults).get(name)
        return found

    def _compared(self, fields: Mapping[str, Any], name: str) -> Any:
        """
        A field's value as two places are compared by: :meth:`_value`, trimmed as a save trims it.

        Args:
            fields: The fields.
            name: The sending field.

        Returns:
            The value; text without the whitespace around it, unless its field keeps its value exactly.
        """
        value = self._value(fields, name)
        if isinstance(value, str) and name not in self.ctype.untrimmed:
            return value.strip(BLANKS)
        return value

    def _after(self, row: SavedRow) -> Mapping[str, Any]:
        """
        A row's fields once this update is written: the update's own when it writes fields (they replace the row's whole).

        Args:
            row: The row, as the keyring holds it.

        Returns:
            Its fields after the update, the credential mode they state among them.
        """
        if self.writes_fields:
            return {**dict(self.stored), MODE_FIELD: self.mode}
        return effective_fields(self.ctype, row)

    def values(self, row: SavedRow) -> Dict[str, Any]:
        """
        Where a row's key goes: each sending field's value, those with one.

        Args:
            row: The row, as the keyring holds it.

        Returns:
            ``{field: value}``, plain fields only (a sending field is never secret).
        """
        held = effective_fields(self.ctype, row)
        found = {name: self._value(held, name) for name in self.sending}
        return {name: value for name, value in found.items() if not _blank(value)}

    def moved(self, row: SavedRow) -> Tuple[str, ...]:
        """
        The sending fields this update changes on a row.

        Args:
            row: The row, as the keyring holds it.

        Returns:
            The fields whose value the update changes, in the type's order;
            none for an update that writes no fields.
        """
        if not self.writes_fields:
            return ()
        held = effective_fields(self.ctype, row)
        after = self._after(row)
        return tuple(name for name in self.sending if self._compared(held, name) != self._compared(after, name))

    def differs(self, row: SavedRow) -> Tuple[str, ...]:
        """
        The sending fields whose stated value is not where the row will send its key after this update.

        Args:
            row: The row, as the keyring holds it.

        Returns:
            Those fields, in the type's order; none when the update states no destination. A field of another
            credential mode than the row will be in, stated with a value, is one of them: the place it names is
            not where the key goes (a destination confirmed for the mode the row was in before another write
            changed it).
        """
        if self.stated is None:
            return ()
        after = self._after(row)
        mode = after.get(MODE_FIELD)
        given = dict(self.stated)
        # Stated for the row after the update: read in its mode
        stated = {**given, MODE_FIELD: mode}
        return tuple(
            name
            for name in self.sending
            if self._compared(stated, name) != self._compared(after, name)
            or (not _blank(given.get(name)) and not in_mode(self.ctype, name, mode))
        )

    def check_destination(self, row: SavedRow) -> None:
        """
        Refuse the update, inside the keyring's write, when its stated destination is not where the row will send its key.

        Needs no secret: a keyring calls it on the row it holds, before
        anything changes, for every update handed a guard. What the update
        moves on that row is kept (:attr:`moved_at_write`), for the receipt.

        Args:
            row: The row as the keyring holds it at the write.

        Raises:
            KeyElsewhere: The destination differs. Nothing may be written.
        """
        self.moved_at_write.append(self.moved(row))
        differing = self.differs(row)
        if differing:
            raise KeyElsewhere(differing)

    def check(self, row: SavedRow, holds_key: bool) -> None:
        """
        Refuse the update, inside the keyring's write, when it breaks either rule.

        Args:
            row: The row as the keyring holds it at the write.
            holds_key: Whether its stored secret holds a field
                (``bool(keyring.secret_fields(current))``): a row holding
                none has no key to move.

        Raises:
            KeyElsewhere: The update states a destination that differs (:meth:`check_destination`).
            KeyNotCarried: It carries no key, the row holds one, and the
                update moves a sending field. Nothing may be written.
        """
        self.check_destination(row)
        if self.carries_key or not holds_key:
            return
        moved = self.moved(row)
        if moved:
            raise KeyNotCarried(moved)
