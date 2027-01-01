# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A connection pinned to its own CA trusts that CA and the operator's only, in a process switched to the OS trust store.

Every entry point switches its process to the OS trust store as it starts (``ai.common.ssl.ensure``): truststore's
class takes the ssl module's ``SSLContext`` name, and a context built from it trusts the machine's store whatever
is loaded into it. These tests run under that switch (``tls_test_server.os_trust_store``, undone after each), with
two local servers: one whose certificate the machine's store vouches for (a public CA, stood in for), and one
signed by the connection's own CA. A pinned context reaches the second and is refused by the first; an unpinned
one still reaches the first.
"""

import importlib.util
import socket
import ssl
import types
from pathlib import Path

import httpx
import pytest
import requests

from ai.common.ssl import PinnedContext
from ai.common.utils import pinned_session
from ai.common.utils.outbound import Outbound, connection_context, set_current, ssl_context, with_operator_roots
from ai.common.utils.pinned_http import resolve_addresses

#: The local TLS servers and the switch with a stand-in machine store
_TLS_HELPER = Path(__file__).parent / 'utils' / 'tls_test_server.py'


def _tls_test_server():
    """The transport tests' local TLS servers, loaded by path as their own tests load them."""
    spec = importlib.util.spec_from_file_location('ssl_pinned_tls_test_server', _TLS_HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tls = _tls_test_server()


@pytest.fixture(autouse=True)
def _no_operator_setting():
    """Each test starts with no operator setting in this process, and leaves none."""
    set_current(None)
    yield
    set_current(None)


@pytest.fixture
def servers(tmp_path):
    """
    Two HTTPS servers on 127.0.0.1: one the machine's store trusts, one the connection's own CA signs.

    Each certificate is its own CA, named for itself (a store finds an issuer by name). Started before the switch
    (``switched`` depends on this fixture): a server's context built under it would ask every client for a chain.
    """
    started = {}
    # Every server started is stopped, whatever fails after it started (the second's start included)
    try:
        for name, subject in (('machine', 'Test CA the machine trusts'), ('own', "Test connection's own CA")):
            (tmp_path / name).mkdir()
            cert, key = tls.make_cert(tmp_path / name, subject)
            server, port = tls.serve_https(cert, key)
            started[name] = (cert, server, port)
        yield types.SimpleNamespace(
            machine_cert=started['machine'][0],
            machine_pem=Path(started['machine'][0]).read_text(encoding='ascii'),
            machine_port=started['machine'][2],
            own_cert=started['own'][0],
            own_pem=Path(started['own'][0]).read_text(encoding='ascii'),
            own_port=started['own'][2],
        )
    finally:
        for _cert, server, _port in started.values():
            server.shutdown()
            server.server_close()


@pytest.fixture
def switched(servers):
    """This process on the OS trust store, which trusts the machine server's CA, for one test."""
    with tls.os_trust_store(servers.machine_cert):
        yield


def _handshake(context, port):
    """Open TLS to 127.0.0.1:``port`` with ``context``; the protocol version agreed."""
    with socket.create_connection(('127.0.0.1', port), timeout=5) as raw:
        with context.wrap_socket(raw, server_hostname='127.0.0.1') as wrapped:
            return wrapped.version()


def test_under_the_switch_a_pinned_connection_is_refused_by_a_server_only_the_os_store_trusts(servers, switched):
    # The stand-in holds: a context the switched class builds reaches the machine's server, and an unpinned
    # connection (no CA of its own, or not pinned) still trusts the OS store
    assert _handshake(ssl_context(system_store=True), servers.machine_port).startswith('TLS')
    assert _handshake(connection_context('', base='system', pinned=True), servers.machine_port).startswith('TLS')
    assert _handshake(connection_context(servers.own_pem, base='system'), servers.machine_port).startswith('TLS')

    # Pinned to its own CA: that server alone; the one the OS store vouches for is refused on its chain
    for base in ('system', 'certifi'):
        pinned = connection_context(servers.own_pem, base=base, pinned=True)
        with pytest.raises(ssl.SSLCertVerificationError):
            _handshake(pinned, servers.machine_port)
        assert _handshake(pinned, servers.own_port).startswith('TLS')


def test_under_the_switch_the_operators_ca_is_the_one_other_authority_a_pinned_connection_trusts(servers, switched):
    # The operator's file names the machine server's CA: then, and only then, the pinned connection reaches it
    set_current(Outbound(ca_pem=servers.machine_pem))
    pinned = connection_context(servers.own_pem, pinned=True)
    assert _handshake(pinned, servers.machine_port).startswith('TLS')
    assert _handshake(pinned, servers.own_port).startswith('TLS')


def test_under_the_switch_a_pinned_context_takes_every_setting_and_passes_as_an_ssl_context(servers, switched):
    # The standard library's own setters recurse under the switch (they look SSLContext up in the ssl module); a
    # driver sets these on the context it is given (db_mysql the flags and the mode, urllib3 the mode)
    context = connection_context(servers.own_pem, pinned=True)
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    context.options |= ssl.OP_NO_COMPRESSION
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False
    context.verify_mode = ssl.CERT_OPTIONAL

    assert (context.verify_mode, context.check_hostname) == (ssl.CERT_OPTIONAL, False)
    assert (context.minimum_version, context.maximum_version) == (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3)
    assert not context.verify_flags & ssl.VERIFY_X509_STRICT and context.options & ssl.OP_NO_COMPRESSION
    # Still the standard library's class, which asks OpenSSL alone, yet an instance of the class the ssl module
    # names now (truststore's), as PyMySQL and asyncio check what they are given
    assert type(context) is PinnedContext and not issubclass(type(context), ssl.SSLContext)
    assert isinstance(context, ssl.SSLContext)
    # The settings hold in a handshake: CERT_OPTIONAL with the own CA still checks the chain it is shown
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(context, servers.machine_port)


def test_under_the_switch_a_ca_file_a_client_is_given_is_all_it_trusts(servers, switched):
    # store_chroma hands chromadb a file of its connection's CA, which chromadb passes to httpx as its verify; the
    # node's hold on chromadb's clients turns it into a context (with_operator_roots). Built by httpx from the path
    # under the switch, the context trusted the machine's store beside the file
    machine, own = (f'https://127.0.0.1:{port}/slow-body' for port in (servers.machine_port, servers.own_port))
    with httpx.Client(verify=with_operator_roots(servers.own_cert), trust_env=False) as client:
        with pytest.raises(httpx.ConnectError):
            with client.stream('GET', machine):
                pass
        with client.stream('GET', own) as response:
            assert response.status_code == 200


def test_under_the_switch_a_pinned_session_verifies_with_the_pinned_context_it_is_given(servers, switched):
    # tool_http_request sends through a pinned session with its connection's CA file as each call's verify; urllib3
    # builds the call's context from the switched class, so the file alone trusted the machine's store beside it
    machine, own = (f'https://127.0.0.1:{port}/slow-body' for port in (servers.machine_port, servers.own_port))
    with pinned_session(resolve_addresses(machine, is_allowed=lambda address: address.is_loopback)) as session:
        with session.get(machine, verify=servers.own_cert, stream=True, timeout=5) as response:
            assert response.status_code == 200, 'without a pinned context the OS store still vouches'

    pinned = connection_context(servers.own_pem, pinned=True)
    with pinned_session(resolve_addresses(machine, is_allowed=lambda address: address.is_loopback), pinned) as session:
        with pytest.raises(requests.exceptions.SSLError):
            session.get(machine, verify=servers.own_cert, stream=True, timeout=5)
    with pinned_session(resolve_addresses(own, is_allowed=lambda address: address.is_loopback), pinned) as session:
        with session.get(own, verify=servers.own_cert, stream=True, timeout=5) as response:
            assert response.status_code == 200
