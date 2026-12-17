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

import importlib
import os
import re
from pathlib import Path
from typing import Any, Dict, List

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_tasks = importlib.import_module('rocketride.cli.commands.tasks')


class _FakeClient:
    """A connected client whose ``send_files`` answers every file complete; records the paths sent."""

    def __init__(self):
        self.connected = False
        self.sent: List[str] = []

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def send_files(self, files, token, max_concurrent=5) -> List[Dict[str, Any]]:
        self.sent.extend(files)
        return [{'action': 'complete', 'filepath': f, 'file_size': os.path.getsize(f)} for f in files]

    async def terminate(self, token) -> None:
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
