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
``rocketride upload`` against a fake client: no server (the TS twin is
``cli-upload.test.ts``).

An argument that names no file is an error naming it, before anything is
sent. A folder argument leaves out hidden files and folders (names starting
with '.') and says on stderr how many it left out; a hidden file named on
the command line is uploaded.
"""

import errno
import importlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_tasks = importlib.import_module('rocketride.cli.commands.tasks')


class _FakeClient:
    """A connected client whose ``send_files`` answers every file complete; records the paths sent."""

    def __init__(self, *, converged: str = 'started', release_response: Dict[str, Any] | None = None):
        self.connected = False
        self.sent: List[str] = []
        self.used: List[Dict[str, Any]] = []
        self.terminated: List[str] = []
        self.released: List[Dict[str, Any]] = []
        self.converged = converged
        self.release_response = release_response

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def use(self, **kwargs) -> Dict[str, Any]:
        self.used.append(kwargs)
        return {'token': '=control/test-upload', 'converged': self.converged}

    async def send_files(self, files, token, max_concurrent=5) -> List[Dict[str, Any]]:
        self.sent.extend(files)
        return [{'action': 'complete', 'filepath': f, 'file_size': os.path.getsize(f)} for f in files]

    def build_request(self, command: str, *, token: str = None, arguments: Dict[str, Any] = None) -> Dict[str, Any]:
        return {'command': command, 'token': token, 'arguments': arguments or {}}

    async def request(self, message: Dict[str, Any]) -> Dict[str, Any]:
        self.released.append(message)
        if self.release_response is not None:
            return self.release_response
        return {'success': True, 'body': {'terminated': False}}

    async def terminate(self, token) -> None:
        self.terminated.append(token)
        return None


async def _upload(monkeypatch, client: _FakeClient, *argv: str) -> Dict[str, Any]:
    """Run ``rocketride upload <argv> --token task-1``; returns the exit code and whether it connected."""
    connected = []

    async def fake_connect_client(uri, apikey='', on_event=None):
        connected.append(True)
        cli_common._active_clients.append(client)
        await client.connect()
        return client

    monkeypatch.setattr(cli_tasks, 'connect_client', fake_connect_client)
    parser = cli_main.setup_parser()
    args = parser.parse_args(['upload', *argv, '--token', 'task-1', '--uri', 'http://engine.test'])
    code = await cli_main._dispatch(args)
    return {'code': code, 'connected': bool(connected)}


def _write(root: Path, relative: str) -> Path:
    """Write a small file at ``relative`` under ``root``, making its folders."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(relative)
    return path


async def test_a_named_file_that_does_not_exist_is_refused_before_anything_is_sent(monkeypatch, tmp_path, capsys):
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(_write(tmp_path, 'a.txt')), str(tmp_path / 'missing.txt'))
    assert run['code'] != 0
    assert 'missing.txt' in capsys.readouterr().err
    assert (run['connected'], client.sent) == (False, [])


async def test_a_pattern_nothing_matches_is_refused_naming_it(monkeypatch, tmp_path, capsys):
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(_write(tmp_path, 'a.txt')), str(tmp_path / 'none-*.txt'))
    assert run['code'] != 0
    assert 'none-*.txt' in capsys.readouterr().err
    assert client.sent == []


async def test_a_folder_walk_says_on_stderr_how_many_hidden_entries_it_left_out(monkeypatch, tmp_path, capsys):
    for relative in ('visible.txt', '.hidden', '.git/config', 'sub/x.txt', 'sub/.env'):
        _write(tmp_path, relative)
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(tmp_path))
    assert run['code'] == 0
    assert sorted(os.path.relpath(f, tmp_path) for f in client.sent) == [os.path.join('sub', 'x.txt'), 'visible.txt']
    assert re.search(r'\b3 hidden', capsys.readouterr().err)


async def test_a_folder_that_cannot_be_read_is_left_out_and_counted(monkeypatch, tmp_path, capsys):
    """A subfolder the walk cannot open (a root-owned ``lost+found``) is skipped and counted; the rest is uploaded."""
    for relative in ('visible.txt', 'lost+found/x.txt', 'sub/y.txt'):
        _write(tmp_path, relative)
    locked = str(tmp_path / 'lost+found')
    real_scandir = os.scandir

    def scandir(path):
        # The permission error a folder owned by another user raises, without depending on real permissions
        if os.fspath(path) == locked:
            raise PermissionError(13, 'Permission denied', locked)
        return real_scandir(path)

    monkeypatch.setattr(os, 'scandir', scandir)
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(tmp_path))
    assert run['code'] == 0
    assert sorted(os.path.relpath(f, tmp_path) for f in client.sent) == [os.path.join('sub', 'y.txt'), 'visible.txt']
    assert re.search(r'\b1 folder\(s\) could not be read', capsys.readouterr().err)


async def test_a_hidden_file_named_on_the_command_line_is_uploaded(monkeypatch, tmp_path, capsys):
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(_write(tmp_path, '.hidden')))
    assert run['code'] == 0
    assert [os.path.basename(f) for f in client.sent] == ['.hidden']
    assert 'hidden' not in capsys.readouterr().err


# =============================================================================
# --json=FILE never names a file the upload reads
# =============================================================================


@pytest.mark.parametrize('argument', ['data', os.path.join('data', '*.txt')], ids=['folder', 'pattern'])
async def test_a_json_file_a_folder_or_pattern_comes_to_is_refused(monkeypatch, tmp_path, capsys, argument):
    """
    ``upload data/ --json=data/a.txt`` (and a quoted ``data/*.txt``) is refused before anything is sent.

    Failed first: only the folder or the pattern was compared with the JSON
    file, so the upload ran (``client.sent`` held both files) and the result
    replaced ``data/a.txt``.
    """
    target = _write(tmp_path, 'data/a.txt')
    _write(tmp_path, 'data/b.txt')
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(tmp_path / argument), f'--json={target}')
    assert run['code'] != 0
    assert (run['connected'], client.sent) == (False, [])
    assert target.read_text() == 'data/a.txt'
    assert 'names a file this command reads' in capsys.readouterr().err


async def test_a_json_file_beside_an_uploaded_folder_takes_the_result(monkeypatch, tmp_path, capsys):
    """A JSON file that is none of the files found stays allowed, and the files found once are the files sent."""
    for relative in ('data/a.txt', 'data/b.txt'):
        _write(tmp_path, relative)
    report = tmp_path / 'report.json'
    report.write_text('old report')
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(tmp_path / 'data'), f'--json={report}')
    assert run['code'] == 0
    assert sorted(os.path.basename(f) for f in client.sent) == ['a.txt', 'b.txt']
    assert json.loads(report.read_text(encoding='utf-8'))['uploaded'] == 2


# =============================================================================
# An entry the system cannot stat costs the upload nothing else
# =============================================================================


class _LoopEntry:
    """A folder entry whose every question about a file fails as a link that leads back to itself does."""

    def __init__(self, folder: Path):
        self.name = 'loop'
        self.path = str(folder / 'loop')

    def is_dir(self, follow_symlinks: bool = True) -> bool:
        return False

    def is_file(self, follow_symlinks: bool = True) -> bool:
        raise OSError(errno.ELOOP, 'Too many levels of symbolic links', self.path)


class _Listing:
    """What ``os.scandir`` answers: a context manager over the entries."""

    def __init__(self, entries):
        self.entries = entries

    def __enter__(self):
        return iter(self.entries)

    def __exit__(self, *exc_info) -> bool:
        return False


async def test_an_entry_that_cannot_be_stat_is_left_out_and_the_rest_is_uploaded(monkeypatch, tmp_path, capsys):
    """
    A folder holding ``good.txt`` and a self-referencing link uploads ``good.txt``.

    Failed first: the OSError (ELOOP) of ``entry.is_file()`` left the walk,
    the command failed, and ``client.sent`` stayed empty.
    """
    _write(tmp_path, 'good.txt')
    real_scandir = os.scandir

    def scandir(path):
        # The listing of the folder, plus an entry whose stat fails with ELOOP (no link privilege needed)
        with real_scandir(path) as listing:
            entries = list(listing)
        return _Listing([_LoopEntry(tmp_path), *entries] if os.fspath(path) == str(tmp_path) else entries)

    monkeypatch.setattr(os, 'scandir', scandir)
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(tmp_path))
    assert run['code'] == 0
    assert [os.path.basename(f) for f in client.sent] == ['good.txt']


async def test_a_real_link_to_itself_in_a_folder_is_left_out(monkeypatch, tmp_path, capsys):
    """The same with a real self-referencing link and a real link to a file, where links can be made."""
    _write(tmp_path, 'good.txt')
    try:
        os.symlink('loop', tmp_path / 'loop')
        os.symlink(tmp_path / 'good.txt', tmp_path / 'linked.txt')
    except (OSError, NotImplementedError) as error:
        pytest.skip(f'this system refuses to make a symbolic link: {error}')
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(tmp_path))
    assert run['code'] == 0
    # The link that leads to a file is still uploaded; the one that leads nowhere is not
    assert sorted(os.path.basename(f) for f in client.sent) == ['good.txt', 'linked.txt']


async def test_a_named_file_that_cannot_be_stat_is_reported_as_naming_no_file(monkeypatch, tmp_path, capsys):
    """
    A named argument whose stat fails is refused as an argument that names no file, before anything is sent.

    Failed first: the PermissionError left ``find_files``, so the refusal was
    the raw ``[Errno 13]`` text and not the "No files found matching" line.
    """
    good = _write(tmp_path, 'good.txt')
    bad = tmp_path / 'bad.txt'
    real_is_file = Path.is_file

    def is_file(self, *args, **kwargs):
        # The error a path with no permission on the way to it raises, without depending on real permissions
        if self.name == 'bad.txt':
            raise PermissionError(errno.EACCES, 'Permission denied', str(self))
        return real_is_file(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'is_file', is_file)
    client = _FakeClient()
    run = await _upload(monkeypatch, client, str(good), str(bad))
    assert run['code'] != 0
    err = capsys.readouterr().err
    assert 'No files found matching' in err and 'bad.txt' in err
    assert (run['connected'], client.sent) == (False, [])


async def _upload_with_pipeline(
    monkeypatch, client: _FakeClient, pipe_path: Path, *files: str, extra: tuple = ()
) -> int:
    monkeypatch.delenv('ROCKETRIDE_TOKEN', raising=False)
    monkeypatch.delenv('ROCKETRIDE_PIPELINE', raising=False)

    async def fake_connect_client(uri, apikey='', on_event=None):
        cli_common._active_clients.append(client)
        await client.connect()
        return client

    monkeypatch.setattr(cli_tasks, 'connect_client', fake_connect_client)
    parser = cli_main.setup_parser()
    args = parser.parse_args(['upload', *files, '--pipeline', str(pipe_path), '--uri', 'http://engine.test', *extra])
    return await cli_main._dispatch(args)


@pytest.mark.parametrize(
    'pipe_body',
    [
        {'schema': 2, 'project_id': 'my-rag', 'components': []},
        {'pipeline': {'schema': 2, 'project_id': 'my-rag', 'components': []}},
    ],
    ids=['flat', 'wrapped'],
)
async def test_upload_with_pipeline_keeps_project_id_for_connection_choices(monkeypatch, tmp_path, pipe_body):
    pipe_path = tmp_path / 'rag.pipe'
    pipe_path.write_text(json.dumps(pipe_body))
    doc = _write(tmp_path, 'doc.txt')
    client = _FakeClient(converged='started')
    code = await _upload_with_pipeline(monkeypatch, client, pipe_path, str(doc))
    assert code == 0
    assert 'token' not in client.used[0]
    assert client.terminated == []
    assert client.released == [
        {'command': 'rrext_release_task', 'token': '=control/test-upload', 'arguments': {'created': True}}
    ]


async def test_upload_with_pipeline_leaves_existing_control_running(monkeypatch, tmp_path):
    pipe_path = tmp_path / 'rag.pipe'
    pipe_path.write_text(json.dumps({'schema': 2, 'project_id': 'my-rag', 'components': []}))
    doc = _write(tmp_path, 'doc.txt')
    client = _FakeClient(converged='none')
    code = await _upload_with_pipeline(monkeypatch, client, pipe_path, str(doc))
    assert code == 0
    assert 'token' not in client.used[0]
    assert client.terminated == []
    assert client.released == [
        {'command': 'rrext_release_task', 'token': '=control/test-upload', 'arguments': {'created': False}}
    ]


async def test_upload_with_pipeline_warns_when_release_task_returns_success_false(monkeypatch, tmp_path, capsys):
    pipe_path = tmp_path / 'rag.pipe'
    pipe_path.write_text(json.dumps({'schema': 2, 'project_id': 'my-rag', 'components': []}))
    doc = _write(tmp_path, 'doc.txt')
    client = _FakeClient(
        converged='started',
        release_response={'success': False, 'message': 'Unknown command: rrext_release_task'},
    )
    code = await _upload_with_pipeline(monkeypatch, client, pipe_path, str(doc))
    assert code == 0
    captured = capsys.readouterr()
    assert 'Warning: failed to release upload pipeline: Unknown command: rrext_release_task' in captured.err


async def test_upload_with_pipeline_release_warning_survives_json_mode(monkeypatch, tmp_path, capsys):
    """--json keeps stdout for the JSON value; the release warning still reaches stderr."""
    pipe_path = tmp_path / 'rag.pipe'
    pipe_path.write_text(json.dumps({'schema': 2, 'project_id': 'my-rag', 'components': []}))
    doc = _write(tmp_path, 'doc.txt')
    client = _FakeClient(converged='started', release_response={'success': False, 'message': 'permission denied'})
    code = await _upload_with_pipeline(monkeypatch, client, pipe_path, str(doc), extra=('--json',))
    assert code == 0
    captured = capsys.readouterr()
    assert 'Warning: failed to release upload pipeline: permission denied' in captured.err
    assert 'failed to release' not in captured.out


async def test_upload_with_pipeline_without_project_id_mints_upload_token(monkeypatch, tmp_path):
    pipe_path = tmp_path / 'anon.pipe'
    pipe_path.write_text(json.dumps({'schema': 2, 'components': []}))
    doc = _write(tmp_path, 'doc.txt')
    client = _FakeClient(converged='started')
    code = await _upload_with_pipeline(monkeypatch, client, pipe_path, str(doc))
    assert code == 0
    assert client.used[0]['token'].startswith('upload-')
    assert client.terminated == ['=control/test-upload']
    assert client.released == []


async def _upload_raw(monkeypatch, client, *argv: str) -> Dict[str, Any]:
    connected = []

    async def fake_connect_client(uri, apikey='', on_event=None):
        connected.append(True)
        cli_common._active_clients.append(client)
        await client.connect()
        return client

    monkeypatch.setattr(cli_tasks, 'connect_client', fake_connect_client)
    parser = cli_main.setup_parser()
    args = parser.parse_args(['upload', *argv, '--uri', 'http://engine.test'])
    code = await cli_main._dispatch(args)
    return {'code': code, 'connected': bool(connected)}


class _UseFakeClient(_FakeClient):
    def __init__(self):
        super().__init__()
        self.used: List[Any] = []
        self.tokens: List[str] = []

    async def use(self, **kwargs) -> Dict[str, Any]:
        self.used.append(kwargs)
        return {'token': 'started-token'}

    async def send_files(self, files, token, max_concurrent=5) -> List[Dict[str, Any]]:
        self.tokens.append(token)
        return await super().send_files(files, token, max_concurrent=max_concurrent)


async def test_explicit_pipeline_beats_env_token_even_when_missing(monkeypatch, tmp_path):
    monkeypatch.setenv('ROCKETRIDE_TOKEN', 'env-token')
    monkeypatch.delenv('ROCKETRIDE_PIPELINE', raising=False)
    f = _write(tmp_path, 'a.txt')
    client = _UseFakeClient()
    run = await _upload_raw(monkeypatch, client, '--pipeline', str(tmp_path / 'does-not-exist.pipe'), str(f))
    assert run['code'] != 0
    assert client.tokens == []


async def test_explicit_pipeline_starts_pipeline_when_env_token_set(monkeypatch, tmp_path):
    monkeypatch.setenv('ROCKETRIDE_TOKEN', 'env-token')
    monkeypatch.delenv('ROCKETRIDE_PIPELINE', raising=False)
    f = _write(tmp_path, 'a.txt')
    pipe = tmp_path / 'p.pipe'
    pipe.write_text(json.dumps({'components': []}))
    client = _UseFakeClient()
    run = await _upload_raw(monkeypatch, client, '--pipeline', str(pipe), str(f))
    assert run['code'] == 0
    assert len(client.used) == 1
    assert client.tokens == ['started-token']


async def test_explicit_token_beats_env_pipeline(monkeypatch, tmp_path):
    monkeypatch.setenv('ROCKETRIDE_PIPELINE', str(tmp_path / 'does-not-exist.pipe'))
    monkeypatch.delenv('ROCKETRIDE_TOKEN', raising=False)
    f = _write(tmp_path, 'a.txt')
    client = _UseFakeClient()
    run = await _upload_raw(monkeypatch, client, '--token', 'cli-token', str(f))
    assert run['code'] == 0
    assert client.used == []
    assert client.tokens == ['cli-token']


async def test_both_explicit_pipeline_and_token_refused(monkeypatch, tmp_path, capsys):
    f = _write(tmp_path, 'a.txt')
    pipe = tmp_path / 'p.pipe'
    pipe.write_text(json.dumps({'components': []}))
    client = _UseFakeClient()
    run = await _upload_raw(monkeypatch, client, '--pipeline', str(pipe), '--token', 'cli-token', str(f))
    assert run['code'] != 0
    assert run['connected'] is False
    assert 'Cannot specify both --pipeline and --token' in capsys.readouterr().err


async def test_explicit_pipeline_protected_from_json_overwrite_when_token_also_passed(monkeypatch, tmp_path):
    f = _write(tmp_path, 'a.txt')
    original = json.dumps({'components': []})
    pipe = tmp_path / 'p.pipe'
    pipe.write_text(original)
    client = _UseFakeClient()
    run = await _upload_raw(
        monkeypatch, client, '--pipeline', str(pipe), '--token', 'cli-token', f'--json={pipe}', str(f)
    )
    assert run['code'] != 0
    assert run['connected'] is False
    assert pipe.read_text() == original


async def test_env_fallback_prefers_token_over_pipeline_when_neither_flag_passed(monkeypatch, tmp_path):
    pipe = tmp_path / 'p.pipe'
    pipe.write_text(json.dumps({'components': []}))
    monkeypatch.setenv('ROCKETRIDE_TOKEN', 'env-token')
    monkeypatch.setenv('ROCKETRIDE_PIPELINE', str(pipe))
    f = _write(tmp_path, 'a.txt')
    client = _UseFakeClient()
    run = await _upload_raw(monkeypatch, client, str(f))
    assert run['code'] == 0
    assert client.used == []
    assert client.tokens == ['env-token']


async def test_env_fallback_starts_pipeline_when_only_pipeline_env_set(monkeypatch, tmp_path):
    pipe = tmp_path / 'p.pipe'
    pipe.write_text(json.dumps({'components': []}))
    monkeypatch.delenv('ROCKETRIDE_TOKEN', raising=False)
    monkeypatch.setenv('ROCKETRIDE_PIPELINE', str(pipe))
    f = _write(tmp_path, 'a.txt')
    client = _UseFakeClient()
    run = await _upload_raw(monkeypatch, client, str(f))
    assert run['code'] == 0
    assert len(client.used) == 1
    assert client.tokens == ['started-token']


async def test_env_fallback_refused_when_neither_flag_nor_env_set(monkeypatch, tmp_path):
    monkeypatch.delenv('ROCKETRIDE_TOKEN', raising=False)
    monkeypatch.delenv('ROCKETRIDE_PIPELINE', raising=False)
    f = _write(tmp_path, 'a.txt')
    client = _UseFakeClient()
    run = await _upload_raw(monkeypatch, client, str(f))
    assert run['code'] != 0
    assert run['connected'] is False


async def test_start_and_upload_omit_threads_by_default_and_forward_explicit_flag(monkeypatch, tmp_path):
    monkeypatch.delenv('ROCKETRIDE_TOKEN', raising=False)
    monkeypatch.delenv('ROCKETRIDE_PIPELINE', raising=False)
    pipe = tmp_path / 'p.pipe'
    pipe.write_text(json.dumps({'schema': 2, 'project_id': 'my-rag', 'components': []}))
    doc = _write(tmp_path, 'doc.txt')

    client = _FakeClient(converged='started')

    async def fake_connect_client(uri, apikey='', on_event=None):
        cli_common._active_clients.append(client)
        await client.connect()
        return client

    monkeypatch.setattr(cli_tasks, 'connect_client', fake_connect_client)
    parser = cli_main.setup_parser()

    assert (
        await cli_main._dispatch(parser.parse_args(['start', '--pipeline', str(pipe), '--uri', 'http://engine.test']))
        == 0
    )
    assert client.used[-1]['threads'] is None

    assert (
        await cli_main._dispatch(
            parser.parse_args(['upload', str(doc), '--pipeline', str(pipe), '--uri', 'http://engine.test'])
        )
        == 0
    )
    assert client.used[-1]['threads'] is None

    assert (
        await cli_main._dispatch(
            parser.parse_args(['start', '--pipeline', str(pipe), '--threads', '8', '--uri', 'http://engine.test'])
        )
        == 0
    )
    assert client.used[-1]['threads'] == 8

    assert (
        await cli_main._dispatch(
            parser.parse_args(
                ['upload', str(doc), '--pipeline', str(pipe), '--threads', '8', '--uri', 'http://engine.test']
            )
        )
        == 0
    )
    assert client.used[-1]['threads'] == 8
