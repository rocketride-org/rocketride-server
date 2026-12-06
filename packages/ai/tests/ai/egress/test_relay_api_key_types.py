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
The API-key tool types through the relay (R290): the engine's own key header dropped, the real key written.

Each type is the real one, as the engine resolves it (``credential_types.json``).
Through the relay's app, its upstream client a stand-in for every provider host
(``httpx.MockTransport``), a node's call goes to the type's real https origin
without leaving the test. The engine sends a placeholder where the key goes, as
a provider's SDK does with the key it was handed; the provider sees the real key
in its place, once, and never the placeholder. A call the type's rules refuse
never reaches the provider.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import AsyncIterator, Dict, List, Optional, Tuple

import httpx
import pytest

from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label

from .types_fixture import fixture_schemas, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
TOKEN = 'engine-token-r290-0123456789'
SECRET = 'key-REAL-r290-secret-value'

#: What the engine sends where the key goes: the SDK's own key, never the connection's.
PLACEHOLDER = 'placeholder'

#: Each type: the header its key goes in, the value the provider must see, a call its node makes, and one refused.
CALLS = {
    'exa': ('x-api-key', SECRET, ('POST', '/search'), ('POST', '/contents')),
    'tavily': ('authorization', f'Bearer {SECRET}', ('POST', '/search'), ('POST', '/extract')),
    'crustdata': ('authorization', f'Bearer {SECRET}', ('POST', '/person/search'), ('POST', '/company/enrich')),
    'firecrawl': ('authorization', f'Bearer {SECRET}', ('POST', '/v2/scrape'), ('GET', '/v2/crawl')),
    'apify': (
        'authorization',
        f'Bearer {SECRET}',
        ('GET', '/v2/actor-runs/HG7ML7M8z78YcAPEB/log?stream=1'),
        ('GET', '/v2/users/me'),
    ),
    'reducto': ('authorization', f'Bearer {SECRET}', ('POST', '/parse'), ('POST', '/extract')),
    # an asset's status allowed; the index and task calls the node no longer makes refused (R305)
    'twelvelabs': ('x-api-key', SECRET, ('GET', '/v1.3/assets/6634d4b8'), ('GET', '/v1.3/tasks/6634d4b8')),
    # the raw key, with no Bearer: what Bland's API takes
    'bland': ('authorization', SECRET, ('POST', '/v1/calls/c-1234/analyze'), ('DELETE', '/v1/calls/c-1234')),
    'v0': ('authorization', f'Bearer {SECRET}', ('POST', '/v1/chats/abc/messages'), ('GET', '/v1/chats')),
}

#: The nine types, as the engine resolves them.
TYPES = types_of(**{name: fixture_schemas()[name] for name in CALLS})


class _Identity:
    """Knows one engine, which holds CONTROL; grants each label's account a connection of the type it names."""

    async def engine_for(self, token: str, peer: Optional[str]) -> EngineRef:
        """
        The calling engine.

        Args:
            token: The engine's token.
            peer: Where its connection comes from.

        Returns:
            The engine.
        """
        return EngineRef('e1')

    async def grant(self, engine: EngineRef, label: Label, provider: str) -> Grant:
        """
        The connection behind a label: the type's own fixed origin and the one secret.

        Args:
            engine: The calling engine.
            label: The label the request carries.
            provider: The type its path names.

        Returns:
            The grant.
        """
        return Grant(label.control_id, label.account, provider, TYPES.get(provider).origin, {'apikey': SECRET})


async def _relay(
    provider: str,
    method: str,
    path: str,
    headers: Dict[str, str],
    content: Optional[AsyncIterator[bytes]] = None,
) -> Tuple[httpx.Response, List[Tuple[httpx.Request, bytes]]]:
    """
    One request through the relay's app as the engine holding CONTROL.

    Args:
        provider: The type, which the path names (``/h/<type>``).
        method: The request's method.
        path: The node's path under the type's client base (clientBase included).
        headers: The request's own headers; the client hooks' are added.
        content: The body, streamed in chunks; none by default.

    Returns:
        The engine's response, and each request that reached the stand-in upstream with its body.
    """
    seen: List[Tuple[httpx.Request, bytes]] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        # Step 1: the whole body, read as a real transport sends it
        body = await request.aread()
        seen.append((request, body))
        return httpx.Response(
            200, headers={'content-type': 'application/json'}, stream=httpx.ByteStream(b'{"ok": true}')
        )

    # Step 2: the relay's app, its upstream the stand-in, called as the engine calls it
    hooks = {'x-rr-engine': TOKEN, 'x-rr-credential': str(Label(CONTROL, 'n_1')), **headers}
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        app = create_http_app(identity=_Identity(), types=TYPES, client=client)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
            response = await engine.request(method, f'/h/{provider}{path}', headers=hooks, content=content)
            return response, seen


@pytest.mark.parametrize('name', sorted(CALLS))
def test_a_tool_call_reaches_the_types_origin_with_the_real_key_in_place_of_the_engines(name):
    header, written, (method, path), _ = CALLS[name]
    response, seen = asyncio.run(_relay(name, method, path, {header: PLACEHOLDER}))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == f'{TYPES.get(name).origin}{path}'
    # the real key, exactly as the type writes it, once; the engine's value and the hooks gone
    assert sent.headers.get_list(header) == [written]
    assert PLACEHOLDER not in str(sent.headers.raw)
    assert 'x-rr-credential' not in sent.headers and 'x-rr-engine' not in sent.headers


@pytest.mark.parametrize('name', sorted(CALLS))
def test_a_tool_call_with_no_key_header_of_its_own_gets_the_real_key(name):
    header, written, (method, path), _ = CALLS[name]
    response, seen = asyncio.run(_relay(name, method, path, {}))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert sent.headers.get_list(header) == [written]


def test_bland_gets_the_raw_key_with_no_bearer():
    response, seen = asyncio.run(_relay('bland', 'POST', '/v1/calls', {'authorization': f'Bearer {PLACEHOLDER}'}))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert sent.headers.get_list('authorization') == [SECRET]
    assert 'bearer' not in sent.headers['authorization'].lower()


@pytest.mark.parametrize('name', sorted(CALLS))
def test_a_tool_call_the_types_rules_refuse_never_reaches_the_provider(name):
    header, _, _, (method, path) = CALLS[name]
    response, seen = asyncio.run(_relay(name, method, path, {header: PLACEHOLDER}))
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert SECRET not in response.text and seen == []


def test_a_twelvelabs_multipart_upload_larger_than_a_chunk_reaches_the_provider_whole():
    # A video asset's direct upload: 1 MiB of file in a multipart body, streamed in 64 KiB chunks
    boundary = 'r290-boundary-0123456789'
    video = bytes(range(256)) * 4096
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="method"\r\n\r\ndirect\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="clip.mp4"\r\n'
            'Content-Type: video/mp4\r\n\r\n'
        ).encode()
        + video
        + f'\r\n--{boundary}--\r\n'.encode()
    )
    assert len(video) == 1024 * 1024

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 64 * 1024):
            yield body[start : start + 64 * 1024]

    headers = {'x-api-key': PLACEHOLDER, 'content-type': f'multipart/form-data; boundary={boundary}'}
    response, seen = asyncio.run(_relay('twelvelabs', 'POST', '/v1.3/assets', headers, chunks()))
    assert response.status_code == 200
    ((sent, received),) = seen
    assert str(sent.url) == 'https://api.twelvelabs.io/v1.3/assets'
    assert len(received) == len(body) and hashlib.sha256(received).digest() == hashlib.sha256(body).digest()
    assert sent.headers['content-type'] == f'multipart/form-data; boundary={boundary}'
    assert sent.headers.get_list('x-api-key') == [SECRET]
