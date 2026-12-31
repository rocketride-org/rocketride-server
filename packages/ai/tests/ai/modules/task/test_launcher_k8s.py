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
Unit tests for the Kubernetes runtime (``ai.modules.task.launcher.k8s``).

The ``K8sLauncher`` runs against a fake kubectl that records the argv of every
command and plays the cluster's side: the events of the pod watch, the first
line of a port-forward. No cluster is needed. Pinned here: the settings, the
Job name and label values, the manifest (isolation, stdin, resources, no
environment value, every ``$`` doubled), the start stream, the order ``create``
→ ``Running`` → ``attach`` → the stream, a start refused by a waiting reason,
the exit code from the watch and never from ``kubectl attach``, a lost pod,
``terminate`` and ``kill``, both address modes and the port's return, the
refusal of a loopback address without an alias, the sweep and the metrics
look at start, the cleanup on a failure, and the metrics sampler.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shlex
import sys
import tarfile
import textwrap
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.constants import CONST_LAUNCH_LINE_MAX_BYTES
from ai.modules.task import launcher as launcher_pkg
from ai.modules.task import task_engine
from ai.modules.task.launcher import BoxSpec, LaunchSpec, create_launcher
from ai.modules.task.launcher import base as launcher_base
from ai.modules.task.launcher import docker as docker_runtime
from ai.modules.task.launcher import k8s as k8
from ai.modules.task.launcher import key_service as ks
from ai.modules.task.launcher import subprocess as spawn
from ai.modules.task.launcher.base import CONST_LAUNCH_LINE_FLAG, LaunchLine
from ai.modules.task.launcher.docker import UV_OFFLINE_INDEX_NAMES, CliResult
from ai.modules.task.launcher.k8s import (
    BOOTSTRAP,
    K8sError,
    K8sLauncher,
    K8sMetricsSampler,
    PodMetrics,
    KubectlCli,
    double_dollars,
    env_file,
    job_name,
    k8s_config,
    label_value,
    parse_quantity,
    payload_tar,
)
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState
from tests.loop_sleep import instantly, patch_module_sleep

from .test_launch_line import EGRESS, _secrets_in
from .test_launcher_docker import _LAUNCH_HOME_NAMES, TASK_SECRET, _cleanup_pass, _cut_through_the_secret, _masked
from .test_launcher_docker import BOX_ID, BOX_LINK, _running_engine
from .test_task_engine import _console, _ending_task, _HeldCommand, _MadeLate, _stop_while_rolling_back
from .test_task_engine import _fields_of_a_start_the_server_cut, _stop_while_starting

TOKEN_SHA = 'a' * 64
SELECTOR = 'rocketride.eas=host-a_5565-7fbe1a96'
METRICS_PATH = (
    '/apis/metrics.k8s.io/v1beta1/namespaces/rocketride-tasks/pods?labelSelector=rocketride.eas%3Dhost-a_5565-7fbe1a96'
)

# The bootstrap as it runs on a cluster; the launcher must send exactly this.
# umask 077 covers what is unpacked; 022 is the image's own, which the engine has under docker
PINNED_BOOTSTRAP = (
    'set -eu\n'
    'umask 077\n'
    'n=$1; t=$2; shift 2\n'
    'timeout "$t" head -c "$n" | tar -xf - -C /opt/data\n'
    '[ -f /opt/data/.rr-env ] || { echo "rr-task: the start stream ended early" >&2; exit 1; }\n'
    'set -a; . /opt/data/.rr-env; set +a; rm -f /opt/data/.rr-env\n'
    'umask 022\n'
    'exec "$@"'
)


class FakeStream:
    """The output of a kubectl that keeps running: what the test feeds it, then EOF."""

    def __init__(self):
        self._chunks = asyncio.Queue()

    def feed(self, text):
        self._chunks.put_nowait(text.encode())

    def close(self):
        self._chunks.put_nowait(b'')

    def fail(self, error):
        """The next read raises ``error``, as a pipe whose transport failed."""
        self._chunks.put_nowait(error)

    async def _next(self):
        chunk = await self._chunks.get()
        if isinstance(chunk, BaseException):
            raise chunk
        return chunk

    async def readline(self):
        return await self._next()

    async def read(self, size=-1):
        if size >= 0:
            return await self._next()
        # To its end, as asyncio's StreamReader: a read cut short keeps nothing
        chunks = []
        while chunk := await self._next():
            chunks.append(chunk)
        return b''.join(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        line = await self._next()
        if not line:
            raise StopAsyncIteration
        return line


class FakeStdin:
    """The stdin of the attached kubectl: what was written, and whether anyone closed it."""

    def __init__(self, log):
        self.written = b''
        self.closed = False
        self._log = log

    def write(self, data):
        self.written += data
        self._log.append('write')

    async def drain(self):
        self._log.append('drain')

    def close(self):
        self.closed = True


class FakeProcess:
    """A kubectl that keeps running: the attach, the watch or a port-forward."""

    def __init__(self, log=None):
        self.pid = 777
        self.returncode = None
        self.killed = False
        self.stdin = FakeStdin(log if log is not None else [])
        self.stdout = FakeStream()
        self.stderr = FakeStream()
        self._exited = asyncio.Event()

    def exit(self, code=0):
        """End by itself, as a watch the API server closed does."""
        self.returncode = code
        self.stdout.close()
        self.stderr.close()
        self._exited.set()

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.exit(-9)

    async def wait(self):
        await self._exited.wait()
        return self.returncode


class FakeKubectl:
    """Records every kubectl command; answers from ``responses`` keyed by the subcommand, and plays the watch.

    A key of two words wins over one: ``delete jobs`` is the sweep's delete of them all, ``get jobs``
    its listing and ``get --raw`` the pod metrics (``metrics``), so a test's ``delete`` or ``get`` answer
    (one Job, a pod look) is not taken for them.
    """

    def __init__(self, metrics=None, **responses):
        self.calls = []
        self.attached = []
        self.spawned = []
        self.watches = []
        self.forwards = []
        self.attach_process = None
        # What happened, in order: every command, and each write to the attach's stdin
        self.log = []
        # No Job is left from an earlier run, and the metrics API has no pod yet, unless a test says so
        self.responses = {
            'create': self._create,
            'get jobs': CliResult(0, '', ''),
            'get --raw': metrics or CliResult(0, '{"kind": "PodMetricsList", "items": []}', ''),
        }
        self.responses.update(responses)
        self.attach_error = None
        self.spawn_error = None
        # What the cluster shows of a new Job's pod, in turn: (phase, IP, exit code, waiting reason)
        self.pod_events = [
            ('Pending', '', '', ''),
            ('Pending', '', '', 'ContainerCreating'),
            ('Running', '10.1.0.7', '', ''),
        ]
        # What a port-forward prints before anything connects
        self.forward_says = ['Forwarding from 127.0.0.1:20009 -> 5570\n']

    def _create(self, args, stdin):
        """The cluster takes the Job and its pod appears on the watch."""
        for phase, ip, exit_code, waiting in self.pod_events:
            self.emit(phase, ip, exit_code, waiting, job=json.loads(stdin)['metadata']['name'])
        return CliResult(0, 'job.batch/created\n', '')

    @property
    def job(self):
        """The name of the Job created last."""
        return json.loads([call for call in self.calls if call.args[0] == 'create'][-1].stdin)['metadata']['name']

    @property
    def pod(self):
        """The name of that Job's pod."""
        return f'{self.job}-x7k2p'

    def emit(self, phase='Running', ip='10.1.0.7', exit_code='', waiting='', event='MODIFIED', job=None, reason=''):
        """One line of the watch about a Job's pod; ``reason`` is why its container ended."""
        job = job or self.job
        self.watches[-1].stdout.feed(f'{event}|{job}-x7k2p|{job}|{phase}|{ip}|{exit_code}|{waiting}|{reason}\n')

    async def run(self, args, *, stdin=None, check=True, timeout=None, output_limit=None):
        self.calls.append(SimpleNamespace(args=list(args), stdin=stdin, timeout=timeout, output_limit=output_limit))
        self.log.append(args[0])
        key = ' '.join(args[:2])
        response = self.responses[key] if key in self.responses else self.responses.get(args[0], CliResult(0, '', ''))
        result = response(list(args), stdin) if callable(response) else response
        if check and result.returncode != 0:
            raise K8sError(f'kubectl {args[0]} failed (exit {result.returncode}): {result.stderr}')
        return result

    async def attach(self, args):
        self.attached.append(list(args))
        self.log.append('attach')
        if self.attach_error:
            raise self.attach_error
        self.attach_process = FakeProcess(self.log)
        return self.attach_process

    async def spawn(self, args):
        self.spawned.append(list(args))
        if self.spawn_error:
            raise self.spawn_error
        process = FakeProcess()
        if args[0] == 'port-forward':
            self.log.append('port-forward')
            self.forwards.append(process)
            for line in self.forward_says:
                process.stdout.feed(line)
        else:
            self.log.append('watch')
            self.watches.append(process)
        return process

    def commands(self):
        """The subcommands run to completion so far, in order."""
        return [call.args[0] for call in self.calls]

    def call(self, subcommand):
        """The single call of a subcommand."""
        (found,) = [call for call in self.calls if call.args[0] == subcommand]
        return found

    def deletes(self, kind):
        """The ``delete <kind> ...`` calls, in order."""
        return [call.args for call in self.calls if call.args[:2] == ['delete', kind]]

    def manifest(self):
        """The Job that was created."""
        return json.loads(self.call('create').stdin)

    def container(self):
        """Its one container."""
        (container,) = self.manifest()['spec']['template']['spec']['containers']
        return container

    def payload(self):
        """The start stream written to the attach's stdin, as an archive."""
        return tarfile.open(fileobj=io.BytesIO(self.attach_process.stdin.written))

    def task_environment(self):
        """The environment the bootstrap would source, parsed the way a shell reads it."""
        text = self.payload().extractfile('.rr-env').read().decode()
        return dict(word.split('=', 1) for word in shlex.split(text) if word != 'export')


_launchers = []


@pytest.fixture(autouse=True)
async def _watches_end_with_the_test():
    """No watch outlives its test."""
    yield
    while _launchers:
        launcher = _launchers.pop()
        for forward in launcher._cli.forwards:
            forward.kill()
        await launcher._watcher.stop()


@pytest.fixture(autouse=True)
def _hosted_engine(monkeypatch):
    """A hosted engine unless a test says otherwise: its start waits for the metrics look."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: True)


def _server():
    """A stand-in for TaskServer's pool and config."""
    return SimpleNamespace(
        _config={'port': 5565, 'runtime': 'k8s'},
        assign_port=MagicMock(return_value=20009),
        release_port=MagicMock(),
    )


def _config(**overrides):
    """The k8s settings, with an explicit image so no engine version is needed, and a name for this host."""
    values = dict(k8.DEFAULT_CONFIG, image='rocketride/node:3.4.0', instance='host-a:5565', host_alias='eas-host')
    values.update(overrides)
    return values


def _launcher(cli=None, environ=None, server=None, **config):
    """A K8sLauncher over a fake kubectl; outside a cluster unless the environment says otherwise."""
    launcher = K8sLauncher(
        server or _server(),
        config=_config(**config),
        cli=cli or FakeKubectl(),
        environ=environ if environ is not None else {'PATH': '/usr/bin', 'HOME': '/home/eas'},
    )
    _launchers.append(launcher)
    return launcher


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


async def _settle():
    """Let the watch's reader take what was fed to it."""
    for _ in range(20):
        await asyncio.sleep(0)


def _no_waiting(monkeypatch):
    """Sleeps return at once: a watch is started again, and the pods counted, without delay.

    Returns:
        The delays the sleeps were asked for, in order; ``_settle``'s own are 0.
    """
    delays = []
    monkeypatch.setattr(k8.asyncio, 'sleep', lambda s, real=asyncio.sleep: delays.append(s) or real(0))
    return delays


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_config_takes_server_config_over_environment_over_defaults(monkeypatch):
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    cfg = k8s_config(
        {'port': 5566, 'k8s': {'memory': '4Gi', 'ttl': 60}},
        {'RR_K8S_MEMORY': '3Gi', 'RR_K8S_CPUS': '2', 'RR_K8S_REACH': 'POD', 'RR_K8S_NAMESPACE': 'tasks'},
    )
    assert cfg['memory'] == '4Gi'
    assert cfg['ttl'] == '60'
    assert cfg['cpus'] == '2'
    assert cfg['reach'] == 'pod'
    assert cfg['namespace'] == 'tasks'
    assert cfg['image_pull_policy'] == 'Never'


def test_config_consults_the_index_unless_told_otherwise(monkeypatch):
    """uv_offline is false by default; RR_K8S_UV_OFFLINE or the server config turn it on, in any case."""
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    assert k8s_config({}, {})['uv_offline'] == 'false'
    assert k8s_config({}, {'RR_K8S_UV_OFFLINE': ' True '})['uv_offline'] == 'true'
    assert k8s_config({'k8s': {'uv_offline': True}}, {})['uv_offline'] == 'true'
    # Said outright, false is false, and the server config wins over the variable either way
    assert k8s_config({}, {'RR_K8S_UV_OFFLINE': ' False '})['uv_offline'] == 'false'
    assert k8s_config({'k8s': {'uv_offline': False}}, {})['uv_offline'] == 'false'
    assert k8s_config({'k8s': {'uv_offline': False}}, {'RR_K8S_UV_OFFLINE': 'true'})['uv_offline'] == 'false'
    # An index in PyPI's place goes with false only, the default; one added to PyPI's keeps the image's cache in reach
    mirror = 'https://mirror.example/simple'
    assert k8s_config({}, {'UV_INDEX_URL': mirror})['uv_offline'] == 'false'
    assert k8s_config({}, {'UV_INDEX_URL': mirror, 'RR_K8S_UV_OFFLINE': 'false'})['uv_offline'] == 'false'
    # The server config wins over the variable: the way out it names is the config's key
    with pytest.raises(ValueError, match='k8s.uv_offline to false in the server configuration') as refused:
        k8s_config({'k8s': {'uv_offline': 'true'}}, {'UV_INDEX_URL': mirror, 'RR_K8S_UV_OFFLINE': 'false'})
    assert 'RR_K8S_UV_OFFLINE' not in str(refused.value)
    added = {'UV_EXTRA_INDEX_URL': mirror, 'UV_INDEX': mirror}
    assert k8s_config({}, {**added, 'RR_K8S_UV_OFFLINE': 'true'})['uv_offline'] == 'true'
    assert k8s_config({}, added)['uv_offline'] == 'false'


def test_config_never_pulls_the_default_image(monkeypatch):
    """No registry publishes rocketride/node under that name: only an image of another name is pulled."""
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    assert k8s_config({}, {})['image_pull_policy'] == 'Never'
    for name in ('rocketride/node:9.9.9', 'docker.io/rocketride/node:3.4.0', 'rocketride/node@sha256:' + 'a' * 64):
        assert k8s_config({}, {'RR_K8S_IMAGE': name})['image_pull_policy'] == 'Never', name
    named = {'RR_K8S_IMAGE': 'registry.example/rocketride/node:3.4.0'}
    assert k8s_config({}, named)['image_pull_policy'] == 'IfNotPresent'
    assert k8s_config({}, {**named, 'RR_K8S_IMAGE_PULL_POLICY': 'Always'})['image_pull_policy'] == 'Always'
    assert k8s_config({'k8s': {'image_pull_policy': 'IfNotPresent'}}, {})['image_pull_policy'] == 'IfNotPresent'


def test_config_defaults(monkeypatch):
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    monkeypatch.setattr(k8.socket, 'gethostname', lambda: 'box')
    assert k8s_config({}, {}) == {
        'namespace': 'rocketride-tasks',
        'context': '',
        'image': 'rocketride/node:3.4.0',
        'image_pull_policy': 'Never',
        'memory': '',
        'max_lifetime': '',
        'cpus': '1',
        'memory_request': '256Mi',
        'cpu_request': '100m',
        'ephemeral_storage': '',
        'pids_limit': '',
        'reach': 'auto',
        'host_alias': '',
        'mounts': '',
        'instance': 'box-5565',
        'node_selector': '',
        'tolerations': '',
        'pod_annotations': '',
        'node': '',
        'runtime_class': '',
        'start_timeout': '120',
        'ttl': '600',
        'uv_offline': 'false',
    }


def test_config_instance_survives_a_restart(monkeypatch):
    """The hostname and the EAS port, not a per-process id, or the startup sweep matches nothing."""
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    monkeypatch.setattr(k8.socket, 'gethostname', lambda: 'box')
    assert k8s_config({'port': 5566}, {})['instance'] == 'box-5566'
    assert k8s_config({}, {'RR_K8S_INSTANCE': 'eas-pod'})['instance'] == 'eas-pod'


def test_config_writes_seconds_without_leading_zeros(monkeypatch):
    """The start timeout goes on the pod as text, and a sweep reads no text longer than nine digits."""
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    config = k8s_config({}, {'RR_K8S_START_TIMEOUT': '0000000120', 'RR_K8S_TTL': '060'})
    assert (config['start_timeout'], config['ttl']) == ('120', '60')
    assert k8.start_limit({'annotations': {'rocketride.start-timeout': config['start_timeout']}}) == 120


def test_config_takes_the_pull_policy_in_any_case(monkeypatch):
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    assert k8s_config({}, {'RR_K8S_IMAGE_PULL_POLICY': 'never'})['image_pull_policy'] == 'Never'


@pytest.mark.parametrize(
    'environ, named',
    [
        ({'RR_K8S_REACH': 'sometimes'}, 'reach'),
        ({'RR_K8S_IMAGE_PULL_POLICY': 'latest'}, 'image_pull_policy'),
        ({'RR_K8S_START_TIMEOUT': 'soon'}, 'start_timeout'),
        ({'RR_K8S_START_TIMEOUT': '0'}, 'start_timeout'),
        ({'RR_K8S_TTL': '-5'}, 'ttl'),
        ({'RR_K8S_PIDS_LIMIT': 'unlimited'}, 'pids_limit'),
        ({'RR_K8S_PIDS_LIMIT': '0'}, 'pids_limit'),
        ({'RR_K8S_NAMESPACE': ' '}, 'namespace'),
        ({'RR_K8S_MOUNTS': 'RR_MOCK,../etc'}, 'mounts'),
        ({'RR_K8S_NODE_SELECTOR': 'pool'}, 'node_selector'),
        ({'RR_K8S_TOLERATIONS': 'dedicated=tasks'}, 'tolerations'),
        ({'RR_K8S_TOLERATIONS': '{"key": "dedicated"}'}, 'tolerations'),
        ({'RR_K8S_POD_ANNOTATIONS': 'team=ingest'}, 'pod_annotations'),
        ({'RR_K8S_POD_ANNOTATIONS': '["team"]'}, 'pod_annotations'),
        ({'RR_K8S_POD_ANNOTATIONS': '{"team": "ingest", "karpenter.sh/do-not-disrupt": true}'}, 'pod_annotations'),
        ({'RR_K8S_NODE': 'same'}, 'NODE_NAME'),
        ({'RR_K8S_INSTANCE': '...'}, 'instance'),
        ({'RR_K8S_UV_OFFLINE': 'yes'}, 'uv_offline'),
        (
            {'UV_INDEX_URL': 'https://mirror.example/simple', 'RR_K8S_UV_OFFLINE': 'true'},
            'UV_INDEX_URL.*RR_K8S_UV_OFFLINE=false',
        ),
        (
            {'UV_DEFAULT_INDEX': 'https://mirror.example/simple', 'RR_K8S_UV_OFFLINE': 'true'},
            'UV_DEFAULT_INDEX.*RR_K8S_UV_OFFLINE=false',
        ),
    ],
)
def test_config_refuses_what_it_cannot_use(monkeypatch, environ, named):
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    with pytest.raises(ValueError, match=named):
        k8s_config({}, environ)


@pytest.mark.parametrize('setting', ['{"vault.example/role": "s3cr3t", "shard": 3}', '{"vault.example/role": "s3cr3t"'])
def test_config_keeps_the_pod_annotations_out_of_its_refusal(setting):
    """Every task's start raises it, to the client that asked for the task."""
    with pytest.raises(ValueError, match='pod_annotations') as refused:
        k8s_config({}, {'RR_K8S_IMAGE': 'registry.example/node:3.4.0', 'RR_K8S_POD_ANNOTATIONS': setting})
    assert 's3cr3t' not in str(refused.value)


def test_config_node_same_is_the_engines_own_node(monkeypatch):
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    assert k8s_config({}, {'RR_K8S_NODE': 'same', 'NODE_NAME': 'node-7'})['node'] == 'node-7'
    assert k8s_config({}, {'RR_K8S_NODE': 'node-2', 'NODE_NAME': 'node-7'})['node'] == 'node-2'


# ---------------------------------------------------------------------------
# The Job's name and the label values
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'task_id, stem',
    [
        ('proj.src', 'proj-src'),
        ('U1.Proj_A/src b', 'u1-proj-a-src-b'),
        ('..', 'task'),
        ('', 'task'),
        ('x' * 80, 'x' * 40),
        ('a' * 39 + '.b', 'a' * 39),
    ],
)
def test_job_name_is_a_dns_label_made_of_the_task_id(task_id, stem):
    name = job_name(task_id)
    assert re.fullmatch(rf'rr-{stem}-[0-9a-f]{{12}}', name)
    assert len(name) <= 63 - len('-x7k2p')


def test_job_name_tells_two_runs_of_a_task_apart():
    assert job_name('proj.src') != job_name('proj.src')


def test_job_name_takes_twelve_hex_of_a_new_uuid(monkeypatch):
    # 48 random bits, as a docker container's name has: two live runs share a name once in 2^48
    monkeypatch.setattr(k8.uuid, 'uuid4', lambda: k8.uuid.UUID('3fa9c1d27e40' + '0' * 20))
    assert job_name('proj.src') == 'rr-proj-src-3fa9c1d27e40'


@pytest.mark.parametrize(
    'text, expected',
    [
        ('proj.src', 'proj.src'),
        ('east_5565', 'east_5565'),
        ('x' * 63, 'x' * 63),
        ('', ''),
        ('...', ''),
        # Changed: at most 54 characters, then 8 hex of the whole id's sha256 (container-checks.test.js pins the same)
        ('host-a:5565', 'host-a_5565-7fbe1a96'),
        ('east:5565', 'east_5565-789c0f9c'),
        # A kept value never looks like a changed one: this is host-a:5565's value
        ('host-a_5565-7fbe1a96', 'host-a_5565-7fbe1a96-d649d93d'),
        ('east_5565-', 'east_5565-5f160c19'),
        ('a b/c', 'a_b_c-539138d5'),
        ('.hidden.', 'hidden-348b7a80'),
        ('x' * 70, 'x' * 54 + '-c71bd109'),
        ('x' * 63 + 'y' * 7, 'x' * 54 + '-6de36d0d'),
        ('x' * 62 + '..', 'x' * 54 + '-75685c1d'),
        ('x' * 53 + '.' + 'x' * 20, 'x' * 53 + '.-3d862e46'),
        ('a\U0001f600b', 'a_b-6fba5b2e'),
        ('a\ud800b', 'a_b-45e334b6'),
    ],
)
def test_label_value_fits_what_kubernetes_allows(text, expected):
    value = label_value(text)
    assert value == expected
    assert len(value) <= 63 and re.fullmatch(r'(([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9])?', value)


# ---------------------------------------------------------------------------
# prepare(): the startup sweep, the metrics look and the watch, once
# ---------------------------------------------------------------------------


async def test_prepare_sweeps_this_instances_leftovers_then_watches():
    cli = FakeKubectl()
    await _launcher(cli).prepare()
    assert cli.log == ['delete', 'get', 'watch']
    assert cli.call('delete').args == ['delete', 'jobs', '-l', SELECTOR, '--ignore-not-found', '--wait=false']
    # The request each reading makes, so a cluster that would refuse a reading refuses this one
    assert cli.call('get').args == ['get', '--raw', METRICS_PATH]
    assert cli.spawned == [
        [
            'get',
            'pods',
            '-l',
            SELECTOR,
            '--watch',
            '--output-watch-events',
            '-o',
            f'jsonpath={k8.WATCH_FORMAT}',
            # Nothing that changes kubectl's client config: inside a pod it would skip the
            # in-cluster settings and dial localhost:8080
        ]
    ]


def test_the_watch_prints_one_line_of_eight_fields_per_event():
    """Its type first (--output-watch-events wraps the pod in .object), then what a launch needs of its pod."""
    fields = k8.WATCH_FORMAT.removesuffix('{"\\n"}').split('|')
    assert fields == [
        '{.type}',
        '{.object.metadata.name}',
        '{.object.metadata.labels.job-name}',
        '{.object.status.phase}',
        '{.object.status.podIPs[*].ip}',
        '{.object.status.containerStatuses[?(@.name=="task")].state.terminated.exitCode}',
        '{.object.status.containerStatuses[?(@.name=="task")].state.waiting.reason}',
        '{.object.status.containerStatuses[?(@.name=="task")].state.terminated.reason}',
    ]
    # The look before a kill reads the same exit code; a sidecar listed first is not the task
    assert k8.EXIT_CODE_PATH == '.status.containerStatuses[?(@.name=="task")].state.terminated.exitCode'


async def test_prepare_runs_once_however_many_tasks_start():
    """The sweep never runs per task: it would delete the Jobs of running siblings.

    Starts that come while it runs wait for it, and later ones skip it.
    """
    cli = FakeKubectl()
    gate = asyncio.Event()
    original = cli.run

    async def run(args, *, stdin=None, check=True, timeout=None):
        """The fake kubectl, whose delete answers only once the gate opens."""
        result = await original(args, stdin=stdin, check=check, timeout=timeout)
        if args[0] == 'delete':
            await gate.wait()
        return result

    cli.run = run
    launcher = _launcher(cli)
    both = asyncio.gather(launcher.prepare(), launcher.start(_spec()), launcher.start(_spec()))
    for _ in range(3):
        await asyncio.sleep(0)
    assert cli.commands() == ['delete']
    gate.set()
    await both
    await launcher.start(_spec())
    assert len(cli.deletes('jobs')) == 1
    assert len(cli.watches) == 1


async def test_prepare_failure_is_raised_and_retried():
    """No cluster: every caller waiting on prepare() gets its error, and the next call sweeps again.

    Later calls wait for that retry, even when it began before the other
    callers had seen the failure: a second sweep would delete the Jobs of the
    tasks started meanwhile.
    """
    cli = FakeKubectl(delete=CliResult(1, '', 'Unable to connect to the server'))
    cli.responses['get jobs'] = CliResult(1, '', 'Unable to connect to the server')
    gate = asyncio.Event()
    original = cli.run

    async def run(args, *, stdin=None, check=True, timeout=None):
        """The fake kubectl, whose delete answers only once the gate opens."""
        if args[0] == 'delete':
            await gate.wait()
        return await original(args, stdin=stdin, check=check, timeout=timeout)

    cli.run = run
    launcher = _launcher(cli)

    async def prepare_then_retry():
        """The first caller, which tries again as soon as it fails, before the other callers see the failure."""
        try:
            await launcher.prepare()
        except K8sError as error:
            cli.responses['delete'] = CliResult(0, '', '')
            await launcher.prepare()
            return error

    callers = asyncio.gather(
        prepare_then_retry(), launcher.start(_spec()), launcher.start(_spec()), return_exceptions=True
    )
    for _ in range(3):
        await asyncio.sleep(0)
    gate.set()
    error, *others = await callers
    assert isinstance(error, K8sError) and 'Unable to connect' in str(error)
    assert all(other is error for other in others)
    await launcher.prepare()
    # One sweep that failed for all three (its delete, then its listing), then one sweep, the metrics and the watch
    assert cli.log == ['delete', 'get', 'delete', 'get', 'watch']


async def test_the_sweep_says_how_many_jobs_it_removed(monkeypatch):
    said = []
    monkeypatch.setattr(k8, 'debug', said.append)
    swept = (
        'job.batch "rr-old-1a2b3c" deleted from rocketride-tasks namespace\n'
        'job.batch "rr-older-4d5e6f" deleted from rocketride-tasks namespace\n'
    )
    await _launcher(FakeKubectl(delete=CliResult(0, swept, ''))).prepare()
    assert any('removed 2 job(s) left by an earlier run of host-a:5565' in line for line in said)


LEFTOVERS = CliResult(0, 'job.batch/rr-old-1a2b3c\njob.batch/rr-older-4d5e6f\n', '')


def _refused(args, stdin):
    """The cluster deletes one Job and refuses the other (an admission policy, say)."""
    return CliResult(
        1,
        'job.batch "rr-old-1a2b3c" deleted\n',
        'Error from server (Forbidden): jobs.batch "rr-older-4d5e6f" is forbidden: denied by policy',
    )


def _delete_timed_out(args, stdin):
    """The delete does not end in time."""
    raise K8sError('kubectl delete timed out after 60 s')


def _keeps_older(args, stdin):
    """One Job at a time: the cluster still refuses rr-older-4d5e6f."""
    if args[1] == 'job.batch/rr-older-4d5e6f':
        return CliResult(1, '', 'Error from server (Forbidden): denied by policy')
    return CliResult(0, f'{args[1]} deleted\n', '')


@pytest.mark.parametrize('delete_all', [_refused, _delete_timed_out], ids=['refused', 'timed-out'])
async def test_a_sweep_that_fails_deletes_job_by_job_and_the_start_goes_on(monkeypatch, delete_all):
    """One leftover the cluster keeps would otherwise fail prepare(), and so every start after it. The server's
    cleanup passes try again to delete it (#4352).
    """
    said, warned = [], []
    monkeypatch.setattr(k8, 'debug', said.append)
    monkeypatch.setattr(launcher_base, 'warning', warned.append)
    cli = FakeKubectl(delete=_keeps_older)
    cli.responses['delete jobs'] = delete_all
    cli.responses['get jobs'] = LEFTOVERS
    launcher = _launcher(cli)
    await launcher.start(_spec())
    assert [call.args for call in cli.calls[:4]] == [
        ['delete', 'jobs', '-l', SELECTOR, '--ignore-not-found', '--wait=false'],
        ['get', 'jobs', '-l', SELECTOR, '-o', 'name'],
        ['delete', 'job.batch/rr-old-1a2b3c', '--ignore-not-found', '--wait=false'],
        ['delete', 'job.batch/rr-older-4d5e6f', '--ignore-not-found', '--wait=false'],
    ]
    assert 'create' in cli.commands()
    (line,) = [line for line in said if 'job(s) left by an earlier run' in line]
    assert 'could not delete 1 of 2 job(s) left by an earlier run of host-a:5565' in line
    assert 'job.batch/rr-older-4d5e6f: Error from server (Forbidden): denied by policy' in line
    (line,) = warned
    assert 'job rr-older-4d5e6f was not removed (left by an earlier run: Error from server (Forbidden)' in line

    cli.responses['delete'] = CliResult(0, '', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    assert cli.deletes('job') == [['delete', 'job', 'rr-older-4d5e6f', '--ignore-not-found', '--wait=false']]


async def test_a_sweep_that_fails_then_deletes_every_job_says_how_many(monkeypatch):
    said = []
    monkeypatch.setattr(k8, 'debug', said.append)
    cli = FakeKubectl()
    cli.responses['delete jobs'] = _delete_timed_out
    cli.responses['get jobs'] = LEFTOVERS
    await _launcher(cli).prepare()
    assert any('removed 2 job(s) left by an earlier run of host-a:5565' in line for line in said)


async def test_a_job_delete_with_no_answer_ends_the_sweep(monkeypatch):
    """Each delete may wait a minute and every start waits for the sweep: after one with no answer, the rest wait, for
    the server's cleanup passes, as that one does.
    """
    said = []
    monkeypatch.setattr(k8, 'debug', said.append)
    cli = FakeKubectl(delete=_delete_timed_out)
    cli.responses['get jobs'] = CliResult(0, 'job.batch/rr-a\njob.batch/rr-b\njob.batch/rr-c\n', '')
    launcher = _launcher(cli)
    await launcher.start(_spec())
    assert [call.args[1] for call in cli.calls if call.args[0] == 'delete'] == ['jobs', 'job.batch/rr-a']
    assert 'create' in cli.commands()
    (line,) = [line for line in said if 'job(s) left by an earlier run' in line]
    assert 'could not delete 3 of 3 job(s) left by an earlier run of host-a:5565' in line
    assert 'job.batch/rr-a: kubectl delete timed out after 60 s' in line
    assert 'job.batch/rr-b: not tried; job.batch/rr-c: not tried' in line
    cli.responses['delete'] = CliResult(0, '', '')
    await _cleanup_pass(launcher)
    assert [args[2] for args in cli.deletes('job')] == ['rr-a', 'rr-b', 'rr-c']


async def test_a_missing_kubectl_is_named():
    cli = FakeKubectl()
    cli.spawn_error = FileNotFoundError('kubectl')
    with pytest.raises(K8sError, match='No usable kubectl for --runtime=k8s'):
        await _launcher(cli).prepare()


NO_METRICS_API = CliResult(1, '', 'Error from server (NotFound): the server could not find the requested resource')
NO_LIST_ROLE = CliResult(
    1,
    '',
    'Error from server (Forbidden): pods.metrics.k8s.io is forbidden: User "eas" cannot list resource "pods" '
    'in API group "metrics.k8s.io" in the namespace "rocketride-tasks"',
)


def _metrics_timed_out(args, stdin):
    """An API server that does not answer the metrics request."""
    raise K8sError('kubectl get timed out after 60 s')


def _no_kubectl(args, stdin):
    """The kubectl binary cannot be started any more."""
    raise FileNotFoundError(2, 'No such file or directory', 'kubectl')


def _unread(said):
    """What every engine says when the pods' CPU and memory cannot be read, with what kubectl said."""
    return (
        'the pod metrics (metrics.k8s.io) cannot be read: install metrics-server in the cluster, or grant list on '
        f'pods.metrics.k8s.io in namespace rocketride-tasks to the account kubectl uses ({said})'
    )


@pytest.mark.parametrize(
    'metrics, said',
    [
        (NO_METRICS_API, f'kubectl get failed (exit 1): {NO_METRICS_API.stderr}'),
        (NO_LIST_ROLE, f'kubectl get failed (exit 1): {NO_LIST_ROLE.stderr}'),
        (_metrics_timed_out, 'kubectl get timed out after 60 s'),
        (CliResult(0, '<html>502 Bad Gateway</html>', ''), 'kubectl get --raw answered no list of pods'),
        (CliResult(0, '[]', ''), 'kubectl get --raw answered no list of pods'),
        (CliResult(0, '{"items": "none"}', ''), 'kubectl get --raw answered no list of pods'),
        (CliResult(0, '{"items": {}}', ''), 'kubectl get --raw answered no list of pods'),
    ],
    ids=['no-metrics-api', 'no-list-role', 'timed-out', 'not-json', 'not-an-object', 'not-a-list', 'empty-object'],
)
async def test_a_hosted_engine_starts_no_task_whose_cpu_it_cannot_read(metrics, said):
    """Its CPU would read zero, and its bill with it: the start says how to give the cluster its metrics."""
    cli = FakeKubectl(metrics=metrics)
    with pytest.raises(K8sError) as refused:
        await _launcher(cli).start(_spec())
    assert str(refused.value) == f'A hosted engine bills a task by its CPU, and {_unread(said)}'
    assert 'create' not in cli.commands()
    assert cli.watches == []


@pytest.mark.parametrize(
    'listed',
    [
        {'kind': 'PodMetricsList', 'items': []},
        # Go writes a nil list as null; a reading takes null and a missing list as no pod listed
        {'kind': 'PodMetricsList', 'items': None},
        {'kind': 'PodMetricsList'},
        {'kind': 'PodMetricsList', 'items': [{'metadata': {'name': 'rr-x-abc'}, 'containers': []}]},
    ],
    ids=['no-pod-yet', 'null-items', 'no-items', 'a-pod'],
)
async def test_a_hosted_engine_that_can_read_the_cpu_starts_tasks(monkeypatch, listed):
    said = []
    monkeypatch.setattr(k8, 'warning', said.append)
    cli = FakeKubectl(metrics=CliResult(0, json.dumps(listed), ''))
    await _launcher(cli).start(_spec())
    assert 'create' in cli.commands()
    assert said == []


async def test_the_metrics_look_waits_for_an_answer_as_long_as_a_reading():
    """The look gives the API as long as a reading does: a slow API that still serves the readings is not refused."""
    cli = FakeKubectl()
    await _launcher(cli).prepare()
    (look,) = [call for call in cli.calls if call.args[:2] == ['get', '--raw']]
    assert look.timeout == 60.0


async def test_a_kubectl_that_cannot_run_at_the_metrics_look_is_named_as_such():
    """Not as missing metrics: installing metrics-server would not help."""
    cli = FakeKubectl(metrics=_no_kubectl)
    with pytest.raises(K8sError) as refused:
        await _launcher(cli).start(_spec())
    assert str(refused.value) == "No usable kubectl for --runtime=k8s: [Errno 2] No such file or directory: 'kubectl'"
    assert 'create' not in cli.commands()


async def test_another_engine_starts_tasks_without_waiting_for_the_metrics_look(monkeypatch):
    """Nobody is billed by the readings there: a metrics API with no answer holds up no start, then warns."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: False)
    said = []
    monkeypatch.setattr(k8, 'warning', said.append)
    cli = FakeKubectl(metrics=NO_METRICS_API)
    answer = asyncio.Event()
    original = cli.run

    async def run(args, *, stdin=None, check=True, timeout=None):
        """The fake kubectl, whose metrics API answers only once the test lets it."""
        if args[:2] == ['get', '--raw']:
            await answer.wait()
        return await original(args, stdin=stdin, check=check, timeout=timeout)

    cli.run = run
    launcher = _launcher(cli)
    await asyncio.wait_for(launcher.start(_spec()), timeout=5)
    assert 'create' in cli.commands()
    assert said == []
    answer.set()
    await asyncio.wait_for(launcher._metrics_look, timeout=5)
    assert said == [
        '[k8s] Tasks read zero CPU and memory: ' + _unread(f'kubectl get failed (exit 1): {NO_METRICS_API.stderr}')
    ]


async def test_another_engine_does_not_blame_the_metrics_for_a_kubectl_that_cannot_run(monkeypatch):
    """The start that needs kubectl names it; the look in the background ends quietly."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: False)
    said = []
    monkeypatch.setattr(k8, 'warning', said.append)
    launcher = _launcher(FakeKubectl(metrics=_no_kubectl))
    await launcher.prepare()
    await asyncio.wait_for(launcher._metrics_look, timeout=5)
    assert said == []


async def test_a_refusal_the_metrics_look_warned_of_is_not_warned_of_again_by_a_reading(monkeypatch):
    """One cause, one warning: a reading that fails as the look did says nothing more (#4537)."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: False)
    said = []
    monkeypatch.setattr(k8, 'warning', said.append)
    launcher = _launcher(FakeKubectl(metrics=NO_METRICS_API))
    await launcher.prepare()
    await asyncio.wait_for(launcher._metrics_look, timeout=5)
    assert await K8sMetricsSampler(launcher.pod_metrics, 'rr-x-abc', launcher._cli).sample() is None
    assert said == [
        '[k8s] Tasks read zero CPU and memory: ' + _unread(f'kubectl get failed (exit 1): {NO_METRICS_API.stderr}')
    ]


async def test_a_hosted_engine_starts_tasks_once_the_cluster_has_its_metrics():
    """No restart: the next start looks again, and finds the metrics server installed meanwhile."""
    cli = FakeKubectl(metrics=NO_METRICS_API)
    launcher = _launcher(cli)
    with pytest.raises(K8sError, match=r'metrics\.k8s\.io'):
        await launcher.start(_spec())
    cli.responses['get --raw'] = CliResult(0, '{"kind": "PodMetricsList", "items": []}', '')
    await launcher.start(_spec())
    assert cli.log[:6] == ['delete', 'get', 'delete', 'get', 'watch', 'create']


async def test_a_reading_that_fails_after_a_check_was_answered_is_warned_of(monkeypatch):
    """The refusal of a start that failed is gone once a later start's check is answered: a reading's failure is new."""
    said = []
    monkeypatch.setattr(k8, 'warning', said.append)
    cli = FakeKubectl(metrics=NO_METRICS_API)
    launcher = _launcher(cli)
    with pytest.raises(K8sError, match=r'metrics\.k8s\.io'):
        await launcher.start(_spec())
    cli.responses['get --raw'] = CliResult(0, '{"kind": "PodMetricsList", "items": []}', '')
    await launcher.start(_spec())
    cli.responses['get --raw'] = NO_METRICS_API
    assert await K8sMetricsSampler(launcher.pod_metrics, 'rr-x-abc', launcher._cli).sample() is None
    assert [line for line in said if 'cannot be listed' in line] == [
        f'[k8s] the pod metrics cannot be listed, tasks read no CPU or memory: kubectl get failed (exit 1): '
        f'{NO_METRICS_API.stderr}'
    ]


# ---------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------


async def test_manifest_is_a_job_that_never_retries():
    cli = FakeKubectl()
    await _launcher(cli, ttl='300').start(_spec())
    create = cli.call('create')
    assert create.args == ['create', '-f', '-']
    manifest = cli.manifest()
    assert (manifest['apiVersion'], manifest['kind']) == ('batch/v1', 'Job')
    assert manifest['spec']['backoffLimit'] == 0
    assert manifest['spec']['ttlSecondsAfterFinished'] == 300
    assert manifest['spec']['template']['spec']['restartPolicy'] == 'Never'


async def test_manifest_labels_are_cut_and_the_values_kept_in_annotations():
    cli = FakeKubectl()
    await _launcher(cli).start(_spec(task_id='u1.proj src'))
    metadata = cli.manifest()['metadata']
    labels = {'rocketride.task': 'u1.proj_src-ef9c7796', 'rocketride.eas': 'host-a_5565-7fbe1a96'}
    assert re.fullmatch(r'rr-u1-proj-src-[0-9a-f]{12}', metadata['name'])
    assert metadata['labels'] == labels
    assert metadata['annotations'] == {'rocketride.task-id': 'u1.proj src', 'rocketride.eas-instance': 'host-a:5565'}
    # The pod carries them too: the watch and the sweep select by them
    assert cli.manifest()['spec']['template']['metadata']['labels'] == labels


async def test_manifest_carries_the_isolation():
    cli = FakeKubectl()
    await _launcher(cli).start(_spec())
    pod = cli.manifest()['spec']['template']['spec']
    assert pod['automountServiceAccountToken'] is False
    # Or the addresses of the namespace's services land in the task's environment
    assert pod['enableServiceLinks'] is False
    assert pod['securityContext'] == {
        'runAsNonRoot': True,
        'runAsUser': 1000,
        'runAsGroup': 1000,
        'seccompProfile': {'type': 'RuntimeDefault'},
    }
    assert cli.container()['securityContext'] == {
        'allowPrivilegeEscalation': False,
        'capabilities': {'drop': ['ALL']},
    }


async def test_manifest_stdin_is_open_once_and_never_a_tty():
    """Without stdin --autoterm ends the run at once; a tty would make its close a hangup, not EOF."""
    cli = FakeKubectl()
    await _launcher(cli).start(_spec())
    container = cli.container()
    assert container['name'] == 'task'
    assert (container['stdin'], container['stdinOnce'], container['tty']) == (True, True, False)


async def test_manifest_image_and_resources():
    cli = FakeKubectl()
    await _launcher(cli, image_pull_policy='Never').start(_spec())
    container = cli.container()
    assert (container['image'], container['imagePullPolicy']) == ('rocketride/node:3.4.0', 'Never')
    assert container['resources'] == {
        'requests': {'memory': '256Mi', 'cpu': '100m'},
        'limits': {'memory': '2Gi', 'cpu': '1'},
    }


async def test_manifest_limits_the_disk_only_when_configured():
    cli = FakeKubectl()
    await _launcher(cli, ephemeral_storage='4Gi').start(_spec())
    assert cli.container()['resources']['limits'] == {'memory': '2Gi', 'cpu': '1', 'ephemeral-storage': '4Gi'}


async def test_a_job_with_custom_nodes_has_limits_of_its_own():
    """Memory, disk and a longest lifetime, unless the operator set them; 0 is for one that is always on."""
    cli = FakeKubectl()
    await _launcher(cli).start(_spec(custom_nodes=True))
    assert cli.container()['resources']['limits'] == {'memory': '1Gi', 'cpu': '1', 'ephemeral-storage': '2Gi'}
    assert cli.container()['args'][6:10] == ['timeout', '--signal=KILL', '86400', './engine']
    # The cluster's own limit comes after the task's
    assert cli.manifest()['spec']['activeDeadlineSeconds'] == 86400 + 120
    environment = cli.task_environment()
    assert (environment['_JAVA_OPTIONS'], environment['RR_CUSTOM_NODES']) == ('-Xmx460m', '1')

    always_on = FakeKubectl()
    await _launcher(always_on, max_lifetime='0').start(_spec(custom_nodes=True))
    ordinary = FakeKubectl()
    await _launcher(ordinary).start(_spec())
    for unlimited in (always_on, ordinary):
        assert unlimited.container()['args'][6] == './engine'
        assert 'activeDeadlineSeconds' not in unlimited.manifest()['spec']
    assert not {'_JAVA_OPTIONS', 'RR_CUSTOM_NODES'} & set(ordinary.task_environment())


async def test_manifest_places_the_pod_only_when_configured():
    toleration = {'key': 'dedicated', 'operator': 'Equal', 'value': 'tasks', 'effect': 'NoSchedule'}
    cli = FakeKubectl()
    await _launcher(
        cli,
        node_selector='pool=tasks, zone=a',
        tolerations=json.dumps([toleration]),
        node='node-7',
        runtime_class='gvisor',
    ).start(_spec())
    pod = cli.manifest()['spec']['template']['spec']
    assert pod['nodeSelector'] == {'pool': 'tasks', 'zone': 'a'}
    assert pod['tolerations'] == [toleration]
    assert pod['nodeName'] == 'node-7'
    assert pod['runtimeClassName'] == 'gvisor'

    plain = FakeKubectl()
    await _launcher(plain).start(_spec())
    assert not {'nodeSelector', 'tolerations', 'nodeName', 'runtimeClassName'} & set(
        plain.manifest()['spec']['template']['spec']
    )


async def test_manifest_pod_asks_node_autoscalers_to_leave_it():
    """An evicted pod is never made again: Karpenter and Cluster Autoscaler read these on the pod, not on the Job."""
    cli = FakeKubectl()
    await _launcher(cli).start(_spec())
    assert cli.manifest()['spec']['template']['metadata']['annotations'] == {
        'karpenter.sh/do-not-disrupt': 'true',
        'cluster-autoscaler.kubernetes.io/safe-to-evict': 'false',
        'rocketride.start-timeout': '120',
    }


async def test_manifest_pod_annotations_add_to_the_defaults_and_replace_them():
    """The operator's annotations win over the defaults, but not over the start timeout every engine's sweep reads."""
    cli = FakeKubectl()
    annotations = {'karpenter.sh/do-not-disrupt': '8h', 'team': 'ingest', 'rocketride.start-timeout': '1'}
    await _launcher(cli, pod_annotations=json.dumps(annotations), start_timeout='45').start(_spec())
    assert cli.manifest()['spec']['template']['metadata']['annotations'] == {
        'karpenter.sh/do-not-disrupt': '8h',
        'cluster-autoscaler.kubernetes.io/safe-to-evict': 'false',
        'team': 'ingest',
        'rocketride.start-timeout': '45',
    }


async def test_manifest_holds_no_environment_value_and_no_task_file():
    """Nothing of a task is stored in the cluster: both travel on the attach's stdin."""
    cli = FakeKubectl()
    await _launcher(cli).start(_spec())
    text = cli.call('create').stdin.decode()
    assert 'env' not in cli.container() and 'envFrom' not in cli.container()
    assert 'volumes' not in cli.manifest()['spec']['template']['spec']
    for secret in ('sk-secret', 's3cr3t', 'line one'):
        assert secret not in text


def test_bootstrap_is_the_pinned_script():
    assert BOOTSTRAP == PINNED_BOOTSTRAP


def test_bootstrap_unpacks_privately_and_gives_the_engine_the_images_umask():
    """What arrives is the owner's alone; what the task writes afterwards is as under docker."""
    lines = BOOTSTRAP.split('\n')
    assert lines.index('umask 077') < next(i for i, line in enumerate(lines) if 'tar -xf' in line)
    assert lines[-2:] == ['umask 022', 'exec "$@"']


async def test_command_is_the_bootstrap_then_the_engine():
    """The docker runtime's argv after the bootstrap's own: --hosted and --shared-host, the port fixed."""
    cli = FakeKubectl()
    await _launcher(cli, start_timeout='90').start(_spec(shared_host=True))
    container = cli.container()
    # The image's entrypoint (tini) runs it, as under docker: a `command` would replace it
    assert 'command' not in container
    command = container['args']
    assert command[:4] == ['sh', '-c', BOOTSTRAP.replace('$', '$$'), 'rr-task']
    # How many bytes of stdin are the start stream, and how long the pod waits for them
    assert command[4:6] == [str(len(cli.attach_process.stdin.written)), '90']
    assert command[6:] == [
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
        '--modelserver=eas-host:5590',
        '--threads=2',
        '--dumps',
        '--trace=debugOut',
    ]


async def test_every_dollar_in_the_command_is_doubled():
    """Kubernetes turns $$ into $ and expands $(NAME) in a command: doubled, both arrive as written."""
    cli = FakeKubectl()
    await _launcher(cli).start(_spec(args=['--name=$(HOME)', '--cost=5$']))
    command = cli.container()['args']
    assert command[-2:] == ['--name=$$(HOME)', '--cost=5$$']
    assert not any('$' in element.replace('$$', '') for element in command)
    assert double_dollars(['a$b', '$$', 'plain']) == ['a$$b', '$$$$', 'plain']


# ---------------------------------------------------------------------------
# The start stream
# ---------------------------------------------------------------------------


def test_payload_is_the_task_file_and_the_environment_both_private():
    archive = tarfile.open(fileobj=io.BytesIO(payload_tar(b'{"a": 1}', {'LANG': 'C.UTF-8'}, {})))
    task, env = archive.getmembers()
    assert (task.name, env.name) == ('task.json', '.rr-env')
    for member in (task, env):
        assert (member.uid, member.gid, member.mode) == (1000, 1000, 0o600)
        assert member.isfile()
    assert archive.extractfile(task).read() == b'{"a": 1}'
    assert archive.extractfile(env).read() == b'export LANG=C.UTF-8\n'


def test_payload_has_no_member_for_the_root(tmp_path):
    """Unpacking ./ would change /opt/data itself."""
    (tmp_path / 'a.txt').write_bytes(b'a')
    archive = tarfile.open(fileobj=io.BytesIO(payload_tar(b'{}', {}, {'RR_MOCK': str(tmp_path)})))
    assert not [name for name in archive.getnames() if name in ('', '.', './') or name.startswith(('/', './', '..'))]


def test_env_file_keeps_every_value_literal():
    """Quotes, $, backticks and line breaks reach the task as they are: a shell reads back what went in."""
    env = {
        'PLAIN': 'value',
        'EMPTY': '',
        'SPACED': 'two words',
        'TRICKY': 'line one\nit\'s "quoted" $HOME `id` $(id) \\ end',
    }
    text = env_file(env).decode()
    assert text.count('export ') == len(env)
    assert dict(word.split('=', 1) for word in shlex.split(text) if word != 'export') == env


def test_env_file_leaves_out_a_name_the_shell_cannot_hold():
    text = env_file({'GOOD_1': 'a', 'ProgramFiles(x86)': 'b', '1BAD': 'c', 'A B': 'd', 'X;rm -rf /': 'e'}).decode()
    assert text == 'export GOOD_1=a\n'


def test_k8s_mounts_refuses_a_host_only_name_in_any_spelling(tmp_path):
    """
    A variable that describes the engine's host is refused for k8s.mounts in any spelling.

    The refusal is what stops a host directory being copied into every task pod
    with the variable pointed at it. A spelling must not get round it: an
    operator who writes the name in lower case means the same variable.
    """
    launcher = _launcher(mounts='hf_home')
    spec = _spec(env={'hf_home': str(tmp_path)})

    with pytest.raises(K8sError, match='describes the engine host') as refused:
        launcher.mounted_directories(spec)

    # Named as the operator wrote it, so they can find it in their own settings
    assert 'hf_home' in str(refused.value)


def test_a_host_only_name_in_another_spelling_stays_out_of_a_pod(tmp_path):
    """The pod's environment leaves it out too: one rule, both launchers."""
    launcher = _launcher()
    spec = _spec(env={'hf_home': str(tmp_path), 'Xdg_Cache_Home': str(tmp_path), 'LANG': 'C.UTF-8'})

    env = launcher.task_env(spec, {})

    assert 'hf_home' not in env
    assert 'Xdg_Cache_Home' not in env
    assert env['LANG'] == 'C.UTF-8'


def test_unmounted_rr_mock_stays_out_of_a_pod_and_mounted_rr_mock_uses_pod_path(tmp_path):
    """Unmounted RR_MOCK carries a host path and is dropped; naming it in k8s.mounts puts the pod path in task_env."""
    mocks = tmp_path / 'mocks'
    mocks.mkdir()
    spec = _spec(env={'RR_MOCK': str(mocks), 'rr_mock': str(mocks), 'LANG': 'C.UTF-8'})

    unmounted_env = _launcher().task_env(spec, {})
    assert 'RR_MOCK' not in unmounted_env
    assert 'rr_mock' not in unmounted_env
    assert unmounted_env['LANG'] == 'C.UTF-8'

    mounted_launcher = _launcher(mounts='RR_MOCK')
    mounted_spec = _spec(env={'RR_MOCK': str(mocks), 'LANG': 'C.UTF-8'})
    directories, overrides = mounted_launcher.mounted_directories(mounted_spec)
    assert directories == {'RR_MOCK': str(mocks)}
    mounted_env = mounted_launcher.task_env(mounted_spec, overrides)
    assert mounted_env['RR_MOCK'] == '/opt/data/mounts/RR_MOCK'
    assert mounted_env['LANG'] == 'C.UTF-8'


def test_payload_carries_the_mounted_directories(tmp_path):
    mocks = tmp_path / 'mocks'
    (mocks / 'pkg' / 'deep').mkdir(parents=True)
    (mocks / 'empty').mkdir()
    (mocks / 'a.py').write_bytes(b'a = 1\n')
    (mocks / 'pkg' / 'deep' / 'b.bin').write_bytes(b'\x00\x01' * 300)
    archive = tarfile.open(fileobj=io.BytesIO(payload_tar(b'{}', {}, {'RR_MOCK': str(mocks)})))
    assert archive.getnames() == [
        'task.json',
        'mounts/RR_MOCK',
        'mounts/RR_MOCK/a.py',
        'mounts/RR_MOCK/empty',
        'mounts/RR_MOCK/pkg',
        'mounts/RR_MOCK/pkg/deep',
        'mounts/RR_MOCK/pkg/deep/b.bin',
        # Last: the bootstrap starts the engine only once it has arrived
        '.rr-env',
    ]
    assert archive.getmember('mounts/RR_MOCK/empty').isdir()
    assert archive.extractfile('mounts/RR_MOCK/a.py').read() == b'a = 1\n'
    assert archive.extractfile('mounts/RR_MOCK/pkg/deep/b.bin').read() == b'\x00\x01' * 300


def test_payload_leaves_out_a_linked_file(tmp_path):
    """A link can lead out of the directory: what it points at must not reach the pod."""
    mocks = tmp_path / 'mocks'
    mocks.mkdir()
    (mocks / 'a.py').write_bytes(b'a = 1\n')
    (mocks / 'c.py').write_bytes(b'c = 3\n')
    (tmp_path / 'secret').write_bytes(b'not for the pod')
    try:
        os.symlink(tmp_path / 'secret', mocks / 'b.py')
    except (OSError, NotImplementedError):
        pytest.skip('this host cannot make a symlink')
    archive = tarfile.open(fileobj=io.BytesIO(payload_tar(b'{}', {}, {'RR_MOCK': str(mocks)})))
    assert archive.getnames()[1:-1] == [
        'mounts/RR_MOCK',
        'mounts/RR_MOCK/a.py',
        'mounts/RR_MOCK/c.py',
    ]


@pytest.mark.skipif(sys.platform != 'win32', reason='a junction is a Windows link to a directory')
def test_payload_leaves_out_a_directory_junction(tmp_path):
    """A junction can lead out of the directory as a link does: what it leads to must not reach the pod."""
    import _winapi

    mocks = tmp_path / 'mocks'
    mocks.mkdir()
    (mocks / 'a.py').write_bytes(b'a = 1\n')
    (tmp_path / 'elsewhere').mkdir()
    (tmp_path / 'elsewhere' / 'secret').write_bytes(b'not for the pod')
    _winapi.CreateJunction(str(tmp_path / 'elsewhere'), str(mocks / 'linked'))
    archive = tarfile.open(fileobj=io.BytesIO(payload_tar(b'{}', {}, {'RR_MOCK': str(mocks)})))
    assert archive.getnames()[1:-1] == ['mounts/RR_MOCK', 'mounts/RR_MOCK/a.py']


def test_payload_leaves_out_a_file_swapped_for_a_link_after_its_look(tmp_path, monkeypatch):
    """A file replaced by a link between the look and the open: what the link points at must not reach the pod."""
    mocks = tmp_path / 'mocks'
    mocks.mkdir()
    (mocks / 'a.py').write_bytes(b'a = 1\n')
    (mocks / 'b.py').write_bytes(b'b = 2\n')
    (tmp_path / 'secret').write_bytes(b'not for the pod')
    try:
        os.symlink(tmp_path / 'secret', tmp_path / 'probe')
    except (OSError, NotImplementedError):
        pytest.skip('this host cannot make a symlink')
    real_stat, swapped = os.stat, []

    def look_then_swap(path, *args, **kwargs):
        """The first look at b.py sees the file; right after it, b.py becomes a link."""
        seen = real_stat(path, *args, **kwargs)
        if os.path.basename(path) == 'b.py' and not swapped:
            swapped.append(path)
            os.remove(path)
            os.symlink(tmp_path / 'secret', path)
        return seen

    monkeypatch.setattr(k8.os, 'stat', look_then_swap)
    data = payload_tar(b'{}', {}, {'RR_MOCK': str(mocks)})
    monkeypatch.undo()
    assert swapped
    assert b'not for the pod' not in data
    archive = tarfile.open(fileobj=io.BytesIO(data))
    assert archive.getnames()[1:-1] == ['mounts/RR_MOCK', 'mounts/RR_MOCK/a.py']


def test_payload_leaves_out_a_file_removed_after_its_look(tmp_path, monkeypatch):
    """A file removed between the look and the open is left out, as one removed before the look: the start goes on."""
    mocks = tmp_path / 'mocks'
    mocks.mkdir()
    (mocks / 'a.py').write_bytes(b'a = 1\n')
    (mocks / 'b.py').write_bytes(b'b = 2\n')
    real_stat, removed = os.stat, []

    def look_then_remove(path, *args, **kwargs):
        """The first look at b.py sees the file; right after it, b.py is removed."""
        seen = real_stat(path, *args, **kwargs)
        if os.path.basename(path) == 'b.py' and not removed:
            removed.append(path)
            os.remove(path)
        return seen

    monkeypatch.setattr(k8.os, 'stat', look_then_remove)
    data = payload_tar(b'{}', {}, {'RR_MOCK': str(mocks)})
    monkeypatch.undo()
    assert removed
    archive = tarfile.open(fileobj=io.BytesIO(data))
    assert archive.getnames()[1:-1] == ['mounts/RR_MOCK', 'mounts/RR_MOCK/a.py']


def test_payload_refuses_a_directory_it_cannot_list(tmp_path, monkeypatch):
    """os.walk would skip it without a word, and the task get part of the mount; one removed meanwhile is left out."""
    mocks = tmp_path / 'mocks'
    (mocks / 'gone').mkdir(parents=True)
    (mocks / 'a.py').write_bytes(b'a = 1\n')
    real_scandir = os.scandir

    def unlistable(path):
        """'locked' cannot be listed, as after chmod 000 (root and Windows ignore it); 'gone' was removed meanwhile."""
        name = os.path.basename(path)
        if name == 'locked':
            raise PermissionError(13, 'Permission denied', path)
        if name == 'gone':
            raise FileNotFoundError(2, 'No such file or directory', path)
        return real_scandir(path)

    monkeypatch.setattr(k8.os, 'scandir', unlistable)
    archive = tarfile.open(fileobj=io.BytesIO(payload_tar(b'{}', {}, {'RR_MOCK': str(mocks)})))
    assert archive.getnames()[1:-1] == ['mounts/RR_MOCK', 'mounts/RR_MOCK/a.py']
    (mocks / 'locked').mkdir()
    with pytest.raises(K8sError, match='cannot be read') as refused:
        payload_tar(b'{}', {}, {'RR_MOCK': str(mocks)})
    monkeypatch.undo()
    assert os.path.join(str(mocks), 'locked') in str(refused.value)
    # The mount itself gone by the walk: the variable would point at nothing in the pod
    with pytest.raises(K8sError, match='cannot be read'):
        payload_tar(b'{}', {}, {'RR_MOCK': str(mocks / 'missing')})


def test_payload_refuses_directories_over_the_limit(tmp_path, monkeypatch):
    """They travel in the start stream of every task, so their size is capped."""
    monkeypatch.setattr(k8, 'CONST_MOUNT_SIZE_LIMIT', 2 * 2**20)
    for name in ('one', 'two'):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'blob').write_bytes(b'x' * (2**20 + 1))
    payload_tar(b'{}', {}, {'ONE': str(tmp_path / 'one')})
    with pytest.raises(K8sError, match='more than 2 MiB'):
        payload_tar(b'{}', {}, {'ONE': str(tmp_path / 'one'), 'TWO': str(tmp_path / 'two')})


def test_payload_refuses_a_file_that_grew_after_its_size_was_looked_up(tmp_path, monkeypatch):
    """The file is bigger when it is read than its look said a moment before: what is read counts."""
    monkeypatch.setattr(k8, 'CONST_MOUNT_SIZE_LIMIT', 2**20)
    blob = tmp_path / 'blob'
    blob.write_bytes(b'x')
    real_stat, grown = os.stat, []

    def look_then_grow(path, *args, **kwargs):
        """The look sees one byte; right after it, the file grows past the limit."""
        seen = real_stat(path, *args, **kwargs)
        if os.path.basename(path) == 'blob' and not grown:
            grown.append(path)
            blob.write_bytes(b'x' * (2**20 + 1))
        return seen

    monkeypatch.setattr(k8.os, 'stat', look_then_grow)
    with pytest.raises(K8sError, match='more than 1 MiB'):
        payload_tar(b'{}', {}, {'ONE': str(tmp_path)})
    monkeypatch.undo()
    assert grown


def test_payload_charges_each_member_header(tmp_path, monkeypatch):
    """Every directory and file takes a 512-byte header in the stream, an empty one too."""
    monkeypatch.setattr(k8, 'CONST_MOUNT_SIZE_LIMIT', 4 * 512)
    for name in ('a', 'b', 'c'):
        (tmp_path / name).write_bytes(b'')
    payload_tar(b'{}', {}, {'ONE': str(tmp_path)})
    (tmp_path / 'd').write_bytes(b'')
    with pytest.raises(K8sError, match='k8s.mounts'):
        payload_tar(b'{}', {}, {'ONE': str(tmp_path)})


def test_the_limit_on_mounted_directories_is_16_mib():
    assert k8.CONST_MOUNT_SIZE_LIMIT == 16 * 1024 * 1024


@pytest.mark.skipif(sys.platform != 'linux', reason='the bootstrap runs in a Linux pod; macOS has no timeout(1)')
@pytest.mark.full
def test_bootstrap_unpacks_the_start_stream_and_removes_the_environment_file(tmp_path):
    """The bootstrap runs to the engine; the task file stays in the data directory, the environment file does not."""
    import subprocess

    data = tmp_path / 'data'
    data.mkdir()
    payload = payload_tar(b'{}', {}, {})
    script = BOOTSTRAP.replace(k8.CONST_CONTAINER_DATA_PATH, shlex.quote(str(data)))

    done = subprocess.run(
        ['sh', '-c', script, 'rr-task', str(len(payload)), '30', 'true'], input=payload, capture_output=True
    )

    assert done.returncode == 0, done.stderr
    assert sorted(os.listdir(data)) == ['task.json']


async def test_task_file_and_environment_go_in_on_the_attach_stdin():
    cli = FakeKubectl()
    await _launcher(cli).start(_spec())
    assert cli.payload().extractfile('task.json').read() == _spec().task_file
    env = cli.task_environment()
    assert env['OPENAI_API_KEY'] == 'sk-secret'
    assert env['MULTI'] == 'line one\nline two'


async def test_uv_offline_true_has_a_task_install_its_packages_offline():
    """Turned on, UV_OFFLINE=1 is in the start stream, whether the engine passed another value or none."""
    cli = FakeKubectl()
    await _launcher(cli, uv_offline='true').start(_spec(env={**_spec().env, 'UV_OFFLINE': '0'}))
    assert cli.task_environment()['UV_OFFLINE'] == '1'

    untold = FakeKubectl()
    await _launcher(untold, uv_offline='true').start(_spec())
    assert untold.task_environment()['UV_OFFLINE'] == '1'


async def test_a_task_consults_the_index_by_default():
    """By default the launcher sets no UV_OFFLINE: the pod gets the engine's own value, if it passes one."""
    told = FakeKubectl()
    await _launcher(told).start(_spec(env={**_spec().env, 'UV_OFFLINE': '0'}))
    assert told.task_environment()['UV_OFFLINE'] == '0'

    untold = FakeKubectl()
    await _launcher(untold).start(_spec())
    assert 'UV_OFFLINE' not in untold.task_environment()


async def test_uv_offline_false_leaves_the_engines_own_choice():
    """Turned off, the launcher sets nothing: the pod gets the engine's UV_OFFLINE, if it passes one."""
    told = FakeKubectl()
    await _launcher(told, uv_offline='false').start(_spec(env={**_spec().env, 'UV_OFFLINE': '0'}))
    assert told.task_environment()['UV_OFFLINE'] == '0'

    untold = FakeKubectl()
    await _launcher(untold, uv_offline='false').start(_spec())
    assert 'UV_OFFLINE' not in untold.task_environment()


async def test_host_only_variables_stay_out():
    spec = _spec()
    # Every home and model-cache name task_home knows: a pod keeps the image's home
    spec.env.update({name: f'/home/eas/{name}' for name in _LAUNCH_HOME_NAMES})
    # Other host paths, one of each kind, and an index URL, which passes. Not PROGRAMFILES(X86): the
    # shell cannot hold that name, so env_file leaves it out whatever the filter says
    host_paths = (
        'PROGRAMDATA',
        'PYTHONUSERBASE',
        'UV_TOOL_DIR',
        'PIP_TARGET',
        'RR_CRASHDB_DIR',
        'HF_DATASETS_EXTRACTED_DATASETS_PATH',
        'TORCH_COMPILE_DEBUG_DIR',
        'CUDA_PATH',
        'CUDA_PATH_V12_4',
    )
    spec.env.update({name: f'/host/{name}' for name in host_paths})
    spec.env['PIP_INDEX_URL'] = 'https://pypi.example.com/simple'
    spec.env['UV_NO_CACHE'] = '1'
    cli = FakeKubectl()
    await _launcher(cli).start(spec)
    env = cli.task_environment()
    for host_only in ('PATH', 'HOME', 'UV_CACHE_DIR', 'UV_NO_CACHE', 'XDG_CACHE_HOME'):
        assert host_only not in env
    assert [name for name in _LAUNCH_HOME_NAMES if name in env] == []
    assert [name for name in host_paths if name in env] == []
    assert env['PIP_INDEX_URL'] == 'https://pypi.example.com/simple'
    assert env['LANG'] == 'C.UTF-8'


async def test_a_variable_named_in_mounts_travels_and_points_at_its_copy(tmp_path):
    (tmp_path / 'mock.py').write_bytes(b'mock = True\n')
    spec = _spec()
    spec.env['RR_MOCK'] = str(tmp_path)
    cli = FakeKubectl()
    await _launcher(cli, mounts='RR_MOCK').start(spec)
    assert cli.payload().extractfile('mounts/RR_MOCK/mock.py').read() == b'mock = True\n'
    assert cli.task_environment()['RR_MOCK'] == '/opt/data/mounts/RR_MOCK'


POD_ENV_DIR = '/opt/rocketride/envs/7'


async def test_a_pod_is_told_its_launch_folder_and_looks_for_its_nodes_there(monkeypatch, tmp_path):
    """A server with no node sources: RR_ENV_DIR is in the start stream, --nodes=<env dir>/nodes ahead of the pipeline's."""
    # The pod's command line is the docker runtime's, which asks the engine for its node sources
    monkeypatch.setattr(docker_runtime, 'nodesSourceDir', lambda: '')
    cli = FakeKubectl()
    # Neither the engine's environment nor a mount names the folder: the runtime does, last
    env = {**_spec().env, 'RR_ENV_DIR': str(tmp_path)}
    spec = _spec(env_dir=POD_ENV_DIR, env=env, args=['--nodes=/pipe'])

    await _launcher(cli, mounts='RR_ENV_DIR').start(spec)

    assert cli.task_environment()['RR_ENV_DIR'] == POD_ENV_DIR
    argv = cli.container()['args']
    assert [a for a in argv if a.startswith('--nodes=')] == [f'--nodes={POD_ENV_DIR}/nodes', '--nodes=/pipe']
    # The pod makes its folder itself: nothing is made on the server's host
    assert os.listdir(tmp_path) == []


async def test_a_pod_of_a_server_with_node_sources_is_passed_no_nodes_folder_and_still_its_launch_folder(monkeypatch):
    """A pod cannot see the server's sources, so it is passed none, as before; RR_ENV_DIR is still set."""
    monkeypatch.setattr(docker_runtime, 'nodesSourceDir', lambda: '/repo/nodes/src/nodes')
    cli = FakeKubectl()

    await _launcher(cli).start(_spec(env_dir=POD_ENV_DIR))

    assert cli.task_environment()['RR_ENV_DIR'] == POD_ENV_DIR
    assert not [a for a in cli.container()['args'] if a.startswith('--nodes=')]


async def test_a_pod_launch_without_a_folder_is_started_as_before(monkeypatch):
    monkeypatch.setattr(docker_runtime, 'nodesSourceDir', lambda: '')
    cli = FakeKubectl()

    await _launcher(cli).start(_spec())

    assert 'RR_ENV_DIR' not in cli.task_environment()
    assert not [a for a in cli.container()['args'] if a.startswith('--nodes=')]


async def test_a_variable_not_named_in_mounts_stays_a_host_path(tmp_path):
    """Unmounted RR_MOCK does not leak its host path; other unmounted env vars are not copied into the payload."""
    spec = _spec()
    spec.env['RR_MOCK'] = str(tmp_path)
    spec.env['CUSTOM_DATA'] = str(tmp_path)
    cli = FakeKubectl()
    await _launcher(cli).start(spec)
    assert cli.payload().getnames() == ['task.json', '.rr-env']
    assert 'RR_MOCK' not in cli.task_environment()
    assert cli.task_environment()['CUSTOM_DATA'] == str(tmp_path)


async def test_a_mount_whose_directory_is_missing_stops_the_task(tmp_path):
    """The host path would reach the task unchanged: the start fails before create, naming the variable."""
    spec = _spec()
    spec.env['RR_MOCK'] = str(tmp_path / 'missing')
    cli = FakeKubectl()
    with pytest.raises(K8sError, match='RR_MOCK is copied'):
        await _launcher(cli, mounts='RR_MOCK').start(spec)
    assert 'create' not in cli.commands()


@pytest.mark.parametrize('name', ['HOME', 'PATH', 'PYTHONHOME', 'XDG_CONFIG_HOME', 'EASYOCR_MODULE_PATH'])
async def test_a_mount_cannot_name_a_variable_of_the_engine_host(tmp_path, name):
    """Its copy would replace the image's own value of it, even when it names one directory."""
    spec = _spec()
    spec.env[name] = str(tmp_path)
    cli = FakeKubectl()
    with pytest.raises(K8sError, match=f'{name} cannot be copied'):
        await _launcher(cli, mounts=f'RR_MOCK,{name}').start(spec)
    assert 'create' not in cli.commands()


async def test_directories_over_the_limit_are_refused_before_anything_is_created(tmp_path, monkeypatch):
    monkeypatch.setattr(k8, 'CONST_MOUNT_SIZE_LIMIT', 10)
    (tmp_path / 'blob').write_bytes(b'x' * 11)
    spec = _spec()
    spec.env['RR_MOCK'] = str(tmp_path)
    cli = FakeKubectl()
    with pytest.raises(K8sError, match='k8s.mounts'):
        await _launcher(cli, mounts='RR_MOCK').start(spec)
    assert 'create' not in cli.commands()


# ---------------------------------------------------------------------------
# The order of a start
# ---------------------------------------------------------------------------


async def test_start_creates_waits_attaches_and_only_then_sends():
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    assert cli.log == ['delete', 'get', 'watch', 'create', 'attach', 'write', 'drain', 'port-forward']
    assert cli.attached == [['attach', '-i', '-q', '-c', 'task', cli.pod]]
    assert launch.process is cli.attach_process
    assert launch.pid == 777


async def test_attach_waits_for_the_watch_to_show_the_pod_running():
    """An attach does not wait: on a pod still being created it fails with 'container task not found'."""
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', ''), ('Pending', '10.1.0.7', '', 'ContainerCreating')]
    starting = asyncio.ensure_future(_launcher(cli).start(_spec()))
    while 'create' not in cli.log and not starting.done():
        await asyncio.sleep(0)
    assert 'create' in cli.log, starting.exception()
    await _settle()
    assert cli.attached == [] and not starting.done()
    cli.emit('Running')
    await starting
    assert cli.attached == [['attach', '-i', '-q', '-c', 'task', cli.pod]]


async def test_the_attach_stdin_stays_open_after_the_start_stream():
    """Closing it is how the task learns its engine is gone (--autoterm)."""
    cli = FakeKubectl()
    await _launcher(cli).start(_spec())
    assert cli.attach_process.stdin.written
    assert cli.attach_process.stdin.closed is False


async def test_events_of_other_jobs_are_not_this_launchs():
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', '')]
    starting = asyncio.ensure_future(_launcher(cli).start(_spec()))
    while 'create' not in cli.log and not starting.done():
        await asyncio.sleep(0)
    assert 'create' in cli.log, starting.exception()
    cli.emit('Running', job='rr-someone-else-000000')
    cli.watches[-1].stdout.feed('W1013 a warning from kubectl\n')
    await _settle()
    assert not starting.done()
    cli.emit('Running')
    await starting


@pytest.mark.parametrize(
    'reason, message',
    [
        ('ErrImageNeverPull', 'Image rocketride/node:3.4.0 not found on the node'),
        ('ImagePullBackOff', 'Image rocketride/node:3.4.0 cannot be pulled'),
        ('InvalidImageName', 'Image rocketride/node:3.4.0 is not a valid image name'),
        ('CreateContainerConfigError', 'CreateContainerConfigError'),
    ],
)
async def test_a_pod_that_cannot_start_is_a_clear_error_and_its_job_goes(reason, message):
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', ''), ('Pending', '10.1.0.7', '', reason)]
    server = _server()
    with pytest.raises(K8sError, match=message):
        await _launcher(cli, server=server).start(_spec())
    assert cli.attached == []
    assert cli.calls[-1].args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']
    server.assign_port.assert_not_called()


async def test_a_pod_that_never_runs_times_out_saying_where_it_stood():
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', 'ContainerCreating')]
    with pytest.raises(K8sError, match=r'did not start within 0.05 s \(Pending, ContainerCreating\)'):
        await _launcher(cli, start_timeout='0.05').start(_spec())
    assert cli.calls[-1].args[:3] == ['delete', 'job', cli.job]


async def test_a_job_whose_pod_never_appears_times_out():
    cli = FakeKubectl()
    cli.pod_events = []
    with pytest.raises(K8sError, match='no pod yet'):
        await _launcher(cli, start_timeout='0.05').start(_spec())


async def test_a_pod_that_ended_before_it_ran_is_not_attached_to():
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', ''), ('Failed', '10.1.0.7', '128', '')]
    with pytest.raises(K8sError, match='ended before the task was given to it .exit code 128.'):
        await _launcher(cli).start(_spec())
    assert cli.attached == []


async def test_a_pod_removed_while_the_task_is_sent_is_not_launched():
    cli = FakeKubectl()
    original = cli.attach

    async def attach_then_lose_the_pod(args):
        process = await original(args)

        async def drain():
            cli.emit('Running', event='DELETED')
            await _settle()

        process.stdin.drain = drain
        return process

    cli.attach = attach_then_lose_the_pod
    with pytest.raises(K8sError, match='was removed before it took the task'):
        await _launcher(cli).start(_spec())
    assert cli.attach_process.killed
    assert cli.calls[-1].args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']


# ---------------------------------------------------------------------------
# The address
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'reach, environ, expected',
    [
        ('auto', {}, True),
        ('auto', {'KUBERNETES_SERVICE_HOST': '10.96.0.1'}, False),
        ('pod', {}, False),
        ('forward', {'KUBERNETES_SERVICE_HOST': '10.96.0.1'}, True),
    ],
)
def test_forward_mode_follows_where_the_engine_runs(reach, environ, expected):
    assert _launcher(environ=environ, reach=reach).forwarded is expected


async def test_forward_mode_dials_loopback_and_gives_the_port_back():
    server = _server()
    cli = FakeKubectl()
    launch = await _launcher(cli, server=server).start(_spec())
    assert cli.spawned[-1] == ['port-forward', f'pod/{cli.pod}', '20009:5570', '--address', '127.0.0.1']
    assert launch.address == '127.0.0.1:20009'
    server.release_port.assert_not_called()
    await launch.cleanup()
    assert cli.forwards[0].killed
    server.release_port.assert_called_once_with(20009)


async def test_a_forward_that_ends_while_the_pod_runs_is_started_again_on_its_port():
    """One that is dialled before the pod listens ends, as a box's is, and the port would refuse for good."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    k8._helpers.add(cli.forwards[0])  # as the CLI keeps each helper it starts, to end it with the engine
    cli.forwards[0].exit(1)
    while len(cli.forwards) < 2:
        await asyncio.sleep(0)
    assert cli.spawned[-1] == ['port-forward', f'pod/{cli.pod}', '20009:5570', '--address', '127.0.0.1']
    assert cli.forwards[0] not in k8._helpers
    await launch.cleanup()
    cli.forwards[1].exit(1)
    await _settle()
    assert len(cli.forwards) == 2 and cli.forwards[1].killed


async def test_a_forward_that_ends_as_soon_as_it_was_started_again_waits_before_the_next(monkeypatch):
    """A box is dialled every few milliseconds before it listens: each dial does not start a kubectl."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    waits, go_on, wait = [], asyncio.Event(), asyncio.sleep

    async def sleep(delay):
        """The wait between two forwards ends when the test says so; any other wait of the module is as it was."""
        if delay != k8.CONST_FORWARD_RETRY:
            return await wait(delay)
        waits.append(delay)
        await go_on.wait()

    patch_module_sleep(monkeypatch, k8, sleep)
    cli.forwards[0].exit(1)
    for _ in range(1000):
        if len(cli.forwards) == 2:
            break
        await asyncio.sleep(0)
    cli.forwards[1].exit(1)
    await _settle()
    # The second came at once; the third waits, however soon the second ended
    assert len(cli.forwards) == 2 and waits == [k8.CONST_FORWARD_RETRY] and not launch._forwarding.done()
    go_on.set()
    for _ in range(1000):
        if len(cli.forwards) == 3:
            break
        await asyncio.sleep(0)
    assert len(cli.forwards) == 3 and not launch._forwarding.done()
    await launch.cleanup()


async def test_a_forward_whose_kubectl_cannot_be_started_is_tried_again(monkeypatch):
    """The pod still runs: the forward comes back once a kubectl can be started again."""
    monkeypatch.setattr(k8, 'CONST_FORWARD_RETRY', 0)
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    tried = len(cli.spawned)
    cli.spawn_error = OSError(24, 'Too many open files')
    cli.forwards[0].exit(1)
    for _ in range(1000):
        if len(cli.spawned) > tried:
            break
        await asyncio.sleep(0)
    cli.spawn_error = None
    for _ in range(1000):
        if len(cli.forwards) == 2:
            break
        await asyncio.sleep(0)
    assert len(cli.forwards) == 2 and not launch._forwarding.done()
    await launch.cleanup()


async def test_forward_mode_waits_until_the_forward_listens():
    cli = FakeKubectl()
    cli.forward_says = []
    starting = asyncio.ensure_future(_launcher(cli).start(_spec()))
    while not cli.forwards and not starting.done():
        await asyncio.sleep(0)
    assert cli.forwards, starting.exception()
    await _settle()
    assert not starting.done()
    cli.forwards[0].stdout.feed('Forwarding from 127.0.0.1:20009 -> 5570\n')
    assert (await starting).address == '127.0.0.1:20009'


async def test_pod_mode_dials_the_pod_ip_and_takes_no_port():
    server = _server()
    cli = FakeKubectl()
    launch = await _launcher(cli, server=server, environ={'KUBERNETES_SERVICE_HOST': '10.96.0.1'}).start(_spec())
    assert launch.address == '10.1.0.7:5570'
    assert cli.forwards == []
    server.assign_port.assert_not_called()
    await launch.cleanup()
    server.release_port.assert_not_called()


@pytest.mark.parametrize(
    'ips, address',
    [
        ('10.1.0.8', '10.1.0.8:5570'),
        # A dual-stack pod, either family first: the task listens on IPv4 only
        ('fd00::7 10.1.0.8', '10.1.0.8:5570'),
        ('10.1.0.8 fd00::7', '10.1.0.8:5570'),
    ],
)
async def test_pod_mode_waits_for_the_ip(ips, address):
    cli = FakeKubectl()
    cli.pod_events = [('Running', '', '', '')]
    starting = asyncio.ensure_future(_launcher(cli, reach='pod').start(_spec()))
    while 'create' not in cli.log and not starting.done():
        await asyncio.sleep(0)
    assert 'create' in cli.log, starting.exception()
    await _settle()
    assert not starting.done()
    cli.emit('Running', ip=ips)
    assert (await starting).address == address


@pytest.mark.parametrize('ips', ['fd00::7', 'fd00::7 fd00::8'])
async def test_pod_mode_refuses_a_pod_without_an_ipv4_address_and_its_job_goes(ips):
    """The task listens on IPv4 only: dialling such a pod would be refused for as long as the task lives."""
    cli = FakeKubectl()
    cli.pod_events = [('Running', ips, '', '')]
    with pytest.raises(K8sError, match=r'has no IPv4 address \(task pods need IPv4\)'):
        await _launcher(cli, reach='pod').start(_spec())
    assert cli.attached == []
    assert cli.calls[-1].args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']


async def test_a_forward_that_does_not_come_up_fails_the_start_and_gives_the_port_back():
    server = _server()
    cli = FakeKubectl()
    cli.forward_says = ['error: unable to forward port because pod is not running\n', '']
    with pytest.raises(K8sError, match='port-forward to pod .* failed: error: unable to forward port'):
        await _launcher(cli, server=server).start(_spec())
    assert cli.forwards[0].killed and cli.attach_process.killed
    assert cli.calls[-1].args[:3] == ['delete', 'job', cli.job]
    server.release_port.assert_called_once_with(20009)


@pytest.mark.parametrize(
    'says, expected',
    [([], 'no message'), (['error: lost connection to pod\n'], 'error: lost connection to pod')],
    ids=['silent', 'said'],
)
async def test_a_forward_that_does_not_listen_in_time_is_given_up_with_what_it_said(monkeypatch, says, expected):
    monkeypatch.setattr(k8, 'CONST_FORWARD_TIMEOUT', 0.05)
    server = _server()
    cli = FakeKubectl()
    cli.forward_says = says
    with pytest.raises(K8sError) as raised:
        await _launcher(cli, server=server).start(_spec())
    assert str(raised.value) == f'kubectl port-forward to pod {cli.pod} did not listen within 0.05 s: {expected}'
    assert cli.forwards[0].killed
    server.release_port.assert_called_once_with(20009)


# ---------------------------------------------------------------------------
# Exit code, stop, cleanup
# ---------------------------------------------------------------------------


async def test_exit_code_comes_from_the_watch_not_from_kubectl_attach():
    """The attach returns 0 whatever the task did; the pod's own code is 42."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    assert launch.returncode is None
    launch.process.exit(0)
    await _settle()
    assert launch.returncode is None
    # The code comes while the phase still reads Running
    cli.emit('Running', exit_code='42')
    assert await launch.wait() == 42
    assert launch.returncode == 42


async def test_wait_survives_a_timeout_around_it():
    """_process_exit_code wraps wait() in a timeout; the code must still arrive after it."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(launch.wait(), timeout=0.01)
    cli.emit('Failed', exit_code='7')
    assert await launch.wait() == 7


async def test_the_first_exit_code_stays():
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    cli.emit('Running', exit_code='7')
    cli.emit('Failed', exit_code='9', event='DELETED')
    await _settle()
    assert launch.returncode == 7


# Why the pod's container ended (#3397): the kubelet says it beside the code, on the same watch line. Measured on
# Kubernetes 1.36 (3 of 3 each): an OOM kill 137 OOMKilled, a SIGKILL from outside 137 Error, abort() 134 Error
async def test_a_pod_the_kernel_killed_for_memory_says_so():
    """The reason comes with the first code and stays as the code does when the pod goes."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    cli.emit('Running', exit_code='137', reason='OOMKilled')
    cli.emit('Failed', exit_code='137', event='DELETED')
    await _settle()
    assert launch.returncode == 137
    assert await launch.oom_killed()
    assert launch.lost is None


async def test_a_pod_a_signal_ended_was_not_killed_for_memory():
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    cli.emit('Failed', exit_code='137', reason='Error')
    await _settle()
    assert launch.returncode == 137
    assert not await launch.oom_killed()
    assert launch.lost is None


@pytest.mark.parametrize(
    'stopped, lost',
    [(False, "the cluster could not locate the task's container (ContainerStatusUnknown)"), (True, None)],
    ids=['by-itself', 'after-a-stop'],
)
async def test_a_container_the_kubelet_could_not_locate_was_lost(stopped, lost):
    """Its 137 is the kubelet's own (pkg/kubelet/kubelet_pods.go), not a signal anybody sent; a stop deleted it."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    if stopped:
        launch.terminate()
        await asyncio.gather(*launch._signals)
    cli.emit('Failed', exit_code='137', reason='ContainerStatusUnknown')
    assert await launch.wait() == 137
    assert launch.lost == lost


REMOVED = "the task's pod was removed before it showed an exit code"


async def test_a_pod_that_went_without_an_exit_code_is_lost():
    """Gone, and not by the engine's own delete: no code will come, and the task's end says so."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    assert launch.lost is None
    cli.emit('Running', event='DELETED')
    assert await launch.wait() == -9
    assert launch.lost == REMOVED


async def test_a_pod_the_engine_deleted_is_not_lost():
    """A stop deletes the pod: it goes without an exit code, as asked."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    launch.terminate()
    await asyncio.gather(*launch._signals)
    cli.emit('Running', event='DELETED')
    assert await launch.wait() == -9
    assert launch.lost is None


async def test_the_watch_is_started_again_when_it_ends(monkeypatch):
    delays = _no_waiting(monkeypatch)
    cli = FakeKubectl()
    launcher = _launcher(cli)
    await launcher.prepare()
    cli.watches[0].stdout.feed('error: watch closed before UntilWithoutRetry timeout\n')
    cli.watches[0].exit(1)
    await _settle()
    assert len(cli.watches) == 2
    assert cli.spawned[1] == cli.spawned[0]
    # It paused for the rest of the watch's shortest life first, and the pods are counted after the settle pause
    pauses = [s for s in delays if s]
    assert len(pauses) == 2 and k8.CONST_WATCH_MIN_LIFE - 1 < pauses[0] <= k8.CONST_WATCH_MIN_LIFE
    assert pauses[1] == k8.CONST_WATCH_SETTLE
    # And a task started now is told of its pod by the new one
    launch = await launcher.start(_spec())
    cli.emit('Succeeded', exit_code='0')
    assert await launch.wait() == 0


@pytest.mark.full
async def test_the_launcher_ends_a_watch_that_ran_its_time_and_starts_another(monkeypatch):
    """The launcher ends the watch itself: kubectl is not told when to stop."""
    _no_waiting(monkeypatch)
    monkeypatch.setattr(k8, 'CONST_WATCH_MAX_LIFE', 0.05)
    cli = FakeKubectl()
    launcher = _launcher(cli)
    await launcher.prepare()
    first = cli.watches[0]
    deadline = time.monotonic() + 5
    while len(cli.watches) < 2 and time.monotonic() < deadline:
        await asyncio.sleep(0)
    assert first.killed
    assert len(cli.watches) >= 2 and cli.spawned[1] == cli.spawned[0]
    # And the new one tells a task started now of its pod. A watch reads its time when it starts, so the ones
    # started so far still end after 0.05 s: an event fed to one of those as it ends is lost. The task is
    # started once a watch that began after the change is the one running
    monkeypatch.setattr(k8, 'CONST_WATCH_MAX_LIFE', 300)
    short_lived = len(cli.watches)
    deadline = time.monotonic() + 5
    while len(cli.watches) <= short_lived and time.monotonic() < deadline:
        await asyncio.sleep(0)
    assert len(cli.watches) > short_lived
    launch = await launcher.start(_spec())
    cli.emit('Succeeded', exit_code='0')
    assert await launch.wait() == 0


async def test_a_watch_that_ended_before_its_time_is_not_killed(monkeypatch):
    _no_waiting(monkeypatch)
    cli = FakeKubectl()
    await _launcher(cli).prepare()
    cli.watches[0].exit(0)
    await _settle()
    assert not cli.watches[0].killed


async def test_a_watch_that_cannot_be_started_again_is_tried_again(monkeypatch):
    delays = _no_waiting(monkeypatch)
    cli = FakeKubectl()
    launcher = _launcher(cli)
    await launcher.prepare()
    cli.spawn_error = OSError('no kubectl binary')
    cli.watches[0].exit(1)
    await _settle()
    assert len(cli.watches) == 1 and len(cli.spawned) > 2
    cli.spawn_error = None
    await _settle()
    assert len(cli.watches) == 2
    # Each try came after a pause for the shortest life, and the one that worked is followed by the settle pause
    *pauses, settle = [s for s in delays if s]
    assert len(pauses) == len(cli.spawned) - 1
    assert all(k8.CONST_WATCH_MIN_LIFE - 1 < s <= k8.CONST_WATCH_MIN_LIFE for s in pauses)
    assert settle == k8.CONST_WATCH_SETTLE


async def test_a_pod_counted_lost_takes_the_code_and_reason_the_new_watch_shows_after_the_listing(monkeypatch):
    """The listing can come back before the new watch's lines about a pod that has gone since (#3503)."""
    _no_waiting(monkeypatch)
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    cli.responses['get'] = CliResult(0, 'some-other-pod', '')
    cli.watches[0].exit(1)
    assert await launch.wait() == -9
    cli.emit('Failed', exit_code='137', reason='OOMKilled')
    cli.emit('Failed', exit_code='137', reason='OOMKilled', event='DELETED')
    await _settle()
    assert launch.returncode == 137
    assert await launch.oom_killed()
    assert launch.lost is None


async def test_a_pod_that_went_while_the_watch_was_down_is_lost(monkeypatch):
    """The new watch lists the pods that exist and says nothing of one that is gone."""
    _no_waiting(monkeypatch)
    cli = FakeKubectl()
    launcher = _launcher(cli)
    gone = await launcher.start(_spec())
    alive = await launcher.start(_spec(task_id='proj.other'))
    cli.responses['get'] = CliResult(0, f'{cli.pod} some-other-pod', '')
    cli.watches[0].exit(1)
    assert await gone.wait() == -9
    assert alive.returncode is None
    listing = [call.args for call in cli.calls if call.args[0] == 'get']
    assert listing == [
        ['get', '--raw', METRICS_PATH],
        ['get', 'pods', '-l', SELECTOR, '-o', 'jsonpath={.items[*].metadata.name}'],
    ]


async def test_a_listing_that_fails_judges_nobody(monkeypatch):
    _no_waiting(monkeypatch)
    cli = FakeKubectl(get=CliResult(1, '', 'Unable to connect to the server'))
    launch = await _launcher(cli).start(_spec())
    cli.watches[0].exit(1)
    await _settle()
    assert ['get', 'pods'] in [call.args[:2] for call in cli.calls]
    assert launch.returncode is None


async def test_terminate_and_kill_delete_the_pod():
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    launch.terminate()
    launch.kill()
    await _settle()
    assert cli.deletes('pod') == [
        ['delete', 'pod', cli.pod, '--grace-period=5', '--ignore-not-found', '--wait=false'],
        ['delete', 'pod', cli.pod, '--grace-period=0', '--force', '--ignore-not-found', '--wait=false'],
    ]
    # Its stream is still up: the engine ended it, nothing was lost
    assert launch.lost is None


async def test_kill_keeps_the_exit_code_of_a_pod_that_has_ended():
    """The watch can be late: a pod that has ended is not deleted by force, and its own exit code stays."""
    cli = FakeKubectl(get=CliResult(0, '3|Error', ''))
    launch = await _launcher(cli).start(_spec())
    launch.kill()
    assert await launch.wait() == 3
    (look,) = [call for call in cli.calls if call.args[:2] == ['get', 'pod']]
    assert look.args == ['get', 'pod', cli.pod, '-o', f'jsonpath={{{k8.EXIT_CODE_PATH}}}|{{{k8.END_REASON_PATH}}}']
    # The engine waits five seconds for the end after a kill: the look must be shorter
    assert look.timeout == 3.0
    assert cli.deletes('pod') == []


async def test_kill_leaves_a_pod_whose_end_the_watch_showed_during_the_look():
    """The watch can also be first: an end it shows while the look is on its way stands, and nothing is deleted."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())

    def look(args, stdin):
        """The pod still runs for the look; the watch shows its end before the answer is back."""
        launch._pod.seen(cli.pod, 'Failed', '', '', 7, '', False)
        return CliResult(0, '', '')

    cli.responses['get'] = look
    launch.kill()
    assert await launch.wait() == 7
    assert cli.deletes('pod') == []
    assert launch.lost is None
    assert launch.ended_before_kill


async def test_kill_keeps_the_code_its_look_found_while_a_resync_counted_the_pod_lost():
    """A resync can count the pod lost while the look is on its way: the code the look found stands (#3503)."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())

    def look(args, stdin):
        """The pod has ended for the look; the listing of a resync misses it before the answer is back."""
        launch._pod.lost()
        return CliResult(0, '7|Error', '')

    cli.responses['get'] = look
    launch.kill()
    await asyncio.gather(*launch._signals)
    assert launch.returncode == 7
    assert launch.lost is None
    assert cli.deletes('pod') == []


@pytest.mark.parametrize(
    'reason, oom_killed, lost',
    [
        ('OOMKilled', True, None),
        ('ContainerStatusUnknown', False, "the cluster could not locate the task's container (ContainerStatusUnknown)"),
    ],
    ids=['oom-killed', 'not-located'],
)
async def test_kill_keeps_the_reason_a_pod_that_has_ended_shows(reason, oom_killed, lost):
    """A late watch leaves the look to find the end: the reason comes with the code, and a later watch event changes neither."""
    cli = FakeKubectl(get=CliResult(0, f'137|{reason}', ''))
    launch = await _launcher(cli).start(_spec())
    launch.kill()
    assert await launch.wait() == 137
    launch._pod.seen(cli.pod, 'Failed', '', '', 137, 'Error', False)
    assert await launch.oom_killed() is oom_killed
    assert launch.lost == lost
    assert cli.deletes('pod') == []


async def _end_with_a_late_watch(cli, monkeypatch):
    """
    Start a pod task and end its run while the watch shows nothing: the engine's wait runs out and it kills (#3503).

    Returns:
        The engine, its teardown done.
    """
    monkeypatch.setattr(task_engine, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.2)
    t = _ending_task(None)
    del t._process_exit_code
    t._launcher = SimpleNamespace(isolated=True)
    t._launch = await _launcher(cli).start(_spec())
    t._run_logs = {'dev.user-1.acme.proj-test.src-id': AsyncMock()}
    await TaskEngine._terminated(t)
    return t


@pytest.mark.parametrize(
    'reason, status, crash',
    [
        (
            'OOMKilled',
            'Ran out of memory',
            "SIGKILL (code 9): the kernel's out-of-memory killer ended the task (OOMKilled)",
        ),
        ('Error', 'Stopped unexpectedly', 'SIGKILL (code 9)'),
    ],
    ids=['oom-killed', 'killed-from-outside'],
)
async def test_a_pod_the_kill_finds_ended_is_judged_by_its_own_code(reason, status, crash, monkeypatch):
    """The watch shows the end later than the engine's wait: the kill's look finds it, and the kill ended nothing.

    The 137 is the pod's own, so it reads as the SIGKILL it was, not as the engine's kill.
    """
    cli = FakeKubectl(get=CliResult(0, f'137|{reason}', ''))
    t = await _end_with_a_late_watch(cli, monkeypatch)
    assert (t._status.status, t._status.exitCode) == (status, 137)
    assert _console(t) == [f'Unexpected termination: {crash}\n']
    assert cli.deletes('pod') == []


async def test_a_pod_the_kill_deletes_is_the_engines_stop_whatever_its_end_shows(monkeypatch):
    """The look finds the pod running and the engine deletes it: its 137 is the engine's kill, and no OOM question."""

    def delete(args, stdin):
        """The cluster takes the delete, and the watch then shows the end."""
        cli.emit('Failed', exit_code='137', reason='OOMKilled')
        return CliResult(0, '', '')

    cli = FakeKubectl(get=CliResult(0, '', ''), **{'delete pod': delete})
    oom_killed = AsyncMock(return_value=True)
    monkeypatch.setattr(k8.K8sLaunch, 'oom_killed', oom_killed)
    t = await _end_with_a_late_watch(cli, monkeypatch)
    assert len(cli.deletes('pod')) == 1
    assert (t._status.status, t._status.exitCode) == ('Stopped', 137)
    assert _console(t) == []
    oom_killed.assert_not_awaited()


def _timed_out(args, stdin):
    """A kubectl that the API server does not answer."""
    raise K8sError('kubectl get timed out after 3 s')


@pytest.mark.parametrize(
    'look',
    [
        CliResult(0, '', ''),
        CliResult(0, 'none', ''),
        CliResult(1, '', 'Unable to connect to the server: dial tcp 127.0.0.1:6443: connect: connection refused'),
        _timed_out,
    ],
    ids=['still-running', 'not-a-number', 'unreachable', 'timed-out'],
)
async def test_kill_deletes_a_pod_that_shows_no_exit_code(look):
    cli = FakeKubectl(get=look)
    launch = await _launcher(cli).start(_spec())
    launch.kill()
    await asyncio.gather(*launch._signals)
    assert cli.deletes('pod') == [
        ['delete', 'pod', cli.pod, '--grace-period=0', '--force', '--ignore-not-found', '--wait=false']
    ]


@pytest.mark.parametrize(
    'phase, look, lost',
    [
        (
            'Running',
            CliResult(0, '', ''),
            "the task's output ended while its pod still ran; the engine asked the cluster to delete the pod",
        ),
        (
            'Running',
            CliResult(1, '', 'Unable to connect to the server: dial tcp 127.0.0.1:6443: connect: connection refused'),
            "the task's output ended and its pod could not be read",
        ),
        ('Running', _timed_out, "the task's output ended and its pod could not be read"),
        # An evicted pod, or one whose node went: a phase that ends it, and no container's end on it
        ('Failed', CliResult(0, '', ''), "the task's pod ended (Failed) without showing an exit code"),
    ],
    ids=['still-running', 'unreachable', 'timed-out', 'ended-without-a-code'],
)
async def test_a_pod_that_shows_no_exit_code_after_its_stream_ended_is_lost(phase, look, lost):
    """The attach ended and the pod shows no exit code: the engine deletes it, and the task's end says what was seen."""
    cli = FakeKubectl(get=look)
    launch = await _launcher(cli).start(_spec())
    cli.emit(phase)
    await _settle()
    launch.process.exit(1)
    launch.kill()
    await asyncio.gather(*launch._signals)
    assert cli.deletes('pod') == [
        ['delete', 'pod', cli.pod, '--grace-period=0', '--force', '--ignore-not-found', '--wait=false']
    ]
    assert launch.lost == lost


async def test_a_pod_already_gone_at_the_kill_is_lost_and_not_deleted():
    """The watch can be late with a pod's going too: the look finds no pod, and nothing is left to delete."""
    cli = FakeKubectl(get=CliResult(1, '', 'Error from server (NotFound): pods "rr-x" not found'))
    launch = await _launcher(cli).start(_spec())
    launch.process.exit(1)
    launch.kill()
    assert await launch.wait() == -9
    assert cli.deletes('pod') == []
    assert launch.lost == REMOVED


FORBIDDEN = CliResult(
    1, '', 'Error from server (Forbidden): pods "rr-x" is forbidden: User "eas" cannot delete resource "pods"'
)


async def test_kill_closes_the_attach_stdin_and_terminate_does_not():
    """A closed stdin ends the engine (--autoterm) without the DELETE right; a SIGTERM keeps its grace."""
    cli = FakeKubectl(**{'delete pod': FORBIDDEN})
    launch = await _launcher(cli).start(_spec())
    launch.terminate()
    await _settle()
    assert cli.attach_process.stdin.closed is False
    launch.kill()
    await asyncio.gather(*launch._signals)
    assert cli.attach_process.stdin.closed is True
    # The delete is still asked for: the right may be there
    assert cli.deletes('pod')[-1] == [
        'delete',
        'pod',
        cli.pod,
        '--grace-period=0',
        '--force',
        '--ignore-not-found',
        '--wait=false',
    ]


async def test_a_stop_whose_deletes_the_cluster_refuses_lets_go_and_a_later_stop_signals_again(monkeypatch):
    """No DELETE right on pods, and a task that does not leave when its stdin closes: the pod runs on.

    The stop gives up after its bound and says so, the lock is free, and the next stop asks for both deletes again.
    """
    monkeypatch.setattr(task_engine, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.01)
    monkeypatch.setattr(task_engine, 'CONST_STOP_WAIT_TIMEOUT', 0.2)
    said = []
    monkeypatch.setattr(task_engine, 'warning', said.append)
    cli = FakeKubectl(**{'delete pod': FORBIDDEN})
    launch = await _launcher(cli).start(_spec())
    engine = _running_engine(launch)

    await asyncio.wait_for(TaskEngine.stop_task(engine, reason='ttl'), timeout=5)
    assert launch.returncode is None and engine.state is EngineState.STOPPING
    assert not engine._termination_lock.locked()
    assert len(said) == 1 and 'left running' in said[0]
    assert engine.left_running
    assert cli.attach_process.stdin.closed is True

    await asyncio.wait_for(TaskEngine.stop_task(engine, reason='user'), timeout=5)
    signals = [
        ['delete', 'pod', cli.pod, '--grace-period=5', '--ignore-not-found', '--wait=false'],
        ['delete', 'pod', cli.pod, '--grace-period=0', '--force', '--ignore-not-found', '--wait=false'],
    ]
    assert cli.deletes('pod') == signals * 2
    assert engine.left_running


async def test_a_task_that_has_ended_is_not_signalled():
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    cli.emit('Succeeded', exit_code='0')
    await launch.wait()
    launch.terminate()
    launch.kill()
    await _settle()
    assert cli.deletes('pod') == []


async def test_cleanup_deletes_the_job_once():
    server = _server()
    cli = FakeKubectl()
    launch = await _launcher(cli, server=server).start(_spec())
    await launch.cleanup()
    await launch.cleanup()
    assert cli.deletes('job') == [['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']]
    assert launch.job == cli.job
    server.release_port.assert_called_once_with(20009)
    # Nothing is signalled once the Job is gone
    launch.kill()
    await _settle()
    assert cli.deletes('pod') == []


async def test_cleanup_ends_a_wait_nobody_will_answer():
    """The Job goes and its pod with it: a code that has not come by now never will."""
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    waiting = asyncio.ensure_future(launch.wait())
    await launch.cleanup()
    assert await waiting == -9


async def test_a_cleanup_without_kubectl_still_gives_the_port_back():
    server = _server()
    cli = FakeKubectl()
    launch = await _launcher(cli, server=server).start(_spec())

    async def no_cli(args, *, stdin=None, check=True):
        raise OSError('no kubectl binary')

    cli.run = no_cli
    await launch.cleanup()
    server.release_port.assert_called_once_with(20009)


async def test_a_cleanup_cancelled_while_the_job_goes_still_gives_the_port_back():
    """The forward has stopped by then, so its port is free whatever becomes of the Job."""
    server = _server()
    cli = FakeKubectl()
    launch = await _launcher(cli, server=server).start(_spec())

    async def cancelled(args, *, stdin=None, check=True):
        raise asyncio.CancelledError

    cli.run = cancelled
    with pytest.raises(asyncio.CancelledError):
        await launch.cleanup()
    assert cli.forwards[-1].killed
    server.release_port.assert_called_once_with(20009)


def _delete_cancelled(args, stdin):
    """A kubectl delete whose caller was cancelled."""
    raise asyncio.CancelledError


def _kubectl_missing(args, stdin):
    """A kubectl that could not be run."""
    raise FileNotFoundError(2, 'No such file or directory', 'kubectl')


@pytest.mark.parametrize(
    'delete, raised, why',
    [
        (CliResult(1, '', 'Error from server (Forbidden): jobs.batch is forbidden'), None, 'Forbidden'),
        (_delete_timed_out, None, 'timed out after 60 s'),
        (_kubectl_missing, None, 'No such file or directory'),
        (_delete_cancelled, asyncio.CancelledError, 'its removal was cut short'),
    ],
    ids=['refused', 'timed out', 'no kubectl', 'cancelled'],
)
@pytest.mark.parametrize('ending', ['cleanup', 'rollback'])
async def test_a_job_that_was_not_deleted_is_deleted_by_a_later_pass(ending, delete, raised, why, monkeypatch):
    """A task's teardown or a failed start's rollback could not delete the Job (#4352): the log names it once, and the
    server's cleanup passes try again until it is gone.
    """
    said = []
    monkeypatch.setattr(launcher_base, 'warning', said.append, raising=False)
    cli = FakeKubectl()
    launcher = _launcher(cli)
    if ending == 'cleanup':
        launch = await launcher.start(_spec())
        cli.responses['delete job'] = delete
        if raised is None:
            await launch.cleanup()
        else:
            with pytest.raises(raised):
                await launch.cleanup()
    else:
        cli.attach_error = OSError('no attach')
        cli.responses['delete job'] = delete
        with pytest.raises(raised or OSError):
            await launcher.start(_spec())
    asked = ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']
    assert cli.deletes('job') == [asked]
    assert len(said) == 1 and cli.job in said[0] and why in said[0]

    cli.responses['delete job'] = _delete_timed_out
    cli.responses['get pods'] = CliResult(0, '[]', '')
    await _cleanup_pass(launcher)
    assert cli.deletes('job') == [asked] * 2
    # Gone by itself after its TTL, or deleted now: the same answer
    cli.responses['delete job'] = CliResult(0, '', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    assert cli.deletes('job') == [asked] * 3
    assert len(said) == 1


async def test_a_launch_says_when_its_job_is_deleted_at_once_or_once_a_later_pass_deleted_it(monkeypatch):
    """A cleanup raises nothing for a Job the cluster kept: who counts it (a box's place) is told when it is gone."""
    monkeypatch.setattr(launcher_base, 'warning', lambda text: None, raising=False)
    cli = FakeKubectl()
    launcher = _launcher(cli)
    deleted = await launcher.start(_spec())
    await deleted.cleanup()
    gone = []
    deleted.when_removed(lambda: gone.append('deleted'))
    assert gone == ['deleted']

    refused = await launcher.start(_spec())
    cli.responses['delete job'] = CliResult(1, '', 'Error from server (Forbidden): jobs.batch is forbidden')
    await refused.cleanup()
    refused.when_removed(lambda: gone.append('refused'))
    cli.responses['get pods'] = CliResult(0, '[]', '')
    await _cleanup_pass(launcher)
    assert gone == ['deleted'] and len(launcher.leftovers) == 1
    cli.responses['delete job'] = CliResult(0, '', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    assert gone == ['deleted', 'refused'] and launcher.leftovers == []


async def test_a_pod_the_cluster_refuses_to_delete_is_named_in_the_log(monkeypatch):
    """A stop's delete runs in the background, and nobody waits for its answer: the log must say it was refused."""
    said = []
    monkeypatch.setattr(k8, 'warning', said.append)
    cli = FakeKubectl(**{'delete pod': FORBIDDEN})
    launch = await _launcher(cli).start(_spec())
    launch.terminate()
    await asyncio.gather(*launch._signals)
    assert [line for line in said if f'could not delete pod {cli.pod}' in line and 'Forbidden' in line]


# ---------------------------------------------------------------------------
# The Job goes on a failure at any step
# ---------------------------------------------------------------------------


async def test_a_refused_job_is_an_error_and_takes_no_port():
    cli = FakeKubectl(create=CliResult(1, '', 'Error from server (Forbidden): jobs.batch is forbidden'))
    server = _server()
    with pytest.raises(K8sError, match='kubectl create failed .exit 1.: Error from server .Forbidden.'):
        await _launcher(cli, server=server).start(_spec())
    assert cli.attached == []
    server.assign_port.assert_not_called()
    server.release_port.assert_not_called()


@pytest.mark.parametrize('failing', ['attach', 'send', 'port'])
async def test_a_failure_after_create_deletes_the_job(failing):
    cli = FakeKubectl()
    server = _server()
    if failing == 'attach':
        cli.attach_error = OSError('no kubectl binary')
    elif failing == 'send':
        original = cli.attach

        async def broken_attach(args):
            process = await original(args)

            async def drain():
                raise ConnectionResetError('attach went away')

            process.stdin.drain = drain
            return process

        cli.attach = broken_attach
    else:
        server.assign_port.side_effect = RuntimeError('no free port')
    with pytest.raises((OSError, RuntimeError)):
        await _launcher(cli, server=server).start(_spec())
    assert cli.calls[-1].args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']
    if failing != 'attach':
        assert cli.attach_process.killed
    server.release_port.assert_not_called()


@pytest.mark.parametrize('failing', ['attach', 'port'])
async def test_a_stop_while_a_failed_start_rolls_back_lets_the_rollback_finish(failing):
    """The start failed, and a stop's one cancel comes while its rollback deletes the Job (#3503).

    The delete runs to its end, and the start's own failure is raised: cut short, the Job would stay, watched by no
    one, with its pod waiting for room.
    """
    cli = FakeKubectl()
    server = _server()
    if failing == 'attach':
        cli.attach_error = OSError('no kubectl binary')
    else:
        server.assign_port.side_effect = RuntimeError('no free port')
    removal = _HeldCommand(cli, lambda args: args[:2] == ['delete', 'job'])
    start = _launcher(cli, server=server).start(_spec())
    await _stop_while_rolling_back(start, removal, OSError if failing == 'attach' else RuntimeError)
    assert cli.calls[-1].args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']


@pytest.mark.parametrize('when', ['before the timeout', 'after the first removal', 'never'])
async def test_a_create_timed_out_deletes_the_job_the_api_server_made(when, monkeypatch):
    """The CLI's timeout cut kubectl create short, while the API server made the Job all the same: before the
    rollback's first delete, after it, or not at all (#3503).

    The rollback deletes it by its name, and looks for it again for one more CLI timeout: that window ends the wait
    when none comes.
    """
    monkeypatch.setattr(docker_runtime, 'CONST_LATE_CREATE_POLL', 0.01)
    if when == 'never':
        monkeypatch.setattr(docker_runtime, 'CONST_LATE_CREATE_WINDOW', 0.1)
    cli = FakeKubectl()
    api_server = _MadeLate(
        cli,
        created=lambda args, stdin: json.loads(stdin)['metadata']['name'] if args[0] == 'create' else None,
        removed=lambda args: args[2:3] if args[:2] == ['delete', 'job'] else [],
        timeout=K8sError('kubectl create timed out after 60 s'),
        when=when,
        answer=lambda names, found: CliResult(0, f'job.batch/{found[0]}\n' if found else '', ''),
    )
    with pytest.raises(K8sError, match='timed out'):
        await _launcher(cli).start(_spec())
    assert not await api_server.left(), 'the Job the API server made is left'
    deletes = [call for call in cli.calls if call.args[:2] == ['delete', 'job']]
    assert all(
        delete.args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false', '-o', 'name']
        for delete in deletes
    )
    assert (len(deletes) == 1) if when == 'before the timeout' else (len(deletes) > 1)
    if when == 'never':
        # About 11 looks 0.01 s apart in 0.1 s, with no pause thousands; each given what is left of the window
        assert len(deletes) <= 20
        assert all(delete.timeout <= 0.1 for delete in deletes)


@pytest.mark.parametrize(
    'create, error, match',
    [
        # A Job of that name exists, another run's
        pytest.param(
            CliResult(
                1,
                '',
                'Error from server (AlreadyExists): error when creating "STDIN": jobs.batch "rr-x" already exists',
            ),
            K8sError,
            'AlreadyExists',
            id='name taken',
        ),
        # No create reached the API server
        pytest.param(_kubectl_missing, FileNotFoundError, 'No such file', id='kubectl did not start'),
    ],
)
async def test_a_create_that_made_no_job_of_this_run_deletes_nothing(create, error, match, monkeypatch):
    """The create made no Job of this run, so the rollback deletes none, nor looks for one."""
    monkeypatch.setattr(docker_runtime, 'CONST_LATE_CREATE_POLL', 0.01)
    monkeypatch.setattr(docker_runtime, 'CONST_LATE_CREATE_WINDOW', 0.1)
    cli = FakeKubectl(create=create)
    with pytest.raises(error, match=match):
        await _launcher(cli).start(_spec())
    assert [call.args for call in cli.calls if call.args[:2] == ['delete', 'job']] == []


async def test_a_late_job_no_look_could_delete_is_deleted_by_a_later_pass(monkeypatch):
    """The API server is gone: the create times out, and so does every look for the Job it may have made. Nobody knows
    whether the Job is there, so the server's cleanup passes go on trying (#4352).
    """
    monkeypatch.setattr(docker_runtime, 'CONST_LATE_CREATE_POLL', 0.01)
    monkeypatch.setattr(docker_runtime, 'CONST_LATE_CREATE_WINDOW', 0.05)
    said = []
    monkeypatch.setattr(launcher_base, 'warning', said.append)

    def gone(args, stdin):
        """No answer in time."""
        raise K8sError(f'kubectl {args[0]} timed out after 60 s')

    cli = FakeKubectl(create=gone)
    cli.responses['delete job'] = gone
    launcher = _launcher(cli)
    with pytest.raises(K8sError, match='create timed out'):
        await launcher.start(_spec())
    assert len(said) == 1 and cli.job in said[0] and 'kubectl delete timed out' in said[0]
    cli.calls[:] = [call for call in cli.calls if call.args[0] == 'create']
    cli.responses['delete job'] = CliResult(0, '', '')
    cli.responses['get pods'] = CliResult(0, '[]', '')
    await _cleanup_pass(launcher)
    await _cleanup_pass(launcher)
    assert [args[2] for args in cli.deletes('job')] == [cli.job]


def _pending_pod(name, uid=None, annotations=None, **more):
    """A task pod's metadata as the API gives it."""
    metadata = {'name': name, 'uid': uid or f'uid-{name}', 'labels': {'job-name': 'rr-victim-0123456789ab'}, **more}
    if annotations is not None:
        metadata['annotations'] = annotations
    return metadata


class _Pending:
    """The namespace's Pending pods under a launcher whose cleanup passes the test times."""

    LIST = ['get', 'pods', '-l', 'rocketride.task', '--field-selector=status.phase=Pending', '-o']
    LIST += ['jsonpath-as-json={.items[*].metadata}']

    def __init__(self, monkeypatch, cli):
        """No pod is Pending, and the clock stands."""
        self.now = 1000.0
        self.pods = []
        self.cli = cli
        cli.responses['get pods'] = lambda args, stdin: CliResult(0, json.dumps(self.pods), '')
        # The clock the passes and the sweep read, in the two modules alone
        for module in (launcher_base, k8):
            patch_module_sleep(monkeypatch, module, instantly())
            monkeypatch.setattr(module.asyncio, 'get_running_loop', lambda: SimpleNamespace(time=lambda: self.now))

    async def passes(self, launcher, seconds):
        """The server's passes, one a minute, for ``seconds``."""
        for _ in range(seconds // 60):
            self.now += 60
            await _cleanup_pass(launcher)


async def test_the_cleanup_passes_delete_a_pod_no_start_waits_for(monkeypatch):
    """A Job made once nobody looked for it any more leaves its pod Pending for good (#4518): it is deleted once it has
    been so for its own start timeout and five minutes more, whichever instance it is labelled with.
    """
    cli = FakeKubectl()
    cluster = _Pending(monkeypatch, cli)
    launcher = _launcher(cli, start_timeout='5')
    await launcher.prepare()
    # Another engine's: its start may take 600 s, and this engine's own 5 s do not count
    cluster.pods = [_pending_pod('rr-late-x7k2p', annotations={'rocketride.start-timeout': '600'})]
    await cluster.passes(launcher, 900)
    assert cli.calls[-1].args == cluster.LIST
    assert cli.deletes('pod') == []
    await cluster.passes(launcher, 360)
    # The pod itself, not the Job its label names: a label is written by whoever makes the pod
    assert cli.deletes('pod') == [['delete', 'pod', 'rr-late-x7k2p', '--ignore-not-found', '--wait=false']]
    assert cli.deletes('job') == []


@pytest.mark.parametrize(
    'annotations',
    [None, {}]
    + [{'rocketride.start-timeout': text} for text in ('', 'soon', '-1', '1.5', 'nan', '1e3', '\u0661', '9' * 5000)],
    ids=lambda value: str(value)[:40].encode('ascii', 'replace').decode(),
)
async def test_a_pod_that_does_not_say_how_long_its_start_waits_is_left_alone(annotations, monkeypatch):
    """One an older engine made, or not an engine: nothing says its start is over. The others are swept all the same."""
    cli = FakeKubectl()
    cluster = _Pending(monkeypatch, cli)
    launcher = _launcher(cli)
    await launcher.prepare()
    cluster.pods = [
        _pending_pod('rr-unsaid', annotations=annotations),
        _pending_pod('rr-late', annotations={'rocketride.start-timeout': '60'}),
    ]
    await cluster.passes(launcher, 1200)
    assert {name for call in cli.deletes('pod') for name in call[2:-2]} == {'rr-late'}


async def test_a_pod_that_runs_or_is_another_starts_anew(monkeypatch):
    """The time counts for one pod while it is Pending: one that ran meanwhile, or a new one of its name, has its own."""
    cli = FakeKubectl()
    cluster = _Pending(monkeypatch, cli)
    launcher = _launcher(cli)
    await launcher.prepare()
    said = {'rocketride.start-timeout': '120'}
    cluster.pods = [_pending_pod('rr-a', 'uid-1', said), _pending_pod('rr-b', 'uid-2', said)]
    await cluster.passes(launcher, 360)
    # rr-a runs; rr-b went and another pod has its name
    cluster.pods = [_pending_pod('rr-b', 'uid-3', said)]
    await cluster.passes(launcher, 300)
    assert cli.deletes('pod') == []
    assert set(launcher._pending) == {'uid-3'}


async def test_the_pods_are_not_swept_before_the_cluster_is_known(monkeypatch):
    """No pass asks a cluster prepare() has not found usable."""
    cli = FakeKubectl()
    cluster = _Pending(monkeypatch, cli)
    launcher = _launcher(cli)
    await cluster.passes(launcher, 600)
    assert cli.calls == []


@pytest.mark.parametrize('why', ['denied by policy', 'timed out after 60 s'])
async def test_pods_the_cluster_keeps_do_not_stand_before_the_others(why, monkeypatch):
    """The names go on several command lines, and one the cluster refuses, or does not answer in time, ends none of the
    others: a sweep asks for every abandoned pod, or as many as fit one line would hide all the later ones for good.
    """
    monkeypatch.setattr(k8, 'CONST_ABANDONED_PER_DELETE', 2)
    said = []
    monkeypatch.setattr(launcher_base, 'warning', said.append)
    cli = FakeKubectl()
    cluster = _Pending(monkeypatch, cli)

    def delete(args, stdin):
        """The cluster refuses rr-0 and rr-1, and deletes the others."""
        cluster.pods = [pod for pod in cluster.pods if pod['name'] not in args or pod['name'] in ('rr-0', 'rr-1')]
        if 'rr-0' in args and why.startswith('timed out'):
            raise K8sError(f'kubectl delete {why}')
        return CliResult(1, '', why) if 'rr-0' in args else CliResult(0, '', '')

    cli.responses['delete pod'] = delete
    launcher = _launcher(cli)
    await launcher.prepare()
    cluster.pods = [_pending_pod(f'rr-{i}', annotations={'rocketride.start-timeout': '1'}) for i in range(5)]
    await cluster.passes(launcher, 660)
    assert [call[2:-2] for call in cli.deletes('pod')] == [['rr-0', 'rr-1'], ['rr-2', 'rr-3'], ['rr-4']]
    assert len(said) == 1 and why in said[0]


async def test_a_pod_already_being_deleted_is_not_asked_for_again(monkeypatch):
    """A finalizer, or a node that is gone, keeps a deleted pod Pending (measured on k3s 1.33): the sweep leaves it."""
    cli = FakeKubectl()
    cluster = _Pending(monkeypatch, cli)
    launcher = _launcher(cli)
    await launcher.prepare()
    said = {'rocketride.start-timeout': '1'}
    cluster.pods = [
        _pending_pod('rr-going', annotations=said, deletionTimestamp='2026-12-27T11:37:59Z'),
        _pending_pod('rr-late', annotations=said),
    ]
    await cluster.passes(launcher, 660)
    assert {name for call in cli.deletes('pod') for name in call[2:-2]} == {'rr-late'}


async def test_an_attach_that_does_not_take_the_start_stream_is_given_up():
    cli = FakeKubectl()
    original = cli.attach

    async def stuck_attach(args):
        process = await original(args)
        process.stdin.drain = asyncio.Event().wait
        return process

    cli.attach = stuck_attach
    with pytest.raises(K8sError, match='kubectl attach did not take the task within 0.05 s'):
        await _launcher(cli, start_timeout='0.05').start(_spec())
    assert cli.attach_process.killed
    assert cli.calls[-1].args[:3] == ['delete', 'job', cli.job]


ATTACH_REFUSAL = 'error: unable to upgrade connection: pods "rr-x" is forbidden: cannot create resource "pods/attach"'


def _attach_that_breaks(cli, chunks=(), end='exit'):
    """
    An attach whose kubectl exits while it takes the start stream, after writing ``chunks`` to its stderr.

    ``end`` is what its stderr does then: 'exit' ends with kubectl, 'held' stays open (as when something
    kubectl left behind holds it), 'error' fails the next read.
    """
    original = cli.attach

    async def broken_attach(args):
        process = await original(args)

        async def drain():
            for chunk in chunks:
                process.stderr.feed(chunk)
            if end == 'exit':
                process.exit(1)
            else:
                if end == 'error':
                    process.stderr.fail(ConnectionResetError(104, 'Connection reset by peer'))
                process.returncode = 1
                process._exited.set()
            raise BrokenPipeError

        process.stdin.drain = drain
        return process

    cli.attach = broken_attach


@pytest.mark.parametrize(
    'chunks, expected',
    [
        ([f'{ATTACH_REFUSAL}\n'], ATTACH_REFUSAL),
        ([f'{"x" * 5000}\n{ATTACH_REFUSAL}\n'], f'{"x" * 5000}\n{ATTACH_REFUSAL}'[-4000:]),
        # Only the last 16000 bytes are kept, and their first line, cut, goes
        (['y' * 3000] * 10 + [f'\n{ATTACH_REFUSAL}\n'], ATTACH_REFUSAL),
    ],
    ids=['refusal', 'long', 'many-chunks'],
)
async def test_an_attach_that_ends_while_it_takes_the_start_stream_says_why(chunks, expected):
    """A role without pods/attach: kubectl says so on stderr and exits, and the write only sees a broken pipe."""
    cli = FakeKubectl()
    _attach_that_breaks(cli, chunks)
    with pytest.raises(K8sError) as raised:
        await _launcher(cli).start(_spec())
    assert str(raised.value) == f'kubectl attach ended before it took the task: {expected}'
    assert cli.calls[-1].args[:3] == ['delete', 'job', cli.job]


@pytest.mark.parametrize('end', ['held', 'error'])
@pytest.mark.parametrize(
    'chunks, expected', [([], 'no message'), ([f'{ATTACH_REFUSAL}\n'], ATTACH_REFUSAL)], ids=['silent', 'refusal']
)
async def test_an_attach_whose_stderr_does_not_end_still_ends_the_start_with_what_it_said(
    monkeypatch, chunks, expected, end
):
    """Something kubectl left behind may hold its stderr open, or the read fails: what came before is kept."""
    monkeypatch.setattr(k8, 'CONST_LOOK_TIMEOUT', 0.05)
    cli = FakeKubectl()
    _attach_that_breaks(cli, chunks, end)
    with pytest.raises(K8sError) as raised:
        await asyncio.wait_for(_launcher(cli).start(_spec()), 5)
    assert str(raised.value) == f'kubectl attach ended before it took the task: {expected}'
    assert cli.calls[-1].args[:3] == ['delete', 'job', cli.job]


@pytest.mark.parametrize('cut', [False, True], ids=['whole', 'cut'])
async def test_what_an_attach_that_ended_said_is_masked_before_it_is_cut(cut):
    """What kubectl wrote in the start's error is masked before it is cut: no piece of a held value is left."""
    said = _cut_through_the_secret() if cut else f'{ATTACH_REFUSAL} {TASK_SECRET}'
    cli = FakeKubectl()
    _attach_that_breaks(cli, [f'{said}\n'])
    with pytest.raises(K8sError) as raised:
        await _launcher(cli).start(_spec(scrub=_masked))
    assert TASK_SECRET[-10:] not in str(raised.value)
    assert str(raised.value) == f'kubectl attach ended before it took the task: {_masked(said)[-4000:]}'


@pytest.mark.parametrize('then', ['blanks', 'refusal'])
async def test_a_value_cut_at_the_start_of_the_kept_window_never_shows(then):
    """Only the attach's last 16000 bytes are kept: the line they start inside goes, and a piece of a value with it."""
    told = f'\n{ATTACH_REFUSAL}\n' if then == 'refusal' else ''
    # The kept bytes start with the value's last 10 characters; blanks, which the strip drops, fill the rest
    said = f'{TASK_SECRET}{told}{" " * (16000 - 10 - len(told))}'
    cli = FakeKubectl()
    _attach_that_breaks(cli, [said])
    with pytest.raises(K8sError) as raised:
        await _launcher(cli).start(_spec(scrub=_masked))
    expected = ATTACH_REFUSAL if told else '(one line longer than the last 16000 bytes kept, not shown)'
    assert str(raised.value) == f'kubectl attach ended before it took the task: {expected}'


async def test_a_start_that_is_cancelled_deletes_the_job():
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', '')]
    starting = asyncio.ensure_future(_launcher(cli).start(_spec()))
    while 'create' not in cli.log and not starting.done():
        await asyncio.sleep(0)
    assert 'create' in cli.log, starting.exception()
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert cli.calls[-1].args[:3] == ['delete', 'job', cli.job]


async def test_a_stop_while_the_pod_is_pending_cancels_the_start_and_deletes_the_job(monkeypatch):
    """No room in the cluster, or an image still pulling: the stop does not wait out the start's timeout (#3503)."""
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', 'ContainerCreating')]
    reached = asyncio.Event()
    create = cli.responses['create']
    cli.responses['create'] = lambda args, stdin: reached.set() or create(args, stdin)
    await _stop_while_starting(_launcher(cli), reached, monkeypatch)
    assert cli.calls[-1].args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']


@pytest.mark.parametrize(
    'at, fields',
    [('pending', {}), ('attach', {}), ('drain', {'mayHaveRun': True}), ('port-forward', {'mayHaveRun': True})],
)
async def test_a_start_the_server_cut_says_whether_the_pod_was_given_its_task(at, fields, monkeypatch):
    """A pod, running or not, only waits until the start stream comes; then it works, the port-forward up or not (#4532)."""
    cli = FakeKubectl()
    reached = asyncio.Event()

    async def held(*args):
        """A step that never comes back."""
        reached.set()
        await asyncio.Event().wait()

    attach, spawn, create = cli.attach, cli.spawn, cli.responses['create']

    async def attach_whose_drain_is_held(args):
        process = await attach(args)
        process.stdin.drain = held
        return process

    if at == 'pending':
        cli.pod_events = [('Pending', '', '', 'ContainerCreating')]
        cli.responses['create'] = lambda args, stdin: reached.set() or create(args, stdin)
    elif at == 'attach':
        cli.attach = held
    elif at == 'drain':
        cli.attach = attach_whose_drain_is_held
    else:
        cli.spawn = lambda args: held() if args[0] == at else spawn(args)
    assert await _fields_of_a_start_the_server_cut(_launcher(cli), reached, monkeypatch) == fields


async def test_a_stop_during_create_deletes_the_job_the_api_server_makes_after_it(monkeypatch):
    """A stop while kubectl create runs: the API server makes the Job even when its kubectl is killed, and a delete
    right after the kill can find nothing yet (#3503). The start waits for the create's answer, then deletes the Job.
    """
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', '')]
    api_server = _MadeLate(
        cli,
        created=lambda args, stdin: json.loads(stdin)['metadata']['name'] if args[0] == 'create' else None,
        removed=lambda args: args[2:3] if args[:2] == ['delete', 'job'] else [],
    )
    await _stop_while_starting(_launcher(cli), api_server.reached, monkeypatch)
    assert not await api_server.left(), 'the Job the API server made after the stop is left'
    assert cli.calls[-1].args == ['delete', 'job', cli.job, '--ignore-not-found', '--wait=false']


# ---------------------------------------------------------------------------
# The launch line
# ---------------------------------------------------------------------------


def _line_drain(cli, drain):
    """The attach takes the start stream as before; the drain after it, the launch line's, is ``drain``."""
    original = cli.attach

    async def attach(args):
        process = await original(args)
        drains = [process.stdin.drain, drain]
        process.stdin.drain = lambda: drains.pop(0)()
        return process

    cli.attach = attach


async def test_the_launch_line_follows_the_start_stream_on_the_attach_stdin_once():
    """Right after the bytes the bootstrap reads, in order, once start has returned; stdin stays open.

    Before: k8s said nothing of the line, so every launch with one (any env value) was refused.
    """
    cli = FakeKubectl()
    line = LaunchLine(egress=dict(EGRESS)).encode()
    launch = await _launcher(cli).start(_spec(launch_line=line))
    try:
        assert cli.log == ['delete', 'get', 'watch', 'create', 'attach', 'write', 'drain', 'port-forward']
        start_stream = cli.attach_process.stdin.written
        await asyncio.wait_for(launch._delivery, timeout=5)
        assert cli.log[-2:] == ['write', 'drain'] and cli.log.count('write') == 2
        assert cli.attach_process.stdin.written == start_stream + line
        # The bootstrap takes exactly the start stream: what follows it is the engine's
        assert cli.container()['args'][4] == str(len(start_stream))
        assert cli.attach_process.stdin.closed is False
        assert CONST_LAUNCH_LINE_FLAG in cli.container()['args']
    finally:
        await launch.cleanup()


async def test_a_launch_line_over_its_cap_is_refused_before_any_kubectl_command():
    """The runtime's own check, as spawn's: no Job, no watch and no port, so nothing to give back."""
    cli = FakeKubectl()
    server = _server()
    over = LaunchLine(egress={**EGRESS, 'token': 'q' * (CONST_LAUNCH_LINE_MAX_BYTES + 1)}).encode()

    with pytest.raises(RuntimeError, match=f'over its cap of {CONST_LAUNCH_LINE_MAX_BYTES}$'):
        await _launcher(cli, server=server).start(_spec(launch_line=over))

    assert cli.log == []
    server.assign_port.assert_not_called()


async def test_the_launch_line_reaches_the_attach_stdin_and_nothing_else(monkeypatch):
    """No byte of it in the Job, on a kubectl command line, in the start stream, in a log line or on the launch."""
    said = []
    monkeypatch.setattr(k8, 'debug', said.append)
    monkeypatch.setattr(spawn, 'debug', said.append)
    cli = FakeKubectl()
    line = LaunchLine(egress=dict(EGRESS)).encode()
    launch = await _launcher(cli).start(_spec(launch_line=line))
    try:
        await asyncio.wait_for(launch._delivery, timeout=5)
        kept = repr(vars(launch))
    finally:
        await launch.cleanup()

    written = cli.attach_process.stdin.written
    assert written.endswith(line)
    # The Job is the one object the cluster is given; its pod template, labels and annotations are in it
    assert cli.commands().count('create') == 1 and cli.manifest()['kind'] == 'Job'
    commands = json.dumps([[call.args for call in cli.calls], cli.attached, cli.spawned])
    given = b''.join(call.stdin for call in cli.calls if call.stdin)
    # The capture works: prepare logs the namespace it uses
    assert said
    found = _secrets_in(
        commands.encode('utf-8') + given + written[: -len(line)] + '\n'.join(said + [kept]).encode('utf-8')
    )
    assert found == []


async def test_cleanup_stops_a_launch_line_write_the_engine_never_took():
    """The pod goes before its engine read the line: the waiting write is cancelled, nothing is raised."""
    cli = FakeKubectl()
    gate = asyncio.Event()
    _line_drain(cli, gate.wait)
    launch = await _launcher(cli).start(_spec(launch_line=LaunchLine(egress=dict(EGRESS)).encode()))
    delivery = launch._delivery
    try:
        await asyncio.sleep(0)
        assert cli.log[-1] == 'write' and not delivery.done()
        await launch.cleanup()
        await asyncio.wait({delivery}, timeout=5)
        assert delivery.cancelled()
    finally:
        gate.set()


async def test_an_engine_that_ends_before_reading_the_launch_line_is_logged_by_the_error_type_only(monkeypatch):
    """The failed write is logged with its type, never the line; nothing is raised into the event loop."""
    said = []
    monkeypatch.setattr(spawn, 'debug', said.append)
    cli = FakeKubectl()

    async def broken():
        raise BrokenPipeError(32, 'Broken pipe')

    _line_drain(cli, broken)
    launch = await _launcher(cli).start(_spec(launch_line=LaunchLine(egress=dict(EGRESS)).encode()))
    try:
        await asyncio.wait_for(launch._delivery, timeout=5)
        assert said == ['The launch line was not delivered to the engine: BrokenPipeError']
    finally:
        await launch.cleanup()


# ---------------------------------------------------------------------------
# What is refused before anything is created
# ---------------------------------------------------------------------------


async def test_loopback_addresses_move_to_the_host_alias():
    cli = FakeKubectl()
    await _launcher(cli, host_alias='host.docker.internal').start(_spec())
    assert '--modelserver=host.docker.internal:5590' in cli.container()['args']


@pytest.mark.parametrize(
    'overrides',
    [
        {'modelserver': 'localhost:5590'},
        {'modelserver': 'ws://127.0.0.1:5590/models'},
        {'modelserver': '127.0.0.2:5590'},
        # Every spelling a pod's C library dials as the pod itself (#3508)
        {'modelserver': 'localhost.:5590'},
        {'modelserver': 'models.localhost:5590'},
        {'modelserver': '127.1:5590'},
        {'modelserver': '0x7f000001:5590'},
        {'modelserver': '2130706433:5590'},
        {'modelserver': '0.0.0.0:5590'},
        {'modelserver': '[::]:5590'},
        {'modelserver': '[::ffff:127.0.0.1]:5590'},
    ],
)
async def test_a_loopback_address_without_an_alias_is_refused_before_anything_is_created(overrides):
    cli = FakeKubectl()
    with pytest.raises(K8sError, match='RR_K8S_HOST_ALIAS') as refused:
        await _launcher(cli, host_alias='').start(_spec(**overrides))
    assert '--modelserver' in str(refused.value)
    # The setting is named; the address itself is never repeated
    assert '127.0.0.1' not in str(refused.value)
    assert overrides['modelserver'].rsplit(':', 1)[0] not in str(refused.value)
    assert 'create' not in cli.commands()


@pytest.mark.parametrize('modelserver', ['model.rocketride.dev:443', 'WSS://model.rocketride.dev:443'])
async def test_addresses_of_other_hosts_need_no_alias(modelserver):
    cli = FakeKubectl()
    await _launcher(cli, host_alias='').start(_spec(modelserver=modelserver))
    assert f'--modelserver={modelserver}' in cli.container()['args']


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def _pod_metrics(*usages, pod='rr-x-abc', **timestamp):
    """What the metrics API answers for the namespace: here one pod, one usage per container, and a ``timestamp``."""
    # The first container is the task's, as the launcher names it; the others were put beside it
    containers = [{'name': f'sidecar-{i}' if i else 'task', 'usage': usage} for i, usage in enumerate(usages)]
    return json.dumps(
        {
            'kind': 'PodMetricsList',
            'items': [{'metadata': {'name': pod}, **timestamp, 'window': '15s', 'containers': containers}],
        }
    )


def _sampler(cli, pod='rr-x-abc'):
    """The sampler of one pod, on the namespace's list."""
    return K8sMetricsSampler(PodMetrics(cli, 'rocketride-tasks', SELECTOR), pod, cli, '1')


async def test_metrics_sampler_reads_cpu_and_memory():
    """Nanocores to percent summed over cores, the way psutil reports it."""
    cli = FakeKubectl(metrics=CliResult(0, _pod_metrics({'cpu': '1502500000n', 'memory': '262144Ki'}), ''))
    assert await _sampler(cli).sample() == (pytest.approx(150.25), 256 * 1024**2, None)
    assert cli.calls[0].args == ['get', '--raw', METRICS_PATH]
    assert cli.calls[0].timeout == 60.0


@pytest.mark.parametrize(
    'timestamp, end',
    [
        ('2026-11-26T10:00:15Z', datetime(2026, 11, 26, 10, 0, 15, tzinfo=timezone.utc).timestamp()),
        ('2026-11-26T12:00:15.5+02:00', datetime(2026, 11, 26, 10, 0, 15, 500000, tzinfo=timezone.utc).timestamp()),
        # No time zone, no time, no string, null: the end is unknown, the usage still reads (no key: the tests below)
        ('2026-11-26T10:00:15', None),
        ('yesterday', None),
        (1764151215, None),
        (None, None),
    ],
)
async def test_a_reading_carries_when_its_window_ended(timestamp, end):
    """The API averages the usage over [timestamp - window, timestamp]: the reading says when that window ended."""
    cli = FakeKubectl(metrics=CliResult(0, _pod_metrics({'cpu': '1', 'memory': '1Mi'}, timestamp=timestamp), ''))
    assert await _sampler(cli).sample() == (pytest.approx(100.0), 2**20, end)


async def test_metrics_sampler_reads_the_tasks_cpu_and_the_pods_memory():
    """Billed by the rate or by the total, the CPU is the task container's: a mesh's sidecar is not in either."""
    cli = FakeKubectl(
        metrics=CliResult(0, _pod_metrics({'cpu': '250m', 'memory': '1Mi'}, {'cpu': '1', 'memory': '1024'}), '')
    )
    assert await _sampler(cli).sample() == (pytest.approx(25.0), 2**20 + 1024, None)


def _exec_answer(total='usage_usec 4000000\nuser_usec 3\n', own='0::/\n', v1=None):
    """How ``kubectl exec ... cat <path>`` answers: the pod's total, and the cgroup its process sees itself in."""

    def answer(args, stdin):
        """The file at the last argument; a CliResult is given as it is, None is a file that is not there."""
        text = {'/sys/fs/cgroup/cpu.stat': total, '/proc/self/cgroup': own}.get(args[-1])
        if args[-1] == '/sys/fs/cgroup/cpuacct/cpuacct.usage':
            text = v1
        if text is None:
            return CliResult(1, '', '/bin/cat: no such file\ncommand terminated with exit code 1\n')
        return CliResult(0, text, '')

    return answer


async def test_the_pod_cpu_total_is_read_with_kubectl_exec():
    """The total comes from the task container's own cgroup, so what the pod used before its end is read as it is."""
    cli = FakeKubectl(exec=_exec_answer())
    assert await _sampler(cli).cpu_seconds() == pytest.approx(4.0)
    assert cli.calls[0].args == ['exec', 'rr-x-abc', '-c', 'task', '--', '/bin/cat', '/sys/fs/cgroup/cpu.stat']
    assert cli.calls[0].timeout == 3.0 and cli.calls[0].output_limit == 8192


@pytest.mark.parametrize(
    'text, seconds',
    [
        ('usage_usec 1500000\nuser_usec 1000000\nsystem_usec 500000\nnr_periods 0\n', 1.5),
        ('2500000000\n', 2.5),
        ('', None),
        ('usage_usec soon\n', None),
        ('permission denied', None),
        ('²\n', None),
        ('9' * 5000, None),
        ('usage_usec ' + '9' * 5000 + '\n', None),
    ],
    ids=['v2', 'v1', 'empty', 'not-a-number', 'text', 'not-ascii', 'v1-too-long', 'v2-too-long'],
)
def test_a_cgroups_cpu_total_is_read_in_seconds(text, seconds):
    """A cgroup v2 cpu.stat counts microseconds, a v1 cpuacct.usage nanoseconds; the task can print anything else."""
    assert k8.parse_cgroup_cpu(text) == seconds


async def test_a_cgroup_v1_node_is_found_once_and_then_asked_first():
    """cpu.stat is not there on cgroup v1: the next path is tried, and remembered for the next reading."""
    cli = FakeKubectl(exec=_exec_answer(total=None, v1='3000000000\n'))
    sampler = _sampler(cli)
    assert await sampler.cpu_seconds() == pytest.approx(3.0)
    assert [call.args[-1] for call in cli.calls] == ['/sys/fs/cgroup/cpu.stat', '/sys/fs/cgroup/cpuacct/cpuacct.usage']
    assert await sampler.cpu_seconds() == pytest.approx(3.0)
    assert cli.calls[-1].args[-1] == '/sys/fs/cgroup/cpuacct/cpuacct.usage' and len(cli.calls) == 3


async def test_the_hosts_cgroup_is_never_billed():
    """In the host's cgroup namespace cpu.stat is every process on the node: it is not a task's total, nor asked again."""
    cli = FakeKubectl(exec=_exec_answer(own='0::/kubepods.slice/pod1.scope\n'))
    sampler = _sampler(cli)
    assert await sampler.cpu_seconds() is None
    asked = len(cli.calls)
    assert await sampler.cpu_seconds() is None
    assert len(cli.calls) == asked == 2


@pytest.mark.parametrize(
    'failure',
    [
        CliResult(1, '', 'exec failed'),
        CliResult(1, '', 'command terminated with exit code 137'),
        K8sError('kubectl exec timed out after 3 s'),
        CliResult(0, '', ''),
        CliResult(0, '12:cpu:/kubepods/pod1\n', ''),
    ],
    ids=['refused', 'killed', 'timeout', 'empty', 'no-v2-line'],
)
async def test_a_look_at_the_cgroup_that_failed_is_not_taken_for_the_containers_own(failure):
    """A /proc/self/cgroup that does not say whose it is shows nothing: nothing is billed, and the look is made again."""
    looks = []
    answered = _exec_answer()

    def answer(args, stdin):
        """The first look at the process's cgroup fails; the next one shows the container's own."""
        if args[-1] == '/proc/self/cgroup':
            looks.append(args)
            if len(looks) == 1:
                if isinstance(failure, Exception):
                    raise failure
                return failure
        return answered(args, stdin)

    sampler = _sampler(FakeKubectl(exec=answer))
    assert await sampler.cpu_seconds() is None
    assert await sampler.cpu_seconds() == pytest.approx(4.0)


@pytest.mark.parametrize(
    'answer, asked',
    [
        # Each file is looked for
        (_exec_answer(total=None), 3),
        (CliResult(1, '', 'Error from server (Forbidden): pods "rr-x-abc" is forbidden'), 1),
    ],
    ids=['no-file', 'no-right'],
)
async def test_a_total_that_cannot_be_read_at_all_is_not_asked_for_at_every_sample(monkeypatch, answer, asked):
    """The next samples start no more commands for it until a minute has gone."""
    clock = [5000.0]
    monkeypatch.setattr(k8, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    cli = FakeKubectl(exec=answer)
    sampler = _sampler(cli)
    assert await sampler.cpu_seconds() is None
    assert await sampler.cpu_seconds() is None
    assert len(cli.calls) == asked
    clock[0] += 60.0
    cli.responses['exec'] = _exec_answer(total=None, v1='7000000000')
    assert await sampler.cpu_seconds() == pytest.approx(7.0)


async def test_one_exec_that_failed_costs_one_reading(monkeypatch):
    """The connection broke, or the container was not up yet: no other file is asked for, and the next sample reads."""
    cli = FakeKubectl(exec=CliResult(1, '', 'error: unable to upgrade connection: container not found ("task")'))
    sampler = _sampler(cli)
    assert await sampler.cpu_seconds() is None
    assert len(cli.calls) == 1
    cli.responses['exec'] = _exec_answer()
    assert await sampler.cpu_seconds() == pytest.approx(4.0)


async def test_a_pod_without_a_cpu_limit_has_no_total():
    """Nothing would hold a figure the task made up, which other callers of a shared engine pay a share of."""
    cli = FakeKubectl(exec=_exec_answer())
    sampler = K8sMetricsSampler(PodMetrics(cli, 'rocketride-tasks', SELECTOR), 'rr-x-abc', cli, '0')
    assert await sampler.cpu_seconds() is None
    assert cli.calls == []


async def test_a_refused_exec_is_said_once_and_no_other_task_asks_for_a_while(monkeypatch):
    """A role without pods/exec refuses every task: one line names the right, and tasks do not start a kubectl each."""
    clock, said = [5000.0], []
    monkeypatch.setattr(k8, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    monkeypatch.setattr(k8, 'warning', said.append)
    refusal = CliResult(1, '', 'Error from server (Forbidden): pods "rr-a" is forbidden: cannot create "pods/exec"')
    cli = FakeKubectl(exec=refusal)
    metrics = PodMetrics(cli, 'rocketride-tasks', SELECTOR)
    a, b = K8sMetricsSampler(metrics, 'rr-a', cli, '1'), K8sMetricsSampler(metrics, 'rr-b', cli, '1')
    assert await a.cpu_seconds() is None and await b.cpu_seconds() is None
    clock[0] += 60.0
    assert await b.cpu_seconds() is None
    assert len(cli.calls) == 2 and len(said) == 1
    assert '`pods/exec`' in said[0] and 'rr-a' in said[0]
    # Granted, then taken away: said again
    clock[0] += 60.0
    cli.responses['exec'] = _exec_answer()
    assert await a.cpu_seconds() == await b.cpu_seconds() == pytest.approx(4.0)
    cli.responses['exec'] = refusal
    assert await a.cpu_seconds() is None
    assert len(said) == 2


async def test_a_container_cannot_pass_for_a_refusing_api_server(monkeypatch):
    """What a command in the pod prints is the task's to write: it must not stop the other tasks' readings."""
    said = []
    monkeypatch.setattr(k8, 'warning', said.append)
    forged = 'Error from server (Forbidden): no\ncommand terminated with exit code 1\n'
    cli = FakeKubectl(exec=lambda args, stdin: CliResult(1, '', forged) if args[1] == 'rr-a' else good(args, stdin))
    good = _exec_answer()
    metrics = PodMetrics(cli, 'rocketride-tasks', SELECTOR)
    assert await K8sMetricsSampler(metrics, 'rr-a', cli, '1').cpu_seconds() is None
    assert await K8sMetricsSampler(metrics, 'rr-b', cli, '1').cpu_seconds() == pytest.approx(4.0)
    assert said == []


@pytest.mark.parametrize('held', ['/sys/fs/cgroup/cpu.stat', '/proc/self/cgroup'])
async def test_a_task_that_holds_its_reading_up_costs_one_bound_not_one_per_file(monkeypatch, held):
    """The task can stop every cat in its pod: the reading ends in time for the metrics API's to bill the end instead."""
    monkeypatch.setattr(k8, 'CGROUP_READ_TIMEOUT', 0.05)
    answered, asked = _exec_answer(), []

    async def cat(path):
        """The held file never comes."""
        asked.append(path)
        if path == held:
            await asyncio.Event().wait()
        return answered([path], None).stdout

    assert await asyncio.wait_for(k8.CgroupCpuReader(cat).seconds(), timeout=30) is None
    assert asked[-1] == held and len(asked) <= 2


@pytest.mark.parametrize(
    'window, seconds',
    [('15.5s', 15.5), ('1m0.5s', 60.5), ('1h2m3s', 3723.0), ('0s', None), ('', None), ('500ms', None), (None, None)],
)
async def test_a_reading_says_the_window_it_was_measured_over(window, seconds):
    """
    The API's timestamp is the window's end and its length is beside it; a pod it says neither for has no window.

    The CPU in it is the task's own (half a core): what a mesh's sidecar uses is not billed as the task's.
    """
    usages = ({'cpu': '500m', 'memory': '1Mi'}, {'cpu': '3', 'memory': '1Mi'})
    item = json.loads(_pod_metrics(*usages, timestamp='2026-11-26T10:00:15Z'))
    item['items'][0]['window'] = window
    sampler = _sampler(FakeKubectl(metrics=CliResult(0, json.dumps(item), '')))
    assert sampler.last_window is None
    _, _, end = await sampler.sample()
    assert sampler.last_window == ((end - seconds, end, seconds / 2) if seconds else None)


@pytest.mark.parametrize(
    'usages',
    [
        ({'cpu': '500m'},),
        ({'cpu': '500m', 'memory': 'lots'},),
        ({'cpu': '500m', 'memory': '1Mi'}, {'cpu': '3'}),
        ({'cpu': '500m', 'memory': '1Mi'}, 'unavailable'),
    ],
    ids=['none', 'unreadable', 'sidecar-without', 'sidecar-unreadable'],
)
async def test_a_pod_without_its_memory_is_no_reading_and_keeps_its_window(usages):
    """The CPU the API measured for the task holds the pod's own total, so it is not dropped with the reading."""
    listed = _pod_metrics(*usages, timestamp='2026-11-26T10:00:15Z')
    sampler = _sampler(FakeKubectl(metrics=CliResult(0, listed, '')))
    assert await sampler.sample() is None
    end = datetime(2026, 11, 26, 10, 0, 15, tzinfo=timezone.utc).timestamp()
    assert sampler.last_window == (end - 15.0, end, 7.5)


@pytest.mark.parametrize(
    'result',
    [
        CliResult(
            1, '', 'Error from server (Forbidden): pods "rr-x-abc" is forbidden: cannot create resource "pods/exec"'
        ),
        CliResult(1, '', 'Error from server (NotFound): pods "rr-x-abc" not found'),
        OSError('no kubectl'),
    ],
    ids=['no-exec-right', 'pod-gone', 'no-kubectl'],
)
async def test_a_pod_that_cannot_be_exec_read_has_no_total(result):
    """Without the exec right (or without the pod) the sampler has no total, and billing falls back to the metrics API."""

    def answer(args, stdin):
        """What kubectl says, or that it cannot run."""
        if isinstance(result, Exception):
            raise result
        return result

    assert await _sampler(FakeKubectl(exec=answer)).cpu_seconds() is None


@pytest.mark.parametrize(
    'cpus, limit', [('500m', 0.5), ('2', 2.0), ('0', None), ('', None), ('1e0', 1.0), ('5E-1', 0.5)]
)
def test_the_sampler_says_how_many_cores_the_pod_can_use(cpus, limit):
    """No difference of the total can be more than that many cores for the time: a limit of 0 limits nothing."""
    cli = FakeKubectl()
    sampler = K8sMetricsSampler(PodMetrics(cli, 'rocketride-tasks', SELECTOR), 'rr-x-abc', cli, cpus)
    assert sampler.cpu_limit == limit


@pytest.mark.parametrize(
    'cli, error',
    [(KubectlCli, K8sError), (docker_runtime.DockerCli, docker_runtime.DockerError)],
    ids=['k8s', 'docker'],
)
async def test_a_killed_cli_whose_helper_holds_its_pipes_is_not_waited_for(monkeypatch, cli, error):
    """A credential plugin or an ssh outlives the CLI that started it, with its stderr: the command's bound still holds."""
    monkeypatch.setattr(launcher_base, 'CONST_DRAIN_TIMEOUT', 0.01)
    killed = []

    async def communicate(stdin=None):
        """The pipes never close."""
        await asyncio.Event().wait()

    async def spawn(*args, **kwargs):
        """A CLI that hangs."""
        return SimpleNamespace(returncode=None, kill=lambda: killed.append(True), communicate=communicate)

    monkeypatch.setattr(k8.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(error, match='get timed out after 0.01 s'):
        await asyncio.wait_for(cli().run(['get', 'pods'], timeout=0.01), timeout=30)
    assert killed == [True]


async def test_the_pipes_a_killed_clis_helper_holds_are_closed_on_this_side(monkeypatch, tmp_path):
    """A real helper that outlives its CLI: the server keeps no descriptor for it, however many commands it runs."""
    monkeypatch.setattr(launcher_base, 'CONST_DRAIN_TIMEOUT', 0.05)
    alive = tmp_path / 'alive'
    alive.touch()
    helper = f'import os, time\nwhile os.path.exists({str(alive)!r}): time.sleep(0.05)'
    cli = (
        'import subprocess, sys, time\n'
        f'subprocess.Popen([sys.executable, "-c", {helper!r}], stdout=sys.stdout, stderr=sys.stderr)\n'
        'print("started", flush=True)\n'
        'time.sleep(3600)'
    )
    pipe = asyncio.subprocess.PIPE
    process = await asyncio.create_subprocess_exec(sys.executable, '-c', cli, stdout=pipe, stderr=pipe)
    try:
        assert (await process.stdout.readline()).strip() == b'started'
        process.kill()
        await launcher_base.drain_killed(process)
        assert all(process._transport.get_pipe_transport(fd).is_closing() for fd in (1, 2))
    finally:
        alive.unlink()


async def test_a_kubectl_command_that_prints_without_end_is_killed_at_its_output_limit(monkeypatch):
    """The task can write to the output of an exec in its pod: what the server holds of it is bounded."""
    real_exec = asyncio.create_subprocess_exec

    async def spawn(executable, *args, **kwargs):
        """A program that prints without end, in kubectl's place."""
        script = "import sys\nwhile True: sys.stdout.write('x' * 65536)"
        return await real_exec(sys.executable, '-c', script, **kwargs)

    monkeypatch.setattr(k8.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(K8sError, match='kubectl exec was cut: more than 8192 bytes'):
        await KubectlCli().run(['exec', 'rr-x-abc'], check=False, timeout=60, output_limit=8192)


async def test_one_metrics_request_serves_every_task(monkeypatch):
    """Every task reads its own pod out of one list, taken again only once it is older than the interval."""
    listed = {
        'items': [
            {'metadata': {'name': 'rr-a'}, 'containers': [{'name': 'task', 'usage': {'cpu': '1', 'memory': '1Mi'}}]},
            {'metadata': {'name': 'rr-b'}, 'containers': [{'name': 'task', 'usage': {'cpu': '500m', 'memory': '2Mi'}}]},
        ]
    }
    cli = FakeKubectl(metrics=CliResult(0, json.dumps(listed), ''))
    metrics = PodMetrics(cli, 'rocketride-tasks', SELECTOR)
    a, b = K8sMetricsSampler(metrics, 'rr-a', cli), K8sMetricsSampler(metrics, 'rr-b', cli)
    assert await asyncio.gather(a.sample(), b.sample(), a.sample()) == [
        (pytest.approx(100.0), 2**20, None),
        (pytest.approx(50.0), 2 * 2**20, None),
        (pytest.approx(100.0), 2**20, None),
    ]
    assert cli.commands() == ['get']
    monkeypatch.setattr(PodMetrics, 'min_interval', 0.0)
    await b.sample()
    assert cli.commands() == ['get', 'get']


@pytest.mark.parametrize(
    'result',
    [
        # No metrics API in the cluster
        CliResult(1, '', 'Error from server (NotFound): the server could not find the requested resource'),
        # No sample of this pod yet
        CliResult(0, _pod_metrics({'cpu': '1', 'memory': '1Mi'}, pod='rr-other'), ''),
        CliResult(0, 'not json', ''),
        CliResult(0, '[]', ''),
        CliResult(0, '{"items": 5}', ''),
        CliResult(0, _pod_metrics(), ''),
        CliResult(0, _pod_metrics({'cpu': 'lots', 'memory': '1Mi'}), ''),
        CliResult(0, _pod_metrics({'memory': '1Mi'}), ''),
    ],
)
async def test_metrics_sampler_returns_none_when_it_cannot_read(result):
    cli = FakeKubectl(metrics=result)
    assert await _sampler(cli).sample() is None


async def test_a_pod_that_cannot_be_read_does_not_cost_the_others_their_reading():
    listed = {
        'items': [
            {'metadata': {}, 'containers': [{'usage': {'cpu': '1', 'memory': '1Mi'}}]},
            {
                'metadata': {'name': 'rr-x-abc'},
                'containers': [{'name': 'task', 'usage': {'cpu': '1', 'memory': '1Mi'}}],
            },
            {'metadata': {'name': 'rr-bad'}, 'containers': [{'name': 'task', 'usage': 'unavailable'}]},
            {'metadata': {'name': 'rr-false'}, 'containers': [{'name': 'task', 'usage': False}]},
            {'metadata': {'name': 'rr-unsampled'}, 'containers': [{'name': 'task'}]},
        ]
    }
    cli = FakeKubectl(metrics=CliResult(0, json.dumps(listed), ''))
    assert await _sampler(cli).sample() == (pytest.approx(100.0), 2**20, None)
    # The pod whose usage is not an object has no reading, the same listing still serves the other
    assert await _sampler(cli, pod='rr-bad').sample() is None
    # A usage that is there but not an object is not kept; one the API left out still lists the container
    metrics = PodMetrics(cli, 'rocketride-tasks', SELECTOR)
    assert await metrics.usages('rr-bad') == []
    assert await metrics.usages('rr-false') == []
    assert await metrics.usages('rr-unsampled') == [{}]


async def test_a_listing_that_fails_is_taken_again_by_the_next_task(monkeypatch):
    """Whatever a listing dies of, it does not stay in the way of the next one."""
    monkeypatch.setattr(PodMetrics, 'min_interval', 0.0)
    cli = FakeKubectl(metrics=CliResult(0, _pod_metrics({'cpu': '1', 'memory': '1Mi'}), ''))
    answer = cli.run

    async def broken(args, *, stdin=None, check=True, timeout=None):
        raise RuntimeError('the subprocess layer gave up')

    cli.run = broken
    sampler = _sampler(cli)
    with pytest.raises(RuntimeError):
        await sampler.sample()
    cli.run = answer
    assert await sampler.sample() == (pytest.approx(100.0), 2**20, None)


@pytest.mark.parametrize(
    'error',
    [OSError('no kubectl binary'), ValueError('no time in the answer'), AttributeError('no items in the answer')],
    ids=['os-error', 'value-error', 'attribute-error'],
)
async def test_a_listing_that_cannot_run_is_logged_once(monkeypatch, error):
    """A list that fails for a reason other than K8sError says why, once (#4537)."""
    monkeypatch.setattr(PodMetrics, 'min_interval', 0.0)
    logged = []
    monkeypatch.setattr(k8, 'warning', logged.append)
    cli = FakeKubectl()

    async def failing(args, *, stdin=None, check=True, timeout=None):
        raise error

    cli.run = failing
    sampler = _sampler(cli)
    assert await sampler.sample() is None
    assert await sampler.sample() is None
    assert [line for line in logged if 'cannot be listed' in line] == [
        f'[k8s] the pod metrics cannot be listed, tasks read no CPU or memory: {error}'
    ]


def _forward_fails_after_the_attach(cli, said, ended):
    """The port-forward fails; before it does, the attach writes ``said``, then exits, or only closes its stderr."""
    cli.forward_says = ['error: unable to forward port\n', '']
    spawn_forward = cli.spawn

    async def spawn(args):
        """The attach's turn comes just before the port-forward's."""
        if args[0] == 'port-forward':
            if said:
                cli.attach_process.stderr.feed(said)
            if ended:
                cli.attach_process.exit(1)
            else:
                # Still running, its stderr at an end: a read would find the words at once, with no clock to wait for
                cli.attach_process.stderr.close()
        return await spawn_forward(args)

    cli.spawn = spawn


@pytest.mark.parametrize(
    'said, ended, carried',
    [
        ('Error from server (Forbidden): pods/attach\n', True, True),
        ('', True, False),
        ('Error from server (Forbidden): pods/attach\n', False, False),
    ],
    ids=['attach-ended', 'attach-ended-silently', 'attach-running'],
)
async def test_a_later_step_that_fails_carries_what_an_ended_attach_said(said, ended, carried):
    """An attach refused after the start stream was taken names itself in the error; running or silent, adds nothing (#4537)."""
    cli = FakeKubectl()
    _forward_fails_after_the_attach(cli, said, ended)
    with pytest.raises(K8sError) as raised:
        await _launcher(cli).start(_spec())
    assert 'port-forward to pod' in str(raised.value)
    assert ('kubectl attach had ended' in str(raised.value)) is carried
    ended_said = str(raised.value).endswith('; kubectl attach had ended: Error from server (Forbidden): pods/attach')
    assert ended_said is carried


@pytest.mark.parametrize('ended', [True, False], ids=['attach-ended', 'attach-running'])
@pytest.mark.parametrize(
    'step, error',
    [('port-pool', RuntimeError), ('forward-spawn', OSError)],
    ids=['port-pool-used-up', 'port-forward-cannot-run'],
)
async def test_a_later_step_that_fails_with_another_error_carries_what_an_ended_attach_said(step, error, ended):
    """The port pool used up or a port-forward that cannot run, after a refused attach, names the attach too (#4537)."""
    cli = FakeKubectl()
    server = _server()
    failure = error('no port is left' if step == 'port-pool' else 'too many open files')

    def attach_refused_then_fail(*args):
        """The attach writes its refusal and exits, or only closes its stderr; then the step fails."""
        cli.attach_process.stderr.feed('Error from server (Forbidden): pods/attach\n')
        if ended:
            cli.attach_process.exit(1)
        else:
            cli.attach_process.stderr.close()
        raise failure

    if step == 'port-pool':
        server.assign_port.side_effect = attach_refused_then_fail
    else:
        spawn = cli.spawn

        async def spawn_or_fail(args):
            """The port-forward cannot run; the watch can."""
            if args[0] == 'port-forward':
                attach_refused_then_fail()
            return await spawn(args)

        cli.spawn = spawn_or_fail
    with pytest.raises((RuntimeError, OSError)) as raised:
        await _launcher(cli, server=server).start(_spec())
    if ended:
        assert type(raised.value) is K8sError
        assert str(raised.value) == f'{failure}; kubectl attach had ended: Error from server (Forbidden): pods/attach'
    else:
        assert raised.value is failure


@pytest.mark.parametrize('reach', ['forward', 'pod'])
async def test_a_removed_pods_error_carries_what_an_ended_attach_said(reach):
    """A pod removed after a refused attach names the attach too; dialled by its IP, no later step can fail (#4537)."""
    cli = FakeKubectl()
    original = cli.attach

    async def attach_then_lose_the_pod(args):
        """While the stream is sent, the attach writes its refusal and exits, and the pod is deleted."""
        process = await original(args)

        async def drain():
            process.stderr.feed('Error from server (Forbidden): pods/attach\n')
            process.exit(1)
            cli.emit('Running', event='DELETED')
            await _settle()

        process.stdin.drain = drain
        return process

    cli.attach = attach_then_lose_the_pod
    with pytest.raises(K8sError) as raised:
        await _launcher(cli, reach=reach).start(_spec())
    assert str(raised.value) == (
        f'Pod {cli.pod} was removed before it took the task; '
        'kubectl attach had ended: Error from server (Forbidden): pods/attach'
    )


@pytest.mark.parametrize('cut', [False, True], ids=['whole', 'cut'])
async def test_what_an_ended_attach_said_in_a_later_steps_error_is_masked(cut):
    """The attach's words in a later step's error are masked before they are cut, as #4555's are (#4537)."""
    said = _cut_through_the_secret() if cut else f'{ATTACH_REFUSAL} {TASK_SECRET}'
    cli = FakeKubectl()
    _forward_fails_after_the_attach(cli, f'{said}\n', ended=True)
    with pytest.raises(K8sError) as raised:
        await _launcher(cli).start(_spec(scrub=_masked))
    assert TASK_SECRET[-10:] not in str(raised.value)
    assert str(raised.value).endswith(f'; kubectl attach had ended: {_masked(said)[-4000:]}')


async def test_metrics_sampler_returns_none_when_kubectl_times_out():
    """A metrics API that does not answer costs a reading, not the task."""
    cli = FakeKubectl()

    async def hung(args, *, stdin=None, check=True, timeout=None):
        raise K8sError('kubectl get timed out after 60 s')

    cli.run = hung
    assert await _sampler(cli).sample() is None


class HungKubectl:
    """A kubectl process whose API server never answers: it ends only when killed."""

    def __init__(self):
        self.returncode = None
        self.reaped = False
        self._killed = asyncio.Event()

    def kill(self):
        """End it, as SIGKILL would."""
        self.returncode = -9
        self._killed.set()

    async def communicate(self, data=None):
        """Wait for the answer that never comes, unless killed; once killed, its pipes are read to their end."""
        await self._killed.wait()
        self.reaped = True
        return b'', b''


async def test_a_kubectl_command_that_does_not_end_is_killed(monkeypatch):
    """An unreachable API server keeps kubectl waiting without end: the run gives up, kills it and reaps it."""
    hung = HungKubectl()

    async def spawn(*args, **kwargs):
        """Hand over the hung process."""
        return hung

    monkeypatch.setattr(k8.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(K8sError, match='kubectl get timed out after 0.05 s'):
        await KubectlCli().run(['get', 'pods'], timeout=0.05)
    assert hung.returncode == -9
    assert hung.reaped


async def test_a_kubectl_command_is_killed_when_its_run_is_cancelled(monkeypatch):
    """A cancelled start leaves no kubectl behind, a create that would make a Job nobody removes included."""
    hung = HungKubectl()

    async def spawn(*args, **kwargs):
        """Hand over the hung process."""
        return hung

    monkeypatch.setattr(k8.asyncio, 'create_subprocess_exec', spawn)
    run = asyncio.ensure_future(KubectlCli().run(['create', '-f', '-'], stdin=b'{}'))
    await asyncio.sleep(0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert hung.returncode == -9
    assert hung.reaped


async def test_removing_a_job_never_raises_when_kubectl_times_out():
    """remove() runs while a failure is on its way up: a cluster that does not answer is only logged."""
    launcher = _launcher(FakeKubectl())

    async def hung(args, *, stdin=None, check=True):
        raise K8sError('kubectl delete timed out after 60 s')

    launcher._cli.run = hung
    await launcher.remove('rr-x-abc')


async def test_metrics_sampler_returns_none_without_kubectl():
    cli = FakeKubectl()

    async def no_cli(args, *, stdin=None, check=True, timeout=None):
        raise OSError('no kubectl binary')

    cli.run = no_cli
    assert await _sampler(cli).sample() is None


async def test_metrics_come_from_the_metrics_api_no_oftener_than_it_measures():
    cli = FakeKubectl()
    launch = await _launcher(cli).start(_spec())
    sampler = launch.metrics()['sampler']
    assert isinstance(sampler, K8sMetricsSampler)
    assert sampler.min_interval == 15.0
    assert sampler.cpu_limit == 1.0, "the task container's own limit"
    await sampler.sample()
    assert cli.calls[-1].args == ['get', '--raw', METRICS_PATH]


@pytest.mark.parametrize(
    'text, expected',
    [
        ('1502500000n', 1.5025),
        ('250000u', 0.25),
        ('250m', 0.25),
        ('2', 2.0),
        ('0.5', 0.5),
        ('262144Ki', 256 * 1024**2),
        ('128Mi', 128 * 1024**2),
        ('2Gi', 2 * 1024**3),
        ('3M', 3_000_000),
        ('1024', 1024),
        ('1e3', 1000),
        ('5E-1', 0.5),
        ('+1', 1.0),
        ('1.', 1.0),
        ('.5', 0.5),
    ],
)
def test_parse_quantity(text, expected):
    assert parse_quantity(text) == pytest.approx(expected)


@pytest.mark.parametrize('text', ['lots', '', None, '12 parsecs', '1ki', '1e', '.', '-1', '1e999'])
def test_parse_quantity_rejects_junk(text):
    assert parse_quantity(text) is None


# ---------------------------------------------------------------------------
# The CLI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'context, expected',
    [
        ('docker-desktop', ['--context', 'docker-desktop', '-n', 'rocketride-tasks', 'get', 'pods']),
        ('', ['-n', 'rocketride-tasks', 'get', 'pods']),
    ],
)
def test_every_command_names_its_namespace_and_the_context_when_set(context, expected):
    assert KubectlCli(context=context, namespace='rocketride-tasks').argv(['get', 'pods']) == expected


async def test_the_cli_runs_kubectl_in_the_configured_scope(monkeypatch):
    """run, attach and spawn all go through one place that adds the scope; by default kubectl keeps the engine's environment."""
    started = []

    class Finished:
        pid = 777
        returncode = 1

        async def communicate(self, _stdin=None):
            return b'', b'Error from server (NotFound): namespaces "nope" not found\n'

    async def fake_exec(*argv, **kwargs):
        started.append((list(argv), kwargs))
        return Finished()

    monkeypatch.setattr(k8.asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setattr(k8, '_helpers', set())
    cli = KubectlCli(context='kind-dev', namespace='nope')
    with pytest.raises(K8sError, match=r'kubectl create failed \(exit 1\): Error from server \(NotFound\)'):
        await cli.run(['create', '-f', '-'], stdin=b'{}')
    assert (await cli.run(['get', 'pods'], check=False)).returncode == 1
    await cli.attach(['attach', '-i', '-q', '-c', 'task', 'pod-1'])
    await cli.spawn(['port-forward', 'pod/pod-1', '20009:5570'])
    scope = ['kubectl', '--context', 'kind-dev', '-n', 'nope']
    assert [argv[:6] for argv, _ in started] == [
        [*scope, 'create'],
        [*scope, 'get'],
        [*scope, 'attach'],
        [*scope, 'port-forward'],
    ]
    assert all(kwargs['env'] is None for _, kwargs in started)
    # The attach carries the task's stdio; a helper's two outputs are one stream, read by one reader
    attach, spawn = started[2][1], started[3][1]
    assert attach['stdin'] == attach['stdout'] == attach['stderr'] == asyncio.subprocess.PIPE
    assert (spawn['stdin'], spawn['stderr']) == (asyncio.subprocess.DEVNULL, asyncio.subprocess.STDOUT)


def test_the_launcher_builds_its_cli_from_the_settings():
    launcher = K8sLauncher(_server(), config=_config(context='kind-dev', namespace='tasks'), environ={})
    assert (launcher._cli.context, launcher._cli.namespace) == ('kind-dev', 'tasks')


# ---------------------------------------------------------------------------
# The helper processes when the engine exits
# ---------------------------------------------------------------------------


class Helper:
    """A kubectl the real CLI started: only what the exit hook may still use once the event loop is closed."""

    def __init__(self, pid, returncode=None):
        self.pid = pid
        self.returncode = returncode

    def kill(self):
        raise AssertionError('the exit hook signals by pid: the transport needs the event loop')

    async def wait(self):
        self.returncode = -9
        return self.returncode


def _helpers_of(monkeypatch, *helpers):
    """A CLI whose spawn() hands out these processes, over an empty register; returns the pids signalled."""
    signalled = []
    handed = iter(helpers)

    async def fake_exec(*_argv, **_kwargs):
        return next(handed)

    monkeypatch.setattr(k8.asyncio, 'create_subprocess_exec', fake_exec)
    monkeypatch.setattr(k8, '_helpers', set())
    monkeypatch.setattr(k8.os, 'kill', lambda pid, sig: signalled.append((pid, sig)))
    return KubectlCli(namespace='rocketride-tasks'), signalled


async def test_helpers_still_running_are_ended_by_pid_as_the_engine_exits(monkeypatch):
    """A watch and a port-forward have no stdin to see the engine go, and a child is not ended with its parent."""
    watch, forward, ended = Helper(4101), Helper(4102), Helper(4103, returncode=1)
    cli, signalled = _helpers_of(monkeypatch, watch, forward, ended)
    for _ in range(3):
        await cli.spawn(['port-forward', 'pod/pod-1', '20009:5570'])
    k8._end_helpers()
    assert sorted(signalled) == [(4101, k8.signal.SIGTERM), (4102, k8.signal.SIGTERM)]
    # Once: a second call finds nothing left to end
    k8._end_helpers()
    assert len(signalled) == 2


async def test_only_what_outlives_the_engine_is_kept_for_the_exit_hook(monkeypatch):
    """The attach is not: its stdin is the engine's, and it ends when that closes."""
    cli, signalled = _helpers_of(monkeypatch, Helper(4201), Helper(4202))
    await cli.attach(['attach', '-i', '-q', '-c', 'task', 'pod-1'])
    await cli.spawn(['get', 'pods', '--watch'])
    k8._end_helpers()
    assert signalled == [(4202, k8.signal.SIGTERM)]


async def test_a_helper_that_was_stopped_is_not_signalled_again(monkeypatch):
    """Its pid may be another process's by the time the engine exits."""
    helper = Helper(4301, returncode=0)
    cli, signalled = _helpers_of(monkeypatch, helper)
    await cli.spawn(['port-forward', 'pod/pod-1', '20009:5570'])
    await k8._stop(helper)
    assert k8._helpers == set()
    helper.returncode = None
    k8._end_helpers()
    assert signalled == []


async def test_a_watch_that_ended_by_itself_is_not_signalled(monkeypatch):
    cli = FakeKubectl()
    launcher = _launcher(cli)
    await launcher.prepare()
    monkeypatch.setattr(k8, '_helpers', {cli.watches[0]})
    cli.watches[0].exit(0)
    await _settle()
    assert k8._helpers == set()


async def test_the_exit_hook_survives_a_helper_that_is_already_gone(monkeypatch):
    cli, _ = _helpers_of(monkeypatch, Helper(4401), Helper(4402))
    await cli.spawn(['get', 'pods', '--watch'])
    await cli.spawn(['port-forward', 'pod/pod-1', '20009:5570'])
    signalled = []

    def gone(pid, _sig):
        signalled.append(pid)
        raise ProcessLookupError(pid)

    monkeypatch.setattr(k8.os, 'kill', gone)
    k8._end_helpers()
    assert sorted(signalled) == [4401, 4402]
    assert k8._helpers == set()


# ---------------------------------------------------------------------------
# Runtime selection
# ---------------------------------------------------------------------------


def test_k8s_is_a_runtime_and_never_the_default():
    assert launcher_pkg.RUNTIMES == ('spawn', 'docker', 'k8s')
    assert create_launcher('', _server()).name == 'spawn'


@pytest.fixture
def _no_k8s_environment(monkeypatch):
    """Settings exported in the developer's shell do not reach the launcher."""
    for name in [n for n in os.environ if n.startswith('RR_K8S_') or n in UV_OFFLINE_INDEX_NAMES]:
        monkeypatch.delenv(name)


def test_create_launcher_builds_the_k8s_runtime(monkeypatch, _no_k8s_environment):
    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    launcher = create_launcher('k8s', _server())
    assert isinstance(launcher, K8sLauncher)
    assert (launcher.name, launcher.isolated) == ('k8s', True)
    assert launcher.config['image'] == 'rocketride/node:3.4.0'


def test_task_data_path_is_the_images():
    assert _launcher().task_data_path == '/opt/data'


def test_task_server_runs_k8s_when_told_to(monkeypatch, _no_k8s_environment):
    from ai.modules.task import task_server as ts

    monkeypatch.setattr(k8, 'engine_version', lambda: '3.4.0')
    server = ts.TaskServer.__new__(ts.TaskServer)
    server._engines_stopping = set()
    server._config = {'port': 5565, 'runtime': 'k8s'}
    server._launcher = None
    assert server.launcher().name == 'k8s'


# ---------------------------------------------------------------------------
# A box: the pod of one custom node
# ---------------------------------------------------------------------------

BOX_ENV = {'PATH': '/usr/bin', 'KUBERNETES_SERVICE_HOST': '10.96.0.1', 'RR_NODE_BOX_IMAGE': 'nodebox:1'}


async def test_a_boxs_pod_is_closed_in_and_gets_only_its_link():
    cli = FakeKubectl()
    launch = await _launcher(cli, BOX_ENV, memory_request='4Gi').start_box(BoxSpec(BOX_ID, BOX_LINK))
    job, container = cli.manifest(), cli.container()
    pod = job['spec']['template']['spec']
    assert job['metadata']['name'] == BOX_ID
    assert job['metadata']['labels']['rocketride.eas'] == SELECTOR.partition('=')[2]
    assert pod['automountServiceAccountToken'] is False
    assert pod['securityContext']['runAsNonRoot'] is True
    assert pod['securityContext']['seccompProfile'] == {'type': 'RuntimeDefault'}
    assert container['securityContext'] == {
        'allowPrivilegeEscalation': False,
        'capabilities': {'drop': ['ALL']},
        'readOnlyRootFilesystem': True,
    }
    assert pod['volumes'] == [{'name': 'scratch', 'emptyDir': {'sizeLimit': '1024Mi'}}]
    assert container['volumeMounts'] == [{'name': 'scratch', 'mountPath': '/scratch'}]
    limits = {'memory': '1024Mi', 'cpu': '1', 'ephemeral-storage': '1024Mi'}
    # A request the tasks have is never above the limit of a box, which the cluster would refuse
    assert container['resources'] == {'limits': limits, 'requests': {**limits, 'cpu': '100m'}}
    # Its processes are counted under a user of its own
    assert container['args'][2].startswith('ulimit -p 1024 ')
    assert pod['securityContext']['runAsUser'] >= 100000
    assert container['args'][4:] == ['python', '/w/nodehost.py']
    assert job['spec']['activeDeadlineSeconds'] == 14400 + 600 + 180
    assert launch.address == '10.1.0.7:9000'
    assert cli.attach_process.stdin.written == BOX_LINK
    assert 's3cr3t' not in str([call.args for call in cli.calls]) + json.dumps(job)
    # Its CPU total is held to the box's own limit, not a task's
    assert launch.metrics()['sampler'].cpu_limit == 1.0
    task = await _launcher(FakeKubectl(), cpus='4').start(_spec(modelserver=None))
    assert task.metrics()['sampler'].cpu_limit == 4.0


async def test_a_box_on_fargate_requests_its_limits_and_names_no_machine():
    """Its requests are what sizes the machine, and its namespace's profile is what places it."""
    placed = dict(node_selector='pool=tasks', tolerations='[{"key": "a"}]', node='node-7', runtime_class='gvisor')
    named = {'nodeSelector', 'tolerations', 'nodeName', 'runtimeClassName'}
    for fargate in ('1', '0'):
        cli = FakeKubectl()
        launcher = _launcher(cli, {**BOX_ENV, 'RR_NODE_BOX_FARGATE': fargate}, **placed)
        await launcher.start_box(BoxSpec(BOX_ID, BOX_LINK))
        resources = cli.container()['resources']
        assert (resources['requests'] == resources['limits']) is (fargate == '1')
        assert named & set(cli.manifest()['spec']['template']['spec']) == (set() if fargate == '1' else named)


async def test_a_box_that_does_not_start_in_its_own_time_goes():
    cli = FakeKubectl()
    cli.pod_events = [('Pending', '', '', '')]
    with pytest.raises(K8sError, match='did not start within 1 s'):
        await _launcher(cli, {**BOX_ENV, 'RR_NODE_BOX_START_TIMEOUT': '1'}).start_box(BoxSpec(BOX_ID, BOX_LINK))
    assert [args[2] for args in cli.deletes('job')] == [BOX_ID]
    # Its pod says how long its start waits, so the sweep of abandoned starts takes one left Pending
    assert k8.start_limit(cli.manifest()['spec']['template']['metadata']) == 1.0


async def test_boxes_of_another_namespace_have_a_kubectl_of_their_own():
    """Tasks stay where they are and start even when that namespace is not ready; its leftovers are swept too."""
    tasks, boxes = FakeKubectl(), FakeKubectl(metrics=CliResult(1, '', 'forbidden'))
    asked = []
    tasks.in_namespace = lambda namespace: asked.append(namespace) or boxes
    launcher = _launcher(tasks, {**BOX_ENV, 'RR_NODE_BOX_NAMESPACE': 'boxes'})
    _launchers.append(launcher._boxes)
    await launcher.start(_spec(modelserver=None))
    await launcher._boxes_look
    assert asked == ['boxes']
    assert boxes.deletes('jobs') and 'create' not in boxes.commands()
    with pytest.raises(K8sError, match='in namespace boxes'):
        await launcher.start_box(BoxSpec(BOX_ID, BOX_LINK))
    boxes.responses['get --raw'] = tasks.responses['get --raw']
    await launcher.start_box(BoxSpec(BOX_ID, BOX_LINK))
    assert boxes.job == BOX_ID
    assert tasks.commands().count('create') == 1
    # One cleanup pass looks in both namespaces
    tasks.responses['get pods'] = boxes.responses['get pods'] = CliResult(0, '[]', '')
    await _cleanup_pass(launcher)
    for cli in (tasks, boxes):
        assert [call.args[:2] for call in cli.calls].count(['get', 'pods']) == 1


# ---------------------------------------------------------------------------
# A cluster key beside other tasks
# ---------------------------------------------------------------------------

KEY_ENV = {
    'PATH': os.environ.get('PATH', ''),
    'RR_K8S_KEY_URL': 'ws://127.0.0.1:1',
    'RR_K8S_KEY_TOKEN': 'k' * 40,
    'RR_K8S_INSTANCE': 'host-a:5565',
    'RR_K8S_IMAGE': 'rocketride/node:3.4.0',
    'RR_NODE_BOX_IMAGE': 'nodebox:1',
    'RR_ENCRYPTION_KEY': 'canary',
}

# A kubectl for the service: every label is this engine's but that of rr-other, and an attach echoes its input
KUBECTL = """\
    #!/bin/sh
    shift 2
    echo "$*" >> {log}
    env >> {log}
    case "$*" in
      "get pods "*--watch*) echo 'ADDED|x'; echo merged >&2; exec sleep 60 ;;
      "get job rr-other "* | "get pod rr-other "*) printf other ;;
      "get pods "*Pending*metadata.name*) printf 'rr-late-1 rr-late-2' ;;
      "get "*metadata.labels*) printf %s {label} ;;
      create*) cat > {log}.job; echo created ;;
      attach*) echo oops >&2; cat; exit 3 ;;
    esac
"""


@pytest.fixture
async def key_service(tmp_path):
    """The service over that kubectl on a free port: ``(service, engine's environment, kubectl's log)``."""
    log, kubectl = tmp_path / 'log', tmp_path / 'kubectl'
    kubectl.write_text(textwrap.dedent(KUBECTL).format(log=log, label=SELECTOR.partition('=')[2]))
    kubectl.chmod(0o755)
    cli = KubectlCli(str(kubectl), namespace='rocketride-tasks', env=k8.kubectl_env(KEY_ENV))
    service = ks.KeyService(KEY_ENV, cli=cli)
    service.port = 0
    async with service.listen() as listening:
        port = listening.sockets[0].getsockname()[1]
        yield service, dict(KEY_ENV, RR_K8S_KEY_URL=f'ws://127.0.0.1:{port}'), log


def test_a_pid_limit_gives_every_task_a_user_of_its_own():
    """The kernel counts processes per user of the machine: two tasks must not share one."""
    spec, launcher = _spec(), _launcher(pids_limit='1024')
    pods = [launcher.manifest(spec, job, 10, [])['spec']['template']['spec'] for job in ('rr-a-1', 'rr-a-2', 'rr-a-1')]
    users = [pod['securityContext']['runAsUser'] for pod in pods]
    assert users[0] == users[2] != users[1]
    assert min(users) >= 100000
    assert pods[0]['securityContext']['runAsGroup'] == 1000
    script = pods[0]['containers'][0]['args'][2].replace('$$', '$')
    assert script.startswith('ulimit -p 1024 ')
    assert script.endswith(BOOTSTRAP)


async def test_a_hosted_engines_kubectl_gets_only_the_variables_it_needs(monkeypatch):
    """By run, attach and spawn alike."""
    environ = {'PATH': '/usr/bin', 'KUBERNETES_SERVICE_HOST': '10.0.0.1', 'RR_ENCRYPTION_KEY': 'canary'}
    given = []

    class Ended:
        pid = None
        returncode = 0

        async def communicate(self, _stdin=None):
            return b'', b''

    async def fake_exec(*_argv, **kwargs):
        given.append(kwargs['env'])
        return Ended()

    monkeypatch.setattr(k8.asyncio, 'create_subprocess_exec', fake_exec)
    for hosted in (True, False):
        monkeypatch.setattr(task_engine, '_is_saas_engine', lambda hosted=hosted: hosted)
        cli = K8sLauncher(_server(), config=_config(), environ=environ)._cli
        await cli.run(['get', 'pods'])
        await cli.attach(['attach'])
        await cli.spawn(['get'])
    assert given == [{'PATH': '/usr/bin', 'KUBERNETES_SERVICE_HOST': '10.0.0.1'}] * 3 + [None] * 3


def test_a_hosted_engine_with_tasks_beside_it_does_not_hold_the_clusters_key(monkeypatch):
    """Without the key service such an engine gets no k8s runtime; a self-hosted one is its operator's."""
    server = _server()
    server._config['runtime'] = 'spawn'
    with pytest.raises(ValueError, match='RR_K8S_KEY_URL'):
        K8sLauncher(server, config=_config(), environ={})
    assert isinstance(K8sLauncher(server, config=_config(), environ=KEY_ENV)._cli, ks.KeyCli)
    for wrong in ({'RR_K8S_KEY_TOKEN': 'short'}, {'RR_K8S_KEY_URL': 'ws://10.0.0.1:5571'}):
        with pytest.raises(ValueError, match=next(iter(wrong))):
            K8sLauncher(server, config=_config(), environ={**KEY_ENV, **wrong})
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: False)
    assert K8sLauncher(server, config=_config(), environ={}).name == 'k8s'


async def test_the_key_service_runs_every_command_the_launcher_sends(key_service):
    """A command the launcher changes and the service does not know would stop every task."""
    service, environ, _ = key_service
    fake = FakeKubectl(**{'delete jobs': CliResult(1, '', 'no'), 'get jobs': CliResult(0, 'job.batch/rr-old-1\n', '')})
    launcher = K8sLauncher(
        _server(), config=service._launcher.config, cli=fake, environ={'KUBERNETES_SERVICE_HOST': 'x'}
    )
    _launchers.append(launcher)
    launch = await launcher.start(_spec(modelserver=None, args=['--cost=$(HOME)$5']))
    await launch.metrics()['sampler'].cpu_seconds()
    launch.terminate()
    await _settle()
    await launch._kill()
    await launcher._watcher._resync()
    await launch.cleanup()
    await launcher._delete_if_made(launch.job, 5)
    sent = [call.args for call in fake.calls] + fake.attached + fake.spawned
    assert len(sent) >= 13 and k8.cgroup_cat_command(launch._pod.name, k8.CGROUP_CPU_FILES[0]) in sent
    for args in sent:
        assert await service._refusal(args) is None, args
    created = await ks.KeyCli(environ).run(['create', '-f', '-'], stdin=fake.call('create').stdin)
    assert created.stdout == 'created\n'


async def test_the_key_service_runs_the_sweep_of_this_engines_abandoned_starts(key_service):
    """Behind the service the sweep asks for this instance's Pending pods alone, and the service runs each command."""
    service, environ, log = key_service
    assert ks.KeyCli.own_only and not KubectlCli.own_only
    late = [_pending_pod(name, annotations={'rocketride.start-timeout': '60'}) for name in ('rr-late-1', 'rr-late-2')]
    fake = FakeKubectl(**{'get pods': CliResult(0, json.dumps(late), '')})
    fake.own_only = True
    launcher = K8sLauncher(
        _server(), config=service._launcher.config, cli=fake, environ={'KUBERNETES_SERVICE_HOST': 'x'}
    )
    _launchers.append(launcher)
    await launcher._sweep_abandoned()
    # Pending for longer than their starts wait
    launcher._pending = {uid: seen - 3600 for uid, seen in launcher._pending.items()}
    await launcher._sweep_abandoned()

    listing = k8.pending_pods_command(SELECTOR)
    deleting = ['delete', 'pod', 'rr-late-1', 'rr-late-2', '--ignore-not-found', '--wait=false']
    assert [call.args for call in fake.calls] == [listing, listing, deleting]
    for args in (listing, deleting):
        assert await service._refusal(args) is None, args
    assert (await ks.KeyCli(environ).run(deleting)).returncode == 0
    assert f'{" ".join(deleting)}\n' in log.read_text()


@pytest.mark.parametrize(
    ('error', 'asked'),
    [
        (PermissionError('the key service refused: pod rr-late-1 is not a pending pod of this engine'), 2),
        (ConnectionError('the key service cannot be used: no answer to the command'), 1),
    ],
    ids=['refused', 'unanswered'],
)
async def test_a_sweep_one_delete_of_which_the_key_service_does_not_run_goes_on_to_the_others(
    monkeypatch, error, asked
):
    """A pod the service refuses, or a command it does not answer in time: the pods named in the other commands still go."""
    monkeypatch.setattr(k8, 'CONST_ABANDONED_PER_DELETE', 1)
    late = [_pending_pod(name, annotations={'rocketride.start-timeout': '60'}) for name in ('rr-late-1', 'rr-late-2')]

    def delete(args, stdin):
        if 'rr-late-1' in args:
            raise error
        return CliResult(0, '', '')

    fake = FakeKubectl(**{'get pods': CliResult(0, json.dumps(late), ''), 'delete': delete})
    launcher = _launcher(fake)
    await launcher._sweep_abandoned()
    launcher._pending = {uid: seen - 3600 for uid, seen in launcher._pending.items()}
    with pytest.raises(K8sError, match=str(error)):
        await launcher._sweep_abandoned()
    # A refusal is asked for once more while the cluster still lists the pod as Pending; no answer is not
    assert [call[2] for call in fake.deletes('pod')] == ['rr-late-1'] * asked + ['rr-late-2']


async def test_pods_the_key_service_refused_with_one_that_left_are_asked_for_again_without_it(monkeypatch):
    """One pod that ran or went since the list was read refuses its whole command: the others of it go in this sweep."""
    monkeypatch.setattr(k8, 'CONST_ABANDONED_PER_DELETE', 3)
    said = {'rocketride.start-timeout': '60'}
    pods = [_pending_pod(f'rr-late-{i}', annotations=said) for i in range(1, 5)]

    def delete(args, stdin):
        if 'rr-late-2' in args:
            # It was scheduled after the launcher listed it: the service, which looks again, runs none of them
            pods[:] = [pod for pod in pods if pod['name'] != 'rr-late-2']
            raise PermissionError('the key service refused: pod rr-late-2 is not a pending pod of this engine')
        return CliResult(0, '', '')

    fake = FakeKubectl(**{'get pods': lambda args, stdin: CliResult(0, json.dumps(pods), ''), 'delete': delete})
    fake.own_only = True
    launcher = _launcher(fake)
    await launcher._sweep_abandoned()
    launcher._pending = {uid: seen - 3600 for uid, seen in launcher._pending.items()}
    await launcher._sweep_abandoned()
    assert [call[2:-2] for call in fake.deletes('pod')] == [
        ['rr-late-1', 'rr-late-2', 'rr-late-3'],
        ['rr-late-1', 'rr-late-3'],
        ['rr-late-4'],
    ]
    # Asked of this instance's pods alone, as the first list was
    assert [call.args for call in fake.calls if call.args[:2] == ['get', 'pods']] == [
        k8.pending_pods_command(launcher._selector)
    ] * 3


async def test_the_key_service_carries_a_commands_streams_and_its_end(key_service):
    """What goes in comes out whole; exit code, stderr, the watch's one stream and a kill."""
    service, environ, log = key_service
    cli = ks.KeyCli(environ)
    attached = await cli.attach(['attach', '-i', '-q', '-c', 'task', 'rr-a-1'])
    assert isinstance(attached, asyncio.subprocess.Process)
    data = os.urandom(3_000_000)
    assert await attached.communicate(data) == (data, b'oops\n')
    assert attached.returncode == 3
    watch = await cli.spawn(service._launcher._watcher.watch_args())
    assert [await watch.stdout.readline(), await watch.stdout.readline()] == [b'ADDED|x\n', b'merged\n']
    watch.kill()
    assert await watch.wait() == -9
    assert await watch.stdout.read() == b''
    assert 'canary' not in log.read_text()


@pytest.mark.full
async def test_the_key_service_is_done_with_a_killed_command_whose_helper_keeps_its_output_open(tmp_path):
    """A helper the kubectl started outlives it with its pipes: the command's end is not the helper's."""
    kubectl = tmp_path / 'kubectl'
    kubectl.write_text('#!/bin/sh\nsleep 6 &\necho started\nexec sleep 6\n')
    kubectl.chmod(0o755)
    cli = KubectlCli(str(kubectl), namespace='rocketride-tasks', env=k8.kubectl_env(KEY_ENV))
    service, started = ks.KeyService(KEY_ENV, cli=cli), asyncio.Event()

    class Closes:
        """The engine's connection, which ends once the command has said a line."""

        async def send(self, _message):
            started.set()

        async def wait_closed(self):
            await started.wait()

    await asyncio.wait_for(service._relay(Closes(), ['get', 'pods'], [1], None), 3)


@pytest.mark.parametrize(
    'args, reason',
    [
        (['get', 'secrets'], 'not a command'),
        (['exec', 'rr-a-1', '--', 'sh'], 'not a command'),
        (['port-forward', 'pod/rr-a-1', '20009:5570'], 'not a command'),
        (['delete', 'jobs', '-l', 'rocketride.eas=other', '--ignore-not-found', '--wait=false'], 'not a command'),
        (['delete', 'job', '--all', '--ignore-not-found', '--wait=false'], 'not a command'),
        (['attach', '-i', '-q', '-c', 'task', 'rr-other'], 'not one of this engine'),
        (['delete', 'job', 'rr-other', '--ignore-not-found', '--wait=false'], 'not one of this engine'),
        # The sweep of abandoned starts: no pod of another instance, none that is not Pending, never all of them
        (k8.pending_pods_command('rocketride.task'), 'not a command'),
        (['delete', 'pod', 'rr-late-1', 'rr-other', '--ignore-not-found', '--wait=false'], 'not a pending pod'),
        (['delete', 'pod', 'rr-a-1', '--ignore-not-found', '--wait=false'], 'not a pending pod of this engine'),
        (['delete', 'pod', '--all', '--ignore-not-found', '--wait=false'], 'not a command'),
        (['delete', 'pod', '--ignore-not-found', '--wait=false'], 'not a command'),
        (['delete', 'pod', *['rr-late-1'] * 101, '--ignore-not-found', '--wait=false'], 'not a command'),
        (['delete', 'pod', 'rr-late-1', '-l', 'rocketride.task', '--ignore-not-found', '--wait=false'], 'not a comm'),
    ],
)
async def test_the_key_service_refuses_what_the_launcher_does_not_send(key_service, args, reason):
    _, environ, _ = key_service
    with pytest.raises(PermissionError, match=reason):
        await ks.KeyCli(environ).run(args)


@pytest.mark.parametrize(
    'command', [{'args': ['get', 'pods']}, {'args': 'get', 'fds': [1]}, {'args': [1], 'fds': []}, []]
)
async def test_the_key_service_refuses_a_command_of_another_shape(key_service, command):
    """With the proof of the password too: it is answered as an unknown command is, and nothing is run."""
    service, environ, log = key_service
    request = json.dumps(command)
    async with ks.connect(environ['RR_K8S_KEY_URL'], proxy=None) as connection:
        nonce = await connection.recv()
        proof = ks._proof(service._token, 'engine', nonce, request)
        await connection.send(json.dumps({'request': request, 'proof': proof}))
        assert json.loads(await connection.recv()) == {'refused': 'not a command of the launcher'}
    assert not log.exists()


async def test_the_key_service_takes_a_job_only_as_the_launcher_writes_it(key_service):
    service, environ, log = key_service
    for change in (
        lambda pod: pod.update(volumes=[{'name': 'host', 'hostPath': {'path': '/'}}]),
        lambda pod: pod.update(serviceAccountName='admin'),
        lambda pod: pod.update(hostNetwork=True),
        lambda pod: pod.update(nodeName='elsewhere'),
        lambda pod: pod['securityContext'].update(runAsUser=0),
        lambda pod: pod['containers'][0].update(image='evil'),
        lambda pod: pod['containers'][0].update(env=[{'name': 'A', 'value': 'b'}]),
        lambda pod: pod['containers'].append({'name': 'second'}),
        lambda pod: pod['containers'][0]['args'].__setitem__(2, 'sh'),
        lambda pod: pod['containers'][0]['resources']['limits'].update(memory='64Gi'),
    ):
        # The settings a Job is written from are named: a box's has its own as well
        for job, settings in (
            (
                service._launcher.manifest(_spec(custom_nodes=True), 'rr-a-1', 10, ['./engine']),
                r'same RR_K8S_\* settings',
            ),
            (service._launcher.box_manifest(BOX_ID, 'node'), r'same RR_K8S_\* and RR_NODE_BOX_\* settings'),
        ):
            change(job['spec']['template']['spec'])
            with pytest.raises(
                K8sError, match=f'not a Job as this service makes them; both containers need the {settings}'
            ):
                await ks.KeyCli(environ).run(['create', '-f', '-'], stdin=json.dumps(job).encode())
    assert not os.path.exists(f'{log}.job')
    # A box of either kind, from its id and its kind alone
    for kind in ('node', 'build'):
        job = service._launcher.box_manifest(BOX_ID, kind)
        await ks.KeyCli(environ).run(['create', '-f', '-'], stdin=json.dumps(job).encode())
        with open(f'{log}.job', encoding='utf-8') as made:
            assert json.load(made) == job


async def test_the_key_service_bounds_what_a_stranger_can_make_it_hold(key_service, monkeypatch):
    """A task beside the engine reaches the port: too many connections are dropped, and so is a large first message."""
    monkeypatch.setattr(ks, 'CONST_MAX_CONNECTIONS', 2)
    _, environ, _ = key_service
    url = environ['RR_K8S_KEY_URL']
    async with ks.connect(url, proxy=None) as first, ks.connect(url, proxy=None):
        with pytest.raises(OSError):
            await ks.KeyCli(environ).run(['get', 'pods'])
        await first.recv()
        await first.send('x' * (ks.CONST_HELLO_LIMIT + 1))
        with pytest.raises(ks.ConnectionClosed):
            await first.recv()
    # Their places are free again
    selector = ['delete', 'jobs', '-l', SELECTOR, '--ignore-not-found', '--wait=false']
    assert (await ks.KeyCli(environ).run(selector)).returncode == 0


async def test_only_a_side_that_knows_the_password_is_served_or_sent_anything(key_service):
    """The wrong password is refused; another listener on its port gets neither the password nor input."""
    _, environ, log = key_service
    with pytest.raises(PermissionError, match='wrong password'):
        await ks.KeyCli({**environ, 'RR_K8S_KEY_TOKEN': 'x' * 40}).run(['get', 'jobs'])
    assert not log.exists()
    heard = []

    async def impostor(connection):
        await connection.send('nonce')
        heard.append(await connection.recv())
        await connection.send('{"proof": "guess"}')
        async for message in connection:
            heard.append(message)

    async with ks.serve(impostor, '127.0.0.1', 0) as listening:
        port = listening.sockets[0].getsockname()[1]
        with pytest.raises(PermissionError, match='does not know its password'):
            await ks.KeyCli({**environ, 'RR_K8S_KEY_URL': f'ws://127.0.0.1:{port}'}).run(
                ['create', '-f', '-'], stdin=b'{}'
            )
    assert len(heard) == 1 and environ['RR_K8S_KEY_TOKEN'] not in heard[0]
    # Nobody listens: the command did not start, which is what the launcher takes an OSError for
    with pytest.raises(OSError):
        await ks.KeyCli({**environ, 'RR_K8S_KEY_URL': f'ws://127.0.0.1:{port}'}).run(['get', 'pods'])
