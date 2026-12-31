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

"""The engine a run gets: shared by shape and node versions, or isolated with ``--isolated``.

- A run that is not isolated and whose source is a request source runs on a
  SHARED engine, keyed by the pipeline's shape and the digest of every node
  version it runs (uploaded and seeded), with no owner, on standard settings:
  the caller's ``threads`` and ``args`` are ignored, and the reply names them
  in ``ignored``. A sent pipeline shares like a published one.
- ``--isolated`` in a call's ``args`` gives the run an engine of the caller's
  own, keyed ``hash+<properties>:<callerId>``; the caller's ``threads`` and
  ``args`` (``--isolated`` among them) reach that engine.
- A self-driven source (a scan, a listener) keeps an engine of its one control.
- The app label never changes which engine a run gets; a private engine names
  an app for its remainder only when it serves one control.
- The deploy rail's own ``--trace=debugOut`` still reaches its engine, and is part of a shared engine's key: a
  deployment's run with it never shares an engine with a run without it.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock

import pytest
import rocketlib

from ai.constants import CONST_DEFAULT_MAX_THREADS
from ai.modules.task import task_server
from ai.modules.task.engine_key import engine_content, key_owner, properties_digest
from ai.modules.task.task_engine import component_facts, hosted_pipeline_args_refusal

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _pipeline, _publish, _server, _start

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
engines = sharing.engines

#: An app in another organization's namespace: a label on the run, nothing more
APP = 'store.viewer'


# =============================================================================
# HELPERS
# =============================================================================


def _shape(source: str = 'webhook_1') -> str:
    """The shape hash of the test pipeline entered at ``source``: what a shared engine of it is keyed by."""
    return engine_content(_pipeline(), source, component_facts).key_hash


async def _execute(ts, *, user='user-a', org='org-1', developer_id='acme', app_id='', **arguments) -> Dict[str, Any]:
    """Send a pipeline the way on_execute does for ``user`` and return the start's reply."""
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline(), **arguments}}
    return await ts.start_task(
        request,
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id='team-1',
        org_id=org,
        developer_id=developer_id,
        app_id=app_id,
    )


@pytest.fixture
def seeded(monkeypatch):
    """
    The seeded version of ``rocketride.prompt`` each start is served, in the order the list names them.

    Returns:
        The list: a test appends the digests its starts are served, one per start.
    """
    versions = []

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        # A start's resolution: no published node, the prompt's seeded version next in the list
        if not engine_rows:
            return {}, {}
        return {}, {'rocketride.prompt': {'sha256': versions.pop(0), 'module': 'prompt'}}

    async def requirement_files(node):
        # The rail's files of a version, which the stand-in rows above have no store path for
        return {}

    monkeypatch.setattr(task_server.node_store, 'resolve_kinds', resolve_kinds)
    monkeypatch.setattr(task_server.node_store, 'requirement_files', requirement_files)
    # A server started with no node sources: every node's files are its rail version's
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: '', raising=False)
    return versions


# =============================================================================
# SHARED BY SHAPE AND NODE VERSIONS
# =============================================================================


@pytest.mark.asyncio
async def test_two_owners_of_one_shape_share_one_engine(catalog, engines):
    """Two users' sent pipelines of one shape, and a published run of it, hold one engine whose key names no owner."""
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a', team='team-a', org='org-a')
    b = await _start(ts, _pipeline(instructions=['Be thorough.']), user='user-b', team='team-b', org='org-b')
    published = await _publish(ts, _pipeline(), user='user-c', org='org-c')

    assert a is not b and a.task is b.task is published.task and len(ts._engines) == 1
    assert a.task.engine_key == _shape() and key_owner(a.task.engine_key) == ''
    assert a.task.shared and a.task.holds == {a.key, b.key, published.key}
    # Each control is still its caller's: two payers on one engine
    assert (a.billing.org_id, b.billing.org_id) == ('org-a', 'org-b')


@pytest.mark.asyncio
async def test_seeded_node_versions_split_engines(catalog, engines, seeded):
    """A seeded node's version is part of the key: one version shares, two do not, whoever sends the pipeline."""
    seeded.extend(['sha-1', 'sha-2', 'sha-1'])
    ts = _server()
    a = await _publish(ts, _pipeline(), user='user-a', org='org-a')
    b = await _publish(ts, _pipeline(), user='user-b', org='org-b')
    c = await _start(ts, _pipeline(), user='user-c', team='team-c', org='org-c')

    assert a.platform_nodes['rocketride.prompt']['sha256'] == 'sha-1'
    assert b.platform_nodes['rocketride.prompt']['sha256'] == 'sha-2'
    assert a.task is not b.task and a.task is c.task
    assert a.task.shared and b.task.shared and a.task.engine_key != _shape()


@pytest.mark.asyncio
async def test_a_node_with_a_box_of_its_own_leaves_the_engine_an_ordinary_one(catalog, engines, monkeypatch):
    """The engine of a run whose published nodes have boxes counts as no custom-node engine and installs none of theirs."""
    rows = {}

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        return dict(rows), {}

    async def requirement_files(node):
        return {'requirements.txt': 'rapidfuzz'}

    monkeypatch.setattr(task_server.node_store, 'resolve_kinds', resolve_kinds)
    monkeypatch.setattr(task_server.node_store, 'requirement_files', requirement_files)
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: '', raising=False)
    ts = _server()
    ts._require_custom_nodes_allowed = AsyncMock()
    ordinary = ts.launcher()
    ts.custom_node_launcher = lambda: SimpleNamespace(isolated=True)
    light = {'module': 'prompt', 'sha256': 'sha-1', 'box': {'route': 'light'}}

    rows['rocketride.prompt'] = light
    a = await _start(ts, _pipeline(), user='user-a', team='team-a', org='org-a')
    assert (a.nodes, a.box_nodes) == ({}, {'rocketride.prompt': light}) and ts._require_custom_nodes_allowed.await_count
    assert (a.task.nodes, a.task.box_nodes, a.task.node_requirements) == ({}, a.box_nodes, {})
    assert a.task._launcher is ordinary and a.task.engine_key != _shape()

    rows['rocketride.prompt'] = whole = {**light, 'sha256': 'sha-2', 'box': {'route': 'whole'}}
    b = await _start(ts, _pipeline(), user='user-a', team='team-a', org='org-a')
    assert (b.nodes, b.box_nodes) == ({'rocketride.prompt': whole}, {}) and b.node_requirements

    # Where every task is in a container already, a light node runs in its task's own, as before boxes
    ts.custom_node_launcher = ts.launcher = lambda: SimpleNamespace(isolated=True)
    assert not ts._starts_boxes()


# =============================================================================
# ISOLATED RUNS
# =============================================================================


@pytest.mark.asyncio
async def test_an_isolated_run_gets_an_engine_of_its_callers_own_and_its_arguments_reach_it(catalog, engines):
    """``--isolated``: ``hash+<threads, args, payer org>:caller``, the caller's threads and args on the engine."""
    ts = _server()
    isolated = await _start(ts, _pipeline(), user='user-a', threads=4, args=['--isolated', '--trace=debugOut'])

    properties = properties_digest(4, ['--isolated', '--trace=debugOut'], 'org-1')
    engine = isolated.task
    assert engine.engine_key == f'{_shape()}+{properties}:user-a'
    assert not engine.shared and engine.client_id == 'user-a'
    # The flag reaches the engine with the rest of the arguments
    assert engine._threads == 4 and engine._launch_args['args'] == ['--isolated', '--trace=debugOut']

    # The same spec, not isolated, is another control on the shared engine; another caller's isolated run is
    # an engine of their own
    plain = await _start(ts, _pipeline(project_id='docBrainPlain'), user='user-a')
    theirs = await _start(ts, _pipeline(), user='user-b', threads=4, args=['--isolated', '--trace=debugOut'])
    assert plain.task is not engine and plain.task.engine_key == _shape()
    assert theirs.task is not engine and key_owner(theirs.task.engine_key) == 'user-b'


@pytest.mark.asyncio
async def test_a_runs_threads_and_args_are_ignored_and_reported_unless_it_is_isolated(catalog, engines):
    """A run that is not isolated runs on standard settings; the reply names the settings it did not apply."""
    ts = _server()
    reply = await _execute(ts, threads=4, args=['--trace=debugOut'])

    assert set(reply['ignored']) == {'threads', 'args'}
    control = ts._task_control[reply['token']]
    assert control.task.engine_key == _shape() and control.task._threads == CONST_DEFAULT_MAX_THREADS

    # An isolated call applies both and ignores neither: the caller's control goes in place onto an engine of
    # those settings, which the call brings up
    isolated = await _execute(ts, threads=4, args=['--isolated'])
    assert isolated['ignored'] == [] and isolated['token'] == reply['token']
    assert control.task._threads == 4 and control.task.engine_key == control.spec_engine_key == isolated['engineKey']


@pytest.mark.asyncio
async def test_an_isolated_runs_own_restart_without_settings_keeps_its_engine(catalog, engines):
    """A restart that sends no threads or args keeps an isolated run on the settings, and the engine, it runs with."""
    from .test_restart_in_place import _restart

    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', threads=4, args=['--isolated'])
    engine = control.task

    result = await _restart(ts, control, _pipeline(instructions=['Be brief.']))

    assert result['engineKey'] == engine.engine_key and control.task is engine and not control.moved
    assert control.isolated and engine._launch_args['args'] == ['--isolated']


@pytest.mark.asyncio
async def test_the_app_label_never_changes_the_engine_key(catalog, engines):
    """With an app or without, shared or isolated, one caller's spec runs on one engine."""
    ts = _server()
    plain = await _execute(ts)
    labelled = await _execute(ts, app_id=APP, developer_id='store')
    assert plain['token'] != labelled['token']
    assert plain['engineKey'] == labelled['engineKey'] == _shape()

    isolated = await _execute(ts, args=['--isolated'])
    isolated_for_app = await _execute(ts, app_id=APP, developer_id='store', args=['--isolated'])
    assert isolated['token'] != isolated_for_app['token']
    assert isolated['engineKey'] == isolated_for_app['engineKey'] != plain['engineKey']


@pytest.mark.asyncio
async def test_a_private_engine_names_an_app_for_its_remainder_only_when_it_serves_one_control(catalog, engines):
    """An isolated request-source engine may serve several controls: it names no app; a self-driven one names its own."""
    ts = _server()
    isolated = await _execute(ts, app_id=APP, developer_id='store', args=['--isolated'])
    scan = await _execute(ts, app_id=APP, developer_id='store', source='prompt_1')

    assert ts._task_control[isolated['token']].task.app_id == ''
    assert ts._task_control[scan['token']].task.app_id == APP


# =============================================================================
# SELF-DRIVEN SOURCES
# =============================================================================


@pytest.mark.asyncio
async def test_a_self_driven_source_keeps_an_engine_of_its_one_control_on_standard_settings(catalog, engines):
    """A scan's engine is its control's alone, keyed by its owner; isolation adds the caller's properties."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='scanOne'), user='user-a', source='prompt_1', threads=4)
    second = await _start(ts, _pipeline(project_id='scanTwo'), user='user-a', source='prompt_1')

    shape = _shape('prompt_1')
    assert first.task is not second.task
    assert first.task.engine_key == f'{shape}~{first.control_id.rpartition("/")[2]}:user-a'
    assert first.task._threads == CONST_DEFAULT_MAX_THREADS

    isolated = await _start(
        ts, _pipeline(project_id='scanThree'), user='user-a', source='prompt_1', threads=4, args=['--isolated']
    )
    properties = properties_digest(4, ['--isolated'], 'org-1')
    control = isolated.control_id.rpartition('/')[2]
    assert isolated.task.engine_key == f'{shape}+{properties}~{control}:user-a'
    assert isolated.task._threads == 4


# =============================================================================
# THE HOSTED POLICY AND THE DEPLOY RAIL
# =============================================================================


def test_a_hosted_engine_takes_the_isolated_flag():
    """``--isolated`` is an option a pipeline may set on a hosted engine, beside ``--trace``."""
    assert hosted_pipeline_args_refusal(['--isolated']) is None
    assert hosted_pipeline_args_refusal(['--isolated', '--trace=debugOut']) is None


@pytest.mark.asyncio
async def test_the_deploy_rails_debug_output_still_reaches_its_engine(catalog, engines):
    """The server sets ``--trace=debugOut`` on a deployment's run: it is not the caller's, and the engine gets it."""
    ts = _server()
    scheduled = await _publish(ts, _pipeline(), user='user-a', source='prompt_1', args=['--trace=debugOut'])

    assert not scheduled.task.shared
    assert scheduled.task._launch_args['args'] == ['--trace=debugOut']


@pytest.mark.asyncio
async def test_the_deploy_rails_debug_output_is_part_of_the_shared_key(catalog, engines):
    """A deployment's run with the server's ``--trace=debugOut`` never joins a shared engine started without it."""
    ts = _server()
    plain = await _start(ts, _pipeline(), team='team-1', run_kind='deploy')
    traced = await _start(ts, _pipeline(), team='team-2', run_kind='deploy', args=['--trace=debugOut'])
    again = await _start(ts, _pipeline(), team='team-3', run_kind='deploy', args=['--trace=debugOut'])
    sent = await _start(ts, _pipeline(project_id='docBrainSent'), user='user-b', args=['--trace=debugOut'])

    # Two shared engines of the shape, neither naming an owner: with the server's argument and without it
    assert traced.task is not plain.task and again.task is traced.task
    assert plain.task.shared and traced.task.shared and key_owner(traced.task.engine_key) == ''
    assert plain.task.engine_key == _shape() != traced.task.engine_key
    # The server's argument reaches the engine that has it in its key, and only that one
    assert traced.task._launch_args['args'] == ['--trace=debugOut'] and plain.task._launch_args['args'] == []
    # A caller's own args on a run that is not isolated stay out of the key: the plain engine
    assert sent.task is plain.task


def test_the_server_set_arguments_change_a_shared_key_only():
    """``server_args`` fold into a shared key; a private key (isolated or self-driven) is the same with or without."""
    content = engine_content(_pipeline(), 'webhook_1', component_facts)
    traced = content.key(owner_id='user-a', server_args=['--trace=debugOut'])
    assert traced != content.key(owner_id='user-a') and key_owner(traced) == ''
    assert traced == content.key(owner_id='user-b', server_args=['--trace=debugOut'])
    assert content.key(owner_id='user-a', isolated=True, server_args=['--trace=debugOut']) == content.key(
        owner_id='user-a', isolated=True
    )
