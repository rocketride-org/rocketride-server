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
still be one agent's, its interfaces, sources, permission, name and parameters all from
the spec the control held when the answer began.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import ai.modules.task.interfaces as interfaces_module
from ai.common.parameters import describe_parameters
from ai.modules.task.commands.cmd_pipe import DeployPipeCommands
from ai.modules.task.task_control import AppPipeRef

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

    def __init__(self, rung: str = 'spec', by_reference=None) -> None:
        self.pipeline = OLD
        self.rung = rung
        self.owner_id = 'team-1'
        self.by_reference = by_reference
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
        return {'chat_1': {'kind': 'chat'}}

    async def sources(pipeline, developer_id, pipe_id, lookup):
        seen.append(('sources', pipeline))
        return {'chat_1': {}}

    async def permission(pipeline, lookup):
        seen.append(('permission', pipeline))
        return 'read'

    monkeypatch.setattr(interfaces_module, 'pipe_interfaces', interfaces)
    monkeypatch.setattr(interfaces_module, 'pipe_sources', sources)
    monkeypatch.setattr(interfaces_module, 'pipe_permission', permission)
    return seen


@pytest.mark.asyncio
async def test_a_live_interfaces_answer_describes_one_spec_though_a_restart_lands_mid_answer(monkeypatch):
    """Interfaces, sources, permission, name and parameters all come from the spec the control held when the answer began."""
    control = _Control()
    seen = _catalog_reads(monkeypatch, control)

    body = await DeployPipeCommands._interfaces_of_control(MagicMock(), control)

    assert [pipeline for _, pipeline in seen] == [OLD, OLD, OLD]
    assert body['permission'] == 'read'
    assert body['name'] == 'Old name'
    assert body['parameters'] == describe_parameters(OLD)
    assert (body['address'], body['rung'], body['version']) == ('acme.docBrain', 'spec', None)


@pytest.mark.asyncio
async def test_a_live_team_runs_answer_names_the_team_it_began_with(monkeypatch):
    """The rung and its team are read with the spec, not after the catalog reads."""
    control = _Control(rung='team')
    _catalog_reads(monkeypatch, control)

    body = await DeployPipeCommands._interfaces_of_control(MagicMock(), control)

    assert (body['rung'], body['teamId']) == ('team', 'team-1')


@pytest.mark.asyncio
async def test_a_run_of_an_apps_own_pipe_names_the_app_version_it_was_loaded_from(monkeypatch):
    """A by-reference run is a spec run like any other, so only ``app`` tells a caller it runs an app's pipe."""
    ref = AppPipeRef(app_id='store.viewer', version=3, path='viewer-ui/pipelines/summarize.pipe', project_id='p')
    _catalog_reads(monkeypatch, _Control())

    own = await DeployPipeCommands._interfaces_of_control(MagicMock(), _Control())
    apps = await DeployPipeCommands._interfaces_of_control(MagicMock(), _Control(by_reference=ref))

    assert 'app' not in own
    assert apps['rung'] == 'spec'
    assert apps['app'] == {'appId': 'store.viewer', 'pipe': 'viewer-ui/pipelines/summarize.pipe', 'version': 3}
