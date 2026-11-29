# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Retry classification and error messages for the Qwen (DashScope) driver.

``RateLimitError`` (via ``APIStatusError``) and ``APIConnectionError`` both subclass
``APIError``, so checking ``APIError`` first made their branches unreachable: a rate
limit or a dropped connection was never retried by ``ChatBase`` and got the generic
error message (#3546).

The node is built with ``__new__`` so the tests never touch the engine ``Config``
plumbing: only ``is_retryable_error`` and ``map_exception`` are under test.

Run with::

    pytest nodes/test/llm_qwen/test_qwen_retryable_errors.py -v
"""

import importlib.util
import os

import pytest

pytest.importorskip('langchain_openai')
openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_qwen', 'qwen_client.py'
)


def _load_node_module():
    """Load qwen_client.py standalone."""
    spec = importlib.util.spec_from_file_location('_llm_qwen_client_retry', _MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_node = _load_node_module()
_REQUEST = httpx.Request('POST', 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions')


def _status_error(cls, status):
    return cls('error', response=httpx.Response(status, request=_REQUEST), body=None)


# (error, retryable, mapped message)
CASES = [
    (_status_error(openai.AuthenticationError, 401), False, 'Invalid DashScope API key.'),
    (_status_error(openai.RateLimitError, 429), True, 'Rate limit exceeded. Please try again later.'),
    (openai.APIConnectionError(request=_REQUEST), True, 'Failed to connect to the DashScope API.'),
    (openai.APITimeoutError(request=_REQUEST), True, 'Failed to connect to the DashScope API.'),
    (_status_error(openai.InternalServerError, 500), False, 'An error occurred with the DashScope API.'),
]
_IDS = [type(case[0]).__name__ for case in CASES]


@pytest.mark.parametrize('error, retryable, message', CASES, ids=_IDS)
def test_is_retryable_error(error, retryable, message):
    """Rate limits and connection errors are retried; auth and other API errors are not."""
    chat = _node.Chat.__new__(_node.Chat)
    assert chat.is_retryable_error(error) is retryable


@pytest.mark.parametrize('error, retryable, message', CASES, ids=_IDS)
def test_map_exception(error, retryable, message):
    """Each openai error maps to its own message, not the generic APIError one."""
    mapped = _node.Chat.__new__(_node.Chat).map_exception(error)
    assert isinstance(mapped, ValueError)
    assert str(mapped) == message
