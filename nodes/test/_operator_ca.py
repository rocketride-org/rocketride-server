# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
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

"""The server's outbound CA, set for one test, and what a client's TLS context trusts.

A node trusts the usual roots, the operator's CA (the server's ``RR_OUTBOUND_CA_FILE``, which an
engine reads from its launch line) and its connection's own CA through
``ai.common.utils.outbound``. ``operator_ca`` sets the operator's CA for one test on the real
module, loaded from its file (``_real_utils``) and put where a node imports it from, so a node test
that stands in for ``ai`` still builds its context with the real helper. ``private_ca`` makes a CA
no usual root list holds, and ``common_names`` reads what a context trusts.
"""

from __future__ import annotations

import datetime
import ssl
import sys
from typing import Any, Dict, List

import pytest

from ._real_utils import real_utils


def private_ca(common_name: str) -> str:
    """A self-signed CA certificate, PEM, that no usual trusted root list holds.

    Args:
        common_name: The certificate's subject (and issuer) common name, to find it among a context's roots.

    Returns:
        The certificate's PEM text.
    """
    x509 = pytest.importorskip('cryptography.x509')
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.PEM).decode('ascii')


def operator_ca(monkeypatch: Any, common_name: str = 'RocketRide test operator CA') -> str:
    """Set the server's outbound CA to a new private CA for this test, where a node's import finds it.

    Args:
        monkeypatch: The test's monkeypatch, which puts everything back after it.
        common_name: The operator CA's common name.

    Returns:
        The operator CA's PEM text.
    """
    outbound = real_utils('outbound')
    pem = private_ca(common_name)
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(ca_pem=pem))
    return pem


def no_operator_ca(monkeypatch: Any) -> None:
    """Set no outbound CA for this test (an engine whose server has none), where a node's import finds it."""
    outbound = real_utils('outbound')
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    monkeypatch.setattr(outbound, '_current', None)


def built_contexts(monkeypatch: Any) -> List[ssl.SSLContext]:
    """Record every context the outbound helper builds in this test; call after ``operator_ca`` or ``no_operator_ca``.

    Args:
        monkeypatch: The test's monkeypatch, which puts the helper back after it.

    Returns:
        The list each context is appended to, in the order built.
    """
    outbound = sys.modules['ai.common.utils.outbound']
    built: List[ssl.SSLContext] = []
    real = outbound.ssl_context

    def recording(**kwargs: Any) -> ssl.SSLContext:
        context = real(**kwargs)
        built.append(context)
        return context

    monkeypatch.setattr(outbound, 'ssl_context', recording)
    return built


def common_names(context: ssl.SSLContext) -> List[str]:
    """The common names of the CA certificates a context was given, in the order loaded.

    Args:
        context: The context.

    Returns:
        Each loaded CA's common name ('' for one without).
    """
    return [dict(part[0] for part in cert['subject']).get('commonName', '') for cert in context.get_ca_certs()]


def operator_setting(monkeypatch: Any, **setting: str) -> Any:
    """Set the server's whole outbound setting (proxy, its credentials, CA) for this test, where a node's import finds it.

    Args:
        monkeypatch: The test's monkeypatch, which puts everything back after it.
        **setting: ``Outbound``'s fields: ``proxy``, ``proxy_auth``, ``ca_pem``.

    Returns:
        The real outbound module the node will import.
    """
    outbound = real_utils('outbound')
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(**setting))
    # The CA bundle file is written once per process for the setting it is first asked under (_bundle_path); this
    # setting's own is written fresh, and the one before put back after the test, so no later test reads this CA's
    # bundle in place of its own
    monkeypatch.setattr(outbound._bundle_path, 'cache', None, raising=False)
    return outbound


def opened_connections(monkeypatch: Any) -> List[Dict[str, Any]]:
    """Record where every HTTP(S) connection in this test would open, and open none: each one fails as it connects.

    Args:
        monkeypatch: The test's monkeypatch, which puts http.client back after it.

    Returns:
        The list each attempt is appended to: its ``host`` and ``port`` (a proxy's, when one is used), the ``tunnel``
        host a proxy was asked to reach (None without one), and the TLS ``context`` (None for plain HTTP).
    """
    import http.client

    opened: List[Dict[str, Any]] = []

    def connect(self: Any) -> None:
        opened.append(
            {
                'host': self.host,
                'port': self.port,
                'tunnel': getattr(self, '_tunnel_host', None),
                'context': getattr(self, '_context', None),
            }
        )
        raise OSError('no connection is opened in a test')

    monkeypatch.setattr(http.client.HTTPConnection, 'connect', connect)
    monkeypatch.setattr(http.client.HTTPSConnection, 'connect', connect)
    return opened


def dialed(monkeypatch: Any) -> List[tuple]:
    """Record every TCP connection this test dials, and dial none: each attempt fails at once.

    Below every client: what a request would reach first (a proxy, or the target itself), whatever its TLS.

    Args:
        monkeypatch: The test's monkeypatch, which puts the socket module back after it.

    Returns:
        The list each ``(host, port)`` is appended to, in order.
    """
    import socket

    dials: List[tuple] = []

    def create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        dials.append((address[0], address[1]))
        raise OSError('no connection is opened in a test')

    monkeypatch.setattr(socket, 'create_connection', create_connection)
    return dials


def certifi_names() -> List[str]:
    """The common names of certifi's roots: the usual roots a client that names no store trusts."""
    import certifi

    return common_names(ssl.create_default_context(cafile=certifi.where()))
