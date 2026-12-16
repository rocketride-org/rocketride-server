# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Sealed records through the run log's own writer and readers: stamped, escaped, served masked, replayed whole.

Every record the writer stores is stamped ``"seal": 1`` (the keyframe and a status delta included) and has its
strings escaped unless the event path already sealed it. A client read through the reader views serves each token as
``***`` with no key, on both of ``rrext_log``'s paths, and a record written before sealing existed exactly as stored.
The connection's backstop masks a well-formed token and leaves text that merely holds the private-use characters
alone. Replay (``read_unsealed``) opens each token under the org's key, and says so once when a key is gone; no
command reaches it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

import ai.modules.task.run_log as run_log
from ai.credentials.credentials_file import FileKeyringBackend
from ai.credentials.keyring import RUN_LOG_KEY_TYPE, keyring_backend, set_keyring_backend
from ai.modules.task import run_log_seal as seal
from ai.modules.task.run_log_view import VIEW_FULL, reader_view, reader_view_segment

from .test_run_log import (
    CLIENT,
    KIND,
    OWNER,
    PROJECT,
    SOURCE,
    STORE_PREFIX,
    istore,  # noqa: F401 - the fixture
    make_file_store,
    make_stamp,
    open_writer,
    read_stream_lines,
    spool_root,  # noqa: F401 - the fixture
)

ORG = 'org-1'
SECRET = 'sk-placeholder-0123456789abcdef'  # gitleaks:allow (a fixture)


@pytest.fixture
def file_keyring(tmp_path: Path):
    """The OSS file keyring, registered for the test, and the key cache emptied around it."""
    ring = FileKeyringBackend(str(tmp_path / 'credentials.json'))
    before = keyring_backend()
    set_keyring_backend(ring)
    seal.KEYS.forget()
    yield ring
    seal.KEYS.forget()
    set_keyring_backend(before)


def _sealed_event(writer, org_id: str, text: str, stamp) -> dict:
    """An event as the event path would hand the writer: its value sealed under the org's key, stamped."""
    generation, key = seal.KEYS.for_sealing(org_id)
    aad = seal.associated_data(org_id, writer.seal_scope[1])
    event = {'type': 'event', 'event': 'apaevt_sse', 'body': {'data': {'message': text}}}
    stamp(event)
    _client, stored = seal.seal_copies(event, [SECRET], lambda span: seal.seal_token(generation, key, aad, span))
    stored['seal'] = 1
    return stored


async def _stored_segment(store) -> bytes:
    """The one segment the run's end uploaded, as the store holds it."""
    listing = await store.list_files(f'{STORE_PREFIX}.logs/{PROJECT}')
    [path] = [
        path for path in (listing or []) if f'{SOURCE}.{KIND}.' in path.rsplit('/', 1)[-1] and path.endswith('.jsonl')
    ]
    raw = await store.read_file(path)
    return bytes(raw) if isinstance(raw, (bytes, bytearray)) else str(raw).encode('utf-8')


@pytest.mark.asyncio
async def test_every_record_the_writer_stores_is_stamped_and_an_unsealed_ones_strings_escaped(istore, spool_root):  # noqa: F811
    writer = await open_writer(istore, spool_root)
    stamp, _floor, _ = make_stamp(1000)
    event = {'type': 'event', 'event': 'output', 'body': {'output': 'node wrote  and '}}
    stamp(event)
    writer.append(event)
    await writer.end_run('ok', '')
    # The run's end seals and uploads the segment: what is stored is read from the store
    raw = await read_stream_lines(istore, spool_root, decode=False, keep_keyframes=True)
    assert raw and all(line.get('seal') == 1 for line in raw), raw
    stored = [line for line in raw if line.get('event') == 'output'][0]
    assert stored['body']['output'] == 'node wrote  and '
    # Read back through the reader view: exactly what the node wrote
    assert reader_view(stored, CLIENT, view=VIEW_FULL)['body']['output'] == 'node wrote  and '


@pytest.mark.asyncio
async def test_a_sealed_record_is_served_masked_on_both_read_paths_with_no_key(istore, spool_root, file_keyring):  # noqa: F811
    writer = await open_writer(istore, spool_root)
    stamp, _floor, _ = make_stamp(2000)
    writer.append(_sealed_event(writer, ORG, f'the key is {SECRET}', stamp))
    await writer.end_run('ok', '')
    seal.KEYS.forget()
    set_keyring_backend(None)  # a client read needs no key at all

    [record] = [line for line in await read_stream_lines(istore, spool_root) if line.get('event') == 'apaevt_sse']
    assert SECRET not in json.dumps(record)
    assert reader_view(record, CLIENT, view=VIEW_FULL)['body']['data']['message'] == 'the key is ***'

    data = await _stored_segment(istore)
    served = reader_view_segment(data, 0, len(data), CLIENT, view=VIEW_FULL)
    assert SECRET not in served and seal.TOKEN_START not in served and '\\ue000' not in served
    sse = [json.loads(line) for line in served.splitlines() if '"apaevt_sse"' in line]
    assert sse and sse[0]['body']['data']['message'] == 'the key is ***'


def test_a_record_written_before_sealing_is_served_exactly_as_stored():
    old = {'event': 'apaevt_sse', 'body': {'data': {'message': f'written before: {SECRET}'}}}
    assert reader_view(old, CLIENT, view=VIEW_FULL) is old
    line = json.dumps(old) + '\n'
    assert reader_view_segment(line.encode('utf-8'), 0, len(line), CLIENT, view=VIEW_FULL) == line


def test_the_backstop_masks_a_token_and_leaves_text_holding_the_characters_alone():
    token = seal.seal_token(1, os.urandom(32), b'aad', SECRET)
    plain = {'body': {'a': 'xyz', 'n': 1, 'list': ['rr2.zz']}, 'data': b'\xee\x80\x80'}
    assert seal.backstop(plain) is plain
    masked = seal.backstop({'body': {'a': f'see {token} here', 'keep': 'kept'}})
    assert masked == {'body': {'a': 'see *** here', 'keep': 'kept'}}


@pytest.mark.asyncio
async def test_replay_opens_every_value_and_says_once_when_a_key_is_gone(istore, spool_root, file_keyring):  # noqa: F811
    writer = await open_writer(istore, spool_root)
    stamp, _floor, _ = make_stamp(3000)
    writer.append(_sealed_event(writer, ORG, f'first {SECRET}', stamp))
    await writer.end_run('ok', '')
    reader = run_log.RunLogReader(make_file_store(istore), OWNER, PROJECT, SOURCE, KIND, spool_root=spool_root)

    page = await reader.read_unsealed(ORG)
    [sse] = [event for event in page['events'] if event.get('event') == 'apaevt_sse']
    assert sse['body']['data']['message'] == f'first {SECRET}' and 'unopened' not in page

    # The org's key row is deleted: replay reads the mask, says so once, and never fails
    [row] = file_keyring.list(org_id=ORG, scope_kind='org', scope_id=ORG, provider=RUN_LOG_KEY_TYPE)
    file_keyring.delete(row.id, org_id=ORG)
    seal.KEYS.forget()
    page = await reader.read_unsealed(ORG)
    [sse] = [event for event in page['events'] if event.get('event') == 'apaevt_sse']
    assert sse['body']['data']['message'] == 'first ***'
    assert page['unopened']['generations'] == [1] and 'no longer exists' in page['unopened']['message']


def test_no_command_reaches_replays_reader():
    """read_unsealed is the server's own: no module of the client-facing commands calls it."""
    commands = Path(__file__).resolve().parents[4] / 'src' / 'ai' / 'modules' / 'task' / 'commands'
    callers = [path.name for path in commands.rglob('*.py') if re.search(r'\bread_unsealed\b', path.read_text('utf-8'))]
    assert callers == []
