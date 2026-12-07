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

import copy
import json
from pathlib import Path

import pytest

from ai.egress import credential_types as module
from ai.egress.credential_types import (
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
    check_connection_origin,
    credential_types,
    forget_credential_types,
    host_labels,
    load_credential_types,
    normalize_connection_fields,
    parse_type,
    placed_fields,
    scope_pattern_refusal,
    sending_fields,
    trimmed_placed_fields,
    trimmed_secrets,
)

from .types_fixture import (
    ARANGO_BASIC,
    ARANGO_BEARER,
    BEARER,
    LOGIN,
    LOGIN_FIELDS,
    REGIONS,
    arangoish,
    bearer,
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
#: personal access token, a Slack bot's Web API, and Microsoft Graph as an app for the users a connection lists.
THIRD_DELIVERY = {'elasticsearch', 'github', 'slack', 'microsoft_users'}


def test_the_engines_types_are_the_22_providers_those_added_since_the_login_types_and_the_tools_and_all_parse():
    types = fixture_types()
    assert {t.name for t in types} == (
        PORTED | ADDED | LOGIN_TYPES | API_KEY_TOOLS | DATABASE_APIS | REGION_TOOLS | DELIVERED | THIRD_DELIVERY
    )
    assert {t.name for t in types if t.protocol} == LOGIN_TYPES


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


# ==== Optional placements ===============================================================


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


@pytest.mark.parametrize('members, refusal', SCOPE_LISTING_REFUSED)
def test_a_scope_listing_member_both_parsers_refuse_is_refused_in_the_engines_words(members, refusal):
    assert refusal in str(_refused(_scoped_type(**members)))


def test_a_grpc_type_takes_no_scope_listing():
    assert 'has the transport grpc, which has no "scopeListing"' in str(_refused(_grpc(scopeListing='')))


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
    # customOrigin
    'reducto': {'customEndpoint'},
    'google_storage': {'customEndpoint'},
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


@pytest.mark.parametrize('port, refusal', DEFAULT_PORT_REFUSED)
def test_a_default_port_both_parsers_refuse_is_refused_in_the_engines_words(port, refusal):
    assert refusal in str(_refused(bearer(defaultPort=port)))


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


def test_the_types_whose_old_nodes_read_an_endpoint_from_the_environment_take_a_custom_one():
    for name in ('google_storage', 'twelvelabs', 'reducto'):
        assert fixture_types().get(name).custom_origin_field == 'customEndpoint'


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


@pytest.mark.parametrize('key', ['authorize', 'token', 'refresh'])
@pytest.mark.parametrize('value', [['google'], [], {}, 7])
def test_an_oauth_flow_named_by_anything_but_text_is_refused(key, value):
    _refused({**bearer(), key: value}, match=f'{key} names .*, which is no OAuth flow')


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
    'xtrace.orgId': 'header',
    'astra.url': 'origin',
    'azure_blob.endpoint': 'origin',
    'chroma.url': 'origin',
    'cognee.url': 'origin',
    'dashscope.url': 'origin',
    'elasticsearch.url': 'origin',
    'milvus.url': 'origin',
    'openai_compatible.url': 'origin',
    'qdrant.url': 'origin',
    's3.endpoint': 'origin',
    'google_storage.customEndpoint': 'customOrigin',
    'hotdata.customEndpoint': 'customOrigin',
    'hydradb.customEndpoint': 'customOrigin',
    'reducto.customEndpoint': 'customOrigin',
    'twelvelabs.customEndpoint': 'customOrigin',
    'llamaparse.customEndpoint': 'customOrigin',
    'xtrace.customEndpoint': 'customOrigin',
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


def test_xtrace_reaches_production_by_default_and_writes_the_org_id_from_a_plain_field():
    xtrace = fixture_types().get('xtrace')
    assert xtrace.fields == ('apikey', 'orgId', 'customEndpoint', 'region')
    assert xtrace.region(None).id == 'production'
    # the org id is required and plain; the key alone is secret
    properties = {prop['name']: prop for prop in fixture_schemas()['xtrace']['properties']}
    assert properties['orgId'].get('required') is True and not properties['orgId'].get('secret')
    assert properties['apikey'].get('secret') is True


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


def test_a_type_with_regions_takes_no_frame_placement_since_a_frame_socket_opens_at_a_fixed_origin():
    frame = {'type': 'frame', 'pointer': '/d/token', 'when': {'/op': [2]}, 'value': '$apikey'}
    schema = regional()
    schema['auth'] = [frame]
    _refused(schema, match='frame has a fixed origin, not regions')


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


def test_a_grpc_test_names_a_service_its_type_serves():
    # CodeRabbit on #3705: the gRPC relay finds a call's type by its service; another reaches none
    _refused(_grpc(test={'grpc': '/other.Service/Ping'}), match='names the gRPC service other.Service')
    parse_type('milvusish', _grpc(test={'grpc': '/milvus.proto.milvus.MilvusService/Connect'}))


# ==== A scoped test reaches only a target the connection grants (R374) =================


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


def _head_scope(allow):
    """A scoped store type with the given allow rules, its test HEAD on the target."""
    return kind(BEARER, scoped=True, allow=allow, test={'method': 'HEAD', 'path': '/$scope'})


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


@pytest.mark.parametrize('timeouts, refusal', TIMEOUTS_REFUSED)
def test_a_timeouts_form_both_parsers_refuse_is_refused_in_the_engines_words(timeouts, refusal):
    assert refusal in str(_refused(bearer(timeouts=timeouts)))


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


@pytest.mark.parametrize('protocol, connect, refusal', LOGIN_TIMEOUTS_REFUSED)
def test_a_login_connect_timeout_at_or_past_its_budget_is_refused_in_the_engines_words(protocol, connect, refusal):
    assert refusal in str(_refused(login(protocol, timeouts={'connect': connect}), name='acme_db'))


# ==== The hosts a labelled tunnel may reach (R295) ======================================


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


@pytest.mark.parametrize('connect, refusal', CONNECT_REFUSED)
def test_a_connect_form_both_parsers_refuse_is_refused_in_the_engines_words(connect, refusal):
    assert refusal in str(_refused(bearer(connect=connect)))


# ==== A Basic credential, and a type a connection holds one way of (graph_arango) ====

#: The Basic member every row below varies: the arangoish type's user and password.
_USER_PASSWORD = {'user': '$user', 'password': '$password'}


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


@pytest.mark.parametrize('entry, refusal', BASIC_REFUSED)
def test_a_basic_placement_both_parsers_refuse_is_refused_in_the_engines_words(entry, refusal):
    assert refusal in str(_refused(arangoish([entry], oneOf=None), name='arangoish'))


def test_an_optional_basic_placement_reads_no_field_the_type_requires():
    schema = arangoish([ARANGO_BASIC], oneOf=None)
    schema['properties'][1] = {**schema['properties'][1], 'required': True}
    assert 'is optional, but its value reads user, which the type requires' in str(_refused(schema, name='arangoish'))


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


@pytest.mark.parametrize('members, name', SHARED_HEADER_REFUSED)
def test_placements_on_one_header_both_parsers_refuse_are_refused_in_the_engines_words(members, name):
    refusal = (
        f'has two auth entries that write the header "{name}": two may share a header only when both '
        'are optional and each reads every field of a different "oneOf" group'
    )
    assert refusal in str(_refused(arangoish(**members), name='arangoish'))
