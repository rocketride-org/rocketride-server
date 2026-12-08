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
A node's way out of its engine: ``self.server`` (egress proxy plan §5).

Every request a node sends outside its engine goes through the egress proxy in
the server that launched the engine, and no credential ever enters the engine.
A node whose service declares ``credentials`` gets, under ``credential`` in its
config, a value the server resolved from the keyring row chosen for its caller
(``{node, control, url, host, port, user, verify, scopes}``). ``self.server``
on its IGlobal and its instances is bound to that value, and builds clients
aimed at the proxy, which writes the real key in on the way out. Nothing on
``self.server`` makes a round trip::

    # beginGlobal: one client per control, kept for the control's life
    cred = self.server.credential()
    self.client = OpenAI(
        base_url=cred.url,
        api_key='rr-egress',  # a placeholder: the proxy writes the real key in
        http_client=self.server.http(self.server.account),
    )

    # a database node's own connection, through the proxy's login lane: the
    # engine's token is the password of each connection as it opens, and
    # each connection names the binding of the request it opens in
    engine = self.server.db_engine('sales', poolclass=NullPool)
    conn = self.server.db_connect(psycopg2.connect, 'sales')

    # open egress: no account, platform hosts only
    with self.server.http() as client:
        client.get('https://pypi.org/simple/requests/')

Hand the SDK the client ``http`` returns rather than copying the label or the
engine's token into a variable, a header of your own or a log line: the
client's hook adds both to each request, with the binding of the request it
is made in. A client built without the hooks (an engine from the bare
``db_url()``, ``credential().headers()`` given to an SDK as static headers)
is unhooked: it names no binding part, and the proxy may refuse it on a
shared engine (``ai.egress.task_identity.UNHOOKED_REFUSED``).

The transport is installed by the process hosting the engine (the data server
builds it from the task file's ``egress`` section and calls
``setNodeGateway``); rocketlib only calls the seven methods of the object it is
given. An engine whose task file names no proxy has none, and every
``self.server`` call raises ``GatewayError``.

The same gateway carries ``self.database``, ``self.vector`` and ``self.graph``
(``rocketlib.doors``) over the proxy's doors listener, with ``door_request``.
With no gateway, or one whose task file names no doors listener, every door
call raises ``DoorError``.

The installation is the engine's (R389): the first ``setNodeGateway`` call,
made at the engine's start before any node code is loaded, is the only one;
every later call is refused and logged. The gateway is held in a closure,
never a module attribute, and ``NodeServer`` reads it through a reader it
captured as it was defined, so rebinding a name in this module swaps or
wraps nothing. Code that rewrites rocketlib itself (``NodeServer``'s methods,
the closure's cell) is the in-process limit: node review is the boundary.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Protocol, Tuple

# ==== The gateway ============================================================


class GatewayError(RuntimeError):
    """This engine has no egress proxy, so ``self.server`` has nothing to build clients from."""


class NoConnectionError(GatewayError):
    """
    The node has no connection of its own: its service declares none, or its config selects a mode that uses none.

    A ``GatewayError``, so a node that catches that catches this too. A node whose mode the server
    and the node can read apart (a setting saved empty, which the server never decrypts) catches
    this one to say what to do instead.
    """


class NodeGatewayLike(Protocol):
    """What the hosting process installs: ``ai.egress.client.NodeGateway`` in the task engine."""

    def credential(self, account: Mapping[str, Any], scopes: Iterable[str] = ()) -> Any:
        """An account's proxy URL and label."""
        ...

    def db_url(self, account: Mapping[str, Any], database: str, scopes: Iterable[str] = (), **kwargs: Any) -> str:
        """A SQLAlchemy URL to the proxy's database listener."""
        ...

    def db_engine(self, account: Mapping[str, Any], database: str, **kwargs: Any) -> Any:
        """A SQLAlchemy engine on the proxy's login lane."""
        ...

    def db_connect(self, account: Mapping[str, Any], connect: Callable[..., Any], database: str, **kwargs: Any) -> Any:
        """A raw driver connection on the proxy's login lane."""
        ...

    def http(self, account: Optional[Mapping[str, Any]] = None, scopes: Iterable[str] = (), **kwargs: Any) -> Any:
        """An httpx client aimed at the proxy."""
        ...

    def async_http(self, account: Optional[Mapping[str, Any]] = None, scopes: Iterable[str] = (), **kwargs: Any) -> Any:
        """An httpx asyncio client aimed at the proxy."""
        ...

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
                'this engine has no egress proxy: its task file names none, so self.server cannot build a client'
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
            f'this engine has no doors: its task file names no egress proxy with a doors listener, so {command} '
            'cannot be sent; self.database, self.vector and self.graph work inside a task engine that has one'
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
    ``self.server``: clients aimed at the egress proxy, built with no round trip (plan §5).

    It holds nothing of the proxy and reads the installed gateway at each
    call. A node with a credential gets one bound to that credential's
    resolved value (its config's ``credential``), so ``credential()`` needs no
    argument there; every other node, and engine-level work, shares the one
    unbound ``node_server``. Build clients once per control in ``beginGlobal``
    and keep them: the label a client carries names the control, so a client
    is good for that control's life.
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
        """The node's own credential's resolved value, to hand ``http`` or ``db_url``; None when it has none."""
        return self._account

    def credential(self, account: Optional[Mapping[str, Any]] = None, scopes: Iterable[str] = ()) -> Any:
        """
        A credential's proxy URL and label, for an SDK that takes a base URL and a key.

        Example, in ``beginGlobal``::

            cred = self.server.credential()
            self.client = Anthropic(
                base_url=cred.url, api_key='rr-egress', http_client=self.server.http(self.server.account)
            )

        Args:
            account: A credential's resolved value; None for the node's own.
            scopes: The catalog short names of the scopes asked for; none asks
                for the names the server resolved for the node.

        Returns:
            The credential: ``url`` (the provider's base URL at the proxy),
            ``key`` (the label, not a secret) and ``verify`` (the TLS context).
            Its ``headers()`` given to an SDK as static headers make an
            unhooked client (no binding part); hand the SDK ``http`` or
            ``async_http`` instead, whose hooks name each request's binding.

        Raises:
            GatewayError: This engine has no egress proxy, or no value was
                given and the node has no credential of its own.
            ValueError: The value is not a credential's resolved value.
        """
        # The node's own credential first: one with none is refused before the gateway is asked anything
        gateway = self._gateway()
        account = self._own() if account is None else account
        return gateway.credential(account, scopes)

    def _own(self) -> Mapping[str, Any]:
        """
        The node's own credential's resolved value.

        Raises:
            NoConnectionError: The node has no credential of its own: its service
                declares none, or its config selects a mode its service's
                ``credentials.when`` leaves out.
        """
        if self._account is None:
            raise NoConnectionError(
                'this node has no connection: its service declares none, or its configuration selects '
                'a mode that uses none; name the one to use'
            )
        return self._account

    def db_url(self, account: Mapping[str, Any], database: str, scopes: Iterable[str] = (), **kwargs: Any) -> str:
        """
        A SQLAlchemy URL to the proxy's database listener: the label as the user, no password.

        Prefer the hooked forms, which name the binding of each connection as it opens::

            engine = self.server.db_engine('sales', poolclass=NullPool)
            conn = self.server.db_connect(psycopg2.connect, 'sales')

        An engine built from the bare URL is unhooked (it names no binding
        part; see ``ai.egress.task_identity.UNHOOKED_REFUSED``).

        Args:
            account: The credential's resolved value.
            database: The database to open.
            scopes: The scopes asked for (``read``, ``write``, ``ddl``).
            **kwargs: ``driver``, the SQLAlchemy dialect and driver
                (``postgresql+psycopg2`` when not given).

        Returns:
            The URL.

        Raises:
            GatewayError: This engine has no egress proxy.
            ValueError: The value is not a credential's resolved value.
        """
        return self._gateway().db_url(account, database, scopes, **kwargs)

    def db_engine(self, database: str, **kwargs: Any) -> Any:
        """
        A SQLAlchemy engine for the node's own database connection, through the proxy's login lane.

        The node's service declares a database credential (``postgres``,
        ``mysql``, ``mariadb``): the engine logs in at the proxy's listener as
        the connection's login, and the proxy logs in to the database with
        the connection's own user and password. No password is in the
        engine's URL; under spawn the engine's token is the password of each
        connection as it opens.

        Example, in ``beginGlobal``::

            self.engine = self.server.db_engine(self.config.database, poolclass=NullPool)

        Args:
            database: The database to open: the node's own field, which the connection must allow.
            **kwargs: ``driver`` (the SQLAlchemy dialect and driver; the
                protocol's when not given) and further ``create_engine`` arguments.

        Returns:
            The ``sqlalchemy.engine.Engine``.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no credential of its own.
            ValueError: The credential is no database login.
        """
        gateway = self._gateway()
        account = self._own()
        return gateway.db_engine(account, database, **kwargs)

    def db_connect(self, connect: Callable[..., Any], database: str, **kwargs: Any) -> Any:
        """
        A raw driver connection for the node's own database connection, through the proxy's login lane.

        Example::

            self.client = self.server.db_connect(psycopg2.connect, self.config.database)

        Args:
            connect: The driver's connect function (``psycopg2.connect``, ``pymysql.connect``).
            database: The database to open: the node's own field, which the connection must allow.
            **kwargs: Further ``connect`` arguments (``connect_timeout`` ...);
                the listener, the login and the password are the lane's.

        Returns:
            The driver's connection.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no credential of its own.
            ValueError: The credential is no database login, or ``kwargs`` names an argument the lane sets.
        """
        gateway = self._gateway()
        account = self._own()
        return gateway.db_connect(account, connect, database, **kwargs)

    def http(self, account: Optional[Mapping[str, Any]] = None, scopes: Iterable[str] = (), **kwargs: Any) -> Any:
        """
        An ``httpx.Client`` aimed at the proxy: for one account, or open egress with none.

        With an account, relative URLs go to the account's provider and the
        client's hook adds the label and the engine's token to each request.
        With none, requests go out through the proxy's CONNECT listener with
        no key and reach only the platform hosts.

        Example::

            with self.server.http(self.server.account) as client:
                items = client.get('/v1/items').json()

        Args:
            account: The credential's resolved value, or None for open egress.
            scopes: The scopes asked for; ignored for open egress.
            **kwargs: Further ``httpx.Client`` arguments.

        Returns:
            The client; the caller closes it.

        Raises:
            GatewayError: This engine has no egress proxy.
            ValueError: The value is not a credential's resolved value.
        """
        return self._gateway().http(account, scopes, **kwargs)

    def async_http(self, account: Optional[Mapping[str, Any]] = None, scopes: Iterable[str] = (), **kwargs: Any) -> Any:
        """
        An ``httpx.AsyncClient`` aimed at the proxy; the asyncio form of ``http``.

        Example::

            async with self.server.async_http(self.server.account) as client:
                items = (await client.get('/v1/items')).json()

        Args:
            account: The credential's resolved value, or None for open egress.
            scopes: The scopes asked for; ignored for open egress.
            **kwargs: Further ``httpx.AsyncClient`` arguments.

        Returns:
            The client; the caller closes it.

        Raises:
            GatewayError: This engine has no egress proxy.
            ValueError: The value is not a credential's resolved value.
        """
        return self._gateway().async_http(account, scopes, **kwargs)


#: The one ``self.server`` of this process.
node_server = NodeServer()
