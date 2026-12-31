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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The credential type catalogue: every type the engine parsed, with its fields, and none of the proxy's members."""

import pytest

from ai.connections import catalogue

#: A type as the engine resolves one, with the egress proxy's members beside the catalogue's
RESOLVED = {
    'label': 'Qdrant',
    'description': 'A Qdrant server.',
    'properties': [
        {'name': 'url', 'path': 'url', 'type': 'string', 'required': True},
        {'name': 'apikey', 'path': 'apikey', 'type': 'string', 'secret': True},
        {'name': 'collections', 'path': 'scopes', 'type': 'array', 'items': {'enum': ['a', 'b']}},
    ],
    'origin': '$url',
    'auth': [{'type': 'header', 'name': 'api-key', 'value': '$apikey'}],
    'allow': [{'url': '^/collections/($scopes)$'}],
    'tls': {'ca': '$caCertificate'},
    'test': {'method': 'GET', 'path': '/'},
    'defaultPort': {'http': 6333},
}


def test_the_catalogue_is_every_type_the_engine_parsed(monkeypatch):
    """A type the egress proxy does not serve is still a type a connection can be of."""
    monkeypatch.setattr(
        'ai.credentials.credential_types.load_credential_types',
        lambda: {'qdrant': RESOLVED, 'signed': {'label': 'S'}, 'bad': 'x'},
    )
    monkeypatch.setattr('ai.credentials.credential_types.credential_types', lambda: {})

    assert sorted(catalogue.catalogue_types()) == ['qdrant', 'signed']


def test_a_listed_type_carries_its_fields_and_none_of_the_proxys_members():
    entry = catalogue.listing_entry('qdrant', RESOLVED)

    assert entry == {
        'type': 'qdrant',
        'label': 'Qdrant',
        'description': 'A Qdrant server.',
        'fields': RESOLVED['properties'],
    }
    assert not {'origin', 'auth', 'allow', 'tls', 'test', 'defaultPort', 'scopePatterns'} & set(entry)


def test_a_listed_types_fields_are_copies():
    entry = catalogue.listing_entry('qdrant', RESOLVED)

    entry['fields'][2]['items']['enum'].append('c')
    assert RESOLVED['properties'][2]['items']['enum'] == ['a', 'b']


def test_a_listed_type_is_its_form_and_nothing_an_older_answer_carries_beside_it():
    """An answer's members other than the form's are not read."""
    entry = catalogue.listing_entry('s3', {'scopePatterns': True, 'origin': '$endpoint', 'properties': []})
    assert set(entry) == {'type', 'label', 'description', 'fields'}


def test_field_paths_split_plain_and_secret_fields_with_their_required_flag():
    plain, secret = catalogue.field_paths(RESOLVED)

    assert plain == {'url': True, 'scopes': False}
    assert secret == {'apikey': False}


def test_field_paths_hold_each_credential_modes_fields_by_path_required_in_that_mode():
    """The selector is a plain field; each mode's own fields are listed under ``<mode>.<name>``, once each."""
    from ..credentials.types_fixture import arangoish, field, mode_field, moded

    plain, secret = catalogue.field_paths(arangoish())

    assert plain == {'url': False, 'credentialMode': False, 'basic.user': True}
    assert secret == {'basic.password': False, 'jwt.token': True}
    # A CA field inside a mode is one the commands check too
    ca = {**mode_field('own', 'caCertificate'), 'role': 'ca'}
    schema = moded([field('url')], {'own': [ca, mode_field('own', 'apikey')], 'none': [mode_field('none', 'apikey')]})
    assert catalogue.ca_field_paths(schema) == ['own.caCertificate']
    # The leaves, in the form's order: the selector itself, then its modes' fields
    assert [prop['path'] for prop in catalogue.leaf_fields(schema)] == [
        'url',
        'credentialMode',
        'own.caCertificate',
        'own.apikey',
        'none.apikey',
    ]
    # The listing shows the form as the engine resolved it: the selector holds its modes' fields
    listed = catalogue.listing_entry('moded', schema)['fields']
    assert [prop['path'] for prop in listed] == ['url', 'credentialMode']
    assert list(listed[1]['enum']) == ['own', 'none']


#: The connection types the shipped nodes declare, as the engine parses them
SHIPPED_TYPES = (
    'anthropic',
    'aparavi',
    'apify',
    'arangodb',
    'astra',
    'atlas',
    'aws',
    'azure_blob',
    'bland',
    'brightdata',
    'butterbase',
    'chroma',
    'clickhouse',
    'cognee',
    'cohere',
    'crustdata',
    'dashscope',
    'daytona',
    'deepl',
    'deepseek',
    'discord',
    'elasticsearch',
    'elevenlabs',
    'exa',
    'falkordb',
    'firecrawl',
    'git',
    'github',
    'gmi',
    'gohighlevel',
    'google',
    'guild',
    'hotdata',
    'http',
    'hydradb',
    'landing_ai',
    'laserdata',
    'llamaparse',
    'mariadb',
    'masky',
    'mcp',
    'mem0',
    'memory_redis',
    'microsoft',
    'milvus',
    'minimax',
    'mistral',
    'moonshot',
    'mysql',
    'n8n',
    'nebius',
    'neo4j',
    'notion',
    'ollama',
    'openai',
    'openai_compatible',
    'opensearch',
    'oura',
    'perplexity',
    'pinecone',
    'pipedrive',
    'postgres',
    'qdrant',
    'qianfan',
    'redis',
    'reducto',
    'rime',
    's3',
    'sharepoint',
    'slack',
    'smb',
    'tavily',
    'telegram',
    'tenki',
    'twelvelabs',
    'v0',
    'weaviate',
    'xai',
    'xtrace',
    'zai',
)


def test_the_catalogue_is_empty_without_an_engine(monkeypatch):
    """No engine answered: every connection command fails closed."""
    monkeypatch.setattr('ai.credentials.credential_types.load_credential_types', lambda: {})

    assert catalogue.catalogue_types() == {}


def test_the_shipped_catalogue_is_the_set_the_proxy_serves_today():
    """Pinned on the forms the shipped nodes declare: the engine parses exactly SHIPPED_TYPES, served in full.

    The listing answers every type the engine parsed, whether or not the proxy serves it. Today the two sets are equal,
    so moving the listing here showed no type that was not listed before. The pin is the set of names, not a count, so
    a type added, removed or refused fails here by its name: the day the sets differ is a visible change. The
    connections batch added aparavi, butterbase, git, guild, http, masky, mcp, opensearch, oura, pipedrive and
    telegram. Pinecone and Weaviate became connection types when those two stores took a connection, SMB when its
    node's key moved into a connection, and Google and Microsoft as sign-in connections, Ollama when its server's
    address moved into a connection. One account is one type, whichever nodes use it and however it signs in: AWS (an
    access key), Google (a sign-in, a service account or an API key) and Microsoft (a sign-in or an app registration)
    (80 types).
    """
    # The types come from the engine's parse: a run without it lists none, so this pin is the engine's alone
    pytest.importorskip('rocketlib')
    from ai.credentials.credential_types import credential_types

    parsed = catalogue.catalogue_types()
    served = credential_types()

    assert sorted(parsed) == sorted(SHIPPED_TYPES)
    assert sorted(name for name in parsed if name not in served) == []
