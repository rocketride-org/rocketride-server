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
The path the File Store sink reports is one its caller's own ``fs_*`` calls read as-is.

The sink writes through ``self.files``, rooted at the ``.node-storage`` folder
of the caller's files, and reports each file on the ``json`` lane. A pipe run
hands that report to its caller (``response_json``, the MCP pipe result), who
reads the file with ``fs_read`` in their own tree. The sink once reported the
path relative to ``self.files`` (``output/x.md``), which the caller's tree does
not have: their ``fs_read`` answered "File not found" (h5).

The real node runs on the real server-side door handlers over a filesystem
store (``framework.replicas``); the caller then reads through the same store as
a session does (``Store.file_store`` with the caller's account, as
``rrext_store`` serves the SDK's and MCP's ``fs_read``).
"""

from __future__ import annotations

import sys
from typing import Any, List, Optional, Tuple

import pytest

from ai.account.models import AccountInfo, RequestContext
from ai.account.store import Store, StorageNotFoundError

from .framework.replicas import NODES_DIR, Call, Caller, Owner, Replica, ReplicaServer

NODE_DIR = NODES_DIR / 'tool_filesystem'
NODE_ID = 'store_1'

NOTE = 'Decided: the launch moves to 9 March. Owner: Priya.'

#: The run's user is alice; the sink writes in the .node-storage of whoever calls.
ALICE = Caller(userId='alice', orgId='org-1', teams=(('team-1', 'Alpha'),))
BOB = Caller(userId='bob', orgId='org-1', teams=(('team-1', 'Alpha'),))


def _owner(**config: Any) -> Owner:
    """A person's control of the File Store sink, with these node settings."""
    return Owner(orgId='org-1', userId='alice', teamId='team-1', config=tuple(config.items()))


def _account(caller: Caller, team_permissions: Tuple[str, ...] = ()) -> AccountInfo:
    """The caller's session account, with these permissions on each of their teams."""
    account = caller.account()
    for team in account.organization['teams']:
        team['permissions'] = list(team_permissions)
    return account


def _save(server: ReplicaServer, owner: Owner, caller: Caller, text: str) -> List[str]:
    """Run the sink once for ``caller`` on the text lane: the paths it reported on the json lane."""
    replica = Replica(server, NODE_DIR, 'filestore', NODE_ID)
    try:
        outputs = replica.call(Call(owner=owner, caller=caller, invoke=lambda instance: instance.writeText(text)))
    finally:
        replica.end()
    return [args[0]['path'] for name, args in outputs if name == 'writeJson']


def _read(server: ReplicaServer, account: AccountInfo, path: str) -> Optional[bytes]:
    """The file at ``path`` as this session's ``fs_read`` sees it, None when it is not there or refused."""
    files = Store.file_store(RequestContext(account_info=account, conn_id='conn-1', source='local'))
    try:
        return server._run(files.read(path))
    except (StorageNotFoundError, PermissionError):
        return None


def test_the_reported_path_is_what_the_callers_fs_read_takes_as_is():
    """The caller reads the reported path, unchanged, and gets the bytes the sink wrote; the bare one is not there."""
    with ReplicaServer() as server:
        [path] = _save(server, _owner(), ALICE, NOTE)
        assert _read(server, _account(ALICE), path) == NOTE.encode(), (
            f'her fs_read of the reported {path!r} found no file'
        )
        assert path.startswith('.node-storage/output/') and path.endswith('.md'), path
        # The spelling relative to self.files, which the sink used to report, names no file of hers
        assert _read(server, _account(ALICE), path.removeprefix('.node-storage/')) is None


def test_the_reported_path_reaches_nothing_another_caller_could_not():
    """Bob, in alice's org and team, reads the same path in his own tree: alice's file is not there for him."""
    with ReplicaServer() as server:
        [path] = _save(server, _owner(), ALICE, NOTE)
        assert _read(server, _account(BOB), path) is None
        # His own run of the same control writes in his own folder, and only he reads it back
        [his] = _save(server, _owner(), BOB, 'bob note')
        assert _read(server, _account(BOB), his) == b'bob note'
        assert _read(server, _account(ALICE), his) != b'bob note'


def test_a_target_directory_naming_a_team_reports_the_teams_folder():
    """A targetDir of "@Alpha/team-out/" lands in the team's .node-storage, reported as "@Alpha/.node-storage/...", which the member reads."""
    with ReplicaServer() as server:
        [path] = _save(server, _owner(targetDir='@Alpha/team-out/'), ALICE, NOTE)
        assert _read(server, _account(ALICE, ('task.store',)), path) == NOTE.encode(), (
            f'her fs_read of the reported {path!r} found no file'
        )
        assert path.startswith('@Alpha/.node-storage/team-out/'), path
        # Not in her own tree under any spelling of it
        assert _read(server, _account(ALICE, ('task.store',)), path.removeprefix('@Alpha/')) is None


@pytest.mark.parametrize(
    ('store_path', 'reported'),
    [
        ('output/a.md', '.node-storage/output/a.md'),
        ('a.md', '.node-storage/a.md'),
        ('deep/er/a.md', '.node-storage/deep/er/a.md'),
        ('@me/out/a.md', '@me/.node-storage/out/a.md'),
        ('@Alpha/out/a.md', '@Alpha/.node-storage/out/a.md'),
        ('@org/out/a.md', '@org/.node-storage/out/a.md'),
        ('=team/t-1/out/a.md', '=team/t-1/.node-storage/out/a.md'),
    ],
)
def test_caller_path_puts_the_folder_after_any_scope_word(store_path, reported):
    """The folder goes first, or right after the scope word the path begins with."""
    with ReplicaServer() as server:
        replica = Replica(server, NODE_DIR, 'filestore', NODE_ID)
        node = sys.modules[replica._instance_class.__module__]
        assert node.caller_path(store_path) == reported
