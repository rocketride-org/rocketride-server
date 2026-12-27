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

"""The default a caller is told for a parameter whose declared default is a deprecated choice."""

import pytest
import rocketlib

from ai.common import node_config, parameters

#: A model selector whose declared default is a deprecated branch; each branch carries a voice parameter whose
#: declared default is a deprecated choice. The params descriptors carry values only, as the engine writes them
SPEAKER = {
    'properties': [
        {
            'name': 'model',
            'path': 'model',
            'type': 'string',
            'default': 'opus-4-1',
            'enum': {
                branch: {
                    'title': branch,
                    **({'deprecated': True} if branch == 'opus-4-1' else {}),
                    'properties': [
                        {
                            'name': 'voice',
                            'path': f'{branch}.voice',
                            'type': 'string',
                            'default': 'echo',
                            'enum': [['alloy', 'Alloy'], ['echo', 'Echo', {'deprecated': True}], ['nova', 'Nova']],
                        }
                    ],
                }
                for branch in ('opus-4-1', 'sonnet-4-6', 'haiku-4-5')
            },
        }
    ],
    'params': [
        {'field': 'model', 'type': 'string', 'enum': ['haiku-4-5', 'opus-4-1', 'sonnet-4-6'], 'default': 'opus-4-1'},
        *(
            {'field': f'{branch}.voice', 'type': 'string', 'enum': ['alloy', 'echo', 'nova'], 'default': 'echo'}
            for branch in ('opus-4-1', 'sonnet-4-6', 'haiku-4-5')
        ),
    ],
    'capabilities': 0,
}


@pytest.fixture
def catalog(monkeypatch):
    """The resolver answers for rocketride.speaker from SPEAKER."""

    def resolve(provider, config):
        if provider != 'rocketride.speaker':
            raise rocketlib.ConfigError(f'The service {provider} was not found')
        return rocketlib.resolveConfig(SPEAKER, config)

    monkeypatch.setattr(node_config, 'resolve_node_config', resolve)


def _described(config, parameter_map):
    """The parameters a caller is told of one speaker component, by public name."""
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'speaker_1',
        'components': [{'id': 'speaker_1', 'provider': 'rocketride.speaker', 'config': config}],
        'parameters': parameter_map,
    }
    return {entry['name']: entry['default'] for entry in parameters.describe_parameters(pipeline)}


def test_a_selectors_default_is_its_first_choice_that_is_not_deprecated(catalog):
    assert _described({}, {'model': 'speaker_1.model'}) == {'model': 'sonnet-4-6'}


def test_a_leaf_of_the_selected_branch_tells_the_default_the_node_runs_with(catalog):
    assert _described({'model': 'haiku-4-5'}, {'voice': 'speaker_1.haiku-4-5.voice'}) == {'voice': 'alloy'}


def test_a_leaf_of_a_branch_the_config_does_not_select_tells_the_same_rule(catalog):
    # A call may select that branch with its own parameters: the default it then runs with
    assert _described({'model': 'haiku-4-5'}, {'voice': 'speaker_1.sonnet-4-6.voice'}) == {'voice': 'alloy'}


def test_a_stored_deprecated_choice_is_the_default_a_caller_is_told(catalog):
    assert _described({'model': 'opus-4-1', 'opus-4-1': {'voice': 'echo'}}, {'model': 'speaker_1.model'}) == {
        'model': 'opus-4-1'
    }
