# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The App ID, Installation ID and Default Repository patterns take exactly what the node takes.

Validate, publish and a start check a pipeline's settings by their schema (the Default
Repository), and the connection screen checks the GitHub connection's fields by theirs when
the connection is saved (the App ID and the Installation ID); the node's own readers run at
start and on a call. So each ``pattern`` must refuse every value the node's reader refuses,
and no value it takes, or a value that works is refused, or one that fails is saved. Each
value here goes through both.

Empty text is the one value they read apart: the resolver reads it as no value, so no pattern
judges it, and an empty App ID in an App connection is refused by the node at start.
"""

import json
import re
from pathlib import Path

import pytest
from rocketlib.config import ConfigError
from test.framework.controls import resolved_config

from ._stubs import flat_config, scoped_stubs

SERVICE = Path(__file__).parents[2] / 'src' / 'nodes' / 'tool_github' / 'services.json'

#: Whitespace of both kinds at the ends (the node strips it), signs, zeros and other digits
APP_IDS = [
    '1',
    '123456',
    '+5',
    '007',
    ' 42 ',
    '\t7\n',
    'Iv1.client-id',
    'Iv1 abc',
    '0x10',
    '１２３',
    '<REDACTED>',
    '0',
    '00',
    '-0',
    '+0',
    '-1',
    '-123',
    ' 0 ',
    '\u30000\u3000',
    '0\n',
    '\xa0-5',
]
INSTALLATION_IDS = [
    '',
    '   ',
    '1',
    '7890123',
    '007',
    ' 42 ',
    '\u20005',
    '0',
    '000',
    ' 0 ',
    '-1',
    '+1',
    '1.5',
    '12 34',
    '../x',
    '１２３',
    'https://github.com/settings/installations/456',
    '0x1',
    '1\n',
]
REPOS = [
    '',
    '  ',
    'acme/api',
    ' acme/api ',
    'a/b',
    'A-1_.x/y.z',
    '.x/y',
    'x/.y',
    '..x/y',
    'x/..y',
    '...',
    'acme',
    'acme/',
    '/api',
    'acme/api/',
    'acme//api',
    'acme/../api',
    './api',
    '../api',
    'acme/.',
    'acme/..',
    'acme/.. ',
    'own er/repo',
    'acme/ap i',
    'acmé/api',
    'acme/api\n',
    '\u3000acme/api',
]


def _pattern(setting: str) -> str:
    text = SERVICE.read_text(encoding='utf-8')
    definition = json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))
    return definition['propertyDefinitions'][setting]['pattern']


def _schema_takes(setting: str, value: str) -> bool:
    # Empty text is no value to the resolver: no pattern is asked
    return value == '' or re.search(_pattern(setting), value) is not None


def _node_takes(read) -> bool:
    with scoped_stubs({}):
        from tool_github import node_config

        try:
            read(node_config)
        except ValueError:
            return False
        return True


@pytest.mark.parametrize('value', APP_IDS)
def test_the_app_id_pattern_takes_what_the_node_takes(rsa_private_key_pem, value):
    taken = _node_takes(lambda node_config: node_config._read_app(value, rsa_private_key_pem, ''))
    assert _schema_takes('github.appId', value) is taken


@pytest.mark.parametrize('value', INSTALLATION_IDS)
def test_the_installation_id_pattern_takes_what_the_node_takes(rsa_private_key_pem, value):
    taken = _node_takes(lambda node_config: node_config._read_app('1', rsa_private_key_pem, value))
    assert _schema_takes('github.installationId', value) is taken


@pytest.mark.parametrize('value', REPOS)
def test_the_default_repo_pattern_takes_what_the_node_takes(value):
    taken = _node_takes(lambda node_config: node_config.read_options(flat_config({'defaultRepo': value})))
    assert _schema_takes('github.defaultRepo', value) is taken


@pytest.mark.parametrize('value', ['acme', 'acme/', 'acme/api/extra', 'own er/repo'])
def test_a_call_that_sends_a_malformed_default_repo_is_refused_in_the_settings_words(value):
    """The Default Repository is a call's parameter: a call's own value is held to the same pattern."""
    view = resolved_config('rocketride.tool_github')
    with pytest.raises(ConfigError, match='"defaultRepo" must be a repository in owner/repo form'):
        view.overlay({'defaultRepo': value})
    assert view.overlay({'defaultRepo': ' acme/api '})['defaultRepo'] == ' acme/api '
