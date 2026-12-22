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

"""One connection type per kind of key: one Google Cloud service account key, one AWS access key, entered once.

Every Python node that signs in with a Google Cloud service account's key takes a ``google_cloud``
connection, and every one that signs AWS requests with an access key takes an ``aws`` connection, so
one key serves every node that can use it. The engine refuses a type whose declarers' forms differ
(``test_credential_types.test_every_declarer_of_a_shared_type_resolves_alone_to_the_same_form``
checks each declarer resolves to the same form). These run inside the engine, against the real
registry and the node tree beside it.
"""

from __future__ import annotations

import pytest

pytest.importorskip('engLib')

from rocketlib import IJson, getCredentialTypes, getServiceDefinition  # noqa: E402

#: The nodes that sign in with a Google Cloud service account's key
GOOGLE_CLOUD_NODES = (
    'rocketride.db_firestore',
    'rocketride.tool_gcs',
    'rocketride.tool_vertex_search',
    'rocketride.tool_gmail_app',
    'rocketride.tool_drive_app',
    'rocketride.tool_docs_app',
    'rocketride.tool_calendar_app',
    'rocketride.tool_sheets_app',
)

#: The nodes that sign AWS requests with an access key (the C++ S3 source keeps its own type: see its services file)
AWS_NODES = ('rocketride.llm_bedrock',)

#: The types each of those keys was entered under, one per product
PER_PRODUCT_TYPES = ('firestore', 'google_storage', 'google_sheets', 'vertex_search', 'bedrock')


def _types() -> dict:
    """Every registered type's form, as the engine resolves it."""
    return IJson.toDict(getCredentialTypes([]))


def _block(provider: str) -> dict:
    """A node's ``credentials`` block as its services file declares it; empty for a node the engine does not know."""
    try:
        definition = getServiceDefinition(provider) or {}
    except Exception:
        definition = {}
    block = definition.get('credentials')
    return block if isinstance(block, dict) else {}


def _fields(kind: str) -> dict:
    """A type's fields by path, in the form's order; empty for a type the engine does not know."""
    return {field['path']: field for field in (_types().get(kind) or {}).get('properties', [])}


def test_every_node_that_takes_a_google_cloud_key_takes_one_google_cloud_connection():
    taken = {provider: (_block(provider).get('type'), _block(provider).get('label')) for provider in GOOGLE_CLOUD_NODES}
    assert taken == {provider: ('google_cloud', 'Google Cloud') for provider in GOOGLE_CLOUD_NODES}


def test_every_node_that_takes_an_aws_key_takes_one_aws_connection():
    taken = {provider: (_block(provider).get('type'), _block(provider).get('label')) for provider in AWS_NODES}
    assert taken == {provider: ('aws', 'AWS') for provider in AWS_NODES}


def test_the_google_cloud_form_is_the_key_and_cloud_storages_own_endpoint():
    """The key, then the optional endpoint Cloud Storage nodes send the key's token to, and that endpoint's CA."""
    fields = _fields('google_cloud')
    assert list(fields) == ['serviceAccountKey', 'storageEndpoint', 'storageCaCertificate']
    key = fields['serviceAccountKey']
    assert key['secret'] is True and key['required'] is True and key['format'] == 'textarea'
    assert not fields['storageEndpoint'].get('required') and not fields['storageEndpoint'].get('secret')
    assert fields['storageCaCertificate']['role'] == 'ca' and not fields['storageCaCertificate'].get('required')


def test_the_aws_form_is_an_access_key_and_an_optional_session_token():
    """The key ID is plain (AWS shows it; it names the key), its secret and a session token are secret."""
    fields = _fields('aws')
    assert list(fields) == ['accessKeyId', 'secretAccessKey', 'sessionToken']
    assert fields['accessKeyId']['required'] is True and not fields['accessKeyId'].get('secret')
    assert fields['secretAccessKey']['required'] is True and fields['secretAccessKey']['secret'] is True
    assert fields['sessionToken']['secret'] is True and not fields['sessionToken'].get('required')


def test_no_type_is_left_for_one_product_of_those_keys():
    assert not set(PER_PRODUCT_TYPES) & set(_types())


def _scoped(providers) -> list:
    """What a connection of these services' one type may narrow, as the ``types`` answer joins it across them."""
    from ai.modules.task.connection_scopes import described, entry_settings, merged
    from rocketlib import getServiceSchema

    settings = []
    for provider in providers:
        definition = getServiceDefinition(provider) or {}
        entry = {**IJson.toDict(getServiceSchema(provider)), 'title': definition.get('title')}
        entry['classType'] = definition.get('classType')
        entry['credentials'] = definition.get('credentials')
        settings.extend(entry_settings(provider, entry)[1])
    return described(merged(settings))


def test_each_service_keeps_what_its_connection_may_narrow_on_the_one_type():
    """Scopes stay per service: a Google Cloud connection narrows Cloud Storage's buckets, an AWS one Bedrock's models."""
    assert _scoped(GOOGLE_CLOUD_NODES) == [
        {'field': 'bucketName', 'kind': 'text', 'title': 'Bucket Name', 'segment': True}
    ]
    (model,) = _scoped(AWS_NODES)
    assert model['field'] == 'model' and model['kind'] == 'choice' and model['choices']
    assert {(choice['service'], choice['serviceKind']) for choice in model['choices']} == {
        ('rocketride.llm_bedrock', 'llm')
    }
