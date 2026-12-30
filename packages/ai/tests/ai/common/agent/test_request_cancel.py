# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A cancelled request ends the agent's run, for every agent type.

The person presses stop while a tool of the agent works (a media tool that
generates, any other tool, or the model itself). The engine marks the request
cancelled (``instance.isRequestCancelled()``), and the node that was working
fails. Across the engine's invoke that failure reaches the agent as a plain
``Exception`` with the node's words: nothing in it says it was a cancel.

Every driver takes a tool's exception as an observation for its model, so a
run that only saw the exception would go on: the next model call, the next
tool. These tests drive ``AgentBase`` with a driver that does exactly that,
and assert the run ends at the cancel: no further tool and no further model
call, no answer written, and ``AgentCancelled`` raised out of ``run_agent``
(a top-level run and a sub-agent's alike), which the engine fails as the
cancelled request it is.

Run with::

    pytest packages/ai/tests/ai/common/agent/test_request_cancel.py -v
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

import ai.common.agent.agent as agent_module
from ai.common.agent import AgentBase, AgentContext
from ai.common.schema import Answer, Question

# ---------------------------------------------------------------------------
# Stand-ins: the engine's side of one request
# ---------------------------------------------------------------------------


class _Request:
    """One request's binding: its cancel flag, what was written to its lanes, its status events."""

    def __init__(self) -> None:
        self.pipeId = 7
        self.cancelled = False
        self.written: List[Any] = []
        self.sse: List[Tuple[Any, Dict[str, Any]]] = []

    def isRequestCancelled(self) -> bool:
        return self.cancelled

    def writeAnswers(self, answer: Any) -> None:
        self.written.append(answer)

    def sendSSE(self, type: Any, **kwargs: Any) -> None:
        self.sse.append((type, kwargs))


class _Tools:
    """The tools channel: each tool is a function; one may cancel the request and fail as its node does."""

    def __init__(self, request: _Request, tools: Dict[str, Callable[[Dict[str, Any]], Any]]) -> None:
        self._request = request
        self._tools = tools
        self.invoked: List[str] = []
        self.list: List[Any] = []

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        self.invoked.append(tool_name)
        return self._tools[tool_name](args)


class _Model:
    """The model channel: counts the calls, and answers with a text Answer."""

    def __init__(self, on_call: Optional[Callable[[], None]] = None) -> None:
        self.calls = 0
        self._on_call = on_call

    def invoke(self, ask: Any) -> Any:
        self.calls += 1
        if self._on_call is not None:
            self._on_call()
        answer = Answer()
        answer.setAnswer('ok')
        return answer


class _Host:
    def __init__(self, model: _Model, tools: _Tools) -> None:
        self.llm = model
        self.tools = tools
        self.memory = None


class _Instance:
    """The agent node's instance for one request."""

    def __init__(self, request: Any, host: _Host) -> None:
        self._agent_host = host
        self.instance = request
        self.settings: Dict[str, Any] = {}


def _cancelled_by_the_engine(request: _Request) -> Callable[[Dict[str, Any]], Any]:
    """A tool whose node is cancelled while it works: the request is cancelled, and its failure arrives as plain words."""

    def tool(_args: Dict[str, Any]) -> Any:
        request.cancelled = True
        # What the engine's invoke hands this side for a node that raised: the message alone
        raise Exception('the request was cancelled')

    return tool


def _driver(run: Callable[[AgentBase, AgentContext, Any], Tuple[str, Any]]) -> AgentBase:
    class _Driver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            return run(self, context, question)

    return _Driver.__new__(_Driver)


def _observing(tools_in_order: List[str]) -> Callable[[AgentBase, AgentContext, Any], Tuple[str, Any]]:
    """A run as every driver makes it: each tool's failure is an observation, and the model is asked what next."""

    def run(driver: AgentBase, context: AgentContext, _question: Any) -> Tuple[str, Any]:
        for name in tools_in_order:
            try:
                driver.call_tool(context, name, {})
            except Exception as exc:
                observation = {'error': str(exc), 'type': type(exc).__name__}
                driver.call_llm(context, f'The tool failed: {observation}. What next?')
        return 'done', {'stop_reason': 'done'}

    return run


def _question() -> Question:
    question = Question()
    question.addQuestion('Make a picture and mail it.')
    return question


def _end_of(driver: AgentBase, instance: Any) -> Optional[BaseException]:
    """Run the agent on the question; what ``run_agent`` raised, or None when it returned."""
    try:
        driver.run_agent(instance, _question())
    except Exception as exc:
        return exc
    return None


@pytest.fixture(autouse=True)
def _no_binding(monkeypatch):
    """The stand-in instance has no engine binding to capture."""
    monkeypatch.setattr(agent_module, 'binding_of', lambda _instance: None)


# ---------------------------------------------------------------------------
# The tests
# ---------------------------------------------------------------------------


def test_a_cancel_during_a_media_tool_ends_the_run_and_no_further_tool_is_invoked():
    request = _Request()
    mailed: List[Dict[str, Any]] = []
    tools = _Tools(
        request, {'generate_image': _cancelled_by_the_engine(request), 'send_mail': lambda args: mailed.append(args)}
    )
    model = _Model()
    instance = _Instance(request, _Host(model, tools))
    driver = _driver(_observing(['generate_image', 'send_mail']))

    raised = _end_of(driver, instance)

    # The mail is never sent, the model is never asked what to do about the "failure", and nothing is answered
    assert tools.invoked == ['generate_image']
    assert mailed == []
    assert model.calls == 0
    assert request.written == []
    assert isinstance(raised, agent_module.AgentCancelled)


def test_a_cancel_during_any_other_tool_ends_the_run_the_same_way():
    request = _Request()
    tools = _Tools(request, {'search': _cancelled_by_the_engine(request), 'send_mail': lambda _args: {'sent': True}})
    model = _Model()
    instance = _Instance(request, _Host(model, tools))
    driver = _driver(_observing(['search', 'send_mail']))

    raised = _end_of(driver, instance)

    assert tools.invoked == ['search']
    assert model.calls == 0
    assert request.written == []
    assert isinstance(raised, agent_module.AgentCancelled)


def test_a_tool_that_fails_on_a_request_nobody_cancelled_is_still_an_observation():
    request = _Request()

    def broken(_args: Dict[str, Any]) -> Any:
        raise Exception('the provider is down')

    tools = _Tools(request, {'search': broken, 'send_mail': lambda _args: {'sent': True}})
    model = _Model()
    instance = _Instance(request, _Host(model, tools))
    driver = _driver(_observing(['search', 'send_mail']))

    driver.run_agent(instance, _question())

    assert tools.invoked == ['search', 'send_mail']
    assert model.calls == 1
    assert len(request.written) == 1 and request.written[0].error is None


def test_a_cancel_during_a_model_call_ends_the_run_before_the_next_tool():
    request = _Request()
    tools = _Tools(request, {'send_mail': lambda _args: {'sent': True}})

    def cancel() -> None:
        request.cancelled = True

    model = _Model(on_call=cancel)
    instance = _Instance(request, _Host(model, tools))

    def run(driver: AgentBase, context: AgentContext, _question: Any) -> Tuple[str, Any]:
        # The model answers, though the person has stopped the request meanwhile: its plan is not acted on
        driver.call_llm(context, 'Plan the work.')
        driver.call_tool(context, 'send_mail', {})
        return 'done', {'stop_reason': 'done'}

    raised = _end_of(_driver(run), instance)

    assert model.calls == 1
    assert tools.invoked == []
    assert request.written == []
    assert isinstance(raised, agent_module.AgentCancelled)


def test_a_run_that_returns_after_the_cancel_writes_no_answer():
    """A driver that swallowed everything and returned: the request is cancelled, so its reply is not the answer."""
    request = _Request()
    tools = _Tools(request, {'generate_image': _cancelled_by_the_engine(request)})
    instance = _Instance(request, _Host(_Model(), tools))

    def run(driver: AgentBase, context: AgentContext, _question: Any) -> Tuple[str, Any]:
        try:
            driver.call_tool(context, 'generate_image', {})
        except Exception:
            pass
        return 'I could not make the picture.', {'stop_reason': 'done'}

    raised = _end_of(_driver(run), instance)

    assert request.written == []
    assert isinstance(raised, agent_module.AgentCancelled)


@pytest.mark.parametrize('emit_answers_lane', [True, False])
def test_a_cancel_while_the_answer_is_built_gives_no_answer(emit_answers_lane: bool):
    """
    The run returned on a live request, and the person stops it while the answer is built.

    Building the answer is work of its own (a link for each file, the model asked again). Nothing is
    written to the lane, and an agent called as a tool hands its caller no answer either.
    """
    request = _Request()
    instance = _Instance(request, _Host(_Model(), _Tools(request, {})))

    class _Driver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            return 'Here it is.', {'stop_reason': 'done'}

        def _answer_of(self, *args: Any, **kwargs: Any) -> Any:
            built = super()._answer_of(*args, **kwargs)
            request.cancelled = True
            return built

    raised: Optional[BaseException] = None
    returned: Any = None
    try:
        returned = _Driver.__new__(_Driver).run_agent(instance, _question(), emit_answers_lane=emit_answers_lane)
    except Exception as exc:
        raised = exc

    assert returned is None
    assert request.written == []
    assert isinstance(raised, agent_module.AgentCancelled)


def test_a_sub_agents_cancel_ends_its_parents_run_too():
    """An agent called as a tool raises the cancel, and its parent, on the same request, ends on it."""
    request = _Request()
    child_tools = _Tools(request, {'generate_image': _cancelled_by_the_engine(request)})
    child_instance = _Instance(request, _Host(_Model(), child_tools))
    child = _driver(_observing(['generate_image']))

    def run_child(_args: Dict[str, Any]) -> Any:
        try:
            return child.run_agent(child_instance, _question(), emit_answers_lane=False)
        except Exception as exc:
            # As the engine's invoke relays it: the words alone
            raise Exception(str(exc)) from None

    parent_tools = _Tools(request, {'artist.run_agent': run_child, 'send_mail': lambda _args: {'sent': True}})
    parent_model = _Model()
    parent_instance = _Instance(request, _Host(parent_model, parent_tools))
    parent = _driver(_observing(['artist.run_agent', 'send_mail']))

    raised = _end_of(parent, parent_instance)

    assert parent_tools.invoked == ['artist.run_agent']
    assert parent_model.calls == 0
    assert request.written == []
    assert isinstance(raised, agent_module.AgentCancelled)


def test_an_engine_without_the_cancel_flag_is_never_taken_as_cancelled():
    """A stand-in or an older engine whose binding has no ``isRequestCancelled``: runs go on as before."""

    class _OldRequest:
        pipeId = 1

        def __init__(self) -> None:
            self.written: List[Any] = []

        def writeAnswers(self, answer: Any) -> None:
            self.written.append(answer)

        def sendSSE(self, type: Any, **kwargs: Any) -> None:
            pass

    request = _OldRequest()
    tools = _Tools(_Request(), {'search': lambda _args: {'found': 1}})
    instance = _Instance(request, _Host(_Model(), tools))

    _driver(_observing(['search'])).run_agent(instance, _question())

    assert len(request.written) == 1
