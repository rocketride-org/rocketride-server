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

"""
``self.database``, ``self.vector`` and ``self.graph`` from the node's side: one handle per door, opened on first use, over the gateway's doors service.

Two gateways: a recording one, whose answers each test scripts, for the
transport's behaviour (handles, retries, lost answers, the transaction
record); and a LOOPBACK one, whose ``door_request`` runs the real backends in
this process (``DatabaseBackend`` and ``VectorBackend`` on SQLite files in
``tmp_path``, ``GraphBackend`` on a stand-in psycopg2 connection), so every
door method is also read against the body its backend really answers.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import pickle
import struct
import time
from decimal import Decimal
from types import SimpleNamespace

import pytest
from rocketlib import (
    DoorError,
    DoorQueryError,
    DoorRefused,
    NodeDatabase,
    NodeFiles,
    NodeGraph,
    NodeState,
    NodeVector,
)
from rocketlib import doors
from rocketlib.doors import setNodeChannel
from rocketlib.filters import IInstanceBase, _close_instance_doors

# ==== A recording gateway ========================================================


class _Gateway:
    """Records every door request; answers ``door.open`` with a new handle and the rest from a script per command."""

    def __init__(self):
        self.requests = []
        self.replies = {}
        self._opened = 0

    def answer(self, command, *answers):
        """Queue the answers (bodies or exceptions) the next requests of ``command`` get."""
        self.replies.setdefault(command, []).extend(answers)
        return self

    def door_request(self, command, arguments, data=None):
        self.requests.append((command, dict(arguments)))
        queued = self.replies.get(command)
        if queued:
            answer = queued.pop(0)
        elif command == 'door.open':
            self._opened += 1
            answer = {'handle': f'h{self._opened}', 'dialect': 'postgresql'}
        else:
            answer = {}
        if isinstance(answer, Exception):
            raise answer
        return answer, None

    def commands(self):
        """The commands sent, with the handle each named."""
        return [(command, arguments.get('handle')) for command, arguments in self.requests]


@pytest.fixture
def gateway():
    """Install a recording gateway; removed after."""
    recorder = _Gateway()
    setNodeChannel(lambda command, arguments, data=None: recorder.door_request(command, arguments, data))
    yield recorder
    setNodeChannel(None)


# ==== The handle =================================================================


def test_a_door_opens_its_handle_once_and_every_operation_names_it(gateway):
    gateway.answer('db.execute', {'columns': [], 'rows': [], 'affectedRows': 2})
    gateway.answer('db.read', {'columns': ['n'], 'rows': [{'n': 1}], 'affectedRows': 0})
    db = NodeDatabase('cid')
    assert db.execute('UPDATE t SET n = $1', [1]) == {'columns': [], 'rows': [], 'affected_rows': 2}
    assert db.read('SELECT n FROM t') == {'columns': ['n'], 'rows': [{'n': 1}], 'affected_rows': 0}
    assert db.dialect() == 'postgresql'
    assert gateway.commands() == [('door.open', None), ('db.execute', 'h1'), ('db.read', 'h1')]
    # The open names the binding, the door, the default scope and the door object's instance; nothing about who asks
    assert gateway.requests[0] == (
        'door.open',
        {'correlationId': 'cid', 'door': 'database', 'scope': '', 'instance': db._instance},
    )


@pytest.mark.parametrize('cls', [NodeDatabase, NodeVector, NodeGraph])
def test_each_door_object_names_its_own_instance_on_every_open(gateway, cls):
    # Failing first: door.open carried no instance, so the listener's one handle per (binding, door,
    # scope) was shared by two door objects, and one object's close or transaction reached the other's work
    first, second = cls('cid'), cls('cid')
    first.close()
    first._call('graphs' if cls is NodeGraph else 'info' if cls is NodeVector else 'schema')
    second._call('graphs' if cls is NodeGraph else 'info' if cls is NodeVector else 'schema')
    first.close()
    first._call('graphs' if cls is NodeGraph else 'info' if cls is NodeVector else 'schema')
    opened = [arguments['instance'] for command, arguments in gateway.requests if command == 'door.open']
    assert len(opened) == 3
    # One object always names the same instance, across a close and a reopen; the other its own
    assert opened[0] == opened[2] == first._instance and opened[1] == second._instance
    assert first._instance != second._instance and len(first._instance) == 32
    # A door to another scope is an object of its own, with its own instance
    assert first.at('@org')._instance not in (first._instance, second._instance)


def test_the_database_arguments_go_out_in_camel_case(gateway):
    db = NodeDatabase('cid')
    db.execute('INSERT', [1], row_mode='array', max_rows=10, timeout=5)
    db.read('SELECT', max_rows=7, timeout=3, generated=True)
    db.explain('SELECT', generated=True)
    db.schema(['t'], refresh=True)
    sent = [arguments for command, arguments in gateway.requests if command != 'door.open']
    assert sent == [
        {
            'correlationId': 'cid',
            'handle': 'h1',
            'sql': 'INSERT',
            'params': [1],
            'rowMode': 'array',
            'maxRows': 10,
            'timeout': 5,
        },
        {
            'correlationId': 'cid',
            'handle': 'h1',
            'sql': 'SELECT',
            'params': [],
            'rowMode': 'object',
            'maxRows': 7,
            'timeout': 3,
            'generated': True,
            'cut': False,
        },
        {'correlationId': 'cid', 'handle': 'h1', 'sql': 'SELECT', 'generated': True},
        {'correlationId': 'cid', 'handle': 'h1', 'tables': ['t'], 'refresh': True},
    ]


def test_the_vector_and_graph_arguments_go_out_in_camel_case(gateway):
    vec = NodeVector('cid')
    vec.search('docs', [1.0], limit=3, filter={'nodeId': 'n'}, min_score=0.5, ef_search=40)
    vec.set_deleted('docs', ['a', 'b'], True)
    vec.delete('docs', ['a'])
    vec.render('docs', 'a')
    gateway.answer('vec.list', {'items': [], 'total': 0, 'after': 'a', 'pathPrefix': '/x'})
    vec.list('docs', after='a', path_prefix='/x')
    graph = NodeGraph('cid')
    graph.query('MATCH (n) RETURN n', {'x': 1}, graph='g', read_only=False, max_rows=5, timeout=2)
    sent = {command: arguments for command, arguments in gateway.requests if command != 'door.open'}
    assert sent['vec.search']['minScore'] == 0.5 and sent['vec.search']['efSearch'] == 40
    assert sent['vec.set_deleted']['objectIds'] == ['a', 'b'] and sent['vec.set_deleted']['deleted'] is True
    assert sent['vec.delete']['objectIds'] == ['a']
    assert sent['vec.render']['objectId'] == 'a'
    assert sent['vec.list']['after'] == 'a' and sent['vec.list']['pathPrefix'] == '/x'
    assert sent['graph.query'] == {
        'correlationId': 'cid',
        'handle': 'h2',
        'cypher': 'MATCH (n) RETURN n',
        'params': {'x': 1},
        'graph': 'g',
        'readOnly': False,
        'maxRows': 5,
        'timeout': 2,
    }
    # Each door opened its own handle, naming its own door
    assert [arguments['door'] for command, arguments in gateway.requests if command == 'door.open'] == [
        'vector',
        'graph',
    ]


def test_a_door_reads_the_binding_at_each_request(gateway):
    binding = ['']
    db = NodeDatabase(lambda: binding[0])
    binding[0] = 'cid-a'
    db.read('SELECT 1')
    assert [arguments['correlationId'] for _, arguments in gateway.requests] == ['cid-a', 'cid-a']


def test_object_ids_refuse_one_string(gateway):
    with pytest.raises(DoorError, match='not one string'):
        NodeVector('cid').delete('docs', 'abc')


def test_list_bodies_come_back_as_lists(gateway):
    gateway.answer('vec.render', {'text': 'one two', 'offset': 0, 'total': 7, 'next': None})
    gateway.answer('graph.graphs', {'graphs': ['rocketride', 'other']})
    gateway.answer('vec.get', {'rows': [{'objectId': 'a', 'content': 'x'}]})
    assert NodeVector('cid').render('docs', 'a') == 'one two'
    # The graph backend answers {graphs: [...]}, never rows
    assert NodeGraph('cid').graphs() == ['rocketride', 'other']
    assert NodeVector('cid').get('docs') == [{'objectId': 'a', 'content': 'x'}]


def test_a_search_names_its_metric_its_exact_retry_and_an_unbounded_limit(gateway):
    # rocketride_vector picked the operator per call and retried exactly below a threshold; None is unbounded
    vec = NodeVector('cid')
    vec.search('docs', [0.5], limit=None, metric='l2', exact_retry_below=0.2)
    vec.keyword('docs', 'x', limit=None)
    vec.get('docs', limit=None)
    sent = {command: arguments for command, arguments in gateway.requests}
    assert sent['vec.search']['metric'] == 'l2' and sent['vec.search']['exactRetryBelow'] == 0.2
    assert sent['vec.search']['limit'] is None
    assert sent['vec.keyword']['limit'] is None and sent['vec.get']['limit'] is None


def test_a_hybrid_search_and_its_keyword_index_reach_the_backend_by_the_names_it_reads(gateway):
    vec = NodeVector('cid')
    vec.ensure('docs', dims=1, keywords=True)
    vec.hybrid('docs', 'invoice totals', [0.5], limit=5, filter={'parents': ['@org']}, min_score=0.6, metric='l2')
    sent = {command: arguments for command, arguments in gateway.requests}
    assert sent['vec.ensure']['keywords'] is True
    hybrid = sent['vec.hybrid']
    assert (hybrid['text'], hybrid['limit'], hybrid['filter'], hybrid['minScore'], hybrid['metric']) == (
        'invoice totals',
        5,
        {'parents': ['@org']},
        0.6,
        'l2',
    )
    assert hybrid['embedding'] == base64.b64encode(struct.pack('<f', 0.5)).decode('ascii')
    # No ranking named: the door's standard one; a named one reaches the backend as it is
    assert hybrid['ranking'] is None
    vec.hybrid('docs', 'invoice totals', [0.5], ranking='catalog')
    assert gateway.requests[-1][1]['ranking'] == 'catalog'


# ==== Scopes =====================================================================

FIVE_DOORS = [NodeState, NodeFiles, NodeDatabase, NodeVector, NodeGraph]


@pytest.mark.parametrize('cls', FIVE_DOORS)
def test_team_org_and_scope_are_at_under_other_spellings(cls):
    door = cls('cid')
    assert door.team is door.at('@team') is door.scope('@team')
    assert door.org is door.at('@org') is door.scope('@org')
    assert door.team.org is door.org and door.org.team is door.team
    assert door.scope('') is door and door.scope(None) is door and door.team.scope('') is door
    assert door.scope('@Development') is door.at('@Development') and door.scope('@Development') is not door.team
    assert isinstance(door.team, cls)
    # Another binding's door hands out its own
    assert cls('other').team is not door.team


@pytest.mark.parametrize('cls', FIVE_DOORS)
@pytest.mark.parametrize('word', ['team', '@team/x', '@a\\b', '@', '=', '=team\\a', 5])
def test_a_bad_word_is_refused_before_anything_is_sent(gateway, cls, word):
    setNodeChannel(None)
    with pytest.raises(DoorError, match='a scope is @me, @team, @org, @<team name> or =team/<team id>'):
        cls('cid').scope(word)
    with pytest.raises(DoorError, match='a scope is'):
        cls('cid').at(word)
    assert gateway.requests == []


@pytest.mark.parametrize('cls', FIVE_DOORS)
@pytest.mark.parametrize(
    'word, refusal',
    [
        ('=user/u1', "the one id a scope word names is a team's"),
        ('=org/o1', "the one id a scope word names is a team's"),
        ('=control/c1', "the one id a scope word names is a team's"),
        ('=team/', 'a team id is =team/<team id>, one id with nothing after it'),
        ('=team/a/b', 'a team id is =team/<team id>, one id with nothing after it'),
        ('=team/..', 'a team id is =team/<team id>, an id that starts with none of @, = or .'),
        ('=team/.x', 'a team id is =team/<team id>, an id that starts with none of @, = or .'),
        ('=team/@x', 'a team id is =team/<team id>, an id that starts with none of @, = or .'),
        ('=team/a\x00b', 'and holds no control character'),
    ],
)
def test_an_eq_word_but_a_team_id_is_refused_before_anything_is_sent(gateway, cls, word, refusal):
    setNodeChannel(None)
    with pytest.raises(DoorError, match=refusal):
        cls('cid').scope(word)
    with pytest.raises(DoorError, match=refusal):
        cls('cid').at(word)
    assert gateway.requests == []


@pytest.mark.parametrize('cls', FIVE_DOORS)
def test_a_team_id_word_is_a_door_of_its_own(cls):
    door = cls('cid')
    assert door.at('=team/t1') is door.scope('=team/t1') and door.at('=team/t1') is not door.team
    assert door.at('=team/t1').at('') is door and isinstance(door.at('=team/t1'), cls)


@pytest.mark.parametrize('cls, op', [(NodeDatabase, 'dialect'), (NodeVector, 'info'), (NodeGraph, 'info')])
def test_a_scoped_door_opens_with_its_word(gateway, cls, op):
    door = cls('cid')
    args = ('docs',) if cls is NodeVector else ()
    getattr(door.team, op)(*args)
    getattr(door.scope('@Development'), op)(*args)
    assert [arguments['scope'] for command, arguments in gateway.requests if command == 'door.open'] == [
        '@team',
        '@Development',
    ]


@pytest.mark.parametrize(
    'cls, door_name, op',
    [(NodeDatabase, 'database', 'dialect'), (NodeVector, 'vector', 'info'), (NodeGraph, 'graph', 'info')],
)
def test_a_team_id_word_reaches_the_open_as_written(gateway, cls, door_name, op):
    # The server judges the id and whether this binding reaches the team; the engine sends the word unchanged
    door = cls('cid')
    args = ('docs',) if cls is NodeVector else ()
    getattr(door.at('=team/t-123'), op)(*args)
    opens = [arguments for command, arguments in gateway.requests if command == 'door.open']
    assert len(opens) == 1
    assert opens[0]['scope'] == '=team/t-123' and opens[0]['door'] == door_name and opens[0]['correlationId'] == 'cid'


@pytest.mark.parametrize('cls, op', [(NodeDatabase, 'dialect'), (NodeVector, 'info'), (NodeGraph, 'info')])
def test_a_person_id_word_opens_nothing(gateway, cls, op):
    # The pair of the test above: =user/ is refused by the engine, before any open is sent
    with pytest.raises(DoorError, match='names an identity no door reaches by id'):
        getattr(cls('cid').at('=user/u1'), op)(*(('docs',) if cls is NodeVector else ()))
    assert gateway.requests == []


def test_a_refused_scope_is_door_refused_and_leaves_no_handle(gateway):
    gateway.answer('door.open', DoorRefused('@Sales: you are not a member of that team'))
    db = NodeDatabase('cid').scope('@Sales')
    with pytest.raises(DoorRefused, match='not a member'):
        db.read('SELECT 1')
    # The next operation tries the open again
    db.read('SELECT 1')
    assert gateway.commands() == [('door.open', None), ('door.open', None), ('db.read', 'h1')]


# ==== Values =====================================================================

VALUES = [
    b'\x00\xffbytes',
    Decimal('1.10'),
    dt.datetime(2026, 12, 4, 10, 30, 15, 123456, tzinfo=dt.timezone.utc),
    dt.datetime(2026, 12, 4, 10, 30),
    dt.date(2026, 12, 4),
    dt.time(10, 30, 15),
    None,
    True,
    3,
    2.5,
    'text',
    [b'a', {'when': dt.date(2026, 1, 2)}],
    {'nested': {'amount': Decimal('-0.001')}},
]


def test_values_are_tagged_going_out_and_restored_coming_back(gateway):
    db = NodeDatabase('cid')
    db.execute('INSERT', VALUES)
    wire = gateway.requests[-1][1]['params']
    assert wire[0] == {'$bytes': base64.b64encode(b'\x00\xffbytes').decode('ascii')}
    assert wire[1] == {'$decimal': '1.10'}
    assert wire[2] == {'$ts': '2026-12-04T10:30:15.123456+00:00'}
    assert wire[4] == {'$date': '2026-12-04'}
    assert wire[5] == {'$time': '10:30:15'}
    assert wire[6:11] == [None, True, 3, 2.5, 'text']
    assert wire[11] == [{'$bytes': 'YQ=='}, {'when': {'$date': '2026-01-02'}}]

    # The server answers the same tags in rows: the node gets its own values back
    gateway.answer('db.read', {'columns': ['v'], 'rows': [wire], 'affectedRows': 0})
    assert db.read('SELECT')['rows'] == [VALUES]


def test_a_trailing_z_reads_as_utc():
    assert doors._decode_value({'$ts': '2026-12-04T10:30:00Z'}) == dt.datetime(
        2026, 12, 4, 10, 30, tzinfo=dt.timezone.utc
    )


def test_graph_params_and_rows_use_the_same_values(gateway):
    graph = NodeGraph('cid')
    gateway.answer('graph.query', {'columns': ['d'], 'rows': [[{'$decimal': '2.50'}]], 'more': True})
    result = graph.query('RETURN $d', {'d': Decimal('2.50')})
    assert gateway.requests[-1][1]['params'] == {'d': {'$decimal': '2.50'}}
    # The reply's more flag passes through: the read was cut at max_rows
    assert result == {'columns': ['d'], 'rows': [[Decimal('2.50')]], 'more': True}


def test_data_that_looks_like_a_tag_stays_data_both_ways(gateway):
    # Failing first: a node's {'$decimal': '1'} parameter went as it was, and the server bound it as a
    # Decimal; a reply's {"$date": "x"} property (the MongoDB export shape) raised a bare ValueError here. Such a
    # dict now travels inside {"$object": ...} both ways, as the server's own codec writes and reads it
    graph = NodeGraph('cid')
    gateway.answer('graph.query', {'columns': ['p'], 'rows': [[{'$object': {'$date': 'x'}}]], 'more': False})
    result = graph.query('RETURN $p', {'p': {'$decimal': '1'}})
    assert gateway.requests[-1][1]['params'] == {'p': {'$object': {'$decimal': '1'}}}
    assert result['rows'] == [[{'$date': 'x'}]]


def test_the_escape_round_trips_exactly_and_leaves_real_tags_and_other_dicts_alone():
    values = [
        {'$date': 'x'},
        {'$time': 5},
        {'$object': {}},
        {'$object': {'$ts': 'now'}},
        {'$date': dt.date(2026, 1, 2)},
        {'a': [{'$bytes': b'\x00'}, {'$decimal': Decimal('2.50')}]},
    ]
    for value in values:
        assert doors._decode_value(json.loads(json.dumps(doors._encode_value(value)))) == value
    assert doors._encode_value({'$date': 'x'}) == {'$object': {'$date': 'x'}}
    assert doors._encode_value({'$date': dt.date(2026, 1, 2)}) == {'$object': {'$date': {'$date': '2026-01-02'}}}
    # The mutation pair: a real tag, a dict of two keys and one whose key is no tag go as they are
    assert doors._encode_value(Decimal('1')) == {'$decimal': '1'}
    assert doors._encode_value({'$date': 'x', 'b': 1}) == {'$date': 'x', 'b': 1}
    assert doors._encode_value({'date': 'x'}) == {'date': 'x'}
    # An unescaped tag key with a value that is not a string was never a tag, and still reads as data
    assert doors._decode_value({'$decimal': 5}) == {'$decimal': 5}
    assert doors._decode_value({'$object': 5}) == {'$object': 5}


# ==== Embeddings =================================================================


def test_embeddings_travel_as_little_endian_float32(gateway):
    class _Array:
        """A numpy array as far as the door can tell: it has tolist."""

        def tolist(self):
            return [0.5, -1.25, 3.0]

    vec = NodeVector('cid')
    vec.upsert('docs', [{'objectId': 'a', 'chunkId': 0, 'content': 'x', 'embedding': [0.5, -1.25, 3.0]}])
    vec.search('docs', _Array())
    vec.search('docs', (x for x in (0.5, -1.25, 3.0)))
    packed = base64.b64encode(struct.pack('<3f', 0.5, -1.25, 3.0)).decode('ascii')
    sent = [arguments for command, arguments in gateway.requests if command != 'door.open']
    assert sent[0]['chunks'] == [{'objectId': 'a', 'chunkId': 0, 'content': 'x', 'embedding': packed}]
    assert sent[1]['embedding'] == packed and sent[2]['embedding'] == packed

    # A returned chunk's embedding is a list of floats again
    gateway.answer('vec.search', {'rows': [{'objectId': 'a', 'embedding': packed, 'score': 0.9}]})
    assert vec.search('docs', [0.5, -1.25, 3.0]) == [{'objectId': 'a', 'embedding': [0.5, -1.25, 3.0], 'score': 0.9}]


def test_an_embedding_of_no_numbers_is_refused_before_sending(gateway):
    with pytest.raises(DoorError, match='list of numbers'):
        NodeVector('cid').search('docs', ['x'])
    assert gateway.requests == []


def test_a_chunk_without_an_embedding_is_sent_as_it_is(gateway):
    NodeVector('cid').upsert('docs', [{'objectId': 'a', 'content': 'x'}])
    assert gateway.requests[-1][1]['chunks'] == [{'objectId': 'a', 'content': 'x'}]


def test_an_upsert_sends_its_model_only_when_given(gateway):
    """The server checks a named model against the collection's, so the door must be able to send it.

    Fails before this change: upsert took no model, and none could be sent.
    """
    vec = NodeVector('cid')
    vec.upsert('docs', [{'objectId': 'a', 'content': 'x'}], model='test-model')
    vec.upsert('docs', [{'objectId': 'b', 'content': 'y'}])
    sent = [arguments for command, arguments in gateway.requests if command == 'vec.upsert']
    assert sent[0]['model'] == 'test-model'
    assert 'model' not in sent[1]


# ==== A lost handle ==============================================================


def _gone(message: str) -> DoorRefused:
    """The refusal the gateway raises for a handle the listener no longer holds: told by its kind."""
    error = DoorRefused(message)
    error.kind = doors.HANDLE_GONE
    return error


def test_a_lost_handle_with_nothing_open_is_reopened_once(gateway):
    gateway.answer('db.read', _gone('the handle h1 is unknown: it closed after 600 s idle'))
    db = NodeDatabase('cid')
    db.read('SELECT 1')
    assert gateway.commands() == [('door.open', None), ('db.read', 'h1'), ('door.open', None), ('db.read', 'h2')]


def test_a_lost_handle_is_reopened_only_once(gateway):
    gone = 'the handle is closed'
    gateway.answer('vec.info', _gone(gone), _gone(gone))
    with pytest.raises(DoorRefused, match='closed'):
        NodeVector('cid').info('docs')
    assert [command for command, _ in gateway.commands()] == ['door.open', 'vec.info', 'door.open', 'vec.info']


def test_a_lost_handle_with_a_transaction_open_is_raised(gateway):
    gateway.answer('db.begin', {'inTransaction': True})
    gateway.answer('db.execute', _gone('the handle h1 is closed after 600 s idle; its transaction was rolled back'))
    db = NodeDatabase('cid')
    db.begin()
    assert db.in_transaction is True
    with pytest.raises(DoorRefused, match='rolled back'):
        db.execute('UPDATE t SET n = 1')
    # Nothing was retried; the door's record has no transaction and the next operation opens a new handle
    assert db.in_transaction is False
    db.read('SELECT 1')
    assert gateway.commands() == [
        ('door.open', None),
        ('db.begin', 'h1'),
        ('db.execute', 'h1'),
        ('door.open', None),
        ('db.read', 'h2'),
    ]


def test_another_refusal_is_not_retried(gateway):
    gateway.answer('db.begin', DoorRefused('the target holds 3 open transactions, the most it may'))
    db = NodeDatabase('cid')
    with pytest.raises(DoorRefused, match='open transactions'):
        db.begin()
    assert gateway.commands() == [('door.open', None), ('db.begin', 'h1')]


# ==== Transactions ===============================================================


def test_in_transaction_follows_the_replies(gateway):
    gateway.answer('db.begin', {'inTransaction': True}, {'inTransaction': True})
    gateway.answer('db.commit', {'inTransaction': False}, DoorQueryError('rolled back', 'aborted_commit'))
    db = NodeDatabase('cid')
    db.begin()
    assert db.in_transaction
    db.commit()
    assert not db.in_transaction
    db.begin()
    with pytest.raises(DoorQueryError) as raised:
        db.commit()
    assert raised.value.kind == 'aborted_commit' and not db.in_transaction


def test_a_query_error_keeps_its_kind_through_pickling():
    error = pickle.loads(pickle.dumps(DoorQueryError('no transaction is open', kind='no_transaction')))
    assert isinstance(error, DoorQueryError) and isinstance(error, DoorError)
    assert error.kind == 'no_transaction' and str(error) == 'no transaction is open'
    assert DoorQueryError('x').kind == 'query'
    assert issubclass(DoorRefused, DoorError)


# ==== close ======================================================================


def test_close_sends_gw_close_once_and_is_idempotent(gateway):
    db = NodeDatabase('cid')
    db.close()
    assert gateway.requests == []
    db.read('SELECT 1')
    db.close()
    db.close()
    assert gateway.commands() == [('door.open', None), ('db.read', 'h1'), ('door.close', 'h1')]
    assert gateway.requests[-1][1] == {'correlationId': 'cid', 'handle': 'h1'}


def test_close_never_raises_and_the_door_reopens_after_it(gateway):
    gateway.answer('door.close', RuntimeError('connection reset'))
    graph = NodeGraph('cid')
    graph.info()
    graph.close()
    graph.info()
    assert gateway.commands()[-2:] == [('door.open', None), ('graph.info', 'h2')]


def test_close_forgets_the_transaction(gateway):
    gateway.answer('db.begin', {'inTransaction': True})
    db = NodeDatabase('cid')
    db.begin()
    db.close()
    assert db.in_transaction is False


# ==== No channel =================================================================


def test_no_channel_is_a_door_error():
    setNodeChannel(None)
    with pytest.raises(DoorError, match='this process has no data channel'):
        NodeDatabase('cid').read('SELECT 1')


def test_a_transport_failure_is_a_door_error(gateway):
    gateway.answer('door.open', ConnectionError('refused'))
    with pytest.raises(DoorError, match='refused'):
        NodeGraph('cid').info()


# ==== endInstance ================================================================


class _Node(IInstanceBase):
    """An instance the way the engine builds one, defining no endInstance."""

    def __init__(self):
        self.instance = SimpleNamespace(traceId=1, caller=None)
        self._caller = {'correlationId': 'cid'}


def test_a_node_without_end_instance_keeps_its_lifecycle():
    # The engine calls endInstance only when the class's differs from the base's: the doors add none,
    # since the server closes a binding's handles when the binding ends
    assert _Node.endInstance is IInstanceBase.endInstance


def test_a_handle_of_an_earlier_binding_is_never_carried_into_the_next(gateway):
    # A pipe serves one binding after another: the server ended the first binding's handle and its
    # transaction, so the next binding opens its own, even with a transaction recorded as open
    binding = ['cid-1']
    gateway.answer('db.begin', {'inTransaction': True})
    db = NodeDatabase(lambda: binding[0])
    db.begin()
    binding[0] = 'cid-2'
    db.read('SELECT 1')
    assert db.in_transaction is False
    opens = [arguments['correlationId'] for command, arguments in gateway.requests if command == 'door.open']
    assert opens == ['cid-1', 'cid-2']
    read = [arguments for command, arguments in gateway.requests if command == 'db.read'][0]
    assert read['correlationId'] == 'cid-2' and read['handle'] == 'h2'


def test_a_refusal_in_other_words_is_not_a_lost_handle(gateway):
    # Only the kind tells a lost handle: a refusal that merely mentions a handle is raised, never retried
    gateway.answer('db.read', DoorRefused('the handle h1 is unknown'))
    with pytest.raises(DoorRefused, match='unknown'):
        NodeDatabase('cid').read('SELECT 1')
    assert gateway.commands() == [('door.open', None), ('db.read', 'h1')]


def test_end_instance_closes_every_handle_door_for_every_scope(gateway):
    node = _Node()
    node.database.read('SELECT 1')
    node.database.team.read('SELECT 1')
    node.vector.org.info('docs')
    node.graph.info()
    node.files.at('@team')  # no handle: nothing to close
    node.endInstance()
    closed = sorted(arguments['handle'] for command, arguments in gateway.requests if command == 'door.close')
    assert closed == ['h1', 'h2', 'h3', 'h4']
    assert node.database is node.database and node.vector is node.vector and node.graph is node.graph


def test_a_node_whose_end_instance_calls_super_closes_its_doors(gateway):
    class _Own(_Node):
        def endInstance(self):
            self.database.execute('DELETE FROM scratch')
            super().endInstance()

    _Own().endInstance()
    assert [command for command, _ in gateway.commands()] == ['door.open', 'db.execute', 'door.close']


def test_a_node_whose_end_instance_skips_super_leaves_the_close_to_the_server(gateway):
    class _Own(_Node):
        def endInstance(self):
            self.database.execute('DELETE FROM scratch')

    _Own().endInstance()
    # No door.close from the node: the server closes the binding's handles when the binding ends
    assert [command for command, _ in gateway.commands()] == ['door.open', 'db.execute']


def test_a_close_failure_never_escapes_end_instance(gateway):
    node = _Node()
    node.graph.info()
    gateway.answer('door.close', RuntimeError('gone'))
    node.endInstance()
    assert gateway.commands()[-1] == ('door.close', 'h1')


def test_the_close_helper_swallows_any_failure(monkeypatch):
    node = _Node()
    door = node.database
    monkeypatch.setattr(door, '_close_every_scope', lambda: (_ for _ in ()).throw(RuntimeError('boom')))
    _close_instance_doors(node)
    _close_instance_doors(object())


def test_render_reads_every_page_into_one_string(gateway):
    # Pages count characters, so one never splits a multi-byte character
    gateway.answer(
        'vec.render',
        {'text': 'abé', 'offset': 0, 'total': 5, 'next': 3},
        {'text': '😀z', 'offset': 3, 'total': 5, 'next': None},
    )
    assert NodeVector('cid').render('docs', 'a') == 'abé😀z'
    offsets = [arguments['offset'] for command, arguments in gateway.requests if command == 'vec.render']
    assert offsets == [0, 3]


def test_render_refuses_a_page_that_does_not_move_forward(gateway):
    gateway.answer('vec.render', {'text': 'a', 'offset': 0, 'total': 9, 'next': 0})
    with pytest.raises(DoorError, match='does not move forward'):
        NodeVector('cid').render('docs', 'a')


def _changed():
    """The vector door's refusal of a page whose object changed since the first page: its kind, as the wire names it."""
    refused = DoorRefused('render: the object changed while it was being read; read it again from its first page')
    refused.kind = 'document_changed'
    return refused


def _render_requests(gateway):
    """Each render request's offset and the version it carried (None: it carried none)."""
    return [
        (arguments['offset'], arguments.get('version', None), 'version' in arguments)
        for command, arguments in gateway.requests
        if command == 'vec.render'
    ]


def test_render_sends_the_first_pages_version_with_every_later_page(gateway):
    gateway.answer(
        'vec.render',
        {'text': 'abc', 'offset': 0, 'total': 8, 'next': 3, 'version': '17.3.42'},
        {'text': 'def', 'offset': 3, 'total': 8, 'next': 6, 'version': '17.3.42'},
        {'text': 'gh', 'offset': 6, 'total': 8, 'next': None, 'version': '17.3.42'},
    )
    assert NodeVector('cid').render('docs', 'a') == 'abcdefgh'
    # The first page asks with no version at all (not a null): a server that knows none reads it as before
    assert _render_requests(gateway) == [(0, None, False), (3, '17.3.42', True), (6, '17.3.42', True)]


def test_render_reads_again_from_the_first_page_when_the_object_changed(gateway):
    gateway.answer(
        'vec.render',
        {'text': 'abc', 'offset': 0, 'total': 6, 'next': 3, 'version': '17.3.42'},
        _changed(),
        {'text': 'XYZ', 'offset': 0, 'total': 9, 'next': 3, 'version': '20.3.57'},
        {'text': 'def', 'offset': 3, 'total': 9, 'next': 6, 'version': '20.3.57'},
        {'text': 'ghi', 'offset': 6, 'total': 9, 'next': None, 'version': '20.3.57'},
    )
    # The new document whole, never the old one's first page joined to it
    assert NodeVector('cid').render('docs', 'a') == 'XYZdefghi'
    assert _render_requests(gateway) == [
        (0, None, False),
        (3, '17.3.42', True),
        (0, None, False),
        (3, '20.3.57', True),
        (6, '20.3.57', True),
    ]


def test_render_gives_up_after_three_reads_that_each_saw_the_object_change(gateway):
    for version in ('1.1.1', '2.1.2', '3.1.3'):
        gateway.answer('vec.render', {'text': 'abc', 'offset': 0, 'total': 6, 'next': 3, 'version': version})
        gateway.answer('vec.render', _changed())
    # A fourth read would have succeeded: it is never asked for
    gateway.answer('vec.render', {'text': 'abcdef', 'offset': 0, 'total': 6, 'next': None, 'version': '4.1.4'})
    with pytest.raises(DoorRefused) as refused:
        NodeVector('cid').render('docs', 'obj-7')
    words = str(refused.value)
    assert "'obj-7'" in words and "'docs'" in words and '3 times' in words and 'read it again later' in words
    assert refused.value.kind == 'document_changed'
    assert [offset for offset, _, _ in _render_requests(gateway)] == [0, 3] * 3


def test_render_raises_any_other_refusal_of_a_later_page_at_once(gateway):
    # The mutation pair: only the changed kind reads again
    gateway.answer(
        'vec.render',
        {'text': 'abc', 'offset': 0, 'total': 6, 'next': 3, 'version': '1.1.1'},
        DoorRefused('render: version must be three whole numbers joined by dots'),
    )
    with pytest.raises(DoorRefused, match='whole numbers'):
        NodeVector('cid').render('docs', 'a')
    assert len(_render_requests(gateway)) == 2


def test_render_from_a_server_that_answers_no_version_reads_as_before(gateway):
    gateway.answer(
        'vec.render',
        {'text': 'abé', 'offset': 0, 'total': 5, 'next': 3},
        {'text': '😀z', 'offset': 3, 'total': 5, 'next': None},
    )
    assert NodeVector('cid').render('docs', 'a') == 'abé😀z'
    assert _render_requests(gateway) == [(0, None, False), (3, None, False)]


def test_keyword_pages_with_an_offset(gateway):
    NodeVector('cid').keyword('docs', 'x', limit=100, offset=200)
    sent = [arguments for command, arguments in gateway.requests if command == 'vec.keyword'][0]
    assert sent['offset'] == 200 and sent['limit'] == 100


# ==== A database cursor ==========================================================


def _cursor_requests(gateway):
    """The cursor requests sent, each with its arguments less the binding and handle."""
    return [
        (command, {k: v for k, v in arguments.items() if k not in ('correlationId', 'handle')})
        for command, arguments in gateway.requests
        if command.startswith('db.cursor_')
    ]


def test_schema_passes_the_keys_through(gateway):
    gateway.answer(
        'db.schema',
        {
            'tables': {'t': [{'name': 'id', 'type': 'INTEGER', 'nullable': False}]},
            'primary_key': {'t': ['id']},
            'foreign_keys': {'t': []},
        },
    )
    assert NodeDatabase('cid').schema() == {
        'tables': {'t': [{'name': 'id', 'type': 'INTEGER', 'nullable': False}]},
        'primary_key': {'t': ['id']},
        'foreign_keys': {'t': []},
    }


# ==== A transaction on a handle door: the database's and the vector's ===========

#: The two doors that hold a transaction, with an operation that runs in it.
TRANSACTION_DOORS = [
    pytest.param(NodeDatabase, 'db', lambda door: door.execute('UPDATE t SET n = 1'), 'db.execute', id='database'),
    pytest.param(
        NodeVector,
        'vec',
        lambda door: door.upsert('docs', [{'objectId': 'a', 'chunkId': 0, 'content': 'x'}]),
        'vec.upsert',
        id='vector',
    ),
]


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
def test_a_lost_answer_to_begin_closes_the_handle_and_no_transaction_is_open(gateway, cls, prefix, work, command):
    # The server may have opened the transaction; the door closes the handle, which rolls it back there
    gateway.answer(f'{prefix}.begin', ConnectionError('connection reset'))
    door = cls('cid')
    with pytest.raises(DoorError, match='no transaction is open') as caught:
        door.begin()
    assert not isinstance(caught.value, (DoorRefused, DoorQueryError))
    assert door.in_transaction is False
    work(door)
    assert gateway.commands() == [
        ('door.open', None),
        (f'{prefix}.begin', 'h1'),
        ('door.close', 'h1'),
        ('door.open', None),
        (command, 'h2'),
    ]


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
def test_a_lost_answer_inside_the_transaction_is_lost_and_the_next_work_is_outside_it(
    gateway, cls, prefix, work, command
):
    # Before this fix the door kept its handle and its record, and the next work ran in a transaction the
    # server may already have rolled back
    gateway.answer(f'{prefix}.begin', {'inTransaction': True})
    gateway.answer(command, TimeoutError('no reply in 30 s'))
    door = cls('cid')
    door.begin()
    with pytest.raises(DoorQueryError) as caught:
        work(door)
    assert caught.value.kind == 'lost' and 'how it' in str(caught.value)
    assert door.in_transaction is False
    work(door)
    assert gateway.commands()[2:] == [(command, 'h1'), ('door.close', 'h1'), ('door.open', None), (command, 'h2')]


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
def test_a_lost_answer_to_commit_says_it_may_have_committed(gateway, cls, prefix, work, command):
    gateway.answer(f'{prefix}.begin', {'inTransaction': True})
    gateway.answer(f'{prefix}.commit', ConnectionError('connection reset'))
    door = cls('cid')
    door.begin()
    with pytest.raises(DoorQueryError) as caught:
        door.commit()
    assert caught.value.kind == 'lost' and 'may have been applied' in str(caught.value)
    assert door.in_transaction is False and ('door.close', 'h1') in gateway.commands()


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
def test_a_lost_answer_outside_a_transaction_keeps_the_handle(gateway, cls, prefix, work, command):
    # The mutation pair: with no transaction there is nothing to end, and the transport error is raised as it is
    gateway.answer(command, ConnectionError('connection reset'))
    door = cls('cid')
    with pytest.raises(DoorError) as caught:
        work(door)
    assert not isinstance(caught.value, DoorQueryError)
    work(door)
    assert gateway.commands() == [('door.open', None), (command, 'h1'), (command, 'h1')]


@pytest.mark.parametrize('sql', ['BEGIN', 'start transaction;', 'BEGIN ISOLATION LEVEL SERIALIZABLE'])
def test_a_lost_answer_to_a_begin_statement_closes_the_handle_as_begin_does(gateway, sql):
    # The server runs a bare BEGIN through execute as its own begin; the door closes the handle as it does for begin()
    gateway.answer('db.execute', ConnectionError('connection reset'))
    db = NodeDatabase('cid')
    with pytest.raises(DoorError, match='no transaction is open'):
        db.execute(sql)
    assert db.in_transaction is False
    db.execute('UPDATE t SET n = 1')
    assert gateway.commands() == [
        ('door.open', None),
        ('db.execute', 'h1'),
        ('door.close', 'h1'),
        ('door.open', None),
        ('db.execute', 'h2'),
    ]


@pytest.mark.parametrize('sql', ['COMMIT', 'end work', 'ROLLBACK -- done', 'abort'])
def test_a_commit_or_rollback_statement_that_ran_ends_the_record_whatever_it_answered(gateway, sql):
    # The server runs a bare COMMIT or ROLLBACK through execute as its own commit or rollback, which ends the
    # transaction whatever it answers
    gateway.answer('db.begin', {'inTransaction': True})
    gateway.answer('db.execute', DoorQueryError('deferred constraint violated', 'query'))
    db = NodeDatabase('cid')
    db.begin()
    with pytest.raises(DoorQueryError):
        db.execute(sql)
    assert db.in_transaction is False


@pytest.mark.parametrize('sql', ['ROLLBACK TO SAVEPOINT s', 'COMMIT AND CHAIN', 'SAVEPOINT s'])
def test_a_statement_that_is_no_bare_end_keeps_the_record_on_a_query_error(gateway, sql):
    # The mutation pair: only a bare COMMIT or ROLLBACK ends the transaction
    gateway.answer('db.begin', {'inTransaction': True})
    gateway.answer('db.execute', DoorQueryError('no such savepoint', 'query'))
    db = NodeDatabase('cid')
    db.begin()
    with pytest.raises(DoorQueryError):
        db.execute(sql)
    assert db.in_transaction is True


@pytest.mark.parametrize('head', ['SELECT', 'COMMIT', 'BEGIN WORK'])
@pytest.mark.full
def test_a_statement_full_of_unclosed_comment_marks_is_read_in_linear_time(gateway, head):
    # The node reads every execute's statement before sending it, with no database timeout around the reading: a
    # literal holding thousands of /* with no */ is read at once, not once per mark (a refused statement is read)
    sql = f"{head} '{'/*a' * 12000}'"
    gateway.answer('db.execute', DoorQueryError('syntax error', 'query'))
    db = NodeDatabase('cid')
    started = time.perf_counter()
    with pytest.raises(DoorQueryError):
        db.execute(sql)
    assert time.perf_counter() - started < 0.25
    assert db.in_transaction is False


@pytest.mark.parametrize('dialect, ends', [('postgresql', True), ('sqlite', False)])
def test_a_commit_around_a_nested_comment_is_read_as_the_dialect_reads_it(gateway, dialect, ends):
    # PostgreSQL's block comments nest, so the server runs this as a bare COMMIT there, ending the transaction even
    # when the commit is refused; SQLite's end at the first */, leaving "a */" after the COMMIT: no bare commit
    from ai.common.database.statements import parse_statement, transaction_verb

    sql = 'COMMIT /* a /* b */ a */'
    assert (transaction_verb(parse_statement(sql, dialect)) == 'commit') is ends
    gateway.answer('door.open', {'handle': 'h1', 'dialect': dialect})
    gateway.answer('db.begin', {'inTransaction': True})
    gateway.answer('db.execute', DoorQueryError('deferred constraint violated', 'query'))
    db = NodeDatabase('cid')
    db.begin()
    with pytest.raises(DoorQueryError):
        db.execute(sql)
    assert db.in_transaction is not ends


def test_a_first_statement_is_read_in_the_dialect_its_open_answered(gateway):
    # The door's first operation opens the handle, so the statement is read after the open has named the dialect:
    # on SQLite this is a bare BEGIN (its comment ends at the first */), and a lost answer closes the handle
    from ai.common.database.statements import parse_statement, transaction_verb

    sql = 'BEGIN /* a /* b */'
    assert transaction_verb(parse_statement(sql, 'sqlite')) == 'begin'
    gateway.answer('door.open', {'handle': 'h1', 'dialect': 'sqlite'})
    gateway.answer('db.execute', ConnectionError('connection reset'))
    db = NodeDatabase('cid')
    with pytest.raises(DoorError, match='no transaction is open'):
        db.execute(sql)
    assert gateway.commands() == [('door.open', None), ('db.execute', 'h1'), ('door.close', 'h1')]


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
def test_a_refusal_inside_the_transaction_keeps_the_handle_and_the_record(gateway, cls, prefix, work, command):
    gateway.answer(f'{prefix}.begin', {'inTransaction': True})
    gateway.answer(command, DoorRefused('this collection exists with other dims'))
    door = cls('cid')
    door.begin()
    with pytest.raises(DoorRefused):
        work(door)
    assert door.in_transaction is True and ('door.close', 'h1') not in gateway.commands()


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
def test_aborted_keeps_the_transaction_and_its_end_clears_it(gateway, cls, prefix, work, command):
    # An aborted transaction is still open on the server and must be rolled back
    gateway.answer(f'{prefix}.begin', {'inTransaction': True}, {'inTransaction': True}, {'inTransaction': True})
    gateway.answer(
        command,
        DoorQueryError('the statement ran past its timeout and aborted the transaction', 'aborted'),
        DoorQueryError('aborted', 'aborted'),
        DoorQueryError('aborted', 'aborted'),
    )
    gateway.answer(f'{prefix}.commit', DoorQueryError('rolled back; nothing committed', 'aborted_commit'))
    gateway.answer(f'{prefix}.rollback', {'inTransaction': False})
    door = cls('cid')
    door.begin()
    with pytest.raises(DoorQueryError):
        work(door)
    assert door.in_transaction is True
    with pytest.raises(DoorQueryError) as caught:
        door.commit()
    assert caught.value.kind == 'aborted_commit' and door.in_transaction is False
    # A rollback clears it as well
    door.begin()
    with pytest.raises(DoorQueryError):
        work(door)
    door.rollback()
    assert door.in_transaction is False
    # And a commit clears it whatever its failure's kind: the server ends the transaction either way
    gateway.answer(f'{prefix}.commit', DoorQueryError('deferred constraint failed', 'query'))
    door.begin()
    with pytest.raises(DoorQueryError):
        work(door)
    with pytest.raises(DoorQueryError):
        door.commit()
    assert door.in_transaction is False


@pytest.mark.parametrize('kind', ['aborted_commit', 'not_committed', 'lost', 'no_transaction', 'no_transaction_work'])
def test_the_kinds_that_end_the_transaction_clear_the_vector_doors_record(gateway, kind):
    gateway.answer('vec.begin', {'inTransaction': True})
    gateway.answer('vec.upsert', DoorQueryError('ended', kind))
    vec = NodeVector('cid')
    vec.begin()
    with pytest.raises(DoorQueryError):
        vec.upsert('docs', [])
    assert vec.in_transaction is False


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
@pytest.mark.parametrize('ending', ['commit', 'rollback'])
def test_a_busy_commit_or_rollback_ends_nothing_and_the_next_work_names_the_same_handle(
    gateway, cls, prefix, work, command, ending
):
    # Failing first: busy means the request waited out its turn and never ran. The door cleared its
    # record on any commit or rollback failure, so the next work ran outside the transaction the server still held
    gateway.answer(f'{prefix}.begin', {'inTransaction': True})
    gateway.answer(f'{prefix}.{ending}', DoorQueryError('every worker was busy; it never ran', 'busy'))
    door = cls('cid')
    door.begin()
    with pytest.raises(DoorQueryError) as caught:
        getattr(door, ending)()
    assert caught.value.kind == 'busy'
    assert door.in_transaction is True
    work(door)
    assert gateway.commands() == [
        ('door.open', None),
        (f'{prefix}.begin', 'h1'),
        (f'{prefix}.{ending}', 'h1'),
        (command, 'h1'),
    ]
    assert ('door.close', 'h1') not in gateway.commands()


@pytest.mark.parametrize('cls, prefix, work, command', TRANSACTION_DOORS)
def test_busy_on_work_inside_the_transaction_keeps_the_record_and_the_handle(gateway, cls, prefix, work, command):
    gateway.answer(f'{prefix}.begin', {'inTransaction': True})
    gateway.answer(command, DoorQueryError('every worker was busy; it never ran', 'busy'))
    door = cls('cid')
    door.begin()
    with pytest.raises(DoorQueryError):
        work(door)
    assert door.in_transaction is True
    # The mutation pair: a commit that ran and failed (any kind but busy) ends the transaction on the server
    gateway.answer(f'{prefix}.commit', DoorQueryError('deferred constraint failed', 'query'))
    with pytest.raises(DoorQueryError):
        door.commit()
    assert door.in_transaction is False


def test_busy_on_the_graph_door_keeps_its_handle(gateway):
    # On every door: the graph door has no transaction, and busy forgets nothing either
    gateway.answer('graph.query', DoorQueryError('every worker was busy; it never ran', 'busy'))
    graph = NodeGraph('cid')
    with pytest.raises(DoorQueryError):
        graph.query('RETURN 1')
    graph.query('RETURN 1')
    assert gateway.commands() == [('door.open', None), ('graph.query', 'h1'), ('graph.query', 'h1')]


def test_a_vector_handle_carried_into_another_binding_is_forgotten_with_its_transaction(gateway):
    binding = ['cid-1']
    gateway.answer('vec.begin', {'inTransaction': True})
    vec = NodeVector(lambda: binding[0])
    vec.begin()
    assert vec.in_transaction is True
    binding[0] = 'cid-2'
    vec.info('docs')
    assert vec.in_transaction is False
    assert [arguments['correlationId'] for command, arguments in gateway.requests if command == 'door.open'] == [
        'cid-1',
        'cid-2',
    ]


# ==== The vector and graph replies' shapes ======================================


def test_paths_returns_the_servers_paths_map(gateway):
    # The reply is {paths: {...}}; the node's objdir reads {parent: objectId}
    gateway.answer('vec.paths', {'paths': {'/a': 'o1', '': 'o2'}})
    assert NodeVector('cid').paths('docs') == {'/a': 'o1', '': 'o2'}


def test_a_null_offset_is_zero(gateway):
    # rocketride_vector took offset None as 0; int(None) raised TypeError
    vec = NodeVector('cid')
    vec.get('docs', offset=None)
    vec.keyword('docs', 'x', offset=None)
    vec.list('docs', offset=None)
    vec.paths('docs', offset=None)
    offsets = [arguments['offset'] for command, arguments in gateway.requests if command != 'door.open']
    assert offsets == [0, 0, 0, 0]


def test_chunks_come_without_embeddings_unless_asked(gateway):
    # The cap counts what is sent, and the node throws embeddings away
    vec = NodeVector('cid')
    vec.search('docs', [1.0])
    vec.keyword('docs', 'x')
    vec.get('docs')
    vec.search('docs', [1.0], with_embeddings=True)
    vec.keyword('docs', 'x', with_embeddings=True)
    vec.get('docs', with_embeddings=True)
    flags = [arguments['withEmbeddings'] for command, arguments in gateway.requests if command != 'door.open']
    assert flags == [False, False, False, True, True, True]


def test_info_counts_only_when_asked_and_answers_the_body(gateway):
    gateway.answer('vec.info', {'exists': True, 'dims': 3, 'model': 'm', 'setupRows': 1}, {'count': 7})
    vec = NodeVector('cid')
    assert vec.info('docs') == {'exists': True, 'dims': 3, 'model': 'm', 'setupRows': 1}
    assert vec.info('docs', count=True) == {'count': 7}
    counts = [arguments['count'] for command, arguments in gateway.requests if command == 'vec.info']
    assert counts == [False, True]


@pytest.fixture
def warned(monkeypatch):
    """The warnings the doors gave the pipeline (rocketlib's warning())."""
    given = []
    monkeypatch.setattr(doors, '_warning', given.append)
    return given


def test_a_graph_replys_warnings_reach_the_pipeline_once_per_door(gateway, warned):
    # rocketride_graph warned the pipeline of an AGE version without rules of its own
    text = 'no Cypher rules for Apache AGE 9.9.9; using the strict AGE 1.5.0 rules'
    gateway.answer('graph.info', {'engine': 'age', 'version': '9.9.9', 'warnings': [text]})
    gateway.answer('graph.info', {'engine': 'age', 'version': '9.9.9', 'warnings': [text]})
    gateway.answer('graph.query', {'columns': [], 'rows': [], 'more': False, 'warnings': [text]})
    graph = NodeGraph('cid')
    graph.info()
    graph.info()
    graph.query('MATCH (n) RETURN n')
    assert warned == [text]
    # Another door (another scope) gives it once of its own
    gateway.answer('graph.info', {'engine': 'age', 'version': '9.9.9', 'warnings': [text]})
    graph.team.info()
    assert warned == [text, text]


def test_a_reply_without_warnings_gives_none(gateway, warned):
    gateway.answer('graph.info', {'engine': 'age', 'version': '1.5.0'})
    NodeGraph('cid').info()
    assert warned == []


# ==== Loopback: rocketlib against the REAL backends ===============================
#
# door_request runs in this process: door.open builds the real backend for the door (DatabaseBackend and
# VectorBackend on SQLite files in tmp_path, GraphBackend on a stand-in psycopg2 connection), every operation is
# its call(), and the failures map as the doors service and the client map them. So every door method is read
# against the body the backend really answers, not a hand-written one.

#: The AGE version the stand-in database reports: one without Cypher rules of its own, so it warns.
AGE_VERSION = '9.9.9'

#: A read the graph stand-in answers with two rows.
GRAPH_READ = 'MATCH (n:Person) RETURN n.name AS name'


class _AgeCursor:
    """A psycopg2 cursor on the stand-in AGE database: answers each statement from the connection's rules."""

    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, stmt, binds=None):
        text = stmt if isinstance(stmt, str) else repr(stmt)
        rows = self.conn.answer(text, binds)
        self.description, self._rows = (None, []) if rows is None else ([('c',)], list(rows))

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def fetchmany(self, size):
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows

    def close(self):
        pass


class _AgeConnection:
    """A psycopg2 connection to PostgreSQL with AGE, as far as the graph backend reads one."""

    def __init__(self):
        self.graphs = set()
        self.closed = 0
        self.autocommit = True

    def cursor(self, name=None):
        return _AgeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = 1

    def answer(self, text, binds):
        """The rows a statement returns: the AGE version, the graphs created, two names for every Cypher read."""
        if 'extversion' in text:
            return [(AGE_VERSION,)]
        if 'create_graph' in text:
            self.graphs.add(binds[0])
            return None
        if 'ag_catalog.ag_label' in text:
            return []
        if 'ag_catalog.ag_graph WHERE name' in text:
            return [(1,)] if binds[0] in self.graphs else []
        if 'ag_catalog.ag_graph ORDER BY name' in text:
            return [(name,) for name in sorted(self.graphs)]
        # The graph backend sends each statement after its time bound (SET LOCAL statement_timeout = <ms>; ...)
        if 'cypher(' in text and 'EXPLAIN ' not in text:
            return [('"Ann"',), ('"Bob"',)]
        return None


class _Loopback:
    """A gateway whose door_request runs the real backends, mapping failures as the listener and the client do."""

    def __init__(self, tmp_path, monkeypatch):
        from ai.doors import graph as graph_backend
        from ai.doors.backend import DoorQueryFailure, DoorRefusal, Target

        from ai.doors.database import DatabaseBackend
        from ai.doors.vector import VectorBackend

        self._refusal, self._failure = DoorRefusal, DoorQueryFailure
        self.requests = []
        self.handles = {}
        self._opened = 0
        self.age = _AgeConnection()
        monkeypatch.setattr(graph_backend, '_driver_connect', lambda dsn, **kwargs: self.age)
        graph_backend.SCHEMAS.clear()

        def sqlite(name):
            path = tmp_path / name
            return Target(
                key=str(path),
                kind='user',
                owner_id='u1',
                org_id='o1',
                dialect='sqlite',
                url=f'sqlite:///{path.as_posix()}',
            )

        postgres = Target(
            key='o1',
            kind='org',
            owner_id='o1',
            org_id='o1',
            dialect='postgresql',
            url='postgresql://u:p@db.example/tenant',
        )
        self._build = {
            'database': lambda: DatabaseBackend(sqlite('user-db.sqlite')),
            'vector': lambda: VectorBackend(sqlite('user-vec.sqlite')),
            'graph': lambda: graph_backend.GraphBackend(postgres),
        }

    def door_request(self, command, arguments, data=None):
        self.requests.append((command, dict(arguments)))
        args = {key: value for key, value in arguments.items() if key not in ('correlationId', 'handle')}
        try:
            if command == 'door.open':
                backend = self._build[args['door']]()
                self._opened += 1
                handle = f'h{self._opened}'
                self.handles[handle] = backend
                return {'handle': handle, 'dialect': backend.dialect}, None
            if command == 'door.close':
                backend = self.handles.pop(arguments['handle'], None)
                if backend is not None:
                    backend.close()
                return {}, None
            op = command.split('.', 1)[1]
            body, payload = self.handles[arguments['handle']].call(op, args, data)
            return json.loads(json.dumps(body)), payload
        except self._refusal as e:
            refused = DoorRefused(str(e))
            if getattr(e, 'kind', None):
                refused.kind = e.kind
            raise refused from None
        except self._failure as e:
            raise DoorQueryError(str(e), e.kind) from None
        except ValueError as e:
            raise DoorRefused(f'{command}: {e}') from None

    def close(self):
        for backend in self.handles.values():
            backend.close()
        self.handles.clear()


@pytest.fixture
def loopback(tmp_path, monkeypatch):
    """Install the loopback gateway; every backend it built is closed after."""
    gateway = _Loopback(tmp_path, monkeypatch)
    # Read at each request, so a test may stand in front of the gateway's own door_request
    setNodeChannel(lambda command, arguments, data=None: gateway.door_request(command, arguments, data))
    yield gateway
    setNodeChannel(None)
    gateway.close()


def test_loopback_database_every_method_on_the_real_backend(loopback):
    db = NodeDatabase('cid')
    assert db.dialect() == 'sqlite'
    db.execute('CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)')
    assert db.execute('INSERT INTO notes (id, body) VALUES ($1, $2)', [1, 'hi']) == {
        'columns': [],
        'rows': [],
        'affected_rows': 1,
    }
    assert db.read('SELECT id, body FROM notes')['rows'] == [{'id': 1, 'body': 'hi'}]
    assert db.read('SELECT id FROM notes', row_mode='array') == {'columns': ['id'], 'rows': [[1]], 'affected_rows': 0}
    assert db.explain('SELECT * FROM notes') == {'valid': True, 'error': None}
    assert db.explain('SELECT * FROM missing')['valid'] is False
    schema = db.schema(['notes'], refresh=True)
    assert [column['name'] for column in schema['tables']['notes']] == ['id', 'body']
    assert schema['primary_key'] == {'notes': ['id']} and schema['foreign_keys'] == {'notes': []}
    # A transaction, rolled back and committed
    db.begin()
    assert db.in_transaction is True
    db.execute("INSERT INTO notes VALUES (2, 'gone')")
    db.rollback()
    assert db.in_transaction is False
    db.begin()
    db.execute("INSERT INTO notes VALUES (3, 'kept')")
    db.commit()
    assert db.in_transaction is False
    assert db.read('SELECT id FROM notes ORDER BY id')['rows'] == [{'id': 1}, {'id': 3}]
    db.close()
    assert loopback.handles == {}


def test_loopback_database_refuses_a_chain_and_transaction_control(loopback):
    # As the node sees it: a refusal naming the rule, before anything runs
    db = NodeDatabase('cid')
    db.execute('CREATE TABLE t (n INTEGER)')
    with pytest.raises(DoorRefused, match='exactly one'):
        db.execute('INSERT INTO t VALUES (1); DELETE FROM t')
    with pytest.raises(DoorRefused, match='end or open a transaction'):
        db.read('COMMIT')
    assert db.read('SELECT count(*) AS n FROM t')['rows'] == [{'n': 0}]


def test_loopback_a_timeout_in_the_transaction_ends_it_and_nothing_of_it_is_committed(loopback):
    # End to end on SQLite: a statement stopped for time inside the transaction rolls the whole transaction back,
    # the node is told so (not_committed), and what it sends next is refused until it acknowledges that: a
    # statement run then would be outside the transaction and saved by itself
    db = NodeDatabase('cid')
    db.execute('CREATE TABLE t (n INTEGER)')
    db.begin()
    db.execute('INSERT INTO t VALUES (1)')
    endless = 'INSERT INTO t WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT x FROM c'
    with pytest.raises(DoorQueryError) as caught:
        db.execute(endless, timeout=0.3)
    assert caught.value.kind == 'not_committed' and db.in_transaction is False
    with pytest.raises(DoorQueryError) as later:
        db.execute('INSERT INTO t VALUES (2)')
    assert later.value.kind == 'aborted' and db.in_transaction is False
    # The commit is the acknowledgment, and says nothing was committed; the door works again after it
    with pytest.raises(DoorQueryError) as commit:
        db.commit()
    assert commit.value.kind == 'aborted_commit' and db.in_transaction is False
    assert db.read('SELECT count(*) AS n FROM t')['rows'] == [{'n': 0}]
    with pytest.raises(DoorQueryError) as again:
        db.commit()
    assert again.value.kind == 'no_transaction' and db.in_transaction is False


def test_loopback_a_statement_sqlite_rolled_the_transaction_back_with_ends_the_nodes_record_too(loopback):
    # SQLite's INSERT OR ROLLBACK ends the whole transaction with the failed statement. The node's record of the
    # transaction follows the server's: none is open, so begin opens a new one there (and acknowledges the end),
    # and a generated read reaches the server, which refuses it until the end is acknowledged
    from ai.common.database.door_session import DoorSqlSession
    from ai.common.database.db_connection import TransactionAbortedError, TransactionNotCommittedError

    db = NodeDatabase('cid')
    session = DoorSqlSession(db, name='user')
    db.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)')
    session.begin()
    session.execute("INSERT INTO t VALUES (1, 'a')", None, 'object', 10)
    with pytest.raises(TransactionNotCommittedError) as caught:
        session.execute("INSERT OR ROLLBACK INTO t VALUES (1, 'dup')", None, 'object', 10)
    # The database's own words travel with the end of the transaction
    assert 'UNIQUE' in str(caught.value) and 'rolled back the whole transaction' in str(caught.value)
    assert db.in_transaction is False and session.in_transaction is False
    with pytest.raises(TransactionAbortedError, match='ended in a failure'):
        session.read('SELECT count(*) AS n FROM t')
    # begin acknowledges the end and opens a new transaction, which commits as any other
    session.begin()
    assert db.in_transaction is True
    session.execute("INSERT INTO t VALUES (2, 'b')", None, 'object', 10)
    session.finish(commit=True)
    assert session.read('SELECT id FROM t') == [{'id': 2}]


def _chunk(object_id, chunk_id, content, embedding, parent):
    return {
        'objectId': object_id,
        'chunkId': chunk_id,
        'content': content,
        'embedding': embedding,
        'parent': parent,
        'nodeId': 'n1',
        'permissionId': 1,
        'isTable': False,
        'tableId': 0,
    }


def test_loopback_vector_every_method_on_the_real_backend(loopback):
    vec = NodeVector('cid')
    created = vec.ensure('docs', dims=3, model='m')
    assert created['created'] is True and created['dims'] == 3 and created['model'] == 'm'
    chunks = [
        _chunk('a', 0, 'apple ', [1.0, 0.0, 0.0], '/p'),
        _chunk('a', 1, 'pie', [0.9, 0.1, 0.0], '/p'),
        _chunk('b', 0, 'banana', [0.0, 1.0, 0.0], '/q'),
    ]
    assert vec.upsert('docs', chunks)['written'] == 3
    info = vec.info('docs')
    assert info['exists'] is True and info['dims'] == 3 and info['model'] == 'm' and 'count' not in info
    # COUNT(*): the three chunks and the control row
    assert vec.info('docs', count=True)['count'] == 4
    hits = vec.search('docs', [1.0, 0.0, 0.0], limit=2)
    assert hits[0]['objectId'] == 'a' and 'score' in hits[0] and 'embedding' not in hits[0]
    nearest = vec.search('docs', [1.0, 0.0, 0.0], limit=1, with_embeddings=True)
    assert nearest[0]['embedding'] == pytest.approx([1.0, 0.0, 0.0])
    assert {chunk['objectId'] for chunk in vec.keyword('docs', 'banana')} == {'b'}
    got = vec.get('docs', offset=None)
    assert {chunk['objectId'] for chunk in got} == {'a', 'b'} and all('embedding' not in chunk for chunk in got)
    # The node gets {parent: objectId}
    assert vec.paths('docs') == {'/p': 'a', '/q': 'b'}
    assert vec.list('docs')['total'] == 2
    rendered = vec.render('docs', 'a')
    assert 'apple' in rendered and 'pie' in rendered
    assert vec.set_deleted('docs', ['b'], True) == {'updated': 1}
    assert vec.delete('docs', ['a']) == {'deleted': 2}
    vec.drop('docs')
    assert vec.info('docs')['exists'] is False
    vec.close()
    assert loopback.handles == {}


def test_loopback_render_never_joins_two_versions_of_an_object(loopback, monkeypatch):
    # The real backend, pages of three characters: another writer replaces the object after the first page is read.
    # Failing first: the second and third pages came from the new rows, joined to the old first page ('abcXYZrst')
    from ai.doors import vector

    monkeypatch.setattr(vector, 'RENDER_PAGE_CHARS', 3)
    vec, writer = NodeVector('cid'), NodeVector('cid')
    vec.ensure('docs', dims=3)
    vec.upsert('docs', [_chunk('a', i, text, [1.0, 0.0, 0.0], '/p') for i, text in enumerate(['abc', 'def', 'ghi'])])
    real = loopback.door_request
    pages = []

    def door_request(command, arguments, data=None):
        if command == 'vec.render':
            # Recorded as asked: a refused page raises out of the real request
            pages.append((arguments['offset'], arguments.get('version')))
        answer = real(command, arguments, data)
        if command == 'vec.render' and len(pages) == 1:
            writer.delete('docs', ['a'])
            writer.upsert(
                'docs',
                [_chunk('a', i, text, [1.0, 0.0, 0.0], '/p') for i, text in enumerate(['uvw', 'XYZ', 'rst'])],
            )
        return answer

    monkeypatch.setattr(loopback, 'door_request', door_request)
    assert vec.render('docs', 'a') == 'uvwXYZrst'
    # The first read: its first page, then its second refused; the second read: three pages of the new version
    old, new = pages[1][1], pages[3][1]
    assert [offset for offset, _ in pages] == [0, 3, 0, 3, 6]
    assert pages[0][1] is None and pages[2][1] is None and old is not None and new is not None and old != new
    assert pages[4][1] == new
    writer.close()
    vec.close()


def test_loopback_vector_transaction_spans_a_sliced_upsert(loopback):
    vec = NodeVector('cid')
    vec.ensure('docs', dims=3)
    vec.begin()
    assert vec.in_transaction is True
    vec.upsert('docs', [_chunk('a', 0, 'one', [1.0, 0.0, 0.0], '/p')])
    vec.upsert('docs', [_chunk('b', 0, 'two', [0.0, 1.0, 0.0], '/p')])
    vec.rollback()
    assert vec.in_transaction is False and vec.get('docs') == []
    vec.begin()
    vec.upsert('docs', [_chunk('a', 0, 'one', [1.0, 0.0, 0.0], '/p')])
    vec.upsert('docs', [_chunk('b', 0, 'two', [0.0, 1.0, 0.0], '/p')])
    vec.commit()
    assert vec.in_transaction is False
    assert {chunk['objectId'] for chunk in vec.get('docs')} == {'a', 'b'}


def test_loopback_graph_every_method_on_the_real_backend(loopback, warned):
    from ai.doors import graph as graph_backend

    graph = NodeGraph('cid')
    assert graph.ensure('g1') == {'created': True}
    assert graph.ensure('g1') == {'created': False}
    # The backend's {graphs: [...]}
    assert graph.graphs() == ['g1']
    info = graph.info()
    assert info['engine'] == 'age' and info['version'] == AGE_VERSION
    # A read cut at its cap says so; a read under it does not
    assert graph.query(GRAPH_READ, graph='g1', max_rows=1) == {
        'columns': ['name'],
        'rows': [{'name': 'Ann'}],
        'more': True,
    }
    assert graph.query(GRAPH_READ, graph='g1') == {
        'columns': ['name'],
        'rows': [{'name': 'Ann'}, {'name': 'Bob'}],
        'more': False,
    }
    assert graph.explain(GRAPH_READ, graph='g1') == {'valid': True, 'error': None}
    assert graph.schema('g1') == {'nodes': {}, 'edges': []}
    # Info and the first query both carried the version warning; the pipeline got it once
    expected = graph_backend.AGE_VERSION_WARNING.format(version=AGE_VERSION, default=graph_backend.DEFAULT_AGE_VERSION)
    assert warned == [expected]
    graph.close()
    assert loopback.handles == {}
