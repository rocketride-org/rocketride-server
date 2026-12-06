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

The sanitizer is held to every probe of the 341 review, keeps model ids and
parameter names readable, cuts its own input to its scan limit before any
pattern runs, and runs in linear time; every chat's failure warning
(``ChatBase._with_retries``) goes through it too.
"""

import re
import ssl
import time

import httpx
import pytest

from ai.common import egress_chat
from ai.common.egress_chat import (
    _RAW_SCAN_LIMIT,
    CONNECTION_FIX,
    PROVIDER_MESSAGE_LIMIT,
    EgressChat,
    _scan_window,
    sanitize_provider_message,
)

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


#: The 341 review's probes (C:/tmp/review-341c/run/s2.py and san.py), each with what the sanitizer must make of it.
#: A row that keeps a word says why in the sanitizer's rules: a plain word after a bare label or "Bearer" ("key
#: abcdef", "Bearer abc"), a plural or another word that is no label ("keys:", "tokens:", "monkey:"), a value in
#: angle brackets (a placeholder's shape), the egress placeholder key itself (rr-egress, not a secret), a model id.
_REVIEW_PROBES = [
    # A Z.ai key is <32 hex>.<16 characters>: the dotted pair goes whole
    ('apikey 0123456789abcdef0123456789abcdef.AbCdEf0123456789 is invalid', 'apikey <redacted> is invalid'),
    # Chinese labels and the full-width colon
    ('API Key：abcd1234efgh 无效', 'API Key：<redacted> 无效'),
    ('无效的令牌 abcd1234efgh5678', '无效的令牌 <redacted>'),
    ('api key is abc123def456', 'api key is <redacted>'),
    # A JWT goes whole, however short its parts
    ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N', '<redacted>'),  # gitleaks:allow
    ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.abc123def456ghi789', '<redacted>'),
    # A made-up Baidu key, built from parts so no secret scanner reads the fixture as a real one
    (
        'bce-v3/' + 'ALTAK-' + 'abcdefghijklmnopqrstu' + '/' + '0123456789abcdef' * 2 + '01234567',
        'bce-v3/<redacted>/<redacted>',
    ),
    # An AWS access key id and its base64 secret
    ('AKIAIOSFODNN7EXAMPLE / wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', '<redacted> / <redacted>'),
    # The providers' hosts, on every top-level domain they use, the proxy's own address and path
    (
        'see docs.bigmodel.cn/api or platform.moonshot.cn/console, contact api@z.ai',
        'see <url> or <url>, contact api@<host>',
    ),
    ('endpoint foo.gmi-serving.com not ready', 'endpoint <host> not ready'),
    ('api.minimax.chat down', '<host> down'),
    ('api.minimaxi.com', '<host>'),
    ('host rr-egress-proxy:8443 refused', 'host <host> refused'),
    ('http://[fd00::1]:8443/h/zai/x', '<url>'),
    ('upstream 10.1.2.3:8443', 'upstream <host>'),
    ('qianfan.baidubce.com/v2', '<url>'),
    ('aip.baidubce.com:443/x?access_token=24.abc', '<url>'),
    # Scheme words and labelled values
    ('Authorization header "Bearer abcdefgh12" invalid', 'Authorization header "Bearer <redacted>" invalid'),
    ('authorization=Basic\tdXNlcjpwYXNz', 'authorization=Basic <redacted>'),
    ('Proxy-Authorization: Basic dXNlcjpwYXNz', 'Proxy-Authorization: Basic <redacted>'),
    ('Authorization: Basic', 'Authorization: Basic'),
    ('x-api-key: "abc def"', 'x-api-key: "<redacted>"'),
    ('key: a b', 'key: <redacted> b'),
    ('password=hunter2&token=abc', 'password=<redacted>&token=<redacted>'),
    ('token=abc&secret=hunter2', 'token=<redacted>&secret=<redacted>'),
    # Prefix look-alikes stay
    ('sk- abc', 'sk- abc'),
    ('sk-', 'sk-'),
    ('the task-key', 'the task-key'),
    ('risk-free talk_to pk-3', 'risk-free talk_to <redacted>'),
    ('ask-me', 'ask-me'),
    ('desk-top', 'desk-top'),
    # Model ids stay (L6)
    ('model moonshot-v1-8k-vision-preview-2024 not found', 'model moonshot-v1-8k-vision-preview-2024 not found'),
    (
        'The model `deepseek-ai/DeepSeek-V3-0324-turbo` does not exist',
        'The model `deepseek-ai/DeepSeek-V3-0324-turbo` does not exist',
    ),
    ('requested model ernie-4.5-turbo-128k-preview-latest', 'requested model ernie-4.5-turbo-128k-preview-latest'),
    ('request id: 20240101123456789abcdef01', 'request id: <redacted>'),
    (
        'Incorrect API key provided: sk-proj-abcdEFGH1234wxyz. You can find your API key at '  # gitleaks:allow
        'https://platform.openai.com/account/api-keys.',
        'Incorrect API key provided: <redacted>. You can find your API key at <url>.',
    ),
    ('Incorrect API key provided: sk-proj-abc...wxyz', 'Incorrect API key provided: <redacted>'),
    ('bad sk-****abcd', 'bad <redacted>'),
    ('key sk-live-123456', 'key <redacted>'),
    ('key abc123', 'key <redacted>'),
    ('key abcdef', 'key abcdef'),
    ('Authorization: Bearer eyJhbGciOi.eyJzdWIi.sig', 'Authorization: Bearer <redacted>'),
    ('Authorization: eyJhbGciOi.eyJzdWIi', 'Authorization: <redacted>'),
    ('bearer abcdef', 'bearer abcdef'),
    ('Bearer abcdef.', 'Bearer abcdef.'),
    ('api_key=abc123', 'api_key=<redacted>'),
    ('"api-key":"abc"', '"api-key":"<redacted>"'),
    ('{"api_key": "abc def"}', '{"api_key": "<redacted>"}'),
    ('x-api-key abc123', 'x-api-key <redacted>'),
    ('x-api-key abcdef', 'x-api-key abcdef'),
    ('x-api-key: abcdef', 'x-api-key: <redacted>'),
    ('token: ghp_abcdefghij', 'token: <redacted>'),
    ('ghp_abcdefghij1234 is bad', '<redacted> is bad'),
    ('AKIAIOSFODNN7EXAMPLE not authorized', '<redacted> not authorized'),
    (
        'secret=hunter2 password: hunter2 apikey=abc123 api key is abc123',
        'secret=<redacted> password: <redacted> apikey=<redacted> api key is <redacted>',
    ),
    ('apikey abc123', 'apikey <redacted>'),
    ('APIKEY=abc123', 'APIKEY=<redacted>'),
    ('access_token=abc123', 'access_token=<redacted>'),
    ('accesstoken=abc123', 'accesstoken=<redacted>'),
    ('secret_key=abc', 'secret_key=<redacted>'),
    ('keys: abc123', 'keys: abc123'),
    # A user and password before a host, with or without a scheme
    ('https://user:pass@host/ failed', '<url> failed'),
    ('user:pass@host.com failed', '<url> failed'),
    ('user:pass@10.0.0.1:8080', '<url>'),
    ('https://api.x.com/v1?api_key=SECRET1 failed', '<url> failed'),
    ('call http://127.0.0.1:41233/h/openai/v1/chat failed', 'call <url> failed'),
    ('/h/openai/v1/chat/completions not found', '<url> not found'),
    ('localhost:41233/h/openai/v1', '<url>'),
    ('host localhost:41233 refused', 'host <host> refused'),
    ('egress-proxy:8080', '<host>'),
    ('proxy at rr-proxy.svc.cluster.local:8080', 'proxy at <host>'),
    ('[::1]:8080/h/x', '<url>'),
    ('fe80::1 x', '<host> x'),
    ('deadbeefdeadbeefdeadbeefdeadbeefdeadbeef', '<redacted>'),
    ('YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXo+/abc==', '<redacted>'),
    ('abc+def/ghi+jkl/mno+pqr/stu+vwx/yz0+123/456=', '<redacted>'),
    # Percent-encoded text is decoded first
    ('sk%2Dproj%2Dabcdef123456', '<redacted>'),
    ('api_key%3Dabc123', 'api_key=<redacted>'),
    ('https%3A%2F%2Fapi.x.com%2Fv1', '<url>'),
    ('you sent rr-egress as the key', 'you sent rr-egress as the key'),
    ('Incorrect API key provided: rr-egress.', 'Incorrect API key provided: rr-egress.'),
    ('Invalid key "rr-egress"', 'Invalid key "<redacted>"'),
    ('line1\nkey:\nsk-abc\nline3', 'line1 key: <redacted> line3'),
    ('key:\n  hunter2', 'key: <redacted>'),
    (
        '{"error":{"message":"bad key sk-abc123","code":"x","key":"hunter2"}}',
        '{"error":{"message":"bad key <redacted>","code":"x","key":"<redacted>"}}',
    ),
    ('key=<hunter2>', 'key=<hunter2>'),
    ('key: <secret', 'key: <secret'),
    ('token Basic abc', 'token Basic abc'),
    ('authorization: Basic dXNlcjpwYXNz', 'authorization: Basic <redacted>'),
    ('Basic dXNlcjpwYXNz', 'Basic <redacted>'),
    ('authorization Bearer', 'authorization Bearer'),
    ('Authorization: Token abc123def', 'Authorization: Token <redacted>'),
    ('Authorization: ApiKey abc123', 'Authorization: ApiKey <redacted>'),
    ('Authorization: Bearer', 'Authorization: Bearer'),
    ('Bearer  token expired', 'Bearer token expired'),
    ('Bearer abc', 'Bearer abc'),
    ('bearer Token.', 'bearer Token.'),
    ('Bearer SECRETWORD and more', 'Bearer SECRETWORD and more'),
    ('the key is hunter2', 'the key is <redacted>'),
    ('Your key (hunter2) is bad', 'Your key (<redacted>) is bad'),
    ('key hunterTwo', 'key hunterTwo'),
    ('key "hunter"', 'key "hunter"'),
    ('password hunter2', 'password <redacted>'),
    ('pk_live_abcdef123', '<redacted>'),
    ('sk_live_abcdef12345', '<redacted>'),  # gitleaks:allow
    ('rk_live_abc123', '<redacted>'),
    ('gsk_abcdefgh1234', '<redacted>'),
    ('hf_abcdefghijklm', '<redacted>'),
    ('xoxb-1234-abcd', '<redacted>'),
    ('AIzaSyA-abc', '<redacted>'),
    ('Sk-ABC123', '<redacted>'),
    ('SK-abc123', '<redacted>'),
    ('org-abc123 project proj_abc', 'org-abc123 project proj_abc'),
    ('request id req_0123456789abcdef0123', 'request id <redacted>'),
    ('model gpt-4.1 at messages.0.content config.json', 'model gpt-4.1 at messages.0.content config.json'),
    ('api.minimax.chat', '<host>'),
    ('api.z.ai/api/paas', '<url>'),
    ('open.bigmodel.cn', '<host>'),
    ('foo.bar.baz.qianfan.baidubce.com.', '<host>.'),
    ('aip.baidubce.com', '<host>'),
    ('my-bucket.s3.amazonaws.com', '<host>'),
    ('x.io', '<host>'),
    ('e.g. this', 'e.g. this'),
    ('ver 1.2.3.4', 'ver <host>'),
    ('node.js', 'node.js'),
    ('host.docker.internal:8080', '<host>'),
    ('api.moonshot.cn:443', '<host>'),
    ('kubernetes.default.svc', '<host>'),
    ('ＡＢＣ', 'ＡＢＣ'),
    ('key：hunter2', 'key：<redacted>'),
    ('key = hunter2', 'key = <redacted>'),
    ('key  hunter2x1', 'key <redacted>'),
    ('key\thunter22', 'key <redacted>'),
    ('KEY:hunter2', 'KEY:<redacted>'),
    ('monkey: banana', 'monkey: banana'),
    ('tokens: 4096', 'tokens: 4096'),
    ('max_tokens: 4096', 'max_tokens: 4096'),
    ('token limit 8192', 'token limit 8192'),
    ('token 8192 exceeded', 'token 8192 exceeded'),
    (
        "This model's maximum context length is 8192 tokens. However, you requested 9000 tokens (8000 in the "
        'messages, 1000 in the completion).',
        "This model's maximum context length is 8192 tokens. However, you requested 9000 tokens (8000 in the "
        'messages, 1000 in the completion).',
    ),
    ('Invalid value for key temperature2', 'Invalid value for key <redacted>'),
    # The word after "unknown key" is the parameter the provider did not accept (L6)
    ('Unknown key max_tokens2 in request', 'Unknown key max_tokens2 in request'),
    ('unknown key "foo_bar"', 'unknown key "foo_bar"'),
    ('token count 5', 'token count 5'),
    ('key id abc123', 'key id abc123'),
    # GoHighLevel's Private Integration Token (Status, 2026-12-05): pit- and a UUID-like value, whole or masked
    (
        'Invalid Private Integration Token pit-3f6c2a1e-9b4d-4e7a-8c21-5d0f9e8a7b6c for this location',
        'Invalid Private Integration Token <redacted> for this location',
    ),
    ('token pit-...abcd expired; pit-****abcd revoked.', 'token <redacted> expired; <redacted> revoked.'),
    ('the pit-stop and pit-stop-crew', 'the pit-stop and pit-stop-crew'),
    # A quoted secret with a host inside goes whole: the labelled rule runs before the host rule (CodeRabbit #3749)
    ('token "abc1 host.example.com def ghi"', 'token "<redacted>"'),
    ('token "plain host.example.com def ghi"', 'token "<redacted>"'),
    # ... and one with a URL inside
    ('api key: "sk-live https://evil.example/x?y=1 rest"', 'api key: "<redacted>"'),
    # A URL with a labelled secret in its query goes whole as a URL, its tail with it
    ('see https://api.example.com/v1?token=abcd1234efgh&x=1 now', 'see <url> now'),
    ('https://github.com/o/r?token=ghp_secret', '<url>'),
    # A labelled value that is a URL goes whole as a URL, a signed query with it (CodeRabbit #3749 round 2)
    ('token=https://api.example.com/check?x=1&sig=ab12cd', 'token=<url>'),
    ('key: https://a.example.com/x?y=1&secret=zz9', 'key: <url>'),
    # A quoted secret broken by a line, or with no closing quote: to the next quote, or the whole rest
    ('token "abc def\nghi" end', 'token "<redacted>" end'),
    ('secret "unterminated value with words and https://x.example/path', 'secret "<redacted>'),
    # A form body's labels are no URL's: each value goes
    ('password=hunter2&token=abc', 'password=<redacted>&token=<redacted>'),
]


@pytest.mark.parametrize('text, sanitized', _REVIEW_PROBES)
def test_every_review_probe(text, sanitized):
    assert sanitize_provider_message(text) == sanitized


@pytest.mark.parametrize(
    'text',
    [
        'model moonshot-v1-8k-vision-preview-2024 not found',
        'model glm-4.5-air not found',
        'model kimi-k2-0905-preview not found',
        'model DeepSeek-R1-Distill-Qwen-32B-Preview not found',
        'model ernie-4.5-turbo-128k-preview-latest not found',
        'Unknown parameter: parallel_tool_calls_enabled_for_this_request',
        'Invalid parameter response_format_json_schema_strict',
        'Unknown key max_tokens2 in request',
        'resource projects/123456/databases/default/documents not found',
    ],
    ids=[
        'moonshot',
        'glm',
        'kimi',
        'deepseek-mixed-case',
        'ernie-dotted',
        'snake-param',
        'invalid-param',
        'unknown-key',
        'resource-path',
    ],
)
def test_a_model_id_or_parameter_name_is_never_redacted(text):
    """A model id or a parameter's name is what the caller must fix: it reads whatever its length (L6)."""
    assert sanitize_provider_message(text) == text


@pytest.mark.parametrize(
    'text, sanitized',
    [
        ('id 0f8fad5b-d9cb-469f-a165-70867728950e x', 'id <redacted> x'),
        ('key part xKzP-qWeR-tYuI-oPaS-dFgH-jKlZ end', 'key part <redacted> end'),
        ('chunks Ab3dE5gH-Jk7mN9pQ-Rs2tU4vW-xyz end', 'chunks <redacted> end'),
        ('Unknown key sk-abcdef123', 'Unknown key <redacted>'),
    ],
    ids=['uuid', 'mixed-case-chunks', 'mixed-chunks-and-a-word', 'unknown-key-still-a-key'],
)
def test_a_key_shaped_like_a_name_is_still_redacted(text, sanitized):
    """A UUID (a legacy Pinecone key is one) or a key in hyphenated chunks is no model id; nor is "unknown key"'s."""
    assert sanitize_provider_message(text) == sanitized


@pytest.mark.parametrize(
    'text, sanitized',
    [
        # Notion's answer for a page the integration cannot see: the id is what the caller needs
        (
            'Could not find page with ID: 0f8fad5b-d9cb-469f-a165-70867728950e. Make sure the relevant pages '
            'and databases are shared with your integration.',
            'Could not find page with ID: 0f8fad5b-d9cb-469f-a165-70867728950e. Make sure the relevant pages '
            'and databases are shared with your integration.',
        ),
        ('id 0F8FAD5B-D9CB-469F-A165-70867728950E x', 'id 0F8FAD5B-D9CB-469F-A165-70867728950E x'),
        # Even so, a UUID labelled as a key, or after a key's prefix, is still a key
        ('invalid api key 0f8fad5b-d9cb-469f-a165-70867728950e', 'invalid api key <redacted>'),
        ('token pit-0f8fad5b-d9cb-469f-a165-70867728950e bad', 'token <redacted> bad'),
        # Not a canonical UUID: one hex group too long, or a non-hex letter
        ('id 0f8fad5b-d9cb-469f-a165-70867728950e0 x', 'id <redacted> x'),
        ('id 0f8fad5b-d9cb-469f-a165-70867728950g x', 'id <redacted> x'),
    ],
    ids=['notion-page-id', 'upper-case', 'labelled-key', 'pit-prefixed', 'long-group', 'non-hex'],
)
def test_a_caller_that_keeps_uuids_keeps_a_bare_one_only(text, sanitized):
    """keep_uuids (Notion's caller): a bare canonical UUID is an object's id and reads; nothing else changes."""
    assert sanitize_provider_message(text, keep_uuids=True) == sanitized


def test_a_word_the_scan_limit_cuts_is_dropped_whole():
    """Text past the scan limit is cut before any pattern runs, and a key the cut splits never shows its head."""
    head = 'w ' * ((_RAW_SCAN_LIMIT - 10) // 2)
    # The cut at the limit falls ten characters into the key, which would be short of the 24-character rule
    text = head + '0123456789abcdefghijABCDEFGHIJ tail'

    assert _scan_window(text) == head
    assert '0123456789' not in sanitize_provider_message(text)


def test_a_word_that_ends_at_the_scan_limit_is_kept():
    text = 'w ' * ((_RAW_SCAN_LIMIT - 4) // 2) + 'word' + ' tail' * 10

    assert _scan_window(text).endswith('word')


def test_a_megabyte_of_error_page_sanitizes_at_once():
    """Every caller is covered by the sanitizer's own cap: a megabyte costs milliseconds, not seconds."""
    text = ('Incorrect API key sk-' + 'A' * 50 + ' at https://api.x.com/v1 ') * 12000
    assert len(text) >= 1_000_000

    started = time.perf_counter()
    sanitized = sanitize_provider_message(text)
    elapsed = time.perf_counter() - started

    assert sanitized.startswith('Incorrect API key <redacted> at <url>')
    assert elapsed < 2.0


#: Inputs that made a pattern quadratic before (a long run with no asterisk, spaces after "authorization", a run
#: of brackets before a colon), and their kin.
_PATHOLOGICAL = {
    'run': 'a' * 32000,
    'run-then-stop': 'a' * 32000 + '!',
    'dashes': 'a-' * 16000,
    'dots': 'a.' * 16000,
    'stars': '*a' * 16000,
    'masked-chunks': 'ab12*' * 6400,
    'authorization-spaces': 'authorization' + ' ' * 32000,
    'bearer-spaces': 'Bearer' + ' ' * 32000,
    'bearer-run': 'Bearer ' + 'a' * 32000 + '!',
    'key-spaces': 'key' + ' ' * 32000 + 'x',
    'brackets': '[' * 32000,
    'colons': 'a:' * 16000,
    'userinfo': 'a:b@' * 8000,
    'base64': 'A/' * 16000 + '-',
    'open-quote': 'key "' + 'a' * 32000,
    'hosty': 'a-.' * 10000,
    'cjk': '令牌' * 16000,
}


@pytest.mark.parametrize('body', list(_PATHOLOGICAL.values()), ids=list(_PATHOLOGICAL))
def test_no_pattern_is_quadratic(body):
    """Each pattern runs in linear time on 32,000 characters: safe even without the scan limit."""
    for name, pattern in vars(egress_chat).items():
        if isinstance(pattern, re.Pattern):
            started = time.perf_counter()
            pattern.sub('x', body)
            assert time.perf_counter() - started < 0.5, name


# =============================================================================
# Every chat's failure warning (ChatBase._with_retries) is sanitized too
# =============================================================================


def test_every_chats_failure_warning_carries_the_sanitized_message(monkeypatch):
    """The warning the UI's Errors tab shows keeps the model and the error's class; never a URL or a key."""
    from ai.common import chat as chat_module
    from ai.common.chat import ChatBase

    warned = []
    monkeypatch.setattr(chat_module, 'warning', warned.append)
    chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})
    # Not retried, so the warning comes at once
    monkeypatch.setattr(chat, 'is_retryable_error', lambda error: False)
    raw = RuntimeError(
        'Error code: 401 - Incorrect API key provided: sk-proj-****abcd. See https://platform.openai.com/api-keys.'
    )

    def call():
        raise raw

    with pytest.raises(RuntimeError) as raised:
        chat._with_retries(call)

    # The base's map_exception gives the error back: the raw text rides on it, for the log
    assert raised.value is raw
    assert warned == [
        f'Chat failed for model={chat.call.model} (RuntimeError): '
        'Error code: 401 - Incorrect API key provided: <redacted>. See <url>.'
    ]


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
