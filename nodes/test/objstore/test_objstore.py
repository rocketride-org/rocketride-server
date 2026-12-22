# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The objstore and aws nodes' stored endpoint key pin fills only from a declared plain field of the S3 connection.

A store node's ``stateKey`` pin names the connection field its key takes
(``{=accessKeyId}``). At a run the server fills it from the node's ``s3``
connection, and only from a field the credential type declares and does not
mark secret. The pin here is the stored one from
``testdata/contracts/state_key_pins.json``; the rule is the node's own
``stateKeyRule``, read from this tree's services files through the engine.
"""

import json
from pathlib import Path

import pytest
import rocketlib

from ai.credentials.keyring import AccountRef
from ai.modules.task.state_key import state_key_rule
from ai.modules.task.task_credentials import fill_state_key

#: The two services, both on the one library.
_SERVICES = ('rocketride.objstore', 'rocketride.aws')

#: The repository root (this file is nodes/test/objstore/).
REPO = Path(__file__).resolve().parents[3]

#: The stored pins (testdata/contracts/state_key_pins.json), by case name.
_PINS = {
    case['name']: case
    for case in json.loads((REPO / 'testdata' / 'contracts' / 'state_key_pins.json').read_text(encoding='utf-8'))[
        'cases'
    ]
}

#: An aws node with no url: the pin on the public endpoint.
_PUBLIC = _PINS['aws with no url: the public endpoint']


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definitions of the nodes."""
    for logical_type in _SERVICES:
        definition = rocketlib.getServiceDefinition(logical_type)
        assert definition is not None, f'{logical_type} is not registered with the engine'
        assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
            'type': 's3',
            'properties': [
                's3.endpoint',
                's3.region',
                's3.accessKeyId',
                's3.secretAccessKey',
                's3.sessionToken',
                's3.caCertificate',
            ],
            # S3 puts the bucket in its request path (/<bucket>): one segment
            'scopes': [{'field': 'buckets', 'segment': True}],
        }, 'the engine reads another tree'


def _connection(provider, origin, **fields):
    """A keyring row as the server holds it: its origin and its plain fields."""
    return AccountRef(
        row_id='row-1', scope='user', provider=provider, name='Store', origin=origin, fields=fields, scopes={}
    )


def test_a_type_that_marked_the_access_key_id_secret_gets_no_key(monkeypatch):
    from ai.modules.task import task_credentials

    types = dict(task_credentials.load_credential_types())
    s3 = dict(types['s3'])
    s3['properties'] = [
        {**prop, 'secret': True} if prop.get('path') == 'accessKeyId' or prop.get('name') == 'accessKeyId' else prop
        for prop in s3.get('properties') or []
    ]
    types['s3'] = s3
    monkeypatch.setattr(task_credentials, 'load_credential_types', lambda: types)
    case = _PUBLIC

    key = fill_state_key(
        case['pin'],
        _connection('s3', case['connection']['origin'], accessKeyId='AKIAIOSFODNN7EXAMPLE'),
        state_key_rule(case['service']),
    )

    assert key is None


def test_a_pin_names_only_a_declared_plain_field():
    case = _PUBLIC
    connection = _connection('s3', case['connection']['origin'], accessKeyId='AKIAIOSFODNN7EXAMPLE')
    rule = state_key_rule(case['service'])

    # A field the type does not declare, or one it declares secret, fills nothing: no key at all
    assert fill_state_key({'key': '/{=notAField}', 'store': ['.amazonaws.com']}, connection, rule) is None
    assert fill_state_key({'key': '/{=secretAccessKey}', 'store': ['.amazonaws.com']}, connection, rule) is None
    # And a malformed pin is no key
    for pin in (None, 'x', {'key': '', 'store': []}):
        assert fill_state_key(pin, connection, rule) is None
    # A pin with no store takes the store the rule makes (the run-start form of a url set
    # from a variable): it gives exactly the key the stored pin with its store gives, never more
    converted = fill_state_key(
        {'key': '/{=accessKeyId}', 'store': ['.amazonaws.com', '.amazonaws.com.cn']}, connection, rule
    )
    assert converted == '/AKIAIOSFODNN7EXAMPLE'
    assert fill_state_key({'key': '/{=accessKeyId}'}, connection, rule) == converted
