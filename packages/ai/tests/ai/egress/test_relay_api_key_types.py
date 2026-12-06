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
    # 342's conversions. DeepL's own scheme, never Bearer
    'deepl': ('authorization', f'DeepL-Auth-Key {SECRET}', ('POST', '/v2/translate'), ('POST', '/v2/document')),
    'landing_ai': ('authorization', f'Bearer {SECRET}', ('POST', '/v1/ade/extract'), ('POST', '/v1/ade/parse/jobs')),
    'llamaparse': (
        'authorization',
        f'Bearer {SECRET}',
        ('GET', '/api/parsing/job/j-1/result/markdown'),
        ('GET', '/api/v1/projects'),
    ),
    'notion': ('authorization', f'Bearer {SECRET}', ('PATCH', '/v1/blocks/b-1/children'), ('DELETE', '/v1/blocks/b-1')),
    # the raw request tool reaches any path, by any of its six methods and no other
    'gohighlevel': (
        'authorization',
        f'Bearer {SECRET}',
        ('GET', '/contacts/?locationId=l-1'),
        ('OPTIONS', '/contacts/'),
    ),
    # a key held: written as for any other type; its status poll names the cognify pipeline only
    'cognee': (
        'x-api-key',
        SECRET,
        ('GET', '/api/v1/datasets/status?dataset=d-1&pipeline=cognify_pipeline'),
        ('GET', '/api/v1/datasets/status?dataset=d-1&pipeline=memify_pipeline'),
    ),
    # the key; its org id, the other header, is checked on its own below. A write takes ?wait and nothing else
    'xtrace': ('x-api-key', SECRET, ('POST', '/v1/memories?wait=true'), ('POST', '/v1/memories?wait=true&debug=1')),
}

#: The sixteen types, as the engine resolves them.
TYPES = types_of(**{name: fixture_schemas()[name] for name in CALLS})

#: The Cognee server a cognee connection names: its type's origin is the connection's url.
COGNEE_URL = 'https://cognee.example.internal'

#: The org id an xtrace connection holds, a plain field its type writes into a header of its own.
ORG_ID = 'org_r290_0123456789'

#: Each type's plain fields, beside the one secret.
FIELDS = {'xtrace': {'orgId': ORG_ID}}


def _origin(provider: str) -> str:
    """
    Where a connection of the type sends its calls when it names no region or endpoint of its own.

    Args:
        provider: The type.

    Returns:
        Its fixed origin, its first region's, or (cognee's ``$url``) the Cognee server's.
    """
    ctype = TYPES.get(provider)
    if ctype.regions:
        return ctype.regions[0].origin
    return ctype.origin or COGNEE_URL


class _Identity:
    """Knows one engine, which holds CONTROL; grants each label's account a connection of the type it names."""

    def __init__(self, secrets: Optional[Dict[str, str]] = None, fields: Optional[Dict[str, str]] = None) -> None:
        """
        Args:
            secrets: The connection's secret fields; the one key by default.
            fields: Its plain fields; its type's own (:data:`FIELDS`) by default.
        """
        self.secrets = secrets
        self.fields = fields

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
        The connection behind a label: the type's own origin (:func:`_origin`), the one secret and its plain fields.

        Args:
            engine: The calling engine.
            label: The label the request carries.
            provider: The type its path names.

        Returns:
            The grant.
        """
        secrets = {'apikey': SECRET} if self.secrets is None else self.secrets
        fields = FIELDS.get(provider, {}) if self.fields is None else self.fields
        return Grant(label.control_id, label.account, provider, _origin(provider), secrets, (), fields)


async def _relay(
    provider: str,
    method: str,
    path: str,
    headers: Dict[str, str],
    content: Optional[AsyncIterator[bytes]] = None,
    identity: Optional[_Identity] = None,
) -> Tuple[httpx.Response, List[Tuple[httpx.Request, bytes]]]:
    """
    One request through the relay's app as the engine holding CONTROL.

    Args:
        provider: The type, which the path names (``/h/<type>``).
        method: The request's method.
        path: The node's path under the type's client base (clientBase included).
        headers: The request's own headers; the client hooks' are added.
        content: The body, streamed in chunks; none by default.
        identity: What grants the connection; one holding the key and its type's plain fields by default.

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
        app = create_http_app(identity=identity or _Identity(), types=TYPES, client=client)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
            response = await engine.request(method, f'/h/{provider}{path}', headers=hooks, content=content)
            return response, seen


@pytest.mark.parametrize('name', sorted(CALLS))
def test_a_tool_call_reaches_the_types_origin_with_the_real_key_in_place_of_the_engines(name):
    header, written, (method, path), _ = CALLS[name]
    response, seen = asyncio.run(_relay(name, method, path, {header: PLACEHOLDER}))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == f'{_origin(name)}{path}'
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


def test_deepl_gets_the_key_after_its_own_scheme_in_place_of_the_engines_bearer():
    response, seen = asyncio.run(
        _relay('deepl', 'POST', '/v2/write/rephrase', {'authorization': f'Bearer {PLACEHOLDER}'})
    )
    assert response.status_code == 200
    ((sent, _),) = seen
    assert sent.headers.get_list('authorization') == [f'DeepL-Auth-Key {SECRET}']


@pytest.mark.parametrize('method', ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'])
def test_gohighlevels_raw_request_reaches_any_path_on_its_host_by_each_of_its_methods(method):
    response, seen = asyncio.run(
        _relay('gohighlevel', method, '/opportunities/o-1/followers', {'authorization': f'Bearer {PLACEHOLDER}'})
    )
    assert response.status_code == 200
    ((sent, _),) = seen
    assert sent.method == method
    assert str(sent.url) == 'https://services.leadconnectorhq.com/opportunities/o-1/followers'
    assert sent.headers.get_list('authorization') == [f'Bearer {SECRET}']


@pytest.mark.parametrize('engines', [{'x-api-key': PLACEHOLDER, 'x-org-id': PLACEHOLDER}, {}], ids=['sent', 'none'])
def test_xtrace_gets_its_key_and_its_org_id_each_in_its_own_header(engines):
    response, seen = asyncio.run(_relay('xtrace', 'POST', '/v1/memories/search', engines))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == 'https://api.production.xtrace.ai/v1/memories/search'
    # each once, as the type writes it: the key secret, the org id a plain field
    assert sent.headers.get_list('x-api-key') == [SECRET]
    assert sent.headers.get_list('x-org-id') == [ORG_ID]
    assert PLACEHOLDER not in str(sent.headers.raw)


def test_an_xtrace_connection_with_no_org_id_is_refused_naming_the_field_and_nothing_is_sent():
    # The org id's placement is not optional: no request goes without it
    identity = _Identity(fields={})
    response, seen = asyncio.run(
        _relay('xtrace', 'POST', '/v1/memories/search', {'x-api-key': PLACEHOLDER}, identity=identity)
    )
    assert response.status_code == 403 and response.json()['error'] == 'credential_incomplete'
    assert 'orgId' in response.text and SECRET not in response.text and seen == []


@pytest.mark.parametrize('engines', [{'x-api-key': PLACEHOLDER}, {}], ids=['sent', 'none'])
def test_a_keyless_cognee_sends_no_key_header_the_engines_dropped_all_the_same(engines):
    # cognee's placement is optional: a connection holding no key sends no x-api-key at all
    identity = _Identity(secrets={})
    response, seen = asyncio.run(_relay('cognee', 'POST', '/api/v1/recall', engines, identity=identity))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == f'{COGNEE_URL}/api/v1/recall'
    assert 'x-api-key' not in sent.headers
    assert PLACEHOLDER not in str(sent.headers.raw)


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
