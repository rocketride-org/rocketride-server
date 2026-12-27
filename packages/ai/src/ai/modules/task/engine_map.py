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
are every holder's work: only an operator is sent them. A private or
self-driven engine serves the controls of one owner, so whoever sees its
control is sent its figures.
"""

import asyncio
import hashlib
import secrets
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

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
            # Whether new requests of the control run on it: False for a set of an earlier configuration
            'current': found.global_key == current_key,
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


class _Viewer:
    """One subscribed connection: the session that subscribed, the rows it was sent last and its sequence."""

    __slots__ = ('conn', 'epoch', 'sent', 'seq')

    def __init__(self, conn: Any, epoch: int) -> None:
        """Start with nothing sent."""
        self.conn = conn
        self.epoch = epoch
        self.sent: Dict[str, Dict[str, Dict[str, Any]]] = {kind: {} for kind in _KINDS}
        self.seq = 0


class EngineMapFeed:
    """
    Sends each DASHBOARD subscriber the engine map, then what changed, once a tick.

    The feed's timer runs only while someone is subscribed. Each tick reads
    the server once (``EngineMapState``), projects it for each viewer and
    sends that viewer the rows that differ from the ones it was sent last,
    with the ids of the rows it no longer has: a control that ended, an
    engine nothing of theirs points to any more, a run they stopped seeing.

    Every event a viewer is sent carries the next ``seq`` of that viewer. A
    send that timed out is lost and the rows count as sent, so the client
    sees the gap in ``seq`` and subscribes again for a new snapshot.
    """

    def __init__(self, server: Any) -> None:
        """A feed of ``server`` with no viewer and no timer."""
        self._server = server
        self._viewers: Dict[int, _Viewer] = {}
        self._timer: Optional[asyncio.Task] = None

    @property
    def viewers(self) -> int:
        """How many connections are being fed."""
        return len(self._viewers)

    async def attach(self, conn: Any) -> None:
        """
        Send ``conn`` the whole map and keep it fed from now on.

        A connection attached before is started again from a new snapshot.

        Args:
            conn: The subscribing connection (a ``MonitorCommands``).
        """
        scope = conn.engine_map_scope(list(self._server._task_control.values()))
        if scope is None:
            return
        viewer = _Viewer(conn, getattr(conn, '_session_epoch', 0))
        visible, operator = scope
        state = EngineMapState(
            list(self._server._task_control.values()), list(self._server._connections.values()), time.monotonic()
        )
        rows = state.project(visible, operator)
        viewer.sent = rows
        self._viewers[conn.get_connection_id()] = viewer
        body = {'action': 'engine_map', 'timestamp': time.time(), 'seq': viewer.seq}
        body.update({kind: list(rows[kind].values()) for kind in _KINDS})
        await conn.send_event('apaevt_dashboard', body=body)
        self._ensure_timer()

    def detach(self, conn: Any) -> None:
        """Stop feeding ``conn``."""
        self._viewers.pop(conn.get_connection_id(), None)

    def stop(self) -> None:
        """Forget every viewer and end the timer (the server is shutting down, or a test is over)."""
        self._viewers.clear()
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
        if not self._viewers:
            return

        # Step 2: one reading of the server for every viewer; nothing awaits until the sends
        controls = list(self._server._task_control.values())
        state = EngineMapState(controls, list(self._server._connections.values()), time.monotonic())
        updates: List[Tuple[int, _Viewer, Dict[str, Any]]] = []
        for conn_id, viewer in list(self._viewers.items()):
            scope = viewer.conn.engine_map_scope(controls)
            if scope is None:
                # The permission lapsed: the connection is fed nothing more until it subscribes again
                del self._viewers[conn_id]
                continue
            rows = state.project(*scope)
            body: Dict[str, Any] = {'removed': {}}
            changed = False
            for kind in _KINDS:
                before, after = viewer.sent[kind], rows[kind]
                body[kind] = [row for row_id, row in after.items() if before.get(row_id) != row]
                body['removed'][kind] = [row_id for row_id in before if row_id not in after]
                changed = changed or bool(body[kind]) or bool(body['removed'][kind])
            if not changed:
                continue
            viewer.sent = rows
            viewer.seq += 1
            body.update(action='engine_map_update', timestamp=time.time(), seq=viewer.seq)
            updates.append((conn_id, viewer, body))

        # Step 3: the sends, each bounded so a client that stopped reading holds back no other
        for conn_id, viewer, body in updates:
            try:
                send = viewer.conn.send_event('apaevt_dashboard', body=body)
                await self._server._send_within(conn_id, send, 'engine map update')
            except Exception as e:
                self._server.debug_message(f'Failed to send an engine map update to connection {conn_id}: {e}')


def feed_of(server: Any) -> EngineMapFeed:
    """The server's one engine map feed, made the first time it is asked for."""
    found = vars(server).get('_engine_map_feed')
    if not isinstance(found, EngineMapFeed):
        found = vars(server)['_engine_map_feed'] = EngineMapFeed(server)
    return found
