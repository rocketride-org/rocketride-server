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

"""A version stored before publish refused its ``source`` or ``roots``: what a start, a call and a run-now answer."""

import copy
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.account.file_store import roots_text
from ai.modules.task.component_checks import SOURCE_NOT_TEXT, publish_problem
from ai.modules.task.task_engine import SHARED_EXIT_START_FAILED, TaskEngine
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .commands.test_cmd_deploy import _account_info, _make_conn, account_stub  # noqa: F401 - a fixture
from .test_task_engine import _ending_task, _event_task, _starting_task
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline, _resolve, _server, _start

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving

PIPE_NAME = ADDRESS.rsplit('.', 1)[0]
IMPORT_ERROR = "No module named 'nodes.prompt.IEndpoint'"
SAID = '"prompt_1" is not a source: its node rocketride.prompt cannot start a pipeline. Name a source component as the source'


# ==== a source that is no source ===========================================


def _failing_start(source='prompt_1', exit_message=IMPORT_ERROR):
    """An engine whose start judged ``source``, and the event of the end its child reports."""
    launcher = MagicMock(task_data_path='/opt/data', start=AsyncMock())
    starting = _starting_task(launcher)
    starting._pipeline = _pipeline()
    starting.source = source
    return starting, {'type': 'event', 'event': 'apaevt_exit', 'body': {'exitCode': 1, 'message': exit_message}}


async def _judged(starting):
    """What start_task decides of the source, before anything is launched."""
    starting._stop_reason = None
    starting._build_subprocess_env = AsyncMock(side_effect=RuntimeError('far enough'))
    with pytest.raises(RuntimeError, match='far enough'):
        await TaskEngine.start_task(starting)
    return starting._not_a_source


async def _ended(said, event, *, shared=False, node_said=None):
    """An engine whose start decided ``said``, after its child reported ``event``."""
    engine = _event_task()
    engine._status.exitCode, engine._status.exitMessage, engine._status.state = None, '', 0
    engine._update_completion_status = engine._close_run_log = MagicMock()
    engine.debug_message = MagicMock()
    engine._not_a_source, engine._start_failed, engine._crash = said, True, None
    engine._node_no_source = node_said
    engine.shared = shared
    await TaskEngine.on_event(engine, event)
    return engine


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'text', [IMPORT_ERROR, 'prompt: the node has no IEndpoint', 'MODULE NODES.PROMPT.IENDPOINT NOT FOUND']
)
async def test_a_start_from_a_node_that_is_no_source_says_so_and_keeps_its_code(text):
    starting, event = _failing_start(exit_message=text)

    engine = await _ended(await _judged(starting), event)

    assert engine._status.exitMessage == SAID and engine._status.exitCode == 1
    # The engine's own text is kept, for the log and for the event of a shared engine's end
    assert engine._engine_said == text
    assert text in engine.debug_message.call_args.args[0]


@pytest.mark.asyncio
async def test_a_start_that_failed_for_another_reason_keeps_its_text():
    starting, event = _failing_start(exit_message="No module named 'mistralai'")
    assert (await _ended(await _judged(starting), event))._status.exitMessage == "No module named 'mistralai'"

    # And so does the failed start of a real source, whatever its text names
    starting, event = _failing_start(source='webhook_1')
    assert await _judged(starting) is None
    assert (await _ended(None, event))._status.exitMessage == IMPORT_ERROR


@pytest.mark.asyncio
async def test_a_restart_forgets_what_the_engine_said_of_the_last_start():
    starting, _event = _failing_start()
    starting._engine_said = IMPORT_ERROR
    await _judged(starting)
    assert starting._engine_said is None


@pytest.mark.asyncio
async def test_the_holders_of_a_shared_engine_are_told_which_node_is_no_source():
    """The node is in every holder's pipeline; the component's id is each one's own, so it is not named."""
    starting, event = _failing_start()
    said = await _judged(starting)
    engine = await _ended(said, event, shared=True, node_said=starting._node_no_source)
    assert TaskEngine.holder_exit_text(engine) == SAID.replace('"prompt_1"', "The pipeline's source")

    other = await _ended(said, {**event, 'body': {'exitCode': 1, 'message': 'disk full'}}, shared=True, node_said='x')
    assert TaskEngine.holder_exit_text(other) == SHARED_EXIT_START_FAILED


@pytest.mark.asyncio
async def test_the_operators_event_of_a_shared_engines_end_keeps_the_engines_own_text():
    starting, event = _failing_start()
    engine = _ending_task(1, was_running=False)
    engine.shared, engine._start_failed, engine._run_logs = True, True, {}
    engine._server.broadcast_server_event = AsyncMock()
    engine._not_a_source, engine._node_no_source = await _judged(starting), starting._node_no_source

    await TaskEngine.on_event(engine, event)
    await TaskEngine._terminated(engine)

    sent = [call.args[1]['body'] for call in engine._server.broadcast_server_event.await_args_list]
    assert [body['exitMessage'] for body in sent if body.get('kind') == 'apaevt_engine_end'] == [IMPORT_ERROR]
    assert engine._status.exitMessage == SAID


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('source', 'refusal'),
    [('prompt_1', SAID), (['webhook_1'], SOURCE_NOT_TEXT), (5, SOURCE_NOT_TEXT), (True, SOURCE_NOT_TEXT)],
    ids=repr,
)
async def test_a_stored_version_that_runs_by_an_address_is_refused_when_published_again_unchanged(
    source, refusal, catalog, engines, deployments
):
    """
    Refused on purpose (decisions 4, 10 and 22): its default ``source`` cannot start, though a call by the address of
    its webhook runs it, as on develop. The same pipe with a source component as its ``source`` is published.
    """
    pipeline = {**_pipeline(), 'source': source}
    deployments.deploy('=user/user-a', pipeline=copy.deepcopy(pipeline))

    control = await _resolve(_server(), ADDRESS, _caller('user-a'), 'task.data')

    assert control.source == 'webhook_1' and control.engine_state == 'running'
    assert publish_problem(pipeline) == refusal
    assert publish_problem({**pipeline, 'source': 'webhook_1'}) is None


@pytest.mark.asyncio
async def test_a_start_is_never_refused_for_its_sources_node(catalog, engines):
    """The engine decides: what it can load, whatever the definition declares, runs as it did."""
    control = await _start(_server(), {**_pipeline(), 'source': 'prompt_1'}, user='user-a')

    assert control.source == 'prompt_1' and control.engine_state == 'running'


# ==== a source that is no text =============================================


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [['webhook_1'], {'id': 'webhook_1'}, 5, True], ids=repr)
async def test_a_stored_version_whose_source_is_no_text_runs_by_the_address_of_a_real_one(
    source, catalog, engines, deployments
):
    deployments.deploy('=user/user-a', pipeline={**_pipeline(), 'source': source})

    control = await _resolve(_server(), ADDRESS, _caller('user-a'), 'task.data')

    assert control.source == 'webhook_1' and control.engine_state == 'running'


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [['webhook_1'], {'id': 'webhook_1'}, 5, True], ids=repr)
async def test_its_plain_name_answers_in_plain_words(source, catalog, engines, deployments):
    """As for a ``source`` that names no component: the publication has no such source to run."""
    deployments.deploy('=user/user-a', pipeline={**_pipeline(), 'source': source})

    with pytest.raises(TaskError) as refused:
        await _resolve(_server(), PIPE_NAME, _caller('user-a'), 'task.data')

    assert refused.value.code == TaskError.NOT_REGISTERED and 'unhashable' not in str(refused.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [['webhook_1'], {'id': 'webhook_1'}, 5, True], ids=repr)
async def test_a_start_whose_source_is_no_text_is_refused_in_the_engines_words(source, catalog, engines):
    with pytest.raises(ValueError, match=SOURCE_NOT_TEXT):
        await _start(_server(), {**_pipeline(), 'source': source}, user='user-a')


# ==== roots no run could declare ===========================================


@pytest.mark.asyncio
@pytest.mark.parametrize('roots', [5, True, {'a': 1}, [''], ['kb']], ids=repr)
async def test_a_stored_version_with_roots_no_run_could_declare_is_refused_in_plain_words(
    roots, catalog, engines, deployments
):
    """At a call of the person's own place, and at @public, which says it runs no version that declares roots."""
    deployments.deploy('=user/user-a', pipeline={**_pipeline(), 'roots': roots})
    with pytest.raises((TaskError, PermissionError), match='roots'):
        await _resolve(_server(), ADDRESS, _caller('user-a'), 'task.data')

    deployments.publish()
    deployments.artifacts[('org-1', 'acme.docBrain', 1)]['roots'] = roots
    with pytest.raises(PermissionError, match='@public does not run a pipeline that reaches team or org files'):
        await _resolve(_server(), f'@public/{ADDRESS}', _caller('user-z', org='org-2', developer_id='z'), 'task.data')


@pytest.mark.asyncio
@pytest.mark.parametrize('roots', [5, {'a': 1}, [''], ['@me/kb']], ids=repr)
@pytest.mark.parametrize('command', ['run', 'schedule'])
async def test_a_run_now_and_a_schedule_of_such_a_version_are_refused_in_plain_words(roots, command, account_stub):  # noqa: F811
    artifact = {'schema': 2, 'components': [{'id': 's1', 'provider': 'rocketride.webhook'}], 'roots': roots}
    account_stub.deployments_artifact.return_value = artifact
    conn = _make_conn(_account_info())
    target = {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'}

    with pytest.raises(ValueError, match='Version 1 of acme.proj-1 can never start: .*roots'):
        if command == 'run':
            await conn._deploy_run({}, target)
        else:
            await conn._deploy_schedule_set({}, {**target, 'schedule': '0 * * * *'})
    account_stub.deployments_mark_run.assert_not_awaited()
    account_stub.deployments_schedule_set.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('roots', [5, {'a': 1}, [''], ['@me/kb']], ids=repr)
async def test_the_store_is_never_pointed_at_such_a_version(roots, account_stub):  # noqa: F811
    account_stub.deployments_versions.return_value = [{'version': 1, 'state': 'ready'}]
    account_stub.deployments_artifact.return_value = {'schema': 2, 'components': [], 'roots': roots}

    with pytest.raises(ValueError, match='Version 1 of acme.proj-1 can never start: .*roots'):
        await _make_conn(_account_info())._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': '@public'})
    account_stub.deployments_deploy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('roots, said', [(5, '(5)'), ({'a': 1}, "({'a': 1})"), (['@org/kb'], '(@org/kb)')], ids=repr)
async def test_a_run_on_public_is_refused_naming_its_roots_whatever_they_are(roots, said):
    """The check every start and restart makes of a pipeline, whichever call brought it."""
    control = MagicMock(rung='public', address='@public/acme.bot', pipeline={'components': [], 'roots': roots})

    with pytest.raises(PermissionError) as refused:
        await _server()._build_spec(control, {}, owner_account=None, nodes=({}, {}))
    assert said in str(refused.value)


def test_roots_are_shown_as_a_list_or_as_they_are():
    assert roots_text(['@org/kb', '=team/t/x']) == '@org/kb, =team/t/x'
    assert roots_text(5) == '5' and roots_text({'a': 1}) == "{'a': 1}"
