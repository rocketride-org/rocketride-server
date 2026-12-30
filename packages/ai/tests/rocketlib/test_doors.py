# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""``self.state`` and ``self.files`` from the node's side (plan 5.7): only the binding, the door's scope word and the key or path leave the engine."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from rocketlib import doors, filters
from rocketlib.doors import DoorError, NodeFiles, NodeState, setNodeChannel
from rocketlib.filters import IGlobalBase, IInstanceBase

# ==== A recording channel ========================================================


class _Channel:
    """Records every request and answers from a script of (body, data) or exceptions."""

    def __init__(self, *answers):
        self.requests = []
        self._answers = list(answers)

    def __call__(self, command, arguments, data):
        self.requests.append((command, dict(arguments), data))
        answer = self._answers.pop(0) if self._answers else ({}, None)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def channel():
    """Install a recording channel with a 4-byte chunk; removed after."""
    installed = []

    def install(*answers):
        recorder = _Channel(*answers)
        setNodeChannel(recorder, chunk=4)
        installed.append(recorder)
        return recorder

    yield install
    setNodeChannel(None)


# ==== self.state =================================================================


def test_every_state_request_names_the_binding_and_no_node(channel, monkeypatch):
    monkeypatch.setattr(doors.time, 'sleep', lambda seconds: None)
    recorder = channel(
        ({'found': False}, None),
        ({}, None),
        ({'value': 1}, None),
        ({'deleted': True}, None),
        ({'acquired': False}, None),
        ({'acquired': True, 'token': 't1'}, None),
        ({}, None),
        ({'released': True}, None),
    )
    state = NodeState('cid')
    state.get('k')
    state.put('k', 1)
    state.incr('n')
    state.delete('k')
    with state.lock('k'):
        state.put('k', 2)
    assert [r[0] for r in recorder.requests] == [
        'state.get',
        'state.put',
        'state.incr',
        'state.delete',
        'state.lock',
        'state.lock',
        'state.put',
        'state.unlock',
    ]
    # The binding names everything the server needs: no node id, no scope on the default door
    assert all(
        r[1]['correlationId'] == 'cid' and 'nodeId' not in r[1] and 'scope' not in r[1] for r in recorder.requests
    )


def test_a_door_takes_no_node_id():
    # The node id left the key: a door built the old way fails where it was built
    with pytest.raises(TypeError):
        NodeState('cid', 'anomaly_1')


def test_a_scoped_door_names_its_word_on_every_request(channel):
    recorder = channel(({'found': False}, None), ({'acquired': True, 'token': 't1'}, None), ({}, None))
    state = NodeState('cid')
    team = state.at('@team')
    team.get('p.k')
    with team.lock('p.k'):
        # The same at() inside the block is the same door, so its write is fenced by the block's lease
        state.at('@team').put('p.k', 1)
    assert [(r[0], r[1].get('scope'), r[1].get('token')) for r in recorder.requests] == [
        ('state.get', '@team', None),
        ('state.lock', '@team', None),
        ('state.put', '@team', 't1'),
        ('state.unlock', '@team', 't1'),
    ]


def test_at_hands_out_one_door_per_word_of_one_binding():
    state = NodeState('cid')
    assert state.at('@team') is state.at('@team')
    assert state.at('@org') is state.at('@team').at('@org')
    assert state.at('') is state and state.at(None) is state and state.at('@team').at('') is state
    assert state.at('@Development') is not state.at('@team')
    # Another binding's door hands out its own
    assert NodeState('other').at('@team') is not state.at('@team')


@pytest.mark.parametrize('word', ['team', '@team/x', '@a\\b', '@', '=', '=team\\a', 5])
def test_a_word_that_is_no_scope_word_is_refused_where_it_is_written(channel, word):
    recorder = channel()
    with pytest.raises(DoorError, match='a scope is @me, @team, @org, @<team name> or =team/<team id>'):
        NodeState('cid').at(word)
    with pytest.raises(DoorError, match='a scope is'):
        NodeFiles('cid').at(word)
    assert recorder.requests == []


@pytest.mark.parametrize('word', ['=user/u1', '=org/o1', '=control/c1', '=USER/u1'])
def test_an_identity_other_than_a_team_is_refused_where_it_is_written(channel, word):
    recorder = channel()
    with pytest.raises(DoorError, match="the one id a scope word names is a team's"):
        NodeState('cid').at(word)
    with pytest.raises(DoorError, match="the one id a scope word names is a team's"):
        NodeFiles('cid').at(word)
    assert recorder.requests == []


@pytest.mark.parametrize('word', ['=team/', '=team', '=team/a/b', '=team/a\\b', '=team/..', '=team/.'])
def test_a_team_id_word_of_the_wrong_shape_is_refused_where_it_is_written(channel, word):
    recorder = channel()
    with pytest.raises(DoorError, match='a team id is =team/<team id>'):
        NodeState('cid').at(word)
    with pytest.raises(DoorError, match='a team id is =team/<team id>'):
        NodeFiles('cid').at(word)
    assert recorder.requests == []


@pytest.mark.parametrize('word', ['=team/.x', '=team/@x', '=team/=x', '=team/a\x00b', '=team/a\tb', '=team/\x1f'])
def test_a_team_id_the_server_refuses_is_refused_before_anything_is_sent(channel, word):
    # check_id's rule (ai.account.roots): no leading @, = or ., no character below U+0020
    recorder = channel()
    with pytest.raises(DoorError, match='an id that starts with none of @, = or . and holds no control character'):
        NodeState('cid').at(word).get('p.k')
    with pytest.raises(DoorError, match='an id that starts with none of @, = or . and holds no control character'):
        NodeFiles('cid').at(word).put_json('x.json', 1)
    assert recorder.requests == []


def test_a_team_id_the_server_admits_is_sent_as_written(channel):
    # The pair of the test above: a space, a trailing dot and a non-ASCII letter are ids check_id admits
    recorder = channel(({'found': False}, None), ({'found': False}, None), ({'found': False}, None))
    for word in ('=team/t-123', '=team/a b', '=team/x.é'):
        assert NodeState('cid').at(word).get('p.k') is None
    assert [arguments['scope'] for _, arguments, _ in recorder.requests] == ['=team/t-123', '=team/a b', '=team/x.é']


def _team_id_corpus():
    """``=`` words: every ASCII character as an id, alone, leading and inside one; and the hand-picked forms."""
    ids = ['t-123', 'a b', ' ', '..', '.', '.x', 'x.', 'a..b', '@x', 'x@', '=x', 'x=', 'é', ' ', ' ', '\x85']
    for code in range(0x80):
        ch = chr(code)
        ids += [ch, ch + 'a', 'a' + ch + 'b']
    words = [f'=team/{ident}' for ident in ids] + [f'=TEAM/{ident}' for ident in ('x', '.x', 'a\x00')]
    words += ['=team', '=team/', '=team//x', '=team/x/', '=team/x/y', '=team\\x', '=team/a\\b', '=Team/x', '=teAM/x']
    words += ['=team /x', '= team/x', '=teams/x', '=/x', '=', '=user/x', '=org/x', '=control/x']
    words += ['=control/0123456789abcdef0123456789abcdef', '=team/=team/x', '==team/x']
    return words


def test_the_engine_and_the_server_refuse_the_same_team_id_words():
    # The non-live agreement check: rocketlib's word rule against the server's own resolver, one corpus
    from ai.doors.scope import WORD_TEAM_ID, ScopeRefused, scope_word

    disagreements, answers = [], set()
    for word in _team_id_corpus():
        try:
            doors._scope_word(word)
            engine = True
        except DoorError:
            engine = False
        try:
            kind, ref = scope_word(word)
            server = True
            assert kind == WORD_TEAM_ID and ref == word.partition('/')[2], word
        except ScopeRefused:
            server = False
        answers.add(engine)
        if engine != server:
            disagreements.append((word, engine, server))
    assert disagreements == []
    # The corpus holds both answers, so the check is not vacuous
    assert answers == {True, False}


def test_a_team_id_word_reaches_the_server_as_written(channel):
    # The server judges the id and the binding's reach; the engine sends the word unchanged, kind spelling included
    recorder = channel(({'found': False}, None), ({}, None))
    state = NodeState('cid')
    assert state.at('=team/t-123') is state.at('=team/t-123') and state.scope('=team/t-123') is state.at('=team/t-123')
    assert state.at('=team/t-123').get('p.k') is None
    NodeFiles('cid').at('=Team/t-123').put_json('x.json', 1)
    assert recorder.requests == [
        ('state.get', {'correlationId': 'cid', 'key': 'p.k', 'scope': '=team/t-123'}, None),
        ('fs_put_json', {'correlationId': 'cid', 'path': 'x.json', 'value': 1, 'scope': '=Team/t-123'}, None),
    ]


def test_a_person_id_word_is_refused_before_anything_is_sent(channel):
    # The pair of the test above: =user/ is refused by the engine, so no request carries it
    recorder = channel()
    with pytest.raises(DoorError, match='names an identity no door reaches by id'):
        NodeState('cid').at('=user/u1').get('p.k')
    with pytest.raises(DoorError, match='names an identity no door reaches by id'):
        NodeFiles('cid').at('=user/u1').put_json('x.json', 1)
    assert recorder.requests == []


def test_a_request_carries_the_binding_and_the_key_only(channel):
    recorder = channel(({'found': True, 'value': [1, 2]}, None), ({}, None))
    state = NodeState('cid-41')
    assert state.get('anomaly_detector.cpu') == [1, 2]
    state.put('anomaly_detector.cpu', [1, 2, 3], ttl=60)
    assert recorder.requests == [
        ('state.get', {'correlationId': 'cid-41', 'key': 'anomaly_detector.cpu'}, None),
        (
            'state.put',
            {'correlationId': 'cid-41', 'key': 'anomaly_detector.cpu', 'value': [1, 2, 3], 'ttl': 60},
            None,
        ),
    ]


def test_absent_is_the_default_and_a_stored_null_is_null(channel):
    channel(({'found': False}, None), ({'found': True, 'value': None}, None))
    state = NodeState('cid')
    assert state.get('k', 'fallback') == 'fallback'
    assert state.get('k', 'fallback') is None


def test_incr_and_delete(channel):
    recorder = channel(({'value': 5}, None), ({'deleted': True}, None))
    state = NodeState('cid')
    assert state.incr('n', 5) == 5
    assert state.delete('n') is True
    assert recorder.requests[0] == (
        'state.incr',
        {'correlationId': 'cid', 'key': 'n', 'amount': 5, 'ttl': None},
        None,
    )


def test_lock_retries_until_free_and_releases_with_its_token(channel, monkeypatch):
    monkeypatch.setattr(doors.time, 'sleep', lambda seconds: None)
    recorder = channel(
        ({'acquired': False}, None),
        ({'acquired': False}, None),
        ({'acquired': True, 'token': 't1'}, None),
        ({'released': True}, None),
    )
    with NodeState('cid').lock('k'):
        assert [r[0] for r in recorder.requests] == ['state.lock'] * 3
    assert recorder.requests[-1] == (
        'state.unlock',
        {'correlationId': 'cid', 'key': 'k', 'token': 't1'},
        None,
    )


def test_writes_to_a_held_key_are_fenced_by_its_lease(channel):
    recorder = channel(
        ({'acquired': True, 'token': 't1'}, None),
        ({}, None),
        ({'value': 1}, None),
        ({}, None),
        ({'released': True}, None),
        ({}, None),
    )
    state = NodeState('cid')
    with state.lock('k'):
        state.put('k', 1)
        state.incr('k')
        state.put('other', 2)
    state.put('k', 3)
    sent = {(r[0], r[1]['key'], r[1].get('token')) for r in recorder.requests if r[0] != 'state.lock'}
    assert ('state.put', 'k', 't1') in sent and ('state.incr', 'k', 't1') in sent
    # Another key, and the key after the block, name no lease
    assert ('state.put', 'other', None) in sent and ('state.put', 'k', None) in sent


def test_a_nested_lock_on_the_same_key_gives_the_outer_block_its_token_back(channel):
    # The outer lease lapsed, so the inner block got the key; after the inner
    # block the outer block's writes are fenced by the outer token again
    recorder = channel(
        ({'acquired': True, 'token': 't-outer'}, None),
        ({'acquired': True, 'token': 't-inner'}, None),
        ({}, None),
        ({'released': True}, None),
        ({}, None),
        ({'released': True}, None),
        ({}, None),
    )
    state = NodeState('cid')
    with state.lock('k'):
        with state.lock('k'):
            state.put('k', 1)
        state.put('k', 2)
    state.put('k', 3)
    sent = [(r[0], r[1].get('value'), r[1].get('token')) for r in recorder.requests if r[0] != 'state.lock']
    assert sent == [
        ('state.put', 1, 't-inner'),
        ('state.unlock', None, 't-inner'),
        ('state.put', 2, 't-outer'),
        ('state.unlock', None, 't-outer'),
        ('state.put', 3, None),
    ]


def test_two_threads_sharing_a_door_never_mix_lease_tokens():
    # A takes the key, stalls past its lease, B takes it; A then writes and
    # leaves while B still holds it. A's write names A's token (the server
    # refuses it), and A's exit leaves B's token alone
    sent, tokens, guard = [], iter(['t-a', 't-b']), threading.Lock()

    def request(command, arguments, data):
        with guard:
            sent.append((threading.current_thread().name, command, arguments.get('token')))
            if command == 'state.lock':
                return {'acquired': True, 'token': next(tokens)}, None
        return {}, None

    state = NodeState('cid')
    a_locked, b_locked, a_done = threading.Event(), threading.Event(), threading.Event()

    def holder_a():
        with state.lock('k'):
            a_locked.set()
            b_locked.wait(5)
            state.put('k', 'stale')
        a_done.set()

    def holder_b():
        a_locked.wait(5)
        with state.lock('k'):
            b_locked.set()
            a_done.wait(5)
            state.put('k', 'fresh')

    setNodeChannel(request)
    try:
        threads = [threading.Thread(target=holder_a, name='A'), threading.Thread(target=holder_b, name='B')]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
    finally:
        setNodeChannel(None)

    writes = [(name, token) for name, command, token in sent if command in ('state.put', 'state.unlock')]
    assert writes == [('A', 't-a'), ('A', 't-a'), ('B', 't-b'), ('B', 't-b')]


def test_lock_gives_up_after_its_timeout(channel, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(doors.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(doors.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))
    channel(*[({'acquired': False}, None)] * 100)
    with pytest.raises(DoorError, match='held by another binding'):
        with NodeState('cid').lock('k', timeout=1.0):
            pass


def test_a_refusal_is_a_door_error_with_the_servers_reason(channel):
    channel(RuntimeError('state.get: this binding belongs to no control the server can name'))
    with pytest.raises(DoorError, match='belongs to no control'):
        NodeState('cid').get('k')


def test_no_channel_outside_the_engine():
    setNodeChannel(None)
    with pytest.raises(DoorError, match='no data channel'):
        NodeState('cid').get('k')


# ==== self.files =================================================================


def test_read_pulls_chunks_and_closes(channel):
    recorder = channel(
        ({'handle': 'h', 'size': 6}, None),
        ({'size': 4}, b'abcd'),
        ({'size': 2}, b'ef'),
        ({'size': 0}, b''),
        ({}, None),
    )
    assert NodeFiles('cid').read('a.txt') == b'abcdef'
    assert [r[0] for r in recorder.requests] == ['fs_open', 'fs_read', 'fs_read', 'fs_read', 'fs_close']
    assert all(r[1]['correlationId'] == 'cid' for r in recorder.requests)


def test_read_refuses_a_file_over_max_size_and_still_closes(channel):
    recorder = channel(({'handle': 'h', 'size': 100}, None), ({}, None))
    with pytest.raises(DoorError, match='more than the 10 allowed'):
        NodeFiles('cid').read('big.bin', max_size=10)
    assert recorder.requests[-1][0] == 'fs_close'


def test_read_is_bounded_by_default(channel):
    recorder = channel(({'handle': 'h', 'size': doors.FILES_READ_MAX_SIZE + 1}, None), ({}, None))
    with pytest.raises(DoorError, match='more than the'):
        NodeFiles('cid').read('huge.bin')
    assert recorder.requests[-1][0] == 'fs_close'


def test_read_counts_the_bytes_it_receives_too(channel):
    # The server said 2 bytes; the file grew while it was read
    recorder = channel(
        ({'handle': 'h', 'size': 2}, None),
        ({'size': 4}, b'abcd'),
        ({}, None),
    )
    with pytest.raises(DoorError, match='more than the 3 bytes allowed'):
        NodeFiles('cid').read('growing.txt', max_size=3)
    assert recorder.requests[-1][0] == 'fs_close'


def test_write_splits_at_the_channel_chunk(channel):
    recorder = channel(({'handle': 'h'}, None), ({'bytesWritten': 4}, None), ({'bytesWritten': 2}, None), ({}, None))
    NodeFiles('cid').write('a.txt', b'abcdef')
    assert [(r[0], r[2]) for r in recorder.requests] == [
        ('fs_open', None),
        ('fs_write', b'abcd'),
        ('fs_write', b'ef'),
        ('fs_close', None),
    ]


def test_a_write_that_fails_partway_is_discarded_never_committed(channel):
    """A chunk refused partway: write sends fs_discard for the handle, never fs_close, and raises the refusal."""
    recorder = channel(
        ({'handle': 'h'}, None),
        ({'bytesWritten': 4}, None),
        RuntimeError('fs_write: the disk is full'),
        ({}, None),
    )
    with pytest.raises(DoorError, match='the disk is full'):
        NodeFiles('cid').write('a.txt', b'abcdefghij')
    assert [(r[0], r[2]) for r in recorder.requests] == [
        ('fs_open', None),
        ('fs_write', b'abcd'),
        ('fs_write', b'efgh'),
        ('fs_discard', None),
    ]
    assert recorder.requests[-1][1] == {'correlationId': 'cid', 'handle': 'h'}


def test_a_discard_that_fails_too_leaves_the_writes_own_failure_raised(channel):
    """The discard is best-effort (the binding's end discards as well): the node sees why its write failed."""
    recorder = channel(({'handle': 'h'}, None), RuntimeError('fs_write: refused'), RuntimeError('channel lost'))
    with pytest.raises(DoorError, match='fs_write: refused'):
        NodeFiles('cid').write('a.txt', b'abcdef')
    assert [r[0] for r in recorder.requests] == ['fs_open', 'fs_write', 'fs_discard']


def test_discard_write_names_the_handle_and_the_doors_word(channel):
    recorder = channel(({}, None))
    NodeFiles('cid').at('@team').discard_write('h')
    assert recorder.requests == [('fs_discard', {'correlationId': 'cid', 'handle': 'h', 'scope': '@team'}, None)]


def test_create_json_is_one_request_answering_whether_it_created(channel):
    """create_json sends one fs_create_json with the binding, the path and the value, and returns the server's created."""
    # 1. The server created the document, then found one there
    recorder = channel(({'created': True}, None), ({'created': False}, None))
    files = NodeFiles('cid')
    assert files.create_json('ns/id.json', {'id': 'a'}) is True
    assert files.create_json('ns/id.json', {'id': 'b'}) is False

    # 2. Each was one request carrying only the binding, the path and the value
    assert recorder.requests == [
        ('fs_create_json', {'correlationId': 'cid', 'path': 'ns/id.json', 'value': {'id': 'a'}}, None),
        ('fs_create_json', {'correlationId': 'cid', 'path': 'ns/id.json', 'value': {'id': 'b'}}, None),
    ]


def test_get_url_defaults_to_a_short_expiry(channel):
    recorder = channel(({'url': 'https://x/task/fetch?t=1'}, None))
    assert NodeFiles('cid').get_url('a.txt') == 'https://x/task/fetch?t=1'
    assert recorder.requests[0][1]['expires_in'] == doors.FILES_URL_EXPIRES_IN


def test_a_scoped_files_door_names_its_word_on_every_request_and_a_path_may_name_it_instead(channel):
    recorder = channel(
        ({'handle': 'h', 'size': 2}, None),
        ({'size': 2}, b'ok'),
        ({'size': 0}, b''),
        ({}, None),
        ({'bytesWritten': 1}, None),
    )
    files = NodeFiles('cid')
    org = files.at('@org')
    assert org is files.at('@org') and org.at('') is files
    assert org.read('reports/q3.txt') == b'ok'
    # Every frame of the read, the handle frames included, names the door's word
    assert [(r[0], r[1].get('scope')) for r in recorder.requests] == [
        ('fs_open', '@org'),
        ('fs_read', '@org'),
        ('fs_read', '@org'),
        ('fs_close', '@org'),
    ]
    # The default door sends the path as written: the server reads a leading word
    files.put_json('@team/x.json', 1)
    assert recorder.requests[-1] == ('fs_put_json', {'correlationId': 'cid', 'path': '@team/x.json', 'value': 1}, None)


def test_a_tmp_files_door_names_its_folder_on_every_request_and_the_default_door_names_none(channel):
    recorder = channel(
        ({'handle': 'h'}, None),
        ({'bytesWritten': 4}, None),
        ({'bytesWritten': 2}, None),
        ({}, None),
        ({'url': 'https://x/task/fetch?token=t'}, None),
        ({'bytesWritten': 1}, None),
    )
    files = NodeFiles('cid')
    files.tmp.write('2026-12/img.png', b'abcdef')
    assert files.tmp.get_url('2026-12/img.png', expires_in=3600) == 'https://x/task/fetch?token=t'
    # Every frame of the write, the handle frames included, and the link name the folder
    assert [(r[0], r[1].get('folder')) for r in recorder.requests[:5]] == [
        ('fs_open', '.tmp'),
        ('fs_write', '.tmp'),
        ('fs_write', '.tmp'),
        ('fs_close', '.tmp'),
        ('fs_geturl', '.tmp'),
    ]
    assert recorder.requests[4][1]['expires_in'] == 3600
    # The default door's request names no folder
    files.put_json('x.json', 1)
    assert recorder.requests[-1] == ('fs_put_json', {'correlationId': 'cid', 'path': 'x.json', 'value': 1}, None)


def test_a_scope_and_a_folder_combine_either_way_round_into_one_door(channel):
    recorder = channel(({}, None))
    files = NodeFiles('cid')
    assert files.tmp is files.tmp and files.tmp is files.folder('.tmp')
    assert files.tmp.at('@org') is files.at('@org').tmp is files.org.tmp
    assert files.tmp.folder('.node-storage') is files and files.org.tmp.at('') is files.tmp
    files.team.tmp.delete('a.png')
    assert recorder.requests == [
        ('fs_delete', {'correlationId': 'cid', 'path': 'a.png', 'scope': '@team', 'folder': '.tmp'}, None)
    ]


@pytest.mark.parametrize('folder', ['.logs', '.deployments', '.projects', 'tmp', '.tmp/', '../.tmp', '', None, 7])
def test_a_files_folder_other_than_the_two_is_refused_before_anything_is_sent(channel, folder):
    recorder = channel()
    with pytest.raises(DoorError, match='a files folder is .node-storage or .tmp'):
        NodeFiles('cid').folder(folder)
    with pytest.raises(DoorError, match='a files folder is .node-storage or .tmp'):
        NodeFiles('cid', folder=folder)
    assert recorder.requests == []


# ==== The doors on an instance ===================================================


class _Instance(IInstanceBase):
    """An instance the way the engine builds one: a pipe that serves one binding at a time."""

    def __init__(self, caller, node_id='node_1'):
        self.instance = SimpleNamespace(traceId=17, caller=caller)
        self.IGlobal = _global(node_id)
        # The engine's one write, before beginInstance()
        self._caller = caller


def _global(node_id):
    """The control's IGlobal as the engine sets it up: ``glb`` carries the component id."""
    glb = IGlobalBase()
    glb.glb = SimpleNamespace(id=node_id, logicalType='counter', physicalType='python', capabilities=0, controlId='c')
    return glb


def test_two_nodes_of_one_binding_send_the_same_request_for_one_key(channel):
    # No node id leaves the engine: the key alone names the value in the scope
    recorder = channel()
    caller = {'correlationId': 'cid-a', 'userId': 'alice'}
    first, second = _Instance(caller, 'anomaly_1'), _Instance(caller, 'anomaly_2')
    first.state.put('anomaly_detector.cpu', [1])
    second.state.put('anomaly_detector.cpu', [1])
    assert recorder.requests[0] == recorder.requests[1]
    assert recorder.requests[0][1] == {
        'correlationId': 'cid-a',
        'key': 'anomaly_detector.cpu',
        'value': [1],
        'ttl': None,
    }


def test_a_door_read_in_the_constructor_is_the_one_kept_and_names_the_binding_bound_after_it(channel):
    """The engine binds the caller after the constructor ran: a door built there is kept and still names the binding."""
    recorder = channel()

    class _Early(IInstanceBase):
        def __init__(self):
            # The constructor runs before the engine binds anything: no caller yet
            self.early = self.state
            self.early_files = self.files
            self.early_team = self.state.at('@team')

    # The engine's order: construct, then wire the instance and bind the caller
    instance = _Early()
    instance.instance = SimpleNamespace(traceId=5, caller=None)
    instance._caller = {'correlationId': 'cid-a', 'userId': 'alice'}

    instance.early.put('k', 1)
    instance.early_team.put('k', 2)
    instance.early_files.put_json('x.json', 1)
    assert instance.state is instance.early and instance.files is instance.early_files
    assert [(r[0], r[1]['correlationId']) for r in recorder.requests] == [
        ('state.put', 'cid-a'),
        ('state.put', 'cid-a'),
        ('fs_put_json', 'cid-a'),
    ]


def _first_read_held(monkeypatch, inst, name, door_class):
    """
    Start a thread that reads the property ``name`` of ``inst`` first, and hold it where it has built its door but not stored it.

    Returns:
        A function that lets the thread store its door and returns the door the thread got.
    """
    built, resume, got = threading.Event(), threading.Event(), []

    class _Held(door_class):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if threading.current_thread() is reader:
                built.set()
                assert resume.wait(10), 'the test never let the first reader go on'

    def finish():
        resume.set()
        reader.join(10)
        assert got, 'the first reader did not get its door'
        return got[0]

    monkeypatch.setattr(filters, door_class.__name__, _Held)
    reader = threading.Thread(target=lambda: got.append(getattr(inst, name)), daemon=True)
    reader.start()
    assert built.wait(10), 'the first reader built no door'
    return finish


def test_a_state_write_names_its_lock_when_another_thread_reads_the_door_first_too(channel, monkeypatch):
    # The lock's token lives in the door that took it: a second door stored
    # between the lock and the write would send the write without it
    recorder = channel(({'acquired': True, 'token': 't1'}, None))
    inst = _Instance({'correlationId': 'cid-a', 'userId': 'alice'})
    finish_other = _first_read_held(monkeypatch, inst, 'state', NodeState)
    with inst.state.lock('k'):
        others = finish_other()
        inst.state.put('k', 1)
    assert [(r[0], r[1].get('token')) for r in recorder.requests] == [
        ('state.lock', None),
        ('state.put', 't1'),
        ('state.unlock', 't1'),
    ]
    assert others is inst.state


def test_two_threads_reading_the_files_door_first_get_one_door(monkeypatch):
    inst = _Instance({'correlationId': 'cid-a', 'userId': 'alice'})
    finish_other = _first_read_held(monkeypatch, inst, 'files', NodeFiles)
    mine = inst.files
    assert finish_other() is mine
    assert inst.files is mine


def test_the_doors_name_the_binding_frozen_at_bind(channel):
    recorder = channel(({'found': False}, None), ({'found': False}, None))
    inst = _Instance({'correlationId': 'cid-a', 'userId': 'alice'})
    # putPipe() and a new binding on the same pipe: the shared pipe now serves
    # someone else, before this instance ever touched a door
    inst.instance.traceId = 99
    inst.instance.caller = {'correlationId': 'cid-b', 'userId': 'bob'}
    state = inst.state
    assert inst.state is state
    state.get('k')
    inst.state.get('k')
    assert [r[1]['correlationId'] for r in recorder.requests] == ['cid-a', 'cid-a']
    assert inst.files is inst.files


def test_a_binding_without_a_caller_is_engine_level_work(channel):
    recorder = channel(({'found': False}, None))

    class _Unbound(IInstanceBase):
        def __init__(self):
            self.instance = SimpleNamespace(traceId=5, caller=None)
            self.IGlobal = _global('node_1')

    _Unbound().state.get('k')
    assert recorder.requests[0][1] == {'correlationId': '', 'key': 'k'}
