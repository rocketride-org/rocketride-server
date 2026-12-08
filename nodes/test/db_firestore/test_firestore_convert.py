# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Firestore pipe converts onto a ``firestore`` connection, its key dropped with a notice, or is refused (ADC).

The node now reaches Firestore on a connection holding a service account's
key; it holds no key and no authentication mode. A pipe saved with a key in
the node converts: the key and the mode are dropped (the key never quoted),
and the notice says to make the connection from that key file, that the
node's Project ID names the project (and is no longer read from the key), and
that FIRESTORE_EMULATOR_HOST no longer reroutes the node. A pipe saved with
Application Default Credentials (the engine host's own identity) is refused,
in tool_gcs's words (Rod's ruling, 2026-12-03). These run the real converter
over the node's real schema and definition (the engine's, read from this
tree's services.json).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'db_firestore'

#: The node's refusal of a pipe saved with ADC.
ADC_REFUSED = (
    "this node used the engine host's own Google credentials (ADC), which a node no longer holds; "
    'create a Firestore connection with a service account key and choose it (Settings > Agent Connections)'
)

#: A key file as the old node's upload stored it: a data URL of the JSON.
_KEY = 'data:application/json;base64,eyJ0eXBlIjogInNlcnZpY2VfYWNjb3VudCIsICJwcml2YXRlX2tleSI6ICJrIn0='


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'firestore',
        'properties': ['firestore.serviceAccountKey'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one db_firestore component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'firestore_1', 'provider': _LOGICAL_TYPE, 'name': 'Firestore', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


@pytest.mark.parametrize('auth_type', ['adc', ' ADC '])
def test_a_pipe_that_stored_adc_is_refused_in_so_many_words(auth_type):
    result, _ = _convert({'authType': auth_type, 'projectId': 'acme-prod', 'collection': 'orders'})

    assert _messages(result.errors) == [ADC_REFUSED]


def test_a_pipe_saved_before_the_conversion_with_no_auth_type_ran_on_adc_and_is_refused():
    """ADC was authType's default, never written: a key file stored with no authType was ignored for ADC."""
    result, kept = _convert({'serviceAccountKey': _KEY, 'projectId': 'acme-prod', 'collection': 'orders'})

    assert _messages(result.errors) == [ADC_REFUSED]
    # Refused, the pipe is left as saved
    assert kept.get('serviceAccountKey') == _KEY


def test_a_current_pipe_with_no_auth_type_is_not_judged_by_the_old_default():
    """No signal of a pipe saved before the conversion: it cannot be told from a new one (refused at start)."""
    result, _ = _convert({'projectId': 'acme-prod', 'collection': 'orders'})

    assert not result.errors


def test_a_service_account_pipe_drops_its_key_says_what_to_do_and_keeps_its_project():
    saved = {
        'authType': 'service_account',
        'serviceAccountKey': _KEY,
        'projectId': 'acme-prod',
        'database': 'orders-db',
        'collection': 'orders',
    }
    result, kept = _convert(saved)

    assert not result.errors
    messages = _messages(result.warnings)
    notice = [message for message in messages if 'signed in to Google Cloud with service_account' in message]
    assert len(notice) == 1
    # Where the key goes, the project it reaches, and the emulator variable that no longer reroutes
    for words in ('Firestore connection from that key file', "node's Project ID", 'FIRESTORE_EMULATOR_HOST'):
        assert words in notice[0], words
    # The key and the mode leave the node; the project, the database and the collection stay
    assert 'serviceAccountKey' not in kept and 'authType' not in kept
    assert (kept.get('projectId'), kept.get('database'), kept.get('collection')) == ('acme-prod', 'orders-db', 'orders')
    # The key's text is never quoted in a message
    assert all(_KEY not in message and 'eyJ0eXBl' not in message for message in messages)


def test_a_pipe_with_no_project_is_told_to_set_it_from_the_key_file():
    result, kept = _convert({'authType': 'service_account', 'serviceAccountKey': _KEY, 'collection': 'orders'})

    assert not result.errors
    assert 'serviceAccountKey' not in kept and not kept.get('projectId')
    assert any("set it to the key file's project_id" in message for message in _messages(result.warnings))


def test_a_converted_pipe_converts_again_without_a_word():
    """The project stays on the node, and no rule names it: a converted pipe is not warned at every start (R322)."""
    result, kept = _convert({'projectId': 'acme-prod', 'database': 'orders-db', 'collection': 'orders'})

    assert not result.errors and not result.warnings
    assert kept == {'projectId': 'acme-prod', 'database': 'orders-db', 'collection': 'orders'}
