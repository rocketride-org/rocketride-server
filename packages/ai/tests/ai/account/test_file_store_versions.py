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
Conditional JSON writes on the FileStore, over the memory and filesystem backends.

``get_json_with_version`` reads a document with the version of exactly what
was read; ``put_json`` / ``put_json_with_version`` with ``if_version`` write it
only while the file is still at that version (a string), or only while there
is none (None), decided by the backend's own atomic primitive. Left out, the
write is the unconditional one it always was. ``delete`` takes the same
version. A refusal names the caller's path and no version.
"""

import shutil
import tempfile

import pytest

from ai.account.file_store import FileStore, MAX_CHUNK_SIZE
from ai.account.models import RequestContext
from ai.account.store import Store, StorageError, StorageNotFoundError, VersionMismatchError
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.memory import MemoryStore

PATH = '.staging/app/manifest.json'


@pytest.fixture(params=['memory', 'filesystem'])
def fs(request):
    """A FileStore for one user over the memory or the filesystem backend."""
    if request.param == 'memory':
        yield FileStore(Store(MemoryStore()), 'user-1', RequestContext.internal('test'))
        return
    root = tempfile.mkdtemp()
    try:
        yield FileStore(Store(FilesystemStore(f'filesystem://{root}')), 'user-1', RequestContext.internal('test'))
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_a_versioned_read_answers_the_value_and_a_version_that_moves_with_each_write(fs):
    await fs.put_json(PATH, {'n': 1})
    value, first = await fs.get_json_with_version(PATH)
    assert value == {'n': 1}
    assert isinstance(first, str) and first

    await fs.put_json(PATH, {'n': 2})
    value, second = await fs.get_json_with_version(PATH)
    assert value == {'n': 2}
    assert second != first


@pytest.mark.asyncio
async def test_a_versioned_read_of_a_missing_file_says_file_not_found_as_get_json_does(fs):
    with pytest.raises(StorageNotFoundError, match='File not found'):
        await fs.get_json_with_version(PATH)


@pytest.mark.asyncio
async def test_a_write_at_the_version_read_lands_and_answers_the_version_the_next_read_sees(fs):
    await fs.put_json(PATH, {'n': 1})
    _, version = await fs.get_json_with_version(PATH)

    written, new_version = await fs.put_json_with_version(PATH, {'n': 2}, if_version=version)

    value, read_version = await fs.get_json_with_version(PATH)
    assert value == {'n': 2}
    assert written > 0
    assert new_version == read_version
    assert new_version != version


@pytest.mark.asyncio
async def test_a_writer_that_lands_between_the_read_and_the_write_refuses_the_write(fs):
    await fs.put_json(PATH, {'who': 'base'})
    _, mine = await fs.get_json_with_version(PATH)

    # Another writer, holding the same version, writes first
    _, theirs = await fs.get_json_with_version(PATH)
    await fs.put_json(PATH, {'who': 'other'}, if_version=theirs)

    with pytest.raises(VersionMismatchError) as refused:
        await fs.put_json(PATH, {'who': 'mine'}, if_version=mine)
    assert await fs.get_json(PATH) == {'who': 'other'}, 'nothing written'
    # The refusal names the caller's path and no version (nor the physical path)
    message = str(refused.value)
    assert PATH in message
    assert mine not in message
    assert 'user-1' not in message


@pytest.mark.asyncio
async def test_a_write_at_a_version_of_a_file_that_is_gone_is_refused_and_brings_nothing_back(fs):
    await fs.put_json(PATH, {'n': 1})
    _, version = await fs.get_json_with_version(PATH)
    await fs.delete(PATH)

    with pytest.raises(VersionMismatchError):
        await fs.put_json(PATH, {'n': 2}, if_version=version)
    with pytest.raises(StorageNotFoundError):
        await fs.get_json(PATH)


@pytest.mark.asyncio
async def test_must_be_absent_creates_a_missing_file_and_answers_its_version(fs):
    written, version = await fs.put_json_with_version(PATH, {'n': 1}, if_version=None)

    value, read_version = await fs.get_json_with_version(PATH)
    assert value == {'n': 1}
    assert written > 0
    assert version == read_version


@pytest.mark.asyncio
async def test_must_be_absent_is_refused_over_a_file_that_is_there_and_leaves_it(fs):
    await fs.put_json(PATH, {'who': 'other'})

    with pytest.raises(VersionMismatchError):
        await fs.put_json(PATH, {'who': 'mine'}, if_version=None)
    assert await fs.get_json(PATH) == {'who': 'other'}


@pytest.mark.asyncio
async def test_left_out_the_write_is_unconditional_as_before_and_answers_no_version(fs):
    await fs.put_json(PATH, {'n': 1})
    written, version = await fs.put_json_with_version(PATH, {'n': 2})
    assert version is None
    assert written == len(b'{\n  "n": 2\n}')
    assert await fs.put_json(PATH, {'n': 3}) == len(b'{\n  "n": 3\n}'), 'put_json still answers the bytes written'
    assert await fs.get_json(PATH) == {'n': 3}


@pytest.mark.asyncio
async def test_quick_successive_conditional_writes_each_answer_a_new_version(fs):
    """A filesystem version is a modification time, which one clock tick can leave unchanged: it must still move."""
    _, version = await fs.put_json_with_version(PATH, {'n': 0}, if_version=None)
    seen = {version}
    for n in range(1, 40):
        _, version = await fs.put_json_with_version(PATH, {'n': n}, if_version=version)
        assert version not in seen, f'write {n} answered a version already used'
        seen.add(version)
    assert (await fs.get_json_with_version(PATH)) == ({'n': 39}, version)


@pytest.mark.asyncio
async def test_a_conditional_write_keeps_the_write_lock_and_size_refusals(fs):
    await fs.put_json(PATH, {'n': 1})
    _, version = await fs.get_json_with_version(PATH)

    with pytest.raises(StorageError, match='exceeds'):
        await fs.put_json(PATH, {'big': 'x' * MAX_CHUNK_SIZE}, if_version=version)

    handle = await fs.open_write(PATH)
    try:
        with pytest.raises(StorageError, match='already open for writing'):
            await fs.put_json(PATH, {'n': 2}, if_version=version)
    finally:
        await fs.discard_write(handle)
    assert await fs.get_json(PATH) == {'n': 1}


@pytest.mark.asyncio
async def test_a_condition_that_is_neither_a_version_nor_none_is_refused(fs):
    await fs.put_json(PATH, {'n': 1})
    with pytest.raises(StorageError, match='version string or None'):
        await fs.put_json(PATH, {'n': 2}, if_version='')


@pytest.mark.asyncio
async def test_a_delete_at_the_version_read_deletes_and_at_another_is_refused(fs):
    await fs.put_json(PATH, {'n': 1})
    _, old = await fs.get_json_with_version(PATH)
    _, current = await fs.put_json_with_version(PATH, {'n': 2}, if_version=old)

    with pytest.raises(VersionMismatchError) as refused:
        await fs.delete(PATH, if_version=old)
    assert old not in str(refused.value)
    assert await fs.get_json(PATH) == {'n': 2}, 'nothing deleted'

    await fs.delete(PATH, if_version=current)
    with pytest.raises(StorageNotFoundError):
        await fs.get_json(PATH)


# ============================================================================
# The backends' strict conditional write (IStore.write_object_if_version)
# ============================================================================


@pytest.fixture(params=['memory', 'filesystem'])
def istore(request):
    """A bare memory or filesystem backend."""
    if request.param == 'memory':
        yield MemoryStore()
        return
    root = tempfile.mkdtemp()
    try:
        yield FilesystemStore(f'filesystem://{root}')
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_the_backend_replaces_only_the_version_read_and_never_recreates(istore):
    await istore.write_object('a.json', b'{"n": 1}')
    _, version = await istore.read_file_with_metadata('a.json')

    new = await istore.write_object_if_version('a.json', b'{"n": 2}', version)
    assert (await istore.read_file_with_metadata('a.json')) == ('{"n": 2}', new)

    with pytest.raises(VersionMismatchError):
        await istore.write_object_if_version('a.json', b'{"n": 3}', version)
    with pytest.raises(VersionMismatchError):
        await istore.write_object_if_version('missing.json', b'{}', version)
    with pytest.raises(StorageNotFoundError):
        await istore.read_file_with_metadata('missing.json')


@pytest.mark.asyncio
async def test_a_memory_file_created_again_never_shows_the_version_of_the_one_deleted():
    """Memory versions restarted at 1 after a delete, so a reader of the deleted file could overwrite the new one."""
    istore = MemoryStore()
    await istore.write_object('a.json', b'{"n": 1}')
    _, deleted = await istore.read_file_with_metadata('a.json')
    await istore.delete_file('a.json')
    await istore.write_bytes_if_absent('a.json', b'{"n": 2}')

    _, created = await istore.read_file_with_metadata('a.json')
    assert created != deleted
    with pytest.raises(VersionMismatchError):
        await istore.write_object_if_version('a.json', b'{"n": 3}', deleted)
