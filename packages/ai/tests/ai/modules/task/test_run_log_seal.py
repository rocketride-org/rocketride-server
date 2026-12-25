# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Sealed spans in the run log: the token, the escape, the client's view and the org's run-log keys.

A sealed record keeps each held value as a token a client always reads as ``***`` (no key) and replay opens (the
org's key of the token's generation, bound to the org and the stream). Node data that holds the private-use
characters, or a whole forged token, is stored escaped and reads back exactly as written. The org's keys are
internal keyring rows (the OSS file keyring here): made on the first seal, one per generation, kept when a new one is
made, and opened again after a restart.
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
from pathlib import Path

import pytest

from ai.credentials.credentials_file import FileKeyringBackend
from ai.credentials.keyring import RUN_LOG_KEY_TYPE, keyring_backend, set_keyring_backend
from ai.modules.task import run_log_seal as seal

ORG = 'org-1'
SECRET = 'sk-placeholder-0123456789abcdef'  # gitleaks:allow (a fixture)
FORMS = [SECRET]


def _sealer(key: bytes, aad: bytes, generation: int = 1):
    return lambda text: seal.seal_token(generation, key, aad, text)


def _replay(value, key: bytes, aad: bytes, unopened=None):
    unopened = [] if unopened is None else unopened
    return seal._walk(value, lambda text: seal.open_text(text, lambda m: seal.open_token(m, key, aad), unopened))


# ==== The token and the two copies ============================================


def test_one_scan_makes_the_clients_masked_copy_and_the_stored_sealed_copy_that_replay_opens_exactly():
    key, aad = os.urandom(32), seal.associated_data(ORG, 'stream-a')
    body = {'msg': f'key={SECRET} and {SECRET}{SECRET}', 'n': 3, 'items': [SECRET, 'plain'], 'none': None}
    client, stored = seal.seal_copies(body, FORMS, _sealer(key, aad))
    assert client == {'msg': 'key=*** and ***', 'n': 3, 'items': ['***', 'plain'], 'none': None}
    assert SECRET not in json.dumps(stored)
    assert seal.TOKEN.search(stored['msg'])
    assert _replay(stored, key, aad) == body
    # A client read of the stored copy needs no key and reads exactly the client's copy
    assert seal._walk(stored, seal.client_text) == client


def test_seal_copies_skips_held_spans_for_strings_shorter_than_shortest_form(monkeypatch):
    """Short protocol keys and values (< min form length) do not invoke held_spans."""
    calls: list = []
    real = seal.held_spans

    def counting(text, forms):
        calls.append(text)
        return real(text, forms)

    monkeypatch.setattr(seal, 'held_spans', counting)
    key, aad = os.urandom(32), seal.associated_data(ORG, 'stream-a')
    event = {'type': 'event', 'event': 'output', 'seq': 1, 'body': {'category': 'console', 'output': f'hit {SECRET}'}}
    client, stored = seal.seal_copies(event, FORMS, _sealer(key, aad))
    assert client['body']['output'] == 'hit ***'
    assert _replay(stored, key, aad) == event
    # Only strings at least as long as SECRET (len 31) were scanned
    assert calls == [f'hit {SECRET}']


def test_is_safe_masked_output_guards_every_allowed_field():
    """Only output events with scalar metadata and short category skip redundant _sealed_copies."""
    from ai.modules.task.task_engine import TaskEngine

    base_body = {'category': 'console', 'output': 'masked ***\n', 'eventTime': 1700000000.5, 'logSeq': 4}
    base_msg = {'type': 'event', 'event': 'output', 'seq': 1, '__id': 'eng-1', 'body': base_body}
    assert TaskEngine._is_safe_masked_output(base_msg, base_body)

    # Extra keys, forged seal, long category, or non-scalar seq/eventTime/logSeq/type fall back to _sealed_copies
    assert not TaskEngine._is_safe_masked_output({**base_msg, 'seal': 1}, base_body)
    assert not TaskEngine._is_safe_masked_output({**base_msg, 'type': SECRET}, base_body)
    assert not TaskEngine._is_safe_masked_output({**base_msg, 'seq': SECRET}, base_body)
    assert not TaskEngine._is_safe_masked_output(base_msg, {**base_body, 'extra': SECRET})
    assert not TaskEngine._is_safe_masked_output(base_msg, {**base_body, 'category': SECRET})
    assert not TaskEngine._is_safe_masked_output(base_msg, {**base_body, 'eventTime': SECRET})
    assert not TaskEngine._is_safe_masked_output(base_msg, {**base_body, 'logSeq': SECRET})


def test_a_held_value_used_as_a_key_is_masked_in_both_copies():
    # Failing first: keys were left as they were, so the client's copy and the stored copy both held the value
    key, aad = os.urandom(32), seal.associated_data(ORG, 'stream-a')
    client, stored = seal.seal_copies({SECRET: 'ok', 'plain': SECRET}, FORMS, _sealer(key, aad))
    assert SECRET not in json.dumps(client) and SECRET not in json.dumps(stored)
    assert client == {'***': 'ok', 'plain': '***'} and list(stored) == ['***', 'plain']


@pytest.mark.parametrize('other', [('org-2', 'stream-a'), (ORG, 'stream-b')], ids=['another org', 'another stream'])
def test_a_token_opens_only_in_its_own_org_and_stream(other):
    key = os.urandom(32)
    _client, stored = seal.seal_copies({'v': SECRET}, FORMS, _sealer(key, seal.associated_data(ORG, 'stream-a')))
    unopened: list = []
    assert _replay(stored, key, seal.associated_data(*other), unopened) == {'v': '***'}
    assert unopened == [1]


def test_a_tampered_token_does_not_open_and_reads_as_the_mask():
    key, aad = os.urandom(32), seal.associated_data(ORG, 's')
    _client, stored = seal.seal_copies({'v': SECRET}, FORMS, _sealer(key, aad))
    match = seal.TOKEN.search(stored['v'])
    # The second-last character of the base64url text: always whole data bits (the last may hold unused ones,
    # which a lenient decoder ignores, so flipping it could leave the token opening)
    flipped = (
        stored['v'][: match.end() - 3]
        + ('A' if stored['v'][match.end() - 3] != 'A' else 'B')
        + stored['v'][match.end() - 2 :]
    )
    unopened: list = []
    assert _replay({'v': flipped}, key, aad, unopened) == {'v': '***'} and unopened == [1]
    assert seal.client_text(flipped) == '***'


# ==== The private-use code points, and forged tokens (condition 3) ===========


@pytest.mark.parametrize(
    'data',
    [
        '',
        '',
        '',
        'x',
        'arr2.1.AAAAAAAAAAAAAAAA.' + 'B' * 30 + '',
    ],
)
def test_node_data_holding_the_private_use_characters_reads_back_exactly_as_written(data):
    key, aad = os.urandom(32), seal.associated_data(ORG, 's')
    client, stored = seal.seal_copies({'v': data}, FORMS, _sealer(key, aad))
    assert client == {'v': data}
    assert seal._walk(stored, seal.client_text) == {'v': data}
    assert _replay(stored, key, aad) == {'v': data}


def test_a_forged_token_in_node_data_is_stored_escaped_never_opened_never_masked():
    key, aad = os.urandom(32), seal.associated_data(ORG, 's')
    forged = seal.seal_token(1, key, aad, 'node output that looks sealed')
    client, stored = seal.seal_copies({'v': forged}, FORMS, _sealer(key, aad))
    # Stored escaped: no well-formed token is left in the stored string, so nothing reads it as one
    assert not seal.TOKEN.search(stored['v'].replace(seal.ESCAPE + seal.TOKEN_START, ''))
    assert seal._walk(stored, seal.client_text) == {'v': forged} == client
    unopened: list = []
    assert _replay(stored, key, aad, unopened) == {'v': forged} and unopened == []


@pytest.mark.parametrize('junk', ['rr2.zz', 'x', '', 'rr2.1.short.x'])
def test_a_corrupted_string_reads_without_raising_kept_as_it_is(junk):
    assert seal.client_text(junk) == junk
    unopened: list = []
    assert seal.open_text(junk, lambda m: None, unopened) == junk and unopened == []


def test_escape_then_read_is_the_identity_on_any_text_of_the_private_use_characters():
    random.seed(7)
    alphabet = 'ab'
    for _ in range(5000):
        text = ''.join(random.choice(alphabet) for _ in range(random.randint(0, 12)))
        assert seal.client_text(seal.escape(text)) == text


# ==== Records and chunks: old served whole, new served masked (condition 1) ==


def test_a_record_without_the_seal_stamp_is_served_exactly_as_stored():
    old = {'event': 'apaevt_sse', 'body': {'data': f'written before: {SECRET} '}}
    assert seal.client_record(old) is old


def test_a_sealed_record_is_served_masked_and_a_chunk_masks_only_its_sealed_lines():
    key, aad = os.urandom(32), seal.associated_data(ORG, 's')
    _client, stored_body = seal.seal_copies({'data': f'value {SECRET}'}, FORMS, _sealer(key, aad))
    record = {'event': 'apaevt_sse', 'body': stored_body, 'seal': 1}
    assert seal.client_record(record) == {'event': 'apaevt_sse', 'body': {'data': 'value ***'}, 'seal': 1}

    new_line = json.dumps(record, separators=(',', ':')) + '\n'
    old_line = json.dumps({'event': 'apaevt_sse', 'body': {'data': f'old {SECRET}'}}) + '\n'
    plain_line = json.dumps({'event': 'output', 'seal': 1, 'body': {'output': 'nothing held'}}) + '\n'
    first, second, third = seal.client_chunk(new_line + old_line + plain_line).splitlines(keepends=True)
    assert json.loads(first)['body']['data'] == 'value ***'
    # Old lines and lines with nothing sealed are served byte for byte
    assert second == old_line and third == plain_line


def test_a_record_with_nothing_held_is_stored_escaped_and_stamped():
    stored = seal.escape_record({'event': 'output', 'body': {'output': 'xy'}})
    assert stored['seal'] == 1 and stored['body']['output'] == 'xy'
    assert seal.client_record(stored)['body']['output'] == 'xy'


@pytest.mark.parametrize('kind', ['dict', 'list'])
def test_deeply_nested_records_mask_and_backstop_without_hitting_recursion_limit(kind):
    depth = 1200
    token = seal.seal_token(1, os.urandom(32), seal.associated_data(ORG, 's'), SECRET)
    wrap = (lambda inner: {'a': inner}) if kind == 'dict' else (lambda inner: [inner])
    step = 'a' if kind == 'dict' else 0

    sealed_val = f'v={token}'
    plain_val = 'v=plain'
    for _ in range(depth):
        sealed_val = wrap(sealed_val)
        plain_val = wrap(plain_val)

    record = {'event': 'apaevt_sse', 'seal': 1, 'body': {'v': sealed_val}}
    served = seal.client_record(record)
    leaf = served['body']['v']
    for _ in range(depth):
        leaf = leaf[step]
    assert leaf == 'v=***'

    chunk_val = f'v={token}'
    for _ in range(100):
        chunk_val = wrap(chunk_val)
    chunk_record = {'event': 'apaevt_sse', 'seal': 1, 'body': {'v': chunk_val}}
    chunk_line = json.dumps(chunk_record, separators=(',', ':')) + '\n'
    chunk_served = seal.client_chunk(chunk_line)
    assert SECRET not in chunk_served and 'rr2.' not in chunk_served and 'v=***' in chunk_served

    plain_msg = {'body': {'v': plain_val}}
    assert seal.backstop(plain_msg) is plain_msg
    masked_msg = seal.backstop(record)
    assert masked_msg is not record
    leaf = masked_msg['body']['v']
    for _ in range(depth):
        leaf = leaf[step]
    assert leaf == 'v=***'


# ==== The org's run-log keys: internal keyring rows (condition 2) ============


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


def test_the_first_seal_makes_generation_one_as_an_internal_org_row(file_keyring):
    generation, key = seal.KEYS.for_sealing(ORG)
    assert generation == 1 and len(key) == 32
    [row] = file_keyring.list(org_id=ORG, scope_kind='org', scope_id=ORG, provider=RUN_LOG_KEY_TYPE)
    assert (row.provider, row.name, dict(row.fields)) == (RUN_LOG_KEY_TYPE, 'run-log-key-g1', {'generation': 1})
    # The key is the row's secret, sealed like any credential: never in the row's fields
    assert key.hex() not in json.dumps(dict(row.fields))


def test_a_restart_reads_the_same_key_back_so_replay_opens_what_was_sealed(file_keyring, tmp_path):
    generation, key = seal.KEYS.for_sealing(ORG)
    aad = seal.associated_data(ORG, 's')
    _client, stored = seal.seal_copies({'v': SECRET}, FORMS, _sealer(key, aad, generation))
    # A new server: a new keyring object on the same file, an empty cache
    set_keyring_backend(FileKeyringBackend(str(tmp_path / 'credentials.json')))
    seal.KEYS.forget()
    again = seal.KEYS.key(ORG, generation)
    assert again == key and _replay(stored, again, aad) == {'v': SECRET}


def test_a_new_generation_seals_new_runs_and_keeps_every_old_one_openable(file_keyring):
    first, key_one = seal.KEYS.for_sealing(ORG)
    aad = seal.associated_data(ORG, 's')
    _c, old = seal.seal_copies({'v': SECRET}, FORMS, _sealer(key_one, aad, first))
    assert seal.KEYS.new_generation(ORG) == 2
    second, key_two = seal.KEYS.for_sealing(ORG)
    assert second == 2 and key_two != key_one
    seal.KEYS.forget()
    assert _replay(old, seal.KEYS.key(ORG, 1), aad) == {'v': SECRET}


def test_a_deleted_generation_reads_as_unopened_never_as_a_failure(file_keyring):
    generation, key = seal.KEYS.for_sealing(ORG)
    aad = seal.associated_data(ORG, 's')
    _c, stored = seal.seal_copies({'v': SECRET}, FORMS, _sealer(key, aad, generation))
    [row] = file_keyring.list(org_id=ORG, scope_kind='org', scope_id=ORG, provider=RUN_LOG_KEY_TYPE)
    file_keyring.delete(row.id, org_id=ORG)
    seal.KEYS.forget()
    assert seal.KEYS.key(ORG, generation) is None
    unopened: list = []
    assert seal.open_text(stored['v'], lambda m: None, unopened) == '***' and unopened == [1]
    # A client read never needed the key
    assert seal.client_text(stored['v']) == '***'


def test_two_writers_sealing_an_orgs_first_span_at_once_make_one_generation(file_keyring):
    results: list = []

    def first_seal():
        keys = seal.RunLogKeys()
        results.append(keys.for_sealing(ORG))

    threads = [threading.Thread(target=first_seal) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    rows = file_keyring.list(org_id=ORG, scope_kind='org', scope_id=ORG, provider=RUN_LOG_KEY_TYPE)
    assert [row.name for row in rows] == ['run-log-key-g1']
    assert len({result for result in results}) == 1


def test_no_keyring_means_no_key_and_the_caller_masks_instead():
    before = keyring_backend()
    set_keyring_backend(None)
    seal.KEYS.forget()
    try:
        assert seal.KEYS.for_sealing(ORG) is None
    finally:
        set_keyring_backend(before)


# ==== Only the server's own reader touches the internal rows =================


def test_every_keyring_row_reader_refuses_or_skips_the_internal_type():
    """
    A static walk: every module that reads keyring rows (secret, list, usable, get) refuses or skips the internal
    type, or is the run-log seal module itself. A new reader fails here until it does.
    """
    src = Path(__file__).resolve().parents[4] / 'src' / 'ai'
    reader = re.compile(r'backend\.(secret|list|usable|get)\b')
    found = {}
    for path in src.rglob('*.py'):
        text = path.read_text(encoding='utf-8')
        if reader.search(text):
            found[path.relative_to(src).as_posix()] = 'is_internal_type' in text or path.name == 'run_log_seal.py'
    assert found, 'no keyring reader found: the walk is broken'
    assert all(found.values()), {name: ok for name, ok in found.items() if not ok}


def _nest_dict(depth: int, leaf):
    node = leaf
    for _ in range(depth):
        node = {'a': node}
    return node


def _nest_list(depth: int, leaf):
    node = leaf
    for _ in range(depth):
        node = [node]
    return node


def _unwrap_dict(node, depth: int):
    for _ in range(depth):
        node = node['a']
    return node


def _unwrap_list(node, depth: int):
    for _ in range(depth):
        node = node[0]
    return node


def test_deep_nesting_does_not_hit_recursion_limit_in_seal_walkers():
    """R14-C11-03-b2: values nested >1000 deep walk iteratively without RecursionError."""
    depth = 1200
    secret = 'fake-seal-test-' + '0' * 12
    key = bytes(range(32))
    aad = seal.associated_data('org-deep', 'user-1/proj.webhook.dev')
    token = seal.seal_token(1, key, aad, secret)

    # backstop: unchanged deep dict/list returns the exact same object (copy-on-write)
    clean_dict = _nest_dict(depth, 'plain')
    assert seal.backstop(clean_dict) is clean_dict
    clean_list = _nest_list(depth, 'plain')
    assert seal.backstop(clean_list) is clean_list

    # backstop: deep token is masked, sibling subtree retains identity
    sibling = {'keep': 'same'}
    dirty = {'sibling': sibling, 'deep': _nest_dict(depth, f'leaked {token}')}
    scrubbed = seal.backstop(dirty)
    assert scrubbed is not dirty
    assert scrubbed['sibling'] is sibling
    assert _unwrap_dict(scrubbed['deep'], depth) == 'leaked ***'

    dirty_list = _nest_list(depth, f'in-list {token}')
    scrubbed_list = seal.backstop(dirty_list)
    assert scrubbed_list is not dirty_list
    assert _unwrap_list(scrubbed_list, depth) == 'in-list ***'

    # seal_copies + client_record + escape_record on >1000-deep structures
    deep_secret = _nest_dict(depth, f'v={secret}')
    client_copy, stored_copy = seal.seal_copies(deep_secret, [secret], lambda text: seal.seal_token(1, key, aad, text))
    assert _unwrap_dict(client_copy, depth) == 'v=***'
    stored_leaf = _unwrap_dict(stored_copy, depth)
    assert secret not in stored_leaf and seal.TOKEN_START in stored_leaf

    sealed_record = {seal.SEAL_STAMP: seal.SEAL_VERSION, 'body': stored_copy}
    served = seal.client_record(sealed_record)
    assert _unwrap_dict(served['body'], depth) == 'v=***'

    escaped = seal.escape_record({'body': _nest_list(depth, f'raw{seal.TOKEN_START}')})
    assert _unwrap_list(escaped['body'], depth) == f'raw{seal.ESCAPE}{seal.TOKEN_START}'


def test_run_log_seal_walkers_reject_cycles_and_allow_shared_dag_nodes():
    """Cyclic dicts/lists raise ValueError instead of looping forever; shared non-cyclic subtrees still work."""
    cyclic_dict: dict = {}
    cyclic_dict['self'] = cyclic_dict

    cyclic_list: list = []
    cyclic_list.append(cyclic_list)

    for cyclic in (cyclic_dict, cyclic_list):
        with pytest.raises(ValueError, match='cyclic container'):
            seal._walk(cyclic, seal.escape)
        with pytest.raises(ValueError, match='cyclic container'):
            seal.backstop(cyclic)
        with pytest.raises(ValueError, match='cyclic container'):
            seal.seal_copies(cyclic, ['secret-val'], lambda text: f'<{text}>')

    # Non-cyclic shared reference (DAG) must succeed in every walker
    shared = {'v': 'secret-val'}
    dag = {'a': shared, 'b': [shared]}
    assert seal._walk(dag, lambda s: s.upper()) == {'a': {'v': 'SECRET-VAL'}, 'b': [{'v': 'SECRET-VAL'}]}
    assert seal.backstop(dag) is dag
    client_copy, stored_copy = seal.seal_copies(dag, ['secret-val'], lambda text: f'<{text}>')
    assert client_copy == {'a': {'v': '***'}, 'b': [{'v': '***'}]}
    assert stored_copy == {'a': {'v': '<secret-val>'}, 'b': [{'v': '<secret-val>'}]}


def test_client_chunk_normalizes_exponent_overflow_and_preserves_finite():
    overflow = '{"type":"event","event":"output","body":{"v":1e309}}\n'
    assert seal.client_chunk(overflow) == '{"type":"event","event":"output","body":{"v":null}}\n'
    finite = '{"type":"event","event":"output","body":{"v":1e308}}\n'
    assert seal.client_chunk(finite) == finite
