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
    # The third nodes delivery's. Elasticsearch's Encoded key after ApiKey, never re-encoded; a
    # cluster call refused
    'elasticsearch': ('authorization', f'ApiKey {SECRET}', ('POST', '/docs/_count'), ('PUT', '/_cluster/settings')),
    # a personal access token as Bearer; an App call refused
    'github': ('authorization', f'Bearer {SECRET}', ('GET', '/repos/o/r/issues?state=open'), ('GET', '/app')),
    # a bot token as Bearer, under the /api client base; a method the node never calls refused
    'slack': ('authorization', f'Bearer {SECRET}', ('POST', '/api/chat.postMessage'), ('POST', '/api/chat.delete')),
    # the pattern PR's tool_oura: the ring owner's access token as Bearer, under the /v2 client base; a webhook
    # subscription refused
    'oura': (
        'authorization',
        f'Bearer {SECRET}',
        ('GET', '/v2/usercollection/daily_sleep?start_date=2026-07-01&end_date=2026-07-08'),
        ('GET', '/v2/webhook/subscription'),
    ),
}

#: The twenty types, as the engine resolves them; microsoft_users, whose token the proxy mints, beside them.
TYPES = types_of(**{name: fixture_schemas()[name] for name in (*CALLS, 'microsoft_users')})

#: The Cognee server a cognee connection names: its type's origin is the connection's url.
COGNEE_URL = 'https://cognee.example.internal'

#: The org id an xtrace connection holds, a plain field its type writes into a header of its own.
ORG_ID = 'org_r290_0123456789'

#: Each type's plain fields, beside the one secret.
FIELDS = {'xtrace': {'orgId': ORG_ID}}

#: The Elastic Cloud deployment an elasticsearch connection names: its type's origin is the connection's url.
ELASTICSEARCH_URL = 'https://docs-r290.es.us-east-1.aws.elastic.cloud:9243'

#: The field each type keeps its key in, where it is not ``apikey``.
SECRET_FIELDS = {'github': 'pat', 'slack': 'token', 'oura': 'token'}

#: A microsoft_users connection: its tenant and client (plain), its client secret, and the users it lists.
TENANT = 'contoso.onmicrosoft.com'
CLIENT = '11111111-2222-3333-4444-555555555555'
CLIENT_SECRET = 'Zq8~client-secret-r290-0123456789'
MINTED = 'eyJ0eXAiOiJKV1QiLCJhbGciOiJSUzI1NiJ9.minted-r290'  # gitleaks:allow (a stand-in token)
USERS = ('alice@contoso.com',)


def _origin(provider: str) -> str:
    """
    Where a connection of the type sends its calls when it names no region or endpoint of its own.

    Args:
        provider: The type.

    Returns:
        Its fixed origin, its first region's, or (a ``$url`` type's) the Cognee server's or the
        Elastic Cloud deployment's.
    """
    ctype = TYPES.get(provider)
    if ctype.regions:
        return ctype.regions[0].origin
    return ctype.origin or {'cognee': COGNEE_URL, 'elasticsearch': ELASTICSEARCH_URL}[provider]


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
        The connection behind a label: the type's own origin (:func:`_origin`), the one secret in its field and its
        plain fields.

        A microsoft_users connection holds its app's tenant, client and secret
        instead, and the users it lists.

        Args:
            engine: The calling engine.
            label: The label the request carries.
            provider: The type its path names.

        Returns:
            The grant.
        """
        if provider == 'microsoft_users':
            return Grant(
                label.control_id,
                label.account,
                provider,
                _origin(provider),
                {'clientSecret': CLIENT_SECRET},
                fields={'tenantId': TENANT, 'clientId': CLIENT},
                targets=USERS,
            )
        secrets = {SECRET_FIELDS.get(provider, 'apikey'): SECRET} if self.secrets is None else self.secrets
        fields = FIELDS.get(provider, {}) if self.fields is None else self.fields
        return Grant(label.control_id, label.account, provider, _origin(provider), secrets, (), fields)


async def _relay(
    provider: str,
    method: str,
    path: str,
    headers: Dict[str, str],
    content: Optional[AsyncIterator[bytes]] = None,
    identity: Optional[_Identity] = None,
    answer: Optional[Dict[str, str]] = None,
    mints: Optional[List[httpx.Request]] = None,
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
        answer: Headers the provider answers with, beside its content type.
        mints: Collects each request to Microsoft's token endpoint, which the
            stand-in answers with :data:`MINTED`; such a request is never in
            what reached the provider.

    Returns:
        The engine's response, and each request that reached the stand-in upstream with its body.
    """
    seen: List[Tuple[httpx.Request, bytes]] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        # Step 1: the whole body, read as a real transport sends it
        body = await request.aread()
        if request.url.host == 'login.microsoftonline.com':
            if mints is not None:
                mints.append(request)
            return httpx.Response(200, json={'access_token': MINTED, 'token_type': 'Bearer', 'expires_in': 3600})
        seen.append((request, body))
        return httpx.Response(
            200,
            headers={'content-type': 'application/json', **(answer or {})},
            stream=httpx.ByteStream(b'{"ok": true}'),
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


def test_elasticsearch_goes_to_the_connections_url_and_its_product_header_comes_back():
    # elasticsearch-py refuses a 2xx answer without X-Elastic-Product: the relay passes it on
    answer = {'x-elastic-product': 'Elasticsearch'}
    response, seen = asyncio.run(
        _relay('elasticsearch', 'PUT', '/_bulk', {'authorization': f'ApiKey {PLACEHOLDER}'}, answer=answer)
    )
    assert response.status_code == 200
    assert response.headers.get('x-elastic-product') == 'Elasticsearch'
    ((sent, _),) = seen
    assert str(sent.url) == f'{ELASTICSEARCH_URL}/_bulk'
    assert sent.headers.get_list('authorization') == [f'ApiKey {SECRET}']


@pytest.mark.parametrize('engines', [{'authorization': f'Bearer {PLACEHOLDER}'}, {}], ids=['sent', 'none'])
def test_microsoft_users_gets_the_token_the_proxy_mints_for_a_listed_user(engines):
    mints: List[httpx.Request] = []
    path = '/v1.0/users/alice@contoso.com/mailFolders/inbox/messages?$top=25'
    response, seen = asyncio.run(_relay('microsoft_users', 'GET', path, engines, mints=mints))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == f'https://graph.microsoft.com{path}'
    # the minted token, once; neither the engine's value nor the client secret goes to Graph
    assert sent.headers.get_list('authorization') == [f'Bearer {MINTED}']
    assert PLACEHOLDER not in str(sent.headers.raw) and CLIENT_SECRET not in str(sent.headers.raw)
    # minted at the tenant's token endpoint, unless a token kept from an earlier request served
    assert all(str(mint.url) == f'https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token' for mint in mints)


def test_a_microsoft_users_upload_reaches_graph_whole_with_the_minted_token():
    # Word's round trip: the document's bytes PUT to its item's content, streamed in 64 KiB chunks
    document = bytes(range(256)) * 1024

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(document), 64 * 1024):
            yield document[start : start + 64 * 1024]

    headers = {'content-type': 'application/octet-stream', 'if-match': '"etag-1"'}
    path = '/v1.0/users/alice@contoso.com/drive/items/01AB/content'
    response, seen = asyncio.run(_relay('microsoft_users', 'PUT', path, headers, chunks()))
    assert response.status_code == 200
    ((sent, received),) = seen
    assert str(sent.url) == f'https://graph.microsoft.com{path}'
    assert hashlib.sha256(received).digest() == hashlib.sha256(document).digest()
    assert sent.headers.get_list('authorization') == [f'Bearer {MINTED}']


@pytest.mark.parametrize(
    'method, path',
    [
        # a user the connection does not list, a listing of users, the signed-in user
        ('GET', '/v1.0/users/mallory@contoso.com/drive'),
        ('GET', '/v1.0/users'),
        ('GET', '/v1.0/me/drive'),
    ],
)
def test_a_microsoft_users_call_its_rules_refuse_mints_nothing_and_never_reaches_graph(method, path):
    mints: List[httpx.Request] = []
    response, seen = asyncio.run(_relay('microsoft_users', method, path, {}, mints=mints))
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert seen == [] and mints == []
    assert CLIENT_SECRET not in response.text and MINTED not in response.text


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
