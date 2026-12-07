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
End-to-end tests of the relay's metering, over real sockets: the usage taps,
``include_usage``, the encodings a tap can read, redirects, and a meter that is
told even when the engine hangs up or the relay fails after the provider answered.
The hang-ups no socket can stage on cue (at the response's start, at a given
chunk) drive the relay's ASGI app directly.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import threading
import time

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ai.connections.upstream import create_upstream_client
from ai.egress import http_relay
from ai.egress.core import ProxyCore
from ai.egress.destination import DestinationRefused
from ai.egress.http_relay import Traffic, create_http_app
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label
from ai.egress.usage import Usage

from .types_fixture import BEARER, bearer, kind, types_of

HEX = '0123456789abcdef0123456789abcdef'
TOKEN = 'engine-token-1'


def _hooks(account='work'):
    return {'x-rr-credential': str(Label(HEX, account)), 'x-rr-engine': TOKEN}


def _sse(*bodies):
    return b''.join(f'data: {b if isinstance(b, str) else json.dumps(b)}\n\n'.encode() for b in bodies)


STREAM_WITH_USAGE = _sse(
    {'model': 'gpt-4o-mini', 'choices': [{'delta': {'content': 'Hi'}}], 'usage': None},
    {'model': 'gpt-4o-mini', 'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 2}},
    '[DONE]',
)


def _upstream(origin_box):
    app = FastAPI()

    @app.post('/v1/chat/completions')
    async def chat(request: Request):
        body = json.loads(await request.body())
        saw = body.get('stream_options', {}).get('include_usage') is True
        if body.get('stream'):
            stream = STREAM_WITH_USAGE if saw else _sse({'model': 'gpt-4o-mini', 'choices': []}, '[DONE]')
            return Response(stream, media_type='text/event-stream', headers={'x-saw-include-usage': str(saw)})
        return JSONResponse(
            {'model': 'gpt-4o', 'usage': {'prompt_tokens': 7, 'completion_tokens': 3}},
            headers={'x-saw-include-usage': str(saw)},
        )

    @app.post('/v1/responses')
    async def responses(request: Request):
        body = json.loads(await request.body())
        return Response(
            _sse({'type': 'response.completed'}),
            media_type='text/event-stream',
            headers={'x-saw-stream-options': str('stream_options' in body)},
        )

    @app.get('/v1/gzip-sse')
    async def gzip_sse():
        return Response(
            gzip.compress(STREAM_WITH_USAGE),
            media_type='text/event-stream',
            headers={'content-encoding': 'gzip'},
        )

    @app.get('/v1/accept-encoding')
    async def accept_encoding(request: Request):
        return JSONResponse({'accept-encoding': request.headers.get('accept-encoding')})

    @app.get('/v1/redirect/{kind}')
    async def redirect(kind: str):
        location = {
            'own': f'{origin_box[0]}/v1/after?x=1',
            # the origin's own host, on the origin's scheme
            'scheme-relative': f'{origin_box[0].split(":", 1)[1]}/v1/after?x=1',
            'scheme-relative-away': '//elsewhere.example/x',
            'root': '/v1/root',
            'relative': 'next',
            'away': 'https://elsewhere.example/x',
            # parsed by httpx, refused by urlsplit
            'broken': 'http://a]b/x',
        }[kind]
        return Response(status_code=302, headers={'location': location})

    @app.get('/v1/slow-sse')
    async def slow_sse():
        async def events():
            yield b'data: {"model": "m"}\n\n'
            await asyncio.sleep(30)
            yield b'data: never\n\n'

        return StreamingResponse(events(), media_type='text/event-stream')

    return app


@pytest.fixture(scope='module')
def stack():
    core = ProxyCore(workers=2, name='egress-usage-test')
    core.start()
    origin_box = ['']
    upstream = core.add_http_app('upstream', _upstream(origin_box), '127.0.0.1')
    origin = f'http://127.0.0.1:{upstream.port}'
    origin_box[0] = origin

    class Identity:
        async def engine_for(self, token, peer):
            if token != TOKEN:
                raise IdentityError(401, 'unknown_engine', 'no')
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            return Grant(label.control_id, label.account, provider, origin, {'apikey': 'sk-REAL'})

    metered = []
    told = threading.Event()

    def meter(grant, traffic):
        metered.append((grant, traffic))
        told.set()
        if grant.account == 'boom':
            raise RuntimeError('a meter that fails')

    async def make_client():
        return create_upstream_client(http2=False)

    client = core.call(make_client(), 5)
    types = types_of(openai=bearer(usage='openai', includeUsage=True))
    app = create_http_app(identity=Identity(), types=types, client=client, meter=meter)
    proxy = core.add_http_app('http', app, '127.0.0.1')
    try:
        yield {'proxy': f'http://127.0.0.1:{proxy.port}', 'metered': metered, 'told': told, 'origin': origin}
    finally:
        core.call(client.aclose(), 5)
        core.stop()


def _last(stack):
    """The traffic of the last request, once the meter has been told."""
    assert stack['told'].wait(10)
    stack['told'].clear()
    return stack['metered'][-1][1]


def test_a_json_response_is_metered_with_its_usage_and_bytes(stack):
    body = json.dumps({'model': 'gpt-4o', 'messages': []})
    response = httpx.post(f'{stack["proxy"]}/h/openai/v1/chat/completions', headers=_hooks(), content=body)
    assert response.headers['x-saw-include-usage'] == 'False'
    traffic = _last(stack)
    assert traffic.status == 200
    assert (traffic.usage.input, traffic.usage.output, traffic.usage.model) == (7, 3, 'gpt-4o')
    assert traffic.bytes_out == len(body)
    assert traffic.bytes_in == len(response.content)
    assert traffic.counters()['llm.input:openai:gpt-4o'] == 7
    assert traffic.counters()['egress.bytes_in:openai'] == len(response.content)


def test_a_streaming_request_is_asked_for_its_usage_and_metered(stack):
    body = json.dumps({'model': 'gpt-4o-mini', 'stream': True, 'messages': []})
    with httpx.stream(
        'POST',
        f'{stack["proxy"]}/h/openai/v1/chat/completions',
        headers={**_hooks(), 'content-type': 'application/json'},
        content=body,
    ) as response:
        assert response.headers['x-saw-include-usage'] == 'True'
        relayed = b''.join(response.iter_raw())
    assert relayed == STREAM_WITH_USAGE  # the engine sees the provider's own stream
    traffic = _last(stack)
    assert (traffic.usage.input, traffic.usage.output) == (12, 2)
    # the body sent upstream is the rewritten one, with include_usage added
    assert traffic.bytes_out > len(body)


def test_a_responses_stream_is_never_asked_for_include_usage(stack):
    # the Responses API refuses stream_options.include_usage with a 400
    body = json.dumps({'model': 'gpt-4o-mini', 'stream': True, 'input': 'hi'})
    response = httpx.post(
        f'{stack["proxy"]}/h/openai/v1/responses',
        headers={**_hooks(), 'content-type': 'application/json'},
        content=body,
    )
    assert response.headers['x-saw-stream-options'] == 'False'
    assert _last(stack).bytes_out == len(body)  # sent on as it came


def test_a_gzip_stream_is_relayed_as_it_came_and_still_metered(stack):
    with httpx.stream('GET', f'{stack["proxy"]}/h/openai/v1/gzip-sse', headers=_hooks()) as response:
        assert response.headers['content-encoding'] == 'gzip'
        decoded = b''.join(response.iter_bytes())
    assert decoded == STREAM_WITH_USAGE
    assert _last(stack).usage.output == 2


@pytest.mark.parametrize(
    'sent, expected',
    [('gzip, deflate, br, zstd', 'gzip, deflate'), ('br', 'identity'), ('gzip;q=1.0, br;q=0.8', 'gzip;q=1.0')],
)
def test_only_encodings_a_tap_can_read_are_asked_for(stack, sent, expected):
    response = httpx.get(f'{stack["proxy"]}/h/openai/v1/accept-encoding', headers={**_hooks(), 'accept-encoding': sent})
    assert response.json()['accept-encoding'] == expected
    _last(stack)


@pytest.mark.parametrize(
    'kind, expected',
    [
        ('own', '{proxy}/h/openai/v1/after?x=1'),
        ('scheme-relative', '{proxy}/h/openai/v1/after?x=1'),
        ('scheme-relative-away', '//elsewhere.example/x'),
        ('root', '/h/openai/v1/root'),
        ('relative', 'next'),
        ('away', 'https://elsewhere.example/x'),
        ('broken', 'http://a]b/x'),  # does not parse: relayed as it came
    ],
)
def test_a_redirect_on_the_accounts_origin_comes_back_through_the_proxy(stack, kind, expected):
    response = httpx.get(f'{stack["proxy"]}/h/openai/v1/redirect/{kind}', headers=_hooks())
    assert response.status_code == 302
    assert response.headers['location'] == expected.format(proxy=stack['proxy'])
    _last(stack)


def test_a_failure_after_the_provider_answered_still_releases_and_meters(stack, monkeypatch):
    def fail(headers):
        raise RuntimeError('a header the relay cannot handle')

    monkeypatch.setattr(http_relay, '_response_headers', fail)
    response = httpx.get(f'{stack["proxy"]}/h/openai/v1/accept-encoding', headers=_hooks())
    assert response.status_code == 500
    # told only after the upstream response was closed
    traffic = _last(stack)
    assert (traffic.status, traffic.bytes_in) == (200, 0)


def test_a_tap_that_fails_to_finish_costs_the_usage_not_the_meter(stack, monkeypatch):
    class Tap:
        def feed(self, chunk):
            pass

        def finish(self):
            raise ValueError('a tap that fails')

    monkeypatch.setattr(http_relay, 'make_tap', lambda *args: Tap())
    response = httpx.get(f'{stack["proxy"]}/h/openai/v1/accept-encoding', headers=_hooks())
    assert response.status_code == 200
    traffic = _last(stack)
    assert traffic.usage is None
    assert traffic.bytes_in == len(response.content)


def test_an_engine_that_hangs_up_is_still_metered(stack):
    with httpx.stream('GET', f'{stack["proxy"]}/h/openai/v1/slow-sse', headers=_hooks(), timeout=10) as response:
        first = next(response.iter_raw())
        assert first.startswith(b'data:')
    # the engine is gone; the upstream is released and the meter told anyway
    traffic = _last(stack)
    assert traffic.bytes_in >= len(first)
    assert traffic.usage is None


def test_the_traffic_names_the_control_node_and_engine_of_the_request(stack):
    # the control and node from the grant, the engine as the identity recognised it
    before = time.time()
    response = httpx.post(
        f'{stack["proxy"]}/h/openai/v1/chat/completions?trace=1',
        headers=_hooks(),
        content=json.dumps({'model': 'gpt-4o'}),
    )
    assert response.status_code == 200
    traffic = _last(stack)
    assert (traffic.control_id, traffic.node_id, traffic.engine_id) == (f'=control/{HEX}', 'work', 'e1')
    assert (traffic.method, traffic.origin, traffic.path) == ('POST', stack['origin'], '/v1/chat/completions')
    assert before <= traffic.started <= time.time()
    assert traffic.duration > 0


def test_the_counters_use_the_plans_names(stack):
    body = json.dumps({'model': 'gpt-4o', 'messages': []})
    response = httpx.post(f'{stack["proxy"]}/h/openai/v1/chat/completions', headers=_hooks(), content=body)
    assert _last(stack).counters() == {
        'llm.input:openai:gpt-4o': 7,
        'llm.output:openai:gpt-4o': 3,
        'egress.bytes_out:openai': len(body),
        'egress.bytes_in:openai': len(response.content),
    }


def test_every_quantity_has_its_plan_name_and_a_zero_is_left_out():
    usage = Usage('anthropic', 'claude-sonnet', input=1, output=2, cache_read=3, cache_write=4)
    assert Traffic('anthropic', 200, bytes_out=10, usage=usage).counters() == {
        'llm.input:anthropic:claude-sonnet': 1,
        'llm.output:anthropic:claude-sonnet': 2,
        'llm.cache_read:anthropic:claude-sonnet': 3,
        'llm.cache_write:anthropic:claude-sonnet': 4,
        'egress.bytes_out:anthropic': 10,
    }
    # a model the provider did not name is "unknown"; no usage is bytes only
    assert Traffic('openai', 200, usage=Usage('openai', input=5)).counters() == {'llm.input:openai:unknown': 5}
    assert Traffic('openai', 200, bytes_in=9).counters() == {'egress.bytes_in:openai': 9}


def test_a_meter_that_fails_never_reaches_the_engine(stack):
    response = httpx.post(
        f'{stack["proxy"]}/h/openai/v1/chat/completions',
        headers=_hooks('boom'),
        content=json.dumps({'model': 'gpt-4o'}),
    )
    assert response.status_code == 200
    assert response.json()['usage']['prompt_tokens'] == 7
    _last(stack)


# ==== Hang-ups staged on the ASGI interface ===========================================

JSON_WITH_USAGE = json.dumps({'model': 'gpt-4o', 'usage': {'prompt_tokens': 7, 'completion_tokens': 3}}).encode()


class _ProviderBody(httpx.AsyncByteStream):
    """The provider's response body, in one chunk; records whether the relay closed it."""

    def __init__(self) -> None:
        self.closed = 0

    async def __aiter__(self):
        yield JSON_WITH_USAGE

    async def aclose(self) -> None:
        self.closed += 1


async def _relay_directly(mode):
    """
    One request through the relay's ASGI app, with an engine that ends as ``mode`` says.

    Modes: ``normal``; ``start fails`` (the response start's send raises, as
    a socket gone under an ASGI 2.4 server does); ``start cancelled`` (the
    task is cancelled while that send waits); ``gone`` (an ASGI 2.3 server,
    as uvicorn is, reports the disconnect before the start is sent);
    ``body fails`` (the send of the provider's chunk raises).

    Returns:
        (the provider's body, the meter's traffic list, the messages the engine got, what the app raised)
    """
    provider_body = _ProviderBody()

    async def provider(request):
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=provider_body)

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            return Grant(label.control_id, label.account, provider, 'https://provider.example', {'apikey': 'sk-REAL'})

    metered = []
    client = httpx.AsyncClient(transport=httpx.MockTransport(provider))
    app = create_http_app(
        identity=Identity(),
        types=types_of(openai=bearer(usage='openai')),
        client=client,
        meter=lambda grant, traffic: metered.append(traffic),
    )
    scope = {
        'type': 'http',
        'asgi': {'version': '3.0', 'spec_version': '2.3' if mode == 'gone' else '2.4'},
        'http_version': '1.1',
        'method': 'GET',
        'scheme': 'http',
        'path': '/h/openai/v1/models',
        'raw_path': b'/h/openai/v1/models',
        'query_string': b'',
        'root_path': '',
        'headers': [(b'host', b'proxy.test')] + [(k.encode(), v.encode()) for k, v in _hooks().items()],
        'client': ('127.0.0.1', 50000),
        'server': ('proxy.test', 80),
    }
    received = []
    at_start = asyncio.Event()
    never = asyncio.Event()

    async def receive():
        received.append(None)
        if len(received) == 1:
            return {'type': 'http.request', 'body': b'', 'more_body': False}
        if mode == 'gone':
            return {'type': 'http.disconnect'}
        await never.wait()

    sent = []

    async def send(message):
        if message['type'] == 'http.response.start' and mode in ('start fails', 'start cancelled', 'gone'):
            at_start.set()
            if mode == 'start fails':
                raise OSError('the engine hung up')
            await never.wait()
        if message['type'] == 'http.response.body' and message['body'] and mode == 'body fails':
            raise OSError('the engine hung up')
        sent.append(message)

    # what the app raised is part of the result, cancellation included
    raised = None
    task = asyncio.ensure_future(app(scope, receive, send))
    try:
        if mode == 'start cancelled':
            await asyncio.wait_for(at_start.wait(), 5)
            task.cancel()
        await task
    except BaseException as error:
        raised = error
    await client.aclose()
    return provider_body, metered, sent, raised


def test_a_relayed_response_is_released_and_metered_once():
    provider_body, metered, sent, raised = asyncio.run(_relay_directly('normal'))
    assert raised is None
    assert b''.join(m.get('body', b'') for m in sent) == JSON_WITH_USAGE
    assert provider_body.closed == 1
    assert len(metered) == 1
    assert (metered[0].usage.input, metered[0].usage.output) == (7, 3)


@pytest.mark.parametrize('mode', ['start fails', 'start cancelled', 'gone'])
def test_an_engine_gone_before_the_response_starts_still_releases_and_meters(mode):
    # the body never started, so only the response itself can release the upstream
    provider_body, metered, sent, raised = asyncio.run(_relay_directly(mode))
    if mode == 'start cancelled':
        assert isinstance(raised, asyncio.CancelledError)  # cancellation still propagates
    assert sent == []
    assert provider_body.closed == 1
    assert len(metered) == 1
    assert (metered[0].status, metered[0].bytes_in) == (200, 0)


def test_the_usage_in_a_chunk_the_engine_hung_up_on_is_still_metered():
    # the generator is closed where it waits at the yield: the chunk was read first
    provider_body, metered, sent, raised = asyncio.run(_relay_directly('body fails'))
    assert raised is not None
    assert provider_body.closed == 1
    assert len(metered) == 1
    assert metered[0].bytes_in == len(JSON_WITH_USAGE)
    assert (metered[0].usage.input, metered[0].usage.output) == (7, 3)


# ==== The audit line, and a request whose upstream was not reached ====================

SECRET = 'sk-REAL-audit'


async def _through(provider, path, *, auth, origin, headers=None, content=None, include_usage=False):
    """
    One POST through the relay's app, the provider a stand-in transport.

    Returns:
        (the engine's response, what the meter was told, the URLs the provider saw)
    """
    seen = []

    class Upstream(httpx.AsyncBaseTransport):
        """The provider as a real transport has it: a refusal before connecting reads none of the body."""

        async def handle_async_request(self, request):
            seen.append(str(request.url))
            response = await provider(request)
            # Answered: the request body was on the wire before the answer came
            await request.aread()
            return response

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e7')

        async def grant(self, engine, label, name):
            return Grant(label.control_id, label.account, name, origin, {'apikey': SECRET})

    metered = []
    client = httpx.AsyncClient(transport=Upstream())
    app = create_http_app(
        identity=Identity(),
        types=types_of(acme=kind(auth, usage='openai', includeUsage=include_usage)),
        client=client,
        meter=lambda grant, traffic: metered.append(traffic),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
        response = await engine.post(path, headers=headers or {}, content=content)
    await client.aclose()
    return response, metered, seen


def test_the_audit_line_holds_no_key_label_query_header_or_body():
    # the key in the query, an origin with user info, a label in the path and
    # the query: none of it reaches the line
    label = str(Label(HEX, 'work'))

    async def provider(request):
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=_ProviderBody())

    response, metered, seen = asyncio.run(
        _through(
            provider,
            f'/h/acme/v1/{label}/items?key={label}&q=private-query',
            auth=[{'type': 'query', 'name': 'key', 'value': '$apikey'}],
            origin='https://someone:origin-password@provider.example/base',
            headers={'x-rr-engine': TOKEN, 'x-private': 'private-header'},
            content=b'private-body',
        )
    )
    assert response.status_code == 200
    assert f'key={SECRET}' in seen[0]  # the key did go upstream, in the query

    (traffic,) = metered
    line = traffic.audit()
    for hidden in (
        SECRET,
        label,
        'origin-password',
        'someone',
        'private-query',
        'private-header',
        'private-body',
        TOKEN,
    ):
        assert hidden not in line
    assert '?' not in line and '\n' not in line
    assert line.startswith('time=')
    for field in (
        f'control==control/{HEX}',
        'node=work',
        'engine=e7',
        'provider=acme',
        'method=POST',
        'origin=https://provider.example',
        'path=/base/v1/<label>/items',
        'status=200',
        'bytes_out=12',
        f'bytes_in={len(response.content)}',
        'usage=gpt-4o/in:7/out:3/cache_read:0/cache_write:0',
    ):
        assert field in line.split(' ')


def test_a_model_name_cannot_break_the_audit_line():
    usage = Usage('openai', 'gpt\nforged=1 x', input=1)
    line = Traffic('openai', 200, usage=usage, started=time.time()).audit()
    assert '\n' not in line and 'usage=gpt_forged=1_x/in:1/' in line


@pytest.mark.parametrize(
    'failure, status',
    [
        (httpx.ConnectError('refused'), 502),
        (httpx.ReadTimeout('slow'), 504),
        (DestinationRefused('a private address'), 403),
    ],
)
def test_an_upstream_not_reached_is_still_metered_with_the_proxys_status(failure, status):
    async def provider(request):
        raise failure

    response, metered, _ = asyncio.run(
        _through(
            provider,
            '/h/acme/v1/items',
            auth=BEARER,
            origin='https://provider.example',
            headers={'x-rr-credential': str(Label(HEX, 'work')), 'x-rr-engine': TOKEN},
            content=b'{}',
        )
    )
    assert response.status_code == status
    (traffic,) = metered
    assert (traffic.status, traffic.usage, traffic.bytes_in) == (status, None, 0)
    assert (traffic.control_id, traffic.node_id, traffic.engine_id) == (f'=control/{HEX}', 'work', 'e7')
    assert f'status={status}' in traffic.audit()


def test_a_prepared_body_refused_before_sending_counts_no_bytes_out():
    # An include_usage request's body is prepared whole; refused before the
    # provider has it, none of it went out
    async def provider(request):
        raise DestinationRefused('a private address')

    response, metered, _ = asyncio.run(
        _through(
            provider,
            '/h/acme/v1/chat/completions',
            auth=BEARER,
            origin='https://provider.example',
            headers={
                'x-rr-credential': str(Label(HEX, 'work')),
                'x-rr-engine': TOKEN,
                'content-type': 'application/json',
            },
            content=b'{"model": "gpt-4o", "stream": true, "messages": []}',
            include_usage=True,
        )
    )
    assert response.status_code == 403
    (traffic,) = metered
    assert traffic.bytes_out == 0


def test_a_prepared_body_the_upstream_took_before_failing_is_counted():
    # Read whole, then the provider hangs up before answering: the body went out all the same
    body = b'{"model": "gpt-4o", "messages": []}'

    async def provider(request):
        await request.aread()
        raise httpx.RemoteProtocolError('the server hung up before answering')

    response, metered, _ = asyncio.run(
        _through(
            provider,
            '/h/acme/v1/chat/completions',
            auth=BEARER,
            origin='https://provider.example',
            headers={
                'x-rr-credential': str(Label(HEX, 'work')),
                'x-rr-engine': TOKEN,
                'content-type': 'application/json',
            },
            content=body,
            include_usage=True,
        )
    )
    assert response.status_code == 502
    (traffic,) = metered
    assert traffic.bytes_out == len(body)
