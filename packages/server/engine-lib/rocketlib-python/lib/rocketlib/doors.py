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
A node's two storage doors: ``self.state`` and ``self.files`` (plan 5.7).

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
caller's default team; ``@org`` the caller's org; ``@<team name>`` that team
of the caller's org when the caller is a member. In a run with no caller (a
listener, a scan): the rung it was started from (a person's run that person,
a team deployment that team, an org deployment the org); ``@team`` and
``@org`` that rung's where it has them, ``@me`` only on a person's.

Choosing a scope, the same on every door::

    self.state.get('memory_persistent.sessions')  # the default scope
    self.state.at('@team').get('anomaly_detector.cpu')  # the caller's team
    self.files.at('@org').read('reports/q3.txt')
    self.files.read('@org/reports/q3.txt')  # files: the path names it

``at(word)`` returns this binding's door for that scope (the same door each
time); ``at('')`` is the default door. A files path may begin with the word
instead, as client file paths begin with their root; a door bound with
``at()`` refuses a path that names a second one.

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

The transport is installed by the process hosting the engine (the data
server binds the per-run data channel with ``setNodeChannel``); outside the
task engine there is none and every request raises ``DoorError``.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Optional, Tuple, Union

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

# ==== The channel ============================================================


class DoorError(RuntimeError):
    """The server refused a state or files request, or this process has no channel to send it on."""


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


def _scope_word(scope: Optional[str]) -> str:
    """
    Check the scope word ``at()`` takes; the server resolves it (and refuses one this binding has not).

    Args:
        scope: ``@me``, ``@team``, ``@org`` or ``@<team name>``; None or ``''``
            for the default door.

    Returns:
        The word, ``''`` for the default door.

    Raises:
        DoorError: Not a single ``@`` word.
    """
    # Step 1: the default door
    if scope is None or scope == '':
        return ''

    # Step 2: one '@' word; an identity or a path is refused at the call that wrote it
    if not isinstance(scope, str) or not scope.startswith('@') or len(scope) < 2 or '/' in scope or '\\' in scope:
        raise DoorError(f'a scope is @me, @team, @org or @<team name>, got {scope!r}')
    return scope


# ==== self.state =============================================================


class NodeState:
    """
    ``self.state``: small JSON values that survive a call, in the scope the server resolves for the binding (plan 5.7).

    The key is the node's own, as given, in a pool every node of every
    pipeline reaching the same scope shares: name it ``<provider>.<key>``
    (``anomaly_detector.cpu``). Read-modify-write goes inside ``lock``::

        with self.state.lock(key):
            window = self.state.get(key) or []
            window.append(value)
            self.state.put(key, window[-100:])

    ``at('@team')`` (``@me``, ``@org``, ``@<team name>``) is this binding's
    door to another scope, with the same methods.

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
            scope: ``@me``, ``@team`` (the caller's default team), ``@org`` or
                ``@<team name>``; ``''`` or None for the default door. The
                server resolves it and refuses a scope the binding has not.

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


class NodeFiles:
    """
    ``self.files``: the ``.node-storage`` folder of the scope the server resolves for the binding (plan 5.7).

    Paths are relative to that folder; the server refuses ``..`` and every
    root, so nothing outside the folder is reachable, and the folder is shared
    by every node that reaches the scope (name files so they do not collide).
    The scope is the default one, or the word a door is bound to
    (``at('@team')``), or the word a path begins with (``'@team/x.txt'``),
    never two of them.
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
            scope: ``@me``, ``@team`` (the caller's default team), ``@org`` or
                ``@<team name>``; ``''`` or None for the default door. The
                server resolves it and refuses a scope the binding has not.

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
