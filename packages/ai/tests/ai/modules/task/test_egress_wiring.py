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

"""The egress proxy wired into the task server (egress proxy plan §2, §3).

The server starts one proxy with itself and stops it on shutdown. Every
engine launch under spawn registers with it: the proxy mints a per-launch
token, which the server writes on the launch line the engine reads from its
stdin, and nowhere else; the task file's ``egress`` block keeps the proxy's
addresses without it. The launch is known by its engine id,
minted at every start. Every end of the run revokes the token, a start that
fails after registering included, and every release of a hold tells the proxy
to drop what it cached for that control. The proxy's ``holds`` question is
answered from the engine's live holds.

Most tests drive a recording stand-in for ``EgressService``; the last drives
the real proxy over loopback, with an engine-side client built from the
launch line's block as rocketlib builds one.
"""

from __future__ import annotations

import asyncio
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

import ai.egress.service
from ai.account.server_bus import (
    MemoryServerBus,
    install_server_bus,
)
from ai.egress.keyring import keyring_backend, set_keyring_backend
from ai.modules.task import credential_scrub
from ai.modules.task.task_engine import TaskEngine, filter_subprocess_env
from ai.common.utils.outbound import Outbound
from ai.modules.task.task_server import ControlRegistry, EgressStartError, OutboundStartError, TaskServer

from . import test_task_engine as engine_tests

CONTROL_ID = '=control/' + 'a' * 32


@pytest.fixture(autouse=True)
def bus():
    """
    A fresh in-process server bus for every test.

    ``start_egress`` subscribes the server to the process's bus, so a test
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

    ``start_egress`` holds the outbound proxy's password, and those of the server's ambient ``HTTP_PROXY``,
    ``HTTPS_PROXY`` and ``ALL_PROXY``, in a masking group every later masking call in the process reads
    (``credential_scrub.register_operator``). A test that started egress would leave it for every later test on its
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


class _Service:
    """A recording stand-in for ``EgressService``: tokens by engine id, and every call the server made."""

    def __init__(self, *, fail_revoke: bool = False) -> None:
        self.tokens: Dict[str, str] = {}
        self.registered: List[str] = []
        self.revoked: List[str] = []
        self.forgotten: List[str] = []
        self.fail_revoke = fail_revoke
        self._minted = itertools.count(1)

    def register_engine(self, engine_id: str) -> str:
        token = f'token-{engine_id}-{next(self._minted)}'
        self.tokens[engine_id] = token
        self.registered.append(engine_id)
        return token

    def revoke_engine(self, engine_id: str) -> None:
        self.revoked.append(engine_id)
        if self.fail_revoke:
            raise RuntimeError('the proxy loop is gone')
        self.tokens.pop(engine_id, None)

    def forget_control(self, control_id: str) -> None:
        self.forgotten.append(control_id)

    def task_file_block(self, token: str, runtime: str = 'spawn') -> Dict[str, Any]:
        if runtime != 'spawn':
            raise ValueError(f'The {runtime} runtime is not wired to the egress proxy yet; only spawn is')
        return {'runtime': runtime, 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7489}, 'token': token}

    def recognises(self, token: str) -> Optional[str]:
        """The engine id a live token proves, or None."""
        return next((engine_id for engine_id, live in self.tokens.items() if live == token), None)


def _server(service: Optional[_Service] = None, config: Optional[Dict[str, Any]] = None) -> TaskServer:
    """A TaskServer shell with what a launch and the egress proxy consult; ``service`` as its running proxy."""
    ts = TaskServer.__new__(TaskServer)
    ts._engines_stopping = set()
    ts._config = config or {}
    ts._engine_ids = itertools.count(1)
    ts._node_id = 1
    ts._egress_engines = {}
    # The proxy's account question reads the live controls
    ts._task_control = ControlRegistry()
    if service is not None:
        ts._egress = service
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


def _line_egress(spec: Any) -> Dict[str, Any]:
    """The egress block a launch's line carries, token included (the engine merges it in memory)."""
    return json.loads(spec.launch_line)['egress']


# ---------------------------------------------------------------------------
# The task file of a launch
# ---------------------------------------------------------------------------


async def test_a_spawn_launch_carries_the_proxys_block_with_the_token_it_registered():
    """The block sits beside the task file's own keys, and its token is the one the proxy minted for this launch."""
    service = _Service()
    t, launches = _launchable(_server(service))

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    (spec,) = launches
    task = json.loads(spec.task_file)
    assert set(task) == {'config', 'paths', 'nodeId', 'taskId', 'type', 'egress', 'launchLine'}
    block = _line_egress(spec)
    assert block['runtime'] == 'spawn' and block['host'] == '127.0.0.1'
    # The file keeps the addresses, the line the token
    assert task['egress'] == {key: value for key, value in block.items() if key != 'token'}
    # The launch is known by its engine id, minted at this start
    assert service.registered == [str(t.engine_id)]
    assert block['token'] == f'token-{t.engine_id}-1'
    # Only on the launch line: not in the task file, on the command line, in the environment, or on the engine
    assert block['token'].encode('utf-8') not in spec.task_file
    assert not any(block['token'] in arg for arg in spec.args)
    assert not any(block['token'] in value for value in spec.env.values())
    assert not any(block['token'] in repr(value) for value in vars(t).values())


async def test_every_launch_registers_under_its_own_engine_id():
    """A relaunch is a new engine id and a new token, so the end of one launch never revokes the next."""
    service = _Service()
    ts = _server(service)
    tokens = []
    for _ in range(2):
        t, launches = _launchable(ts)
        with pytest.raises(_LaunchStop):
            await TaskEngine.start_task(t)
        tokens.append(_line_egress(launches[0])['token'])

    assert service.registered == ['1', '2']
    assert tokens[0] != tokens[1]


@pytest.mark.parametrize(
    'case',
    ['no proxy started', 'turned off by the config', 'docker runtime', 'k8s runtime'],
)
async def test_no_block_without_a_proxy_or_under_a_runtime_not_wired_yet(monkeypatch, case):
    """No proxy, or a runtime the proxy does not serve yet: the task file has no egress key and nothing registers."""
    service = _Service()
    if case == 'no proxy started':
        ts = _server()
    elif case == 'turned off by the config':
        ts = _server(config={'egress': {'enabled': False}})
        built = MagicMock()
        monkeypatch.setattr(ai.egress.service, 'EgressService', built)
        ts.start_egress()
        built.assert_not_called()
    else:
        ts = _server(service)
    t, launches = _launchable(ts, runtime=case.split()[0] if case.endswith('runtime') else 'spawn')

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    assert 'egress' not in json.loads(launches[0].task_file)
    # Nothing secret to carry either: no launch line
    assert launches[0].launch_line is None
    assert service.registered == [] and service.revoked == []
    assert ts._egress_engines == {}


# ---------------------------------------------------------------------------
# Revocation: every end of the run
# ---------------------------------------------------------------------------


async def test_a_start_that_fails_after_registering_revokes_the_token():
    """The runtime refused the launch: the start ends the run, and the proxy no longer knows the token."""
    service = _Service()
    ts = _server(service)
    t, launches = _launchable(ts)

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    token = _line_egress(launches[0])['token']
    assert service.revoked == [str(t.engine_id)]
    assert service.recognises(token) is None
    assert ts._egress_engines == {}
    t._teardown.assert_awaited_once()


async def test_a_start_that_fails_before_the_runtime_revokes_the_token():
    """A step between the registration and the runtime fails (the environment): the token goes all the same."""
    service = _Service()
    ts = _server(service)
    t, launches = _launchable(ts)
    t._build_subprocess_env = AsyncMock(side_effect=RuntimeError('the broker is down'))

    with pytest.raises(RuntimeError, match='broker'):
        await TaskEngine.start_task(t)

    assert launches == []
    assert service.registered == service.revoked == [str(t.engine_id)]
    assert service.tokens == {} and ts._egress_engines == {}


async def test_the_engines_end_revokes_its_token_once():
    """The process ended (an exit, a crash or a kill all close its output): the token is revoked, once."""
    service = _Service()
    ts = _server(service)
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    token = ts.egress_admit(t, 'spawn')['token']
    t._terminated_called = False
    t._teardown_done = asyncio.Event()

    # What the stdout reader calls when the task's output closes
    await TaskEngine.TaskDbgStdio.on_disconnected(SimpleNamespace(_parent_task=t))
    await TaskEngine._terminated(t)

    assert service.revoked == [str(t.engine_id)]
    assert service.recognises(token) is None
    assert ts._egress_engines == {}
    t._teardown.assert_awaited_once()
    assert t._teardown_done.is_set()


# ---------------------------------------------------------------------------
# Start and stop with the server
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('config', 'cause'),
    [
        ({'egress': 'on'}, 'the "egress" setting must be an object, not str'),
        ({'egress': []}, 'the "egress" setting must be an object, not list'),
        ({'egress': {'enabled': 'false'}}, 'the "egress.enabled" setting must be true or false'),
        ({'egress': {'enabled': 0}}, 'the "egress.enabled" setting must be true or false'),
    ],
)
async def test_a_malformed_egress_setting_stops_the_boot_naming_it(monkeypatch, config, cause):
    # R344 L11: never a log line and a server that refuses every credentialed node
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config=config)

    with pytest.raises(EgressStartError) as stopped:
        ts.start_egress()

    assert str(stopped.value).startswith(f'The egress service cannot start: {cause}.')
    assert '"egress": {"enabled": false}' in str(stopped.value)
    built.assert_not_called()


async def test_a_proxy_that_fails_to_build_or_start_stops_the_boot_with_its_error(monkeypatch):
    # A port in use, a library missing: the error's kind and text, never "engines run without it"
    class _PortInUse:
        def __init__(self, **kwargs):
            pass

        def start(self):
            raise OSError(10048, 'only one usage of each socket address is normally permitted')

    monkeypatch.setattr(ai.egress.service, 'EgressService', _PortInUse)
    ts = _server(config={})

    with pytest.raises(
        EgressStartError, match=r'cannot start: OSError: .*only one usage of each socket address'
    ) as stopped:
        ts.start_egress()

    assert isinstance(stopped.value.__cause__, OSError)
    assert ts._egress is None


async def test_a_proxy_whose_listeners_cannot_bind_stops_the_boot(monkeypatch):
    """The listeners could not bind: the server does not boot, naming the error (R344 L11; it used to run on without one)."""
    built = MagicMock()
    built.return_value.start.side_effect = OSError('address already in use')
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server()

    with pytest.raises(EgressStartError, match='cannot start: OSError: address already in use'):
        ts.start_egress()

    assert ts._egress is None
    await ts.shutdown()


# ---------------------------------------------------------------------------
# The service's start and stop with the server, and the settings that no longer apply
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('config', 'host', 'ports'),
    [
        ({}, '127.0.0.1', None),
        ({'egress': {'enabled': True, 'host': '0.0.0.0', 'ports': {'http': 7480}}}, '0.0.0.0', {'http': 7480}),
    ],
)
async def test_the_egress_service_starts_with_the_server_and_stops_on_shutdown(monkeypatch, config, host, ports):
    """Started from the config's egress section (defaults: loopback, ports the system picks) and stopped on shutdown."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config=config)

    ts.start_egress()

    built.assert_called_once()
    assert built.call_args.kwargs['host'] == host and built.call_args.kwargs['ports'] == ports
    service = built.return_value
    service.start.assert_called_once_with()
    assert ts._egress is service

    ts._egress_engines['1'] = MagicMock()
    await ts.shutdown()
    service.stop.assert_called_once_with()
    assert ts._egress is None and ts._egress_engines == {}


@pytest.mark.parametrize(
    ('settings', 'named'),
    [
        ({'allow_private': True}, ['allow_private']),
        ({'refused_ranges': ['10.0.0.0/8']}, ['refused_ranges']),
        ({'allow_private': False, 'refused_ranges': []}, ['allow_private', 'refused_ranges']),
        ({}, []),
    ],
)
async def test_a_setting_of_the_removed_proxy_is_warned_of_by_name_at_start(monkeypatch, file_keyring, settings, named):
    """An operator's old setting is said to no longer apply, never silently ignored; with none set, nothing is said."""
    monkeypatch.setattr(ai.egress.service, 'EgressService', MagicMock())
    warned: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.warning', warned.append)
    ts = _server(config={'egress': settings})

    ts.start_egress()

    no_longer = [message for message in warned if 'no longer applies' in message]
    assert len(no_longer) == len(named)
    for setting, message in zip(named, no_longer):
        assert f'"egress.{setting}"' in message
    await ts.shutdown()


@pytest.mark.parametrize(('enabled', 'warned_of'), [(False, 1), (True, 0)])
async def test_egress_turned_off_is_warned_to_no_longer_keep_credentials_out_of_engines(
    monkeypatch, file_keyring, enabled, warned_of
):
    """An operator who turned egress off to keep secrets out of engines is told, at start, that it no longer does."""
    monkeypatch.setattr(ai.egress.service, 'EgressService', MagicMock())
    warned: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.warning', warned.append)
    ts = _server(config={'egress': {'enabled': enabled}})

    ts.start_egress()

    said = [message for message in warned if '"egress.enabled"' in message]
    assert len(said) == warned_of
    for message in said:
        assert 'no longer keeps credentials out of engines' in message
    await ts.shutdown()


# ---------------------------------------------------------------------------
# The operator's outbound proxy and CA bundle: checked at start, carried on the launch
# ---------------------------------------------------------------------------

_PROXY_PASSWORD = 'pr0xy-S3cret!'  # gitleaks:allow (a fixture: the tests prove it never comes back)


async def test_an_outbound_proxy_that_cannot_be_used_stops_the_boot_naming_the_variable_never_the_value(
    monkeypatch, file_keyring
):
    monkeypatch.setattr(ai.egress.service, 'EgressService', MagicMock())
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'socks5://ops:pr0xy-S3cret%21@proxy.corp.example:1080')
    ts = _server()

    with pytest.raises(OutboundStartError) as stopped:
        ts.start_egress()

    message = str(stopped.value)
    assert message.startswith('The outbound setting cannot be used: RR_OUTBOUND_PROXY is not a usable proxy URL')
    assert 'S3cret' not in message and 'ops' not in message and 'proxy.corp' not in message
    # The egress advice (turn the service off) is no way around it, so it is not given
    assert '"enabled": false' not in message
    # The boot's own refusal is the same text (eaas: SystemExit(str(e)) for any EgressStartError)
    assert isinstance(stopped.value, EgressStartError)


async def test_an_outbound_setting_with_the_egress_service_off_stops_the_boot(monkeypatch, file_keyring):
    """The setting reaches the engines on the egress block alone: with the service off it would reach none."""
    monkeypatch.setattr(ai.egress.service, 'EgressService', MagicMock())
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    ts = _server(config={'egress': {'enabled': False}})

    with pytest.raises(OutboundStartError, match='"egress.enabled" setting is false') as stopped:
        ts.start_egress()
    assert 'S3cret' not in str(stopped.value)


@pytest.mark.parametrize(
    ('runtime', 'variable'),
    [
        ('docker', 'RR_OUTBOUND_PROXY'),
        ('docker', 'RR_OUTBOUND_CA_FILE'),
        ('k8s', 'RR_OUTBOUND_PROXY'),
        ('k8s', 'RR_OUTBOUND_CA_FILE'),
    ],
)
async def test_an_outbound_setting_with_tasks_in_containers_or_pods_stops_the_boot(
    monkeypatch, file_keyring, tmp_path, runtime, variable
):
    """The egress block reaches spawn tasks alone: under docker or k8s the setting would reach none."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    monkeypatch.delenv('RR_OUTBOUND_PROXY', raising=False)
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    if variable == 'RR_OUTBOUND_PROXY':
        monkeypatch.setenv(variable, 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    else:
        cert = tmp_path / 'operator.pem'
        cert.write_text(_operator_pem(tmp_path), encoding='ascii')
        monkeypatch.setenv(variable, str(cert))
    ts = _server(config={'runtime': runtime})

    with pytest.raises(OutboundStartError) as stopped:
        ts.start_egress()

    message = str(stopped.value)
    assert message.startswith(
        'The outbound setting cannot be used: RR_OUTBOUND_PROXY or RR_OUTBOUND_CA_FILE is set, but tasks run '
        f'under --runtime={runtime}: '
    )
    assert variable in message
    # Never the value: no proxy URL (its password), no file's path or content
    for value in ('S3cret', 'ops', 'proxy.corp', str(tmp_path), 'operator.pem', 'BEGIN CERTIFICATE'):
        assert value not in message
    built.assert_not_called()
    assert ts._outbound is None


@pytest.mark.parametrize('config', [{}, {'runtime': ''}, {'runtime': 'spawn'}], ids=['unset', 'empty', 'spawn'])
async def test_an_outbound_setting_with_spawn_tasks_starts_the_server_as_before(monkeypatch, file_keyring, config):
    """Spawn, named or by default, is the runtime the block reaches: the service starts and keeps the setting."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    ts = _server(config=config)

    ts.start_egress()

    built.return_value.start.assert_called_once_with()
    assert ts._egress is built.return_value
    assert ts._outbound is not None and ts._outbound.proxy == 'http://proxy.corp.example:3128'
    await ts.shutdown()


async def test_unset_the_launch_block_is_what_it_was(monkeypatch):
    monkeypatch.delenv('RR_OUTBOUND_PROXY', raising=False)
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    t, launches = _launchable(_server(_Service()))
    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)
    (spec,) = launches
    assert set(_line_egress(spec)) == {'runtime', 'host', 'ports', 'token'}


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
    """start_egress holds the outbound proxy's password, and the ambient proxy variables' ones, for every control."""
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    monkeypatch.delenv('RR_OUTBOUND_CA_FILE', raising=False)
    monkeypatch.setenv('HTTPS_PROXY', 'http://corp:Ambient-pw-77@proxy.corp.example:8080')
    started = _Service()
    monkeypatch.setattr(ai.egress.service, 'EgressService', lambda **kwargs: started)
    ts = _server()
    started.start = lambda: None
    try:
        ts.start_egress()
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
    started = _Service()
    monkeypatch.setattr(ai.egress.service, 'EgressService', lambda **kwargs: started)
    ts = _server()
    started.start = lambda: None
    ts.start_egress()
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


async def test_a_valid_outbound_setting_read_at_start_reaches_every_launch(monkeypatch, file_keyring, tmp_path):
    """The variables the server starts with are the ones its launches carry: read once by start_egress."""
    cert = tmp_path / 'operator.pem'
    cert.write_text(_operator_pem(tmp_path), encoding='ascii')
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    monkeypatch.setenv('RR_OUTBOUND_CA_FILE', str(cert))
    started = _Service()
    monkeypatch.setattr(ai.egress.service, 'EgressService', lambda **kwargs: started)
    ts = _server()
    started.start = lambda: None

    ts.start_egress()
    t, launches = _launchable(ts)
    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    (spec,) = launches
    block = _line_egress(spec)
    assert block['outboundProxy'] == 'http://proxy.corp.example:3128'
    assert block['outboundProxyToken'] == 'ops:pr0xy-S3cret%21'
    assert block['outboundCaPem'] == cert.read_text(encoding='ascii')
    assert b'S3cret' not in spec.task_file


async def test_an_opt_in_of_every_rr_name_keeps_the_outbound_setting_on_the_launch_line_alone(
    monkeypatch, file_keyring, tmp_path
):
    """With every RR_ name opted in, the engine's environment still holds neither outbound variable: the proxy, its
    password and the CA reach the engine on its launch line, as without the opt-in.
    """
    cert = tmp_path / 'operator.pem'
    cert.write_text(_operator_pem(tmp_path), encoding='ascii')
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128')
    monkeypatch.setenv('RR_OUTBOUND_CA_FILE', str(cert))
    monkeypatch.setenv('RR_SUBPROCESS_ENV', 'RR_*')
    started = _Service()
    monkeypatch.setattr(ai.egress.service, 'EgressService', lambda **kwargs: started)
    ts = _server()
    started.start = lambda: None

    ts.start_egress()
    t, launches = _launchable(ts)
    # The environment the start hands the engine is the allowlist's own filtering of this process's environment
    # (the call _build_subprocess_env makes), not the helper's stand-in
    t._build_subprocess_env = AsyncMock(return_value=filter_subprocess_env(os.environ, hosted_or_shared_host=False))
    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    (spec,) = launches
    assert spec.env.get('PATH') == os.environ.get('PATH')
    assert not {name.upper() for name in spec.env} & {'RR_OUTBOUND_PROXY', 'RR_OUTBOUND_CA_FILE'}
    assert not any('S3cret' in value for value in spec.env.values())
    block = _line_egress(spec)
    assert block['outboundProxy'] == 'http://proxy.corp.example:3128'
    assert block['outboundProxyToken'] == 'ops:pr0xy-S3cret%21'
    assert block['outboundCaPem'] == cert.read_text(encoding='ascii')


async def test_a_launch_carries_the_outbound_setting_its_password_on_the_launch_line_alone():
    ts = _server(_Service())
    ts._outbound = Outbound(
        proxy='http://proxy.corp.example:3128', proxy_auth='ops:pr0xy-S3cret%21', ca_pem='-----BEGIN CERTIFICATE-----'
    )
    t, launches = _launchable(ts)

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    (spec,) = launches
    block = _line_egress(spec)
    assert block['outboundProxy'] == 'http://proxy.corp.example:3128'
    assert block['outboundProxyToken'] == 'ops:pr0xy-S3cret%21'
    assert block['outboundCaPem'] == '-----BEGIN CERTIFICATE-----'
    # The task file keeps the proxy's address and the certificates, never its credentials
    task = json.loads(spec.task_file)
    assert (
        task['egress']['outboundProxy'] == 'http://proxy.corp.example:3128'
        and 'outboundProxyToken' not in task['egress']
    )
    for secret in ('S3cret', 'ops:pr0xy'):
        assert secret.encode('utf-8') not in spec.task_file
        assert not any(secret in arg for arg in spec.args)
        assert not any(secret in value for value in spec.env.values())


# ---------------------------------------------------------------------------
# The keyring: the OSS file unless one is registered
# ---------------------------------------------------------------------------


class _FileKeyring:
    """A stand-in for the OSS keyring file's backend: records the path it was built on."""

    def __init__(self, path: str) -> None:
        self.path = path


@pytest.fixture
def file_keyring(monkeypatch):
    """``ai.egress.credentials_file`` replaced by the stand-in; no keyring registered after."""
    monkeypatch.setitem(sys.modules, 'ai.egress.credentials_file', SimpleNamespace(FileKeyringBackend=_FileKeyring))
    yield
    set_keyring_backend(None)


async def test_a_keyring_already_registered_is_kept_and_outlives_the_shutdown(monkeypatch, file_keyring):
    """The SaaS extension's keyring is theirs: the server neither replaces it nor removes it."""
    monkeypatch.setattr(ai.egress.service, 'EgressService', MagicMock())
    theirs = object()
    set_keyring_backend(theirs)
    ts = _server()

    ts.start_egress()
    assert keyring_backend() is theirs
    await ts.shutdown()
    assert keyring_backend() is theirs


async def test_a_keyring_module_that_cannot_load_is_a_server_with_no_keyring(monkeypatch):
    """Every credential then fails closed; the proxy still starts."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    monkeypatch.setitem(sys.modules, 'ai.egress.credentials_file', None)
    ts = _server()

    ts.start_egress()

    assert keyring_backend() is None and ts._egress is built.return_value
    await ts.shutdown()


# ---------------------------------------------------------------------------
# The default keyring: registered with the server whatever egress.enabled says, dropped on shutdown
# ---------------------------------------------------------------------------


async def test_the_server_registers_the_keyring_file_beside_its_own_state_and_drops_it_on_shutdown(
    monkeypatch, file_keyring
):
    """No keyring yet: credentials.json in the engine's directory, beside the .env."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server()

    ts.start_egress()

    backend = keyring_backend()
    assert isinstance(backend, _FileKeyring)
    assert backend.path == os.path.join(os.path.dirname(sys.executable), 'credentials.json')
    await ts.shutdown()
    assert keyring_backend() is None


async def test_with_the_egress_service_turned_off_the_keyring_file_is_still_registered_and_dropped_on_shutdown(
    monkeypatch, file_keyring
):
    """Nodes read their connections through the keyring, so a server with the egress service off still needs one."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config={'egress': {'enabled': False}})

    ts.start_egress()

    built.assert_not_called()
    assert ts._egress is None
    backend = keyring_backend()
    assert isinstance(backend, _FileKeyring)
    assert backend.path == os.path.join(os.path.dirname(sys.executable), 'credentials.json')
    await ts.shutdown()
    assert keyring_backend() is None
