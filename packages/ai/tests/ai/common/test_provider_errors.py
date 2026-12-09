# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Every sentence ``provider_errors.first_use_error`` gives, one test per classification.

Each error is the one the openai SDK itself raises: a status error made from
the provider's answer by the SDK (``_make_status_error_from_response``), the
SDK's own timeout and connection errors, and its status-less ``APIError``.
Nothing is sent: the client the status errors come from is aimed at a dead
local address and never called.

A sentence never carries the provider's raw text: a 401 carries none of it,
every other answer its sanitized words. The raw error is not chained to the
sentence either, so a traceback of the sentence shows nothing the provider
wrote.
"""

import ssl
import traceback

import httpx
import pytest

from ai.common.provider_errors import first_use_error

openai = pytest.importorskip('openai')

NODE = 'Test Node'
SERVICE = 'Test Service'

#: Where a refused key or an unreachable service is fixed, as the sentence names it.
FIX = 'check the connection chosen for this node in Agent Connections'

#: The part of a key a provider echoes in its refusal; it must reach no sentence.
MASKED = 'sk-abc***xyz'

#: A request the errors below answer; its host must never reach a sentence.
REQUEST = httpx.Request('POST', 'https://api.provider.example/v1/chat/completions')


def _answer(status, message=None):
    """The status error the openai SDK makes of an answer: its class by status, the body's message as its words."""
    if message is None:
        response = httpx.Response(status, request=REQUEST, content=b'')
    else:
        response = httpx.Response(status, request=REQUEST, json={'error': {'message': message}})
    client = openai.OpenAI(api_key='sk-test-placeholder', base_url='http://127.0.0.1:9/v1')
    return client._make_status_error_from_response(response)


def _sentence(error, **kwargs):
    """The sentence first_use_error gives for ``error``."""
    mapped = first_use_error(error, NODE, SERVICE, **kwargs)
    assert isinstance(mapped, ValueError)
    return str(mapped)


def test_a_401_says_the_key_was_refused_and_never_carries_the_providers_words():
    """A 401's body is the likeliest to echo the key, so its sentence quotes none of it."""
    assert _sentence(_answer(401, f'Incorrect API key provided: {MASKED}')) == (
        f'{NODE}: {SERVICE} refused the key: {FIX}'
    )


def test_a_403_says_the_key_was_refused_and_quotes_why():
    """A 403 keeps the refused-key lead and adds the provider's words: the plan or the region it was refused for."""
    assert _sentence(_answer(403, 'This model is not available on your plan')) == (
        f'{NODE}: {SERVICE} refused the key: {FIX} (This model is not available on your plan)'
    )


def test_a_404_names_the_missing_model_and_where_to_fix_it():
    """A 404 points at the node's Model by default, and quotes the provider."""
    assert _sentence(_answer(404, 'Model glm-9 not found')) == (
        f"{NODE}: the model does not exist at {SERVICE}: check the node's Model (Model glm-9 not found)"
    )


def test_a_404_takes_the_nodes_own_hint_for_a_missing_model():
    """A node whose models depend on its connection (a region, a host) names that too."""
    hint = "check the node's Model, and the region of the connection"
    assert _sentence(_answer(404, 'Model glm-9 not found'), model_fix=hint) == (
        f'{NODE}: the model does not exist at {SERVICE}: {hint} (Model glm-9 not found)'
    )


def test_a_404_with_no_words_names_the_model_alone():
    """With nothing from the provider, the sentence ends at the hint."""
    assert _sentence(_answer(404)) == f"{NODE}: the model does not exist at {SERVICE}: check the node's Model"


def test_a_400_names_its_status_and_quotes_the_provider():
    """Any other answer names its status, then the provider's words."""
    assert _sentence(_answer(400, 'temperature must be between 0 and 1')) == (
        f'{NODE}: {SERVICE} answered with an error (HTTP 400): temperature must be between 0 and 1'
    )


def test_an_answer_with_no_words_points_to_the_run_log():
    """With nothing from the provider, the sentence says where its message is."""
    assert _sentence(_answer(422)) == (
        f'{NODE}: {SERVICE} answered with an error (HTTP 422): the run log holds its message'
    )


def test_a_rate_limit_quotes_the_provider_in_place_of_the_advice():
    """A 429 may be an exhausted balance, which waiting does not cure: the provider's words say which."""
    assert _sentence(_answer(429, 'Your balance is exhausted')) == (
        f'{NODE}: {SERVICE} is limiting requests (rate limit): Your balance is exhausted'
    )


def test_a_rate_limit_with_no_words_advises_waiting():
    """With nothing from the provider, a rate limit says to try again later."""
    assert _sentence(_answer(429)) == f'{NODE}: {SERVICE} is limiting requests (rate limit): try again later'


def test_a_server_error_names_its_status_and_quotes_the_provider():
    """A 5xx names its status, then the provider's words, sanitized."""
    assert _sentence(_answer(503, 'Upstream https://backend.provider.example/v1 is overloaded')) == (
        f'{NODE}: {SERVICE} answered with an error (HTTP 503): Upstream <url> is overloaded'
    )


def test_a_timeout_says_the_service_could_not_be_reached_in_time():
    """A timeout is a connection error too; it is told apart and named."""
    assert _sentence(openai.APITimeoutError(request=REQUEST)) == f'{NODE}: could not reach {SERVICE} (timed out): {FIX}'


def test_a_connection_error_says_the_service_is_unreachable():
    """A connection error with no TLS failure in its chain reads as unreachable, and names no host."""
    error = openai.APIConnectionError(message='Connection error.', request=REQUEST)
    assert _sentence(error) == f'{NODE}: could not reach {SERVICE} (unreachable): {FIX}'


def test_a_connection_error_caused_by_tls_says_tls_was_refused():
    """A TLS failure anywhere in the chain reads as TLS refused."""
    error = openai.APIConnectionError(message='Connection error.', request=REQUEST)
    error.__cause__ = ssl.SSLError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed')
    assert _sentence(error) == f'{NODE}: could not reach {SERVICE} (TLS refused): {FIX}'


def test_an_error_that_is_not_the_sdks_is_left_to_the_node():
    """An error with no fixed classification gives None: the node's base handles it."""
    assert first_use_error(ValueError('not an answer'), NODE, SERVICE) is None


def test_a_status_less_sdk_error_is_named_with_its_sanitized_words():
    """An APIError with no status (an error event inside a stream) gets the sentence, its text sanitized."""
    error = openai.APIError(
        f'upstream failed for key {MASKED} at https://backend.provider.example/v1', REQUEST, body=None
    )
    assert _sentence(error) == f'{NODE}: {SERVICE} answered with an error: upstream failed for key <redacted> at <url>'


def test_an_answer_the_sdk_could_not_read_is_named_too():
    """APIResponseValidationError (a body that does not parse) is status-less too: it gets the sentence."""
    response = httpx.Response(200, request=REQUEST, content=b'not json')
    error = openai.APIResponseValidationError(response=response, body=None)
    assert _sentence(error) == f'{NODE}: {SERVICE} answered with an error: {error.message}'


def test_a_status_less_error_with_no_words_points_to_the_run_log():
    """With nothing to quote, the status-less sentence says where its message is."""
    error = openai.APIError('', REQUEST, body=None)
    assert _sentence(error) == f'{NODE}: {SERVICE} answered with an error: the run log holds its message'


def test_the_raw_error_is_not_chained_to_the_sentence():
    """Raised from the node's handler, the sentence's traceback shows nothing the provider wrote."""
    raw = _answer(401, f'Incorrect API key provided: {MASKED}')
    with pytest.raises(ValueError) as caught:
        try:
            raise raw
        except openai.APIError as error:
            raise first_use_error(error, NODE, SERVICE)
    mapped = caught.value
    assert mapped.__cause__ is None
    assert mapped.__suppress_context__ is True
    rendered = ''.join(traceback.format_exception(mapped))
    assert MASKED not in rendered
    assert 'Incorrect API key' not in rendered
