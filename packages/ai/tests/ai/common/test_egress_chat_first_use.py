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
other answer named by its HTTP status. Every answer but a 401 carries the
provider's own message, sanitized by ``sanitize_provider_message`` (no URL,
no key, whole or masked, one line of at most 300 characters), so a caller
learns why. None carries a host, a URL or a key; the
provider's error rides as the sentence's ``__cause__``, so the log keeps it.
An error that is not an answer from the API (no status, or not the SDK's) is
None: the node's base handles it.
"""

import ssl

import httpx
import pytest

from ai.common.egress_chat import CONNECTION_FIX, PROVIDER_MESSAGE_LIMIT, EgressChat, sanitize_provider_message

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


def _answer(status, payload=None, content=b''):
    """
    The status error the openai SDK itself makes of an answer: its class by status, its body's ``error`` as ``body``.

    ``payload`` is the JSON body; with none, the body is ``content`` (empty by default: an answer with no words).
    """
    if payload is not None:
        response = httpx.Response(status, request=REQUEST, json=payload)
    else:
        response = httpx.Response(status, request=REQUEST, content=content)
    client = openai.OpenAI(api_key='sk-test-placeholder', base_url='http://127.0.0.1:1/v1')
    return client._make_status_error_from_response(response)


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
            _answer(403),
            f'Test Node: Test Service refused the key: {CONNECTION_FIX}',
        ),
        (
            _answer(404),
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
            _answer(429),
            'Test Node: Test Service is limiting requests (rate limit): try again later',
        ),
        (
            _answer(502),
            'Test Node: Test Service answered with an error (HTTP 502): the run log holds its message',
        ),
        (
            _answer(400),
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

    mapped = _first_use(_answer(404), model_fix=model_fix)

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


def test_a_status_with_no_class_of_its_own_is_named_by_its_status_and_the_providers_words():
    """A status the SDK has no subclass for (a 418) is still an answer: its status, then its sanitized message."""
    error = _answer(418, {'error': {'message': RAW}})
    assert type(error) is openai.APIStatusError

    mapped = _first_use(error)

    assert str(mapped) == (
        'Test Node: Test Service answered with an error (HTTP 418): Incorrect API key provided: <redacted> at <url>'
    )
    assert mapped.__cause__ is error


# =============================================================================
# The provider's own words: on every answer but a refused key, sanitized
# =============================================================================


@pytest.mark.parametrize(
    'error, sentence',
    [
        (
            _answer(400, {'error': {'message': "This model's maximum context length is 131072 tokens", 'type': 'x'}}),
            "Test Node: Test Service answered with an error (HTTP 400): This model's maximum context length is "
            '131072 tokens',
        ),
        (
            _answer(422, {'message': 'temperature must be between 0 and 1'}),
            'Test Node: Test Service answered with an error (HTTP 422): temperature must be between 0 and 1',
        ),
        (
            _answer(502, {'error': {'message': 'upstream model server overloaded'}}),
            'Test Node: Test Service answered with an error (HTTP 502): upstream model server overloaded',
        ),
        (
            _answer(503, content=b'Service Unavailable'),
            'Test Node: Test Service answered with an error (HTTP 503): Service Unavailable',
        ),
        (
            _answer(404, {'error': {'message': 'Model glm-9 not found'}}),
            "Test Node: the model does not exist at Test Service: check the node's Model (Model glm-9 not found)",
        ),
        (
            _answer(429, {'error': {'message': 'Your account balance is insufficient'}}),
            'Test Node: Test Service is limiting requests (rate limit): Your account balance is insufficient',
        ),
    ],
    ids=['400', '422', '502', '503-text', '404', '429-balance'],
)
def test_an_answer_carries_the_providers_own_message(error, sentence):
    mapped = _first_use(error)

    assert str(mapped) == sentence
    assert mapped.__cause__ is error


def test_the_providers_message_is_read_from_a_body_kept_whole():
    """A body whose ``error`` object was not unwrapped (an SDK other than openai's 2.x) is read the same way."""
    payload = {'error': {'message': 'unknown parameter: foo'}}
    response = httpx.Response(400, request=REQUEST, json=payload)
    error = openai.BadRequestError('Error code: 400', response=response, body=payload)

    assert str(_first_use(error)) == 'Test Node: Test Service answered with an error (HTTP 400): unknown parameter: foo'


def test_the_providers_message_names_no_url_and_no_key():
    said = (
        'Unknown parameter "foo"; see https://api.provider.example/v1/docs or api.provider.example/v2/x. '
        'Key sk-abc***xyz, header Authorization: Bearer abc.def-ghi, id 0123456789abcdefghijABCDEFGH'
    )

    mapped = _first_use(_answer(400, {'error': {'message': said}}))

    assert str(mapped) == (
        'Test Node: Test Service answered with an error (HTTP 400): Unknown parameter "foo"; see <url> or <url>. '
        'Key <redacted>, header Authorization: Bearer <redacted>, id <redacted>'
    )
    _assert_names_nothing(str(mapped))


def test_an_overlong_provider_message_is_cut_to_the_limit_with_an_ellipsis():
    mapped = _first_use(_answer(400, {'error': {'message': 'too long ' * 100}}))

    lead = 'Test Node: Test Service answered with an error (HTTP 400): '
    said = str(mapped).removeprefix(lead)
    assert str(mapped).startswith(lead)
    assert len(said) <= PROVIDER_MESSAGE_LIMIT and said.endswith('…')
    assert said.startswith('too long too long')


@pytest.mark.parametrize('status', [400, 422, 500])
def test_an_answer_with_no_words_points_to_the_run_log(status):
    mapped = _first_use(_answer(status, content=b'   '))

    assert str(mapped) == (
        f'Test Node: Test Service answered with an error (HTTP {status}): the run log holds its message'
    )


#: An OpenAI-style refusal that echoes the masked key it refused and links to where keys are made.
_ECHOES_THE_KEY = {
    'error': {
        'message': 'Incorrect API key provided: sk-proj-********************abcd. You can find your API key at '
        'https://platform.openai.com/account/api-keys.',
        'type': 'invalid_request_error',
        'code': 'invalid_api_key',
    }
}


def test_a_401_never_carries_the_providers_words():
    """A 401 only says the key is wrong, and its body is the likeliest to echo the key: the fixed sentence alone."""
    mapped = _first_use(_answer(401, _ECHOES_THE_KEY))

    assert str(mapped) == f'Test Node: Test Service refused the key: {CONNECTION_FIX}'


def test_a_403_that_echoes_a_masked_key_shows_no_fragment_of_it_and_no_url():
    error = _answer(403, _ECHOES_THE_KEY)
    assert type(error) is openai.PermissionDeniedError

    mapped = _first_use(error)

    assert str(mapped) == (
        f'Test Node: Test Service refused the key: {CONNECTION_FIX} '
        '(Incorrect API key provided: <redacted>. You can find your API key at <url>.)'
    )
    for fragment in ('sk-', 'proj', '***', 'abcd', 'platform.openai.com', 'api-keys', 'http'):
        assert fragment not in str(mapped), fragment
    assert mapped.__cause__ is error


@pytest.mark.parametrize(
    'said',
    [
        'The model `glm-4-plus` is not available on your current plan.',
        'Access from your region is not permitted for this model.',
        'Your account has been suspended. Contact support.',
    ],
    ids=['plan', 'region', 'account'],
)
def test_a_403_says_why_the_key_was_refused_in_the_providers_words(said):
    """The fix may be the plan, the region or the account, so a 403 shows the provider's reason, readable."""
    mapped = _first_use(_answer(403, {'error': {'message': said, 'type': 'permission_denied'}}))

    assert str(mapped) == f'Test Node: Test Service refused the key: {CONNECTION_FIX} ({said})'


# =============================================================================
# sanitize_provider_message
# =============================================================================


@pytest.mark.parametrize(
    'text, sanitized',
    [
        ('context length exceeded', 'context length exceeded'),
        ('see https://api.example.com/v1/docs.', 'see <url>.'),
        ('at wss://gw.example/x?k=1, or ws://a', 'at <url>, or <url>'),
        ('(api.example.com/v1/chat)', '(<url>)'),
        ('host 10.0.0.5:8080/v1 refused', 'host <url> refused'),
        ('key at my-deploy.gmi-serving.com is bad', 'key at <host> is bad'),
        ('visit platform.example.com. or 10.0.0.5:8080', 'visit <host>. or <host>'),
        ('Invalid value at messages.0.content (config.json)', 'Invalid value at messages.0.content (config.json)'),
        ('Authorization: Bearer eyJhbGciOi.abc_def', 'Authorization: Bearer <redacted>'),
        ('keys sk-abc***xyz xai-AB12 AIzaSyA-1 pk-live_1 lx_abc tk_x', 'keys ' + ' '.join(['<redacted>'] * 6)),
        ('token 0123456789abcdefghijABCD done', 'token <redacted> done'),
        ('short 0123456789abcdefghijABC done', 'short 0123456789abcdefghijABC done'),
        ('task-runner, gpt-4.1, glm-4.5-air, e.g. this', 'task-runner, gpt-4.1, glm-4.5-air, e.g. this'),
        ('  many \n\t spaces  ', 'many spaces'),
        ('', ''),
        (
            'sk-...abcd, sk-****abcd, sk-proj-***********abcd, xai-...WXYZ, AIza****1234, sk-…abcd.',
            '<redacted>, <redacted>, <redacted>, <redacted>, <redacted>, <redacted>.',
        ),
        ('masked ab12****wxyz and ****abcd', 'masked <redacted> and <redacted>'),
        (
            'key: abc123, token=xyz; api_key=s3cr3t x-api-key ab12cd',
            'key: <redacted>, token=<redacted>; api_key=<redacted> x-api-key <redacted>',
        ),
        ('Token: "q1w2e3".', 'Token: "<redacted>".'),
        ('Authorization: Basic dXNlcjpwYXNz', 'Authorization: Basic <redacted>'),
        (
            'the key has expired; the token limit is 4096; a bearer token expired; the Basic plan',
            'the key has expired; the token limit is 4096; a bearer token expired; the Basic plan',
        ),
    ],
    ids=[
        'plain',
        'https-url',
        'ws-urls',
        'bare-host-path',
        'ip-path',
        'bare-host',
        'bare-host-and-ip',
        'parameter-path-kept',
        'bearer',
        'prefixed-keys',
        'long-run',
        '23-chars-kept',
        'look-alikes-kept',
        'whitespace',
        'empty',
        'masked-prefixed-keys',
        'masked-unprefixed',
        'labelled-values',
        'labelled-quoted',
        'basic-pair',
        'label-words-kept',
    ],
)
def test_the_sanitizer(text, sanitized):
    assert sanitize_provider_message(text) == sanitized


def test_the_sanitizer_cuts_to_the_limit_and_never_leaves_half_a_placeholder():
    # The cut at 299 characters falls inside "<redacted>": the half is dropped, never shown as text
    text = 'a ' * 147 + 'sk-0123456789'
    sanitized = sanitize_provider_message(text)

    assert len(sanitized) <= PROVIDER_MESSAGE_LIMIT
    assert sanitized.endswith('a…')
    assert '<' not in sanitized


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
