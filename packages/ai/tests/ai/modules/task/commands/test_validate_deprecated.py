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
``rrext_validate`` on a config that uses a deprecated field or choice: accepted, with a warning naming it.

A deprecated setting still works where it is in use: validation names it on the warnings list, never on the
errors list. A schema with no deprecated setting gives no such warning.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from ai.common import node_config
from ai.modules.task.commands import cmd_misc
from ai.modules.task.commands.cmd_misc import MiscCommands

PROVIDER = 'rocketride.deprecprobe'

#: An engine-resolved schema with a deprecated selector branch, list entry, array choice, field and group
SCHEMA: Dict[str, Any] = {
    'properties': [
        {
            'name': 'model',
            'path': 'model',
            'type': 'string',
            'title': 'Model',
            'default': 'sonnet-4-6',
            'enum': {
                'opus-4-1': {'title': 'Claude Opus 4.1', 'deprecated': True, 'properties': []},
                'sonnet-4-6': {'title': 'Claude Sonnet 4.6', 'properties': []},
            },
        },
        {
            'name': 'voice',
            'path': 'voice',
            'type': 'string',
            'title': 'Voice',
            'default': 'alloy',
            'enum': [['alloy', 'Alloy'], ['echo', 'Echo', {'deprecated': True}], 'nova'],
        },
        {
            'name': 'tags',
            'path': 'tags',
            'type': 'array',
            'title': 'Tags',
            'item': {
                'type': 'string',
                'enum': [['red', 'Red'], ['green', 'Green', {'deprecated': True}], ['blue', 'Blue']],
            },
        },
        {'name': 'legacyMode', 'path': 'legacyMode', 'type': 'string', 'title': 'Legacy mode', 'deprecated': True},
        {
            'name': 'tuning',
            'title': 'Tuning',
            'deprecated': True,
            'properties': [{'name': 'knob', 'path': 'tuning.knob', 'type': 'integer', 'title': 'Knob'}],
        },
    ],
    'params': [],
    'capabilities': 0,
}

#: A config that uses every deprecated thing SCHEMA declares
USING_ALL = {
    'model': 'opus-4-1',
    'voice': 'echo',
    'tags': ['red', 'green'],
    'legacyMode': 'on',
    'tuning': {'knob': 3},
}

#: The warnings USING_ALL gives, in the schema's order
WARNINGS = [
    'Model: "Claude Opus 4.1" is deprecated',
    'Voice: "Echo" is deprecated',
    'Tags: "Green" is deprecated',
    'Legacy mode is deprecated',
    'Tuning is deprecated',
]


def _without_flags(value: Any) -> Any:
    """SCHEMA with every deprecated flag taken away: the list entries' flags and every "deprecated" member."""
    if isinstance(value, dict):
        return {key: _without_flags(member) for key, member in value.items() if key != 'deprecated'}
    if isinstance(value, list):
        return [_without_flags(member) for member in value if not (isinstance(member, dict) and member == {})]
    return value


PLAIN = _without_flags(copy.deepcopy(SCHEMA))


@pytest.fixture
def served(monkeypatch):
    """The engine serves PROVIDER's schema (SCHEMA unless a test swaps it); the rail serves nothing."""
    holder = {'schema': SCHEMA}

    async def resolve(account_info, pipeline, *, strict=True):
        return {}

    monkeypatch.setattr(cmd_misc.node_store, 'resolve', resolve)
    monkeypatch.setattr(
        node_config, 'getServiceSchema', lambda provider: holder['schema'] if provider == PROVIDER else None
    )
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    return holder


async def _validate(config: Dict[str, Any]) -> Dict[str, Any]:
    """The body ``rrext_validate`` answers for one component of PROVIDER with ``config`` (the single-component form)."""
    conn = MiscCommands.__new__(MiscCommands)
    conn._account_info = None
    conn._server = MagicMock()
    conn._connection_id = 1
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.debug_message = MagicMock()
    conn.verify_permission = MagicMock()
    component = {'id': 'probe_1', 'provider': PROVIDER, 'config': config}
    request = {'arguments': {'pipeline': {'version': 1, 'component': component}}}
    return (await MiscCommands.on_rrext_validate(conn, request))['body']


def _deprecations(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The deprecation warnings of a validate reply."""
    return [warning for warning in body.get('warnings') or [] if warning['message'].endswith(' is deprecated')]


@pytest.mark.asyncio
async def test_a_config_using_deprecated_settings_passes_with_a_warning_naming_each(served):
    body = await _validate(USING_ALL)

    assert body.get('errors') == []
    assert _deprecations(body) == [{'id': 'probe_1', 'message': message} for message in WARNINGS]


@pytest.mark.asyncio
async def test_a_config_using_no_deprecated_setting_gives_no_warning(served):
    body = await _validate({'model': 'sonnet-4-6', 'voice': 'nova', 'tags': ['red']})

    assert body.get('errors') == [] and _deprecations(body) == []


@pytest.mark.asyncio
async def test_an_empty_config_gives_no_warning(served):
    # No default is a deprecated choice, and nothing deprecated holds a value
    body = await _validate({})

    assert body.get('errors') == [] and _deprecations(body) == []


@pytest.mark.asyncio
async def test_a_schema_with_no_flag_gives_no_warning(served):
    served['schema'] = PLAIN

    body = await _validate(USING_ALL)

    assert body.get('errors') == [] and _deprecations(body) == []
