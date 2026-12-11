"""
Tests for tool_git.

Unit tests mock pygit2 and run without any git binary or real repository.
Merge-safety integration tests create isolated temporary repositories. The optional
read-only smoke tests can also inspect a repository supplied through:

    export GIT_TEST_REPO_PATH=/path/to/some/local/repo
    pytest nodes/test/tool_git/test_tools.py -v

Only those optional smoke tests are skipped when the variable is unset.
"""

from __future__ import annotations

import contextlib
import datetime
import importlib.util
import os
import re
import socket
import ssl
import stat
import runpy
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, create_autospec, patch

import pytest

# ---------------------------------------------------------------------------
# Stub out pygit2 so git_repo.py can be imported without the native library
# ---------------------------------------------------------------------------

_pygit2_stub = MagicMock()
_pygit2_stub.GIT_SORT_TIME = 4
_pygit2_stub.GIT_OBJ_COMMIT = 1
_pygit2_stub.GIT_OBJ_TREE = 2
_pygit2_stub.GIT_OBJ_BLOB = 3
_pygit2_stub.GIT_OBJ_TAG = 4
_pygit2_stub.GIT_STATUS_INDEX_NEW = 1
_pygit2_stub.GIT_STATUS_INDEX_MODIFIED = 2
_pygit2_stub.GIT_STATUS_INDEX_DELETED = 4
_pygit2_stub.GIT_STATUS_INDEX_RENAMED = 8
_pygit2_stub.GIT_STATUS_INDEX_TYPECHANGE = 16
_pygit2_stub.GIT_STATUS_WT_MODIFIED = 256
_pygit2_stub.GIT_STATUS_WT_DELETED = 512
_pygit2_stub.GIT_STATUS_WT_TYPECHANGE = 1024
_pygit2_stub.GIT_STATUS_WT_RENAMED = 2048
_pygit2_stub.GIT_STATUS_WT_NEW = 128
_pygit2_stub.GIT_MERGE_ANALYSIS_UP_TO_DATE = 2
_pygit2_stub.GIT_MERGE_ANALYSIS_FASTFORWARD = 4
_pygit2_stub.GIT_MERGE_ANALYSIS_NORMAL = 8
# Distinct class — using bare Exception would make `except pygit2.GitError`
# in IInstance._dispatch swallow KeyError/ValueError in tests.
_pygit2_stub.GitError = type('GitError', (Exception,), {})
_pygit2_stub.RemoteCallbacks = object
_pygit2_stub.Signature = MagicMock()

# Stand-ins for the two engine modules tool_git needs while it loads:
#   - engLib: the C++ engine binding, only built into the engine runtime;
#     without the engine, `import rocketlib` needs it.
#   - depends: git_repo.py calls depends() at import to install pygit2, which
#     these tests stub; the stand-in makes that call a no-op.
# They are in sys.modules only for the import below. Afterwards sys.modules
# holds what it held before (under the engine, the real modules), so later
# tests still install and load packages through the real depends().
_englib_stub = MagicMock()
_depends_stub = ModuleType('depends')
_depends_stub.depends = lambda *args, **kwargs: None

_ai_common_stub = MagicMock()
_ai_stub = MagicMock()
_ai_stub.common = _ai_common_stub

# Make rocketlib importable from this test by adding its lib path to sys.path,
# then patch tool_git's other (still-stubbed) sibling modules.
_rocketlib_lib = Path(__file__).resolve().parents[3] / 'packages' / 'server' / 'engine-lib' / 'rocketlib-python' / 'lib'
sys.path.insert(0, str(_rocketlib_lib))

# Load only the lightweight production utility modules used by tool_git. Importing
# ai.common.utils normally would also import optional image, HTTP, and LangChain
# dependencies that are unrelated to these unit tests.
_utils_dir = Path(__file__).resolve().parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils'
_tool_args = runpy.run_path(str(_utils_dir / 'tool_args.py'))
_config_utils = runpy.run_path(str(_utils_dir / 'config_utils.py'))
_ai_utils_stub = ModuleType('ai.common.utils')
for _name in ('normalize_tool_input', 'optional_bool', 'optional_int', 'validate_tool_input_schema'):
    setattr(_ai_utils_stub, _name, _tool_args[_name])
_ai_utils_stub.parse_bool = _config_utils['parse_bool']

_src = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_git'
sys.path.insert(0, str(_src.parent))


def _load_tool_git() -> SimpleNamespace:
    """Import tool_git's modules against the stand-ins and leave sys.modules exactly as it was.

    patch.dict puts back every entry it found and removes every entry added under it, so the stand-ins
    and every module built against them (tool_git and its submodules, a rocketlib bound to the engLib
    stand-in) are gone from sys.modules when the load ends. A tool_git already registered, such as the
    real package another test imported, is set aside for the load: otherwise the import would hand back
    that real module instead of building one against the stand-ins, or attach the stub-built submodules
    to the real package as attributes.

    Returns:
        SimpleNamespace: the loaded modules, as ``git_repo``, ``IGlobal`` and ``IInstance``.
    """
    stand_ins = {
        'engLib': _englib_stub,
        'depends': _depends_stub,
        'pygit2': _pygit2_stub,
        'pygit2.credentials': _pygit2_stub,
        'ai': _ai_stub,
        'ai.common': _ai_common_stub,
        'ai.common.utils': _ai_utils_stub,
    }
    with patch.dict(sys.modules, stand_ins):
        for name in [name for name in sys.modules if name == 'tool_git' or name.startswith('tool_git.')]:
            del sys.modules[name]
        return SimpleNamespace(
            git_repo=importlib.import_module('tool_git.git_repo'),
            IGlobal=importlib.import_module('tool_git.IGlobal'),
            IInstance=importlib.import_module('tool_git.IInstance'),
        )


_tool_git = _load_tool_git()
GitError = _tool_git.git_repo.GitError
GitRepo = _tool_git.git_repo.GitRepo
_GIT_MERGE_ANALYSIS_FASTFORWARD = _tool_git.git_repo._GIT_MERGE_ANALYSIS_FASTFORWARD
_GIT_MERGE_ANALYSIS_NORMAL = _tool_git.git_repo._GIT_MERGE_ANALYSIS_NORMAL
_GIT_MERGE_ANALYSIS_UP_TO_DATE = _tool_git.git_repo._GIT_MERGE_ANALYSIS_UP_TO_DATE
_GIT_RESET_HARD = _tool_git.git_repo._GIT_RESET_HARD
_GIT_STATUS_INDEX_MODIFIED = _tool_git.git_repo._GIT_STATUS_INDEX_MODIFIED
_GIT_STATUS_WT_MODIFIED = _tool_git.git_repo._GIT_STATUS_WT_MODIFIED
_GIT_STATUS_WT_NEW = _tool_git.git_repo._GIT_STATUS_WT_NEW
_conflict_path = _tool_git.git_repo._conflict_path
_filter_diff_by_path = _tool_git.git_repo._filter_diff_by_path
IGlobal = _tool_git.IGlobal.IGlobal
IInstance = _tool_git.IInstance.IInstance


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_instance() -> IInstance:
    """Create an IInstance whose request repository is a spec-matched GitRepo mock, bypassing __init__.

    Binds call settings with readOnlyMode off so dispatch tests for write
    tools exercise the call path. Read-only-mode behavior is covered separately
    in TestReadOnlyMode.
    """
    inst = IInstance.__new__(IInstance)
    inst.IGlobal = MagicMock()
    inst._git = create_autospec(GitRepo, instance=True, spec_set=True)
    inst._git_lock = threading.Lock()
    inst._settings = SimpleNamespace(safeMode=True, readOnlyMode=False)
    return inst


def _invoke(inst: IInstance, tool_name: str, args: Optional[Dict[str, Any]] = None) -> Any:
    """Call the @_tool-decorated method directly and return its result.

    Tool name = method name (no ``git.`` prefix). Accepts the legacy ``git.X``
    form too so historical assertions keep working — strips the prefix.
    The framework's IInstanceBase.invoke chain isn't exercised here; we test
    each tool method as a unit.
    """
    if args is None:
        args = {}
    if tool_name.startswith('git.'):
        tool_name = tool_name[len('git.') :]
    method = getattr(inst, tool_name)
    return method(args)


def _ok(result: Any) -> Any:
    """Assert the result has no 'error' key and return it.

    Methods now return Python objects directly (the framework JSON-encodes
    them downstream), so JSON parsing is no longer needed.
    """
    if isinstance(result, dict):
        assert 'error' not in result, f'Unexpected error: {result["error"]}'
    return result


def _err(result: Any) -> str:
    """Assert the result is a dict with an 'error' key and return the message."""
    assert isinstance(result, dict), f'Expected error dict but got: {type(result).__name__}: {result!r}'
    assert 'error' in result, f'Expected error but got: {result}'
    return result['error']


# ---------------------------------------------------------------------------
# tool.query
# ---------------------------------------------------------------------------


class TestToolQuery(unittest.TestCase):
    """Tests that the framework can discover every @_tool-decorated method."""

    # Every @_tool method on IInstance, in declaration order. If you add or
    # remove a tool, update this list.
    _EXPECTED_TOOLS = (
        'clone',
        'init',
        'status',
        'log',
        'show',
        'diff',
        'blame',
        'file_at',
        'write_file',
        'stage',
        'commit',
        'stash',
        'branch_list',
        'branch_create',
        'checkout',
        'branch_delete',
        'merge',
        'fetch',
        'pull',
        'push',
        'grep',
        'ls_files',
    )

    def test_every_tool_has_meta(self) -> None:
        """Every public method on IInstance should carry __tool_meta__ for framework discovery."""
        for name in self._EXPECTED_TOOLS:
            method = getattr(IInstance, name, None)
            self.assertIsNotNone(method, f'IInstance.{name} not defined')
            self.assertTrue(
                hasattr(method, '__tool_meta__'),
                f'IInstance.{name} is missing __tool_meta__ (forgot @_tool?)',
            )

    def test_tool_meta_exposes_input_schema_and_description(self) -> None:
        """__tool_meta__ should carry both an input_schema dict and a non-empty description."""
        for name in self._EXPECTED_TOOLS:
            meta = getattr(IInstance, name).__tool_meta__
            self.assertIsInstance(meta['input_schema'], dict, f'{name}: input_schema not a dict')
            self.assertEqual(meta['input_schema'].get('type'), 'object', f'{name}: schema type != object')
            self.assertIsInstance(meta['description'], str, f'{name}: description not a string')
            self.assertGreater(len(meta['description']), 10, f'{name}: description too short')

    def test_merge_tool_description_discloses_clean_worktree_requirement(self) -> None:
        """The agent-facing merge contract tells callers how to avoid a rejected operation."""
        description = IInstance.merge.__tool_meta__['description']
        self.assertIn('requires a clean working tree', description)

    def test_no_legacy_dispatcher_attributes(self) -> None:
        """The old custom-dispatch surface (_TOOLS, _dispatch, _call, ...) is gone."""
        for legacy in ('_TOOLS', '_TOOL_MAP', '_WRITE_TOOLS', '_dispatch', '_call'):
            self.assertFalse(
                hasattr(IInstance, legacy),
                f'IInstance still has legacy attribute {legacy!r}',
            )


# ---------------------------------------------------------------------------
# Unit tests — IInstance routing via invoke()
# ---------------------------------------------------------------------------


class TestIInstanceStatus(unittest.TestCase):
    """Tests for git.status dispatch."""

    def test_status_returns_ok(self) -> None:
        """git.status returns branch and clean flag from the mocked repo."""
        inst = _make_instance()
        inst._git.status.return_value = {
            'branch': 'main',
            'staged': [],
            'unstaged': [],
            'untracked': [],
            'clean': True,
        }
        result = _ok(_invoke(inst, 'git.status'))
        self.assertEqual(result['branch'], 'main')
        self.assertTrue(result['clean'])

    def test_status_no_repo_returns_error(self) -> None:
        """git.status returns an error JSON when no repo is loaded (no repoPath, no clone or init yet)."""
        inst = _make_instance()
        inst._git = GitRepo(repo_path='')
        msg = _err(_invoke(inst, 'git.status'))
        self.assertIn('No repository loaded', msg)


class TestIInstanceLog(unittest.TestCase):
    """Tests for git.log dispatch."""

    def test_log_passes_defaults(self) -> None:
        """git.log uses max_count=20 and all-None filters when no args are given."""
        inst = _make_instance()
        inst._git.log.return_value = []
        _invoke(inst, 'git.log')
        inst._git.log.assert_called_once_with(
            max_count=20,
            branch=None,
            path=None,
            author=None,
            since=None,
            until=None,
        )

    def test_log_passes_custom_params(self) -> None:
        """git.log forwards max_count, branch, and author when supplied."""
        inst = _make_instance()
        inst._git.log.return_value = [{'sha': 'abc'}]
        _ok(_invoke(inst, 'git.log', {'max_count': 5, 'branch': 'develop', 'author': 'Alice'}))
        inst._git.log.assert_called_once_with(
            max_count=5,
            branch='develop',
            path=None,
            author='Alice',
            since=None,
            until=None,
        )


class TestIInstanceShow(unittest.TestCase):
    """Tests for git.show dispatch."""

    def test_show_requires_ref(self) -> None:
        """git.show returns a missing-parameter error when ref is omitted."""
        inst = _make_instance()
        msg = _err(_invoke(inst, 'git.show', {}))
        self.assertIn('Missing required parameter', msg)

    def test_show_returns_commit(self) -> None:
        """git.show forwards the ref and returns the mocked commit dict."""
        inst = _make_instance()
        inst._git.show.return_value = {
            'sha': 'deadbeef',
            'message': 'fix: something',
            'diff': '',
            'stats': {'files_changed': 1, 'insertions': 5, 'deletions': 2},
        }
        result = _ok(_invoke(inst, 'git.show', {'ref': 'HEAD'}))
        inst._git.show.assert_called_once_with(ref='HEAD')
        self.assertEqual(result['sha'], 'deadbeef')


class TestIInstanceStage(unittest.TestCase):
    """Tests for git.stage dispatch."""

    def test_stage_requires_paths(self) -> None:
        """git.stage returns a validation error when paths is empty."""
        inst = _make_instance()
        msg = _err(_invoke(inst, 'git.stage', {'paths': []}))
        self.assertIn('non-empty', msg)

    def test_stage_forwards_paths(self) -> None:
        """git.stage passes the paths list through to GitRepo.stage."""
        inst = _make_instance()
        inst._git.stage.return_value = {'staged': ['a.py'], 'count': 1}
        result = _ok(_invoke(inst, 'git.stage', {'paths': ['a.py']}))
        self.assertEqual(result['count'], 1)
        inst._git.stage.assert_called_once_with(paths=['a.py'])


class TestIInstanceCommit(unittest.TestCase):
    """Tests for git.commit dispatch."""

    def test_commit_returns_sha(self) -> None:
        """git.commit returns the SHA from the mocked repo."""
        inst = _make_instance()
        inst._git.commit.return_value = {
            'sha': 'deadbeef',
            'short_sha': 'deadbeef',
            'message': 'test',
            'author': 'Agent',
        }
        result = _ok(_invoke(inst, 'git.commit', {'message': 'test'}))
        self.assertEqual(result['sha'], 'deadbeef')
        inst._git.commit.assert_called_once_with(message='test', author_name='', author_email='')

    def test_commit_forwards_author(self) -> None:
        """git.commit passes author_name and author_email through to GitRepo.commit."""
        inst = _make_instance()
        inst._git.commit.return_value = {'sha': 'abc', 'short_sha': 'abc', 'message': 'x', 'author': 'Bob'}
        _invoke(inst, 'git.commit', {'message': 'feat: x', 'author_name': 'Bob', 'author_email': 'bob@x.com'})
        inst._git.commit.assert_called_once_with(message='feat: x', author_name='Bob', author_email='bob@x.com')


class TestIInstanceStash(unittest.TestCase):
    """Tests for git.stash dispatch."""

    def test_stash_push(self) -> None:
        """git.stash push returns 'stashed' status."""
        inst = _make_instance()
        inst._git.stash.return_value = {'status': 'stashed', 'sha': 'abc', 'message': 'x'}
        result = _ok(_invoke(inst, 'git.stash', {'op': 'push'}))
        self.assertEqual(result['status'], 'stashed')

    def test_stash_list(self) -> None:
        """git.stash list returns stash count from the mocked repo."""
        inst = _make_instance()
        inst._git.stash.return_value = {'stashes': [], 'count': 0}
        result = _ok(_invoke(inst, 'git.stash', {'op': 'list'}))
        self.assertEqual(result['count'], 0)


class TestIInstanceBranch(unittest.TestCase):
    """Tests for branch management dispatch (list, create, checkout, delete, merge)."""

    def test_branch_list(self) -> None:
        """git.branch_list returns local branches with remote=False by default."""
        inst = _make_instance()
        inst._git.branch_list.return_value = {
            'local': [{'name': 'main', 'current': True}],
        }
        result = _ok(_invoke(inst, 'git.branch_list'))
        self.assertEqual(result['local'][0]['name'], 'main')
        inst._git.branch_list.assert_called_once_with(remote=False, all_branches=False)

    def test_branch_list_remote_flag(self) -> None:
        """git.branch_list forwards remote=True when requested."""
        inst = _make_instance()
        inst._git.branch_list.return_value = {'local': [], 'remote': ['origin/main']}
        _invoke(inst, 'git.branch_list', {'remote': True})
        inst._git.branch_list.assert_called_once_with(remote=True, all_branches=False)

    def test_branch_create(self) -> None:
        """git.branch_create creates a branch from HEAD when from_ref is omitted."""
        inst = _make_instance()
        inst._git.branch_create.return_value = {'name': 'feat/x', 'sha': 'abc123'}
        result = _ok(_invoke(inst, 'git.branch_create', {'name': 'feat/x'}))
        self.assertEqual(result['name'], 'feat/x')
        inst._git.branch_create.assert_called_once_with(name='feat/x', from_ref=None)

    def test_branch_create_from_ref(self) -> None:
        """git.branch_create forwards the from_ref argument."""
        inst = _make_instance()
        inst._git.branch_create.return_value = {'name': 'feat/y', 'sha': 'def456'}
        _invoke(inst, 'git.branch_create', {'name': 'feat/y', 'from_ref': 'develop'})
        inst._git.branch_create.assert_called_once_with(name='feat/y', from_ref='develop')

    def test_branch_create_missing_name_raises(self) -> None:
        """git.branch_create returns a missing-parameter error when name is absent."""
        inst = _make_instance()
        msg = _err(_invoke(inst, 'git.branch_create', {}))
        self.assertIn('Missing required parameter', msg)

    def test_checkout(self) -> None:
        """git.checkout returns the checked-out branch name."""
        inst = _make_instance()
        inst._git.checkout.return_value = {'branch': 'feat/x', 'sha': 'abc123'}
        result = _ok(_invoke(inst, 'git.checkout', {'branch': 'feat/x'}))
        self.assertEqual(result['branch'], 'feat/x')

    def test_branch_delete(self) -> None:
        """git.branch_delete forwards name and force flag to GitRepo.branch_delete."""
        inst = _make_instance()
        inst._git.branch_delete.return_value = {'deleted': 'old-branch'}
        result = _ok(_invoke(inst, 'git.branch_delete', {'name': 'old-branch', 'force': True}))
        self.assertEqual(result['deleted'], 'old-branch')
        inst._git.branch_delete.assert_called_once_with(name='old-branch', force=True, safe_mode=True)

    def test_merge(self) -> None:
        """git.merge returns the merge status from the mocked repo."""
        inst = _make_instance()
        inst._git.merge.return_value = {'status': 'fast_forwarded', 'branch': 'feat/x', 'sha': 'abc'}
        result = _ok(_invoke(inst, 'git.merge', {'branch': 'feat/x'}))
        self.assertEqual(result['status'], 'fast_forwarded')


class TestIInstanceRemote(unittest.TestCase):
    """Tests for remote operations dispatch (fetch, push, pull)."""

    def test_fetch_defaults(self) -> None:
        """git.fetch uses origin and no branch filter by default."""
        inst = _make_instance()
        inst._git.fetch.return_value = {
            'remote': 'origin',
            'received_objects': 0,
            'indexed_objects': 0,
            'total_deltas': 0,
        }
        _invoke(inst, 'git.fetch')
        inst._git.fetch.assert_called_once_with(remote='origin', branch=None)

    def test_fetch_custom_remote(self) -> None:
        """git.fetch forwards a custom remote and branch."""
        inst = _make_instance()
        inst._git.fetch.return_value = {
            'remote': 'upstream',
            'received_objects': 3,
            'indexed_objects': 3,
            'total_deltas': 0,
        }
        _invoke(inst, 'git.fetch', {'remote': 'upstream', 'branch': 'main'})
        inst._git.fetch.assert_called_once_with(remote='upstream', branch='main')

    def test_push_defaults(self) -> None:
        """git.push uses origin and force=False when no args are given."""
        inst = _make_instance()
        inst._git.push.return_value = {
            'remote': 'origin',
            'branch': 'main',
            'status': 'pushed',
        }
        _invoke(inst, 'git.push')
        inst._git.push.assert_called_once_with(remote='origin', branch=None, force=False, safe_mode=True)

    def test_push_force_flag(self) -> None:
        """git.push forwards force=True to GitRepo.push."""
        inst = _make_instance()
        inst._git.push.return_value = {'remote': 'origin', 'branch': 'main', 'status': 'pushed'}
        _invoke(inst, 'git.push', {'force': True})
        inst._git.push.assert_called_once_with(remote='origin', branch=None, force=True, safe_mode=True)

    def test_pull_passes_remote(self) -> None:
        """git.pull forwards a custom remote to GitRepo.pull."""
        inst = _make_instance()
        inst._git.pull.return_value = {'merge': 'fast_forwarded'}
        _invoke(inst, 'git.pull', {'remote': 'upstream'})
        inst._git.pull.assert_called_once_with(remote='upstream', branch=None)


class TestIInstanceDiff(unittest.TestCase):
    """Tests for diff and inspection dispatch (diff, blame, file_at, write_file)."""

    def test_diff_staged_flag(self) -> None:
        """git.diff forwards staged=True to GitRepo.diff."""
        inst = _make_instance()
        inst._git.diff.return_value = {'patch': '', 'files_changed': 0, 'insertions': 0, 'deletions': 0}
        _invoke(inst, 'git.diff', {'staged': True})
        inst._git.diff.assert_called_once_with(ref_a=None, ref_b=None, path=None, staged=True)

    def test_diff_two_refs(self) -> None:
        """git.diff forwards ref_a and ref_b when both are supplied."""
        inst = _make_instance()
        inst._git.diff.return_value = {
            'patch': '--- a\n+++ b\n',
            'files_changed': 1,
            'insertions': 1,
            'deletions': 0,
        }
        _invoke(inst, 'git.diff', {'ref_a': 'main', 'ref_b': 'feat/x'})
        inst._git.diff.assert_called_once_with(ref_a='main', ref_b='feat/x', path=None, staged=False)

    def test_blame_forwards_args(self) -> None:
        """git.blame forwards path and ref and returns per-line attribution."""
        inst = _make_instance()
        inst._git.blame.return_value = [
            {'line': 1, 'content': 'x = 1', 'sha': 'abc', 'author': 'Alice', 'date': '2026-01-01T00:00:00+00:00'}
        ]
        result = _ok(_invoke(inst, 'git.blame', {'path': 'foo.py', 'ref': 'HEAD'}))
        self.assertEqual(result[0]['author'], 'Alice')
        inst._git.blame.assert_called_once_with(path='foo.py', ref='HEAD')

    def test_file_at_forwards_args(self) -> None:
        """git.file_at returns file content at the specified ref."""
        inst = _make_instance()
        inst._git.file_at.return_value = {
            'path': 'README.md',
            'ref': 'HEAD',
            'sha': 'abc',
            'size': 10,
            'content': '# Hello',
        }
        result = _ok(_invoke(inst, 'git.file_at', {'path': 'README.md', 'ref': 'HEAD'}))
        self.assertEqual(result['content'], '# Hello')

    def test_write_file_forwards_args(self) -> None:
        """git.write_file writes content and returns the written status."""
        inst = _make_instance()
        inst._git.write_file.return_value = {'path': 'README.md', 'size': 7, 'status': 'written'}
        result = _ok(_invoke(inst, 'git.write_file', {'path': 'README.md', 'content': '# Hello'}))
        self.assertEqual(result['status'], 'written')
        inst._git.write_file.assert_called_once_with(path='README.md', content='# Hello')


class TestIInstanceSearch(unittest.TestCase):
    """Tests for search dispatch (grep, ls_files)."""

    def test_grep_forwards_args(self) -> None:
        """git.grep forwards pattern and returns matching lines."""
        inst = _make_instance()
        inst._git.grep.return_value = [{'file': 'foo.py', 'line': 1, 'content': 'hello world'}]
        result = _ok(_invoke(inst, 'git.grep', {'pattern': 'hello'}))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['file'], 'foo.py')
        inst._git.grep.assert_called_once_with(
            pattern='hello', ref=None, path=None, ignore_case=False, max_results=1000
        )

    def test_grep_case_insensitive(self) -> None:
        """git.grep forwards ignore_case=True and path prefix."""
        inst = _make_instance()
        inst._git.grep.return_value = []
        _invoke(inst, 'git.grep', {'pattern': 'TODO', 'ignore_case': True, 'path': 'src/'})
        inst._git.grep.assert_called_once_with(
            pattern='TODO', ref=None, path='src/', ignore_case=True, max_results=1000
        )

    def test_grep_max_results_forwarded(self) -> None:
        """git.grep forwards a custom max_results value."""
        inst = _make_instance()
        inst._git.grep.return_value = []
        _invoke(inst, 'git.grep', {'pattern': 'x', 'max_results': 50})
        inst._git.grep.assert_called_once_with(pattern='x', ref=None, path=None, ignore_case=False, max_results=50)

    def test_grep_max_results_out_of_range(self) -> None:
        """git.grep returns an error when max_results is outside [1, 10000]."""
        inst = _make_instance()
        msg = _err(_invoke(inst, 'git.grep', {'pattern': 'x', 'max_results': 0}))
        self.assertIn('between 1 and 10000', msg)

    def test_ls_files_defaults(self) -> None:
        """git.ls_files lists tracked files with untracked=False by default."""
        inst = _make_instance()
        inst._git.ls_files.return_value = {'tracked': ['a.py'], 'count': 1}
        result = _ok(_invoke(inst, 'git.ls_files'))
        self.assertEqual(result['count'], 1)
        inst._git.ls_files.assert_called_once_with(path=None, untracked=False)

    def test_ls_files_with_untracked(self) -> None:
        """git.ls_files forwards untracked=True to include untracked files."""
        inst = _make_instance()
        inst._git.ls_files.return_value = {'tracked': ['a.py'], 'count': 1, 'untracked': ['b.py']}
        _invoke(inst, 'git.ls_files', {'untracked': True})
        inst._git.ls_files.assert_called_once_with(path=None, untracked=True)


class TestReadOnlyMode(unittest.TestCase):
    """Verify readOnlyMode blocks every mutating tool at dispatch and lets reads through."""

    def _make_readonly_instance(self) -> IInstance:
        """Build an IInstance whose call settings have readOnlyMode on."""
        inst = IInstance.__new__(IInstance)
        inst.IGlobal = MagicMock()
        # Plain MagicMock (no spec_set): the read-only gate is the call's setting, not the repo's.
        inst._git = MagicMock()
        inst._git_lock = threading.Lock()
        inst._settings = SimpleNamespace(safeMode=True, readOnlyMode=True)
        return inst

    def test_commit_blocked_when_readonly(self) -> None:
        """git.commit is blocked at dispatch and returns a read-only error."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.commit', {'message': 'x'}))
        self.assertIn('read-only mode', msg)
        # GitRepo method must NOT have been called.
        inst._git.commit.assert_not_called()

    def test_write_file_blocked_when_readonly(self) -> None:
        """git.write_file is blocked at dispatch in read-only mode."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.write_file', {'path': 'a.txt', 'content': 'x'}))
        self.assertIn('read-only mode', msg)
        inst._git.write_file.assert_not_called()

    def test_push_blocked_when_readonly(self) -> None:
        """git.push (even non-force) is blocked at dispatch in read-only mode."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.push'))
        self.assertIn('read-only mode', msg)
        inst._git.push.assert_not_called()

    def test_branch_delete_blocked_when_readonly(self) -> None:
        """git.branch_delete is blocked at dispatch in read-only mode (force flag irrelevant)."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.branch_delete', {'name': 'feat/x'}))
        self.assertIn('read-only mode', msg)
        inst._git.branch_delete.assert_not_called()

    def test_checkout_blocked_when_readonly(self) -> None:
        """git.checkout is blocked at dispatch in read-only mode."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.checkout', {'branch': 'main'}))
        self.assertIn('read-only mode', msg)
        inst._git.checkout.assert_not_called()

    def test_clone_blocked_when_readonly(self) -> None:
        """git.clone called by the agent is blocked in read-only mode."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.clone', {'url': 'https://x/y.git', 'path': '/tmp/y'}))
        self.assertIn('read-only mode', msg)
        inst._git.clone.assert_not_called()

    def test_status_allowed_when_readonly(self) -> None:
        """Read-only tools (status, log, diff, etc.) succeed in read-only mode."""
        inst = self._make_readonly_instance()
        inst._git.status.return_value = {
            'branch': 'main',
            'staged': [],
            'unstaged': [],
            'untracked': [],
            'clean': True,
        }
        result = _ok(_invoke(inst, 'git.status'))
        self.assertEqual(result['branch'], 'main')

    def test_grep_allowed_when_readonly(self) -> None:
        """git.grep (read-only) succeeds in read-only mode."""
        inst = self._make_readonly_instance()
        inst._git.grep.return_value = []
        _ok(_invoke(inst, 'git.grep', {'pattern': 'TODO'}))
        inst._git.grep.assert_called_once()

    def test_stash_list_allowed_when_readonly(self) -> None:
        """git.stash op='list' is read-only and allowed even in read-only mode."""
        inst = self._make_readonly_instance()
        inst._git.stash.return_value = {'stashes': [], 'count': 0}
        result = _ok(_invoke(inst, 'git.stash', {'op': 'list'}))
        self.assertEqual(result['count'], 0)
        inst._git.stash.assert_called_once()

    def test_stash_push_blocked_when_readonly(self) -> None:
        """git.stash op='push' mutates state and is blocked in read-only mode."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.stash', {'op': 'push'}))
        self.assertIn('read-only mode', msg)
        inst._git.stash.assert_not_called()

    def test_stash_default_op_blocked_when_readonly(self) -> None:
        """git.stash with no op defaults to 'push' (mutating) and is blocked."""
        inst = self._make_readonly_instance()
        msg = _err(_invoke(inst, 'git.stash', {}))
        self.assertIn('read-only mode', msg)
        inst._git.stash.assert_not_called()

    def test_writes_allowed_when_readonly_disabled(self) -> None:
        """When the call's readOnlyMode is off, write tools dispatch normally."""
        inst = self._make_readonly_instance()
        inst._settings = SimpleNamespace(safeMode=True, readOnlyMode=False)
        inst._git.commit.return_value = {
            'sha': 'abc',
            'short_sha': 'abc',
            'message': 'x',
            'author': 'A',
        }
        result = _ok(_invoke(inst, 'git.commit', {'message': 'x'}))
        self.assertEqual(result['sha'], 'abc')


class TestIInstanceErrors(unittest.TestCase):
    """Tests for error handling and edge cases in invoke() and _dispatch()."""

    def test_git_error_returns_error_json(self) -> None:
        """GitError raised by GitRepo is serialised to an error JSON response."""
        inst = _make_instance()
        inst._git.status.side_effect = GitError('repo locked')
        msg = _err(_invoke(inst, 'git.status'))
        self.assertIn('repo locked', msg)

    def test_pygit2_error_is_caught_and_scrubbed(self) -> None:
        """Raw pygit2.GitError leaking from GitRepo is caught and credentials scrubbed."""
        inst = _make_instance()
        inst._git.show.side_effect = _pygit2_stub.GitError(
            'failed to resolve ref at https://alice:secrettoken@github.com/foo/bar.git'
        )
        msg = _err(_invoke(inst, 'git.show', {'ref': 'HEAD'}))
        self.assertIn('failed to resolve ref', msg)
        self.assertNotIn('secrettoken', msg)
        self.assertIn('<redacted>', msg)

    # Tests removed:
    #
    # - test_unknown_tool_returns_error: unknown-tool dispatch is now a
    #   framework concern (IInstanceBase._dispatch_tool raises PreventDefault
    #   so the engine tries the next driver). tool_git no longer has its own
    #   "Unknown tool" path to test.
    #
    # - test_json_string_input_is_parsed: the old custom invoke() did
    #   json.loads on string inputs. The framework doesn't, and it appears
    #   the engine has always passed dicts in practice — there are no
    #   reproducible reports of string inputs reaching tool_git in the wild.


class TestDispatchSchemaValidation(unittest.TestCase):
    """Strict-mode validation: reject unknown args, strip envelope, merge nested input.

    Reproduces the production failure where an agent passed
    ``include_remote: true`` to ``git.branch_list`` (the schema declares
    ``remote``); the dispatcher silently dropped the unknown key and
    returned local-only branches, which the agent then misread as
    "this tool doesn't support remotes".
    """

    def test_unknown_param_returns_error_with_allowed_list(self) -> None:
        """git.branch_list with `include_remote` (not in schema) returns an error
        listing the allowed parameters so the agent can self-correct.
        """
        inst = _make_instance()
        msg = _err(_invoke(inst, 'git.branch_list', {'include_remote': True}))
        self.assertIn("unknown parameter(s) ['include_remote']", msg)
        self.assertIn('remote', msg)
        self.assertIn('all_branches', msg)
        # The repo method should NOT have been called when validation fails.
        inst._git.branch_list.assert_not_called()

    def test_unknown_param_on_no_arg_tool(self) -> None:
        """Tools whose schema declares no properties also reject unknown args."""
        inst = _make_instance()
        msg = _err(_invoke(inst, 'git.status', {'foo': 1}))
        self.assertIn('takes no parameters', msg)
        inst._git.status.assert_not_called()

    def test_envelope_keys_are_stripped_silently(self) -> None:
        """`input`, `repo_path`, `security_context` pass through without error."""
        inst = _make_instance()
        inst._git.status.return_value = {
            'branch': 'main',
            'staged': [],
            'unstaged': [],
            'untracked': [],
            'clean': True,
        }
        result = _ok(
            _invoke(
                inst,
                'git.status',
                {'input': None, 'repo_path': '$ROCKETRIDE_GIT_REPO_PATH', 'security_context': 'x'},
            )
        )
        self.assertEqual(result['branch'], 'main')
        inst._git.status.assert_called_once_with()

    def test_nested_input_dict_is_merged(self) -> None:
        """`{"input": {"remote": true}}` is unwrapped so legitimate args reach the tool."""
        inst = _make_instance()
        inst._git.branch_list.return_value = {
            'local': [],
            'remote': ['origin/main'],
        }
        _ok(_invoke(inst, 'git.branch_list', {'input': {'remote': True}}))
        inst._git.branch_list.assert_called_once_with(remote=True, all_branches=False)

    def test_top_level_overrides_nested_on_conflict(self) -> None:
        """Top-level keys win over nested-input keys (predictable precedence)."""
        inst = _make_instance()
        inst._git.branch_list.return_value = {'local': [], 'remote': []}
        _invoke(
            inst,
            'git.branch_list',
            {'input': {'remote': False}, 'remote': True},
        )
        inst._git.branch_list.assert_called_once_with(remote=True, all_branches=False)


# ---------------------------------------------------------------------------
# Path-traversal guard tests for write_file / stage
# ---------------------------------------------------------------------------


def _repo_with_workdir(workdir: str) -> GitRepo:
    """Build a GitRepo that reports *workdir* without opening a real pygit2 repo."""
    repo = GitRepo.__new__(GitRepo)
    repo._repo = MagicMock()
    repo._repo.workdir = workdir
    repo._repo_path = workdir
    return repo


def _repo_for_merge(analysis: int, status: Optional[Dict[str, int]] = None) -> tuple[GitRepo, MagicMock]:
    """Build a GitRepo with a mocked backend for merge-safety tests."""
    wrapper = GitRepo.__new__(GitRepo)
    backend = MagicMock()
    wrapper._repo = backend
    wrapper._repo_path = '/tmp/repo'

    their_branch = MagicMock()
    their_branch.target = 'their-target'
    backend.branches.__getitem__.return_value = their_branch
    backend.merge_analysis.return_value = (analysis, None)
    backend.status.return_value = status or {}
    backend.head.target = 'head-target'
    return wrapper, backend


class TestMergeSafety(unittest.TestCase):
    """Verify merge refuses to mutate a repository containing user work."""

    def test_up_to_date_merge_allows_dirty_repository_without_mutation(self) -> None:
        """An up-to-date merge is read-only, so existing work does not block it."""
        wrapper, backend = _repo_for_merge(
            _GIT_MERGE_ANALYSIS_UP_TO_DATE,
            {'draft.py': _GIT_STATUS_WT_MODIFIED},
        )

        result = wrapper.merge('feature')

        self.assertEqual(result, {'status': 'up_to_date', 'branch': 'feature'})
        backend.status.assert_not_called()
        backend.merge.assert_not_called()
        backend.checkout_tree.assert_not_called()
        backend.reset.assert_not_called()

    def test_fast_forward_rejects_staged_changes_before_checkout(self) -> None:
        """A staged tracked change cannot be overwritten by a fast-forward merge."""
        wrapper, backend = _repo_for_merge(
            _GIT_MERGE_ANALYSIS_FASTFORWARD,
            {'staged.py': _GIT_STATUS_INDEX_MODIFIED},
        )

        with self.assertRaisesRegex(GitError, 'clean working tree') as ctx:
            wrapper.merge('feature')

        self.assertIn('staged.py', str(ctx.exception))
        backend.checkout_tree.assert_not_called()
        backend.head.set_target.assert_not_called()

    def test_fast_forward_rejects_unstaged_changes_before_checkout(self) -> None:
        """An unstaged tracked change cannot be overwritten by a fast-forward merge."""
        wrapper, backend = _repo_for_merge(
            _GIT_MERGE_ANALYSIS_FASTFORWARD,
            {'working.py': _GIT_STATUS_WT_MODIFIED},
        )

        with self.assertRaisesRegex(GitError, 'commit, stash, or remove'):
            wrapper.merge('feature')

        backend.checkout_tree.assert_not_called()
        backend.head.set_target.assert_not_called()

    def test_fast_forward_rejects_untracked_files_before_checkout(self) -> None:
        """Untracked files also make the worktree dirty and must be handled explicitly."""
        wrapper, backend = _repo_for_merge(
            _GIT_MERGE_ANALYSIS_FASTFORWARD,
            {'notes.txt': _GIT_STATUS_WT_NEW},
        )

        with self.assertRaisesRegex(GitError, 'notes.txt'):
            wrapper.merge('feature')

        backend.checkout_tree.assert_not_called()
        backend.head.set_target.assert_not_called()

    def test_normal_merge_rejects_dirty_repository_before_merge_starts(self) -> None:
        """The normal merge path does not create merge state in a dirty repository."""
        wrapper, backend = _repo_for_merge(
            _GIT_MERGE_ANALYSIS_NORMAL,
            {
                'unstaged.py': _GIT_STATUS_WT_MODIFIED,
                'staged.py': _GIT_STATUS_INDEX_MODIFIED,
            },
        )

        with self.assertRaises(GitError) as ctx:
            wrapper.merge('feature')

        message = str(ctx.exception)
        self.assertIn('staged.py', message)
        self.assertIn('unstaged.py', message)
        backend.merge.assert_not_called()
        backend.state_cleanup.assert_not_called()
        backend.reset.assert_not_called()

    def test_clean_fast_forward_still_updates_head(self) -> None:
        """The safety guard does not change a valid clean fast-forward merge."""
        wrapper, backend = _repo_for_merge(_GIT_MERGE_ANALYSIS_FASTFORWARD)
        target = backend.branches.__getitem__.return_value.target
        backend.get.return_value = 'target-commit'

        result = wrapper.merge('feature')

        self.assertEqual(result['status'], 'fast_forwarded')
        backend.checkout_tree.assert_called_once_with('target-commit')
        backend.head.set_target.assert_called_once_with(target)

    def test_clean_normal_merge_still_creates_two_parent_commit(self) -> None:
        """A clean, non-conflicting normal merge still creates its merge commit."""
        wrapper, backend = _repo_for_merge(_GIT_MERGE_ANALYSIS_NORMAL)
        backend.index.conflicts = None
        backend.index.write_tree.return_value = 'merged-tree'
        backend.create_commit.return_value = 'merged-commit-id'
        target = backend.branches.__getitem__.return_value.target

        result = wrapper.merge('feature')

        self.assertEqual(result, {'status': 'merged', 'branch': 'feature', 'sha': 'merged-c'})
        backend.merge.assert_called_once_with(target)
        create_args = backend.create_commit.call_args.args
        self.assertEqual(create_args[0], 'HEAD')
        self.assertEqual(create_args[4], 'merged-tree')
        self.assertEqual(create_args[5], ['head-target', target])
        backend.state_cleanup.assert_called_once_with()

    def test_clean_conflict_still_aborts_to_original_head(self) -> None:
        """Conflict cleanup remains safe because the repository was clean at entry."""
        wrapper, backend = _repo_for_merge(_GIT_MERGE_ANALYSIS_NORMAL)
        conflict = MagicMock()
        conflict.our.path = 'conflict.py'
        backend.index.conflicts = [conflict]

        with self.assertRaisesRegex(GitError, 'Merge conflict in: conflict.py'):
            wrapper.merge('feature')

        backend.state_cleanup.assert_called_once_with()
        backend.reset.assert_called_once_with('head-target', _GIT_RESET_HARD)

    def test_clean_conflict_supports_pygit2_tuple_entries(self) -> None:
        """Current pygit2 conflict tuples are reported and cleaned up correctly."""
        wrapper, backend = _repo_for_merge(_GIT_MERGE_ANALYSIS_NORMAL)
        ancestor = MagicMock(path='conflict.py')
        ours = MagicMock(path='conflict.py')
        theirs = MagicMock(path='conflict.py')
        backend.index.conflicts = [(ancestor, ours, theirs)]

        with self.assertRaisesRegex(GitError, 'Merge conflict in: conflict.py'):
            wrapper.merge('feature')

        backend.state_cleanup.assert_called_once_with()
        backend.reset.assert_called_once_with('head-target', _GIT_RESET_HARD)

    def test_conflict_path_falls_back_when_our_entry_is_absent(self) -> None:
        """Add/delete conflicts still return a concrete path from another side."""
        ancestor = MagicMock(path='removed.py')
        theirs = MagicMock(path='removed.py')

        self.assertEqual(_conflict_path((ancestor, None, theirs)), 'removed.py')

    def test_dirty_path_error_is_sorted_and_bounded(self) -> None:
        """Large repositories get a deterministic error without an unbounded path dump."""
        dirty = {f'file-{index:02d}.txt': _GIT_STATUS_WT_NEW for index in range(12, -1, -1)}
        wrapper, _ = _repo_for_merge(_GIT_MERGE_ANALYSIS_FASTFORWARD, dirty)

        with self.assertRaises(GitError) as ctx:
            wrapper.merge('feature')

        message = str(ctx.exception)
        self.assertIn('file-00.txt, file-01.txt', message)
        self.assertIn('file-09.txt (+3 more)', message)
        self.assertNotIn('file-10.txt', message)

    def test_conflict_path_error_is_deduplicated_sorted_and_bounded(self) -> None:
        """Conflict output stays deterministic and bounded for wide merges."""
        wrapper, backend = _repo_for_merge(_GIT_MERGE_ANALYSIS_NORMAL)
        conflicts = []
        for index in range(12, -1, -1):
            entry = MagicMock(path=f'file-{index:02d}.txt')
            conflicts.append((None, entry, entry))
        duplicate = MagicMock(path='file-00.txt')
        conflicts.append((None, duplicate, duplicate))
        backend.index.conflicts = conflicts

        with self.assertRaises(GitError) as ctx:
            wrapper.merge('feature')

        message = str(ctx.exception)
        self.assertIn('file-00.txt, file-01.txt', message)
        self.assertIn('file-09.txt (+3 more)', message)
        self.assertNotIn('file-10.txt', message)
        backend.state_cleanup.assert_called_once_with()
        backend.reset.assert_called_once_with('head-target', _GIT_RESET_HARD)


# ---------------------------------------------------------------------------
# Self-contained integration tests — temporary real repositories
# ---------------------------------------------------------------------------


def _load_real_git_repo(name: str = '_tool_git_merge_safety_real') -> ModuleType:
    """Load a fresh copy of git_repo.py against the real pygit2, leaving sys.modules exactly as it was.

    The copy is never registered under *name*, and patch.dict removes anything the load adds, so only
    the depends stand-in is swapped in, and only while the file runs. pygit2 must already be imported
    (the callers import it first), so its real modules are in place before the load and stay.

    Args:
        name (str): the module name the copy carries.

    Returns:
        ModuleType: the loaded copy of git_repo.py.
    """
    source = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_git' / 'git_repo.py'
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    with patch.dict(sys.modules, {'depends': _depends_stub}):
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@pytest.fixture(scope='module')
def real_git_modules():
    """Load real pygit2 and a fresh copy of git_repo.py without its package imports."""
    real_pygit2 = pytest.importorskip('pygit2')
    return real_pygit2, _load_real_git_repo()


def _commit_files(pygit2_module, repo, workdir: Path, changes: Dict[str, str], message: str):
    """Write and commit *changes* to the currently checked-out branch."""
    for name, content in changes.items():
        path = workdir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
    repo.index.add_all()
    repo.index.write()
    tree = repo.index.write_tree()
    signature = pygit2_module.Signature('RocketRide Test', 'test@rocketride.local')
    parents = [] if repo.head_is_unborn else [repo.head.target]
    return repo.create_commit('HEAD', signature, signature, message, tree, parents)


def _temporary_repo(pygit2_module, tmp_path: Path):
    """Create a repository with a main branch and a baseline commit."""
    repo = pygit2_module.init_repository(str(tmp_path), initial_head='main')
    base = _commit_files(
        pygit2_module,
        repo,
        tmp_path,
        {
            'conflict.txt': 'base\n',
            'staged.txt': 'base staged\n',
            'unstaged.txt': 'base unstaged\n',
        },
        'base',
    )
    return repo, base


def _checkout(repo, branch: str) -> None:
    """Check out a local branch by its full reference name."""
    repo.checkout(f'refs/heads/{branch}')


@pytest.mark.integration
def test_real_fast_forward_rejects_and_preserves_all_dirty_files(tmp_path, real_git_modules) -> None:
    """A real fast-forward attempt preserves staged, unstaged, and untracked bytes."""
    pygit2_module, module = real_git_modules
    repo, base = _temporary_repo(pygit2_module, tmp_path)
    repo.branches.create('feature', repo.get(base))
    _checkout(repo, 'feature')
    _commit_files(pygit2_module, repo, tmp_path, {'feature.txt': 'feature\n'}, 'feature')
    _checkout(repo, 'main')

    (tmp_path / 'staged.txt').write_text('protected staged\n', encoding='utf-8')
    repo.index.add('staged.txt')
    repo.index.write()
    (tmp_path / 'unstaged.txt').write_text('protected unstaged\n', encoding='utf-8')
    (tmp_path / 'untracked.txt').write_text('protected untracked\n', encoding='utf-8')
    before_status = repo.status()

    wrapper = module.GitRepo(repo_path=str(tmp_path))
    with pytest.raises(module.GitError, match='clean working tree'):
        wrapper.merge('feature')

    assert repo.head.target == base
    assert (tmp_path / 'staged.txt').read_text(encoding='utf-8') == 'protected staged\n'
    assert (tmp_path / 'unstaged.txt').read_text(encoding='utf-8') == 'protected unstaged\n'
    assert (tmp_path / 'untracked.txt').read_text(encoding='utf-8') == 'protected untracked\n'
    assert repo.status() == before_status


@pytest.mark.integration
def test_real_normal_merge_rejects_dirty_tree_before_merge_state(tmp_path, real_git_modules) -> None:
    """A diverged real repository remains outside merge state when it is dirty."""
    pygit2_module, module = real_git_modules
    repo, base = _temporary_repo(pygit2_module, tmp_path)
    repo.branches.create('feature', repo.get(base))
    _checkout(repo, 'feature')
    _commit_files(pygit2_module, repo, tmp_path, {'feature.txt': 'feature\n'}, 'feature')
    _checkout(repo, 'main')
    main_tip = _commit_files(pygit2_module, repo, tmp_path, {'main.txt': 'main\n'}, 'main')
    (tmp_path / 'unstaged.txt').write_text('protected\n', encoding='utf-8')

    wrapper = module.GitRepo(repo_path=str(tmp_path))
    with pytest.raises(module.GitError, match='unstaged.txt'):
        wrapper.merge('feature')

    assert repo.head.target == main_tip
    assert int(repo.state()) == 0
    assert (tmp_path / 'unstaged.txt').read_text(encoding='utf-8') == 'protected\n'


@pytest.mark.integration
def test_real_clean_fast_forward_still_succeeds(tmp_path, real_git_modules) -> None:
    """The guard preserves normal fast-forward behavior in a real repository."""
    pygit2_module, module = real_git_modules
    repo, base = _temporary_repo(pygit2_module, tmp_path)
    repo.branches.create('feature', repo.get(base))
    _checkout(repo, 'feature')
    feature_tip = _commit_files(pygit2_module, repo, tmp_path, {'feature.txt': 'feature\n'}, 'feature')
    _checkout(repo, 'main')

    wrapper = module.GitRepo(repo_path=str(tmp_path))
    result = wrapper.merge('feature')

    assert result['status'] == 'fast_forwarded'
    assert repo.head.target == feature_tip
    assert (tmp_path / 'feature.txt').read_text(encoding='utf-8') == 'feature\n'
    assert repo.status() == {}


@pytest.mark.integration
def test_real_clean_normal_merge_creates_two_parent_commit(tmp_path, real_git_modules) -> None:
    """The guard preserves non-conflicting two-parent merges in a real repository."""
    pygit2_module, module = real_git_modules
    repo, base = _temporary_repo(pygit2_module, tmp_path)
    repo.branches.create('feature', repo.get(base))
    _checkout(repo, 'feature')
    feature_tip = _commit_files(pygit2_module, repo, tmp_path, {'feature.txt': 'feature\n'}, 'feature')
    _checkout(repo, 'main')
    main_tip = _commit_files(pygit2_module, repo, tmp_path, {'main.txt': 'main\n'}, 'main')

    wrapper = module.GitRepo(repo_path=str(tmp_path))
    result = wrapper.merge('feature')

    merge_commit = repo.get(repo.head.target)
    assert result['status'] == 'merged'
    assert [parent.id for parent in merge_commit.parents] == [main_tip, feature_tip]
    assert (tmp_path / 'main.txt').read_text(encoding='utf-8') == 'main\n'
    assert (tmp_path / 'feature.txt').read_text(encoding='utf-8') == 'feature\n'
    assert repo.status() == {}


@pytest.mark.integration
def test_real_clean_conflict_aborts_to_original_head(tmp_path, real_git_modules) -> None:
    """A clean conflicting merge restores HEAD, files, index, and repository state."""
    pygit2_module, module = real_git_modules
    repo, base = _temporary_repo(pygit2_module, tmp_path)
    repo.branches.create('feature', repo.get(base))
    _checkout(repo, 'feature')
    _commit_files(pygit2_module, repo, tmp_path, {'conflict.txt': 'feature\n'}, 'feature')
    _checkout(repo, 'main')
    main_tip = _commit_files(pygit2_module, repo, tmp_path, {'conflict.txt': 'main\n'}, 'main')

    wrapper = module.GitRepo(repo_path=str(tmp_path))
    with pytest.raises(module.GitError, match='Merge conflict in: conflict.txt'):
        wrapper.merge('feature')

    assert repo.head.target == main_tip
    assert int(repo.state()) == 0
    assert (tmp_path / 'conflict.txt').read_text(encoding='utf-8') == 'main\n'
    assert repo.status() == {}


@pytest.mark.integration
def test_real_up_to_date_merge_preserves_dirty_tree(tmp_path, real_git_modules) -> None:
    """A no-op merge stays available and leaves dirty content untouched."""
    pygit2_module, module = real_git_modules
    repo, base = _temporary_repo(pygit2_module, tmp_path)
    repo.branches.create('already-merged', repo.get(base))
    (tmp_path / 'unstaged.txt').write_text('keep me\n', encoding='utf-8')
    before_status = repo.status()

    wrapper = module.GitRepo(repo_path=str(tmp_path))
    result = wrapper.merge('already-merged')

    assert result == {'status': 'up_to_date', 'branch': 'already-merged'}
    assert repo.head.target == base
    assert (tmp_path / 'unstaged.txt').read_text(encoding='utf-8') == 'keep me\n'
    assert repo.status() == before_status


@pytest.mark.integration
def test_real_clone_of_an_empty_remote_is_an_empty_repository_the_wrapper_works_on(tmp_path, real_git_modules) -> None:
    """A remote with no commits clones as an empty repository, bound to the wrapper, with no SHA to report."""
    # Step 1: a bare remote with nothing pushed to it
    pygit2_module, module = real_git_modules
    remote = tmp_path / 'remote.git'
    pygit2_module.init_repository(str(remote), bare=True)

    # Step 2: the clone succeeds as an empty one, and the wrapper works on it
    wrapper = module.GitRepo(repo_path='')
    result = wrapper.clone(url=str(remote), path=str(tmp_path / 'work'))
    assert (result['status'], result['empty'], result['sha']) == ('cloned', True, None)
    assert isinstance(result['branch'], str) and wrapper.status()['branch'] == '(unborn)'
    wrapper.close()


@pytest.mark.integration
def test_real_init_refuses_a_folder_that_holds_a_repository(tmp_path, real_git_modules) -> None:
    """An init over an existing repository fails instead of handing back its history and remotes as a new one."""
    # Step 1: a repository with a commit and a remote in the folder init is given
    pygit2_module, module = real_git_modules
    existing = tmp_path / 'existing'
    repo, _ = _temporary_repo(pygit2_module, existing)
    repo.remotes.create('origin', 'https://example.com/acme/tools.git')

    # Step 2: refused, with nothing bound to the wrapper
    wrapper = module.GitRepo(repo_path='')
    with pytest.raises(module.GitError, match='exists and is not empty'):
        wrapper.init(path=str(existing))
    assert wrapper._repo is None


@pytest.mark.integration
def test_real_log_since_keeps_commits_behind_a_rebased_one(tmp_path, real_git_modules) -> None:
    """A rebased commit with an old author date does not end the since walk: the range is commit time, as git log."""
    # Step 1: C1, then C2 rebased (author date before since, commit time after), then C3
    pygit2_module, module = real_git_modules
    repo = pygit2_module.init_repository(str(tmp_path), initial_head='main')
    jan = 1767225600  # 2026-01-01T00:00:00Z
    day = 86400
    for message, authored, committed in (
        ('C1', jan + 9 * day, jan + 9 * day),
        ('C2', jan - 31 * day, jan + 14 * day),
        ('C3', jan + 19 * day, jan + 19 * day),
    ):
        (tmp_path / f'{message}.txt').write_text(message, encoding='utf-8')
        repo.index.add_all()
        repo.index.write()
        author = pygit2_module.Signature('RocketRide Test', 'test@rocketride.local', authored, 0)
        committer = pygit2_module.Signature('RocketRide Test', 'test@rocketride.local', committed, 0)
        parents = [] if repo.head_is_unborn else [repo.head.target]
        repo.create_commit('HEAD', author, committer, message, repo.index.write_tree(), parents)

    # Step 2: every commit made after since is listed, the one behind C2 included
    wrapper = module.GitRepo(repo_path=str(tmp_path))
    assert [c['message'].strip() for c in wrapper.log(since='2026-01-05T00:00:00Z')] == ['C3', 'C2', 'C1']
    assert [c['message'].strip() for c in wrapper.log(until='2026-01-12T00:00:00Z')] == ['C1']
    wrapper.close()


class TestPathTraversalGuards(unittest.TestCase):
    """Verify write_file and stage reject paths that escape the working directory or target .git/."""

    def setUp(self) -> None:
        """Create a tmp directory to stand in for the repo working directory."""
        # Outer tmp dir gives each test (and each pytest-xdist worker) its own
        # private "outside" area. Anchoring outside.txt to the system temp root
        # caused cross-test races where one tearDown unlinked the file while
        # another test's assertion was mid-read.
        self._outer = tempfile.TemporaryDirectory()
        outer = Path(self._outer.name).resolve()
        workdir_path = outer / 'repo'
        workdir_path.mkdir()
        self._workdir = str(workdir_path)
        self._outside = outer / 'outside.txt'
        self._outside.write_text('do-not-overwrite', encoding='utf-8')

    def tearDown(self) -> None:
        """Remove the tmp directory."""
        self._outer.cleanup()

    # ----- write_file -----

    def test_write_file_rejects_parent_traversal(self) -> None:
        """write_file rejects ../ paths that resolve outside the repo working dir."""
        repo = _repo_with_workdir(self._workdir)
        with self.assertRaises(GitError) as ctx:
            repo.write_file('../outside.txt', 'malicious')
        self.assertIn('escapes the repository', str(ctx.exception))
        # Confirm the file outside the workdir was NOT touched.
        self.assertEqual(self._outside.read_text(encoding='utf-8'), 'do-not-overwrite')

    def test_write_file_rejects_absolute_path_outside_workdir(self) -> None:
        """write_file rejects an absolute path that points outside the workdir."""
        repo = _repo_with_workdir(self._workdir)
        with self.assertRaises(GitError):
            repo.write_file(str(self._outside), 'malicious')

    def test_write_file_rejects_dotgit_path(self) -> None:
        """write_file rejects paths inside the .git directory."""
        repo = _repo_with_workdir(self._workdir)
        with self.assertRaises(GitError) as ctx:
            repo.write_file('.git/config', '[core] hacked = true')
        self.assertIn('.git directory', str(ctx.exception))

    def test_write_file_accepts_normal_relative_path(self) -> None:
        """write_file writes a normal repo-relative path successfully."""
        repo = _repo_with_workdir(self._workdir)
        result = repo.write_file('subdir/file.txt', 'hello')
        self.assertEqual(result['status'], 'written')
        self.assertEqual(
            (Path(self._workdir) / 'subdir' / 'file.txt').read_text(encoding='utf-8'),
            'hello',
        )

    # ----- stage -----

    def test_stage_rejects_parent_traversal(self) -> None:
        """Stage rejects ../ paths that resolve outside the repo working dir."""
        repo = _repo_with_workdir(self._workdir)
        with self.assertRaises(GitError) as ctx:
            repo.stage(paths=['../outside.txt'])
        self.assertIn('escapes the repository', str(ctx.exception))

    def test_stage_rejects_dotgit_path(self) -> None:
        """Stage rejects paths inside the .git directory."""
        # Need an actual file at the path so the existence branch is taken,
        # otherwise stage will hit the .git guard regardless of file presence.
        dotgit = Path(self._workdir) / '.git'
        dotgit.mkdir(exist_ok=True)
        (dotgit / 'config').write_text('x', encoding='utf-8')
        repo = _repo_with_workdir(self._workdir)
        with self.assertRaises(GitError) as ctx:
            repo.stage(paths=['.git/config'])
        self.assertIn('.git directory', str(ctx.exception))


# ---------------------------------------------------------------------------
# _filter_diff_by_path
# ---------------------------------------------------------------------------


class TestFilterDiffByPath(unittest.TestCase):
    """Tests for the diff-header parsing and per-line counting in _filter_diff_by_path."""

    def test_prefix_collision_is_not_matched(self) -> None:
        """Prefix 'src' must NOT match path 'srcfoo/bar.py'."""
        patch_text = (
            'diff --git a/srcfoo/bar.py b/srcfoo/bar.py\n'
            '@@ -0,0 +1 @@\n'
            '+x\n'
            'diff --git a/src/foo.py b/src/foo.py\n'
            '@@ -0,0 +1 @@\n'
            '+y\n'
        )
        out = _filter_diff_by_path(patch_text, 'src')
        self.assertNotIn('srcfoo', out['patch'])
        self.assertIn('src/foo.py', out['patch'])
        self.assertEqual(out['files_changed'], 1)
        self.assertEqual(out['insertions'], 1)
        self.assertEqual(out['deletions'], 0)

    def test_exact_file_match(self) -> None:
        """An exact file path matches only that file."""
        patch_text = 'diff --git a/a.py b/a.py\n@@ -0,0 +1 @@\n+x\ndiff --git a/b.py b/b.py\n@@ -0,0 +1 @@\n+y\n'
        out = _filter_diff_by_path(patch_text, 'a.py')
        self.assertIn('a.py', out['patch'])
        self.assertNotIn('b.py', out['patch'])
        self.assertEqual(out['files_changed'], 1)

    def test_filename_with_spaces(self) -> None:
        """Diff header parsing captures filenames containing spaces."""
        patch_text = 'diff --git a/dir/my file.txt b/dir/my file.txt\n@@ -1 +1 @@\n-old\n+new\n'
        out = _filter_diff_by_path(patch_text, 'dir')
        self.assertIn('my file.txt', out['patch'])
        self.assertEqual(out['files_changed'], 1)
        self.assertEqual(out['insertions'], 1)
        self.assertEqual(out['deletions'], 1)

    def test_empty_patch(self) -> None:
        """An empty patch returns zero counts and an empty patch string."""
        out = _filter_diff_by_path('', 'anything')
        self.assertEqual(out['patch'], '')
        self.assertEqual(out['files_changed'], 0)
        self.assertEqual(out['insertions'], 0)
        self.assertEqual(out['deletions'], 0)

    def test_does_not_count_diff_marker_lines_as_changes(self) -> None:
        """Lines starting with '+++' or '---' are diff markers, not insertions/deletions."""
        patch_text = 'diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n'
        out = _filter_diff_by_path(patch_text, 'x.py')
        self.assertEqual(out['insertions'], 1)
        self.assertEqual(out['deletions'], 1)


# ---------------------------------------------------------------------------
# Integration tests — real repository
# ---------------------------------------------------------------------------

_REPO_PATH = os.getenv('GIT_TEST_REPO_PATH', '')

pytestmark_integration = pytest.mark.skipif(
    not _REPO_PATH,
    reason='GIT_TEST_REPO_PATH must be set for integration tests',
)


@pytest.mark.skipif(not _REPO_PATH, reason='GIT_TEST_REPO_PATH not set')
class TestIntegrationRealRepo(unittest.TestCase):
    """Integration tests that run against a real local git repository."""

    def setUp(self) -> None:
        """Load git_repo.py directly (bypassing __init__.py) and open the real test repo."""
        try:
            import pygit2 as _real_pygit2  # noqa: F401
        except ImportError:
            self.skipTest('pygit2 not installed — skipping integration tests')

        # Load git_repo.py directly to avoid __init__.py pulling in ai.* / rocketlib.
        self._repo = _load_real_git_repo('_git_repo_real').GitRepo(repo_path=_REPO_PATH)

    def test_status_returns_branch(self) -> None:
        """status() returns a branch string from the real repository."""
        result = self._repo.status()
        self.assertIn('branch', result)
        self.assertIsInstance(result['branch'], str)

    def test_log_returns_commits(self) -> None:
        """log() returns a list of commit dicts from the real repository."""
        commits = self._repo.log(max_count=5)
        self.assertIsInstance(commits, list)
        if commits:
            self.assertIn('sha', commits[0])
            self.assertIn('message', commits[0])

    def test_branch_list(self) -> None:
        """branch_list() returns at least a 'local' key from the real repository."""
        result = self._repo.branch_list()
        self.assertIn('local', result)
        self.assertIsInstance(result['local'], list)

    def test_ls_files(self) -> None:
        """ls_files() returns tracked files from the real repository."""
        result = self._repo.ls_files()
        self.assertIn('tracked', result)
        self.assertGreater(result['count'], 0)

    def test_grep_finds_results(self) -> None:
        """grep() finds 'def' keyword matches across tracked files in the real repository."""
        result = self._repo.grep(pattern=r'\bdef\b', path=None)
        self.assertIsInstance(result, list)


def test_one_control_serves_calls_with_their_own_gates() -> None:
    """The safeMode and readOnlyMode gates are each call's: one repository, three calls, three outcomes."""
    first = _make_instance()
    repo = first._git
    repo.push.return_value = {'remote': 'origin', 'branch': 'main', 'status': 'pushed'}
    second = IInstance.__new__(IInstance)
    second.IGlobal = first.IGlobal
    second._git, second._git_lock = repo, threading.Lock()
    second._settings = SimpleNamespace(safeMode=False, readOnlyMode=False)
    third = IInstance.__new__(IInstance)
    third.IGlobal = first.IGlobal
    third._git, third._git_lock = repo, threading.Lock()
    third._settings = SimpleNamespace(safeMode=True, readOnlyMode=True)

    _invoke(first, 'git.push', {'force': True})
    _invoke(second, 'git.push', {'force': True})
    refused = _invoke(third, 'git.push', {'force': True})

    assert [call.kwargs['safe_mode'] for call in repo.push.call_args_list] == [True, False]
    assert 'read-only mode' in refused['error']


# ---------------------------------------------------------------------------
# The request's working tree on a shared IGlobal
# ---------------------------------------------------------------------------


class _Cfg(dict):
    """A resolved config as the node reads it: item and attribute access."""

    def __getattr__(self, name: str) -> Any:
        """The value under ``name``."""
        return self[name]


def _git_global(repo_path: str = '') -> IGlobal:
    """An IGlobal after beginGlobal, configured with ``repo_path`` and no authentication."""
    glb = type('_Global', (IGlobal,), {'config': None})()
    glb.config = _Cfg(repoPath=repo_path, authType='none')
    glb.beginGlobal()
    return glb


def _request(glb: IGlobal) -> IInstance:
    """One request's instance on ``glb``, begun as the engine begins it, with writes allowed."""
    inst = IInstance.__new__(IInstance)
    inst.IGlobal = glb
    inst._settings = SimpleNamespace(safeMode=True, readOnlyMode=False)
    inst.beginInstance()
    return inst


def _inside(path: str, folder: str) -> bool:
    """Whether ``path`` is inside ``folder``."""
    return os.path.commonpath([os.path.realpath(path), os.path.realpath(folder)]) == os.path.realpath(folder)


@pytest.fixture
def areas_in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make this test's working areas inside its own pytest folder, so a failed assertion leaves none behind."""
    # tempfile.mkdtemp, which makes each request's area, puts it under tempfile.tempdir when that is set. pytest
    # owns tmp_path and deletes it with the runs it no longer keeps, whatever the test's outcome, while the
    # test's own endInstance calls still check that each request deletes its area
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    return tmp_path


class _CountingLock:
    """A lock that counts the threads that have tried to take it, so a test can hold it until the rest wait on it."""

    def __init__(self) -> None:
        """An unheld lock that no thread has tried to take."""
        # The lock itself, and the count of attempts with the condition that wakes whoever waits on the count
        self._lock = threading.Lock()
        self._counted = threading.Condition()
        self.attempts = 0

    def __enter__(self) -> None:
        """Count this attempt, wake whoever waits on the count, then take the lock."""
        # Step 1: the attempt is counted before the thread blocks, so the holder can see it is waiting
        with self._counted:
            self.attempts += 1
            self._counted.notify_all()

        # Step 2: then the thread waits for the lock like any other
        self._lock.acquire()

    def __exit__(self, *exc: Any) -> None:
        """Release the lock."""
        self._lock.release()

    def wait_for_attempts(self, count: int, timeout: float = 10) -> bool:
        """Wait until ``count`` threads have tried to take the lock; False when the timeout comes first."""
        with self._counted:
            return self._counted.wait_for(lambda: self.attempts >= count, timeout=timeout)


def _cloned(clones: list):
    """A stand-in for pygit2.clone_repository that makes the folder, as a clone does, and records it."""

    def clone_repository(url: str, path: str, **_kwargs: Any) -> MagicMock:
        """Make ``path`` and answer as a fresh clone checked out on main."""
        os.makedirs(path)
        clones.append((url, path))
        repo = MagicMock()
        repo.head_is_unborn = False
        repo.head.shorthand = 'main'
        return repo

    return clone_repository


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_two_callers_on_one_global_get_two_working_trees() -> None:
    """Two callers' init on one IGlobal make two repositories, each in that request's own working area."""
    # Step 1: one IGlobal with no repoPath, two callers' requests
    glb = _git_global()
    alice, bob = _request(glb), _request(glb)

    # Step 2: each initialises "proj"; each lands in its own request's area
    mine = _ok(_invoke(alice, 'git.init', {'path': 'proj'}))
    theirs = _ok(_invoke(bob, 'git.init', {'path': 'proj'}))
    assert mine['path'] != theirs['path']
    assert _inside(mine['path'], alice._work_dir) and _inside(theirs['path'], bob._work_dir)
    assert alice._git is not bob._git and alice._git._repo_path == mine['path']

    # Step 3: each request's end removes only its own area
    alice.endInstance()
    assert not os.path.exists(mine['path']) and os.path.isdir(theirs['path'])
    bob.endInstance()
    assert not os.path.exists(theirs['path'])


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_the_configured_url_is_cloned_by_each_request_into_its_own_area() -> None:
    """A clone is one request's: the next request, even the same caller's, clones again into a new area."""
    clones: list = []
    glb = _git_global('https://example.com/acme/tools.git')
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        # Step 1: the first request's first tool call clones into its area; nothing was cloned before it
        first = _request(glb)
        assert clones == [] and first._work_dir is None
        first._repo()
        first_area = first._work_dir
        assert len(clones) == 1 and _inside(clones[0][1], first_area)

        # Step 2: later calls of the request reuse it; its end deletes it
        first._repo()
        assert len(clones) == 1
        first.endInstance()
        assert not os.path.exists(first_area)

        # Step 3: the next request clones afresh into an area of its own
        second = _request(glb)
        second._repo()
        assert len(clones) == 2 and _inside(clones[1][1], second._work_dir) and second._work_dir != first_area
        second.endInstance()


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_a_failed_request_still_removes_its_working_tree() -> None:
    """The end of a request whose calls failed deletes its area all the same."""
    # Step 1: a request makes a repository, then a call fails
    inst = _request(_git_global())
    made = _ok(_invoke(inst, 'git.init', {}))
    assert 'must be a folder inside' in _err(_invoke(inst, 'git.clone', {'url': 'https://x/y.git', 'path': '../out'}))

    # Step 2: its end removes the repository and the area
    area = inst._work_dir
    inst.endInstance()
    assert not os.path.exists(made['path']) and not os.path.exists(area)
    assert inst._git is None and inst._work_dir is None


def test_parallel_first_calls_make_one_working_area(tmp_path) -> None:
    """Tool calls of one request racing for the working area make one folder, and the request's end deletes it."""
    # Step 1: the request, its area's lock counting the calls that reach it
    inst = _request(_git_global())
    lock = _CountingLock()
    inst._area_lock = lock
    made = []
    guard = threading.Lock()

    def held_mkdtemp(prefix: str = '') -> str:
        """Make a folder once all eight calls have reached the area's lock, recording each one made."""
        # Step 1: the call making the area holds the lock until the other seven wait on it, so every one of
        # them reaches the lock before the area exists: the race is certain, not left to timing. A wait that
        # times out raises instead, failing its call, so no folder is made before all eight have come
        if not lock.wait_for_attempts(8):
            raise AssertionError('the other calls never reached the area lock while the area was being made')

        # Step 2: the folder, named by its count, so a second one made would be seen
        with guard:
            path = tmp_path / f'{prefix}{len(made)}'
            path.mkdir()
            made.append(str(path))
        return str(path)

    # The folders the calls were given, and what any call raised
    paths, errors = [], []

    def call(index: int) -> None:
        """One first call of the request asking for a folder in the area, keeping its path or what it raised."""
        # Step 1: a failure, the held allocation's timed-out wait included, is kept for the asserts below
        # rather than lost in the worker thread
        try:
            paths.append(inst._area_path(None, f'repo{index}'))
        except Exception as e:  # every failure is asserted below
            errors.append(e)

    # Step 2: eight first calls of one request ask for a folder in the area at once
    with patch.object(tempfile, 'mkdtemp', side_effect=held_mkdtemp):
        threads = [threading.Thread(target=call, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

    # Step 3: all eight raced at the lock before the area was made, one area holds every folder, and the
    # end of the request deletes it
    assert errors == [] and lock.attempts == 8
    assert len(made) == 1 and len(paths) == 8 and all(_inside(path, made[0]) for path in paths)
    inst.endInstance()
    assert not os.path.exists(made[0])


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_a_failed_clone_of_the_configured_url_is_an_error_without_credentials() -> None:
    """A configured clone that fails reports the URL without its credentials, and its area still goes."""
    # Step 1: the library's error echoes the configured URL, credentials and all, as libgit2's errors can
    glb = _git_global('https://alice:secrettoken@example.com/acme/tools.git')
    inst = _request(glb)
    echoed = 'unable to access https://alice:secrettoken@example.com/acme/tools.git/'
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_pygit2_stub.GitError(echoed)):
        message = _err(_invoke(inst, 'git.ls_files', {}))

    # Step 2: the node names the repository and passes the library's reason on, its URL redacted, neither
    # with the credentials
    assert 'failed to clone' in message and "'https://example.com/acme/tools.git'" in message
    assert 'unable to access https://<redacted>@example.com/acme/tools.git/' in message
    assert 'secrettoken' not in message and 'alice' not in message

    # Step 3: the end of the request deletes the area the clone was given
    area = inst._work_dir
    inst.endInstance()
    assert area is not None and not os.path.exists(area)


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize('path', ['../escape', '/tmp/escape', 'sub/../../escape', '.'])
def test_clone_and_init_stay_inside_the_working_area(path: str) -> None:
    """A path that is absolute or leads out of the working area is refused, so deleting the area deletes everything."""
    inst = _request(_git_global())
    assert 'must be a folder inside' in _err(_invoke(inst, 'git.init', {'path': path}))
    assert 'must be a folder inside' in _err(_invoke(inst, 'git.clone', {'url': 'https://x/y.git', 'path': path}))
    inst.endInstance()


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_clone_names_its_folder_after_the_repository() -> None:
    """With no path, a clone lands in a folder named after the repository, inside the area."""
    clones: list = []
    inst = _request(_git_global())
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        result = _ok(_invoke(inst, 'git.clone', {'url': 'git@github.com:acme/tools.git'}))
    assert os.path.basename(result['path']) == 'tools' and _inside(result['path'], inst._work_dir)
    assert inst._git._repo_path == result['path']
    inst.endInstance()


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize(
    'url, shown, folder',
    [
        (
            'https://alice:hunter2-pw@github.com/acme/tools.git',
            'https://github.com/acme/tools.git',
            'tools',
        ),
        # No path: the folder was named after the URL's last part, the password and host before
        ('http://alice:hunter2-pw@git.example.com', 'http://git.example.com', 'git.example.com'),
    ],
)
def test_a_clone_result_never_shows_a_login_written_in_the_url(url: str, shown: str, folder: str) -> None:
    """A user name and password written in the clone URL appear neither in the result's URL nor in its folder."""
    clones: list = []
    inst = _request(_git_global())
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        result = _ok(_invoke(inst, 'git.clone', {'url': url}))
    # libgit2 is given the URL as written; the result names it without the login
    assert clones[0][0] == url
    assert result['url'] == shown and os.path.basename(result['path']) == folder
    assert 'hunter2-pw' not in str(result) and 'alice' not in result['url']
    inst.endInstance()


def test_a_configured_local_path_is_opened_in_place_and_never_deleted(tmp_path: Path) -> None:
    """A local repoPath is not a working area: each request opens it, and no request's end deletes it."""
    (tmp_path / '.git').mkdir()
    inst = _request(_git_global(str(tmp_path)))
    inst._repo()
    assert inst._git._repo_path == str(tmp_path) and inst._work_dir is None
    inst.endInstance()
    assert (tmp_path / '.git').is_dir()


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_nothing_of_a_caller_is_left_on_the_global() -> None:
    """After two callers' calls, the IGlobal holds only its configuration's location and credentials."""
    clones: list = []
    glb = _git_global('https://example.com/acme/tools.git')
    before = dict(vars(glb))
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        for _ in range(2):
            inst = _request(glb)
            inst._repo()
            _ok(_invoke(inst, 'git.init', {'path': 'scratch'}))
            inst.endInstance()
    assert vars(glb) == before
    assert set(vars(glb)) == {'config', 'repo_path', 'auth_type', 'username', 'token', 'ssh_key', 'ssh_passphrase'}


def test_the_tools_tell_the_agent_to_push_what_it_keeps() -> None:
    """The tools that make or change a working tree say it lasts one request and that pushing keeps the work."""
    for name in ('clone', 'init', 'write_file', 'commit'):
        assert 'push what you want to keep' in getattr(IInstance, name).__tool_meta__['description'], name
    assert 'outlives the request' in IInstance.push.__tool_meta__['description']

    # Only a cloned repository has a remote: none of them promises that pushing keeps an initialised one
    for name in ('init', 'push'):
        assert 'no remote' in getattr(IInstance, name).__tool_meta__['description'], name


def _cleanup_helpers() -> tuple:
    """The area cleanup (`_rmtree`) and its retry handler, reached through the module's globals (loaded with stubs)."""
    rmtree = IInstance.endInstance.__globals__['_rmtree']
    return rmtree, rmtree.__globals__['_force_writable_then_retry']


def test_the_area_is_removed_even_when_its_files_are_read_only(tmp_path) -> None:
    """libgit2 leaves pack files read-only on Windows: the cleanup clears the bit and removes the whole area."""
    # Step 1: an area holding a clone's read-only pack files and a read-only file of the caller's
    rmtree, _handler = _cleanup_helpers()
    area = tmp_path / 'rocketride_git_area'
    pack = area / 'repo' / '.git' / 'objects' / 'pack'
    pack.mkdir(parents=True)
    for locked in (pack / 'pack-1.pack', pack / 'pack-1.idx', area / 'notes.txt'):
        locked.write_bytes(b'x')
        os.chmod(locked, stat.S_IREAD)

    # Step 2: nothing of it is left
    rmtree(str(area))
    assert not area.exists()


def test_the_cleanup_handler_clears_the_read_only_bit_and_retries(tmp_path) -> None:
    """The handler shutil.rmtree calls on a failure makes the file writable and runs the failed call again."""
    _rmtree, handler = _cleanup_helpers()
    locked = tmp_path / 'pack-1.pack'
    locked.write_bytes(b'x')
    os.chmod(locked, stat.S_IREAD)

    # The retry records whether the file was writable when it ran: POSIX removes a read-only
    # file anyway, so the removal alone would not show the bit was cleared first
    writable_at_retry = []

    def retry(path: str) -> None:
        writable_at_retry.append(bool(os.stat(path).st_mode & stat.S_IWRITE))
        os.remove(path)

    handler(retry, str(locked), None)

    assert writable_at_retry == [True]
    assert not locked.exists()


def test_a_cleanup_failure_never_breaks_the_request(tmp_path) -> None:
    """A file the handler still cannot remove (already gone, here) is left quietly: cleanup is best effort."""
    _rmtree, handler = _cleanup_helpers()
    handler(os.remove, str(tmp_path / 'already-gone.pack'), None)


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_the_end_of_a_request_releases_every_repository_it_opened_before_deleting_the_area() -> None:
    """Each repository the request opened, one a later init replaced included, is released before its folder goes."""
    # Step 1: two repositories made in turn, the second replacing the first as the request's
    made: list = []

    def init_repository(path: str, **_kwargs: Any) -> MagicMock:
        """Answer each init with a repository of its own."""
        # A distinct repository per init, so each one's release is counted on its own
        repo = MagicMock()
        made.append(repo)
        return repo

    inst = _request(_git_global())
    with patch.object(_pygit2_stub, 'init_repository', side_effect=init_repository):
        _ok(_invoke(inst, 'git.init', {'path': 'first'}))
        _ok(_invoke(inst, 'git.init', {'path': 'second'}))

    # Step 2: the end of the request releases both, and only then deletes the area. The module was
    # loaded with stubbed imports and is not in sys.modules, so its names are reached through its globals
    instance_globals = IInstance.endInstance.__globals__
    delete, released = instance_globals['_rmtree'], []

    def rmtree(path: str) -> None:
        """Note how many times each repository was released when the area is deleted, then delete it."""
        released.append([repo.free.call_count for repo in made])
        delete(path)

    area = inst._work_dir
    with patch.dict(instance_globals, {'_rmtree': rmtree}):
        inst.endInstance()
    assert released == [[1, 1]] and not os.path.exists(area) and inst._made == []


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_init_never_reopens_the_configured_clone() -> None:
    """An init in a folder holding a repository (the configured clone's, by default) is refused, nothing replaced."""
    # Step 1: the request clones the configured URL into "repo"
    clones: list = []
    inst = _request(_git_global('https://example.com/acme/tools.git'))
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        cloned = inst._repo()
    (Path(clones[0][1]) / '.git').mkdir()

    # Step 2: init with the default path names that folder: refused, and the request keeps its clone
    assert 'exists and is not empty' in _err(_invoke(inst, 'git.init', {}))
    assert inst._git is cloned
    inst.endInstance()


@pytest.mark.parametrize('auth', ['none', 'token'])
def test_a_branch_the_remote_refuses_fails_the_push(auth: str) -> None:
    """A reference the remote refuses (a hook, a protected branch) is an error, whatever the authentication."""
    # Step 1: a repository on main whose remote reports each reference through the push callbacks
    wrapper = GitRepo(repo_path='', auth_type=auth, username='u', token='t')
    repo = wrapper._repo = MagicMock()
    repo.head_is_unborn = False
    repo.head.shorthand = 'main'
    remote = MagicMock()
    repo.remotes = {'origin': remote}

    # Step 2: a refused reference fails the call with the remote's reason
    remote.push.side_effect = lambda specs, callbacks: callbacks.push_update_reference(
        'refs/heads/main', 'pre-receive hook declined'
    )
    with pytest.raises(GitError, match='push rejected by the remote .*pre-receive hook declined'):
        wrapper.push(remote='origin')

    # Step 3: an accepted reference (no message) still reports the push as before
    remote.push.side_effect = lambda specs, callbacks: callbacks.push_update_reference('refs/heads/main', None)
    assert wrapper.push(remote='origin') == {'remote': 'origin', 'branch': 'main', 'status': 'pushed'}


def test_end_global_lets_go_of_the_credentials() -> None:
    """Once the node ends, its IGlobal holds no token, SSH key or passphrase."""
    # Step 1: a token configuration and an SSH one, as beginGlobal reads them
    glb = type('_Global', (IGlobal,), {'config': None})()
    glb.config = _Cfg(repoPath='', authType='token', username='u', token='t0ken', sshKey='KEY', sshPassphrase='pw')
    glb.beginGlobal()
    assert (glb.token, glb.ssh_key, glb.ssh_passphrase) == ('t0ken', 'KEY', 'pw')

    # Step 2: endGlobal clears every secret
    glb.endGlobal()
    assert (glb.token, glb.ssh_key, glb.ssh_passphrase) == ('', '', '')


def test_end_global_lets_go_of_a_repository_url_that_carries_a_token() -> None:
    """A remote URL with a user name and token in it is a credential too: endGlobal clears it and the user name."""
    glb = type('_Global', (IGlobal,), {'config': None})()
    glb.config = _Cfg(
        repoPath='https://user:t0ken@example.com/org/repo.git', authType='token', username='user', token='t0ken'
    )
    glb.beginGlobal()
    assert glb.repo_path == 'https://user:t0ken@example.com/org/repo.git'

    glb.endGlobal()
    assert (glb.repo_path, glb.username, glb.token) == ('', '', '')


def test_the_node_passes_its_lints() -> None:
    """The node lint finds nothing: nothing is released in flush or close, and no state key lacks the provider."""
    script = Path(__file__).resolve().parents[3] / 'scripts' / 'lint-node-code.py'
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_git', script)
    lint = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(lint)  # type: ignore[union-attr]
    node = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_git'
    assert [str(finding) for finding in lint.lint_node(node)] == []


# ---------------------------------------------------------------------------
# The configured credentials go only to the configured repository's host
# ---------------------------------------------------------------------------

#: The credential types offered to the callbacks: both, so the URL alone decides what they give
_ANY_CREDENTIAL = _tool_git.git_repo._GIT_CREDENTIAL_USERPASS_PLAINTEXT | _tool_git.git_repo._GIT_CREDENTIAL_SSH_KEY

_TOKEN = 's3cret-token'
_KEY = '-----BEGIN OPENSSH PRIVATE KEY-----\nkey\n-----END OPENSSH PRIVATE KEY-----\n'
_HTTPS_CONFIGURED = 'https://git.example.com/acme/tools.git'
_SSH_CONFIGURED = 'git@git.example.com:acme/tools.git'


def _auth_global(repo_path: str, auth_type: str) -> IGlobal:
    """An IGlobal after beginGlobal, configured with ``repo_path`` and a token or an SSH key."""
    glb = type('_Global', (IGlobal,), {'config': None})()
    glb.config = _Cfg(
        repoPath=repo_path, authType=auth_type, username='alice', token=_TOKEN, sshKey=_KEY, sshPassphrase=''
    )
    glb.beginGlobal()
    return glb


def _clone_asking_for_credentials(given: list):
    """A stand-in for pygit2.clone_repository that asks its callbacks for credentials for the URL, as libgit2 does.

    What the callbacks give is recorded; a refusal is recorded and fails the clone, as it fails libgit2's.
    """

    def clone_repository(url: str, path: str, callbacks: Any = None, **_kwargs: Any) -> MagicMock:
        """Hand over the fetch options and ask for credentials for ``url``, then answer as a fresh clone on main."""
        try:
            callbacks.fetch_options = SimpleNamespace()
            given.append(callbacks.credentials(url, None, _ANY_CREDENTIAL))
        except GitError as exc:
            given.append(exc)
            raise
        os.makedirs(path)
        repo = MagicMock()
        repo.head_is_unborn = False
        repo.head.shorthand = 'main'
        return repo

    return clone_repository


def _fetch_asking_for_credentials(url: str):
    """A stand-in for Remote.fetch that hands its callbacks the fetch options, as pygit2 does, and asks for ``url``."""

    def fetch(refspecs: Any, callbacks: Any) -> Any:
        """Hand over the fetch options, then ask for credentials for ``url``."""
        callbacks.fetch_options = SimpleNamespace()
        return callbacks.credentials(url, None, _ANY_CREDENTIAL)

    return fetch


def _clone_with(glb: IGlobal, url: str) -> tuple:
    """The agent's clone of ``url`` on ``glb``: the tool's result, what the callbacks gave, and the credential calls."""
    given: list = []
    inst = _request(glb)
    with (
        patch.object(_pygit2_stub, 'clone_repository', side_effect=_clone_asking_for_credentials(given)),
        patch.object(_pygit2_stub, 'UserPass') as user_pass,
        patch.object(_pygit2_stub, 'Keypair') as keypair,
    ):
        result = _invoke(inst, 'git.clone', {'url': url})
    inst.endInstance()
    return result, given, user_pass, keypair


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize(
    'url',
    [
        'https://elsewhere.example/acme/tools.git',
        'http://git.example.com/acme/tools.git',
        'https://git.example.com:8443/acme/tools.git',
        'https://git.example.com@elsewhere.example/acme/tools.git',
        'https://git.example.com.elsewhere.example/acme/tools.git',
        'ssh://git@git.example.com/acme/tools.git',
        'file:///srv/git/tools.git',
        '/srv/git/tools.git',
    ],
)
def test_the_token_is_not_given_to_a_clone_url_on_another_host(url: str) -> None:
    """A clone URL whose scheme, host or port is not the configured repository's gets no token."""
    result, given, user_pass, _keypair = _clone_with(_auth_global(_HTTPS_CONFIGURED, 'token'), url)
    assert user_pass.call_count == 0
    assert len(given) == 1 and isinstance(given[0], GitError)
    assert 'only to the configured repository' in _err(result) and _TOKEN not in _err(result)


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_a_token_configured_for_a_sharp_s_host_is_never_given_to_the_ss_host() -> None:
    # Failing first: Python's IDNA 2003 codec maps 'ß' to 'ss', so faß.de and fass.de were one endpoint and the token
    # configured for one went to the other. The HTTP clients and libgit2 send faß.de as xn--fa-hia.de
    configured = 'https://faß.de/acme/tools.git'
    result, given, user_pass, _keypair = _clone_with(_auth_global(configured, 'token'), 'https://fass.de/acme/x.git')
    assert user_pass.call_count == 0
    assert len(given) == 1 and isinstance(given[0], GitError)
    assert _TOKEN not in _err(result)


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_a_token_configured_for_a_sharp_s_host_is_given_to_its_punycode_spelling() -> None:
    configured = 'https://faß.de/acme/tools.git'
    result, given, user_pass, _keypair = _clone_with(
        _auth_global(configured, 'token'), 'https://xn--fa-hia.de/acme/other.git'
    )
    _ok(result)
    user_pass.assert_called_once_with('alice', _TOKEN)


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize(
    'configured, url',
    [
        (_HTTPS_CONFIGURED, 'https://git.example.com/acme/other.git'),
        (_HTTPS_CONFIGURED, 'https://GIT.Example.COM/acme/other.git'),
        (_HTTPS_CONFIGURED, 'https://git.example.com:443/acme/other.git'),
        (_HTTPS_CONFIGURED, 'https://bob@git.example.com/acme/other.git'),
        ('https://alice:t0ken@git.example.com/acme/tools.git', 'https://git.example.com/acme/other.git'),
        ('https://b\u00fccher.example/acme/tools.git', 'https://xn--bcher-kva.example/acme/other.git'),
    ],
)
def test_the_token_is_still_given_to_the_configured_host(configured: str, url: str) -> None:
    """A clone URL on the configured repository's scheme, host and port gets the configured token."""
    result, given, user_pass, _keypair = _clone_with(_auth_global(configured, 'token'), url)
    _ok(result)
    user_pass.assert_called_once_with('alice', _TOKEN)
    assert given == [user_pass.return_value]


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize(
    'url',
    [
        'git@elsewhere.example:acme/tools.git',
        'elsewhere.example:acme/tools.git',
        'ssh://git@git.example.com:2222/acme/tools.git',
        'ssh://git@elsewhere.example/acme/tools.git',
        'https://git.example.com/acme/tools.git',
        'file:///srv/git/tools.git',
        'C:/srv/git/tools.git',
    ],
)
def test_the_ssh_key_is_not_given_to_a_clone_url_on_another_host(url: str) -> None:
    """A clone URL whose scheme, host or port is not the configured repository's gets no SSH key."""
    result, given, _user_pass, keypair = _clone_with(_auth_global(_SSH_CONFIGURED, 'ssh'), url)
    assert keypair.call_count == 0
    assert len(given) == 1 and isinstance(given[0], GitError)
    assert 'only to the configured repository' in _err(result)


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize(
    'url',
    [
        'git@git.example.com:acme/other.git',
        'git@GIT.example.com:acme/other.git',
        'ssh://git@git.example.com/acme/other.git',
        'ssh://deploy@git.example.com:22/acme/other.git',
    ],
)
def test_the_ssh_key_is_still_given_to_the_configured_host(url: str) -> None:
    """A clone URL on the configured repository's SSH host and port gets the configured key."""
    result, given, _user_pass, keypair = _clone_with(_auth_global(_SSH_CONFIGURED, 'ssh'), url)
    _ok(result)
    assert keypair.call_count == 1 and given == [keypair.return_value]


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize('auth', ['token', 'ssh'])
def test_with_no_configured_remote_no_clone_url_gets_the_credentials(auth: str) -> None:
    """With no remote URL configured there is no host the credentials are for, so no clone URL gets them."""
    url = _HTTPS_CONFIGURED if auth == 'token' else _SSH_CONFIGURED
    result, _given, user_pass, keypair = _clone_with(_auth_global('', auth), url)
    assert user_pass.call_count == 0 and keypair.call_count == 0
    assert 'only to the configured repository' in _err(result)


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_fetch_in_a_clone_of_another_host_gets_no_token() -> None:
    """A later fetch in the agent's clone of another host gets no token either: its remote is that host."""
    # Step 1: the agent clones a public repository on another host, which asks for nothing
    url = 'https://elsewhere.example/acme/tools.git'
    clones: list = []
    inst = _request(_auth_global(_HTTPS_CONFIGURED, 'token'))
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        _ok(_invoke(inst, 'git.clone', {'url': url}))

    # Step 2: its remote asks for credentials on fetch; the callbacks give none
    remote = inst._git._repo.remotes.__getitem__.return_value
    remote.fetch.side_effect = _fetch_asking_for_credentials(url)
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        assert 'only to the configured repository' in _err(_invoke(inst, 'git.fetch', {}))
    assert user_pass.call_count == 0
    inst.endInstance()


def test_a_configured_local_repository_still_fetches_from_its_remote_with_the_token(tmp_path: Path) -> None:
    """A local repoPath's own remotes are the configured hosts: a fetch from its origin gets the token."""
    # Step 1: a local repository whose origin is on a host; no remote URL is configured
    origin = MagicMock(url='https://git.example.com/acme/tools.git', push_url=None)
    local = MagicMock()
    local.remotes.__iter__.side_effect = lambda: iter([origin])
    local.remotes.__getitem__.return_value = origin
    origin.fetch.side_effect = _fetch_asking_for_credentials(origin.url)
    inst = _request(_auth_global(str(tmp_path), 'token'))

    # Step 2: the fetch asks for credentials for the origin's URL and gets the token
    with (
        patch.object(_pygit2_stub, 'Repository', return_value=local),
        patch.object(_pygit2_stub, 'UserPass') as user_pass,
    ):
        _ok(_invoke(inst, 'git.fetch', {}))
    user_pass.assert_called_once_with('alice', _TOKEN)
    inst.endInstance()


# ---------------------------------------------------------------------------
# A redirect from the configured host to another host carries no credentials
# ---------------------------------------------------------------------------


def _self_signed_localhost(folder: Path) -> tuple:
    """A certificate and key for ``localhost``, written into ``folder``; the paths of both."""
    x509 = pytest.importorskip('cryptography.x509')
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    # Step 1: a key and a one-day certificate naming localhost
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, 'localhost')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
        .sign(key, hashes.SHA256())
    )

    # Step 2: both as PEM files
    cert_path, key_path = folder / 'localhost.pem', folder / 'localhost.key'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return str(cert_path), str(key_path)


class _DualStackServer(ThreadingHTTPServer):
    """A stand-in server on every loopback address, IPv6 and IPv4, so ``localhost`` reaches it either way."""

    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self) -> None:
        """Accept IPv4 on the IPv6 socket too, then bind."""
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


class _LoopbackServer(ThreadingHTTPServer):
    """A stand-in server on 127.0.0.1."""

    daemon_threads = True


def _stand_in(name: str, seen: list, answer) -> type:
    """A request handler that records each GET as (server, Authorization header) and answers with ``answer``."""

    class Handler(BaseHTTPRequestHandler):
        """Records the request, then sends the status and headers ``answer`` gives for it."""

        def log_message(self, *_args: Any) -> None:
            """Keep the test output quiet."""

        def do_GET(self) -> None:
            """Record the request and answer it, with no body."""
            auth = self.headers.get('Authorization')
            seen.append((name, auth))
            status, headers = answer(self.path, auth)
            self.send_response(status)
            for header, value in headers.items():
                self.send_header(header, value)
            self.send_header('Content-Length', '0')
            self.end_headers()

    return Handler


@contextlib.contextmanager
def _redirect_to_another_host(folder: Path, ask_first: bool):
    """The configured host, on http://127.0.0.1, redirecting every request to another host, https://localhost.

    With ``ask_first`` the configured host asks for credentials (401) until a request carries them, and only
    then redirects; otherwise it redirects at once and the other host asks. The other host asks for
    credentials until a request carries them, then answers 404. Yields the configured URL, the other host's
    URL and the list of (server, Authorization header) for every request either received.
    """
    seen: list = []
    basic = {'WWW-Authenticate': 'Basic realm="git"'}

    # Step 1: the other host, over TLS with a certificate of its own; IPv4 only where IPv6 is not there
    def other_answer(_path: str, auth: Optional[str]) -> tuple:
        return (404, {}) if auth else (401, basic)

    handler = _stand_in('other', seen, other_answer)
    try:
        other = _DualStackServer(('::', 0), handler)
    except OSError:
        other = _LoopbackServer(('127.0.0.1', 0), handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*_self_signed_localhost(folder))
    other.socket = context.wrap_socket(other.socket, server_side=True)
    other_url = f'https://localhost:{other.server_address[1]}'

    # Step 2: the configured host, redirecting to the same path on the other host
    def configured_answer(path: str, auth: Optional[str]) -> tuple:
        return (401, basic) if ask_first and not auth else (302, {'Location': other_url + path})

    configured = _LoopbackServer(('127.0.0.1', 0), _stand_in('configured', seen, configured_answer))

    # Step 3: both serve until the test ends
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (configured, other)]
    for thread in threads:
        thread.start()
    try:
        yield f'http://127.0.0.1:{configured.server_address[1]}/repo.git', other_url, seen
    finally:
        for server in (configured, other):
            server.shutdown()
            server.server_close()


@pytest.mark.integration
@pytest.mark.parametrize('ask_first', [True, False], ids=['redirect-after-credentials', 'redirect-before-credentials'])
@pytest.mark.parametrize('operation', ['clone', 'fetch', 'push'])
def test_a_redirect_to_another_host_carries_no_credentials(
    tmp_path, real_git_modules, monkeypatch, operation: str, ask_first: bool
) -> None:
    """A redirect from the configured host to another host is not followed with the token, by clone, fetch or push."""
    pygit2_module, module = real_git_modules

    # Step 1: the other host's certificate is taken as valid, as a public host's would be; every credential
    # the callbacks give is recorded with the URL they gave it for
    monkeypatch.setattr(module._Callbacks, 'certificate_check', lambda *_args: True, raising=False)
    given: list = []
    ask = module._TokenCallbacks.credentials

    def recorded(self: Any, url: str, username_from_url: Optional[str], allowed_types: int) -> Any:
        credential = ask(self, url, username_from_url, allowed_types)
        given.append(url)
        return credential

    monkeypatch.setattr(module._TokenCallbacks, 'credentials', recorded)

    with _redirect_to_another_host(tmp_path, ask_first) as (configured_url, other_url, seen):
        # Step 2: the operation on the configured repository, with its token; it fails, as nothing is served
        if operation == 'clone':
            wrapper = module.GitRepo(
                repo_path='', auth_type='token', username='alice', token=_TOKEN, credential_url=configured_url
            )
            with pytest.raises(module.GitError):
                wrapper.clone(url=configured_url, path=str(tmp_path / 'work'))
        else:
            repo, _ = _temporary_repo(pygit2_module, tmp_path / 'local')
            repo.remotes.create('origin', configured_url)
            wrapper = module.GitRepo(
                repo_path=str(tmp_path / 'local'), auth_type='token', username='alice', token=_TOKEN
            )
            with pytest.raises(module.GitError):
                getattr(wrapper, operation)(remote='origin')
        wrapper.close()

    # Step 3: the other host received no Authorization header, and no credential was given for its URL
    assert [auth for server, auth in seen if server == 'other' and auth] == []
    assert all(not url.startswith(other_url) for url in given)
    assert ('configured', None) in seen


# ---------------------------------------------------------------------------
# A call whose options do not refuse redirects to another host is refused
# ---------------------------------------------------------------------------

#: The configured repository's endpoints, as the callbacks hold them
_CONFIGURED_HOSTS = frozenset({('https', 'git.example.com', 443), ('ssh', 'git.example.com', 22)})


class _NoRedirectSetting:
    """Options from a pygit2 with no redirect setting: an assignment to one fails, as a C struct's unknown field does."""

    __slots__ = ('proxy_opts',)


class _RedirectSettingIgnored:
    """Options that take an assignment to the redirect setting and still read back as following redirects."""

    @property
    def follow_redirects(self) -> int:
        """Follow redirects to another host, whatever was assigned."""
        return 0

    @follow_redirects.setter
    def follow_redirects(self, _value: Any) -> None:
        """Ignore the assignment."""


def _credential_callbacks(auth: str) -> Any:
    """Token or SSH callbacks for the configured repository, as ``GitRepo`` builds them for one call."""
    if auth == 'token':
        return _tool_git.git_repo._TokenCallbacks('alice', _TOKEN, _CONFIGURED_HOSTS)
    return _tool_git.git_repo._SshCallbacks(_KEY, '', _CONFIGURED_HOSTS)


@pytest.mark.parametrize('stand_in', [_NoRedirectSetting, _RedirectSettingIgnored], ids=['missing', 'ignored'])
@pytest.mark.parametrize('options', ['fetch_options', 'push_options'])
def test_options_that_do_not_refuse_redirects_refuse_the_call(options: str, stand_in: type) -> None:
    """Options whose redirect setting is missing or does not read back as off refuse the call before it connects."""
    callbacks = _credential_callbacks('token')
    with pytest.raises(GitError, match='The remote call is refused'):
        setattr(callbacks, options, stand_in())


@pytest.mark.parametrize('auth', ['token', 'ssh'])
def test_no_credential_is_given_in_a_call_whose_options_never_came(auth: str) -> None:
    """A credential asked for in a call whose fetch or push options never reached the callbacks is refused."""
    callbacks = _credential_callbacks(auth)
    url = _HTTPS_CONFIGURED if auth == 'token' else _SSH_CONFIGURED
    with (
        patch.object(_pygit2_stub, 'UserPass') as user_pass,
        patch.object(_pygit2_stub, 'Keypair') as keypair,
        pytest.raises(GitError, match='The remote call is refused'),
    ):
        callbacks.credentials(url, None, _ANY_CREDENTIAL)
    assert user_pass.call_count == 0 and keypair.call_count == 0


@pytest.mark.integration
@pytest.mark.parametrize('kind', ['fetch', 'push'])
def test_the_installed_pygit2_takes_the_redirect_setting(real_git_modules, kind: str) -> None:
    """The installed pygit2 hands its fetch and push options to the callbacks, and they read back as refusing."""
    _pygit2_module, module = real_git_modules
    from pygit2 import callbacks as pygit2_callbacks

    # Step 1: the options pygit2 builds for a call, handed to the node's callbacks as pygit2 hands them
    callbacks = module._Callbacks()
    with getattr(pygit2_callbacks, f'git_{kind}_options')(callbacks):
        opts = getattr(callbacks, f'{kind}_options')

        # Step 2: they reached the callbacks, with redirects to another host turned off
        assert opts is not None and opts.follow_redirects == module._GIT_REMOTE_REDIRECT_NONE


# ---------------------------------------------------------------------------
# A path into .git in another letter case is refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('path', ['.GIT/config', '.Git/HEAD', '.gIt/hooks/pre-commit'])
def test_a_path_into_git_in_another_case_is_refused(tmp_path: Path, path: str) -> None:
    """write_file and stage refuse a path into .git spelled in another case, as a case-insensitive filesystem reads it."""
    # Step 1: a working tree with its .git folder
    workdir = tmp_path / 'repo'
    (workdir / '.git' / 'hooks').mkdir(parents=True)
    for name in ('config', 'HEAD'):
        (workdir / '.git' / name).write_text('original', encoding='utf-8')

    # Step 2: both refuse it, and nothing under .git changed
    repo = _repo_with_workdir(str(workdir))
    with pytest.raises(GitError, match='inside the .git directory'):
        repo.write_file(path, '[core] hooksPath = /tmp')
    with pytest.raises(GitError, match='inside the .git directory'):
        repo.stage(paths=[path])
    assert sorted(p.name for p in (workdir / '.git').iterdir()) == ['HEAD', 'config', 'hooks']
    assert (workdir / '.git' / 'config').read_text(encoding='utf-8') == 'original'
    assert (workdir / '.git' / 'HEAD').read_text(encoding='utf-8') == 'original'
    assert list((workdir / '.git' / 'hooks').iterdir()) == []


@pytest.mark.parametrize('flavour', [PurePosixPath, PureWindowsPath], ids=['posix', 'windows'])
@pytest.mark.parametrize('path', ['.GIT/config', '.Git/HEAD', '.git/config'])
def test_the_git_folder_check_ignores_case_in_either_path_flavour(flavour: type, path: str) -> None:
    """A POSIX path compares with case, though macOS's default filesystem ignores it: the check refuses either way."""
    workdir = flavour('/srv/repo')
    assert _tool_git.git_repo._in_git_dir(workdir / path, workdir)
    assert not _tool_git.git_repo._in_git_dir(workdir / 'docs' / '.git-notes', workdir)


# ---------------------------------------------------------------------------
# A repository URL with a # or a host part that is not a plain host is refused
# ---------------------------------------------------------------------------

#: Repository URLs whose host part, read as libgit2 reads it (up to the first /, the host after the last @),
#: is not a plain host, or that have a #; the configured host is git.example.com
_NOT_PLAIN_URLS = {
    'question-mark': 'https://git.example.com?@elsewhere.example/acme/tools.git',
    'question-mark-after-port': 'https://git.example.com:443?x@elsewhere.example/acme/tools.git',
    'hash': 'https://git.example.com#@elsewhere.example/acme/tools.git',
    'backslash': 'https://git.example.com\\@elsewhere.example/acme/tools.git',
    'second-at': 'https://alice@git.example.com@elsewhere.example/acme/tools.git',
    'percent': 'https://git.example.com%2f@elsewhere.example/acme/tools.git',
    'ipv6-zone': 'https://[fe80::1%25eth0]/acme/tools.git',
    'tab': 'https://git.example.com\t@elsewhere.example/acme/tools.git',
    'newline': 'https://git.example.com\n@elsewhere.example/acme/tools.git',
    'control': 'https://git.example.com\x00@elsewhere.example/acme/tools.git',
    'empty-host': 'https:///acme/tools.git',
    'user-and-no-host': 'https://alice@/acme/tools.git',
    'port-out-of-range': 'https://git.example.com:99999/acme/tools.git',
    'ssh-question-mark': 'ssh://git@git.example.com?@elsewhere.example/acme/tools.git',
    'short-form-question-mark': 'git@git.example.com?@elsewhere.example:acme/tools.git',
    'short-form-at-after-colon': 'git.example.com:x@elsewhere.example:acme/tools.git',
    'hash-in-path': 'https://git.example.com/acme/tools.git#main',
    'hash-in-short-form-path': 'git@git.example.com:acme/tools.git#@elsewhere.example:acme/tools.git',
}


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize('url', list(_NOT_PLAIN_URLS.values()), ids=list(_NOT_PLAIN_URLS))
def test_a_repository_url_whose_host_part_is_not_plain_is_refused(url: str) -> None:
    """Such a clone URL is refused before anything connects, no credential is asked for, and it has no endpoint."""
    result, given, user_pass, keypair = _clone_with(_auth_global(_HTTPS_CONFIGURED, 'token'), url)
    assert 'The repository URL is refused' in _err(result)
    assert given == [] and user_pass.call_count == 0 and keypair.call_count == 0
    assert _tool_git.git_repo._endpoint(url) is None


@pytest.mark.parametrize(
    'url, endpoint',
    [
        ('https://git.example.com/acme/tools.git?x=1', ('https', 'git.example.com', 443)),
        ('https://alice:t0ken@Git.Example.COM.:8443/acme/tools.git', ('https', 'git.example.com', 8443)),
        ('https://[::1]:8443/acme/tools.git', ('https', '::1', 8443)),
        ('git@git.example.com:acme/to@ols.git', ('ssh', 'git.example.com', 22)),
        # As the clients send it (IDNA 2008, UTS 46), never Python's IDNA 2003 'fass.de' (red on the codec)
        ('https://Faß.De/acme/tools.git', ('https', 'xn--fa-hia.de', 443)),
    ],
)
def test_the_endpoint_of_a_plain_host_part(url: str, endpoint: tuple) -> None:
    """A plain host part gives the endpoint libgit2 connects to; a ? or @ after the first / is in the path."""
    assert _tool_git.git_repo._endpoint(url) == endpoint
    assert not _tool_git.git_repo._url_refused(url)


class _HostRecorder(BaseHTTPRequestHandler):
    """Records each GET as (the listener's address, its port, the Host header) and answers 404."""

    def log_message(self, *_args: Any) -> None:
        """Keep the test output quiet."""

    def do_GET(self) -> None:
        """Record the request and answer 404, with no body."""
        self.server.seen.append((self.server.server_address[0], self.server.server_address[1], self.headers['Host']))
        self.send_response(404)
        self.send_header('Content-Length', '0')
        self.end_headers()


class _V6OnlyServer(ThreadingHTTPServer):
    """A stand-in server on an IPv6 address only."""

    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self) -> None:
        """Take IPv6 only, so the IPv4 listener on the same port is a separate one."""
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


@contextlib.contextmanager
def _loopback_listeners():
    """Listeners on 127.0.0.1 and, where the machine has IPv6, [::1], on one port; yields the port and the requests."""
    seen: list = []
    for _attempt in range(20):
        # Step 1: IPv4 on a free port, then IPv6 on the same port; another port when that one is taken
        servers = [_LoopbackServer(('127.0.0.1', 0), _HostRecorder)]
        port = servers[0].server_address[1]
        try:
            servers.append(_V6OnlyServer(('::1', port), _HostRecorder))
        except OSError as exc:
            if socket.has_ipv6 and getattr(exc, 'errno', None) in (48, 98, 10048):
                servers[0].server_close()
                continue
        break

    # Step 2: both record into one list and serve until the test ends
    for server in servers:
        server.seen = seen
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield port, seen
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


@pytest.mark.integration
@pytest.mark.parametrize(
    'form',
    [
        'http://127.0.0.1:{port}/acme/tools.git',
        'http://localhost.:{port}/acme/tools.git',
        'http://LocalHost:{port}/acme/tools.git',
        'http://alice@127.0.0.1:{port}/acme/tools.git',
        'http://alice:pw@127.0.0.1:{port}/acme/tools.git',
        'http://[::1]:{port}/acme/tools.git',
        'http://127.0.0.1:{port}/acme/tools.git?x=1',
    ],
    ids=['plain', 'trailing-dot', 'mixed-case', 'user', 'user-and-password', 'ipv6', 'query-after-path'],
)
def test_libgit2_connects_to_the_endpoint_the_gate_reads(tmp_path, real_git_modules, form: str) -> None:
    """For each URL form the gate accepts, libgit2 connects to the gate's host and port, and names that host.

    The URL names a loopback listener, by address or by a spelling of localhost, so nothing leaves the machine.
    """
    _pygit2_module, module = real_git_modules
    if '[::1]' in form and not socket.has_ipv6:
        pytest.skip('no IPv6 on this machine')

    with _loopback_listeners() as (port, seen):
        # Step 1: the gate's endpoint for the URL
        url = form.format(port=port)
        scheme, host, gate_port = module._endpoint(url)

        # Step 2: the clone through the wrapper, which fails at the listener's 404
        wrapper = module.GitRepo(repo_path='')
        with pytest.raises(module.GitError):
            wrapper.clone(url=url, path=str(tmp_path / 'work'))
        wrapper.close()

    # Step 3: libgit2 reached the listener on the gate's port, and its Host header names the gate's host
    assert seen, 'libgit2 connected to no listener'
    address, listener_port, host_header = seen[0]
    named, _, named_port = host_header.rpartition(':')
    named = named.strip('[]').rstrip('.').lower()
    assert (scheme, listener_port, int(named_port)) == ('http', gate_port, gate_port)
    assert named == host
    if host in ('127.0.0.1', '::1'):
        assert address == host


# ---------------------------------------------------------------------------
# A URL's password never appears in an error, ssh:// included
# ---------------------------------------------------------------------------

_PASSWORD_URLS = [
    'ssh://deploy:hunter2@git.example.com/acme/tools.git',
    'ssh://deploy:hunter2@git.example.com:2222/acme/tools.git',
    'git+ssh://deploy:hunter2@git.example.com/acme/tools.git',
    'http://deploy:hunter2@git.example.com/acme/tools.git',
]


@pytest.mark.parametrize('url', _PASSWORD_URLS)
def test_a_url_password_never_appears_in_an_error(url: str) -> None:
    """An ssh:// (or any scheme's) user and password are redacted from error text, alone or through a tool."""
    # Step 1: the scrubber, on a library error that echoes the URL
    message = _tool_git.git_repo.scrub_credentials(Exception(f'unable to access {url}: authentication failed'))
    assert 'hunter2' not in message and 'deploy' not in message
    assert '://<redacted>@git.example.com' in message

    # Step 2: a library error raised through a tool comes back to the agent without the password
    inst = _make_instance()
    inst._git.fetch.side_effect = _pygit2_stub.GitError(f'unable to access {url}')
    assert 'hunter2' not in _err(_invoke(inst, 'git.fetch', {}))


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize('url', _PASSWORD_URLS[:2])
def test_a_failed_clone_of_a_configured_ssh_url_is_an_error_without_its_password(url: str) -> None:
    """A configured ssh:// clone that fails reports neither the user nor the password the URL carries."""
    inst = _request(_git_global(url))
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_pygit2_stub.GitError(f'cannot reach {url}')):
        message = _err(_invoke(inst, 'git.ls_files', {}))
    assert 'failed to clone' in message and 'hunter2' not in message and 'deploy' not in message
    inst.endInstance()


@pytest.mark.parametrize(
    'url',
    [
        *_PASSWORD_URLS,
        'https://deploy:hunter2@git.example.com/acme/tools.git',
        'ftp://deploy:hunter2@git.example.com/acme/tools.git',
        'ssh://deploy:hunter2@git.example.com',
    ],
)
def test_scrubbing_keeps_the_scheme_and_host_of_every_url(url: str) -> None:
    """Each URL's user part is redacted and its scheme and host kept, with two URLs in one message."""
    scheme = url.partition('://')[0]
    message = _tool_git.git_repo.scrub_credentials(Exception(f'first {url} then {url} end'))
    assert 'hunter2' not in message and 'deploy' not in message
    assert message.count(f'{scheme}://<redacted>@git.example.com') == 2


@pytest.mark.parametrize('tail', ['', '://', '://user:pw@'], ids=['letters', 'then-scheme-separator', 'then-user'])
def test_scrubbing_a_long_run_of_letters_takes_one_pass(tail: str) -> None:
    """A remote's long message is scrubbed in one pass: no regular expression, and no time to speak of.

    The scrubber names no ``re`` module or compiled pattern, so no pattern can rescan the run of letters
    from each of its positions; the generous time bound only catches a scan that is quadratic all the same.
    """
    # Step 1: the scrubber uses no regular expression
    module = _tool_git.git_repo
    names = set(module.scrub_credentials.__code__.co_names)
    patterns = {name for name in names if name == 're' or isinstance(getattr(module, name, None), re.Pattern)}
    assert patterns == set(), names

    # Step 2: 64,000 letters, then the tail, scrubbed whole, in well under a second
    text = 'a' * 64000 + tail
    started = time.perf_counter()
    message = module.scrub_credentials(Exception(text))
    assert time.perf_counter() - started < 1.0
    assert message == ('a' * 64000 + '://<redacted>@' if tail == '://user:pw@' else text)
