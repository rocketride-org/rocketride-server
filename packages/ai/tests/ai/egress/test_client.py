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
Tests for ai.egress.client: what an engine's clients are built with.

The end-to-end case builds a client exactly as a base class would and sends it
through a real relay to a stand-in provider, so the hooks are checked against
the proxy that reads them.
"""

from __future__ import annotations


import httpx
import pytest

from ai.egress.client import EgressConfigError, ProxyEndpoints, shared_ssl_context


TOKEN = 'per-launch-token'


def _section(**overrides):
    section = {
        'runtime': 'spawn',
        'host': '127.0.0.1',
        # 'doors' is the only listener: the proxy's other eleven names went
        # with it, and from_task_file refuses a name that is not one
        'ports': {'doors': 7480},
        'token': TOKEN,
    }
    section.update(overrides)
    return section


def test_the_task_files_section_is_read():
    endpoints = ProxyEndpoints.from_task_file(_section())
    assert endpoints.address('doors') == '127.0.0.1:7480'
    assert endpoints.scheme == 'http'
    assert TOKEN not in repr(endpoints)


def test_an_ipv6_host_is_bracketed():
    endpoints = ProxyEndpoints.from_task_file(_section(host='fd00::5'))
    assert endpoints.address('doors') == '[fd00::5]:7480'


@pytest.mark.parametrize(
    'overrides',
    [
        {'runtime': 'vm'},
        {'host': ''},
        {'token': ''},
        {'ports': {'nope': 1}},  # not a listener the gateway knows
        {'ports': {'http': 1}},  # a listener the removed proxy had
        {'ports': {'doors': 0}},  # a listener, but no usable port
        {'ports': ['doors']},  # not a mapping: dict() raises ValueError
        {'runtime': 'k8s'},  # k8s needs its CA
        {'ca': '/etc/ca.pem'},  # and only k8s has one
    ],
)
def test_a_section_that_cannot_be_used_is_refused(overrides):
    with pytest.raises(EgressConfigError):
        ProxyEndpoints.from_task_file(_section(**overrides))


def test_a_missing_field_is_refused():
    section = _section()
    del section['ports']
    with pytest.raises(EgressConfigError, match='ports'):
        ProxyEndpoints.from_task_file(section)


def test_k8s_uses_tls_with_its_ca():
    endpoints = ProxyEndpoints.from_task_file(_section(runtime='k8s', ca='/etc/rr/egress-ca.pem'))
    assert endpoints.scheme == 'https'


def test_an_unknown_listener_is_refused():
    with pytest.raises(EgressConfigError):
        ProxyEndpoints.from_task_file(_section()).address('mongo')


def _context_settings(context):
    """Every setting a context exposes as a readable, non-callable attribute, by name."""
    import inspect
    import ssl

    # Python-level properties (verify_mode) and C-level getsets (check_hostname) alike
    names = [
        name
        for name in dir(ssl.SSLContext)
        if not name.startswith('_') and inspect.isdatadescriptor(inspect.getattr_static(ssl.SSLContext, name))
    ]
    settings = {}
    for name in names:
        try:
            settings[name] = getattr(context, name)
        except (AttributeError, ValueError, NotImplementedError):
            continue
    return settings


def test_the_shared_context_verifies_as_the_default_context_does():
    # pinning ALPN changes nothing else: every setting the factory gives a
    # client context, on whichever Python runs this (3.13+ adds verify flags)
    import ssl

    shared, default = shared_ssl_context(), ssl.create_default_context()
    settings = _context_settings(default)
    assert {'verify_mode', 'check_hostname', 'verify_flags', 'options', 'minimum_version'} <= set(settings)
    assert _context_settings(shared) == settings
    assert shared.check_hostname is True and shared.verify_mode == ssl.CERT_REQUIRED
    # ... and the same CA certificates, loaded as the factory loads them
    assert shared.cert_store_stats() == default.cert_store_stats()
    assert shared.get_ca_certs() == default.get_ca_certs()


def test_a_factorys_stricter_verify_flags_are_kept(monkeypatch):
    # a Python whose factory verifies more strictly (3.13: partial chains
    # and strict X.509) gives the shared context the same flags
    import ssl

    from ai.egress import client as egress_client

    real = ssl.create_default_context

    def stricter(*args, **kwargs):
        context = real(*args, **kwargs)
        context.verify_flags |= ssl.VERIFY_X509_STRICT | getattr(ssl, 'VERIFY_X509_PARTIAL_CHAIN', 0)
        return context

    monkeypatch.setattr(ssl, 'create_default_context', stricter)
    context = egress_client._new_shared_context()
    assert context.verify_flags == stricter().verify_flags
    assert context.verify_flags & ssl.VERIFY_X509_STRICT


def _tls_server_offering_h2(tmp_path):
    """A TLS server on loopback that offers h2 and http/1.1 and reports what each handshake selected."""
    import datetime
    import ipaddress
    import socket
    import ssl
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # TLS 1.2, where the server's handshake ends before the client's: under
    # 1.3 a client that closes at once can reset the socket while the server
    # still writes its session tickets, failing a handshake that chose fine
    server_context.maximum_version = ssl.TLSVersion.TLSv1_2
    server_context.load_cert_chain(cert_file, key_file)
    server_context.set_alpn_protocols(['h2', 'http/1.1'])
    listener = socket.create_server(('127.0.0.1', 0))
    selected = []

    def serve():
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            # the selection is recorded once the handshake is done; how the
            # client then closes (a reset, no close_notify) is not judged
            raw.settimeout(10)
            try:
                tls = server_context.wrap_socket(raw, server_side=True)
            except (OSError, ssl.SSLError):
                selected.append('failed')
                raw.close()
                continue
            selected.append(tls.selected_alpn_protocol())
            try:
                tls.close()
            except (OSError, ssl.SSLError):
                pass

    threading.Thread(target=serve, daemon=True).start()
    return listener, str(cert_file), selected


def test_an_http2_clients_alpn_list_never_reaches_the_shared_contexts_handshakes(tmp_path):
    # R98 item 34: httpcore sets the ALPN list on the context at every TLS
    # connect; an HTTP/2 client's list on the shared context must not be what
    # another client's handshake offers, so every handshake selects http/1.1
    import socket
    import time

    listener, ca, selected = _tls_server_offering_h2(tmp_path)
    try:
        context = shared_ssl_context(ca)
        # what httpcore does for an HTTP/2 client, then a handshake on the context
        context.set_alpn_protocols(['http/1.1', 'h2'])
        port = listener.getsockname()[1]
        with socket.create_connection(('127.0.0.1', port), timeout=10) as raw:
            with context.wrap_socket(raw, server_hostname='127.0.0.1') as tls:
                assert tls.selected_alpn_protocol() == 'http/1.1'
        # and through httpcore itself: an HTTP/2 httpx client on the shared context
        with httpx.Client(verify=context, http2=True, trust_env=False, timeout=10) as client:
            with pytest.raises(httpx.HTTPError):
                # the stand-in answers no request; the handshake is what is judged
                client.get(f'https://127.0.0.1:{port}/')
        # the server records each handshake after the client's own: wait for both
        deadline = time.monotonic() + 10
        while len(selected) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        listener.close()
    assert selected[:2] == ['http/1.1', 'http/1.1']
