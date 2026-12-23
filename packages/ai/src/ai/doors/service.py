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
The doors service: the handles a node's database, vector and graph doors hold, and what runs on them.

A request reaches :func:`answer` from the data channel's ``gw`` command
(:mod:`.channel`), with the engine the channel belongs
to. Four kinds of request:

- ``door.open {correlationId, door, scope, instance}`` decides whose database
  the door reaches, on the server's main loop and before anything touches a
  database: the binding's control and caller (of this engine only), the scope
  (``ai.doors.scope``), the account's decision (``authorize``), the physical
  target (``targets``). It answers a handle: one per (engine, binding, door,
  scope, instance), each with a database connection of its own.
- ``gw.<door>.<op>`` runs one operation on a handle's backend, on a worker
  thread, one at a time per handle. A request past ``MAX_REQUEST_BYTES`` or
  a reply past ``MAX_REPLY_BYTES`` is refused in words; an operation past
  ``OPERATION_SECONDS`` is cancelled and answered as a timeout.
- ``door.close`` closes a handle, rolling back.
- A handle also closes when its binding ends, its engine ends, its database is
  retired, or it sits unused for :data:`IDLE_SECONDS`. One closed with a
  transaction open tells its next request what was rolled back.

Nothing here logs a statement, a bound value, a DSN or a password, and no reply
carries one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Tuple

from .identity import EngineRef
from .authorize import AUDIT_ALLOW_SECONDS, authorize_door
from . import backend as door_backend
from .backend import DOORS, KIND_OVERFLOW, KIND_TIMEOUT, MAX_REPLY_BYTES, MAX_REQUEST_BYTES, OPERATION_SECONDS
from .backend import Backend, DoorConnectFailure, DoorQueryFailure, DoorRefusal, Target
from .targets import TargetResolver, TargetRetired

if TYPE_CHECKING:
    from ai.doors.scope import DoorScope

_log = logging.getLogger(__name__)

#: Seconds a handle may sit with no operation before it is closed, and seconds between two looks for such handles.
IDLE_SECONDS = 600.0
SWEEP_SECONDS = 30.0

#: Threads the doors build and call their backends on: their own, so a slow database never holds the server's loop.
DOORS_WORKERS = 16

#: Seconds past an operation's own limit before the service cancels it: the database's own limit answers first.
CANCEL_GRACE = 5.0

#: Handles one binding, and one door object (``instance``) of it, may hold at once.
MAX_BINDING_HANDLES = 96
MAX_INSTANCE_HANDLES = 6

#: Seconds the stop waits for a running operation before it closes the connection under it.
SHUTDOWN_SECONDS = 4.0

#: Seconds of use after which a handle on a scope the caller may lose (a named team, ``@team``, ``@org``) is decided
#: again before its next operation, so a removed member keeps a busy handle at most this long.
REDECIDE_SECONDS = AUDIT_ALLOW_SECONDS

#: The kind of a refusal of a handle the service no longer holds for this request (rocketlib reopens on it).
KIND_HANDLE_GONE = 'handle_gone'

HANDLE_REFUSED = (
    "this door's handle is not open for this binding: its pipe ended, it was closed, or it was never "
    'opened here; the door opens again on its next call'
)
LOST_REFUSAL = (
    'this {door} door was closed {why} while a transaction was open, and the server rolled the '
    'transaction back: nothing of it was committed'
)
TRANSPORT_MESSAGE = 'the {door} door failed on the server; the server log names the cause'
NO_BINDING_REFUSAL = (
    'the {door} door: this request names no binding (its correlationId is empty); only an engine that drives '
    'itself (a listener or a scan) does engine-level work, and every other request reaches its door through '
    'its own binding'
)
HANDLES_REFUSAL = (
    'this binding already holds {limit} door handles open, the most one binding may hold (MAX_BINDING_HANDLES); '
    'close one of its doors, then open this one again'
)
INSTANCE_HANDLES_REFUSAL = (
    'this door object already holds {limit} door handles open, the most one door object may hold '
    '(MAX_INSTANCE_HANDLES); close one of its doors, then open this one again'
)
INSTANCE_REFUSAL = (
    "door.open: instance is the door object's own name, the same on each of its opens: 1 to 64 characters of "
    'A-Z, a-z, 0-9, _ and -'
)
STOPPING_REFUSAL = 'the doors are stopping, and closed'
REQUEST_TOO_LARGE = (
    f'this request is larger than {MAX_REQUEST_BYTES} bytes, the most one door request holds: nothing of it ran. '
    'Send less at once.'
)
REPLY_TOO_LARGE = (
    f'the result of this {{door}} operation is larger than {MAX_REPLY_BYTES} bytes, the most one door reply holds: '
    'nothing of it was returned. Ask for less at once.'
)
OPERATION_TIMEOUT = (
    f'this {{door}} operation ran past {OPERATION_SECONDS:g} seconds, the longest a door operation may run; the '
    "server cancelled it and closed the handle's connection, rolling back any transaction open on it"
)

_INSTANCE = re.compile(r'[A-Za-z0-9_-]{1,64}')
_PREFIXES = tuple((f'{prefix}.', door) for door, prefix in door_backend.COMMAND_PREFIX.items())
_REMEMBERED = 1024


class HandleGone(DoorRefusal):
    """A request names a handle the service does not hold for it; answered with kind ``handle_gone``."""

    kind = KIND_HANDLE_GONE


@dataclass(eq=False)
class _Handle:
    """One open door: a backend on one target, for one door object of one binding of one engine."""

    id: str
    engine_id: str
    correlation_id: str
    door: str
    scope: str
    instance: str
    target: Target
    backend: Backend
    used: float
    decided: float
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def key(self) -> Tuple[str, str, str, str, str]:
        """What it is recorded under; the scope folds case as the scope grammar does (``@Team`` is ``@team``)."""
        return (self.engine_id, self.correlation_id, self.door, self.scope.lower(), self.instance)


def _error(cls: str, message: str, kind: Optional[str] = None) -> Dict[str, Any]:
    """An error reply body: ``{error: {class, message, kind?}}``."""
    error: Dict[str, Any] = {'class': cls, 'message': message}
    if kind:
        error['kind'] = kind
    return {'error': error}


def _default_backend(door: str) -> Callable[[Target], Backend]:
    """The backend class of a door, imported when a handle first opens one."""
    if door == 'database':
        from .database import DatabaseBackend

        return DatabaseBackend
    if door == 'vector':
        from .vector import VectorBackend

        return VectorBackend
    from .graph import GraphBackend

    return GraphBackend


class DoorsService:
    """The doors' state on their own loop: the handles each engine's bindings hold, and what runs on them."""

    def __init__(
        self,
        *,
        engine_of: Callable[[str], Any],
        server_loop: Optional[asyncio.AbstractEventLoop] = None,
        account: Any = None,
        resolver: Optional[TargetResolver] = None,
        backends: Optional[Mapping[str, Callable[[Target], Backend]]] = None,
        clock: Callable[[], float] = time.monotonic,
        idle_seconds: float = IDLE_SECONDS,
        workers: int = DOORS_WORKERS,
        max_binding_handles: int = MAX_BINDING_HANDLES,
        max_instance_handles: int = MAX_INSTANCE_HANDLES,
        operation_seconds: float = OPERATION_SECONDS,
    ) -> None:
        """
        Args:
            engine_of: The ``TaskEngine`` of an engine launch's id, or None once it ended; called on the server's loop.
            server_loop: The server's main loop, where bindings and the account live; None decides on this loop (tests).
            account: The account layer; the server's when None.
            resolver: The owner-to-target map; the process's when None.
            backends: A backend class per door; the three real ones when None.
            clock: A monotonic clock, injectable for tests.
            idle_seconds: Seconds a handle may sit idle.
            workers: Threads of the doors' worker pool.
            max_binding_handles: Handles one binding may hold at once.
            max_instance_handles: Handles one door object of a binding may hold at once.
            operation_seconds: Seconds an operation may run before the service cancels it (plus the grace).
        """
        self._engine_of = engine_of
        self._server_loop = server_loop
        self._account = account
        self._resolver = resolver
        self._backends = dict(backends or {})
        self._clock = clock
        self._idle = idle_seconds
        self._max_handles = max_binding_handles
        self._max_instance_handles = max_instance_handles
        self._seconds = operation_seconds
        self._workers = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='rr-doors-work')
        # The open handles by id, and each one's id by its key
        self._handles: Dict[str, _Handle] = {}
        self._keyed: Dict[Tuple[str, str, str, str, str], str] = {}
        # Handles closed with a transaction open, by id: (engine, binding, the sentence naming the rollback)
        self._rolled_back: 'OrderedDict[str, Tuple[str, str, str]]' = OrderedDict()
        # The closes under way, so the stop waits for them; and whether the service is stopping
        self._closing: set = set()
        self._stopped = False
        # Ends that arrive while a handle is opening: an open that began before one of them is refused when it
        # finishes. (engine, binding) for a binding's end, (engine, None) for an engine's, ('', key) for a target's
        self._epoch = 0
        self._opening = 0
        self._ended: Dict[Tuple[str, Optional[str]], int] = {}

    def open_handles(self, engine_id: Optional[str] = None) -> int:
        """The handles open now: every engine's, or one engine's."""
        return sum(1 for handle in self._handles.values() if engine_id is None or handle.engine_id == engine_id)

    # ==== Answering ===================================================================

    async def answer(
        self, engine: EngineRef, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Answer one door request; never raises for a refusal or a failure.

        Args:
            engine: The engine the request's data channel belongs to.
            command: The command (``door.open``, ``db.execute`` ...).
            arguments: Its arguments.
            data: Its binary payload.

        Returns:
            The reply body and its binary payload: the success body, or ``{error: {class, kind?, message}}``.
        """
        command = command if isinstance(command, str) else ''
        door = _door_of(command) or 'doors'
        if not isinstance(arguments, dict):
            arguments = {}
        try:
            # Step 1: one request holds at most MAX_REQUEST_BYTES, its payload and its arguments each
            if len(data or b'') > MAX_REQUEST_BYTES or len(json.dumps(arguments, default=str)) > MAX_REQUEST_BYTES:
                raise DoorRefusal(REQUEST_TOO_LARGE)
            # Step 2: the request, by its command
            if command == 'door.open':
                return await self._open(engine, arguments), None
            if command == 'door.close':
                return await self._close(engine, arguments), None
            if _door_of(command):
                body, payload = await self._operate(engine, door, command.split('.', 1)[1], arguments, data)
                # Step 3: and one reply holds at most MAX_REPLY_BYTES, measured as its backend measured it
                if len(payload or b'') > MAX_REPLY_BYTES or door_backend.reply_bytes(body) > MAX_REPLY_BYTES:
                    raise DoorQueryFailure(KIND_OVERFLOW, REPLY_TOO_LARGE.format(door=door))
                return body, payload
            raise DoorRefusal(f'the doors serve no command {command!r}')
        except DoorRefusal as refusal:
            return _error('refused', str(refusal), getattr(refusal, 'kind', None)), None
        except DoorQueryFailure as failure:
            return _error(failure.error_class, str(failure), failure.kind), None
        except (ValueError, OverflowError, TypeError) as error:
            # Arguments not of the operation's shape, or a statement the door's rules refuse
            return _error('refused', f'{command}: {error}'), None
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - answered generically; its type is logged, never its text
            _log.error('The doors failed %s: %s', command or 'a request', type(error).__name__)
            return _error('transport', TRANSPORT_MESSAGE.format(door=door)), None

    # ==== Opening =====================================================================

    async def _open(self, engine: EngineRef, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """``door.open``: decide, build the backend, and record the handle: ``{handle, dialect, inTransaction}``."""
        # Step 1: the arguments, refused before anything is asked
        if self._stopped:
            raise DoorRefusal(STOPPING_REFUSAL)
        correlation_id = _correlation(arguments)
        door, word, instance = arguments.get('door'), arguments.get('scope') or '', arguments.get('instance')
        if door not in DOORS:
            raise DoorRefusal(f'door.open: door is one of {", ".join(DOORS)}')
        if not isinstance(word, str):
            raise DoorRefusal('door.open: scope is a scope word')
        if not isinstance(instance, str) or not _INSTANCE.fullmatch(instance):
            raise DoorRefusal(INSTANCE_REFUSAL)
        key = (engine.engine_id, correlation_id, door, word.lower(), instance)

        # Step 2: one handle per key. A door object opens its key again only when it lost its handle, so a
        # transaction still open on it is one the opener cannot see: the old handle is closed (rolled back) first
        existing = self._handles.get(self._keyed.get(key, ''))
        if existing is not None:
            if not existing.backend.in_transaction:
                return {'handle': existing.id, 'dialect': existing.backend.dialect, 'inTransaction': False}
            await self._shut(existing, '')
        self._check_caps(engine.engine_id, correlation_id, instance)

        # Step 3: the decision on the server's loop, then the backend on a worker; ends that arrive meanwhile are seen
        self._opening += 1
        started = self._epoch
        try:
            target = await self._decided(engine.engine_id, correlation_id, door, word)
            backend = await self._build(door, replace(target, holder=f'{engine.engine_id}:{correlation_id}'))
            ended = max(
                self._ended.get((engine.engine_id, None), 0),
                self._ended.get((engine.engine_id, correlation_id), 0),
            )
            retired = self._ended.get(('', target.key), 0) > started
        finally:
            self._opening -= 1
            if not self._opening:
                self._ended.clear()

        # Step 4: what changed while it opened: the stop, an end of its binding, engine or database, a cap reached,
        # or an open of the same key that finished first (whose handle is the answer)
        first = self._handles.get(self._keyed.get(key, ''))
        if self._stopped or ended > started or retired or first is not None:
            await self._quietly(backend.close)
            if self._stopped:
                raise DoorRefusal(STOPPING_REFUSAL)
            if ended > started:
                raise DoorRefusal('this pipe ended while its door was opening')
            if retired:
                raise TargetRetired(target.key, target.kind)
            return {'handle': first.id, 'dialect': first.backend.dialect, 'inTransaction': False}
        try:
            self._check_caps(engine.engine_id, correlation_id, instance)
        except DoorRefusal:
            await self._quietly(backend.close)
            raise

        # Step 5: the handle
        now = self._clock()
        handle = _Handle(secrets.token_hex(16), *key[:3], word, instance, target, backend, now, now)
        self._handles[handle.id] = handle
        self._keyed[key] = handle.id
        return {'handle': handle.id, 'dialect': backend.dialect, 'inTransaction': False}

    def _check_caps(self, engine_id: str, correlation_id: str, instance: str) -> None:
        """Refuse a new handle of a binding, or of one of its door objects, at its cap."""
        mine = [h for h in self._handles.values() if (h.engine_id, h.correlation_id) == (engine_id, correlation_id)]
        if sum(1 for handle in mine if handle.instance == instance) >= self._max_instance_handles:
            raise DoorRefusal(INSTANCE_HANDLES_REFUSAL.format(limit=self._max_instance_handles))
        if len(mine) >= self._max_handles:
            raise DoorRefusal(HANDLES_REFUSAL.format(limit=self._max_handles))

    async def _decided(self, engine_id: str, correlation_id: str, door: str, word: str) -> Target:
        """:meth:`_decide` on the server's main loop; a retired database ends every handle open on it first."""
        coro = self._decide(engine_id, correlation_id, door, word)
        loop = self._server_loop
        try:
            if loop is None or loop is asyncio.get_running_loop():
                return await coro
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))
        except TargetRetired as retired:
            self.end_target_now(retired.key)
            raise

    def _account_layer(self) -> Any:
        """The account layer: the one given, else the server's."""
        if self._account is not None:
            return self._account
        from ai.account import account

        return account

    def _target_resolver(self) -> TargetResolver:
        """The owner-to-target map: the one given, else the process's."""
        if self._resolver is not None:
            return self._resolver
        from . import targets

        return targets._resolver

    async def _decide(self, engine_id: str, correlation_id: str, door: str, word: str) -> Target:
        """
        The binding, the scope, the account's decision and the target: on the server's main loop.

        Raises:
            DoorRefusal: No such binding on this engine, engine-level work on an engine that does not drive
                itself, a request binding with no caller, a scope refused, the account's denial, or a target
                that cannot be had.
        """
        from ai.doors.scope import ScopeRefused, resolve_door_scope_live

        # Step 1: the binding, of this engine only. Engine-level work (no correlationId) is a self-driven engine's
        # only (a listener, a scan): on any other engine it would reach the engine's one control with no caller
        task = self._engine_of(engine_id)
        if task is None:
            raise DoorRefusal('this engine has ended; its doors are closed')
        self_driven = bool(getattr(task, 'self_driven', False))
        if not correlation_id and not self_driven:
            raise DoorRefusal(NO_BINDING_REFUSAL.format(door=door))
        control = task.binding_control(correlation_id)
        caller = task.binding_caller(correlation_id)
        if control is None:
            raise DoorRefusal(
                f'the {door} door: this binding belongs to no control the server can name; '
                'the doors work inside a call through a control'
            )
        # Step 2: a request binding is served as its caller, never as anyone else
        if correlation_id and not self_driven and caller is None:
            raise DoorRefusal(f'the {door} door: this request has no caller, so it reaches no database')
        # Step 3: the scope; a person's callerless run naming a team id reads the person's teams live
        account = self._account_layer()
        try:
            scope = await resolve_door_scope_live(control, caller, word, account=account)
        except ScopeRefused as refused:
            raise DoorRefusal(f'the {door} door, {word or "unscoped"}: {refused}') from None
        # Step 4: the caller's credential limits and the account's decision on the target, denials and named-team
        # allows audited: the one implementation self.state and self.files share
        await authorize_door(account, task, correlation_id, control, caller, scope, word, door)
        # Step 5: the physical target, which only now may be provisioned
        return await self._target_resolver().target_for(account, scope)

    async def _build(self, door: str, target: Target) -> Backend:
        """A door's backend on a target, built on a worker; a connect failure drops the target's cached DSN."""
        factory = self._backends.get(door) or _default_backend(door)
        try:
            return await asyncio.get_running_loop().run_in_executor(self._workers, factory, target)
        except DoorConnectFailure:
            self._target_resolver().forget(target.key)
            raise

    # ==== Operating ===================================================================

    def _owned(self, engine: EngineRef, arguments: Dict[str, Any]) -> _Handle:
        """The handle a request names, if it is this engine's and this binding's; else ``HandleGone``."""
        handle_id = arguments.get('handle')
        handle = self._handles.get(handle_id) if isinstance(handle_id, str) else None
        binding = (engine.engine_id, _correlation(arguments))
        if handle is not None and (handle.engine_id, handle.correlation_id) == binding:
            return handle
        # One this binding had closed with a transaction open says what was rolled back, once
        remembered = self._rolled_back.get(handle_id) if handle is None and isinstance(handle_id, str) else None
        if remembered is not None and remembered[:2] == binding:
            del self._rolled_back[handle_id]
            raise HandleGone(remembered[2])
        raise HandleGone(HANDLE_REFUSED)

    async def _operate(
        self, engine: EngineRef, door: str, op: str, arguments: Dict[str, Any], data: Optional[bytes]
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """``gw.<door>.<op>``: one operation on the handle's backend, on a worker, one at a time per handle."""
        handle = self._owned(engine, arguments)
        if handle.door != door:
            raise DoorRefusal(f'this handle is a {handle.door} door, not a {door} door')
        args = {name: value for name, value in arguments.items() if name not in ('handle', 'correlationId')}
        async with handle.lock:
            if self._handles.get(handle.id) is not handle:
                raise HandleGone(HANDLE_REFUSED)
            # Step 1: a scope the caller may lose is decided again every REDECIDE_SECONDS of use
            if _may_lose(handle.scope) and self._clock() - handle.decided >= REDECIDE_SECONDS:
                await self._redecide(handle)
            # Step 2: the operation, on a worker. The database ends a statement at the limit itself; past the
            # grace the service cancels it and closes the handle, which rolls back
            running = asyncio.get_running_loop().run_in_executor(self._workers, handle.backend.call, op, args, data)
            try:
                return await asyncio.wait_for(asyncio.shield(running), self._seconds + CANCEL_GRACE)
            except asyncio.TimeoutError:
                threading.Thread(target=handle.backend.cancel, name='rr-doors-cancel', daemon=True).start()
                await self._shut(handle, 'when its operation ran past its time limit')
                raise DoorQueryFailure(KIND_TIMEOUT, OPERATION_TIMEOUT.format(door=door)) from None
            except DoorConnectFailure:
                # The database could not be reached: its cached DSN is dropped, and the handle goes with it
                self._target_resolver().forget(handle.target.key)
                await self._shut(handle, 'when its database could not be reached')
                raise
            except DoorQueryFailure:
                # A handle closed under its operation (a close, its binding's or engine's end) is told so,
                # never the cancelled statement's own error
                if self._handles.get(handle.id) is not handle:
                    raise HandleGone(HANDLE_REFUSED) from None
                raise
            finally:
                handle.used = self._clock()

    async def _redecide(self, handle: _Handle) -> None:
        """Decide an open handle's scope again, as an open would; a refusal closes the handle and is raised."""
        # A transaction the close rolls back is said in the refusal itself, not only to the next request
        rolled = '; the transaction open on this handle was rolled back' if handle.backend.in_transaction else ''
        try:
            target = await self._decided(handle.engine_id, handle.correlation_id, handle.door, handle.scope)
        except DoorRefusal as refusal:
            await self._shut(handle, 'when its scope was decided again and refused')
            raise DoorRefusal(f'{refusal}{rolled}') from None
        if target.key != handle.target.key:
            await self._shut(handle, 'when its scope was decided again and refused')
            raise DoorRefusal(f'the {handle.door} door, {handle.scope}: this scope names another database now')
        handle.decided = self._clock()

    # ==== Closing =====================================================================

    async def _close(self, engine: EngineRef, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """``door.close``: close a handle, rolling back; one that is not this binding's is ``HandleGone``."""
        handle_id = arguments.get('handle')
        if not isinstance(handle_id, str) or handle_id not in self._handles:
            # Already closed: closing it again is no error
            return {}
        await self._shut(self._owned(engine, arguments), '')
        return {}

    async def _shut(self, handle: _Handle, why: str) -> None:
        """
        Take a handle out of the registry and close its backend, rolling back.

        Args:
            handle: The handle.
            why: How it was closed, for the sentence its next request is told when a transaction was open
                (``when its pipe ended`` ...); '' for the node's own close, which is told nothing.
        """
        if self._handles.pop(handle.id, None) is None:
            return
        if self._keyed.get(handle.key) == handle.id:
            del self._keyed[handle.key]
        try:
            held = bool(handle.backend.in_transaction)
        except Exception:  # noqa: BLE001 - a backend that cannot say holds nothing worth naming
            held = False
        if why and held:
            self._rolled_back[handle.id] = (
                handle.engine_id,
                handle.correlation_id,
                LOST_REFUSAL.format(door=handle.door, why=why),
            )
            while len(self._rolled_back) > _REMEMBERED:
                self._rolled_back.popitem(last=False)
        # An operation still running on it is interrupted first, so the close never waits behind it
        if handle.lock.locked():
            threading.Thread(target=handle.backend.cancel, name='rr-doors-cancel', daemon=True).start()
        await self._quietly(handle.backend.close)

    async def _quietly(self, fn: Callable[[], Any]) -> None:
        """Run a backend's close on a worker; it never raises, and a pool that has stopped runs it here."""
        try:
            await asyncio.get_running_loop().run_in_executor(self._workers, fn)
        except RuntimeError:
            fn()
        except Exception as error:  # noqa: BLE001 - a close never fails what it is part of
            _log.debug('doors: a close failed (%s)', type(error).__name__)

    def _end(self, mark: Tuple[str, Optional[str]], doomed: List[_Handle], why: str) -> None:
        """Close handles from a plain (not awaited) call on the service's loop, and mark the end for opens in flight."""
        if self._opening:
            self._epoch += 1
            self._ended[mark] = self._epoch
        for handle in doomed:
            task = asyncio.ensure_future(self._shut(handle, why))
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    def end_binding_now(self, engine_id: str, correlation_id: str) -> None:
        """A binding ended ('' is the engine's engine-level work): its handles close, rolling back."""
        binding = (engine_id, correlation_id)
        doomed = [h for h in self._handles.values() if (h.engine_id, h.correlation_id) == binding]
        self._end(binding, doomed, 'when its pipe ended')

    def end_engine_now(self, engine_id: str) -> None:
        """An engine ended: every handle of it closes, rolling back."""
        doomed = [h for h in self._handles.values() if h.engine_id == engine_id]
        self._end((engine_id, None), doomed, 'when its engine ended')

    def end_target_now(self, target_key: str) -> None:
        """A database was retired (its team deleted, its user gone): every handle open on it closes, rolling back."""
        doomed = [h for h in self._handles.values() if h.target.key == target_key]
        self._end(('', target_key), doomed, 'when its database was retired')

    def forget_target(self, target_key: str) -> None:
        """Drop a retired database's cached DSN, so its next open asks the provisioner and meets the retirement."""
        self._target_resolver().retire(target_key)

    async def sweep(self) -> None:
        """Close every handle that sat unused for the idle time; one running an operation is not idle."""
        now = self._clock()
        for handle in [h for h in self._handles.values() if now - h.used > self._idle and not h.lock.locked()]:
            await self._shut(handle, f'after {self._idle:g} seconds with no operation')

    async def sweep_forever(self) -> None:
        """The idle sweep, every :data:`SWEEP_SECONDS`, until cancelled."""
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            await self.sweep()

    def _soon(self, call: Callable[..., Any], *args: str) -> None:
        """Run one of the end calls on the service's loop, from any thread, without waiting for it."""
        loop = self._server_loop
        if loop is None:
            call(*args)
            return
        try:
            loop.call_soon_threadsafe(call, *args)
        except RuntimeError:
            # The loop has closed: the server stopped, and its handles with it
            pass

    def end_engine(self, engine_id: str) -> None:
        """An engine ended: its handles close, rolling back. Safe from any thread; not waited for."""
        self._soon(self.end_engine_now, str(engine_id))

    def retire_door_target(self, target_key: str) -> bool:
        """
        A database was retired (its team deleted, its user gone from the organization): the doors let go of it.

        Its cached DSN is dropped at once, so its next open asks the provisioner and is refused as retired; every
        handle open on it closes, rolling back, on the service's loop. Safe from any thread: the server's loop
        (the account's retirement) and the server bus's thread alike.

        Returns:
            True: the end was posted.
        """
        self.forget_target(target_key)
        self._soon(self.end_target_now, target_key)
        return True

    async def aclose(self) -> None:
        """Stop: no new door opens, every running operation is cancelled, and every handle is closed."""
        self._stopped = True
        handles = list(self._handles.values())
        for handle in handles:
            threading.Thread(target=handle.backend.cancel, name='rr-doors-cancel', daemon=True).start()
        closes = [asyncio.ensure_future(self._shut(handle, 'when the server stopped')) for handle in handles]
        if closes or self._closing:
            await asyncio.wait([*closes, *self._closing], timeout=SHUTDOWN_SECONDS)
        self._workers.shutdown(wait=False, cancel_futures=True)


def door_target(
    control: Any, caller: Any, scope: 'DoorScope', word: str, door: str, limits: Mapping[str, Any]
) -> Dict[str, Any]:
    """
    The target the account's ``authorize_door_target`` decides on.

    Args:
        control: The control that owns the binding.
        caller: The binding's caller, or None.
        scope: The resolved scope.
        word: The scope word the node named.
        door: The door.
        limits: The caller's credential limits, ``{}`` with no caller.

    Returns:
        ``{org_id, kind, id, how, actor_user_id, door, control_id, rung, limits, owner_kind, owner_id}``, every key
        present. ``kind`` and ``id`` are the scope's owner (the database reached); ``owner_kind`` and ``owner_id``
        are the control's own owner, so the account checks a ``deployment`` target against it with no lookup.
    """
    from ai.account.audience import parse_owner
    from ai.doors.scope import WORD_ME, WORD_NAMED, WORD_NONE, WORD_ORG, WORD_TEAM_ID, scope_word

    owner = parse_owner(scope.owner)
    kind, _ = scope_word(word)
    # How the scope was reached: the caller's own, their default team, the org, a named team, or the deployment's
    # own target on a run with no caller
    owner_type = str(getattr(control, 'owner_type', '') or '')
    owner_kind = owner_type if owner_type in ('user', 'team', 'org') else ''
    if kind == WORD_ORG:
        how = 'org'
    elif kind == WORD_NAMED or (kind == WORD_TEAM_ID and (caller is not None or owner_type == 'user')):
        how = 'named_team'
    elif caller is None and owner_type in ('team', 'org'):
        how = 'deployment'
    elif kind in (WORD_NONE, WORD_ME):
        how = 'own'
    else:
        how = 'default_team'
    # Who acts: the caller, or the publisher of a callerless run of a person's
    if caller is not None:
        actor = str(getattr(caller, 'userId', '') or '')
    else:
        actor = str(getattr(control, 'owner_id', '') or '') if owner_type == 'user' else ''
    return {
        'org_id': str(scope.org_id or ''),
        'kind': owner.kind,
        'id': owner.id,
        'how': how,
        'actor_user_id': actor,
        'door': door,
        'control_id': str(getattr(control, 'control_id', '') or getattr(control, 'key', '') or ''),
        'rung': f'@{getattr(control, "rung", "") or "me"}',
        'limits': dict(limits),
        'owner_kind': owner_kind,
        'owner_id': str(getattr(control, 'owner_id', '') or '') if owner_kind else '',
    }


def _may_lose(word: str) -> bool:
    """Whether a scope is one the caller may lose (a named team, ``@team``, ``@org``); their own is not."""
    from ai.doors.scope import WORD_ME, WORD_NONE, ScopeRefused, scope_word

    try:
        return scope_word(word)[0] not in (WORD_NONE, WORD_ME)
    except ScopeRefused:
        return True


def _correlation(arguments: Mapping[str, Any]) -> str:
    """A request's binding: its ``correlationId``, '' for engine-level work."""
    value = arguments.get('correlationId')
    return value if isinstance(value, str) else ''


def _door_of(command: str) -> str:
    """The door a ``gw.<door>.<op>`` command names, or ''."""
    for prefix, door in _PREFIXES:
        if command.startswith(prefix) and len(command) > len(prefix):
            return door
    return ''


# ==== The running service ========================================================

#: The running service and the loop it lives on (the server's); set by the first door request (:func:`serve`).
_active: Optional[Tuple[DoorsService, asyncio.AbstractEventLoop]] = None
_active_lock = threading.Lock()


def install(service: Optional[DoorsService], loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """Make a service the one :func:`answer`, :func:`end_binding` and :func:`end_engine` reach; None removes it."""
    global _active
    with _active_lock:
        _active = (service, loop) if service is not None and loop is not None else None


async def answer(
    engine: EngineRef, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None
) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """Answer one door request with the running service, on its loop, from whichever loop awaits this."""
    with _active_lock:
        active = _active
    if active is None:
        return _error('transport', 'this server runs no doors'), None
    service, loop = active
    if asyncio.get_running_loop() is loop:
        return await service.answer(engine, command, arguments, data)
    pending = asyncio.run_coroutine_threadsafe(service.answer(engine, command, arguments, data), loop)
    return await asyncio.wrap_future(pending)


def _post(name: str, *args: str) -> None:
    """Run one of the running service's end calls on its loop, from any thread, without waiting."""
    with _active_lock:
        active = _active
    if active is None:
        return
    service, loop = active
    try:
        loop.call_soon_threadsafe(getattr(service, name), *args)
    except RuntimeError:
        # The loop has closed: the service stopped, and its handles with it
        pass


def end_binding(engine_id: Any, correlation_id: str) -> None:
    """A binding ended (``TaskEngine.end_binding``): its handles close, rolling back. Safe from any thread."""
    _post('end_binding_now', str(engine_id), str(correlation_id or ''))


def end_engine(engine_id: Any) -> None:
    """An engine ended: the doors know it no more and its handles close, rolling back. Safe from any thread."""
    _engines.pop(str(engine_id), None)
    _post('end_engine_now', str(engine_id))


# ==== Starting and stopping, with the server =====================================

#: The running service's idle sweep, a task on its loop.
_sweeper: Optional[asyncio.Task] = None


def _raise_open_files() -> None:
    """
    Raise this process's soft open-file limit to its hard one, where there is one to raise (POSIX).

    Every door handle holds its own backend connection (a PostgreSQL socket or a SQLite file), up to
    :data:`MAX_BINDING_HANDLES` a binding, all in the server's process: a default soft limit of 1024 would be met
    by about ten busy engines, long before the hard one. Best effort: a limit that cannot be raised is left as it
    is, and Windows has none to raise.
    """
    try:
        import resource
    except ImportError:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        # An unlimited hard limit is not a value setrlimit takes everywhere (macOS): a large finite one is
        target = hard if hard != resource.RLIM_INFINITY else max(soft, 1 << 20)
        if soft != resource.RLIM_INFINITY and soft < target:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError):
        pass


#: The engines whose door requests were answered, by launch id: where a handle's binding and its caller are read.
#: An engine is put here by its first request (:func:`serve`) and taken out at its end (:func:`end_engine`).
_engines: Dict[str, Any] = {}

#: True while :func:`stop` closes the handles: a request then starts no new doors.
_stopping = False


def _started(hosted: bool) -> DoorsService:
    """
    The process's doors, started by the first door request, on the loop that request runs on (the server's).

    Nothing starts them ahead of time and nothing can be turned off: a server whose nodes never use a door never
    builds them. A request is decided on this loop, and every call that blocks (a database driver) runs on the
    service's worker pool, so the loop is never held by a database.

    Args:
        hosted: True on the hosted server: a door reaches a public PostgreSQL over ``verify-full`` TLS only.
    """
    global _sweeper
    with _active_lock:
        active = _active
        stopping = _stopping
    if active is not None:
        return active[0]
    # A request that arrives while the doors stop must not build new ones: nothing would close them
    if stopping:
        raise DoorRefusal('this server is stopping; its doors are closed')
    loop = asyncio.get_running_loop()
    _raise_open_files()
    service = DoorsService(engine_of=_engines.get, server_loop=loop)
    # Said once the doors exist, so a failure building them leaves nothing said (the hosted rule stays)
    door_backend.set_hosted(hosted)
    _sweeper = loop.create_task(service.sweep_forever())
    install(service, loop)
    return service


async def serve(
    task: Any, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None, *, hosted: bool = True
) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """
    Answer one door request of an engine: the data channel's entry (``doors.channel``).

    The engine is the one the request's connection belongs to, so it is known by the channel and proves nothing.

    Args:
        task: The ``TaskEngine`` the request came from; its ``engine_id`` is this launch's.
        command: The door command (``door.open``, ``db.read`` ...).
        arguments: Its arguments.
        data: Its binary payload.
        hosted: Whether this server is the hosted one (the stricter rule by default).

    Returns:
        The reply body and its binary payload. Never raises for a refusal or a failure: the body says it.
    """
    engine_id = str(task.engine_id)
    try:
        service = _started(hosted)
    except DoorRefusal as refusal:
        return _error('refused', str(refusal)), None
    _engines[engine_id] = task
    return await service.answer(EngineRef(engine_id), command, arguments, data)


async def stop() -> None:
    """Stop the doors, if they started: every handle closes, rolling back. Safe to call twice."""
    global _sweeper, _stopping
    with _active_lock:
        active = _active
        # From here until the handles are closed, no request starts the doors again (_started)
        _stopping = True
    install(None)
    _engines.clear()
    # Not said again: a connection opened after the stop takes the hosted rule (fails closed)
    door_backend.set_hosted(None)
    sweeper, _sweeper = _sweeper, None
    if sweeper is not None:
        sweeper.cancel()
    try:
        if active is not None:
            try:
                await active[0].aclose()
            except Exception as error:  # noqa: BLE001 - its type is logged; the stop goes on
                _log.warning('The doors did not close every handle at the stop: %s', type(error).__name__)
    finally:
        # Also when the close is cancelled: a later request in this process must be able to start the doors
        # again. The service that was closing is no longer installed, so the next start builds a new one
        with _active_lock:
            _stopping = False


def retire_target(target_key: str) -> bool:
    """
    A database was retired: its cached DSN is dropped at once and every handle open on it ends. Safe from any thread.

    Returns:
        True when the doors run in this process and the end was posted; False when they never started.
    """
    with _active_lock:
        active = _active
    return active[0].retire_door_target(target_key) if active is not None else False
