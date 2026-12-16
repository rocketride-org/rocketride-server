# =============================================================================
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
A node's storage doors: ``self.state`` and ``self.files`` (plan 5.7), and ``self.database``, ``self.vector`` and ``self.graph`` (R7).

The IGlobal holds caches, never state: the balancer sends one control's calls
to different replicas and the idle sweep forgets a control's globals, so
anything whose loss changes an answer (a rolling window, a session, a counter)
lives behind one of these doors instead.

Both are clients of the SERVER. A request carries the binding it is made from
(the server-minted ``correlationId`` of the request, which the instance froze
with its caller when the engine bound it), the scope word the door is bound to
(none for the default door) and the node's own key or path, and nothing else
about who is asking: the server finds the control and the caller of the
binding and decides from its own records whose rows and whose files those
are; a binding that has ended reaches nothing. No identity crosses the process
boundary in the request direction, so a node that rewrites what it believes
about its caller mislabels its own logs and reaches nobody else's data.

Whose data. A door reaches one SCOPE, resolved by the server, never across an
org boundary. In a request with a caller (a webhook, a chat, any request
source), on every rung: the default door is the CALLER's own; ``@team`` the
caller's default team; ``@org`` the caller's org; ``@<team name>`` and
``=team/<team id>`` that team of the caller's org when the caller is a member
(any team of the org for an org admin). In a run with no caller (a listener,
a scan, a schedule): the rung it was started from (a person's run that
person, a team deployment that team, an org deployment the org); ``@team``
and ``@org`` that rung's where it has them, ``@me`` only on a person's;
``=team/<team id>`` a team the person is a member of on a person's run
(checked live at each open), a team deployment's own team only, and no team
on an org deployment.

Choosing a scope, the same on every door::

    self.state.get('memory_persistent.sessions')  # the default scope
    self.state.team.get('anomaly_detector.cpu')  # the caller's team
    self.state.at('@team').get('anomaly_detector.cpu')  # the same door
    self.files.org.read('reports/q3.txt')
    self.files.read('@org/reports/q3.txt')  # files: the path names it
    self.database.scope('@Development').read('SELECT 1')

``at(word)`` (and ``scope(word)``, the same call) returns this binding's door
for that scope (the same door each time); ``at('')`` is the default door;
``team`` and ``org`` are ``at('@team')`` and ``at('@org')``. A files path may
begin with the word instead, as client file paths begin with their root; a
door bound with ``at()`` refuses a path that names a second one.

- ``NodeState``: small JSON values (``get``/``put``/``delete``/``incr``, and
  ``with state.lock(key):`` around a read-modify-write). The key is the
  node's own, as given: every node of every pipeline that reaches the scope
  shares ONE pool, so a key is named ``<provider>.<key>`` (the node lint
  checks it). Values are capped. Every value expires: with the control's idle
  policy unless a ``ttl`` says otherwise, and after 7 days at most, counted
  from its last write. One scope holds at most 64 keys at a time; a write
  that would add one more is refused, naming which key prefixes hold the
  most.
- ``NodeFiles``: the ``.node-storage`` folder at the root of the scope's file
  space (beside ``.projects`` and ``.agents``), shared by every node that
  reaches the scope, with the operations clients get from ``rrext_store``. A
  node reaches any path inside the folder and nothing outside it. The folder
  is created by the first write. ``get_url`` defaults to a short expiry.
  ``create_json`` adds an atomic create-if-absent: of racing first writers of
  one path, exactly one creates it.

- ``NodeDatabase``: SQL on the scope's own database (``execute``, ``read``,
  ``explain``, ``schema``, ``begin``/``commit``/``rollback``), ``$1..$n``
  placeholders on both dialects.
- ``NodeVector``: the scope's vector collections (``ensure``, ``upsert``,
  ``search``, ``keyword``, ``get``, ``render`` ...), in today's
  ``rocketride_vector`` layout.
- ``NodeGraph``: Cypher on the scope's graphs (Postgres with Apache AGE).

The transport is installed by the process hosting the engine. ``self.state``
and ``self.files`` ride the per-run data channel the data server binds with
``setNodeChannel``; ``self.database``, ``self.vector`` and ``self.graph`` ride
the egress proxy's doors listener, through the gateway the data server
installs with ``setNodeGateway``. Each of those three opens a handle on its
first operation (``gw.open``, which the server answers only after resolving
the scope and authorizing its target) and closes it with ``close()``, which
``endInstance`` calls for every one an instance built. Outside the task engine
there is no transport and every request raises ``DoorError``.
"""

from __future__ import annotations

import base64
import datetime as _dt
import re
import sys
import threading
import time
import uuid
from array import array
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Type, TypeVar, Union

# ==== Constants ==============================================================

#: Seconds ``NodeState.lock`` waits for a key another binding holds.
STATE_LOCK_TIMEOUT = 10.0

#: Seconds the server keeps a lock whose holder never released it (a crash).
STATE_LOCK_LEASE = 30.0

#: First and longest pause between two attempts at a held lock.
STATE_LOCK_BACKOFF = (0.02, 0.25)

#: Seconds a ``NodeFiles.get_url`` link lives when the node names no expiry.
FILES_URL_EXPIRES_IN = 300

#: Bytes a whole-file ``NodeFiles.read`` returns at most unless the node names
#: another limit (the account FileStore's own ``read`` default).
FILES_READ_MAX_SIZE = 100 * 1024 * 1024

#: The kind of the vector door's refusal of a render page whose object changed since the reader's first page.
DOCUMENT_CHANGED = 'document_changed'

#: How many times ``NodeVector.render`` reads an object, from its first page, before it gives up on one that
#: keeps changing while it is read.
RENDER_ATTEMPTS = 3

# ==== The channel ============================================================


class DoorError(RuntimeError):
    """A door request failed: the server refused it, its transport failed, this process has none, or a scope word is bad."""


class DoorRefused(DoorError):
    """
    The server refused a database, vector or graph request: its scope, its authorization, or a limit.

    ``args[0]`` is the server's sentence, which the node shows as it is.
    """


class DoorQueryError(DoorError):
    """
    The database refused a statement, or the statement's own bound refused it.

    ``kind`` carries R10's distinctions across the process boundary, so a
    caller can raise R10's own exceptions from it:

    - ``query``: the database's error (no statement, no bound values);
    - ``aborted``: a failed statement left the open transaction unrecoverable;
    - ``aborted_commit``: a commit of an aborted transaction, rolled back instead;
    - ``not_committed``: the transaction is gone and nothing of it was committed;
    - ``lost``: the transaction ended without its commit;
    - ``no_transaction``: a commit or rollback with no transaction open;
    - ``no_transaction_work``: a commit or rollback with no transaction open,
      where work of the last one may already be in the database;
    - ``generated_in_transaction``: a generated query while a transaction is open;
    - ``overflow``: a result over ``max_rows`` or 64 MiB, its unit rolled back;
    - ``timeout``: a statement over its timeout, its unit rolled back;
    - ``cursor_gone``: a database cursor that is no more (closed, read to its
      end, past its time bound, its handle gone, or failed while reading); the
      words say which;
    - ``busy``: the request waited its whole timeout for one of the doors'
      workers and never ran: nothing it asked for happened, and nothing about
      the handle or its transaction changed (a commit answered ``busy`` did
      not commit, and the transaction is still open).

    A refusal the server's memory for door results caused is its subclass
    ``DoorMemoryError``, with one of these same kinds.

    Attributes:
        kind: One of the kinds above.
    """

    def __init__(self, message: str, kind: str = 'query') -> None:
        """
        Name the failure.

        Args:
            message: The server's sentence.
            kind: One of the kinds in the class docstring.
        """
        super().__init__(message)
        self.kind = str(kind or 'query')

    def __reduce__(self) -> Tuple[Any, Tuple[str, str]]:
        """Pickle with the kind, which ``args`` alone does not carry."""
        return (type(self), (str(self.args[0]) if self.args else '', self.kind))


class DoorMemoryError(DoorQueryError):
    """
    The server's memory for door results held the statement back: temporary, so the same request may be asked again.

    A ``DoorQueryError``, so every ``except DoorQueryError`` and every branch
    on ``kind`` reads it as before; catch this class to tell "the server is
    busy with memory, ask again" from a statement the database refused. Its
    ``kind`` is exactly what it says of where the node stands:

    - ``busy``: nothing the node can see changed; ask again;
    - ``timeout``: the statement's rows had begun to arrive, and its unit was
      rolled back (nothing committed); or, for a commit already sent, whether
      the commit was applied is not known (the words say so);
    - ``aborted``: inside the node's transaction, which is now aborted: roll
      it back, then begin again;
    - ``cursor_gone``: a database cursor's next rows could not be taken, so
      the cursor was closed: open it again (it reads from the first row);
    - ``not_committed``: inside the node's transaction, which ended with it
      and committed nothing: the door's record of it ends; begin again.

    Its words name what held it: the server's memory, this pipeline's share
    of it, the organization's share, or the person's share; never a number,
    another organization or another person.

    Attributes:
        kind: One of the kinds above.
    """


#: ``(command, arguments, data) -> (body, data)``: one request over the data channel.
ChannelRequest = Callable[[str, Dict[str, Any], Optional[bytes]], Tuple[Dict[str, Any], Optional[bytes]]]

_channel: Optional[ChannelRequest] = None

#: The largest payload one request may carry; set with the channel.
_chunk = 1024 * 1024


def setNodeChannel(request: Optional[ChannelRequest], chunk: int = 1024 * 1024) -> None:
    """
    Install the transport ``self.state`` and ``self.files`` send over.

    Called once by the process that hosts the engine (the task's data server),
    with a blocking request over its data channel. None removes it.

    Args:
        request: ``(command, arguments, data) -> (body, data)``; raises on a
            refusal with the server's reason.
        chunk: The largest binary payload one request carries.
    """
    global _channel, _chunk
    _channel = request
    _chunk = max(1, int(chunk))


def _send(command: str, arguments: Dict[str, Any], data: Optional[bytes] = None) -> Tuple[Dict[str, Any], Any]:
    """
    Send one request and return the server's answer.

    Args:
        command: The channel command (``state.get``, ``fs_open``, ...).
        arguments: Its arguments; the binding is already among them.
        data: A binary payload of at most one chunk.

    Returns:
        ``(body, data)`` as the server answered.

    Raises:
        DoorError: No channel in this process, or the server refused.
    """
    channel = _channel
    if channel is None:
        raise DoorError(
            f'{command}: this process has no data channel; self.state and self.files work inside the task engine'
        )
    try:
        return channel(command, arguments, data)
    except DoorError:
        raise
    except Exception as e:
        raise DoorError(str(e)) from None


#: A door's binding: the ``correlationId`` itself, or what reads it at each request (an instance's door, built
#: before the engine binds the instance's caller, names the binding the engine binds later).
Binding = Union[str, Callable[[], str]]


def _binding_of(binding: Binding) -> str:
    """
    The ``correlationId`` a door's request carries now.

    Args:
        binding: The id, or what reads it.

    Returns:
        The id; ``''`` for none (engine-level work).
    """
    return str((binding() if callable(binding) else binding) or '')


#: The scope words a door takes, as a refusal names them.
_SCOPE_WORDS = '@me, @team, @org, @<team name> or =team/<team id>'


def _team_id_admitted(ident: str) -> bool:
    """
    Whether the server admits a team id: the id rule of ``ai.account.roots.check_id``, mirrored.

    ``check_id`` is the authority; rocketlib is the engine side and imports
    nothing of ``ai``, so the rule is repeated here and a test runs both on
    one corpus. An id is non-empty, starts with none of ``@``, ``=`` or ``.``
    (so ``.`` and ``..`` are refused too), and holds no ``/``, no ``\\`` and
    no character below U+0020 (NUL, tab and newline among them). Anything
    else, a space included, the server admits as an id, so the engine does.

    Args:
        ident: The id after ``=team/``.

    Returns:
        True when ``check_id`` would return the id.
    """
    if not ident or ident.startswith(('@', '=', '.')):
        return False
    return not any(c in '/\\' or ord(c) < 0x20 for c in ident)


def _scope_word(scope: Optional[str]) -> str:
    """
    Check the scope word ``at()`` takes; the server resolves it (and refuses one this binding has not).

    Only the word's shape is checked here, so a typo fails at the line that
    wrote it: one ``@`` word, or ``=team/<team id>`` (the kind in any case,
    one id with nothing after it, an id ``check_id`` admits, so the engine
    refuses exactly the ``=team/`` words the server refuses). Whether that
    team exists and this binding may reach it, the server decides.

    Args:
        scope: ``@me``, ``@team``, ``@org``, ``@<team name>`` or
            ``=team/<team id>``; None or ``''`` for the default door.

    Returns:
        The word as written, ``''`` for the default door.

    Raises:
        DoorError: Not a single ``@`` word and not ``=team/<team id>``: a
            path, another identity (``=user/``, ``=org/``, ``=control/``), or
            a team id that is missing, has anything after it, starts with
            ``@``, ``=`` or ``.``, or holds a control character.
    """
    # Step 1: the default door
    if scope is None or scope == '':
        return ''
    if not isinstance(scope, str):
        raise DoorError(f'a scope is {_SCOPE_WORDS}, got {scope!r}')

    # Step 2: an '=' word names a team by id, the one identity a scope word may name
    if scope.startswith('='):
        kind, _, ident = scope[1:].partition('/')
        if kind.casefold() in ('user', 'org', 'control'):
            raise DoorError(
                f'{scope!r} names an identity no door reaches by id (a person, an org or a control); the one id a '
                f"scope word names is a team's: {_SCOPE_WORDS}"
            )
        if kind.casefold() != 'team':
            raise DoorError(f'a scope is {_SCOPE_WORDS}, got {scope!r}')
        if scope.count('/') != 1 or not ident or '\\' in scope:
            raise DoorError(
                f'{scope!r} is not a scope word: a team id is =team/<team id>, one id with nothing after it'
            )
        if not _team_id_admitted(ident):
            raise DoorError(
                f'{scope!r} is not a scope word: a team id is =team/<team id>, an id that starts with none of '
                '@, = or . and holds no control character'
            )
        return scope

    # Step 3: one '@' word; a path is refused at the call that wrote it
    if not scope.startswith('@') or len(scope) < 2 or '/' in scope or '\\' in scope:
        raise DoorError(f'a scope is {_SCOPE_WORDS}, got {scope!r}')
    return scope


#: Any door: the scope accessors hand back a door of the class they are called on.
_Door = TypeVar('_Door', bound='_ScopeWords')


class _ScopeWords:
    """
    The scope accessors every door has beside its own ``at(word)``: ``team``, ``org`` and ``scope(word)``.

    Each is ``at()`` under another spelling, so each hands out the binding's
    one door for the word, the same object ``at()`` returns.
    """

    def at(self: _Door, scope: Optional[str]) -> _Door:  # pragma: no cover - every door defines its own
        """This binding's door to another scope; each door class defines it."""
        raise NotImplementedError

    @property
    def team(self: _Door) -> _Door:
        """This binding's door to the caller's default team: ``at('@team')``."""
        return self.at('@team')

    @property
    def org(self: _Door) -> _Door:
        """This binding's door to the caller's org: ``at('@org')``."""
        return self.at('@org')

    def scope(self: _Door, word: Optional[str]) -> _Door:
        """
        This binding's door to another scope: the same call as ``at(word)``.

        Args:
            word: ``@me``, ``@team``, ``@org``, ``@<team name>`` or
                ``=team/<team id>``; ``''`` or None for the default door.

        Returns:
            The door; the same one for the same word every time.

        Raises:
            DoorError: Not a scope word (checked before anything is sent).
        """
        return self.at(word)


# ==== self.state =============================================================


class NodeState(_ScopeWords):
    """
    ``self.state``: small JSON values that survive a call, in the scope the server resolves for the binding (plan 5.7).

    The key is the node's own, as given, in a pool every node of every
    pipeline reaching the same scope shares: name it ``<provider>.<key>``
    (``anomaly_detector.cpu``). Read-modify-write goes inside ``lock``::

        with self.state.lock(key):
            window = self.state.get(key) or []
            window.append(value)
            self.state.put(key, window[-100:])

    ``at('@team')`` (``@me``, ``@org``, ``@<team name>``,
    ``=team/<team id>``) is this binding's door to another scope, with the
    same methods; ``team``, ``org`` and ``scope(word)`` are the same door
    under other spellings.

    Every value expires, 7 days after its last write at most; ``put`` and
    ``incr`` restart the expiry, so a value still in use is kept by writing
    it. A scope holds at most 64 keys at a time: a write that would add
    another raises ``DoorError`` naming the key prefixes that hold the most,
    until a key is deleted or expires; a write to a key the scope already
    holds always fits.
    """

    def __init__(self, binding: Binding, *, scope: str = ''):
        """
        Bind the door to one binding and one scope word.

        Args:
            binding: The binding's ``correlationId`` from its frozen caller
                (empty for engine-level work, which the server answers only on
                an engine one control holds), or what reads it at each
                request: an instance's door may be built in the node's
                constructor, before the engine binds the caller.
            scope: The scope word this door is bound to (``''`` for the
                default scope); ``at()`` is how a node gets one.
        """
        # Step 1: the binding (read at each request) and the word every request of this door carries
        self._binding_source = binding
        self._scope = _scope_word(scope)

        # Step 2: per THREAD, key -> the token of the lease a ``lock`` block of
        # that thread holds: a write to a held key names it, and the server
        # refuses the write once that lease lapsed. Worker threads sharing the
        # door never see, use or clear each other's tokens
        self._local = threading.local()

        # Step 3: the binding's door per scope word, shared by all of them, so
        # at() hands out one door per word and a lock block's token reaches
        # the writes made through the same at() word inside it
        self._scoped: Dict[str, 'NodeState'] = {self._scope: self}

    @property
    def _binding(self) -> str:
        """The ``correlationId`` this door's requests carry now."""
        return _binding_of(self._binding_source)

    def at(self, scope: Optional[str]) -> 'NodeState':
        """
        This binding's door to another scope.

        Args:
            scope: ``@me``, ``@team`` (the caller's default team), ``@org``,
                ``@<team name>`` or ``=team/<team id>``; ``''`` or None for
                the default door. The server resolves it and refuses a scope
                the binding has not.

        Returns:
            The door; the same one for the same word every time.

        Raises:
            DoorError: Not a scope word.
        """
        # Step 1: the word, checked here so a typo fails at the line that wrote it
        word = _scope_word(scope)

        # Step 2: one door per word, sharing the binding's table
        door = self._scoped.get(word)
        if door is None:
            door = NodeState(self._binding_source, scope=word)
            door._scoped = self._scoped
            door = self._scoped.setdefault(word, door)
        return door

    def _held(self) -> Dict[str, str]:
        """This thread's lease tokens, by key."""
        held = getattr(self._local, 'held', None)
        if held is None:
            held = self._local.held = {}
        return held

    def _args(self, key: str, **extra: Any) -> Dict[str, Any]:
        """
        The arguments of one request: the binding, the scope word, the node's key, the rest.

        Raises:
            DoorError: The key is not a non-empty string.
        """
        # Step 1: a key the server can store
        if not isinstance(key, str) or not key:
            raise DoorError('a state key is a non-empty string')

        # Step 2: the binding and the key; the scope word only on a scoped door
        arguments: Dict[str, Any] = {'correlationId': self._binding, 'key': key, **extra}
        if self._scope:
            arguments['scope'] = self._scope
        return arguments

    def _write_args(self, key: str, **extra: Any) -> Dict[str, Any]:
        """The arguments of a write: a key this thread holds is fenced by its own lock's token."""
        arguments = self._args(key, **extra)
        token = self._held().get(key)
        if token is not None:
            arguments['token'] = token
        return arguments

    def get(self, key: str, default: Any = None) -> Any:
        """
        Return the value stored under ``key``.

        Args:
            key: The node's key.
            default: What an absent (or expired) key returns.

        Returns:
            A fresh copy of the stored JSON value, or ``default``.
        """
        body, _ = _send('state.get', self._args(key))
        return body.get('value') if body.get('found') else default

    def put(self, key: str, value: Any, ttl: Optional[float] = None) -> None:
        """
        Store a JSON value under ``key``.

        Args:
            key: The node's key.
            value: Any JSON value (capped by the server).
            ttl: Seconds until it expires, 7 days at most; None follows the
                control's idle policy, capped at 7 days.
        """
        _send('state.put', self._write_args(key, value=value, ttl=ttl))

    def delete(self, key: str) -> bool:
        """
        Remove ``key``.

        Returns:
            True when a value was there.
        """
        body, _ = _send('state.delete', self._write_args(key))
        return bool(body.get('deleted'))

    def incr(self, key: str, amount: int = 1, ttl: Optional[float] = None) -> int:
        """
        Add ``amount`` to the integer under ``key`` (an absent key counts from 0), atomically.

        Args:
            key: The node's key.
            amount: The increment (negative to decrement).
            ttl: Seconds until it expires, 7 days at most; None follows the
                control's idle policy, capped at 7 days.

        Returns:
            The new value.
        """
        body, _ = _send('state.incr', self._write_args(key, amount=int(amount), ttl=ttl))
        return int(body.get('value', 0))

    @contextmanager
    def lock(self, key: str, timeout: float = STATE_LOCK_TIMEOUT) -> Iterator[None]:
        """
        Hold ``key`` for a read-modify-write: every binding reaching this scope that locks it waits its turn.

        The server never blocks on a held lock (a waiting request would hold
        a channel slot the holder needs to release it); this side retries
        with backoff until ``timeout``. A holder that dies loses the lock
        after ``STATE_LOCK_LEASE`` seconds; ``put``/``delete``/``incr`` of the
        key made by this thread inside the block THROUGH THIS DOOR (the same
        ``at()`` word) are fenced by this block's own lease, so a holder that
        outlived it gets a ``DoorError`` instead of overwriting the next
        holder's work, even when that holder is another thread sharing the
        door. A write through another word is not fenced, even when both
        words name the same scope (``@team`` and that team's own name, or the
        default door and ``@me``): which scope a word reaches is the server's
        to resolve, so this side cannot tell the two keys are one. Lock and
        write through one door.

        Args:
            key: The node's key.
            timeout: Seconds to wait for a key another binding holds.

        Raises:
            DoorError: The key stayed held for ``timeout`` seconds.
        """
        deadline = time.monotonic() + timeout
        pause, longest = STATE_LOCK_BACKOFF
        token = None
        while token is None:
            body, _ = _send('state.lock', self._args(key, lease=STATE_LOCK_LEASE))
            if body.get('acquired'):
                token = body.get('token')
                break
            if time.monotonic() + pause > deadline:
                raise DoorError(f'state.lock: "{key}" is held by another binding; gave up after {timeout} seconds')
            time.sleep(pause)
            pause = min(pause * 2, longest)
        held = self._held()
        prior = held.get(key)
        held[key] = token
        try:
            yield
        finally:
            # Only this block's own token leaves, and an enclosing block of this
            # thread on the same key gets its own back (still fenced by it);
            # the release names this block's token
            if held.get(key) == token:
                if prior is None:
                    del held[key]
                else:
                    held[key] = prior
            _send('state.unlock', self._args(key, token=token))


# ==== self.files =============================================================


class NodeFiles(_ScopeWords):
    """
    ``self.files``: the ``.node-storage`` folder of the scope the server resolves for the binding (plan 5.7).

    Paths are relative to that folder; the server refuses ``..`` and every
    root, so nothing outside the folder is reachable, and the folder is shared
    by every node that reaches the scope (name files so they do not collide).
    The scope is the default one, or the word a door is bound to
    (``at('@team')``, ``team``, ``org``, ``scope(word)``), or the word a path
    begins with (``'@team/x.txt'``), never two of them.
    """

    def __init__(self, binding: Binding, *, scope: str = ''):
        """
        Bind the door to one binding and one scope word.

        Args:
            binding: The binding's ``correlationId`` from its frozen caller
                (empty for engine-level work, which the server answers only on
                an engine one control holds), or what reads it at each
                request: an instance's door may be built in the node's
                constructor, before the engine binds the caller.
            scope: The scope word this door is bound to (``''`` for the
                default scope); ``at()`` is how a node gets one.
        """
        # Step 1: the binding (read at each request) and the word every request of this door carries
        self._binding_source = binding
        self._scope = _scope_word(scope)

        # Step 2: the binding's door per scope word, shared by all of them
        self._scoped: Dict[str, 'NodeFiles'] = {self._scope: self}

    @property
    def _binding(self) -> str:
        """The ``correlationId`` this door's requests carry now."""
        return _binding_of(self._binding_source)

    def at(self, scope: Optional[str]) -> 'NodeFiles':
        """
        This binding's door to another scope's ``.node-storage``.

        Args:
            scope: ``@me``, ``@team`` (the caller's default team), ``@org``,
                ``@<team name>`` or ``=team/<team id>``; ``''`` or None for
                the default door. The server resolves it and refuses a scope
                the binding has not.

        Returns:
            The door; the same one for the same word every time.

        Raises:
            DoorError: Not a scope word.
        """
        # Step 1: the word, checked here so a typo fails at the line that wrote it
        word = _scope_word(scope)

        # Step 2: one door per word, sharing the binding's table
        door = self._scoped.get(word)
        if door is None:
            door = NodeFiles(self._binding_source, scope=word)
            door._scoped = self._scoped
            door = self._scoped.setdefault(word, door)
        return door

    def _call(self, command: str, data: Optional[bytes] = None, **arguments: Any) -> Tuple[Dict[str, Any], Any]:
        """One request carrying this door's binding, and its scope word on a scoped door."""
        # Step 1: the binding, and the word only where the door is bound to one
        request: Dict[str, Any] = {'correlationId': self._binding, **arguments}
        if self._scope:
            request['scope'] = self._scope

        # Step 2: the request
        return _send(command, request, data)

    # ---- Whole files -----------------------------------------------------

    def read(self, path: str, max_size: int = FILES_READ_MAX_SIZE) -> bytes:
        """
        Return a file's bytes.

        Args:
            path: The file inside the scope's .node-storage (it may begin with a scope word).
            max_size: Refuse a file larger than this many bytes (default
                ``FILES_READ_MAX_SIZE``); checked on the size the server
                reports and again on the bytes received, so a file that grows
                while it is read is refused too.

        Raises:
            DoorError: Missing, refused, or larger than ``max_size``.
        """
        body, _ = self._call('fs_open', path=path, mode='r')
        handle, size = body.get('handle'), int(body.get('size') or 0)
        try:
            if size > max_size:
                raise DoorError(f'{path} is {size} bytes, more than the {max_size} allowed')
            chunks, offset = [], 0
            while True:
                _, chunk = self._call('fs_read', handle=handle, offset=offset, length=_chunk)
                if not chunk:
                    break
                offset += len(chunk)
                if offset > max_size:
                    raise DoorError(f'{path} is more than the {max_size} bytes allowed')
                chunks.append(bytes(chunk))
            return b''.join(chunks)
        finally:
            self._call('fs_close', handle=handle, mode='r')

    def write(self, path: str, data: bytes) -> None:
        """
        Write a file, replacing it whole or not at all.

        The file is replaced only when every byte was sent: a write that fails
        partway (a chunk the server refused, the channel lost, the node
        interrupted) is discarded (``discard_write``), the file keeps its old
        content, and the failure is raised as it was.

        Args:
            path: The file inside the scope's .node-storage (it may begin with a scope word).
            data: Its bytes.
        """
        handle = self.open_write(path)
        try:
            view = memoryview(bytes(data))
            for start in range(0, len(view), _chunk):
                self.write_chunk(handle, view[start : start + _chunk].tobytes())
        except BaseException:
            # Partway: drop what was sent, never commit it. Best-effort, so the node's own failure is what is
            # raised; a discard that cannot reach the server is done by the binding's end, which discards too
            try:
                self.discard_write(handle)
            except Exception:  # noqa: S110
                pass
            raise
        self.close_write(handle)

    def put_json(self, path: str, value: Any) -> int:
        """
        Write a JSON document in one request.

        Returns:
            The bytes written.
        """
        body, _ = self._call('fs_put_json', path=path, value=value)
        return int(body.get('bytesWritten', 0))

    def create_json(self, path: str, value: Any) -> bool:
        """
        Create a JSON document only when no file is at ``path``, atomically, in one request.

        Of any number of concurrent calls for one path, from any pipeline of
        the scope on any replica, exactly one creates the document; the others
        leave it as it is. The server decides with its storage backend's own
        create-if-absent primitive, never a check followed by a write, so a
        value several first uses propose at once settles on one. A reader sees
        no document or the whole of it::

            if not self.files.create_json(path, {'id': proposed}):
                stored = self.files.get_json(path)['id']

        After False, read the document back for the value that stands: a
        request the server retried after its first attempt landed reports
        False for a document this call wrote.

        Returns:
            True when this call created the document; False when a file was already there.
        """
        # The server's answer names whether this request created the document
        body, _ = self._call('fs_create_json', path=path, value=value)
        return bool(body.get('created'))

    def get_json(self, path: str) -> Any:
        """Return a JSON document read in one request."""
        body, _ = self._call('fs_get_json', path=path)
        return body.get('value')

    # ---- Streaming writes --------------------------------------------------

    def open_write(self, path: str) -> str:
        """
        Open a file for writing in pieces.

        Returns:
            The handle ``write_chunk`` and ``close_write`` take.
        """
        body, _ = self._call('fs_open', path=path, mode='w')
        return str(body.get('handle'))

    def write_chunk(self, handle: str, data: bytes) -> int:
        """
        Append bytes to an open file.

        Returns:
            The bytes written.
        """
        written = 0
        view = memoryview(bytes(data))
        for start in range(0, len(view), _chunk) if len(view) else (0,):
            body, _ = self._call('fs_write', view[start : start + _chunk].tobytes(), handle=handle)
            written += int(body.get('bytesWritten', 0))
        return written

    def close_write(self, handle: str) -> None:
        """Commit and close a file opened with ``open_write``."""
        self._call('fs_close', handle=handle, mode='w')

    def discard_write(self, handle: str) -> None:
        """
        Close a file opened with ``open_write`` WITHOUT committing it: the file keeps its old content.

        For a streaming write whose source failed partway: what was written
        so far never reaches the file. A handle left open is discarded the
        same way when the call ends.
        """
        self._call('fs_discard', handle=handle)

    # ---- The tree ----------------------------------------------------------

    def delete(self, path: str) -> None:
        """Delete a file."""
        self._call('fs_delete', path=path)

    def list_dir(self, path: str = '') -> Dict[str, Any]:
        """
        List a folder.

        Returns:
            ``{'entries': [{'name', 'type', 'size', ...}], 'count'}``.
        """
        body, _ = self._call('fs_list_dir', path=path)
        return body

    def mkdir(self, path: str) -> None:
        """Create a folder."""
        self._call('fs_mkdir', path=path)

    def stat(self, path: str) -> Dict[str, Any]:
        """
        Describe a path.

        Returns:
            ``{'exists', 'type', 'size', ...}``; ``exists`` False for a missing path.
        """
        body, _ = self._call('fs_stat', path=path)
        return body

    def rename(self, old_path: str, new_path: str, overwrite: bool = False) -> None:
        """Move a file or folder; ``overwrite`` replaces an existing target."""
        self._call('fs_rename', old_path=old_path, new_path=new_path, overwrite=bool(overwrite))

    def get_url(self, path: str, expires_in: Optional[int] = None, download_name: Optional[str] = None) -> str:
        """
        Return a link that fetches the file without a session.

        Args:
            path: The file.
            expires_in: Seconds the link lives (default ``FILES_URL_EXPIRES_IN``).
            download_name: The file name a browser saves it as.
        """
        body, _ = self._call(
            'fs_geturl',
            path=path,
            expires_in=int(expires_in if expires_in is not None else FILES_URL_EXPIRES_IN),
            download_name=download_name,
        )
        return str(body.get('url') or '')


# ==== Values on the doors wire ===============================================

#: The tag each non-JSON value travels under, both ways (R7 interface §1.4).
_TAG_BYTES = '$bytes'
_TAG_DECIMAL = '$decimal'
_TAG_TS = '$ts'
_TAG_DATE = '$date'
_TAG_TIME = '$time'
_TAGS = frozenset((_TAG_BYTES, _TAG_DECIMAL, _TAG_TS, _TAG_DATE, _TAG_TIME))

#: The escape of a dict that would read as a tag (R7 interface §1.4): a dict whose one key is a tag,
#: or this escape itself, travels as ``{"$object": {...}}``, both ways, so data that looks like a tag stays data.
#: The server's ``ai.egress.doors.values`` writes and reads it the same way.
_ESCAPE = '$object'
_ESCAPED_KEYS = _TAGS | {_ESCAPE}


def _encode_value(value: Any) -> Any:
    """
    One value as the doors wire carries it: JSON, with ``bytes``, ``Decimal`` and the date and time types tagged.

    Args:
        value: A statement parameter, a graph parameter, or anything inside one.

    Returns:
        The value with every ``bytes`` (and ``bytearray``, ``memoryview``) as
        ``{"$bytes": b64}``, ``Decimal`` as ``{"$decimal": str}``,
        ``datetime`` as ``{"$ts": iso}``, ``date`` as ``{"$date": iso}`` and
        ``time`` as ``{"$time": iso}``, inside lists, tuples and dicts too;
        a dict whose one key is a tag (or ``$object``) inside
        ``{"$object": ...}``, so the server reads it as the dict, never as a
        tag; anything else as it is.
    """
    # Step 1: the tagged types; datetime before date, which it subclasses
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {_TAG_BYTES: base64.b64encode(bytes(value)).decode('ascii')}
    if isinstance(value, Decimal):
        return {_TAG_DECIMAL: str(value)}
    if isinstance(value, _dt.datetime):
        return {_TAG_TS: value.isoformat()}
    if isinstance(value, _dt.date):
        return {_TAG_DATE: value.isoformat()}
    if isinstance(value, _dt.time):
        return {_TAG_TIME: value.isoformat()}

    # Step 2: containers, recursively
    if isinstance(value, (list, tuple)):
        return [_encode_value(item) for item in value]
    if isinstance(value, dict):
        written = {key: _encode_value(item) for key, item in value.items()}
        if len(written) == 1 and next(iter(written)) in _ESCAPED_KEYS:
            return {_ESCAPE: written}
        return written
    return value


def _iso(text: str) -> str:
    """An ISO string with a trailing ``Z`` spelled ``+00:00``, which every ``fromisoformat`` reads."""
    return text[:-1] + '+00:00' if text.endswith('Z') else text


def _decode_value(value: Any) -> Any:
    """
    One value as the node gets it: the reverse of ``_encode_value``.

    Args:
        value: A row, a cell, or anything inside one, as the server answered it.

    Returns:
        The value with every tag turned back into its ``bytes``, ``Decimal``,
        ``datetime``, ``date`` or ``time``, inside lists and dicts too, and
        every ``{"$object": {...}}`` turned back into the dict it carries.
    """
    # Step 1: a tag is a one-key dict whose key is one of the tags and whose value is a string; the escape is a
    # one-key dict whose key is $object and whose value is a dict: that dict, data, its values read as values
    if isinstance(value, dict):
        if len(value) == 1:
            ((tag, text),) = value.items()
            if tag == _ESCAPE and isinstance(text, dict):
                return {key: _decode_value(item) for key, item in text.items()}
            if tag in _TAGS and isinstance(text, str):
                if tag == _TAG_BYTES:
                    return base64.b64decode(text)
                if tag == _TAG_DECIMAL:
                    return Decimal(text)
                if tag == _TAG_TS:
                    return _dt.datetime.fromisoformat(_iso(text))
                if tag == _TAG_DATE:
                    return _dt.date.fromisoformat(text)
                return _dt.time.fromisoformat(_iso(text))
        return {key: _decode_value(item) for key, item in value.items()}

    # Step 2: lists, recursively
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    return value


#: Whether this machine stores a float32 most significant byte last, as the wire does.
_LITTLE_ENDIAN = sys.byteorder == 'little'


def _pack_embedding(embedding: Iterable[float]) -> str:
    """
    An embedding as the wire carries it: base64 of its little-endian float32 values.

    Args:
        embedding: A list of floats, or anything iterable of floats (a numpy
            array is read through its ``tolist``).

    Returns:
        The base64 text.

    Raises:
        DoorError: A value that is no number.
    """
    # Step 1: a numpy array (or anything with tolist) as plain floats, without importing numpy
    tolist = getattr(embedding, 'tolist', None)
    values = tolist() if callable(tolist) else embedding

    # Step 2: float32, little-endian on the wire whatever this machine is
    try:
        packed = array('f', (float(value) for value in values))
    except (TypeError, ValueError) as e:
        raise DoorError(f'an embedding is a list of numbers: {e}') from None
    if not _LITTLE_ENDIAN:
        packed.byteswap()
    return base64.b64encode(packed.tobytes()).decode('ascii')


def _unpack_embedding(wire: Any) -> Any:
    """
    An embedding as the node gets it: a list of floats.

    Args:
        wire: The base64 text of little-endian float32 values; a list or
            None is returned as it is.

    Returns:
        The floats.
    """
    if not isinstance(wire, str):
        return wire
    values = array('f')
    values.frombytes(base64.b64decode(wire))
    if not _LITTLE_ENDIAN:
        values.byteswap()
    return values.tolist()


def _warning(text: str) -> None:
    """
    Give the pipeline a warning a door's reply carried, through rocketlib's ``warning()`` (the engine's log).

    Outside the task engine (no ``engLib``) it goes to Python's log instead.
    """
    try:
        from .engine import warning
    except ImportError:
        import logging

        logging.getLogger('rocketlib.doors').warning('%s', text)
        return
    warning(text)


def _rows(body: Any) -> List[Any]:
    """The rows of a reply that answers a list: ``{rows: [...]}``, or the list itself."""
    if isinstance(body, list):
        return body
    return list((body or {}).get('rows') or [])


# ==== The doors listener =====================================================


def _gateway_request(command: str, arguments: Dict[str, Any], data: Optional[bytes] = None) -> Tuple[Any, Any]:
    """
    Send one request over the installed gateway's doors listener.

    Args:
        command: The doors command (``gw.open``, ``gw.db.read``, ...).
        arguments: Its arguments; the binding is already among them.
        data: A binary payload, if any.

    Returns:
        ``(body, data)`` as the server answered, every page of it.

    Raises:
        DoorError: No gateway, or the transport failed.
        DoorRefused: The server refused the request.
        DoorQueryError: The database refused the statement.
    """
    # The gateway module imports DoorError from here, so it is imported at the call
    from .gateway import _door_request

    return _door_request(command, arguments, data)


#: The kind of a refusal naming a handle the listener no longer holds (idle, ended binding, engine end,
#: another binding's): set by the gateway on the ``DoorRefused`` it raises, never read from the wording.
HANDLE_GONE = 'handle_gone'


def _handle_gone(error: DoorError) -> bool:
    """
    Whether a refusal says the door's handle is gone on the server.

    Args:
        error: The failure of a request that named a handle.

    Returns:
        True for a ``DoorRefused`` whose ``kind`` is :data:`HANDLE_GONE`.
    """
    return isinstance(error, DoorRefused) and getattr(error, 'kind', None) == HANDLE_GONE


class _HandleDoor(_ScopeWords):
    """
    A door that works through a handle on the proxy's doors listener: the base of ``NodeDatabase``, ``NodeVector`` and ``NodeGraph``.

    The handle is opened on the door's first operation (``gw.open`` with the
    binding, the door's name and its scope word, which the server resolves
    and authorizes before anything reaches a target) and closed by
    ``close()``. Each request reads the binding when it is sent, as
    ``NodeState`` does. One lock per door serializes its operations, so one
    handle never carries two at once. A handle the server dropped (idle, or
    its binding ended) is reopened once and the operation retried, unless a
    transaction was open on it: then the refusal is raised, since what the
    transaction held is gone.
    """

    #: The door's name in ``gw.open``.
    _DOOR = ''

    #: The prefix of its operations' commands (``gw.db``, ``gw.vec``, ``gw.graph``).
    _PREFIX = ''

    def __init__(self, binding: Binding, *, scope: str = ''):
        """
        Bind the door to one binding and one scope word.

        Args:
            binding: The binding's ``correlationId`` from its frozen caller,
                or what reads it at each request: an instance's door may be
                built in the node's constructor, before the engine binds the
                caller.
            scope: The scope word this door is bound to (``''`` for the
                default scope); ``at()`` is how a node gets one.

        Raises:
            DoorError: Not a scope word.
        """
        # Step 1: the binding (read at each request) and the word gw.open carries
        self._binding_source = binding
        self._scope = _scope_word(scope)

        # Step 2: the handle, opened on the first operation; the lock serializes the door's operations
        self._lock = threading.RLock()
        self._handle: Optional[str] = None
        self._opened_for = ''
        self._dialect = ''

        # Step 2b: this door object's own name for its handles, the same on every gw.open it sends:
        # the listener keys a handle by it, so two door objects of one binding, door and scope never share one
        self._instance = uuid.uuid4().hex

        # Step 3: the binding's door per scope word, shared by all of them; it
        # is also the list of every door of this kind the binding built, which
        # endInstance closes
        self._scoped: Dict[str, Any] = {self._scope: self}

    @property
    def _binding(self) -> str:
        """The ``correlationId`` this door's requests carry now."""
        return _binding_of(self._binding_source)

    def at(self: _Door, scope: Optional[str]) -> _Door:
        """
        This binding's door to another scope.

        Args:
            scope: ``@me``, ``@team`` (the caller's default team), ``@org``,
                ``@<team name>`` or ``=team/<team id>``; ``''`` or None for
                the default door. The server resolves it when the door opens
                and refuses a scope the binding has not (``DoorRefused``).

        Returns:
            The door; the same one for the same word every time.

        Raises:
            DoorError: Not a scope word (checked before anything is sent).
        """
        # Step 1: the word, checked here so a typo fails at the line that wrote it
        word = _scope_word(scope)

        # Step 2: one door per word, sharing the binding's table
        door = self._scoped.get(word)
        if door is None:
            door = type(self)(self._binding_source, scope=word)
            door._scoped = self._scoped
            door = self._scoped.setdefault(word, door)
        return door

    # ---- The handle --------------------------------------------------------

    def _open(self) -> str:
        """
        The door's handle, opened now when it is not open. Called with the lock held.

        Returns:
            The handle.

        Raises:
            DoorError: No gateway, or the transport failed.
            DoorRefused: The server refused the scope or its target.
        """
        if self._handle is None:
            body, _ = _gateway_request(
                'gw.open',
                {'correlationId': self._binding, 'door': self._DOOR, 'scope': self._scope, 'instance': self._instance},
            )
            handle = (body or {}).get('handle')
            if not handle:
                raise DoorError(f'gw.open: the server answered no handle for the {self._DOOR} door')
            self._handle = str(handle)
            self._opened_for = self._binding
            self._dialect = str(body.get('dialect') or '')
        return self._handle

    def _transaction_open(self) -> bool:
        """Whether the door's record says a transaction is open on its handle; only the database door has one."""
        return False

    def _forget(self) -> None:
        """Drop the door's handle (and with it any transaction it held), so the next operation opens a new one."""
        self._handle = None

    def _call(self, op: str, **arguments: Any) -> Any:
        """
        One operation on the door's handle, opening it first when it is not open.

        Args:
            op: The operation (``execute``, ``search``, ``query`` ...); the
                command is the door's prefix and it.
            **arguments: Its arguments, camelCase, as the wire names them.

        Returns:
            The reply body, every page of it.

        Raises:
            DoorError: No gateway, or the transport failed.
            DoorRefused: The server refused the operation; a handle it no
                longer holds while a transaction was open on it.
            DoorQueryError: The database refused the statement.
        """
        command = f'{self._PREFIX}.{op}'
        with self._lock:
            # Step 1: a handle opened for an earlier binding of this instance (a pipe serves one binding
            # after another) ended with that binding on the server, and any transaction with it: forgotten,
            # so this binding opens its own and never inherits the old one's record
            if self._handle is not None and self._opened_for != self._binding:
                self._forget()

            # Step 2: the operation on the handle, opened now when it is not open
            try:
                return self._send(command, arguments)
            except DoorRefused as e:
                # Any other refusal is the operation's own
                if not _handle_gone(e):
                    raise

                # The handle is gone, and what a transaction on it held is gone
                # with it: only the node can decide what that means
                held = self._transaction_open()
                self._forget()
                if held:
                    raise

            # Step 3: the handle closed while nothing was open on it: a new one, once
            return self._send(command, arguments)

    def _send(self, command: str, arguments: Dict[str, Any]) -> Any:
        """One request on the door's handle, carrying the binding as it is now. Called with the lock held."""
        handle = self._open()
        body, _ = _gateway_request(command, {'correlationId': self._binding, 'handle': handle, **arguments})
        return body

    def close(self) -> None:
        """
        Close the door's handle; the server rolls back a transaction open on it.

        Idempotent, and never raises: a handle the server could not be told
        about is closed there by its idle sweep or the binding's end. The
        door stays usable; its next operation opens a new handle.
        """
        with self._lock:
            handle, opened_for = self._handle, self._opened_for
            self._forget()
            if handle is None:
                return
            try:
                _gateway_request('gw.close', {'correlationId': opened_for, 'handle': handle})
            except DoorError:
                pass

    def _close_every_scope(self) -> None:
        """Close this binding's door of this kind for every scope word it was taken for; never raises."""
        for door in list(self._scoped.values()):
            door.close()


def _transport_failure(error: DoorError) -> bool:
    """Whether a door failure is the transport's: no answer came (not the server's refusal, not the database's)."""
    return not isinstance(error, (DoorRefused, DoorQueryError))


class _TransactionDoor(_HandleDoor):
    """
    A handle door that holds a transaction across operations: the base of ``NodeDatabase`` and ``NodeVector``.

    The door keeps its own record of the transaction (``in_transaction``),
    set by ``begin`` and kept from each reply's ``inTransaction`` and each
    failure's kind:

    - ``aborted`` keeps it: the transaction is still open on the server and
      must be rolled back (R10);
    - ``aborted_commit``, ``not_committed``, ``lost``, ``no_transaction`` and
      ``no_transaction_work`` clear it, and so does any other failure of a
      ``commit`` or ``rollback`` that RAN (R10's ``finish`` lets the
      transaction go before it sends COMMIT or ROLLBACK, so the server ends it
      whatever they answer: a deferred constraint refused at COMMIT among it);
    - ``busy`` changes nothing, on any operation: the request
      waited out its turn and never ran, so a ``commit`` answered ``busy``
      committed nothing and the transaction is still open on the same handle;
    - a handle carried into another binding is forgotten with its record.

    A transport failure (no answer came) on ``begin``, or on any operation
    while the record says a transaction is open, closes the handle (the
    server rolls back an open transaction when it closes, or at the
    binding's end or the idle sweep if the close is lost too) and forgets it
    and its record: the next operation opens a fresh handle with
    no transaction, so the node's view and the server's agree. ``begin``
    then raises ``DoorError`` saying no transaction was opened; any other
    operation raises ``DoorQueryError`` of kind ``lost``.
    """

    #: The kinds after which no transaction is open on the handle any more.
    _ENDS_TRANSACTION = frozenset(('aborted_commit', 'not_committed', 'lost', 'no_transaction', 'no_transaction_work'))

    #: The operations that end the transaction on the server whatever they answer, once they RAN.
    _ENDING_OPS = frozenset(('commit', 'rollback'))

    #: The kinds of a request that never ran: no operation answered with one ends anything.
    #:
    #: Each kind of ``ai.egress.doors.backend.KINDS`` as a ``commit`` or ``rollback`` answer, and whether the
    #: transaction is still open on the server after it (R10's ``PipeConnection.finish`` lets the transaction go
    #: before it sends COMMIT or ROLLBACK, so whatever happens from there on, it is over):
    #:
    #: - ``aborted_commit``, ``not_committed``, ``lost``, ``no_transaction``, ``no_transaction_work``: ended (or
    #:   there was none);
    #: - ``query`` (the COMMIT itself refused, a deferred constraint) and ``timeout`` (the COMMIT or ROLLBACK past
    #:   its statement timeout): the statement ran, the transaction was let go first: ended;
    #: - ``busy``: the request waited out its turn and never reached the backend: NOT ended;
    #: - ``aborted``, ``generated_in_transaction``, ``overflow``, ``cursor_gone``: no commit or rollback answers
    #:   them; were one to, it ran, and the transaction was let go first: ended.
    #:
    #: On any other operation only ``_ENDS_TRANSACTION`` ends it (``aborted`` keeps it: roll it back).
    _NEVER_RAN = frozenset(('busy',))

    def __init__(self, binding: Binding, *, scope: str = ''):
        """
        Bind the door to one binding and one scope word.

        Args:
            binding: The binding's ``correlationId``, or what reads it at each request.
            scope: The scope word this door is bound to (``''`` for the default scope).

        Raises:
            DoorError: Not a scope word.
        """
        super().__init__(binding, scope=scope)
        self._in_transaction = False

    def _transaction_open(self) -> bool:
        """Whether ``begin`` opened a transaction no commit or rollback ended."""
        return self._in_transaction

    def _forget(self) -> None:
        """Drop the handle and the transaction it held."""
        super()._forget()
        self._in_transaction = False

    @property
    def in_transaction(self) -> bool:
        """Whether a transaction is open: the door's own record of ``begin``, ended by ``commit``, ``rollback`` or ``close``."""
        return self._in_transaction

    def _call(self, op: str, *, acts_as: Optional[Callable[[], Optional[str]]] = None, **arguments: Any) -> Any:
        """
        One operation, keeping the door's record of the transaction from the reply (``inTransaction``) or the failure.

        Args:
            op: The operation sent.
            acts_as: What reads the operation the server runs it as (``begin``, ``commit`` or ``rollback`` for an
                ``execute`` of a bare transaction statement), which the record follows; ``op`` when None or when it
                reads None. It is read after the request, when the handle's open has answered the dialect.
            **arguments: Its arguments, camelCase, as the wire names them.

        Raises:
            DoorError: The transport failed: for ``begin``, saying no transaction was opened.
            DoorRefused: The server refused the operation.
            DoorQueryError: The database refused it, by kind; ``lost`` when the
                transport failed while a transaction was open.
        """
        with self._lock:
            # Step 1: a handle of an earlier binding is forgotten with its record, before the record is read
            if self._handle is not None and self._opened_for != self._binding:
                self._forget()
            held = self._in_transaction
            try:
                body = super()._call(op, **arguments)
            except DoorQueryError as e:
                # Step 2: the database's answer: a commit or rollback that ran ends the transaction whatever it
                # answers; a request that never ran (busy) leaves the record and the handle exactly as they were
                effect = (acts_as and acts_as()) or op
                if e.kind not in self._NEVER_RAN and (effect in self._ENDING_OPS or e.kind in self._ENDS_TRANSACTION):
                    self._in_transaction = False
                raise
            except DoorError as e:
                # Step 3: no answer came: on begin, or with a transaction open, the handle goes
                effect = (acts_as and acts_as()) or op
                if not _transport_failure(e) or not (effect == 'begin' or held):
                    raise
                self.close()
                if effect == 'begin':
                    raise DoorError(
                        f'begin: no answer came from the doors listener ({e}). The door closed its handle, so the '
                        'server rolls back whatever the begin opened: no transaction is open. Begin again.'
                    ) from None
                applied = ' (the commit may have been applied)' if effect == 'commit' else ''
                raise DoorQueryError(
                    f'{effect}: no answer came from the doors listener ({e}) while a transaction was open. The door '
                    f'closed its handle, so the server rolls the transaction back if it is still open, but how it '
                    f'ended is not known{applied}. Check what is in the database before repeating its work, then '
                    'begin again.',
                    'lost',
                ) from None
            if isinstance(body, dict) and 'inTransaction' in body:
                self._in_transaction = bool(body['inTransaction'])
            return body

    def begin(self) -> None:
        """
        Open a transaction on the door's handle.

        Raises:
            DoorRefused: Past the open transactions a target may hold at once.
            DoorError: No answer came; no transaction is open (the handle was closed).
        """
        self._call('begin')

    def commit(self) -> None:
        """
        Commit the open transaction.

        Raises:
            DoorQueryError: No transaction open (``no_transaction``, or
                ``no_transaction_work`` when work of the last one may be in the
                database), or it was aborted and is rolled back instead
                (``aborted_commit``); ``lost`` when no answer came (it may
                have committed).
        """
        self._call('commit')

    def rollback(self) -> None:
        """
        Roll back the open transaction.

        Raises:
            DoorQueryError: No transaction open (``no_transaction``, or
                ``no_transaction_work`` when work of the last one may be in the
                database); ``lost`` when no answer came.
        """
        self._call('rollback')


# ==== self.database ==========================================================

#: The kind of a failure naming a database cursor that is no more.
CURSOR_GONE = 'cursor_gone'

#: What every fetch after one whose rows never arrived is told, after that fetch's failure.
_FETCH_LOST = (
    "This cursor's last fetch did not arrive ({error}), and the database may already have moved the cursor past "
    'its rows, which a cursor cannot go back to, so it is not read on: open the cursor again (it reads from the '
    'first row).'
)

#: What a fetch whose page could not be decoded here is told, and every fetch after it.
_PAGE_UNREAD = (
    "This cursor's last page arrived but could not be read here ({error}): its rows are lost, and the database has "
    'already moved the cursor past them, which a cursor cannot go back to, so it is not read on: open the cursor '
    'again (it reads from the first row).'
)


class DatabaseCursor:
    """
    A query's whole result, read page by page through the door's caps (``NodeDatabase.cursor``).

    One read-only transaction and one snapshot on the server from the open to
    the close, on a connection of its own (not the door's transaction). Each
    page is one ``cursor_fetch``, sent when the iteration asks for it::

        with self.database.cursor('SELECT id, body FROM notes') as pages:
            names = pages.columns
            for page in pages:
                for row in page:
                    ...

    It closes when it is read to its end, on ``close()``, when a ``with``
    block ends, and (best effort) when it is garbage-collected. A handle the
    server dropped under it is not reopened: the next page raises
    ``DoorQueryError`` with kind ``cursor_gone``.

    Attributes:
        columns: The result's columns.
    """

    def __init__(self, door: 'NodeDatabase', handle: str, cursor_id: str, columns: List[str], page_rows: int):
        """
        Hold an open cursor; built by ``NodeDatabase.cursor``.

        Args:
            door: The door it was opened through.
            handle: The door's handle when it opened; the cursor lives on that one alone.
            cursor_id: The server's id for it.
            columns: The result's columns.
            page_rows: The most rows one page holds.
        """
        self._door = door
        self._handle = handle
        self._id = cursor_id
        self.columns = list(columns)
        self._page_rows = page_rows
        # Ended: read to its end (the server closed it) or closed here
        self._ended = False
        # Why a failed fetch ended it, (class, words, kind): every later fetch is told so in the same class, never a
        # silent end of the result that would read as every row received, and a memory refusal stays a
        # DoorMemoryError, so a node that reopens on that class does so on any later fetch too
        self._gone: Optional[Tuple[Type[DoorQueryError], str, str]] = None

    def __iter__(self) -> 'DatabaseCursor':
        """The pages, read lazily."""
        return self

    def __next__(self) -> List[Any]:
        """
        The next page of rows, decoded as ``read`` decodes them.

        Raises:
            StopIteration: The result is read to its end, or the cursor was closed.
            DoorQueryError: ``cursor_gone`` (the server dropped it or its
                handle, or a fetch's rows never arrived), ``overflow`` (one row
                over the page's byte cap), ``cursor_gone`` too for a page this
                process could not decode; after a failed fetch, every later
                one raises its failure again, in the same class
                (``DoorMemoryError`` stays one), never a silent end.
        """
        if self._gone is not None:
            cls, words, kind = self._gone
            raise cls(words, kind)
        # A page cut short by the server's byte cap is never empty; an empty one is only the end
        while not self._ended:
            try:
                body = self._door._cursor_request(
                    'cursor_fetch', self._handle, cursorId=self._id, maxRows=self._page_rows
                )
            except DoorQueryError as e:
                # busy: the fetch waited out its turn and never ran, so the cursor is open as it was;
                # the server closed it on any other failure, and nothing is left to close here
                if e.kind != 'busy':
                    self._ended = True
                    self._gone = (type(e), str(e.args[0]) if e.args else '', e.kind)
                raise
            except DoorError as e:
                # The fetch's rows never arrived (the connection dropped, no answer in time): the server may have
                # moved the cursor past them, so it is closed there, at best effort, and never read on
                self._ended = True
                self._gone = (
                    DoorQueryError,
                    _FETCH_LOST.format(error=str(e.args[0]) if e.args else 'the request failed'),
                    CURSOR_GONE,
                )
                self._close_quietly()
                raise
            # The page is decoded before its done is taken: a page this process cannot read has lost
            # its rows, and the server has moved the cursor past them, so the cursor ends here, closed on the server
            # unless the page said it was the last, and every later fetch is told why: never readable again
            try:
                rows = _decode_value(_rows(body))
                done = bool(body.get('done')) if isinstance(body, dict) else False
            except Exception as e:
                self._ended = True
                # The error's class only: its text may quote a value of the page, which the words never carry
                self._gone = (DoorQueryError, _PAGE_UNREAD.format(error=type(e).__name__), CURSOR_GONE)
                if not (isinstance(body, dict) and body.get('done')):
                    self._close_quietly()
                cls, words, kind = self._gone
                raise cls(words, kind) from e
            if done:
                self._ended = True
            if rows:
                return rows
        raise StopIteration

    def _close_quietly(self) -> None:
        """Close the server's cursor after a failed fetch, at best effort (its time bound closes one never told)."""
        try:
            self._door._cursor_request('cursor_close', self._handle, cursorId=self._id)
        except DoorError:
            pass

    def close(self) -> None:
        """Close the cursor; idempotent, and never raises (the server's bound closes one it could not be told of)."""
        if self._ended:
            return
        self._ended = True
        try:
            self._door._cursor_request('cursor_close', self._handle, cursorId=self._id)
        except DoorError:
            pass

    def __enter__(self) -> 'DatabaseCursor':
        """The cursor itself; the block's end closes it."""
        return self

    def __exit__(self, *exc_info: Any) -> None:
        """Close the cursor."""
        self.close()

    def __del__(self) -> None:
        """Close an open cursor that is garbage-collected; best effort, never raises."""
        try:
            if not getattr(self, '_ended', True):
                self.close()
        except Exception:
            pass


#: Whitespace as the server's statement scanner reads it.
_SQL_SPACE = re.compile('[ \t\n\r\f\v]+')
#: A word of a statement: up to whitespace, a ``;`` or the start of a comment.
_SQL_WORD = re.compile('(?:[^ \t\n\r\f\v;/-]|/(?!\\*)|-(?!-))+')
#: The newline that ends a ``--`` comment on PostgreSQL (SQLite ends one at LF only).
_SQL_NEWLINE = re.compile('[\n\r]')
#: The next opening or closing mark inside a nesting block comment.
_SQL_COMMENT_MARK = re.compile('/\\*|\\*/')

#: The first words a transaction-control statement can start with.
_TRANSACTION_WORDS = frozenset(('begin', 'start', 'commit', 'end', 'rollback', 'abort'))

#: The words that end a transaction when a bare statement is one of them, by the operation it stands for.
_ENDING_WORDS = {'commit': 'commit', 'end': 'commit', 'rollback': 'rollback', 'abort': 'rollback'}


def transaction_statement(words: Sequence[str], count: int) -> Optional[Tuple[str, int]]:
    """
    The door operation a transaction-control statement stands for, and where its modes start.

    The one reading of these statements, the server's (``ai.common.database.statements.transaction_verb`` and
    ``begin_modes``, which run a statement sent through ``execute`` as the door's own operation) and the node's
    (:meth:`NodeDatabase.execute`, which keeps its record of the transaction by it): BEGIN or START TRANSACTION,
    with an optional WORK or TRANSACTION after BEGIN and with or without modes, is ``begin`` (SQLite's BEGIN
    IMMEDIATE, EXCLUSIVE or DEFERRED is not); a bare COMMIT, END, ROLLBACK or ABORT, with an optional WORK or
    TRANSACTION, is ``commit`` or ``rollback``, and any other form of them (ROLLBACK TO, AND CHAIN) is not.

    Args:
        words: The statement's first keywords, lower-cased, up to its first token that is no keyword (three are
            enough).
        count: How many tokens the statement has in all.

    Returns:
        ``(operation, at)``: ``at`` is the index of the first token after the operation's words, where a begin's
        modes start (``count`` for a bare statement); None for any other statement.
    """
    words = tuple(words[:3])
    if words[:2] == ('start', 'transaction'):
        return 'begin', 2
    operation = 'begin' if words[:1] == ('begin',) else _ENDING_WORDS.get(words[0]) if words else None
    if operation is None:
        return None
    at = 2 if words[1:2] in (('work',), ('transaction',)) else 1
    if operation == 'begin':
        return None if words[at : at + 1] in (('immediate',), ('exclusive',), ('deferred',)) else ('begin', at)
    return (operation, at) if at == count else None


def _skip_sql_gap(sql: str, i: int, nested: bool) -> int:
    """
    Skip whitespace and comments from ``i``, as the server's statement scanner does.

    Args:
        sql: The text.
        i: Where to start.
        nested: Whether block comments nest (PostgreSQL) or end at the first ``*/`` (SQLite).

    Returns:
        Where the next token starts (the text's length at its end); -1 when a block comment never closes.
    """
    n = len(sql)
    while i < n:
        if sql[i] in ' \t\n\r\f\v':
            i = _SQL_SPACE.match(sql, i).end()
        elif sql.startswith('--', i):
            # A -- comment runs to LF or CR on PostgreSQL, to LF only on SQLite (or to the text's end)
            if nested:
                newline = _SQL_NEWLINE.search(sql, i)
                i = newline.start() if newline is not None else n
            else:
                newline_at = sql.find('\n', i)
                i = newline_at if newline_at >= 0 else n
        elif sql.startswith('/*', i):
            if not nested:
                close = sql.find('*/', i + 2)
                if close < 0:
                    return -1
                i = close + 2
                continue
            # A nesting comment ends at the */ that brings its depth back to 0; each mark is searched for once
            depth, i = 1, i + 2
            while depth:
                mark = _SQL_COMMENT_MARK.search(sql, i)
                if mark is None:
                    return -1
                depth += 1 if mark.group() == '/*' else -1
                i = mark.end()
        else:
            break
    return i


def _transaction_statement(sql: str, dialect: str = '') -> Optional[str]:
    """
    The door operation the server runs a statement sent through ``execute`` as: ``begin``, ``commit`` or ``rollback``.

    One pass from the start of the text, its comments read as the dialect reads them: the first words, read by
    :func:`transaction_statement`, and for a commit or rollback, that nothing but comments and ``;`` follows them.
    A statement whose first word starts no transaction statement is answered at that word, without reading on.

    Args:
        sql: The statement.
        dialect: The scope's dialect; block comments nest on any but ``'sqlite'``.

    Returns:
        The operation, or None for any other statement.
    """
    if not isinstance(sql, str):
        return None
    nested = dialect != 'sqlite'
    n = len(sql)
    words: List[str] = []

    # Step 1: the first three words (all the reading needs), stopping at a first word no transaction starts with
    i = _skip_sql_gap(sql, 0, nested)
    while 0 <= i < n and len(words) < 3 and sql[i] != ';':
        word = _SQL_WORD.match(sql, i)
        words.append(word.group().lower())
        if words[0] not in _TRANSACTION_WORDS:
            return None
        i = _skip_sql_gap(sql, word.end(), nested)
    if i < 0:
        return None

    # Step 2: after fewer than three words, the statement must end: only ; and comments to the text's end (three
    # words already run past where any bare commit or rollback ends, and a begin's modes are the server's to read)
    while len(words) < 3 and 0 <= i < n:
        if sql[i] != ';':
            return None
        i = _skip_sql_gap(sql, i + 1, nested)
    if i < 0:
        return None
    found = transaction_statement(words, len(words))
    return found[0] if found is not None else None


class NodeDatabase(_TransactionDoor):
    """
    ``self.database``: SQL on the database of the scope the server resolves for the binding (R7).

    Placeholders are ``$1..$n`` on both dialects (the server rewrites them for
    SQLite). Parameters and rows carry ``bytes``, ``Decimal``, ``datetime``,
    ``date`` and ``time`` both ways::

        self.database.execute('INSERT INTO notes (id, body) VALUES ($1, $2)', [7, 'hi'])
        rows = self.database.read('SELECT body FROM notes WHERE id = $1', [7])['rows']

        self.database.begin()
        try:
            self.database.execute('UPDATE accounts SET n = n - 1 WHERE id = $1', [1])
            self.database.commit()
        except Exception:
            self.database.rollback()
            raise

    ``execute`` runs in the open transaction, or as a unit of its own,
    committed on success and rolled back on failure. ``read`` runs read-only,
    in a savepoint of the open transaction (seeing its writes) or a
    transaction of its own. ``team``, ``org``, ``at(word)`` and
    ``scope(word)`` are this binding's door to another scope's database.
    """

    _DOOR = 'database'
    _PREFIX = 'gw.db'

    @staticmethod
    def _result(body: Any) -> Dict[str, Any]:
        """A statement's reply as the node gets it: ``{columns, rows, affected_rows}``, the rows decoded."""
        body = body or {}
        return {
            'columns': list(body.get('columns') or []),
            'rows': _decode_value(list(body.get('rows') or [])),
            'affected_rows': int(body.get('affectedRows') or 0),
        }

    @staticmethod
    def _params(params: Optional[Iterable[Any]]) -> List[Any]:
        """A statement's parameters as the wire carries them, ``[]`` for none."""
        return [] if params is None else _encode_value(list(params))

    def dialect(self) -> str:
        """
        The scope's database dialect, opening the handle when it is not open.

        Returns:
            ``'postgresql'`` or ``'sqlite'``.
        """
        with self._lock:
            self._open()
            return self._dialect

    def begin(
        self,
        isolation: Optional[str] = None,
        read_only: Optional[bool] = None,
        deferrable: Optional[bool] = None,
    ) -> None:
        """
        Open a transaction on the door's handle, in the modes named.

        Args:
            isolation: ``'read committed'``, ``'repeatable read'`` or
                ``'serializable'`` (``'read uncommitted'`` runs as read
                committed on PostgreSQL); None: the database's default. SQLite
                takes any, and every SQLite transaction runs serializable.
            read_only: True for a READ ONLY transaction; None or False: read-write. Refused on SQLite.
            deferrable: True for DEFERRABLE (PostgreSQL acts on it only in a
                serializable read-only transaction). Refused on SQLite.

        Raises:
            DoorRefused: Past the open transactions a target may hold at once; a mode the database has not, or an
                argument of the wrong shape (nothing begun).
            DoorError: No answer came; no transaction is open (the handle was closed).
        """
        modes = {'isolation': isolation, 'readOnly': read_only, 'deferrable': deferrable}
        self._call('begin', **{name: value for name, value in modes.items() if value is not None})

    def execute(
        self,
        sql: str,
        params: Optional[List[Any]] = None,
        *,
        row_mode: str = 'object',
        max_rows: int = 25000,
        timeout: float = 300,
    ) -> Dict[str, Any]:
        """
        Run one statement: in the open transaction, or as a unit of its own.

        A statement starting with ``CREATE``, ``ALTER`` or ``DROP`` drops the
        server's schema cache. A bare ``BEGIN``, ``COMMIT`` or ``ROLLBACK`` (or
        ``START TRANSACTION``, ``END``, ``ABORT``) is the server's own begin,
        commit or rollback, and the door keeps its record of the transaction as
        for :meth:`begin`, :meth:`commit` and :meth:`rollback`.

        Args:
            sql: The statement, with ``$1..$n`` placeholders.
            params: Its values, in placeholder order.
            row_mode: ``'object'`` for rows as ``{column: value}``, ``'array'``
                for rows as lists.
            max_rows: The most rows the result may hold (25,000 at most).
            timeout: The statement's timeout in seconds (300 at most).

        Returns:
            ``{columns: [str], rows: [...], affected_rows: int}``.

        Raises:
            DoorRefused: The scope or its target was refused.
            DoorQueryError: The database refused the statement, or the result
                was over ``max_rows`` or 64 MiB (``overflow``) or the statement
                over its timeout (``timeout``); a unit of its own is rolled back.
        """
        body = self._call(
            'execute',
            acts_as=lambda: _transaction_statement(sql, self._dialect),
            sql=sql,
            params=self._params(params),
            rowMode=row_mode,
            maxRows=int(max_rows),
            timeout=timeout,
        )
        return self._result(body)

    def read(
        self,
        sql: str,
        params: Optional[List[Any]] = None,
        *,
        max_rows: int = 250,
        timeout: float = 30,
        generated: bool = False,
        row_mode: str = 'object',
    ) -> Dict[str, Any]:
        """
        Run one statement read-only, with a statement timeout.

        Inside an open transaction it runs in a savepoint and sees the
        transaction's writes.

        Args:
            sql: The statement, with ``$1..$n`` placeholders.
            params: Its values, in placeholder order.
            max_rows: The most rows the result may hold.
            timeout: The statement's timeout in seconds (300 at most).
            generated: The statement was generated (by a model): refused while
                a transaction is open.
            row_mode: ``'object'`` for rows as ``{column: value}``, ``'array'``
                for rows as lists.

        Returns:
            ``{columns: [str], rows: [...], affected_rows: int}``.

        Raises:
            DoorRefused: The scope or its target was refused.
            DoorQueryError: The database refused the statement; a generated
                one inside a transaction (``generated_in_transaction``); an
                overflow or a timeout.
        """
        body = self._call(
            'read',
            sql=sql,
            params=self._params(params),
            rowMode=row_mode,
            maxRows=int(max_rows),
            timeout=timeout,
            generated=bool(generated),
        )
        return self._result(body)

    def cursor(
        self,
        sql: str,
        params: Optional[List[Any]] = None,
        *,
        generated: bool = False,
        row_mode: str = 'object',
        timeout: float = 30,
        page_rows: int = 25000,
    ) -> DatabaseCursor:
        """
        Open a cursor that reads a query's whole result, page by page, through the door's caps.

        The query runs read-only in one transaction and one snapshot of its
        own, opened now, on a connection apart from the door's transaction
        (it does not see that transaction's uncommitted writes). Each page is
        one request, sent as the iteration reaches it; a page holds at most
        ``page_rows`` rows (25,000 at most) and stays under the reply's byte
        cap, the rows it could not carry starting the next page. The server
        closes a cursor 600 s after its open, and holds one per handle; an
        open cursor counts against the transactions its database may hold at
        once.

        Args:
            sql: The query, with ``$1..$n`` placeholders.
            params: Its values, in placeholder order.
            generated: The query was generated (by a model): refused while a
                transaction is open.
            row_mode: ``'object'`` for rows as ``{column: value}``, ``'array'``
                for rows as lists.
            timeout: The statement timeout of the open and of every page, in
                seconds (300 at most).
            page_rows: The most rows one page holds.

        Returns:
            The cursor: iterate it for pages (lists of rows); ``columns``
            names the result's columns.

        Raises:
            ValueError: ``page_rows`` is not a positive whole number.
            DoorRefused: The handle already holds a cursor, or the database
                its most transactions and cursors.
            DoorQueryError: The database refused the query, it returns no
                rows, or it is generated inside a transaction
                (``generated_in_transaction``).
        """
        if isinstance(page_rows, bool) or not isinstance(page_rows, int) or page_rows < 1:
            raise ValueError('page_rows must be a positive whole number')
        with self._lock:
            body = (
                self._call(
                    'cursor_open',
                    sql=sql,
                    params=self._params(params),
                    generated=bool(generated),
                    rowMode=row_mode,
                    timeout=timeout,
                )
                or {}
            )
            cursor_id = body.get('cursorId')
            if not cursor_id or self._handle is None:
                raise DoorError('cursor_open: the server answered no cursor')
            return DatabaseCursor(self, self._handle, str(cursor_id), list(body.get('columns') or []), page_rows)

    def _cursor_request(self, op: str, handle: str, **arguments: Any) -> Dict[str, Any]:
        """
        One request of a cursor, on the handle it was opened on and no other.

        A cursor's transaction lives on the server under that handle: a
        handle this door forgot or replaced (a new binding, a close), or one
        the server says is gone, takes the cursor with it, and no new handle
        is opened for it. The door's own record of the handle is left as it
        is, so its next operation meets the gone handle itself (and is told
        when a transaction went with it).

        Args:
            op: ``cursor_fetch`` or ``cursor_close``.
            handle: The cursor's handle.
            **arguments: The request's arguments.

        Returns:
            The reply body, every page of it.

        Raises:
            DoorQueryError: ``cursor_gone`` for its handle gone; the server's own failures as they come.
            DoorError: The transport failed.
        """
        with self._lock:
            if self._handle != handle or self._opened_for != self._binding:
                raise DoorQueryError(
                    "This cursor's handle is closed or was replaced, and the cursor with it. Open a new one.",
                    CURSOR_GONE,
                )
            try:
                body, _ = _gateway_request(
                    f'{self._PREFIX}.{op}', {'correlationId': self._binding, 'handle': handle, **arguments}
                )
            except DoorRefused as e:
                if not _handle_gone(e):
                    raise
                raise DoorQueryError(
                    "This cursor's handle is gone on the server, and the cursor with it. Open a new one.",
                    CURSOR_GONE,
                ) from None
            return body if isinstance(body, dict) else {}

    def explain(self, sql: str, *, generated: bool = False) -> Dict[str, Any]:
        """
        Check a statement without running it.

        Args:
            sql: The statement.
            generated: The statement was generated: refused while a
                transaction is open.

        Returns:
            ``{valid: bool, error: str | None}``.

        Raises:
            DoorQueryError: A generated statement inside a transaction (``generated_in_transaction``).
        """
        body = self._call('explain', sql=sql, generated=bool(generated)) or {}
        return {'valid': bool(body.get('valid')), 'error': body.get('error')}

    def schema(self, tables: Optional[List[str]] = None, *, refresh: bool = False) -> Dict[str, Any]:
        """
        Describe the scope's tables, from the server's cache (60 s) unless ``refresh``.

        Args:
            tables: The tables to describe; None for all.
            refresh: Drop the cache first.

        Returns:
            ``{tables: {name: [{name, type, nullable}]}, primary_key: {name: [column]},
            foreign_keys: {name: [{columns, referred_table, referred_columns}]}}``.
        """
        body = self._call('schema', tables=None if tables is None else list(tables), refresh=bool(refresh)) or {}
        return {
            'tables': dict(body.get('tables') or {}),
            'primary_key': dict(body.get('primary_key') or {}),
            'foreign_keys': dict(body.get('foreign_keys') or {}),
        }


# ==== self.vector ============================================================


def _object_ids(object_ids: Iterable[str]) -> List[str]:
    """
    A list of object ids as the wire carries it.

    Raises:
        DoorError: One string instead of a list of them.
    """
    if isinstance(object_ids, str):
        raise DoorError('object_ids is a list of object ids, not one string')
    return [str(object_id) for object_id in object_ids]


def _chunk_out(chunk: Dict[str, Any]) -> Dict[str, Any]:
    """A chunk as the wire carries it: its embedding packed."""
    chunk = dict(chunk)
    if chunk.get('embedding') is not None:
        chunk['embedding'] = _pack_embedding(chunk['embedding'])
    return chunk


def _chunk_in(chunk: Any) -> Any:
    """A chunk as the node gets it: its embedding a list of floats."""
    if isinstance(chunk, dict) and 'embedding' in chunk:
        chunk = dict(chunk)
        chunk['embedding'] = _unpack_embedding(chunk['embedding'])
    return chunk


class NodeVector(_TransactionDoor):
    """
    ``self.vector``: the vector collections of the scope the server resolves for the binding (R7).

    A chunk is ``{objectId, chunkId, content, embedding, parent, nodeId,
    permissionId, isTable, tableId}``; its embedding is a list of floats (a
    numpy array is taken on input). A ``filter`` is a ``DocFilter`` as JSON
    (its ``to_dict`` shape)::

        self.vector.ensure('docs', dims=384, model='minilm')
        self.vector.upsert('docs', chunks)
        hits = self.vector.search('docs', embedding, limit=5)

    The calls that return chunks (``search``, ``keyword``, ``get``) leave each
    chunk's embedding out unless ``with_embeddings=True`` asks for it:
    the reply's 64 MiB cap is spent on what the node reads.

    Every operation is a transaction of its own, unless ``begin`` opened one
    (an upsert sliced into several calls): then the operations run in it
    until ``commit`` or ``rollback``, with the database door's rules for its
    record (``in_transaction``) and a lost answer.

    ``team``, ``org``, ``at(word)`` and ``scope(word)`` are this binding's
    door to another scope's collections.
    """

    _DOOR = 'vector'
    _PREFIX = 'gw.vec'

    def ensure(
        self,
        collection: str,
        *,
        dims: int,
        metric: str = 'cosine',
        model: str = '',
        index: Optional[Dict[str, Any]] = None,
        keywords: bool = False,
    ) -> Dict[str, Any]:
        """
        Create a collection unless it exists.

        Args:
            collection: The collection.
            dims: The embeddings' dimensions.
            metric: The distance metric.
            model: The embedding model's name.
            index: The index's parameters, ``{m, ef_construction}``.
            keywords: Make a new collection with a keyword index, for ``hybrid`` (PostgreSQL only).

        Returns:
            ``{created, dims, metric, model}``.

        Raises:
            DoorRefused: The collection exists with other dims or another model, or without the keyword index
                ``keywords`` asks for.
        """
        return self._call(
            'ensure',
            collection=collection,
            dims=int(dims),
            metric=metric,
            model=model,
            index=index,
            keywords=bool(keywords),
        )

    def info(self, collection: str, *, count: bool = False) -> Dict[str, Any]:
        """
        Describe a collection.

        Args:
            collection: The collection.
            count: Also count its rows (``COUNT(*)``, the control row and
                soft-deleted rows included); the count costs a scan, so it is
                asked for, never sent by default.

        Returns:
            The body as the server answers it: ``{exists, dims, model, setupRows}``, and ``count`` when asked for.
        """
        return self._call('info', collection=collection, count=bool(count))

    def upsert(self, collection: str, chunks: List[Dict[str, Any]], *, model: Optional[str] = None) -> Dict[str, Any]:
        """
        Write chunks, replacing every chunk of each ``objectId`` they name (as ``addChunks`` does).

        Args:
            collection: The collection.
            chunks: The chunks, each with its embedding.
            model: The embedding model the chunks were encoded with; when given, the server
                refuses the write if the collection holds another model. Left out of the
                request when None, and nothing is checked.

        Returns:
            ``{written}``.
        """
        arguments: Dict[str, Any] = {'collection': collection, 'chunks': [_chunk_out(chunk) for chunk in chunks]}
        if model is not None:
            arguments['model'] = model
        return self._call('upsert', **arguments)

    def search(
        self,
        collection: str,
        embedding: Iterable[float],
        *,
        limit: int = 10,
        filter: Optional[Dict[str, Any]] = None,
        min_score: Optional[float] = None,
        ef_search: Optional[int] = None,
        metric: Optional[str] = None,
        exact_retry_below: Optional[float] = None,
        with_embeddings: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        The chunks nearest an embedding.

        Args:
            collection: The collection.
            embedding: The query embedding.
            limit: The most chunks returned; None for every one within the door's caps.
            filter: A ``DocFilter`` as JSON (``model_dump(mode='json')``, None values kept).
            min_score: The lowest score returned.
            ef_search: The index's search breadth.
            metric: ``cosine``, ``l2`` or ``inner_product`` for this call; None for the collection's own.
            exact_retry_below: When no chunk scores at or above it, the search is retried exactly,
                without the index (``rocketride_vector``'s retry); None for no retry.
            with_embeddings: Return each chunk's embedding too (left out by default).

        Returns:
            The chunks, each with its ``score``.
        """
        body = self._call(
            'search',
            collection=collection,
            embedding=_pack_embedding(embedding),
            limit=_limit(limit),
            filter=filter,
            minScore=min_score,
            efSearch=ef_search,
            metric=metric,
            exactRetryBelow=exact_retry_below,
            withEmbeddings=bool(with_embeddings),
        )
        return [_chunk_in(chunk) for chunk in _rows(body)]

    def hybrid(
        self,
        collection: str,
        text: str,
        embedding: Iterable[float],
        *,
        limit: Optional[int] = 10,
        filter: Optional[Dict[str, Any]] = None,
        min_score: Optional[float] = None,
        ef_search: Optional[int] = None,
        metric: Optional[str] = None,
        with_embeddings: bool = False,
        ranking: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        The chunks holding the text's words and the chunks nearest the embedding, ranked as one list.

        Each list is ranked, then the two are merged by rank. The collection
        must have been made with ``ensure(..., keywords=True)``.

        Args:
            collection: The collection.
            text: The words to match.
            embedding: The query embedding.
            limit: The most chunks returned; None for 10.
            filter: A ``DocFilter`` as JSON (``model_dump(mode='json')``, None values kept).
            min_score: The lowest similarity score of the nearest chunks (never under 0.20); a keyword match
                needs none.
            ef_search: The index's search breadth.
            metric: ``cosine``, ``l2`` or ``inner_product`` for this call; None for the collection's own.
            with_embeddings: Return each chunk's embedding too (left out by default).
            ranking: How the two lists are merged: ``standard`` (None) or ``catalog``, for short catalog
                entries (the door's ``HYBRID_RANKINGS``).

        Returns:
            The chunks, best first, each with its merged ``score``, its ``keywordRank`` and ``meaningRank``
            (None for a list that does not hold it), and its ``meaningScore``, the similarity score a ``search``
            gives it (None when the meaning list does not hold it).
        """
        body = self._call(
            'hybrid',
            collection=collection,
            text=text,
            embedding=_pack_embedding(embedding),
            limit=_limit(limit),
            filter=filter,
            minScore=min_score,
            efSearch=ef_search,
            metric=metric,
            withEmbeddings=bool(with_embeddings),
            ranking=ranking,
        )
        return [_chunk_in(chunk) for chunk in _rows(body)]

    def keyword(
        self,
        collection: str,
        text: str,
        *,
        limit: Optional[int] = 10,
        filter: Optional[Dict[str, Any]] = None,
        offset: Optional[int] = 0,
        with_embeddings: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        The chunks whose content matches a text.

        Args:
            collection: The collection.
            text: The words to match.
            limit: The most chunks returned; None for every one within the door's caps.
            filter: A ``DocFilter`` as JSON.
            offset: The matches skipped first, in a stable order (objectId, chunkId, id), so a match
                larger than one result is read in pages; None is 0.
            with_embeddings: Return each chunk's embedding too (left out by default).

        Returns:
            The chunks.
        """
        body = self._call(
            'keyword',
            collection=collection,
            text=text,
            limit=_limit(limit),
            filter=filter,
            offset=_offset(offset),
            withEmbeddings=bool(with_embeddings),
        )
        return [_chunk_in(chunk) for chunk in _rows(body)]

    def get(
        self,
        collection: str,
        *,
        filter: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = 100,
        offset: Optional[int] = 0,
        with_embeddings: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        The chunks a filter selects, a page at a time.

        Args:
            collection: The collection.
            filter: A ``DocFilter`` as JSON; None for every chunk.
            limit: The most chunks returned.
            offset: The chunks skipped first; None is 0, as ``rocketride_vector`` took it.
            with_embeddings: Return each chunk's embedding too (left out by default).

        Returns:
            The chunks.
        """
        body = self._call(
            'get',
            collection=collection,
            filter=filter,
            limit=_limit(limit),
            offset=_offset(offset),
            withEmbeddings=bool(with_embeddings),
        )
        return [_chunk_in(chunk) for chunk in _rows(body)]

    def delete(self, collection: str, object_ids: List[str]) -> Dict[str, Any]:
        """
        Remove every chunk of the objects named.

        Returns:
            ``{deleted}``.
        """
        return self._call('delete', collection=collection, objectIds=_object_ids(object_ids))

    def set_deleted(self, collection: str, object_ids: List[str], deleted: bool) -> Dict[str, Any]:
        """
        Mark the objects named deleted, or not.

        Returns:
            ``{updated}``.
        """
        return self._call(
            'set_deleted', collection=collection, objectIds=_object_ids(object_ids), deleted=bool(deleted)
        )

    def list(
        self,
        collection: str,
        *,
        parent: Optional[str] = None,
        deleted: bool = False,
        offset: Optional[int] = 0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """
        The collection's objects, a page at a time.

        Args:
            collection: The collection.
            parent: Only the objects under this parent; None for all.
            deleted: List the objects marked deleted instead.
            offset: The objects skipped first; None is 0.
            limit: The most objects returned.

        Returns:
            ``{items: [{objectId, parent, chunks}], total}``.
        """
        return self._call(
            'list',
            collection=collection,
            parent=parent,
            deleted=bool(deleted),
            offset=_offset(offset),
            limit=int(limit),
        )

    def paths(
        self, collection: str, *, parent: Optional[str] = None, offset: Optional[int] = 0, limit: int = 1000
    ) -> Dict[str, Any]:
        """
        One object per parent path, a page at a time.

        Args:
            collection: The collection.
            parent: Only the paths under this parent; None for all.
            offset: The paths skipped first; None is 0.
            limit: The most paths returned.

        Returns:
            ``{parent: objectId}`` (a null parent keyed ``''``): the server's ``paths`` map itself,
            never the reply around it.
        """
        body = self._call('paths', collection=collection, parent=parent, offset=_offset(offset), limit=int(limit))
        return dict((body or {}).get('paths') or {})

    def render(self, collection: str, object_id: str) -> str:
        """
        An object's content, as ``rocketride_vector`` rendered it.

        Args:
            collection: The collection.
            object_id: The object.

        Returns:
            Its content: its chunks' content in chunk order, as one text.

        Raises:
            DoorRefused: The object changed while it was being read, on each of
                :data:`RENDER_ATTEMPTS` reads (``kind`` :data:`DOCUMENT_CHANGED`);
                or the server refused the read.
        """
        # A long object comes in pages, each its own read: one that changed between two pages is read again from
        # the first, so its text is never the start of one version joined to the end of another
        for _ in range(RENDER_ATTEMPTS):
            try:
                return self._render_pages(collection, object_id)
            except DoorRefused as e:
                if getattr(e, 'kind', None) != DOCUMENT_CHANGED:
                    raise
        refused = DoorRefused(
            f'render: the object {object_id!r} of the collection {collection!r} changed while it was being read, '
            f'{RENDER_ATTEMPTS} times; read it again later'
        )
        refused.kind = DOCUMENT_CHANGED
        raise refused

    def _render_pages(self, collection: str, object_id: str) -> str:
        """
        Every page of an object, from its first: the first asked with no version, each later one with the first's.

        Raises:
            DoorRefused: A later page's object is no longer of the first page's
                version (``kind`` :data:`DOCUMENT_CHANGED`), or any other refusal.
        """
        # The text comes in pages counted in characters, which never split one (a byte offset could fall
        # inside a multi-byte character): read every page, as the node's render read the whole object
        parts: List[str] = []
        offset: Optional[int] = 0
        # The first page's version; a server that answers none (an older one) is read as before, with none
        version: Optional[str] = None
        while offset is not None:
            arguments: Dict[str, Any] = {'collection': collection, 'objectId': object_id, 'offset': offset}
            if version is not None:
                arguments['version'] = version
            body = self._call('render', **arguments) or {}
            if offset == 0:
                answered = body.get('version')
                version = answered if isinstance(answered, str) else None
            parts.append(str(body.get('text') or ''))
            following = body.get('next')
            if following is not None and (not isinstance(following, int) or following <= offset):
                raise DoorError('render: the server answered a page that does not move forward')
            offset = following
        return ''.join(parts)

    def drop(self, collection: str) -> None:
        """Remove a collection and every chunk in it."""
        self._call('drop', collection=collection)


def _limit(limit: Optional[int]) -> Optional[int]:
    """A vector call's limit on the wire: None for every row within the door's caps, as rocketride_vector took it."""
    return None if limit is None else int(limit)


def _offset(offset: Optional[int]) -> int:
    """A vector call's offset on the wire: None is 0, as rocketride_vector took it."""
    return 0 if offset is None else int(offset)


# ==== self.graph =============================================================


class NodeGraph(_HandleDoor):
    """
    ``self.graph``: Cypher on the graphs of the scope the server resolves for the binding (R7).

    Each ``query`` is one transaction; there is no ``begin``. Parameters and
    rows carry the same values as the database door's. On a server without
    Postgres and Apache AGE every call raises ``DoorRefused``::

        self.graph.ensure('rocketride')
        rows = self.graph.query('MATCH (n:Doc {id: $id}) RETURN n', {'id': 7})['rows']

    ``team``, ``org``, ``at(word)`` and ``scope(word)`` are this binding's
    door to another scope's graphs.

    A reply may carry ``warnings`` (the database's AGE version has no Cypher
    rules of its own): each is given to the pipeline through rocketlib's
    ``warning()``, once per door, as ``rocketride_graph`` gave it.
    """

    _DOOR = 'graph'
    _PREFIX = 'gw.graph'

    def __init__(self, binding: Binding, *, scope: str = ''):
        """
        Bind the door to one binding and one scope word.

        Args:
            binding: The binding's ``correlationId``, or what reads it at each request.
            scope: The scope word this door is bound to (``''`` for the default scope).

        Raises:
            DoorError: Not a scope word.
        """
        super().__init__(binding, scope=scope)
        # The warnings this door has given the pipeline already
        self._warned: set = set()

    def _call(self, op: str, **arguments: Any) -> Any:
        """One operation; the reply's ``warnings`` go to the pipeline, each once per door."""
        with self._lock:
            body = super()._call(op, **arguments)
            warnings = body.get('warnings') if isinstance(body, dict) else None
            for text in warnings if isinstance(warnings, list) else []:
                text = str(text)
                if text not in self._warned:
                    self._warned.add(text)
                    _warning(text)
            return body

    def graphs(self) -> List[str]:
        """The scope's graphs, by name (the reply's ``graphs``)."""
        body = self._call('graphs')
        return [str(name) for name in ((body or {}).get('graphs') or [])]

    def ensure(self, graph: str) -> Dict[str, Any]:
        """
        Create a graph unless it exists.

        Returns:
            ``{created}``.
        """
        return self._call('ensure', graph=graph)

    def query(
        self,
        cypher: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        graph: str = 'rocketride',
        read_only: bool = True,
        max_rows: int = 1000,
        timeout: float = 30,
    ) -> Dict[str, Any]:
        """
        Run one Cypher query, in a transaction of its own.

        Args:
            cypher: The query, with ``$name`` parameters.
            params: Its values, by name.
            graph: The graph.
            read_only: Refuse a query that writes.
            max_rows: The most rows the result may hold: a read is cut there,
                a write over it fails before its commit.
            timeout: The query's timeout in seconds.

        Returns:
            ``{columns, rows, more}``, the rows decoded; ``more`` is true when
            a read was cut at ``max_rows``.

        Raises:
            DoorRefused: No graph door on this server, or the scope was refused.
            DoorQueryError: The database refused the query, or its bound did.
        """
        body = (
            self._call(
                'query',
                cypher=cypher,
                params=_encode_value(dict(params or {})),
                graph=graph,
                readOnly=bool(read_only),
                maxRows=int(max_rows),
                timeout=timeout,
            )
            or {}
        )
        return {
            'columns': list(body.get('columns') or []),
            'rows': _decode_value(list(body.get('rows') or [])),
            'more': bool(body.get('more')),
        }

    def explain(self, cypher: str, *, graph: str = 'rocketride') -> Dict[str, Any]:
        """
        Check a query without running it.

        Returns:
            ``{valid, error}``.
        """
        body = self._call('explain', cypher=cypher, graph=graph) or {}
        return {'valid': bool(body.get('valid')), 'error': body.get('error')}

    def schema(self, graph: str = 'rocketride', *, refresh: bool = False) -> Dict[str, Any]:
        """
        Describe a graph's labels and their property types.

        Returns:
            ``{nodes, edges}``: ``nodes`` maps a vertex label to its sampled ``[property, type]`` pairs, and
            ``edges`` lists ``{type, start, end}``, one sampled edge per edge label. A schema the door had to cut
            says so, as a cut query does: ``more`` is true, with ``propertyCounts`` (a cut label's full number of
            properties) and ``labelCounts`` (the graph's full number of vertex labels as ``nodes`` and of edge
            labels as ``edges``, each only for the kind that was cut) beside it. None of the three is there when
            nothing was cut, so a schema without ``more`` is whole.
        """
        return self._call('schema', graph=graph, refresh=bool(refresh))

    def info(self) -> Dict[str, Any]:
        """
        The graph engine.

        Returns:
            ``{engine: 'age', version}``.
        """
        return self._call('info')
