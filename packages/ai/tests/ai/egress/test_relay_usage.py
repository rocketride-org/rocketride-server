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
"""

from __future__ import annotations

import asyncio
import gzip
import json
import threading

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ai.egress import http_relay
from ai.egress.catalog import Catalog, Placement, Provider
from ai.egress.core import ProxyCore
from ai.egress.http_relay import create_http_app, create_upstream_client
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label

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
            return Grant(label.control_id, label.account, provider, origin, 'sk-REAL')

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
    catalog = Catalog(
        [Provider('openai', Placement('header', 'authorization', 'Bearer '), usage='openai', include_usage=True)]
    )
    app = create_http_app(identity=Identity(), catalog=catalog, client=client, meter=meter)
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


def test_a_meter_that_fails_never_reaches_the_engine(stack):
    response = httpx.post(
        f'{stack["proxy"]}/h/openai/v1/chat/completions',
        headers=_hooks('boom'),
        content=json.dumps({'model': 'gpt-4o'}),
    )
    assert response.status_code == 200
    assert response.json()['usage']['prompt_tokens'] == 7
    _last(stack)
