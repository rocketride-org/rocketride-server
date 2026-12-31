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
Unit tests for the docker runtime (``ai.modules.task.launcher.docker``) — T1b.

The ``DockerLauncher`` runs against a fake CLI that records the argv of every
command and returns canned output and exit codes; no daemon is needed. Pinned
here: the five-command lifecycle, ``create -i`` and never ``-t``, the task file
as a tar stream, the address in both modes, the environment as names only, the
exit code from ``docker wait``, ``rm -f`` on a failure at any step, the startup
sweep once per process, the mounted directories, and the sampler.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sys
import tarfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketride import TASK_STATE

from ai.constants import CONST_LAUNCH_LINE_MAX_BYTES
from ai.modules.task import credential_scrub, task_engine
from ai.modules.task.launcher import BoxSpec, LaunchSpec, create_launcher
from ai.modules.task.launcher import base
from ai.modules.task.launcher import docker as dk
from ai.modules.task.launcher import subprocess as spawn
from ai.modules.task.launcher.base import CONST_LAUNCH_LINE_FLAG, LaunchLine
from ai.modules.task.launcher.docker import (
    CliResult,
    DockerError,
    DockerLauncher,
    DockerStatsSampler,
    docker_config,
    UV_OFFLINE_INDEX_NAMES,
    is_host_only,
    parse_percent,
    parse_size,
    rewrite_loopback,
    task_tar,
)
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_home import CONST_MODEL_CACHE_NAMES, CONST_TASK_HOME_NAMES, CONST_TASK_HOME_PREFIXES
from ai.modules.task.types import EngineState
from tests.loop_sleep import instantly, patch_module_sleep

from .test_launch_line import EGRESS, _secrets_in, _Stdin
from .test_task_engine import (
    _fields_of_a_start_the_server_cut,
    _HeldCommand,
    _MadeLate,
    _stop_while_rolling_back,
    _stop_while_starting,
)

LINUX_ENGINE = {'OSType': 'linux', 'OperatingSystem': 'Ubuntu 22.04.4 LTS'}
DOCKER_DESKTOP = {'OSType': 'linux', 'OperatingSystem': 'Docker Desktop (containerized)'}
ROOTLESS_ENGINE = dict(LINUX_ENGINE, SecurityOptions=['name=seccomp,profile=builtin', 'name=rootless', 'name=cgroupns'])
TOKEN_SHA = 'a' * 64


@pytest.fixture(autouse=True)
def _engine_on_linux(monkeypatch):
    """Read the address mode as an engine on a Linux host would, whatever host runs the tests."""
    monkeypatch.setattr(dk, 'ENGINE_ON_LINUX', True)


class FakeProcess:
    """The attached ``docker start -a -i``: a pid, a code, the container's stdin and the CLI's stderr."""

    def __init__(self, returncode=None, stdin=None, stderr=b'', exit_code=-9):
        """A running container's CLI, which exits with ``exit_code`` once waited for, or one that exited with ``returncode``."""
        self.pid = 777
        self.returncode = returncode
        self.exit_code = exit_code
        self.killed = False
        self.stdin = stdin
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_data(stderr)
        self.stderr.feed_eof()

    def kill(self):
        """SIGKILL: the next wait() reaps it."""
        self.killed = True

    async def communicate(self, input=None):
        """Reap it as wait() does, and read its stderr to the end."""
        await self.wait()
        return b'', await self.stderr.read()

    async def wait(self):
        """Exit with the code given, or with ``exit_code`` (as killed, -9, unless a test says otherwise)."""
        if self.returncode is None:
            self.returncode = self.exit_code
        return self.returncode


class FakeCli:
    """Records every docker command; answers from ``responses`` keyed by the subcommand."""

    def __init__(self, info=None, **responses):
        """Answer ``info`` with ``info`` (a local Linux Engine by default) and the rest from ``responses``."""
        self.calls = []
        self.attached = []
        # The subcommands of run and attach alike, in the order they came
        self.order = []
        self.responses = {
            'info': CliResult(0, json.dumps(info or LINUX_ENGINE), ''),
            'ps': CliResult(0, '', ''),
            'create': CliResult(0, 'c0ffee\n', ''),
            'cp': CliResult(0, '', ''),
            'inspect': self._inspect,
            'wait': CliResult(0, '42\n', ''),
            'run': CliResult(0, '', ''),
            'context': CliResult(0, 'unix:///var/run/docker.sock\n', ''),
        }
        self.responses.update(responses)
        self.attach_error = None
        # The attached CLI's stdin: takes everything, unless a test gives one that waits or fails
        self.stdin = _Stdin()
        # What `inspect --format {{.State.Status}}` answers, in turn; the last one sticks; 'gone' is no container
        self.states = ['running']
        self.networks = json.dumps({'bridge': {'IPAddress': '172.17.0.5'}})
        # How the attached CLI ends: FakeProcess's returncode, exit_code and stderr
        self.start_cli = {}

    def _inspect(self, args):
        """Answer the two inspect queries the launcher makes."""
        if '{{.State.Status}}' in args:
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            if state == 'gone':
                return CliResult(1, '\n', f'Error: No such object: {args[-1]}\n')
            return CliResult(0, state + '\n', '')
        return CliResult(0, self.networks, '')

    async def run(self, args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT, output_limit=None):
        """Record the command and answer from ``responses``, raising as the real CLI does under ``check``."""
        self.calls.append(
            SimpleNamespace(args=list(args), stdin=stdin, env=env, timeout=timeout, output_limit=output_limit)
        )
        self.order.append(args[0])
        response = self.responses.get(args[0], CliResult(0, '', ''))
        result = response(list(args)) if callable(response) else response
        if check and result.returncode != 0:
            raise DockerError(f'docker {args[0]} failed (exit {result.returncode}): {result.stderr}')
        return result

    async def attach(self, args):
        """Record ``start -a -i``; fail with ``attach_error`` when it is set."""
        self.attached.append(list(args))
        self.order.append(args[0])
        if self.attach_error:
            raise self.attach_error
        return FakeProcess(stdin=self.stdin, **self.start_cli)

    def commands(self):
        """The subcommands run so far, in order."""
        return [call.args[0] for call in self.calls]

    def call(self, subcommand):
        """The single call of a subcommand."""
        (found,) = [call for call in self.calls if call.args[0] == subcommand]
        return found


def _hung(args):
    """A docker rm -f that timed out."""
    raise DockerError('docker rm timed out after 60 s')


async def _cleanup_pass(launcher):
    """One pass of TaskServer's cleanup loop, and what the pass started, to its end."""
    launcher.cleanup_leftovers()
    for _ in range(50):
        await asyncio.sleep(0)


def _server():
    """A stand-in for TaskServer's pool and config."""
    return SimpleNamespace(
        _config={'port': 5565},
        assign_port=MagicMock(return_value=20009),
        release_port=MagicMock(),
    )


def _config(**overrides):
    """The docker settings, with an explicit image so no engine version is needed."""
    values = dict(dk.DEFAULT_CONFIG, image='rocketride/node:3.4.0', instance='host-a:5565')
    values.update(overrides)
    return values


def _launcher(cli=None, environ=None, server=None, **config):
    """A DockerLauncher over a fake CLI."""
    return DockerLauncher(
        server or _server(),
        config=_config(**config),
        cli=cli or FakeCli(),
        environ=environ if environ is not None else {'PATH': '/usr/bin', 'HOME': '/home/eas'},
    )


def _spec(**overrides):
    """A LaunchSpec with every piece set."""
    values = dict(
        task_id='proj.src',
        task_file=b'{"type": "pipeline", "secret": "s3cr3t"}\n\n',
        token_sha256=TOKEN_SHA,
        env={
            'PATH': '/host/bin',
            'HOME': '/home/eas',
            'UV_CACHE_DIR': '/host/uv',
            'XDG_CACHE_HOME': '/home/eas/.cache',
            'LANG': 'C.UTF-8',
            'OPENAI_API_KEY': 'sk-secret',
            'MULTI': 'line one\nline two',
        },
        args=['--threads=2', '--dumps', '--trace=debugOut'],
        modelserver='localhost:5590',
        hosted=True,
    )
    values.update(overrides)
    return LaunchSpec(**values)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_config_takes_server_config_over_environment_over_defaults(monkeypatch):
    """The server config wins over RR_DOCKER_*, which win over the defaults."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    cfg = docker_config(
        {'port': 5566, 'docker': {'memory': '4g'}},
        {'RR_DOCKER_MEMORY': '3g', 'RR_DOCKER_CPUS': '2', 'RR_DOCKER_PUBLISH': 'TRUE', 'RR_DOCKER_PIDS_LIMIT': '512'},
    )
    assert cfg['memory'] == '4g'
    assert cfg['cpus'] == '2'
    assert cfg['pids_limit'] == '512'
    assert cfg['publish'] == 'true'
    assert cfg['network'] == 'bridge'
    assert cfg['log_driver'] == 'none'


def test_config_image_is_the_engine_version_never_latest(monkeypatch):
    """The default image is this engine's version: a task never runs the nodes of another release."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    assert docker_config({}, {})['image'] == 'rocketride/node:3.4.0'


def test_engine_version_drops_the_build_number(monkeypatch):
    """The image tag is major.minor.patch, without the engine's build number."""
    import rocketlib

    monkeypatch.setattr(rocketlib, 'getVersion', lambda: {'version': '3.4.0.9999'}, raising=False)
    assert dk.engine_version() == '3.4.0'


def test_config_instance_survives_a_restart(monkeypatch):
    """hostname:EAS port, not a per-process id, or the startup sweep matches nothing."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    monkeypatch.setattr(dk.socket, 'gethostname', lambda: 'box')
    assert docker_config({'port': 5566}, {})['instance'] == 'box:5566'
    assert docker_config({'port': 5566}, {})['instance'] == docker_config({'port': 5566}, {})['instance']
    assert docker_config({}, {'RR_DOCKER_INSTANCE': 'eas-pod'})['instance'] == 'eas-pod'


@pytest.mark.parametrize('network', ['host', 'HOST', 'none', 'container:engine'])
def test_config_refuses_a_network_that_is_not_the_tasks_own(monkeypatch, network):
    """Host mode would bind every task's port on the host, none and container:<name> leave none of its own."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    with pytest.raises(ValueError, match='network of its own'):
        docker_config({}, {'RR_DOCKER_NETWORK': network})


def test_config_refuses_an_unknown_publish_value(monkeypatch):
    """RR_DOCKER_PUBLISH takes auto, true or false; anything else is an error, not a guess."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    with pytest.raises(ValueError, match='publish'):
        docker_config({}, {'RR_DOCKER_PUBLISH': 'sometimes'})


def test_config_consults_the_index_unless_told_otherwise(monkeypatch):
    """uv_offline is false by default; RR_DOCKER_UV_OFFLINE or the server config turn it on, in any case."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    assert docker_config({}, {})['uv_offline'] == 'false'
    assert docker_config({}, {'RR_DOCKER_UV_OFFLINE': 'TRUE'})['uv_offline'] == 'true'
    assert docker_config({'docker': {'uv_offline': True}}, {})['uv_offline'] == 'true'
    # Said outright, false is false, and the server config wins over the variable either way
    assert docker_config({}, {'RR_DOCKER_UV_OFFLINE': 'FALSE'})['uv_offline'] == 'false'
    assert docker_config({'docker': {'uv_offline': False}}, {})['uv_offline'] == 'false'
    assert docker_config({'docker': {'uv_offline': False}}, {'RR_DOCKER_UV_OFFLINE': 'true'})['uv_offline'] == 'false'


def test_config_refuses_an_unknown_uv_offline_value(monkeypatch):
    """RR_DOCKER_UV_OFFLINE takes true or false; anything else is an error, not a guess."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    with pytest.raises(ValueError, match='uv_offline'):
        docker_config({}, {'RR_DOCKER_UV_OFFLINE': 'no'})


@pytest.mark.parametrize('name', ['UV_INDEX_URL', 'UV_DEFAULT_INDEX'])
def test_config_refuses_an_index_in_pypis_place_offline(monkeypatch, name):
    """Offline, a task given an index in PyPI's place finds nothing in the image's cache: refused, unless turned off."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    mirror = {name: 'https://mirror.example/simple'}
    offline = {'RR_DOCKER_UV_OFFLINE': 'true'}
    with pytest.raises(ValueError, match=f'{name}.*RR_DOCKER_UV_OFFLINE=false'):
        docker_config({}, {**mirror, **offline})
    # By default a task consults the index, so one in PyPI's place is the index it asks: nothing to refuse
    assert docker_config({}, mirror)['uv_offline'] == 'false'
    assert docker_config({}, {**mirror, 'RR_DOCKER_UV_OFFLINE': 'false'})['uv_offline'] == 'false'
    assert docker_config({'docker': {'uv_offline': False}}, mirror)['uv_offline'] == 'false'
    # The server config wins over the variable: the way out it names is the config's key
    with pytest.raises(ValueError, match=f'{name}.*docker.uv_offline to false in the server configuration') as refused:
        docker_config({'docker': {'uv_offline': True}}, {**mirror, 'RR_DOCKER_UV_OFFLINE': 'false'})
    assert 'RR_DOCKER_UV_OFFLINE' not in str(refused.value)
    # PyPI's own index is the one the cache was filled from; with a trailing slash uv files it elsewhere
    assert docker_config({}, {name: 'https://pypi.org/simple', **offline})['uv_offline'] == 'true'
    with pytest.raises(ValueError, match=name):
        docker_config({}, {name: 'https://pypi.org/simple/', **offline})


@pytest.mark.parametrize('name', ['UV_EXTRA_INDEX_URL', 'UV_INDEX', 'UV_FIND_LINKS'])
def test_config_keeps_an_index_added_to_pypis(monkeypatch, name):
    """An index added to PyPI's, or find-links, leaves the image's cache in reach: offline installs still work."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    added = {name: 'https://mirror.example/simple'}
    assert docker_config({}, {**added, 'RR_DOCKER_UV_OFFLINE': 'true'})['uv_offline'] == 'true'
    assert docker_config({}, added)['uv_offline'] == 'false'


# ---------------------------------------------------------------------------
# Address mode, from what the daemon is
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'info, publish, expected',
    [
        (LINUX_ENGINE, 'auto', False),
        (DOCKER_DESKTOP, 'auto', True),
        ({'OSType': 'windows', 'OperatingSystem': 'Windows Server'}, 'auto', True),
        (LINUX_ENGINE, 'true', True),
        (DOCKER_DESKTOP, 'false', False),
        (ROOTLESS_ENGINE, 'auto', True),
        (ROOTLESS_ENGINE, 'false', False),
    ],
)
def test_published_mode_follows_the_daemon_not_the_os(info, publish, expected):
    """The container IP routes only to a local, rootful Linux Engine's bridge; a setting other than auto wins."""
    assert _launcher(publish=publish).published_mode(info) is expected


def test_ip_mode_needs_the_engine_on_linux(monkeypatch):
    """From macOS or Windows a VM's container IPs do not route: auto publishes, an explicit false stays."""
    monkeypatch.setattr(dk, 'ENGINE_ON_LINUX', False)
    assert _launcher().published_mode(LINUX_ENGINE) is True
    assert _launcher(publish='false').published_mode(LINUX_ENGINE) is False


@pytest.mark.parametrize(
    'endpoint, remote',
    [
        ('unix:///var/run/docker.sock', False),
        ('npipe:////./pipe/dockerDesktopLinuxEngine', False),
        ('tcp://127.0.0.1:2375', False),
        ('tcp://localhost:2375', False),
        ('tcp://[::1]:2375', False),
        # The same rule as the loopback rewrite: all of 127/8 is this machine
        ('tcp://127.0.0.2:2375', False),
        ('tcp://127.1:2375', False),
        ('tcp://0.0.0.0:2375', False),
        ('tcp://localhost.:2375', False),
        ('tcp://10.0.0.5:2376', True),
        ('ssh://builder', True),
        ('ssh://me@builder:22', True),
    ],
)
def test_remote_daemon_is_a_tcp_or_ssh_endpoint_on_another_host(endpoint, remote):
    """Only a TCP or SSH endpoint can name another host; loopback is this one."""
    assert dk.remote_daemon(endpoint) is remote


# ---------------------------------------------------------------------------
# prepare(): docker info and the startup sweep, once
# ---------------------------------------------------------------------------


async def test_prepare_sweeps_this_instances_leftovers():
    cli = FakeCli(ps=CliResult(0, 'old1\nold2\n', ''))
    launcher = _launcher(cli)
    await launcher.prepare()
    assert cli.commands() == ['info', 'context', 'ps', 'rm']
    assert cli.call('ps').args == ['ps', '-aq', '--filter', 'label=rocketride.eas=host-a:5565']
    assert cli.call('rm').args == ['rm', '-f', 'old1', 'old2']
    assert launcher.published is False


@pytest.mark.parametrize(
    'rm, kept, why',
    [
        (_hung, ['old1', 'old2'], 'timed out after 60 s'),
        (CliResult(1, 'old1\n', 'Error response from daemon: removal failed'), ['old2'], 'removal failed'),
    ],
    ids=['hangs', 'refused'],
)
async def test_a_sweep_that_cannot_remove_the_leftovers_does_not_fail_prepare(rm, kept, why, monkeypatch):
    """The sweep's rm -f hangs or is refused: it is logged, and prepare() is done, so tasks start without it. What it
    did not remove may still run, and the server's cleanup passes try again (#4352).
    """
    logged, said = [], []
    monkeypatch.setattr(dk, 'debug', logged.append)
    monkeypatch.setattr(base, 'warning', said.append)
    cli = FakeCli(ps=CliResult(0, 'old1\nold2\n', ''), rm=rm)
    launcher = _launcher(cli)
    await launcher.prepare()
    await launcher.prepare()
    assert cli.commands().count('info') == 1
    assert any('could not remove all of 2 container(s)' in line for line in logged)
    assert len(said) == len(kept)
    assert all(name in line and 'left by an earlier run' in line and why in line for name, line in zip(kept, said))

    cli.calls.clear()
    cli.responses['rm'] = CliResult(0, '', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    assert [call.args for call in cli.calls if call.args[0] == 'rm'] == [['rm', '-f', name] for name in kept]


async def test_the_sweep_holds_only_what_the_daemon_kept_and_says_why(monkeypatch):
    """One rm -f names several containers. One gone meanwhile, or one --rm is removing after a kill of the engine, is
    not held; one the daemon refused is, with its own reason; so is one the daemon said nothing of.
    """
    said = []
    monkeypatch.setattr(base, 'warning', said.append)
    answers = [
        'Error response from daemon: No such container: aaa1',
        'Error response from daemon: removal of container bbb2 is already in progress',
        'Error response from daemon: cannot remove container "ccc3": device is busy',
    ]
    cli = FakeCli(ps=CliResult(0, 'aaa1\nbbb2\nccc3\nddd4\neee5\n', ''), rm=CliResult(1, 'eee5\n', '\n'.join(answers)))
    launcher = _launcher(cli)
    await launcher.prepare()
    assert [line.split(' was not removed')[0] for line in said] == [
        '[docker] container ccc3',
        '[docker] container ddd4',
    ]
    assert 'device is busy' in said[0] and 'aaa1' not in said[0]


async def test_prepare_runs_once_however_many_tasks_start():
    """The sweep never runs per task: it would remove the containers of running siblings.

    Starts that come while it runs wait for it, and later ones skip it.
    """
    cli = FakeCli()
    gate = asyncio.Event()
    original = cli.run

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI, whose docker info answers only once the gate opens."""
        result = await original(args, stdin=stdin, env=env, check=check, timeout=timeout)
        if args[0] == 'info':
            await gate.wait()
        return result

    cli.run = run
    launcher = _launcher(cli)
    both = asyncio.gather(launcher.prepare(), launcher.start(_spec()), launcher.start(_spec()))
    for _ in range(3):
        await asyncio.sleep(0)
    assert cli.commands() == ['info']
    gate.set()
    await both
    await launcher.start(_spec())
    assert cli.commands().count('info') == 1
    assert cli.commands().count('ps') == 1


async def test_prepare_failure_is_raised_and_retried():
    """No daemon: every caller waiting on prepare() gets its error, and the next call asks docker info again.

    Later calls wait for that retry, even when it began before the other
    callers had seen the failure: a second sweep would remove the containers
    of the tasks started meanwhile.
    """
    cli = FakeCli(info=None)
    cli.responses['info'] = CliResult(1, '', 'Cannot connect to the Docker daemon')
    gate = asyncio.Event()
    original = cli.run

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI, whose docker info answers only once the gate opens."""
        if args[0] == 'info':
            await gate.wait()
        return await original(args, stdin=stdin, env=env, check=check, timeout=timeout)

    cli.run = run
    launcher = _launcher(cli)

    async def prepare_then_retry():
        """The first caller, which tries again as soon as it fails, before the other callers see the failure."""
        try:
            await launcher.prepare()
        except DockerError as error:
            cli.responses['info'] = CliResult(0, json.dumps(LINUX_ENGINE), '')
            await launcher.prepare()
            return error

    callers = asyncio.gather(
        prepare_then_retry(), launcher.start(_spec()), launcher.start(_spec()), return_exceptions=True
    )
    for _ in range(3):
        await asyncio.sleep(0)
    gate.set()
    error, *others = await callers
    assert isinstance(error, DockerError) and 'Cannot connect' in str(error)
    assert all(other is error for other in others)
    await launcher.prepare()
    assert cli.commands() == ['info', 'info', 'context', 'ps']


@pytest.mark.parametrize('endpoint', ['tcp://10.0.0.5:2376', 'ssh://builder'])
@pytest.mark.parametrize('publish', ['auto', 'true', 'false'])
async def test_prepare_refuses_a_daemon_on_another_host(endpoint, publish):
    """Its published port is out of reach and its mounts name its files: refused in every mode, before any task."""
    cli = FakeCli(context=CliResult(0, endpoint + '\n', ''))
    with pytest.raises(DockerError, match='on another host'):
        await _launcher(cli, publish=publish).prepare()
    assert 'ps' not in cli.commands()


async def test_prepare_reads_docker_host_when_the_cli_cannot_name_the_daemon():
    """An old CLI without contexts: DOCKER_HOST is the endpoint."""
    cli = FakeCli(context=CliResult(1, '', "docker: 'context' is not a docker command."))
    launcher = _launcher(cli, environ={'PATH': '/usr/bin', 'DOCKER_HOST': 'tcp://10.0.0.5:2376'})
    with pytest.raises(DockerError, match='tcp://10.0.0.5:2376'):
        await launcher.prepare()


@pytest.mark.full
async def test_cli_kills_a_command_that_does_not_answer():
    """A daemon that takes the connection and never answers: the command is killed, not waited on."""
    cli = dk.DockerCli(sys.executable)
    with pytest.raises(DockerError, match='timed out after 0.5 s'):
        await asyncio.wait_for(cli.run(['-c', 'import time; time.sleep(60)'], timeout=0.5), 5)


async def test_the_cli_gets_only_the_variables_it_needs(monkeypatch):
    """What the CLI reads itself reaches it; nothing else of the engine's environment does."""
    monkeypatch.setenv('RR_ENCRYPTION_KEY', 'canary')
    monkeypatch.setenv('DOCKER_HOST', 'unix:///run/test.sock')
    script = 'import json, os; print(json.dumps(dict(os.environ)))'
    cli = dk.DockerCli(sys.executable)
    ran = (await cli.run(['-c', script])).stdout
    attached = (await (await cli.attach(['-c', script])).communicate())[0].decode()
    for said in (ran, attached):
        assert 'canary' not in said
        assert json.loads(said)['DOCKER_HOST'] == 'unix:///run/test.sock'


@pytest.mark.parametrize(
    'memory, heap', [('1g', '-Xmx460m'), ('512M', '-Xmx230m'), ('16g', None), ('', '-Xmx460m'), ('lots', None)]
)
def test_the_document_parsers_java_fits_the_tasks_memory(memory, heap):
    """With custom nodes only, below the engine's own 5000 MB; a value the operator passes the task stays."""
    launcher = _launcher(memory=memory)
    assert launcher.container_env(_spec(custom_nodes=True), {}).get('_JAVA_OPTIONS') == heap
    own = _spec(custom_nodes=True, env={'_JAVA_OPTIONS': '-Xmx1g'})
    assert launcher.container_env(own, {})['_JAVA_OPTIONS'] == '-Xmx1g'
    assert not {'_JAVA_OPTIONS', 'RR_CUSTOM_NODES'} & set(launcher.container_env(_spec(), {}))


async def test_only_docker_wait_runs_without_a_time_limit():
    """Every command but docker wait has the CLI timeout; docker wait lasts as long as the task."""
    cli = FakeCli()
    launch = await _launcher(cli).start(_spec())
    assert await launch.wait() == 42
    assert cli.call('wait').timeout is None
    assert {call.timeout for call in cli.calls if call.args[0] != 'wait'} == {dk.CONST_CLI_TIMEOUT}


# ---------------------------------------------------------------------------
# The create call
# ---------------------------------------------------------------------------


async def test_create_is_interactive_never_a_tty_and_never_pulls():
    """-i or --autoterm ends the run at once; -t would make stdin close a hangup, not EOF."""
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    args = cli.call('create').args
    assert args[:2] == ['create', '-i']
    assert '-t' not in args and '--tty' not in args
    assert args[args.index('--pull') + 1] == 'never'


async def test_create_removes_itself_when_it_exits():
    """--rm: an engine that dies leaves no stopped container behind (its tasks end by --autoterm)."""
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    assert '--rm' in cli.call('create').args


@pytest.mark.parametrize(
    'state, code, said',
    [
        ('removing', 1, b'task says boom\n'),
        ('gone', 1, b'task says boom\n'),
        ('gone', 3, b'Error response from daemon: a docker the task itself ran\n'),
    ],
    ids=['removing', 'gone', 'gone-other-code'],
)
async def test_a_container_already_run_and_removed_counts_as_started(monkeypatch, state, code, said):
    """It exited and --rm is removing it, or has: the CLI's own code is the container's, its stderr the task's."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    cli = FakeCli(wait=CliResult(1, '', 'Error: No such container: c0ffee'))
    cli.states = ['created', state]
    cli.start_cli = {'exit_code': code, 'stderr': said}
    launch = await _launcher(cli, publish='true').start(_spec())
    assert await launch.process.stderr.read() == said
    assert await launch.wait() == code


async def test_create_carries_the_isolation_and_limits():
    """Every container drops its capabilities, gains no privileges, and has its limits and labels."""
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    args = cli.call('create').args
    pairs = {args[i]: args[i + 1] for i in range(len(args) - 1) if args[i].startswith('--')}
    assert pairs['--cap-drop'] == 'ALL'
    assert pairs['--security-opt'] == 'no-new-privileges'
    assert pairs['--memory'] == '2g'
    assert pairs['--cpus'] == '1'
    assert pairs['--pids-limit'] == '4096'
    assert pairs['--network'] == 'bridge'
    assert pairs['--log-driver'] == 'none'
    assert pairs['--add-host'] == 'host.docker.internal:host-gateway'
    labels = [args[i + 1] for i, a in enumerate(args) if a == '--label']
    assert labels == ['rocketride.task=proj.src', 'rocketride.eas=host-a:5565']


@pytest.mark.parametrize(
    'settings, memory, command',
    [
        ({}, '1g', ['timeout', '--signal=KILL', '86400', './engine']),
        ({'memory': '3g', 'max_lifetime': '0'}, '3g', ['./engine', 'ai/node.py']),
    ],
    ids=['defaults', 'set-by-the-operator'],
)
async def test_a_container_with_custom_nodes_has_limits_of_its_own(settings, memory, command):
    """Less memory and a longest lifetime, unless the operator set them; 0 is for one that is always on."""
    cli = FakeCli()
    await _launcher(cli, **settings).start(_spec(custom_nodes=True))
    args = cli.call('create').args
    assert args[args.index('--memory') + 1] == memory
    image_at = args.index('rocketride/node:3.4.0')
    assert args[image_at + 1 : image_at + 1 + len(command)] == command


async def test_command_line_inside_the_container():
    """The subprocess runtime's argv, both hosting flags kept, the port fixed, the model server rewritten."""
    cli = FakeCli()
    await _launcher(cli).start(_spec(shared_host=True))
    args = cli.call('create').args
    image_at = args.index('rocketride/node:3.4.0')
    assert args[image_at + 1 :] == [
        './engine',
        'ai/node.py',
        '/opt/data/task.json',
        '--autoterm',
        '--monitor=app',
        '--data_port=5570',
        '--data_host=0.0.0.0',
        f'--data_token_sha256={TOKEN_SHA}',
        '--hosted',
        '--shared-host',
        '--modelserver=host.docker.internal:5590',
        '--threads=2',
        '--dumps',
        '--trace=debugOut',
    ]


async def test_environment_goes_in_as_names_only():
    """-e NAME, the values in the CLI's own environment: nothing on argv, no env file."""
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    create = cli.call('create')
    names = [create.args[i + 1] for i, a in enumerate(create.args) if a == '-e']
    assert names and all('=' not in name for name in names)
    assert '--env-file' not in create.args
    assert not any('sk-secret' in a or 's3cr3t' in a for a in create.args)
    assert create.env['OPENAI_API_KEY'] == 'sk-secret'
    # A multiline value survives: it is never written to an env file
    assert create.env['MULTI'] == 'line one\nline two'
    assert {'OPENAI_API_KEY', 'MULTI'} <= set(names)
    # docker create skips an -e NAME its own environment lacks
    assert all(name in create.env for name in names)


async def test_host_only_variables_stay_out_and_the_cli_keeps_its_own():
    """Variables of the engine's host stay out; the CLI itself runs with the engine's PATH, HOME and docker settings."""
    cli = FakeCli()
    spec = _spec()
    spec.env.update(DOCKER_API_VERSION='1.41', DOCKER_TLS='0', UV_NO_CACHE='1')
    environ = {'PATH': '/usr/bin', 'HOME': '/home/eas', 'DOCKER_API_VERSION': '1.43', 'DOCKER_TLS': '1'}
    await _launcher(cli, environ=environ).start(spec)
    create = cli.call('create')
    names = [create.args[i + 1] for i, a in enumerate(create.args) if a == '-e']
    for host_only in ('PATH', 'HOME', 'UV_CACHE_DIR', 'XDG_CACHE_HOME', 'DOCKER_API_VERSION', 'DOCKER_TLS'):
        assert host_only not in names
    # The engine's own choice to skip its cache: the task installs from the image's
    assert 'UV_NO_CACHE' not in names
    assert 'LANG' in names
    # The CLI runs with the engine's PATH, HOME and docker settings, not the task's
    assert create.env['PATH'] == '/usr/bin'
    assert create.env['HOME'] == '/home/eas'
    assert create.env['DOCKER_API_VERSION'] == '1.43'
    assert create.env['DOCKER_TLS'] == '1'


async def test_a_cli_name_in_another_spelling_stays_out_of_the_container():
    """A name the CLI takes its own value of stays out of the container in any spelling.

    The engine loads its ``.env`` into its own environment and a ``.env``'s names are often written
    in lower case; the task's environment filter passes such a name on under the spelling it was
    written in. The CLI reads ``DOCKER_CONFIG`` exactly, so the other spelling is no use to it, and
    in the container it names a directory of the engine's host: a docker config directory holds
    registry credentials. The upper-cased spelling has always stayed out.
    """
    cli = FakeCli()
    spec = _spec()
    spec.env.update({'docker_config': '/home/eas/.docker', 'Docker_Host': 'tcp://10.0.0.2:2375'})
    environ = {'PATH': '/usr/bin', 'HOME': '/home/eas', 'DOCKER_CONFIG': '/etc/docker-engine'}

    await _launcher(cli, environ=environ).start(spec)

    create = cli.call('create')
    names = [create.args[i + 1] for i, a in enumerate(create.args) if a == '-e']
    assert 'docker_config' not in names
    assert 'Docker_Host' not in names
    # The task's own variables still reach it, so the filter has not widened
    assert 'LANG' in names
    # And the CLI still runs with the engine's own value, under the name it reads
    assert create.env['DOCKER_CONFIG'] == '/etc/docker-engine'


async def test_models_volume_and_hf_home_only_when_configured(tmp_path):
    """A models directory is mounted read-only with HF_HOME on it; without one, nothing is mounted.

    The host's own hub cache would win over HF_HOME, so it stays out.
    """
    cli = FakeCli()
    await _launcher(cli, models=str(tmp_path)).start(_spec(env={**_spec().env, 'HF_HUB_CACHE': '/host/hf/hub'}))
    create = cli.call('create')
    assert create.args[create.args.index('-v') + 1] == f'{tmp_path}:/models:ro'
    assert create.env['HF_HOME'] == '/models'
    assert 'HF_HUB_CACHE' not in create.env

    plain = FakeCli()
    await _launcher(plain).start(_spec())
    assert '-v' not in plain.call('create').args


async def test_uv_offline_true_has_a_task_install_its_packages_offline():
    """Turned on, UV_OFFLINE=1 goes in by name, whether the engine passed another value or none: uv uses the cache."""
    cli = FakeCli()
    await _launcher(cli, uv_offline='true').start(_spec(env={**_spec().env, 'UV_OFFLINE': '0'}))
    create = cli.call('create')
    names = [create.args[i + 1] for i, a in enumerate(create.args) if a == '-e']
    assert 'UV_OFFLINE' in names
    assert create.env['UV_OFFLINE'] == '1'
    assert _launcher(uv_offline='true').container_env(_spec(), {})['UV_OFFLINE'] == '1'


async def test_a_task_consults_the_index_by_default():
    """By default the launcher sets no UV_OFFLINE: the task gets the engine's own value, if it passes one."""
    told = FakeCli()
    await _launcher(told).start(_spec(env={**_spec().env, 'UV_OFFLINE': '0'}))
    assert told.call('create').env['UV_OFFLINE'] == '0'

    untold = FakeCli()
    await _launcher(untold).start(_spec())
    create = untold.call('create')
    assert 'UV_OFFLINE' not in create.args
    assert 'UV_OFFLINE' not in create.env
    assert 'UV_OFFLINE' not in _launcher().container_env(_spec(), {})


CONTAINER_ENV_DIR = '/opt/rocketride/envs/7'


async def test_a_container_is_told_its_launch_folder_and_looks_for_its_nodes_there(monkeypatch, tmp_path):
    """A server with no node sources: RR_ENV_DIR goes in by name, --nodes=<env dir>/nodes ahead of the pipeline's."""
    monkeypatch.setattr(dk, 'nodesSourceDir', lambda: '')
    cli = FakeCli()
    # Neither the engine's environment nor a mount names the folder: the runtime does, last
    env = {**_spec().env, 'RR_ENV_DIR': str(tmp_path)}
    spec = _spec(env_dir=CONTAINER_ENV_DIR, env=env, args=['--nodes=/pipe'])

    await _launcher(cli, mounts='RR_ENV_DIR').start(spec)

    create = cli.call('create')
    names = [create.args[i + 1] for i, a in enumerate(create.args) if a == '-e']
    assert 'RR_ENV_DIR' in names
    assert create.env['RR_ENV_DIR'] == CONTAINER_ENV_DIR
    argv = create.args[create.args.index('rocketride/node:3.4.0') + 1 :]
    assert [a for a in argv if a.startswith('--nodes=')] == [f'--nodes={CONTAINER_ENV_DIR}/nodes', '--nodes=/pipe']
    # The container makes its folder itself: nothing is made on the server's host
    assert os.listdir(tmp_path) == []


async def test_a_container_of_a_server_with_node_sources_is_passed_no_nodes_folder_and_still_its_launch_folder(
    monkeypatch,
):
    """A container cannot see the server's sources, so it is passed none, as before; RR_ENV_DIR is still set."""
    monkeypatch.setattr(dk, 'nodesSourceDir', lambda: '/repo/nodes/src/nodes')
    cli = FakeCli()

    await _launcher(cli).start(_spec(env_dir=CONTAINER_ENV_DIR))

    create = cli.call('create')
    assert create.env['RR_ENV_DIR'] == CONTAINER_ENV_DIR
    assert not [a for a in create.args if a.startswith('--nodes=')]


async def test_a_container_launch_without_a_folder_is_started_as_before(monkeypatch):
    monkeypatch.setattr(dk, 'nodesSourceDir', lambda: '')
    cli = FakeCli()

    await _launcher(cli).start(_spec())

    create = cli.call('create')
    assert 'RR_ENV_DIR' not in create.env
    assert not [a for a in create.args if a.startswith('--nodes=')]


async def test_uv_offline_false_leaves_the_engines_own_choice():
    """Turned off, the launcher sets nothing: the task gets the engine's UV_OFFLINE, if it passes one."""
    told = FakeCli()
    await _launcher(told, uv_offline='false').start(_spec(env={**_spec().env, 'UV_OFFLINE': '0'}))
    assert told.call('create').env['UV_OFFLINE'] == '0'

    untold = FakeCli()
    await _launcher(untold, uv_offline='false').start(_spec())
    create = untold.call('create')
    assert 'UV_OFFLINE' not in create.args
    assert 'UV_OFFLINE' not in create.env


async def test_a_relative_models_path_goes_in_absolute(monkeypatch, tmp_path):
    """Docker -v reads a bare name as a named volume: a path relative to the engine's directory goes in absolute."""
    (tmp_path / 'models').mkdir()
    monkeypatch.chdir(tmp_path)
    cli = FakeCli()
    await _launcher(cli, models='models').start(_spec())
    create = cli.call('create')
    assert create.args[create.args.index('-v') + 1] == f'{os.path.abspath("models")}:/models:ro'


async def test_a_models_directory_that_is_missing_stops_the_task(tmp_path):
    """Docker -v would create it empty on the host: the start fails before create."""
    cli = FakeCli()
    with pytest.raises(DockerError, match='docker.models is mounted'):
        await _launcher(cli, models=str(tmp_path / 'missing')).start(_spec())
    assert 'create' not in cli.commands()


@pytest.mark.skipif(os.name == 'nt', reason='no ":" in a Windows file name')
async def test_a_models_path_with_a_colon_stops_the_task(monkeypatch):
    """Docker -v would split the path: the start fails before create."""
    monkeypatch.setattr(dk.os.path, 'isdir', lambda p: True)
    cli = FakeCli()
    with pytest.raises(DockerError, match='docker.models is mounted.*has a ":"'):
        await _launcher(cli, models='/srv/mo:dels').start(_spec())
    assert 'create' not in cli.commands()


@pytest.mark.parametrize('flag', ['-p', '--publish'])
async def test_ip_mode_publishes_nothing(flag):
    """In IP mode the data port is not published: the engine dials the container itself."""
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    assert flag not in cli.call('create').args


def _ids(monkeypatch, uid, gid):
    """Pretend the engine runs as uid:gid."""
    monkeypatch.setattr(dk.os, 'getuid', lambda: uid, raising=False)
    monkeypatch.setattr(dk.os, 'getgid', lambda: gid, raising=False)


async def test_tasks_run_as_the_engines_user_in_the_images_group(monkeypatch):
    """The engine's uid:gid, to read a mount as the engine does; the image's group, to write what a run installs."""
    _ids(monkeypatch, 1001, 1001)
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    args = cli.call('create').args
    assert args[args.index('--user') + 1] == '1001:1001'
    assert args[args.index('--group-add') + 1] == '1000'
    # The task file is that user's, or the task could not read it
    member = tarfile.open(fileobj=io.BytesIO(cli.call('cp').stdin)).getmember('task.json')
    assert (member.uid, member.gid, member.mode) == (1001, 1001, 0o600)


async def test_an_engine_in_the_images_group_needs_no_group_add(monkeypatch):
    """An engine whose gid is the image's group runs tasks as itself, with no --group-add."""
    _ids(monkeypatch, 1000, 1000)
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    args = cli.call('create').args
    assert args[args.index('--user') + 1] == '1000:1000'
    assert '--group-add' not in args


async def test_a_rootless_daemon_runs_tasks_as_its_root(monkeypatch):
    """Rootless: the container's root is the engine's user on the host."""
    _ids(monkeypatch, 1001, 1001)
    cli = FakeCli(info=ROOTLESS_ENGINE)
    await _launcher(cli).start(_spec())
    args = cli.call('create').args
    assert args[args.index('--user') + 1] == '0:0'
    assert args[args.index('--group-add') + 1] == '1000'
    member = tarfile.open(fileobj=io.BytesIO(cli.call('cp').stdin)).getmember('task.json')
    assert (member.uid, member.gid) == (0, 0)


async def test_a_root_engine_never_runs_a_task_as_root(monkeypatch):
    """Container root is host root on a daemon without user namespaces: a root engine's tasks run as the image user."""
    _ids(monkeypatch, 0, 0)
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    assert '--user' not in cli.call('create').args
    member = tarfile.open(fileobj=io.BytesIO(cli.call('cp').stdin)).getmember('task.json')
    assert (member.uid, member.gid) == (1000, 1000)
    # Rootless is another matter: there the container's root is the engine's own user
    assert _launcher().task_user(ROOTLESS_ENGINE) == (0, 0)


async def test_an_engine_without_a_uid_keeps_the_image_user(monkeypatch):
    """An engine with no uid (Windows): no --user, and the task file belongs to the image user."""
    monkeypatch.delattr(dk.os, 'getuid', raising=False)
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    assert '--user' not in cli.call('create').args
    member = tarfile.open(fileobj=io.BytesIO(cli.call('cp').stdin)).getmember('task.json')
    assert (member.uid, member.gid) == (1000, 1000)


# ---------------------------------------------------------------------------
# The task file
# ---------------------------------------------------------------------------


def test_task_tar_is_one_private_member_owned_by_the_image_user():
    """The task tar holds task.json alone, 0600 and owned by rocketride."""
    archive = tarfile.open(fileobj=io.BytesIO(task_tar(b'{"a": 1}')))
    (member,) = archive.getmembers()
    assert member.name == 'task.json'
    assert (member.uid, member.gid, member.mode) == (1000, 1000, 0o600)
    assert (member.uname, member.gname) == ('rocketride', 'rocketride')
    assert archive.extractfile(member).read() == b'{"a": 1}'


def test_task_tar_for_another_user_is_known_by_number_only():
    """For another user the tar names the owner by number only: the image has no such names."""
    (member,) = tarfile.open(fileobj=io.BytesIO(task_tar(b'{}', 1001, 1002))).getmembers()
    assert (member.uid, member.gid, member.mode) == (1001, 1002, 0o600)
    assert (member.uname, member.gname) == ('', '')


async def test_task_file_goes_in_as_a_tar_stream_before_start():
    """The task file reaches /opt/data as a tar stream on stdin, before the container starts."""
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    cp = cli.call('cp')
    assert cp.args == ['cp', '-', 'c0ffee:/opt/data']
    member = tarfile.open(fileobj=io.BytesIO(cp.stdin)).extractfile('task.json').read()
    assert member == _spec().task_file
    assert cli.order.index('cp') < cli.order.index('start')
    assert cli.attached == [['start', '-a', '-i', 'c0ffee']]


async def test_only_the_task_file_is_copied_in():
    """Nothing but the task file goes into the container: the run downloads its nodes itself after it starts."""
    cli = FakeCli()
    await _launcher(cli).start(_spec())
    assert [call.args for call in cli.calls if call.args[0] == 'cp'] == [['cp', '-', 'c0ffee:/opt/data']]


def test_a_directory_belongs_to_the_user_given_whatever_the_engines_disk_says(tmp_path):
    """Every member is that user's; folders and programs 0755, other files 0644, whatever the engine's disk says."""
    folder = tmp_path / 'mocks'
    folder.mkdir()
    for name in ('IGlobal.py', 'tool.cmd'):
        (folder / name).write_text('')
    os.chmod(folder / 'IGlobal.py', 0o666)
    os.chmod(folder / 'tool.cmd', 0o755)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        dk.add_directory(tar, str(folder), 'mocks', 2**20, 1001, 1001)

    members = {member.name: member for member in tarfile.open(fileobj=io.BytesIO(buffer.getvalue())).getmembers()}
    assert {(m.uid, m.gid, m.uname, m.gname) for m in members.values()} == {(1001, 1001, '', '')}
    assert [members[name].mode for name in ('mocks', 'mocks/IGlobal.py', 'mocks/tool.cmd')] == [0o755, 0o644, 0o755]


async def test_create_finds_the_clis_config_but_the_task_never_sees_it():
    """Windows: docker create gets what the CLI reads its context from; none of it goes into the container."""
    environ = {
        'PATH': 'C:\\Windows\\system32',
        'USERPROFILE': 'C:\\Users\\eas',
        'APPDATA': 'C:\\Users\\eas\\AppData\\Roaming',
        'SYSTEMROOT': 'C:\\Windows',
    }
    cli = FakeCli()
    await _launcher(cli, environ=environ).start(_spec())
    create = cli.call('create')
    assert {name: create.env[name] for name in ('USERPROFILE', 'APPDATA', 'SYSTEMROOT')} == {
        'USERPROFILE': 'C:\\Users\\eas',
        'APPDATA': 'C:\\Users\\eas\\AppData\\Roaming',
        'SYSTEMROOT': 'C:\\Windows',
    }
    names = [create.args[i + 1] for i, a in enumerate(create.args) if a == '-e']
    assert not {'USERPROFILE', 'APPDATA', 'SYSTEMROOT'} & set(names)


async def test_the_clis_own_variables_never_go_in_from_the_task():
    """Docker create would hand the task the CLI's value of these: the daemon's address, its config and keys."""
    cli = FakeCli()
    spec = _spec()
    spec.env.update({'DOCKER_HOST': 'tcp://task:2375', 'DOCKER_CONFIG': '/task/docker', 'APPDATA': 'C:\\task'})
    await _launcher(cli).start(spec)
    names = [cli.call('create').args[i + 1] for i, a in enumerate(cli.call('create').args) if a == '-e']
    assert not {'DOCKER_HOST', 'DOCKER_CONFIG', 'APPDATA'} & set(names)


def test_task_data_path_is_the_images():
    """Tasks keep their data in the image's /opt/data."""
    assert _launcher().task_data_path == '/opt/data'


# ---------------------------------------------------------------------------
# The address
# ---------------------------------------------------------------------------


async def test_ip_mode_dials_the_container_ip_from_its_network():
    """In IP mode the engine dials the container's IP on its network, at port 5570."""
    cli = FakeCli()
    launch = await _launcher(cli).start(_spec())
    assert launch.address == '172.17.0.5:5570'
    inspects = [c.args for c in cli.calls if c.args[0] == 'inspect']
    assert ['inspect', '--format', '{{json .NetworkSettings.Networks}}', 'c0ffee'] in inspects


async def test_ip_mode_waits_for_the_daemon_to_give_an_ip(monkeypatch):
    """An IP the daemon has not assigned yet is polled for until it appears."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    answers = iter([json.dumps({'bridge': {'IPAddress': ''}}), json.dumps({'bridge': {'IPAddress': '172.17.0.9'}})])
    cli = FakeCli()
    original = cli._inspect
    cli.responses['inspect'] = lambda args: (
        original(args) if '{{.State.Status}}' in args else CliResult(0, next(answers), '')
    )
    launch = await _launcher(cli).start(_spec())
    assert launch.address == '172.17.0.9:5570'


async def test_published_mode_dials_loopback_and_gives_the_port_back():
    """In published mode the pool's port is published on loopback, dialled there and released by cleanup."""
    server = _server()
    cli = FakeCli(info=DOCKER_DESKTOP)
    launch = await _launcher(cli, server=server).start(_spec())
    args = cli.call('create').args
    assert args[args.index('-p') + 1] == '127.0.0.1:20009:5570'
    assert launch.address == '127.0.0.1:20009'
    assert not any('{{json .NetworkSettings.Networks}}' in c.args for c in cli.calls)
    await launch.cleanup()
    server.release_port.assert_called_once_with(20009)


async def test_a_port_the_daemon_cannot_bind_stays_out_of_the_pool_and_the_start_is_tried_on_the_next(monkeypatch):
    """The pool probes where the server runs and the daemon binds where it runs: the next start must not get it again."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    server, cli = _server(), FakeCli(info=DOCKER_DESKTOP)
    server.assign_port.side_effect = [20009, 20010]
    cli.states = ['created']
    said = b'Error response from daemon: failed to bind host port 127.0.0.1:20009/tcp: address already in use\n'
    cli.start_cli = {'returncode': 1, 'stderr': said}
    attach = cli.attach

    async def refused_once(args):
        if cli.attached:
            cli.states, cli.start_cli = ['running'], {}
        return await attach(args)

    cli.attach = refused_once
    launch = await _launcher(cli, server=server).start(_spec())
    assert launch.address == '127.0.0.1:20010'
    server.release_port.assert_not_called()


# ---------------------------------------------------------------------------
# Exit code, stop, cleanup
# ---------------------------------------------------------------------------


async def test_exit_code_comes_from_docker_wait_not_the_cli():
    """The CLI died by SIGKILL (-9); the container's own code is 42."""
    launch = await _launcher().start(_spec())
    launch.process.returncode = -9
    assert await launch.wait() == 42
    assert launch.returncode == 42


async def test_exit_code_comes_from_the_cli_when_docker_wait_cannot_run():
    """A docker wait that cannot even be spawned (EMFILE, say): the CLI's code stands, so the task can end."""
    cli = FakeCli()
    original = cli.run

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI, whose docker wait cannot be spawned."""
        if args[0] == 'wait':
            raise OSError(24, 'Too many open files')
        return await original(args, stdin=stdin, env=env, check=check, timeout=timeout)

    cli.run = run
    launch = await _launcher(cli).start(_spec())
    launch.process.returncode = 3
    assert await launch.wait() == 3
    assert launch.returncode == 3


async def test_exit_is_watched_only_once_the_container_has_started(monkeypatch):
    """A created container makes docker wait return 0 at once, so it must not run before start."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    cli = FakeCli()
    cli.states = ['created', 'created', 'running']
    launch = await _launcher(cli).start(_spec())
    await asyncio.sleep(0)
    statuses = [i for i, c in enumerate(cli.calls) if '{{.State.Status}}' in c.args]
    waits = [i for i, c in enumerate(cli.calls) if c.args[0] == 'wait']
    assert len(statuses) == 3
    assert waits and waits[0] > statuses[-1]
    assert await launch.wait() == 42


START_REFUSAL = 'Error response from daemon: Bind for 127.0.0.1:20009 failed: port is already allocated'
LONG_START_REFUSAL = f'Error response from daemon: {"x" * 5000} port is already allocated'


@pytest.mark.parametrize(
    'states, end, said',
    [
        (['created'], {'returncode': 1}, START_REFUSAL),
        (['created'], {'returncode': 1}, LONG_START_REFUSAL),
        (['created', 'removing'], {'exit_code': 1}, START_REFUSAL),
        (['created', 'gone'], {'exit_code': 1}, START_REFUSAL),
        (['created', 'gone'], {'exit_code': 1}, LONG_START_REFUSAL),
    ],
    ids=['created', 'created-long', 'removing', 'gone', 'gone-long'],
)
async def test_a_container_that_never_starts_is_removed(monkeypatch, states, end, said):
    """The daemon refused the start, seen while it is still created or as --rm removes it: its reason, and it goes."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    cli = FakeCli()
    cli.states = states
    cli.start_cli = dict(end, stderr=f'{said}\n'.encode())
    with pytest.raises(DockerError) as raised:
        await _launcher(cli).start(_spec())
    assert str(raised.value) == f'Container c0ffee did not start: {said[-4000:]}'
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']
    assert 'wait' not in cli.commands()


#: A value the engine masks in what a task writes
TASK_SECRET = 'placeholder-task-value-000123'


def _masked(text):
    """The spec's mask (LaunchSpec.scrub), a stand-in for the engine's that knows one value: it reads ***."""
    return text.replace(TASK_SECRET, '***')


def _cut_through_the_secret(head=''):
    """Text whose last 4000 characters start with the secret's last 10: cut before it is masked, they show."""
    return f'{head}{TASK_SECRET}{"y" * 3990}'


@pytest.mark.parametrize('cut', [False, True], ids=['whole', 'cut'])
@pytest.mark.parametrize(
    'states, end',
    [(['created'], {'returncode': 1}), (['created', 'gone'], {'exit_code': 1})],
    ids=['exited', 'refused'],
)
async def test_what_a_container_that_never_starts_said_is_masked_before_it_is_cut(monkeypatch, states, end, cut):
    """The CLI's stderr in the start's error is masked before it is cut: no piece of a held value is left."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    head = 'Error response from daemon: '
    said = _cut_through_the_secret(head) if cut else f'{head}{TASK_SECRET} refused'
    cli = FakeCli()
    cli.states = states
    cli.start_cli = dict(end, stderr=f'{said}\n'.encode())
    with pytest.raises(DockerError) as raised:
        await _launcher(cli).start(_spec(scrub=_masked))
    assert TASK_SECRET[-10:] not in str(raised.value)
    assert str(raised.value) == f'Container c0ffee did not start: {_masked(said)[-4000:]}'


async def _what_the_start_shows(monkeypatch, place, said, scrub):
    """What a start shows of what its attached CLI said: in its error when the CLI exited or the daemon refused the
    start, in the debug line when the start was undone after the task exited.
    """
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    logged = []
    monkeypatch.setattr(dk, 'debug', logged.append)
    cli = FakeCli()
    if place == 'undone':

        class Crashed(FakeProcess):
            """A task that wrote on stderr and exited with 3."""

            async def communicate(self, input=None):
                """What it wrote on stderr before it went."""
                return b'', said.encode()

        async def gone(args):
            """The attached CLI of a task that has already exited."""
            return Crashed(returncode=3)

        cli.networks = json.dumps({'bridge': {'IPAddress': ''}})
        cli.attach = gone
    else:
        cli.states = ['created'] if place == 'exited' else ['created', 'gone']
        end = {'returncode': 1} if place == 'exited' else {'exit_code': 1}
        cli.start_cli = dict(end, stderr=f'{said}\n'.encode())
    with pytest.raises(DockerError) as raised:
        await _launcher(cli).start(_spec(scrub=scrub))
    if place == 'undone':
        undone = '[docker] task proj.src wrote before its start was undone: '
        return next(line[len(undone) :] for line in logged if line.startswith(undone))
    return str(raised.value).removeprefix('Container c0ffee did not start: ')


@pytest.mark.parametrize('place', ['exited', 'refused', 'undone'])
async def test_the_mask_reads_only_the_last_16000_bytes_of_what_the_cli_said(monkeypatch, place):
    """However much the task wrote, the mask reads only the CLI's last 16000 bytes, as for kubectl attach: its work on
    the server's event loop, before the container is removed, stays small.
    """
    read = []

    def scrub(text):
        read.append(len(text))
        return _masked(text)

    lines = ('z' * 99 + '\n') * 200
    said = f'Error response from daemon:\n{lines}{TASK_SECRET} refused'
    shown = await _what_the_start_shows(monkeypatch, place, said, scrub)
    assert read and max(read) <= 16000
    assert shown == _masked(said)[-4000:]


@pytest.mark.parametrize('place', ['exited', 'refused'])
async def test_a_value_cut_at_the_start_of_what_the_cli_said_never_shows(monkeypatch, place):
    """The line the kept 16000 bytes start inside goes, and a piece of a one-line value with it, as for kubectl
    attach.
    """
    # With the line break the CLI ends on, the kept bytes start with the value's last 10 characters; blanks, which the
    # strip drops, fill the rest
    said = f'Error response from daemon: {TASK_SECRET}{" " * (16000 - 11)}'
    shown = await _what_the_start_shows(monkeypatch, place, said, _masked)
    assert shown == '(one line longer than the last 16000 bytes kept, not shown)'


@pytest.mark.parametrize('place', ['exited', 'refused', 'undone'])
async def test_a_value_of_several_lines_the_kept_bytes_start_inside_never_shows(monkeypatch, place):
    """A key of several lines began before the kept 16000 bytes: the engine's mask (credential_scrub.mask_cut) masks
    what of it they begin with, its last line included, which is too short to be held on its own.
    """
    key = '\n'.join([f'key-line-{n:03d}-' + 'q' * 48 for n in range(300)] + ['key-end-9z'])
    control = 'control-docker-kept-bytes'
    credential_scrub.register_values(control, credential_scrub.handed_forms([key], []))
    try:
        said = f'Error response from daemon:\n{key}\nrefused'
        shown = await _what_the_start_shows(
            monkeypatch, place, said, lambda text: credential_scrub.mask_cut(text, [control])
        )
    finally:
        credential_scrub.release_control(control)
    assert shown == '***\nrefused'


@pytest.mark.full
async def test_a_start_whose_every_look_is_slow_ends_in_time(monkeypatch):
    """Each look answers, slowly, that the container is only created: the start ends within its time, not its count."""
    monkeypatch.setattr(dk, 'CONST_CLI_TIMEOUT', 0.2)
    cli = FakeCli()
    cli.states = ['created']
    original = cli.run

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI, whose every inspect takes a while to answer."""
        if args[0] == 'inspect':
            await asyncio.sleep(0.05)
        return await original(args, stdin=stdin, env=env, check=check, timeout=timeout)

    cli.run = run
    with pytest.raises(DockerError, match=r'did not start within 0\.2 s'):
        await _launcher(cli).start(_spec())
    assert len([c for c in cli.calls if '{{.State.Status}}' in c.args]) < 200
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']


async def test_wait_survives_a_timeout_around_it():
    """_process_exit_code wraps wait() in a timeout; the watch on docker wait must outlive it."""
    gate = asyncio.Event()

    async def slow_wait(args):
        """A docker wait that returns only once the gate opens."""
        await gate.wait()
        return CliResult(0, '7\n', '')

    cli = FakeCli()

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI, with docker wait held at the gate."""
        if args[0] == 'wait':
            return await slow_wait(args)
        return await FakeCli.run(cli, args, stdin=stdin, env=env, check=check, timeout=timeout)

    cli.run = run
    launch = await _launcher(cli).start(_spec())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(launch.wait(), timeout=0.01)
    gate.set()
    assert await launch.wait() == 7


def _held_running(cli):
    """Hold the fake's docker wait at a gate, so the task runs until the test opens it; return the gate."""
    gate = asyncio.Event()
    original = cli.run

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI, with docker wait held at the gate."""
        if args[0] == 'wait':
            await gate.wait()
        return await original(args, stdin=stdin, env=env, check=check, timeout=timeout)

    cli.run = run
    return gate


async def test_terminate_and_kill_go_through_the_daemon():
    """SIGTERM and SIGKILL reach the container as docker kill commands."""
    cli = FakeCli(wait=CliResult(0, '', ''))
    gate = _held_running(cli)
    launch = await _launcher(cli).start(_spec())
    launch.terminate()
    launch.kill()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    kills = [c.args for c in cli.calls if c.args[0] == 'kill']
    assert kills == [['kill', '-s', 'TERM', 'c0ffee'], ['kill', 'c0ffee']]
    gate.set()


#: What the CLI says when it cannot reach the daemon (Windows, named pipe missing): not an answer of the daemon's
DAEMON_DOWN = (
    'Post "http://%2F%2F.%2Fpipe%2Fdocker_engine/v1.47/containers/c0ffee/kill?signal=TERM": open //./pipe/docker_engine: '
    'The system cannot find the file specified. This error may indicate that the docker daemon is not running.'
)


@pytest.mark.parametrize(
    'kill, line',
    [
        (
            CliResult(1, '', 'Error response from daemon: permission denied\n'),
            '[docker] docker kill -s TERM of c0ffee failed: Error response from daemon: permission denied',
        ),
        (CliResult(1, '', '\n'), '[docker] docker kill -s TERM of c0ffee failed: exit 1'),
        (CliResult(0, '', ''), None),
        (CliResult(1, '', 'Error response from daemon: No such container: c0ffee\n'), None),
        (
            CliResult(
                1, '', 'Error response from daemon: cannot kill container: c0ffee: container c0ffee is not running\n'
            ),
            None,
        ),
        (
            CliResult(1, '', f'error during connect: {DAEMON_DOWN}\n'),
            f'[docker] docker kill -s TERM of c0ffee failed: error during connect: {DAEMON_DOWN}',
        ),
    ],
    ids=['refused', 'refused-silently', 'delivered', 'gone', 'ended', 'daemon-down'],
)
async def test_a_signal_is_logged_only_when_the_daemon_refuses_it(monkeypatch, kill, line):
    """A refused ``docker kill`` logs its reason, or exit code; one delivered, or too late to stop anything, nothing (#4537)."""
    logged = []
    monkeypatch.setattr(dk, 'warning', logged.append)
    cli = FakeCli(wait=CliResult(0, '', ''), kill=kill)
    gate = _held_running(cli)
    try:
        launch = await _launcher(cli).start(_spec())
        launch.terminate()
        for _ in range(5):
            await asyncio.sleep(0)
        assert ['kill', '-s', 'TERM', 'c0ffee'] in [call.args for call in cli.calls]
        # The signal's answer was read: a line left out was left out by the report, not by a report still to come
        assert not launch._signals
        assert [said for said in logged if 'docker kill' in said] == ([line] if line else [])
    finally:
        gate.set()


def _kill_timed_out(args):
    """A docker kill with no answer in time: the CLI raises, as DockerCli.run does on its timeout."""
    raise DockerError('docker kill timed out after 60 s')


async def test_a_signal_whose_cli_raises_is_logged(monkeypatch):
    """A docker kill that raises, its timeout for one, leaves the reason in the log (#4537)."""
    logged = []
    monkeypatch.setattr(dk, 'warning', logged.append)
    cli = FakeCli(wait=CliResult(0, '', ''), kill=_kill_timed_out)
    gate = _held_running(cli)
    try:
        launch = await _launcher(cli).start(_spec())
        launch.kill()
        for _ in range(5):
            await asyncio.sleep(0)
        assert '[docker] docker kill of c0ffee failed: docker kill timed out after 60 s' in logged
    finally:
        gate.set()


async def test_an_inspect_that_fails_is_not_reported_as_a_missing_address(monkeypatch):
    """The error names why ``docker inspect`` failed, not an IPv4 address (#4537)."""
    patch_module_sleep(monkeypatch, dk, instantly())
    cli = FakeCli()
    answer = cli.responses['inspect']

    def refused(args):
        """The state reads; the address does not."""
        if '{{.State.Status}}' in args:
            return answer(args)
        return CliResult(1, '', 'Error response from daemon: permission denied\n')

    cli.responses['inspect'] = refused
    with pytest.raises(DockerError, match='docker inspect failed: Error response from daemon: permission denied'):
        await _launcher(cli).start(_spec())


async def test_an_inspect_refused_once_then_answered_is_reported_by_the_answer(monkeypatch):
    """A refused address inspect that a later one answers does not stand in for the answer (#4537)."""
    patch_module_sleep(monkeypatch, dk, instantly())
    cli = FakeCli()
    cli.networks = json.dumps({'bridge': {'IPAddress': ''}})
    answer = cli.responses['inspect']
    refusals = [CliResult(1, '', 'Error response from daemon: busy\n')]

    def refused_once(args):
        """The state reads; the first address inspect is refused, the later ones answer."""
        if '{{.State.Status}}' not in args and refusals:
            return refusals.pop()
        return answer(args)

    cli.responses['inspect'] = refused_once
    with pytest.raises(DockerError, match='no IPv4 address'):
        await _launcher(cli).start(_spec())


@pytest.mark.parametrize('stderr, named', [('refusal {n}\n', 'refusal 40'), ('', 'exit 1')], ids=['said', 'silent'])
async def test_an_address_error_names_the_last_refusal(monkeypatch, stderr, named):
    """Of 40 refused address inspects the error names the last; one that says nothing, by its exit code (#4537)."""
    patch_module_sleep(monkeypatch, dk, instantly())
    cli = FakeCli()
    answer = cli.responses['inspect']
    tries = iter(range(1, 1000))

    def refused(args):
        """The state reads; each address inspect is refused, in words of its own."""
        if '{{.State.Status}}' in args:
            return answer(args)
        return CliResult(1, '', stderr.format(n=next(tries)))

    cli.responses['inspect'] = refused
    with pytest.raises(DockerError) as raised:
        await _launcher(cli).start(_spec())
    assert str(raised.value) == f'Container c0ffee address could not be read: docker inspect failed: {named}'


@pytest.mark.parametrize(
    'refused, why',
    [(200, ': docker inspect failed: Error response from daemon: permission denied'), (1, '')],
    ids=['every-look', 'first-look'],
)
async def test_a_state_inspect_that_fails_says_why_the_start_failed(monkeypatch, refused, why):
    """A daemon that refuses every state inspect is named in the error; one refusal a later answer follows is not (#4537)."""
    patch_module_sleep(monkeypatch, dk, instantly())
    cli = FakeCli()
    cli.states = ['created']
    answer = cli.responses['inspect']
    looks = iter(range(1, 1000))

    def refused_first(args):
        """The first ``refused`` state inspects are refused; the later ones find the container still created."""
        if '{{.State.Status}}' in args and next(looks) <= refused:
            return CliResult(1, '', 'Error response from daemon: permission denied\n')
        return answer(args)

    cli.responses['inspect'] = refused_first
    with pytest.raises(DockerError) as raised:
        await _launcher(cli).start(_spec())
    assert str(raised.value) == f'Container c0ffee did not start{why}'


@pytest.mark.parametrize('said, detail', [(START_REFUSAL, START_REFUSAL), ('', 'no message')], ids=['said', 'silent'])
async def test_a_start_the_cli_gave_up_on_names_the_refused_state_inspect_too(monkeypatch, said, detail):
    """A CLI that exits while the state inspect is refused: the error has what it said, or no message, and why (#4537)."""
    patch_module_sleep(monkeypatch, dk, instantly())
    cli = FakeCli()
    cli.start_cli = {'returncode': 1, 'stderr': f'{said}\n'.encode() if said else b''}
    answer = cli.responses['inspect']

    def refused(args):
        """Every state inspect is refused; the address one answers."""
        if '{{.State.Status}}' in args:
            return CliResult(1, '', 'Error response from daemon: permission denied\n')
        return answer(args)

    cli.responses['inspect'] = refused
    with pytest.raises(DockerError) as raised:
        await _launcher(cli).start(_spec())
    why = 'docker inspect failed: Error response from daemon: permission denied'
    assert str(raised.value) == f'Container c0ffee did not start: {detail}: {why}'


@pytest.mark.parametrize('looked', ['state', 'address'])
async def test_a_start_that_times_out_still_says_why_the_inspect_failed(monkeypatch, looked):
    """A start that runs out of time still names why its last inspect failed, of the state or of the address (#4537)."""
    cli = FakeCli()
    answer = cli.responses['inspect']

    def refused(args):
        """The inspect the case names is refused; the other one answers."""
        if ('{{.State.Status}}' in args) == (looked == 'state'):
            return CliResult(1, '', 'Error response from daemon: permission denied\n')
        return answer(args)

    cli.responses['inspect'] = refused
    original = cli.run
    time_is_up = asyncio.Event()
    looks = []
    deadlines = []

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI: the first inspect the case names is refused, and the start's time is up at the second one."""
        if args[0] == 'inspect' and ('{{.State.Status}}' in args) == (looked == 'state'):
            looks.append(args)
            if len(looks) > 1:
                time_is_up.set()
                await asyncio.Event().wait()
        return await original(args, stdin=stdin, env=env, check=check, timeout=timeout)

    async def wait_for(awaitable, timeout):
        """The start's deadline, reached when the test says so rather than by a clock."""
        deadlines.append(timeout)
        task = asyncio.ensure_future(awaitable)
        up = asyncio.ensure_future(time_is_up.wait())
        await asyncio.wait({task, up}, return_when=asyncio.FIRST_COMPLETED)
        up.cancel()
        if task.done():
            return task.result()
        task.cancel()
        await asyncio.wait({task})
        raise asyncio.TimeoutError

    cli.run = run
    # The module's own view of asyncio, then its wait_for: patched in this order, the real asyncio is never touched
    patch_module_sleep(monkeypatch, dk, instantly())
    monkeypatch.setattr(dk.asyncio, 'wait_for', wait_for)
    with pytest.raises(
        DockerError,
        match=f'did not start within {dk.CONST_CLI_TIMEOUT:g} s: docker inspect failed: .*permission denied',
    ):
        await _launcher(cli).start(_spec())
    # Each wait the start reached went through the fake, so no clock decided the outcome
    assert deadlines == [dk.CONST_CLI_TIMEOUT] * (1 if looked == 'state' else 2)
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']


# ---------------------------------------------------------------------------
# Whether the kernel's out-of-memory killer ended the container (#3397)
# ---------------------------------------------------------------------------


async def test_the_daemon_is_asked_for_the_containers_oom_event(monkeypatch):
    """Its events keep a container's oom after --rm removed it (measured: inspect no longer finds it)."""
    cli = FakeCli(wait=CliResult(0, '137\n', ''), events=CliResult(0, 'oom\n', ''))
    launch = await _launcher(cli).start(_spec())
    await launch.wait()
    monkeypatch.setattr(dk.time, 'time', lambda: 1765400000.25)
    assert await launch.oom_killed()
    look = cli.call('events')
    # Up to now, as the daemon keeps them: a later --until makes the daemon stream until then
    assert look.args == [
        'events',
        '--until',
        '1765400000.250',
        '--filter',
        'container=c0ffee',
        '--filter',
        'event=oom',
        '--format',
        '{{.Action}}',
    ]
    assert look.timeout == 2.0


def _events_timed_out(args):
    """A docker events that did not answer in time."""
    raise DockerError('docker events timed out after 2 s')


@pytest.mark.parametrize(
    'events',
    [CliResult(0, '', ''), CliResult(1, '', 'Cannot connect to the Docker daemon'), _events_timed_out],
    ids=['no-oom-event', 'events-failed', 'events-timed-out'],
)
async def test_a_container_with_no_oom_event_to_show_was_not_killed_for_memory(events):
    """A docker kill -s KILL from outside, or an answer docker cannot give: the SIGKILL alone decides."""
    launch = await _launcher(FakeCli(wait=CliResult(0, '137\n', ''), events=events)).start(_spec())
    await launch.wait()
    assert not await launch.oom_killed()


def _running_engine(launch):
    """A running TaskEngine over ``launch``, with only what stop_task reads."""
    engine = TaskEngine.__new__(TaskEngine)
    engine.engine_key = 'enginehash:user-1'
    engine.state = EngineState.RUNNING
    engine._status = SimpleNamespace(state=TASK_STATE.RUNNING.value)
    engine._launch = launch
    engine._termination_lock = asyncio.Lock()
    engine._stop_count = 0
    engine._gave_up = False
    engine._task_metrics = None
    engine.debug_message = MagicMock()
    return engine


async def test_a_stop_whose_kills_the_daemon_refuses_lets_go_and_a_later_stop_signals_again(monkeypatch):
    """An authorization plugin refuses docker kill, so the container runs on with its attach up.

    The stop gives up after its bound and says so, the lock is free, and the next stop sends both signals again.
    """
    monkeypatch.setattr(task_engine, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.01)
    monkeypatch.setattr(task_engine, 'CONST_STOP_WAIT_TIMEOUT', 0.2)
    said = []
    monkeypatch.setattr(task_engine, 'warning', said.append)
    cli = FakeCli(kill=CliResult(1, '', 'Error response from daemon: authorization denied by plugin authz'))
    gate = _held_running(cli)
    launch = await _launcher(cli).start(_spec())
    engine = _running_engine(launch)

    await asyncio.wait_for(TaskEngine.stop_task(engine, reason='ttl'), timeout=5)
    assert launch.returncode is None and engine.state is EngineState.STOPPING
    assert not engine._termination_lock.locked()
    assert len(said) == 1 and 'left running' in said[0]
    assert engine.left_running

    await asyncio.wait_for(TaskEngine.stop_task(engine, reason='user'), timeout=5)
    kills = [c.args for c in cli.calls if c.args[0] == 'kill']
    assert kills == [['kill', '-s', 'TERM', 'c0ffee'], ['kill', 'c0ffee']] * 2
    assert engine.left_running
    gate.set()


async def test_cleanup_removes_the_container_once():
    """Cleanup runs rm -f once, however often it is called."""
    cli = FakeCli()
    launch = await _launcher(cli).start(_spec())
    await launch.cleanup()
    await launch.cleanup()
    assert [c.args for c in cli.calls if c.args[0] == 'rm'] == [['rm', '-f', 'c0ffee']]


async def test_a_container_the_daemon_did_not_remove_keeps_its_port_until_it_goes():
    """A refused rm -f: cleanup says so and keeps the port; the next call removes it, and a container gone counts."""
    server = _server()
    cli = FakeCli(
        rm=CliResult(
            1,
            '',
            'Error response from daemon: cannot remove container "/c0ffee": could not kill: '
            'tried to kill container, but did not receive an exit event',
        )
    )
    launch = await _launcher(cli, server=server, publish='true').start(_spec())

    with pytest.raises(DockerError, match='docker rm failed'):
        await launch.cleanup()
    server.release_port.assert_not_called()

    cli.responses['rm'] = CliResult(1, '', 'Error response from daemon: No such container: c0ffee')
    await launch.cleanup()
    server.release_port.assert_called_once_with(20009)
    await launch.cleanup()
    assert cli.commands().count('rm') == 2


async def test_a_container_the_daemon_is_already_removing_counts_as_removed():
    """--rm and rm -f meet as the task exits: "already in progress" gives the port back at once."""
    server = _server()
    cli = FakeCli(rm=CliResult(1, '', 'Error response from daemon: removal of container c0ffee is already in progress'))
    launch = await _launcher(cli, server=server, publish='true').start(_spec())

    await launch.cleanup()
    server.release_port.assert_called_once_with(20009)
    await launch.cleanup()
    assert cli.commands().count('rm') == 1


def _cancelled(args):
    """A docker rm -f whose caller was cancelled."""
    raise asyncio.CancelledError


def _no_docker(args):
    """A docker CLI that could not be run."""
    raise FileNotFoundError(2, 'No such file or directory', 'docker')


@pytest.mark.parametrize(
    'rm, raised, why',
    [
        (CliResult(1, '', 'Error response from daemon: could not kill'), DockerError, 'could not kill'),
        (_hung, DockerError, 'timed out after 60 s'),
        (_no_docker, OSError, 'No such file or directory'),
        (_cancelled, asyncio.CancelledError, 'its removal was cut short'),
    ],
    ids=['refused', 'timed out', 'no CLI', 'cancelled'],
)
async def test_a_container_that_was_not_removed_is_removed_by_a_later_pass(rm, raised, why, monkeypatch):
    """The run is over and its cleanup could not remove the container (#4352): the server's cleanup passes try again
    until it is gone, and only then, and once, the port goes back.
    """
    said = []
    monkeypatch.setattr(base, 'warning', said.append, raising=False)
    server = _server()
    cli = FakeCli(rm=rm)
    launcher = _launcher(cli, server=server, publish='true')
    launch = await launcher.start(_spec())
    with pytest.raises(raised):
        await launch.cleanup()
    assert len(said) == 1 and 'c0ffee' in said[0] and why in said[0]

    cli.responses['rm'] = CliResult(1, '', 'Error response from daemon: could not kill')
    await _cleanup_pass(launcher)
    assert cli.commands().count('rm') == 2
    server.release_port.assert_not_called()

    cli.responses['rm'] = CliResult(0, 'c0ffee\n', '')
    await _cleanup_pass(launcher)
    server.release_port.assert_called_once_with(20009)

    # Gone: no pass looks for it again, a late cleanup() finds nothing to do, and the port, another task's by now, stays
    await _cleanup_pass(launcher)
    await launch.cleanup()
    assert [call.args for call in cli.calls if call.args[0] == 'rm'] == [['rm', '-f', 'c0ffee']] * 3
    server.release_port.assert_called_once_with(20009)
    assert len(said) == 1


async def test_a_launch_says_when_its_container_is_gone_at_once_or_once_a_later_pass_removed_it(monkeypatch):
    """Who counts the container (a box's place) is told when it can no longer run, not when its removal was tried."""
    monkeypatch.setattr(base, 'warning', lambda text: None, raising=False)
    cli = FakeCli()
    launcher = _launcher(cli)
    removed = await launcher.start(_spec())
    await removed.cleanup()
    gone = []
    removed.when_removed(lambda: gone.append('removed'))
    assert gone == ['removed']

    cli.responses['rm'] = CliResult(1, '', 'Error response from daemon: could not kill')
    refused = await launcher.start(_spec())
    with pytest.raises(DockerError):
        await refused.cleanup()
    refused.when_removed(lambda: gone.append('refused'))
    await _cleanup_pass(launcher)
    assert gone == ['removed'] and len(launcher.leftovers) == 1
    cli.responses['rm'] = CliResult(0, 'c0ffee\n', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    assert gone == ['removed', 'refused'] and launcher.leftovers == []


@pytest.mark.parametrize('ending', ['cleanup', 'rollback'])
@pytest.mark.parametrize('publish, held', [('true', True), ('false', False)], ids=['with a port', 'without'])
async def test_past_the_cap_only_a_container_that_keeps_a_port_is_held(publish, held, ending, monkeypatch):
    """The list has a cap. A container with a published port is taken past it, or the port never comes back."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    monkeypatch.setattr(base, 'CONST_LEFTOVERS_HELD', 0)
    said = []
    monkeypatch.setattr(base, 'warning', said.append)
    server = _server()
    cli = FakeCli(rm=CliResult(1, '', 'Error response from daemon: could not kill'))
    launcher = _launcher(cli, server=server, publish=publish)
    if ending == 'cleanup':
        launch = await launcher.start(_spec())
        with pytest.raises(DockerError, match='could not kill'):
            await launch.cleanup()
    else:
        cli.states = ['created']
        with pytest.raises(DockerError, match='did not start'):
            await launcher.start(_spec())
    assert len(said) == 1 and ('keeps trying' in said[0]) is held

    cli.responses['rm'] = CliResult(0, 'c0ffee\n', '')
    await _cleanup_pass(launcher)
    assert cli.commands().count('rm') == 1 + held
    assert server.release_port.call_count == held


async def test_a_removal_still_in_progress_keeps_the_port():
    """After an rm -f that hung, "already in progress" is that same removal, still stuck: the container may hold its
    port, which goes back only when the daemon knows the container no more.
    """
    server = _server()
    cli = FakeCli(rm=_hung)
    launcher = _launcher(cli, server=server, publish='true')
    launch = await launcher.start(_spec())
    with pytest.raises(DockerError):
        await launch.cleanup()

    cli.responses['rm'] = CliResult(
        1, '', 'Error response from daemon: removal of container c0ffee is already in progress'
    )
    await _cleanup_pass(launcher)
    with pytest.raises(DockerError, match='already in progress'):
        await launch.cleanup()
    server.release_port.assert_not_called()
    cli.responses['rm'] = CliResult(1, '', 'Error response from daemon: No such container: c0ffee')
    await _cleanup_pass(launcher)
    server.release_port.assert_called_once_with(20009)


async def test_a_cleanup_while_a_pass_removes_the_container_gives_the_port_back_once():
    """A pass's rm -f is on its way when cleanup() is called again: both end with the container gone, one port back."""
    server = _server()
    cli = FakeCli(rm=_hung)
    launcher = _launcher(cli, server=server, publish='true')
    launch = await launcher.start(_spec())
    with pytest.raises(DockerError):
        await launch.cleanup()
    cli.responses['rm'] = CliResult(0, 'c0ffee\n', '')
    original, asked, answer = cli.run, asyncio.Event(), asyncio.Event()

    async def run(args, **kwargs):
        """The fake CLI, whose first rm -f answers only once the test lets it."""
        result = await original(args, **kwargs)
        if args[0] == 'rm' and not asked.is_set():
            asked.set()
            await answer.wait()
        return result

    cli.run = run
    await _cleanup_pass(launcher)
    assert asked.is_set()
    await launch.cleanup()
    server.release_port.assert_called_once_with(20009)
    answer.set()
    await _cleanup_pass(launcher)
    server.release_port.assert_called_once_with(20009)


async def test_a_second_cleanup_that_removes_the_container_ends_the_passes_too():
    """cleanup() is called again and removes the container: the port goes back there, and the next pass gives none."""
    server = _server()
    cli = FakeCli(rm=_hung)
    launcher = _launcher(cli, server=server, publish='true')
    launch = await launcher.start(_spec())
    with pytest.raises(DockerError):
        await launch.cleanup()
    cli.responses['rm'] = CliResult(0, 'c0ffee\n', '')
    await launch.cleanup()
    server.release_port.assert_called_once_with(20009)
    cli.responses['rm'] = CliResult(0, '', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    server.release_port.assert_called_once_with(20009)
    assert cli.commands().count('rm') == 3


async def test_metrics_come_from_docker_stats():
    """A task's CPU and memory come from docker stats, at most once a second."""
    launch = await _launcher().start(_spec())
    sampler = launch.metrics()['sampler']
    assert isinstance(sampler, DockerStatsSampler)
    assert sampler.min_interval >= 1.0


# ---------------------------------------------------------------------------
# rm -f on a failure at any step
# ---------------------------------------------------------------------------


async def test_a_create_that_fails_for_another_reason_says_so():
    """A network that is not found is no missing image: the daemon's own message comes up."""
    cli = FakeCli(create=CliResult(1, '', 'Error response from daemon: network tasks not found'))
    with pytest.raises(DockerError, match='network tasks not found'):
        await _launcher(cli).start(_spec())


@pytest.mark.full
async def test_a_cancelled_command_is_killed_and_reaped(monkeypatch):
    """A command cancelled while it runs is killed and reaped: it does not go on alone."""
    started = []
    real_exec = asyncio.create_subprocess_exec

    async def keep(*args, **kwargs):
        """Start the process, and keep it to look at."""
        process = await real_exec(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(dk.asyncio, 'create_subprocess_exec', keep)
    run = asyncio.ensure_future(dk.DockerCli(sys.executable).run(['-c', 'import time; time.sleep(60)'], timeout=None))
    while not started and not run.done():
        await asyncio.sleep(0.05)
    assert started, run.exception()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 5)
    assert started[0].returncode is not None


@pytest.mark.parametrize(
    ('image', 'fix'),
    [
        ('rocketride/node:3.4.0', 'run ./builder container:build'),
        ('rocketride/nodebox:3.4.0', 'run ./builder container:build-box'),
        # container:build makes only the default image
        ('registry.example/team/node:dev', 'pull or load it'),
    ],
)
async def test_missing_image_says_how_to_get_it_and_never_pulls(monkeypatch, image, fix):
    """A missing image says how to get it; nothing is pulled, and the port goes back."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    cli = FakeCli(create=CliResult(1, '', f'Error response from daemon: No such image: {image}'))
    server = _server()
    with pytest.raises(DockerError) as raised:
        await _launcher(cli, server=server, publish='true', image=image).start(_spec())
    assert str(raised.value) == f'Image {image} not found; {fix} (the runtime never pulls while a task starts)'
    assert 'rm' not in cli.commands()[2:]
    server.release_port.assert_called_once_with(20009)


@pytest.mark.parametrize('rm', [_hung, CliResult(1, '', 'Error response from daemon: removal failed')])
@pytest.mark.parametrize('failing', ['cp', 'start'])
async def test_a_rollback_that_fails_gives_the_port_back_only_before_docker_start(rm, failing, monkeypatch):
    """The rollback's rm -f hangs or is refused: it is logged, and the start's own failure is raised.

    Its port goes back only if docker start never ran: a container that started may hold it, as in cleanup(). The
    server's cleanup passes remove the container later, and a port still held goes back with it, once (#4352).
    """
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    logged = []
    monkeypatch.setattr(base, 'warning', logged.append, raising=False)
    server = _server()
    cli = FakeCli(rm=rm)
    if failing == 'cp':
        cli.responses['cp'] = CliResult(1, '', 'cp refused')
    else:
        cli.states = ['created']
    launcher = _launcher(cli, server=server, publish='true')
    with pytest.raises(DockerError, match='cp refused' if failing == 'cp' else 'did not start'):
        await launcher.start(_spec())
    if failing == 'cp':
        server.release_port.assert_called_once_with(20009)
    else:
        server.release_port.assert_not_called()
    assert len(logged) == 1 and 'c0ffee' in logged[0] and ('timed out' in logged[0] or 'removal failed' in logged[0])

    # The rollback's own removal, still stuck: the container is not gone yet
    given_back = server.release_port.call_count
    cli.responses['rm'] = CliResult(
        1, '', 'Error response from daemon: removal of container c0ffee is already in progress'
    )
    await _cleanup_pass(launcher)
    assert server.release_port.call_count == given_back
    cli.responses['rm'] = CliResult(0, 'c0ffee\n', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    assert [call.args for call in cli.calls if call.args[0] == 'rm'] == [['rm', '-f', 'c0ffee']] * 3
    server.release_port.assert_called_once_with(20009)


@pytest.mark.parametrize('failing', ['cp', 'start'])
async def test_a_stop_while_a_failed_start_rolls_back_lets_the_rollback_finish(failing, monkeypatch):
    """The start failed, and a stop's one cancel comes while its rollback removes the container (#3503).

    The removal and the port's return run to their end, and the start's own failure is raised: cut short, the container
    and its port would stay with no launch to give them back.
    """
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    server = _server()
    cli = FakeCli()
    if failing == 'cp':
        cli.responses['cp'] = CliResult(1, '', 'cp refused')
    else:
        cli.states = ['created']
    removal = _HeldCommand(cli, lambda args: args[0] == 'rm')
    start = _launcher(cli, server=server, publish='true').start(_spec())
    await _stop_while_rolling_back(start, removal, DockerError, 'cp refused' if failing == 'cp' else 'did not start')
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']
    server.release_port.assert_called_once_with(20009)


async def test_a_task_that_exits_before_its_address_says_so(monkeypatch):
    """IP mode, and the task is gone before the daemon gave it an address: the error names its exit code."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    logged = []
    monkeypatch.setattr(dk, 'debug', logged.append)

    class Crashed(FakeProcess):
        """A task that wrote its crash and exited with 3."""

        async def communicate(self, input=None):
            """What it wrote on stderr before it went."""
            return b'', b'Traceback: boom'

    async def gone(args):
        """The attached CLI of a task that has already exited."""
        return Crashed(returncode=3)

    cli = FakeCli()
    cli.networks = json.dumps({'bridge': {'IPAddress': ''}})
    cli.attach = gone
    with pytest.raises(DockerError, match=r'exited \(code 3\) before its address was read'):
        await _launcher(cli).start(_spec())
    assert any('Traceback: boom' in line for line in logged)


@pytest.mark.parametrize('cut', [False, True], ids=['whole', 'cut'])
async def test_what_a_task_wrote_before_its_start_was_undone_is_logged_masked(monkeypatch, cut):
    """The rollback logs the task's stderr through the spec's mask, whole, and only then its last 4000 characters."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    logged = []
    monkeypatch.setattr(dk, 'debug', logged.append)
    said = _cut_through_the_secret() if cut else f'Traceback: boom {TASK_SECRET}'

    class Crashed(FakeProcess):
        """A task that wrote a held value and exited with 3."""

        async def communicate(self, input=None):
            """What it wrote on stderr before it went."""
            return b'', said.encode()

    async def gone(args):
        """The attached CLI of a task that has already exited."""
        return Crashed(returncode=3)

    cli = FakeCli()
    cli.networks = json.dumps({'bridge': {'IPAddress': ''}})
    cli.attach = gone
    with pytest.raises(DockerError, match=r'exited \(code 3\) before its address was read'):
        await _launcher(cli).start(_spec(scrub=_masked))
    assert not [line for line in logged if TASK_SECRET[-10:] in line]
    assert f'[docker] task proj.src wrote before its start was undone: {_masked(said)[-4000:]}' in logged


async def test_a_start_that_fails_after_attach_kills_and_reaps_the_cli(monkeypatch):
    """No IP ever comes: the attached docker start goes with the container, killed and waited for."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    cli = FakeCli()
    cli.networks = json.dumps({'bridge': {'IPAddress': ''}})
    attached = []
    original_attach = cli.attach

    async def keep(args):
        """Attach, and keep the process to look at."""
        process = await original_attach(args)
        attached.append(process)
        return process

    cli.attach = keep
    with pytest.raises(DockerError, match='no IPv4 address'):
        await _launcher(cli).start(_spec())
    ((process),) = attached
    assert process.killed and process.returncode == -9
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']


@pytest.mark.parametrize('failing', ['cp', 'attach', 'inspect'])
async def test_a_failure_after_create_removes_the_container(failing, monkeypatch):
    """Whichever step fails after create, the container is removed with rm -f."""
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    cli = FakeCli()
    if failing == 'cp':
        cli.responses['cp'] = CliResult(1, '', 'cp refused')
    elif failing == 'attach':
        cli.attach_error = OSError('no docker binary')
    else:
        cli.networks = json.dumps({'bridge': {'IPAddress': ''}})
    with pytest.raises((DockerError, OSError)):
        await _launcher(cli).start(_spec())
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']


async def test_a_stop_while_the_container_starts_cancels_the_start_and_removes_it(monkeypatch):
    """A daemon slow to take the task file: the stop does not wait out the CLI's timeout for each step (#3503)."""
    cli = FakeCli()
    reached = asyncio.Event()
    original = cli.run

    async def run(args, *, stdin=None, env=None, check=True, timeout=dk.CONST_CLI_TIMEOUT):
        """The fake CLI, with the copy of the task file into the container never coming back."""
        result = await original(args, stdin=stdin, env=env, check=check, timeout=timeout)
        if args[0] == 'cp':
            reached.set()
            await asyncio.Event().wait()
        return result

    cli.run = run
    await _stop_while_starting(_launcher(cli), reached, monkeypatch)
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']


@pytest.mark.parametrize(
    'at, fields',
    [('cp', {}), ('start', {'mayHaveRun': True}), ('State', {'mayHaveRun': True}), ('Networks', {'mayHaveRun': True})],
    ids=['the task file is copied', 'docker start runs', 'its state is read', 'its address is read'],
)
async def test_a_start_the_server_cut_says_whether_the_container_was_started(at, fields, monkeypatch):
    """From docker start on the container works, while the start still waits for its state and address (#4532)."""
    cli = FakeCli()
    reached = asyncio.Event()

    def held(command):
        """The fake CLI's method, never coming back from the step under test."""

        async def run(args, **kwargs):
            if args[0] == at or (args[0] == 'inspect' and at in ' '.join(args)):
                reached.set()
                await asyncio.Event().wait()
            return await command(args, **kwargs)

        return run

    cli.run, cli.attach = held(cli.run), held(cli.attach)
    assert await _fields_of_a_start_the_server_cut(_launcher(cli), reached, monkeypatch) == fields


@pytest.mark.parametrize(
    'none',
    [
        # Measured with docker 29.8: an rm -f of no container ends with 0 and says nothing, as from docker 20.10
        pytest.param(lambda name: CliResult(0, '', ''), id='docker 20.10 and later'),
        pytest.param(
            lambda name: CliResult(1, '', f'Error response from daemon: No such container: {name}'), id='older docker'
        ),
    ],
)
@pytest.mark.parametrize('when', ['before the timeout', 'after the first removal', 'never'])
async def test_a_create_timed_out_removes_the_container_the_daemon_made(when, none, monkeypatch):
    """The CLI's timeout cut docker create short and no id came back, while the daemon made the container all the same:
    before the rollback's first removal, after it, or not at all (#3503).

    The rollback removes it by the name it was created under, and looks for it again for one more CLI timeout: that
    window ends the wait when none comes.
    """
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_POLL', 0.01)
    if when == 'never':
        monkeypatch.setattr(dk, 'CONST_LATE_CREATE_WINDOW', 0.1)
    cli = FakeCli()
    daemon = _MadeLate(
        cli,
        created=lambda args, stdin: args[args.index('--name') + 1] if args[0] == 'create' else None,
        removed=lambda args: args[2:] if args[0] == 'rm' else [],
        timeout=DockerError('docker create timed out after 60 s'),
        when=when,
        # rm -f names the container it removed
        answer=lambda names, found: CliResult(0, f'{found[0]}\n', '') if found else none(names[0]),
    )
    server = _server()
    with pytest.raises(DockerError, match='timed out'):
        await _launcher(cli, server=server, publish='true').start(_spec())
    assert not await daemon.left(), 'the container the daemon made is left'
    create = cli.call('create').args
    removals = [call for call in cli.calls if call.args[0] == 'rm']
    assert all(removal.args == ['rm', '-f', create[create.index('--name') + 1]] for removal in removals)
    assert (len(removals) == 1) if when == 'before the timeout' else (len(removals) > 1)
    if when == 'never':
        # About 11 looks 0.01 s apart in 0.1 s, with no pause thousands; each given what is left of the window
        assert len(removals) <= 20
        assert all(removal.timeout <= 0.1 for removal in removals)
    server.release_port.assert_called_once_with(20009)


async def test_a_stop_during_create_removes_the_container_the_daemon_makes_after_it(monkeypatch):
    """A stop while docker create runs: the daemon makes the container even when its CLI is killed, and an rm -f by
    name right after the kill finds nothing yet (measured on Linux, #3503). The start waits for the create's answer,
    then removes the container by the id it gave.
    """
    cli = FakeCli()
    daemon = _MadeLate(
        cli,
        # The fake daemon's container, by the id its create answers
        created=lambda args, stdin: 'c0ffee' if args[0] == 'create' else None,
        removed=lambda args: args[2:] if args[0] == 'rm' else [],
    )
    server = _server()
    await _stop_while_starting(_launcher(cli, server=server, publish='true'), daemon.reached, monkeypatch)
    assert not await daemon.left(), 'the container the daemon made after the stop is left'
    assert cli.calls[-1].args == ['rm', '-f', 'c0ffee']
    server.release_port.assert_called_once_with(20009)


async def test_a_create_the_daemon_refuses_leaves_nothing_to_remove():
    """The daemon answered no: there is no container, and no rm -f follows."""
    cli = FakeCli(create=CliResult(1, '', 'Error response from daemon: network tasks not found'))
    with pytest.raises(DockerError, match=r'docker create failed \(exit 1\): .*network tasks not found'):
        await _launcher(cli).start(_spec())
    assert cli.commands()[-1] == 'create'


PRUNE = ['container', 'prune', '--force', '--filter', 'label=rocketride.task', '--filter', 'until=600s']


async def test_the_cleanup_passes_remove_abandoned_containers(monkeypatch):
    """A container the daemon made once nobody looked for it any more (#4518) is removed by a later pass, whichever
    instance it is labelled with: asked of the daemon by the task label and by its age, never by the instance.
    """
    said = []
    monkeypatch.setattr(dk, 'debug', said.append)
    ids = ['a' * 64, 'b' * 64]
    cli = FakeCli(container=CliResult(0, f'Deleted Containers:\n{ids[0]}\n{ids[1]}\n\nTotal reclaimed space: 0B\n', ''))
    launcher = _launcher(cli)
    # Not before the daemon is known to be one tasks run on
    await _cleanup_pass(launcher)
    assert cli.calls == []
    await launcher.prepare()
    await _cleanup_pass(launcher)
    assert cli.calls[-1].args == PRUNE
    assert [line for line in said if 'removed 2 abandoned task container(s) that did not run' in line]
    # Once in five minutes, not at every pass
    await _cleanup_pass(launcher)
    assert cli.commands().count('container') == 1


@pytest.mark.parametrize(
    'refusal, warned',
    [('a prune operation is already running', 0), ('permission denied', 1)],
    ids=['another engine sweeps', 'refused'],
)
async def test_a_prune_that_runs_already_is_no_failed_sweep(refusal, warned, monkeypatch):
    """The daemon does one prune at a time, so two engines that sweep together meet: that is no failure to tell."""
    said = []
    monkeypatch.setattr(base, 'warning', said.append)
    launcher = _launcher(FakeCli(container=CliResult(1, '', f'Error response from daemon: {refusal}\n')))
    await launcher.prepare()
    await _cleanup_pass(launcher)
    assert len(said) == warned
    assert all(refusal in line for line in said)


async def test_a_remote_daemon_is_never_pruned():
    """prepare() refuses a daemon on another host: the passes that follow remove nothing there."""
    cli = FakeCli(context=CliResult(0, 'tcp://10.0.0.5:2376\n', ''))
    launcher = _launcher(cli)
    with pytest.raises(DockerError, match='another host'):
        await launcher.prepare()
    await _cleanup_pass(launcher)
    assert 'container' not in cli.commands()


async def test_an_abandoned_container_is_older_than_any_start(monkeypatch):
    """A container that a start still works on must be younger than what the sweep takes: from its create on, a start
    may take as long as all its commands and waits together, each to its own timeout. The sweep waits twice that.
    """
    waits = []

    async def wait_for(work, timeout, real=asyncio.wait_for):
        """Asyncio's own, and how long it was to wait."""
        waits.append(timeout)
        return await real(work, timeout)

    cli = FakeCli()
    launcher = _launcher(cli)
    await launcher.prepare()
    cli.calls.clear()
    monkeypatch.setattr(dk.asyncio, 'wait_for', wait_for)
    await launcher.start(_spec())
    commands = [call.args[0] for call in cli.calls]
    before = [call.timeout for call in cli.calls if call.args[0] != 'inspect']
    # The looks (inspect) are made inside the two waits: for the container to run, and for its address
    assert commands[:2] == ['create', 'cp'] and set(commands[2:]) == {'inspect'} and len(waits) == 2
    assert dk.CONST_ABANDONED_AFTER >= 2 * sum(before + waits)


async def test_the_late_look_logs_its_failed_tries_once(monkeypatch):
    """A look that fails every time (the daemon gone) is tried until the window ends, each try given what is left of
    it, and logged once at the end, not once a try. Nobody knows then whether the container is there: the leftovers go
    on trying, each time as long as any command.
    """
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_POLL', 0.01)
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_WINDOW', 0.1)
    logged, said, given = [], [], []
    monkeypatch.setattr(dk, 'debug', logged.append)
    monkeypatch.setattr(base, 'warning', said.append)
    leftovers = base.Leftovers()

    async def failing(timeout, again):
        given.append((timeout, again))
        raise DockerError('docker rm failed (exit 1): daemon gone')

    assert not await dk.remove_made_late('[docker] container rr-x', failing, leftovers)
    assert len(given) > 1 and all(timeout <= 0.1 for timeout, _ in given)
    assert [again for _, again in given] == [False] + [True] * (len(given) - 1)
    assert logged == [
        f'[docker] container rr-x: {len(given)} looks for it after its create timed out failed, the last: '
        'docker rm failed (exit 1): daemon gone'
    ]
    assert len(said) == 1 and 'container rr-x was not removed (docker rm failed (exit 1): daemon gone)' in said[0]
    given.clear()
    leftovers.look()
    await leftovers._pass
    assert given == [(dk.CONST_CLI_TIMEOUT, True)]


async def test_a_late_look_that_ends_with_an_answer_holds_nothing(monkeypatch):
    """The daemon failed at first and then said that there is no such container: nothing is left to try again."""
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_POLL', 0.01)
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_WINDOW', 0.1)
    said, tries = [], []
    monkeypatch.setattr(base, 'warning', said.append)
    leftovers = base.Leftovers()

    async def look(timeout, again):
        tries.append(timeout)
        if len(tries) == 1:
            raise DockerError('docker rm failed (exit 1): daemon gone')
        return False

    assert not await dk.remove_made_late('[docker] container rr-x', look, leftovers)
    assert len(tries) > 1 and said == [] and leftovers._held == {}


@pytest.mark.parametrize(
    'refused',
    [
        pytest.param('could not kill', id='the first look is refused'),
        pytest.param(None, id='the first look finds the removal under way'),
    ],
)
async def test_a_late_look_takes_a_removal_that_is_stuck_for_none(refused, monkeypatch):
    """An rm -f that comes after a refused one and meets "already in progress" has removed nothing yet: the look goes
    on to the end of its window, and the leftovers try until the daemon says that the container is gone. The first
    rm -f that meets it leaves the container to the removal under way, as everywhere else.
    """
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_POLL', 0.01)
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_WINDOW', 0.05)
    monkeypatch.setattr(base, 'warning', lambda text: None)
    stuck = CliResult(1, '', 'Error response from daemon: removal of container rr-x is already in progress')
    answers = [CliResult(1, '', f'Error response from daemon: {refused}')] if refused else []

    def timed_out(args):
        raise DockerError('docker create timed out after 60 s')

    cli = FakeCli(create=timed_out, rm=lambda args: answers.pop(0) if answers else stuck)
    launcher = _launcher(cli)
    with pytest.raises(DockerError, match='timed out'):
        await launcher.start(_spec())
    held = launcher._leftovers._held
    if not refused:
        assert cli.commands().count('rm') == 1 and held == {}
        return
    assert cli.commands().count('rm') > 2 and len(held) == 1

    async def a_pass():
        launcher._leftovers.look()
        await launcher._leftovers._pass

    await a_pass()
    assert len(held) == 1, 'let go of while its removal is stuck'
    answers.append(CliResult(1, '', 'Error response from daemon: No such container: rr-x'))
    await a_pass()
    assert held == {}


# Clock readings at which (t + 0.1) - t rounds above 0.1
@pytest.mark.parametrize('now', [1000.0, 8192.0])
async def test_a_look_is_given_no_more_than_the_window_when_the_clock_has_not_moved(now, monkeypatch):
    """With Python 3.12 the Windows loop clock ticks about every 15.6 ms, so the first look can read the very time the
    deadline was set at, and deadline - now then rounds above the window at some readings (#4558).
    """
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_POLL', 0.01)
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_WINDOW', 0.1)
    clock = SimpleNamespace(time=lambda: now)
    given = []

    async def look(timeout, again):
        given.append(timeout)
        # The look took longer than the window
        clock.time = lambda: now + 1.0
        return False

    # The runtime module's own view of asyncio, then its loop: patched in this order, the real asyncio is never touched
    patch_module_sleep(monkeypatch, dk, instantly())
    monkeypatch.setattr(dk.asyncio, 'get_running_loop', lambda: clock)
    assert not await dk.remove_made_late('[docker] container rr-x', look, base.Leftovers())
    assert given == [0.1]


async def test_a_create_whose_cli_does_not_start_leaves_nothing_to_remove(monkeypatch):
    """The docker CLI could not be run: no create reached the daemon, so the rollback looks for no container."""
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_POLL', 0.01)
    monkeypatch.setattr(dk, 'CONST_LATE_CREATE_WINDOW', 0.1)

    def missing(args):
        raise FileNotFoundError(2, 'No such file or directory', 'docker')

    cli = FakeCli(create=missing)
    server = _server()
    with pytest.raises(FileNotFoundError):
        await _launcher(cli, server=server, publish='true').start(_spec())
    assert cli.commands()[-1] == 'create'
    server.release_port.assert_called_once_with(20009)


def test_each_container_gets_a_name_of_its_own_from_its_task():
    """Known before docker create runs, a name a container can take, and new for each run of a task."""
    first, second = dk.container_name('proj 1/src:a'), dk.container_name('proj 1/src:a')
    assert first != second
    assert re.fullmatch(r'rr-proj-1-src-a-[0-9a-f]{12}', first)
    assert re.fullmatch(r'rr-task-[0-9a-f]{12}', dk.container_name('/:/'))
    assert re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]+', dk.container_name('x' * 300))


# ---------------------------------------------------------------------------
# The directories named in docker.mounts (the test mocks)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'path',
    [
        '/home/me/rr/nodes/test/mocks',
        # A Windows engine's path; elsewhere its ':' is refused (test_a_mount_whose_path_has_a_colon_stops_the_task)
        pytest.param('E:\\rr\\nodes\\test\\mocks', marks=pytest.mark.skipif(os.name != 'nt', reason='Windows path')),
    ],
)
async def test_a_variable_named_in_mounts_is_mounted_and_points_at_the_mount(monkeypatch, path):
    """The same on Linux and Windows: a Windows path is no path in a Linux container."""
    # As mounted_directories reads it: from Python 3.13 a POSIX path is not absolute on Windows
    expected = path if os.path.isabs(path) else os.path.abspath(path)
    monkeypatch.setattr(dk.os.path, 'isdir', lambda p: p == expected)
    spec = _spec()
    spec.env['RR_MOCK'] = path
    cli = FakeCli()
    await _launcher(cli, mounts='RR_MOCK').start(spec)
    create = cli.call('create')
    assert create.args[create.args.index('-v') + 1] == f'{expected}:/opt/mounts/RR_MOCK:ro'
    assert create.env['RR_MOCK'] == '/opt/mounts/RR_MOCK'


async def test_a_variable_not_named_in_mounts_is_not_mounted(tmp_path):
    """A variable outside docker.mounts is not mounted, and unmounted RR_MOCK does not leak its host path."""
    spec = _spec()
    spec.env['RR_MOCK'] = str(tmp_path)
    cli = FakeCli()
    await _launcher(cli).start(spec)
    assert '-v' not in cli.call('create').args
    assert 'RR_MOCK' not in cli.call('create').env


async def test_a_mount_whose_directory_is_missing_stops_the_task(tmp_path):
    """The host path would reach the task unchanged: the start fails before create, naming the variable."""
    spec = _spec()
    spec.env['RR_MOCK'] = str(tmp_path / 'missing')
    cli = FakeCli()
    with pytest.raises(DockerError, match='RR_MOCK is mounted'):
        await _launcher(cli, mounts='RR_MOCK').start(spec)
    assert 'create' not in cli.commands()


@pytest.mark.parametrize(
    'name',
    ['HOME', 'PATH', 'DOCKER_CONFIG', 'USERPROFILE', 'EASYOCR_MODULE_PATH', 'hf_home', 'docker_config'],
)
async def test_a_mount_cannot_name_a_variable_of_the_engine_host(name):
    """The docker CLI keeps its own value of these, which the task would get instead of the mount.

    EASYOCR_MODULE_PATH is no CLI name: it is refused as host-only, a path the image does not have.

    Every one of them is refused from the NAME as configured, before the variable is looked up: five of
    the seven are not in this spec's environment at all (DOCKER_CONFIG, USERPROFILE,
    EASYOCR_MODULE_PATH, hf_home and docker_config), and an unset one is refused just the same. That
    ordering is why a lower-case spelling is refused on every platform, Windows included, where it
    used to be skipped in silence.

    The last one is the same variable as the third, written the way a ``.env`` file often writes it
    (and it is a VARIABLE name, not this module's ``docker_config()`` config builder). A docker
    config directory holds registry credentials, which is why naming it here is refused at all, and
    a refusal that one spelling walks around is no refusal.
    """
    cli = FakeCli()
    with pytest.raises(DockerError, match=f'{name} cannot be mounted'):
        await _launcher(cli, mounts=f'RR_MOCK,{name}').start(_spec())
    assert 'create' not in cli.commands()


@pytest.mark.skipif(os.name == 'nt', reason='no ":" in a Windows file name')
async def test_a_mount_whose_path_has_a_colon_stops_the_task(monkeypatch):
    """Docker -v would split the path: the start fails before create, naming the variable."""
    monkeypatch.setattr(dk.os.path, 'isdir', lambda p: True)
    spec = _spec()
    spec.env['RR_MOCK'] = '/srv/mo:cks'
    cli = FakeCli()
    with pytest.raises(DockerError, match='RR_MOCK is mounted.*has a ":"'):
        await _launcher(cli, mounts='RR_MOCK').start(spec)
    assert 'create' not in cli.commands()


async def test_a_relative_mount_path_goes_in_absolute(monkeypatch, tmp_path):
    """Docker -v reads a bare name as a named volume: a path relative to the engine's directory goes in absolute."""
    (tmp_path / 'mocks').mkdir()
    monkeypatch.chdir(tmp_path)
    spec = _spec()
    spec.env['RR_MOCK'] = 'mocks'
    cli = FakeCli()
    await _launcher(cli, mounts='RR_MOCK').start(spec)
    create = cli.call('create')
    assert create.args[create.args.index('-v') + 1] == f'{os.path.abspath("mocks")}:/opt/mounts/RR_MOCK:ro'


async def test_a_mount_whose_variable_is_unset_is_skipped():
    """Nothing to mount, nothing to point at: the task starts without it."""
    cli = FakeCli()
    await _launcher(cli, mounts='RR_MOCK').start(_spec())
    assert '-v' not in cli.call('create').args


# ---------------------------------------------------------------------------
# The launch line
# ---------------------------------------------------------------------------


async def test_the_launch_line_goes_to_the_attached_stdin_once_after_the_container_started(monkeypatch):
    """Written once start has returned, by a task of its own, and drained; stdin stays open for --autoterm.

    Before: docker said nothing of the line, so every launch with one (any env value) was refused.
    """
    monkeypatch.setattr(dk.asyncio, 'sleep', lambda _s, real=asyncio.sleep: real(0))
    cli = FakeCli()
    # The first look finds the container only created: the start gives the loop a turn before it runs
    cli.states = ['created', 'running']
    line = LaunchLine(egress=dict(EGRESS)).encode()
    launch = await _launcher(cli).start(_spec(launch_line=line))
    try:
        assert cli.attached == [['start', '-a', '-i', 'c0ffee']]
        assert cli.stdin.written == []
        await asyncio.wait_for(launch._delivery, timeout=5)
        assert cli.stdin.written == [line] and cli.stdin.drained == 1
        assert not cli.stdin.closed
        assert CONST_LAUNCH_LINE_FLAG in cli.call('create').args
    finally:
        await launch.cleanup()


async def test_a_launch_line_over_its_cap_is_refused_before_any_docker_command():
    """The runtime's own check, as spawn's: no container and no port, so nothing to give back."""
    cli = FakeCli()
    server = _server()
    over = LaunchLine(egress={**EGRESS, 'token': 'q' * (CONST_LAUNCH_LINE_MAX_BYTES + 1)}).encode()

    with pytest.raises(RuntimeError, match=f'over its cap of {CONST_LAUNCH_LINE_MAX_BYTES}$'):
        await _launcher(cli, server=server, publish='true').start(_spec(launch_line=over))

    assert cli.calls == [] and cli.attached == []
    server.assign_port.assert_not_called()


async def test_the_launch_line_reaches_the_attached_stdin_and_nothing_else(monkeypatch):
    """No byte of it on a docker command line, in what goes in by cp, in the CLI's environment, in a log line or on the launch."""
    said = []
    monkeypatch.setattr(dk, 'debug', said.append)
    monkeypatch.setattr(spawn, 'debug', said.append)
    cli = FakeCli()
    line = LaunchLine(egress=dict(EGRESS)).encode()
    launch = await _launcher(cli, publish='true').start(_spec(launch_line=line))
    try:
        await asyncio.wait_for(launch._delivery, timeout=5)
        kept = repr(vars(launch))
    finally:
        await launch.cleanup()

    assert cli.stdin.written == [line]
    commands = json.dumps([[call.args for call in cli.calls], cli.attached, [call.env for call in cli.calls]])
    copied = b''.join(call.stdin for call in cli.calls if call.stdin)
    # The capture works: prepare logs the daemon it found
    assert said
    assert _secrets_in(commands.encode('utf-8') + copied + '\n'.join(said + [kept]).encode('utf-8')) == []


async def test_a_container_the_daemon_did_not_remove_is_kept_count_of_and_removed_later():
    """The task has ended for the server, but its container still runs: it is noted until a later try removes it."""
    launcher = _launcher(cli := FakeCli())
    launch = await launcher.start(_spec())
    cli.responses['rm'] = CliResult(1, '', 'Cannot connect to the Docker daemon')
    with pytest.raises(DockerError):
        await launch.cleanup()
    for left in (1, 0):
        await _cleanup_pass(launcher)
        assert len(launcher.leftovers) == left
        cli.responses['rm'] = CliResult(0, 'c0ffee\n', '')


async def test_cleanup_stops_a_launch_line_write_the_engine_never_took():
    """The container goes before its engine read the line: the waiting write is cancelled, nothing is raised."""
    cli = FakeCli()
    gate = asyncio.Event()
    cli.stdin = _Stdin(gate=gate)
    launch = await _launcher(cli).start(_spec(launch_line=LaunchLine(egress=dict(EGRESS)).encode()))
    delivery = launch._delivery
    try:
        await asyncio.sleep(0)
        assert cli.stdin.written and not delivery.done()
        await launch.cleanup()
        await asyncio.wait({delivery}, timeout=5)
        assert delivery.cancelled()
    finally:
        gate.set()


async def test_an_engine_that_ends_before_reading_the_launch_line_is_logged_by_the_error_type_only(monkeypatch):
    """The failed write is logged with its type, never the line; nothing is raised into the event loop."""
    said = []
    monkeypatch.setattr(spawn, 'debug', said.append)
    cli = FakeCli()
    cli.stdin = _Stdin(fail=BrokenPipeError(32, 'Broken pipe'))
    launch = await _launcher(cli).start(_spec(launch_line=LaunchLine(egress=dict(EGRESS)).encode()))
    try:
        await asyncio.wait_for(launch._delivery, timeout=5)
        assert said == ['The launch line was not delivered to the engine: BrokenPipeError']
    finally:
        await launch.cleanup()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'address, expected',
    [
        ('127.0.0.1:5590', 'host.docker.internal:5590'),
        ('127.0.0.2:5590', 'host.docker.internal:5590'),
        ('localhost:5590', 'host.docker.internal:5590'),
        ('[::1]:5590', 'host.docker.internal:5590'),
        ('ws://localhost:5590/models', 'ws://host.docker.internal:5590/models'),
        ('postgresql://u:p@127.0.0.1:5432/db?x=1', 'postgresql://u:p@host.docker.internal:5432/db?x=1'),
        ('5590', '5590'),
        ('model.rocketride.dev:443', 'model.rocketride.dev:443'),
        ('postgresql://u:p@10.0.0.4:5432/db', 'postgresql://u:p@10.0.0.4:5432/db'),
        ('WSS://model.rocketride.dev:443', 'WSS://model.rocketride.dev:443'),
        ('PostgreSQL://u:p@10.0.0.4:5432/db?sslmode=require', 'PostgreSQL://u:p@10.0.0.4:5432/db?sslmode=require'),
        ('postgresql://db.internal/app?', 'postgresql://db.internal/app?'),
        ('postgresql:///db?host=10.0.0.4', 'postgresql:///db?host=10.0.0.4'),
        # A host list stays as it is, whatever form its first host has; a ',' in a password is no list
        ('postgresql://u@[::1]:5432,db.internal:5432/app', 'postgresql://u@[::1]:5432,db.internal:5432/app'),
        ('postgresql://u@127.0.0.1:5432,db.internal:5432/app', 'postgresql://u@127.0.0.1:5432,db.internal:5432/app'),
        ('postgresql://u:p,w@127.0.0.1:5432/db', 'postgresql://u:p,w@host.docker.internal:5432/db'),
        # Every spelling a task's C library dials as its own machine (#3508): a trailing dot, the names under
        # localhost, 127/8 as inet_aton reads it, the unspecified addresses, IPv4 written as IPv6
        ('localhost.:5590', 'host.docker.internal:5590'),
        ('LocalHost.:5590', 'host.docker.internal:5590'),
        ('ws://localhost.:5590/models', 'ws://host.docker.internal:5590/models'),
        ('models.localhost:5590', 'host.docker.internal:5590'),
        ('127.1:5590', 'host.docker.internal:5590'),
        ('127.0.1:5590', 'host.docker.internal:5590'),
        ('0x7f000001:5590', 'host.docker.internal:5590'),
        ('0X7F.1:5590', 'host.docker.internal:5590'),
        ('0177.0.0.1:5590', 'host.docker.internal:5590'),
        ('2130706433:5590', 'host.docker.internal:5590'),
        ('0.0.0.0:5590', 'host.docker.internal:5590'),
        ('0:5590', 'host.docker.internal:5590'),
        ('ws://0.0.0.0:5590/models', 'ws://host.docker.internal:5590/models'),
        ('[::]:5590', 'host.docker.internal:5590'),
        ('[::ffff:127.0.0.1]:5590', 'host.docker.internal:5590'),
        ('[::ffff:7f00:2]:5590', 'host.docker.internal:5590'),
        ('[::ffff:0.0.0.0]:5590', 'host.docker.internal:5590'),
        ('ws://[::ffff:127.0.0.1]:5590/models', 'ws://host.docker.internal:5590/models'),
        # ...and nothing that only looks like one
        ('localhost.example.com:5590', 'localhost.example.com:5590'),
        ('localhost..:5590', 'localhost..:5590'),
        ('mylocalhost:5590', 'mylocalhost:5590'),
        ('128.1:5590', '128.1:5590'),
        ('0127.0.0.1:5590', '0127.0.0.1:5590'),
        ('127.0.0.256:5590', '127.0.0.256:5590'),
        ('cafe:5590', 'cafe:5590'),
        ('[::127.0.0.1]:5590', '[::127.0.0.1]:5590'),
        ('[::ffff:10.0.0.4]:5590', '[::ffff:10.0.0.4]:5590'),
    ],
)
def test_rewrite_loopback(address, expected):
    """Loopback hosts move to the host gateway, in every address form; any other address comes back as it was."""
    assert rewrite_loopback(address) == expected


@pytest.mark.parametrize(
    'text, expected',
    [('0B', 0), ('512KiB', 512 * 1024), ('12.5MiB', int(12.5 * 1024**2)), ('2GiB', 2 * 1024**3), ('3MB', 3_000_000)],
)
def test_parse_size(text, expected):
    """Sizes from docker stats, in decimal and binary units, as bytes."""
    assert parse_size(text) == expected


def test_parse_size_and_percent_reject_junk():
    """Text that is not a size or a percentage reads as None."""
    assert parse_size('lots') is None
    assert parse_percent('--') is None
    assert parse_percent('12.34%') == pytest.approx(12.34)


@pytest.mark.parametrize(
    'name',
    [
        'PATH',
        'HOME',
        'UV_CACHE_DIR',
        'UV_NO_CACHE',
        'XDG_RUNTIME_DIR',
        'SSL_CERT_FILE',
        'HF_HUB_CACHE',
        'TRANSFORMERS_CACHE',
        'TORCH_HOME',
        'HOMEDRIVE',
        'HOMEPATH',
        'APPDATA',
        'LOCALAPPDATA',
        'EASYOCR_MODULE_PATH',
        'MODULE_PATH',
        'DOCTR_CACHE_DIR',
        'PIP_CACHE_DIR',
        # Windows system and shared folders
        'PROGRAMDATA',
        'PROGRAMFILES',
        'PROGRAMFILES(X86)',
        'PROGRAMW6432',
        'COMMONPROGRAMFILES',
        'COMMONPROGRAMFILES(X86)',
        'COMMONPROGRAMW6432',
        'ALLUSERSPROFILE',
        'PUBLIC',
        # Python's own folders and files
        'PYTHONSTARTUP',
        'PYTHONUSERBASE',
        'PYTHONPYCACHEPREFIX',
        'PYTHONEXECUTABLE',
        'PYTHON_HISTORY',
        'PYTHONDUMPREFSFILE',
        'PYTHON_EGG_CACHE',
        # uv's folders and files
        'UV_CONFIG_FILE',
        'UV_ENV_FILE',
        'UV_CREDENTIALS_DIR',
        'UV_INSTALL_DIR',
        'UV_UNMANAGED_INSTALL',
        'UV_PROJECT',
        'UV_PROJECT_ENVIRONMENT',
        'UV_WORKING_DIR',
        'UV_WORKING_DIRECTORY',
        'UV_PYTHON_BIN_DIR',
        'UV_PYTHON_CACHE_DIR',
        'UV_PYTHON_INSTALL_DIR',
        'UV_PYTHON_SEARCH_PATH',
        'UV_TOOL_BIN_DIR',
        'UV_TOOL_DIR',
        # pip's folders and files, by each of an option's names
        'PIP_CONFIG_FILE',
        'PIP_CERT',
        'PIP_CLIENT_CERT',
        'PIP_LOG',
        'PIP_LOG_FILE',
        'PIP_LOCAL_LOG',
        'PIP_PYTHON',
        'PIP_TARGET',
        'PIP_PREFIX',
        'PIP_ROOT',
        'PIP_SRC',
        'PIP_SOURCE',
        'PIP_SOURCE_DIR',
        'PIP_SOURCE_DIRECTORY',
        'PIP_DEST',
        'PIP_DESTINATION_DIR',
        'PIP_DESTINATION_DIRECTORY',
        'PIP_WHEEL_DIR',
        'PIP_PATH',
        # The engine's crash-reporting overrides
        'RR_CRASHPAD_HANDLER',
        'RR_CRASHDB_DIR',
        # datasets' folders, torch's debug and log output, the CUDA toolkit and its JIT cache
        'HF_DATASETS_DOWNLOADED_DATASETS_PATH',
        'HF_DATASETS_EXTRACTED_DATASETS_PATH',
        'TORCH_COMPILE_DEBUG_DIR',
        'TORCH_LOGS_OUT',
        'TORCH_TRACE',
        'TORCH_DTRACE',
        'TORCH_NCCL_DEBUG_INFO_TEMP_FILE',
        'TORCH_NCCL_DEBUG_INFO_PIPE_FILE',
        'CUDA_HOME',
        'CUDA_PATH',
        'CUDA_PATH_V12_4',
        'CUDA_CACHE_PATH',
        'UV_PYTHON',
        'HF_EVALUATE_CACHE',
        'HF_METRICS_CACHE',
        'HF_FUTURE_CACHE',
        'PIP_BUILD',
        'PIP_BUILD_DIR',
    ],
)
def test_host_only_names(name):
    """Variables that describe the engine's host stay out of a container."""
    assert is_host_only(name)


#: Every home and model-cache name task_home knows, read from its own constants so a name added there is swept
#: here too; a prefix by one name under it
_LAUNCH_HOME_NAMES = (
    *sorted(CONST_TASK_HOME_NAMES),
    *(f'{prefix}CONFIG_HOME' for prefix in CONST_TASK_HOME_PREFIXES),
    *CONST_MODEL_CACHE_NAMES,
)


def test_no_home_or_model_cache_name_reaches_a_container():
    """A container keeps the image's home: none of the names a spawn task of a hosted engine gets is passed."""
    assert [name for name in _LAUNCH_HOME_NAMES if not is_host_only(name)] == []


@pytest.mark.parametrize(
    'name',
    [
        'LANG',
        'OPENAI_API_KEY',
        'AWS_REGION',
        'HTTP_PROXY',
        'CUDA_VISIBLE_DEVICES',
        # What the engine sets in every task's environment
        'PYTHON_DOTENV_DISABLED',
        'HF_HUB_DISABLE_IMPLICIT_TOKEN',
        # A value that may be a URL, which works in a container too
        'PIP_INDEX_URL',
        'PIP_FIND_LINKS',
        'PIP_CONSTRAINT',
        'UV_FIND_LINKS',
        'UV_CONSTRAINT',
    ],
)
def test_task_names_pass(name):
    """Variables a task needs reach its container."""
    assert not is_host_only(name)


@pytest.mark.parametrize(
    'name',
    [
        # A .env is loaded into the engine's environment and its names are often
        # written in lower case. The task's environment filter matches a name
        # upper-cased but keeps the spelling it was written in, so this is the
        # spelling a launcher is handed
        'hf_home',
        'path',
        'ssl_cert_file',
        'cuda_home',
        # And the prefixes, in a spelling that is neither upper nor lower
        'Xdg_Cache_Home',
        'xdg_data_home',
        'Cuda_Path_V12_4',
    ],
)
def test_a_host_only_name_describes_the_host_in_any_spelling(name):
    """
    A variable describes the engine's host whatever case it is written in.

    The name describes the engine's host either way: a container that is handed
    ``hf_home=/home/eas/.cache/huggingface`` is told a path of the operator's
    that is not in the image, and their home folder and user name with it. It
    does not take the image's own ``HF_HOME``, which a library reads under that
    exact name; keeping the value out is the point, as it is for ``k8s.mounts``.
    """
    assert is_host_only(name)


async def test_a_host_only_name_in_another_spelling_stays_out_of_the_container():
    """The container's environment leaves it out, as it leaves out the upper-cased spelling."""
    cli = FakeCli()
    spec = _spec()
    spec.env.update({'hf_home': '/home/eas/.cache/huggingface', 'Xdg_Cache_Home': '/home/eas/.cache'})

    await _launcher(cli).start(spec)

    create = cli.call('create')
    names = [create.args[i + 1] for i, a in enumerate(create.args) if a == '-e']
    assert 'hf_home' not in names
    assert 'Xdg_Cache_Home' not in names
    # The task's own variables still reach it, so the filter has not widened
    assert 'LANG' in names


async def test_stats_sampler_reads_cpu_and_memory():
    """One docker stats call gives the CPU percentage and the memory in bytes."""
    row = {'CPUPerc': '150.25%', 'MemUsage': '256MiB / 2GiB'}
    cli = FakeCli(stats=CliResult(0, json.dumps(row) + '\n', ''))
    assert await DockerStatsSampler(cli, 'c0ffee').sample() == (pytest.approx(150.25), 256 * 1024**2)
    assert cli.calls[0].args == ['stats', '--no-stream', '--format', '{{json .}}', 'c0ffee']


@pytest.mark.parametrize(
    'result, why',
    [
        (
            CliResult(1, '', 'Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is it running?'),
            'Cannot connect to the Docker daemon',
        ),
        (CliResult(0, 'not json', ''), 'JSONDecodeError'),
        (CliResult(0, '', ''), 'IndexError'),
        (CliResult(0, json.dumps({'CPUPerc': '--', 'MemUsage': '-- / --'}), ''), "CPU '--', memory '-- / --'"),
    ],
    ids=['refused', 'not-json', 'empty', 'no-values'],
)
async def test_stats_sampler_returns_none_when_it_cannot_read_and_says_why_once(monkeypatch, result, why):
    """A failed or unreadable docker stats is no reading; the log says why, once per task, not at every sample."""
    said = []
    monkeypatch.setattr(dk, 'debug', said.append)
    sampler = DockerStatsSampler(FakeCli(stats=result), 'c0ffee')
    assert await sampler.sample() is None
    assert await sampler.sample() is None
    assert len(said) == 1 and said[0].startswith('[docker] the stats of c0ffee cannot be read') and why in said[0]


async def test_stats_sampler_says_nothing_of_a_container_already_gone(monkeypatch):
    """The last sample comes after the task ended, when --rm has removed the container: no reading, and no line."""
    said = []
    monkeypatch.setattr(dk, 'debug', said.append)
    cli = FakeCli(stats=CliResult(1, '', 'Error response from daemon: No such container: c0ffee\n'))
    assert await DockerStatsSampler(cli, 'c0ffee').sample() is None
    assert said == []


async def test_stats_sampler_returns_none_when_docker_does_not_answer():
    """A docker stats that timed out is no reading either."""

    def no_answer(args):
        """The CLI's timeout, as DockerCli.run raises it."""
        raise DockerError('docker stats timed out after 60 s')

    cli = FakeCli(stats=no_answer)
    assert await DockerStatsSampler(cli, 'c0ffee').sample() is None


def _stats_answer(total, status='200 OK'):
    """What the daemon answers a one-shot stats request with, as ``docker system dial-stdio`` prints it."""
    body = {'cpu_stats': {'cpu_usage': {'total_usage': total}}}
    if status != '200 OK':
        body = {'message': 'No such container'}
    return CliResult(0, f'HTTP/1.0 {status}\r\nContent-Type: application/json\r\n\r\n{json.dumps(body)}\n', '')


async def test_the_container_cpu_total_is_the_daemons_own_count():
    """The running total comes from the daemon's API, outside the container, with a bound on the wait and the answer."""
    cli = FakeCli(system=_stats_answer(2_500_000_000))
    assert await DockerStatsSampler(cli, 'c0ffee').cpu_seconds() == pytest.approx(2.5)
    call = cli.calls[0]
    assert call.args == ['system', 'dial-stdio']
    assert call.stdin == b'GET /containers/c0ffee/stats?stream=false&one-shot=true HTTP/1.0\r\n\r\n'
    assert call.timeout == 3.0 and call.output_limit == 256 * 1024


@pytest.mark.parametrize(
    'result',
    [
        _stats_answer(0),
        _stats_answer(0, '404 Not Found'),
        CliResult(0, '', ''),
        CliResult(0, 'HTTP/1.0 200 OK\r\n\r\n{"cpu_stats": null}', ''),
        CliResult(1, '', "docker: unknown command: 'docker system dial-stdio'"),
    ],
    ids=['ended', 'gone', 'nothing', 'no-cpu', 'no-such-command'],
)
async def test_a_total_the_daemon_does_not_give_is_no_reading_and_is_said_once(result, monkeypatch):
    """A container that ended or is gone, or a CLI without the command: no total, and billing goes by the rate."""
    said = []
    monkeypatch.setattr(dk, 'debug', said.append)
    sampler = DockerStatsSampler(FakeCli(system=result), 'c0ffee')
    assert await sampler.cpu_seconds() is None
    assert await sampler.cpu_seconds() is None
    assert len(said) <= 1
    if result.stderr:
        assert 'unknown command' in said[0]


@pytest.mark.parametrize('stream', ['stdout', 'stderr'])
async def test_a_command_that_prints_without_end_is_killed_at_its_output_limit(stream):
    """The task can write to the output of an exec in its container: what the server holds of it is bounded."""
    script = f"import sys\nwhile True: sys.{stream}.write('x' * 65536)"
    with pytest.raises(DockerError, match='docker -c was cut: more than 8192 bytes'):
        await dk.DockerCli(sys.executable).run(['-c', script], check=False, timeout=60, output_limit=8192)


async def test_a_command_within_its_output_limit_answers_as_any_other():
    """The limit is on each stream, and one that is just full is not over it."""
    script = "import sys; sys.stdout.write('o' * 8192); sys.stderr.write('e' * 8192); sys.exit(3)"
    result = await dk.DockerCli(sys.executable).run(['-c', script], check=False, timeout=60, output_limit=8192)
    assert result == CliResult(3, 'o' * 8192, 'e' * 8192)


async def test_a_command_with_an_output_limit_is_killed_at_its_timeout_too():
    """One that prints nothing and does not end is the timeout's, as without the limit."""
    with pytest.raises(DockerError, match='timed out after 0.05 s'):
        await dk.DockerCli(sys.executable).run(['-c', 'import time; time.sleep(60)'], timeout=0.05, output_limit=8192)


async def test_a_command_with_an_output_limit_keeps_its_stdin_open_until_it_ends():
    """What the command's request goes to may take the end of its input for a caller that left: it does not come first."""
    script = (
        'import sys, threading\n'
        'ask = sys.stdin.readline()\n'
        'ended = threading.Event()\n'
        'threading.Thread(target=lambda: (sys.stdin.read(), ended.set()), daemon=True).start()\n'
        "print(ask.strip(), 'closed' if ended.wait(0.5) else 'open', flush=True)\n"
        'import os; os._exit(0)\n'
    )
    run = dk.DockerCli(sys.executable).run(['-c', script], stdin=b'request\n', timeout=60, output_limit=8192)
    assert (await run).stdout.strip() == 'request open'


@pytest.fixture
def _no_docker_environment(monkeypatch):
    """Settings exported in the developer's shell do not reach the launcher."""
    for name in [n for n in os.environ if n.startswith('RR_DOCKER_') or n in UV_OFFLINE_INDEX_NAMES]:
        monkeypatch.delenv(name)


@pytest.mark.parametrize(
    'runtime, hosted, expected',
    [
        (None, False, 'spawn'),
        (None, True, 'spawn'),
        ('spawn', True, 'spawn'),
        ('docker', False, 'docker'),
    ],
)
def test_task_server_runtime_is_spawn_unless_given(monkeypatch, _no_docker_environment, runtime, hosted, expected):
    """A config without a runtime gets spawn, on a hosted engine too; a given one wins."""
    from ai.modules.task import task_server as ts

    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    monkeypatch.setattr('ai.modules.task.task_engine._is_saas_engine', lambda: hosted)
    server = ts.TaskServer.__new__(ts.TaskServer)
    server._engines_stopping = set()
    server._config = {'port': 5565} if runtime is None else {'port': 5565, 'runtime': runtime}
    server._launcher = None
    launcher = server.launcher()
    assert (launcher.name, launcher.isolated) == (expected, expected == 'docker')
    # One launcher per process: a second one would remove the first one's containers when it starts
    assert server.launcher() is launcher


def test_create_launcher_builds_the_docker_runtime(monkeypatch, _no_docker_environment):
    """The docker runtime is built by name, with the image of the engine's version."""
    monkeypatch.setattr(dk, 'engine_version', lambda: '3.4.0')
    launcher = create_launcher('docker', _server())
    assert isinstance(launcher, DockerLauncher)
    assert launcher.config['image'] == 'rocketride/node:3.4.0'


# ---------------------------------------------------------------------------
# A box: the container of one custom node
# ---------------------------------------------------------------------------

BOX_ID = 'rr-box-0123456789ab'
BOX_LINK = b'{"certificate": "c", "key": "s3cr3t", "pipeline": "p"}\n'


def _box_launcher(cli, server=None, **environ):
    """A launcher whose environment names a box image, so no engine version is needed."""
    config = {'publish': 'true', 'log_driver': 'json-file'}
    return _launcher(cli, {'PATH': '/usr/bin', 'RR_NODE_BOX_IMAGE': 'nodebox:1', **environ}, server, **config)


@pytest.mark.parametrize(
    'kind, environ, memory, scratch, command',
    [
        ('node', {}, '2048m', '1024m', ['14400', '600']),
        ('node', {'RR_NODE_BOX_MEMORY': '1.5Gi', 'RR_NODE_BOX_SCRATCH': '512m'}, '2048m', '512m', ['14400', '600']),
        # A build has its own, whatever the nodes get
        ('build', {'RR_NODE_BOX_MEMORY': '512m', 'RR_NODE_BOX_MAX_LIFETIME': '60'}, '6144m', '4096m', ['420']),
    ],
    ids=['defaults', 'set-by-the-operator', 'build'],
)
async def test_a_box_is_closed_in_and_its_scratch_counts_as_memory(kind, environ, memory, scratch, command):
    cli = FakeCli()
    launch = await _box_launcher(cli, **environ).start_box(BoxSpec(BOX_ID, BOX_LINK, kind))
    args = cli.call('create').args
    pairs = {args[i]: args[i + 1] for i in range(len(args) - 1) if args[i].startswith('-')}
    assert pairs['--name'] == BOX_ID
    assert pairs['--cap-drop'] == 'ALL'
    assert pairs['--security-opt'] == 'no-new-privileges'
    # Never the engine's own user, as a task has: nothing is mounted for it to read
    assert pairs['--user'] == '1000:1000'
    assert '--read-only' in args
    assert pairs['--tmpfs'] == f'/scratch:rw,exec,nosuid,nodev,size={scratch},mode=1777'
    assert pairs['--memory'] == pairs['--memory-swap'] == memory
    assert (pairs['--cpus'], pairs['--pids-limit']) == ('1', '1024')
    assert not {'-e', '-v', '--add-host'} & set(args)
    # Whatever the tasks' log driver: a node may print the key it was given
    assert pairs['--log-driver'] == 'none'
    # The sweep of the next start finds it by the label
    assert 'rocketride.eas=host-a:5565' in args
    lifetime = str(sum(map(int, command)))
    assert args[args.index('nodebox:1') + 1 :] == ['timeout', '--signal=KILL', lifetime, 'python', '/w/nodehost.py']
    assert (pairs['-p'], launch.address) == ('127.0.0.1:20009:9000', '127.0.0.1:20009')


async def test_a_boxs_link_goes_to_its_stdin_and_nowhere_else():
    cli = FakeCli()
    spec = BoxSpec(BOX_ID, BOX_LINK)
    launch = await _box_launcher(cli).start_box(spec)
    await launch._delivery
    assert cli.stdin.written == [BOX_LINK]
    assert 'cp' not in cli.order
    said = repr(spec) + ''.join(f'{call.args} {call.env} {call.stdin}' for call in cli.calls)
    assert 's3cr3t' not in said


@pytest.mark.parametrize(
    'name, value',
    [('MEMORY', 'lots'), ('SCRATCH', '0'), ('CPUS', '500m'), ('PIDS', '-1'), ('START_TIMEOUT', '0'), ('FARGATE', 'x')],
)
async def test_a_box_setting_that_cannot_be_used_refuses_boxes_and_not_tasks(name, value):
    cli = FakeCli()
    launcher = _box_launcher(cli, **{f'RR_NODE_BOX_{name}': value})
    with pytest.raises(ValueError, match=f'RR_NODE_BOX_{name} must be'):
        await launcher.start_box(BoxSpec(BOX_ID, BOX_LINK))
    assert cli.calls == []
    assert await launcher.start(_spec())


@pytest.mark.parametrize(
    'box',
    [
        (BOX_ID + ' --privileged', BOX_LINK),
        (BOX_ID, BOX_LINK, 'other'),
        (BOX_ID, b'no line'),
        (BOX_ID, b'two\nlines\n'),
    ],
)
def test_a_box_no_runtime_could_start_is_refused(box):
    with pytest.raises(ValueError):
        BoxSpec(*box)
