"""Agent-host model failover (issue #4434).

``AgentHostServices.LLM`` used to refuse anything but exactly one ``llm`` node, so
an agent stopped whenever that node's provider was down, even with a second provider
working. It now takes one or more ``llm`` nodes (the first is the primary, the rest are
backups, in order) and moves to the next after a failure another model could get around:
a 429, a 5xx, a timeout or a connection failure. Anything else, a bad key or a bad
request, reaches the caller at once because a backup would be refused the same way.

A model node can raise such a failure or, for an agent, answer it as the Answer's
``error``. Both are covered here with the real ``LLMBase.ask`` behind the engine's own
control envelope; like ``test_model_failure_across_invoke.py``, a raise crosses back as
a plain ``Exception`` with the message alone.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Tuple

import httpx
import openai
import pytest
from botocore.exceptions import ClientError
from rocketlib.types import IInvoke, IInvokeLLM

from ai.common.agent import AgentBase, AgentContext
from ai.common.agent._internal import host
from ai.common.chat import ChatCall
from ai.common.llm_base import EXPLAINED_AS_ANSWER, LLMBase
from ai.common.llm_failover import FAILOVER, is_failover_error
from ai.common.llm_tools import ToolsUnsupported
from ai.common.provider_errors import first_use_error
from ai.common.schema import Answer, ImageItem, MediaValue, Question

LLM = host.AgentHostServices.LLM


# ---------------------------------------------------------------------------
# What a provider raises
# ---------------------------------------------------------------------------


class _StatusError(Exception):
    """A provider client error that carries an HTTP status, as the OpenAI and requests clients do."""

    def __init__(self, status_code: int, message: str = 'request failed') -> None:
        super().__init__(message)
        self.status_code = status_code


class _ResponseError(Exception):
    """An error whose status is on ``.response`` (requests' HTTPError shape)."""

    def __init__(self, status_code: int) -> None:
        super().__init__('http error')
        self.response = SimpleNamespace(status_code=status_code)


class _CodeError(Exception):
    """An error whose status is ``.code``, as Google's Gemini client raises."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _openai(kind: type, status: int) -> Exception:
    """A real openai SDK status error."""
    response = httpx.Response(status, request=httpx.Request('POST', 'http://provider.invalid/v1'))
    return kind(f'Error code: {status}', response=response, body=None)


def _rate_limit() -> Exception:
    return _openai(openai.RateLimitError, 429)


def _bad_key() -> Exception:
    return _openai(openai.AuthenticationError, 401)


def _bad_request() -> Exception:
    return _openai(openai.BadRequestError, 400)


def _outage() -> Exception:
    return _openai(openai.InternalServerError, 503)


def _timeout() -> Exception:
    return openai.APITimeoutError(request=httpx.Request('POST', 'http://provider.invalid/v1'))


def _lost_connection() -> Exception:
    return openai.APIConnectionError(request=httpx.Request('POST', 'http://provider.invalid/v1'))


def _bedrock(status: int, code: str) -> Exception:
    """The ``ClientError`` of botocore, whose ``response`` is a dict."""
    return ClientError(
        {'Error': {'Code': code, 'Message': 'refused'}, 'ResponseMetadata': {'HTTPStatusCode': status}}, 'Converse'
    )


def _worded(raw: Exception, name: str = 'Test Node') -> Exception:
    """What a node raises for ``raw``: its own sentence, raised while handling it, as ``ChatBase._with_retries`` does."""
    try:
        try:
            raise raw
        except Exception as error:
            raise first_use_error(error, name, 'Test Service')
    except Exception as mapped:
        return mapped


# ---------------------------------------------------------------------------
# What counts as a failover error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('status', [408, 429, 500, 502, 503, 504, 529])
def test_status_that_means_the_provider_is_down_or_busy_fails_over(status):
    assert is_failover_error(_StatusError(status)) is True
    assert is_failover_error(_ResponseError(status)) is True


@pytest.mark.parametrize('status', [400, 401, 403, 404, 413, 415, 422])
def test_status_that_a_backup_would_get_too_does_not_fail_over(status):
    assert is_failover_error(_StatusError(status)) is False
    assert is_failover_error(_ResponseError(status)) is False


@pytest.mark.parametrize(
    'raw,expected',
    [
        (_rate_limit, True),
        (_outage, True),
        (_timeout, True),
        (_lost_connection, True),
        (_bad_key, False),
        (_bad_request, False),
    ],
)
def test_the_providers_error_decides_behind_the_nodes_own_sentence(raw: Callable[[], Exception], expected: bool):
    assert is_failover_error(_worded(raw())) is expected


def test_bedrock_statuses_are_read_from_its_response_dict():
    assert is_failover_error(_bedrock(429, 'ThrottlingException')) is True
    assert is_failover_error(_bedrock(503, 'ServiceUnavailableException')) is True
    assert is_failover_error(_bedrock(400, 'ValidationException')) is False
    assert is_failover_error(_bedrock(403, 'AccessDeniedException')) is False


def test_a_status_beats_the_wording():
    """A bad request that mentions a timeout is still a bad request."""
    assert is_failover_error(_CodeError(400, "400 INVALID_ARGUMENT: 'timeout' is not a valid field")) is False
    assert is_failover_error(_CodeError(503, '503 UNAVAILABLE')) is True


def test_timeouts_and_connection_failures_fail_over():
    assert is_failover_error(TimeoutError('read timed out')) is True
    assert is_failover_error(ConnectionError('refused')) is True


@pytest.mark.parametrize(
    'text',
    [
        'An error occurred with the API: Error code: 503 - service unavailable',
        'HTTP 502 Bad Gateway',
        'status_code=429 rate limit reached',
        'The server is overloaded, try again later',
        'Request timed out.',
    ],
)
def test_error_text_naming_an_outage_fails_over(text):
    assert is_failover_error(ValueError(text)) is True


@pytest.mark.parametrize(
    'text',
    [
        'Error code: 401 - Incorrect API key provided',
        'Error code: 400 - invalid request: messages must not be empty',
        'The prompt has 500 tokens too many for this model',
        'Something nobody has seen before',
        '',
    ],
)
def test_other_error_text_does_not_fail_over(text):
    assert is_failover_error(ValueError(text)) is False


@pytest.mark.parametrize(
    'text',
    [
        "Error code: 400 - {'error': {'message': \"'timeout' is not a valid field\"}}",
        'Error code: 401 - Incorrect API key provided. This is not a rate limit.',
        'status_code=403: connection refused by the account policy',
        'HTTP 422: the timeout field is out of range',
        '401 Client Error: Unauthorized for url: rate limit headers missing',
    ],
)
def test_a_permanent_status_written_in_the_message_beats_the_wording(text):
    assert is_failover_error(ValueError(text)) is False


@pytest.mark.parametrize(
    'text',
    [
        'Error code: 408 - the request took too long',
        "Error code: 429 - {'error': {'code': 400, 'message': 'slow down'}}",
        'Error code: 503 - the upstream answered with a bad request',
        '503 Server Error: no healthy upstream',
    ],
)
def test_a_transient_status_written_in_the_message_fails_over(text):
    assert is_failover_error(ValueError(text)) is True


# What httpx raises when a connection breaks in the middle of a call
_BROKEN_MID_CALL = [httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError]


@pytest.mark.parametrize('kind', _BROKEN_MID_CALL)
def test_a_connection_broken_mid_call_fails_over(kind):
    assert is_failover_error(kind('boom')) is True
    try:
        try:
            raise kind('boom')
        except kind:
            raise ValueError('An error occurred with the API')
    except ValueError as wrapped:
        assert is_failover_error(wrapped) is True


class OverWriteError(Exception):
    """Not a connection error, though its name holds one that is."""


@pytest.mark.parametrize('kind', [asyncio.IncompleteReadError, OverWriteError, httpx.LocalProtocolError])
def test_a_name_that_only_resembles_a_broken_connection_does_not_fail_over(kind):
    error = kind(b'', 1) if kind is asyncio.IncompleteReadError else kind('boom')

    assert is_failover_error(error) is False


@pytest.mark.parametrize('status', [400, 401])
def test_a_refusal_raised_while_handling_a_broken_read_does_not_fail_over(status):
    try:
        try:
            raise httpx.ReadError('boom')
        except httpx.ReadError:
            raise _StatusError(status)
    except _StatusError as refusal:
        assert is_failover_error(refusal) is False


def test_a_wrapped_provider_error_is_found_through_its_cause():
    try:
        try:
            raise _StatusError(503)
        except _StatusError as inner:
            raise ValueError('An error occurred with the API') from inner
    except ValueError as wrapped:
        assert is_failover_error(wrapped) is True


# ---------------------------------------------------------------------------
# The host in front of real model nodes
# ---------------------------------------------------------------------------


class _Chat:
    """A node's chat: it raises ``outcome``, or answers it as its text."""

    supports_tools = False

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome

    def resolve_call(self, settings: Any) -> ChatCall:
        return ChatCall(settings=settings, model='test-model', total_tokens=1, output_tokens=1, reasoning=False)

    @contextlib.contextmanager
    def calling(self, call: ChatCall):
        yield call

    def chat(self, question, on_chunk=None, on_finish=None, on_reasoning_chunk=None):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        answer = Answer(expectJson=question.expectJson)
        answer.setAnswer(self.outcome)
        return answer


def _node(outcome: Any) -> LLMBase:
    cls = type('Node', (LLMBase,), {'IGlobal': type('G', (), {'_chat': _Chat(outcome)})(), 'settings': {}})
    return cls.__new__(cls)


class _Engine:
    """The engine's invoke: the node's ``control``, its result as it is, a raise as a message-only Exception."""

    def __init__(self, outcomes: Dict[str, Any]) -> None:
        self.nodes = {node_id: _node(outcome) for node_id, outcome in outcomes.items()}
        self.calls: List[str] = []

    def getControllerNodeIds(self, kind: str) -> List[str]:
        return list(self.nodes) if kind == 'llm' else []

    def invoke(self, param: Any, component_id: str) -> Any:
        self.calls.append(component_id)
        control = IInvoke(param=param, result=None)
        try:
            self.nodes[component_id].control(control)
        except Exception as e:
            raise Exception(f'Exception: {e} at (llm_base.py:1)') from None
        return control.result


def _llm(outcomes: Dict[str, Any]) -> Tuple[Any, _Engine]:
    engine = _Engine(outcomes)
    return LLM(SimpleNamespace(instance=engine)), engine


def _ask(as_answer: bool = True, question: Question | None = None) -> IInvokeLLM.Ask:
    """An agent's model call (``as_answer``), or one from a caller that wants a failure raised."""
    if question is None:
        question = Question()
        question.addQuestion('Plan the next step.')
    extra = {EXPLAINED_AS_ANSWER: True} if as_answer else {}
    return IInvokeLLM.Ask(question=question, **extra)


def test_no_llm_node_is_refused():
    with pytest.raises(ValueError, match='at least 1 llm node'):
        _llm({})


@pytest.mark.parametrize('as_answer', [True, False])
def test_a_rate_limited_primary_is_answered_by_the_backup(as_answer):
    llm, engine = _llm({'llm_a': _worded(_rate_limit()), 'llm_b': 'from b'})

    result = llm.invoke(_ask(as_answer))

    assert (result.error, result.getText()) == (None, 'from b')
    assert engine.calls == ['llm_a', 'llm_b']


@pytest.mark.parametrize('raw', [_outage, _timeout, _lost_connection])
def test_an_outage_returned_as_an_answer_moves_to_the_backup(raw):
    llm, engine = _llm({'llm_a': _worded(raw()), 'llm_b': 'from b'})

    assert llm.invoke(_ask()).getText() == 'from b'
    assert engine.calls == ['llm_a', 'llm_b']


def test_an_outage_the_node_does_not_word_is_raised_in_the_node_and_still_moves_on():
    """With no sentence of its own the node raises, and only its message crosses; the node has already decided."""
    llm, engine = _llm({'llm_a': _StatusError(503, 'upstream broke'), 'llm_b': 'from b'})

    assert llm.invoke(_ask()).getText() == 'from b'
    assert engine.calls == ['llm_a', 'llm_b']


@pytest.mark.parametrize('as_answer', [True, False])
@pytest.mark.parametrize(
    'failure',
    [
        _worded(_bad_key()),
        _worded(_bad_request()),
        ToolsUnsupported('test-model'),
        _StatusError(401, 'Incorrect API key provided, please do not time out'),
    ],
    ids=['bad key', 'bad request', 'unsupported tools', 'unworded bad key'],
)
def test_a_failure_every_model_would_get_is_not_sent_to_the_backup(failure, as_answer):
    llm, engine = _llm({'llm_a': failure, 'llm_b': 'from b'})

    if as_answer and not isinstance(failure, _StatusError):
        assert llm.invoke(_ask(as_answer)).error is not None
    else:
        with pytest.raises(Exception, match='at \\(llm_base.py:1\\)'):
            llm.invoke(_ask(as_answer))
    assert engine.calls == ['llm_a']


@pytest.mark.parametrize(
    'text',
    [
        "Error code: 400 - 'timeout' is not a valid field",
        'Error code: 401 - rate limit details are hidden until the key is valid',
    ],
    ids=['400 mentions timeout', '401 mentions rate limit'],
)
def test_a_text_only_permanent_status_is_not_sent_to_the_backup(text):
    llm, engine = _llm({'llm_a': ValueError(text), 'llm_b': 'from b'})

    with pytest.raises(Exception, match='Error code: 40'):
        llm.invoke(_ask())
    assert engine.calls == ['llm_a']


def test_media_the_model_does_not_take_is_not_sent_to_the_backup():
    question = Question()
    question.addQuestion('What is in this picture?')
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/cat.png')))
    llm, engine = _llm({'llm_a': 'never reached', 'llm_b': 'from b'})

    result = llm.invoke(_ask(question=question))

    assert result.error.code == 'invalid_request'
    assert engine.calls == ['llm_a']


@pytest.mark.parametrize('kind', _BROKEN_MID_CALL)
def test_a_primary_whose_connection_breaks_is_answered_by_the_backup(kind):
    llm, engine = _llm({'llm_a': kind('boom'), 'llm_b': 'from b'})

    assert llm.invoke(_ask()).getText() == 'from b'
    assert engine.calls == ['llm_a', 'llm_b']


def test_backups_are_tried_in_order():
    llm, engine = _llm({'llm_a': _worded(_outage()), 'llm_b': _worded(_timeout()), 'llm_c': 'from c'})

    assert llm.invoke(_ask()).getText() == 'from c'
    assert engine.calls == ['llm_a', 'llm_b', 'llm_c']


def test_when_every_model_fails_the_last_failure_is_answered():
    llm, engine = _llm({'llm_a': _worded(_rate_limit(), 'First'), 'llm_b': _worded(_rate_limit(), 'Second')})

    result = llm.invoke(_ask())

    assert result.error.code == 'provider_error'
    assert result.error.message.startswith('Second:')
    assert engine.calls == ['llm_a', 'llm_b']


def test_when_every_model_fails_a_caller_that_wants_a_raise_gets_the_last_one():
    llm, engine = _llm({'llm_a': _StatusError(503, 'first is down'), 'llm_b': _StatusError(503, 'second is down')})

    with pytest.raises(Exception, match='second is down'):
        llm.invoke(_ask(as_answer=False))
    assert engine.calls == ['llm_a', 'llm_b']


def test_a_bad_key_on_a_backup_stops_the_chain():
    llm, engine = _llm({'llm_a': _worded(_outage()), 'llm_b': _worded(_bad_key()), 'llm_c': 'from c'})

    assert 'refused the key' in llm.invoke(_ask()).error.message
    assert engine.calls == ['llm_a', 'llm_b']


def test_a_healthy_primary_never_touches_the_backup():
    llm, engine = _llm({'llm_a': 'from a', 'llm_b': 'from b'})

    assert llm.invoke(_ask()).getText() == 'from a'
    assert engine.calls == ['llm_a']


def test_one_node_is_called_and_answers_as_before():
    """No flag is set on the call, and the failure is the node's own."""
    llm, engine = _llm({'llm_a': _worded(_rate_limit())})
    param = _ask()

    result = llm.invoke(param)

    assert result.error == _node(_worded(_rate_limit())).ask(_ask()).error
    assert not hasattr(param, FAILOVER)
    assert engine.calls == ['llm_a']


def test_the_log_names_the_backup_that_answered(monkeypatch):
    logged: List[str] = []
    monkeypatch.setattr(host, 'debug', logged.append)
    monkeypatch.setattr(host, 'warning', logged.append)

    _llm({'llm_a': 'from a', 'llm_b': 'from b'})[0].invoke(_ask())
    assert logged == []

    _llm({'llm_a': _worded(_rate_limit()), 'llm_b': 'from b'})[0].invoke(_ask())
    assert 'trying backup node llm_b' in logged[0]
    assert logged[1] == 'agent llm call answered by backup llm node llm_b'


def test_the_log_of_a_raised_failure_holds_its_type_alone(monkeypatch):
    logged: List[str] = []
    monkeypatch.setattr(host, 'warning', logged.append)

    _llm({'llm_a': _StatusError(503, 'key sk-abc for Acme'), 'llm_b': 'from b'})[0].invoke(_ask())

    assert logged == ['llm node llm_a failed (Exception); trying backup node llm_b']


# ---------------------------------------------------------------------------
# A whole agent run
# ---------------------------------------------------------------------------


def _agent_answer(outcomes: Dict[str, Any], call: str) -> Any:
    """The Answer an agent writes when its one model call (``call_llm`` or ``call_llm_json``) meets ``outcomes``."""

    class _Driver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            prompt = Question(expectJson=call == 'call_llm_json')
            prompt.addQuestion('Plan the next step.')
            return str(getattr(self, call)(context, prompt)), None

    written: List[Any] = []
    instance = SimpleNamespace(
        _agent_host=SimpleNamespace(llm=_llm(outcomes)[0], tools=SimpleNamespace(list=[]), memory=None),
        instance=SimpleNamespace(pipeId=3, writeAnswers=written.append, sendSSE=lambda *a, **k: None),
        settings={},
    )
    question = Question()
    question.addQuestion('Do it.')
    _Driver.__new__(_Driver).run_agent(instance, question)
    (answer,) = written
    return answer


@pytest.mark.parametrize('call,text', [('call_llm', 'done by b'), ('call_llm_json', '{"done": true}')])
def test_an_agent_run_survives_a_rate_limited_primary(call, text):
    answer = _agent_answer({'llm_a': _worded(_rate_limit()), 'llm_b': text}, call)

    assert answer.error is None
    assert ('done by b' if call == 'call_llm' else 'done') in answer.getText()


@pytest.mark.parametrize('call', ['call_llm', 'call_llm_json'])
def test_an_agent_run_whose_models_all_fail_answers_the_last_error(call):
    answer = _agent_answer(
        {'llm_a': _worded(_rate_limit(), 'First'), 'llm_b': _worded(_outage(), 'Second')},
        call,
    )

    assert answer.error.code == 'provider_error'
    assert answer.error.message == _worded(_outage(), 'Second').args[0]
