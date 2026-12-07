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
The real ``rrext_store`` handler over stdin/stdout, for a client test in another language.

Not a test module (pytest collects ``test_*`` only) and not a server: no port,
no engine, no task. It builds one ``StoreCommands`` connection signed in as an
ordinary user, whose store calls reach a REAL ``FileStore`` over a real memory
or filesystem backend, and answers one JSON request per stdin line with one
JSON packet per stdout line, built as a connection builds it (the error packet
by ``DAPBase.build_exception``, so a coded refusal carries its ``code``).

Bytes cross as ``{"$b64": "<base64>"}`` both ways (a write's ``data``, the
``arguments.data`` of ``fs_read`` and ``fs_read_many``).

Usage:  engine.exe rrext_store_bridge.py memory
        engine.exe rrext_store_bridge.py filesystem <root>
Each stdin line: ``{"id": n, "arguments": {"subcommand": ..., ...}}``.
Each answer is one stdout line, :data:`PREFIX` then ``{"id": n, "packet": {...}}``;
the first is :data:`PREFIX` then ``{"ready": true}``. The engine's own log lines
share stdout, so a reader takes only the lines that start with the prefix.
"""

import asyncio
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

# The worktree's own sources first: this file sits at packages/ai/tests/ai/modules/task/commands/
_REPO = Path(__file__).resolve().parents[7]
sys.path[:0] = [str(_REPO / 'packages' / 'ai' / 'src'), str(_REPO / 'packages' / 'client-python' / 'src')]

from ai.account.models import RequestContext  # noqa: E402
from ai.account.store import Store  # noqa: E402
from ai.account.store_providers.filesystem import FilesystemStore  # noqa: E402
from ai.account.store_providers.memory import MemoryStore  # noqa: E402
from ai.modules.task.commands.cmd_store import StoreCommands  # noqa: E402
from rocketride.core import DAPBase  # noqa: E402

#: What every protocol line starts with: the engine logs to the same stdout
PREFIX = '@rrext-store-bridge '


def _decode(value):
    """A JSON value with every ``{"$b64": ...}`` turned back into bytes."""
    if isinstance(value, dict):
        if set(value) == {'$b64'}:
            return base64.b64decode(value['$b64'])
        return {key: _decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item) for item in value]
    return value


def _encode(value):
    """A packet with every bytes value turned into ``{"$b64": ...}``."""
    if isinstance(value, (bytes, bytearray)):
        return {'$b64': base64.b64encode(bytes(value)).decode('ascii')}
    if isinstance(value, dict):
        return {key: _encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(item) for item in value]
    return value


def _connection(store: Store) -> StoreCommands:
    """One connection signed in as an ordinary member of team-1, its store calls on the real FileStore."""
    account = SimpleNamespace(
        userId='user-1',
        auth='ak_x',
        userToken='tk',
        devTeam='team-1',
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': [],
            'teams': [{'id': 'team-1', 'name': 'Development', 'permissions': ['task.store']}],
        },
        sysPermissions=[],
    )
    conn = StoreCommands.__new__(StoreCommands)
    StoreCommands.__init__(conn, 1, None, None)
    conn._account_info = account
    conn._authenticated = True
    conn._session_epoch = 0
    conn.debug_message = lambda message: None
    conn.build_response = lambda request, body=None: {'success': True, 'body': body}
    conn.build_error = lambda request, message: {'success': False, 'message': message}
    context = RequestContext(account_info=account, conn_id='conn-1', source='local')
    conn._get_file_store = lambda: store._file_store(context)
    return conn


async def _serve(conn: StoreCommands) -> None:
    """Answer each stdin line in turn until stdin closes."""
    packer = SimpleNamespace(_next_seq=lambda: 0)
    print(PREFIX + json.dumps({'ready': True}), flush=True)
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        request = {'seq': message['id'], 'command': 'rrext_store', 'arguments': _decode(message['arguments'])}
        try:
            packet = await conn.on_rrext_store(request)
        except Exception as e:
            packet = DAPBase.build_exception(packer, request, e)
        print(PREFIX + json.dumps({'id': message['id'], 'packet': _encode(packet)}), flush=True)


def main() -> None:
    """Build the backend named on the command line and serve it."""
    if sys.argv[1] == 'memory':
        backend = MemoryStore()
    else:
        backend = FilesystemStore(f'filesystem://{sys.argv[2]}')
    asyncio.run(_serve(_connection(Store(backend))))


if __name__ == '__main__':
    main()
