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

"""
A store's own TLS (O7) and the named cause of a 502 (O16), against a real TLS server on this machine.

The old objstore and azure nodes never verified TLS, so a store behind a
private CA, or a self-signed one, worked. A connection whose type reads
``tls`` may give its store's CA, or (a signing type only) turn the check
off; a 502 says why the store could not be reached, never a host or a value.
"""

import asyncio
import base64
import datetime
import logging
import ssl
import tempfile
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ai.connections.upstream import create_upstream_client
from ai.egress.credential_types import parse_type, pem_problem, tls_field_problem
from ai.egress.http_relay import (
    MAX_TLS_CLIENTS,
    Refused,
    TlsClients,
    create_http_app,
    unreachable_cause,
)
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label

from .types_fixture import BEARER, fixture_schemas, kind, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
ENGINE = 'engine-token-tls'
ACCOUNT = 'rrtlsaccount'
KEY = base64.b64encode(bytes(range(64))).decode('ascii')
VERSION = '2021-08-06'


# ==== Certificates and a TLS server ===================================================


def _certificate(names, *, issuer=None, ca=False, expired=False):
    """A certificate for ``names`` (self-signed, or by ``issuer``'s (key, cert)), and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer[1].subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=2))
        .not_valid_after(now - datetime.timedelta(days=1) if expired else now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name) for name in names]), critical=False)
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    certificate = builder.sign(issuer[0] if issuer else key, hashes.SHA256())
    return key, certificate


def _pem(certificate) -> str:
    return certificate.public_bytes(serialization.Encoding.PEM).decode('ascii')


def _server_context(key, certificate, folder: Path) -> ssl.SSLContext:
    """A server's TLS context presenting ``certificate``."""
    cert_file, key_file = folder / 'cert.pem', folder / 'key.pem'
    cert_file.write_text(_pem(certificate))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(str(cert_file), str(key_file))
    return context


async def _serve(context: ssl.SSLContext):
    """A TLS server on this machine answering every request 200 ``ok``; (server, port)."""

    async def answer(reader, writer):
        try:
            await reader.readuntil(b'\r\n\r\n')
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok')
            await writer.drain()
        except Exception:  # noqa: BLE001 - a client that hangs up on a failed handshake
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(answer, '127.0.0.1', 0, ssl=context)
    return server, server.sockets[0].getsockname()[1]


async def _relay(origin, fields, *, schema=None, requests=1):
    """``requests`` GETs of a blob through the relay to ``origin``; the engine's responses."""

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e-tls')

        async def grant(self, engine, label, name):
            return Grant(
                label.control_id,
                label.account,
                name,
                origin,
                {'accountKey': KEY},
                fields={'endpoint': origin, 'account': ACCOUNT, **fields},
                targets=('photos',),
                row_id='row-tls',
            )

    hooks = {'x-rr-credential': str(Label(CONTROL, 'n1')), 'x-rr-engine': ENGINE, 'x-ms-version': VERSION}
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
        # The test owns the clients a connection's own TLS gets (its CA, its check off), and closes
        # them however it ends: the ASGI transport runs no shutdown that would (CodeRabbit #3741
        # round 2, 4808983887)
        tls_clients = TlsClients(client, _service_factory)
        try:
            app = create_http_app(
                identity=Identity(),
                types=types_of(azure_blob=schema or fixture_schemas()['azure_blob']),
                client=client,
                tls_clients=tls_clients,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                return [await engine.get('/h/azure_blob/photos/a.txt', headers=hooks) for _ in range(requests)]
        finally:
            await tls_clients.aclose()


def _service_factory(verify):
    """A store's own TLS client as the service builds one: checked destinations (this machine allowed)."""
    return create_upstream_client(public_only=True, allow_private=True, verify=verify)


def _with_server(key, certificate, run):
    """Run ``run(origin)`` against a TLS server presenting ``certificate`` at localhost."""

    async def go():
        with tempfile.TemporaryDirectory() as folder:
            server, port = await _serve(_server_context(key, certificate, Path(folder)))
            async with server:
                return await run(f'https://localhost:{port}')

    return asyncio.run(go())


# ==== A store's own TLS (O7) ==========================================================


def test_a_self_signed_store_is_refused_naming_why_until_its_ca_is_given():
    key, certificate = _certificate(['localhost'])
    (response,) = _with_server(key, certificate, lambda origin: _relay(origin, {}))
    assert response.status_code == 502 and response.json()['error'] == 'upstream_unreachable'
    assert 'the TLS check of its certificate failed: its certificate is self-signed' in response.json()['message']

    (response,) = _with_server(key, certificate, lambda origin: _relay(origin, {'caCertificate': _pem(certificate)}))
    assert response.status_code == 200 and response.content == b'ok'


def test_a_store_behind_a_private_ca_is_reached_with_that_ca_and_named_without_it():
    authority = _certificate(['Private CA'], ca=True)
    key, certificate = _certificate(['localhost'], issuer=authority)
    (response,) = _with_server(key, certificate, lambda origin: _relay(origin, {}))
    assert response.status_code == 502
    assert "its certificate's authority is not one the proxy trusts (give its CA)" in response.json()['message']

    (response,) = _with_server(key, certificate, lambda origin: _relay(origin, {'caCertificate': _pem(authority[1])}))
    assert response.status_code == 200


def test_a_certificate_for_another_host_is_named_as_such_even_with_its_ca():
    authority = _certificate(['Private CA'], ca=True)
    key, certificate = _certificate(['other.test'], issuer=authority)
    (response,) = _with_server(key, certificate, lambda origin: _relay(origin, {'caCertificate': _pem(authority[1])}))
    assert response.status_code == 502
    assert "its certificate is not valid for the endpoint's host name" in response.json()['message']


def test_an_expired_certificate_is_named_as_such():
    key, certificate = _certificate(['localhost'], expired=True)
    (response,) = _with_server(key, certificate, lambda origin: _relay(origin, {'caCertificate': _pem(certificate)}))
    assert response.status_code == 502
    assert 'its certificate has expired' in response.json()['message']


def test_the_check_turned_off_reaches_a_self_signed_store_and_is_logged_once_per_connection(caplog):
    key, certificate = _certificate(['localhost'])
    with caplog.at_level(logging.WARNING, logger='ai.egress.http_relay'):
        responses = _with_server(
            key, certificate, lambda origin: _relay(origin, {'verifyCertificate': False}, requests=2)
        )
    assert [response.status_code for response in responses] == [200, 200]
    warnings = [record for record in caplog.records if 'does not verify its store' in record.getMessage()]
    assert len(warnings) == 1 and 'row-tls' in warnings[0].getMessage()


def test_the_check_turned_off_in_a_stored_row_reaches_the_relay_through_the_real_grant(caplog):
    # Blocker found in review: a row's verifyCertificate false is a flag, which the grant's plain fields
    # dropped (task_identity._plain_fields), so the check stayed on. Built here from a stored row by the
    # keyring account store, as a run's grant is
    import json

    from ai.egress.keyring import AccountRef, set_keyring_backend
    from ai.egress.task_identity import KeyringAccountStore

    key, certificate = _certificate(['localhost'])

    async def run(origin):
        fields = {'endpoint': origin, 'account': ACCOUNT, 'verifyCertificate': False}
        row = AccountRef('row-stored', 'user', 'azure_blob', 'work', origin, fields, ('photos',))

        class Backend:
            def get(self, row_id):
                return row if row_id == row.row_id else None

            def secret(self, row_id):
                return json.dumps({'accountKey': KEY})

        types = types_of(azure_blob=fixture_schemas()['azure_blob'])
        store = KeyringAccountStore(lambda control_id, node_id: (row, (), ('photos',)), types=types)

        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e-tls')

            async def grant(self, engine, label, name):
                return await store.lookup(label.control_id, label.account, name)

        set_keyring_backend(Backend())
        try:
            hooks = {'x-rr-credential': str(Label(CONTROL, 'n1')), 'x-rr-engine': ENGINE, 'x-ms-version': VERSION}
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
                # verifyCertificate false gets a client of its own: the test's to close, pass or fail
                tls_clients = TlsClients(client, _service_factory)
                try:
                    app = create_http_app(identity=Identity(), types=types, client=client, tls_clients=tls_clients)
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
                    ) as engine:
                        return await engine.get('/h/azure_blob/photos/a.txt', headers=hooks)
                finally:
                    await tls_clients.aclose()
        finally:
            set_keyring_backend(None)

    with caplog.at_level(logging.WARNING, logger='ai.egress.http_relay'):
        response = _with_server(key, certificate, run)
    assert response.status_code == 200 and response.content == b'ok'
    assert any('row-stored' in record.getMessage() for record in caplog.records)


def test_a_ca_that_is_not_pem_stored_before_the_check_is_refused_before_anything_is_sent():
    key, certificate = _certificate(['localhost'])
    (response,) = _with_server(key, certificate, lambda origin: _relay(origin, {'caCertificate': 'not a certificate'}))
    assert response.status_code == 403 and response.json()['error'] == 'unsupported_credential'
    assert 'caCertificate is not the PEM text of a certificate' in response.json()['message']


# ==== The type's tls member and the save check ========================================


def test_verify_may_be_named_only_on_a_signing_type():
    schema = kind(BEARER, names=('url', 'apikey', 'ca', 'verify'), tls={'ca': '$ca', 'verify': '$verify'})
    with pytest.raises(Exception, match='only a type whose requests are signed may name'):
        parse_type('acme', schema)
    # a CA alone is taken on any HTTP type: the check stays on
    assert parse_type('acme', kind(BEARER, names=('url', 'apikey', 'ca'), tls={'ca': '$ca'})).tls.ca == 'ca'


def test_the_shipped_stores_read_their_ca_and_verify_switch():
    for name in ('s3', 'azure_blob'):
        tls = parse_type(name, fixture_schemas()[name]).tls
        assert (tls.ca, tls.verify) == ('caCertificate', 'verifyCertificate')


def test_one_field_named_for_both_ca_and_verify_is_refused_on_a_signing_type_too():
    # s3 signs, so verify is its to name: the refusal is the one field read as both
    schema = {**fixture_schemas()['s3'], 'tls': {'ca': '$caCertificate', 'verify': '$caCertificate'}}
    with pytest.raises(Exception, match='whose ca and verify both read \\$caCertificate'):
        parse_type('s3', schema)


def test_a_connections_tls_fields_are_checked_as_it_is_saved():
    ctype = parse_type('azure_blob', fixture_schemas()['azure_blob'])
    assert tls_field_problem(ctype, {'caCertificate': 'nope'}) == (
        'caCertificate',
        'caCertificate is not the PEM text of a certificate',
    )
    assert tls_field_problem(ctype, {'verifyCertificate': 'no'}) == (
        'verifyCertificate',
        'verifyCertificate is true or false',
    )
    assert tls_field_problem(ctype, {'caCertificate': _pem(_certificate(['x'])[1]), 'verifyCertificate': False}) is None
    assert tls_field_problem(ctype, {'caCertificate': ''}) is None
    assert pem_problem('caCertificate', 'x' * (64 * 1024 + 1)) == 'caCertificate is over 64 KB'


# ==== The cause of a 502 (O16) ========================================================


# ==== The clients' lifetime: held by a request, closed at the stop ======================


class _Recording:
    """A stand-in for one TLS setting's client: whether it was closed."""

    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


def _ca_grant(ca):
    """An azure_blob grant naming its own CA."""
    return Grant(
        CONTROL,
        'n1',
        'azure_blob',
        'https://store.example.com',
        {'accountKey': KEY},
        fields={'caCertificate': ca},
        targets=('photos',),
    )


def _cas(count):
    """``count`` CA certificates, each its own TLS setting."""
    return [_pem(_certificate(['localhost'], ca=True)[1]) for _ in range(count)]


async def _settle():
    """Let the closes started on the loop run."""
    for _ in range(3):
        await asyncio.sleep(0)


def test_without_the_services_factory_a_connections_own_tls_is_refused_never_sent_on_a_plain_client():
    """Review item 10: the default factory once built an httpx client with no destination check and no proxy."""
    ctype = parse_type('azure_blob', fixture_schemas()['azure_blob'])

    async def go():
        clients = TlsClients(object())
        # A refusal in words (CodeRabbit #3741, thread 4808263402): a Test during start-up reaches it
        with pytest.raises(Refused) as refused:
            clients.lease(ctype, _ca_grant(_cas(1)[0]))
        assert (refused.value.status, refused.value.code) == (503, 'tls_unavailable')
        assert 'still starting' in str(refused.value)

    asyncio.run(go())


def test_a_client_put_out_while_a_request_holds_it_is_closed_only_once_the_request_lets_it_go():
    # A long stream (a reducto parse, a large download) on the oldest setting's
    # client is never cut by a new setting putting that client out
    ctype = parse_type('azure_blob', fixture_schemas()['azure_blob'])
    made = []

    def factory(verify):
        made.append(_Recording())
        return made[-1]

    async def go():
        clients = TlsClients(object(), factory)
        cas = _cas(MAX_TLS_CLIENTS + 2)
        held = clients.lease(ctype, _ca_grant(cas[0]))
        clients.lease(ctype, _ca_grant(cas[1])).done()
        for ca in cas[2:]:
            clients.lease(ctype, _ca_grant(ca)).done()
        await _settle()
        # the held one is out but open; the idle one put out after it is closed at once
        assert (made[0].closed, made[1].closed) == (False, True)
        held.done()
        held.done()  # once only
        await _settle()
        assert made[0].closed
        # every setting still kept is open
        assert not any(client.closed for client in made[2:])

    asyncio.run(go())


def test_the_stop_closes_every_client_kept_or_put_out_and_builds_no_new_one():
    ctype = parse_type('azure_blob', fixture_schemas()['azure_blob'])
    made = []

    def factory(verify):
        made.append(_Recording())
        return made[-1]

    async def go():
        shared = object()
        clients = TlsClients(shared, factory)
        cas = _cas(MAX_TLS_CLIENTS + 2)
        held = clients.lease(ctype, _ca_grant(cas[0]))
        for ca in cas[1 : MAX_TLS_CLIENTS + 1]:
            clients.lease(ctype, _ca_grant(ca)).done()
        await clients.aclose()
        assert all(client.closed for client in made) and len(made) == MAX_TLS_CLIENTS + 1
        # a request let go after the stop closes nothing twice; a new setting is refused, never built
        held.done()
        with pytest.raises(Refused) as refused:
            clients.lease(ctype, _ca_grant(cas[-1]))
        assert (refused.value.status, refused.value.code) == (503, 'proxy_stopping')
        assert len(made) == MAX_TLS_CLIENTS + 1
        # a connection with no CA of its own still has the shared client, which the service closes
        assert clients.lease(ctype, _ca_grant('')).client is shared
        await clients.aclose()  # twice is safe

    asyncio.run(go())


@pytest.mark.parametrize('answer', ['ok', 'unreachable'])
def test_a_request_lets_its_client_go_once_its_response_is_closed_or_it_failed(answer):
    # Given back however the request ends: a closed answer, or a store never reached
    key, certificate = _certificate(['localhost'], ca=True)
    ca = _pem(certificate)
    leases = []

    class Counting(TlsClients):
        def lease(self, ctype, grant):
            lease = super().lease(ctype, grant)
            leases.append(lease)
            return lease

    def store(request):
        if answer == 'unreachable':
            raise httpx.ConnectError('refused')
        # Streamed, as a real transport's answer is: the relay reads it raw
        return httpx.Response(200, stream=httpx.ByteStream(b'blob'))

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e-tls')

        async def grant(self, engine, label, name):
            origin = 'https://store.example.com'
            fields = {'endpoint': origin, 'account': ACCOUNT, 'caCertificate': ca}
            return Grant(
                label.control_id, label.account, name, origin, {'accountKey': KEY}, fields=fields, targets=('photos',)
            )

    async def go():
        hooks = {'x-rr-credential': str(Label(CONTROL, 'n1')), 'x-rr-engine': ENGINE, 'x-ms-version': VERSION}
        async with httpx.AsyncClient(trust_env=False) as shared:
            clients = Counting(shared, lambda verify: httpx.AsyncClient(transport=httpx.MockTransport(store)))
            app = create_http_app(
                identity=Identity(),
                types=types_of(azure_blob=fixture_schemas()['azure_blob']),
                client=shared,
                tls_clients=clients,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                response = await engine.get('/h/azure_blob/photos/a.txt', headers=hooks)
            held = dict(clients._held)
            await clients.aclose()
            return response, held

    response, held = asyncio.run(go())
    assert response.status_code == (200 if answer == 'ok' else 502)
    assert len(leases) == 1 and leases[0].client is not None and held == {}


def test_a_refused_connection_and_a_name_that_does_not_resolve_are_named():
    schema = kind(BEARER, names=('url', 'apikey'))

    async def one(origin):
        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e-cause')

            async def grant(self, engine, label, name):
                return Grant(label.control_id, label.account, name, origin, {'apikey': 'k'}, fields={'url': origin})

        hooks = {'x-rr-credential': str(Label(CONTROL, 'n1')), 'x-rr-engine': ENGINE}
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            app = create_http_app(identity=Identity(), types=types_of(t=schema), client=client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                return await engine.get('/h/t/x', headers=hooks)

    # a port nothing listens on
    import socket

    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    refused = asyncio.run(one(f'https://127.0.0.1:{port}'))
    assert refused.status_code == 502 and 'the connection was refused' in refused.json()['message']

    unresolved = asyncio.run(one('https://no-such-host.invalid'))
    assert unresolved.status_code == 502
    assert "the endpoint's host name did not resolve (DNS)" in unresolved.json()['message']


def test_a_cause_names_no_host_and_a_bare_transport_error_still_says_something():
    error = httpx.ConnectError(
        '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: Hostname mismatch, '
        "certificate is not valid for 'secret.example.com'"
    )
    cause = unreachable_cause(error)
    assert cause == "the TLS check of its certificate failed: its certificate is not valid for the endpoint's host name"
    assert 'secret.example.com' not in cause
    assert unreachable_cause(httpx.ReadError('boom')) == 'the connection broke'
    assert unreachable_cause(httpx.RemoteProtocolError('bad')) == 'it broke the HTTP protocol'


# ==== A type's own timeouts (reducto, twelvelabs, apify, firecrawl) ===================


def _timed_relay(schema, store):
    """One GET through the relay with ``schema`` as azure_blob's type, to a stand-in store; the engine's response."""

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e-tls')

        async def grant(self, engine, label, name):
            origin = 'https://store.example.com'
            fields = {'endpoint': origin, 'account': ACCOUNT}
            return Grant(
                label.control_id, label.account, name, origin, {'accountKey': KEY}, fields=fields, targets=('photos',)
            )

    async def go():
        hooks = {'x-rr-credential': str(Label(CONTROL, 'n1')), 'x-rr-engine': ENGINE, 'x-ms-version': VERSION}
        async with httpx.AsyncClient(transport=httpx.MockTransport(store)) as client:
            app = create_http_app(identity=Identity(), types=types_of(azure_blob=schema), client=client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                return await engine.get('/h/azure_blob/photos/a.txt', headers=hooks)

    return asyncio.run(go())


def test_a_types_own_timeouts_ride_on_its_requests_and_a_type_without_keeps_the_relays():
    seen = []

    def store(request):
        seen.append(request.extensions['timeout'])
        return httpx.Response(200, stream=httpx.ByteStream(b'blob'))

    slow = {**fixture_schemas()['azure_blob'], 'timeouts': {'connect': 60, 'read': 3600}}
    assert _timed_relay(slow, store).status_code == 200
    assert seen[-1] == {'connect': 60.0, 'read': 3600.0, 'write': 3600.0, 'pool': 30.0}
    assert _timed_relay(fixture_schemas()['azure_blob'], store).status_code == 200
    assert seen[-1] == {'connect': 10.0, 'read': 300.0, 'write': 300.0, 'pool': 30.0}


def test_an_answer_cut_mid_stream_is_an_error_at_the_engine_never_a_short_body():
    # reducto's parse came back EMPTY when its answer was cut: a cut is an error, never an ending
    yielded = []

    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yielded.append(b'<partial')
            yield b'<partial'
            raise httpx.ReadTimeout('the provider went silent')

    def store(request):
        return httpx.Response(200, headers={'content-length': '64'}, stream=Cut())

    with pytest.raises(Exception) as cut:
        _timed_relay(fixture_schemas()['azure_blob'], store)
    # the cut itself, after the first chunk went out: not a schema error or a failure before the
    # answer began (CodeRabbit #3741 round 2, 4808983892)
    assert yielded == [b'<partial']
    assert _carries(cut.value, httpx.ReadTimeout, 'the provider went silent'), repr(cut.value)


def _carries(error: BaseException, kind: type, text: str) -> bool:
    """Whether ``error`` is, or carries (its cause, its context, an exception group's members), a ``kind`` saying ``text``."""
    pending, seen = [error], set()
    while pending:
        item = pending.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, kind) and str(item) == text:
            return True
        pending.extend([item.__cause__, item.__context__, *getattr(item, 'exceptions', ())])
    return False
