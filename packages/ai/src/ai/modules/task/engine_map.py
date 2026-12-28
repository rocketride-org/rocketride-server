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
The monitor's engine map: what a DASHBOARD subscriber is sent about tasks, engines and IGlobal sets.

Three kinds of row, each a plain dict ready for the wire:

- a CONTROL row: one ``TaskControl`` (the UI's "task"), its user, the engine
  it points to (or none), the engines it is still finishing requests on, its
  own counts and the pipes it has open;
- an ENGINE row: one ``TaskEngine`` process a visible control points to;
- a GLOBAL SET row: the IGlobals one caller of one control has inside one
  engine, as the engine announced them (``global_slots``).

A viewer is sent the whole map once, when it subscribes (``apaevt_dashboard``,
action ``engine_map``), and then the rows that changed and the ids of the rows
that left (action ``engine_map_update``), at most once a tick
(``EngineMapFeed``). Each row is whole: a client replaces it by id.

NOTHING HERE IS ON A RUN'S REQUEST PATH. The feed reads the server's state on
its own timer, only while someone is subscribed, and finds the changes by
comparing each viewer's rows with what it sent that viewer last. No request
marks anything.

WHO SEES WHAT. A viewer sees the controls ``run_view`` shows them (the
connection decides: ``MonitorCommands.engine_map_scope``). An engine is in a
viewer's map when one of those controls points to it, drains on it or has a
pipe open on it, and a set when its control is one of them. A control row is
built from the control's own fields and counts, never from its engine's
totals, so a holder of a shared engine reads nothing of another holder. A
shared engine's process figures (key, pid, threads, CPU, memory, holder count)
are every holder's work: only an operator is sent them, or the one person of
a standalone server, whose own work all of it is. A private or
self-driven engine serves the controls of one owner, so whoever sees its
control is sent its figures.
"""

import asyncio
import hashlib
import secrets
import time
from collections import deque
from typing import Any, Deque, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from .types import EngineState

#: The engine states in which the process exists: only such an engine is in the map
_LIVE_STATES = (EngineState.NEW, EngineState.STARTING, EngineState.RUNNING, EngineState.STOPPING)

#: Unix time minus monotonic time, read once: a control's monotonic clock reads as the same wall time every tick
_WALL_OFFSET = time.time() - time.monotonic()

#: How often the feed looks for changes while someone is subscribed, in seconds: no row is sent more often
CONST_ENGINE_MAP_TICK_SECONDS = 1.0

#: A control reads as failing once this many of its bindings failed in a row
CONST_ENGINE_MAP_FAILING_STREAK = 3

#: The kinds of row, as the map's keys name them
_KINDS = ('controls', 'engines', 'globalSets')


def engine_ref(engine: Any) -> str:
    """
    The id an engine has in the map: a short random label, made the first time it is asked for.

    The engine key is not used: it names the engine's owner, and a holder of
    a shared engine is not shown it. The label stays with the engine object,
    so a process started again under the same key is another row.

    Args:
        engine: The engine.

    Returns:
        The label.
    """
    return engine.__dict__.setdefault('_map_ref', secrets.token_hex(6))


def engine_is_live(engine: Any) -> bool:
    """Whether ``engine`` has a process: it is starting, running or stopping."""
    return engine is not None and getattr(engine, 'state', None) in _LIVE_STATES


def names_of(connections: Iterable[Any]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """
    The display names the server knows right now, read from the accounts of the open connections.

    The server keeps no directory: a user or an org that has no connection
    open has no name here, and its row carries the id alone.

    Args:
        connections: The server's connections.

    Returns:
        ``(user id -> name, org id -> name)``.
    """
    users: Dict[str, str] = {}
    orgs: Dict[str, str] = {}
    for conn in connections:
        account = getattr(conn, '_account_info', None)
        if not account:
            continue
        user_id = str(getattr(account, 'userId', '') or '')
        name = getattr(account, 'displayName', '') or getattr(account, 'email', '') or ''
        if user_id and name:
            users.setdefault(user_id, name)
        org = getattr(account, 'organization', None)
        if org:
            org_id = org.get('id') if isinstance(org, dict) else getattr(org, 'id', None)
            org_name = org.get('name') if isinstance(org, dict) else getattr(org, 'name', None)
            if org_id and org_name:
                orgs.setdefault(str(org_id), str(org_name))
    return users, orgs


def control_state(control: Any) -> str:
    """
    What a control is doing, in one word.

    - ``'awaiting'``: a restart moved its spec to another engine; its next request starts or joins that engine.
    - ``'dormant'``: its engine stopped (idle, or a crash after it ran); its next request starts it again.
    - ``'starting'`` / ``'running'``: its engine's availability (``TaskControl.engine_state``).
    - ``'stopped'``: it holds no engine.

    Args:
        control: The control.

    Returns:
        The state.
    """
    if getattr(control, 'moved', False):
        return 'awaiting'
    if getattr(control, 'dormant', False):
        return 'dormant'
    state = getattr(control, 'engine_state', 'stopped')
    return state if state in ('starting', 'running') else 'stopped'


def control_engine(control: Any) -> Optional[Any]:
    """
    The engine a control points to: the live engine its spec runs on, or None.

    A control whose spec moved points to none until its next request (the
    engine it moved off is in ``draining``), and so does one whose engine
    stopped.

    Args:
        control: The control.

    Returns:
        The engine, or None.
    """
    engine = getattr(control, 'task', None)
    if engine is None or getattr(control, 'moved', False) or not engine_is_live(engine):
        return None
    return engine


def failing_reason(control: Any) -> Optional[str]:
    """
    Why a control's requests are not working right now, or None when they are.

    - ``'engine'``: the engine its spec runs on crashed or failed and has not
      come back, or its listener's automatic restarts reached their cap.
    - ``'requests'``: its last ``CONST_ENGINE_MAP_FAILING_STREAK`` bindings
      all failed; one that completes clears it (``ControlStats.failedStreak``).

    Args:
        control: The control.

    Returns:
        The reason, or None.
    """
    engine = getattr(control, 'task', None)
    if engine is not None and not getattr(control, 'moved', False):
        state = getattr(engine, 'state', None)
        crashed = getattr(engine, 'dormant_reason', None) == 'crash' and state is EngineState.STOPPED
        notice = getattr(engine, 'listener_restart_notice', None)
        capped = isinstance(notice, dict) and bool(notice.get('capped'))
        if crashed or capped or state is EngineState.FAILED:
            return 'engine'
    if getattr(getattr(control, 'stats', None), 'failedStreak', 0) >= CONST_ENGINE_MAP_FAILING_STREAK:
        return 'requests'
    return None


def _status_text(control: Any, engine: Optional[Any]) -> Optional[str]:
    """
    The status line a control's row shows, by the rule its status body follows (``TaskControl.project_status``).

    A shared engine's last status message is about whatever work it did
    last, any holder's, so a holder reads only the listener restart notice.
    """
    if engine is None:
        return None
    notice = getattr(engine, 'listener_restart_notice', None)
    if isinstance(notice, dict) and notice.get('message'):
        return str(notice['message'])
    if getattr(engine, 'shared', False):
        return None
    return getattr(getattr(engine, '_status', None), 'status', None) or None


def build_control_row(
    control: Any,
    now_monotonic: float,
    users: Mapping[str, str],
    orgs: Mapping[str, str],
) -> Dict[str, Any]:
    """
    One control's row, read from the control's own fields and counts.

    Args:
        control: The control.
        now_monotonic: ``time.monotonic()``.
        users: User id -> display name (``names_of``).
        orgs: Org id -> display name.

    Returns:
        The row.
    """
    engine = control_engine(control)
    stats = getattr(control, 'stats', None)
    user_id = str(getattr(control, 'userId', '') or '')
    caller_id = str(getattr(control, 'caller_id', '') or '')
    org_id = str(getattr(control, 'orgId', '') or '')

    # Every pipe the control has open, on whichever engine it was opened
    pipes: List[Dict[str, Any]] = []
    for slot, records in (getattr(control, 'open_pipes', None) or {}).items():
        for pipe in records:
            opener = pipe.opener[0] if pipe.opener else ''
            pipes.append(
                {
                    'engineId': engine_ref(pipe.engine),
                    'slot': slot,
                    'traceId': pipe.trace_id,
                    'bytes': pipe.bytes,
                    'openerId': opener or None,
                    'openerName': users.get(opener),
                }
            )

    # The last activity as Unix time: the same value every tick until there is activity again
    last_activity = round(_WALL_OFFSET + now_monotonic - control.idle_seconds(now_monotonic), 2)
    reason = failing_reason(control)
    return {
        'controlId': control.control_id or control.key,
        'name': control.display_name,
        'address': control.address,
        'projectId': control.project_id,
        'source': control.source,
        'runKind': control.run_kind,
        'rung': control.rung,
        'trigger': control.trigger,
        # Who it runs for and who it belongs to (the rung table's row)
        'userId': user_id or None,
        'userName': users.get(user_id),
        'callerId': caller_id or None,
        'callerName': users.get(caller_id),
        'teamId': getattr(control, 'teamId', '') or None,
        'orgId': org_id or None,
        'orgName': orgs.get(org_id),
        'ownerKind': control.owner_type,
        'ownerId': control.owner_id or None,
        'envTeam': getattr(control, 'env_team', '') or None,
        'state': control_state(control),
        'status': _status_text(control, engine),
        'failing': reason is not None,
        'failingReason': reason,
        'startTime': (getattr(getattr(engine, '_status', None), 'startTime', 0) or 0) if engine is not None else 0,
        'lastActivity': last_activity,
        'ttl': getattr(control, 'ttl', 0),
        # Its own bindings still open: never the engine's figure, which counts every holder's
        'requestsInFlight': getattr(stats, 'in_flight', 0),
        'engineId': engine_ref(engine) if engine is not None else None,
        'globalKey': control.global_key,
        'draining': [
            {'engineId': engine_ref(drain.engine), 'globalKey': drain.global_key, 'since': drain.since}
            for drain in (getattr(control, 'draining', None) or [])
        ],
        'stats': {
            'total': getattr(stats, 'totalCount', 0),
            'completed': getattr(stats, 'completedCount', 0),
            'failed': getattr(stats, 'failedCount', 0),
            'completedSize': getattr(stats, 'completedSize', 0),
            'failedSize': getattr(stats, 'failedSize', 0),
            'failedStreak': getattr(stats, 'failedStreak', 0),
        },
        'openPipes': pipes,
    }


def _shape(engine: Any) -> List[str]:
    """The provider of each component the engine runs, its entry source first."""
    components = (getattr(engine, '_pipeline', None) or {}).get('components') or []
    source = getattr(engine, 'source', None)
    entry = [str(c.get('provider') or '') for c in components if c.get('id') == source]
    rest = [str(c.get('provider') or '') for c in components if c.get('id') != source]
    return [provider for provider in entry + rest if provider]


def build_engine_row(engine: Any, figures: bool) -> Dict[str, Any]:
    """
    One engine's row.

    Args:
        engine: The engine.
        figures: The row carries the process figures too (key, pid, threads, CPU, memory, holder count).

    Returns:
        The row.
    """
    status = getattr(engine, '_status', None)
    if getattr(engine, 'self_driven', False):
        kind = 'self-driven'
    else:
        kind = 'shared' if getattr(engine, 'shared', False) else 'private'
    state = getattr(engine, 'state', None)
    row: Dict[str, Any] = {
        'id': engine_ref(engine),
        'kind': kind,
        'shape': _shape(engine),
        'state': 'starting' if state is EngineState.NEW else getattr(state, 'value', 'stopped'),
        'startTime': getattr(status, 'startTime', 0) or 0,
    }
    if figures:
        metrics = getattr(status, 'metrics', None)
        launch = getattr(engine, '_launch', None)
        row.update(
            key=engine.engine_key,
            pid=getattr(launch, 'pid', None),
            threads=getattr(engine, '_threads', None),
            # Whole percent and whole megabytes: a figure that only wobbles is not a change worth sending
            cpuPercent=round(getattr(metrics, 'cpu_percent', 0.0) or 0.0),
            memoryMb=round(getattr(metrics, 'cpu_memory_mb', 0.0) or 0.0),
            holders=len(getattr(engine, 'holds', ()) or ()),
        )
    return row


def _set_control(engine: Any, found: Any, by_key: Mapping[str, Any]) -> Optional[Any]:
    """
    The control a set belongs to, or None when it is not among ``by_key``.

    The default set (no control: a self-driven engine's own work) belongs to
    the one control that holds the engine.
    """
    if found.control_id:
        return by_key.get(found.control_id)
    holds = list(getattr(engine, 'holds', ()) or ())
    return by_key.get(holds[0]) if len(holds) == 1 else None


def build_set_rows(
    engine: Any,
    by_key: Mapping[str, Any],
    users: Mapping[str, str],
    orgs: Mapping[str, str],
) -> List[Tuple[str, Dict[str, Any]]]:
    """
    The rows of the IGlobal sets inside one engine, each with the registry key of its control.

    One control can have several sets on one engine: one per caller, and for
    a while an old configuration's beside the new one's.

    Args:
        engine: The engine.
        by_key: The controls, by registry key; a set of no control among them is left out.
        users: User id -> display name.
        orgs: Org id -> display name.

    Returns:
        ``(control key, row)`` pairs.
    """
    registry = getattr(engine, 'global_slots', None)
    if registry is None:
        return []
    ref = engine_ref(engine)
    rows: List[Tuple[str, Dict[str, Any]]] = []
    for found in registry.sets():
        control = _set_control(engine, found, by_key)
        if control is None:
            continue

        # The engine names a node by its stack index; the row shows the id the control's author wrote. Requests
        # finishing on an engine the spec moved off opened under that drain's pipeline and key
        drain = next((d for d in (getattr(control, 'draining', None) or []) if d.engine is engine), None)
        index_map = (drain.index_map if drain is not None else None) or control.index_map
        current_key = drain.global_key if drain is not None else control.global_key
        providers = {str(c.get('id')): c.get('provider') for c in ((control.pipeline or {}).get('components') or [])}
        nodes = []
        for slot in found.slots.values():
            node_id = (index_map.to_id(slot.stack_index) if slot.stack_index is not None else None) or slot.node
            nodes.append({'id': node_id, 'provider': providers.get(node_id), 'releasing': slot.releasing})

        digest = hashlib.sha256('\x00'.join((ref, *found.key)).encode('utf-8')).hexdigest()
        row = {
            'id': digest[:16],
            'engineId': ref,
            'controlId': control.control_id or control.key,
            'callerId': found.user_id or None,
            'callerName': users.get(found.user_id),
            'orgId': found.org_id or None,
            'orgName': orgs.get(found.org_id),
            'globalKey': found.global_key,
            # 'releasing': a release marked it and it ends when its last binding lets go
            'state': 'releasing' if found.releasing else 'ready',
            'releasingSince': found.releasing_at,
            # Whether new requests of the control run on it: False for a set of an earlier configuration. The
            # default set has no configuration key (its work runs without a caller) and is the engine's only one
            'current': not found.control_id or found.global_key == current_key,
            'nodes': nodes,
            'builtAt': found.built_at,
        }
        rows.append((control.key, row))
    return rows


class EngineMapState:
    """
    One moment of the server, as rows: built once, then projected for each viewer.

    Attributes:
        controls: Registry key -> the control's row.
        engines: Engine id -> the engine.
        engines_of: Registry key -> the ids of the engines its control points to, drains on or has a pipe open on.
        sets: ``(registry key of its control, row)`` for every IGlobal set of a listed control.
    """

    def __init__(self, controls: Iterable[Any], connections: Iterable[Any], now_monotonic: float) -> None:
        """
        Read the rows of ``controls``. Nothing here awaits, so the rows are one moment.

        Args:
            controls: The controls to read; one that cannot be read is left out.
            connections: The server's connections, for display names.
            now_monotonic: ``time.monotonic()``.
        """
        users, orgs = names_of(connections)
        self.controls: Dict[str, Dict[str, Any]] = {}
        self.engines: Dict[str, Any] = {}
        self.engines_of: Dict[str, Set[str]] = {}
        by_key: Dict[str, Any] = {}

        # Step 1: each control's row, and every live engine it points to, drains on or has a pipe open on
        for control in controls:
            try:
                row = build_control_row(control, now_monotonic, users, orgs)
            except Exception:
                # A control torn down while it was read: it is gone from the next tick's list
                continue
            self.controls[control.key] = row
            by_key[control.key] = control
            seen = [control_engine(control)]
            seen += [drain.engine for drain in (getattr(control, 'draining', None) or [])]
            seen += [p.engine for records in (getattr(control, 'open_pipes', None) or {}).values() for p in records]
            refs = self.engines_of.setdefault(control.key, set())
            for engine in seen:
                if engine is not None:
                    ref = engine_ref(engine)
                    refs.add(ref)
                    self.engines.setdefault(ref, engine)

        # Step 2: the sets inside those engines
        self.sets: List[Tuple[str, Dict[str, Any]]] = []
        for engine in self.engines.values():
            self.sets.extend(build_set_rows(engine, by_key, users, orgs))

    def project(self, visible: Optional[Set[str]], operator: bool) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """
        The rows one viewer is sent, by id.

        Args:
            visible: The registry keys of the controls the viewer sees; None for every control.
            operator: The viewer is an operator: a shared engine's process figures are theirs to see.

        Returns:
            ``{'controls': {id: row}, 'engines': {id: row}, 'globalSets': {id: row}}``.
        """
        keys = [key for key in self.controls if visible is None or key in visible]
        refs = {ref for key in keys for ref in self.engines_of.get(key, ())}
        shown = set(keys)
        engines = {}
        for ref in refs:
            engine = self.engines[ref]
            engines[ref] = build_engine_row(engine, operator or not getattr(engine, 'shared', False))
        return {
            'controls': {self.controls[key]['controlId']: self.controls[key] for key in keys},
            'engines': engines,
            'globalSets': {row['id']: row for key, row in self.sets if key in shown},
        }


def build_engine_map(controls: Iterable[Any], connections: Iterable[Any], operator: bool) -> Dict[str, Any]:
    """
    The whole map of ``controls``, as lists of rows.

    Args:
        controls: The controls the viewer sees.
        connections: The server's connections, for display names.
        operator: The viewer is an operator.

    Returns:
        ``{controls, engines, globalSets}``.
    """
    rows = EngineMapState(controls, connections, time.monotonic()).project(None, operator)
    return {kind: list(rows[kind].values()) for kind in _KINDS}


class _Slot:
    """
    One connection's turn to be delivered to, kept by the feed for as long as the connection is open.

    Every viewer of the connection takes the same slot, a viewer that
    replaced another and one that subscribed after its viewer was forgotten
    alike: a delivery to a forgotten viewer may still be under way, and the
    next subscription's snapshot goes out after it.

    Its deliveries go out one at a time, in order. A subscription's snapshot
    waits for the turn (``take``); a tick's delivery never waits: it takes the
    turn only when it is free (``try_take``), a test and a set with no await
    between. A turn given back while a snapshot waits is handed straight to
    that snapshot and the slot stays busy, so no tick takes it in between:
    ``asyncio.Lock.locked()`` reads False from the release until the waiter
    runs, and a tick that trusted it queued behind the waiter.

    Attributes:
        busy: A delivery to the connection holds the turn, or was handed it and has not run yet.
        told_lapsed: The client was told its permission lapsed: the empty map marked ``lapsed`` was delivered and
            nothing has been started towards it since. While it stands a tick sends the lapsed viewer nothing. It is
            the connection's, not the viewer's: a viewer that replaced another has sent nothing yet, and its client
            still shows what the one before it was sent, rows or the lapse.
    """

    __slots__ = ('busy', 'told_lapsed', '_waiting')

    def __init__(self) -> None:
        """A free turn, to a client that was told nothing."""
        self.busy = False
        self.told_lapsed = False
        self._waiting: Deque[asyncio.Future] = deque()

    def try_take(self) -> bool:
        """Take the turn if it is free, without waiting; whether it was taken."""
        if self.busy:
            return False
        self.busy = True
        return True

    async def take(self) -> None:
        """Wait for the turn, after every delivery that holds it or asked for it before."""
        if self.try_take():
            return
        turn = asyncio.get_running_loop().create_future()
        self._waiting.append(turn)
        try:
            await turn
        except asyncio.CancelledError:
            if not turn.cancelled():
                # Handed the turn just as the wait was cancelled: pass it on, or the connection is never sent again
                self.give_back()
            elif turn in self._waiting:
                self._waiting.remove(turn)
            raise

    def give_back(self) -> None:
        """End the holder's turn: hand it to the first delivery still waiting, or free it."""
        while self._waiting:
            turn = self._waiting.popleft()
            if not turn.done():
                turn.set_result(None)
                return
        self.busy = False


class _Viewer:
    """
    One subscribed connection: the session that subscribed, the rows it was sent last and its sequence.

    Attributes:
        conn: The connection.
        epoch: The ``_session_epoch`` of the session that subscribed.
        slot: The connection's turn to be delivered to (``EngineMapFeed._slot_of``), so its snapshots and its updates
            go out one at a time, in order, whichever of its viewers they belong to.
        sent: The rows this viewer last delivered, which its next update is compared with. A viewer that replaced
            another starts with none; what the client was told last is the slot's (``_Slot.told_lapsed``).
        seq: The ``seq`` of the last event the client was sent.
        pending: The next delivery is a whole snapshot, whatever changed: no snapshot was delivered yet, the last
            delivery did not complete (the client may not hold ``sent``), or the viewer's permission lapsed (its
            map was cleared, and is sent whole when the permission returns).
    """

    __slots__ = ('conn', 'epoch', 'pending', 'sent', 'seq', 'slot')

    def __init__(self, conn: Any, epoch: int, slot: _Slot) -> None:
        """Start with nothing sent: the first delivery is the snapshot."""
        self.conn = conn
        self.epoch = epoch
        self.slot = slot
        self.sent: Dict[str, Dict[str, Dict[str, Any]]] = {kind: {} for kind in _KINDS}
        self.seq = 0
        self.pending = True


class EngineMapFeed:
    """
    Sends each DASHBOARD subscriber the engine map, then what changed, once a tick.

    The feed's timer runs only while someone is subscribed. Each tick reads
    the server once (``EngineMapState``), projects it for each viewer and
    sends that viewer the rows that differ from the ones it was sent last,
    with the ids of the rows it no longer has: a control that ended, an
    engine nothing of theirs points to any more, a run they stopped seeing.

    Every update a viewer is sent carries the next ``seq`` of that viewer.
    Rows count as sent only once their event was delivered: a send that timed
    out or failed leaves the viewer pending, and its next tick sends it a
    whole snapshot, so a lost update is repaired without waiting for another
    change (a client sees no gap in ``seq`` when nothing follows).

    WHO IS SENT WHAT IS JUDGED AT THE SEND. Each delivery checks the viewer,
    its session, its subscription and its scope (``engine_map_scope``: the
    endpoint scope, the dashboard permission, the operator privilege, the
    runs it sees) and projects its rows inside the bounded send, with no
    await between that judgement and the send: an update is never built for
    one session and sent to the next, nor to a viewer a new subscription
    replaced. The viewers are sent to at once, so a stalled one holds back no
    other; each viewer's own events go out one at a time (``_Viewer.slot``).
    A tick never waits for that turn: a viewer whose subscription snapshot
    holds it, or is being handed it, is skipped, and the next tick sends it
    what it lacks.

    A viewer whose session changed or whose subscription was dropped is
    forgotten: the connection subscribes again for more. One whose permission
    lapsed while its subscription stands is kept: its client's map is cleared
    (an empty snapshot marked ``lapsed``, so the client can say why it is
    empty), it is sent nothing while the lapse lasts, and it is sent the
    whole map, unmarked, when the permission returns.
    """

    def __init__(self, server: Any) -> None:
        """A feed of ``server`` with no viewer and no timer."""
        self._server = server
        self._viewers: Dict[int, _Viewer] = {}
        # Each open connection's turn, by connection id: kept past its viewer, dropped once the connection is gone
        self._slots: Dict[int, _Slot] = {}
        self._timer: Optional[asyncio.Task] = None

    @property
    def viewers(self) -> int:
        """How many connections are being fed."""
        return len(self._viewers)

    def _slot_of(self, conn_id: int) -> _Slot:
        """The connection's turn to be delivered to, made the first time the connection subscribes."""
        slot = self._slots.get(conn_id)
        if slot is None:
            slot = self._slots[conn_id] = _Slot()
        return slot

    def _drop_closed_slots(self) -> None:
        """Forget the turn of every connection that is gone and has no delivery under way."""
        for conn_id, slot in list(self._slots.items()):
            if conn_id not in self._viewers and conn_id not in self._server._connections and not slot.busy:
                del self._slots[conn_id]

    async def attach(self, conn: Any) -> None:
        """
        Send ``conn`` the whole map and keep it fed from now on.

        A connection attached before is started again from a new snapshot:
        the new viewer is registered at once, so an update still queued for
        the one it replaces finds that viewer gone and is not sent, and the
        snapshot waits for any delivery to the connection already under way,
        to the viewer it replaces or to one forgotten before it.

        Args:
            conn: The subscribing connection (a ``MonitorCommands``).
        """
        conn_id = conn.get_connection_id()
        self._drop_closed_slots()
        slot = self._slot_of(conn_id)
        viewer = _Viewer(conn, getattr(conn, '_session_epoch', 0), slot)
        self._viewers[conn_id] = viewer
        try:
            await slot.take()
            try:
                controls = list(self._server._task_control.values())
                state = EngineMapState(controls, list(self._server._connections.values()), time.monotonic())
                await self._deliver(conn_id, viewer, state, controls, subscribing=True)
            finally:
                slot.give_back()
        finally:
            # A snapshot that was not delivered is sent again by the next tick
            if self._viewers:
                self._ensure_timer()

    def detach(self, conn: Any) -> None:
        """Stop feeding ``conn``."""
        self._viewers.pop(conn.get_connection_id(), None)

    def _forget(self, conn_id: int, viewer: _Viewer) -> None:
        """Stop feeding ``viewer``, unless another viewer of the connection replaced it."""
        if self._viewers.get(conn_id) is viewer:
            del self._viewers[conn_id]

    def stop(self) -> None:
        """Forget every viewer and end the timer (the server is shutting down, or a test is over)."""
        self._viewers.clear()
        self._slots.clear()
        if self._timer is not None and not self._timer.done():
            self._timer.cancel()
        self._timer = None

    def _ensure_timer(self) -> None:
        """Start the timer unless it runs."""
        if self._timer is None or self._timer.done():
            self._timer = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        """Tick while there is a viewer; the timer ends with the last one."""
        while self._viewers:
            await asyncio.sleep(CONST_ENGINE_MAP_TICK_SECONDS)
            try:
                await self.tick()
            except Exception as e:
                self._server.debug_message(f'Engine map tick failed: {e}')

    def _still_subscribed(self, conn_id: int, viewer: _Viewer) -> bool:
        """Whether the viewer's connection is open, in the session that subscribed, with DASHBOARD still on."""
        from rocketride import EVENT_TYPE

        conn = viewer.conn
        if self._server._connections.get(conn_id) is not conn:
            return False
        if getattr(conn, '_session_epoch', 0) != viewer.epoch:
            return False
        wild = (getattr(conn, '_monitors', None) or {}).get('*', 0)
        return bool(getattr(wild, 'value', wild) & EVENT_TYPE.DASHBOARD.value)

    async def tick(self) -> None:
        """Send every viewer what changed since it was last sent anything."""
        # Step 1: forget the viewers that left, changed session or dropped the subscription
        for conn_id, viewer in list(self._viewers.items()):
            if not self._still_subscribed(conn_id, viewer):
                del self._viewers[conn_id]
        self._drop_closed_slots()
        if not self._viewers:
            return

        # Step 2: one reading of the server for every viewer
        controls = list(self._server._task_control.values())
        state = EngineMapState(controls, list(self._server._connections.values()), time.monotonic())

        # Step 3: every viewer at once, each send bounded, so a client that stopped reading holds back no other
        await asyncio.gather(
            *(self._feed_one(conn_id, viewer, state, controls) for conn_id, viewer in list(self._viewers.items()))
        )

    async def _feed_one(self, conn_id: int, viewer: _Viewer, state: EngineMapState, controls: List[Any]) -> None:
        """One viewer's part of a tick. Never waits for another delivery to the connection, and never raises."""
        # A delivery to the connection holds the turn or is being handed it: a subscription's own snapshot, which is
        # the handler's send and has no bound (a tick's own delivery ends before the next tick starts). Waiting for
        # it would hold this tick, and every later one, behind a client that may have stopped reading, so the viewer
        # is skipped. That snapshot's viewer is pending until it is delivered: unless it completes, the next tick
        # sends a whole snapshot, and if it does, the next tick sends what changed since the snapshot the client
        # then holds
        if not viewer.slot.try_take():
            return
        try:
            await self._deliver(conn_id, viewer, state, controls, subscribing=False)
        except Exception as e:
            self._server.debug_message(f'Failed to send an engine map update to connection {conn_id}: {e}')
        finally:
            viewer.slot.give_back()

    async def _deliver(
        self, conn_id: int, viewer: _Viewer, state: EngineMapState, controls: List[Any], subscribing: bool
    ) -> None:
        """
        Judge, project and send one viewer its snapshot or its update, in one step. The caller holds ``viewer.slot``.

        Args:
            conn_id: The connection's id.
            viewer: The viewer.
            state: The reading of the server to project.
            controls: The controls ``state`` was read from, for the viewer's scope.
            subscribing: The snapshot a subscription asked for: it is judged in full as a tick's delivery is (the
                session, the subscription and the scope can each change while it waits for an earlier delivery),
                and its send is the handler's own, unbounded. A tick's delivery is bounded (``_send_within``).
        """

        async def judge_and_send() -> None:
            # Step 1: judged when the send runs, with no await before it: a viewer replaced is sent nothing, and
            # one whose session ended or changed or whose subscription was dropped is forgotten until it subscribes
            # again
            if self._viewers.get(conn_id) is not viewer:
                return
            if not self._still_subscribed(conn_id, viewer):
                self._forget(conn_id, viewer)
                return

            # Step 2: what the viewer sees now. One whose permission lapsed sees nothing: its client is sent an
            # empty map marked ``lapsed`` once (a snapshot, so the client logs no task or engine as ended), whether
            # or not it held rows: a map that was empty already must still learn it is empty for another reason.
            # The viewer stays pending, sent nothing more until the permission returns and then sent the whole map.
            # A subscription made during the lapse is answered with the marked map again, as every subscription
            # is answered. What the client was told is the connection's, not the viewer's (``_Slot.told_lapsed``)
            slot = viewer.slot
            scope = viewer.conn.engine_map_scope(controls)
            rows = state.project(*scope) if scope is not None else {kind: {} for kind in _KINDS}
            if scope is None and slot.told_lapsed and not subscribing:
                viewer.pending = True
                return
            if viewer.pending or scope is None:
                body: Dict[str, Any] = {'action': 'engine_map', 'timestamp': time.time(), 'seq': viewer.seq}
                body.update({kind: list(rows[kind].values()) for kind in _KINDS})
                if scope is None:
                    # The map is empty because the viewer may not see it, not because nothing runs: the client says so
                    body['lapsed'] = True
            else:
                body = {'removed': {}}
                changed = False
                for kind in _KINDS:
                    before, after = viewer.sent[kind], rows[kind]
                    body[kind] = [row for row_id, row in after.items() if before.get(row_id) != row]
                    body['removed'][kind] = [row_id for row_id in before if row_id not in after]
                    changed = changed or bool(body[kind]) or bool(body['removed'][kind])
                if not changed:
                    return
                body.update(action='engine_map_update', timestamp=time.time(), seq=viewer.seq + 1)

            # Step 3: the rows count as sent once the event is delivered; one that times out or fails leaves the
            # viewer pending, and its next tick sends a snapshot. A cleared map stays pending, so the map comes back
            # whole with the permission. A send of the map may reach the client even if it does not complete, so
            # from its start the client no longer counts as told of a lapse; it is told once the marked map is
            # delivered whole
            viewer.pending = True
            if scope is not None:
                slot.told_lapsed = False
            await viewer.conn.send_event('apaevt_dashboard', body=body)
            viewer.sent, viewer.seq, viewer.pending = rows, body['seq'], scope is None
            slot.told_lapsed = scope is None

        if subscribing:
            await judge_and_send()
        else:
            await self._server._send_within(conn_id, judge_and_send(), 'engine map update')


def feed_of(server: Any) -> EngineMapFeed:
    """The server's one engine map feed, made the first time it is asked for."""
    found = vars(server).get('_engine_map_feed')
    if not isinstance(found, EngineMapFeed):
        found = vars(server)['_engine_map_feed'] = EngineMapFeed(server)
    return found
