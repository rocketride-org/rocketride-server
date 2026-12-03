# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Retry classification and error messages for the OpenAI-compatible driver.

``RateLimitError`` (via ``APIStatusError``) and ``APIConnectionError`` both subclass
``APIError``, so checking ``APIError`` first made their branches unreachable: a rate
limit or a dropped connection was never retried by ``ChatBase`` and got the generic
error message (#3546). On hosted models each request is still sent once, so those
errors stay non-retryable there.

The node is built with ``__new__`` so the tests never touch the engine ``Config``
plumbing: only ``is_retryable_error`` and ``map_exception`` are under test.

Run with::

    pytest nodes/test/llm_openai_api/test_openai_api_retryable_errors.py -v
"""

import importlib.util
import os

import pytest

pytest.importorskip('langchain_openai')
openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_openai_api', 'openai_client.py'
)


def _load_node_module():
    """Load openai_client.py standalone."""
    spec = importlib.util.spec_from_file_location('_llm_openai_api_client_retry', _MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_node = _load_node_module()
_REQUEST = httpx.Request('POST', 'https://example.test/v1/chat/completions')


def _status_error(cls, status):
    return cls('error', response=httpx.Response(status, request=_REQUEST), body=None)


def _make_chat(hosted):
    """A Chat with no __init__ plumbing, on hosted models or the node's own key."""
    chat = _node.Chat.__new__(_node.Chat)
    chat._hosted_models = hosted
    return chat


# (error, retryable with the node's own key, retryable on hosted models, mapped message)
CASES = [
    (_status_error(openai.AuthenticationError, 401), False, False, 'Invalid API key.'),
    (_status_error(openai.RateLimitError, 429), True, False, 'Rate limit exceeded. Please try again later.'),
    (openai.APIConnectionError(request=_REQUEST), True, False, 'Failed to connect to the API.'),
    (openai.APITimeoutError(request=_REQUEST), True, False, 'Failed to connect to the API.'),
    (_status_error(openai.InternalServerError, 500), False, False, 'An error occurred with the API.'),
]
_IDS = [type(case[0]).__name__ for case in CASES]


@pytest.mark.parametrize('error, own_key, hosted, message', CASES, ids=_IDS)
def test_is_retryable_error(error, own_key, hosted, message):
    """Rate limits and connection errors retry with the node's own key, never on hosted models."""
    assert _make_chat(hosted=False).is_retryable_error(error) is own_key
    assert _make_chat(hosted=True).is_retryable_error(error) is hosted


@pytest.mark.parametrize('error, own_key, hosted, message', CASES, ids=_IDS)
def test_map_exception(error, own_key, hosted, message):
    """Each openai error maps to its own message, not the generic APIError one."""
    mapped = _make_chat(hosted=False).map_exception(error)
    assert isinstance(mapped, ValueError)
    assert str(mapped) == message
