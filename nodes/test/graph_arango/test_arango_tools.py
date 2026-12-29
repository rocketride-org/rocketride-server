# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The ArangoDB node answers every real question, and serves the ``dialect`` and ``execute`` tools the SDKs call.

The node is loaded with the real ``rocketlib``, ``Question`` and ``QuestionType``;
only its IGlobal is a fake that records the database calls. The node's older
tests stubbed ``QuestionType`` with ``DIALECT`` and ``EXECUTE`` members, which
the real enum does not have, so they could not see that the lane handler's
first comparison raised ``AttributeError`` and failed every question.

``client.database.dialect()`` and ``client.database.query()`` (Python and
TypeScript) reach a database node by the tool calls ``dialect`` and
``execute``. The node had neither, so both SDK calls failed against it.

Before this change:
  - every question test fails with ``AttributeError: DIALECT``;
  - every tool test fails with ``AttributeError``: the node has no ``dialect``
    or ``execute`` method.
"""

from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

from ai.common.schema import Answer, Question, QuestionType

#: The read-only query the fake LLM answers every question with.
_AQL = 'FOR u IN users LIMIT 5 RETURN u'

#: What the fake database answers a read with.
_ROWS = [{'name': 'Alice'}]


class _Global:
    """The node's IGlobal as the instance sees it: the execute gate, the schema, and recording query hooks."""

    def __init__(self, *, allow_execute: bool = False) -> None:
        """Hold the node's execute gate and the database calls made."""
        self.allow_execute = allow_execute
        self.database = '_system'
        self.graph_schema = {'collections': {}, 'graphs': [], 'views': []}
        self.calls: List[Tuple[str, str, Dict[str, Any]]] = []

    def _validate_query(self, aql: str) -> Tuple[bool, str]:
        """Approve the query as read-only, as EXPLAIN would."""
        self.calls.append(('_validate_query', aql, {}))
        return True, ''

    def _run_query(self, aql: str, bind_vars=None, *, max_rows: int) -> List[Dict]:
        """Answer a read with the fake rows."""
        self.calls.append(('_run_query', aql, {'max_rows': max_rows}))
        return list(_ROWS)

    def _run_query_raw(self, aql: str, *, max_rows: int) -> Dict[str, Any]:
        """Answer a raw statement as a write that returned no rows."""
        self.calls.append(('_run_query_raw', aql, {'max_rows': max_rows}))
        return {'rows': [{'a': 1}], 'affected_rows': 0}

    @property
    def names(self) -> List[str]:
        """The hooks called, in order."""
        return [name for name, _aql, _kwargs in self.calls]


class _Lanes:
    """The engine side of an instance: the wired lanes, and the LLM the node asks."""

    def __init__(self) -> None:
        """Wire every lane the node writes."""
        self.text: List[Any] = []
        self.tables: List[Any] = []
        self.answers: List[Any] = []
        self.asks: List[Any] = []

    def getListeners(self):
        """Every output lane is wired."""
        return ['text', 'table', 'answers']

    def writeText(self, value):
        """Record a text write."""
        self.text.append(value)

    def writeTable(self, value):
        """Record a table write."""
        self.tables.append(value)

    def writeAnswers(self, answer):
        """Record an answer write."""
        self.answers.append(answer)

    def invoke(self, request):
        """Answer the LLM ask with a valid read-only query."""
        self.asks.append(request)
        reply = Answer(expectJson=True)
        reply.setAnswer({'isValid': 'true', 'query': _AQL})
        return reply


@pytest.fixture
def node(monkeypatch):
    """The node's IInstance module, with its requirements present (the install is not run)."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args, **_kwargs: None))
    return importlib.import_module('nodes.graph_arango.IInstance')


def _make(node, glb: _Global, **settings):
    """An instance over ``glb``, with the call's settings (``settings`` overrides them) and the engine fakes."""
    inst = node.IInstance.__new__(node.IInstance)
    inst.IGlobal = glb
    inst._settings = {'db_description': '', 'max_attempts': 2, 'max_execute_rows': 100, **settings}
    inst.instance = _Lanes()
    return inst


# ---------------------------------------------------------------------------
# The questions lane: every real question type takes the natural-language path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('kind', list(QuestionType))
def test_every_real_question_type_takes_the_natural_language_path(node, kind):
    """A real ``Question`` of each real ``QuestionType`` is translated, validated and run, never dispatched on its type.

    Before: the handler compared ``question.type`` with ``QuestionType.DIALECT``, which the enum does not have,
    so every question raised ``AttributeError``. With execute enabled, a question still never runs raw.
    """
    glb = _Global(allow_execute=True)
    inst = _make(node, glb)
    question = Question(type=kind)
    question.addQuestion('show me the users')

    inst.writeQuestions(question)

    assert len(inst.instance.asks) == 1
    assert glb.names == ['_validate_query', '_run_query']
    assert glb.calls[1][1] == _AQL
    assert inst.instance.text == [str(_ROWS)]
    assert len(inst.instance.tables) == 1
    assert len(inst.instance.answers) == 1


# ---------------------------------------------------------------------------
# The tools the SDKs call
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('name', ['dialect', 'execute'])
def test_the_sdk_tools_are_registered(node, name):
    """Before: AttributeError, the node had neither method, so the SDKs' tool calls found no tool."""
    assert hasattr(getattr(node.IInstance, name), '__tool_meta__')


@pytest.mark.parametrize('args', [{}, None])
def test_dialect_answers_arango(node, args):
    """``client.database.dialect()`` reads ``dialect`` from this answer."""
    assert _make(node, _Global()).dialect(args) == {'dialect': 'arango'}


def test_execute_is_refused_while_allow_execute_is_off(node):
    """The node's setting is off by default: the call is refused in words and nothing runs."""
    glb = _Global(allow_execute=False)
    with pytest.raises(ValueError, match='execute tool is disabled for this node'):
        _make(node, glb).execute({'query': 'REMOVE {_key: "1"} IN users'})
    assert glb.calls == []


def test_a_calls_settings_cannot_turn_execute_on(node):
    """The gate is the node's (the IGlobal's), never the call's: settings that say allow_execute=true run nothing."""
    glb = _Global(allow_execute=False)
    inst = _make(node, glb, allow_execute=True)
    with pytest.raises(ValueError, match='disabled'):
        inst.execute({'query': 'REMOVE {_key: "1"} IN users'})
    assert glb.calls == []


def test_execute_runs_the_raw_statement_when_allow_execute_is_on(node):
    """The statement goes to ``_run_query_raw`` unchanged, past the read-only gate, and its result comes back."""
    glb = _Global(allow_execute=True)
    out = _make(node, glb).execute({'query': 'INSERT {a: 1} INTO users RETURN NEW'})

    assert out == {'rows': [{'a': 1}], 'affected_rows': 0}
    assert glb.names == ['_run_query_raw']
    assert glb.calls[0][1] == 'INSERT {a: 1} INTO users RETURN NEW'


def test_execute_takes_the_sql_key_the_sdks_send(node):
    """``client.database.query`` sends the statement as ``sql``; the node runs it the same way."""
    glb = _Global(allow_execute=True)
    _make(node, glb).execute({'sql': 'RETURN 1'})
    assert glb.calls == [('_run_query_raw', 'RETURN 1', {'max_rows': 100})]


def test_execute_caps_rows_at_the_calls_max_execute_rows(node):
    """The row cap ``_run_query_raw`` enforces is the call's ``max_execute_rows``."""
    glb = _Global(allow_execute=True)
    _make(node, glb, max_execute_rows=7).execute({'query': 'FOR u IN users RETURN u'})
    assert glb.calls[0][2] == {'max_rows': 7}


@pytest.mark.parametrize(
    'extra, word',
    [({'params': [1]}, 'params'), ({'session_id': 's1'}, 'session_id'), ({'row_mode': 'array'}, 'row_mode')],
)
def test_execute_refuses_options_the_node_cannot_honour(node, extra, word):
    """This node binds no values, holds no transaction and returns row objects: each is refused before anything runs."""
    glb = _Global(allow_execute=True)
    with pytest.raises(ValueError, match=word):
        _make(node, glb).execute({'query': 'FOR u IN users FILTER u.id == @id RETURN u', **extra})
    assert glb.calls == []


@pytest.mark.parametrize('args', [{}, {'query': '   '}])
def test_execute_without_a_statement_is_refused(node, args):
    """A missing or blank statement is refused before anything runs."""
    glb = _Global(allow_execute=True)
    with pytest.raises(ValueError, match='query'):
        _make(node, glb).execute(args)
    assert glb.calls == []


# ---------------------------------------------------------------------------
# A failed question fails: on the wired text/answers lanes, else by raising
# ---------------------------------------------------------------------------

#: What the lanes carry for a failure whose text the node did not write (the cause goes to the log).
_QUESTION_FAILED = 'Failed to answer the question'


class _FailingGlobal(_Global):
    """A database whose every read raises, as an unreachable server does."""

    def _run_query(self, aql: str, bind_vars=None, *, max_rows: int) -> List[Dict]:
        """Fail the read."""
        self.calls.append(('_run_query', aql, {'max_rows': max_rows}))
        raise ConnectionError('connection refused')


class _RejectingGlobal(_Global):
    """A database whose EXPLAIN rejects every generated query."""

    def _validate_query(self, aql: str) -> Tuple[bool, str]:
        """Reject the query, as EXPLAIN does a syntax error."""
        self.calls.append(('_validate_query', aql, {}))
        return False, 'syntax error, unexpected RETURN'


def _failure(answer):
    """The failure an answer carries: its error's message, checked to come with no content."""
    assert answer.items() == [] and answer.error is not None and answer.error.code == 'provider_error'
    return answer.error.message


def _ask(inst):
    """Put one real question on the instance's questions lane."""
    question = Question(type=QuestionType.QUESTION)
    question.addQuestion('show me the users')
    inst.writeQuestions(question)


def test_a_failed_query_reaches_the_wired_lanes(node):
    """The database fails the read: text and answers carry the failure instead of nothing at all."""
    inst = _make(node, _FailingGlobal())

    _ask(inst)

    assert inst.instance.text == [_QUESTION_FAILED]
    assert [_failure(answer) for answer in inst.instance.answers] == [_QUESTION_FAILED]
    assert inst.instance.tables == []


def test_a_failure_after_the_text_answer_goes_only_to_the_lanes_not_yet_written(node):
    """The table write fails after the text lane carried the answer: text keeps that one answer, answers gets the failure."""
    inst = _make(node, _Global())

    def _closed(value):
        """The table lane refuses the write."""
        raise RuntimeError('table lane closed')

    inst.instance.writeTable = _closed

    _ask(inst)

    assert inst.instance.text == [str(_ROWS)]
    assert [_failure(answer) for answer in inst.instance.answers] == [_QUESTION_FAILED]


@pytest.mark.parametrize(
    'glb, message',
    [(_FailingGlobal(), _QUESTION_FAILED), (_RejectingGlobal(), 'unexpected RETURN')],
    ids=['failed-read', 'rejected-query'],
)
def test_a_failed_question_with_no_lane_to_carry_it_fails_the_object(node, glb, message):
    """Only a table is wired, which carries no error: the question raises instead of completing with no output."""
    inst = _make(node, glb)
    inst.instance.getListeners = lambda: ['table']

    with pytest.raises(RuntimeError, match=message):
        _ask(inst)
    assert inst.instance.tables == []
