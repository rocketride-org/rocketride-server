"""
Unit tests for ai.modules.task.task_server.TaskServer.

TaskServer is the central orchestrator. Its ``__init__`` spawns two
background asyncio tasks (``_cleanup_tasks`` and ``_monitor_ttl``) and
binds to a WebServer instance, so real construction touches a lot of
machinery. Tests therefore bypass ``__init__`` via ``__new__`` and seed
just the attributes the method under test consults.

Focus areas:

- ``release_unauthed_slot`` — IP rate-limit slot accounting
- ``_next_connection_id`` — monotonic id generator
- ``assign_port`` / ``release_port`` — managed port pool
- ``control_by_key`` / ``_verify_control`` — registry lookup and the run-scoped check
- ``_dapbase_on_connected`` / ``_dapbase_on_disconnected``
- ``broadcast_server_event`` / ``broadcast_task_event`` — error tolerance
- ``store`` property — lazy initialization
"""

from __future__ import annotations

import asyncio
import itertools
import errno
import heapq
import socket
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import EVENT_TYPE

from ai.modules.task import task_server as task_server_module
from ai.modules.task.pipeline import FORMAT_MARKER_MISSING, FORMAT_MARKER_MISSING_VERSION
from ai.modules.task.task_control import DeploymentRef, TaskControl
from ai.modules.task.task_server import ControlRegistry, EngineRegistry, TaskServer, _RejoinReleases
from ai.modules.task.types import EngineState, TaskError
from tests.loop_sleep import break_after, patch_module_sleep
from ai.modules.task.trace_owner import TraceOwners

# A registry key: the control id start_task mints (=control/ and 32 hex characters).
KEY = '=control/c0ffee00c0ffee00c0ffee00c0ffee00'


def _make_server(*, config=None, web_server=None):
    """
    Build a TaskServer with ``__init__`` bypassed.

    Tests seed the attributes the method under test actually reads. Background
    tasks are not started (no asyncio.create_task call), so there is nothing
    to cancel at teardown.

    Args:
        config: optional config dict the server should expose as ``_config``.
        web_server: optional parent WebServer stand-in (sets ``_server``).

    Returns:
        TaskServer: a test-ready instance.
    """
    ts = TaskServer.__new__(TaskServer)
    ts._engines_stopping = set()
    ts._task_control = ControlRegistry()
    ts._rejoin_releases = _RejoinReleases(ts._release_control_globals)
    ts._engines = EngineRegistry(on_unregister=ts._rejoin_releases.forget_engine)
    ts._engine_unavailable = {}
    ts.trace_owners = TraceOwners()
    ts._deployment_revoked = {}
    ts._engine_ids = itertools.count(1)
    ts._node_id = 1
    ts._engine_restarts = {}
    ts._restart_tasks = set()
    ts._release_tasks = set()
    ts._ttl_stops = set()
    ts._connections = {}
    ts._connection_id = 0
    ts._unauthed_by_ip = {}
    ts._allocated_ports = []
    ts._reserved_ports = set()
    ts._control_expiry = []
    ts._engine_expiry = []
    ts._expiry_gen = 0
    ts._store_instance = None
    ts._config = config if config is not None else {}
    ts._launcher = None
    ts._server = web_server or MagicMock()
    ts.debug_message = MagicMock()
    return ts


def _make_control(*, key=KEY, user_id='user-1', team_id='team-1', task=None, ttl=900):
    """
    Build a TaskControl-shaped stand-in carrying the attributes the registry
    lookups, the broadcast path and the cleanup loops read.

    Args:
        key: registry key (the control id; lookup key in ``_task_control``).
        user_id: owner user id (used by run-scoped checks).
        team_id: owning team id (used by permission resolution).
        task: the underlying engine stand-in (defaults to a MagicMock).
        ttl: the control's idle ttl in seconds (0 = no idle limit).

    Returns:
        SimpleNamespace: control structure stand-in.
    """
    return SimpleNamespace(
        id='acme.proj-1.src-1',
        key=key,
        control_id=key,
        index_key=f'me.{user_id}.{user_id}.acme.proj-1.src-1',
        config_hash='',
        global_key='',
        last_activity=0.0,
        address='acme.proj-1.src-1',
        developer_id='acme',
        userId=user_id,
        teamId=team_id,
        run_kind='dev',
        owner_kind='user',
        owner_id=user_id,
        owner=f'=user/{user_id}',
        caller_id=user_id,
        pinned_version=None,
        project_id='proj-1',
        source='src-1',
        ttl=ttl,
        dormant=False,
        deployment=None,
        registered_at=0.0,
        draining=[],
        task=task or MagicMock(),
        # Its paying org, as the registry indexes it (TaskControl.billing)
        billing=SimpleNamespace(org_id='org-1', team_id=team_id, user_id=user_id),
    )


# ---------------------------------------------------------------------------
# release_unauthed_slot
# ---------------------------------------------------------------------------


def test_release_unauthed_slot_decrements_count():
    """A non-final release reduces the per-IP count by 1."""
    ts = _make_server()
    ts._unauthed_by_ip = {'1.2.3.4': 3}
    ts.release_unauthed_slot('1.2.3.4')
    assert ts._unauthed_by_ip['1.2.3.4'] == 2


def test_release_unauthed_slot_removes_entry_at_one():
    """When the count is 1, the entry is removed entirely (no zero-valued keys)."""
    ts = _make_server()
    ts._unauthed_by_ip = {'1.2.3.4': 1}
    ts.release_unauthed_slot('1.2.3.4')
    assert '1.2.3.4' not in ts._unauthed_by_ip


def test_release_unauthed_slot_handles_missing_ip():
    """Releasing an IP that was never tracked is a no-op (no KeyError)."""
    ts = _make_server()
    ts.release_unauthed_slot('5.6.7.8')  # must not raise
    assert ts._unauthed_by_ip == {}


def test_release_unauthed_slot_ignores_empty_ip():
    """Empty-string IP is a no-op (defensive guard)."""
    ts = _make_server()
    ts._unauthed_by_ip = {'1.2.3.4': 2}
    ts.release_unauthed_slot('')
    assert ts._unauthed_by_ip == {'1.2.3.4': 2}


# ---------------------------------------------------------------------------
# _next_connection_id
# ---------------------------------------------------------------------------


def test_next_connection_id_starts_at_one_and_monotonic():
    """First call returns 1; subsequent calls strictly increase."""
    ts = _make_server()
    assert ts._next_connection_id() == 1
    assert ts._next_connection_id() == 2
    assert ts._next_connection_id() == 3


# ---------------------------------------------------------------------------
# assign_port / release_port
# ---------------------------------------------------------------------------


def _patch_probe(monkeypatch, probe):
    """
    Install a stand-in for the port probe.

    _probe_port is a staticmethod, so a bare function assigned to the class
    would be bound and receive self; the wrapping lives here rather than in
    every test.

    Args:
        monkeypatch (pytest.MonkeyPatch): fixture performing the swap.
        probe (Callable[[int], Optional[int]]): verdict for a given port.

    Returns:
        None
    """
    monkeypatch.setattr(TaskServer, '_probe_port', staticmethod(probe))


@pytest.fixture
def all_ports_bindable(monkeypatch):
    """
    Report every port as bindable.

    Keeps the pool-bookkeeping tests independent of whatever the host machine
    happens to have bound or reserved — on a developer box the default 20000 is
    routinely held by another engine.

    Args:
        monkeypatch (pytest.MonkeyPatch): fixture used to swap the probe.

    Returns:
        None
    """
    _patch_probe(monkeypatch, lambda port: None)


def _probe_returning(**by_port):
    """
    Build a probe stub with a per-port verdict.

    Args:
        **by_port: mapping of ``p<port>`` to the errno that port should report;
            any port not named is reported bindable.

    Returns:
        Callable[[int], Optional[int]]: stand-in for ``_probe_port``.
    """
    table = {int(k[1:]): v for k, v in by_port.items()}
    return lambda port: table.get(port)


def test_assign_port_uses_default_base_port(all_ports_bindable):
    """Without a configured base_port, allocation starts at 20000."""
    ts = _make_server()
    assert ts.assign_port() == 20000
    assert ts._allocated_ports == [20000]


def test_assign_port_respects_configured_base_port(all_ports_bindable):
    """`_config['base_port']` overrides the default starting port."""
    ts = _make_server(config={'base_port': 30000})
    assert ts.assign_port() == 30000


def test_assign_port_respects_configured_port_window(all_ports_bindable):
    """`_config['port_window']` bounds how many ports are handed out from the base."""
    ts = _make_server(config={'base_port': 30000, 'port_window': 3})
    assert [ts.assign_port() for _ in range(3)] == [30000, 30001, 30002]
    with pytest.raises(RuntimeError, match='No available ports in the range 30000-30002'):
        ts.assign_port()


def test_assign_port_default_window_is_10000(monkeypatch):
    """Without a configured port_window, the window spans 10000 ports."""
    probed = []

    def _probe(port):
        probed.append(port)
        return errno.EADDRINUSE

    _patch_probe(monkeypatch, _probe)
    ts = _make_server(config={'base_port': 30000})
    with pytest.raises(RuntimeError, match='No available ports in the range 30000-39999'):
        ts.assign_port()
    assert probed[0] == 30000 and probed[-1] == 39999 and len(probed) == 10000


def test_assign_port_clamp_message_names_the_configured_window(monkeypatch):
    """A clamped window is compared against the configured size, not the default."""
    _patch_probe(monkeypatch, lambda port: errno.EADDRINUSE)
    ts = _make_server(config={'base_port': 65500, 'port_window': 200})
    with pytest.raises(RuntimeError, match='The window is 36 ports, not 200'):
        ts.assign_port()


def test_assign_port_returns_next_free_in_range(all_ports_bindable):
    """Allocations skip already-taken ports and return the next free one."""
    ts = _make_server()
    ts._allocated_ports = [20000, 20001, 20002]
    assert ts.assign_port() == 20003


def test_release_port_frees_allocated_port():
    """release_port removes the entry from `_allocated_ports`."""
    ts = _make_server()
    ts._allocated_ports = [20000, 20001]
    ts.release_port(20000)
    assert ts._allocated_ports == [20001]


def test_release_port_unknown_is_noop():
    """Releasing a port that was never allocated is a no-op."""
    ts = _make_server()
    ts._allocated_ports = [20000]
    ts.release_port(99999)  # must not raise
    assert ts._allocated_ports == [20000]


def test_assign_port_exhausts_after_10000(all_ports_bindable):
    """When every port in the 10000-wide window is taken, allocation raises."""
    ts = _make_server()
    ts._allocated_ports = list(range(20000, 30000))
    with pytest.raises(RuntimeError, match='No available ports'):
        ts.assign_port()


def test_assign_port_skips_unbindable_port(monkeypatch):
    """A port the probe rejects is passed over for the next one."""
    _patch_probe(monkeypatch, _probe_returning(p20000=errno.EADDRINUSE))
    ts = _make_server()
    assert ts.assign_port() == 20001
    assert ts._allocated_ports == [20001]


def test_assign_port_reprobes_ports_in_use(monkeypatch):
    """An occupied port is probed again next time, because its owner can exit."""
    probed = []

    def _probe(port):
        probed.append(port)
        return errno.EADDRINUSE if port == 20000 else None

    _patch_probe(monkeypatch, _probe)
    ts = _make_server()
    ts.assign_port()
    ts.assign_port()
    assert probed.count(20000) == 2
    assert ts._reserved_ports == set()


def test_assign_port_does_not_hand_back_a_released_but_still_held_port(monkeypatch):
    """A released port whose old owner still holds the socket is skipped.

    Teardown returns ports to the pool without waiting for the child to exit,
    so the next allocation would otherwise be handed a port that is still bound.
    """
    _patch_probe(monkeypatch, _probe_returning(p20000=errno.EADDRINUSE))
    ts = _make_server()
    ts._allocated_ports = [20000]
    ts.release_port(20000)
    assert ts.assign_port() == 20001


def test_assign_port_caches_system_reserved_ports(monkeypatch):
    """An EACCES port is remembered and never probed a second time."""
    probed = []

    def _probe(port):
        probed.append(port)
        return errno.EACCES if port == 20000 else None

    _patch_probe(monkeypatch, _probe)
    ts = _make_server()
    assert ts.assign_port() == 20001
    assert ts.assign_port() == 20002
    assert probed.count(20000) == 1
    assert ts._reserved_ports == {20000}


def test_assign_port_exhausted_blames_system_reservations(monkeypatch):
    """When every candidate is forbidden, the message names the OS reservation."""
    _patch_probe(monkeypatch, lambda port: errno.EACCES)
    ts = _make_server(config={'base_port': 30000})
    with pytest.raises(RuntimeError, match='reserved by the operating system'):
        ts.assign_port()


def test_assign_port_exhausted_blames_other_processes(monkeypatch):
    """When every candidate is occupied, the message names other processes."""
    _patch_probe(monkeypatch, lambda port: errno.EADDRINUSE)
    ts = _make_server()
    with pytest.raises(RuntimeError, match='in use by other processes'):
        ts.assign_port()


def test_assign_port_exhausted_reports_unexpected_errno(monkeypatch):
    """A probe failing for our own reasons is reported as itself, not as 'in use'.

    One port reports a genuine conflict, so the our-fault fallback below does
    not apply and the window really is refused.
    """
    _patch_probe(monkeypatch, lambda port: errno.EADDRINUSE if port == 20000 else errno.EMFILE)
    ts = _make_server()
    with pytest.raises(RuntimeError, match=f'most probes failed unexpectedly, last with errno {errno.EMFILE}'):
        ts.assign_port()


def test_assign_port_falls_back_when_every_probe_fails_for_our_own_reasons(monkeypatch):
    """An fd ceiling must not become a refusal to launch.

    When every probe fails for a reason of ours rather than the pool's, nothing
    was learned about the ports. The child is a separate process with its own
    descriptor table and would very likely bind, so degrade to what the old
    allocator did instead of failing the task.
    """
    _patch_probe(monkeypatch, lambda port: errno.EMFILE)
    ts = _make_server()
    assert ts.assign_port() == 20000
    assert ts._allocated_ports == [20000]


def test_assign_port_drops_stale_reservations_before_giving_up(monkeypatch):
    """A window that looks fully reserved is re-probed once with a clean cache.

    Windows exclusion ranges come and go as Hyper-V, WSL and Docker start and
    stop, so a cached EACCES can outlive the reservation. Without this the
    usable window could only shrink, and a long-lived engine would end up
    refusing every task while `netsh` reported no exclusions at all.
    """
    _patch_probe(monkeypatch, lambda port: None)
    ts = _make_server()
    # Cached earlier, when the range really was excluded. The OS has since let
    # it go, but nothing re-probes a cached port, so the pool looks empty.
    ts._reserved_ports = set(range(20000, 30000))

    assert ts.assign_port() == 20000
    assert ts._reserved_ports == set(), 'the stale cache must not survive the retry'


def test_assign_port_does_not_resweep_when_the_cache_was_not_consulted(monkeypatch):
    """A window exhausted by live probes has nothing stale to forget.

    Re-probing it would spend a second full sweep of syscalls on the event loop
    for nothing, so the retry is gated on cached verdicts actually being used.
    """
    probed = []

    def _probe(port):
        probed.append(port)
        return errno.EADDRINUSE

    _patch_probe(monkeypatch, _probe)
    ts = _make_server()

    with pytest.raises(RuntimeError, match='in use by other processes'):
        ts.assign_port()

    assert len(probed) == 10000, f'expected one sweep of the window, got {len(probed)} probes'


def test_assign_port_exhausted_says_the_window_was_clamped(monkeypatch):
    """A base high enough to run past 65535 gets a short window; say so.

    Otherwise the message advises widening a window that cannot widen upward.
    """
    _patch_probe(monkeypatch, lambda port: errno.EADDRINUSE)
    ts = _make_server(config={'base_port': 60000})
    with pytest.raises(RuntimeError, match='was clamped'):
        ts.assign_port()


def test_assign_port_exhausted_names_a_tied_cause(monkeypatch):
    """On a tie the message must not silently pick one of two very different paths."""
    _patch_probe(monkeypatch, lambda port: errno.EACCES if port < 25000 else errno.EADDRINUSE)
    ts = _make_server()
    with pytest.raises(RuntimeError, match='tied with'):
        ts.assign_port()


def test_assign_port_exhausted_by_self_does_not_blame_other_processes(all_ports_bindable):
    """The self-allocated message must not send the reader hunting other processes."""
    ts = _make_server()
    ts._allocated_ports = list(range(20000, 30000))
    with pytest.raises(RuntimeError) as excinfo:
        ts.assign_port()
    message = str(excinfo.value)
    assert 'already allocated by this server' in message
    assert 'ss -ltn' not in message
    assert 'netsh' not in message
    assert 'lsof' not in message


def test_assign_port_rejects_window_past_the_last_valid_port(monkeypatch):
    """A base_port above 65535 leaves an empty window and never reaches a probe."""
    probed = []
    _patch_probe(monkeypatch, lambda port: probed.append(port))
    ts = _make_server(config={'base_port': 70000})
    with pytest.raises(RuntimeError, match='leaves no ports at or below 65535'):
        ts.assign_port()
    assert probed == []


@pytest.mark.parametrize('window', [0, -5])
def test_assign_port_names_port_window_when_non_positive(monkeypatch, window):
    """A non-positive port_window reports port_window instead of blaming base_port."""
    probed = []
    _patch_probe(monkeypatch, lambda port: probed.append(port))
    ts = _make_server(config={'base_port': 30000, 'port_window': window})
    with pytest.raises(RuntimeError, match='port_window'):
        ts.assign_port()
    assert probed == []


def test_assign_port_never_returns_port_zero(all_ports_bindable):
    """base_port 0 must not yield port 0, which means 'any port' to bind()."""
    ts = _make_server(config={'base_port': 0})
    assert ts.assign_port() == 1


def test_assign_port_returns_a_bindable_port():
    """The unpatched allocator returns a port the caller can really bind."""
    ts = _make_server()
    port = ts.assign_port()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(('127.0.0.1', port))
    finally:
        sock.close()


def test_probe_port_detects_a_held_port():
    """_probe_port reports EADDRINUSE while a socket holds the port, None after."""
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        holder.bind(('127.0.0.1', 0))
        port = holder.getsockname()[1]
        assert TaskServer._probe_port(port) == errno.EADDRINUSE
    finally:
        holder.close()

    assert TaskServer._probe_port(port) is None


def test_probe_port_never_reports_a_failed_bind_as_free(monkeypatch):
    """An OSError carrying no errno must not read as 'port is free'."""

    class _NoErrnoSocket:
        # _probe_port opens the socket with `with`, so the stub is a context
        # manager rather than something with a close().
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def bind(self, address):
            raise OSError()

    monkeypatch.setattr(task_server_module.socket, 'socket', lambda *a, **kw: _NoErrnoSocket())
    assert TaskServer._probe_port(20000) == errno.EADDRINUSE


# ---------------------------------------------------------------------------
# control_by_key / _verify_control
# ---------------------------------------------------------------------------


def test_control_by_key_returns_registered_control():
    """A registered key returns the matching TaskControl structure."""
    ts = _make_server()
    control = _make_control()
    ts._task_control[KEY] = control
    assert ts.control_by_key(KEY) is control


def test_control_by_key_empty_key_carries_a_code():
    """An empty key is simply not registered: TASK_NOT_REGISTERED, no ValueError."""
    ts = _make_server()
    with pytest.raises(TaskError) as excinfo:
        ts.control_by_key('')
    assert excinfo.value.code == TaskError.NOT_REGISTERED


def test_control_by_key_unknown_key_raises_runtime():
    """An unknown key raises RuntimeError (existing handlers still catch it)."""
    ts = _make_server()
    with pytest.raises(RuntimeError, match='not running'):
        ts.control_by_key('=control/deadbeefdeadbeefdeadbeefdeadbeef')


def test_control_by_key_unknown_key_carries_a_code():
    """The failure is classifiable without matching the English message (#2097)."""
    ts = _make_server()
    with pytest.raises(TaskError) as excinfo:
        ts.control_by_key('=control/deadbeefdeadbeefdeadbeefdeadbeef')
    assert excinfo.value.code == TaskError.NOT_REGISTERED
    assert isinstance(excinfo.value, RuntimeError)


def test_verify_control_denies_without_membership(monkeypatch):
    """No permissions on the run -> uniform access-denied error."""
    from ai.modules.task import task_server as ts_mod

    monkeypatch.setattr(ts_mod, 'resolve_run_permissions', lambda info, control: [])
    account = SimpleNamespace(userId='u', devTeam='t', sysPermissions=[])

    with pytest.raises(PermissionError, match='no permissions for this task'):
        TaskServer._verify_control(_make_control(), account, 'task.data')


def test_verify_control_enforces_permission(monkeypatch):
    """Membership without the required permission raises PermissionError."""
    from ai.modules.task import task_server as ts_mod

    monkeypatch.setattr(ts_mod, 'resolve_run_permissions', lambda info, control: ['task.monitor'])
    account = SimpleNamespace(userId='u', devTeam='t', sysPermissions=[])

    with pytest.raises(PermissionError, match="'task.data' denied"):
        TaskServer._verify_control(_make_control(), account, 'task.data')


def test_verify_control_passes_when_granted(monkeypatch):
    """A granted permission returns the control unmodified."""
    from ai.modules.task import task_server as ts_mod

    monkeypatch.setattr(ts_mod, 'resolve_run_permissions', lambda info, control: ['task.data'])
    control = _make_control()
    account = SimpleNamespace(userId='u', devTeam='t', sysPermissions=[])

    assert TaskServer._verify_control(control, account, 'task.data') is control


def test_verify_control_sys_admin_bypasses():
    """sys.admin is granted INSIDE resolve_run_permissions (it returns the
    full permission set) — deliberately no outer short-circuit.
    """
    control = _make_control()
    # No organization at all: only the resolver's sys.admin expansion grants.
    account = SimpleNamespace(userId='u', devTeam='t', sysPermissions=['sys.admin'], organization=None)

    assert TaskServer._verify_control(control, account, 'task.data') is control


def _seen_run(owner_kind, caller_id, *, team_id='team-1', org_id='org-1'):
    """A run as run_view reads it: its owner, its caller, its ledger team and paying org."""
    owner_id = {'user': caller_id or 'user-a', 'team': team_id, 'org': org_id}[owner_kind]
    return SimpleNamespace(
        owner_kind=owner_kind,
        owner_id=owner_id,
        caller_id=caller_id,
        teamId=team_id if owner_kind != 'org' else '',
        orgId=org_id,
    )


def _seer(user_id='user-a', *, team_perms=('task.data',), org_admin=False):
    """A person of org-1 holding ``team_perms`` on team-1."""
    return SimpleNamespace(
        userId=user_id,
        sysPermissions=[],
        organization={
            'id': 'org-1',
            'permissions': ['org.admin'] if org_admin else [],
            'teams': [{'id': 'team-1', 'permissions': list(team_perms)}],
        },
    )


@pytest.mark.parametrize(
    'account, run',
    [
        # own: an org run's caller sees their own (task status, its pipeline, a subscription by its id)
        (_seer('user-a'), _seen_run('org', 'user-a')),
        # team: task.monitor on the run's team
        (_seer('user-z', team_perms=('task.monitor',)), _seen_run('team', 'user-a')),
        # org: an org admin sees a member's own run, sent or of their @me publication
        (_seer('user-z', team_perms=(), org_admin=True), _seen_run('user', 'user-a')),
    ],
)
def test_verify_control_task_monitor_asks_run_view(account, run):
    """task.monitor asks to SEE the run: the one rule (run_view) answers, not the owner's permission list."""
    assert TaskServer._verify_control(run, account, 'task.monitor') is run


def test_verify_control_task_monitor_refuses_a_run_the_person_does_not_see():
    """A member without a view of another caller's run is refused it, uniformly."""
    member = _seer('user-b', team_perms=('task.data', 'task.control'))
    with pytest.raises(PermissionError, match="'task.monitor' denied"):
        TaskServer._verify_control(_seen_run('team', 'user-a'), member, 'task.monitor')
    with pytest.raises(PermissionError, match='no permissions for this task'):
        TaskServer._verify_control(_seen_run('org', 'user-a'), member, 'task.monitor')
    # A member's own run is not a teammate's to watch
    with pytest.raises(PermissionError):
        TaskServer._verify_control(_seen_run('user', 'user-a'), member, 'task.monitor')
    # Acting is unchanged: an org run's caller holds task.data on it and no task.control
    with pytest.raises(PermissionError, match="'task.control' denied"):
        TaskServer._verify_control(_seen_run('org', 'user-a'), _seer('user-a'), 'task.control')


# ---------------------------------------------------------------------------
# Connection registry — _dapbase_on_connected / _dapbase_on_disconnected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dapbase_on_connected_registers_connection():
    """_dapbase_on_connected adds the conn to `_connections` keyed by its id."""
    ts = _make_server()
    conn = MagicMock()
    conn.get_connection_id.return_value = 42
    conn._client_ip = '127.0.0.1'

    await TaskServer._dapbase_on_connected(ts, conn)

    assert ts._connections[42] is conn


# ---------------------------------------------------------------------------
# broadcast_server_event / broadcast_task_event
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_broadcast_server_event_calls_each_connection():
    """Every connection receives the event payload."""
    ts = _make_server()
    a, b, c = MagicMock(), MagicMock(), MagicMock()
    a.send_server_event = AsyncMock()
    b.send_server_event = AsyncMock()
    c.send_server_event = AsyncMock()
    ts._connections = {1: a, 2: b, 3: c}

    payload = {'event': 'dashboard', 'body': {'action': 'x'}}
    await TaskServer.broadcast_server_event(ts, type='etype', event=payload, user_id='user-1')

    for conn in (a, b, c):
        conn.send_server_event.assert_awaited_once_with('etype', event=payload, user_id='user-1', org_id=None)


@pytest.mark.asyncio
async def test_broadcast_server_event_isolates_failures():
    """A single connection raising must not stop the broadcast to others."""
    ts = _make_server()
    bad = MagicMock()
    bad.send_server_event = AsyncMock(side_effect=RuntimeError('boom'))
    good = MagicMock()
    good.send_server_event = AsyncMock()
    ts._connections = {1: bad, 2: good}

    await TaskServer.broadcast_server_event(ts, type='etype', event={'event': 'x', 'body': None})

    good.send_server_event.assert_awaited_once()
    ts.debug_message.assert_called_once()  # logged the bad connection


@pytest.mark.asyncio
async def test_broadcast_task_event_skips_when_key_unknown():
    """If the key is not in the task registry, the broadcast short-circuits."""
    ts = _make_server()
    conn = MagicMock()
    conn.send_task_event = AsyncMock()
    ts._connections = {1: conn}

    await TaskServer.broadcast_task_event(ts, event_type=EVENT_TYPE.SUMMARY, key=KEY, event={'event': 'x'})

    conn.send_task_event.assert_not_called()


@pytest.mark.asyncio
async def test_broadcast_task_event_calls_each_subscriber():
    """All connections receive the event when the task key is registered."""
    ts = _make_server()
    ts._task_control[KEY] = _make_control()

    a, b = MagicMock(), MagicMock()
    a.send_task_event = AsyncMock()
    b.send_task_event = AsyncMock()
    ts._connections = {1: a, 2: b}

    payload = {'event': 'summary', 'body': {}}
    await TaskServer.broadcast_task_event(ts, event_type=EVENT_TYPE.SUMMARY, key=KEY, event=payload)

    a.send_task_event.assert_awaited_once_with(EVENT_TYPE.SUMMARY, key=KEY, event=payload)
    b.send_task_event.assert_awaited_once_with(EVENT_TYPE.SUMMARY, key=KEY, event=payload)


@pytest.mark.asyncio
async def test_broadcast_task_event_silently_skips_permission_errors():
    """PermissionError from a connection is treated as normal (not logged)."""
    ts = _make_server()
    ts._task_control[KEY] = _make_control()

    denied = MagicMock()
    denied.send_task_event = AsyncMock(side_effect=PermissionError('no monitor'))
    other = MagicMock()
    other.send_task_event = AsyncMock()
    ts._connections = {1: denied, 2: other}

    await TaskServer.broadcast_task_event(ts, event_type=EVENT_TYPE.SUMMARY, key=KEY, event={'event': 'x'})

    other.send_task_event.assert_awaited_once()
    ts.debug_message.assert_not_called()  # permission errors are normal


@pytest.mark.asyncio
async def test_broadcast_task_event_logs_other_exceptions():
    """Non-permission errors are logged but the broadcast continues."""
    ts = _make_server()
    ts._task_control[KEY] = _make_control()

    bad = MagicMock()
    bad.send_task_event = AsyncMock(side_effect=RuntimeError('boom'))
    good = MagicMock()
    good.send_task_event = AsyncMock()
    ts._connections = {1: bad, 2: good}

    await TaskServer.broadcast_task_event(ts, event_type=EVENT_TYPE.SUMMARY, key=KEY, event={'event': 'x'})

    good.send_task_event.assert_awaited_once()
    ts.debug_message.assert_called_once()


# ---------------------------------------------------------------------------
# store property — lazy initialization
# ---------------------------------------------------------------------------


def test_store_property_returns_process_singleton(monkeypatch):
    """TaskServer.store IS the process singleton — server code and
    Store.file_store(ctx) call sites can never diverge onto different stores.
    """
    from ai.modules.task import task_server as ts_mod

    fake_store = MagicMock(name='store')
    monkeypatch.setattr(ts_mod.Store, '_instance', fake_store)

    ts = _make_server()
    assert ts.store is fake_store
    assert ts.store is ts_mod.Store.instance()


# ---------------------------------------------------------------------------
# _cleanup_tasks / _monitor_ttl — one-iteration tests
# ---------------------------------------------------------------------------


class _LoopBreak(BaseException):
    """Sentinel BaseException used to break out of background loops.

    The bodies of ``_cleanup_tasks`` and ``_monitor_ttl`` wrap each
    iteration in ``except Exception`` to keep the server resilient. We need
    to escape the loop without being caught — BaseException subclasses
    (like ``KeyboardInterrupt``) bypass ``except Exception``.
    """


@pytest.mark.asyncio
async def test_cleanup_tasks_removes_completed_expired_task(monkeypatch):
    """
    A completed task whose endTime is older than the grace window is removed.

    The loop normally runs forever, so the wait between its passes raises instead: the body runs
    once and the raise ends it. The fake reaches this module alone (see ``tests.loop_sleep``),
    not every coroutine in the process.
    """
    from ai.modules.task import task_server as ts_mod

    # End the loop at its first wait: one pass of the body, then out
    patch_module_sleep(monkeypatch, ts_mod, break_after(0, _LoopBreak))
    monkeypatch.setattr(ts_mod.time, 'time', lambda: 10_000.0)
    monkeypatch.setattr(ts_mod, 'CONST_CLEANUP_DELAY_TIME', 60.0)

    ts = _make_server()
    ts.remove_task = AsyncMock()

    task = MagicMock()
    task.is_task_complete = MagicMock(return_value=True)
    # endTime well in the past: 10000 - 200 -> grace window expired
    task.get_status = MagicMock(return_value=SimpleNamespace(endTime=9_000.0))
    ts._task_control['=control/01d001d001d001d001d001d001d001d0'] = _make_control(
        key='=control/01d001d001d001d001d001d001d001d0', task=task
    )

    with pytest.raises(_LoopBreak):
        await TaskServer._cleanup_tasks(ts)

    ts.remove_task.assert_awaited_once_with('=control/01d001d001d001d001d001d001d001d0')


@pytest.mark.asyncio
async def test_cleanup_tasks_skips_running_task(monkeypatch):
    """A still-running (incomplete) task is NOT removed by the cleanup loop."""
    from ai.modules.task import task_server as ts_mod

    # One pass of the body, then the wait raises; this module's sleep only
    patch_module_sleep(monkeypatch, ts_mod, break_after(0, _LoopBreak))

    ts = _make_server()
    ts.remove_task = AsyncMock()

    task = MagicMock()
    task.is_task_complete = MagicMock(return_value=False)
    ts._task_control['=control/a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0'] = _make_control(
        key='=control/a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0', task=task
    )

    with pytest.raises(_LoopBreak):
        await TaskServer._cleanup_tasks(ts)

    ts.remove_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_cleanup_tasks_looks_at_the_runtimes_leftovers_though_a_task_fails(monkeypatch):
    """
    A pass asks the runtime to remove its leftovers whatever becomes of the tasks (#4352).

    A task whose removal raises ends the pass there and meets every later one, so a look that came after the
    tasks would never be reached.
    """
    from ai.modules.task import task_server as ts_mod

    # Three passes of the body, then the wait raises; this module's sleep only
    patch_module_sleep(monkeypatch, ts_mod, break_after(2, _LoopBreak))
    monkeypatch.setattr(ts_mod.time, 'time', lambda: 10_000.0)

    ts = _make_server()
    ts._launcher = MagicMock()
    ts.remove_task = AsyncMock(side_effect=RuntimeError('store is down'))

    task = MagicMock()
    task.is_task_complete = MagicMock(return_value=True)
    task.get_status = MagicMock(return_value=SimpleNamespace(endTime=1.0))
    key = '=control/01d001d001d001d001d001d001d001d0'
    ts._task_control[key] = _make_control(key=key, task=task)

    with pytest.raises(_LoopBreak):
        await TaskServer._cleanup_tasks(ts)

    assert ts.remove_task.await_count == 3
    assert ts._launcher.cleanup_leftovers.call_count == 3


# ---------------------------------------------------------------------------
# _monitor_ttl — one-iteration test
# ---------------------------------------------------------------------------


def _ttl_control(ts, key, *, ttl, idle, trigger='', pipeline_event=None, now=None):
    """
    Register a real TaskControl idle for ``idle`` seconds and schedule its expiry.

    Args:
        ts: The server under test.
        key: The control's registry key.
        ttl: The control's idle ttl (0 = no idle limit).
        idle: Seconds since the control's last activity.
        trigger: What started the run: off the deploy rail (``''``,
            ``'submit'``) its own pipeline events count as activity.
        pipeline_event: The control's own last pipeline event (monotonic);
            default: the last activity, never newer (#4235).
        now: Monotonic time of the registration (default: the machine's clock).

    Returns:
        TaskControl: the registered control.
    """
    task = MagicMock()
    task.is_task_complete = MagicMock(return_value=False)
    control = TaskControl(id=key, key=key, trigger=trigger, ttl=ttl, task=task)
    control.last_activity = (time.monotonic() if now is None else now) - idle
    control.last_pipeline_event = control.last_activity if pipeline_event is None else pipeline_event
    ts._task_control[key] = control
    ts._schedule_control(control)
    return control


@pytest.mark.asyncio
async def test_monitor_ttl_terminates_idle_task(monkeypatch):
    """A control whose OWN idle time reached its ttl is released by the TTL monitor."""
    from ai.modules.task import task_server as ts_mod

    # One completed wait, so the body runs twice and the second wait ends it. The count belongs to
    # this fake, and the fake to this module: nothing else in the loop can spend the pass.
    patch_module_sleep(monkeypatch, ts_mod, break_after(1, _LoopBreak))
    monkeypatch.setattr(ts_mod, 'CONST_TTL_CHECK', 60)

    ts = _make_server()
    ts.stop_task = AsyncMock()
    _ttl_control(ts, 'idle', ttl=100, idle=100)

    with pytest.raises(_LoopBreak):
        await TaskServer._monitor_ttl(ts)

    # The reason MUST be 'ttl': it is what makes the run record as a
    # completed window instead of a cancelled run.
    ts.stop_task.assert_awaited_once_with('idle', reason='ttl')


@pytest.mark.asyncio
async def test_monitor_ttl_skips_task_with_zero_ttl(monkeypatch):
    """A control with ttl 0 has no timeout: it is never scheduled, never terminated."""
    from ai.modules.task import task_server as ts_mod

    # One completed wait, as above
    patch_module_sleep(monkeypatch, ts_mod, break_after(1, _LoopBreak))

    ts = _make_server()
    ts.stop_task = AsyncMock()
    _ttl_control(ts, 'immortal', ttl=0, idle=999_999)

    with pytest.raises(_LoopBreak):
        await TaskServer._monitor_ttl(ts)

    assert ts._control_expiry == []
    ts.stop_task.assert_not_awaited()


# ---------------------------------------------------------------------------
# remove_task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_remove_task_unknown_key_carries_a_code():
    """An unknown key reaches the TaskError guard, not a bare KeyError.

    The registry pop had no default, so the guard below it was unreachable
    for the one case it was written for.
    """
    ts = _make_server()
    with pytest.raises(TaskError) as excinfo:
        await ts.remove_task('=control/deadbeefdeadbeefdeadbeefdeadbeef')
    assert excinfo.value.code == TaskError.NOT_REGISTERED


@pytest.mark.asyncio
async def test_remove_task_calls_stop_and_broadcasts():
    """remove_task pops the control, stops the task, and broadcasts a dashboard event."""
    ts = _make_server()
    ts.broadcast_server_event = AsyncMock()

    key = '=control/d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0'
    task = MagicMock()
    task.stop_task = AsyncMock()
    task.is_task_complete.return_value = False
    task.is_live = True
    task.left_running = False
    task.release.return_value = 0
    # The control's one hold: the engine's last
    task.holds = frozenset({key})
    # A user-owned sent pipeline's control (monitor-key cleanup builds the owner-scoped key from it)
    control = TaskControl(
        id='acme.proj-1.src-1',
        key=key,
        control_id=key,
        address='acme.proj-1.src-1',
        developer_id='acme',
        userId='u1',
        teamId='t1',
        task=task,
        project_id='proj-1',
        source='src-1',
    )
    ts._task_control[control.key] = control

    result = await TaskServer.remove_task(ts, control.key)

    assert result is control
    assert control.key not in ts._task_control
    task.stop_task.assert_awaited_once()
    ts.broadcast_server_event.assert_awaited_once()


# ---------------------------------------------------------------------------
# push_account_update
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_push_account_update_skips_other_users(monkeypatch):
    """Connections owned by a different user are not notified."""
    from ai.modules.task import task_server as ts_mod

    fresh_info = MagicMock()
    fresh_info.to_connect_result = MagicMock(return_value={'user_id': 'u1'})
    service = MagicMock()
    service.get_authentication_result = AsyncMock(return_value=fresh_info)
    fake_account = SimpleNamespace(_service=service)
    monkeypatch.setitem(sys.modules, 'ai.account.account', fake_account)
    monkeypatch.setattr(ts_mod, 'account', fake_account, raising=False)

    ts = _make_server()
    other = MagicMock()
    other._account_info = SimpleNamespace(userId='u-other', auth='ak_o')
    other.send_event = AsyncMock()
    other.get_connection_id = MagicMock(return_value=99)
    ts._connections = {99: other}

    await TaskServer.push_account_update(ts, 'u1')
    other.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_push_account_update_swallows_send_errors(monkeypatch):
    """If account refresh raises, the loop logs and moves on (no propagation)."""
    from ai.modules.task import task_server as ts_mod

    service = MagicMock()
    service.get_authentication_result = AsyncMock(side_effect=RuntimeError('refresh fail'))
    fake_account = SimpleNamespace(_service=service)
    monkeypatch.setitem(sys.modules, 'ai.account.account', fake_account)
    monkeypatch.setattr(ts_mod, 'account', fake_account, raising=False)

    ts = _make_server()
    target = MagicMock()
    target._account_info = SimpleNamespace(userId='u1', auth='ak_a')
    target.send_event = AsyncMock()
    target.get_connection_id = MagicMock(return_value=1)
    ts._connections = {1: target}

    await TaskServer.push_account_update(ts, 'u1')
    target.send_event.assert_not_awaited()
    ts.debug_message.assert_called()


@pytest.mark.asyncio
async def test_push_account_update_notifies_every_connection_of_the_user(monkeypatch):
    """Every connection of the user is rebuilt and notified with the
    userToken-stripped push body — there is no second credential type that
    would need skipping: a connection is a user's connection or not.
    """
    # push_account_update resolves `from ai.account import account` and reads
    # account._service.get_authentication_result -- patch the real facade's
    # service so the positive (send) path is actually exercised.
    from ai.account import account as real_account

    fresh = MagicMock()
    fresh.to_push_result = MagicMock(return_value={'userId': 'u1', 'userToken': ''})
    service = MagicMock()
    service.get_authentication_result = AsyncMock(return_value=fresh)
    # raising=False: the default (OSS) facade in this test env has no _service;
    # the SaaS facade that actually runs push_account_update does.
    monkeypatch.setattr(real_account, '_service', service, raising=False)

    ts = _make_server()

    def _conn(cid, auth):
        c = MagicMock()
        c._account_info = SimpleNamespace(userId='u1', auth=auth)
        c.send_event = AsyncMock()
        c.get_connection_id = MagicMock(return_value=cid)
        return c

    session = _conn(1, 'rr_session')
    pat = _conn(2, 'rr_pat')
    ts._connections = {1: session, 2: pat}

    await TaskServer.push_account_update(ts, 'u1')

    for conn in (session, pat):
        conn.send_event.assert_awaited_once()
        args, kwargs = conn.send_event.call_args
        assert args[0] == 'apaext_account'
        assert kwargs['body'] == {'userId': 'u1', 'userToken': ''}
        assert conn._account_info is fresh
    assert fresh.to_push_result.call_count == 2


# ---------------------------------------------------------------------------
# push_org_update
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_push_org_update_skips_other_orgs(monkeypatch):
    """Connections whose primary org differs are not notified."""
    from ai.modules.task import task_server as ts_mod

    service = MagicMock()
    service.get_authentication_result = AsyncMock()
    fake_account = SimpleNamespace(_service=service)
    monkeypatch.setitem(sys.modules, 'ai.account.account', fake_account)
    monkeypatch.setattr(ts_mod, 'account', fake_account, raising=False)

    ts = _make_server()
    other = MagicMock()
    other._account_info = SimpleNamespace(userId='u1', auth='rr_o', organization={'id': 'org-other'})
    other.send_event = AsyncMock()
    other.get_connection_id = MagicMock(return_value=99)
    ts._connections = {99: other}

    await TaskServer.push_org_update(ts, 'org-1')
    other.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_push_org_update_swallows_send_errors(monkeypatch):
    """If account refresh raises, the loop logs and moves on (no propagation)."""
    from ai.account import account as real_account

    service = MagicMock()
    service.get_authentication_result = AsyncMock(side_effect=RuntimeError('refresh fail'))
    monkeypatch.setattr(real_account, '_service', service, raising=False)

    ts = _make_server()
    target = MagicMock()
    target._account_info = SimpleNamespace(userId='u1', auth='rr_a', organization={'id': 'org-1'})
    target.send_event = AsyncMock()
    target.get_connection_id = MagicMock(return_value=1)
    ts._connections = {1: target}

    await TaskServer.push_org_update(ts, 'org-1')
    target.send_event.assert_not_awaited()
    ts.debug_message.assert_called()


@pytest.mark.asyncio
async def test_push_org_update_notifies_every_connection_on_the_org(monkeypatch):
    """Every connection on the org is rebuilt and notified with the
    userToken-stripped body. Organization may be a dict or an object — both
    shapes must match.
    """
    from ai.account import account as real_account

    fresh = MagicMock()
    fresh.to_push_result = MagicMock(return_value={'userId': 'u1', 'userToken': ''})
    service = MagicMock()
    service.get_authentication_result = AsyncMock(return_value=fresh)
    # raising=False: the default (OSS) facade in this test env has no _service;
    # the SaaS facade that actually runs push_org_update does.
    monkeypatch.setattr(real_account, '_service', service, raising=False)

    ts = _make_server()

    def _conn(cid, auth, org):
        c = MagicMock()
        c._account_info = SimpleNamespace(userId='u1', auth=auth, organization=org)
        c.send_event = AsyncMock()
        c.get_connection_id = MagicMock(return_value=cid)
        return c

    full_dict = _conn(2, 'rr_abc', {'id': 'org-1'})
    full_obj = _conn(3, 'rr_def', SimpleNamespace(id='org-1'))
    ts._connections = {2: full_dict, 3: full_obj}

    await TaskServer.push_org_update(ts, 'org-1')

    # Both connections (dict- and object-shaped org) are notified.
    for full in (full_dict, full_obj):
        full.send_event.assert_awaited_once()
        args, kwargs = full.send_event.call_args
        assert args[0] == 'apaext_account'
        assert kwargs['body'] == {'userId': 'u1', 'userToken': ''}
        assert full._account_info is fresh


# ---------------------------------------------------------------------------
# _monitor_ttl: the control's own clock, and the two halves of the trade
# ---------------------------------------------------------------------------


async def _one_ttl_cycle(monkeypatch, ts, *, check=60):
    """Drive exactly one iteration of ``_monitor_ttl`` and stop.

    The fake wait is installed on ``task_server`` alone, through ``tests.loop_sleep``. It used to
    be installed on the asyncio module itself, which made it the wait of every coroutine in the
    process -- wider than the loop being driven, and a hazard shown in ``test_loop_sleep.py``.

    This says nothing about why this file's ttl test has hung under load: that is unexplained, and
    an earlier version of this comment claimed an explanation that does not hold.
    """
    from ai.modules.task import task_server as ts_mod

    patch_module_sleep(monkeypatch, ts_mod, break_after(1, _LoopBreak))
    monkeypatch.setattr(ts_mod, 'CONST_TTL_CHECK', check)

    with pytest.raises(_LoopBreak):
        await TaskServer._monitor_ttl(ts)


def _bound_ttl_pushes(monkeypatch, limit=100):
    """
    Make a TTL pass that never ends fail fast instead of hanging the run.

    The pass pops while the heap's head is due: an entry pushed back at the
    pass's own time is popped again for ever, with no await in between.
    """
    pushes = itertools.count(1)

    def bounded(heap, item):
        assert next(pushes) < limit, 'the pass re-pushed an entry due at its own time'
        heapq.heappush(heap, item)

    monkeypatch.setattr(task_server_module, 'heapq', SimpleNamespace(heappush=bounded, heappop=heapq.heappop))


@pytest.mark.asyncio
async def test_monitor_ttl_ages_a_silent_task():
    """A control nothing has touched still ages, so the reaper is not disabled."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    # A fixed clock: the machine's can put the deadline on a rounding edge (the next test)
    _ttl_control(ts, 'quiet', ttl=900, idle=0, now=1000.0)

    # Not due yet: the pass pops nothing
    assert await ts._ttl_cycle(1000.0 + 899) == 0
    ts.stop_task.assert_not_awaited()

    # Its own clock runs on: at its ttl it is released
    assert await ts._ttl_cycle(1000.0 + 900) == 1
    ts.stop_task.assert_awaited_once_with('quiet', reason='ttl')


@pytest.mark.asyncio
async def test_monitor_ttl_releases_a_control_whose_deadline_rounds_to_the_pass(monkeypatch):
    """At its ttl a control is released even when its idle time rounds to just under it; never re-pushed for ever."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    # Its + 900 rounds down to the float below: the pass reads 899.9999999997672 s idle
    control = _ttl_control(ts, 'edge', ttl=900, idle=0, now=2096361.4739867852)
    now = control.last_activity + 900
    assert control.idle_seconds(now) < 900
    _bound_ttl_pushes(monkeypatch)

    assert await ts._ttl_cycle(now) == 1
    ts.stop_task.assert_awaited_once_with('edge', reason='ttl')


@pytest.mark.asyncio
async def test_monitor_ttl_holds_a_control_with_a_request_in_flight():
    """A call longer than the ttl is never expired mid-flight; the clock restarts when it ends."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    control = _ttl_control(ts, 'slow', ttl=900, idle=0)

    # The request starts; its ttl comes and goes while it runs: re-armed, not released
    control.begin_request()
    started = control.last_activity
    assert await ts._ttl_cycle(started + 900) == 1
    ts.stop_task.assert_not_awaited()
    assert control.inflight == 1

    # It ends: the entry was re-armed one ttl after that pass; nothing is due before then, and at
    # that pass the control's own idle time (since the request ended) decides, as always
    control.end_request()
    assert control.inflight == 0
    assert await ts._ttl_cycle(started + 1799) == 0
    ts.stop_task.assert_not_awaited()
    assert await ts._ttl_cycle(started + 1800) == 1
    ts.stop_task.assert_awaited_once_with('slow', reason='ttl')


@pytest.mark.asyncio
async def test_monitor_ttl_pass_ends_with_a_request_in_flight_under_a_tiny_ttl(monkeypatch):
    """A ttl below the clock's float spacing cannot keep a pass popping the in-flight control for ever."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    # At this clock reading + 1e-20 is the reading itself
    control = _ttl_control(ts, 'tiny', ttl=1e-20, idle=0, now=2096361.4739867852)
    control.begin_request()
    now = 2096362.4739867852
    assert now + control.ttl == now
    _bound_ttl_pushes(monkeypatch)

    # The pass pops it once, holds it for the request, and returns to the loop
    assert await ts._ttl_cycle(now) == 1
    ts.stop_task.assert_not_awaited()
    assert control.inflight == 1


@pytest.mark.asyncio
async def test_monitor_ttl_holds_a_control_while_its_engine_starts():
    """An engine not yet confirmed running, or a dormant control's request in the start gate, holds the idle clock."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    control = _ttl_control(ts, 'starting', ttl=900, idle=0, now=1000.0)

    # Its engine is starting: its ttl comes and goes, and it is re-armed, not released
    control.task.state = EngineState.STARTING
    assert await ts._ttl_cycle(1000.0 + 900) == 1
    ts.stop_task.assert_not_awaited()

    # Dormant (its engine stopped on its inactivity timer) while a request starts it again in the start gate
    control.task.state = EngineState.STOPPED
    control.task.dormant_reason = 'ttl'
    control.task.is_task_complete.return_value = True
    control.engine_starting = 1
    assert control.dormant
    assert await ts._ttl_cycle(1000.0 + 1800) == 1
    ts.stop_task.assert_not_awaited()

    # Nothing starts it any more: it ages on its own clock and is released
    control.engine_starting = 0
    assert await ts._ttl_cycle(1000.0 + 2700) == 1
    ts.stop_task.assert_awaited_once_with('starting', reason='ttl')


@pytest.mark.asyncio
async def test_monitor_ttl_reaps_a_task_that_stayed_silent(monkeypatch):
    """The other half of the trade: an abandoned control is still collected."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    _ttl_control(ts, 'abandoned', ttl=900, idle=900)

    await _one_ttl_cycle(monkeypatch, ts)

    ts.stop_task.assert_awaited_once_with('abandoned', reason='ttl')


@pytest.mark.asyncio
async def test_monitor_ttl_reaps_a_silent_task_while_the_clock_is_below_its_ttl():
    """The helper's control idle for its ttl is released with the clock below the ttl: no test here depends on uptime (#4235)."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    _ttl_control(ts, 'early', ttl=900, idle=900, now=100.0)

    assert await ts._ttl_cycle(100.0) == 1
    ts.stop_task.assert_awaited_once_with('early', reason='ttl')


@pytest.mark.asyncio
async def test_monitor_ttl_spares_a_task_whose_clock_was_reset(monkeypatch):
    """Activity after scheduling re-schedules: a busy control survives its stale deadline."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    control = _ttl_control(ts, 'busy', ttl=900, idle=900)
    control.touch()  # a request through the control

    await _one_ttl_cycle(monkeypatch, ts)

    ts.stop_task.assert_not_awaited()
    ((deadline, gen, key),) = ts._control_expiry
    assert key == control.key and gen == control.expiry_gen
    assert deadline == pytest.approx(control.last_activity + 900, abs=1.0)


@pytest.mark.asyncio
async def test_monitor_ttl_counts_pipeline_events_off_the_deploy_rail_only(monkeypatch):
    """A run's own pipeline events are its activity; a scheduled fire's or a run-now's ttl is a run window."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    busy = time.monotonic()
    _ttl_control(ts, 'sent', ttl=900, idle=900, pipeline_event=busy)
    _ttl_control(ts, 'named', ttl=900, idle=900, trigger='submit', pipeline_event=busy)
    _ttl_control(ts, 'fired', ttl=900, idle=900, trigger='schedule', pipeline_event=busy)
    _ttl_control(ts, 'run-now', ttl=900, idle=900, trigger='manual', pipeline_event=busy)

    await _one_ttl_cycle(monkeypatch, ts)

    assert sorted(call.args[0] for call in ts.stop_task.await_args_list) == ['fired', 'run-now']


@pytest.mark.asyncio
async def test_monitor_ttl_drops_the_stale_entry_of_a_replaced_control(monkeypatch):
    """A control replaced under its key is not released at its predecessor's deadline."""
    ts = _make_server()
    ts.stop_task = AsyncMock()
    _ttl_control(ts, '=control/a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0', ttl=60, idle=60)
    _ttl_control(ts, '=control/a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0', ttl=600, idle=0)

    await _one_ttl_cycle(monkeypatch, ts)

    ts.stop_task.assert_not_awaited()
    assert len(ts._control_expiry) == 1


@pytest.mark.asyncio
async def test_a_ttl_stop_that_does_not_end_holds_no_other_check():
    """A stop whose runtime does not take its signals runs on by itself; the pass still releases the next control."""
    ts = _make_server()
    stopped = []

    async def stop_task(key, reason='user'):
        stopped.append((key, reason))
        if key == 'stuck':
            await asyncio.Event().wait()

    ts.stop_task = stop_task
    # The stuck control's deadline is the earlier one: the pass pops it first
    _ttl_control(ts, 'stuck', ttl=100, idle=300)
    _ttl_control(ts, 'idle', ttl=100, idle=150)

    assert await asyncio.wait_for(ts._ttl_cycle(), timeout=5) == 2
    assert stopped == [('stuck', 'ttl'), ('idle', 'ttl')]
    (stuck,) = ts._ttl_stops
    assert not stuck.done()

    # The server's shutdown ends it with its other background tasks
    await ts.shutdown()
    assert stuck.cancelled()


# ---------------------------------------------------------------------------
# _monitor_ttl: when the pass runs (the earliest deadline, not a fixed tick)
# ---------------------------------------------------------------------------


class _TtlClock:
    """
    A fake monotonic clock for ``task_server`` and the module sleep that advances it.

    Installed on ``task_server`` alone (its ``time`` and its ``asyncio.sleep``), so the event
    loop and every other module keep the real ones. Each sleep records the delay it was asked
    for and moves the clock on by it; a sleep of ``hold_at`` seconds or more never returns by
    itself, standing for the long sleep that only a wake-up can cut short.
    """

    def __init__(self, now: float, *, hold_at: float | None = None) -> None:
        self.now = now
        self.hold_at = hold_at
        self.delays = []

    def monotonic(self) -> float:
        """The fake monotonic time."""
        return self.now

    def __getattr__(self, name):
        """Everything that is not ``monotonic``, from the real time module."""
        return getattr(time, name)

    async def sleep(self, delay=None) -> None:
        """Record the delay; hold a long one open, else move the clock on by it."""
        self.delays.append(delay)
        # The long sleep: only a wake-up (which cancels it) ends it
        if self.hold_at is not None and delay >= self.hold_at:
            await asyncio.Event().wait()
        # Time passes by exactly the sleep, then the loop gets its turn
        self.now += delay
        await asyncio.sleep(0)


def _install_ttl_clock(monkeypatch, clock, *, check=60):
    """Make ``clock`` the time and the sleep of ``task_server`` alone, with a ``check``-second cap."""
    from ai.modules.task import task_server as ts_mod

    patch_module_sleep(monkeypatch, ts_mod, clock.sleep)
    monkeypatch.setattr(ts_mod, 'time', clock)
    monkeypatch.setattr(ts_mod, 'CONST_TTL_CHECK', check)


async def _until(predicate, timeout=2.0):
    """Wait (real time, bounded) until ``predicate()`` holds; return whether it did."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.001)
    return True


async def _stop_monitor(monitor):
    """Cancel the monitor as the server's shutdown does; it must end at once."""
    monitor.cancel()
    done, _ = await asyncio.wait({monitor}, timeout=1)
    assert monitor in done and monitor.cancelled(), 'the TTL monitor did not stop when cancelled'


def _stops_at(ts, clock):
    """Give ``ts`` a ``stop_task`` that records the fake time of each stop; return that record."""
    stopped = []

    async def stop_task(key, reason='user'):
        stopped.append((key, reason, clock.now))

    ts.stop_task = stop_task
    return stopped


@pytest.mark.asyncio
async def test_monitor_ttl_wakes_for_a_short_ttl_scheduled_during_a_long_sleep(monkeypatch):
    """A run with a 2 s ttl started while the monitor sleeps its full cap is released at 2 s, not at the next tick."""
    clock = _TtlClock(1000.0, hold_at=60)
    _install_ttl_clock(monkeypatch, clock)
    ts = _make_server()
    stopped = _stops_at(ts, clock)

    # Nothing scheduled: the monitor goes into its full-cap sleep
    monitor = asyncio.create_task(TaskServer._monitor_ttl(ts))
    try:
        assert await _until(lambda: clock.delays == [60])

        # A 2 s run starts during that sleep: its release comes 2 s later, not at the cap
        _ttl_control(ts, 'short', ttl=2, idle=0, now=clock.now)
        assert await _until(lambda: stopped), f'not released before the next tick; sleeps: {clock.delays}'
        assert stopped == [('short', 'ttl', pytest.approx(1002.0))]
        assert clock.delays[1] == pytest.approx(2.0)
    finally:
        await _stop_monitor(monitor)


@pytest.mark.asyncio
async def test_monitor_ttl_follows_a_deadline_that_activity_moved_later(monkeypatch):
    """Activity moves the deadline later without a wake-up: no release at the stale deadline, one at the real one."""
    clock = _TtlClock(1000.0)
    _install_ttl_clock(monkeypatch, clock)
    ts = _make_server()
    stopped = _stops_at(ts, clock)

    # Scheduled at 1000 with a 10 s ttl; a request at 1005 moves only its clock (the heap keeps 1010)
    control = _ttl_control(ts, 'busy', ttl=10, idle=0, now=clock.now)
    clock.now = 1005.0
    control.last_activity = clock.now

    monitor = asyncio.create_task(TaskServer._monitor_ttl(ts))
    try:
        assert await _until(lambda: stopped)
        # The pass at the stale 1010 re-arms it; the release is at 1015, never before
        assert stopped == [('busy', 'ttl', pytest.approx(1015.0))]
        assert clock.delays[:2] == [pytest.approx(5.0), pytest.approx(5.0)]
    finally:
        await _stop_monitor(monitor)


@pytest.mark.asyncio
async def test_monitor_ttl_with_no_deadlines_wakes_at_the_cap(monkeypatch):
    """With nothing scheduled the loop still runs a pass every ``CONST_TTL_CHECK`` seconds."""
    clock = _TtlClock(1000.0)
    _install_ttl_clock(monkeypatch, clock, check=60)
    ts = _make_server()
    ts._ttl_cycle = AsyncMock(return_value=0)

    monitor = asyncio.create_task(TaskServer._monitor_ttl(ts))
    try:
        assert await _until(lambda: len(clock.delays) >= 3)
        assert clock.delays[:3] == [60, 60, 60]
        assert ts._ttl_cycle.await_count >= 2
    finally:
        await _stop_monitor(monitor)


@pytest.mark.asyncio
async def test_monitor_ttl_does_not_spin_on_a_fractional_ttl(monkeypatch):
    """A ttl far below the minimum sleep, re-armed every pass, never makes the loop sleep less than the minimum."""
    from ai.modules.task import task_server as ts_mod

    clock = _TtlClock(1000.0)
    _install_ttl_clock(monkeypatch, clock)
    ts = _make_server()
    stopped = _stops_at(ts, clock)

    # A request in flight re-arms the control one ttl (1 ms) after every pass
    control = _ttl_control(ts, 'tiny', ttl=0.001, idle=0, now=clock.now)
    control.begin_request()

    monitor = asyncio.create_task(TaskServer._monitor_ttl(ts))
    try:
        assert await _until(lambda: len(clock.delays) >= 5)
        assert stopped == []
        assert min(clock.delays) >= ts_mod.CONST_TTL_MIN_SLEEP > 0
    finally:
        await _stop_monitor(monitor)


@pytest.mark.asyncio
async def test_monitor_ttl_survives_a_failing_pass(monkeypatch):
    """A pass that raises is logged and the loop runs the next one."""
    clock = _TtlClock(1000.0)
    _install_ttl_clock(monkeypatch, clock)
    ts = _make_server()
    ts._ttl_cycle = AsyncMock(side_effect=[RuntimeError('pass failed'), 0, 0, 0, 0, 0])

    monitor = asyncio.create_task(TaskServer._monitor_ttl(ts))
    try:
        assert await _until(lambda: ts._ttl_cycle.await_count >= 2)
        assert any('pass failed' in str(call.args[0]) for call in ts.debug_message.call_args_list)
    finally:
        await _stop_monitor(monitor)


# ---------------------------------------------------------------------------
# start_task refusals say what happened and what to do (#2476, #2465)
# ---------------------------------------------------------------------------


def _launch_pipeline():
    """A runnable two-component pipeline whose source is ``src``."""
    return {
        'schema': 2,
        'project_id': 'project-1',
        'source': 'src',
        'components': [
            {'id': 'src', 'provider': 'rocketride.webhook', 'config': {}},
            # A node that declares no credential: one that does (an LLM's) needs the egress proxy to start
            {'id': 'out', 'provider': 'rocketride.response_answers', 'config': {}},
        ],
    }


# The identity of a dev launch: the authenticated user launching as itself,
# its team, and the org's developer id (the address namespace). Every
# refusal below is reached with a valid identity, so it is the pipeline that
# is refused, never the caller.
LAUNCH_IDENTITY = {'client_id': 'user-1', 'user_id': 'user-1', 'team_id': 'team-1', 'developer_id': 'acme'}

# The address, the index key and the control id of a dev launch of ``_launch_pipeline()``.
LAUNCH_ADDRESS = 'acme.project-1.src'
LAUNCH_INDEX = f'me.user-1.user-1.{LAUNCH_ADDRESS}'
LAUNCH_ID = '=control/ab1e5ab1e5ab1e5ab1e5ab1e5ab1e5ab'


def _seed_running_task(ts):
    """Register a live (not complete) run of ``_launch_pipeline()`` with the identity a dev launch of it builds."""
    from ai.modules.task.engine_key import engine_content
    from ai.modules.task.task_control import config_hash
    from ai.modules.task.task_engine import component_facts

    content = engine_content(_launch_pipeline(), 'src', component_facts)
    task = MagicMock()
    task.is_task_complete.return_value = False
    task.dormant_reason = None
    # The engine of the run's own shape: reuse compares the key
    task.engine_key = content.key(owner_id='user-1')
    control = SimpleNamespace(
        id=LAUNCH_ADDRESS,
        key=LAUNCH_ID,
        control_id=LAUNCH_ID,
        index_key=LAUNCH_INDEX,
        config_hash=config_hash(content),
        address=LAUNCH_ADDRESS,
        deployment=None,
        registered_at=0.0,
        developer_id='acme',
        project_id='project-1',
        source='src',
        provider='rocketride.webhook',
        owner_id='user-1',
        owner='=user/user-1',
        roots=(),
        pipeline=_launch_pipeline(),
        # The launch identity names no org, so no org pays for it
        orgId=None,
        billing=SimpleNamespace(org_id='', team_id='', user_id='user-1'),
        task=task,
        dormant=False,
        # The spec runs on its own engine (no restart moved it), with no
        # environment values and nothing left finishing elsewhere
        spec_engine_key=task.engine_key,
        env={},
        draining=[],
        last_activity=0.0,
        # A launch answered with this control records activity on it
        touch=MagicMock(),
        # Started for no app (a control names the app its spec run is for)
        app_id='',
        # The execute-attachment bookkeeping of a sent pipeline's control (rrext_release_task)
        release_on_empty=False,
        persistent=False,
        attached_conns={},
        # A sent pipeline, not an app's own pipe loaded by reference
        by_reference=None,
        # Sent from no app (a run of an app's client records its origin)
        sent_from=None,
        # Its parameters map (the pipeline declares none) and its engine's sharing
        parameters={},
        isolated=False,
        # No stop has begun ending it, and no node of it is credentialed
        stopping=0,
        caller_id='user-1',
        credentials={},
        connections=lambda: {},
        # What a launch over it checks its spec on: a control with its identity, the dev launch's
        identity_copy=lambda: TaskControl(
            id=LAUNCH_ADDRESS,
            control_id=LAUNCH_ID,
            key=LAUNCH_ID,
            client_id='user-1',
            developer_id='acme',
            address=LAUNCH_ADDRESS,
            userId='user-1',
            teamId='team-1',
            caller_id='user-1',
            owner_kind='user',
            rung='me',
            project_id='project-1',
            source='src',
        ),
    )
    ts._task_control[LAUNCH_ID] = control
    return control


@pytest.mark.asyncio
async def test_start_task_a_second_launch_of_the_same_spec_answers_with_the_running_control():
    """The same owner, project_id and configuration is the same identity (plan section 1): the running
    control answers, with its id in the token slot, and nothing else is registered or started.
    """
    ts = _make_server()
    running = _seed_running_task(ts)

    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _launch_pipeline()}}, conn=MagicMock(), **LAUNCH_IDENTITY
    )

    assert (result['token'], result['address'], result['reused'], result['converged']) == (
        LAUNCH_ID,
        LAUNCH_ADDRESS,
        True,
        'none',
    )
    assert ts._task_control == {LAUNCH_ID: running} and ts._engines == {}
    # The attach is activity on the running control: its idle ttl runs from this launch
    running.touch.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize('command', [None, 'launch', 'attach'], ids=['no command', 'the retired launch', 'attach'])
async def test_start_task_refuses_a_start_that_is_not_execute(command):
    """Every start is execute (R7): a request naming no command, the retired launch, or attach starts nothing."""
    ts = _make_server()
    request = {'arguments': {'pipeline': _launch_pipeline()}}
    if command is not None:
        request['command'] = command

    with pytest.raises(ValueError, match='Invalid launch type'):
        await ts.start_task(request, conn=MagicMock(), **LAUNCH_IDENTITY)
    assert ts._task_control == {} and ts._engines == {}


@pytest.mark.asyncio
async def test_start_task_token_override_lands_on_the_address_it_names():
    """A caller token overrides the spec's project_id (plan B1): it names the
    address the run takes, so a token equal to a running run's pipeline id is
    that run's identity and answers with that run, whatever the spec's own
    project_id says.
    """
    ts = _make_server()
    running = _seed_running_task(ts)
    pipeline = {**_launch_pipeline(), 'project_id': 'other'}

    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'token': 'project-1', 'pipeline': pipeline}},
        conn=MagicMock(),
        **LAUNCH_IDENTITY,
    )

    assert result['token'] == LAUNCH_ID and result['reused'] is True
    assert ts._task_control == {LAUNCH_ID: running}


@pytest.mark.asyncio
async def test_start_task_refuses_a_token_that_is_not_an_address_segment():
    """A token with a dot or a slash is the project_id grammar error, naming
    token, raised before anything is looked up: the running task is untouched.
    """
    ts = _make_server()
    running = _seed_running_task(ts)

    for bad in ('acme.project-1', 'project/1'):
        with pytest.raises(TaskError) as excinfo:
            await ts.start_task(
                {'command': 'execute', 'arguments': {'token': bad, 'pipeline': _launch_pipeline()}},
                conn=MagicMock(),
                **LAUNCH_IDENTITY,
            )

        assert excinfo.value.code == TaskError.INVALID_ARGUMENT
        assert excinfo.value.field == 'token'
        assert str(excinfo.value) == (
            f'token {bad!r} is not a valid address segment: use only letters, digits, "_" and "-"'
        )
    assert ts._task_control == {LAUNCH_ID: running}


@pytest.mark.asyncio
@pytest.mark.parametrize('cred', ['tk_5f299eb90d854905', 'pk_5f299eb90d854905', 'rr_5f299eb90d854905'])
async def test_start_task_refuses_credential_shaped_token_override(cred):
    """Credential-prefixed strings (tk_/pk_/rr_) are refused as token overrides without echoing them."""
    ts = _make_server()
    running = _seed_running_task(ts)

    with pytest.raises(TaskError) as excinfo:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'token': cred, 'pipeline': _launch_pipeline()}},
            conn=MagicMock(),
            **LAUNCH_IDENTITY,
        )

    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert excinfo.value.field == 'token'
    assert cred not in str(excinfo.value)
    assert ts._task_control == {LAUNCH_ID: running}


@pytest.mark.parametrize(
    'arguments',
    [
        None,
        {},
        {'source': 'src'},
        {'pipeline': {}},
        {'pipeline': 'x.pipe'},
        {'pipeline': 'x.pipe', 'source': 'src'},
        {'pipeline': ['a']},
    ],
    ids=[
        'null-arguments',
        'nothing',
        'source-only',
        'empty-pipeline',
        'path-as-pipeline',
        'path-as-pipeline-with-source',
        'list-as-pipeline',
    ],
)
@pytest.mark.asyncio
async def test_start_task_without_a_pipeline_says_how_to_pass_one(arguments):
    """A request with no usable pipeline is refused before anything reads the pipeline.

    The guard used to sit after the first reads, so a missing pipeline died
    there instead, with an AttributeError (no source) or a TypeError (source
    given), and an empty one was reported as having no source component. A
    pipeline that is not an object (a .pipe path or a list sent as
    ``pipeline``) failed the same two ways, and ``"arguments": null`` failed
    with an AttributeError before any of them.
    """
    ts = _make_server()

    with pytest.raises(RuntimeError) as excinfo:
        await ts.start_task({'command': 'execute', 'arguments': arguments}, conn=MagicMock(), **LAUNCH_IDENTITY)

    assert str(excinfo.value) == (
        'Pipeline configuration is missing or invalid. Pass the pipeline object itself; '
        'to run a .pipe file, pass its path as filepath.'
    )
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_start_task_without_a_source_component_says_how_to_add_one():
    """No source argument, no top-level source and no "mode": "Source" component
    (the empty-config source node of pitfall 7): the refusal says how to fix the pipe.
    """
    ts = _make_server()
    pipeline = {
        'schema': 2,
        'project_id': 'project-1',
        'components': [{'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {}}],
    }

    with pytest.raises(ValueError) as excinfo:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': pipeline}}, conn=MagicMock(), **LAUNCH_IDENTITY
        )

    message = str(excinfo.value)
    assert message == 'Pipeline has no source. Select a source component or add a node configured as a source.'
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_start_task_refuses_a_spec_without_a_project_id_naming_the_field():
    """project_id is required (plan 2.2, section 1): nothing is minted in its place and nothing is registered."""
    ts = _make_server()
    pipeline = _launch_pipeline()
    del pipeline['project_id']

    with pytest.raises(TaskError) as excinfo:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': pipeline}}, conn=MagicMock(), **LAUNCH_IDENTITY
        )

    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert excinfo.value.field == 'project_id'
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_start_task_refuses_a_dev_spec_without_its_format_marker():
    """A dev run of a pipeline with no root ``schema: 2`` is refused on ``pipeline``, and nothing is registered."""
    ts = _make_server()
    pipeline = _launch_pipeline()
    del pipeline['schema']

    with pytest.raises(TaskError) as excinfo:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': pipeline}}, conn=MagicMock(), **LAUNCH_IDENTITY
        )

    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert excinfo.value.field == 'pipeline'
    assert str(excinfo.value) == FORMAT_MARKER_MISSING
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_start_task_refuses_a_deployment_run_without_its_format_marker_saying_to_publish_again():
    """A deployment run starts a registry version: its refusal says to add the marker and publish again."""
    ts = _make_server()
    pipeline = _launch_pipeline()
    del pipeline['schema']

    with pytest.raises(TaskError) as excinfo:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': pipeline}},
            conn=MagicMock(),
            owner_kind='team',
            deployment=DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.project-1'),
            **LAUNCH_IDENTITY,
        )

    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert excinfo.value.field == 'pipeline'
    assert str(excinfo.value) == FORMAT_MARKER_MISSING_VERSION
    assert ts._task_control == {}


@pytest.mark.asyncio
async def test_build_spec_refuses_retired_engine_env_before_missing_credentials(monkeypatch):
    """Retired engine env refusals (REDUCTO_BASE_URL, etc.) fire before TASK_AUTH_REQUIRED."""
    monkeypatch.setenv('REDUCTO_BASE_URL', 'https://reducto.internal')
    ts = _make_server()
    pipeline = {
        'schema': 2,
        'project_id': 'p-reducto',
        'source': 'drop_1',
        'components': [
            {
                'id': 'drop_1',
                'provider': 'rocketride.dropper',
                'config': {'mode': 'Source', 'type': 'rocketride.dropper'},
            },
            {
                'id': 'reducto_1',
                'provider': 'rocketride.reducto',
                'config': {},
                'input': [{'lane': 'tags', 'from': 'drop_1'}],
            },
        ],
    }
    with pytest.raises(ValueError, match='REDUCTO_BASE_URL'):
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': pipeline}}, conn=MagicMock(), **LAUNCH_IDENTITY
        )
    assert ts._task_control == {}
