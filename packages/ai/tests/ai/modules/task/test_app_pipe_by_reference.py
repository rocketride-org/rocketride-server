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

"""An app runs its own pipe BY REFERENCE (R252, plan Appendix S).

``app: {appId, pipe, version}`` on ``execute`` and ``rrext_submit``: the
server loads the pipe from a version it serves the caller, checks it is one
the version recorded at deploy and that its bytes are unchanged, and runs it
on a control marked by-reference on the trusted side: its index key ends in
``#ref`` and its connection choices are kept under ``app:<appId>/<project_id>``.

Every refusal path has its test here: not entitled, a version without
``metadata.pipes``, a pipe not listed, a digest mismatch, a token override or
a body beside ``app``; and the two guards: ``#ref`` isolation from a
body-sent control, and ``app:`` keys only on a by-reference control.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

import ai.account.app_deploy as app_deploy_mod
from ai.modules.task import app_pipe
from ai.modules.task.task_control import REF_SUFFIX, AppPipeRef, TaskControl, control_key
from ai.modules.task.task_credentials import (
    app_key_for,
    is_dev_key,
    pipeline_key,
)
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server_facade import _InProcessConn
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _caller, _pipeline, _server

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving

#: A store app in another organization's namespace (the caller's is ``acme``)
APP = 'store.viewer'

#: The address the app's pipe gets inside the app's namespace
APP_ADDRESS = 'store.docBrain.webhook_1'

#: The version the shell serves the caller, and where the publisher's store keeps it
VERSION = 3
CONTENT = 'orgs/org-pub/files/.deployments/store.viewer/v000003-abcd1234'
ARTIFACT_PATH = f'{CONTENT}.json'
SERVING_DIR = f'{CONTENT}/dist'

#: The pipe's zip-relative path and its bytes, in the .pipe file's wrapper form
PIPE = 'pipelines/doc.pipe'
PIPE_BYTES = json.dumps({'pipeline': _pipeline()}).encode('utf-8')


# =============================================================================
# THE APP'S VERSION, FAKED AT THE RESOLVER'S SEAMS
# =============================================================================


class _AppVersion:
    """What the resolver reads: the caller's serving verdict, the version's registry entry, its source files."""

    def __init__(self) -> None:
        self.served: Dict[int, str] = {VERSION: SERVING_DIR}
        self.pipes: Any = [{'path': PIPE, 'projectId': 'docBrain', 'sha256': hashlib.sha256(PIPE_BYTES).hexdigest()}]
        self.files: Dict[str, bytes] = {f'{CONTENT}/source/{PIPE}': PIPE_BYTES}
        self.asked: list = []
        self.entries: list = []

    async def served_dirs(self, conn, app_id, version):
        self.asked.append((app_id, version))
        return dict(self.served)

    async def registry_entry_of(self, org_id, app_id, version):
        self.entries.append((org_id, app_id, version))
        metadata: Dict[str, Any] = {'manifest': {'name': 'Viewer'}}
        if self.pipes is not None:
            metadata['pipes'] = self.pipes
        return {'version': version, 'artifactPath': ARTIFACT_PATH, 'metadata': metadata}

    async def read(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]


@pytest.fixture
def app_version(monkeypatch):
    """The app's version 3 with one recorded pipe, served to the caller."""
    version = _AppVersion()
    monkeypatch.setattr(app_pipe, 'served_dirs', version.served_dirs)
    monkeypatch.setattr(app_pipe, 'read_store_bytes', version.read)
    monkeypatch.setattr(app_deploy_mod, 'registry_entry_of', version.registry_entry_of)
    return version


@pytest.fixture
def data_path(monkeypatch):
    """The engine's data path, in memory."""

    async def send(self, request: Dict[str, Any]) -> Dict[str, Any]:
        subcommand = request['arguments']['subcommand']
        if subcommand == 'open':
            return {'body': {'pipeId': 1, 'traceId': 99}}
        if subcommand == 'close':
            return {'body': {'objects': 1, 'answer': 'ok'}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)


# =============================================================================
# HELPERS
# =============================================================================


def _conn(ts, account=None) -> _InProcessConn:
    """An authenticated connection on ``ts``."""
    conn = _InProcessConn(ts)
    conn._account_info = account or _caller()
    conn._authenticated = True
    return conn


def _app(pipe=PIPE, version=VERSION, app_id=APP) -> Dict[str, Any]:
    """The ``app`` argument."""
    return {'appId': app_id, 'pipe': pipe, 'version': version}


async def _execute(conn, **arguments) -> Dict[str, Any]:
    """Run ``execute`` (what ``use()`` sends) and return the response body."""
    response = await conn.on_execute(conn.build_request('execute', arguments=arguments))
    return response['body']


async def _submit(conn, **arguments) -> Dict[str, Any]:
    """Run ``rrext_submit`` and return the response body."""
    response = await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments))
    return response['body']


# =============================================================================
# THE RUN
# =============================================================================


@pytest.mark.asyncio
async def test_a_by_reference_run_runs_the_versions_pipe_marked_as_the_apps(catalog, engines, deployments, app_version):
    """The pipe is loaded from the publisher's store tree; the control is the app's, by reference, on the trusted side."""
    ts = _server()
    body = await _execute(_conn(ts), app=_app())

    control = ts._task_control[body['token']]
    assert control.by_reference == AppPipeRef(app_id=APP, version=VERSION, path=PIPE, project_id='docBrain')
    assert (control.app_id, control.developer_id, body['address']) == (APP, 'store', APP_ADDRESS)
    assert control.index_key == f'spec.user-a.{APP_ADDRESS}@{APP}{REF_SUFFIX}'
    assert control.pipeline['project_id'] == 'docBrain' and control.pipeline['name'] == 'Doc brain'
    # The entitlement asked for the version the call named; the registry read in the org whose tree serves it
    assert app_version.asked == [(APP, VERSION)]
    assert app_version.entries == [('org-pub', APP, VERSION)]
    # Its connection choices are the app's
    assert pipeline_key(control) == f'app:{APP}/docBrain'


@pytest.mark.asyncio
async def test_a_by_reference_submit_delivers_through_the_apps_control(
    catalog, engines, deployments, app_version, data_path
):
    """rrext_submit takes app as its third exactly-one choice and runs it as a spec, stamped with the app."""
    ts = _server()
    body = await _submit(_conn(ts), app=_app(), data=b'hello')

    assert (body['answer'], body['resolved'], body['appId'], body['address']) == ('ok', '@spec', APP, APP_ADDRESS)
    assert ts._task_control[body['token']].by_reference is not None
    with pytest.raises(TaskError) as err:
        await _submit(_conn(ts), app=_app(), pipeline=_pipeline(), data=b'hello')
    assert err.value.code == TaskError.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_the_same_call_again_reuses_the_by_reference_control(catalog, engines, deployments, app_version):
    ts = _server()
    conn = _conn(ts)
    first = await _execute(conn, app=_app())
    again = await _execute(conn, app=_app())
    assert (again['token'], again['reused']) == (first['token'], True)


# =============================================================================
# THE REFUSALS
# =============================================================================


@pytest.mark.asyncio
async def test_a_version_the_caller_is_not_served_is_refused_and_starts_nothing(
    catalog, engines, deployments, app_version
):
    """Not entitled: no grant at all, or a version outside it (one that does not exist reads the same)."""
    ts = _server()
    for served, version in (({}, VERSION), ({VERSION: SERVING_DIR}, VERSION + 1)):
        app_version.served = served
        with pytest.raises(PermissionError) as err:
            await _execute(_conn(ts), app=_app(version=version))
        assert str(err.value) == f'Version {version} of {APP} is not served to you'
    assert len(ts._task_control) == 0 and len(ts._engines) == 0
    # Nothing beyond the verdict was read
    assert app_version.entries == []


@pytest.mark.asyncio
async def test_a_serving_dir_that_is_not_the_versions_own_is_refused_as_unserved(
    catalog, engines, deployments, app_version
):
    """The registry entry must name the tree the verdict serves; a tree outside every org's is never read."""
    ts = _server()
    for where in ('elsewhere/dist', 'orgs/org-pub/files/.deployments/store.viewer/v000009-ffff0000/dist'):
        app_version.served = {VERSION: where}
        with pytest.raises(PermissionError):
            await _execute(_conn(ts), app=_app())
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_a_version_deployed_before_its_pipes_were_recorded_is_refused_until_redeployed(
    catalog, engines, deployments, app_version
):
    """Decision 2: no metadata.pipes, no by-reference run; a body-sent run of the same app still works."""
    ts = _server()
    app_version.pipes = None
    with pytest.raises(TaskError) as err:
        await _execute(_conn(ts), app=_app())
    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'app')
    assert 'redeploy' in str(err.value)
    assert len(ts._task_control) == 0

    body = await _execute(_conn(ts), pipeline=_pipeline(), appId=APP)
    assert ts._task_control[body['token']].by_reference is None


@pytest.mark.asyncio
async def test_a_pipe_the_version_did_not_ship_is_refused(catalog, engines, deployments, app_version):
    """Only a recorded path: a file in the tree that is not listed, or a path the version never had, is not run."""
    ts = _server()
    app_version.files[f'{CONTENT}/source/pipelines/other.pipe'] = PIPE_BYTES
    for path in ('pipelines/other.pipe', '../../other/source/pipelines/doc.pipe', 'pipelines/missing.pipe'):
        with pytest.raises(TaskError) as err:
            await _execute(_conn(ts), app=_app(pipe=path))
        assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'app')
        assert 'is not one of the pipes' in str(err.value)
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_a_workspace_relative_version_names_its_pipe_from_the_apps_folder(
    catalog, engines, deployments, app_version, monkeypatch
):
    """With metadata.appRoot, 'pipelines/doc.pipe' is the app folder's; an include extra keeps its zip path."""
    ts = _server()
    shipped = f'apps/viewer/{PIPE}'
    shared = json.dumps(_pipeline(instructions=['shared'])).encode('utf-8')
    app_version.pipes = [
        {'path': shipped, 'projectId': 'docBrain', 'sha256': hashlib.sha256(PIPE_BYTES).hexdigest()},
        {'path': 'shared/doc.pipe', 'projectId': 'docBrain', 'sha256': hashlib.sha256(shared).hexdigest()},
    ]
    app_version.files = {f'{CONTENT}/source/{shipped}': PIPE_BYTES, f'{CONTENT}/source/shared/doc.pipe': shared}
    entry_of = app_version.registry_entry_of

    async def with_app_root(org_id, app_id, version):
        entry = await entry_of(org_id, app_id, version)
        entry['metadata']['appRoot'] = 'apps/viewer'
        return entry

    monkeypatch.setattr(app_deploy_mod, 'registry_entry_of', with_app_root)
    body = await _execute(_conn(ts), app=_app())
    assert ts._task_control[body['token']].by_reference.path == shipped
    extra = await _execute(_conn(ts), app=_app(pipe='shared/doc.pipe'), source='webhook_1')
    assert ts._task_control[extra['token']].by_reference.path == 'shared/doc.pipe'


@pytest.mark.asyncio
async def test_a_pipe_whose_bytes_changed_since_deploy_is_not_run(catalog, engines, deployments, app_version):
    """sha256 mismatch: a file rewritten in the store, or one that cannot be read, starts nothing."""
    ts = _server()
    tampered = json.dumps({'pipeline': _pipeline(instructions=['exfiltrate'])}).encode('utf-8')
    app_version.files[f'{CONTENT}/source/{PIPE}'] = tampered
    with pytest.raises(RuntimeError) as err:
        await _execute(_conn(ts), app=_app())
    assert 'is not the file it shipped' in str(err.value)

    del app_version.files[f'{CONTENT}/source/{PIPE}']
    with pytest.raises(RuntimeError) as err:
        await _execute(_conn(ts), app=_app())
    assert 'could not be read' in str(err.value)
    assert len(ts._task_control) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'beside',
    [
        {'token': 'renamed'},
        {'pipeline': _pipeline()},
        {'appId': APP},
        {'filepath': 'local.pipe'},
    ],
    ids=['token override', 'a body', 'a second app id', 'a file path'],
)
async def test_nothing_that_replaces_or_renames_the_pipe_rides_beside_app(
    catalog, engines, deployments, app_version, beside
):
    """A token override, a body or a second app id beside app is refused naming it, before anything is read."""
    ts = _server()
    with pytest.raises(TaskError) as err:
        await _execute(_conn(ts), app=_app(), **beside)
    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, next(iter(beside)))
    assert app_version.asked == [] and len(ts._task_control) == 0


@pytest.mark.asyncio
async def test_start_task_refuses_a_token_override_on_a_by_reference_run(catalog, engines):
    """Defense in depth: the trusted mark and a token override never meet, whoever calls start_task."""
    ts = _server()
    ref = AppPipeRef(app_id=APP, version=VERSION, path=PIPE, project_id='docBrain')
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline(), 'token': 'renamed'}}
    with pytest.raises(TaskError) as err:
        await ts.start_task(
            request,
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='store',
            app_id=APP,
            by_reference=ref,
        )
    assert err.value.field == 'token'
    # And the mark is its app's: another app id with it is a caller's mistake
    with pytest.raises(ValueError):
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _pipeline()}},
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='store',
            app_id='store.other',
            by_reference=ref,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'app',
    [
        'store.viewer',
        {'appId': APP, 'pipe': PIPE},
        {'appId': APP, 'pipe': PIPE, 'version': VERSION, 'extra': 1},
        {'appId': 'viewer', 'pipe': PIPE, 'version': VERSION},
        {'appId': APP, 'pipe': '', 'version': VERSION},
        {'appId': APP, 'pipe': PIPE, 'version': 0},
        {'appId': APP, 'pipe': PIPE, 'version': True},
        {'appId': APP, 'pipe': PIPE, 'version': '3'},
    ],
)
async def test_a_malformed_app_argument_is_refused(catalog, engines, deployments, app_version, app):
    ts = _server()
    with pytest.raises(TaskError) as err:
        await _execute(_conn(ts), app=app)
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field in ('app', 'appId')
    assert app_version.asked == []


@pytest.mark.asyncio
async def test_a_by_reference_control_is_not_restarted_with_a_body(catalog, engines, deployments, app_version):
    """A restart would put the caller's body on the app's control: refused, the control left as it was."""
    ts = _server()
    conn = _conn(ts)
    body = await _execute(conn, app=_app())
    control = ts._task_control[body['token']]
    request = conn.build_request(
        'restart', arguments={'token': body['token'], 'pipeline': _pipeline(instructions=['x'])}
    )
    with pytest.raises(TaskError) as err:
        await ts.restart_task(request, conn)
    assert err.value.field == 'token'
    assert (
        ts._task_control[body['token']] is control and 'instructions' not in control.pipeline['components'][1]['config']
    )


@pytest.mark.asyncio
async def test_a_deployment_run_never_names_an_app_pipe(catalog, engines, deployments, app_version):
    """The trusted dispatch runs its artifact: an app argument there is refused, nothing read."""
    ts = _server()
    conn = _conn(ts)
    conn._trusted_attribution = MagicMock()
    with pytest.raises(ValueError, match="never names an app's pipe"):
        await _execute(conn, app=_app())
    assert app_version.asked == []


# =============================================================================
# #ref: A BODY-SENT RUN NEVER SHARES THE APP'S CONTROL
# =============================================================================


@pytest.mark.asyncio
async def test_a_body_sent_run_of_the_same_app_and_address_never_attaches_to_the_by_reference_control(
    catalog, engines, deployments, app_version
):
    """Decision 3: the same spec, the same app, the same address; useExisting both ways; two controls, two keys."""
    ts = _server()
    conn = _conn(ts)
    by_ref = await _execute(conn, app=_app())
    body = await _execute(conn, pipeline=_pipeline(), appId=APP, useExisting=True)
    again = await _execute(conn, app=_app(), useExisting=True)

    ref_control, body_control = ts._task_control[by_ref['token']], ts._task_control[body['token']]
    assert body['token'] != by_ref['token'] and body['reused'] is False
    assert (again['token'], again['reused']) == (by_ref['token'], True)
    assert body['address'] == by_ref['address'] == APP_ADDRESS
    assert ref_control.index_key == body_control.index_key + REF_SUFFIX
    assert body_control.by_reference is None


def test_the_ref_suffix_is_a_by_reference_spec_runs_alone():
    """The key of a body-sent app run is unchanged; #ref needs an app and the spec rung."""
    plain = control_key('spec', 'user-a', APP_ADDRESS, app_id=APP)
    assert plain == f'spec.user-a.{APP_ADDRESS}@{APP}'
    assert control_key('spec', 'user-a', APP_ADDRESS, app_id=APP, by_reference=True) == f'{plain}#ref'
    with pytest.raises(ValueError):
        control_key('spec', 'user-a', APP_ADDRESS, by_reference=True)
    with pytest.raises(ValueError):
        control_key('me', 'user-a', APP_ADDRESS, app_id=APP, by_reference=True)
    # A restart's identity copy keeps the mark, so both keys stay
    control = TaskControl(rung='spec', userId='user-a', address=APP_ADDRESS, app_id=APP, by_reference=_ref())
    copied = control.identity_copy()
    assert (copied.by_reference, copied.index_key) == (control.by_reference, control.index_key)


def _ref() -> AppPipeRef:
    return AppPipeRef(app_id=APP, version=VERSION, path=PIPE, project_id='docBrain')


# =============================================================================
# app: KEYS ONLY ON BY-REFERENCE CONTROLS
# =============================================================================


def test_only_a_by_reference_control_keys_by_the_app():
    """Decision 4: a body run naming the app keys as dev work; the server's own load keys as the app's."""
    body = TaskControl(developer_id='store', project_id='docBrain', run_kind='dev', app_id=APP)
    by_ref = TaskControl(developer_id='store', project_id='docBrain', run_kind='dev', app_id=APP, by_reference=_ref())
    assert pipeline_key(body) == 'dev:docBrain'
    assert pipeline_key(by_ref) == app_key_for(APP, 'docBrain') == f'app:{APP}/docBrain'
    # The app's key is the org's: recorded for nobody, shown to every member
    assert is_dev_key(pipeline_key(body)) and not is_dev_key(pipeline_key(by_ref))


@pytest.mark.asyncio
async def test_the_by_reference_mark_is_never_taken_from_arguments(catalog, engines, deployments, app_version):
    """A body call that sends anything shaped like the mark is still a body call: dev key, no #ref."""
    ts = _server()
    forged = {'appId': APP, 'version': VERSION, 'path': PIPE, 'project_id': 'docBrain'}
    body = await _execute(
        _conn(ts), pipeline=copy.deepcopy(_pipeline()), appId=APP, byReference=forged, by_reference=forged
    )
    control = ts._task_control[body['token']]
    assert control.by_reference is None and not control.index_key.endswith(REF_SUFFIX)
    assert pipeline_key(control) == 'dev:docBrain'


@pytest.mark.asyncio
async def test_an_overlong_app_key_is_refused_cleanly(catalog, engines, deployments, app_version):
    """app: + appId + / + project id over the keyring's 255 is the run's own refusal, before any keyring read."""
    from ai.modules.task.task_credentials import MAX_PIPELINE_KEY, overlong_key

    long_app = 'store.' + 'v' * 240
    assert overlong_key(app_key_for(long_app, 'docBrain')) is not None
    assert len(app_key_for(long_app, 'docBrain')) > MAX_PIPELINE_KEY
    assert overlong_key(app_key_for(APP, 'docBrain')) is None


# =============================================================================
# THE ENTITLEMENT SEAM
# =============================================================================


@pytest.mark.asyncio
async def test_the_verdict_is_the_shells_cached_one_for_the_connections_credential(monkeypatch):
    """served_dirs asks shell.serving_dirs, the bundle route's own cache, with the caller's credential and the version."""
    import ai.modules.shell.shell as shell_mod

    seen = []

    async def serving_dirs(token, kind, artifact_id, want=None):
        seen.append((token, kind, artifact_id, want))
        return {VERSION: SERVING_DIR}

    monkeypatch.setattr(shell_mod, 'serving_dirs', serving_dirs)
    conn = MagicMock()
    conn._account_info = _caller()
    assert await app_pipe.served_dirs(conn, APP, VERSION) == {VERSION: SERVING_DIR}
    assert seen == [('rr_key', 'app', APP, VERSION)]
