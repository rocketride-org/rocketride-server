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
The Kubernetes runtime: each task runs in its own Job, one pod from ``rocketride/node``.

The ``kubectl`` CLI drives it through ``asyncio.create_subprocess_exec``, never a
library: ``kubectl attach -i`` is a real process whose stdout, stderr and stdin
are the task's, so the stdio reader and ``--autoterm`` work as they do for a
subprocess. A run is three commands — ``create -f -``, ``attach -i -q``,
``delete job`` — beside one ``get pods --watch`` that serves every task of the
engine. The exit code comes from the pod's status, as that watch or the look
before a kill shows it, never from ``kubectl attach``, which returns 0
whatever the task did; a pod gone before it showed one gets
``CONST_LOST_EXIT_CODE``.

Nothing of a task is kept in the cluster: the Job's manifest holds neither the
task file nor a value of the environment. Both travel in one tar stream on the
attach's stdin, which the container's command (``BOOTSTRAP``) unpacks before it
becomes the engine. What follows the archive on that stdin is the engine's
own: the launch line, when the launch has one, written after the archive; its staying open is
what ``--autoterm`` watches. Nothing copies nodes in: the run downloads the nodes
its pipeline names from the server over its own channel after it starts.
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import io
import json
import os
import re
import shlex
import signal
import socket
import tarfile
import time
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import quote

from rocketlib import debug, warning

from ai.common.utils.outbound import CA_FILE_VARIABLE
from ai.constants import CONST_CUSTOM_NODE_MAX_LIFETIME, CONST_SUBPROCESS_BUFFER_LIMIT

from .base import CONST_BOX_COMMAND, CONST_BOX_PORT, CONST_BOX_SCRATCH, CONST_CUSTOM_NODES_ENV
from .base import (
    CONST_ENV_DIR_ENV,
    BoxSpec,
    Launch,
    Launcher,
    LaunchSpec,
    Leftovers,
    OutputTooLong,
    check_launch_line,
    communicate_within,
    drain_killed,
    finish_through_cancels,
)
from .docker import (
    CONST_CLI_TIMEOUT,
    CONST_CONTAINER_DATA_PATH,
    CONST_IMAGE_GID,
    CONST_IMAGE_UID,
    CONST_SAID_KEPT,
    CONST_TASK_DATA_PORT_CONTAINER,
    LABEL_EAS,
    LABEL_TASK,
    CliResult,
    DockerLauncher,
    add_directory,
    answer_through_cancels,
    box_settings,
    check_max_lifetime,
    engine_version,
    filter_isolated_task_env,
    is_host_only,
    java_heap,
    masked_said,
    refuse_an_index_offline,
    remove_made_late,
    rewrite_loopback,
    tar_member,
    with_defaults,
)
from .subprocess import write_launch_line

if TYPE_CHECKING:
    from ..task_server import TaskServer

# Where the key service listens; set, every kubectl command goes to it and none runs here (key_service.py)
CONST_KEY_URL_ENV = 'RR_K8S_KEY_URL'

# What kubectl itself needs from a hosted engine's environment, beside KUBERNETES_*: how to run, which cluster, and
# the way to it. Its proxy names count in both spellings
KUBECTL_ENV_NAMES = frozenset(
    {
        'PATH',
        'HOME',
        'KUBECONFIG',
        'HTTP_PROXY',
        'HTTPS_PROXY',
        'NO_PROXY',
        'http_proxy',
        'https_proxy',
        'no_proxy',
        'SSL_CERT_FILE',
        'SSL_CERT_DIR',
    }
)

# The first user a task runs as when k8s.pids_limit is set, and how many follow it (see task_user)
CONST_TASK_UID_BASE = 100000
CONST_TASK_UID_RANGE = 2**30

# Which kind of box a Job is (BoxSpec.kind); no label on a task's
LABEL_BOX = 'rocketride.box'

# The namespace of the boxes, where it is not the tasks'
CONST_BOX_NAMESPACE_ENV = 'RR_NODE_BOX_NAMESPACE'

# The one container of a task's pod
CONST_CONTAINER_NAME = 'task'

# The environment inside the start stream: sourced by the bootstrap, then removed
CONST_ENV_FILE = '.rr-env'

# Where the directories named in k8s.mounts land, under the data directory
CONST_MOUNT_DIR = 'mounts'

# The most those directories may take, headers included: they travel in the start stream of every task
CONST_MOUNT_SIZE_LIMIT = 16 * 1024 * 1024

# The exit code of a task whose pod is gone before it showed one, as after SIGKILL
CONST_LOST_EXIT_CODE = -9

# Seconds `kubectl delete pod` leaves the engine between SIGTERM and SIGKILL
CONST_TERMINATE_GRACE = 5

# Seconds a port-forward may take to listen (measured: 0.15)
CONST_FORWARD_TIMEOUT = 30.0

# Seconds before a port-forward that could not be started again is tried once more
CONST_FORWARD_RETRY = 0.5

# A watch that ends sooner than this is not started again at once: the cluster cannot be reached
CONST_WATCH_MIN_LIFE = 5.0

# Seconds one watch lives before the launcher ends it and starts it again. Not kubectl's
# --request-timeout: inside a pod with no kubeconfig, kubectl takes the in-cluster settings only
# while no flag changes its client config, and dials localhost:8080 otherwise. A watch left by an
# engine that went without its exit hooks (--autoterm leaves by quick_exit) is ended by the API
# server instead (its watch timeout, 30-60 min by default); in a pod it goes with the engine
CONST_WATCH_MAX_LIFE = 300

# Seconds a new watch gets to print the pods that exist before the missing ones are counted
CONST_WATCH_SETTLE = 2.0

# The values behind the labels, which Kubernetes cuts to 63 plain characters
ANNOTATION_TASK = 'rocketride.task-id'
ANNOTATION_EAS = 'rocketride.eas-instance'
# On the pod: the seconds its engine waits for it to run (start_timeout), for the sweep of any engine
ANNOTATION_START_TIMEOUT = 'rocketride.start-timeout'

# Seconds a pod may stay Pending past its own start_timeout before the sweep deletes it
CONST_ABANDONED_GRACE = 300.0
# The most pods one kubectl delete names: they go on one command line
CONST_ABANDONED_PER_DELETE = 100

# A task's pod is never replaced (backoffLimit 0), so node autoscalers are asked to leave its node alone while it runs
DEFAULT_POD_ANNOTATIONS: Dict[str, str] = {
    'karpenter.sh/do-not-disrupt': 'true',
    'cluster-autoscaler.kubernetes.io/safe-to-evict': 'false',
}

# One line per watch event: its type, then the pod's name, Job, phase, IPs, exit code, waiting reason and why the
# container ended
# The task container's status, by name: a sidecar a mesh injects can be listed before it
TASK_STATUS_PATH = f'.status.containerStatuses[?(@.name=="{CONST_CONTAINER_NAME}")]'
# Where a pod shows its task's exit code: the watch reads it, and so does the look before a kill
EXIT_CODE_PATH = f'{TASK_STATUS_PATH}.state.terminated.exitCode'
# Why the container ended, beside its code: OOMKilled when the kernel killed it for lack of memory, Error for the
# other non-zero codes, a SIGKILL from outside included (measured on Kubernetes 1.36), and ContainerStatusUnknown,
# with a code of 137 the kubelet makes up, when it could not locate the container (read in the kubelet's source)
END_REASON_PATH = f'{TASK_STATUS_PATH}.state.terminated.reason'

# Seconds the look before a kill may take; the engine waits five for the task's end after it
CONST_LOOK_TIMEOUT = 3.0

WATCH_FORMAT = (
    '{.type}|{.object.metadata.name}|{.object.metadata.labels.job-name}'
    '|{.object.status.phase}|{.object.status.podIPs[*].ip}'
    f'|{{.object{EXIT_CODE_PATH}}}'
    f'|{{.object{TASK_STATUS_PATH}.state.waiting.reason}}'
    f'|{{.object{END_REASON_PATH}}}{{"\\n"}}'
)
WATCH_EVENTS = frozenset({'ADDED', 'MODIFIED', 'DELETED'})

# Waiting reasons that do not pass by themselves: the start is refused with what is wrong
START_FAILURES: Dict[str, str] = {
    'ErrImageNeverPull': 'Image {image} not found on the node, which does not pull it (k8s.image_pull_policy is Never)',
    'ImagePullBackOff': 'Image {image} cannot be pulled to the node',
    'InvalidImageName': 'Image {image} is not a valid image name',
    'CreateContainerConfigError': 'The container of pod {pod} cannot be created (CreateContainerConfigError)',
}

# A name the shell can export
ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')

# The container's command. `head -c N` takes exactly the start stream, so the rest of stdin
# is the engine's and stays open. A stream that ends early (nobody attached within `t`
# seconds and `timeout` ended the wait, or the attach dropped) fails tar or lacks its last
# member, the environment file, and the pod fails without starting the engine. What is
# unpacked is private (umask 077); the engine gets the image's own umask back. After `exec`
# it is tini's child: tini passes SIGTERM on and reaps what the task leaves.
BOOTSTRAP = '\n'.join(
    [
        'set -eu',
        'umask 077',
        'n=$1; t=$2; shift 2',
        'timeout "$t" head -c "$n" | tar -xf - -C {data}',
        '[ -f {data}/{env} ] || {{ echo "rr-task: the start stream ended early" >&2; exit 1; }}',
        'set -a; . {data}/{env}; set +a; rm -f {data}/{env}',
        'umask 022',
        'exec "$@"',
    ]
).format(data=CONST_CONTAINER_DATA_PATH, env=CONST_ENV_FILE)

# The shell line that bounds the processes of one pod's user. Kubernetes has no such limit for one pod, only one for
# every pod of a machine, the server's too. The soft and the hard one, so the task cannot raise it again (dash and
# busybox call it -p; bash, which has another -p, calls it -u)
PIDS_LIMIT = 'ulimit -p {limit} 2>/dev/null || ulimit -u {limit} || exit 1\n'

# k8s.* settings, their RR_K8S_* variables and defaults ('' = derived, or not set)
DEFAULT_CONFIG: Dict[str, str] = {
    'namespace': 'rocketride-tasks',
    'context': '',
    'image': '',
    'image_pull_policy': '',
    'memory': '',
    # Seconds a task may run; 0 for no limit
    'max_lifetime': '',
    'cpus': '1',
    'memory_request': '256Mi',
    'cpu_request': '100m',
    'ephemeral_storage': '',
    # Processes and threads per task ('' = no limit of its own). The kernel counts them per user of the machine, so
    # each task then also runs as a user of its own
    'pids_limit': '',
    'reach': 'auto',
    'host_alias': '',
    'mounts': '',
    'instance': '',
    'node_selector': '',
    'tolerations': '',
    'pod_annotations': '',
    'node': '',
    'runtime_class': '',
    'start_timeout': '120',
    'ttl': '600',
    # As docker.uv_offline. 'false': uv consults the package index for a task's packages and takes from the image's
    # wheel cache what it already holds. 'true' is an operator's choice for an installation with no route to an
    # index: the task starts with UV_OFFLINE=1 and installs from the cache alone; a step the cache cannot serve is
    # run again with the network (depends.py), and fails if there is none
    'uv_offline': 'false',
}

# What a setting left empty is for one task, by whether it runs published custom nodes (as docker.TASK_DEFAULTS).
# The disk holds the packages a node installs and its temporary files; the image is not counted
TASK_DEFAULTS: Dict[bool, Dict[str, str]] = {
    False: {'memory': '2Gi', 'max_lifetime': '0'},
    True: {'memory': '1Gi', 'max_lifetime': str(CONST_CUSTOM_NODE_MAX_LIFETIME), 'ephemeral_storage': '2Gi'},
}

IMAGE_PULL_POLICIES = {'always': 'Always', 'ifnotpresent': 'IfNotPresent', 'never': 'Never'}
# The local node images' names, on no registry or Docker Hub's: published nowhere
UNPUBLISHED_IMAGE = re.compile(r'((docker\.io|index\.docker\.io)/)?rocketride/node(box)?([:@].*)?')


class K8sError(RuntimeError):
    """A kubectl command failed, or the cluster cannot run the task."""


def kubectl_env(environ: Mapping[str, str]) -> Dict[str, str]:
    """
    The environment of a hosted engine's kubectl: only the variables it needs.

    Args:
        environ: The engine's environment.

    Returns:
        The variables kubectl gets.
    """
    return {
        name: value for name, value in environ.items() if name in KUBECTL_ENV_NAMES or name.startswith('KUBERNETES_')
    }


def task_user(job: str) -> int:
    """
    The user number of one task, for a limit the kernel counts per user.

    Args:
        job: The Job's name, which ends in 12 random hex digits.

    Returns:
        The number: the same for the same Job, and no user of the image.
    """
    return CONST_TASK_UID_BASE + int(hashlib.sha256(job.encode()).hexdigest(), 16) % CONST_TASK_UID_RANGE


def node_selector(text: str) -> Dict[str, str]:
    """
    The ``node_selector`` setting as a pod spec holds it.

    Args:
        text: ``key=value[,key=value]``.

    Returns:
        The node labels a task's pod asks for.

    Raises:
        ValueError: If a pair has no key or no ``=``.
    """
    selector: Dict[str, str] = {}
    for pair in filter(None, (p.strip() for p in text.split(','))):
        key, equals, value = pair.partition('=')
        if not equals or not key.strip():
            raise ValueError(f'k8s.node_selector must be key=value[,key=value], not {text!r}')
        selector[key.strip()] = value.strip()
    return selector


def tolerations(text: str) -> List[Dict[str, Any]]:
    """
    The ``tolerations`` setting as a pod spec holds it.

    Args:
        text: A JSON list of tolerations, or ''.

    Returns:
        The tolerations.

    Raises:
        ValueError: If it is not a JSON list of objects.
    """
    if not text.strip():
        return []
    try:
        value = json.loads(text)
    except ValueError as e:
        raise ValueError(f'k8s.tolerations must be a JSON list of tolerations: {e}') from e
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f'k8s.tolerations must be a JSON list of tolerations, not {text!r}')
    return value


def pod_annotations(text: str) -> Dict[str, str]:
    """
    A task pod's annotations: ``DEFAULT_POD_ANNOTATIONS`` with the ``pod_annotations`` setting on top.

    Args:
        text: A JSON object of strings, or ''.

    Returns:
        The annotations.

    Raises:
        ValueError: If it is not a JSON object whose values are strings.
    """
    if not text.strip():
        return dict(DEFAULT_POD_ANNOTATIONS)
    try:
        value = json.loads(text)
    except ValueError as e:
        raise ValueError(f'k8s.pod_annotations must be a JSON object whose values are strings: {e}') from e
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        # Without the text: each task's start raises this to the client that asked for it
        raise ValueError('k8s.pod_annotations must be a JSON object whose values are strings')
    return {**DEFAULT_POD_ANNOTATIONS, **value}


def start_limit(metadata: Mapping[str, Any]) -> Optional[float]:
    """
    How long the engine that made a pod waits for it to run, as that engine wrote on it.

    Args:
        metadata: The pod's metadata as the API gives it.

    Returns:
        The seconds; None when the pod does not say, as one an older engine made.
    """
    text = (metadata.get('annotations') or {}).get(ANNOTATION_START_TIMEOUT, '')
    return float(text) if re.fullmatch(r'[0-9]{1,9}', text) else None


def pending_pods_command(selector: str, what: str = 'jsonpath-as-json={.items[*].metadata}') -> List[str]:
    """
    The kubectl arguments that list the Pending pods of a label selector, for the sweep of abandoned starts.

    Args:
        selector: The label selector.
        what: What is printed of them. By default the metadata alone, not each pod's whole spec; as JSON, since
            an annotation can hold any text, a newline too.

    Returns:
        The arguments.
    """
    return ['get', 'pods', '-l', selector, '--field-selector=status.phase=Pending', '-o', what]


def label_value(text: str) -> str:
    """
    A string as a label value: at most 63 of ``[A-Za-z0-9._-]``, a letter or digit at both ends.

    A string that is not a label value already, or that ends as a changed one
    does (``-`` and 8 hex), keeps at most 54 characters and ends in 8 hex of its
    sha256, so two different ids do not share a value.

    Args:
        text: A task id or an instance id.

    Returns:
        The value; what it was made from goes into an annotation.
    """
    value = re.sub(r'[^A-Za-z0-9._-]', '_', text)[:63].strip('._-')
    if (value == text and not re.search(r'-[0-9a-f]{8}$', value)) or not value:
        return value
    # surrogatepass: a lone surrogate (JSON, an undecodable environment value) must not raise
    digest = hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:8]
    return f'{value[:54]}-{digest}'


def job_name(task_id: str) -> str:
    """
    A new Job name for a task: ``rr-<task id>-<12 hex>``.

    The id is cut to what a DNS label allows; the suffix tells two runs with
    the same stem apart, with the 48 bits a docker container name has.

    Args:
        task_id: The task's id.

    Returns:
        The name, short enough for the pod name made from it.
    """
    stem = re.sub(r'[^a-z0-9]+', '-', task_id.lower()).strip('-')[:40].strip('-') or 'task'
    return f'rr-{stem}-{uuid.uuid4().hex[:12]}'


def double_dollars(command: Sequence[str]) -> List[str]:
    """
    A command as a pod spec has to hold it.

    Kubernetes expands ``$(NAME)`` in ``command`` and ``args`` and turns ``$$`` into ``$``
    (measured in ``command``), so every ``$`` is doubled and arrives as written.

    Args:
        command: The command as the container must see it.

    Returns:
        The command for the manifest.
    """
    return [element.replace('$', '$$') for element in command]


def k8s_config(config: Mapping[str, Any], environ: Mapping[str, str]) -> Dict[str, str]:
    """
    The k8s runtime's settings: ``server.config['k8s']``, then ``RR_K8S_*``, then defaults.

    Args:
        config: The server config (``port`` names the default instance id).
        environ: The engine's environment (``.env`` is already loaded into it).

    Returns:
        Every key of ``DEFAULT_CONFIG``, filled in.

    Raises:
        ValueError: If a setting cannot be used; the message names it.
    """
    merged = dict(DEFAULT_CONFIG)
    for key in DEFAULT_CONFIG:
        value = environ.get(f'RR_K8S_{key.upper()}')
        if value:
            merged[key] = value
    for key, value in (config.get('k8s') or {}).items():
        if value not in (None, ''):
            merged[key] = str(value)
    merged = {key: value.strip() for key, value in merged.items()}

    merged['reach'] = merged['reach'].lower()
    if merged['reach'] not in ('auto', 'pod', 'forward'):
        raise ValueError(f'k8s.reach must be auto, pod or forward, not {merged["reach"]!r}')
    merged['uv_offline'] = merged['uv_offline'].lower()
    if merged['uv_offline'] not in ('true', 'false'):
        raise ValueError(f'k8s.uv_offline must be true or false, not {merged["uv_offline"]!r}')
    if merged['uv_offline'] == 'true':
        refuse_an_index_offline(environ, 'k8s', (config.get('k8s') or {}).get('uv_offline') not in (None, ''))
    if not merged['image']:
        merged['image'] = f'rocketride/node:{engine_version()}'
    # rocketride/node is built and loaded, never published under that name: a pull would
    # take whatever a public registry holds there
    if not merged['image_pull_policy']:
        merged['image_pull_policy'] = 'Never' if UNPUBLISHED_IMAGE.fullmatch(merged['image']) else 'IfNotPresent'
    policy = IMAGE_PULL_POLICIES.get(merged['image_pull_policy'].lower())
    if policy is None:
        raise ValueError(
            f'k8s.image_pull_policy must be Always, IfNotPresent or Never, not {merged["image_pull_policy"]!r}'
        )
    merged['image_pull_policy'] = policy
    for key in ('start_timeout', 'ttl'):
        if not (merged[key].isascii() and merged[key].isdigit()) or int(merged[key]) == 0:
            raise ValueError(f'k8s.{key} must be a number of seconds above zero, not {merged[key]!r}')
        # Without leading zeros: the pod's annotation is read back by its length too (start_limit)
        merged[key] = str(int(merged[key]))
    check_max_lifetime(merged, 'k8s')
    pids = merged['pids_limit']
    if pids and (not (pids.isascii() and pids.isdigit()) or int(pids) == 0):
        raise ValueError(f'k8s.pids_limit must be a number of processes above zero, not {pids!r}')
    if not merged['namespace']:
        raise ValueError('k8s.namespace must name the namespace tasks run in')
    for name in filter(None, (n.strip() for n in merged['mounts'].split(','))):
        # A name becomes a directory in the pod and a variable of its shell
        if not ENV_NAME.fullmatch(name):
            raise ValueError(f'k8s.mounts must hold names of variables, not {name!r}')
    node_selector(merged['node_selector'])
    tolerations(merged['tolerations'])
    pod_annotations(merged['pod_annotations'])
    if merged['node'] == 'same':
        merged['node'] = environ.get('NODE_NAME', '').strip()
        if not merged['node']:
            raise ValueError("k8s.node=same needs NODE_NAME, the engine's own node, in the environment")

    # Stable across restarts, or the startup sweep finds nothing to remove
    if not merged['instance']:
        merged['instance'] = f'{socket.gethostname()}-{config.get("port", 5565)}'
    if not label_value(merged['instance']):
        raise ValueError(f'k8s.instance must hold a letter or a digit, not {merged["instance"]!r}')
    return merged


def env_file(env: Mapping[str, str]) -> bytes:
    """
    A task's environment as the ``export`` lines the bootstrap sources.

    ``shlex.quote`` keeps a value literal, so quotes, ``$``, backticks and line
    breaks arrive as they are. A name the shell cannot hold is left out.

    Args:
        env: The task's environment.

    Returns:
        The file.
    """
    lines = [f'export {name}={shlex.quote(env[name])}\n' for name in sorted(env) if ENV_NAME.fullmatch(name)]
    return ''.join(lines).encode('utf-8', 'surrogateescape')


def payload_tar(
    task_file: bytes,
    env: Mapping[str, str],
    directories: Mapping[str, str],
    files: Optional[Mapping[str, str]] = None,
) -> bytes:
    """
    The start stream: what a task's pod reads from stdin before it becomes the engine.

    One tar archive with ``task.json``, each directory of ``k8s.mounts`` and
    each single file (the operator's CA file) under
    ``mounts/<NAME>``, and last the environment file, which the bootstrap needs
    before it starts the engine; both files are 0600. It has no member for the
    root: unpacking one would change ``/opt/data`` itself.

    Args:
        task_file: The task file.
        env: The task's environment.
        directories: Host directories, by the name of the variable that names each.
        files: Single host files, by the name of the variable that names each.

    Returns:
        The tar archive.

    Raises:
        K8sError: If the directories take more than ``CONST_MOUNT_SIZE_LIMIT``, or one cannot be read.
    """
    buffer = io.BytesIO()
    # GNU headers: a long path stays one member for any tar
    with tarfile.open(fileobj=buffer, mode='w', format=tarfile.GNU_FORMAT) as tar:
        tar.addfile(tar_member('task.json', 0o600, len(task_file)), io.BytesIO(task_file))
        budget = CONST_MOUNT_SIZE_LIMIT
        for variable in sorted(directories):
            source = directories[variable]
            try:
                budget = add_directory(tar, source, f'{CONST_MOUNT_DIR}/{variable}', budget)
            except OSError as error:
                raise K8sError(
                    f'A directory in k8s.mounts cannot be read: {error.filename} ({error.strerror})'
                ) from error
            if budget < 0:
                raise K8sError(
                    f'The directories named in k8s.mounts take more than {CONST_MOUNT_SIZE_LIMIT // 2**20} MiB '
                    f'(at {source}); they are sent to every task as it starts'
                )
        for variable in sorted(files or {}):
            try:
                with open(files[variable], 'rb') as handle:
                    content = handle.read()
            except OSError as error:
                raise K8sError(f'The file {variable} names cannot be read ({error.strerror})') from error
            budget -= len(content)
            if budget < 0:
                raise K8sError(
                    f'The directories named in k8s.mounts and the file {variable} names take more than '
                    f'{CONST_MOUNT_SIZE_LIMIT // 2**20} MiB; they are sent to every task as it starts'
                )
            tar.addfile(tar_member(f'{CONST_MOUNT_DIR}/{variable}', 0o600, len(content)), io.BytesIO(content))
        # Last: a stream cut short lacks this file or fails tar, and the bootstrap does not start the engine
        environment = env_file(env)
        tar.addfile(tar_member(CONST_ENV_FILE, 0o600, len(environment)), io.BytesIO(environment))
    return buffer.getvalue()


_QUANTITY_UNITS = {
    'n': 1e-9,
    'u': 1e-6,
    'm': 1e-3,
    '': 1.0,
    'k': 1e3,
    'M': 1e6,
    'G': 1e9,
    'T': 1e12,
    'Ki': 2.0**10,
    'Mi': 2.0**20,
    'Gi': 2.0**30,
    'Ti': 2.0**40,
}


def parse_quantity(text: str) -> Optional[float]:
    """
    A Kubernetes quantity such as ``1500000n``, ``250m`` or ``128Mi`` as a number.

    Args:
        text: The quantity text.

    Returns:
        Cores or bytes, or None when it cannot be read.
    """
    # A decimal exponent (5E-1) is a quantity's other form
    number = r'\+?((?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]{1,2})?)'
    match = re.fullmatch(rf'\s*{number}\s*([A-Za-z]*)\s*', str(text or ''))
    if not match or match.group(2) not in _QUANTITY_UNITS:
        return None
    return float(match.group(1)) * _QUANTITY_UNITS[match.group(2)]


def parse_duration(text: Any) -> Optional[float]:
    """
    A Kubernetes duration such as ``15.03s`` or ``1m0.5s`` in seconds.

    Args:
        text: The duration text.

    Returns:
        The seconds, or None when it cannot be read or is none.
    """
    match = re.fullmatch(r'(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?', str(text or ''))
    if not match:
        return None
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds or None


def parse_time(text: Any) -> Optional[float]:
    """
    A Kubernetes time such as ``2026-11-26T10:00:15Z`` as ``time.time()`` seconds.

    Args:
        text: The time text.

    Returns:
        The seconds, or None when it cannot be read or names no time zone.
    """
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo is not None else None


# The kubectl processes nothing ends with the engine: a watch and a port-forward have no stdin to see it go
_helpers: set = set()


def _end_helpers() -> None:
    """
    End the helper processes still running, as the engine exits.

    An ``atexit`` hook: a child is not ended with its parent, and a watch would
    go on until the cluster closes it. The event loop is closed by now, so each
    is signalled by pid and not through its transport.
    """
    while _helpers:
        process = _helpers.pop()
        if process.returncode is None:
            try:
                os.kill(process.pid, signal.SIGTERM)
            except OSError:
                pass


atexit.register(_end_helpers)


async def _stop(process: Optional[asyncio.subprocess.Process]) -> None:
    """
    End a helper process (a watch, an attach, a port-forward) and reap it.

    Args:
        process: The process, or None.
    """
    if process is None:
        return
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.wait()
    _helpers.discard(process)


async def _discard(stream: asyncio.StreamReader) -> None:
    """
    Read a helper's output to its end, so a full pipe never stalls it.

    Args:
        stream: The output nobody else reads.
    """
    try:
        while await stream.read(4096):
            pass
    except OSError:
        pass


async def _tail(stream: asyncio.StreamReader, limit: float, scrub: Callable[[str], str]) -> str:
    """
    A helper's output up to its end, read for at most ``limit`` seconds: its last 4000 characters.

    A process the helper left behind can hold the output open after the helper
    ended; what came before the deadline or a read error is kept. Only the last
    ``CONST_SAID_KEPT`` bytes are kept, and masked as ``masked_said`` does.

    Args:
        stream: The output.
        limit: Seconds to read.
        scrub: Masks the output (``LaunchSpec.scrub``), before it is cut to 4000 characters.

    Returns:
        The tail, masked and stripped.
    """
    received = bytearray()
    cut = False

    async def read() -> None:
        nonlocal cut
        while chunk := await stream.read(4096):
            received.extend(chunk)
            if len(received) > CONST_SAID_KEPT:
                del received[:-CONST_SAID_KEPT]
                cut = True

    try:
        await asyncio.wait_for(read(), limit)
    except (asyncio.TimeoutError, OSError):
        pass
    return masked_said(received, scrub, cut).strip()[-4000:]


class KubectlCli:
    """Runs the kubectl CLI; tests replace it with a fake that records every argv."""

    #: Whether it runs commands about this engine instance's Jobs and pods alone (the key service's does)
    own_only = False

    def __init__(
        self,
        executable: str = 'kubectl',
        context: str = '',
        namespace: str = '',
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        """
        Remember which binary to run, against what, and with which environment.

        Args:
            executable: The kubectl CLI.
            context: The kubeconfig context; '' is the current one, or the cluster the engine runs in.
            namespace: The namespace of every command.
            env: The CLI's environment (``kubectl_env``); None inherits the engine's.
        """
        self.executable = executable
        self.context = context
        self.namespace = namespace
        self.env = env

    def in_namespace(self, namespace: str) -> 'KubectlCli':
        """
        The same CLI for another namespace.

        Args:
            namespace: The namespace.

        Returns:
            The CLI.
        """
        return KubectlCli(self.executable, self.context, namespace, self.env)

    def argv(self, args: Sequence[str]) -> List[str]:
        """
        A command with the cluster and namespace it applies to.

        Args:
            args: The command and its arguments.

        Returns:
            The arguments after ``kubectl``.
        """
        scope = ['--context', self.context] if self.context else []
        return [*scope, '-n', self.namespace, *args]

    async def start(self, args: Sequence[str], **stdio: Any) -> asyncio.subprocess.Process:
        """
        Start one command: the one place a kubectl is made.

        Args:
            args: The command and its arguments.
            stdio: ``stdin``, ``stdout``, ``stderr`` and ``limit``, as ``create_subprocess_exec`` takes them.

        Returns:
            The running process.
        """
        return await asyncio.create_subprocess_exec(self.executable, *self.argv(args), env=self.env, **stdio)

    async def run(
        self,
        args: Sequence[str],
        *,
        stdin: Optional[bytes] = None,
        check: bool = True,
        timeout: float = CONST_CLI_TIMEOUT,
        output_limit: Optional[int] = None,
    ) -> CliResult:
        """
        Run one command to completion.

        Args:
            args: The command and its arguments.
            stdin: Bytes to feed it, if any.
            check: Raise on a non-zero exit code.
            timeout: Seconds before the command is killed: kubectl itself waits on an API
                server that does not answer for as long as it takes.
            output_limit: Bytes of stdout and of stderr taken before the command is killed, for one whose
                output the task can write; None takes all.

        Returns:
            Its exit code and output.

        Raises:
            K8sError: If ``check`` and the command failed, or if it did not end within ``timeout`` or
                ``output_limit``.
        """
        process = await self.start(
            args,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            output = (
                process.communicate(stdin) if output_limit is None else communicate_within(process, output_limit, stdin)
            )
            stdout, stderr = await asyncio.wait_for(output, timeout)
        except BaseException as e:
            # A timeout or a cancel: the command does not go on alone, and its pipes are read to
            # their end, or it is never reaped (but not for as long as a helper it left holds them)
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await drain_killed(process)
            if isinstance(e, asyncio.TimeoutError):
                # No exit code is coming: the caller learns it from the error, whatever check says
                raise K8sError(f'kubectl {args[0]} timed out after {timeout:g} s') from None
            if isinstance(e, OutputTooLong):
                raise K8sError(f'kubectl {args[0]} was cut: {e}') from None
            raise
        result = CliResult(process.returncode, stdout.decode(errors='replace'), stderr.decode(errors='replace'))
        if check and result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise K8sError(f'kubectl {args[0]} failed (exit {result.returncode}): {detail}')
        return result

    async def attach(self, args: Sequence[str]) -> asyncio.subprocess.Process:
        """
        Start a long-running command whose stdio the caller reads (``attach -i``).

        Args:
            args: The command and its arguments.

        Returns:
            The running process, with its stdin, stdout and stderr piped.
        """
        return await self.start(
            args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=CONST_SUBPROCESS_BUFFER_LIMIT,
        )

    async def spawn(self, args: Sequence[str]) -> asyncio.subprocess.Process:
        """
        Start a long-lived helper that only talks (``get --watch``, ``port-forward``).

        Args:
            args: The command and its arguments.

        Returns:
            The running process; its stdout carries its stderr too, so one reader keeps both from filling.
        """
        process = await self.start(
            args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        # Ended with the engine at the latest (see _end_helpers). One the key service runs has no pid here, and ends
        # with the connection
        if process.pid is not None:
            _helpers.add(process)
        return process


class WatchedPod:
    """The pod of one launch as the watch last showed it; ``start()`` and the launch wait on it."""

    def __init__(self, job: str) -> None:
        """
        Know nothing yet but the Job the pod will belong to.

        Args:
            job: The Job's name.
        """
        self.job = job
        self.name = ''
        self.phase = ''
        self.ip = ''
        # Why the container is not running yet: ContainerCreating, ErrImageNeverPull, ...
        self.waiting = ''
        self.exit_code: Optional[int] = None
        # Why the container ended, shown with its exit code: OOMKilled, Error, ...
        self.end_reason = ''
        # Gone without ever showing an exit code
        self.vanished = False
        self._changed = asyncio.Event()

    @property
    def ended(self) -> bool:
        """Whether the pod is over: it has an exit code, or a phase nothing follows."""
        return self.exit_code is not None or self.phase in ('Succeeded', 'Failed')

    def seen(
        self,
        name: str,
        phase: str,
        ip: str,
        waiting: str,
        exit_code: Optional[int],
        end_reason: str,
        gone: bool,
    ) -> None:
        """
        Take one watch event.

        Args:
            name: The pod's name.
            phase: Its phase.
            ip: Its IP, or ''.
            waiting: Its container's waiting reason, or ''.
            exit_code: Its container's exit code, or None.
            end_reason: Why its container ended, or ''; it comes with the exit code.
            gone: The event is the pod's deletion.
        """
        self.name, self.phase, self.waiting = name, phase, waiting
        self.ip = ip or self.ip
        if exit_code is not None:
            self.exited(exit_code, end_reason)
        if gone:
            self.lost()
        self._changed.set()

    def exited(self, exit_code: int, end_reason: str) -> None:
        """
        Take the exit code the watch or a look at the pod showed.

        The first one stays. It replaces the lost marker: a resync's listing can
        miss the pod before the new watch shows its end, or while a look is on
        its way.

        Args:
            exit_code: Its container's exit code.
            end_reason: Why its container ended, or ''; it comes with the exit code.
        """
        if self.exit_code is None or self.vanished:
            self.exit_code, self.end_reason, self.vanished = exit_code, end_reason, False
        self._changed.set()

    def lost(self) -> None:
        """The pod is gone: without an exit code by now, it gets the lost marker until one is shown."""
        if self.exit_code is None:
            self.exit_code = CONST_LOST_EXIT_CODE
            self.vanished = True
        self._changed.set()

    async def wait(self, done: Callable[[], bool]) -> None:
        """
        Wait until the watch has shown what is asked for.

        Args:
            done: Whether it has.
        """
        while not done():
            self._changed.clear()
            await self._changed.wait()


class PodWatcher:
    """
    One ``kubectl get pods --watch`` for every task of this engine instance.

    A CLI process per task only to learn its exit code would cost 39 MB each
    (measured), so a single watch on the instance's label tells every launch
    its pod's name, when it runs and how it ended. The launcher ends a watch
    every ``CONST_WATCH_MAX_LIFE`` seconds, or the API server closes it sooner;
    it is started again and first prints the pods that exist. A pod
    that went meanwhile is in no such list, so the pods are counted once more
    (``_resync``) and a launch whose pod is missing without an exit code is
    lost.
    """

    def __init__(self, cli: KubectlCli, selector: str) -> None:
        """
        Bind to the pods of one engine instance.

        Args:
            cli: The kubectl CLI.
            selector: The label selector of the instance's pods.
        """
        self._cli = cli
        self._selector = selector
        # The launches' pods, by Job name
        self._pods: Dict[str, WatchedPod] = {}
        self._process: Optional[asyncio.subprocess.Process] = None
        self._reader: Optional[asyncio.Future] = None
        self._resyncs: set = set()

    def watch_args(self) -> List[str]:
        """
        The watch command.

        No flag that changes kubectl's client config (``--request-timeout``,
        ``--server``, ``--token``...): inside a pod it would skip the in-cluster
        settings. How long a watch lives is bounded in ``_run`` instead.

        Returns:
            The command and its arguments.
        """
        return [
            'get',
            'pods',
            '-l',
            self._selector,
            '--watch',
            '--output-watch-events',
            '-o',
            f'jsonpath={WATCH_FORMAT}',
        ]

    def track(self, job: str) -> WatchedPod:
        """
        Follow the pod of a Job that is about to be created.

        Args:
            job: The Job's name.

        Returns:
            The pod, still unknown.
        """
        pod = self._pods[job] = WatchedPod(job)
        return pod

    def forget(self, job: str) -> None:
        """
        Stop following a Job that is being deleted; whoever still waits for its pod is told it is lost.

        Args:
            job: The Job's name.
        """
        pod = self._pods.pop(job, None)
        if pod is not None:
            pod.lost()

    async def start(self) -> None:
        """
        Start the watch and keep it running.

        Raises:
            OSError: If kubectl cannot be started.
        """
        if self._reader is None:
            self._process = await self._cli.spawn(self.watch_args())
            self._reader = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        """End the watch; nothing is started again."""
        tasks = [task for task in (self._reader, *self._resyncs) if task is not None]
        self._reader = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        process, self._process = self._process, None
        await _stop(process)

    async def _run(self) -> None:
        """Read the watch to its end and start it again, for as long as the engine runs."""
        while True:
            started = time.monotonic()
            try:
                if self._process is None:
                    self._process = await self._cli.spawn(self.watch_args())
                    resync = asyncio.ensure_future(self._resync())
                    self._resyncs.add(resync)
                    resync.add_done_callback(self._resyncs.discard)
                ended = await self._read_for(self._process, CONST_WATCH_MAX_LIFE)
            except OSError as e:
                ended = str(e)
            self._process = None
            debug(f'[k8s] the pod watch ended ({ended}); starting it again')
            # One that ended at once is not hammered
            await asyncio.sleep(max(0.0, CONST_WATCH_MIN_LIFE - (time.monotonic() - started)))

    async def _read_for(self, process: asyncio.subprocess.Process, limit: float) -> str:
        """
        Read the watch until it ends, or end it once it has run for ``limit`` seconds.

        Args:
            process: The watch.
            limit: Seconds it may run.

        Returns:
            How it ended, for the log.
        """
        reading = asyncio.ensure_future(self._read(process))
        try:
            return await asyncio.wait_for(asyncio.shield(reading), limit)
        except asyncio.TimeoutError:
            await _stop(process)
            return f'its {limit:g} s were up; {await reading}'
        except asyncio.CancelledError:
            reading.cancel()
            raise

    async def _read(self, process: asyncio.subprocess.Process) -> str:
        """
        Give the watch's events to the launches until it ends.

        Args:
            process: The watch.

        Returns:
            How it ended, for the log.
        """
        said = ''
        try:
            async for raw in process.stdout:
                line = raw.decode(errors='replace').strip()
                # A line that is no event is kubectl saying why it stops
                if line and not self._event(line):
                    said = line
        except ValueError as e:
            # A line longer than the reader takes: nothing to read on from
            said = str(e)
            await _stop(process)
        code = await process.wait()
        _helpers.discard(process)
        return f'exit {code}: {said or "no message"}'

    def _event(self, line: str) -> bool:
        """
        Take one line of the watch.

        Args:
            line: The line.

        Returns:
            Whether it was an event.
        """
        fields = line.split('|')
        if len(fields) != 8 or fields[0] not in WATCH_EVENTS:
            return False
        event, name, job, phase, ips, exit_code, waiting, end_reason = fields
        pod = self._pods.get(job)
        if pod is not None:
            code = int(exit_code) if exit_code.lstrip('-').isdigit() else None
            # The task listens on IPv4 only: a dual-stack pod's IPv4 address, else its first, which pod mode refuses
            addresses = ips.split()
            ip = next((a for a in addresses if ':' not in a), addresses[0] if addresses else '')
            pod.seen(name, phase, ip, waiting, code, end_reason, gone=event == 'DELETED')
        return True

    async def _resync(self) -> None:
        """
        After the watch was started again: a pod that went while nobody watched is lost.

        The new watch says nothing about a pod that no longer exists, and
        nothing marks the end of its first list. So the pods are listed by a
        command of their own, once the watch had time to take over: a failed
        listing judges nobody, and only a pod seen before it can be missing.
        """
        await asyncio.sleep(CONST_WATCH_SETTLE)
        running = [pod for pod in self._pods.values() if pod.name and pod.exit_code is None]
        if not running:
            return
        try:
            listed = await self._cli.run(
                ['get', 'pods', '-l', self._selector, '-o', 'jsonpath={.items[*].metadata.name}'],
                check=False,
            )
        except (OSError, K8sError):
            return
        if listed.returncode != 0:
            return
        names = set(listed.stdout.split())
        for pod in running:
            if pod.name not in names:
                debug(f'[k8s] pod {pod.name} went while the watch was down')
                pod.lost()


# Where a container's own CPU total sits in its cgroup, tried in this order: v2 (``usage_usec`` in
# microseconds), then v1 (nanoseconds)
CGROUP_CPU_FILES = (
    '/sys/fs/cgroup/cpu.stat',
    '/sys/fs/cgroup/cpuacct/cpuacct.usage',
    '/sys/fs/cgroup/cpu,cpuacct/cpuacct.usage',
)

# The program that prints one of them inside the container; the image has coreutils
CGROUP_CAT = '/bin/cat'

# Where a process sees its own cgroup
CGROUP_SELF = '/proc/self/cgroup'

# Seconds before a total that could not be read at all is tried again
CGROUP_RETRY_SECONDS = 60.0

# Seconds one reading may take, all its execs together: it is made while a task ends, and the end waits for it
CGROUP_READ_TIMEOUT = 3.0

# Bytes one such exec may print: a cpu.stat or a /proc/self/cgroup is a few hundred, and the task can write to it too
CGROUP_READ_LIMIT = 8 * 1024


def parse_cgroup_cpu(text: str) -> Optional[float]:
    """
    The CPU a cgroup has used so far, as seconds.

    Args:
        text: A cgroup v2 ``cpu.stat`` or a cgroup v1 ``cpuacct.usage``.

    Returns:
        The running total, or None when the text is neither.
    """
    text = text.strip()
    # A 64-bit count has 20 digits at most
    if re.fullmatch(r'[0-9]{1,20}', text):
        return int(text) / 1e9
    usage = re.search(r'^usage_usec ([0-9]{1,20})$', text, re.MULTILINE)
    return int(usage.group(1)) / 1e6 if usage else None


class CgroupCpuReader:
    """
    The running CPU total of one container, read from its cgroup through ``kubectl exec``.

    The total only grows, so a reading's difference from the last is exactly
    the CPU used between them, at any interval and whatever the container
    does after: the figure the metrics API's rate cannot give at the end of a
    task. The reading is the output of a process that
    runs inside the container, as the task's own user, so the task's code can
    alter it. TaskMetrics therefore bills no less than the metrics API
    measured outside the container, and no more than the container's CPU
    limit allows.
    """

    def __init__(self, cat: Callable[[str], Awaitable[Optional[str]]]) -> None:
        """
        Know how to print a file of the container.

        Args:
            cat: Prints the file at a path inside the container, None when the container could not print it;
                raises when nothing could be run there.
        """
        self._cat = cat
        self._path: Optional[str] = None
        self._own: Optional[bool] = None
        self._retry_at = 0.0

    async def seconds(self) -> Optional[float]:
        """
        One reading.

        Returns:
            The container's CPU total in seconds, or None when the container, the file or the exec is not there.
        """
        if self._own is False or (self._path is None and time.monotonic() < self._retry_at):
            return None
        try:
            # One bound for all its execs: the task can hold up each of them (it may stop the cat), and
            # the time they take at its end is taken from the reading billing falls back to
            return await asyncio.wait_for(self._read(), CGROUP_READ_TIMEOUT)
        except Exception as e:  # noqa: BLE001 - a reading that fails is a missing one: the next sample asks again
            debug(f'[task] could not read the CPU total in the container: {type(e).__name__}: {e}')
            return None

    async def _read(self) -> Optional[float]:
        """The total from the first file that has it."""
        for path in (self._path,) if self._path else CGROUP_CPU_FILES:
            text = await self._cat(path)
            value = parse_cgroup_cpu(text) if text is not None else None
            if value is not None:
                if path == CGROUP_CPU_FILES[0] and not await self._own_cgroup():
                    return None
                self._path = path
                return value
        # No such file here: three execs are not started for it at every sample
        self._retry_at = time.monotonic() + CGROUP_RETRY_SECONDS
        return None

    async def _own_cgroup(self) -> bool:
        """
        Whether ``/sys/fs/cgroup`` is the container's own cgroup, not the host's.

        With the host's cgroup namespace (``--cgroupns=host``) cgroup v2's root is the
        host's, and its total is every process on the host: a task must not be billed
        for those. A process in its own namespace sees itself at ``0::/``.
        """
        if self._own is None:
            try:
                text = await self._cat(CGROUP_SELF)
            except Exception as e:  # noqa: BLE001 - not shown to be its own: not read
                debug(f'[task] could not tell whose cgroup the container sees: {e}')
                return False
            # With cgroup v2, whose file was just read, every process has this line
            seen = [line for line in (text or '').splitlines() if line.startswith('0::')]
            if not seen:
                # Not shown to be the container's own, and not shown to be the host's: not read, and asked again
                return False
            self._own = seen == ['0::/']
            if not self._own:
                debug(f'[task] the container does not see its own cgroup, its CPU total is not read: {text[:200]!r}')
        return self._own


class PodMetrics:
    """
    CPU and memory of this engine's pods, from one request for every task.

    A request per task would start a CLI process per task for every sample, so
    the pods are listed once and each task reads its own out of that list. A
    list is taken again once it is older than the metrics server's interval.
    """

    # The metrics server measures a pod about this often; asking sooner returns the same sample
    min_interval = 15.0

    def __init__(self, cli: KubectlCli, namespace: str, selector: str) -> None:
        """
        Bind to the pods of one engine in a namespace.

        Args:
            cli: The kubectl CLI.
            namespace: The namespace of the task pods.
            selector: The label selector of this engine's pods.
        """
        self._cli = cli
        # Other engines may share the namespace: their pods are not asked for
        self._path = (
            f'/apis/metrics.k8s.io/v1beta1/namespaces/{namespace}/pods?labelSelector={quote(selector, safe="")}'
        )
        # Each pod's containers' usage, as last listed, and when
        self._usages: Dict[str, List[Dict[str, Any]]] = {}
        # The cores each pod's task container used, out of that usage
        self._cores: Dict[str, float] = {}
        # When the window each pod's usage is averaged over ended, and the window with what the task's
        # container used in it, where the API said
        self._ends: Dict[str, float] = {}
        self._windows: Dict[str, Tuple[float, float, float]] = {}
        self._listed: Optional[float] = None
        # The listing in progress, shared by every task that asks meanwhile
        self._listing: Optional[asyncio.Future] = None
        self._refused = False
        # The API server refused an exec in a pod: said, and when a task may ask again
        self._exec_refused = False
        self._exec_retry_at = 0.0

    async def usages(self, pod: str) -> List[Dict[str, Any]]:
        """
        The usage of each container of a pod.

        Args:
            pod: The pod's name.

        Returns:
            One usage per container; none when the cluster has no metrics API
            or no sample of this pod yet.
        """
        if self._listed is None or time.monotonic() - self._listed >= self.min_interval:
            if self._listing is None:
                self._listing = asyncio.ensure_future(self._list())
            await asyncio.shield(self._listing)
        return self._usages.get(pod, [])

    def cores(self, pod: str) -> Optional[float]:
        """
        The cores a pod's task used, as listed.

        Only the task's own container counts: one a service mesh put beside it is not the task's.

        Args:
            pod: The pod's name.

        Returns:
            Cores, or None when the pod has no sample or its CPU cannot be read.
        """
        return self._cores.get(pod)

    def window_end(self, pod: str) -> Optional[float]:
        """
        When the window of a pod's listed usage ended.

        Args:
            pod: The pod's name.

        Returns:
            ``time.time()`` seconds, or None when the API did not say.
        """
        return self._ends.get(pod)

    def window(self, pod: str) -> Optional[Tuple[float, float, float]]:
        """
        The window a pod's listed usage is averaged over, and the CPU its task used in it (``cores``).

        Args:
            pod: The pod's name.

        Returns:
            Its start and end, ``time.time()`` seconds, and the CPU seconds, or None when the API did not say.
        """
        return self._windows.get(pod)

    def may_exec(self) -> bool:
        """Whether a task may try an exec: not for a while after the API server refused one, to any of them."""
        return time.monotonic() >= self._exec_retry_at

    def note_exec(self, refusal: Optional[str]) -> None:
        """
        Keep what the API server said to an exec in a pod; a refusal is the same for every task, and logged once.

        Args:
            refusal: Its words, or None when it let the exec through.
        """
        if refusal is None:
            self._exec_refused = False
            return
        self._exec_retry_at = time.monotonic() + CGROUP_RETRY_SECONDS
        if not self._exec_refused:
            self._exec_refused = True
            warning(
                "[k8s] the CPU total of a task's container cannot be read, the metrics API's readings alone bill, "
                f"and miss a task's last seconds; it needs `create` and `get` on `pods/exec`: {refusal}"
            )

    async def check(self) -> None:
        """
        List the pods once, as a reading does, without keeping what it lists.

        A refusal is the caller's to say: a reading that fails after it does not say it again. A check that is
        answered ends that, so the next failure, a new cause, is said.

        Raises:
            K8sError: If they cannot be listed: no metrics API, a role without ``list`` on it, no answer in time, or
                an answer that is no list of pods.
            OSError: If kubectl cannot be started.
        """
        try:
            await self._fetch()
        except K8sError:
            self._refused = True
            raise
        self._refused = False

    async def _fetch(self) -> List[Any]:
        """
        The one request for the pods' metrics, which every reading and the check make.

        Returns:
            The pods listed; none when ``items`` is missing or null, as for an empty list.

        Raises:
            K8sError: If kubectl failed or did not end in time, or answered no list of pods.
            OSError: If kubectl cannot be started.
        """
        result = await self._cli.run(['get', '--raw', self._path], timeout=CONST_CLI_TIMEOUT)
        try:
            items = json.loads(result.stdout).get('items')
            if items is None or isinstance(items, list):
                return items or []
        except (ValueError, AttributeError):
            pass
        raise K8sError('kubectl get --raw answered no list of pods')

    async def _list(self) -> None:
        """List the pods once; a list that cannot be read leaves every task without a reading until the next one."""
        usages: Dict[str, List[Dict[str, Any]]] = {}
        used: Dict[str, float] = {}
        ends: Dict[str, float] = {}
        windows: Dict[str, Tuple[float, float, float]] = {}
        started = time.monotonic()
        try:
            for item in await self._fetch():
                try:
                    containers = item.get('containers') or []
                    pod = [container.get('usage', {}) for container in containers]
                    name = item['metadata']['name']
                    if all(isinstance(usage, dict) for usage in pod):
                        usages[name] = pod
                    # The task's own CPU, whatever the API says of the containers beside it
                    cores = [
                        parse_quantity(usage.get('cpu'))
                        for container, usage in zip(containers, pod)
                        if container.get('name') == CONST_CONTAINER_NAME and isinstance(usage, dict)
                    ]
                    if len(cores) == 1 and cores[0] is not None:
                        used[name] = cores[0]
                    # The usage is an average over [timestamp - window, timestamp]
                    end = parse_time(item.get('timestamp'))
                    if end is not None:
                        ends[name] = end
                        length = parse_duration(item.get('window'))
                        if length is not None and name in used:
                            windows[name] = (end - length, end, used[name] * length)
                except (AttributeError, KeyError, TypeError):
                    # One pod that cannot be read does not cost the others their reading
                    continue
        except (K8sError, OSError, ValueError, AttributeError) as e:
            usages, used, ends, windows = {}, {}, {}, {}
            if not self._refused:
                # Said once: a cluster without a metrics API, or a role without `list`, answers the same every time
                self._refused = True
                warning(f'[k8s] the pod metrics cannot be listed, tasks read no CPU or memory: {e}')
        finally:
            # Whatever happened, the next task that asks starts a new listing. Its age counts from
            # the request, so a task that samples once an interval finds the list due again
            self._usages, self._cores, self._ends, self._windows = usages, used, ends, windows
            self._listed = started
            self._listing = None


def cgroup_cat_command(pod: Optional[str], path: str) -> List[Optional[str]]:
    """The ``kubectl`` arguments that print one file of a pod's container: a task's or a box's (``CgroupCpuReader``)."""
    return ['exec', pod, '-c', CONST_CONTAINER_NAME, '--', CGROUP_CAT, path]


class K8sMetricsSampler:
    """CPU and memory of one pod, out of the list every task shares."""

    min_interval = PodMetrics.min_interval
    #: Seconds between two readings of a pod's own counter, which is not averaged: each is a CLI process, and a
    #: box that ends by itself is counted in full for the time since its last one
    count_interval = 5.0

    def __init__(self, metrics: PodMetrics, pod: str, cli: KubectlCli, cpus: str = '') -> None:
        """
        Bind to a pod.

        Args:
            metrics: The namespace's pod metrics.
            pod: The pod to read.
            cli: The kubectl CLI that reads the pod's own CPU total (``cpu_seconds``).
            cpus: The task container's CPU limit, a Kubernetes quantity; '' or 0 is none.
        """
        # Cores the container can use at most, for TaskMetrics to hold its total to; None when nothing limits it
        self.cpu_limit = parse_quantity(cpus) or None
        self._metrics = metrics
        self._pod = pod
        self._cli = cli
        self._cpu = CgroupCpuReader(self._cat)
        # The newest window listed and the CPU seconds the task used in it, for TaskMetrics;
        # None when the API did not say
        self.last_window: Optional[Tuple[float, float, float]] = None

    async def _cat(self, path: str) -> Optional[str]:
        """
        Print a file of the task's container with ``kubectl exec``.

        Args:
            path: The file's path inside the container.

        Returns:
            Its text, or None when the container could not print it.

        Raises:
            K8sError: If nothing was run in the container: the server may not exec, the pod is gone, no answer in time.
        """
        result = await self._cli.run(
            cgroup_cat_command(self._pod, path),
            check=False,
            timeout=CGROUP_READ_TIMEOUT,
            output_limit=CGROUP_READ_LIMIT,
        )
        if result.returncode == 0:
            self._metrics.note_exec(None)
            return result.stdout
        # kubectl's own last line, once a command ran and failed: what it says before is the container's to write
        if 'command terminated with exit code' in result.stderr:
            return None
        said = result.stderr.strip()[:300]
        if said.startswith('Error from server (Forbidden)'):
            self._metrics.note_exec(said)
        raise K8sError(said or f'kubectl exec failed (exit {result.returncode})')

    async def cpu_seconds(self) -> Optional[float]:
        """
        The CPU the pod's task container has used in all, read from its cgroup.

        The metrics API's rate is an average over a window the pod's end may
        cut short: this running total has no window, and what the task used
        just before it ended is read as it is.

        Returns:
            Seconds, or None when it cannot be read (no exec, the pod is gone, or no cgroup file it can print), or
            has nothing to be held to: a container without a CPU limit could print any figure.
        """
        if self.cpu_limit is None or not self._metrics.may_exec():
            return None
        return await self._cpu.seconds()

    async def sample(self) -> Optional[Tuple[float, int, Optional[float]]]:
        """
        One reading: the CPU of the task's own container, as its total is, and the pod's memory.

        Returns:
            ``(cpu_percent, memory_bytes, window_end)``: the usage is an average
            over a window, and ``window_end`` is when it ended (None when the API
            did not say). None when the cluster has no metrics API or no sample
            of this pod yet, or a container of it has no memory that can be read:
            ``last_window`` is the newest all the same.
        """
        usages = await self._metrics.usages(self._pod)
        cores = self._metrics.cores(self._pod)
        if cores is None:
            return None
        self.last_window = self._metrics.window(self._pod)
        memories = [parse_quantity(usage.get('memory')) for usage in usages]
        if not memories or None in memories:
            return None
        # Cores to percent summed over cores, the way psutil reports it
        return cores * 100.0, int(sum(memories)), self._metrics.window_end(self._pod)


class K8sLaunch(Launch):
    """A task running in a pod; ``process`` is the ``kubectl attach -i`` that carries its stdio."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        address: str,
        cli: KubectlCli,
        job: str,
        pod: WatchedPod,
        port: Optional[int],
        forward: Optional[asyncio.subprocess.Process],
        server: 'TaskServer',
        launcher: 'K8sLauncher',
        task_id: str,
        listens: int = 0,
        cpus: str = '',
    ) -> None:
        """
        Keep what the launch holds in the cluster and on this host.

        Args:
            process: The attached CLI process.
            address: ``host:port`` of the task's ``/task/data``.
            cli: The kubectl CLI.
            job: The task's Job.
            pod: Its pod, as the watch shows it.
            port: The forwarded port taken from the pool, or None.
            forward: The ``kubectl port-forward`` behind that port, or None.
            server: The server whose pool the port came from.
            launcher: The launcher, which deletes the Job.
            task_id: The task's id, for the log.
            listens: The pod's port behind the forwarded one.
            cpus: The CPU limit of its container, a Kubernetes quantity: a task's or a box's own.
        """
        super().__init__(process, address)
        self.job = job
        self._cpus = cpus
        self._cli = cli
        self._pod = pod
        self._port = port
        self._forward = forward
        # A forward prints a line per connection, and nobody else reads them
        self._forward_output = asyncio.ensure_future(_discard(forward.stdout)) if forward else None
        self._forwarding = asyncio.ensure_future(self._keep_forward(listens)) if forward else None
        self._server = server
        self._launcher = launcher
        self._task_id = task_id
        self._removed = False
        self._signals: set = set()
        # The engine itself asked the cluster to delete the pod
        self._deleting = False
        self._lost: Optional[str] = None
        # The write of the launch line, while it runs (a reference keeps the task alive)
        self._delivery: Optional[asyncio.Task] = None

    async def _keep_forward(self, listens: int) -> None:
        """
        Start the port-forward again whenever it ends while the pod runs.

        ``kubectl port-forward`` ends when it is dialled before the pod listens, as a box is, and its port then
        refuses for as long as the pod lives. It is started at once, and then no sooner than
        ``CONST_FORWARD_RETRY`` later, whether that start failed or the new one ended as soon as it was dialled.

        Args:
            listens: The pod's port.
        """
        while True:
            await self._forward.wait()
            if self._removed or self._pod.exit_code is not None or self._pod.vanished:
                return
            # The one that ended is let go of before another takes its place
            await _stop(self._forward)
            try:
                self._forward = await self._launcher._forward(self._pod.name, self._port, listens)
            except (K8sError, OSError):
                pass
            else:
                self._forward_output = asyncio.ensure_future(_discard(self._forward.stdout))
            await asyncio.sleep(CONST_FORWARD_RETRY)

    def deliver(self, line: bytes) -> None:
        """
        Start writing the launch line to the attach's stdin, after the start stream, without waiting for it.

        Args:
            line: The launch line, its newline included.
        """
        self._delivery = asyncio.create_task(write_launch_line(self.process, line))

    @property
    def returncode(self) -> Optional[int]:
        """The exit code of the pod's container, or None while it runs."""
        return self._pod.exit_code

    async def oom_killed(self) -> bool:
        """Whether the pod showed its container's end as OOMKilled."""
        return self._pod.end_reason == 'OOMKilled'

    @property
    def ended_before_kill(self) -> bool:
        """Whether the pod showed its end (a late watch, the kill's look) before the engine asked to delete it."""
        return self._pod.exit_code is not None and not self._deleting

    @property
    def lost(self) -> Optional[str]:
        """
        What the launch saw of a pod it lost.

        Either the pod showed no exit code although its stream had ended, or it
        went without an exit code and the engine had not deleted it, or its
        code is the 137 the kubelet gives a container it could not locate.
        """
        if self._lost is None and not self._deleting:
            if self._pod.vanished:
                return "the task's pod was removed before it showed an exit code"
            if self._pod.end_reason == 'ContainerStatusUnknown':
                return "the cluster could not locate the task's container (ContainerStatusUnknown)"
        return self._lost

    async def wait(self) -> int:
        """Wait for the watch to show the pod's end; a timeout around this loses nothing."""
        await self._pod.wait(lambda: self._pod.exit_code is not None)
        return self._pod.exit_code

    def _signal(self, sending: Callable[[], Awaitable[Any]]) -> None:
        """Stop the pod in the background, as Process.terminate signals synchronously."""
        if self._pod.exit_code is not None or self._removed:
            return
        task = asyncio.ensure_future(sending())
        self._signals.add(task)
        task.add_done_callback(self._signals.discard)
        # A delete the cluster did not take is logged by the delete: the watch reports the end
        task.add_done_callback(lambda done: done.cancelled() or done.exception())

    async def _delete_pod(self, *how: str) -> None:
        """Ask the cluster to delete the pod; its end comes with the watch, and a refusal goes to the log."""
        self._deleting = True
        try:
            await self._cli.run(['delete', 'pod', self._pod.name, *how, '--ignore-not-found', '--wait=false'])
        except (OSError, K8sError) as e:
            warning(f'[k8s] could not delete pod {self._pod.name}: {e}')

    async def _kill(self) -> None:
        """
        Delete the pod at once, after one look at it.

        The watch is away while it is started again, so it can be late with a
        pod's end, and a pod deleted before it showed its exit code would lose
        it: one that has ended keeps its code.

        A pod that shows no exit code although its stream has ended was lost:
        nothing can be written to it or read from it any more. One that is
        gone already was not deleted by this kill.
        """
        pod = self._pod
        try:
            shown = await self._cli.run(
                ['get', 'pod', pod.name, '-o', f'jsonpath={{{EXIT_CODE_PATH}}}|{{{END_REASON_PATH}}}'],
                check=False,
                timeout=CONST_LOOK_TIMEOUT,
            )
        except (OSError, K8sError):
            shown = None
        code, _, reason = shown.stdout.strip().partition('|') if shown is not None else ('', '', '')
        if shown is not None and shown.returncode == 0 and code.lstrip('-').isdigit():
            pod.exited(int(code), reason)
            return
        if pod.exit_code is not None:
            # The watch showed the end while the look was on its way
            return
        if shown is not None and shown.returncode != 0 and '(NotFound)' in shown.stderr:
            pod.lost()
            return
        if self.process.returncode is not None:
            if pod.ended:
                # A terminal phase with no container's end on it, as after an eviction
                self._lost = f"the task's pod ended ({pod.phase}) without showing an exit code"
            elif shown is not None and shown.returncode == 0:
                self._lost = (
                    "the task's output ended while its pod still ran; the engine asked the cluster to delete the pod"
                )
            else:
                self._lost = "the task's output ended and its pod could not be read"
        await self._delete_pod('--grace-period=0', '--force')

    def terminate(self) -> None:
        """SIGTERM to the engine: the pod is deleted with a few seconds to finish."""
        self._signal(lambda: self._delete_pod(f'--grace-period={CONST_TERMINATE_GRACE}'))

    def kill(self) -> None:
        """
        SIGKILL: the pod is deleted at once, unless it has ended meanwhile.

        The attach's stdin is closed first, which ends the engine through
        ``--autoterm`` even when the cluster refuses the delete.
        """
        self.process.stdin.close()
        self._signal(self._kill)

    def metrics(self) -> Dict[str, Any]:
        """CPU and memory from the metrics API; no local PID, so the GPU half reads zero."""
        return {'sampler': K8sMetricsSampler(self._launcher.pod_metrics, self._pod.name, self._cli, self._cpus)}

    async def cleanup(self) -> None:
        """
        Stop a launch line write still waiting and the port-forward, give its port back and delete the Job.

        Safe to call twice.
        """
        if self._delivery is not None and not self._delivery.done():
            self._delivery.cancel()
        self._delivery = None
        if not self._removed:
            self._removed = self._deleting = True
            if self._forwarding is not None:
                self._forwarding.cancel()
            try:
                await _stop(self._forward)
            finally:
                # The port is free once its forward has stopped, even if the Job's removal is cancelled
                if self._port:
                    self._server.release_port(self._port)
                    self._port = None
                await self._launcher.remove(self.job)

    def when_removed(self, then: Callable[[], None]) -> None:
        """
        Have ``then`` called once the cluster took the delete of the Job: now, or when the leftovers' delete is taken.

        Args:
            then: Called once.
        """
        if not self._launcher.follow_removal(self.job, then):
            then()


class K8sLauncher(Launcher):
    """Starts each task as a Job of one pod, through ``kubectl``."""

    name = 'k8s'
    isolated = True

    # The attach's stdin is the engine's once the start stream is taken: the launch line goes there
    delivers_launch_line = True

    def __init__(
        self,
        server: 'TaskServer',
        config: Optional[Mapping[str, str]] = None,
        cli: Optional[KubectlCli] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        """
        Bind to the server and settle the settings.

        Args:
            server: The task server (port pool, config).
            config: The k8s settings; by default from ``k8s_config``.
            cli: The kubectl CLI; tests pass a fake.
            environ: The engine's environment; by default ``os.environ``.

        Raises:
            ValueError: If a setting cannot be used, or a hosted engine whose other tasks run beside it has no
                key service.
        """
        super().__init__()
        self._server = server
        self._environ = environ if environ is not None else os.environ
        key_url = self._environ.get(CONST_KEY_URL_ENV, '').strip()
        hosted = False
        if not key_url:
            from ..task_engine import _is_saas_engine

            hosted = _is_saas_engine()
        # This setup needs the key service
        if hosted and server._config.get('runtime') != 'k8s':
            raise ValueError(
                f'A hosted engine that also runs tasks beside itself needs the key service: '
                f'set {CONST_KEY_URL_ENV}, or run every task with --runtime=k8s'
            )
        self.config = dict(config) if config is not None else k8s_config(server._config, self._environ)
        if cli is None and key_url:
            from .key_service import KeyCli

            cli = KeyCli(self._environ)
        self._cli = cli or KubectlCli(
            context=self.config['context'],
            namespace=self.config['namespace'],
            # Elsewhere the environment is the operator's own, and a kubeconfig's sign-in plugin may read any of it
            env=kubectl_env(self._environ) if hosted else None,
        )
        # The Jobs a cleanup, a rollback or the startup sweep could not delete
        self._leftovers = Leftovers()
        # The task pods the last sweep saw Pending, by uid, and when this engine first did, by the loop's clock
        self._pending: Dict[str, float] = {}
        # prepare() found a cluster tasks can run in: only that one is swept
        self._ready = False
        self._prepared: Optional[asyncio.Future] = None
        # Which pods and Jobs are this engine instance's
        self._selector = f'{LABEL_EAS}={label_value(self.config["instance"])}'
        self._watcher = PodWatcher(self._cli, self._selector)
        self.pod_metrics = PodMetrics(self._cli, self.config['namespace'], self._selector)
        # The background metrics look of an engine that is not hosted, held so it is not collected mid-run
        self._metrics_look: Optional[asyncio.Future] = None
        # The preparation of the boxes' own namespace, held for the same reason
        self._boxes_look: Optional[asyncio.Future] = None
        # Dial a forwarded port (True) or the pod IP (False)
        self.forwarded = self.forward_mode()
        # Who starts the boxes: this launcher, or one of their own namespace with its own watch, sweep and metrics
        self._boxes = self
        namespace = self._environ.get(CONST_BOX_NAMESPACE_ENV, '').strip()
        if namespace and namespace != self.config['namespace']:
            self._boxes = K8sLauncher(
                server,
                config={**self.config, 'namespace': namespace},
                cli=self._cli.in_namespace(namespace),
                environ={**self._environ, CONST_BOX_NAMESPACE_ENV: ''},
            )

    @property
    def task_data_path(self) -> str:
        """The data directory inside the image."""
        return CONST_CONTAINER_DATA_PATH

    def forward_mode(self) -> bool:
        """
        Whether to dial a task through ``kubectl port-forward`` instead of its pod IP.

        A pod IP routes only inside the cluster: an engine that is a pod itself
        dials it, any other forwards a port of its own host.

        Returns:
            True for the forwarded mode.
        """
        reach = self.config['reach']
        if reach in ('pod', 'forward'):
            return reach == 'forward'
        return not self._environ.get('KUBERNETES_SERVICE_HOST')

    def cleanup_leftovers(self) -> None:
        """
        Delete, in the background, the Jobs an earlier delete could not, and now and then the abandoned pods
        (``_sweep_abandoned``); for the boxes of another namespace too.
        """
        self._leftovers.look(self._sweep_abandoned if self._ready else None)
        if self._boxes is not self:
            self._boxes.cleanup_leftovers()

    async def prepare(self) -> None:
        """
        The startup sweep, the metrics check and the pod watch, once per process.

        ``TaskServer`` runs this at start and every ``start()`` waits for it,
        so this sweep happens before the first task and never again. A failure
        (no kubectl, no cluster, no pod metrics on a hosted engine) is raised
        to each caller and retried by the next one.

        Raises:
            K8sError: If the cluster cannot be used.
        """
        if self._prepared is None:
            self._prepared = asyncio.ensure_future(self._prepare())
        prepared = self._prepared
        try:
            await asyncio.shield(prepared)
        except Exception:
            if self._prepared is prepared:
                self._prepared = None
            raise

    async def _prepare(self) -> None:
        """Sweep, look whether the pods' CPU and memory can be read, then start watching the instance's pods."""
        try:
            await self._sweep()
            await self._check_metrics()
            await self._watcher.start()
        except OSError as e:
            raise K8sError(f'No usable kubectl for --runtime=k8s: {e}') from e
        self._ready = True
        debug(
            f'[k8s] namespace {self.config["namespace"]}, context {self.config["context"] or "(current)"}; '
            f'tasks dialled at {"a forwarded port" if self.forwarded else "the pod IP"}'
        )
        if self._boxes is not self:
            # Boxes an earlier life left go now, not with the first box; a failure is that box's to raise
            self._boxes_look = asyncio.ensure_future(self._prepare_boxes())

    async def _prepare_boxes(self) -> None:
        """Prepare the boxes' own namespace; one that is not ready costs the tasks nothing."""
        try:
            await self._boxes.prepare()
        except K8sError as e:
            warning(f'[k8s] The namespace for custom nodes is not ready: {e}')

    async def _check_metrics(self) -> None:
        """
        Look whether the pods' CPU and memory can be read: a hosted engine bills a task by its CPU.

        A hosted engine waits for the answer; any other engine looks in the
        background (``_warn_without_metrics``), so a metrics API that does not
        answer holds up no start there.

        Raises:
            K8sError: On a hosted engine, if they cannot be read.
            OSError: On a hosted engine, if kubectl cannot be started.
        """
        from ..task_engine import _is_saas_engine

        if not _is_saas_engine():
            self._metrics_look = asyncio.ensure_future(self._warn_without_metrics())
            return
        try:
            await self.pod_metrics.check()
        except K8sError as e:
            raise K8sError(f'A hosted engine bills a task by its CPU, and {self._metrics_unread(e)}') from e

    async def _warn_without_metrics(self) -> None:
        """Say in a warning when the pods' CPU and memory cannot be read."""
        try:
            await self.pod_metrics.check()
        except K8sError as e:
            warning(f'[k8s] Tasks read zero CPU and memory: {self._metrics_unread(e)}')
        except OSError:
            # Not the metrics' fault: the start that needs kubectl names it
            pass

    def _metrics_unread(self, error: K8sError) -> str:
        """
        Why tasks read no CPU and memory, and how to give them their readings.

        Args:
            error: What the metrics look failed with.

        Returns:
            The advice, with what kubectl said.
        """
        return (
            f'the pod metrics (metrics.k8s.io) cannot be read: install metrics-server in the cluster, or grant '
            f'list on pods.metrics.k8s.io in namespace {self.config["namespace"]} to the account kubectl uses ({error})'
        )

    async def _sweep(self) -> None:
        """
        Delete the Jobs an earlier life of this engine instance left behind, and their pods with them.

        A Job the cluster keeps must not keep tasks from starting: the leftovers try again until it is gone.
        """
        # One delete clears them all; only when it fails does the sweep go Job by Job
        try:
            result = await self._cli.run(
                ['delete', 'jobs', '-l', self._selector, '--ignore-not-found', '--wait=false'], check=False
            )
        except (K8sError, OSError) as e:
            result = CliResult(-1, '', str(e))
        if result.returncode == 0:
            removed = sum(1 for line in result.stdout.splitlines() if ' deleted' in line)
            if removed:
                debug(f'[k8s] removed {removed} job(s) left by an earlier run of {self.config["instance"]}')
            return
        # A cluster the engine cannot reach fails here, as before
        names = (await self._cli.run(['get', 'jobs', '-l', self._selector, '-o', 'name'])).stdout.split()
        kept = {}
        for i, name in enumerate(names):
            try:
                deleted = await self._cli.run(['delete', name, '--ignore-not-found', '--wait=false'], check=False)
            except (K8sError, OSError) as e:
                # No answer in time: each next delete would wait as long, and every start waits for the sweep
                kept.update({name: str(e)}, **{rest: 'not tried' for rest in names[i + 1 :]})
                break
            if deleted.returncode != 0:
                kept[name] = deleted.stderr.strip()
        if kept:
            debug(
                f'[k8s] could not delete {len(kept)} of {len(names)} job(s) left by an earlier run of '
                f'{self.config["instance"]}: {"; ".join(f"{name}: {why}" for name, why in kept.items())}'
            )
            for name, why in kept.items():
                # kubectl names each as job.batch/<name>
                self._hold(name.rpartition('/')[2], K8sError(f'left by an earlier run: {why}'))
        elif names:
            debug(f'[k8s] removed {len(names)} job(s) left by an earlier run of {self.config["instance"]}')

    async def _sweep_abandoned(self) -> None:
        """
        Delete the task pods no start waits for any more, of any engine instance.

        The API server may make a Job after the start that asked for it gave up looking, and the instance it is
        labelled with may never start again. A pod of it that runs ends by itself, as nobody sends it a task; one
        that waits for room stays Pending for good and holds its place in the namespace's quota.

        A CLI that serves this instance alone (``KubectlCli.own_only``, the key service's) is asked for this
        instance's pods only, and deletes no other: what another instance left stays to that instance.

        A pod is deleted by its own name, never the Job its labels name: who may create pods can write any Job there.
        Its Job, which makes no second pod, fails with it and goes after its TTL (measured on k3s 1.33). How long a pod
        has been Pending is counted from when this engine first saw it, so the cluster's clock does not matter.

        Raises:
            K8sError: If the cluster refused any of it, or a kubectl did not end in time.
        """
        own_only = getattr(self._cli, 'own_only', False)
        listed = await self._cli.run(pending_pods_command(self._selector if own_only else LABEL_TASK))
        now = asyncio.get_running_loop().time()
        # One already being deleted stays Pending while a finalizer or a lost node holds it: it is asked for no more
        pods = {pod['uid']: pod for pod in json.loads(listed.stdout) if not pod.get('deletionTimestamp')}
        self._pending = {uid: self._pending.get(uid, now) for uid in pods}
        abandoned = []
        for uid, pod in pods.items():
            limit = start_limit(pod)
            if limit is not None and now - self._pending[uid] > limit + CONST_ABANDONED_GRACE:
                abandoned.append(pod['name'])
        refused = []
        # A delete that is refused, is not answered or does not end in time ends none of the others: the pods the
        # cluster keeps must not stand before them in every sweep
        for i in range(0, len(abandoned), CONST_ABANDONED_PER_DELETE):
            names = abandoned[i : i + CONST_ABANDONED_PER_DELETE]
            try:
                try:
                    await self._cli.run(['delete', 'pod', *names, '--ignore-not-found', '--wait=false'])
                except PermissionError:
                    # The key service refuses all of them when one is no longer Pending, a pod that has gone
                    # since the list too: the ones that still are get asked for again, once
                    again = await self._cli.run(pending_pods_command(self._selector if own_only else LABEL_TASK))
                    still = {pod['name'] for pod in json.loads(again.stdout) if not pod.get('deletionTimestamp')}
                    names = [name for name in names if name in still]
                    if names:
                        await self._cli.run(['delete', 'pod', *names, '--ignore-not-found', '--wait=false'])
            except (K8sError, OSError) as e:  # the cluster's refusal, or the key service's, or no answer from it
                refused.append(str(e))
            else:
                debug(f'[k8s] deleted {len(names)} pod(s) that no start waited for any more: {", ".join(names)}')
        if refused:
            raise K8sError('; '.join(refused)[:1000])

    async def _roll_back(
        self, job: str, port: Optional[int], process: Optional[asyncio.subprocess.Process], create: str
    ) -> None:
        """
        Undo a start that failed or was stopped: give the port back, end the attach, delete the Job it made.

        Args:
            job: The Job's name.
            port: The forwarded port, or None.
            process: The ``kubectl attach``, or None before it ran.
            create: 'answered'; 'unanswered' when kubectl's timeout cut it short, and the API server may make the
                Job later; 'not sent', or 'taken' when the name is another run's Job: none of this run to delete.
        """
        # A forward that did not come to listen has ended itself
        if port:
            self._server.release_port(port)
        try:
            await _stop(process)
        finally:
            if create == 'answered':
                await self.remove(job)
            else:
                self._watcher.forget(job)
                if create == 'unanswered':
                    await remove_made_late(
                        f'[k8s] job {job}', lambda timeout, _: self._delete_if_made(job, timeout), self._leftovers
                    )

    async def _delete_if_made(self, job: str, timeout: float) -> bool:
        """
        Delete by name a Job a create cut short may have made, its pod with it.

        Args:
            job: The Job's name.
            timeout: Seconds kubectl may take.

        Returns:
            True when there was one, False when there was none.

        Raises:
            K8sError: If the API server refused, or kubectl did not end within ``timeout``.
        """
        result = await self._cli.run(
            ['delete', 'job', job, '--ignore-not-found', '--wait=false', '-o', 'name'], check=False, timeout=timeout
        )
        if result.returncode != 0:
            raise K8sError(f'kubectl delete failed (exit {result.returncode}): {result.stderr.strip()}')
        # -o name: the Job deleted, nothing when there was none
        return bool(result.stdout.strip())

    async def remove(self, job: str) -> None:
        """
        Delete a Job, its pod with it, and stop watching for that pod.

        It runs while a failure is on its way up or a task is torn down, so a
        failed delete is not raised: the leftovers try again until the Job is
        gone. Only a cancel is, after the same.

        Args:
            job: The Job's name.
        """
        self._watcher.forget(job)
        try:
            await self._delete(job)
        except BaseException as e:
            self._hold(job, e)
            if not isinstance(e, (OSError, K8sError)):
                raise

    async def _delete(self, job: str) -> None:
        """Ask the cluster to delete a Job; one that is not there counts as deleted."""
        await self._cli.run(['delete', 'job', job, '--ignore-not-found', '--wait=false'])

    def _hold(self, job: str, why: BaseException) -> None:
        """
        Leave a Job that was not deleted to the leftovers.

        Args:
            job: The Job's name.
            why: What its delete failed with.
        """
        self._leftovers.hold(f'[k8s] job {job}', lambda: self._delete(job), why)

    def follow_removal(self, job: str, then: Callable[[], None]) -> bool:
        """
        Have ``then`` called once a Job that ``remove`` left to the leftovers is deleted.

        Args:
            job: The Job's name.
            then: Called once.

        Returns:
            False when the Job is not among the leftovers, and ``then`` is not kept.
        """
        return self._leftovers.follow(f'[k8s] job {job}', then)

    async def remove_all(self) -> None:
        """Delete every Job of this engine instance; one that stays is held, as at the start."""
        try:
            await self._sweep()
        finally:
            if self._boxes is not self:
                await self._boxes.remove_all()

    def host_address(self, address: str, setting: str) -> str:
        """
        An address as a pod dials it: a loopback host becomes ``k8s.host_alias``.

        Loopback inside a pod is the pod. A cluster has no name of its own for
        the engine's host (``host.docker.internal`` is Docker Desktop's), so
        without the alias such an address is refused rather than guessed.

        Args:
            address: A model server address.
            setting: What holds it, for the error; the address itself is never shown.

        Returns:
            The address a pod can use.

        Raises:
            K8sError: If the address is a loopback one and there is no alias.
        """
        alias = self.config['host_alias']
        if alias:
            return rewrite_loopback(address, alias)
        if rewrite_loopback(address) != address:
            raise K8sError(
                f'{setting} names this host by a loopback address, which inside a pod is the pod itself; '
                'set RR_K8S_HOST_ALIAS to the name pods reach this host by'
            )
        return address

    def task_env(self, spec: LaunchSpec, overrides: Mapping[str, str]) -> Dict[str, str]:
        """
        The task's environment as the pod gets it, in the start stream and nowhere else.

        Host-only variables stay out, and the runtime's own values (the mounted directories, ``UV_OFFLINE`` where
        ``uv_offline`` is true, and last the launch's own folder, ``RR_ENV_DIR``) go on top. No database DSN is in
        it: a task's environment carries none (``TaskEngine._build_subprocess_env``).

        Args:
            spec: What to launch.
            overrides: Variables the runtime sets.

        Returns:
            The pod's environment.
        """
        env = filter_isolated_task_env(spec.env)
        if spec.custom_nodes:
            memory = with_defaults(self.config, TASK_DEFAULTS[True])['memory']
            env = {**java_heap(parse_quantity(memory)), **env, CONST_CUSTOM_NODES_ENV: '1'}
        # Only where the operator turned it on; by default the task keeps the engine's own UV_OFFLINE, if it passes
        # one. Set here: a run that names a published node passes the task no UV_* name unless RR_SUBPROCESS_ENV
        # lists it
        if self.config['uv_offline'] == 'true':
            env['UV_OFFLINE'] = '1'
        env.update(overrides)
        # Last: the launch's folder is the runtime's to name, never the engine's environment's or a mount's
        if spec.env_dir:
            env[CONST_ENV_DIR_ENV] = spec.env_dir
        return env

    def mounted_directories(self, spec: LaunchSpec) -> Tuple[Dict[str, str], Dict[str, str]]:
        """
        The host directories a task is told about through a variable named in ``k8s.mounts``.

        Each travels in the start stream, lands at ``/opt/data/mounts/<NAME>``
        and the variable points there.

        Args:
            spec: What to launch.

        Returns:
            ``(directories, overrides)``: the host path and the pod path, each by variable name.

        Raises:
            K8sError: If a variable names no directory, or describes the engine host.
        """
        directories: Dict[str, str] = {}
        overrides: Dict[str, str] = {}
        for name in filter(None, (n.strip() for n in self.config['mounts'].split(','))):
            # Inside the image it would replace the image's own value (PATH, PYTHONHOME)
            if is_host_only(name):
                raise K8sError(f'{name} cannot be copied into task pods (k8s.mounts): it describes the engine host')
            path = spec.env.get(name)
            if not path:
                continue
            if not os.path.isdir(path):
                raise K8sError(f'{name} is copied into task pods (k8s.mounts), but {path} is no directory')
            directories[name] = path
            overrides[name] = f'{CONST_CONTAINER_DATA_PATH}/{CONST_MOUNT_DIR}/{name}'
        return directories, overrides

    def manifest(self, spec: LaunchSpec, job: str, payload_size: int, task_args: Sequence[str]) -> Dict[str, Any]:
        """
        The Job for one task.

        It holds no value of the environment and no task file, only the
        bootstrap and the engine's argv. Never a second pod (``backoffLimit``
        0), no token of the cluster's API in the task, none of the namespace's
        service addresses in its environment, and what Pod Security
        ``restricted`` asks for. The pod asks node autoscalers not to evict it.
        The root stays writable, as under docker: ``depends()`` installs into
        the image's tree.

        Args:
            spec: What to launch.
            job: The Job's name.
            payload_size: The length of the start stream the bootstrap must read.
            task_args: The engine's argv.

        Returns:
            The manifest.
        """
        cfg = with_defaults(self.config, TASK_DEFAULTS[spec.custom_nodes])
        limits = {
            'memory': str(cfg['memory']),
            'cpu': str(cfg['cpus']),
        }
        if cfg['ephemeral_storage']:
            limits['ephemeral-storage'] = cfg['ephemeral_storage']
        bootstrap, user = BOOTSTRAP, CONST_IMAGE_UID
        if cfg['pids_limit']:
            bootstrap = PIDS_LIMIT.format(limit=cfg['pids_limit']) + BOOTSTRAP
            user = task_user(job)
        container = {
            'image': cfg['image'],
            'imagePullPolicy': cfg['image_pull_policy'],
            # Run by the image's entrypoint (tini), as under docker: it reaps what the task leaves
            'args': double_dollars(
                ['sh', '-c', bootstrap, 'rr-task', str(payload_size), cfg['start_timeout'], *task_args]
            ),
            'resources': {
                'requests': {'memory': cfg['memory_request'], 'cpu': cfg['cpu_request']},
                'limits': limits,
            },
        }
        # The cluster's own limit, for a pod its `timeout` (task_args) did not end: later by a start's longest time
        lifetime = int(cfg['max_lifetime']) and int(cfg['max_lifetime']) + int(cfg['start_timeout'])
        return self._job(job, spec.task_id, {}, user, container, self._placement(), lifetime, cfg['start_timeout'])

    def box_manifest(self, box_id: str, kind: str) -> Dict[str, Any]:
        """
        The Job for one box, made of nothing but its id, its kind and the operator's settings.

        So the key service can write the same one, and a ready box's says nothing about who will use it. As a
        task's Job, and with a root nothing can write to: ``/scratch`` is the pod's one folder on disk. A box
        always gets a user of its own, which its limit of processes needs. On Fargate the pod names no
        machine, for its namespace's profile places it, and requests what it is limited to, for that is
        what sizes the machine.

        Args:
            box_id: The box's id, the Job's name.
            kind: ``node`` or ``build``.

        Returns:
            The manifest.

        Raises:
            ValueError: If an ``RR_NODE_BOX_*`` setting cannot be used.
        """
        box = box_settings(self._environ, kind)
        limits = {'memory': f'{box.memory}Mi', 'cpu': box.cpus, 'ephemeral-storage': f'{box.scratch}Mi'}
        requests = dict(limits)
        if not box.fargate:
            # As a task's, but never more than the limit, which the cluster would refuse
            for name, key in (('memory', 'memory_request'), ('cpu', 'cpu_request')):
                if (parse_quantity(self.config[key]) or 0) <= parse_quantity(limits[name]):
                    requests[name] = self.config[key]
        container = {
            'image': box.image,
            'imagePullPolicy': 'Never' if UNPUBLISHED_IMAGE.fullmatch(box.image) else 'IfNotPresent',
            'args': double_dollars(
                ['sh', '-c', PIDS_LIMIT.format(limit=box.pids) + 'exec "$@"', 'rr-box', *CONST_BOX_COMMAND]
            ),
            'resources': {'requests': requests, 'limits': limits},
            'volumeMounts': [{'name': 'scratch', 'mountPath': CONST_BOX_SCRATCH}],
        }
        pod = {'volumes': [{'name': 'scratch', 'emptyDir': {'sizeLimit': f'{box.scratch}Mi'}}]}
        if not box.fargate:
            pod.update(self._placement())
        job = self._job(
            box_id,
            box_id,
            {LABEL_BOX: kind},
            task_user(box_id),
            container,
            pod,
            box.lifetime + box.start_timeout,
            str(box.start_timeout),
        )
        container['securityContext']['readOnlyRootFilesystem'] = True
        return job

    def _placement(self) -> Dict[str, Any]:
        """Where a pod may run, as the settings say: the members of its spec, none by default."""
        cfg = self.config
        placed: Dict[str, Any] = {}
        if cfg['node_selector']:
            placed['nodeSelector'] = node_selector(cfg['node_selector'])
        if cfg['tolerations']:
            placed['tolerations'] = tolerations(cfg['tolerations'])
        if cfg['node']:
            placed['nodeName'] = cfg['node']
        if cfg['runtime_class']:
            placed['runtimeClassName'] = cfg['runtime_class']
        return placed

    def _job(
        self,
        job: str,
        task_id: str,
        labels: Mapping[str, str],
        user: int,
        container: Dict[str, Any],
        pod: Mapping[str, Any],
        lifetime: int,
        start_timeout: str,
    ) -> Dict[str, Any]:
        """
        A Job of one pod with one container: what a task's and a box's have in common.

        Args:
            job: The Job's name.
            task_id: What it runs, for the label and the annotation.
            labels: Its further labels.
            user: The user number the pod runs as.
            container: Its container's image, command and resources; the rest is filled in here.
            pod: The pod's further members.
            lifetime: Seconds after which the cluster ends it; 0 for no limit.
            start_timeout: Seconds its start waits for the pod to run, written on the pod for the sweep of
                abandoned starts (``start_limit``).

        Returns:
            The manifest.
        """
        cfg = self.config
        labels = {LABEL_TASK: label_value(task_id), LABEL_EAS: label_value(cfg['instance']), **labels}
        container.update(
            {
                'name': CONST_CONTAINER_NAME,
                # Open and never a terminal: closing it is EOF for --autoterm, not a hangup
                'stdin': True,
                'stdinOnce': True,
                'tty': False,
                'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}},
            }
        )
        job_spec: Dict[str, Any] = {'backoffLimit': 0, 'ttlSecondsAfterFinished': int(cfg['ttl'])}
        if lifetime:
            job_spec['activeDeadlineSeconds'] = lifetime
        return {
            'apiVersion': 'batch/v1',
            'kind': 'Job',
            'metadata': {
                'name': job,
                'labels': labels,
                'annotations': {ANNOTATION_TASK: task_id, ANNOTATION_EAS: cfg['instance']},
            },
            'spec': {
                **job_spec,
                'template': {
                    'metadata': {
                        'labels': labels,
                        # Last, so no setting replaces it: the sweep of any engine reads it
                        'annotations': {
                            **pod_annotations(cfg['pod_annotations']),
                            ANNOTATION_START_TIMEOUT: start_timeout,
                        },
                    },
                    'spec': {
                        'restartPolicy': 'Never',
                        'automountServiceAccountToken': False,
                        'enableServiceLinks': False,
                        'securityContext': {
                            'runAsNonRoot': True,
                            'runAsUser': user,
                            'runAsGroup': CONST_IMAGE_GID,
                            'seccompProfile': {'type': 'RuntimeDefault'},
                        },
                        'containers': [container],
                        **pod,
                    },
                },
            },
        }

    async def _wait_running(self, pod: WatchedPod, image: str, timeout: float) -> None:
        """
        Wait until the watch shows the pod running, with an IP when that is what is dialled.

        ``kubectl attach`` does not wait for a container: on a pod that is
        still being created it fails with "container task not found".

        Args:
            pod: The pod of the Job just created.
            image: Its image, for the error that it cannot be had.
            timeout: Seconds it may take.

        Raises:
            K8sError: If the pod cannot start, ended first, did not start in time or has no IPv4 address to dial.
        """

        def settled() -> bool:
            if pod.ended or pod.waiting in START_FAILURES:
                return True
            return pod.phase == 'Running' and bool(self.forwarded or pod.ip)

        try:
            await asyncio.wait_for(pod.wait(settled), timeout)
        except asyncio.TimeoutError:
            state = ', '.join(filter(None, (pod.phase, pod.waiting))) or 'no pod yet'
            raise K8sError(f'Job {pod.job} did not start within {timeout:g} s ({state})') from None
        if pod.waiting in START_FAILURES:
            raise K8sError(START_FAILURES[pod.waiting].format(image=image, pod=pod.name))
        if pod.ended:
            raise K8sError(f'Pod {pod.name} ended before the task was given to it (exit code {pod.exit_code})')
        if not self.forwarded and ':' in pod.ip:
            raise K8sError(f'Pod {pod.name} has no IPv4 address (task pods need IPv4)')

    async def _send(
        self, process: asyncio.subprocess.Process, payload: bytes, scrub: Callable[[str], str], timeout: float
    ) -> None:
        """
        Write the start stream to the attached CLI, and leave its stdin open.

        Args:
            process: The attached CLI.
            payload: The start stream.
            scrub: Masks what the CLI said (``LaunchSpec.scrub``).
            timeout: Seconds it may take.

        Raises:
            K8sError: If the CLI does not take it in time, or ends before it has taken it; then with what it said.
        """
        process.stdin.write(payload)
        try:
            await asyncio.wait_for(process.stdin.drain(), timeout)
        except asyncio.TimeoutError:
            raise K8sError(f'kubectl attach did not take the task within {timeout:g} s') from None
        except OSError:
            # A broken pipe says nothing; the attach's stderr says why, a role without pods/attach for one
            await _stop(process)
            said = await _tail(process.stderr, CONST_LOOK_TIMEOUT, scrub)
            raise K8sError(f'kubectl attach ended before it took the task: {said or "no message"}') from None

    async def _forward(self, pod: str, port: int, listens: int) -> asyncio.subprocess.Process:
        """
        ``kubectl port-forward`` from a loopback port of this host to the port the pod listens on.

        Args:
            pod: The pod.
            port: The port on this host.
            listens: The pod's port.

        Returns:
            The running process, once it listens.

        Raises:
            K8sError: If it does not come to listen.
        """
        process = await self._cli.spawn(['port-forward', f'pod/{pod}', f'{port}:{listens}', '--address', '127.0.0.1'])
        said = ''
        try:
            while True:
                line = (await asyncio.wait_for(process.stdout.readline(), CONST_FORWARD_TIMEOUT)).decode(
                    errors='replace'
                )
                if 'Forwarding from' in line:
                    return process
                if not line:
                    raise K8sError(f'kubectl port-forward to pod {pod} failed: {said.strip() or "no message"}')
                said = line
        except asyncio.TimeoutError:
            await _stop(process)
            raise K8sError(
                f'kubectl port-forward to pod {pod} did not listen within {CONST_FORWARD_TIMEOUT:g} s: '
                f'{said.strip() or "no message"}'
            ) from None
        except BaseException:
            await _stop(process)
            raise

    async def start(self, spec: LaunchSpec) -> K8sLaunch:
        """
        ``create -f -``, wait for the pod to run, ``attach -i -q``, send the start stream.

        What cannot work is refused before anything is created; on any later
        failure the Job is deleted, the port given back and the helper
        processes ended, and the failure raised. The launch line is checked
        first (``check_launch_line``) and written after the start stream, on
        the same stdin, by a task of its own (``write_launch_line``), as the
        subprocess runtime does.

        Args:
            spec: What to launch.

        Returns:
            The running task.

        Raises:
            K8sError: If the cluster or the image cannot be used, or an address of this host has no alias.
            RuntimeError: If the launch line is over its cap.
        """
        check_launch_line(self, spec.launch_line)
        await self.prepare()
        # The docker runtime's command line, with this host by the name pods reach it by
        task_args = DockerLauncher.task_args(
            spec,
            spec.modelserver and self.host_address(spec.modelserver, '--modelserver'),
            with_defaults(self.config, TASK_DEFAULTS[spec.custom_nodes])['max_lifetime'],
        )
        directories, overrides = self.mounted_directories(spec)
        # The operator's CA file, when the task is given its variable: it travels in the start stream as the
        # directories do, and the variable points at where it lands
        files: Dict[str, str] = {}
        ca_file = str(spec.env.get(CA_FILE_VARIABLE) or '').strip()
        if ca_file and CA_FILE_VARIABLE not in overrides:
            files[CA_FILE_VARIABLE] = ca_file
            overrides[CA_FILE_VARIABLE] = f'{CONST_CONTAINER_DATA_PATH}/{CONST_MOUNT_DIR}/{CA_FILE_VARIABLE}'
        payload = await asyncio.to_thread(
            payload_tar, spec.task_file, self.task_env(spec, overrides), directories, files
        )

        job = job_name(spec.task_id)
        launch = await self._run(
            job,
            self.manifest(spec, job, len(payload), task_args),
            payload,
            image=self.config['image'],
            timeout=float(self.config['start_timeout']),
            listens=CONST_TASK_DATA_PORT_CONTAINER,
            task_id=spec.task_id,
            scrub=spec.scrub,
            cpus=str(self.config['cpus']),
            hand_over=spec.hand_over,
        )
        if spec.launch_line is not None:
            launch.deliver(spec.launch_line)
        return launch

    async def start_box(self, spec: BoxSpec) -> K8sLaunch:
        """
        Start a box as a task is started; its link is all that is sent to its stdin.

        Args:
            spec: Which box.

        Returns:
            The running box (``Launcher.start_box``).

        Raises:
            K8sError: If the cluster or the image cannot be used.
            ValueError: If an ``RR_NODE_BOX_*`` setting cannot be used.
        """
        if self._boxes is not self:
            return await self._boxes.start_box(spec)
        box = box_settings(self._environ, spec.kind)
        manifest = self.box_manifest(spec.box_id, spec.kind)
        await self.prepare()
        return await self._run(
            spec.box_id,
            manifest,
            spec.link,
            image=box.image,
            timeout=float(box.start_timeout),
            listens=CONST_BOX_PORT,
            task_id=spec.box_id,
            scrub=spec.scrub,
            cpus=box.cpus,
        )

    async def _run(
        self,
        job: str,
        manifest: Mapping[str, Any],
        payload: bytes,
        *,
        image: str,
        timeout: float,
        listens: int,
        task_id: str,
        scrub: Callable[[str], str],
        cpus: str,
        hand_over: Optional[Callable[[], None]] = None,
    ) -> K8sLaunch:
        """
        Create a Job, attach to its pod once that runs and send it its input; on any failure undo it all and raise.

        Args:
            job: The Job's name.
            manifest: The Job.
            payload: What its container reads first on its stdin, which stays open.
            image: Its image, for the error that it cannot be had.
            timeout: Seconds the pod may take to run, and then to take the payload.
            listens: The port it listens on.
            task_id: The task's id, for the log.
            scrub: Masks what the CLI said (``LaunchSpec.scrub``).
            cpus: The CPU limit of its container, which its CPU total is held to.
            hand_over: Told right before the payload is sent (``LaunchSpec.hand_over``); a box has none.

        Returns:
            The running Job.

        Raises:
            K8sError: If the cluster or the image cannot be used.
        """
        # Followed before it exists, so no event of its pod is missed
        pod = self._watcher.track(job)
        port: Optional[int] = None
        process: Optional[asyncio.subprocess.Process] = None
        forward: Optional[asyncio.subprocess.Process] = None
        # What the rollback deletes: no Job before the create, or when kubectl did not start; the Job by its name
        # once the API server answered; none when it answered that a Job of that name exists, another run's; and
        # one it may still make, when kubectl's timeout cut the create short
        create = 'not sent'
        try:
            asked = json.dumps(manifest).encode('utf-8')
            create = 'unanswered'

            async def create_job() -> CliResult:
                """The create to its answer, which says what the rollback deletes, a stop come meanwhile or not."""
                nonlocal create
                try:
                    answer = await self._cli.run(['create', '-f', '-'], stdin=asked, check=False)
                except OSError:
                    create = 'not sent'
                    raise
                taken = answer.returncode != 0 and '(AlreadyExists)' in answer.stderr
                create = 'taken' if taken else 'answered'
                return answer

            # A stop waits for the API server's answer, then the rollback deletes the Job it made
            created = await answer_through_cancels(create_job())
            if created.returncode != 0:
                detail = created.stderr.strip() or created.stdout.strip()
                raise K8sError(f'kubectl create failed (exit {created.returncode}): {detail}')
            await self._wait_running(pod, image, timeout)
            process = await self._cli.attach(['attach', '-i', '-q', '-c', CONST_CONTAINER_NAME, pod.name])
            # Until its start stream comes the pod only waits for it
            if hand_over is not None:
                hand_over()
            await self._send(process, payload, scrub, timeout)
            try:
                if pod.vanished:
                    raise K8sError(f'Pod {pod.name} was removed before it took the task')
                if self.forwarded:
                    port = self._server.assign_port()
                    forward = await self._forward(pod.name, port, listens)
                    address = f'127.0.0.1:{port}'
                else:
                    address = f'{pod.ip}:{listens}'
            except (RuntimeError, OSError) as e:
                # A stream that fit in the pipe was "sent" before the attach was refused: it says why, whichever
                # later step failed, a K8sError, the port pool used up or a port-forward that cannot run
                if process.returncode is None:
                    raise
                said = await _tail(process.stderr, CONST_LOOK_TIMEOUT, scrub)
                if not said:
                    raise
                raise K8sError(f'{e}; kubectl attach had ended: {said}') from None
        except BaseException:
            # A stop that comes while a failed start rolls back cancels it: the rollback runs to its end all the same,
            # or the Job stays, watched by no one
            await finish_through_cancels(self._roll_back(job, port, process, create))
            raise
        return K8sLaunch(
            process, address, self._cli, job, pod, port, forward, self._server, self, task_id, listens, cpus
        )
