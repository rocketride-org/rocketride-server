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
Task: Pipeline Task Execution and Lifecycle Management System.

This module provides the core Task class for orchestrating computational pipeline tasks
in isolated subprocess environments. It handles debugging interfaces, real-time monitoring,
resource allocation, multi-client connectivity, and error handling for distributed
data processing systems.

Key Features:
- Isolated subprocess execution with complete lifecycle management
- Multi-interface communication (DAP, stdio) with the task subprocess
- Real-time status monitoring and event broadcasting
- Resource management through the runtime's Launcher (task file, port, cleanup)
- Multi-client support for collaborative debugging
- Environment-aware configuration (development/production)

Classes:
    Task: Main pipeline task execution and lifecycle management

Constants:
    CONST_DEFAULT_MAX_THREADS: Default thread pool size (64)
    CONST_CANCEL_WAIT_TIMEOUT_SECONDS: Graceful termination timeout (5s)
    CONST_STOP_WAIT_TIMEOUT: How long a stop waits for the end after its signals (30s)
    CONST_STATUS_UPDATE_FREQ: Status update frequency (100ms)
    CONST_MAX_READY_TIME: Maximum time to wait for task readiness (30s)

Global Resources:
    allocated_ports: Port allocation tracking to prevent conflicts
"""

import os
import asyncio
import contextlib
import sys
import copy
import json
import time
import socket
import hashlib
import secrets
import re
import shlex
import signal
import weakref
from collections import deque
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Callable,
    Deque,
    Dict,
    FrozenSet,
    Any,
    Iterable,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Set,
    Tuple,
)
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_fixed

from rocketlib import debug, warning, args as startup_args
from ai.constants import (
    CONST_DEFAULT_MAX_THREADS,
    CONST_ISOLATED_ARG,
    CONST_CANCEL_WAIT_TIMEOUT_SECONDS,
    CONST_STOP_WAIT_TIMEOUT,
    CONST_SHUTDOWN_REASON,
    CONST_STATUS_UPDATE_FREQ,
    CONST_MAX_READY_TIME,
    CONST_METRICS_SIGNAL_WAIT,
    CONST_READY_POLL_INTERVAL,
    CONST_STATUS_UPDATE_CANCEL_TIMEOUT,
    CONST_FAILURE_RECORD_TIMEOUT,
    CONST_STATUS_HISTORY_LIMIT,
    CONST_STATUS_MESSAGE_CHARS,
    CONST_ANALYTICS_SLOWEST_DOCS,
    CONST_TASK_DATA_PATH,
    CONST_BILLING_UNAVAILABLE,
    CONST_CHANNEL_DATA_WAIT,
    CONST_SPEND_ALLOW_MAX_SECONDS,
    CONST_SPEND_ALLOW_SECONDS,
    CONST_SPEND_STOP_COMMAND,
    CONST_SPEND_STOP_TIMEOUT,
    CONST_ENGINE_CUT_CODE,
    CONST_CHANNEL_DIAL_LIMIT,
    CONST_CHANNEL_DIAL_WINDOW,
    CONST_CHANNEL_MAX_INFLIGHT,
    CONST_CHANNEL_REDIAL_DELAY,
    CONST_FRAME_REFUSAL_REPORT_SECONDS,
    CONST_RELEASE_GLOBALS_TIMEOUT,
)
from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
from ai.common.dap import DAPBase, DAPClient, TransportWebSocket
from ai.common.node_config import resolve_node_config
from ai.common.secret_names import CONST_SUBPROCESS_ENV_NOT_SECRETS, CONST_SUBPROCESS_ENV_SECRET_WORDS  # noqa: F401
from ai.common.secret_names import looks_like_a_secret as _looks_like_a_secret
from ai.common.server_env import (
    MEDIA_FFMPEG_SETTING,
    MEDIA_FFMPEG_TIMEOUT_SETTING,
    OAUTH_BROKER_SETTING,
    media_ffmpeg,
    media_ffmpeg_timeout,
    oauth_broker_url,
)
from ai.common.utils.outbound import carries_userinfo as _carries_userinfo
from hosting import MODEL_SERVER_FLAG
from rocketride.core.constants import STREAM_EVENT
from ai.modules.task import node_store
from ai.modules.task.pipeflow import apply_pipeflow_event
from ai.modules.task.run_log import RunLogWriter
from ai.modules.task.task_channel import (
    ChannelRefused,
    ChannelReply,
    ChannelStreams,
    handle as handle_channel_request,
    register_channel_command,
)
from rocketride import (
    TASK_STATUS,
    TASK_STATUS_FLOW,
    TASK_STATUS_COMPONENT_STAT,
    TASK_STATUS_SLOWEST_DOC,
    TASK_STATE,
    EVENT_TYPE,
)
from .dbg_stdio import DbgStdio
from .launcher import Launch, Launcher, LaunchSpec
from .launcher import subprocess as subprocess_runtime
from .task_home import (
    CONST_TASK_HOME_NAMES,
    CONST_TASK_HOME_PREFIXES,
    make_task_home,
    model_cache_env,
    remove_task_home,
    task_home_env,
)
from .launcher.base import CONST_AUTOTERM_FLAG, CONST_ENGINE_SET_ARGS, CONST_LAUNCH_LINE_FLAG
from .launcher.base import CONST_CONTAINER_ENGINE_DIR, CONST_ENVS_DIR, finish_through_cancels, wait_through_cancels
from .engine_key import (
    IndexMap,
    index_map_of,
    key_control,
    pipeline_stack,
    shape_spec,
    stack_order,
    written_config_digest,
)
from .component_checks import not_a_source_sentence
from .interfaces import source_kind
from .pipeline import (
    _holds_engine_env_macro,
    engine_env_macro_errors,
)
from .types import LAUNCH_TYPE, EngineState, TaskError
from .task_control import DEPLOY_RAIL_TRIGGERS
from .task_conn import TaskConn
from . import credential_scrub, node_credentials, run_log, run_log_seal  # noqa: F401 (node_credentials registers credential.get)
from . import node_fetch  # noqa: F401 (registers node.manifests and node.fetch)
from ai.doors import channel as door_channel  # noqa: E402 (registers state.* and fs_*: a node's state and files doors)
from . import deployment_failures
from .failure_text import person_text
from .global_slots import GlobalSlotRegistry
from .task_metrics import TaskMetrics, TraceUsage

# Serialized-size cap for one trace payload. A trace (and its derived flow)
# can carry whole documents or model responses, as a node's narration
# (apaevt_sse) can carry whatever the node sends; every event fans out to
# EVERY subscribed websocket and into the run-log continuum. Trace payloads
# over this cap are replaced by an honest truncation marker here; the run
# log bounds every stored event, narration included, to its own much
# smaller cap (run_log.truncate_event, CONST_LOG_EVENT_PAYLOAD_BYTES).
CONST_TRACE_PAYLOAD_CAP = 1_000_000
# How much of the oversized payload the marker keeps: the cap minus a
# little headroom for the marker fields themselves — an over-cap payload
# still ships (just under) the full megabyte, clipped rather than shrunk.
CONST_TRACE_PREVIEW_BYTES = CONST_TRACE_PAYLOAD_CAP - 1_024

# The engine numbers the request trees it starts itself (a scan's) from here, the server its own from 1
# (engine-lib store/headers/endpoint.hpp)
CONST_ENGINE_TRACE_BASE = 1 << 40

# Characters of a failed start's error the engine's line keeps and masks: an
# error that quotes what a task wrote while it started (at most 4000 characters
# and a few words) fits whole, unless repr escapes most of those characters as
# control characters
CONST_STARTUP_FAILURE_KEPT = 16000

# How many times one event's run-log writers are resolved while one of them,
# another engine's, closes during the resolution (TaskEngine._forward_task_event
# Step 3). Each pass after the first opens the stream's next writer, so a
# second pass settles unless runs keep ending under it.
_RUN_LOG_RESOLVE_PASSES = 4

# Per-(event_loop, stream_key) lock serializing draining-engine run-log handoffs
# against concurrent `_run_log_for` lookups (R14-C04-06-b1). Lock order invariant:
# ALWAYS acquired OUTSIDE any engine's `_run_log_open_lock` (and outside
# `run_log.stream_lock`), so no cycle is possible.
_RUN_LOG_HANDOFF_LOCKS: 'weakref.WeakValueDictionary[Tuple[Any, str], asyncio.Lock]' = weakref.WeakValueDictionary()


def _run_log_handoff_lock(stream: str) -> asyncio.Lock:
    """Return the per-stream handoff lock on the running event loop."""
    loop = asyncio.get_running_loop()
    k = (loop, stream)
    lock = _RUN_LOG_HANDOFF_LOCKS.get(k)
    if lock is None:
        lock = asyncio.Lock()
        _RUN_LOG_HANDOFF_LOCKS[k] = lock
    return lock


# A routing helper's ``owner`` left out: the helper looks the tree's owner up itself. Passed as None, the caller
# looked it up and found none (TaskEngine._forward_task_event looks it up once, before anything awaits)
_LOOK_UP: Any = object()

# What a holder of a shared engine reads of the engine's end (TaskEngine.holder_exit_text), by how it ended: the
# engine's own exit text names whatever it did last, which may be another holder's work or the internals of a pipe
# the holder does not own, so it goes to the ops stream only
SHARED_EXIT_STOPPED = 'The shared engine stopped'
SHARED_EXIT_CRASHED = 'The shared engine stopped unexpectedly'
SHARED_EXIT_START_FAILED = 'The shared engine failed to start'


def _serialize_trace_json(value: Any) -> Tuple[str, int]:
    """Serialize ``value`` as UTF-8 JSON (falling back to ASCII escapes on lone surrogates) and return ``(text, utf8_bytes)``."""
    text = json.dumps(value, ensure_ascii=False)
    try:
        encoded = text.encode('utf-8')
    except UnicodeEncodeError:
        text = json.dumps(value, ensure_ascii=True)
        encoded = text.encode('utf-8')
    return text, len(encoded)


def cap_trace_payload(trace: Any) -> Any:
    """Clamp one trace payload to ``CONST_TRACE_PAYLOAD_CAP`` serialized bytes.

    Under the cap the payload passes through untouched. Over it, the whole
    structure is replaced with a marker — ``{'truncated': True,
    'originalBytes': N, 'preview': <first bytes of the serialized JSON>}`` —
    because pruning arbitrary nested user data field-by-field is guesswork,
    while the marker is honest and bounded. Applied ONCE where apaevt_trace
    is parsed, so the broadcast trace, the derived flow, and the run-log
    continuum all carry the same clamped payload (replay reproduces exactly
    what live viewers saw).

    Args:
        trace: The raw trace payload from the engine event.

    Returns:
        The payload unchanged, or the truncation marker.
    """
    if not trace:
        return trace
    try:
        raw, raw_bytes = _serialize_trace_json(trace)
    except (TypeError, ValueError):
        # Unserializable payloads fail later anyway — leave them for the
        # transport's own error handling rather than masking the bug here.
        return trace
    if raw_bytes <= CONST_TRACE_PAYLOAD_CAP:
        return trace
    # The bound must hold for the marker AS IT TRAVELS: `preview` holds
    # already-serialized JSON text, and re-serializing it escapes every
    # quote/backslash (control chars become 6-byte \uXXXX escapes), so an
    # object-heavy preview inflates well past its slice length. Size the
    # serialized UTF-8 marker and trim proportionally until it fits.
    preview = raw[:CONST_TRACE_PREVIEW_BYTES]
    while preview:
        marker = {'truncated': True, 'originalBytes': raw_bytes, 'preview': preview}
        _, size = _serialize_trace_json(marker)
        if size <= CONST_TRACE_PAYLOAD_CAP:
            return marker
        # Proportional trim converges in a couple of passes; the -1 makes
        # progress even when the ratio rounds to no change.
        preview = preview[: max(0, len(preview) * CONST_TRACE_PAYLOAD_CAP // size - 1)]
    return {'truncated': True, 'originalBytes': raw_bytes, 'preview': ''}


def cap_status_message(message: Any) -> Any:
    """
    Bound one message the task status keeps to ``CONST_STATUS_MESSAGE_CHARS`` characters.

    The status (its errors, warnings and status line) rides whole on every
    status event and into the run log, so one long message would be sent
    again on each of them. A message within the cap is kept as it came; a
    longer one keeps its beginning (where an engine names the failing node)
    and its end (where a traceback names the exception) around the marker
    ``[... N characters cut ...]``, the whole within the cap.

    Args:
        message: The message text as the event carried it.

    Returns:
        The message unchanged when it is not a string or is within the cap,
        else the cut text.
    """
    if not isinstance(message, str) or len(message) <= CONST_STATUS_MESSAGE_CHARS:
        return message
    # The marker is sized with the message's own length as N: the count it finally names is no longer, so the
    # text kept beside it never takes the result past the cap
    room = CONST_STATUS_MESSAGE_CHARS - len(f'\n[... {len(message)} characters cut ...]\n')
    head = room - room // 2
    tail = room // 2
    cut = len(message) - head - tail
    return f'{message[:head]}\n[... {cut} characters cut ...]\n{message[len(message) - tail :]}'


def abnormal_end_reason(errors: Any, warnings: Any) -> Optional[str]:
    """
    The reason the server log gives for a run that ended abnormally: what the run last said.

    A run that refuses itself (its nodes could not be fetched or installed) warns ``Refusing to run: ...``, naming
    the node, after the errors of the failure behind it (an installer's ``Failed to compile constraints: ...``).
    That warning is the reason when there is one; otherwise the last error, else the last warning.

    Args:
        errors: The run's status errors.
        warnings: The run's status warnings.

    Returns:
        The message as the status holds it, or None when the run said nothing.
    """
    refusals = [w for w in warnings or [] if isinstance(w, str) and 'Refusing to run:' in w]
    said = (refusals or errors or warnings or [None])[-1]
    return said or None


def named_by_node(text: str, providers: Iterable[str]) -> str:
    """
    ``text`` with each node's folder name (``rocketride__x``) written as the node's id (``rocketride.x``).

    A run names a node by the folder it unpacks it into (``node_deploy.module_of``: the id with ``__`` for each
    ``.``); the server log names nodes by id. Only the run's own nodes are rewritten, and only whole names.

    Args:
        text: What the run said.
        providers: The ids of the run's nodes.

    Returns:
        The text, each of those folder names replaced by its id.
    """
    for provider in {str(p) for p in providers if p}:
        module = provider.replace('.', '__')
        if module != provider:
            text = re.sub(rf'(?<![\w.]){re.escape(module)}(?!\w)', lambda _: provider, text)
    return text


if TYPE_CHECKING:
    from ai.account.models import AccountInfo

    from .task_control import TaskControl
    from .task_server import TaskServer


class AdmittedBinding(NamedTuple):
    """
    One binding EaaS sent an engine and has not ended (``TaskEngine.admit_binding``).

    Attributes:
        control_key: The registry key of the control the binding runs under.
        caller: The account of the request that opened it; None for a binding
            the server opens with no caller.
        trace_id: The engine's bare traceId of the request tree the binding
            opened, once the engine has answered with it (``bind_tree``);
            the tree is final when the binding ends (R327).
        dispatch: It came from the trusted in-process deploy dispatch, the one
            start that holds no credential: what the doors tell the account's
            ``credential_limits`` (``deploy``) when a handle opens (R7 C21).
    """

    control_key: str
    caller: Optional['AccountInfo']
    trace_id: Optional[int] = None
    dispatch: bool = False


# Environment the task subprocess inherits from the engine. The engine process
# holds deployment-level credentials (object store, identity provider, database,
# encryption) next to the pipeline-facing ROCKETRIDE_* namespace, and pipeline
# code — plus anything it launches, e.g. a stdio MCP server — reads its
# environment freely. So the child gets an allowlist, never a copy of the whole
# environment: the process-runtime baseline below and whatever the operator
# opts in through RR_SUBPROCESS_ENV.
#
# No ROCKETRIDE_* name passes, by default or by opt-in, on any engine
# (CONST_SUBPROCESS_ENV_CLIENT_PREFIX): that is the clients' namespace (the
# address and key an SDK, a CLI or the extension reads), never a task's.
# Nothing fills a ${...} in a pipeline, so no value of that namespace reaches
# a node by any other road either.
#
# RR_SUBPROCESS_ENV is a comma- or space-separated list of extra names; a
# trailing '*' passes a prefix ('SLACK_BOT_TOKEN,GH_*'). A bare '*' hands the
# child the entire environment but the names no task ever gets, which is the
# pre-allowlist behaviour — only sensible on a single-user install, and refused
# on a hosted or shared-host engine, as is any prefix that spans a name such an
# engine never passes (_wide_opt_ins). It lives in the operator-only RR_* tier
# on purpose: it is the server's own setting, not a name of the clients'
# namespace.
CONST_SUBPROCESS_ENV_OPT_IN = 'RR_SUBPROCESS_ENV'

# The clients' namespace, which no task subprocess gets, whatever RR_SUBPROCESS_ENV opts in
CONST_SUBPROCESS_ENV_CLIENT_PREFIX = 'ROCKETRIDE_'

CONST_SUBPROCESS_ENV_NAMES = frozenset(
    {
        # Process basics (POSIX)
        'PATH',
        'HOME',
        'USER',
        'LOGNAME',
        'SHELL',
        'PWD',
        'TERM',
        'TZ',
        'LANG',
        'LANGUAGE',
        'TMPDIR',
        'TMP',
        'TEMP',
        # Shared-library lookup
        'LD_LIBRARY_PATH',
        'DYLD_LIBRARY_PATH',
        'DYLD_FALLBACK_LIBRARY_PATH',
        'DYLD_FRAMEWORK_PATH',
        # TLS trust and proxies (requests/httpx/curl read these; the proxy
        # names are conventionally lowercase on POSIX — matching is
        # case-insensitive, see filter_subprocess_env)
        'SSL_CERT_FILE',
        'SSL_CERT_DIR',
        'REQUESTS_CA_BUNDLE',
        'CURL_CA_BUNDLE',
        'HTTP_PROXY',
        'HTTPS_PROXY',
        'ALL_PROXY',
        'NO_PROXY',
        'FTP_PROXY',
        # The operator's outbound proxy and CA file for the nodes' own calls
        # (ai.common.utils.outbound): the task reads them as the server does.
        # Not the server's secrets: a node that sends through the proxy holds
        # its address and password anyway, and a CA certificate is public.
        # Under docker and k8s the launcher puts the file in the task and
        # points the variable at it
        'RR_OUTBOUND_PROXY',
        'RR_OUTBOUND_CA_FILE',
        # Windows process basics
        'SYSTEMROOT',
        'WINDIR',
        'SYSTEMDRIVE',
        'COMSPEC',
        'PATHEXT',
        'USERPROFILE',
        'USERNAME',
        'HOMEDRIVE',
        'HOMEPATH',
        'APPDATA',
        'LOCALAPPDATA',
        'PROGRAMDATA',
        'PROGRAMFILES',
        'PROGRAMFILES(X86)',
        'PROGRAMW6432',
        'COMMONPROGRAMFILES',
        'COMMONPROGRAMFILES(X86)',
        'ALLUSERSPROFILE',
        'PUBLIC',
        'OS',
        'NUMBER_OF_PROCESSORS',
        'PROCESSOR_ARCHITECTURE',
        'PROCESSOR_IDENTIFIER',
        'PROCESSOR_LEVEL',
        'PROCESSOR_REVISION',
        # The model caches no prefix below admits: EasyOCR's and DocTR's
        # download folders (the others, HF_HOME, TORCH_HOME, NLTK_DATA,
        # UV_CACHE_DIR and PIP_CACHE_DIR, pass by their prefixes). Downloaded
        # models and wheels, not credentials; a hosted launch always carries
        # all seven, at the
        # operator's folders when the engine sets none
        # (task_home.CONST_MODEL_CACHE_NAMES). Not EasyOCR's generic
        # MODULE_PATH fallback, which EASYOCR_MODULE_PATH comes before
        'EASYOCR_MODULE_PATH',
        'DOCTR_CACHE_DIR',
        # The RocketRide service the child reaches itself: its own web
        # server's CORS policy. The OAuth broker (RR_OAUTH_BROKER_URL) and the
        # media toolkit's FFmpeg (RR_MEDIA_FFMPEG, RR_MEDIA_FFMPEG_TIMEOUT) are
        # the server's settings, which it hands the task as flags
        # (LaunchSpec, rocketlib's hosting; R427): a node reads its connection
        # and its config, never an environment variable. The object store, its
        # secret, the public address and the fetch-URL signing key stay
        # behind: a node's files go through the server (self.files, plan 5.7),
        # which signs its links, and so does a node's state, whose store
        # (Redis on a hosted engine) the child never reaches either.
        'RR_CORS_ORIGINS',
        # Operator opt-in that makes task processes hide their /proc entries
        # (ai.proc_privacy); non-secret, and tasks must see it to act on it
        'RR_PROC_PRIVATE',
        # The models whose own repository code the Hugging Face loaders may run
        # (ai.common.models.base, self-hosted only: subprocess_env_refusals
        # refuses it on a hosted or shared-host engine); the task's loaders read it
        'RR_TRUSTED_MODEL_CODE',
        # A developer's opt-out that keeps a Linux engine dumpable (R348): the
        # task's own engine reads it at native start, and ignores it when the
        # task runs --hosted
        'RR_DUMPABLE',
        # The engine's crash-reporting overrides on Linux: the crash handler's
        # path (relocated installs, containers) and the crash database folder.
        # The task's own engine reads them as it starts. Not secrets
        'RR_CRASHPAD_HANDLER',
        'RR_CRASHDB_DIR',
        # The test-mock module directory (test servers only): node.py puts it
        # first on sys.path; a pipeline's avoidMocks removes it below
        'RR_MOCK',
        # Operator-tier billing switch (R389, Rod's decision): '1' charges a
        # pool item's start-up (its create()) to the request whose take made
        # it; unset, start-up is unpaid, as today. rocketlib.process reads it
        # once, as the engine loads it, before any node code runs
        'RR_POOL_STARTUP_BILLED',
        # No provider API key passes (R427): a node takes its key from its
        # connection or its config, never from the engine's environment, and
        # refuses a blank one in its own words, so no vendor SDK falls back to
        # its own variable. The bare names this list once carried as
        # engine-host fallbacks (OPENAI_API_KEY, ELEVENLABS_API_KEY,
        # RIME_API_KEY, NOTION_API_KEY, MEM0_API_KEY, COGNEE_API_KEY,
        # HYDRA_DB_API_KEY, HYDRA_DB_BASE_URL, HOTDATA_*, LASER_CONNECTION_STRING,
        # XTRACE_*; EXA_API_KEY and CRUSTDATA_API_KEY before them, R290) reach
        # a task only by the operator's RR_SUBPROCESS_ENV opt-in. An engine
        # still setting HYDRA_DB_BASE_URL is refused before launch
        # (CONST_ENGINE_ENV_REFUSALS).
    }
)

CONST_SUBPROCESS_ENV_PREFIXES = (
    # Interpreter and package tooling
    'PYTHON',
    'UV_',
    'PIP_',
    'VIRTUAL_ENV',
    # Locale and XDG base dirs. On a hosted engine no operator's
    # XDG_* value passes, nor HOME, USERPROFILE, HOMEDRIVE, HOMEPATH, APPDATA or
    # LOCALAPPDATA (task_home.CONST_TASK_HOME_NAMES): the launch gets a home of
    # its own instead (TaskEngine._build_subprocess_env)
    'LC_',
    'XDG_',
    # No 'AWS_': boto3's environment chain (static keys, or the web-identity
    # role Kubernetes injects), which the AWS nodes fall back to when their own
    # config names no keys, is the engine's identity, and the engine's identity
    # no longer reaches a task by default (R436). A self-hosted operator opts
    # names in through RR_SUBPROCESS_ENV (by name, or 'AWS_*'); a hosted or
    # shared-host engine passes no AWS_* name at all
    # (CONST_SUBPROCESS_ENV_HOSTED_NEVER_PREFIXES).
    # ML runtime caches and thread tuning; the Hugging Face tokens among these
    # names pass only by opt-in (CONST_SUBPROCESS_ENV_HF_TOKENS). On a hosted or
    # shared-host engine a name these prefixes admit that looks like a secret
    # does not pass (_looks_like_a_secret)
    'HF_',
    'HUGGINGFACE_',
    'TRANSFORMERS_',
    'TOKENIZERS_',
    'TORCH_',
    'PYTORCH_',
    'CUDA_',
    'NVIDIA_',
    'OMP_',
    'MKL_',
    'OPENBLAS_',
    'TIKTOKEN_',
    'NLTK_',
)


def _subprocess_env_opt_in(environ: Mapping[str, str]) -> Tuple[frozenset, Tuple[str, ...]]:
    """Parse RR_SUBPROCESS_ENV into (exact names, prefixes), upper-cased."""
    names = set()
    prefixes = []
    for item in environ.get(CONST_SUBPROCESS_ENV_OPT_IN, '').replace(',', ' ').split():
        item = item.upper()
        if item.endswith('*'):
            prefixes.append(item[:-1])  # '*' alone → '' → matches everything
        else:
            names.add(item)
    return frozenset(names), tuple(prefixes)


# The server's settings it hands every task as a command-line flag
# (--oauth-broker=, --media-ffmpeg=, --media-ffmpeg-timeout=; LaunchSpec,
# rocketlib's hosting; R427). They are flag-only: a node reads its connection
# and its config, never an environment variable, so no task gets them in its
# environment either, on any engine, whatever RR_SUBPROCESS_ENV opts in (an
# exact name, 'RR_*' or a bare '*' would otherwise pass them beside the
# flags). Joined into CONST_SUBPROCESS_ENV_NEVER below.
CONST_SUBPROCESS_ENV_FLAG_ONLY = frozenset({OAUTH_BROKER_SETTING, MEDIA_FFMPEG_SETTING, MEDIA_FFMPEG_TIMEOUT_SETTING})

# Engine secrets no task subprocess ever gets, whatever RR_SUBPROCESS_ENV opts
# in (a prefix such as 'RR_' or a bare '*' would otherwise pass them), and the
# flag-only settings above. The
# datacore grant key would let pipeline code mint a grant for any tenant's
# database, and the broker token is the provisioner's bearer (RR_DB_BROKER_TOKEN;
# its URL, RR_DB_BROKER_URL, may carry credentials too).
# rocketride-saas #975. The broker's retired ROCKETRIDE_ spellings refuse to
# start the server and nothing reads them; no ROCKETRIDE_* name reaches a task
# (CONST_SUBPROCESS_ENV_CLIENT_PREFIX), and they are named here too, as defence
# in depth, so a hosted engine refuses an opt-in prefix that spans them in words
# (_wide_opt_ins). The server's own API key and its
# MCP credential are what every client presents to this server: pipeline code
# holding them could act as the server's operator. The rest are the server's
# own secrets, which no task has any use for: each is read by the server
# process only (where, at each name).
CONST_SUBPROCESS_ENV_NEVER = frozenset(
    {
        'RR_DATACORE_GRANT_KEY',
        'RR_DB_BROKER_TOKEN',
        'RR_DB_BROKER_URL',
        'ROCKETRIDE_DB_BROKER_TOKEN',
        'ROCKETRIDE_DB_BROKER_URL',
        'RR_APIKEY',
        'RR_MCP_ENGINE_AUTH',
        # The object store's URL (it may carry credentials) and its secret (ai.account.store)
        'RR_STORE_URL',
        'RR_STORE_SECRET_KEY',
        # The fetch-URL signing key (ai.account.file_store, ai.modules.task.fetch)
        'RR_SIGNING_KEY',
        # The retired parameter-token secret. Nothing reads it now that the engine no
        # longer seals a pipeline's parameters, but a deployment that still sets it
        # keeps the guarantee it had: the name stays blocked rather than becoming a
        # secret that a bare '*' would start passing to tasks
        'RR_PARAM_TOKEN_SECRET',
        # The hosted server's (the SaaS extension's): its master encryption key, its
        # database and Redis URLs (both may carry credentials), its Stripe key and
        # webhook secrets, the MCP proxy's client secret, and the service tokens it
        # presents to Zitadel, the OAuth Lambda and the model server
        'RR_ENCRYPTION_KEY',
        'RR_DB_URL',
        'RR_REDIS_URL',
        'RR_STRIPE_SECRET_KEY',
        'RR_STRIPE_WEBHOOK_SECRET',
        'RR_STRIPE_CONNECT_WEBHOOK_SECRET',
        'RR_MCP_PROXY_CLIENT_SECRET',
        'RR_ZITADEL_SERVICE_TOKEN',
        'RR_LAMBDA_SERVICE_TOKEN',
        'RR_MODEL_SERVER_AUTH_TOKEN',
        # The server's settings a task gets only as flags (CONST_SUBPROCESS_ENV_FLAG_ONLY, above)
        *CONST_SUBPROCESS_ENV_FLAG_ONLY,
    }
)


# The engine's Hugging Face tokens. The 'HF_' and 'HUGGINGFACE_' prefixes pass
# the runtime's non-secret settings (HF_HOME, HF_HUB_CACHE, HF_ENDPOINT,
# HF_HUB_OFFLINE), but not these: a self-hosted operator opts them in through
# RR_SUBPROCESS_ENV, by name or by prefix, and a hosted or shared-host engine
# never passes them (R436).
CONST_SUBPROCESS_ENV_HF_TOKENS = frozenset(
    {
        'HF_TOKEN',
        'HUGGING_FACE_HUB_TOKEN',
        'HUGGINGFACE_HUB_TOKEN',
        'HF_API_TOKEN',
    }
)

# The cloud identity the engine itself runs as, and the endpoints that hand
# it out. On a hosted or shared-host engine the engine's identity is the
# platform's, and pipeline code holding it could act as the platform in its
# cloud account (R436), so a name under these prefixes never passes there, not
# by default, not by an opt-in name, not by an opt-in prefix (a prefix that
# spans one is refused: _wide_opt_ins). They cover boto3's environment
# chain (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN,
# AWS_SECURITY_TOKEN, AWS_PROFILE, AWS_DEFAULT_PROFILE, AWS_SHARED_CREDENTIALS_FILE,
# AWS_CONFIG_FILE, AWS_ROLE_ARN, AWS_ROLE_SESSION_NAME, AWS_WEB_IDENTITY_TOKEN_FILE,
# AWS_CONTAINER_*, AWS_EC2_METADATA_SERVICE_ENDPOINT[_MODE], Bedrock's
# AWS_BEARER_TOKEN_BEDROCK), Google's (GOOGLE_APPLICATION_CREDENTIALS, the
# gcloud CLI's CLOUDSDK_*, GCE_METADATA_HOST, GCE_METADATA_IP), Azure's
# (AZURE_CLIENT_ID, AZURE_CLIENT_SECRET, AZURE_TENANT_ID,
# AZURE_FEDERATED_TOKEN_FILE, AZURE_CLIENT_CERTIFICATE_PATH, AZURE_USERNAME,
# AZURE_PASSWORD) and the cluster's API server (KUBERNETES_SERVICE_HOST,
# KUBERNETES_SERVICE_PORT). AWS_EC2_METADATA_DISABLED goes with its family: it
# would only ask boto3 not to dial the instance metadata service, which
# pipeline code can unset; the network is what keeps a task from it. A
# self-hosted operator opts any of them in as before.
CONST_SUBPROCESS_ENV_HOSTED_NEVER_PREFIXES = ('AWS_', 'GOOGLE_', 'AZURE_', 'CLOUDSDK_', 'GCE_', 'KUBERNETES_')

# And the names outside those families a hosted or shared-host engine never
# passes, whatever the opt-in: the Hugging Face tokens, the file one is read
# from (HF_TOKEN_PATH; the task's environment also turns the implicit token
# off, CONST_HF_IMPLICIT_TOKEN_ENV), and Azure's managed-identity endpoints
# (App Service, Functions, Arc, Cloud Shell) with the secret each is called
# with, and the pip and uv configuration files the engine names (a pip.conf or
# uv.toml there may hold a credentialed index the URL check never reads).
CONST_SUBPROCESS_ENV_HOSTED_NEVER = CONST_SUBPROCESS_ENV_HF_TOKENS | {
    'HF_TOKEN_PATH',
    'MSI_ENDPOINT',
    'MSI_SECRET',
    'IDENTITY_ENDPOINT',
    'IDENTITY_HEADER',
    'PIP_CONFIG_FILE',
    'UV_CONFIG_FILE',
}

# Vendor tracing and telemetry switches. Each makes a library a node uses send what passes through it to a host the
# environment names: LangSmith's and LangChain's tracing (every LangChain node's prompts, tool calls and answers),
# the OpenTelemetry exporters' endpoint and headers, Mistral's telemetry (its exporter sends the caller's key as a
# bearer to MISTRAL_OTLP_TRACES_ENDPOINT) and google-cloud-storage's trace switch (Google GenAI's record and replay
# switches are GOOGLE_* names, already in CONST_SUBPROCESS_ENV_HOSTED_NEVER_PREFIXES). None passes by default (no
# default prefix spans them); a self-hosted operator may still opt one in. On a hosted or shared-host engine none
# passes, and an opt-in that names one, or a prefix spanning or inside one, refuses the start in words
# (_tracing_opt_ins), as a wide opt-in does.
CONST_SUBPROCESS_ENV_TRACING_PREFIXES = ('LANGSMITH_', 'LANGCHAIN_', 'OTEL_', 'MISTRAL_OTLP_')
CONST_SUBPROCESS_ENV_TRACING_NAMES = frozenset({'MISTRAL_SDK_TELEMETRY', 'ENABLE_GCS_PYTHON_CLIENT_OTEL_TRACES'})

# On a hosted or shared-host engine a name admitted only by a prefix (a
# default one, or an operator's opt-in prefix), never by
# its exact name, does not pass when it looks like a secret
# (_looks_like_a_secret, ai.common.secret_names: one of its '_'-separated parts
# starts or ends with one of CONST_SUBPROCESS_ENV_SECRET_WORDS, and it is not
# one of CONST_SUBPROCESS_ENV_NOT_SECRETS; both lists are imported above, so
# they stay importable from here). The rule lives in ai.common so the
# environment a node gives a program it starts (ai.common.child_environment)
# holds back the same names. Such a name set in the engine's own environment
# stays with the engine there; an operator passes one by opting it in by its
# exact name. PWD as a whole name is the working directory, which passes by
# name (CONST_SUBPROCESS_ENV_NAMES) before this test is reached.

# On a hosted or shared-host engine a task's start is REFUSED in words while
# a variable it would get holds a URL with userinfo (scheme://user[:password]@
# in any item of a whitespace- or comma-separated list), WHATEVER its name
# (PIP_CONSTRAINT, UV_OVERRIDE, HF_ENDPOINT, an opted-in *_URL, ...): naming
# the variable, never its value; so is the server's start
# (subprocess_env_refusals). Dropping it would not do: pip and uv would fall
# back to the public index (a private PIP_EXTRA_INDEX_URL's package names then
# resolve on PyPI, which is dependency confusion) or go out without the proxy.
# These names are the ones whose value may also be a URL WITHOUT a scheme,
# where 'user:password@host:port' carries userinfo too (a proxy), or a list of
# uv's name=url entries: pip's and uv's package indexes and find-links, uv's
# Python download mirrors and publish URLs, pip's own proxy and the proxies
# every HTTP client reads (uv has no proxy variable of its own: it reads
# these). Each is refused for a credentialed value whether or not it would
# pass. PIP_TRUSTED_HOST is a host list, not a URL.
CONST_SUBPROCESS_ENV_URL_NAMES = frozenset(
    {
        'PIP_INDEX_URL',
        'PIP_EXTRA_INDEX_URL',
        'PIP_FIND_LINKS',
        'PIP_PROXY',
        'UV_INDEX_URL',
        'UV_EXTRA_INDEX_URL',
        'UV_DEFAULT_INDEX',
        'UV_INDEX',
        'UV_FIND_LINKS',
        'UV_PYTHON_INSTALL_MIRROR',
        'UV_PYPY_INSTALL_MIRROR',
        'UV_PUBLISH_URL',
        'UV_PUBLISH_CHECK_URL',
        'HTTP_PROXY',
        'HTTPS_PROXY',
        'ALL_PROXY',
        'FTP_PROXY',
    }
)


def _wide_opt_ins(opt_prefixes: Tuple[str, ...]) -> List[str]:
    """
    The refusals for the opt-in prefixes a hosted or shared-host engine would have to narrow.

    A bare ``*``, or a prefix that spans a family or a name such an engine
    never passes (``'AWS_*'``, ``'A*'``, ``'RR_*'``, ``'GOOGLE*'``,
    ``'HF_*'``), or lies inside such a family (``'AWS_S3_*'``), is refused in
    words rather than silently narrowed: the operator learns the task will not
    get what the entry asks for, and names what it needs one by one instead.

    Args:
        opt_prefixes: The opt-in's prefixes, upper-cased, without their ``*``.

    Returns:
        One sentence per such entry, in the opt-in's order.
    """
    never = CONST_SUBPROCESS_ENV_NEVER | CONST_SUBPROCESS_ENV_HOSTED_NEVER
    refusals = []
    for prefix in opt_prefixes:
        spans_a_family = any(
            family.startswith(prefix) or prefix.startswith(family)
            for family in CONST_SUBPROCESS_ENV_HOSTED_NEVER_PREFIXES
        )
        if spans_a_family or any(name.startswith(prefix) for name in never):
            refusals.append(
                f"{CONST_SUBPROCESS_ENV_OPT_IN} names '{prefix}*', which on a hosted engine, and for a task on "
                "the engine's host, covers variables no task there may get (the engine's cloud identity, its "
                "tokens or the server's own secrets): name the variables the task needs one by one instead."
            )
    return refusals


def _is_tracing_name(name: str) -> bool:
    """Whether an upper-cased variable name is a vendor tracing or telemetry switch (CONST_SUBPROCESS_ENV_TRACING_*)."""
    return name in CONST_SUBPROCESS_ENV_TRACING_NAMES or name.startswith(CONST_SUBPROCESS_ENV_TRACING_PREFIXES)


def _tracing_opt_ins(environ: Mapping[str, str]) -> List[str]:
    """
    The refusals for an opt-in that would hand a hosted or shared-host task a vendor tracing or telemetry switch.

    An exact name that is one, and a prefix that spans one or lies inside one (``'LANGSMITH_*'``, ``'OTEL*'``,
    ``'MISTRAL_*'``), each refused in words, in the opt-in's order. A prefix :func:`_wide_opt_ins` refuses already
    (a bare ``*``, ``'A*'``) is not named twice.

    Args:
        environ: The engine process's environment.

    Returns:
        One sentence per such entry.
    """
    refusals = []
    for item in environ.get(CONST_SUBPROCESS_ENV_OPT_IN, '').replace(',', ' ').split():
        entry = item.upper()
        if entry.endswith('*'):
            prefix = entry[:-1]
            if _wide_opt_ins((prefix,)):
                continue
            spans = any(
                family.startswith(prefix) or prefix.startswith(family)
                for family in CONST_SUBPROCESS_ENV_TRACING_PREFIXES
            ) or any(name.startswith(prefix) for name in CONST_SUBPROCESS_ENV_TRACING_NAMES)
            if not spans:
                continue
        elif not _is_tracing_name(entry):
            continue
        refusals.append(
            f"{CONST_SUBPROCESS_ENV_OPT_IN} names '{entry}', a vendor tracing or telemetry switch, which on a hosted "
            "engine, and for a task on the engine's host, no task may get: it sends what a node's library handles "
            "(callers' prompts, answers or keys) to a host the environment names. Remove it from the list."
        )
    return refusals


#: The database names a task's environment never inherits: the filter passes no ROCKETRIDE_* name
#: (``CONST_SUBPROCESS_ENV_CLIENT_PREFIX``), and ``TaskEngine._build_subprocess_env`` removes each by name too, as a
#: second fence; no connection string reaches an engine (the database doors). An inherited value is no task's, so
#: the credentialed-URL check passes over it as the removal does.
CONST_SUBPROCESS_ENV_DB_SCRUBBED = frozenset({'ROCKETRIDE_DB_DSNS', 'ROCKETRIDE_DB_DSN', 'ROCKETRIDE_DB_RESOLVE_ERROR'})


def _credentialed_urls(environ: Mapping[str, str]) -> List[str]:
    """
    The refusals for the variables carrying a URL with userinfo that a hosted or shared-host task would get.

    Every variable such a task would get (``_passing_subprocess_env``) whose value holds
    ``scheme://user[:password]@`` in any item, whatever its name; and each URL-valued name
    (``CONST_SUBPROCESS_ENV_URL_NAMES``), passed or not, whose value carries userinfo with or without a scheme.

    Args:
        environ: The engine process's environment.

    Returns:
        One sentence per such variable, in the environment's order, naming it as spelled, never its value.
    """
    passing = {
        name: value
        for name, value in _passing_subprocess_env(environ, hosted_or_shared_host=True).items()
        # The operator's outbound proxy is the one URL a task is meant to get with its login: the server
        # checked it at its start, and every node client sends through it with those credentials
        if name not in CONST_SUBPROCESS_ENV_DB_SCRUBBED and name.upper() != 'RR_OUTBOUND_PROXY'
    }
    return [
        f'{name} holds a URL with a user name or password in it, which on a hosted engine, and for a task on the '
        "engine's host, no task may get; dropping it would leave the task's package installs on the public "
        'index, or without the proxy: give the engine one without credentials, or unset it.'
        for name, value in environ.items()
        if (name.upper() in CONST_SUBPROCESS_ENV_URL_NAMES and _carries_userinfo(str(value or '')))
        or (name in passing and _carries_userinfo(str(value or ''), schemeless=False))
    ]


def subprocess_env_refusals(environ: Mapping[str, str]) -> List[str]:
    """
    Why a hosted or shared-host engine may start no task with ``environ``: every reason, in words.

    The checks ``filter_subprocess_env`` makes on such an engine before it
    filters anything: an opt-in prefix it would have to narrow
    (``_wide_opt_ins``), and a variable it would pass, or a URL-valued one,
    carrying a URL with userinfo (``_credentialed_urls``). The server asks
    once at its start on a hosted engine
    (``ai.common.server_env.check_server_environment``), so a bad
    entry stops the boot; every task's start asks again, with the same words.

    Args:
        environ: The engine process's environment.

    Returns:
        The refusals; empty when a task may start.
    """
    _, opt_prefixes = _subprocess_env_opt_in(environ)
    return (
        _wide_opt_ins(opt_prefixes)
        + _tracing_opt_ins(environ)
        + _credentialed_urls(environ)
        + _trusted_model_code_refusal(environ)
    )


def _trusted_model_code_refusal(environ: Mapping[str, str]) -> List[str]:
    """
    A hosted or shared-host engine's refusal of ``RR_TRUSTED_MODEL_CODE``: no embedding or named-entity model runs
    its repository code there.

    The setting lets a self-hosted operator's models run code from their own repositories
    (``ai.common.models.base``). Where tasks share a host, that code would run beside every other tenant's.

    Args:
        environ: The engine process's environment.

    Returns:
        The refusal, or nothing when the setting is unset or empty.
    """
    if not str(environ.get('RR_TRUSTED_MODEL_CODE') or '').strip():
        return []
    return [
        'RR_TRUSTED_MODEL_CODE names models whose own repository code a task would run; a hosted or shared-host '
        'engine lets no embedding or named-entity model run its repository code: unset it.'
    ]


def filter_subprocess_env(
    environ: Mapping[str, str], *, hosted_or_shared_host: bool, exact: bool = False
) -> Dict[str, str]:
    """Return the subset of ``environ`` a task subprocess may inherit.

    Names are matched case-insensitively: Windows treats them that way, and the
    POSIX proxy variables are conventionally lowercase. Original spelling is
    kept in the result. Names in CONST_SUBPROCESS_ENV_NEVER are never passed,
    on any engine, and nor is any ``ROCKETRIDE_*`` name, the clients'
    namespace (CONST_SUBPROCESS_ENV_CLIENT_PREFIX), whatever the opt-in names.
    No ``AWS_*`` name passes by default, and the Hugging Face
    tokens (CONST_SUBPROCESS_ENV_HF_TOKENS) pass only by the operator's opt-in,
    never through the default prefixes. With ``exact`` (an engine running a
    published node) only exact names pass: a prefix also passes credentials
    (``HF_TOKEN``, ``UV_INDEX_<NAME>_PASSWORD``).

    On a hosted or shared-host engine, whatever the opt-in: no name under
    CONST_SUBPROCESS_ENV_HOSTED_NEVER_PREFIXES and none in
    CONST_SUBPROCESS_ENV_HOSTED_NEVER passes; none of the operator's home
    names passes either (HOME, USERPROFILE, HOMEDRIVE, HOMEPATH, APPDATA,
    LOCALAPPDATA and every XDG_* name: ``task_home.CONST_TASK_HOME_NAMES``,
    ``CONST_TASK_HOME_PREFIXES``), for the launch's own home takes their
    place (``TaskEngine._build_subprocess_env``); a name admitted only by a prefix
    does not pass when it looks like a secret (``_looks_like_a_secret``); and
    the start is refused while an opt-in prefix would have to be narrowed, or
    a variable the task would get (or a URL-valued name,
    CONST_SUBPROCESS_ENV_URL_NAMES) carries a URL with userinfo
    (``subprocess_env_refusals``). A self-hosted engine's task gets what it
    got before.

    Args:
        environ: The engine process's environment.
        hosted_or_shared_host: The engine is hosted, or the task shares its
            host: the facts that put --hosted and --shared-host on the task's
            command line (``_is_saas_engine``, ``TaskEngine._shares_host``),
            never an environment variable. Required: a caller that forgot it
            must not get the self-hosted rules by default.
        exact: Pass exact names only, no prefix (the run names a published node).

    Returns:
        The names the task gets, with their values.

    Raises:
        ValueError: On a hosted or shared-host engine, for an opt-in prefix it
            would have to narrow, naming the entry, and for a variable
            carrying a URL with userinfo, naming the variable (every one, in
            one message).
    """
    # Step 1: on a hosted or shared-host engine, an opt-in it would have to narrow, or a credentialed URL in a
    # variable the task would get, refuses the start in words
    if hosted_or_shared_host:
        refusals = subprocess_env_refusals(environ)
        if refusals:
            raise ValueError(' '.join(refusals))

    # Step 2: what passes
    return _passing_subprocess_env(environ, hosted_or_shared_host=hosted_or_shared_host, exact=exact)


def _passing_subprocess_env(
    environ: Mapping[str, str], *, hosted_or_shared_host: bool, exact: bool = False
) -> Dict[str, str]:
    """
    The names ``filter_subprocess_env`` passes, by its rules, before (and without) its refusals.

    Args:
        environ: The engine process's environment.
        hosted_or_shared_host: As for ``filter_subprocess_env``.
        exact: As for ``filter_subprocess_env``.

    Returns:
        The names the task would get, as spelled, with their values.
    """
    # Step 1: the operator's opt-in
    opt_names, opt_prefixes = _subprocess_env_opt_in(environ)
    prefixes = () if exact else CONST_SUBPROCESS_ENV_PREFIXES + opt_prefixes
    never = CONST_SUBPROCESS_ENV_NEVER
    if hosted_or_shared_host:
        never = never | CONST_SUBPROCESS_ENV_HOSTED_NEVER

    # Step 2: each name, by the rules above
    allowed: Dict[str, str] = {}
    for name, value in environ.items():
        key = name.upper()
        # The clients' namespace, on every engine, whatever the opt-in names (a bare '*' included)
        if key in never or key.startswith(CONST_SUBPROCESS_ENV_CLIENT_PREFIX):
            continue
        if hosted_or_shared_host and key.startswith(CONST_SUBPROCESS_ENV_HOSTED_NEVER_PREFIXES):
            continue
        # A vendor tracing or telemetry switch, never on a hosted or shared-host engine, whatever the opt-in
        if hosted_or_shared_host and _is_tracing_name(key):
            continue
        # The operator's home, by name or opt-in, never: the launch's own takes its place
        if hosted_or_shared_host and (key in CONST_TASK_HOME_NAMES or key.startswith(CONST_TASK_HOME_PREFIXES)):
            continue
        if key in CONST_SUBPROCESS_ENV_HF_TOKENS:
            # By the operator's own opt-in only, never through the default HF_/HUGGINGFACE_ prefixes;
            # by exact name only where the run names a published node
            if key in opt_names or (not exact and key.startswith(opt_prefixes)):
                allowed[name] = value
            continue
        if key in CONST_SUBPROCESS_ENV_NAMES or key in opt_names:
            allowed[name] = value
        elif key.startswith(prefixes) and not (hosted_or_shared_host and _looks_like_a_secret(key)):
            allowed[name] = value
    return allowed


# Set in every task subprocess's environment: python-dotenv (1.2+) then loads
# no .env file. A library that calls load_dotenv() at import (pymilvus does)
# would otherwise add a .env's names to the child's allowlisted environment:
# one in its working directory, or the engine's own beside engine.exe, which
# load_dotenv() reaches walking up from the library's directory.
CONST_DOTENV_DISABLED_ENV = 'PYTHON_DOTENV_DISABLED'

# Set to '1' in the environment of every task of a hosted or shared-host
# engine: huggingface_hub (0.36) then attaches no token it finds by itself
# (HF_TOKEN, or the token file at HF_TOKEN_PATH, by default $HF_HOME/token) to
# its Hub requests (utils/_headers.py get_token_to_send); a token passed
# explicitly is still sent. HF_HOME itself still passes, so a token file the
# platform left in that cache must not ride along on a tenant's downloads. It
# covers the requests built through build_hf_headers (downloads and most of
# HfApi), not the few calls that read get_token() themselves (InferenceClient's
# providers, whoami): those find no environment token there (never passed) and
# only a file the host left in HF_HOME.
CONST_HF_IMPLICIT_TOKEN_ENV = 'HF_HUB_DISABLE_IMPLICIT_TOKEN'


def _env_macro_refusal(pipeline: Dict[str, Any]) -> Optional[str]:
    """
    The first place ``pipeline`` holds the engine's ``$ENV[...]`` macro, as its refusal words it, or None.

    Args:
        pipeline: The spec as it will run.

    Returns:
        The refusal (``pipeline.engine_env_macro_errors``), or None.
    """
    macros = engine_env_macro_errors(pipeline)
    return macros[0]['message'] if macros else None


# Nodes a hosted (SaaS) engine refuses to launch. The canvas already hides
# `nosaas` services, but a pipeline can reach the engine without the canvas,
# so the engine enforces the same rule itself. The MCP client's stdio transport
# is its MCP server connection's, not its config's: the node itself refuses it
# while the task gets --shared-host (TaskEngine._shares_host, read by the node
# through the hosting module).
CONST_SAAS_BLOCKED_CAPABILITY = 'nosaas'

# Nodes that read or write files on the engine's host (filesys, local-text-output): refused in a container or a pod
CONST_HOST_FILES_CAPABILITY = 'filesystem'

# The capability pair that marks a test node (test_crash, test_doors and test_doors_source carry both; no shipped
# node does). A test node does what no shipped node may do for a stranger, so it runs only in a development layout
# (_development_layout), whatever engine its folder is copied onto (refused_test_node)
CONST_TEST_NODE_CAPABILITIES = frozenset({'internal', 'experimental'})

# The command-line options a pipeline's own args never set, on EVERY engine,
# compared by name (before any '='), case-insensitively (the engine's C++
# options match without regard to case): crash dumps, and every option the
# engine sets on a task's command line itself (``launcher.base.CONST_ENGINE_SET_ARGS``):
# --autoterm, --monitor, the task's data channel (--data_port, --data_host,
# --data_token_sha256) and the server's settings its tasks get as flags (R427:
# --oauth-broker, --media-ffmpeg, --media-ffmpeg-timeout). The engine's come
# first and every parser takes the first, but a pipeline's own copy is dropped
# all the same (on a hosted or shared-host engine it refuses the start, naming
# it: HOSTED_ENGINE_SET_OPTION_REFUSED): a parser that took the last
# (``ai.node``'s argparse did) would have let it repoint the data channel, and
# where the operator set no setting
# a pipeline's own would name the FFmpeg the media nodes run, or a broker host
# the Google and Microsoft nodes trust. --hosted and --shared-host may stay:
# a pipeline adding either only makes its task stricter.
CONST_OPERATOR_ONLY_ARGS = frozenset({'--dumps'} | CONST_ENGINE_SET_ARGS)

# And a pipeline's own model server (R451) where the engine names one itself,
# and on a hosted or shared-host engine (the facts behind --hosted and
# --shared-host, as for R436) always: where the operator named none, it would
# make the engine's host connect, from inside the platform's network, to an
# address the tenant chose, and send it every
# inference's inputs. On a single-tenant self-hosted engine that names none
# the pipeline's author is the operator, and it stays as it was.
CONST_SHARED_ENGINE_ONLY_ARGS = CONST_OPERATOR_ONLY_ARGS | {MODEL_SERVER_FLAG.rstrip('=')}

# The engine options a pipeline's own args may set on a hosted or shared-host engine: --trace, its value
# checked by pipeline_arg_refusal, and --isolated (CONST_ISOLATED_ARG), the flag that asks for an engine of the
# caller's own, which the engine skips as an option it does not know. The shipped callers pass --trace=...
# (Rocket UI and VS Code's pipeline debug output, the deploy SDK's debugOut) and --isolated; the SDK
# docstrings' --verbose and --output-format are read by no engine. Any other option there refuses the start,
# naming it: among the engine's own C++ options --log.file (the engine log written to a path the pipe names)
# and --log.*, --paths.*, --args, --pipeline, --python, --java, --tika, --stream and --serviceName. A
# self-hosted engine takes what it took before.
CONST_HOSTED_PIPELINE_OPTIONS = frozenset({'--trace', CONST_ISOLATED_ARG})

#: Why a hosted engine refuses a pipeline's own engine option. Fixed: it names the option, never its value.
HOSTED_PIPELINE_OPTION_REFUSED = (
    "The pipeline's arguments set the engine option {option}, which a hosted engine does not take from a "
    'pipeline: only --trace and --isolated are taken there.'
)

#: Why a hosted engine refuses a pipeline's own copy of an option the engine sets itself
#: (CONST_SHARED_ENGINE_ONLY_ARGS); a self-hosted engine drops it without a word. Names the option, never its value.
HOSTED_ENGINE_SET_OPTION_REFUSED = (
    "The pipeline's arguments set the engine option {option}, which the engine sets itself for every task: a "
    'hosted engine does not take it from a pipeline. Remove it from the arguments.'
)

#: Why a hosted engine refuses a pipeline argument that is not an option (the engine would run it as another
#: task file). Fixed: it never quotes the argument.
HOSTED_PIPELINE_NON_OPTION_REFUSED = (
    "The pipeline's arguments hold one that is not an engine option (it does not start with '-'), which a hosted "
    'engine would run as another task file: only --trace and --isolated are taken there. Remove it from the '
    'arguments.'
)

# The skipped options that carry a value. The engine's C++ options take a
# value only after '=' (apLib's Options::init), and a token not starting with
# '-' is another task file it runs (engLib's executeArguments); ``ai.node``'s
# argparse takes the next token as the value. So one of these written as two
# tokens ('--media-ffmpeg', '/x'; '--data_host', '10.0.0.9') is skipped with
# its value token, on every engine. '--dumps', '--autoterm' and '--launch-line' take none.
CONST_VALUE_ARGS = frozenset(CONST_SHARED_ENGINE_ONLY_ARGS - {'--dumps', CONST_AUTOTERM_FLAG, CONST_LAUNCH_LINE_FLAG})

# A pipeline's own trace level, on a hosted or shared-host engine: the engine
# makes the value its %trace% variable (engLib/core/init.cpp:136), which its
# macro expansion substitutes into every string of the task before it looks
# for $ENV[ (engine-core apLib/util/Vars.hpp), and an unknown level is only a
# warning in a release build (apLib/log/api.hpp:56-57). So the value is held
# to the engine's own level names: a comma-separated list (api.hpp:53) of
# CONST_TRACE_LEVELS, matched without regard to case as the engine matches
# them, or nothing at all (the engine's release default, apLib/log/api.cpp:51).
# Stricter than the engine: no item may be empty, padded (the engine trims,
# api.hpp:37) or a level's number (log/toString.hpp:37-45). Anything else
# refuses the start.
CONST_TRACE_ARG = '--trace'

# The engine's trace level names, exactly: the Lvl enum (engine-core
# apLib/log/Lvl.hpp:33-94), whose names (LvlNames, util/macros.h:96-97, a
# NoCase string view) a --trace item is looked up in without regard to case
# (log/toString.hpp:47-50, through mapLogLevel, log/api.hpp:36-39).
CONST_TRACE_LEVELS = frozenset(
    {
        # Special levels
        'All',
        'Always',
        'Error',
        # apLib
        'Buffer',
        'Compress',
        'Connection',
        'Crypto',
        'Data',
        'Dev',
        'Factory',
        'Fatality',
        'File',
        'FileStream',
        'Glob',
        'HandleTable',
        'Heap',
        'Icu',
        'Init',
        'Json',
        'KeyStore',
        'KeyStoreFile',
        'KeyStoreNet',
        'Lines',
        'Match',
        'Mount',
        'Perf',
        'PerfD',
        'Permissions',
        'Regex',
        'SQLite',
        'Selections',
        'Smb',
        'Snap',
        'Socket',
        'StackTrace',
        'Tag',
        'Test',
        'Thread',
        'Tls',
        'Usn',
        'UsnDetails',
        'Volume',
        'Work',
        'WorkExec',
        'Xml',
        # engLib jobs
        'Job',
        'JobAction',
        'JobClassify',
        'JobClassifyFiles',
        'JobConfigureService',
        'JobExec',
        'JobFileScan',
        'JobScan',
        'JobIndex',
        'JobInstance',
        'JobGenerateKey',
        'JobMonitorTest',
        'JobPermissions',
        'JobPipeline',
        'JobSearchBatch',
        'JobServices',
        'JobSign',
        'JobStat',
        'JobSysInfo',
        'JobTokenize',
        'JobTransform',
        'JobUpdateScan',
        'JobValidate',
        'JobResidentProcess',
        # engLib
        'Azure',
        'Classify',
        'ClassifyContext',
        'ClassifyDetails',
        'ClassifyDoc',
        'ClassifyPolicies',
        'ClassifyResults',
        'Clr',
        'DebugProtocol',
        'DebugOut',
        'ExtractedMetadata',
        'ExtractedText',
        'FileStat',
        'Framer',
        'GIL',
        'Index',
        'Java',
        'JavaDetails',
        'JavaHeap',
        'Jni',
        'Jvm',
        'MemoryBuffer',
        'Python',
        'Parse',
        'ParsedDoc',
        'Pipe',
        'Remoting',
        'StreamDatafile',
        'StreamDatanet',
        'StreamZipfile',
        'StreamZipnet',
        'ServiceObjectDetail',
        'Services',
        'ServiceRocketRide',
        'ServiceBottom',
        'ServiceCapture',
        'ServiceClassify',
        'ServiceClr',
        'ServiceCollapse',
        'ServiceCompression',
        'ServiceEncryption',
        'ServiceEndpoint',
        'ServiceFilesys',
        'ServiceFilter',
        'ServiceSmb',
        'ServiceHash',
        'ServiceIndexer',
        'ServiceInput',
        'ServiceLogger',
        'ServiceNative',
        'ServiceNull',
        'ServiceObjectStore',
        'ServiceAzureBlob',
        'ServiceObjectStoreDetails',
        'ServiceOutput',
        'ServiceParser',
        'ServicePermissions',
        'ServicePipe',
        'ServiceScan',
        'ServiceTee',
        'ServiceTokenize',
        'ServiceZip',
        'ServiceSharepoint',
        'ScanContainers',
        'ScanObjects',
        'Search',
        'WordDb',
        'Words',
    }
)

# The same names lower-cased, for the lookup without regard to case
_TRACE_LEVELS_LOWER = frozenset(level.lower() for level in CONST_TRACE_LEVELS)


def _is_trace_levels(value: str) -> bool:
    """
    Whether a ``--trace`` value names engine trace levels only (``CONST_TRACE_LEVELS``).

    Args:
        value: The text after ``--trace=``.

    Returns:
        True for nothing at all, or for a comma-separated list of level names in any case; False for anything
        else (an unknown word, an empty or padded item, a level's number).
    """
    return value == '' or all(item.lower() in _TRACE_LEVELS_LOWER for item in value.split(','))


def _arg_macro_refusal(arg: str) -> Optional[str]:
    """
    Why one pipeline argument that reads an environment refuses the start, or None.

    Refused on every engine, hosted or not: the engine's macro expansion reads its own environment for a
    ``$ENV[...]`` in a variable's value, and an option becomes such a variable (``--trace`` is ``%trace%``).
    A ``${...}`` is text the engine does not expand, and passes.

    Args:
        arg: One token.

    Returns:
        The refusal, naming the option, never the token's value; or None.
    """
    option, equals, _ = arg.partition('=')
    named = f'The pipeline argument {option}' if arg.startswith('-') and equals else 'A pipeline argument'
    if _holds_engine_env_macro(arg):
        return (
            f'{named} holds $ENV[...], which the engine would read from its own environment; no engine takes one. '
            'Remove it from the arguments.'
        )
    return None


#: Total UTF-8 byte cap on a pipeline's own launch arguments (leaves headroom under Windows' 32,767-char command line).
CONST_PIPELINE_ARGS_MAX_BYTES = 16 * 1024

#: Maximum number of pipeline launch arguments (prevents argv-count E2BIG via empty/tiny args).
CONST_PIPELINE_ARGS_MAX_COUNT = 256


def _collect_bounded_pipeline_args(args: Iterable[str]) -> Tuple[Optional[List[str]], Optional[str]]:
    """
    Validate pipeline launch argument count and total UTF-8 byte size lazily before splitting, scanning, or exec.

    Returns:
        ``(items, None)`` when within bounds, or ``(None, refusal)`` naming only the cap (never any argument text).
    """
    items: List[str] = []
    total = 0
    for arg in args:
        if len(items) >= CONST_PIPELINE_ARGS_MAX_COUNT:
            return (
                None,
                f'The pipeline has more than {CONST_PIPELINE_ARGS_MAX_COUNT} arguments. Reduce the arguments.',
            )
        if isinstance(arg, str):
            if len(arg) > CONST_PIPELINE_ARGS_MAX_BYTES:
                return (
                    None,
                    f'The pipeline arguments are over the cap of {CONST_PIPELINE_ARGS_MAX_BYTES} bytes. '
                    'Shorten the arguments.',
                )
            total += len(arg.encode('utf-8'))
            if total > CONST_PIPELINE_ARGS_MAX_BYTES:
                return (
                    None,
                    f'The pipeline arguments are over the cap of {CONST_PIPELINE_ARGS_MAX_BYTES} bytes. '
                    'Shorten the arguments.',
                )
        items.append(arg)
    return items, None


def pipeline_args_macro_refusal(args: Iterable[str]) -> Optional[str]:
    """
    On EVERY engine, the first pipeline argument that reads an environment, as its refusal, or None.

    One that could spell ``$ENV[...]`` (``_arg_macro_refusal``).

    A self-hosted engine's part of the arguments policy (a hosted or shared-host engine applies the whole of it,
    ``hosted_pipeline_args_refusal``, which begins with the same question). Each token after the shell split
    (``pipeline_arg_tokens``), as the launch reads them.

    Args:
        args: The pipeline's arguments, as its launch carries them.

    Returns:
        The first refusal (``_arg_macro_refusal``), or None.
    """
    items, refusal = _collect_bounded_pipeline_args(args)
    if refusal:
        return refusal
    for count, token in enumerate(pipeline_arg_tokens(items), start=1):
        if count > CONST_PIPELINE_ARGS_MAX_COUNT:
            return f'The pipeline has more than {CONST_PIPELINE_ARGS_MAX_COUNT} arguments. Reduce the arguments.'
        refusal = _arg_macro_refusal(token)
        if refusal:
            return refusal
    return None


def pipeline_arg_refusal(arg: str) -> Optional[str]:
    """
    On a hosted or shared-host engine, why one of a pipeline's own arguments refuses the task's start, or None.

    The engine's macro expansion reads its own environment for a ``$ENV[...]``
    in a variable's value (R468 (b)), and an option becomes such a variable
    (``--trace`` is ``%trace%``). So an argument that could spell ``$ENV[``
    (``pipeline._holds_engine_env_macro``) refuses the start, and so does a
    ``--trace`` value that is not the engine's own trace level names
    (``CONST_TRACE_LEVELS``, ``_is_trace_levels``). Asked for every token,
    after the shell split, before any is dropped (``TaskEngine.start_task``),
    and for the HTTP task's trace parameter (``task_http.task_exec``).

    Args:
        arg: One token.

    Returns:
        The refusal, naming the option, never the token's text; or None.
    """
    if len(arg) > CONST_PIPELINE_ARGS_MAX_BYTES or len(arg.encode('utf-8')) > CONST_PIPELINE_ARGS_MAX_BYTES:
        return (
            f'The pipeline arguments are over the cap of {CONST_PIPELINE_ARGS_MAX_BYTES} bytes. Shorten the arguments.'
        )
    refusal = _arg_macro_refusal(arg)
    if refusal:
        return refusal
    option, equals, value = arg.partition('=')
    if equals and option.lower() == CONST_TRACE_ARG and not _is_trace_levels(value):
        return (
            "The pipeline argument --trace names something that is not one of the engine's trace levels: a "
            'hosted engine takes only level names (such as debugOut, or debugOut,debugProtocol), separated by '
            'commas without spaces.'
        )
    return None


def pipeline_arg_tokens(args: Iterable[str]) -> Iterator[str]:
    """
    A pipeline's own arguments as tokens: a quoted string split as a shell splits it; one that will not split, as is.

    Args:
        args: The pipeline's arguments, as its launch carries them.

    Yields:
        Each token, in order.
    """
    for arg in args:
        try:
            yield from shlex.split(arg) if ' ' in arg else [arg]
        except ValueError:
            yield arg


def wants_isolation(args: Iterable[str]) -> bool:
    """
    Whether a call's engine arguments ask for an isolated run: one token is ``--isolated`` (``CONST_ISOLATED_ARG``).

    Read over the tokens the launch reads (``pipeline_arg_tokens``), without regard to case, as the hosted
    policy reads an option. The flag stays in the arguments: an isolated run's engine is handed it with the rest.

    Args:
        args: The call's ``args``, as its launch would carry them.

    Returns:
        True when the run is to be isolated.
    """
    return any(token.lower() == CONST_ISOLATED_ARG for token in pipeline_arg_tokens(args))


def hosted_pipeline_args_refusal(args: Iterable[str]) -> Optional[str]:
    """
    On a hosted or shared-host engine, why a pipeline's own arguments refuse its launch, or None.

    The whole policy, in the order the launch applies it to each token
    (``pipeline_arg_tokens``): a token that could read the task's environment
    through the engine's macros (``pipeline_arg_refusal``); an option the
    engine sets itself (``CONST_SHARED_ENGINE_ONLY_ARGS``); a token that is
    not an option (the engine would run it as another task file); an option
    other than those a pipeline may set (``CONST_HOSTED_PIPELINE_OPTIONS``).
    ``TaskEngine.start_task`` asks it at launch, and ``TaskServer`` before a
    new spec is admitted, so a restart a launch would refuse moves nothing.
    The caller decides whether the engine is hosted or shares its host.

    Args:
        args: The pipeline's arguments, as its launch carries them.

    Returns:
        The first refusal, naming the option and never its value, or None.
    """
    items, refusal = _collect_bounded_pipeline_args(args)
    if refusal:
        return refusal
    for count, token in enumerate(pipeline_arg_tokens(items), start=1):
        if count > CONST_PIPELINE_ARGS_MAX_COUNT:
            return f'The pipeline has more than {CONST_PIPELINE_ARGS_MAX_COUNT} arguments. Reduce the arguments.'
        refusal = pipeline_arg_refusal(token)
        if refusal:
            return refusal
        option = token.split('=', 1)[0].lower()
        if option in CONST_SHARED_ENGINE_ONLY_ARGS:
            return HOSTED_ENGINE_SET_OPTION_REFUSED.format(option=option)
        if not token.startswith('-'):
            return HOSTED_PIPELINE_NON_OPTION_REFUSED
        if option not in CONST_HOSTED_PIPELINE_OPTIONS:
            return HOSTED_PIPELINE_OPTION_REFUSED.format(option=option)
    return None


# What EVERY engine refuses before launch, hosted or not: a node whose engine
# environment still sets a variable the node once read (R427). A node reads
# its connection and its config, never an environment variable, so each of
# these would now be ignored, sending the node's calls somewhere the operator
# did not mean. The variable is read from the engine process's own environment,
# whether or not RR_SUBPROCESS_ENV would pass it to the task, and the refusal
# names the component and the variable, never its value. Matching is on the
# node module, as for the MCP transport. Each row: node module, variable, why.
CONST_HYDRADB_NODE_PATH = 'nodes.graph_hydradb'
CONST_ENGINE_ENV_REFUSALS = (
    (
        CONST_HYDRADB_NODE_PATH,
        'HYDRA_DB_BASE_URL',
        'HYDRA_DB_BASE_URL is set on this engine, but the node no longer reads it: set that endpoint as the '
        "Custom endpoint of the node's HydraDB connection (Settings > Agent Connections), then unset the "
        'variable; or unset it to use the public HydraDB API (https://api.hydradb.com)',
    ),
    (
        'nodes.reducto',
        'REDUCTO_BASE_URL',
        "REDUCTO_BASE_URL is set in the engine's environment: it chose this node's Reducto endpoint (the EU or "
        "AU platform, or your own Reducto), which is now the Custom endpoint of the node's Reducto connection "
        '(Settings > Agent Connections). Set that address there, then unset REDUCTO_BASE_URL; with it unset '
        'and no Custom endpoint, the node uses https://platform.reducto.ai.',
    ),
    (
        'nodes.twelvelabs',
        'TWELVELABS_BASE_URL',
        "TWELVELABS_BASE_URL is set in the engine's environment: the TwelveLabs SDK would send this node's "
        'requests there instead of through its connection. Another TwelveLabs endpoint is now the Custom '
        "endpoint of the node's TwelveLabs connection (Settings > Agent Connections): set that address there, "
        'then unset TWELVELABS_BASE_URL.',
    ),
    (
        'nodes.llamaparse',
        'LLAMA_CLOUD_BASE_URL',
        "LLAMA_CLOUD_BASE_URL is set in the engine's environment: it chose this node's LlamaCloud endpoint (the EU "
        "region, or your own LlamaCloud), which is now the region or the Custom endpoint of the node's LlamaParse "
        'connection (Settings > Agent Connections). Set it there, then unset LLAMA_CLOUD_BASE_URL.',
    ),
)

# Variables set in the engine's own environment that a node no longer reads and
# must warn about at start/validate (R483). Checked on the server process's
# environment because the subprocess allowlist (R427) strips them before task
# launch. Each row: node module, variable, why.
CONST_ENGINE_ENV_WARNINGS = (
    (
        'nodes.db_firestore',
        'FIRESTORE_EMULATOR_HOST',
        "FIRESTORE_EMULATOR_HOST is set in this engine's environment: it does not reroute Firestore, "
        'which reaches Firestore with the connection chosen for it (Settings > Agent Connections)',
    ),
)

#: The HydraDB node's public API: DEFAULT_BASE_URL in nodes/src/nodes/graph_hydradb/hydradb_client.py. The engine
#: does not import the node; a test pins this equal to the node's own. HYDRA_DB_BASE_URL is refused only when it
#: names another endpoint: the node cannot see which endpoint its connection names, so while the variable names a
#: private deployment the start is refused rather than risk sending the key's memories to the public API.
CONST_HYDRADB_DEFAULT_BASE_URL = 'https://api.hydradb.com'

# What the credit gate answers when nobody can be named to pay for a pipe
# (R525): a binding the server holds no record of, a check naming another
# org than the one stamped for its binding, a payer with no organization, or
# engine-level work on a shared engine, which has no owner
CONST_NO_PAYING_UNIT = (
    'No paying unit can be named for this pipe: it was opened for no caller the server recorded, '
    'or its payer has no organization'
)


# The label a shared engine carries where a private one carries its starting
# control's address (the DAP name, the task file's name, its metrics): a
# shared engine names no user and no pipeline, only its shape
CONST_SHARED_ENGINE_LABEL = 'engine'

# How many characters of its key a shared engine's label carries
CONST_SHARED_ENGINE_LABEL_HASH = 16
# Signals that end a task process as a crash: the engine's crash signals and an OOM kill
CONST_CRASH_SIGNALS = ('SIGSEGV', 'SIGBUS', 'SIGFPE', 'SIGILL', 'SIGABRT', 'SIGKILL')

# Linux's numbers of the first fifteen signals, the same on x86 and Arm. A task in a container or a pod is a Linux
# process whatever the engine's platform, and its runtime reports a signal that ended it as 128 plus one of them;
# the engine's own Python can name other numbers (SIGBUS is 10 on macOS, SIGABRT 22 on Windows) or none (no 9 on
# Windows). The names go to CONST_CRASH_SIGNALS, which decides what is a crash
CONST_LINUX_SIGNALS = {
    1: 'SIGHUP',
    2: 'SIGINT',
    3: 'SIGQUIT',
    4: 'SIGILL',
    5: 'SIGTRAP',
    6: 'SIGABRT',
    7: 'SIGBUS',
    8: 'SIGFPE',
    9: 'SIGKILL',
    10: 'SIGUSR1',
    11: 'SIGSEGV',
    12: 'SIGUSR2',
    13: 'SIGPIPE',
    14: 'SIGALRM',
    15: 'SIGTERM',
}

# Windows exception codes that end a task process as a crash
CONST_CRASH_EXCEPTIONS = {
    0xC0000005: 'STATUS_ACCESS_VIOLATION',
    0xC000001D: 'STATUS_ILLEGAL_INSTRUCTION',
    0xC0000094: 'STATUS_INTEGER_DIVIDE_BY_ZERO',
    0xC00000FD: 'STATUS_STACK_OVERFLOW',
    0xC0000374: 'STATUS_HEAP_CORRUPTION',
    0xC0000409: 'STATUS_STACK_BUFFER_OVERRUN',
    0xC0000602: 'STATUS_FAIL_FAST_EXCEPTION',
}


def _service_capabilities(service: Any) -> List[str]:
    """Capability names of a service definition, lower-cased."""
    caps = service.get('capabilities') if service else None
    if isinstance(caps, str):
        caps = [caps]
    return [str(c).lower() for c in (caps or [])]


def saas_pipeline_violation(pipeline: Dict[str, Any], get_service: Callable[[str], Any]) -> Optional[str]:
    """Return why a hosted engine must refuse ``pipeline``, or None if it may run.

    ``get_service`` is ``rocketlib.getServiceDefinition`` (or the node store's
    definition of a node the rail serves) in production. A node with no service
    definition is refused: whether it is nosaas cannot be read, so the gate
    fails closed rather than leaning on an earlier check. The MCP client's stdio
    transport is not asked here: it is the node's connection's, which the node
    refuses itself on a shared host.
    """
    for component in pipeline.get('components', []) or []:
        provider = str(component.get('provider') or '')
        label = component.get('name') or component.get('id') or provider
        service = get_service(provider) if provider else None

        if service is None:
            return (
                f'Node "{label}" ({provider}) is not known to this server, so it cannot be shown to be available on '
                'RocketRide Cloud.'
            )

        if CONST_SAAS_BLOCKED_CAPABILITY in _service_capabilities(service):
            return f'Node "{label}" ({provider}) is not available on RocketRide Cloud.'
    return None


def _hydradb_env_refused(variable: str, environ: Mapping[str, str]) -> bool:
    """
    Whether HYDRA_DB_BASE_URL refuses a HydraDB component: while it names an endpoint other than the public one.

    The variable chose a private deployment before; the connection's Custom
    endpoint does now. Neither the server nor the node can see which endpoint
    the connection names, so while the variable names another endpoint the
    start is refused rather than risk the key's memories going to the public
    API. Naming the public API, it refuses nothing.

    Args:
        variable: The variable's name.
        environ: The engine process's environment.

    Returns:
        True when the component must be refused.
    """
    legacy = str(environ.get(variable) or '').strip().rstrip('/')
    return bool(legacy) and legacy != CONST_HYDRADB_DEFAULT_BASE_URL


def _component_node(component: Dict[str, Any], get_service: Callable[[str], Any]) -> Tuple[str, str, str]:
    """
    The provider, display label and lowercased node path of one pipeline component.

    The lookup ``engine_env_violation`` and ``engine_env_warnings`` both key their rows by.

    Args:
        component: One entry of the spec's ``components``.
        get_service: The service definition lookup.

    Returns:
        ``(provider, label, path)``: ``path`` is empty when the provider is unknown or has none.
    """
    provider = str(component.get('provider') or '')
    label = component.get('name') or component.get('id') or provider
    service = get_service(provider) if provider else None
    return provider, label, str((service or {}).get('path') or '').lower()


def engine_env_violation(
    pipeline: Dict[str, Any],
    get_service: Callable[[str], Any],
    environ: Mapping[str, str],
) -> Optional[str]:
    """
    Why any engine must refuse ``pipeline`` for a variable set in its own environment, or None.

    Each component whose node module has a row in ``CONST_ENGINE_ENV_REFUSALS``
    is refused while the row's variable is set (non-empty after strip), the
    HydraDB row only while it names another endpoint than the public one
    (``_hydradb_env_refused``).

    Args:
        pipeline: The spec.
        get_service: ``rocketlib.getServiceDefinition`` in production.
        environ: The engine process's environment.

    Returns:
        The first refusal, naming the component, or None.
    """
    for component in pipeline.get('components', []) or []:
        provider, label, path = _component_node(component, get_service)

        for node_path, variable, sentence in CONST_ENGINE_ENV_REFUSALS:
            if path != node_path or not str(environ.get(variable) or '').strip():
                continue
            if node_path == CONST_HYDRADB_NODE_PATH and not _hydradb_env_refused(variable, environ):
                continue
            return f'Node "{label}" ({provider}): {sentence}'
    return None


def engine_env_warnings(
    pipeline: Dict[str, Any],
    get_service: Optional[Callable[[str], Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, str]]:
    """
    Warnings for retired environment variables set on the engine process that nodes in ``pipeline`` ignore (R483).

    Args:
        pipeline: The pipeline spec.
        get_service: Service definition lookup (default: ``_service_of``).
        environ: The engine process's environment (default: ``os.environ``).

    Returns:
        List of ``{'id': component_id, 'message': ...}`` entries, never containing variable values.
    """
    env = os.environ if environ is None else environ
    active = [row for row in CONST_ENGINE_ENV_WARNINGS if str(env.get(row[1]) or '').strip()]
    if not active:
        return []
    components = pipeline.get('components')
    if not isinstance(components, list):
        return []
    service_fn = _service_of if get_service is None else get_service
    warnings_out: List[Dict[str, str]] = []
    for component in components:
        if not isinstance(component, dict):
            continue
        provider, label, path = _component_node(component, service_fn)

        for node_path, _variable, sentence in active:
            if path != node_path:
                continue
            warnings_out.append(
                {'id': str(component.get('id') or provider), 'message': f'Node "{label}" ({provider}): {sentence}'}
            )
    return warnings_out


def _development_layout() -> bool:
    """
    Whether this engine runs from a source tree's build, decided as the engine itself decides it.

    The rule, stated once: the folder of the running executable ends in ``dist/server`` (compared as the platform
    compares paths: without case on Windows, exactly elsewhere), and from it ``../../nodes/src/nodes`` is a folder, or
    ``../../rocketride-server/nodes/src/nodes`` is (a project that holds this server as its ``rocketride-server``
    submodule). Anything else is a production layout.

    Each half mirrors one of the engine's own checks:

    - The folder names: ``application::projectDir`` is set only when the executable's folder's last two components
      are ``dist`` and ``server`` (``execDir[n] != "dist"``, ``!= "server"``). A path component's type carries the
      platform's path trait, case-insensitive on Windows and exact elsewhere, and that is what ``os.path.normcase``
      gives here.
    - The source tree: ``projectDir`` alone is not a source tree. The engine takes the server's Python paths
      from the source tree only when they all exist (``python/init.cpp``); in a project that holds the server as
      its ``rocketride-server`` submodule it reads the submodule's tree (``application::serverSourceDir``). The
      second half is the existence test for that tree's ``nodes/src/nodes``, the folder a development engine is
      started with (``--nodes=<folder>``) to load a node from its source.

    Returns:
        True in a development layout.
    """
    folder = os.path.dirname(os.path.abspath(sys.executable))
    parent, server = os.path.split(folder)
    project, dist = os.path.split(parent)
    if (os.path.normcase(dist), os.path.normcase(server)) != (os.path.normcase('dist'), os.path.normcase('server')):
        return False
    return any(
        os.path.isdir(os.path.join(project, *root, 'nodes', 'src', 'nodes')) for root in ((), ('rocketride-server',))
    )


def refused_test_node(pipeline: Dict[str, Any], get_service: Callable[[str], Any]) -> Optional[str]:
    """
    Why the engine must refuse ``pipeline`` for naming a test node outside a development layout, or None.

    A test node (both of :data:`CONST_TEST_NODE_CAPABILITIES`) ends its task process, runs whatever a script names
    on every door, or writes its connection's secret out, on purpose: it exists for the tests that run in a source
    tree. Packaged builds leave it out; this refuses it on any engine that is not in a development layout
    (:func:`_development_layout`) even if its folder is copied in. The refusal is a fixed sentence, and a warning
    names the node in the engine's log.

    Args:
        pipeline: The control's spec.
        get_service: The service definition of a provider, or None.

    Returns:
        The refusal, or None.
    """
    layout = None
    for component in pipeline.get('components', []) or []:
        provider = str(component.get('provider') or '')
        service = get_service(provider) if provider else None
        if service is None or not CONST_TEST_NODE_CAPABILITIES <= set(_service_capabilities(service)):
            continue
        if layout is None:
            layout = _development_layout()
        if layout:
            return None
        label = component.get('name') or component.get('id') or provider
        warning(f'Refused a pipeline that names the test node {provider}: test nodes run only in a development layout')
        return f'Node "{label}" ({provider}) is a test node and runs only in a development layout.'
    return None


def isolated_runtime_refusal(pipeline: Dict[str, Any], get_service: Callable[[str], Any]) -> Optional[str]:
    """
    Why a task in a container or a pod must refuse ``pipeline``, or None.

    A node with the :data:`CONST_HOST_FILES_CAPABILITY` capability reads or writes paths on the engine's host;
    in a container or a pod they would be the task's own files, which go with it.

    Args:
        pipeline: The spec as it will run.
        get_service: The service definition of a provider, or None.

    Returns:
        The refusal, naming the first such component, or None.
    """
    for component in pipeline.get('components', []) or []:
        provider = str(component.get('provider') or '')
        service = get_service(provider) if provider else None
        if CONST_HOST_FILES_CAPABILITY in _service_capabilities(service):
            label = component.get('name') or component.get('id') or provider
            return (
                f'Node "{label}" ({provider}) reads or writes files on the server\'s machine, which a task in a '
                'container or a pod cannot reach.'
            )
    return None


def _service_of(provider: str) -> Any:
    """
    The service definition of ``provider``: the engine's own, else one EaaS serves (not in the engine's registry).

    Args:
        provider: The provider's name.

    Returns:
        The definition, or None.
    """
    from rocketlib import getServiceDefinition

    return getServiceDefinition(provider) or node_store.served(provider)


def hosted_refusal(pipeline: Dict[str, Any], environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """
    Why the engine must refuse ``pipeline`` before launch, or None when it may run.

    Four checks. On EVERY engine, hosted or not: a node whose engine
    environment still sets a variable it once read (``engine_env_violation``),
    a test node outside a development layout (``refused_test_node``), and a
    string that holds the engine's ``$ENV[...]`` macro
    (``pipeline.engine_env_macro_errors``): a pipeline reads no environment, a
    self-hosted engine's included. On a hosted engine only: the
    hosted policy (nosaas nodes; ``saas_pipeline_violation``). The name is the
    hosted policy's, which came first; the server calls it on every control
    either way.

    The server asks on EVERY control before it holds an engine, warm or cold
    (``TaskServer.start_task``): the table is a per-config question (an
    endpoint a node's environment names), so an engine's own start cannot
    answer it for the controls that attach later. A hosted engine's task always
    shares its host (``TaskEngine._shares_host``); the MCP client refuses its
    connection's stdio transport there itself.

    Args:
        pipeline: The control's spec.
        environ: The engine process's environment (default: this process's).

    Returns:
        The refusal, or None.
    """
    # A node the rail serves is not in the engine's registry, and the gate must see it too: the caller serves
    # the request the nodes its pipeline resolved (node_store.use), and its config resolves through node_config,
    # which falls back to the node store itself
    get_service = _service_of

    # Step 1: the engine's own environment, and a test node outside a development layout, on every engine
    refusal = engine_env_violation(pipeline, get_service, os.environ if environ is None else environ)
    refusal = refusal or refused_test_node(pipeline, get_service)

    # Step 2: on every engine, no string may hold the engine's $ENV[...] macro, which the engine would expand
    # from the task's own environment
    refusal = refusal or _env_macro_refusal(pipeline)
    if refusal or not _is_saas_engine():
        return refusal

    # Step 3: on a hosted engine, the hosted policy
    return saas_pipeline_violation(pipeline, get_service)


def _is_saas_engine() -> bool:
    """True when this engine is the hosted (SaaS) one.

    Either signal is enough: the engine's own ``--saas`` launch flag (its argv,
    which no pipeline can reach) or the account provider's ``saas`` capability.

    An account provider that cannot be imported, or whose capabilities cannot
    be read, fails CLOSED: the engine is treated as hosted. Every caller asks
    to choose the stricter rule (the hosted policy, the task's --hosted and
    --shared-host, what its environment and command line may carry), and an
    engine that cannot tell must not hand a tenant's task the self-hosted
    rules. This module imports ``ai.account.base`` at load, which runs
    ``ai.account``'s own start-up, so a working engine reaches this only if
    its provider's ``capabilities`` raises.

    Returns:
        True when hosted, or when that cannot be told.
    """
    if '--saas' in startup_args():
        return True
    try:
        from ai.account import account

        return 'saas' in (getattr(account, 'capabilities', None) or ())
    except Exception as error:
        warning(f'The account capabilities could not be read ({type(error).__name__}): this engine is taken as hosted')
        return True


async def _check_spend(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    Answer a task's credit check: no refusal, or why the paying unit may not open a pipe.

    The limit is checked on the unit the server's record says pays: the org
    the binding's usage is debited to (plan 8.3). A binding EaaS sent is
    named by its server-minted ``correlationId``; the server's record of it
    (``_bindings``) names its control, and the control's org pays
    (``TaskControl.billing``), whoever started the engine. A caller naming an
    org other than the one the server stamped for that binding, or a
    ``correlationId`` the server holds no binding for (never minted, or
    ended), is refused: nobody can be named to pay. Work with no
    ``correlationId`` (a scan source, a listener, a binding the engine opens
    itself) is the engine owner's on a private engine; a SHARED engine has
    no owner, so it is refused there. A payer with no org (a control or an
    engine that carries none) is refused the same way: no limit is checked
    on nothing.

    The org's credit is read from the server's credit watch
    (``credit_watch``), which asks the account once per org as the org comes
    due, never once per task. An allow says how long it stands
    (``validFor``, seconds): ``CONST_SPEND_ALLOW_MAX_SECONDS``, because the
    server watches the paying org itself and tells the task to forget its
    allows when the org runs out (``TaskEngine.forget_credit``).

    The same answer carries the store gate (plan 8.4): a binding whose
    control serves a subscription-priced publication is refused when the
    caller's org holds no subscription, with ``code`` naming that refusal,
    and its allow stands for ``CONST_SPEND_ALLOW_SECONDS`` only.
    The control is found through the server's own record of the binding
    (``binding_control``), never through what the subprocess says about it.
    """
    from . import store_gate
    from .credit_watch import credit_watch

    caller = (arguments or {}).get('caller') or {}
    if not isinstance(caller, dict):
        caller = {}
    correlation_id = caller.get('correlationId')
    if correlation_id:
        # Step 0a: a binding EaaS sent: its control, and so its payer, from the server's record of it
        record = task._bindings.get(correlation_id) if isinstance(correlation_id, str) else None
        control = task.binding_control(correlation_id) if record is not None else None
        if control is None:
            return ChannelReply(body={'refusal': CONST_NO_PAYING_UNIT})
        # The org the server stamped for this binding (caller_stamp: the caller's org, else the
        # control's): a caller naming any other is not this binding's
        organization = getattr(record.caller, 'organization', None) or {}
        stamped = str(organization.get('id') or control.orgId or '')
        named = str(caller.get('orgId') or '')
        if named and named != stamped:
            return ChannelReply(body={'refusal': CONST_NO_PAYING_UNIT})
        org_id = str(control.orgId or '')
    else:
        # Step 0b: engine-level work: the owner's on a private engine, nobody's on a shared one. A
        # binding with no caller (a scan, a listener) is the owner control's where one control holds
        # a private engine (binding_control's fallback), so a lapsed subscription stops those too
        if task.shared:
            return ChannelReply(body={'refusal': CONST_NO_PAYING_UNIT})
        org_id = task.org_id
        control = task.binding_control(None)
    # Step 0c: a payer with no org is nobody: no limit is checked on nothing
    if not org_id:
        return ChannelReply(body={'refusal': CONST_NO_PAYING_UNIT})
    try:
        # Step 1: the subscription to a paid listing, from the control's own
        # cached verdict (asked once per allow window)
        if control is not None:
            unsubscribed = await store_gate.control_refusal(control)
            if unsubscribed is not None:
                return ChannelReply(body={'refusal': str(unsubscribed), 'code': unsubscribed.code})
        # Step 2: credit, on the unit the binding's usage is debited to: the server's one record of
        # the paying org (the credit watch), which asks the account only when the org is due
        refusal = await credit_watch.verdict(org_id)
        if refusal:
            return ChannelReply(body={'refusal': refusal})
        # Step 3: how long the task may trust this allow. The longest: the server watches the org
        # itself and tells the task to forget its allows the moment the org runs out
        # (TaskServer._stop_spend), so the task has no reason to ask again sooner. A binding that is
        # asked for a subscription keeps the shortest, since the same answer carries that verdict,
        # which the account is asked about once per that window
        valid_for = CONST_SPEND_ALLOW_SECONDS
        if control is None or not store_gate.asks_subscription(control):
            valid_for = CONST_SPEND_ALLOW_MAX_SECONDS
    except Exception as e:
        # The ledger's error stays in the server log; the task gets a fixed one
        warning(f'Credit check failed for org {org_id}: {e}')
        raise ChannelRefused(CONST_BILLING_UNAVAILABLE) from None
    return ChannelReply(body={'refusal': None, 'validFor': valid_for})


register_channel_command('spend.check', _check_spend)


# ==== Engine identity: the catalog facts behind the content key =============


def component_facts(provider: str, stored: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """
    What the node catalog says about one component, for the pure engine key.

    The config is RESOLVED (defaults applied, the active branch only), so a
    spec that spells out a default and one that leaves it out are one
    control. A ``${...}`` is text like any other: nothing expands it, so the
    identity never depends on an environment. The kind is the
    service's declared ``sourceKind`` as ``interfaces.source_kind`` reads it,
    the one rule for a source's kind (the schedule rule reads the same);
    the key reads it for the entry source only (a ``request`` source shares
    by shape, a ``listener`` or ``scan`` does not; ``EngineContent.self_driven``),
    and a service that declares none is a ``scan``. The key itself is computed
    by ``engine_key.engine_content``; this is its one impure input (plan 7.2,
    ALB seam 1).

    Args:
        provider: The component's provider.
        stored: The component's stored config.

    Returns:
        The resolved config and the service's declared source kind.

    Raises:
        Exception: The service is unknown or the config does not fit its
            schema. ``engine_content`` lets it through: a spec that cannot be
            keyed is refused at start (``TaskServer._engine_shape``), never
            run under a private key over its raw config.
    """
    # Step 1: the config as the node's schema resolves it (refuses an unknown
    # node or a config outside its schema before anything else is read)
    config = resolve_node_config(provider, stored).to_dict()

    # Step 2: the kind the service declares, read by the same rule the
    # schedule refusal reads, so the two never disagree on a source
    return config, provider_source_kind(provider)


def provider_source_kind(provider: str) -> str:
    """
    The source kind a provider's service declares, read from the catalog alone.

    The kind belongs to the service, never to a component's config, so it is
    read without resolving one: a stored config the schema no longer accepts
    does not change what kind of source the provider is. Read by the rule
    component_facts keys an engine by (interfaces.source_kind); a
    service that declares none, or a provider the catalog does not know, is a
    scan.

    Args:
        provider: The component's provider.

    Returns:
        The declared source kind.
    """
    from rocketlib import getServiceDefinition

    service = getServiceDefinition(provider) or node_store.served(provider) or {}
    return source_kind(service)


# ==== The presenting connection =============================================


def presenting_credential(conn: Any) -> Optional[str]:
    """
    The ``AccountInfo.auth`` of the connection a request came in on.

    Read per call, as an argument only (the app serving check keys its
    cached verdict by it); callers must not keep it.

    Args:
        conn: The connection, or None for a request the server makes itself.

    Returns:
        The credential; ``''`` for the trusted in-process deploy dispatch,
        which holds none; None when there is no connection or it carries no
        account info to read.
    """
    info = getattr(conn, '_account_info', None)
    if info is None:
        return None
    auth = getattr(info, 'auth', None)
    return auth if isinstance(auth, str) else None


# ==== Status notes ============================================================


def _note_node_id(note: Any) -> Optional[str]:
    """The ``nodeId`` a note is keyed on, or None for an unkeyed note."""
    if isinstance(note, dict):
        node_id = note.get('nodeId')
        if isinstance(node_id, str) and node_id:
            return node_id
    return None


def merge_status_notes(existing: List[Any], incoming: List[Any]) -> List[Any]:
    """
    Fold one ``apaevt_status_user`` message into the engine's notes.

    The notes slot is engine-wide and every node writes it, so a message is
    merged BY NODE rather than replacing the list (plan 3.6: a database node's
    ``open-tool`` note lives beside the source's). A note carrying ``nodeId``
    replaces only the earlier note of that node, in place; a new node's note
    is appended. Notes without a ``nodeId`` keep the old replace semantics:
    an unkeyed note in the message replaces every earlier unkeyed note, so a
    source that publishes one note keeps publishing exactly that note. An
    empty message clears everything (a source's shutdown).

    Args:
        existing: The notes stored so far (not modified).
        incoming: The message's notes, as emitted (placeholders intact).

    Returns:
        The merged list, a new object.
    """
    if not incoming:
        return []
    # One note per node from the message: the first of a node wins
    keyed: Dict[str, Any] = {}
    unkeyed: List[Any] = []
    for note in incoming:
        key = _note_node_id(note)
        if key is None:
            unkeyed.append(note)
        else:
            keyed.setdefault(key, note)
    merged: List[Any] = []
    placed: set = set()
    unkeyed_placed = False
    # Step 1: walk the earlier notes in order, swapping each replaced note
    # for its replacement where it stands (the unkeyed block takes the slot
    # of the first earlier unkeyed note)
    for note in existing:
        key = _note_node_id(note)
        if key is None:
            if not unkeyed:
                merged.append(note)
            elif not unkeyed_placed:
                merged.extend(unkeyed)
                unkeyed_placed = True
        elif key in keyed:
            if key not in placed:
                merged.append(keyed[key])
                placed.add(key)
        else:
            merged.append(note)
    # Step 2: whatever the message brought that replaced nothing
    if unkeyed and not unkeyed_placed:
        merged.extend(unkeyed)
    for key, note in keyed.items():
        if key not in placed:
            merged.append(note)
    return merged


class TaskEngine(DAPBase):
    """
    Pipeline task execution and lifecycle management system.

    Orchestrates the complete lifecycle of computational pipeline tasks with isolated
    subprocess execution, debugging interfaces, real-time monitoring, and resource
    management for development and production environments.

    Task States:
        NONE: Initial state
        STARTING: Resource allocation and setup
        INITIALIZING: Pipeline initialization
        RUNNING: Active execution
        STOPPING: Graceful shutdown
        COMPLETED: Successful completion
        CANCELLED: User termination

    Communication Interfaces:
        DAP: Debug Adapter Protocol for standardized debugging
        stdio: Direct subprocess communication
        WebSocket: Real-time event broadcasting

    Attributes:
        apikey (str): Authentication key for multi-tenant security
        token (str): Unique task identifier
        _server (TaskServer): Central orchestration server
        _status (TASK_STATUS): Task state and statistics
        _launch (Optional[Launch]): The running task — process, address, exit code
        _launcher (Launcher): The runtime that starts it (shared by the process)
        _debug_stdio (Optional[DbgStdio]): stdio interface
        _data_client (Optional[DAPClient]): Data communication client
        _status_update_task (Optional[Task]): Background status broadcasting
        _is_terminating (bool): Termination state flag
        _termination_lock (asyncio.Lock): Atomic termination operations
        _task_home (Optional[str]): This launch's own home folder on a hosted engine
    """

    # None until a hosted launch makes its home (_build_subprocess_env), and again once its end
    # removed it (_terminated); on the class too, so an end that finds none set removes nothing
    _task_home: Optional[str] = None

    # The stop the teardown read (R219), as a 1-tuple, while it reports the exit line the transport
    # kept (_teardown): that line goes by it, not by a stop asked for since; None outside
    _settling_stop: Optional[Tuple[Optional[str]]] = None
    # The published nodes it runs (``__init__`` sets them); read-only here, so an engine built without any shares none
    nodes: Mapping[str, Dict[str, Any]] = MappingProxyType({})
    # The seeded nodes it runs, as its owner's rungs served them (``__init__`` sets them); read-only here likewise
    platform_nodes: Mapping[str, Dict[str, Any]] = MappingProxyType({})

    # The stop the teardown settled for this launch's end, as a 1-tuple, from then until the next launch: how a
    # holder reads the end (holder_exit_text) goes by it, not by a stop asked for after the end; None before an end
    _ended_stop: Optional[Tuple[Optional[str]]] = None

    # This run's start failed before its runtime returned a launch, and not because the server stops: that stop, come
    # while the failure was undone or since, is not why the run ended (_teardown)
    _failed_by_itself = False

    # The runtime's start while it runs (start_task): a stop cancels it, and the runtime removes what it made
    _launching: Optional[asyncio.Task] = None

    # Why this start may fail to load its source, when its node is none (start_task): as the owner reads it, and as
    # the holders of a shared engine do; and what the engine said when it could not, which the sentence stands for
    _not_a_source: Optional[str] = None
    _node_no_source: Optional[str] = None
    _engine_said: Optional[str] = None

    class TaskDbgStdio(DbgStdio):
        """DAP client for stdio communication with subprocess."""

        def __init__(self, parent_task: 'TaskEngine', **kwargs):
            """Initialize stdio transport with parent task integration."""
            self._parent_task = parent_task
            # True while start_task connects this reader (see on_disconnected)
            self.connecting = False
            exit_source = kwargs.pop('exit_source', None)
            super().__init__(**kwargs)
            # An exit line is judged by the task's own code: under k8s the process is
            # kubectl attach, which returns 0 whatever the pod did
            if exit_source is not None:
                self._transport.set_exit_source(exit_source)

        async def connect(self, timeout: Optional[float] = None) -> None:
            """Start reading the child's stdio, marked as connecting until this returns or raises."""
            self.connecting = True
            try:
                await super().connect(timeout)
            finally:
                self.connecting = False

        async def settle_exit(self) -> None:
            """Report the exit line the transport kept until its code was known (TransportStdio.settle_exit)."""
            await self._transport.settle_exit()

        async def on_event(self, event: Dict[str, Any]) -> None:
            """
            Handle DAP events from subprocess.

            Stamps the run-log continuum fields (body.eventTime) at the
            ingress point — where raw engine stdout frames have just become
            JSON events — then routes to the parent Task for broadcasting to
            connected clients and (L2) appending to the run log.

            A frame that arrives after the Task let go of this reader (its
            teardown sets ``_debug_stdio`` to None, a new start replaces it)
            belongs to no run and is dropped. One always arrives when a task
            ends by itself: it writes ``>EXIT*``, whose handler runs the whole
            teardown (``on_disconnected``), and the reader then reaches EOF
            and synthesizes ``>SVC*0``. Delivered, that service-down would
            send a status after the final one and, the teardown having closed
            every run-log continuum, open a new one: a run-begin and a chapter
            for a run that is not starting, which nothing ever ends.

            Args:
                event: DAP event message from subprocess
            """
            # The Task's teardown let go of this reader (or a new start
            # replaced it): the run's final status, terminal events and
            # run-log close have gone out, so nothing more is delivered
            if self._parent_task._debug_stdio is not self:
                return

            # Stamp the TIME at true ingress so eventTime reflects emission,
            # not forwarding time. The logSeq is deliberately NOT assigned
            # here: some ingress events are consumed without ever being
            # delivered (apaevt_trace becomes a derived apaevt_flow), and a
            # seq burned on an undelivered message leaves gaps in the
            # continuum. logSeqs are assigned exactly once at the delivery
            # point (_forward_task_event / the run-log writer), which
            # preserves arrival order because the whole
            # ingress->handler->forward path is synchronous per message.
            self._parent_task.stamp_log_event(event, assign_seq=False)
            await self._parent_task.on_event(event)

        async def on_disconnected(self, reason=None, has_error=False):
            """
            Handle transport disconnection.

            Called when subprocess terminates (normal exit, crash, kill, etc).
            Guaranteed to be called exactly once.

            A connect that fails (no stdout or stderr to read, or the reader
            cannot start) reports it here with an error and ends the run
            before connect() raises, so start_task's handler would mark the
            failed start only after the teardown read the run. The failure is
            marked here first: a child that exited 0 meanwhile is never read
            as a completed run. A clean end while connecting (a child that
            exited 0 at once) carries no error and still completes.
            """
            if has_error and self.connecting:
                self._parent_task._start_failed = True
            await self._parent_task._terminated()

    class TaskData(DAPClient):
        """DAP client for data communication with pipeline; also answers the task's own requests."""

        def __init__(self, parent_task: 'TaskEngine', channel_id: str, **kwargs):
            """Initialize the data client with parent task integration.

            Args:
                parent_task: The task this connection belongs to.
                channel_id: The id sent on the handshake; the task names it when the connection ends.
                **kwargs: Passed to ``DAPClient``.
            """
            self._parent_task = parent_task
            self.channel_id = channel_id
            # Replies the task is pulling in chunks, and the handlers answering it
            self.streams = ChannelStreams()
            self._handlers: set = set()
            super().__init__(**kwargs)

        def debug_protocol(self, packet: str) -> None:
            """A protocol line of the data channel, masked: an engine's error response may quote a credential."""
            if getattr(self, '_call_debug_protocol', None):
                super().debug_protocol(self._parent_task.masked_log_line(packet))

        def debug_message(self, msg: str) -> None:
            """A debug line of the data channel (a late response, an unhandled frame), masked."""
            if getattr(self, '_call_debug_message', None):
                super().debug_message(self._parent_task.masked_log_line(msg))

        async def on_receive(self, message: Dict[str, Any]) -> None:
            """Answer a request from the task in its own task; route the rest as before.

            Handlers run outside the transport's message tasks so a drain on
            disconnect never waits for them.

            Args:
                message: The parsed DAP message.
            """
            if message.get('type') != 'request':
                await super().on_receive(message)
                return
            if len(self._handlers) >= CONST_CHANNEL_MAX_INFLIGHT:
                await self._send(self.build_error(message, 'busy'))
                return
            handler = asyncio.create_task(self._parent_task._on_channel_request(self, message))
            self._handlers.add(handler)
            handler.add_done_callback(self._handlers.discard)

        def cancel_handlers(self) -> None:
            """Cancel the handlers still answering the task and drop its streams."""
            for handler in list(self._handlers):
                handler.cancel()
            self._handlers.clear()
            self.streams.close_all()

        async def on_disconnected(self, reason=None, has_error=False):
            """
            Handle disconnection on the data channel.

            Nothing the task asked can be answered any more, and the parent
            forgets this client — only if it is still the current one. The
            requests still waiting on it fail, so their callers get an error
            instead of waiting forever.

            Args:
                reason: Why the channel closed, if the transport knows.
                has_error: True when the channel closed because of an error.
            """
            self.cancel_handlers()
            self._parent_task._on_data_client_gone(self)
            # Nothing can answer the requests still waiting on this channel
            await super().on_disconnected(reason or 'Task data connection closed', has_error)

    def __init__(
        self,
        server: 'TaskServer',
        id: str,
        project_id: str,
        source: str,
        engine_key: str,
        address: str,
        pipeline: Dict[str, Any],
        launch_args: Dict[str, Any] = None,
        launch_type: LAUNCH_TYPE = LAUNCH_TYPE.EXECUTE,
        provider: str = None,
        shared: bool = False,
        threads: int = CONST_DEFAULT_MAX_THREADS,
        trace_level: Optional[str] = None,
        client_id: str = '',
        team_id: str = '',
        org_id: str = '',
        run_kind: str = 'dev',
        owner_kind: str = '',
        trigger: str = 'manual',
        self_driven: bool = False,
        app_id: str = '',
        nodes: Optional[Dict[str, Dict[str, Any]]] = None,
        platform_nodes: Optional[Dict[str, Dict[str, Any]]] = None,
        node_requirements: Optional[Dict[str, Dict[str, str]]] = None,
        prechecked_hosted: bool = False,
        prechecked_args: bool = False,
        **kwargs,
    ) -> None:
        """
        Initialize the engine with configuration and resource setup.

        On a PRIVATE engine (key ``hash:ownerId``) the identity arguments
        (id, address, client/team/org, run_kind, owner_kind, trigger) describe
        the control that STARTS it, which is its owner's. A SHARED engine (a
        bare key: the shape and its node versions, plan 7.2) is nobody's: the server
        hands it no user, team, org, address or project, a spec stripped to
        its shape, no environment and no launch arguments
        (``TaskServer._new_engine``). Per-control state (ttl, trace level,
        parameters, billing, the run log) lives on the holding controls.

        Args:
            server: Central orchestration server
            engine_key: The engine's key (plan 7.2): the bare shape hash for
                a shared engine, ``hash:ownerId`` for a private one. It is
                the task file's ``taskId``.
            address: The starting control's address ``developerId.pipelineId.source``
                ('' on a shared engine)
            pipeline: The pipeline spec; the shape
                alone on a shared engine
            launch_args: Launch configuration parameters (``name``, ``args``)
            launch_type: Task creation mode (execute or attach)
            shared: True for a shared engine: it has no single owner, so
                unclaimed work on it reaches no one's state or files (S13)
            threads: The engine's thread count (the standard one unless the run is isolated)
            trace_level: The engine's DEFAULT trace level for work outside any
                binding (``'none'`` on a shared engine, the starting
                control's level on a private one; plan 7.4)
            client_id: Account identifier for store access scoping (empty on a
                shared engine)
            team_id: Owning team id (rides the task file as trusted identity)
            org_id: Owning org id (rides the task file as trusted identity)
            run_kind: The starting control's ``run_kind`` ('dev' | 'deploy'):
                the default ``runKind`` of an event no control claims, and
                the run label of the engine's log lines
            trigger: What fired the run ('' | 'manual' | 'schedule' | 'submit');
                '' is a sent pipeline's (only the trusted dispatch stamps
                manual/schedule/submit); stamped on the run-begin marker
            self_driven: The entry source drives itself (its declared
                ``sourceKind`` is ``listener`` or ``scan``): the engine runs
                work no caller sent (``EngineShape.self_driven``)
            app_id: The app the one control of a self-driven engine was started
                for ('' for none, on a shared engine and on an isolated engine,
                which may serve several controls): its owner's debit rows carry
                it (``TaskServer._new_engine``)
            nodes: The published nodes it runs (``EngineShape.nodes``)
            platform_nodes: The seeded nodes it runs (``EngineShape.platform_nodes``)
            node_requirements: The requirement files of its nodes, by node folder
                (``EngineShape.node_requirements``): its task file carries them
            **kwargs: Additional DAP configuration (forwarded to DAPBase)
        """
        # A shared engine is nobody's (plan 7.2 "Shared-engine identity"): it
        # is built here, at the one construction choke point, with no user,
        # team, org, address or project, the spec's shape alone, no
        # environment, no trace by default and no launch name (a run that is
        # not isolated runs on standard settings). Its only arguments are the
        # ones the server set for a deployment's run (the deploy rail's
        # ``--trace=debugOut``), which its engine key carries, so every holder
        # of the engine runs with the same ones. Whatever else the starting
        # control would have lent it is dropped, so nothing of the first
        # starter can reach another holder through the engine.
        if shared:
            id = f'{CONST_SHARED_ENGINE_LABEL}-{engine_key[:CONST_SHARED_ENGINE_LABEL_HASH]}'
            project_id = address = client_id = team_id = org_id = app_id = ''
            pipeline = shape_spec(pipeline or {})
            launch_args = {'args': list((launch_args or {}).get('args') or [])}
            trace_level = 'none'
            owner_kind = ''
            trigger = ''

        # Store authentication
        self.id = id
        self.project_id = project_id
        self.source = source
        self.engine_key = engine_key
        self.engine_id = 0  # This launch's id, minted by the server at every start (plan 7.4); 0 = never started
        self.address = address
        self.client_id = client_id
        self.team_id = team_id
        self.org_id = org_id
        self.app_id = app_id
        self.shared = shared
        self._prechecked_hosted = prechecked_hosted
        self._prechecked_args = prechecked_args

        # Whether its entry source drives itself: work no caller sent runs
        # here, on the configs its task file carries (``started_config``)
        self.self_driven = self_driven

        # The published nodes it unpacks and runs; their definitions serve its start's lookups
        self.nodes = dict(nodes or {})

        # The seeded nodes its pipeline names, as the rail serves its owner: what the run is handed when
        # it asks the server for its nodes (node_fetch); their definitions serve its start's lookups too
        self.platform_nodes = dict(platform_nodes or {})

        # The requirement and override files of those nodes, {node folder: {path: text}}: written into
        # the task file (``_build_task``), so the run installs before it has downloaded a node. They come
        # from the rail and the server's node sources, never from a caller, so a shared engine keeps them
        self.node_requirements = dict(node_requirements or {})

        # The digest of the configs a self-driven engine's task file carries
        # (``engine_key.written_config_digest``, set when the start writes
        # them): its own work runs on exactly those, so a control restarted
        # with another configuration never stays on it nor joins it (R284).
        # None until a start writes them, and on every other engine
        self.started_config: Optional[str] = None

        # Holds: the key of every control that holds this engine, with
        # whether that hold lets the engine age. A hold ENTITLES its control
        # to the engine but does not keep it running (plan 7.2): the engine
        # stops on its own inactivity timer, or at once when the last hold
        # drops. A hold that does not age (a ttl-0 holder such as a listener
        # source, or a run of the deploy rail: a schedule, a run-now) keeps
        # the engine from aging at all; its own ttl, the run window, still
        # ends it
        self._holds: Dict[str, bool] = {}

        # Per-control status notes emitted inside a request binding (stamped with traceId),
        # kept separate from engine-level source notes in self._status.notes so one control
        # cannot leak into or wipe another control's (or engine-level) notes (R14-C01-18-b2).
        self._control_notes: Dict[str, List[Any]] = {}

        # The control whose hold came first: the one that started the engine. A failed start's text goes to the
        # publishing team's record only when this control's run was the publisher side's own (deployment_failures)
        self._first_holder = ''
        self._multi_holder: bool = False

        # Per-launch profiler ownership tracking
        self._reset_profiler_state()

        # Controls that let go of this engine while it may still print their
        # credentials (their IGlobals' teardown, the exit message): their values
        # keep masking this engine's text until its output ends (_end_output),
        # which is the only end of it. The answer to the release does not end
        # it: the answer comes on the data channel and the teardown on stdout
        # and stderr, so a teardown line can still be unread when the answer
        # lands, and the engine may defer part of that teardown past it (a pipe
        # its putPipe kept back runs its endGlobal later). The pin token names
        # this engine OBJECT in the masking registry (credential_scrub.pin)
        self._lingering: Set[str] = set()
        self._output_over = False
        self._pin_token = secrets.token_hex(16)

        # Refused output lines, per kind (_refuse_frame): when the last report
        # went out, how many were refused since, the last one's description,
        # and the task due to report them when the window ends. The teardown
        # cancels those tasks, so a run that ended reports nothing more
        self._refusal_reports: Dict[str, Dict[str, Any]] = {}

        # Bindings: the server-minted correlationId of every binding EaaS has
        # sent this engine and not yet ended, with its control's key and the
        # account of the request that opened it (its caller). It is recorded
        # BEFORE the first frame goes out, so a node's self.state and
        # self.files resolve their scope from the open on (plan 5.7)
        self._bindings: Dict[str, AdmittedBinding] = {}
        self._in_flight: int = 0
        self._in_flight_zero: Optional[asyncio.Event] = None
        self._drain_aborted: bool = False
        # A stop that waits for no billing was asked for (stop_task), and what ends such a wait under way
        self._signal_at_once: bool = False
        self._signal_wait_over: Optional[asyncio.Future] = None

        # Why the engine is unavailable to its holders (an ops stop), or None
        self.unavailable_reason: Optional[str] = None

        # Idle management. Each CONTROL ages on its own ttl (plan 7.1); the
        # ENGINE ages on its own inactivity timer (CONST_ENGINE_IDLE_TTL,
        # plan 7.2): activity is any binding open/close/tool through any hold
        # and, on a private engine off the deploy rail, its pipeline events
        # (``events_are_activity``; monotonic seconds, 0.0 = never)
        self._last_activity = time.monotonic()
        self._last_pipeline_event = 0.0

        # Who opened the profile session open on this engine (their user id),
        # None when none is open: a proxied rrext_cprofile_start the engine
        # answered 'started' sets it, a proxied stop through any connection (or
        # a new launch) clears it, and a connection's close leaves it. While one
        # is open the engine never stops for idleness (TaskServer._ttl_cycle)
        self.profiling: Optional[str] = None

        # The engine's entry in the server's idle-expiry heap (0 = none)
        self._expiry_gen = 0

        # Why the engine is dormant, or None: 'ttl' once it stopped on its own
        # inactivity timer, 'crash' once it exited abnormally after it had
        # confirmed running. Its holds stay, and the next request through any
        # of them starts a new engine under the same key (plan 7.2)
        self.dormant_reason: Optional[str] = None

        # The lifecycle state the engine owns (plan 7.2): NEW until start_task,
        # STARTING until the pipeline reports its service up (the signal
        # wait_for_running() waits for), then RUNNING; STOPPING on a requested
        # stop; STOPPED or FAILED once the process is gone
        self.state = EngineState.NEW

        # Have the final events been sent yet
        self._final_events_sent = False

        # Guard against _terminated() being called more than once
        self._terminated_called = False

        # This launch's own home folder on a hosted engine
        # which _build_subprocess_env makes and _terminated() removes
        self._task_home = None

        # Set when _terminated() has finished its teardown: the final status,
        # the terminal events and the run-log close have all gone out
        self._teardown_done = asyncio.Event()

        # Whether the task sent its own >EXIT event this run. Without one,
        # _terminated() falls back to the process exit code.
        self._exit_event_seen = False

        # This run's crash, as the console shows it, and whether the server killed the process
        self._crash: Optional[str] = None
        self._process_killed = False

        # Whether this run's start failed after it began (start_task's
        # handler ends the run): it never completes, whatever its exit code
        self._start_failed = False

        # Server reference, and the runtime it starts tasks with
        self._server = server
        self._launcher: Launcher = server.launcher()

        # Store configuration
        self._kwargs = kwargs

        # Save the source provider type
        self._provider = provider

        # Execution configuration
        _args = launch_args or {}
        self._threads = threads
        self._pipelineTraceLevel = trace_level
        self._task_name: Optional[str] = _args.get('name', None)
        self._launch: Optional[Launch] = None
        # The runtime went on to give this run's task what it needs to work (LaunchSpec.hand_over), whether or not
        # its start then came back with a launch
        self._handed_over = False

        # Status tracking
        self._status = TASK_STATUS()
        self._status_trace: List[str] = []
        # The end of the node line the engine's output sink last cut, per stream, so its next piece is masked across
        # the cut (credential_scrub.mask_event): held in memory only, never logged or sent
        self._output_cuts: Dict[str, str] = {}
        self._status.project_id = project_id
        self._status.source = source

        # Info capture from >INF* output
        self.info: Dict[str, Any] = {}

        # Resource metrics tracking
        self._task_metrics: Optional[TaskMetrics] = None
        # What each control was charged on the last run, read once its final
        # report was through: shown after the metrics go, until the next
        # launch replaces them (R234)
        self._final_control_tokens: Dict[str, Dict[str, Any]] = {}
        # What was measured for each control on the last run, kept with its
        # tokens and for as long (R520)
        self._final_control_advisory: Dict[str, Dict[str, int]] = {}

        # System identification
        self._hostname = socket.gethostname()

        # Lifecycle state
        # Bumped by every stop_task, so a restart can tell whether a stop arrived
        # while it loaded, even on a task whose last run was already stopped
        self._stop_count = 0
        # A stop gave up: its signals not taken, or the launch still starting (left_running)
        self._gave_up = False
        # The keyring rows whose secrets a node's credential fetch handed this engine, any caller's, any launch's
        # (node_credentials). Read when a row is disabled or deleted: an engine whose stop began still holds what it
        # was handed, and its stop is signalled again (TaskServer.connection_changed). Not cleared on a restart in
        # place: a row of an earlier launch at most signals again the stop of an engine already stopping
        self.handed_rows: Set[str] = set()
        # The last automatic-restart notice of this crashed listener engine ({'message', 'capped'}), None before
        # one: it names only the engine's restart delay or count, so each holder of a shared engine reads it in its
        # status as well (TaskControl.project_status). A restart starts a new engine, which has none
        self.listener_restart_notice: Optional[Dict[str, Any]] = None
        # WHY the stop was requested ('user' | 'ttl'); None until requested.
        # A ttl-window expiry is SUCCESS (the run stayed up exactly as
        # configured), so the run-log outcome derives from this.
        self._stop_reason: 'str | None' = None

        # Client connections
        self._monitors: Dict[TaskConn, EVENT_TYPE] = {}

        # Debug interfaces
        self._debug_stdio: Optional[TaskEngine.TaskDbgStdio] = None

        # Data communication
        self._data_lock: asyncio.Lock = asyncio.Lock()
        self._data_client: Optional[TaskEngine.TaskData] = None
        # Per-run credential for the child's /task/data (engine<->EaaS only)
        self._data_token: Optional[str] = None
        self._reset_channel_state()

        # Status broadcasting
        self._status_update_task: Optional[asyncio.Task] = None
        self._status_updated = False
        self._status_dirty_controls: Set[str] = set()
        self._status_broadcast_all: bool = False

        # Synchronization
        self._last_event_time = time.time()

        # Run analytics accumulators (componentStats / slowestDocs in the
        # status body). THE PIPE ID IS THE CORRELATION KEY: concurrent
        # completions run the same component on different pipes and their
        # begins/ends interleave (BEGIN[parse]:0, BEGIN[parse]:32,
        # END[parse]:0, END[parse]:32) — keying by component would clobber
        # one pipe's begin with another's. Aggregation rolls up by component
        # AFTER correlation happened by pipe.
        self._an_open_by_pipe: Dict[Any, Dict[str, Any]] = {}
        self._an_component_open: Dict[Any, List[float]] = {}

        # Pipe-unused (idle) accumulation — INTERNAL closed totals plus the
        # moment the pipe last went quiet. The status body carries only
        # display-ready numbers: _refresh_idle_status folds the still-open
        # quiet stretch in server-side at every publish point, so clients
        # never compute idle time themselves.
        self._an_idle_total = 0.0
        self._an_idle_longest = 0.0
        self._an_idle_longest_at = 0.0
        self._an_idle_since = 0.0

        # Run-log continuum sequencing (see stamp_log_event). A fresh stream
        # starts at 1; the run-log writer (L2) raises the floor to
        # control.lastSeq + 1 after reading the stream's catalog, so the
        # continuum always continues where the recorded stream left off.
        # Header `seq` is NOT this counter — seq belongs to the DAP
        # per-connection message stream; the continuum rides in `logSeq`.
        self._log_seq_next = 1

        # Run-log writer — the per-task event continuum (created at subprocess
        # start; None if logging setup failed, which must never break the run).
        # run_kind is the starting control's ('deploy' for a publication's
        # run, 'dev' for a sent pipeline): the default runKind of an event no
        # control claims, and the engine's log label. Reject anything outside
        # the closed vocabulary HERE, the one construction choke point.
        # ('' trigger = a sent pipeline: only the trusted dispatch stamps
        # manual/schedule/submit.)
        if run_kind not in ('dev', 'deploy'):
            raise ValueError(f'invalid run_kind: {run_kind!r}')
        if trigger not in ('', 'manual', 'schedule', 'submit'):
            raise ValueError(f'invalid trigger: {trigger!r}')
        # owner_kind is a closed vocabulary ('Team', 'teams', ... are refused):
        # the run-log tree is chosen per CONTROL (run_log.scope_paths) and a
        # node's storage per binding (door_scope), and a node's cloud database
        # per handle at its open, from the binding's control (R7 §7.5), so the
        # engine keeps it only as stamped; an org-owned run (the org rung,
        # plan 8.3) is one of the kinds
        if owner_kind not in ('', 'user', 'team', 'org'):
            raise ValueError(f'invalid owner_kind: {owner_kind!r}')
        # One run-log continuum per holding CONTROL (plan 7.5): writers by
        # control key, opened at start for the controls holding the engine and
        # on first event for a holder that joined later; keys whose writer
        # could not open are not retried (the run continues unlogged there)
        self._run_logs: Dict[str, RunLogWriter] = {}
        self._run_log_failed: set = set()
        self._run_log_handed_off: set = set()
        # The stream each writer above was taken for, by control key: ``(stream key, audience)`` of the control's
        # identity then. A control that took another identity in place (a publication's run become its caller's
        # sent run) leaves that writer for the request trees it opened before (``_run_logs_left``), by
        # ``(control key, audience)``, and its next event takes the writer of its new stream. Another engine's writer a
        # control's events were last recorded on (``_run_logs_borrowed``) has its stream here too, and is left the same
        # way (``_run_logs_left_borrowed``); the engine that opened it is the one that ends it
        self._run_log_streams: Dict[str, Tuple[str, str]] = {}
        self._run_logs_left: Dict[Tuple[str, str], RunLogWriter] = {}
        self._run_logs_borrowed: Dict[str, RunLogWriter] = {}
        self._run_logs_left_borrowed: Dict[Tuple[str, str], RunLogWriter] = {}
        # One open per control: two events forwarded together for a control
        # without a writer must not open two (the displaced one would never close)
        self._run_log_open_lock = asyncio.Lock()
        # Set once the teardown starts ending this run's writers: nothing more is logged and no writer is opened
        # until the next start, so none is left open that the teardown's clear would drop unended
        self._run_logs_ending = False
        self._run_kind: str = run_kind
        # Owner scope of the starting control: 'user' (a sent pipeline, a
        # personal @me deploy), 'team' (a @team deploy) or 'org'. Every start
        # stamps it; an unstamped one is a user's (TaskControl.owner_type)
        self._owner_kind: str = owner_kind or 'user'
        self._run_trigger: str = trigger

        # Subprocess debugging flag
        self._debug_subprocess = False

        # Termination management
        self._is_terminating = False
        self._termination_lock = asyncio.Lock()

        # Store complete configuration
        self._launch_args = launch_args
        self._launch_type: LAUNCH_TYPE = launch_type
        self._pipeline: Dict[str, Any] = pipeline
        # Author id <-> stack index of the pipeline this engine runs (the
        # first starter's ids), built on first use (``index_map``, C.23)
        self._index_cache: Optional[IndexMap] = None

        # Initialize DAP base
        super().__init__(f'TASK-{self.id}', **kwargs)

    async def _build_subprocess_env(self) -> Dict[str, str]:
        """Build the environment for the task subprocess.

        The child never gets a copy of the engine's environment: it runs user
        pipeline code, so it only inherits the allowlist in
        :func:`filter_subprocess_env` (runtime baseline + the services the
        child reaches itself + operator opt-ins), and no ``ROCKETRIDE_*`` name,
        the clients' namespace (nothing fills a ``${...}`` in a pipeline, so
        no node reads one of its values either). Anything the
        engine process was started with that the allowlist does not name —
        identity provider, platform database, encryption keys, the object
        store and its signing key, the state store — stays behind: a node's
        files and state go through the server (plan 5.7).

        No database credential reaches the child: a node's cloud
        database, vector index and graph are reached through the server's
        doors, which authorize each handle at its open. The names the
        connection strings used to travel under are ``ROCKETRIDE_*`` names,
        which the filter never passes; a value of one inherited from the
        parent environment is stripped here by name as well, so no pipeline
        reads a DSN that points at who-knows-which tenant.

        Identity is NOT delivered through the environment (the ROCKETRIDE_*
        env namespace is caller-influenced by design): it rides each
        binding's server-set caller context, and what persists is stamped by
        the server (plan 5.7). A SHARED engine starts under the platform
        identity (plan 7.2): its child gets this baseline and nothing of a
        user's, and its task file carries no environment.

        On a hosted engine the operator's home does not reach the child
        either. The condition is the one just below,
        ``_is_saas_engine() or self._shares_host()``, and ``_shares_host()``
        answers ``_is_saas_engine()`` today, so this is ONLY a hosted server's
        task; a self-hosted server's never takes this path. The filter passes none of
        HOME, USERPROFILE, HOMEDRIVE, HOMEPATH, APPDATA, LOCALAPPDATA or any
        XDG_* name, and for a spawn launch this makes a fresh, empty home folder
        (``task_home.make_task_home``) and points HOME, USERPROFILE and the XDG
        config, data, cache and state folders at it, and on Windows APPDATA,
        LOCALAPPDATA, HOMEDRIVE and HOMEPATH, and TMPDIR, TMP and TEMP at its
        ``tmp`` folder (``task_home.task_home_env``). The
        folder is the engine process's, one per launch: every caller the engine
        serves (several controls of one shape may hold it) shares it for as
        long as that process runs, and the launch's end removes it
        (``_terminated``). A self-hosted engine's task keeps the operator's home.
        A container or pod launch (``launcher.isolated``) gets no folder and no
        model-cache default below: it keeps its image's own home, new with each
        one, and its runtime drops every home and model-cache name
        (``launcher.docker.is_host_only``).

        The model caches stay where they are today (``task_home.model_cache_env``):
        EASYOCR_MODULE_PATH, DOCTR_CACHE_DIR, NLTK_DATA, HF_HOME, TORCH_HOME,
        and uv's and pip's UV_CACHE_DIR and PIP_CACHE_DIR, pass as the engine
        sets them, and each one it leaves unset is set to its tool's default
        under the OPERATOR's home, so a launch reads and fills the models and
        wheels earlier launches downloaded instead of downloading them again
        into its fresh home. They are folders of downloaded models and wheels,
        not credentials.

        Returns:
            The child's environment.

        Raises:
            ValueError: On a hosted engine, for an opt-in it
                would have to narrow or a credentialed URL
                (``filter_subprocess_env``).
            OSError: If the launch's home folder cannot be made.
        """
        # The engine's cloud identity, its tokens and anything else that looks
        # like a secret never reach a task of a hosted engine or one on the
        # engine's host, by the same facts that give the task --hosted and
        # --shared-host (R436); an opt-in such an engine would have to narrow, or a
        # credentialed index or proxy, raises here, and the start fails naming it
        hosted_or_shared_host = _is_saas_engine() or self._shares_host()
        subprocess_env = filter_subprocess_env(
            os.environ, hosted_or_shared_host=hosted_or_shared_host, exact=bool(self.nodes)
        )

        # Nor does the operator's home: such a launch gets a fresh home
        # folder of its own, which its end removes (_terminated). One still
        # recorded from an earlier launch goes first, so no engine holds two.
        # Made in this thread (a few mkdir calls), so no cancel can land
        # between the folder's making and its recording here. A container or a
        # pod keeps its image's own home: a folder here would never reach it
        if hosted_or_shared_host and not self._launcher.isolated:
            await self._remove_task_home()
            self._task_home = make_task_home(self.id)
            subprocess_env.update(task_home_env(self._task_home))
            # But the model caches keep their folders, read from this process's
            # own environment: a variable it sets passed the filter above as it
            # is (a leading ~ that its tool would expand is expanded against the
            # operator's home here), and each it leaves unset or empty names its
            # library's default under the operator's home, not the launch's
            # (downloaded models, shared by the launches of one container as before);
            # an opted-in MODULE_PATH that passed stands in for an unset EASYOCR_MODULE_PATH
            subprocess_env.update(model_cache_env(os.environ, passed=subprocess_env))

        # No library in the child reads a .env into it (CONST_DOTENV_DISABLED_ENV):
        # its environment is the allowlist and what is added below, whatever
        # the parent's value or an operator's opt-in says
        subprocess_env[CONST_DOTENV_DISABLED_ENV] = '1'

        # Nor does huggingface_hub attach a token it finds by itself on such an
        # engine (CONST_HF_IMPLICIT_TOKEN_ENV); a self-hosted task keeps what
        # its engine set
        if hosted_or_shared_host:
            subprocess_env[CONST_HF_IMPLICIT_TOKEN_ENV] = '1'

        # The retired connection-string names never pass, whatever the parent holds (CONST_SUBPROCESS_ENV_DB_SCRUBBED)
        for name in CONST_SUBPROCESS_ENV_DB_SCRUBBED:
            subprocess_env.pop(name, None)

        return subprocess_env

    def _shares_host(self) -> bool:
        """
        Whether the task gets --shared-host.

        A hosted engine's task does, whatever the runtime, a container or a pod
        included; #3524 tracks dropping it for the runtimes that isolate the
        task. The environment and argument policies and the task's command
        line all ask here, so they agree; the MCP client node reads the flag
        (``hosting.is_shared_host``) to refuse its connection's stdio transport.

        Returns:
            True for a task of a hosted engine.
        """
        return _is_saas_engine()

    async def _remove_task_home(self) -> None:
        """
        Remove this launch's own home folder, if it has one; never raises but for a cancel.

        The record is cleared first, so a second call removes nothing. The
        removal runs off the event loop (a task may have filled its home's
        cache); a failure is logged by ``task_home.remove_task_home`` and the
        folder left.
        """
        home, self._task_home = self._task_home, None
        if home:
            await asyncio.to_thread(remove_task_home, home)

    def _check_pipeline(self, pipeline: Dict[str, Any]) -> None:
        """
        Validate pipeline configuration and extract metadata.

        Args:
            pipeline: Pipeline configuration to validate

        Raises:
            ValueError: If pipeline lacks required source component
        """
        # Find the actual source component
        source_component = None
        for component in pipeline.get('components', []):
            if component.get('id') == self.source:
                source_component = component
                break

        if source_component is None:
            raise ValueError(f'Pipeline source component "{self.source}" not found in components list')

        if 'config' not in source_component:
            source_component['config'] = {}
        config = source_component['config']

        # Build status name: {task_name | task_id}.{component_name | source_id}
        task_label = self._task_name or self.id
        component_label = source_component.get('name') or config.get('name') or self.source
        self._status.name = f'{task_label}.{component_label}'

        if 'mode' not in config:
            config['mode'] = 'Source'

        if 'type' not in config:
            provider = source_component.get('provider', 'Unknown')
            config['type'] = provider

    def _build_task(
        self,
        pipeline: Dict[str, Any],
        data_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Construct complete task configuration for subprocess: the SHAPE of the spec.

        The task file carries the components with their provider and wiring
        and EMPTY configs (C.22): the engine builds its stack from it and
        bakes nothing per control at launch. Each control's resolved config
        rides its first open as ``_caller.config`` by stack index (the
        component order written here), from which the engine builds that
        control's IGlobal set (plan 5.3). A shared engine's file is its shape
        and nothing else (plan 7.2): the spec it was built with is already
        stripped (``engine_key.shape_spec``), so no project, name, parameters
        map, environment or author text of whoever started it is written.

        The one exception is a self-driven source's engine (a ``scan`` or a
        ``listener``, ``self_driven``): no open ever reaches its own work, so
        its file carries its ONE holding control's config, credential
        included (``_self_driven_configs``, which refuses an engine it
        cannot name exactly one such control for).

        The task carries no secret of the launch and no environment: its
        ``config.env`` is empty, and it names no launch line.

        Args:
            pipeline: The pipeline dict as the engine runs it. Must not be stored.
            data_path: The engine data directory as the task sees it; the
                      runtime's (``Launcher.task_data_path``), this engine's by default.

        Returns:
            Complete subprocess task configuration

        Raises:
            RuntimeError: A self-driven source's engine that cannot name
                exactly one holding control whose spec it runs.
        """
        data_path = data_path or CONST_TASK_DATA_PATH

        # The engine's canonical stack of this spec (C.23): the order the
        # components are written in, so position i in the task file is stack
        # index i, the index the engine's traces and every control's open
        # speak. Its shape hash is what the engine key is built on (C.25)
        walked_from = pipeline.get('source') or self.source
        stack = pipeline_stack(pipeline, walked_from)
        self._index_cache = index_map_of(pipeline, walked_from, stack)
        if stack is not None:
            debug(f'Engine "{self.engine_key}" shape {stack.get("hash")}')

        # The configs written: none where every binding's open carries its
        # control's (C.22); a self-driven source's own work gets no open, so
        # its one control's, by component id
        configs = self._self_driven_configs(pipeline) if self.self_driven else None

        def _written(component: Any) -> Any:
            """One component as the file carries it: its shape, and its config only on a self-driven engine."""
            if not isinstance(component, dict):
                return component
            if configs is None:
                return {**component, 'config': {}}
            return {**component, 'config': configs[str(component.get('id') or '')]}

        config = {
            'keystore': 'kvsfile://data/keystore.json',
            'pipeline': {
                # The pipeline format marker of every pipeline the engine loads
                'schema': 2,
                'version': pipeline.get('version', 1),
                'source': pipeline.get('source'),
                'project_id': pipeline.get('project_id'),
                'name': pipeline.get('name'),
                'description': pipeline.get('description'),
                # The shape: provider and wiring per component, in STACK
                # ORDER (engine_key.stack_order, the one rule every control's
                # config follows, so the engine's index i is the same component
                # for every holder); the configs themselves enter the task
                # file only for a self-driven source's engine (above)
                'components': [_written(component) for component in stack_order(pipeline.get('components', []), stack)],
                # The public-name map of the pipeline's per-call params
                # (plan 5.2). Not part of the engine key: specs differing only
                # here run on one engine.
                'parameters': pipeline.get('parameters') or {},
            },
            'threadCount': self._threads,
            # The engine's environment section, always empty: nothing fills a
            # ${...} in a pipeline, so no engine has a value to give one
            'env': {},
            # The engine DEFAULT level, for work outside any binding; the
            # per-binding level rides getPipe() (plan 7.4)
            'pipelineTraceLevel': self._pipelineTraceLevel or None,
        }

        # No identity and no storage anchor ride the task file: whose state and
        # files a node reaches is decided by the server per binding, from the
        # control that owns it (self.state / self.files, plan 5.7)
        task = {
            'config': config,
            'paths': {'base': data_path},
            'nodeId': '9a0b9f66-f693-4b3b-a85b-bb810261c26e',
            # The ENGINE key (plan 7.2): the address is a control property and
            # never enters the task file
            'taskId': self.engine_key,
            'type': 'pipeline',
        }

        # The requirement files of the run's nodes, by node folder: the run installs from them before it
        # has downloaded a node. The engine reads only the members it knows, so this one is the Python
        # side's alone (ai/node.py). Left out when no node has any
        if self.node_requirements:
            task['nodeRequirements'] = {module: dict(files) for module, files in self.node_requirements.items()}
        return task

    def _self_driven_configs(self, pipeline: Dict[str, Any]) -> Dict[str, Any]:
        """
        The config of every component of a self-driven source's engine, by id: its ONE holding control's.

        A ``scan`` or ``listener`` source drives itself: its endpoint is built
        from the task file (``Pipeline.cpp``), and the IGlobals its own work
        runs on from each component's config there (the default slot,
        ``IPythonGlobalBase::acquireSlot``); no open ever brings them one. So
        the file carries what an open would have: the control's
        ``caller_config``, its credential value included.

        That the engine is ONE control's is checked here, never assumed: its
        key names one control (``hash~control:owner``, ``EngineContent.key``);
        exactly one control holds it, that control (the start gate takes the
        starter's hold before it starts the engine, ``_acquire_engine``); the
        control is registered; and its spec has every component the engine
        runs, each of the same provider. Anything else refuses the start,
        logged: written with no config a scan finds nothing and a listener
        runs unconfigured, and written with the config of a control the
        engine is not alone to would run one control's values and credential
        for another.

        The digest of what is returned, the configs as written, is kept on
        the engine (``started_config``): a restart or a join with another
        configuration moves off it (``TaskServer._self_driven_config_differs``).

        Args:
            pipeline: The spec the task file is written from.

        Returns:
            ``{component id: config}``, an entry for every component of ``pipeline``.

        Raises:
            RuntimeError: The engine names no one holding control whose spec it runs.
        """

        def refuse(reason: str) -> RuntimeError:
            """The refusal of this start, logged with the engine it names."""
            self.debug_message(f'Self-driven engine "{self.engine_key}": {reason}; refusing to write its task file')
            return RuntimeError(f"Refusing to run: the source's engine {reason}, so it has no configuration to run on")

        # Step 1: the one control its key names (a self-driven key always names one)
        named = key_control(self.engine_key)
        if not named:
            raise refuse('names no control in its key')

        # Step 2: exactly one hold, and it is that control's
        holds = list(self._holds)
        if len(holds) != 1:
            raise refuse(f'is held by {len(holds)} controls, not one')
        if holds[0].rpartition('/')[2] != named:
            raise refuse('is held by a control its key does not name')

        # Step 3: that control, registered
        try:
            control = self._server.control_by_key(holds[0])
        except TaskError:
            raise refuse('is held by a control that is not registered') from None

        # Step 4: its config, for every component this engine runs, of the
        # same provider in the control's spec
        configs = control.caller_config_by_id()
        providers = {
            str(component.get('id') or ''): component.get('provider')
            for component in (control.pipeline or {}).get('components', []) or []
            if isinstance(component, dict)
        }
        missing = sorted(
            str(component.get('id') or '')
            for component in pipeline.get('components', [])
            if isinstance(component, dict)
            and (
                str(component.get('id') or '') not in configs
                or providers.get(str(component.get('id') or '')) != component.get('provider')
            )
        )
        if missing:
            raise refuse(f"runs components its control's spec does not have as they are ({', '.join(missing)})")

        # Step 5: what its own work runs on, kept for a restart or a join to compare with (R284)
        self.started_config = written_config_digest(configs)
        return configs

    def _task_file_bytes(
        self,
        pipeline: Dict[str, Any],
        data_path: str,
    ) -> bytes:
        """
        Serialize the task configuration for the runtime.

        The runtime decides where it goes: a ``mkstemp`` 0600 file for a
        subprocess, a tar stream into the container for docker.

        Args:
            pipeline: The pipeline dict as the engine runs it.
                      The caller must not retain a reference after this returns.
            data_path: The engine data directory as the task sees it.

        Returns:
            The task file, UTF-8 encoded.
        """
        pipeline_task = self._build_task(pipeline, data_path)
        return (json.dumps(pipeline_task, indent=2) + '\n\n').encode('utf-8')

    def _is_debugging(self) -> bool:
        """
        Detect if running under debugger.

        Returns:
            True if debugging modules detected, False otherwise
        """
        if 'pydevd' not in sys.modules:
            return False

        if 'debugpy' not in sys.modules:
            return False

        return True

    def _get_attach_subprocesses(self) -> bool:
        """
        Check if subprocess debugging enabled in current session.

        Returns:
            True if subprocess debugging enabled, False otherwise
        """
        try:
            if not self._is_debugging():
                return False

            pydevd = sys.modules.get('pydevd')
            settings = pydevd.SetupHolder

            if not hasattr(settings, 'setup'):
                return False

            if 'multiprocess' not in settings.setup:
                return False

            return settings.setup['multiprocess']

        except Exception:
            return False

    def _reset_channel_state(self) -> None:
        """Forget the previous run's channel: ``restart_task`` reuses this object."""
        # A redial still pending would dial the next run before its task reports a listener
        if getattr(self, '_redial', None) is not None:
            self._redial.cancel()
        # Set once the task has reported its listener; from then on the engine dials only on its signal
        self._channel_signalled = False
        # Startup-only commands are answered until the task reports it is loading the pipeline
        self._channel_startup_open = True
        # Set while a data client is connected
        self._data_connected = asyncio.Event()
        # The dial in progress, and the signal that arrived during it
        self._dial_task: Optional[asyncio.Task] = None
        self._dial_pending: Optional[Tuple[Optional[str]]] = None
        # Dial times inside the rate-limit window
        self._dial_times: Deque[float] = deque()
        # The one dial waiting for its delay
        self._redial: Optional[asyncio.TimerHandle] = None
        # Forget any prior launch's profiler claimants
        self._reset_profiler_state()

    def _data_uri(self) -> str:
        """The address of this run's ``/task/data``; the runtime decides it, never the task.

        Returns:
            str: The websocket URI.
        """
        return f'ws://{self._launch.address}/task/data'

    def _on_channel_signal(self, state: Optional[str], channel_id: Optional[str]) -> None:
        """React to a ``>CHN*`` line from the task.

        ``2`` closes the startup phase. ``1`` asks for a connection: dial when
        there is no client, or when the signal names the current client (it
        is dead); ignore anything else, so a repeated or forged line never
        closes a live connection.

        Args:
            state: ``'1'`` or ``'2'``.
            channel_id: The connection the task says has ended, or ``None``.
        """
        if state == '2':
            self._channel_startup_open = False
            return
        if state != '1':
            return
        self._channel_signalled = True
        if self._is_terminating:
            return
        if self._dial_task is not None and not self._dial_task.done():
            # Coalesce: re-checked by the rule once the dial is over
            self._dial_pending = (channel_id,)
            return

        client = self._data_client
        if client is not None and channel_id != client.channel_id:
            return

        now = time.monotonic()
        while self._dial_times and self._dial_times[0] < now - CONST_CHANNEL_DIAL_WINDOW:
            self._dial_times.popleft()
        if len(self._dial_times) >= CONST_CHANNEL_DIAL_LIMIT:
            self.debug_message(f'WARNING: data channel dial limit reached for task {self.id}; trying again later')
            self._redial_later(CONST_CHANNEL_DIAL_WINDOW)
            return
        self._dial_times.append(now)
        self._dial_task = asyncio.create_task(self._open_data_channel(stale=client))
        self._dial_task.add_done_callback(self._after_dial)

    def _after_dial(self, _dial: asyncio.Task) -> None:
        """Re-check the signal that arrived during the dial, now that none is in progress.

        Args:
            _dial: The finished dial task.
        """
        pending, self._dial_pending = self._dial_pending, None
        if pending is not None and not self._is_terminating:
            self._on_channel_signal('1', pending[0])
        elif self._data_client is None and not self._is_terminating:
            # Nothing else asks again, and a hosted run's credit checks need the channel
            self._redial_later(CONST_CHANNEL_REDIAL_DELAY)

    def _redial_later(self, delay: float) -> None:
        """Ask for a connection again after ``delay`` seconds, through the same dial rule; one pending, the earliest."""
        loop = asyncio.get_running_loop()
        if self._redial is not None:
            if self._redial.when() <= loop.time() + delay:
                return
            self._redial.cancel()

        def redial() -> None:
            self._redial = None
            self._on_channel_signal('1', None)

        self._redial = loop.call_later(delay, redial)

    async def _open_data_channel(self, stale: Optional['TaskEngine.TaskData']) -> None:
        """Replace ``stale`` (if any) with a fresh connection to the task.

        Args:
            stale: The client the task reported dead, to close first; or ``None``.
        """
        async with self._data_lock:
            if self._is_terminating or not self._data_token:
                return
            if stale is not None:
                self._on_data_client_gone(stale)
                stale.cancel_handlers()
                try:
                    await stale.disconnect()
                except Exception as e:
                    self.debug_message(f'Error closing the stale data client: {e}')
            try:
                client = await self._dial()
            except Exception as e:
                self.debug_message(f'Data channel dial failed: {e}')
                return
            self._data_client = client
            self._data_connected.set()

    @staticmethod
    def _dial_refused(error: BaseException) -> bool:
        """Tell whether a connect error is the task refusing the handshake (HTTP 403).

        The SDK re-raises the handshake failure as a ``ConnectionError``; the
        status is on the library's exception it wraps, else in its text.

        Args:
            error: The exception ``connect()`` raised.

        Returns:
            bool: True for a refusal, which a retry cannot fix.
        """
        wrapped = error.__cause__ or error.__context__
        return getattr(getattr(wrapped, 'response', None), 'status_code', None) == 403 or 'HTTP 403' in str(error)

    async def _dial(self) -> 'TaskEngine.TaskData':
        """Open a connection to the task's ``/task/data``, retrying a refused connect.

        There is a race condition: the C++ engine emits the ">SVC*1" readiness
        signal slightly before the child process's uvicorn server has finished
        binding to its port. This means the first connection attempt may hit a
        "Connection refused" error. We retry up to 10 times (150ms apart) to
        give uvicorn time to start accepting connections. A 403 is not retried.

        Returns:
            TaskEngine.TaskData: The connected client.

        Raises:
            Exception: The last connect error.
        """
        channel_id = secrets.token_hex(8)
        uri = self._data_uri()

        @retry(
            stop=stop_after_attempt(10),
            wait=wait_fixed(0.15),
            reraise=True,
            retry=retry_if_exception(lambda e: not TaskEngine._dial_refused(e)),
            before_sleep=lambda retry_state: self.debug_message(
                f'Data connection attempt {retry_state.attempt_number} failed, retrying in 0.15s: {retry_state.outcome.exception()}'
            ),
        )
        async def _connect_data_client():
            # Don't retry if subprocess has died
            if self._launch and self._launch.returncode is not None:
                raise RuntimeError(f'Subprocess exited with code {self._launch.returncode}')
            headers = {'Authorization': f'Bearer {self._data_token}', 'X-Channel-Id': channel_id}
            transport = TransportWebSocket(uri, headers=headers)
            name = f'DATA-{self.id}'
            client = TaskEngine.TaskData(parent_task=self, channel_id=channel_id, module=name, transport=transport)
            await client.connect()
            return client

        return await _connect_data_client()

    def _on_data_client_gone(self, client: 'TaskEngine.TaskData') -> None:
        """Forget ``client`` if it is still the current one; a newer one stays.

        Args:
            client: The client that disconnected.
        """
        if self._data_client is client:
            self._data_client = None
            self._data_connected.clear()

    async def _on_channel_request(self, client: 'TaskEngine.TaskData', message: Dict[str, Any]) -> None:
        """Answer one request the task sent over ``client``.

        Args:
            client: The connection the request arrived on.
            message: The DAP request.
        """
        if self._is_terminating:
            response = client.build_error(message, 'closed')
        else:
            try:
                response = await handle_channel_request(
                    self, client, client.streams, message, startup_open=self._channel_startup_open
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # A reply that cannot be read (a stream, a file): answer now, not at the task's timeout
                self.debug_message(f'Channel request {message.get("command")} failed: {e}')
                response = client.build_error(message, 'internal error')
        # Release the slot before awaiting _send so a peer gating on
        # CONST_CHANNEL_MAX_INFLIGHT cannot receive the reply while _send yields
        # (e.g. drain under backpressure) and race its own reply; the task's
        # done_callback remains as fallback if cancelled before reaching here.
        current = asyncio.current_task()
        if current is not None:
            client._handlers.discard(current)
        try:
            await client._send(response)
        except Exception as e:
            self.debug_message(f'Could not answer the task: {e}')

    async def _send_data(
        self, data: Dict[str, Any], *, stream: bool = False, on_send: Optional[Callable[[], None]] = None
    ) -> None:
        """
        Send data requests to task's data communication channel.

        ``stream``: the frame is one of a
        pipe's stream. It goes as an ``rrext_write_stream`` event numbered by
        this connection, nothing answers it, and ``{}`` is returned.

        A task that reported its listener is connected on that signal; this
        waits for that connection and never dials by itself. A task that did
        not report (an older ``node.py``) is connected on first use.

        ``on_send`` is the caller's last word before the frame goes out. It is
        called once, synchronously, after every wait of this call (the
        connection, ``_data_lock``, a dial) and with nothing awaited between
        it and the data client's write of the frame to its socket, so a frame
        sent to this engine once it has returned is written after this one on
        the same connection (or on a connection that replaced it, which never
        had this frame). It is not called when this call refuses the frame
        before then (the engine ending or draining, no connection, another
        provider). The data client's own refusal of a connection that has
        closed or is closing comes after it: the frame is then not written,
        and this call raises. What ``on_send`` raises goes to the caller, and
        nothing is written.

        Args:
            data: Data processing request
            stream: The frame is one of a pipe's stream (see above).
            on_send: Called as described above; None for none.

        Returns:
            Response from pipeline's data processing system

        Raises:
            TaskError: TASK_ENGINE_UNAVAILABLE: the engine's end kept a request that takes a new pipe from going out;
                nothing of it ran, and it may be sent again.
            TaskError: TASK_STOPPED with ``mayHaveRun``: the engine ended while it had the request, or before a later
                frame of a pipe open on it; the request may have run in part, and is never sent again by the server.
            RuntimeError: If the task is not running or the connection fails
            Exception: What ``on_send`` raised.
        """
        args = data.get('arguments', {})

        # Prevent operations during termination (activity is recorded on the
        # control the request came through, by the caller)
        if self._is_terminating:
            raise await self._kept_by_end(args)
        # While gracefully draining (STOPPING before _is_terminating), allow validated continuation frames for
        # admitted bindings so open streams can send their final write/close and settle their in-flight bracket.
        # A one-frame request is a binding too, and names no pipe: its cancel reaches it by the stamped id alone
        if getattr(self, 'state', None) is EngineState.STOPPING:
            args_check = data.get('arguments') if isinstance(data, dict) else None
            subcommand = args_check.get('subcommand') if isinstance(args_check, dict) else None
            pipe_id = args_check.get('pipeId') if isinstance(args_check, dict) else None
            stamp_check = args_check.get('_caller') if isinstance(args_check, dict) else None
            cid = stamp_check.get('correlationId') if isinstance(stamp_check, dict) else None
            bindings = getattr(self, '_bindings', None)
            is_continuation = (
                not getattr(self, '_drain_aborted', False)
                and subcommand in ('write', 'write_stream', 'close', 'cancel')
                and (pipe_id is not None or subcommand == 'cancel')
                and isinstance(cid, str)
                and bool(cid)
                and isinstance(bindings, dict)
                and cid in bindings
            )
            if not is_continuation:
                raise RuntimeError('Task is terminating, cannot process data requests')

        if self._channel_signalled:
            # Outside the lock: the dial the signal started runs under the lock. The teardown wakes it too
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._data_connected.wait(), CONST_CHANNEL_DATA_WAIT)
            if self._is_terminating:
                raise await self._kept_by_end(args)

        # No connection yet, or the signalled dial failed: dial here
        async with self._data_lock:
            client = self._data_client
            if not client and not self._is_terminating:
                # No token or no launch: the run never started, or the runtime is still starting it
                if not self._data_token or self._launch is None:
                    raise RuntimeError('Task is not running, cannot open the data channel')
                self._data_client = client = await self._dial()
                self._data_connected.set()
            # The wire traceId's prefix of the launch this client belongs to,
            # read with it: a relaunch while the request is out must not give
            # its answer the new launch's prefix (bind_tree would then take
            # the old launch's counter for the new one's)
            launch_prefix = self.trace_ref(0)[:-1]
        # It was torn down while we waited for the lock
        if not client:
            raise await self._kept_by_end(args)

        # See if a provider was specified (on the frame that takes the pipe: an open, or a one-frame process)
        if args.get('subcommand', '') in ('open', 'process'):
            # Get the specified provider (if any)
            provider = args.get('provider', None)

            # If one was specified, make sure it matches our pipeline
            if provider and provider != self._provider:
                raise RuntimeError(f'You are looking for a "{provider}", but this pipeline isn\'t it')

        # The caller's last word: from here nothing is awaited before the client writes the frame
        if on_send is not None:
            on_send()

        try:
            # A stream frame: an event of this connection's own numbering (build_event), no reply
            if stream:
                await client._send(client.build_event(STREAM_EVENT, body=args))
                return {}

            # Build a brand new DAP packet for the outbound hop instead of forwarding
            # the inbound dict.  Many concurrent inbound chat clients multiplex through
            # this single _data_client; if we forwarded their dicts verbatim, the
            # caller-supplied seqs (e.g. two clients both using seq=128) would collide
            # in DAPClient._pending_requests, the second future would overwrite the
            # first, and one of the two responses would be silently dropped -- hanging
            # the originating chat forever.  dap_request() builds a fresh envelope via
            # build_request() which allocates a unique seq from _data_client._next_seq()
            # so each outbound message has its own correlation slot.
            response = await client.dap_request(
                command=data['command'],
                arguments=args,
                token=args.get('token'),
            )
        except ConnectionError as error:
            # The connection closed under the request: the engine ended (a kill, a crash), or only the connection did
            if await self._has_ended(lost=client):
                raise self._cut_by_end() from error
            raise

        # Error text a caller receives can quote a credential a fetch handed out: masked before the caller sees it,
        # with the values of the frame's own control only, never another holder's (another caller's value echoed
        # in this caller's own input must read as it was sent); the server's own frames (no control) use every
        # holder's. The control is the one the server stamped on the frame (caller_stamp), never a client's word
        stamp = args.get('_caller') if isinstance(args, dict) else None
        frame_control = stamp.get('controlId') if isinstance(stamp, dict) else None
        keys = [frame_control] if isinstance(frame_control, str) and frame_control else self.masking_keys()

        # A node that could not start for this request: its publisher reads why (deployment_failures); the caller's
        # answer is as it was, and waits for nothing
        failed_start = response.pop('failedStart', None) if isinstance(response, dict) else None
        if isinstance(failed_start, dict):
            self._record_node_start(frame_control, failed_start, keys, stamp)

        # Propagate subprocess failures so callers don't silently
        # receive success for a failed operation.
        if client.did_fail(response):
            code = response.get('code')
            message = self._said_to_people(credential_scrub.mask(response.get('message', 'Data request failed'), keys))
            # The engine was told to stop while it ran the request (data_conn.RequestCut)
            if code == CONST_ENGINE_CUT_CODE:
                raise self._cut_by_end()
            if code == OutOfCreditsError.code:
                raise OutOfCreditsError(message)
            if code == SubscriptionRequiredError.code:
                raise SubscriptionRequiredError(message)
            # A coded refusal (a cancelled request, for one) keeps its code
            # across the hop, so the client can classify on it
            if isinstance(code, str) and code:
                raise TaskError(code, message, from_engine=True)
            raise RuntimeError(message)

        # A successful answer can carry a failure's text too: a close's ``error`` (the object failed) and a tool
        # result's ``error`` member. Those members are masked like a failed answer's message, and so is the rest
        # of the body: the pipeline's output is never stored, so this is its server-to-client boundary, and every
        # held value of the frame's control reads ``***`` (credential_scrub.mask_answer, JSON text kept JSON). An
        # answer that cannot be masked is refused with its code, never sent as it was. A control holding values
        # is masked off the loop, so a large answer never stalls it; one holding none pays one lookup. The forms are
        # read once, here, and masked with: a release while the answer waits for the thread cannot empty them
        forms = credential_scrub.held_forms(keys) if isinstance(response.get('body'), (dict, list)) else []
        if forms:
            try:
                response['body'] = await asyncio.to_thread(credential_scrub.mask_answer, response['body'], forms)
            except credential_scrub.MaskingFailed as err:
                msg = (
                    'The answer could not be masked and was not sent (masking_failed): '
                    'a node holding a connection returned output that could not be safely scrubbed'
                )
                try:
                    warning(f'Engine "{self.engine_key}" refused an answer ({credential_scrub.MASKING_FAILED}: {err})')
                    if not self.shared:
                        err_event = self.build_event('apaevt_status_error', id=self.id, body={'message': msg})
                        self._update_status(err_event)
                        self._status_updated = True
                        await self._forward_task_event(EVENT_TYPE.DETAIL, err_event)
                    else:
                        await self._emit_ops(
                            credential_scrub.MASKING_FAILED,
                            {'level': 'warning', 'controlId': frame_control, 'message': msg},
                        )
                except Exception:
                    pass
                raise TaskError(credential_scrub.MASKING_FAILED, msg) from None

        # Those two failure members say the node's own words to the caller, never where its code raised them
        answer = response.get('body')
        if isinstance(answer, dict):
            if isinstance(answer.get('error'), str):
                answer['error'] = self._said_to_people(answer['error'])
            result = answer.get('result')
            if isinstance(result, dict) and isinstance(result.get('error'), str):
                answer['result'] = {**result, 'error': self._said_to_people(result['error'])}

        # An open answers with the binding's bare trace counter; the caller
        # gets the wire traceId (plan 7.4) - the same string its events carry
        body = response.get('body')
        if isinstance(body, dict) and isinstance(body.get('traceId'), int) and not isinstance(body['traceId'], bool):
            body['traceId'] = f'{launch_prefix}{body["traceId"]}'
        return response

    async def _has_ended(self, lost: Optional['TaskEngine.TaskData'] = None) -> bool:
        """
        Whether this run is ending or ended, once that is known; at most ``CONST_CHANNEL_DATA_WAIT``.

        An end nobody asked for is waited for until its teardown is done, so how it ended is known. After ``lost``, the
        connection that closed under a request, the wait is over too once the engine has another connection: it
        lives on (an engine that lives asks for one at once, ``_on_channel_signal``).

        Args:
            lost: The connection that closed, if any.

        Returns:
            True when the run is ending or ended.
        """
        done, connected = self._teardown_done, self._data_connected
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(CONST_CHANNEL_DATA_WAIT):
                if lost is not None and not self._is_terminating:
                    waits = [asyncio.ensure_future(done.wait())]
                    # A connection the engine does not have yet: the lost one, forgotten (_on_data_client_gone)
                    if self._data_client is not lost:
                        waits.append(asyncio.ensure_future(connected.wait()))
                    try:
                        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for wait in waits:
                            wait.cancel()
                if self._is_terminating and self._stop_reason is None:
                    await done.wait()
        return self._is_terminating

    def _cut_by_end(self) -> TaskError:
        """
        What a request this engine had when it ended is told: TASK_STOPPED, with how it ended.

        A shared engine's holder reads its fixed sentence, a private engine's owner its own text (``holder_exit_text``).
        ``mayHaveRun``: the request may have run in part, and cost money; the server never sends it again.
        """
        text = self._said_to_people(self.holder_exit_text('The engine stopped'))
        return TaskError(TaskError.STOPPED, f'{text} while this request ran; it may have run in part', mayHaveRun=True)

    async def _kept_by_end(self, args: Dict[str, Any]) -> TaskError:
        """
        What a request this engine's end kept from going out is told.

        A frame of a pipe open on the engine: its request ran in part (``_cut_by_end``). Any other took no pipe, so
        nothing of it ran: TASK_ENGINE_UNAVAILABLE, and it may be sent again; an end nobody asked for is waited for
        first, so the next request finds the run ready to start again.

        Args:
            args: The request's arguments.
        """
        await self._has_ended()
        if args.get('pipeId') is not None:
            return self._cut_by_end()
        return TaskError(
            TaskError.ENGINE_UNAVAILABLE,
            'The engine stopped before it took this request; send it again',
            engineKey=self.engine_key,
        )

    async def release_globals(
        self,
        control_id: str,
        global_key: Optional[str] = None,
        *,
        timeout: Optional[float] = None,
    ) -> bool:
        """
        Tell this engine to end a control's IGlobals, every caller's, on every node.

        An IGlobal belongs to ONE CALLER, so this ends every caller's slot of
        the control named, and the configuration the control last sent on
        that engine goes with them. Sent when the control ends, and on every
        path that changes its resolved configuration - otherwise a
        caller keeps a client, or a credential, built from a configuration
        that is gone.

        The engine keys a slot by the control, the caller and the
        configuration's fingerprint (the ``globalKey`` every frame carries in
        ``_caller``). A release that names ``global_key`` ends only the slots
        built from that configuration: a configuration change retires the old
        one, and slots already built from the new one stay. A release naming
        none ends every slot of the control, as when the control ends; an
        engine that knows no ``globalKey`` on the frame reads it the same way.

        Sent by the server itself on the engine's data channel, never through
        the client data path: the frame names the control (and the retired
        fingerprint) and nothing else, so no store gate, credit check or
        engine start applies, and a client cannot send it (``cmd_data``
        refuses the subcommand). The engine ends a slot no binding holds at
        once and a held one at its last binding's release. Best effort: an
        engine that is not running gets nothing (a stopping or stopped engine
        ends every IGlobal itself), and a frame that fails is logged and costs
        only the engine's idle sweep.

        Args:
            control_id: The control whose IGlobals end (``TaskControl.key``,
                which is its ``control_id`` - not its display address).
            global_key: The retired configuration's fingerprint, or None for
                every configuration of the control.

        Returns:
            True when the engine answered the release; False when it was not
            sent or failed.
        """
        # Step 1: only a running engine holds IGlobals worth releasing; the
        # default slot (no control) is never released
        if not control_id or self.state is not EngineState.RUNNING:
            return False

        # Step 2: the server's own frame on the data channel; any failure is
        # logged, never raised, so no stop waits on or fails with it
        arguments: Dict[str, Any] = {'subcommand': 'release', 'controlId': control_id}
        if global_key:
            arguments['globalKey'] = global_key
        frame = {'command': 'rrext_process', 'arguments': arguments}
        limit = CONST_RELEASE_GLOBALS_TIMEOUT if timeout is None else timeout
        try:
            if limit is not None and limit > 0:
                await asyncio.wait_for(self._send_data(frame), timeout=limit)
            else:
                await self._send_data(frame)
        except asyncio.TimeoutError:
            self.debug_message(
                f'Timed out after {limit}s releasing the IGlobals of the control {control_id} on engine "{self.engine_key}"'
            )
            return False
        except Exception as e:  # noqa: BLE001 - best effort: the engine's idle sweep is the backstop
            self.debug_message(
                f'Could not release the IGlobals of the control {control_id} on engine "{self.engine_key}": {e}'
            )
            return False
        return True

    def _reset_profiler_state(self) -> None:
        """Initialize or clear per-launch profiler ownership state."""
        self._profile_gen_seq: int = 0
        self._profile_claims: Dict[str, int] = {}
        self._profile_confirmed: Set[str] = set()
        self._inflight_profile_releases: Dict[str, Set[Tuple[int, asyncio.Event]]] = {}
        self._pending_profile_releases: Dict[str, int] = {}
        # A retired generation that was the engine's session (``profiling``) when its release failed: the retry
        # that releases it leaves nobody profiling the engine
        self._pending_profile_sessions: Dict[str, int] = {}
        self._profile_control_locks: Dict[str, asyncio.Lock] = {}

    def profiler_control_lock(self, control_id: str) -> asyncio.Lock:
        """Serialize overlapping profiler start/stop mutations for ``control_id``."""
        lock = self._profile_control_locks.get(control_id)
        if lock is None:
            lock = asyncio.Lock()
            self._profile_control_locks[control_id] = lock
        return lock

    def claim_profiler(self, control_id: str) -> Tuple[int, Optional[int]]:
        """Record a provisional profiler claim for ``control_id`` from the engine-wide generation counter.

        Returns ``(gen, prior_confirmed_gen)`` so a definitive start refusal can restore
        an earlier confirmed session or drop only the refused provisional claim.
        """
        if not control_id:
            return (0, None)
        self._profile_gen_seq += 1
        gen = self._profile_gen_seq
        prior_confirmed = self._profile_claims.get(control_id) if control_id in self._profile_confirmed else None
        self._profile_claims[control_id] = gen
        return (gen, prior_confirmed)

    def confirm_profiler(self, control_id: str, gen: int) -> bool:
        """Confirm a provisional profiler claim if it was neither released nor superseded while pending."""
        if not control_id or self._profile_claims.get(control_id) != gen or control_id not in self._holds:
            return False
        self._profile_confirmed.add(control_id)
        pending_gen = self._pending_profile_releases.get(control_id)
        if pending_gen is not None and pending_gen < gen:
            self._pending_profile_releases.pop(control_id, None)
        return True

    def abort_provisional_profiler(
        self,
        control_id: str,
        gen: int,
        prior_confirmed: Optional[int] = None,
    ) -> None:
        """Drop a definitively refused provisional claim while preserving any earlier confirmed session."""
        if not control_id or self._profile_claims.get(control_id) != gen:
            return
        if prior_confirmed is not None:
            self._profile_claims[control_id] = prior_confirmed
            self._profile_confirmed.add(control_id)
        else:
            self._profile_claims.pop(control_id, None)
            self._profile_confirmed.discard(control_id)

    def profiler_generation(self, control_id: str) -> Optional[int]:
        """Return the current profiler claim generation for ``control_id``, or None when it holds no claim."""
        if not control_id:
            return None
        return self._profile_claims.get(control_id)

    def complete_profiler(self, control_id: str, *, generation: Optional[int] = None) -> bool:
        """Clear profiler ownership tracking after an explicit stop completes.

        When ``generation`` is supplied, clears only if that generation is still
        current (so an older stop cannot wipe a newer start's claim).
        """
        if not control_id:
            return False
        if generation is not None and self._profile_claims.get(control_id) != generation:
            return False
        self._profile_claims.pop(control_id, None)
        self._profile_confirmed.discard(control_id)
        self._pending_profile_releases.pop(control_id, None)
        return True

    async def release_profiler(
        self,
        control_id: str,
        *,
        force: bool = False,
        retired_gen: Optional[int] = None,
    ) -> bool:
        """
        Release an active cProfile session on this engine if ``control_id`` owns it.

        Called when a control releases its hold while the engine keeps running
        for other controls (and if a start completes after the control already
        lost its hold). Best-effort and bounded so a wedged engine never stalls
        control termination; if the release fails on a running engine, the
        retired generation stays queued in ``_pending_profile_releases`` for
        retry before the next profiler start.
        """
        if not control_id:
            return False
        active_gen = self._profile_claims.get(control_id)
        pending_gen = self._pending_profile_releases.get(control_id)
        # A confirmed session of this control is the engine's one session
        # (``profiling``): releasing it leaves nobody profiling the engine
        owned_session = control_id in self._profile_confirmed
        if retired_gen is not None:
            if active_gen is not None and active_gen > retired_gen:
                if pending_gen == retired_gen:
                    self._pending_profile_releases.pop(control_id, None)
                return True
            target_gen = retired_gen
        else:
            was_tracked = active_gen is not None or pending_gen is not None
            if self.state is not EngineState.RUNNING:
                self._profile_claims.pop(control_id, None)
                self._profile_confirmed.discard(control_id)
                self._pending_profile_releases.pop(control_id, None)
                return False
            if not force and not was_tracked:
                return False
            if active_gen is not None:
                target_gen = active_gen
                # Retire synchronously before awaiting so an in-flight start cannot confirm after this release
                self._profile_claims.pop(control_id, None)
                self._profile_confirmed.discard(control_id)
            elif pending_gen is not None:
                target_gen = pending_gen
            else:
                self._profile_gen_seq += 1
                target_gen = self._profile_gen_seq

        if self.state is not EngineState.RUNNING:
            if self._pending_profile_releases.get(control_id) == target_gen:
                self._pending_profile_releases.pop(control_id, None)
            return False

        frame = {
            'command': 'rrext_cprofile_release',
            'arguments': {'_owner': f'control:{control_id}'},
        }
        done = asyncio.Event()
        entry = (target_gen, done)
        bucket = self._inflight_profile_releases.setdefault(control_id, set())
        bucket.add(entry)
        try:
            try:
                await asyncio.wait_for(self._send_data(frame), timeout=5.0)
            except asyncio.CancelledError:
                current_active = self._profile_claims.get(control_id)
                if (current_active is None or current_active <= target_gen) and self.state is EngineState.RUNNING:
                    if self._pending_profile_releases.get(control_id, 0) <= target_gen:
                        self._pending_profile_releases[control_id] = target_gen
                        if owned_session:
                            self._pending_profile_sessions[control_id] = target_gen
                raise
            except Exception as e:  # noqa: BLE001 - best effort; never block control release
                current_active = self._profile_claims.get(control_id)
                if (current_active is None or current_active <= target_gen) and self.state is EngineState.RUNNING:
                    if self._pending_profile_releases.get(control_id, 0) <= target_gen:
                        self._pending_profile_releases[control_id] = target_gen
                        if owned_session:
                            self._pending_profile_sessions[control_id] = target_gen
                self.debug_message(
                    f'Could not release profiler of control {control_id} on engine "{self.engine_key}": {e}'
                )
                return False
            if self._pending_profile_releases.get(control_id, 0) <= target_gen:
                self._pending_profile_releases.pop(control_id, None)
            # The engine's session: confirmed when this release began, or a retired one whose first release failed
            if self._pending_profile_sessions.get(control_id) == target_gen:
                self._pending_profile_sessions.pop(control_id, None)
                owned_session = True
            if owned_session and control_id not in self._profile_confirmed:
                self.profiling = None
            return True
        finally:
            done.set()
            bucket.discard(entry)
            if not bucket and self._inflight_profile_releases.get(control_id) is bucket:
                self._inflight_profile_releases.pop(control_id, None)

    async def flush_pending_profiler_releases(self, for_control: Optional[str] = None) -> None:
        """Wait for in-flight and retry retired unconfirmed profiler releases before a new session starts."""
        if self.state is not EngineState.RUNNING:
            return
        if self._inflight_profile_releases:
            seen: set[asyncio.Event] = set()
            while self.state is EngineState.RUNNING:
                events = []
                for stale_id, bucket in list(self._inflight_profile_releases.items()):
                    active_gen = self._profile_claims.get(stale_id)
                    for rel_gen, ev in list(bucket):
                        if ev in seen:
                            continue
                        if active_gen is not None and active_gen > rel_gen and stale_id != for_control:
                            continue
                        events.append(ev)
                if not events:
                    break
                seen.update(events)
                for ev in events:
                    await ev.wait()
        if not self._pending_profile_releases or self.state is not EngineState.RUNNING:
            return
        for stale_id, retired_gen in list(self._pending_profile_releases.items()):
            active_gen = self._profile_claims.get(stale_id)
            if active_gen is not None and active_gen > retired_gen:
                if self._pending_profile_releases.get(stale_id) == retired_gen:
                    self._pending_profile_releases.pop(stale_id, None)
                continue
            await self.release_profiler(stale_id, force=True, retired_gen=retired_gen)

    async def forget_credit(self) -> bool:
        """
        Tell this engine's task that the credit allows it holds no longer stand.

        Sent when an org that pays for work on this engine runs out of credit
        (``TaskServer._stop_spend``). The task forgets every allow, so the
        next pipe any of its paying units opens asks ``spend.check`` again:
        the org that ran out is refused there, and the others are allowed
        again from the server's own record, without the account being asked.
        The pipes already open run to their end.

        Sent by the server itself on the engine's data channel; no client
        command reaches it. An engine that is not running holds no allow.

        The wait for the task's answer is bounded (``CONST_SPEND_STOP_TIMEOUT``):
        the server holds this engine's stop until this call returns, so a task
        that keeps its connection open and says nothing must not hold it for
        good.

        Returns:
            True when the task answered, or the engine is not running (nothing
            to forget); False when the frame could not be delivered or was not
            answered in time, so the server sends it again.
        """
        if self.state is not EngineState.RUNNING:
            return True
        try:
            await asyncio.wait_for(
                self._send_data({'command': CONST_SPEND_STOP_COMMAND, 'arguments': {}}), CONST_SPEND_STOP_TIMEOUT
            )
        except Exception as e:  # noqa: BLE001 - reported to the caller, which sends it again
            self.debug_message(
                f'Could not tell engine "{self.engine_key}" to forget its credit allows: {type(e).__name__}: {e}'
            )
            return False
        return True

    def trace_ref(self, trace_id: int) -> str:
        """
        The wire form of one of this launch's trace ids: ``{nodeId}.{engineId}.{traceId}``.

        The engine mints a bare counter per launch and knows nothing of servers
        or launches; the prefix makes the id unique across every engine and
        server a client may hold, exact in every language, and tells a stale
        launch's id from a live one (plan 7.4, 2026-11-13). Clients treat the
        string as opaque.

        Args:
            trace_id: The engine's bare trace counter.

        Returns:
            str: The wire traceId.
        """
        return f'{self._server.node_id}.{self.engine_id}.{trace_id}'

    def next_trace(self) -> int:
        """
        The bare trace id of the next request this server sends the engine: 1, 2, 3 ...

        The server numbers its requests itself, so a request's tree has its
        owner (``trace_owners.claim``) before the request runs and every event
        its pipe emits carries a number the server already holds. The engine
        starts the tree under the number (``getPipe(traceId=)``) and numbers
        the trees it starts itself from 2^40, so the two never meet. The
        count runs on across a relaunch: with the launch's prefix
        (``trace_ref``) a number is never used twice.

        Returns:
            int: The number.
        """
        self._trace_numbers = getattr(self, '_trace_numbers', 0) + 1
        return self._trace_numbers

    def _is_server_trace(self, trace_id: str) -> bool:
        """Whether ``trace_id`` was numbered by ``next_trace`` on this engine (never an engine-started scan tree)."""
        issued = getattr(self, '_trace_numbers', 0)
        if issued <= 0:
            return False
        prefix = f'{self._server.node_id}.{self.engine_id}.'
        if not trace_id.startswith(prefix):
            return False
        tail = trace_id[len(prefix) :]
        return tail.isdigit() and 1 <= int(tail) <= issued

    def admit_binding(
        self, correlation_id: str, control_key: str, caller: Optional['AccountInfo'], *, dispatch: bool = False
    ) -> None:
        """
        Record a binding EaaS is about to send this engine, before its first frame goes out.

        Args:
            correlation_id: The binding's server-minted request id (it rides
                the binding's ``_caller``).
            control_key: The registry key of the control the binding runs under.
            caller: The account of the request that opens the binding (the
                one its ``_caller`` is minted from): whose scope a node's
                unscoped doors reach (``ai.doors.scope``). None for a binding the
                server opens with no caller.
            dispatch: The request came from the trusted in-process deploy
                dispatch, which holds no credential (``binding_is_dispatch``, R7 C21).
        """
        self._bindings[correlation_id] = AdmittedBinding(control_key, caller, dispatch=dispatch)
        # The metrics learn it from the server's own record: it is one request
        # of that control, counted under who the control is now, so the count
        # survives the control being gone by the report. An admitted binding
        # makes no CPU billable: only a frame in flight does (request_in_flight)
        if self._task_metrics is not None:
            self._task_metrics.open_binding(control_key, self._attribute_control(control_key))

    def bind_tree(self, correlation_id: str, trace_ref: Any) -> None:
        """
        Record the request tree a binding opened, as the engine answered its open or its tool call (R327).

        The server's own map from a binding to its tree: when the binding
        ends (``end_binding``), its tree is final in the metrics. A tree
        never closes on the snapshot's own ``closed`` mark, which node code
        can set on any tree. A tree id of another launch is not this
        engine's tree and is ignored; a binding that already ended has its
        tree ended at once.

        Args:
            correlation_id: The binding's request id.
            trace_ref: The tree the engine answered with: the wire traceId
                (``trace_ref``), or the engine's bare counter.
        """
        # Step 1: one of THIS launch's trees, or nothing
        trace_id = self._own_trace(trace_ref)
        if trace_id is None:
            return

        # Step 2: on the binding while it is open; a binding already ended ends its tree now
        binding = self._bindings.get(correlation_id)
        if binding is not None:
            self._bindings[correlation_id] = binding._replace(trace_id=trace_id)
        elif self._task_metrics is not None:
            self._task_metrics.end_tree(trace_id)

    def _own_trace(self, trace_ref: Any) -> Optional[int]:
        """
        The engine's bare traceId a tree reference names, when it is one of this launch's.

        Args:
            trace_ref: A wire traceId (``{nodeId}.{engineId}.{n}``) or a bare counter.

        Returns:
            The bare counter, or None for another launch's id or anything else.
        """
        if isinstance(trace_ref, bool):
            return None
        if isinstance(trace_ref, int):
            return trace_ref
        if not isinstance(trace_ref, str):
            return None
        prefix = self.trace_ref(0)[:-1]
        rest = trace_ref[len(prefix) :] if trace_ref.startswith(prefix) else ''
        return int(rest) if rest.isascii() and rest.isdigit() else None

    def end_binding(self, correlation_id: str) -> None:
        """
        Forget a binding that closed (or never opened): its nodes reach no state or files after this, and its tree is final.

        The tree the binding opened (``bind_tree``) is final in the metrics
        from here (R327): the server's end of the binding, never the
        snapshot's own mark, closes it.

        Its database, vector and graph door handles close with it, rolling
        back (R7 §7.2), and the file handles its nodes opened through
        ``self.files`` close with it too: a handle lives no longer than
        its binding.

        Args:
            correlation_id: The binding's request id.
        """
        binding = self._bindings.pop(correlation_id, None)
        if binding is not None and binding.trace_id is not None and self._task_metrics is not None:
            self._task_metrics.end_tree(binding.trace_id)
        # A holder's in-flight count just fell (TaskControl.project_status): the next status broadcast carries it
        if binding is not None:
            self._status_updated = True
        # Its door handles close with it, rolling back (R7 §7.2), on the core's loop: whether or not this one runs
        from ai.doors.service import end_binding as end_door_binding

        end_door_binding(self.engine_id, correlation_id)

        # Its self.files handles close with it: a handle lives no longer than its binding. With no loop
        # running (a synchronous teardown) the engine's end closes every handle (release_engine)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._release_binding(correlation_id))

    async def _release_binding(self, correlation_id: str) -> None:
        """
        Close one ended binding's file handles, never raising into the loop.

        Args:
            correlation_id: The binding's request id.
        """
        try:
            await door_channel.release_binding(self, correlation_id)
        except Exception as e:
            self.debug_message(f'Error closing the binding file handles: {e}')

    @contextlib.contextmanager
    def request_in_flight(self, control_key: str) -> Iterator[None]:
        """
        Bracket one request the server sends this engine, from the send to the answer: the engine is busy meanwhile.

        Billing's measure of work in progress (R190): a sample of the engine's
        CPU is billable only while a request the server forwarded is in
        flight, and a shared engine's control weighs in the split, and is
        bounded, by its in-flight time (``TaskMetrics.request_began``). The
        server's own await brackets it, per control and engine, so no word
        from the engine (a pipe it reaped idle, a binding nobody ended) can
        make an idle engine look busy. The metrics the bracket opened on are
        the ones it closes on, so an engine relaunched meanwhile never
        unbalances the next launch's.

        Args:
            control_key: The registry key of the control the request came through.

        Yields:
            Nothing: the body is the send and its answer.
        """
        in_flight = getattr(self, '_in_flight_controls', None)
        if in_flight is None:
            in_flight = {}
            self._in_flight_controls = in_flight
        in_flight[control_key] = in_flight.get(control_key, 0) + 1
        metrics = self._task_metrics
        if metrics is not None:
            metrics.request_began(control_key)
        self._in_flight = getattr(self, '_in_flight', 0) + 1
        zero = getattr(self, '_in_flight_zero', None)
        if zero is not None:
            zero.clear()
        # The status carries the requests in flight: its next broadcast shows this one.
        # On a private engine every holder sees the engine-wide in-flight count.
        dirty_key = control_key if getattr(self, 'shared', False) else None
        self._mark_status_dirty(dirty_key)
        try:
            yield
        finally:
            remaining = in_flight.get(control_key, 0) - 1
            if remaining > 0:
                in_flight[control_key] = remaining
            else:
                in_flight.pop(control_key, None)
            self._in_flight = max(0, getattr(self, '_in_flight', 1) - 1)
            zero = getattr(self, '_in_flight_zero', None)
            if self._in_flight == 0 and zero is not None:
                zero.set()
            if metrics is not None:
                metrics.request_ended(control_key)
            self._mark_status_dirty(dirty_key)

    def bindings_of(self, control_key: str) -> int:
        """
        How many bindings the control ``control_key`` has open on this engine right now.

        Every request EaaS sends (a streamed pipe, a submit's round trip, a
        standalone tool call) is admitted before its first frame and ended
        after its last, so this is the count of the control's requests still
        open here: what a restart that moves the control off this engine
        waits for before it lets go of its hold (``TaskServer.settle_drains``).

        Args:
            control_key: The control's registry key.

        Returns:
            The number of its open bindings.
        """
        return sum(1 for binding in self._bindings.values() if binding.control_key == control_key)

    def pin_ref(self) -> str:
        """
        This engine OBJECT's pin on the controls it holds (``credential_scrub.pin``), minted once per object.

        Never the engine's id: that is its control's address, the same for every engine a restart builds for the
        control, so the old engine's unpin would take the new one's pin with it.
        """
        return self.__dict__.setdefault('_pin_token', secrets.token_hex(16))

    def _lingering_controls(self) -> Set[str]:
        """The controls that let go of this engine while it may still print their credentials (``_lingering``)."""
        return self.__dict__.setdefault('_lingering', set())

    @property
    def global_slots(self) -> GlobalSlotRegistry:
        """
        The IGlobal sets this engine's process holds, kept from what it announces (``global_slots``).

        Read by the monitor's engine map. It is the running process's alone: a new process starts with none
        (``start``), and nothing here is ever sent to a client as it stands, since a set names its control.
        """
        found = self.__dict__.get('_global_slots')
        if found is None:
            found = self.__dict__['_global_slots'] = GlobalSlotRegistry()
        return found

    def _on_global_slot(self, body: Any) -> None:
        """
        Apply one IGlobal slot announcement (a ``>GLB`` line) to this engine's registry.

        A slot is believed built only for a control that holds this engine, or lingers on it; the default slot
        (no control) is the engine's own. A line that changes nothing is dropped without a word: the engine
        writes these lines itself, and a node's own output can never start one (the engine's sink escapes it).

        Args:
            body: The event body, as the transport parsed it.
        """
        holders = {*getattr(self, '_holds', ()), *self._lingering_controls()}
        self.global_slots.apply(body, time.time(), holders)

    def masking_keys(self) -> List[str]:
        """
        The controls whose credentials an engine-level line of this engine may quote.

        Its holders, and the controls that let go of it while it may still print theirs (``_lingering``). An
        engine-level line reaches only the holders of a private engine (one owner's controls) or the operations
        stream of a shared one (``_route``, read by platform operators only), so masking it with all of them tells
        no caller another caller's value. The server's own log lines use the same set.

        Returns:
            The control keys.
        """
        return [*getattr(self, '_holds', ()), *getattr(self, '_lingering', ())]

    def _event_masking_keys(self, body: Any) -> List[str]:
        """
        The controls whose credentials mask one engine event: the controls that receive it (``_route``).

        A pipe-tagged event goes to its request tree's owner alone, so it is masked with that control's values
        alone: text from the owner's own input reaches the owner as it was sent, whatever another holder's values
        are. Any other event goes where :meth:`masking_keys` says.

        Args:
            body: The event's body, its ``traceId`` still the engine's bare counter.

        Returns:
            The control keys.
        """
        trace_id = body.get('traceId') if isinstance(body, dict) else None
        if isinstance(trace_id, int) and not isinstance(trace_id, bool):
            owners = getattr(self._server, 'trace_owners', None)
            owner = owners.owner(self.trace_ref(trace_id)) if owners is not None else None
            if owner is not None and (owner.control_key in getattr(self, '_holds', ()) or owner.late):
                return [owner.control_key]
        return self.masking_keys()

    def masked_log_line(self, text: Any) -> Any:
        """
        A line this engine's channels log on the server, masked with every holder's values (:meth:`masking_keys`).

        A line that cannot be masked is withheld (``credential_scrub.WITHHELD``), never logged as it is.
        """
        return credential_scrub.mask(text, self.masking_keys())

    def _said_to_people(self, text: Any) -> Any:
        """
        A node's failure as its caller is shown it (``failure_text.person_text``): the node's words alone.

        Where the code raised it (the kind, its source location, a traceback) goes to the server log, masked
        already, and never to a client.

        Args:
            text: The failure's text, masked.

        Returns:
            The words; ``text`` itself when it names no source.
        """
        said = person_text(text)
        if said != text:
            self.debug_message(f'A node failed: {text}')
        return said

    def masked_cut_text(self, text: Any) -> Any:
        """
        As :meth:`masked_log_line`, for what a task or its runtime's CLI wrote while the task started.

        That text may begin inside a value (only its last bytes are kept) or end inside one (a CLI killed while it
        passed the task's output on, a read cut short): a head that ends a held value and a tail that begins one are
        masked too (``credential_scrub.mask_cut``).
        """
        return credential_scrub.mask_cut(text, self.masking_keys())

    def _unlinger(self, control_key: str) -> None:
        """Stop masking this engine's text with the control's values: nothing more of the control's prints here."""
        lingering = self._lingering_controls()
        if control_key in lingering:
            lingering.discard(control_key)
            credential_scrub.unpin(control_key, self.pin_ref())

    def _end_output(self) -> None:
        """The engine prints nothing more: every control that let go of it stops masking here."""
        self._output_over = True
        for control_key in list(self._lingering_controls()):
            self._unlinger(control_key)

    def binding_control(self, correlation_id: Any) -> Optional['TaskControl']:
        """
        The control a binding of THIS engine works for: whose state and files its nodes reach (plan 5.7).

        The identity comes from the server's own records, never from the
        subprocess: a binding EaaS sent is named by its server-minted
        ``correlationId`` (unguessable, recorded before the first frame went
        out, forgotten when the binding ends), and is its control's. Work
        without one (a source's scan, a binding the engine opened itself) is
        the owner's only where one control holds a private engine.

        Args:
            correlation_id: The binding's request id from its frozen caller;
                empty or absent for engine-level work.

        Returns:
            The control, or None when the binding has no owner the server
            can name.
        """
        # Step 1: a binding EaaS sent is its control's while it is open; an id
        # the server never minted, or one whose binding ended, is nobody's
        if correlation_id:
            binding = self._bindings.get(correlation_id) if isinstance(correlation_id, str) else None
            if binding is None:
                return None
            try:
                return self._server.control_by_key(binding.control_key)
            except TaskError:
                return None

        # Step 2: engine-level work is the owner's only where one control holds
        # a private engine; with several, or on a shared engine, nobody's
        if self.shared or len(self._holds) != 1:
            return None
        try:
            return self._server.control_by_key(next(iter(self._holds)))
        except TaskError:
            return None

    def binding_caller(self, correlation_id: Any) -> Optional['AccountInfo']:
        """
        The caller of a binding of THIS engine: the account of the request that opened it (plan 5.7).

        Read beside ``binding_control`` (with no await between the two), from
        the same record. A request has a caller; engine-level work (a source's
        scan, a listener: no ``correlationId``) has none, and its doors resolve
        through the rung its control was started from (``ai.doors.scope``).

        Args:
            correlation_id: The binding's request id from its frozen caller;
                empty or absent for engine-level work.

        Returns:
            The caller's account, or None for engine-level work, an unknown
            or ended binding, and a binding admitted with no caller.
        """
        # Step 1: engine-level work names no binding, so no caller
        if not correlation_id or not isinstance(correlation_id, str):
            return None

        # Step 2: the account recorded when the binding was admitted
        binding = self._bindings.get(correlation_id)
        return binding.caller if binding is not None else None

    def binding_is_dispatch(self, correlation_id: Any) -> bool:
        """
        Whether a binding of THIS engine came from the trusted in-process deploy dispatch (R7 C21).

        The one start that holds no credential: the doors pass it to the
        account's ``credential_limits`` as ``deploy``, the only case where an
        empty credential is not refused.

        Args:
            correlation_id: The binding's request id; empty or absent for engine-level work.

        Returns:
            True only for an open binding admitted with ``dispatch``.
        """
        if not correlation_id or not isinstance(correlation_id, str):
            return False
        binding = self._bindings.get(correlation_id)
        return binding is not None and binding.dispatch

    async def _process_exit_code(self) -> Optional[int]:
        """The task's exit code, or None if it could not be reaped (see below).

        _terminated() runs when the task's output closes, which can come a
        moment before the process is reaped. Waiting briefly means the code is
        known when it is recorded; _terminated() runs only once, so a code that
        is unknown then is never recorded. The runtime supplies the code: the
        process's own for a subprocess, ``docker wait``'s for a container.
        """
        engine = self._launch
        if not engine:
            return 1
        if engine.returncode is None:
            try:
                await asyncio.wait_for(engine.wait(), timeout=CONST_CANCEL_WAIT_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                # Output closed but the process is still alive: end it rather
                # than leave it running behind a task recorded as finished.
                self._process_killed = True
                try:
                    engine.kill()
                    await asyncio.wait_for(engine.wait(), timeout=CONST_CANCEL_WAIT_TIMEOUT_SECONDS)
                except (ProcessLookupError, asyncio.TimeoutError):
                    pass
                # The kill found the task ended (a pod's end the watch showed late): its code is its own, an OOM's too
                if engine.ended_before_kill:
                    self._process_killed = False
        return engine.returncode

    def _refusal_exit_message(self) -> Optional[str]:
        """Return the task's last self-refusal warning text, stripped of its Warning*...*file:line wrapper.

        A node is named by its id (``rocketride.x``), not its folder, as the server log names it.
        """
        for entry in reversed(self._status.warnings):
            text = str(entry)
            if text.startswith('Warning*'):
                text = text[len('Warning*') :]
                body, sep, loc = text.rpartition('*')
                if sep and ':' in loc:
                    text = body
            if text.startswith('Refusing to run: '):
                return named_by_node(text, {*self.platform_nodes, *self.nodes})
        return None

    def _last_output_reason(self, *, was_running: bool = False) -> Optional[str]:
        """The task's last refusal, error, warning, or C++ ``Fatal:`` console line (for abnormal exits).

        A refusal is a start's: one a task said before it confirmed running is not why it ended later, so a
        run that was running leaves its refusals out.
        """
        warnings = self._status.warnings
        if was_running:
            warnings = [w for w in warnings or [] if not (isinstance(w, str) and 'Refusing to run:' in w)]
        said = abnormal_end_reason(self._status.errors, warnings)
        if said:
            return said
        for chunk in reversed(getattr(self, '_status_trace', ())):
            for part in reversed(str(chunk).splitlines()):
                text = part.strip()
                if text.startswith('Fatal:'):
                    return text[:500]
        return None

    async def _apply_process_exit_code(
        self, exit_code: Optional[int], stop_reason: Optional[str], *, was_running: bool = False
    ) -> None:
        """Record the subprocess exit code when the task sent no >EXIT event this run.

        ``stop_reason`` is the stop asked for before the run ended (read once
        by the teardown, R219), never one recorded while it tears down.

        Tracked with a flag: exitCode starts at 0 on a first run, so testing it
        for None recorded a task that exited before the engine could report
        (a task refusing to start) as completed. An exit code that is still
        unknown is not a success either, so it records 1. A requested stop
        keeps its existing exit code: the kill signal is not a task failure.

        A process that reported no crash but ended by a crash signal, an OOM
        kill or, on Windows, a crash exception code crashed before its handlers
        could say so, unless the server killed it. A child process's signal is
        its negative code; a container's or a pod's is its code less 128, by
        Linux's numbers whatever the engine's platform. Of a SIGKILL the
        runtime is asked whether the kernel's out-of-memory killer sent it
        (``Launch.oom_killed``), and the console says so.

        A task in a container or a pod that left with code 0 was cut off from
        the engine: a task reports every end it reaches by itself, and leaves
        with 0 and no word once its input closes (``--autoterm``). Its 0
        records 1, because the dashboard's task_error goes by a non-zero code.
        A task its runtime lost (``Launch.lost``) did not end by itself either,
        whoever killed what was left of it.
        """
        if not self._exit_event_seen and stop_reason is None:
            self._status.exitCode = exit_code if exit_code is not None else 1
            if self._status.exitCode != 0:
                # A refusal before running is said cleanly, its node by id; else what the run last said
                said = (None if was_running else self._refusal_exit_message()) or self._last_output_reason(
                    was_running=was_running
                )
            else:
                said = None
            self._status.exitMessage = said or 'Stopped'
            if exit_code == 0 and self._launcher.isolated:
                self._crash = (
                    'the task ended without reporting its end, as it does when its connection to the engine drops'
                )
                self._status.exitCode = 1
                return
            if self._launch and self._launch.lost:
                self._crash = self._launch.lost
                return
            if exit_code is None or self._process_killed:
                return
            if exit_code < 0:
                number = -exit_code
                try:
                    name = signal.Signals(number).name
                except ValueError:
                    return
            elif self._launcher.isolated and exit_code - 128 in CONST_LINUX_SIGNALS:
                number = exit_code - 128
                name = CONST_LINUX_SIGNALS[number]
            else:
                if exit_code in CONST_CRASH_EXCEPTIONS:
                    self._crash = f'{CONST_CRASH_EXCEPTIONS[exit_code]} (code 0x{exit_code:08x})'
                return
            if name in CONST_CRASH_SIGNALS:
                self._crash = f'{name} (code {number})'
                if name == 'SIGKILL' and self._launch and await self._launch.oom_killed():
                    self._crash += ": the kernel's out-of-memory killer ended the task (OOMKilled)"

    async def _terminated(self) -> None:
        """
        Handle task termination with comprehensive resource cleanup.

        Manages subprocess termination, resource cleanup, connection management,
        and final status updates. The run's channel token is dropped here, and
        the doors close the launch's handles. The launch's own home
        folder is removed once the teardown is through, the process
        waited for, whether the teardown completed or raised.

        Idempotent: safe to call multiple times (only the first call performs
        cleanup; subsequent calls return immediately).
        """
        # Guard: only run cleanup once.  Multiple callers can reach here --
        # e.g. the stdio on_disconnected callback AND the start_task exception
        # handler -- so we must be idempotent.
        if self._terminated_called:
            return
        self._terminated_called = True

        # Run the teardown, then remove the launch's home (after the
        # teardown waited for the process, so nothing is writing to it), then
        # signal anyone waiting in wait_terminated(), even when a teardown step
        # raised: every end of a run comes through here
        try:
            await self._teardown()
        finally:
            try:
                await self._remove_task_home()
            finally:
                # The process and its output are gone, whatever a step raised: the controls that let go of the
                # engine meanwhile stop masking here
                self._end_output()
                self._teardown_done.set()

    def _mark_run_logs_ending(self) -> None:
        """Let this run write its own outcome when the server's stop finds its log still open (``end_live_runs``)."""
        for writer in [*self._run_logs.values(), *self._run_logs_left.values()]:
            writer.mark_ending()

    async def _teardown(self) -> None:
        """
        The body of _terminated(): stop the run's resources, set the terminal
        state, send the final status and terminal events, and close the
        run-log chapter. Called once per run, from _terminated() only.
        """
        # Block new operations (e.g. data requests) during teardown, and wake the ones waiting for a connection
        self._is_terminating = True
        self._data_connected.set()
        self._drain_aborted = True
        zero = getattr(self, '_in_flight_zero', None)
        if zero is not None:
            zero.set()

        # This run's end is on its way
        self._mark_run_logs_ending()

        # What the run was before it ended decides what it becomes: a crash
        # after RUNNING leaves holders dormant, an end before it is a start
        # failure (plan 7.2)
        was_running = self.state is EngineState.RUNNING
        self.state = EngineState.STOPPING

        # So does the stop asked for before it ended (R219): a stop recorded
        # once the run's end was observed (a crash it reported, a process
        # already gone) changes nothing of how it ended, its exit code, final
        # state, end reason and run-log outcome alike. A process still alive
        # here has not ended yet (a start that failed, an output closed before
        # the exit): a stop that ends it during the exit wait below is why it
        # ended, so the reason is read again after that wait
        stop_reason = self._stop_reason
        end_observed = self._crash is not None or self._launch is None or self._launch.returncode is not None
        if self._failed_by_itself and stop_reason == CONST_SHUTDOWN_REASON:
            # The run's record says what the start's error says, and what the scheduler records
            self._stop_reason = stop_reason = None

        # Refused output lines still waiting for their window's summary: a run
        # that ended reports nothing more, and leaves no task behind. Only
        # after what the run was and why it ended are read above: this can
        # wait on a summary in flight, and a stop asked for meanwhile must not
        # be taken for the reason a run that already ended ended
        await self._cancel_refusal_reports()

        # Update status to stopping
        self._status.status = 'Stopping'
        self._status.state = TASK_STATE.STOPPING.value
        await self._send_status_update()

        exit_code = await self._process_exit_code()
        if stop_reason is None and not end_observed:
            stop_reason = self._stop_reason
        # Settled: the holders' sentence (holder_exit_text) reads this from here to the next launch, as the failure
        # record and the ops event do, so a stop asked for after the end does not turn it into an ordinary stop
        self._ended_stop = (stop_reason,)

        self.debug_message(f'Subprocess for task exited with code {exit_code}')

        # An exit line kept until its code was known (a pod's comes with the
        # cluster's watch, which can be late) is reported now, with that code,
        # before the code is judged as a run's that sent none. Not for a task
        # its runtime lost: the line did not tell how that one ended
        if self._debug_stdio and not (self._launch and self._launch.lost):
            self._settling_stop = (stop_reason,)
            try:
                await self._debug_stdio.settle_exit()
            except Exception as e:
                self.debug_message(f'Error reporting the kept exit line: {e}')
            finally:
                self._settling_stop = None

        reported = self._crash
        await self._apply_process_exit_code(exit_code, stop_reason, was_running=was_running)

        # The engine reported nothing: the console still shows the crash. It is
        # engine-level output, so it reaches the holders of a private engine
        # and the ops stream of a shared one (plan 7.5)
        if self._crash and not reported:
            output = f'Unexpected termination: {self._crash}\n'
            await self._forward_task_event(
                EVENT_TYPE.OUTPUT, self.build_event('output', body={'category': 'console', 'output': output})
            )

        self._status.endTime = time.time()

        # NOTE: the final zeroed status and the run-log close happen at the
        # END of teardown (after metrics stop + terminal state assignment) —
        # see below. Emitting them here shipped a bug once: the teardown's
        # later status broadcast overwrote the zero as "last known" and
        # charts held a stale residual reading forever.

        self.debug_message('Beginning resource cleanup for task')

        # Clean up debug interfaces
        try:
            if self._debug_stdio:
                try:
                    await self._debug_stdio.disconnect()
                    self.debug_message('stdio debug interface cleaned up')
                except Exception as e:
                    self.debug_message(f'Error cleaning up stdio debug interface: {e}')
                finally:
                    self._debug_stdio = None

        except Exception as e:
            self.debug_message(f'Error cleaning up stdio: {e}')

        try:
            if self._dial_task and not self._dial_task.done():
                self._dial_task.cancel()
                try:
                    await self._dial_task
                except BaseException:
                    pass
            self._dial_task = None
        except Exception as e:
            self.debug_message(f'Error cancelling the data channel dial: {e}')

        try:
            if self._data_client:
                try:
                    self._data_client.cancel_handlers()
                    await self._data_client.disconnect()
                    self.debug_message('Data client cleaned up')
                except Exception as e:
                    self.debug_message(f'Error cleaning up data client: {e}')
                finally:
                    self._data_client = None
                    self._data_connected.clear()
        except Exception as e:
            self.debug_message(f'Error cleaning up data client: {e}')

        # The file handles its nodes opened through self.files close with it
        # (plan 5.7): a node that died mid-write leaves no lock behind; its
        # bindings end with it
        self._bindings.clear()
        try:
            await door_channel.release_engine(self)
        except Exception as e:
            self.debug_message(f'Error closing the engine file handles: {e}')

        # So do its door handles, rolling back, and its doors connections (R7 §7.2)
        try:
            from ai.doors.service import end_engine as end_door_engine

            end_door_engine(self.engine_id)
        except Exception as e:
            self.debug_message(f'Error closing the engine door handles: {e}')

        # Stop metrics tracking (final metrics and tokens already in status)
        try:
            metrics = self._task_metrics
            if metrics:
                try:
                    await metrics.stop_monitoring()
                    self.debug_message('Metrics tracking stopped')
                except Exception as e:
                    self.debug_message(f'Error stopping metrics tracking: {e}')
                finally:
                    self._task_metrics = None
                # Each control's share as the final report left it: a shared
                # engine's holders keep seeing theirs once the metrics are gone
                self._final_control_tokens = metrics.all_control_tokens()
                self._final_control_advisory = metrics.all_control_advisory()
        except Exception as e:
            self.debug_message(f'Error cleaning up metrics: {e}')

        try:
            # Give back what the launch holds: the task file and port, or the container
            if self._launch:
                await self._launch.cleanup()
                self.debug_message('Launch resources released')
        except Exception as e:
            self.debug_message(f'Error releasing launch resources: {e}')

        # The token dies with the run; a restart mints a new one
        self._data_token = None

        try:
            # Cancel status update task
            if self._status_update_task and not self._status_update_task.done():
                self.debug_message('Cancelling status update task')
                self._status_update_task.cancel()
                try:
                    await asyncio.wait_for(self._status_update_task, timeout=CONST_STATUS_UPDATE_CANCEL_TIMEOUT)
                    self.debug_message('Status update task cancelled successfully')
                except asyncio.CancelledError:
                    self.debug_message('Status update task cancelled')
                except asyncio.TimeoutError:
                    self.debug_message('Timeout waiting for status update task cancellation')
                except Exception as e:
                    self.debug_message(f'Error cancelling status update task: {e}')
                finally:
                    self._status_update_task = None
        except Exception as e:
            self.debug_message(f'Error cleaning up update task: {e}')

        # Set final state. Whether the start failed is read once, here, as the
        # stop reason was at entry: the end event's reason and the run-log
        # outcome below follow this classification, so a start cancelled while
        # the awaits below run cannot give the run's end another reading than
        # its final status
        start_failed = self._start_failed
        # completed goes with the final state, so a status sent during the
        # cleanup above reads Stopping, not completed
        self._status.completed = True
        listener_restart: Optional[Dict[str, Any]] = None
        if stop_reason is not None:
            self._status.status = 'Stopped'
            self._status.state = TASK_STATE.CANCELLED.value
            self.state = EngineState.STOPPED
            self.debug_task_message('stopped', reason=stop_reason)
        elif self._status.exitCode == 0 and not self._crash and not start_failed:
            self._status.status = 'Completed'
            self._status.state = TASK_STATE.COMPLETED.value
            self.state = EngineState.STOPPED
            self.debug_task_message('completed successfully')
        else:
            if self._crash:
                # The crash's detail is in the console
                self._status.status = 'Stopped unexpectedly'
                self._status.exitMessage = self._status.status
                self.debug_task_message('crashed', reason=self._crash)
            elif start_failed:
                # Its start failed after it began; the process ended with it, whatever its code
                self._status.status = 'Failed to start'
                self.debug_task_message(f'failed to start (exit code {exit_code})')
            else:
                self._status.status = 'Stopped'
                # What the run last said, when it said anything: a run that refuses itself (its nodes
                # could not be fetched or installed) warns why and exits, and without this the log
                # holds only its exit code
                said = self._last_output_reason()
                reason = f': {named_by_node(str(said), {*self.platform_nodes, *self.nodes})}' if said else ''
                self.debug_task_message(f'terminated abnormally with exit code {exit_code}{reason}')
                # On the server log at its default level as well, so a refused start is not silent there
                warning(
                    self.masked_log_line(f'Task {self.id} terminated abnormally with exit code {exit_code}{reason}')
                )
            self._status.state = TASK_STATE.CANCELLED.value

            # A crash after the run confirmed running leaves the holders
            # dormant: the next request through any of them starts the engine
            # again under the same key (plan 7.2). Set in the same step as the
            # terminal state, so no request sees a finished engine that is not
            # yet dormant. A run that never confirmed running FAILED and is
            # not retried.
            self.state = EngineState.STOPPED if was_running else EngineState.FAILED
            if was_running:
                self.dormant_reason = 'crash'
                try:
                    listener_restart = self._server.engine_crashed(self)
                except Exception as e:
                    self.debug_message(f'Error reporting the engine crash: {e}')

        if isinstance(listener_restart, dict):
            await self._emit_listener_restart_notice(listener_restart)

        # Send final status update — the stream's LAST status. For a real
        # termination the utilization gauges are explicitly zeroed: the
        # process is gone, so CPU/RAM are zero BY DATA and charts
        # render generically from status events without
        # inferring process death. This MUST be the last status-shaped
        # broadcast of the task: it is emitted after metrics teardown and
        # the terminal-state assignment, and nothing may send status after
        # it — a later broadcast becomes the new "last known" reading and
        # silently undoes the zero (that bug shipped once). body['final']
        # marks it so the run-log sampler always records it.
        try:
            self._status.metrics.cpu_percent = 0.0
            self._status.metrics.cpu_memory_mb = 0.0
            # Nothing runs in a process that is gone
            self._status.requestsInFlight = 0
            final_body = self._status.model_dump()
            final_body['final'] = True
            await self._forward_task_event(
                EVENT_TYPE.SUMMARY,
                self.build_event('apaevt_status_update', id=self.id, body=final_body),
            )
        except Exception as e:
            self.debug_message(f'Final zeroed status emit failed: {e}')

        # Send out the final events - last you will every here from us...
        if not self._final_events_sent:
            # Say we have sent the final events
            self._final_events_sent = True

            # Broadcast exit event to the debugger
            exited_event = self.build_event(
                'exited',
                body={
                    'exitReason': self._status.exitMessage,
                    'exitCode': self._status.exitCode or 0,
                    'message': self._status.status,
                },
            )
            await self._forward_task_event(
                EVENT_TYPE.DEBUGGER,
                exited_event,
            )

            # If we are not restarting, send the final events
            # Broadcast termination event
            terminated_event = self.build_event(
                'terminated',
                id=self.id,
            )

            await self._forward_task_event(
                EVENT_TYPE.DEBUGGER,
                terminated_event,
            )

            # Send out an end task message
            task_message = self.build_event(
                'apaevt_task',
                body={
                    'action': 'end',
                    'name': self._status.name,
                    'projectId': self.project_id,
                    'source': self.source,
                    **({'reason': stop_reason} if stop_reason else {}),
                },
                id=self.id,
            )
            await self._forward_task_event(
                EVENT_TYPE.TASK,
                task_message,
            )

            # Notify dashboard of task errors (non-zero exit)
            if self._status.exitCode and self._status.exitCode != 0:
                task_user_id = self.client_id or None
                await self._server.broadcast_server_event(
                    EVENT_TYPE.DASHBOARD,
                    {
                        'event': 'apaevt_dashboard',
                        'body': {
                            'action': 'task_error',
                            'timestamp': time.time(),
                            'taskId': self.id,
                            'exitCode': self._status.exitCode,
                            'exitMessage': self._status.exitMessage or None,
                        },
                    },
                    user_id=task_user_id,
                )

        # Close out (or annotate) the run-log continuum LAST — after the
        # final zeroed status AND every terminal task event (exited /
        # terminated / apaevt_task end) has been forwarded, because
        # forwarding is what appends them to the log: closing any earlier
        # loses the task-end from the recorded continuum. The run-end
        # marker therefore remains the stream's true last line. A restart
        # is NOT a new run: the chapter continues and only a restart marker
        # is recorded; a real termination completes the chapter with its
        # outcome. Best-effort — never blocks or breaks teardown.
        # A ttl-window expiry is SUCCESS: the run stayed up exactly as
        # configured, then shut down. A run the server's own stop ended was
        # interrupted, as end_live_runs records the running ones. Only a real
        # stop (or abnormal exit) reads as cancelled; a crash, or a start that
        # failed, is an error.
        unrequested_nonzero = not self._exit_event_seen and bool(self._status.exitCode)
        if (
            self._crash or start_failed or self.state is EngineState.FAILED or unrequested_nonzero
        ) and stop_reason is None:
            outcome = 'error'
        elif self._status.state == TASK_STATE.CANCELLED.value:
            outcome = {'ttl': 'ok', CONST_SHUTDOWN_REASON: 'interrupted'}.get(stop_reason, 'cancelled')
        elif self._status.exitCode == 0:
            outcome = 'ok'
        else:
            outcome = 'error'
        # A shared engine's real exit text is platform signal: the ops stream has it, once, and its holders read
        # the fixed text (holder_exit_text), since what it did last may have been another holder's work
        if self.shared:
            await self._emit_ops(
                'apaevt_engine_end',
                {
                    'outcome': outcome,
                    'exitMessage': self._engine_said or self._status.exitMessage or '',
                    'reason': stop_reason,
                    **({'signal': self._crash} if self._crash else {}),
                },
            )
            # The publishing team reads why its shared engine failed in its deployment's history. The write is
            # bounded: a failed start waits for this teardown while it holds its key's start lock, so a history
            # store that does not answer must not hold the start path; past the bound the record is given up
            try:
                await asyncio.wait_for(self._record_failure(stop_reason, start_failed), CONST_FAILURE_RECORD_TIMEOUT)
            except asyncio.TimeoutError:
                warning(
                    f'The failure of shared engine {self.engine_key} was not recorded in its deployment history: the '
                    f'history did not answer within {CONST_FAILURE_RECORD_TIMEOUT:g} s'
                )
        # From here this engine logs nothing more and opens no writer (_run_log_for): an event that arrives while
        # the runs end, or after, belongs to runs that ended. Set under the open lock, so an open in flight has
        # registered its writer before the list below is taken, and every writer this engine opened is ended
        async with self._run_log_open_lock:
            self._run_logs_ending = True
            writers = [*self._run_logs.items(), *((key, w) for (key, _audience), w in self._run_logs_left.items())]
            # Another engine's writers stay that engine's to end: only what this engine knew of them goes
            self._run_logs_borrowed.clear()
            self._run_logs_left_borrowed.clear()
            self._run_log_streams.clear()
        if writers:
            # Every holding control's continuum completes with the engine's
            # outcome, once: controls of one continuum share one writer
            ended: set = set()
            for key, writer in writers:
                if id(writer) in ended:
                    continue
                ended.add(id(writer))
                try:
                    await writer.end_run(outcome, self.holder_exit_text(), reason=stop_reason)
                except Exception as e:
                    self.debug_message(f'Run-log close failed for {key}: {e}')
                finally:
                    self._transfer_writer_seq_floor(writer)
            self._run_logs.clear()
            self._run_logs_left.clear()

        self.debug_message('Resource cleanup completed successfully')

    def _attribute_trace(self, trace_id: int) -> Optional[TraceUsage]:
        """
        Who pays for a request tree the engine metered (plan 8.2, 8.3).

        The engine's bare counter becomes the wire ``traceId`` and the server's
        trace owners name the control and the caller that opened it; a tree
        nobody claimed (a scan source's own binding) is None and stays in
        the engine totals.

        Args:
            trace_id: The engine's bare traceId.

        Returns:
            A fresh accumulator seeded with the owner's attribution, or None.
        """
        owners = getattr(self._server, 'trace_owners', None)
        if owners is None:
            return None
        owner = owners.owner(self.trace_ref(trace_id))
        if owner is None:
            return None
        return TraceUsage(
            control_key=owner.control_key,
            billing=owner.billing,
            address=owner.address,
            rung=owner.rung,
            team=owner.team,
            version=owner.version,
            app_id=owner.app_id,
        )

    def _attribute_control(self, control_key: str) -> Optional[TraceUsage]:
        """
        Who a control is, for the metrics of a control none of whose trees has reached a snapshot yet.

        The metrics count each binding the server admits under it
        (``TaskMetrics.open_binding``) and give it an entry, for its requests'
        count and its CPU share, from it (``TaskMetrics._known_control``): the
        same attribution its requests' trees are claimed with
        (``cmd_data._claim``). It posts nothing itself.

        Args:
            control_key: The control's registry key.

        Returns:
            A fresh accumulator seeded with the control's attribution, or None
            when no such control is registered.
        """
        try:
            control = self._server.control_by_key(control_key)
        except TaskError:
            return None
        team, version = control.publication()
        return TraceUsage(
            control_key=control.key,
            billing=control.billing,
            address=control.address,
            rung=control.rung or '',
            team=team,
            version=version,
            app_id=control.app_id,
        )

    def control_tokens(self, control_key: str) -> Optional[Dict[str, Any]]:
        """
        What one control was charged on this engine so far, in the status's token shape (R107).

        Once the run ended, its metrics are gone: what the control was charged
        on it, as the final report left it, until the next launch (R234).

        Args:
            control_key: The control's registry key.

        Returns:
            A ``TASK_TOKENS`` body, or None when the run (running or last
            ended) has no metrics or the control has nothing on it.
        """
        metrics = self._task_metrics
        if metrics is not None:
            result = metrics.control_tokens(control_key)
        else:
            final = self._final_control_tokens.get(control_key)
            # A copy: the body is handed out and must not change what is kept
            result = {**final, 'custom': dict(final['custom'])} if final is not None else None
        # Private engines charge CPU to the engine owner's cumulative debit rather than
        # per-control usage rows; retain that CPU on the launch control's isolated status
        # without duplicating it onto other holders of the same engine.
        if not self.shared and control_key and control_key == getattr(self, '_first_holder', ''):
            status_tokens = getattr(getattr(self, '_status', None), 'tokens', None)
            owner_cpu = round(float(getattr(status_tokens, 'cpu_utilization', 0.0) or 0.0), 1)
            if owner_cpu > 0.0:
                if result is None:
                    result = {
                        'cpu_utilization': 0.0,
                        'cpu_memory': 0.0,
                        'gpu_memory': 0.0,
                        'gpu_inference': 0.0,
                        'custom': {},
                        'total': 0.0,
                    }
                result['cpu_utilization'] = owner_cpu
                result['total'] = round(
                    result.get('cpu_utilization', 0.0)
                    + result.get('cpu_memory', 0.0)
                    + result.get('gpu_memory', 0.0)
                    + result.get('gpu_inference', 0.0)
                    + sum(result.get('custom', {}).values()),
                    1,
                )
        return result

    def control_in_flight(self, control_key: str) -> int:
        """
        The requests of one control this engine has not answered yet: what its holder reads on a shared engine.

        Args:
            control_key: The control's registry key.

        Returns:
            The count; 0 once the run ended (its metrics are gone, and nothing is in flight).
        """
        metrics = self._task_metrics
        return metrics.control_in_flight(control_key) if metrics is not None else 0

    def notes_for_control(self, control_key: str, base_notes: List[Any]) -> List[Any]:
        """Merge engine-level notes with per-control notes emitted inside ``control_key``'s requests."""
        own = self._control_notes.get(control_key)
        if not own:
            return base_notes
        # Keyed per-control notes override matching nodeIds in base_notes; unkeyed
        # per-control notes append alongside engine-level unkeyed source notes
        # (Endpoint URL / Discord / Telegram) rather than replacing them.
        keyed_own: Dict[str, Any] = {}
        unkeyed_own: List[Any] = []
        for note in own:
            nid = _note_node_id(note)
            if nid is None:
                unkeyed_own.append(note)
            else:
                keyed_own.setdefault(nid, note)
        merged: List[Any] = []
        placed: set = set()
        for note in base_notes:
            nid = _note_node_id(note)
            if nid is not None and nid in keyed_own:
                if nid not in placed:
                    merged.append(keyed_own[nid])
                    placed.add(nid)
            else:
                merged.append(note)
        for nid, note in keyed_own.items():
            if nid not in placed:
                merged.append(note)
        merged.extend(unkeyed_own)
        return merged

    def control_advisory(self, control_key: str) -> Optional[Dict[str, int]]:
        """
        What was measured for one control on this engine so far, by counter name: shown, never charged (R520).

        Kept as ``control_tokens`` is: from the running metrics, then as the
        final report left it, until the next launch.

        Args:
            control_key: The control's registry key.

        Returns:
            A copy of the counts, or None when the run (running or last ended)
            has no metrics or the control has no entry on it.
        """
        metrics = self._task_metrics
        if metrics is not None:
            return metrics.control_advisory(control_key)
        final = self._final_control_advisory.get(control_key)
        return dict(final) if final is not None else None

    def _mark_controls_dirty(self, keys: Set[str]) -> None:
        """Mark a non-empty set of controls dirty for the next periodic status update."""
        if not keys:
            return
        dirty = getattr(self, '_status_dirty_controls', None)
        if dirty is None:
            dirty = set()
            self._status_dirty_controls = dirty
        dirty.update(keys)
        self._status_updated = True

    def _mark_status_dirty(self, control_key: Optional[str] = None) -> None:
        """Mark status dirty for one control, or engine-wide when ``control_key`` is None."""
        if control_key is None:
            self._status_broadcast_all = True
            self._status_updated = True
        else:
            self._mark_controls_dirty({control_key})

    def _active_status_controls(self) -> Set[str]:
        """Holding controls that currently have an in-flight request or open binding on this engine."""
        holds = getattr(self, '_holds', None)
        if not holds:
            return set()
        active: Set[str] = set()
        for control_key, count in (getattr(self, '_in_flight_controls', None) or {}).items():
            if count > 0:
                active.add(control_key)
        metrics = getattr(self, '_task_metrics', None)
        if metrics is not None and hasattr(metrics, 'active_control_keys'):
            active.update(metrics.active_control_keys())
        for binding in (getattr(self, '_bindings', None) or {}).values():
            if binding.control_key:
                active.add(binding.control_key)
        return active & holds.keys()

    def _on_metrics_updated(self) -> None:
        """
        Handle metrics update notification from TaskMetrics.

        Sets the status update flag to trigger broadcast on next update cycle.
        On a multi-holder engine, periodic idle metric samples do not broadcast
        redundant status updates to idle sibling controls; only active controls
        or controls whose settled tokens/advisory usage mutated are marked dirty.
        """
        metrics = getattr(self, '_task_metrics', None)
        mutated = (
            metrics.drain_dirty_control_keys()
            if metrics is not None and hasattr(metrics, 'drain_dirty_control_keys')
            else set()
        )
        holds = getattr(self, '_holds', None)
        if not holds or len(holds) <= 1 or not getattr(self, 'shared', False):
            self._mark_status_dirty()
            return
        self._mark_controls_dirty((self._active_status_controls() | mutated) & holds.keys())

    def raise_log_seq_floor(self, floor: int) -> None:
        """
        Raise the continuum seq counter to at least ``floor``.

        Called by the run-log writer after reading the stream's control file so
        the next issued logSeq is control.lastSeq + 1 — the continuum continues
        exactly where the recorded stream left off. (A crash's unpersisted tail
        may re-issue values, accepted: the crash also drops every websocket, so
        clients reconnect with fresh sessions and fresh live buckets.)

        Args:
            floor: Minimum value for the next issued seq (exclusive of past).
        """
        # Only ever move forward — the counter is strictly monotonic.
        if floor > self._log_seq_next:
            self._log_seq_next = floor

    def build_event(
        self, event: str, *, id: str = None, body: Optional[Dict[str, Any]] = None, event_time: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Build a Task event carrying the run-log continuum headers.

        Overrides the DAP base builder: build_event IS the logSeq assigner for
        every event the Task itself constructs, so no caller ever assigns a
        second one (the downstream stamp calls are idempotent no-ops for built
        events). The base class's per-endpoint DAP seq is left untouched —
        each forwarding connection mints its own on send.

        Args:
            event: The DAP event name.
            id: Optional correlation identifier.
            body: Optional event payload.
            event_time: Optional inherited emission time — derived events
                (e.g. apaevt_flow) carry their source event's time.

        Returns:
            The stamped event message.
        """
        return self.stamp_log_event(super().build_event(event, id=id, body=body), event_time=event_time)

    def stamp_log_event(
        self, message: Dict[str, Any], *, event_time: Optional[float] = None, assign_seq: bool = True
    ) -> Dict[str, Any]:
        """
        Stamp a DAP event message with the run-log continuum fields.

        Adds two fields to the event BODY (never the DAP envelope — the
        envelope is pure protocol: seq belongs to each connection's own
        message stream, and overloading it with the continuum broke DAP
        sequencing the moment one connection monitored two tasks):
        - ``body.eventTime``: epoch seconds float — set once at ingress and
          never overwritten (an engine-provided stamp wins if one appears).
        - ``body.logSeq``: the per-task continuum sequence — catalog-seeded
          (control.lastSeq + 1; a fresh stream starts at 1), strictly
          monotonic across runs and engine restarts. Idempotent: a body
          already carrying logSeq passes through untouched.

        The stamps ride beside the body's project_id + source identity — the
        body is the complete task-scoped record; the envelope is transport.

        Args:
            message: The event message dict (mutated in place).
            event_time: Optional explicit emission time — used by derived
                events (e.g. apaevt_flow) to inherit the source event's time.
            assign_seq: When False, stamp only ``eventTime``. Used at points
                where the message may never be delivered (stdout ingress, the
                trace->flow derivation): seqs are assigned exactly once, at the
                delivery point (_forward_task_event / the log writer), so a
                consumed-but-never-forwarded message does not burn a seq and
                leave gaps in the continuum.

        Returns:
            The same message dict, stamped.
        """
        # The stamps live in the body; an event without one gets an empty
        # body to carry them (DAP treats body as event-specific payload).
        body = message.get('body')
        if not isinstance(body, dict):
            body = {}
            message['body'] = body

        # Emission time: set once; derived events may inherit their source's.
        if 'eventTime' not in body:
            body['eventTime'] = event_time if event_time is not None else time.time()

        # Continuum seq: idempotent — assign once, never rewrite.
        if assign_seq and 'logSeq' not in body:
            body['logSeq'] = self._log_seq_next
            self._log_seq_next += 1

        return message

    async def _send_status_update(self, target_keys: Optional[Set[str]] = None) -> None:
        """
        Send status update to all monitoring clients (or only ``target_keys`` when given).

        Creates comprehensive status message and broadcasts to clients with
        passive monitoring subscriptions.
        """
        dirty = getattr(self, '_status_dirty_controls', None)
        if target_keys is None:
            if dirty is not None:
                dirty.clear()
            self._status_broadcast_all = False
            self._status_updated = False
        else:
            if dirty is not None:
                dirty.difference_update(target_keys)
            self._status_updated = bool(getattr(self, '_status_broadcast_all', False) or dirty)

        # Metrics and tokens are updated in-place by TaskMetrics

        # Fold the still-open quiet stretch into the idle counters — during
        # silence no trace events arrive, so the periodic broadcast is what
        # keeps the published idle numbers current.
        self._refresh_idle_status()

        # The requests this engine has not answered yet, as of this broadcast
        self._status.requestsInFlight = self.requests_in_flight

        # Create status update event
        status_message = self.build_event(
            'apaevt_status_update',
            id=self.id,
            body=self._status.model_dump(),
        )

        try:
            # Broadcast to monitoring clients
            await self._forward_task_event(
                EVENT_TYPE.SUMMARY,
                status_message,
                target_keys=target_keys,
            )

        except Exception as e:
            self.debug_message(f'Error broadcasting status update: {e}')

    async def _status_update_loop(self) -> None:
        """
        Background task for real-time status broadcasting.

        Runs continuously, monitoring status update flags and broadcasting
        when changes occur.
        """
        try:
            # Continue until terminal state
            while self._status.state not in [TASK_STATE.COMPLETED.value, TASK_STATE.CANCELLED.value]:
                if self._status_updated:
                    broadcast_all = getattr(self, '_status_broadcast_all', False)
                    dirty = getattr(self, '_status_dirty_controls', None)
                    if broadcast_all or not dirty:
                        await self._send_status_update()
                    else:
                        await self._send_status_update(target_keys=set(dirty))

                await asyncio.sleep(CONST_STATUS_UPDATE_FREQ)

        except asyncio.CancelledError:
            self.debug_message('Status update loop cancelled')
            return

        except Exception as e:
            self.debug_message(f'Unexpected error in status update loop: {e}')

    def _run_numbered(self, numbered: Optional[Callable[[Dict[str, Any]], None]], body: Any) -> None:
        """
        Run a ``_forward_task_event`` caller's ``numbered`` step, never at the event's cost.

        The step is the caller's (the trace analytics): a failure in it is
        reported, and the event is still recorded and delivered.

        Args:
            numbered: The caller's step, or None.
            body: The event body with its final seq.
        """
        if numbered is None or not isinstance(body, dict):
            return
        try:
            numbered(body)
        except Exception as e:
            self.debug_message(f"The step that follows an event's numbering failed; the event is delivered: {e}")

    #: Envelope/body keys carried by an engine ``output`` event before server stamping; when an ``output`` event has
    #: only these keys with scalar metadata and ``mask_event`` already scrubbed ``body['output']`` for the receiving
    #: control, ``_sealed_copies`` can skip re-walking the event (``writer.append`` still escapes and stamps ``seal``).
    _OUTPUT_MESSAGE_KEYS = frozenset({'type', 'event', 'seq', '__id', 'body'})
    _OUTPUT_BODY_KEYS = frozenset({'category', 'output', 'traceId', 'eventTime', 'logSeq'})

    @classmethod
    def _is_safe_masked_output(cls, message: Any, body: Any) -> bool:
        """Whether an ``output`` event carries only already-masked text and scalar protocol/stamp metadata."""
        if not isinstance(message, dict) or not isinstance(body, dict):
            return False
        if not set(message).issubset(cls._OUTPUT_MESSAGE_KEYS) or not set(body).issubset(cls._OUTPUT_BODY_KEYS):
            return False
        if message.get('type', 'event') != 'event' or message.get('event') != 'output':
            return False
        seq = message.get('seq')
        if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int)):
            return False
        event_time = body.get('eventTime')
        if event_time is not None and (isinstance(event_time, bool) or not isinstance(event_time, (int, float))):
            return False
        log_seq = body.get('logSeq')
        if log_seq is not None and (isinstance(log_seq, bool) or not isinstance(log_seq, int)):
            return False
        category = body.get('category', '')
        return isinstance(category, str) and len(category) < credential_scrub.MIN_LENGTH

    @staticmethod
    def _stamped_fields_clean(key: str, body: Any, event: Any = None) -> bool:
        """Whether envelope and stamped identity strings on an already-masked output event contain no held forms."""
        forms = credential_scrub.held_forms([key])
        if not forms:
            return True
        if isinstance(event, dict):
            for field, value in event.items():
                if field == 'body':
                    continue
                if isinstance(value, str):
                    if len(value) >= credential_scrub.MIN_LENGTH and credential_scrub.held_spans(value, forms):
                        return False
                elif value is not None and not isinstance(value, (int, float, bool)):
                    return False
        if isinstance(body, dict):
            for field, value in body.items():
                if field == 'output':
                    continue
                if isinstance(value, str):
                    if len(value) >= credential_scrub.MIN_LENGTH and credential_scrub.held_spans(value, forms):
                        return False
                elif value is not None and not isinstance(value, (int, float, bool)):
                    return False
        return True

    def _recipient_stamped_fields_clean(self, key: str, message: Any, body: Any) -> bool:
        """Whether a recipient's stamped envelope and body fields will pass the already-masked fast path."""
        probe_body = {**body, 'controlId': key} if isinstance(body, dict) else body
        if isinstance(probe_body, dict):
            self._stamp_control_identity(key, probe_body)
        probe_event = {**message, 'body': probe_body} if isinstance(message, dict) else message
        if isinstance(probe_event, dict):
            self._name_control(key, probe_event)
        return self._stamped_fields_clean(key, probe_body, probe_event)

    async def _forward_task_event(
        self,
        type: EVENT_TYPE,
        message: Dict[str, Any] = None,
        numbered: Optional[Callable[[Dict[str, Any]], None]] = None,
        to_holders: bool = False,
        target_keys: Optional[Set[str]] = None,
        already_masked: FrozenSet[str] = frozenset(),
    ):
        """
        Deliver one engine event to the controls it belongs to (plan 7.5), or to the ops stream.

        Pipe-tagged events (a flow trace, an ``>SSE``) carry the request tree's
        ``traceId`` and go to the control that OWNS the tree, its opener
        connection first. Engine-level events go to every holder of a private
        engine (they are all the owner's) and to the ops stream of a shared one,
        except the status and task-lifecycle events every holder is entitled
        to, which each holder receives projected to its own view.

        Args:
            type: Event category for routing.
            message: Event payload.
            numbered: Called with the body once its continuum seq is final
                (it may be numbered again here, Step 4) and before anything
                is broadcast: a caller's state that names the seq (the trace
                analytics) is then current before any send can suspend.
            to_holders: Deliver it to every holder whose spec runs here, on a
                shared engine too: for an engine-level line that names no
                holder's data (a listener's restart notice).
            target_keys: Deliver it only to these controls of its recipients;
                none of them a recipient drops it.
            already_masked: Control keys whose output body was already scrubbed.
        """
        # Step 1: the identity every task-scoped body carries (project_id +
        # source, the run classification) so clients filter uniformly by body
        # fields; raw engine events arrive from the child without it. The
        # engine's identity is the default; each receiving control stamps its
        # own below
        body = message.get('body') if isinstance(message, dict) else None
        if isinstance(body, dict) and 'project_id' not in body:
            body['project_id'] = self.project_id
            body['source'] = self.source
        if isinstance(body, dict) and 'runKind' not in body:
            body['runKind'] = self._run_kind
            body['teamId'] = self.team_id
            body['userId'] = self.client_id
        if isinstance(body, dict):
            # The engine that emitted it (ALB seam 3) and the wire traceId: the
            # engine's bare counter becomes {nodeId}.{engineId}.{n} here, the
            # one place its events leave the task process (plan 7.4)
            body['engineKey'] = self.engine_key
            if isinstance(body.get('traceId'), int):
                body['traceId'] = self.trace_ref(body['traceId'])

        # Step 2: who receives it (a lifecycle event's action decides which of them take it, _takes_lifecycle)
        event_name = message.get('event', '') if isinstance(message, dict) else ''
        action = body.get('action') if isinstance(body, dict) else None
        event_body = body if isinstance(body, dict) else {}
        # The tree's owner, looked up ONCE, here: routing accepts the event by it, and the steps below that
        # await (_resolve_run_logs) may cross the end of its post-close grace, after which a second lookup
        # finds no owner. Its component map, its stream (_left_run_log) and its trace level all come from
        # this one
        trace_id = event_body.get('traceId')
        owners = getattr(self._server, 'trace_owners', None)
        trace_owner = owners.owner(trace_id) if owners is not None and isinstance(trace_id, str) and trace_id else None
        if to_holders:
            targets = [(key, None, False) for key in self._holds if self._runs_here(key)]
        else:
            targets = self._route(type, event_name, event_body, owner=trace_owner)
        if target_keys is not None:
            targets = [t for t in targets if t[0] in target_keys]
            if not targets:
                return
        if not targets:
            self.stamp_log_event(message)
            self._run_numbered(numbered, body)
            await self._emit_ops(event_name, body)
            return

        captured_index_map = getattr(trace_owner, 'index_map', None) if event_name == 'apaevt_flow' else None

        # Step 3: the receiving controls' continua, opened BEFORE the event is
        # numbered: opening a restored continuum lifts the engine's logSeq
        # floor to its lastSeq + 1, so a seq assigned first could repeat one
        # that continuum already recorded. Another engine's writer resolved
        # here may close while a later step of the resolution awaits (its run
        # ended): an append to it would be dropped, so the resolution is taken
        # again until every writer is live or this engine's own. Nothing from
        # this check to the appends of Step 5 awaits
        for _pass in range(_RUN_LOG_RESOLVE_PASSES):
            writers = await self._resolve_run_logs(
                targets,
                body.get('traceId') if isinstance(body, dict) else None,
                owner=trace_owner,
                already_masked=already_masked,
                message=message,
                body=body,
            )
            if all(w is None or w.is_live or self._owns_writer(w) for w in writers.values()):
                break
        else:
            self.debug_message(
                f'The run logs of an event did not settle in {_RUN_LOG_RESOLVE_PASSES} passes: a writer that closed '
                'meanwhile drops its copy'
            )

        # Step 4: the continuum stamps, numbered above everything the receiving
        # continua recorded (another engine may append to a shared one while
        # this control drains). Idempotent: events stamped at ingress or at
        # their build site pass through unchanged, with one exception. An
        # event BUILT before its continuum was opened (build_event numbers at
        # once, and a new engine counts from 1) carries a seq the continuum
        # already recorded: the first status of every run of a restored
        # stream was written as seq 1, in the middle of a stream thousands
        # of events long, and a reader's seq-ordered search then lost it. It
        # is numbered again here, the delivery point, before any log or any
        # client has seen it
        # Above everything OFFERED to the continua, not only recorded: a
        # status a writer sampled away was still delivered under its seq, and
        # writerless deliveries or retired predecessors also leave their floor
        # on the continuum watermark (and _transferred_seq_floor).
        target_streams = [
            stream for key, _opener, _late in targets for stream in (self._stream_key_for(key),) if stream is not None
        ]
        transferred_floor = getattr(self, '_transferred_seq_floor', 0)
        recorded_through = max(
            (
                transferred_floor
                if isinstance(transferred_floor, int) and not isinstance(transferred_floor, bool)
                else 0,
                *(writer.last_offered_seq for writer in writers.values() if writer is not None),
                *(self._continuum_seq_watermark(stream) for stream in target_streams),
            ),
            default=0,
        )
        self.raise_log_seq_floor(recorded_through + 1)
        if (
            isinstance(body, dict)
            and isinstance(body.get('logSeq'), int)
            and not isinstance(body.get('logSeq'), bool)
            and body['logSeq'] <= recorded_through
        ):
            del body['logSeq']
        self.stamp_log_event(message)
        if isinstance(body, dict) and isinstance(body.get('logSeq'), int) and not isinstance(body.get('logSeq'), bool):
            emitted_seq = body['logSeq']
            for stream in target_streams:
                self._record_continuum_seq_watermark(stream, emitted_seq)
        # The caller's step that needs the FINAL seq, before anything below awaits
        self._run_numbered(numbered, body)

        # Step 5: one copy per receiving control, carrying its controlId (the
        # control's key string, ALB seam 3) and ITS identity, appended to THAT
        # control's run log, then delivered opener first. Every append happens
        # before the first await so no other engine's stamp interleaves
        deliveries = []
        trace_level = self._level_of_tree(body.get('traceId'), owner=trace_owner) if isinstance(body, dict) else None
        # Controls of one continuum share one writer: the stream records each
        # event (one logSeq) once, the first receiving control's copy
        recorded: set = set()
        for key, opener, late in targets:
            # The engine's lifecycle is the control's only while its spec runs
            # here: a restart that moved it during the awaits above recorded
            # its own end, so this engine's begin or end is neither appended
            # after it nor delivered. No await separates this check from the
            # append, so the run log keeps the restart's order
            if event_name == 'apaevt_task' and not self._takes_lifecycle(key, action):
                continue
            copy = {**body, 'controlId': key} if isinstance(body, dict) else body
            writer = writers.get(key)
            if isinstance(copy, dict):
                self._stamp_control_identity(key, copy, ended=event_name == 'apaevt_task' and action == 'end')
                if late:
                    copy['late'] = True
                # The level its request ran at: one run serves requests at several
                if trace_level:
                    copy['traceLevel'] = trace_level
                if event_name == 'apaevt_status_update':
                    copy = self._project_status(key, copy)
                # The engine names components by stack index; this control's
                # copy, and its run log, name them as its user wrote them
                if event_name == 'apaevt_flow':
                    self._author_flow(key, copy, index_map=captured_index_map)
                # The run's chapter is per continuum: the receiving control's
                # run-begin marker, not the first holder's. A control that
                # keeps no run log has no chapter, so its copy names none (R63)
                if event_name == 'apaevt_task' and 'beginSeq' in copy:
                    if writer is not None:
                        copy['beginSeq'] = writer.chapter_begin_seq
                    else:
                        del copy['beginSeq']
            event = {**message, 'body': copy}
            # The copy names its own control: a shared engine names nobody, and
            # a private one names its starter, which one owner's other run
            # under another project id holding the engine is not
            self._name_control(key, event)
            # The control's copy and the stored copy, from one scan: each held value of the control ``***`` in the
            # copy it receives, sealed in place in the copy its run log keeps (run_log_seal). An ``output`` line
            # already scrubbed by ``mask_event`` for this control has no pipeline data to seal; ``writer.append``
            # escapes and stamps it.
            if key in already_masked and self._stamped_fields_clean(key, copy, event):
                stored = event
            else:
                event, stored = self._sealed_copies(key, writer, event)
            if writer is not None and id(writer) not in recorded:
                recorded.add(id(writer))
                # A shared engine's status record carries its receiving control's own counts and tokens: the
                # record says so (an additive ``shared`` stamp, on the logged copy only), so a reader that is not
                # that control's user is served it without them (F74, run_log_view)
                logged = stored
                if self.shared and event_name == 'apaevt_status_update' and isinstance(stored.get('body'), dict):
                    logged = {**stored, 'body': {**stored['body'], 'shared': True}}
                try:
                    writer.append(logged)
                except Exception as e:
                    self.debug_message(f'Run-log append failed for {key}: {e}')
            deliveries.append((key, opener, event))
        # Step 6: delivered. The engine's lifecycle is the control's only while
        # its spec runs here, as routed above: a restart that moved it off this
        # engine while the awaits above ran (and told its own end) drops it,
        # asked under the control's lifecycle lock, so its listeners never
        # hear this engine's begin after that end (R61)
        for key, opener, event in deliveries:
            delivers = (lambda held=key: self._takes_lifecycle(held, action)) if event_name == 'apaevt_task' else None
            await self._server.broadcast_task_event(
                event_type=type,
                key=key,
                event=event,
                opener=opener,
                delivers=delivers,
                engine=self if action == 'begin' else None,
            )

    async def _resolve_run_logs(
        self,
        targets: List[Tuple[Any, ...]],
        trace_id: Any = None,
        owner: Any = _LOOK_UP,
        *,
        already_masked: FrozenSet[str] = frozenset(),
        message: Any = None,
        body: Any = None,
    ) -> Dict[str, Optional[RunLogWriter]]:
        """
        The run-log writer of each receiving control, with the run-log key of each org its copy would be sealed for.

        One pass of ``_forward_task_event`` Step 3: each control's writer is
        resolved (opened on first use, or another engine's shared), then the
        org key a held value would be sealed under is read, before the event
        is numbered (only the first read in an org blocks). Both await, so a
        writer of another engine resolved early may have closed by the end.

        A pipe-tagged event of a tree its control opened before it took
        another identity records on the writer the control left
        (``_left_run_log``); every other on the control's own.

        Args:
            targets: The receiving controls, as ``_route`` gave them.
            trace_id: The event's wire ``traceId``, or None for an engine-level event.
            owner: The tree's owner as routing accepted the event, before these awaits (None for none);
                looked up here only when not given.
            already_masked: Control keys whose output body was already scrubbed.
            message: Event envelope (used to check whether stamped fields require sealing).
            body: Event body (used to check whether stamped fields require sealing).

        Returns:
            The writer per control key (None for a control that runs unlogged).
        """
        # Each control's continuum, opened before the event is numbered; a tree opened under the control's
        # earlier identity keeps the stream it opened on
        writers = {}
        for key, _opener, _late in targets:
            writer = await self._run_log_for(key)
            left = self._left_run_log(key, trace_id, owner=owner)
            writers[key] = left if left is not None else writer
        # The run-log key of each org a held value would be sealed for, read now, before the event is numbered:
        # nothing after Step 3 may await, or a later event could be appended first
        for key, _opener, _late in targets:
            writer = writers.get(key)
            if writer is not None and credential_scrub.holds_any([key]):
                org_id = writer.seal_scope[0]
                if org_id and run_log_seal.KEYS.cached(org_id) is None:
                    if key in already_masked and self._recipient_stamped_fields_clean(key, message, body):
                        continue
                    try:
                        await asyncio.to_thread(run_log_seal.KEYS.for_sealing, org_id)
                    except Exception as e:  # noqa: BLE001 - no key: the copies below are masked, not sealed
                        self.debug_message(f'The run-log key of org {org_id} could not be read: {e.__class__.__name__}')
        return writers

    def _sealed_copies(
        self, key: str, writer: Optional['RunLogWriter'], event: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        ``(the copy the control receives, the copy its run log stores)`` of one event, from one scan; never blocks.

        The server-to-client boundary for pipeline data: every held value of the receiving control reads ``***``
        in what it receives, and is sealed in place in what its run log stores (``run_log_seal.seal_copies``,
        under the org's run-log key read before the event was numbered), so replay gets the real value back. A
        control holding nothing gets the event as it is; the writer escapes and stamps the stored copy itself.
        Without a run-log key (no keyring, no org) the stored copy is the masked one: the value is not kept.

        Args:
            key: The receiving control's registry key.
            writer: Its run-log writer, or None.
            event: Its copy of the event.

        Returns:
            The two copies (the same object twice when the control holds nothing).
        """
        forms = credential_scrub.held_forms([key])
        if not forms:
            return event, event
        org_id, stream = writer.seal_scope if writer is not None else ('', '')
        sealing = run_log_seal.KEYS.cached(org_id) if org_id else None
        try:
            if sealing is None:
                masked = credential_scrub.mask_strings(event, [key])
                masked = masked if isinstance(masked, dict) else {**event, 'body': credential_scrub.WITHHELD}
                return masked, masked
            generation, seal_key = sealing
            aad = run_log_seal.associated_data(org_id, stream)
            client, stored = run_log_seal.seal_copies(
                event, forms, lambda text: run_log_seal.seal_token(generation, seal_key, aad, text)
            )
            stored[run_log_seal.SEAL_STAMP] = run_log_seal.SEAL_VERSION
            return client, stored
        except Exception as e:
            # Nothing that could not be masked goes out or is stored as it was
            warning(
                f'Engine "{self.engine_key}" withheld an event of {key} '
                f'({credential_scrub.MASKING_FAILED}: {type(e).__name__})'
            )
            withheld = {**event, 'body': credential_scrub.WITHHELD}
            return withheld, withheld

    def _stamp_control_identity(self, key: str, body: Dict[str, Any], *, ended: bool = False) -> None:
        """
        Stamp the receiving control's identity on its copy of an event.

        Two controls can share one engine under different project ids (the
        same graph, two names), so the engine's identity is only the default:
        the copy a control receives names THAT control's project, source and
        run classification, which is what its clients filter by.

        Args:
            key: The receiving control's registry key.
            body: The control's copy of the body, updated in place.
            ended: The event says the run ended: it names the version that did (``TaskControl.ended_body``).
        """
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return
        body['project_id'] = control.project_id or body.get('project_id')
        body['source'] = control.source or body.get('source')
        # The control's full address, rung and version: what a client matches
        # the run to its own pipeline by (project and source are not unique)
        body.update(control.run_identity())
        if ended:
            body.update(control.ended_body(body))
        body['runKind'] = control.run_kind or body.get('runKind')
        if control.teamId:
            body['teamId'] = control.teamId
        if control.userId:
            body['userId'] = control.userId
        # The publication's audience (plan 2.5): what a deployment row's
        # teamId carries, so a client matches its row's events without
        # parsing either
        if control.audience:
            body['audience'] = control.audience

    def _name_control(self, key: str, event: Dict[str, Any]) -> None:
        """
        Name the receiving control on its copy of an engine's event.

        An engine's own events carry the engine's id and, in lifecycle
        bodies, its project and task name: a shared engine's id is a label
        of its key, and a private engine's are its starting control's, while
        one owner's runs of one shape under other project ids hold the same
        engine. So each holder's copy carries that holder's own address,
        project and pipeline name, and never a value another holder supplied.

        Args:
            key: The receiving control's registry key.
            event: The control's copy of the event, updated in place.
        """
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return
        # The DAP builder carries the correlation id in the body as __id
        body = event.get('body')
        if isinstance(body, dict):
            if '__id' in body:
                body['__id'] = control.id
            if 'projectId' in body:
                body['projectId'] = control.project_id
            if 'name' in body:
                body['name'] = control.display_name

    def _author_flow(self, key: str, body: Dict[str, Any], *, index_map: Optional[IndexMap] = None) -> None:
        """
        Translate a flow event's stack indexes to the receiving control's author ids (C.23).

        Args:
            key: The receiving control's registry key.
            body: The control's copy of the ``apaevt_flow`` body, updated in place.
            index_map: Component map captured at route acceptance, preserving the original
                pipeline's ids even if run-log resolution crosses the grace deadline.
        """
        # Step 1: the receiving control; one gone meanwhile gets nothing translated
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return
        # Step 2: named as the pipeline this engine's request opened under, which a restart may since have replaced
        if index_map is None:
            trace_id = body.get('traceId')
            owners = getattr(self._server, 'trace_owners', None)
            owner = owners.owner(trace_id) if owners is not None and isinstance(trace_id, str) and trace_id else None
            index_map = getattr(owner, 'index_map', None) if owner is not None else None
        if index_map is not None:
            control.author_flow(body, self, index_map=index_map)
        else:
            control.author_flow(body, self)

    @property
    def index_map(self) -> IndexMap:
        """
        Author id <-> stack index of the pipeline this engine runs: its first starter's ids (C.23).

        A control's ids may differ from the engine's for the same shape; the
        stack index is what they share. Written with the task file
        (``_build_task``) and rebuilt from the engine's pipeline otherwise.
        """
        if self._index_cache is None:
            pipeline = self._pipeline or {}
            self._index_cache = index_map_of(pipeline, pipeline.get('source') or self.source)
        return self._index_cache

    def _takes_lifecycle(self, key: str, action: Optional[str]) -> bool:
        """
        Whether the control ``key`` takes this engine's lifecycle event ``action`` (R222).

        A ``begin`` reaches a control whose spec runs here (``_runs_here``). An
        ``end`` reaches the control whose run here its listeners heard begin
        (``TaskControl.run_engine``) and were not yet told ended, even once a
        request moved its hold to a successor: that run ended here. A control
        a restart moved off this engine was told its own end, so this one
        does not reach it. A control that heard no begin yet is judged by
        where its spec runs.

        Args:
            key: A control's registry key.
            action: The event's ``action``.

        Returns:
            True when the control takes the event.
        """
        if action != 'end':
            return self._runs_here(key)
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return False
        if control.run_engine is None:
            return self._runs_here(key)
        return control.run_engine is self and not control.run_ended

    def _runs_here(self, key: str) -> bool:
        """
        Whether the control ``key`` runs its spec on this engine: it holds it, and not only to finish requests.

        Args:
            key: A control's registry key.

        Returns:
            True for a holder whose spec runs here; False for a control that
            let go of this engine or only drains it.
        """
        return key in self._holds and not self._finishing_only(key)

    def _finishing_only(self, key: str) -> bool:
        """
        Whether the holder ``key`` holds this engine only to finish requests opened before its spec moved.

        Args:
            key: A holder's registry key.

        Returns:
            True for a control draining this engine; False for any other
            holder, and for a key the server no longer knows.
        """
        try:
            return self._server.control_by_key(key).finishing_on(self) is True
        except Exception:
            # A key the server no longer knows is a plain holder until it goes
            return False

    async def report_to_owner(
        self,
        control_key: Optional[str],
        message: str,
        trace_id: str = '',
        *,
        server: Any = None,
    ) -> None:
        """
        Record an owner-scoped error on a private engine's status and forward console output to the owning control.

        Best-effort: never raises, never mutates a shared engine's engine-level status, and never routes to
        another holder or to the ops stream.
        """
        if (
            not message
            or not control_key
            or getattr(self, '_is_terminating', False)
            or not callable(getattr(self, '_forward_task_event', None))
            or not callable(getattr(self, 'build_event', None))
        ):
            return
        try:
            shared = bool(getattr(self, 'shared', False))
            holds = getattr(self, '_holds', ())
            srv = server if server is not None else getattr(self, '_server', None)
            owners = getattr(srv, 'trace_owners', None)
            owner = owners.owner(trace_id) if (trace_id and owners is not None) else None
            owns_trace = bool(
                owner is not None
                and owner.control_key == control_key
                and owner.control_key in holds
                and not getattr(owner, 'late', False)
            )

            if not shared:
                if control_key not in holds:
                    return
                runs_here = self._runs_here(control_key)
                if runs_here:
                    status = getattr(self, '_status', None)
                    if status is not None and isinstance(getattr(status, 'errors', None), list):
                        status.errors.append(cap_status_message(message))
                        if len(status.errors) > CONST_STATUS_HISTORY_LIMIT:
                            status.errors = status.errors[-CONST_STATUS_HISTORY_LIMIT:]
                        self._status_updated = True
                can_route = owns_trace or runs_here
            else:
                can_route = owns_trace

            if can_route:
                body: Dict[str, Any] = {'category': 'console', 'output': f'{message}\n'}
                if owns_trace:
                    body['traceId'] = trace_id
                await self._forward_task_event(EVENT_TYPE.OUTPUT, self.build_event('output', body=body))
        except Exception as exc:
            debug(f'Task {getattr(self, "id", "?")}: owner error report failed: {type(exc).__name__}')

    def _route(self, type: EVENT_TYPE, event_name: str, body: Dict[str, Any], owner: Any = _LOOK_UP) -> List[tuple]:
        """
        The controls an event is delivered to, as ``(control_key, opener_conn_id, late)``.

        Args:
            type: The event category.
            event_name: The DAP event name.
            body: The event body (``traceId`` when pipe-tagged).
            owner: The tree's owner, as the caller looked it up (None for none); looked up here when not given.

        Returns:
            Empty when the event belongs to the ops stream.
        """
        # A control whose spec moved to another engine holds this one only
        # while its own requests finish here: their pipe events still reach
        # it below, but the engine's own (its status, its lifecycle, its
        # output) describe an engine that is no longer the control's
        holders = [(key, None, False) for key in self._holds if self._runs_here(key)]
        # Status notes are platform-only on a shared engine even when stamped
        # with a request traceId (TaskControl.project_status scrubs notes to []).
        if self.shared and event_name == 'apaevt_status_user':
            return []
        trace_id = body.get('traceId')
        if isinstance(trace_id, str) and trace_id:
            # Step 1: a pipe-tagged event goes to the tree's owner, the opener first.
            # Inside the post-close grace, a late event from this engine's own tree
            # still reaches its owning control even after a promotion/restart moved
            # that control's hold onto another engine (R04-C04-07-b1).
            if owner is _LOOK_UP:
                owner = self._server.trace_owners.owner(trace_id)
            if owner is not None:
                if owner.control_key in self._holds or (owner.late and self._own_trace(trace_id) is not None):
                    return [(owner.control_key, owner.conn_id, owner.late)]
                return []
            # Step 2: a tree that belonged to a server-dispatched request or a
            # forgotten control never falls through to another holder; only an
            # engine-originated (never-claimed) tree on a private engine reaches
            # its holders (a scan source's own getPipe has no record).
            if self._is_server_trace(trace_id) or self._server.trace_owners.is_forgotten(trace_id):
                return []
            # Traced status notes without an active owner only fall back on a
            # self-driven private engine (single holder) so a released control's
            # late note never leaks into a sibling control's detail stream or log.
            if event_name == 'apaevt_status_user':
                return holders if (not self.shared and self.self_driven and len(holders) == 1) else []
            return holders if not self.shared else []
        # Step 3: engine-level. A private engine's output is its owner's. On a
        # shared engine only the status (projected per holder) and the task
        # lifecycle reach the holders; counts, errors, bare output and the
        # debugger channel are platform signal
        if not self.shared or type & (EVENT_TYPE.SUMMARY | EVENT_TYPE.TASK) or event_name == 'apaevt_status_update':
            return holders
        return []

    def _level_of_tree(self, trace_id: Any, owner: Any = _LOOK_UP) -> Optional[str]:
        """
        The trace level the request of a pipe-tagged event ran at.

        Args:
            trace_id: The event's wire traceId.
            owner: The tree's owner as routing accepted the event (None for none); looked up here when not given.

        Returns:
            The level its owner's request was claimed with; for a tree the engine started itself (a scan's), the
            level the engine was started with; None for a request that is no longer known, and for no tree.
        """
        if owner is _LOOK_UP:
            owner = self._server.trace_owners.owner(trace_id) if isinstance(trace_id, str) else None
        if owner is not None:
            return owner.trace_level or None
        number = self._own_trace(trace_id)
        if number is not None and number >= CONST_ENGINE_TRACE_BASE:
            return self._pipelineTraceLevel or 'none'
        return None

    async def _emit_ops(self, event_name: str, body: Any) -> None:
        """
        Put an engine-level event of a shared engine on the ops stream (``apaevt_ops``, plan 7.5).

        Args:
            event_name: The original DAP event name (``kind`` on the ops body).
            body: The original body.
        """
        ops_body = {
            **(body if isinstance(body, dict) else {'body': body}),
            'engineKey': self.engine_key,
            'kind': event_name,
        }
        # The ops stream is a client too, and is never stored: every holder's values read ``***`` in it, pipeline
        # data included (an engine-level line names no single owner, so every holder's apply)
        ops_body = credential_scrub.mask_strings(ops_body, self.masking_keys())
        if not isinstance(ops_body, dict):
            ops_body = {'body': credential_scrub.WITHHELD, 'engineKey': self.engine_key, 'kind': event_name}
        try:
            await self._server.broadcast_server_event(EVENT_TYPE.OPS, {'event': 'apaevt_ops', 'body': ops_body})
        except Exception as e:
            self.debug_message(f'Ops event delivery failed: {e}')

    async def _emit_listener_restart_notice(self, notice: Dict[str, Any]) -> None:
        """
        Route a listener restart notice to each holder's output/run log and, at the cap, to OPS; status as below.

        The notice names only the engine's restart delay or count, no holder's data, so on a shared engine each
        holder gets it too: the output line on its own control, and the text in its status (``status``, and at the
        cap ``exitMessage``), which a shared engine's projection otherwise blanks (``TaskControl.project_status``).
        A private engine's owner gets the output line; its status keeps the engine's own text while the restart is
        only scheduled and carries the notice once the cap is reached.

        Args:
            notice: Notice dict returned by ``TaskServer._schedule_listener_restart``.
        """
        owner_message = notice.get('owner_message')
        if owner_message:
            self.listener_restart_notice = {'message': owner_message, 'capped': bool(notice.get('capped'))}
        if owner_message and any(self._runs_here(k) for k in self._holds):
            try:
                await self._forward_task_event(
                    EVENT_TYPE.OUTPUT,
                    self.build_event('output', body={'category': 'console', 'output': f'{owner_message}\n'}),
                    to_holders=True,
                )
            except Exception as e:
                self.debug_message(f'Listener restart output event failed: {e}')
        if notice.get('capped'):
            await self._emit_ops(
                'listener_restart_stopped',
                {
                    'level': 'warning',
                    'message': notice.get('ops_message') or owner_message or '',
                    'restarts': notice.get('restarts'),
                },
            )

    async def _refuse_frame(self, frame: str, detail: str) -> None:
        """
        Report a line from the engine's output that was refused, at warning, on the server log and the ops stream.

        Node code runs inside the engine process and can print any line. A
        line claiming what only the engine itself may say is dropped; the
        holders hear nothing of it and the platform hears of it, naming the
        engine.

        Node code can print refused lines as fast as it likes, so they are
        reported at a bounded rate per kind: the first at once, then at most
        one summary per CONST_FRAME_REFUSAL_REPORT_SECONDS carrying how many
        were refused since the last report. A burst followed by silence still
        gets its summary, once the window ends.

        Args:
            frame: What was refused (``exit``, ``traceId``), the ``frame`` field of the ops body.
            detail: What the line was, for the message.
        """
        # Step 1: this kind's reporting state on this engine
        now = time.monotonic()
        reports = self._refusal_reports
        state = reports.get(frame)

        # Step 2: the first refusal of a quiet window is reported at once. A
        # summary still writing keeps the state, however long its write takes:
        # replacing it would leave that summary where no teardown finds it
        writing = state is not None and state['timer'] is not None and not state['timer'].done()
        if state is None or (
            not writing and not state['pending'] and now - state['at'] >= CONST_FRAME_REFUSAL_REPORT_SECONDS
        ):
            reports[frame] = {'at': now, 'pending': 0, 'last': detail, 'timer': None}
            await self._report_refusals(frame, detail, 1)
            return

        # Step 3: any other is counted, and one summary is due when the window
        # ends. Not once the run is being torn down: its summaries are already
        # cancelled, and the reader can still deliver lines while the teardown
        # waits for the exit; a summary started then would outlive the run
        state['pending'] += 1
        state['last'] = detail
        if self._is_terminating:
            return
        if state['timer'] is None or state['timer'].done():
            delay = max(0.0, state['at'] + CONST_FRAME_REFUSAL_REPORT_SECONDS - now)
            state['timer'] = asyncio.create_task(self._report_pending_refusals(frame, delay))

    async def _report_pending_refusals(self, frame: str, delay: float) -> None:
        """
        Report, once the window ends, how many lines of one kind were refused since the last report.

        The summary stays registered (the state's ``timer``) until its report
        is written, so a teardown in the meantime still finds it, cancels it
        and waits for it. Lines refused while it reports are counted and, once
        it is done, due in the next window's summary.

        Args:
            frame: The kind of line.
            delay: Seconds until the window ends.
        """
        await asyncio.sleep(delay)
        state = self._refusal_reports.get(frame)
        try:
            if state and state['pending']:
                count, detail = state['pending'], state['last']
                state.update(pending=0, at=time.monotonic())
                await self._report_refusals(frame, detail, count)
        finally:
            # This summary is done: unless a teardown cleared the state, it lets
            # go of its place, and lines refused while it reported are due next
            if (
                state is not None
                and self._refusal_reports.get(frame) is state
                and state['timer'] is asyncio.current_task()
            ):
                state['timer'] = None
                if state['pending']:
                    delay = max(0.0, state['at'] + CONST_FRAME_REFUSAL_REPORT_SECONDS - time.monotonic())
                    state['timer'] = asyncio.create_task(self._report_pending_refusals(frame, delay))

    async def _cancel_refusal_reports(self) -> None:
        """Cancel every summary still due for refused output lines, and wait for each task to end."""
        timers = [state['timer'] for state in self._refusal_reports.values() if state.get('timer') is not None]
        self._refusal_reports.clear()
        for timer in timers:
            timer.cancel()
        for timer in timers:
            # A summary that already failed (its ops write raising) is logged and let go:
            # the teardown it runs in always completes
            try:
                await timer
            except asyncio.CancelledError:
                pass
            except Exception as e:
                self.debug_message(f'A refused-line summary failed before the teardown: {e}')

    async def _report_refusals(self, frame: str, detail: str, count: int) -> None:
        """
        Write one refusal report: a warning on the server log and a ``frame_refused`` ops line naming the engine.

        Args:
            frame: The kind of line.
            detail: What the last such line was, for the message.
            count: How many lines this report covers.
        """
        text = f'Engine "{self.engine_key}" refused {detail}'
        if count > 1:
            text += f' ({count} lines of this kind refused since the last report)'
        warning(text)
        await self._emit_ops('frame_refused', {'level': 'warning', 'frame': frame, 'count': count, 'message': text})

    async def _record_failure(self, stop_reason: Optional[str], start_failed: bool) -> None:
        """
        Write a shared engine's failure to the deployment history of each control that held it (deployment_failures).

        The kind follows the end's own classification (``holder_exit_text``): a crash, a start that never confirmed
        running, or a non-zero exit after running. A requested stop or a ttl end is no failure and writes nothing, nor
        does an end while the server stops: it cannot be told from one the stop caused. Best-effort: nothing here stops
        the teardown.

        Args:
            stop_reason: Why a stop was requested, or None for an end nobody asked for.
            start_failed: The engine never confirmed running.
        """
        if stop_reason is not None or self._server.is_stopping() is True:
            return
        if self._crash:
            kind, sentence = deployment_failures.KIND_STOPPED_UNEXPECTEDLY, SHARED_EXIT_CRASHED
        elif start_failed or self.state is EngineState.FAILED:
            kind, sentence = deployment_failures.KIND_FAILED_TO_START, SHARED_EXIT_START_FAILED
        elif self._status.exitCode:
            kind, sentence = deployment_failures.KIND_EXITED_WITH_ERROR, SHARED_EXIT_STOPPED
        else:
            return
        try:
            # The holders at the end, and the one that started the engine; a control already gone is left out
            controls = []
            for key in dict.fromkeys([*self._holds, *self._run_logs]):
                try:
                    controls.append(self._server.control_by_key(key))
                except Exception:
                    continue
            starter = None
            if self._first_holder:
                try:
                    starter = self._server.control_by_key(self._first_holder)
                except Exception:
                    starter = None
            from ai.account import account

            crash_signal = credential_scrub.mask_strings(self._crash, self.masking_keys()) if self._crash else ''
            await deployment_failures.record_engine_end(
                account,
                controls,
                kind,
                sentence,
                self._status.exitMessage or '',
                starter,
                **({'signal': crash_signal} if crash_signal else {}),
            )
        except Exception as e:
            self.debug_message(f'Failure record not written: {e}')

    def _record_node_start(
        self, control_key: Any, failed: Dict[str, Any], keys: List[str], stamp: Optional[Dict[str, Any]] = None
    ) -> None:
        """
        Record, in the background, that a node of a published pipe could not start for a request (best effort).

        Args:
            control_key: The control the request came through, as the server stamped it.
            failed: The engine's mark of the start: ``{node, text}``.
            keys: The controls whose handed-out credentials are masked in the text.
            stamp: The frame's ``_caller`` stamp: whose connection the node started on.
        """
        try:
            control = self._server.control_by_key(control_key)
        except Exception:
            return
        if getattr(control, 'deployment', None) is None:
            return
        from ai.account import account

        text = self._said_to_people(credential_scrub.mask(str(failed.get('text') or ''), keys))
        self._server._in_background(
            deployment_failures.record_node_start(account, control, text, stamp if isinstance(stamp, dict) else None),
            'record of a node that could not start',
        )

    def holder_exit_text(self, default: str = '') -> str:
        """
        The engine's exit text as a holder reads it: its run log's end, and a waiting request's error.

        A private engine's text is its owner's own. A shared engine's names whatever it did last, which may be
        another holder's work, and a shared engine's holder does not own its pipe even when it is the only one, so
        its holders read a fixed sentence for how the engine ended, as ``_terminated`` classified it: a requested
        stop, a crash, a start that never confirmed running (a node that could not load, a start that raised), or
        any other end. The real text goes to the ops stream only, at the engine's end. A live status update is
        scrubbed the same way (``TaskControl.project_status``).

        Args:
            default: The text when the engine left none (private engines only).

        Returns:
            The text.
        """
        if not self.shared:
            return self._status.exitMessage or default
        # The teardown's settled reading once the end was torn down; the live stop before it
        stop_reason = self._ended_stop[0] if self._ended_stop else self._stop_reason
        if stop_reason is not None:
            return SHARED_EXIT_STOPPED
        if self._crash:
            return SHARED_EXIT_CRASHED
        if self._start_failed or self.state is EngineState.FAILED:
            # A node that is no source is the same in every holder's pipeline; the component's id is each holder's own
            return self._node_no_source if self._engine_said and self._node_no_source else SHARED_EXIT_START_FAILED
        return SHARED_EXIT_STOPPED

    @property
    def multi_holder(self) -> bool:
        """True once more than one control has held this engine launch."""
        return bool(getattr(self, '_multi_holder', False) or len(getattr(self, '_holds', ())) > 1)

    def _project_status(self, key: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """
        The status body the control ``key`` may see (its own counts on a shared engine, the availability always).

        Args:
            key: The receiving control's registry key.
            body: The engine's status body.

        Returns:
            The projected body (the engine's when the control cannot be resolved).
        """
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return body
        # A shared engine's holder sees its own share of the tokens (R107); every holder, the engine's owner
        # included, sees only its own control's measured counts (R520). The requests in flight are this
        # engine's too: the control may have moved to another engine while the status waited to go out
        multi = self.multi_holder
        isolate = self.shared or multi
        kwargs: Dict[str, Any] = {
            'tokens': self.control_tokens(key) if isolate else None,
            'advisory': control.own_advisory(),
            'in_flight': self.control_in_flight(key) if isolate else None,
            'notes': self.notes_for_control(key, body['notes'])
            if not self.shared and isinstance(body.get('notes'), list)
            else None,
        }
        if multi:
            kwargs['multi_holder'] = True
        return control.project_status(body, self.shared, **kwargs)

    def _stream_key_for(self, key: str) -> Optional[str]:
        """The run-log continuum key for control ``key`` as its identity is now (``_stream_of``), or None."""
        stream = self._stream_of(key)
        return stream[0] if stream is not None else None

    def _watermark_store(self) -> Optional[Dict[str, int]]:
        """Return the server-wide per-continuum delivered logSeq watermark map, creating it lazily."""
        server = getattr(self, '_server', None)
        if server is None:
            return None
        watermarks = getattr(server, '_continuum_seq_watermarks', None)
        if not isinstance(watermarks, dict):
            watermarks = {}
            try:
                server._continuum_seq_watermarks = watermarks
            except Exception:
                return None
        return watermarks

    def _continuum_seq_watermark(self, stream: Optional[str]) -> int:
        """Highest logSeq known delivered on ``stream`` in this server process, including writerless runs."""
        if not stream:
            return 0
        watermarks = self._watermark_store()
        if watermarks is None:
            return 0
        val = watermarks.get(stream, 0)
        return val if isinstance(val, int) and not isinstance(val, bool) else 0

    def _record_continuum_seq_watermark(self, stream: Optional[str], seq: int) -> None:
        """Advance ``stream``'s monotonic delivered logSeq watermark to at least ``seq``."""
        if not stream or not isinstance(seq, int) or isinstance(seq, bool) or seq <= 0:
            return
        watermarks = self._watermark_store()
        if watermarks is None:
            return
        prev = watermarks.get(stream, 0)
        if not isinstance(prev, int) or isinstance(prev, bool) or seq > prev:
            watermarks[stream] = seq

    def _transfer_writer_seq_floor(self, writer: Any, stream: Optional[str] = None) -> int:
        """Raise this engine's logSeq floor and continuum watermark above every seq offered to or recorded by ``writer``."""
        offered = getattr(writer, 'last_offered_seq', 0)
        last = getattr(writer, 'last_seq', 0)
        floor = max(
            offered if isinstance(offered, int) and not isinstance(offered, bool) else 0,
            last if isinstance(last, int) and not isinstance(last, bool) else 0,
        )
        stream_key = stream or getattr(writer, 'key', None)
        if floor > 0:
            if isinstance(stream_key, str) and stream_key:
                self._record_continuum_seq_watermark(stream_key, floor)
            prev_transferred = getattr(self, '_transferred_seq_floor', 0)
            if not isinstance(prev_transferred, int) or isinstance(prev_transferred, bool) or floor > prev_transferred:
                self._transferred_seq_floor = floor
            self.raise_log_seq_floor(floor + 1)
        return floor

    async def _handoff_draining_writers(self, key: str, stream: str, failed_writers: set) -> List[RunLogWriter]:
        """
        Close any purely-draining engine's writer on ``stream`` before a new engine opens its chapter.

        Called by an active (``_runs_here(key)``) engine under ``_run_log_handoff_lock(stream)``
        and OUTSIDE any engine's ``_run_log_open_lock``. Processes one draining
        engine at a time so an exception or cancellation cannot orphan later
        drains; if closing fails or cancels before ``old_writer`` closes, the
        old engine's ``_run_logs`` entry is restored so teardown still closes it.

        External writers that are already being closed by another engine's
        teardown are NOT awaited while holding ``_run_log_handoff_lock(stream)``
        (which would deadlock if that teardown calls ``_run_log_for``); instead
        they are returned so the caller releases the handoff lock first and
        awaits them outside it.
        """
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return []

        wait_outside: List[RunLogWriter] = []
        seen_engines: set = set()
        candidate_engines: List['TaskEngine'] = []

        for drain in list(getattr(control, 'draining', ()) or ()):
            old_engine = getattr(drain, 'engine', None)
            if old_engine is not None and old_engine is not self and id(old_engine) not in seen_engines:
                seen_engines.add(id(old_engine))
                candidate_engines.append(old_engine)

        # Also check the stream's currently registered live writer's owner engine
        # in case a shared engine's drain settled before the new engine started.
        live = run_log.WRITERS.get(stream)
        if live is not None and live not in self._run_logs.values():
            owner_ref = getattr(live, '_owner_engine_ref', None)
            owner_engine = owner_ref() if callable(owner_ref) else None
            if owner_engine is not None and owner_engine is not self and id(owner_engine) not in seen_engines:
                seen_engines.add(id(owner_engine))
                candidate_engines.append(owner_engine)

        for old_engine in candidate_engines:
            old_lock = getattr(old_engine, '_run_log_open_lock', None)
            if old_lock is None:
                continue
            # Close one draining writer at a time while keeping it owned in
            # old_logs until close finishes (so concurrent teardown or
            # cancellation while waiting on the writer's lock never orphans a
            # live writer in run_log.WRITERS).
            while True:
                target_writer = None
                target_owners: List[str] = []
                prev_ending = False
                async with old_lock:
                    old_logs = getattr(old_engine, '_run_logs', None)
                    if not isinstance(old_logs, dict):
                        break
                    # Preserve the writer if ANY active holder on old_engine
                    # (including one in _holds not yet in _run_logs) uses this stream.
                    if any(
                        old_engine._runs_here(h) and old_engine._stream_key_for(h) == stream
                        for h in list(getattr(old_engine, '_holds', ()))
                    ):
                        break
                    for w in old_logs.values():
                        if getattr(w, 'key', None) == stream and id(w) not in failed_writers:
                            owners = [k for k, lw in old_logs.items() if lw is w]
                            if not owners or any(old_engine._runs_here(k) for k in owners):
                                continue
                            if (
                                getattr(old_engine, '_run_logs_ending', False)
                                or getattr(old_engine, '_is_terminating', False)
                                or getattr(w, 'is_ending', False)
                            ):
                                if w not in wait_outside:
                                    wait_outside.append(w)
                                break
                            target_writer = w
                            target_owners = owners
                            prev_ending = bool(getattr(w, 'is_ending', False))
                            mark_ending = getattr(w, 'mark_ending', None)
                            if callable(mark_ending):
                                mark_ending()
                            break
                if target_writer is None:
                    break

                end_run = getattr(target_writer, 'end_run', None)
                try:
                    durable = (
                        await asyncio.wait_for(
                            end_run('cancelled', '', reason='restart'),
                            CONST_CANCEL_WAIT_TIMEOUT_SECONDS,
                        )
                        if callable(end_run)
                        else True
                    )
                except BaseException as exc:
                    failed_writers.add(id(target_writer))
                    # Writer stayed in old_logs during close; if it is still live
                    # (e.g., cancelled or timed out before acquiring the writer lock),
                    # restore its ending flag unless old_engine teardown now owns it.
                    if getattr(target_writer, 'is_live', False):
                        if not prev_ending and not (
                            getattr(old_engine, '_run_logs_ending', False)
                            or getattr(old_engine, '_is_terminating', False)
                        ):
                            if hasattr(target_writer, '_ending'):
                                target_writer._ending = False
                            elif 'is_ending' in getattr(target_writer, '__dict__', {}):
                                target_writer.is_ending = False
                    else:
                        # end_run closed and tore down the writer before failing/timing out;
                        # preserve its sequence floor on this successor, drop the retired
                        # writer from old_logs, and record the handoff so old_engine cannot
                        # reopen a rival chapter if our open later fails.
                        self._transfer_writer_seq_floor(target_writer, stream)
                        old_logs = getattr(old_engine, '_run_logs', None)
                        if isinstance(old_logs, dict):
                            for owner_key in target_owners:
                                if old_logs.get(owner_key) is target_writer:
                                    old_logs.pop(owner_key, None)
                                    getattr(old_engine, '_run_log_streams', {}).pop(owner_key, None)
                        handed_off = getattr(old_engine, '_run_log_handed_off', None)
                        if handed_off is None:
                            handed_off = set()
                            old_engine._run_log_handed_off = handed_off
                        handed_off.update(target_owners)
                    if not isinstance(exc, Exception):
                        raise
                    if isinstance(exc, asyncio.TimeoutError):
                        self.debug_message(
                            f'Draining run-log handoff close timed out after '
                            f'{CONST_CANCEL_WAIT_TIMEOUT_SECONDS:g}s for {key}'
                        )
                    else:
                        self.debug_message(f'Draining run-log handoff close failed for {key}: {exc}')
                    break
                else:
                    if durable is False:
                        self.debug_message(
                            f'Draining run-log handoff retired writer for {key} without durable '
                            'tail/catalog upload; same-process recovery retains the spooled chapter '
                            'until storage accepts it'
                        )
                    # Only transfer ownership once the writer is actually retired.
                    if not getattr(target_writer, 'is_live', False):
                        self._transfer_writer_seq_floor(target_writer, stream)
                        async with old_lock:
                            old_logs = getattr(old_engine, '_run_logs', None)
                            if isinstance(old_logs, dict):
                                for owner_key in target_owners:
                                    if old_logs.get(owner_key) is target_writer:
                                        old_logs.pop(owner_key, None)
                                        getattr(old_engine, '_run_log_streams', {}).pop(owner_key, None)
                        handed_off = getattr(old_engine, '_run_log_handed_off', None)
                        if handed_off is None:
                            handed_off = set()
                            old_engine._run_log_handed_off = handed_off
                        handed_off.update(target_owners)
                    else:
                        failed_writers.add(id(target_writer))
                        break

        # Sibling case (e.g., ttl/idle stop overlapping a new engine start): if
        # another engine's writer on this stream is already marked ending and
        # not one that failed in this call, wait for it OUTSIDE the handoff lock.
        live = run_log.WRITERS.get(stream)
        if (
            live is not None
            and id(live) not in failed_writers
            and live not in self._run_logs.values()
            and getattr(live, 'is_ending', False)
            and live not in wait_outside
        ):
            wait_outside.append(live)

        return wait_outside

    async def _run_log_for(self, key: str) -> Optional[RunLogWriter]:
        """
        The run-log writer of the control ``key``, opened on first use (``_find_run_log``).

        The version moves the control made while its log was closed are written to it first
        (``run_log.record_moves``).

        Args:
            key: The control's registry key.

        Returns:
            The writer, or None (``_find_run_log``).
        """
        writer = await self._find_run_log(key)
        if writer is not None:
            try:
                control = self._server.control_by_key(key)
            except Exception:
                control = None
            if getattr(control, 'unlogged_moves', None):
                run_log.record_moves(control, writer)
        return writer

    async def _find_run_log(self, key: str) -> Optional[RunLogWriter]:
        """
        The run-log writer of the control ``key``, opened on first use.

        Args:
            key: The control's registry key.

        The writer is the one of the control's stream as its identity is now:
        a control that took another identity in place since its writer was
        taken (a publication's run become its caller's sent run) leaves that
        writer to the request trees opened before (``_left_run_log``) and
        takes the writer of its new stream. This engine's own writer and
        another engine's alike: each is recorded with the stream it was taken
        for, read with the identity it was found or built from, so a move
        while it opened, or while another engine's open was waited for, is
        seen as soon as the take returns.

        Returns:
            The writer; or None when it could not be opened (not retried),
            when this engine's teardown has started ending its writers (the
            event belongs to a run that ended, so nothing more is recorded or
            opened), or when this engine's own writer of the control's stream
            is no longer open.
        """
        if self._run_logs_ending:
            return None
        # Fast path for an active (non-draining) engine that already holds a
        # live writer of its own for the stream the control still names: no
        # handoff can take it away. A control whose stream identity moved goes
        # the long way, where its writer is left (_leave_moved_stream)
        existing = self._run_logs.get(key)
        if existing is not None and existing.is_live and self._runs_here(key) and not self._stream_moved(key):
            return existing

        stream = self._stream_key_for(key)
        failed_writers: set = set()
        for _attempt in range(2):
            wait_outside: List[RunLogWriter] = []
            handoff_cm = _run_log_handoff_lock(stream) if stream is not None else contextlib.nullcontext()
            async with handoff_cm:
                if self._run_logs_ending:
                    return None
                # If this is the new active engine for ``key`` and has no writer yet,
                # cleanly close any purely-draining old engine's writer first so the
                # new run opens its own chapter with its own beginSeq (R14-C04-06-b1).
                if (
                    stream is not None
                    and self._runs_here(key)
                    and self._run_logs.get(key) is None
                    and key not in self._run_log_failed
                ):
                    wait_outside = await self._handoff_draining_writers(key, stream, failed_writers)
                    if not (wait_outside and _attempt == 0):
                        # Otherwise the handoff lock is released BEFORE awaiting external
                        # teardown, so the tearing-down engine cannot deadlock on it
                        wait_outside = []

                if not wait_outside:
                    # Under the open lock, with the map re-read inside it: the first
                    # forward for a new control opens its writer, overlapping ones reuse it
                    async with self._run_log_open_lock:
                        # The teardown is ending this engine's writers, or has: any writer
                        # opened now would outlive that end loop and never be ended, on any
                        # stream, and one already ended records nothing more
                        if self._run_logs_ending:
                            return None
                        # A pass whose take awaited while the control moved leaves what it took and
                        # takes again; each further pass needs another move during its own take
                        while True:
                            # A control whose stream identity moved leaves its writer to the trees
                            # opened under the old one
                            self._leave_moved_stream(key)
                            # The floor of the stream this pass takes, which a move may have changed since the
                            # last: a writer opened on it never issues a logSeq its subscribers already saw
                            # (raise_log_seq_floor only goes up, so a pass on the same stream changes nothing)
                            watermark = self._continuum_seq_watermark(self._stream_key_for(key))
                            if watermark > 0:
                                self.raise_log_seq_floor(watermark + 1)
                            writer = self._run_logs.get(key)
                            if writer is not None or key in self._run_log_failed:
                                return writer
                            # The engine a dormant control held may still have its
                            # writer open on the continuum while this one starts: append
                            # through it rather than open a competitor (one writer per
                            # stream); this engine's own writer opens once that has closed
                            taken = await self._shared_run_log(key)
                            if taken is not None:
                                writer, taken_stream = taken
                                # This engine's own writer of the SAME stream (opened for
                                # another control of it) is this control's too while it is
                                # open or opening. One that is no longer open (a server
                                # stop closed it, end_live_runs) records nothing, and no
                                # competitor is opened on its stream beside it. Writers on
                                # other streams are covered by the ending flag above
                                if self._owns_writer(writer):
                                    if not (writer.is_live or writer.is_opening):
                                        return None
                                    self._run_logs[key] = writer
                                    self._run_logs_borrowed.pop(key, None)
                                else:
                                    # Another engine's stays that engine's to end; it is found again on
                                    # the next event, and kept here only for the trees this control
                                    # opens before a move
                                    self._run_logs_borrowed[key] = writer
                                self._run_log_streams[key] = taken_stream
                            else:
                                # If this draining engine already handed its writer off to a
                                # newer engine whose open failed, do not open a fresh chapter
                                # on the draining engine. An active rejoin (_runs_here(key))
                                # may still open its own chapter normally.
                                if not self._runs_here(key) and key in getattr(self, '_run_log_handed_off', ()):
                                    return None
                                writer = await self._open_run_log(key)
                                if writer is None:
                                    return None
                                handed_off = getattr(self, '_run_log_handed_off', None)
                                if isinstance(handed_off, set):
                                    handed_off.discard(key)
                            # The control kept the identity the writer was taken for: it is the control's
                            if not self._leave_moved_stream(key):
                                return writer

            # Wait outside the handoff lock (bounded) for external teardown to finish.
            for ext_writer in wait_outside:
                wait_ended = getattr(ext_writer, 'wait_ended', None)
                if callable(wait_ended):
                    try:
                        await asyncio.wait_for(wait_ended(), CONST_CANCEL_WAIT_TIMEOUT_SECONDS)
                    except (asyncio.TimeoutError, Exception):
                        failed_writers.add(id(ext_writer))
                    if not getattr(ext_writer, 'is_live', False):
                        self._transfer_writer_seq_floor(ext_writer, stream)
        return None

    def _stream_of(self, key: str) -> Optional[Tuple[str, str]]:
        """
        ``(stream key, audience)`` of the control ``key`` as its identity is now, or None when it names no stream.

        Args:
            key: The control's registry key.

        Returns:
            Its continuum's registry key (``run_log.continuum_key``) and the audience of the publication it serves
            through (``''`` for a sent pipeline's run); None for a control the server no longer knows or whose
            identity is not string-shaped.
        """
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return None
        return self._stream_named(control)

    def _stream_named(self, control: Any) -> Optional[Tuple[str, str]]:
        """
        ``(stream key, audience)`` that ``control``'s identity names, read from it at once.

        Args:
            control: The control, as it is at this moment.

        Returns:
            Its continuum's registry key and its audience (``_stream_of``); None when its identity is not
            string-shaped.
        """
        try:
            stream = run_log.continuum_key(
                control.owner,
                control.project_id or self.project_id,
                control.source or self.source,
                control.run_kind,
                control.pinned_version,
            )
        except Exception:
            return None
        return stream, str(getattr(control, 'audience', '') or '')

    def _stream_moved(self, key: str) -> bool:
        """Whether the control ``key`` now names another stream than the one its writer was taken for; reads only."""
        taken = self._run_log_streams.get(key)
        if taken is None:
            return False
        now = self._stream_of(key)
        return now is not None and now[0] != taken[0]

    def _leave_moved_stream(self, key: str) -> bool:
        """
        Leave the control ``key``'s writer to the trees opened before, when the control took another stream identity.

        Called under the open lock, with no await. The writer is compared by the stream it was taken for
        (``_run_log_streams``), never by the control's identity when the take returned. This engine's own writer
        stays this engine's (its teardown ends it); another engine's stays that engine's to end. Either goes on
        recording the trees its control opened under the old identity (``_left_run_log``); the control's own
        events from now on take the writer of its new stream.

        Args:
            key: The control's registry key.

        Returns:
            True when a writer was left and the control has none now.
        """
        taken = self._run_log_streams.get(key)
        if taken is None:
            return False
        now = self._stream_of(key)
        if now is None or now[0] == taken[0]:
            return False
        del self._run_log_streams[key]
        own = self._run_logs.pop(key, None)
        if own is not None:
            self._run_logs_left[(key, taken[1])] = own
            return True
        borrowed = self._run_logs_borrowed.pop(key, None)
        if borrowed is not None:
            self._run_logs_left_borrowed[(key, taken[1])] = borrowed
            return True
        return False

    def _left_run_log(self, key: str, trace_id: Any, owner: Any = _LOOK_UP) -> Optional[RunLogWriter]:
        """
        The writer a request tree of the control ``key`` opened under before the control took another identity.

        A tree is claimed with the audience of the publication its control served through then
        (``TraceOwner.team``); a tree claimed under another audience than the control's now records on the
        writer the control left (``_leave_moved_stream``), so a team publication's run never logs to its
        caller's personal stream and the caller's sent run never logs to the team's. A writer left that was
        another engine's and that engine has since ended gives way to the writer open on its stream now; with
        none open the tree's line is not recorded, never put on the control's new stream.

        Args:
            key: The control's registry key.
            trace_id: The event's wire ``traceId``, or None.
            owner: The tree's owner as routing accepted the event (None for none), so a post-close grace
                that ends while the event's run logs resolve still names the stream the tree opened on;
                looked up here only when not given.

        Returns:
            That writer, or None when the event is no such tree's.
        """
        if not (self._run_logs_left or self._run_logs_left_borrowed) or not isinstance(trace_id, str) or not trace_id:
            return None
        if owner is _LOOK_UP:
            owners = getattr(self._server, 'trace_owners', None)
            owner = owners.owner(trace_id) if owners is not None else None
        if owner is None or owner.control_key != key:
            return None
        now = self._stream_of(key)
        if now is None or owner.team == now[1]:
            return None
        slot = (key, owner.team)
        left = self._run_logs_left.get(slot)
        if left is not None:
            return left
        left = self._run_logs_left_borrowed.get(slot)
        if left is None or left.is_live:
            return left
        # Its engine ended it: the stream's writer open now records the tree (the event is numbered above what
        # that writer was offered, _forward_task_event Step 4); with none, the closed one records nothing
        current = run_log.WRITERS.get(left.key)
        return current if current is not None and current.is_live else left

    def _owns_writer(self, writer: Any) -> bool:
        """Whether ``writer`` is one this engine opened or took: a control's now, or one a control left."""
        return writer in self._run_logs.values() or writer in self._run_logs_left.values()

    async def _shared_run_log(self, key: str) -> Optional[RunLogWriter]:
        """
        A writer already on the control ``key``'s continuum: this engine's own, or another engine's open or opening one.

        This engine's own writer of the stream (opened for another control:
        two callers of one team publication name one stream) is returned in
        any state, for ``_run_log_for`` to share while it is open. Another
        engine's is returned once it is open: an open in flight is waited for
        (the writer announces itself before its first storage await, so two
        engines never open one continuum twice), and this engine's own
        numbering is lifted above what that continuum has recorded, so the
        lines it appends never fall below them.

        Args:
            key: The control's registry key.

        Returns:
            ``(writer, (stream key, audience))``: the stream read with the
            identity the writer was found by, before any wait (the control
            may take another identity while an open in flight is waited
            for); or None.
        """
        try:
            control = self._server.control_by_key(key)
        except Exception:
            return None
        try:
            identity = (
                control.owner,
                control.project_id or self.project_id,
                control.source or self.source,
                control.run_kind,
                control.pinned_version,
            )
            stream = run_log.continuum_key(*identity)
            writer = run_log.live_writer(*identity)
        except (TypeError, ValueError):
            # A control whose identity is not string-shaped names no stream
            return None
        taken = (stream, str(getattr(control, 'audience', '') or ''))
        # This engine's own writer of the continuum, opened for another control
        # (two callers of one team publication name one stream): the stream
        # has one writer, so it is the one, whatever its state
        for own in [*self._run_logs.values(), *self._run_logs_left.values()]:
            if own.key == stream:
                return own, taken
        if writer is None:
            return None
        if not writer.is_live and not await writer.wait_opened():
            return None
        offered = getattr(writer, 'last_offered_seq', 0)
        last = getattr(writer, 'last_seq', 0)
        shared_floor = max(
            offered if isinstance(offered, int) and not isinstance(offered, bool) else 0,
            last if isinstance(last, int) and not isinstance(last, bool) else 0,
            self._continuum_seq_watermark(stream),
        )
        if shared_floor > 0:
            self.raise_log_seq_floor(shared_floor + 1)
        return writer, taken

    def _chapter_begin_seq(self) -> Optional[int]:
        """The run-begin marker's seq of the first holder's continuum, or None when unlogged."""
        for writer in self._run_logs.values():
            return writer.chapter_begin_seq
        return None

    async def _open_run_log(self, key: str) -> Optional[RunLogWriter]:
        """
        Open the run-log continuum of the control ``key`` (plan 7.5: one continuum per control).

        The writer is bound to the CONTROL's identity (its owner, project,
        source and run kind), not the engine's: two controls on one engine are
        two continua. The account-scoped FileStore handles path scoping and
        refuses an empty client id (such a control runs unlogged and says so).
        The run-log writer is the ONLY legal writer of .logs content (the
        store's policy denies every user identity; internal-only entry). The
        writer is recorded with the stream it was built for
        (``_run_log_streams``), read with its construction inputs: the
        control may take another identity while the open awaits.

        Args:
            key: The control's registry key.

        Returns:
            The opened writer, or None (recorded as failed; not retried).
        """
        try:
            from ai.account import RequestContext, Store

            control = self._server.control_by_key(key)
            # The continuum lives in the control's OWNER tree (plan 7.5,
            # ``run_log.scope_paths``): the user's for a user-owned run (an
            # interactive .use, a personal @me deploy, a caller's @public:
            # private, so it never lands in the ledger team's tree), the
            # team's for a team-owned one, the org's for an org-owned one. A
            # pinned version's run is a stream of its own (C.36). The stream is
            # read with the inputs the writer is built from, before the open awaits
            stream = self._stream_named(control)
            writer = RunLogWriter(
                Store.file_store(RequestContext.internal('run-log'), client_id=control.owner_id),
                control.owner,
                control.project_id or self.project_id,
                control.source or self.source,
                control.run_kind,
                self.stamp_log_event,
                self.raise_log_seq_floor,
                # team_id is the run's LEDGER team (provenance for the control
                # record); the owner decides where the logs physically live
                team_id=control.teamId,
                org_id=control.orgId,
                version=control.pinned_version,
                debug=self.debug_message,
            )
            await writer.open(
                trigger=control.trigger or self._run_trigger,
                user=control.userId,
                # A private engine records the spec it started with; a shared
                # one holds a shape only, so the continuum records its own
                # control's spec
                pipeline_hash=hashlib.sha256(
                    json.dumps(
                        (control.pipeline or {}) if self.shared else self._pipeline, sort_keys=True, default=str
                    ).encode('utf-8')
                ).hexdigest()[:16],
                # The control's own trace level is what its continuum records,
                # none when it asked for none: the engine's default is its
                # starter's level, and the starter may be another run
                trace_level=control.trace_level or 'none',
            )
        except run_log.StreamStorageFencedError as e:
            self.debug_message(f'Run-log open deferred for {key} while previous storage write finishes: {e}')
            return None
        except Exception as e:
            self._run_log_failed.add(key)
            warning(f'Run-log setup failed for {key} (its run continues unlogged): {e}')
            self.debug_message(f'Run-log setup failed for {key} (its run continues unlogged): {e}')
            return None
        self._run_logs[key] = writer
        writer._owner_engine_ref = weakref.ref(self)
        self._run_logs_borrowed.pop(key, None)
        if stream is not None:
            self._run_log_streams[key] = stream
        else:
            self._run_log_streams.pop(key, None)
        # Opened after this engine's teardown began (its marking pass is past):
        # its end is still the teardown's to write (RunLogWriter.mark_ending)
        if self._is_terminating:
            writer.mark_ending()
        return writer

    def _update_status(self, message: Dict[str, Any]) -> None:
        """
        Update internal status based on subprocess events.

        Args:
            message: Status event message with type and data
        """
        event_type = message.get('event', '')
        body = message.get('body', {})

        # Handle current object updates
        if event_type == 'apaevt_status_object':
            self._status.currentObject = body.get('object', None)
            self._status.currentSize = body.get('size', 0)

        # Handle processing statistics
        elif event_type == 'apaevt_status_counts':
            self._status.totalSize = body.get('totalSize', 0)
            self._status.totalCount = body.get('totalCount', 0)
            self._status.completedSize = body.get('completedSize', 0)
            self._status.completedCount = body.get('completedCount', 0)
            self._status.failedSize = body.get('failedSize', 0)
            self._status.failedCount = body.get('failedCount', 0)
            self._status.wordsSize = body.get('wordsSize', 0)
            self._status.wordsCount = body.get('wordsCount', 0)
            # rateSize/rateCount are NOT copied: the status body is summable,
            # counts and bytes only, and clients derive rates (ALB seam 3,
            # plan 7.5). The fields stay on the frozen contract at 0.

        # Handle error messages with buffer management. Each message is capped (cap_status_message): the
        # whole list rides on every status event, so one long traceback would be sent again each time
        elif event_type == 'apaevt_status_error':
            error_message = cap_status_message(body.get('message', ''))
            self._status.errors.append(error_message)

            if len(self._status.errors) > CONST_STATUS_HISTORY_LIMIT:
                self._status.errors = self._status.errors[-CONST_STATUS_HISTORY_LIMIT:]

        # Handle warning messages with buffer management, each capped like an error
        elif event_type == 'apaevt_status_warning':
            warning_message = cap_status_message(body.get('message', ''))
            self._status.warnings.append(warning_message)

            if len(self._status.warnings) > CONST_STATUS_HISTORY_LIMIT:
                self._status.warnings = self._status.warnings[-CONST_STATUS_HISTORY_LIMIT:]

        # Handle download progress (the status line is capped like any message it holds)
        elif event_type == 'apaevt_status_download':
            download_info = body.get('info', {})
            download_name = download_info.get('name', 'unknown')
            self._status.status = cap_status_message(f'Downloading "{download_name}"')

        # Handle subprocess billing metrics (from >MET* protocol)
        elif event_type == 'apaevt_status_metrics':
            new_metrics = body.get('metrics', {})
            if self._task_metrics:
                self._task_metrics.merge_subprocess_metrics(new_metrics)

        # Handle general status messages, capped like an error
        elif event_type == 'apaevt_status_message':
            self._status.status = cap_status_message(body.get('message', ''))

        # Handle user notes
        elif event_type == 'apaevt_status_user':
            notes = body.get('notes', [])
            incoming = list(notes) if isinstance(notes, list) else []
            trace_id = body.get('traceId')
            if isinstance(trace_id, int) and not isinstance(trace_id, bool):
                wire_trace_id: Optional[str] = self.trace_ref(trace_id)
            elif isinstance(trace_id, str) and trace_id:
                wire_trace_id = trace_id
            else:
                wire_trace_id = None

            if wire_trace_id is not None:
                if self.shared:
                    return
                # Stamped note from inside a request binding: scope exclusively to the owning
                # control so one control never leaks into or wipes another's (or engine-level) notes.
                owners = getattr(self._server, 'trace_owners', None)
                owner = owners.owner(wire_trace_id) if owners is not None else None
                target_key: Optional[str] = None
                if owner is not None:
                    if owner.control_key in self._holds:
                        target_key = owner.control_key
                elif getattr(self, 'self_driven', False):
                    # Self-driven sources (scans, listeners) own their engine exclusively
                    # and call getPipe() directly without a trace_owners claim.
                    running = [key for key in self._holds if self._runs_here(key)]
                    if len(running) == 1:
                        target_key = running[0]
                if target_key is not None:
                    merged = merge_status_notes(self._control_notes.get(target_key, []), incoming)
                    if merged:
                        self._control_notes[target_key] = merged
                    else:
                        self._control_notes.pop(target_key, None)
            else:
                # Engine-level notes (e.g. webhook/discord/telegram source startup/shutdown).
                # Stored AS EMITTED, placeholders intact; TaskControl.project_status expands
                # them per holder and merges any per-control notes on top.
                self._status.notes = merge_status_notes(self._status.notes or [], incoming)

        # Handle info data from >INF* output
        elif event_type == 'apaevt_status_info':
            info_data = body.get('info', {})
            # Merge/update the info dictionary with new data
            self.info.update(info_data)

    async def on_event(self, message: Dict[str, Any]) -> None:
        """
        Process incoming events from subprocess.

        Central event dispatcher handling status updates, service state changes,
        debug output, and event forwarding to monitoring clients.

        Args:
            message: Event message from subprocess
        """
        # Update event timing
        self._last_event_time = time.time()

        # Add task token for correlation
        message['__id'] = self.id

        # Extract event details
        event_type = message.get('event', '')
        body = message.get('body', {})

        # A log, trace, status text, error, engine output or exit message masks the credentials a fetch handed out,
        # here, before anything stores, rebuilds or forwards it: the status, the run log, the watchers and the
        # operations stream all see the masked text. Only the values of the controls that receive the event
        # (_event_masking_keys), so no caller learns from a *** which text is another caller's secret. Pipeline
        # data is never masked. A trace is capped first (cap_trace_payload, the same cap the flow below applies,
        # which then passes it through): the scan never walks more than the 1 MB a reader can be shown, and a value
        # the cut splits is masked at the preview's end (credential_scrub.mask_event)
        masked_keys: FrozenSet[str] = frozenset()
        if event_type in credential_scrub.TEXT_MEMBERS:
            if event_type == 'apaevt_trace' and isinstance(body, dict) and body.get('trace'):
                body['trace'] = cap_trace_payload(body['trace'])
            # A node line the engine's sink cut arrives in pieces: its output is masked across the cut with this
            # engine's carry
            cuts = self._output_cuts if event_type == 'output' else None
            mkeys = self._event_masking_keys(body)
            credential_scrub.mask_event(event_type, body, mkeys, cuts)
            masked_keys = frozenset(mkeys)

        # A node's failure the engine reports (a status error or warning, its exit text, a traced call's error)
        # is kept and sent as the node's own words: the status, the run log and every watcher see those, and
        # where the code raised it goes to the server log alone (_said_to_people)
        if isinstance(body, dict):
            if event_type in ('apaevt_status_error', 'apaevt_status_warning', 'apaevt_exit'):
                if isinstance(body.get('message'), str):
                    body['message'] = self._said_to_people(body['message'])
            elif event_type == 'apaevt_trace':
                trace = body.get('trace')
                data = trace.get('data') if isinstance(trace, dict) else None
                if isinstance(data, dict) and isinstance(data.get('error'), str):
                    data['error'] = self._said_to_people(data['error'])

        # A trace id from the engine is its bare counter, an integer, which
        # _forward_task_event prefixes with this engine's id, so it can name a
        # request tree of this engine only. Any other value is refused: _route
        # takes a string as a wire id, and a node could print one naming
        # another engine's tree, to reach that tree's owner
        trace_id = body.get('traceId') if isinstance(body, dict) else None
        if trace_id is not None and (not isinstance(trace_id, int) or isinstance(trace_id, bool)):
            kind = type(trace_id).__name__
            await self._refuse_frame('traceId', f'a {event_type} event whose traceId is a {kind}, not a bare counter')
            return

        # Channel signals are for this Task alone: not forwarded, not activity
        if event_type == 'apaevt_channel':
            self._on_channel_signal(body.get('state'), body.get('id'))
            return

        # An IGlobal slot announcement is for this engine's registry alone: it names the control and the caller
        # the slot belongs to, so it is never forwarded (the fall-through below would hand it to debugger
        # clients), and it is not activity of any holder
        if event_type == 'apaevt_global_slot':
            self._on_global_slot(body)
            return

        # An exit line the process outlived (TransportStdio._exit_frame): a
        # node printed it. Nothing ends and the holders hear nothing; the
        # platform does. Refused before the activity below, so forged lines
        # never keep a run from expiring
        if event_type == 'apaevt_exit_ignored':
            await self._refuse_frame(
                'exit', f'an exit line on {body.get("channel")}: the process was still running after it'
            )
            return

        # A pipeline event is activity of the control whose work it is, never
        # another holder's (TaskControl.idle_seconds reads it off the deploy
        # rail). It restarts the engine's own inactivity timer (idle_since)
        # only on a private engine off the deploy rail: a shared engine
        # counts requests alone, so one caller's work never holds it up
        if event_type.startswith('apaevt_'):
            now = time.monotonic()
            if self.events_are_activity:
                self._last_pipeline_event = now
            self._credit_pipeline_event(body, now)

        # Handle service state changes
        if event_type == 'apaevt_status_state':
            service_up = body.get('service', False)
            self._status.serviceUp = service_up

            # A running pipeline is past its startup, whether or not the task said so
            if service_up:
                self._channel_startup_open = False

            # Gate billing accumulation on pipeline readiness so users
            # are not charged for startup time (model loading, deps, etc.)
            if self._task_metrics:
                if service_up:
                    self._task_metrics.set_service_up(True)
                else:
                    # One last reading of what the task used, then the gate closes: the CPU
                    # since the last sample is the run's tail and is billed
                    self._task_metrics.close_billing()

            # Readiness never touches the notes: they are what the nodes
            # published (merge_status_notes), and a database node announces
            # its button once, possibly before the source reports ready. A run
            # reset (_reset_status) and a source's shutdown (an empty usr
            # message) are the two things that clear them.
            if service_up:
                self._confirm_running()

            # Send a status now
            await self._send_status_update()

        # Handle status updates
        elif event_type.startswith('apaevt_status_'):
            self._update_status(message)
            # Subprocess billing metrics (>MET*) are internal server telemetry
            # consumed by _update_status -> _task_metrics; do not fan out or
            # persist them in run logs (R14-C07-03-b1).
            if event_type == 'apaevt_status_metrics':
                return

            detail_targets: Optional[Set[str]] = None
            if event_type in ('apaevt_status_object', 'apaevt_status_counts') and len(self._holds) > 1:
                active = self._active_status_controls()
                if getattr(self, 'shared', False):
                    self._mark_controls_dirty(active)
                else:
                    # Private holders all see the same engine-wide counts in SUMMARY;
                    # keep high-frequency DETAIL scoped to active/dirty controls.
                    self._mark_status_dirty()
                    detail_targets = active or set(getattr(self, '_status_dirty_controls', None) or ())
                    if not detail_targets:
                        return
            elif not (self.shared and len(self._holds) > 1):
                # On a shared multi-holder engine, project_status() scrubs engine-wide
                # status/warnings/errors/notes/info to empty, so skip no-op N-control broadcasts.
                self._mark_status_dirty()

            await self._forward_task_event(
                EVENT_TYPE.DETAIL,
                message,
                target_keys=detail_targets,
            )

        elif event_type == 'apaevt_exit':
            # exitCode is the spelling every emitter in dap/transport_stdio.py writes.
            exit_code = body.get('exitCode', 1)
            exit_message = body.get('message', 'Task exited unexpectedly')

            # Save it; a requested stop (whatever its reason) keeps its existing exit code, as without >EXIT.
            # A line the teardown reports goes by the stop that teardown read (R219)
            stop_reason = self._settling_stop[0] if self._settling_stop else self._stop_reason
            if stop_reason is None:
                # A node that is no source mostly has no endpoint to load: the engine says so as a Python import error
                # or a missing factory, and the run says which component is at fault. Any other failure keeps its text
                if self._not_a_source and 'iendpoint' in str(exit_message).lower():
                    self.debug_message(f'The source could not be loaded: {exit_message}')
                    self._engine_said, exit_message = exit_message, self._not_a_source
                self._status.exitCode = exit_code
                self._status.exitMessage = exit_message
            self._exit_event_seen = True

            # The engine's handlers caught a crash: its >EXIT code is Crash
            if body.get('crash'):
                self._crash = exit_message

            # Send out a status update when needed
            self._mark_status_dirty()

        # Handle pipeline trace events to build summary and flow events
        elif event_type == 'apaevt_trace':
            operation = body.get('op', '')
            pipe_id = body.get('pipeId', '')
            # On enter/leave the engine names the component by its STACK
            # INDEX (C.23): the engine's own status (pipeflow, componentStats)
            # aggregates by index, and each receiving control's copy is
            # translated to its author ids on delivery (_author_flow,
            # TaskControl.project_status)
            component_name = body.get('componentId', '')
            raw_trace = body.get('trace', {})

            # pipeflow.totalPipes is never set: the engine does not report its
            # pipe count (a holder of a shared engine must not learn it), so
            # the contract field stays 0 and tool-call traces need no marker.

            # Update the per-pipe execution stack and get a stable snapshot chain.
            # See pipeflow.apply_pipeflow_event for why leave pops by identity and the
            # snapshot is copied (reentrant sub-invocations share one pipe_id and
            # interleave across threads).
            pipes = apply_pipeflow_event(self._status.pipeflow.byPipe, pipe_id, operation, component_name)

            # Build the flow event. `component` names the component this op refers to
            # (for 'leave', the leaving one) so consumers can pair enter/leave by identity
            # rather than assuming strict LIFO order — reentrant agent sub-invocations
            # interleave under one pipe_id. `pipes` remains the current component stack.
            # Identity (project_id + source) is stamped centrally by
            # _forward_task_event — not duplicated here.
            body = {
                'id': pipe_id,
                'op': operation,
                'pipes': pipes,
                'component': component_name,
                # The request tree (routes the flow to its owner, plan 7.5)
                'traceId': body.get('traceId'),
                # Filled below only when tracing is on — the clamp
                # serializes the whole trace, wasted work for a body that
                # never leaves this method (synthetic tool-call traces
                # arrive regardless of trace level).
                'trace': {},
            }
            trace_raw = body.get('traceId')
            trace_ref = self.trace_ref(trace_raw) if isinstance(trace_raw, int) else trace_raw
            trace_owner = (
                self._server.trace_owners.owner(trace_ref) if isinstance(trace_ref, str) and trace_ref else None
            )
            trace_control_key = (
                trace_owner.control_key if trace_owner is not None and trace_owner.control_key in self._holds else None
            )
            # Send out a status update when needed (unowned traces on a shared multi-holder
            # engine are scrubbed by project_status, so do not broadcast N no-op frames)
            if trace_control_key is not None or not (self.shared and len(self._holds) > 1):
                self._mark_status_dirty(trace_control_key)

            # A trace arrived because ITS binding asked for one: the engine emits
            # >DBG per binding at the binding's own level (plan 7.4), so there
            # is no engine-level gate here any more. Clamp oversized payloads
            # before the rebuilt body fans out to the broadcast, the derived
            # flow and the run-log continuum.
            body['trace'] = cap_trace_payload(raw_trace) or {}
            # Build the derived flow event; build_event assigns its continuum
            # seq. It inherits the source trace message's time.
            flow = self.build_event('apaevt_flow', body=body, event_time=(message.get('body') or {}).get('eventTime'))

            def fold(numbered: Dict[str, Any]) -> None:
                """
                Accumulate run analytics from the flow as it is DELIVERED.

                Called once its seq is final and before any broadcast awaits:
                for 'begin' the logSeq recorded and sent is the trace's
                permanent identity (slowestDocs[].beginSeq names that seq),
                and a stalled send can no longer let a status go out without
                this trace. The status is marked dirty after the fold.
                """
                self._accumulate_analytics(operation, pipe_id, component_name, pipes, numbered)
                if trace_control_key is not None or not (self.shared and len(self._holds) > 1):
                    self._mark_status_dirty(trace_control_key)

            # Forward off the event: its delivery may number it again
            # (_forward_task_event, Step 4), and folds it then
            await self._forward_task_event(EVENT_TYPE.FLOW, flow, numbered=fold)
        # Handle real-time node-to-UI SSE messages (pass-through, no status tracking)
        elif event_type == 'apaevt_sse':
            await self._forward_task_event(EVENT_TYPE.SSE, message)

        # Handle debug output
        elif event_type == 'output':
            output_message = body.get('output', '')
            debug(output_message)

            self._status_trace.append(output_message)

            if len(self._status_trace) > 5000:
                self._status_trace = self._status_trace[-5000:]

            safe_output = bool(masked_keys) and self._is_safe_masked_output(message, body)
            await self._forward_task_event(
                EVENT_TYPE.OUTPUT,
                message,
                already_masked=masked_keys if safe_output else frozenset(),
            )

        else:
            # Forward to debugging clients
            await self._forward_task_event(
                EVENT_TYPE.DEBUGGER,
                message,
            )

    def _confirm_running(self) -> None:
        """
        Mark this run as confirmed running.

        Called when the pipeline reports its service up: the subprocess has
        loaded its pipeline and is ready for data. From here an abnormal exit
        is a crash that leaves the holders dormant (plan 7.2); before it, a
        failed start is not retried. A report that arrives once the run is
        ending changes nothing: a start cut short must not read as one that
        succeeded (wait_for_running).
        """
        if self.state not in (EngineState.NEW, EngineState.STARTING, EngineState.RUNNING):
            return
        self._status.state = TASK_STATE.RUNNING.value
        self.state = EngineState.RUNNING

    def send_scheduled_updates(self):
        """Mark status as updated for next broadcast cycle."""
        self._mark_status_dirty()

    async def wait_terminated(self) -> None:
        """
        Wait until the run's teardown has finished.

        The terminal state is set part-way through teardown, so a caller that
        must not act until the final status, the terminal events and the
        run-log close have gone out (removing the control from the registry
        stops event delivery) waits here after stop_task().
        """
        await self._teardown_done.wait()

    def is_task_complete(self) -> bool:
        """
        Whether the engine has reached a terminal state (``STOPPED`` or ``FAILED``).

        Returns:
            True once the process is gone, False while it is new, starting,
            running or stopping.
        """
        return self.state in (EngineState.STOPPED, EngineState.FAILED)

    @property
    def is_live(self) -> bool:
        """True while the engine can serve: starting or running (not yet asked to stop)."""
        return self.state in (EngineState.STARTING, EngineState.RUNNING)

    @property
    def accepting_holds(self) -> bool:
        """True while a control may take a hold: built, starting or running; never once a stop began."""
        return self.state in (EngineState.NEW, EngineState.STARTING, EngineState.RUNNING)

    @property
    def left_running(self) -> bool:
        """True from a stop's give-up until the launch has an exit code or the engine has ended.

        A give-up while the launch was still starting counts: its cancelled start may still be removing
        what the runtime made.
        """
        if self.state is not EngineState.STOPPING or not self._gave_up:
            return False
        launch = self._launch
        return launch is None or launch.returncode is None

    async def wait_for_running(self, *, start: bool = False) -> None:
        """
        Wait until task reaches RUNNING state with sliding timeout.

        Uses polling with 250ms intervals and sliding timeout that resets on subprocess events.
        More reliable than event-based waiting as it handles missed events gracefully.

        Two waits use it, and they differ in one case: a run that COMPLETED
        cleanly before a poll ever saw it running. A wait on a START (a use, a
        run-now, a scheduled fire, a name call's start: ``start=True``) takes
        that as started when the entry source runs by itself (its declared
        ``sourceKind`` is ``listener`` or ``scan``, ``self_driven``): a scan of
        a small folder finishes before the first poll, and it succeeded. A
        request source that completes before it could take data never served
        anything, and a request waiting to be served (``start=False``) needs a
        live engine either way: both raise ``TASK_COMPLETED`` as before. A run
        that failed never reads COMPLETED (a non-zero exit or a crash reads
        CANCELLED) and raises its own failure below.

        Args:
            start: True when the caller waits on a start rather than on an
                engine ready to serve a request.

        Raises:
            TimeoutError: If no subprocess events for 30 seconds
            TaskError: ``TASK_COMPLETED`` for a completion that is no start
                (see above); ``TASK_STOPPED`` with the exit message for a run
                stopped or failed before it confirmed running;
                ``TASK_ENGINE_UNAVAILABLE``, reason ``shutdown``, for one
                the server's own stop ended
        """
        while True:
            # Check current state
            current_state = self._status.state

            # Success case - we're running!
            if current_state == TASK_STATE.RUNNING.value:
                return

            # Completed before a poll saw it running: a clean end of a source
            # that runs by itself is a start that succeeded; for a request
            # source, or a request waiting to be served, the engine can no
            # longer accept data
            if current_state == TASK_STATE.COMPLETED.value:
                if start and self.self_driven and self._status.exitCode == 0:
                    return
                raise TaskError(TaskError.COMPLETED, 'Task has already completed')

            # If we were cancelled, throw an error
            if current_state == TASK_STATE.CANCELLED.value:
                if self._ended_stop == (CONST_SHUTDOWN_REASON,):
                    raise self._ended_by_the_servers_stop(start=start)
                raise TaskError(TaskError.STOPPED, self.holder_exit_text('Task was stopped'))

            # Calculate timeouts
            time_since_last_event = time.time() - self._last_event_time

            # Check sliding timeout (resets on events)
            if time_since_last_event >= CONST_MAX_READY_TIME:
                raise TimeoutError(
                    f'No subprocess events received for {CONST_MAX_READY_TIME} seconds. Task stuck in state {current_state} (NONE=0, STARTING=1, INITIALIZING=2, RUNNING=3, STOPPING=4, COMPLETED=5, CANCELLED=6)'
                )

            # Wait before next poll
            await asyncio.sleep(CONST_READY_POLL_INTERVAL)

    def get_status(self) -> TASK_STATUS:
        """
        Get comprehensive task status.

        Returns:
            Complete task status including state, statistics, and metrics
        """
        return self._status

    # ==== Idle tracking ===========================================================

    @property
    def events_are_activity(self) -> bool:
        """
        Whether this engine's pipeline events restart its own inactivity timer.

        True on a private engine (an isolated run's, a self-driven source's)
        that is not on the deploy rail. A shared engine counts the requests of
        its holders only, so one caller's busy pipeline never keeps it up for
        the others; a deploy-rail run (a schedule's fire, a run-now) is kept
        by its hold, which does not age, for its run window.
        """
        return not self.shared and self._run_trigger not in DEPLOY_RAIL_TRIGGERS

    @property
    def last_pipeline_event(self) -> float:
        """Monotonic time of the last pipeline event that counted as this engine's activity (0.0 = none)."""
        return self._last_pipeline_event

    def _credit_pipeline_event(self, body: Any, now: float) -> None:
        """
        Credit one pipeline event to the idle clock of the control whose work it is, and to no other holder.

        An event naming a request tree is the work of the control that owns
        the tree (``trace_owners``). An event naming none (a status, a count)
        is the engine's: on a self-driven engine that is the work of its one
        control (the engine key names it), and on a request-source engine it
        is credited to nobody, since each holder's work reaches that holder by
        its own requests (``TaskControl.begin_request``) and its own trees'
        events. So a busy holder never keeps an idle one alive.

        Args:
            body: The engine event's body (its bare ``traceId`` when pipe-tagged).
            now: The event's monotonic time.
        """
        # Step 1: the request tree the event names, read as its wire id (on_event refused any other traceId)
        trace_id = body.get('traceId') if isinstance(body, dict) else None
        owner = None
        if isinstance(trace_id, int) and not isinstance(trace_id, bool):
            owner = self._server.trace_owners.owner(self.trace_ref(trace_id))

        # Step 2: a tree's event is its owner's work alone; an untreed one, a
        # self-driven engine's holders' (its one control) and else nobody's
        if owner is not None and owner.control_key in self._holds:
            keys = [owner.control_key]
        elif self.self_driven:
            keys = [key for key in self._holds if self._runs_here(key)]
        else:
            keys = []

        # Step 3: each such control's own pipeline-event clock moves forward, never back
        for key in keys:
            try:
                control = self._server.control_by_key(key)
            except Exception:
                continue
            if now > control.last_pipeline_event:
                control.last_pipeline_event = now

    def note_activity(self, now: float) -> None:
        """
        Record activity through one of this engine's holds.

        O(1). It does not age or reset any holder. It restarts the engine's
        own inactivity timer; the server's engine-expiry heap re-reads it
        when the engine's scheduled deadline comes up.

        Args:
            now: The activity's monotonic time.
        """
        if now > self._last_activity:
            self._last_activity = now

    @property
    def idle_since(self) -> float:
        """
        Monotonic time of the last activity the engine saw through any hold.

        Its pipeline events count too when they are its activity
        (``events_are_activity``). The engine's inactivity timer runs from
        here.
        """
        return max(self._last_activity, self._last_pipeline_event)

    def idle_seconds(self, now: Optional[float] = None) -> float:
        """
        Seconds since the last activity the engine saw through any hold.

        Args:
            now: Monotonic time to measure at (default: now).
        """
        now = time.monotonic() if now is None else now
        return max(0.0, now - self.idle_since)

    @property
    def requests_in_flight(self) -> int:
        """
        The requests sent to this engine's process that it has not answered yet: work running HERE now.

        Read off the data channel's own record of the requests awaiting their
        answer (``TaskData`` is a ``DAPClient``), so a request through a
        holder that runs on another engine never counts here, and neither
        does a pipe that is only recorded as open (``bindings_of``). The
        server's inactivity timer never stops an engine while one runs
        (``TaskServer._ttl_cycle``).
        """
        # Step 1: no data channel, nothing sent; else what it still waits on
        client = self._data_client
        return len(client._pending_requests) if client is not None else 0

    # ==== Holds ===================================================================

    @property
    def holds(self) -> frozenset:
        """The registry keys of the controls holding this engine."""
        return frozenset(self._holds)

    @property
    def ages(self) -> bool:
        """
        Whether the engine's inactivity timer runs: only while every hold ages.

        A holder with ttl 0 (a listener source: discord, telegram, msservices)
        runs forever, and a run of the deploy rail (a schedule, a run-now)
        receives no client requests to restart the timer while its listener
        or its scan works inside the engine: an engine either holds does not
        age. The run window of a deploy-rail run is its control's ttl, which
        releases the hold (``TaskServer._ttl_cycle``). A hold that only
        finishes requests opened before its control's spec moved ages
        whatever that control is (``age_hold``).
        """
        return all(self._holds.values())

    def acquire(self, control_key: str, ttl: int, ages: bool) -> None:
        """
        Record a control's hold on this engine, and whether the hold lets the engine age.

        Args:
            control_key: The holding control's registry key.
            ttl: The control's idle ttl in seconds (0 = no idle limit).
            ages: The control lets its engine age (``TaskControl.ages_engine``:
                False on the deploy rail). A hold ages only when this is True
                and its ttl is not 0.

        A NEW holder changes the holds the engine-level door handles ('')
        were decided on (``binding_control('')`` reads them), so those
        handles end, rolling back, and the next one is decided again, as on
        a release. A holder taking its hold again changes
        nothing, and neither does the first hold (no handle was decided on
        an engine with none).
        """
        # Step 1: the hold, with whether it lets the engine age; the credentials its fetches are handed here are
        # kept for masking while this engine may print them, past the control's end (credential_scrub.pin)
        added = control_key not in self._holds and bool(self._holds)
        if not self._holds and not self._first_holder:
            self._first_holder = control_key
        elif added or (self._first_holder and control_key != self._first_holder):
            self._multi_holder = True
        self._holds[control_key] = bool(ttl) and bool(ages)
        self._lingering_controls().discard(control_key)
        credential_scrub.pin(control_key, self.pin_ref())

        # Step 2: a new hold is activity: it restarts the engine's inactivity timer
        self.note_activity(time.monotonic())

        # Step 3: the metrics keep what the control used here while it holds the engine
        if self._task_metrics is not None:
            self._task_metrics.hold_control(control_key)

        # Step 4: a holder joined those the engine-level door handles ('' binding) were decided on:
        # they close, rolling back, and the next one is decided again
        if added:
            self._end_engine_level_doors()

    def _end_engine_level_doors(self) -> None:
        """
        End the engine-level ('' binding) door and file handles, decided on holds that just changed.

        The database, vector and graph handles close on the doors' loop, rolling back; the ``self.files`` handles
        close too, a write still open discarded (the file keeps its old content, as at a binding's end and the
        engine's end: a forced close never publishes a half-written file), and their owner leaves the engine's
        set. With no loop running (a synchronous teardown) the engine's end closes the files handles
        (``release_engine``).
        """
        from ai.doors.service import end_binding as end_door_binding

        end_door_binding(self.engine_id, '')
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._release_binding(''))

    def age_hold(self, control_key: str) -> None:
        """
        Let a control's hold age, whatever its ttl: the control holds this engine only to finish requests here.

        A restart that moved the control's spec to another engine keeps its
        hold here while requests opened through it are still open
        (``TaskControl.draining``). Nothing of the control's own runs here
        any more (a ttl-0 control's listener runs on the engine its spec
        moved to), so the hold never keeps this engine from aging. That is
        what ends a request the engine itself ended without the server
        hearing of it (a pipe reaped idle): with nothing left open, the
        engine stops on its inactivity timer.

        Args:
            control_key: The draining control's registry key; a control that
                holds nothing here is left without a hold.
        """
        # Step 1: only a hold the control has here changes; none is taken
        if control_key in self._holds:
            self._holds[control_key] = True

    def release(self, control_key: str) -> int:
        """
        Drop a control's hold on this engine.

        Every path that lets go of a hold ends here, so a hold's end does
        the same work whichever path let it go.

        The control's bindings here end with its hold: a drain lets go only
        once none is open, so what is left is a binding the server never
        heard end (a pipe the engine reaped idle). Its nodes reach no state or
        files after this, and its request tree is final (``end_binding``).
        Billing's busy never read it: a binding makes nothing busy
        (``request_in_flight``). The engine-level door handles, decided on
        the holds, close too when a hold goes.

        Args:
            control_key: The releasing control's registry key.

        Returns:
            The number of holds that remain.
        """
        # Step 1: the hold, if the control had one here, and every binding of the control
        held = control_key in self._holds
        self._holds.pop(control_key, None)
        self._control_notes.pop(control_key, None)
        for correlation_id in [cid for cid, binding in self._bindings.items() if binding.control_key == control_key]:
            self.end_binding(correlation_id)

        # Step 2: a hold that went is what the metrics forget once everything it used is posted
        if held:
            if self._task_metrics is not None:
                self._task_metrics.release_control(control_key)

            # Step 3: the engine-level door handles ('' binding) were decided on the holds
            # that just changed (binding_control('') reads them): they close, rolling back,
            # and the next one is decided again; the files handles too
            self._end_engine_level_doors()

            # Step 4: an engine that may still print the control's credentials (its IGlobals end after this, its
            # exit message comes later) keeps masking them until that is over; a stopped one prints nothing more
            live = getattr(self, 'state', None) in (EngineState.STARTING, EngineState.RUNNING, EngineState.STOPPING)
            if live and not getattr(self, '_output_over', False):
                self._lingering_controls().add(control_key)
            else:
                credential_scrub.unpin(control_key, self.pin_ref())
        return len(self._holds)

    def debug_task_message(self, title: str, reason: Optional[str] = None) -> None:
        """
        Log a task lifecycle event with the run classification and lifetime.

        Args:
            title: What happened, e.g. 'completed successfully'.
            reason: Why it happened, when not implied by the title (e.g. 'ttl').
        """
        run = (
            self._run_kind
            if self._run_kind == 'dev' or not self._run_trigger
            else f'{self._run_kind}/{self._run_trigger}'
        )
        lifetime = int(time.time() - self._status.startTime) if self._status.startTime else 0
        details = f'reason: {reason}, ' if reason else ''
        self.debug_message(f'Task {title} ({details}run: {run}, lifetime: {lifetime}s)')

    def _accumulate_analytics(
        self, operation: str, pipe_id: Any, component_name: str, pipes: List[str], flow_body: Dict[str, Any]
    ) -> None:
        """
        Fold one trace operation into the status body's run analytics.

        Computed HERE — where every event is born — so statusAt(position)
        reads are exact anywhere on the continuum (live, replayed, or
        mid-scrub) with no client fold-window or recency caveats. The pipe
        id correlates; the component aggregates.

        Args:
            operation: Trace op (begin / enter / leave / end).
            pipe_id: The REAL pipe id the op runs on (correlation key).
            component_name: The component this op refers to.
            pipes: Current component stack (pipes[0] = the object name that
                a begin carries).
            flow_body: The derived flow event's body — carries the stamped
                eventTime and, for 'begin', the continuum logSeq that IS the
                trace identity.
        """
        event_time = float(flow_body.get('eventTime') or time.time())

        if operation == 'begin':
            # Activity resumes: close the quiet period the last end opened.
            if not self._an_open_by_pipe and self._an_idle_since:
                gap = round(max(0.0, event_time - self._an_idle_since), 2)
                self._an_idle_total = round(self._an_idle_total + gap, 2)
                if gap > self._an_idle_longest:
                    self._an_idle_longest = gap
                    self._an_idle_longest_at = self._an_idle_since
                self._an_idle_since = 0.0
                self._refresh_idle_status(event_time)
            # A pipe hosts one completion at a time — its end looks up THIS.
            self._an_open_by_pipe[pipe_id] = {
                'name': str(pipes[0] if pipes else component_name)[:200],
                'beginTime': event_time,
                'beginSeq': flow_body.get('logSeq'),
            }

        elif operation == 'enter':
            # Reentrancy within one pipe stacks; key = (pipe, component).
            self._an_component_open.setdefault((pipe_id, component_name), []).append(event_time)

        elif operation == 'leave':
            stack = self._an_component_open.get((pipe_id, component_name))
            if stack:
                delta = max(0.0, event_time - stack.pop())
                stat = self._status.componentStats.get(component_name)
                if stat is None:
                    stat = TASK_STATUS_COMPONENT_STAT()
                    self._status.componentStats[component_name] = stat
                stat.calls += 1
                stat.totalSeconds = round(stat.totalSeconds + delta, 2)
                stat.maxSeconds = max(stat.maxSeconds, round(delta, 2))

        elif operation == 'end':
            begun = self._an_open_by_pipe.pop(pipe_id, None)
            if begun is not None:
                elapsed = round(max(0.0, event_time - begun['beginTime']), 2)
                self._status.completionSeconds = round(self._status.completionSeconds + elapsed, 2)
                # Insert-sorted, bounded top list (slowest first).
                entry = TASK_STATUS_SLOWEST_DOC(
                    name=begun['name'], elapsed=elapsed, beginTime=begun['beginTime'], beginSeq=begun['beginSeq']
                )
                docs = self._status.slowestDocs
                docs.append(entry)
                docs.sort(key=lambda d: d.elapsed, reverse=True)
                del docs[CONST_ANALYTICS_SLOWEST_DOCS:]
                # Last completion out — the pipe is unused from HERE until
                # the next begin (or a status publish) closes the gap.
                if not self._an_open_by_pipe:
                    self._an_idle_since = event_time

    def _refresh_idle_status(self, now: Optional[float] = None) -> None:
        """
        Publish the pipe-unused counters into the status body.

        The closed totals live in internal state; the still-open quiet
        stretch is extended HERE to the given clock — no trace events
        arrive during silence, so this runs at every status publish (and at
        gap boundaries) to keep the emitted numbers current. Clients render
        the fields verbatim and never compute idle time themselves.

        Args:
            now: Clock to extend the open stretch to (wall clock if None).
        """
        # The open stretch exists only while zero completions are in flight.
        open_gap = 0.0
        if self._an_idle_since and not self._an_open_by_pipe:
            open_gap = round(max(0.0, (now if now is not None else time.time()) - self._an_idle_since), 2)
        self._status.idleSeconds = round(self._an_idle_total + open_gap, 2)
        # The open stretch may already be the longest the run has seen.
        if open_gap > self._an_idle_longest:
            self._status.idleLongestSeconds = open_gap
            self._status.idleLongestAt = self._an_idle_since
        else:
            self._status.idleLongestSeconds = self._an_idle_longest
            self._status.idleLongestAt = self._an_idle_longest_at

    def _reset_status(self) -> None:
        """
        Reset all runtime status from the previous run in preparation for a restart.

        Clears processing statistics, counters, errors, warnings, notes, pipeflow,
        output trace, and info data. Identity fields (project_id, source, name) and
        timing (startTime) are preserved as they are updated by start_task / _check_pipeline.
        """
        self._status.state = TASK_STATE.NONE.value
        self._status.status = ''
        self._status.errors = []
        self._status.warnings = []
        self._status.notes = []
        self._control_notes.clear()
        self._status.currentObject = ''
        self._status.currentSize = 0
        self._status.totalSize = 0
        self._status.totalCount = 0
        self._status.completedSize = 0
        self._status.completedCount = 0
        self._status.failedSize = 0
        self._status.failedCount = 0
        self._status.wordsSize = 0
        self._status.wordsCount = 0
        self._status.rateSize = 0
        self._status.rateCount = 0
        self._status.serviceUp = False
        self._status.exitCode = 0  # as a new task starts; a stop by the server keeps it
        self._status.exitMessage = ''
        self._status.endTime = 0.0
        self._status.pipeflow = TASK_STATUS_FLOW()
        self._status.componentStats = {}
        self._status.slowestDocs = []
        self._status.completionSeconds = 0.0
        self._status.idleSeconds = 0.0
        self._status.idleLongestSeconds = 0.0
        self._status.idleLongestAt = 0.0
        # Correlation state dies with the run — pipe ids recycle across runs.
        self._an_open_by_pipe = {}
        self._an_component_open = {}
        self._an_idle_total = 0.0
        self._an_idle_longest = 0.0
        self._an_idle_longest_at = 0.0
        self._an_idle_since = 0.0
        self._status_trace = []
        self.info = {}

    def _metrics_identity(self) -> Dict[str, Any]:
        """
        Who the engine's own usage is reported for: the ``TaskMetrics`` identity arguments.

        A private engine's busy CPU, all of it, is its owner's: the starting
        control's user, team and org, for the app that control's spec run
        was started for (the engine key holds the app, so every control here
        runs for it). A scan's and a listener's engine are billed alike: each
        runs its own source (``_runs_own_source``), so its whole run after
        service-up is busy and its owner pays it. A SHARED engine has no
        owner: it reports no identity and writes no owner debit. Its callers'
        cost rides their usage rows: each request's own GPU, and at every
        report the CPU each control's requests measured (thread and child),
        scaled down when the window's measured CPU exceeds what the server
        measured of the process tree while a request was in flight
        (``TaskMetrics._bill_cpu``). The CPU of the ``getPipe`` call itself
        (the credit gate, and on a fresh slot the node module's first import
        and the native ``beginFilterInstance``) runs before the request's
        step, inside its open's frame: it is in the window's unmeasured
        remainder, which is charged to nobody.

        Returns:
            The keyword arguments naming the engine to its metrics.
        """
        return {
            'task_id': self.id,
            'client_id': self.client_id,
            'user_id': self.client_id,
            'team_id': self.team_id,
            'org_id': self.org_id,
            'app_id': self.app_id,
            'pipeline_name': self._task_name or '',
            'source_name': self._status.name or self.source or '',
            'debit_remainder': not self.shared,
        }

    def _runs_own_source(self) -> bool:
        """
        Whether this private engine runs its own source's run: its whole run, after service-up, is busy (``TaskMetrics``).

        A source that drives itself (``self_driven``: its declared
        ``sourceKind`` is ``scan`` or ``listener``) works on its own from
        service-up until it ends. A scan reads on its own; a listener
        (Discord, Telegram, a webhook loop) handles its messages on bindings
        it opens itself, inside the engine. Neither passes through a request
        the server forwards, so the run itself is the server's measure of
        work in progress, and the engine's owner pays it. A request source's
        work arrives as requests the server forwards (``request_in_flight``),
        and a shared engine is never self-driven.

        Returns:
            True for a private engine whose entry source is a ``scan`` or a ``listener``.
        """
        return not self.shared and self.self_driven

    async def start_task(self) -> None:
        """
        Launch subprocess and initialize communication interfaces.

        Performs complete startup sequence with environment detection,
        resource allocation, and interface initialization. Every start mints
        a new channel token for the child's ``/task/data``; the child gets
        only its SHA-256. A start asks the account nothing about databases:
        a node's cloud database is authorized per handle at its open, from
        the binding's control (R7 §7.5).

        Raises:
            RuntimeError: If already started or critical startup failure
            ValueError: If pipeline configuration invalid
            OSError: If subprocess creation or resource allocation fails
            ConnectionError, TypeError: If the engine's stdio cannot be read; the run is ended first
        """
        # Validate not already started
        if self._status.state != TASK_STATE.NONE.value:
            raise RuntimeError('Task has already been started')

        # The last run's shares (R234) go before anything of the new launch is
        # shown: before the first STARTING status and before any await, so a
        # new launch, or one that fails to start, never shows the previous
        # launch's charges
        self._final_control_tokens = {}
        self._final_control_advisory = {}

        # A restart reuses this Task: drop the previous run's launch so a
        # startup failure before the new one exists is not recorded with the
        # old exit code.
        self._launch = None
        self._handed_over = False
        # The lookups of this start see the definitions of the nodes its pipeline names, seeded and published,
        # as they were resolved for the run's owner when its control was built
        node_store.use({**self.platform_nodes, **self.nodes})

        # The failure this start ran into by itself, whatever stop or cancel came since (_failed_by_itself)
        own_failure: Optional[BaseException] = None
        try:
            # Make sure some of our start is initialized in case we are restarting
            self._status.completed = False
            self._final_events_sent = False
            self._terminated_called = False
            self._teardown_done = asyncio.Event()
            self._exit_event_seen = False
            # A new process: no line of the last one goes on in it
            self._output_cuts = {}
            # Nor does any IGlobal of the last one live in it, nor its profile session
            self.global_slots.clear()
            self.profiling = None
            # A crash, a kill by the server and a stop that gave up belong to
            # the run they happened in: a relaunch that exits cleanly must read
            # Completed, and one that crashes must be classified on its own exit
            self._crash = None
            self._process_killed = False
            self._start_failed = False
            self._failed_by_itself = False
            components = (self._pipeline or {}).get('components')
            self._not_a_source = not_a_source_sentence(self.source, components)
            self._node_no_source = not_a_source_sentence(self.source, components, shown="The pipeline's source")
            self._engine_said = None
            self._gave_up = False
            self._stop_reason = None
            self._ended_stop = None
            self.dormant_reason = None

            # Every start is a new launch: a new engineId, so the trace ids
            # of a dormant restart never alias the previous launch's (plan 7.4)
            self.engine_id = self._server.next_engine_id()
            self._is_terminating = False
            self._drain_aborted = False
            self._signal_at_once = False
            self._reset_channel_state()
            # A writer open that failed is suppressed for the rest of ITS run
            # only: storage may have recovered by this launch
            self._run_log_failed.clear()
            handed_off = getattr(self, '_run_log_handed_off', None)
            if isinstance(handed_off, set):
                handed_off.clear()
            else:
                self._run_log_handed_off = set()
            # The last run's teardown ended its writers; this launch logs and opens its own
            self._run_logs_ending = False

            # Set our current state
            self._status.state = TASK_STATE.STARTING.value
            self.state = EngineState.STARTING

            prechecked_hosted = getattr(self, '_prechecked_hosted', False)
            self._prechecked_hosted = False
            prechecked_args = getattr(self, '_prechecked_args', False)
            self._prechecked_args = False

            # The engine's VIEW of the spec for the checks below: a copy, which
            # the source check stamps (``_check_pipeline``) and which is then
            # dropped; what the engine runs is written from a copy of its own
            checked = copy.deepcopy(self._pipeline)

            # Check it - throws on error
            self._check_pipeline(checked)

            # The pre-launch refusals (the engine's own environment on every
            # engine, the hosted policy on a hosted one), asked again at every
            # start. A shared engine's spec is its SHAPE (every config emptied),
            # which cannot answer a per-config question such as the HydraDB
            # endpoint; the server checks every control's own config before it
            # holds it
            if not self.shared and not prechecked_hosted:
                refusal = hosted_refusal(checked)
                if refusal:
                    raise ValueError(refusal)

            # A container or a pod sees none of the host's files; a shared engine's shape still names its nodes
            if self._launcher.isolated:
                refusal = isolated_runtime_refusal(checked, _service_of)
                if refusal:
                    raise ValueError(refusal)

            # Mark the start time
            self._status.startTime = time.time()

            for env_warn in engine_env_warnings(checked):
                self._status.warnings.append(cap_status_message(env_warn['message']))
                if len(self._status.warnings) > CONST_STATUS_HISTORY_LIMIT:
                    self._status.warnings = self._status.warnings[-CONST_STATUS_HISTORY_LIMIT:]

            # The engine fills no config itself: each control's config reaches
            # it on a binding's open (_caller.config, from caller_config), and,
            # for a self-driven source, which gets no open for its own work, in
            # the task file (_self_driven_configs). The task file is written
            # from a copy, which the writer may change
            spec = copy.deepcopy(self._pipeline)

            # Serialize it for the runtime. The server sends no launch line: the
            # task file holds no secret, and what a task needs of the server
            # rides its flags, its environment or the data channel
            task_file = self._task_file_bytes(spec, self._launcher.task_data_path)

            # The run fetches its own nodes once it has started, into its launch's own folder: runs share
            # no nodes folder, so two of them may run two versions of one node at once. Every control that
            # attaches later runs this engine's spec, so its nodes are these, at these versions
            # Whether the run is its own source's: a private scan or listener
            own_source = self._runs_own_source()
            # Let the copies go out of scope
            del checked, spec

            # VS Code subprocess debugging goes through the python shim (subprocess runtime)
            debug_attach = self._is_debugging() and self._get_attach_subprocesses()
            self._debug_subprocess = not debug_attach

            # Configure data communication; a fresh channel token per start, and
            # only its hash goes on argv — the token itself stays here
            self._data_token = secrets.token_urlsafe(32)
            token_sha256 = hashlib.sha256(self._data_token.encode('utf-8')).hexdigest()

            # The end of the command line; the runtime puts its own part in front
            child_args: List[str] = []
            # Crash dumps, and every option the engine sets on the task's command line, are the
            # operator's call (CONST_OPERATOR_ONLY_ARGS): a pipeline's own --dumps, --autoterm,
            # --monitor, --data_port, --data_host, --data_token_sha256, --oauth-broker,
            # --media-ffmpeg or --media-ffmpeg-timeout is skipped, so a pipe can neither repoint
            # the task's data channel nor name the FFmpeg the media nodes run, or a broker host
            # the Google and Microsoft nodes trust, where the operator set none. Its own
            # --modelserver is skipped where the engine names one (R451). On a hosted or
            # shared-host engine each of these (--modelserver always) REFUSES the start in
            # words naming the option, never its value, and so does every token not starting
            # with '-': the engine runs one as another task file (engLib's executeArguments),
            # a file the tenant names on the platform's host
            hosted_or_shared_host = _is_saas_engine() or self._shares_host()
            user_args = self._launch_args.get('args', [])

            # Step 0: on a hosted or shared-host engine the whole policy (hosted_pipeline_args_refusal) refuses
            # the start in words; past it, every token is an option a pipeline may set there. On every other
            # engine its $ENV[...] part does (pipeline_args_macro_refusal)
            if not (prechecked_args and (not hosted_or_shared_host or _is_saas_engine())):
                if hosted_or_shared_host:
                    refusal = hosted_pipeline_args_refusal(user_args)
                else:
                    refusal = pipeline_args_macro_refusal(user_args)
                if refusal:
                    raise ValueError(refusal)

            engine_modelserver = self._server._config.get('modelserver')
            skipped = (
                CONST_SHARED_ENGINE_ONLY_ARGS
                if hosted_or_shared_host or engine_modelserver
                else CONST_OPERATOR_ONLY_ARGS
            )
            value_follows = False
            for arg in pipeline_arg_tokens(user_args):
                # Step 1: the value token of a skipped option written as two tokens goes with it
                if value_follows:
                    value_follows = False
                    if not arg.startswith('-'):
                        continue
                # Step 2: a skipped option; one of CONST_VALUE_ARGS without its '=' takes the next token
                option = arg.split('=', 1)[0].lower()
                if option in skipped:
                    value_follows = '=' not in arg and option in CONST_VALUE_ARGS
                    continue
                child_args.append(arg)

            # The engine's own options: --dumps always, trace unless the caller set one
            for arg in startup_args():
                option = arg.split('=', 1)[0] + '='
                if option == '--dumps=':
                    child_args.append(arg)
                elif option == '--trace=' and not any(a.startswith(option) for a in child_args):
                    child_args.append(arg)

            await self._send_status_update()

            # Launch subprocess. Identity never travels in the environment —
            # the ROCKETRIDE_* env namespace is caller-influenced by design;
            # it rides each binding's server-set caller context. Neither does
            # a database credential: _build_subprocess_env strips the retired
            # connection-string names, and nothing writes one (R7 §7.4).
            subprocess_env = await self._build_subprocess_env()

            # avoidMocks: strip RR_MOCK so node.py loads real libraries
            if self._pipeline.get('avoidMocks'):
                subprocess_env.pop('RR_MOCK', None)

            # A stop that arrived during the awaits above (building the
            # environment) found no process to end: honour it here instead of
            # starting one
            if self._stop_reason is not None:
                raise self._stopped_before_start()

            # This launch's own folder, as its task sees it: under the engine's folder on this host for a
            # child process, under the image's for a container or a pod (which makes it itself)
            if self._launcher.isolated:
                env_dir = f'{CONST_CONTAINER_ENGINE_DIR}/{CONST_ENVS_DIR}/{self.engine_id}'
            else:
                env_dir = os.path.join(subprocess_runtime.envs_root(), str(self.engine_id))

            # The one place the runtimes differ: a child process or a container
            starting = self._launcher.start(
                LaunchSpec(
                    task_id=self.id,
                    task_file=task_file,
                    token_sha256=token_sha256,
                    env=subprocess_env,
                    args=child_args,
                    modelserver=engine_modelserver,
                    # The server's own settings its tasks need, as flags (R427): read
                    # from this process's environment, never passed in the task's
                    oauth_broker=oauth_broker_url(),
                    media_ffmpeg=media_ffmpeg(),
                    media_ffmpeg_timeout=media_ffmpeg_timeout(),
                    # Tell the task it runs under a hosted engine, and which guards apply (see CONST_HOSTED_CHILD_FLAG)
                    hosted=_is_saas_engine(),
                    shared_host=self._shares_host(),
                    debug_attach=debug_attach,
                    env_dir=env_dir,
                    scrub=self.masked_cut_text,
                    on_hand_over=self._note_hand_over,
                )
            )
            # A task of its own, which a stop cancels: a pod can stay Pending for the whole start timeout
            self._launching = asyncio.create_task(starting)
            try:
                # Shielded: a cancel of this start reaches the runtime's only through _cancel_launching, once
                self._launch = await asyncio.shield(self._launching)
            except asyncio.CancelledError:
                if not asyncio.current_task().cancelling():
                    raise self._stopped_before_start() from None
                # This start itself was cancelled (the server stopping): so is the runtime's; a launch it made is ended
                self._cancel_launching()
                # Waited for through further cancels (a server stop cancels a listener restart twice): the run ends,
                # and a launch it brings is killed, only once the runtime's start has ended
                await wait_through_cancels(self._launching)
                if not self._launching.cancelled():
                    own_failure = self._launching.exception()
                    if own_failure is None:
                        self._launch = self._launching.result()
                        self._process_killed = True
                        self._launch.kill()
                raise
            finally:
                self._launching = None
            del task_file

            # A stop that arrived while the runtime started the task found
            # nothing to end: end the task here
            if self._stop_reason is not None:
                self._launch.kill()
                raise self._stopped_before_start()

            # The stdio reader carries the engine's events, and its end is what
            # ends the run (on_disconnected calls _terminated()). A run without
            # it would leave the process unread, and its exit would release
            # nothing, so a reader that cannot be set up fails the start: the
            # handler below ends what was launched
            # Its lines are logged on the server before they are read as events: masked with the values of every
            # control this engine holds or let go of while it may print them (the server's log, never a caller's)
            self._debug_stdio = TaskEngine.TaskDbgStdio(
                parent_task=self,
                id=self.id,
                process=self._launch.process,
                exit_source=self._launch,
                scrub=self.masked_log_line,
            )
            await self._debug_stdio.connect()

            # Open the run-log continuum of every control holding the engine at
            # start (plan 7.5: one continuum per control; a holder that joins
            # later gets its writer on its first event). Logging is best-effort
            # observability: a failure is logged and that control's run goes
            # unlogged rather than failing execution.
            for key in list(self._holds):
                await self._run_log_for(key)

            # The engine may end during the awaits above: its stdout reader
            # then started _terminated(), which ends the run
            if self._terminated_called:
                return

            # Initialize metrics tracking (uses default sample_interval from
            # constants); the last run's shares were dropped at the top of
            # start_task (R234)
            try:
                # Fresh metrics per engine start. The per-trace accumulators
                # (TaskMetrics.traces) attribute each request tree to its own
                # control (plan 8.2, C.13); the engine-level identity is the
                # private engine's owner, and nobody on a shared engine
                self._task_metrics = TaskMetrics(
                    **self._launch.metrics(),
                    task_status=self._status,
                    on_update_callback=self._on_metrics_updated,
                    attribute=self._attribute_trace,
                    attribute_control=self._attribute_control,
                    own_pipes=bool(self.self_driven),
                    own_source=own_source,
                    ops=self._emit_ops,
                    **self._metrics_identity(),
                )
                self._task_metrics.start_monitoring()
                self.debug_message(f'Started metrics monitoring for PID {self._launch.pid}')
            except Exception as e:
                self._task_metrics = None
                self.debug_message(f'Failed to initialize metrics tracking: {e}')

            # Setup to initializing
            self._status.state = TASK_STATE.INITIALIZING.value

            # Create the periodic status update task
            self._status_update_task = asyncio.create_task(self._status_update_loop())

            # Notify of task action
            # Send out a begin message
            task_message = self.build_event(
                'apaevt_task',
                body={
                    'action': 'begin',
                    'name': self._status.name,
                    'projectId': self.project_id,
                    'source': self.source,
                    # The run's CHAPTER identity: the run-begin marker's
                    # seq (the writer opened just above). Lets clients
                    # synthesize the chapter locally with the exact key
                    # the server's chapter list will carry.
                    'beginSeq': self._chapter_begin_seq(),
                },
                id=self.id,
            )
            await self._forward_task_event(
                EVENT_TYPE.TASK,
                task_message,
            )
            # Broadcast a status change
            await self._send_status_update()

            # And done
            self.debug_message(f'Task started successfully with PID {self._launch.pid}')

        except (Exception, asyncio.CancelledError) as e:
            # A start that fails ends the run, and so does one cancelled part
            # way (the server stopping): nothing else would end it, so it would
            # stay STARTING for good, and a stop that arrived meanwhile would
            # wait for an end that never comes. A process it already launched
            # is ended by the teardown, which records a failed start: a child
            # that exited 0 by itself meanwhile did not complete a run
            self._start_failed = True
            # No failure of its own: this start was cancelled, or its error is the one the server's stop gives
            cut_short = isinstance(e, asyncio.CancelledError) or getattr(e, 'reason', None) == CONST_SHUTDOWN_REASON
            if self._launch is None and not cut_short:
                own_failure = e
            self._failed_by_itself = own_failure is not None
            # stop_starts leaves an engine that runs already, also while its start still sends the begin event
            unstopped = self._stop_reason is None and not self._terminated_called
            if cut_short and unstopped and self._server.is_stopping() is True:
                self._stop_reason = CONST_SHUTDOWN_REASON
            # Masked before the teardown, which stops masking the values of the controls that let go meanwhile: only
            # the error's first characters, so the mask's work on the loop stays small however large the error is
            said = repr(e if own_failure is None else own_failure)
            if len(said) > CONST_STARTUP_FAILURE_KEPT:
                kept = self.masked_cut_text(said[:CONST_STARTUP_FAILURE_KEPT])
                more = len(said) - CONST_STARTUP_FAILURE_KEPT
                # The mask masks a value's start the cut leaves from MIN_TAIL characters: a shorter one is left out
                if kept != credential_scrub.WITHHELD and not kept.endswith(credential_scrub.MASK):
                    short = credential_scrub.MIN_TAIL - 1
                    kept, more = kept[:-short], more + short
                said = f'{kept}... ({more} more characters not shown)'
            else:
                said = self.masked_log_line(said)
            failure = f'Task startup failed: {said}'
            os_error = isinstance(e, OSError) and not isinstance(e, TaskError)
            # Masked before the teardown, as said is; str(e) keeps the path that repr(e) drops
            launch_line = self.masked_log_line(f'Engine "{self.engine_key}" failed to launch: {e}') if os_error else ''
            # A cancel that comes meanwhile (a server stop cancels a listener restart) would leave the run log open
            await finish_through_cancels(self._terminated())
            self.debug_message(failure)
            # The error says what the run's record says: a launched task fails its start in many ways once the stop
            # signals it (a closed pipe)
            ended_by = self._ended_stop[0] if self._ended_stop else self._stop_reason
            if ended_by == CONST_SHUTDOWN_REASON and not cut_short:
                raise self._ended_by_the_servers_stop() from e
            if os_error:
                warning(launch_line)
                reason = e.strerror if e.errno is not None and e.strerror else type(e).__name__
                raise TaskError(
                    TaskError.ENGINE_START_FAILED,
                    f'The engine {self.engine_key!r} could not be launched ({reason})',
                    engineKey=self.engine_key,
                ) from e
            raise

    def _stopped_before_start(self) -> RuntimeError:
        """The error of a start that a stop cut short; when it was the server's own stop, it says so."""
        if self._stop_reason == CONST_SHUTDOWN_REASON:
            return self._ended_by_the_servers_stop()
        return RuntimeError('the task was stopped before it started')

    def _ended_by_the_servers_stop(self, *, start: bool = True) -> TaskError:
        """
        The error of a start that the server's own stop ended, or of a request that waited for it.

        A source that runs by itself works as soon as the runtime handed its task over, before the runtime's start
        returns and before the engine reads running: that run may have done some of its work. Any other takes no
        request before the engine reads running.

        Args:
            start: False for a request that waited to be served: nothing of it ran.
        """
        began = start and self.self_driven and (self._handed_over or self._launch is not None)
        return TaskError.server_stopping(may_have_run=began, engineKey=self.engine_key)

    def _note_hand_over(self) -> None:
        """The runtime hands this run's task over (``LaunchSpec.hand_over``)."""
        self._handed_over = True

    def _cancel_launching(self) -> None:
        """Cancel the runtime's start once: a second would cut short the removal of a runtime not guarding its own."""
        if self._launching is not None and not self._launching.cancelling():
            self._launching.cancel()

    async def _sample_before_signal(self, reason: str) -> Optional[asyncio.CancelledError]:
        """
        Bill what the task used up to now, before a stop signal may end it.

        The sample is taken while the billing gate is open; one that fails is
        logged, and the signal goes on. The signal waits
        ``CONST_METRICS_SIGNAL_WAIT`` for it at most when the user or the TTL
        stops the task. For any other reason (a consent, a connection or a
        deployment withdrawn) it does not wait, and such a stop ends the wait
        of one under way (``stop_task``). A sample not through by then goes on
        beside the signal, and the engine's down report is read as at any end.

        Args:
            reason: Why the task is stopped (``stop_task``).

        Returns:
            The cancel that cut the wait short, which the caller raises once its signal is sent: a
            stop that was cancelled (the server's shutdown does) still signals the task.
        """
        metrics = self._task_metrics
        if metrics is None:
            return None

        async def sample() -> None:
            """The sample; what it fails of is logged."""
            try:
                await metrics.sample_now()
            except Exception as e:  # noqa: BLE001 - a stop never waits on its billing
                self.debug_message(f'The last reading before the stop signal failed: {e}')

        # Kept: the loop holds no strong reference to a task
        self._signal_sample = asyncio.ensure_future(sample())
        self._signal_wait_over = asyncio.get_running_loop().create_future()
        waits = reason in ('user', 'ttl') and not getattr(self, '_signal_at_once', False)
        try:
            await asyncio.wait(
                {self._signal_sample, self._signal_wait_over},
                timeout=CONST_METRICS_SIGNAL_WAIT if waits else 0,
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError as e:
            return e
        return None

    async def stop_task(self, reason: str = 'user', *, graceful: bool = False) -> None:
        """
        Initiate graceful task termination with resource cleanup.

        Returns when the run has ended, or ``CONST_STOP_WAIT_TIMEOUT`` after
        the signals when its runtime did not take them: the engine then stays
        stopping (``left_running``), the task runs on, and a later stop signals
        it again. A launch still starting is cancelled, once: its runtime
        removes what it made, and the start ends the run.

        Args:
            reason: WHY the stop happens — 'user' (explicit request),
                'ttl' (the run window elapsed) or 'shutdown' (the server
                stops). Drives the recorded run outcome: a ttl expiry is a
                successful run, not a cancel.
            graceful: When True, wait up to ``CONST_CANCEL_WAIT_TIMEOUT_SECONDS``
                for in-flight requests to finish before signalling the subprocess.
        """
        if not graceful:
            self._drain_aborted = True
            zero = getattr(self, '_in_flight_zero', None)
            if zero is not None:
                zero.set()
        if reason not in ('user', 'ttl'):
            # The stop under way holds the lock: its wait for billing ends now (_sample_before_signal)
            self._signal_at_once = True
            over = getattr(self, '_signal_wait_over', None)
            if over is not None and not over.done():
                over.set_result(None)

        try:
            # Prevent race conditions
            async with self._termination_lock:
                # The running task (a process, or a container behind the docker CLI)
                engine = self._launch

                # Mark as a requested stop and block new operations
                if self.is_live:
                    self.state = EngineState.STOPPING
                self._stop_count += 1
                self._stop_reason = reason

                # Let requests already in flight finish and return their answers
                # before SIGTERM tears their pipe down mid-node. Non-graceful
                # stops (operator, revoked credential) skip or wake the drain.
                # Every stop still sends SIGTERM with the full cancel-wait grace
                # window so the engine runs its end hooks, writes its final
                # metrics snapshot, and (on k8s) receives the pod delete SIGTERM
                # before kill() closes attach stdin.
                if (
                    graceful
                    and not self._is_terminating
                    and not getattr(self, '_drain_aborted', False)
                    and engine is not None
                    and engine.returncode is None
                    and getattr(self, '_in_flight', 0) > 0
                ):
                    zero = getattr(self, '_in_flight_zero', None)
                    if zero is None:
                        zero = asyncio.Event()
                        self._in_flight_zero = zero
                    self.debug_message(f'Waiting for {self._in_flight} in-flight request(s) before termination')
                    loop = asyncio.get_running_loop()
                    drain_deadline = loop.time() + CONST_CANCEL_WAIT_TIMEOUT_SECONDS
                    try:
                        while getattr(self, '_in_flight', 0) > 0 and not getattr(self, '_drain_aborted', False):
                            remaining = drain_deadline - loop.time()
                            if remaining <= 0:
                                break
                            zero.clear()
                            await asyncio.wait_for(zero.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
                    except asyncio.CancelledError:
                        self._is_terminating = True
                        if engine is not None and engine.returncode is None:
                            # As below: read first, and a second cancel cuts the wait, never the signal
                            await self._sample_before_signal(reason)
                            with contextlib.suppress(ProcessLookupError):
                                engine.terminate()
                        raise

                self._is_terminating = True

                self._cancel_launching()
                if engine is None:
                    # The start ends the run once its runtime has undone it, and it may have failed before this stop
                    self._mark_run_logs_ending()

                # Handle subprocess termination
                if engine is not None and engine.returncode is None:
                    self.debug_message('Initiating subprocess termination')

                    # Graceful shutdown with timeout
                    try:
                        # Phase 1: Graceful termination
                        self.debug_message('Sending termination signal to subprocess')
                        # What the task used up to now is read first: once the signal is taken the
                        # process, container or pod may be gone before the next sample
                        cut = await self._sample_before_signal(reason)
                        try:
                            engine.terminate()
                        finally:
                            if cut is not None:
                                raise cut

                        try:
                            await asyncio.wait_for(engine.wait(), timeout=CONST_CANCEL_WAIT_TIMEOUT_SECONDS)
                            self.debug_message('Subprocess terminated gracefully')
                        except asyncio.TimeoutError:
                            # Phase 2: Force termination
                            self.debug_message('Graceful termination timed out, force-killing subprocess')
                            cut = await self._sample_before_signal(reason)
                            try:
                                engine.kill()
                            finally:
                                if cut is not None:
                                    raise cut

                            try:
                                await asyncio.wait_for(engine.wait(), timeout=CONST_CANCEL_WAIT_TIMEOUT_SECONDS)
                                self.debug_message('Subprocess force-terminated successfully')
                            except asyncio.TimeoutError:
                                self.debug_message('Warning: Subprocess did not respond to force termination')

                    except Exception as e:
                        self.debug_message(f'Error during subprocess termination: {e}')

                # Wait for completion, for a while: a runtime that did not take the signals (a docker
                # kill or a pod delete refused) leaves the task running, and a later stop sends them again
                deadline = time.monotonic() + CONST_STOP_WAIT_TIMEOUT
                while self._status.state not in [TASK_STATE.COMPLETED.value, TASK_STATE.CANCELLED.value]:
                    if time.monotonic() >= deadline:
                        message = (
                            f'Engine "{self.engine_key}" did not end within {CONST_STOP_WAIT_TIMEOUT:g}s '
                            'after its stop signals and is left running; a later stop signals it again'
                        )
                        warning(message)
                        self.debug_message(message)
                        self._gave_up = True
                        return
                    await asyncio.sleep(0.1)

        except Exception as e:
            self.debug_message(f'Unexpected error during task termination: {e}')
