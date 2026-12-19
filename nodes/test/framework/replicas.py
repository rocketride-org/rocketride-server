# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
The two-replica harness (plan 4.3): one node, two replicas, one shared state and file backend.

The balancer sends one control's calls to different replicas and the idle
sweep forgets a control's globals, so a node is correct only when any replica
gives the answer the first would have given: whatever must survive a call
lives behind ``self.state`` / ``self.files``, never on the IGlobal or at module
scope (plan 4.1 rules 1 and 3). Two real engine processes would also need a
shared state backend, and the OSS server keeps its state in-process, so the
harness builds the closest thing in one process:

- each ``Replica`` imports the node package afresh under its own module name
  (its own module state, as a second process would have), builds its own
  IGlobal per control, and constructs a fresh IInstance per call with the
  caller bound once, as the engine does;
- both replicas reach ONE ``ReplicaServer``: the real server-side handlers of
  the node doors (``ai.doors.channel``) over one ``StateStore`` and
  one file store of its own (a fresh root per server), dispatched through the
  real channel handler. A request carries only its binding's
  ``correlationId``; the server names the owning control AND the binding's
  caller from the bindings it admitted, exactly as EaaS records them before
  it forwards a binding's first frame (``TaskEngine.admit_binding``).

Whose data a door reaches is the server's own resolver
(``door_scope.resolve_door_scope``), so the harness resolves exactly as the
server does: a call with a caller (the default: the control's own user, or a
``Caller`` the call names) reaches that caller's scopes, and a callerless call
(a listener or a scan) the rung its control was started from.

``run`` plays a list of ``Call``s on the given replicas in turn; a test plays
the same list alternately on two replicas and on one reference replica of a
fresh server, and asserts the answers are identical (the balancer test) and
that no caller's answers move when another caller's calls are interleaved
(the leak test).
"""

from __future__ import annotations

import asyncio
import contextvars
import importlib.util
import itertools
import shutil
import sys
import tempfile
import threading
import types
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import rocketlib
from rocketlib import APERR, Ec, IGlobalBase

from ai.account.models import AccountInfo, home_team
from ai.account.state_store import MemoryStateStore, install_state_store
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.constants import CONST_CHANNEL_CHUNK
from ai.doors import channel as node_doors  # noqa: F401  (registers the state.* and fs_* channel commands)
from ai.modules.task.task_channel import CONST_CHANNEL_READ, ChannelStreams, handle

# ==== Constants ==================================================================

#: The catalog's node packages.
NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'

# ==== Who calls ==================================================================


@dataclass(frozen=True)
class Caller:
    """
    The account of a request's caller, as the server records it with the binding (``TaskEngine.binding_caller``).

    Attributes:
        userId: The caller.
        orgId: The caller's organization: every scope of the caller is in it.
        teams: The caller's teams as ``(id, name)``, the default (home) team
            first; empty for a caller with no team.
        devTeam: The caller's development team (``AccountInfo.devTeam``),
            '' for none: the team a run's environment falls back to when the
            caller has no home team.
    """

    userId: str
    orgId: str
    teams: Tuple[Tuple[str, str], ...] = (('team-1', 'team-1'),)
    devTeam: str = ''

    def account(self) -> AccountInfo:
        """
        The account the server resolves the caller's scopes from.

        Returns:
            An ``AccountInfo`` naming the user, the org and its team
            membership, the team order putting the first team first (so it is
            the caller's default team, ``models.home_team``), and the
            development team.
        """
        # Step 1: the membership a named team resolves inside, by the session's own shape
        teams = [{'id': ident, 'name': name, 'permissions': []} for ident, name in self.teams]

        # Step 2: the account; the stored team order makes the first team the default
        return AccountInfo(
            userId=self.userId,
            organization={'id': self.orgId, 'name': self.orgId, 'permissions': [], 'teams': teams},
            teamOrder=[ident for ident, _ in self.teams],
            devTeam=self.devTeam,
        )


@dataclass(frozen=True)
class Owner:
    """
    A control as the server's record carries it: everything the node doors read of it.

    Attributes:
        orgId: The control's organization.
        userId: The control's user (and, by default, the caller of its calls).
        teamId: The control's team (and, by default, its caller's default team).
        address: The pipe address (``developerId.pipelineId.source``).
        rung: The rung that answered.
        owner_kind: ``'user'`` (a person's run), ``'team'`` (a team
            deployment) or ``'org'`` (an org deployment).
        env_team: The run's team layer (the server's TaskControl.env_team):
            what ``@team`` reaches in a callerless run of a person's control;
            the control's team when left empty.
        ttl: The control's idle ttl (0 = no idle limit; its state values then live the longest ttl).
        config: The node's stored config for this control.
        control_id: The control's transient id.
        source_kind: The declared ``sourceKind`` of the control's entry source
            (``interfaces.source_kind``): ``'request'`` (a webhook, a chat:
            its callers send its work), ``'listener'`` or ``'scan'`` (it
            drives itself, with no caller). A request source's binding with no
            caller is refused on the database doors.
    """

    orgId: str
    userId: str
    teamId: str = 'team-1'
    address: str = 'acme.monitor.webhook'
    rung: str = 'spec'
    owner_kind: str = 'user'
    env_team: str = ''
    ttl: int = 0
    config: Tuple[Tuple[str, Any], ...] = ()
    control_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    source_kind: str = 'request'

    def __post_init__(self) -> None:
        """A control with no team layer named takes its own team as its layer, as a person's Play does."""
        # Frozen: the default is set through object.__setattr__, once, at construction
        if not self.env_team:
            object.__setattr__(self, 'env_team', self.teamId)

    @property
    def owner_type(self) -> str:
        """``'user'``, ``'team'`` or ``'org'`` (the server's TaskControl.owner_type)."""
        return self.owner_kind

    @property
    def owner_id(self) -> str:
        """The owning user, team or org (the server's TaskControl.owner_id)."""
        return {'team': self.teamId, 'org': self.orgId}.get(self.owner_kind, self.userId)

    @property
    def key(self) -> str:
        """The control's registry key, its control id (the server's TaskControl.key): file handles are owned by it."""
        return self.control_id

    @property
    def self_driven(self) -> bool:
        """Whether the entry source drives itself, a listener or a scan (the server's ``EngineContent.self_driven``)."""
        return self.source_kind != 'request'

    def caller(self) -> Caller:
        """The caller of this control's calls when a call names none: its own user, in its org, of its team."""
        return Caller(userId=self.userId, orgId=self.orgId, teams=((self.teamId, self.teamId),))


@dataclass
class Call:
    """
    One request: which control serves it, who calls, with which per-call params, and what reaches the node.

    Attributes:
        owner: The control that serves the call.
        invoke: ``(instance) -> None``: drives the node (``writeText``, ...).
        params: The admitted params of the node, by leaf path.
        caller: The request's caller; None for the control's own user (``Owner.caller``).
        callerless: True for a run with no caller (a listener or a scan): the
            binding is admitted with no caller, so its doors resolve through
            the control's rung.
    """

    owner: Owner
    invoke: Callable[[Any], None]
    params: Dict[str, Any] = field(default_factory=dict)
    caller: Optional[Caller] = None
    callerless: bool = False

    def account(self) -> Optional[AccountInfo]:
        """The account the server records as the binding's caller: None for a callerless run."""
        return _account(self.owner, self.caller, self.callerless)


def _account(owner: Owner, caller: Optional[Caller], callerless: bool) -> Optional[AccountInfo]:
    """
    The caller account a binding is admitted with.

    Args:
        owner: The control serving the binding.
        caller: The caller the binding names; None for the control's own user.
        callerless: True for a run with no caller.

    Returns:
        None for a callerless run, else the caller's account.
    """
    # A callerless run has no account; a request's is the one it names, else the control's own user
    if callerless:
        return None
    return (caller or owner.caller()).account()


# ==== The server both replicas reach =============================================


class _Client:
    """The response envelope the channel handler builds answers with."""

    @staticmethod
    def build_response(message: Dict[str, Any], body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """A success response."""
        return {'success': True, 'command': message.get('command'), 'body': body or {}}

    @staticmethod
    def build_error(message: Dict[str, Any], text: str) -> Dict[str, Any]:
        """A refusal."""
        return {'success': False, 'command': message.get('command'), 'message': text}


class ReplicaEngine:
    """The server's record of one replica's engine: its id, its streams, its admitted bindings."""

    def __init__(self, server: 'ReplicaServer', engine_id: int):
        """
        Record an engine.

        Args:
            server: The server the replica reaches.
            engine_id: This launch's id.
        """
        self.engine_id = engine_id
        # The engine's display id (the server's TaskEngine.id): the channel names it when a command fails
        self.id = f'replica-{engine_id}'
        self.streams = ChannelStreams()
        self._server = server
        # Shared by default, as an engine of a published rung is; a private engine's holding
        # controls (the server's TaskEngine._holds) are what engine-level work is served as
        self.shared = True
        self.holds: List[Owner] = []

    def hold(self, owner: Owner) -> 'ReplicaEngine':
        """
        Make this a private engine that ``owner``'s control holds (the server's ``TaskEngine.hold``).

        Args:
            owner: The holding control.

        Returns:
            The engine, for chaining.
        """
        self.shared = False
        self.holds.append(owner)
        return self

    @property
    def self_driven(self) -> bool:
        """
        Whether its pipe's entry source drives itself (the server's ``TaskEngine.self_driven``).

        A self-driven pipe takes an engine of its own, so an engine held by,
        or serving a binding of, a self-driven control is a self-driven
        engine. One replica's engine serves the harness's calls in turn, each
        binding ended after its call, so this reads the controls on it now.
        """
        return any(owner.self_driven for owner in self.holds) or self._server.serves_self_driven(self.engine_id)

    def binding_control(self, correlation_id: Any) -> Optional[Owner]:
        """
        The control a binding of this engine works for (the server's ``TaskEngine.binding_control``).

        A binding the harness admitted is its control's. Engine-level work (no
        ``correlationId``) is the holder's only where one control holds a
        private engine; with several, or on a shared engine, nobody's.
        """
        # Step 1: an admitted binding is its control's
        if correlation_id:
            return self._server.owner_of(self.engine_id, correlation_id)

        # Step 2: engine-level work, as the server serves it
        if self.shared or len(self.holds) != 1:
            return None
        return self.holds[0]

    def binding_caller(self, correlation_id: Any) -> Optional[AccountInfo]:
        """The caller recorded with a binding of this engine; None for one admitted with no caller, or unknown."""
        return self._server.caller_of(self.engine_id, correlation_id)

    def binding_is_dispatch(self, correlation_id: Any) -> bool:
        """Whether a binding is the trusted in-process deploy dispatch: never, for a harness call."""
        return False


class ReplicaServer:
    """
    The one server: the real node-door handlers over one in-process state store.

    Use as a context manager: it installs its state store, a file store over
    a root of its own and the rocketlib channel for the duration, and removes
    them after (the file store that was installed before comes back), so no
    file one server's replicas wrote is there for another's.
    """

    def __init__(self) -> None:
        """Start with an empty store and no bindings."""
        # The state store, and per (engine, binding) the control and the caller it was admitted with
        self.state = MemoryStateStore()
        self._owners: Dict[Tuple[int, str], Owner] = {}
        self._callers: Dict[Tuple[int, str], Optional[AccountInfo]] = {}
        # Every engine launched, by its display id: what the doors service finds a token's engine by
        self._by_id: Dict[str, ReplicaEngine] = {}
        # Engine launch ids, the engine serving the current request, and the file store set up on entry
        self._engines = itertools.count(1)
        self._current: contextvars.ContextVar = contextvars.ContextVar('replica_engine')
        self._files_root: Optional[str] = None
        self._previous_store: Optional[Store] = None
        # One loop for every request of this server, as the real channel has one: the
        # file store's open handles belong to the loop that opened them. Requests from
        # several test threads take turns on it
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_lock = threading.Lock()

    def __enter__(self) -> 'ReplicaServer':
        """Install the state store, a fresh file store and the channel."""
        self._files_root = tempfile.mkdtemp(prefix='replica-files-')
        self._loop = asyncio.new_event_loop()
        self._previous_store = Store._instance
        Store._instance = Store(FilesystemStore(f'filesystem://{self._files_root}'))
        install_state_store(self.state)
        rocketlib.setNodeChannel(self._request, CONST_CHANNEL_CHUNK)
        return self

    def __exit__(self, *exc: Any) -> None:
        """Remove them, restoring the file store that was there before."""
        rocketlib.setNodeChannel(None)
        install_state_store(None)
        Store._instance = self._previous_store
        shutil.rmtree(self._files_root, ignore_errors=True)
        self._loop.close()

    def engine(self) -> ReplicaEngine:
        """A new engine launch of this server."""
        engine = ReplicaEngine(self, next(self._engines))
        self._by_id[str(engine.engine_id)] = engine
        return engine

    def engine_of(self, engine_id: str) -> Optional[ReplicaEngine]:
        """The engine of a launch's id, or None: what the doors service asks for a launch, as the server answers it."""
        return self._by_id.get(engine_id)

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """The one loop every request of this server runs on (a service installed for it runs there too)."""
        return self._loop

    def node_storage(self, kind: str, ident: str, org: str = '') -> Path:
        """
        Where one scope's ``.node-storage`` folder lies on this server's disk.

        Args:
            kind: ``'user'``, ``'team'`` or ``'org'``.
            ident: The user, team or org id.
            org: A user's org: a person's folder is one an org.

        Returns:
            ``<root>/users/<id>/files/.node-storage/<org>`` or
            ``<root>/teams|orgs/<id>/files/.node-storage`` (it may not exist yet).
        """
        # The physical layout of the filesystem store (file_store.node_storage_root)
        top = {'user': 'users', 'team': 'teams', 'org': 'orgs'}[kind]
        folder = Path(self._files_root) / top / ident / 'files' / '.node-storage'
        return folder / org if kind == 'user' and org else folder

    def files_on_disk(self) -> List[Path]:
        """
        Every file this server's store holds, relative to its root, sorted: what a leak test scans.

        The filesystem store's own bookkeeping is left out: no node names it. That is
        its lock folder at the root (``.rr-locks``), a ``.<name>.lock`` lock file an
        older store kept beside a file, and a ``.<name>.*.new`` write in progress.
        """
        # Every regular file under the root, less the store's lock folder, lock and temporary files
        root = Path(self._files_root)
        found = [path for path in root.rglob('*') if path.is_file() and path.relative_to(root).parts[0] != '.rr-locks']
        own = [path for path in found if not (path.name.startswith('.') and path.name.endswith(('.lock', '.new')))]
        return sorted(path.relative_to(root) for path in own)

    def admit(self, engine: ReplicaEngine, correlation_id: str, owner: Owner, caller: Optional[AccountInfo]) -> None:
        """
        Record a binding's control and caller (what EaaS does before the binding's first frame).

        Args:
            engine: The engine the binding is sent to.
            correlation_id: The binding's request id.
            owner: The control the binding runs under.
            caller: The account of the request that opens it; None for a run with no caller.
        """
        # Both from one admission, as TaskEngine.admit_binding records them
        self._owners[(engine.engine_id, correlation_id)] = owner
        self._callers[(engine.engine_id, correlation_id)] = caller

    def end(self, engine: ReplicaEngine, correlation_id: str) -> None:
        """Forget a binding that ended: its control and its caller."""
        self._owners.pop((engine.engine_id, correlation_id), None)
        self._callers.pop((engine.engine_id, correlation_id), None)

    def owner_of(self, engine_id: int, correlation_id: Any) -> Optional[Owner]:
        """The control owning a binding, or None."""
        return self._owners.get((engine_id, correlation_id)) if isinstance(correlation_id, str) else None

    def caller_of(self, engine_id: int, correlation_id: Any) -> Optional[AccountInfo]:
        """The caller recorded with a binding, or None (no caller, or no such binding)."""
        return self._callers.get((engine_id, correlation_id)) if isinstance(correlation_id, str) else None

    def serves_self_driven(self, engine_id: int) -> bool:
        """Whether a binding admitted on the engine now runs under a self-driven control (a listener or a scan)."""
        return any(owner.self_driven for (engine, _), owner in self._owners.items() if engine == engine_id)

    @contextmanager
    def binding(
        self,
        owner: Owner,
        caller: Optional[Caller] = None,
        callerless: bool = False,
        engine: Optional[ReplicaEngine] = None,
    ) -> Iterator[str]:
        """
        One admitted binding whose requests this server serves for the duration of the block.

        Args:
            owner: The control the binding runs under.
            caller: The request's caller; None for the control's own user.
            callerless: True for a run with no caller.
            engine: The engine the binding is sent to; a new launch when None.

        Yields:
            The binding's ``correlationId``: what a node's door built over it carries.
        """
        # Step 1: the binding admitted with its control and caller, and its engine marked as serving
        engine = engine or self.engine()
        correlation_id = uuid.uuid4().hex
        self.admit(engine, correlation_id, owner, _account(owner, caller, callerless))
        token = self.serving(engine)

        # Step 2: the block runs; every exit unmarks the engine and ends the binding
        try:
            yield correlation_id
        finally:
            self.done(token)
            self.end(engine, correlation_id)

    def serving(self, engine: ReplicaEngine) -> contextvars.Token:
        """Mark the engine whose node is making requests now."""
        return self._current.set(engine)

    def done(self, token: contextvars.Token) -> None:
        """Unmark it."""
        self._current.reset(token)

    def _run(self, coroutine: Any) -> Any:
        """Run one request on the server's loop, one request at a time."""
        with self._loop_lock:
            return self._loop.run_until_complete(coroutine)

    def _request(self, command: str, arguments: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Any]:
        """
        One node-door request through the real channel dispatch.

        Args:
            command: The channel command.
            arguments: Its arguments (the binding's correlationId among them).
            data: A binary payload.

        Returns:
            ``(body, data)`` as the server answered; a streamed reply is pulled whole.

        Raises:
            RuntimeError: The server refused, with its reason.
        """
        engine = self._current.get()
        message = {'command': command, 'arguments': {**arguments, **({'data': data} if data is not None else {})}}
        response = self._run(handle(engine, _Client(), engine.streams, message, startup_open=False))
        if not response.get('success'):
            raise RuntimeError(f'{command}: {response.get("message")}')
        body = dict(response.get('body') or {})
        payload = (response.get('arguments') or {}).get('data')
        stream = body.get('stream')
        if stream is None:
            return body, payload
        buffer = bytearray()
        while True:
            chunk = self._run(
                handle(
                    engine,
                    _Client(),
                    engine.streams,
                    {'command': CONST_CHANNEL_READ, 'arguments': {'stream': stream}},
                    startup_open=False,
                )
            )
            buffer += (chunk.get('arguments') or {}).get('data') or b''
            if (chunk.get('body') or {}).get('eof'):
                return body, bytes(buffer)


# ==== A replica ==================================================================


class _EngineInstance:
    """The engine side of one binding's instance: ids, the current object, and what the node forwards."""

    def __init__(self, trace_id: int, node_id: str):
        """
        Start a binding.

        Args:
            trace_id: The binding's request tree.
            node_id: The component id.
        """
        self.traceId = trace_id
        self.pipeId = 1
        self.pipeType = SimpleNamespace(id=node_id)
        self.currentObject = SimpleNamespace(objectId=f'object-{trace_id}', name='', hasName=False)
        self.outputs: List[Tuple[str, Any]] = []

    def getListeners(self) -> List[str]:
        """Every lane listens."""
        return ['text', 'documents', 'json']

    def __getattr__(self, name: str) -> Callable[..., None]:
        """Record every ``write*`` the node forwards downstream."""
        if not name.startswith('write'):
            raise AttributeError(name)
        return lambda *args: self.outputs.append((name, args))


def _import_package(node_dir: Path, package: str) -> types.ModuleType:
    """
    Import a node directory as a package of its own name: a replica's own module state.

    Args:
        node_dir: The node package directory.
        package: A module name no other replica uses.

    Returns:
        The package; its submodules import relative to it.
    """
    spec = importlib.util.spec_from_file_location(
        package, node_dir / '__init__.py', submodule_search_locations=[str(node_dir)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[package] = module
    spec.loader.exec_module(module)
    return module


class Replica:
    """One engine process's worth of a node: its own import of the package, its own IGlobal per control."""

    def __init__(self, server: ReplicaServer, node_dir: Path, logical_type: str, node_id: str):
        """
        Load the node for one replica.

        Args:
            server: The server this replica reaches.
            node_dir: The node package directory.
            logical_type: The service's logical type (its schema's name).
            node_id: The component id the pipeline gives the node.
        """
        self.server = server
        self.engine = server.engine()
        self.logical_type = logical_type
        self.node_id = node_id
        package = f'replica_{self.engine.engine_id}_{uuid.uuid4().hex[:8]}'
        _import_package(Path(node_dir), package)
        self._instance_class = importlib.import_module(f'{package}.IInstance').IInstance
        self._global_class = (
            importlib.import_module(f'{package}.IGlobal').IGlobal
            if (Path(node_dir) / 'IGlobal.py').exists()
            else IGlobalBase
        )
        self._globals: Dict[str, Any] = {}
        self._traces = itertools.count(1)

    def _global_for(self, owner: Owner) -> Any:
        """This replica's IGlobal of a control, built on its first call (beginGlobal)."""
        glb = self._globals.get(owner.control_id)
        if glb is None:
            glb = self._global_class()
            glb.glb = SimpleNamespace(
                controlId=owner.control_id,
                id=self.node_id,
                name=self.node_id,
                logicalType=self.logical_type,
                physicalType='python',
                capabilities=0,
                connConfig=dict(owner.config),
            )
            glb.beginGlobal()
            self._globals[owner.control_id] = glb
        return glb

    def call(self, call: Call) -> List[Tuple[str, Any]]:
        """
        Run one call as one binding: a fresh instance, the caller bound once, the binding admitted.

        Args:
            call: The request.

        Returns:
            What the node forwarded downstream, in order.
        """
        # Step 1: the binding, admitted with its control and the caller the server records
        trace_id = next(self._traces)
        correlation_id = uuid.uuid4().hex
        owner = call.owner
        account = call.account()
        self.server.admit(self.engine, correlation_id, owner, account)

        # Step 2: the identity the caller context names: the caller's, or the control's on a callerless run.
        # The team is the run's team layer, as the server stamps it (control.env_team): the caller's home
        # team, else their development team, else none; for a run with no caller, the control's layer
        organization = (account.organization or {}) if account is not None else {}
        user_id = account.userId if account is not None else owner.userId
        org_id = str(organization.get('id') or owner.orgId)
        team_id = (home_team(account) or account.devTeam or '') if account is not None else owner.env_team

        # Step 3: the call; from the admit on, every exit ends the binding, and
        # the serving mark is undone only when this call set it
        token = None
        try:
            instance = self._instance_class()
            instance.IGlobal = self._global_for(owner)
            instance.IEndpoint = SimpleNamespace(endpoint=None)
            instance.instance = _EngineInstance(trace_id, self.node_id)
            # The engine's one write: the server-set caller context of this binding
            instance._caller = {
                'controlId': owner.control_id,
                'userId': user_id,
                'teamId': team_id,
                'orgId': org_id,
                'address': owner.address,
                'rung': owner.rung,
                'params': {self.node_id: dict(call.params)},
                'env': {},
                'traceLevel': 'none',
                'correlationId': correlation_id,
            }
            # The engine's order: the engine marked as serving, beginInstance, the
            # lane call (a preventDefault is a normal return), endInstance
            token = self.server.serving(self.engine)
            if hasattr(instance, 'beginInstance'):
                instance.beginInstance()
            try:
                call.invoke(instance)
            except APERR as e:
                if e.ec != Ec.PreventDefault:
                    raise
            if hasattr(instance, 'endInstance'):
                instance.endInstance()
        finally:
            if token is not None:
                self.server.done(token)
            self.server.end(self.engine, correlation_id)
        return instance.instance.outputs

    def end(self) -> None:
        """The idle sweep: every control's IGlobal ends and is forgotten."""
        for glb in self._globals.values():
            glb.endGlobal()
        self._globals.clear()


# ==== Playing calls ==============================================================


def run(calls: Sequence[Call], replicas: Sequence[Replica]) -> List[List[Tuple[str, Any]]]:
    """
    Play the calls in order, call ``i`` on ``replicas[i % len(replicas)]``.

    Args:
        calls: The requests.
        replicas: The replicas taking turns (one replica is the reference).

    Returns:
        Each call's forwarded output.
    """
    return [replicas[index % len(replicas)].call(call) for index, call in enumerate(calls)]


def run_alternating_and_alone(
    node_dir: Path, logical_type: str, node_id: str, calls: Sequence[Call]
) -> Tuple[List[Any], List[Any]]:
    """
    The two-replica test: the calls alternately on two replicas, and the same calls on one replica of a fresh server.

    Args:
        node_dir: The node package directory.
        logical_type: The service's logical type.
        node_id: The component id.
        calls: The requests.

    Returns:
        ``(alternating, reference)``: each call's output both ways.
    """
    with ReplicaServer() as server:
        pair = [Replica(server, node_dir, logical_type, node_id) for _ in range(2)]
        try:
            alternating = run(calls, pair)
        finally:
            _end_all(pair)
    with ReplicaServer() as server:
        alone = [Replica(server, node_dir, logical_type, node_id)]
        try:
            reference = run(calls, alone)
        finally:
            _end_all(alone)
    return alternating, reference


def _end_all(replicas: Sequence[Replica]) -> None:
    """End every replica's IGlobals while its server is still installed, even when one end fails."""
    failure: Optional[BaseException] = None
    for replica in replicas:
        try:
            replica.end()
        except BaseException as e:  # noqa: BLE001 - every replica ends; the first failure is raised after
            failure = failure or e
    if failure is not None:
        raise failure
