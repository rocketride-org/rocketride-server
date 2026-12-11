# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Git tool node instance.

Each git operation is exposed as an ``@tool_function``-discoverable method on
``IInstance`` via the local ``@_tool`` decorator, which combines the framework
decorator with envelope stripping, strict schema validation, read-only
guarding, and uniform error formatting. There is no explicit ``invoke`` /
``_dispatch`` / ``_call`` chain — ``IInstanceBase.invoke`` walks the class for
``__tool_meta__``-stamped methods and dispatches by tool name.

Tool names match method names (no ``git.`` prefix). Every method receives a
single ``args`` dict that has already been envelope-stripped and
schema-validated; on error the method returns ``{'error': '…'}`` rather than
raising.

The working tree is this request's: a clone of the configured remote URL made
when a tool first needs it, or what the agent's ``clone`` / ``init`` creates,
always inside a temporary folder of the request's own, which is deleted when
the request ends, whatever its outcome. The agent pushes what it wants to keep.
A configured local path is opened in place and never deleted.
"""

from __future__ import annotations

import functools
import os
import tempfile
import threading
from typing import Any, Callable, Dict, Optional, Union

import pygit2

from rocketlib import IInstanceBase, tool_function, warning

from ai.common.utils import (
    normalize_tool_input,
    optional_bool,
    optional_int,
    validate_tool_input_schema,
)

from .git_repo import GitError, GitRepo, _without_login, scrub_credentials
from .IGlobal import IGlobal, _rmtree

#: What every tool that creates or changes the working tree tells the agent about its lifetime
_ONE_REQUEST = (
    ' A repository cloned or initialised in this request (by clone, by init, or from the configured URL) exists '
    'only for this request: it is deleted when the request ends, so push what you want to keep from a cloned '
    'one; a repository init made has no remote to push to.'
)


# ---------------------------------------------------------------------------
# @_tool decorator — combines @tool_function with policy + validation
# ---------------------------------------------------------------------------


# is_write may be a static bool or a callable(args) -> bool. The callable form
# is for op-sensitive tools like stash, where ``op='list'`` is read-only but
# ``op='push'`` mutates state.
_IsWrite = Union[bool, Callable[[Dict[str, Any]], bool]]


def _tool(
    *,
    input_schema: Dict[str, Any],
    description: str,
    is_write: _IsWrite = False,
    output_schema: Optional[Dict[str, Any]] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorate an IInstance method as a discoverable git tool.

    Adds, in order, around the method body:

    1. Envelope strip (drops harness wrappers like ``input`` / ``repo_path``).
    2. Read-only guard for write tools (when the call's ``readOnlyMode`` setting is on).
    3. Strict schema validation (rejects unknown args with allowed-list).
    4. Body execution with uniform error catching — ``GitError``, ``ValueError``,
       ``KeyError`` (missing required arg), and ``pygit2.GitError`` (unwrapped
       libgit2 errors, with credentials scrubbed) all return ``{'error': '…'}``
       dicts rather than raising.

    The wrapped method receives a clean validated args dict and is expected to
    return a Python object (dict / list / scalar) that the framework will store
    as ``param.output`` and the engine will serialise to JSON for the agent.
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        tool_name = fn.__name__

        @functools.wraps(fn)
        def wrapper(self: 'IInstance', args: Optional[Dict[str, Any]]) -> Any:
            """Strip, gate and validate the call's arguments, run the tool, and return any failure as an error."""
            try:
                # Step 1: the arguments without the harness's envelope.
                # extra_envelope_keys: 'repo_path' is a tool_git-specific
                # wrapper — some agents echo the node-level config back into
                # per-call args. tool_git binds the configured repo itself,
                # never per-call.
                #
                # strip_keys: 'input' and 'repo_path' also arrive as scalars
                # (e.g. `input: null`, `repo_path: "$..."`) — extra_envelope_keys
                # only unwraps them when their values are dicts. Listing them
                # in strip_keys drops the scalar form too so the schema
                # validator below doesn't flag harness-injected metadata as
                # unknown args. 'security_context' is the helper's default
                # strip; we re-list it because passing strip_keys overrides
                # the default.
                #
                # JSON-string and Pydantic coercion are off — the engine path
                # in this codebase always delivers dicts, never the exotic
                # shapes those branches handle.
                args = normalize_tool_input(
                    args,
                    extra_envelope_keys=('repo_path',),
                    strip_keys=('input', 'repo_path', 'security_context'),
                    parse_json_strings=False,
                    unwrap_pydantic=False,
                    tool_name=tool_name,
                )
                # Step 2: determine if THIS call mutates state. Static True/False
                # covers most tools; the callable form lets stash distinguish op='list'.
                writes = is_write(args) if callable(is_write) else is_write
                # The read-only gate is this call's setting
                if writes and self.settings.readOnlyMode:
                    return {
                        'error': (
                            f'{tool_name!r} is blocked in read-only mode. '
                            'Set readOnlyMode=false in node config to allow write operations.'
                        )
                    }
                # Step 3: strict validation, then the tool itself
                validate_tool_input_schema(input_schema, args, tool_name=tool_name)
                return fn(self, args)
            # Step 4: every failure the agent can act on comes back as an error result
            except (GitError, ValueError) as exc:
                return {'error': str(exc)}
            except KeyError as exc:
                return {'error': f'Missing required parameter: {exc}'}
            except pygit2.GitError as exc:
                # Catch libgit2 errors that weren't wrapped by GitRepo (ref
                # parsing inside _resolve_ref, conflict during checkout, etc.).
                return {'error': scrub_credentials(exc)}

        # Stamp __tool_meta__ on the wrapper so IInstanceBase.invoke discovers it.
        return tool_function(
            input_schema=input_schema,
            description=description,
            output_schema=output_schema,
        )(wrapper)

    return decorator


# ---------------------------------------------------------------------------
# Shared schema fragments used by multiple tools
# ---------------------------------------------------------------------------

_REF_PROP = {'type': 'string', 'description': 'Commit SHA, branch name, or tag.'}


def _repo_name(url: str) -> str:
    """The folder a clone of ``url`` gets by default: its last path segment without ``.git``."""
    # Step 1: the last segment, the SSH shorthand's included, without .git; 'repo' when nothing usable is left. Read
    # from the URL without its login, so a URL with no path never names its folder (shown in the result) after one
    tail = _without_login(url).rstrip('/').replace(':', '/').rsplit('/', 1)[-1]
    name = tail[:-4] if tail.endswith('.git') else tail
    return name if name and name not in ('.', '..') else 'repo'


# ---------------------------------------------------------------------------
# IInstance — every public method below is a tool the agent can invoke
# ---------------------------------------------------------------------------


class IInstance(IInstanceBase):
    """RocketRide tool node that exposes git operations to an AI agent via pygit2."""

    IGlobal: IGlobal

    # This request's repository wrapper and working area: the temporary folder
    # its clones and new repositories live in, deleted when the request ends.
    # Every wrapper the request made is kept until then, the ones a later
    # clone or init replaced and the ones whose binding failed included, so
    # each repository's handles are released before its folder is deleted.
    # The locks bind the wrapper once and make the working area once: agents
    # issue parallel tool calls
    _git: GitRepo | None = None
    _made: list | None = None
    _work_dir: str | None = None
    _git_lock: threading.Lock | None = None
    _area_lock: threading.Lock | None = None

    def beginInstance(self) -> None:
        """Start the request with no repository and no working area; the first call that needs one makes it."""
        # Step 1: nothing is cloned or created until a tool call needs it
        self._git = None
        self._made = []
        self._work_dir = None
        self._git_lock = threading.Lock()
        self._area_lock = threading.Lock()

    def endInstance(self) -> None:
        """Delete this request's working area, whatever the request's outcome; a local repoPath is never touched."""
        # Step 1: release every repository this request opened, so no libgit2 handle (an open pack
        # file, on Windows) keeps its folder from being deleted; each release is guarded and logged
        self._git = None
        made, self._made = self._made or [], []
        for git in made:
            try:
                git.close()
            except Exception as e:
                warning(f'tool_git: could not release a repository of this request: {e}')

        # Step 2: the working area, if the request made one; a configured local path is not in it
        work_dir, self._work_dir = self._work_dir, None
        if not work_dir:
            return

        # Step 3: remove the folder and every clone in it; a failure is logged,
        # since ending the request must not fail on it
        try:
            _rmtree(work_dir)
        except Exception as e:
            warning(f'tool_git: could not delete the working area {work_dir}: {e}')

    def _new_wrapper(self) -> GitRepo:
        """A fresh wrapper with the configuration's credentials, kept so the end of the request releases it."""
        # Step 1: recorded before anything is bound to it, so a clone that fails half way is released too;
        # parallel calls may each record one, and a list append needs no lock
        git = self.IGlobal.new_repo()
        self._made.append(git)
        return git

    def _repo(self) -> GitRepo:
        """This request's repository: bound to the configured one on first use, or what clone/init made."""
        with self._git_lock:
            # Step 1: a request that already has its repository keeps it
            if self._git is None:
                # Step 2: a fresh wrapper, bound to the configured repository:
                # a remote URL is cloned into this request's working area
                git = self._new_wrapper()
                self.IGlobal.bind_configured(git, lambda: self._area_path(None, 'repo'))
                self._git = git
            return self._git

    def _area_path(self, path: Optional[str], default: str) -> str:
        """A folder inside this request's working area, made on first use: ``path``, or ``default`` when it is blank.

        Raises:
            ValueError: ``path`` is absolute or leads out of the working area.
        """
        # Step 1: the request's working area, created when something first goes into it. Its own
        # lock makes it once when parallel first calls race (two would leave one folder behind
        # that endInstance never deletes); not the repository's lock, which _repo already holds
        # when its binding reaches this method
        with self._area_lock:
            if self._work_dir is None:
                self._work_dir = tempfile.mkdtemp(prefix='rocketride_git_')
            area = os.path.realpath(self._work_dir)

        # Step 2: the folder, which must stay inside the area so deleting the area deletes it
        name = (path or '').strip() or default
        full = os.path.realpath(os.path.join(area, name))
        try:
            inside = not os.path.isabs(name) and os.path.commonpath([area, full]) == area and full != area
        except ValueError:
            inside = False
        if not inside:
            raise ValueError(
                f"path {name!r} must be a folder inside this request's working area, given as a relative name"
            )
        return full

    def _new_repo(self, make: Callable[[GitRepo], Dict[str, Any]]) -> Dict[str, Any]:
        """Run ``make`` on a fresh wrapper and make its repository this request's, replacing any before it.

        The wrapper it replaces stays open until the request ends: another
        call of the request may still be working on it.
        """
        # Step 1: clone or init with the configuration's credentials, into the working area
        git = self._new_wrapper()
        result = make(git)

        # Step 2: later calls of this request work on it
        with self._git_lock:
            self._git = git
        return result

    # ==================================================================
    # Group 1 — Repository
    # ==================================================================

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['url'],
            'properties': {
                'url': {'type': 'string', 'description': 'Remote URL to clone (HTTPS or SSH).'},
                'path': {
                    'type': 'string',
                    'description': (
                        "Folder to clone into, relative, inside this request's working area "
                        '(default: the repository name); it must not already contain a repo.'
                    ),
                },
                'branch': {
                    'type': 'string',
                    'description': 'Branch to check out after cloning (default: remote HEAD).',
                },
            },
        },
        description=(
            "Clone a remote git repository into this request's working area; later calls of this request work on "
            'it. Returns clone summary including the checked-out branch and HEAD SHA; a remote with no commits yet '
            'gives an empty clone, reported with empty: true and no SHA. The configured credentials are given only '
            "to the configured repository's host: a URL on another host is cloned without them." + _ONE_REQUEST
        ),
        is_write=True,
    )
    def clone(self, args: Dict[str, Any]) -> Any:
        """Clone a remote repository into this request's working area."""
        # Step 1: the folder, named after the repository unless the agent names one
        url = args['url']
        path = self._area_path(args.get('path'), _repo_name(url))

        # Step 2: clone it and make it this request's repository
        return self._new_repo(lambda git: git.clone(url=url, path=path, branch=args.get('branch') or None))

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': "Folder for the new repository, relative, inside this request's working area "
                    '(default: "repo"); it must be new or empty.',
                },
                'initial_branch': {'type': 'string', 'description': 'Name for the initial branch (default: "main").'},
            },
        },
        description=(
            "Initialise a new empty git repository, with no history and no remote, in this request's working area; "
            'later calls of this request work on it. A folder that already holds a repository or any file is '
            'refused: the configured repository is cloned into "repo", so give init another path when this '
            'request has used it.' + _ONE_REQUEST
        ),
        is_write=True,
    )
    def init(self, args: Dict[str, Any]) -> Any:
        """Initialise a new empty repository in this request's working area."""
        # Step 1: the folder, and the repository made in it as this request's
        path = self._area_path(args.get('path'), 'repo')
        return self._new_repo(lambda git: git.init(path=path, initial_branch=args.get('initial_branch') or 'main'))

    # ==================================================================
    # Group 2 — Status & Info
    # ==================================================================

    @_tool(
        input_schema={'type': 'object', 'properties': {}, 'required': []},
        description='Return the working-tree status: current branch, staged files, unstaged modifications, and untracked files.',
    )
    def status(self, args: Dict[str, Any]) -> Any:
        """Working-tree status."""
        return self._repo().status()

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'max_count': {
                    'type': 'integer',
                    'description': 'Maximum number of commits to return (1-200, default 20).',
                },
                'branch': {'type': 'string', 'description': 'Branch name to walk (default: current branch).'},
                'path': {'type': 'string', 'description': 'Filter commits to those that touch this path.'},
                'author': {'type': 'string', 'description': 'Filter commits by author name (substring match).'},
                'since': {'type': 'string', 'description': 'Show commits after this ISO-8601 date.'},
                'until': {'type': 'string', 'description': 'Show commits before this ISO-8601 date.'},
            },
        },
        description='Return commit history. Supports filtering by branch, file path, author name, and date range.',
    )
    def log(self, args: Dict[str, Any]) -> Any:
        """Commit history with optional filters."""
        return self._repo().log(
            max_count=optional_int(args, 'max_count', default=20, lo=1, hi=200, tool_name='log'),
            branch=args.get('branch') or None,
            path=args.get('path') or None,
            author=args.get('author') or None,
            since=args.get('since') or None,
            until=args.get('until') or None,
        )

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['ref'],
            'properties': {'ref': {'type': 'string', 'description': 'Commit SHA, branch name, or tag to inspect.'}},
        },
        description='Show full details of a single commit: metadata, diff patch, and file-change statistics.',
    )
    def show(self, args: Dict[str, Any]) -> Any:
        """Show full commit details."""
        return self._repo().show(ref=args['ref'])

    # ==================================================================
    # Group 3 — Diff & Inspection
    # ==================================================================

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'ref_a': {'type': 'string', 'description': 'First ref (branch, tag, SHA). Omit for working-tree diff.'},
                'ref_b': {
                    'type': 'string',
                    'description': 'Second ref. Only valid when ref_a is also set; omit for single-ref or working-tree diff.',
                },
                'path': {'type': 'string', 'description': 'Limit diff output to this file or directory.'},
                'staged': {'type': 'boolean', 'description': 'If true, diff the staged index against HEAD.'},
            },
        },
        description='Produce a unified diff. Can diff working tree vs HEAD, two refs, or the staged index vs HEAD.',
    )
    def diff(self, args: Dict[str, Any]) -> Any:
        """Unified diff."""
        # Step 1: a second ref needs a first; the diff runs on this request's repository
        ref_a = args.get('ref_a') or None
        ref_b = args.get('ref_b') or None
        if ref_b and not ref_a:
            raise ValueError('ref_b requires ref_a to be set')
        return self._repo().diff(
            ref_a=ref_a,
            ref_b=ref_b,
            path=args.get('path') or None,
            staged=optional_bool(args, 'staged', default=False, tool_name='diff'),
        )

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['path'],
            'properties': {
                'path': {'type': 'string', 'description': 'Repo-relative path to the file.'},
                'ref': {'type': 'string', 'description': 'Commit or branch to blame at (default: HEAD).'},
            },
        },
        description='Return per-line blame for a file: which commit and author last modified each line.',
    )
    def blame(self, args: Dict[str, Any]) -> Any:
        """Per-line blame."""
        return self._repo().blame(path=args['path'], ref=args.get('ref') or None)

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['path', 'ref'],
            'properties': {
                'path': {'type': 'string', 'description': 'Repo-relative path to the file.'},
                'ref': _REF_PROP,
            },
        },
        description='Return the raw content of a file at a specific commit or ref.',
    )
    def file_at(self, args: Dict[str, Any]) -> Any:
        """File content at a specific ref."""
        return self._repo().file_at(path=args['path'], ref=args['ref'])

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['path', 'content'],
            'properties': {
                'path': {'type': 'string', 'description': 'Repo-relative path to write (e.g. "README.md").'},
                'content': {'type': 'string', 'description': 'Full text content to write to the file.'},
            },
        },
        description=(
            'Write text content to a file in the working tree (creates or overwrites). Call stage then commit after '
            'writing to save the change.' + _ONE_REQUEST
        ),
        is_write=True,
    )
    def write_file(self, args: Dict[str, Any]) -> Any:
        """Write text content to a file in the working tree."""
        return self._repo().write_file(path=args['path'], content=args['content'])

    # ==================================================================
    # Group 4 — Staging & Commits
    # ==================================================================

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['paths'],
            'properties': {
                'paths': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'description': 'List of repo-relative file paths to stage.',
                },
            },
        },
        description='Stage files for the next commit (equivalent to git add). Deleted files are removed from the index.',
        is_write=True,
    )
    def stage(self, args: Dict[str, Any]) -> Any:
        """Stage files for the next commit."""
        # Step 1: a non-empty list of paths, staged in this request's repository
        paths = args.get('paths')
        if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not p for p in paths):
            raise ValueError('paths must be a non-empty list of non-empty strings')
        return self._repo().stage(paths=paths)

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['message'],
            'properties': {
                'message': {'type': 'string', 'description': 'Commit message.'},
                'author_name': {'type': 'string', 'description': 'Author name (falls back to repo config).'},
                'author_email': {'type': 'string', 'description': 'Author email (falls back to repo config).'},
            },
        },
        description='Create a commit from the current staged index.' + _ONE_REQUEST,
        is_write=True,
    )
    def commit(self, args: Dict[str, Any]) -> Any:
        """Create a commit from the staged index."""
        return self._repo().commit(
            message=args['message'],
            author_name=args.get('author_name') or '',
            author_email=args.get('author_email') or '',
        )

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['op'],
            'properties': {
                'op': {'type': 'string', 'enum': ['push', 'pop', 'list', 'drop'], 'description': 'Stash operation.'},
                'message': {'type': 'string', 'description': 'Optional label for the stash entry (push only).'},
                'index': {'type': 'integer', 'description': 'Stash index to pop or drop (default 0).'},
            },
        },
        description='Manage the git stash. Operations: push, pop, list, drop.',
        # op='list' is read-only; everything else mutates state.
        is_write=lambda a: (a.get('op') or 'push').lower() != 'list',
    )
    def stash(self, args: Dict[str, Any]) -> Any:
        """Manage stash entries (push/pop/list/drop)."""
        return self._repo().stash(
            op=args.get('op') or 'push',
            message=args.get('message') or '',
            index=args.get('index', 0),
        )

    # ==================================================================
    # Group 5 — Branches
    # ==================================================================

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'remote': {'type': 'boolean', 'description': 'If true, include remote-tracking branches.'},
                'all_branches': {'type': 'boolean', 'description': 'If true, include both local and remote branches.'},
            },
        },
        description='List local branches, and optionally remote-tracking branches.',
    )
    def branch_list(self, args: Dict[str, Any]) -> Any:
        """List branches."""
        return self._repo().branch_list(
            remote=optional_bool(args, 'remote', default=False, tool_name='branch_list'),
            all_branches=optional_bool(args, 'all_branches', default=False, tool_name='branch_list'),
        )

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['name'],
            'properties': {
                'name': {'type': 'string', 'description': 'Name for the new branch.'},
                'from_ref': {'type': 'string', 'description': 'Branch, tag, or SHA to branch from (default: HEAD).'},
            },
        },
        description='Create a new branch, optionally from a specific ref.',
        is_write=True,
    )
    def branch_create(self, args: Dict[str, Any]) -> Any:
        """Create a new branch."""
        return self._repo().branch_create(name=args['name'], from_ref=args.get('from_ref') or None)

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['branch'],
            'properties': {'branch': {'type': 'string', 'description': 'Name of the branch to check out.'}},
        },
        description='Check out an existing local branch.',
        is_write=True,
    )
    def checkout(self, args: Dict[str, Any]) -> Any:
        """Check out an existing branch."""
        return self._repo().checkout(branch=args['branch'])

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['name'],
            'properties': {
                'name': {'type': 'string', 'description': 'Branch name to delete.'},
                'force': {
                    'type': 'boolean',
                    'description': 'If true, force-delete the branch even if unmerged. Blocked when safeMode=true.',
                },
            },
        },
        description='Delete a branch. Normal deletion is always allowed. Force deletion (force=true) is blocked when safeMode=true.',
        is_write=True,
    )
    def branch_delete(self, args: Dict[str, Any]) -> Any:
        """Delete a branch."""
        return self._repo().branch_delete(
            name=args['name'],
            force=optional_bool(args, 'force', default=False, tool_name='branch_delete'),
            safe_mode=self.settings.safeMode,
        )

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['branch'],
            'properties': {
                'branch': {'type': 'string', 'description': 'Name of the branch to merge into the current branch.'},
            },
        },
        description=(
            'Merge a branch into the current branch. A merge that would change the repository requires a clean working '
            'tree. Fast-forwards if possible, otherwise creates a merge commit. Raises on conflicts.'
        ),
        is_write=True,
    )
    def merge(self, args: Dict[str, Any]) -> Any:
        """Merge a branch into the current branch."""
        return self._repo().merge(branch=args['branch'])

    # ==================================================================
    # Group 6 — Remote
    # ==================================================================

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'remote': {'type': 'string', 'description': 'Remote name (default: "origin").'},
                'branch': {'type': 'string', 'description': 'Specific branch to fetch (default: all refs).'},
            },
        },
        description='Fetch updates from a remote without merging.',
        is_write=True,
    )
    def fetch(self, args: Dict[str, Any]) -> Any:
        """Fetch from a remote."""
        return self._repo().fetch(remote=args.get('remote') or 'origin', branch=args.get('branch') or None)

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'remote': {'type': 'string', 'description': 'Remote name (default: "origin").'},
                'branch': {'type': 'string', 'description': 'Branch to pull (default: current branch).'},
            },
        },
        description='Fetch from a remote and fast-forward merge the current branch.',
        is_write=True,
    )
    def pull(self, args: Dict[str, Any]) -> Any:
        """Fetch then fast-forward merge."""
        return self._repo().pull(remote=args.get('remote') or 'origin', branch=args.get('branch') or None)

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'remote': {'type': 'string', 'description': 'Remote name (default: "origin").'},
                'branch': {'type': 'string', 'description': 'Branch to push (default: current branch).'},
                'force': {'type': 'boolean', 'description': 'Force-push. Blocked when safeMode=true.'},
            },
        },
        description=(
            'Push the current (or specified) branch to a remote. Force-push is blocked unless safeMode=false. '
            'A branch the remote refuses (a hook, a protected branch) fails the call with the reason it gave. '
            'Pushing is how work done in a working tree this request cloned outlives the request. A repository '
            'init made has no remote, so push cannot preserve its work.'
        ),
        is_write=True,
    )
    def push(self, args: Dict[str, Any]) -> Any:
        """Push to a remote."""
        return self._repo().push(
            remote=args.get('remote') or 'origin',
            branch=args.get('branch') or None,
            force=optional_bool(args, 'force', default=False, tool_name='push'),
            safe_mode=self.settings.safeMode,
        )

    # ==================================================================
    # Group 7 — Search
    # ==================================================================

    @_tool(
        input_schema={
            'type': 'object',
            'required': ['pattern'],
            'properties': {
                'pattern': {'type': 'string', 'description': 'Regular expression to search for.'},
                'ref': {'type': 'string', 'description': 'Commit or branch to search (default: HEAD).'},
                'path': {'type': 'string', 'description': 'Limit search to files under this path prefix.'},
                'ignore_case': {'type': 'boolean', 'description': 'Case-insensitive matching (default: false).'},
                'max_results': {
                    'type': 'integer',
                    'description': 'Maximum number of matches to return (1-10000, default 1000). Search stops once this many hits are collected.',
                },
            },
        },
        description='Search tracked file contents for a regex pattern. Returns file, line number, and matching line for each hit. Capped at max_results hits to keep responses bounded.',
    )
    def grep(self, args: Dict[str, Any]) -> Any:
        """Regex search across tracked files."""
        return self._repo().grep(
            pattern=args['pattern'],
            ref=args.get('ref') or None,
            path=args.get('path') or None,
            ignore_case=optional_bool(args, 'ignore_case', default=False, tool_name='grep'),
            max_results=optional_int(args, 'max_results', default=1000, lo=1, hi=10000, tool_name='grep'),
        )

    @_tool(
        input_schema={
            'type': 'object',
            'required': [],
            'properties': {
                'path': {'type': 'string', 'description': 'Only list files under this path prefix.'},
                'untracked': {'type': 'boolean', 'description': 'If true, also return untracked files.'},
            },
        },
        description='List all tracked files in the repository, optionally filtered by path prefix.',
    )
    def ls_files(self, args: Dict[str, Any]) -> Any:
        """List tracked files."""
        return self._repo().ls_files(
            path=args.get('path') or None,
            untracked=optional_bool(args, 'untracked', default=False, tool_name='ls_files'),
        )
