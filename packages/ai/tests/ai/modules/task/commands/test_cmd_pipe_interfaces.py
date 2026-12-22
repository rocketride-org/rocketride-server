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

"""The interfaces answer for a LIVE control describes one spec throughout.

``_interfaces_of_control`` reads the catalog (two awaits) to answer. A
restart can put another spec on the control while it does: the answer must
still be one agent's, its interfaces, sources, name and parameters all from
the spec the control held when the answer began.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import ai.modules.task.interfaces as interfaces_module
from ai.common.parameters import describe_parameters
from ai.modules.task.commands.cmd_pipe import DeployPipeCommands

#: The spec the control holds when the answer begins, and the one a restart puts on it meanwhile
OLD = {'schema': 2, 'name': 'Old name', 'components': [{'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {}}]}
NEW = {
    'schema': 2,
    'name': 'New name',
    'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}],
}


class _Control:
    """A live control; a restart replaces ``pipeline`` and the owner while the answer is being built."""

    address = 'acme.docBrain.chat_1'

    def __init__(self, rung: str = 'spec', version=None) -> None:
        self.pipeline = OLD
        self.rung = rung
        self.owner_id = 'team-1'
        # The publication version it serves (None for a pipeline its caller sent)
        self.version = version
        # The nodes its spec resolved at its start: none from the rail
        self.nodes = {}
        self.platform_nodes = {}


def _catalog_reads(monkeypatch, control: _Control) -> list:
    """Stand-ins for the two catalog reads: they record the spec they were given, and the first one lets a restart land."""
    seen: list = []

    async def interfaces(pipeline, developer_id, pipe_id, lookup):
        seen.append(('interfaces', pipeline))
        # The restart: another spec, another rung's owner
        control.pipeline = NEW
        control.rung = 'spec'
        control.owner_id = 'someone-else'
        control.version = None
        return {'chat_1': {'kind': 'chat'}}

    async def sources(pipeline, developer_id, pipe_id, lookup):
        seen.append(('sources', pipeline))
        return {'chat_1': {}}

    monkeypatch.setattr(interfaces_module, 'pipe_interfaces', interfaces)
    monkeypatch.setattr(interfaces_module, 'pipe_sources', sources)
    return seen


def _renames(monkeypatch, team: dict, name: str) -> None:
    """The first catalog read also lands a new name for ``team`` in the reader's session."""
    read = interfaces_module.pipe_interfaces

    async def interfaces(*args):
        team['name'] = name
        return await read(*args)

    monkeypatch.setattr(interfaces_module, 'pipe_interfaces', interfaces)


@pytest.mark.asyncio
async def test_a_live_interfaces_answer_describes_one_spec_though_a_restart_lands_mid_answer(monkeypatch):
    """Interfaces, sources, name and parameters all come from the spec the control held when the answer began."""
    control = _Control()
    seen = _catalog_reads(monkeypatch, control)

    body = await DeployPipeCommands._interfaces_of_control(MagicMock(), control)

    assert [pipeline for _, pipeline in seen] == [OLD, OLD]
    assert body['name'] == 'Old name'
    assert body['parameters'] == describe_parameters(OLD)
    assert (body['address'], body['rung'], body['version']) == ('acme.docBrain', 'spec', None)


@pytest.mark.asyncio
async def test_a_live_team_runs_answer_names_the_team_it_began_with(monkeypatch):
    """The rung and its team are read with the spec, not after the catalog reads."""
    control = _Control(rung='team')
    _catalog_reads(monkeypatch, control)

    # The reader's own names for teams are read with them: a refresh of the session renames the team meanwhile
    conn = DeployPipeCommands.__new__(DeployPipeCommands)
    team = {'id': 'team-1', 'name': 'Development'}
    conn._account_info = SimpleNamespace(userId='user-1', organization={'id': 'org-1', 'teams': [team]})
    _renames(monkeypatch, team, 'Renamed')
    body = await conn._interfaces_of_control(control)

    assert (body['rung'], body['teamId'], body['handle']) == ('team', '=team/team-1', '@Development')


@pytest.mark.asyncio
async def test_a_live_publication_runs_answer_names_the_version_it_serves(monkeypatch):
    """A live control of a publication reports the version it serves, read with the spec; a sent run's is None."""
    control = _Control(rung='team', version=3)
    _catalog_reads(monkeypatch, control)

    conn = DeployPipeCommands.__new__(DeployPipeCommands)
    team = {'id': 'team-1', 'name': 'Development'}
    conn._account_info = SimpleNamespace(userId='user-1', organization={'id': 'org-1', 'teams': [team]})
    body = await conn._interfaces_of_control(control)

    assert (body['rung'], body['version'], body['teamId']) == ('team', 3, '=team/team-1')
