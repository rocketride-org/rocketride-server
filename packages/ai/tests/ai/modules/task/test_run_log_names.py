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
A run log's file names: ids of any length, and ids that differ only by letter case.

The store's disk is imitated (``Disk``): one that ignores case and one that does not, both refusing a name over 255
bytes. The spool folder is on the disk the test runs on; what the run log asks it about case is answered as the
imitated one would. The tests named ``real`` use the disk they run on for both. Windows also refuses a whole path of
260 characters, which many tests with long ids meet there.
"""

import asyncio
import os
from unittest.mock import AsyncMock

import pytest
from rocketlib import extended_length_path

import ai.modules.task.run_log as run_log
from ai.account.store import StorageError
from ai.account.store_providers.filesystem import FilesystemStore
from ai.modules.task.run_log import control_store_path, segment_store_path

from .run_log_helpers import Disk, reader_of, start
from .test_run_log import OWNER, SCOPE_ID, dead_pid, make_file_store

LOWER, UPPER = 'qalog', 'QALOG'


@pytest.fixture(autouse=True)
def fresh_process(monkeypatch):
    """Each test starts as a new server process."""
    monkeypatch.setattr(run_log, '_SPOOL_HOLDERS', {})
    monkeypatch.setattr(run_log, 'WRITERS', {})


@pytest.fixture
def ignoring(monkeypatch):
    real = os.path.exists

    def exists(path):
        folder, name = os.path.split(path)
        return real(path) or (real(folder) and name.lower() in [other.lower() for other in os.listdir(folder)])

    monkeypatch.setattr(run_log, '_ignores_case', lambda folder: True)
    monkeypatch.setattr(os.path, 'exists', exists)
    return Disk(fold=True)


@pytest.fixture
def telling(monkeypatch):
    monkeypatch.setattr(run_log, '_ignores_case', lambda folder: False)
    return Disk(fold=False)


async def run(store, spool, project, source='chat_1', *, says, outcome='ok', **how):
    writer = await start(store, spool, project, source, **how)
    writer.say(says)
    assert await writer.end_run(outcome)


async def said(store, spool, project, source='chat_1', **how):
    """What one log holds: the texts in it and how its runs ended; None for a log that was never written."""
    reader = reader_of(store, spool, project, source, **how)
    try:
        chapters = (await reader.chapters())['chapters']
    except FileNotFoundError:
        return None
    events = (await reader.read())['events']
    begun = {(e['body']['projectId'], e['body']['source']) for e in events if e['body'].get('action') == 'run-begin'}
    assert begun <= {(project, source)}, 'a run of another log'
    return [e['body']['output'] for e in events if e['event'] == 'output'], [c['outcome'] for c in chapters]


def restart(spool):
    """The server process is gone, and its spool with it."""
    run_log.WRITERS.clear()
    run_log._SPOOL_HOLDERS.clear()
    for name in os.listdir(spool):
        os.remove(extended_length_path(os.path.join(spool, name)))


# ==== Length ========================================================================================================

LONG = [('p' * 215, 'webhook_1'), ('p' * 5000, 'webhook_1'), ('p' * 256, 's' * 256)]
# From 212 the spool name fails; at 236 a segment, at 244 the catalog, at 256 the name of any file
LONG += [('pipe', 's' * length) for length in (212, 236, 240, 243, 244, 255, 5000)]


@pytest.mark.parametrize('version', [None, 1])
@pytest.mark.parametrize('owner', [OWNER, '=team/' + 't' * 36, '=org/' + 'o' * 36])
@pytest.mark.parametrize('project, source', LONG)
async def test_real_a_log_with_long_ids_is_kept_and_survives_a_restart(tmp_path, project, source, owner, version):
    store = make_file_store(FilesystemStore(f'filesystem://{tmp_path / "store"}'))
    spool = tmp_path / 'spool'
    how = {'kind': 'deploy', 'version': version, 'owner': owner}
    await run(store, spool, project, source, says='one', **how)
    restart(spool)
    assert await said(store, spool, project, source, **how) == (['one'], ['ok'])
    assert (await reader_of(store, spool, project, source, **how).segment_raw(0))['size'] > 0
    if version:
        assert await reader_of(store, spool, project, source, kind='deploy', owner=owner).pinned_versions() == [1]
    await run(store, spool, project, source, says='two', **how)
    assert await said(store, spool, project, source, **how) == (['one', 'two'], ['ok', 'ok'])
    assert (await reader_of(store, spool, project, source, **how).delete(delete_all=True))['deletedSegments'] == 2
    assert await said(store, spool, project, source, **how) is None


@pytest.mark.parametrize('fold', [True, False])
@pytest.mark.parametrize('version', [None, 3])
@pytest.mark.parametrize('length', [1, 60, 61, 150, 195, 203, 204, 211, 212, 227, 228, 235, 236, 255])
async def test_a_name_that_fits_is_the_plain_one(tmp_path, monkeypatch, length, version, fold):
    monkeypatch.setattr(run_log, '_ignores_case', lambda folder: fold)
    source, disk = 'S' * length, Disk(fold)
    tail = '.deploy' + (f'.v{version:06d}' if version else '')
    plain = {f'pipe/{source}{tail}.000000.jsonl', f'pipe/{source}{tail}.json'}
    writer = await start(disk, tmp_path, 'pipe', source, kind='deploy', version=version)
    spooled = f'{SCOPE_ID}.pipe.{source}{tail}.000000.jsonl'
    assert (os.listdir(tmp_path) == [spooled]) == (len(spooled) <= 255)
    await writer.end_run('ok')
    assert (set(disk.names()) == plain) == all(len(name.split('/')[1]) <= 255 for name in plain)


async def test_long_ids_that_begin_alike_stay_apart(telling, tmp_path):
    ids = [('p' * 300 + end, 's' * 300 + tail) for end in 'ab' for tail in 'ab']
    writers = [await start(telling, tmp_path, *pair) for pair in ids]
    assert len(os.listdir(tmp_path)) == len(ids)
    for number, writer in enumerate(writers):
        writer.say(str(number))
        await writer.end_run('ok')
    for number, pair in enumerate(ids):
        assert await said(telling, tmp_path, *pair) == ([str(number)], ['ok'])


async def test_a_tagged_spool_file_is_still_swept(telling, tmp_path):
    await start(telling, tmp_path, 'p' * 300, 's' * 300, kind='deploy', version=2)
    (name,) = os.listdir(tmp_path)
    assert len(name) <= 255 and run_log._SPOOL_FILE_RE.match(name)


async def test_every_use_of_a_spool_file_is_by_the_path_without_a_length_limit(telling, tmp_path, monkeypatch):
    """Windows' two forms of one path, imitated: the plain one leads nowhere, the long one to the files."""
    plain, long = tmp_path / 'plain', tmp_path / 'long'
    plain.mkdir()
    long.mkdir()
    # The real form is kept too: on Windows these paths are over its limit themselves
    monkeypatch.setattr(
        run_log, 'extended_length_path', lambda path: extended_length_path(path.replace(str(plain), str(long)))
    )
    ids = 'p' * 300, 's' * 300
    writer = await start(telling, plain, *ids)
    writer.say('one')
    assert await said(telling, plain, *ids) == (['one'], [None])
    assert (await reader_of(telling, plain, *ids).segment_raw(0))['size'] > 0
    telling.full = True
    assert not await writer.end_run('ok')
    assert os.listdir(long)
    telling.full = False
    await run(telling, plain, *ids, says='two')
    assert (await said(telling, plain, *ids))[0] == ['one', 'two']
    assert os.listdir(long) == os.listdir(plain) == []


def test_the_folder_of_a_server_that_is_gone_is_removed_by_the_path_without_a_length_limit(tmp_path, monkeypatch):
    gone = tmp_path / f'{run_log._SPOOL_DIR_PREFIX}{dead_pid()}-abcd1234'
    gone.mkdir()
    removed = []
    monkeypatch.setattr(run_log, 'extended_length_path', lambda path: f'long:{path}')
    monkeypatch.setattr(run_log.shutil, 'rmtree', lambda path, **how: removed.append(path))
    run_log.sweep_spool_root(str(tmp_path))
    assert removed == [f'long:{gone}']


@pytest.mark.parametrize('project, source', [('never', 'chat_1'), *LONG])
async def test_real_a_log_never_written_reads_as_empty_at_any_length(tmp_path, project, source):
    reader = reader_of(make_file_store(FilesystemStore(f'filesystem://{tmp_path}')), tmp_path, project, source)
    assert await reader.pinned_versions() == []
    for ask in (reader.chapters, reader.read, reader.delete):
        with pytest.raises(FileNotFoundError, match='No run log'):
            await ask()


async def test_a_store_that_fails_is_not_an_empty_log(telling, tmp_path):
    await run(telling, tmp_path, 'pipe', says='one')
    telling.broken = True
    for ask in (reader_of(telling, tmp_path, 'pipe').chapters, reader_of(telling, tmp_path, 'pipe').read):
        with pytest.raises(StorageError):
            await ask()
    with pytest.raises(StorageError):
        await start(telling, tmp_path, 'pipe')


# ==== Letter case ===================================================================================================

TWINS = [((LOWER, 'chat_1'), (UPPER, 'chat_1')), (('pipe', 'chat_1'), ('pipe', 'CHAT_1'))]


@pytest.mark.parametrize('version', [None, 1])
@pytest.mark.parametrize('first, second', TWINS)
async def test_twins_one_after_the_other_each_have_their_log(ignoring, tmp_path, first, second, version):
    await run(ignoring, tmp_path, *first, says='first', version=version)
    await run(ignoring, tmp_path, *second, says='second', version=version)
    for _ in range(2):
        assert await said(ignoring, tmp_path, *first, version=version) == (['first'], ['ok'])
        assert await said(ignoring, tmp_path, *second, version=version) == (['second'], ['ok'])
        restart(tmp_path)
    await run(ignoring, tmp_path, *second, says='again', version=version)
    assert await said(ignoring, tmp_path, *second, version=version) == (['second', 'again'], ['ok', 'ok'])
    if version:
        assert 1 in await reader_of(ignoring, tmp_path, *second).pinned_versions()


@pytest.mark.parametrize('first, second', TWINS)
async def test_twins_at_once_each_end_as_they_ended(ignoring, tmp_path, first, second):
    one = await start(ignoring, tmp_path, *first)
    two = await start(ignoring, tmp_path, *second)
    one.say('first')
    two.say('second')
    assert len({name.lower() for name in os.listdir(tmp_path)}) == 2
    # Live: each reader is served its own
    assert await said(ignoring, tmp_path, *first) == (['first'], [None])
    assert await said(ignoring, tmp_path, *second) == (['second'], [None])
    await two.end_run('ok')
    await one.end_run('cancelled')
    assert await said(ignoring, tmp_path, *first) == (['first'], ['cancelled'])
    assert await said(ignoring, tmp_path, *second) == (['second'], ['ok'])


async def test_twins_that_start_for_the_first_time_together(ignoring, tmp_path):
    one, two = await asyncio.gather(start(ignoring, tmp_path, LOWER), start(ignoring, tmp_path, UPPER))
    one.say('one')
    two.say('two')
    await asyncio.gather(one.end_run('ok'), two.end_run('cancelled'))
    assert await said(ignoring, tmp_path, LOWER) == (['one'], ['ok'])
    assert await said(ignoring, tmp_path, UPPER) == (['two'], ['cancelled'])


async def test_a_twin_keeps_its_name_when_the_other_log_is_deleted(ignoring, tmp_path):
    await run(ignoring, tmp_path, LOWER, says='low')
    await run(ignoring, tmp_path, UPPER, says='up')
    await reader_of(ignoring, tmp_path, LOWER).delete(delete_all=True)
    restart(tmp_path)
    assert await said(ignoring, tmp_path, LOWER) is None
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])
    await run(ignoring, tmp_path, UPPER, says='up2')
    await run(ignoring, tmp_path, LOWER, says='low2')
    assert await said(ignoring, tmp_path, UPPER) == (['up', 'up2'], ['ok', 'ok'])
    assert await said(ignoring, tmp_path, LOWER) == (['low2'], ['ok'])


async def test_the_name_is_taken_while_its_run_is_live_also_right_after_a_delete(ignoring, tmp_path):
    live = await start(ignoring, tmp_path, LOWER)
    await reader_of(ignoring, tmp_path, LOWER).delete(delete_all=True)
    twin = await start(ignoring, tmp_path, UPPER)
    live.say('low')
    twin.say('up')
    await live.end_run('ok')
    await twin.end_run('ok')
    assert (await said(ignoring, tmp_path, LOWER))[0] == ['low']
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])


async def test_a_twin_that_starts_in_the_middle_of_a_delete_finds_the_name_taken(ignoring, tmp_path):
    """The live run's catalog is gone for a moment; the lock both logs share keeps the twin from looking then."""
    live = await start(ignoring, tmp_path, LOWER)
    live.say('low')
    deleting = asyncio.create_task(reader_of(ignoring, tmp_path, LOWER).delete(delete_all=True))
    while not deleting.done() and any(name.startswith(f'{LOWER}/chat_1.dev.json') for name in ignoring.names()):
        await asyncio.sleep(0)
    twin = await start(ignoring, tmp_path, UPPER)
    await deleting
    assert twin._store_tag and not live._store_tag
    await twin.end_run('ok')
    await live.end_run('ok')
    assert await said(ignoring, tmp_path, UPPER) == ([], ['ok'])


async def test_a_tagged_log_is_tagged_in_the_spool_too_whoever_opens_first(ignoring, tmp_path):
    await run(ignoring, tmp_path, LOWER, says='low')
    await run(ignoring, tmp_path, UPPER, says='up')
    restart(tmp_path)
    twin = await start(ignoring, tmp_path, UPPER)
    assert twin._store_tag and twin._spool_tag == twin._store_tag
    assert f'.{twin._spool_tag}.' in os.listdir(tmp_path)[0]
    await twin.end_run('ok')


async def test_the_history_of_a_live_twin_is_deleted_and_the_others_stays(ignoring, tmp_path, monkeypatch):
    await run(ignoring, tmp_path, LOWER, says='low')
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    live = await start(ignoring, tmp_path, UPPER)
    for number in range(6):
        live.say(f'up {number}')
    assert await live._drain_uploads()
    before = [name for name in ignoring.names() if 'chat_1.dev' in name]
    assert (await reader_of(ignoring, tmp_path, UPPER).delete(delete_all=True))['deletedSegments']
    assert [name for name in ignoring.names() if 'chat_1.dev' in name] == before
    assert await said(ignoring, tmp_path, LOWER) == (['low'], ['ok'])
    assert len([name for name in ignoring.names() if name.endswith('.jsonl')]) == 1
    await live.end_run('ok')


@pytest.mark.parametrize('deleted', [False, True])
async def test_the_name_is_taken_though_the_live_runs_catalog_could_not_be_stored(
    ignoring, tmp_path, deleted, monkeypatch
):
    ignoring.full = not deleted
    live = await start(ignoring, tmp_path, LOWER)
    ignoring.full = True
    if deleted:
        # The delete stores its tombstone first (a refused one stops it); the disk is full from then on
        ignoring.full = False
        put_bytes = ignoring.put_bytes

        async def full_after_the_tombstone(path, data):
            await put_bytes(path, data)
            ignoring.full = ignoring.full or path.endswith('.deleted')

        with monkeypatch.context() as filling:
            filling.setattr(ignoring, 'put_bytes', full_after_the_tombstone)
            await reader_of(ignoring, tmp_path, LOWER).delete(delete_all=True)
        assert ignoring.full and ignoring.names() == []
    ignoring.full = False
    twin = await start(ignoring, tmp_path, UPPER)
    live.say('low')
    twin.say('up')
    await twin.end_run('ok')
    await live.end_run('cancelled')
    assert (await said(ignoring, tmp_path, LOWER))[0] == ['low']
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])


async def test_a_name_held_by_no_one_is_taken_plain(ignoring, tmp_path):
    """The live run of the other spelling could not store its catalog either, but its names are the tagged ones."""
    await run(ignoring, tmp_path, LOWER, says='low')
    ignoring.full = True
    twin = await start(ignoring, tmp_path, UPPER)
    ignoring.full = False
    assert twin._store_tag and len(ignoring.names()) == 2
    await reader_of(ignoring, tmp_path, LOWER).delete(delete_all=True)
    live = await start(ignoring, tmp_path, LOWER)
    assert (live._store_tag, live._spool_tag) == ('', '')
    twin.say('up')
    live.say('low2')
    await live.end_run('ok')
    await twin.end_run('ok')
    assert await said(ignoring, tmp_path, LOWER) == (['low2'], ['ok'])
    assert (await said(ignoring, tmp_path, UPPER))[0] == ['up']


async def test_the_newest_segment_of_a_live_run_is_readable_at_once(ignoring, tmp_path):
    """The catalog names it from its next write on, up to a minute later."""
    await run(ignoring, tmp_path, LOWER, says='low')
    live = await start(ignoring, tmp_path, UPPER)
    live.say('one')
    async with run_log.stream_lock(run_log.writer_key(SCOPE_ID, live._stream)):
        live._seal_active()
    live.say('two')
    reader = reader_of(ignoring, tmp_path, UPPER)
    assert 'one' in (await reader.segment_raw(0))['data'] and 'two' in (await reader.segment_raw(1))['data']
    with pytest.raises(FileNotFoundError):
        await reader.segment_raw(2)
    await live.end_run('ok')


@pytest.mark.parametrize('again', [False, True])
async def test_every_segment_stays_readable_while_its_run_ends(telling, tmp_path, monkeypatch, again):
    """The stored catalog lists the newest ones only once they are stored; also when the next run already waits."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    live = await start(telling, tmp_path, LOWER)
    for number in range(8):
        live.say(f'low {number}')
    reader = reader_of(telling, tmp_path, LOWER)
    whole = [(await reader.segment_raw(number))['data'] for number in range(3)]
    stored, put = asyncio.Event(), telling.put_bytes

    async def held_back(path, data):
        await stored.wait()
        await put(path, data)

    monkeypatch.setattr(telling, 'put_bytes', held_back)
    ending = [asyncio.create_task(live.end_run('ok'))]
    while live.is_live:
        await asyncio.sleep(0)
    if again:
        ending.append(asyncio.create_task(start(telling, tmp_path, LOWER)))
        while not run_log.WRITERS[live.key].is_opening:
            await asyncio.sleep(0)
    for number, data in enumerate(whole):
        assert (await reader.segment_raw(number))['data'].startswith(data)
    stored.set()
    await asyncio.gather(*ending)
    for number, data in enumerate(whole):
        assert (await reader.segment_raw(number))['data'].startswith(data)


async def test_a_segment_stored_while_the_catalog_is_read_is_found(telling, tmp_path, monkeypatch):
    """The catalog read is the one before the segment was listed, and its spool file is gone right after."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    writer = await start(telling, tmp_path, LOWER)
    before = dict(telling.files)
    for number in range(8):
        writer.say(f'low {number}')
    await writer.end_run('ok')
    read, answers = telling.read, [next(iter(before.values()))]

    async def late(path):
        return answers.pop() if answers and path.endswith('.json') else await read(path)

    monkeypatch.setattr(telling, 'read', late)
    assert 'low 7' in (await reader_of(telling, tmp_path, LOWER).segment_raw(3))['data']
    assert not answers


async def test_a_segment_no_catalog_lists_is_nobodys(ignoring, tmp_path, monkeypatch):
    """A run whose catalog could never be stored leaves its segments under the plain name."""
    live = await start(ignoring, tmp_path, LOWER)
    live.say('low')
    ignoring.files.clear()
    monkeypatch.setattr(live, '_write_control', AsyncMock(return_value=False))
    await live.end_run('ok')
    assert [name for name in ignoring.names() if name.endswith('.jsonl')]
    twin = reader_of(ignoring, tmp_path, UPPER)
    with pytest.raises(FileNotFoundError):
        await twin.segment_raw(0)
    restart(tmp_path)
    await run(ignoring, tmp_path, UPPER, says='up')
    assert 'up' in (await twin.segment_raw(0))['data']
    left = run_log.scope_paths(OWNER)[0] + segment_store_path(LOWER, 'chat_1', 'dev', 7)
    ignoring.files[left] = b'{}'
    with pytest.raises(FileNotFoundError):
        await twin.segment_raw(7)


@pytest.mark.parametrize('project', [LOWER, 'p' * 215])
async def test_a_segment_stored_whose_catalog_was_not_stays_in_the_log_after_a_restart(
    telling, tmp_path, monkeypatch, project
):
    """Its upload landed, the catalog that would list it as stored did not, and the server went: the next run keeps it."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    writer = await start(telling, tmp_path, project)
    for number in range(8):
        writer.say(f'low {number}')
    # The stored catalog lists the sealed segments, all still in the spool; a reader is shown them
    assert await writer._write_control()
    sealed = [seg['id'] for seg in writer._control['segments']]
    assert len(sealed) >= 2 and {seg['state'] for seg in writer._control['segments']} == {'spooled'}
    reader = reader_of(telling, tmp_path, project)
    first = (await reader.segment_raw(sealed[0]))['data']
    # The first upload lands, and from then on no catalog can be stored
    monkeypatch.setattr(writer, '_write_control', AsyncMock(return_value=False))
    assert not await writer._drain_uploads()
    assert reader._segment_path(sealed[0]) in telling.files
    # Under the next number lies a piece of an earlier history, of another size: it is not this run's
    telling.files[reader._segment_path(sealed[1])] = b'{"of": "an earlier history"}\n'
    writer._worker.cancel()
    writer._close_spool_handle()
    restart(tmp_path)
    again = await start(telling, tmp_path, project)
    assert (await reader.segment_raw(sealed[0]))['data'] == first
    states = {seg['id']: seg['state'] for seg in again._control['segments']}
    assert states.get(sealed[0]) == 'uploaded' and sealed[1] not in states
    with pytest.raises(FileNotFoundError):
        await reader.segment_raw(sealed[1])
    await again.end_run('ok')
    assert (await reader.segment_raw(sealed[0]))['data'] == first


async def stored_but_not_listed(store, spool, project):
    """A run whose first upload landed and whose catalog then could not be stored, and the server went."""
    writer = await start(store, spool, project)
    for number in range(8):
        writer.say(f'low {number}')
    assert await writer._write_control()
    sealed = [seg['id'] for seg in writer._control['segments']]
    assert len(sealed) >= 2 and {seg['state'] for seg in writer._control['segments']} == {'spooled'}
    first = (await reader_of(store, spool, project).segment_raw(sealed[0]))['data']
    writer._write_control = AsyncMock(return_value=False)
    assert not await writer._drain_uploads()
    writer._worker.cancel()
    writer._close_spool_handle()
    restart(spool)
    return sealed, first


async def test_a_piece_of_an_earlier_history_of_the_same_size_is_not_taken_for_this_runs(
    telling, tmp_path, monkeypatch
):
    """Under the next number lies an earlier history's piece of the very size the catalog recorded: it is not kept."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    sealed, first = await stored_but_not_listed(telling, tmp_path, LOWER)
    reader = reader_of(telling, tmp_path, LOWER)
    assert reader._segment_path(sealed[1]) not in telling.files
    entry = next(seg for seg in (await reader._load_control())['segments'] if seg['id'] == sealed[1])
    telling.files[reader._segment_path(sealed[1])] = b'x' * entry['bytes']
    again = await start(telling, tmp_path, LOWER)
    states = {seg['id']: seg['state'] for seg in again._control['segments']}
    assert states.get(sealed[0]) == 'uploaded' and sealed[1] not in states
    assert (await reader.segment_raw(sealed[0]))['data'] == first
    with pytest.raises(FileNotFoundError):
        await reader.segment_raw(sealed[1])
    await again.end_run('ok')


class Faltering(FilesystemStore):
    """A store on disk whose pieces cannot be read while it is ``down``; its catalogs can."""

    down = False

    def _check(self, filename):
        if self.down and filename.endswith('.jsonl'):
            raise StorageError(f'the store did not answer for {filename}')

    async def get_file_info(self, filename):
        self._check(filename)
        return await super().get_file_info(filename)

    async def open_read(self, filename):
        self._check(filename)
        return await super().open_read(filename)

    async def read_bytes(self, filename):
        self._check(filename)
        return await super().read_bytes(filename)


async def test_a_stored_piece_the_store_cannot_be_asked_about_is_not_dropped(tmp_path, monkeypatch):
    """The store fails to answer for a piece no catalog lists as stored: the run is logged, and the piece stays listed.

    It stays as spooled and is not queued (there is nothing here to upload); the catalog the run stores
    still lists it, and the next open asks the store again.
    """
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    disk = Faltering(f'filesystem://{tmp_path / "store"}')
    store, spool = make_file_store(disk), tmp_path / 'spool'
    sealed, first = await stored_but_not_listed(store, spool, LOWER)
    disk.down = True
    during = await start(store, spool, LOWER)
    assert {seg['id']: seg['state'] for seg in during._control['segments']}.get(sealed[0]) == 'spooled'
    assert sealed[0] not in during._upload_queue
    during.say('logged while the store failed')
    await during.end_run('ok')
    disk.down = False
    listed = {seg['id']: seg['state'] for seg in (await reader_of(store, spool, LOWER)._load_control())['segments']}
    assert listed.get(sealed[0]) == 'spooled'
    reader = reader_of(store, spool, LOWER)
    assert (await reader.segment_raw(sealed[0]))['data'] == first
    # The run itself was logged
    logged = [(await reader.segment_raw(seg_id))['data'] for seg_id in listed if seg_id not in sealed]
    assert any('logged while the store failed' in data for data in logged)
    restart(spool)
    again = await start(store, spool, LOWER)
    assert {seg['id']: seg['state'] for seg in again._control['segments']}.get(sealed[0]) == 'uploaded'
    assert (await reader_of(store, spool, LOWER).segment_raw(sealed[0]))['data'] == first
    await again.end_run('ok')


@pytest.mark.parametrize('damaged', [False, True])
async def test_a_segment_the_store_refused_is_served_from_the_spool(ignoring, tmp_path, damaged):
    """The store took nothing of the run, not even a catalog: its file waits in the spool, and is its own log's only."""
    ignoring.full = True
    writer = await start(ignoring, tmp_path, LOWER)
    writer.say('low')
    assert not await writer.end_run('ok')
    # Kept to retry its flush (has_pending_flush) until it gives up: given up here, only the store and spool answer
    await writer._tear_down()
    if damaged:
        ignoring.files[writer._control_path()] = b'{not json'
    reader = reader_of(ignoring, tmp_path, LOWER)
    assert 'low' in (await reader.segment_raw(0))['data']
    with pytest.raises(ValueError if damaged else FileNotFoundError):
        await reader.segment_raw(1)
    with pytest.raises(FileNotFoundError):
        await reader_of(ignoring, tmp_path, UPPER).segment_raw(0)


@pytest.mark.parametrize('project', [LOWER, 'p' * 215])
@pytest.mark.parametrize('disk', ['ignoring', 'telling'])
async def test_a_segment_in_the_spool_is_served_while_the_store_cannot_be_read(disk, project, request, tmp_path):
    """The store took nothing of the run, and now cannot be read at all: the file the run left in the spool is served."""
    store = request.getfixturevalue(disk)
    store.full = True
    writer = await start(store, tmp_path, project)
    writer.say('low')
    assert not await writer.end_run('ok')
    # Kept to retry its flush (has_pending_flush) until it gives up: given up here, only the store and spool answer
    await writer._tear_down()
    store.broken = True
    assert 'low' in (await reader_of(store, tmp_path, project).segment_raw(0))['data']
    # Nothing of it waits in the spool: only the store could say
    with pytest.raises(StorageError):
        await reader_of(store, tmp_path, project).segment_raw(1)


async def test_a_failed_read_of_a_listed_segment_is_raised(telling, tmp_path, monkeypatch):
    """The catalog lists the segment and the spool has none: a failed read of it is raised, only a missing file is missing."""
    await run(telling, tmp_path, LOWER, says='low')
    restart(tmp_path)
    reader = reader_of(telling, tmp_path, LOWER)
    path = reader._segment_path(0)
    assert path in telling.files and 'low' in (await reader.segment_raw(0))['data']
    real = telling.read

    async def read(name):
        if name == path:
            raise StorageError('the read timed out')
        return await real(name)

    monkeypatch.setattr(telling, 'read', read)
    with pytest.raises(StorageError, match='timed out'):
        await reader.segment_raw(0)
    monkeypatch.setattr(telling, 'read', real)
    del telling.files[path]
    with pytest.raises(FileNotFoundError):
        await reader.segment_raw(0)


async def test_while_the_store_cannot_be_read_a_spool_file_is_served_only_to_its_own_log(ignoring, tmp_path):
    """Where the spool folder ignores case, the other spelling's plain name is that file's too: it is not served there."""
    ignoring.full = True
    writer = await start(ignoring, tmp_path, LOWER)
    writer.say('low')
    assert not await writer.end_run('ok')
    # Kept to retry its flush (has_pending_flush) until it gives up: given up here, only the store and spool answer
    await writer._tear_down()
    ignoring.broken = True
    with pytest.raises(StorageError):
        await reader_of(ignoring, tmp_path, UPPER).segment_raw(0)
    # A file under each of a log's two names: which is the run's, only the store could say
    reader = reader_of(ignoring, tmp_path, LOWER)
    tag = run_log.log_tag(SCOPE_ID, LOWER, 'chat_1')
    plain = reader._spool_path(0)
    with open(run_log.spool_path(str(tmp_path), SCOPE_ID, reader._stream, 0, tag), 'wb') as f, open(plain, 'rb') as g:
        f.write(g.read())
    with pytest.raises(StorageError):
        await reader.segment_raw(0)


async def test_a_left_over_segment_is_not_a_live_runs_next_one(ignoring, tmp_path):
    """Between two segments a live run has none open: what lies under its next number is another log's."""
    live = await start(ignoring, tmp_path, UPPER)
    live.say('one')
    for number in (1, 2):
        left = run_log.scope_paths(OWNER)[0] + segment_store_path(LOWER, 'chat_1', 'dev', number)
        ignoring.files[left] = b'{"of": "the other log"}\n'
    async with run_log.stream_lock(run_log.writer_key(SCOPE_ID, live._stream)):
        live._seal_active()
    reader = reader_of(ignoring, tmp_path, UPPER)
    with pytest.raises(FileNotFoundError):
        await reader.segment_raw(1)
    live.say('two')
    assert 'two' in (await reader.segment_raw(1))['data']
    with pytest.raises(FileNotFoundError):
        await reader.segment_raw(2)
    await live.end_run('ok')


@pytest.mark.parametrize('live', [True, False])
async def test_a_delete_and_a_raw_segment_touch_their_own_log_only(ignoring, tmp_path, live):
    writer = await start(ignoring, tmp_path, LOWER)
    writer.say('low')
    if not live:
        await writer.end_run('ok')
    twin = reader_of(ignoring, tmp_path, UPPER)
    # A spelling that never ran has no log, while the other one is live too
    with pytest.raises(FileNotFoundError):
        await twin.delete(delete_all=True)
    with pytest.raises(FileNotFoundError):
        await twin.segment_raw(0)
    assert await said(ignoring, tmp_path, UPPER) is None
    await run(ignoring, tmp_path, UPPER, says='up')
    assert 'up' in (await twin.segment_raw(0))['data']
    assert (await twin.delete(delete_all=True))['deletedSegments'] == 1
    assert (await said(ignoring, tmp_path, LOWER))[0] == ['low']


async def test_the_tag_is_counted_in_the_length(ignoring, tmp_path):
    """A twin's name just under the limit: with the tag behind the full ids it would be over it."""
    for length in range(195, 215):
        source = 's' * length
        await run(ignoring, tmp_path, 'pipe', source, says='low')
        await run(ignoring, tmp_path, 'pipe', source.upper(), says='up')
        assert await said(ignoring, tmp_path, 'pipe', source.upper()) == (['up'], ['ok'])


@pytest.mark.parametrize('together', [False, True])
async def test_where_case_counts_every_name_stays_plain(telling, tmp_path, together):
    if together:
        one, two = await asyncio.gather(start(telling, tmp_path, LOWER), start(telling, tmp_path, UPPER))
    else:
        one, two = await start(telling, tmp_path, LOWER), await start(telling, tmp_path, UPPER)
    names = [os.path.basename(writer._spool_path(0)) for writer in (one, two)]
    assert names == [f'{SCOPE_ID}.{project}.chat_1.dev.000000.jsonl' for project in (LOWER, UPPER)]
    assert telling.names() == [f'{project}/chat_1.dev.json' for project in (UPPER, LOWER)]


async def test_where_case_counts_a_delete_leaves_the_others_name_plain(telling, tmp_path):
    live = await start(telling, tmp_path, LOWER)
    await reader_of(telling, tmp_path, LOWER).delete(delete_all=True)
    await start(telling, tmp_path, UPPER)
    assert telling.names() == [f'{project}/chat_1.dev.json' for project in (UPPER, LOWER)]
    await live.end_run('ok')


async def test_the_spool_alone_ignores_case(tmp_path, monkeypatch):
    """The store is S3 and the spool a Mac's: plain names there, two spool files here, at every segment."""
    monkeypatch.setattr(run_log, '_ignores_case', lambda folder: True)
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    disk = Disk(fold=False)
    one = await start(disk, tmp_path, LOWER)
    two = await start(disk, tmp_path, UPPER)
    for number in range(12):
        one.say(f'low {number}')
        two.say(f'up {number}')
    files = [name.lower() for name in os.listdir(tmp_path)]
    assert len(files) == len(set(files)) > 4
    await one.end_run('ok')
    await two.end_run('ok')
    assert {name.split('/')[1].count('.') for name in disk.names()} == {2, 3}, 'a tag in the store'
    assert (await said(disk, tmp_path, UPPER))[0] == [f'up {number}' for number in range(12)]
    assert (await said(disk, tmp_path, LOWER))[0] == [f'low {number}' for number in range(12)]


async def test_a_spool_file_still_waiting_is_not_taken_by_the_twin(ignoring, tmp_path):
    """The first run ended and its upload failed: its file waits in the spool, with no catalog in the store."""
    writer = await start(ignoring, tmp_path, LOWER)
    writer.say('low')
    ignoring.broken = True
    assert not await writer.end_run('ok')
    ignoring.broken = False
    waiting = set(os.listdir(tmp_path))
    before = {name: (tmp_path / name).read_bytes() for name in waiting}
    await run(ignoring, tmp_path, UPPER, says='up')
    assert {name: (tmp_path / name).read_bytes() for name in waiting} == before


async def test_a_spool_file_still_waiting_is_found_by_its_owner_though_the_twin_ran_in_between(ignoring, tmp_path):
    """The store took nothing of the first run, not even a catalog: only its spool file says the name is taken."""
    ignoring.full = True
    writer = await start(ignoring, tmp_path, LOWER)
    writer.say('low')
    assert not await writer.end_run('ok')
    ignoring.full = False
    assert await said(ignoring, tmp_path, UPPER) is None
    await run(ignoring, tmp_path, UPPER, says='up')
    await run(ignoring, tmp_path, LOWER, says='low2')
    assert (await said(ignoring, tmp_path, LOWER))[0] == ['low', 'low2']
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])
    # Stored, it holds the name no longer by its file but by its catalog, and lets go of it with that
    await reader_of(ignoring, tmp_path, LOWER).delete(delete_all=True)
    await reader_of(ignoring, tmp_path, UPPER).delete(delete_all=True)
    await run(ignoring, tmp_path, UPPER, says='up2')
    assert 'QALOG/chat_1.dev.json' in ignoring.names()


async def test_a_file_that_waits_under_a_tagged_name_is_found_by_the_next_run(telling, tmp_path):
    """The store takes nothing while both run: the second log's name is a tagged one, and no catalog says so."""
    telling.full = True
    live = await start(telling, tmp_path, LOWER)
    twin = await start(telling, tmp_path, UPPER)
    twin.say('up')
    assert twin._store_tag and not await twin.end_run('ok')
    telling.full = False
    await live.end_run('ok')
    await run(telling, tmp_path, UPPER, says='up2')
    assert (await said(telling, tmp_path, UPPER))[0] == ['up', 'up2']


async def test_a_reader_takes_no_spool_name(ignoring, tmp_path):
    assert await said(ignoring, tmp_path, UPPER) is None
    live = await start(ignoring, tmp_path, LOWER)
    assert live._spool_tag == ''
    await live.end_run('ok')


async def test_a_log_mixed_before_stays_with_the_pipe_its_catalog_names(ignoring, tmp_path):
    await run(ignoring, tmp_path, LOWER, says='mixed')
    before = dict(ignoring.files)
    assert await said(ignoring, tmp_path, UPPER) is None
    await run(ignoring, tmp_path, UPPER, says='new')
    assert {name: ignoring.files[name] for name in before} == before


@pytest.mark.parametrize('catalog', [b'{not json', b'{"segments": []}', b'{"projectId": "qalog"}'])
async def test_a_catalog_that_names_no_ids_is_the_callers_own(ignoring, tmp_path, catalog):
    ignoring.files[f'={OWNER[1:]}/' + control_store_path(LOWER, 'chat_1', 'dev')] = catalog
    await run(ignoring, tmp_path, UPPER, says='one')
    assert len([name for name in ignoring.names() if name.endswith('.json')]) == 1


async def test_a_log_kept_under_its_tagged_name_is_found_though_the_others_catalog_is_damaged(ignoring, tmp_path):
    """The plain catalog can no longer say whose it is; the tagged one can."""
    await run(ignoring, tmp_path, LOWER, says='low')
    await run(ignoring, tmp_path, UPPER, says='up')
    (plain,) = [name for name in ignoring.files if name.endswith('/chat_1.dev.json')]
    ignoring.files[plain] = b'{not json'
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])
    await run(ignoring, tmp_path, UPPER, says='up2')
    assert await said(ignoring, tmp_path, UPPER) == (['up', 'up2'], ['ok', 'ok'])
    assert ignoring.files[plain] == b'{not json'


async def test_the_name_is_taken_though_the_live_runs_catalog_is_damaged(ignoring, tmp_path):
    live = await start(ignoring, tmp_path, LOWER)
    (plain,) = ignoring.files
    ignoring.files[plain] = b'{not json'
    assert await said(ignoring, tmp_path, UPPER) is None
    twin = await start(ignoring, tmp_path, UPPER)
    live.say('low')
    twin.say('up')
    await live.end_run('ok')
    await twin.end_run('ok')
    assert await said(ignoring, tmp_path, LOWER) == (['low'], ['ok'])
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])


@pytest.mark.parametrize('catalog', [b'{not json', b'{"segments": []}'])
async def test_where_case_counts_a_damaged_catalog_is_its_own_logs_also_beside_a_live_twin(
    telling, tmp_path, monkeypatch, catalog
):
    await run(telling, tmp_path, UPPER, says='up')
    (mine,) = [name for name in telling.files if name.endswith('.json')]
    telling.files[mine] = catalog
    live = await start(telling, tmp_path, LOWER)
    reader = reader_of(telling, tmp_path, UPPER)
    if catalog == b'{not json':
        with pytest.raises(ValueError):
            await reader.read()
    else:
        assert (await reader.read())['events'] == []
    # Another log's run starts while the catalogs are compared
    read = run_log._read_catalog

    async def and_one_starts(store, path):
        run_log.WRITERS.setdefault(f'user-x/{len(run_log.WRITERS)}.a.dev', live)
        return await read(store, path)

    with monkeypatch.context() as busy:
        busy.setattr(run_log, '_read_catalog', and_one_starts)
        twin = await start(telling, tmp_path, UPPER)
    assert twin._store_tag == live._store_tag == ''
    await twin.end_run('ok')
    await live.end_run('ok')


async def test_where_case_counts_a_failed_write_of_a_log_that_has_a_catalog_moves_no_one(telling, tmp_path):
    """The catalog of its earlier run is there, and not found under the second spelling: the disk tells case apart."""
    await run(telling, tmp_path, LOWER, says='low')
    telling.full = True
    live = await start(telling, tmp_path, LOWER)
    telling.full = False
    twin = await start(telling, tmp_path, UPPER)
    assert live._store_tag == twin._store_tag == ''
    await twin.end_run('ok')
    await live.end_run('ok')


async def test_the_name_is_taken_though_the_live_runs_catalog_was_removed_by_hand(ignoring, tmp_path):
    live = await start(ignoring, tmp_path, LOWER)
    live.say('low')
    ignoring.files.clear()
    twin = await start(ignoring, tmp_path, UPPER)
    twin.say('up')
    await live.end_run('ok')
    await twin.end_run('ok')
    assert (await said(ignoring, tmp_path, LOWER))[0] == ['low']
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])


async def test_where_case_counts_a_failed_first_write_moves_the_twin(telling, tmp_path):
    """With no catalog of either, nothing says what the store makes of case: the second log takes the safe name."""
    telling.full = True
    live = await start(telling, tmp_path, LOWER)
    telling.full = False
    twin = await start(telling, tmp_path, UPPER)
    assert twin._store_tag and not live._store_tag
    twin.say('up')
    await twin.end_run('ok')
    await live.end_run('ok')
    assert await said(telling, tmp_path, UPPER) == (['up'], ['ok'])


async def test_the_name_is_taken_though_the_delete_of_the_live_log_was_cut_off(ignoring, tmp_path, monkeypatch):
    """The delete ends right after the store let go of the catalog, before anything else of it ran."""
    live = await start(ignoring, tmp_path, LOWER)
    delete = ignoring.delete

    async def gone_then_cut(path):
        await delete(path)
        raise asyncio.CancelledError

    with monkeypatch.context() as cut:
        cut.setattr(ignoring, 'delete', gone_then_cut)
        with pytest.raises(asyncio.CancelledError):
            await reader_of(ignoring, tmp_path, LOWER).delete(delete_all=True)
    assert ignoring.names() == []
    twin = await start(ignoring, tmp_path, UPPER)
    live.say('low')
    twin.say('up')
    await live.end_run('ok')
    await twin.end_run('ok')
    assert (await said(ignoring, tmp_path, LOWER))[0] == ['low']
    assert await said(ignoring, tmp_path, UPPER) == (['up'], ['ok'])


async def test_an_id_with_odd_letters_is_the_one_its_file_name_says(ignoring, tmp_path):
    """The names never told ``my pipe`` from ``my_pipe``: a log asked for by either is one log, as before."""
    await run(ignoring, tmp_path, 'my pipe', says='one')
    reader = reader_of(ignoring, tmp_path, 'my_pipe')
    assert [e['body']['output'] for e in (await reader.read())['events'] if e['event'] == 'output'] == ['one']


async def test_what_sealed_values_are_bound_to_never_follows_the_file_name(ignoring, tmp_path):
    await run(ignoring, tmp_path, LOWER, says='low')
    for project in (UPPER, 'p' * 300):
        writer = await start(ignoring, tmp_path, project)
        assert writer._store_tag
        assert writer.seal_scope[1] == f'{SCOPE_ID}/{project}.chat_1.dev'


async def test_real_this_disks_own_answer_about_case(tmp_path):
    (tmp_path / 'made-Here').touch()
    ignores = os.path.exists(tmp_path / 'MADE-hERE')
    for name in ('Spool-x', 'rocketride-log-spool-71-ab_c', 'RR'):
        (tmp_path / name).mkdir()
        assert run_log._ignores_case(str(tmp_path / name)) == ignores


@pytest.mark.parametrize('fold', [True, False])
def test_the_disk_is_asked_about_case(monkeypatch, fold):
    there = os.path.abspath('/srv/spool/rr-Log-7')
    monkeypatch.setattr(os.path, 'exists', lambda path: path == there or (fold and path.lower() == there.lower()))
    assert run_log._ignores_case(there) == fold


async def test_real_twins_on_this_disk(tmp_path):
    store, spool = make_file_store(FilesystemStore(f'filesystem://{tmp_path / "store"}')), tmp_path / 'spool-x'
    spool.mkdir()
    one, two = await asyncio.gather(start(store, spool, LOWER), start(store, spool, UPPER))
    one.say('one')
    two.say('two')
    await asyncio.gather(one.end_run('ok'), two.end_run('cancelled'))
    assert await said(store, spool, LOWER) == (['one'], ['ok'])
    assert await said(store, spool, UPPER) == (['two'], ['cancelled'])


def test_the_names_of_a_tagged_log():
    """The form itself is fixed: a later server must find the logs this one wrote."""
    tag = run_log.log_tag('user-local', LOWER, 'S' * 300)
    assert tag == '3c81ea61b92c2e81'
    ids = (LOWER, 'S' * 300, 'deploy')
    assert control_store_path(*ids, 2, tag) == f'.logs/qalog/{"S" * 60}.{tag}.deploy.v000002.json'
    assert segment_store_path(*ids, 7, None, tag) == f'.logs/qalog/{"S" * 60}.{tag}.deploy.000007.jsonl'
    assert control_store_path('P' * 300, 'chat', 'dev', tag=tag) == f'.logs/{"P" * 60}.{tag}/chat.{tag}.dev.json'
    spool = run_log.spool_path('/s', 'user-local', run_log.stream_name(*ids), 7, tag)
    assert os.path.basename(spool) == f'user-local.qalog.{"S" * 60}.{tag}.deploy.000007.jsonl'
