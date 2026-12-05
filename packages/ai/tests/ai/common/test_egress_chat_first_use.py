# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An egress chat names a failed OpenAI-SDK call in one fixed sentence (``EgressChat.first_use_error``).

The save-time probe that used to report a refused key or an unreachable API
is gone (R418), so the first call says it instead. Every converted
OpenAI-compatible LLM node (Kimi, MiniMax, GLM, GMI Cloud, Baidu Qianfan)
shows these sentences through its ``map_exception``. Each names the node,
the service and the fix by a fixed classification: the egress proxy's own
refusal, a refused key, a model that does not exist, a service that could
not be reached (timed out, TLS refused, unreachable), a rate limit, or any
other answer named by its HTTP status. None carries a host, a URL, a key or
the provider's own text; the provider's error rides as the sentence's
``__cause__``, so the log keeps it. An error that is not an answer from the
API (no status, or not the SDK's) is None: the node's base handles it.
"""

import ssl

import httpx
import pytest

from ai.common.egress_chat import CONNECTION_FIX, EgressChat

openai = pytest.importorskip('openai')

#: How the sentences below name the node and the service.
NODE = 'Test Node'
SERVICE = 'Test Service'

#: The provider's own text, which names a host and part of a key: it stays in the cause, never in the sentence.
RAW = 'Incorrect API key provided: sk-abc***xyz at https://api.provider.example/v1'

#: A request the errors below answer; its host must never reach a sentence.
REQUEST = httpx.Request('POST', 'http://127.0.0.1:7480/h/provider/v1/chat/completions')


def _status_error(cls, status, headers=None, body=None, content=None):
    """An openai status error as the SDK raises it, on a response of ``status`` carrying the provider's text."""
    if content is not None:
        response = httpx.Response(status, request=REQUEST, headers=headers or {}, content=content)
    else:
        payload = body if body is not None else {'error': {'message': RAW}}
        response = httpx.Response(status, request=REQUEST, headers=headers or {}, json=payload)
    return cls(RAW, response=response, body=body)


def _first_use(error, **kwargs):
    """The error a node's ``map_exception`` returns for ``error``, through the mixin's method."""
    return EgressChat().first_use_error(error, NODE, SERVICE, **kwargs)


def _assert_names_nothing(sentence):
    """A first-use sentence names no host, URL, key or provider text."""
    for leak in ('127.0.0.1', 'http', 'provider.example', 'sk-', 'Incorrect API key'):
        assert leak not in sentence, leak


# =============================================================================
# Each classification: its exact sentence, the call's error as its cause
# =============================================================================


@pytest.mark.parametrize(
    'error, sentence',
    [
        (
            _status_error(openai.AuthenticationError, 401),
            f'Test Node: Test Service refused the key: {CONNECTION_FIX}',
        ),
        (
            _status_error(openai.PermissionDeniedError, 403),
            f'Test Node: Test Service refused the key: {CONNECTION_FIX}',
        ),
        (
            _status_error(openai.NotFoundError, 404),
            "Test Node: the model does not exist at Test Service: check the node's Model",
        ),
        (
            openai.APITimeoutError(request=REQUEST),
            f'Test Node: could not reach Test Service (timed out): {CONNECTION_FIX}',
        ),
        (
            openai.APIConnectionError(message=RAW, request=REQUEST),
            f'Test Node: could not reach Test Service (unreachable): {CONNECTION_FIX}',
        ),
        (
            _status_error(openai.RateLimitError, 429),
            'Test Node: Test Service is limiting requests (rate limit): try again later',
        ),
        (
            _status_error(openai.InternalServerError, 502),
            'Test Node: Test Service answered with an error (HTTP 502): the run log holds its message',
        ),
        (
            _status_error(openai.BadRequestError, 400),
            'Test Node: Test Service answered with an error (HTTP 400): the run log holds its message',
        ),
    ],
    ids=['401', '403', '404', 'timeout', 'unreachable', 'rate-limit', 'server-error', 'bad-request'],
)
def test_each_classified_error_is_one_fixed_sentence_with_the_error_as_its_cause(error, sentence):
    mapped = _first_use(error)

    assert isinstance(mapped, ValueError)
    assert str(mapped) == sentence
    _assert_names_nothing(str(mapped))
    assert mapped.__cause__ is error


def test_the_fix_is_the_nodes_connection():
    assert CONNECTION_FIX == 'check the connection chosen for this node in Agent Connections'


def test_a_timeout_is_told_apart_from_the_connection_error_it_is():
    """``APITimeoutError`` subclasses ``APIConnectionError``: it must not read as unreachable."""
    error = openai.APITimeoutError(request=REQUEST)
    assert isinstance(error, openai.APIConnectionError)

    assert '(timed out)' in str(_first_use(error))


def test_a_node_names_its_own_fix_for_a_missing_model():
    model_fix = "check the node's Model, and the region of the connection chosen for this node in Agent Connections"

    mapped = _first_use(_status_error(openai.NotFoundError, 404), model_fix=model_fix)

    assert str(mapped) == f'Test Node: the model does not exist at Test Service: {model_fix}'


# =============================================================================
# TLS: an ssl.SSLError anywhere in the chain
# =============================================================================


def test_a_tls_failure_the_connection_error_was_raised_from_is_tls_refused():
    try:
        try:
            raise ssl.SSLCertVerificationError('certificate verify failed: api.provider.example')
        except ssl.SSLError as tls:
            raise openai.APIConnectionError(message=RAW, request=REQUEST) from tls
    except openai.APIConnectionError as raised:
        # `raised` is unbound when the except block ends: keep the error itself
        error = raised

    mapped = _first_use(error)

    assert str(mapped) == f'Test Node: could not reach Test Service (TLS refused): {CONNECTION_FIX}'
    _assert_names_nothing(str(mapped))
    assert mapped.__cause__ is error


def test_a_tls_failure_deeper_in_the_chain_through_its_context_is_tls_refused():
    """The SDK raises from httpx's ConnectError, which httpcore's SSLError was the context of."""
    transport = httpx.ConnectError('connect failed', request=REQUEST)
    transport.__context__ = ssl.SSLError(1, '[SSL: WRONG_VERSION_NUMBER] wrong version number')
    error = openai.APIConnectionError(message=RAW, request=REQUEST)
    error.__cause__ = transport

    assert '(TLS refused)' in str(_first_use(error))


def test_a_chain_that_loops_back_on_itself_ends_and_reads_as_unreachable():
    error = openai.APIConnectionError(message=RAW, request=REQUEST)
    transport = httpx.ConnectError('connect failed', request=REQUEST)
    error.__cause__ = transport
    transport.__cause__ = error

    mapped = _first_use(error)

    assert str(mapped) == f'Test Node: could not reach Test Service (unreachable): {CONNECTION_FIX}'


# =============================================================================
# The egress proxy's own refusal: shown in its words (see ai.egress.client.proxy_refusal)
# =============================================================================


def test_the_proxys_refusal_is_shown_as_the_proxy_words_it_not_as_a_refused_key():
    """A 403 the proxy wrote (no grant for the connection) is not the service refusing the key."""
    refusal = {'error': 'no_grant', 'message': 'no Test Service connection is chosen for this node'}
    error = _status_error(openai.PermissionDeniedError, 403, headers={'x-rr-proxy': 'refused'}, body=refusal)

    mapped = _first_use(error)

    assert str(mapped) == 'Test Node: no Test Service connection is chosen for this node'
    assert mapped.__cause__ is error


def test_a_proxy_refusal_with_no_body_is_shown_from_its_header():
    """An answer with no body (a HEAD's) carries the refusal as ``x-rr-proxy-error: <code>: <sentence>``."""
    headers = {'x-rr-proxy': 'refused', 'x-rr-proxy-error': 'rule: a rule of this org refuses the request'}
    error = _status_error(openai.PermissionDeniedError, 403, headers=headers, content=b'')

    assert str(_first_use(error)) == 'Test Node: a rule of this org refuses the request'


def test_a_proxy_refusal_with_no_words_names_its_status():
    error = _status_error(openai.PermissionDeniedError, 403, headers={'x-rr-proxy': 'refused'}, content=b'')

    assert str(_first_use(error)) == 'Test Node: the egress proxy refused the request (HTTP 403)'


def test_a_proxy_refusal_on_any_status_is_the_proxys_not_left_to_the_base():
    """The proxy's refusal is checked on every status error, before any classification of the status."""
    refusal = {'error': 'quota', 'message': 'the connection has used its quota for today'}
    error = _status_error(openai.RateLimitError, 429, headers={'x-rr-proxy': 'refused'}, body=refusal)

    assert str(_first_use(error)) == 'Test Node: the connection has used its quota for today'


def test_a_header_other_than_refused_is_not_the_proxys_refusal():
    error = _status_error(openai.AuthenticationError, 401, headers={'x-rr-proxy': 'relayed'})

    assert str(_first_use(error)) == f'Test Node: Test Service refused the key: {CONNECTION_FIX}'


def test_a_status_with_no_class_of_its_own_is_named_by_its_status():
    """A status the SDK has no subclass for (a 418) is still an answer: its status, never its body."""
    error = _status_error(openai.APIStatusError, 418)

    mapped = _first_use(error)

    assert str(mapped) == 'Test Node: Test Service answered with an error (HTTP 418): the run log holds its message'
    _assert_names_nothing(str(mapped))
    assert mapped.__cause__ is error


# =============================================================================
# Not an answer from the API: None, so the node's base handles it
# =============================================================================


@pytest.mark.parametrize(
    'error',
    [openai.APIError(RAW, REQUEST, body=None), ValueError('not an SDK error')],
    ids=['api-error-without-status', 'value-error'],
)
def test_an_error_that_is_not_an_answer_from_the_api_is_none(error):
    assert _first_use(error) is None
