# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved GitHub pipe converts onto its connection only where the connection applies.

A PAT node with no credentialMap holds no token now (its GitHub connection does): a
pipe saved with one converts with the token dropped and a notice that names no value,
an old-profile pipe included. A pipe with a credentialMap keeps its token, which serves
the repositories no row names, and gets no notice: its ``legacy.dropped`` entry is
conditional (``{"key": "token", "when": {"credentialMap": [null]}}``). A GitHub App pipe
is not changed. These run the real converter over the node's real schema and definition
(the engine's, read from this tree's services.json).
"""

import json

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'tool_github'

#: A literal token a pipe might have stored: never named by the convert.
_TOKEN = 'ghp_sentinel_saved_token_0123456789'

_NOTICE = 'tool_github no longer holds a personal access token without a credential map'

_ROWS = [{'credentialRepository': 'acme/*', 'credentialValue': '${ROCKETRIDE_GITHUB_ACME_TOKEN}'}]


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    credentials = definition.get('credentials') or {}
    assert credentials.get('type') == 'github', 'the engine reads another tree'


def _convert(config):
    """Convert one tool_github component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'tool_github_1', 'provider': _LOGICAL_TYPE, 'name': 'GitHub', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _noticed(result) -> bool:
    return any(message.startswith(_NOTICE) for message in _messages(result.warnings))


def test_a_current_pat_pipe_without_a_map_loses_its_token_with_a_notice_naming_no_value():
    result, converted = _convert({'pat': {'token': _TOKEN}, 'defaultRepo': 'acme/api', 'readOnly': True})

    assert not result.errors
    assert _TOKEN not in json.dumps(converted)
    assert converted.get('defaultRepo') == 'acme/api' and converted.get('readOnly') is True
    assert _noticed(result)
    assert all(_TOKEN not in message for message in _messages(result.warnings))


def test_the_old_example_converts_without_its_token():
    # The node's example.pipe as it shipped: the token flat at the root, a variable's
    old = {
        'type': 'tool_github',
        'token': '${ROCKETRIDE_GITHUB_TOKEN}',
        'defaultRepo': 'rocketride-org/rocketride-server',
        'readOnly': True,
    }
    result, converted = _convert(old)

    assert not result.errors
    assert 'ROCKETRIDE_GITHUB_TOKEN' not in json.dumps(converted)
    assert converted.get('defaultRepo') == 'rocketride-org/rocketride-server'
    assert _noticed(result)


def test_an_old_profile_pipe_without_a_map_loses_its_token_with_the_notice():
    result, converted = _convert({'profile': 'default', 'default': {'authType': 'pat', 'token': _TOKEN}})

    assert not result.errors
    assert _TOKEN not in json.dumps(converted)
    assert _noticed(result)


def test_a_current_map_pipe_keeps_its_token_and_gets_no_notice():
    config = {'pat': {'token': _TOKEN}, 'credentialMap': _ROWS, 'defaultRepo': 'acme/api'}
    result, converted = _convert(json.loads(json.dumps(config)))

    assert not result.errors
    assert converted == config
    assert not _noticed(result)


def test_an_old_profile_map_pipe_keeps_its_token():
    old = {'profile': 'default', 'default': {'authType': 'pat', 'token': _TOKEN, 'credentialMap': _ROWS}}
    result, converted = _convert(old)

    assert not result.errors
    assert _TOKEN in json.dumps(converted)
    assert converted.get('credentialMap') == _ROWS
    assert not _noticed(result)


def test_a_github_app_pipe_is_not_changed():
    config = {'authType': 'app', 'app': {'appId': '123', 'installationId': '456'}, 'defaultRepo': 'acme/api'}
    result, converted = _convert(json.loads(json.dumps(config)))

    assert not result.errors
    assert converted == config
    assert not _noticed(result)
