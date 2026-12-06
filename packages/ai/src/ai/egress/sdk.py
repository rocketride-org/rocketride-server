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
The clients a provider SDK is built on, aimed at the egress proxy (E3a).

A node whose service declares a credential holds no key: its SDK client is
aimed at the connection's proxy URL (``credential().url``) with a placeholder
key, and the proxy writes the connection's own key into each request. The SDK
sends through an httpx client this module builds, carrying the proxy's hook
(:class:`~ai.egress.client.EgressAuth`): the connection's label and the
engine's token on every request for the proxy, and on nothing else (a
redirect off the proxy's origin is stripped of both).

Unlike :func:`~ai.egress.client.http_client`, these clients set no base URL
and no timeout: the SDK addresses each request itself and sends its own
timeout with it, as it did before the proxy.

- :func:`sdk_http_clients`: the ``httpx`` pair (OpenAI, LangChain's
  ChatOpenAI, Mistral, Cohere and most SDKs).
- :func:`sdk_http2_clients`: the ``httpx2`` pair, for SDKs built on it
  (Anthropic 2.x). ``httpx2`` is imported only when called.
- :func:`chat_openai_kwargs`: the arguments that aim a LangChain
  ``ChatOpenAI`` at an OpenAI-compatible connection.
- :func:`sdk_requests_session`: the ``requests`` session, for SDKs built on
  it (google-cloud-storage). ``requests`` is imported only when called.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Dict, Tuple

import httpx

from .client import PLACEHOLDER_KEY, Credential, EgressAuth, EgressRequestsAuth, _origin, proxy_refusal


class OffProxyRequest(PermissionError):
    """
    A request an SDK addressed to another origin than the egress proxy: never sent.

    A ``PermissionError``, not a ``ConnectionError``: SDKs retry a connection
    error (google-cloud-storage's ``_RETRYABLE_TYPES``), and this one fails
    the same way every time.
    """


class ProxyRefused(PermissionError):
    """
    The egress proxy refused a request an SDK sent; the message is the proxy's own sentence (:func:`~ai.egress.client.proxy_refusal`).

    Raised by :func:`sdk_requests_session` before the SDK reads the answer:
    an SDK parses an error body as its provider writes one, and the proxy's
    ``{"error": code, "message": sentence}`` is not that shape
    (google-api-core then fails on it with an ``AttributeError`` that names
    nothing). The sentence names the connection's type and what was refused,
    never a key, a label or a value.
    """


#: No timeout given: the client keeps httpx's own default (and the SDK sends its own per request).
UNSET: Any = object()


def _timeout_kwargs(timeout: Any) -> Dict[str, Any]:
    """The client's ``timeout`` argument, or none at all when the caller gave none."""
    return {} if timeout is UNSET else {'timeout': timeout}


def _sync_client(auth: EgressAuth, credential: Credential, timeout: Any) -> httpx.Client:
    """The sync client of ``sdk_http_clients`` and ``sdk_http_client``: the proxy's hooks, the hop's TLS, no env proxy."""
    return httpx.Client(
        auth=auth,
        event_hooks={'request': [auth.on_request]},
        verify=credential.verify,
        trust_env=False,
        **_timeout_kwargs(timeout),
    )


def sdk_http_client(credential: Credential, *, timeout: Any = UNSET) -> httpx.Client:
    """
    Build the one httpx client that carries a synchronous SDK's requests to the egress proxy.

    It is the sync client ``sdk_http_clients`` builds, alone, for a node that
    only ever calls its SDK synchronously: an async client it never used would
    be left unclosed.

    Args:
        credential: The node's connection at the proxy (``self.server.credential()``).
        timeout: The client's default timeout, as for ``sdk_http_clients``.

    Returns:
        The client.
    """
    return _sync_client(EgressAuth(credential), credential, timeout)


def sdk_http_clients(credential: Credential, *, timeout: Any = UNSET) -> Tuple[httpx.Client, httpx.AsyncClient]:
    """
    Build the httpx clients that carry an SDK's requests to the egress proxy.

    ``auth`` adds the connection's label and the engine's token to each
    request for the proxy, the request hook strips both from any request that
    leaves the proxy's origin (a redirect), ``verify`` is the hop's TLS
    setting and ``trust_env`` is off, so a request already addressed to the
    proxy is not tunnelled through the engine's ``HTTPS_PROXY`` (whatever it
    names: the server's own proxy today, the CONNECT listener after R77).

    The clients set no timeout of their own unless given one. An SDK that
    sends its timeout with each request (openai, anthropic) needs none; one
    that relies on its client's default must pass the timeout it had before
    the proxy, or it gets httpx's default, 5 s.

    Args:
        credential: The node's connection at the proxy (``self.server.credential()``).
        timeout: The clients' default timeout (an ``httpx.Timeout``, seconds,
            or None for no limit). Not given: httpx's own default.

    Returns:
        ``(sync, async)``: the clients, shared by every SDK client a node builds.
    """
    auth = EgressAuth(credential)
    sync_client = _sync_client(auth, credential, timeout)
    async_client = httpx.AsyncClient(
        auth=auth,
        event_hooks={'request': [auth.on_request_async]},
        verify=credential.verify,
        trust_env=False,
        **_timeout_kwargs(timeout),
    )
    return sync_client, async_client


@lru_cache(maxsize=1)
def _httpx2_auth_class() -> type:
    """
    The ``httpx2.Auth`` that runs :class:`EgressAuth`'s own flow (built on first use).

    An SDK built on ``httpx2`` refuses an ``httpx`` client, and an ``httpx2``
    client takes only an ``httpx2.Auth``. This one delegates to
    ``EgressAuth``, so the label and the engine's token stay inside that
    object, as they do for every other client.

    Returns:
        The class.
    """
    import httpx2

    class _EgressAuth2(httpx2.Auth):
        """The proxy's hook (``EgressAuth``) for an ``httpx2`` client."""

        def __init__(self, auth: EgressAuth) -> None:
            """
            Args:
                auth: The proxy's hook for the node's connection.
            """
            self._auth = auth

        def auth_flow(self, request: Any):
            """Add the two headers when the request is for the proxy, then send."""
            yield from self._auth.auth_flow(request)

    return _EgressAuth2


def sdk_http2_clients(credential: Credential, *, timeout: Any = UNSET) -> Tuple[Any, Any]:
    """
    :func:`sdk_http_clients` for an SDK built on ``httpx2`` (Anthropic 2.x).

    Args:
        credential: The node's connection at the proxy.
        timeout: As for :func:`sdk_http_clients`.

    Returns:
        ``(sync, async)``: ``httpx2.Client`` and ``httpx2.AsyncClient``.
    """
    import httpx2

    egress = EgressAuth(credential)
    auth = _httpx2_auth_class()(egress)
    sync_client = httpx2.Client(
        auth=auth,
        event_hooks={'request': [egress.on_request]},
        verify=credential.verify,
        trust_env=False,
        **_timeout_kwargs(timeout),
    )
    async_client = httpx2.AsyncClient(
        auth=auth,
        event_hooks={'request': [egress.on_request_async]},
        verify=credential.verify,
        trust_env=False,
        **_timeout_kwargs(timeout),
    )
    return sync_client, async_client


def chat_openai_kwargs(
    credential: Credential, sync_client: httpx.Client, async_client: httpx.AsyncClient
) -> Dict[str, Any]:
    """
    The arguments that aim a LangChain ``ChatOpenAI`` at an OpenAI-compatible connection.

    ``stream_usage`` is on: LangChain turns it on by itself only for OpenAI's
    own URL and its own client, and a stream reports its token usage only
    when it is on. ``openai_proxy`` is None, explicitly: LangChain reads
    ``OPENAI_PROXY`` from the environment when it is not given, and refuses to
    build a model that has both a proxy and the clients (so one set in the
    engine's environment would break every node); the clients reach the
    proxy and trust no environment proxy anyway.

    Args:
        credential: The node's connection at the proxy; its ``url`` is the
            provider's API base (the type's ``clientBase``).
        sync_client: From :func:`sdk_http_clients`.
        async_client: From :func:`sdk_http_clients`.

    Returns:
        ``base_url``, the placeholder ``api_key``, both clients, ``stream_usage`` and ``openai_proxy``.
    """
    return {
        'base_url': credential.url,
        'api_key': PLACEHOLDER_KEY,
        'http_client': sync_client,
        'http_async_client': async_client,
        'stream_usage': True,
        'openai_proxy': None,
    }


def sdk_requests_session(credential: Credential) -> Any:
    """
    Build the ``requests`` session that carries a ``requests``-based SDK's requests to the egress proxy, and nowhere else.

    It is what :func:`sdk_http_clients` is for an httpx SDK, with one rule
    more: the session sends only to the proxy's origin. A request for any
    other origin (an absolute URL a reply handed back, such as Cloud
    Storage's ``mediaLink``, or a redirect off the proxy) raises
    :class:`OffProxyRequest` and is never sent, so nothing an SDK does goes
    around the proxy. On the proxy's origin it carries
    :class:`~ai.egress.client.EgressRequestsAuth` (the label and the
    engine's token). An answer that is the proxy's own refusal raises
    :class:`ProxyRefused` with the proxy's sentence, before the SDK parses
    a body it was not written for.

    ``trust_env`` is off, as for the httpx clients. TLS on the hop is the
    connection's own context (``credential.verify``, the process's shared
    one), given to every pool. requests' own CA bundle never reaches it:
    urllib3 would load that bundle INTO the shared context, which every
    client in the process uses, so the adapter sets no CA files and
    certificates are always checked.

    Args:
        credential: The node's connection at the proxy (``self.server.credential()``).

    Returns:
        The session (a ``requests.Session``), for the SDK's ``_http`` or ``session`` argument.
    """
    import requests
    from requests.adapters import HTTPAdapter

    proxy = _origin(credential.url)
    context = credential.verify

    class _HopAdapter(HTTPAdapter):
        """Every pool on the hop's TLS context, which is never changed."""

        def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> None:
            pool_kwargs['ssl_context'] = context
            super().init_poolmanager(connections, maxsize, block, **pool_kwargs)

        def cert_verify(self, conn: Any, url: str, verify: Any, cert: Any) -> None:
            # The context decides what is trusted: no CA file is loaded into it, and checking stays on
            if url.lower().startswith('https'):
                conn.cert_reqs = 'CERT_REQUIRED'
                conn.ca_certs = None
                conn.ca_cert_dir = None

    class _ProxyOnlySession(requests.Session):
        """A session that sends to the proxy's origin only (redirect hops included: each is a send)."""

        def send(self, request: Any, **kwargs: Any) -> Any:
            target = _origin(request.url)
            if target is None or target != proxy:
                # The origin only: a path or query may name data the SDK was given
                where = f'{target[0]}://{target[1]}:{target[2]}' if target else 'an unparsable URL'
                raise OffProxyRequest(f'A request to {where} was not sent: an SDK reaches only the egress proxy')
            return super().send(request, **kwargs)

    def _refused(response: Any, **kwargs: Any) -> Any:
        # The proxy's refusal raised in its own words, before the SDK misreads its body
        reason = proxy_refusal(response)
        if reason is not None:
            raise ProxyRefused(reason)
        return response

    session = _ProxyOnlySession()
    session.trust_env = False
    session.hooks['response'].append(_refused)
    session.auth = EgressRequestsAuth(credential)
    adapter = _HopAdapter()
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session
