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
TraceOwners: which control a request tree belongs to (plan 7.5, S14).

Every pipe-tagged event an engine emits (a flow trace, an ``>SSE``, a node's
own message) carries the wire ``traceId`` of the request tree it happened in.
On a shared engine those events must reach the control that OWNS the tree and
nobody else, so EaaS records, for every binding it opens, which control (by
its registry KEY string, never the object: the registry resolves it) and which
connection (the opener, delivered first) the tree belongs to.

An entry is claimed when the open answers with its ``traceId`` and released at
the close. It then lingers for ``CONST_BINDING_GRACE_SECONDS``: an event that
left the engine just before the close still routes to the owner, stamped
``late``; after the grace an event for that id has no owner and goes to the
ops stream, never to the next holder of the reused slot.
"""

import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ai.constants import CONST_BINDING_GRACE_SECONDS

# ==== The record ===================================================================


@dataclass(frozen=True)
class TraceOwner:
    """
    Who a request tree belongs to.

    Attributes:
        control_key: The owning control's registry key.
        conn_id: The connection that opened the binding (delivered first).
        late: True when the tree was released and the grace has not lapsed.
        billing: Who pays for the tree's work (plan 8.3): the control's
            caller and their home team (``TaskControl.billing``). A control
            serves exactly one caller, so every tree of a control has the
            same; two callers of one team publication hold two controls.
            None for a tree nobody metered.
        address: The control's address, for the usage row's pipe segment.
        rung: The rung the control resolved on, for the row's key and context.
        team: The audience of the publication that answered (``=user/<uid>``,
            ``=team/<tid>``, ``=org/<oid>`` or ``@public``, composed by
            ``audience.py``); ``''`` for a sent pipeline's run. Part of the
            usage row's key, so two publications never share a row (plan 8.2).
        version: The artifact version that answered; None for a sent pipeline's run.
        app_id: The app a spec run was started for (``''`` for none): part
            of the usage row's key, and what the account side pays the
            app's publisher from.
        request_seq: The opener's own number of the request that started the
            tree (its DAP ``seq``), for a request sent in one frame: the
            opener learns the tree's id only from the answer, so its events
            are delivered to it stamped with this number, which it holds
            from before it sent the request. None for a tree an open
            started: its opener has the id from the open's answer.
        trace_level: The level the request runs at (``caller_stamp.level_of``),
            stamped on each event of its tree. ``''`` for a tree claimed without one.
    """

    control_key: str
    conn_id: int
    late: bool = False
    billing: Any = None
    address: str = ''
    rung: str = ''
    team: str = ''
    version: Optional[int] = None
    app_id: str = ''
    request_seq: Optional[int] = None
    index_map: Any = None
    trace_level: str = ''


# ==== The registry ===============================================================


class TraceOwners:
    """
    The live and recently released request trees, by wire ``traceId``.

    One per server. Dict backed: the live set is exactly the open bindings, the
    released set is bounded by the grace window and swept on every release.
    """

    def __init__(self) -> None:
        """Start empty."""
        # traceId -> owner, for every binding currently open
        self._live: Dict[str, TraceOwner] = {}
        # traceId -> (owner, released_at) in OrderedDict insertion order so
        # head peek and popitem(last=False) are strictly O(1) without dict tombstones
        self._released: 'OrderedDict[str, Tuple[TraceOwner, float]]' = OrderedDict()
        self._last_released_at: float = float('-inf')
        self._released_ordered: bool = True
        # traceId -> forgotten_at for trees whose owning control was removed, oldest first like _released
        self._forgotten: 'OrderedDict[str, float]' = OrderedDict()
        self._forgotten_ordered: bool = True

    def claim(
        self,
        trace_id: str,
        control_key: str,
        conn_id: int,
        *,
        billing: Any = None,
        address: str = '',
        rung: str = '',
        team: str = '',
        version: Optional[int] = None,
        app_id: str = '',
        request_seq: Optional[int] = None,
        index_map: Any = None,
        trace_level: str = '',
    ) -> None:
        """
        Record that ``trace_id`` belongs to ``control_key``, opened by ``conn_id``, paid by ``billing``.

        Args:
            trace_id: The wire traceId of the tree (the server numbers it before the request goes out).
            control_key: The owning control's registry key.
            conn_id: The opener's connection id.
            billing: The caller's paying unit for this tree (plan 8.3).
            address: The control's address.
            rung: The control's rung.
            team: The answering publication's audience slot (``''`` for a sent pipeline).
            version: The answering artifact version (None for a sent pipeline).
            app_id: The app the control's spec run was started for (``''`` for none).
            request_seq: The opener's number of a one-frame request (``TraceOwner.request_seq``), else None.
            trace_level: The level the request runs at.
        """
        if not trace_id:
            return
        self._forgotten.pop(trace_id, None)
        # A re-claim (the idempotent open served the same binding twice) keeps
        # the first owner: a tree never changes hands
        self._live.setdefault(
            trace_id,
            TraceOwner(
                control_key,
                conn_id,
                billing=billing,
                address=address,
                rung=rung,
                team=team,
                version=version,
                app_id=app_id,
                request_seq=request_seq,
                index_map=index_map,
                trace_level=trace_level,
            ),
        )

    def release(self, trace_id: str, now: Optional[float] = None) -> None:
        """
        The binding closed: the tree stays routable to its owner for the grace, then is forgotten.

        Args:
            trace_id: The wire traceId.
            now: ``time.monotonic()`` (injectable for tests).
        """
        now = time.monotonic() if now is None else now
        owner = self._live.pop(trace_id, None)
        if owner is not None:
            # Pop before inserting so a re-released trace_id moves to the tail
            # and preserves monotonic timestamp order across self._released.
            self._released.pop(trace_id, None)
            if now < self._last_released_at:
                self._released_ordered = False
            else:
                self._last_released_at = now
            self._released[trace_id] = (owner, now)
        # Every release sweeps what the grace has already retired, so the
        # released set never outgrows one grace window of closes
        self.sweep(now)

    def owner(self, trace_id: str, now: Optional[float] = None) -> Optional[TraceOwner]:
        """
        The owner of ``trace_id``: live, or released within the grace (``late``), else None.

        Args:
            trace_id: The wire traceId an event carries.
            now: ``time.monotonic()``.

        Returns:
            The owner, or None when the tree is unknown or its grace lapsed.
        """
        live = self._live.get(trace_id)
        if live is not None:
            return live
        released = self._released.get(trace_id)
        if released is None:
            return None
        owner, released_at = released
        now = time.monotonic() if now is None else now
        if now - released_at >= CONST_BINDING_GRACE_SECONDS:
            return None
        return TraceOwner(
            owner.control_key,
            owner.conn_id,
            late=True,
            billing=owner.billing,
            address=owner.address,
            rung=owner.rung,
            team=owner.team,
            version=owner.version,
            app_id=owner.app_id,
            request_seq=owner.request_seq,
            index_map=owner.index_map,
            trace_level=owner.trace_level,
        )

    def sweep(self, now: Optional[float] = None) -> None:
        """
        Forget every released or forgotten tree whose grace lapsed.

        Args:
            now: ``time.monotonic()``.
        """
        if not self._released and not self._forgotten:
            return
        now = time.monotonic() if now is None else now
        if self._released_ordered:
            while self._released:
                _trace_id, (_owner, at) = next(iter(self._released.items()))
                if now - at < CONST_BINDING_GRACE_SECONDS:
                    break
                self._released.popitem(last=False)
        else:
            for trace_id in [
                t for t, (_owner, at) in self._released.items() if now - at >= CONST_BINDING_GRACE_SECONDS
            ]:
                self._released.pop(trace_id, None)
        if not self._released:
            self._last_released_at = float('-inf')
            self._released_ordered = True
        if self._forgotten_ordered:
            while self._forgotten:
                _trace_id, at = next(iter(self._forgotten.items()))
                if now - at < CONST_BINDING_GRACE_SECONDS:
                    break
                self._forgotten.popitem(last=False)
        else:
            for trace_id in [t for t, at in self._forgotten.items() if now - at >= CONST_BINDING_GRACE_SECONDS]:
                self._forgotten.pop(trace_id, None)
        if not self._forgotten:
            self._forgotten_ordered = True

    def forget_control(self, control_key: str, now: Optional[float] = None) -> None:
        """
        Drop every tree of a control that is gone (its records went with it).

        Forgotten trace ids are remembered for the grace window so late events
        for the gone control's in-flight trees never fall back to another
        holder on a private engine.

        Args:
            control_key: The removed control's registry key.
            now: ``time.monotonic()`` (injectable for tests).
        """
        now = time.monotonic() if now is None else now
        for trace_id in [t for t, o in self._live.items() if o.control_key == control_key]:
            self._live.pop(trace_id, None)
            self._forget(trace_id, now)
        for trace_id in [t for t, (o, _at) in self._released.items() if o.control_key == control_key]:
            self._released.pop(trace_id, None)
            self._forget(trace_id, now)
        if not self._released:
            self._last_released_at = float('-inf')
            self._released_ordered = True
        self.sweep(now)

    def _forget(self, trace_id: str, now: float) -> None:
        """Remember a removed control's tree for the grace window, keeping ``_forgotten`` oldest first."""
        self._forgotten.pop(trace_id, None)
        last = next(reversed(self._forgotten.values()), None)
        if last is not None and now < last:
            self._forgotten_ordered = False
        self._forgotten[trace_id] = now

    def is_forgotten(self, trace_id: str, now: Optional[float] = None) -> bool:
        """
        Whether ``trace_id`` belonged to a removed control within the grace window.

        Args:
            trace_id: The wire traceId an event carries.
            now: ``time.monotonic()``.

        Returns:
            True while the forgotten tree is within its grace window, else False.
        """
        at = self._forgotten.get(trace_id)
        if at is None:
            return False
        now = time.monotonic() if now is None else now
        return now - at < CONST_BINDING_GRACE_SECONDS

    def opened_by(self, conn_id: Any) -> List[Tuple[str, TraceOwner]]:
        """
        The live trees one connection opened, as a session's end closes them.

        A snapshot, so the caller may release trees while it walks it.

        Args:
            conn_id: The opening connection's id (``TraceOwner.conn_id``).

        Returns:
            ``[(trace_id, owner)]`` for each live tree whose owner is that connection.
        """
        return [(trace_id, owner) for trace_id, owner in list(self._live.items()) if owner.conn_id == conn_id]

    def __len__(self) -> int:
        """The number of live trees."""
        return len(self._live)
