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
What a launch is handed, the operator's outbound setting, and the keyring the server registers.

A launch is handed no token, no ``egress`` block and no launch line: a node's doors ride the data channel,
which already knows its engine, and the doors start themselves on the first door request
(``ai.doors.service.serve``; its own tests are ``tests/ai/doors``). What the server still does as it starts is
read and check ``RR_OUTBOUND_PROXY`` and ``RR_OUTBOUND_CA_FILE``, which every task then reads from its own
environment, and register the keyring the credential call answers from.
"""

from __future__ import annotations

import itertools
import json
import os
import sys
import tempfile
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketride import TASK_STATE

from ai.account.server_bus import (
    MemoryServerBus,
    install_server_bus,
)
from ai.credentials.keyring import keyring_backend, set_keyring_backend
from ai.modules.task import credential_scrub
from ai.modules.task.task_engine import TaskEngine, filter_subprocess_env
from ai.modules.task.task_server import ControlRegistry, OutboundStartError, TaskServer

from . import test_task_engine as engine_tests

CONTROL_ID = '=control/' + 'a' * 32


@pytest.fixture(autouse=True)
def bus():
    """
    A fresh in-process server bus for every test.

    ``start_doors`` subscribes the server to the process's bus, so a test
    that starts a proxy and never shuts it down would otherwise leave its
    subscription for every later test in the process to deliver to.
    """
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


@pytest.fixture(autouse=True)
def operator_group(monkeypatch):
    """
    No operator group held around any test here, and no developer's own proxy variables read into one.

    ``start_doors`` holds the outbound proxy's password, and those of the server's ambient ``HTTP_PROXY``,
    ``HTTPS_PROXY`` and ``ALL_PROXY``, in a masking group every later masking call in the process reads
    (``credential_scrub.register_operator``). A test that read the setting would leave it for every later test on its
    worker to mask with, and a developer's real proxy password would join it. The ambient variables are unset in
    either case, so a test that wants one sets it, and the group is removed before and after: cleared, not saved and
    restored, as for the keyring (tests/conftest.py).
    """
    for name in credential_scrub.AMBIENT_PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    with credential_scrub._lock:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)
    yield
    with credential_scrub._lock:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


class _LaunchStop(Exception):
    """Raised by the stand-in runtime to end a start once it has the launch."""


def _server(config: Optional[Dict[str, Any]] = None) -> TaskServer:
    """A TaskServer shell with what a launch consults."""
    ts = TaskServer.__new__(TaskServer)
    ts._engines_stopping = set()
    ts._config = config or {}
    ts._engine_ids = itertools.count(1)
    ts._node_id = 1
    ts._task_control = ControlRegistry()
    return ts


def _launchable(ts: TaskServer, *, runtime: str = 'spawn', start=None):
    """
    An engine that start_task drives to its runtime, served by ``ts``.

    The runtime is a stand-in: it records the ``LaunchSpec`` and ends the start
    with ``_LaunchStop`` (or runs ``start``). The run's end is the real
    ``_terminated``; the teardown behind it is stubbed.

    Args:
        ts: The server.
        runtime: The runtime's name.
        start: The runtime's start, if not the recording one.

    Returns:
        ``(engine, launches)``: ``launches`` collects each ``LaunchSpec``.
    """
    t = engine_tests._task(pipeline={'schema': 2, 'source': 'src-id', 'components': []})
    t._server = ts
    t._holds = {CONTROL_ID: True}
    t._status = SimpleNamespace(state=TASK_STATE.NONE.value, completed=False, startTime=None)
    t._launch_args = {}
    t._check_pipeline = MagicMock()
    t._is_debugging = MagicMock(return_value=False)
    t._send_status_update = AsyncMock()
    t._build_subprocess_env = AsyncMock(return_value={'PATH': '/usr/bin'})
    t._teardown = AsyncMock()
    launches: List[Any] = []

    async def record(spec):
        launches.append(spec)
        raise _LaunchStop()

    # A runtime that delivers the launch line (as spawn does): it rides the spec
    t._launcher = SimpleNamespace(
        name=runtime,
        task_data_path=tempfile.gettempdir(),
        start=start or record,
        delivers_launch_line=True,
        isolated=False,
    )
    return t, launches


# ---------------------------------------------------------------------------
# The task file of a launch
# ---------------------------------------------------------------------------


async def test_a_launch_carries_no_egress_block_and_no_launch_line():
    """A door request names no engine and proves nothing, so a launch is handed no token: nothing rides its line."""
    ts = _server()
    t, launches = _launchable(ts)
    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    (spec,) = launches
    assert set(json.loads(spec.task_file)) == {'config', 'paths', 'nodeId', 'taskId', 'type'}
    assert spec.launch_line is None


# ---------------------------------------------------------------------------
# The engine's end: every end of the run
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Start and stop with the server
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# The doors' start and stop with the server
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# The operator's outbound proxy and CA bundle: checked at start, carried on the launch
# ---------------------------------------------------------------------------

_PROXY_PASSWORD = 'pr0xy-S3cret!'  # gitleaks:allow (a fixture: the tests prove it never comes back)


async def test_an_outbound_proxy_that_cannot_be_used_stops_the_boot_naming_the_variable_never_the_value(
    monkeypatch, file_keyring
):
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'socks5://ops:pr0xy-S3cret%21@proxy.corp.example:1080')
    ts = _server()

    with pytest.raises(OutboundStartError) as stopped:
        ts.read_outbound_setting()

    message = str(stopped.value)
    assert message.startswith('The outbound setting cannot be used: RR_OUTBOUND_PROXY is not a usable proxy URL')
    assert 'S3cret' not in message and 'ops' not in message and 'proxy.corp' not in message
    # The boot's own refusal is the same text (eaas: SystemExit(str(e)))
    assert isinstance(stopped.value, OutboundStartError)


@pytest.mark.parametrize('config', [{}, {'runtime': ''}, {'runtime': 'spawn'}], ids=['unset', 'empty', 'spawn'])
async def test_an_outbound_setting_with_spawn_tasks_starts_the_server_as_before(monkeypatch, file_keyring, config):
    """Spawn, named or by default: the server keeps the setting it read."""
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    ts = _server(config=config)

    ts.read_outbound_setting()

    assert ts._outbound is not None and ts._outbound.proxy == 'http://proxy.corp.example:3128'
    await ts.shutdown()


async def test_unset_a_launch_carries_no_block(monkeypatch):
    monkeypatch.delenv('RR_OUTBOUND_PROXY', raising=False)
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    t, launches = _launchable(_server())
    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)
    (spec,) = launches
    assert 'egress' not in json.loads(spec.task_file) and spec.launch_line is None


def _operator_pem(directory) -> str:
    """A self-signed certificate's PEM text, made by the TLS test helper (loaded by path: it imports no engine)."""
    import importlib.util
    from pathlib import Path

    helper = Path(__file__).parents[2] / 'common' / 'utils' / 'tls_test_server.py'
    spec = importlib.util.spec_from_file_location('egress_wiring_tls_test_server', helper)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cert, _key = module.make_cert(Path(directory))
    return Path(cert).read_text(encoding='ascii')


def test_the_start_masks_the_operators_proxy_password_and_the_ambient_ones(monkeypatch, file_keyring):
    """start_doors holds the outbound proxy's password, and the ambient proxy variables' ones, for every control."""
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    monkeypatch.setenv('HTTPS_PROXY', 'http://corp:Ambient-pw-77@proxy.corp.example:8080')
    ts = _server()
    try:
        ts.read_outbound_setting()
        masked = credential_scrub.mask('a pr0xy-S3cret! b pr0xy-S3cret%21 c Ambient-pw-77', ['any-control'])
        assert masked == 'a *** b *** c ***'
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


#: The password the pair below starts egress with; the second test checks that nothing masks it any more
_OUTBOUND_LOGIN_WORD = 'Leaked-pr0xy-pw-1'
#: An ambient proxy password, as a developer's own HTTPS_PROXY would carry one
_AMBIENT_LOGIN_WORD = 'Dev-machine-pw-2'


def test_a_start_holds_the_operators_group_past_its_own_return(monkeypatch, file_keyring):
    """
    The first of a pair: a start holds the group and this test leaves it held, as the other starts here do.

    In file order, the test after it is the next one on the same worker, and it must find nothing held
    (operator_group removes it). An ambient HTTPS_PROXY is set too, as a developer's machine would have it.
    """
    monkeypatch.setenv('RR_OUTBOUND_PROXY', f'http://ops:{_OUTBOUND_LOGIN_WORD}@proxy.corp.example:3128')
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    monkeypatch.setenv('HTTPS_PROXY', f'http://dev:{_AMBIENT_LOGIN_WORD}@proxy.home.example:8080')
    ts = _server()
    ts.read_outbound_setting()
    assert credential_scrub.held_count(credential_scrub.OPERATOR_KEY) > 0
    assert credential_scrub.mask(f'{_OUTBOUND_LOGIN_WORD} {_AMBIENT_LOGIN_WORD}', ['any-control']) == '*** ***'


def test_a_later_test_finds_no_operator_group_an_earlier_start_left():
    """
    The second of the pair: the group the start before it held is gone, the ambient password with it.

    Without operator_group this fails whenever it runs after the first on its worker: both passwords the earlier
    start held still mask this test's text. No ambient proxy variable is left for a start here to read either.
    """
    # The ordering limit: this proves the fixture only when it runs after the first of the pair on the same worker,
    # as it does in file order (-p no:randomly, one worker or any xdist split that keeps the file together). Shuffled
    # by pytest-randomly or split across workers it can pass without proving anything; it never fails falsely
    assert credential_scrub.held_count(credential_scrub.OPERATOR_KEY) == 0
    text = f'{_OUTBOUND_LOGIN_WORD} {_AMBIENT_LOGIN_WORD}'
    assert credential_scrub.mask(text, ['any-control']) == text
    for name in credential_scrub.AMBIENT_PROXY_VARIABLES:
        assert name not in os.environ and name.lower() not in os.environ


# ---------------------------------------------------------------------------
# The keyring: the OSS file unless one is registered
# ---------------------------------------------------------------------------


class _FileKeyring:
    """A stand-in for the OSS keyring file's backend: records the path it was built on."""

    def __init__(self, path: str) -> None:
        self.path = path


@pytest.fixture
def file_keyring(monkeypatch):
    """``ai.credentials.credentials_file`` replaced by the stand-in; no keyring registered after."""
    monkeypatch.setitem(
        sys.modules, 'ai.credentials.credentials_file', SimpleNamespace(FileKeyringBackend=_FileKeyring)
    )
    yield
    set_keyring_backend(None)


async def test_a_keyring_already_registered_is_kept_and_outlives_the_shutdown(monkeypatch, file_keyring):
    """The SaaS extension's keyring is theirs: the server neither replaces it nor removes it."""
    theirs = object()
    set_keyring_backend(theirs)
    ts = _server()

    ts.read_outbound_setting()
    assert keyring_backend() is theirs
    await ts.shutdown()
    assert keyring_backend() is theirs


async def test_a_keyring_module_that_cannot_load_is_a_server_with_no_keyring(monkeypatch):
    """Every credential then fails closed; the server still starts."""
    monkeypatch.setitem(sys.modules, 'ai.credentials.credentials_file', None)
    ts = _server()

    ts.read_outbound_setting()

    assert keyring_backend() is None
    await ts.shutdown()


# ---------------------------------------------------------------------------
# The default keyring: registered with the server, dropped on shutdown
# ---------------------------------------------------------------------------


@pytest.fixture
def homes(monkeypatch, tmp_path):
    """
    A home folder and an engine folder of the test's own: ``Path.home()`` and ``sys.executable`` point into them.

    Path.home() reads USERPROFILE on Windows and HOME elsewhere, so both are set.

    Returns:
        ``(home, engine)``: the two folders, both empty.
    """
    home = tmp_path / 'home'
    engine = tmp_path / 'engine'
    home.mkdir()
    engine.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setattr(sys, 'executable', str(engine / ('engine.exe' if os.name == 'nt' else 'engine')))
    return home, engine


async def test_the_server_registers_the_keyring_file_in_the_home_folder_and_drops_it_on_shutdown(
    monkeypatch, file_keyring, homes
):
    """No keyring yet: credentials.json in <home>/.rocketlib, beside the default store, which an upgrade keeps."""
    home, _ = homes
    ts = _server()

    ts.read_outbound_setting()

    backend = keyring_backend()
    assert isinstance(backend, _FileKeyring)
    assert backend.path == os.path.join(str(home), '.rocketlib', 'credentials.json')
    await ts.shutdown()
    assert keyring_backend() is None


async def test_connections_left_in_the_engine_folder_are_named_once_and_never_read(monkeypatch, homes):
    """
    Files an older engine kept beside itself are not read, copied or moved: one warning names both places.

    The keyring is registered on the home folder's file, never on the engine folder's.
    """
    from ai.modules.task import task_server

    home, engine = homes
    warned: List[str] = []
    monkeypatch.setattr(task_server, 'warning', warned.append)
    # Not a keyring file at all: reading it would raise, so an empty listing proves it was never read
    old = engine / 'credentials.json'
    old.write_bytes(b'not a keyring')
    (engine / 'credentials.key').write_bytes(b'k' * 32)

    _server().read_outbound_setting()

    backend = keyring_backend()
    new = os.path.join(str(home), '.rocketlib', 'credentials.json')
    assert backend.path == new
    assert backend.list() == []
    named = [line for line in warned if str(old) in line]
    assert len(named) == 1 and new in named[0]
    # Left as it was, and nothing made beside it
    assert old.read_bytes() == b'not a keyring'
    assert sorted(path.name for path in engine.iterdir()) == ['credentials.json', 'credentials.key']


async def test_no_warning_once_the_home_folder_holds_the_connections(monkeypatch, homes):
    """Files moved by hand leave the engine folder's copies unnamed: the server reads the home folder's."""
    from ai.modules.task import task_server

    home, engine = homes
    warned: List[str] = []
    monkeypatch.setattr(task_server, 'warning', warned.append)
    # Both places hold the files: the moved copy and the one left behind
    (engine / 'credentials.json').write_bytes(b'not a keyring')
    folder = home / '.rocketlib'
    folder.mkdir()
    (folder / 'credentials.json').write_bytes(b'{}')

    _server().read_outbound_setting()

    assert [line for line in warned if 'credentials.json' in line] == []


async def test_saving_a_connection_makes_the_home_folder_and_writes_nothing_beside_the_engine(homes):
    """The first save makes <home>/.rocketlib (owner-only on POSIX) with the file and its key, and nothing else."""
    home, engine = homes

    _server().read_outbound_setting()
    keyring_backend().create('org-1', 'user', 'user-1', 'openai', 'work', json.dumps({'apikey': 'sk-test'}))

    folder = home / '.rocketlib'
    assert (folder / 'credentials.json').is_file() and (folder / 'credentials.key').is_file()
    assert list(engine.iterdir()) == []
    if os.name != 'nt':
        assert folder.stat().st_mode & 0o777 == 0o700


async def test_a_server_with_no_home_folder_registers_no_keyring_and_says_why_once(monkeypatch, file_keyring):
    """The temp folder never holds the keyring: another local user could plant a key and connections sealed under it."""
    from pathlib import Path

    from ai.modules.task import task_server

    warned: List[str] = []
    monkeypatch.setattr(task_server, 'warning', warned.append)

    def no_home(cls):
        """Path.home() on a server whose user has no home folder."""
        raise RuntimeError('Could not determine home directory.')

    monkeypatch.setattr(Path, 'home', classmethod(no_home))
    ts = _server()

    ts.read_outbound_setting()

    # No keyring: every credential fails closed; one warning says why, naming the variable
    assert keyring_backend() is None
    said = [line for line in warned if 'home folder' in line]
    assert len(said) == 1 and ('USERPROFILE' if os.name == 'nt' else 'HOME') in said[0]
    await ts.shutdown()


def _plant_symlink(home, elsewhere, monkeypatch) -> None:
    """``<home>/.rocketlib`` is a link to a folder elsewhere."""
    os.symlink(elsewhere, home / '.rocketlib', target_is_directory=True)


def _plant_group_writable(home, elsewhere, monkeypatch) -> None:
    """``<home>/.rocketlib`` is writable by its group."""
    (home / '.rocketlib').mkdir()
    os.chmod(home / '.rocketlib', 0o770)


def _plant_world_writable(home, elsewhere, monkeypatch) -> None:
    """``<home>/.rocketlib`` is writable by every user."""
    (home / '.rocketlib').mkdir()
    os.chmod(home / '.rocketlib', 0o707)


def _plant_foreign_owner(home, elsewhere, monkeypatch) -> None:
    """``<home>/.rocketlib`` is owned by another user than the server's."""
    (home / '.rocketlib').mkdir(mode=0o700)
    euid = os.geteuid()
    monkeypatch.setattr(os, 'geteuid', lambda: euid + 1)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX owner and mode checks: Windows folders carry access lists instead')
@pytest.mark.parametrize('plant', [_plant_symlink, _plant_group_writable, _plant_world_writable, _plant_foreign_owner])
async def test_a_keyring_folder_another_user_could_have_planted_is_not_read(monkeypatch, homes, tmp_path, plant):
    """A link, a folder of another owner, or one others may write in: no keyring, one warning naming the folder."""
    from ai.modules.task import task_server

    home, _ = homes
    elsewhere = tmp_path / 'planted'
    elsewhere.mkdir(mode=0o700)
    warned: List[str] = []
    monkeypatch.setattr(task_server, 'warning', warned.append)
    plant(home, elsewhere, monkeypatch)

    _server().read_outbound_setting()

    assert keyring_backend() is None
    said = [line for line in warned if '.rocketlib' in line]
    assert len(said) == 1


# ==== The outbound setting: in a task's environment, on no launch line ============================


async def test_the_outbound_setting_reaches_a_task_in_its_environment_and_on_no_launch_line(
    monkeypatch, file_keyring, tmp_path
):
    """The two variables pass the task's environment allowlist, and the server sends no line.

    Failing first: both names were among those no task ever gets, and the setting rode the launch line's egress
    section, which only a spawn task was sent.
    """
    cert = tmp_path / 'operator.pem'
    cert.write_text(_operator_pem(tmp_path), encoding='ascii')
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    monkeypatch.setenv('RR_OUTBOUND_CA_FILE', str(cert))
    ts = _server()

    ts.read_outbound_setting()
    t, launches = _launchable(ts)
    t._build_subprocess_env = AsyncMock(return_value=filter_subprocess_env(os.environ, hosted_or_shared_host=False))
    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    (spec,) = launches
    assert spec.env['RR_OUTBOUND_PROXY'] == 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128'
    # As the server normalised it: absolute, and no symbolic link
    assert spec.env['RR_OUTBOUND_CA_FILE'] == os.path.realpath(str(cert))
    assert spec.launch_line is None
    task = json.loads(spec.task_file)
    assert 'egress' not in task and 'launchLine' not in task and b'S3cret' not in spec.task_file
    # A hosted task is given them as well, the proxy's login included: it is the one URL a task is meant to
    # get with its credentials. Failing first: the hosted check for URLs with a login refused the server's boot
    hosted = filter_subprocess_env(os.environ, hosted_or_shared_host=True)
    assert hosted['RR_OUTBOUND_PROXY'] == os.environ['RR_OUTBOUND_PROXY']
    assert hosted['RR_OUTBOUND_CA_FILE'] == os.environ['RR_OUTBOUND_CA_FILE']
    # Any other URL with a login is still refused there
    monkeypatch.setenv('HTTPS_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    with pytest.raises(ValueError, match='HTTPS_PROXY holds a URL with a user name or password'):
        filter_subprocess_env(os.environ, hosted_or_shared_host=True)


@pytest.mark.parametrize('runtime', ['docker', 'k8s'])
async def test_an_outbound_setting_with_tasks_in_containers_or_pods_starts(
    monkeypatch, file_keyring, tmp_path, runtime
):
    """Failing first: the boot was refused under docker and k8s, whose tasks the launch line never reached."""
    cert = tmp_path / 'operator.pem'
    cert.write_text(_operator_pem(tmp_path), encoding='ascii')
    monkeypatch.setenv('RR_OUTBOUND_CA_FILE', str(cert))
    ts = _server(config={'runtime': runtime})

    ts.read_outbound_setting()

    assert ts._outbound is not None and 'BEGIN CERTIFICATE' in ts._outbound.ca_pem


def test_the_docker_runtime_copies_the_operators_ca_file_in_owned_by_the_tasks_user(tmp_path):
    """Copied in with the task file, never bind mounted: a CA file readable by root alone is readable by the task.

    Failing first: the file was bind mounted, which keeps the host's owner and mode, so a root-owned 0600 file
    stopped every task of a server that had started on it.
    """
    import io
    import tarfile

    from ai.modules.task.launcher.docker import CONST_IMAGE_GID, CONST_IMAGE_UID, DockerError, DockerLauncher, task_tar

    cert = tmp_path / 'operator.pem'
    cert.write_bytes(b'-----BEGIN CERTIFICATE-----\nabc\n')
    launcher = DockerLauncher.__new__(DockerLauncher)
    launcher.config = {'mounts': ''}

    # Surrounding space is not part of the path
    spec = SimpleNamespace(env={'RR_OUTBOUND_CA_FILE': f' {cert} '})
    mounts, overrides = launcher.mounted_directories(spec)
    staged = launcher.staged_files(spec, overrides)
    assert mounts == [] and overrides == {'RR_OUTBOUND_CA_FILE': '/opt/data/mounts/RR_OUTBOUND_CA_FILE'}
    assert staged == {'mounts/RR_OUTBOUND_CA_FILE': cert.read_bytes()}

    archive = tarfile.open(fileobj=io.BytesIO(task_tar(b'{}', files=staged)))
    member = archive.getmember('mounts/RR_OUTBOUND_CA_FILE')
    assert archive.extractfile(member).read() == cert.read_bytes()
    assert (member.uid, member.gid, member.mode) == (CONST_IMAGE_UID, CONST_IMAGE_GID, 0o600)
    assert archive.getmember('mounts').isdir() and archive.getnames()[0] == 'task.json'

    # Unset, or spaces alone: nothing is copied; a file that cannot be read stops the task in words
    for value in ({}, {'RR_OUTBOUND_CA_FILE': '   '}):
        assert launcher.staged_files(SimpleNamespace(env=value), {}) == {}
    with pytest.raises(
        DockerError, match='RR_OUTBOUND_CA_FILE is copied into task containers, but its file cannot be read'
    ):
        launcher.staged_files(SimpleNamespace(env={'RR_OUTBOUND_CA_FILE': str(tmp_path / 'gone.pem')}), {})


def test_the_k8s_start_stream_carries_the_operators_ca_file(tmp_path):
    import io
    import tarfile

    from ai.modules.task.launcher.k8s import K8sError, payload_tar

    cert = tmp_path / 'operator.pem'
    cert.write_bytes(b'-----BEGIN CERTIFICATE-----\nabc\n')

    archive = tarfile.open(fileobj=io.BytesIO(payload_tar(b'{}', {}, {}, {'RR_OUTBOUND_CA_FILE': str(cert)})))
    member = archive.getmember('mounts/RR_OUTBOUND_CA_FILE')
    assert archive.extractfile(member).read() == cert.read_bytes() and member.mode == 0o600
    # The environment file is still the last member: a stream cut short starts no engine
    assert archive.getnames()[0] == 'task.json' and archive.getnames()[-1] != 'mounts/RR_OUTBOUND_CA_FILE'

    with pytest.raises(K8sError, match='The file RR_OUTBOUND_CA_FILE names cannot be read'):
        payload_tar(b'{}', {}, {}, {'RR_OUTBOUND_CA_FILE': str(tmp_path / 'gone.pem')})
