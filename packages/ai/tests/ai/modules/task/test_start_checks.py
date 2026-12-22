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

"""The refusals ``TaskServer.start_task`` makes before a control holds an engine.

Each is pinned as the public start path answers it today: the exception, its
message or code, and that the refused start registered no control and built
no engine.

- A pipeline the caller sends is user-owned: a sent start that names a team
  or org owner is refused at the identity boundary, with its own message.
- Only a pipeline the caller sends is run for an app: a deployment start that
  names one is refused at the identity boundary, before its spec is read.
- A sent pipeline's org pays: a sent start whose org may not spend is refused
  with the out-of-credits error before any engine is built.
- A pipeline without its format marker is refused for that first, as validate
  refuses it, before its source is resolved; a published version refused so
  on a call or a run-now leaves a row in its deployment's failure record.
"""

from __future__ import annotations

from typing import Any, Dict, Optional
from unittest.mock import AsyncMock

import pytest

import ai.account
from ai.account.base import OutOfCreditsError
from ai.modules.task import deployment_failures
from ai.modules.task.task_control import DeploymentRef
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _pipeline, _server, _start

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
engines = sharing.engines

#: What the account answers for an org that may not spend
REFUSAL = 'Out of credits: add capacity on the Billing page to keep running pipelines'


def _request(pipeline: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """An ``execute`` request carrying ``pipeline`` as sent (None for a request with no pipeline)."""
    return {'command': 'execute', 'arguments': {'pipeline': pipeline}}


def _nothing_started(ts) -> bool:
    """Whether ``ts`` holds no control and no engine."""
    return len(ts._task_control) == 0 and len(ts._engines) == 0


# =============================================================================
# A SENT PIPELINE IS USER-OWNED
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('owner_kind', ['team', 'org'])
async def test_a_sent_start_owned_by_a_team_or_org_is_refused_with_its_own_message(catalog, engines, owner_kind):
    """Pins task_server.py start_task: ``owner_kind`` team or org on a sent pipeline is refused, naming the owner kind.

    The rung-fit check later in the start would refuse the same start too
    (``me`` fits a user-owned run only), with another message: the message
    is what tells this check's refusal apart.
    """
    ts = _server()

    with pytest.raises(ValueError) as err:
        await _start(ts, _pipeline(), owner_kind=owner_kind)

    assert str(err.value) == f'owner_kind={owner_kind!r} is not valid for a pipeline the caller sent'
    assert _nothing_started(ts)


# =============================================================================
# ONLY A PIPELINE THE CALLER SENDS IS RUN FOR AN APP
# =============================================================================


@pytest.mark.asyncio
async def test_a_deployment_start_that_names_an_app_is_refused_before_its_spec_is_read(catalog, engines):
    """Pins task_server.py start_task: ``app_id`` on a publication's run is refused at the identity boundary.

    The index key would refuse a published rung with an app too
    (``control_key``, the same message), but only after the spec was built;
    this check refuses before the pipeline is read, so a deployment start for
    an app with no pipeline at all gets the app refusal, not the
    missing-pipeline one.
    """
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.docBrain')

    for pipeline in (_pipeline(), None):
        with pytest.raises((ValueError, RuntimeError)) as err:
            await ts.start_task(
                _request(pipeline),
                None,
                client_id='user-a',
                user_id='user-a',
                team_id='team-1',
                org_id='org-1',
                owner_kind='team',
                developer_id='acme',
                deployment=deployment,
                rung='team',
                app_id='acme.viewer',
            )
        assert (err.type, str(err.value)) == (ValueError, 'only a pipeline the caller sends is run for an app')

    assert _nothing_started(ts)


# =============================================================================
# A SENT PIPELINE'S ORG PAYS
# =============================================================================


@pytest.mark.asyncio
async def test_a_sent_start_whose_org_may_not_spend_is_refused_and_builds_no_engine(catalog, engines, monkeypatch):
    """Pins task_server.py _build_spec: a sent pipeline asks its org's credit before anything launches.

    The account's refusal comes back as OutOfCreditsError (code
    OUT_OF_CREDITS) naming the run's address; no control is registered and
    no engine is built.
    """
    check = AsyncMock(return_value=REFUSAL)
    monkeypatch.setattr(ai.account.account, 'check_spend', check, raising=False)
    ts = _server()

    with pytest.raises(OutOfCreditsError) as err:
        await _start(ts, _pipeline(), org='org-1')

    assert err.value.code == 'OUT_OF_CREDITS'
    assert str(err.value) == f'{REFUSAL} ({sharing.ADDRESS})'
    check.assert_awaited_once_with('org-1')
    assert _nothing_started(ts)


# =============================================================================
# THE FORMAT MARKER FIRST
# =============================================================================


def _unmarked_two_sources() -> Dict[str, Any]:
    """A pipeline saved without its format marker, with two sources and no default one."""
    pipeline = _pipeline()
    pipeline.pop('schema')
    pipeline.pop('source')
    pipeline['components'].append({'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {}})
    return pipeline


@pytest.mark.asyncio
async def test_an_unmarked_pipeline_with_two_sources_is_refused_for_its_marker(catalog, engines):
    """Pins task_server.py start_task: the marker is checked before the source, so the start says what validate says."""
    ts = _server()

    with pytest.raises(TaskError) as err:
        await _start(ts, _unmarked_two_sources())

    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'pipeline')
    assert 'add "schema": 2 to the pipeline' in str(err.value)
    assert _nothing_started(ts)


@pytest.mark.asyncio
@pytest.mark.parametrize('trigger, rows', [('submit', 1), ('manual', 1), ('schedule', 0)])
async def test_a_published_version_refused_for_its_marker_is_in_its_failure_record(
    catalog, engines, monkeypatch, trigger, rows
):
    """A call's or a run-now's refusal is a failed_to_start row; a schedule's refusal is the scheduler's to record."""
    record = AsyncMock(return_value=True)
    monkeypatch.setattr(deployment_failures, 'record', record)
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.docBrain')
    unmarked = _pipeline()
    unmarked.pop('schema')

    with pytest.raises(TaskError, match='publish it again'):
        await ts.start_task(
            _request(unmarked),
            None,
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            owner_kind='team',
            developer_id='acme',
            deployment=deployment,
            rung='team',
            version=3,
            trigger=trigger,
        )

    assert record.await_count == rows
    if rows:
        _, org, project, version, kind, sentence = record.await_args.args
        assert (org, project, version, kind, sentence) == (
            'org-1',
            'acme.docBrain',
            3,
            deployment_failures.KIND_FAILED_TO_START,
            deployment_failures.START_REFUSED_SENTENCE,
        )
        assert 'publish it again' in record.await_args.kwargs['text']
        assert record.await_args.kwargs['audience'] == '=team/team-1'
    assert _nothing_started(ts)
