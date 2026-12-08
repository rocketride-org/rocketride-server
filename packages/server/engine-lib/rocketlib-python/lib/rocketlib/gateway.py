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
A node's ``self.server``: what the process hosting the engine installs.

A node whose service declares ``credentials`` gets a server bound to the
value under ``credential`` in its config (it names the node, its control,
its type and scopes); every other node, and engine-level work, shares the one
unbound ``node_server``. A node reads its connection's fields with the
credential call and builds its own client in ``beginGlobal``.

The gateway is installed by the process hosting the engine (the data server
builds it from the task file's ``egress`` section and calls
``setNodeGateway``). An engine whose task file names none has none, and a
call that needs it raises ``GatewayError``.

The same gateway carries ``self.database``, ``self.vector`` and ``self.graph``
(``rocketlib.doors``) over the egress service's doors listener, with
``door_request``. With no gateway, or one whose task file names no doors
listener, every door call raises ``DoorError``.

The installation is the engine's: the first ``setNodeGateway`` call, made at
the engine's start before any node code is loaded, is the only one; every
later call is refused and logged. The gateway is held in a closure, never a
module attribute, and ``NodeServer`` reads it through a reader it captured
as it was defined, so rebinding a name in this module swaps or wraps
nothing.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Mapping, Optional, Protocol, Tuple

# ==== The gateway ============================================================


class GatewayError(RuntimeError):
    """This engine has no gateway installed, so ``self.server`` cannot answer."""


class NoConnectionError(GatewayError):
    """
    The node has no connection of its own: its service declares none, or its config selects a mode that uses none.

    A ``GatewayError``, so a node that catches that catches this too. A node whose mode the server
    and the node can read apart (a setting saved empty, which the server never decrypts) catches
    this one to say what to do instead.
    """


class NodeGatewayLike(Protocol):
    """What the hosting process installs: ``ai.egress.client.NodeGateway`` in the task engine."""

    def door_request(
        self, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        One door operation over the proxy's doors listener.

        The gateway holds one connection per engine process, presents the
        engine's token in ``gw.hello``, reads paged replies until the last
        and returns the whole body.

        Args:
            command: The doors command (``gw.open``, ``gw.close``, ``gw.db.read`` ...).
            arguments: Its arguments, the binding's ``correlationId`` among them.
            data: A binary payload, if any.

        Returns:
            ``(body, data)``: the reply body, every page of it, and its binary payload.

        Raises:
            DoorError: The transport failed, or the task file names no doors listener.
            DoorRefused: The server refused the request (scope, authorization, a limit).
            DoorQueryError: The database refused the statement; ``kind`` names how.
        """
        ...


def _hold_gateway() -> Tuple[
    Callable[..., None], Callable[[], NodeGatewayLike], Callable[..., None], Callable[[], None], Callable[[], bool]
]:
    """
    Hold the installed gateway where no module attribute reaches it (R389), and the calls that reach it.

    The gateway decides where every ``self.server`` client sends its
    traffic, and with it whose account and egress usage a request runs
    under, so it is the engine's: the process hosting the engine installs it
    once, at its start, before any node code is loaded, and nothing changes
    it after. It lives in this function's closure, not in a module
    attribute, so node code that rebinds a name in this module swaps or
    wraps nothing. Node code shares the process, so code that rewrites
    rocketlib itself (``NodeServer``'s methods, this closure's cell) is
    beyond what Python can refuse: node review is the boundary for that.

    Returns:
        ``(setNodeGateway, installed, test_gateway, seal, is_set)``.
    """
    lock = threading.Lock()
    held: Dict[str, Any] = {'set': False, 'gateway': None, 'sealed': False, 'warned': False}

    def setNodeGateway(gateway: Optional[NodeGatewayLike]) -> None:
        """
        Install what ``self.server`` builds clients with: the engine's one call (R389).

        Called once by the process that hosts the engine (the task's data
        server), at its start, with the gateway built from the task file's
        ``egress`` section, or None when the task file names no proxy. Every
        later call is refused and logged once: a gateway node code installed
        could send other nodes' traffic anywhere, and None after a gateway
        would cut every node off.

        Args:
            gateway: The gateway, or None for none.

        Raises:
            RuntimeError: The engine has installed its gateway (or none) already.
        """
        with lock:
            if not held['set']:
                held['set'], held['gateway'] = True, gateway
                return
            first = not held['warned']
            held['warned'] = True
        message = "setNodeGateway: the egress gateway is the engine's and is installed once, at its start; a later call is refused"
        if first:
            from .engine import warning

            warning(message)
        raise RuntimeError(message)

    def installed() -> NodeGatewayLike:
        """
        The installed gateway.

        Raises:
            GatewayError: This process has none.
        """
        gateway = held['gateway']
        if gateway is None:
            raise GatewayError(
                'this engine has no gateway: its task file names no egress section, so self.server cannot answer'
            )
        return gateway

    def test_gateway(gateway: Optional[NodeGatewayLike], *, unset: bool = False) -> None:
        """
        Tests' way in: install ``gateway`` whatever was installed, or (``unset``) return to nothing installed.

        Refused once the engine has started (``seal``): the node engine seals
        it first thing, so node code can never reach it.

        Args:
            gateway: The gateway, or None.
            unset: Forget any installation: the next ``setNodeGateway`` is the first.

        Raises:
            RuntimeError: The engine has started.
        """
        with lock:
            if held['sealed']:
                raise RuntimeError('the test gateway is for tests: this engine has started')
            held['set'], held['gateway'] = not unset, gateway

    def seal() -> None:
        """The engine has started: the tests' way in is closed for good."""
        with lock:
            held['sealed'] = True

    def is_set() -> bool:
        """Whether the engine has made its one call (a gateway, or none)."""
        return held['set']

    return setNodeGateway, installed, test_gateway, seal, is_set


# The engine's setter, the reader self.server uses, the tests' way in, and the engine's start
setNodeGateway, _installed, _test_gateway, _seal_test_gateway, _gateway_is_set = _hold_gateway()


def _door_request(
    command: str,
    arguments: Dict[str, Any],
    data: Optional[bytes] = None,
    _read: Callable[[], NodeGatewayLike] = _installed,
) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """
    Send one door operation through the installed gateway: what ``self.database``, ``self.vector`` and ``self.graph`` call.

    The gateway is read through the reader captured as this function was
    defined, as ``NodeServer._gateway`` reads it (R389): node code that
    rebinds ``rocketlib.gateway._installed`` reaches no door.

    Args:
        command: The doors command.
        arguments: Its arguments; the binding is already among them.
        data: A binary payload, if any.
        _read: The gateway's reader; the captured one unless a test hands in another.

    Returns:
        ``(body, data)`` as the gateway answered.

    Raises:
        DoorError: No gateway, a gateway without doors, or the transport failed.
        DoorRefused: The server refused the request.
        DoorQueryError: The database refused the statement.
    """
    # Imported here, not at the top: a module-level import would make DoorError a public name of this
    # module, which R389's surface test holds to its allow-list
    from .doors import DoorError

    # Step 1: the gateway's door_request; an engine without one has no doors
    try:
        gateway: Optional[NodeGatewayLike] = _read()
    except GatewayError:
        gateway = None
    request = getattr(gateway, 'door_request', None) if gateway is not None else None
    if not callable(request):
        raise DoorError(
            f'this engine has no doors: its task file names no egress service, so {command} cannot be sent; '
            'self.database, self.vector and self.graph work inside a task engine whose server opened a doors listener'
        )

    # Step 2: the request; the gateway raises the door errors itself, and anything else is the transport's
    try:
        return request(command, arguments, data)
    except DoorError:
        raise
    except Exception as e:
        raise DoorError(f'{command}: {e}') from None


# ==== self.server ============================================================


class NodeServer:
    """
    ``self.server``: the node's own credential's value, and the installed gateway.

    It holds nothing of the gateway and reads it at each call.
    """

    __slots__ = ('_account',)

    @staticmethod
    def _gateway(_read: Callable[[], NodeGatewayLike] = _installed) -> NodeGatewayLike:
        """
        The installed gateway, read through the reader this class captured as it was defined (R389).

        Captured, so node code that rebinds ``rocketlib.gateway._installed``
        reaches no ``self.server``; a reader handed in serves only that call.

        Raises:
            GatewayError: This process has none.
        """
        return _read()

    def __init__(self, account: Optional[Mapping[str, Any]] = None) -> None:
        """
        Args:
            account: The node's own credential's resolved value, or None for
                a node without one and for engine-level work.
        """
        self._account = account

    @property
    def account(self) -> Optional[Mapping[str, Any]]:
        """The node's own credential's resolved value; None when it has none."""
        return self._account


#: The one ``self.server`` of this process.
node_server = NodeServer()
