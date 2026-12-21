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
TaskServer: Centralized Task Management and Orchestration Server.

This module implements a comprehensive task management system that orchestrates
computational task lifecycles through DAP (Debug Adapter Protocol) over WebSocket
connections. It serves as the central hub for creating, managing, monitoring, and
cleaning up distributed computational tasks with full debugging and data processing
capabilities.

Primary Responsibilities:
--------------------------
1. Manages WebSocket connections for multiple concurrent DAP clients
2. Orchestrates task creation, execution, and termination with security controls
3. Provides an address-keyed task registry resolved with the caller's account
4. Handles task lifecycle management (execute, the only start; attach, detach, stop)
5. Implements event broadcasting system for real-time task monitoring
6. Performs automatic cleanup of completed tasks to prevent memory leaks
7. Maintains comprehensive metrics and status reporting for monitoring
8. Ensures secure multi-tenant task isolation through authentication

Task Lifecycle Management:
-------------------------
- EXECUTE: Creates new tasks for batch processing without debugging
- ATTACH: Connects clients to existing running tasks (multi-client support)
- DETACH: Disconnects clients from tasks while preserving task state
- STOP: Terminates tasks and performs resource cleanup

Security Features:
------------------
- Every lookup runs with the request's account: tasks are addressed by name
  (``developerId.pipelineId[.source]``) and authorized per run, never by a
  bearer token (there are none)
- Secure task isolation with per-tenant resource management
- Connection tracking and audit logging for security monitoring

Architecture:
-------------
Central orchestration server managing:
- Controls (``TaskControl``): the callers' views of runs, identified by
  ``(owner, rung, project_id, hash(resolved config))`` and handled by a
  control id, each holding exactly one engine
- Engines (``TaskEngine``): the running processes, keyed by the SHAPE of the
  spec: qualified by its owner on ``@spec`` (one engine per owner per shape),
  bare on the published rungs (one engine per shape for every caller, each
  control with its own IGlobal set), except a shape that can serve one owner
  only (a self-driven source), which keeps its owner on every rung
- DAP connections (debugging and control interfaces)
- Event broadcasting (real-time monitoring and notifications)
- Resource management (automatic cleanup and metrics)
- Multi-tenant security (API key isolation and access control)
"""

import functools
import itertools
import json
import time
import errno
import heapq
import os
import socket
import sys
import asyncio
import copy
import threading
import uuid
from collections import OrderedDict, deque
from collections.abc import Mapping, MutableMapping
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Deque, List
from fastapi import WebSocket
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    Any,
    FrozenSet,
    NamedTuple,
    Optional,
    Set,
    Tuple,
    Union,
)
from ai.constants import (
    CONST_CLEANUP_DELAY_TIME,
    CONST_CLEANUP_SLEEP_TIME,
    CONST_TEARDOWN_WAIT_TIMEOUT,
    CONST_DEFAULT_MAX_THREADS,
    CONST_DEFAULT_TTL,
    CONST_CUT_PIPE_SECONDS,
    CONST_CUT_PIPES_KEPT,
    CONST_ENGINE_IDLE_TTL,
    CONST_ENGINE_RESTART_BACKOFF,
    CONST_ENGINE_RESTART_MAX_PER_HOUR,
    CONST_TTL_CHECK,
    CONST_TTL_MIN_SLEEP,
    CONST_MAX_UNAUTHED_CONNS_PER_IP,
    CONST_MAX_UNAUTHED_IPS,
)
from ai.common.parameters import validate_parameters
from ai.common.utils.outbound import Outbound, OutboundSettingError, normalize_environment, read_settings
from .pipeline import format_marker_problem, without_notes
from ai.common.dap import TransportWebSocket, DAPBase
from rocketride import EVENT_TYPE
from ai.web import WebServer
from ai.account.app_deploy import developer_id_required
from ai.account.audience import org_audience, team_audience, user_audience
from ai.account.base import OutOfCreditsError
from ai.account.models import (
    AccountInfo,
    resolve_org_permissions,
    resolve_run_permissions,
    resolve_task_permissions,
    run_view,
)
from ai.account.pipe_deploy import Pin, listing_of, resolve_pins, team_root, teams_to_probe, version_deploy_failed
from ai.account.roots import KIND_CONTROL, KIND_ME, KIND_NONE, KIND_ORG, KIND_PUBLIC, KIND_SPEC, KIND_TEAM
from ai.account.file_store import declared_roots
from ai.account.store import StorageError, Store
from ai.account.server_bus import (
    TOPIC_CREDENTIALS_CHANGED,
    TOPIC_DOORS_RETIRE_TARGET,
    TOPIC_HOLDS_RELEASE_DEPLOYMENT,
    TOPIC_HOLDS_RELEASE_ORG,
    TOPIC_HOLDS_RELEASE_TEAM,
    TOPIC_VERSION_DELETED,
    BusMessage,
    server_bus,
)
from .task_conn import TaskConn
from .trace_owner import TraceOwners
from . import credential_scrub, node_store, store_gate
from .run_log import end_live_runs, live_writer, record_moves, unrecorded_move
from .task_control import (
    OWNER_KINDS,
    RESOLVE_ATTACH,
    RESOLVE_READ,
    RESOLVE_START,
    RUNGS,
    AppPipeRef,
    DeploymentRef,
    Drain,
    EngineShape,
    Listing,
    TaskControl,
    caller_attribution,
    config_hash,
    control_key,
    is_control_id,
    mint_control_id,
    parse_ttl,
)
from .engine_key import (
    CONST_REQUEST_SOURCE_KIND,
    EngineContent,
    engine_content,
    key_for_control,
    key_owner,
    key_shape,
    properties_digest,
    written_config_digest,
)
from .node_id import node_id
from .task_engine import (
    END_WAITS,
    TaskEngine,
    _is_saas_engine,
    component_facts,
    provider_source_kind,
    hosted_pipeline_args_refusal,
    hosted_refusal,
    pipeline_args_macro_refusal,
)
from .commands.cmd_deploy import _canonical_json
from .launcher import Launcher, create_launcher
from .types import LAUNCH_TYPE, EngineEnding, EngineState, SessionChanged, TaskError, TaskPermissionDenied
from .task_credentials import resolve_credentials
from .pipeline import MultipleSourcesError, resolve_implied_source
from .commands.cmd_monitor import owner_key
from .address import (
    Address,
    Target,
    build_address,
    check_endpoint_scope,
    format_target,
    parse_target,
    validate_component_ids,
    validate_identity,
    validate_segment,
)

from rocketlib import debug, error, warning

if TYPE_CHECKING:
    from ai.credentials.keyring import KeyringBackend


def _apply_source_defaults(pipeline: Dict[str, Any], source: str) -> Dict[str, Any]:
    """
    Fill in the fields a launch stamps on a pipeline, so two copies compare equal.

    ``start_task`` writes the resolved source onto the pipeline and gives the
    source component an empty config when it has none, so a pipeline stored
    without those and the same pipeline after a launch read the same.

    Args:
        pipeline: The pipeline to normalise, mutated in place.
        source: The resolved source component id.

    Returns:
        The same pipeline.

    Raises:
        ValueError: If the source component is not in the components list.
    """
    pipeline['source'] = source
    for component in pipeline.get('components', []):
        if component.get('id') == source:
            if 'config' not in component:
                component['config'] = {}
            return pipeline
    raise ValueError(f'Pipeline source component "{source}" not found in components list')


#: The refusal of a restart that changes the pipeline of a run that belongs to another person
CONST_RESTART_OTHERS_CHANGED = (
    'Only the person this run belongs to can restart it with a changed pipeline: '
    'restart it with its pipeline unchanged, or start a run of your own to run a changed one'
)

#: Another person's restart, when the run's person restarted the run while it was being prepared.
CONST_RESTART_OTHERS_MOVED = (
    'The person this run belongs to restarted it while your restart was being prepared: '
    'restart it again, with the pipeline it runs now'
)

#: The restart request fields a restart by another person ignores, the run keeping its own: its
#: engine's threads and arguments, its trace level and its ttl; and an ``env``, which no restart applies
CONST_RESTART_KEPT_FIELDS = ('env', 'threads', 'args', 'pipelineTraceLevel', 'ttl')


def _canonical_pipeline(pipeline: Mapping[str, Any]) -> str:
    """
    The canonical text of a normalised pipeline, for comparing two of them as the engine would run them.

    What is compared is the WHOLE pipeline, every field of it: no field is
    dropped, so nothing a node can read at run time (an unknown key in a
    component's config, an input lane, a component's provider, the source
    component's provider and config, the parameters map, the roots, the
    top-level fields) escapes the comparison. Two kinds of order are taken
    out, and only these two, because they carry no meaning to the engine:

    - the order of the keys of every object (``sort_keys``);
    - the order of the top-level ``components`` list: the engine walks the
      components in its own stack order, never in the order the spec lists
      them (``engine_content``), so the list is sorted by component id (and
      by the component's own canonical text, so duplicate ids still order
      one way).

    Every other list keeps its order (a lane list, a list-valued config
    setting): an order there may mean something to a node, so two bodies
    apart only in such an order read as different. Values keep their JSON
    type (``True`` is not ``1``, ``1.0`` is not ``1``).

    Args:
        pipeline: The pipeline as ``_admit_spec`` left it (source defaults
            stamped).

    Returns:
        The sort-keyed JSON text.
    """
    body = dict(pipeline)
    components = body.get('components')
    if isinstance(components, list):
        body['components'] = sorted(
            components,
            key=lambda component: (
                str(component.get('id', '')) if isinstance(component, dict) else '',
                json.dumps(component, sort_keys=True),
            ),
        )
    return json.dumps(body, sort_keys=True)


class OutboundStartError(RuntimeError):
    """
    The operator's outbound proxy or CA bundle cannot be used, so the server does not boot.

    The message names the variable and what is wrong, never its value (a
    proxy URL can carry a password). ``eaas`` turns it into the boot's own refusal.
    """

    def __init__(self, cause: str) -> None:
        """
        Args:
            cause: The variable and what is wrong with it.
        """
        super().__init__(f'The outbound setting cannot be used: {cause}')


@dataclass
class _StartGate:
    """
    The per-engine-key start lock (plan 7.2).

    Concurrent starters of one engine key serialize on ``lock``; the first
    starts the engine, the rest find it registered and attach to it. ``users``
    counts the starters inside or waiting, so the gate is dropped when the
    last one leaves. This is the deploy rail's check-and-claim reservation
    (``try_reserve_run``/``release_run``) generalized from one deployment
    source to every engine key; the scheduler keeps its own per-source guard,
    which protects a team storage anchor rather than an engine start.

    ``failed`` is what the starts under this gate came to, for the callers
    that were waiting meanwhile: per version, how many of its starts failed
    and the last failure. It goes with the gate, so a later call starts afresh.
    """

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0
    failed: Dict[Optional[int], Tuple[int, Exception]] = field(default_factory=dict)

    def note_failure(self, version: Optional[int], error: Exception) -> None:
        """Remember that the engine of ``version`` failed to start, for the callers waiting now."""
        self.failed[version] = (self.failures(version) + 1, error)

    def failures(self, version: Optional[int]) -> int:
        """How many starts of ``version`` failed under this gate."""
        return self.failed[version][0] if version in self.failed else 0


class EngineRegistry(Mapping):
    """
    The engine pool: running engines by content key, with the per-key start lock inside (plan 7.2).

    ALB seam 2: everything the server does with engines as a set goes through
    this interface (``get`` / ``try_start_lock`` / ``release_lock`` /
    ``register`` / ``unregister`` / ``holders``), so a second backend (a
    fleet-wide pool behind the ALB) replaces the dict without touching a
    caller. Read-only as a mapping (``key -> TaskEngine``); writes go through
    ``register``/``unregister``.

    The start lock is the deploy rail's check-and-claim reservation
    (``try_reserve_run``/``release_run``) generalized from one deployment
    source to every engine key: concurrent starters of one key serialize, the
    first starts the engine, the rest attach to it.
    """

    def __init__(self) -> None:
        """An empty pool with no start in progress."""
        self._engines: Dict[str, TaskEngine] = {}
        self._starts: Dict[str, _StartGate] = {}
        # Starts from a published artifact serialize per CONTROL key as well
        # (a concurrent request attaches to the one start); the same gate
        # mechanism, a second table, both inside the registry (ALB seam 2)
        self._control_starts: Dict[str, _StartGate] = {}

    # ==== Mapping =================================================================

    def __getitem__(self, key: str) -> TaskEngine:
        """The engine registered under ``key``."""
        return self._engines[key]

    def __iter__(self):
        """The registered engine keys."""
        return iter(self._engines)

    def __len__(self) -> int:
        """The number of registered engines."""
        return len(self._engines)

    # ==== Registration ============================================================

    def register(self, key: str, engine: TaskEngine) -> None:
        """Put ``engine`` in the pool under ``key`` (its engine key; a newer engine replaces an older one)."""
        self._engines[key] = engine

    def unregister(self, engine: TaskEngine) -> bool:
        """
        Take ``engine`` out of the pool, unless a newer engine already holds its key.

        Returns:
            True when ``engine`` was the registered one and is now gone.
        """
        if self._engines.get(engine.engine_key) is not engine:
            return False
        self._engines.pop(engine.engine_key, None)
        return True

    def holders(self, key: str) -> frozenset:
        """The control keys holding the engine of ``key`` (empty when none is registered)."""
        engine = self._engines.get(key)
        return engine.holds if engine is not None else frozenset()

    # ==== The start lock ==========================================================

    async def try_start_lock(self, key: str) -> None:
        """
        Take the start lock of ``key``, waiting behind any starter already holding it.

        Every call is paired with one ``release_lock(key)``; ``start_lock``
        does the pairing.
        """
        gate = self._starts.setdefault(key, _StartGate())
        gate.users += 1
        try:
            await gate.lock.acquire()
        except BaseException:
            self._leave(key, gate)
            raise

    def release_lock(self, key: str) -> None:
        """Give back the start lock of ``key``; the gate goes when its last user leaves."""
        gate = self._starts.get(key)
        if gate is None:
            return
        gate.lock.release()
        self._leave(key, gate)

    def _leave(self, key: str, gate: _StartGate, table: Optional[Dict[str, _StartGate]] = None) -> None:
        """One user left ``gate``; drop it when it was the last."""
        table = self._starts if table is None else table
        gate.users -= 1
        if gate.users == 0 and table.get(key) is gate:
            table.pop(key, None)

    @asynccontextmanager
    async def control_start_lock(
        self, key: str, version: Optional[int] = None
    ) -> AsyncIterator[Tuple[_StartGate, Optional[Exception]]]:
        """
        Hold the start lock of CONTROL ``key`` for the ``async with`` body.

        One start per control key from a published artifact: the first
        request starts, the ones behind it find the control registered and
        attach (plan 3.2). The gate goes when its last user leaves.

        Args:
            key: The control key about to be started.
            version: The version about to be started.

        Yields:
            The gate, and the failure a start of ``version`` ended in while this call waited (None when none did).
        """
        gate = self._control_starts.setdefault(key, _StartGate())
        gate.users += 1
        before = gate.failures(version)
        try:
            async with gate.lock:
                yield gate, gate.failed[version][1] if gate.failures(version) > before else None
        finally:
            self._leave(key, gate, self._control_starts)

    @asynccontextmanager
    async def start_lock(self, key: str) -> AsyncIterator[None]:
        """Hold the start lock of ``key`` for the ``async with`` body."""
        await self.try_start_lock(key)
        try:
            yield
        finally:
            self.release_lock(key)

    @property
    def starting(self) -> frozenset:
        """The engine keys with a start in progress (or starters waiting)."""
        return frozenset(self._starts)


def _require_format(pipeline: Dict[str, Any], version: bool) -> None:
    """
    Refuse a pipeline without its format marker, the root ``schema: 2``, at the start door.

    Args:
        pipeline: The pipeline about to start, as submitted.
        version: The pipeline is a registry version (a deployed rung's start), whose refusal says to publish again.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT on ``pipeline`` with the refusal sentence.
    """
    problem = format_marker_problem(pipeline, version=version)
    if problem is not None:
        raise TaskError(TaskError.INVALID_ARGUMENT, problem, field='pipeline')


def _runs_a_version(control: Any) -> bool:  # noqa: ANN401
    """
    Whether a control runs a registry version: a deployment's run, or a run of an app's own pipe.

    Its refusals say to publish the pipeline again, as validate of that pipe says.

    Args:
        control: The control (``TaskControl``).

    Returns:
        True for a registry version.
    """
    return control.run_kind != 'dev' or control.by_reference is not None


def _require_valid_parameters(pipeline: Dict[str, Any]) -> None:
    """
    Refuse a pipeline whose ``parameters`` map is malformed (plan 5.4 item 1).

    Args:
        pipeline: The pipeline about to start.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT on ``parameters`` naming the first problem.
    """
    errors = validate_parameters(pipeline)
    if errors:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            'parameters: ' + '; '.join(e['message'] for e in errors),
            field='parameters',
        )


#: The kinds of scope a deletion releases: a team's runs and an org's runs.
SCOPE_TEAM = 'team'
SCOPE_ORG = 'org'

#: The ``reason`` a run's end and its ``TASK_ENGINE_UNAVAILABLE`` carry when a
#: team or org it belongs to was deleted; an unpublish's is 'unpublished'.
CONST_DELETED_REASON = 'deleted'

#: How long a process keeps a run that another process released and this one
#: never heard of (a lost or unsent bus message): its control goes when its
#: run completes (the cleanup pass), when it is stopped, or when the control
#: idles past its own ttl (the ttl pass), and never by idle with ttl 0. A hold
#: that does not age the engine (the deploy rail) still ends on its control's
#: ttl; only the engine's own inactivity timer skips it.
CONST_KEPT_HOLD = (
    'until its run completes, it is stopped, or its control idles past its own ttl (a ttl-0 control never does)'
)

#: How long a control another process runs on a written connection keeps what it built from the old row when
#: that process never hears of the write (a lost or unsent bus message). A new IGlobal always fetches the row as it
#: is (refused once it is disabled or deleted); an idle one ends at the engine's idle sweep
#: (every CONST_IGLOBAL_SWEEP_SECONDS, 60 s, it ends a slot idle CONST_IGLOBAL_IDLE_SECONDS, 900 s, with no
#: open binding); one whose work keeps running (a busy caller, a
#: self-driven source's default slot) only when its control ends.
CONST_KEPT_CONNECTION = (
    "a new slot reads the row as it is now; an idle slot ends at the engine's first sweep (one a minute) after "
    'it has been idle 900 s; a busy slot, and a self-driven '
    'source, keep the old secret until the control ends (a stop, its ttl or a restart)'
)


def _revoked_cause(reason: str, address: str) -> str:
    """
    The start of the refusal a revoked control gets, by why it was revoked.

    Args:
        reason: 'unpublished' (its deployment) or ``CONST_DELETED_REASON`` (a team or org of its run).
        address: The control's address.

    Returns:
        The sentence's subject and verb; the caller says when ("while it started").
    """
    if reason == CONST_DELETED_REASON:
        return f'The team or organization the run of {address!r} belongs to was deleted'
    return f'The deployment serving {address!r} was disabled or removed'


#: A team or an org a deletion releases: ``(SCOPE_TEAM, <org id>, <team id>)``
#: or ``(SCOPE_ORG, <org id>, '')``. A team is always named with its org, so a
#: team id that two orgs happen to share is never one team.
Scope = Tuple[str, str, str]


def control_scopes(control: TaskControl) -> Set[Scope]:
    """
    The teams and orgs a control's run belongs to: what a team's or an org's deletion takes from it.

    A run is a team's when the team is its ledger team (``teamId``: the team
    owning a team-rung run, the team a member's run is billed to) or the team
    layer of its environment (``env_team``), each in the org that pays for
    the run (``orgId``); or when the team is the audience of the deployment
    it resolved through, in the deployment's org. It is an org's when the org
    pays for it (``orgId``) or published the deployment it resolved through.
    Every rung alike: the deleted team or org can no longer own, pay for, or
    furnish the environment of any run.

    Args:
        control: The control.

    Returns:
        ``(SCOPE_TEAM, <org id>, <team id>)`` and ``(SCOPE_ORG, <org id>, '')``
        triples; a team with no org, or an empty id, is none of them.
    """
    deployment = control.deployment
    org = control.orgId
    teams = {(org, control.teamId), (org, control.env_team)}
    orgs = {org}
    if deployment is not None:
        teams.add((deployment.org_id, deployment.team))
        orgs.add(deployment.org_id)
    return {(SCOPE_TEAM, in_org, team) for in_org, team in teams if in_org and team} | {
        (SCOPE_ORG, in_org, '') for in_org in orgs if in_org
    }


class ControlRegistry(MutableMapping):
    """
    The control registry and its indexes (plan 3.2: lookups are indexed, never scanned).

    A mapping ``controlId -> TaskControl`` (``_by_key``: the control id is
    the registry key, plan section 1) that keeps, in its ONE register path
    (``__setitem__``) and its ONE forget path (``__delitem__``, which ``pop``
    goes through):

    - ``_by_index[<index key>]``: the owner-filtered index a NAME resolves
      through (``control_key``: ``<rung>.<ownerId>.<address>``, with the
      caller on the team and org rungs and ``:<version>`` for a pinned
      run); on ``spec`` one owner may hold several controls under one key
      (one ``project_id``, several configs), the most recently touched
      answering first. ``@team`` probes it once per team in the caller's
      order, with the caller in the key;
    - ``_sources[(developerId, pipeId)]``: the sources registered for a pipe,
      with the number of controls at each, so a two-segment address finds
      its sources without a walk;
    - ``_by_owner[owner]``: every control of one owner (``=user/<uid>``,
      ``=team/<tid>`` or ``=org/<oid>``: the kind keeps the OSS ``local``
      user, team and org apart), so an owner-scoped lookup never walks the
      registry.

    ALB seam 2: callers outside the registry use ``get`` / ``remove`` /
    ``for_owner`` (and the counted resolver probes below), never an
    iteration over every control.

    ``probes`` counts the index entries the resolver touched: the
    instrumentation behind the O(caller's teams) guarantee.
    """

    def __init__(self, controls: Optional[Dict[str, TaskControl]] = None) -> None:
        """
        Build an empty registry, or one holding ``controls``.

        Args:
            controls: Initial ``key -> control`` entries, registered one by one.
        """
        self._by_key: Dict[str, TaskControl] = {}
        self._by_index: Dict[str, List[TaskControl]] = {}
        self._sources: Dict[Tuple[str, str], Dict[str, int]] = {}
        self._by_owner: Dict[str, Dict[str, TaskControl]] = {}
        self._by_deployment: Dict[DeploymentRef, Dict[str, TaskControl]] = {}
        self.probes = 0
        for key, control in (controls or {}).items():
            self[key] = control

    # ==== Mapping =================================================================

    def __getitem__(self, key: str) -> TaskControl:
        """The control registered under ``key``."""
        return self._by_key[key]

    def __iter__(self):
        """The registered keys."""
        return iter(self._by_key)

    def __len__(self) -> int:
        """The number of registered controls."""
        return len(self._by_key)

    def __setitem__(self, key: str, control: TaskControl) -> None:
        """
        THE register path: the control id, the name index, the owner index and the source index.

        A control already under ``key`` is forgotten first, so a replacement
        never leaves its predecessor in an index.
        """
        # Step 1: a predecessor under the key leaves every index
        if key in self._by_key:
            del self[key]

        # Step 2: the control id, the name index, the owner index and the
        # pipe's sources
        self._by_key[key] = control
        self._by_index.setdefault(control.index_key, []).append(control)
        sources = self._sources.setdefault((control.developer_id, control.project_id or ''), {})
        sources[control.source or ''] = sources.get(control.source or '', 0) + 1
        self._by_owner.setdefault(control.owner, {})[key] = control
        if control.deployment is not None:
            self._by_deployment.setdefault(control.deployment, {})[key] = control

    def __delitem__(self, key: str) -> None:
        """THE forget path: out of the key, the owner index and the source index."""
        # Step 1: the exact key
        control = self._by_key.pop(key)
        if control.deployment is not None:
            through = self._by_deployment.get(control.deployment, {})
            through.pop(key, None)
            if not through:
                self._by_deployment.pop(control.deployment, None)

        # Step 2: the name index entry, by identity
        index = control.index_key
        under = [c for c in self._by_index.get(index, []) if c is not control]
        if under:
            self._by_index[index] = under
        else:
            self._by_index.pop(index, None)

        # Step 3: the pipe's source count
        pipe = (control.developer_id, control.project_id or '')
        sources = self._sources.get(pipe, {})
        source = control.source or ''
        if sources.get(source, 0) > 1:
            sources[source] -= 1
        else:
            sources.pop(source, None)
            if not sources:
                self._sources.pop(pipe, None)

        # Step 4: the owner index
        owned = self._by_owner.get(control.owner, {})
        owned.pop(key, None)
        if not owned:
            self._by_owner.pop(control.owner, None)

    # ==== Interface (ALB seam 2) =================================================

    def for_deployment(self, deployment: DeploymentRef) -> List[TaskControl]:
        """
        The controls that resolved through ``deployment`` (the kill switch's targets, plan 7.2).

        Args:
            deployment: The deployment a publisher disabled or removed.

        Returns:
            Those controls, a snapshot; never a walk of the registry.
        """
        return list(self._by_deployment.get(deployment, {}).values())

    def deployments(self) -> List[DeploymentRef]:
        """
        Every deployment some registered control resolved through (the gap re-check's list).

        Returns:
            Those deployments, a snapshot of the deployment index's keys.
        """
        return list(self._by_deployment)

    def scopes(self) -> Set[Scope]:
        """
        Every team and org some registered control's run belongs to (``control_scopes``): the gap re-check's list.

        A walk of the registry, as :meth:`for_scope` is: it runs once per server bus gap, and an index kept for it
        would cost every register and forget.

        Returns:
            Those scopes, a snapshot.
        """
        held: Set[Scope] = set()
        for control in list(self._by_key.values()):
            held |= control_scopes(control)
        return held

    def for_scope(self, scope: Scope) -> List[TaskControl]:
        """
        The controls whose run belongs to a team or an org (``control_scopes``): a deletion's targets.

        The one walk of the registry: a team or an org is deleted once in its
        life, and an index kept for it would cost every register and forget.

        Args:
            scope: ``(SCOPE_TEAM, <org id>, <team id>)`` or ``(SCOPE_ORG, <org id>, '')``.

        Returns:
            Those controls, a snapshot.
        """
        return [control for control in self._by_key.values() if scope in control_scopes(control)]

    def remove(self, key: str) -> Optional[TaskControl]:
        """Forget the control under ``key``; returns it, or None when none was registered."""
        if key not in self._by_key:
            return None
        control = self._by_key[key]
        del self[key]
        return control

    def for_owner(self, owner: str) -> List[TaskControl]:
        """Every control one owner (``=user/<uid>``, ``=team/<tid>`` or ``=org/<oid>``) holds, in registration order."""
        self.probes += 1
        return list(self._by_owner.get(owner, {}).values())

    # ==== Resolver lookups (counted) ==============================================

    def lookup(self, index_key: str) -> List[TaskControl]:
        """
        One name-index probe: the caller's controls under ``index_key``.

        Args:
            index_key: ``control_key(rung, ownerId, address, callerId, version)``.

        Returns:
            Those controls, the most recently touched first (plan 3.2: when
            several live ``spec`` controls share the address, the most
            recently touched one answers); empty when none.
        """
        self.probes += 1
        return sorted(self._by_index.get(index_key, ()), key=lambda c: c.last_activity, reverse=True)

    def sources_of(self, developer_id: str, pipe_id: str) -> List[str]:
        """One source-index probe: the sources registered for a pipe, sorted."""
        self.probes += 1
        return sorted(self._sources.get((developer_id, pipe_id), {}))


# =============================================================================
# RESOLUTION SHAPES (plan 3.2)
# =============================================================================


#: What owns a run on each rung (plan 8.3): its run kind and the owner kinds that fit.
_RUNG_OWNERS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    'spec': ('dev', ('user',)),
    'me': ('deploy', ('user',)),
    'team': ('deploy', ('team',)),
    'org': ('deploy', ('org',)),
    'public': ('deploy', ('user', 'org')),
}


@dataclass(frozen=True)
class RungPlan:
    """
    The rungs one target walks (plan 3.2).

    Attributes:
        rungs: The rungs, in the fixed order (``spec``, ``me``, ``team``,
            ``org``, ``public``): all of them for a bare address, one for a
            rooted one.
        teams: The team ids ``@team`` probes, in order: the caller's team
            order (a scoped key's frozen team), or the one team a team root
            names; empty when ``team`` is not walked.
        root: The root as the server writes it (``@me``, ``@Development``,
            ``=team/<tid>``); ``''`` for the ladder. A refusal names it.
    """

    rungs: Tuple[str, ...]
    teams: Tuple[str, ...] = ()
    root: str = ''

    @property
    def published(self) -> Tuple[str, ...]:
        """The plan's published rungs, the ones a publication can answer (every rung but ``@spec``)."""
        return tuple(rung for rung in self.rungs if rung != 'spec')


def _rungs_after(plan: RungPlan, rung: str, team_id: str) -> RungPlan:
    """
    The part of ``plan`` a walk reaches after one rung slot: on ``@team``, the teams after ``team_id`` first.

    Args:
        plan: The rungs (and teams) being walked.
        rung: The slot's rung.
        team_id: On ``@team``, the slot's team; ignored on every other rung.

    Returns:
        The rungs after the slot, in the plan's order, under the plan's root; no rungs when it was the last.
    """
    # Step 1: the rungs after the slot's rung
    later = plan.rungs[plan.rungs.index(rung) + 1 :] if rung in plan.rungs else ()

    # Step 2: on @team, the plan's teams after the slot's team come before the later rungs
    if rung == 'team' and team_id in plan.teams:
        teams = plan.teams[plan.teams.index(team_id) + 1 :]
        if teams:
            return RungPlan(('team',) + later, teams, plan.root)
    return RungPlan(later, plan.teams if 'team' in later else (), plan.root)


class _DefaultUnread(Exception):
    """
    A walk reached a rung whose default source it has not read yet (``TaskServer._walk_by_default``).

    ``TaskServer._walk_rungs`` raises it before any control of that rung is checked or chosen, so the
    caller reads the rung's publication and walks again. It never leaves the resolver.

    Attributes:
        slot: ``(rung, team id)``: the team's id on ``@team``, ``''`` on every other rung.
    """

    def __init__(self, slot: Tuple[str, str]) -> None:
        """
        Name the rung whose default source is unread.

        Args:
            slot: ``(rung, team id)``: the team's id on ``@team``, ``''`` on every other rung.
        """
        super().__init__(slot)
        self.slot = slot


# The most published versions whose default source the process remembers (``TaskServer._published_default``).
# A version's artifact never changes once published, so an entry is never invalidated; the bound keeps the
# memory flat however many versions the process serves, the least recently used leaving first
DEFAULT_SOURCE_CACHE_SIZE = 256

# The default source of each published version read so far, keyed ``(org id, project id, version)``: None
# where the artifact names no default. A read that failed is never put here
_default_sources: 'OrderedDict[Tuple[str, str, int], Optional[str]]' = OrderedDict()


@dataclass
class _BareNameReads:
    """
    What one request read to learn what a bare name means on each rung, shared by every walk of the request.

    An attach walks twice (live runs, then registered ones) and a held rung is read again among its
    published version's runs (``TaskServer._candidates``): each reuses the publications and defaults the
    first walk read, so one request reads the publish rows once.

    Attributes:
        pins: The plan's serving publications, once read; None until a walk needs them.
        defaults: The default source of each rung read so far, keyed ``(rung, team id or '')``.
        later_teams: The publications of teams after the first publishing one that a walk stopped at:
            ``pins`` holds one ``@team`` publication (``resolve_pins``), and such a team's runs are
            read by its own.
    """

    pins: Optional[Tuple[Pin, ...]] = None
    defaults: Dict[Tuple[str, str], Optional[str]] = field(default_factory=dict)
    later_teams: Tuple[Pin, ...] = ()


class Resolution(NamedTuple):
    """
    What ``resolve_target`` found.

    Attributes:
        target: The parsed target.
        control: The control that answers; ``None`` only for a ``read`` a
            publication answers.
        pin: The publication that answered a ``read``, or that a ``start``
            started its control from; ``None`` when a registered control answered.
        started: True when this call started the control from the publication.
        artifact: The pinned artifact a ``read`` decided on (the spec the
            answering publication serves, loaded server-side); ``None``
            otherwise.
    """

    target: Target
    control: Optional[TaskControl]
    pin: Optional[Pin]
    started: bool
    artifact: Optional[Dict[str, Any]] = None


# The refusals that say a run ended and nothing more (``_says_run_ended``)
_RUN_ENDED_CODES = frozenset(
    {TaskError.ENGINE_UNAVAILABLE, TaskError.NOT_REGISTERED, TaskError.STOPPED, TaskError.COMPLETED}
    | {TaskError.ENGINE_START_FAILED}
)


def _says_run_ended(error: RuntimeError) -> bool:
    """Whether a refusal says only that the run ended or left its engine (an engine stopped early raises a bare one)."""
    if isinstance(error, TaskError):
        reason = getattr(error, 'reason', None)
        return error.code in _RUN_ENDED_CODES and reason in (None, 'superseded', 'stopping')
    return type(error) is RuntimeError


class CopyAsItIs(NamedTuple):
    """
    A run as a call by name found it (``TaskServer.copy_as_it_is``).

    Attributes:
        label: The copy as the server log names it (``copy_label``).
        pipeline: Its pipeline, the object itself: every move and every restart of a run gives it a new one.
    """

    label: str
    pipeline: Dict[str, Any]


class LeftCopy(NamedTuple):
    """
    A copy a call by name had chosen and could not use, so the call looks again.

    Made by ``TaskServer.copy_withdrawn`` and ``copy_moved``, and by the resolver for a version without the source.

    Attributes:
        copy: The copy as the server log names it (``@me v2``, ``@team team-1 v1``).
        why: Why it was left.
        rung: Its rung, when it was left while the call moved the run (its rung published another version or
            nothing, or the run ended): a call that names its rung or its version looks again too, on that rung,
            and for that version. Else ''.
        team: That rung's team, on ``team``.
    """

    copy: str
    why: str
    rung: str = ''
    team: str = ''


def _engine_failure(error: BaseException, engine: Optional[TaskEngine]) -> bool:
    """
    Whether a start's error is its engine failing to start, so every call waiting on that start gets it.

    Not a start that was cancelled, stopped or lost to an unpublish, and not a refusal of the one caller.
    """
    if not isinstance(error, Exception) or isinstance(error, TaskPermissionDenied):
        return False
    if isinstance(error, TaskError) and error.code in (TaskError.ENGINE_START_FAILED, TaskError.COMPLETED):
        # It never confirmed running, or it ended cleanly before it could serve a request
        return True
    return engine is not None and engine.state is EngineState.FAILED


def _own_copy(error: Exception) -> Exception:
    """The same failure as an exception of its own: each waiting call raises, and may add to, a separate one."""
    if type(error) is TaskError:
        return TaskError(error.code, str(error), **{k: v for k, v in vars(error).items() if k != 'code'})
    try:
        return copy.copy(error)
    except Exception:
        # An exception that cannot be built from its arguments again
        return TaskError(TaskError.ENGINE_START_FAILED, str(error))


# How long one identity push (``apaext_account``) may take to reach its
# client. The refreshes of a connection run in turn, so a client that stopped
# reading its socket would otherwise hold back every later refresh of that
# connection, a revocation included.
IDENTITY_PUSH_SEND_TIMEOUT = 1.0

# How long one connection may take to take one broadcast event (R220). A
# broadcast reaches its connections in turn, and a task-lifecycle one holds the
# control's lifecycle lock while it does: a client that stopped reading its
# socket would otherwise hold back the next connection, the control's next
# lifecycle event, and a removal (the ttl pass stops controls one at a time).
# A connection that misses it loses that event; its own transport handles a
# dead peer.
CONST_EVENT_SEND_TIMEOUT = 5.0

# The ``reason`` of the ``apaevt_task`` end a control's listeners get when a
# restart moves it off its engine: its run ended because it was restarted, and
# its next request starts or joins the engine of its new spec. The same word an
# engine stops with when a restart lets it go.
CONST_MOVED_END_REASON = 'restart'

# How long after a re-check after a bus gap could not read a held version's history it is read again (seconds).
# Until it is read, the runs of that version here take new requests, as they did before the gap.
CONST_VERSION_RECHECK_RETRY = 30.0

# How long a re-check waits for one version's history (seconds). A request on that version waits for the read
# (``wait_version_read``); a read that has not answered by then counts as one that could not be read.
CONST_VERSION_READ_TIMEOUT = 10.0


class TaskServer(DAPBase):
    """
    Central task management server orchestrating computational task lifecycles.

    This server acts as the primary coordination point for a distributed task
    execution system. It manages task creation, client connections, security,
    monitoring, and resource cleanup. The server supports multiple concurrent
    clients and tasks with full isolation and debugging capabilities.

    Key Features:
    - Multi-tenant task management with API key-based security
    - Real-time event broadcasting to subscribed monitors
    - Automatic resource cleanup and memory management
    - Comprehensive metrics and status reporting
    - Support for both interactive debugging and batch execution
    - WebSocket-based DAP communication with multiple concurrent clients

    Task Management:
    - Task registry with secure lookup and access control
    - Lifecycle management (create, start, stop, cleanup)
    - Connection tracking and client session management
    - Event distribution to interested monitors
    - Performance metrics and usage tracking

    Security Model:
    - Every task lookup runs with the request's account (owner-scoped,
      permission-checked); nothing is reachable by bearer token
    - Connection tracking for audit and security monitoring
    - Secure task lookup with ownership validation

    Resource Management:
    - Automatic cleanup of completed tasks after grace period
    - Memory usage optimization through timely resource deallocation
    - Connection limit tracking and management
    - Performance metrics for capacity planning

    Attributes:
        _connections: Registry of active DAP client connections
        _task_control: Registry of the controls (the callers' views of runs)
        _engines: The engine pool (``EngineRegistry``): running engines by
            content key, with the per-key start lock inside
        _engine_unavailable: Controls whose engine an operator stopped, told once
        _engine_ids: The engine ids this server hands out, one per engine launch (the middle
            segment of every wire traceId, plan 7.4)
        _engine_restarts: Automatic listener-engine restarts per engine key (rolling hour)
        _restart_tasks: Pending automatic listener-engine restarts
        _release_tasks: Background work cancelled at shutdown: IGlobal releases
            (``TaskEngine.release_globals``) still on their way to an engine,
            and hold bookkeeping (``_in_background``)
        _default_keyring: The keyring this server registered when none was
            (the OSS ``credentials.json``), or None
        _scope_revoked: Teams and orgs whose runs a deletion released, by
            the time of the release (the kill switch of a deletion)
        _bus_loop / _bus_unsubscribes: The loop and the subscriptions of
            ``subscribe_server_bus`` (releases other processes publish)
        _connection_id: Monotonic counter for connection identification
        _server: Reference to parent web server for statistics
    """

    # The keyring this server registered (the OSS file), so its stop removes
    # that one and never an extension's. A class default rather than an __init__ assignment, so a server built
    # without __init__ reads None
    _default_keyring: Optional['KeyringBackend'] = None

    # read_outbound_setting(); each task reads the same two variables from its own environment. None when unset,
    # and on a
    # server built without __init__, for the same reason
    _outbound: Optional[Outbound] = None

    # Teams and orgs whose runs were released for a deletion, by
    # ``Scope`` (a team always with its org), at the monotonic time of the release:
    # the scope's counterpart of _deployment_revoked, read by _revoked_after.
    # Empty and read-only as a class default, for the same reason as above;
    # _release_scope_holds replaces it with a new mapping, never edits it
    _scope_revoked: Mapping[Scope, float] = MappingProxyType({})

    # Versions deleted from the registry, by org, pipeline and number: a run of one takes no new request
    # (refuse_deleted). A number is never used again, so a mark stays true. Replaced, never edited, as above
    _versions_deleted: FrozenSet[Tuple[str, str, int]] = frozenset()
    # When the bus last came back from a gap (monotonic): a start that began before it may be of a version whose
    # delete this process never heard of
    _versions_gap_at: float = 0.0
    # Versions held here whose history could not be read by a re-check after a gap, and the timer that reads
    # them again (CONST_VERSION_RECHECK_RETRY): until then their runs here take new requests, as before the gap
    _versions_unread: FrozenSet[Tuple[str, str, int]] = frozenset()
    _versions_retry: Optional[asyncio.TimerHandle] = None
    # Versions whose history a re-check is reading now, each with the event set once it is read (or could not be):
    # a new request on one of them waits for it (wait_version_read). Replaced, never edited, as above
    _versions_reading: Mapping[Tuple[str, str, int], asyncio.Event] = MappingProxyType({})

    # This process's id on the server bus, carried in each envelope it sends
    # so its own subscription skips it: minted on first use, one
    # per server. A class default for the same reason
    _bus_sender: Optional[str] = None
    # Guards that first use: a release publishes from a worker thread
    _bus_sender_lock = threading.Lock()

    # The loop subscribe_server_bus() ran on, where a message from another
    # process is applied, and the calls that end its subscriptions
    _bus_loop: Optional[asyncio.AbstractEventLoop] = None
    _bus_unsubscribes: Tuple[Callable[[], None], ...] = ()
    # Whether a team-and-org re-check after a bus gap is under way: the team and the org topics report the same gap,
    # and one re-check answers both; a gap during a pass asks for one more (_scope_recheck_again)
    _scope_recheck_running: bool = False
    _scope_recheck_again: bool = False

    # Cuts the TTL monitor's sleep short when an idle deadline earlier than
    # every scheduled one is pushed (_schedule_control, _schedule_engine).
    # Made by _monitor_ttl when it starts; None while no monitor runs, which
    # is also what a server built without __init__ reads
    _ttl_wake: Optional[asyncio.Event] = None

    def __init__(self, server: WebServer, **kwargs) -> None:
        """
        Initialize the TaskServer with connection management and cleanup systems.

        Sets up the central task management system including connection registries,
        task control structures, metrics tracking, and background cleanup processes.
        Establishes the foundation for secure multi-tenant task orchestration.

        Args:
            server (WebServer): Reference to the parent web server for statistics
                              and integration with the broader application framework
            **kwargs: Additional arguments passed to parent DAPBase constructor
                     for debugging and protocol configuration

        Initialization Process:
        1. Initialize connection and task registries
        2. Set up connection ID generation
        3. Initialize performance metrics tracking
        4. Start background task cleanup process
        5. Configure DAP base class for protocol handling
        """
        # Initialize registries for connection and task management
        self._task_control = ControlRegistry()  # Control registry: control id, with the name index inside
        self._engines = EngineRegistry()  # Engine pool: content key -> engine, start lock inside
        # Every engine whose stop began and has not ended: mid-stop (out of the pool already), or left running by a
        # stop that gave up, its key kept or taken by a newer engine. Kept here until a stop ends it, so a revoked
        # connection it was handed still reaches it (_stop_engine_now, connection_changed)
        self._engines_stopping: Set[TaskEngine] = set()
        self._engine_unavailable: Dict[str, Tuple[str, str]] = {}  # Control key -> (engineKey, reason)
        # Open pipes an unpublish or a deletion cut: (control key, slot, opener, traceId) -> (when, what it is told).
        # A slot is numbered per engine, so a run a restart moved may have two pipes on one slot
        self._cut_pipes: OrderedDict[Tuple[str, Any, Tuple[str, str, str], str], Tuple[float, TaskError]] = (
            OrderedDict()
        )
        # Which control each live request tree belongs to, by wire traceId (plan 7.5)
        self.trace_owners = TraceOwners()
        # Deployments whose holds were released (disabled/removed), by the monotonic
        # time of the release: a control registered through a deployment that was
        # revoked after its state was read, or still holding one that was revoked
        # later, is unavailable (plan 7.2, the kill switch has no back door)
        self._deployment_revoked: Dict[DeploymentRef, float] = {}
        self._engine_ids = itertools.count(1)  # Engine ids handed to engine launches
        self._node_id = node_id()  # Taken once at startup: the first segment of every wire traceId (plan 7.4, P31)
        self._engine_restarts: Dict[str, Deque[float]] = {}  # Engine key -> automatic restart times, last hour
        self._restart_tasks: Set[asyncio.Task] = set()  # Pending automatic listener restarts
        self._release_tasks: Set[asyncio.Task] = set()  # Background work: IGlobal releases, hold bookkeeping
        self._ttl_stops: Set[asyncio.Task] = set()  # TTL stops still running (_ttl_stop)
        self._connections: Dict[int, TaskConn] = {}  # Active client connections
        self._connection_id = 0  # Monotonic connection identifier generator
        self._unauthed_by_ip: Dict[str, int] = {}  # Count of unauthenticated connections per client IP

        # Idle expiry (plan 7.1, 7.2): lazy-deletion min-heaps of
        # (deadline, generation, key|engine). A stored deadline is never later
        # than the real one, so a pass pops only what may be due and re-pushes
        # what was active since it was scheduled. Generations are unique, so
        # ties never compare the third member, and an entry whose generation
        # no longer matches its control or engine is stale and dropped.
        self._control_expiry: List[Tuple[float, int, str]] = []
        self._engine_expiry: List[Tuple[float, int, TaskEngine]] = []
        self._expiry_gen = 0

        # Global port allocation tracking
        self._allocated_ports: List[int] = []

        # Ports the operating system refuses to bind — Windows exclusion ranges,
        # POSIX privileged ports. Re-probing them cannot change the answer while
        # this process lives, so the verdict is kept. Ports merely held by
        # another socket are deliberately not remembered: that owner can exit.
        self._reserved_ports: Set[int] = set()

        # Shared store instance (lazy-loaded via property)

        # Start background tasks that must be cancelled on shutdown.
        self._bg_tasks: List[asyncio.Task] = [
            # Cleanup for completed tasks
            asyncio.create_task(self._cleanup_tasks()),
            # TTL monitoring
            asyncio.create_task(self._monitor_ttl()),
        ]

        # Store reference to parent server for statistics integration
        self._server = server
        self._config = server.config
        self._hear_web_server_stop()

        # The runtime every TaskEngine of this process starts with (see launcher()); its
        # one-time work (docker: info and the startup sweep) runs now, before the first task
        self._launcher: Optional[Launcher] = None
        self._bg_tasks.append(asyncio.create_task(self._prepare_launcher()))

        # Initialize DAP base class with server identification
        super().__init__('SERVER', **kwargs)

    def launcher(self) -> Launcher:
        """
        The launcher every Task of this process starts with.

        Built once from ``server.config['runtime']`` (``--runtime`` on
        ``eaas.py``), so a runtime's one-time work happens once per process
        and the state of one run lives in its ``Launch``. A config without a
        runtime gets spawn.

        Returns:
            Launcher: The shared launcher.
        """
        if self._launcher is None:
            self._launcher = create_launcher(self._config.get('runtime') or '', self)
        return self._launcher

    async def _prepare_launcher(self) -> None:
        """
        Run the launcher's one-time preparation at startup.

        A failure (no docker daemon) is logged here and raised again by each
        task start, which retries it.
        """
        try:
            await self.launcher().prepare()
        except Exception as e:
            runtime = self._launcher.name if self._launcher else self._config.get('runtime')
            warning(f'Task runtime {runtime!r} is not ready: {e}')

    @property
    def store(self) -> Store:
        """
        Shared Store instance for all tasks and connections.

        Lazy initialization ensures Store is only created when first accessed.
        All TaskCommands and Task instances share this single Store instance
        for consistent data access and reduced resource usage.

        Returns:
            Store: The shared store instance
        """
        # The process-wide singleton — TaskServer no longer owns a private
        # instance, so server code and Store.file_store(ctx) call sites can
        # never diverge onto different stores.
        return Store.instance()

    async def _cleanup_tasks(self) -> None:
        """
        Background process for automatic cleanup of completed tasks.

        This coroutine runs continuously to prevent memory leaks by automatically
        removing completed tasks after a grace period. The grace period allows
        clients to retrieve final status and results before cleanup occurs.

        Cleanup Policy:
        - Completed tasks are retained for 5 minutes after completion
        - Cleanup scan runs every 1 minute to balance responsiveness and overhead
        - Only tasks with completed status are candidates for removal
        - Cleanup failures are logged but don't terminate the cleanup process

        Resource Management:
        - Prevents unbounded memory growth from accumulated completed tasks
        - Maintains task availability for status queries after completion
        - Ensures proper resource deallocation including task-specific cleanup
        - Handles cleanup errors gracefully to maintain system stability

        This method runs as a background async task throughout server lifetime.
        """
        # Continuous cleanup loop - runs for server lifetime
        while True:
            current_time = time.time()

            try:
                # Create snapshot of task tokens to avoid modification during iteration
                task_keys = list(self._task_control.keys())

                # Examine each task for cleanup eligibility
                for task_key in task_keys:
                    control = self._task_control.get(task_key)
                    if not control:
                        continue  # Task may have been removed by another process

                    # A control that only finishes requests on an engine that
                    # ended (an operator's stop, a crash, a run that completed)
                    # lets go of it: its end ended those requests, and no
                    # request of the control's may come to settle the drain.
                    # Only the drained engine's hold goes; the control stays
                    if control.draining:
                        await self.settle_drains(control)

                    # Skip tasks that are still running, and dormant controls:
                    # their engine stopped on its inactivity timer or crashed
                    # after it confirmed running, and the control lives on
                    # until its own ttl (plan 7.2)
                    if not control.task.is_task_complete() or control.dormant:
                        continue

                    # Check if sufficient time has passed since completion
                    task_status = control.task.get_status()
                    if task_status.endTime + CONST_CLEANUP_DELAY_TIME < current_time:
                        # Remove the expired completed task
                        await self.remove_task(control.key)

                # An engine that finished with nobody holding it leaves the pool
                for engine in list(self._engines.values()):
                    if not engine.holds and engine.is_task_complete():
                        self._engines.unregister(engine)

                # An engine left running that has ended by itself since is let go of, not kept until a revocation
                self._stopping_engines()

            except Exception as e:
                # Log cleanup errors but continue operation to maintain system stability
                self.debug_message(f'Error during task cleanup cycle: {e}')

            # Wait before next cleanup cycle
            await asyncio.sleep(CONST_CLEANUP_SLEEP_TIME)

    async def _monitor_ttl(self) -> None:
        """
        Background process enforcing idle ttls on controls and on engines.

        Idle time is per CONTROL (plan 7.1): a request through one control
        never keeps another alive, so on a shared engine kept busy by one
        holder every other holder still expires on its own ttl. A pass runs
        at the earliest deadline in the two expiry heaps, at most
        ``CONST_TTL_CHECK`` seconds after the last one and at least
        ``CONST_TTL_MIN_SLEEP`` after it; scheduling a deadline earlier than
        every other one wakes the monitor early (``_ttl_wake``). Each pass
        (see ``_ttl_cycle``):

        - releases every control whose own idle time reached its ttl
          (``stop_task(key, reason='ttl')``): the engine keeps serving the
          other holders, and stops at once when that was its last hold; a
          control with ttl 0 never expires by idle;
        - stops every engine whose own inactivity reached
          ``CONST_ENGINE_IDLE_TTL`` (plan 7.2), even while controls hold it:
          they stay, dormant, and their next request starts the engine again
          (``ensure_engine``). An engine with a hold that does not age (a
          ttl-0 holder, a deploy-rail run: ``TaskEngine.ages``) does not age.
          A hold that only finishes requests opened before its control's
          spec moved ages whatever the control's ttl, and goes with the stop
          (``settle_drains``).

        Each stop runs as its own task (``_ttl_stop``), so a stop that does not
        end holds no other check.

        This method runs as a background async task throughout server lifetime;
        the server's shutdown cancels it, in its sleep or in a pass.
        """
        # The wake-up the schedule helpers set for an earlier deadline, made on
        # the loop this monitor runs on. The census line keeps its own pace,
        # once per CONST_TTL_CHECK, however often deadlines bring a pass
        self._ttl_wake = asyncio.Event()
        census_due = 0.0

        while True:
            try:
                # Step 1: sleep until the earliest scheduled deadline. A stale
                # entry is never later than its real deadline, so waking at it
                # is never late; a pass that finds it early re-pushes it. At
                # most CONST_TTL_CHECK, and at least CONST_TTL_MIN_SLEEP, so a
                # deadline already due (an early timer, a sub-second ttl
                # re-armed every pass) cannot spin the loop. The wake-up is
                # cleared before the heads are read, with no await between, so
                # no push after the read goes unseen
                self._ttl_wake.clear()
                heads = [heap[0][0] for heap in (self._control_expiry, self._engine_expiry) if heap]
                delay = min([CONST_TTL_CHECK] + [head - time.monotonic() for head in heads])
                delay = max(delay, CONST_TTL_MIN_SLEEP)

                # Step 2: the sleep, cut short when an earlier deadline is
                # scheduled meanwhile. Both waits are cancelled either way, a
                # shutdown's cancellation included; a sleep that failed raises
                sleep = asyncio.create_task(asyncio.sleep(delay))
                wake = asyncio.create_task(self._ttl_wake.wait())
                try:
                    await asyncio.wait({sleep, wake}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    sleep.cancel()
                    wake.cancel()
                if sleep.done() and not sleep.cancelled():
                    sleep.result()

                # Step 3: the pass releases and stops what is due
                await self._ttl_cycle()

                # Step 4: the census line, at its own pace
                now = time.monotonic()
                if now >= census_due:
                    census_due = now + CONST_TTL_CHECK
                    self._debug_task_census()

            except Exception as e:
                # Log errors but continue operation to maintain system stability
                self.debug_message(f'Error during TTL monitoring cycle: {e}')

    def _next_expiry_gen(self) -> int:
        """Hand out the next idle-expiry generation (unique, increasing)."""
        self._expiry_gen += 1
        return self._expiry_gen

    def _schedule_control(self, control: TaskControl) -> None:
        """
        Schedule a control's idle expiry: O(log n), once per registration.

        Activity afterwards only moves ``control.last_activity``; the pass
        that pops this entry re-pushes it at the later deadline. A control
        with ttl 0 is never scheduled: it does not expire by idle.

        Args:
            control: The registered control.
        """
        if not control.ttl:
            return
        control.expiry_gen = self._next_expiry_gen()
        heapq.heappush(self._control_expiry, (control.last_activity + control.ttl, control.expiry_gen, control.key))

        # A deadline earlier than every one the heap held may come before the
        # monitor's sleep ends: wake it to sleep to this one instead. Activity
        # only moves deadlines later, so it never needs a wake-up
        if self._ttl_wake is not None and self._control_expiry[0][1] == control.expiry_gen:
            self._ttl_wake.set()

    def _schedule_engine(self, engine: TaskEngine) -> None:
        """
        Schedule a running engine's inactivity stop: O(log n), once per start.

        Activity afterwards only moves the engine's idle clock; the pass that
        pops this entry re-pushes it at the later deadline. A new generation
        makes any earlier entry of the engine stale.

        Args:
            engine: The engine being started.
        """
        engine._expiry_gen = self._next_expiry_gen()
        heapq.heappush(self._engine_expiry, (engine.idle_since + CONST_ENGINE_IDLE_TTL, engine._expiry_gen, engine))

        # The earliest deadline of the heap may come before the monitor's
        # sleep ends: wake it to sleep to this one instead
        if self._ttl_wake is not None and self._engine_expiry[0][1] == engine._expiry_gen:
            self._ttl_wake.set()

    async def _ttl_cycle(self, now: Optional[float] = None) -> int:
        """
        One TTL pass (see ``_monitor_ttl``): pops only the entries that are due.

        Per pass the cost is O(k log n) for the k entries whose stored
        deadline has passed, never a walk of the registry. A popped entry is
        stale (its control or engine is gone, replaced or rescheduled) and
        dropped; or re-pushed at its real deadline when there was activity
        since it was scheduled; or acted on.

        Args:
            now: Monotonic time of the pass (default: now).

        Returns:
            The number of heap entries the pass popped.
        """
        now = time.monotonic() if now is None else now
        popped = 0

        # Step 1: controls whose own idle time may have reached their ttl
        while self._control_expiry and self._control_expiry[0][0] <= now:
            _, gen, key = heapq.heappop(self._control_expiry)
            popped += 1

            # Stale: the control is gone, replaced under its key, or unbounded
            control = self._task_control.get(key)
            if control is None or control.expiry_gen != gen or not control.ttl or control.task is None:
                continue

            # Finished runs are the cleanup pass's; a dormant control (its
            # engine stopped on its inactivity timer or crashed after it
            # confirmed running) still ages on its ttl
            if control.task.is_task_complete() and not control.dormant:
                continue

            # A request in flight through the control holds its idle clock:
            # a call longer than the ttl is never expired mid-flight. So does
            # a start of its engine that has not settled (a request waiting
            # in the start gate, or an engine not yet confirmed running): a
            # start longer than the ttl never loses the caller its run.
            # Looked at again one ttl later; end_request, and a start's
            # caller once the engine runs, restart the clock. Never sooner
            # than the monitor's shortest sleep: a ttl below the clock's
            # float spacing would re-push it due at this pass, popped for ever
            if control.inflight or control.engine_state == 'starting':
                heapq.heappush(self._control_expiry, (now + max(control.ttl, CONST_TTL_MIN_SLEEP), gen, key))
                continue

            # Active since it was scheduled: back in at its real deadline, when that
            # lies after this pass (in floating point it can round to now)
            idle = control.idle_seconds(now)
            deadline = now - idle + control.ttl
            if deadline > now:
                heapq.heappush(self._control_expiry, (deadline, gen, key))
                continue

            # Its own idle time reached its ttl: release this hold only.
            # Reason 'ttl', so the run records as completed, never as cancelled
            self.debug_message(f'Task "{control.id}" exceeded TTL ({int(idle)}s >= {control.ttl}s), releasing...')
            await self._ttl_stop(self.stop_task(control.key, reason='ttl'))

        # Step 2: engines whose own inactivity reached the policy timer
        while self._engine_expiry and self._engine_expiry[0][0] <= now:
            _, gen, engine = heapq.heappop(self._engine_expiry)
            popped += 1

            # Stale: rescheduled, stopping or finished
            if engine._expiry_gen != gen or not engine.is_live:
                continue

            # A hold that does not age (a ttl-0 listener source, a scheduled
            # or run-now run inside its window) keeps it from aging: looked
            # at again one timer later, in case that holder has gone
            if not engine.ages:
                heapq.heappush(self._engine_expiry, (now + CONST_ENGINE_IDLE_TTL, gen, engine))
                continue

            # Work running on THIS engine keeps it running: a call longer than
            # the timer (a long write, a slow pipeline that sends no event) is
            # never cut off by an engine stop. That is a request the engine
            # has not answered yet, and a request in flight through a holder
            # whose spec runs here. A holder that only finishes requests here
            # (its spec moved) counts by its requests on the wire here alone:
            # never by one running on its new engine, nor by a pipe only
            # recorded as open. Looked at again one timer later; the
            # request's end restarts the engine's clock
            holders = (self._task_control.get(key) for key in engine.holds)
            if engine.requests_in_flight or any(
                holder is not None and holder.inflight and not holder.finishing_on(engine) for holder in holders
            ):
                heapq.heappush(self._engine_expiry, (now + CONST_ENGINE_IDLE_TTL, gen, engine))
                continue

            # Activity since it was scheduled: back in at its real deadline, when that
            # lies after this pass (in floating point it can round to now)
            idle = engine.idle_seconds(now)
            deadline = now - idle + CONST_ENGINE_IDLE_TTL
            if deadline > now:
                heapq.heappush(self._engine_expiry, (deadline, gen, engine))
                continue

            # Inactive for the whole timer: it stops, its holders stay. Their
            # next request starts it again under the same key (plan 7.2)
            self.debug_message(f'Engine "{engine.engine_key}" inactive for {int(idle)}s, stopping...')
            engine.dormant_reason = 'ttl'
            await self._ttl_stop(self._stop_engine_now(engine, 'ttl'))

            # A holder that only finished requests there (its spec moved
            # elsewhere) lets go now: the stop ended them, a pipe the engine
            # reaped idle included, and no request of its may come to settle it
            for key in sorted(engine.holds):
                holder = self._task_control.get(key)
                if holder is not None and holder.finishing_on(engine):
                    await self.settle_drains(holder)

        return popped

    async def _ttl_stop(self, stop: Awaitable[Any]) -> None:
        """
        Start one stop of a TTL pass as its own task, and go on once it has taken its first step.

        A stop whose runtime does not take its signals waits for its bound
        (``TaskEngine.stop_task``); the checks after it do not. Its first step
        marks the engine stopping, so step 2 of the same pass does not stop as
        inactive an engine whose last control step 1 released.

        Args:
            stop: The stop to run.
        """
        task = asyncio.ensure_future(stop)
        self._ttl_stops.add(task)
        task.add_done_callback(self._ttl_stops.discard)
        await asyncio.wait({task}, timeout=0)

    def _hear_web_server_stop(self) -> None:
        """
        Let a call waiting for an engine's end go the moment the web server begins to stop (:meth:`_is_stopping`).

        A signal handler or another thread may begin that stop: the news reaches each wait through its own event loop.
        """
        exit_listeners = getattr(getattr(self._server, 'server', None), 'exit_listeners', None)
        if isinstance(exit_listeners, list):
            exit_listeners.append(functools.partial(END_WAITS.wake, from_outside=True))

    def _is_stopping(self) -> bool:
        """True once the server stop has begun (restart seal set, or uvicorn exiting before lifespan shutdown)."""
        if getattr(self, '_restarts_stopped', False):
            return True
        web_server = getattr(self, '_server', None)
        uvicorn_server = getattr(web_server, 'server', None)
        return (
            getattr(uvicorn_server, 'should_exit', False) is True
            or getattr(uvicorn_server, 'force_exit', False) is True
        )

    def stop_listener_restarts(self) -> None:
        """
        Schedule no more automatic listener restarts, and cancel the pending ones (the stop begins).

        A restart that landed after the stop's seal took its snapshot would
        open a run-log writer no seal covers: its unsealed tail would be
        swept at the next start. Called before every seal of a stop.
        """
        self._restarts_stopped = True
        # A call waiting for an engine's end is let go now (_is_stopping)
        END_WAITS.wake()
        for task in list(getattr(self, '_restart_tasks', ())):
            if not task.done():
                task.cancel()

    async def shutdown(self, seal_deadline: Optional[float] = None) -> None:
        """
        Complete the live runs' recordings, cancel all background tasks (pending listener restarts, IGlobal releases and TTL stops included), then stop the egress service.

        Args:
            seal_deadline: The loop time by which the recordings must be done,
                shared with an earlier seal of the same stop (the lifespan
                hook's); None gives the seal its own bound.
        """
        # No restart may open a writer behind the seal
        self.stop_listener_restarts()
        # First, while the store is still served: a run in flight keeps its
        # recording when the server is stopped properly (bounded; see
        # end_live_runs). A failure here never stops the shutdown
        try:
            await end_live_runs(deadline=seal_deadline)
        except Exception as e:
            debug(f'Run-log close at shutdown failed: {e}')
        # Releases another process publishes no longer reach a server that is
        # stopping: none starts behind the cancellation below
        self.unsubscribe_server_bus()
        bg_tasks = (
            getattr(self, '_bg_tasks', [])
            + list(getattr(self, '_restart_tasks', ()))
            + list(getattr(self, '_release_tasks', ()))
            + list(getattr(self, '_ttl_stops', ()))
        )
        for task in bg_tasks:
            if not task.done():
                task.cancel()
        # Nor does a later read of a history a re-check after a gap could not read
        if self._versions_retry is not None:
            self._versions_retry.cancel()
            self._versions_retry = None
        await asyncio.gather(*bg_tasks, return_exceptions=True)
        await self._stop_doors()

    def release_unauthed_slot(self, ip: str) -> None:
        """
        Decrement the unauthenticated connection count for an IP.

        Called when a connection authenticates successfully (so its slot is freed
        for new unauthenticated connections from the same IP) or when an
        unauthenticated connection disconnects.
        """
        if not ip:
            return
        count = self._unauthed_by_ip.get(ip, 0)
        if count <= 1:
            self._unauthed_by_ip.pop(ip, None)
        else:
            self._unauthed_by_ip[ip] = count - 1

    def _next_connection_id(self) -> int:
        """
        Generate the next unique connection identifier for client tracking.

        Connection IDs are used throughout the system for logging, debugging,
        and correlation purposes. Each connection receives a unique monotonic
        identifier that persists throughout the connection lifetime.

        Returns:
            int: Unique monotonic connection identifier

        Design Notes:
        - IDs are never reused, even after connection termination
        - Monotonic sequence aids in debugging and audit trail analysis
        - Connection IDs start from 1 and increment indefinitely
        - Thread-safe through single-threaded async execution model
        """
        self._connection_id += 1
        return self._connection_id

    async def _dapbase_on_connected(self, conn: TaskConn) -> None:
        """
        Handle new WebSocket connection establishment and registration.

        This method is called when a new DAP client establishes a WebSocket
        connection to the server. It registers the connection for message
        routing and prepares it for task operations.

        Args:
            conn (TaskConn): The newly established WebSocket connection with
                           unified DAP command handling capabilities

        Registration Process:
        1. Extract unique connection identifier from connection instance
        2. Add connection to active connections registry
        3. Log connection establishment for monitoring and debugging
        4. Connection is now ready to receive and process DAP commands
        """
        # Extract the unique identifier for this connection
        connection_id = conn.get_connection_id()

        # Register the connection in the active connections registry
        self._connections[connection_id] = conn

        # Log successful connection establishment
        self.debug_message(f'New connection established: {connection_id}')
        debug(f'[CONN] connected: id={connection_id} ip={conn._client_ip}')

    async def _dapbase_on_disconnected(self, conn: TaskConn) -> None:
        """
        Handle WebSocket disconnection and perform comprehensive cleanup.

        This method manages the complete cleanup process when a DAP client
        disconnects from the server. It handles task detachment, connection
        registry cleanup. It terminates no task: every task is started by
        execute, which outlives its connection.

        Args:
            conn (TaskConn): The disconnected WebSocket connection requiring cleanup

        Cleanup Process:
        1. Remove connection from active connections registry
        2. Detach connection from all associated tasks
        3. Clean up monitoring subscriptions and event registrations
        4. Log disconnection for audit and debugging purposes

        A task keeps running when its client disconnects: every task is
        started by execute, which outlives its connection.
        """
        # Extract connection identifier for cleanup operations
        connection_id = conn.get_connection_id()
        debug(f'[CONN] disconnected: id={connection_id} authenticated={getattr(conn, "_authenticated", False)}')

        # Release any cProfile session owned by this connection
        if hasattr(conn, 'release_profiler'):
            conn.release_profiler()

        # Remove connection from active connections registry
        if connection_id in self._connections:
            del self._connections[connection_id]

        # If this connection never authenticated, release its unauthenticated slot
        if not getattr(conn, '_authenticated', False):
            self.release_unauthed_slot(getattr(conn, '_client_ip', ''))

        conn_user_id = getattr(getattr(conn, '_account_info', None), 'userId', None)

        # No dev-overlay cleanup: dev previews are LOCAL-FIRST — the
        # registration lives in preview pages and dies with them; the
        # server holds no per-connection dev state.

        await self.broadcast_server_event(
            EVENT_TYPE.DASHBOARD,
            {
                'event': 'apaevt_dashboard',
                'body': {
                    'action': 'connection_removed',
                    'timestamp': time.time(),
                    'connectionId': connection_id,
                    'clientName': getattr(conn, '_client_info', {}).get('name'),
                    'clientVersion': getattr(conn, '_client_info', {}).get('version'),
                },
            },
            user_id=conn_user_id,
        )

        # Close any open file store handles for this connection. The handle
        # registry is Store-wide (shared across all FileStore instances), so
        # this covers every store the connection ever constructed. A write
        # handle still open was never closed by its client, so it is
        # discarded: the file keeps its previous content, and an interrupted
        # upload never replaces it with the part sent so far.
        try:
            await self.store.close_all_handles(connection_id, discard=True)
        except Exception as e:
            self.debug_message(f'Error closing file handles for connection {connection_id}: {e}')

        # Log successful disconnection cleanup
        self.debug_message(f'Connection {connection_id} disconnected and cleaned up.')

    @staticmethod
    def _verify_control(control: TaskControl, account_info: AccountInfo, require: Optional[str]) -> TaskControl:
        """
        Run-scoped permission check, applied to EVERY resolution.

        A user-owned run grants its OWNER full access by identity — surviving
        an org switch (the owner is unchanged, the team is now foreign) — and
        nobody else; a team-owned run resolves through team membership;
        sys.admin and internal identities pass inside the resolver.

        ``task.monitor`` asks to SEE the run (its status, its pipeline, a
        subscription to its events), and seeing follows the one rule
        ``run_view`` decides for every surface: the caller their own run (an
        org run's caller included), the team view that team's runs, an org
        admin every run of the org. Every other permission asks to ACT and
        follows ``resolve_run_permissions``.

        Args:
            control: The candidate control.
            account_info: The request's account.
            require: The permission the request needs, or None for reachability only.

        Returns:
            ``control`` when the caller may reach it.

        Raises:
            TaskPermissionDenied: No access, or the required permission is
                missing (``TASK_PERMISSION_DENIED``, a ``PermissionError``).
        """
        perms = resolve_run_permissions(account_info, control)
        if require == 'task.monitor':
            if run_view(account_info, control) is None:
                if not perms:
                    raise TaskPermissionDenied('Access denied: no permissions for this task')
                raise TaskPermissionDenied(f'Permission {require!r} denied for this task')
            return control
        if not perms:
            raise TaskPermissionDenied('Access denied: no permissions for this task')
        if require and require not in perms:
            raise TaskPermissionDenied(f'Permission {require!r} denied for this task')
        return control

    def control_by_key(self, key: str) -> TaskControl:
        """
        Internal registry lookup by the control's own key (its id), with no caller check.

        For code that already holds a control's key (the engine reporting
        back, cleanup, the scheduler, the in-process dispatch) — never for a
        client-supplied value: a client's control id goes through
        ``control_by_id``, which re-checks the caller.

        Args:
            key (str): The registry key: the control id.

        Returns:
            TaskControl: The live control.

        Raises:
            TaskError: Code TASK_NOT_REGISTERED if the key names no live task.
        """
        control = self._task_control.get(key) if key else None
        if not control:
            raise TaskError(TaskError.NOT_REGISTERED, 'Your pipeline is not running')
        return control

    def control_by_id(self, control_id: Any, account_info: AccountInfo, require: Optional[str] = None) -> TaskControl:
        """
        The control a client names by its id, re-checked against the caller (plan section 1).

        Every verb that names a control id comes here: the registry hit is
        followed by the owner check (the owner on ``@spec``/``@me``,
        membership on ``@team``, ``sys.admin`` anywhere), never by the id
        alone. A foreign id and an unknown id are refused the SAME way,
        ``permission_denied``: the registry is no existence oracle.

        Args:
            control_id: What the client put in the token slot.
            account_info: The request's account (required).
            require: The permission the request needs, or None for reachability only.

        Returns:
            The control.

        Raises:
            PermissionError: Unauthenticated; not a control id.
            TaskPermissionDenied: Not the caller's control (or no such
                control), the required permission is missing, or outside a
                scoped key's endpoints (``TASK_PERMISSION_DENIED``, a
                ``PermissionError``).
        """
        # Step 1: the account and the id's shape
        if account_info is None:
            raise PermissionError('Not authenticated')
        if not is_control_id(control_id):
            raise PermissionError(
                'The token slot carries a control id: =control/ and 32 hex characters, as use() and submit() return it'
            )

        # Step 2: the registry hit, then the caller: a foreign or unknown id
        # reads the same, message and code
        control = self._task_control.get(control_id)
        if control is None:
            raise TaskPermissionDenied('Access denied: not your control, or it no longer exists')
        try:
            self._verify_control(control, account_info, require)
        except PermissionError as exc:
            raise TaskPermissionDenied('Access denied: not your control, or it no longer exists') from exc
        check_endpoint_scope(getattr(account_info, 'endpoints', None), control.address)
        return self._check_engine_available(control)

    # ==== Resolution: the one entry of every address-taking verb (plan 3.2) =====

    async def resolve_target(
        self,
        account_info: AccountInfo,
        target: Union[str, Target],
        require: Optional[str] = None,
        *,
        mode: str = RESOLVE_START,
    ) -> Resolution:
        """
        THE resolver: what a target names for this caller, and the control that serves it.

        Every verb that takes an address calls this and nothing else: the
        ``submit`` of a name, the data ``open`` and the standalone ``tool``
        frame (what ``send``/``pipe``/``tool`` and both HTTP doors send), the
        interfaces call, monitors and the task-token lookup. The target is
        ``[<root>/]developerId.pipelineId[.source][:<version>]`` or a control
        id (``address.parse_target``):

        - A control id is one registry hit, the caller re-checked
          (``control_by_id``).
        - A bare address walks the ladder in the fixed order (``@spec``, then
          ``@me``, then each team in the caller's team order, then ``@org``,
          then ``@public``); ``@spec`` is attach-only and skipped for a key
          with an ``endpoints`` scope (a production webhook never lands on
          the owner's Play'd run).
        - A rooted address walks ONLY its root's rung and never falls
          through: nothing serving there is ``TASK_NOT_REGISTERED`` naming
          that one rung. ``@<team>/`` and ``=team/<tid>/`` need membership,
          and a scoped key's frozen team refuses any other team root.
          ``@org/`` and ``=org/<oid>/`` name the active org only.
        - A ``:<version>`` pins a registry version on a published rung (plan
          3.2, ``_resolve_version``): the rung the root names, or on a bare
          address the rung the ladder picks for the publications (``@spec``
          refuses a version). The rung's published version is an ordinary
          call there; any other needs ``task.control`` on that rung, and
          ``@public`` serves only ``ready`` versions. A refusal on that rung
          is final. A pinned run is a control of its own (``:<version>`` in
          its index key), never the rung's published-version control.

        On each rung the live control answers, else (``start``/``read``) a
        publication that can start one; candidates are ordered by rung, so a
        live control never beats an earlier rung's publication. A
        source-less address is the default source of the version each rung
        publishes (``_walk_by_default``), in every mode: only that source's
        run answers it there. A later rung with several live sources and no
        default (``TASK_SOURCE_REQUIRED``) never blocks an earlier
        publication: that refusal stands only where the rung would have
        answered, and only for live sources of the version the rung
        publishes (a run of a version no longer published is no source of a
        source-less address). Every probe is an index lookup, never a registry walk.
        Every hit is permission-checked and held to a scoped key's
        ``endpoints``.

        A ``start`` is where a binding begins, so the store gate stands on
        every control it returns (plan 0 S9/S10, 8.4): a control id and a
        live control answer from the verdict the control holds
        (``store_gate.require_access``, cached for the allow window), and a
        publication is checked with the listing of its pinned version in hand
        before any engine starts (``_start_from_pin``). A ``read`` and an
        ``attach`` start no binding and are not gated; the open that follows
        is (``DataCommands._new_binding``, then the engine's ``spend.check``).

        Args:
            account_info: The request's account (required).
            target: The target text, or one already parsed.
            require: The permission the request needs (``'task.data'``,
                ``'task.control'``, ``'task.monitor'`` ...).
            mode: ``start`` (act on the first candidate that can serve: a
                publication starts its control from the artifact), ``read``
                (the same decision, nothing started: the candidate a start
                would act on, a control or a publication with its artifact;
                a pinned artifact without the named source yields to the next
                candidate in both) or ``attach`` (registered controls only, live
                first, then one still registered so a run that just finished
                keeps its final status readable; nothing starts).

        Returns:
            The ``Resolution``: the parsed target, the control that answers
            (``None`` only for a ``read`` a publication answers), the pin of
            that publication, whether this call started the control, and (a
            ``read`` a publication answers) the pinned artifact.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT (grammar, a refused or retired
                root, a ``@spec`` version), TASK_SOURCE_REQUIRED, or
                TASK_NOT_REGISTERED (with ``rungsTried``) when nothing answers.
            PermissionError: Unauthenticated, no permission, a team root the
                caller is not a member of (or not a scoped key's frozen
                team), another org, outside the key's endpoints scope, or (a
                ``start``) a scoped key on a publication that is not free
                (``required='account key'``). Every one but the first and the
                last is a ``TaskPermissionDenied``: it carries
                ``TASK_PERMISSION_DENIED``.
            SubscriptionRequiredError: A ``start`` whose caller has no
                subscription to a subscription-priced publication.
        """
        # Step 1: the account and the grammar
        if account_info is None:
            raise PermissionError('Not authenticated')
        if mode not in (RESOLVE_START, RESOLVE_READ, RESOLVE_ATTACH):
            raise ValueError(f'Unknown resolution mode: {mode!r}')
        parsed = target if isinstance(target, Target) else parse_target(target)

        # Step 2: a control id is one registry hit, the caller re-checked; a
        # start through it passes the store gate like any other
        if parsed.root == KIND_CONTROL:
            control = self.control_by_id(format_target(parsed), account_info, require)
            if mode == RESOLVE_START:
                await store_gate.require_access(control, account_info)
            return Resolution(parsed, control, None, False)

        # Step 3: the rungs this target walks; a version pins one of them
        plan = self._rung_plan(account_info, parsed)
        if parsed.version is not None:
            return await self._resolve_version(account_info, parsed, plan, require, mode)

        # Step 4: the walk: attach (registered controls only, live first),
        # read (what a start would act on) or start (act on it)
        return await self._resolve_on(account_info, parsed, plan, require, mode)

    @staticmethod
    def _rung_plan(account_info: AccountInfo, target: Target) -> RungPlan:
        """
        The rungs a target walks: the whole ladder for a bare address, one rung for a rooted one.

        Args:
            account_info: The request's account.
            target: The parsed target (not a control id).

        Returns:
            The plan.

        Raises:
            TaskPermissionDenied: A team root the caller is not a member of
                (or not a scoped key's frozen team), or an org root naming
                another org (``TASK_PERMISSION_DENIED``, a ``PermissionError``).
            TaskError: TASK_INVALID_ARGUMENT for a root that names no rung.
        """
        # Step 1: a bare address walks the ladder, the caller's team order on @team
        if target.root == KIND_NONE:
            return RungPlan(RUNGS, tuple(teams_to_probe(account_info)))
        label = target.root_text

        # Step 2: the caller's own rungs
        if target.root in (KIND_SPEC, KIND_ME, KIND_PUBLIC):
            return RungPlan((target.root,), (), label)

        # Step 3: one team, by name (ignoring case) or by id, a member's only
        if target.root == KIND_TEAM:
            return RungPlan(('team',), (team_root(account_info, target.ref, target.by_id, label),), label)

        # Step 4: the org rung: the active org only
        if target.root == KIND_ORG:
            org = getattr(account_info, 'organization', None) or {}
            if target.by_id and target.ref != str(org.get('id') or ''):
                raise TaskPermissionDenied(
                    f'{label} is not your active organization: an org root names the active org only'
                )
            return RungPlan(('org',), (), label)
        raise TaskError(TaskError.INVALID_ARGUMENT, f'{label} is not a task root', field='token')

    async def _resolve_version(
        self,
        account_info: AccountInfo,
        target: Target,
        plan: RungPlan,
        require: Optional[str],
        mode: str,
    ) -> Resolution:
        """
        A ``:<version>`` call (plan 3.2, C.36): the version pinned on the rung the target picks.

        ``@spec`` refuses a version. Otherwise the version pins the rung the
        root names, or on a bare address the rung the ladder picks for the
        publications (``@spec`` skipped); nothing there is
        ``TASK_NOT_REGISTERED`` naming the rungs, and a refusal on that rung
        is final. The rung's published version is an ordinary call: the
        rung's own control answers. Any other version must be on the
        publication's registry rail and not ``failed``, needs ``task.control``
        on a team or the org rung, and on ``@public`` must be ``ready``; it is served by a
        control of its own, keyed ``...:<version>`` (``control_key``), under
        the rung's deployment and the rung table's attribution, so it
        coexists with the published-version control and never shares its
        identity.

        Args:
            account_info: The request's account.
            target: The parsed target, its ``version`` set.
            plan: The rungs the target walks.
            require: The permission the request needs.
            mode: ``start``, ``read`` or ``attach`` (``resolve_target``).

        Returns:
            The ``Resolution``.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT (``field='version'``) for a
                ``@spec`` version; TASK_NOT_REGISTERED when no publication
                serves the rung, the version is not on its rail or failed to
                deploy, or (attach) no control runs it; TASK_SOURCE_REQUIRED.
            TaskPermissionDenied: The caller may not reach the version
                (``TASK_PERMISSION_DENIED``, a ``PermissionError``).
        """
        # Deferred: the account singleton loads after this module
        from ai.account import account

        text = format_target(target)

        # Step 1: a spec run has no version
        if plan.rungs == ('spec',):
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'{text!r}: a @spec run is the spec you submitted and has no version',
                field='version',
            )

        # Step 2: the publication the version pins: the rung the root names,
        # or the one the ladder picks (skipping @spec)
        published = RungPlan(plan.published, plan.teams, plan.root)
        state_epoch = time.monotonic()
        pins = await resolve_pins('pipe', account_info, target.dotted, rungs=published.rungs, teams=published.teams)
        pin = pins.first
        if pin is None:
            raise self._not_registered(target.dotted, [f'@{rung}' for rung in published.rungs], published)
        rung_plan = RungPlan((pin.rung,), (pin.deployment.team,) if pin.rung == 'team' else (), plan.root)

        # Step 3: the rung's published version is an ordinary call on that
        # rung. The walk reads the pin again, so it is held to this version:
        # a promotion in between never lets it act on (or start) another one,
        # a bare name still means this version's default (read from this pin),
        # and when nothing at this version answers there any more, the
        # version is served pinned below
        if target.version == pin.version:
            try:
                return await self._resolve_on(
                    account_info, target._replace(version=None), rung_plan, require, mode, expect_pin=pin
                )
            except TaskError as e:
                if e.code != TaskError.NOT_REGISTERED:
                    raise

        # Step 4: any other version is on the rail, needs task.control on a
        # team or the org rung, on the store must be ready, and did not fail
        deployment = pin.deployment
        entries = await account.deployments_versions(deployment.org_id, deployment.project_id)
        entry = next((e for e in entries if int(e.get('version', 0)) == target.version), None)
        if entry is None:
            raise TaskError(
                TaskError.NOT_REGISTERED,
                f'{deployment.project_id} has no version {target.version}',
                address=target.dotted,
                rungsTried=[f'@{pin.rung}'],
            )
        if pin.rung in ('team', 'org'):
            perms = (
                resolve_task_permissions(account_info, deployment.team)
                if pin.rung == 'team'
                else resolve_org_permissions(account_info)
            )
            if 'task.control' not in perms or (require and require not in perms):
                raise TaskPermissionDenied(
                    f'Version {target.version} is not the published one: it needs task.control on the {pin.rung}'
                )
        elif pin.rung == 'public' and str(entry.get('state') or '') != 'ready':
            raise TaskPermissionDenied(f'@public serves only ready versions; version {target.version} is not one')
        # A version whose deploy failed is served by no rung (the serving gate,
        # pipe_serving_block_of): its stored content is incomplete, so naming
        # it reaches it no more than a publication of it would. Checked after
        # the permission and the store's ready check, so only a caller who may
        # use the version learns its deploy failed
        if version_deploy_failed(entries, target.version):
            raise TaskError(
                TaskError.NOT_REGISTERED,
                f'Version {target.version} of {deployment.project_id} failed to deploy and is never served; '
                'deploy it again',
                address=target.dotted,
                rungsTried=[f'@{pin.rung}'],
            )

        # Step 5: the caller's pinned control, attached when registered
        attribution = caller_attribution(
            pin.rung, account_info, deployment=deployment, billing_stamp=pin.billing_team_id
        )
        pinned_pin = Pin(
            rung=pin.rung,
            deployment=deployment,
            version=int(target.version),
            billing_team_id=pin.billing_team_id,
            state=pin.state,
            artifact_state=str(entry.get('state') or ''),
        )
        address = target.address
        if address.source is not None:
            addresses = [build_address(*address)]
        else:
            sources = self._task_control.sources_of(address.developer_id, address.pipe_id)
            addresses = [build_address(address.developer_id, address.pipe_id, source) for source in sources if source]
        registered = [
            c
            for a in addresses
            for c in self._task_control.lookup(
                control_key(pin.rung, attribution.owner_id, a, attribution.caller_id, target.version)
            )
        ]
        live = [c for c in registered if c.live] or (registered if mode == RESOLVE_ATTACH else [])
        if live:
            if len({c.source for c in live}) > 1:
                sources = sorted({c.source for c in live})
                raise TaskError(
                    TaskError.SOURCE_REQUIRED,
                    f'{build_address(*address)!r} has several live sources ({", ".join(sources)}); name one',
                    address=build_address(*address),
                    sources=sources,
                )
            control = self._verify_control(live[0], account_info, require)
            check_endpoint_scope(getattr(account_info, 'endpoints', None), control.address)
            control = await self._available(control)
            if mode == RESOLVE_START:
                await store_gate.require_access(control, account_info)
            return Resolution(target, control, None, False)
        if mode == RESOLVE_ATTACH:
            raise self._not_registered(target.dotted, [f'@{pin.rung}'], rung_plan)
        # A scoped key reaches only its endpoints, on a read (the interface map)
        # as on a start
        check_endpoint_scope(getattr(account_info, 'endpoints', None), build_address(*address))
        if mode == RESOLVE_READ:
            # A read takes the source decision the start below takes: a version
            # without the named source is not served, and the artifact rides the
            # resolution so the interfaces verb reads what was decided on
            artifact = await self._read_pin(pinned_pin, address)
            if artifact is None:
                raise self._not_registered(target.dotted, [f'@{pin.rung}'], rung_plan)
            return Resolution(target, None, pinned_pin, False, artifact)

        # Step 6: start it from the version's artifact
        control, started = await self._start_from_pin(
            pinned_pin, address, account_info, require, pinned=True, state_epoch=state_epoch
        )
        if control is None:
            raise self._not_registered(target.dotted, [f'@{pin.rung}'], rung_plan)
        return Resolution(target, control, pinned_pin, started)

    async def _resolve_on(
        self,
        account_info: AccountInfo,
        target: Target,
        plan: RungPlan,
        require: Optional[str],
        mode: str,
        *,
        expect_pin: Optional[Pin] = None,
    ) -> Resolution:
        """
        Resolve an unpinned ``target`` on exactly the rungs of ``plan``.

        ``attach`` reads registered controls only, live first, then one still
        registered so a run that just finished keeps its final status
        readable; a rung whose runs of the name are all of a version its
        publication no longer serves has none, and the walk goes on past it.
        ``read`` answers the candidate a start would act on, a
        control or a publication, without acting. ``start`` acts on the
        first candidate that can serve, and the store gate stands on the
        control it returns. In both modes a pinned artifact without the
        named source yields, and the next answers. In every mode a bare name
        is the default source of the version each rung publishes
        (``_walk_by_default``).

        Args:
            account_info: The request's account.
            target: The parsed target, no version.
            plan: The rungs (and teams) to walk: the target's own, or the
                one rung a version picked.
            require: The permission the request needs.
            mode: ``start``, ``read`` or ``attach``.
            expect_pin: The publication a ``:N`` call on the rung's published
                version read: the walk is held to its version (a control or
                publication of another version is passed over, never attached
                to or started), and a bare name means its version's default
                source, whatever the rung publishes by the time it is walked.

        Returns:
            The ``Resolution``.
        """
        # The version the call is held to, when it names one
        expect_version = expect_pin.version if expect_pin is not None else None

        def _held(candidate: Any) -> bool:
            # A held refusal stands; otherwise the candidate's version must
            # match (the walk already passed over controls of another version
            # before it chose a source; this holds the publications)
            if expect_version is None or isinstance(candidate, TaskError):
                return True
            return getattr(candidate, 'version', None) == expect_version

        rungs: List[str] = []
        if mode == RESOLVE_ATTACH:
            # A bare name means each rung's default source here as on a start, so a monitor, a stop or a
            # status reaches the run a call by the same name would answer. Both passes share what the first
            # read of the publications and their defaults, so the request reads them once
            reads = _BareNameReads()
            for live_only in (True, False):
                # The rungs this pass has still to walk, and the ones it tried before them (a refusal names all)
                walk = plan
                tried: List[str] = []
                while True:
                    try:
                        control, _pins = await self._walk_by_default(
                            target.address,
                            account_info,
                            require,
                            live_only,
                            rungs,
                            walk,
                            unattended=True,
                            expect_pin=expect_pin,
                            reads=reads,
                        )
                    except TaskError as e:
                        if (
                            e.code != TaskError.SOURCE_REQUIRED
                            or getattr(e, 'rung', '') == 'spec'
                            or expect_version is not None
                        ):
                            raise
                        # An ambiguous rung is read again among the runs of the version it publishes, as a start
                        # reads it (_candidates): a run of a version no longer published never makes it ambiguous
                        control, held = self._published_among(
                            target.address,
                            account_info,
                            require,
                            walk,
                            (reads.pins or ()) + reads.later_teams,
                            e,
                            live_only=live_only,
                            unattended=True,
                        )
                        if held is not None:
                            raise held from None
                        # No run of the published version there: the rung has no run of the name, and the attach
                        # goes on to the rungs after it, as past a rung with no run at all
                        if control is None:
                            tried += [rung for rung in rungs if rung not in tried]
                            walk = _rungs_after(walk, getattr(e, 'rung', ''), getattr(e, 'teamId', ''))
                            continue
                    break
                rungs[:] = tried + [rung for rung in rungs if rung not in tried]
                if control is not None and _held(control):
                    return Resolution(target, await self._available(control), None, False)
            raise self._not_registered(target.dotted, rungs, plan)
        # The candidates in the ladder's order; read answers the one a start
        # would act on, without acting: a pinned artifact without the named
        # source yields to the next candidate in both modes (_artifact_source),
        # so discovery and execution pick the same publication. A held refusal
        # (an ambiguous rung) is raised where it stands
        #
        # The caller's live @me run is the only candidate while it stands
        # (``_candidates`` reads no later rung for it). When the version @me
        # publishes now has no such source, that run yields like any other
        # candidate, and the walk goes on over the rungs after @me
        walk = plan
        tried: List[str] = []
        passed: Optional[LeftCopy] = None
        while True:
            state_epoch = time.monotonic()
            candidates = [
                c
                for c in await self._candidates(
                    target.address,
                    account_info,
                    require,
                    rungs,
                    walk,
                    expect_pin=expect_pin,
                    reading=mode == RESOLVE_READ,
                )
                if _held(c)
            ]
            for candidate in candidates:
                if isinstance(candidate, TaskError):
                    raise candidate
                # The caller's run of a publication whose rung now publishes another version: a start moves it to
                # that version here (plan 7.2's lazy repoint, _start_from_pin), a read describes the version and
                # moves nothing. A call held to a version (expect_version) keeps the run on it
                promoted = None
                if isinstance(candidate, TaskControl) and expect_version is None:
                    promoted = await self._promoted_pin(candidate, candidates, account_info)
                chosen = candidate if promoted is None else promoted

                if mode == RESOLVE_READ:
                    resolution = await self._read_candidate(target, chosen, state_epoch)
                else:
                    try:
                        resolution = await self._start_candidate(target, chosen, account_info, require, state_epoch)
                    except SessionChanged:
                        raise
                    except (RuntimeError, PermissionError) as e:
                        # The copy was withdrawn while it was being used: said on the error, for the call that
                        # looks again (engine_access.call_by_name)
                        left = self.copy_withdrawn(e, chosen, state_epoch)
                        if left is None and promoted is not None and getattr(e, 'reason', None) != 'superseded':
                            # A refusal by the version the caller's run was to move to (its listing, its subscription,
                            # its roots, its sources): the rung may have been rolled back since the ladder read it, and
                            # the version it publishes now answers. A superseded run's refusal read the rung itself
                            left = await self._left_since_read(promoted, target.address, account_info)
                        if left is not None:
                            e.left_copy = left
                        if passed is not None:
                            self.log_call_moved(target, passed, self.copy_label(chosen))
                        raise
                if resolution is not None:
                    if passed is not None and mode == RESOLVE_START:
                        self.log_call_moved(target, passed, self.copy_label(resolution.control))
                    return resolution
                if promoted is not None and passed is None:
                    passed = LeftCopy(self.copy_label(promoted), f'it has no source "{target.address.source}"')

            # Nothing answered: the rungs after the caller's @me run, when that run was all that was read
            tried += [rung for rung in rungs if rung not in tried]
            only = candidates[0] if len(candidates) == 1 else None
            if not isinstance(only, TaskControl) or only.rung != 'me':
                break
            walk = _rungs_after(walk, 'me', '')
            if not walk.rungs:
                break
        raise self._not_registered(target.dotted, tried, plan)

    async def _read_candidate(
        self, target: Target, candidate: Union[TaskControl, Pin], state_epoch: float
    ) -> Optional[Resolution]:
        """
        What a ``read`` answers from one candidate, nothing started; None when the next candidate answers.

        Args:
            target: The parsed target.
            candidate: The caller's run, or a publication.
            state_epoch: When the candidates began to be read.

        Returns:
            The ``Resolution``; None when the candidate was withdrawn since ``state_epoch``, or when the
            publication's artifact has no such source (``_read_pin``).
        """
        if isinstance(candidate, TaskControl):
            return None if self._is_withdrawn(candidate) else Resolution(target, candidate, None, False)
        artifact = await self._read_pin(candidate, target.address)
        if artifact is None or self._deployment_revoked.get(candidate.deployment, 0.0) > state_epoch:
            return None
        return Resolution(target, None, candidate, False, artifact)

    async def _start_candidate(
        self,
        target: Target,
        candidate: Union[TaskControl, Pin],
        account_info: AccountInfo,
        require: Optional[str],
        state_epoch: float,
    ) -> Optional[Resolution]:
        """
        What a ``start`` answers from one candidate; None when the next candidate answers.

        The store gate stands on whichever answers (plan 0 S9/S10, 8.4): a
        live control answers from the verdict it holds, a publication is
        checked with its listing in hand before any engine starts.

        Args:
            target: The parsed target.
            candidate: The caller's run, or a publication.
            account_info: The request's account.
            require: The permission the request needs.
            state_epoch: When the candidates began to be read.

        Returns:
            The ``Resolution``, or None when the publication's artifact has no such source.
        """
        if isinstance(candidate, TaskControl):
            control = await self._available(candidate)
            await store_gate.require_access(control, account_info)
            return Resolution(target, control, None, False)
        control, started = await self._start_from_pin(
            candidate, target.address, account_info, require, state_epoch=state_epoch
        )
        return None if control is None else Resolution(target, control, candidate, started)

    # ==== A copy withdrawn under a call ==========================================

    @staticmethod
    def copy_label(copy: Union[TaskControl, Pin]) -> str:
        """A run or a publication as the server log names it: its rung, its team, its version."""
        team = f' {copy.deployment.team}' if copy.rung == 'team' and copy.deployment is not None else ''
        version = f' v{copy.version}' if copy.version is not None else ''
        return f'@{copy.rung}{team}{version}'

    def _left_on_its_rung(self, copy: Union[TaskControl, Pin], why: str) -> LeftCopy:
        """A copy any call by name looks again for, on the copy's own rung when the name gives a rung or a version."""
        return LeftCopy(self.copy_label(copy), why, copy.rung, copy.deployment.team if copy.rung == 'team' else '')

    def _is_withdrawn(self, control: TaskControl) -> bool:
        """Whether the publication ``control`` runs was unpublished or disabled after the run was registered."""
        return self._revoked_after(control, control.registered_at) == 'unpublished'

    async def _available(self, control: TaskControl) -> TaskControl:
        """
        ``_check_engine_available`` for a name: a withdrawn run it drops is told ended first.

        The withdrawal tells each run it ends as it reaches it (``remove_task``);
        one a call drops before that has left the registry by then, and its
        listeners would never hear its end. The end goes out whole even when
        the call is cancelled meanwhile: it counts as told
        (``TaskControl.run_ended``) as soon as it starts going out, and the
        withdrawal sends no second one.
        """
        if self._is_withdrawn(control):
            await asyncio.shield(self._announce_ended(control, 'unpublished'))
        return self._check_engine_available(control)

    def copy_withdrawn(
        self, error: RuntimeError, copy: Union[TaskControl, Pin, None], since: float
    ) -> Optional[LeftCopy]:
        """
        Whether ``error`` is a call losing the copy it chose to an unpublish or a disable, before an engine had it.

        A call by name may then look for another copy, as it may when its run
        moved (``copy_moved``). Every other refusal is the call's answer: a payment, permission or credit
        refusal, an engine an operator stopped, a deleted team or org.

        Args:
            error: What the call was refused with.
            copy: The run or publication it had chosen; None when it had chosen none.
            since: When the look that chose it began.

        Returns:
            The copy and why it was left, or None when ``error`` stands.
        """
        # Step 1: a refusal that says so itself, or that the resolver already read
        noted = getattr(error, 'left_copy', None)
        if noted is not None or copy is None:
            return noted
        left = LeftCopy(self.copy_label(copy), 'it was unpublished or disabled')
        reason = getattr(error, 'reason', None)
        if reason == 'unpublished':
            return left

        # Step 2: a refusal that only says the run ended. It is the withdrawal's when the publication was
        # withdrawn since the look began. An engine stopped before it started raises a bare RuntimeError
        revoked = self._deployment_revoked.get(copy.deployment) if copy.deployment is not None else None
        return left if _says_run_ended(error) and revoked is not None and revoked >= since else None

    def copy_as_it_is(self, control: TaskControl) -> CopyAsItIs:
        """What ``copy_moved`` compares a run with later."""
        return CopyAsItIs(self.copy_label(control), control.pipeline)

    def copy_moved(
        self, error: RuntimeError, control: Optional[TaskControl], chosen: Optional[CopyAsItIs]
    ) -> Optional[LeftCopy]:
        """
        Whether ``error`` is a call losing the run it resolved to a move to another version or engine meanwhile.

        Another call took the run to the version its rung publishes now, or
        its owner restarted it: the run goes on, so the call finds it again.

        Args:
            error: What the call was refused with.
            control: The run it had chosen; None when it had chosen none.
            chosen: That run as it was then.

        Returns:
            The copy and why it was left, or None when ``error`` stands.
        """
        if control is None or chosen is None or self._task_control.get(control.key) is not control:
            return None
        if control.pipeline is chosen.pipeline or not _says_run_ended(error):
            return None
        return LeftCopy(chosen.label, 'its run was moved or restarted')

    def log_call_moved(self, target: Union[str, Target], left: LeftCopy, to: str) -> None:
        """One server log line for a call by name that went from one copy to another."""
        name = target.dotted if isinstance(target, Target) else target
        self.debug_message(f'Call to "{name}" moved from {left.copy} to {to}: {left.why}')

    async def _promoted_pin(
        self,
        control: TaskControl,
        candidates: List[Union[TaskControl, Pin, TaskError]],
        account_info: AccountInfo,
    ) -> Optional[Pin]:
        """
        The publication a caller's live run should now be moved to, or None when it runs the published version.

        Only a run of a publication's published version is moved: a dev run has no publication, and a run of a
        named ``:N`` version keeps that version by name. The rung's publication is the one among ``candidates``
        on the run's own rung and deployment (the ladder already read it); ``@me`` answers with its control
        alone, so its publication is read here.

        Args:
            control: The caller's live control the ladder chose.
            candidates: The ladder's candidates, publications among them.
            account_info: The request's account.

        Returns:
            The rung's publication when it publishes another version than ``control`` runs, else None.
        """
        deployment = getattr(control, 'deployment', None)
        if deployment is None or control.pinned or control.version is None:
            return None
        pins = [c for c in candidates if isinstance(c, Pin)]
        if control.rung == 'me' and not pins:
            pins = list(
                (
                    await resolve_pins(
                        'pipe', account_info, build_address(control.developer_id, control.project_id), rungs=('me',)
                    )
                ).pins
            )
        pin = next((p for p in pins if p.rung == control.rung and p.deployment == deployment), None)
        if pin is None or pin.version == control.version:
            return None
        return pin

    async def _candidates(
        self,
        parsed: Address,
        account_info: AccountInfo,
        require: Optional[str],
        rungs: List[str],
        plan: RungPlan,
        *,
        expect_pin: Optional[Pin] = None,
        reading: bool = False,
    ) -> List[Union[TaskControl, Pin, TaskError]]:
        """
        What answers ``parsed`` for this caller on the plan's rungs, in the ladder's order. A pure read.

        - The caller's registered ``@spec`` or ``@me`` control, when there is
          one, is the only candidate: ``@spec`` has no publication to compare
          with, and nothing outranks ``@me``. The caller reads the rungs after
          ``@me`` itself when that run cannot serve the source (``_resolve_on``).
        - Otherwise the serving publications and the caller's registered
          control (``@team``, ``@org`` or ``@public``) are merged by rung rank
          — ``@me``, each team in the plan's order, ``@org``, ``@public`` — a
          pin before a control of a LATER rung, the control before any pin
          of a later rung. A
          dormant control (engine stopped on its idle timer) counts as
          registered: its spec stays readable and its next request restarts it.
        - A source-less address is the default source of the version each
          rung publishes (``_walk_by_default``): on that rung only the
          default's run is the caller's control, and when it does not run
          the rung's publication answers (and starts it). Other live sources
          are reached by naming them.
        - A rung whose live sources are ambiguous (``TASK_SOURCE_REQUIRED``
          from the control walk: no default is known there) is HELD at its
          place in that order: an earlier rung's publication still answers
          first, and the refusal stands where the rung's control would have
          stood. On ``@spec`` it is raised at once (nothing comes before it).
        - A held rung that publishes a version with no default is read again
          among the live runs of that version (``_published_among``): a run
          of another version is passed over, so the published version's one
          live run answers, or its publication does when none runs; several
          live sources of the published version still hold the refusal, and
          a run of it the caller may not act on holds its permission refusal
          there the same way.
        - A rung whose publication's artifact cannot be read gives no
          control: its pin keeps the rung's place, and its error is raised
          when the caller reaches it, so an earlier publication answers first.

        Args:
            parsed: The parsed address.
            account_info: The request's account.
            require: The permission the request needs.
            rungs: Filled with the rungs the control walk tried.
            plan: The rungs the target walks.
            expect_pin: The publication a ``:N`` call read: the control walk
                passes over controls of every other version before it
                chooses a source (``_walk_rungs``), and a bare name means
                that version's default (``_walk_by_default``).
            reading: A ``read``: a run whose publication was withdrawn is passed
                over by the walk, as if it were not registered: the caller's run
                on a later rung, or the publications, answer. A ``start`` keeps it
                as its candidate, is refused and drops it (``_check_engine_available``).

        Returns:
            The candidates in answer order, each a ``TaskControl``, a ``Pin``
            or a held ``TaskError`` (``TASK_SOURCE_REQUIRED``, raised by the
            caller when it is reached); empty when no rung has anything.

        Raises:
            TaskError: TASK_SOURCE_REQUIRED on ``@spec``.
            PermissionError: No permission, or outside the key's endpoints scope.
            StorageError: The plan's publications cannot be read.
        """
        # Step 1: the caller's registered control on the plan's rungs, a bare
        # name read as each rung's default source; an ambiguous rung is held
        # at its place in the order (only @spec, which nothing precedes,
        # raises at once). What the walk reads is kept even when it raises,
        # so a held rung reuses the publications it read
        held: Optional[TaskError] = None
        reads = _BareNameReads()
        # A read passes over a withdrawn run inside the walk, before a rung's run is chosen: the walk then goes on to
        # the caller's run on a later rung, and a withdrawn source never makes a rung ambiguous
        passed = self._is_withdrawn if reading else None
        try:
            live, _pins = await self._walk_by_default(
                parsed, account_info, require, True, rungs, plan, expect_pin=expect_pin, reads=reads, passes_over=passed
            )
        except TaskError as e:
            if e.code != TaskError.SOURCE_REQUIRED or getattr(e, 'rung', '') == 'spec':
                raise
            live, held = None, e
        except StorageError:
            # A rung's publication whose artifact cannot be read: its default is unknown, so the walk chose no
            # control. Its pin keeps the rung's place below, and reaching it reads the same artifact and raises
            # there, so an earlier publication still answers first. A failed read of the publications themselves
            # has nothing to rank
            if reads.pins is None:
                raise
            live = None
        if live is not None and live.rung in ('spec', 'me'):
            return [live]

        # Step 2: the publications (the ones the walk read for the defaults,
        # when it read them), merged with the control by rung rank
        if reads.pins is not None:
            pins: Tuple[Pin, ...] = reads.pins
        elif plan.published:
            pins = tuple(
                (
                    await resolve_pins(
                        'pipe', account_info, build_address(*parsed), rungs=plan.published, teams=plan.teams
                    )
                ).pins
            )
        else:
            pins = ()
        probe = list(plan.teams)

        def _rank(rung: str, team_id: str) -> int:
            """Position of a rung slot in the fixed order (me, each team, org, public)."""
            if rung == 'me':
                return 0
            if rung == 'team':
                return 1 + (probe.index(team_id) if team_id in probe else len(probe))
            if rung == 'org':
                return 2 + len(probe)
            return 3 + len(probe)

        # Step 3: an ambiguous rung (one whose publication names no default, or that publishes nothing) is read
        # again among the runs of the version it publishes. A run of a version no longer published stays live for
        # the requests open on it and until it idles out, and is no source of the published version: it never
        # makes the bare name ambiguous. A call that names its version (``expect_pin``) is not read again,
        # because its control walk was already held to that version and a second walk would find the same runs
        if held is not None and expect_pin is None:
            live, held = self._published_among(
                parsed, account_info, require, plan, tuple(pins) + reads.later_teams, held, passes_over=passed
            )
            if live is not None and live.rung == 'me':
                return [live]

        # Step 4: the control, or the held refusal, takes the control's place
        entry: Optional[Union[TaskControl, TaskError]] = live if live is not None else held
        if live is not None:
            entry_rank: Optional[int] = _rank(live.rung, live.owner_id)
        elif held is not None:
            entry_rank = _rank(getattr(held, 'rung', ''), getattr(held, 'teamId', ''))
        else:
            entry_rank = None
        candidates: List[Union[TaskControl, Pin, TaskError]] = []
        placed = False
        for pin in pins:
            if (
                entry is not None
                and not placed
                and entry_rank is not None
                and entry_rank <= _rank(pin.rung, pin.deployment.team)
            ):
                candidates.append(entry)
                placed = True
            candidates.append(pin)
        if entry is not None and not placed:
            candidates.append(entry)
        return candidates

    def _published_among(
        self,
        parsed: Address,
        account_info: AccountInfo,
        require: Optional[str],
        plan: RungPlan,
        pins: Tuple[Pin, ...],
        held: TaskError,
        *,
        live_only: bool = True,
        unattended: bool = False,
        passes_over: Optional[Callable[[TaskControl], bool]] = None,
    ) -> Tuple[Optional[TaskControl], Optional[TaskError]]:
        """
        The answer of a rung whose live sources are ambiguous, read among the runs of the version it publishes.

        Reached only where no default source is known (``_walk_by_default``): a rung whose publication has
        several sources and no default (a rung with a default resolves to that source's run alone), or a
        rung that publishes nothing (its refusal stands). A source-less address is a call on the rung's
        published version, so only the live runs of that
        version are its sources: the rung is walked again held to the version (``_walk_rungs``'s
        ``expect_version``, the rule a ``:N`` call on the published version already follows). A run of
        another version is passed over, never stopped: the requests open on it finish on it, a call naming
        its source still reaches it (and moves it, ``_start_from_pin``, when the published version has that
        source), and it leaves on its idle timer like any other run.

        Args:
            parsed: The parsed address (no source).
            account_info: The request's account.
            require: The permission the request needs.
            plan: The rungs the target walks.
            pins: The serving publications of the plan's rungs, and of a later team the walk read for itself
                (``_BareNameReads.later_teams``).
            held: The ``TASK_SOURCE_REQUIRED`` the control walk raised, naming its rung and team.
            live_only: Consider only live (or dormant) controls, as the control walk did.
            unattended: An attach: the walk again falls back to the run with no caller (``_walk_rungs``).
            passes_over: The runs the walk again takes as not registered (``_walk_rungs``).

        Returns:
            ``(control, None)`` when one live run of the published version answers; ``(None, None)`` when
            none does (the rung's publication then answers, at its place among the candidates); and
            ``(None, refusal)`` when the rung has no publication (``held`` stands), several live sources
            of the published version answer (their own ``TASK_SOURCE_REQUIRED``), or, on a read or a start,
            the caller may not act on its one live run (that ``TaskPermissionDenied``, given the rung and team
            so it is held at the rung's place).

        Raises:
            PermissionError: On an attach, no permission, or outside the key's endpoints scope.
        """
        # Step 1: the publication of the ambiguous rung (on @team, of the team whose runs were ambiguous);
        # a rung that publishes nothing has no version to choose by, and its refusal stands
        rung, team_id = getattr(held, 'rung', ''), getattr(held, 'teamId', '')
        pin = next((p for p in pins if p.rung == rung and (rung != 'team' or p.deployment.team == team_id)), None)
        if pin is None:
            return None, held

        # Step 2: that one rung again, held to its published version; the rungs tried stay the first walk's
        one_rung = RungPlan((rung,), (team_id,) if rung == 'team' else (), plan.root)
        try:
            control = self._walk_rungs(
                parsed,
                account_info,
                require,
                live_only,
                [],
                one_rung,
                unattended,
                expect_version=pin.version,
                passes_over=passes_over,
            )
            return control, None
        except TaskPermissionDenied as e:
            # An attach acts on the run it found, so the refusal is its answer. A read or a start ranks the rung
            # after an earlier publication: the refusal is held at the rung's place, as the ambiguity it replaces
            # was, and is raised only when the caller reaches it
            if unattended:
                raise
            e.rung, e.teamId = rung, team_id
            return None, e
        except TaskError as e:
            # Several live sources of the published version itself: the caller names one
            if e.code != TaskError.SOURCE_REQUIRED:
                raise
            return None, e

    async def _walk_by_default(
        self,
        parsed: Address,
        account_info: AccountInfo,
        require: Optional[str],
        live_only: bool,
        rungs: List[str],
        plan: RungPlan,
        *,
        unattended: bool = False,
        expect_pin: Optional[Pin] = None,
        reads: Optional[_BareNameReads] = None,
        passes_over: Optional[Callable[[TaskControl], bool]] = None,
    ) -> Tuple[Optional[TaskControl], Optional[Tuple[Pin, ...]]]:
        """
        ``_walk_rungs`` with a two-segment address read as each publishing rung's default source.

        A bare name means the default source of the version a rung publishes (``_published_default``): on
        that rung only the default's run answers, and its other live sources are reached by naming them.
        The publications and an artifact are read only for a rung that has controls under the bare name:
        the walk stops there before checking any of them (``_DefaultUnread``), the rung's default is read,
        and the walk runs again over the same rungs, in the same order, with the same checks. Where no
        default is known the live sources decide as before (one answers, several raise
        ``TASK_SOURCE_REQUIRED``): on ``@spec``, whose run keeps no author's default once started
        (``_admit_spec`` stamps the run's own source on its pipeline), on a rung that publishes nothing,
        for a publication with several sources and no default, and, on an attach, for a publication
        whose artifact cannot be read and, on an attach that names no version, for publications that
        cannot be read at all. On ``@team`` the default is the one of the team the walk stopped
        at, a later team's included (``resolve_pins`` gives the first publishing team's alone). A ``:N``
        call on the rung's published version (``expect_pin``) means that version's default, among
        that version's runs, read from the publication the call read for it even when the rung has been
        promoted or withdrawn since. An address that names its source walks as given.

        Args:
            parsed: The parsed address.
            account_info: The request's account.
            require: The permission the request needs.
            live_only: Consider only live (or dormant) controls.
            rungs: Filled with the rungs the last walk tried, in order.
            plan: The rungs (and, on ``@team``, the teams) to walk.
            unattended: An attach: fall back to the run with no caller (``_walk_rungs``), and read a
                publication whose artifact cannot be read as one with no default (with no ``expect_pin``,
                publications that cannot be read as well).
            expect_pin: The publication a ``:N`` call read: the walk is held to its version
                (``_walk_rungs``), and on its rung its version's default is the bare name's meaning.
            reads: What the request has read so far, shared by its walks and filled by this one; None
                reads afresh.
            passes_over: The runs every walk takes as not registered (``_walk_rungs``).

        Returns:
            The control the walk resolved (or None), and the plan's publications when the request has
            read them (None when it has not).

        Raises:
            TaskError: TASK_SOURCE_REQUIRED.
            PermissionError: No permission, or outside the key's endpoints scope.
            StorageError: A start or a read on a publication whose artifact cannot be read.
            Exception: The failed read of the publications themselves, except on an attach that names no
                version.
        """
        # The version the call is held to, when it names one
        expect_version = expect_pin.version if expect_pin is not None else None

        # An address that names its source has no default to read
        if parsed.source is not None:
            control = self._walk_rungs(
                parsed,
                account_info,
                require,
                live_only,
                rungs,
                plan,
                unattended,
                expect_version,
                passes_over=passes_over,
            )
            return control, None

        async def _pins_of(published: Tuple[str, ...], teams: Tuple[str, ...]) -> Tuple[Pin, ...]:
            """
            The serving publications of ``published`` (on ``@team``, of ``teams``) under the bare name.

            An unversioned attach reads registered runs only, and before it learned what a bare name means it
            read none: a lookup that fails there (the publication rows cannot be read) leaves every rung's
            default unknown, so the live sources decide, as for an artifact that cannot be read
            (``_published_default``). A start, a read and a call naming its version surface the failure.

            Raises:
                TaskError, PermissionError: The lookup's refusals, on every verb.
                Exception: The failed lookup, except on an unversioned attach.
            """
            try:
                found = await resolve_pins('pipe', account_info, build_address(*parsed), rungs=published, teams=teams)
            except (TaskError, PermissionError):
                raise
            except Exception as e:
                if not unattended or expect_pin is not None:
                    raise
                # Not remembered beyond this request: the next request reads the rows again
                warning(
                    f'The publications of {build_address(*parsed)} could not be read ({e}); '
                    f'a bare name is read as having no default source'
                )
                return ()
            return tuple(found.pins)

        # Each pass reads the default of the one rung the walk stopped at; a rung is read once per request,
        # so the passes are bounded by the plan's rungs. A call held to the published version means that
        # version's default as an unpinned call does, among its runs alone
        if reads is None:
            reads = _BareNameReads()
        while True:
            try:
                control = self._walk_rungs(
                    parsed,
                    account_info,
                    require,
                    live_only,
                    rungs,
                    plan,
                    unattended,
                    expect_version,
                    defaults=reads.defaults,
                    passes_over=passes_over,
                )
                return control, reads.pins
            except _DefaultUnread as unread:
                slot = unread.slot

            # The plan's publications, read once per request (none known after a failed read on an attach)
            if reads.pins is None:
                reads.pins = await _pins_of(plan.published, plan.teams)

            # The rung's default: none for a rung that publishes nothing (on @team, the team the walk stopped at)
            rung, team_id = slot
            pin = next(
                (
                    p
                    for p in reads.pins + reads.later_teams
                    if p.rung == rung and (rung != 'team' or p.deployment.team == team_id)
                ),
                None,
            )

            # @team's publications hold the first publishing team's alone: a later team the walk stopped at (the
            # caller runs its publication and not the earlier one's) is read for itself, so its own default
            # decides there, as it does for an address rooted at that team. With no @team publication at all, no
            # team of the plan publishes
            if pin is None and rung == 'team' and any(p.rung == 'team' for p in reads.pins):
                later = await _pins_of(('team',), (team_id,))
                reads.later_teams += later
                pin = next(iter(later), None)

            # A call held to a version means that version's default on the rung it read: the publication the call
            # read decides, whatever the rung publishes by now (a promotion or a withdrawal since leaves that
            # version's artifact, and so its default, as it was)
            if expect_pin is not None and slot == (expect_pin.rung, expect_pin.deployment.team):
                pin = expect_pin
            reads.defaults[slot] = (
                await self._published_default(pin, parsed, attach=unattended) if pin is not None else None
            )

    async def _published_default(self, pin: Pin, parsed: Address, *, attach: bool = False) -> Optional[str]:
        """
        The default source of the version ``pin`` publishes: what a bare name means on its rung.

        Read from the publication's artifact by the one source decision a publication answers by
        (``_artifact_source``), never from a live run's pipeline, whose ``source`` is the source that
        run was started on. A version's artifact never changes, so its default is read once per process
        (``_default_sources``, up to ``DEFAULT_SOURCE_CACHE_SIZE`` versions).

        Args:
            pin: The serving publication.
            parsed: The parsed two-segment address (no source: the default does not depend on it).
            attach: An attach (a stop, a monitor, a status), which reads registered runs only: an
                artifact that cannot be read yields no default rather than refusing the call.

        Returns:
            The artifact's ``source``, else its one marked source; None when it has several sources
            and no default, or, on an attach, when the artifact cannot be read.

        Raises:
            StorageError: The artifact cannot be read (a missing version or file, a sha256 mismatch), on a
                start or a read: the publication that would answer it is broken, and the call says so.
        """
        # Deferred: the account singleton loads after this module
        from ai.account import account

        # Step 1: a version whose default was read before answers from memory; using it keeps it from
        # being the next to leave
        deployment = pin.deployment
        key = (deployment.org_id, deployment.project_id, pin.version)
        if key in _default_sources:
            _default_sources.move_to_end(key)
            return _default_sources[key]

        # Step 2: the artifact. An attach never read one before it learned what a bare name means, so a
        # broken artifact must not refuse a stop or a status of the caller's run: there it means no default
        # is known, and the live sources decide. A start or a read surfaces the error, as the publication's
        # own start would. The failure is logged without the artifact and never remembered, so a repaired
        # artifact is read on the next call
        try:
            pipeline = await account.deployments_artifact(deployment.org_id, deployment.project_id, pin.version)
        except StorageError as e:
            if not attach:
                raise
            warning(
                f'The artifact of {deployment.project_id} v{pin.version} could not be read ({e}); '
                f'a bare name on its @{pin.rung} publication is read as having no default source'
            )
            return None

        # Step 3: the default, by the one source decision a publication answers by
        source, _present = self._artifact_source(pipeline, parsed)

        # Step 4: remember it, the least recently used version leaving once the bound is passed
        _default_sources[key] = source
        while len(_default_sources) > DEFAULT_SOURCE_CACHE_SIZE:
            _default_sources.popitem(last=False)
        return source

    def _walk_rungs(
        self,
        parsed: Address,
        account_info: AccountInfo,
        require: Optional[str],
        live_only: bool,
        rungs: List[str],
        plan: RungPlan,
        unattended: bool = False,
        expect_version: Optional[int] = None,
        defaults: Optional[Dict[Tuple[str, str], Optional[str]]] = None,
        passes_over: Optional[Callable[[TaskControl], bool]] = None,
    ) -> Optional[TaskControl]:
        """
        One walk of the plan's rungs over the registry indexes: the first hit, verified, or None.

        Every probe is an index lookup (plan 3.2), never a registry walk:
        ``@spec``/``@me``/``@public`` are one name-index probe each
        (``<rung>.<userId>.<address>``), ``@team`` is one probe per team in
        the plan (``team.<teamId>.<userId>.<address>``: the caller's OWN
        control of that team's publication; first hit wins, the order is
        total, so there is no ambiguity), ``@org`` one probe
        (``org.<orgId>.<userId>.<address>``), and a two-segment address first
        reads the pipe's registered sources. The cost is O(caller's teams x
        sources) whatever the registry holds. With ``defaults``
        (``_walk_by_default``) a two-segment address is the default source of
        the version each rung publishes: on such a rung only that source's run
        answers. Where no default is known (``@spec``, a rung that publishes
        nothing, a publication with several sources and no default) it
        resolves when exactly one source answers; several raise
        ``TASK_SOURCE_REQUIRED``. A run with no caller (a schedule, a
        run-now) is under ``-`` in its key and never answers a caller's data
        request; an attach (``unattended``: a monitor, a stop) falls back to
        it on the team and org rungs when the caller has no control of their
        own there, for a caller who may watch that run (plan 8.3: the team's
        members with ``task.monitor``, the org's admins). A caller whose own
        controls there are all of another source than the rung's default
        gets no fallback: a start by the bare name would start the default
        under their name, never answer with the unattended run, so the
        attach finds no run of theirs, and their run is reached by naming
        its source.

        Args:
            parsed: The parsed address.
            account_info: The request's account.
            require: The permission the request needs.
            live_only: Consider only live (or dormant) controls.
            rungs: Filled with the rungs this walk tried, in order.
            plan: The rungs (and, on ``@team``, the teams) to walk.
            unattended: An attach: on the team and org rungs, fall back to the
                run with no caller (a schedule, a run-now).
            expect_version: A ``:N`` call's version (the rung's published
                one): controls of any other version are passed over before
                the source is chosen, so version 1's live sources never make
                a source-less call on version 2 ambiguous.
            defaults: For a two-segment address, the default source of each
                rung read so far, keyed ``(rung, team id or '')``; None (no
                default) where the rung publishes nothing or its publication
                names no default. None walks every source, as an address with
                its source and ``@spec`` always do.
            passes_over: Runs taken as not registered, before any rung's run
                is chosen (a read's withdrawn runs, ``_candidates``): the walk
                goes on past them, and they count among no rung's sources.

        Returns:
            The control the first answering rung resolved, or None.

        Raises:
            TaskError: TASK_SOURCE_REQUIRED.
            PermissionError: No permission, or outside the key's endpoints scope.
            _DefaultUnread: With ``defaults``, a rung that has controls under
                the two-segment address and whose default is not in it yet.
        """
        registry = self._task_control
        endpoints = getattr(account_info, 'endpoints', None)
        user_id = account_info.userId
        address = build_address(*parsed)
        rungs.clear()

        # Step 1: the full addresses: the one given, or one per registered source
        if parsed.source is not None:
            addresses = [address]
        else:
            sources = registry.sources_of(parsed.developer_id, parsed.pipe_id)
            addresses = [build_address(parsed.developer_id, parsed.pipe_id, source) for source in sources if source]

        def _usable(control: Optional[TaskControl]) -> bool:
            return (
                control is not None
                and (control.live or not live_only)
                and (expect_version is None or control.version == expect_version)
                and (passes_over is None or not passes_over(control))
            )

        def _pick(candidates: List[TaskControl], rung: str, team_id: str = '') -> Optional[TaskControl]:
            """One control, or the source-required error (naming its rung and team) when several sources answer."""
            if not candidates:
                return None
            if len(candidates) > 1:
                sources = sorted({c.source for c in candidates})
                raise TaskError(
                    TaskError.SOURCE_REQUIRED,
                    f'{address!r} has several live sources ({", ".join(sources)}); name one',
                    address=address,
                    sources=sources,
                    rung=rung,
                    teamId=team_id,
                )
            return candidates[0]

        def _narrowed(found: List[TaskControl], rung: str, owner_id: str) -> List[TaskControl]:
            """``found`` held to the rung's default source when the address names none and ``defaults`` is given."""
            # An address with its source, a walk without defaults, and @spec (no publication) keep every source
            if defaults is None or parsed.source is not None or rung == 'spec' or not found:
                return found
            # The rung's default is read before any of its controls is checked or chosen
            slot = (rung, owner_id if rung == 'team' else '')
            if slot not in defaults:
                raise _DefaultUnread(slot)
            # No default to read: every live source stays a candidate, and several still need a name
            default = defaults[slot]
            if default is None:
                return found
            return [c for c in found if c.source == default]

        # The rungs (rung, owner id) where the caller has controls of their own, none of the default source
        narrowed_away: Set[Tuple[str, str]] = set()

        def _exact(rung: str, owner_id: str) -> Optional[TaskControl]:
            """The caller's own control on ``rung`` under ``owner_id``: one index probe per full address, the most recent usable one."""
            found = []
            for a in addresses:
                usable = [c for c in registry.lookup(control_key(rung, owner_id, a, user_id)) if _usable(c)]
                if usable:
                    found.append(usable[0])
            # A caller whose own runs here are all of another source than the default is marked, so the
            # attach's fallback to the unattended run is not taken on this rung
            own = _narrowed(found, rung, owner_id)
            if found and not own:
                narrowed_away.add((rung, owner_id))
            return _pick(own, rung, owner_id if rung == 'team' else '')

        def _no_caller(rung: str, owner_id: str) -> Optional[TaskControl]:
            """
            The run with no caller on ``rung`` under ``owner_id`` (a schedule, a run-now) the caller may watch.

            An attach's fallback. Visibility is checked before the source
            choice, so runs the caller may not watch never make a
            two-segment address ambiguous.
            """
            if not unattended:
                return None
            found = []
            for a in addresses:
                usable = [
                    c
                    for c in registry.lookup(control_key(rung, owner_id, a, ''))
                    if _usable(c) and resolve_run_permissions(account_info, c)
                ]
                if usable:
                    found.append(usable[0])
            return _pick(_narrowed(found, rung, owner_id), rung, owner_id if rung == 'team' else '')

        # Step 2: @spec, the caller's own presence. Attach-only, and skipped
        # for a scoped (machine) credential.
        if endpoints is None and 'spec' in plan.rungs:
            rungs.append('@spec')
            control = _exact('spec', user_id)
            if control is not None:
                return self._verify_control(control, account_info, require)

        # Step 3: @me, the caller's personal (user-owned) deployment run
        if 'me' in plan.rungs:
            rungs.append('@me')
            control = _exact('me', user_id)
            if control is not None:
                check_endpoint_scope(endpoints, control.address)
                return self._verify_control(control, account_info, require)

        # Step 4: @team, the plan's teams in order (the caller's team order,
        # a rooted address's one team, or a scoped key's frozen team): the
        # caller's own control of each team's publication, one probe per team
        # and address; the team's other callers and its unattended runs are
        # under other keys and never answer
        if 'team' in plan.rungs:
            rungs.append('@team')
            for team_id in plan.teams:
                # The unattended run answers an attach only where the caller has no run of their own
                control = _exact('team', team_id)
                if control is None and ('team', team_id) not in narrowed_away:
                    control = _no_caller('team', team_id)
                if control is not None and resolve_run_permissions(account_info, control):
                    check_endpoint_scope(endpoints, control.address)
                    return self._verify_control(control, account_info, require)

        # Step 5: @org, the caller's own control of the active org's publication
        if 'org' in plan.rungs:
            rungs.append('@org')
            org_id = str((getattr(account_info, 'organization', None) or {}).get('id') or '')
            control = _exact('org', org_id) if org_id else None
            if control is None and org_id and ('org', org_id) not in narrowed_away:
                # The run with no caller answers only a caller who may watch it
                # (the org's admins, plan 8.3; _no_caller filters by it) and has
                # no run of their own here; anyone else falls through
                control = _no_caller('org', org_id)
            if control is not None:
                check_endpoint_scope(endpoints, control.address)
                return self._verify_control(control, account_info, require)

        # Step 6: @public, the caller's own control on a store publication
        if 'public' in plan.rungs:
            rungs.append('@public')
            control = _exact('public', user_id)
            if control is not None:
                check_endpoint_scope(endpoints, control.address)
                return self._verify_control(control, account_info, require)
        return None

    @staticmethod
    def _not_registered(address: str, rungs_tried: List[str], plan: RungPlan) -> TaskError:
        """
        The not-found error: the address and the rungs ACTUALLY tried (plan 3.8).

        A rooted address names its one rung as the caller wrote it
        (``@Development``, ``=team/<tid>``, ``@me``), tried or not: a scoped
        key's ``@spec/`` walks nothing and is still refused naming ``@spec``.
        """
        tried = [plan.root] if plan.root else list(rungs_tried)
        return TaskError(
            TaskError.NOT_REGISTERED,
            f'Your pipeline is not running ({address!r}; tried {", ".join(tried)})',
            address=address,
            rungsTried=tried,
        )

    def _check_engine_available(self, control: TaskControl) -> TaskControl:
        """
        Tell a holder, once, that an operator stopped its engine.

        ``rrext_engine_stop`` stops an engine regardless of holds and marks
        every holder. The first request that resolves such a control gets
        ``TASK_ENGINE_UNAVAILABLE`` and the control is dropped, so the next
        call re-resolves (plan 3.8, 7.2). Its holds go by the hold rule in
        the background (``_release_holds_soon``): an engine it held last,
        an engine it still drained included, stops rather than waiting for
        its inactivity timer.

        Args:
            control: The control the rungs resolved.

        Returns:
            ``control`` when its engine was not stopped out from under it.

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE with ``address``, ``engineKey``
                and ``reason``.
        """
        told = self._engine_unavailable.get(control.key)
        if told is None:
            # A deployment revoked, or a team or org of the run deleted, after
            # this control was registered (or after its state was read by the
            # dispatch that started it) is the kill switch catching a control
            # the release pass did not reach
            revoked = self._revoked_after(control, control.registered_at)
            if revoked is None:
                return control
            told = (control.task.engine_key if control.task is not None else '', revoked)
        engine_key_value, reason = told

        # The control goes now; its holds by the one hold rule, which may
        # stop an engine and so cannot run on this synchronous path, and then
        # the dashboard hears it removed, as from ``remove_task``. One
        # already gone is left alone: a subscription made since waits for the
        # address's next run (``remove_task``), and its removal was told
        if self._task_control.get(control.key) is control:
            self.note_cut(control, reason)
            self._forget_control(control, keep_hold=True)
            self._in_background(self._removed(control, reason), f'Removing task "{control.id}"')
        raise TaskError(
            TaskError.ENGINE_UNAVAILABLE,
            f'The engine serving {control.address!r} was stopped ({reason}); call again to re-resolve',
            address=control.address,
            engineKey=engine_key_value,
            reason=reason,
        )

    @staticmethod
    def _artifact_source(pipeline: Dict[str, Any], parsed: Address) -> Tuple[Optional[str], bool]:
        """
        The source an address names on a pinned artifact, and whether the artifact has it.

        THE one source decision a publication answers by, in a ``start``
        (``_start_from_pin``) and a ``read`` (``_read_pin``) alike: the
        address's own source segment, else the artifact's default
        ``source``, else its one implied source.

        Args:
            pipeline: The pinned artifact.
            parsed: The parsed address.

        Returns:
            ``(source, present)``: ``source`` is None when the artifact has
            several sources and no default (or none at all); ``present`` is
            whether a component of that id is in the artifact.
        """
        source = parsed.source or pipeline.get('source')
        if not source:
            try:
                source = resolve_implied_source(pipeline)
            except MultipleSourcesError:
                source = None
        if not source:
            return None, False
        components = [c for c in pipeline.get('components') or [] if isinstance(c, dict)]
        return source, source in {c.get('id') for c in components}

    @staticmethod
    def _drives_itself(
        components: List[Dict[str, Any]], source: str, nodes: Optional[Dict[str, Dict[str, Any]]] = None
    ) -> bool:
        """
        Whether an artifact's entry source drives itself (a listener or a scan), read as its engine will read it.

        The kind is the one the engine's shape is keyed by
        (``provider_source_kind``, through ``interfaces.source_kind``: a
        service that declares no ``sourceKind`` is a scan). It is read from
        the provider's service alone, never by resolving the stored config: a
        config the schema no longer accepts (a legacy key an older artifact
        still holds) does not turn a request source into a self-driven one.
        A source whose kind cannot be read here (an unknown provider, a
        provider named through a variable that only the start resolves)
        counts as one that drives itself: the start's permission is then the
        stricter one, never the looser.

        Args:
            components: The artifact's components.
            source: The entry source's component id.
            nodes: The resolved nodes (``node_store.resolve``) the source's provider is read from when the
                engine does not have it; None reads it from the nodes the request being served resolved.

        Returns:
            True for a listener or a scan, or a source whose kind cannot be read.
        """
        component = next((c for c in components if c.get('id') == source), None)
        if component is None:
            return True
        provider = str(component.get('provider') or '')
        try:
            if nodes is None:
                kind = provider_source_kind(provider)
            else:
                with node_store.using(nodes):
                    kind = provider_source_kind(provider)
        except Exception:
            return True
        return kind != CONST_REQUEST_SOURCE_KIND

    @staticmethod
    def _require_control_of_self_driven(
        control: TaskControl, shape: EngineShape, account_info: Optional[AccountInfo]
    ) -> None:
        """
        Refuse a caller without ``task.control`` a team-rung spec whose source drives itself, as the spec was built.

        ``_start_from_pin`` reads the source's kind before its awaits, from the node version the rail served
        the caller then. The spec is built later (``_build_spec``), from the version the rail serves at that
        moment: a node promoted in between may have turned a request source into a listener or a scan. This
        reads the kind the engine is keyed by (``EngineShape.self_driven``), from the very nodes the run is
        handed, so a start's permission is checked against what runs. (A repoint moves no run to such a
        spec at all: ``_repoint_superseded``.)

        Args:
            control: The control the spec was built on (its rung and owner set).
            shape: What ``_build_spec`` answered for it.
            account_info: The caller the spec was built for, or None for a run with no caller.

        Raises:
            PermissionError: The source drives itself and the caller has no ``task.control`` on the team.
        """
        if not shape.self_driven or control.rung != 'team' or account_info is None:
            return
        if 'task.control' not in resolve_task_permissions(account_info, control.owner_id):
            raise PermissionError("Permission 'task.control' denied for this task")

    async def _read_pin(self, pin: Pin, parsed: Address) -> Optional[Dict[str, Any]]:
        """
        The pinned artifact when ``pin`` answers a ``read`` of ``parsed``; None when it yields.

        A read takes the source decision a start takes (``_artifact_source``):
        an artifact without the source the address names yields, and the
        next candidate answers, exactly as ``_start_from_pin`` yields. An
        artifact with several sources and no default answers the read (its
        interface map names the sources to choose from) where a start of the
        same publication asks for one (``TASK_SOURCE_REQUIRED``).

        Args:
            pin: The serving publication.
            parsed: The parsed address.

        Returns:
            The artifact, or None when it has no such source.
        """
        # Deferred: the account singleton loads after this module
        from ai.account import account

        deployment = pin.deployment
        pipeline = await account.deployments_artifact(deployment.org_id, deployment.project_id, pin.version)
        source, present = self._artifact_source(pipeline, parsed)
        if source is not None and not present:
            return None
        return pipeline

    async def _start_from_pin(
        self,
        pin: Pin,
        parsed: Address,
        account_info: AccountInfo,
        require: Optional[str],
        *,
        pinned: bool = False,
        state_epoch: Optional[float] = None,
    ) -> Tuple[Optional[TaskControl], bool]:
        """
        The caller's control on ``pin``'s rung: attached when live, else started from the artifact.

        The start reuses the deploy-run dispatch (``start_server_task_as_team``,
        the path ``cmd_pipe``'s ``deploy.run`` and the scheduler take) with
        ``trigger='submit'``. Every control runs for exactly ONE caller, and
        its row of the rung table (``caller_attribution``, plan 8.3) decides
        everything else: the owner (the caller on ``@me`` and ``@public``, the
        answering team on ``@team``, the org on ``@org``), the payer (the
        caller's org), the ledger user (the caller) and team (the billing
        stamp on ``@me``, the answering team on ``@team``, none on ``@org``
        and ``@public``), and the environment (the caller's org, home team
        and user on every rung). Its index key names the caller on the team
        and org rungs, so two members calling one team publication hold two
        controls, each with its own environment. Its ``DeploymentRef`` is the
        pinned publication's (so the publisher's disable/remove releases it)
        and its ``version`` the pinned version. The ttl is policy
        (``CONST_DEFAULT_TTL``): a name call never sets it (plan 1).

        Args:
            pin: The serving publication (its ``version`` the one to run).
            parsed: The parsed address.
            account_info: The request's account.
            require: The permission the request needs.
            pinned: True when ``pin.version`` was named by the call and is not
                the rung's published version (plan 3.2): the control's index
                key carries it.
            state_epoch: When the caller read ``pin`` as enabled (before any
                await that followed); a disable or remove since then refuses
                the control at registration. None: now.

        Returns:
            The control (None when the pinned artifact has no such source)
            and True when this call started it.

        Raises:
            TaskError: TASK_SOURCE_REQUIRED (two-segment address, several
                sources and no default); TASK_NOT_REGISTERED when the version
                was deleted meanwhile; TASK_ENGINE_UNAVAILABLE when the
                caller's run is of another version and stays on it, or was
                withdrawn; or the engine could not start, for this call or
                for the one whose start it waited for.
            PermissionError: No permission on the team, outside the key's
                endpoints scope, or a scoped key on a publication that is not
                free.
            SubscriptionRequiredError: The caller's org has no subscription
                to a subscription-priced publication.
            ValueError: A personal deployment without its billing stamp.
        """
        # Deferred: the account singleton and the facade (which imports
        # TaskConn) load after this module
        from ai.account import account

        from .deploy_events import version_was_deleted
        from .task_server_facade import start_server_task_as_team

        # Step 1: the pinned artifact and the source the address names. The
        # pin was read as enabled before this moment; a disable/remove from
        # here on refuses the control at registration (plan 7.2)
        deployment = pin.deployment
        if state_epoch is None:
            state_epoch = time.monotonic()
        try:
            pipeline = dict(await account.deployments_artifact(deployment.org_id, deployment.project_id, pin.version))
        except StorageError as e:
            # Deleted since the call read the publication, by this process or another; what was heard here comes
            # first, as the history may not be readable now
            version = (deployment.org_id, deployment.project_id, pin.version)
            if version in self._versions_deleted:
                raise self._deleted_refusal(pin) from e
            if await version_was_deleted(*version):
                # Known here now, as the bus would have told it: the runs this process holds of it are refused too
                self.mark_version_deleted(*version)
                raise self._deleted_refusal(pin) from e
            raise
        # The store serves callers of every org, so a pipeline that declares
        # roots (team or org trees of its publisher) never runs there, however
        # the version was chosen (plan 2.5; the publish door refuses it too)
        if pin.rung == 'public' and pipeline.get('roots'):
            raise PermissionError(
                f'Version {pin.version} of {deployment.project_id} declares roots '
                f'({", ".join(map(str, pipeline["roots"]))}): @public does not run a pipeline that reaches team or org files'
            )
        components = [c for c in pipeline.get('components') or [] if isinstance(c, dict)]
        source, present = self._artifact_source(pipeline, parsed)
        if source is None:
            pipe_address = build_address(parsed.developer_id, parsed.pipe_id)
            raise TaskError(
                TaskError.SOURCE_REQUIRED,
                f'{pipe_address!r} has several sources and no default; name one',
                address=pipe_address,
                sources=sorted(str(c.get('id')) for c in components if (c.get('config') or {}).get('mode') == 'Source'),
            )
        if not present:
            return None, False
        address = build_address(parsed.developer_id, parsed.pipe_id, source)
        endpoints = getattr(account_info, 'endpoints', None)
        check_endpoint_scope(endpoints, address)
        # The source's node, as the rail serves it to the caller: what kind of source it is is its definition's
        source_component = next(c for c in components if c.get('id') == source)
        source_nodes = await node_store.resolve(account_info, {'component': source_component}, strict=False)
        self_driven = self._drives_itself(components, source, source_nodes)

        # Step 2: the run's row of the rung table, and a team member's permission
        attribution = caller_attribution(
            pin.rung, account_info, deployment=deployment, billing_stamp=pin.billing_team_id
        )
        if pin.rung == 'team':
            perms = resolve_task_permissions(account_info, attribution.owner_id)
            if not perms or (require and require not in perms):
                raise TaskPermissionDenied(f'Permission {require or "task"!r} denied for this task')
        key = control_key(
            pin.rung, attribution.owner_id, address, attribution.caller_id, pin.version if pinned else None
        )

        # Step 3: the store gate, with the publication in hand and before any
        # engine starts (plan 0 S9/S10): the listing of the pinned version
        # refuses a scoped key and a caller with no subscription. The caller's
        # org is read as the account states it: an account that names none is
        # never taken for the publisher's
        listing = await listing_of(account, deployment.org_id, deployment.project_id, pin.version)
        store_gate.require_account_key(listing, endpoints, address)
        caller_org = attribution.org_id
        asked = store_gate.needs_subscription(listing, pin.rung, caller_org, deployment.org_id)
        refusal = await store_gate.subscription_refusal(
            listing,
            rung=pin.rung,
            caller_org=caller_org,
            publisher_org=deployment.org_id,
            pipe_name=deployment.project_id,
            address=address,
        )
        if refusal is not None:
            raise refusal
        confirmed_at = time.monotonic() if asked else 0.0

        # Step 4: one start per index key; a concurrent request attaches. Only
        # a control of the version this pin runs answers. The published
        # version's key carries no version (plan 7.5), so after a promotion the
        # caller's run of the previous version still holds the key: it is
        # repointed to this version in place, lazily, on this call (plan 7.2,
        # _repoint_superseded), and its requests still open finish on what they
        # opened on. A source that drives itself (a listener, a poller, a scan)
        # is not repointed: a call to it is refused until it is stopped
        async with AsyncExitStack() as held:
            gate, failed_meanwhile = await held.enter_async_context(self._engines.control_start_lock(key, pin.version))
            running = [c for c in self._task_control.lookup(key) if c.live]
            existing = next((c for c in running if c.version == pin.version), None)
            if existing is not None:
                return await self._available(self._verify_control(existing, account_info, require)), False
            # The start this call waited behind was of this version, and its engine failed: that is this call's
            # answer too. Starting it again would fail the same way, one waiting call after another
            if failed_meanwhile is not None:
                raise _own_copy(failed_meanwhile)
            if running:
                superseded = running[0]
                left = ''
                # The run as it is and the version it would move to: either driving itself keeps it on its version
                was_self_driven = self._drives_itself(
                    (superseded.pipeline or {}).get('components') or [],
                    source,
                    {**superseded.platform_nodes, **superseded.nodes},
                )
                if not self_driven and not was_self_driven:
                    repointed, left = await self._repoint_superseded(
                        superseded, pin, parsed, {**pipeline, 'source': source}, listing, confirmed_at, account_info
                    )
                    if repointed is not None:
                        return await self._available(self._verify_control(repointed, account_info, require)), False
                    until = 'once that run stops or idles out'
                else:
                    if was_self_driven:
                        # A run that drives itself on a deleted version is refused by name as by its id: with the
                        # deleted version's code, and the advice to stop it first
                        self.refuse_deleted(superseded)
                    until = (
                        'once that run is stopped: it drives itself (a listener, a poller or a scan), so a call '
                        'does not move it; stop it and call it again to run the new version'
                    )
                refused = TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    f'Version {superseded.version} of {address!r} still runs on the {pin.rung} rung; '
                    f'version {pin.version} answers {until}',
                    address=address,
                    engineKey=getattr(superseded.task, 'engine_key', '') or '',
                    reason='superseded',
                    version=superseded.version,
                )
                # The rung may have stopped serving the source since the call read it, before the withdrawal is
                # stamped: the call may then look for another copy. Or it published another version while the run was
                # being moved (``left``): the call then looks at the same rung again, if it named it. Read once the
                # start gate is left, so the calls queued behind it wait for no store read
                await held.aclose()
                why = await self._no_longer_serves(pin, parsed, source, account_info) or left
                if why:
                    refused.left_copy = (
                        self._left_on_its_rung(pin, why) if left else LeftCopy(self.copy_label(pin), why)
                    )
                raise refused
            # Starting a listener or a scan is controlling a task: on the team
            # rung it needs task.control on the pipe's team, whatever the
            # request asks for. A request source answers the request's own
            # permission (task.data), as before. Checked here, at the start:
            # a caller's control already running is attached to above
            if self_driven and pin.rung == 'team':
                if 'task.control' not in resolve_task_permissions(account_info, attribution.owner_id):
                    raise TaskPermissionDenied("Permission 'task.control' denied for this task")
            pipeline['source'] = source
            try:
                started = await start_server_task_as_team(
                    self,
                    pipeline,
                    attribution=attribution,
                    deployment=deployment,
                    deployment_epoch=state_epoch,
                    trigger='submit',
                    ttl=CONST_DEFAULT_TTL,
                    developer_id=parsed.developer_id,
                    version=pin.version,
                    pinned=pinned,
                    caller_account=account_info,
                    listing=listing,
                )
            except Exception as error:
                # An engine that failed to start (start_task says so) answers the calls waiting here as well
                if getattr(error, 'engine_failed', False):
                    gate.note_failure(pin.version, error)
                raise

        # Step 5: the started control, checked like any other hit; the
        # subscription just confirmed stands for its allow window
        control = self._verify_control(self.control_by_key(started), account_info, require)
        control.subscription_allowed_at = confirmed_at
        return control, True

    @staticmethod
    async def _publication_now(pin: Pin, parsed: Address, account_info: AccountInfo) -> Optional[Pin]:
        """The publication on ``pin``'s rung and deployment, read again; None when it serves nothing there now."""
        pins = await resolve_pins(
            'pipe',
            account_info,
            build_address(parsed.developer_id, parsed.pipe_id),
            rungs=(pin.rung,),
            teams=(pin.deployment.team,) if pin.rung == 'team' else None,
        )
        return next((p for p in pins.pins if p.rung == pin.rung and p.deployment == pin.deployment), None)

    async def _no_longer_serves(self, pin: Pin, parsed: Address, source: str, account_info: AccountInfo) -> str:
        """
        Why ``pin``'s rung stopped serving ``source`` since ``pin`` was read, or '' while it still does.

        Args:
            pin: The publication as the call read it.
            parsed: The parsed address.
            source: The source the call runs.
            account_info: The caller's account.

        Returns:
            The reason for the server log, or ''. A store that cannot be read says nothing: the caller's own
            refusal stands.
        """
        try:
            current = await self._publication_now(pin, parsed, account_info)
            if current is None:
                return 'it was unpublished or disabled'
            if current.version != pin.version and await self._read_pin(current, parsed._replace(source=source)) is None:
                return f'v{current.version} replaced it and has no source "{source}"'
        except StorageError as e:
            self.debug_message(f'Whether {self.copy_label(pin)} still serves "{source}" could not be read: {e}')
        return ''

    async def _repoint_superseded(
        self,
        control: TaskControl,
        pin: Pin,
        parsed: Address,
        pipeline: Dict[str, Any],
        listing: Optional[Listing],
        confirmed_at: float,
        account_info: AccountInfo,
    ) -> Tuple[Optional[TaskControl], str]:
        """
        Put the rung's published version on the caller's run of an earlier one, IN PLACE (plan 7.2's lazy repoint).

        The published version's index key carries no version, so after a promotion the caller's control of the
        previous version still holds it. The call that reads the new version repoints that control instead of
        being refused: the control keeps its id, its registry entry and its monitors, and takes the new version's
        artifact as a restart takes a new spec (``_build_spec`` on an ``identity_copy``, then ``_apply_spec``), so
        nothing is started and no open request is cancelled. Requests open on the old version finish on what they
        opened on (its IGlobals on the same engine, or its engine draining when the shape changed), and their
        usage keeps the old version; requests opened after it are the new version's. The payer and the app do not
        change: it is the same publication.

        Repointed only while the rung still publishes ``pin.version``, read again here before the new version's
        checks and once more after them, with no await before the move: a call whose rung published another
        version meanwhile (a rollback) repoints nothing, and looks at the rung again. A failure of the new
        version's checks raises and leaves the control on its version, unless the rung has left that version.
        A store that cannot be read before the checks, or once more after them, fails the call (``StorageError``)
        and moves nothing: a run is never put on a version its rung was not read to publish after the checks. Only
        the read made after FAILED checks goes on without it, since the checks' own refusal is the answer then.
        Each move is recorded in the run's log, with who, the control, and both versions (``_record_move``).

        Args:
            control: The caller's live control of another version, under the key.
            pin: The rung's publication, its ``version`` the one to run.
            parsed: The parsed address.
            pipeline: The new version's artifact, its source set.
            listing: The new version's store listing, whose gate the call already passed.
            confirmed_at: When the call's subscription was confirmed (0.0 when none was asked).
            account_info: The caller's account.

        Returns:
            The repointed control and ''; or None and why the call looks again (the rung no longer publishes
            ``pin.version``, or the run ended meanwhile); or None and '' when the version's source, as its spec
            was built, drives itself.

        Raises:
            TaskError, PermissionError, ValueError: The new version's spec is refused, or the control is ending.
            StorageError: The rung could not be read again; the control stays on its version.
        """
        # Step 1: the rung still publishes this version (the pointer may have moved again since the call read it)
        left = await self._left_version(pin, parsed, account_info)
        if left:
            return None, left

        # Step 2: the new version's spec, checked by the start's own checks on a copy of the control's identity:
        # nothing of the control is touched until they pass. Its run's own threads, arguments and trace level are
        # kept; its declared roots resolve through the caller, as a start of the version would
        old_version = control.version
        candidate = control.identity_copy()
        candidate.pipeline = pipeline
        candidate.version = pin.version
        candidate.listing = listing or Listing()
        try:
            self._admit_spec(candidate)
            shape = await self._build_spec(
                candidate,
                self._spec_launch_args(control),
                owner_account=account_info,
                told=account_info,
            )
        except Exception as error:
            # A version that fails its checks and was rolled back meanwhile is not the call's any more
            try:
                left = await self._left_version(pin, parsed, account_info)
            except StorageError:
                left = ''
            if left:
                self.debug_message(
                    f'{self.copy_label(pin)} of "{control.address}" failed its checks, and {left}: {error}'
                )
                return None, left
            raise
        # The caller read the source's kind before the awaits; the spec was built from the node the rail serves
        # now. A source that drives itself as built is not repointed, whoever calls: the call is refused as
        # superseded, and the version starts (with a start's permission check) once this run has stopped
        if shape.self_driven:
            return None, ''

        # Step 3: whatever holds the control's barrier finishes first (a restart, a submit's values, a request
        # telling its run began), then the rung is read once more: the checks above may have taken long enough for
        # its publisher to roll back. A read that fails raises: the call fails and the run stays where it is, rather
        # than move on a read made before the checks. Then the control as it is after the awaits; none follows before
        # the move
        while True:
            while control.restarting is not None:
                await control.restarting.wait()
            read_at = time.monotonic()
            left = await self._left_version(pin, parsed, account_info)
            if left:
                return None, left
            if control.restarting is None:
                break
        if self._task_control.get(control.key) is not control:
            return None, 'its run ended'
        self._refuse_stopping(control)
        if control.key in self._engine_unavailable:
            self._check_engine_available(control)
        if control.version == pin.version:
            # Another call repointed it meanwhile
            return control, ''

        # Step 4: the spec goes on the control in place, and with it the version and its listing, set first so no
        # await in the swap's teardown shows the new spec under the old version; the listeners hear of a move as
        # on a restart
        restarting = asyncio.Event()
        control.restarting = restarting
        try:
            control.version = pin.version
            control.listing = listing or Listing()
            control.subscription_allowed_at = confirmed_at
            # The bus lost its connection while the rung was read: that re-check saw the version the run was on
            if self._versions_gap_at > read_at:
                self._start_version_recheck([control])
            # Recorded (who, which control, from and to which version) before the swap awaits: the run can be removed
            # while its old engine stops, and that engine's log is still open now
            self._record_move(control, old_version, account_info)
            moved = await self._apply_spec(control, candidate, shape)
            if moved == 'engine':
                await self._announce_moved(control)
            elif not control.moved and control.task is not None and control.task.is_live:
                await self._announce_restarted(control)
        finally:
            restarting.set()
            if control.restarting is restarting:
                control.restarting = None
        self.debug_message(
            f'Task "{control.id}" repointed from version {old_version} to version {pin.version} '
            f'by {getattr(account_info, "userId", "") or "?"} ({moved})'
        )
        return control, ''

    async def _left_since_read(self, pin: Pin, parsed: Address, account_info: AccountInfo) -> Optional[LeftCopy]:
        """
        ``pin`` as a copy the call left, when its rung publishes another version or nothing now; else None.

        For a refusal by a promoted version, raised before the run is moved (``resolve_target``): the call then
        looks again, on the same rung when its name gives one. A store that cannot be read says nothing: the
        refusal stands.
        """
        try:
            why = await self._left_version(pin, parsed, account_info)
        except StorageError as e:
            self.debug_message(f'Whether the rung of {self.copy_label(pin)} still publishes it could not be read: {e}')
            return None
        return self._left_on_its_rung(pin, why) if why else None

    async def _left_version(self, pin: Pin, parsed: Address, account_info: AccountInfo) -> str:
        """Why a call leaves ``pin``'s version, its rung read now; '' while the rung still publishes it."""
        current = await self._publication_now(pin, parsed, account_info)
        if current is None:
            return 'it was unpublished or disabled'
        return '' if current.version == pin.version else f'its rung publishes v{current.version} now'

    def _record_move(self, control: TaskControl, old_version: Optional[int], account_info: AccountInfo) -> None:
        """
        One record in the run's log that the run was put on another version, and by whose call.

        Written now when the log is open, else when it next opens (``run_log.record_moves``).

        Args:
            control: The run, on its new version.
            old_version: The version it was on.
            account_info: The account of the call that moved it.
        """
        control.unlogged_moves.append(
            {
                'user': getattr(account_info, 'userId', '') or '',
                'controlId': control.key,
                'fromVersion': old_version,
                'toVersion': control.version,
            }
        )
        try:
            stream = (control.owner, control.project_id, control.source, control.run_kind, control.pinned_version)
            writer = live_writer(*stream)
        except (TypeError, ValueError):
            # A control whose identity is not string-shaped names no stream (TaskEngine._shared_run_log)
            writer = None
        record_moves(control, writer)

    def assign_port(self) -> int:
        """
        Allocate an available port from the managed pool.

        Returns the first port in the window that is neither already handed out
        nor rejected by a bind probe, so the child that receives the number on
        its command line can actually listen on it. OS-forbidden ports are
        cached; ports merely held by another socket are re-probed every call.

        Two consequences of probing without SO_REUSEADDR: on POSIX a port still
        in TIME_WAIT reads as in-use even though the child could bind it, so a
        just-released port is not handed straight back; and the sweep runs
        synchronously on the event loop, one socket()/bind()/close() per
        candidate. Both are acceptable at this window size.

        Returns:
            int: An available port number inside the configured window.

        Raises:
            RuntimeError: If no port in the window can be bound. The message
                names whichever cause accounts for most of the window.
        """
        base_port = self._config.get('base_port', 20000)
        window = self._config.get('port_window', 10000)

        # Port 0 means "any ephemeral port" to bind(), so it always probes free.
        # Above 65535 bind() raises OverflowError, not OSError.
        first_port = max(base_port, 1)
        last_port = min(base_port + window - 1, 65535)

        # Windows exclusion ranges come and go with Hyper-V, WSL and Docker, so
        # a cached verdict can outlive the reservation. Without a retry the
        # usable window could only ever shrink. One retry, never more.
        for attempt in range(2):
            num_allocated = num_occupied = num_reserved = num_unexpected = 0
            unexpected_errno = None

            # Skipped on a cached verdict rather than a live probe: only these
            # can be stale, so only these justify a retry.
            trusted_cache = 0

            # Snapshot: the list stays authoritative for release_port, but a
            # linear scan per candidate would make a full window quadratic.
            already_allocated = set(self._allocated_ports)

            for port in range(first_port, last_port + 1):
                if port in already_allocated:
                    num_allocated += 1
                    continue

                if port in self._reserved_ports:
                    num_reserved += 1
                    trusted_cache += 1
                    continue

                failure = self._probe_port(port)

                if failure is None:
                    self._allocated_ports.append(port)
                    if num_occupied or num_reserved or num_unexpected:
                        self.debug_message(
                            f'Assigned port {port}, having skipped {num_occupied} in use, '
                            f'{num_reserved} reserved and {num_unexpected} unexpected'
                        )
                    return port

                if failure == errno.EACCES:
                    self._reserved_ports.add(port)
                    num_reserved += 1
                elif failure == errno.EADDRINUSE:
                    num_occupied += 1
                else:
                    num_unexpected += 1
                    unexpected_errno = failure

            # A window exhausted by live probes has nothing stale to forget.
            if attempt or not trusted_cache:
                break

            self.debug_message(
                f'No port free in {first_port}-{last_port}; dropping {len(self._reserved_ports)} '
                f'cached OS reservations and probing again'
            )
            self._reserved_ports.clear()

        # Every failure was ours, not the pool's — an fd ceiling, say. Nothing
        # was learned about these ports, and the child has its own fd table, so
        # degrade to the old behaviour rather than refuse to launch.
        if num_unexpected and not num_occupied and not num_reserved:
            name = errno.errorcode.get(unexpected_errno, str(unexpected_errno))
            for port in range(first_port, last_port + 1):
                if port not in already_allocated:
                    self._allocated_ports.append(port)
                    self.debug_message(
                        f'Could not probe any port in {first_port}-{last_port} (errno '
                        f'{unexpected_errno} / {name}); assigning {port} unverified'
                    )
                    return port

        tallies = {
            'allocated': num_allocated,
            'occupied': num_occupied,
            'reserved': num_reserved,
            'unexpected': num_unexpected,
        }
        raise RuntimeError(self._no_ports_message(base_port, window, first_port, last_port, tallies, unexpected_errno))

    def release_port(self, port: int) -> None:
        """
        Release port back to available pool.

        Args:
            port: Port number to release
        """
        if port in self._allocated_ports:
            self._allocated_ports.remove(port)

    async def broadcast_server_event(
        self,
        type: EVENT_TYPE,
        event: Dict[str, Any],
        user_id: str = None,
        org_id: str = None,
    ) -> None:
        """
        Broadcast a server-level event to all connections subscribed via the '*' wildcard.

        Each connection's send is bounded (``CONST_EVENT_SEND_TIMEOUT``, R220): a
        client that stopped reading loses the event and holds back no other.

        Iterates over every active connection and calls send_server_event on each one.
        Delivery failures for individual connections are silently swallowed so that a
        single bad connection cannot interrupt the broadcast to others.

        Args:
            type (EVENT_TYPE): Event type bitmask used to filter subscribed connections.
                Only connections whose '*' subscription includes this bit will receive the event.
            event (Dict[str, Any]): Fully-formed DAP event payload to deliver.
                Expected keys: 'event' (str) and 'body' (Any).
            user_id (str, optional): When provided, restricts delivery to connections
                whose authenticated userId matches this value (tenant scoping).
            org_id (str, optional): When provided, restricts delivery to connections
                whose primary org matches this value (org scoping for billing events).
        """
        what = f'server event {event.get("event", "?")!r}'
        for conn_id, conn in list(self._connections.items()):
            try:
                await self._send_within(
                    conn_id, conn.send_server_event(type, event=event, user_id=user_id, org_id=org_id), what
                )
            except Exception as e:
                self.debug_message(f'Failed to broadcast server event to connection: {e}')

    async def push_account_update(self, user_id: str) -> None:
        """
        Rebuild AccountInfo from the DB for user_id and push an apaext_account
        event to every open connection belonging to that user.

        Called after any operation that mutates identity, org, or team membership.
        The connection's _account_info is updated in-place so subsequent permission
        checks use the fresh data.
        """
        from ai.account import account

        for conn in list(self._connections.values()):
            if not getattr(conn, '_account_info', None):
                continue
            if conn._account_info.userId != user_id:
                continue
            await self._refresh_identity(account, conn, conn._account_info, 'push_account_update')

    async def push_org_update(self, org_id: str) -> None:
        """
        Rebuild AccountInfo from the DB and push an apaext_account event to
        every open connection whose primary org is ``org_id``.

        The org-wide sibling of push_account_update: called after an operation
        mutates an ORG-level property carried in the identity payload (plan,
        subscriptions, developer id) so every member's client refreshes — not
        just the caller's connections.
        """
        from ai.account import account

        notified = 0
        for conn in list(self._connections.values()):
            info = getattr(conn, '_account_info', None)
            if not info:
                continue
            # Match any connection whose primary org matches the mutated org
            conn_org = ''
            if hasattr(info, 'organization') and info.organization:
                org = info.organization
                conn_org = org.get('id', '') if isinstance(org, dict) else getattr(org, 'id', '')
            if conn_org != org_id:
                continue
            if await self._refresh_identity(account, conn, info, 'push_org_update'):
                notified += 1

        if notified:
            self.debug_message(f'push_org_update notified {notified} connection(s) for org={org_id}')

    async def _refresh_identity(self, account: Any, conn: TaskConn, info: AccountInfo, label: str) -> bool:
        """
        Rebuild one connection's identity from the account store and push it.

        The rebuild has three outcomes:

        - A fresh identity: installed on the connection and pushed to its
          client as ``apaext_account``. The pushed body blanks ``userToken``
          (``to_push_result``), so a connection on a narrower key never adopts
          the session key. Permission checks read the identity per request,
          so a narrowed one takes effect on the next request.
        - ``ValueError``: the account store says the identity no longer
          exists (the user was deleted). The connection is signed out and
          closed (``TaskConn.sign_out_identity``). Keeping the identity it
          held, as this code did before, left a deleted user acting on an
          open socket until they chose to disconnect.
        - Any other failure (the store did not answer): nothing changes and
          the failure is logged. An outage is not a verdict about the user.

        A connection that was signed out or authenticated as someone else
        while the rebuild was awaited is left alone: a fresh identity is never
        installed over a newer one.

        Refreshes of one connection run one at a time (a lock the connection
        carries). Two account changes can push for the same user at once; run
        side by side, both would read the store, and the one whose read was
        older could install last, or the newer one could be refused because
        the identity had just been replaced by the other. In turn, each
        rebuilds from the identity the one before it installed, so the last
        read of the store is the one that stands. The send to the client is
        bounded (``IDENTITY_PUSH_SEND_TIMEOUT``), so a client that stopped
        reading cannot hold the next refresh back.

        Args:
            account: The account facade (its ``_service`` rebuilds identities).
            conn: The connection to refresh.
            info: The identity the connection held when the push began.
            label: The calling push, for the log line.

        Returns:
            bool: True when a fresh identity was installed and pushed.
        """
        state = vars(conn)
        lock = state.get('_identity_refresh_lock')
        if lock is None:
            lock = state['_identity_refresh_lock'] = asyncio.Lock()
        async with lock:
            # An earlier refresh may have replaced the identity while this one
            # waited its turn: rebuild from what the connection holds now, as
            # long as it is still the same user's session
            current = conn._account_info
            if current is not info:
                if current is None or not getattr(conn, '_authenticated', False):
                    return False
                if current.userId != info.userId:
                    return False
                info = current

            try:
                fresh = await account._service.get_authentication_result(info.userId, info.auth)
            except ValueError as e:
                if await conn.sign_out_identity(info):
                    warning(f'{label}: conn {conn.get_connection_id()} signed out, user {info.userId} is gone ({e})')
                return False
            except Exception as e:
                self.debug_message(f'{label} failed for conn {conn.get_connection_id()}: {e}')
                return False

            # Never install over a deauth or a newer auth that landed during the rebuild
            if conn._account_info is not info:
                return False
            # Installed BEFORE the send: permission checks read it from here on,
            # whatever the client does with the event
            conn._account_info = fresh
            try:
                await asyncio.wait_for(
                    conn.send_event('apaext_account', body=fresh.to_push_result()), IDENTITY_PUSH_SEND_TIMEOUT
                )
            except Exception as e:
                self.debug_message(f'{label} failed for conn {conn.get_connection_id()}: {e}')
                return False
            return True

    async def push_org_changed(self, user_id: str, org_id: str) -> None:
        """
        Notify every full-user connection of ``user_id`` that their default
        org changed.

        A pure NOTIFICATION: the server never swaps a live connection's
        identity in place (that strands per-connection state on the old
        org's identity) and never dictates a response. Each client reacts
        its own way — typically by reloading/re-authenticating, which
        resolves the new default org. A connection that ignores the event
        simply keeps its current identity until its next re-auth.

        Connections on THIS server only (one process today).
        """
        for conn in list(self._connections.values()):
            if not getattr(conn, '_account_info', None):
                continue
            if conn._account_info.userId != user_id:
                continue
            try:
                await conn.send_event('apaext_org_changed', body={'orgId': org_id})
            except Exception as e:
                self.debug_message(f'push_org_changed failed for conn {conn.get_connection_id()}: {e}')

    async def broadcast_task_event(
        self,
        event_type: EVENT_TYPE,
        key: str,
        event: Dict[str, Any],
        opener: Optional[int] = None,
        *,
        delivers: Optional[Callable[[], bool]] = None,
        engine: Optional['TaskEngine'] = None,
    ) -> None:
        """
        Broadcast a task-scoped event to all connections that are subscribed to the given task.

        Iterates over every active connection and calls send_task_event on each one.
        PermissionError is treated as a normal condition (a connection that does not
        hold task.monitor on the run) and silently skipped. All other exceptions are
        logged but do not abort the broadcast to remaining connections. Each
        connection's send is bounded (``CONST_EVENT_SEND_TIMEOUT``, R220): a client
        that stopped reading loses the event and holds back no other connection,
        and no lifecycle event or removal of the control.

        OPENER FIRST (plan 7.5): when ``opener`` names the connection that opened
        the binding the event belongs to, it is delivered there before the
        subscription fan-out and skipped in it, so nothing arrives twice and an
        ``>SSE`` emitted before the SDK's subscribe round trip is not lost
        (``submit(on_sse=)`` relies on this).

        ONE LIFECYCLE EVENT AT A TIME: the task-lifecycle events of a control
        (``EVENT_TYPE.TASK``: begin, end, restart) come from the server (a
        restart's move, a join, a removal) and from its engine (a start, a
        stop) in separate tasks, and each fan-out awaits every connection in
        turn. Under the control's lock (``TaskControl.lifecycle``) one goes out
        whole before the next starts, so no connection hears an ``end`` before
        the ``begin`` it follows. The control is checked again under the lock:
        one removed while an earlier event went out hears nothing more, and
        ``delivers`` drops an event the control no longer takes (an engine's
        own lifecycle once a restart moved the control off that engine).

        Args:
            event_type (EVENT_TYPE): Event type bitmask (e.g. SUMMARY, SSE) used by each
                connection's send_task_event to decide whether it should receive the event.
            key (str): The originating control's registry key. Each connection
                resolves it to its subscription key independently.
            event (Dict[str, Any]): Fully-formed DAP event payload to deliver.
                Expected keys: 'event' (str) and 'body' (Any).
            opener (int, optional): The connection that opened the event's
                binding: delivered first, directly, and skipped in the fan-out.
            delivers (Callable[[], bool], optional): For a lifecycle event,
                whether the control still takes it, asked under its lock.
            engine (TaskEngine, optional): For a ``begin``, the engine whose
                run began (``TaskControl.run_engine``, R222).
        """
        # If the task has already been removed from the registry (e.g.
        # cleanup raced with pending broadcasts), skip silently instead of
        # spamming "Your pipeline is not running" for every connection.
        control = self._task_control.get(key)
        if control is None:
            return

        # A lifecycle event goes out whole, after the control's one before it,
        # and only to a control still registered that still takes it
        if event_type & EVENT_TYPE.TASK:
            async with control.lifecycle:
                if self._task_control.get(key) is not control or (delivers is not None and not delivers()):
                    return
                # What the control's listeners hear last decides whether its run
                # still needs an end (TaskControl.run_ended), and which engine's
                # run it is (TaskControl.run_engine)
                body = event.get('body') if isinstance(event, dict) else None
                action = body.get('action') if isinstance(body, dict) else None
                if action == 'begin':
                    # The run before it was never told ended (its engine's end
                    # was routed after a request moved the hold, or is still on
                    # its way): that end goes out first, so no listener hears
                    # this run begin over one it still reads as running (R222)
                    previous = control.run_engine
                    if previous is not None and engine is not None and previous is not engine and not control.run_ended:
                        ended = control.ended_body(
                            self._lifecycle_body(control, 'end', **self._end_reason_of(previous))
                        )
                        await self._fan_out_task_event(event_type, key, {'event': 'apaevt_task', 'body': ended}, None)
                    if engine is not None:
                        control.run_engine = engine
                    control.run_ended = False
                    control.run_version = body.get('version')
                elif action == 'restart':
                    control.run_ended = False
                    control.run_version = body.get('version')
                elif action == 'end':
                    control.run_ended = True
                    event = {**event, 'body': control.ended_body(body)}
                await self._fan_out_task_event(event_type, key, event, opener)
            return
        await self._fan_out_task_event(event_type, key, event, opener)

    async def _send_within(self, conn_id: Any, send: Awaitable[None], what: str) -> None:
        """
        One connection's delivery of one broadcast event, within ``CONST_EVENT_SEND_TIMEOUT`` (R220).

        A connection that does not take the event in time loses it, with a log
        line naming it, and the broadcast goes on to the next. The connection
        is not closed: its own transport handles a dead peer. Any other failure
        reaches the caller as before.

        Args:
            conn_id: The connection's id, for the log line.
            send: The delivery (the connection's ``send_task_event`` or ``send_server_event``).
            what: The event, for the log line.
        """
        try:
            await asyncio.wait_for(send, CONST_EVENT_SEND_TIMEOUT)
        except asyncio.TimeoutError:
            self.debug_message(
                f'Dropped {what} for connection {conn_id}: it did not take it within {CONST_EVENT_SEND_TIMEOUT:g}s'
            )

    async def _fan_out_task_event(
        self, event_type: EVENT_TYPE, key: str, event: Dict[str, Any], opener: Optional[int]
    ) -> None:
        """
        Deliver one task-scoped event: to its opener first, then to every connection subscribed to the control.

        Args:
            event_type: Event type bitmask each connection filters on.
            key: The originating control's registry key.
            event: Fully-formed DAP event payload.
            opener: The connection that opened the event's binding, or None.
        """
        # Step 1: the opener, directly (its own permission checks still run
        # inside send_task_event; a connection that left is simply gone)
        what = f'task event {event.get("event", "?")!r} of {key}'
        opener_conn = self._connections.get(opener) if opener is not None else None
        if opener_conn is not None:
            try:
                await self._send_within(
                    opener,
                    opener_conn.send_task_event(
                        event_type, key=key, event=self._for_opener(event, opener), direct=True
                    ),
                    what,
                )
            except PermissionError:
                pass
            except Exception as e:
                self.debug_message(f'Failed to deliver event to its opener: {e}')

        # Step 2: everyone else, by subscription. Snapshot to list() so a
        # connection joining or dropping mid-broadcast does not raise
        # RuntimeError on the next iteration; matches broadcast_server_event.
        for conn_id, conn in list(self._connections.items()):
            if conn is opener_conn:
                continue
            try:
                await self._send_within(conn_id, conn.send_task_event(event_type, key=key, event=event), what)

            except PermissionError:
                # A normal outcome: the connection may not see this run
                continue

            except Exception as e:
                # Log individual monitor failures but continue broadcasting
                self.debug_message(f'Failed to broadcast event to connection: {e}')

    def _for_opener(self, event: Dict[str, Any], opener: int) -> Dict[str, Any]:
        """
        The opener's copy of an event: stamped with its own number of the request, for a one-frame request.

        A request sent in one frame is answered only when it has run, so its
        opener cannot know the tree's ``traceId`` while its events arrive.
        The copy names the request by the number the opener sent it under
        (``requestSeq``, its DAP ``seq``; ``TraceOwner.request_seq``), which
        is how its SDK finds the callback. Only the opener's copy carries it:
        the number means nothing on another connection or in the run log.

        Args:
            event: The event as every connection receives it.
            opener: The connection that opened the event's binding.

        Returns:
            ``event``, or a copy whose body adds ``requestSeq``.
        """
        body = event.get('body')
        trace_id = body.get('traceId') if isinstance(body, dict) else None
        if not isinstance(trace_id, str) or not trace_id:
            return event
        owner = self.trace_owners.owner(trace_id)
        if owner is None or owner.request_seq is None or owner.conn_id != opener:
            return event
        return {**event, 'body': {**body, 'requestSeq': owner.request_seq}}

    # ==== Holds ===================================================================

    @staticmethod
    def _shares_engine(control: TaskControl) -> bool:
        """True when another control also holds the engine ``control`` holds."""
        return control.task is not None and any(key != control.key for key in control.task.holds)

    def _unregister_control(self, control: TaskControl, *, keep_hold: bool = False) -> None:
        """
        Take a control out of the registry with its request trees; its subscriptions stay.

        The control's holds go with it unless ``keep_hold`` is set, for a
        caller that releases them through ``release_holds`` (the rule that
        stops an engine when its last hold drops): its own engine's and the
        hold on each engine it still finishes requests on. A hold dropped
        here also releases the control's IGlobals there
        (``_release_control_globals``): a running engine is told to end every
        caller's slot of the control. Nothing here stops an
        engine: one left with no hold stops on its own inactivity timer.

        Args:
            control: The control to unregister.
            keep_hold: Leave the holds to the caller.
        """
        # Out of the registry, unless a replacement already took the key
        if self._task_control.get(control.key) is control:
            self._task_control.pop(control.key, None)
            self._engine_unavailable.pop(control.key, None)
            # A version move its run log never opened to take is said in the server log
            for move in control.unlogged_moves:
                unrecorded_move(move, 'the run ended before its log took the record')
            # Its request trees go with it (their records did)
            self.trace_owners.forget_control(control.key)
            # So do the credentials its fetches handed out: their masking ends now, or once no engine it held
            # may still print them (credential_scrub.release_control)
            credential_scrub.release_control(control.key)

        # Every hold the control has, and with each its use of the key it ran
        # on there (read before the drains are forgotten: a drain's requests
        # opened under the old key)
        if not keep_hold:
            for engine in control.held_engines():
                engine.release(control.key)
                self._release_control_globals(engine, control)
            control.draining.clear()

    def _release_control_globals(
        self, engine: Optional[TaskEngine], control: TaskControl, global_key: Optional[str] = None
    ) -> None:
        """
        Release ``control``'s IGlobals on ``engine``: every caller's slot of it.

        An IGlobal belongs to ONE CALLER of one control, so this control's
        slots are nobody else's and there is no reference to count: the
        release goes whenever the control stops using the engine, or stops
        being the control its slots were built for.

        The one rule every path follows: a control that ended (stop, ttl
        expiry, unpublish, a failed start, a disconnect), that a restart
        moved off the engine, or whose resolved configuration changed
        releases its slots there. The last one matters as much as the first:
        keyed by control, a slot survives a configuration change unless it is
        released, and a caller would go on using a client - or a credential -
        built from a configuration that is gone.

        Nothing is sent to an engine that is not running (stopping, stopped,
        failed, or the stopped engine of a dormant control): an engine that
        stops ends every IGlobal itself. The frame goes in the background, so
        no stop waits on a node's ``endGlobal``; a failure is logged by
        ``TaskEngine.release_globals`` and the engine's idle sweep ends the
        IGlobals instead.

        Args:
            engine: The engine the control used, or None.
            control: The control whose IGlobals are released.
            global_key: Only the slots built from this configuration
                (``TaskEngine.release_globals``): a configuration change
                names the one it retires. None releases every slot of the
                control.
        """
        # Step 1: nothing to release on an engine that is not running (it
        # ends every IGlobal as it stops; a control that let go of it stops
        # masking its text at its end, TaskEngine._end_output)
        if engine is None or engine.state is not EngineState.RUNNING:
            return

        # Step 2: tell the engine, in the background, keeping the task until
        # it is done so it is never collected mid-send. The IGlobals' teardown
        # may print the control's credentials, which keep masking that
        # engine's text until its output ends (TaskEngine._end_output): the
        # answer comes on the data channel, ahead of teardown lines still
        # unread on stdout, so it ends nothing
        task = asyncio.ensure_future(engine.release_globals(control.key, global_key))
        self._release_tasks.add(task)
        task.add_done_callback(self._release_tasks.discard)

    def global_key_changed(self, control: TaskControl, old_key: str) -> None:
        """
        The control's configuration changed: release every IGlobal built from the old one, every caller's.

        The engine keys an IGlobal by control, org, user and the fingerprint the
        frame that opened it carried (``TaskControl.global_key``). A
        configuration change retires the old key; slots already built from the
        new one (a frame that raced the change) stay, and a pipe opened before
        the change finishes on its own.

        Args:
            control: The registered control, its ``global_key`` already the new one.
            old_key: The key it ran on before.
        """
        # Step 1: a control whose spec moved runs on no engine of it yet: nothing to release
        if control.moved:
            return
        # Step 2: what the old configuration built, when its key changed; a key still current is never released
        if old_key != control.global_key:
            self._release_control_globals(control.task, control, old_key)

    async def _require_start_credit(self, control: TaskControl) -> None:
        """
        Refuse to start an owned run whose org may not spend (plan 0 S9).

        Args:
            control: The control about to launch.

        Raises:
            OutOfCreditsError: The account refused the spend.
        """
        from ai.account import account

        org_id = control.billing.org_id
        if not org_id:
            return
        refusal = await account.check_spend(org_id)
        if refusal:
            raise OutOfCreditsError(f'{refusal} ({control.address})')

    async def release_hold(self, engine: Optional[TaskEngine], control: TaskControl, reason: str) -> None:
        """
        Drop a control's hold on ``engine``: the ONE place the last hold stops an engine (plan 7.2).

        An engine nobody holds does not linger: when this was its last hold
        and it is live, it stops now. An engine already stopping, stopped or
        failed is left as it is. An engine that keeps running for its other
        holders is told to end the control's IGlobals when none of them uses
        its IGlobals there (``_release_control_globals``). Every
        path that lets go of a hold (terminate, ttl expiry, unpublish, the
        engine a restart moved a control off, a failed start) comes through
        here. Releasing an engine the control drains ends that drain.

        Args:
            engine: The engine, or None.
            control: The releasing control.
            reason: Why the engine stops, when it does.
        """
        # Step 1: no engine, nothing held
        if engine is None:
            return

        # Step 2: a control that holds nothing there any more has nothing to
        # release. Its slots there are keyed by the control itself, so unlike
        # the global key this needs no reading before the drain is forgotten
        control.draining = [drain for drain in control.draining if drain.engine is not engine]
        if control.key not in engine.holds:
            return

        # Step 3: the last hold stops a live engine, and with it every IGlobal
        if engine.release(control.key) == 0 and engine.is_live:
            await self._stop_engine_now(engine, reason)
            return

        # Step 4: an engine that keeps running loses this control's IGlobals
        self._release_control_globals(engine, control)

    async def release_holds(self, control: TaskControl, reason: str) -> None:
        """
        Release every hold ``control`` has: its own engine's and each engine it drains, through the hold rule.

        Every hold is released, in order, even when one release is cancelled or
        fails part way (its engine's stop awaited there): the control has left
        the registry, so nothing would release a hold this loop skipped. An
        engine whose stop was cut short already lost this hold and ages on its
        own inactivity timer. The first interruption is raised once all have
        been released.

        Args:
            control: The releasing control.
            reason: Why an engine stops, when this was its last hold.

        Raises:
            BaseException: The first release that raised (a cancellation included), after every hold was released.
        """
        # Step 1: the engines held, read once: each release changes the drains
        interrupted: Optional[BaseException] = None
        for engine in control.held_engines():
            # Step 2: each release runs, whatever the one before it raised; the first interruption is kept
            try:
                await self.release_hold(engine, control, reason)
            except BaseException as exc:  # noqa: BLE001 - re-raised below, once every hold is released
                if interrupted is None:
                    interrupted = exc

        # Step 3: the interruption goes on to the caller now that nothing is left held
        if interrupted is not None:
            raise interrupted

    def admit_binding(
        self,
        control: TaskControl,
        engine: TaskEngine,
        correlation_id: str,
        caller: Optional[AccountInfo],
        *,
        dispatch: bool = False,
        version: Optional[int] = None,
    ) -> None:
        """
        Admit a new binding of ``control`` on ``engine``, before its first frame goes out.

        A request resolves its engine first (``ensure_engine``) and awaits
        before its first frame (the credit check, the wait for running). A
        restart may move the control meanwhile, and the drain of the engine
        it moved off decides on the control's bindings there
        (``settle_drains``): with this one not admitted yet, it lets the hold
        go, and the request would fail on a stopped engine or run on one its
        control no longer holds. So the admission re-checks, with no await
        between the check and the record, that the control is still
        registered, that its spec still runs on ``engine`` and that it still
        holds it; otherwise nothing is admitted and the request is refused,
        to be sent again (it then resolves the engine the control runs on
        now). Once admitted, the binding counts in ``bindings_of``: a drain
        decided after it keeps the hold until its close.

        Args:
            control: The control the request runs through.
            engine: The engine the request resolved.
            correlation_id: The binding's server-minted request id.
            caller: The request's account (the connection's, the one the
                binding's ``_caller`` is minted from): recorded with the
                binding, so a node's doors resolve their scope for this
                caller (``ai.doors.scope``). None for a binding with no caller.
            dispatch: The request came on the trusted in-process deploy
                dispatch's connection (``TaskConn.deploy_dispatch``), the one
                start that holds no credential. Taken from the connection,
                never from the caller's credential: an empty ``auth`` is also
                what an account with no credential reads as, and the doors
                refuse that for anyone but the dispatch.
            version: The version the request was checked on, for one that can
                look again (``engine_access.call_by_name``), or the one its name
                gives: a control on another by now refuses it. None checks none.

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE when the control was restarted
                onto another engine, or removed, since the request resolved
                ``engine``, or runs another version than ``version``, or when
                its publication was withdrawn and its run has yet to end;
                TASK_NOT_REGISTERED when its version was deleted.
        """
        # Step 1: the control as it is now, after every await of the request
        self.refuse_lost(
            control, version, on_engine=control.task is engine and not control.moved and control.key in engine.holds
        )

        # Step 2: recorded on the engine in the same step, with its caller:
        # from here a drain of this engine waits for this binding's close.
        # Whether it is the deploy dispatch's, as its connection said: the
        # doors tell the account so when the binding's handles open (R7 C21)
        engine.admit_binding(
            correlation_id,
            control.key,
            caller,
            dispatch=caller is not None and dispatch,
            version=control.version,
            credentials=control.credentials,
            index_map=control.index_map,
        )

    def refuse_lost(self, control: TaskControl, version: Optional[int] = None, *, on_engine: bool = True) -> None:
        """
        Refuse a request whose run ended, moved or was withdrawn since the request resolved it. No await.

        Args:
            control: The control the request resolved.
            version: As :meth:`admit_binding` takes it.
            on_engine: Whether the control still runs on the request's engine; True for a request with none yet
                (a submit whose data the SDK streams next, on the control's id).

        Raises:
            TaskError: As :meth:`admit_binding` raises it.
        """
        if (
            self._task_control.get(control.key) is not control
            or not on_engine
            or version not in (None, control.version)
        ):
            raise TaskError(
                TaskError.ENGINE_UNAVAILABLE,
                f'Task "{control.id}" was restarted or ended while this request was being admitted; '
                'send the request again',
                address=control.address,
                engineKey=control.spec_engine_key,
            )
        # Its version may be deleted by now. And a withdrawal is stamped before it ends its runs one by one: this one
        # may still be registered
        self._refuse_if_revoked(control, control.registered_at, 'while this request was being admitted')

    def _in_background(self, work: Awaitable[None], what: str) -> None:
        """
        Run hold bookkeeping that a caller cannot await (a done callback, a synchronous path) in the background.

        The task is kept until it is done, so it is never collected mid-run,
        and cancelled at shutdown with the IGlobal releases; a failure is
        logged, never raised into the loop.

        Args:
            work: The coroutine to run.
            what: What it does, for the log line of a failure.
        """

        async def run() -> None:
            """Await the work; a failure is logged."""
            # Step 1: the work, its failure said in the server log
            try:
                await work
            except Exception as exc:  # noqa: BLE001 - background bookkeeping never raises into the loop
                self.debug_message(f'{what} failed: {exc}')

        # Step 1: started now, kept until done
        task = asyncio.ensure_future(run())
        self._release_tasks.add(task)
        task.add_done_callback(self._release_tasks.discard)

    def settle_drains_soon(self, control: TaskControl) -> None:
        """
        ``settle_drains`` for a caller that cannot await: a binding that ended in a done callback.

        Args:
            control: The control whose binding ended.
        """
        # Step 1: a control that drains nothing has nothing to settle
        if not control.draining:
            return

        # Step 2: the one drain rule, in the background
        self._in_background(self.settle_drains(control), f'Settling the drains of task "{control.id}"')

    def _release_holds_soon(self, control: TaskControl, reason: str) -> None:
        """
        ``release_holds`` for a synchronous path that unregistered ``control`` and kept its holds.

        Every hold goes by the hold rule (an engine whose last hold this was
        and that is live stops), never left to the engine's inactivity timer.

        Args:
            control: The unregistered control, its holds still on its engines.
            reason: Why an engine stops, when this was its last hold.
        """
        # Step 1: the one hold rule, in the background
        self._in_background(self.release_holds(control, reason), f'Releasing the holds of task "{control.id}"')

    async def _removed(self, control: TaskControl, reason: str) -> None:
        """
        The end of ``remove_task`` for a control a synchronous path dropped (``_check_engine_available``).

        Args:
            control: The control, out of the registry, its holds still on its engines.
            reason: Why an engine stops, when this was its last hold.
        """
        # Step 1: every hold by the one hold rule; then the dashboard hears the removal
        await self.release_holds(control, reason)
        await self._tell_removed(control)

    async def _tell_removed(self, control: TaskControl) -> None:
        """Tell the dashboard subscribers of ``control``'s user that it was removed."""
        await self.broadcast_server_event(
            EVENT_TYPE.DASHBOARD,
            {
                'event': 'apaevt_dashboard',
                'body': {'action': 'task_removed', 'timestamp': time.time(), 'taskId': control.id},
            },
            user_id=control.userId,
        )

    async def settle_drains(self, control: TaskControl) -> None:
        """
        Let go of every engine ``control`` drains once its requests there have ended.

        A restart that moves a control's spec to another engine keeps the
        control's hold on the engine it moved off while requests through the
        control are still open there (``TaskControl.draining``). This is the
        one place that hold ends: called when a request through the control
        ends on the data path (a close, a failed frame, a submit's round
        trip), when the control's next request starts its new engine, and by
        the next restart. An engine with none of the control's bindings left,
        or one that is no longer live (it stopped, so nothing is still open
        there), is released through ``release_hold``, the one hold rule.

        A pipe the engine reaped idle (its client never closed it) ends
        inside the engine, which tells the server nothing: its binding stays
        recorded until the engine stops. So the hold a drain keeps ages, a
        ttl-0 control's included (``TaskEngine.age_hold``): with nothing left
        open there, the engine stops on its inactivity timer, its stop ends
        every binding it had, and the TTL pass settles the drain then
        (``_ttl_cycle``). A drained engine that ended any other way (an
        operator's stop, a crash, a run that completed) is let go of by the
        cleanup pass (``_cleanup_tasks``).

        Args:
            control: The control.
        """
        # Step 1: each drained engine, read once (a release rewrites the list)
        for drain in list(control.draining):
            engine = drain.engine

            # A drain a rejoin removed while an earlier release awaited its
            # engine's stop: the hold on that engine is the control's current
            # hold now, never this drain's to release
            if not any(held.engine is engine for held in control.draining):
                continue

            # Step 2: requests still open on a live engine keep the hold
            if engine.is_live and engine.bindings_of(control.key):
                continue

            # Step 3: the last of them ended: the hold goes by the hold rule
            await self.release_hold(engine, control, 'restart')

    def _forget_control(self, control: TaskControl, *, keep_hold: bool = False) -> None:
        """
        Drop a control: out of the registry, its subscriptions gone, its hold released.

        Never stops the engine itself: a caller that may have to (the last
        hold) keeps the hold and releases it through ``release_hold``.

        Args:
            control: The control to drop.
            keep_hold: Leave the hold to the caller.
        """
        self._unregister_control(control, keep_hold=keep_hold)

        # Remove monitor subscriptions that reference this control from all
        # connections — keys are owner-scoped, so build from the control.
        # Matching is by ADDRESS EQUALITY: the run's own key, or a pipe-scoped
        # key whose prefix (everything before the last dot) IS that key —
        # never a prefix test, which a longer sibling source could satisfy.
        # The subscriptions stay while another control still answers to the
        # same key (another config of one project_id, plan 3.4): they are its
        # subscriptions too. The key carries the BARE owner id, which a user,
        # a team and an org may share (on OSS all three are 'local'), so a
        # sibling of any owner kind under that id counts.
        project_key = owner_key(
            control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
        )
        owner_id = str(control.owner_id or '')
        owners = {user_audience(owner_id), team_audience(owner_id), org_audience(owner_id)} if owner_id else set()
        for owner in owners:
            for sibling in self._task_control.for_owner(owner):
                if sibling is control:
                    continue
                sibling_key = owner_key(
                    sibling.run_kind, sibling.owner_id, sibling.project_id, sibling.source, sibling.pinned_version
                )
                if sibling_key == project_key:
                    return
        for conn in self._connections.values():
            if hasattr(conn, '_monitors'):
                keys_to_remove = [k for k in conn._monitors if k == project_key or k.rsplit('.', 1)[0] == project_key]
                for monitor_key in keys_to_remove:
                    conn._monitors.pop(monitor_key, None)

    def _drop_engine(self, engine: TaskEngine) -> None:
        """Take ``engine`` out of the pool, unless a newer engine holds its key or its stop left it running."""
        if engine.left_running:
            return
        self._engines.unregister(engine)

    async def _stop_engine_now(self, engine: TaskEngine, reason: str) -> None:
        """
        Stop an engine; it leaves the pool unless its stop left it running.

        A stop that gives up while the engine's launch still runs
        (``TaskEngine.left_running``) leaves the engine under its key, or puts
        it back there when no other engine of the key serves or still runs:
        while it runs a self-driven source, the start gate refuses its key and
        a new start of its pipeline is refused (``_require_not_left_running``;
        such an engine's key names its control, R199), and
        ``stop_engine(key)`` reaches it to signal it again. A later stop that ends it takes it out. An engine
        started under the key while the stop still signalled keeps the key. From the start of its stop until a stop
        ends it, the engine is in ``_engines_stopping``, pooled or not (mid-stop, or left running beside a newer
        engine of its key), so a revoked connection it was handed still signals its stop (:meth:`connection_changed`).
        Every engine stop comes here: the take-back and the pool removal after
        the stop live only here.

        Args:
            engine: The engine to stop.
            reason: Why ('user', 'ttl', 'ops', 'unpublished').
        """
        self._engines_stopping.add(engine)
        self._drop_engine(engine)
        await engine.stop_task(reason)
        if not engine.left_running:
            self._engines.unregister(engine)
            self._engines_stopping.discard(engine)
            return
        key = engine.engine_key
        current = self._engines.get(key)
        if current is None or not (current.accepting_holds or current.left_running):
            self._engines.register(key, engine)
            self.debug_message(f'Engine "{key}" keeps its key while it runs')
        elif current is not engine:
            self.debug_message(f'Engine "{key}" is left running beside a newer engine of its key, which keeps the key')

    async def remove_task(self, key: str, *, reason: str = 'user') -> TaskControl:
        """
        Remove a control from the registry and release its hold.

        When this was the engine's LAST hold the engine stops at once, with
        no linger (plan 7.2); an engine other controls hold keeps serving
        them. An engine that already stopped is left as it is. A control
        whose listeners have not heard its run end is told ended first
        (``_announce_ended``), since its engine's own ``end`` can no longer
        reach it.

        Args:
            key (str): The control's registry key
            reason (str): Why, when the engine stops ('user', 'ttl', 'unpublished', ...)

        Returns:
            TaskControl: The removed control, for caller cleanup

        Raises:
            TaskError: Code TASK_NOT_REGISTERED if the key names no live control
        """
        control = self._task_control.get(key)

        # If not there, it wasn't running
        if not control:
            raise TaskError(TaskError.NOT_REGISTERED, 'Your pipeline is not running')

        # Its run ends here for its task-channel listeners unless an end already
        # reached them (R58): its engine goes on serving other holders, stops
        # only below, once the control has left the registry and its end
        # reaches nobody, or is still tearing down. Whether one did is the
        # control's own record (_announce_ended), not the engine's state. The
        # control is told while it is still registered, and a removal that
        # finished meanwhile leaves this one nothing to remove
        if control.task is not None:
            await self._announce_ended(control, reason)
            if self._task_control.get(key) is not control:
                raise TaskError(TaskError.NOT_REGISTERED, 'Your pipeline is not running')

        # Subscriptions go first: a subscription a client installs for a
        # replacement run during the await below must survive. Then every
        # hold (its engine's, and any engine it still finishes requests on),
        # through the one rule that stops an engine when it was the last
        self.note_cut(control, reason)
        self._forget_control(control, keep_hold=True)
        await self.release_holds(control, reason)

        # Notify dashboard subscribers
        await self._tell_removed(control)

        # Log task removal for audit trail and debugging
        self.debug_message(f'Task status for "{control.id}" removed')
        return control

    def engine_crashed(self, engine: TaskEngine) -> None:
        """
        An engine exited abnormally after it had confirmed running.

        Called by the engine from its teardown, in the same step that marks it
        dormant (``dormant_reason == 'crash'``). It leaves the pool like an
        engine stopped on its inactivity timer; its holders stay, dormant, and
        the next request through any of them starts it again under the same
        key (plan 7.2). An engine that never confirmed running does not come
        here: its holders see the failure as before. A LISTENER engine (one
        with a hold that does not age: a ttl-0 holder, or a scheduled or
        run-now run inside its window) gets no requests, so it is restarted
        automatically with backoff (``_schedule_listener_restart``);
        request/response engines are never restarted without a request.

        Args:
            engine: The crashed engine.
        """
        # Step 1: out of the pool, so the next start under the key builds anew
        self._drop_engine(engine)

        # Step 2: say what happened and who it leaves dormant
        status = engine.get_status()
        self.debug_message(
            f'Engine "{engine.engine_key}" crashed after it confirmed running '
            f'(exit code {status.exitCode}: {status.exitMessage or "no message"}); '
            f'{len(engine.holds)} holder(s) restart it on their next request'
        )

        # Step 3: a listener engine (a hold that does not age) receives no
        # requests, so it is restarted here; a request/response engine waits
        # for a request
        if engine.holds and not engine.ages:
            self._schedule_listener_restart(engine)

    # ==== Listener auto-restart ==================================================

    def _listener_restart_delay(self, key: str, now: Optional[float] = None) -> Optional[float]:
        """
        Claim the next automatic restart of engine ``key``: its backoff, or None at the cap.

        Exponential backoff (plan 7.2): ``CONST_ENGINE_RESTART_BACKOFF``
        seconds before the first restart in a rolling hour, doubling with each
        further one, and at most ``CONST_ENGINE_RESTART_MAX_PER_HOUR``
        restarts per engine key per rolling hour. A claimed attempt counts
        whether or not the restart succeeds.

        Args:
            key: The engine key.
            now: Monotonic time of the claim (default: now).

        Returns:
            Seconds to wait before restarting, or None when the hour's cap is spent.
        """
        # Step 1: the attempts of the last hour
        now = time.monotonic() if now is None else now
        recent = self._engine_restarts.setdefault(key, deque())
        while recent and recent[0] <= now - 3600:
            recent.popleft()

        # Step 2: the cap, else the next doubling of the backoff
        if len(recent) >= CONST_ENGINE_RESTART_MAX_PER_HOUR:
            return None
        delay = CONST_ENGINE_RESTART_BACKOFF * (2 ** len(recent))
        recent.append(now)
        return delay

    def _schedule_listener_restart(self, engine: TaskEngine) -> None:
        """
        Schedule the automatic restart of a crashed listener engine, or leave it dormant at the cap.

        At the cap the engine stays stopped: its holders stay dormant and are
        listed ``stopped``, and their next request (if any) still restarts it.

        Args:
            engine: The crashed engine (still held by its dormant controls).
        """
        # The server is stopping: nothing restarts behind the seal (stop_listener_restarts)
        if getattr(self, '_restarts_stopped', False):
            return
        delay = self._listener_restart_delay(engine.engine_key)
        if delay is None:
            # TODO(C.9): route this to the OPS stream and the owner's run log
            message = (
                f'Engine "{engine.engine_key}" crashed again: {CONST_ENGINE_RESTART_MAX_PER_HOUR} automatic '
                'restarts in the last hour, leaving it stopped'
            )
            warning(message)
            self.debug_message(message)
            return
        self.debug_message(f'Engine "{engine.engine_key}" is a listener; restarting it in {delay:g}s')
        task = asyncio.ensure_future(self._restart_listener(engine, delay))
        self._restart_tasks.add(task)
        task.add_done_callback(self._restart_tasks.discard)

    async def _restart_listener(self, engine: TaskEngine, delay: float) -> None:
        """
        After ``delay``, start a crashed listener engine again for its dormant holders.

        Every holder still dormant on ``engine`` goes through ``ensure_engine``:
        the first starts the engine under the same key through the start gate,
        the rest attach to it. Nothing happens when the holders went (a
        scheduled run's window closed meanwhile releases its hold) or a
        request already restarted it, or when no hold that does not age is
        left. A restart that fails claims the next backoff (within the cap).

        Args:
            engine: The crashed engine.
            delay: Seconds to wait first.
        """
        # Step 1: the backoff
        await asyncio.sleep(delay)

        # Step 2: the holders still dormant on this engine. A control a
        # restart moved to another engine is not one: its spec comes back on
        # its own next request, never by the listener's automatic restart
        holders = [
            control
            for key in sorted(engine.holds)
            if (control := self._task_control.get(key)) is not None
            and control.task is engine
            and control.dormant
            and not control.moved
        ]
        if not holders or engine.ages:
            return

        # Step 3: one start, every holder moved onto it
        try:
            for control in holders:
                await self.ensure_engine(control)
        except Exception as e:
            self.debug_message(f'Automatic restart of engine "{engine.engine_key}" failed: {e}')
            self._schedule_listener_restart(engine)

    async def stop_engine(self, key: str, reason: str = 'ops') -> None:
        """
        Stop an engine outright, whoever holds it (the operator's stop, plan 7.2).

        Every holder's control is told ``TASK_ENGINE_UNAVAILABLE`` on its next
        request and is then dropped, so the call after that re-resolves.
        Callers authorize first: this is ``sys.admin``/``internal`` only.
        A holder that only finishes requests there (its spec moved to another
        engine) is not told: its open requests fail with the engine, and the
        engine its spec runs on is not the one that stopped. Its drain of the
        stopped engine goes at the next cleanup pass (``_cleanup_tasks``).

        Args:
            key: The engine key.
            reason: Why, as the holders will be told.

        Raises:
            TaskError: TASK_NOT_REGISTERED when no engine has that key.
        """
        # Step 1: the engine of the key
        engine = self._engines.get(key)
        if engine is None:
            raise TaskError(TaskError.NOT_REGISTERED, f'No engine {key!r} is running', engineKey=key)

        # Step 2: every holder whose spec runs on it learns on its next request
        engine.unavailable_reason = reason
        for control_key_value in engine.holds:
            holder = self._task_control.get(control_key_value)
            if holder is not None and holder.finishing_on(engine):
                continue
            self._engine_unavailable[control_key_value] = (key, reason)

        # Step 3: it stops, whoever holds it
        await self._stop_engine_now(engine, reason)
        self.debug_message(f'Engine "{key}" stopped by an operator ({len(engine.holds)} holders told)')

    @property
    def engines(self) -> EngineRegistry:
        """The engine pool: engine key -> its engine, started or not."""
        return self._engines

    def next_engine_id(self) -> int:
        """
        The next engine launch's id: monotonic per server process, from 1.

        Minted at EVERY engine start, a dormant restart included, so a restart
        under the same key is a new id and a stale traceId can never name a pipe
        of the new launch. It is the middle segment of every wire traceId
        (``{nodeId}.{engineId}.{traceId}``, plan 7.4). Server state, never module
        state (ALB seam 2).

        Returns:
            int: The launch's engine id.
        """
        return next(self._engine_ids)

    @property
    def node_id(self) -> int:
        """This server's node id (plan 7.4): the first segment of every wire traceId, taken once at startup."""
        return self._node_id

    # ==== The outbound setting, the keyring and the doors ==========================

    def read_outbound_setting(self) -> None:
        """
        Read and check the operator's outbound proxy and CA file, and register the keyring: once, as the server starts.

        ``RR_OUTBOUND_PROXY`` and ``RR_OUTBOUND_CA_FILE`` are checked here, so a value the nodes could not use
        stops the start (the message names the variable, never the value). Each task reads the same two
        variables from its own environment, under every runtime (``ai.node``).

        A node's database, vector and graph doors are not started here: they start on the first door request
        (``ai.doors.service.serve``), and nothing turns them on or off.

        Raises:
            OutboundStartError: A value the server cannot use; the message names the variable.
        """
        from ai.credentials.trust import OperatorBundleError, operator_roots, warn_retired_ca_variables

        try:
            # One form of both, in this process's environment: its tasks inherit what is written here, each
            # started in a directory of its own, so the CA file is absolute and no symbolic link
            normalize_environment()
            outbound = read_settings()
            # The same file as the doors trust it, and a CA variable they once read is named, never silently unread
            warn_retired_ca_variables()
            operator_roots()
        except (OutboundSettingError, OperatorBundleError) as e:
            raise OutboundStartError(str(e)) from None
        self._outbound = outbound

        # The proxy's password is in every task's environment and every node client's proxy URL, and the ambient
        # proxy variables often hold the same one: all of them are masked in every control's text from now on
        credential_scrub.register_operator(outbound.proxy_auth if outbound is not None else '', os.environ)

        # The keyring is the connections' store: nodes read their connections through the credential call
        self._register_default_keyring()

    async def _stop_doors(self) -> None:
        """Stop the doors, if a request ever started them, and drop the keyring this server registered."""
        # The keyring this server registered goes; one an extension registered stays theirs
        self._unregister_default_keyring()

        # Every door handle closes, rolling back
        try:
            from ai.doors import service as doors

            await doors.stop()
        except Exception as e:
            warning(f'The doors did not stop cleanly: {e!r}')

    def _register_default_keyring(self) -> None:
        """
        Give a server that has no keyring the OSS one: ``credentials.json`` in ``<home>/.rocketlib``.

        The file and its key file, ``credentials.key``, sit in the folder the
        default account file store is under
        (:func:`ai.account.store.rocketlib_folder`): the home folder of the
        user the server runs as, which an engine upgrade leaves in place, and
        never under the task data path, which every task's ``paths.base`` is.
        Nodes reach a connection only through the credential call, never by
        this file's path. Files an older engine kept beside its executable are
        not read, copied or moved: when they are there and the home folder
        holds neither file, one warning names both places. A keyring already
        registered (the SaaS extension's database) is kept. Imported here, so
        a module that cannot load is a server with no keyring, every
        credential failing closed, not one that cannot start. So is a server
        with no home folder (the temp folder the store falls back to is not
        one to keep keys in), and, on POSIX, one whose ``.rocketlib`` folder
        another user could have planted (``FileKeyringBackend`` refuses it).
        """
        from ai.account.store import home_rocketlib_folder
        from ai.credentials.keyring import keyring_backend, set_keyring_backend

        # Step 1: an extension's keyring wins
        if keyring_backend() is not None:
            return

        # Step 2: the file keyring in the home folder, which outlives an engine upgrade; nothing is read or
        # written until it is used, and the first write makes the folder, owner-only (credentials_file). With no
        # home folder there is none: another local user could make the shared temp folder's .rocketlib first
        home = home_rocketlib_folder()
        if home is None:
            variable = 'USERPROFILE' if os.name == 'nt' else 'HOME'
            warning(
                'The server has no keyring, so no node can use a credential: saved connections are unavailable '
                f'because the server has no home folder ({variable} is not set and none is known for its user)'
            )
            return
        folder = str(home)
        path = os.path.join(folder, 'credentials.json')
        try:
            from ai.credentials.credentials_file import FileKeyringBackend

            backend = FileKeyringBackend(path)
        except Exception as e:
            warning(f'The server has no keyring, so no node can use a credential: {e!r}')
            return
        set_keyring_backend(backend)
        self._default_keyring = backend

        # Step 3: connections an older engine kept in its own folder are only named, never read, copied or
        # moved, so an upgrade nobody moved them across does not leave an empty connection list unexplained
        names = ('credentials.json', 'credentials.key')
        engine_folder = os.path.dirname(sys.executable)
        left = any(os.path.exists(os.path.join(engine_folder, name)) for name in names)
        moved = any(os.path.exists(os.path.join(folder, name)) for name in names)
        if left and not moved:
            warning(
                f'Saved connections are now read from {path}; {os.path.join(engine_folder, names[0])} is '
                f'ignored until it is moved there by hand, with {names[1]} beside it'
            )

    def _unregister_default_keyring(self) -> None:
        """Remove the keyring this server registered, if it is still the registered one."""
        backend, self._default_keyring = self._default_keyring, None
        if backend is None:
            return
        from ai.credentials.keyring import keyring_backend, set_keyring_backend

        if keyring_backend() is backend:
            set_keyring_backend(None)

    def retire_door_target(self, target_key: str) -> bool:
        """
        An owner's database was retired: this process's doors drop its DSN and end every handle open on it.

        Called by ``deploy_events.retire_door_targets`` on the server's loop
        (the account's retirement) and by the server bus's handler on the
        bus's thread (another process's retirement): it only drops a cached
        DSN under the resolver's lock and posts the end to the doors' own
        loop, so it is safe from either and never waits.

        Args:
            target_key: The retired database's key (``doors.targets.provisioner_key``).

        Returns:
            True when the doors run in this process and the end was posted;
            False when no door request ever started them here.
        """
        from ai.doors import service as doors

        return doors.retire_target(target_key)

    def _revoked_after(self, control: TaskControl, epoch: float) -> Optional[str]:
        """
        Whether the kill switch landed on ``control`` after ``epoch``, and why.

        Its deployment disabled or removed (plan 7.2), or a team or an org its
        run belongs to (``control_scopes``) deleted, after ``epoch``.
        Each release stamps its time before its pass, so a control the pass
        did not reach, or one registered while it ran, reads revoked here.

        Args:
            control: The control (registered, or about to be).
            epoch: Monotonic time its state was last known good.

        Returns:
            'unpublished' or ``CONST_DELETED_REASON`` when revoked after
            ``epoch``; None when not.
        """
        # Step 1: the deployment it resolved through
        deployment = control.deployment
        if deployment is not None:
            revoked = self._deployment_revoked.get(deployment)
            if revoked is not None and revoked > epoch:
                return 'unpublished'

        # Step 2: a deleted team or org of its run; none was, on almost every server
        scoped = self._scope_revoked
        if scoped:
            for scope in control_scopes(control):
                revoked = scoped.get(scope)
                if revoked is not None and revoked > epoch:
                    return CONST_DELETED_REASON
        return None

    def note_cut(self, control: TaskControl, reason: str) -> None:
        """
        Keep what the openers of a control's pipes are told once an unpublish or a deletion takes it away.

        A request in flight reads ``cut_by`` off the control it holds; an open pipe's next frame finds no control, so
        what it is told is kept here, for that opener and that pipe alone, a bounded number for a bounded time. A pipe
        whose engine had ended by itself before is told that instead.

        Args:
            control: The control about to leave the registry.
            reason: Why; a stop its own user, a timer or an operator asked for keeps nothing.
        """
        if reason not in ('unpublished', CONST_DELETED_REASON):
            return
        control.cut_by, now = reason, time.monotonic()
        for slot, records in control.open_pipes.items():
            for record in records:
                told = record.engine.ended_under() or self.withdrawn(control, reason)
                self._cut_pipes.setdefault((control.key, slot, record.opener, record.trace_id), (now, told))
                if len(self._cut_pipes) > CONST_CUT_PIPES_KEPT:
                    self._cut_pipes.popitem(last=False)

    @staticmethod
    def withdrawn(control: TaskControl, reason: str, ran: bool = True) -> TaskError:
        """What a request is told that an unpublish, a disable or a deletion cut, or (not ``ran``) kept from starting."""
        why = (
            'was unpublished or disabled'
            if reason == 'unpublished'
            else 'belonged to a team or an organization that was deleted'
        )
        when = 'was running; it may have run in part' if ran else 'waited; nothing of it ran'
        told = TaskError(
            TaskError.ENGINE_UNAVAILABLE,
            f'{control.address!r} {why} while this request {when}',
            address=control.address,
            reason=reason,
        )
        if ran:
            told.mayHaveRun = True
        return told

    def refuse_ended(self, control: TaskControl, account_info: Any, by_id: bool) -> None:
        """
        Refuse a call that waited through a run taken away meanwhile, with the reason, if its caller may still know.

        Args:
            control: The run, checked as the caller's when the wait began.
            account_info: The caller's account now.
            by_id: The call named the run by its id. A name may go on to the copy that serves it once this one is
                withdrawn, so it is looked up again.

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE with the reason for a withdrawn run, TASK_STOPPED for one somebody
                stopped. Neither says ``mayHaveRun``: no engine had the request.
        """
        reason = self._revoked_after(control, control.registered_at)
        if reason != CONST_DELETED_REASON:
            try:
                self._verify_control(control, account_info, 'task.data')
            except PermissionError:
                return
        if reason and by_id:
            raise self.withdrawn(control, reason, ran=False)
        if not reason and (control.stopping or self._task_control.get(control.key) is not control):
            raise TaskError(
                TaskError.STOPPED, f'{control.address!r} was stopped while this request waited; nothing of it ran'
            )

    def told_cut(self, control: TaskControl, error: Exception) -> Exception:
        """``error`` as the caller of a request in flight gets it: the withdrawal of its run, unless the engine answered it."""
        ran = getattr(error, 'may_have_run', True)
        own = isinstance(error, TaskError) and not getattr(error, 'asked_stop', False)
        if not getattr(control, 'cut_by', '') or ran is None or own:
            return error
        return self.withdrawn(control, control.cut_by, ran=ran)

    def refuse_cut_pipe(self, token: Any, slot: Any, opener: Tuple[str, str, str], trace_id: Any) -> None:
        """
        Tell the opener of a pipe that was cut why, on every later frame of it; anyone else learns nothing here.

        The pipe is found as it was while its run lived (``DataCommands._attached_binding``): by its request tree, or,
        when the frame names none or the pipe has none, by its slot, if that was the slot's only pipe.
        """
        since = time.monotonic() - CONST_CUT_PIPE_SECONDS
        cut = {
            key[3]: told
            for key, (when, told) in self._cut_pipes.items()
            if key[:3] == (token, slot, opener) and when > since
        }
        told = cut.get(str(trace_id))
        if told is None and len(cut) == 1 and (trace_id is None or '' in cut):
            (told,) = cut.values()
        if told is not None:
            raise _own_copy(told)

    def _refuse_if_revoked(self, control: TaskControl, state_epoch: float, when: str = 'while it started') -> None:
        """
        Refuse a control whose deployment was revoked, or whose team or org was deleted, since ``state_epoch``.

        Asked as a start registers its control, and as a request is admitted on one.

        Args:
            control: The control.
            state_epoch: When its deployment's state was last read as enabled
                (when the start began, for a run through no deployment).
            when: When the refusal says it happened.

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE with ``reason`` 'unpublished'
                or ``CONST_DELETED_REASON``; TASK_NOT_REGISTERED when its version was
                deleted meanwhile.
        """
        self.refuse_deleted(control)
        revoked = self._revoked_after(control, state_epoch)
        if revoked is None:
            return
        raise TaskError(
            TaskError.ENGINE_UNAVAILABLE,
            f'{_revoked_cause(revoked, control.address)} {when}',
            address=control.address,
            engineKey='',
            reason=revoked,
        )

    def mark_version_deleted(self, org_id: str, project_id: str, version: int) -> None:
        """
        A version left the registry: from now on its runs here take no new request (``refuse_deleted``).

        Args:
            org_id: The registry's org.
            project_id: The pipeline.
            version: The version.
        """
        self._versions_deleted = self._versions_deleted | {(org_id, project_id, version)}

    def refuse_deleted(self, control: TaskControl) -> None:
        """
        Refuse a new request on a run whose version was deleted.

        Only a request that begins: one already open, a status and a stop do not come here. A run that a call by
        name has moved to the published version is no longer on the deleted one, and its id works again.

        Args:
            control: The run the request would begin on.

        Raises:
            TaskError: TASK_NOT_REGISTERED, as a name with a deleted ``:<version>`` gets.
        """
        deployment = control.deployment
        if not self._versions_deleted or deployment is None:
            return
        if (deployment.org_id, deployment.project_id, control.version) in self._versions_deleted:
            raise self._deleted_refusal(control)

    def _deleted_refusal(self, copy: Union[TaskControl, Pin]) -> TaskError:
        """The refusal of a request on a deleted version; a call by name looks again (``call_by_name``) past a run not in its way."""
        # A run's address names its source too; neither names a version
        running = isinstance(copy, TaskControl)
        name = copy.address if running else copy.deployment.project_id
        version = copy.version
        # A run that drives itself is never moved, so a call by name that finds it is served only once it has stopped.
        # A call without a version finds neither a pinned run nor, but on @me, a run with no caller (``control_key``)
        # (or on a one-user server's @public, where the next call by name is refused with the advice to stop it)
        drives_itself = running and copy.task is not None and copy.task.self_driven is True
        in_the_way = drives_itself and not copy.pinned and bool(copy.caller_id or copy.rung == 'me')
        # The call to make names the run's place: a bare name may be answered by another place, and never move it
        root = f'=team/{copy.deployment.team}' if copy.rung == 'team' else f'@{copy.rung}'
        refused = TaskError(
            TaskError.NOT_REGISTERED,
            f'Version {version} of {copy.deployment.project_id} was deleted and takes no new requests; '
            + ('stop this run, then ' if in_the_way else '')
            + f'call {root + "/" + name!r} by name, without a version',
            address=name,
            version=version,
        )
        # A call by name looks again, unless the run is in its way: it would find the same run each time
        if not in_the_way:
            refused.left_copy = self._left_on_its_rung(copy, 'its version was deleted')
        return refused

    async def release_deployment_holds(self, deployment: DeploymentRef) -> int:
        """
        Release every hold whose control resolved through ``deployment``.

        The publisher's kill switch (disable/remove, plan 7.2): each such
        control is removed, and an engine stops when no hold remains on it.
        Holds of controls that did not resolve through the deployment (the
        owner's own @spec run of identical content) keep their engine.

        Args:
            deployment: The deployment that was disabled or removed.

        Returns:
            The number of holds released.
        """
        # Step 1: stamp the revocation FIRST. A control registered through this
        # deployment after this moment (its artifact was loading, its engine
        # starting), or one whose release below fails, is refused on its next
        # request by _check_engine_available: the kill switch does not depend
        # on this pass reaching every control.
        self._deployment_revoked[deployment] = time.monotonic()

        # Step 2: release every hold (by the deployment index, never a walk);
        # one failure never stops the others
        released = 0
        failures: List[str] = []
        for control in self._task_control.for_deployment(deployment):
            try:
                await self.remove_task(control.key, reason='unpublished')
                released += 1
            except TaskError as exc:
                # Removed meanwhile (a stop, another release): nothing is left to release, which is no failure
                if exc.code != TaskError.NOT_REGISTERED:
                    failures.append(f'{control.key}: {exc!r}')
            except Exception as exc:  # noqa: BLE001 - every remaining control is still released
                failures.append(f'{control.key}: {exc!r}')
        if released:
            self.debug_message(
                f'Released {released} hold(s) of {deployment.team_id}/{deployment.project_id} (unpublished)'
            )
        if failures:
            raise RuntimeError(
                f'{len(failures)} hold(s) of {deployment.team_id}/{deployment.project_id} could not be released '
                f'(their next request is refused): ' + '; '.join(failures)
            )
        return released

    def connection_changed(
        self, row_id: str, *, revoked: bool, may_see: Callable[[TaskControl], bool]
    ) -> Dict[str, Any]:
        """
        Make a connection's write reach every live control whose resolved credentials name its row.

        The engine running such a control is told to end every IGlobal of it, every caller's
        (:meth:`_release_control_globals`): a slot no binding holds ends now, and the control's next request builds
        a fresh one, whose credential fetch reads the row as it is now (refused in words once it is disabled or
        deleted). Nothing is compared: whether the keyring keeps a revision or not, the release goes.

        A slot a binding holds ends at that binding's release, so the control keeps the old secret while that work
        runs: a request or a streamed pipe until it ends, and a self-driven source (a listener, a scan) for its whole
        life, since its own work runs on the engine's default slot, which no release ends. Such a control is counted
        in ``stillHeld``. On a disable or a delete, whose point is that the key stops being used, a stop of each one
        is started (:meth:`stop_task`), in the background so the reply is not held: the control goes, so no later
        request runs on it, and on an engine other controls share, a request already running finishes first.

        A control whose engine is not running (stopping, stopped, failed, or none yet) holds no IGlobal: its engine
        ended them, and its next start fetches the row again. It is not counted. The one exception is a self-driven
        source still starting: it may already have fetched the connection for its own work, and no release reaches
        an engine before it runs, so a revocation stops it (counted in ``stillHeld`` and ``ended``, not
        ``released``). An engine whose stop began is the other: mid-stop, or left running by a stop that gave up
        (``TaskEngine.left_running``), it takes no release, yet still holds what its nodes were handed
        (``TaskEngine.handed_rows``), its controls gone or not. On a revocation of a row it was handed, a stop is
        started for it again, whether it keeps its key or was left beside a newer engine of it; it is counted once in
        ``stillHeld`` and ``ended``.

        A control is also reached by a row another caller's fetch chose (their own row, recorded on the control as
        ``caller_rows`` when it was served): its IGlobals are released the same way, but a revocation of such a row
        stops no control, since the control is not that caller's to end; their next fetch is refused. An engine
        whose stop began is another matter: its stop was asked for already, so a revocation of any row it was
        handed, another caller's included, signals it again.

        On a revocation the release is awaited in the background, and an engine that could not be told (its data
        channel failed) has the control stopped instead: nothing else would retire the revoked secret's slots. An
        edit's failed release is logged, and the slots go at the engine's idle sweep or the control's end.

        Only this process's controls are reached here. The process that took the write then tells every other
        server process on the server bus (:meth:`publish_connection_changed`), and each runs this for its own
        controls (:meth:`_on_bus_connection_changed`). A process that never hears of it keeps what it built
        ``CONST_KEPT_CONNECTION``.

        Args:
            row_id: The keyring row that was written.
            revoked: True for a disable or a delete.
            may_see: Whether the caller may see a control (its id is named in the reply only then).

        Returns:
            ``released`` (controls whose running engine was told to end their IGlobals), ``stillHeld`` (controls on
            the row with work under way on the old secret, and engines whose stop began that were handed the row),
            ``ended`` (those of the held ones a revocation started a stop for, such engines included) and
            ``controls``: the ids of the controls counted that the caller may see (an engine has none to name).
            Never a value, a field or a secret.
        """
        released, still_held, ended = 0, 0, 0
        named: List[str] = []
        for control in list(self._task_control.values()):
            own_row = any(cred.account.row_id == row_id for cred in (control.credentials or {}).values())
            if not own_row and row_id not in control.caller_rows:
                continue
            # A row another caller's fetch chose (their own) is released with the rest, never a stop: the control
            # is not theirs to end
            stops = revoked and own_row
            # Step 1: only a running engine holds IGlobals; a control whose spec moved runs on no engine of it yet.
            # A self-driven source still starting may already hold what it fetched for its own work: a revocation
            # reaches it too
            engine = control.task
            if control.moved or engine is None:
                continue
            running = engine.state is EngineState.RUNNING
            starting_source = engine.state is EngineState.STARTING and bool(getattr(engine, 'self_driven', False))
            if not running and not (stops and starting_source):
                continue

            # Step 2: every slot of the control on a running engine, every caller's: nothing to compare. A
            # revocation's release that cannot be sent stops the control instead
            if running:
                if stops:
                    self._in_background(self._release_or_stop(engine, control), f'release of {control.key}')
                else:
                    self._release_control_globals(engine, control)
                released += 1

            # Step 3: work under way keeps the old global until it ends; a revocation ends it. Each control is
            # counted on its own: one that cannot be read leaves the others counted, its release already sent
            try:
                if starting_source or self._holds_old_global(control):
                    still_held += 1
                    if stops:
                        ended += 1
                        self._in_background(
                            self.stop_task(control.key, reason='connection revoked'), f'stop of {control.key}'
                        )
                if may_see(control):
                    named.append(control.id)
            except Exception as error:  # noqa: BLE001 - the release went; only this control's counts are short
                self.debug_message(f'Connection row {row_id}: a control could not be counted ({type(error).__name__})')

        # Step 4: an engine whose stop began (mid-stop, or left running by a stop that gave up) takes no release and
        # still holds what it was handed; on a revocation of a row it was handed, a stop is started for it again,
        # which waits for any stop under way and signals once more if that one gives up. Counted as held and ended,
        # once per engine
        engines_signalled = 0
        if revoked:
            for engine in self._stopping_engines():
                if row_id in engine.handed_rows:
                    engines_signalled += 1
                    still_held += 1
                    ended += 1
                    self._in_background(
                        self._stop_engine_now(engine, 'connection revoked'), f'stop of engine {engine.engine_key}'
                    )
        if released or engines_signalled:
            self.debug_message(
                f'Connection row {row_id} changed: {released} control(s) released, {still_held} still held'
                + (f', {ended} ended' if ended else '')
                + (f', {engines_signalled} stopping engine(s) signalled again' if engines_signalled else '')
            )
        return {'released': released, 'stillHeld': still_held, 'ended': ended, 'controls': named}

    def _stopping_engines(self) -> List[TaskEngine]:
        """The engines whose stop began and has not ended (``_engines_stopping``); those that ended are dropped."""
        for engine in [engine for engine in self._engines_stopping if engine.state is not EngineState.STOPPING]:
            self._engines_stopping.discard(engine)
        return list(self._engines_stopping)

    async def _release_or_stop(self, engine: TaskEngine, control: TaskControl) -> None:
        """
        A revoked connection's release: every slot of the control, and the control stopped when the engine was not told.

        A release that was not sent (the data channel failed, or the engine left the running state meanwhile)
        leaves nothing else to retire the slots built on the revoked secret, so the control goes instead.

        Args:
            engine: The running engine the control was on.
            control: The control on the revoked connection.
        """
        if not await engine.release_globals(control.key):
            await self.stop_task(control.key, reason='connection revoked')

    @staticmethod
    def _holds_old_global(control: TaskControl) -> bool:
        """Whether work under way keeps the control's old IGlobal: a self-driven source, or an open binding or pipe."""
        engine = control.task
        if engine is None:
            return False
        if getattr(engine, 'self_driven', False):
            return True
        return bool(control.inflight) or any(control.open_pipes.values()) or engine.bindings_of(control.key) > 0

    async def release_team_holds(self, org_id: str, team_id: str) -> int:
        """
        Release every hold of a deleted team's runs, of every rung.

        The team is named with its org: a run is the team's only in that org
        (``control_scopes``), so a team id another org also uses is never
        released or stamped revoked by this deletion.

        Args:
            org_id: The deleted team's org.
            team_id: The deleted team's id.

        Returns:
            The number of holds released.

        Raises:
            RuntimeError: Some holds could not be released; each such
                control is refused on its next request.
        """
        return await self._release_scope_holds((SCOPE_TEAM, org_id, team_id))

    async def release_org_holds(self, org_id: str) -> int:
        """
        Release every hold of a deleted org's runs, of every rung.

        Args:
            org_id: The deleted org's id.

        Returns:
            The number of holds released.

        Raises:
            RuntimeError: Some holds could not be released; each such
                control is refused on its next request.
        """
        return await self._release_scope_holds((SCOPE_ORG, org_id, ''))

    async def _release_scope_holds(self, scope: Scope) -> int:
        """
        The deletion's kill switch: stamp the team or org revoked, then remove every control of it.

        ``release_deployment_holds``'s rule, for a scope: the stamp lands
        first, so a control of the scope registered while this pass runs (its
        start began before the stamp) or one whose removal fails is refused
        on its next request (``_revoked_after``); one whose start begins after
        the stamp is the account's to refuse, as the team or org is gone.

        Args:
            scope: ``(SCOPE_TEAM, <org id>, <team id>)`` or ``(SCOPE_ORG, <org id>, '')``.

        Returns:
            The number of holds released.

        Raises:
            RuntimeError: Some holds could not be released (each named).
        """
        # Step 1: stamp the revocation FIRST, in a new mapping (the class default is read-only)
        self._scope_revoked = {**self._scope_revoked, scope: time.monotonic()}

        # Step 2: every control of the scope; one failure never stops the others
        released = 0
        failures: List[str] = []
        for control in self._task_control.for_scope(scope):
            try:
                await self.remove_task(control.key, reason=CONST_DELETED_REASON)
                released += 1
            except TaskError as exc:
                # Removed meanwhile (a stop, another release): nothing is left to release, which is no failure
                if exc.code != TaskError.NOT_REGISTERED:
                    failures.append(f'{control.key}: {exc!r}')
            except Exception as exc:  # noqa: BLE001 - every remaining control is still released
                failures.append(f'{control.key}: {exc!r}')
        kind, org_id, team_id = scope
        scope_id = f'{org_id}/{team_id}' if team_id else org_id
        if released:
            self.debug_message(f'Released {released} hold(s) of {kind} {scope_id} (deleted)')
        if failures:
            raise RuntimeError(
                f'{len(failures)} hold(s) of {kind} {scope_id} could not be released '
                f'(their next request is refused): ' + '; '.join(failures)
            )
        return released

    # ==== The server bus: releases from the other processes =======================

    def bus_sender_id(self) -> str:
        """
        This server process's id on the server bus, minted on first use.

        Minted under a lock: a release publishes from a worker thread, and two
        threads at first use would otherwise each mint one, so the message
        sent under the id replaced would come back as another process's.

        Returns:
            A random id, the same for every message this server sends.
        """
        with self._bus_sender_lock:
            if self._bus_sender is None:
                self._bus_sender = uuid.uuid4().hex
            return self._bus_sender

    def subscribe_server_bus(self) -> None:
        """
        Subscribe this process to the releases every other server process publishes.

        Called once by ``eaas.run`` on the server's event loop, right after
        ``account.init_account``, which is where a multi-process deployment
        installs its server bus (``install_server_bus``), and before any
        command is served, so the subscriptions are on the bus every process
        shares. On OSS the bus is the in-process one: a single process hears
        only its own messages, and skips them. A second call replaces the
        first. All five subscriptions or none: when one cannot be taken,
        those already taken are ended, so the log's "not subscribed" is
        exactly true. A bus that cannot subscribe is a loud error, never a
        stopped boot: this process then keeps a run another process
        unpublishes or deletes as before the bus carried releases
        (``CONST_KEPT_HOLD``). The fourth subscription carries a database's
        retirement (``TOPIC_DOORS_RETIRE_TARGET``), whose handles this
        process's doors end (``_on_bus_retire_target``). The fifth carries a
        connection's write (``TOPIC_CREDENTIALS_CHANGED``), which reaches this
        process's controls on the row (``_on_bus_connection_changed``).

        Raises:
            RuntimeError: Not called on a running event loop.
        """
        # Step 1: the loop a message is applied on: the one this runs on
        loop = asyncio.get_running_loop()
        self.unsubscribe_server_bus()
        self._bus_loop = loop

        # Step 2: one subscription per topic, each with the gap hook; a database's
        # retirement, which this process's doors let go of, last
        bus = server_bus()
        subscribed: List[Callable[[], None]] = []
        try:
            for topic in (
                TOPIC_HOLDS_RELEASE_DEPLOYMENT,
                TOPIC_HOLDS_RELEASE_TEAM,
                TOPIC_HOLDS_RELEASE_ORG,
                TOPIC_VERSION_DELETED,
            ):
                subscribed.append(bus.subscribe(topic, self._on_bus_release, on_gap=self._on_bus_gap))
            subscribed.append(
                bus.subscribe(TOPIC_DOORS_RETIRE_TARGET, self._on_bus_retire_target, on_gap=self._on_bus_retire_gap)
            )
            subscribed.append(
                bus.subscribe(
                    TOPIC_CREDENTIALS_CHANGED,
                    self._on_bus_connection_changed,
                    on_gap=self._on_bus_connection_gap,
                )
            )
        except Exception as e:
            # Step 3: none, then: the ones taken end (a partial set would release some kinds and not others)
            self._bus_unsubscribes = tuple(subscribed)
            self.unsubscribe_server_bus()
            # its type only: a transport's error text is not ours to log
            error(
                'The task server is not subscribed to the hold releases of the other server processes: '
                f'{type(e).__name__}; a run they unpublish or delete keeps its hold here {CONST_KEPT_HOLD}, '
                'a door handle open here on a database they retire stays open until it meets the '
                'retirement at the provisioner; on a connection they write, '
                f'{CONST_KEPT_CONNECTION}'
            )
            return
        self._bus_unsubscribes = tuple(subscribed)

    def unsubscribe_server_bus(self) -> None:
        """End this process's subscriptions to the releases other processes publish; never raises."""
        unsubscribes = self._bus_unsubscribes
        self._bus_unsubscribes = ()
        for unsubscribe in unsubscribes:
            try:
                unsubscribe()
            except Exception as e:  # noqa: BLE001 - the stop goes on
                warning(f'The task server did not leave the server bus cleanly: {type(e).__name__}')

    def _on_bus_release(self, message: BusMessage) -> None:
        """
        A server process released a deployment's, a team's or an org's holds: this process releases its own.

        Runs on the bus's thread, never on the server's loop: the release is
        handed to the loop (``_apply_bus_release``) and not waited for. The
        message was validated by the bus (exactly its topic's fields, bounded
        strings). One this process sent itself is skipped: the release it
        publishes already ran here before it was published. Never raises.

        Args:
            message: The bus's message on one of the ``holds.*`` topics, or of a version's delete.
        """
        # Step 1: our own message; this process already released
        if message.sender == self._bus_sender:
            return

        # Step 2: onto the server's loop, as a background release
        loop = self._bus_loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._apply_bus_release, message.topic, dict(message.payload))
        except RuntimeError as e:
            # The loop closed: the server is stopping, and its runs with it
            warning(f'A {message.topic} release from another server process arrived after the stop: {e}')

    def _apply_bus_release(self, topic: str, payload: Dict[str, str]) -> None:
        """
        Start, on the server's loop, the local release another process's message asks for.

        Args:
            topic: One of the ``holds.*`` topics, or ``TOPIC_VERSION_DELETED``.
            payload: Its fields, validated by the bus.
        """
        # A deleted version releases nothing: its runs take no new request from here on
        if topic == TOPIC_VERSION_DELETED:
            if payload['version'].isdecimal():
                self.mark_version_deleted(payload['org_id'], payload['project_id'], int(payload['version']))
            else:
                warning(f'A {topic} message from another server process names no version number')
            return

        # Step 1: the release the topic names, as the local paths run it; a
        # deployment's only once its state is read again (a late message)
        if topic == TOPIC_HOLDS_RELEASE_DEPLOYMENT:
            what = f'{payload["team_id"]}/{payload["project_id"]}'
            work = self._release_deployment_if_ended(
                DeploymentRef(org_id=payload['org_id'], team_id=payload['team_id'], project_id=payload['project_id'])
            )
        elif topic == TOPIC_HOLDS_RELEASE_TEAM:
            what = f'team {payload["org_id"]}/{payload["team_id"]}'
            work = self.release_team_holds(payload['org_id'], payload['team_id'])
        elif topic == TOPIC_HOLDS_RELEASE_ORG:
            what = f'org {payload["org_id"]}'
            work = self.release_org_holds(payload['org_id'])
        else:
            return

        # Step 2: in the background, cancelled at shutdown; a failure is
        # logged, and the stamp still refuses each control it missed
        async def release() -> None:
            """Run the release; a failure is a warning."""
            try:
                await work
            except Exception as e:  # noqa: BLE001 - a bus message never raises into the loop
                warning(f'Releasing the holds of {what} for another server process failed: {e}')

        self._in_background(release(), f'Releasing the holds of {what}')

    def _on_bus_gap(self, topic: str) -> None:
        """
        The server bus reconnected after a gap: releases sent meanwhile may never have arrived.

        Nothing can be replayed (the bus delivers at most once), and the lazy
        kill switch does NOT cover a missed message: it refuses a control
        only in a process that holds the release's stamp, and a missed
        message stamped nothing here. So, for a deployment, this process
        re-reads the state of every deployment a run it holds resolved
        through, the way the trusted dispatch reads it, and releases each one
        disabled or removed meanwhile (``_recheck_deployments_after_gap``).

        For a team or an org, this process asks the account once which of
        the teams and orgs it holds a run of were deleted
        (``account.scopes_gone``) and releases each one named, as a deletion
        on this process releases it (``_recheck_scopes_after_gap``). The team
        and the org topics report the same gap; one re-check answers both. A
        read that fails releases nothing and says so: those runs keep their
        holds here ``CONST_KEPT_HOLD``. The in-process bus has no gaps, so on
        a single process none of this runs. Runs on the bus's thread; never
        raises.

        For a deleted version, this process asks the history of each version
        its runs are on (``_recheck_versions_after_gap``).

        A publish that failed is not a gap: no process is told of it, and
        nothing here re-checks for it.

        Args:
            topic: The subscription's topic.
        """
        # Step 1: which re-check the topic's lost messages call for, on the loop
        if topic == TOPIC_HOLDS_RELEASE_DEPLOYMENT:
            start, what = self._start_gap_recheck, 'no deployment is re-checked'
        elif topic in (TOPIC_HOLDS_RELEASE_TEAM, TOPIC_HOLDS_RELEASE_ORG):
            start, what = self._start_scope_recheck, 'no team or org is re-checked'
        elif topic == TOPIC_VERSION_DELETED:
            start, what = self._note_version_gap, 'no version is re-checked'
        else:
            return
        loop = self._bus_loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(start)
        except RuntimeError as e:
            warning(f'The server bus reconnected after the stop; {what}: {e}')

    def _start_scope_recheck(self) -> None:
        """
        Start, on the server's loop, the team-and-org re-check after a bus gap.

        One pass at a time. A gap that comes while a pass runs is not covered by that pass's answer (it was read
        before the messages the new gap lost), so it asks for one more pass, run with a fresh read once this one
        ends; any number of gaps during a pass ask for one more, as the team and the org topics' one gap does.
        """
        self._scope_recheck_again = True
        if self._scope_recheck_running:
            return
        self._scope_recheck_running = True

        async def recheck() -> None:
            """Passes until no gap came during the last one; the marker is cleared however it ends."""
            try:
                while self._scope_recheck_again:
                    self._scope_recheck_again = False
                    await self._recheck_scopes_after_gap()
            finally:
                self._scope_recheck_running = False

        self._in_background(recheck(), 'Re-checking the held teams and orgs after a gap')

    async def _recheck_scopes_after_gap(self) -> int:
        """
        Release the holds of every held team and org deleted while the bus was away.

        The teams and orgs this process holds a run of (``control_scopes``)
        are asked about in one call (``account.scopes_gone``). Each one named
        gone is released as a deletion on this process releases it: an org's
        every run, a team's runs. Only a pair this process asked about is
        released, so an answer that names another releases nothing more. A
        read that fails releases nothing, keeps every hold, and says so; a
        release that fails is said, and its stamp still refuses the control
        on its next request.

        Returns:
            The number of holds released.
        """
        # Deferred: the account singleton loads after this module
        from ai.account import account

        # Step 1: the teams and orgs held now, as the account names them: (org, team), '' for the org
        asked: Dict[Tuple[str, str], Scope] = {}
        for scope in self._task_control.scopes():
            kind, org_id, team_id = scope
            asked[(org_id, team_id if kind == SCOPE_TEAM else '')] = scope
        if not asked:
            return 0

        # Step 2: which were deleted; an unreadable answer releases nothing
        try:
            gone = await account.scopes_gone(list(asked))
        except Exception as e:  # noqa: BLE001 - an unreadable answer keeps every hold
            warning(
                f'After a server bus gap, the held teams and orgs could not be re-checked ({type(e).__name__}); '
                f'their runs keep their holds here {CONST_KEPT_HOLD}'
            )
            return 0

        # Step 3: each one gone and asked about, released as a deletion here would release it
        released = 0
        for pair in sorted(set(gone or ()) & set(asked)):
            kind, org_id, team_id = asked[pair]
            try:
                if kind == SCOPE_ORG:
                    released += await self.release_org_holds(org_id)
                else:
                    released += await self.release_team_holds(org_id, team_id)
            except Exception as e:  # noqa: BLE001 - the stamp refuses what the release missed
                what = f'org {org_id}' if kind == SCOPE_ORG else f'team {org_id}/{team_id}'
                warning(f'After a server bus gap, releasing {what} failed: {e}')
        return released

    def _on_bus_retire_target(self, message: BusMessage) -> None:
        """
        A server process retired a database: this process's doors drop its DSN and end the handles open on it.

        Runs on the bus's thread: ``retire_door_target`` only drops a cached
        DSN under the resolver's lock and posts the end to the doors' own
        loop, so it runs here, with no hop through the server's loop. The
        message was validated by the bus (exactly ``target_key``, a bounded
        string). One this process sent itself is skipped: its retirement ran
        here before it was published. Never raises.

        Args:
            message: The bus's message on ``TOPIC_DOORS_RETIRE_TARGET``.
        """
        # Step 1: our own message; this process already ended its handles
        if message.sender == self._bus_sender:
            return

        # Step 2: this process's doors, if it runs them
        target_key = message.payload['target_key']
        try:
            self.retire_door_target(target_key)
        except Exception as e:  # noqa: BLE001 - a bus message never raises into the bus
            warning(f'Ending the door handles on {target_key} for another server process failed: {e}')

    def _on_bus_retire_gap(self, topic: str) -> None:
        """
        The server bus reconnected after a gap: a database retired meanwhile may never have been heard here.

        Nothing can be replayed. A handle open here on such a database stays
        open until an open or a decision on it meets the retirement at the
        provisioner (its cached DSN expires within ``DSN_TTL``), which then
        ends every handle on it. That is said in the log. Never raises.

        Args:
            topic: The subscription's topic.
        """
        warning(
            f'The server bus reconnected after a gap: {topic} messages sent meanwhile may be lost, so a door handle '
            'open here on a database retired on another server process stays open until it meets the retirement '
            'at the provisioner'
        )

    def publish_connection_changed(self, row_id: str, *, revoked: bool) -> None:
        """
        Tell every other server process that a connection was written, so each reaches its controls on the row.

        Called on the server's loop once this process has reached its own (:meth:`connection_changed`). The send
        runs in the background on a worker thread (``publish`` may wait on the network), so the reply is not held,
        and is sent once. A send that fails is logged by its error type only, and each other process then keeps
        what it built ``CONST_KEPT_CONNECTION``, the same bound as for a message the bus loses. Never raises.

        Args:
            row_id: The keyring row that was written.
            revoked: True for a disable or a delete.
        """
        payload = {'row_id': row_id, 'revoked': '1' if revoked else '0'}

        async def send() -> None:
            """The one send; its failure said by type."""
            try:
                await asyncio.to_thread(
                    server_bus().publish, TOPIC_CREDENTIALS_CHANGED, payload, sender=self.bus_sender_id()
                )
            except Exception as e:  # noqa: BLE001 - the write stands; its reach elsewhere is said
                error(
                    "The server bus did not carry a connection's change to the other server processes: "
                    f'{type(e).__name__}; their controls on it: {CONST_KEPT_CONNECTION}'
                )

        self._in_background(send(), 'Telling the other server processes of a connection change')

    def _on_bus_connection_changed(self, message: BusMessage) -> None:
        """
        A server process took a connection's write: this process reaches its own controls on the row.

        Runs on the bus's thread, never on the server's loop: the reach is handed to the loop
        (``_apply_bus_connection_changed``) and not waited for. The message was validated by the bus (a bounded
        row id and a one-character flag). One this process sent itself is skipped: its controls were reached
        before it was published. Never raises.

        Args:
            message: The bus's message on ``TOPIC_CREDENTIALS_CHANGED``.
        """
        # Step 1: our own message; this process's controls were reached before it went out
        if message.sender == self._bus_sender:
            return

        # Step 2: onto the server's loop
        loop = self._bus_loop
        if loop is None:
            return
        row_id, revoked = message.payload['row_id'], message.payload['revoked'] == '1'
        try:
            loop.call_soon_threadsafe(self._apply_bus_connection_changed, row_id, revoked)
        except RuntimeError as e:
            # The loop closed: the server is stopping, and its controls with it
            warning(f'A connection change from another server process arrived after the stop: {e}')

    def _apply_bus_connection_changed(self, row_id: str, revoked: bool) -> None:
        """
        Reach, on the server's loop, this process's controls on a row another process wrote.

        The same reach as the writing process's (:meth:`connection_changed`): every slot of a control on the row
        is released, and on a disable or a delete a control whose work still holds the old secret is stopped.
        No caller is shown anything here (the reply went from the writing process), so no control is named.

        A revocation is checked against the row as it is now (:meth:`_row_revoked_now`), off the loop: the bus
        keeps no order and may deliver late or twice, so a disable heard after the row was enabled again must
        not stop a control started on it since. Such a row's controls are released, as for an edit.

        Args:
            row_id: The keyring row that was written.
            revoked: True for a disable or a delete, as the message says.
        """

        async def apply() -> None:
            """Read a revoked row as it is now, then reach the controls on it; a failure is a warning."""
            stops = revoked and await asyncio.to_thread(self._row_revoked_now, row_id)
            try:
                self.connection_changed(row_id, revoked=stops, may_see=lambda control: False)
            except Exception as e:  # noqa: BLE001 - a bus message never raises into the loop
                # The type only: what failed could quote what the row holds
                warning(
                    'A connection change from another server process could not reach the controls here: '
                    f'{type(e).__name__}'
                )

        self._in_background(apply(), 'Reaching the controls on a connection another server process wrote')

    @staticmethod
    def _row_revoked_now(row_id: str) -> bool:
        """
        Whether a keyring row is revoked as it is now: gone, or no longer active.

        Blocking (the keyring may be a database): run off the loop. With no keyring, or a read that fails, the
        message's word is kept and the row is taken as revoked: a key someone revoked must stop being used. A row of
        the server's own internal type (``is_internal_type``) is never a connection, so it is read as gone too.

        Args:
            row_id: The keyring row.

        Returns:
            True unless the keyring answers the row as an active connection.
        """
        # Deferred: the keyring module loads its backend after this one
        from ai.credentials.keyring import is_internal_type, keyring_backend

        try:
            backend = keyring_backend()
            row = None if backend is None else backend.get(row_id)
            return row is None or is_internal_type(row.provider)
        except Exception as e:  # noqa: BLE001 - unreadable: the revocation stands
            warning(f'A revoked connection could not be read again here ({type(e).__name__}); it is taken as revoked')
            return True

    def _on_bus_connection_gap(self, topic: str) -> None:
        """
        The server bus reconnected after a gap: a connection written meanwhile may never have been heard here.

        Nothing can be replayed, and which rows were written is not known, so every control here that holds a
        connection is released (``_release_connection_controls``): its next request fetches each row as it is
        now. Nothing is stopped, since no revocation is known; a revoked row's next fetch is refused. The cost is
        a refetch. Runs on the bus's thread; never raises.

        Args:
            topic: The subscription's topic.
        """
        loop = self._bus_loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._release_connection_controls)
        except RuntimeError as e:
            warning(f'The server bus reconnected after the stop; no control holding a connection is released: {e}')

    def _release_connection_controls(self) -> int:
        """
        Release, on the server's loop, every IGlobal of every control here that holds a connection.

        A control holds one when its start resolved a credential onto a keyring row, or another caller's fetch
        chose one of theirs (``caller_rows``). Only a running engine holds IGlobals, so a control on any other is
        left alone, as :meth:`connection_changed` leaves it.

        Returns:
            The number of controls released.
        """
        released = 0
        for control in list(self._task_control.values()):
            if not control.credentials and not control.caller_rows:
                continue
            engine = control.task
            if control.moved or engine is None or engine.state is not EngineState.RUNNING:
                continue
            self._release_control_globals(engine, control)
            released += 1
        if released:
            warning(
                f'The server bus reconnected after a gap: connections written meanwhile may not have been heard '
                f'here, so {released} control(s) holding one release their IGlobals and fetch again'
            )
        return released

    def _start_gap_recheck(self) -> None:
        """Start, on the server's loop, the re-check of the held deployments after a bus gap, in the background."""
        self._in_background(self._recheck_deployments_after_gap(), 'Re-checking the held deployments after a gap')

    def _note_version_gap(self) -> None:
        """On the server's loop: the versions held now are re-checked, and each start that began before now as it registers."""
        self._versions_gap_at = time.monotonic()
        self._start_version_recheck(list(self._task_control.values()))

    def _start_version_recheck(self, controls: List[TaskControl]) -> None:
        """
        Start, on the server's loop, the re-check of the versions ``controls`` are on, in the background.

        Each version is noted as being read in the same step: a new request on it from now on waits for the answer
        before its admission (``wait_version_read``).
        """
        held = {
            (c.deployment.org_id, c.deployment.project_id, c.version)
            for c in controls
            if c.deployment is not None and c.version is not None
        }
        reading = {version: asyncio.Event() for version in held - self._versions_deleted}
        self._versions_reading = MappingProxyType({**self._versions_reading, **reading})
        self._in_background(
            self._recheck_versions_after_gap(held, reading), 'Re-checking the held versions after a gap'
        )

    async def wait_version_read(self, control: TaskControl, deadline: Optional[float] = None) -> Optional[float]:
        """
        Wait until no re-check is reading the history of the version ``control`` is on.

        A re-check after a bus gap, or of a start that registered after one, reads in the background whether a
        version was deleted while the bus was away. A new request on that version waits for the answer, so one on
        a deleted version is refused at its admission (``refuse_deleted``), never taken before the mark. A history
        that cannot be read, or not within ``CONST_VERSION_READ_TIMEOUT``, refuses nothing: the request is taken.
        The request waits that long in all, however many reads begin meanwhile (a later gap, a start registering on
        the version, the run moving to a version being read), and however often it waits: each wait after its first
        is given the deadline the one before returned. No await when no read is under way. Asked before the request's
        engine is looked up (a stopped one is started then), and last before the admission, with no await between.

        Args:
            control: The run the request would begin on.
            deadline: What an earlier wait of the same request returned, or None.

        Returns:
            The loop time the request's waits end by, once one of them waited; ``deadline`` otherwise.
        """
        while True:
            # The run may move to another version during a wait: the version it is on now
            deployment, number = control.deployment, control.version
            if deployment is None or number is None:
                return deadline
            version = (deployment.org_id, deployment.project_id, number)
            reading = self._versions_reading.get(version)
            if reading is None or version in self._versions_deleted:
                return deadline
            loop = asyncio.get_running_loop()
            if deadline is None:
                deadline = loop.time() + CONST_VERSION_READ_TIMEOUT
            try:
                await asyncio.wait_for(reading.wait(), max(deadline - loop.time(), 0.0))
            except asyncio.TimeoutError:
                return deadline

    def _version_read(
        self, reading: Mapping[Tuple[str, str, int], asyncio.Event], version: Tuple[str, str, int]
    ) -> None:
        """The re-check has its answer for ``version``, or has none: the requests waiting on it go on."""
        event = reading.get(version)
        if event is None or event.is_set():
            return
        event.set()
        if self._versions_reading.get(version) is event:
            self._versions_reading = MappingProxyType(
                {key: other for key, other in self._versions_reading.items() if key != version}
            )

    async def _recheck_versions_after_gap(
        self,
        held: Set[Tuple[str, str, int]],
        reading: Optional[Mapping[Tuple[str, str, int], asyncio.Event]] = None,
    ) -> None:
        """
        Mark each of ``held`` that was deleted while the bus was away, as its message would have.

        A history that cannot be read is no evidence of a delete: that version's runs go on taking requests, and
        its history is read again ``CONST_VERSION_RECHECK_RETRY`` later, for as long as a run here is on it, until
        it is read (or the bus tells of the delete). No request waits for a read again.

        Args:
            held: The versions to read.
            reading: The event of each version requests wait on (``wait_version_read``), set once it is read.
        """
        from .deploy_events import read_version_deleted

        reading = reading or {}

        async def read(version: Tuple[str, str, int]) -> None:
            """Read one version's history; then the requests waiting on it go on, with what it said recorded."""
            try:
                deleted = await asyncio.wait_for(read_version_deleted(*version), CONST_VERSION_READ_TIMEOUT)
            except asyncio.TimeoutError:
                warning(f'[DEPLOY] {version[1]} v{version[2]}: whether it was deleted was not read in time')
                deleted = None
            if deleted is None:
                self._versions_unread = self._versions_unread | {version}
                if self._versions_retry is None:
                    self._versions_retry = asyncio.get_running_loop().call_later(
                        CONST_VERSION_RECHECK_RETRY, self._recheck_unread_versions
                    )
            elif deleted:
                self.mark_version_deleted(*version)
            self._version_read(reading, version)

        # Read side by side: no request waits longer than one read
        try:
            await asyncio.gather(*(read(version) for version in held - self._versions_deleted))
        finally:
            # Every request still waiting goes on, whatever ended the re-check
            for version in reading:
                self._version_read(reading, version)

    def _recheck_unread_versions(self) -> None:
        """On the server's loop, when the retry is due: read again the histories a re-check could not read."""
        self._versions_retry = None
        held = {
            (c.deployment.org_id, c.deployment.project_id, c.version)
            for c in self._task_control.values()
            if c.deployment is not None and c.version is not None
        }
        unread, self._versions_unread = self._versions_unread & held, frozenset()
        if unread:
            self._in_background(self._recheck_versions_after_gap(unread), 'Re-reading the held versions after a gap')

    async def _recheck_deployments_after_gap(self) -> int:
        """
        Release the holds of every held deployment disabled or removed while the bus was away.

        Each deployment a registered control resolved through is read as the
        scheduler's trusted dispatch reads it (``account.deployments_get``);
        one that is gone, or whose state is a releasing one
        (``deploy_events.CONST_RELEASING_STATES``), is released as an
        unpublish on this process releases it. A read that fails keeps that
        deployment's runs and says so; it never stops the next read.

        Returns:
            The number of holds released.
        """
        released = 0
        for deployment in self._task_control.deployments():
            # Step 1: its state now, as the dispatch reads it; unreadable keeps its runs
            ended = await self._deployment_ended(deployment)
            if ended is None:
                warning(
                    f'After a server bus gap, {deployment.team_id}/{deployment.project_id} could not be re-read; '
                    'its runs keep their holds here'
                )
                continue

            # Step 2: gone, disabled or removed: released as an unpublish here would release it
            if not ended:
                continue
            try:
                released += await self.release_deployment_holds(deployment)
            except Exception as e:  # noqa: BLE001 - the stamp refuses what the pass missed
                warning(f'After a server bus gap, releasing {deployment.team_id}/{deployment.project_id} failed: {e}')
        return released

    async def _deployment_ended(self, deployment: DeploymentRef) -> Optional[bool]:
        """
        Whether a deployment is gone, disabled or removed now, read as the scheduler's trusted dispatch reads it.

        Args:
            deployment: The deployment.

        Returns:
            True when ``account.deployments_get`` finds none, or finds it in a
            releasing state (``deploy_events.CONST_RELEASING_STATES``); False
            when it serves; None when the read failed (logged by its type).
        """
        # Deferred: the account singleton and the deploy events load after this module
        from ai.account import account

        from .deploy_events import CONST_RELEASING_STATES

        try:
            dep = await account.deployments_get(deployment.org_id, deployment.team_id, deployment.project_id)
        except Exception as e:  # noqa: BLE001 - the caller decides what an unreadable state means
            warning(f'The state of {deployment.team_id}/{deployment.project_id} could not be read: {type(e).__name__}')
            return None
        return dep is None or dep.get('state') in CONST_RELEASING_STATES

    async def _release_deployment_if_ended(self, deployment: DeploymentRef) -> int:
        """
        Release a deployment another process unpublished, once its state, read again, says it still is.

        A message can arrive late or twice: a deployment disabled and enabled
        again meanwhile, whose runs started since are legitimate, must keep
        them. So the state is read again as the dispatch reads it; a
        deployment that serves releases nothing and stamps nothing. A read
        that fails releases: the message is the publisher's word that the
        deployment ended, and an unreadable state is no evidence it serves.

        Args:
            deployment: The deployment the message names.

        Returns:
            The number of holds released.
        """
        if await self._deployment_ended(deployment) is False:
            return 0
        return await self.release_deployment_holds(deployment)

    async def start_task(
        self,
        request: Dict[str, Any],
        conn: TaskConn = None,
        *,
        wait_for_running=False,
        client_id: str = '',
        user_id: str = '',
        team_id: str = '',
        org_id: str = '',
        run_kind: str = 'dev',
        owner_kind: str = '',
        trigger: str = '',
        developer_id: str = '',
        deployment: Optional[DeploymentRef] = None,
        rung: str = '',
        version: Optional[int] = None,
        pinned: bool = False,
        caller_id: Optional[str] = None,
        env_team: Optional[str] = None,
        owner_account: Optional[AccountInfo] = None,
        deployment_epoch: Optional[float] = None,
        listing: Optional[Listing] = None,
        app_id: str = '',
        by_reference: Optional[AppPipeRef] = None,
    ) -> Dict[str, Any]:
        """
        Resolve a spec to a control and acquire its hold on an engine, starting one if needed.

        A SPEC call (plan 3.3, 3.4): the caller's control with the same
        ``(rung, project_id, hash(resolved config))`` is reused (with
        ``useExisting``, their live control of that ``project_id`` whatever
        its configuration); otherwise one is created and holds the engine
        for the spec's shape, started when none is live. A spec whose config differs under the same
        ``project_id`` is simply another control on the same engine. An
        ``env`` the call sends (an older client's) is applied to nothing and
        refuses nothing: the reply lists it in ``ignored``.

        This method handles the complete task creation process including validation,
        registry management, resource allocation, and startup coordination. It
        supports both interactive debugging and batch execution modes.

        Args:
            request (Dict[str, Any]): Task creation request containing:
                - arguments: Task configuration including the pipeline, which
                  must carry its ``project_id``; an optional ``token`` overrides
                  that id and is not a credential
                - command: Must be 'execute', the only start; a request naming
                  no command, or any other, is refused
            conn (TaskConn, optional): Connection to associate with task for monitoring
            wait_for_running: Answer only once the run started: its engine
                confirmed running, or its source runs by itself (a listener,
                a scan) and already completed cleanly
                (``TaskEngine.wait_for_running(start=True)``). A failed run
                raises its failure.
            user_id / team_id / org_id: The run's row of the rung table (plan
                8.3): the ledger user ('' for a run with no caller but an
                unattended ``@me``), the ledger team ('' on ``@org`` and
                ``@public``) and the paying org. The owner is one of them, by
                ``owner_kind``.
            developer_id: The owner org's developer id — the address namespace.
                Required: the address exists from the first run.
            deployment: The deployment a deployment run resolved through
                (trusted dispatch only); its disable/remove releases the hold.
            rung: The rung that answered, stamped from the audience (trusted
                dispatch only for a deployment run): ``'me'``, ``'team'``,
                ``'org'`` or ``'public'``; a dev run is ``'spec'``. It must fit
                the run: ``@me`` is user-owned, ``@team`` team-owned, ``@org``
                org-owned, ``@public`` user-owned (a caller's) or org-owned
                (unattended).
            version: The artifact version a published rung started from.
            pinned: ``version`` was named by the call and is not the rung's
                published version (plan 3.2): its own identity.
            caller_id: The caller the control runs for. Default: ``user_id``
                on a dev run, none on a deployment run.
            env_team: The run's team layer (plan 6.2): the team its doors
                and node connections resolve through. Default: ``team_id``.
            owner_account: The session the pipeline's declared ``roots`` are
                resolved through (plan 2.5): the caller's. None for a run with
                no caller, whose team names cannot be resolved.
            deployment_epoch: Monotonic time the trusted dispatch READ the
                deployment's state, before it loaded the artifact. A
                disable/remove after that moment refuses the control instead
                of registering it (plan 7.2): the window between the state
                read and the registration is closed. Default: now.
            listing: The store listing of the version a published rung
                started from (trusted dispatch only). Default: free.
            app_id: The app a ``@spec`` run is started for (attribution
                only, its grammar already checked); '' for none. The caller passes
                the app's namespace as ``developer_id``. The control carries
                it to its usage rows, its index key holds it (the same spec
                for another app, or for none, is another control) and so
                does its engine's key. Only a dev run takes one.
            by_reference: The app pipe the request's ``pipeline`` was loaded
                from by the server's own resolver (``app_pipe``, R252), for
                ``app_id``'s by-reference run; None for a pipeline the call
                sent. Passed by ``TaskCommands.on_execute`` only, never
                taken from arguments: the control carries it, its index key
                ends in ``#ref.<version>`` (each version of the app's pipe a
                control of its own) and its connection choices are the app's.
                A ``token`` override is refused with it.

        Returns:
            Dict[str, Any]: The task's identity; ``token`` carries the CONTROL
                ID for every verb after this, ``address`` the
                ``developerId.pipelineId.source`` beside it, ``converged``
                ``'started'`` when this call created the control and
                ``'none'`` when an existing one answered, ``ignored`` what of
                the call was not applied: ``env`` when it sent a non-empty one,
                ``pipeline`` when a ``useExisting`` attach kept another spec

        Raises:
            TaskError: TASK_INVALID_ARGUMENT when the spec has no
                ``project_id`` (``field='project_id'``), or when an identity,
                the project id (or the ``token`` override of it), the source
                or a component id breaks the address grammar, or when a dev
                launch does not name the authenticated user
            ValueError: If launch type is invalid, or a deployment run is
                already live under its index key
            RuntimeError: If the pipeline is missing, empty or not an object
            Exception: If task creation or startup fails

        Task Creation Process:
        1. Parse and validate request parameters and identities
        2. Validate the pipeline and derive the address, the rung and the
           configuration identity (the resolved config by stack index)
        3. Reuse the caller's control of that identity when it is live
        4. Compute the engine key from the spec's shape (plan 7.2)
        5. Under the engine key's start lock: attach to the live engine of
           that key, or create and start one
        6. Register the control, minted with its id, holding the engine
        7. Return the control id for client use

        Launch Type:
        - EXECUTE (the only one a start takes): the control lives on its own idle ttl
        """
        # What this call passed that the control answering it does not run:
        # ``useExisting`` attached to a live control of another spec
        # (``pipeline``), added below; and an ``env``, which no call applies
        ignored: List[str] = []

        def _return_results(control: TaskControl, reused: bool = False) -> Dict[str, Any]:
            """
            Return the task's identity, the control id in the token slot (plan 3.1 stamps).

            Args:
                control (TaskControl): The control that answered.
                reused (bool): True when an existing control of the same
                    identity answered rather than one created by this call;
                    ``converged`` says the same in the plan's words.
            """
            # Step 1: the identity stamps, and what the call passed that was not applied
            result = self._identity_stamps(control, reused=reused)
            result['converged'] = 'none' if reused else 'started'
            result['ignored'] = list(ignored)
            return result

        # Initialize task control structure for new task
        control = TaskControl()

        # For launch/exec token is in args. An explicit "arguments": null is a
        # request with no pipeline, refused by the guard below.
        args = request.get('arguments') or {}
        # useExisting: attach to the caller's live @spec control of this
        # project_id whatever its configuration (the running spec is kept)
        use_existing = bool(args.get('useExisting', False))

        # An env an older client still sends fills nothing (the server fills
        # no ${...} text) and refuses nothing: the reply names it
        if args.get('env'):
            ignored.append('env')

        # Extract TTL from args (use server-configured default if not provided); a value
        # that is not a finite number of seconds, 0 or more, is refused before any work
        ttl = args.get('ttl', CONST_DEFAULT_TTL)
        if ttl is not None:
            ttl = parse_ttl(ttl)

        # The token argument overrides the pipeline-id segment of the address
        # (the spec's project_id). It is an identity choice inside the
        # caller's own namespace, never a credential: it is validated with the
        # same segment grammar as project_id, and the developer id, the owner
        # and the registry key are still derived by the server.
        token_override = args.get('token')
        if token_override is not None:
            validate_segment(token_override, 'token')

        # Identity boundary: the ids that enter the registry key, the monitor
        # keys and the storage tree carry no path or audience characters. A
        # run with no caller carries no ledger user (but an unattended @me,
        # whose publisher is its user), and @org and @public no ledger team
        control.client_id = client_id
        control.userId = validate_identity(user_id, 'userId') if (user_id or run_kind == 'dev') else ''
        control.teamId = validate_identity(team_id, 'teamId') if (team_id or run_kind == 'dev') else ''
        control.orgId = validate_identity(org_id, 'orgId') if (org_id or owner_kind == 'org') else ''
        control.caller_id = (user_id if run_kind == 'dev' else '') if caller_id is None else caller_id
        control.env_team = team_id if env_team is None else env_team
        # Run classification MUST be set before the key is built below: the
        # registry key scopes by the run's OWNER (user for dev, team for
        # deploy), which is derived from run_kind.
        control.run_kind = run_kind
        # The identity block of the task file is filled from client_id; on a
        # dev launch that MUST be the authenticated user (plan S13).
        if run_kind == 'dev' and client_id != user_id:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                'A dev run must be launched as the authenticated user',
                field='userId',
            )
        # Owner scope: explicit when the launch path knows the rung (@me -> user,
        # @team -> team); else derived from run_kind. MUST precede key
        # building and monitor-key building — both scope by the owner.
        # A team-owned DEV run is rejected outright: no launch path produces
        # it, and its key would collide with the same team's deploy run.
        if owner_kind in ('team', 'org') and run_kind == 'dev':
            raise ValueError(f'owner_kind={owner_kind!r} is only valid for deploy runs')
        control.owner_kind = owner_kind or ('team' if run_kind == 'deploy' else 'user')
        if control.owner_kind not in OWNER_KINDS:
            raise ValueError(f'invalid owner_kind: {owner_kind!r}')
        # The address namespace: every run has one from its first start.
        if not developer_id:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                developer_id_required('Running a pipeline'),
                field='developerId',
                # What the account lacks, not a malformed value: a malformed
                # developer segment is refused with the same code and field
                # (address.validate_segment), and must not read as this
                requires='developerId',
            )
        control.developer_id = developer_id
        # The app the run is started for: a dev run's only. A published rung
        # is paid for through its publication, so an app there is a caller's
        # mistake in the trusted dispatch, refused rather than dropped
        if app_id and run_kind != 'dev':
            raise ValueError('only a spec run is started for an app')
        # A by-reference run is the app's own pipe exactly as its version
        # shipped it (R252): it is the run's app's, and nothing of the call
        # renames it, so a token override is refused rather than applied
        if by_reference is not None:
            if by_reference.app_id != app_id:
                raise ValueError("a by-reference run is started for its pipe's app")
            if token_override is not None:
                raise TaskError(
                    TaskError.INVALID_ARGUMENT,
                    "A run of an app's own pipe takes no token override: it runs as the app's version shipped it",
                    field='token',
                )
        control.app_id = app_id
        control.by_reference = by_reference
        control.pipeline = args.get('pipeline', None)
        control.source = args.get('source', None)

        # Validate required pipeline configuration. Checked before the first
        # read of the pipeline below, which would otherwise fail first with an
        # AttributeError or TypeError that does not say what is missing. An
        # empty pipeline or one that is not an object (such as a .pipe path
        # sent as `pipeline`) is refused the same way.
        if not isinstance(control.pipeline, dict) or not control.pipeline:
            raise RuntimeError(
                'Pipeline configuration is missing or invalid. Pass the pipeline object itself; '
                'to run a .pipe file, pass its path as filepath.'
            )

        # Apply the token override as the spec's project_id. The pipeline is
        # copied so the caller's object is not rewritten, and the control
        # records the spec it actually runs (its identity hashes it).
        if token_override is not None:
            control.pipeline = {**control.pipeline, 'project_id': token_override}

        # If a source was not specified, in the args, get it from the pipeline
        if not control.source:
            control.source = control.pipeline.get('source', None)

        # If the pipeline doesn't have a source, find the implied source
        if not control.source:
            control.source = resolve_implied_source(control.pipeline)
            if control.source is None:
                raise ValueError(
                    'Pipeline has no source. Select a source component or add a node configured as a source.'
                )

        # The checks every spec passes, a restart's included: the source
        # stamped, the project id required, the address grammar and the
        # format marker; the address and the source's provider come from the
        # pipeline that passed (the parameters map is checked with its nodes)
        self._admit_spec(control)

        # The rung and the handle. The rung is STAMPED from the audience that
        # answered (plan 8.3), never derived from the owner: a dev run is
        # @spec; a deployment run's rung comes from the trusted dispatch and
        # must fit its owner: @me is user-owned, @team team-owned, @org
        # org-owned, and @public either a caller's own (user-owned) control
        # or the unattended run of the store pointer (a schedule, a run-now),
        # which the org owns. The control id is minted here and is the
        # registry key; it leaves with the result only when this call creates
        # the control (plan section 1)
        rung = rung or ('spec' if control.run_kind == 'dev' else '')
        fits = _RUNG_OWNERS.get(rung, ('', ()))
        if fits[0] != control.run_kind or control.owner_kind not in fits[1]:
            raise ValueError(f'rung {rung!r} does not fit a {control.owner_kind}-owned {control.run_kind} run')
        if not control.owner_id:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'A {control.owner_kind}-owned run needs its {control.owner_kind} id',
                field='owner',
            )
        control.rung = rung
        control.control_id = control.key = mint_control_id()

        # Caller-side settings: they belong to the control and never enter
        # the engine key
        control.trigger = trigger
        control.ttl = CONST_DEFAULT_TTL if ttl is None else ttl
        control.trace_level = args.get('pipelineTraceLevel')
        control.deployment = deployment
        control.version = version
        control.listing = listing or Listing()
        control.pinned = bool(pinned and version is not None and control.rung != 'spec')

        # A task starts by execute and nothing else: a request naming no
        # command, or any other, is refused, never defaulted
        command = request.get('command')
        if command != LAUNCH_TYPE.EXECUTE.value:
            raise ValueError(f'Invalid launch type: "{command}"')
        control.launch_type = LAUNCH_TYPE.EXECUTE

        # Everything a start resolves and checks before the control holds an
        # engine, in the one implementation a restart runs too: the roots,
        # the credit, the engine shape, the stored config and its identity,
        # the global key and the hosted policy. A node's cloud database is not
        # among them: it is authorized per handle at its open (R7 §7.5)
        shape = await self._build_spec(control, args, owner_account=owner_account, told=owner_account)
        # A name call's start (``_start_from_pin``) checked the source's kind before the nodes were resolved for the
        # run: checked again on the spec as built, before anything is acquired
        self._require_control_of_self_driven(control, shape, owner_account)
        key = shape.key

        def _same_spec(existing: TaskControl) -> bool:
            """Whether ``existing`` runs this call's spec: its configuration and roots on the engine of this shape.

            Keys compare without the control they name: a self-driven source's engine
            key names its one control, and this call's spec was keyed on its own.
            """
            return (
                existing.config_hash == control.config_hash
                and existing.roots == control.roots
                and key_shape(existing.spec_engine_key) == key_shape(key)
            )

        def _note_attached(existing: TaskControl) -> None:
            """
            Say what a ``useExisting`` attach did not apply: another spec.

            The live control is kept as it runs; the reply's ``ignored`` names
            what of this call it ignored, so an edit-and-rerun loop never
            silently measures the old configuration (a restart applies it).
            """
            if not _same_spec(existing):
                ignored.append('pipeline')
                self.debug_message(
                    f'Task "{existing.id}" is already running: reusing it (useExisting) and ignoring the '
                    'submitted pipeline, which differs from the running one. Restart the task to apply it.'
                )

        # The caller's controls under the same index key (rung, owner,
        # address): on @spec the one with the same configuration ON THE
        # ENGINE OF THIS SHAPE is REUSED (plan 3.4); a finished one is
        # replaced; a stopping one is passed over; a different
        # configuration, or the same configs rewired (another engine), is
        # left alone, another control. A deployment run is one per index
        # key: the pin path attaches before it starts
        for existing_control in self._task_control.lookup(control.index_key):
            # A caller's own pipeline whose engine is ending by itself is waited for: no second one starts beside it, and
            # this run goes on; unless somebody stops it or its engine meanwhile, which passes it over
            while control.rung == 'spec' and existing_control.ending and (use_existing or _same_spec(existing_control)):
                engine = existing_control.task
                if not await engine.settled() and engine.ends_unasked:
                    raise engine.still_ending()
            if self._task_control.get(existing_control.key) is not existing_control:
                continue
            # Read after the wait: another call may have started the run's engine again
            engine = existing_control.task
            if engine.state is EngineState.STOPPING and not existing_control.dormant:
                # A listener its stop left running still takes the input: no second one starts beside it
                self._require_not_left_running(engine, control.address)
                # Its engine is in teardown: it takes no new hold, and a reused
                # control would hand out an id the teardown is about to retire.
                # It stays registered meanwhile: the terminal events and the
                # run-log close are delivered through it, and the stop that
                # began the teardown removes it once they are
                continue
            if engine.is_task_complete() and not existing_control.dormant:
                # Its engine is done: replaced. Its subscriptions stay: they
                # are the replacement's too. Its holds go by the hold rule: an
                # engine it still drained stops when this was its last hold
                self._unregister_control(existing_control, keep_hold=True)
                self._release_holds_soon(existing_control, 'restart')
                self.debug_message(f'Replaced finished task "{control.id}"...')
                continue
            if control.rung != 'spec':
                raise ValueError(f'Pipeline is already running (task {existing_control.id}); stop it and run again.')
            if not use_existing and not _same_spec(existing_control):
                continue
            # The same identity, or useExisting on the caller's live control
            # of this project_id: a dormant control's engine starts again
            # under its key, and the caller gets the control it already has;
            # a useExisting attach keeps the control's spec and says so
            if use_existing:
                _note_attached(existing_control)
            # An attach is activity on the control: its idle ttl runs from
            # this call, before a dormant engine's start below can take long
            existing_control.touch()
            # Reusing asks the account nothing about databases: the engine
            # holds none, and each handle a binding opens is authorized at
            # its open, with the binding's own caller (R7 §7.5)
            await self.ensure_engine(existing_control)
            # A wait on a start: a source that runs by itself and already
            # finished cleanly started (TaskEngine.wait_for_running). The
            # start has settled: the idle clock runs from here, not from
            # before a start that may have outlasted the ttl
            if wait_for_running:
                await existing_control.task.wait_for_running(start=True)
                existing_control.touch()
            return _return_results(existing_control, reused=True)

        # The moment the deployment's state is known good: the dispatch's read,
        # or now for a run that resolved no deployment
        state_epoch = time.monotonic() if deployment_epoch is None else float(deployment_epoch)
        reused: Optional[TaskControl] = None
        # Whether this call built the engine (its start tells every holder its
        # run began), or attached to one another holder already runs (R59)
        built = False
        joining = asyncio.Event()

        def _build() -> TaskEngine:
            """Build this call's engine for the gate, noting that this call started it."""
            nonlocal built
            built = True
            return self._new_engine(control, shape)

        def _register(engine: TaskEngine) -> None:
            """Take this call's hold on ``engine`` under the gate, or hand it the twin that registered meanwhile."""
            nonlocal reused
            # A twin registered while this call waited in the gate (two
            # launches of one spec passed the lookup above together): the
            # caller gets that control and takes no hold of its own, never a
            # second control of the same spec; useExisting attaches to it as
            # it runs. A deployment run reads as already running, as above
            for twin in self._task_control.lookup(control.index_key):
                # A live twin on this engine, of this spec (or any spec, for useExisting)
                if twin.task is not engine or not twin.live or not (use_existing or _same_spec(twin)):
                    continue
                if control.rung != 'spec':
                    raise ValueError(f'Pipeline is already running (task {twin.id}); stop it and run again.')
                reused = twin
                return
            # A deployment disabled or removed while the artifact loaded or the
            # engine started never gets a registered control (plan 7.2)
            self._refuse_if_revoked(control, state_epoch)
            # Hold it (a deploy-rail hold does not age the engine), register
            # the control and schedule its idle expiry
            engine.acquire(control.key, control.ttl, control.ages_engine)
            control.task = engine
            control.registered_at = state_epoch
            self._task_control[control.key] = control
            control.touch()
            self._schedule_control(control)
            # It read its version before a bus gap whose re-check did not see it
            if control.deployment is not None and self._versions_gap_at > state_epoch:
                self._start_version_recheck([control])
            # Attached to an engine another holder runs: this start tells the
            # control's listeners its run began (below). Until it has, a
            # restart waits on the barrier, so no listener
            # hears a later move's end before this begin. Set in the step that
            # registered the control, with no await between
            if not built:
                control.restarting = joining

        # Attach to the live engine of the key, or start one (the start gate).
        # A call cancelled on its way (the server stopping) rolls back as a
        # failed one does, below: the engine's start ends its run, the gate
        # takes it out of the pool, and the control this call registered goes
        try:
            await self._acquire_engine(key, _build, _register, address=control.address)

            # The gate answered with a twin: the caller's control already runs.
            # A twin may run another spec than the one this caller submitted
            # (useExisting, said in ``ignored``)
            if reused is not None:
                if use_existing:
                    _note_attached(reused)
                # An attach is activity on the twin, as on a control found before the gate; once a start
                # it waited on has settled, its idle clock runs from then
                reused.touch()
                if wait_for_running:
                    await reused.task.wait_for_running(start=True)
                    reused.touch()
                return _return_results(reused, reused=True)

            # A new control attached to an engine another holder already runs:
            # that engine's start told its own holders, not this one, so this
            # start sends the control's begin, as a request's join does (R59).
            # The control is busy until the join settles, as through a request:
            # the TTL pass never releases it before the call returns its token,
            # and its idle clock runs from the join's end
            if not built:
                control.begin_request()
                try:
                    await self._announce_joined(control, control.task)
                finally:
                    control.end_request()
                    joining.set()
                    if control.restarting is joining:
                        control.restarting = None

            self._debug_task_started(control, trigger, control.ttl)

            # Retrieve the task instance for status monitoring
            if wait_for_running:
                # Block until the engine confirms running, or a source that
                # runs by itself completed cleanly (a fast scan started and
                # finished); an engine that never does (no event for
                # CONST_MAX_READY_TIME) is engine_start_failed
                try:
                    await control.task.wait_for_running(start=True)
                except TimeoutError as exc:
                    raise TaskError(
                        TaskError.ENGINE_START_FAILED,
                        f'The engine {control.task.engine_key!r} did not confirm running: {exc}',
                        address=control.address,
                        engineKey=control.task.engine_key,
                    ) from exc
                # The start has settled: the idle clock runs from here, not from the registration before a start
                # that may have outlasted the ttl
                control.touch()

            # Return formatted results: this call created the control
            return _return_results(control)

        except (Exception, asyncio.CancelledError) as error:
            # Read before the release below can stop the engine: whether it failed to start by itself
            if _engine_failure(error, control.task):
                error.engine_failed = True
            # A barrier this call set goes with it: nothing waits on a control that is not kept
            joining.set()
            if control.restarting is joining:
                control.restarting = None
            # Distinguish a genuine creation failure from a user-requested
            # stop that raced with startup / wait_for_running.  When the user
            # terminates before the task reaches RUNNING, the exception
            # propagates here but the task was NOT a creation failure. A call
            # cancelled part way is cleaned up the same way, in the call:
            # nothing it registered outlives it, a launch index entry included
            engine = control.task
            if engine is not None:
                self._unregister_control(control, keep_hold=True)
                if not engine.is_live:
                    self.debug_message(f'Task stopped during startup: {control.id}...')
                else:
                    self.debug_message(f'Task creation failed, cleaned up: {control.id}...')
                # The hold rule: an orphan nobody holds stops, an engine other
                # controls hold is theirs and keeps running
                await self.release_hold(engine, control, 'user')
            raise

    # ==== Spec calls: the checks a start and a restart share =====================

    @staticmethod
    def _admit_spec(control: TaskControl) -> None:
        """
        The checks every spec passes before anything is resolved for it: a start's and a restart's.

        ``control.pipeline`` and ``control.source`` are set (the source
        resolved). The pipeline is stamped with its source defaults, so a
        stored copy and a started one compare equal; its ``project_id`` is
        required; the project id, the source and every component id are held
        to the address grammar; the pipeline must carry its format marker
        (the root ``schema: 2``). A ``${...}`` in the pipeline is text, passed
        on as written. The address and the source component's provider are
        set from the pipeline that passed. The ``parameters`` map is checked
        by ``_build_spec``, once the nodes it targets are resolved.

        Args:
            control: The control the spec is checked on (a new one, or a
                restart's ``identity_copy``).

        Raises:
            TaskError: TASK_INVALID_ARGUMENT for a missing ``project_id``
                (``field='project_id'``), a broken address grammar or a
                pipeline without its format marker.
            ValueError: The source component is not in the pipeline.
        """
        # Step 0: a note is no node. The control runs the pipeline without its
        # notes, so nothing resolved, keyed, written to the task file or
        # fetched for the run ever meets one (the stored document keeps them)
        control.pipeline = without_notes(control.pipeline)

        # Step 1: the resolved source stamped, and a config for the source
        # component, so a stored pipeline and a started one read the same
        _apply_source_defaults(control.pipeline, control.source)

        # Step 2: project identity is project_id on the flat project: the
        # SHORT, dot-free id. It is REQUIRED (plan 2.2, section 1): the
        # control's identity hangs off it, so nothing is minted in its place
        control.project_id = control.pipeline.get('project_id', None)
        if not control.project_id:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                'The pipeline has no project_id; a spec names the pipeline it belongs to',
                field='project_id',
            )

        # Step 3: the address grammar (single dot-free segments), then the
        # format marker (a deployment run and a run of an app's own pipe run
        # a registry version, as validate of that pipe says)
        validate_component_ids(control.pipeline)
        _require_format(control.pipeline, version=_runs_a_version(control))

        # Step 4: the address, and the provider of the source component
        control.address = build_address(control.developer_id, control.project_id, control.source)
        control.id = control.address
        control.provider = next(
            (c.get('provider') for c in control.pipeline.get('components', []) if c.get('id', '') == control.source),
            None,
        )
        if not control.provider:
            raise ValueError(f'Source "{control.source}" not found in pipeline')

    async def _build_spec(
        self,
        control: TaskControl,
        launch_args: Dict[str, Any],
        *,
        owner_account: Optional[AccountInfo],
        told: Optional[AccountInfo] = None,
        roots: Optional[Tuple[Any, ...]] = None,
        nodes: Optional[Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]] = None,
        record: bool = True,
    ) -> EngineShape:
        """
        Everything a start resolves and checks for an admitted spec, before the control holds an engine.

        One implementation for a start (on the new control) and a restart
        (on the control's ``identity_copy``, so a failure touches nothing).
        On ``control`` it sets the parameters map, the declared roots, the
        stored config and its identity, each node's credential and the
        global key, and it refuses what no start may run. It asks nothing
        about a node's cloud database: that is authorized per handle at its
        open (R7 §7.5).

        Args:
            control: The control, its identity and admitted spec set (``_admit_spec``).
            launch_args: The call's arguments (``threads``, ``args``, ``name``).
            owner_account: The session the declared roots resolve through, or
                None for a run with no caller.
            told: The person a credential refusal goes to: the caller on a
                start, the restarting person on a restart, None for a run-now
                or a schedule. It names a node's connection only to them, and
                only one their own list shows (``resolve_credentials``).
            roots: The declared roots as the run's person already resolved
                them, kept as they are instead of resolved through
                ``owner_account``: a restart by another person of the same
                pipeline (``restart_task``). None resolves them.
            nodes: The run's published and seeded nodes (``TaskControl.nodes``,
                ``TaskControl.platform_nodes``) as its person was served them,
                kept instead of resolved through ``owner_account``'s rungs: a
                restart by another person of the same pipeline. None resolves
                them.
            record: Whether the credential resolution records the run's
                requirements (``resolve_credentials``): False for a restart by
                another person (``restart_task``), which runs the run's own
                pipeline, whose requirements cannot change.

        Returns:
            The engine the spec runs on: its key, sharing, threads, launch
            arguments and whether its source drives itself.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT for a malformed parameters map, a
                root the owner cannot reach, or a pipeline writing the server's
                ``credential`` key; TASK_ENGINE_START_FAILED for a spec that
                cannot be keyed; TASK_AUTH_REQUIRED naming every node no keyring
                row can be chosen for.
            OutOfCreditsError: A dev run whose org may not spend.
            ValueError: A pre-launch refusal (a node's variable
                still set on the engine, the hosted policy, or on a hosted
                engine a pipeline argument its launch would refuse) refuses the
                spec, or a node's credential cannot be served (a type the
                server does not know).
            PermissionError: A spec on ``@public`` declares roots, or names a
                published node no rung serves its owner.
        """
        # The nodes the pipeline names, as the owner's rungs serve them: the published ones (``nodes``,
        # whose versions the server keeps apart on one disk) and the seeded ones (``platform_nodes``), both
        # handed to the run when it asks for its nodes over its data channel (node_fetch). Every lookup of
        # this request sees both kinds' definitions, and no other request does. Another person's restart
        # keeps the versions the run's person was served, never the ones the restarter's rungs serve
        if nodes is not None:
            control.nodes, control.platform_nodes = dict(nodes[0]), dict(nodes[1])
        else:
            control.nodes, control.platform_nodes = await node_store.resolve_kinds(owner_account, control.pipeline)
        node_store.use({**control.platform_nodes, **control.nodes})

        # The requirement files of exactly those versions, by the node's folder name: the run's task file
        # carries them, so the run installs before it has downloaded a node. Gathered from the rows the
        # control now holds, so a restart that kept its nodes keeps their requirement files with them.
        # A node the server's node sources define runs from the sources, so its files are the sources'
        control.node_requirements = await node_store.run_requirements(
            control.pipeline, [*control.platform_nodes.values(), *control.nodes.values()]
        )

        # Step 0b: the parameters map against the nodes it targets, now that their definitions are known
        _require_valid_parameters(control.pipeline)

        # Step 1: the parameters map the pipeline declares (and the caches
        # built for another pipeline go)
        control.setup_declared_parameters()

        # Step 2: the declared roots (plan 2.5), resolved through the run's
        # OWNER: a root the owner could not reach in a session refuses it.
        # @public runs none, whichever call puts the spec on the control (a
        # start from the store, or a restart of a caller's public control):
        # the store serves callers of every org, so a pipeline that reaches
        # team or org trees never runs there
        if control.rung == 'public' and control.pipeline.get('roots'):
            raise PermissionError(
                f'{control.address!r} runs on @public, which does not run a pipeline that declares roots '
                f'({", ".join(map(str, control.pipeline["roots"]))}): it would reach team or org files'
            )
        if roots is not None:
            # Resolved as the run's person by the start (or that person's own
            # restart): kept, never resolved again through another session
            control.roots = tuple(roots)
        else:
            try:
                control.roots = declared_roots(
                    control.pipeline.get('roots'),
                    owner_kind=control.owner_type,
                    owner_id=control.owner_id,
                    org_id=control.orgId,
                    account_info=owner_account,
                )
            except ValueError as exc:
                raise TaskError(TaskError.INVALID_ARGUMENT, f'The pipeline cannot start: {exc}', field='roots') from exc

        # Step 3: credit, before anything launches (plan 0 S9): a dev run's
        # paying unit is its control's org; a published rung's callers are
        # checked per request by the data path
        if control.run_kind == 'dev':
            await self._require_start_credit(control)

        # Step 4: the spec's two identities (plan 7.2, section 1): the engine
        # key from its SHAPE, the control's configuration from its resolved
        # config by stack index (an unkeyable spec is engine_start_failed).
        # The open carries the config as the spec stores it (the engine
        # resolves it); the resolved view identifies the control, so a
        # spelled-out default is not another control
        key, threads, content = self._engine_shape(control, launch_args)
        control.config = [dict(entry) for entry in content.stored_by_index]
        control.config_hash = config_hash(content)

        # Step 4a: each node whose service declares a credential: the keyring
        # row a level chose for its caller, and the value its config carries under
        # ``credential``. Before the global key, which
        # hashes that value: it names this control, so a pipeline with a
        # credential never shares an IGlobal with another control. Another
        # person's restart runs the run's own pipeline, whose requirements
        # cannot change: it records none, so one refused after its awaits
        # leaves the person's requirements as they are
        await resolve_credentials(control, told, record=record)

        # Step 5: the hash of the config's RESOLVED view is the control's
        # global key: controls whose nodes resolve to the same values share
        # one IGlobal per node, a spelled-out default included
        control.refresh_global_key()

        # Step 6: the pre-launch refusals hold for EVERY control before it holds
        # an engine, a warm one included (an engine's own start checked its first
        # control only): on every engine, a node whose engine environment still
        # sets a variable it once read (R427); on a hosted one, the hosted policy
        # (nosaas nodes, the stdio MCP transport)
        refusal = hosted_refusal(control.pipeline)
        if refusal:
            raise ValueError(refusal)

        # Step 6a: the pipeline's own arguments by the policy its launch applies (TaskEngine.start_task asks
        # again): on a hosted engine the whole of it (hosted_pipeline_args_refusal), on every other the
        # $ENV[...] part (pipeline_args_macro_refusal). Refused here, before a restart puts the spec on the
        # control and lets go of the engine it runs on, never first by the start of the engine the next
        # request would launch
        pipeline_args = list(launch_args.get('args') or [])
        if _is_saas_engine():
            refusal = hosted_pipeline_args_refusal(pipeline_args)
        else:
            refusal = pipeline_args_macro_refusal(pipeline_args)
        if refusal:
            raise ValueError(refusal)

        # Step 7: the engine it runs on. A bare key is a SHARED engine (plan
        # 7.2): nobody's, every value riding each control's open. Whether its
        # source drives itself goes with it: such an engine runs work no
        # caller sent, on the configs its task file carries
        shared = not key_owner(key)
        return EngineShape(
            key=key,
            shared=shared,
            threads=threads,
            launch_args=launch_args,
            self_driven=content.self_driven,
            nodes=control.nodes,
            platform_nodes=control.platform_nodes,
            node_requirements=control.node_requirements,
        )

    @staticmethod
    def _identity_stamps(control: TaskControl, *, reused: bool) -> Dict[str, Any]:
        """
        The identity a start or a restart answers with: the control id in the token slot (plan 3.1 stamps).

        Args:
            control: The control that answered.
            reused: True when an existing control answered (a reuse, a
                restart), False when this call created it.

        Returns:
            ``{id, token, address, projectId, source, provider, reused,
            engineKey}``, plus ``appId`` for a run started for an app.
        """
        # Step 1: who answered, and the engine its spec runs on (for a control
        # a restart moved, the one its next request starts or joins)
        result = {
            'id': control.id,
            'token': control.control_id,
            'address': control.address,
            'projectId': control.project_id,
            'source': control.source,
            'provider': control.provider,
            'reused': reused,
            'engineKey': control.spec_engine_key,
        }
        if control.app_id:
            result['appId'] = control.app_id
        return result

    async def _apply_spec(self, control: TaskControl, spec: TaskControl, shape: EngineShape) -> str:
        """
        Put a checked spec on a live control IN PLACE, by what the engine key and the global key say.

        The control keeps its id, its registry entry and its monitors;
        nothing is started and no open request is cancelled.

        - Both keys unchanged: nothing restarts. The control takes what
          neither key sees (the stored pipeline, its parameters map).
        - The engine key unchanged, the global key changed: the control takes
          the spec on the SAME engine and keeps its hold; the old key's
          IGlobals are released there when no other holder runs on it (a
          slot a request still holds ends at that request's close), and the
          next open builds the new key's.
        - The engine key changed, or the engine cannot serve the new spec
          though its key is the same (it is not running: stopped, failed or
          finished; or its source drives itself on configs other than the
          new spec's: a listener, a poller or a scan runs work no caller
          sent, configured with the configs its task file was written with,
          ``_self_driven_config_differs``, R284): the control takes the spec
          and its next request starts or joins the engine of ``shape``
          (``moved_to``). The engine it leaves keeps the control's hold only
          while requests through the control are still open there
          (``draining``), and the hold goes by the hold rule at the last of
          them (``settle_drains``), at once when there are none. That hold
          lets the engine age whatever the control's ttl
          (``TaskEngine.age_hold``): a request the engine itself ended there
          (a pipe it reaped idle, of which the server hears nothing) still
          counts as open, and the engine's stop on its inactivity timer is
          what ends it.

        The decision and the swap run with no await between them, on the
        control as it is at that moment.

        Args:
            control: The registered control.
            spec: The control the new spec was checked on (``_build_spec``).
            shape: The engine the new spec runs on.

        Returns:
            ``'none'``, ``'globals'`` (the global key changed on the same
            engine) or ``'engine'`` (the control moved off its engine).
        """
        # Step 0: the spec was checked on a control of its own; a key that names
        # a control (a self-driven source's: one control per engine) must name
        # this one before it is compared or moved to
        shape = replace(shape, key=key_for_control(shape.key, control.control_id))

        # Step 1: the engine the control runs its spec on now (none when a
        # restart already moved it and no request has started the new one),
        # the key it runs on there, and the names its pipeline gives the
        # stack: requests still open there keep reporting by them
        running = None if control.moved else control.task
        old_key = control.global_key
        old_names = control.index_map

        # Step 2: an engine change is another key, or an engine of the same key
        # that cannot serve the new spec: one that is not running (stopped,
        # failed, finished: the next request starts one of the new spec),
        # or one whose source drives itself on configs other than the new
        # spec's; a join is held to the same rule. An engine of request
        # sources takes another configuration in place: each open carries its
        # control's own
        moves = shape.key != control.spec_engine_key
        if not moves and running is not None:
            if not running.is_live:
                moves = True
            elif self._self_driven_config_differs(spec, running):
                moves = True

        # Step 3: the spec goes on the control, every cache with it. The key
        # is compared after: credential values checked on another control
        # named it until put_spec made them this one's
        control.put_spec(spec)
        changes_globals = control.global_key != old_key

        # Step 4: another engine: the next request starts or joins it, and
        # the engine left keeps the hold only for the requests open there.
        # That hold ages, a ttl-0 control's included: an open pipe the engine
        # reaped idle ends nowhere the server sees, so the engine's stop on
        # its inactivity timer is what ends it and lets the drain settle
        if moves:
            control.moved_to = shape
            if running is not None and not control.finishing_on(running):
                control.draining.append(Drain(engine=running, global_key=old_key, index_map=old_names))
                running.age_hold(control.key)
            self.debug_message(f'Task "{control.id}" restarted onto engine "{shape.key}"; its next request starts it')
            await self.settle_drains(control)
            return 'engine'

        # Step 5: a control already moved takes the new shape for its next request
        if control.moved:
            control.moved_to = shape
            return 'globals' if changes_globals else 'none'

        # Step 6: the same engine: a new key drops the old one there
        if changes_globals:
            self.global_key_changed(control, old_key)
            return 'globals'
        return 'none'

    def _set_caller_settings(
        self,
        control: TaskControl,
        *,
        ttl: float,
        trace_level: Optional[str],
        conn: Optional[TaskConn],
    ) -> None:
        """
        Take a restart's caller-side settings: what belongs to the control and to neither key.

        Args:
            control: The registered control.
            ttl: Its idle ttl from now (0: no idle limit).
            trace_level: Its trace level from now.
            conn: The restarting connection. Nothing takes it: every control
                is started by execute, and no connection owns one (a task keeps
                running when its client disconnects).
        """
        # Step 1: the trace level its next opens bind at
        control.trace_level = trace_level

        # Step 2: a restart is activity on the control, so its idle ttl (a new
        # one or the one it kept) runs from the restart: dated from the
        # control's last request, it could expire at the next pass. Only the
        # control's own clock moves: the engine a moved control left only
        # finishes requests there and keeps aging (``_apply_spec``)
        control.last_activity = time.monotonic()

        # Step 3: a new ttl reaches the hold on the engine of its spec (a
        # ttl-0 holder, like a deploy-rail one, keeps an engine from aging)
        # and its idle-expiry schedule; a new schedule entry makes the old one
        # stale (a ttl of 0 is never scheduled). A moved control's engine is
        # one it moved off: a hold it still has there only finishes requests
        # and keeps aging, and the engine it moved to takes the new ttl with
        # its hold
        if ttl != control.ttl:
            control.ttl = ttl
            if control.task is not None and not control.moved and control.key in control.task.holds:
                control.task.acquire(control.key, ttl, control.ages_engine)
            self._schedule_control(control)

    @staticmethod
    def _control_identity(control: TaskControl) -> Dict[str, Any]:
        """
        The identity every task event body of ``control`` carries, so clients filter it as they filter the engine's.

        Args:
            control: The registered control.

        Returns:
            ``{project_id, source, address, rung, version?, pinned?,
            controlId, runKind, eventTime}``, plus ``teamId``, ``userId``
            and ``audience`` where the control has them.
        """
        # Step 1: what names the run (its full address, rung and version:
        # TaskControl.run_identity) and when this was said
        identity: Dict[str, Any] = {
            'project_id': control.project_id or '',
            'source': control.source or '',
            **control.run_identity(),
            'controlId': control.key,
            'runKind': control.run_kind,
            'eventTime': time.time(),
        }

        # Step 2: the attribution and the publication, where the control has them
        if control.teamId:
            identity['teamId'] = control.teamId
        if control.userId:
            identity['userId'] = control.userId
        if control.audience:
            identity['audience'] = control.audience
        return identity

    def _lifecycle_body(self, control: TaskControl, action: str, **fields: Any) -> Dict[str, Any]:
        """
        One of the control's own task-lifecycle bodies, in the shape its engine sends them.

        Args:
            control: The registered control.
            action: ``'begin'``, ``'end'`` or ``'restart'``.
            **fields: What this action adds (``reason``, ``engineKey``).

        Returns:
            The body, with the identity every task event body carries.
        """
        return {
            'action': action,
            'name': control.display_name,
            'projectId': control.project_id or '',
            'source': control.source or '',
            **fields,
            **self._control_identity(control),
        }

    @staticmethod
    def _end_reason_of(engine: 'TaskEngine') -> Dict[str, Any]:
        """
        The ``reason`` an end told for ``engine``'s run carries: why that engine stopped, when it says.

        Args:
            engine: The engine whose run ended.

        Returns:
            ``{'reason': ...}``, or empty when the engine named none.
        """
        reason = getattr(engine, '_stop_reason', None) or getattr(engine, 'dormant_reason', None)
        return {'reason': reason} if reason else {}

    async def _task_lifecycle(
        self,
        control: TaskControl,
        action: str,
        *,
        delivers: Optional[Callable[[], bool]] = None,
        engine: Optional['TaskEngine'] = None,
        **fields: Any,
    ) -> None:
        """
        Send one of the control's own task-lifecycle events, in the shape its engine sends them.

        Args:
            control: The registered control.
            action: ``'begin'``, ``'end'`` or ``'restart'``.
            delivers: Whether the control still takes the event, asked under its lifecycle lock.
            engine: For a ``begin``, the engine whose run began.
            **fields: What this action adds (``reason``, ``engineKey``).
        """
        await self.broadcast_task_event(
            EVENT_TYPE.TASK,
            key=control.key,
            event={'event': 'apaevt_task', 'body': self._lifecycle_body(control, action, **fields)},
            delivers=delivers,
            engine=engine,
        )

    async def _announce_ended(self, control: TaskControl, reason: str) -> None:
        """
        Tell the control's task-channel listeners its run ended, when no end has reached them yet.

        An engine that stops tells every holder its run ended (``apaevt_task``
        ``end``, ``TaskEngine``'s teardown). Two runs end without it: a control
        a restart moved off its engine (``_announce_moved``), and a control
        removed before its engine's end reached it (``remove_task``: a
        terminate, an idle expiry, a closed connection, an unpublish), its
        engine going on for other holders, stopping only once the control is
        gone, or still tearing down. Whether an end already reached the
        listeners is read under the control's lifecycle lock
        (``TaskControl.run_ended``), never from the engine's state, so a run
        is told ended once: a restart of a run that already ended sends no
        second one.

        Args:
            control: The registered control.
            reason: Why the run ended (``'restart'`` for a move, else the removal's reason).
        """
        await self._task_lifecycle(control, 'end', reason=reason, delivers=lambda: not control.run_ended)

    async def _announce_restarted(self, control: TaskControl) -> None:
        """
        Tell the control's task-channel listeners a restart put its spec on the engine it runs on.

        A restart that keeps the control on its running engine (its globals
        changed, or nothing the engine runs did) ends no run and starts none:
        the listeners hear ``apaevt_task`` ``restart``, naming the engine it
        still runs on, and read the run as running with the new spec. A
        restart that moves it is told as an ``end`` (``_announce_moved``) and
        its next request's ``begin``; one of a control whose run already
        ended is told nothing.

        Args:
            control: The registered control, still on its engine.
        """
        await self._task_lifecycle(control, 'restart', engineKey=control.spec_engine_key)

    async def _announce_moved(self, control: TaskControl) -> None:
        """
        Tell the control's listeners that a restart moved it off its engine: its run ended, its next request starts one.

        A restart that moved a control off its engine leaves it with no
        engine until its next request, and the engine it left sends it
        nothing more of its own. Two events say so, to the two kinds of
        listener a run has:

        - the summary channel gets the status the control reads now
          (``status_view``: stopped, with ``awaitingRequestAfterRestart``);
        - the task channel (a list of running pipelines, ``addMonitor('*',
          ['task'])``) gets the lifecycle event it reads for any run that
          ended, ``apaevt_task`` with ``action: 'end'`` and ``reason:
          'restart'``. The control's next request sends ``begin``: the
          engine's own when it starts one, the control's
          (``_announce_joined``) when it joins one already running.

        The ``end`` goes first, and a request that would start or join the
        engine the control moved to waits for this whole announcement
        (``TaskControl.restarting``), so no listener hears the new run begin
        before the moved one ended.

        Args:
            control: The registered control.
        """
        # Step 1: the run's end on the task channel first, saying why it ended:
        # a listener closes the run on it, so nothing about the next run may
        # reach it before
        await self._announce_ended(control, CONST_MOVED_END_REASON)

        # Step 2: the control's own view, with the identity every task event
        # body carries (the status names the project with its own spelling)
        status = control.status_view()
        status.update(self._control_identity(control))
        await self.broadcast_task_event(
            EVENT_TYPE.SUMMARY, key=control.key, event={'event': 'apaevt_status_update', 'body': status}
        )

    async def _announce_joined(self, control: TaskControl, engine: TaskEngine) -> None:
        """
        Tell the control's task-channel listeners its run began: the control joined an engine another holder runs.

        An engine that starts tells every holder its run began
        (``apaevt_task`` ``begin``, ``TaskEngine.start_task``); the start gate
        holds the key's lock until that start returns, so a holder that joins
        later never hears it. Two controls join an engine another holder
        already runs, and a list of running pipelines would read neither as
        running:

        - a new control whose start attaches to it (``start_task``);
        - a dormant control (its engine stopped on its timer or crashed, or a
          restart moved it and ``_announce_moved`` told its listeners the run
          ended) whose next request joins it (``ensure_engine``), once per
          wake: only the request that moved the control's hold onto the
          engine sends it.

        So the server sends the control's own ``begin``, in the engine's
        lifecycle shape. The call that took the hold holds the control's
        barrier (``TaskControl.restarting``) until this returns, so a later
        move's ``end`` (a restart) goes out only once
        every listener was sent this ``begin``.

        Args:
            control: The registered control, now holding ``engine``.
            engine: The running engine it joined.
        """
        # Step 1: the run's begin on the task channel, as the engine's start says it, naming the engine joined
        await self._task_lifecycle(control, 'begin', engine=engine, engineKey=engine.engine_key)

    # ==== Spec calls: the two identities ========================================

    @staticmethod
    def _engine_shape(control: TaskControl, launch_args: Dict[str, Any]) -> Tuple[str, int, EngineContent]:
        """
        The engine key, thread count and resolved content of ``control``'s spec (plan 7.2).

        The key is the spec's SHAPE (plan 4.4): ``hash:ownerId`` on ``@spec``,
        the bare hash on the published rungs, where every control of that
        shape holds the one engine. Threads and args come from policy outside
        ``@spec``; a ``@spec`` call may set them, and one that departs from
        policy gets an engine of its own (``hash+digest:ownerId``), so a name
        call never attaches to a developer's non-default engine. A ``@spec``
        run started for an app gets an engine of that app's own the same way
        (the app is in the digest): the engine's remainder is its owner's
        debit, one row per engine run, which then names one app. The starter's
        values hold for the engine's life.

        One kind of shape keeps its owner on every rung: a self-driven source
        (a listener or a scan; read from the source's declared
        ``sourceKind``, ``EngineContent.self_driven``), whose engine runs the
        one listener its starting control configured. A shape with a
        RocketRide cloud database node takes the bare key of its rung like
        any other: the engine holds no database credential, and each handle
        is authorized at its open, for the binding's own control (R7 §7.5).
        The resolved config by stack index is the control's own identity and
        what its open carries.

        Args:
            control: The control (its pipeline, source, rung and owner are set).
            launch_args: The launch arguments (``threads``).

        Returns:
            ``(engine key, threads, content)``.

        Raises:
            TaskError: TASK_ENGINE_START_FAILED when the spec cannot be keyed.
        """
        try:
            # Step 1: the content, read from a copy of the spec, so the stored
            # configs it keeps share nothing with the control's pipeline
            content = engine_content(copy.deepcopy(control.pipeline), control.source, component_facts)
        except Exception as exc:
            # An unknown node or a config outside its schema: the spec cannot
            # be keyed, so it is refused here instead of starting over its raw
            # config (audit 2026-11-12)
            raise TaskError(
                TaskError.ENGINE_START_FAILED,
                f'The pipeline cannot start: {exc}',
                address=control.address,
                engineKey='',
            ) from exc
        # Step 2: the engine properties. Policy outside @spec; a @spec call's
        # own threads/args, when they depart from policy, key an engine of
        # their own
        threads = CONST_DEFAULT_MAX_THREADS
        properties = ''
        if control.rung == 'spec':
            requested_threads = launch_args.get('threads')
            if requested_threads is not None:
                threads = requested_threads
            engine_args = list(launch_args.get('args') or [])
            if threads != CONST_DEFAULT_MAX_THREADS or engine_args or control.app_id:
                properties = properties_digest(threads, engine_args, control.app_id)

        # Step 3: the key, its owner kept where the shape serves one owner only,
        # and its control where the source drives itself (one control's engine)
        nodes = {provider: node['sha256'] for provider, node in control.nodes.items()}
        key = content.key(
            rung=control.rung,
            owner_id=control.owner_id,
            properties=properties,
            control_id=control.control_id,
            nodes=nodes,
        )
        return key, threads, content

    @staticmethod
    def _require_not_left_running(engine: Optional[TaskEngine], address: str) -> None:
        """
        Refuse a start beside ``engine`` while the launch its stop gave up on still runs a self-driven source.

        A second engine of such a shape would take the same input. A door
        source's requests reach only the engine their control holds, so a door
        shape starts anew beside it.

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE with ``address``, ``engineKey`` and ``reason='stopping'``.
        """
        if engine is not None and engine.left_running and engine.self_driven:
            raise TaskError(
                TaskError.ENGINE_UNAVAILABLE,
                f'The engine {engine.engine_key!r} did not end when it was stopped and still runs; '
                'stop it again, or call again once it has ended',
                address=address,
                engineKey=engine.engine_key,
                reason='stopping',
            )

    def _new_engine(self, control: TaskControl, shape: EngineShape) -> TaskEngine:
        """
        Build (not start) an engine of ``shape`` on behalf of ``control``.

        A shared engine (a bare key, plan 7.2) names no user (S13), anchors
        no storage, traces nothing by default and is built from the spec's
        shape alone: ``TaskEngine`` drops whatever of ``control`` it would
        otherwise keep. A private engine (``hash:ownerId``) is its OWNER's: a
        user-owned one is its one caller's; a team- or org-owned one serves
        every caller of the publication, so it names no user and its own
        usage is the owner's (plan 8.3: the team whose publication does the
        work carries its cost).

        Args:
            control: The control the engine is started for.
            shape: The engine's key, sharing, thread count, launch arguments
                (``name``, ``args``) and whether its source drives itself.

        Returns:
            The new, not yet started engine.
        """
        # Step 1: the engine of the shape, for this control
        engine = TaskEngine(
            server=self,
            id=control.id,
            project_id=control.project_id,
            source=control.source,
            engine_key=shape.key,
            address=control.address,
            pipeline=control.pipeline,
            launch_args=shape.launch_args,
            launch_type=control.launch_type,
            provider=control.provider,
            shared=shape.shared,
            threads=shape.threads,
            trace_level='none' if shape.shared else control.trace_level,
            client_id=control.client_id if not shape.shared and control.owner_type == 'user' else '',
            team_id=control.teamId,
            org_id=control.orgId,
            run_kind=control.run_kind,
            owner_kind=control.owner_kind,
            trigger=control.trigger,
            self_driven=shape.self_driven,
            app_id=control.app_id,
            nodes=shape.nodes,
            platform_nodes=shape.platform_nodes,
            node_requirements=shape.node_requirements,
        )
        return engine

    @staticmethod
    def _shape_of(engine: TaskEngine) -> EngineShape:
        """
        The shape ``engine`` was built with: what starting it again under the same key builds.

        Args:
            engine: An engine (a stopped one, for a dormant control's next request).

        Returns:
            Its key, sharing, thread count, launch arguments and whether its
            source drives itself.
        """
        # Step 1: every property the engine was built with, read back off it
        return EngineShape(
            key=engine.engine_key,
            shared=engine.shared,
            threads=engine._threads,
            launch_args=engine._launch_args or {},
            self_driven=engine.self_driven,
            nodes=engine.nodes,
            platform_nodes=engine.platform_nodes,
            node_requirements=engine.node_requirements,
        )

    @staticmethod
    def _self_driven_config_differs(control: TaskControl, engine: TaskEngine) -> bool:
        """
        Whether ``control`` would write other configs than a self-driven ``engine``'s task file carries (R284).

        A scan or a listener runs its own work on the configs its start wrote
        (``TaskEngine._self_driven_configs``), not on any open, so a restart
        that changes a literal value (a token, a path) keeps the same engine
        key yet cannot keep the engine: the configs the control would write
        now are compared by digest with the ones it wrote
        (``TaskEngine.started_config``).

        Args:
            control: The control about to hold ``engine`` (or the spec a restart checked).
            engine: The live engine of the control's key.

        Returns:
            True when they differ, or when the control's configs cannot be
            written; False for an engine whose source does not drive itself,
            or that has written no configs yet.
        """
        # Step 1: only an engine that wrote the configs its own work runs on has any to differ from
        started = engine.started_config if engine.self_driven else None
        if started is None:
            return False

        # Step 2: the control's configs as the writer would write them
        try:
            configs = control.caller_config_by_id()
        except Exception:
            return True
        return written_config_digest(configs) != started

    async def _acquire_engine(
        self,
        key: str,
        build: Callable[[], TaskEngine],
        hold: Callable[[TaskEngine], None],
        *,
        address: str = '',
    ) -> TaskEngine:
        """
        The start gate: attach to the live engine of ``key``, or start one.

        Concurrent callers of one key serialize on the key's lock: the first
        builds and starts the engine, the rest attach to it. A finished or
        stopping engine takes no new holds. ``start_task`` (a new control) and
        ``ensure_engine`` (a dormant control's next request) both come here,
        so a restart and a fresh start of the same key are one start. A key
        whose engine a stop left running a self-driven source starts nothing
        meanwhile (``_require_not_left_running``).

        Args:
            key: The engine key.
            build: Builds the engine when none is live.
            hold: Takes the caller's hold on the engine (under the lock).
            address: The caller's address, carried by a refusal.

        Returns:
            The engine the hold is on.

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE (reason ``stopping``) from ``_require_not_left_running``.
        """
        # Step 1: one gate per key, removed when its last user leaves
        async with self._engines.start_lock(key):
            # Step 2: the live engine of the key, if any; none beside one a stop left running
            engine = self._engines.get(key)
            self._require_not_left_running(engine, address)
            if engine is not None and not engine.accepting_holds:
                engine = None

            # Step 3: hold it, building one when none is live, and none once the server is stopping
            started = engine is None
            if started and self._is_stopping():
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    'The server is stopping; send the request again once it is back',
                    address=address,
                    engineKey=key,
                )
            if started:
                engine = build()
            hold(engine)

            # Step 4: start the engine this caller built; a failed start, or
            # one cancelled part way (its run ended by the start itself),
            # leaves the pool before the next waiter looks
            if started:
                self._engines.register(key, engine)
                self._schedule_engine(engine)
                try:
                    await engine.start_task()
                except (Exception, asyncio.CancelledError):
                    self._drop_engine(engine)
                    raise
            return engine

    async def ensure_engine(
        self, control: TaskControl, *, authorize: Optional[Callable[[Any], None]] = None
    ) -> Optional[TaskEngine]:
        """
        The engine a request through ``control`` runs on, started again if dormant.

        A control entitles its caller to an engine but does not keep it
        running (plan 7.2): an engine that stopped on its inactivity timer, or
        crashed after it had confirmed running, is started again under the
        SAME key through the start gate, and the control holds the new one.
        A control a restart moved to another engine (``moved_to``) starts or
        joins the engine of ITS OWN new key and shape through the same gate,
        a ttl-0 control included: nothing else starts it. Identity,
        deployment and ttl are the control's and do not change. Concurrent
        requests (through this or any other holder of the stopped engine)
        attach to the one new engine. Startup is paid once; there is no error
        and no re-resolve, except while an engine of the key that a stop left
        running still runs a self-driven source: the gate refuses
        (``TASK_ENGINE_UNAVAILABLE``, reason ``stopping``) and the control
        stays dormant for its next request.

        An engine that is running, or that stopped for any other reason (an
        operator's stop, a terminate, a natural completion, a failure before
        it confirmed running), is returned as it is.

        A request cancelled while the engine starts (the server stopping)
        rolls back as a failed start does: the engine's start ends its run,
        the gate takes it out of the pool, and the control is left as it was.

        Args:
            control: The resolved control.
            authorize: Called with the shape of the engine a dormant control is
                about to start (the one a restart moved it to, else its stopped
                engine's), once the waits for drains and restarts are over and
                with no await before the start gate; it raises to refuse the
                start. A restart that moved the control while this waited is
                judged on the shape it moved it to.

        Returns:
            The engine to send the request to.

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE when the control was removed,
                or restarted onto another engine, while this request waited.
            EngineEnding: The run no longer waits for an engine: it was stopped, it completed, or an engine
                started for it meanwhile is ending.
        """
        # Step 1: an engine a restart moved the control off lets go once its
        # requests there have ended; anything but a dormant control is then
        # used as it is
        await self.settle_drains(control)

        # A restart still applying its spec or announcing the move goes
        # first, its announcement included: the engine it moved the control
        # to starts only once every listener heard the moved run end. A
        # control that is not waiting for an engine never waits for a
        # restart. Nothing is asked of the account here: a node's cloud
        # database is authorized per handle at its open (R7 §7.5)
        while control.dormant and control.restarting is not None:
            await control.restarting.wait()
        current = control.task
        if current is None or not control.dormant:
            return current

        # Step 1a: the pre-launch refusals again, as _build_spec's Step 6 words them, on the spec the engine is
        # about to start with. A shared engine's own start sees only its shape, so this is the check between a
        # dormant control and its new engine; the rules are read now (the engine's environment, the node
        # definitions, whether it is hosted), not when the control was first admitted. No await since the wait
        # above, so the spec checked is the one captured below. The node definitions are the ones the control
        # resolved at its start: this request resolved none
        node_store.use({**control.platform_nodes, **control.nodes})
        refusal = hosted_refusal(control.pipeline)
        if refusal:
            raise ValueError(refusal)

        # Step 2: the engine to start or join: the one a restart moved the
        # spec to, else the stopped engine's own key and shape (key, sharing,
        # threads, launch args); the identity is the control's.
        # Captured with no await since the wait above, so no restart is in
        # progress
        moved = control.moved_to
        shape = moved if moved is not None else self._shape_of(current)
        spec = control.pipeline
        # The caller's say on the engine that will actually start (a restart
        # during the waits above may have moved the control onto another);
        # the gate below refuses a pair replaced after this
        if authorize is not None:
            authorize(shape)

        # What the start gate did for this request: whether it built the
        # engine, and whether its hold is what moved the control onto it
        built = False
        took_hold = False

        # The barrier a join holds until its begin is told (``_hold``)
        joining = asyncio.Event()

        def _require_captured() -> None:
            """Refuse, under the start gate, when a restart replaced the spec or the pending shape captured above."""
            # A restart that ran while this request waited in the gate put a
            # new spec (and, for a moved control, a new pending shape) on the
            # control, perhaps under the same engine key: the captured pair
            # would build or join an engine of the new spec with the old shape
            if control.pipeline is not spec or control.moved_to is not moved:
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    f'Task "{control.id}" was restarted while its engine was being started; send the request again',
                    address=control.address,
                    engineKey=control.spec_engine_key,
                )

        def _build() -> TaskEngine:
            """Build the engine of the captured shape for the captured spec, unless a restart replaced either meanwhile."""
            nonlocal built
            # Another caller's start of a shared engine can hold the gate for long, and an earlier request of this
            # run may have started an engine since: a run that was stopped, completed, or whose engine is ending
            # gets none here. The request looks again
            if not control.dormant:
                raise EngineEnding(shape.key, control)
            # Step 1: the pair captured before the gate must still be the control's
            _require_captured()
            # Step 1a: a version deleted while this request waited in the gate starts no engine
            self.refuse_deleted(control)
            # Step 2: the engine of that shape, for this control
            built = True
            return self._new_engine(control, shape)

        def _hold(engine: TaskEngine) -> None:
            """Take the control's hold on ``engine`` under the start gate, or refuse when the control can no longer run there."""
            nonlocal took_hold
            # A control removed while this request waited (a restart's
            # barrier, the start gate) takes no hold: nothing could release it
            if self._task_control.get(control.key) is not control:
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    f'Task "{control.id}" was removed while its engine was being started again',
                    address=control.address,
                )
            # A concurrent request through this control may have moved it
            if control.task is engine and not control.moved:
                return
            # A restart while this request waited in the gate: the pair it
            # captured is not the control's any more, whatever its key
            _require_captured()
            # A restart moved the spec to another engine while this request
            # waited: the engine of the old key is not the spec's any more
            if shape.key != control.spec_engine_key:
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    f'Task "{control.id}" was restarted while its engine was being started; send the request again',
                    address=control.address,
                    engineKey=control.spec_engine_key,
                )
            # A source that drives itself runs its own work on the configs its
            # task file was written with (R284): a control restarted with
            # another configuration never joins another holder's engine of the
            # old one, which would run its work on it
            if moved is not None and self._self_driven_config_differs(control, engine):
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    f'Task "{control.id}" was restarted with another configuration, and its pipeline drives itself: '
                    'the engine of its key still runs on the configuration it started with. Send the request again '
                    'once that engine has stopped, or restart the task with its earlier configuration',
                    address=control.address,
                    engineKey=engine.engine_key,
                )
            # The hold it lets go of: a stopped engine's goes now; an engine it
            # drains keeps its hold for the requests still open there; an
            # engine it moved off and released holds nothing of it
            previous = control.task
            if not control.finishing_on(previous):
                previous.release(control.key)
            # The engine of its spec may be one it still drains (a restart
            # back onto it): that hold is the control's own again, and the
            # key its requests opened under there goes when nothing else runs on it
            rejoined = [drain for drain in control.draining if drain.engine is engine]
            control.draining = [drain for drain in control.draining if drain.engine is not engine]
            engine.acquire(control.key, control.ttl, control.ages_engine)
            control.task = engine
            control.moved_to = None
            # A drain's requests opened under the configuration the control
            # had THEN: slots built for them are this control's own under the
            # new keying, so one release covers every caller of them, and the
            # old global key is read only to notice that it changed
            if any(drain.global_key != control.global_key for drain in rejoined):
                self._release_control_globals(engine, control)
            # This request's hold is what moved the control onto the engine
            took_hold = True
            # A join (an engine another holder already runs) is told begun by
            # this request: until it has been, a restart waits
            # on the barrier, so no listener hears a later move's end
            # before this begin. Set in the step that took the hold, with no
            # await between; a restart that moved the control meanwhile was
            # refused above, so no other barrier is up
            if not built and control.restarting is None:
                control.restarting = joining

        # Step 3: through the start gate; while any request waits there the
        # control reads 'starting' (counted: no await before the try below)
        if moved is not None:
            self.debug_message(f'Task "{control.id}" request after a restart, starting or joining "{shape.key}"')
        else:
            self.debug_message(
                f'Task "{control.id}" request on a stopped engine ({current.dormant_reason}), '
                f'starting "{current.engine_key}" again'
            )
        control.engine_starting += 1
        try:
            try:
                engine = await self._acquire_engine(shape.key, _build, _hold, address=control.address)

            except (Exception, asyncio.CancelledError):
                # Step 4: a failed start leaves the control as it was, so the next
                # request tries again: dormant on its stopped engine, or still
                # moved, holding none of the engine that failed. A request
                # cancelled while the engine starts (the server stopping) rolls
                # back the same way: the start ended the engine's run and the
                # gate took it out of the pool, so the control never stays on an
                # engine that did not finish starting. Only a hold this request
                # took is rolled back: one cancelled while it waited in the gate
                # leaves the hold another request took there. A restart that
                # committed while the engine started is kept instead: its pending
                # shape stays (or, when it kept the spec on the engine that failed,
                # the next request starts that shape again), and only the hold on
                # the failed engine goes
                failed = control.task
                if took_hold and failed is not current:
                    if control.pipeline is spec:
                        control.task = current
                        control.moved_to = moved
                        if moved is None:
                            current.acquire(control.key, control.ttl, control.ages_engine)
                    elif control.moved_to is None:
                        control.moved_to = self._shape_of(failed)
                    await self.release_hold(failed, control, 'restart failed')
                raise

            finally:
                # Step 5: this request left the gate either way; another still there keeps it 'starting'
                control.engine_starting -= 1

            # Step 6: an engine this request started told the control's listeners
            # its run began; one it joined, already running for another holder,
            # told them nothing, so the request whose hold moved the control there
            # says so, once per wake
            if took_hold and not built:
                await self._announce_joined(control, engine)
            return engine

        finally:
            # Step 7: the join's begin is told, or the start ended: whatever
            # waited on its barrier goes on
            joining.set()
            if control.restarting is joining:
                control.restarting = None

    @staticmethod
    def _restarts_as_own_person(control: TaskControl, account_info: Optional[AccountInfo]) -> bool:
        """
        Whether a restart may change the pipeline of ``control``: the run has no person, or the caller is that person.

        A run's person is ``control.userId`` in ``control.orgId``: the one
        whose connection choices the run resolves on. The
        caller is that person when the request's account is that user acting
        in that org. A sys.admin or an org admin is no exception: the
        account must be the person's own. A run with no ``userId`` (an
        unattended team, org or public run) resolves on no person's layer,
        so any caller the control's permission check admitted may change it.

        Args:
            control: The control being restarted.
            account_info: The restart request's account.

        Returns:
            True when the restart may carry a changed pipeline and its own
            threads, arguments, trace level and ttl.
        """
        if not control.userId:
            return True
        if account_info is None:
            return False
        organization = getattr(account_info, 'organization', None) or {}
        return (
            str(getattr(account_info, 'userId', '') or '') == control.userId
            and str(organization.get('id') or '') == control.orgId
        )

    def _spec_launch_args(self, control: TaskControl) -> Dict[str, Any]:
        """
        The launch arguments ``control``'s spec runs on now: its engine's thread count and arguments.

        What a restart by another person builds the spec with instead of the
        request's: the engine the control moved to when a restart moved it
        and no request has started it yet, else the engine it runs on. A
        control with neither takes the policy's (no arguments).

        Args:
            control: The registered control.

        Returns:
            ``{threads, args}``, or ``{}`` when the control has no engine.
        """
        if control.moved_to is not None:
            shape = control.moved_to
        elif control.task is not None:
            shape = self._shape_of(control.task)
        else:
            return {}
        return {'threads': shape.threads, 'args': list((shape.launch_args or {}).get('args') or [])}

    async def restart_task(self, request: Dict[str, Any], conn: TaskConn = None) -> Dict[str, Any]:
        """
        Restart a control on a new pipeline IN PLACE: the control, its id and its registry entry stay.

        There is ONE restart path, the IDE's Restart on an existing run.
        Everything a start checks is checked first on a copy of the
        control's identity (``identity_copy``): the format marker, the address
        grammar, the parameters map, the source defaults,
        the unchanged ``project_id`` and source, the engine shape, the stored
        config and its identity, the global key, the hosted policy and a dev
        run's start credit. A failure raises and leaves the control exactly
        as it was. No restart applies the request's ``env``: the server
        fills no ``${...}`` text.
        A run that belongs to a person is restarted with a changed pipeline
        by that person only: anyone else restarts it with the pipeline it
        runs (``_canonical_pipeline`` equal), checked before anything is
        resolved for the spec, and the restart reruns the run as it was: its
        own threads, arguments, trace level, ttl and declared roots, the
        request's ``env``, ``threads``, ``args``, ``pipelineTraceLevel`` and
        ``ttl`` ignored.
        Then the new spec goes on the control by ``_apply_spec``: by its two
        keys, nothing restarts, the same engine runs the new global key, or
        the next request starts or joins the engine of the new key. Nothing
        is started here, nothing is waited for but the control's barrier
        (``TaskControl.restarting``: an earlier restart still being applied
        or its move told, or a request still telling the run began on an
        engine it joined), and open requests finish on
        what they opened on. The ttl and the trace level (each kept when
        omitted) follow the request; no connection owns the control, so the
        requesting one is not taken.

        Args:
            request: DAP request (``token`` = the control id, ``pipeline``,
                optional ``env``, ``ttl``, ``pipelineTraceLevel``, ``threads``,
                ``args``).
            conn: The requesting connection (its account resolves the control).

        Returns:
            ``{id, token (the SAME control id), address, projectId, source,
            provider, reused, engineKey, converged}``: ``engineKey`` is the
            engine the spec runs on (for a control moved to another engine,
            the one its next request starts or joins); ``converged`` is
            ``'none'``: a restart starts no engine. A restart by another
            person adds ``ignored``: the names of the request fields the run
            kept its own of (``CONST_RESTART_KEPT_FIELDS``).

        Raises:
            ValueError: A missing control id or pipeline, or a source or
                project_id change.
            PermissionError: The control is not the caller's, it was
                removed while the checks ran, a scoped key restarts a
                control of a publication that is not free, or a caller other
                than the run's person sends a changed pipeline. All but the
                scoped key's refusal carry ``TASK_PERMISSION_DENIED``
                (``TaskPermissionDenied``).
            SubscriptionRequiredError: The control serves a paid publication
                the caller's org holds no subscription to.
            TaskError: The spec cannot be keyed (engine_start_failed), breaks
                a door check (invalid_argument), the control runs an app's
                own pipe by reference (invalid_argument, ``field='token'``:
                its body is the app's version's, R252), or the deployment the control
                resolved through was revoked (engine_unavailable,
                ``reason='unpublished'``) or a team or org of its run was
                deleted (``reason='deleted'``), or a stop is ending the control
                (TASK_STOPPED), or the run's engine, which a stop left running,
                still runs a self-driven source (engine_unavailable,
                ``reason='stopping'``); the run stays as it was.
        """
        try:
            args = request.get('arguments', {})

            control_id = args.get('token', None)
            if not control_id:
                raise ValueError('The control id is required for restart')

            pipeline = args.get('pipeline', None)
            if not pipeline:
                raise ValueError('Missing pipeline configuration in restart request')

            # Step 1: the control by its id, re-checked against the caller with
            # task.control (run-scoped: a user-owned run restarts only for its owner)
            account_info = getattr(conn, '_account_info', None) if conn else None
            control = self.control_by_id(control_id, account_info, 'task.control')
            self.debug_message(f'Restart requested for task "{control.id}"')

            # A run of an app's own pipe (R252) runs the bytes the server
            # loaded from the app's version, and its connection choices are
            # the app's: a restart would put the caller's body on it, so it
            # is refused. A new use() of the app's pipe starts it again
            if control.by_reference is not None:
                raise TaskError(
                    TaskError.INVALID_ARGUMENT,
                    f'Task "{control.id}" runs the app\'s own pipe as its version shipped it and cannot be '
                    "restarted with another pipeline: terminate it and run the app's pipe again",
                    field='token',
                )

            # The store gate (plan 0 S9/S10, 8.4): a restart is a use of the
            # publication the control serves through, so it stands here as it
            # does on every start and every binding. A caller whose
            # subscription lapsed changes nothing on a paid control
            await store_gate.require_access(control, account_info)

            # The source is part of the task's identity: checked on the REQUEST,
            # before normalisation stamps the control's source onto it
            requested_source = pipeline.get('source')
            if requested_source and requested_source != control.source:
                raise ValueError(
                    f"The source is part of the task's identity and cannot change on a restart "
                    f'({control.source!r} -> {requested_source!r})'
                )

            # Step 2: the new spec, checked by the start's own checks on a copy
            # of the control's identity: nothing of the control is touched
            candidate = control.identity_copy()
            candidate.pipeline = pipeline
            self._admit_spec(candidate)
            # A deployed version holds 1.0 as 1 (``_deploy_add_pipe``), and the
            # file it came from still says 1.0, so what is sent to its run is
            # given the numbers a deploy would store. A run of a file, or of a
            # version stored before that rule with a 1.0, is compared as written
            if _runs_a_version(control) and _canonical_pipeline(
                _canonical_json(control.pipeline)
            ) == _canonical_pipeline(control.pipeline):
                candidate.pipeline = _canonical_json(candidate.pipeline)
            if candidate.project_id != control.project_id:
                raise ValueError(
                    f"The project_id is part of the task's identity and cannot change on a restart "
                    f'({control.project_id!r} -> {candidate.project_id!r})'
                )

            # Step 2a: a run that belongs to a person runs on that person's
            # connection choices, whoever restarts it, so only that person
            # restarts it with a changed pipeline. Anyone else (a teammate,
            # an org admin, sys.admin) restarts it with the pipeline it runs:
            # the restart's body, normalised above as the control's own was
            # at its start, must equal the control's stored pipeline in its
            # canonical text (``_canonical_pipeline``: every field, keys and
            # the component list in a fixed order, the source component's
            # provider included), or nothing is resolved for it. Such a
            # restart reruns the run as it was: its engine's threads and
            # arguments, its trace level and its ttl are kept, and its
            # declared roots stay as its person resolved them. No connection
            # owns a control, so the restarter becomes no owner. The
            # request's ``env``, ``threads``, ``args``, ``pipelineTraceLevel``
            # and ``ttl`` are ignored, and the reply names them (``ignored``).
            # A run with no person (an unattended team, org or public run)
            # has no personal layer to keep
            launch_args = args
            kept_roots = None
            kept_nodes = None
            compared: Optional[str] = None
            ignored: Optional[List[str]] = None
            if not self._restarts_as_own_person(control, account_info):
                compared = _canonical_pipeline(control.pipeline)
                if _canonical_pipeline(candidate.pipeline) != compared:
                    raise TaskPermissionDenied(CONST_RESTART_OTHERS_CHANGED)
                launch_args = self._spec_launch_args(control)
                kept_roots = control.roots
                # The nodes too stay as the run's person was served them: resolved through the restarter's
                # rungs, the run could be handed another version (the restarter's own @me one) of a node
                # that runs on the person's connections
                kept_nodes = (control.nodes, control.platform_nodes)
                ignored = [name for name in CONST_RESTART_KEPT_FIELDS if name in args]

            # Step 3: everything a start resolves for it, the new engine key
            # and global key included. The declared roots resolve through the
            # owner's session, as at the control's start: the restarting one
            # (verified above) for a run with a caller, none for an unattended
            # run; another person's restart keeps them as the person resolved
            # them, and records no requirements of the run's. A ttl sent is
            # checked now; what is omitted (or ignored, on another person's
            # restart) is read at step 6
            takes_ttl = 'ttl' in args and ignored is None
            if takes_ttl:
                candidate.ttl = CONST_DEFAULT_TTL if args['ttl'] is None else parse_ttl(args['ttl'])
            shape = await self._build_spec(
                candidate,
                launch_args,
                owner_account=account_info if (control.caller_id or control.owner_kind == 'user') else None,
                # The restarting person, another person included: the refusal goes to them
                told=account_info,
                roots=kept_roots,
                nodes=kept_nodes,
                record=compared is None,
            )

            # Step 4: whatever holds the control's barrier finishes first: an
            # earlier restart still applying its spec or announcing its move,
            # or a request still telling the run began on an engine it joined,
            # so this restart's end is never heard before that begin. A
            # barrier is its setter's until it lifts it: this restart never
            # replaces or clears it, and no await separates the wait from this
            # restart installing its own (step 5), so the restarts of one
            # control run their steps 5 to 7 one at a time
            while control.restarting is not None:
                await control.restarting.wait()

            # Then the control as it is after the checks: one terminated
            # meanwhile has nothing left to restart, and one whose deployment
            # was revoked meanwhile goes the way the kill switch takes every
            # hold. A control gone is refused as control_by_id refuses one, message and code
            if self._task_control.get(control.key) is not control:
                raise TaskPermissionDenied('Access denied: not your control, or it no longer exists')
            # One a stop is ending (a terminate, an idle expiry) is refused: the
            # restart would move it onto an engine that stop never stops
            self._refuse_stopping(control)
            revoked = self._revoked_after(control, control.registered_at)
            if revoked is not None:
                self._unregister_control(control, keep_hold=True)
                await self.release_holds(control, revoked)
                raise TaskError(
                    TaskError.ENGINE_UNAVAILABLE,
                    f'{_revoked_cause(revoked, control.address)} while it restarted',
                    address=control.address,
                    engineKey='',
                    reason=revoked,
                )

            # An operator who stopped the control's engine while the checks ran
            # marked it: the restart is refused as the control's next lookup
            # would refuse it (the control goes, the call after re-resolves),
            # never applied to a control that lookup is about to drop
            if control.key in self._engine_unavailable:
                self._check_engine_available(control)

            # Another person's restart was compared with the run as it stood before the awaits
            # above: the run's person may have restarted it meanwhile. Checked again here, with no
            # await before the barrier goes up, so what this restart installs is still the run as
            # its person last left it (its pipeline, roots and engine arguments)
            if compared is not None and (
                _canonical_pipeline(control.pipeline) != compared
                or control.roots != kept_roots
                or (control.nodes, control.platform_nodes) != kept_nodes
                or self._spec_launch_args(control) != launch_args
            ):
                raise TaskPermissionDenied(CONST_RESTART_OTHERS_MOVED)

            # A Play over a listener its stop left running moves nothing off it, whatever the new shape
            self._require_not_left_running(control.task, control.address)

            # Step 5: the spec goes on the control in place, by its two keys,
            # and the listeners hear of a move before the engine it moved to
            # can start: a request that would start it waits for this
            restarting = asyncio.Event()
            control.restarting = restarting
            try:
                moved = await self._apply_spec(control, candidate, shape)

                # Step 6: what belongs to the control and to neither key, refused as above when a terminate landed
                # while the apply settled its drains (or is still ending the control); an omitted setting keeps the
                # control's value as it is now
                if self._task_control.get(control.key) is not control:
                    raise TaskPermissionDenied('Access denied: not your control, or it no longer exists')
                self._refuse_stopping(control)
                ttl = candidate.ttl if takes_ttl else control.ttl
                trace_level = (
                    control.trace_level if ignored is not None else args.get('pipelineTraceLevel', control.trace_level)
                )
                self._set_caller_settings(control, ttl=ttl, trace_level=trace_level, conn=conn)

                # Step 7: a control moved off its engine reads stopped until its
                # next request: its monitors and the task-channel listeners are
                # told, as the engine it left sends it nothing more of its own.
                # One the restart kept on a running engine runs on: its
                # listeners hear it restarted there (R66). One whose run had
                # already ended (dormant, or its engine stopped) is told
                # nothing: a listener reads a restart as a run that is running
                if moved == 'engine':
                    await self._announce_moved(control)
                elif not control.moved and control.task is not None and control.task.is_live:
                    await self._announce_restarted(control)
            finally:
                # The requests waiting on the move go on, whatever happened above
                restarting.set()
                if control.restarting is restarting:
                    control.restarting = None

            # Step 8: the same control answers; a restart starts no engine
            self.debug_message(f'Task "{control.id}" restarted in place ({moved})')
            result = self._identity_stamps(control, reused=True)
            result['converged'] = 'none'

            # Another person's restart: the request fields the run kept its
            # own of, by name only (no value of the run's is quoted)
            if ignored is not None:
                result['ignored'] = list(ignored)
                if ignored:
                    self.debug_message(
                        f'Task "{control.id}" restarted by another person; the run kept its own {", ".join(ignored)}'
                    )
            return result

        except Exception as e:
            self.debug_message(f'Failed to restart task: {str(e)}')
            raise

    @staticmethod
    def _refuse_stopping(control: TaskControl) -> None:
        """
        Refuse a restart on a control a stop is ending.

        It could move the control onto a new engine (the next request
        starts it), which the stop, holding the engine it captured, never
        stops: the stop would report the task ended while it runs on.

        Raises:
            TaskError: TASK_STOPPED while ``control.stopping`` is set.
        """
        if control.stopping:
            raise TaskError(
                TaskError.STOPPED,
                f'Task "{control.id}" is stopping and cannot be restarted or given other values; '
                'start it again once it has stopped',
                address=control.address,
            )

    async def stop_task(self, key: str, reason: str = 'user') -> bool:
        """
        Terminate a control: release its hold, stopping the engine if it was the last.

        ``terminate`` is a release (plan 7.2): an engine other controls hold
        keeps serving them and only this control goes. When this was the last
        hold the engine stops at once: there is no linger. A dormant control
        (its engine already stopped on its inactivity timer) just goes. The
        idle expiry (reason ``'ttl'``) comes through here too.

        The control is marked stopping (``TaskControl.stopping``) before the
        first await, so a restart arriving while the stop
        runs is refused and cannot move the control onto a new engine. The
        stop waits on the engine it captured and stopped, never on whatever
        the control holds afterwards.

        Args:
            key (str): The control's registry key (resolved by the caller
                under the request's account)
            reason (str): Why the task stops ('user', 'ttl', ...)

        Returns:
            False when a @spec run's engine did not finish its teardown within
            ``CONST_TEARDOWN_WAIT_TIMEOUT``: it was told to stop, and the
            control is left, still marked stopping, to the cleanup pass. True
            otherwise: the stop finished, or there was nothing to stop.

        Error Handling:
        - Only EXECUTE type tasks are terminated (every start is)
        - Missing tasks are handled gracefully (may have been auto-cleaned up)
        - Other termination errors are logged and not propagated
        """
        try:
            # Locate the task by its key (ownership was validated by the caller)
            control = self.control_by_key(key)
        except Exception as e:
            # Gone already (removed, or cleaned up): nothing is left to stop
            self.debug_message(f'Task stop request handled (may have been already stopped): {e}')
            return True

        # Only terminate tasks started by execute (every start is)
        if control.launch_type != LAUNCH_TYPE.EXECUTE:
            return True

        # Marked before the first await: a restart landing while this stop runs
        # is refused (_refuse_stopping), and no request starts its engine again
        asleep = control.dormant or control.engine_starting
        control.stopping += 1
        left_to_cleanup = False
        try:
            # The engine this stop ends, captured once: everything below acts on it
            engine = control.task

            # Other controls hold the engine (it keeps serving them), or
            # the engine already stopped, or is being started again (that start
            # ends with its last hold): the control goes, that is all
            if self._shares_engine(control) or asleep:
                await self.remove_task(control.key, reason=reason)
                self.debug_message(f'Task "{control.id}" released its engine (reason: {reason})')
                return True

            # The last hold: the engine stops with it, at once. Nobody is left
            # to keep dormant, also when an inactivity stop gave up before it
            engine.dormant_reason = None
            await self._stop_engine_now(engine, reason)
            self.debug_message(f'Task "{control.id}" stopped on request (reason: {reason})')

            # A @spec control ends with its run: no grace window and no
            # reaper (plan 7.1). Wait for the teardown of the engine stopped
            # above, never one read off the control again, because the
            # final status, the terminal events and the run-log close are
            # delivered through the registered control. A new run started
            # under the same key meanwhile is not this control's to remove.
            # The wait is bounded: a stalled terminal-event forward must not
            # hold this caller; on a timeout the control is left to the
            # cleanup pass instead, and the stop says it did not finish.
            # A run whose engine was ending by itself as it was stopped goes the
            # same way when that end left it dormant: its next request would
            # start it again.
            if control.run_kind == 'dev' or engine.ends_unasked:
                try:
                    await asyncio.wait_for(engine.wait_terminated(), timeout=CONST_TEARDOWN_WAIT_TIMEOUT)
                except asyncio.TimeoutError:
                    self.debug_message(
                        f'Task "{control.id}" teardown exceeded {CONST_TEARDOWN_WAIT_TIMEOUT}s; left to cleanup'
                    )
                    left_to_cleanup = True
                    return False
                # The engine stopped above: the removal only drops the control
                if self._task_control.get(control.key) is control and (
                    control.run_kind == 'dev' or engine.dormant_reason
                ):
                    await self.remove_task(control.key)
            return True

        except Exception as e:
            # Log but ignore errors - task may already be stopped or removed
            self.debug_message(f'Task stop request handled (may have been already stopped): {e}')
            return True

        finally:
            # A control left to the cleanup pass stays marked: it is still ending
            if not left_to_cleanup:
                control.stopping -= 1

    def get_connection_count(self) -> int:
        """
        Get the current number of active WebSocket connections.

        This method provides real-time connection count information for
        monitoring, load balancing, and capacity management decisions.

        Returns:
            int: Number of currently active DAP connections

        Usage:
        Used for server health monitoring, connection limit enforcement,
        and administrative dashboards showing current server load.
        """
        return len(self._connections)

    async def listen(self, websocket: WebSocket) -> None:
        """
        Accept and manage a new WebSocket connection for the connection's lifetime.

        This method handles the complete lifecycle of a WebSocket connection from
        establishment through disconnection. It creates the necessary connection
        objects, manages the DAP transport layer, and ensures proper cleanup.

        Args:
            websocket (WebSocket): FastAPI WebSocket object for the new connection

        Connection Lifecycle:
        1. Generate unique connection identifier
        2. Create DAP transport layer for WebSocket communication
        3. Instantiate TaskConn with unified command handling capabilities
        4. Register connection and update statistics
        5. Accept WebSocket connection and start message processing
        6. Handle connection lifetime (blocks until disconnection)
        7. Perform cleanup and update statistics on disconnection

        Note:
        This method blocks until the WebSocket connection is closed by the client
        or due to network issues. The actual message processing is handled by
        the transport layer and TaskConn command handlers. Authentication is
        performed by TaskConn on the first DAP message (auth command), not on
        the WebSocket upgrade.
        """
        # Accept WebSocket without auth on upgrade; first DAP message must be auth (handled in TaskConn)
        connection_id = self._next_connection_id()

        # Per-IP unauthenticated connection limit — reject if the client already
        # has too many open unauthenticated connections.
        client_ip = websocket.client.host if websocket.client else ''
        current_unauthed = self._unauthed_by_ip.get(client_ip, 0)
        if client_ip and current_unauthed >= CONST_MAX_UNAUTHED_CONNS_PER_IP:
            await websocket.close(code=1008)  # 1008 = Policy Violation
            return
        # Global cap on number of distinct IPs holding slots: per-IP decrement
        # prunes entries as they drop to zero, and the cap bounds
        # _unauthed_by_ip however many IPs hold one slot each.
        # Reject new IPs once the table is full; existing IPs keep working.
        if client_ip and client_ip not in self._unauthed_by_ip and len(self._unauthed_by_ip) >= CONST_MAX_UNAUTHED_IPS:
            await websocket.close(code=1008)  # 1008 = Policy Violation
            return
        if client_ip:
            self._unauthed_by_ip[client_ip] = current_unauthed + 1

        # Create DAP transport layer for WebSocket communication
        transport = TransportWebSocket()

        # Create unified DAP connection handler; account_info set when client sends auth as first message
        conn = TaskConn(
            connection_id=connection_id,
            server=self,
            transport=transport,
        )
        conn._client_ip = client_ip

        # Register new connection and update server statistics
        await self._dapbase_on_connected(conn)

        try:
            # Accept WebSocket connection and start message processing
            # This call blocks until the connection is terminated
            await transport.accept(websocket=websocket)

        finally:
            # Ensure cleanup occurs regardless of how connection ends
            await self._dapbase_on_disconnected(conn)

    @staticmethod
    def _probe_port(port: int) -> Optional[int]:
        """
        Test whether a TCP port can be bound right now.

        IPv4 loopback is what both consumers bind: the data WebServer on
        '127.0.0.1', and pydevd's AF_INET listener on the given '--debug_host'.

        No socket options, deliberately: on Windows SO_REUSEADDR turns a busy
        port's EADDRINUSE into EACCES, which assign_port caches for the life of
        the process — the allocator would blacklist ports that are merely busy.
        Adding options here means revisiting that cache.

        Args:
            port (int): TCP port number to test.

        Returns:
            Optional[int]: None when the port binds, otherwise the failure's
                errno — EACCES when the OS forbids the port, EADDRINUSE when
                another socket holds it. Never None for a failure.
        """
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(('127.0.0.1', port))
        except OSError as e:
            # None is the success sentinel and an OSError may carry no errno,
            # so fail closed.
            return e.errno or errno.EADDRINUSE

        return None

    @staticmethod
    def _no_ports_message(
        base_port: int,
        window: int,
        first_port: int,
        last_port: int,
        tallies: Dict[str, int],
        unexpected_errno: Optional[int],
    ) -> str:
        """
        Build the error message for an exhausted port window.

        Names whichever cause accounts for most of the window, so nobody hunts
        a foreign process for ports this server holds. Only the two outward
        causes carry a platform command.

        Args:
            base_port (int): The configured base port, before clamping.
            window (int): The configured window size, before clamping.
            first_port (int): First port the scan considered.
            last_port (int): Last port the scan considered.
            tallies (Dict[str, int]): Counts keyed 'allocated', 'occupied',
                'reserved' and 'unexpected'.
            unexpected_errno (Optional[int]): Last errno that was neither
                EACCES nor EADDRINUSE, if one occurred.

        Returns:
            str: A message beginning 'No available ports'.
        """
        if first_port > last_port:
            return f'No available ports: configured base_port {base_port} leaves no ports at or below 65535.'

        # On a tie, dict order would silently always pick the same cause.
        highest = max(tallies.values())
        leaders = [name for name, count in tallies.items() if count == highest]
        kind = leaders[0]

        if kind == 'allocated':
            cause = 'most of the range is already allocated by this server'
            hint = (
                'This server holds that many task ports; look for tasks that never released one, or widen its window.'
            )
        elif kind == 'unexpected':
            name = errno.errorcode.get(unexpected_errno, str(unexpected_errno))
            cause = f'most probes failed unexpectedly, last with errno {unexpected_errno} ({name})'
            hint = (
                'That is this process running out of resources rather than a port conflict; check its open descriptors.'
            )
        elif kind == 'reserved':
            cause = 'most of the range is reserved by the operating system'
            if sys.platform == 'win32':
                hint = (
                    'List the exclusions with `netsh int ipv4 show excludedportrange protocol=tcp` '
                    '(and the ipv6 equivalent) and move base_port outside them.'
                )
            else:
                hint = 'Ports below 1024 need elevated privileges; move base_port higher.'
        else:
            cause = 'most of the range is in use by other processes'
            if sys.platform == 'win32':
                hint = 'List current listeners with `netstat -ano`.'
            elif sys.platform == 'darwin':
                hint = 'List current listeners with `lsof -nP -iTCP -sTCP:LISTEN`.'
            else:
                hint = 'List current listeners with `ss -ltn`.'

        # The hint can only speak for one cause, so name the other.
        if len(leaders) > 1:
            labels = {
                'allocated': 'ports this server holds',
                'occupied': 'ports other processes hold',
                'reserved': 'ports the operating system reserves',
                'unexpected': 'probes that failed unexpectedly',
            }
            also = ', '.join(labels[name] for name in leaders[1:])
            cause += f' — tied with {also}, so this hint covers only one of them'

        # Otherwise "widen its window" is advice that cannot be followed upward.
        clamped = ''
        if last_port < base_port + window - 1:
            clamped = (
                f' The window is {last_port - first_port + 1} ports, not {window}: base_port {base_port} '
                f'would run past 65535, so it was clamped.'
            )

        return (
            f'No available ports in the range {first_port}-{last_port}: {cause} '
            f'({tallies["allocated"]} allocated by this server, {tallies["occupied"]} in use by other processes, '
            f'{tallies["reserved"]} reserved by the operating system, '
            f'{tallies["unexpected"]} unexpected probe failures). {hint}{clamped}'
        )

    def _debug_task_started(self, control: TaskControl, trigger: str, ttl: int) -> None:
        """Log a started task with its launch type, run classification and run window."""
        run = control.run_kind if control.run_kind == 'dev' or not trigger else f'{control.run_kind}/{trigger}'
        window = f'{ttl}s' if ttl else 'none'
        self.debug_message(
            f'Task "{control.id}" started... (type: {control.launch_type.value}, run: {run}, ttl: {window})'
        )

    def _debug_task_census(self) -> None:
        """
        Log a one-line summary of live tasks.

        Counts running tasks by run kind and how many are unbounded (ttl 0,
        never stopped by the TTL monitor), naming the oldest unbounded one.
        Silent when no task is running.
        """
        live = [c for c in list(self._task_control.values()) if c and c.task and not c.task.is_task_complete()]
        if not live:
            return

        by_kind: Dict[str, int] = {}
        for control in live:
            by_kind[control.run_kind] = by_kind.get(control.run_kind, 0) + 1
        kinds = ', '.join(f'{kind}: {count}' for kind, count in sorted(by_kind.items()))

        now = time.time()
        unbounded = [
            (c, int(now - c.task.get_status().startTime) if c.task.get_status().startTime else 0)
            for c in live
            if c.ttl == 0
        ]
        message = f'Tasks running: {len(live)} ({kinds}), unbounded: {len(unbounded)}'
        if unbounded:
            oldest, lifetime = max(unbounded, key=lambda item: item[1])
            message += f', oldest unbounded: "{oldest.id}" {lifetime}s'
        self.debug_message(message)
