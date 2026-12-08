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
An app runs its own pipe BY REFERENCE (R252, plan Appendix S).

A call names ``app: {appId, pipe, version}`` instead of sending a pipeline
(``execute``, ``rrext_submit``, ``rrext_validate``). The server loads the pipe
itself, from an app version it serves the caller, so the run is verifiably
the app's own:

1. The app id's grammar; no ``pipeline``, no ``token`` override and no
   separate ``appId`` beside it.
2. Entitlement: ``version`` is among the versions the caller is served now,
   the bundle route's own cached verdict (``shell.serving_dirs``: its hard
   expiry, its invalidation on every deploy change, the subscription asked
   each time). In an app on the shell the app's client sends the version
   the shell loaded, so a run never uses a pipe from a version the app's UI
   is not. OSS serves every servable version (open serving, decision 5).
3. The pipe is one the version recorded at deploy (``metadata.pipes``),
   named from the app's own folder or by its zip-relative path; a
   version deployed before that was recorded is refused until it is
   redeployed (decision 2). Its bytes are read from the version's
   ``source/`` tree and run only when their sha256 is the recorded one.
4. The caller gets the loaded pipeline and an :class:`AppPipeRef`, which the
   trusted side puts on the control (``TaskServer.start_task``): never a
   value of the request's arguments.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Mapping, Optional, Tuple

from .address import validate_app_id
from .task_control import AppPipeRef
from .types import TaskError

#: The argument that names an app's own pipe.
APP_ARGUMENT = 'app'

#: The members ``app`` carries, and nothing else.
_APP_KEYS = frozenset({'appId', 'pipe', 'version'})

#: The longest pipe path taken from a request.
_MAX_PIPE_PATH = 1024

#: The highest registry version a request may name (the serving route's own bound).
_MAX_VERSION = 999_999_999

#: The org a store tree belongs to: every deployed version's content lives under ``orgs/<org>/files/``.
_ORG_TREE = re.compile(r'^orgs/([^/]+)/files/')

#: The arguments a by-reference call may not carry beside ``app``: the pipe is
#: the app's, so neither a body nor a rename of it; the app is named once
REFUSED_BESIDE_APP = ('pipeline', 'filepath', 'token', 'appId')


# =============================================================================
# THE ARGUMENT
# =============================================================================


def parse_app_argument(value: Any) -> Tuple[str, str, int]:
    """
    Read ``app``: ``{appId, pipe, version}``, each held to its shape.

    Args:
        value: The request's ``app`` argument.

    Returns:
        ``(app id, pipe path, version)``.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT (``field='app'``, or ``'appId'`` for
            an app id outside the registry grammar) for anything else.
    """
    # Step 1: an object of exactly the three members
    if not isinstance(value, Mapping) or set(value) != _APP_KEYS:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            "app names an app's own pipe as {appId, pipe, version}, and nothing else",
            field=APP_ARGUMENT,
        )

    # Step 2: each member's own shape
    app_id = validate_app_id(value.get('appId'))
    pipe = value.get('pipe')
    if not isinstance(pipe, str) or not 0 < len(pipe) <= _MAX_PIPE_PATH or not pipe.isprintable():
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f"app.pipe is the path of one of the app's .pipe files (1 to {_MAX_PIPE_PATH} printable characters)",
            field=APP_ARGUMENT,
        )
    version = value.get('version')
    if isinstance(version, bool) or not isinstance(version, int) or not 0 < version <= _MAX_VERSION:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            'app.version is the registry version of the app the caller is served (a positive integer)',
            field=APP_ARGUMENT,
        )
    return app_id, pipe, version


def refuse_beside_app(args: Mapping[str, Any]) -> None:
    """
    Refuse what a by-reference call may not carry beside ``app``: a body, a token override, a second app id.

    Args:
        args: The request's arguments, ``app`` among them.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT naming the first such argument.
    """
    for name in REFUSED_BESIDE_APP:
        if args.get(name) is not None:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f"A call that names an app's own pipe (app) takes no {name}: the server loads the pipe "
                "from the app's version, under the app named in app",
                field=name,
            )


# =============================================================================
# THE RESOLVER
# =============================================================================


async def resolve_app_pipe(conn: Any, args: Mapping[str, Any]) -> Tuple[Dict[str, Any], AppPipeRef]:
    """
    Load the app pipe a by-reference call names, from a version the caller is served (module docstring).

    Args:
        conn: The connection the call came in on (its credential is what the
            serving verdict is asked for).
        args: The request's arguments, ``app`` among them.

    Returns:
        ``(pipeline, ref)``: the pipe's flat pipeline (unwrapped from its
        ``{"pipeline": {...}}`` file form) and what the run loaded.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a malformed ``app``, an argument
            refused beside it, a version deployed before its pipes were
            recorded (``field='app'``: redeploy it) or a pipe the version
            did not ship (``field='app'``).
        PermissionError: The version is not one the caller is served (a
            version that does not exist reads the same).
        RuntimeError: The pipe's bytes could not be read or do not match
            what the version recorded.
    """
    # Step 1: the argument, and nothing beside it that would replace or rename the pipe
    app_id, path, version = parse_app_argument(args.get(APP_ARGUMENT))
    refuse_beside_app(args)

    # Step 2: entitlement, the bundle route's own verdict; an unknown version reads as an unserved one
    serving_dir = (await served_dirs(conn, app_id, version)).get(version)
    not_served = PermissionError(f'Version {version} of {app_id} is not served to you')
    if not serving_dir:
        raise not_served

    # Step 3: the version's registry entry, in the org whose store tree serves it
    from ai.account.app_deploy import metadata_of, recorded_pipes, registry_entry_of, serving_dir_of
    from ai.account.deployment_backend import artifact_content_dir

    tree = _ORG_TREE.match(serving_dir)
    entry = await registry_entry_of(tree.group(1), app_id, version) if tree else None
    artifact_path = str((entry or {}).get('artifactPath') or '')
    if not artifact_path or serving_dir_of('app', artifact_path) != serving_dir:
        raise not_served

    # Step 4: the pipe among the ones the version recorded at deploy (decision 2)
    pipes = recorded_pipes(entry)
    if pipes is None:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'Version {version} of {app_id} was deployed before apps recorded their pipes, so none of them '
            'runs by reference: redeploy the app (a run that sends its pipeline still works)',
            field=APP_ARGUMENT,
        )
    record = _recorded(pipes, path, metadata_of(entry).get('appRoot'))
    if record is None:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'{path!r} is not one of the pipes version {version} of {app_id} shipped',
            field=APP_ARGUMENT,
        )
    shipped = str(record['path'])

    # Step 5: its bytes from the version's source tree, run only when they are the ones recorded
    where = f'{artifact_content_dir(artifact_path)}/source/{shipped}'
    try:
        raw = await read_recorded_bytes(where, record.get('sha256'))
    except Exception:
        raise RuntimeError(f'{path!r} of version {version} of {app_id} could not be read') from None
    mismatch = RuntimeError(f'{path!r} of version {version} of {app_id} is not the file it shipped, so it is not run')
    if raw is None:
        raise mismatch
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise mismatch from None
    pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else None
    project_id = record.get('projectId')
    if not isinstance(pipeline, dict) or not isinstance(project_id, str) or pipeline.get('project_id') != project_id:
        raise mismatch

    # Step 6: the pipeline to run, and what was loaded, for the trusted side alone
    return pipeline, AppPipeRef(
        app_id=app_id, version=version, path=shipped, project_id=project_id, org_id=tree.group(1) if tree else ''
    )


def _recorded(pipes: Any, path: str, app_root: Any) -> Optional[Mapping[str, Any]]:
    """
    The record of the pipe a call names, among the ones a version recorded (``metadata.pipes``), or None.

    Records carry zip-relative paths. A workspace-relative deploy roots its
    zip at the workspace (``metadata.appRoot`` names the app's folder in
    it), so an app names its own pipe from its own folder
    (``pipelines/summarize.pipe``) and that is looked up under ``appRoot``
    first; then the path as given, the zip-relative form an
    ``appManifest.include`` extra outside the app's folder is named by.
    Only a recorded path ever matches.

    Args:
        pipes: The version's records.
        path: The pipe the call names.
        app_root: The version's ``metadata.appRoot`` ('' or absent for an app-at-root zip).

    Returns:
        The matching record.
    """
    candidates = [f'{app_root}/{path}', path] if isinstance(app_root, str) and app_root else [path]
    by_path = {
        pipe.get('path'): pipe for pipe in pipes if isinstance(pipe, Mapping) and isinstance(pipe.get('path'), str)
    }
    return next((by_path[candidate] for candidate in candidates if candidate in by_path), None)


def with_loaded_pipeline(request: Dict[str, Any], pipeline: Dict[str, Any]) -> Dict[str, Any]:
    """
    A copy of ``request`` whose arguments carry the loaded ``pipeline`` in place of ``app``.

    The caller's request is not changed.

    Args:
        request: The by-reference request.
        pipeline: The pipe :func:`resolve_app_pipe` loaded.

    Returns:
        The request to run.
    """
    arguments = {key: value for key, value in (request.get('arguments') or {}).items() if key != APP_ARGUMENT}
    arguments['pipeline'] = pipeline
    return {**request, 'arguments': arguments}


# =============================================================================
# THE SEAMS (one function each, so a test stands in for the store and the verdict)
# =============================================================================


async def served_dirs(conn: Any, app_id: str, version: int) -> Dict[int, str]:
    """
    Registry version -> serving dir of every version of ``app_id`` the connection's caller is served now.

    Args:
        conn: The connection; its credential keys the cached verdict.
        app_id: The app's registry name.
        version: The version about to be used.

    Returns:
        version -> serving dir (``.../dist``).
    """
    from ai.modules.shell.shell import serving_dirs

    from .task_engine import presenting_credential

    credential: Optional[str] = presenting_credential(conn)
    return await serving_dirs(credential or '', 'app', app_id, want=version)


async def read_store_bytes(path: str) -> bytes:
    """
    One object of the store, by its store path, exactly as it was stored (the serving route's raw read).

    Args:
        path: The store path.

    Returns:
        The bytes.
    """
    from ai.modules.shell.shell import read_store_object

    return await read_store_object(path)


async def read_recorded_bytes(path: str, sha256: Any) -> Optional[bytes]:
    """
    A version's ``source/`` file as it was recorded at deploy, or None when the stored object is not that file.

    A ``source/`` tree has two writers: the deploy stores each file raw,
    the seeder through ``write_bytes``. On a backend that keeps text as
    UTF-8 (Azure) ``write_bytes`` stores each byte from 0x80 up as its
    UTF-8 pair, so the stored object is either the file or that encoding
    of it, and for text in the Latin-1 range the bytes alone cannot tell
    which. The recorded sha256 can: the object is read raw, and the raw
    bytes or their Latin-1 pair decoding are returned, whichever hashes to
    ``sha256``. On a backend whose ``write_bytes`` is raw the second
    reading never applies.

    Args:
        path: The store path.
        sha256: The file's sha256 the version recorded.

    Returns:
        The file's bytes, or None when neither reading is the recorded file.
    """
    raw = await read_store_bytes(path)
    if hashlib.sha256(raw).hexdigest() == sha256:
        return raw
    try:
        paired = raw.decode('utf-8').encode('latin-1')
    except UnicodeError:
        # Not valid UTF-8, or a character above U+00FF: write_bytes never stored it
        return None
    return paired if hashlib.sha256(paired).hexdigest() == sha256 else None
