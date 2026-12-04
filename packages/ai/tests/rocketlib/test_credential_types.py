# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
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

"""``getCredentialTypes(custom)``: the credential types, resolved by the engine, the one parser of them.

The egress proxy and the server read the types here: the shared ones of
``nodes/src/nodes/core/services.credentials.json``, the ones a node declares
for itself, and those of a call's custom services. These run inside the
engine (``engine.exe -m pytest``), against the real registry.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip('engLib')

from rocketlib import IJson, getCredentialTypes  # noqa: E402

#: The engine's types as the egress tests read them outside the engine (``types_fixture.py``).
SNAPSHOT = Path(__file__).resolve().parents[1] / 'ai' / 'egress' / 'credential_types.json'

#: The providers of the egress catalog, ported to services.credentials.json.
PORTED = (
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
    'milvus',
)


def _types(custom: list = ()) -> dict:
    return IJson.toDict(getCredentialTypes(list(custom)))


def _custom(name: str, credentials: dict) -> dict:
    """A custom service whose credentials block is the given one."""
    return {
        'title': name,
        'protocol': f'{name}://',
        'path': f'nodes.{name}',
        'prefix': name,
        'register': 'filter',
        'node': 'python',
        'classType': ['text'],
        'capabilities': [],
        'lanes': {'text': ['text']},
        'propertyDefinitions': {
            f'{name}.url': {'type': 'string', 'title': 'Server'},
            f'{name}.apikey': {'type': 'string', 'title': 'Key', 'secret': True},
        },
        'properties': [],
        'icon': 'data:image/svg+xml;base64,PHN2Zy8+',
        'credentials': credentials,
    }


def _declared(name: str, kind: str) -> dict:
    """A custom service that declares the type ``kind`` for itself."""
    return _custom(
        name,
        {
            'type': kind,
            'label': 'Own',
            'properties': [f'{name}.url', f'{name}.apikey'],
            'origin': '$url',
            'auth': [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        },
    )


def test_the_egress_tests_snapshot_is_what_the_engine_resolves():
    """
    The snapshot the egress tests run on cannot drift from ``services.credentials.json``.

    It is exactly what the engine answers with no custom services: the
    shared types, and none a node declares for itself yet. Rewritten with
    ``json.dumps(types, indent='\\t', sort_keys=True) + '\\n'`` (LF) from
    this test's ``_types()``.
    """
    snapshot = json.loads(SNAPSHOT.read_text(encoding='utf-8'))
    assert snapshot == _types(), f'{SNAPSHOT.name} differs from what the engine resolves: rewrite it'


def test_every_ported_provider_is_a_type():
    types = _types()
    assert set(PORTED) <= set(types)
    for name in PORTED:
        kind = types[name]
        assert kind['type'] == name
        assert kind['label'] and isinstance(kind['description'], str)
        # An origin, or the regions a connection picks among (R269)
        assert (kind.get('origin') or kind.get('regions')) and kind['auth']
        # Every field is expanded: a name and the path its value is kept under
        assert all(field['name'] and field['path'] for field in kind['properties'])


def test_a_type_comes_back_resolved():
    types = _types()

    openai = types['openai']
    assert openai['origin'] == 'https://api.openai.com'
    assert openai['auth'] == [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
    assert (openai['clientBase'], openai['usage'], openai['includeUsage']) == ('/v1', 'openai', True)
    (apikey,) = openai['properties']
    assert (apikey['name'], apikey['path'], apikey['type'], apikey['secret']) == ('apikey', 'apikey', 'string', True)
    assert apikey['required'] is True

    # An OpenAI-compatible server may take no key: its own apikey, not required, in a placement left out without one
    compatible = types['openai_compatible']
    assert compatible['auth'] == [
        {'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey', 'optional': True}
    ]
    url, key = compatible['properties']
    assert (url['path'], url['required']) == ('url', True)
    assert (key['name'], key['path'], key['secret'], key['title']) == ('apikey', 'apikey', True, 'API key')
    assert 'required' not in key

    qdrant = types['qdrant']
    assert qdrant['origin'] == '$url'
    assert [field['path'] for field in qdrant['properties']] == ['url', 'apikey', 'scopes', 'caCertificate']
    assert qdrant['properties'][2]['type'] == 'array'
    # A keyless Qdrant: the key is not required, and its placement is left out without one
    assert qdrant['properties'][1]['secret'] is True and 'required' not in qdrant['properties'][1]
    assert qdrant['auth'] == [{'type': 'header', 'name': 'api-key', 'value': '$apikey', 'optional': True}]
    # A private CA, trusted beside the usual roots; no switch that turns the check off
    assert qdrant['tls'] == {'ca': '$caCertificate'}
    # Its own collections only (the cluster's listing would name every collection on it), and the version at /
    assert qdrant['allow'] == [{'url': '^/collections/($scopes)(/|$)'}, {'url': '^/$', 'method': 'GET'}]
    assert qdrant['deny'] == [
        {'url': '^/collections/[^/]+/points/(recommend|discover)(/|$)'},
        {'url': '^/collections/[^/]+/points/(search/groups|query/batch|query/groups)(/|$)'},
        {'url': '^/collections/[^/]+/(shards/[^/]+/)?snapshots(/|$)'},
        {'url': '^/collections/[^/]+/[^%]*%'},
    ]
    assert 'usage' not in qdrant

    assert types['discord_gateway']['auth'] == [
        {'type': 'frame', 'pointer': '/d/token', 'value': '$token', 'when': {'/op': [2, 6]}}
    ]
    # Pipedrive's token goes in a header, never the URL; its host is the company's own (R269)
    assert types['pipedrive']['auth'] == [{'type': 'header', 'name': 'x-api-token', 'value': '$apikey'}]
    assert (types['pipedrive']['origin'], types['pipedrive']['hostLabels']) == ('https://$company.pipedrive.com', 1)
    assert types['anthropic']['auth'] == [{'type': 'header', 'name': 'x-api-key', 'value': '$apikey'}]


def test_the_login_types_come_back_resolved():
    """The database login types (plan §18 R75): a protocol, a host and port, a user and a read-only one."""
    types = _types()
    for name in ('postgres', 'mysql', 'mariadb'):
        kind = types[name]
        assert (kind['type'], kind['protocol']) == (name, name)
        assert kind['origin'] == {'host': '$host', 'port': '$port'}
        assert kind['auth'] == [{'type': 'login', 'user': '$user', 'password': '$password'}]
        assert kind['tiers'] == {'read': {'user': '$readUser', 'password': '$readPassword'}}
        # postgres alone takes options (libpq's PGOPTIONS; MySQL has no startup options)
        assert [field['path'] for field in kind['properties']] == [
            'host',
            'port',
            'user',
            'password',
            'readUser',
            'readPassword',
            'sslmode',
            'sslrootcert',
            'sslcert',
            'sslkey',
            'sslpassword',
            *(['options', 'targetSessionAttrs'] if name == 'postgres' else []),
            'scopes',
        ]
        # None of the HTTP lane's members
        assert not {'allow', 'deny', 'bodyTargets', 'usage', 'includeUsage', 'clientBase'} & set(kind)
    assert [types[name]['label'] for name in ('postgres', 'mysql', 'mariadb')] == ['PostgreSQL', 'MySQL', 'MariaDB']


def test_a_type_a_custom_service_declares_is_seen_by_its_call_only():
    seen = _types([_declared('types_own', 'types_own')])
    assert seen['types_own']['label'] == 'Own'
    assert [field['path'] for field in seen['types_own']['properties']] == ['url', 'apikey']
    assert 'openai' in seen
    assert 'types_own' not in _types()


def test_an_optional_placement_reading_a_required_field_is_refused_by_the_engine():
    declared = _declared('types_optional', 'types_optional')
    declared['propertyDefinitions']['types_optional.apikey']['required'] = True
    declared['credentials']['auth'][0]['optional'] = True
    with pytest.raises(Exception, match='reads \\$apikey, a field the type requires'):
        getCredentialTypes([declared])

    # Not required, it loads
    loose = _declared('types_loose', 'types_loose')
    loose['credentials']['auth'][0]['optional'] = True
    assert _types([loose])['types_loose']['auth'][0]['optional'] is True


def test_a_type_with_regions_carries_the_region_field_the_engine_adds():
    """R269: the regions in place of an origin, and the connection's region field after the type's own."""
    regions = [
        {'id': 'eu', 'label': 'Europe', 'origin': 'https://eu.example.com/v1'},
        {'id': 'us', 'label': 'United States', 'origin': 'https://us.example.com/v1'},
    ]
    regional = _custom(
        'types_regional',
        {
            'type': 'types_regional',
            'label': 'Regional',
            'properties': ['types_regional.apikey'],
            'regions': regions,
            'auth': [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        },
    )
    kind = _types([regional])['types_regional']
    assert 'origin' not in kind and kind['regions'] == regions
    assert [field['path'] for field in kind['properties']] == ['apikey', 'region']
    assert kind['properties'][1] == {
        'name': 'region',
        'path': 'region',
        'type': 'string',
        'title': 'Region',
        'enum': [['eu', 'Europe'], ['us', 'United States']],
        'default': 'eu',
    }


def _grpc(name: str, kind: str, service: str) -> dict:
    """A custom service that declares the gRPC type ``kind`` for itself, serving ``service``."""
    declared = _declared(name, kind)
    declared['credentials']['transport'] = 'grpc'
    declared['credentials']['grpcServices'] = [service]
    declared['credentials']['auth'] = [
        {'type': 'header', 'name': 'authorization', 'value': '$apikey', 'encoding': 'base64'}
    ]
    return declared


#: The service the shipped milvus type serves.
MILVUS_SERVICE = 'milvus.proto.milvus.MilvusService'


def test_a_grpc_type_reaches_the_proxy_with_its_transport_services_and_encoding():
    # A service of its own: the shipped milvus type's is milvus's alone (R306)
    resolved = _types([_grpc('types_grpc', 'types_grpc', 'fixture.grpc.v1.Own')])['types_grpc']
    assert resolved['transport'] == 'grpc'
    assert resolved['grpcServices'] == ['fixture.grpc.v1.Own']
    assert resolved['auth'][0]['encoding'] == 'base64'

    # and the proxy serves it as the engine resolved it
    from ai.egress.credential_types import parse_type

    ctype = parse_type('types_grpc', resolved)
    assert (ctype.transport, ctype.grpc_services, ctype.auth[0].encoding) == (
        'grpc',
        ('fixture.grpc.v1.Own',),
        'base64',
    )


@pytest.mark.parametrize(
    'change, match',
    [
        ({'transport': 'grpc'}, 'lists no "grpcServices"'),
        ({'grpcServices': ['pkg.S']}, 'only a type whose transport is grpc has'),
        (
            {
                'transport': 'grpc',
                'grpcServices': ['pkg.S'],
                'auth': [{'type': 'query', 'name': 'k', 'value': '$apikey'}],
            },
            'takes its credential in headers only',
        ),
    ],
)
def test_a_grpc_type_the_relay_cannot_serve_is_refused_by_the_engine(change, match):
    declared = _declared('types_badgrpc', 'types_badgrpc')
    declared['credentials'].update(change)
    with pytest.raises(Exception, match=match):
        getCredentialTypes([declared])


def test_a_custom_service_that_redeclares_a_shared_type_is_refused():
    with pytest.raises(Exception, match='declared by the shared file'):
        getCredentialTypes([_declared('types_again', 'openai')])


def test_a_type_claiming_a_shipped_grpc_types_service_is_refused_and_the_shipped_type_stands():
    """R306: the proxy leaves out every type that claims a service another claims, so a claim took milvus out."""
    from ai.egress.credential_types import CredentialTypes

    with pytest.raises(
        Exception,
        match=(
            'The credential type types_claim declared by the custom service types_claim '
            r'claims the gRPC service milvus\.proto\.milvus\.MilvusService which the shared type milvus in'
        ),
    ):
        getCredentialTypes([_grpc('types_claim', 'types_claim', MILVUS_SERVICE)])

    # The shipped type stands, and the proxy's table still serves its streams by it
    types = _types()
    assert 'types_claim' not in types
    assert types['milvus']['grpcServices'] == [MILVUS_SERVICE]
    assert CredentialTypes.from_mapping(types).for_grpc_service(MILVUS_SERVICE).name == 'milvus'


def test_a_type_taking_a_shipped_types_name_is_refused_and_the_shipped_type_stands():
    """R306: a node's type never replaces a shipped one, gRPC or HTTP."""
    with pytest.raises(Exception, match='The credential type milvus is declared by the shared file'):
        getCredentialTypes([_grpc('types_milvus', 'milvus', 'fixture.grpc.v1.Own')])
    with pytest.raises(Exception, match='The credential type openai is declared by the shared file'):
        getCredentialTypes([_declared('types_openai', 'openai')])

    types = _types()
    assert (types['milvus']['label'], types['milvus']['grpcServices']) == ('Milvus', [MILVUS_SERVICE])
    assert types['openai']['label'] == 'OpenAI'


def test_a_new_grpc_type_on_its_own_service_loads_beside_the_shipped_one():
    """R306: no collision, nothing refused; the proxy's table serves both, each by its own service."""
    from ai.egress.credential_types import CredentialTypes

    types = _types([_grpc('types_fresh', 'types_fresh', 'fixture.grpc.v1.Fresh')])
    table = CredentialTypes.from_mapping(types)
    assert table.for_grpc_service('fixture.grpc.v1.Fresh').name == 'types_fresh'
    assert table.for_grpc_service(MILVUS_SERVICE).name == 'milvus'
    assert table.refusal('types_fresh') is None and table.refusal('milvus') is None


def test_two_custom_services_declaring_one_type_are_both_refused_naming_both():
    with pytest.raises(Exception, match='types_a and the custom service types_b'):
        getCredentialTypes([_declared('types_a', 'types_twice'), _declared('types_b', 'types_twice')])


def test_a_reference_carries_no_declaration_of_its_own():
    """A custom service that references a shared type adds nothing to the types."""
    referencing = _custom('types_ref', {'type': 'qdrant', 'scopes': [{'field': 'collection'}]})
    assert _types([referencing]) == _types()
