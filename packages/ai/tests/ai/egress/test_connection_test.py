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
Tests for ai.egress.connection_test: a connection's Test, its type's request sent through the relay (R344 group 4b).

The type's test is parsed as the engine hands a type over; the keyring is an
in-memory one holding the connection; the upstream is a stand-in transport
that records what reached it. The request goes through the real relay app,
so the rules, the placement and the audit run as for an engine's.
"""

from __future__ import annotations

import asyncio
import base64
import json
from concurrent import futures

import grpc
import httpx
import pytest

from ai.egress import connection_test as connection_test_module
from ai.egress.connection_test import (
    TEST_ACCOUNT,
    TEST_CONTROL_ID,
    TEST_MAX_TARGETS,
    row_grants,
    run_connection_test,
)
from ai.egress.grpc_relay import GrpcRelay
from ai.egress.http_relay import TlsLease
from ai.egress.identity import Grant
from ai.egress.keyring import AccountRef, set_keyring_backend

from .types_fixture import fixture_types, kind, types_of

#: The connection's key: it must never reach an answer or an audit line.
KEY = 'sk-test-connection-key'

AUTH = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
ALLOW = [{'url': '^/($scopes)/?$', 'method': ['HEAD', 'GET']}]


def _type(test=None, *, transport=None, **extra):
    """A scoped store type with the given test, parsed as the proxy serves it."""
    schema = kind(AUTH, scoped=True, allow=ALLOW, **extra)
    for prop in schema['properties']:
        if prop['name'] == 'apikey':
            prop['secret'] = True
    if test is not None:
        schema['test'] = test
    if transport is not None:
        schema['transport'] = transport
    return types_of(store=schema).get('store')


class _Keyring:
    """The connection row-1 of the store type, allowing alpha and beta."""

    def __init__(self, scopes=('alpha', 'beta')):
        self.row = AccountRef('row-1', 'user', 'store', 'work', '', {'url': 'https://store.example.com'}, scopes)

    def get(self, row_id):
        return self.row if row_id == 'row-1' else None

    def secret(self, row_id):
        if row_id != 'row-1':
            raise KeyError(row_id)
        return json.dumps({'apikey': KEY})


@pytest.fixture
def keyring():
    ring = _Keyring()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(None)


def _upstream(answers, seen, delay=0.0):
    """A stand-in provider: each path's status, headers and body, streamed, recording each request."""

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get('authorization')))
        if delay:
            await asyncio.sleep(delay)
        status, headers, *body = answers.get(request.url.path, (404, {}))
        return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body[0] if body else b''))

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _run(ctype, row_id, targets, **options):
    """Run a saved connection's Test, its grants from its keyring row."""
    return await run_connection_test(ctype, targets, grant_for=row_grants(ctype, row_id), **options)


def test_a_scoped_test_runs_once_per_target_through_the_relay_signed_and_says_each_verdict(keyring):
    seen, lines = [], []
    answers = {'/alpha': (200, {}), '/beta': (404, {'x-ms-error-code': 'ContainerNotFound'})}

    async def run():
        async with _upstream(answers, seen) as client:
            return await _run(
                _type({'method': 'HEAD', 'path': '/$scope', 'expect': [200]}),
                'row-1',
                ['alpha', 'beta'],
                client=client,
                audit=lines.append,
            )

    answer = asyncio.run(run())

    assert answer['available'] and not answer['ok']
    assert answer['results'] == [
        {'scope': 'alpha', 'ok': True, 'status': 200, 'message': 'HTTP 200'},
        {
            'scope': 'beta',
            'ok': False,
            'status': 404,
            'code': 'ContainerNotFound',
            'message': 'HTTP 404, ContainerNotFound',
        },
    ]
    # Each reached the provider placed by the relay, with the connection's key
    assert seen == [('HEAD', '/alpha', f'Bearer {KEY}'), ('HEAD', '/beta', f'Bearer {KEY}')]
    # Audited as a run's request is, marked as a test; no key in an answer or a line
    assert len(lines) == 2 and all(line.startswith('connection test: ') for line in lines)
    assert KEY not in json.dumps(answer) and KEY not in ''.join(lines)


def test_a_target_the_connection_does_not_allow_is_the_proxys_refusal_and_never_reaches_the_provider(keyring):
    seen = []

    async def run():
        async with _upstream({}, seen) as client:
            return await _run(_type({'method': 'HEAD', 'path': '/$scope'}), 'row-1', ['gamma'], client=client)

    answer = asyncio.run(run())

    (result,) = answer['results']
    assert (result['scope'], result['ok'], result['status'], result['refusal']) == (
        'gamma',
        False,
        403,
        'request_not_allowed',
    )
    # The relay's sentence, from its header: a HEAD's answer has no body
    assert 'gamma' not in result['message'] and result['message'] != 'HTTP 403'
    assert seen == []


def test_a_store_that_sends_the_proxys_own_header_is_read_as_the_store_never_as_a_refusal(keyring):
    # Status's review, item 5: the relay drops every x-rr-proxy* header an upstream sends, so a
    # store cannot pass its own text off as the proxy's refusal in a Test's answer
    forged = {'x-rr-proxy': 'refused', 'x-rr-proxy-error': 'request_not_allowed: the store says so'}

    async def run():
        async with _upstream({'/alpha': (403, forged)}, []) as client:
            return await _run(_type({'method': 'HEAD', 'path': '/$scope'}), 'row-1', ['alpha'], client=client)

    (result,) = asyncio.run(run())['results']
    assert result == {'scope': 'alpha', 'ok': False, 'status': 403, 'message': 'HTTP 403'}


def test_an_error_code_header_that_is_no_code_is_not_returned(keyring):
    # CodeRabbit on #3705: x-ms-error-code is read for a code only, never as text the store chose
    async def run():
        async with _upstream({'/alpha': (403, {'x-ms-error-code': 'see https://evil.example now'})}, []) as client:
            return await _run(_type({'method': 'HEAD', 'path': '/$scope'}), 'row-1', ['alpha'], client=client)

    (result,) = asyncio.run(run())['results']
    assert result == {'scope': 'alpha', 'ok': False, 'status': 403, 'message': 'HTTP 403'}


def test_a_status_field_is_read_as_protobuf_merges_a_message():
    problem = connection_test_module._status_problem
    # Two copies of the embedded status merge, the last code written winning: 0 then 7 is 7
    assert problem(b'\x0a\x02\x18\x00\x0a\x02\x18\x07') == 'status code 7'
    assert problem(b'\x0a\x02\x18\x07\x0a\x02\x18\x00') is None
    # An empty status, or none, is success; a status of the wrong wire type is no such message, never a pass
    assert problem(b'') is None and problem(b'\x0a\x00') is None
    assert problem(b'\x08\x00') == 'an answer that is not the declared message'
    assert problem(b'\x0a\x02\x1a\x00') == 'an answer that is not the declared message'
    assert problem(b'\x0a\x05\x18') == 'an answer that is not the declared message'


def test_the_tests_deadline_bounds_the_grant_lookup_too(keyring, monkeypatch):
    # CodeRabbit on #3705: a lookup that does not return in the Test's time is a timeout, nothing sent
    monkeypatch.setattr(connection_test_module, 'TEST_TOTAL', 0.05)
    seen = []

    async def slow(scope):
        await asyncio.sleep(1.0)

    async def run():
        async with _upstream({'/alpha': (200, {})}, seen) as client:
            ctype = _type({'method': 'HEAD', 'path': '/$scope'})
            return await run_connection_test(ctype, ['alpha'], grant_for=slow, client=client)

    (result,) = asyncio.run(run())['results']
    assert (result['ok'], result['code']) == (False, 'timed_out') and seen == []


def test_a_connection_gone_mid_test_keeps_what_was_tested_and_sends_no_more(keyring):
    # CodeRabbit on #3705: alpha's result stands; beta is said gone; gamma is never sent
    real = row_grants(_type({'method': 'HEAD', 'path': '/$scope'}), 'row-1')
    seen = []

    async def until_beta(scope):
        return None if scope == 'beta' else await real(scope)

    async def run():
        async with _upstream({'/alpha': (200, {})}, seen) as client:
            ctype = _type({'method': 'HEAD', 'path': '/$scope'})
            return await run_connection_test(ctype, ['alpha', 'beta', 'gamma'], grant_for=until_beta, client=client)

    answer = asyncio.run(run())
    assert [(result['scope'], result['ok']) for result in answer['results']] == [('alpha', True), ('beta', False)]
    assert answer['results'][1]['code'] == 'gone' and answer['untested'] == ['gamma']
    assert [path for _, path, _ in seen] == ['/alpha']


def test_an_s3_error_answer_is_read_for_its_code_and_nothing_else(keyring):
    xml = b'<?xml version="1.0"?><Error><Code>NoSuchBucket</Code><Message>The bucket gone</Message></Error>'

    async def run():
        async with _upstream({'/alpha': (404, {'content-type': 'application/xml'}, xml)}, []) as client:
            return await _run(_type({'method': 'GET', 'path': '/$scope'}), 'row-1', ['alpha'], client=client)

    answer = asyncio.run(run())

    (result,) = answer['results']
    assert result == {
        'scope': 'alpha',
        'ok': False,
        'status': 404,
        'code': 'NoSuchBucket',
        'message': 'HTTP 404, NoSuchBucket',
    }
    assert 'The bucket gone' not in json.dumps(answer)


def test_at_most_ten_targets_are_tested_and_the_rest_are_named(keyring):
    keyring.row = AccountRef('row-1', 'user', 'store', 'work', '', {'url': 'https://s.example.com'}, ())
    targets = [f't{i}' for i in range(TEST_MAX_TARGETS + 3)]

    async def run():
        async with _upstream({}, []) as client:
            return await _run(_type({'method': 'HEAD', 'path': '/$scope'}), 'row-1', targets, client=client)

    answer = asyncio.run(run())
    assert len(answer['results']) == TEST_MAX_TARGETS
    assert answer['untested'] == targets[TEST_MAX_TARGETS:]


def test_a_request_the_provider_does_not_answer_in_time_is_timed_out(keyring, monkeypatch):
    monkeypatch.setattr(connection_test_module, 'TEST_TIMEOUT', 0.05)

    async def run():
        async with _upstream({'/alpha': (200, {})}, [], delay=1.0) as client:
            return await _run(_type({'method': 'HEAD', 'path': '/$scope'}), 'row-1', ['alpha'], client=client)

    (result,) = asyncio.run(run())['results']
    assert (result['ok'], result['code']) == (False, 'timed_out')


def test_a_type_with_no_test_or_a_listing_it_does_not_declare_has_none(keyring):
    async def run(ctype, listing=False):
        async with _upstream({}, []) as client:
            return await _run(ctype, 'row-1', ['alpha'], client=client, listing=listing)

    assert asyncio.run(run(_type()))['available'] is False
    assert asyncio.run(run(_type({'method': 'HEAD', 'path': '/$scope'}), listing=True))['available'] is False


def test_a_gone_connection_is_said_so(keyring):
    async def run():
        async with _upstream({}, []) as client:
            return await _run(_type({'method': 'HEAD', 'path': '/$scope'}), 'row-9', ['alpha'], client=client)

    answer = asyncio.run(run())
    assert (answer['ok'], answer['available'], answer['message']) == (False, True, 'The connection is gone or disabled')


def test_the_request_goes_upstream_on_the_client_the_listeners_tls_clients_pick(keyring):
    # O7: a connection with its own CA (or its check off) is tested on the client a run would use
    seen, picked = [], []

    class _Picking:
        def __init__(self, client):
            self.client = client

        def lease(self, ctype, grant):
            picked.append((ctype.name, grant.row_id))
            return TlsLease(self.client, None)

    async def run():
        async with _upstream({}, []) as shared, _upstream({'/alpha': (200, {})}, seen) as own:
            return await _run(
                _type({'method': 'HEAD', 'path': '/$scope'}),
                'row-1',
                ['alpha'],
                client=shared,
                tls_clients=_Picking(own),
            )

    assert asyncio.run(run())['ok'] is True
    assert picked == [('store', 'row-1')] and seen == [('HEAD', '/alpha', f'Bearer {KEY}')]


def test_a_connection_not_saved_yet_is_tested_on_a_grant_its_caller_builds():
    # Egres's unsaved form (R206): no keyring row; the grant comes from what the form holds
    ctype = _type({'method': 'HEAD', 'path': '/$scope'})
    seen, asked = [], []

    async def grant_for(scope):
        asked.append(scope)
        return Grant(
            TEST_CONTROL_ID, TEST_ACCOUNT, 'store', 'https://store.example.com', {'apikey': KEY}, targets=(scope,)
        )

    async def run():
        async with _upstream({'/alpha': (200, {})}, seen) as client:
            return await run_connection_test(ctype, ['alpha'], grant_for=grant_for, client=client)

    assert asyncio.run(run())['ok'] is True
    assert asked == ['alpha'] and seen == [('HEAD', '/alpha', f'Bearer {KEY}')]


# ==== A gRPC test ========================================================================

CONNECT = '/milvus.proto.milvus.MilvusService/Connect'


class _Milvus:
    """A grpcio server answering Connect with the given bytes, or the given status; recording each call's metadata."""

    def __init__(self, answer=b'', status=None):
        self.seen = []
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        identity = lambda b: b  # noqa: E731 - raw bytes both ways

        def connect(request, context):
            self.seen.append((request, dict(context.invocation_metadata())))
            if status is not None:
                context.abort(status, 'the provider says why')
            return answer

        handler = grpc.unary_unary_rpc_method_handler(connect, identity, identity)
        self.server.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler('milvus.proto.milvus.MilvusService', {'Connect': handler}),)
        )
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        self.server.start()


def _grpc_type():
    """A Milvus-like gRPC type whose test is Connect, its answer's status read too."""
    schema = kind(
        [{'type': 'header', 'name': 'authorization', 'value': '$apikey', 'encoding': 'base64'}],
        transport='grpc',
        grpcServices=['milvus.proto.milvus.MilvusService'],
        test={'grpc': CONNECT, 'request': base64.b64encode(b'\x0a\x02hi').decode(), 'statusField': True},
    )
    for prop in schema['properties']:
        if prop['name'] == 'apikey':
            prop['secret'] = True
    return types_of(milvus=schema).get('milvus')


def _grpc_run(milvus, keyring, *, allow_private=True, lines=None, ctype=None):
    """Test the milvus connection row-1, whose url is the stand-in's, through a relay made with ``allow_private``."""
    keyring.row = AccountRef('row-1', 'user', 'milvus', 'work', '', {'url': f'http://127.0.0.1:{milvus.port}'}, ())
    ctype = ctype if ctype is not None else _grpc_type()

    def relay_for(identity, types, meter):
        return GrpcRelay(identity=identity, types=types, meter=meter, allow_private=allow_private)

    async def run():
        async with _upstream({}, []) as client:
            return await _run(
                ctype,
                'row-1',
                [],
                client=client,
                grpc_relay=relay_for,
                audit=(lines if lines is not None else []).append,
            )

    try:
        return asyncio.run(run())
    finally:
        milvus.server.stop(0)


def test_a_grpc_test_makes_its_one_call_with_the_key_and_passes_on_a_success_status(keyring):
    milvus, lines = _Milvus(answer=b'\x0a\x00\x10\x01'), []

    answer = _grpc_run(milvus, keyring, lines=lines)

    assert answer['ok'] and answer['results'] == [{'ok': True, 'message': 'gRPC OK'}]
    ((request, metadata),) = milvus.seen
    assert request == b'\x0a\x02hi'
    assert metadata['authorization'] == base64.b64encode(KEY.encode()).decode()
    assert len(lines) == 1 and lines[0].startswith('connection test: ')
    assert KEY not in json.dumps(answer) and KEY not in ''.join(lines)


def test_a_grpc_ok_whose_status_field_says_an_error_fails_naming_the_code_only(keyring):
    # common.Status{code: 100} as Connect's first field: Milvus answers an error with gRPC OK
    answer = _grpc_run(_Milvus(answer=b'\x0a\x04\x18\x64\x12\x00'), keyring)

    assert answer['results'] == [{'ok': False, 'code': 'status_field', 'message': 'gRPC OK, but status code 100'}]


def test_a_grpc_error_names_its_status_and_never_the_providers_message(keyring):
    answer = _grpc_run(_Milvus(status=grpc.StatusCode.NOT_FOUND), keyring)

    assert answer['results'] == [{'ok': False, 'code': 'NOT_FOUND', 'message': 'gRPC NOT_FOUND'}]
    assert 'the provider says why' not in json.dumps(answer)


def test_a_grpc_call_the_proxy_refuses_never_reaches_the_provider_and_is_its_refusal(keyring):
    # A cleartext store where private addresses are not allowed: the relay answers itself
    milvus = _Milvus()

    answer = _grpc_run(milvus, keyring, allow_private=False)

    (result,) = answer['results']
    assert result['ok'] is False and 'refusal' in result and milvus.seen == []


def test_a_grpc_test_where_the_proxy_runs_no_grpc_listener_is_not_available(keyring):
    async def run():
        async with _upstream({}, []) as client:
            return await _run(_grpc_type(), 'row-1', [], client=client)

    assert asyncio.run(run())['available'] is False


def test_a_grpc_worker_that_outlives_the_test_is_handed_over_until_it_ends(keyring, monkeypatch):
    # R357: the Test stops waiting at its deadline; the thread runs on to its own, and the caller,
    # handed it, holds the connection's guard until it has ended
    import threading

    finished = threading.Event()

    def slow_call(port, test, timeout, token):
        finished.wait(timeout=5)
        return None, b''

    monkeypatch.setattr(connection_test_module, '_call_grpc', slow_call)
    monkeypatch.setattr(connection_test_module, 'TEST_TOTAL', 0.2)
    keyring.row = AccountRef('row-1', 'user', 'milvus', 'work', '', {'url': 'http://127.0.0.1:1'}, ())
    ctype = _grpc_type()
    handed = []

    def relay_for(identity, types, meter):
        return GrpcRelay(identity=identity, types=types, meter=meter, allow_private=True)

    async def run():
        async with _upstream({}, []) as client:
            answer = await _run(ctype, 'row-1', [], client=client, grpc_relay=relay_for, linger=handed.append)
            (worker,) = handed
            still_running = not worker.done()
            finished.set()
            await worker
            return answer, still_running, worker.done()

    answer, still_running, done_later = asyncio.run(run())
    (result,) = answer['results']
    assert (result['ok'], result['code']) == (False, 'timed_out')
    assert still_running and done_later


# ==== The shipped types' Tests (R121: the save-time probe the converted stores lost) ==============


def test_the_shipped_qdrant_test_asks_a_listed_collection_whether_it_exists_with_the_key(keyring):
    """store_qdrant item 8: one allowed request per listed collection, never the cluster's listing."""
    seen = []
    keyring.row = AccountRef(
        'row-1', 'user', 'qdrant', 'work', '', {'url': 'https://abc.cloud.qdrant.io:6333'}, ('docs',)
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get('api-key')))
        # Streamed, as the relay reads a provider's answer
        return httpx.Response(200, stream=httpx.ByteStream(b'{"result":{"exists":false},"status":"ok"}'))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await _run(fixture_types().get('qdrant'), 'row-1', ['docs'], client=client)

    answer = asyncio.run(run())

    # 200 whether the collection exists yet or not: the URL, the key and the collection's path are proven
    assert answer['ok'] and answer['results'] == [{'scope': 'docs', 'ok': True, 'status': 200, 'message': 'HTTP 200'}]
    assert seen == [('GET', '/collections/docs/exists', KEY)]
    assert KEY not in json.dumps(answer)


def test_the_shipped_qdrant_test_of_a_url_naming_no_port_goes_to_6333(keyring):
    """The Test goes where a run goes: a connection URL with no port reaches Qdrant's 6333 (defaultPort), not 443."""
    seen = []
    keyring.row = AccountRef('row-1', 'user', 'qdrant', 'work', '', {'url': 'https://abc.cloud.qdrant.io'}, ('docs',))

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.url.port, request.url.path))
        return httpx.Response(200, stream=httpx.ByteStream(b'{"result":{"exists":true},"status":"ok"}'))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await _run(fixture_types().get('qdrant'), 'row-1', ['docs'], client=client)

    answer = asyncio.run(run())

    assert answer['ok']
    assert seen == [('abc.cloud.qdrant.io', 6333, '/collections/docs/exists')]


def test_the_shipped_milvus_test_makes_one_connect_call_and_reads_its_status(keyring):
    """store_milvus item 9: Connect, as pymilvus opens a client; Milvus says a wrong key in the status."""
    passed = _grpc_run(_Milvus(answer=b''), keyring, ctype=fixture_types().get('milvus'))
    assert passed['ok'] and passed['results'] == [{'ok': True, 'message': 'gRPC OK'}]
    # An empty ConnectRequest, and the key in the metadata as pymilvus sends it
    milvus = _Milvus(answer=b'\x0a\x02\x08\x05')
    failed = _grpc_run(milvus, keyring, ctype=fixture_types().get('milvus'))
    ((request, metadata),) = milvus.seen
    assert request == b'' and metadata['authorization'] == base64.b64encode(KEY.encode()).decode()
    (result,) = failed['results']
    assert failed['ok'] is False and result['ok'] is False
    # Failed on Milvus's own status, decoded from a gRPC OK; never a call that broke off
    assert result['code'] == 'status_field' and 'status code 5' in result['message']
