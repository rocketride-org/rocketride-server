# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A model node's own sentence for a failed call reaches an agent's answer across the engine's invoke.

What an agent's model call (``call_llm``, ``call_llm_json``) reaches is the model node's ``ask``, through
``instance.invoke``. Across that boundary the engine hands back the handler's return value as the same
object (``IInstanceBase.control`` sets ``control.result``), and turns anything the handler raises into a
builtin ``Exception`` with the message alone (``call.hpp`` reads the message, ``bindings.cpp`` raises
``Exception('<error>: <message> at (<file>:<line>)')``): the ``ExplainedError`` type and its code are lost.

``_Engine`` applies exactly that transformation around the real ``LLMBase.ask``, so these tests show what
an agent answers in a real pipeline: the model node's sentence and code for a failure it explains (carried
as the Answer's ``error``), the type alone for one it does not, and a caller that does not ask for the
error as data still gets the raise.
"""

from __future__ import annotations

import contextlib
from typing import Any, List, Tuple

import pytest

from ai.common.agent import AgentBase, AgentContext
from ai.common.chat import ChatCall
from ai.common.llm_base import LLMBase
from ai.common.llm_tools import ToolsUnsupported
from ai.common.schema import ImageItem, MediaValue, Question
from ai.common.util import ExplainedError

SAID = 'Test Node: Test Service refused the key: check the connection chosen for this node in Agent Connections'


class _Chat:
    """A node's chat whose every call raises ``failure``."""

    supports_tools = False

    def __init__(self, failure: Exception) -> None:
        self.failure = failure

    def resolve_call(self, settings: Any) -> ChatCall:
        return ChatCall(settings=settings, model='test-model', total_tokens=1, output_tokens=1, reasoning=False)

    @contextlib.contextmanager
    def calling(self, call: ChatCall):
        yield call

    def chat(self, question, on_chunk=None, on_finish=None, on_reasoning_chunk=None):
        raise self.failure


def _node(failure: Exception) -> LLMBase:
    """A model node built with ``__new__`` whose chat fails with ``failure``."""
    cls = type('Node', (LLMBase,), {'IGlobal': type('G', (), {'_chat': _Chat(failure)})(), 'settings': {}})
    return cls.__new__(cls)


class _Engine:
    """The host's LLM channel through the engine's invoke: the result as it is, a raise as a message-only Exception."""

    def __init__(self, node: LLMBase) -> None:
        self.node = node

    def invoke(self, param: Any) -> Any:
        try:
            return self.node.ask(param)
        except Exception as e:
            crossed = Exception(f'Exception: {e} at (llm_base.py:1)')
            crossed.message = str(e)
            raise crossed from None


class _Host:
    def __init__(self, llm: _Engine) -> None:
        self.llm = llm
        self.tools = type('T', (), {'list': []})()
        self.memory = None


class _Lane:
    def __init__(self) -> None:
        self.pipeId = 3
        self.written: List[Any] = []

    def writeAnswers(self, answer: Any) -> None:
        self.written.append(answer)

    def sendSSE(self, *args: Any, **kwargs: Any) -> None:
        pass


class _IInstance:
    def __init__(self, llm: _Engine) -> None:
        self._agent_host = _Host(llm)
        self.instance = _Lane()
        self.settings = {}


def _agent(call: str) -> AgentBase:
    """A driver whose run is one model call (``call_llm`` or ``call_llm_json``) that passes the failure through."""

    class _Driver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            prompt = Question(expectJson=call == 'call_llm_json')
            prompt.addQuestion('Plan the next step.')
            return str(getattr(self, call)(context, prompt)), None

    return _Driver.__new__(_Driver)


def _answer(failure: Exception, call: str) -> Any:
    """The Answer an agent writes when its one model call fails with ``failure`` inside the model node."""
    ii = _IInstance(_Engine(_node(failure)))
    question = Question()
    question.addQuestion('Do it.')
    _agent(call).run_agent(ii, question)
    (answer,) = ii.instance.written
    return answer


@pytest.mark.parametrize('call', ['call_llm', 'call_llm_json'])
def test_the_model_nodes_sentence_and_code_reach_the_agents_answer(call):
    answer = _answer(ExplainedError(SAID, code='invalid_request'), call)

    assert (answer.error.code, answer.error.message) == ('invalid_request', SAID)


@pytest.mark.parametrize('call', ['call_llm', 'call_llm_json'])
def test_a_failure_the_node_does_not_explain_is_still_its_type_alone(call):
    answer = _answer(RuntimeError('upstream refused sk-abc***xyz for Acme Holdings'), call)

    # What crossed is the engine's plain Exception, as before: the provider's words stay out
    assert (answer.error.code, answer.error.message) == ('provider_error', 'the agent run failed (Exception)')


def _written(failure: Exception, question: Question) -> Any:
    """The error the model node answers on its questions lane (``writeQuestions``) for the same failure."""
    node = _node(failure)
    node.instance = _Lane()
    node.writeQuestions(question)
    (answer,) = node.instance.written
    return answer.error


def _text_question() -> Question:
    """A plain question."""
    question = Question()
    question.addQuestion('Summarize.')
    return question


def _picture_question() -> Question:
    """A question with an image: the agent hands it to its model, which takes text only."""
    question = Question()
    question.addQuestion('What is in this picture?')
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/cat.png')))
    return question


@pytest.mark.parametrize('call', ['call_llm', 'call_llm_json'])
def test_media_the_model_does_not_take_reaches_the_agents_answer_as_the_node_words_it(call):
    """The node's own refusal (``MediaInputUnsupported``, before any provider call), not its type alone."""
    ii = _IInstance(_Engine(_node(RuntimeError('the provider is never reached'))))
    _agent(call).run_agent(ii, _picture_question())
    (answer,) = ii.instance.written

    expected = _written(RuntimeError('the provider is never reached'), _picture_question())
    assert expected.code == 'invalid_request' and 'does not take image input' in expected.message
    assert answer.error == expected


@pytest.mark.parametrize('call', ['call_llm', 'call_llm_json'])
def test_tools_the_model_does_not_support_reach_the_agents_answer_with_their_code(call):
    failure = ToolsUnsupported('test-model')

    answer = _answer(failure, call)

    assert (answer.error.code, answer.error.message) == (
        'tools_unsupported',
        'test-model does not support native tool calling',
    )
    assert answer.error == _written(failure, _text_question())


@pytest.mark.parametrize('call', ['call_llm', 'call_llm_json'])
def test_a_value_the_connection_does_not_allow_keeps_its_reason(call):
    from rocketlib import CredentialRefused

    said = "The connection 'Team OpenAI' does not allow the model 'gpt-9'."

    answer = _answer(CredentialRefused(said, code='not_allowed'), call)

    assert (answer.error.code, answer.error.reason, answer.error.message) == ('invalid_request', 'not_allowed', said)


def test_a_caller_that_does_not_ask_for_the_error_as_data_still_gets_the_raise():
    """The pipeline nodes that invoke ask (summarization, extract_data, ...) see the same failure as before."""
    from rocketlib.types import IInvokeLLM

    question = Question()
    question.addQuestion('Summarize.')

    with pytest.raises(Exception, match='refused the key') as raised:
        _Engine(_node(ExplainedError(SAID))).invoke(IInvokeLLM.Ask(question=question))

    assert type(raised.value) is Exception


def test_an_unflagged_caller_still_gets_the_raise_for_a_local_refusal_too():
    from rocketlib.types import IInvokeLLM

    with pytest.raises(Exception, match='does not support native tool calling') as raised:
        _Engine(_node(ToolsUnsupported('test-model'))).invoke(IInvokeLLM.Ask(question=_text_question()))

    assert type(raised.value) is Exception
