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

import pytest

from ai.egress import credential_types as module
from ai.egress.credential_types import (
    CredentialType,
    CredentialTypeError,
    CredentialTypes,
    FieldMissing,
    Template,
    allowed_scopes,
    check_connection_origin,
    credential_types,
    forget_credential_types,
    load_credential_types,
    parse_type,
)

from .types_fixture import BEARER, bearer, field, fixture_schemas, fixture_types, kind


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


#: The types added since: object stores signed at the proxy, and Microsoft Graph through a token trade.
ADDED = {'s3', 'azure_blob', 'microsoft'}

#: The API-key types added for the egress proxy's tools (R290): search, scraping, data, documents, video, calls, apps.
API_KEY_TOOLS = {'exa', 'tavily', 'crustdata', 'firecrawl', 'apify', 'reducto', 'twelvelabs', 'bland', 'v0'}


def test_the_engines_types_are_the_22_providers_the_proxy_served_before_and_those_added_since_and_all_parse():
    assert {t.name for t in fixture_types()} == PORTED | ADDED | API_KEY_TOOLS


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
    assert types.get('zai').client_base == '/api/paas/v4'
    assert types.get('anthropic').auth[0].name == 'x-api-key' and types.get('anthropic').usage == 'anthropic'
    assert types.get('gemini').auth[0].name == 'x-goog-api-key' and types.get('gemini').usage == 'gemini'
    assert types.get('pipedrive').auth[0].kind == 'query' and types.get('pipedrive').auth[0].name == 'api_token'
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
    assert [t.name for t in types if any(p.optional for p in t.auth)] == ['openai_compatible']
    # bytes only, as before, and the types added since
    assert {t.name for t in types if not t.usage} == {
        'cohere',
        'rime',
        'elevenlabs',
        'discord',
        'discord_gateway',
        'qdrant',
        'pipedrive',
        *ADDED,
        *API_KEY_TOOLS,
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
            ('^/v1\\.3/(indexes|tasks|analyze)$', {'POST'}),
            ('^/v1\\.3/tasks/[^/]+$', {'GET'}),
            ('^/v1\\.3/indexes/[^/]+$', {'DELETE'}),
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
    assert ctype.fields == ('apikey',)
    # a key, no scopes, no usage parser, no body targets, no signer or token trade
    assert not ctype.scoped and not ctype.usage and not ctype.include_usage and not ctype.body_targets
    assert ctype.signing is None and ctype.token_flow is None
    # only the calls its node makes: an allow list, each rule a path and its method, and no deny list
    assert ctype.rules.enforced and ctype.rules.deny == ()
    assert [
        (rule.url, set(rule.methods), rule.headers, rule.query, rule.query_names) for rule in ctype.rules.allow
    ] == [(url, methods, (), (), None) for url, methods in allow]


def test_only_openai_has_stream_usage_asked_for():
    assert [t.name for t in fixture_types() if t.include_usage] == ['openai']


def test_the_discord_gateway_takes_its_token_in_identify_and_resume_only():
    gateway = fixture_types().get('discord_gateway')
    (frame,) = gateway.frames
    assert (frame.pointer, frame.when, gateway.origin) == ('/d/token', (('/op', (2, 6)),), 'https://gateway.discord.gg')


def test_qdrant_has_scopes_and_an_allow_list_naming_them():
    qdrant = fixture_types().get('qdrant')
    assert qdrant.scoped and qdrant.rules.enforced
    assert qdrant.fields == ('url', 'apikey', 'scopes')
    assert qdrant.rules.allow[0].url == '^/collections/($scopes)(/|$)'
    assert not fixture_types().get('openai').rules.enforced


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
    # no other type names a target in a body
    assert [t.name for t in fixture_types() if t.body_targets] == ['qdrant']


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
        ({'allow': [{'url': '^/(a)\\1'}]}, 'linear time'),
        ({'allow': [{'url': '^/(?=a)'}]}, 'linear time'),
        ({'allow': [{'url': '^/(unclosed'}]}, 'linear time'),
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
