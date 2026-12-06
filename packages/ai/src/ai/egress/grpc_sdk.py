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
What a gRPC SDK is built with, aimed at the egress proxy's gRPC listener (E4).

A node whose credential type is a gRPC one (``transport: grpc``) holds no key.
Its resolved credential names the gRPC listener (``credential().url`` is
``http://<host>:<port>``, cleartext HTTP/2 on loopback), and its SDK dials
that address. The proxy writes the connection's key into each call's
metadata. How the call carries the connection's label and the engine's
token depends on the SDK:

- An SDK that takes extra metadata (weaviate-client's ``additional_headers``)
  sends :func:`grpc_hook_metadata`, the proxy's hook headers.
- A client this module builds (:func:`grpc_channel`, for SDKs that take a
  channel: Firestore's transport) adds them to every call itself.
- An SDK with no hook (pymilvus) writes :func:`grpc_slot_value`,
  ``<label>:<engine token>``, where its key would go; the proxy reads it
  there, decoded as the type's placement encodes it.

The binding a call is made for (``x-rr-binding``, R396) is read as each call
is made: the channel this module builds adds it, and an SDK with a slot adds
it through :func:`binding_interceptor` on its own channel (store_milvus
installs it on pymilvus's, only on a channel aimed at a listener
:func:`mark_proxy_target` recorded, :func:`is_proxy_target`). Both always
send it: the binding, or ``-`` when no request is current (the explicit
none, :func:`~ai.egress.client.sent_binding`).
Metadata an SDK takes once (:func:`grpc_hook_metadata`, no user today)
carries no binding part: the proxy reads such a call as unhooked
(``task_identity.UNHOOKED_REFUSED``); give the SDK a hooked channel instead
where it takes one.

Every channel takes :func:`grpc_channel_options`: grpcio follows
``grpc_proxy``, ``https_proxy`` and ``http_proxy`` from the environment by
default, and an engine's ``HTTPS_PROXY`` may name a proxy (the server's own,
inherited, today; the CONNECT listener once E8, R77, points it there), so a
channel without ``grpc.enable_http_proxy = 0`` would tunnel past the gRPC
listener with no key.

The values these return go straight into the SDK, never into a node's own
attribute, a log line or an error. ``grpc`` is imported only when a channel
is built.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Sequence, Tuple
from urllib.parse import urlsplit

from .client import Credential, EgressConfigError, sent_binding
from .http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from .label import BINDING_HEADER

#: The channel option every channel aimed at the proxy carries: never the environment's proxy.
NO_ENV_PROXY: Tuple[str, int] = ('grpc.enable_http_proxy', 0)


def grpc_target(credential: Credential) -> Tuple[str, int]:
    """
    Where the SDK dials: the gRPC listener's host and port.

    Args:
        credential: The node's connection at the proxy (``self.server.credential()``).

    Returns:
        ``(host, port)``.

    Raises:
        EgressConfigError: The credential names no gRPC listener (an HTTP
            type's ``/h/<type>`` URL, or no port).
    """
    parts = urlsplit(credential.url)
    if parts.scheme != 'http' or not parts.hostname or not parts.port or parts.path not in ('', '/'):
        raise EgressConfigError("The credential names no gRPC listener: is its type's transport grpc?")
    return parts.hostname, parts.port


def grpc_address(credential: Credential) -> str:
    """
    The gRPC listener as a grpcio target, ``host:port`` (an IPv6 host in brackets).

    Args:
        credential: The node's connection at the proxy.

    Returns:
        The target.
    """
    host, port = grpc_target(credential)
    return f'[{host}]:{port}' if ':' in host else f'{host}:{port}'


def grpc_channel_options(extra: Iterable[Tuple[str, Any]] = ()) -> List[Tuple[str, Any]]:
    """
    A channel's options: the environment's proxies never apply, then the SDK's own.

    Args:
        extra: Further channel options. One that turns the environment's
            proxies back on is refused.

    Returns:
        The options, :data:`NO_ENV_PROXY` first (grpcio reads the first of a
        repeated option).

    Raises:
        EgressConfigError: ``extra`` turns ``grpc.enable_http_proxy`` on.
    """
    options = [NO_ENV_PROXY]
    for name, value in extra:
        if name == NO_ENV_PROXY[0] and value != 0:
            raise EgressConfigError("A channel aimed at the egress proxy never follows the environment's proxy")
        options.append((name, value))
    return options


def grpc_hook_metadata(credential: Credential) -> Tuple[Tuple[str, str], ...]:
    """
    The proxy's hook headers as gRPC metadata: the connection's label and the engine's token.

    Taken once by an SDK, they carry no binding part, so its calls are
    unhooked (``task_identity.UNHOOKED_REFUSED``): prefer :func:`grpc_channel`
    or :func:`binding_interceptor`, which name each call's binding.

    Args:
        credential: The node's connection at the proxy.

    Returns:
        ``((x-rr-credential, label), (x-rr-engine, token))``; the token is
        left out when the engine has none (docker and k8s prove an engine by
        its address).
    """
    pairs: List[Tuple[str, str]] = [(CREDENTIAL_HEADER, credential.key)]
    if credential.token:
        pairs.append((ENGINE_HEADER, credential.token))
    return tuple(pairs)


def grpc_slot_value(credential: Credential) -> str:
    """
    What an SDK with no hook writes where its key would go: ``<label>:<engine token>``.

    Args:
        credential: The node's connection at the proxy.

    Returns:
        The value, before any encoding the SDK applies itself (pymilvus
        base64-encodes its token, as the type's placement reads it).

    Raises:
        EgressConfigError: The engine has no token, so the slot could not prove it.
    """
    if not credential.token:
        raise EgressConfigError('The slot form carries the engine token, which this engine has none of')
    return f'{credential.key}:{credential.token}'


def grpc_channel(credential: Credential, *, options: Sequence[Tuple[str, Any]] = (), aio: bool = False) -> Any:
    """
    A grpcio channel to the gRPC listener that adds the hook headers to every call.

    Cleartext HTTP/2 on loopback (the hop the proxy serves under spawn); the
    environment's proxies never apply.

    Args:
        credential: The node's connection at the proxy.
        options: Further channel options (:func:`grpc_channel_options`).
        aio: Build a ``grpc.aio`` channel instead of a synchronous one.

    Returns:
        The channel (``grpc.Channel`` or ``grpc.aio.Channel``).
    """
    import grpc

    target, metadata = grpc_address(credential), grpc_hook_metadata(credential)
    channel_options = grpc_channel_options(options)
    if aio:
        return grpc.aio.insecure_channel(target, options=channel_options, interceptors=_aio_interceptors(metadata))
    return grpc.intercept_channel(grpc.insecure_channel(target, options=channel_options), _hook_interceptor(metadata))


def _merged(metadata: Any, hooks: Tuple[Tuple[str, str], ...]) -> List[Tuple[str, str]]:
    """
    A call's metadata with the hook headers, and the binding part current as the call is made (R396), in place of any the caller set.

    Read per call, never when the channel is built: a channel built in
    ``beginGlobal`` serves every later request of its control. Always sent:
    the binding, or ``-`` (the explicit none) when no request is current.
    """
    sent = (*hooks, (BINDING_HEADER, sent_binding()))
    names = {name for name, _ in hooks} | {BINDING_HEADER}
    kept = [(k, v) for k, v in (metadata or ()) if k.lower() not in names]
    return [*kept, *sent]


def _hook_interceptor_class() -> type:
    """The synchronous interceptor class, built once grpc is imported."""
    import collections

    import grpc

    class _Details(
        collections.namedtuple(
            '_Details', ('method', 'timeout', 'metadata', 'credentials', 'wait_for_ready', 'compression')
        ),
        grpc.ClientCallDetails,
    ):
        """Call details with the hook headers in the metadata."""

    class Interceptor(
        grpc.UnaryUnaryClientInterceptor,
        grpc.UnaryStreamClientInterceptor,
        grpc.StreamUnaryClientInterceptor,
        grpc.StreamStreamClientInterceptor,
    ):
        """Adds the hook headers to every call, of every kind."""

        def __init__(self, hooks: Tuple[Tuple[str, str], ...]) -> None:
            self._hooks = hooks

        def _details(self, details: Any) -> Any:
            return _Details(
                details.method,
                details.timeout,
                _merged(details.metadata, self._hooks),
                details.credentials,
                getattr(details, 'wait_for_ready', None),
                getattr(details, 'compression', None),
            )

        def intercept_unary_unary(self, continuation, details, request):  # noqa: D102
            return continuation(self._details(details), request)

        def intercept_unary_stream(self, continuation, details, request):  # noqa: D102
            return continuation(self._details(details), request)

        def intercept_stream_unary(self, continuation, details, requests):  # noqa: D102
            return continuation(self._details(details), requests)

        def intercept_stream_stream(self, continuation, details, requests):  # noqa: D102
            return continuation(self._details(details), requests)

    return Interceptor


def _hook_interceptor(hooks: Tuple[Tuple[str, str], ...]) -> Any:
    """The synchronous hook interceptor for one credential's headers."""
    return _hook_interceptor_class()(hooks)


#: The proxy's gRPC listeners (``host:port``) an SDK's own channels are aimed at (:func:`mark_proxy_target`). Process
#: wide, as the listeners are: they are the engine's proxy's, the same for every control. Kept here, never in node
#: code, whose module scope holds nothing written per control (the node contract's module-cache rule)
_PROXY_TARGETS: set = set()


def mark_proxy_target(target: str) -> None:
    """
    Record a proxy gRPC listener a channel hook may add the binding to (:func:`is_proxy_target`).

    Args:
        target: The listener as the SDK addresses it (:func:`grpc_address`).
    """
    _PROXY_TARGETS.add(target)


def is_proxy_target(target: Any) -> bool:
    """
    Tell whether a channel is aimed at a recorded proxy listener: only such a channel carries the binding.

    A channel aimed anywhere else (a database the node dials directly) never
    gets a correlationId. A target that cannot be read (None) is never the proxy's.

    Args:
        target: Where the channel is aimed.

    Returns:
        True for a recorded listener.
    """
    return isinstance(target, str) and target in _PROXY_TARGETS


def binding_interceptor() -> Any:
    """
    A synchronous grpcio interceptor that adds the binding current at each call, and nothing else (R396).

    For an SDK that builds its own channel and carries the label and the
    engine's token in its own slot (pymilvus, :func:`grpc_slot_value`): the
    slot is fixed when its client is built, so the binding rides beside it,
    as ``x-rr-binding`` metadata read as each call is made. A call with no
    request current carries the explicit none (``-``).

    Returns:
        The interceptor, for ``grpc.intercept_channel``.
    """
    return _hook_interceptor(())


def _aio_interceptors(hooks: Tuple[Tuple[str, str], ...]) -> List[Any]:
    """The ``grpc.aio`` interceptors adding the hook headers to every call, of every kind."""
    import grpc

    def details_of(details: Any) -> Any:
        return grpc.aio.ClientCallDetails(
            details.method,
            details.timeout,
            _merged(details.metadata, hooks),
            details.credentials,
            details.wait_for_ready,
        )

    class UnaryUnary(grpc.aio.UnaryUnaryClientInterceptor):
        async def intercept_unary_unary(self, continuation, details, request):  # noqa: D102
            return await continuation(details_of(details), request)

    class UnaryStream(grpc.aio.UnaryStreamClientInterceptor):
        async def intercept_unary_stream(self, continuation, details, request):  # noqa: D102
            return await continuation(details_of(details), request)

    class StreamUnary(grpc.aio.StreamUnaryClientInterceptor):
        async def intercept_stream_unary(self, continuation, details, requests):  # noqa: D102
            return await continuation(details_of(details), requests)

    class StreamStream(grpc.aio.StreamStreamClientInterceptor):
        async def intercept_stream_stream(self, continuation, details, requests):  # noqa: D102
            return await continuation(details_of(details), requests)

    return [UnaryUnary(), UnaryStream(), StreamUnary(), StreamStream()]
