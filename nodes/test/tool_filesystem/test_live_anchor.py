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

"""LIVE end-to-end test of where tool_filesystem works: the caller's ``.node-storage``.

Exercises the full production chain against a running server — the path no
unit test covers end to end:

    client.use() -> engine subprocess -> the node's self.files (plan 5.7)
    -> fs_* request over the task channel, carrying only the binding
    -> the server names the control and the caller of the binding, resolves
       the scope (the caller's own) and builds the FileStore rooted at that
       scope's .node-storage folder (Store.node_file_store)
    -> rooted FileStore writes in the REAL backing store.

Assertions prove the three properties the design promises:
  1. The subprocess tool's plain path lands in the CALLER's .node-storage
     (users/<uid>/files/.node-storage) — verified by reading the same file
     through the session-side fs_* API at ``.node-storage/<path>``, and vice
     versa.
  2. Paths are plain and relative inside the node — no scope spelling ever
     crosses the tool surface.
  3. Nothing outside .node-storage is reachable: a file of the caller's own
     tree beside the folder is not there for the tool, and ``..`` is refused.

The pipeline uses the 'tools' endpoint: a data-less source that hosts tool
nodes on the control-plane tool channel, driven directly via client.tool()
— no agent, no LLM.

Requires a running server (skips otherwise, like every live node test).
Run: scripts/run_node_test.cmd live_anchor

Under ``--runtime=docker`` the store reaches a task only through a mount of
its own subtree, the task running as the engine's own user; where the engine
cannot mount it (a daemon that does not see its files or remaps users, S3
through a web-identity token) it refuses the pipeline before it starts. Under
``--runtime=k8s`` a pod sees none of the engine's files, so a filesystem store
is always refused. These tests then assert that refusal and skip — only under
those runtimes, and only with the runtime's own reason.
"""

from __future__ import annotations

import os
import uuid

import pytest

# Unique per-run workspace so repeated runs and parallel sessions never collide.
_RUN_ID = uuid.uuid4().hex[:8]
_WORKDIR = f'e2e_anchor_{_RUN_ID}'

# The reserved folder of the caller's file space the node works in, as the session sees it.
_NODE_STORAGE = '.node-storage'
# The runtime the test server runs tasks with (set by the builder)
_RUNTIME = os.environ.get('ROCKETRIDE_TEST_RUNTIME', 'spawn')
# The runtimes that keep a task away from the engine's files may refuse, each in its own words
_MAY_REFUSE = _RUNTIME in ('docker', 'k8s')
_REFUSAL = f'tool_filesystem is not available under --runtime={_RUNTIME}'


# The 'tools' endpoint holds the pipeline open; the tool node attaches via
# the control-plane tool channel exactly as it would attach to an agent.
_PIPELINE = {
    'schema': 2,
    'project_id': f'pr_e2e_anchor_{_RUN_ID}',
    'source': 'tools_1',
    'components': [
        {'id': 'tools_1', 'provider': 'tools', 'config': {}, 'input': []},
        {
            'id': 'toolfs_1',
            'provider': 'tool_filesystem',
            # Delete is off by default; the cleanup step needs it.
            'config': {'allowDelete': True},
            'input': [],
            'control': [{'classType': 'tool', 'from': 'tools_1'}],
        },
    ],
}


def _session(path: str) -> str:
    """The session-side path of a path the node names: the same file, inside ``.node-storage``."""
    return f'{_NODE_STORAGE}/{path}'


@pytest.fixture
async def tool_pipeline(client):
    """Start the tools+tool_filesystem pipeline; yield (client, token, refusal).

    ``refusal`` is the runtime's reason for not starting the pipeline, or None
    when it started.
    """
    # The pipeline started once for the test
    try:
        result = await client.use(pipeline=_PIPELINE)
    except Exception as e:
        # Only the docker and k8s runtimes may refuse, and only with their own reason
        if _MAY_REFUSE and _REFUSAL in str(e):
            yield client, None, str(e)
            return
        raise
    token = result.get('token')
    assert token, f'client.use returned no token: {result}'
    yield client, token, None
    # Terminate the task and remove the scratch dirs: the node's, and the one beside the folder
    try:
        await client.terminate(token)
    except Exception:
        pass
    for scratch in (_session(_WORKDIR), _WORKDIR):
        try:
            await client.fs_rmdir(scratch, recursive=True)
        except Exception:
            pass


async def _tool(client, token: str, tool: str, **input_args):
    """Invoke one tool_filesystem @tool_function on the running pipeline."""
    return await client.tool(token=token, tool=tool, node_id='toolfs_1', input=input_args)


@pytest.mark.asyncio
async def test_tool_writes_land_in_the_callers_node_storage(tool_pipeline):
    """Subprocess tool write -> session fs read: ONE storage location.

    The node writes a plain relative path, the server roots it at the
    caller's .node-storage, and the same file is there for the session at
    ``.node-storage/<path>``. If the identity or scope plumbing broke anywhere
    (the channel request, the binding's caller, the scope's store), the
    session read 404s.
    """
    # The tool writes a plain path inside the engine subprocess
    client, token, refusal = tool_pipeline
    if refusal:
        assert _REFUSAL in refusal
        pytest.skip(f'runtime refused: {refusal}')
    content = f'written inside the engine subprocess ({_RUN_ID})'

    result = await _tool(client, token, 'write_file', path=f'{_WORKDIR}/from_tool.txt', content=content)
    assert result.get('bytesWritten'), f'write_file failed: {result}'

    # Session-side read inside .node-storage: both identities resolved to one physical file
    assert (await client.fs_read_string(_session(f'{_WORKDIR}/from_tool.txt'))) == content

    # Clean up through the tool; deletion must be visible session-side.
    result = await _tool(client, token, 'delete_file', path=f'{_WORKDIR}/from_tool.txt')
    assert result.get('deleted'), f'delete_file failed: {result}'
    assert (await client.fs_stat(_session(f'{_WORKDIR}/from_tool.txt'))).get('exists') is False


@pytest.mark.asyncio
async def test_session_writes_in_node_storage_are_visible_to_the_tool(tool_pipeline):
    """The mirror direction: session fs write inside .node-storage -> subprocess tool read."""
    # The session writes inside .node-storage; the tool reads the same file by its plain path
    client, token, refusal = tool_pipeline
    if refusal:
        assert _REFUSAL in refusal
        pytest.skip(f'runtime refused: {refusal}')
    content = f'written by the session ({_RUN_ID})'

    await client.fs_write_string(_session(f'{_WORKDIR}/from_session.txt'), content)

    result = await _tool(client, token, 'read_file', path=f'{_WORKDIR}/from_session.txt')
    assert result.get('content') == content, f'read_file mismatch: {result}'

    # Clean up through the tool; the session must see it gone.
    result = await _tool(client, token, 'delete_file', path=f'{_WORKDIR}/from_session.txt')
    assert result.get('deleted'), f'delete_file failed: {result}'
    assert (await client.fs_stat(_session(f'{_WORKDIR}/from_session.txt'))).get('exists') is False


@pytest.mark.asyncio
async def test_nothing_outside_node_storage_is_reachable(tool_pipeline):
    """A file of the caller's own tree beside .node-storage is not the tool's, by any spelling."""
    # A file the session writes beside .node-storage, in the caller's own tree
    client, token, refusal = tool_pipeline
    if refusal:
        assert _REFUSAL in refusal
        return
    await client.fs_write_string(f'{_WORKDIR}/outside.txt', 'outside')

    # The same plain path names a file inside .node-storage, which does not exist
    stat = await _tool(client, token, 'stat_file', path=f'{_WORKDIR}/outside.txt')
    assert stat.get('exists') is False, f'the tool reached a file outside .node-storage: {stat}'

    # Climbing out is refused by the path check itself, naming the folder it may not leave
    with pytest.raises(Exception, match=r'is not a path inside \.node-storage'):
        await _tool(client, token, 'read_file', path=f'../{_WORKDIR}/outside.txt')

    # @me names the caller's own .node-storage, the same folder: the file is not in it, and
    # the store says so when the read opens it (a tool failure of any other kind does not match)
    stat = await _tool(client, token, 'stat_file', path=f'@me/{_WORKDIR}/outside.txt')
    assert stat.get('exists') is False, f'@me reached a file outside .node-storage: {stat}'
    with pytest.raises(Exception, match='fs_open'):
        await _tool(client, token, 'read_file', path=f'@me/{_WORKDIR}/outside.txt')

    # And the file outside is untouched
    assert (await client.fs_read_string(f'{_WORKDIR}/outside.txt')) == 'outside'


@pytest.mark.asyncio
async def test_tool_listing_and_lifecycle(tool_pipeline):
    """list/stat/delete through the tool operate inside the caller's .node-storage."""
    # A folder and a file in it, made through the tool
    client, token, refusal = tool_pipeline
    if refusal:
        assert _REFUSAL in refusal
        pytest.skip(f'runtime refused: {refusal}')

    await _tool(client, token, 'create_directory', path=f'{_WORKDIR}/sub')
    await _tool(client, token, 'write_file', path=f'{_WORKDIR}/sub/x.txt', content='x')

    listing = await _tool(client, token, 'list_directory', path=f'{_WORKDIR}/sub')
    names = [e['name'] for e in listing.get('entries', [])]
    assert 'x.txt' in names, f'listing missing x.txt: {listing}'

    stat = await _tool(client, token, 'stat_file', path=f'{_WORKDIR}/sub/x.txt')
    assert stat.get('exists') and stat.get('type') == 'file', f'stat: {stat}'

    result = await _tool(client, token, 'delete_file', path=f'{_WORKDIR}/sub/x.txt')
    assert result.get('deleted'), f'delete_file failed: {result}'
    # Deletion visible session-side too.
    assert (await client.fs_stat(_session(f'{_WORKDIR}/sub/x.txt'))).get('exists') is False
