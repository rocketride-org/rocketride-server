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
The ``.tmp`` folder as a node's second root (``file_store.node_tmp_root``), at the store.

A node's ``self.files.tmp`` resolves to the ``.tmp`` folder at the top of its
scope's file space, the very folder a client's own paths name (``.tmp/x``,
``@<team>/.tmp/x``, ``@org/.tmp/x``). These tests pin that the two resolve to
one physical place, that an engine view rooted there reaches nothing outside
it, and that ``.tmp`` is no system tree: a client reads and writes it itself.
"""

import shutil
import tempfile
from types import SimpleNamespace

import pytest

from ai.account import file_store
from ai.account.models import RequestContext
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore


@pytest.fixture
def store():
    """Store over a throwaway filesystem backend."""
    temp_path = tempfile.mkdtemp()
    yield Store(FilesystemStore(f'filesystem://{temp_path}'))
    shutil.rmtree(temp_path, ignore_errors=True)


def _session(user_id='user-1', team_perms=('task.store',), org_perms=()):
    """An ordinary client session of org-1, a member of team-1 (Development)."""
    account = SimpleNamespace(
        userId=user_id,
        auth='ak_x',
        userToken='tk',
        devTeam='team-1',
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': list(org_perms),
            'teams': [{'id': 'team-1', 'name': 'Development', 'permissions': list(team_perms)}],
        },
        sysPermissions=[],
    )
    return RequestContext(account_info=account, conn_id='conn-1', source='local')


def _node(store, owner):
    """The engine view a node's ``self.files.tmp`` gets for one scope, as the files door builds it."""
    client_id = owner.split('/', 1)[1]
    return store._file_store(
        RequestContext.engine(client_id, conn_id='engine:7:c1'),
        client_id=client_id,
        root=file_store.node_tmp_root(owner),
    )


@pytest.mark.parametrize(
    'owner, root',
    [
        ('=user/user-1', 'users/user-1/files/.tmp'),
        ('=team/team-1', 'teams/team-1/files/.tmp'),
        ('=org/org-1', 'orgs/org-1/files/.tmp'),
    ],
)
def test_the_tmp_root_of_each_scope_is_at_the_top_of_its_file_space(owner, root):
    assert file_store.node_tmp_root(owner) == root
    # Beside .node-storage, never inside it; a person's .tmp names no org (a client's plain path names none)
    assert file_store.node_storage_root(owner, 'org-1').startswith(root.rsplit('/', 1)[0] + '/.node-storage')


@pytest.mark.parametrize('owner', ['user-1', '', '@me', '=public', '=user/', '=control/' + '0' * 32, '=user/a/b'])
def test_the_tmp_root_refuses_what_is_no_scope(owner):
    with pytest.raises(ValueError):
        file_store.node_tmp_root(owner)


@pytest.mark.parametrize(
    'owner, client_path, client_kwargs',
    [
        ('=user/user-1', '.tmp/q/photo.png', {}),
        ('=user/user-1', '@me/.tmp/q/photo.png', {}),
        ('=team/team-1', '@Development/.tmp/q/photo.png', {}),
        ('=team/team-1', '=team/team-1/.tmp/q/photo.png', {}),
        ('=org/org-1', '@org/.tmp/q/photo.png', {'org_perms': ('org.admin',)}),
    ],
)
async def test_a_clients_tmp_path_and_a_nodes_tmp_root_are_one_place(store, owner, client_path, client_kwargs):
    # The client writes its own path; the node of the same owner reads the path after .tmp/, and the reverse
    client = store._file_store(_session(**client_kwargs))
    node = _node(store, owner)
    assert client._full_path(client_path) == node._full_path('q/photo.png')
    await client.write(client_path, b'uploaded')
    assert await node.read('q/photo.png') == b'uploaded'
    await node.write('q/answer.png', b'generated')
    assert await client.read(client_path.replace('photo', 'answer')) == b'generated'


def test_tmp_is_no_system_tree_and_a_client_reaches_it_itself(store):
    # Reserving it as .logs and .deployments are would deny the client its own uploads
    assert file_store.TMP not in file_store.SYSTEM_TREES
    client = store._file_store(_session())
    assert client._full_path('.tmp/x.png') == 'users/user-1/files/.tmp/x.png'


def test_a_node_rooted_at_tmp_reaches_nothing_outside_it(store):
    node = _node(store, '=user/user-1')
    # Every root is refused, worded for the folder the node is rooted at
    for spelling in ('=team/team-1/x', '=org/org-1/x', '=user/user-1/x', '@org/x', '@me/x', '@Development/x'):
        with pytest.raises(PermissionError, match='leaves .tmp: a node reaches only the .node-storage and .tmp'):
            node._full_path(spelling)
    # Traversal, by any spelling, is refused before anything resolves
    for spelling in ('../x', '../.node-storage/x', 'a/../../x', '..\\.logs\\x', '../../../users/user-2/files/x'):
        with pytest.raises(ValueError, match='traversal'):
            node._full_path(spelling)
    # A name that looks like a system tree or a root folder is a folder inside .tmp
    assert node._full_path('.logs/x') == 'users/user-1/files/.tmp/.logs/x'
    assert node._full_path('/etc/passwd') == 'users/user-1/files/.tmp/etc/passwd'


@pytest.mark.parametrize('owner', ['=team/team-1', '=org/org-1'])
def test_a_team_or_org_tmp_root_holds_nothing_of_another_scope(store, owner):
    node = _node(store, owner)
    with pytest.raises(PermissionError, match='leaves .tmp'):
        node._full_path('=team/team-2/x')
    assert node._full_path('x').startswith(file_store.node_tmp_root(owner) + '/')


async def test_a_link_to_a_tmp_file_is_signed_for_its_physical_path_and_capped_at_an_hour(store, monkeypatch):
    import time

    import jwt

    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    node = _node(store, '=team/team-1')
    await node.write('2026-12/img.png', b'png')
    url = await node.get_url('2026-12/img.png', 86400)
    assert url.startswith('https://rr.example/task/fetch?token=')
    claim = jwt.decode(url.split('token=', 1)[1], 'test-signing-key-of-thirty-two-bytes', algorithms=['HS256'])
    assert claim['path'] == 'teams/team-1/files/.tmp/2026-12/img.png'
    assert claim['exp'] <= int(time.time()) + 3600
