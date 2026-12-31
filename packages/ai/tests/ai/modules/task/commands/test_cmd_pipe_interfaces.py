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

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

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

    def __init__(self, rung: str = 'spec', version=None, by_reference=None, run_kind='dev') -> None:
        self.pipeline = OLD
        self.rung = rung
        self.owner_id = 'team-1'
        # The publication version it serves (None for a pipeline its caller sent)
        self.version = version
        self.by_reference = by_reference
        self.run_kind = run_kind
        # The nodes its spec resolved at its start: none from the rail
        self.nodes = {}
        self.platform_nodes = {}
        self.box_nodes = {}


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

    async def permission(pipeline, lookup):
        seen.append(('permission', pipeline))
        return 'read'

    monkeypatch.setattr(interfaces_module, 'pipe_interfaces', interfaces)
    monkeypatch.setattr(interfaces_module, 'pipe_sources', sources)
    monkeypatch.setattr(interfaces_module, 'pipe_permission', permission)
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


@pytest.mark.asyncio
async def test_a_run_now_of_a_personal_publication_is_told_from_a_sent_pipeline(monkeypatch):
    """Both are on @me with no version; ``runKind`` tells them apart (the MCP server feeds only the sent one)."""
    _catalog_reads(monkeypatch, _Control())

    sent = await DeployPipeCommands._interfaces_of_control(MagicMock(), _Control(rung='me'))
    fired = await DeployPipeCommands._interfaces_of_control(MagicMock(), _Control(rung='me', run_kind='deploy'))

    assert (sent['version'], sent['runKind']) == (None, 'dev')
    assert (fired['version'], fired['runKind']) == (None, 'deploy')


@pytest.mark.asyncio
async def test_a_run_of_an_apps_own_pipe_names_the_app_version_it_was_loaded_from(monkeypatch):
    """A by-reference run is on @me with no version, like a pipeline the caller sent, so only ``app`` tells a caller it runs an app's pipe."""
    ref = AppPipeRef(app_id='store.viewer', version=3, path='viewer-ui/pipelines/summarize.pipe', project_id='p')
    _catalog_reads(monkeypatch, _Control())

    own = await DeployPipeCommands._interfaces_of_control(MagicMock(), _Control())
    apps = await DeployPipeCommands._interfaces_of_control(MagicMock(), _Control(rung='me', by_reference=ref))

    assert 'app' not in own
    assert (apps['rung'], apps['version']) == ('me', None)
    assert apps['app'] == {'appId': 'store.viewer', 'pipe': 'viewer-ui/pipelines/summarize.pipe', 'version': 3}


# ---- a published pipe's answer: its permission is the most its nodes can do ------------------------

#: What the catalog declares for each shipped node the published specs below name
CATALOG = {
    'rocketride.reader': {'permission': 'read'},
    'rocketride.writer': {'permission': 'write'},
    'rocketride.wiper': {'permission': 'destructive'},
    # A shipped node whose service declares nothing, or a value the engine would refuse
    'rocketride.silent': {},
    'rocketride.odd': {'permission': 'admin'},
    # A user-published node that marks itself read: its author's word, never trusted
    'acme.reader': {'permission': 'read'},
    'reader': {'permission': 'read'},
}


def _published(monkeypatch, *providers: str):
    """A caller and a ``cmd_pipe`` stand-in whose ``@me`` publication of ``acme.docBrain`` pins a spec of ``providers``.

    The resolution, the rail's node resolution and the catalog lookup are the stand-ins; the
    permission (``pipe_permission``, ``node_permission``) is the real rule.
    """
    import ai.modules.task.node_store as node_store
    import ai.modules.task.services_catalog as services_catalog

    artifact = {
        'schema': 2,
        'components': [{'id': f'node_{i}', 'provider': provider, 'config': {}} for i, provider in enumerate(providers)],
    }

    async def resolve(account_info, pipeline, *, strict=True):
        return {}

    def lookup_in(nodes):
        async def lookup(provider):
            return CATALOG.get(provider)

        return lookup

    monkeypatch.setattr(node_store, 'resolve', resolve)
    monkeypatch.setattr(services_catalog, 'lookup_in', lookup_in)

    resolution = SimpleNamespace(
        pin=SimpleNamespace(rung='me', version=4, deployment=SimpleNamespace(team=None)),
        target=SimpleNamespace(address=SimpleNamespace(developer_id='acme', pipe_id='docBrain')),
        artifact=artifact,
        control=None,
    )
    commands = MagicMock()
    commands._account_info = SimpleNamespace(userId='user-1', organization={'id': 'org-1', 'teams': []})
    commands._server.resolve_target = AsyncMock(return_value=resolution)
    commands.build_response = lambda request, body: body
    return commands


async def _published_permission(monkeypatch, *providers: str) -> str:
    commands = _published(monkeypatch, *providers)
    body = await DeployPipeCommands._deploy_interfaces(commands, {}, {'address': 'acme.docBrain'})
    assert (body['address'], body['rung'], body['version']) == ('acme.docBrain', 'me', 4)
    return body['permission']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('providers', 'permission'),
    [
        (('rocketride.reader',), 'read'),
        (('rocketride.reader', 'rocketride.writer'), 'write'),
        (('rocketride.reader', 'rocketride.writer', 'rocketride.wiper'), 'destructive'),
        (('rocketride.wiper', 'rocketride.reader'), 'destructive'),
    ],
)
async def test_a_published_pipes_answer_reports_the_most_permissive_of_its_nodes(monkeypatch, providers, permission):
    """A published pipe's ``permission`` is the most any of its nodes can do, read through the catalog."""
    assert await _published_permission(monkeypatch, *providers) == permission


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'outsider',
    [
        'acme.reader',  # a user-published node: its own ``read`` mark is not trusted
        'reader',  # a bare-named node, outside every namespace
        'rocketride.unknown',  # a shipped name the catalog does not know (or does not serve the caller)
        'rocketride.silent',  # a shipped node whose service declares no permission
        'rocketride.odd',  # a declared value the engine would refuse
    ],
)
async def test_a_published_pipe_with_a_node_outside_rocketride_or_unknown_is_destructive(monkeypatch, outsider):
    """One node the platform cannot vouch for makes the whole pipe destructive, however read-only the rest is."""
    assert await _published_permission(monkeypatch, 'rocketride.reader', outsider) == 'destructive'


@pytest.mark.asyncio
async def test_a_published_pipe_with_no_nodes_is_destructive(monkeypatch):
    """An empty spec declares nothing, so it is counted as the most it could be."""
    assert await _published_permission(monkeypatch) == 'destructive'
