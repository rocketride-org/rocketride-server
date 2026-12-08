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
The doors' on-demand probe: can this person's door reach its database, and has it what the door needs (R7).

:func:`probe` answers one question for a signed-in person, on demand only
(never from a validation, which stays light): would a node of theirs, run on
their own ``@spec`` rung, reach the database, vector or graph door of a
scope, and does that database have what the door needs? It is awaited on
the server's main loop (``rrext_doors_probe``,
:mod:`ai.modules.task.commands.cmd_doors`).

**The decision is the listener's own.** A probe is decided as a CALLER request
on the person's ``@spec`` rung, step for step as ``gw.open`` decides
(:meth:`~.service.DoorsService._decide`), and nothing reaches a database
before all of it:

1. the scope: ``door_scope.resolve_door_scope_live`` with the person as the caller
   and :class:`_SpecControl`, a stand-in control on the ``@spec`` rung owned
   by that person (with a caller, the resolver reads no field of the control;
   the stand-in carries the fields its callerless path and ``door_target``
   read, so it says the same thing they would);
2. the person's credential limits (C21): the account's
   ``credential_limits(info, deploy=False)``;
3. the account's ``authorize_door_target`` on ``door_target(...)``; a denial
   is audited, as the listener audits one (C23);
4. the physical target, from the running listener's target resolver, asked
   to create nothing (``create=False``).

It is the connection's signed-in person on their own ``@spec`` rung, with no
run, so it asks for no ``task.control`` and no binding: there is no control
to hold one of, and what it may reach is what a Play of theirs would.

**It creates nothing**. A door's first open creates its
database; a probe never does. On OSS a scope whose SQLite file is not there
yet is one passing row, :data:`NOT_CREATED`: the decision passed, a SQLite
file needs no extension (C25), and the first run that uses the door creates
it, so the door is usable and a failing row would tell a new person
otherwise (the graph door, which refuses SQLite whatever the file, answers
its refusal as always). With a broker, ``resolve_db_dsn`` (``/provision``)
creates the database when it is not there, so the probe calls it only when
that is safe. A target whose DSN the listener cached
(:data:`~.targets.DSN_TTL`) is reached as always. Otherwise the account's
``db_exists``, which only looks, is asked first: True, and the DSN is
resolved (an active database's ``/provision`` creates nothing) and reached;
False is one passing row, :data:`NOT_PROVISIONED` (not created yet, or
retired), with nothing created or reached; None or a raise is one passing
row, :data:`NOT_CHECKED`, which says it was not reached and why (whether that
database exists could not be told without creating it). The
checks' backends are built on the target marked as a probe's
(``Target.probe``): a SQLite file is opened only if it is there (``mode=rw``)
and its journal mode is left as it is, so a file removed after the resolver
saw it is :data:`NOT_CREATED` too, never created again.

**Its bound per person**. The decision reads the person's
credential limits, asks the account (an audit write per denial) and resolves
a target, so one person runs at most :data:`MAX_USER_PROBES` probes at once
and :data:`MAX_USER_PROBES_PER_MINUTE` a minute; one past either is one
failing row, :data:`TOO_MANY_PROBES`, at once: it never waits.

Then a backend of the door is built for the probe alone, on the doors'
worker pool (a short-lived thread of its own once that pool has stopped),
its checks run on it, and it is ALWAYS closed. A connect or login failure
drops the target's cached DSN, as the listener drops it.

**Its turn on the workers.** The checks take their turn in the listener's
operation line, on the listener's own loop, as an engine's operation does
(``DoorsService._work``): all probes together count as one share of the
pool, :data:`~.service.PROBE_LANE`, at most
:data:`~.service.MAX_PROBE_OPERATIONS` running at once, so a burst of probes
never takes the workers from the engines, and every probe running is counted
in the pool's running operations. One that waits :data:`PROBE_WAIT_SECONDS`
without its turn never runs, and is one failing row naming the wait.

**The answer** is the credential Test's shape, which the shell's
``ConnectionTestView`` shows unchanged::

    {ok, available, message, results: [{scope, ok, message}]}

One row per check, in order, the first that fails ending the probe: the
reach; then for the vector door the pgvector extension, or for the graph
door the Apache AGE extension; then, for the graph door and only when a
graph is named, that graph's existence. ``ok`` is the AND of the rows,
``message`` a one-line summary, and each row's ``scope`` the resolved word
(``@org``). A refused scope, an authorization denial or a target that cannot
be had is one failing row in the refusal's own words. ``available`` is false
only when this server runs no doors listener; then no row is answered.

It never raises, and no answer or log line carries a DSN, a host, an
address, a port, a role, a database name or a driver's text: a connect
failure is answered in the backends' fixed sentences.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable, Deque, Dict, List, Optional, Tuple

from .backend import (
    DOORS,
    KIND_BUSY,
    Backend,
    DoorConnectFailure,
    DoorQueryFailure,
    DoorRefusal,
    DoorTargetMissing,
    Target,
    forget_frames,
)
from .authorize import AUDIT_UNWRITTEN, audit_door
from .charge import release_reply
from .service import MAX_PROBE_OPERATIONS
from .targets import WHY_NO_FILE, WHY_NOT_PROVISIONED, TargetNotCreated

if TYPE_CHECKING:
    from ai.account.models import AccountInfo

    from .service import DoorsService

# ==== Constants ==================================================================

#: The row of a database that could not be reached: the reason is a backend's fixed connect sentence.
UNREACHABLE = 'the database could not be reached: {reason}'

#: The row of a Postgres vector target without pgvector.
NO_PGVECTOR = 'the pgvector extension is not installed'

#: The row of a graph target without Apache AGE.
NO_AGE = 'The tenant database does not have the Apache AGE extension installed'

#: The row of a named graph the target does not hold (the name repr-quoted).
NO_GRAPH = 'AGE graph {graph!r} does not exist yet in the tenant database'

#: The answer when this server runs no doors listener.
NO_SERVICE = 'This server runs no doors service, so a door cannot be probed here'

#: The row of a failure that is the server's own, never its text.
SERVER_FAILURE = 'the {door} door failed on the server; the server log names the cause'

#: The reason of a probe whose checks did not end within :data:`PROBE_SECONDS`.
NO_ANSWER = 'it did not answer within {seconds:g} seconds'

#: The longest a probe waits for its checks; one still running then closes its backend as it ends.
PROBE_SECONDS = 60.0

#: The longest a probe waits for its turn on the doors' workers, within PROBE_SECONDS; then it never runs.
PROBE_WAIT_SECONDS = 30.0

#: The row of a probe that waited PROBE_WAIT_SECONDS for its turn on the doors' workers and never ran.
NO_TURN = (
    "the probe waited {seconds:g} seconds for one of the doors' workers (probes run at most {limit} at once, "
    'MAX_PROBE_OPERATIONS) and did not run: nothing reached the database; probe again'
)

#: The statement timeout of the probe's reads, in seconds.
READ_SECONDS = 10.0

#: The collection the vector door's reach asks about: an ``info`` reads whether it exists, and creates nothing.
PROBE_COLLECTION = 'rr_doors_probe'

#: What the stand-in control is named by in the target the account decides on (``control_id``) and its audit.
PROBE_CONTROL = 'doors-probe'

#: The statement that tells whether pgvector is installed, run through the database door.
PGVECTOR_SQL = "SELECT 1 FROM pg_catalog.pg_extension WHERE extname OPERATOR(pg_catalog.=) 'vector'"

#: Probes one person may have in flight at once: each runs the decision (credential limits, the
#: account's hook, an audit write per denial, the target) before it reaches the line, so a person's burst is
#: bounded here, before any of that. Half the server's MAX_PROBE_OPERATIONS, at least one, so one person never
#: holds every probe turn while everyone else's probes wait behind theirs.
MAX_USER_PROBES = max(1, MAX_PROBE_OPERATIONS // 2)

#: Probes one person may start in any PROBE_WINDOW seconds: a person clicking Test again and
#: again is served; a script probing in a loop is not.
MAX_USER_PROBES_PER_MINUTE = 10

#: The window MAX_USER_PROBES_PER_MINUTE counts over, in seconds.
PROBE_WINDOW = 60.0

#: Persons the gate keeps a record of before it drops those with nothing in flight and nothing in the window.
_GATE_USERS = 4096

#: The row of a probe past its person's bound (MAX_USER_PROBES, MAX_USER_PROBES_PER_MINUTE): answered at once.
TOO_MANY_PROBES = (
    'too many connection tests at once; try again in a moment (one person runs at most {running} at once and '
    '{per_minute} a minute: MAX_USER_PROBES, MAX_USER_PROBES_PER_MINUTE)'
)

#: The passing row of an OSS scope whose SQLite file is not there yet: the probe creates nothing.
NOT_CREATED = 'not created yet: the first run that uses this door creates it'

#: The passing row of a broker target the account says is not active: never created, or retired or being dropped.
NOT_PROVISIONED = (
    'not created yet, or retired: this database is not active, so the test created nothing and reached nothing; '
    'if it is new, the first run that uses this door creates it, and if it was retired (its team was deleted, or '
    'its user left the organization) it cannot be used'
)

#: The passing row of a broker target whose DSN is not cached and whose existence the account could not tell.
NOT_CHECKED = (
    'not reached: whether this database exists could not be told without creating it, and no door has opened it '
    'on this server in the last few minutes; the first run that uses this door opens it (creating it if it is '
    'new), and a test after that run checks it'
)

#: The name of the thread a probe runs on once the doors' worker pool has stopped.
_PROBE_THREAD = 'rr-doors-probe'

_log = logging.getLogger(__name__)


# ==== The stand-in control =======================================================


@dataclass(frozen=True)
class _SpecControl:
    """
    The control a probe is decided under: the person's own ``@spec`` rung, as a Play of theirs would run.

    No control is registered and none is launched. It carries exactly the
    fields the decision reads of a control:

    - ``door_scope.resolve_door_scope_live``: none, for a request with a caller
      (every probe has one). Its callerless path reads ``owner_type``,
      ``owner_id``, ``orgId`` and ``env_team``, and the stand-in holds them
      as a Play of the person's holds them (the person, their org, their home
      team), so the two paths could never disagree;
    - ``service.door_target``: ``owner_type`` and ``owner_id`` (how the scope
      was reached, who acts with no caller, and the target's ``owner_kind``
      and ``owner_id``: the person), ``control_id`` or ``key``
      (the target's ``control_id``: :data:`PROBE_CONTROL`) and ``rung``
      (``@spec``).

    Attributes:
        owner_id: The person (``TaskControl.owner_id`` of a user-owned control).
        orgId: Their org.
        env_team: Their home team: a Play's team layer.
        owner_type: ``user``: the ``@spec`` rung is the person's own.
        rung: ``spec``.
        control_id: None registered: empty.
        key: :data:`PROBE_CONTROL`, which the target names the probe by.
    """

    owner_id: str
    orgId: str
    env_team: str
    owner_type: str = 'user'
    rung: str = 'spec'
    control_id: str = ''
    key: str = PROBE_CONTROL


def _spec_control(info: 'AccountInfo') -> _SpecControl:
    """
    The stand-in control of a person's probe.

    Args:
        info: The person.

    Returns:
        Their ``@spec`` rung's stand-in.
    """
    from ai.account.models import home_team

    organization = getattr(info, 'organization', None) or {}
    org_id = str(organization.get('id') or '') if isinstance(organization, dict) else ''
    return _SpecControl(
        owner_id=str(getattr(info, 'userId', '') or ''),
        orgId=org_id,
        env_team=str(home_team(info) or ''),
    )


# ==== The bound per person =======================================================


class _ProbeGate:
    """
    Probes per person: at most MAX_USER_PROBES in flight and MAX_USER_PROBES_PER_MINUTE started per window.

    One past either is refused at once, never queued. A refused probe is
    not counted. Thread-safe: the probe is awaited on the server's loop,
    and nothing here waits.
    """

    def __init__(
        self,
        *,
        running: int = MAX_USER_PROBES,
        per_minute: int = MAX_USER_PROBES_PER_MINUTE,
        window: float = PROBE_WINDOW,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Args:
            running: Probes one person may have in flight.
            per_minute: Probes one person may start per window.
            window: The window's seconds.
            clock: A monotonic clock, injectable for tests.
        """
        self.running = running
        self.per_minute = per_minute
        self._window = window
        self._clock = clock
        self._lock = threading.Lock()
        self._in_flight: Dict[str, int] = {}
        self._started: Dict[str, Deque[float]] = {}

    def enter(self, user: str) -> bool:
        """
        Count one probe of a person in, if it is within their bound.

        Args:
            user: The person's id.

        Returns:
            True when it may run (call :meth:`leave` when it ends); False past the bound.
        """
        with self._lock:
            # Step 1: the person's starts still inside the window
            now = self._clock()
            started = self._started.get(user)
            if started is not None:
                while started and started[0] <= now - self._window:
                    started.popleft()

            # Step 2: within both bounds, or refused
            if self._in_flight.get(user, 0) >= self.running or (started and len(started) >= self.per_minute):
                return False
            self._in_flight[user] = self._in_flight.get(user, 0) + 1
            if started is None:
                started = self._started[user] = deque()
            started.append(now)

            # Step 3: the records stay bounded: those with nothing in flight and nothing in the window go
            if len(self._started) > _GATE_USERS:
                for other in [u for u, s in self._started.items() if u not in self._in_flight]:
                    if not self._started[other] or self._started[other][-1] <= now - self._window:
                        del self._started[other]
            return True

    def leave(self, user: str) -> None:
        """
        Count one probe of a person out.

        Args:
            user: The person's id.
        """
        with self._lock:
            left = self._in_flight.get(user, 0) - 1
            if left > 0:
                self._in_flight[user] = left
            else:
                self._in_flight.pop(user, None)


#: The process's gate: every probe of this server passes it.
_gate = _ProbeGate()


# ==== The answer =================================================================


def _row(word: str, ok: bool, message: str) -> Dict[str, Any]:
    """One check's row: the resolved scope word, whether it passed, and what it found."""
    return {'scope': word, 'ok': ok, 'message': message}


def _answer(word: str, door: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    The probe's answer from its rows: ``ok`` their AND, ``message`` one line.

    Args:
        word: The resolved scope word.
        door: The door.
        rows: The rows, in order; at least one.

    Returns:
        ``{ok, available: True, message, results}``.
    """
    ok = bool(rows) and all(row['ok'] for row in rows)
    if ok:
        checks = f'{len(rows)} check{"s" if len(rows) != 1 else ""} passed'
        message = f'The {door} door reaches the {word or "unscoped"} database: {checks}'
    else:
        message = next(row['message'] for row in rows if not row['ok'])
    return {'ok': ok, 'available': True, 'message': message, 'results': rows}


def _display_word(word: str) -> str:
    """
    The scope word a row names: the doors' own words in lower case, a team's name as written.

    Args:
        word: The word as the request named it ('' for the unscoped door).

    Returns:
        ``@me``, ``@team``, ``@org``, ``@<team name>``, '' unscoped, or the
        word as written when it is no scope word (its row is the refusal).
    """
    from ai.modules.task.door_scope import (
        WORD_ME,
        WORD_NAMED,
        WORD_ORG,
        WORD_TEAM,
        WORD_TEAM_ID,
        ScopeRefused,
        scope_word,
    )

    try:
        kind, name = scope_word(word)
    except ScopeRefused:
        return word
    # A team by id is labelled as the server writes it back: the kind lowercase, the id exactly
    if kind == WORD_TEAM_ID:
        return f'=team/{name}'
    return {WORD_ME: '@me', WORD_TEAM: '@team', WORD_ORG: '@org'}.get(kind, f'@{name}' if kind == WORD_NAMED else '')


# ==== The probe ==================================================================


async def probe(info: 'AccountInfo', door: str, scope: str = '@org', *, graph: Optional[str] = None) -> Dict[str, Any]:
    """
    Probe one door of one scope for a person, as their own ``@spec`` run would open it.

    Awaited on the server's main loop. Never raises.

    Args:
        info: The person: the connection's own user.
        door: ``database``, ``vector`` or ``graph``.
        scope: The scope word (``@org``, ``@team``, ``@me``, ``@<team name>``; '' unscoped).
        graph: For the graph door, a graph whose existence is checked too; None checks none.

    Returns:
        ``{ok, available, message, results: [{scope, ok, message}]}``: the
        credential Test's shape (see the module).
    """
    word = scope if isinstance(scope, str) else ''
    label = word
    try:
        # Step 1: a door this probe knows, for a person
        label = _display_word(word)
        if door not in DOORS:
            return _answer(label, str(door), [_row(label, False, f'door is one of {", ".join(DOORS)}')])
        if info is None or not str(getattr(info, 'userId', '') or ''):
            return _answer(label, door, [_row(label, False, f'the {door} door is probed for a signed-in person')])

        # Step 2: the running listener, whose resolver, account, pools and loop the probe uses
        active = _installed()
        if active is None:
            return {'ok': False, 'available': False, 'message': NO_SERVICE, 'results': []}
        service, loop = active

        # Step 3: the person's bound, before the decision reads or writes anything; past it
        # the probe is one failing row at once, never queued
        gate = _gate
        user = str(info.userId)
        if not gate.enter(user):
            message = TOO_MANY_PROBES.format(running=gate.running, per_minute=gate.per_minute)
            return _answer(label, door, [_row(label, False, message)])
        try:
            return await _probe_admitted(service, loop, info, door, word, label, graph)
        finally:
            gate.leave(user)
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - never raises; its type is logged, never its text
        _log.error('The %s door probe failed: %s', door, type(error).__name__)
        return _answer(label, str(door), [_row(label, False, SERVER_FAILURE.format(door=door))])


async def _probe_admitted(
    service: 'DoorsService',
    loop: asyncio.AbstractEventLoop,
    info: 'AccountInfo',
    door: str,
    word: str,
    label: str,
    graph: Optional[str],
) -> Dict[str, Any]:
    """
    A probe within its person's bound: the decision, then the checks on a target already there.

    Args:
        service: The running listener.
        loop: The egress core's loop it lives on.
        info: The person.
        door: The door.
        word: The scope word as named.
        label: The scope word the rows name.
        graph: The graph to look for, or None.

    Returns:
        The probe's answer.
    """
    # Step 1: the decision, on this (the server's) loop, as gw.open decides; a refusal is one row. A target
    # not there to reach without creating it is answered as such: the probe creates nothing
    try:
        target = await _decide(service, info, door, word)
    except DoorRefusal as refusal:
        return _answer(label, door, [_row(label, False, str(refusal))])
    except TargetNotCreated as missing:
        return _not_there(label, door, missing)

    # Step 2: the checks, on a backend built for the probe alone and always closed
    rows, unreachable = await _checks_off_loop(service, loop, door, target, label, graph)

    # Step 3: an unreachable target's DSN is dropped, so the next open resolves it again
    if unreachable:
        service._target_resolver().forget(target.key)
    return _answer(label, door, rows)


def _not_there(label: str, door: str, missing: TargetNotCreated) -> Dict[str, Any]:
    """
    The answer for a target the probe would have to create to reach.

    The graph door refuses SQLite whatever the file (C26): its refusal is the
    row, as on a file already there. Otherwise the row passes: the decision
    passed, so the door is usable, and its first run creates the database.
    Its words say why: :data:`NOT_CREATED` (no OSS file),
    :data:`NOT_PROVISIONED` (the account said the database is not active) or
    :data:`NOT_CHECKED` (the account could not say). A database the account
    calls not active passes too: the scope resolved for a live person, team
    and org, so it is in practice one not created yet, and a retired one is
    refused by the run's open in the retired sentence.

    Args:
        label: The scope word the rows name.
        door: The door.
        missing: What the resolver raised.

    Returns:
        ``{ok, available: True, message, results: [one row]}``.
    """
    from .graph import GRAPH_NEEDS_AGE

    if door == 'graph' and missing.target.dialect != 'postgresql':
        return _answer(label, door, [_row(label, False, GRAPH_NEEDS_AGE)])
    words = {WHY_NO_FILE: NOT_CREATED, WHY_NOT_PROVISIONED: NOT_PROVISIONED}.get(missing.why, NOT_CHECKED)
    return {
        'ok': True,
        'available': True,
        'message': f"The {door} door's {label or 'unscoped'} database: {words}",
        'results': [_row(label, True, words)],
    }


def _installed() -> Optional[Tuple['DoorsService', asyncio.AbstractEventLoop]]:
    """The doors listener :func:`~.service.install` made current and the core loop it lives on, or None when this server runs none."""
    from . import service as doors_service

    with doors_service._active_lock:
        return doors_service._active


async def _decide(service: 'DoorsService', info: 'AccountInfo', door: str, word: str) -> Target:
    """
    The scope, the credential limits, the account's decision and the target, as ``gw.open`` decides them.

    Args:
        service: The running listener.
        info: The person, the caller.
        door: The door.
        word: The scope word.

    Returns:
        The physical target.

    Raises:
        DoorRefusal: The scope refused, the limits unreadable, the account's
            denial, a named-team allow whose audit entry could not be written,
            or a target that cannot be had: each in the listener's own words.
        TargetNotCreated: The target is not there to reach without creating it
            (the resolver is asked with ``create=False``).
    """
    from ai.modules.task.door_scope import ScopeRefused, resolve_door_scope_live

    from .service import door_target

    # Step 1: the scope, as a caller request on the person's own @spec rung, through the listener's own resolver
    control = _spec_control(info)
    account = service._account_layer()
    try:
        scope = await resolve_door_scope_live(control, info, word, account=account)
    except ScopeRefused as refused:
        raise DoorRefusal(f'the {door} door, {word or "unscoped"}: {refused}') from None

    # Step 2: the person's credential limits (C21); nothing is deployed, so deploy is False
    try:
        limits = dict(await account.credential_limits(info, deploy=False))
    except Exception as error:  # noqa: BLE001 - its type is logged; the probe is refused
        _log.warning("The doors probe could not read a caller's credential limits: %s", type(error).__name__)
        raise DoorRefusal(f"the {door} door: the caller's credential limits could not be read") from None

    # Step 3: the account's decision; a denial and a named-team allow are audited, as the listener audits them, and
    # a named-team allow whose audit entry cannot be written is refused before any target, as an open refuses it
    target = door_target(control, info, scope, word, door, limits)
    decision = await account.authorize_door_target(target)
    if not decision:
        await service._audit(account, 'door_denied', target, getattr(decision, 'reason', ''))
        raise DoorRefusal(
            f'the {door} door may not reach the {target["kind"]} database of this scope '
            f'({getattr(decision, "reason", "") or "denied"})'
        )
    if target['how'] == 'named_team' and not await audit_door(
        account, 'door_named_team', target, getattr(decision, 'reason', '')
    ):
        raise DoorRefusal(f'the {door} door: {AUDIT_UNWRITTEN}')

    # Step 4: the physical target, creating nothing: no OSS folder or file, and resolve_db_dsn (which creates) only
    # for a DSN not cached that the account's db_exists said is active; a resolver failure is the server's own,
    # never its text
    try:
        return await service._target_resolver().target_for(account, scope, create=False)
    except (DoorRefusal, TargetNotCreated):
        raise
    except Exception as error:  # noqa: BLE001 - its type is logged; the probe is refused in fixed words
        _log.warning('The doors probe could not resolve its target: %s', type(error).__name__)
        raise DoorRefusal(
            f'the {door} door: the database of this scope could not be had; the server log names the cause'
        ) from None


# ==== The checks =================================================================


async def _checks_off_loop(
    service: 'DoorsService',
    loop: asyncio.AbstractEventLoop,
    door: str,
    target: Target,
    word: str,
    graph: Optional[str],
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Run a door's checks off the loop: in their turn on the doors' worker pool, or a thread of its own once that pool has stopped.

    The turn is taken in the listener's operation line, on its own loop, in
    the probes' share (:data:`~.service.PROBE_LANE`): at most
    :data:`~.service.MAX_PROBE_OPERATIONS` probes run at once, each counted
    as a running operation, so a burst of probes never takes the engines'
    workers. One that waits :data:`PROBE_WAIT_SECONDS`
    for its turn never runs and is one row naming the wait. Waits at most
    :data:`PROBE_SECONDS` in all; checks still running then go on to their
    end, keep their worker until then, and close their backend themselves.

    Args:
        service: The running listener: its line, its pool and its backend classes.
        loop: The egress core's loop the listener lives on, where its line is kept.
        door: The door.
        target: The target.
        word: The resolved scope word, for the rows.
        graph: The graph to look for, or None.

    Returns:
        ``(rows, unreachable)``.
    """
    from .service import _default_backend

    def factory(name: str) -> Callable[[Target], Backend]:
        return service._backends.get(name) or _default_backend(name)

    def work() -> Tuple[List[Dict[str, Any]], bool]:
        return run_checks(door, target, word, graph, factory)

    no_answer = [_row(word, False, UNREACHABLE.format(reason=NO_ANSWER.format(seconds=PROBE_SECONDS)))], False

    # Step 1: in its turn, in the probes' share of the doors' workers
    try:
        return await asyncio.wait_for(_in_line(service, loop, door, work), PROBE_SECONDS)
    except asyncio.TimeoutError:
        return no_answer
    except DoorQueryFailure as failure:
        if failure.kind != KIND_BUSY:
            raise
        return [_row(word, False, NO_TURN.format(seconds=PROBE_WAIT_SECONDS, limit=service._max_probes))], False
    except RuntimeError:
        # Step 2: the pool, or the listener's loop, has stopped with the listener: the probe still runs,
        # on a thread of its own
        pass
    try:
        return await asyncio.wait_for(_on_thread(work), PROBE_SECONDS)
    except asyncio.TimeoutError:
        return no_answer


async def _in_line(service: 'DoorsService', loop: asyncio.AbstractEventLoop, door: str, work: Callable[[], Any]) -> Any:
    """
    The probe's work, in its turn in the listener's operation line, on the listener's own loop.

    Args:
        service: The running listener.
        loop: Its proxy loop: the line is read and written there only.
        door: The door, for the words of a wait that ran out.
        work: The work; it never raises.

    Returns:
        The work's result.

    Raises:
        DoorQueryFailure: No turn came within PROBE_WAIT_SECONDS (KIND_BUSY); it never ran.
        RuntimeError: The pool or the loop has stopped.
    """
    from .service import PROBE_LANE

    async def take_turn() -> Any:
        deadline = asyncio.get_running_loop().time() + PROBE_WAIT_SECONDS
        return await service._work(PROBE_LANE, door, deadline, work)

    if loop is asyncio.get_running_loop():
        return await take_turn()
    turn = take_turn()
    try:
        pending = asyncio.run_coroutine_threadsafe(turn, loop)
    except RuntimeError:
        # The loop has closed: the coroutine never ran
        turn.close()
        raise
    return await asyncio.wrap_future(pending)


def _on_thread(work: Callable[[], Any]) -> 'asyncio.Future[Any]':
    """
    Run blocking work on a short-lived thread: the doors' worker pool has stopped with the listener.

    Args:
        work: The work; it never raises.

    Returns:
        A future of the running loop, done with the work's result.
    """
    loop = asyncio.get_running_loop()
    done: 'asyncio.Future[Any]' = loop.create_future()

    def settle(result: Any) -> None:
        if not done.done():
            done.set_result(result)

    def run() -> None:
        result = work()
        try:
            loop.call_soon_threadsafe(settle, result)
        except RuntimeError:
            # The loop has closed: nobody waits any more
            pass

    threading.Thread(target=run, name=_PROBE_THREAD, daemon=True).start()
    return done


def run_checks(
    door: str,
    target: Target,
    word: str,
    graph: Optional[str],
    factory: Callable[[str], Callable[[Target], Backend]],
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Build the door's backend on the target, run its checks in order, and close every backend built; blocking.

    The first check that fails ends the probe. Never raises. The backends
    are built on the target marked as a probe's (``Target.probe``): a
    SQLite file is opened only if it is there and its journal mode is left as
    it is, so a file removed after the resolver saw it is answered as not
    created, never created again.

    Args:
        door: ``database``, ``vector`` or ``graph``.
        target: The target.
        word: The resolved scope word, for the rows.
        graph: The graph to look for (graph door), or None.
        factory: The backend class of a door.

    Returns:
        ``(rows, unreachable)``: the rows, and whether a connect or login failed.
    """
    rows: List[Dict[str, Any]] = []
    built: List[Backend] = []
    target = replace(target, probe=True)
    try:
        # Step 1: the reach: the backend built and its first operation answered
        try:
            backend = factory(door)(target)
            built.append(backend)
            reached, version = _reach(door, backend)
        except DoorTargetMissing:
            # The file went after the resolver saw it: as on a file never there, the door is usable
            return [_row(word, True, NOT_CREATED)], False
        except _NoAge:
            # Connected, and the database said it has no AGE: reached, then the extension's row
            rows.append(_row(word, True, f'reached ({target.dialect})'))
            rows.append(_row(word, False, NO_AGE))
            return rows, False
        except Exception as error:  # noqa: BLE001 - answered as the reach's row
            # Its frames hold what the failed operation read: let them go now, as the listener does (forget_frames)
            forget_frames(error)
            return [_row(word, False, _words(door, error, reach=True))], isinstance(error, DoorConnectFailure)
        rows.append(_row(word, True, reached))

        # Step 2: the door's extension: pgvector (through the database door on Postgres), or Apache AGE
        if door == 'vector':
            try:
                installed = _pgvector(factory, target, built)
            except Exception as error:  # noqa: BLE001 - answered as the extension's row
                forget_frames(error)
                rows.append(_row(word, False, _words(door, error)))
                return rows, isinstance(error, DoorConnectFailure)
            if installed is None:
                rows.append(_row(word, True, 'brute-force search, no extension needed'))
            elif installed:
                rows.append(_row(word, True, 'pgvector is installed'))
            else:
                rows.append(_row(word, False, NO_PGVECTOR))
        elif door == 'graph':
            rows.append(
                _row(word, True, f'Apache AGE {version} is installed' if version else 'Apache AGE is installed')
            )

            # Step 3: the named graph, when one is named
            if graph is not None:
                try:
                    body, _ = backend.call('graphs', {}, None)
                except Exception as error:  # noqa: BLE001 - answered as the graph's row
                    forget_frames(error)
                    rows.append(_row(word, False, _words(door, error)))
                    return rows, isinstance(error, DoorConnectFailure)
                found = graph in (body.get('graphs') or [])
                # The reply counts its bytes in the doors' pool: given back once read, as the listener's write does
                release_reply(body)
                if found:
                    rows.append(_row(word, True, f'AGE graph {graph!r} exists'))
                else:
                    rows.append(_row(word, False, NO_GRAPH.format(graph=graph)))
        return rows, False
    finally:
        # Step 4: every backend the probe built is closed, whatever happened
        for backend in built:
            _close(backend)


class _NoAge(Exception):
    """The graph target was reached, and has no Apache AGE."""


def _reach(door: str, backend: Backend) -> Tuple[str, str]:
    """
    The reach: the backend's first operation, which connects; blocking.

    The database door reads ``SELECT 1``; the vector door asks ``info`` of
    :data:`PROBE_COLLECTION` (a read: it creates nothing); the graph door
    asks ``info``, whose connect also checks for Apache AGE.

    Args:
        door: The door.
        backend: Its backend.

    Returns:
        ``(words, version)``: the passing row's words, and the AGE version the graph door read ('' otherwise).

    Raises:
        _NoAge: The graph target was reached and has no AGE.
        Exception: Whatever the operation raised.
    """
    # Each reply counts its bytes in the doors' pool: given back as soon as it is read, never left to collection
    if door == 'database':
        release_reply(backend.call('read', {'sql': 'SELECT 1', 'maxRows': 1, 'timeout': READ_SECONDS}, None)[0])
        return f'reached ({backend.dialect}): SELECT 1 answered', ''
    if door == 'vector':
        release_reply(backend.call('info', {'collection': PROBE_COLLECTION}, None)[0])
        return f'reached ({backend.dialect})', ''
    from .graph import NO_AGE_EXTENSION

    try:
        body, _ = backend.call('info', {}, None)
        version = str(body.get('version') or '')
        release_reply(body)
    except DoorConnectFailure:
        raise
    except DoorRefusal as refusal:
        if str(refusal) == NO_AGE_EXTENSION:
            raise _NoAge() from None
        raise
    return f'reached ({backend.dialect})', version


def _pgvector(
    factory: Callable[[str], Callable[[Target], Backend]], target: Target, built: List[Backend]
) -> Optional[bool]:
    """
    Whether pgvector is installed in a vector target: through the database door's backend on Postgres; blocking.

    Args:
        factory: The backend class of a door.
        target: The target.
        built: The backends built so far; the database door's is added, so it is closed.

    Returns:
        True or False on Postgres; None on SQLite, whose vector door needs no extension (C25).
    """
    if target.dialect != 'postgresql':
        return None
    database = factory('database')(target)
    built.append(database)
    body, _ = database.call('read', {'sql': PGVECTOR_SQL, 'maxRows': 1, 'timeout': READ_SECONDS}, None)
    installed = bool(body.get('rows'))
    release_reply(body)
    return installed


def _words(door: str, error: BaseException, *, reach: bool = False) -> str:
    """
    A failed check's words: the backends' fixed sentences, a refusal's or the database's own, else the server's.

    Args:
        door: The door.
        error: What the check raised.
        reach: Whether it was the reach.

    Returns:
        The row's message; never a DSN, a host, a role or a driver's text.
    """
    if isinstance(error, DoorConnectFailure):
        # The backend's sentence follows a colon: its first letter is lower-cased so the row reads as one sentence
        reason = str(error)
        return UNREACHABLE.format(reason=reason[:1].lower() + reason[1:])
    if isinstance(error, (DoorRefusal, DoorQueryFailure)):
        # A refusal's own sentence (C26 on SQLite), or the database's primary message with no statement
        return str(error)
    _log.error('The %s door probe failed %s: %s', door, 'its reach' if reach else 'a check', type(error).__name__)
    return SERVER_FAILURE.format(door=door)


def _close(backend: Backend) -> None:
    """Close a backend the probe built; a failure is logged by its type (close never raises by contract)."""
    try:
        backend.close()
    except Exception as error:  # noqa: BLE001 - logged by its type, never its text
        _log.warning('A probed door backend did not close cleanly: %s', type(error).__name__)


__all__ = [
    'MAX_USER_PROBES',
    'MAX_USER_PROBES_PER_MINUTE',
    'NOT_CHECKED',
    'NOT_CREATED',
    'NOT_PROVISIONED',
    'NO_AGE',
    'NO_GRAPH',
    'NO_PGVECTOR',
    'NO_SERVICE',
    'PGVECTOR_SQL',
    'PROBE_COLLECTION',
    'PROBE_CONTROL',
    'PROBE_SECONDS',
    'PROBE_WINDOW',
    'SERVER_FAILURE',
    'TOO_MANY_PROBES',
    'UNREACHABLE',
    'probe',
    'run_checks',
]
