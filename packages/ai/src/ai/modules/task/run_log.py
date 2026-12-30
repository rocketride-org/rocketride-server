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

# =============================================================================
# RUN LOG — per-task JSONL event continuum (writer + shared plumbing)
#
# ONE continuous log per task identity (projectId.source.runKind): runs are
# chapters (lifecycle marker events) inside the stream, never separate files.
# The supervisor appends stamped events to a local SPOOL segment, seals it at
# a size threshold (plus a slow daily backstop) AND at every run end, and
# uploads each sealed segment as an immutable store object — so a finished
# run is fully durable in the store immediately. A small CONTROL FILE per
# stream is the time/seq -> segment routing table, the spooled/uploaded
# location ledger, and the chapters (tracks) cache that powers the UI
# activity bar.
#
# Design invariants (see the run-logging plan):
#   * Every store object is written exactly once and never modified.
#   * State flips to 'uploaded' BEFORE any spool delete (ordering invariant).
#   * Spool deletes are lease-deferred so readers never lose a file mid-read.
#   * Recovery is STORE-SIDE ONLY: the spool is ephemeral (K8s container);
#     the spool of a server process that is gone is deleted at startup,
#     never salvaged.
#   * A server process spools under a folder of its own, named with its pid:
#     a starting server never touches the spool of one that is running.
#   * One writer per stream in a process; the next open waits on the stream
#     lock, which the previous writer holds until its final catalog is stored.
#   * No tokens in paths or log content — identity is projectId.source.runKind.
# =============================================================================

import bisect
import copy
import os
import re
import json
import hashlib
import logging
import posixpath
import stat
import threading
import time
import shutil
import asyncio
import tempfile
import uuid
import weakref
from collections import OrderedDict, deque
from dataclasses import dataclass, replace as dataclass_replace
from typing import TYPE_CHECKING, Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlsplit

from rocketlib import extended_length_path

from ai.constants import (
    CONST_LOG_SEGMENT_BYTES,
    CONST_LOG_BACKSTOP_SEAL_SECONDS,
    CONST_LOG_RETAINED_BYTES,
    CONST_LOG_SEGMENTS,
    CONST_LOG_CHAPTERS,
    CONST_LOG_EVENT_PAYLOAD_BYTES,
    CONST_LOG_HISTORY_SECONDS,
    CONST_LOG_STATUS_SAMPLE_SECONDS,
    CONST_LOG_STOP_SEAL_SECONDS,
    CONST_SHUTDOWN_REASON,
    CONST_LOG_READ_MAX_EVENTS,
    CONST_LOG_READ_MAX_BYTES,
    CONST_LOG_SEGMENT_FETCH_BYTES,
    CONST_LOG_KF_CLOSED_TRACES,
    CONST_LOG_KF_SCROLLBACK_LINES,
    CONST_LOG_KF_SCROLLBACK_LINE_CHARS,
    CONST_LOG_KF_OPEN_CEILING,
)

from rocketride._json_numbers import dumps_json
from ai.account.audience import parse_owner
from ai.account.roots import format_root
from ai.account.store import StorageError, StorageNotFoundError, Store
from ai.common.utils.worker_permit import WorkerPermit

from .caller_stamp import TRACE_LEVELS
from .run_log_seal import (
    ESCAPE,
    SEAL_STAMP,
    SEAL_VERSION,
    TOKEN_END,
    TOKEN_START,
    escape,
    escape_record,
    is_sealed_record,
)
from .task_home import _is_link_status, _server_running
from rocketlib import warning

if TYPE_CHECKING:
    from ai.account.file_store import FileStore

    from .task_control import TaskControl

# =============================================================================
# CONSTANTS
# =============================================================================

# Control-file schema version (first field of the control file).
# v2: segments open with a keyframe preamble and interior events may carry
# same-segment delta bodies (see SEGMENT CODEC below).
LOG_SCHEMA_VERSION = 2

# How often the background worker checks the backstop seal and drains uploads.
_WORKER_INTERVAL_SECONDS = 60.0

# Spool root default — the system temp dir itself unless overridden via env.
# K8s deployments point the env override at an emptyDir. Every server process
# spools under a folder of its own inside the root (process_spool_dir).
_SPOOL_ROOT_ENV = 'RR_LOG_SPOOL_ROOT'

# The start of a server process's spool folder name, in the spool root:
# 'rocketride-log-spool-{server pid}-{random}'. The pid lets a starting
# server tell a running server's spool from one whose server is gone; the
# random part keeps a later process that got the same pid out of its folder.
_SPOOL_DIR_PREFIX = 'rocketride-log-spool-'

# How long a spool file lying directly in the spool root (where a server that
# has no folder of its own spools) must be unmodified before the startup
# sweep deletes it: such a server may be running, and nothing names it.
_FLAT_SPOOL_STALE_SECONDS = 24 * 60 * 60

# How long a dead server's spool folder that salvage could not finish is kept
# for a later start to retry. After it the folder is logged and removed, so an
# error that never clears (a stream whose control file is gone for good) does
# not keep the folder on disk forever.
_PRESERVED_SPOOL_MAX_SECONDS = 7 * _FLAT_SPOOL_STALE_SECONDS

# The file salvage leaves in a dead server's spool folder the first time it keeps
# it: its mtime is when the cap above starts counting (``_kept_since``)
_KEPT_MARKER = '.salvage-kept'

# This process's spool folder per spool root: root -> (pid that made it, path).
_PROCESS_SPOOL_DIRS: Dict[str, Tuple[int, str]] = {}


def default_spool_root() -> str:
    """Resolve the spool root directory (env override or system temp)."""
    return os.environ.get(_SPOOL_ROOT_ENV) or tempfile.gettempdir()


def _normalize_endpoint_url(raw: Optional[str]) -> str:
    """Normalize an optional endpoint URL for identity hashing without keeping credentials."""
    text = (raw or '').strip()
    if not text:
        return ''
    parts = urlsplit(text)
    if parts.scheme and parts.hostname:
        host = parts.hostname.lower()
        port = f':{parts.port}' if parts.port is not None else ''
        path = parts.path.rstrip('/')
        return f'{parts.scheme.lower()}://{host}{port}{path}'
    return text.rstrip('/').lower()


def _configured_s3_endpoint(region: str) -> str:
    """The S3 endpoint boto3 resolves when the store names none, or '' when that is AWS's own.

    The S3 store passes ``endpoint_url=None`` when its credentials name no
    endpoint, and boto3 then reads one from the environment or the active
    AWS profile (its ``endpoint_url``, or its ``services`` section). The same
    resolution is asked for here, with placeholder keys so no credential is
    looked up or kept, and nothing is sent.
    """
    try:
        import boto3

        client = boto3.session.Session().client(
            's3', region_name=region, aws_access_key_id='spool-tag', aws_secret_access_key='spool-tag'
        )
        resolved = str(client.meta.endpoint_url or '')
    except Exception:
        return ''
    host = (urlsplit(resolved).hostname or '').lower()
    if not host or host == 'amazonaws.com' or host.endswith('.amazonaws.com'):
        return ''
    return _normalize_endpoint_url(resolved)


def _canonical_store_namespace(url: str, secret_key: Optional[str] = None) -> str:
    """Build a credential-free canonical namespace string covering backend endpoint, account, bucket, and root."""
    from ai.account.store import split_store_target

    low = url.lower()
    if low.startswith('filesystem://'):
        return 'filesystem://' + _same_path_key(url[len('filesystem://') :])

    creds: Dict[str, Any] = {}
    if secret_key and secret_key.strip():
        try:
            parsed = json.loads(secret_key)
            if isinstance(parsed, dict):
                creds = parsed
        except ValueError:
            pass

    if low.startswith('s3://'):
        bucket, prefix = split_store_target(url[len('s3://') :], allow_legacy_s3=True)
        bucket = bucket.rsplit('@', 1)[-1]
        endpoint = _normalize_endpoint_url(
            creds.get('endpoint') or os.environ.get('AWS_ENDPOINT_URL_S3') or os.environ.get('AWS_ENDPOINT_URL')
        )
        if not endpoint:
            # The endpoint the S3 store's client resolves from the AWS profile, in the region it gives it
            endpoint = _configured_s3_endpoint(str(creds.get('region') or 'us-east-1'))
        region = (
            str(
                creds.get('region')
                or os.environ.get('AWS_REGION')
                or os.environ.get('AWS_DEFAULT_REGION')
                or 'us-east-1'
            )
            .strip()
            .lower()
        )
        return f's3|endpoint={endpoint}|region={region}|bucket={bucket}|prefix={prefix}'

    if low.startswith('azureblob://') or low.startswith('azure://'):
        path_part = url[len('azureblob://') :] if low.startswith('azureblob://') else url[len('azure://') :]
        container, prefix = split_store_target(path_part)
        container = container.rsplit('@', 1)[-1]
        account_name = str(creds.get('account_name') or '').strip().lower()
        blob_endpoint = ''
        endpoint_suffix = ''
        conn_str = creds.get('connection_string')
        if isinstance(conn_str, str) and conn_str.strip():
            kv: Dict[str, str] = {}
            for item in conn_str.split(';'):
                if '=' in item:
                    k, v = item.split('=', 1)
                    kv[k.strip().lower()] = v.strip()
            if kv.get('accountname'):
                account_name = kv['accountname'].lower()
            if kv.get('blobendpoint'):
                blob_endpoint = _normalize_endpoint_url(kv['blobendpoint'])
            if kv.get('endpointsuffix'):
                endpoint_suffix = kv['endpointsuffix'].lower()
        return (
            f'azure|account={account_name}|endpoint={blob_endpoint}|suffix={endpoint_suffix}'
            f'|container={container}|prefix={prefix}'
        )

    return _normalize_endpoint_url(url) or url.rstrip('/')


def _store_tag() -> Optional[str]:
    """Short fingerprint of the resolved store namespace (excluding credentials)."""
    try:
        url = os.environ.get('RR_STORE_URL') or Store._get_default_storage_url()
        url = Store._expand_url_path(url)
        namespace = _canonical_store_namespace(url, os.environ.get('RR_STORE_SECRET_KEY'))
    except Exception:
        return None
    return hashlib.sha256(namespace.encode('utf-8')).hexdigest()[:12]


def process_spool_dir(spool_root: Optional[str] = None) -> str:
    """
    This server process's own spool folder under the spool root, made on first use.

    Writer and reader of one process both resolve spool files here, so they
    agree on every path; another server on the machine has another folder,
    and neither reads, writes nor sweeps the other's while it runs
    (``sweep_spool_root``).

    Args:
        spool_root: The spool root; defaults to ``default_spool_root()``.

    Returns:
        The folder's path: ``{root}/rocketride-log-spool-{pid}-{random}``.

    Raises:
        OSError: The folder could not be made.
    """
    root = spool_root or default_spool_root()
    pid = os.getpid()
    # One folder per process and root: a child forked from a server has
    # another pid, and makes its own
    made = _PROCESS_SPOOL_DIRS.get(root)
    if made is not None and made[0] == pid:
        return made[1]
    os.makedirs(root, exist_ok=True)
    tag = _store_tag()
    prefix = f'{_SPOOL_DIR_PREFIX}{pid}-s{tag}-' if tag else f'{_SPOOL_DIR_PREFIX}{pid}-'
    path = tempfile.mkdtemp(prefix=prefix, dir=root)
    _PROCESS_SPOOL_DIRS[root] = (pid, path)
    return path


# =============================================================================
# IDENTITY / PATH HELPERS
# =============================================================================
#
# Store paths are RELATIVE — they go through the account FileStore, which
# scopes everything under users/<clientId>/files/ itself (the userId never
# appears in log paths; the logs land in the user's visible file area):
#     .logs/{projectId}/{source}.{runKind}.{segmentId:06d}.jsonl
#     .logs/{projectId}/{source}.{runKind}.json            (control)
# or, for a stream that cannot have these names, tagged ones (find_log):
#     .logs/{projectId}/{source}.{runKind}.{tag}.json      (each id cut short)
# Spool files are FLAT in the server process's spool folder
# (process_spool_dir) and DO carry the owner's scope id (one folder serves
# every owner the process runs for):
#     {spoolRoot}/rocketride-log-spool-{pid}-{random}/
#         {scopeId}.{projectId}.{source}.{runKind}.{segmentId:06d}.jsonl


def _sanitize(part: str) -> str:
    """
    Sanitize one identity component for use in file/object names.

    Keeps [A-Za-z0-9_-]; everything else becomes '_'. Defensive: source ids
    are engine config ids and normally already safe.
    """
    return re.sub(r'[^A-Za-z0-9_\-]', '_', part or '')


# The longest file or folder name a disk takes, in bytes (ids are ASCII by now), and
# how much of each id a tagged name keeps: short enough that every tagged name fits.
_NAME_MAX = 255
_TAGGED_ID_CHARS = 60


def _version_segment(version: Optional[int]) -> str:
    """The pinned-version segment of a stream (plan 7.5, C.36): ``.v000012``, or '' for the published version."""
    return '' if version is None else f'.v{int(version):06d}'


def stream_name(project_id: str, source: str, run_kind: str, version: Optional[int] = None) -> str:
    """Build the stream's base name: '{projectId}.{source}.{runKind}', plus '.v{NNNNNN}' for a pinned version."""
    return f'{_sanitize(project_id)}.{_sanitize(source)}.{_sanitize(run_kind)}{_version_segment(version)}'


def _store_base(project_id: str, source: str, run_kind: str, version: Optional[int], tag: str) -> str:
    """What every store name of one stream starts with; with a ``tag`` (``find_log``), the tagged form of it."""
    folder, name = _sanitize(project_id), _sanitize(source)
    if tag:
        folder = folder if len(folder) <= _NAME_MAX else f'{folder[:_TAGGED_ID_CHARS]}.{tag}'
        name = f'{name[:_TAGGED_ID_CHARS]}.{tag}'
    return f'.logs/{folder}/{name}.{_sanitize(run_kind)}{_version_segment(version)}'


def control_store_path(
    project_id: str, source: str, run_kind: str, version: Optional[int] = None, tag: str = ''
) -> str:
    """FileStore-relative path of a stream's control file (per stream)."""
    return f'{_store_base(project_id, source, run_kind, version, tag)}.json'


def delete_tombstone_path(
    project_id: str, source: str, run_kind: str, version: Optional[int] = None, tag: str = ''
) -> str:
    """FileStore-relative path of a stream's dot-prefixed delete-all tombstone; tagged like its catalog (find_log)."""
    folder, name = _store_base(project_id, source, run_kind, version, tag).rsplit('/', 1)
    return f'{folder}/.{name}.deleted'


def segment_store_path(
    project_id: str, source: str, run_kind: str, segment_id: int, version: Optional[int] = None, tag: str = ''
) -> str:
    """FileStore-relative path of one sealed segment object."""
    return f'{_store_base(project_id, source, run_kind, version, tag)}.{segment_id:06d}.jsonl'


# Spool filename pattern — our runKind token, an optional pinned-version
# segment, then the 6-digit segment id. The startup sweep matches it against
# files lying directly in the spool root (the layout of a server that has no
# folder of its own); anchored so the sweep can NEVER touch anything but
# run-log spool files in the shared temp dir.
_SPOOL_FILE_RE = re.compile(r'^[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*\.(?:dev|deploy)(?:\.v\d{6})?\.\d{6}\.jsonl$')
_SPOOL_PARTS_RE = re.compile(
    r'^([A-Za-z0-9_\-]+)\.([A-Za-z0-9_\-]+)\.([A-Za-z0-9_\-]+)\.(dev|deploy)(?:\.v(\d{6}))?\.(\d{6})\.jsonl$'
)


def spool_path(spool_dir: str, scope_id: str, stream: str, segment_id: int, tag: str = '') -> str:
    """Flat local spool file for one segment: '{scopeId}.{stream}.{id}.jsonl' in ``spool_dir``.

    The scope id (the owner's kind and id — see scope_paths) qualifies the
    flat name so equal streams in different scopes never collide in one
    folder. ``spool_dir`` is the folder itself: the server process's own
    (``process_spool_dir``) for every writer and reader of a server. With a
    ``tag`` (``find_log``) the ids are cut and the tag follows them. On Windows,
    where a whole path of 260 characters is refused though each name in it fits,
    the path is in the form that has no such limit (``extended_length_path``).
    """
    scope = _sanitize(scope_id)
    if tag:
        project_id, source, rest = stream.split('.', 2)
        cut = (part[:_TAGGED_ID_CHARS] for part in (scope, project_id, source))
        name = f'{".".join(cut)}.{tag}.{rest}.{segment_id:06d}.jsonl'
    else:
        name = f'{scope}.{stream}.{segment_id:06d}.jsonl'
    return extended_length_path(os.path.join(spool_dir, name))


def scope_paths(owner: str) -> 'tuple[str, str]':
    """The continuum's scope: (store path prefix, scope id) — ONE helper, from the run's OWNER (plan 7.5).

    A run's log lives in its OWNER's tree: ``=user/<uid>/`` for a user-owned
    run (a pipeline the caller sent, a personal @me deploy, a caller's own @public run),
    ``=team/<tid>/`` for a team-owned one (teammates with monitor rights
    watch and replay it), ``=org/<oid>/`` for an org-owned one (@org, an
    unattended @public run; the org's admins watch it). The prefix is the
    owner's id root (plan 2.5), which the internal identity the writer and
    the reader act through resolves by id. A sent pipeline's continuum and a
    publication's of one owner are told apart by the run kind (``dev`` or
    ``deploy``) already in every stream name.

    The scope id (``<kind>-<id>``) qualifies SPOOL filenames and the writer
    registry so the same stream name in two scopes (Staging vs Production
    deploying one project; the OSS user, team and org, all ``local``) can
    never collide on one host.

    Both RunLogWriter and RunLogReader derive their paths from this single
    function, and a reader of a completed run passes the owner string its
    task row carried — writer and reader cannot disagree about where a
    stream lives.

    Args:
        owner: ``=user/<uid>``, ``=team/<tid>`` or ``=org/<oid>``.

    Raises:
        ValueError: The text is no owner, or its id is not usable as a path
            segment (AudienceError and RootError are ValueErrors).
    """
    decoded = parse_owner(owner)
    return (format_root(decoded.kind, decoded.id, by_id=True) + '/', f'{decoded.kind}-{decoded.id}')


# Which stream each plain spool name went to in this process, and where its catalog is, by the name's lower-case form.
# Filled only where the spool folder ignores case, so that two streams never write one file, whatever the store thinks
# of case.
_SPOOL_HOLDERS: Dict[str, Tuple[str, str]] = {}


def _ignores_case(folder: str) -> bool:
    """Whether ``folder`` lies on a disk that ignores upper and lower case: asked of the disk, not of the system."""
    parent, name = os.path.split(os.path.abspath(folder))
    return os.path.exists(os.path.join(parent, name.swapcase()))


def log_tag(scope_id: str, project_id: str, source: str) -> str:
    """The part that sets a tagged name apart: a hash of the exact ids, in letters that survive any disk."""
    return hashlib.sha256(f'{scope_id}/{project_id}/{source}'.encode('utf-8')).hexdigest()[:16]


async def find_log(
    store: 'FileStore',
    owner: str,
    project_id: str,
    source: str,
    run_kind: str,
    version: Optional[int],
    spool_root: str,
    *,
    opening: bool = False,
) -> Tuple[str, str, Optional[bytes]]:
    """
    Decide a stream's file names: the ONE place that does, for its writer and for every read and delete. Only a read
    of a raw segment while the store cannot be read goes without it (``own_spool_tag``, with the same spool rule).

    A stream has its plain names unless it cannot: a name is over ``_NAME_MAX``, or, on a disk that ignores case,
    the plain catalog is the one of another stream whose ids differ only by case. It then has tagged names: the
    start of its ids and a hash of the exact ids. A plain catalog that cannot be read, or names no ids, is this
    stream's unless it has a tagged one, or another such stream has the name (``_is_held``). A tag follows a dot,
    which no id holds, so a tagged name is never another stream's plain one. The stream's identity (``stream_name``,
    ``writer_key``, what its sealed values are bound to) never changes with its file names.

    A writer calls this under the stream's lock, which streams differing only by case share (``stream_lock``), and
    stores its catalog before it lets go: the next such stream then finds whose the plain name is.

    Args:
        store: The internal-identity FileStore the stream lives in.
        owner: The stream's owner (``scope_paths``).
        project_id: Pipeline project id.
        source: Source component id.
        run_kind: 'dev' or 'deploy'.
        version: The pinned version, or None.
        spool_root: The folder its spool files are in.
        opening: True for a writer, which takes its spool name; a reader only asks.

    Returns:
        ``(store tag, spool tag, stored catalog)``: '' for plain names, None for a stream with no catalog.

    Raises:
        StorageError: The store failed; only "not found" reads as no catalog.
    """
    prefix, scope_id = scope_paths(owner)
    stream = stream_name(project_id, source, run_kind, version)
    key, tag = writer_key(scope_id, stream), log_tag(scope_id, project_id, source)
    path = prefix + control_store_path(project_id, source, run_kind, version)
    spooled = spool_path(spool_root, scope_id, stream, 0)

    # Step 1: the store names. The segments' are the longest
    longest = segment_store_path(project_id, source, run_kind, 0, version)
    fits = all(len(part) <= _NAME_MAX for part in longest.split('/'))
    raw = await _read_catalog(store, path) if fits else None
    ours = _is_catalog_of(raw, project_id, source)
    store_tag = ''
    if not ours:
        tagged = await _read_catalog(store, prefix + control_store_path(project_id, source, run_kind, version, tag))
        held = await _is_held(store, key, raw, spooled)
        # A run whose catalog the store refused may have left its first file in the spool, under its tagged name
        waits = raw is None and os.path.exists(spool_path(spool_root, scope_id, stream, 0, tag))
        if tagged is not None or ours is False or not fits or held or waits:
            store_tag, raw = tag, tagged

    # Step 2: the spool names, longer than the store's, and on a disk of their own
    return store_tag, _spool_tag(spool_root, spooled, key, path, store_tag, tag, opening), raw


def _spool_tag(spool_root: str, spooled: str, key: str, path: str, store_tag: str, tag: str, opening: bool) -> str:
    """
    A stream's spool tag (``find_log``): its store tag, else ``tag`` when its plain spool name is too long or, where the
    spool folder ignores case, taken by another stream (``_SPOOL_HOLDERS``), else ''. Asks nothing of the store.
    """
    spool_tag = store_tag or (tag if len(os.path.basename(spooled)) > _NAME_MAX else '')
    if not spool_tag and _ignores_case(spool_root):
        if opening:
            _SPOOL_HOLDERS.setdefault(spooled.lower(), (key, path))
        holder, _ = _SPOOL_HOLDERS.get(spooled.lower(), (key, path))
        spool_tag = '' if holder == key else tag
    return spool_tag


def own_spool_tag(
    owner: str, project_id: str, source: str, run_kind: str, version: Optional[int], spool_root: str, seg_id: int
) -> Optional[str]:
    """
    The spool tag of a stream's file that waits in the spool, found without the store, for a read while it fails.

    The file can be under one of two names: its tagged one, which is its own alone, or the one ``find_log`` gives it when
    the store gives it no tag (``_spool_tag``). When only one of them is there, that one is the stream's own.

    Returns:
        The tag ('' for the plain name), or None when neither is there, or both are and only the store could say which.
    """
    _, scope_id = scope_paths(owner)
    stream = stream_name(project_id, source, run_kind, version)
    key, tag = writer_key(scope_id, stream), log_tag(scope_id, project_id, source)
    names = {tag, _spool_tag(spool_root, spool_path(spool_root, scope_id, stream, 0), key, '', '', tag, False)}
    there = [name for name in names if os.path.exists(spool_path(spool_root, scope_id, stream, seg_id, name))]
    return there[0] if len(there) == 1 else None


async def _read_catalog(store: 'FileStore', path: str) -> Optional[bytes]:
    """A stored catalog's bytes, or None when there is none; any other failure of the store propagates."""
    try:
        return await store.read(path)
    except StorageNotFoundError:
        return None


async def _is_held(store: 'FileStore', key: str, raw: Optional[bytes], spooled: str) -> bool:
    """
    Whether another stream, whose ids differ from ``key``'s only by case, has the plain name, though ``raw`` is silent.

    ``raw`` is the plain catalog as ``key`` finds it: one that names no ids or cannot be read, or None. The other
    stream is one that is live, or whose first spool file (``spooled``, as ``key`` would name it) still waits to be
    stored; the second is known only where the spool folder ignores case.
    It has the name when the same is found under its own spelling. With no catalog under either, what the store makes
    of case cannot be seen, and the safe answer is yes.
    """
    paths = [
        writer._control_path()
        for other, writer in WRITERS.items()
        if other != key and other.lower() == key.lower() and writer.is_live and not writer._store_tag
    ]
    holder, path = _SPOOL_HOLDERS.get(spooled.lower(), (key, ''))
    if holder != key and os.path.exists(spooled):
        paths.append(path)
    for path in paths:
        if await _read_catalog(store, path) == raw:
            return True
    return False


def _is_catalog_of(raw: Optional[bytes], project_id: str, source: str) -> Optional[bool]:
    """Whether a stored catalog is this stream's; None when there is none, or it does not say whose it is."""
    try:
        control = json.loads(raw or b'')
        ids = [control.get('projectId'), control.get('source')]
    except (ValueError, AttributeError):
        return None
    if not all(ids):
        return None
    return [_sanitize(str(part)) for part in ids] == [_sanitize(project_id), _sanitize(source)]


# =============================================================================
# SEGMENT LEASES — deferred deletes under concurrent readers
# =============================================================================


class SegmentLeases:
    """
    In-process read leases over spool segment files.

    Readers acquire a lease around file access; deleters route every spool
    delete through release-time processing: if a file is leased, its delete is
    DEFERRED (never skipped) and executed when the last lease drops. Protected
    by a tiny lock (never held across ``os.remove``) so worker threads inside
    ``run_in_executor`` can acquire and release leases safely in their own
    ``try/finally`` even when an awaiting asyncio task is cancelled.
    """

    def __init__(self) -> None:
        """Initialize empty lease and deferred-delete tables."""
        self._lock = threading.Lock()
        # path -> active lease count
        self._leases: Dict[str, int] = {}
        # paths whose delete was requested while leased
        self._pending_delete: set = set()

    def acquire(self, path: str) -> None:
        """Take a read lease on ``path``."""
        with self._lock:
            self._leases[path] = self._leases.get(path, 0) + 1

    def release(self, path: str) -> None:
        """Drop a read lease; execute a deferred delete at refcount zero."""
        should_remove = False
        with self._lock:
            count = self._leases.get(path, 0) - 1
            if count > 0:
                self._leases[path] = count
                return
            self._leases.pop(path, None)
            if path in self._pending_delete:
                self._pending_delete.discard(path)
                should_remove = True
        if should_remove:
            _try_remove(path)

    def delete(self, path: str) -> None:
        """Delete ``path`` now, or defer until its last lease drops."""
        with self._lock:
            if self._leases.get(path, 0) > 0:
                self._pending_delete.add(path)
                return
        _try_remove(path)


def _file_sha256(path: str) -> Optional[str]:
    """The SHA-256 of a file's bytes, in hex; None when the file cannot be read."""
    digest = hashlib.sha256()
    try:
        with open(path, 'rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


def _try_remove(path: str) -> None:
    """Remove a file, ignoring races where it is already gone."""
    try:
        os.remove(path)
    except OSError:
        pass


# Module-wide lease table — shared by the writer's janitor and (L3+) readers.
LEASES = SegmentLeases()

# Registry of ACTIVE writers by (scope_id, stream) — lets rrext_log's delete
# coordinate with a live stream (change the live writer's catalog under the
# stream's lock) and lets L5 compose reads with a live in-memory tail.
WRITERS: Dict[str, 'RunLogWriter'] = {}


def writer_key(scope_id: str, stream: str) -> str:
    """Registry key for an active writer (scope-qualified — see scope_paths)."""
    return f'{scope_id}/{stream}'


# One lock per stream, shared by every writer of that stream in the process
# (and by a reader's delete): keyed like WRITERS and by the event loop it serves,
# and kept only while a writer or a delete in flight refers to it, so a stream
# with no writer keeps no lock.
_STREAM_LOCKS: 'weakref.WeakValueDictionary[Tuple[Any, str], asyncio.Lock]' = weakref.WeakValueDictionary()

# Per-(loop, stream_key) set of in-flight backend write tasks so a cancelled
# storage write whose backend ignores cancellation cannot race a successor open
# or delete on the same stream.
_STREAM_STORAGE_WRITES: Dict[Tuple[Any, str], Set[asyncio.Task]] = {}

# In-process unpersisted final catalogs keyed by stream_key: when end_run seals
# the final segment to local spool on this host but the store write fails or
# times out, a same-process successor whose spool still holds that sealed file
# adopts this catalog instead of losing the restart close and final tail.
# Value: (catalog_copy, sealed_seg_id, spool_root).
_UNPERSISTED_CONTROLS: Dict[str, Tuple[Dict[str, Any], int, str]] = {}


class StreamStorageFencedError(StorageError):
    """Raised when a stream still has an in-flight backend write from a retired writer."""


def has_inflight_storage_writes(key: str) -> bool:
    """Return True when ``key`` has an unfinished backend write task on the running loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    bucket = _STREAM_STORAGE_WRITES.get((loop, key))
    return bool(bucket and any(not t.done() for t in bucket))


async def _fenced_put_bytes(stream_key: str, store: Any, path: str, data: bytes) -> None:
    """Run ``store.put_bytes`` tracked under ``stream_key``'s storage fence."""
    loop = asyncio.get_running_loop()
    slot = (loop, stream_key)
    task = asyncio.create_task(store.put_bytes(path, data))
    _STREAM_STORAGE_WRITES.setdefault(slot, set()).add(task)

    def _on_done(t: asyncio.Task) -> None:
        if not t.cancelled():
            try:
                t.exception()
            except Exception:
                pass
        bucket = _STREAM_STORAGE_WRITES.get(slot)
        if bucket is not None:
            bucket.discard(t)
            if not bucket:
                _STREAM_STORAGE_WRITES.pop(slot, None)

    task.add_done_callback(_on_done)
    # Shielded: a cancelled caller must not end the tracked task while a thread-backed
    # store (S3, Azure) is still writing, since a cancel does not stop that thread. The
    # task, and so the fence, lasts until the backend call returns; a successor open
    # meanwhile raises StreamStorageFencedError and is deferred
    await asyncio.shield(task)


def stream_lock(key: str) -> asyncio.Lock:
    """
    The lock of the stream ``key`` on the running event loop, made on first use.

    Every writer of one stream holds the same lock (``RunLogWriter._lock``):
    the open's catalog read, the run end's seal, upload and final catalog
    write, the worker's flush and a reader's delete all take it. A writer
    opened while the stream's previous writer is closing therefore reads the
    catalog that close stored, never the one from before its seal.

    An asyncio lock binds to the loop of its first contended wait and
    refuses any other loop after it, and a writer can outlive its loop (a
    reference cycle keeps it until a collection): the lock is therefore one
    per loop and stream, never handed to a writer made on another loop.

    Streams whose ids differ only by case share one lock, on every system:
    on a disk that ignores case they meet on one file name, and the open of
    one must see the catalog the other stored (``find_log``).

    Args:
        key: The stream's registry key (``writer_key``).

    Returns:
        The stream's lock.
    """
    # The loop the lock will serve: the running one (None outside any loop)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    # The stream's lock on that loop, while any writer or delete refers to it; else a new one
    slot = (loop, key.lower())
    lock = _STREAM_LOCKS.get(slot)
    if lock is None:
        lock = asyncio.Lock()
        _STREAM_LOCKS[slot] = lock
    return lock


def continuum_key(owner: str, project_id: str, source: str, run_kind: str, version: Optional[int] = None) -> str:
    """
    The registry key of a control's continuum (``writer_key``), from the control's identity.

    Args:
        owner: The control's owner string (``scope_paths``).
        project_id: The control's project.
        source: The control's source.
        run_kind: The control's run kind.
        version: The control's pinned version, or None.

    Returns:
        The key its writer registers under (``RunLogWriter.key``).

    Raises:
        ValueError: The owner text is no owner (``scope_paths``).
    """
    _prefix, scope_id = scope_paths(owner)
    return writer_key(scope_id, stream_name(project_id, source, run_kind, version))


def live_writer(
    owner: str, project_id: str, source: str, run_kind: str, version: Optional[int] = None
) -> 'Optional[RunLogWriter]':
    """
    The writer currently open on a control's continuum, whoever opened it, or None.

    A control's continuum has ONE live writer. While the engine a dormant
    control held is still tearing down, the one started again for it may
    emit events for the same control; the second engine appends through this
    writer instead of opening a competitor on the same stream (two writers
    would rewrite one control record and issue sequences from one stored
    lastSeq). A writer whose run end has closed it is not returned: the next
    writer of the stream opens behind it on the stream lock (``stream_lock``).

    Args:
        owner: The control's owner string (``scope_paths``).
        project_id: The control's project.
        source: The control's source.
        run_kind: The control's run kind.
        version: The control's pinned version, or None.

    Returns:
        The open (or opening) writer, or None.
    """
    writer = WRITERS.get(continuum_key(owner, project_id, source, run_kind, version))
    return writer if writer is not None and (writer.is_live or writer.is_opening) else None


def record_moves(control: 'TaskControl', writer: 'Optional[RunLogWriter]') -> None:
    """
    Write the version moves ``control`` still owes its run log, when the log is open to take them.

    A move is written at once when a writer of the control's continuum is
    open, and otherwise when one next opens (``TaskEngine._run_log_for``). It
    never fails or delays the call that made the move: a record the log
    refuses is said in the server log instead, as is one still unwritten when
    the run ends (``TaskServer._unregister_control``).

    Args:
        control: The run that moved (``unlogged_moves``).
        writer: The writer of its continuum, or None.
    """
    if not control.unlogged_moves or writer is None or not writer.is_live:
        return
    moves, control.unlogged_moves = control.unlogged_moves, []
    for move in moves:
        try:
            writer.append_restart(**move)
        except Exception as e:
            unrecorded_move(move, e)


def unrecorded_move(move: Dict[str, Any], why: Any) -> None:
    """The server log's line for a version move its run log may not have: who, which run, from and to which version."""
    warning(
        f'The run log of {move["controlId"]} may have no record of its move from version {move["fromVersion"]} '
        f'to version {move["toVersion"]} by {move["user"] or "?"}: {why}'
    )


# =============================================================================
# GRACEFUL STOP
# =============================================================================


def _warn(message: str) -> None:
    """Emit a warning to the server log."""
    from rocketlib import warning

    warning(message)


async def end_live_runs(bound_seconds: float = CONST_LOG_STOP_SEAL_SECONDS, *, deadline: Optional[float] = None) -> int:
    """
    Complete every live run's recording when the server is stopped properly.

    A run's unsealed tail lives only in the spool, and the spool is never
    salvaged (see ``sweep_spool_root``): without this a server stopped with
    a run in flight lost that run's recording even though nothing crashed.
    Each live writer gets its run-end (outcome ``interrupted``, reason
    ``shutdown``: what the next open would have written for it, with the
    honest time), is sealed and uploaded, all of them at once and within
    ``bound_seconds`` in total. The stop waits, in the same bound, for every
    other writer still registered: one whose own end is in flight (a closed
    connection ended its run as the stop began, the ordinary case for a dev
    Play) finishes its upload, one still opening is opened and then ended,
    and one whose engine is already tearing down (``mark_ending``: a clean
    exit still sending its final status and end) is left to write its own
    outcome rather than ``interrupted``.

    A run whose end does not complete in the bound (a store that does not
    answer) is cut off there: its writer is closed and deregistered without
    its last upload (``end_run`` closes it on cancel too), the sealed tail
    stays in the spool, and the next open of its stream closes its chapter
    as interrupted, as after a kill. The stop never waits on it longer.

    The engine that owns a writer may still end it too: ``end_run`` on a
    closed writer does nothing, and an append to one is dropped.

    Args:
        bound_seconds: The total time the stop may spend here.
        deadline: The loop time by which the stop must be done, shared by
            every call of one stop (the lifespan hook, then
            ``TaskServer.shutdown``); it wins over ``bound_seconds``.

    Returns:
        The number of registered runs whose recording is STORED: the run's
        tail and its final catalog both accepted by the store. (No fsync is
        asked for: on the filesystem store, "stored" means written, as for
        every other file of the store.)
    """
    registered = list({id(w): w for w in WRITERS.values()}.values())
    if not registered:
        return 0
    loop = asyncio.get_running_loop()
    if deadline is not None:
        # A later seal of the same stop spends what is left of the deadline,
        # but never less than a floor: a run started between the seals (the
        # build worker and the scheduler stop between them, unbounded) still
        # gets its end, instead of a timeout of nothing and a swept tail
        timeout = max(_STOP_SEAL_FLOOR_SECONDS, deadline - loop.time())
    else:
        timeout = max(0.0, bound_seconds)

    async def end(writer: 'RunLogWriter') -> bool:
        """One writer's run-end (or the end already in flight, waited for); a failure is that run's alone."""
        try:
            # A writer still opening is ended once it is open (an open that
            # failed has nothing to end)
            if writer.is_opening and not await writer.wait_opened():
                return False
            # An engine already tearing down writes its own outcome: its final
            # status and end are on their way, and an "interrupted" now would
            # close the chapter in front of them. It gets half the bound: an
            # engine whose teardown never reaches its end_run is sealed after
            # that, as a run still active is
            stored: Optional[bool] = None
            if writer.is_ending and not writer.has_pending_flush:
                try:
                    stored = await asyncio.wait_for(asyncio.shield(writer.wait_ended()), timeout / 2)
                except asyncio.TimeoutError:
                    pass
            # end_run takes the writer's lock, so an end already in flight is
            # waited for here, and finds the writer closed (or retries a pending flush)
            if stored is None or writer.has_pending_flush:
                stored = await writer.end_run('interrupted', 'the server stopped', reason=CONST_SHUTDOWN_REASON)
            if not stored:
                if writer.has_pending_flush:
                    await writer._tear_down()
                detail = getattr(writer, '_last_store_error', None) or 'store write failed'
                _warn(f'Run-log seal at shutdown failed for {writer._stream} (spool kept on disk): {detail}')
            return stored
        except Exception as e:
            _warn(f'Run-log seal at shutdown failed for {writer._stream} (spool kept on disk): {e}')
            return False

    # The late ones are cancelled with a sliver of the bound left, and the
    # stop waits for their cancellation no longer than that: a cancelled
    # write's thread may outlive its task, and is abandoned to the exit
    grace = min(_STOP_CANCEL_GRACE_SECONDS, timeout / 10)
    ending = {asyncio.ensure_future(end(writer)): writer for writer in registered}
    done, late = await asyncio.wait(ending, timeout=timeout - grace)
    for task in late:
        _warn(f'Run-log seal at shutdown timed out for {ending[task]._stream} (spool kept on disk)')
        task.cancel()
    if late:
        await asyncio.wait(late, timeout=grace)
    return sum(1 for task in done if not task.cancelled() and task.exception() is None and task.result())


#: How long, at most, the stop waits for the runs it cut off at its bound to
#: take their cancellation; carved out of the same bound (see end_live_runs).
_STOP_CANCEL_GRACE_SECONDS = 1.0

#: The least time a later seal of one stop gets, however little of the shared
#: deadline is left (see end_live_runs).
_STOP_SEAL_FLOOR_SECONDS = 2.0


# =============================================================================
# STARTUP HYGIENE
# =============================================================================


def _iter_dead_spool_dirs(root: str) -> List[Tuple[str, str, os.stat_result]]:
    """Return ``(name, path, lstat)`` for real spool folders in ``root`` owned by this user whose process is gone."""
    try:
        names = os.listdir(root)
    except OSError:
        return []
    pid_now = os.getpid()
    own = {_same_path_key(path) for pid, path in _PROCESS_SPOOL_DIRS.values() if pid == pid_now}
    dead: List[Tuple[str, str, os.stat_result]] = []
    for name in names:
        if not name.startswith(_SPOOL_DIR_PREFIX):
            continue
        path = os.path.join(root, name)
        try:
            status = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(status.st_mode) or _is_link_status(status):
            continue
        if hasattr(os, 'getuid') and status.st_uid != os.getuid():
            continue
        pid = _spool_dir_pid(name)
        if pid is None:
            continue
        # This pid's folder is this process's only when it made it; any other server's while that one runs
        if pid == pid_now:
            if _same_path_key(path) in own:
                continue
        elif _server_running(pid):
            continue
        dead.append((name, path, status))
    dead.sort(key=lambda item: item[2].st_mtime)
    return dead


def _sweep_flat_and_legacy(root: str, now: float) -> None:
    """Remove stale flat spool files (older than ``_FLAT_SPOOL_STALE_SECONDS``) and the legacy subdir."""
    try:
        names = os.listdir(root)
    except OSError:
        names = []
    for name in names:
        if not _SPOOL_FILE_RE.match(name):
            continue
        path = os.path.join(root, name)
        try:
            status = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISREG(status.st_mode) and now - status.st_mtime >= _FLAT_SPOOL_STALE_SECONDS:
            _try_remove(path)
    legacy = os.path.join(root, 'rocketride-runlog-spool')
    if os.path.isdir(legacy):
        shutil.rmtree(legacy, ignore_errors=True)


def sweep_spool_root(spool_root: Optional[str] = None) -> None:
    """
    Delete the spool folders of server processes that are gone, plus stale flat spool files.

    Args:
        spool_root: Override root (tests); defaults to default_spool_root().
    """
    root = spool_root or default_spool_root()
    os.makedirs(root, exist_ok=True)
    for _name, path, _status in _iter_dead_spool_dirs(root):
        # Its files' paths may be over Windows' 260 characters (spool_path)
        shutil.rmtree(extended_length_path(path), ignore_errors=True)
    _sweep_flat_and_legacy(root, time.time())


def _spool_dir_store_tag(name: str) -> Optional[str]:
    """Extract the 12-hex store tag from ``rocketride-log-spool-{pid}-s{tag}-{random}``, or None."""
    parts = name[len(_SPOOL_DIR_PREFIX) :].split('-', 2)
    if len(parts) == 3 and len(parts[1]) == 13 and parts[1].startswith('s'):
        tag = parts[1][1:]
        if all(c in '0123456789abcdef' for c in tag):
            return tag
    return None


def _scan_segment_lines(
    lines: Iterable[bytes],
    chapters: Optional[List[Dict[str, Any]]] = None,
    stream_end: float = 0.0,
) -> Optional[Tuple[bytes, int, int, float, float, bool]]:
    """Scan JSONL segment lines up to the last complete valid JSON object; returns None if it has no events."""
    chunks: List[bytes] = []
    first_seq: Optional[int] = None
    last_seq = 0
    start_time: Optional[float] = None
    end_time = 0.0
    prev_end = stream_end
    has_chapter_start = False
    decoder = SegmentDecoder()
    for raw_line in lines:
        if not raw_line.endswith(b'\n'):
            break
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            msg = json.loads(stripped)
        except (ValueError, UnicodeDecodeError):
            break
        if not isinstance(msg, dict):
            break
        chunks.append(raw_line)
        if msg.get('type') == 'keyframe':
            decoder.seed(msg)
            kf_ch = msg.get('chapter') if chapters is not None and not chapters else None
            if isinstance(kf_ch, dict):
                bseq, btime = kf_ch.get('beginSeq'), kf_ch.get('beginTime')
                if (
                    isinstance(bseq, int)
                    and not isinstance(bseq, bool)
                    and isinstance(btime, (int, float))
                    and not isinstance(btime, bool)
                ):
                    chapters.append(
                        {
                            'beginTime': float(btime),
                            'beginSeq': bseq,
                            'endTime': None,
                            'outcome': None,
                            'traceLevel': kf_ch.get('traceLevel'),
                        }
                    )
            continue
        msg = decoder.decode(msg)
        body = msg.get('body') if isinstance(msg.get('body'), dict) else {}
        seq = body.get('logSeq') if isinstance(body.get('logSeq'), int) else msg.get('seq')
        etime = body.get('eventTime') if isinstance(body.get('eventTime'), (int, float)) else msg.get('eventTime')
        valid_seq = isinstance(seq, int) and not isinstance(seq, bool)
        valid_time = isinstance(etime, (int, float)) and not isinstance(etime, bool)
        if valid_seq:
            first_seq = seq if first_seq is None else min(first_seq, seq)
            last_seq = max(last_seq, seq)
        et = float(etime) if valid_time else 0.0
        if valid_time:
            start_time = et if start_time is None else min(start_time, et)
            end_time = max(end_time, et)
        if msg.get('event') == 'apaevt_log_lifecycle':
            action = body.get('action')
            if action == 'run-begin':
                has_chapter_start = True
                if chapters is not None and valid_seq and valid_time:
                    stream_last = prev_end or et
                    for chapter in chapters:
                        if chapter.get('endTime') is None:
                            chapter['endTime'] = max(min(stream_last, et), float(chapter.get('beginTime') or 0))
                            chapter['outcome'] = 'interrupted'
                    chapters.append(
                        {
                            'beginTime': et,
                            'beginSeq': seq,
                            'endTime': None,
                            'outcome': None,
                            'traceLevel': body.get('traceLevel'),
                        }
                    )
            elif action == 'run-end' and chapters is not None:
                for chapter in reversed(chapters):
                    if chapter.get('endTime') is None:
                        chapter['endTime'] = et if valid_time else (prev_end or end_time)
                        chapter['outcome'] = body.get('outcome')
                        if body.get('reason'):
                            chapter['reason'] = body['reason']
                        break
        if valid_time:
            prev_end = max(prev_end, et)
    if first_seq is None:
        return None
    return b''.join(chunks), first_seq, last_seq, start_time or 0.0, end_time, has_chapter_start


def _scan_spool_segment(path: str) -> Optional[Tuple[bytes, int, int, float, float, bool]]:
    """Read a spool file up to its last complete JSON line; returns None if it has no events."""
    with open(path, 'rb') as f:
        return _scan_segment_lines(f)


def _extract_segment_lifecycle(
    data: bytes,
) -> Tuple[Optional[str], Optional[Dict[str, Any]], List[Tuple[str, Optional[int], Optional[float], Dict[str, Any]]]]:
    """Extract streamId, first run-begin body, and ordered lifecycle events from scanned segment bytes."""
    stream_id: Optional[str] = None
    first_run_begin: Optional[Dict[str, Any]] = None
    events: List[Tuple[str, Optional[int], Optional[float], Dict[str, Any]]] = []
    decoder = SegmentDecoder()
    for raw_line in data.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            msg = json.loads(stripped)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get('type') == 'keyframe':
            decoder.seed(msg)
            kf_sid = msg.get('streamId')
            if stream_id is None and isinstance(kf_sid, str) and kf_sid:
                stream_id = kf_sid
            continue
        msg = decoder.decode(msg)
        if msg.get('event') != 'apaevt_log_lifecycle':
            continue
        body = msg.get('body')
        if not isinstance(body, dict):
            continue
        action = body.get('action')
        if action not in ('run-begin', 'run-end'):
            continue
        seq_raw = body.get('logSeq') if isinstance(body.get('logSeq'), int) else msg.get('seq')
        seq = seq_raw if isinstance(seq_raw, int) and not isinstance(seq_raw, bool) else None
        etime_raw = body.get('eventTime') if isinstance(body.get('eventTime'), (int, float)) else msg.get('eventTime')
        etime = float(etime_raw) if isinstance(etime_raw, (int, float)) and not isinstance(etime_raw, bool) else None
        if action == 'run-begin':
            body_sid = body.get('streamId')
            if stream_id is None and isinstance(body_sid, str) and body_sid:
                stream_id = body_sid
            if first_run_begin is None:
                first_run_begin = body
        events.append((action, seq, etime, body))
    return stream_id, first_run_begin, events


def _reconcile_recovered_chapters(
    control: Dict[str, Any],
    lifecycle_events: List[Tuple[str, Optional[int], Optional[float], Dict[str, Any]]],
    seg_end_time: float,
    seg_last_seq: int,
) -> None:
    """Reconcile recovered run-begin and run-end events with ``control['chapters']`` without duplicating chapters."""
    if not lifecycle_events:
        return
    chapters: List[Dict[str, Any]] = control.setdefault('chapters', [])
    by_begin_seq: Dict[int, Dict[str, Any]] = {}
    for ch in chapters:
        if isinstance(ch, dict) and isinstance(ch.get('beginSeq'), int) and not isinstance(ch.get('beginSeq'), bool):
            by_begin_seq[ch['beginSeq']] = ch

    stream_last = float(control.get('endTime') or 0.0)
    for action, seq, etime, body in lifecycle_events:
        if action == 'run-begin':
            if seq is None:
                continue
            begin_time = etime if etime is not None else seg_end_time
            if seq in by_begin_seq:
                continue
            for existing in chapters:
                if existing.get('endTime') is None and int(existing.get('beginSeq') or 0) < seq:
                    dangling_end = min(stream_last or begin_time, begin_time)
                    existing['endTime'] = max(dangling_end, float(existing.get('beginTime') or 0))
                    existing['outcome'] = 'interrupted'
            new_ch = {
                'beginTime': begin_time,
                'beginSeq': seq,
                'endTime': None,
                'outcome': None,
                'traceLevel': body.get('traceLevel'),
            }
            chapters.append(new_ch)
            by_begin_seq[seq] = new_ch
            chapters.sort(key=lambda ch: int(ch.get('beginSeq') or 0))
        elif action == 'run-end':
            end_seq = seq if seq is not None else seg_last_seq
            target: Optional[Dict[str, Any]] = None
            for ch in reversed(chapters):
                if int(ch.get('beginSeq') or 0) <= end_seq:
                    target = ch
                    break
            if target is not None and target.get('endTime') is None:
                target['endTime'] = etime if etime is not None else seg_end_time
                if body.get('outcome') is not None:
                    target['outcome'] = body['outcome']
                if body.get('reason'):
                    target['reason'] = body['reason']
        if etime is not None:
            stream_last = max(stream_last, etime)

    del chapters[:-CONST_LOG_CHAPTERS]
    if chapters:
        control['completed'] = all(ch.get('endTime') is not None for ch in chapters)


async def _read_delete_tombstone(file_store: 'FileStore', tombstone_path: str) -> Tuple[List[str], Optional[float]]:
    """Read a stream's delete-all tombstone; returns ``(deleted_stream_ids, deleted_at)`` or ``([], None)``."""
    try:
        raw = await file_store.read(tombstone_path)
    except StorageNotFoundError:
        return [], None
    try:
        parsed = json.loads(raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else raw)
    except (ValueError, UnicodeDecodeError):
        return [], None
    if not isinstance(parsed, dict):
        return [], None
    seen: set = set()
    ids: List[str] = []
    for sid in parsed.get('deletedStreamIds') or ():
        if isinstance(sid, str) and sid and sid not in seen:
            seen.add(sid)
            ids.append(sid)
    deleted_at_raw = parsed.get('deletedAt')
    deleted_at = (
        float(deleted_at_raw)
        if isinstance(deleted_at_raw, (int, float)) and not isinstance(deleted_at_raw, bool)
        else None
    )
    return ids, deleted_at


def _spool_is_deleted(
    spool_stream_id: Optional[str],
    spool_end_time: float,
    deleted_ids: Any,
    deleted_at: Optional[float],
) -> bool:
    """Return True only when explicit delete-all evidence establishes that this spool was deleted."""
    if spool_stream_id is not None and spool_stream_id in deleted_ids:
        return True
    if spool_stream_id is None and deleted_at is not None and spool_end_time <= deleted_at:
        return True
    return False


# Streams whose dead-process spool salvage failed in this process: writer key ->
# the salvage's arguments. A writer that opens one of these streams retries the
# salvage first; while it still fails, the writer keeps clear of the kept
# segments' ids and logSeqs (``_hold_unsalvaged_ids``), so a later salvage can
# still upload them and never mistakes them for segments already stored.
_UNSALVAGED: Dict[str, Tuple[str, str, str, str, str, Optional[int], List[Tuple[int, str]], Any]] = {}


def _unsalvaged_key(owner: str, project_id: str, source: str, run_kind: str, version: Optional[int]) -> Optional[str]:
    """The writer key of a salvaged stream, or None when its owner names no scope."""
    try:
        _scope_prefix, scope_id = scope_paths(owner)
    except ValueError:
        return None
    return writer_key(scope_id, stream_name(project_id, source, run_kind, version))


async def _salvage_stream(
    owner: str,
    ident: str,
    project_id: str,
    source: str,
    run_kind: str,
    version: Optional[int],
    files: List[Tuple[int, str]],
    store_factory: Optional[Callable[[str], 'FileStore']],
) -> bool:
    """Upload one stream's dead-process spool segments and advance its control file."""
    key = _unsalvaged_key(owner, project_id, source, run_kind, version)
    if key is None:
        for _seg_id, path in files:
            _try_remove(path)
        return True
    async with stream_lock(key):
        if WRITERS.get(key) is not None:
            _salvage_log().info(
                'run-log recovery: %s/%s.%s.%s has a live writer; spool kept for the next start',
                owner,
                project_id,
                source,
                run_kind,
            )
            return False
        return await _salvage_stream_locked(owner, ident, project_id, source, run_kind, version, files, store_factory)


def _salvage_log() -> logging.Logger:
    """The logger salvage reports a kept spool on."""
    return logging.getLogger(__name__)


async def _salvage_stream_locked(
    owner: str,
    ident: str,
    project_id: str,
    source: str,
    run_kind: str,
    version: Optional[int],
    files: List[Tuple[int, str]],
    store_factory: Optional[Callable[[str], 'FileStore']],
) -> bool:
    """The body of ``_salvage_stream``, run under the stream's lock by it or by a writer's open."""
    scope_prefix, _scope_id = scope_paths(owner)
    try:
        if store_factory is not None:
            file_store = store_factory(ident)
        else:
            from ai.account import RequestContext

            file_store = Store.file_store(RequestContext.internal('run-log-recovery'), client_id=ident)
        # The stream's store names are the ones its writer would use (find_log): plain, or tagged
        spool_dir = os.path.dirname(files[0][1]) if files else default_spool_root()
        store_tag, _spool_tag, raw = await find_log(file_store, owner, project_id, source, run_kind, version, spool_dir)
        ctrl_path = scope_prefix + control_store_path(project_id, source, run_kind, version, store_tag)
        tombstone_path = scope_prefix + delete_tombstone_path(project_id, source, run_kind, version, store_tag)
        deleted_ids, deleted_at = await _read_delete_tombstone(file_store, tombstone_path)
    except Exception as exc:
        _salvage_log().warning(
            'run-log recovery: could not open the store or read the control or delete tombstone for '
            '%s/%s.%s.%s; spool kept: %s',
            owner,
            project_id,
            source,
            run_kind,
            exc,
        )
        return False

    control: Optional[Dict[str, Any]] = None
    control_missing = raw is None

    if not control_missing:
        try:
            control = json.loads(raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else raw)
        except Exception as exc:
            logging.getLogger(__name__).warning('run-log recovery: unreadable control for %s: %s', ctrl_path, exc)
            return False
        if not isinstance(control, dict):
            logging.getLogger(__name__).warning('run-log recovery: non-object control for %s', ctrl_path)
            return False
        if 'segments' not in control:
            control['segments'] = []
        if not isinstance(control['segments'], list):
            logging.getLogger(__name__).warning('run-log recovery: malformed segments field in %s', ctrl_path)
            return False
        try:
            for seg in control['segments']:
                if not isinstance(seg, dict):
                    raise TypeError('segment entry must be an object')
                int(seg['id'])
        except (KeyError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).warning('run-log recovery: malformed segment entry in %s: %s', ctrl_path, exc)
            return False

    # Scan all spool files first so we can check stream incarnation, deletion evidence,
    # and uncommitted first-run recovery without prematurely discarding live spools.
    scanned_files: List[
        Tuple[
            int,
            str,
            bytes,
            int,
            int,
            float,
            float,
            bool,
            Optional[str],
            Optional[Dict[str, Any]],
            List[Tuple[str, Optional[int], Optional[float], Dict[str, Any]]],
        ]
    ] = []
    for seg_id, path in sorted(files):
        try:
            scanned = _scan_spool_segment(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logging.getLogger(__name__).warning('run-log recovery: unreadable spool %s: %s', path, exc)
            return False
        if scanned is None:
            _try_remove(path)
            continue
        data, first_seq, last_seq, start_time, end_time, has_chapter_start = scanned
        spool_stream_id, first_run_begin, lifecycle_events = _extract_segment_lifecycle(data)
        if _spool_is_deleted(spool_stream_id, end_time, deleted_ids, deleted_at):
            _try_remove(path)
            continue
        scanned_files.append(
            (
                seg_id,
                path,
                data,
                first_seq,
                last_seq,
                start_time,
                end_time,
                has_chapter_start,
                spool_stream_id,
                first_run_begin,
                lifecycle_events,
            )
        )

    if not scanned_files:
        return True

    if control is None:
        # Missing control with no deletion evidence: only recover when the spool
        # establishes an uncommitted first run (segment 0 with run-begin); otherwise preserve.
        first = scanned_files[0]
        if first[0] != 0 or first[9] is None:
            _salvage_log().warning(
                'run-log recovery: control %s is missing and the spool holds no first run '
                '(segment 0 with its run-begin); spool kept',
                ctrl_path,
            )
            return False
        first_begin = first[9]
        control = {
            'schemaVer': int(first_begin.get('schemaVer') or LOG_SCHEMA_VERSION),
            'streamId': first[8] or uuid.uuid4().hex,
            'projectId': project_id,
            'source': source,
            'runKind': run_kind,
            'owner': owner,
            'version': version,
            'orgId': str(first_begin.get('orgId') or ''),
            'teamId': str(first_begin.get('teamId') or ''),
            'startTime': None,
            'endTime': None,
            'lastSeq': 0,
            'nextSegmentId': 0,
            'horizonSeq': 0,
            'segments': [],
            'chapters': [],
            'completed': False,
        }

    segments = control['segments']
    by_id: Dict[int, Dict[str, Any]] = {int(seg['id']): seg for seg in segments}
    control_stream_id = control.get('streamId') if isinstance(control.get('streamId'), str) else None

    for (
        seg_id,
        path,
        data,
        first_seq,
        last_seq,
        start_time,
        end_time,
        has_chapter_start,
        spool_stream_id,
        _first_run_begin,
        lifecycle_events,
    ) in scanned_files:
        # Never attach a different stream incarnation's spool to a newer stream.
        if spool_stream_id is not None and control_stream_id is not None and spool_stream_id != control_stream_id:
            _try_remove(path)
            continue
        existing = by_id.get(seg_id)
        next_seg_id = int(control.get('nextSegmentId', 0))
        if existing is not None and existing.get('state') == 'uploaded':
            _try_remove(path)
            continue
        pending = control.get('salvagePending')
        held = isinstance(pending, list) and seg_id in pending
        if existing is None and seg_id < next_seg_id and not held:
            _try_remove(path)
            continue
        seg_path = scope_prefix + segment_store_path(project_id, source, run_kind, seg_id, version, store_tag)
        try:
            await file_store.put_bytes(seg_path, data)
        except Exception as exc:
            _salvage_log().warning('run-log recovery: could not upload %s; spool kept: %s', seg_path, exc)
            return False
        if held:
            pending.remove(seg_id)
            if not pending:
                control.pop('salvagePending', None)
        if existing is not None:
            existing['state'] = 'uploaded'
            existing['bytes'] = len(data)
        else:
            entry = {
                'startTime': start_time,
                'endTime': end_time,
                'chapterStart': has_chapter_start,
                'seq': first_seq,
                'id': seg_id,
                'state': 'uploaded',
                'bytes': len(data),
            }
            segments.append(entry)
            by_id[seg_id] = entry
            segments.sort(key=lambda s: int(s.get('id', 0)))
        control['nextSegmentId'] = max(next_seg_id, seg_id + 1)
        control['lastSeq'] = max(int(control.get('lastSeq') or 0), last_seq)
        control['endTime'] = max(float(control.get('endTime') or 0), end_time)
        if control.get('startTime') is None:
            control['startTime'] = start_time
        active = control.get('active')
        if isinstance(active, dict) and int(active.get('id', -1)) == seg_id:
            control.pop('active', None)
        _reconcile_recovered_chapters(control, lifecycle_events, end_time, last_seq)
        try:
            await file_store.put_bytes(
                ctrl_path, dumps_json(control, separators=(',', ':'), default=str).encode('utf-8')
            )
        except Exception as exc:
            _salvage_log().warning('run-log recovery: could not write control %s; spool kept: %s', ctrl_path, exc)
            return False
        _try_remove(path)
    return True


def _hold_unsalvaged_ids(control: Dict[str, Any], files: List[Tuple[int, str]]) -> None:
    """Keep a writer's ``control`` clear of the segment ids and logSeqs a kept, unsalvaged spool holds.

    The writer's next segment id moves past the kept ones, and they are listed
    under ``salvagePending`` so a later salvage uploads them instead of
    discarding them as ids below ``nextSegmentId``. Its logSeq floor moves past
    the kept segments' last event, so no two stored events share a logSeq.
    """
    held: List[int] = []
    last_seq = int(control.get('lastSeq') or 0)
    for seg_id, path in files:
        try:
            scanned = _scan_spool_segment(path)
        except OSError:
            continue
        if scanned is None:
            continue
        held.append(seg_id)
        last_seq = max(last_seq, scanned[2])
    if not held:
        return
    pending = control.get('salvagePending')
    pending = [int(i) for i in pending] if isinstance(pending, list) else []
    control['salvagePending'] = sorted(set(pending) | set(held))
    control['nextSegmentId'] = max(int(control.get('nextSegmentId', 0)), max(held) + 1)
    control['lastSeq'] = last_seq


def _kept_since(path: str, now: float) -> float:
    """When salvage first kept the spool folder ``path`` unsalvaged: its marker's mtime, the marker made now if none.

    The marker (``_KEPT_MARKER``) is never written again, so its mtime stays the time of the first failed salvage;
    ``_SPOOL_PARTS_RE`` does not match its name, so salvage never takes it for a segment. A marker that cannot be
    made or read counts as made now: the folder is kept rather than removed on a guess.
    """
    marker = os.path.join(path, _KEPT_MARKER)
    try:
        return os.lstat(marker).st_mtime
    except FileNotFoundError:
        pass
    except OSError:
        return now
    try:
        with open(marker, 'x', encoding='utf-8'):
            pass
        return os.lstat(marker).st_mtime
    except OSError:
        return now


def _spool_dir_mtime(path: str, fallback: float) -> float:
    """Newest ``st_mtime`` inside ``path`` (recursively), falling back to ``fallback``."""
    newest = fallback
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        estat = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if estat.st_mtime > newest:
                        newest = estat.st_mtime
                    if stat.S_ISDIR(estat.st_mode) and not _is_link_status(estat):
                        stack.append(entry.path)
        except OSError:
            continue
    return newest


async def recover_spool_root(
    spool_root: Optional[str] = None,
    *,
    store_factory: Optional[Callable[[str], 'FileStore']] = None,
) -> None:
    """
    Salvage dead-process spool folders belonging to this store into durable storage, then sweep leftovers.

    Dead folders tagged for a different store (shared temp dir) are left untouched until stale so
    their own server can recover them on restart.
    """
    root = spool_root or default_spool_root()
    os.makedirs(root, exist_ok=True)
    now = time.time()
    my_tag = _store_tag()
    for name, path, status in _iter_dead_spool_dirs(root):
        folder_tag = _spool_dir_store_tag(name)
        if folder_tag is None:
            shutil.rmtree(extended_length_path(path), ignore_errors=True)
            continue
        if folder_tag != my_tag:
            if now - _spool_dir_mtime(path, status.st_mtime) >= _FLAT_SPOOL_STALE_SECONDS:
                shutil.rmtree(extended_length_path(path), ignore_errors=True)
            continue
        grouped: Dict[Tuple[str, str, str, str, str, Optional[int]], List[Tuple[int, str]]] = {}
        try:
            entries = os.listdir(path)
        except OSError:
            continue
        for fname in entries:
            m = _SPOOL_PARTS_RE.match(fname)
            if not m:
                continue
            fpath = os.path.join(path, fname)
            try:
                fstat = os.lstat(fpath)
            except OSError:
                continue
            if not stat.S_ISREG(fstat.st_mode) or _is_link_status(fstat):
                continue
            scope_id, project_id, source, run_kind, ver_str, seg_str = m.groups()
            kind, _, ident = scope_id.partition('-')
            if kind not in ('user', 'team', 'org') or not ident:
                continue
            version = int(ver_str) if ver_str else None
            grouped.setdefault((f'={kind}/{ident}', ident, project_id, source, run_kind, version), []).append(
                (int(seg_str), fpath)
            )
        preserved = False
        for (owner, ident, project_id, source, run_kind, version), files in grouped.items():
            salvaged = False
            try:
                salvaged = await _salvage_stream(
                    owner, ident, project_id, source, run_kind, version, files, store_factory
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    'run-log recovery: failed to salvage %s/%s.%s.%s: %s', owner, project_id, source, run_kind, exc
                )
            key = _unsalvaged_key(owner, project_id, source, run_kind, version)
            if salvaged:
                if key is not None:
                    _UNSALVAGED.pop(key, None)
                continue
            preserved = True
            if key is not None:
                _UNSALVAGED[key] = (owner, ident, project_id, source, run_kind, version, files, store_factory)
        if preserved:
            # The cap counts from when salvage first kept the folder, not from the dead server's last write
            kept_for = now - _kept_since(path, now)
            if kept_for >= _PRESERVED_SPOOL_MAX_SECONDS:
                logging.getLogger(__name__).warning(
                    'run-log recovery: removing spool folder %s, kept unsalvaged for %.0f days; its segments are lost',
                    path,
                    kept_for / 86400,
                )
                shutil.rmtree(extended_length_path(path), ignore_errors=True)
            continue
        # Nothing in it is kept any more: neither is the folder
        _try_remove(os.path.join(path, _KEPT_MARKER))
        try:
            os.rmdir(path)
        except OSError:
            if now - _spool_dir_mtime(path, status.st_mtime) >= _FLAT_SPOOL_STALE_SECONDS:
                shutil.rmtree(extended_length_path(path), ignore_errors=True)
    _sweep_flat_and_legacy(root, now)


def _same_path_key(path: str) -> str:
    """``path`` in the form two spellings of one folder share (absolute, and case-folded where the OS folds case)."""
    return os.path.normcase(os.path.abspath(path))


def release_process_spool_dirs() -> None:
    """
    Remove this process's own spool folders that hold nothing, at a clean stop.

    The stop has ended every live run (``end_live_runs``), and each sealed
    segment the store accepted left the spool with it. A folder still holding
    a file keeps it: a tail the store refused stays for the next start's
    sweep. Each removed folder is forgotten, so a writer opened after this
    makes a new one (``process_spool_dir``). A failure is no failure of the
    stop: the next start's sweep removes what is left.
    """
    pid_now = os.getpid()
    for root, (pid, path) in list(_PROCESS_SPOOL_DIRS.items()):
        # A folder another process made (a fork's parent) is that process's to remove
        if pid != pid_now:
            continue
        # rmdir removes only an empty folder: one with an unsent segment in it
        # stays; one already gone is forgotten as a removed one is
        try:
            os.rmdir(path)
        except FileNotFoundError:
            pass
        except OSError:
            continue
        _PROCESS_SPOOL_DIRS.pop(root, None)


def _spool_dir_pid(name: str) -> Optional[int]:
    """
    The pid of the server process that made a spool folder, read from its name.

    Args:
        name: The folder's name (``rocketride-log-spool-{pid}-{random}``).

    Returns:
        The pid, or None when the name carries none (no folder of a server's).
    """
    pid_text = name[len(_SPOOL_DIR_PREFIX) :].split('-', 1)[0]
    return int(pid_text) if pid_text.isdigit() else None


# =============================================================================
# EVENT SHAPING
# =============================================================================


def _cut_whole(text: str, limit: int) -> str:
    """
    ``text`` cut to ``limit`` characters, never through a sealed span's token or after a lone escape.

    A sealed record's string may hold tokens (``run_log_seal``): a cut inside one would leave a part of a token, which
    no reader masks as one. The cut moves back to the token's start, and past a trailing escape character.
    """
    cut = text[:limit]
    start = cut.rfind(TOKEN_START)
    if start != -1 and TOKEN_END not in cut[start:] and not _escaped(cut, start):
        cut = cut[:start]
    if _escaped(cut, len(cut)):
        cut = cut[:-1]
    return cut


def _escaped(text: str, end: int) -> bool:
    """Whether ``text[end]`` is escaped: an odd run of escape characters stands right before it (a pair is one)."""
    return (end - len(text[:end].rstrip(ESCAPE))) % 2 == 1


def _dumps_jsonl(value: Any) -> str:
    """Serialize ``value`` as compact UTF-8 JSON (non-finite floats as ``null``); ASCII escapes on lone surrogates."""
    text = dumps_json(value, ensure_ascii=False, separators=(',', ':'), default=str)
    try:
        text.encode('utf-8')
    except UnicodeEncodeError:
        return dumps_json(value, ensure_ascii=True, separators=(',', ':'), default=str)
    # Escape Unicode line/paragraph/next-line separators so JSONL records never split under splitlines() or JS parsers.
    return text.replace('\u2028', '\\u2028').replace('\u2029', '\\u2029').replace('\u0085', '\\u0085')


def _utf8_json_bytes(value: Any) -> int:
    """Return the UTF-8 byte length of ``value`` as persisted in a JSONL segment."""
    return len(_dumps_jsonl(value).encode('utf-8'))


def _stored_json_bytes(value: Any, *, sealed: bool) -> int:
    """Return the UTF-8 byte length of ``value`` after unstamped seal-escaping is applied."""
    return _utf8_json_bytes(value if sealed else escape_record(value))


def truncate_event(message: Dict[str, Any], max_bytes: int = CONST_LOG_EVENT_PAYLOAD_BYTES) -> Dict[str, Any]:
    """
    Cap an event's serialized size, preserving metadata + timestamps.

    Oversized payload carriers (trace data, output text) are replaced with a
    truncation marker; the event's identity fields (event, body.logSeq,
    body.eventTime, op/component/ids) always survive so timing analysis
    works on truncated bodies. The original is never mutated.

    A status event carries every error and warning the run has reported and
    its status line, on every sampled line and in every segment's keyframe:
    an oversized one keeps its newest errors and warnings within a quarter
    of the cap each (``_bound_messages``) and the first
    ``_STATUS_MESSAGE_CHARS`` characters of its ``status`` and ``message``.
    A reader tells a cut record by its top-level ``__truncated``, a cut
    message by its ``…[truncated]`` ending, and dropped list entries by the
    body's ``__truncatedCount`` (list name to the number of its oldest
    entries left out), so every entry a list keeps is a real message.

    A reader takes a status for the whole snapshot, so a status is never cut
    to its identity: one still over the cap keeps every scalar field
    (``_shrink_status``), its counts and state among them.

    Any other event still over the cap once those carriers are cut holds its
    size somewhere no carrier names (a trace already replaced by its capped
    preview, node narration, user notes): its body keeps only the fields a
    reader orders and pairs events by (``_IDENTITY_FIELDS``), marked with
    ``__truncated`` and ``__originalBytes`` as a cut trace payload is.

    Args:
        message: Stamped event message.
        max_bytes: Serialized-size cap.

    Returns:
        The original message if within the cap, else a truncated copy.
    """
    sealed = is_sealed_record(message)
    line = _dumps_jsonl(message)
    original_bytes = len(line.encode('utf-8'))
    measured_bytes = original_bytes if sealed else _utf8_json_bytes(escape_record(message))
    if measured_bytes <= max_bytes:
        return message

    # Deep-copy via JSON round trip (cheap at these sizes) then blank the
    # known payload carriers with a marker recording the original byte length.
    clipped = json.loads(line)
    body = clipped.get('body')
    if isinstance(body, dict):
        # Trace/flow payloads: body.trace.data is the large carrier.
        trace = body.get('trace')
        if isinstance(trace, dict) and 'data' in trace:
            trace['data'] = {'__truncated': True, '__originalBytes': original_bytes}
        # Output events: the output text itself is the carrier. Only a sealed record holds tokens to keep whole; any
        # other is still raw text, where a private-use character is the text's own.
        if 'output' in body and isinstance(body['output'], str):
            output = body['output']
            body['output'] = (_cut_whole(output, 1024) if sealed else output[:1024]) + '…[truncated]'
        # Status snapshots: notes/pipeflow can balloon.
        if 'pipeflow' in body:
            body['pipeflow'] = {'__truncated': True}
    # Status snapshots: the run's message history and its status line, which no cap bounds at their source
    status = clipped.get('event') == 'apaevt_status_update' and isinstance(body, dict)
    if status:
        # The newest messages of each list; how many older ones were left out rides beside the lists, never in them
        dropped: Dict[str, int] = {}
        for name in ('errors', 'warnings'):
            if isinstance(body.get(name), list):
                bounded = _bound_messages(body[name], max_bytes // 4, sealed)
                if len(bounded) < len(body[name]):
                    dropped[name] = len(body[name]) - len(bounded)
                body[name] = bounded
        if dropped:
            body['__truncatedCount'] = dropped
        for name in ('status', 'message'):
            if isinstance(body.get(name), str):
                body[name] = _cut_message(body[name], sealed)
    clipped['__truncated'] = True
    if isinstance(body, dict) and _stored_json_bytes(clipped, sealed=sealed) > max_bytes:
        if status:
            # A status is a reader's whole snapshot: it keeps its counts and state, losing its largest fields only
            _shrink_status(clipped, max_bytes, sealed)
        else:
            # The size is in a field no carrier above names, so the body keeps its identity alone (the keyframe and
            # the readers take a body without trace data, as they take one whose data was cut)
            kept = {name: body[name] for name in _IDENTITY_FIELDS if name in body}
            clipped['body'] = {**kept, '__truncated': True, '__originalBytes': original_bytes}
    return clipped


def _shrink_status(clipped: Dict[str, Any], max_bytes: int, sealed: bool) -> None:
    """
    Bring a status update still over the cap under it, keeping every scalar field (``truncate_event``).

    Its text fields are cut to ``_STATUS_MESSAGE_CHARS`` characters
    (``_cut_message``). Then its list and map fields go, largest first, until
    the line fits: a list is emptied and its length added to the body's
    ``__truncatedCount``, a map becomes ``{"__truncated": true}``, the marker
    a cut ``pipeflow`` carries. Numbers, flags and the cut texts always stay,
    so the counts and the state of the snapshot are never missing. A status
    holds a fixed set of fields, each scalar a short value once its text is
    cut, so it then fits.

    Args:
        clipped: The truncated copy of the event, changed in place.
        max_bytes: Serialized-size cap.
        sealed: Whether it is a sealed record, whose tokens a cut keeps whole.
    """
    body = clipped['body']
    dropped: Dict[str, int] = dict(body.get('__truncatedCount') or {})

    def size(value: Any) -> int:
        """The serialized UTF-8 byte length of ``value``, as the line will hold it."""
        return _stored_json_bytes(value, sealed=sealed)

    # Every text field at most as long as a status message, the identity's short ones untouched by it
    for name, value in list(body.items()):
        if isinstance(value, str) and not name.startswith('__'):
            body[name] = _cut_message(value, sealed)

    # The largest list or map first, one at a time, until the line fits; the markers' own fields are never dropped
    containers = [
        name for name, value in body.items() if isinstance(value, (list, dict)) and value and not name.startswith('__')
    ]
    for name in sorted(containers, key=lambda name: size(body[name]), reverse=True):
        if size(clipped) <= max_bytes:
            break
        value = body[name]
        if isinstance(value, list):
            dropped[name] = dropped.get(name, 0) + len(value)
            body[name] = []
            body['__truncatedCount'] = dropped
        else:
            body[name] = {'__truncated': True}


#: The body fields an event cut to its identity keeps (``truncate_event``): its continuum stamps, what pairs a flow
#: frame and names its trace, its lifecycle action, and the receiving control. Each is a short scalar or a pipe list.
_IDENTITY_FIELDS = (
    'logSeq',
    'eventTime',
    'id',
    'op',
    'pipeId',
    'traceId',
    'traceLevel',
    'component',
    'componentId',
    'pipes',
    'type',
    'state',
    'action',
    'final',
    'controlId',
    '__id',
)

#: How many characters of one status message (an error, a warning, the status line) a clipped status event keeps.
_STATUS_MESSAGE_CHARS = 1024


def _cut_message(text: str, sealed: bool) -> str:
    """
    One status message cut to ``_STATUS_MESSAGE_CHARS`` characters, marked when it was cut.

    Args:
        text: The message.
        sealed: Whether it comes from a sealed record, whose tokens are kept whole (``_cut_whole``).

    Returns:
        ``text`` when it fits; else its start followed by ``…[truncated]``.
    """
    if len(text) <= _STATUS_MESSAGE_CHARS:
        return text
    cut = _cut_whole(text, _STATUS_MESSAGE_CHARS) if sealed else text[:_STATUS_MESSAGE_CHARS]
    return cut + '…[truncated]'


def _bound_messages(messages: List[Any], budget: int, sealed: bool) -> List[Any]:
    """
    A status event's message list (its errors or its warnings) bounded to ``budget`` serialized bytes.

    The newest messages are the ones kept (the list is oldest first, and a
    run's latest failure is what a reader looks for): each is cut to
    ``_STATUS_MESSAGE_CHARS`` characters (``_cut_message``), then messages
    are kept from the newest back while they fit. The newest one is always
    kept. Every entry kept is one of the messages: how many were dropped is
    the caller's to record beside the list (``__truncatedCount``), so a
    consumer that counts the list's entries never counts a marker.

    Args:
        messages: The list, oldest first.
        budget: The serialized size the kept messages may add up to.
        sealed: Whether the list comes from a sealed record (``_cut_message``).

    Returns:
        A new list of the newest messages, oldest first; ``messages`` is not changed.
    """
    kept: List[Any] = []
    used = 0
    for item in reversed(messages):
        # Each message at its capped length, counted as the line will hold it (escapes included)
        if isinstance(item, str):
            item = _cut_message(item, sealed)
        size = _utf8_json_bytes(item) + 1
        if kept and used + size > budget:
            break
        kept.append(item)
        used += size
    # Back to oldest first, the order the status lists every message in
    kept.reverse()
    return kept


# =============================================================================
# SEGMENT CODEC (DVR v2: keyframes + same-segment deltas)
# =============================================================================
# Segments are self-contained containers (video-codec model): each opens with
# a `{"type":"keyframe"}` preamble line carrying accumulated state (full
# status base, byPipe, open-frame summaries with touched-segment lists,
# recently-closed summaries, console scrollback), and interior events may
# carry DELTA bodies whose base is guaranteed to live in the SAME segment:
#   - status deltas reference the previous status (or the keyframe base);
#   - trace LEAVE deltas reference their paired ENTER — leaves whose enter
#     landed in an earlier segment are stored FULL (rare; keeps every segment
#     decodable from its own keyframe alone).
# The decoder below is the reference implementation shared by the server's
# ranged read (its "full events" contract) — the SDK sessions mirror it.

# The codec's reference implementation lives in the CLIENT SDK package as an
# INTERNAL module (rocketride._log_codec — the encoding is storage plumbing,
# never public SDK surface) so one Python module serves three consumers: this
# writer, the server's ranged read, and the SDK's event-stream session. The
# names are re-exported here for ai-side consumers/tests.
from rocketride._log_codec import (  # noqa: E402  (import placed with its section)
    DELTA_KEY as DELTA_KEY,
    DELETED_KEY as DELETED_KEY,
    STATUS_DELTA_EVENTS as STATUS_DELTA_EVENTS,
    SegmentDecoder as SegmentDecoder,
    apply_shallow_delta as apply_shallow_delta,
    fold_status_event as fold_status_event,
    shallow_delta as shallow_delta,
)


# =============================================================================
# RUN LOG WRITER
# =============================================================================


def _first_held_seq(
    control: Mapping[str, Any],
    writer: Optional['RunLogWriter'] = None,
    *,
    spool_path: Optional[Callable[[int], str]] = None,
) -> int:
    """First sequence number still held by the log after segments are dropped, or 0 if nothing was logged."""
    segments = control.get('segments') or []
    if segments:
        return int(segments[0].get('seq') or 0)
    if writer is not None and writer._active_file is not None and writer._active_start_seq:
        return int(writer._active_start_seq)
    if (
        writer is None
        and spool_path is not None
        and isinstance(control.get('active'), dict)
        and control['active'].get('id') is not None
        and control['active'].get('seq')
        and os.path.exists(spool_path(int(control['active']['id'])))
    ):
        return int(control['active']['seq'])
    last_seq = int(control.get('lastSeq') or 0)
    return last_seq + 1 if last_seq else 0


def _trim_chapters(
    chapters: List[Dict[str, Any]],
    first_kept_seq: Optional[int],
    first_is_continuation: bool,
    horizon_time: float,
) -> List[Dict[str, Any]]:
    """Keep chapters that are open or still overlap the retained segments."""
    if first_kept_seq is None:
        return [ch for ch in chapters if ch.get('endTime') is None or float(ch['endTime']) > horizon_time]

    kept: List[Dict[str, Any]] = []
    for idx, ch in enumerate(chapters):
        end_time = ch.get('endTime')
        if end_time is None or int(ch.get('beginSeq') or 0) >= first_kept_seq:
            kept.append(ch)
            continue
        next_begin = int(chapters[idx + 1].get('beginSeq') or 0) if idx + 1 < len(chapters) else None
        if next_begin is not None:
            # Contiguous chapter sequences mean beginSeq < first_kept_seq < next_begin overlaps the
            # retained segment even when that segment was resumed with a later run-begin or shares horizon_time.
            if next_begin > first_kept_seq:
                kept.append(ch)
        elif first_is_continuation or float(end_time) > horizon_time:
            kept.append(ch)
    return kept


class RunLogWriter:
    """
    Append-only writer for one task identity's event continuum.

    Lifecycle (per run): ``await open(...)`` at subprocess start ->
    ``append(msg)`` per stamped event -> ``await end_run(outcome)`` at task
    termination. The stream (control file + sealed segments) outlives the
    run; a subsequent run re-opens the same stream and continues it.

    All store objects are immutable; the only mutable artifact is the control
    file, rewritten on seal/upload transitions (single writer: this class).
    """

    def __init__(
        self,
        store: 'FileStore',
        owner: str,
        project_id: str,
        source: str,
        run_kind: str,
        stamp: Any,
        raise_seq_floor: Any,
        *,
        team_id: str = '',
        org_id: str = '',
        version: Optional[int] = None,
        spool_root: Optional[str] = None,
        debug: Any = None,
    ) -> None:
        """
        Bind the writer to a task identity and its stamping callbacks.

        Args:
            store: An internal-identity FileStore (the run-log writer is the
                only legal writer of .logs content); every store path here is
                the owner's id root plus '.logs/…' (``scope_paths``).
            owner: The run's OWNER (``=user/<uid>``, ``=team/<tid>`` or
                ``=org/<oid>``): the tree the continuum lives in, the spool
                filenames and the writer registry.
            project_id: Pipeline project id.
            source: Source component id.
            run_kind: 'dev' or 'deploy' — separate continua per kind.
            team_id: The run's LEDGER team — recorded verbatim as the control
                record's team provenance (the billing stamp of an @me deploy,
                the serving team of a team run, '' on @org and @public). It
                does NOT decide where logs live; the owner does.
            version: The pinned registry version of a pinned run (plan 3.2):
                its continuum is a stream of its own (``.v{NNNNNN}``), never
                the published-version run's.
            stamp: Callable(message, *, event_time=None) -> message; the
                task's stamp_log_event (synthetic events go through it too).
            raise_seq_floor: Callable(int); the task's raise_log_seq_floor —
                lifts the continuum seq to control.lastSeq + 1 on open.
            spool_root: The folder to spool in, used as it is (tests);
                defaults to this server process's own (``process_spool_dir``).
            debug: Optional debug-message callable.
        """
        self._store = store
        self._owner = owner
        self._project_id = project_id
        self._source = source
        self._run_kind = run_kind
        self._version = version
        # Provenance stamps for the control record (B14): the org and the
        # ledger team the stream's runs are billed under (plan 8.3).
        self._team_id = team_id
        self._org_id = org_id
        self._stamp = stamp
        self._raise_seq_floor = raise_seq_floor
        self._debug = debug or (lambda _msg: None)
        # The open in flight: registered in WRITERS before the first storage
        # await so a second engine joining this continuum finds it and waits
        # (``wait_opened``) instead of opening a competitor
        self._opening = False
        self._opened = asyncio.Event()
        # The highest logSeq offered to append (see last_offered_seq)
        self._offered_seq = 0
        # The engine that owns this run is tearing down (mark_ending): its own
        # end_run is coming, and the stop lets it write its own outcome
        self._ending = False
        # Set when the writer is torn down after its run ended (wait_ended)
        self._ended = asyncio.Event()
        # Whether the run that ended is durable: its tail and final catalog in the store
        self._durable = False
        self._closed_sealed_seg_id: Optional[int] = None
        self._cleanup_spool_after_catalog: List[str] = []
        # Closed, but its final upload or catalog write failed: kept registered with
        # its worker alive so reads see its spool and the worker retries once the store recovers.
        self._pending_flush = False
        self._pending_since: Optional[float] = None
        self._last_store_error: Optional[str] = None

        # Identity-derived names/paths. STORAGE scope is the OWNER's tree,
        # NOT the ledger team's: a team-owned deploy lives in the team tree
        # (teammates watch/replay), a user-owned run in the owner's private
        # tree, an org-owned run in the org tree. The scope id qualifies
        # spool + registry.
        self._scope_prefix, self._scope_id = scope_paths(owner)
        self._stream = stream_name(project_id, source, run_kind, version)
        self._spool_root = spool_root or process_spool_dir()
        # How its files are named ('' = plainly): looked up with the catalog (find_log)
        self._store_tag = ''
        self._spool_tag = ''

        # Control state (authoritative in-memory; persisted to the store).
        self._control: Dict[str, Any] = {}

        # Active segment state.
        self._active_path: Optional[str] = None
        self._active_file = None
        self._active_bytes = 0
        self._active_start_time: Optional[float] = None
        self._active_start_seq: Optional[int] = None
        self._active_has_chapter_start = False

        # Status sampling + lifecycle.
        self._last_status_logged = 0.0
        self._last_counts_logged = 0.0
        self._open = False
        self._pending_prev: Optional['RunLogWriter'] = None
        # The stream's lock, shared with every other writer of the stream in
        # this process: an open waits here for the previous writer's close.
        # Resolved at first use (``_lock``), on the loop the writer runs on
        self._stream_lock: Optional[asyncio.Lock] = None
        self._worker: Optional[asyncio.Task] = None
        self._upload_queue: List[int] = []

        # ---- Keyframe/delta state (DVR v2 codec) ----------------------------
        # The running accumulated state serialized into each new segment's
        # keyframe, and the delta bases for interior encoding. Payloads are
        # kept AS WRITTEN (post-truncation) so every delta base equals the
        # bytes a reader has in hand.
        # Last status body as written (delta base). None => next status full.
        self._kf_prev_status: Optional[Dict[str, Any]] = None
        # Folded status snapshot (last full snapshot + subsequent status delta events)
        # carried into the next segment's keyframe without mutating the current segment's
        # delta base.
        self._kf_folded_status: Optional[Dict[str, Any]] = None
        # Per pipe id: list of open frames
        # {'component','doc','enterTime','enterSeq','seg','data'}.
        self._kf_open: Dict[Any, List[Dict[str, Any]]] = {}
        # Per pipe id: doc name, call count, touched segment ids, begin time.
        self._kf_docs: Dict[Any, Dict[str, Any]] = {}
        # Recently-closed trace summaries (keyframe display seed).
        self._kf_closed: deque = deque(maxlen=CONST_LOG_KF_CLOSED_TRACES)
        # Console scrollback (terminal semantics; resets at run begin).
        self._kf_console: deque = deque(maxlen=CONST_LOG_KF_SCROLLBACK_LINES)
        # Current pipeflow byPipe map.
        self._kf_by_pipe: Dict[Any, Any] = {}
        # Current chapter context {beginSeq, beginTime} (None before first run).
        self._kf_chapter: Optional[Dict[str, Any]] = None
        # False when this process resumed an existing stream: the open-frame
        # state before the crash/restart is unknown, and the FIRST keyframe
        # this process writes says so.
        self._kf_complete = True

    # -------------------------------------------------------------------------
    # PATHS
    # -------------------------------------------------------------------------

    def _spool_path(self, seg_id: int) -> str:
        """Flat spool file for one of this stream's segments (scope-qualified)."""
        return spool_path(self._spool_root, self._scope_id, self._stream, seg_id, self._spool_tag)

    def _control_path(self) -> str:
        """Store path of this stream's control file (scope prefix applied)."""
        return self._scope_prefix + control_store_path(
            self._project_id, self._source, self._run_kind, self._version, self._store_tag
        )

    def _segment_path(self, seg_id: int) -> str:
        """Store path of one sealed segment (scope prefix applied)."""
        return self._scope_prefix + segment_store_path(
            self._project_id, self._source, self._run_kind, seg_id, self._version, self._store_tag
        )

    # =========================================================================
    # OPEN / RECOVERY
    # =========================================================================

    @property
    def is_live(self) -> bool:
        """Whether this writer is open (between ``open`` and ``end_run``)."""
        return self._open

    @property
    def has_pending_flush(self) -> bool:
        """Whether this writer closed with an undrained upload or unpersisted control."""
        return self._pending_flush

    @property
    def is_opening(self) -> bool:
        """Whether this writer's ``open`` is in flight (registered, storage not yet read)."""
        return self._opening

    @property
    def key(self) -> str:
        """This writer's stream's registry key (``writer_key``; ``continuum_key`` of its control)."""
        return writer_key(self._scope_id, self._stream)

    @property
    def _lock(self) -> asyncio.Lock:
        """
        The stream's lock (``stream_lock``), resolved at its first use and held from then on.

        Every use is inside a coroutine, so the lock is the one of the loop
        the writer runs on, the one a reader's delete of the stream takes on
        that loop too. Resolved where the writer is made instead, a writer
        made with no loop running would hold another lock than that delete.

        Returns:
            The stream's lock on the writer's loop.
        """
        # The writer keeps the lock it resolved: the stream's lock lives only while something refers to it
        if self._stream_lock is None:
            self._stream_lock = stream_lock(self.key)
        return self._stream_lock

    @property
    def is_ending(self) -> bool:
        """Whether the engine that owns this run has begun its teardown (``mark_ending``)."""
        return self._ending

    def mark_ending(self) -> None:
        """
        The owning engine has begun its teardown: its final status and end are on their way.

        A stop that finds the writer so lets the engine write its own outcome
        (``end_live_runs``) instead of closing the chapter as ``interrupted``
        in front of those events.
        """
        self._ending = True

    async def wait_ended(self) -> bool:
        """
        Wait for this writer's run to end and the writer to be torn down.

        Returns:
            True when the run's recording is durable (``end_run``).
        """
        await self._ended.wait()
        return self._durable

    async def wait_opened(self) -> bool:
        """
        Wait for an in-flight ``open`` to finish.

        Returns:
            True when the writer is open; False when its open failed.
        """
        await self._opened.wait()
        return self._open

    @property
    def last_seq(self) -> int:
        """The highest ``logSeq`` this continuum has recorded so far."""
        return int(self._control.get('lastSeq', 0))

    @property
    def last_offered_seq(self) -> int:
        """
        The highest ``logSeq`` this continuum has been OFFERED: recorded, or sampled away (a status).

        A sampled status was still delivered to clients under its seq, so a
        second engine on this continuum must number above it too, or a live
        client holding it would drop the event that repeats it.
        """
        return max(self._offered_seq, self.last_seq)

    async def open(
        self,
        *,
        trigger: str,
        user: str,
        pipeline_hash: str,
        trace_level: Optional[str],
    ) -> None:
        """
        Open (or re-open) the stream for a new run.

        Store-side recovery: load the control file if it exists, verify its
        'uploaded' entries against the store, lift the task's logSeq floor to
        lastSeq + 1 (the continuum continues exactly where the recorded
        stream left off; a fresh stream starts at 1), then append the
        run-begin lifecycle marker and its chapter entry.

        The catalog is read under the stream's lock (``stream_lock``): a
        previous writer of the stream still closing holds it across its seal,
        upload and final catalog write, so this open reads the catalog that
        close stored, never the one from before its seal.

        Args:
            trigger: What started the run ('manual', 'scheduled', ...).
            user: Display identity of the run owner (never a token).
            pipeline_hash: Hash/version of the pipeline config for the header.
            trace_level: The run's pipeline trace level.
        """
        # Announce the open BEFORE anything awaits: from here a joining engine
        # finds this writer in the registry and waits for it. Keep the prior
        # writer linked on _pending_prev until ownership transfers under the
        # stream lock so a concurrent delete-all still finds and invalidates it.
        key = self.key
        prev = WRITERS.get(key)
        self._pending_prev = prev if (prev is not None and prev is not self) else None
        self._opening = True
        self._opened.clear()
        WRITERS[key] = self
        try:
            await self._open_stream(trigger, user, pipeline_hash, trace_level, prev)
        except BaseException:
            self._abandon_open(key, prev)
            raise
        finally:
            self._pending_prev = None
            self._opening = False
            self._opened.set()

    def _abandon_open(self, key: str, prev: Optional['RunLogWriter'] = None) -> None:
        """
        Undo a failed or cancelled ``open``: nothing it set up survives, and the writer reports not open.

        ``_open_stream`` marks the writer open and may have opened the spool
        file and started the worker before the step that failed; a joining
        engine waiting on ``wait_opened`` must see False, and a later open of
        the stream must find no stale registration.

        Args:
            key: This writer's registry key.
            prev: Previous registered writer to restore if it still holds a pending flush or is still ending.
        """
        self._open = False
        self._pending_prev = None
        if WRITERS.get(key) is self:
            if prev is not None and prev is not self and (prev.has_pending_flush or not prev._ended.is_set()):
                WRITERS[key] = prev
            else:
                WRITERS.pop(key, None)
        worker = self._worker
        if worker is not None:
            worker.cancel()
            self._worker = None
        active = self._active_file
        if active is not None:
            try:
                active.close()
            except OSError:
                pass
            self._active_file = None

    async def _open_stream(
        self,
        trigger: str,
        user: str,
        pipeline_hash: str,
        trace_level: str,
        prev: Optional['RunLogWriter'] = None,
    ) -> None:
        """The body of ``open``: storage recovery, the floor, the run-begin marker, the worker."""
        async with self._lock:
            if has_inflight_storage_writes(self.key):
                raise StreamStorageFencedError(f'run-log {self._stream}: previous storage write is still in flight')
            # Ensure the spool root exists (a custom RR_LOG_SPOOL_ROOT may
            # not; the default system temp dir always does).
            os.makedirs(self._spool_root, exist_ok=True)

            # ---- Load or initialize the control file -----------------------
            # Adopt an unpersisted predecessor in the same spool root instead of
            # reading a stale stored catalog that would reuse segment ids and logSeqs.
            adopting = (
                prev is not None
                and prev is not self
                and prev.has_pending_flush
                and prev._spool_root == self._spool_root
            )
            if adopting:
                # Its predecessor's file names too: the catalog adopted is under them (find_log)
                self._store_tag, self._spool_tag = prev._store_tag, prev._spool_tag
                self._control = await self._reconcile_control(copy.deepcopy(prev._control), prev._upload_queue)
            else:
                # A dead server's spool of this stream that the startup salvage
                # could not finish: retry it before reading the catalog, so the
                # catalog this open reads already lists those segments
                unsalvaged = _UNSALVAGED.get(self.key)
                if unsalvaged is not None:
                    try:
                        retried = await _salvage_stream_locked(*unsalvaged)
                    except Exception as exc:
                        self._debug(f'run-log {self._stream}: salvage retry failed ({exc})')
                        retried = False
                    if retried:
                        _UNSALVAGED.pop(self.key, None)
                self._control = await self._load_control()
                unsalvaged = _UNSALVAGED.get(self.key)
                if unsalvaged is not None:
                    # Still kept: this run's segments and logSeqs start past it
                    _hold_unsalvaged_ids(self._control, unsalvaged[6])

            # Retention counts stored bytes: a segment listed without its
            # size is measured now, before this run's first seal needs it
            await self._measure_segments()

            # Seed the continuum from the catalog: the next issued logSeq is
            # control.lastSeq + 1 (a fresh stream starts at 1 — the task's
            # counter initializes there). A crash's unpersisted tail may
            # re-issue values; accepted — the crash also drops every
            # websocket, so clients reconnect with fresh sessions and fresh
            # live buckets, and nothing stale survives to collide.
            last_seq = int(self._control.get('lastSeq', 0))
            if last_seq:
                # This process resumed an existing stream: whatever open-frame
                # state existed before is unknown, and the first keyframe this
                # process writes must say so.
                self._kf_complete = False
                self._raise_seq_floor(last_seq + 1)

            # ---- Run-begin marker (doubles as chapter header) --------------
            if not self._control.get('streamId'):
                self._control['streamId'] = uuid.uuid4().hex
            begin = self._stamp(
                _lifecycle_event(
                    'run-begin',
                    schemaVer=LOG_SCHEMA_VERSION,
                    streamId=self._control['streamId'],
                    projectId=self._project_id,
                    source=self._source,
                    runKind=self._run_kind,
                    trigger=trigger,
                    user=user,
                    pipelineHash=pipeline_hash,
                    traceLevel=trace_level,
                    # Per-run provenance (B14): the org+team context this RUN
                    # resolved secrets/billing under — a stream spans runs
                    # across org switches, so the stamp rides each run.
                    orgId=self._org_id,
                    teamId=self._team_id,
                )
            )
            prev_end_time = self._control.get('endTime')
            self._append_event(begin)
            self._active_has_chapter_start = True

            # Chapter entry: completed at end_run. Before appending, close any
            # DANGLING chapter (endTime null): a killed/crashed run never wrote
            # its run-end, and leaving it open would make consumers treat it as
            # still live and merge it with the next run. Its end is the
            # stream's last recorded activity (capped at this run's begin) —
            # the honest completion the dead process never wrote (self-healing
            # on every open).
            chapters: List[Dict[str, Any]] = self._control.setdefault('chapters', [])
            stream_last = float(prev_end_time) if prev_end_time is not None else float(begin['body']['eventTime'])
            for chapter in chapters:
                if chapter.get('endTime') is None:
                    dangling_end = min(stream_last, float(begin['body']['eventTime']))
                    # Never end a chapter before it began (clock edge cases).
                    chapter['endTime'] = max(dangling_end, float(chapter.get('beginTime') or 0))
                    chapter['outcome'] = 'interrupted'
            chapters.append(
                {
                    'beginTime': begin['body']['eventTime'],
                    'beginSeq': begin['body']['logSeq'],
                    'endTime': None,
                    'outcome': None,
                    # Whether THIS run recorded traces — None/'none' lets the
                    # UI say "tracing was off" instead of "no data yet". The
                    # level the run starts with; a request traced in more
                    # detail raises it (_raise_trace_level)
                    'traceLevel': trace_level,
                }
            )
            del chapters[:-CONST_LOG_CHAPTERS]

            self._control['completed'] = False
            self._open = True
            await self._write_control()

            # The stream's live writer (delete coordination + L5 live-tail
            # composition): registered at the start of open, confirmed here
            WRITERS[writer_key(self._scope_id, self._stream)] = self
            self._pending_prev = None
            if adopting:
                prev._pending_flush = False
                if prev._worker is not None:
                    prev._worker.cancel()
                    prev._worker = None

            # Background worker: backstop seal + upload drain + retention.
            self._worker = asyncio.create_task(self._worker_loop())

    def _empty_control(self) -> Dict[str, Any]:
        """Return a fresh, empty control dict for this stream."""
        return {
            'schemaVer': LOG_SCHEMA_VERSION,
            'streamId': uuid.uuid4().hex,
            'projectId': self._project_id,
            'source': self._source,
            'runKind': self._run_kind,
            # The owner whose tree holds the stream (plan 7.5) and the
            # pinned version of a pinned run's stream (C.36)
            'owner': self._owner,
            'version': self._version,
            # Secret/billing provenance: which org+team context the
            # stream's runs resolved under (B14) — auditable after an
            # org switch changes what a re-run would resolve.
            'orgId': self._org_id,
            'teamId': self._team_id,
            'startTime': None,
            'endTime': None,
            'lastSeq': 0,
            'nextSegmentId': 0,
            'horizonSeq': 0,
            'segments': [],
            'chapters': [],
            'completed': True,
        }

    async def _rebuild_control(self, reason: str) -> Dict[str, Any]:
        """Rebuild the catalog from stored segments so a corrupt control never overwrites history."""
        ctrl_path = self._control_path()
        directory = posixpath.dirname(ctrl_path)
        base = posixpath.basename(ctrl_path)[: -len('.json')]
        seg_re = re.compile(re.escape(base) + r'\.(\d{6,})\.jsonl')
        try:
            listing = await self._store.list_dir(directory, with_info=False)
        except StorageNotFoundError:
            seg_ids: List[int] = []
        else:
            matches = (seg_re.fullmatch(entry['name']) for entry in listing['entries'] if entry['type'] == 'file')
            seg_ids = sorted(int(match.group(1)) for match in matches if match)

        segments: List[Dict[str, Any]] = []
        chapters: List[Dict[str, Any]] = []
        next_seg_id = 0
        last_seq = 0
        start_time: Optional[float] = None
        end_time: Optional[float] = None
        for seg_id in seg_ids:
            next_seg_id = max(next_seg_id, seg_id + 1)
            try:
                raw_seg = await self._store.read(self._segment_path(seg_id))
            except StorageNotFoundError:
                continue
            raw_bytes = raw_seg.encode('utf-8') if isinstance(raw_seg, str) else bytes(raw_seg)
            scanned = _scan_segment_lines(raw_bytes.splitlines(keepends=True), chapters, end_time or 0.0)
            if scanned is None:
                continue
            _data, first_seq, seg_last_seq, seg_start, seg_end, has_chapter_start = scanned
            segments.append(
                {
                    'startTime': seg_start,
                    'endTime': seg_end,
                    'chapterStart': has_chapter_start,
                    'seq': first_seq,
                    'id': seg_id,
                    'state': 'uploaded',
                    'bytes': len(raw_bytes),
                }
            )
            last_seq = max(last_seq, seg_last_seq)
            start_time = seg_start if start_time is None else min(start_time, seg_start)
            end_time = seg_end if end_time is None else max(end_time, seg_end)

        del chapters[:-CONST_LOG_CHAPTERS]
        control = self._empty_control()
        control['segments'] = segments
        control['chapters'] = chapters
        control['nextSegmentId'] = next_seg_id
        control['lastSeq'] = last_seq
        control['startTime'] = start_time
        control['endTime'] = end_time
        control['horizonSeq'] = segments[0]['seq'] if segments and segments[0]['id'] > 0 else 0
        control['completed'] = not chapters or all(ch.get('endTime') is not None for ch in chapters)
        msg = (
            f'Run-log control for {self._stream} is unreadable ({reason}); '
            f'rebuilt {len(segments)} segment(s), {len(chapters)} chapter(s), nextSegmentId={next_seg_id}'
        )
        _warn(msg)
        self._debug(msg)
        return control

    async def _load_control(self) -> Dict[str, Any]:
        """
        Load the stream's control file from the store, or initialize one.

        'spooled' entries from a previous process are dropped (their spool
        died with the container — the accepted loss window), unless the store
        holds them whole, or does not answer for them (they stay listed);
        'uploaded' entries are trusted (the ordering invariant guarantees the
        object landed before the state flipped).

        How the stream's files are named is decided with it (``find_log``),
        before the first of them is touched.
        """
        self._store_tag, self._spool_tag, raw = await find_log(
            self._store,
            self._owner,
            self._project_id,
            self._source,
            self._run_kind,
            self._version,
            self._spool_root,
            opening=True,
        )
        if raw is None:
            # First run of this stream (or fresh catalog after external reset):
            # drop any cached decoded segments for this stream so seg 0 cannot alias.
            _READ_CACHE.invalidate_stream(self._scope_id, self._stream)
            return self._empty_control()
        # A failed read (anything but not-found) propagates: starting fresh
        # here would write an empty control over the stored history.
        try:
            control = json.loads(raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else raw)
        except (ValueError, UnicodeDecodeError) as e:
            # A rebuilt catalog may renumber from what the store still holds: no cached decoded segment may alias
            _READ_CACHE.invalidate_stream(self._scope_id, self._stream)
            return await self._rebuild_control(str(e))
        if not isinstance(control, dict):
            _READ_CACHE.invalidate_stream(self._scope_id, self._stream)
            return await self._rebuild_control(f'expected JSON object, got {type(control).__name__}')

        # Same-process handoff recovery: if a retired writer in this process
        # sealed its final segment to the same spool root and completed its
        # chapter in memory, but the store catalog write failed or timed out,
        # adopt that catalog while its sealed spool file still exists on disk.
        # (A writer still pending its flush is adopted by ``_open_stream`` instead.)
        pending = _UNPERSISTED_CONTROLS.get(self.key)
        if pending is not None:
            pending_ctrl, pending_seg_id, pending_spool_root = pending
            if (
                pending_spool_root == self._spool_root
                and os.path.exists(self._spool_path(pending_seg_id))
                and int(pending_ctrl.get('lastSeq', 0)) >= int(control.get('lastSeq', 0))
                and int(pending_ctrl.get('nextSegmentId', 0)) >= int(control.get('nextSegmentId', 0))
                and int(pending_ctrl.get('horizonSeq', 0)) >= int(control.get('horizonSeq', 0))
            ):
                control = copy.deepcopy(pending_ctrl)
            else:
                _UNPERSISTED_CONTROLS.pop(self.key, None)

        return await self._reconcile_control(control)

    async def _reconcile_control(
        self, control: Dict[str, Any], extra_queued: Optional[List[int]] = None
    ) -> Dict[str, Any]:
        """Keep uploaded entries and spooled entries whose local file still exists; queue them for upload."""
        # One rule for same-process reopen AND cross-container recovery:
        # trust the filesystem. 'uploaded' entries are always kept (the
        # ordering invariant guarantees the object landed). 'spooled'
        # entries are kept — and re-queued for upload — when their spool
        # file still exists (same-process continue). One whose spool file
        # died with a previous container is kept as 'uploaded' when the
        # store has it, whole (its upload landed, the catalog that would
        # have said so was never stored); else it is dropped (the accepted
        # loss window). One the store fails to answer for stays listed as
        # spooled, not queued (nothing here to upload): readers serve it from
        # the store, and the next open asks again. Dropping it would leave a
        # stored segment unreadable; stopping the open would leave the run
        # unlogged, and every later one while the store keeps failing for it.
        # The active descriptor follows the same rule.
        kept: List[Dict[str, Any]] = []
        lost = 0
        for seg in control.get('segments', []):
            seg_spool = self._spool_path(int(seg['id']))
            if seg.get('state') == 'uploaded':
                kept.append(seg)
                if os.path.exists(seg_spool):
                    self._cleanup_spool_after_catalog.append(seg_spool)
                continue
            if os.path.exists(seg_spool):
                kept.append(seg)
                self._upload_queue.append(int(seg['id']))
                continue
            try:
                stored = await self._stored_whole(seg)
            except Exception as e:
                self._debug(
                    f'run-log {self._stream}: segment {seg["id"]} kept as spooled, the store did not answer: {e}'
                )
                kept.append(seg)
                continue
            if stored:
                seg['state'] = 'uploaded'
                kept.append(seg)
            else:
                lost += 1
        control['segments'] = kept
        if lost:
            self._debug(f'run-log {self._stream}: dropped {lost} spooled segment(s) lost with a previous process')
        if extra_queued:
            for seg_id in extra_queued:
                if seg_id not in self._upload_queue and os.path.exists(self._spool_path(seg_id)):
                    self._upload_queue.append(seg_id)

        active = control.get('active')
        if active is not None:
            if not os.path.exists(self._spool_path(int(active.get('id', 0)))):
                control.pop('active', None)
        return control

    async def _stored_whole(self, seg: Dict[str, Any]) -> bool:
        """
        Whether the store holds a segment the catalog lists as spooled, byte for byte as its seal recorded it.

        Its upload landed and the catalog that would have listed it as stored did not (``_drain_uploads`` keeps the
        spool copy then, and the server went before it tried again). The object is under this stream's own name, which
        the catalog decided (``find_log``); its size and SHA-256 tell it from one an earlier history left under the
        same number. An entry without both recorded, or an object that is not there, counts as not stored.

        Raises:
            StorageError: The store failed to answer: whether it holds the segment is not known.
        """
        size, digest = seg.get('bytes'), seg.get('sha256')
        if not isinstance(size, int) or not isinstance(digest, str):
            return False
        try:
            raw = await self._store.read(self._segment_path(int(seg['id'])))
        except StorageNotFoundError:
            return False
        return len(raw) == size and hashlib.sha256(raw).hexdigest() == digest

    async def _measure_segments(self) -> None:
        """
        Give every listed segment that has no recorded size its real one (``bytes``, in its catalog entry).

        An entry sealed by this writer carries ``bytes`` from its seal; one
        a server that recorded no sizes wrote does not. Its size is read from
        where the segment is: its spool file while it is still spooled, else
        its store object. A size that cannot be read (the store did not
        answer, the object is not there) is left unrecorded, counts as zero
        toward the byte budget, and is asked for again at the stream's next
        open: retention never evicts on a guessed size.
        """

        async def measure(seg: Dict[str, Any]) -> None:
            """Record one segment's size, from its spool file or its store object."""
            seg_id = int(seg['id'])
            # The spool copy is the segment itself until it is uploaded
            try:
                seg['bytes'] = os.path.getsize(self._spool_path(seg_id))
                return
            except OSError:
                pass
            # Uploaded: the store object's own size
            try:
                info = await self._store.stat(self._segment_path(seg_id))
            except Exception as e:
                self._debug(f'run-log {self._stream}: size of segment {seg_id} not read: {e}')
                return
            if info.get('exists') and isinstance(info.get('size'), int):
                seg['bytes'] = info['size']

        unsized = [seg for seg in self._control.get('segments', []) if not isinstance(seg.get('bytes'), int)]
        if unsized:
            await asyncio.gather(*(measure(seg) for seg in unsized))

    # =========================================================================
    # APPEND PATH
    # =========================================================================

    @property
    def chapter_begin_seq(self):
        """
        The current chapter's begin seq — the run-begin marker's continuum
        seq, i.e. the run's PERMANENT chapter identity. None before the
        first run begins.
        """
        return (self._kf_chapter or {}).get('beginSeq')

    def append(self, message: Dict[str, Any]) -> None:
        """
        Append one stamped event to the active segment (synchronous, cheap).

        This is a LOG: every event delivered to clients is recorded — there
        is deliberately NO type filter. Status snapshots are rate-limited
        (sampled), payloads are capped, one JSONL line goes to the local
        spool, and a seal triggers when the size threshold is crossed. Never
        blocks on the store — all store traffic happens in the background
        worker.

        Args:
            message: A stamped DAP event message (body eventTime + logSeq).
        """
        if not self._open:
            return

        # Offered, whether it is recorded or sampled away (last_offered_seq)
        seq = (message.get('body') or {}).get('logSeq')
        if isinstance(seq, int) and seq > self._offered_seq:
            self._offered_seq = seq

        event_type = message.get('event', '')

        # Internal subprocess billing metrics (>MET*) are server-only telemetry
        # with no run-log readers; never persist them (R14-C07-03-b1).
        if event_type == 'apaevt_status_metrics':
            return

        # Status snapshots are sampled: at most one per interval keeps coarse
        # post-hoc metrics without bloating the log. The task's FINAL zeroed
        # snapshot (body.final) and state/readiness transitions always land so
        # replay reflects lifecycle state immediately.
        if event_type == 'apaevt_status_update':
            body = message.get('body') if isinstance(message.get('body'), dict) else {}
            now = body.get('eventTime') or time.time()
            prev = self._kf_folded_status if self._kf_folded_status is not None else self._kf_prev_status
            state_changed = isinstance(prev, dict) and (
                body.get('state') != prev.get('state') or body.get('serviceUp') != prev.get('serviceUp')
            )
            if not body.get('final') and not state_changed:
                if now - self._last_status_logged < CONST_LOG_STATUS_SAMPLE_SECONDS:
                    return
            self._last_status_logged = now
        elif event_type == 'apaevt_status_counts':
            now = (message.get('body') or {}).get('eventTime') or time.time()
            if now - self._last_counts_logged < CONST_LOG_STATUS_SAMPLE_SECONDS:
                return
            self._last_counts_logged = now

        self._raise_trace_level(message.get('body') or {})
        self._append_event(truncate_event(message))

    def _raise_trace_level(self, body: Dict[str, Any]) -> None:
        """The run's chapter says the level the run was started with, or a higher one a request in it was recorded at."""
        chapters = self._control.get('chapters')
        if (
            chapters
            and body.get('traceId')
            and _level_rank(body.get('traceLevel')) > _level_rank(chapters[-1].get('traceLevel'))
        ):
            chapters[-1]['traceLevel'] = body['traceLevel']

    @property
    def seal_scope(self) -> Tuple[str, str]:
        """
        ``(org id, stream identity)`` a sealed span of this continuum is bound to (``run_log_seal.associated_data``).

        The org is the one this writer's runs resolve under (stamped on each run-begin as ``orgId``), the stream the
        continuum's own key, so a span opens only in its own org's continuum.
        """
        return self._org_id, writer_key(self._scope_id, self._stream)

    def append_restart(self, **fields: Any) -> None:
        """
        Append a ``restart`` marker: the run was put on another version and its chapter goes on.

        Args:
            **fields: Who, which run, from and to which version (never tokens or credentials).
        """
        # Another engine may number events of this continuum too: the marker's seq comes after all it was offered
        self._raise_seq_floor(self.last_offered_seq + 1)
        self._append_event(self._stamp(_lifecycle_event('restart', **fields)))

    def _append_event(self, message: Dict[str, Any]) -> None:
        """
        Encode + write + state-track one full event (the v2 codec pipeline).

        Order matters: the segment (and its keyframe) must exist BEFORE the
        event is processed — the keyframe is the state at the segment's
        START, so it must not include this event's own state mutation.

        Every record this writer writes is a sealed record (``run_log_seal``):
        one the event path already sealed arrives stamped ``"seal": 1``; any
        other (a lifecycle marker, an event with nothing held) has each of its
        strings escaped and the stamp added here, so a reader can tell it from
        a record written before sealing existed and read it back exactly.
        """
        if not is_sealed_record(message):
            message = escape_record(message)
        # 1. Ensure the active segment exists; a fresh segment gets its
        #    keyframe written from the CURRENT (pre-event) state.
        self._ensure_active(message)

        # 2. Track the continuum from the event AS STAMPED (the codec may move
        #    a status body under its delta key, where the line writer would not
        #    see the sequence), then encode against the state (delta bodies
        #    where a same-segment base exists) and update the state machine.
        #    Codec failures must never break logging: fall back to the full event.
        self._track(message)
        seg_id = int(self._control.get('nextSegmentId', 0))
        try:
            encoded = self._kf_process(message, seg_id)
        except Exception as e:
            self._debug(f'run-log {self._stream}: codec error ({e}); event stored full')
            encoded = message

        # 3. Write the (possibly delta-encoded) line.
        self._append_line(encoded)

    def _ensure_active(self, message: Dict[str, Any]) -> None:
        """Lazily open the active segment; write its keyframe when fresh."""
        if self._active_file is not None:
            return

        # Seal-or-continue: a later run in the SAME process reopens the
        # previous run's unsealed active file (same id) and restores its
        # descriptor, so the shared segment keeps one coherent start
        # time/seq across runs.
        seg_id = int(self._control.get('nextSegmentId', 0))
        self._active_path = self._spool_path(seg_id)
        # Line-buffered: every appended event reaches the OS immediately,
        # so rrext_log reads of the ACTIVE segment are current to the
        # last event — gap-free live composition (store + spool + active)
        # without any separate in-memory tail structure.
        # newline='\n' pins the on-disk line ending on every platform:
        # segments are a byte-exact wire/storage format (raw segment
        # fetch, downloads), so Windows' \r\n translation must not leak
        # into them.
        self._active_file = open(self._active_path, 'a', encoding='utf-8', buffering=1, newline='\n')
        self._active_bytes = os.path.getsize(self._active_path)
        resumed = self._control.get('active') if self._active_bytes > 0 else None
        if resumed and int(resumed.get('id', -1)) == seg_id:
            self._active_start_time = resumed.get('startTime')
            self._active_start_seq = resumed.get('seq')
            self._active_has_chapter_start = bool(resumed.get('chapterStart'))
        else:
            self._active_start_time = float((message.get('body') or {}).get('eventTime') or time.time())
            self._active_start_seq = int((message.get('body') or {}).get('logSeq') or 0)

        # A BRAND-NEW segment opens with its keyframe preamble — the
        # accumulated state at this boundary, making the segment fold
        # standalone. A resumed active file already has content (its
        # keyframe was written when it was born).
        if self._active_bytes == 0:
            # The keyframe is the state built from sealed records: stamped as one, so it is read the same way
            keyframe = self._keyframe_dict()
            line = _dumps_jsonl({**keyframe, SEAL_STAMP: SEAL_VERSION}) + '\n'
            self._active_file.write(line)
            self._active_bytes += len(line.encode('utf-8'))
            # Align this new segment's status delta base with the exact bounded keyframe status written above
            # so subsequent status_update deltas decode identically from the segment keyframe.
            kf_status = keyframe.get('status') or None
            self._kf_prev_status = dict(kf_status) if kf_status else None
            if kf_status is not None:
                self._kf_folded_status = dict(kf_status)
            # After the first keyframe this process writes, its state IS the
            # continuous truth again.
            self._kf_complete = True

        # A live reader reads this writer's catalog: name this segment at once (also after a delete-all
        # discarded the active descriptor), not from the next control write on
        self._sync_active_descriptor()

    def _track(self, message: Dict[str, Any]) -> None:
        """Advance the continuum's lastSeq and time span from one stamped event (before encoding)."""
        body_stamps = message.get('body') or {}
        self._control['lastSeq'] = max(int(self._control.get('lastSeq', 0)), int(body_stamps.get('logSeq') or 0))
        self._control['endTime'] = float(body_stamps.get('eventTime') or time.time())
        if self._control.get('startTime') is None:
            self._control['startTime'] = self._control['endTime']

    def _append_line(self, message: Dict[str, Any]) -> None:
        """Serialize one encoded line, append it, and run the seal check."""
        # The codec may have rebuilt the record (a status delta): the stamp rides the line as written
        if isinstance(message, dict) and message.get(SEAL_STAMP) != SEAL_VERSION:
            message = {**message, SEAL_STAMP: SEAL_VERSION}
        line = _dumps_jsonl(message) + '\n'
        self._active_file.write(line)
        self._active_bytes += len(line.encode('utf-8'))

        # The chapter marker (the sequence and times were tracked before encoding)
        if message.get('event') == 'apaevt_log_lifecycle' and message.get('body', {}).get('action') == 'run-begin':
            self._active_has_chapter_start = True
            self._sync_active_descriptor()

        # Size seal AFTER the write (write-then-check): checking before would
        # loop forever on any event larger than the segment target — an
        # oversized event yields an oversized single-event segment instead.
        if self._active_bytes >= CONST_LOG_SEGMENT_BYTES:
            self._seal_active()

    # =========================================================================
    # KEYFRAME / DELTA STATE MACHINE (the v2 codec, writer side)
    # =========================================================================

    def _keyframe_dict(self) -> Dict[str, Any]:
        """
        Build the keyframe preamble from the current accumulated state.

        Everything in the keyframe is COMPACT (summaries + touched-segment
        lists); full payloads live only in segment interiors. The console
        block IS the terminal's scrollback at this boundary.
        """
        open_frames: List[Dict[str, Any]] = []
        open_traces: List[Dict[str, Any]] = []
        partial = False
        for pid, doc_info in self._kf_docs.items():
            if len(open_traces) >= CONST_LOG_KF_OPEN_CEILING:
                partial = True
                break
            open_traces.append(
                {
                    'id': pid,
                    'doc': doc_info.get('doc'),
                    'beginSeq': doc_info.get('beginSeq'),
                    'beginTime': doc_info.get('beginTime'),
                    'calls': doc_info.get('calls', 0),
                    'touched': sorted(doc_info.get('touched', ())),
                }
            )
        frames_partial = False
        for pid, stack in self._kf_open.items():
            if frames_partial:
                break
            doc_info = self._kf_docs.get(pid, {})
            touched = sorted(doc_info.get('touched', ()))
            for frame in stack:
                if len(open_frames) >= CONST_LOG_KF_OPEN_CEILING:
                    frames_partial = True
                    partial = True
                    break
                open_frame: Dict[str, Any] = {
                    'id': pid,
                    'component': frame.get('component'),
                    'doc': doc_info.get('doc'),
                    'enterTime': frame.get('enterTime'),
                    'enterSeq': frame.get('enterSeq'),
                    'touched': touched,
                }
                if doc_info.get('beginTime') is not None:
                    open_frame['beginTime'] = doc_info['beginTime']
                if doc_info.get('beginSeq') is not None:
                    open_frame['beginSeq'] = doc_info['beginSeq']
                if doc_info.get('calls') is not None:
                    open_frame['calls'] = doc_info['calls']
                open_frames.append(open_frame)

        status: Dict[str, Any] = {}
        if self._kf_folded_status:
            bounded_status = truncate_event(
                {
                    'type': 'event',
                    'event': 'apaevt_status_update',
                    SEAL_STAMP: SEAL_VERSION,
                    'body': dict(self._kf_folded_status),
                },
                max_bytes=CONST_LOG_EVENT_PAYLOAD_BYTES,
            )
            status = dict(bounded_status.get('body') or {})

        return {
            'type': 'keyframe',
            'ver': LOG_SCHEMA_VERSION,
            'streamId': self._control.get('streamId'),
            'complete': self._kf_complete,
            'partial': partial,
            'chapter': self._kf_chapter,
            'status': status,
            'byPipe': self._kf_by_pipe,
            'openTraces': open_traces,
            'openFrames': open_frames,
            'closedRecent': list(self._kf_closed),
            'console': {
                'lines': list(self._kf_console),
                'truncated': len(self._kf_console) == self._kf_console.maxlen,
            },
        }

    def _kf_process(self, msg: Dict[str, Any], seg_id: int) -> Dict[str, Any]:
        """
        Encode one event against the state machine and update the state.

        Deltas are emitted ONLY when the base lives in the SAME segment
        (status: previous status or the keyframe base; leave: its paired
        enter written into this segment) — every segment stays decodable
        from its own keyframe alone. State stores payloads AS WRITTEN so
        delta bases equal the bytes a reader holds.

        Args:
            msg: The full (already truncated) event.
            seg_id: The segment this event is being written into.

        Returns:
            The event to write — delta-encoded where a base exists.
        """
        event = msg.get('event')
        body = msg.get('body')

        # ---- Lifecycle: run boundaries reset the accumulated state ----------
        if event == 'apaevt_log_lifecycle' and isinstance(body, dict):
            action = body.get('action')
            if action == 'run-begin':
                self._kf_chapter = {'beginSeq': body.get('logSeq'), 'beginTime': body.get('eventTime')}
                self._kf_open.clear()
                self._kf_docs.clear()
                self._kf_closed.clear()
                self._kf_console.clear()
                self._kf_by_pipe = {}
            elif action == 'run-end':
                etime = float(body.get('eventTime') or 0)
                for pid, info in list(self._kf_docs.items()):
                    self._kf_closed.append(
                        {
                            'doc': info.get('doc'),
                            'id': pid,
                            'beginSeq': info.get('beginSeq'),
                            'beginTime': info.get('beginTime'),
                            'elapsed': max(0.0, etime - float(info.get('beginTime') or etime)),
                            'calls': info.get('calls', 0),
                            'touched': sorted(info.get('touched', ())),
                        }
                    )
                self._kf_open.clear()
                self._kf_docs.clear()
                self._kf_by_pipe = {}
            return msg

        # ---- Status: delta against the previous snapshot --------------------
        if event == 'apaevt_status_update' and isinstance(body, dict):
            prev = self._kf_prev_status
            # The status as written is the delta base the decoder holds and the keyframes' snapshot: a cut one still
            # carries every count and the state (truncate_event never cuts a status to its identity)
            self._kf_prev_status = body
            self._kf_folded_status = dict(body) if body else self._kf_folded_status
            if prev is None:
                return msg
            encoded = dict(msg)
            encoded['body'] = {DELTA_KEY: shallow_delta(prev, body)}
            return encoded

        if event in STATUS_DELTA_EVENTS and isinstance(body, dict) and self._kf_folded_status is not None:
            self._kf_folded_status = fold_status_event(dict(self._kf_folded_status), msg)
            return msg

        # ---- Flow: open/close frames, leave deltas, touched tracking --------
        if event == 'apaevt_flow' and isinstance(body, dict):
            op = body.get('op')
            pid = body.get('id')
            component = body.get('component')
            trace = body.get('trace') or {}
            data = trace.get('data')
            etime = float(body.get('eventTime') or 0)

            doc_info = self._kf_docs.get(pid)
            if doc_info is not None:
                doc_info.setdefault('touched', set()).add(seg_id)

            if op == 'begin':
                doc_entry: Dict[str, Any] = {
                    'doc': component,
                    'calls': 0,
                    'beginTime': etime,
                    # Begin-event continuum seq — the trace's PERMANENT identity
                    # (slot ids recycle; the seq never does).
                    'beginSeq': body.get('logSeq'),
                    'touched': {seg_id},
                    'pipes': list(body.get('pipes') or []),
                }
                for key in ('traceId', 'controlId', 'userId', 'runKind', 'audience', 'version', 'pinned', 'rung'):
                    if key in body and body[key] is not None:
                        doc_entry[key] = body[key]
                self._kf_docs[pid] = doc_entry
                self._kf_open[pid] = []
                self._kf_by_pipe[pid] = body.get('pipes') or []
                return msg

            if op == 'enter':
                self._kf_by_pipe[pid] = body.get('pipes') or []
                if doc_info is not None:
                    doc_info['calls'] = int(doc_info.get('calls', 0)) + 1
                self._kf_open.setdefault(pid, []).append(
                    {
                        'component': component,
                        'enterTime': etime,
                        'enterSeq': body.get('logSeq'),
                        'seg': seg_id,
                        'data': data,
                    }
                )
                return msg

            if op == 'leave':
                self._kf_by_pipe[pid] = body.get('pipes') or []
                stack = self._kf_open.get(pid) or []
                match_idx = next(
                    (i for i in range(len(stack) - 1, -1, -1) if stack[i].get('component') == component), None
                )
                frame = stack.pop(match_idx) if match_idx is not None else None
                # Same-segment base only: a cross-boundary leave stores full.
                if (
                    frame is not None
                    and frame.get('seg') == seg_id
                    and isinstance(data, dict)
                    and isinstance(frame.get('data'), dict)
                ):
                    encoded = dict(msg)
                    new_trace = dict(trace)
                    new_trace['data'] = {DELTA_KEY: shallow_delta(frame['data'], data)}
                    new_body = dict(body)
                    new_body['trace'] = new_trace
                    encoded['body'] = new_body
                    return encoded
                return msg

            if op == 'end':
                info = self._kf_docs.pop(pid, None)
                self._kf_open.pop(pid, None)
                self._kf_by_pipe.pop(pid, None)
                if info is not None:
                    self._kf_closed.append(
                        {
                            'doc': info.get('doc'),
                            'id': pid,
                            'beginSeq': info.get('beginSeq'),
                            'beginTime': info.get('beginTime'),
                            'elapsed': max(0.0, etime - float(info.get('beginTime') or etime)),
                            'calls': info.get('calls', 0),
                            'touched': sorted(info.get('touched', ())),
                        }
                    )
                return msg

            return msg

        # ---- SSE: node narration belongs to its trace — keep the touched
        # list truthful so a sparse (touched-based) walk never skips a
        # segment whose only activity for the trace is SSE messages.
        if event == 'apaevt_sse' and isinstance(body, dict):
            sse_doc = self._kf_docs.get(body.get('pipeId'))
            if sse_doc is not None:
                sse_doc.setdefault('touched', set()).add(seg_id)
            return msg

        # ---- Console: roll the scrollback -----------------------------------
        if event == 'output' and isinstance(body, dict):
            for line in str(body.get('output', '')).splitlines():
                self._kf_console.append(line[:CONST_LOG_KF_SCROLLBACK_LINE_CHARS])
            return msg

        return msg

    # =========================================================================
    # SEAL / UPLOAD / RETENTION
    # =========================================================================

    def _seal_active(self) -> None:
        """
        Seal the active segment: close it, record its control entry
        ('spooled'), queue its upload, and run retention.
        """
        if self._active_file is None:
            return

        self._active_file.close()
        self._active_file = None

        seg_id = int(self._control.get('nextSegmentId', 0))
        self._control['nextSegmentId'] = seg_id + 1

        # The sealed segment's size as stored (on-disk UTF-8 bytes): what retention adds up
        try:
            size = os.path.getsize(self._active_path)
        except OSError:
            size = self._active_bytes
        # And what it holds: a later server tells the stored copy from
        # another object under the same number by it (_stored_whole)
        digest = _file_sha256(self._active_path)

        # Control entry — the agreed shape (+ id/state ledger fields, and the
        # segment's size in bytes).
        self._control.setdefault('segments', []).append(
            {
                'startTime': self._active_start_time,
                'endTime': self._control.get('endTime'),
                'chapterStart': self._active_has_chapter_start,
                'seq': self._active_start_seq,
                'id': seg_id,
                'state': 'spooled',
                'bytes': size,
                'sha256': digest,
            }
        )
        self._active_path = None
        self._active_bytes = 0
        self._active_start_time = None
        self._active_start_seq = None
        self._active_has_chapter_start = False
        self._sync_active_descriptor()

        self._upload_queue.append(seg_id)
        self._apply_retention()

    def _discard_active_segment(self) -> Optional[str]:
        """Close and reset the open active segment before delete-all removes its spool file."""
        active = self._active_file
        if active is not None:
            try:
                active.close()
            except OSError:
                pass
            self._active_file = None
        path = self._active_path
        self._active_path = None
        self._active_bytes = 0
        self._active_start_time = None
        self._active_start_seq = None
        self._active_has_chapter_start = False
        self._upload_queue.clear()
        return path

    def _apply_retention(self) -> None:
        """
        Evict the oldest segments: past the byte budget, older than the history age, or past the catalog's length.

        The budget is ``CONST_LOG_RETAINED_BYTES`` of sealed segments, by
        each entry's recorded ``bytes`` (an entry with none recorded counts
        as zero: ``_measure_segments``). Every run end seals a segment, so a
        stream of many small runs keeps them all; a run larger than the
        budget keeps its newest segments, and the newest sealed segment is
        never evicted for its size. A segment whose ``endTime`` is older
        than the history age (``CONST_LOG_HISTORY_SECONDS``, 30 days for
        every run) goes whatever the stream holds, and
        the oldest goes while the catalog lists more than
        ``CONST_LOG_SEGMENTS``.

        Eviction deletes the store object AND any spool copy (lease-deferred)
        and advances the horizon to the first seq still held. A segment whose
        upload is in flight is still spooled: the drain deletes its object
        once the upload lands (``_drain_uploads``). Chapters that
        fell wholly off the horizon are trimmed with them. A run whose first
        segments went keeps its chapter (its end is not behind the horizon):
        each segment kept opens with a keyframe naming that chapter, and a
        read from the chapter's begin is answered from the horizon with
        ``truncatedAtSeq``.
        """
        segments: List[Dict[str, Any]] = self._control.get('segments', [])
        cutoff = time.time() - CONST_LOG_HISTORY_SECONDS
        retained = sum(int(seg.get('bytes') or 0) for seg in segments)
        evicted_any = False
        horizon_time = 0.0

        while segments:
            # Oldest first, for any of the three reasons; the size alone never takes the last segment
            expired = (segments[0].get('endTime') or 0) < cutoff
            over_length = len(segments) > CONST_LOG_SEGMENTS
            over_budget = retained > CONST_LOG_RETAINED_BYTES and len(segments) > 1
            if not (expired or over_length or over_budget):
                break
            evicted = segments.pop(0)
            evicted_any = True
            retained -= int(evicted.get('bytes') or 0)
            seg_id = int(evicted['id'])

            # Store object (only exists once uploaded).
            if evicted.get('state') == 'uploaded':
                asyncio.get_event_loop().create_task(self._delete_store_segment(seg_id))

            # Spool copy — routed through the lease table (deferred delete).
            LEASES.delete(self._spool_path(seg_id))
            _READ_CACHE.invalidate_segment(self._scope_id, self._stream, seg_id)
            # And its upload, if still queued: a queue head whose spool copy is
            # gone would block every upload behind it
            if seg_id in self._upload_queue:
                self._upload_queue.remove(seg_id)

            # Horizon bookkeeping.
            self._control['horizonSeq'] = max(int(self._control.get('horizonSeq', 0)), int(evicted.get('seq') or 0))
            horizon_time = max(horizon_time, float(evicted.get('endTime') or 0))
            self._control['startTime'] = segments[0].get('startTime') if segments else None

        if evicted_any:
            # Step 2: move horizonSeq to the first sequence number still held
            first_held = _first_held_seq(self._control, self)
            if first_held:
                self._control['horizonSeq'] = max(int(self._control.get('horizonSeq', 0)), first_held)

            # Step 3: trim chapters that no longer overlap any retained segment
            first_kept_seq = int(segments[0].get('seq') or 0) if segments else None
            first_is_continuation = bool(segments) and not segments[0].get('chapterStart')
            self._control['chapters'] = _trim_chapters(
                self._control.get('chapters', []),
                first_kept_seq,
                first_is_continuation,
                horizon_time,
            )

    async def _delete_store_segment(self, seg_id: int) -> None:
        """Delete one evicted segment object from the store (best-effort)."""
        try:
            await self._store.delete(self._segment_path(seg_id))
        except Exception as e:
            self._debug(f'run-log {self._stream}: failed deleting evicted segment {seg_id}: {e}')

    def _warn(self, detail: str) -> None:
        """Report a run-log failure to both the debug channel and the server log at warning level."""
        message = f'run-log {self._stream}: {detail}'
        self._debug(message)
        from rocketlib import warning

        warning(message)

    async def _drain_uploads(self) -> bool:
        """
        Upload queued sealed segments (oldest first).

        Ordering invariant: the store object is fully written, THEN the
        control entry flips to 'uploaded' AND that catalog is persisted, THEN
        the spool copy is deleted via the lease table. A crash between any two
        steps leaves a state reconciliation can resolve. A catalog that could
        not be persisted keeps the spool copy and the queue entry: a catalog
        that never listed the object must not lose its only other copy.

        Returns:
            True when the queue is empty: every sealed segment is in the store and listed.
        """
        while self._upload_queue:
            seg_id = self._upload_queue[0]
            path = self._spool_path(seg_id)
            entry = next((seg for seg in self._control.get('segments', []) if seg.get('id') == seg_id), None)
            # A segment the catalog no longer lists (retention evicted it) has nothing to upload
            if entry is None:
                LEASES.delete(path)
                self._upload_queue.pop(0)
                continue

            # A segment already in the store (its catalog write failed last
            # time) is not uploaded again
            if entry.get('state') != 'uploaded':
                try:
                    with open(path, 'rb') as f:
                        data = f.read()
                    # One request: whole or not at all (FileStore.put_bytes)
                    await _fenced_put_bytes(self.key, self._store, self._segment_path(seg_id), data)
                except Exception as e:
                    # Leave it queued — reads still serve from the spool copy.
                    self._last_store_error = str(e)
                    self._warn(f'upload of segment {seg_id} failed (will retry): {e}')
                    return False
                # Evicted while the upload was awaited (retention on an append,
                # or a reader's delete): it was still spooled, so neither
                # scheduled a store delete, and no catalog will ever list the
                # object that just landed, nor anything else remove it. It goes
                # now; its spool copy and its queue entry go with it
                if not any(seg is entry for seg in self._control.get('segments', [])):
                    await self._delete_store_segment(seg_id)
                    LEASES.delete(path)
                    if self._upload_queue and self._upload_queue[0] == seg_id:
                        self._upload_queue.pop(0)
                    continue
                # In the store: flagged so in memory, so the next catalog
                # written (this one, or the run's final one) lists it
                entry['state'] = 'uploaded'

            # The spool copy goes only once a stored catalog lists the object;
            # until then it stays queued, and the next drain finishes it
            if not await self._write_control():
                return False
            LEASES.delete(path)
            # Only this segment leaves the queue: retention may have evicted it
            # (and dropped it from the queue) while the upload or the catalog
            # was awaited, and the head is then the NEXT segment, not uploaded
            if self._upload_queue and self._upload_queue[0] == seg_id:
                self._upload_queue.pop(0)
        return True

    def _maybe_backstop_seal(self) -> bool:
        """
        Seal a non-empty active segment older than the backstop age.

        The slow time backstop caps host-loss tail-at-risk and store lag for
        low-volume long-lived streams at <= 1 object/day; fast streams seal
        on size long before this fires.

        Returns:
            True if a seal happened.
        """
        if (
            self._active_file is not None
            and self._active_start_time is not None
            and time.time() - self._active_start_time >= CONST_LOG_BACKSTOP_SEAL_SECONDS
        ):
            self._active_file.flush()
            self._seal_active()
            return True
        return False

    async def _flush_pending(self) -> bool:
        """Drain queued uploads and persist the control file; return True when both succeed."""
        drained = await self._drain_uploads()
        published = await self._write_control()
        # A drain stopped by a catalog write that failed: the catalog, stored now,
        # lists what it uploaded; finishing the drain lets the spool copies go.
        if published and not drained:
            drained = await self._drain_uploads()
        return drained and published

    async def _worker_loop(self) -> None:
        """Background worker: backstop seal, upload drain, control flush."""
        try:
            # Whether to stop is decided under the lock only: a run ending (end_run holds the lock) has
            # already marked the writer closed before it knows whether the flush goes pending, and its
            # store writes yield (_fenced_put_bytes), so a worker that looked then would quit too early
            while True:
                await asyncio.sleep(_WORKER_INTERVAL_SECONDS)
                async with self._lock:
                    if not self._open and not self._pending_flush:
                        return
                    if self._pending_flush:
                        current = WRITERS.get(self.key)
                        if current is not self and not (current is not None and current.is_opening):
                            return
                        if (
                            self._pending_since is not None
                            and time.monotonic() - self._pending_since >= CONST_LOG_HISTORY_SECONDS
                        ):
                            return
                    if not self._maybe_backstop_seal() and self._active_file is not None:
                        self._active_file.flush()
                    flushed = await self._flush_pending()
                    if self._pending_flush and flushed:
                        self._durable = True
                        return
        except asyncio.CancelledError:
            return
        except Exception as e:
            self._warn(f'worker error: {e}')
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None
            if not self._open and self._pending_flush:
                self._pending_flush = False
                if WRITERS.get(self.key) is self:
                    WRITERS.pop(self.key, None)

    # =========================================================================
    # RUN END / CLOSE
    # =========================================================================

    async def end_run(self, outcome: str, exit_message: str = '', reason: 'str | None' = None) -> bool:
        """
        Complete the current run: end marker, chapter completion, SEAL, upload.

        The active segment is force-sealed at run end (supersedes the
        earlier seal-or-continue design): the store then holds
        the run's complete history the moment the task finishes, and the
        crash-loss window shrinks to "mid-run only". The cost — one store
        object per run even for small runs — is accepted; the continuum
        (chapters over one stream, size + age retention) is unchanged, runs
        simply no longer share a segment file.

        Args:
            outcome: 'ok' | 'error' | 'cancelled', or 'interrupted' when the
                server stopped under the run (``end_live_runs``).
            exit_message: Optional human detail for the end marker.
            reason: WHY a requested stop happened ('user' | 'ttl', or
                'shutdown' with 'interrupted'); kept on the end marker and
                the chapter so the audit stays honest — a ttl expiry
                arrives here as outcome 'ok', reason 'ttl'.

        Returns:
            True when this writer's run is durable: its tail and its final
            catalog are in the store (this call's close, or an earlier one's).
        """
        # Set once the writer is closed: from then on it is torn down (the
        # worker stopped, the registration dropped) whatever happens, a
        # cancelled upload included (end_live_runs' bound). Torn down on
        # cancel, the writer is closed and deregistered without its last
        # upload, and its stream's next open closes the chapter as interrupted
        closed = False
        finished = False
        try:
            async with self._lock:
                if not self._open:
                    if self._pending_flush:
                        closed = True
                        self._last_store_error = None
                        if await self._flush_pending():
                            self._durable = True
                            self._pending_flush = False
                        finished = True
                    return self._durable
                closed = True
                self._durable = await self._close_run(outcome, exit_message, reason)
                finished = True
                current = WRITERS.get(self.key)
                if (
                    not self._durable
                    and self._worker is not None
                    and not self._worker.done()
                    and (current is self or (current is not None and current.is_opening))
                ):
                    self._pending_flush = True
                    self._pending_since = time.monotonic()
                    self._stamp = None
                    self._raise_seq_floor = None
                    self._debug = lambda _msg: None
                    self._kf_prev_status = None
                    self._kf_open.clear()
                    self._kf_docs.clear()
                    self._kf_closed.clear()
                    self._kf_console.clear()
                    self._kf_by_pipe.clear()
                    self._kf_chapter = None
        finally:
            if closed:
                # A close that failed before it closed the writer (writing the
                # run-end raised) still closes it before it is deregistered:
                # nothing may append to a writer no registry or worker holds.
                # The spool file stays on disk
                if self._open:
                    self._open = False
                    self._close_spool_handle()
                if finished and self._pending_flush:
                    # Keep the writer registered and its worker alive to retry;
                    # signal _ended so wait_ended() callers do not block on recovery.
                    self._ended.set()
                else:
                    # Torn down without its final catalog stored: the next open in this
                    # process adopts the catalog kept here while its sealed spool file exists
                    if not self._durable and self._closed_sealed_seg_id is not None:
                        _UNPERSISTED_CONTROLS[self.key] = (
                            copy.deepcopy(self._control),
                            self._closed_sealed_seg_id,
                            self._spool_root,
                        )
                    await self._tear_down()
        return self._durable

    async def _close_run(self, outcome: str, exit_message: str, reason: 'str | None') -> bool:
        """
        Write the run-end, close the writer, seal and upload (``end_run``, under the stream's lock).

        Args:
            outcome: See ``end_run``.
            exit_message: See ``end_run``.
            reason: See ``end_run``.

        Returns:
            True when the tail and the final catalog are both in the store.
        """
        # Above everything this continuum was OFFERED (a status it sampled
        # away was still sent under its seq), not only what it recorded
        self._raise_seq_floor(self.last_offered_seq + 1)
        # Close any traces still open when the run ends (e.g. task-engine crash
        # or mid-flight termination) so replay tools and trace viewers see them
        # terminated with the run's outcome instead of forever in flight.
        if self._kf_docs:
            err_msg = exit_message or (f'run {outcome} ({reason})' if reason else f'run ended ({outcome})')
            escaped_err = escape(err_msg)
            escaped_project = escape(self._project_id)
            escaped_source = escape(self._source)
            for pid, info in list(self._kf_docs.items()):
                end_body: Dict[str, Any] = {
                    'id': pid,
                    'op': 'end',
                    'pipes': list(info.get('pipes') or ([info['doc']] if info.get('doc') is not None else [])),
                    'component': info.get('doc'),
                    'trace': {'result': 'error', 'error': escaped_err},
                    'project_id': escaped_project,
                    'source': escaped_source,
                }
                for key in ('traceId', 'controlId', 'userId', 'runKind', 'audience', 'version', 'pinned', 'rung'):
                    if key in info:
                        end_body[key] = info[key]
                self._append_event(
                    self._stamp({'type': 'event', 'event': 'apaevt_flow', 'body': end_body, SEAL_STAMP: SEAL_VERSION})
                )
        end = self._stamp(
            _lifecycle_event('run-end', outcome=outcome, detail=exit_message, **({'reason': reason} if reason else {}))
        )
        self._append_event(end)

        # Complete the newest open chapter.
        for chapter in reversed(self._control.get('chapters', [])):
            if chapter.get('endTime') is None:
                chapter['endTime'] = end['body']['eventTime']
                chapter['outcome'] = outcome
                if reason:
                    chapter['reason'] = reason
                break

        self._control['completed'] = True
        self._open = False

        # Seal (closes the handle, records the 'spooled' control entry,
        # queues the upload) and push it to the store NOW — the reader
        # serves the finished run from durable segments, no active tail.
        self._last_store_error = None
        self._seal_active()
        segments = self._control.get('segments', [])
        if segments:
            self._closed_sealed_seg_id = int(segments[-1]['id'])
        return await self._flush_pending()

    def _close_spool_handle(self) -> None:
        """Close the active spool file's handle, leaving the file on disk."""
        active = self._active_file
        if active is not None:
            try:
                active.close()
            except OSError:
                pass
            self._active_file = None

    async def _tear_down(self) -> None:
        """Stop the closed writer's worker and drop its registration (``end_run``, after the lock)."""
        self._pending_flush = False
        if self._worker:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

        # Deregister as the stream's live writer, and only when it is still
        # this writer: a replacement that registered meanwhile keeps its entry
        key = writer_key(self._scope_id, self._stream)
        if WRITERS.get(key) is self:
            WRITERS.pop(key, None)
        self._ended.set()

    # =========================================================================
    # CONTROL FILE
    # =========================================================================

    def _sync_active_descriptor(self, control: Optional[Dict[str, Any]] = None) -> None:
        """Keep ``control['active']`` (``self._control`` by default) in sync with the open active segment."""
        target = self._control if control is None else control
        if self._active_path is not None:
            target['active'] = {
                'id': int(target.get('nextSegmentId', 0)),
                'startTime': self._active_start_time,
                'endTime': target.get('endTime'),
                'chapterStart': self._active_has_chapter_start,
                'seq': self._active_start_seq,
            }
        else:
            target.pop('active', None)

    async def _write_control(self, control: Optional[Dict[str, Any]] = None) -> bool:
        """
        Persist the control file to the store (single-writer, whole-object).

        Returns:
            True when the store holds it; a failure is reported to the debug channel and is False.
        """
        # Keep the ACTIVE (unsealed) segment visible to readers while a run
        # is executing: the reader includes this descriptor as a virtual
        # segment so the live tail is readable the moment it is written.
        # Runs force-seal at end_run, so after a run finishes there is no
        # active descriptor — only mid-run state lives here, and only that
        # mid-run tail dies with the container (accepted crash-loss window).
        target = self._control if control is None else control
        self._sync_active_descriptor(target)

        try:
            # One request: cancelled (a bounded stop), it leaves the stored control as it was
            await _fenced_put_bytes(
                self.key,
                self._store,
                self._control_path(),
                dumps_json(target, separators=(',', ':'), default=str).encode('utf-8'),
            )
            _UNPERSISTED_CONTROLS.pop(self.key, None)
            if self._cleanup_spool_after_catalog:
                for spool_file in self._cleanup_spool_after_catalog:
                    LEASES.delete(spool_file)
                self._cleanup_spool_after_catalog.clear()
            return True
        except Exception as e:
            self._last_store_error = str(e)
            self._warn(f'control write failed: {e}')
            return False


# =============================================================================
# DECODED SEGMENT READ CACHE — O(log M + page) paging, off-loop decoding
# =============================================================================

# Bounded LRU cache of decoded segment indexes so paged RunLogReader.read()
# parses each segment once (and incrementally for active spool segments)
# instead of re-reading and re-parsing from line 0 on every page (R14-C07-05-b1).
CONST_LOG_READ_CACHE_MAX_BYTES = 64 * 1024 * 1024  # 64 MiB (~4 full 16 MiB segments)
CONST_LOG_READ_CACHE_MAX_ENTRIES = 16
CONST_LOG_READ_MAX_CONCURRENT_LOADS = 4
# Pages larger than this many matched events deserialize JSON in a worker thread
# so even a 2,000-event page never stalls the server's asyncio event loop.
_INLINE_JSON_LOADS_LIMIT = 64


@dataclass(frozen=True)
class _DecodedSegment:
    """Immutable snapshot of one decoded segment for lock-free concurrent reads."""

    source_kind: str  # 'spool' | 'store'
    spool_identity: Optional[Tuple[int, int]]  # (st_dev, st_ino) for spool files
    byte_offset: int  # bytes parsed so far (EOF for sealed/store; last '\n' for active)
    sealed: bool
    seqs: Tuple[int, ...]
    times: Tuple[float, ...]
    event_names: Tuple[Optional[str], ...]
    line_lens: Tuple[int, ...]
    payloads: Tuple[str, ...]
    is_sorted_seq: bool
    is_sorted_time: bool
    present_types: FrozenSet[str]
    approx_bytes: int
    # Saved SegmentDecoder state ONLY for unsealed active segments so incremental
    # tail reads can resume delta decoding without re-parsing the prefix.
    decoder_state: Optional[Tuple[Optional[Dict[str, Any]], Dict[Any, List[tuple]]]] = None
    # Torn or undecodable lines skipped while decoding (reported as the page's corruptLines).
    corrupt_lines: int = 0
    # An unsealed segment's unterminated last line does not parse (cut mid-write); not carried forward.
    tail_corrupt: bool = False


class _SegmentReadCache:
    """
    Bounded thread-safe LRU cache for decoded segments.

    Uses a reentrant lock (``threading.RLock``) ONLY around O(1) ``OrderedDict``
    operations (never held across disk I/O, store reads, or JSON parsing) and
    never relies on ``weakref.finalize`` (avoiding GC-inside-lock deadlocks).
    """

    def __init__(
        self,
        max_bytes: int = CONST_LOG_READ_CACHE_MAX_BYTES,
        max_entries: int = CONST_LOG_READ_CACHE_MAX_ENTRIES,
    ) -> None:
        self._lock = threading.RLock()
        self._entries: 'OrderedDict[Tuple[Any, ...], _DecodedSegment]' = OrderedDict()
        self._total_bytes: int = 0
        self._generation: int = 0
        self._max_bytes = max_bytes
        self._max_entries = max_entries

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def get(self, key: Tuple[Any, ...]) -> Optional[_DecodedSegment]:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def put(
        self,
        key: Tuple[Any, ...],
        entry: _DecodedSegment,
        *,
        expected_generation: Optional[int] = None,
    ) -> None:
        with self._lock:
            if expected_generation is not None and self._generation != expected_generation:
                return
            old = self._entries.pop(key, None)
            if old is not None:
                self._total_bytes -= old.approx_bytes
            if entry.approx_bytes > self._max_bytes:
                return
            self._entries[key] = entry
            self._total_bytes += entry.approx_bytes
            while self._entries and (len(self._entries) > self._max_entries or self._total_bytes > self._max_bytes):
                _evicted_key, evicted = self._entries.popitem(last=False)
                self._total_bytes -= evicted.approx_bytes

    def invalidate_stream(self, scope_id: str, stream: str) -> None:
        with self._lock:
            self._generation += 1
            to_drop = [k for k in self._entries if len(k) >= 4 and k[2] == scope_id and k[3] == stream]
            for k in to_drop:
                removed = self._entries.pop(k, None)
                if removed is not None:
                    self._total_bytes -= removed.approx_bytes

    def invalidate_segment(self, scope_id: str, stream: str, seg_id: int) -> None:
        with self._lock:
            self._generation += 1
            to_drop = [
                k for k in self._entries if len(k) >= 5 and k[2] == scope_id and k[3] == stream and k[4] == seg_id
            ]
            for k in to_drop:
                removed = self._entries.pop(k, None)
                if removed is not None:
                    self._total_bytes -= removed.approx_bytes

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._entries.clear()
            self._total_bytes = 0


_READ_CACHE = _SegmentReadCache()

# Per-event-loop bounded concurrency semaphore for cold segment loads.
# WeakKeyDictionary automatically drops entries when a loop is garbage-collected
# without needing weakref.finalize callbacks.
_READ_SEMAPHORES: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]' = (
    weakref.WeakKeyDictionary()
)

# Per-(loop, cache_key) single-flight load locks with explicit refcount cleanup
# on the event loop so concurrent misses on the same cold segment parse once
# and cancelled waiters never leak lock entries.
_SEGMENT_LOAD_LOCKS: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[Tuple[Any, ...], List[Any]]]' = (
    weakref.WeakKeyDictionary()
)


def _read_load_semaphore() -> asyncio.Semaphore:
    """Return the running event loop's cold-segment parse concurrency semaphore."""
    loop = asyncio.get_running_loop()
    sem = _READ_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(CONST_LOG_READ_MAX_CONCURRENT_LOADS)
        _READ_SEMAPHORES[loop] = sem
    return sem


_BACKEND_TOKEN_LOCK = threading.Lock()
_BACKEND_TOKENS: 'weakref.WeakKeyDictionary[Any, Tuple[str, int]]' = weakref.WeakKeyDictionary()
_BACKEND_TOKEN_SEQ = 0


def _store_cache_token(store: Any) -> Any:
    """Stable identifier for a FileStore's backing store so distinct stores never alias."""
    global _BACKEND_TOKEN_SEQ
    backend = getattr(store, '_store', store)
    root_path = getattr(backend, '_root_path', None)
    if isinstance(root_path, (str, bytes, os.PathLike)):
        return ('fs', os.fspath(root_path))
    bucket = getattr(backend, '_bucket', None)
    if isinstance(bucket, str):
        return ('s3', bucket, str(getattr(backend, '_prefix', '') or ''))
    container = getattr(backend, '_container', None)
    if isinstance(container, str):
        return ('azure', container, str(getattr(backend, '_prefix', '') or ''))
    with _BACKEND_TOKEN_LOCK:
        try:
            tok = _BACKEND_TOKENS.get(backend)
            if tok is None:
                _BACKEND_TOKEN_SEQ += 1
                tok = ('mem', _BACKEND_TOKEN_SEQ)
                _BACKEND_TOKENS[backend] = tok
            return tok
        except TypeError:
            _BACKEND_TOKEN_SEQ += 1
            return ('anon', _BACKEND_TOKEN_SEQ)


def _parse_segment_bytes(
    raw_bytes: bytes,
    *,
    prev: Optional[_DecodedSegment],
    source_kind: str,
    spool_identity: Optional[Tuple[int, int]],
    byte_offset_base: int,
    sealed: bool,
    label: str = 'Run-log segment',
) -> _DecodedSegment:
    """
    Decode raw segment JSONL bytes into an immutable ``_DecodedSegment`` snapshot.

    Runs in a worker thread (never on the event loop). When ``prev`` is supplied
    for an append-only active spool file, only newly appended bytes past
    ``byte_offset_base`` are decoded and appended to a fresh snapshot, leaving
    ``prev`` completely untouched for any concurrent reader.
    """
    tail_corrupt = False
    if not sealed:
        last_nl = raw_bytes.rfind(b'\n')
        # The unterminated tail is decoded once it is complete; one that does not parse is a gap for now
        tail_corrupt = _tail_is_corrupt(raw_bytes[last_nl + 1 :], label)
        if last_nl < 0:
            if prev is not None:
                return dataclass_replace(prev, tail_corrupt=tail_corrupt) if tail_corrupt else prev
            return _DecodedSegment(
                source_kind=source_kind,
                spool_identity=spool_identity,
                byte_offset=byte_offset_base,
                sealed=False,
                seqs=(),
                times=(),
                event_names=(),
                line_lens=(),
                payloads=(),
                is_sorted_seq=True,
                is_sorted_time=True,
                present_types=frozenset(),
                approx_bytes=0,
                decoder_state=(None, {}),
                tail_corrupt=tail_corrupt,
            )
        complete = raw_bytes[: last_nl + 1]
    else:
        complete = raw_bytes
    new_byte_offset = byte_offset_base + len(complete)

    decoder = SegmentDecoder()
    if prev is not None:
        seqs = list(prev.seqs)
        times = list(prev.times)
        event_names = list(prev.event_names)
        line_lens = list(prev.line_lens)
        payloads = list(prev.payloads)
        is_sorted_seq = prev.is_sorted_seq
        is_sorted_time = prev.is_sorted_time
        present = set(prev.present_types)
        approx_bytes = prev.approx_bytes
        corrupt_lines = prev.corrupt_lines
        if prev.decoder_state is not None:
            prev_status, prev_open = prev.decoder_state
            decoder._prev_status = copy.deepcopy(prev_status) if prev_status is not None else None
            decoder._open = {k: list(v) for k, v in prev_open.items()}
    else:
        seqs = []
        times = []
        event_names = []
        line_lens = []
        payloads = []
        is_sorted_seq = True
        is_sorted_time = True
        present = set()
        approx_bytes = 0
        corrupt_lines = 0

    # Split strictly on '\n' (matching rfind(b'\n') above) so unescaped Unicode
    # line separators (U+2028/U+2029/U+0085) inside UTF-8 strings never split a line.
    text = complete.decode('utf-8', errors='replace')
    pos = 0
    text_len = len(text)
    while pos < text_len:
        nl = text.find('\n', pos)
        if nl < 0:
            raw_line = text[pos:]
            pos = text_len
        else:
            raw_line = text[pos : nl + 1]
            pos = nl + 1
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            msg = json.loads(stripped)
        except json.JSONDecodeError as exc:
            corrupt_lines += 1
            warning(f'{label} contains a corrupt line: {exc}')
            continue
        if not isinstance(msg, dict):
            corrupt_lines += 1
            warning(f'{label} contains a non-object JSON line: {type(msg).__name__}')
            continue

        # Keyframe preambles are container metadata, not events.
        if msg.get('type') == 'keyframe':
            decoder.seed(msg)
            continue

        orig_msg = msg
        msg = decoder.decode(msg)
        delta_expanded = msg is not orig_msg

        # Continuum stamps: canonicalized into body (matches original contract).
        mbody = msg.get('body')
        body_changed = False
        if not isinstance(mbody, dict):
            mbody = {}
            msg['body'] = mbody
            body_changed = True
        if 'logSeq' not in mbody and isinstance(msg.get('seq'), int):
            mbody['logSeq'] = msg['seq']
            body_changed = True
        if 'eventTime' not in mbody and isinstance(msg.get('eventTime'), (int, float)):
            mbody['eventTime'] = msg['eventTime']
            body_changed = True

        seq = int(mbody.get('logSeq') or 0)
        etime = float(mbody.get('eventTime') or 0)
        evt_name = msg.get('event')

        if seqs and seq < seqs[-1]:
            is_sorted_seq = False
        if times and etime < times[-1]:
            is_sorted_time = False

        payload = json.dumps(msg, separators=(',', ':')) if (delta_expanded or body_changed) else stripped
        seqs.append(seq)
        times.append(etime)
        event_names.append(evt_name)
        # Page budgets count UTF-8 bytes, as the segment stores them
        line_lens.append(len(raw_line) if raw_line.isascii() else len(raw_line.encode('utf-8')))
        payloads.append(payload)
        approx_bytes += len(payload)
        if evt_name is not None:
            present.add(evt_name)

    decoder_state = (
        None
        if sealed
        else (
            copy.deepcopy(decoder._prev_status) if decoder._prev_status is not None else None,
            {k: list(v) for k, v in decoder._open.items()},
        )
    )
    return _DecodedSegment(
        source_kind=source_kind,
        spool_identity=spool_identity,
        byte_offset=new_byte_offset,
        sealed=sealed,
        seqs=tuple(seqs),
        times=tuple(times),
        event_names=tuple(event_names),
        line_lens=tuple(line_lens),
        payloads=tuple(payloads),
        is_sorted_seq=is_sorted_seq,
        is_sorted_time=is_sorted_time,
        present_types=frozenset(present),
        approx_bytes=approx_bytes,
        decoder_state=decoder_state,
        corrupt_lines=corrupt_lines,
        tail_corrupt=tail_corrupt,
    )


def _tail_is_corrupt(fragment: bytes, label: str) -> bool:
    """Whether an unsealed segment's unterminated last line is torn (warns when it is)."""
    stripped = fragment.strip()
    if not stripped:
        return False
    try:
        if isinstance(json.loads(stripped.decode('utf-8', errors='replace')), dict):
            return False
    except json.JSONDecodeError:
        pass
    warning(f'{label} contains a corrupt line: unterminated last line does not parse')
    return True


def _read_and_parse_spool_sync(
    local_path: str,
    prev: Optional[_DecodedSegment],
    sealed: bool,
    label: str = 'Run-log segment',
) -> Tuple[Optional[_DecodedSegment], bool]:
    """
    Lease-guarded spool read + incremental parse executed on a worker thread.

    ``LEASES.acquire`` / ``LEASES.release`` runs inside this worker thread's own
    ``try/finally`` so cancelling the awaiting asyncio task can never release a
    lease while the file handle is open or leak a lease.

    Returns:
        ``(decoded_or_none, found_on_spool)``: when ``found_on_spool`` is False,
        the caller falls back to reading from the backing store.

    Raises:
        OSError: When the spool file exists but cannot be read (other than vanishing mid-read).
    """
    if not os.path.exists(local_path):
        return None, False
    LEASES.acquire(local_path)
    try:
        try:
            with open(local_path, 'rb') as f:
                st = os.fstat(f.fileno())
                identity = (st.st_dev, st.st_ino)
                size = st.st_size
                if (
                    prev is not None
                    and prev.source_kind == 'spool'
                    and prev.spool_identity == identity
                    and size >= prev.byte_offset
                    and (prev.decoder_state is not None or size == prev.byte_offset)
                ):
                    if size == prev.byte_offset:
                        if sealed and not prev.sealed:
                            return (
                                _DecodedSegment(
                                    source_kind=prev.source_kind,
                                    spool_identity=prev.spool_identity,
                                    byte_offset=prev.byte_offset,
                                    sealed=True,
                                    seqs=prev.seqs,
                                    times=prev.times,
                                    event_names=prev.event_names,
                                    line_lens=prev.line_lens,
                                    payloads=prev.payloads,
                                    is_sorted_seq=prev.is_sorted_seq,
                                    is_sorted_time=prev.is_sorted_time,
                                    present_types=prev.present_types,
                                    approx_bytes=prev.approx_bytes,
                                    decoder_state=None,
                                    corrupt_lines=prev.corrupt_lines,
                                ),
                                True,
                            )
                        return prev, True
                    f.seek(prev.byte_offset)
                    tail = f.read()
                    return (
                        _parse_segment_bytes(
                            tail,
                            prev=prev,
                            source_kind='spool',
                            spool_identity=identity,
                            byte_offset_base=prev.byte_offset,
                            sealed=sealed,
                            label=label,
                        ),
                        True,
                    )
                raw = f.read()
                return (
                    _parse_segment_bytes(
                        raw,
                        prev=None,
                        source_kind='spool',
                        spool_identity=identity,
                        byte_offset_base=0,
                        sealed=sealed,
                        label=label,
                    ),
                    True,
                )
        except FileNotFoundError:
            return None, False  # raced with delete after upload; fall through to store
    finally:
        LEASES.release(local_path)


def _decode_page_payloads(payloads: Tuple[str, ...], indices: List[int]) -> List[Dict[str, Any]]:
    """Deserialize only the matched page's JSON payloads into fresh unaliased dicts."""
    return [json.loads(payloads[i]) for i in indices]


# =============================================================================
# RUN LOG READER — rrext_log's one code path over the continuum
# =============================================================================


class RunLogReader:
    """
    Ranged reader over one stream's continuum (chapters / read / delete).

    Serves EaaS-side reads for `rrext_log`: routes seq/time ranges to
    segments via the control file, then resolves each segment from the SPOOL
    (lease-guarded, preferred when present) or the STORE by its ledger
    state. v1 composes sealed/spooled segments only — the live in-memory
    tail joins in L5. Works equally for completed streams (no writer) and
    live ones (sealed history readable while the run continues).
    """

    def __init__(
        self,
        store: 'FileStore',
        owner: str,
        project_id: str,
        source: str,
        run_kind: str,
        *,
        version: Optional[int] = None,
        spool_root: Optional[str] = None,
    ) -> None:
        """
        Bind the reader to a stream identity.

        Args:
            store: An internal-identity FileStore — store paths are the
                owner's id root plus '.logs/…' (``scope_paths``); the command
                layer verifies the caller may read the owner's logs first.
            owner: The run's OWNER (``=user/<uid>``, ``=team/<tid>`` or
                ``=org/<oid>``), as the task row carried it.
            project_id: Pipeline project id.
            source: Source component id.
            run_kind: 'dev' or 'deploy'.
            version: The pinned version of a pinned run's stream, or None.
            spool_root: The folder to read spool files in, used as it is
                (tests); defaults to this server process's own
                (``process_spool_dir``), where its writers spool.
        """
        self._store = store
        self._owner = owner
        self._project_id = project_id
        self._source = source
        self._run_kind = run_kind
        self._version = version
        # Same single scope helper as the writer — they cannot diverge.
        self._scope_prefix, self._scope_id = scope_paths(owner)
        self._stream = stream_name(project_id, source, run_kind, version)
        self._spool_root = spool_root or process_spool_dir()
        # How its files are named ('' = plainly): looked up with the catalog (find_log)
        self._store_tag = ''
        self._spool_tag = ''

    def _spool_path(self, seg_id: int) -> str:
        """Flat spool file for one of this stream's segments (scope-qualified)."""
        return spool_path(self._spool_root, self._scope_id, self._stream, seg_id, self._spool_tag)

    def _control_path(self) -> str:
        """Store path of this stream's control file (scope prefix applied)."""
        return self._scope_prefix + control_store_path(
            self._project_id, self._source, self._run_kind, self._version, self._store_tag
        )

    def _segment_path(self, seg_id: int) -> str:
        """Store path of one sealed segment (scope prefix applied)."""
        return self._scope_prefix + segment_store_path(
            self._project_id, self._source, self._run_kind, seg_id, self._version, self._store_tag
        )

    # -------------------------------------------------------------------------
    # CONTROL ACCESS
    # -------------------------------------------------------------------------

    async def _load_control(self) -> Dict[str, Any]:
        """
        Load the stream's control state.

        Prefers the LIVE writer's in-memory control when one is registered
        (fresher than the store copy by up to a seal interval); falls back
        to the store copy for completed / other-run streams.

        Raises:
            FileNotFoundError: If the stream has no control (never logged).
        """
        writer = WRITERS.get(writer_key(self._scope_id, self._stream))
        if writer is not None and (writer.is_live or writer.has_pending_flush):
            self._store_tag, self._spool_tag = writer._store_tag, writer._spool_tag
            return writer._control
        # No live writer (or one still opening, whose catalog is not loaded
        # yet): the persisted copy is the stream's history
        self._store_tag, self._spool_tag, raw = await find_log(
            self._store, self._owner, self._project_id, self._source, self._run_kind, self._version, self._spool_root
        )
        if raw is None:
            # Only a missing control means never logged; a failed read propagates.
            raise FileNotFoundError(f'No run log for stream {self._stream}')
        return json.loads(raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else raw)

    async def pinned_versions(self) -> List[int]:
        """
        The pinned versions (C.36) whose stream of this source and run kind was logged in this scope, ascending.

        A pinned run's continuum sits beside the published version's, its
        control file named with the version's segment (``control_store_path``);
        this lists that directory by name, without reading any file. On a disk
        that ignores case a version listed here can be another stream's
        (``find_log``): its own reader then finds no log.

        Returns:
            The versions; empty when none was logged (or nothing was).
        """
        # Step 1: the directory, and the two names a control file of this source and run kind can start with
        identity = (self._project_id, self._source, self._run_kind)
        tagged = control_store_path(*identity, tag=log_tag(self._scope_id, self._project_id, self._source))
        directory = self._scope_prefix + posixpath.dirname(tagged)
        bases = (posixpath.basename(path)[: -len('.json')] for path in (control_store_path(*identity), tagged))
        pinned = re.compile(f'(?:{"|".join(map(re.escape, bases))})' + r'\.v(\d{6})\.json')

        # Step 2: the names that are a pinned version's control file
        try:
            listing = await self._store.list_dir(directory, with_info=False)
        except StorageNotFoundError:
            return []
        matches = (pinned.fullmatch(entry['name']) for entry in listing['entries'] if entry['type'] == 'file')
        return sorted({int(match.group(1)) for match in matches if match})

    async def chapters(self) -> Dict[str, Any]:
        """
        Return the stream's chapters (tracks) + activity-bar metadata.

        Returns:
            Dict with 'chapters' (beginTime/beginSeq/endTime/outcome each),
            'segments' (startTime/endTime/chapterStart only — the activity
            spans), 'startTime', 'endTime', 'horizonSeq', 'completed'.
        """
        key = writer_key(self._scope_id, self._stream)
        writer = WRITERS.get(key)
        if writer is not None and not writer.is_opening and writer._control:
            control = writer._control
        else:
            async with stream_lock(key):
                writer = WRITERS.get(key)
                if writer is not None and not writer.is_opening and writer._control:
                    control = writer._control
                else:
                    control = await self._load_control()
        spans = [
            {
                # id + seq make the spans directly addressable by the raw
                # segment fetch (the DVR session's cache key + routing).
                'id': seg.get('id'),
                'seq': seg.get('seq'),
                'startTime': seg.get('startTime'),
                'endTime': seg.get('endTime'),
                'chapterStart': seg.get('chapterStart', False),
            }
            for seg in self._routable_segments(control)
        ]
        chapters = control.get('chapters', [])
        completed = control.get('completed', True)
        if writer is None:
            stream_last = control.get('endTime')
            chapters = [
                (
                    {
                        **ch,
                        'endTime': max(
                            float(stream_last) if stream_last is not None else float(ch.get('beginTime') or 0),
                            float(ch.get('beginTime') or 0),
                        ),
                        'outcome': 'interrupted',
                    }
                    if ch.get('endTime') is None
                    else ch
                )
                for ch in chapters
            ]
            completed = True
        return {
            'chapters': chapters,
            'segments': spans,
            'startTime': control.get('startTime'),
            'endTime': control.get('endTime'),
            'horizonSeq': control.get('horizonSeq', 0),
            'completed': completed,
        }

    @staticmethod
    def _routable_segments(control: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Sealed segments plus the ACTIVE descriptor as a virtual segment.

        Seal-or-continue keeps a completed run's tail in the unsealed active
        file; including it here makes the tail readable the moment it is
        written (its endTime rides the stream's endTime).
        """
        segments = list(control.get('segments', []))
        active = control.get('active')
        if active is not None:
            segments.append(
                {
                    'startTime': active.get('startTime'),
                    'endTime': control.get('endTime'),
                    'chapterStart': active.get('chapterStart', False),
                    'seq': active.get('seq'),
                    'id': active.get('id'),
                    'state': 'spooled',
                }
            )
        return segments

    @classmethod
    def _lists(cls, control: Dict[str, Any], seg_id: int) -> bool:
        """Whether the catalog lists the segment, sealed or active."""
        return any(int(seg['id']) == seg_id for seg in cls._routable_segments(control))

    # -------------------------------------------------------------------------
    # RANGED READ
    # -------------------------------------------------------------------------

    async def read_unsealed(self, org_id: str, **query: Any) -> Dict[str, Any]:
        """
        :meth:`read`, each sealed record's tokens opened: for replay and the swarm work, inside the server only.

        Never served to a client, and no command calls it (a static test holds that): a client reads through
        ``rrext_log``, which serves every token as ``***``. Each token opens under ``org_id``'s run-log key of its
        generation (``run_log_seal.KEYS``), bound to this continuum. A record written before sealing existed is
        returned as stored. A token that does not open reads ``***`` and the page says so, once: under a key
        generation the org no longer has (deleted, or lost with its store), or under one it has, but not this
        record's (tampered, or copied from another stream). Never raises for a token.

        Args:
            org_id: The org the continuum's runs resolve under (its run-begin's ``orgId``).
            **query: As :meth:`read`.

        Returns:
            :meth:`read`'s page, its events' values whole where they opened, with ``unopened``
            (``{generations, message}``) when any did not.
        """
        from .run_log_seal import KEYS, _walk, associated_data, open_text, open_token, token_parts

        page = await self.read(**query)
        aad = associated_data(org_id, writer_key(self._scope_id, self._stream))
        missing: List[int] = []
        refused: List[int] = []

        def unseal(events: List[Any]) -> List[Any]:
            keys: Dict[int, Optional[bytes]] = {}

            def opener(match: Any) -> Optional[str]:
                generation = token_parts(match)[0]
                if generation not in keys:
                    keys[generation] = KEYS.key(org_id, generation)
                key = keys[generation]
                if key is None:
                    missing.append(generation)
                    return None
                opened = open_token(match, key, aad)
                if opened is None:
                    refused.append(generation)
                return opened

            return [
                _walk(event, lambda text: open_text(text, opener, [])) if is_sealed_record(event) else event
                for event in events
            ]

        # The keyring may block on a database or a file: off the loop
        page['events'] = await asyncio.to_thread(unseal, list(page.get('events') or []))
        if missing or refused:
            parts = []
            if missing:
                names = ', '.join(f'g{generation}' for generation in sorted(set(missing)))
                parts.append(f'values sealed under log key {names}, which no longer exists, cannot be opened')
            if refused:
                names = ', '.join(f'g{generation}' for generation in sorted(set(refused)))
                parts.append(f"values that do not open under log key {names} (not this record's) were not opened")
            message = '; '.join(parts) + '; they read as ***'
            page['unopened'] = {'generations': sorted(set(missing) | set(refused)), 'message': message}
            self._debug_unopened(message)
        return page

    def _debug_unopened(self, message: str) -> None:
        """Say once per reader that some sealed values did not open (replay's sentence, in the server's log too)."""
        if not getattr(self, '_said_unopened', False):
            self._said_unopened = True
            from rocketlib import warning

            warning(f'Run-log replay of {self._stream}: {message}')

    async def read(
        self,
        *,
        from_seq: Optional[int] = None,
        to_seq: Optional[int] = None,
        from_time: Optional[float] = None,
        to_time: Optional[float] = None,
        to_segment: Optional[int] = None,
        cursor: Optional[int] = None,
        max_events: int = CONST_LOG_READ_MAX_EVENTS,
        max_bytes: int = CONST_LOG_READ_MAX_BYTES,
        types: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Read a seq/time range of events from the continuum, paged.

        Query forms (matching the plan): seq range, time range, time-to-now
        (omit the upper bound), time-to-segment. ``cursor`` (a seq) continues
        a previous page and overrides ``from_seq``/``from_time``.

        Args:
            from_seq / to_seq: Inclusive seq bounds.
            from_time / to_time: Inclusive eventTime bounds (epoch seconds).
            to_segment: Read up to and including this segment id.
            cursor: Continuation seq from a previous page's 'nextSeq'.
            max_events / max_bytes: Page limits (clamped to 1..server defaults;
                a page always emits at least one matching event so paging
                advances even if that event exceeds ``max_bytes``, matching
                ``segment_raw``).
            types: Optional event-type filter (server-side, saves bandwidth).

        Returns:
            Dict with 'events' (list), optional 'nextSeq' (continuation),
            optional 'truncatedAtSeq' (the request reached below the
            retention horizon — the first available seq), and optional
            'corruptLines' (count of skipped torn/corrupt NDJSON lines).
        """
        control = await self._load_control()
        segments: List[Dict[str, Any]] = self._routable_segments(control)

        # Clamp page limits: callers may lower (down to 1), never raise.
        max_events = max(1, min(int(max_events or CONST_LOG_READ_MAX_EVENTS), CONST_LOG_READ_MAX_EVENTS))
        max_bytes = max(1, min(int(max_bytes or CONST_LOG_READ_MAX_BYTES), CONST_LOG_READ_MAX_BYTES))

        # Effective lower bound: the cursor wins.
        if cursor is not None:
            from_seq = int(cursor)
            from_time = None

        # Horizon honesty: a request reaching below the retained window is
        # answered from the first available seq, flagged for the timeline.
        truncated_at: Optional[int] = None
        horizon_seq = int(control.get('horizonSeq', 0))
        if horizon_seq and from_seq is not None and from_seq < horizon_seq:
            truncated_at = horizon_seq
        first_time = segments[0].get('startTime') if segments else None
        if first_time is not None and from_time is not None and from_time < first_time:
            truncated_at = truncated_at or int(segments[0].get('seq') or 0)

        # Route: keep segments that can intersect the requested range.
        wanted: List[Dict[str, Any]] = []
        for seg in segments:
            if to_segment is not None and int(seg['id']) > int(to_segment):
                continue
            if (
                from_seq is not None
                and (seg.get('endTime') is not None)
                and self._seg_last_seq(seg, segments) < from_seq
            ):
                continue
            if to_seq is not None and int(seg.get('seq') or 0) > to_seq:
                continue
            if from_time is not None and (seg.get('endTime') or 0) < from_time:
                continue
            if to_time is not None and (seg.get('startTime') or 0) > to_time:
                continue
            wanted.append(seg)

        events: List[Dict[str, Any]] = []
        used_bytes = 0
        next_seq: Optional[int] = None
        corrupt_lines = 0

        def _page(next_seq: Optional[int] = None) -> Dict[str, Any]:
            result: Dict[str, Any] = {'events': events}
            if next_seq is not None:
                result['nextSeq'] = next_seq
            if truncated_at:
                result['truncatedAtSeq'] = truncated_at
            if corrupt_lines:
                result['corruptLines'] = corrupt_lines
            return result

        active = control.get('active')
        active_id = int(active['id']) if isinstance(active, dict) and active.get('id') is not None else None
        types_set = set(types) if types else None

        for seg in wanted:
            seg_id = int(seg['id'])
            is_active = active_id is not None and seg_id == active_id
            decoded = await self._load_decoded_segment(
                seg, sealed=not is_active, uploaded=seg.get('state') == 'uploaded'
            )
            corrupt_lines += decoded.corrupt_lines + (1 if decoded.tail_corrupt else 0)
            if not decoded.seqs:
                continue

            # O(1) skip when the segment contains none of the requested event types.
            if types_set is not None and types_set.isdisjoint(decoded.present_types):
                if to_seq is not None and decoded.seqs[-1] > to_seq:
                    break
                if to_time is not None and decoded.times[-1] > to_time:
                    break
                continue

            # O(log M) binary search to the lower bound when monotonic.
            idx = 0
            n = len(decoded.seqs)
            if from_seq is not None and decoded.is_sorted_seq:
                idx = bisect.bisect_left(decoded.seqs, from_seq)
            if from_time is not None and decoded.is_sorted_time:
                time_idx = bisect.bisect_left(decoded.times, from_time)
                if time_idx > idx and (
                    to_seq is None or (decoded.is_sorted_seq and decoded.seqs[time_idx - 1] <= to_seq)
                ):
                    idx = time_idx

            matched_indices: List[int] = []
            hit_upper_bound = False
            hit_page_limit = False

            seqs = decoded.seqs
            times = decoded.times
            event_names = decoded.event_names
            line_lens = decoded.line_lens

            for i in range(idx, n):
                seq = seqs[i]
                etime = times[i]

                if from_seq is not None and seq < from_seq:
                    continue
                if to_seq is not None and seq > to_seq:
                    hit_upper_bound = True
                    break
                if from_time is not None and etime < from_time:
                    continue
                if to_time is not None and etime > to_time:
                    hit_upper_bound = True
                    break
                if types_set is not None and event_names[i] not in types_set:
                    continue

                # Page limits: report the continuation point and stop.
                # Always emit at least one event so a single event larger than
                # max_bytes still advances paging (matching segment_raw).
                line_len = line_lens[i]
                if (events or matched_indices) and (
                    len(events) + len(matched_indices) >= max_events or used_bytes + line_len > max_bytes
                ):
                    next_seq = seq
                    hit_page_limit = True
                    break

                matched_indices.append(i)
                used_bytes += line_len

            if matched_indices:
                if len(matched_indices) > _INLINE_JSON_LOADS_LIMIT:
                    page_events = await asyncio.to_thread(_decode_page_payloads, decoded.payloads, matched_indices)
                else:
                    page_events = _decode_page_payloads(decoded.payloads, matched_indices)
                events.extend(page_events)

            if hit_page_limit:
                return _page(next_seq=next_seq)
            if hit_upper_bound:
                break

        return _page()

    def _segment_cache_key(self, seg: Dict[str, Any]) -> Tuple[Any, ...]:
        """Cache key scoped to spool root, backing store, stream, segment id, and starting seq."""
        return (
            self._spool_root,
            _store_cache_token(self._store),
            self._scope_id,
            self._stream,
            int(seg['id']),
            int(seg.get('seq') or 0),
        )

    async def _load_decoded_segment(
        self, seg: Dict[str, Any], *, sealed: bool, uploaded: bool = True
    ) -> _DecodedSegment:
        """
        Return a ``_DecodedSegment`` for ``seg`` using the bounded LRU cache and off-loop decoding.

        Cache hits on sealed segments return immediately with zero I/O and zero
        event-loop locks. Cache misses and active-segment tail extensions
        coalesce per segment on the event loop and execute file reads + JSON
        decoding in a worker thread under a cancellation-safe concurrency
        semaphore.

        ``uploaded`` is whether the catalog marks the segment as durably uploaded: a missing un-uploaded
        (crashed-process spool) segment reads as empty; a missing uploaded one, an unreadable spool file with
        no store copy, and any other store failure warn and raise.
        """
        seg_id = int(seg['id'])
        label = f'Run-log segment {seg_id} of {self._stream}'
        cache_key = self._segment_cache_key(seg)
        cached = _READ_CACHE.get(cache_key)
        if cached is not None and cached.sealed:
            return cached

        # Fast-path for an active spool segment whose file size & inode haven't changed.
        local_path = self._spool_path(seg_id)
        if not sealed and cached is not None and cached.source_kind == 'spool':
            try:
                st = os.stat(local_path)
                if (st.st_dev, st.st_ino) == cached.spool_identity and st.st_size == cached.byte_offset:
                    return cached
            except OSError:
                pass

        # Coalesce concurrent misses on the same segment using an explicit
        # refcounted per-(loop, cache_key) asyncio.Lock (no weakref.finalize).
        loop = asyncio.get_running_loop()
        loop_locks = _SEGMENT_LOAD_LOCKS.get(loop)
        if loop_locks is None:
            loop_locks = {}
            _SEGMENT_LOAD_LOCKS[loop] = loop_locks
        entry = loop_locks.get(cache_key)
        if entry is None:
            entry = [asyncio.Lock(), 0]
            loop_locks[cache_key] = entry
        entry[1] += 1
        lock: asyncio.Lock = entry[0]
        lock_held = False
        sem: Optional[asyncio.Semaphore] = None
        sem_held = False
        admission_released = False

        def _release_admission() -> None:
            nonlocal admission_released, sem_held, lock_held
            if admission_released:
                return
            admission_released = True
            if sem_held and sem is not None:
                sem_held = False
                sem.release()
            if lock_held:
                lock_held = False
                lock.release()
            entry[1] -= 1
            if entry[1] <= 0 and loop_locks.get(cache_key) is entry:
                loop_locks.pop(cache_key, None)

        # The read admission is kept until a worker thread exits, even if this caller is cancelled
        permit = WorkerPermit(_release_admission)
        _run_in_executor_guarded = permit.run

        try:
            await lock.acquire()
            lock_held = True
            # Re-check cache after acquiring the per-segment load lock.
            cached = _READ_CACHE.get(cache_key)
            if cached is not None and cached.sealed:
                return cached
            if not sealed and cached is not None and cached.source_kind == 'spool':
                try:
                    st = os.stat(local_path)
                    if (st.st_dev, st.st_ino) == cached.spool_identity and st.st_size == cached.byte_offset:
                        return cached
                except OSError:
                    pass

            gen = _READ_CACHE.generation
            sem = _read_load_semaphore()
            await sem.acquire()
            sem_held = True

            spool_err: Optional[OSError] = None
            try:
                decoded, found_on_spool = await _run_in_executor_guarded(
                    _read_and_parse_spool_sync, local_path, cached, sealed, label
                )
            except OSError as exc:
                spool_err = exc  # fall through to the store copy if uploaded
                decoded, found_on_spool = None, False
            if found_on_spool and decoded is not None:
                _READ_CACHE.put(cache_key, decoded, expected_generation=gen)
                return decoded

            # Spool copy absent or unreadable -> read from backing store.
            try:
                raw = await self._store.read(self._segment_path(seg_id))
            except StorageNotFoundError as exc:
                if spool_err is not None:
                    warning(f'{label} could not be read from spool: {spool_err}')
                    raise spool_err from None
                if uploaded:
                    warning(f'{label} could not be read: {exc}')
                    raise
                return _DecodedSegment(
                    source_kind='store',
                    spool_identity=None,
                    byte_offset=0,
                    sealed=sealed,
                    seqs=(),
                    times=(),
                    event_names=(),
                    line_lens=(),
                    payloads=(),
                    is_sorted_seq=True,
                    is_sorted_time=True,
                    present_types=frozenset(),
                    approx_bytes=0,
                    decoder_state=None,
                )
            except Exception as exc:
                warning(f'{label} could not be read: {exc}')
                raise
            raw_bytes = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode('utf-8')
            decoded = await _run_in_executor_guarded(
                _parse_segment_bytes,
                bytes(raw_bytes),
                prev=None,
                source_kind='store',
                spool_identity=None,
                byte_offset_base=0,
                sealed=True,
                label=label,
            )
            _READ_CACHE.put(cache_key, decoded, expected_generation=gen)
            return decoded
        finally:
            permit.release_unless_handed()

    @staticmethod
    def _seg_last_seq(seg: Dict[str, Any], segments: List[Dict[str, Any]]) -> int:
        """
        Upper seq bound of a segment: the next segment's first seq (or +inf).

        The control file stores each segment's FIRST seq; a segment's last
        seq is bounded by its successor's first.
        """
        idx = segments.index(seg)
        if idx + 1 < len(segments):
            return int(segments[idx + 1].get('seq') or 0) - 1
        return 2**62

    async def _read_segment_lines(self, seg_id: int, *, uploaded: bool = True) -> List[str]:
        """
        Read the JSONL lines of one segment — spool first, store fallback.

        The spool copy is preferred when present (faster, and the only copy
        while 'spooled'); access is lease-guarded so the uploader's deferred
        delete can never pull the file mid-read — and the lease is held ONLY
        for the duration of the file read (deterministic release; a lazy
        generator would leave releases to garbage-collection timing when a
        page limit stops iteration mid-segment). Any local failure falls
        back to the store — the bytes are identical by construction.

        Args:
            seg_id: Segment number within this stream.
            uploaded: Whether the catalog marks this segment as durably uploaded.
                Missing un-uploaded (crashed-process spool) segments return ``[]``;
                missing uploaded segments and all non-not-found I/O errors warn and raise.

        Returns:
            The segment's non-empty lines (a segment is bounded at 16 MB,
            so whole-segment reads are the page ceiling by design).
        """
        spool_err: Optional[OSError] = None
        local_path = self._spool_path(seg_id)

        def _read_spool_lines() -> Optional[List[str]]:
            if not os.path.exists(local_path):
                return None
            nonlocal spool_err
            LEASES.acquire(local_path)
            try:
                with open(local_path, encoding='utf-8') as f:
                    return [line for line in f if line.strip()]
            except FileNotFoundError:
                return None  # raced with delete after upload; fall through to store
            except OSError as exc:
                spool_err = exc  # fall through to the store copy if uploaded
                return None
            finally:
                LEASES.release(local_path)

        spooled = await asyncio.to_thread(_read_spool_lines)
        if spooled is not None:
            return spooled

        try:
            raw = await self._store.read(self._segment_path(seg_id))
        except StorageNotFoundError as exc:
            if spool_err is not None:
                warning(f'Run-log segment {seg_id} of {self._stream} could not be read from spool: {spool_err}')
                raise spool_err from None
            if not uploaded:
                return []
            warning(f'Run-log segment {seg_id} of {self._stream} could not be read: {exc}')
            raise
        except Exception as exc:
            warning(f'Run-log segment {seg_id} of {self._stream} could not be read: {exc}')
            raise
        text = raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else str(raw)
        return [line for line in text.split('\n') if line.strip()]

    # -------------------------------------------------------------------------
    # RAW SEGMENT FETCH (DVR v2 bulk path)
    # -------------------------------------------------------------------------

    async def segment_raw(
        self,
        seg_id: int,
        *,
        offset: int = 0,
        max_bytes: int = 0,
        view: Optional[Callable[[bytes, int, int], str]] = None,
    ) -> Dict[str, Any]:
        """
        Fetch one segment's raw JSONL bytes, chunked by byte offset.

        The DVR v2 bulk path: the server does NO line scanning, filtering, or
        JSON parsing — it hands over the immutable segment content (spool
        first with the read lease, store fallback; the active segment is
        served up to its current length, the live subscription covers growth
        past that). Chunks are WHOLE-LINE ALIGNED: each response ends on a
        newline boundary so the client can parse every chunk standalone; a
        single line larger than the chunk ceiling is returned whole (jumbo
        events yield jumbo chunks rather than split lines).

        With ``view``, the chunk served is ``view(segment, offset, next_offset)``
        (the whole stored segment and the chunk's stored bounds; F74, the
        reader's view of status records). The offsets returned are the stored
        ones either way.

        Args:
            seg_id: Segment number within this stream.
            offset: Byte offset to continue from (0 = start).
            max_bytes: Caller's chunk ceiling (clamped to the server ceiling;
                0 = server default).
            view: The text to serve for a chunk, from the stored segment and
                the chunk's bounds; None serves the stored bytes.

        Returns:
            Dict with 'segment', 'offset', 'data' (raw JSONL text), 'size'
            (total segment bytes), 'nextOffset' (None when exhausted), and
            'final'.

        Raises:
            FileNotFoundError: When it is not in the spool, and the store has none that the log lists.
            ValueError: When it is not in the spool, and the log's stored catalog is damaged.
            StorageError: When the store cannot be read, and the spool has no file that can only be this log's.
            OSError: When the spool holds the segment, but its file cannot be read.
        """
        limit = int(max_bytes) if max_bytes else CONST_LOG_SEGMENT_FETCH_BYTES
        limit = max(1, min(limit, CONST_LOG_SEGMENT_FETCH_BYTES))
        offset = max(0, int(offset))

        raw = await self._segment_bytes(seg_id)
        size = len(raw)

        # Slice the requested window, then align the cut to the LAST newline
        # inside the window (whole-line chunks). If no newline fits, extend
        # to the line's end — a jumbo line ships whole rather than split.
        chunk = raw[offset : offset + limit]
        if offset + len(chunk) < size:
            cut = chunk.rfind(b'\n')
            if cut >= 0:
                chunk = chunk[: cut + 1]
            else:
                line_end = raw.find(b'\n', offset + limit)
                chunk = raw[offset:] if line_end < 0 else raw[offset : line_end + 1]

        next_offset = offset + len(chunk)
        final = next_offset >= size
        if view is not None:
            data = await asyncio.to_thread(view, raw, offset, next_offset)
        else:
            data = chunk.decode('utf-8')
        return {
            'segment': seg_id,
            'offset': offset,
            'data': data,
            'size': size,
            'nextOffset': None if final else next_offset,
            'final': final,
        }

    async def _segment_bytes(self, seg_id: int) -> bytes:
        """
        Read one segment's raw bytes — spool first (lease-guarded, read in a worker thread),
        store fallback. Mirrors _read_segment_lines but WITHOUT any line handling.

        Raises:
            FileNotFoundError: When it is not in the spool, and the store has none that the log lists.
            ValueError: When it is not in the spool, and the log's stored catalog is damaged.
            StorageError: When the store cannot be read, and the spool has no file that can only be this log's.
            OSError: When the spool holds the segment, but its file cannot be read.
        """
        spool_err: Optional[OSError] = None
        # Found with the catalog: how this stream's files are named
        try:
            control = await self._load_control()
        except (FileNotFoundError, ValueError):
            # The store took no catalog of the run, or holds a damaged one: the names are found all the same
            control = {}
        except StorageError:
            # The store cannot be read: a file in the spool is served when it can only be this stream's
            tag = own_spool_tag(
                self._owner, self._project_id, self._source, self._run_kind, self._version, self._spool_root, seg_id
            )
            if tag is None:
                raise
            self._spool_tag, control = tag, {}

        local_path = self._spool_path(seg_id)
        if os.path.exists(local_path):
            loop = asyncio.get_running_loop()

            def _read_leased() -> bytes:
                try:
                    with open(local_path, 'rb') as f:
                        return f.read()
                finally:
                    try:
                        loop.call_soon_threadsafe(LEASES.release, local_path)
                    except RuntimeError:
                        LEASES.release(local_path)

            LEASES.acquire(local_path)
            try:
                fut = loop.run_in_executor(None, _read_leased)
            except BaseException:
                LEASES.release(local_path)
                raise
            fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
            try:
                return await asyncio.shield(fut)
            except FileNotFoundError:
                pass  # raced with delete after upload; fall through to store
            except OSError as exc:
                spool_err = exc  # fall through to the store copy if uploaded

        # In the spool these names are this stream's alone. In the store another one, whose catalog could not be
        # stored, may have left segments under them: there only those the catalog lists are this stream's
        if not self._lists(control, seg_id):
            # It may have been stored, and have left the spool, since the catalog was read
            control = await self._load_control()
        if not self._lists(control, seg_id):
            if spool_err is not None:
                warning(f'Run-log segment {seg_id} of {self._stream} could not be read from spool: {spool_err}')
                raise spool_err
            raise FileNotFoundError(f'segment {seg_id} is not in the log {self._stream}')
        try:
            raw = await self._store.read(self._segment_path(seg_id))
        except StorageNotFoundError as exc:
            if spool_err is not None:
                warning(f'Run-log segment {seg_id} of {self._stream} could not be read from spool: {spool_err}')
                raise spool_err from None
            # Only a missing file is a missing segment: any other failure of the store is raised as it is
            raise FileNotFoundError(f'segment {seg_id} not found in spool or store') from exc
        except Exception as exc:
            warning(f'Run-log segment {seg_id} of {self._stream} could not be read: {exc}')
            raise
        return raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode('utf-8')

    # -------------------------------------------------------------------------
    # DELETE
    # -------------------------------------------------------------------------

    async def delete(self, *, before_time: Optional[float] = None, delete_all: bool = False) -> Dict[str, Any]:
        """
        Delete log data for this stream.

        ``before_time``: drop segments wholly older (endTime < before_time),
        trim chapters, advance the horizon. ``delete_all``: remove every
        segment and the control file. Both honor the ordering + lease
        disciplines and delete BOTH locations. The mutation runs under the
        stream's lock (``stream_lock``), which every writer of the stream
        holds across its catalog read, seal, upload and catalog write, so it
        never races them. When the stream has a LIVE writer, its in-memory
        catalog is the one changed and stored.

        Args:
            before_time: Epoch-seconds cutoff (exclusive).
            delete_all: Remove the entire stream.

        Returns:
            Dict with 'deletedSegments' count.

        Raises:
            StreamStorageFencedError: A retired writer's storage write is still in flight; nothing was deleted.
        """
        key = writer_key(self._scope_id, self._stream)
        async with stream_lock(key):
            # A cancelled writer's storage write (a catalog PUT or segment upload in a backend thread, which a cancel
            # does not stop) would land after this delete and bring back what it removed: the delete is refused
            # until that write returns, as a successor's open is, and the caller may retry
            if has_inflight_storage_writes(key):
                raise StreamStorageFencedError(f'run-log {self._stream}: previous storage write is still in flight')
            # Read under the lock: a writer still opening waits for this lock,
            # so walk its _pending_prev chain to reach any pending predecessor
            # before the replacement can adopt its unpersisted catalog/queue.
            writer = WRITERS.get(key)
            while writer is not None and not (writer.is_live or writer.has_pending_flush):
                writer = getattr(writer, '_pending_prev', None)
            if writer is not None and (writer.is_live or writer.has_pending_flush):
                return await self._delete_locked(writer._control, before_time, delete_all, writer)
            control = await self._load_control()
            return await self._delete_locked(control, before_time, delete_all, None)

    async def _delete_locked(
        self,
        control: Dict[str, Any],
        before_time: Optional[float],
        delete_all: bool,
        writer: Optional['RunLogWriter'],
    ) -> Dict[str, Any]:
        """Perform the delete against a held control state (see delete())."""
        if writer is not None:
            self._store_tag, self._spool_tag = writer._store_tag, writer._spool_tag
        segments: List[Dict[str, Any]] = control.get('segments', [])
        to_drop: List[Dict[str, Any]] = []

        if delete_all:
            to_drop = list(segments)
        elif before_time is not None:
            to_drop = [seg for seg in segments if (seg.get('endTime') or 0) < before_time]

        async def _persist_control(state: Optional[Dict[str, Any]] = None) -> None:
            if writer is not None:
                if not await writer._write_control(state):
                    detail = writer._last_store_error or 'control write failed'
                    raise StorageError(f'Failed to write run-log control for {self._stream}: {detail}')
                return
            await self._store.put_bytes(
                self._control_path(),
                dumps_json(control if state is None else state, separators=(',', ':'), default=str).encode('utf-8'),
            )

        def _apply_dropped(
            target: Dict[str, Any], dropped_segs: List[Dict[str, Any]], chapter_cutoff: Optional[float]
        ) -> None:
            dropped_ids = {int(seg['id']) for seg in dropped_segs}
            for seg in dropped_segs:
                target['horizonSeq'] = max(int(target.get('horizonSeq', 0)), int(seg.get('seq') or 0))
            target['segments'] = [seg for seg in target.get('segments', []) if int(seg['id']) not in dropped_ids]
            # The horizon is the first seq still held, as retention sets it
            # (RunLogWriter._apply_retention): a read from inside the dropped range
            # is told where the kept events begin. With no sealed segment left, that is
            # the active segment's first seq, or past the last event logged (_first_held_seq)
            if dropped_segs:
                first_held = _first_held_seq(target, writer, spool_path=self._spool_path)
                if first_held:
                    target['horizonSeq'] = max(int(target.get('horizonSeq', 0)), first_held)
            if chapter_cutoff is not None:
                # An open chapter (no endTime) is still being written: it is kept even when the
                # cutoff lies in the future
                target['chapters'] = [
                    ch
                    for ch in target.get('chapters', [])
                    if ch.get('endTime') is None or float(ch['endTime']) >= chapter_cutoff
                ]
            target['startTime'] = target['segments'][0].get('startTime') if target['segments'] else None

        # Delete uploaded store objects (and the control file for delete_all) before
        # dropping local spools or tearing down a pending-flush writer, so a store
        # refusal leaves both the catalog and unuploaded spool data intact.
        dropped: List[Dict[str, Any]] = []
        first_error: Optional[Exception] = None
        for seg in to_drop:
            if seg.get('state') != 'uploaded':
                continue
            seg_id = int(seg['id'])
            try:
                await self._store.delete(self._segment_path(seg_id))
            except StorageNotFoundError:
                pass
            except Exception as exc:
                _warn(f'Run-log delete of {self._stream} failed removing segment {seg_id}: {exc}')
                first_error = exc
                break
            LEASES.delete(self._spool_path(seg_id))
            _READ_CACHE.invalidate_segment(self._scope_id, self._stream, seg_id)
            dropped.append(seg)

        if first_error is None and delete_all:
            # Record explicit delete-all evidence before removing the control file so
            # startup recovery distinguishes deleted streams from never-published first runs
            # and never attaches deleted history to a new stream incarnation.
            tombstone_path = self._scope_prefix + delete_tombstone_path(
                self._project_id, self._source, self._run_kind, self._version, self._store_tag
            )
            try:
                prior_ids, _prior_at = await _read_delete_tombstone(self._store, tombstone_path)
                deleted_ids = list(prior_ids)
                old_sid = control.get('streamId')
                if isinstance(old_sid, str) and old_sid and old_sid not in prior_ids:
                    deleted_ids.append(old_sid)
                tombstone_payload = {
                    'deletedStreamIds': deleted_ids,
                    'deletedAt': time.time(),
                }
                await self._store.put_bytes(
                    tombstone_path,
                    dumps_json(tombstone_payload, separators=(',', ':')).encode('utf-8'),
                )
            except Exception as exc:
                _warn(f'Run-log delete of {self._stream} failed writing delete tombstone: {exc}')
                first_error = exc

        key = writer_key(self._scope_id, self._stream)
        extra_pending_dropped = 0
        if delete_all:
            # Nothing of the deleted stream may come back through the next open's same-process adoption or a
            # cached decoded segment, whether or not the rest of the delete succeeds
            _UNPERSISTED_CONTROLS.pop(key, None)
            _READ_CACHE.invalidate_stream(self._scope_id, self._stream)

        if first_error is None and delete_all:
            try:
                await self._store.delete(self._control_path())
            except StorageNotFoundError:
                pass
            except Exception as exc:
                _warn(f'Run-log delete of {self._stream} failed removing control file: {exc}')
                first_error = exc

        if first_error is not None:
            if dropped:
                _apply_dropped(control, dropped, max((seg.get('endTime') or 0) for seg in dropped))
                try:
                    await _persist_control()
                except Exception as exc:
                    _warn(f'Run-log delete of {self._stream} failed updating control file after partial delete: {exc}')
            raise first_error

        if delete_all:
            active_spool_path: Optional[str] = None
            if writer is not None and writer.is_live:
                active_spool_path = writer._discard_active_segment()
            for seg in to_drop:
                if seg.get('state') != 'uploaded':
                    LEASES.delete(self._spool_path(int(seg['id'])))
            active = control.pop('active', None)
            if isinstance(active, dict) and active.get('id') is not None:
                LEASES.delete(self._spool_path(int(active['id'])))
            if active_spool_path is not None:
                LEASES.delete(active_spool_path)
            _apply_dropped(control, to_drop, None)
            control['chapters'] = []
            control['startTime'] = None
            if writer is not None and writer.has_pending_flush:
                writer._pending_flush = False
                writer._upload_queue.clear()
                await writer._tear_down()
            elif writer is not None and writer.is_live:
                # A live writer keeps running under a fresh stream incarnation and segment id so
                # later appends open a fresh spool file and keyframe under the new streamId.
                if active is not None or active_spool_path is not None:
                    control['nextSegmentId'] = int(control.get('nextSegmentId', 0)) + 1
                control['streamId'] = uuid.uuid4().hex
        else:
            cutoff = before_time or 0
            candidate = dict(control)
            _apply_dropped(candidate, to_drop, cutoff)
            # A catalog a retired writer in this process could not store (_UNPERSISTED_CONTROLS, adopted by the
            # stream's next open) gets the same trim: planned now, applied once the stored catalog is written
            pending = _UNPERSISTED_CONTROLS.get(key)
            pending_plan: Optional[Tuple[Dict[str, Any], List[Dict[str, Any]], int, str, bool]] = None
            if pending is not None and before_time is not None:
                pending_ctrl, pending_seg_id, pending_spool_root = pending
                dropped_ids = {int(seg['id']) for seg in to_drop}
                pending_drop = [
                    seg
                    for seg in pending_ctrl.get('segments', [])
                    if (seg.get('endTime') or 0) < before_time or int(seg['id']) in dropped_ids
                ]
                trimmed = copy.deepcopy(pending_ctrl)
                _apply_dropped(trimmed, pending_drop, cutoff)
                trimmed['horizonSeq'] = max(int(trimmed.get('horizonSeq', 0)), int(candidate.get('horizonSeq', 0)))
                pending_gone = not any(int(seg['id']) == pending_seg_id for seg in trimmed['segments'])
                if pending_gone:
                    # Its sealed segment is dropped too: the stored catalog's horizon covers what it held
                    candidate['horizonSeq'] = max(int(candidate.get('horizonSeq', 0)), int(trimmed['horizonSeq']))
                pending_plan = (trimmed, pending_drop, pending_seg_id, pending_spool_root, pending_gone)
            try:
                await _persist_control(candidate)
            except Exception as exc:
                _warn(f'Run-log delete of {self._stream} failed writing control file: {exc}')
                if dropped:
                    _apply_dropped(control, dropped, max((seg.get('endTime') or 0) for seg in dropped))
                raise
            _apply_dropped(control, to_drop, cutoff)
            control['horizonSeq'] = max(int(control.get('horizonSeq', 0)), int(candidate.get('horizonSeq', 0)))
            for seg in to_drop:
                if seg.get('state') != 'uploaded':
                    LEASES.delete(self._spool_path(int(seg['id'])))
                    _READ_CACHE.invalidate_segment(self._scope_id, self._stream, int(seg['id']))
            if pending_plan is not None:
                trimmed, pending_drop, pending_seg_id, pending_spool_root, pending_gone = pending_plan
                dropped_ids = {int(seg['id']) for seg in to_drop}
                for seg in pending_drop:
                    seg_id = int(seg['id'])
                    if seg_id in dropped_ids:
                        continue
                    extra_pending_dropped += 1
                    if seg.get('state') == 'uploaded':
                        try:
                            await self._store.delete(self._segment_path(seg_id))
                        except Exception:
                            pass
                    LEASES.delete(spool_path(pending_spool_root, self._scope_id, self._stream, seg_id))
                    _READ_CACHE.invalidate_segment(self._scope_id, self._stream, seg_id)
                if pending_gone:
                    _UNPERSISTED_CONTROLS.pop(key, None)
                elif _UNPERSISTED_CONTROLS.get(key) is pending:
                    # (a live writer's catalog write above cleared it: that catalog is the stream's newest)
                    _UNPERSISTED_CONTROLS[key] = (trimmed, pending_seg_id, pending_spool_root)

        # A live writer keeps running, and keeps its file names: its
        # fresh-but-empty ledger is stored before the lock is let go, so no
        # other stream finds the names free meanwhile (find_log)
        if delete_all and writer is not None and writer.is_live:
            await writer._write_control()
        return {'deletedSegments': len(to_drop) + extra_pending_dropped}


# =============================================================================
# INTERNAL HELPERS
# =============================================================================


def _level_rank(level: Any) -> int:
    """Where a trace level stands, from the least detailed; a word that is none of them counts as the least."""
    name = str(level).lower()
    return TRACE_LEVELS.index(name) if name in TRACE_LEVELS else 0


def _lifecycle_event(action: str, **fields: Any) -> Dict[str, Any]:
    """
    Build a synthetic lifecycle event (unstamped — callers stamp it).

    Args:
        action: 'run-begin' | 'run-end' | 'restart' | 'clock-anomaly' | ...
        **fields: Additional body fields (never tokens/credentials).

    Returns:
        An event message dict ready for stamp_log_event.
    """
    return {'type': 'event', 'event': 'apaevt_log_lifecycle', 'body': {'action': action, **fields}}
