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
The engine's side of the doors: how a node's database, vector and graph doors reach the server.

Everything here runs inside an engine:

- :func:`set_binding_source`, :func:`current_binding`, :func:`sent_binding`:
  the binding (the request's ``correlationId``) of the work current where a
  call is made.
- :class:`NodeGateway`: what the engine's data server installs with
  ``rocketlib.setNodeGateway``. Its :meth:`NodeGateway.door_request` sends a
  door operation over the engine's data channel, the connection the server
  already holds to this engine: no other connection is opened, and the
  server knows the engine by that connection, so nothing is presented to
  prove it.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional, Tuple

# ==== The binding ================================================================
#
# The binding of the work current where a call is made: the server-minted
# correlationId of the request current there, as the engine's billing sees it
# (the request tree the work is charged to). Work that belongs to no request
# (a node global being built, a listener's own loop, a scan) names the
# explicit none, NO_BINDING.

#: The binding part that names no request: engine-level work. A door's call
#: must name a part, so none is spelled explicitly; the engine's credential
#: fetch has no such constraint and LEAVES THE FIELD OUT instead.
NO_BINDING = '-'


def _no_binding() -> str:
    """The binding source with none installed: no request is ever current."""
    return ''


_binding_source: Callable[[], str] = _no_binding


def set_binding_source(source: Optional[Callable[[], str]]) -> None:
    """
    Install what names the binding of the work current on the calling thread or task.

    The engine's data server installs it (the binding of the request tree current there).

    Args:
        source: Returns the current binding's ``correlationId``, or ``''``; None removes it.
    """
    global _binding_source
    _binding_source = source if source is not None else _no_binding


def current_binding() -> str:
    """
    The binding of the work current on the calling thread or task: its ``correlationId``, or ``''`` for none.

    Returns:
        The binding; ``''`` when no request is current, no source is
        installed, or the source failed.
    """
    try:
        binding = _binding_source()
    except Exception:  # noqa: BLE001 - never fails a call over it: no binding is the strictest answer
        return ''
    return binding if isinstance(binding, str) else ''


def sent_binding() -> str:
    """
    The binding part a call names now: the current binding, or :data:`NO_BINDING`.

    Returns:
        The current binding's ``correlationId``, else ``-``.
    """
    return current_binding() or NO_BINDING


#: Seconds a door request waits for its reply: past a statement's longest
#: timeout (300 s), a provisioner call and a wait for the service's worker pool.
DOOR_REPLY_TIMEOUT = 900.0


def _door_exception(body: Any) -> Exception:
    """
    The rocketlib exception an error reply's class names (interface §2).

    Args:
        body: The reply body, ``{error: {class, kind?, message}}``.

    Returns:
        ``DoorRefused`` for ``refused`` (its ``kind`` set when the reply names
        one, ``handle_gone`` among them), ``DoorQueryError(message, kind)`` for
        ``query``, ``DoorMemoryError(message, kind)`` (a ``DoorQueryError``)
        for ``memory`` with a kind, ``DoorError`` for anything else. A
        ``memory`` refusal with no kind (a result whose unread pages the
        server could not hold: the operation itself ran) is ``DoorRefused``,
        as it always was: its sentence reaches the person as it is, and no
        kind's meaning (``busy``: nothing ran) is claimed for it.
    """
    from rocketlib.doors import DoorError, DoorMemoryError, DoorQueryError, DoorRefused

    # Step 1: the error, whatever shape the reply has
    error = body.get('error') if isinstance(body, Mapping) else None
    error = error if isinstance(error, Mapping) else {}
    message = str(error.get('message') or 'the doors service refused the request')
    kind = error.get('kind')

    # Step 2: the class; a memory refusal with a kind is a statement the server's memory held back
    if error.get('class') == 'memory' and isinstance(kind, str) and kind:
        return DoorMemoryError(message, kind)
    if error.get('class') in ('refused', 'memory'):
        refused = DoorRefused(message)
        if isinstance(kind, str) and kind:
            refused.kind = kind
        return refused
    if error.get('class') == 'query':
        return DoorQueryError(message, kind if isinstance(kind, str) and kind else 'query')
    return DoorError(message)


def _door_error(message: str) -> Exception:
    """A transport failure of the doors, as rocketlib's ``DoorError``."""
    from rocketlib.doors import DoorError

    return DoorError(message)


#: The data channel's command a door request travels in (``ai.modules.task.node_doors_channel``).
CHANNEL_COMMAND = 'gw'


def _error_body(body: Any) -> bool:
    """
    Whether a reply body is a door's error: ``{error: {class, ...}}`` and nothing else.

    Over the data channel a door's refusal comes back as a body, the channel
    having answered: the doors write an error as exactly this one member, and
    no door's success body is of that shape.
    """
    if not isinstance(body, Mapping) or set(body) != {'error'}:
        return False
    error = body['error']
    return isinstance(error, Mapping) and 'class' in error


class _ChannelLink:
    """
    The doors over this engine process's data channel: the link every door request takes.

    No connection of its own and no hello: the server knows the engine by the
    data channel the request arrives on. Safe from any thread: the channel
    carries each request by itself.
    """

    def exchange(
        self, command: str, arguments: Mapping[str, Any], data: Optional[bytes]
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One request and its reply over the data channel; an error reply raised as its rocketlib exception.

        Raises:
            DoorError: The channel is not there, dropped, timed out or refused the request (a payload over one chunk).
            DoorRefused: A refusal.
            DoorQueryError: The database's failure.
        """
        # Imported here: the data channel is the engine process's, and this module also loads where there is none
        from ai.modules.data.channel import ChannelError, ChannelUnavailable, task_channel

        request = {'command': command, 'arguments': dict(arguments)}
        try:
            reply = task_channel.request_sync(CHANNEL_COMMAND, request, data=data, timeout=DOOR_REPLY_TIMEOUT)
        except ChannelUnavailable as error:
            raise _door_error(f'{command}: the data channel to the server is not available ({error})') from None
        except ChannelError as error:
            raise _door_error(f'{command}: {error.message}') from None
        except ValueError as error:
            raise _door_error(f'{command}: {error}') from None
        body = reply.body
        if _error_body(body):
            raise _door_exception(body)
        return (body if isinstance(body, dict) else {}), reply.data


class NodeGateway:
    """
    What the engine's data server installs with ``rocketlib.setNodeGateway``: the way to the doors.

    Built once per engine process. A node's database, vector and graph doors
    send their operations through :meth:`door_request`, over the engine's data
    channel.
    """

    __slots__ = ('_doors',)

    def __init__(self) -> None:
        """A gateway over this process's data channel; it holds nothing of the engine's."""
        self._doors = _ChannelLink()

    def door_request(
        self, command: str, arguments: Mapping[str, Any], data: Optional[bytes] = None
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One door operation: what a node's database, vector and graph doors send.

        It travels over the engine's data channel (:class:`_ChannelLink`), as
        one request and one reply. Safe from any thread.

        Args:
            command: The command (``gw.open``, ``gw.db.execute`` ...).
            arguments: Its arguments (``correlationId``, ``handle`` ...).
            data: Its binary payload, or None.

        Returns:
            The reply body and its binary payload.

        Raises:
            DoorError: This process has no data channel, or the transport failed.
            DoorRefused: A refusal (scope, authorization, a limit, a gone
                handle: its ``kind`` is then ``handle_gone``).
            DoorQueryError: The database refused the operation, by ``kind``.
        """
        return self._doors.exchange(command, arguments, data)

    def __repr__(self) -> str:
        """The gateway holds nothing to show."""
        return 'NodeGateway()'
