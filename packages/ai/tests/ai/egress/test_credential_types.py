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

"""Unit tests for ai.egress.credential_types: reading a resolved type, its values, and the table."""

from __future__ import annotations

import base64
import copy
import json
from pathlib import Path

import pytest

from ai.egress import credential_types as module
from ai.egress.credential_types import (
    LOGIN_BUDGETS,
    LOGIN_PROTOCOLS,
    UNBUILT_PROTOCOLS,
    ConnectionFieldError,
    CredentialType,
    CredentialTypeError,
    CredentialTypes,
    FieldMissing,
    LoginAuth,
    LoginOrigin,
    HostTemplate,
    Region,
    Template,
    allowed_scopes,
    basic_auth_problem,
    check_connection_origin,
    credential_types,
    forget_credential_types,
    held_fields,
    host_labels,
    load_credential_types,
    normalize_connection_fields,
    one_of_problem,
    parse_type,
    placed_fields,
    scope_pattern_refusal,
    sending_fields,
    trimmed_placed_fields,
    trimmed_secrets,
)
from ai.egress.http_relay import Refused, check_request, header_values_in, label_and_path, render_auth, secret_texts
from ai.egress.identity import Grant
from ai.egress.label import Label

from .types_fixture import (
    ARANGO_BASIC,
    ARANGO_BEARER,
    BEARER,
    LOGIN,
    LOGIN_FIELDS,
    REGIONS,
    arangoish,
    bearer,
    connecting,
    field,
    fixture_schemas,
    fixture_types,
    kind,
    login,
    scopes_field,
    region_field,
    regional,
    templated,
)


def _refused(schema, name='acme', match=None):
    """Parse a type that must be refused; the error, for its message."""
    with pytest.raises(CredentialTypeError, match=match) as refused:
        parse_type(name, schema)
    return refused.value


# ==== The 22 providers, ported ==========================================================

PORTED = {
    'openai',
    'anthropic',
    'gemini',
    'mistral',
    'xai',
    'perplexity',
    'deepseek',
    'zai',
    'moonshot',
    'gmi',
    'minimax',
    'qianfan',
    'dashscope',
    'nebius',
    'openai_compatible',
    'cohere',
    'rime',
    'elevenlabs',
    'discord',
    'discord_gateway',
    'qdrant',
    'pipedrive',
}

#: The database login types (plan §18 R75): one per protocol the login lane serves.
LOGIN_TYPES = {'postgres', 'mysql', 'mariadb'}

#: The types added since: object stores signed at the proxy, Microsoft Graph and Cloud Storage
#: through a token trade, Milvus over the gRPC relay, HydraDB's API key (graph_hydradb, R121), Astra DB's
#: Data API (R121) and a Chroma server's HTTP API (R121).
ADDED = {'s3', 'azure_blob', 'microsoft', 'milvus', 'google_storage', 'hydradb', 'astra', 'chroma'}

#: The API-key types added for the egress proxy's tools (R290): search, scraping, data, documents, video, calls, apps.
API_KEY_TOOLS = {'exa', 'tavily', 'crustdata', 'firecrawl', 'apify', 'reducto', 'twelvelabs', 'bland', 'v0'}

#: The database REST APIs converted since (R121): Hotdata, with a key and the workspace it works in.
DATABASE_APIS = {'hotdata'}

#: The API-key types of R290's group C, each with regions (and llamaparse a connection's own endpoint).
REGION_TOOLS = {'deepl', 'landing_ai', 'llamaparse'}

#: The types added for the nodes delivered onto connections: two tools' APIs (Notion, GoHighLevel),
#: two memory services (a Cognee server at its own URL, xTrace with regions) and Firestore over gRPC.
DELIVERED = {'notion', 'gohighlevel', 'cognee', 'xtrace', 'firestore'}
#: The types of the third nodes delivery: Elasticsearch on Elastic Cloud with an API key, GitHub with a
#: personal access token, a Slack bot's Web API, Microsoft Graph as an app for the users a connection lists,
#: and the Oura API v2 with the ring owner's access token (N1).
THIRD_DELIVERY = {'elasticsearch', 'github', 'slack', 'microsoft_users', 'oura'}
#: The types of PR N1's node conversions: an Aparavi server at its own URL, signed in to with HTTP Basic,
#: Guild.ai with a trigger API key as HTTP Basic, a Telegram bot's Bot API, its token in the URL path, an
#: OpenSearch cluster with an internal user's Basic credential, Masky's API with an API key, and git over
#: smart HTTP (tool_git's connection mode).
N1_DELIVERY = {'aparavi', 'guild', 'telegram', 'opensearch', 'masky', 'git'}
#: N1's generic type (tool_http_request): any HTTP server at a connection's URL, with a Bearer token or a Basic
#: user name and password, one of them per connection (oneOf).
GENERIC_HTTP = {'http'}
#: The MCP types of N1: an MCP server at its own URL with an optional bearer (tool_mcp_client's connection mode),
#: and Butterbase's MCP server with its API key.
MCP_TYPES = {'mcp', 'butterbase'}


def test_the_engines_types_are_the_22_providers_those_added_since_the_login_types_and_the_tools_and_all_parse():
    types = fixture_types()
    assert {t.name for t in types} == (
        PORTED
        | ADDED
        | LOGIN_TYPES
        | API_KEY_TOOLS
        | DATABASE_APIS
        | REGION_TOOLS
        | DELIVERED
        | THIRD_DELIVERY
        | N1_DELIVERY
        | GENERIC_HTTP
        | MCP_TYPES
    )
    assert {t.name for t in types if t.protocol} == LOGIN_TYPES


def test_each_ported_provider_keeps_its_placement_origin_base_and_usage():
    types = fixture_types()
    openai = types.get('openai')
    assert (openai.origin, openai.client_base, openai.usage, openai.include_usage) == (
        'https://api.openai.com',
        '/v1',
        'openai',
        True,
    )
    (header,) = openai.auth
    assert (header.kind, header.name, header.value.literals, header.value.names) == (
        'header',
        'authorization',
        ('Bearer ', ''),
        ('apikey',),
    )
    assert openai.fields == ('apikey',)
    # zai's API path is each region's own (its Coding Plan has another), so it has no clientBase
    assert types.get('zai').client_base == ''
    assert types.get('anthropic').auth[0].name == 'x-api-key' and types.get('anthropic').usage == 'anthropic'
    assert types.get('gemini').auth[0].name == 'x-goog-api-key' and types.get('gemini').usage == 'gemini'
    # Pipedrive's token goes in a header now, never the URL (R269)
    assert types.get('pipedrive').auth[0].kind == 'header' and types.get('pipedrive').auth[0].name == 'x-api-token'
    assert types.get('discord').auth[0].value.literals == ('Bot ', '')
    # a connection names the origin: a Qdrant cluster, a DashScope region, any OpenAI-compatible server
    for name in ('dashscope', 'openai_compatible', 'qdrant'):
        assert (types.get(name).origin, types.get(name).origin_field) == ('', 'url')
    # an OpenAI-compatible server may take no key: its one placement is optional, and every other type's is not
    compatible = types.get('openai_compatible')
    assert [(p.kind, p.name, p.value.text, p.optional) for p in compatible.auth] == [
        ('header', 'authorization', 'Bearer $apikey', True)
    ]
    assert compatible.fields == ('url', 'apikey')
    # ... and a Chroma, a Cognee, an MCP server, a Milvus or a Qdrant may take none either; an http connection
    # writes one of its two optional placements, the one whose oneOf group it holds
    assert sorted(t.name for t in types if any(p.optional for p in t.auth)) == [
        'chroma',
        'cognee',
        'http',
        'mcp',
        'milvus',
        'openai_compatible',
        'qdrant',
    ]
    # Milvus is served over gRPC: its key base64 in the authorization metadata,
    # the one service it lists, its allow list held to the calls store_milvus makes
    milvus = types.get('milvus')
    assert (milvus.transport, milvus.grpc_services, milvus.origin_field) == (
        'grpc',
        ('milvus.proto.milvus.MilvusService',),
        'url',
    )
    assert [(p.kind, p.name, p.value.text, p.encoding, p.optional) for p in milvus.auth] == [
        ('header', 'authorization', '$apikey', 'base64', True)
    ]
    assert types.for_grpc_service('milvus.proto.milvus.MilvusService') is milvus
    assert milvus.rules.allow is not None and milvus.rules.deny == ()
    # bytes only, as before, and the types added since (a login type reads no request)
    assert {t.name for t in types if not t.usage and not t.protocol} == {
        'cohere',
        'rime',
        'elevenlabs',
        'discord',
        'discord_gateway',
        'qdrant',
        'pipedrive',
        *ADDED,
        *API_KEY_TOOLS,
        *DATABASE_APIS,
        *REGION_TOOLS,
        *DELIVERED,
        *THIRD_DELIVERY,
        *N1_DELIVERY,
        *GENERIC_HTTP,
        *MCP_TYPES,
    }


def test_the_object_stores_are_signed_at_the_proxy_and_microsoft_trades_its_secret_for_a_token():
    types = fixture_types()
    for name, signer in (('s3', 'aws-sigv4'), ('azure_blob', 'azure-shared-key')):
        kind = types.get(name)
        assert kind.signing.signer.name == signer and kind.origin_field == 'endpoint' and kind.scoped
        assert kind.token_flow is None
    microsoft = types.get('microsoft')
    assert microsoft.token_flow.name == 'microsoft-client-credentials' and microsoft.signing is None
    assert microsoft.origin == 'https://graph.microsoft.com' and microsoft.client_base == '/v1.0'
    assert microsoft.auth[0].value.names == ('accessToken',)


#: Each API-key tool type as the engine resolves it: origin, key header and value, clientBase, and its allow rules.
API_KEY_TOOL_TYPES = {
    'exa': ('https://api.exa.ai', 'x-api-key', '$apikey', '', [('^/search$', {'POST'})]),
    'tavily': ('https://api.tavily.com', 'authorization', 'Bearer $apikey', '', [('^/search$', {'POST'})]),
    'crustdata': (
        'https://api.crustdata.com',
        'authorization',
        'Bearer $apikey',
        '',
        [('^/(company|person)/search$', {'POST'})],
    ),
    'firecrawl': (
        'https://api.firecrawl.dev',
        'authorization',
        'Bearer $apikey',
        '',
        [('^/v2/(scrape|map)$', {'POST'})],
    ),
    'apify': (
        'https://api.apify.com',
        'authorization',
        'Bearer $apikey',
        '/v2',
        [
            ('^/v2/actors/[^/]+/runs$', {'POST'}),
            ('^/v2/actors/[^/]+$', {'GET'}),
            ('^/v2/actor-runs/[^/]+(/log)?$', {'GET'}),
            ('^/v2/datasets/[^/]+/items$', {'GET'}),
        ],
    ),
    'reducto': (
        'https://platform.reducto.ai',
        'authorization',
        'Bearer $apikey',
        '',
        [('^/(upload|parse)$', {'POST'})],
    ),
    'twelvelabs': (
        'https://api.twelvelabs.io',
        'x-api-key',
        '$apikey',
        '/v1.3',
        [
            ('^/v1\\.3/(assets|analyze)$', {'POST'}),
            ('^/v1\\.3/assets/[^/]+$', {'GET'}),
            ('^/v1\\.3/assets/[^/]+$', {'DELETE'}),
        ],
    ),
    # the raw key, with no Bearer: what Bland's API takes
    'bland': (
        'https://api.bland.ai',
        'authorization',
        '$apikey',
        '/v1',
        [('^/v1/calls$', {'POST'}), ('^/v1/calls/[^/]+$', {'GET'}), ('^/v1/calls/[^/]+/analyze$', {'POST'})],
    ),
    'v0': (
        'https://api.v0.dev',
        'authorization',
        'Bearer $apikey',
        '/v1',
        [('^/v1/chats$', {'POST'}), ('^/v1/chats/[^/]+/messages$', {'POST'})],
    ),
}


@pytest.mark.parametrize('name', sorted(API_KEY_TOOL_TYPES))
def test_each_api_key_tool_type_loads_with_its_origin_header_base_and_rules(name):
    origin, header, value, base, allow = API_KEY_TOOL_TYPES[name]
    ctype = fixture_types().get(name)
    assert (ctype.origin, ctype.origin_field, ctype.client_base) == (origin, '', base)
    (placement,) = ctype.auth
    assert (placement.kind, placement.name, placement.value.text, placement.optional) == (
        'header',
        header,
        value,
        False,
    )
    # a key, and for reducto and twelvelabs a connection's own endpoint (customOrigin)
    custom = name in ('reducto', 'twelvelabs')
    assert ctype.fields == (('apikey', 'customEndpoint') if custom else ('apikey',))
    assert ctype.custom_origin_field == ('customEndpoint' if custom else '')
    # no scopes, no usage parser, no body targets, no signer or token trade
    assert not ctype.scoped and not ctype.usage and not ctype.include_usage and not ctype.body_targets
    assert ctype.signing is None and ctype.token_flow is None
    # only the calls its node makes: an allow list, each rule a path and its method, and no deny list
    assert ctype.rules.enforced and ctype.rules.deny == ()
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in ctype.rules.allow
    ] == [(url, methods, (), (), None) for url, methods in allow]


#: Every call db_hotdata makes to Hotdata's API, as the hotdata type allows it: (url, methods, query names).
HOTDATA_ALLOW = [
    ('^/v1/databases$', {'POST'}, None),
    ('^/v1/databases/[^/]+$', {'DELETE'}, None),
    ('^/v1/query$', {'POST'}, None),
    ('^/v1/query-runs/[^/]+$', {'GET'}, None),
    ('^/v1/results/[^/]+$', {'GET'}, '^(offset|limit)$'),
    ('^/v1/information_schema$', {'GET'}, '^(connection_id|include_columns|schema|table|limit)$'),
    ('^/v1/uploads$', {'POST'}, None),
    ('^/v1/uploads/[^/]+/parts$', {'POST'}, None),
    ('^/v1/uploads/[^/]+/finalize$', {'POST'}, None),
    ('^/v1/databases/[^/]+/schemas/[^/]+/tables$', {'POST'}, None),
    ('^/v1/databases/[^/]+/schemas/[^/]+/tables/[^/]+/loads$', {'POST'}, None),
    ('^/v1/connections/[^/]+/tables/[^/]+/[^/]+/indexes$', {'POST'}, None),
    ('^/v1/jobs/[^/]+$', {'GET'}, None),
]


def test_the_shipped_hotdata_writes_its_key_and_workspace_and_allows_only_the_nodes_calls():
    hotdata = fixture_types().get('hotdata')
    assert (hotdata.origin, hotdata.origin_field, hotdata.client_base) == ('https://api.hotdata.dev', '', '')
    assert hotdata.fields == ('apikey', 'workspace', 'customEndpoint', 'caCertificate')
    # The key and the workspace, both written by the proxy: the node cannot aim the key at another workspace
    assert [(p.kind, p.name, p.value.text, p.optional) for p in hotdata.auth] == [
        ('header', 'authorization', 'Bearer $apikey', False),
        ('header', 'x-workspace-id', '$workspace', False),
    ]
    # Hotdata's alternate environments (the node's api_url) and a private CA for one; never the check off
    assert hotdata.custom_origin_field == 'customEndpoint'
    assert (hotdata.tls.ca, hotdata.tls.verify) == ('caCertificate', '')
    # No scopes: SQL names any table of the workspace, so a scope would bound nothing
    assert not hotdata.scoped and not hotdata.usage and not hotdata.body_targets
    assert hotdata.signing is None and hotdata.token_flow is None
    assert hotdata.rules.enforced and hotdata.rules.deny == ()
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in hotdata.rules.allow
    ] == [(url, methods, (), (), names) for url, methods, names in HOTDATA_ALLOW]


# ==== PR N1's types =====================================================================

#: Every call tool_guild makes to Guild's API, as the guild type allows it: (url, methods, query names).
GUILD_ALLOW = [
    ('^/api/workspaces/[^/]+/sessions$', {'POST'}, None),
    ('^/api/sessions/[^/]+$', {'GET'}, None),
    ('^/api/sessions/[^/]+/events$', {'GET'}, '^(limit|offset)$'),
]


def test_the_shipped_guild_writes_its_key_as_basic_and_allows_only_the_nodes_calls():
    guild = fixture_types().get('guild')
    assert (guild.origin, guild.origin_field, guild.client_base) == ('https://app.guild.ai', '', '')
    assert guild.fields == ('keyId', 'keySecret', 'customEndpoint', 'caCertificate')
    # The trigger API key as HTTP Basic: the key id the user, the key secret the password
    (placement,) = guild.auth
    assert (placement.kind, placement.name, placement.value, placement.encoding, placement.optional) == (
        'header',
        'authorization',
        None,
        '',
        False,
    )
    assert placement.basic.names == ('keyId', 'keySecret')
    grant = Grant(
        '=control/' + 'a' * 32, 'n_1', 'guild', 'https://app.guild.ai', {'keySecret': 's3cr'}, (), {'keyId': 'kid'}
    )
    written = 'Basic ' + base64.b64encode(b'kid:s3cr').decode()
    assert render_auth(guild, grant).headers == (('authorization', written),)
    # An enterprise or self-hosted Guild (the node's Guild Base URL) and a private CA for one; never the check off
    assert guild.custom_origin_field == 'customEndpoint'
    assert (guild.tls.ca, guild.tls.verify) == ('caCertificate', '')
    # No connection Test: Guild has no "who am I" call
    assert guild.test is None
    assert not guild.scoped and not guild.usage and not guild.body_targets and guild.regions == ()
    assert guild.signing is None and guild.token_flow is None and guild.transport == 'http'
    assert guild.rules.enforced and guild.rules.deny == ()
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in guild.rules.allow
    ] == [(url, methods, (), (), names) for url, methods, names in GUILD_ALLOW]


# ==== The third nodes delivery's types ==================================================

#: An Elasticsearch index as its rules name one: a letter or digit first, so no hidden or system index.
ES_INDEX = '^/[a-z0-9][a-z0-9._-]{0,254}'

#: Every call store_elasticsearch makes, as the elasticsearch type allows it: (url, methods, query names).
ELASTICSEARCH_ALLOW = [
    ('^/$', {'GET'}, None),
    ('^/_security/_authenticate$', {'GET'}, None),
    (ES_INDEX + '$', {'HEAD', 'PUT', 'DELETE'}, None),
    (ES_INDEX + '/_count$', {'POST'}, None),
    (ES_INDEX + '/_search$', {'POST'}, '^scroll$'),
    (ES_INDEX + '/_doc$', {'POST'}, '^refresh$'),
    (ES_INDEX + '/_(delete|update)_by_query$', {'POST'}, '^wait_for_completion$'),
    ('^/_bulk$', {'PUT'}, None),
    ('^/_search/scroll$', {'POST', 'DELETE'}, None),
]

#: Every call tool_slack's bot mode makes, as the slack type allows it: (url, methods, query names).
SLACK_ALLOW = [
    ('^/api/auth\\.test$', {'POST'}, None),
    ('^/api/chat\\.postMessage$', {'POST'}, None),
    ('^/api/conversations\\.list$', {'GET'}, '^(types|limit|cursor)$'),
    ('^/api/conversations\\.history$', {'GET'}, '^(channel|limit|oldest|latest|cursor)$'),
]

#: The collections tool_oura reads (oura_client.COLLECTIONS), and those with per-document reads: all but two.
OURA_COLLECTIONS = (
    'daily_activity|daily_cardiovascular_age|daily_readiness|daily_resilience|daily_sleep|daily_spo2|daily_stress|'
    'enhanced_tag|heartrate|rest_mode_period|ring_battery_level|ring_configuration|session|sleep|sleep_time|vO2_max|'
    'workout'
)
OURA_DOCUMENT_COLLECTIONS = OURA_COLLECTIONS.replace('heartrate|', '').replace('ring_battery_level|', '')

#: Every call tool_oura makes, as the oura type allows it: (url, methods, query names). GET only: the node is read-only.
OURA_ALLOW = [
    ('^/v2/usercollection/personal_info$', {'GET'}, None),
    (
        f'^/v2/usercollection/({OURA_COLLECTIONS})$',
        {'GET'},
        '^(start_date|end_date|start_datetime|end_datetime|next_token)$',
    ),
    (f'^/v2/usercollection/({OURA_DOCUMENT_COLLECTIONS})/[^/]+$', {'GET'}, None),
]

#: Each type as the engine resolves it: (origin, origin field, client base, fields, its one placement's
#: header and value, its test's method, path and statuses or None, token flow).
THIRD_DELIVERY_TYPES = {
    # an Elastic Cloud deployment at its own URL, the Encoded key as elasticsearch-py sent it
    'elasticsearch': (
        '',
        'url',
        '',
        ('url', 'apikey'),
        ('authorization', 'ApiKey $apikey'),
        ('GET', '/_security/_authenticate', (200,)),
        '',
    ),
    'github': (
        'https://api.github.com',
        '',
        '',
        ('pat',),
        ('authorization', 'Bearer $pat'),
        ('GET', '/user', (200,)),
        '',
    ),
    # no Test: Slack answers a wrong token with 200 and {"ok": false}
    'slack': ('https://slack.com', '', '/api', ('token',), ('authorization', 'Bearer $token'), None, ''),
    # the ring owner's access token as Bearer, under the /v2 client base; its Test the token owner's personal info
    'oura': (
        'https://api.ouraring.com',
        '',
        '/v2',
        ('token',),
        ('authorization', 'Bearer $token'),
        ('GET', '/v2/usercollection/personal_info', (200,)),
        '',
    ),
    # the client secret traded at the proxy for a token, as the microsoft type's
    'microsoft_users': (
        'https://graph.microsoft.com',
        '',
        '/v1.0',
        ('tenantId', 'clientId', 'clientSecret', 'accessToken', 'scopes'),
        ('authorization', 'Bearer $accessToken'),
        None,
        'microsoft-client-credentials',
    ),
}


@pytest.mark.parametrize('name', sorted(THIRD_DELIVERY_TYPES))
def test_each_third_delivery_type_loads_with_its_origin_placement_test_and_token(name):
    origin, origin_field, base, fields, (header, value), test, token = THIRD_DELIVERY_TYPES[name]
    ctype = fixture_types().get(name)
    assert (ctype.origin, ctype.origin_field, ctype.client_base) == (origin, origin_field, base)
    assert ctype.fields == fields
    (placement,) = ctype.auth
    assert (placement.kind, placement.name, placement.value.text, placement.optional) == (
        'header',
        header,
        value,
        False,
    )
    if test is None:
        assert ctype.test is None
    else:
        assert (ctype.test.method, ctype.test.path, ctype.test.expect, ctype.test.scoped) == (*test, False)
    assert (ctype.token_flow.name if ctype.token_flow else '') == token
    # only microsoft_users holds scopes, the users it may act as
    assert ctype.scoped == (name == 'microsoft_users')
    # an allow list and no deny list; no region, host template, custom origin, CA, signer or usage parser
    assert ctype.rules.enforced and ctype.rules.deny == ()
    assert ctype.regions == () and ctype.host_template is None and ctype.custom_origin_field == ''
    assert ctype.tls is None and ctype.signing is None and not ctype.usage and not ctype.body_targets
    assert ctype.transport == 'http' and ctype.label


def test_the_shipped_elasticsearch_slack_and_oura_allow_only_their_nodes_calls():
    types = fixture_types()
    for name, allow in (('elasticsearch', ELASTICSEARCH_ALLOW), ('slack', SLACK_ALLOW), ('oura', OURA_ALLOW)):
        assert [
            (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names)
            for rule in types.get(name).rules.allow
        ] == [(url, methods, (), (), names) for url, methods, names in allow], name
    # the key is secret and required; the URL a plain field the origin reads
    properties = {prop['name']: prop for prop in fixture_schemas()['elasticsearch']['properties']}
    assert properties['apikey'].get('secret') is True and properties['apikey'].get('required') is True
    assert properties['url'].get('required') is True and not properties['url'].get('secret')


# ==== PR N1's types ======================================================================

#: Every call store_elasticsearch's OpenSearch client makes, as the opensearch type allows it:
#: (url, methods, query names).
OPENSEARCH_ALLOW = [
    ('^/$', {'GET'}, None),
    ('^/_plugins/_security/authinfo$', {'GET'}, None),
    (ES_INDEX + '$', {'HEAD', 'PUT', 'DELETE'}, None),
    (ES_INDEX + '/_mapping$', {'GET'}, None),
    (ES_INDEX + '/_search$', {'POST'}, '^(scroll|size)$'),
    (ES_INDEX + '/_doc$', {'POST'}, '^refresh$'),
    (ES_INDEX + '/_doc/[^/]+$', {'PUT'}, '^refresh$'),
    ('^/_search/scroll$', {'POST', 'DELETE'}, None),
]


def test_the_shipped_opensearch_writes_basic_from_its_user_and_password_and_allows_only_the_nodes_calls():
    opensearch = fixture_types().get('opensearch')
    # A cluster at the connection's own URL, with a CA for a private or self-signed certificate
    assert (opensearch.origin, opensearch.origin_field, opensearch.client_base) == ('', 'url', '')
    assert opensearch.fields == ('url', 'username', 'password', 'caCertificate')
    assert (opensearch.tls.ca, opensearch.tls.verify) == ('caCertificate', '')
    # One placement: Basic base64(user:password), as opensearch-py's http_auth wrote it; never left out
    (placement,) = opensearch.auth
    assert (placement.kind, placement.name, placement.value, placement.optional) == (
        'header',
        'authorization',
        None,
        False,
    )
    assert placement.basic.names == ('username', 'password')
    assert placement.basic.render({'username': 'admin', 'password': 'pw'}.get) == 'Basic YWRtaW46cHc='
    # The security plugin's "who am I", which any user that signs in may call
    assert (opensearch.test.method, opensearch.test.path, opensearch.test.expect, opensearch.test.scoped) == (
        'GET',
        '/_plugins/_security/authinfo',
        (200,),
        False,
    )
    # No scopes, regions, custom origin, signer, token trade, usage parser or body targets
    assert not opensearch.scoped and opensearch.regions == () and opensearch.custom_origin_field == ''
    assert opensearch.signing is None and opensearch.token_flow is None
    assert not opensearch.usage and not opensearch.body_targets and opensearch.transport == 'http'
    # Only the calls its node makes: an allow list and no deny list
    assert opensearch.rules.enforced and opensearch.rules.deny == ()
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in opensearch.rules.allow
    ] == [(url, methods, (), (), names) for url, methods, names in OPENSEARCH_ALLOW]
    # The password is secret, required and kept as typed; the user name and URL plain and required
    properties = {prop['name']: prop for prop in fixture_schemas()['opensearch']['properties']}
    assert properties['password'].get('secret') is True and properties['password'].get('required') is True
    assert properties['password'].get('trim') is False
    for name in ('url', 'username'):
        assert properties[name].get('required') is True and not properties[name].get('secret')
    assert not properties['caCertificate'].get('secret') and not properties['caCertificate'].get('required')


#: The header each MCP call carries as tool_mcp_client sends it, as a rule pins it.
MCP_JSON = (('content-type', '^application/json$'),)
MCP_SESSION = (('mcp-session-id', '^[!-~]+$'),)

#: Each MCP type: (origin, origin field, custom origin field, fields, its one placement's header, value and
#: whether it is optional, its allow rules as (url, methods, headers, query names)). Neither has a Test: MCP
#: has no cheap GET that proves a token.
MCP_TYPE_TABLE = {
    # a server the user names, its token optional; any path (the endpoint is the user's), each call held
    # to its method and the header the node sends with it, a POST's query to the session's id
    'mcp': (
        '',
        'url',
        '',
        ('url', 'bearer'),
        ('authorization', 'Bearer $bearer', True),
        [
            ('^/.*$', {'POST'}, MCP_JSON, '^session_?id$'),
            ('^/.*$', {'GET'}, (('accept', '^text/event-stream$'),), None),
            ('^/.*$', {'DELETE'}, MCP_SESSION, None),
        ],
    ),
    # Butterbase's server, or another a connection names as its Custom endpoint; its /mcp endpoint only
    'butterbase': (
        'https://api.butterbase.ai',
        '',
        'customEndpoint',
        ('apikey', 'customEndpoint'),
        ('authorization', 'Bearer $apikey', False),
        [
            ('^/mcp$', {'POST'}, MCP_JSON, '^session_?id$'),
            ('^/mcp$', {'DELETE'}, MCP_SESSION, None),
        ],
    ),
}


@pytest.mark.parametrize('name', sorted(MCP_TYPE_TABLE))
def test_each_mcp_type_loads_with_its_origin_placement_and_rules(name):
    origin, origin_field, custom, fields, (header, value, optional), allow = MCP_TYPE_TABLE[name]
    ctype = fixture_types().get(name)
    assert (ctype.origin, ctype.origin_field, ctype.custom_origin_field, ctype.client_base) == (
        origin,
        origin_field,
        custom,
        '',
    )
    assert ctype.fields == fields
    (placement,) = ctype.auth
    assert (placement.kind, placement.name, placement.value.text, placement.optional) == (
        'header',
        header,
        value,
        optional,
    )
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in ctype.rules.allow
    ] == [(url, methods, headers, (), names) for url, methods, headers, names in allow]
    # no Test, scopes, deny list, region, host template, CA, signer, token flow or usage parser
    assert ctype.test is None and not ctype.scoped and ctype.rules.enforced and ctype.rules.deny == ()
    assert ctype.regions == () and ctype.host_template is None and ctype.tls is None and ctype.signing is None
    assert ctype.token_flow is None and not ctype.usage and not ctype.body_targets
    assert ctype.transport == 'http' and ctype.label


def test_the_shipped_mcp_keys_are_secret_and_only_butterbases_is_required():
    schemas = fixture_schemas()
    mcp = {prop['name']: prop for prop in schemas['mcp']['properties']}
    butterbase = {prop['name']: prop for prop in schemas['butterbase']['properties']}
    assert mcp['bearer'].get('secret') is True and not mcp['bearer'].get('required')
    assert mcp['url'].get('required') is True and not mcp['url'].get('secret')
    assert butterbase['apikey'].get('secret') is True and butterbase['apikey'].get('required') is True
    assert not butterbase['customEndpoint'].get('secret') and not butterbase['customEndpoint'].get('required')


def test_the_shipped_github_reaches_a_repository_by_name_or_by_id_and_graphql():
    github = fixture_types().get('github')
    rules = github.rules.allow
    assert len(rules) == 22
    repository = '^/(repos/[^/]+/[^/]+|repositories/[0-9]+)'
    # every repository rule also takes /repositories/<id>, where GitHub redirects a renamed one
    assert sum(1 for rule in rules if rule.url.startswith(repository)) == 16
    assert (rules[0].url, set(rules[0].methods)) == (repository + '$', {'GET'})
    assert (rules[1].url, set(rules[1].methods), rules[1].query_names) == (
        repository + '/contents/.*$',
        {'GET', 'PUT', 'DELETE'},
        '^ref$',
    )
    assert [(rule.url, set(rule.methods)) for rule in rules[16:]] == [
        ('^/orgs/[^/]+/repos$', {'GET'}),
        ('^/orgs/[^/]+/invitations$', {'POST'}),
        ('^/user(/repos)?$', {'GET'}),
        ('^/users/[^/]+/repos$', {'GET'}),
        ('^/search/(code|issues)$', {'GET'}),
        ('^/graphql$', {'POST'}),
    ]
    # the token is its own field, titled for what it is
    (pat,) = fixture_schemas()['github']['properties']
    assert (pat['name'], pat['title'], pat.get('secret'), pat.get('required')) == (
        'pat',
        'Personal access token',
        True,
        True,
    )


#: Every call the telegram source makes, and the connection's Test, as the telegram type allows them:
#: (url, methods, query names). The rules judge the path after the url placement's /bot<token>.
TELEGRAM_ALLOW = [
    ('^/getMe$', {'GET'}, None),
    ('^/getUpdates$', {'GET'}, '^(offset|timeout|limit)$'),
    ('^/setWebhook$', {'POST'}, None),
    ('^/deleteWebhook$', {'POST'}, None),
    ('^/sendMessage$', {'POST'}, None),
]


def test_the_shipped_telegram_takes_its_token_in_the_path_and_allows_only_its_nodes_calls():
    telegram = fixture_types().get('telegram')
    assert (telegram.origin, telegram.origin_field, telegram.client_base) == ('https://api.telegram.org', '', '')
    assert telegram.fields == ('token',)
    # one url placement, the token after /bot, and nothing in a header or a query
    (placement,) = telegram.auth
    assert (placement.kind, placement.value.text, placement.optional) == ('url', '/bot$token', False)
    assert telegram.placements('header') == () and telegram.placements('query') == ()
    # the Test: the bot itself, which Telegram answers 401 for a wrong token
    assert (telegram.test.method, telegram.test.path, telegram.test.expect, telegram.test.scoped) == (
        'GET',
        '/getMe',
        (200,),
        False,
    )
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in telegram.rules.allow
    ] == [(url, methods, (), (), names) for url, methods, names in TELEGRAM_ALLOW]
    # an allow list and no deny list; no scopes, region, host template, custom origin, CA, signer, flow or usage
    assert telegram.rules.enforced and telegram.rules.deny == () and not telegram.scoped
    assert telegram.regions == () and telegram.host_template is None and telegram.custom_origin_field == ''
    assert telegram.tls is None and telegram.signing is None and telegram.token_flow is None
    assert not telegram.usage and not telegram.body_targets and telegram.transport == 'http'
    # the token is secret and required, the shared bot token field
    (token,) = fixture_schemas()['telegram']['properties']
    assert (token['name'], token['title'], token.get('secret'), token.get('required')) == (
        'token',
        'Bot token',
        True,
        True,
    )


def test_the_telegram_token_slot_is_taken_out_of_the_path_and_the_proxy_writes_the_token_there():
    telegram = fixture_types().get('telegram')
    label = str(Label('0123456789abcdef0123456789abcdef', 'telegram_1'))
    # the node's own path, with the hook's label: nothing to take out, the rules see /sendMessage
    assert label_and_path(telegram, {'x-rr-credential': label}.get, {}.get, '/sendMessage') == (
        label,
        '/sendMessage',
    )
    # a client with no hook puts the label where the token goes: taken out the same
    assert label_and_path(telegram, {}.get, {}.get, f'/bot{label}/getUpdates') == (label, '/getUpdates')
    # the token rendered in front of the node's path, escaped to stay in one segment
    grant = Grant('0123456789abcdef0123456789abcdef', 'telegram_1', 'telegram', telegram.origin, {'token': '123:AB/C'})
    assert render_auth(telegram, grant).path_prefix == '/bot123:AB%2FC'


# ==== PR N1's types ====================================================================

#: Every call tool_masky's client makes (masky_client.py), as the masky type allows it: (url, methods, query names).
MASKY_ALLOW = [
    ('^/api/avatars(/public)?$', {'GET'}, None),
    ('^/api/avatars/lookup$', {'GET'}, '^user$'),
    ('^/api/avatars$', {'POST'}, None),
    ('^/api/avatars/[^/]+$', {'PATCH'}, None),
    ('^/api/avatars/[^/]+/(train|voice|public)$', {'POST'}, None),
    ('^/api/avatars/stream-identity$', {'GET', 'PUT'}, None),
    ('^/api/voices$', {'GET'}, None),
    ('^/api/avatars/[^/]+/images$', {'GET'}, '^avatarowneruserid$'),
    ('^/api/avatars/[^/]+/images$', {'POST'}, None),
    ('^/api/avatars/[^/]+/speak$', {'POST'}, None),
    ('^/api/avatars/speak/[^/]+$', {'GET'}, None),
    ('^/api/videos/generate$', {'POST'}, None),
    ('^/api/videos/[^/]+$', {'GET'}, None),
    ('^/api/images/(generate|edit)$', {'POST'}, None),
    ('^/api/conversations$', {'POST'}, None),
    ('^/api/conversations/by-slug/[^/]+$', {'GET'}, None),
    ('^/api/conversations/[^/]+/(turn|visibility|avatar-image)$', {'POST'}, None),
    ('^/api/conversations/[^/]+$', {'DELETE'}, None),
    ('^/api/conversations/[^/]+/turns/[^/]+$', {'DELETE'}, None),
    ('^/api/conversations/[^/]+/turns/[^/]+/restore$', {'POST'}, None),
    ('^/api/avatars/[^/]+/agent-binding$', {'GET', 'PUT', 'DELETE'}, None),
]


def test_the_shipped_masky_writes_its_key_as_bearer_and_allows_only_the_nodes_calls():
    masky = fixture_types().get('masky')
    # masky.ai with the /api client base; a connection's own endpoint (the node's staging baseUrl before)
    assert (masky.origin, masky.origin_field, masky.client_base) == ('https://masky.ai', '', '/api')
    assert masky.custom_origin_field == 'customEndpoint'
    assert masky.fields == ('apikey', 'customEndpoint')
    (placement,) = masky.auth
    assert (placement.kind, placement.name, placement.value.text, placement.optional) == (
        'header',
        'authorization',
        'Bearer $apikey',
        False,
    )
    # The Test: the key's own avatars, a 401 for a wrong key
    assert (masky.test.method, masky.test.path, masky.test.expect, masky.test.scoped) == (
        'GET',
        '/api/avatars',
        (200,),
        False,
    )
    # no scopes, regions, host template, CA, signer, token trade or usage parser
    assert not masky.scoped and masky.regions == () and masky.host_template is None and masky.tls is None
    assert masky.signing is None and masky.token_flow is None and not masky.usage and not masky.body_targets
    assert masky.transport == 'http' and masky.label == 'Masky'
    # only the calls its node makes: an allow list and no deny list
    assert masky.rules.enforced and masky.rules.deny == ()
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in masky.rules.allow
    ] == [(url, methods, (), (), names) for url, methods, names in MASKY_ALLOW]
    # the key is secret and required; the custom endpoint a plain, optional field
    properties = {prop['name']: prop for prop in fixture_schemas()['masky']['properties']}
    assert properties['apikey'].get('secret') is True and properties['apikey'].get('required') is True
    assert not properties['customEndpoint'].get('secret') and not properties['customEndpoint'].get('required')


# ==== PR N1's types =====================================================================

#: A repository's path as the git type's rules name one: 1 to 24 segments of unreserved characters or %20.
GIT_REPO = '^(/(?:[A-Za-z0-9._~-]|%20)+){1,24}'


def test_the_shipped_git_type_writes_basic_at_the_connections_server_and_allows_only_smart_http():
    git = fixture_types().get('git')
    # the forge the connection names, no client base: a repository's path starts at the server's root
    assert (git.origin, git.origin_field, git.client_base) == ('', 'url', '')
    assert git.fields == ('url', 'username', 'token')
    # HTTP Basic, the user name and the token as the password: what libgit2 sent (pygit2.UserPass)
    (placement,) = git.auth
    assert (placement.kind, placement.name, placement.optional) == ('header', 'authorization', False)
    assert placement.basic is not None and placement.basic.names == ('username', 'token')
    # git's smart HTTP only: the refs (the service pinned, the one query name), then a fetch's or a push's POST
    assert git.rules.enforced and git.rules.deny == ()
    assert [(rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in git.rules.allow] == [
        (GIT_REPO + '/info/refs$', {'GET'}, (), (('service', '^git-(upload|receive)-pack$'),), '^service$'),
        (GIT_REPO + '/git-(upload|receive)-pack$', {'POST'}, (), (), None),
    ]
    # no Test (no one request proves a token on every forge), no scopes, region, custom origin, CA or signer
    assert git.test is None and not git.scoped and git.regions == () and git.custom_origin_field == ''
    assert git.tls is None and git.signing is None and git.token_flow is None and not git.usage
    assert git.transport == 'http' and git.label == 'Git (HTTPS)'
    # the token is secret and required; the user name required, git by default; the URL a plain field
    properties = {prop['name']: prop for prop in fixture_schemas()['git']['properties']}
    assert properties['token'].get('secret') is True and properties['token'].get('required') is True
    assert properties['username'].get('default') == 'git' and not properties['username'].get('secret')
    assert properties['url'].get('required') is True and not properties['url'].get('secret')


def test_the_shipped_microsoft_users_reaches_the_users_listed_and_one_users_id_by_name():
    users = fixture_types().get('microsoft_users')
    rules = users.rules.allow
    assert len(rules) == 32
    # every rule but the last names a listed user, and takes query names from one list only
    names = '^([$](select|top|skip|filter|search|skiptoken|deltatoken)|startdatetime|enddatetime|format)$'
    assert all(rule.url.startswith('^/v1\\.0/users/($scopes)/') for rule in rules[:-1])
    assert {rule.query_names for rule in rules[:-1]} == {names}
    assert all(rule.query == () and rule.headers == () for rule in rules)
    # the last: any one user by principal name, an "@" in it (OneDrive's invite check), never a
    # listing, $select its one query name
    segment = '(?:[^/()$%]|%[013-9A-Fa-f][0-9A-Fa-f]|%2[0-35-7A-Ea-e])'
    assert (rules[-1].url, set(rules[-1].methods), rules[-1].query, rules[-1].query_names) == (
        f'^/v1\\.0/users/{segment}+(?:@|%40){segment}+$',
        {'GET'},
        (),
        '^[$]select$',
    )
    # Word's PDF export writes by its folder's item id in the user's own drive: no rule names a drive by id
    name = '(?:[^/:%]|%[0-24-9A-Fa-f][0-9A-Fa-f]|%3[0-9B-Fb-f])'
    export = [rule for rule in rules if rule.url.startswith('^/v1\\.0/users/($scopes)/drive/items/(?:')]
    assert [(rule.url, set(rule.methods)) for rule in export] == [
        (f'^/v1\\.0/users/($scopes)/drive/items/{name}+:/{name}+:/content$', {'PUT'})
    ]
    assert not [rule for rule in rules if '/drives/' in rule.url]
    # its users are an array of UPNs, kept at scopes[].user; the minted token is hidden and never entered
    properties = {prop['name']: prop for prop in fixture_schemas()['microsoft_users']['properties']}
    assert (properties['scopes']['type'], properties['scopes']['item']['path']) == ('array', 'scopes[].user')
    assert properties['accessToken'].get('hidden') is True and properties['clientSecret'].get('secret') is True


# ==== PR N1's types =====================================================================

#: Every call aparavi_aql's client makes, as the aparavi type allows it: (url, methods, query names).
APARAVI_ALLOW = [
    ('^/server/api/v3/database/query$', {'POST'}, None),
    ('^/server/api/v3/database/query$', {'GET'}, '^(select|options)$'),
]


def test_the_shipped_aparavi_signs_in_with_basic_at_the_connections_url_and_allows_only_the_nodes_calls():
    aparavi = fixture_types().get('aparavi')
    # an Aparavi server at the URL the connection names, its path the node's own (no clientBase)
    assert (aparavi.origin, aparavi.origin_field, aparavi.client_base) == ('', 'url', '')
    assert aparavi.fields == ('url', 'user', 'password')
    # the user and password as requests' HTTPBasicAuth wrote them, never optional
    (placement,) = aparavi.auth
    assert (placement.kind, placement.name, placement.value, placement.optional) == (
        'header',
        'authorization',
        None,
        False,
    )
    assert placement.basic.names == ('user', 'password')
    assert placement.write({'user': 'root', 'password': 'openSesame'}.get) == 'Basic cm9vdDpvcGVuU2VzYW1l'
    # the two calls of aql_client, and nothing else
    assert aparavi.rules.enforced and aparavi.rules.deny == ()
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in aparavi.rules.allow
    ] == [(url, methods, (), (), names) for url, methods, names in APARAVI_ALLOW]
    # its Test validates a fixed query without running it
    assert (aparavi.test.method, aparavi.test.expect, aparavi.test.scoped) == ('GET', (200,), False)
    assert aparavi.test.path.startswith('/server/api/v3/database/query?select=')
    assert 'options=%7B%22validate%22%3Atrue%7D' in aparavi.test.path
    # no scopes, region, host template, custom origin, CA, signer, token trade or usage parser
    assert not aparavi.scoped and aparavi.regions == () and aparavi.host_template is None
    assert aparavi.custom_origin_field == '' and aparavi.tls is None and aparavi.signing is None
    assert aparavi.token_flow is None and not aparavi.usage and not aparavi.body_targets
    assert aparavi.transport == 'http' and aparavi.label == 'Aparavi'
    # the user is required and plain; the password secret, optional (Basic writes an empty one) and kept exactly
    properties = {prop['name']: prop for prop in fixture_schemas()['aparavi']['properties']}
    assert properties['url'].get('required') is True and not properties['url'].get('secret')
    assert properties['user'].get('required') is True and not properties['user'].get('secret')
    assert properties['password'].get('secret') is True and not properties['password'].get('required')
    assert aparavi.untrimmed == frozenset({'password'})


def test_the_microsoft_type_is_relabelled_sharepoint_and_nothing_else_of_it_changes():
    """Its id, fields and rules are as before (a stored row keeps working); only its label is new."""
    types = fixture_types()
    microsoft = types.get('microsoft')
    assert microsoft.label == 'SharePoint (app)'
    assert microsoft.fields == ('tenantId', 'clientId', 'clientSecret', 'accessToken')
    assert (microsoft.origin, microsoft.client_base, microsoft.token_flow.name) == (
        'https://graph.microsoft.com',
        '/v1.0',
        'microsoft-client-credentials',
    )
    assert not microsoft.scoped and len(microsoft.rules.allow) == 6
    assert types.get('microsoft_users').label == 'Microsoft 365 users (app)'
    # the types whose credential is a token the proxy mints
    assert {t.name: t.token_flow.name for t in types if t.token_flow} == {
        'microsoft': 'microsoft-client-credentials',
        'microsoft_users': 'microsoft-client-credentials',
        'google_storage': 'google-service-account-storage-read',
        'firestore': 'google-service-account-datastore',
    }


def test_only_openai_has_stream_usage_asked_for():
    assert [t.name for t in fixture_types() if t.include_usage] == ['openai']


def test_the_discord_gateway_takes_its_token_in_identify_and_resume_only():
    gateway = fixture_types().get('discord_gateway')
    (frame,) = gateway.frames
    assert (frame.pointer, frame.when, gateway.origin) == ('/d/token', (('/op', (2, 6)),), 'https://gateway.discord.gg')


def test_qdrant_has_scopes_and_an_allow_list_naming_them():
    qdrant = fixture_types().get('qdrant')
    assert qdrant.scoped and qdrant.rules.enforced
    assert qdrant.fields == ('url', 'apikey', 'scopes', 'caCertificate')
    assert qdrant.rules.allow[0].url == '^/collections/($scopes)(/|$)'
    assert not fixture_types().get('openai').rules.enforced


def test_qdrant_takes_a_keyless_server_and_a_private_ca():
    qdrant = fixture_types().get('qdrant')
    # The key is optional, and so is its placement: a keyless connection sends no api-key header
    (placement,) = qdrant.auth
    assert (placement.kind, placement.name, placement.value.text, placement.optional) == (
        'header',
        'api-key',
        '$apikey',
        True,
    )
    assert placement.left_out({'url': 'http://qdrant.internal:6333'}.get)
    assert placement.left_out({'apikey': ''}.get) and not placement.left_out({'apikey': 'k'}.get)
    # A CA its certificate is checked against, beside the usual roots; never the switch that turns the check off
    assert (qdrant.tls.ca, qdrant.tls.verify) == ('caCertificate', '')


def test_qdrant_checks_the_collections_a_query_or_a_new_collection_names_in_its_body():
    query, init = fixture_types().get('qdrant').body_targets
    assert query.matches('POST', '/collections/docs/points/query')
    # with a trailing "/" too, which the allow rule takes
    assert query.matches('POST', '/collections/docs/points/query/') and init.matches('PUT', '/collections/docs/')
    assert [p.text for p in query.paths] == ['/lookup_from/collection', '/prefetch*/lookup_from/collection']
    assert init.matches('PUT', '/collections/docs') and [p.text for p in init.paths] == ['/init_from/collection']
    assert not query.matches('POST', '/collections/docs/points/search') and not init.matches(
        'POST', '/collections/docs'
    )
    # Astra DB's Data API names its collection in a body too (R121); no other type does
    assert [t.name for t in fixture_types() if t.body_targets] == ['astra', 'qdrant']


# ==== A type the proxy refuses ==========================================================


@pytest.mark.parametrize('name', ['', 'Open', 'open-ai', 'open ai', 'a.b', 'x' * 65, 7])
def test_a_type_name_is_a_short_name(name):
    _refused(bearer(), name=name, match='lowercase')


def test_a_type_is_an_object_that_names_itself():
    _refused(['auth'], match='is an object')
    _refused({**bearer(), 'type': 'other'}, match='names itself')
    assert parse_type('acme', {**bearer(), 'type': 'acme'}).name == 'acme'


def test_a_key_a_type_does_not_take_is_refused_so_a_misspelt_allow_is_never_ignored():
    _refused({**bearer(), 'allows': [{'url': '^/'}]}, match='allows')
    # a node's scopes ride on its schema's block, never on the type
    _refused({**bearer(), 'scopes': []}, match='scopes')


@pytest.mark.parametrize('auth', [None, [], 'header'])
def test_a_type_says_where_its_credential_goes(auth):
    _refused(kind(auth), match='auth lists')


@pytest.mark.parametrize('properties', [None, [], ['credential.apikey'], {'apikey': {}}, [{'path': 'apikey'}]])
def test_properties_are_the_expanded_fields(properties):
    _refused({**bearer(), 'properties': properties}, match='properties|field')


@pytest.mark.parametrize(
    'entry, match',
    [
        ('header', 'is an object'),
        ({'type': 'cookie', 'name': 'x', 'value': '$apikey'}, 'cookie'),
        ({'type': ['header'], 'name': 'x', 'value': '$apikey'}, 'is of type'),  # never a dict lookup's TypeError
        ({'name': 'x', 'value': '$apikey'}, 'is of type'),
        ({'type': 'sign', 'sign': ['aws-sigv4']}, 'no signer'),
        ({'type': 'header', 'name': 'x', 'value': '$apikey', 'prefix': 'Bearer '}, 'prefix'),
        ({'type': 'header', 'value': '$apikey'}, 'names its header'),
        ({'type': 'header', 'name': 'bad header', 'value': '$apikey'}, 'not a header name'),
        ({'type': 'header', 'name': 'Host', 'value': '$apikey'}, 'writes itself'),
        ({'type': 'header', 'name': 'x-rr-engine', 'value': '$apikey'}, 'writes itself'),
        ({'type': 'header', 'name': 'x-rr-binding', 'value': '$apikey'}, 'writes itself'),
        ({'type': 'query', 'value': '$apikey'}, 'names its query'),
        ({'type': 'header', 'name': 'x', 'value': 'cost $5'}, 'names no field'),
        ({'type': 'header', 'name': 'x', 'value': '$'}, 'names no field'),
        ({'type': 'header', 'name': 'x', 'value': '$$apikey'}, 'names no field'),  # there is no escape
        ({'type': 'header', 'name': 'x', 'value': 'Bearer $password'}, 'no field of the type'),
        ({'type': 'header', 'name': 'x', 'value': ''}, 'is text'),
        ({'type': 'header', 'name': 'x', 'value': 42}, 'is text'),
        ({'type': 'url', 'value': 'bot$apikey'}, 'path prefix'),
        ({'type': 'url', 'value': '/bot$apikey?x=1'}, 'path prefix'),
        ({'type': 'url', 'value': '/bot$apikey', 'name': 'x'}, 'does not take'),
        ({'type': 'frame', 'pointer': 'd.token', 'when': {'/op': [2]}, 'value': '$apikey'}, 'JSON pointer'),
        ({'type': 'frame', 'pointer': '/d/token', 'value': '$apikey'}, 'names the frames'),
        ({'type': 'frame', 'pointer': '/d/token', 'when': {}, 'value': '$apikey'}, 'names the frames'),
        ({'type': 'frame', 'pointer': '/d/token', 'when': {'op': [2]}, 'value': '$apikey'}, 'by JSON pointer'),
        ({'type': 'frame', 'pointer': '/d/token', 'when': {'/op': []}, 'value': '$apikey'}, 'lists the values'),
        ({'type': 'frame', 'pointer': '/d/token', 'when': {'/op': [{}]}, 'value': '$apikey'}, 'lists the values'),
        # optional: a flag, on a header or a query parameter only
        ({'type': 'header', 'name': 'x', 'value': '$apikey', 'optional': 'yes'}, 'optional is true or false'),
        ({'type': 'query', 'name': 'k', 'value': '$apikey', 'optional': 1}, 'optional is true or false'),
        ({'type': 'header', 'name': 'x', 'value': '$apikey', 'optional': None}, 'optional is true or false'),
        ({'type': 'url', 'value': '/bot$apikey', 'optional': True}, 'optional, which a url placement does not take'),
        (
            {'type': 'frame', 'pointer': '/d/token', 'when': {'/op': [2]}, 'value': '$apikey', 'optional': True},
            'optional, which a frame placement does not take',
        ),
        (
            {'type': 'sign', 'sign': 'aws-sigv4', 'values': {'secretAccessKey': '$apikey'}, 'optional': True},
            'optional, which a sign placement does not take',
        ),
    ],
)
def test_a_placement_the_proxy_cannot_apply_is_refused(entry, match):
    _refused(kind([entry], 'https://gw.example', ('apikey',)), match=match)


def test_a_constant_value_is_written_as_it_is():
    entry = {'type': 'header', 'name': 'anthropic-version', 'value': '2023-06-01'}
    ctype = parse_type('acme', kind([*BEARER, entry]))
    assert ctype.auth[1].value.render({}.get) == '2023-06-01'


# ==== Optional placements ===============================================================


def _required(name):
    """One expanded field the type requires (``required: true``), as the engine resolves it."""
    return {**field(name), 'required': True}


def test_an_optional_header_or_query_reading_fields_the_type_does_not_require_loads():
    ctype = parse_type(
        'acme',
        kind(
            [
                {**BEARER[0], 'optional': True},
                {'type': 'query', 'name': 'key', 'value': '$apikey', 'optional': True},
                {'type': 'header', 'name': 'x-server', 'value': '$url', 'optional': False},
                {'type': 'header', 'name': 'x-plain', 'value': '$url'},
            ]
        ),
    )
    assert [(p.kind, p.name, p.optional) for p in ctype.auth] == [
        ('header', 'authorization', True),
        ('query', 'key', True),
        ('header', 'x-server', False),
        ('header', 'x-plain', False),
    ]


def test_an_optional_placement_is_left_out_when_a_field_it_reads_is_missing_or_empty():
    ctype = parse_type(
        'acme',
        kind(
            [{'type': 'header', 'name': 'x-pair', 'value': '$apikey:$signing', 'optional': True}, *BEARER],
            names=('url', 'apikey', 'signing'),
        ),
    )
    pair, bearer_placement = ctype.auth

    # Left out whole when any field it reads is missing or empty, never written half
    for held in ({}, {'apikey': ''}, {'apikey': 'k'}, {'apikey': 'k', 'signing': ''}):
        assert pair.left_out(held.get), held
    assert not pair.left_out({'apikey': 'k', 'signing': 's'}.get)

    # One that is not optional is never left out: it is written, or refused for a missing field
    assert not bearer_placement.left_out({}.get)
    with pytest.raises(FieldMissing):
        bearer_placement.value.render({}.get)


@pytest.mark.parametrize(
    'properties, value',
    [
        ([field('url'), _required('apikey')], 'Bearer $apikey'),
        # In a group, where a type's fields may be too
        (
            [
                field('url'),
                {
                    'name': 'keys',
                    'title': 'Keys',
                    'properties': [{**_required('apikey'), 'path': 'keys.apikey'}],
                },
            ],
            'Bearer $apikey',
        ),
        # Beside a field it may read
        ([field('url'), _required('apikey')], '$url:$apikey'),
    ],
    ids=['at the top', 'in a group', 'beside one it may read'],
)
@pytest.mark.parametrize('placement', ['header', 'query'])
def test_an_optional_placement_reading_a_field_the_type_requires_is_refused(properties, value, placement):
    """Optional is said outright, never inferred from required: a required field is never left out."""
    schema = {
        'label': 'Test',
        'properties': properties,
        'origin': 'https://gw.example',
        'auth': [{'type': placement, 'name': 'key', 'value': value, 'optional': True}],
    }
    _refused(schema, match='auth entry 1 is optional, but its value reads apikey, which the type requires$')

    # The same placement, not optional, loads: it is refused at a request without the field instead
    schema['auth'][0]['optional'] = False
    assert parse_type('acme', schema).auth[0].optional is False


#: An S3 connection's fields, as a type that signs with aws-sigv4 reads them.
S3_FIELDS = ('url', 'accessKeyId', 'secretAccessKey', 'region', 'sessionToken')

#: Its sign placement's values: every one the signer needs, and the one it may take.
S3_VALUES = {
    'accessKeyId': '$accessKeyId',
    'secretAccessKey': '$secretAccessKey',
    'region': '$region',
    'service': 's3',
    'sessionToken': '$sessionToken',
}


def test_a_type_that_signs_holds_its_signer_and_the_values_it_signs_with():
    ctype = parse_type('s3', kind([{'type': 'sign', 'sign': 'aws-sigv4', 'values': S3_VALUES}], names=S3_FIELDS))
    (placement,) = ctype.auth
    assert ctype.signing is placement and placement.signer.name == 'aws-sigv4' and placement.value is None
    assert {name: template.text for name, template in placement.values} == S3_VALUES
    # A type whose credential is placed has no signer
    assert parse_type('acme', bearer()).signing is None


@pytest.mark.parametrize(
    'values, match',
    [
        ({'accessKeyId': '$accessKeyId'}, 'gives the aws-sigv4 signer no region, secretAccessKey, service'),
        ({**S3_VALUES, 'key': '$apikey'}, 'gives the aws-sigv4 signer key, which it does not take'),
        ({**S3_VALUES, 'region': '$zone'}, 'value region reads zone, which is no field of the type'),
        ({**S3_VALUES, 'service': ''}, 'is text'),
        (['$accessKeyId'], 'values are an object of templates'),
    ],
    ids=['missing', 'extra', 'unknown-field', 'empty', 'not-an-object'],
)
def test_a_sign_placement_gives_its_signer_every_value_it_needs_and_none_else(values, match):
    _refused(kind([{'type': 'sign', 'sign': 'aws-sigv4', 'values': values}], names=S3_FIELDS), match=match)


def test_a_type_that_signs_takes_its_credential_nowhere_else():
    sign = {'type': 'sign', 'sign': 'aws-sigv4', 'values': S3_VALUES}
    _refused(kind([sign, *BEARER], names=(*S3_FIELDS, 'apikey')), match='signed takes its credential nowhere else')


def test_an_unknown_signer_is_refused():
    _refused(kind([{'type': 'sign', 'sign': 'my-hmac'}]), match='no signer')


@pytest.mark.parametrize(
    'rules',
    [
        {'deny': [{'header': {'authorization': '^AWS4-HMAC-SHA256 '}}]},
        {'allow': [{'url': '^/', 'header': {'Authorization': '^AWS4-HMAC-SHA256 '}}]},
        {'deny': [{'header': {'x-amz-date': '^'}}]},
        {'deny': [{'header': {'x-amz-security-token': '^'}}]},
    ],
)
def test_a_rule_on_a_header_the_signer_writes_is_refused(rules):
    # The rules judge a request before it is signed: the signer's own headers are not there yet
    sign = {'type': 'sign', 'sign': 'aws-sigv4', 'values': S3_VALUES}
    _refused(kind([sign], names=S3_FIELDS, **rules), match='which the aws-sigv4 signer writes after the rules')


def test_a_rule_on_a_header_azures_signer_writes_is_refused_and_one_it_forwards_is_taken():
    sign = {'type': 'sign', 'sign': 'azure-shared-key', 'values': {'account': '$account', 'accountKey': '$key'}}
    names = ('url', 'account', 'key')
    _refused(kind([sign], names=names, deny=[{'header': {'x-ms-date': '^'}}]), match='azure-shared-key signer writes')
    # a header the engine sends and the signer forwards as it is: judged as sent
    assert parse_type('acme', kind([sign], names=names, deny=[{'header': {'x-ms-copy-source': '^'}}])).signing


MINTED = {'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}
FLOW_FIELDS = ('tenantId', 'clientId', 'clientSecret', 'accessToken')


@pytest.mark.parametrize(
    'auth, rules',
    [
        ([MINTED], {'allow': [{'url': '^/', 'header': {'authorization': '^Bearer ey'}}]}),
        ([MINTED], {'deny': [{'header': {'Authorization': '^Bearer x'}}]}),
        (
            [{'type': 'query', 'name': 'access_token', 'value': '$accessToken'}],
            {'deny': [{'query': {'access_token': '^x'}}]},
        ),
    ],
)
def test_a_rule_on_what_a_placement_writes_from_a_minted_field_is_refused(auth, rules):
    # The relay judges a request with a stand-in where the minted token goes, so a refused one mints nothing
    schema = kind(auth, 'https://graph.microsoft.com', names=FLOW_FIELDS, token='microsoft-client-credentials', **rules)
    _refused(schema, match='microsoft-client-credentials token flow mints')


def test_a_token_flow_types_rules_on_other_headers_and_names_are_taken():
    rules = {
        'allow': [{'url': '^/', 'header': {'content-type': '^application/json'}, 'queryNames': '^[$]top$'}],
        'deny': [{'header': {'x-other': '^'}}],
    }
    schema = kind(
        [MINTED], 'https://graph.microsoft.com', names=FLOW_FIELDS, token='microsoft-client-credentials', **rules
    )
    assert parse_type('acme', schema).token_flow.name == 'microsoft-client-credentials'


#: A Google service account type's fields, as a type naming that flow declares them.
GOOGLE_FIELDS = ('serviceAccountKey', 'accessToken')


@pytest.mark.parametrize(
    'flow, origin, names, secret',
    [
        ('microsoft-client-credentials', 'https://graph.microsoft.com', FLOW_FIELDS, 'clientSecret'),
        ('google-service-account-storage', 'https://storage.googleapis.com', GOOGLE_FIELDS, 'serviceAccountKey'),
    ],
)
def test_a_token_flows_secret_field_declared_plain_is_refused_and_declared_secret_is_taken(flow, origin, names, secret):
    # A plain field is stored unsealed and listed: the flow names the fields it
    # reads as secrets, and a type declaring one of them plain is refused (R318)
    schema = kind([MINTED], origin, names=names, token=flow)
    assert parse_type('acme', schema).token_flow.name == flow
    for prop in schema['properties']:
        if prop['name'] == secret:
            del prop['secret']
    _refused(
        schema, match=f'its {flow} token flow reads {secret} as a secret, which the type declares as a plain field'
    )


#: Forms of ``tls`` both parsers take on a plain type (url, apikey): a CA alone. The engine's test
#: "a tls member is checked in the proxy's words" reads the same lists.
TLS_TAKEN = [{'ca': '$url'}]

#: Forms both refuse on that type, and the refusal each gets.
TLS_REFUSED = [
    ({'x': '$url'}, 'has a "tls" that is not {"ca": "$field", "verify": "$field"}'),
    ({}, 'has a "tls" that is not {"ca": "$field", "verify": "$field"}'),
    ([], 'has a "tls" that is not {"ca": "$field", "verify": "$field"}'),
    ({'ca': 'url'}, 'has a "tls" that is not {"ca": "$field", "verify": "$field"}'),
    ({'ca': '$'}, 'has a "tls" that is not {"ca": "$field", "verify": "$field"}'),
    (
        {'verify': '$url'},
        'has a "tls" verify, which only a type whose requests are signed may name: any other would send its '
        'secret to whoever answers',
    ),
    (
        {'ca': '$url', 'verify': '$url'},
        'has a "tls" whose ca and verify both read $url: a CA\'s text and the verify switch are two fields',
    ),
    ({'ca': '$nope'}, 'reads $nope, which is none of its fields'),
    (
        {'ca': '$apikey'},
        'has a "tls" that reads $apikey, a field with "secret": true - a CA and the verify switch are plain fields',
    ),
]


def test_a_tls_member_written_null_is_refused_as_the_engine_refuses_it():
    assert 'has a "tls" that is not' in str(_refused({**bearer(), 'tls': None}))


@pytest.mark.parametrize('tls', TLS_TAKEN)
def test_a_tls_form_both_parsers_take_is_read(tls):
    assert parse_type('acme', bearer(tls=tls)).tls is not None


@pytest.mark.parametrize('tls, refusal', TLS_REFUSED)
def test_a_tls_form_both_parsers_refuse_is_refused_in_the_engines_words(tls, refusal):
    assert refusal in str(_refused(bearer(tls=tls)))


#: Members of a scoped type (url, apikey, scopes; its rule on ``/c/($scopes)``) both parsers take for
#: ``scopePatterns``. The engine's test "a scopePatterns member is checked in the proxy's words" reads
#: the same lists.
SCOPE_PATTERNS_TAKEN = [
    {'scopePatterns': True, 'objectPaths': ['/c/{scope}/{object*}']},
    {'scopePatterns': False},
    {'scopePatterns': False, 'objectPaths': ['/c/{scope}/{object*}']},
]

#: Members both refuse on that type, and the refusal each gets.
SCOPE_PATTERNS_REFUSED = [
    ({'scopePatterns': 'true'}, 'has a "scopePatterns" that is not true or false'),
    ({'scopePatterns': 1}, 'has a "scopePatterns" that is not true or false'),
    ({'scopePatterns': None}, 'has a "scopePatterns" that is not true or false'),
    (
        {'scopePatterns': True},
        'has "scopePatterns" but no "objectPaths": a pattern names the scope an object path starts with',
    ),
]


def _scoped_type(**members):
    return bearer(scoped=True, allow=[{'url': '^/c/($scopes)(/|$)'}], **members)


@pytest.mark.parametrize('members', SCOPE_PATTERNS_TAKEN)
def test_a_scope_patterns_member_both_parsers_take_is_read(members):
    ctype = parse_type('acme', _scoped_type(**members))
    assert ctype.scope_patterns is members['scopePatterns']


@pytest.mark.parametrize('members, refusal', SCOPE_PATTERNS_REFUSED)
def test_a_scope_patterns_member_both_parsers_refuse_is_refused_in_the_engines_words(members, refusal):
    assert refusal in str(_refused(_scoped_type(**members)))


#: Members of that type both parsers take for ``scopeListing``; the engine's "a scopeListing member is
#: checked in the proxy's words" reads the same lists.
SCOPE_LISTING_TAKEN = [
    {'scopePatterns': True, 'objectPaths': ['/c/{scope}/{object*}'], 'scopeListing': 's3-list-buckets'},
    {'scopePatterns': True, 'objectPaths': ['/c/{scope}/{object*}'], 'scopeListing': 'azure-list-containers'},
    {'scopeListing': ''},
]

#: Members both refuse on that type, and the refusal each gets.
SCOPE_LISTING_REFUSED = [
    (
        {'scopePatterns': True, 'objectPaths': ['/c/{scope}/{object*}'], 'scopeListing': 'gcs-list-buckets'},
        'has a "scopeListing" that names no listing the proxy filters (s3-list-buckets or azure-list-containers)',
    ),
    (
        {'scopePatterns': True, 'objectPaths': ['/c/{scope}/{object*}'], 'scopeListing': True},
        'has a "scopeListing" that names no listing the proxy filters (s3-list-buckets or azure-list-containers)',
    ),
    (
        {'scopeListing': 's3-list-buckets'},
        'has "scopeListing" but no "scopePatterns": a listing is filtered to the connection\'s patterns',
    ),
    (
        {'scopePatterns': False, 'scopeListing': 's3-list-buckets'},
        'has "scopeListing" but no "scopePatterns": a listing is filtered to the connection\'s patterns',
    ),
]


@pytest.mark.parametrize('members', SCOPE_LISTING_TAKEN)
def test_a_scope_listing_member_both_parsers_take_is_read(members):
    assert parse_type('acme', _scoped_type(**members)).scope_listing == members['scopeListing']


@pytest.mark.parametrize('members, refusal', SCOPE_LISTING_REFUSED)
def test_a_scope_listing_member_both_parsers_refuse_is_refused_in_the_engines_words(members, refusal):
    assert refusal in str(_refused(_scoped_type(**members)))


def test_a_grpc_type_takes_no_scope_listing():
    assert 'has the transport grpc, which has no "scopeListing"' in str(_refused(_grpc(scopeListing='')))


def test_the_shipped_stores_name_their_listings():
    listings = {ctype.name: ctype.scope_listing for ctype in fixture_types() if ctype.scope_listing}
    assert listings == {'s3': 's3-list-buckets', 'azure_blob': 'azure-list-containers'}


def test_a_grpc_type_takes_no_scope_patterns():
    assert 'has the transport grpc, which has no "scopePatterns"' in str(_refused(_grpc(scopePatterns=False)))


def test_the_shipped_stores_take_patterns_and_no_other_type_does():
    taking = {ctype.name for ctype in fixture_types() if ctype.scope_patterns}
    assert taking == {'s3', 'azure_blob', 'google_storage'}


def test_a_pattern_that_is_not_one_is_refused_for_a_type_that_takes_them_and_read_as_a_name_elsewhere():
    patterned = parse_type('acme', _scoped_type(scopePatterns=True, objectPaths=['/c/{scope}/{object*}']))
    plain = parse_type('acme', _scoped_type())
    assert scope_pattern_refusal(patterned, ['logs-*', '[ab'], 'fields.scopes') == (
        'fields.scopes holds a pattern where a "[" opens a class it never closes'
    )
    assert scope_pattern_refusal(patterned, ['logs-*', '[ab]*', 'plain'], 'fields.scopes') is None
    # every target a name on a type that takes no patterns: a quoted database name may hold "["
    assert scope_pattern_refusal(plain, ['[ab'], 'fields.scopes') is None


#: Forms of ``customOrigin`` both parsers take on a plain type (url, apikey, and host in a
#: group). The engine's test "a customOrigin member is checked in the proxy's words" reads the
#: same lists, on the same type.
CUSTOM_ORIGIN_TAKEN = ['$url']

#: Forms both refuse on that type, and the refusal each gets.
CUSTOM_ORIGIN_REFUSED = [
    ('url', 'has a "customOrigin" that is not "$field"'),
    ('$', 'has a "customOrigin" that is not "$field"'),
    (7, 'has a "customOrigin" that is not "$field"'),
    # present, even null, is checked: the engine refuses "customOrigin": null, never reads it as absent
    (None, 'has a "customOrigin" that is not "$field"'),
    ('$nope', 'reads $nope, which is none of its fields'),
    ('$apikey', 'has a "customOrigin" that reads $apikey, a field with "secret": true - an origin is a plain field'),
    # a connection's fields are kept by path: one in a group would never be read
    ('$host', 'has a "customOrigin" that reads $host, which is not one top-level field of the type'),
]


def _custom_origin_type(custom):
    """The plain type both parsers' customOrigin lists are read on: url, apikey, and host in a group."""
    schema = bearer('https://api.example.com', names=('url', 'apikey'), customOrigin=custom)
    schema['properties'].append({'name': 'more', 'properties': [{**field('host'), 'path': 'more.host'}]})
    return schema


@pytest.mark.parametrize('custom', CUSTOM_ORIGIN_TAKEN)
def test_a_custom_origin_form_both_parsers_take_is_read(custom):
    assert parse_type('acme', _custom_origin_type(custom)).custom_origin_field == 'url'


@pytest.mark.parametrize('custom, refusal', CUSTOM_ORIGIN_REFUSED)
def test_a_custom_origin_form_both_parsers_refuse_is_refused_in_the_engines_words(custom, refusal):
    assert refusal in str(_refused(_custom_origin_type(custom)))


def test_a_custom_origin_member_written_null_is_refused_as_the_engine_refuses_it():
    # Read as absent, the type would parse here and be refused by the engine: the parsers would disagree
    assert 'has a "customOrigin" that is not "$field"' in str(_refused({**bearer(), 'customOrigin': None}))
    assert parse_type('acme', bearer()).custom_origin_field == ''


#: The fields deciding where each shipped type's secret goes, or how safely (sending_fields): an
#: update changing one carries the secret again (cmd_credentials).
SENDING_FIELDS = {
    # A fixed origin and no TLS fields: nothing a connection changes moves its key
    'openai': set(),
    'microsoft': set(),
    'discord': set(),
    # origin "$url", and a CA
    'qdrant': {'url', 'caCertificate'},
    'milvus': {'url', 'caCertificate'},
    'opensearch': {'url', 'caCertificate'},
    # customOrigin
    'reducto': {'customEndpoint'},
    'google_storage': {'customEndpoint'},
    'masky': {'customEndpoint'},
    # regions; a host template
    'qianfan': {'region'},
    'pipedrive': {'company'},
    'gmi': {'deployment'},
    # origin "$endpoint" and tls (a signing type: its verify switch too); not the region or account it signs with
    's3': {'endpoint', 'caCertificate', 'verifyCertificate'},
    'azure_blob': {'endpoint', 'caCertificate', 'verifyCertificate'},
    # a login's host and port, and its TLS as the login lane reads it; not its users
    'postgres': {'host', 'port', 'sslmode', 'sslrootcert'},
    'mysql': {'host', 'port', 'sslmode', 'sslrootcert'},
}


@pytest.mark.parametrize('name', sorted(SENDING_FIELDS))
def test_the_fields_deciding_where_a_secret_goes_are_read_from_the_types_members(name):
    assert sending_fields(fixture_types().get(name)) == SENDING_FIELDS[name]


def test_a_login_type_without_the_tls_fields_names_only_its_host_and_port():
    schema = login('postgres')
    schema['properties'] = [prop for prop in schema['properties'] if prop['name'] not in ('sslmode', 'sslrootcert')]
    assert sending_fields(parse_type('db', schema)) == {'host', 'port'}


#: Values of ``defaultPort`` both parsers take on a connection-origin type (url, apikey), and
#: the port each scheme then gets (None: its own 443 or 80). The engine's test "a defaultPort
#: member is checked in the proxy's words" reads the same lists.
DEFAULT_PORT_TAKEN = [
    (6333, {'http': 6333, 'https': 6333}),
    (1, {'http': 1, 'https': 1}),
    (65535, {'http': 65535, 'https': 65535}),
    ({'http': 19530}, {'http': 19530, 'https': None}),
    ({'https': 8443}, {'http': None, 'https': 8443}),
    ({'http': 19530, 'https': 443}, {'http': 19530, 'https': 443}),
]

#: The three refusals, in both parsers' words.
DEFAULT_PORT_NOT_A_PORT = 'has a "defaultPort" that is neither a port from 1 to 65535 nor an object of them by scheme'
DEFAULT_PORT_SCHEMES_REFUSED = 'has a "defaultPort" whose schemes are not one or both of http and https'
DEFAULT_PORT_FOR_HTTP = 'has a "defaultPort" whose port for http is not one from 1 to 65535'

#: Values both refuse on that type, and the refusal each gets (a port is a JSON integer from 1 to 65535).
DEFAULT_PORT_REFUSED = [
    (0, DEFAULT_PORT_NOT_A_PORT),
    (65536, DEFAULT_PORT_NOT_A_PORT),
    (-1, DEFAULT_PORT_NOT_A_PORT),
    (6333.0, DEFAULT_PORT_NOT_A_PORT),
    ('6333', DEFAULT_PORT_NOT_A_PORT),
    (True, DEFAULT_PORT_NOT_A_PORT),
    (None, DEFAULT_PORT_NOT_A_PORT),
    ([6333], DEFAULT_PORT_NOT_A_PORT),
    ({}, DEFAULT_PORT_SCHEMES_REFUSED),
    ({'ftp': 21}, DEFAULT_PORT_SCHEMES_REFUSED),
    ({'HTTP': 19530}, DEFAULT_PORT_SCHEMES_REFUSED),
    ({'http': 19530, 'grpc': 1}, DEFAULT_PORT_SCHEMES_REFUSED),
    ({'http': 0}, DEFAULT_PORT_FOR_HTTP),
    ({'http': '19530'}, DEFAULT_PORT_FOR_HTTP),
    ({'http': 19530.0}, DEFAULT_PORT_FOR_HTTP),
    ({'http': True}, DEFAULT_PORT_FOR_HTTP),
    ({'http': None}, DEFAULT_PORT_FOR_HTTP),
    ({'https': 70000}, 'has a "defaultPort" whose port for https is not one from 1 to 65535'),
]

#: The refusal of a defaultPort on a type whose origin is not a connection's field.
DEFAULT_PORT_NOT_FIELD = 'has a "defaultPort", which only a type whose origin is a connection\'s field ("$field") takes'


@pytest.mark.parametrize('port, by_scheme', DEFAULT_PORT_TAKEN)
def test_a_default_port_both_parsers_take_is_read(port, by_scheme):
    # On an HTTP type, and on a gRPC type (the gRPC relay reads the same origin)
    for schema in (bearer(defaultPort=port), _grpc(defaultPort=port)):
        ctype = parse_type('acme', schema)
        assert {scheme: ctype.default_port_for(scheme) for scheme in ('http', 'https')} == by_scheme


@pytest.mark.parametrize('port, refusal', DEFAULT_PORT_REFUSED)
def test_a_default_port_both_parsers_refuse_is_refused_in_the_engines_words(port, refusal):
    assert refusal in str(_refused(bearer(defaultPort=port)))


def test_a_type_with_no_default_port_keeps_every_schemes_own():
    plain = parse_type('acme', bearer())
    assert plain.default_port == () and plain.default_port_for('http') is None


def test_a_default_port_is_only_for_a_type_whose_origin_is_a_connections_field():
    # A fixed origin, a region's and a host template's name their own port
    assert DEFAULT_PORT_NOT_FIELD in str(_refused(bearer('https://api.example.com', defaultPort=6333)))
    assert DEFAULT_PORT_NOT_FIELD in str(_refused(bearer('https://api.example.com', defaultPort={'http': 19530})))
    assert DEFAULT_PORT_NOT_FIELD in str(_refused(regional(defaultPort=6333)))
    # A frame type's socket opens to its fixed origin
    frame = [{'type': 'frame', 'pointer': '/d/token', 'when': {'/op': [2]}, 'value': '$apikey'}]
    refused = _refused(kind(frame, 'https://gateway.example.com', names=('apikey',), defaultPort=6333))
    assert 'takes its credential in a frame, so it has no "defaultPort"' in str(refused)
    # A login type's login lane resolves its own origin: a member it does not take
    assert 'defaultPort' in str(_refused(login(defaultPort=6333)))


def test_qdrant_s_and_milvus_s_urls_with_no_port_go_where_their_old_nodes_went():
    # Qdrant: the old node always added 6333, and Qdrant Cloud answers REST on it as on 443
    qdrant = fixture_types().get('qdrant')
    assert (qdrant.default_port_for('http'), qdrant.default_port_for('https')) == (6333, 6333)
    # Milvus: the local profile dialled http://host:19530, the cloud profile https://host on 443
    # (a Zilliz Cloud serverless URL names no port)
    milvus = fixture_types().get('milvus')
    assert (milvus.default_port_for('http'), milvus.default_port_for('https')) == (19530, None)
    assert {t.name for t in fixture_types() if t.default_port} == {'qdrant', 'milvus'}


def test_the_types_whose_old_nodes_read_an_endpoint_from_the_environment_take_a_custom_one():
    for name in ('google_storage', 'twelvelabs', 'reducto', 'masky'):
        assert fixture_types().get(name).custom_origin_field == 'customEndpoint'


def test_a_token_flows_other_required_fields_may_be_plain():
    # Microsoft's tenantId and clientId are required and plain, as the shipped type declares them
    schema = kind([MINTED], 'https://graph.microsoft.com', names=FLOW_FIELDS, token='microsoft-client-credentials')
    plain = {prop['name'] for prop in schema['properties'] if not prop.get('secret')}
    assert {'tenantId', 'clientId'} <= plain
    assert parse_type('acme', schema).token_flow.name == 'microsoft-client-credentials'


@pytest.mark.parametrize('key', ['authorize', 'token', 'refresh'])
def test_a_type_that_needs_an_oauth_flow_is_refused_since_the_proxy_runs_none_yet(key):
    _refused({**bearer(), key: 'google'}, match=f'{key} names .google., which is no OAuth flow')


def test_a_frame_type_takes_its_credential_nowhere_else_and_has_a_fixed_origin():
    frame = {'type': 'frame', 'pointer': '/d/token', 'when': {'/op': [2]}, 'value': '$apikey'}
    _refused(kind([frame, *BEARER], 'https://gw.example'), match='nowhere else')
    _refused(kind([frame]), match='fixed origin')


def test_a_type_holds_one_url_placement_at_most():
    url = {'type': 'url', 'value': '/bot$apikey'}
    _refused(kind([url, url], 'https://api.example'), match='one url placement')


@pytest.mark.parametrize(
    'origin',
    [
        None,
        'http://api.example.com',
        'https://api.example.com/v1',
        'api.example.com',
        'http://127.0.0.1:80@api.example.com',  # the host is api.example.com; the rest is user information
        'http://localhost@api.example.com',
        'https://user:secret@api.example.com',
        'https://api.example.com:99999',
        'https://api.example.com:0',
        'https://api.example.com:https',
        'https://api.example.com?x=1',
        'https://api.example.com#top',
        'https://[::1',
        '$',
        '$url/v1',
        '$1url',
    ],
)
def test_an_origin_is_a_fixed_https_origin_or_one_field(origin):
    _refused(bearer(origin=origin, names=('url', 'apikey')), match='origin')


def test_a_field_origin_reads_a_field_of_the_type():
    _refused(bearer(origin='$endpoint'), match='endpoint, which is no field')
    ctype = parse_type('acme', bearer(origin='$endpoint', names=('endpoint', 'apikey')))
    assert (ctype.origin, ctype.origin_field) == ('', 'endpoint')


@pytest.mark.parametrize('origin', ['http://127.0.0.1:11434', 'http://localhost:8000', 'http://[::1]:9000'])
def test_a_fixed_origin_may_be_plain_http_on_loopback_only(origin):
    assert parse_type('local', bearer(origin=origin)).origin == origin


def test_a_fixed_origin_may_name_a_port():
    assert parse_type('acme', bearer(origin='https://api.example.com:8443')).origin == 'https://api.example.com:8443'


@pytest.mark.parametrize('base', ['v1', '/v1?x=1', '/v 1', 3])
def test_a_client_base_is_a_path(base):
    _refused(bearer(clientBase=base), match='clientBase')


@pytest.mark.parametrize('usage', ['cohere', 'tokens', 'openai_include_usage', ['openai'], [], {}, 7])
def test_an_unknown_usage_parser_is_refused(usage):
    # an empty list is not "none named": only the empty string is
    _refused(bearer(usage=usage), match='no usage parser')


@pytest.mark.parametrize('key', ['usage', 'authorize', 'token', 'refresh'])
def test_an_empty_name_for_a_built_in_is_none_named(key):
    # parsed, not refused, and no usage parser named
    assert parse_type('acme', bearer(**{key: ''})).usage == ''


@pytest.mark.parametrize('key', ['authorize', 'token', 'refresh'])
@pytest.mark.parametrize('value', [['google'], [], {}, 7])
def test_an_oauth_flow_named_by_anything_but_text_is_refused(key, value):
    _refused({**bearer(), key: value}, match=f'{key} names .*, which is no OAuth flow')


def test_include_usage_is_a_flag_for_the_openai_parser_only():
    _refused(bearer(usage='anthropic', includeUsage=True), match='includeUsage')
    _refused(bearer(includeUsage=True), match='includeUsage')
    _refused(bearer(usage='openai', includeUsage='yes'), match='true or false')
    assert parse_type('acme', bearer(usage='openai', includeUsage=True)).include_usage


@pytest.mark.parametrize('key', ['label', 'description'])
def test_label_and_description_are_text(key):
    _refused(bearer(**{key: {'x': 1}}), match=f'{key} is text')


def test_a_description_of_several_lines_is_joined():
    assert parse_type('acme', bearer(description=['One line.', 'Two.'])).description == 'One line. Two.'


def test_a_field_at_scopes_makes_a_type_one_with_scopes():
    assert parse_type('qdrant', bearer(scoped=True)).scoped
    # a field inside a group is not the type's scopes
    group = {'name': 'more', 'properties': [field('scopes', 'array')]}
    assert not parse_type('qdrant', {**bearer(), 'properties': [field('url'), field('apikey'), group]}).scoped


def test_fields_in_groups_and_selector_branches_are_the_types_fields_too():
    branches = {'enum': {'cloud': {'properties': [field('region')]}}, 'name': 'where', 'path': 'where'}
    group = {'name': 'more', 'properties': [field('project')]}
    ctype = parse_type('acme', {**bearer(), 'properties': [field('url'), field('apikey'), group, branches]})
    assert ctype.fields == ('url', 'apikey', 'project', 'where', 'region')


@pytest.mark.parametrize(
    'rules, match',
    [
        ({'allow': []}, 'names no rule'),
        ({'allow': 'x'}, 'list of rules'),
        ({'deny': {}}, 'list of rules'),
        ({'allow': [{}]}, 'no condition'),
        ({'allow': ['^/x']}, 'is an object'),
        ({'allow': [{'path': '^/x'}]}, 'holds path'),
        ({'allow': [{'url': '/x'}]}, 'anchored'),
        ({'allow': [{'url': ''}]}, 'regular expression'),
        ({'allow': [{'url': '^/(a)\\1'}]}, 'uses a backreference'),
        ({'allow': [{'url': '^/(?=a)'}]}, 'uses a \\(\\? form other than'),
        ({'allow': [{'url': '^/(unclosed'}]}, 'leaves a group or a class open'),
        ({'allow': [{'url': '^/(a{1000}){1000}'}]}, 'linear time'),
        ({'deny': [{'method': 'GE T'}]}, 'method'),
        ({'deny': [{'method': []}]}, 'method'),
        ({'deny': [{'method': 7}]}, 'method'),
        ({'deny': [{'header': {}}]}, 'header'),
        ({'deny': [{'header': {'bad name': '^x'}}]}, 'not a header name'),
        ({'deny': [{'header': {'x-mode': 'admin'}}]}, 'anchored'),
        ({'deny': [{'header': {'x-mode': '^$scopes'}}]}, 'only in a url'),
    ],
)
def test_a_rule_the_proxy_cannot_apply_is_refused(rules, match):
    _refused(bearer(scoped=True, **rules), match=match)


def test_scopes_in_a_rule_of_a_type_without_scopes_is_refused():
    _refused(bearer(allow=[{'url': '^/c/($scopes)'}]), match='no acme.scopes')


#: Qdrant's body targets, as a type declares them: a query's lookups, and a collection's init_from.
BODY_TARGETS = [
    {
        'url': '^/collections/[^/]+/points/query/?$',
        'method': 'POST',
        'paths': ['/lookup_from/collection', '/prefetch*/lookup_from/collection'],
    },
    {'url': '^/collections/[^/]+/?$', 'method': 'PUT', 'paths': ['/init_from/collection']},
]


def test_a_type_with_scopes_reads_where_its_bodies_name_targets():
    ctype = parse_type('qdrant', bearer(scoped=True, bodyTargets=BODY_TARGETS))
    query, init = ctype.body_targets
    assert query.methods == {'POST'} and [p.text for p in query.paths] == BODY_TARGETS[0]['paths']
    assert query.matches('POST', '/collections/docs/points/query')
    assert init.matches('PUT', '/collections/docs') and not init.matches('PUT', '/collections/docs/points')
    # a type that names none has none
    assert parse_type('qdrant', bearer(scoped=True)).body_targets == ()


@pytest.mark.parametrize(
    'body_targets, match',
    [
        ([], 'list of entries'),
        ({}, 'list of entries'),
        (['^/q'], 'entry 1 is an object'),
        ([{'url': '^/q', 'paths': ['/a'], 'kind': 'x'}], 'holds kind'),
        ([{'url': '/q', 'paths': ['/a']}], 'anchored'),
        ([{'url': '^/c/($scopes)', 'paths': ['/a']}], 'only in a rule'),
        ([{'url': '^/q', 'method': 'GE T', 'paths': ['/a']}], 'method'),
        ([{'url': '^/q', 'paths': []}], 'paths list'),
        ([{'url': '^/q', 'paths': ['lookup_from']}], 'JSON pointer'),
        ([{'url': '^/q', 'paths': ['/a/**']}], 'uses "\\*\\*"'),
        ([{'url': '^/q', 'paths': ['/a~2']}], '"~0" or "~1"'),
    ],
)
def test_body_targets_the_proxy_cannot_apply_are_refused(body_targets, match):
    _refused(bearer(scoped=True, bodyTargets=body_targets), match=match)


def test_body_targets_of_a_type_without_scopes_are_refused():
    # with no scopes there is no target a body could name
    _refused(bearer(bodyTargets=BODY_TARGETS), match='bodyTargets .* no acme.scopes')


def test_a_login_types_members_on_an_http_type_are_refused():
    # its tiers, its login placement, its origin object: a type with no protocol is an HTTP one
    _refused(
        bearer(tiers={'read': {'user': '$url', 'password': '$apikey'}}), match='holds tiers, which only a login type'
    )
    _refused(kind(LOGIN, names=('url', 'user', 'password')), match="is of type .*, not 'login'")
    _refused(bearer(origin={'host': '$url', 'port': 443}), match='origin is https')


# ==== A login type ========================================================================


@pytest.mark.parametrize('name', sorted(LOGIN_PROTOCOLS))
def test_the_shared_login_types_log_in_as_their_user_or_their_read_only_one(name):
    ctype = fixture_types().get(name)
    assert ctype.protocol == name
    # no HTTP placement and no HTTP origin: the login lane serves it
    assert (ctype.auth, ctype.origin, ctype.origin_field, ctype.client_base, ctype.usage) == ((), '', '', '', '')
    # The client certificate on every login type (R121 item 6); options and the target session on postgres alone (items 17, 10)
    client = ('sslcert', 'sslkey', 'sslpassword')
    postgres_only = ('options', 'targetSessionAttrs') if name == 'postgres' else ()
    assert ctype.fields == (*LOGIN_FIELDS, *client, *postgres_only, 'scopes')
    assert ctype.scoped
    assert (ctype.login_origin.host.names, ctype.login_origin.port.names) == (('host',), ('port',))
    assert (ctype.login.user.names, ctype.login.password.names) == (('user',), ('password',))
    assert (ctype.read_tier.user.names, ctype.read_tier.password.names) == (('readUser',), ('readPassword',))
    fields = {'host': 'db.example.com', 'port': '5432', 'readUser': 'reader'}
    assert ctype.login_origin.host.render(fields.get) == 'db.example.com'
    assert ctype.read_tier.user.render(fields.get) == 'reader'


def test_the_shared_login_types_are_named_for_people():
    types = fixture_types()
    assert [types.get(name).label for name in ('postgres', 'mysql', 'mariadb')] == ['PostgreSQL', 'MySQL', 'MariaDB']
    assert all(types.get(name).description for name in ('postgres', 'mysql', 'mariadb'))


def test_an_http_type_has_no_login():
    openai = fixture_types().get('openai')
    assert (openai.protocol, openai.login_origin, openai.login, openai.read_tier) == (None, None, None, None)


def test_a_login_type_is_read_whole():
    ctype = parse_type('acme_db', login())
    assert isinstance(ctype.login_origin, LoginOrigin) and isinstance(ctype.login, LoginAuth)
    assert isinstance(ctype.read_tier, LoginAuth)
    assert (ctype.protocol, ctype.label, ctype.fields[-1]) == ('postgres', 'Database', 'scopes')
    with pytest.raises(AttributeError):
        ctype.login_origin.host = Template.parse('elsewhere', 'host')


@pytest.mark.parametrize(
    'host',
    [
        'db.example.com',
        '10.0.0.5',
        '::1',
        '[::1]',
        'db_1.internal',
        'xn--bcher-kva.example',  # an internationalised name, in punycode
        '::',
        '2001:db8::5',
        '[2001:DB8:0:0:0:0:0:5]',
        '1:2:3:4:5:6:7::',
        '::ffff:10.0.0.5',
    ],
)
def test_a_login_types_host_port_and_user_may_be_literals(host):
    ctype = parse_type('acme_db', login(origin={'host': host, 'port': 5432}, auth=[{**LOGIN[0], 'user': 'app'}]))
    assert (ctype.login_origin.host.literals, ctype.login_origin.host.names) == ((host,), ())
    assert ctype.login_origin.port.render({}.get) == '5432'
    assert ctype.login.user.render({}.get) == 'app' and ctype.login.password.names == ('password',)


@pytest.mark.parametrize('port', [1, 65535])
def test_a_literal_port_is_a_number_from_1_to_65535(port):
    assert parse_type('acme_db', login(origin={'host': '$host', 'port': port})).login_origin.port.text == str(port)


def test_a_login_type_may_have_no_read_tier():
    properties = [field(name) for name in ('host', 'port', 'user', 'password')] + [scopes_field()]
    untiered = parse_type('acme_db', login(tiers=None, properties=properties))
    assert untiered.read_tier is None and untiered.scoped


@pytest.mark.parametrize(
    'scopes',
    [
        scopes_field(),
        field('scopes', 'array'),  # as Qdrant's collections
        {**scopes_field(), 'item': {**scopes_field()['item'], 'enum': [['read', 'Read'], ['admin', 'Admin']]}},
    ],
)
def test_a_login_types_scopes_field_is_not_restricted_since_it_lists_the_databases_too(scopes):
    properties = [field(name) for name in LOGIN_FIELDS] + [scopes]
    assert parse_type('acme_db', login(properties=properties)).scoped


@pytest.mark.parametrize(
    'scopes',
    [
        field('scopes'),  # text: a connection could list nothing
        field('scopes', 'integer'),
        {**scopes_field(), 'item': {**scopes_field()['item'], 'type': 'integer'}},
        {**scopes_field(), 'item': 'scope'},
        {**scopes_field(), 'item': {key: value for key, value in scopes_field()['item'].items() if key != 'type'}},
    ],
)
def test_a_scopes_field_that_is_not_a_list_of_names_is_refused(scopes):
    # the server saves a connection's scopes only as a list of names
    properties = [field(name) for name in LOGIN_FIELDS] + [scopes]
    _refused(login(properties=properties), name='acme_db', match='scopes field is a list of names')
    _refused({**bearer(), 'properties': [field('url'), field('apikey'), scopes]}, match='scopes field is a list')


@pytest.mark.parametrize('protocol', sorted(LOGIN_PROTOCOLS))
def test_each_protocol_the_login_lane_serves_is_read(protocol):
    assert parse_type('acme_db', login(protocol)).protocol == protocol


@pytest.mark.parametrize('protocol', sorted(UNBUILT_PROTOCOLS))
def test_a_protocol_the_engine_knows_and_the_proxy_has_no_terminator_for_is_refused_saying_which(protocol):
    error = _refused(login(protocol), name='acme_db')
    assert protocol in str(error) and 'does not have yet' in str(error)


@pytest.mark.parametrize('protocol', ['oracle', 'Postgres', 5, None, ['postgres']])
def test_a_protocol_no_one_knows_is_refused(protocol):
    _refused({**login(), 'protocol': protocol}, name='acme_db', match='no login protocol')


def test_without_a_protocol_its_tiers_are_an_http_types_which_takes_none():
    _refused(login(protocol=None), name='acme_db', match='holds tiers, which only a login type')


def test_what_every_type_shares_holds_for_a_login_type_too():
    _refused({**login(), 'bogus': 1}, name='acme_db', match='holds bogus')
    _refused(login(properties=[]), name='acme_db', match='properties')
    _refused(login(label={'x': 1}), name='acme_db', match='label is text')
    _refused({**login(), 'type': 'other'}, name='acme_db', match='names itself')


@pytest.mark.parametrize(
    'key, value',
    [
        ('allow', [{'url': '^/'}]),
        ('deny', []),
        ('bodyTargets', []),
        ('clientBase', '/v1'),
        ('usage', ''),
        ('includeUsage', False),
        ('authorize', 'google'),
        ('token', 'google'),
        ('refresh', 'google'),
        # nor any member that picks the relay serving a type (E4): the login
        # lane serves it whatever they say, so they are refused, not ignored
        ('transport', 'grpc'),
        ('transport', 'http'),
        ('grpcServices', ['pkg.Service']),
        ('unprefixed', True),
        ('grpcMetadata', ['x-custom']),
    ],
)
def test_a_login_type_takes_none_of_the_http_lanes_members(key, value):
    _refused(login(**{key: value}), name='acme_db', match=f'holds {key}, which a login type does not take')


@pytest.mark.parametrize(
    'origin, match',
    [
        ('$host', 'origin is'),
        ('postgres://db.example.com:5432', 'origin is'),
        ({'host': '$host'}, 'names no port'),
        ({'port': '$port'}, 'names no host'),
        ({'host': '$host', 'port': '$port', 'database': 'x'}, 'holds database, which a login origin'),
        ({'host': 'postgres://db.example.com', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db.example.com/x', 'port': '$port'}, "origin's host is one"),
        ({'host': 'user@db.example.com', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db.example.com?x', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db#x', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db\\x', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db x', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db\tx', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db\x7fx', 'port': '$port'}, "origin's host is one"),
        ({'host': 'db-$host', 'port': '$port'}, "origin's host is one"),
        ({'host': '$', 'port': '$port'}, "origin's host is one"),
        ({'host': '', 'port': '$port'}, "origin's host is one"),
        ({'host': 5, 'port': '$port'}, "origin's host is one"),
        ({'host': '$nope', 'port': '$port'}, 'reads nope, which is no field'),
        ({'host': '$host', 'port': 0}, "origin's port is one"),
        ({'host': '$host', 'port': 65536}, "origin's port is one"),
        ({'host': '$host', 'port': -1}, "origin's port is one"),
        ({'host': '$host', 'port': '5432'}, "origin's port is one"),
        ({'host': '$host', 'port': 5432.5}, "origin's port is one"),
        ({'host': '$host', 'port': 5432.0}, "origin's port is one"),
        ({'host': '$host', 'port': True}, "origin's port is one"),
        ({'host': '$host', 'port': '$nope'}, 'reads nope, which is no field'),
    ],
)
def test_a_login_origin_is_a_host_and_a_port_each_a_field_or_a_literal(origin, match):
    _refused(login(origin=origin), name='acme_db', match=match)


@pytest.mark.parametrize(
    'host',
    [
        # a host with a colon is read as an IPv6 address when the proxy logs in
        'db.example.com:5432',
        '10.0.0.5:5432',
        '[::1]:5432',
        ':1',
        '1:2',
        ':::',
        '1::2::3',
        '1:2:3:4:5:6:7:8:9',
        '1:2:3:4:5:6:7',
        '12345::1',
        '::g',
        '::ffff:10.0.0.256',
        '::ffff:10.0.0.05',
        '::ffff:10.0.0',
        'fe80::1%eth0',
        # brackets stand only around a whole IPv6 address
        '[db.example.com]',
        '[]',
        '[',
        '[::1',
        '::1]',
        'db[1]',
        # ASCII only: an internationalised name is written in punycode, and
        # a Unicode space or look-alike would load and never log in
        'db name.example',
        'db　name.example',
        'db name.example',
        'bücher.example',
        'db．example.com',
        '[::１]',
        'аpple.example',
    ],
)
def test_a_literal_host_is_a_host_name_or_an_ipv6_address(host):
    _refused(login(origin={'host': host, 'port': 5432}), name='acme_db', match="origin's host is one")


def test_a_login_type_has_an_origin():
    _refused(login(origin=None), name='acme_db', match='origin is')


#: A login placement with one member changed; None leaves it out.
def _login_entry(**change):
    entry = {**LOGIN[0], **change}
    return [{key: value for key, value in entry.items() if value is not None}]


@pytest.mark.parametrize(
    'auth, match',
    [
        ([], 'auth is one login placement'),
        ([LOGIN[0], LOGIN[0]], 'auth is one login placement'),
        ('login', 'auth is one login placement'),
        (['login'], 'auth entry 1 is an object'),
        (
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $password'}],
            "is of type login, .* not 'header'",
        ),
        ([{'type': ['login'], 'user': '$user', 'password': '$password'}], 'is of type login'),
        (_login_entry(database='x'), 'holds database, which a login placement'),
        (_login_entry(user=None), 'user is one'),
        (_login_entry(user=''), 'user is one'),
        (_login_entry(user='app_$user'), 'user is one'),
        (_login_entry(user='$nope'), 'reads nope, which is no field'),
        (_login_entry(password=None), 'password is one'),
        (_login_entry(password='x$password'), 'password is one'),
        (_login_entry(password='$nope'), 'reads nope, which is no field'),
    ],
)
def test_a_login_types_auth_is_one_login_placement(auth, match):
    _refused(login(auth=auth), name='acme_db', match=match)


def test_a_login_type_has_its_auth():
    _refused(login(auth=None), name='acme_db', match='auth is one login placement')


def test_a_password_written_in_a_type_is_refused_and_never_repeated():
    error = _refused(login(auth=_login_entry(password='hunter2')), name='acme_db', match='password is one')
    assert 'hunter2' not in str(error)


@pytest.mark.parametrize(
    'tiers, match',
    [
        ({}, 'tiers is'),
        ([], 'tiers is'),
        ({'write': {'user': '$user', 'password': '$password'}}, 'tiers holds write; a login type has a read tier only'),
        ({'read': '$readUser'}, 'the read tier is'),
        ({'read': {'user': '$readUser', 'password': '$readPassword', 'database': 'x'}}, 'holds database, which a tier'),
        ({'read': {'user': 'reader', 'password': '$readPassword'}}, 'each one'),
        ({'read': {'user': '$readUser'}}, 'each one'),
        ({'read': {'user': '$readUser', 'password': '$nope'}}, 'reads nope, which is no field'),
    ],
)
def test_a_login_types_tiers_are_a_read_tier_of_two_fields(tiers, match):
    _refused(login(tiers=tiers), name='acme_db', match=match)


def _without_secret(name):
    """The login type's fields, with ``name`` (None: none) saved in plain text, no ``secret: true``."""
    properties = [field(each) for each in LOGIN_FIELDS] + [scopes_field()]
    for prop in properties:
        if prop['name'] == name:
            del prop['secret']
    return properties


@pytest.mark.parametrize(
    'plain, change, match',
    [
        ('password', {}, 'auth entry 1\'s password reads password, a field without "secret": true'),
        ('readPassword', {}, 'the read tier\'s password reads readPassword, a field without "secret": true'),
        # a field that is no password may be read as one only when it is secret
        (None, {'auth': _login_entry(password='$user')}, 'password reads user, a field without'),
        (None, {'tiers': {'read': {'user': '$readUser', 'password': '$host'}}}, 'password reads host, a field without'),
    ],
)
def test_a_login_password_is_read_from_a_secret_field_only(plain, change, match):
    # a field without secret: true is saved in plain text and listed with the connection
    _refused(login(properties=_without_secret(plain), **change), name='acme_db', match=match)


# ==== A secret's surrounding whitespace (R376) ==========================================


def _keeping(name, trim):
    """The login type's fields, with ``name``'s ``trim`` member removed (None) or set to ``trim``."""
    properties = [field(each) for each in LOGIN_FIELDS] + [scopes_field()]
    for prop in properties:
        if prop['name'] == name:
            prop.pop('trim', None)
            if trim is not None:
                prop['trim'] = trim
    return properties


@pytest.mark.parametrize(
    'name, match',
    [
        ('password', 'auth entry 1\'s password reads password, a field without "trim": false'),
        ('readPassword', 'the read tier\'s password reads readPassword, a field without "trim": false'),
    ],
)
def test_a_login_password_keeps_its_whitespace_by_declaration(name, match):
    # a new login type cannot forget it: a password's leading or trailing space is its own
    _refused(login(properties=_keeping(name, None)), name='acme_db', match=match)


@pytest.mark.parametrize('trim', [True, 'false', 0, None, []])
def test_only_trim_false_is_meaningful(trim):
    properties = [field('url'), {**field('apikey'), 'trim': trim}]
    _refused(bearer(properties=properties), match='a "trim" that is not false: only "trim": false is meaningful')


def test_a_types_untrimmed_fields_are_its_multi_line_ones_and_those_keeping_their_whitespace():
    properties = [
        field('url'),
        field('apikey'),
        {**field('password'), 'trim': False},
        {**field('serviceAccountKey'), 'format': 'textarea'},
    ]
    ctype = parse_type('acme', bearer(properties=properties))
    assert ctype.untrimmed == frozenset({'password', 'serviceAccountKey'})
    # a login type's passwords keep theirs
    assert parse_type('acme_db', login()).untrimmed == frozenset({'password', 'readPassword'})


def test_a_single_line_secret_loses_the_whitespace_around_it_and_no_other_does():
    properties = [
        field('url'),
        field('apikey'),
        {**field('password'), 'trim': False},
        {**field('serviceAccountKey'), 'format': 'textarea'},
    ]
    ctype = parse_type('acme', bearer(properties=properties))
    pem = '-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n'
    secrets = {'apikey': ' \tsk-live\r\n', 'password': ' pass word ', 'serviceAccountKey': pem}

    assert trimmed_secrets(ctype, secrets) == {'apikey': 'sk-live', 'password': ' pass word ', 'serviceAccountKey': pem}
    # only spaces, tabs, CRs and LFs: a value's own other characters stay
    assert trimmed_secrets(ctype, {'apikey': ' sk '}) == {'apikey': ' sk '}
    # one left empty stays empty, for the save to refuse as any empty one
    assert trimmed_secrets(ctype, {'apikey': ' \n'}) == {'apikey': ''}
    # a type the proxy does not serve trims nothing
    assert trimmed_secrets(None, {'apikey': ' k '}) == {'apikey': ' k '}


# ==== A placed plain value's surrounding whitespace (R376's rule for a plain field) ======

#: Every plain (non-secret) single-line field a shipped type writes into a header or a URL,
#: as ``type.field`` and where it goes. The list trimmed_placed_fields trims; any other
#: plain field (a CA's PEM, a flag, a region's id, a field no placement names) keeps its value.
PLACED_PLAIN = {
    'hotdata.workspace': 'header',
    'git.username': 'header',
    'xtrace.orgId': 'header',
    'aparavi.user': 'header',
    'aparavi.url': 'origin',
    'http.username': 'header (a Basic user)',
    'opensearch.username': 'header',
    'astra.url': 'origin',
    'azure_blob.endpoint': 'origin',
    'chroma.url': 'origin',
    'cognee.url': 'origin',
    'dashscope.url': 'origin',
    'elasticsearch.url': 'origin',
    'http.url': 'origin',
    'git.url': 'origin',
    'mcp.url': 'origin',
    'milvus.url': 'origin',
    'openai_compatible.url': 'origin',
    'opensearch.url': 'origin',
    'qdrant.url': 'origin',
    's3.endpoint': 'origin',
    'google_storage.customEndpoint': 'customOrigin',
    'hotdata.customEndpoint': 'customOrigin',
    'butterbase.customEndpoint': 'customOrigin',
    'hydradb.customEndpoint': 'customOrigin',
    'reducto.customEndpoint': 'customOrigin',
    'masky.customEndpoint': 'customOrigin',
    'twelvelabs.customEndpoint': 'customOrigin',
    'llamaparse.customEndpoint': 'customOrigin',
    'xtrace.customEndpoint': 'customOrigin',
    'guild.customEndpoint': 'customOrigin',
    'guild.keyId': 'header',
    'gmi.deployment': 'host template',
    'pipedrive.company': 'host template',
    'azure_blob.account': 'sign',
    's3.accessKeyId': 'sign',
    's3.region': 'sign',
}


def test_the_shipped_types_place_exactly_these_plain_single_line_fields():
    found = set()
    for ctype in fixture_types():
        secret = {p['name'] for p in fixture_schemas()[ctype.name]['properties'] if p.get('secret')}
        found.update(f'{ctype.name}.{name}' for name in placed_fields(ctype) - secret - ctype.untrimmed)
    assert found == set(PLACED_PLAIN)


def test_a_placed_plain_value_loses_the_whitespace_around_it_and_no_other_field_does():
    ctype = fixture_types().get('hotdata')
    pem = '-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n'
    fields = {'workspace': ' \tws-1\r\n', 'customEndpoint': ' https://h.example.com\n', 'caCertificate': pem}

    trimmed = trimmed_placed_fields(ctype, fields)
    assert trimmed == {'workspace': 'ws-1', 'customEndpoint': 'https://h.example.com', 'caCertificate': pem}
    # a copy: the row's own fields are never written
    assert fields['workspace'] == ' \tws-1\r\n'
    # only spaces, tabs, CRs and LFs: a value's own other characters stay
    assert trimmed_placed_fields(ctype, {'workspace': ' ws '}) == {'workspace': ' ws '}
    # one left empty stays empty, for the placement to refuse or leave out as any empty one
    assert trimmed_placed_fields(ctype, {'workspace': ' \n'}) == {'workspace': ''}


def test_a_field_no_placement_names_or_one_kept_exactly_keeps_its_whitespace():
    # an extra plain field no placement or origin names, and a placed one declaring "trim": false
    schema = kind(
        [
            {'type': 'header', 'name': 'x-tenant', 'value': '$tenant'},
            {'type': 'header', 'name': 'x-note', 'value': '$note'},
        ],
        names=('url', 'apikey', 'tenant', 'comment'),
    )
    schema['properties'].append({**field('note'), 'trim': False})
    ctype = parse_type('acme', schema)
    fields = {'url': ' https://a.example.com ', 'tenant': ' t1 ', 'comment': ' c ', 'note': ' n '}

    assert trimmed_placed_fields(ctype, fields) == {
        'url': 'https://a.example.com',
        'tenant': 't1',
        'comment': ' c ',
        'note': ' n ',
    }
    # a login type places nothing in a header or a URL: its host and port are read as its origin reads them
    assert placed_fields(parse_type('acme_db', login())) == frozenset()


def test_a_basic_user_and_a_trimmed_workspace_are_written_without_the_whitespace():
    ctype = fixture_types().get('hotdata')
    fields = trimmed_placed_fields(ctype, {'workspace': 'ws-1\n'})
    grant = Grant('=control/' + 'a' * 32, 'n_1', 'hotdata', 'https://api.hotdata.dev', {'apikey': 'k'}, (), fields)
    assert render_auth(ctype, grant).headers == (('authorization', 'Bearer k'), ('x-workspace-id', 'ws-1'))

    # a Basic user is written into the Authorization header: placed, so trimmed
    arango = parse_type('arango', arangoish())
    assert {'url', 'user'} <= placed_fields(arango)
    assert trimmed_placed_fields(arango, {'url': 'https://db.example.com', 'user': ' root\n'})['user'] == 'root'


def test_a_login_password_in_a_secret_field_inside_a_group_is_read():
    # the secret flag is found where the field is, as the engine expands it
    group = {'name': 'login', 'properties': [{**field('password'), 'path': 'login.password'}]}
    properties = [field(name) for name in LOGIN_FIELDS if name != 'password'] + [group, scopes_field()]
    assert parse_type('acme_db', login(properties=properties)).login.password.names == ('password',)


@pytest.mark.parametrize(
    'extra',
    [
        [],
        # in a group it is not the type's scopes: the engine and the proxy read it at the top only
        [{'name': 'limits', 'properties': [{**scopes_field(), 'path': 'limits.scopes'}]}],
    ],
)
def test_a_login_type_without_a_scopes_field_at_its_top_could_never_log_in_and_is_refused(extra):
    properties = [field(name) for name in LOGIN_FIELDS] + extra
    error = _refused(login(properties=properties), name='acme_db', match='has no acme_db.scopes')
    assert 'could never log in' in str(error)


def test_a_login_type_the_proxy_cannot_serve_is_left_out_with_its_reason_and_the_rest_load():
    schemas = fixture_schemas()
    schemas['redis_db'] = login('redis')
    schemas['bad_db'] = login(auth=_login_entry(password='hunter2'))
    table = CredentialTypes.from_mapping(schemas)
    assert 'redis_db' not in table and 'does not have yet' in table.refusal('redis_db')
    assert 'bad_db' not in table and 'password' in table.refusal('bad_db')
    assert all(name in table for name in fixture_schemas())


def test_a_login_connection_allows_its_tiers_and_its_databases():
    assert allowed_scopes(fixture_types().get('postgres'), ['read', 'sales']) == {'read', 'sales'}


@pytest.mark.parametrize(
    'extra',
    [
        {'regions': REGIONS},
        {'hostLabels': 1},
        {'origin': 'https://$host.example.com'},
        {'origin': 'https://$host.example.com', 'hostLabels': 2},
    ],
    ids=['regions', 'hostLabels', 'a host template', 'a host template with hostLabels'],
)
def test_a_login_type_takes_no_regions_or_host_template_since_its_lane_resolves_its_origin(extra):
    # R269: the login lane resolves a login type's origin itself, from its {host, port}
    _refused(login(**extra), match='is a login type, whose login lane resolves its origin itself')
    # The shared login types have neither
    assert all(not fixture_types().get(name).regions for name in ('postgres', 'mysql', 'mariadb'))


# ==== Regions (R269) ======================================================================


def test_a_type_with_regions_holds_them_in_order_the_first_its_default():
    ctype = parse_type('acme', regional())
    assert ctype.regions == (
        Region('china', 'China (mainland)', 'https://cn.example.com/v2'),
        Region('global', 'International', 'https://api.example.com/v1'),
    )
    assert (ctype.origin, ctype.origin_field, ctype.host_template) == ('', '', None)
    # no region, an empty one or a blank one is the first; an id it offers is that one; another is none
    assert [ctype.region(value).id for value in (None, '', '  ', 'global')] == ['china', 'china', 'china', 'global']
    assert ctype.region('mars') is None and ctype.region(['global']) is None
    # its fields are its own and the region field the engine adds
    assert ctype.fields == ('apikey', 'region')
    # a type without regions has none to pick
    assert parse_type('acme', bearer()).region(None) is None


def test_the_ported_providers_with_two_regions_default_to_their_former_origin():
    types = fixture_types()
    qianfan = types.get('qianfan')
    assert [(r.id, r.origin) for r in qianfan.regions] == [
        ('china', 'https://qianfan.baidubce.com/v2'),
        ('global', 'https://api.baiduqianfan.ai/v1'),
    ]
    # each region's API version is its own base path, so qianfan has no clientBase
    assert qianfan.client_base == '' and qianfan.origin == ''
    for name, default, china in (('minimax', 'https://api.minimax.io', 'https://api.minimaxi.com'),):
        ctype = types.get(name)
        assert [(r.id, r.origin) for r in ctype.regions] == [('global', default), ('china', china)], name
    # zai: each region's API path is its own (the GLM Coding Plan's differs), so no clientBase
    assert [(r.id, r.origin) for r in types.get('zai').regions] == [
        ('global', 'https://api.z.ai/api/paas/v4'),
        ('china', 'https://open.bigmodel.cn/api/paas/v4'),
        ('global_coding', 'https://api.z.ai/api/coding/paas/v4'),
        ('china_coding', 'https://open.bigmodel.cn/api/coding/paas/v4'),
    ]
    # moonshot: Kimi Code is Moonshot's API under another host and path, the type's /v1 after it
    assert [(r.id, r.origin) for r in types.get('moonshot').regions] == [
        ('global', 'https://api.moonshot.ai'),
        ('china', 'https://api.moonshot.cn'),
        ('kimi_code', 'https://api.kimi.com/coding'),
    ]
    assert (types.get('zai').client_base, types.get('moonshot').client_base) == ('', '/v1')
    # every other type keeps its one origin
    assert {t.name for t in types if t.regions} == {'qianfan', 'zai', 'moonshot', 'minimax', *REGION_TOOLS, 'xtrace'}


@pytest.mark.parametrize(
    'name, regions, value, custom, allow',
    [
        (
            'deepl',
            [('pro', 'https://api.deepl.com'), ('free', 'https://api-free.deepl.com')],
            'DeepL-Auth-Key $apikey',
            False,
            [('^/v2/(translate|write/rephrase)$', {'POST'})],
        ),
        (
            'landing_ai',
            [('production', 'https://api.va.landing.ai'), ('eu', 'https://api.va.eu-west-1.landing.ai')],
            'Bearer $apikey',
            False,
            [('^/v1/ade/(parse|extract)$', {'POST'})],
        ),
        (
            'llamaparse',
            [('na', 'https://api.cloud.llamaindex.ai'), ('eu', 'https://api.cloud.eu.llamaindex.ai')],
            'Bearer $apikey',
            True,
            [
                ('^/api/parsing/upload$', {'POST'}),
                ('^/api/parsing/job/[^/]+$', {'GET'}),
                ('^/api/parsing/job/[^/]+/result/(text|markdown|json|structured)$', {'GET'}),
            ],
        ),
    ],
)
def test_each_group_c_type_loads_with_its_regions_header_and_rules(name, regions, value, custom, allow):
    """R290 group C: one type per provider, its regions the provider's own hosts, the narrowest allow list."""
    ctype = fixture_types().get(name)
    assert [(r.id, r.origin) for r in ctype.regions] == regions
    assert ctype.origin == '' and ctype.client_base == ''
    (placement,) = ctype.auth
    assert (placement.kind, placement.name, placement.value.text) == ('header', 'authorization', value)
    # llamaparse alone takes a connection's own endpoint (a self-hosted LlamaCloud)
    assert ctype.custom_origin_field == ('customEndpoint' if custom else '')
    assert ctype.rules.enforced and ctype.rules.deny == ()
    assert [(rule.url, set(rule.methods)) for rule in ctype.rules.allow] == allow
    assert not ctype.scoped and not ctype.usage and ctype.signing is None and ctype.token_flow is None


#: Each delivered type as the engine resolves it: where it goes (a fixed origin, a connection's
#: field or regions), its client base, its placements (header, value, optional), the field a
#: connection may name its own origin in, its allow rules (url, methods, query, queryNames), its
#: transport and its token trade.
DELIVERED_TYPES = {
    'notion': (
        'https://api.notion.com',
        '',
        [],
        '/v1',
        [('authorization', 'Bearer $apikey', False)],
        '',
        [
            ('^/v1/search$', {'POST'}, (), None),
            ('^/v1/(databases|data_sources|pages)/[^/]+$', {'GET'}, (), None),
            ('^/v1/data_sources/[^/]+/query$', {'POST'}, (), None),
            ('^/v1/pages$', {'POST'}, (), None),
            ('^/v1/pages/[^/]+$', {'PATCH'}, (), None),
            ('^/v1/blocks/[^/]+/children$', {'GET', 'PATCH'}, (), None),
        ],
        'http',
        '',
    ),
    # every path of the v2 API, by any method its raw request tool sends
    'gohighlevel': (
        'https://services.leadconnectorhq.com',
        '',
        [],
        '',
        [('authorization', 'Bearer $apikey', False)],
        '',
        [('^/', {'GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'}, (), None)],
        'http',
        '',
    ),
    # a server at its own URL, keyless or not
    'cognee': (
        '',
        'url',
        [],
        '',
        [('x-api-key', '$apikey', True)],
        '',
        [
            ('^/api/v1/(remember|recall)$', {'POST'}, (), None),
            ('^/api/v1/datasets$', {'GET'}, (), None),
            ('^/api/v1/datasets/status$', {'GET'}, (('pipeline', '^cognify_pipeline$'),), '^(dataset|pipeline)$'),
        ],
        'http',
        '',
    ),
    # the key and the org id it belongs to, each its own header
    'xtrace': (
        '',
        '',
        [('production', 'https://api.production.xtrace.ai'), ('staging', 'https://api.staging.xtrace.ai')],
        '',
        [('x-api-key', '$apikey', False), ('x-org-id', '$orgId', False)],
        'customEndpoint',
        [
            ('^/v1/memories$', {'POST'}, (), '^wait$'),
            ('^/v1/memories/search$', {'POST'}, (), None),
            ('^/v1/memories/jobs/[^/]+$', {'GET'}, (), None),
        ],
        'http',
        '',
    ),
    # gRPC: a rule names a method path, never an HTTP method
    'firestore': (
        'https://firestore.googleapis.com',
        '',
        [],
        '',
        [('authorization', 'Bearer $accessToken', False)],
        '',
        [('^/google\\.firestore\\.v1\\.Firestore/(ListCollectionIds|Commit|BatchGetDocuments)$', set(), (), None)],
        'grpc',
        'google-service-account-datastore',
    ),
}


@pytest.mark.parametrize('name', sorted(DELIVERED_TYPES))
def test_each_delivered_type_loads_with_its_origin_placements_rules_and_transport(name):
    """The delivered nodes' connection types: each reaches only its provider, with the calls its node makes."""
    origin, origin_field, regions, base, auth, custom, allow, transport, token = DELIVERED_TYPES[name]
    ctype = fixture_types().get(name)
    assert (ctype.origin, ctype.origin_field, ctype.client_base) == (origin, origin_field, base)
    assert [(r.id, r.origin) for r in ctype.regions] == regions
    assert [(p.kind, p.name, p.value.text, p.optional) for p in ctype.auth] == [
        ('header', header, value, optional) for header, value, optional in auth
    ]
    assert ctype.custom_origin_field == custom
    # an allow list of its node's calls, and no deny list
    assert ctype.rules.enforced and ctype.rules.deny == ()
    assert [(rule.url, set(rule.methods), rule.query, rule.query_names) for rule in ctype.rules.allow] == allow
    assert ctype.transport == transport
    assert (ctype.token_flow.name if ctype.token_flow else '') == token
    # no scopes, usage parser, body targets, signer or host template
    assert not ctype.scoped and not ctype.usage and not ctype.body_targets and ctype.signing is None
    assert ctype.host_template is None


def test_cognee_takes_a_keyless_server_and_a_private_ca():
    cognee = fixture_types().get('cognee')
    assert cognee.fields == ('url', 'apikey', 'caCertificate')
    # a keyless connection sends no x-api-key header at all
    (placement,) = cognee.auth
    assert placement.left_out({'url': 'http://localhost:8000'}.get) and placement.left_out({'apikey': ''}.get)
    assert not placement.left_out({'apikey': 'k'}.get)
    assert (cognee.tls.ca, cognee.tls.verify) == ('caCertificate', '')


def test_xtrace_reaches_production_by_default_and_writes_the_org_id_from_a_plain_field():
    xtrace = fixture_types().get('xtrace')
    assert xtrace.fields == ('apikey', 'orgId', 'customEndpoint', 'region')
    assert xtrace.region(None).id == 'production'
    # the org id is required and plain; the key alone is secret
    properties = {prop['name']: prop for prop in fixture_schemas()['xtrace']['properties']}
    assert properties['orgId'].get('required') is True and not properties['orgId'].get('secret')
    assert properties['apikey'].get('secret') is True


def test_the_shipped_http_type_reaches_any_path_of_its_url_with_a_bearer_token_or_a_basic_user():
    """tool_http_request's connection: one server by its URL, every method the node offers, Bearer or Basic."""
    http = fixture_types().get('http')
    assert (http.origin, http.origin_field, http.client_base) == ('', 'url', '')
    assert http.fields == ('url', 'token', 'username', 'password')
    # two optional placements on Authorization, kept apart by the oneOf: a connection holds one group
    assert http.one_of == (('token',), ('username',))
    bearer, basic = http.auth
    assert (bearer.kind, bearer.name, bearer.value.text, bearer.optional, bearer.shared) == (
        'header',
        'authorization',
        'Bearer $token',
        True,
        True,
    )
    assert (basic.kind, basic.name, basic.basic.names, basic.optional, basic.shared) == (
        'header',
        'authorization',
        ('username', 'password'),
        True,
        True,
    )
    # a token connection writes Bearer only; a user connection writes Basic only, its password possibly empty
    token = {'url': 'https://api.example.com', 'token': 't-1'}.get
    user = {'url': 'https://api.example.com', 'username': 'svc', 'password': ''}.get
    assert not bearer.left_out(token) and basic.left_out(token)
    assert bearer.left_out(user) and not basic.left_out(user)
    assert basic.write(user) == 'Basic c3ZjOg=='
    # every path of the server by the seven methods the node offers, any query; nothing denied
    assert http.rules.enforced and http.rules.deny == ()
    assert [(rule.url, set(rule.methods), rule.query, rule.query_names) for rule in http.rules.allow] == [
        ('^/', {'GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'}, (), None)
    ]
    # no Test (a server named by its URL has no known "who am I"), and none of the other members
    assert http.test is None and http.token_flow is None and http.signing is None
    assert not http.scoped and not http.usage and not http.body_targets and http.regions == ()
    assert http.host_template is None and http.custom_origin_field == '' and http.tls is None
    assert http.transport == 'http' and http.label
    # the URL required and plain; the token and the password secret; no credential field required
    properties = {prop['name']: prop for prop in fixture_schemas()['http']['properties']}
    assert properties['url'].get('required') is True and not properties['url'].get('secret')
    assert properties['token'].get('secret') is True and properties['password'].get('secret') is True
    assert not properties['username'].get('secret')
    assert not any(properties[name].get('required') for name in ('token', 'username', 'password'))


def test_firestore_trades_its_key_for_a_token_and_serves_its_one_grpc_service():
    types = fixture_types()
    firestore = types.get('firestore')
    assert firestore.fields == ('serviceAccountKey', 'accessToken')
    assert firestore.grpc_services == ('google.firestore.v1.Firestore',)
    assert types.for_grpc_service('google.firestore.v1.Firestore') is firestore
    # the client's routing metadata goes on; any other engine metadata is dropped
    assert firestore.grpc_metadata == ('google-cloud-resource-prefix', 'x-goog-request-params')
    assert firestore.tls is None
    # the gRPC types, and the types whose credential is a token the proxy mints
    assert {t.name for t in types if t.transport == 'grpc'} == {'milvus', 'firestore'}
    assert {t.name: t.token_flow.name for t in types if t.token_flow} == {
        'microsoft': 'microsoft-client-credentials',
        'microsoft_users': 'microsoft-client-credentials',
        'google_storage': 'google-service-account-storage-read',
        'firestore': 'google-service-account-datastore',
    }


def test_the_region_field_the_engine_adds_is_a_plain_enum_of_the_ids_by_label():
    (region,) = [prop for prop in fixture_schemas()['qianfan']['properties'] if prop['name'] == 'region']
    assert region == {
        'name': 'region',
        'path': 'region',
        'type': 'string',
        'title': 'Region',
        'enum': [['china', 'China (mainland)'], ['global', 'International']],
        'default': 'china',
    }


def test_s3_keeps_its_own_region_field_which_is_no_regions_types():
    # "region" is the engine's only on a type with regions: S3's signing region is S3's own field
    s3 = fixture_types().get('s3')
    assert s3.regions == () and 'region' in s3.fields and s3.origin_field == 'endpoint'
    (region,) = [prop for prop in fixture_schemas()['s3']['properties'] if prop['name'] == 'region']
    assert region['default'] == 'us-east-1' and 'enum' not in region
    # and a connection's value there is kept as it is
    assert normalize_connection_fields(s3, {'region': 'eu-west-1'}) == {'region': 'eu-west-1'}


#: Seventeen regions: one more than a type may offer.
SEVENTEEN = [{'id': f'r{n}', 'label': f'R{n}', 'origin': f'https://r{n}.example.com'} for n in range(17)]


@pytest.mark.parametrize(
    'schema, match',
    [
        ({**regional(), 'origin': 'https://api.example.com'}, 'has no origin'),
        (regional([]), 'lists 1 to 16'),
        (regional(SEVENTEEN), 'lists 1 to 16'),
        (regional({'china': REGIONS[0]}), 'lists 1 to 16'),
        (regional([REGIONS[0], {**REGIONS[1], 'id': 'china'}]), 'which another region has'),
        (regional([{**REGIONS[0], 'id': 'China'}]), 'has an id of'),
        (regional([{**REGIONS[0], 'id': 'cn east'}]), 'has an id of'),
        (regional([{**REGIONS[0], 'id': ''}]), 'has an id of'),
        (regional([{**REGIONS[0], 'id': 'x' * 65}]), 'has an id of'),
        (regional([{**REGIONS[0], 'label': ''}]), 'has a label'),
        (regional([{**REGIONS[0], 'label': 7}]), 'has a label'),
        (regional([{'id': 'china', 'label': 'China'}]), r'is \{id, label, origin\}'),
        (regional([{**REGIONS[0], 'name': 'x'}]), r'is \{id, label, origin\}'),
        (regional(['china']), r'is \{id, label, origin\}'),
        (regional([{**REGIONS[0], 'origin': '$url'}]), 'holding no'),
        (regional([{**REGIONS[0], 'origin': 'https://$host.example.com'}]), 'holding no'),
        (regional([{**REGIONS[0], 'origin': 'https://cn.example.com/v2/$path'}]), 'holding no'),
        (regional([{**REGIONS[0], 'origin': 'https://cn.example.com/v2?x=1'}]), 'holding no'),
        (regional([{**REGIONS[0], 'origin': 'https://cn.example.com/v2#top'}]), 'holding no'),
        (regional([{**REGIONS[0], 'origin': 'https://cn.example.com/v 2'}]), 'holding no'),
        (regional([{**REGIONS[0], 'origin': 'https://user@cn.example.com/v2'}]), 'origin'),
        (regional([{**REGIONS[0], 'origin': 'https://user:pw@cn.example.com'}]), 'origin'),
        (regional([{**REGIONS[0], 'origin': 'http://cn.example.com/v2'}]), 'origin'),
        (regional([{**REGIONS[0], 'origin': 'cn.example.com/v2'}]), 'origin'),
        (regional([{**REGIONS[0], 'origin': 'https://cn.example.com:0/v2'}]), 'origin'),
        (regional([{**REGIONS[0], 'origin': 7}]), 'holding no'),
    ],
    ids=[
        'beside an origin',
        'none',
        'seventeen',
        'not a list',
        'an id twice',
        'an id in upper case',
        'an id with a space',
        'an empty id',
        'an id too long',
        'an empty label',
        'a label that is no text',
        'no origin',
        'an unknown member',
        'not an object',
        'a field origin',
        'a field in the host',
        'a field in the path',
        'a query',
        'a fragment',
        'a space',
        'user information',
        'user information and a password',
        'plain http elsewhere than loopback',
        'no scheme',
        'port 0',
        'an origin that is no text',
    ],
)
def test_regions_the_engine_refuses_are_refused(schema, match):
    _refused(schema, match=match)


def test_a_region_origin_may_be_plain_http_on_loopback_and_carry_a_base_path():
    local = [{'id': 'local', 'label': 'Here', 'origin': 'http://127.0.0.1:8080/api/v1/'}]
    assert parse_type('acme', regional(local)).regions[0].origin == 'http://127.0.0.1:8080/api/v1/'


def test_a_type_with_regions_holds_only_the_region_field_the_engine_adds():
    # one it declares besides (the engine refuses it at load), or one not of the engine's shape
    declared = regional()
    declared['properties'].insert(0, field('region'))
    _refused(declared, match='declares none of its own')
    for change in ({'secret': True}, {'default': 'global'}, {'enum': [['china', 'China']]}, {'type': 'number'}):
        schema = regional()
        schema['properties'][-1] = {**schema['properties'][-1], **change}
        _refused(schema, match='declares none of its own')
    missing = regional()
    missing['properties'].pop()
    _refused(missing, match='declares none of its own')
    # in a group, it is not the region field
    grouped = regional()
    grouped['properties'][-1] = {'name': 'more', 'properties': [region_field(REGIONS)]}
    _refused(grouped, match='declares none of its own')
    # nor a group named region at its top level beside it (a group has no path, but shares the name)
    named = regional()
    named['properties'].insert(0, {'name': 'region', 'properties': [field('apikey2')]})
    _refused(named, match='declares none of its own')


def test_a_placement_may_read_the_region_the_engine_adds():
    # The region field is the type's like any other: a header may carry it
    schema = regional()
    schema['auth'] = [*BEARER, {'type': 'header', 'name': 'x-region', 'value': '$region'}]
    ctype = parse_type('acme', schema)
    assert ctype.auth[1].value.names == ('region',)
    # ... but one the type declares itself is still refused
    declared = regional()
    declared['auth'] = schema['auth']
    declared['properties'].insert(0, field('region'))
    _refused(declared, match='declares none of its own')


def test_a_type_with_regions_takes_no_frame_placement_since_a_frame_socket_opens_at_a_fixed_origin():
    frame = {'type': 'frame', 'pointer': '/d/token', 'when': {'/op': [2]}, 'value': '$apikey'}
    schema = regional()
    schema['auth'] = [frame]
    _refused(schema, match='frame has a fixed origin, not regions')


#: Two regions at a service's root: one bare, one with a trailing "/" (no base path either way).
ROOTS = [
    {'id': 'eu', 'label': 'Europe', 'origin': 'https://s3.eu.example.com'},
    {'id': 'us', 'label': 'United States', 'origin': 'https://s3.us.example.com/'},
]


def _signing(regions):
    """A type with those regions whose requests are signed with aws-sigv4 (its signing region a literal)."""
    values = {
        'accessKeyId': '$accessKeyId',
        'secretAccessKey': '$secretAccessKey',
        'region': 'us-east-1',
        'service': 's3',
    }
    schema = {**regional(regions), 'auth': [{'type': 'sign', 'sign': 'aws-sigv4', 'values': values}]}
    schema['properties'] = [field('accessKeyId'), field('secretAccessKey'), region_field(regions)]
    return schema


def test_a_signing_type_with_regions_reaches_a_services_root_in_every_region():
    ctype = parse_type('acme', _signing(ROOTS))
    assert ctype.signing is not None and [region.id for region in ctype.regions] == ['eu', 'us']
    # Its signer refuses a pathed endpoint at every request, so a base path in any region is refused at load
    pathed = [ROOTS[0], {**ROOTS[1], 'origin': 'https://s3.us.example.com/v1'}]
    _refused(
        _signing(pathed),
        match="region us's origin has a base path, which a signing type's requests cannot carry "
        r'\(the signer refuses a pathed endpoint\)',
    )


# ==== Host templates (R269) ===============================================================


def test_a_host_template_reads_one_plain_field_as_the_hosts_leftmost_labels():
    ctype = parse_type('acme', templated())
    assert ctype.host_template == HostTemplate('company', 'example.com', 1, 'api')
    assert (ctype.origin, ctype.origin_field, ctype.regions) == ('', '', ())
    assert parse_type('acme', templated(hostLabels=4)).host_template.labels == 4
    deep = parse_type('acme', templated('https://$company.eu.api.example.co.uk'))
    assert deep.host_template.suffix == 'eu.api.example.co.uk'
    # a field with no default has none
    schema = templated()
    del schema['properties'][0]['default']
    assert parse_type('acme', schema).host_template.default == ''


def test_pipedrive_and_gmi_name_their_host_by_a_field_on_their_own_domain():
    types = fixture_types()
    pipedrive, gmi = types.get('pipedrive'), types.get('gmi')
    assert pipedrive.host_template == HostTemplate('company', 'pipedrive.com', 1, 'api')
    assert pipedrive.client_base == '/api' and pipedrive.fields == ('company', 'apikey')
    (token,) = pipedrive.auth
    assert (token.kind, token.name, token.value.text) == ('header', 'x-api-token', '$apikey')
    assert gmi.host_template == HostTemplate('deployment', 'gmi-serving.com', 3, 'api')
    assert gmi.client_base == '/v1' and gmi.usage == 'openai'
    assert {t.name for t in types if t.host_template} == {'pipedrive', 'gmi'}


S3_SIGN = {
    'type': 'sign',
    'sign': 'aws-sigv4',
    'values': {'accessKeyId': '$apikey', 'secretAccessKey': '$apikey', 'region': '$apikey', 'service': 's3'},
}


@pytest.mark.parametrize(
    'schema, match',
    [
        (templated('http://$company.example.com'), 'host template'),
        (templated('https://$company.example.com:8443'), 'host template'),
        (templated('https://$company.example.com/v1'), 'host template'),
        (templated('https://$company.example.com?x=1'), 'host template'),
        (templated('https://$company.example.com#top'), 'host template'),
        (templated('https://user@$company.example.com'), 'host template'),
        (templated('https://$company@example.com'), 'host template'),
        (templated('https://$company.$company.example.com'), 'host template'),
        (templated('https://api.$company.example.com'), 'host template'),
        (templated('https://x$company.example.com'), 'host template'),
        (templated('https://$company-eu.example.com'), 'host template'),
        (templated('https://$company.com'), 'host template'),
        (templated('https://$company.Example.com'), 'host template'),
        (templated('https://$company.example..com'), 'host template'),
        (templated('https://$company.-x.example.com'), 'host template'),
        (templated('https://$nope.example.com'), 'reads nope, which is no field'),
        (templated('https://$apikey.example.com'), 'not a plain string field'),
        (bearer(origin='https://api.example.com', hostLabels=1), 'hostLabels is for a host template'),
        (bearer(hostLabels=1), 'hostLabels is for a host template'),
        (templated(hostLabels=0), 'hostLabels is 1 to 4'),
        (templated(hostLabels=5), 'hostLabels is 1 to 4'),
        (templated(hostLabels='2'), 'hostLabels is 1 to 4'),
        (templated(hostLabels=True), 'hostLabels is 1 to 4'),
        (templated(hostLabels=2.0), 'hostLabels is 1 to 4'),
        ({**regional(), 'origin': 'https://$region.example.com'}, 'has no origin'),
        ({**templated(), 'auth': [S3_SIGN]}, 'takes no sign or frame'),
        (
            {
                **templated(),
                'auth': [{'type': 'frame', 'pointer': '/d/token', 'when': {'/op': [2]}, 'value': '$apikey'}],
            },
            'takes no sign or frame',
        ),
    ],
    ids=[
        'http',
        'a port',
        'a path',
        'a query',
        'a fragment',
        'user information before it',
        'user information as it',
        'two fields',
        'not leftmost',
        'not a whole label',
        'a label longer than the field',
        'a one-label suffix',
        'an upper-case suffix',
        'an empty suffix label',
        'a suffix label starting with -',
        'an undeclared field',
        'a secret field',
        'hostLabels beside a fixed origin',
        'hostLabels beside a field origin',
        'hostLabels 0',
        'hostLabels 5',
        'hostLabels as text',
        'hostLabels as a flag',
        'hostLabels as a fraction',
        'with regions',
        'with a signer',
        'with a frame',
    ],
)
def test_host_templates_the_engine_refuses_are_refused(schema, match):
    _refused(schema, match=match)


def test_a_host_templates_field_is_a_plain_string():
    numeric = templated()
    numeric['properties'][0]['type'] = 'number'
    _refused(numeric, match='not a plain string field')


def test_a_host_templates_field_is_one_field_at_the_types_top_level():
    # A connection's fields are kept by path: in a group, the field's value would never be read
    grouped = templated()
    company = grouped['properties'].pop(0)
    grouped['properties'].append({'name': 'more', 'properties': [{**company, 'path': 'more.company'}]})
    _refused(grouped, match='origin reads company, which is not one top-level field of the type')
    # ... nor once at the top and again in a group, nor at the top under another path
    twice = templated()
    twice['properties'].append({'name': 'more', 'properties': [{**twice['properties'][0], 'path': 'more.company'}]})
    _refused(twice, match='not one top-level field of the type')
    moved = templated()
    moved['properties'][0] = {**moved['properties'][0], 'path': 'host'}
    _refused(moved, match='not one top-level field of the type')
    # the shared types' fields are
    types = fixture_types()
    assert (
        types.get('pipedrive').host_template.field == 'company' and types.get('gmi').host_template.field == 'deployment'
    )


# ==== A connection's fields, as kept (R269) =============================================


@pytest.mark.parametrize(
    'pasted, kept',
    [
        ('acme', 'acme'),
        ('ACME', 'acme'),
        (' acme ', 'acme'),
        ('acme.', 'acme'),
        ('acme.pipedrive.com', 'acme'),
        ('acme.pipedrive.com.', 'acme'),
        ('https://acme.pipedrive.com/', 'acme'),
        ('HTTPS://Acme.PipeDrive.COM', 'acme'),
        ('http://acme.pipedrive.com', 'acme'),
        ('https://acme.pipedrive.com/api', 'acme'),
        ('https://acme.pipedrive.com/api/', 'acme'),
        ('xn--bcher-kva', 'xn--bcher-kva'),
    ],
)
def test_a_pasted_pipedrive_domain_is_kept_as_its_label(pasted, kept):
    pipedrive = fixture_types().get('pipedrive')
    assert normalize_connection_fields(pipedrive, {'company': pasted}) == {'company': kept}


@pytest.mark.parametrize(
    'pasted, kept',
    [
        ('https://x.gmi-serving.com/v1', 'x'),
        ('https://x.gmi-serving.com/v1/', 'x'),
        ('x.gmi-serving.com', 'x'),
        ('a.b.c', 'a.b.c'),
        ('https://A.b.gmi-serving.com', 'a.b'),
    ],
)
def test_a_pasted_gmi_endpoint_is_kept_as_its_labels(pasted, kept):
    gmi = fixture_types().get('gmi')
    assert normalize_connection_fields(gmi, {'deployment': pasted, 'other': 1}) == {'deployment': kept, 'other': 1}


@pytest.mark.parametrize(
    'pasted',
    [
        'https://outside.example/v1',
        'http://outside.example',
        'https://a.b.outside.example',
        'https://gmi-serving.com/v1',
    ],
)
def test_a_pasted_url_off_the_templates_suffix_is_a_field_error_not_labels_under_it(pasted):
    # A URL names a host: one off the suffix is refused, never read as labels the suffix is appended to
    gmi = fixture_types().get('gmi')
    with pytest.raises(ConnectionFieldError) as refused:
        normalize_connection_fields(gmi, {'deployment': pasted})
    assert refused.value.field == 'deployment' and pasted not in str(refused.value)
    # Labels pasted with no scheme are labels: PINNED, evil.com stays under gmi-serving.com
    assert normalize_connection_fields(gmi, {'deployment': 'outside.example'}) == {'deployment': 'outside.example'}
    assert normalize_connection_fields(gmi, {'deployment': 'evil.com'}) == {'deployment': 'evil.com'}


@pytest.mark.parametrize(
    'pasted',
    [
        # Two labels where Pipedrive takes one. PINNED: refused, never sent to evil.com.pipedrive.com
        'evil.com',
        'https://acme.pipedrive.com/api/v1',
        'https://acme.pipedrive.com/v1',
        'https://acme.example.com',
        'ftp://acme.pipedrive.com',
        'https://acme.pipedrive.com?x=1',
        'https://user@acme.pipedrive.com',
        'acme:443',
        'a b',
        'a_b',
        '-acme',
        'acme-',
        'a..b',
        '%61cme',
        'acmé',
        'https://',
        'x' * 64,
        7,
        ['acme'],
    ],
)
def test_a_pipedrive_domain_that_is_no_one_label_is_a_field_error_naming_the_field(pasted):
    pipedrive = fixture_types().get('pipedrive')
    with pytest.raises(ConnectionFieldError) as refused:
        normalize_connection_fields(pipedrive, {'company': pasted})
    assert refused.value.field == 'company' and 'company' in str(refused.value)
    assert str(pasted) not in str(refused.value)


def test_an_empty_template_field_is_kept_for_its_default():
    pipedrive = fixture_types().get('pipedrive')
    for empty in ('', '  ', None):
        assert normalize_connection_fields(pipedrive, {'company': empty}) == {'company': empty}
    assert normalize_connection_fields(pipedrive, {}) == {}


def test_a_region_the_type_does_not_offer_is_a_field_error_and_one_it_offers_or_none_is_kept():
    qianfan = fixture_types().get('qianfan')
    for kept in ({'region': 'global'}, {'region': 'china'}, {'region': ''}, {'region': None}, {}):
        assert normalize_connection_fields(qianfan, kept) == kept
    for unknown in ('mars', 'Global', ' china', 7):
        with pytest.raises(
            ConnectionFieldError, match='region is no region a qianfan connection offers: china, global'
        ) as refused:
            normalize_connection_fields(qianfan, {'region': unknown})
        assert refused.value.field == 'region' and repr(unknown) not in str(refused.value)


@pytest.mark.parametrize(
    'value, labels',
    [
        ('acme', 'acme'),
        ('ACME.', 'acme'),
        ('a.b.c', 'a.b.c'),
        ('xn--bcher-kva', 'xn--bcher-kva'),
        ('a' * 63, 'a' * 63),
        ('a.b.c.d', None),
        ('a..b', None),
        ('-a', None),
        ('a-', None),
        ('a#b', None),
        ('a@b', None),
        ('a:1', None),
        ('a/b', None),
        ('%2e', None),
        ('a' * 64, None),
        ('', None),
        ('.', None),
        ('ａ', None),
        (None, None),
    ],
)
def test_the_strict_half_holds_a_host_to_its_labels(value, labels):
    assert host_labels(HostTemplate('company', 'example.com', 3), value) == labels


def test_the_strict_half_holds_a_host_to_253_characters_with_its_suffix():
    template = HostTemplate('company', 'example.com', 4)
    longest = '.'.join(['a' * 63] * 3 + ['a' * (253 - 12 - 3 * 64)])
    assert len(longest) + len('.example.com') == 253 and host_labels(template, longest) == longest
    assert host_labels(template, longest + 'a') is None


# ==== Values ==============================================================================


def test_a_value_renders_every_field_it_names():
    template = Template.parse('Key $id:$secret', 'value')
    assert template.names == ('id', 'secret')
    assert template.render({'id': 'a', 'secret': 'b'}.get) == 'Key a:b'


def test_a_value_naming_a_field_the_connection_lacks_names_the_field():
    with pytest.raises(FieldMissing) as missing:
        Template.parse('Bearer $apikey', 'value').render({}.get)
    assert missing.value.name == 'apikey'


@pytest.mark.parametrize(
    'text, label',
    [
        ('Bearer LBL', 'LBL'),
        ('bearer LBL', 'LBL'),  # the literal text is compared without case
        ('LBL', 'LBL'),  # a client that sent the label alone
        ('Bearer  ', None),
        (None, None),
    ],
)
def test_the_label_in_a_slot_is_what_the_value_puts_its_field(text, label):
    assert Template.parse('Bearer $apikey', 'value').label_in(text) == label


def test_a_value_with_two_fields_or_none_carries_no_label():
    assert Template.parse('$user:$password', 'value').label_in('LBL') is None
    assert Template.parse('2023-06-01', 'value').label_in('LBL') is None


def test_a_url_slot_is_split_from_the_path_only_when_a_label_sits_in_it():
    ctype = parse_type(
        'telegram', kind([{'type': 'url', 'value': '/bot$token'}], 'https://api.telegram.org', ('token',))
    )
    (url,) = ctype.placements('url')
    label = '0123456789abcdef0123456789abcdef~bot_1~'
    assert url.split_path(f'/bot{label}/sendMessage') == (label, '/sendMessage')
    assert url.split_path(f'/bot{label}') == (label, '/')
    # a raw token where the label belongs is not a label: nothing is split
    assert url.split_path('/bot123:ABC/sendMessage') is None
    assert url.split_path('/sendMessage') is None


# ==== Origins and scopes ================================================================


@pytest.mark.parametrize(
    'origin, expected',
    [
        ('https://q.example.com', 'https://q.example.com'),
        ('https://q.example.com:6333/', 'https://q.example.com:6333'),
        ('http://localhost:11434/v1', 'http://localhost:11434/v1'),
        ('ftp://q.example.com', None),
        ('https://user:pw@q.example.com', None),
        ('https://q.example.com?x=1', None),
        ('https://q.example.com#x', None),
        ('https://q.example.com:0', None),
        ('https://q.example.com:99999', None),
        ('https://q.example .com', None),
        ('https://q.example.com\n', None),
        ('//q.example.com', None),
        ('', None),
        (7, None),
    ],
)
def test_a_connections_own_origin_is_an_http_url_with_no_user_query_or_fragment(origin, expected):
    assert check_connection_origin(origin) == expected


def test_a_connection_of_a_type_without_scopes_allows_nothing_whatever_its_row_holds():
    assert allowed_scopes(parse_type('acme', bearer()), ['read']) == frozenset()
    assert allowed_scopes(parse_type('acme', bearer(scoped=True)), ['read', 'docs']) == {'read', 'docs'}


# ==== The table ===========================================================================


def test_a_type_that_cannot_be_served_is_left_out_with_its_reason():
    schemas = fixture_schemas()
    schemas['s3'] = kind([{'type': 'sign', 'sign': 'aws-sigv4'}], 'https://s3.example')
    table = CredentialTypes.from_mapping(schemas)
    assert 's3' not in table and table.get('s3') is None
    assert 'gives the aws-sigv4 signer no' in table.refusal('s3')
    assert table.refusal('openai') is None and table.refusal('nobody') is None
    assert 'openai' in table
    with pytest.raises(CredentialTypeError, match='aws-sigv4'):
        CredentialTypes.from_mapping(schemas, strict=True)


def test_a_type_naming_a_kind_signer_or_built_in_by_a_list_is_left_out_and_the_rest_still_load():
    schemas = fixture_schemas()
    schemas['bad_kind'] = kind([{'type': ['header'], 'name': 'x', 'value': '$apikey'}])
    schemas['bad_signer'] = kind([{'type': 'sign', 'sign': ['aws-sigv4']}])
    schemas['bad_usage'] = bearer(usage=['openai'])
    schemas['bad_flow'] = bearer(authorize=['google'])
    table = CredentialTypes.from_mapping(schemas)
    for name in ('bad_kind', 'bad_signer', 'bad_usage', 'bad_flow'):
        assert name not in table and table.refusal(name)
    assert all(name in table for name in fixture_schemas())


def test_a_table_names_each_type_once_and_is_built_from_an_object():
    ctype = parse_type('acme', bearer())
    with pytest.raises(CredentialTypeError, match='twice'):
        CredentialTypes([ctype, ctype])
    with pytest.raises(CredentialTypeError, match='object'):
        CredentialTypes.from_mapping(['acme'])


def test_a_parsed_type_is_frozen():
    ctype = parse_type('acme', bearer())
    assert isinstance(ctype, CredentialType)
    with pytest.raises(AttributeError):
        ctype.origin = 'https://elsewhere.example'


def test_without_the_engine_there_is_no_type_so_every_credential_fails_closed(monkeypatch):
    # the egress package on its own: no rocketlib binding to ask
    monkeypatch.setitem(__import__('sys').modules, 'rocketlib', None)
    monkeypatch.setattr(module, '_answer', None)
    monkeypatch.setattr(module, '_built', None)
    assert load_credential_types() == {}
    assert 'openai' not in credential_types() and credential_types().get('qdrant') is None


def test_the_engine_is_asked_once_it_declares_types_and_its_answer_is_kept_beside_the_table(monkeypatch):
    # The engine reads its services once, as it starts: nothing is asked or compared again on a request
    monkeypatch.setattr(module, '_answer', None)
    monkeypatch.setattr(module, '_built', None)
    asked = []
    schemas = fixture_schemas()

    def ask():
        asked.append(1)
        return schemas

    monkeypatch.setattr(module, '_ask_engine', ask)
    table = credential_types()
    answer = load_credential_types()
    assert 'qdrant' in table
    schemas['acme'] = bearer()
    assert credential_types() is table and load_credential_types() is answer
    assert 'acme' not in table and 'acme' not in answer
    assert len(asked) == 1
    # Shared by every caller, so none can change it for the others
    with pytest.raises(TypeError):
        answer['acme'] = bearer()

    # Forgotten, both are built again from what the engine declares then, in the object every holder keeps
    forget_credential_types()
    assert 'acme' in table and 'acme' in load_credential_types() and credential_types() is table
    assert len(asked) == 2


def test_an_empty_answer_is_not_kept_so_a_table_held_from_before_the_registry_fills_serves_it(monkeypatch):
    # The proxy is built as the server starts and keeps the table it is handed: had the engine
    # answered none by then, the same object must serve the engine's types once it declares them
    monkeypatch.setattr(module, '_answer', None)
    monkeypatch.setattr(module, '_built', None)
    registry = {}
    asked = []

    def ask():
        asked.append(1)
        return registry

    monkeypatch.setattr(module, '_ask_engine', ask)
    held = credential_types()
    assert held.get('qdrant') is None and 'qdrant' not in held and load_credential_types() == {}
    # Each empty answer is asked again
    assert len(asked) == 3

    # The registry fills: the object held all along serves it, and it is kept from then on
    registry.update(fixture_schemas())
    assert held.get('qdrant').scoped and 'qdrant' in load_credential_types()
    kept = len(asked)
    assert 'openai' in held and held.refusal('openai') is None and len(list(held)) == len(registry)
    assert len(asked) == kept


# ==== gRPC types and base64 placements ===================================================


def _grpc(**extra):
    """A gRPC type: its key in metadata, its services listed."""
    schema = kind([{'type': 'header', 'name': 'authorization', 'value': '$apikey', 'encoding': 'base64'}])
    schema.update({'transport': 'grpc', 'grpcServices': ['milvus.proto.milvus.MilvusService'], **extra})
    return schema


def test_a_grpc_type_lists_its_services_and_writes_its_key_in_base64():
    ctype = parse_type('milvusish', _grpc())
    assert ctype.transport == 'grpc'
    assert ctype.grpc_services == ('milvus.proto.milvus.MilvusService',)
    placement = ctype.auth[0]
    assert placement.encoding == 'base64'
    assert placement.encode(placement.value.render({'apikey': 'key-1'}.get)) == 'a2V5LTE='


def test_an_http_type_is_the_default_and_may_base64_a_header():
    basic = kind([{'type': 'header', 'name': 'authorization', 'value': 'user:$apikey', 'encoding': 'base64'}])
    ctype = parse_type('basic', basic)
    assert (ctype.transport, ctype.grpc_services) == ('http', ())
    assert parse_type('plain', bearer()).auth[0].encoding == ''


@pytest.mark.parametrize(
    'value, slot, found',
    [
        ('$apikey', base64.b64encode(b'lbl:tok').decode(), 'lbl:tok'),
        ('$apikey', ' ' + base64.b64encode(b'lbl').decode() + ' ', 'lbl'),
        ('$apikey', 'not base64!', None),
        ('$apikey', base64.b64encode(b'\xff\xfe').decode(), None),  # not UTF-8
        ('$apikey', None, None),
        ('Bearer $apikey', base64.b64encode(b'Bearer lbl').decode(), 'lbl'),
    ],
)
def test_a_base64_slot_is_read_decoded_and_strictly(value, slot, found):
    entry = {'type': 'header', 'name': 'authorization', 'value': value, 'encoding': 'base64'}
    ctype = parse_type('b64', kind([entry]))
    assert ctype.auth[0].slot_text(slot) == found


def test_a_plain_slot_is_read_as_before():
    ctype = parse_type('plain', bearer())
    assert ctype.auth[0].slot_text('Bearer lbl') == 'lbl'


@pytest.mark.parametrize(
    'change, match',
    [
        ({'transport': 'websocket'}, 'transport is http or grpc'),
        ({'transport': 1}, 'transport is http or grpc'),
        ({'transport': 'http'}, 'grpcServices is for a type whose transport is grpc'),
        ({'grpcServices': None}, 'lists the gRPC services it serves'),
        ({'grpcServices': []}, 'lists the gRPC services it serves'),
        ({'grpcServices': 'pkg.Service'}, 'lists the gRPC services it serves'),
        ({'grpcServices': ['pkg..Service']}, 'not a gRPC service name'),
        ({'grpcServices': ['pkg.1Service']}, 'not a gRPC service name'),
        ({'grpcServices': ['pkg/Service']}, 'not a gRPC service name'),
        ({'grpcServices': [1]}, 'not a gRPC service name'),
        ({'grpcServices': ['pkg.S', 'pkg.S']}, 'names a service twice'),
        ({'auth': [{'type': 'query', 'name': 'k', 'value': '$apikey'}]}, 'headers only, not query'),
        ({'auth': [{'type': 'url', 'value': '/k$apikey'}]}, 'headers only, not url'),
        ({'clientBase': '/v1'}, 'has no clientBase'),
        ({'usage': 'openai'}, 'has no usage parser'),
        ({'deny': [{'url': r'^/pkg\.S/Drop$', 'query': {'a': '^b$'}}]}, 'judge no query'),
        ({'deny': [{'url': r'^/pkg\.S/Drop$', 'queryNames': '^a$'}]}, 'judge no query'),
        # never served unprefixed too: that route is HTTP's
        ({'unprefixed': True}, 'not served unprefixed'),
        # an empty bodyTargets list too (the list check meets it first): a gRPC type has none at all
        ({'bodyTargets': []}, 'bodyTargets'),
        ({'grpcServices': ['a' * 257]}, 'not a gRPC service name'),
        # the engine metadata it lets through: lower-case header names, never a credential or slot
        ({'grpcMetadata': 'dbname'}, 'grpcMetadata lists the metadata names'),
        ({'grpcMetadata': ['DbName']}, 'not a lower-case header name'),
        ({'grpcMetadata': ['bad name']}, 'not a lower-case header name'),
        ({'grpcMetadata': [1]}, 'not a lower-case header name'),
        ({'grpcMetadata': ['authorization']}, 'a credential, one of its slots or a header the proxy writes'),
        ({'grpcMetadata': ['x-rr-engine']}, 'a credential, one of its slots or a header the proxy writes'),
        ({'grpcMetadata': ['cookie']}, 'a credential, one of its slots or a header the proxy writes'),
        ({'grpcMetadata': ['x-a', 'x-a']}, 'names a header twice'),
    ],
)
def test_a_grpc_type_the_relay_cannot_serve_is_refused(change, match):
    schema = _grpc()
    for key, value in change.items():
        if value is None:
            schema.pop(key, None)
        else:
            schema[key] = value
    _refused(schema, match=match)


def test_a_grpc_type_lists_the_engine_metadata_it_lets_through_and_an_http_type_none():
    ctype = parse_type('milvusish', _grpc(grpcMetadata=['dbname', 'x-trace']))
    assert ctype.grpc_metadata == ('dbname', 'x-trace')
    assert parse_type('milvusish', _grpc()).grpc_metadata == ()
    _refused(bearer(grpcMetadata=['x-trace']), match='grpcMetadata is for a type whose transport is grpc')
    # a gRPC type's own slot is never let through as the engine sent it
    # ... in whatever case the slot is written (the engine compares the same way)
    for written in ('x-key', 'X-Key'):
        slot = kind([{'type': 'header', 'name': written, 'value': '$apikey'}])
        slot.update({'transport': 'grpc', 'grpcServices': ['pkg.S'], 'grpcMetadata': ['x-key']})
        _refused(slot, match='one of its slots')


def test_an_encoding_given_empty_is_refused_as_the_engine_refuses_it():
    _refused(
        kind([{'type': 'header', 'name': 'a', 'value': '$apikey', 'encoding': ''}], 'https://gw.example', ('apikey',)),
        match="encoding '', not base64",
    )


def test_a_grpc_type_with_body_targets_is_refused():
    schema = _grpc(bodyTargets=[{'url': '^/c/', 'method': 'POST', 'paths': ['/a']}])
    schema['properties'].append(field('scopes', 'array'))
    _refused(schema, match='has no bodyTargets')


@pytest.mark.parametrize(
    'entry, match',
    [
        ({'type': 'header', 'name': 'a', 'value': '$apikey', 'encoding': 'hex'}, "encoding 'hex', not base64"),
        ({'type': 'header', 'name': 'a', 'value': '$apikey', 'encoding': True}, 'encoding True, not base64'),
        ({'type': 'query', 'name': 'k', 'value': '$apikey', 'encoding': 'base64'}, 'encoding, which a query placement'),
        ({'type': 'url', 'value': '/bot$apikey', 'encoding': 'base64'}, 'encoding, which a url placement'),
    ],
)
def test_an_encoding_off_a_header_or_not_base64_is_refused(entry, match):
    _refused(kind([entry], 'https://gw.example', ('apikey',)), match=match)


def test_a_left_out_optional_placement_is_never_encoded():
    from ai.egress.http_relay import render_auth
    from ai.egress.identity import Grant

    entry = {'type': 'header', 'name': 'authorization', 'value': '$apikey', 'encoding': 'base64', 'optional': True}
    ctype = parse_type('opt64', kind([entry]))
    control = '=control/' + '0' * 32
    assert render_auth(ctype, Grant(control, 'n', 'opt64', 'https://o.example', {'apikey': ''})).headers == ()
    held = Grant(control, 'n', 'opt64', 'https://o.example', {'apikey': 'k'})
    assert render_auth(ctype, held).headers == (('authorization', 'aw=='),)


def test_a_service_two_types_claim_leaves_both_out_naming_the_other():
    table = CredentialTypes.from_mapping(
        {'a': _grpc(), 'b': _grpc(), 'c': _grpc(grpcServices=['other.Service']), 'plain': bearer()}
    )
    assert 'a' not in table and 'b' not in table
    assert "'b' also does" in table.refusal('a') and "'a' also does" in table.refusal('b')
    assert table.for_grpc_service('milvus.proto.milvus.MilvusService') is None
    assert table.for_grpc_service('other.Service').name == 'c'
    assert table.for_grpc_service('plain') is None and 'plain' in table


def test_the_engines_table_answers_for_a_grpc_service(monkeypatch):
    # a service of its own: the shipped milvus type claims MilvusService, and a
    # second claim would leave both out (test_a_service_two_types_claim_...)
    schemas = {**fixture_schemas(), 'echoish': _grpc(grpcServices=['test.echo.EchoService'])}
    monkeypatch.setattr(module, 'load_credential_types', lambda: schemas)
    monkeypatch.setattr(module, '_built', None)
    held = module.credential_types()
    assert held.for_grpc_service('test.echo.EchoService').name == 'echoish'
    assert held.for_grpc_service('milvus.proto.milvus.MilvusService').name == 'milvus'
    assert held.for_grpc_service('grpc.health.v1.Health') is None


@pytest.mark.parametrize('make', [regional, templated], ids=['regions', 'a host template'])
def test_a_grpc_type_takes_no_regions_or_host_template_yet(make):
    # R269 beside E4: the relay's origin rules were built for one fixed or field
    # origin, so the combination is refused at load, as the engine refuses it
    schema = make()
    schema['auth'] = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
    schema.update({'transport': 'grpc', 'grpcServices': ['pkg.S']})
    _refused(schema, match='a grpc type takes no regions or host template')
    # the same type on HTTP loads
    schema.pop('transport'), schema.pop('grpcServices')
    parse_type('acme', schema)


# ==== A type's test (R344 group 4b) ======================================================

SCOPED_ALLOW = [{'url': '^/($scopes)/?$', 'method': ['HEAD', 'GET']}]


def _scoped(**extra):
    """A scoped store type: HEAD and GET on a target the connection allows."""
    return kind(BEARER, scoped=True, allow=copy.deepcopy(SCOPED_ALLOW), **extra)


def test_a_scoped_types_test_names_its_target_and_is_sent_with_it():
    ctype = parse_type('store', _scoped(test={'method': 'HEAD', 'path': '/$scope', 'expect': [200]}))
    assert (ctype.test.method, ctype.test.expect, ctype.test.scoped) == ('HEAD', (200,), True)
    assert ctype.test.target('alpha') == '/alpha'
    assert ctype.test_list is None


def test_an_unscoped_types_test_is_one_fixed_request_with_its_headers_and_body():
    schema = bearer(
        allow=[{'url': '^/upload$', 'method': ['POST']}],
        test={
            'method': 'POST',
            'path': '/upload',
            'headers': {'X-Probe': 'yes'},
            'body': {'contentType': 'text/plain', 'base64': base64.b64encode(b'probe').decode()},
        },
    )
    test = parse_type('acme', schema).test
    assert (test.scoped, test.target(), test.headers, test.body, test.content_type, test.expect) == (
        False,
        '/upload',
        (('x-probe', 'yes'),),
        b'probe',
        'text/plain',
        (),
    )


def test_a_grpc_types_test_names_its_method_and_a_fixed_message():
    test = parse_type(
        'milvusish', _grpc(test={'grpc': '/milvus.proto.milvus.MilvusService/Connect', 'statusField': True})
    ).test
    assert (test.grpc, test.request, test.status_field, test.method) == (
        '/milvus.proto.milvus.MilvusService/Connect',
        b'',
        True,
        '',
    )


def test_a_test_the_types_own_deny_covers_is_refused_at_load():
    # Status's negative case: the rules that judge an engine's request judge the test
    _refused(
        _scoped(test={'method': 'HEAD', 'path': '/$scope'}, deny=[{'url': '^/', 'method': ['HEAD']}]),
        name='store',
        match="the type's own rules refuse its test",
    )
    _refused(
        _grpc(
            test={'grpc': '/milvus.proto.milvus.MilvusService/Connect'},
            deny=[{'url': r'^/milvus\.proto\.milvus\.MilvusService/Connect$'}],
        ),
        match="the type's own rules refuse its test, POST /milvus",
    )
    # The allow list too: a method it never lets through
    _refused(_scoped(test={'method': 'PUT', 'path': '/$scope'}), name='store', match="the type's own rules refuse")


def test_a_test_is_judged_by_the_live_requests_own_function_its_deny_readings_included():
    # Proxy's review: check_request, so a deny a decoded reading (R337) catches refuses the test at load.
    # Its allow rule names $scopes, as a scoped test's type must (R374)
    allow = [{'url': '^/($scopes)(/|$)'}]
    deny = [{'url': '^/[^/]+/admin(/|$)'}]
    _refused(
        kind(BEARER, scoped=True, allow=allow, deny=deny, test={'method': 'GET', 'path': '/$scope/%61dmin'}),
        name='store',
        match=r"the type's own rules refuse its test, GET /\$scope/%61dmin \(request_not_allowed\)",
    )
    # ... and on an object path, its most lenient reading (R261): the dot segment resolved
    objects = {'objectPaths': ['/{scope}/{object*}']}
    _refused(
        kind(
            BEARER, scoped=True, allow=allow, deny=deny, test={'method': 'GET', 'path': '/$scope/x/../admin'}, **objects
        ),
        name='store',
        match="the type's own rules refuse its test",
    )
    # The same type takes a test the deny does not reach
    parse_type('store', kind(BEARER, scoped=True, allow=allow, deny=deny, test={'method': 'GET', 'path': '/$scope/a'}))


#: The shared case table both parsers read (R344 group 4b, Proxy's review).
TYPE_TEST_CASES = json.loads(
    (Path(__file__).resolve().parents[5] / 'testdata' / 'contracts' / 'type_test_cases.json').read_text(
        encoding='utf-8'
    )
)


#: The rules of the table's HTTP type: a granted target as the path's first or second segment.
TABLE_ALLOW = [{'url': '^/($scopes)(/|$)'}, {'url': '^/c/($scopes)(/|$)'}]


def test_the_reasons_are_the_shared_tables_word_for_word():
    assert module.TEST_REASONS == TYPE_TEST_CASES['reasons']


@pytest.mark.parametrize('case', TYPE_TEST_CASES['cases'], ids=lambda case: case['name'])
def test_a_test_is_taken_or_refused_as_the_shared_case_table_says(case):
    # The engine's parser reads the same table (store::Services::credentialTypes): same verdict, same words
    if case['transport'] == 'grpc':
        schema = _grpc(test=case['test'])
        schema['grpcServices'] = ['p.S', 'milvus.proto.milvus.MilvusService']
    else:
        # Rules that let every table path through for the target it is run for, and nothing for
        # one not granted (R374): the engine's half sets the same two
        schema = kind(BEARER, scoped=True, allow=copy.deepcopy(TABLE_ALLOW), test=case['test'])
    if case['refused'] is None:
        parse_type('store', schema)
        return
    reason = TYPE_TEST_CASES['reasons'][case['refused']].replace('{member}', case.get('member', ''))
    refused = _refused(schema, name='store')
    assert str(refused).endswith(f'test: {reason}'), str(refused)


def test_an_empty_member_name_is_an_unknown_member():
    # Not in the shared table: the engine's JSON parser refuses an empty member name at parse, so a
    # type holding one never reaches its checkTypeTest; the proxy refuses it as an unknown member
    reason = module.TEST_REASONS['http_member'].format(member='')
    refused = _refused(_scoped(test={'method': 'HEAD', 'path': '/$scope', '': 1}), name='store')
    assert str(refused).endswith(f'test: {reason}')
    refused = _refused(
        _scoped(test={'method': 'POST', 'path': '/$scope', 'body': {'contentType': 'a/b', 'text': 'x', '': 1}}),
        name='store',
    )
    assert str(refused).endswith(f'test: {module.TEST_REASONS["body"]}')


def test_a_grpc_test_names_a_service_its_type_serves():
    # CodeRabbit on #3705: the gRPC relay finds a call's type by its service; another reaches none
    _refused(_grpc(test={'grpc': '/other.Service/Ping'}), match='names the gRPC service other.Service')
    parse_type('milvusish', _grpc(test={'grpc': '/milvus.proto.milvus.MilvusService/Connect'}))


def test_a_rule_on_a_header_the_credential_writes_is_left_to_the_live_relay():
    # CodeRabbit on #3705: the Bearer value is written only when a connection is there, so a rule
    # requiring it cannot be judged at load: the type loads, and the relay judges a live request
    allow = [{'url': '^/', 'header': {'authorization': '^Bearer .+$'}}]
    ctype = parse_type('acme', bearer(allow=allow, test={'method': 'GET', 'path': '/ping'}))
    assert ctype.test.path == '/ping'
    # A fixed request an unconditional deny covers is still refused at load
    _refused(
        bearer(allow=allow, deny=[{'url': '^/ping$'}], test={'method': 'GET', 'path': '/ping'}),
        match="the type's own rules refuse its test",
    )


def test_a_refusal_some_target_escapes_is_left_to_the_live_relay():
    # CodeRabbit on #3705: a deny on names starting rr- refuses the sample target but not /alpha;
    # the type loads, and the relay judges each target a connection lists
    allow = [{'url': '^/($scopes)$', 'method': ['HEAD']}]
    ctype = parse_type(
        'store',
        kind(BEARER, scoped=True, allow=allow, deny=[{'url': '^/rr-'}], test={'method': 'HEAD', 'path': '/$scope'}),
    )
    assert ctype.test.scoped
    # A refusal every target meets is still refused at load
    _refused(
        kind(BEARER, scoped=True, allow=allow, deny=[{'url': '^/'}], test={'method': 'HEAD', 'path': '/$scope'}),
        name='store',
        match="the type's own rules refuse its test",
    )


def test_a_rule_on_a_query_parameter_the_credential_writes_is_left_to_the_live_relay():
    # CodeRabbit on #3705: the relay adds the key's query parameter before it judges; at load it is absent
    auth = [{'type': 'query', 'name': 'apikey', 'value': '$apikey'}]
    allow = [{'url': '^/ping$', 'query': {'apikey': '^.+$'}}]
    ctype = parse_type('acme', kind(auth, allow=allow, test={'method': 'GET', 'path': '/ping'}))
    assert ctype.test.path == '/ping'
    _refused(
        kind(auth, allow=allow, deny=[{'url': '^/ping$'}], test={'method': 'GET', 'path': '/ping'}),
        match="the type's own rules refuse its test",
    )


def test_a_listing_test_names_no_target_and_only_a_scoped_type_has_one():
    listing = {'method': 'GET', 'path': '/?comp=list'}
    allow = copy.deepcopy(SCOPED_ALLOW) + [{'url': '^/$', 'method': ['GET'], 'query': {'comp': '^list$'}}]
    ctype = parse_type('store', kind(BEARER, scoped=True, allow=allow, testList=listing))
    assert (ctype.test_list.scoped, ctype.test_list.target()) == (False, '/?comp=list')
    # a listing names no target ...
    _refused(
        kind(BEARER, scoped=True, allow=allow, testList={'method': 'GET', 'path': '/$scope'}),
        name='store',
        match='not a listing, may name',
    )
    # ... an unscoped type's test names none either, and an unscoped type has no listing
    _refused(bearer(test={'method': 'GET', 'path': '/$scope'}), match='not a listing, may name')
    _refused(bearer(testList=listing), match='testList lists what a scope names')
    # ... and a scoped type's own test names its target
    _refused(_scoped(test={'method': 'HEAD', 'path': '/'}), name='store', match=r"a scoped type's test names \$scope")


# ==== A scoped test reaches only a target the connection grants (R374) =================

#: Members set on the scoped type (url, apikey, scopes; its rule on ``/c/($scopes)``) that both
#: parsers take: each scoped test has an allow rule whose url names $scopes. A member set to None
#: is left out. The engine's test "a scoped test needs an allow rule naming $scopes, in the proxy's
#: words" reads the same lists.
SCOPED_TEST_TAKEN = [
    {'test': {'method': 'GET', 'path': '/c/$scope'}},
    {
        'allow': [{'url': '^/($scopes)/?$', 'method': ['HEAD']}],
        'test': {'method': 'HEAD', 'path': '/$scope', 'expect': [200]},
    },
    {
        'allow': [{'url': '^/health$'}, {'url': '^/c/($scopes)(/|$)', 'method': ['POST']}],
        'test': {'method': 'POST', 'path': '/c/$scope/query'},
    },
    {
        'allow': [{'url': '^/c/($scopes)(/|$)'}, {'url': '^/c$', 'method': ['GET']}],
        'test': {'method': 'GET', 'path': '/c/$scope'},
        'testList': {'method': 'GET', 'path': '/c'},
    },
]

#: The words both refuse a scoped test with when no allow rule's url names $scopes.
SCOPED_TEST_REFUSAL = (
    'has a scoped "test" but no "allow" rule whose url names $scopes, '
    'so its test could reach a target the connection does not grant'
)

#: Members both refuse on that type, each in :data:`SCOPED_TEST_REFUSAL`'s words: a rule that lets
#: any path through, one that lets any target's, a $scopes in a deny rule only, and no allow list.
#: (A testList naming $scope is refused by the engine in these words for "testList"; the proxy
#: refuses it first, as a listing that names $scope, so it is no shared case.)
SCOPED_TEST_REFUSED = [
    ({'allow': [{'url': '^/'}], 'test': {'method': 'GET', 'path': '/$scope'}}, SCOPED_TEST_REFUSAL),
    (
        {'allow': [{'url': '^/c/[^/]+$', 'method': ['GET']}], 'test': {'method': 'GET', 'path': '/c/$scope'}},
        SCOPED_TEST_REFUSAL,
    ),
    (
        {
            'allow': [{'url': '^/c/'}],
            'deny': [{'url': '^/c/($scopes)/admin'}],
            'test': {'method': 'GET', 'path': '/c/$scope?restype=container'},
        },
        SCOPED_TEST_REFUSAL,
    ),
    ({'allow': None, 'test': {'method': 'GET', 'path': '/c/$scope'}}, SCOPED_TEST_REFUSAL),
]


def _scoped_test_type(members):
    """The scoped type with the given members set, one set to None left out."""
    schema = _scoped_type()
    schema.update(copy.deepcopy(members))
    return {key: value for key, value in schema.items() if value is not None}


@pytest.mark.parametrize('members', SCOPED_TEST_TAKEN)
def test_a_scoped_test_both_parsers_take_names_its_targets_in_an_allow_rule(members):
    assert parse_type('acme', _scoped_test_type(members)).test.scoped


@pytest.mark.parametrize('members, refusal', SCOPED_TEST_REFUSED)
def test_a_scoped_test_with_no_allow_rule_naming_scopes_is_refused_in_the_engines_words(members, refusal):
    assert refusal in str(_refused(_scoped_test_type(members)))


#: The words the proxy alone refuses a type with whose rules let its scoped test reach a target
#: not granted (judged with none granted, and with only another granted).
UNGRANTED = "the type's own rules let its test reach a target the connection does not grant"


@pytest.mark.parametrize(
    'allow',
    [
        [{'url': '^/($scopes)/?$'}, {'url': '^/'}],
        [{'url': '^/($scopes)/?$'}, {'url': '^/[^/]+$', 'method': ['HEAD']}],
    ],
    ids=['any path', 'any one segment'],
)
def test_a_scoped_test_a_rule_lets_through_for_a_target_not_granted_is_refused(allow):
    # R374: a $scopes rule is there, so the shape check passes; another rule still lets
    # HEAD /rr-test-scope through with no target granted, or with only another one
    refused = _refused(_head_scope(allow), name='store')
    assert f'{UNGRANTED} (HEAD /$scope)' in str(refused)


def test_a_scoped_test_whose_rules_name_no_targets_is_refused_before_it_is_judged():
    # Rules that let any path through and name $scopes nowhere: the shape check (both parsers'
    # words) refuses the type before its test is judged
    refused = str(_refused(_head_scope([{'url': '^/'}]), name='store'))
    assert SCOPED_TEST_REFUSAL in refused and UNGRANTED not in refused


def test_a_rule_on_the_credential_does_not_hide_a_target_not_granted():
    # The Bearer value is absent at load, so the rule on it refuses the ungranted request there;
    # a live request carries it, so the rule is judged with that condition set aside too
    allow = [{'url': '^/', 'header': {'authorization': '^Bearer .+$'}}, {'url': '^/($scopes)/?$'}]
    assert f'{UNGRANTED} (HEAD /$scope)' in str(_refused(_head_scope(allow), name='store'))


def test_a_scoped_test_its_rules_tie_to_the_granted_targets_is_taken():
    for allow in (
        [{'url': '^/($scopes)/?$', 'method': ['HEAD', 'GET']}],
        [{'url': '^/($scopes)/?$'}, {'url': '^/$', 'method': ['GET'], 'query': {'comp': '^list$'}}],
    ):
        assert parse_type('store', _head_scope(allow)).test.target('alpha') == '/alpha'


def _head_scope(allow):
    """A scoped store type with the given allow rules, its test HEAD on the target."""
    return kind(BEARER, scoped=True, allow=allow, test={'method': 'HEAD', 'path': '/$scope'})


def test_the_shipped_scoped_tests_reach_only_granted_targets():
    # s3 and azure_blob: each test names $scope, and as the Test sends it for "alpha" (its
    # method, path, query and headers) their rules let it through with alpha granted and
    # refuse it with no target granted and with only another one
    shipped = fixture_types()
    for name in ('s3', 'azure_blob'):
        ctype = shipped.get(name)
        test = ctype.test
        assert test.scoped, name
        path, _, query = test.target('alpha').partition('?')
        headers = header_values_in(
            [*test.headers, *([('content-type', test.content_type)] if test.content_type else [])]
        )

        def sent(granted, ctype=ctype, test=test, path=path, query=query, headers=headers):
            return check_request(ctype, granted, test.method, path, headers, query)

        assert sent(('alpha',)) is None, name
        for granted in ((), ('beta',)):
            with pytest.raises(Refused):
                sent(granted)


def test_a_grpc_type_names_a_ca_and_never_turns_the_check_off():
    # R365: a Milvus behind a private CA; a grpc type never signs, so its check stays on
    ctype = parse_type('milvusish', _grpc(tls={'ca': '$url'}))
    assert (ctype.tls.ca, ctype.tls.verify) == ('url', '')
    refused = str(_refused(_grpc(tls={'verify': '$url'})))
    assert 'has a "tls" verify, which only a type whose requests are signed may name' in refused


def test_the_shipped_milvus_reads_its_ca_and_has_no_verify_switch():
    milvus = fixture_types().get('milvus')
    assert (milvus.tls.ca, milvus.tls.verify) == ('caCertificate', '')


# ==== A type's own timeouts (milvus 13, postgres 16; reducto, twelvelabs, apify, firecrawl) ====

#: Forms of ``timeouts`` both parsers take on an HTTP type. The engine's test "a timeouts member is
#: checked in the proxy's words" reads the same lists.
TIMEOUTS_TAKEN = [
    {'connect': 60},
    {'read': 3600},
    {'connect': 1, 'read': 86400},
    {'connect': 600, 'read': 1.5},
]

#: Forms both refuse on that type, and the refusal each gets.
TIMEOUTS_REFUSED = [
    ({}, 'has a "timeouts" that is not {"connect": seconds, "read": seconds}'),
    ([], 'has a "timeouts" that is not {"connect": seconds, "read": seconds}'),
    ({'write': 10}, 'has a "timeouts" that is not {"connect": seconds, "read": seconds}'),
    ({'connect': 0}, 'has a "timeouts" connect that is not a number of seconds from 1 to 600'),
    ({'connect': 601}, 'has a "timeouts" connect that is not a number of seconds from 1 to 600'),
    ({'connect': '60'}, 'has a "timeouts" connect that is not a number of seconds from 1 to 600'),
    ({'connect': True}, 'has a "timeouts" connect that is not a number of seconds from 1 to 600'),
    ({'read': 0.5}, 'has a "timeouts" read that is not a number of seconds from 1 to 86400'),
    ({'read': 86401}, 'has a "timeouts" read that is not a number of seconds from 1 to 86400'),
]


@pytest.mark.parametrize('timeouts', TIMEOUTS_TAKEN)
def test_a_timeouts_form_both_parsers_take_is_read(timeouts):
    read = parse_type('acme', bearer(timeouts=timeouts)).timeouts
    assert (read.connect, read.read) == (timeouts.get('connect'), timeouts.get('read'))


@pytest.mark.parametrize('timeouts, refusal', TIMEOUTS_REFUSED)
def test_a_timeouts_form_both_parsers_refuse_is_refused_in_the_engines_words(timeouts, refusal):
    assert refusal in str(_refused(bearer(timeouts=timeouts)))


def test_a_read_timeout_is_an_http_types_only_and_a_type_without_one_keeps_the_relays():
    read_refusal = (
        'has a "timeouts" read, which only an HTTP type takes: '
        'a gRPC call carries its own deadline, and a login connection has none'
    )
    assert parse_type('milvusish', _grpc(timeouts={'connect': 60})).timeouts.connect == 60
    assert read_refusal in str(_refused(_grpc(timeouts={'read': 60})))
    assert parse_type('pg', login(timeouts={'connect': 60})).timeouts.connect == 60
    assert read_refusal in str(_refused(login(timeouts={'read': 60})))
    assert (parse_type('acme', bearer()).timeouts.connect, parse_type('acme', bearer()).timeouts.read) == (None, None)


#: A login type's ``(protocol, connect)`` both parsers take: a connect under its protocol's
#: whole-login budget (LOGIN_BUDGETS: postgres 120, mysql and mariadb 30). The engine's test
#: "a login type's connect timeout is under its login budget, in the proxy's words" reads the
#: same lists.
LOGIN_TIMEOUTS_TAKEN = [('postgres', 60), ('postgres', 119), ('mysql', 29), ('mariadb', 1.5)]

#: Those both refuse, and the refusal each gets: a connect at or past the budget would let one
#: dead address use the whole login, and no other host be tried.
LOGIN_TIMEOUTS_REFUSED = [
    (
        'postgres',
        120,
        'has a "timeouts" connect of 120 seconds, which a postgres login cannot wait: its whole login has 120 seconds',
    ),
    (
        'postgres',
        600,
        'has a "timeouts" connect of 600 seconds, which a postgres login cannot wait: its whole login has 120 seconds',
    ),
    (
        'mysql',
        30,
        'has a "timeouts" connect of 30 seconds, which a mysql login cannot wait: its whole login has 30 seconds',
    ),
    (
        'mariadb',
        45,
        'has a "timeouts" connect of 45 seconds, which a mariadb login cannot wait: its whole login has 30 seconds',
    ),
]


@pytest.mark.parametrize('protocol, connect', LOGIN_TIMEOUTS_TAKEN)
def test_a_login_connect_timeout_under_its_budget_is_read(protocol, connect):
    assert parse_type('acme_db', login(protocol, timeouts={'connect': connect})).timeouts.connect == connect


@pytest.mark.parametrize('protocol, connect, refusal', LOGIN_TIMEOUTS_REFUSED)
def test_a_login_connect_timeout_at_or_past_its_budget_is_refused_in_the_engines_words(protocol, connect, refusal):
    assert refusal in str(_refused(login(protocol, timeouts={'connect': connect}), name='acme_db'))


def test_the_login_budgets_are_the_terminators_whole_login_bounds():
    from ai.egress.login import mysql, postgres

    assert set(LOGIN_BUDGETS) == LOGIN_PROTOCOLS
    assert (postgres.LOGIN_TIMEOUT, mysql.LOGIN_TIMEOUT) == (LOGIN_BUDGETS['postgres'], LOGIN_BUDGETS['mysql'])


def test_the_shipped_slow_providers_wait_as_their_nodes_clients_did():
    shipped = {ctype.name: (ctype.timeouts.connect, ctype.timeouts.read) for ctype in fixture_types()}
    assert shipped['milvus'] == (60, None) and shipped['postgres'] == (60, None)
    assert shipped['reducto'] == (None, 3600) and shipped['twelvelabs'] == (None, 600)
    assert shipped['apify'] == (None, 3600) and shipped['firecrawl'] == (None, 3600)
    assert shipped['openai'] == (None, None)


# ==== The hosts a labelled tunnel may reach (R295) ======================================

#: Forms of ``connect`` both parsers take on an HTTP type (url, apikey): host names, suffixes, and
#: the plain url field leading a first label. The engine's test "a connect member is checked in the
#: proxy's words" reads the same lists.
CONNECT_TAKEN = [
    ['files.1drv.com'],
    ['.files.1drv.com'],
    ['$url.sharepoint.com', '$url-my.sharepoint.com'],
    ['api.example.com', '.example.net', '$url.example.org'],
    ['$url-0--a.x-1.example'],
    # The literal text after the field is 62 characters at most, as the engine caps it
    ['$url-' + 'a' * 61 + '.example.com'],
]

#: The words both refuse a ``connect`` that is not a list of 1 to 16 with.
CONNECT_FORM = 'has a "connect" that is not a list of 1 to 16 host patterns'


def _connect_entry(index):
    """The words both refuse a ``connect`` entry with, naming it by its place from 1."""
    return (
        f'has a "connect" entry {index} that is not a host pattern: a host name of two or more lowercase '
        'DNS labels ("files.1drv.com"), one with a leading dot for it and every name under it '
        '(".files.1drv.com"), or one $field leading its first label ("$tenant.sharepoint.com", '
        '"$tenant-my.sharepoint.com"), with no scheme, port, path or "*"'
    )


#: Forms both refuse on that type, and the refusal each gets.
CONNECT_REFUSED = [
    (None, CONNECT_FORM),
    ('files.1drv.com', CONNECT_FORM),
    ([], CONNECT_FORM),
    ({}, CONNECT_FORM),
    ([1], _connect_entry(1)),
    ([''], _connect_entry(1)),
    (['https://files.1drv.com'], _connect_entry(1)),
    (['files.1drv.com:443'], _connect_entry(1)),
    (['files.1drv.com/path'], _connect_entry(1)),
    (['*.files.1drv.com'], _connect_entry(1)),
    (['Files.1drv.com'], _connect_entry(1)),
    (['files.1drv.com.'], _connect_entry(1)),
    (['localhost'], _connect_entry(1)),
    (['.com'], _connect_entry(1)),
    (['$url'], _connect_entry(1)),
    (['$url.com'], _connect_entry(1)),
    (['$.example.com'], _connect_entry(1)),
    (['$url$apikey.example.com'], _connect_entry(1)),
    (['x$url.example.com'], _connect_entry(1)),
    (['$url-.example.com'], _connect_entry(1)),
    (['$url-My.example.com'], _connect_entry(1)),
    (['$url*.example.com'], _connect_entry(1)),
    (['$url-' + 'a' * 62 + '.example.com'], _connect_entry(1)),
    (['files.1drv.com', '.com'], _connect_entry(2)),
    (['$nope.example.com'], 'reads $nope, which is none of its fields'),
    (
        ['$apikey.example.com'],
        'has a "connect" that reads $apikey, a field with "secret": true - a host is read from a plain field',
    ),
]


@pytest.mark.parametrize('connect', CONNECT_TAKEN)
def test_a_connect_form_both_parsers_take_is_read(connect):
    read = parse_type('acme', bearer(connect=connect)).connect_hosts
    assert tuple(host.text for host in read) == tuple(connect)


@pytest.mark.parametrize('connect, refusal', CONNECT_REFUSED)
def test_a_connect_form_both_parsers_refuse_is_refused_in_the_engines_words(connect, refusal):
    assert refusal in str(_refused(bearer(connect=connect)))


def test_a_connect_list_holds_16_hosts_at_most_and_each_253_characters():
    # Both parsers: 16 taken and 17 refused; a name of 255 characters (four 63-letter labels) refused
    hosts = [f'h{index}.example.com' for index in range(17)]
    assert len(parse_type('acme', bearer(connect=hosts[:16])).connect_hosts) == 16
    assert CONNECT_FORM in str(_refused(bearer(connect=hosts)))
    assert _connect_entry(1) in str(_refused(bearer(connect=['.'.join(['a' * 63] * 4)])))


def test_a_login_type_takes_no_connect_and_a_type_without_one_lists_none():
    _refused(login(connect=['files.1drv.com']), name='acme_db', match='holds connect, which a login type does not take')
    assert parse_type('acme', bearer()).connect_hosts == ()


def test_a_connect_hosts_field_matches_one_dns_label_of_its_value_only():
    # $tenant-my.sharepoint.com: the value lowercased, one label, with "-my" after it still one
    (tenant, mine) = parse_type('sp', connecting()).connect_hosts
    fields = {'tenant': 'Contoso'}
    assert tenant.matches('contoso.sharepoint.com', fields.get)
    assert mine.matches('contoso-my.sharepoint.com', fields.get)
    assert not tenant.matches('fabrikam.sharepoint.com', fields.get)
    assert not tenant.matches('x.contoso.sharepoint.com', fields.get)
    for value in ('', 'con.toso', 'contoso.evil.com', '-contoso', 'contoso-', 'con toso', 'a' * 64, 'Kcontoso', None):
        assert not tenant.matches(f'{value}.sharepoint.com'.lower(), {'tenant': value}.get), value
    # 61 letters and "-my" is 64: past one label, so the second pattern matches nothing
    assert tenant.matches(f'{"a" * 61}.sharepoint.com', {'tenant': 'a' * 61}.get)
    assert not mine.matches(f'{"a" * 61}-my.sharepoint.com', {'tenant': 'a' * 61}.get)


def test_a_connect_host_name_and_suffix_match_as_platform_hosts_do():
    (name, dotted) = parse_type('od', bearer(connect=['files.1drv.com', '.files.1drv.com'])).connect_hosts
    nothing = {}.get
    assert name.matches('files.1drv.com', nothing) and not name.matches('a.files.1drv.com', nothing)
    assert dotted.matches('files.1drv.com', nothing) and dotted.matches('a.b.files.1drv.com', nothing)
    assert not dotted.matches('evilfiles.1drv.com', nothing) and not dotted.matches('files.1drv.com.evil', nothing)


# ==== A Basic credential, and a type a connection holds one way of (graph_arango) ====

#: The Basic member every row below varies: the arangoish type's user and password.
_USER_PASSWORD = {'user': '$user', 'password': '$password'}

#: ``basic`` placements both parsers take, each the only placement of the arangoish type (no
#: oneOf). The engine's test "a basic placement and a oneOf are checked in the proxy's words"
#: reads the same lists.
BASIC_TAKEN = [
    {'type': 'header', 'name': 'authorization', 'basic': _USER_PASSWORD},
    {'type': 'header', 'name': 'Authorization', 'basic': _USER_PASSWORD, 'optional': True},
    # The user may be read from a secret field as well; the password always is
    {'type': 'header', 'name': 'x-basic', 'basic': {'user': '$token', 'password': '$password'}},
]

#: Those both refuse, and the words each is refused in.
BASIC_REFUSED = [
    (
        {'type': 'query', 'name': 'auth', 'basic': _USER_PASSWORD},
        'has a "basic", which only a header placement takes',
    ),
    (
        {'type': 'url', 'value': '/db$user', 'basic': _USER_PASSWORD},
        'has a "basic", which only a header placement takes',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'value': 'Basic $user', 'basic': _USER_PASSWORD},
        'has a "basic" beside a "value" or an "encoding": a basic placement writes its value itself',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'encoding': 'base64', 'basic': _USER_PASSWORD},
        'has a "basic" beside a "value" or an "encoding": a basic placement writes its value itself',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'basic': '$user:$password'},
        'has a "basic" that is not {"user": "$field", "password": "$field"}',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'basic': {'user': '$user'}},
        'has a "basic" that is not {"user": "$field", "password": "$field"}',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'basic': {**_USER_PASSWORD, 'realm': 'arango'}},
        'has a "basic" that is not {"user": "$field", "password": "$field"}',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'basic': {'user': 'root', 'password': '$password'}},
        'has a "basic" that is not {"user": "$field", "password": "$field"}',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'basic': {'user': '$user', 'password': '$user$x'}},
        'has a "basic" that is not {"user": "$field", "password": "$field"}',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'basic': {'user': '$nope', 'password': '$password'}},
        'reads $nope, which is none of its fields',
    ),
    (
        {'type': 'header', 'name': 'authorization', 'basic': {'user': '$user', 'password': '$url'}},
        'has a "basic" whose password reads $url, a field without "secret": true - '
        'a password is read from a secret field only',
    ),
]


@pytest.mark.parametrize('entry', BASIC_TAKEN)
def test_a_basic_placement_both_parsers_take_is_read(entry):
    (placement,) = parse_type('arangoish', arangoish([entry], oneOf=None)).auth
    assert (placement.kind, placement.name, placement.value, placement.encoding) == (
        'header',
        entry['name'].lower(),
        None,
        '',
    )
    assert placement.basic.names == (entry['basic']['user'][1:], 'password')
    assert placement.optional is entry.get('optional', False)


@pytest.mark.parametrize('entry, refusal', BASIC_REFUSED)
def test_a_basic_placement_both_parsers_refuse_is_refused_in_the_engines_words(entry, refusal):
    assert refusal in str(_refused(arangoish([entry], oneOf=None), name='arangoish'))


def test_an_optional_basic_placement_reads_no_field_the_type_requires():
    schema = arangoish([ARANGO_BASIC], oneOf=None)
    schema['properties'][1] = {**schema['properties'][1], 'required': True}
    assert 'is optional, but its value reads user, which the type requires' in str(_refused(schema, name='arangoish'))


#: ``oneOf`` members both parsers take on the arangoish type (its two optional placements on
#: ``authorization``, the Basic one gated by user, the bearer one by token). The engine's test
#: reads the same lists.
ONE_OF_TAKEN = [
    [['user'], ['token']],
    [['token'], ['user']],
    [['user'], ['token'], ['url']],
]

#: ``oneOf`` members both refuse on it, and the words each is refused in.
ONE_OF_REFUSED = [
    ([], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user']], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ({'user': ['token']}, 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ('user', 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], []], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], 'token'], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], [7]], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], ['']], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    (
        [['user'], ['token', 'user']],
        'has a "oneOf" that is not a list of two or more groups of its fields, no field in two',
    ),
    (
        [['user', 'user'], ['token']],
        'has a "oneOf" that is not a list of two or more groups of its fields, no field in two',
    ),
    ([['user'], ['token'], ['nope']], 'reads $nope, which is none of its fields'),
]


@pytest.mark.parametrize('one_of', ONE_OF_TAKEN)
def test_a_one_of_both_parsers_take_is_read(one_of):
    ctype = parse_type('arangoish', arangoish(oneOf=one_of))
    assert ctype.one_of == tuple(tuple(group) for group in one_of)
    # Each placement on the shared header reads its slot strictly
    assert [placement.shared for placement in ctype.auth] == [True, True]


@pytest.mark.parametrize('one_of, refusal', ONE_OF_REFUSED)
def test_a_one_of_both_parsers_refuse_is_refused_in_the_engines_words(one_of, refusal):
    assert refusal in str(_refused(arangoish(oneOf=one_of), name='arangoish'))


def test_a_one_of_naming_a_field_the_type_requires_is_refused_in_the_engines_words():
    # A bearer placement alone, so no optional placement reads the required user first
    schema = arangoish([{'type': 'header', 'name': 'authorization', 'value': 'bearer $token'}])
    schema['properties'][1] = {**schema['properties'][1], 'required': True}
    assert 'has a "oneOf" that names $user, a field the type requires - a connection holds one group or another' in str(
        _refused(schema, name='arangoish')
    )


def test_a_login_type_takes_no_one_of():
    refused = str(_refused(login(oneOf=[['user'], ['password']]), name='acme_db'))
    assert 'holds oneOf, which a login type does not take' in refused


#: Placements on one header both parsers take on the arangoish type (members set on it; one
#: set to None left out). The engine's test reads the same lists.
SHARED_HEADER_TAKEN = [
    {'auth': [ARANGO_BASIC, ARANGO_BEARER]},
    {'auth': [ARANGO_BEARER, {**ARANGO_BASIC, 'name': 'Authorization'}]},
]

#: Those both refuse, and the words each is refused in: two placements a connection could write together.
SHARED_HEADER_REFUSED = [
    # Not both optional
    ({'auth': [{**ARANGO_BASIC, 'optional': False}, ARANGO_BEARER]}, 'authorization'),
    ({'auth': [ARANGO_BASIC, {**ARANGO_BEARER, 'optional': False}]}, 'authorization'),
    # No oneOf to keep them apart
    ({'auth': [ARANGO_BASIC, ARANGO_BEARER], 'oneOf': None}, 'authorization'),
    # Gated by the same group
    ({'auth': [ARANGO_BASIC, ARANGO_BASIC]}, 'authorization'),
    ({'auth': [ARANGO_BEARER, {**ARANGO_BEARER, 'value': 'Bearer $token'}]}, 'authorization'),
    # One gated by no group: written whatever group the connection holds
    ({'auth': [ARANGO_BASIC, {**ARANGO_BEARER, 'value': 'bearer $url'}]}, 'authorization'),
    # A group not every field of which the placement reads
    ({'auth': [ARANGO_BASIC, ARANGO_BEARER], 'oneOf': [['user', 'password'], ['token']]}, 'authorization'),
    # Names compared without case
    (
        {
            'auth': [
                {'type': 'header', 'name': 'X-Token', 'value': '$token'},
                {'type': 'header', 'name': 'x-token', 'value': '$user'},
            ]
        },
        'x-token',
    ),
]


@pytest.mark.parametrize('members', SHARED_HEADER_TAKEN)
def test_placements_on_one_header_both_parsers_take_are_read(members):
    ctype = parse_type('arangoish', arangoish(**members))
    assert [(placement.name, placement.shared) for placement in ctype.auth] == [
        ('authorization', True),
        ('authorization', True),
    ]


@pytest.mark.parametrize('members, name', SHARED_HEADER_REFUSED)
def test_placements_on_one_header_both_parsers_refuse_are_refused_in_the_engines_words(members, name):
    refusal = (
        f'has two auth entries that write the header "{name}": two may share a header only when both '
        'are optional and each reads every field of a different "oneOf" group'
    )
    assert refusal in str(_refused(arangoish(**members), name='arangoish'))


def test_a_header_one_placement_writes_is_not_shared():
    ctype = parse_type('arangoish', arangoish([ARANGO_BASIC, {**ARANGO_BEARER, 'name': 'x-token'}]))
    assert [placement.shared for placement in ctype.auth] == [False, False]


def _arango(**values):
    """The arangoish type's two placements, and a field lookup over the values given."""
    ctype = parse_type('arangoish', arangoish())
    return ctype, *ctype.auth, values.get


def test_a_basic_placement_writes_what_requests_sends():
    _ctype, basic, _bearer, _ = _arango()
    written = {
        ('root', 'openSesame'): 'Basic cm9vdDpvcGVuU2VzYW1l',
        # An empty password is a password, as requests writes it
        ('root', ''): 'Basic cm9vdDo=',
        # Latin-1, as requests encodes a str: not UTF-8 (am9zw6k6cMOkc3M=)
        ('josé', 'päss'): 'Basic am9z6Tpw5HNz',
    }
    for (user, password), header in written.items():
        assert basic.write({'user': user, 'password': password}.get) == header
    # A password the connection does not hold at all (the keyring keeps no empty secret) is empty
    assert basic.write({'user': 'root'}.get) == 'Basic cm9vdDo='

    # The very header requests' HTTPBasicAuth would send
    requests_auth = pytest.importorskip('requests.auth')
    for user, password in written:
        assert basic.write({'user': user, 'password': password}.get) == requests_auth._basic_auth_str(user, password)


def test_a_basic_placement_refuses_a_user_it_cannot_write_naming_the_field_never_the_value():
    _ctype, basic, _bearer, _ = _arango()
    with pytest.raises(FieldMissing):
        basic.write({'password': 'pw'}.get)
    with pytest.raises(FieldMissing):
        basic.write({'user': '', 'password': 'pw'}.get)
    for held, field_name, said in (
        ({'user': 'ro:ot', 'password': 'pw'}, 'user', 'user holds a ":"'),
        ({'user': 'r€ot', 'password': 'pw'}, 'user', 'user holds a character outside Latin-1'),
        ({'user': 'root', 'password': 'p€ss'}, 'password', 'password holds a character outside Latin-1'),
    ):
        with pytest.raises(ConnectionFieldError) as refused:
            basic.write(held.get)
        assert refused.value.field == field_name and said in str(refused.value)
        assert held['user'] not in str(refused.value) and held['password'] not in str(refused.value)


def test_an_optional_basic_placement_is_left_out_for_an_empty_user_only():
    _ctype, basic, bearer_placement, _ = _arango()
    for held in ({}, {'user': ''}, {'user': '', 'password': 'pw'}, {'token': 'jwt'}):
        assert basic.left_out(held.get), held
    for held in ({'user': 'root'}, {'user': 'root', 'password': ''}, {'user': 'root', 'password': 'pw'}):
        assert not basic.left_out(held.get), held
    # The bearer one is left out for an empty token, as any optional placement is
    assert bearer_placement.left_out({'user': 'root'}.get)
    assert not bearer_placement.left_out({'token': 'jwt'}.get)


def test_the_relay_writes_the_one_placement_a_connection_holds_on_the_shared_header():
    ctype, *_ = _arango()
    origin = 'https://arango.example:8529'

    basic = render_auth(ctype, Grant('c', 'n', 'arangoish', origin, {'password': 'openSesame'}, (), {'user': 'root'}))
    assert basic.headers == (('authorization', 'Basic cm9vdDpvcGVuU2VzYW1l'),)
    no_password = render_auth(ctype, Grant('c', 'n', 'arangoish', origin, {}, (), {'user': 'root'}))
    assert no_password.headers == (('authorization', 'Basic cm9vdDo='),)
    jwt = render_auth(ctype, Grant('c', 'n', 'arangoish', origin, {'token': 'eyJ.jwt'}, (), {'user': ''}))
    assert jwt.headers == (('authorization', 'bearer eyJ.jwt'),)

    # A user holding ":" is refused as the request is placed, naming the field, never the value
    with pytest.raises(Refused) as refused:
        render_auth(ctype, Grant('c', 'n', 'arangoish', origin, {'password': 'pw'}, (), {'user': 'ro:ot'}))
    assert (refused.value.status, refused.value.code) == (403, 'unsupported_credential')
    assert 'ro:ot' not in str(refused.value) and "arangoish connection's user holds" in str(refused.value)


def test_a_basic_credential_in_base64_is_kept_out_of_the_response_headers():
    ctype, *_ = _arango()
    grant = Grant('c', 'n', 'arangoish', 'https://a.example', {'password': 'openSesame'}, (), {'user': 'root'})
    assert 'cm9vdDpvcGVuU2VzYW1l' in secret_texts(grant, ctype).anywhere


LABEL_TEXT = str(Label('0123456789abcdef0123456789abcdef', 'graph_1'))


@pytest.mark.parametrize(
    'slot, found',
    [
        # A client with no hook writes the label as the user and an empty password
        ('Basic ' + base64.b64encode(f'{LABEL_TEXT}:'.encode('latin-1')).decode('ascii'), LABEL_TEXT),
        ('basic ' + base64.b64encode(f'{LABEL_TEXT}:'.encode('latin-1')).decode('ascii'), LABEL_TEXT),
        # Whatever it puts after the first ":" is no part of the label
        ('Basic ' + base64.b64encode(f'{LABEL_TEXT}:x:y'.encode('latin-1')).decode('ascii'), LABEL_TEXT),
        # Base64 that is not strict, no ":", an empty user, another scheme: no label
        ('Basic !!not-base64!!', None),
        ('Basic ' + base64.b64encode(LABEL_TEXT.encode('latin-1')).decode('ascii'), None),
        ('Basic ' + base64.b64encode(b':pw').decode('ascii'), None),
        (f'bearer {LABEL_TEXT}', None),
        ('Basic', None),
        (None, None),
    ],
)
def test_a_basic_slot_holds_the_label_as_its_user(slot, found):
    _ctype, basic, _bearer, _ = _arango()
    assert basic.slot_text(slot) == found


def test_the_shared_header_finds_the_label_in_whichever_placement_the_client_wrote():
    ctype, _basic, bearer_placement, _ = _arango()
    basic_slot = 'Basic ' + base64.b64encode(f'{LABEL_TEXT}:'.encode('latin-1')).decode('ascii')
    for slot in (basic_slot, f'bearer {LABEL_TEXT}', f'Bearer {LABEL_TEXT}'):
        label, path = label_and_path(ctype, {'authorization': slot}.get, {}.get, '/_api/version')
        assert (label, path) == (LABEL_TEXT, '/_api/version'), slot
    # On a shared header the bearer placement reads its own slot only: a Basic one is not its label
    assert bearer_placement.slot_text(basic_slot) is None


def test_a_connection_holds_exactly_one_one_of_group_and_a_basic_user_it_can_write():
    ctype, *_ = _arango()
    assert one_of_problem(ctype, held_fields({'url': 'u', 'user': 'root', 'password': 'pw'})) is None
    assert one_of_problem(ctype, held_fields({'url': 'u', 'token': 'jwt'})) is None
    assert one_of_problem(ctype, held_fields({'url': 'u', 'user': 'root', 'token': 'jwt'})) == (
        'The arangoish connection holds user and token together: a connection holds exactly one of user or token'
    )
    assert one_of_problem(ctype, held_fields({'url': 'u', 'user': '', 'password': 'pw'})) == (
        'The arangoish connection holds none of user or token: a connection holds exactly one of them'
    )
    assert basic_auth_problem(ctype, {'user': 'root', 'password': ''}) is None
    assert basic_auth_problem(ctype, {'user': 'ro:ot'}) == (
        'user',
        'The arangoish connection\'s user holds a ":", which the user of a Basic credential cannot hold',
    )
    # A type with no oneOf and no Basic placement has nothing to say
    plain = parse_type('acme', bearer())
    assert one_of_problem(plain, ()) is None and basic_auth_problem(plain, {'apikey': 'a:b'}) is None
