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
File-store commands: ``store dir/type/write/rm/mkdir/stat``.

Thin wrappers over the client's ``fs_*`` methods with DOS-dir-style
listing output. Kept in exact parity with the TypeScript CLI's
``src/cli/commands/store.ts``.
"""

import asyncio
import codecs
import sys
from datetime import datetime, timezone

from ..utils.common import connect_client, run_cli_command
from ..utils.formatters import format_when
from ..utils.output import Output

#: Bytes read from the local file and sent per ``fs_write``.
_UPLOAD_CHUNK = 65536


async def _upload_file(client, path: str, local_file: str) -> None:
    """
    Upload a local file to a store path through the write-handle API.

    The store file is replaced only when the handle is committed
    (``fs_close(handle, 'w')``), and a commit replaces it with whatever the
    handle received. So the local file is opened, and its first chunk read,
    before any handle exists: a path that is missing, a folder, or
    unreadable fails here with the store file untouched. A failure after the
    open (a read error, a lost connection) sends no commit from here, and a
    write that is not closed is not saved: the server discards a write
    handle still open when the client's connection ends, so the store file
    keeps its previous content (a new file is not created).

    Args:
        client: The connected client.
        path: The store path to write.
        local_file: The local file to upload.

    Raises:
        OSError: The local file cannot be opened or read.
        Exception: A store call failed; no commit was sent, and the server
            discards the open handle when the connection ends, so the store
            file keeps its previous content.
    """
    with open(local_file, 'rb') as f:
        # Read before opening the handle: a folder opens on some systems and fails only on read
        chunk = f.read(_UPLOAD_CHUNK)

        # The source is readable: open the store handle and stream the file through it
        handle = (await client.fs_open(path, 'w'))['handle']
        while chunk:
            await client.fs_write(handle, chunk)
            chunk = f.read(_UPLOAD_CHUNK)

    # Every byte was sent: commit, which replaces the store file
    await client.fs_close(handle, 'w')


async def _stream_file_to_stdout(client, path: str) -> None:
    """
    Stream a store file's UTF-8 text to stdout without buffering the whole file.

    Reads sequential chunks through the read-handle API and decodes with an
    incremental UTF-8 decoder so multi-byte sequences split across chunk
    boundaries decode cleanly.
    """
    handle = (await client.fs_open(path, 'r'))['handle']
    decoder = codecs.getincrementaldecoder('utf-8')()
    offset = 0
    failed = False
    try:
        while True:
            chunk = await client.fs_read(handle, offset)
            if not chunk:
                break
            offset += len(chunk)
            text = decoder.decode(chunk, final=False)
            if text:
                await asyncio.to_thread(sys.stdout.write, text)
        tail = decoder.decode(b'', final=True)
        if tail:
            await asyncio.to_thread(sys.stdout.write, tail)
    except BaseException:
        failed = True
        raise
    finally:
        try:
            await client.fs_close(handle, 'r')
        except Exception:
            if not failed:
                raise


async def run_store(args) -> int:
    """
    Execute one ``store`` subcommand.

    Args:
        args: Parsed argparse namespace (store_subcommand, path, ...).

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        client = await connect_client(args.uri, args.apikey)
        subcommand = args.store_subcommand

        if subcommand == 'dir':
            # step: list a directory in DOS dir style
            path = getattr(args, 'path', '') or ''
            result = await client.fs_list_dir(path)
            entries = result.get('entries', [])
            if not entries:
                stat = await client.fs_stat(path) if path else {'exists': True, 'type': 'dir'}
                if stat.get('exists') and stat.get('type') == 'dir':
                    out.line(f'    {0:>8,} File(s)  {0:>14,} bytes')
                    out.line(f'    {0:>8,} Dir(s)')
                else:
                    out.line('File Not Found')
                out.result({'path': path, 'entries': []})
                return 0
            total_size = 0
            file_count = 0
            dir_count = 0
            for entry in entries:
                modified = entry.get('modified')
                if modified:
                    dt = datetime.fromtimestamp(modified, tz=timezone.utc)
                    date_str = dt.strftime('%m/%d/%Y  %I:%M %p')
                else:
                    date_str = '                   '
                if entry.get('type') == 'dir':
                    out.line(f'{date_str}    <DIR>          {entry["name"]}')
                    dir_count += 1
                else:
                    size = entry.get('size', 0) or 0
                    total_size += size
                    out.line(f'{date_str}    {size:>14,} {entry["name"]}')
                    file_count += 1
            out.line(f'    {file_count:>8,} File(s)  {total_size:>14,} bytes')
            out.line(f'    {dir_count:>8,} Dir(s)')
            out.result({'path': path, 'entries': entries})
            return 0

        if subcommand == 'type':
            # step: stream the file's text to stdout (raw, no decoration)
            if out.json_requested:
                text = await client.fs_read_string(args.path)
                out.result({'path': args.path, 'content': text})
            else:
                await _stream_file_to_stdout(client, args.path)
            return 0

        if subcommand == 'write':
            # step: upload a local file through the handle API, or write inline text
            if getattr(args, 'file', None):
                await _upload_file(client, args.path, args.file)
            elif getattr(args, 'content', None) is not None:
                await client.fs_write_string(args.path, args.content)
            else:
                return out.fail('Either --file or --content is required')
            out.line(f'Written: {args.path}')
            out.result({'path': args.path, 'written': True})
            return 0

        if subcommand == 'rm':
            await client.fs_delete(args.path)
            out.line(f'Deleted: {args.path}')
            out.result({'path': args.path, 'deleted': True})
            return 0

        if subcommand == 'mkdir':
            await client.fs_mkdir(args.path)
            out.line(f'Created: {args.path}/')
            out.result({'path': args.path, 'created': True})
            return 0

        if subcommand == 'stat':
            result = await client.fs_stat(args.path)
            if not result.get('exists'):
                out.line(f'{args.path}: not found')
            else:
                details = []
                if result.get('size') is not None:
                    details.append(f'size: {result["size"]:,}')
                if result.get('modified'):
                    details.append(f'modified: {format_when(result["modified"])}')
                suffix = f' ({", ".join(details)})' if details else ''
                out.line(f'{args.path}: {result.get("type")}{suffix}')
            out.result({'path': args.path, **result})
            return 0

        return out.fail(f'Unknown store subcommand: {subcommand}')

    # Store paths are remote; the one local input is the file `store write --file` uploads
    return await run_cli_command(args, action, inputs=[getattr(args, 'file', None)])
