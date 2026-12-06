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
boto3 and botocore name their binding part to the egress proxy (R401).

A node's own AWS client (``boto3.client('s3', endpoint_url=cred.url, ...)``)
reaches the proxy's signing lane with the engine's token as its session
token. botocore has no hook a client is built with that adds a header per
request, so before this every such request named no binding part. The engine
installs one engine-wide hook instead, with the node gateway
(``ai.modules.data.data_server._node_gateway``), once per process:

- ``botocore.session.Session.__init__`` is wrapped, so every botocore session
  built from then on (``boto3.client()`` and ``boto3.Session()`` each build
  one) registers :func:`put_binding` on its ``before-send`` event. A client
  copies its session's handlers when it is built, so every client of such a
  session has it.
- :func:`put_binding` sets ``x-rr-binding`` to the binding part current as
  the request is sent (the binding, or ``-`` for none:
  :func:`~ai.egress.client.sent_binding`), ONLY when the request's URL is this
  engine's proxy (its scheme, host and port are one of the gateway's
  listeners, :meth:`~ai.egress.client.NodeGateway.proxy_origins`). Every
  other request (AWS itself, another endpoint) is left untouched.

Why the header is safe on a signed request. ``before-send`` runs after
botocore signs, so the header is in no signature the engine computes, and the
proxy discards the engine's signature anyway (``AwsSigV4.drops``). The
proxy's re-signing (``signers/aws_sigv4.py``) signs only ``host``, the
``x-amz-*`` headers, and ``content-md5`` and ``content-type``, so the binding
is never signed upstream; and ``x-rr-binding`` is among
``http_relay.CREDENTIAL_SHAPED``, which the relay drops before the request
goes upstream, so it is never forwarded.

What it does not reach. A botocore session built before the gateway is
installed keeps its handlers as they were: its requests name no binding part
(unhooked), as every boto3 request did before R401. That, and other signing
SDKs, is why the signing lane (``identity.SIGNING_CARRIER``) stays in
``task_identity.UNBOUND_CARRIERS``. botocore missing is harmless: nothing is
installed.
"""

from __future__ import annotations

import functools
import ipaddress
import threading
from typing import Any, FrozenSet, Iterable, Tuple

from .client import _origin, sent_binding
from .label import BINDING_HEADER

#: The handler's id on a session's emitter: one registration per session, however often it is asked for.
HANDLER_ID = 'rocketride-egress-binding'

#: What marks ``Session.__init__`` as already wrapped, so a second installation wraps nothing.
_MARK = '_rocketride_egress_binding'

#: The proxy's origins, ``(scheme, host, port)`` for each of its listeners, loopback hosts as one
#: (:func:`_matched`): where :func:`put_binding` names the binding.
_proxy_origins: FrozenSet[Tuple[str, str, int]] = frozenset()

# One installation at a time
_lock = threading.Lock()

#: What every loopback host reads as here: ``localhost``, ``127.x.x.x`` and ``::1`` name this machine alike.
#: An address, so no DNS name can read as it.
_LOOPBACK = '127.0.0.1'


def _is_loopback(host: str) -> bool:
    """
    Whether a host is this machine: ``localhost``, or an IP address in a loopback range (``127.0.0.0/8``, ``::1``).

    The address is parsed, never matched by its text: a DNS name such as
    ``127.collector.example`` is no address and is never loopback here.

    Args:
        host: The URL's host, lower-cased, without IPv6 brackets.

    Returns:
        True for a loopback host.
    """
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _matched(origin: Any) -> Any:
    """
    An origin as the hook compares it: a loopback host (``localhost``, ``127.x.x.x``, ``::1``) read as one.

    A credential URL may say ``localhost`` where the engine's endpoints say
    ``127.0.0.1``; both reach this machine's listener on that port, so the
    request is the proxy's and is hooked. Only here: the token-stripping
    hooks (``client.EgressAuth``) keep their exact comparison.

    Args:
        origin: ``(scheme, host, port)``, or None.

    Returns:
        The origin with a loopback host read as :data:`_LOOPBACK`; None as it is.
    """
    if origin is None:
        return None
    scheme, host, port = origin
    host = (host or '').lower().strip('[]')
    if _is_loopback(host):
        host = _LOOPBACK
    return scheme, host, port


def put_binding(request: Any, **kwargs: Any) -> None:
    """
    A ``before-send`` handler: name the binding part on a request to this engine's proxy, and on nothing else.

    Args:
        request: botocore's prepared request (``AWSPreparedRequest``), its
            signature already written.
        **kwargs: What botocore passes every handler (``event_name`` ...).

    Returns:
        None, always: a handler's answer would be taken as the request's response.
    """
    try:
        if _matched(_origin(getattr(request, 'url', None))) not in _proxy_origins:
            return None
        headers = request.headers
        if BINDING_HEADER in headers:
            del headers[BINDING_HEADER]
        headers[BINDING_HEADER] = sent_binding()
    except Exception:  # noqa: BLE001 - a hook never fails a request over it: the request goes unhooked
        return None
    return None


def install_botocore_binding_hook(origins: Iterable[Tuple[str, str, int]]) -> bool:
    """
    Make every botocore session built from now on name its binding part to the proxy (R401).

    Idempotent: ``Session.__init__`` is wrapped once, and each session
    registers the handler once (:data:`HANDLER_ID`). Called again, it only
    takes the origins given, the installed gateway's.

    Args:
        origins: The proxy's origins (``NodeGateway.proxy_origins()``).

    Returns:
        True when the hook is installed (now or before); False when botocore
        is not importable, and nothing is installed.
    """
    global _proxy_origins

    # Step 1: no botocore, no hook
    try:
        import botocore.session
    except ImportError:
        return False

    # Step 2: the origins, then the wrapper, once
    with _lock:
        _proxy_origins = frozenset(_matched(origin) for origin in origins)
        session_class = botocore.session.Session
        if getattr(session_class.__init__, _MARK, False):
            return True
        original = session_class.__init__

        @functools.wraps(original)
        def __init__(self: Any, *args: Any, **kwargs: Any) -> None:
            original(self, *args, **kwargs)
            self.register('before-send', put_binding, unique_id=HANDLER_ID)

        setattr(__init__, _MARK, True)
        session_class.__init__ = __init__
    return True
