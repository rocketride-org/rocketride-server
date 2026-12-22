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

"""
A service's ``credentials`` block, as a client receives it, carries the block's ``when``.

A node takes a connection when its service declares a credentials block and that block's ``when``, if any,
holds for the node's config. The engine's resolved block carries the type, its form and the scopes; the server
adds the ``when`` its definition authors, so a client decides without a round trip. A block with no ``when``
carries none. Both answers: the list (summaries) and one node (its full entry), for a node the engine serves
itself and for one the rail serves.
"""

from __future__ import annotations

import pytest

from ai.account import node_deploy
from ai.common import node_summary
from ai.modules.task import services_catalog

#: The ``when`` the gated node's definition authors: a connection only while its own key is empty
WHEN = {'apikey': [None]}


@pytest.fixture
def engine(monkeypatch):
    """
    The engine's own nodes: ``gated`` declares a credentials block with a ``when``, ``plain`` one without.

    The listing is the engine's resolved entry (no ``when``, as services.cpp publishes it); the definition is the
    one the node authors.
    """
    monkeypatch.setattr(services_catalog, '_engine_listing', None)

    async def list_nodes(account_info):
        return {}

    monkeypatch.setattr(node_deploy, 'list_nodes', list_nodes)

    def entry(kind):
        return {
            'title': kind.title(),
            'protocol': f'{kind}://',
            'capabilities': 0,
            'properties': [{'name': 'apikey', 'path': 'apikey', 'type': 'string'}],
            'credentials': {'type': kind, 'label': kind.title(), 'properties': [], 'scopes': ['chat']},
        }

    listing = {'services': {'gated': entry('gated'), 'plain': entry('plain')}, 'version': 3}
    authored = {
        'gated': {'protocol': 'gated://', 'credentials': {'type': 'gated', 'scopes': ['chat'], 'when': WHEN}},
        'plain': {'protocol': 'plain://', 'credentials': {'type': 'plain', 'scopes': ['chat']}},
    }
    monkeypatch.setattr(services_catalog, 'getServiceDefinitions', lambda custom, internal: listing)
    monkeypatch.setattr(services_catalog, 'getServiceDefinition', lambda name: authored.get(name.lower()))
    return authored


async def _answer(name):
    """The body ``rrext_services`` answers for one node, as a client gets it."""
    from unittest.mock import MagicMock

    from ai.modules.task.commands.cmd_misc import MiscCommands

    conn = MiscCommands.__new__(MiscCommands)
    conn._account_info = None
    conn.build_response = lambda request, body=None: {'body': body}
    conn.debug_message = MagicMock()
    return (await MiscCommands.on_rrext_services(conn, {'arguments': {'service': name}}))['body']


# ==== A node the engine serves itself ======================================================


@pytest.mark.asyncio
async def test_the_one_node_answer_carries_the_blocks_when(engine):
    answer = await _answer('gated')

    assert answer['credentials'].get('when') == WHEN
    # The rest of the block is the engine's, as it was
    assert answer['credentials']['type'] == 'gated' and answer['credentials']['scopes'] == ['chat']


@pytest.mark.asyncio
async def test_the_one_node_answer_of_a_block_with_no_when_carries_none(engine):
    answer = await _answer('plain')

    assert 'credentials' in answer and 'when' not in answer['credentials']


@pytest.mark.asyncio
async def test_the_list_carries_the_blocks_when_and_none_for_a_block_without(engine):
    services = (await services_catalog.get_summary(None))['services']

    assert services['gated']['credentials'] == {'type': 'gated', 'label': 'Gated', 'scopes': ['chat'], 'when': WHEN}
    assert services['plain']['credentials'] == {'type': 'plain', 'label': 'Plain', 'scopes': ['chat']}


# ==== A node the rail serves =================================================================


def test_a_summary_keeps_the_resolved_blocks_when():
    entry = {
        'title': 'Gated',
        'protocol': 'gated://',
        'credentials': {'type': 'gated', 'label': 'Gated', 'properties': [], 'when': WHEN},
    }

    assert node_summary.summary_of(entry, None)['credentials'] == {'type': 'gated', 'label': 'Gated', 'when': WHEN}


def _gated_definition(name, when):
    """A definition the engine has not loaded, declaring a form of its own and, when given, a ``when``."""
    block = {'type': f'{name}key', 'properties': [f'{name}.apikey']}
    if when is not None:
        block['when'] = when
    return {
        'title': 'When Probe',
        'protocol': f'{name}://',
        'path': f'nodes.{name}',
        'prefix': name,
        'register': 'filter',
        'node': 'python',
        'classType': ['text'],
        'capabilities': [],
        'lanes': {'text': ['text']},
        'propertyDefinitions': {
            f'{name}.apikey': {'type': 'string', 'title': 'Key', 'secret': True},
            f'{name}.mode': {
                'type': 'string',
                'title': 'Mode',
                'default': 'connection',
                'enum': ['connection', 'none'],
            },
        },
        'properties': [f'{name}.mode'],
        'credentials': block,
    }


def test_the_engines_expansion_of_a_rail_definition_carries_its_when():
    # The entry node_store keeps for a rail node, and its summary, both from the engine's expansion
    definition = _gated_definition('when_probe_gated', {'mode': ['connection']})

    entry = node_summary.engine_entry(definition)
    summary = node_summary.summary_from_definition(definition, None)

    assert entry['credentials'].get('when') == {'mode': ['connection']}
    assert summary['credentials'].get('when') == {'mode': ['connection']}


def test_the_engines_expansion_of_a_rail_definition_with_no_when_carries_none():
    definition = _gated_definition('when_probe_plain', None)

    entry = node_summary.engine_entry(definition)
    summary = node_summary.summary_from_definition(definition, None)

    assert 'when' not in entry['credentials'] and 'when' not in summary['credentials']
