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
A deployment's failure record (deployment_failures), written to a real file backend's history.

What a row holds, when a failed start's text goes in and when it is left out (an outside caller's connection host
never reaches a row), one row per deployment and version, and at most one row of one kind in ten minutes, read from
the store, with the rows held back counted into the next one.
"""

import asyncio
import shutil
import tempfile
import time
from types import SimpleNamespace

import pytest

from ai.account.deployment_backend import FileDeploymentBackend
from ai.account.store_providers.filesystem import FilesystemStore
from ai.modules.task import deployment_failures as failures
from ai.modules.task.task_control import DeploymentRef

PUBLISHER = {'userId': 'user-pub', 'display': 'Publisher', 'email': 'pub@example.com'}
#: A webhook source as the canvas writes one: a published pipe's source names a component it holds
WEBHOOK = {
    'id': 'webhook_1',
    'provider': 'rocketride.webhook',
    'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
}
PIPE = {'schema': 2, 'project_id': 'proj-1', 'name': 'Invoice Ingest', 'source': 'webhook_1', 'components': [WEBHOOK]}
NAME = 'acme.proj-1'
TEAM = 'team-pub'

#: A failed start's text that names an outside caller's connection: its host must never reach a row
OUTSIDE_HOST = 'db.outside-customer.example'
START_TEXT = f"Node 'pg_1' could not load: could not connect to server at {OUTSIDE_HOST}:5432 as user 'reporting'"


class _Account:
    """The account calls the record makes, over a real file deployment backend; a person's teams by user id."""

    def __init__(self, backend: FileDeploymentBackend, teams: dict):
        self.backend = backend
        self.teams = teams

    async def deployments_history(self, org_id, project_id, team_id=None, list_args=None):
        return await self.backend.history(org_id, project_id, team_id, list_args)

    async def deployments_history_append(self, org_id, project_id, action, actor, version=None, data=None):
        await self.backend.history_append(org_id, project_id, action, actor, version=version, data=data)

    async def deployments_versions(self, org_id, project_id):
        return await self.backend.versions(org_id, project_id)

    async def person_teams(self, org_id, user_id):
        return [{'id': team} for team in self.teams.get(user_id, ())]


@pytest.fixture
def backend():
    """A file deployment backend over a throwaway store."""
    temp_path = tempfile.mkdtemp()
    yield FileDeploymentBackend(FilesystemStore(f'filesystem://{temp_path}'))
    shutil.rmtree(temp_path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_held_back_counts():
    """Each case starts with no rows held back in this process."""
    failures._held_back.clear()
    yield
    failures._held_back.clear()


def _control(caller='', *, project=NAME, version=1, audience=f'=team/{TEAM}', org='org-1'):
    """A control that resolved through a deployment, for ``caller`` ('' for a run with no caller), in ``org``."""
    return SimpleNamespace(
        caller_id=caller,
        orgId=org,
        version=version,
        deployment=DeploymentRef(org_id='org-1', team_id=audience, project_id=project),
    )


async def _rows(backend, project=NAME):
    """Every failure row of a deployment, oldest first."""
    trail = await backend.history('org-1', project, None, {'filters': {'action': failures.FAILURE_ACTION}})
    return sorted(trail['rows'], key=lambda row: row['seq'])


async def _published(backend):
    """The deployment, version 1, published by PUBLISHER."""
    await backend.publish('org-1', NAME, PIPE, PUBLISHER, 'first')


# ============================================================================
# The text of a failed start: whose it is to read
# ============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'starter, teams',
    [
        ('', {}),  # a schedule, a run-now, a listener: no caller
        ('user-pub', {}),  # the version's publisher
        ('user-mate', {'user-mate': [TEAM]}),  # a member of the team it is published to
    ],
)
async def test_a_failed_start_the_publisher_side_caused_records_the_engines_text(backend, starter, teams):
    """The publishing side's own run: the row carries the engine's text, the kind and the fixed sentence."""
    await _published(backend)
    account = _Account(backend, teams)

    written = await failures.record_engine_end(
        account,
        [_control(starter)],
        failures.KIND_FAILED_TO_START,
        'The shared engine failed to start',
        START_TEXT,
        starter=_control(starter),
    )

    assert written == 1
    [row] = await _rows(backend)
    assert row['version'] == 1
    assert row['actor']['display'] == 'RocketRide engine'
    assert row['data'] == {
        'kind': 'failed_to_start',
        'sentence': 'The shared engine failed to start',
        'text': START_TEXT,
        'audience': f'=team/{TEAM}',
    }


@pytest.mark.asyncio
async def test_an_outside_callers_connection_host_never_reaches_a_row(backend):
    """A failed start an outside caller caused: the row says who started it, and nothing of the text."""
    await _published(backend)
    account = _Account(backend, {'user-out': ['team-other']})

    await failures.record_engine_end(
        account,
        [_control('user-out'), _control('user-pub')],
        failures.KIND_FAILED_TO_START,
        'The shared engine failed to start',
        START_TEXT,
        starter=_control('user-out'),
    )

    rows = await _rows(backend)
    assert [row['data'] for row in rows] == [
        {
            'kind': 'failed_to_start',
            'sentence': 'The shared engine failed to start',
            'startedBy': 'a caller outside the publishing team',
            'audience': f'=team/{TEAM}',
        }
    ]
    trail = await backend.history('org-1', NAME, None, {})
    assert OUTSIDE_HOST not in repr(trail)


@pytest.mark.asyncio
async def test_with_the_starter_gone_the_text_is_left_out(backend):
    """Who started the engine cannot be proven: the text is not written."""
    await _published(backend)

    await failures.record_engine_end(
        _Account(backend, {}), [_control('')], failures.KIND_FAILED_TO_START, 'x', START_TEXT, starter=None
    )

    [row] = await _rows(backend)
    assert 'text' not in row['data'] and row['data']['startedBy'] == failures.STARTED_BY_OUTSIDE


@pytest.mark.asyncio
async def test_the_switch_keeps_the_text_whoever_started_it(backend, monkeypatch):
    """The one switch, on: the text is kept for an outside caller's start too."""
    await _published(backend)
    monkeypatch.setattr(failures, 'TEXT_WHEN_AN_OUTSIDE_CALLER_STARTED', True)

    await failures.record_engine_end(
        _Account(backend, {}),
        [_control('user-out')],
        failures.KIND_FAILED_TO_START,
        'x',
        START_TEXT,
        starter=_control('user-out'),
    )

    [row] = await _rows(backend)
    assert row['data']['text'] == START_TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', [failures.KIND_STOPPED_UNEXPECTEDLY, failures.KIND_EXITED_WITH_ERROR])
async def test_a_crash_or_an_error_exit_records_the_fixed_sentence_only(backend, kind):
    """Only a failed start carries text: a crash or an exit after running records its kind and sentence."""
    await _published(backend)

    await failures.record_engine_end(
        _Account(backend, {}), [_control('')], kind, 'The shared engine stopped unexpectedly', 'segfault in x', None
    )

    [row] = await _rows(backend)
    assert row['data'] == {
        'kind': kind,
        'sentence': 'The shared engine stopped unexpectedly',
        'audience': f'=team/{TEAM}',
    }


@pytest.mark.asyncio
async def test_a_crash_records_its_signal_when_provided(backend):
    """A crash (stopped_unexpectedly) keeps its OS signal/reason in data.signal, while other kinds ignore it."""
    await _published(backend)

    await failures.record_engine_end(
        _Account(backend, {}),
        [_control('')],
        failures.KIND_STOPPED_UNEXPECTEDLY,
        'The shared engine stopped unexpectedly',
        'Stopped unexpectedly',
        None,
        signal='SIGKILL (code 9)',
    )
    await failures.record_engine_end(
        _Account(backend, {}),
        [_control('')],
        failures.KIND_EXITED_WITH_ERROR,
        'The shared engine stopped',
        'error',
        None,
        signal='ignored',
    )

    rows = await _rows(backend)
    by_kind = {r['data']['kind']: r['data'] for r in rows}
    assert by_kind[failures.KIND_STOPPED_UNEXPECTEDLY]['signal'] == 'SIGKILL (code 9)'
    assert 'signal' not in by_kind[failures.KIND_EXITED_WITH_ERROR]


def test_a_long_text_is_cut_at_a_line():
    """At most TEXT_LIMIT characters, cut at the last line inside them, with the cut marked."""
    text = ('line of the trace\n' * 400).strip()

    clipped = failures.clip_text(text)

    assert len(clipped) <= failures.TEXT_LIMIT
    assert clipped.endswith('line of the trace' + failures.TEXT_CUT)
    assert failures.clip_text('short') == 'short'


def test_a_cut_text_with_its_marker_stays_within_the_limit():
    # Failing first: a text with no line break inside the limit was cut at TEXT_LIMIT and the marker added after it,
    # so the row kept TEXT_LIMIT + len(TEXT_CUT) characters; the marker now counts inside the limit
    clipped = failures.clip_text('x' * (failures.TEXT_LIMIT + 1000))

    assert len(clipped) == failures.TEXT_LIMIT
    assert clipped.endswith(failures.TEXT_CUT)


# ============================================================================
# Which deployments a row goes to
# ============================================================================


@pytest.mark.asyncio
async def test_one_row_per_deployment_and_version_and_none_for_a_development_run(backend):
    """Two holders of one version write one row; another deployment gets its own; a development run none."""
    await _published(backend)
    await backend.publish('org-1', 'acme.proj-2', {**PIPE, 'project_id': 'proj-2'}, PUBLISHER, 'first')
    dev = SimpleNamespace(caller_id='user-pub', version=None, deployment=None)

    written = await failures.record_engine_end(
        _Account(backend, {}),
        [_control(''), _control('user-pub'), _control('', project='acme.proj-2'), dev],
        failures.KIND_STOPPED_UNEXPECTEDLY,
        'The shared engine stopped unexpectedly',
    )

    assert written == 2
    assert len(await _rows(backend)) == 1
    assert len(await _rows(backend, 'acme.proj-2')) == 1


# ============================================================================
# The rate bound, read from the store
# ============================================================================


@pytest.mark.asyncio
async def test_five_crashes_in_ten_minutes_write_one_row_and_the_next_counts_the_rest(backend, monkeypatch):
    """One row per version and kind in the window, decided from the store; the next row says how many were held."""
    await _published(backend)
    account = _Account(backend, {})

    for _ in range(5):
        await failures.record(account, 'org-1', NAME, 1, failures.KIND_STOPPED_UNEXPECTEDLY, 'crashed')
    assert len(await _rows(backend)) == 1

    # Another kind, or another version, is not held back by it
    await failures.record(account, 'org-1', NAME, 1, failures.KIND_FAILED_TO_START, 'failed')
    await failures.record(account, 'org-1', NAME, 2, failures.KIND_STOPPED_UNEXPECTEDLY, 'crashed')
    assert len(await _rows(backend)) == 3

    # Past the window, the next crash is written with the four held back
    real_time = time.time
    monkeypatch.setattr(failures.time, 'time', lambda: real_time() + failures.REPEAT_WINDOW_S + 1)
    await failures.record(account, 'org-1', NAME, 1, failures.KIND_STOPPED_UNEXPECTEDLY, 'crashed')

    rows = await _rows(backend)
    assert len(rows) == 4
    assert rows[-1]['data'] == {'kind': 'stopped_unexpectedly', 'sentence': 'crashed', 'repeated': 4}


@pytest.mark.asyncio
async def test_a_write_that_fails_keeps_the_held_back_count_for_the_next_row(backend):
    # Failing first: the count was popped before the append, so a write that raised lost it, and the next row said
    # nothing of the four failures held back before it
    await _published(backend)
    account = _Account(backend, {})
    key = ('org-1', NAME, 1, failures.KIND_STOPPED_UNEXPECTEDLY, 'crashed', False)
    failures._held_back[key] = 4
    real_append = account.deployments_history_append
    calls = []

    async def fails_once(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise OSError('store down')
        await real_append(*args, **kwargs)

    account.deployments_history_append = fails_once

    assert await failures.record(account, 'org-1', NAME, 1, failures.KIND_STOPPED_UNEXPECTEDLY, 'crashed') is False
    assert failures._held_back[key] == 4
    assert await failures.record(account, 'org-1', NAME, 1, failures.KIND_STOPPED_UNEXPECTEDLY, 'crashed') is True

    rows = await _rows(backend)
    assert rows[-1]['data'] == {'kind': 'stopped_unexpectedly', 'sentence': 'crashed', 'repeated': 4}
    assert key not in failures._held_back


@pytest.mark.asyncio
async def test_a_row_another_process_wrote_holds_this_one_back(backend):
    """The window is read from the store: a row this process never wrote still holds the next one back."""
    await _published(backend)
    await backend.history_append(
        'org-1', NAME, failures.FAILURE_ACTION, failures.SYSTEM_ACTOR, version=1, data={'kind': 'stopped_unexpectedly'}
    )

    written = await failures.record(_Account(backend, {}), 'org-1', NAME, 1, failures.KIND_STOPPED_UNEXPECTEDLY, 'x')

    assert written is False
    assert len(await _rows(backend)) == 1


@pytest.mark.asyncio
async def test_a_store_that_fails_loses_the_row_and_raises_nothing():
    """Best-effort: a failed read is logged and nothing is raised to the engine's teardown or the scheduler."""

    class Broken:
        async def deployments_history(self, *args, **kwargs):
            raise OSError('store down')

    assert await failures.record(Broken(), 'org-1', NAME, 1, failures.KIND_STOPPED_UNEXPECTEDLY, 'x') is False


# ============================================================================
# A node that cannot start for a request, while its engine runs on (R01-C11-04-b2)
# ============================================================================


def _record_node_start():
    record = getattr(failures, 'record_node_start', None)
    assert record is not None, 'nothing records a node that could not start for a request'
    return record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'caller, teams, fields',
    [
        ('', {}, {'text': START_TEXT}),  # a run with no caller
        ('user-pub', {}, {'text': START_TEXT}),  # the version's publisher
        ('user-mate', {'user-mate': [TEAM]}, {'text': START_TEXT}),  # a member of the team it is published to
        ('user-out', {}, {'startedBy': failures.STARTED_BY_OUTSIDE}),  # anyone else: never the text
    ],
)
async def test_a_node_that_cannot_start_for_a_request_is_recorded_for_its_publisher(backend, caller, teams, fields):
    """Before: every call failed and the deployment's failures stayed empty."""
    await _published(backend)
    assert await _record_node_start()(_Account(backend, teams), _control(caller), START_TEXT) is True
    assert [row['data'] for row in await _rows(backend)] == [
        {
            'kind': 'failed_to_start',
            'sentence': 'A node failed to start for a request',
            'audience': f'=team/{TEAM}',
            **fields,
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'caller, requester, fields',
    [
        # the control's own caller in its org: the node started on the connection the control's start found
        ('user-pub', {'userId': 'user-pub', 'orgId': 'org-1'}, {'text': START_TEXT}),
        # the publisher calling their own pipe while acting in a second org: their connection there, not the run's
        ('user-pub', {'userId': 'user-pub', 'orgId': 'org-2'}, {'startedBy': failures.STARTED_BY_OUTSIDE}),
        # an org admin sending data to a scheduled or run-now run (no caller): the admin's connection
        ('', {'userId': 'user-admin', 'orgId': 'org-1'}, {'startedBy': failures.STARTED_BY_OUTSIDE}),
        # a frame the server sent itself: the control's own
        ('', {'userId': '', 'orgId': 'org-1'}, {'text': START_TEXT}),
    ],
)
async def test_the_text_is_kept_only_when_the_requests_caller_is_the_controls_own(backend, caller, requester, fields):
    """The node starts on the request's caller's connection: its text can name that connection's host and user."""
    await _published(backend)
    assert await _record_node_start()(_Account(backend, {}), _control(caller), START_TEXT, requester) is True
    assert [row['data'] for row in await _rows(backend)] == [
        {
            'kind': 'failed_to_start',
            'sentence': 'A node failed to start for a request',
            'audience': f'=team/{TEAM}',
            **fields,
        }
    ]


@pytest.mark.asyncio
async def test_the_publisher_calling_their_public_pipe_from_a_second_org_gets_no_text(backend):
    """On @public the control takes the caller's org: stamp and control both say org-2, the deployment is org-1's."""
    await _published(backend)
    control = _control('user-pub', org='org-2')
    requester = {'userId': 'user-pub', 'orgId': 'org-2'}
    assert await _record_node_start()(_Account(backend, {}), control, START_TEXT, requester) is True
    assert [row['data'] for row in await _rows(backend)] == [
        {
            'kind': 'failed_to_start',
            'sentence': 'A node failed to start for a request',
            'audience': f'=team/{TEAM}',
            'startedBy': failures.STARTED_BY_OUTSIDE,
        }
    ]


@pytest.mark.asyncio
async def test_a_development_run_records_no_node_start():
    control = SimpleNamespace(caller_id='', version=None, deployment=None)
    assert await _record_node_start()(None, control, START_TEXT) is False


@pytest.mark.asyncio
async def test_requests_that_fail_at_once_write_one_row_that_counts_the_rest(backend):
    """Every call fails at once, as each builds the node: one row, not one per call that read no row yet."""
    await _published(backend)
    account = _Account(backend, {})
    read = account.deployments_history

    async def slow_read(*args, **kwargs):
        for _ in range(5):  # the other calls get as far as they can meanwhile
            await asyncio.sleep(0)
        return await read(*args, **kwargs)

    account.deployments_history = slow_read
    written = await asyncio.gather(*(_record_node_start()(account, _control(), START_TEXT) for _ in range(3)))
    assert sorted(written) == [False, False, True]
    assert [row['data'].get('repeated') for row in await _rows(backend)] == [2]


@pytest.mark.asyncio
async def test_a_node_start_row_hides_no_engine_start_row_and_no_row_with_text(backend, monkeypatch):
    """A row held back is one like it: the same sentence, and both with or both without text."""
    await _published(backend)
    account = _Account(backend, {})
    assert await _record_node_start()(account, _control('user-out'), START_TEXT) is True  # without text
    assert await _record_node_start()(account, _control(''), START_TEXT) is True  # with text
    assert await _record_node_start()(account, _control(''), START_TEXT) is False  # like the last
    starter = _control('')
    assert (
        await failures.record_engine_end(
            account, [starter], failures.KIND_FAILED_TO_START, 'The shared engine could not start', START_TEXT, starter
        )
        == 1
    )
    assert [(row['data']['sentence'], 'text' in row['data']) for row in await _rows(backend)] == [
        ('A node failed to start for a request', False),
        ('A node failed to start for a request', True),
        ('The shared engine could not start', True),
    ]
