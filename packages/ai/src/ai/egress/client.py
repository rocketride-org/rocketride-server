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
The engine's side of the proxy: what a node's clients are built with (egress proxy plan §5).

Everything here runs inside an engine and works without a round trip:

- :class:`ProxyEndpoints`: where this engine reaches its proxy and the
  engine's per-launch token, read from the ``egress`` section of the task file
  (written by the server at launch; nothing of the proxy is in the engine's
  environment except ``HTTPS_PROXY``/``HTTP_PROXY`` for open egress).
- :func:`credential`: an account's proxy URL and label, from the account
  field's resolved value (``{account, control, url, host, port, user, verify}``,
  computed by the server from its catalog and runtime address).
- The client hooks (:class:`EgressAuth` for httpx, :class:`EgressRequestsAuth`
  for requests, :func:`sqlalchemy_token_hook` for database drivers under spawn):
  they add the label and the engine's token to each request, so neither ever
  sits in a node variable, a log line or a trace. Both headers go to the
  proxy's own origin only: a redirect elsewhere is followed without them.
- :func:`shared_ssl_context`: one TLS context per process. A client that builds
  its own loads the CA bundle every time (measured: 808 KB and 5.4 ms per httpx
  client, against 21 KB and 0.16 ms with a shared context).

The base classes (``ChatBase``, ``StoreGlobalBase``, ``DatabaseGlobalBase``, the
graph base, the Google Workspace and Microsoft 365 bases) call these when they
build their clients in ``beginGlobal`` (plan §5); ``self.server`` exposes
:func:`credential` and :func:`db_url` to node code.
"""

from __future__ import annotations

import ssl
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple
from urllib.parse import quote, urljoin

import httpx

from .http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from .label import Label

#: The engine runtimes (plan §1.5); the token is the password only under spawn.
RUNTIMES = ('spawn', 'docker', 'k8s')

#: The listeners an engine may reach (plan §2).
LISTENERS = ('http', 'doors', 'connect', 'postgres', 'mysql', 'redis', 'bolt', 'mongo', 'clickhouse', 'iggy')

#: Where a placeholder for the label sits in an account URL whose secret is the URL itself.
LABEL_PLACEHOLDER = '{label}'

#: What a client gets as its own key: the real one is written in by the proxy.
PLACEHOLDER_KEY = 'rr-egress'

#: Connect, read (idle), write and pool-wait limits for clients aimed at the proxy, in seconds.
CLIENT_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=30.0)

#: The port a URL with none uses, by scheme, so ``http://h`` and ``http://h:80`` are one origin.
_DEFAULT_PORTS = {'http': 80, 'https': 443}


class EgressConfigError(ValueError):
    """The task file's ``egress`` section, or an account field's resolved value, is not usable."""


@dataclass(frozen=True)
class ProxyEndpoints:
    """
    Where this engine reaches its proxy, and the proof it presents.

    Attributes:
        runtime: ``spawn``, ``docker`` or ``k8s``.
        host: The proxy's address as this engine reaches it.
        ports: The port of each listener this engine may use.
        token: The engine's per-launch token.
        ca: The CA bundle's path under k8s, where the hop is TLS; None elsewhere.
    """

    runtime: str
    host: str
    ports: Mapping[str, int]
    token: str = field(repr=False)
    ca: Optional[str] = None

    @classmethod
    def from_task_file(cls, section: Mapping[str, Any]) -> 'ProxyEndpoints':
        """
        Read the task file's ``egress`` section.

        Args:
            section: ``{runtime, host, ports: {name: port}, token, ca?}``.

        Returns:
            The endpoints.

        Raises:
            EgressConfigError: A field is missing or not usable.
        """
        # Step 1: the fields every runtime has
        try:
            runtime, host, token = section['runtime'], section['host'], section['token']
            ports = dict(section['ports'])
        except (KeyError, TypeError) as error:
            raise EgressConfigError(f"The task file's egress section lacks {error}") from None
        if runtime not in RUNTIMES:
            raise EgressConfigError(f'Unknown runtime {runtime!r}')
        if not host or not isinstance(token, str) or not token:
            raise EgressConfigError('The egress section names no proxy host or token')

        # Step 2: every port is a known listener on a real port
        for name, port in ports.items():
            if name not in LISTENERS or not isinstance(port, int) or not 0 < port < 65536:
                raise EgressConfigError(f'Listener {name!r} has no usable port')

        # Step 3: TLS on the hop exactly under k8s
        ca = section.get('ca')
        if (runtime == 'k8s') != bool(ca):
            raise EgressConfigError('A CA bundle is given under k8s, and only there')
        return cls(runtime, host, ports, token, ca)

    @property
    def scheme(self) -> str:
        """``https`` when the hop is TLS (k8s), else ``http``."""
        return 'https' if self.ca else 'http'

    def address(self, listener: str) -> str:
        """
        ``host:port`` of one listener, the host bracketed when it is IPv6.

        Args:
            listener: The listener's name.

        Returns:
            The address.

        Raises:
            EgressConfigError: This engine has no such listener.
        """
        if listener not in self.ports:
            raise EgressConfigError(f'This engine reaches no {listener!r} listener')
        host = f'[{self.host}]' if ':' in self.host else self.host
        return f'{host}:{self.ports[listener]}'


@dataclass(frozen=True)
class Credential:
    """
    What a client is built with: the proxy URL for an account, and the label.

    Attributes:
        url: The URL the client uses in place of the provider's own base URL.
        key: The label (``<control>~<account>~<scopes>``). Not a secret.
        verify: The TLS setting for the hop: the process's shared context.
        token: The engine's per-launch token, added to each request by the hooks.
    """

    url: str
    key: str
    verify: ssl.SSLContext = field(repr=False)
    token: str = field(repr=False)

    def headers(self) -> Dict[str, str]:
        """The headers the hooks add to each request."""
        return {CREDENTIAL_HEADER: self.key, ENGINE_HEADER: self.token}


_ssl_lock = threading.Lock()
_ssl_contexts: Dict[Optional[str], ssl.SSLContext] = {}


def shared_ssl_context(ca: Optional[str] = None) -> ssl.SSLContext:
    """
    The process's one TLS context (per extra CA bundle), built once.

    Args:
        ca: An extra CA bundle to trust (our CA under k8s), or None.

    Returns:
        The context, shared by every client that asks.
    """
    with _ssl_lock:
        context = _ssl_contexts.get(ca)
        if context is None:
            context = ssl.create_default_context()
            if ca:
                context.load_verify_locations(cafile=ca)
            _ssl_contexts[ca] = context
        return context


def _label(account_value: Mapping[str, Any], scopes: Iterable[str]) -> Label:
    """
    The label for an account field's resolved value and the scopes asked for.

    Raises:
        EgressConfigError: The value lacks its control or account.
    """
    try:
        return Label.for_control(account_value['control'], account_value['account'], tuple(scopes))
    except KeyError as error:
        raise EgressConfigError(f"The account field's resolved value lacks {error}") from None


def credential(endpoints: ProxyEndpoints, account_value: Mapping[str, Any], scopes: Iterable[str] = ()) -> Credential:
    """
    An account's proxy URL and label, with no round trip.

    Args:
        endpoints: This engine's proxy.
        account_value: The account field's resolved value.
        scopes: The catalog short names of the scopes asked for (none asks for
            everything the approval holds).

    Returns:
        The credential.

    Raises:
        EgressConfigError: The value lacks a field.
        LabelError: A part of the label is not well formed.
    """
    # Step 1: the label from the control, the account and the scopes
    label = _label(account_value, scopes)

    # Step 2: the URL the server computed, with the label filled in where the
    # provider's secret is the URL itself
    url = account_value.get('url')
    if not url:
        raise EgressConfigError("The account field's resolved value names no proxy URL")
    return Credential(
        url=url.replace(LABEL_PLACEHOLDER, str(label)),
        key=str(label),
        verify=shared_ssl_context(endpoints.ca),
        token=endpoints.token,
    )


def db_url(
    endpoints: ProxyEndpoints,
    account_value: Mapping[str, Any],
    database: str,
    scopes: Iterable[str] = (),
    *,
    driver: str = 'postgresql+psycopg2',
) -> str:
    """
    A SQLAlchemy URL to the proxy's listener for a database account, with no password in it.

    Under docker and k8s the proxy completes the login without a password,
    because the connection's address names the engine. Under spawn the
    database base adds the engine's token as the password when each connection
    opens (:func:`sqlalchemy_token_hook`), so no URL a node holds carries one.

    Args:
        endpoints: This engine's proxy.
        account_value: The account field's resolved value; its ``host`` and
            ``port`` are the proxy's listener for the account's protocol.
        database: The database to open.
        scopes: The scopes asked for (``read``, ``write``, ``ddl``).
        driver: The SQLAlchemy dialect and driver.

    Returns:
        The URL.

    Raises:
        EgressConfigError: The value lacks a field.
    """
    # Step 1: the label as the user name; every character in it is URL-safe
    label = _label(account_value, scopes)
    try:
        host, port = account_value['host'], int(account_value['port'])
    except (KeyError, TypeError, ValueError) as error:
        raise EgressConfigError(f"The account field's resolved value has no usable listener: {error}") from None

    # Step 2: no password, ever
    host = f'[{host}]' if ':' in host else host
    return f'{driver}://{label}@{host}:{port}/{quote(database, safe="")}'


def sqlalchemy_token_hook(endpoints: ProxyEndpoints) -> Optional[Callable[..., None]]:
    """
    A ``do_connect`` listener that puts the engine's token in as the password, under spawn only.

    The database base installs it with
    ``sqlalchemy.event.listen(engine, 'do_connect', hook)``.

    Args:
        endpoints: This engine's proxy.

    Returns:
        The listener, or None under docker and k8s, where no password is sent.
    """
    if endpoints.runtime != 'spawn':
        return None
    token = endpoints.token

    def hook(dialect: Any, conn_rec: Any, cargs: Any, cparams: Dict[str, Any]) -> None:
        cparams['password'] = token

    return hook


def _origin(url: Any) -> Optional[Tuple[str, str, int]]:
    """
    A URL's origin: its scheme, host and port, the port filled in from the scheme.

    Args:
        url: An absolute URL, as text or an ``httpx.URL``.

    Returns:
        The origin, or None when the URL does not parse (never the proxy's).
    """
    try:
        parsed = url if isinstance(url, httpx.URL) else httpx.URL(str(url))
    except (httpx.InvalidURL, TypeError, ValueError):
        return None
    return parsed.scheme, parsed.host, parsed.port or _DEFAULT_PORTS.get(parsed.scheme, 0)


class EgressAuth(httpx.Auth):
    """
    An httpx hook that adds the label and the engine's token to each request for the proxy, and to nothing else.

    httpx runs an auth flow once per ``send`` and follows redirects inside it,
    copying the first request's headers onto every hop, so a redirect off the
    proxy would carry the engine's token with it. :meth:`on_request` is an
    ``event_hooks['request']`` hook, which httpx runs for every hop, and strips
    both headers from any request whose origin is not the proxy's.
    :func:`http_client` and :func:`async_http_client` install it; a client
    built elsewhere that follows redirects must install it too.
    """

    def __init__(self, credential_: Credential) -> None:
        """
        Args:
            credential_: The account's credential.
        """
        self._headers = credential_.headers()
        self._proxy = _origin(credential_.url)

    def _for_proxy(self, url: Any) -> bool:
        """Whether a request to this URL goes to the proxy's own origin."""
        origin = _origin(url)
        return origin is not None and origin == self._proxy

    def auth_flow(self, request: httpx.Request):
        """Add the two headers when the request is for the proxy, then send."""
        if self._for_proxy(request.url):
            request.headers.update(self._headers)
        yield request

    def on_request(self, request: httpx.Request) -> None:
        """
        Strip both headers from a request off the proxy's origin, redirect hops included.

        Only ever strips: a chain that has left the proxy does not get them
        back if it is sent back there, so another origin cannot steer the
        engine's credentials to a proxy path of its choosing.

        Args:
            request: The request about to be sent.
        """
        if not self._for_proxy(request.url):
            for name in self._headers:
                request.headers.pop(name, None)

    async def on_request_async(self, request: httpx.Request) -> None:
        """
        :meth:`on_request` for an ``httpx.AsyncClient``, which awaits its hooks.

        Args:
            request: The request about to be sent.
        """
        self.on_request(request)


class EgressRequestsAuth:
    """
    A requests hook (``session.auth = …``) that adds the label and the engine's token to each request for the proxy.

    requests applies an auth once, then builds each redirect hop by copying the
    request just answered (``Session.resolve_redirects``) with its headers. The
    response hook this registers runs before that copy, and strips both headers
    when the redirect leaves the proxy's origin, so neither reaches that hop or
    any after it.
    """

    def __init__(self, credential_: Credential) -> None:
        """
        Args:
            credential_: The account's credential.
        """
        self._headers = credential_.headers()
        self._proxy = _origin(credential_.url)

    def _for_proxy(self, url: Any) -> bool:
        """Whether a request to this URL goes to the proxy's own origin."""
        origin = _origin(url)
        return origin is not None and origin == self._proxy

    def __call__(self, request: Any) -> Any:
        """
        Add the two headers to a prepared request for the proxy, and watch where it is redirected.

        Args:
            request: The prepared request.

        Returns:
            The same request.
        """
        if self._for_proxy(request.url):
            request.headers.update(self._headers)
        request.register_hook('response', self._on_response)
        return request

    def _on_response(self, response: Any, **kwargs: Any) -> Any:
        """
        Before a redirect is followed, strip both headers from the request it is copied from when it leaves the proxy.

        Args:
            response: The response just received.
            **kwargs: What requests passes every hook (timeout, verify …).

        Returns:
            The same response.
        """
        if response.is_redirect and not self._for_proxy(urljoin(response.url, response.headers['location'])):
            for name in self._headers:
                response.request.headers.pop(name, None)
        return response


def http_client(credential_: Credential, **kwargs: Any) -> httpx.Client:
    """
    An httpx client aimed at the proxy for one account.

    ``trust_env`` is off: the engine's ``HTTPS_PROXY`` points at the CONNECT
    listener for open egress, and a request already addressed to the proxy
    must not be tunnelled through it.

    Args:
        credential_: The account's credential.
        **kwargs: Further ``httpx.Client`` arguments. Request hooks in
            ``event_hooks`` run before the one that strips the proxy's headers
            off other origins.

    Returns:
        The client.
    """
    auth = EgressAuth(credential_)
    hooks = dict(kwargs.pop('event_hooks', None) or {})
    hooks['request'] = [*hooks.get('request', ()), auth.on_request]
    kwargs.setdefault('timeout', CLIENT_TIMEOUT)
    return httpx.Client(
        base_url=credential_.url,
        auth=auth,
        event_hooks=hooks,
        verify=credential_.verify,
        trust_env=False,
        **kwargs,
    )


def async_http_client(credential_: Credential, **kwargs: Any) -> httpx.AsyncClient:
    """
    The asyncio form of :func:`http_client`.

    Args:
        credential_: The account's credential.
        **kwargs: Further ``httpx.AsyncClient`` arguments, ``event_hooks`` as
            for :func:`http_client`.

    Returns:
        The client.
    """
    auth = EgressAuth(credential_)
    hooks = dict(kwargs.pop('event_hooks', None) or {})
    hooks['request'] = [*hooks.get('request', ()), auth.on_request_async]
    kwargs.setdefault('timeout', CLIENT_TIMEOUT)
    return httpx.AsyncClient(
        base_url=credential_.url,
        auth=auth,
        event_hooks=hooks,
        verify=credential_.verify,
        trust_env=False,
        **kwargs,
    )


def open_egress_client(endpoints: ProxyEndpoints, label: Optional[Label] = None, **kwargs: Any) -> httpx.Client:
    """
    An httpx client for open egress: every request goes through the CONNECT listener, with no key.

    Args:
        endpoints: This engine's proxy.
        label: The control's label, so the org's policy applies; None reaches
            only the platform hosts.
        **kwargs: Further ``httpx.Client`` arguments.

    Returns:
        The client.
    """
    # Step 1: the proxy's own headers, sent on the CONNECT (never to the destination)
    headers = {ENGINE_HEADER: endpoints.token}
    if label is not None:
        headers['proxy-authorization'] = f'Bearer {label}'

    # Step 2: the CONNECT listener; TLS to the destination with the shared context
    proxy = httpx.Proxy(f'http://{endpoints.address("connect")}', headers=headers)
    kwargs.setdefault('timeout', CLIENT_TIMEOUT)
    return httpx.Client(proxy=proxy, verify=shared_ssl_context(), trust_env=False, **kwargs)
