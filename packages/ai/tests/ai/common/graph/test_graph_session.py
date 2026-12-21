# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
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

"""The graph base's session argument.

Every IGlobal hook that reaches the database takes the session the calling
instance supplies: the IGlobal's own driver for a node that holds one
(``driver_session``), the instance's door for a node served by one. A door
node also names its refusals, which reach the user as their sentence.

Before this change the hooks took no session: each test below that hands one fails
with a TypeError (an unexpected or missing ``session`` keyword) or an
AttributeError (no ``driver_session`` / ``_graph_session`` / ``_refusal``),
and the refusal tests fail because the refusal escaped as an exception or
reached no lane.
"""

from __future__ import annotations

import inspect
import types

from typing import Any, Dict, List, Mapping, Optional, Tuple

import pytest

from ai.common.graph import GraphGlobalBase, GraphInstanceBase
from ai.common.schema import Question, QuestionType

#: The sentence the refusing fakes raise, as a gateway would word it.
REFUSAL = 'the graph door needs Postgres with Apache AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN'

#: A read-only query the fake LLM returns.
QUERY = 'MATCH (n) RETURN n'


class _Refused(RuntimeError):
    """Stands in for a door's refusal class (rocketlib ``DoorRefused``)."""


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _RecordingGlobal(GraphGlobalBase):
    """A graph IGlobal whose hooks record the session each call received, or raise ``fail``."""

    supports_execute_params = True
    reflect_at_start = False

    def __init__(self, *, fail: Optional[BaseException] = None, driver: Any = None):
        """Hold the calls, the failure every hook raises, and the driver ``driver_session`` returns."""
        self.calls: List[Tuple[str, Any]] = []
        self.fail = fail
        self.driver = driver

    def driver_session(self) -> Any:
        """The driver a driver node hands its hooks."""
        return self.driver

    def _hit(self, name: str, session: Any) -> None:
        self.calls.append((name, session))
        if self.fail is not None:
            raise self.fail

    def schema_for(self, settings: Mapping, *, session: Any) -> Dict[str, Any]:
        self._hit('schema_for', session)
        return {'nodes': {'Person': [('name', 'STRING')]}, 'relationships': []}

    def _reflect_schema(self, graph: Optional[str] = None, *, session: Any, strict: bool = False) -> Dict[str, Any]:
        self._hit('_reflect_schema', session)
        return {'nodes': {}, 'relationships': []}

    def _run_query(self, query, params=None, limit=None, *, session, settings) -> List[Dict]:
        self._hit('_run_query', session)
        return [{'n': 1}]

    def _run_query_raw(self, query, params=None, *, session, settings) -> Dict[str, Any]:
        self._hit('_run_query_raw', session)
        return {'rows': [{'n': 1}], 'affected_rows': 1}

    def _validate_query(self, query, *, session, settings) -> Tuple[bool, str]:
        self._hit('_validate_query', session)
        return True, ''


class _Instance(GraphInstanceBase):
    """A driver node's instance: the base's default session (the IGlobal's driver)."""

    def _db_display_name(self) -> str:
        return 'TestGraph'

    def _db_dialect(self) -> str:
        return 'test'


class _DoorInstance(_Instance):
    """A door node's instance: its own session, and ``_Refused`` read as a refusal."""

    door = object()

    def _graph_session(self) -> Any:
        return self.door

    def _refusal(self, exc: BaseException) -> Optional[str]:
        return str(exc) if isinstance(exc, _Refused) else None


class _Lanes:
    """The engine side of an instance: the wired lanes, and the LLM the base asks."""

    def __init__(self, lanes=('text', 'answers')):
        self._lanes = list(lanes)
        self.text: List[str] = []
        self.answers: List[str] = []
        self.asks: List[Any] = []

    def getListeners(self):
        return self._lanes

    def writeText(self, value):
        self.text.append(value)

    def writeTable(self, value):
        pass

    def writeAnswers(self, answer):
        self.answers.append(str(getattr(answer, 'answer', answer)))

    def invoke(self, request):
        self.asks.append(request)
        return types.SimpleNamespace(answer={'isValid': 'true', 'query': QUERY})


def _make(cls, glb):
    """An instance of ``cls`` over ``glb``, with a call's settings and the engine fakes."""
    inst = cls.__new__(cls)
    inst.IGlobal = glb
    inst._settings = {'db_description': '', 'max_attempts': 2, 'allow_execute': True, 'max_execute_rows': 100}
    inst.instance = _Lanes()
    return inst


def _question(text: str, kind=QuestionType.QUESTION):
    return types.SimpleNamespace(type=kind, questions=[types.SimpleNamespace(text=text)])


# ---------------------------------------------------------------------------
# The base's shape: hooks take a session; the driver hooks are optional
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('hook', ['_run_query', '_run_query_raw', '_validate_query', '_reflect_schema', 'schema_for'])
def test_every_database_hook_takes_a_keyword_session(hook):
    """Before: none of these took ``session``."""
    parameter = inspect.signature(getattr(GraphGlobalBase, hook)).parameters.get('session')
    assert parameter is not None and parameter.kind is inspect.Parameter.KEYWORD_ONLY


def test_a_node_without_a_connection_implements_only_the_query_hooks():
    """Before: _open_driver, _close_driver and _probe_connection were abstract too, so a door node could not be built without no-op copies."""
    assert _RecordingGlobal.__abstractmethods__ == frozenset()
    assert {'_open_driver', '_close_driver', '_probe_connection'}.isdisjoint(GraphGlobalBase.__abstractmethods__)


def test_driver_session_refuses_on_a_node_that_holds_no_connection():
    """Before: AttributeError, there was no driver_session."""

    class _NoDriver(_RecordingGlobal):
        driver_session = GraphGlobalBase.driver_session

    with pytest.raises(NotImplementedError, match='holds no connection'):
        _NoDriver().driver_session()


def test_begin_global_reflects_on_the_drivers_own_session(monkeypatch):
    """Before: _reflect_schema was called with no session."""
    driver = object()
    glb = _RecordingGlobal(driver=driver)
    glb.reflect_at_start = True
    monkeypatch.setattr(
        type(glb), 'config', property(lambda self: types.SimpleNamespace(node=types.SimpleNamespace(provider='test')))
    )
    glb.beginGlobal()
    assert glb.calls == [('_reflect_schema', driver)]


def test_refresh_schema_reflects_and_publishes_under_the_lock_begin_global_creates(monkeypatch):
    held = []

    class _Watched(_RecordingGlobal):
        """Notes whether the refresh lock is held at each reflection and at each publish after start."""

        def _hit(self, name, session):
            held.append(self._refresh_lock.locked())

        def __setattr__(self, name, value):
            if name == 'graph_schema' and self._refresh_lock is not None:
                held.append(self._refresh_lock.locked())
            super().__setattr__(name, value)

    glb = _Watched(driver=object())
    with pytest.raises(RuntimeError, match='_refresh_lock is created in beginGlobal'):
        glb.refresh_schema({}, session=glb.driver)

    monkeypatch.setattr(
        type(glb), 'config', property(lambda self: types.SimpleNamespace(node=types.SimpleNamespace(provider='test')))
    )
    glb.beginGlobal()
    glb.refresh_schema({}, session=glb.driver)
    assert held == [True, True] and not glb._refresh_lock.locked()


# ---------------------------------------------------------------------------
# A driver node: every hook receives the IGlobal's driver
# ---------------------------------------------------------------------------


def test_a_driver_nodes_hooks_all_receive_its_driver():
    """Before: TypeError, the hooks were called with no session."""
    driver = object()
    glb = _RecordingGlobal(driver=driver)
    inst = _make(_Instance, glb)

    assert inst.get_data({'question': 'everything'})['valid'] is True
    inst.get_schema({})
    inst.execute({'query': 'CREATE (n:Item)'})
    inst.writeQuestions(_question('everything'))

    assert [name for name, _ in glb.calls] == [
        'schema_for',
        '_validate_query',
        '_run_query',
        'schema_for',
        '_run_query_raw',
        'schema_for',
        '_validate_query',
        '_run_query',
    ]
    assert all(session is driver for _, session in glb.calls)


def test_a_driver_node_names_no_refusal():
    """Before: AttributeError, there was no _refusal; a driver node's failures keep their path."""
    assert _make(_Instance, _RecordingGlobal())._refusal(_Refused(REFUSAL)) is None


# ---------------------------------------------------------------------------
# A door node: the instance's own session, and refusals as sentences
# ---------------------------------------------------------------------------


def test_a_door_nodes_hooks_all_receive_the_instances_session():
    """Before: TypeError, the hooks were called with no session."""
    glb = _RecordingGlobal()
    inst = _make(_DoorInstance, glb)

    inst.get_data({'question': 'everything'})
    inst.execute({'query': 'CREATE (n:Item)'})

    assert glb.calls and all(session is _DoorInstance.door for _, session in glb.calls)


def test_a_refused_get_query_answers_with_the_sentence_before_any_llm_call():
    """Before: the refusal escaped get_query as an exception."""
    inst = _make(_DoorInstance, _RecordingGlobal(fail=_Refused(REFUSAL)))
    assert inst.get_query({'question': 'everything'}) == {'error': REFUSAL, 'valid': False}
    # The schema is read before the LLM is asked, so a refused door costs no LLM call
    assert inst.instance.asks == []


def test_a_refused_get_data_answers_with_the_sentence():
    """Before: the refusal escaped get_data as an exception."""
    inst = _make(_DoorInstance, _RecordingGlobal(fail=_Refused(REFUSAL)))
    out = inst.get_data({'question': 'everything'})
    assert out['valid'] is False and out['error'] == REFUSAL


def test_a_refused_get_schema_answers_with_the_sentence():
    """Before: the refusal escaped get_schema as an exception."""
    inst = _make(_DoorInstance, _RecordingGlobal(fail=_Refused(REFUSAL)))
    assert inst.get_schema({}) == {'error': REFUSAL, 'labels': [], 'nodes': {}, 'relationships': []}


def test_a_refused_execute_raises_the_refusal_itself():
    """The execute tool reports every failure by raising; the refusal is raised unchanged, its sentence its message."""
    inst = _make(_DoorInstance, _RecordingGlobal(fail=_Refused(REFUSAL)))
    with pytest.raises(_Refused, match='RR_DB_BROKER_URL'):
        inst.execute({'query': 'CREATE (n:Item)'})


def test_a_refused_lane_question_writes_the_sentence_to_the_wired_lanes():
    """Before: the lane handler only logged the refusal, so nothing reached the lanes."""
    inst = _make(_DoorInstance, _RecordingGlobal(fail=_Refused(REFUSAL)))
    inst.writeQuestions(_question('everything'))
    assert inst.instance.text == [REFUSAL]
    assert len(inst.instance.answers) == 1 and REFUSAL in inst.instance.answers[0]


@pytest.mark.parametrize('kind', list(QuestionType))
def test_every_real_question_type_takes_the_natural_language_path(kind):
    """A real ``Question`` of each real ``QuestionType`` is translated, validated and run, never dispatched on its type.

    Before: the lane compared ``question.type`` with ``QuestionType.DIALECT`` and ``QuestionType.EXECUTE``,
    which the schema no longer has, so every question failed with an AttributeError. The node tests stub
    ``QuestionType`` and could not see it; this one uses the real enum and the real ``Question``.
    """
    glb = _RecordingGlobal(driver=object())
    inst = _make(_Instance, glb)
    question = Question(type=kind)
    question.addQuestion('everything')

    inst.writeQuestions(question)

    assert len(inst.instance.asks) == 1
    assert [name for name, _ in glb.calls] == ['schema_for', '_validate_query', '_run_query']
    assert inst.instance.text == [str([{'n': 1}])]
    assert len(inst.instance.answers) == 1


#: What the lanes carry for a failure whose text the node did not write (the cause goes to the log).
QUESTION_FAILED = 'Failed to answer the question'


def test_any_other_failure_raises_from_a_tool_and_reaches_the_wired_lanes():
    """Only a refusal is answered with its own sentence: other failures raise from a tool, and a lane gets the failure.

    Before: the lane handler only logged the failure, so the question completed with nothing on any lane.
    """
    inst = _make(_DoorInstance, _RecordingGlobal(fail=RuntimeError('boom')))
    with pytest.raises(RuntimeError, match='boom'):
        inst.get_query({'question': 'everything'})
    with pytest.raises(RuntimeError, match='boom'):
        inst.get_schema({})
    inst.writeQuestions(_question('everything'))
    assert inst.instance.text == [QUESTION_FAILED]
    assert len(inst.instance.answers) == 1 and QUESTION_FAILED in inst.instance.answers[0]


class _TableFails(_Lanes):
    """Every lane wired, and the table write raises, after the text lane already carries the answer."""

    def __init__(self):
        super().__init__(lanes=('text', 'table', 'answers'))

    def writeTable(self, value):
        raise RuntimeError('table lane closed')


def test_a_failure_after_the_text_answer_goes_only_to_the_lanes_not_yet_written():
    """The text lane keeps its one answer; the failure reaches the answers lane, which had nothing yet."""
    inst = _make(_Instance, _RecordingGlobal(driver=object()))
    inst.instance = _TableFails()

    inst.writeQuestions(_question('everything'))

    assert inst.instance.text == [str([{'n': 1}])]
    assert len(inst.instance.answers) == 1 and QUESTION_FAILED in inst.instance.answers[0]


class _RejectingGlobal(_RecordingGlobal):
    """A database whose EXPLAIN rejects every generated query."""

    def _validate_query(self, query, *, session, settings) -> Tuple[bool, str]:
        self._hit('_validate_query', session)
        return False, 'Invalid input: expected RETURN'


@pytest.mark.parametrize(
    'glb, message',
    [
        (_RecordingGlobal(fail=RuntimeError('boom')), QUESTION_FAILED),
        (_RecordingGlobal(fail=_Refused(REFUSAL)), 'RR_DB_BROKER_URL'),
        (_RejectingGlobal(), 'expected RETURN'),
    ],
    ids=['failure', 'refusal', 'rejected-query'],
)
def test_a_failed_question_with_no_lane_to_carry_it_fails_the_object(glb, message):
    """Only a table is wired, which carries no error: the question raises instead of completing with no output."""
    inst = _make(_DoorInstance, glb)
    inst.instance = _Lanes(lanes=('table',))
    with pytest.raises(RuntimeError, match=message):
        inst.writeQuestions(_question('everything'))
