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
Unit tests for `rocketride store write` and the SDK's ``fs_write_string``.

A store write handle is committed by ``fs_close(handle, 'w')``, and a commit
replaces the store file with whatever the handle received. These tests pin
that a write whose source cannot be read never opens a handle, and that the
CLI sends no commit of its own for a write that fails partway: a write that
is not closed is not saved, because the server discards a write handle still
open when the connection ends, so the store file keeps its previous content.
A fake client records every store call; no server is involved.
"""

import importlib
import json
from typing import Any, Dict, List, Optional

import pytest

from rocketride.mixins.store import StoreMixin

# `rocketride.cli.main` must be imported as a module: the `rocketride.cli`
# package re-exports the `main()` function under the same name.
cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
# store binds connect_client into its own namespace at import time, so the
# patch must land there, not on utils.common.
cli_store = importlib.import_module('rocketride.cli.commands.store')


class FakeStoreClient:
    """Records every handle call the store commands make; can fail a write/read/close on request."""

    def __init__(
        self,
        write_error: Optional[Exception] = None,
        read_chunks: Optional[List[bytes]] = None,
        read_error: Optional[Exception] = None,
        read_error_after: int = 0,
        close_error: Optional[Exception] = None,
    ):
        """
        Initialize the fake client.

        Args:
            write_error: Raised by every fs_write call when set.
            read_chunks: Ordered byte chunks returned by sequential fs_read calls.
            read_error: Raised by fs_read once read_error_after chunks have been served.
            read_error_after: Number of successful fs_read calls before raising read_error.
            close_error: Raised by fs_close when set.
        """
        self.write_error = write_error
        self.read_chunks = list(read_chunks) if read_chunks is not None else []
        self.read_error = read_error
        self.read_error_after = read_error_after
        self.close_error = close_error
        self._read_index = 0
        self.calls: List[tuple] = []
        self.written: Dict[str, bytes] = {}
        self.connected = False

    def is_connected(self) -> bool:
        """Report the fake connection state."""
        return self.connected

    async def connect(self) -> None:
        """Simulate connecting."""
        self.connected = True

    async def disconnect(self) -> None:
        """Simulate disconnecting."""
        self.connected = False

    async def fs_open(self, path: str, mode: str = 'r') -> Dict[str, Any]:
        """Record the open and hand back a handle."""
        self.calls.append(('fs_open', path, mode))
        if mode == 'w':
            self.written['h1'] = b''
        return {'handle': 'h1'}

    async def fs_read(self, handle: str, offset: int = 0, length: int = 4_194_304) -> bytes:
        """Return the next configured byte chunk, or empty bytes at EOF."""
        self.calls.append(('fs_read', handle, offset))
        if self.read_error is not None and self._read_index >= self.read_error_after:
            raise self.read_error
        if self._read_index >= len(self.read_chunks):
            return b''
        chunk = self.read_chunks[self._read_index]
        self._read_index += 1
        return chunk

    async def fs_read_string(self, path: str, encoding: str = 'utf-8') -> str:
        """Record buffered fs_read_string calls."""
        self.calls.append(('fs_read_string', path))
        return b''.join(self.read_chunks).decode(encoding)

    async def fs_write(self, handle: str, data: bytes) -> int:
        """Record the write, or raise the configured error."""
        self.calls.append(('fs_write', handle, bytes(data)))
        if self.write_error is not None:
            raise self.write_error
        self.written[handle] += bytes(data)
        return len(data)

    async def fs_close(self, handle: str, mode: str = 'r') -> None:
        """Record the close (mode 'w' is the commit)."""
        self.calls.append(('fs_close', handle, mode))
        if self.close_error is not None:
            raise self.close_error


async def run_store(monkeypatch, fake: FakeStoreClient, argv: List[str]) -> int:
    """Run `rocketride store ...` through the CLI's parse + dispatch path with a fake client."""

    async def fake_connect_client(uri, apikey='', on_event=None):
        # Register for the runner's disconnect_all cleanup, as the real one does
        cli_common._active_clients.append(fake)
        await fake.connect()
        return fake

    monkeypatch.setattr(cli_store, 'connect_client', fake_connect_client)
    args = cli_main.setup_parser().parse_args(['store', *argv])
    return await cli_main._dispatch(args)


def commits(fake: FakeStoreClient) -> List[tuple]:
    """The write-mode closes the fake received: each one commits the handle."""
    return [call for call in fake.calls if call[0] == 'fs_close' and call[2] == 'w']


class TestStoreWriteFile:
    async def test_an_unreadable_local_file_opens_no_store_handle(self, monkeypatch, capsys, tmp_path):
        fake = FakeStoreClient()

        code = await run_store(monkeypatch, fake, ['write', 'docs/keep.txt', '--file', str(tmp_path / 'missing.bin')])

        assert code != 0
        assert [call for call in fake.calls if call[0] == 'fs_open'] == []
        assert commits(fake) == []
        assert 'missing.bin' in capsys.readouterr().err

    async def test_a_folder_given_as_the_local_file_opens_no_store_handle(self, monkeypatch, capsys, tmp_path):
        fake = FakeStoreClient()

        code = await run_store(monkeypatch, fake, ['write', 'docs/keep.txt', '--file', str(tmp_path)])

        assert code != 0
        assert [call for call in fake.calls if call[0] == 'fs_open'] == []
        assert commits(fake) == []

    async def test_a_write_that_fails_partway_sends_no_commit_of_its_own(self, monkeypatch, capsys, tmp_path):
        # No fs_close(handle, 'w') is sent, so nothing is saved: the server discards the open handle when the connection ends
        local = tmp_path / 'local.bin'
        local.write_bytes(b'new content')
        fake = FakeStoreClient(write_error=ConnectionError('connection closed'))

        code = await run_store(monkeypatch, fake, ['write', 'docs/keep.txt', '--file', str(local)])

        assert code != 0
        assert ('fs_open', 'docs/keep.txt', 'w') in fake.calls
        assert commits(fake) == []

    async def test_a_readable_file_is_uploaded_and_committed_once(self, monkeypatch, capsys, tmp_path):
        local = tmp_path / 'local.bin'
        local.write_bytes(b'x' * 70000)
        fake = FakeStoreClient()

        code = await run_store(monkeypatch, fake, ['write', 'docs/keep.txt', '--file', str(local)])

        assert code == 0
        assert fake.written['h1'] == b'x' * 70000
        assert commits(fake) == [('fs_close', 'h1', 'w')]
        assert 'Written: docs/keep.txt' in capsys.readouterr().out

    async def test_an_empty_local_file_writes_an_empty_store_file(self, monkeypatch, capsys, tmp_path):
        local = tmp_path / 'empty.bin'
        local.write_bytes(b'')
        fake = FakeStoreClient()

        code = await run_store(monkeypatch, fake, ['write', 'docs/keep.txt', '--file', str(local)])

        assert code == 0
        assert fake.written['h1'] == b''
        assert commits(fake) == [('fs_close', 'h1', 'w')]


class TestFsWriteString:
    async def test_text_the_encoding_cannot_carry_opens_no_handle(self):
        fake = FakeStoreClient()

        with pytest.raises(UnicodeEncodeError):
            await StoreMixin.fs_write_string(fake, 'docs/keep.txt', 'café', 'ascii')

        assert fake.calls == []

    async def test_text_is_written_and_committed(self):
        fake = FakeStoreClient()

        await StoreMixin.fs_write_string(fake, 'docs/keep.txt', 'café')

        assert fake.written['h1'] == 'café'.encode('utf-8')
        assert commits(fake) == [('fs_close', 'h1', 'w')]

    async def test_a_long_text_goes_out_in_writes_no_larger_than_a_stream_chunk(self):
        """
        A text over one chunk is written in several bounded writes on the one handle, then committed once.

        Failed first: the whole text went out as one write. One over the transport's message limit is refused
        before it is sent, and the close that followed committed an empty file over the existing one.
        """
        from rocketride.core.constants import CONST_WS_MAX_SIZE, STREAM_CHUNK

        fake = FakeStoreClient()
        # Two whole chunks and a part, with a two-byte character across the first boundary
        text = 'a' * (STREAM_CHUNK - 1) + 'é' + 'b' * (STREAM_CHUNK + 5)

        await StoreMixin.fs_write_string(fake, 'docs/keep.txt', text)

        writes = [call[2] for call in fake.calls if call[0] == 'fs_write']
        assert [len(data) for data in writes] == [STREAM_CHUNK, STREAM_CHUNK, 6]
        # A chunk, with its request around it, is far under what the transport refuses
        assert STREAM_CHUNK * 2 < CONST_WS_MAX_SIZE
        assert fake.written['h1'].decode('utf-8') == text
        assert [call[0] for call in fake.calls] == ['fs_open', 'fs_write', 'fs_write', 'fs_write', 'fs_close']

    async def test_an_empty_text_is_still_one_empty_write(self):
        """An empty text is sent as before the chunking: one empty write, then the commit."""
        fake = FakeStoreClient()

        await StoreMixin.fs_write_string(fake, 'docs/keep.txt', '')

        assert fake.calls == [('fs_open', 'docs/keep.txt', 'w'), ('fs_write', 'h1', b''), ('fs_close', 'h1', 'w')]


class TestStoreType:
    async def test_streams_chunks_and_split_multibyte_utf8_without_fs_read_string(self, monkeypatch, capsys):
        # Split a 2-byte ('é' = c3 a9) and 4-byte ('🚀' = f0 9f 9a 80) sequence across chunk boundaries
        raw = 'hello café 🚀 world'.encode('utf-8')
        split1 = raw.index(b'\xc3') + 1
        split2 = raw.index(b'\xf0') + 2
        chunks = [raw[:split1], raw[split1:split2], raw[split2:]]
        fake = FakeStoreClient(read_chunks=chunks)

        code = await run_store(monkeypatch, fake, ['type', 'docs/big.txt'])

        assert code == 0
        assert capsys.readouterr().out == 'hello café 🚀 world'
        assert [c[0] for c in fake.calls] == ['fs_open', 'fs_read', 'fs_read', 'fs_read', 'fs_read', 'fs_close']
        assert ('fs_open', 'docs/big.txt', 'r') in fake.calls
        assert ('fs_read', 'h1', 0) in fake.calls
        assert ('fs_read', 'h1', len(chunks[0])) in fake.calls
        assert ('fs_read', 'h1', len(chunks[0]) + len(chunks[1])) in fake.calls
        assert ('fs_read', 'h1', len(raw)) in fake.calls
        assert ('fs_close', 'h1', 'r') in fake.calls

    async def test_streams_empty_file(self, monkeypatch, capsys):
        fake = FakeStoreClient(read_chunks=[])

        code = await run_store(monkeypatch, fake, ['type', 'docs/empty.txt'])

        assert code == 0
        assert capsys.readouterr().out == ''
        assert fake.calls == [('fs_open', 'docs/empty.txt', 'r'), ('fs_read', 'h1', 0), ('fs_close', 'h1', 'r')]

    async def test_closes_handle_on_read_error_without_masking_original_error(self, monkeypatch, capsys):
        fake = FakeStoreClient(
            read_chunks=[b'part1'],
            read_error=RuntimeError('stream read failed'),
            read_error_after=1,
            close_error=ConnectionError('close after drop'),
        )

        code = await run_store(monkeypatch, fake, ['type', 'docs/broken.txt'])

        assert code != 0
        captured = capsys.readouterr()
        assert captured.out == 'part1'
        assert 'stream read failed' in captured.err
        assert ('fs_close', 'h1', 'r') in fake.calls

    async def test_json_mode_still_emits_structured_content(self, monkeypatch, capsys):
        fake = FakeStoreClient(read_chunks=[b'hello ', b'json'])

        code = await run_store(monkeypatch, fake, ['type', 'docs/small.txt', '--json=-'])

        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload == {'path': 'docs/small.txt', 'content': 'hello json'}
        assert fake.calls == [('fs_read_string', 'docs/small.txt')]
