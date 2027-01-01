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

import asyncio
import errno
import os
import shutil
import sys
import tempfile
import threading
import time

import pytest

from ai.account.file_store import FileStore, MAX_CHUNK_SIZE
from ai.account.models import RequestContext
from ai.account.store import Store, StorageError, StorageNotFoundError, VersionMismatchError, run_to_end
from ai.account.store_providers.filesystem import FilesystemStore, filesystem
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

    # Conditioned on the first version: an unconditional write does not move a filesystem version on a coarse
    # volume (two writes in one tick share a modification time); the conditional one always does
    await fs.put_json(PATH, {'n': 2}, if_version=first)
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


@pytest.mark.asyncio
async def test_concurrent_conditional_writes_resolve_with_one_winner_and_version_mismatches(fs):
    """Concurrent conditional writes at the same version (or create-once) yield one winner and VersionMismatchError for all losers."""
    # 1. Create-once race (if_version=None)
    create_results = await asyncio.gather(
        *(fs.put_json_with_version(PATH, {'creator': i}, if_version=None) for i in range(6)),
        return_exceptions=True,
    )
    winners = [r for r in create_results if not isinstance(r, BaseException)]
    losers = [r for r in create_results if isinstance(r, BaseException)]
    assert len(winners) == 1
    assert len(losers) == 5 and all(isinstance(e, VersionMismatchError) for e in losers)

    # 2. Same-version update race
    _, current = await fs.get_json_with_version(PATH)
    update_results = await asyncio.gather(
        *(fs.put_json_with_version(PATH, {'writer': i}, if_version=current) for i in range(6)),
        return_exceptions=True,
    )
    winners = [r for r in update_results if not isinstance(r, BaseException)]
    losers = [r for r in update_results if isinstance(r, BaseException)]
    assert len(winners) == 1
    assert len(losers) == 5 and all(isinstance(e, VersionMismatchError) for e in losers)

    # 3. Stale writer racing a current-version writer: the current writer always wins
    for i in range(10):
        _, stale = await fs.get_json_with_version(PATH)
        _, fresh = await fs.put_json_with_version(PATH, {'base': i}, if_version=stale)
        stale_res, fresh_res = await asyncio.gather(
            fs.put_json_with_version(PATH, {'writer': f'stale-{i}'}, if_version=stale),
            fs.put_json_with_version(PATH, {'writer': f'fresh-{i}'}, if_version=fresh),
            return_exceptions=True,
        )
        assert isinstance(stale_res, VersionMismatchError)
        assert not isinstance(fresh_res, BaseException)
        assert await fs.get_json(PATH) == {'writer': f'fresh-{i}'}


@pytest.mark.asyncio
async def test_concurrent_conditional_delete_racing_versioned_write(fs):
    """Conditional delete racing a versioned write settles with VersionMismatchError, and a stale write never blocks a current delete."""
    # 1. Same-version write + conditional delete: exactly one wins, the loser gets VersionMismatchError
    for i in range(10):
        await fs.put_json(PATH, {'base': i})
        _, current = await fs.get_json_with_version(PATH)
        w_res, d_res = await asyncio.gather(
            fs.put_json_with_version(PATH, {'writer': i}, if_version=current),
            fs.delete(PATH, if_version=current),
            return_exceptions=True,
        )
        assert (isinstance(w_res, BaseException)) != (isinstance(d_res, BaseException))
        loser = w_res if isinstance(w_res, BaseException) else d_res
        assert isinstance(loser, VersionMismatchError)

    # 2. Stale write + current-version delete: stale write fails with VersionMismatchError, delete removes the file
    for i in range(10):
        await fs.put_json(PATH, {'base': f'old-{i}'})
        _, stale = await fs.get_json_with_version(PATH)
        _, fresh = await fs.put_json_with_version(PATH, {'base': f'new-{i}'}, if_version=stale)
        w_res, d_res = await asyncio.gather(
            fs.put_json_with_version(PATH, {'writer': 'stale'}, if_version=stale),
            fs.delete(PATH, if_version=fresh),
            return_exceptions=True,
        )
        assert isinstance(w_res, VersionMismatchError)
        assert d_res is None
        with pytest.raises(StorageNotFoundError):
            await fs.get_json(PATH)

    # 3. Unconditional delete + stale write: delete succeeds and stale write fails with VersionMismatchError
    await fs.put_json(PATH, {'base': 'v0'})
    _, stale = await fs.get_json_with_version(PATH)
    await fs.put_json_with_version(PATH, {'base': 'v1'}, if_version=stale)
    w_res, d_res = await asyncio.gather(
        fs.put_json_with_version(PATH, {'writer': 'stale'}, if_version=stale),
        fs.delete(PATH),
        return_exceptions=True,
    )
    assert isinstance(w_res, VersionMismatchError)
    assert d_res is None
    with pytest.raises(StorageNotFoundError):
        await fs.get_json(PATH)

    # 4. An open streaming write handle still blocks conditional delete
    await fs.put_json(PATH, {'base': 'locked'})
    _, version = await fs.get_json_with_version(PATH)
    handle = await fs.open_write(PATH)
    try:
        with pytest.raises(StorageError, match='open for writing'):
            await fs.delete(PATH, if_version=version)
    finally:
        await fs.discard_write(handle)


@pytest.mark.asyncio
async def test_filesystem_unconditional_writers_cannot_race_conditional_delete(monkeypatch):
    """A filesystem conditional delete paused between its version compare and unlink excludes every unconditional writer."""
    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        fs = FileStore(Store(istore), 'user-1', RequestContext.internal('test'))
        await fs.put_json(PATH, {'v': 1})
        await fs.put_json('.staging/app/other.json', {'v': 'other'})
        _, v1 = await fs.get_json_with_version(PATH)

        # Pause the delete once it holds the backend's file lock, before it compares the version and unlinks. The
        # backend takes the lock and runs the delete on one worker thread (_run_with_lock), so the pause is there
        entered = threading.Event()
        release = threading.Event()
        real_run_with_lock = filesystem._run_with_lock

        def paused_run_with_lock(lock_path, shared, fn, filename=''):
            def paused():
                if not shared and getattr(fn, '__name__', '') == '_delete':
                    entered.set()
                    release.wait(10)
                return fn()

            return real_run_with_lock(lock_path, shared, paused, filename)

        monkeypatch.setattr(filesystem, '_run_with_lock', paused_run_with_lock)
        delete_task = asyncio.create_task(fs.delete(PATH, if_version=v1))
        assert await asyncio.to_thread(entered.wait, 5)
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.put_json(PATH, {'v': 'uncond-json'})
            with pytest.raises(StorageError, match='open for writing'):
                await fs.put_bytes(PATH, b'{"v": "uncond-bytes"}')
            with pytest.raises(StorageError, match='open for writing'):
                await fs.open_write(PATH)
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rename('.staging/app/other.json', PATH, overwrite=True)
        finally:
            release.set()
        await delete_task
        with pytest.raises(StorageNotFoundError):
            await fs.get_json(PATH)

        # The delete counts itself only while it runs: the path takes an unconditional write again
        monkeypatch.setattr(filesystem, '_run_with_lock', real_run_with_lock)
        await fs.put_json(PATH, {'v': 'after'})
        assert await fs.get_json(PATH) == {'v': 'after'}
    finally:
        monkeypatch.undo()
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_filesystem_unconditional_writers_cannot_race_conditional_write(monkeypatch):
    """Filesystem non-conditional writers stay ordered against conditional writes in both directions."""
    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        fs = FileStore(Store(istore), 'user-1', RequestContext.internal('test'))
        await fs.put_json(PATH, {'v': 1})
        await fs.put_json('.staging/app/other.json', {'v': 'other'})
        _, v1 = await fs.get_json_with_version(PATH)

        # 1. Conditional write paused inside its check-and-replace window excludes all non-conditional writers
        entered = threading.Event()
        release = threading.Event()
        real_replace_at_new = filesystem._replace_at_new_version

        def paused_replace(*args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return real_replace_at_new(*args, **kwargs)

        monkeypatch.setattr(filesystem, '_replace_at_new_version', paused_replace)
        cond_task = asyncio.create_task(fs.put_json_with_version(PATH, {'v': 'cond'}, if_version=v1))
        await asyncio.to_thread(entered.wait, 5)
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.put_json(PATH, {'v': 'uncond-json'})
            with pytest.raises(StorageError, match='open for writing'):
                await fs.put_bytes(PATH, b'{"v": "uncond-bytes"}')
            with pytest.raises(StorageError, match='open for writing'):
                await fs.open_write(PATH)
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rename('.staging/app/other.json', PATH, overwrite=True)
        finally:
            release.set()
        await cond_task
        monkeypatch.setattr(filesystem, '_replace_at_new_version', real_replace_at_new)
        assert await fs.get_json(PATH) == {'v': 'cond'}

        # 2. Unconditional put_json in flight excludes a conditional write so it refuses to overwrite the newer file
        _, v2 = await fs.get_json_with_version(PATH)
        uncond_entered = threading.Event()
        uncond_release = threading.Event()
        real_replace_whole = filesystem._replace_whole

        def paused_whole(*args, **kwargs):
            uncond_entered.set()
            assert uncond_release.wait(timeout=5)
            return real_replace_whole(*args, **kwargs)

        monkeypatch.setattr(filesystem, '_replace_whole', paused_whole)
        uncond_task = asyncio.create_task(fs.put_json(PATH, {'v': 'uncond-newer'}))
        await asyncio.to_thread(uncond_entered.wait, 5)
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.put_json(PATH, {'v': 'stale-cond'}, if_version=v2)
        finally:
            uncond_release.set()
        await uncond_task
        monkeypatch.setattr(filesystem, '_replace_whole', real_replace_whole)
        assert await fs.get_json(PATH) == {'v': 'uncond-newer'}
    finally:
        monkeypatch.undo()
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_s3_conditional_delete_stays_coordinated_with_conditional_writes():
    """S3 HEAD+DELETE is non-atomic, so FileStore coordinates it against conditional writes while keeping conditional writes lock-free."""
    from datetime import datetime, timezone

    from ai.account.store_providers.azure import AzureBlobStore
    from ai.account.store_providers.s3 import S3Store

    assert AzureBlobStore.atomic_conditional_writes is True
    assert AzureBlobStore.atomic_conditional_delete is True
    assert S3Store.atomic_conditional_writes is True
    assert S3Store.atomic_conditional_delete is False
    assert FilesystemStore.atomic_conditional_writes is False
    assert FilesystemStore.atomic_conditional_delete is True

    class FakeClientError(Exception):
        def __init__(self, status: int, code: str):
            super().__init__(f'{status} {code}')
            self.response = {'ResponseMetadata': {'HTTPStatusCode': status}, 'Error': {'Code': code}}

    class FakeS3Client:
        def __init__(self):
            self.lock = threading.Lock()
            self.objects: dict[str, tuple[bytes, str]] = {}
            self.seq = 0
            self.pause_put = None
            self.pause_head = None

        def put_object(self, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None):
            pause = self.pause_put
            if pause is not None:
                pause[0].set()
                assert pause[1].wait(timeout=5)
            with self.lock:
                existing = self.objects.get(Key)
                if IfNoneMatch == '*' and existing is not None:
                    raise FakeClientError(412, 'PreconditionFailed')
                if IfMatch is not None:
                    if existing is None:
                        raise FakeClientError(404, 'NoSuchKey')
                    if existing[1] != IfMatch:
                        raise FakeClientError(412, 'PreconditionFailed')
                self.seq += 1
                etag = f'etag-{self.seq}'
                self.objects[Key] = (bytes(Body), etag)
                return {'ETag': f'"{etag}"'}

        def head_object(self, Bucket, Key):
            with self.lock:
                existing = self.objects.get(Key)
            if existing is None:
                raise FakeClientError(404, '404 Not Found')
            pause = self.pause_head
            if pause is not None:
                pause[0].set()
                assert pause[1].wait(timeout=5)
            return {
                'ETag': f'"{existing[1]}"',
                'ContentLength': len(existing[0]),
                'LastModified': datetime.now(timezone.utc),
            }

        def delete_object(self, Bucket, Key, IfMatch=None):
            with self.lock:
                if IfMatch is not None:
                    existing = self.objects.get(Key)
                    if existing is None:
                        raise FakeClientError(404, 'NoSuchKey')
                    if existing[1] != IfMatch:
                        raise FakeClientError(412, 'PreconditionFailed')
                self.objects.pop(Key, None)
            return {}

        def get_paginator(self, name):
            assert name == 'list_objects_v2'

            class _Paginator:
                def paginate(p_self, Bucket, Prefix=''):
                    with self.lock:
                        keys = sorted(k for k in self.objects if k.startswith(Prefix))
                    return [{'Contents': [{'Key': k} for k in keys]}] if keys else [{}]

            return _Paginator()

        def get_object(self, Bucket, Key, Range=None):
            with self.lock:
                existing = self.objects.get(Key)
            if existing is None:
                raise FakeClientError(404, 'NoSuchKey')
            body, etag = existing
            if Range and Range.startswith('bytes='):
                start_s, end_s = Range[len('bytes=') :].split('-', 1)
                body = body[int(start_s) : int(end_s) + 1]

            class _Body:
                def read(self):
                    return body

            return {'Body': _Body(), 'ETag': f'"{etag}"'}

    fake = FakeS3Client()
    s3_store = S3Store('s3://test-bucket/prefix')
    s3_store._s3_client = fake
    fs = FileStore(Store(s3_store), 'user-1', RequestContext.internal('test'))

    await fs.put_json(PATH, {'v': 1})
    _, v1 = await fs.get_json_with_version(PATH)

    # 1. Conditional write in flight blocks S3 conditional delete so HEAD+DELETE cannot wipe V2
    put_entered, put_release = threading.Event(), threading.Event()
    fake.pause_put = (put_entered, put_release)
    write_task = asyncio.create_task(fs.put_json_with_version(PATH, {'v': 2}, if_version=v1))
    await asyncio.to_thread(put_entered.wait, 5)
    try:
        with pytest.raises(StorageError, match='open for writing'):
            await fs.delete(PATH, if_version=v1)
        with pytest.raises(StorageError, match='open for writing'):
            await fs.rename(PATH, '.staging/app/other.json')
        with pytest.raises(StorageError, match='open for writing'):
            await fs.rename('.staging', '.staging-renamed')
        with pytest.raises(StorageError, match='open for writing'):
            await fs.rmdir('.staging', recursive=True)
    finally:
        fake.pause_put = None
        put_release.set()
    _, v2 = await write_task
    assert await fs.get_json(PATH) == {'v': 2}

    # 2. S3 conditional delete in flight blocks conditional write from landing between HEAD and DELETE
    head_entered, head_release = threading.Event(), threading.Event()
    fake.pause_head = (head_entered, head_release)
    delete_task = asyncio.create_task(fs.delete(PATH, if_version=v2))
    await asyncio.to_thread(head_entered.wait, 5)
    try:
        with pytest.raises(StorageError, match='open for writing'):
            await fs.put_json_with_version(PATH, {'v': 3}, if_version=v2)
    finally:
        fake.pause_head = None
        head_release.set()
    await delete_task

    # 3. Concurrent S3 conditional writes stay lock-free and settle via IfMatch (VersionMismatchError)
    await fs.put_json(PATH, {'v': 10})
    _, v10 = await fs.get_json_with_version(PATH)
    results = await asyncio.gather(
        *(fs.put_json_with_version(PATH, {'writer': i}, if_version=v10) for i in range(4)),
        return_exceptions=True,
    )
    winners = [r for r in results if not isinstance(r, BaseException)]
    losers = [r for r in results if isinstance(r, BaseException)]
    assert len(winners) == 1
    assert len(losers) == 3 and all(isinstance(e, VersionMismatchError) for e in losers)

    # 4. A create in flight at a new path refuses a rename onto it without overwrite, so the move cannot replace
    #    the document the create lands; on S3, and with both atomic flags set (Azure's)
    await fs.put_json('.staging/app/other.json', {'src': True})
    for atomic_delete in (False, True):
        s3_store.atomic_conditional_delete = atomic_delete
        new_path = f'.staging/app/created-{atomic_delete}.json'
        put_entered, put_release = threading.Event(), threading.Event()
        fake.pause_put = (put_entered, put_release)
        create_task = asyncio.create_task(fs.put_json_with_version(new_path, {'created': True}, if_version=None))
        await asyncio.to_thread(put_entered.wait, 5)
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rename('.staging/app/other.json', new_path)
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rename('.staging/app', '.staging/app-renamed')
        finally:
            fake.pause_put = None
            put_release.set()
        await create_task
        assert await fs.get_json(new_path) == {'created': True}
        assert await fs.get_json('.staging/app/other.json') == {'src': True}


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


# ============================================================================
# The filesystem version always moves, the locks stay out of the user's tree, a retried write
# over its own bytes is done, and the versioned read is bounded and names the caller's path
# ============================================================================


def _coarse_clock(monkeypatch, root: str, granularity_ns: int) -> None:
    """Make the filesystem keep modification times truncated to ``granularity_ns`` under ``root`` (a coarse volume)."""
    import os

    from ai.account.store_providers.filesystem import filesystem

    real_stat, real_fstat, real_utime = os.stat, os.fstat, os.utime
    under = os.path.normcase(os.path.realpath(root))

    def inside(path) -> bool:
        """Whether a path is on the 'coarse volume'."""
        text = str(path)
        text = text[4:] if text.startswith('\\\\?\\') else text
        return os.path.normcase(os.path.realpath(text)).startswith(under)

    class Coarse:
        """A stat result whose modification time the coarse volume truncated."""

        def __init__(self, result):
            self._result = result
            self.st_mtime_ns = result.st_mtime_ns - result.st_mtime_ns % granularity_ns
            self.st_mtime = self.st_mtime_ns / 1e9

        def __getattr__(self, name):
            return getattr(self._result, name)

    def stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        return Coarse(result) if inside(path) else result

    def fstat(fd):
        return Coarse(real_fstat(fd))

    def utime(path, *args, ns=None, **kwargs):
        if ns is None:
            return real_utime(path, *args, **kwargs)
        if inside(path):
            ns = (ns[0], ns[1] - ns[1] % granularity_ns)
        return real_utime(path, *args, ns=ns, **kwargs)

    monkeypatch.setattr(os, 'stat', stat)
    monkeypatch.setattr(filesystem.os, 'fstat', fstat)
    monkeypatch.setattr(os, 'utime', utime)


@pytest.mark.asyncio
async def test_on_a_volume_with_two_second_times_the_second_writer_holding_a_version_is_refused(monkeypatch):
    """A coarse volume truncated the +1 us step back onto the old version, so two holders of V both passed."""
    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        _coarse_clock(monkeypatch, root, 2_000_000_000)
        await istore.write_object('m.json', b'{"n": 0}')
        _, held = await istore.read_file_with_metadata('m.json')

        first = await istore.write_object_if_version('m.json', b'{"n": 1}', held)
        assert first != held, 'the version moved, on a volume that keeps 2-second times'
        with pytest.raises(VersionMismatchError):
            await istore.write_object_if_version('m.json', b'{"n": 2}', held)
        assert (await istore.read_file_with_metadata('m.json')) == ('{"n": 1}', first)
    finally:
        monkeypatch.undo()
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_a_conditional_write_whose_version_cannot_move_fails_and_leaves_the_file_as_it_was(monkeypatch):
    """When no step moves the time (the volume keeps none, or setting it fails), nothing is written."""
    import os

    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        await istore.write_object('m.json', b'{"n": 0}')
        _, held = await istore.read_file_with_metadata('m.json')

        def no_time(*args, **kwargs):
            raise OSError('this volume does not keep modification times')

        monkeypatch.setattr(os, 'utime', no_time)
        with pytest.raises(StorageError):
            await istore.write_object_if_version('m.json', b'{"n": 1}', held)
        monkeypatch.undo()
        assert (await istore.read_file_with_metadata('m.json')) == ('{"n": 0}', held), 'unchanged, same version'
        assert sorted(os.listdir(root)) == ['.rr-locks', 'm.json'], 'no temporary left behind'
    finally:
        monkeypatch.undo()
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_lock_files_live_outside_the_users_tree_and_survive_a_delete():
    """A lock file beside the document was listed, blocked a directory delete, moved with a rename, and was readable
    and deletable by the client; and one removed after a delete let a waiter and a newcomer lock different files.
    """
    root = tempfile.mkdtemp()
    try:
        store = Store(FilesystemStore(f'filesystem://{root}'))
        fs = FileStore(store, 'user-1', RequestContext.internal('test'))
        await fs.put_json('.staging/app/manifest.json', {'n': 1})
        _, version = await fs.get_json_with_version('.staging/app/manifest.json')
        _, version = await fs.put_json_with_version('.staging/app/manifest.json', {'n': 2}, if_version=version)

        # The listing shows the document only; a directory rename carries the document only
        listed = [entry['name'] for entry in (await fs.list_dir('.staging/app'))['entries']]
        assert listed == ['manifest.json']
        await fs.rename('.staging/app', '.staging/moved')
        assert [e['name'] for e in (await fs.list_dir('.staging/moved'))['entries']] == ['manifest.json']

        # A refused and then a done delete keep the lock file (in the store's lock folder, never the user's tree)
        backend = store._store
        lock = backend._lock_path(backend._get_full_path(fs._full_path('.staging/moved/manifest.json')))
        _, version = await fs.get_json_with_version('.staging/moved/manifest.json')
        with pytest.raises(VersionMismatchError):
            await fs.delete('.staging/moved/manifest.json', if_version='not-the-version')
        await fs.delete('.staging/moved/manifest.json', if_version=version)
        assert lock.exists(), 'never removed: a waiter may hold it'
        assert '.rr-locks' in lock.parts and 'users' not in lock.parts

        # The emptied folder goes with a non-recursive delete: no lock file keeps it alive
        await fs.rmdir('.staging/moved')
        assert [e['name'] for e in (await fs.list_dir('.staging'))['entries']] == []
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_two_creates_of_the_same_bytes_give_one_success_and_one_mismatch(fs):
    """A create is a create-once claim: equal bytes from the second caller are no claim of their own."""
    _, version = await fs.put_json_with_version(PATH, {'rev': 'same'}, if_version=None)
    assert version is not None

    with pytest.raises(VersionMismatchError):
        await fs.put_json_with_version(PATH, {'rev': 'same'}, if_version=None)


@pytest.mark.asyncio
async def test_a_stale_version_write_of_the_same_bytes_is_a_mismatch(fs):
    """A version is the caller's view, not the content's: equal bytes written at a version since moved on are refused."""
    await fs.put_json(PATH, {'n': 1})
    _, stale = await fs.get_json_with_version(PATH)
    await fs.put_json(PATH, {'n': 2}, if_version=stale)

    with pytest.raises(VersionMismatchError):
        await fs.put_json(PATH, {'n': 2}, if_version=stale)


@pytest.mark.asyncio
async def test_the_case_spellings_of_one_path_take_one_lock_file():
    """On a case-insensitive volume 'a.json' and 'A.JSON' are one file: a lock per spelling would let two writers in.

    The resolved path keeps the caller's spelling for a file that does not exist yet (and on macOS for one that
    does), so the lock key is folded; on a case-sensitive volume a fold only makes two files wait for each other.
    """
    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        spellings = ['d/a.json', 'd/A.JSON', 'D/a.Json']
        assert len({istore._lock_path(istore._get_full_path(path)) for path in spellings}) == 1, 'a file not yet there'
        await istore.write_object('d/a.json', b'{}')
        assert len({istore._lock_path(istore._get_full_path(path)) for path in spellings}) == 1, 'a file that is there'
        # A different name keeps its own lock
        assert istore._lock_path(istore._get_full_path('d/b.json')) != istore._lock_path(
            istore._get_full_path('d/a.json')
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_lock_directory_stays_bounded_across_many_unique_file_deletes():
    """R01-C07-02-b4: lock striping bounds .rr-locks/ to at most _LOCK_STRIPES files regardless of delete churn."""
    import re
    from pathlib import Path

    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        for i in range(300):
            path = f'artifacts/v{i:06d}.json'
            await istore.write_file(path, '{}')
            await istore.delete_file(path)
        locks_dir = Path(root) / filesystem._LOCK_DIR
        lock_files = list(locks_dir.iterdir())
        assert 64 <= len(lock_files) <= filesystem._LOCK_STRIPES
        assert all(re.fullmatch(r'stripe-\d{3}\.lock', f.name) for f in lock_files)
    finally:
        shutil.rmtree(root, ignore_errors=True)


#: pytest's own limit for the test whose batches the guard below watches: the same number as the default in
#: pyproject.toml, named here because the guard must speak before it, and set on that test with the ``thread``
#: method, which is what ends a run whose worker is really stuck (it prints every thread's stack and exits the
#: process; the default method on Linux and macOS fails the test and then waits for the stuck worker for ever)
_STUCK_RUN_SECONDS = 600

#: How long the batches of store operations of one test may run, all together, before the test says one hung.
#: A catcher for a real deadlock, never a measure of speed: a loaded machine took over a minute for 200 writes
#: that each take a lock file. Half of ``_STUCK_RUN_SECONDS``, and one allowance for the whole test instead of
#: one per batch, so the guard says "deadlock" while pytest's limit has yet to end the run, whichever batch hung
_HANG_GUARD_SECONDS = 300.0


def _say_hung(message: str) -> None:
    """Say at once that a batch hung: on stderr, which pytest's timeout prints with the threads' stacks when it ends the run."""
    print(message, file=sys.stderr, flush=True)


def _hung_at() -> float:
    """The loop time at which a test's batches, begun now, are said to be hung."""
    return asyncio.get_running_loop().time() + _HANG_GUARD_SECONDS


async def _to_the_end(operations, what: str, hung_at: float) -> list:
    """Run store operations at once and answer their results; a batch that does not end is named a deadlock.

    An operation that fails ends the wait at once with its own error; the others are asked to stop and
    are not waited for.

    A batch still out at ``hung_at`` (``_hung_at``, taken once before a test's first batch, so later
    batches have what the earlier ones left) is said to be hung at once (``_say_hung``), and then
    waited for to its end, never cancelled: a store operation takes a cancel only once its worker has
    ended (``run_to_end``), so cancelling would not end it, and a test that returned while a worker is
    stuck would leave a run that cannot end (Python joins its worker threads as it exits). Operations
    that do end fail the test as the deadlock it was called. Operations that never end are ended by
    pytest's limit on the test (``_STUCK_RUN_SECONDS``, the ``thread`` method), whose report carries the
    "deadlock" line and the stack of every stuck worker.
    """
    tasks = [asyncio.ensure_future(operation) for operation in operations]
    left = max(0.0, hung_at - asyncio.get_running_loop().time())
    done, pending = await asyncio.wait(tasks, timeout=left, return_when=asyncio.FIRST_EXCEPTION)
    failed = next((task for task in tasks if task in done and task.exception() is not None), None)
    if failed is not None:
        for task in pending:
            task.cancel()
        raise failed.exception()
    if pending:
        message = f"deadlock: {what} did not end in the {_HANG_GUARD_SECONDS:g} seconds the test's batches have"
        _say_hung(message)
        await asyncio.wait(pending)
        # Whatever they ended with is read, so none is reported as never retrieved; the batch failed as a whole
        for task in pending:
            if not task.cancelled():
                task.exception()
        raise AssertionError(message)
    return [task.result() for task in tasks]


def _every_stripe_is_free(root: str) -> int:
    """Take and release exclusively each lock stripe of the store rooted there; answers how many there are.

    A stripe an operation still holds is refused by the store's own bounded wait.
    """
    from pathlib import Path

    stripes = sorted((Path(root) / filesystem._LOCK_DIR).iterdir())
    for stripe in stripes:
        lock_fd = _open_lock(str(stripe))
        try:
            filesystem._lock_blocking(lock_fd, shared=False)
            filesystem._unlock_blocking(lock_fd)
        finally:
            os.close(lock_fd)
    return len(stripes)


async def _stuck_as_a_store_operation(release: threading.Event, entered: threading.Event) -> None:
    """An operation whose worker thread says it began, is stuck until released, and takes a cancel only once it has ended."""

    def stuck() -> None:
        entered.set()
        release.wait()

    await run_to_end(asyncio.to_thread(stuck))


@pytest.mark.asyncio
async def test_a_batch_whose_worker_is_stuck_is_said_to_be_a_deadlock_while_it_is_still_stuck(monkeypatch):
    """The guard speaks while the worker is stuck, not once it has ended: a store operation defers its cancel.

    The order is the test's and no clock's. The worker is in its thread before the batch is watched, the
    batch has none of its allowance left (as a late batch has once the earlier ones spent it), so the
    guard speaks at once, and the worker is released by the guard's own words: it is stuck until the guard
    has spoken, and the batch then ends and fails as the deadlock it was called.
    """
    release = threading.Event()
    entered = threading.Event()
    said = []

    def say(message: str) -> None:
        said.append((message, entered.is_set(), release.is_set()))
        release.set()

    monkeypatch.setattr(sys.modules[__name__], '_say_hung', say)
    operation = asyncio.ensure_future(_stuck_as_a_store_operation(release, entered))
    try:
        # A hang guard, not a measure: the wait ends as soon as the worker has begun
        assert await asyncio.to_thread(entered.wait, 60), 'the stuck worker never began'
        expected = "deadlock: the writes did not end in the 300 seconds the test's batches have"
        with pytest.raises(AssertionError, match=expected):
            await _to_the_end([operation], 'the writes', asyncio.get_running_loop().time())
        assert said == [(expected, True, False)]
    finally:
        release.set()
        await asyncio.wait([operation])


def test_the_guard_speaks_before_pytests_limit_ends_the_run():
    """The guard is a hang catcher that must be heard: pytest's limit on the test is the later of the two."""
    assert _HANG_GUARD_SECONDS < _STUCK_RUN_SECONDS


@pytest.mark.asyncio
async def test_an_operation_that_fails_ends_the_batch_at_once_with_its_own_error():
    """A failure is the store's own error, raised while another operation of the batch is still out."""
    release = threading.Event()
    stuck = asyncio.ensure_future(_stuck_as_a_store_operation(release, threading.Event()))

    async def refused() -> None:
        raise VersionMismatchError('the file is at another version')

    try:
        with pytest.raises(VersionMismatchError):
            await _to_the_end([stuck, refused()], 'the writes', _hung_at())
        assert not stuck.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await stuck


@pytest.mark.asyncio
@pytest.mark.timeout(_STUCK_RUN_SECONDS, method='thread')
async def test_concurrent_striped_locked_operations_do_not_deadlock(monkeypatch):
    """Operations at once on more paths than there are stripes all end, leave no stripe held, and keep each file's own bytes.

    What is counted is the work, not the time it took: every write answers a version, every read answers
    its own file's content, every file is gone after its delete, and every stripe can be taken afterwards.
    """
    # The store fails a write that waited 10 seconds for its stripe (_LOCK_WAIT_SECONDS). On a stalled machine
    # one slow write then fails its neighbour on the stripe with nothing wrong with the lock, so those 10
    # seconds would measure the machine. A minute keeps the wait bounded: a leaked lock is still refused, later
    monkeypatch.setattr(filesystem, '_LOCK_WAIT_SECONDS', 60.0)
    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        # More paths than stripes, so some paths share one: those are the operations that wait on each other
        paths = [f'batch/f{i:04d}.json' for i in range(filesystem._LOCK_STRIPES + 72)]
        stripes_used = {istore._lock_path(istore._get_full_path(path)) for path in paths}
        assert len(stripes_used) < len(paths)
        hung_at = _hung_at()

        versions = await _to_the_end(
            (istore.write_file_atomic(path, f'{{"i":{i}}}') for i, path in enumerate(paths)), 'the writes', hung_at
        )
        assert len(versions) == len(paths) and all(isinstance(version, str) and version for version in versions)

        contents = await _to_the_end((istore.read_file(path) for path in paths), 'the reads', hung_at)
        assert contents == [f'{{"i":{i}}}' for i in range(len(paths))]

        await _to_the_end((istore.delete_file(path) for path in paths), 'the deletes', hung_at)
        assert [path for path in paths if istore._get_full_path(path).exists()] == []
        assert _every_stripe_is_free(root) == len(stripes_used)

        # Find two distinct paths that intentionally share one stripe and verify CAS + reads on both
        seen_stripe: dict = {}
        pair = None
        for i in range(500):
            cand = f'collide/p{i}.json'
            lp = istore._lock_path(istore._get_full_path(cand))
            if lp in seen_stripe:
                pair = (seen_stripe[lp], cand)
                break
            seen_stripe[lp] = cand
        assert pair is not None
        p1, p2 = pair
        v1 = await istore.write_file_atomic(p1, '{"n":1}')
        v2 = await istore.write_file_atomic(p2, '{"n":2}')
        moved = await _to_the_end(
            (
                istore.write_file_atomic(p1, '{"n":11}', expected_version=v1),
                istore.write_file_atomic(p2, '{"n":22}', expected_version=v2),
            ),
            'the two conditional writes on one stripe',
            hung_at,
        )
        assert moved[0] != v1 and moved[1] != v2
        assert await istore.read_file(p1) == '{"n":11}'
        assert await istore.read_file(p2) == '{"n":22}'
        # Each write was conditional on its own file: the version it replaced no longer writes
        with pytest.raises(VersionMismatchError):
            await istore.write_file_atomic(p1, '{"n":111}', expected_version=v1)
        assert await istore.read_file(p1) == '{"n":11}'

        # Fresh (not-yet-created) store root works on first write_file_atomic / append_file
        fresh_root = os.path.join(root, 'nested', 'not-created-yet')
        fresh_store = FilesystemStore(f'filesystem://{fresh_root}')
        await fresh_store.write_file_atomic('sub/a.json', '{"ok":1}')
        await fresh_store.append_file('sub/log.jsonl', '{"ev":1}\n')
        assert await fresh_store.read_file('sub/a.json') == '{"ok":1}'
        assert await fresh_store.read_file('sub/log.jsonl') == '{"ev":1}\n'
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_a_versioned_read_names_the_callers_path_when_absent_and_is_bounded_like_read(fs, monkeypatch):
    from ai.account import file_store

    with pytest.raises(StorageNotFoundError) as missing:
        await fs.get_json_with_version(PATH)
    assert str(missing.value) == f'File not found: {PATH}', 'the path as the caller sent it, not the physical one'

    await fs.put_json(PATH, {'big': 'x' * 64})
    monkeypatch.setattr(file_store, 'MAX_READ_SIZE', 32)
    with pytest.raises(StorageError, match='exceeds 32 bytes'):
        await fs.get_json_with_version(PATH)


@pytest.mark.asyncio
async def test_a_conditional_delete_of_a_file_that_is_gone_is_a_mismatch_and_an_unconditional_one_not_found(fs):
    """A file gone is not at the version read: the memory and filesystem backends report it as not found first."""
    await fs.put_json(PATH, {'n': 1})
    _, version = await fs.get_json_with_version(PATH)
    await fs.delete(PATH)

    with pytest.raises(VersionMismatchError) as refused:
        await fs.delete(PATH, if_version=version)
    assert version not in str(refused.value)
    with pytest.raises(StorageNotFoundError):
        await fs.delete(PATH)


@pytest.mark.asyncio
async def test_a_create_whose_read_back_fails_in_transit_answers_no_version_but_a_cancel_goes_on(monkeypatch):
    """S3 raises its transport errors as they are once its retries run out: the create landed, so its version is None."""
    import asyncio

    istore = MemoryStore()
    fs = FileStore(Store(istore), 'user-1', RequestContext.internal('test'))

    async def lost(filename):
        raise ConnectionError('reset during the read-back')

    monkeypatch.setattr(istore, 'read_file_with_metadata', lost)
    written, version = await fs.put_json_with_version(PATH, {'n': 1}, if_version=None)
    assert written > 0 and version is None

    async def cancelled(filename):
        raise asyncio.CancelledError

    monkeypatch.setattr(istore, 'read_file_with_metadata', cancelled)
    with pytest.raises(asyncio.CancelledError):
        await fs.put_json_with_version('.staging/app/other.json', {'n': 1}, if_version=None)


@pytest.mark.asyncio
async def test_a_conditional_write_a_reader_holds_off_fails_and_leaves_the_file_while_a_plain_write_copies_in_place(
    monkeypatch,
):
    """A Windows reader holding the file past every replace retry: the conditional write never copies in place."""
    import os

    from ai.account.store_providers.filesystem import filesystem

    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        await istore.write_object('m.json', b'{"n": 0}')
        _, held = await istore.read_file_with_metadata('m.json')

        # Every replace of the target is refused, as a reader's hold refuses it on Windows
        real_replace = os.replace

        def held_open(source, target, *args, **kwargs):
            if str(target).endswith('m.json'):
                raise PermissionError('a reader holds the file open')
            return real_replace(source, target, *args, **kwargs)

        monkeypatch.setattr(filesystem, '_A_READER_REFUSES_A_REPLACE', True)
        monkeypatch.setattr(filesystem, '_REPLACE_RETRIES', 1)
        monkeypatch.setattr(filesystem, '_REPLACE_RETRY_SECONDS', 0)
        # A reader that does not share delete refuses the POSIX-semantics rename too (on Windows; elsewhere it is never tried)
        monkeypatch.setattr(filesystem, '_replace_past_readers_sharing_delete', lambda *args: False)
        monkeypatch.setattr(os, 'replace', held_open)

        with pytest.raises(StorageError, match='unchanged'):
            await istore.write_object_if_version('m.json', b'{"n": 1}', held)
        assert sorted(os.listdir(root)) == ['.rr-locks', 'm.json'], 'no temporary left behind'
        monkeypatch.setattr(os, 'replace', real_replace)
        assert (await istore.read_file_with_metadata('m.json')) == ('{"n": 0}', held), 'unchanged, same version'

        # The unconditional write keeps its in-place copy past the hold
        monkeypatch.setattr(os, 'replace', held_open)
        await istore.write_object('m.json', b'{"n": 2}')
        monkeypatch.setattr(os, 'replace', real_replace)
        assert (await istore.read_file_with_metadata('m.json'))[0] == '{"n": 2}'
    finally:
        monkeypatch.undo()
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_on_a_coarse_volume_only_a_conditional_write_is_sure_to_move_the_version(monkeypatch):
    """Why the versioned-read test conditions its second write: two unconditional writes in one tick share a time."""
    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        _coarse_clock(monkeypatch, root, 2_000_000_000)
        fs = FileStore(Store(istore), 'user-1', RequestContext.internal('test'))
        await fs.put_json(PATH, {'n': 1})
        _, first = await fs.get_json_with_version(PATH)
        await fs.put_json(PATH, {'n': 2}, if_version=first)
        assert (await fs.get_json_with_version(PATH))[1] != first
    finally:
        monkeypatch.undo()
        shutil.rmtree(root, ignore_errors=True)


def _open_lock(path: str) -> int:
    """Open a lock file as the store does."""
    return os.open(path, os.O_CREAT | os.O_RDWR, 0o644)


@pytest.mark.full
def test_readers_hold_a_files_lock_together_and_a_writer_waits_for_them(tmp_path):
    """A shared lock is shared on every platform: two readers hold it at once, and a writer gets it when they let go."""
    lock = str(tmp_path / 'm.lock')
    first, second, writer = _open_lock(lock), _open_lock(lock), _open_lock(lock)
    granted = []
    try:
        # Both are granted while the first is still held: a second reader that had to wait for the first would
        # be refused by the lock's own bounded wait
        filesystem._lock_blocking(first, shared=True)
        filesystem._lock_blocking(second, shared=True)

        def write() -> None:
            filesystem._lock_blocking(writer, shared=False)
            granted.append(time.monotonic())
            filesystem._unlock_blocking(writer)

        thread = threading.Thread(target=write)
        thread.start()
        time.sleep(0.3)
        assert granted == [], 'a writer does not get the lock while readers hold it'
        filesystem._unlock_blocking(first)
        filesystem._unlock_blocking(second)
        released = time.monotonic()
        thread.join(timeout=5)
        assert len(granted) == 1 and granted[0] >= released - 0.1
    finally:
        for fd in (first, second, writer):
            os.close(fd)


def test_a_lock_not_granted_in_time_says_so_and_its_release_hides_nothing(tmp_path, monkeypatch):
    """A waiter that never gets the lock reports the wait; releasing the lock it never took is no error of its own."""
    monkeypatch.setattr(filesystem, '_LOCK_WAIT_SECONDS', 0.2)
    lock = str(tmp_path / 'm.lock')
    holder, waiter = _open_lock(lock), _open_lock(lock)
    try:
        filesystem._lock_blocking(holder, shared=False)
        with pytest.raises(OSError, match='was not granted') as refused:
            filesystem._lock_blocking(waiter, shared=True)
        assert refused.value.errno == filesystem._LOCK_TIMEOUT_ERRNO
        filesystem._unlock_blocking(waiter)
        filesystem._unlock_blocking(holder)

        # Free again: the reader gets it at once
        filesystem._lock_blocking(waiter, shared=True)
        filesystem._unlock_blocking(waiter)
    finally:
        os.close(holder)
        os.close(waiter)


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX flock behavior')
def test_non_contention_flock_error_fails_immediately(tmp_path, monkeypatch):
    """A non-contention flock error is raised right away instead of spinning until the lock timeout."""
    monkeypatch.setattr(filesystem, '_LOCK_WAIT_SECONDS', 10.0)

    def fail(_fd, _op):
        raise OSError(errno.EOPNOTSUPP, 'not supported')

    monkeypatch.setattr(filesystem.fcntl, 'flock', fail)
    fd = _open_lock(str(tmp_path / 'm.lock'))
    try:
        started = time.monotonic()
        with pytest.raises(OSError) as exc_info:
            filesystem._lock_blocking(fd, shared=False)
        assert exc_info.value.errno == errno.EOPNOTSUPP
        assert time.monotonic() - started < 1.0
    finally:
        os.close(fd)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX atomic replace makes read_file lock-free')
async def test_read_file_ignores_held_lock_while_locked_write_times_out_with_warning(tmp_path, monkeypatch):
    """On POSIX a held exclusive lock does not stall read_file, while write_file_atomic times out and logs a warning."""
    import rocketlib

    warnings = []
    monkeypatch.setattr(rocketlib, 'warning', warnings.append)
    istore = FilesystemStore(f'filesystem://{tmp_path}')
    await istore.write_file('meta.json', '{"v": 1}')
    lock_fd = _open_lock(str(istore._lock_path(istore._get_full_path('meta.json'))))
    try:
        filesystem._lock_blocking(lock_fd, shared=False)

        # Unversioned read returns immediately even with a long lock timeout
        monkeypatch.setattr(filesystem, '_LOCK_WAIT_SECONDS', 10.0)
        started = time.monotonic()
        assert await istore.read_file('meta.json') == '{"v": 1}'
        assert time.monotonic() - started < 1.0

        # Locked write fails once the bounded wait expires and warns naming the file
        monkeypatch.setattr(filesystem, '_LOCK_WAIT_SECONDS', 0.15)
        monkeypatch.setattr(filesystem, '_LOCK_RETRY_SECONDS', 0.01)
        with pytest.raises(StorageError, match='was not granted'):
            await istore.write_file_atomic('meta.json', '{"v": 2}')
        assert any('meta.json' in msg and 'was not granted' in msg for msg in warnings)
    finally:
        filesystem._unlock_blocking(lock_fd)
        os.close(lock_fd)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX flock behavior')
async def test_cancelling_acquire_lock_waits_for_worker_without_warning(tmp_path, monkeypatch):
    """Cancelling _acquire_lock waits for the worker thread (even on double cancel) and logs no timeout warning."""
    import rocketlib

    warnings = []
    monkeypatch.setattr(rocketlib, 'warning', warnings.append)
    monkeypatch.setattr(filesystem, '_LOCK_WAIT_SECONDS', 10.0)
    monkeypatch.setattr(filesystem, '_LOCK_RETRY_SECONDS', 5.0)
    istore = FilesystemStore(f'filesystem://{tmp_path}')
    in_flock = threading.Event()
    release_flock = threading.Event()
    calls_after_cancel = []
    cancelled_done = False

    def fake_flock(fd, _op):
        if cancelled_done:
            calls_after_cancel.append(fd)
        in_flock.set()
        release_flock.wait(2.0)
        raise OSError(errno.EAGAIN, 'busy')

    monkeypatch.setattr(filesystem.fcntl, 'flock', fake_flock)
    lock_fd = _open_lock(str(tmp_path / 'm.lock'))
    try:
        task = asyncio.create_task(istore._acquire_lock(lock_fd, shared=False, filename='meta.json'))
        assert await asyncio.to_thread(in_flock.wait, 2.0)
        task.cancel()
        await asyncio.sleep(0.03)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0.03)
        assert not task.done()
        started = time.monotonic()
        release_flock.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        cancelled_done = True
        assert time.monotonic() - started < 1.0
        await asyncio.sleep(0.02)
        assert not calls_after_cancel
        assert not warnings
    finally:
        release_flock.set()
        os.close(lock_fd)


@pytest.mark.asyncio
@pytest.mark.full
async def test_many_reads_of_one_file_at_once_all_answer_promptly():
    """Readers do not queue behind a reader: 64 reads of one file all answer while another reader holds its lock.

    The test holds the file's lock as a reader for the whole batch. A read that needed the lock to itself
    would wait for it and be refused by the lock's own bounded wait, so every answer is the proof; no clock.
    """
    root = tempfile.mkdtemp()
    try:
        istore = FilesystemStore(f'filesystem://{root}')
        await istore.write_object('m.json', b'{"n": 1}')
        reader = _open_lock(str(istore._lock_path(istore._get_full_path('m.json'))))
        try:
            filesystem._lock_blocking(reader, shared=True)
            answers = await asyncio.gather(*(istore.read_file('m.json') for _ in range(64)))
            filesystem._unlock_blocking(reader)
        finally:
            os.close(reader)
        assert answers == ['{"n": 1}'] * 64
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.asyncio
async def test_read_file_with_metadata_maps_unlinked_after_exists_to_not_found(tmp_path, monkeypatch):
    """If a file vanishes after its existence check (before it is opened), read_file_with_metadata raises StorageNotFoundError."""
    istore = FilesystemStore(f'filesystem://{tmp_path}')
    await istore.write_object('lock.json', b'{"token": "a"}')
    target = tmp_path / 'lock.json'

    # Between the existence check and the open: the read lock is taken there (Windows) or skipped (POSIX, a
    # read-only root), so the file vanishing at that step is the race on every platform
    def unlink_then_skip_lock(full_path):
        if target.exists():
            target.unlink()
        return None

    monkeypatch.setattr(istore, '_try_open_read_lock', unlink_then_skip_lock)
    with pytest.raises(StorageNotFoundError):
        await istore.read_file_with_metadata('lock.json')
