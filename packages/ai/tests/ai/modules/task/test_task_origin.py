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

"""Where a run was sent from (``sentFrom``), as the server keeps it on the run.

The shell's client for an app says, on each run it sends, which app sent it. The server keeps that on the control
with the organization that publishes the app, read from the server's own record of who owns the app's namespace. A
call's ``appId`` label is never read for it. A by-reference run of an app's own pipe reports the app and its
publisher from the version the server loaded. A run sent with no mark (the builder, the CLI, an SDK) has none, and a
run is restarted only from where it was sent from.

The cases read the control's origin with ``getattr`` so that each runs, and fails on what it checks, on a control
that keeps no origin.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, Optional, Tuple
from unittest.mock import AsyncMock

import pytest

import ai.account
from ai.modules.task.task_server_facade import _InProcessConn
from ai.modules.task.types import TaskError

from . import test_app_pipe_by_reference as by_reference
from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _caller, _pipeline, _server

# The runtime-model fixtures, shared with the engine-sharing tests, and the by-reference app version
catalog = sharing.catalog
clock = sharing.clock
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving
app_version = by_reference.app_version

#: An app in another organization's namespace (the caller's is ``acme``, of ``org-1``)
APP = 'store.viewer'

#: The organization the server's record says owns the ``store`` namespace
STORE_ORG = 'org-store'

#: The platform's organization, which owns the ``rocketride`` namespace
PLATFORM_ORG = 'org-platform'


# =============================================================================
# HELPERS
# =============================================================================


@pytest.fixture
def publishers(monkeypatch):
    """The server's record of who owns a namespace: ``store`` and ``rocketride``; no other is claimed."""
    owners = AsyncMock(side_effect=lambda namespace: {'store': STORE_ORG, 'rocketride': PLATFORM_ORG}.get(namespace))
    monkeypatch.setattr(ai.account.account, 'get_org_of_developer_id', owners, raising=False)
    return owners


def _conn(ts) -> _InProcessConn:
    """An authenticated connection of the caller (``user-a`` of ``org-1``, namespace ``acme``) on ``ts``."""
    conn = _InProcessConn(ts)
    conn._account_info = _caller()
    conn._authenticated = True
    return conn


async def _execute(conn, **arguments) -> Dict[str, Any]:
    """Run ``execute`` (what ``use()`` sends) and return the response body."""
    response = await conn.on_execute(conn.build_request('execute', arguments=arguments))
    return response['body']


async def _submit(conn, **arguments) -> Dict[str, Any]:
    """Run ``rrext_submit`` with no data (the control is resolved, nothing delivered) and return the body."""
    response = await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments))
    return response['body']


async def _restart(conn, token: str, **arguments) -> Dict[str, Any]:
    """Run ``restart`` (what ``restart()`` sends) on a control with another pipeline."""
    pipeline = _pipeline(instructions=['second draft'])
    request = conn.build_request(
        'restart',
        arguments={'token': token, 'projectId': 'docBrain', 'source': 'webhook_1', 'pipeline': pipeline, **arguments},
    )
    response = await conn.on_restart(request)
    return response['body']


def _origin(ts, body: Dict[str, Any]) -> Optional[Tuple[str, str, Optional[int]]]:
    """The origin the answering control holds, as ``(app, publisher org, version)``, or None."""
    origin = getattr(ts._task_control[body['token']], 'sent_from', None)
    return None if origin is None else (origin.app_id, origin.publisher_org_id, origin.version)


# =============================================================================
# A RUN AN APP'S CLIENT SENDS
# =============================================================================


@pytest.mark.asyncio
async def test_a_run_an_apps_client_sends_is_kept_as_sent_from_that_app_and_its_publisher(
    catalog, engines, deployments, publishers
):
    """An execute and a spec submit: the control holds the app and the org the server's record names for it."""
    ts = _server()
    conn = _conn(ts)

    used = await _execute(conn, pipeline=_pipeline(), appId=APP, sentFrom=APP)
    submitted = await _submit(conn, pipeline=_pipeline(project_id='other'), appId=APP, sentFrom=APP)

    assert _origin(ts, used) == (APP, STORE_ORG, None)
    assert _origin(ts, submitted) == (APP, STORE_ORG, None)
    publishers.assert_any_await('store')


@pytest.mark.asyncio
async def test_a_calls_app_id_never_changes_where_the_run_came_from(catalog, engines, deployments, publishers):
    """A run labelled for another app is still sent from the app that sent it."""
    ts = _server()
    body = await _execute(_conn(ts), pipeline=_pipeline(), appId='acme.other', sentFrom=APP)

    assert _origin(ts, body) == (APP, STORE_ORG, None)
    assert ts._task_control[body['token']].app_id == 'acme.other'


@pytest.mark.asyncio
async def test_an_app_id_alone_is_a_label_and_marks_no_origin(catalog, engines, deployments, publishers):
    """A client-claimed app id (the SDK's, or an app's unmarked client) is not where a run came from."""
    ts = _server()
    body = await _execute(_conn(ts), pipeline=_pipeline(), appId=APP)

    assert _origin(ts, body) is None
    assert ts._task_control[body['token']].app_id == APP


@pytest.mark.asyncio
async def test_runs_sent_with_no_mark_have_no_origin(catalog, engines, deployments, publishers):
    """The builder's Play, the CLI and an SDK send no mark: their runs are the person's own."""
    ts = _server()
    conn = _conn(ts)

    used = await _execute(conn, pipeline=_pipeline())
    submitted = await _submit(conn, pipeline=_pipeline(project_id='other'))

    assert _origin(ts, used) is None and _origin(ts, submitted) is None
    publishers.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_app_of_the_callers_own_organization_is_published_by_it(catalog, engines, deployments, publishers):
    """The caller's own namespace is their organization's, from the session: nothing else is asked."""
    ts = _server()
    body = await _execute(_conn(ts), pipeline=_pipeline(), appId='acme.tool', sentFrom='acme.tool')

    assert _origin(ts, body) == ('acme.tool', 'org-1', None)
    publishers.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_app_whose_namespace_no_organization_claims_has_no_publisher(
    catalog, engines, deployments, publishers
):
    """The origin is kept with an empty publisher: never the caller's organization, never the platform's."""
    ts = _server()
    body = await _execute(_conn(ts), pipeline=_pipeline(), appId='nobody.tool', sentFrom='nobody.tool')

    assert _origin(ts, body) == ('nobody.tool', '', None)


@pytest.mark.asyncio
async def test_a_malformed_sent_from_starts_nothing(catalog, engines, deployments, publishers):
    """A sentFrom is an app's registry name: anything else is refused naming the field, before any run."""
    ts = _server()
    conn = _conn(ts)
    for bad in ('viewer', '', 7, 'acme/viewer.x'):
        with pytest.raises(TaskError) as err:
            await _execute(conn, pipeline=_pipeline(), sentFrom=bad)
        assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'sentFrom')
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_a_marked_run_never_takes_over_an_unmarked_control_of_its_key(catalog, engines, deployments, publishers):
    """The same spec for the same app, sent with no mark and then from the app, is two controls."""
    ts = _server()
    conn = _conn(ts)

    unmarked = await _execute(conn, pipeline=_pipeline(), appId=APP)
    marked = await _execute(conn, pipeline=_pipeline(instructions=['other']), appId=APP, sentFrom=APP)

    assert marked['token'] != unmarked['token']
    assert _origin(ts, unmarked) is None
    assert _origin(ts, marked) == (APP, STORE_ORG, None)
    # The same call again from the app answers with its own control
    again = await _execute(conn, pipeline=_pipeline(instructions=['other']), appId=APP, sentFrom=APP)
    assert again['token'] == marked['token']


@pytest.mark.asyncio
async def test_a_marked_run_with_no_app_id_never_takes_over_an_unmarked_control_of_its_address(
    catalog, engines, deployments, publishers
):
    """With no app id, the walk past the caller's own controls finds the unmarked run too: it is not taken over."""
    ts = _server()
    conn = _conn(ts)

    unmarked = await _execute(conn, pipeline=_pipeline())
    marked = await _execute(conn, pipeline=_pipeline(), sentFrom=APP)

    assert (marked['token'] != unmarked['token'], _origin(ts, unmarked), _origin(ts, marked)) == (
        True,
        None,
        (APP, STORE_ORG, None),
    )


# =============================================================================
# A BY-REFERENCE RUN
# =============================================================================


@pytest.mark.asyncio
async def test_a_by_reference_run_reports_its_publisher_from_the_version_the_server_loaded(
    catalog, engines, deployments, app_version, publishers
):
    """The app and its version are the loaded pipe's, the publisher the org whose store tree serves it."""
    ts = _server()
    conn = _conn(ts)

    plain = await _execute(conn, app=by_reference._app())
    marked = await _execute(conn, app=by_reference._app(), sentFrom=by_reference.APP)

    expected = (by_reference.APP, 'org-pub', by_reference.VERSION)
    assert _origin(ts, plain) == expected
    assert _origin(ts, marked) == expected
    publishers.assert_not_awaited()


# =============================================================================
# A RESTART
# =============================================================================


@pytest.mark.asyncio
async def test_a_run_is_restarted_only_from_where_it_was_sent_from(catalog, engines, deployments, publishers):
    """An app's run takes a new pipeline from that app alone; a run with no origin, from no app."""
    ts = _server()
    conn = _conn(ts)
    apps = await _execute(conn, pipeline=_pipeline(), appId=APP, sentFrom=APP)
    mine = await _execute(conn, pipeline=_pipeline())
    assert apps['token'] != mine['token']

    for token, sent_from in ((apps['token'], None), (apps['token'], 'store.other'), (mine['token'], APP)):
        extra = {} if sent_from is None else {'sentFrom': sent_from}
        with pytest.raises(TaskError) as err:
            await _restart(conn, token, **extra)
        assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'sentFrom')

    # From where each was sent from, the restart goes, and the origin stays
    assert (await _restart(conn, apps['token'], sentFrom=APP))['token'] == apps['token']
    assert (await _restart(conn, mine['token']))['token'] == mine['token']
    assert _origin(ts, apps) == (APP, STORE_ORG, None)
    assert _origin(ts, mine) is None


# =============================================================================
# WHAT CONSENT READS
# =============================================================================


@pytest.mark.asyncio
async def test_consent_reads_the_origin_through_one_function(catalog, engines, deployments, publishers):
    """sent_from_app is the control's origin, and its consent subject is the app as a whole."""
    from ai.credentials.consent import APP as APP_SUBJECT
    from ai.modules.task.task_origin import origin_subject, sent_from_app

    ts = _server()
    conn = _conn(ts)
    marked = ts._task_control[(await _execute(conn, pipeline=_pipeline(), appId=APP, sentFrom=APP))['token']]
    plain = ts._task_control[(await _execute(conn, pipeline=_pipeline(project_id='mine')))['token']]

    origin = sent_from_app(marked)
    assert sent_from_app(plain) is None
    subject = origin_subject(origin)
    assert (subject.kind, subject.publisher_org_id, subject.publisher, subject.name, subject.version) == (
        APP_SUBJECT,
        STORE_ORG,
        'store',
        APP,
        None,
    )


# =============================================================================
# CONSENT FOR A RUN SENT FROM AN APP
# =============================================================================

#: One use of a platform node: a pipeline the person sends with it alone never asks
USE = {
    'node': 'llm_1',
    'title': 'Claude',
    'provider': 'rocketride.llm_anthropic',
    'type': 'anthropic',
    'label': 'Anthropic',
    'name': 'Claude',
    'settings': {},
    'platformNode': True,
}


class _NoGrants:
    """A consent store that holds no grant."""

    def covering(self, **_query):
        return []


@pytest.fixture
def consent(monkeypatch):
    """
    Everything ``require_consent`` reads around its decision, held still: a store with no grant, the person's
    levels, the connection the use's name finds (theirs), who may answer (they may), and the platform's org.

    Only the decision is real: whose subject the run is, whether it is outside, and the refusal.
    """
    from ai.credentials import consent as consent_store
    from ai.modules.task import task_consent

    async def described(control):
        return [dict(USE)]

    async def levels(control):
        return [('user', 'user-a'), ('org', 'org-1')]

    async def found(uses, *, org_id, levels):
        return [(use, SimpleNamespace(scope='user', row_id='row-claude')) for use in uses]

    async def reach(told):
        return SimpleNamespace(may_change=lambda kind, owner: True)

    monkeypatch.setattr(task_consent, '_described_uses', described)
    monkeypatch.setattr(task_consent.task_credentials, 'run_levels', levels)
    monkeypatch.setattr(task_consent, '_found', found)
    monkeypatch.setattr(task_consent, 'answerer_reach', reach)
    monkeypatch.setattr(ai.account.account, 'platform_org_id', lambda: PLATFORM_ORG, raising=False)
    monkeypatch.setattr(consent_store, '_backend', _NoGrants())
    return task_consent.require_consent


async def _started(ts, **arguments):
    """The control a pipeline the caller sends starts, holding a connection."""
    body = await _execute(_conn(ts), **arguments)
    control = ts._task_control[body['token']]
    control.credentials = {'llm_1': object()}
    return control


@pytest.mark.asyncio
async def test_a_pipeline_sent_from_an_outside_publishers_app_asks_for_the_app_as_a_whole(
    catalog, engines, deployments, publishers, consent
):
    """Every connection it uses is asked for, the subject is the app, and another pipeline of it is the same subject."""
    ts = _server()
    first = await _started(ts, pipeline=_pipeline(), appId=APP, sentFrom=APP)
    second = await _started(ts, pipeline=_pipeline(project_id='other'), appId=APP, sentFrom=APP)

    asked = []
    for control in (first, second):
        with pytest.raises(TaskError) as err:
            await consent(control, _caller())
        assert err.value.code == TaskError.AUTH_REQUIRED
        asked.append(err.value.consent['subject'])
        assert [use['name'] for use in err.value.consent['uses']] == ['Claude']

    # No organization or registry name is on record here: the ids show the publisher and the app
    subject = {
        'kind': 'app',
        'publisherOrgId': STORE_ORG,
        'publisher': 'store',
        'publisherName': None,
        'name': APP,
        'title': None,
        'version': None,
    }
    assert asked == [subject, subject]


@pytest.mark.asyncio
async def test_a_pipeline_sent_from_an_app_of_the_persons_own_organization_or_the_platform_does_not_ask(
    catalog, engines, deployments, publishers, consent
):
    """The publisher is the person's organization or the platform's: their platform nodes run without a question."""
    ts = _server()
    for app in ('acme.tool', 'rocketride.tool'):
        control = await _started(ts, pipeline=_pipeline(project_id=app.split('.')[0]), appId=app, sentFrom=app)
        assert await consent(control, _caller()) is None
    # A pipeline sent with no mark, labelled for the outside app, is the person's own: no question either
    unmarked = await _started(ts, pipeline=_pipeline(project_id='mine'), appId=APP)
    assert await consent(unmarked, _caller()) is None
