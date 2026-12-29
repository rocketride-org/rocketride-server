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

"""An app runs its own pipe BY REFERENCE.

``app: {appId, pipe, version}`` on ``execute`` and ``rrext_submit``: the
server loads the pipe from a version it serves the caller, checks it is one
the version recorded at deploy and that its bytes are unchanged, and runs it
on a control marked by-reference on the trusted side: its index key ends in
``#ref``. Its nodes name their connections as any pipeline's do, each name
looked up on the caller's own levels.

Every refusal path has its test here: not entitled, a version without
``metadata.pipes``, a pipe not listed, a digest mismatch, a token override or
a body beside ``app``; and the guards: ``#ref`` isolation from a body-sent
control, and a by-reference mark never taken from the arguments.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from typing import Any, Callable, Dict, Optional
from unittest.mock import MagicMock

import pytest

import ai.account.app_deploy as app_deploy_mod
from ai.account.store import Store
from ai.modules.task import app_pipe
from ai.modules.task.task_control import REF_SUFFIX, AppPipeRef, TaskControl, control_key
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server_facade import _InProcessConn
from ai.modules.task.types import TaskError
from tests.ai.account.test_app_build import _TextBlobStore

from . import test_connection_names as names_tests
from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _caller, _pipeline, _server, frame_written

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving
# A store node that names its connection, and the keyring its name is looked up in
stores = names_tests.stores
ring = names_tests.ring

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
    """
    The engine's data path, in memory.

    An inline submit's process frame is answered as the engine answers it: the close body, the tree under the
    number the server's ``_caller`` named, in the wire form ``_send_data`` returns.
    """

    async def send(self, request: Dict[str, Any], *, on_send: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
        frame_written(on_send)
        arguments = request['arguments']
        if arguments['subcommand'] == 'process':
            tree = self.trace_ref(arguments['_caller']['traceId'])
            return {'body': {'objects': 1, 'answer': 'ok', 'traceId': tree}}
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
    assert control.by_reference == AppPipeRef(
        app_id=APP, version=VERSION, path=PIPE, project_id='docBrain', org_id='org-pub'
    )
    assert (control.app_id, control.developer_id, body['address']) == (APP, 'store', APP_ADDRESS)
    assert control.index_key == f'me.user-a.user-a.{APP_ADDRESS}@{APP}{REF_SUFFIX}.{VERSION}'
    assert control.pipeline['project_id'] == 'docBrain' and control.pipeline['name'] == 'Doc brain'
    # The entitlement asked for the version the call named; the registry read in the org whose tree serves it
    assert app_version.asked == [(APP, VERSION)]
    assert app_version.entries == [('org-pub', APP, VERSION)]


@pytest.mark.asyncio
async def test_a_by_reference_runs_node_names_its_connection_looked_up_on_the_callers_levels(
    catalog, engines, deployments, app_version, stores, ring
):
    """The app's pipe names its node's connection as any pipeline does: the caller's own, by that name."""
    shipped = {'pipeline': _pipeline(extra=names_tests._node(connection='Docs'))}
    pipe_bytes = json.dumps(shipped).encode('utf-8')
    app_version.files[f'{CONTENT}/source/{PIPE}'] = pipe_bytes
    app_version.pipes = [{'path': PIPE, 'projectId': 'docBrain', 'sha256': hashlib.sha256(pipe_bytes).hexdigest()}]
    ring.add(names_tests._row('row-theirs', 'user', 'DOCS'), 'user-a')

    ts = _server()
    body = await _execute(_conn(ts), app=_app())

    control = ts._task_control[body['token']]
    assert control.by_reference is not None
    assert control.credentials['store_1'].account.row_id == 'row-theirs'
    assert body['credentials'] == {'store_1': {'id': 'row-theirs', 'name': 'DOCS', 'level': 'user'}}
    assert ring.levels_asked() == [[('user', 'user-a'), ('team', 'team-1'), ('org', 'org-1')]]
    assert [arguments['name'] for name, arguments in ring.calls if name == 'named'] == ['Docs']


@pytest.mark.asyncio
async def test_a_by_reference_submit_delivers_through_the_apps_control(
    catalog, engines, deployments, app_version, data_path
):
    """rrext_submit takes app as its third exactly-one choice and runs it as a spec, stamped with the app."""
    ts = _server()
    body = await _submit(_conn(ts), app=_app(), data=b'hello')

    assert (body['answer'], body['resolved'], body['appId'], body['address']) == ('ok', '@me', APP, APP_ADDRESS)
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


@pytest.mark.asyncio
async def test_a_by_reference_run_takes_no_attachment_and_a_release_leaves_it_running(
    catalog, engines, deployments, app_version
):
    """An app's pipe run by reference is a registry version, not a sent pipeline: no execute attaches to it."""
    ts = _server()
    conn = _conn(ts)
    first = await _execute(conn, app=_app())
    await _execute(conn, app=_app())
    control = ts._task_control[first['token']]

    assert control.attached_conns == {}
    assert await ts.release_task_attachment(control, conn.get_connection_id(), created=True) is False
    assert ts._task_control.get(control.key) is control and control.release_on_empty is False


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
async def test_an_unmarked_pipe_of_the_version_is_refused_with_the_publish_again_sentence(
    catalog, engines, deployments, app_version
):
    """The pipe is a registry version's, as validate of it says: the run is told to publish again, and starts nothing."""
    from ai.modules.task.pipeline import FORMAT_MARKER_MISSING_VERSION

    ts = _server()
    unmarked = json.dumps({'pipeline': {k: v for k, v in _pipeline().items() if k != 'schema'}}).encode('utf-8')
    app_version.files[f'{CONTENT}/source/{PIPE}'] = unmarked
    app_version.pipes = [{'path': PIPE, 'projectId': 'docBrain', 'sha256': hashlib.sha256(unmarked).hexdigest()}]

    with pytest.raises(TaskError) as err:
        await _execute(_conn(ts), app=_app())

    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'pipeline')
    assert str(err.value) == FORMAT_MARKER_MISSING_VERSION
    assert len(ts._task_control) == 0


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
async def test_a_session_replaced_while_the_pipe_loads_starts_nothing(
    catalog, engines, deployments, app_version, monkeypatch
):
    """A second auth on the connection while the pipe loads: refused, never a run mixing two sessions' identities."""
    ts = _server()
    conn = _conn(ts, _caller('user-a', org='org-1'))
    served = app_version.served_dirs

    async def replaced_meanwhile(c, app_id, version):
        # What TaskConn._end_session and on_auth do to the connection
        c._account_info = _caller('user-b', dev_team='team-9', teams=('team-9',), org='org-2')
        c._session_epoch = getattr(c, '_session_epoch', 0) + 1
        return await served(c, app_id, version)

    monkeypatch.setattr(app_pipe, 'served_dirs', replaced_meanwhile)
    with pytest.raises(PermissionError, match='session changed'):
        await _execute(conn, app=_app())
    assert len(ts._task_control) == 0 and len(ts._engines) == 0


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
    assert ref_control.index_key == f'{body_control.index_key}{REF_SUFFIX}.{VERSION}'
    assert body_control.by_reference is None


def test_the_ref_suffix_is_a_by_reference_sent_runs_alone():
    """The key of a body-sent app run is unchanged; #ref.<version> needs an app and the me rung, one key per version."""
    plain = control_key('me', 'user-a', APP_ADDRESS, 'user-a', app_id=APP)
    assert plain == f'me.user-a.user-a.{APP_ADDRESS}@{APP}'
    assert control_key('me', 'user-a', APP_ADDRESS, 'user-a', app_id=APP, ref_version=3) == f'{plain}#ref.3'
    assert control_key('me', 'user-a', APP_ADDRESS, 'user-a', app_id=APP, ref_version=4) == f'{plain}#ref.4'
    with pytest.raises(ValueError):
        control_key('me', 'user-a', APP_ADDRESS, 'user-a', ref_version=3)
    with pytest.raises(ValueError):
        control_key('team', 'team-1', APP_ADDRESS, 'user-a', app_id=APP, ref_version=3)
    # A restart's identity copy keeps the mark, so both keys stay
    control = TaskControl(
        rung='me', userId='user-a', caller_id='user-a', address=APP_ADDRESS, app_id=APP, by_reference=_ref()
    )
    copied = control.identity_copy()
    assert (copied.by_reference, copied.index_key) == (control.by_reference, control.index_key)


def _ref(version: int = VERSION) -> AppPipeRef:
    return AppPipeRef(app_id=APP, version=version, path=PIPE, project_id='docBrain')


@pytest.mark.asyncio
async def test_a_by_reference_call_for_one_version_never_attaches_to_anothers_control(
    catalog, engines, deployments, app_version
):
    """v3 live, only v4 served: useExisting at v4 is a new control running v4's pipe, never v3's control."""
    ts = _server()
    conn = _conn(ts)
    v3 = await _execute(conn, app=_app())

    # Version 4 ships another body under the same project id; version 3 is no longer served
    v4_bytes = json.dumps({'pipeline': _pipeline(instructions=['v4'])}).encode('utf-8')
    app_version.served = {VERSION + 1: SERVING_DIR}
    app_version.pipes = [{'path': PIPE, 'projectId': 'docBrain', 'sha256': hashlib.sha256(v4_bytes).hexdigest()}]
    app_version.files = {f'{CONTENT}/source/{PIPE}': v4_bytes}

    for use_existing in (True, False):
        v4 = await _execute(conn, app=_app(version=VERSION + 1), useExisting=use_existing)
        control = ts._task_control[v4['token']]
        assert v4['token'] != v3['token'] and v4['ignored'] == []
        assert control.by_reference.version == VERSION + 1
        assert control.pipeline['components'][1]['config'] == {'instructions': ['v4']}
    # The v3 control is untouched: its own version, its own pipe
    assert ts._task_control[v3['token']].by_reference.version == VERSION
    assert 'instructions' not in ts._task_control[v3['token']].pipeline['components'][1]['config']


@pytest.mark.asyncio
async def test_concurrent_by_reference_starts_of_two_versions_never_share_a_twin(catalog, engines, monkeypatch):
    """Two starts that passed the lookup together never hand a v4 start the v3 control.

    The same race within one version does collapse onto one control (useExisting): the second start waits in the
    pipe's admission behind the first and reads the lookup again there.
    """
    from ai.modules.task.types import EngineState

    from .test_task_engine_sharing import _copy

    release = asyncio.Event()

    async def held_start(self):
        await release.wait()
        self.state = EngineState.STARTING
        self._confirm_running()

    monkeypatch.setattr(TaskEngine, 'start_task', held_start)

    async def start(ts, pipeline, ref=None):
        request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline), 'useExisting': True}}
        result = await ts.start_task(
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
        return ts._task_control[result['token']]

    async def race(versions):
        ts = _server()
        arrivals: list = []
        try_start_lock = ts._engines.try_start_lock

        async def counting(key):
            arrivals.append(key)
            return await try_start_lock(key)

        monkeypatch.setattr(ts._engines, 'try_start_lock', counting)
        release.clear()
        # A body run of the app on the same engine holds the start gate while both by-reference starts wait
        holder = asyncio.ensure_future(start(ts, _copy()))
        launches = [
            asyncio.ensure_future(start(ts, _pipeline(instructions=[f'v{n}-{i}']), _ref(n)))
            for i, n in enumerate(versions)
        ]
        # Every start waits: at the engine's gate, or behind another start of its pipe in the admission
        while len(arrivals) + sum(gate.users - 1 for gate in ts._engines._control_starts.values()) < 3:
            await asyncio.sleep(0)
        release.set()
        _, *controls = await asyncio.gather(holder, *launches)
        return controls

    same = await race([VERSION, VERSION])
    assert same[0] is same[1]

    first, second = await race([VERSION, VERSION + 1])
    assert first is not second
    assert (first.by_reference.version, second.by_reference.version) == (VERSION, VERSION + 1)
    assert second.pipeline['components'][1]['config'] == {'instructions': [f'v{VERSION + 1}-1']}


# =============================================================================
# THE BY-REFERENCE MARK IS THE SERVER'S ALONE
# =============================================================================


@pytest.mark.asyncio
async def test_the_by_reference_mark_is_never_taken_from_arguments(catalog, engines, deployments, app_version):
    """A body call that sends anything shaped like the mark is still a body call: no mark, no #ref."""
    ts = _server()
    forged = {'appId': APP, 'version': VERSION, 'path': PIPE, 'project_id': 'docBrain'}
    body = await _execute(
        _conn(ts), pipeline=copy.deepcopy(_pipeline()), appId=APP, byReference=forged, by_reference=forged
    )
    control = ts._task_control[body['token']]
    assert control.by_reference is None and REF_SUFFIX not in control.index_key
    assert app_version.asked == []


# =============================================================================
# THE SOURCE FILE ON A BACKEND THAT KEEPS TEXT AS UTF-8 (Azure's semantics)
# =============================================================================

#: The store read itself, kept before the fixture replaces the seam
_READ_STORE_BYTES = app_pipe.read_store_bytes

#: A pipe's name, by what its bytes are: plain ASCII; characters above U+00FF, which write_bytes'
#: encoding never produces; Latin-1-range characters only, whose two readings are both well-formed
NAMES = {
    'ascii': 'Doc brain',
    'above U+00FF': 'Doc brain — 文档',
    'latin-1 range': 'Café über straße',
}

#: The two writers of a source/ tree: the deploy stores the file raw, the seeder through write_bytes
WRITERS = {'raw as the deploy writes': 'write_object', 'write_bytes as the seeder writes': 'write_bytes'}


def _named_pipe(name: str) -> bytes:
    """The pipe's file, its name as given (UTF-8, not escaped)."""
    return json.dumps({'pipeline': _pipeline(name=name)}, ensure_ascii=False).encode('utf-8')


async def _in_text_store(monkeypatch, app_version, recorded: bytes) -> _TextBlobStore:
    """The version's pipe recorded as ``recorded``, its source tree in a text backend the resolver reads for real."""
    backend = _TextBlobStore()
    monkeypatch.setattr(Store, '_instance', Store(backend))
    monkeypatch.setattr(app_pipe, 'read_store_bytes', _READ_STORE_BYTES)
    app_version.pipes = [{'path': PIPE, 'projectId': 'docBrain', 'sha256': hashlib.sha256(recorded).hexdigest()}]
    return backend


@pytest.mark.asyncio
@pytest.mark.parametrize('writer', list(WRITERS.values()), ids=list(WRITERS))
@pytest.mark.parametrize('name', list(NAMES.values()), ids=list(NAMES))
async def test_a_pipe_on_a_text_backend_runs_whichever_writer_stored_it(monkeypatch, app_version, name, writer):
    """The stored object is read raw; the raw bytes or their Latin-1 pair decoding, whichever is the recorded file, runs."""
    original = _named_pipe(name)
    backend = await _in_text_store(monkeypatch, app_version, original)
    await getattr(backend, writer)(f'{CONTENT}/source/{PIPE}', original)

    pipeline, ref = await app_pipe.resolve_app_pipe(None, {'app': _app()})

    assert pipeline['name'] == name and pipeline['project_id'] == 'docBrain'
    assert ref == AppPipeRef(app_id=APP, version=VERSION, path=PIPE, project_id='docBrain', org_id='org-pub')


@pytest.mark.asyncio
@pytest.mark.parametrize('writer', list(WRITERS.values()), ids=list(WRITERS))
async def test_latin1_range_text_is_settled_by_the_recorded_sha256_alone(monkeypatch, app_version, writer):
    """Each stored object has two well-formed, different readings; the one whose sha256 was recorded is returned."""
    original = _named_pipe(NAMES['latin-1 range'])
    where = f'{CONTENT}/source/{PIPE}'
    backend = await _in_text_store(monkeypatch, app_version, original)
    await getattr(backend, writer)(where, original)
    stored = backend.blobs[where]
    paired = stored.decode('utf-8').encode('latin-1')
    assert stored != paired and original in (stored, paired)

    for recorded in (stored, paired):
        assert await app_pipe.read_recorded_bytes(where, hashlib.sha256(recorded).hexdigest()) == recorded


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'stored, writer',
    [
        (_named_pipe('Doc brain (changed)'), 'write_object'),
        (_named_pipe('Doc brain — 文档 (changed)'), 'write_object'),
        (_named_pipe('Café über straße (changed)'), 'write_object'),
        (_named_pipe('Café über straße (changed)'), 'write_bytes'),
        (b'\x89PNG\r\n\x1a\n' + bytes(range(256)), 'write_object'),
    ],
    ids=['ascii', 'above U+00FF', 'latin-1 range raw', 'latin-1 range through write_bytes', 'not UTF-8'],
)
async def test_a_pipe_on_a_text_backend_matching_neither_reading_is_not_run(monkeypatch, app_version, stored, writer):
    """Neither reading is the recorded file: the same refusal as any changed file, never a read error."""
    backend = await _in_text_store(monkeypatch, app_version, _named_pipe(NAMES['latin-1 range']))
    await getattr(backend, writer)(f'{CONTENT}/source/{PIPE}', stored)

    with pytest.raises(RuntimeError) as err:
        await app_pipe.resolve_app_pipe(None, {'app': _app()})
    assert 'is not the file it shipped' in str(err.value)


@pytest.mark.asyncio
async def test_a_pipe_missing_from_a_text_backend_could_not_be_read(monkeypatch, app_version):
    """An object the store does not hold is still the read failure it was."""
    await _in_text_store(monkeypatch, app_version, _named_pipe(NAMES['ascii']))

    with pytest.raises(RuntimeError) as err:
        await app_pipe.resolve_app_pipe(None, {'app': _app()})
    assert 'could not be read' in str(err.value)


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
