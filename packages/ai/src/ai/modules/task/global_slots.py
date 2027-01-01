# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The server's picture of one engine's IGlobals, kept from what the engine announces.

An IGlobal lives in the engine process: one per node, per caller of a control,
per configuration (``python-base.hpp``, ``GlobalSlot``). The server never asks
the engine what it holds. The engine says so as it happens, one ``>GLB`` monitor
line per slot (``IPythonGlobalBase::announceSlot``), which the stdio transport
turns into an ``apaevt_global_slot`` event:

- ``built``: the node's IGlobal for that key now exists.
- ``releasing``: a release marked it while a binding still holds it; it ends
  when that binding lets go.
- ``ended``: it is gone, with what ended it (``idle``, ``released``, ``capped``
  or ``endpoint``).

Every line names the slot's ``incarnation``: a number the engine gives a slot
when it builds it, unique within the engine process. A key can hold two slots
at once: a released slot stays alive for the binding that holds it, while the
next claim of the same key builds a new one. The registry keeps one slot per
node of a key, the CURRENT one: the incarnation its last ``built`` named. A
``releasing`` or an ``ended`` acts only when it names that incarnation, so an
older slot's mark or end changes nothing the registry shows, and the set reads
as ready while the new slot lives. An announcement with no incarnation is
malformed and refused.

A registry belongs to one engine process and is cleared when a new process
starts (``TaskEngine``). The slots of one key across the nodes are one SET:
what the monitor's engine map draws inside an engine, for one caller of one
control on one configuration.

PURE by contract: this module imports the standard library only, so it is
tested without a server.
"""

from dataclasses import dataclass, field
from typing import Any, Container, Dict, List, Optional, Tuple

#: A set's key: (control id, org id, user id, global key). All empty for the
#: default slot, which no control drives (a self-driven source's own work).
SetKey = Tuple[str, str, str, str]

ACTION_BUILT = 'built'
ACTION_RELEASING = 'releasing'
ACTION_ENDED = 'ended'

#: The longest id or key an announcement may carry; a longer one is refused.
CONST_GLOBAL_SLOT_FIELD_MAX = 256

#: The most slots one engine's registry keeps. The engine's own soft cap is per
#: control (``CONST_IGLOBAL_MAX_CALLER_SLOTS``); this bounds the server's memory
#: whatever an engine prints. A ``built`` past it is refused.
CONST_GLOBAL_SLOTS_MAX = 65536


@dataclass
class GlobalSlot:
    """
    One node's IGlobal for one key.

    Attributes:
        node: The node as the engine names it (the component's id in the task file).
        stack_index: The node's position in the engine's stack, or None when the engine gave none.
        built_at: When the server heard it was built (``time.time()``).
        incarnation: The number the engine gave this slot when it built it.
        releasing: A release marked it while a binding still holds it.
        releasing_at: When the server heard it was marked (``time.time()``); None until then.
    """

    node: str
    stack_index: Optional[int]
    built_at: float
    incarnation: int
    releasing: bool = False
    releasing_at: Optional[float] = None


@dataclass
class GlobalSet:
    """
    The IGlobals of one caller of one control on one configuration, across the engine's nodes.

    Attributes:
        control_id: The control (``TaskControl.key``); empty for the default slot.
        org_id: The caller's org; empty when the caller named none.
        user_id: The caller's user; empty for an anonymous caller, whose slot is the control's own.
        global_key: The fingerprint of the configuration the slots were built from.
        slots: The slots, by node.
    """

    control_id: str
    org_id: str
    user_id: str
    global_key: str
    slots: Dict[str, GlobalSlot] = field(default_factory=dict)

    @property
    def key(self) -> SetKey:
        """The set's key."""
        return (self.control_id, self.org_id, self.user_id, self.global_key)

    @property
    def built_at(self) -> float:
        """When the first of its slots was built."""
        return min(slot.built_at for slot in self.slots.values())

    @property
    def releasing(self) -> bool:
        """Whether a release marked any of its slots: the set is on its way out."""
        return any(slot.releasing for slot in self.slots.values())

    @property
    def releasing_at(self) -> Optional[float]:
        """When the first of its slots was marked for release; None while none is."""
        marked = [slot.releasing_at for slot in self.slots.values() if slot.releasing_at is not None]
        return min(marked) if marked else None


class GlobalSlotRegistry:
    """
    The IGlobal sets of one engine process, kept from its announcements.

    Not thread-safe: the engine's events are applied on the server's loop.
    """

    def __init__(self) -> None:
        """Start with no sets."""
        self._sets: Dict[SetKey, GlobalSet] = {}
        self._count = 0

    def __len__(self) -> int:
        """The number of slots kept, across every set."""
        return self._count

    def apply(self, body: Any, now: float, holders: Container[str] = ()) -> Optional[SetKey]:
        """
        Apply one announcement.

        A ``built`` is believed only for a control that holds the engine (or
        the default slot): an engine never builds for any other, so a line
        naming one is refused. A ``releasing`` or an ``ended`` acts only on a
        slot already kept, and only when it names that slot's incarnation. It
        needs no holder check, and it is still applied after the control let
        go of the engine, which is when its slots end.

        Args:
            body: The event body, as the transport parsed it.
            now: ``time.time()``, stamped on a slot that is built.
            holders: The controls that hold the engine.

        Returns:
            The key of the set that changed, or None when the announcement
            changed nothing (malformed, refused, or about a slot not kept).
        """
        # Step 1: the shape. Every field is a short string and the incarnation a positive integer; anything else is
        # not an announcement
        if not isinstance(body, dict):
            return None
        action = body.get('action')
        node = body.get('node')
        key = tuple(body.get(name, '') for name in ('controlId', 'orgId', 'userId', 'globalKey'))
        if action not in (ACTION_BUILT, ACTION_RELEASING, ACTION_ENDED):
            return None
        if not all(isinstance(part, str) and len(part) <= CONST_GLOBAL_SLOT_FIELD_MAX for part in (node, *key)):
            return None
        if not node:
            return None
        incarnation = body.get('incarnation')
        if isinstance(incarnation, bool) or not isinstance(incarnation, int) or incarnation < 1:
            return None
        stack_index = body.get('stackIndex')
        if isinstance(stack_index, bool) or not isinstance(stack_index, int) or stack_index < 0:
            stack_index = None

        found = self._sets.get(key)

        # Step 2: built. A slot of the node already kept is replaced: the new one is the key's current slot,
        # whether the old one is still held by a binding or ended without the server hearing
        if action == ACTION_BUILT:
            control_id = key[0]
            if control_id and control_id not in holders:
                return None
            if found is None:
                if self._count >= CONST_GLOBAL_SLOTS_MAX:
                    return None
                found = self._sets[key] = GlobalSet(*key)
            if node not in found.slots:
                if self._count >= CONST_GLOBAL_SLOTS_MAX:
                    return None
                self._count += 1
            found.slots[node] = GlobalSlot(node=node, stack_index=stack_index, built_at=now, incarnation=incarnation)
            return key

        # Step 3: releasing and ended are about the slot kept, and only that incarnation of it: an older slot of
        # the key, still held beside it, changes nothing
        kept = found.slots.get(node) if found is not None else None
        if kept is None or kept.incarnation != incarnation:
            return None
        if action == ACTION_RELEASING:
            if kept.releasing:
                return None
            kept.releasing = True
            kept.releasing_at = now
            return key

        del found.slots[node]
        self._count -= 1
        if not found.slots:
            del self._sets[key]
        return key

    def get(self, key: SetKey) -> Optional[GlobalSet]:
        """The set of ``key``, or None when it holds no slot."""
        return self._sets.get(key)

    def sets(self) -> List[GlobalSet]:
        """Every set, in the order each was first built."""
        return list(self._sets.values())

    def sets_of(self, control_id: str) -> List[GlobalSet]:
        """The sets of one control, every caller's and every configuration's."""
        return [found for found in self._sets.values() if found.control_id == control_id]

    def clear(self) -> List[SetKey]:
        """
        Forget every set: the engine process they lived in is gone.

        Returns:
            The keys of the sets that were kept.
        """
        keys = list(self._sets)
        self._sets = {}
        self._count = 0
        return keys
