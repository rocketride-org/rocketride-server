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
import base64
import hashlib
import json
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

#: The key id a guild connection holds: a plain field, the HTTP Basic user beside the secret.
GUILD_KEY_ID = 'gk_r290_0123456789'
#: The internal user an opensearch connection signs in as, a plain field its Basic header reads.
OPENSEARCH_USER = 'rr-node'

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
    # PR N1's. The connection's user and password as HTTP Basic, the password the one secret; a query
    # run allowed, another part of the server's API refused
    'aparavi': (
        'authorization',
        'Basic ' + base64.b64encode(f'aparavi-user:{SECRET}'.encode('latin-1')).decode('ascii'),
        ('POST', '/server/api/v3/database/query'),
        ('GET', '/server/api/v3/users'),
    ),
    # N1: the ring owner's access token as Bearer, under the /v2 client base; a webhook subscription refused
    'oura': (
        'authorization',
        f'Bearer {SECRET}',
        ('GET', '/v2/usercollection/daily_sleep?start_date=2026-07-01&end_date=2026-07-08'),
        ('GET', '/v2/webhook/subscription'),
    ),
    # PR N1's. Guild's trigger API key as HTTP Basic, the key id the user; a session listing refused
    'guild': (
        'authorization',
        'Basic ' + base64.b64encode(f'{GUILD_KEY_ID}:{SECRET}'.encode()).decode(),
        ('GET', '/api/sessions/s-1/events?limit=100&offset=0'),
        ('GET', '/api/sessions'),
    ),
    # N1's generic server (tool_http_request): a token connection's Bearer on any path; its rule takes every
    # path and method the node offers, so the refused call is an escaped dot segment the ambiguity check stops
    'http': ('authorization', f'Bearer {SECRET}', ('PUT', '/users/1?notify=false'), ('GET', '/users/%2e%2e/admin')),
    # PR N1's. OpenSearch's user and password as Basic base64(user:password), written by the proxy from
    # the connection's two fields; a bulk call (which the node never sends) refused
    'opensearch': (
        'authorization',
        'Basic ' + base64.b64encode(f'{OPENSEARCH_USER}:{SECRET}'.encode('latin-1')).decode('ascii'),
        ('PUT', '/docs/_doc/3f2a9c.0?refresh=false'),
        ('PUT', '/_bulk'),
    ),
    # PR N1's. Masky's API key as Bearer, under the /api client base; a call the node never makes refused
    'masky': (
        'authorization',
        f'Bearer {SECRET}',
        ('GET', '/api/avatars/lookup?user=alice'),
        ('DELETE', '/api/avatars/A1'),
    ),
    # PR N1's. Git over smart HTTP: the user name and the token as HTTP Basic, at the connection's server;
    # dumb HTTP (an object by path) refused
    'git': (
        'authorization',
        'Basic ' + base64.b64encode(f'git:{SECRET}'.encode('latin-1')).decode('ascii'),
        ('GET', '/acme/tools.git/info/refs?service=git-upload-pack'),
        ('GET', '/acme/tools.git/HEAD'),
    ),
}

#: The MCP types (tool_mcp_client's connection mode, Butterbase's): their calls need the headers the node sends
#: (a JSON-RPC POST's content type), so they are tested on their own below, not through CALLS.
MCP_TYPES = ('mcp', 'butterbase')

#: The types CALLS names, as the engine resolves them; microsoft_users, whose token the proxy mints, telegram,
#: whose token goes in the URL path (not in a header, so not in CALLS), and the MCP types beside them.
TYPES = types_of(**{name: fixture_schemas()[name] for name in (*CALLS, 'microsoft_users', 'telegram', *MCP_TYPES)})

#: The Cognee server a cognee connection names: its type's origin is the connection's url.
COGNEE_URL = 'https://cognee.example.internal'

#: The org id an xtrace connection holds, a plain field its type writes into a header of its own.
ORG_ID = 'org_r290_0123456789'

#: Each type's plain fields, beside the one secret: an aparavi connection's Basic user, a guild one's key id, an
#: opensearch one's user, a git one's user name.
FIELDS = {
    'xtrace': {'orgId': ORG_ID},
    'aparavi': {'user': 'aparavi-user'},
    'guild': {'keyId': GUILD_KEY_ID},
    'opensearch': {'username': OPENSEARCH_USER},
    'git': {'username': 'git'},
}

#: The Elastic Cloud deployment an elasticsearch connection names: its type's origin is the connection's url.
ELASTICSEARCH_URL = 'https://docs-r290.es.us-east-1.aws.elastic.cloud:9243'

#: The Aparavi server an aparavi connection names: its type's origin is the connection's url.
APARAVI_URL = 'https://aparavi.example.internal'

#: The server an http connection names: its type's origin is the connection's url.
HTTP_URL = 'https://api.example.com'

#: The OpenSearch cluster an opensearch connection names: its type's origin is the connection's url.
OPENSEARCH_URL = 'https://search-r290.example.internal:9200'

#: The Git server a git connection names: its type's origin is the connection's url.
GIT_URL = 'https://git.example.com'

#: The MCP server an mcp connection names: its type's origin is the connection's url.
MCP_URL = 'https://mcp-r290.example.com'

#: The field each type keeps its key in, where it is not ``apikey``.
SECRET_FIELDS = {
    'github': 'pat',
    'slack': 'token',
    'aparavi': 'password',
    'oura': 'token',
    'guild': 'keySecret',
    'telegram': 'token',
    'http': 'token',
    'opensearch': 'password',
    'git': 'token',
    'mcp': 'bearer',
}

#: A Telegram bot token as @BotFather issues it: its ":" stays in the path segment as it is.
BOT_TOKEN = '123456:ABC-REAL-r290-bot-token'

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
        Its fixed origin, its first region's, or (a ``$url`` type's) the Cognee server's, the
        Elastic Cloud deployment's, the Aparavi server's, the http connection's server, the OpenSearch cluster's,
        the Git server's or the MCP server's.
    """
    ctype = TYPES.get(provider)
    if ctype.regions:
        return ctype.regions[0].origin
    urls = {
        'cognee': COGNEE_URL,
        'elasticsearch': ELASTICSEARCH_URL,
        'aparavi': APARAVI_URL,
        'http': HTTP_URL,
        'opensearch': OPENSEARCH_URL,
        'git': GIT_URL,
        'mcp': MCP_URL,
    }
    return ctype.origin or urls[provider]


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


@pytest.mark.parametrize(
    'method, path',
    [
        ('POST', '/sendMessage'),
        ('GET', '/getUpdates?offset=5&timeout=30&limit=100'),
        ('POST', '/setWebhook'),
        ('POST', '/deleteWebhook'),
        ('GET', '/getMe'),
    ],
)
def test_a_telegram_call_reaches_the_bot_api_with_the_token_in_the_path_in_front_of_the_nodes(method, path):
    # The node's path holds no token: the proxy writes /bot<token> in front of it, and nowhere else
    identity = _Identity(secrets={'token': BOT_TOKEN})
    response, seen = asyncio.run(_relay('telegram', method, path, {}, identity=identity))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == f'https://api.telegram.org/bot{BOT_TOKEN}{path}'
    assert 'authorization' not in sent.headers
    assert BOT_TOKEN not in str(sent.headers.raw)
    assert 'x-rr-credential' not in sent.headers and 'x-rr-engine' not in sent.headers


@pytest.mark.parametrize(
    'method, path',
    [
        # a file: getFile, and the download URL's own path, neither offered on a connection
        ('GET', '/getFile?file_id=f-1'),
        ('GET', '/file/photos/file_1.jpg'),
        # a method the node never calls
        ('POST', '/sendPhoto'),
        ('POST', '/logOut'),
    ],
)
def test_a_telegram_call_the_types_rules_refuse_never_reaches_the_bot_api(method, path):
    identity = _Identity(secrets={'token': BOT_TOKEN})
    response, seen = asyncio.run(_relay('telegram', method, path, {}, identity=identity))
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert response.headers.get('x-rr-proxy') == 'refused'
    assert BOT_TOKEN not in response.text and seen == []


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


@pytest.mark.parametrize('engines', [{'authorization': f'Bearer {PLACEHOLDER}'}, {}], ids=['sent', 'none'])
def test_an_http_connection_holding_a_basic_user_writes_basic_and_no_bearer(engines):
    # The user name group of the type's oneOf: the Basic placement is written, the Bearer one left out
    identity = _Identity(secrets={'password': 'pass word'}, fields={'username': 'svc'})
    response, seen = asyncio.run(_relay('http', 'DELETE', '/users/1', engines, identity=identity))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == f'{HTTP_URL}/users/1'
    # requests' HTTPBasicAuth's header for svc / "pass word", once; the engine's value gone
    assert sent.headers.get_list('authorization') == ['Basic c3ZjOnBhc3Mgd29yZA==']
    assert PLACEHOLDER not in str(sent.headers.raw)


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


# ==== PR N1: git's smart HTTP through the relay =========================================


async def _git_relay(
    method: str, path: str, headers: Dict[str, str], content: Optional[AsyncIterator[bytes]], answer: bytes
) -> Tuple[httpx.Response, bytes, List[Tuple[httpx.Request, bytes]]]:
    """
    One git request through the relay's app, its upstream a Git server answering with binary answer.

    Args:
        method: The request's method.
        path: The repository's path and the call, with its query.
        headers: The request's own headers; the client hooks' are added.
        content: The body, streamed in chunks with no length (as libgit2 sends a push); none for a GET.
        answer: The binary body the server answers with, gzip-encoded as the relay must pass it on.

    Returns:
        The engine's response, its body as sent (raw: never decoded, so a gzip answer stays gzip), and each
        request that reached the server with its body.
    """
    seen: List[Tuple[httpx.Request, bytes]] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        seen.append((request, await request.aread()))
        return httpx.Response(
            200,
            headers={'content-type': 'application/x-git-receive-pack-result', 'content-encoding': 'gzip'},
            stream=httpx.ByteStream(answer),
        )

    hooks = {'x-rr-engine': TOKEN, 'x-rr-credential': str(Label(CONTROL, 'n_1')), **headers}
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        app = create_http_app(identity=_Identity(), types=TYPES, client=client)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
            # Read raw: the client would decode a gzip answer, and what is checked is the bytes the relay sent
            request = engine.build_request(method, f'/h/git{path}', headers=hooks, content=content)
            response = await engine.send(request, stream=True)
            raw = b''.join([chunk async for chunk in response.aiter_raw()])
            await response.aclose()
            return response, raw, seen


def test_a_git_push_streams_its_chunked_gzip_pack_and_the_binary_answer_through_unchanged():
    # A push's pack as libgit2 may send it: gzip-encoded, chunked (no Content-Length), 2 MiB in 64 KiB pieces
    pack = bytes((i * 7) % 256 for i in range(2 * 1024 * 1024))
    answer = bytes(range(256)) * 64

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(pack), 64 * 1024):
            yield pack[start : start + 64 * 1024]

    headers = {
        'content-type': 'application/x-git-receive-pack-request',
        'accept': 'application/x-git-receive-pack-result',
        'content-encoding': 'gzip',
        'user-agent': 'git/2.0 (libgit2 1.9.0)',
    }
    response, raw, seen = asyncio.run(_git_relay('POST', '/acme/tools.git/git-receive-pack', headers, chunks(), answer))

    # Step 1: the server got the pack byte for byte, still gzip-encoded, with git's own headers and the
    # connection's Basic credential; the engine's hooks gone
    assert response.status_code == 200
    ((sent, received),) = seen
    assert str(sent.url) == f'{GIT_URL}/acme/tools.git/git-receive-pack'
    assert hashlib.sha256(received).digest() == hashlib.sha256(pack).digest()
    assert sent.headers['content-encoding'] == 'gzip'
    assert sent.headers['content-type'] == 'application/x-git-receive-pack-request'
    assert sent.headers['user-agent'] == 'git/2.0 (libgit2 1.9.0)'
    assert sent.headers.get_list('authorization') == [CALLS['git'][1]]
    assert 'x-rr-credential' not in sent.headers and 'x-rr-engine' not in sent.headers

    # Step 2: the server's binary answer came back raw, its encoding and type kept, never decoded
    assert raw == answer
    assert response.headers['content-encoding'] == 'gzip'
    assert response.headers['content-type'] == 'application/x-git-receive-pack-result'


def test_a_git_fetchs_refs_keep_their_service_query_and_another_service_is_refused():
    response, _raw, seen = asyncio.run(
        _git_relay('GET', '/acme/tools.git/info/refs?service=git-upload-pack', {}, None, b'001e# service=x')
    )
    assert response.status_code == 200
    ((sent, _),) = seen
    assert str(sent.url) == f'{GIT_URL}/acme/tools.git/info/refs?service=git-upload-pack'

    # git-upload-archive is no call libgit2 makes: refused before the server is reached
    response, raw, seen = asyncio.run(
        _git_relay('GET', '/acme/tools.git/info/refs?service=git-upload-archive', {}, None, b'')
    )
    assert response.status_code == 403 and json.loads(raw)['error'] == 'request_not_allowed' and seen == []


# ==== MCP servers ======================================================================

#: A JSON-RPC message as tool_mcp_client POSTs it.
_MCP_POST = {'content-type': 'application/json', 'accept': 'application/json, text/event-stream'}


async def _one_message() -> AsyncIterator[bytes]:
    yield b'{"jsonrpc": "2.0", "id": "1", "method": "tools/list"}'


@pytest.mark.parametrize(
    'name, path, origin',
    [('mcp', '/v1/mcp', MCP_URL), ('butterbase', '/mcp', 'https://api.butterbase.ai')],
)
def test_an_mcp_message_reaches_the_server_with_the_connections_bearer_and_its_session_both_ways(name, path, origin):
    # the session's id goes up as the node sent it and comes back as the server answered it
    headers = {**_MCP_POST, 'mcp-session-id': 's-up', 'authorization': f'Bearer {PLACEHOLDER}'}
    response, seen = asyncio.run(
        _relay(name, 'POST', path, headers, _one_message(), answer={'mcp-session-id': 's-down'})
    )
    assert response.status_code == 200
    assert response.headers['mcp-session-id'] == 's-down'
    ((sent, body),) = seen
    assert str(sent.url) == f'{origin}{path}'
    assert sent.headers.get_list('authorization') == [f'Bearer {SECRET}']
    assert sent.headers['mcp-session-id'] == 's-up'
    assert body == b'{"jsonrpc": "2.0", "id": "1", "method": "tools/list"}'
    assert PLACEHOLDER not in str(sent.headers.raw)


@pytest.mark.parametrize(
    'name, method, path, headers',
    [
        # a GET asking for no event stream: a plain read with the token
        ('mcp', 'GET', '/admin', {}),
        # a POST that is no JSON-RPC message, or names a query other than the session's id
        ('mcp', 'POST', '/upload', {'content-type': 'multipart/form-data; boundary=x'}),
        ('mcp', 'POST', '/mcp?api_key=x', _MCP_POST),
        # Butterbase: any path but its MCP endpoint
        ('butterbase', 'POST', '/v1/app_1/rows', _MCP_POST),
        ('butterbase', 'GET', '/mcp', {'accept': 'text/event-stream'}),
    ],
)
def test_a_call_the_mcp_rules_refuse_never_reaches_the_server(name, method, path, headers):
    response, seen = asyncio.run(_relay(name, method, path, headers))
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert SECRET not in response.text and seen == []


def test_a_keyless_mcp_server_gets_no_authorization_header_the_engines_dropped_all_the_same():
    # mcp's placement is optional: a connection holding no token sends no Authorization at all
    headers = {**_MCP_POST, 'authorization': f'Bearer {PLACEHOLDER}'}
    response, seen = asyncio.run(_relay('mcp', 'POST', '/mcp', headers, _one_message(), identity=_Identity(secrets={})))
    assert response.status_code == 200
    ((sent, _),) = seen
    assert 'authorization' not in sent.headers and PLACEHOLDER not in str(sent.headers.raw)
