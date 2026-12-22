"""Agent-host model failover (issue #4434).

``AgentHostServices.LLM`` used to refuse anything but exactly one ``llm`` node, so
an agent stopped whenever that node's provider was down, even with a second provider
working. It now takes one or more ``llm`` nodes (the first is the primary, the rest are
backups, in order) and moves to the next after an error another model could get around:
a 429, a 5xx, a timeout or a connection failure. Anything else, a bad key or a bad
request, is raised at once because a backup would be refused the same way.

``host.py`` is loaded from its file so the tests also run without a built engine (the
same approach as ``test_tools_catalog_refresh.py``).
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

_HOST_PY = Path(__file__).resolve().parents[4] / 'src' / 'ai' / 'common' / 'agent' / '_internal' / 'host.py'


def _ensure_rocketlib_stubs() -> None:
    """Provide the rocketlib imports host.py needs when the engine is absent.

    Same shape as the stub in ``test_tools_catalog_refresh.py``: whichever file loads first
    installs it, and the other reuses it.
    """
    try:
        import rocketlib.types  # noqa: F401

        return
    except Exception:
        pass

    class IInvokeOp:
        pass

    class IInvokeTool(IInvokeOp):
        class Query(IInvokeOp):
            def __init__(self) -> None:
                self.tools: List[Any] = []

        class Invoke(IInvokeOp):
            def __init__(self, *, tool_name: str, input: Any) -> None:
                self.tool_name = tool_name
                self.input = input
                self.output = None

        class Validate(IInvokeOp):
            def __init__(self, *, tool_name: str, input: Any) -> None:
                self.tool_name = tool_name
                self.input = input

    class IInvokeMemory(IInvokeTool):
        pass

    rocketlib = sys.modules.get('rocketlib') or types.ModuleType('rocketlib')
    if not hasattr(rocketlib, 'ToolDescriptor'):
        rocketlib.ToolDescriptor = dict
    if not hasattr(rocketlib, 'Ec'):
        rocketlib.Ec = types.SimpleNamespace(PreventDefault=67, Exception=12)
    rl_types = types.ModuleType('rocketlib.types')
    rl_types.IInvokeOp = IInvokeOp
    rl_types.IInvokeTool = IInvokeTool
    rl_types.IInvokeMemory = IInvokeMemory
    rocketlib.types = rl_types
    sys.modules['rocketlib'] = rocketlib
    sys.modules['rocketlib.types'] = rl_types


_ensure_rocketlib_stubs()

_spec = importlib.util.spec_from_file_location('_rr_agent_host_failover_under_test', _HOST_PY)
host = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = host
_spec.loader.exec_module(host)

LLM = host.AgentHostServices.LLM
is_failover_error = host.is_failover_error


class _StatusError(Exception):
    """A provider client error that carries an HTTP status, as the OpenAI and requests clients do."""

    def __init__(self, status_code: int, message: str = 'request failed') -> None:
        super().__init__(message)
        self.status_code = status_code


class _ResponseError(Exception):
    """An error whose status is on ``.response`` (requests' HTTPError shape)."""

    def __init__(self, status_code: int) -> None:
        super().__init__('http error')
        self.response = types.SimpleNamespace(status_code=status_code)


class _FakeInstance:
    """Engine instance seam: llm nodes that answer, or raise what the test says."""

    def __init__(self, outcomes: Dict[str, Any]) -> None:
        self.outcomes = outcomes
        self.calls: List[str] = []

    def getControllerNodeIds(self, kind: str) -> List[str]:
        return list(self.outcomes) if kind == 'llm' else []

    def invoke(self, param, component_id: str):
        self.calls.append(component_id)
        outcome = self.outcomes[component_id]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _FakeInvoker:
    def __init__(self, instance: _FakeInstance) -> None:
        self.instance = instance


def _llm(outcomes: Dict[str, Any]):
    instance = _FakeInstance(outcomes)
    return LLM(_FakeInvoker(instance)), instance


# ---------------------------------------------------------------------------
# What counts as a failover error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('status', [429, 500, 502, 503, 504, 529])
def test_status_that_means_the_provider_is_down_or_busy_fails_over(status):
    assert is_failover_error(_StatusError(status)) is True
    assert is_failover_error(_ResponseError(status)) is True


@pytest.mark.parametrize('status', [400, 401, 403, 404, 413, 422])
def test_status_that_a_backup_would_get_too_does_not_fail_over(status):
    assert is_failover_error(_StatusError(status)) is False
    assert is_failover_error(_ResponseError(status)) is False


def test_timeouts_and_connection_failures_fail_over():
    assert is_failover_error(TimeoutError('read timed out')) is True
    assert is_failover_error(ConnectionError('refused')) is True

    class APIConnectionError(Exception):
        pass

    assert is_failover_error(APIConnectionError('Connection error.')) is True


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


def test_a_wrapped_provider_error_is_found_through_its_cause():
    try:
        try:
            raise _StatusError(503)
        except _StatusError as inner:
            raise ValueError('An error occurred with the API') from inner
    except ValueError as wrapped:
        assert is_failover_error(wrapped) is True


def test_a_wrapped_bad_key_stays_a_bad_key():
    try:
        try:
            raise _StatusError(401)
        except _StatusError as inner:
            raise ValueError('An error occurred with the API') from inner
    except ValueError as wrapped:
        assert is_failover_error(wrapped) is False


# ---------------------------------------------------------------------------
# The host
# ---------------------------------------------------------------------------


def test_no_llm_node_is_refused():
    with pytest.raises(ValueError, match='at least 1 llm node'):
        _llm({})


def test_one_node_behaves_as_before():
    llm, instance = _llm({'llm_a': 'answer-a'})

    assert llm.invoke(object()) == 'answer-a'
    assert instance.calls == ['llm_a']


def test_one_node_that_fails_raises_its_own_error():
    boom = _StatusError(503)
    llm, instance = _llm({'llm_a': boom})

    with pytest.raises(_StatusError) as caught:
        llm.invoke(object())

    assert caught.value is boom
    assert instance.calls == ['llm_a']


def test_a_healthy_primary_never_touches_the_backup():
    llm, instance = _llm({'llm_a': 'answer-a', 'llm_b': 'answer-b'})

    assert llm.invoke(object()) == 'answer-a'
    assert instance.calls == ['llm_a']


def test_an_outage_on_the_primary_is_answered_by_the_backup():
    llm, instance = _llm({'llm_a': _StatusError(503), 'llm_b': 'answer-b'})

    assert llm.invoke(object()) == 'answer-b'
    assert instance.calls == ['llm_a', 'llm_b']


def test_the_node_that_answered_is_reported():
    llm, _ = _llm({'llm_a': _StatusError(429), 'llm_b': 'answer-b'})
    assert llm.invoke_with_node(object()) == ('answer-b', 'llm_b')

    llm, _ = _llm({'llm_a': 'answer-a', 'llm_b': 'answer-b'})
    assert llm.invoke_with_node(object()) == ('answer-a', 'llm_a')


def test_backups_are_tried_in_order():
    llm, instance = _llm({'llm_a': _StatusError(500), 'llm_b': TimeoutError('slow'), 'llm_c': 'answer-c'})

    assert llm.invoke(object()) == 'answer-c'
    assert instance.calls == ['llm_a', 'llm_b', 'llm_c']


def test_a_bad_key_on_the_primary_is_raised_without_trying_the_backup():
    bad_key = _StatusError(401, 'Incorrect API key provided')
    llm, instance = _llm({'llm_a': bad_key, 'llm_b': 'answer-b'})

    with pytest.raises(_StatusError) as caught:
        llm.invoke(object())

    assert caught.value is bad_key
    assert instance.calls == ['llm_a']


def test_a_bad_request_is_not_sent_to_the_backup_either():
    llm, instance = _llm({'llm_a': _StatusError(400), 'llm_b': 'answer-b'})

    with pytest.raises(_StatusError):
        llm.invoke(object())

    assert instance.calls == ['llm_a']


def test_when_every_model_is_down_the_last_error_is_raised():
    last = _StatusError(503, 'second provider is down too')
    llm, instance = _llm({'llm_a': _StatusError(503), 'llm_b': last})

    with pytest.raises(_StatusError) as caught:
        llm.invoke(object())

    assert caught.value is last
    assert instance.calls == ['llm_a', 'llm_b']


def test_a_bad_key_on_a_backup_is_raised_after_the_primary_failed_over():
    bad_key = _StatusError(401)
    llm, instance = _llm({'llm_a': _StatusError(503), 'llm_b': bad_key, 'llm_c': 'answer-c'})

    with pytest.raises(_StatusError) as caught:
        llm.invoke(object())

    assert caught.value is bad_key
    assert instance.calls == ['llm_a', 'llm_b']


def test_node_ids_lists_the_primary_first():
    llm, _ = _llm({'llm_a': 'a', 'llm_b': 'b'})
    assert llm.node_ids == ['llm_a', 'llm_b']
