# =============================================================================
# MIT License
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

"""
The node test framework's connection: a node under test names it in its config.

The runner asks the server which nodes of the test pipeline take a connection (a validation lists one entry per
node whose ``credentials`` declaration applies), adds one connection of each such type under the type's standard
name (``types`` gives it) and a suffix of the run's own, and writes that name as the first key of each such node's
config. A node the validation does not list gets no connection. A stand-in client records each call, so these run
without a server.
"""

import asyncio
import uuid
from typing import Any, Dict, List

import pytest

from .framework import runner as runner_module
from .framework.discovery import NodeTestConfig
from .framework.runner import NodeTestRunner

#: The node under test: an Anthropic model node whose test adds a connection from the environment.
ANTHROPIC = NodeTestConfig(
    node_name='llm_anthropic',
    provider='rocketride.llm_anthropic',
    service_file='services.json',
    credentials={'type': 'anthropic', 'label': 'Anthropic', 'properties': ['anthropic.apikey']},
    connection={'secretFields': {'apikey': 'key-under-test'}},
)

#: The name the runner gives the Anthropic connection when its run's suffix is ``abc123``
NAME = 'Anthropic test abc123'


@pytest.fixture
def fixed_suffix(monkeypatch):
    """Make the run's suffix ``abc123``, so a connection's name is known."""
    monkeypatch.setattr(runner_module.uuid, 'uuid4', lambda: uuid.UUID('abc12300000000000000000000000000'))


class _Credentials:
    """The ``client.credentials`` stand-in: answers ``types`` and records every call."""

    def __init__(self, calls: List[tuple]) -> None:
        self._calls = calls
        self.kinds: List[Dict[str, Any]] = [
            {'type': 'anthropic', 'label': 'Anthropic', 'standardName': 'Anthropic'},
            {'type': 'sharepoint', 'label': 'SharePoint (app)', 'standardName': 'SharePoint app'},
        ]

    async def types(self) -> List[Dict[str, Any]]:
        self._calls.append(('types',))
        return self.kinds

    async def create(self, **kwargs: Any) -> Dict[str, Any]:
        self._calls.append(('create', kwargs))
        return {'id': f'conn-{len(self._calls)}', 'name': kwargs['name'], 'type': kwargs['type']}

    async def use(self, *args: Any) -> Dict[str, Any]:
        self._calls.append(('use', args))
        return {}

    async def delete(self, connection_id: str) -> None:
        self._calls.append(('delete', connection_id))


class _Client:
    """The client stand-in: a validation that lists the given nodes as taking a connection."""

    def __init__(self, entries: List[Dict[str, Any]]) -> None:
        self.calls: List[tuple] = []
        self.credentials = _Credentials(self.calls)
        self._entries = entries

    async def validate(self, pipeline: Dict[str, Any] = None, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append(('validate', pipeline))
        return {'errors': [], 'warnings': [], 'credentials': self._entries}

    def get_account_info(self) -> Dict[str, Any]:
        return {'organization': {'developerId': 'dev'}}


def _entry(node: str, kind: str = 'anthropic', label: str = 'Anthropic') -> Dict[str, Any]:
    """A validation's entry for a node that takes a connection and names none."""
    return {
        'node': node,
        'type': kind,
        'label': label,
        'name': None,
        'status': 'unbound',
        'reason': 'no_connection_name',
    }


def _pipeline(*components: Dict[str, Any]) -> Dict[str, Any]:
    return {'schema': 2, 'project_id': 'p-1', 'source': 'webhook_1', 'components': list(components)}


def _node(node_id: str, config: Dict[str, Any]) -> Dict[str, Any]:
    return {'id': node_id, 'provider': ANTHROPIC.provider, 'config': config}


def _connect(client: _Client, pipeline: Dict[str, Any]) -> NodeTestRunner:
    runner = NodeTestRunner(client, ANTHROPIC)
    asyncio.run(runner._connect_nodes(pipeline))
    return runner


def _called(client: _Client, name: str) -> List[tuple]:
    return [call for call in client.calls if call[0] == name]


def test_the_node_under_test_names_its_connection_first_in_its_config_and_nothing_calls_use(fixed_suffix):
    llm = _node('llm_1', {'model': 'claude-opus-4-5'})
    client = _Client([_entry('llm_1')])

    _connect(client, _pipeline({'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}, llm))

    assert list(llm['config']) == ['connection', 'model']
    assert llm['config']['connection'] == NAME
    assert _called(client, 'use') == []


def test_the_connection_is_created_under_the_standard_name_and_the_runs_suffix_from_the_test_connection(
    fixed_suffix,
):
    client = _Client([_entry('llm_1')])

    _connect(client, _pipeline(_node('llm_1', {})))

    created = [call[1] for call in _called(client, 'create')]
    assert created == [
        {
            'type': 'anthropic',
            'scope': 'user',
            'name': NAME,
            'fields': {},
            'secret_fields': {'apikey': 'key-under-test'},
        }
    ]


def test_each_run_names_its_connection_with_a_suffix_of_its_own():
    """A connection the test account already holds under the standard name, or another run's, is never met."""
    names = []
    for _run in range(2):
        llm = _node('llm_1', {})
        _connect(_Client([_entry('llm_1')]), _pipeline(llm))
        names.append(llm['config']['connection'])

    assert names[0] != names[1] and all(name.startswith('Anthropic test ') for name in names)


def test_a_type_with_no_standard_name_is_named_by_its_id_and_another_such_type_is_never_read(fixed_suffix):
    """The server answers ``standardName: None`` for a type whose label makes no valid name."""
    client = _Client([_entry('llm_1')])
    client.credentials.kinds = [
        {'type': 'anthropic', 'label': '***', 'standardName': None},
        {'type': 'sharepoint', 'label': '???', 'standardName': None},
    ]
    llm = _node('llm_1', {})

    try:
        _connect(client, _pipeline(llm))
    except TypeError as error:
        pytest.fail(f'a type with no standard name stopped the run: {error}')

    assert llm['config'] == {'connection': 'anthropic test abc123'}


def test_a_node_the_validation_does_not_list_gets_no_connection():
    # Its service declares a credential, but its when does not hold for its config
    llm = _node('llm_1', {'model': 'claude-opus-4-5'})
    client = _Client([])

    _connect(client, _pipeline(llm))

    assert 'connection' not in llm['config']
    assert _called(client, 'create') == []
    assert _called(client, 'use') == []


def test_two_nodes_of_one_type_share_one_connection(fixed_suffix):
    first, second = _node('llm_1', {}), _node('llm_2', {})
    client = _Client([_entry('llm_1'), _entry('llm_2')])

    _connect(client, _pipeline(first, second))

    [(_, created)] = _called(client, 'create')
    assert created['name'] == NAME
    assert first['config'] == {'connection': NAME}
    assert second['config'] == {'connection': NAME}


def test_teardown_deletes_the_connection_it_added():
    client = _Client([_entry('llm_1')])
    runner = _connect(client, _pipeline(_node('llm_1', {})))

    asyncio.run(runner.teardown())

    assert len(_called(client, 'delete')) == 1


def test_tests_of_one_connection_type_share_one_xdist_group():
    # Every test of one type adds a connection of that type for one person: such tests run one at a time, on one
    # worker
    group = getattr(runner_module, 'connection_group', None)
    assert callable(group), 'the framework has no connection_group'

    assert group(ANTHROPIC) == 'connection-anthropic'
    assert group(NodeTestConfig(node_name='webhook', provider='rocketride.webhook', service_file='s.json')) is None


def test_what_the_test_connection_allows_reaches_the_connection_it_adds():
    """A test connection's scopes are the map the connection is created with: every model, for a model node's test."""
    node = NodeTestConfig(
        node_name='llm_anthropic',
        provider='rocketride.llm_anthropic',
        service_file='services.json',
        credentials=ANTHROPIC.credentials,
        connection={'secretFields': {'apikey': 'key-under-test'}, 'scopes': {'model': '*'}},
    )
    client = _Client([_entry('llm_1')])

    asyncio.run(NodeTestRunner(client, node)._connect_nodes(_pipeline(_node('llm_1', {}))))

    [(_, created)] = _called(client, 'create')
    assert created.get('scopes') == {'model': '*'}
