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

"""Two deletes of one folder of the filesystem store at the same moment both end with the folder gone."""

import asyncio
import os
import shutil
import threading

import pytest

from ai.account.deployment_backend import FileDeploymentBackend, artifact_content_dir
from ai.account.store import StorageError
from ai.account.store_providers.filesystem import filesystem

ACTOR = {'userId': 'u-1', 'display': 'A', 'email': 'a@example.com'}


@pytest.fixture
def store(tmp_path):
    return filesystem.FilesystemStore(f'filesystem://{tmp_path}')


async def _tree(store, files=6):
    for number in range(files):
        await store.write_file(f'a/v1/sub{number % 2}/f{number}.txt', 'x')
    await store.write_file('a/v10/other.txt', 'x')


@pytest.mark.asyncio
@pytest.mark.parametrize('vanishes', ['file', 'folder', 'all'])
async def test_a_file_or_folder_another_delete_took_first_counts_as_removed(store, tmp_path, vanishes, monkeypatch):
    """The other delete runs between this one's look and its removal: the order is forced."""
    await _tree(store)
    real = os.unlink
    other = []

    def unlink(path, *args, **kwargs):
        if not other:
            other.append(path)
            if vanishes == 'file':
                real(path, *args, **kwargs)
            else:
                monkeypatch.setattr(os, 'unlink', real)
                shutil.rmtree(tmp_path / 'a/v1' / ('sub0' if vanishes == 'folder' else ''))
                if vanishes == 'folder':
                    shutil.rmtree(tmp_path / 'a/v1/sub1')
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', unlink)
    await store.delete_tree('a/v1')

    assert other and not (tmp_path / 'a/v1').exists()
    assert (tmp_path / 'a/v10/other.txt').exists()


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_removed_still_fails_the_delete(store, tmp_path, monkeypatch):
    await _tree(store)
    real = os.unlink

    def unlink(path, *args, **kwargs):
        if str(path).endswith('f3.txt'):
            raise PermissionError(13, 'not permitted', str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', unlink)
    with pytest.raises(StorageError, match='not permitted'):
        await store.delete_tree('a/v1')
    assert (tmp_path / 'a/v1/sub1/f3.txt').exists()

    # It can be sent again
    monkeypatch.setattr(os, 'unlink', real)
    await store.delete_tree('a/v1')
    assert not (tmp_path / 'a/v1').exists()


def _windows_refusal(winerror, path):
    """The error Windows gives a removal it refuses for now (``WinError``), on any platform."""
    refusal = PermissionError(13, 'Access is denied', str(path)) if winerror != 145 else OSError(41, 'not empty')
    refusal.winerror = winerror
    return refusal


@pytest.mark.asyncio
@pytest.mark.parametrize('winerror', [5, 32])
async def test_a_file_refused_for_a_moment_on_windows_is_removed_on_a_later_try(store, tmp_path, winerror, monkeypatch):
    """Another delete's pending removal (5) or a scanner's hold (32) of one file passes: the delete removes it."""
    monkeypatch.setattr(filesystem, '_DELETE_RETRY_SECONDS', 0.001)
    await _tree(store)
    real, refused = os.unlink, []

    def unlink(path, *args, **kwargs):
        if str(path).endswith('f3.txt') and len(refused) < 3:
            refused.append(path)
            raise _windows_refusal(winerror, path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', unlink)
    assert await store.delete_tree('a/v1') == 6
    assert len(refused) == 3 and not (tmp_path / 'a/v1').exists()
    assert (tmp_path / 'a/v10/other.txt').exists()


@pytest.mark.asyncio
async def test_a_folder_refused_while_its_files_are_pending_on_windows_is_removed_on_a_later_try(
    store, tmp_path, monkeypatch
):
    """A folder whose files another delete has pending is not empty (145) for a moment: the delete removes it."""
    monkeypatch.setattr(filesystem, '_DELETE_RETRY_SECONDS', 0.001)
    await _tree(store)
    real, refused = os.rmdir, []

    def rmdir(path, *args, **kwargs):
        if str(path).endswith('sub0') and not refused:
            refused.append(path)
            raise _windows_refusal(145, path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, 'rmdir', rmdir)
    await store.delete_tree('a/v1')
    assert refused and not (tmp_path / 'a/v1').exists()


@pytest.mark.asyncio
async def test_a_file_windows_keeps_refusing_still_fails_the_delete(store, tmp_path, monkeypatch):
    """A refusal that does not pass within the tries fails the delete as before, and the file stays."""
    monkeypatch.setattr(filesystem, '_DELETE_RETRY_SECONDS', 0.001)
    await _tree(store)
    real, refused = os.unlink, []

    def unlink(path, *args, **kwargs):
        if str(path).endswith('f3.txt'):
            refused.append(path)
            raise _windows_refusal(5, path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', unlink)
    with pytest.raises(StorageError, match='Access is denied'):
        await store.delete_tree('a/v1')
    assert len(refused) == 1 + filesystem._DELETE_RETRIES
    assert (tmp_path / 'a/v1/sub1/f3.txt').exists()


@pytest.mark.asyncio
async def test_a_delete_alone_answers_the_number_of_files(store):
    await _tree(store)
    assert await store.delete_tree('a/v1') == 6


@pytest.mark.asyncio
async def test_deleting_what_is_not_there_is_no_error(store):
    assert await store.delete_tree('a/v1') == 0


@pytest.mark.asyncio
async def test_two_deletes_of_one_version_both_answer_deleted_and_the_history_has_one_line(store, monkeypatch):
    """Through the registry: the second delete is inside the removal of the files when the first one is."""
    backend = FileDeploymentBackend(store)
    pipe = {'schema': 2, 'project_id': 'p', 'name': 'P', 'components': []}
    pipe['components'].append({'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}})
    entry = await backend.publish('org-1', 'acme.p', pipe, ACTOR)
    folder = artifact_content_dir(entry['artifactPath'])
    names = [f'f{number}.txt' for number in range(20)]
    for name in names:
        await store.write_file(f'{folder}/{name}', 'x')

    # Both removals meet at their first file
    meeting, real, seen = threading.Barrier(2, timeout=10), os.unlink, threading.local()
    met = []

    def unlink(path, *args, **kwargs):
        if not getattr(seen, 'met', False) and os.path.basename(str(path)) in names:
            seen.met = True
            met.append(meeting.wait())
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', unlink)
    results = await asyncio.gather(
        *(backend.delete_version('org-1', 'acme.p', 1, ACTOR) for _ in range(2)), return_exceptions=True
    )

    assert [result.get('deleted') for result in results if isinstance(result, dict)] == [True, True], results
    assert len(met) == 2 and await store.list_files(f'{folder}/') == []
    rows = (await backend.history('org-1', 'acme.p'))['rows']
    assert [row['action'] for row in rows].count('delete') == 1
