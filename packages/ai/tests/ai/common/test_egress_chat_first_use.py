# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A provider's own words, made safe to show (``ai.common.egress_chat``).

``sanitize_provider_message`` removes from a provider's error text the URLs,
hosts and credential patterns it recognises (one line of at most 300
characters), so a caller learns why a call failed without the hosts, URLs and
keys it can tell apart. It is best effort, not a guarantee: a key or token
that matches no pattern is kept, and a test here keeps an unlabelled
23-character value on purpose. ``CONNECTION_FIX`` is the fix a failed call
names: the node's connection.

The sanitizer is held to every probe of the 341 review, keeps model ids and
parameter names readable, cuts its own input to its scan limit before any
pattern runs, and runs in linear time; every chat's failure warning
(``ChatBase._with_retries``) goes through it too.
"""

import types
import re
import time

import pytest

from ai.common import egress_chat
from ai.common.egress_chat import (
    _RAW_SCAN_LIMIT,
    CONNECTION_FIX,
    PROVIDER_MESSAGE_LIMIT,
    _scan_window,
    sanitize_provider_message,
)


# =============================================================================
# Each classification: its exact sentence, the call's error as its cause
# =============================================================================


def test_the_fix_is_the_nodes_connection():
    assert CONNECTION_FIX == 'check the connection chosen for this node in Agent Connections'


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


#: The 341 review's probes, each with what the sanitizer must make of it.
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


def test_keep_end_cuts_to_the_limit_from_the_start_and_never_leaves_half_a_placeholder():
    """keep_end (a process's stderr): the text's end is kept, the ellipsis first, a placeholder the cut split dropped."""
    # Sanitized, the text is 302 characters ("<redacted> ", 137 "b ", the last 17), so the cut 299 characters from
    # the end falls 3 characters into "<redacted>": its tail half ("dacted>") is dropped, never shown as text
    text = 'sk-0123456789 ' + 'b ' * 137 + 'the server exited'
    sanitized = sanitize_provider_message(text, keep_end=True)

    assert len(sanitized) <= PROVIDER_MESSAGE_LIMIT
    assert sanitized.startswith('…b ')
    assert sanitized.endswith('the server exited')
    assert '>' not in sanitized


def test_keep_end_redacts_a_value_on_the_line_after_its_label():
    """A label at one line's end and its value at the next line's start are read together, whatever is kept."""
    text = 'loading\n' * 50 + 'password:\nhunter2\n' + 'the server exited'

    sanitized = sanitize_provider_message(text, keep_end=True)

    assert 'hunter2' not in sanitized
    assert sanitized.endswith('the server exited')


def test_keep_end_scans_the_texts_end_and_drops_the_word_the_cut_split():
    """Past the scan limit keep_end keeps the last characters; a key the cut splits never shows its tail."""
    tail = ' w' * ((_RAW_SCAN_LIMIT - 10) // 2)
    # The cut falls ten characters before the key's end, which would be short of the 24-character rule
    text = 'head 0123456789abcdefghijABCDEFGHIJ' + tail

    assert _scan_window(text, keep_end=True) == tail
    assert 'ABCDEFGHIJ' not in sanitize_provider_message(text, keep_end=True)


@pytest.mark.full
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
@pytest.mark.full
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
# A provider's refusal of the key is not a transient error
# =============================================================================


#: What a provider really answers when the key is wrong: the status, and its own name in the body.
_REFUSED_KEY = (
    "Error code: 401 - {'error': {'message': 'Incorrect API key provided: sk-***. "
    "You can find your API key at https://platform.openai.com/account/api-keys', "
    "'type': 'invalid_request_error', 'code': 'invalid_api_key'}}"
)


def _chat():
    """A ChatBase with no provider behind it; only its error judgement is under test."""
    from ai.common.chat import ChatBase

    return ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})


def test_a_refusal_of_the_key_is_not_retryable_though_it_names_the_provider():
    """The status decides, not the provider's name appearing in the message.

    A refusal names the provider, and the provider's name was a retryable word, so the refusal
    read as transient and the call was retried.
    """
    chat = _chat()

    assert chat.is_retryable_error(Exception(_REFUSED_KEY)) is False
    # The same for the other refusals that re-send a credential
    assert chat.is_retryable_error(Exception('403 Forbidden: permission denied for this model')) is False
    assert chat.is_retryable_error(Exception('openai.AuthenticationError: invalid api key')) is False


def test_a_transient_error_is_still_retryable():
    """The control: the judgement still says yes to what it should, so the test above means something."""
    chat = _chat()

    assert chat.is_retryable_error(Exception('Connection reset by peer')) is True
    assert chat.is_retryable_error(Exception('429 Too Many Requests')) is True
    assert chat.is_retryable_error(Exception('503 Service Unavailable - model overloaded')) is True


def test_a_rejected_key_is_sent_once_and_not_once_per_attempt():
    """What the defect cost: the retry loop sent a key the provider had already refused, six times."""
    chat = _chat()
    sent = []

    def call():
        sent.append('attempt')
        raise Exception(_REFUSED_KEY)

    with pytest.raises(Exception, match='Incorrect API key'):
        chat._with_retries(call)

    assert sent == ['attempt'], f'the refused key was sent {len(sent)} times'


def test_a_transient_failure_is_still_attempted_more_than_once(monkeypatch):
    """The control for the count: a retryable error still gets its retries.

    The backoff is patched out, not shortened. The real loop waits 1, 2, 4 then 8 seconds between
    its attempts, which added fifteen seconds to every run of this file and bought nothing: what
    is asserted is the number of attempts, not the time between them. The classifier, the loop
    and the attempt count are all the real ones; only the waiting is skipped, and the delays it
    was asked for are recorded so the backoff itself is still observable.
    """
    from ai.common import chat as chat_module
    from ai.constants import CONST_CHAT_MAX_RETRIES

    waited: list = []
    monkeypatch.setattr(chat_module.time, 'sleep', waited.append)

    chat = _chat()
    sent = []

    def call():
        sent.append('attempt')
        raise Exception('Connection reset by peer')

    with pytest.raises(Exception, match='Connection reset'):
        chat._with_retries(call)

    assert len(sent) == CONST_CHAT_MAX_RETRIES, f'a transient error was attempted {len(sent)} times'
    # The backoff still grew between attempts, which the skipped sleeps would otherwise hide
    assert waited == sorted(waited) and len(waited) == CONST_CHAT_MAX_RETRIES - 1, waited


def test_digits_that_merely_contain_401_or_403_are_still_retryable():
    """A status is matched as a status, never as digits sitting inside another number.

    The first version of this check read '401' and '403' as substrings of the message, which made
    every one of these non-retryable -- a transient failure that had been retried before, and
    would no longer be. The verdict has to come from a status in a status position, or from the
    exception's own status attribute, not from four characters appearing anywhere in the text.
    """
    chat = _chat()

    assert chat.is_retryable_error(Exception('Connection reset by peer on port 4010')) is True
    assert chat.is_retryable_error(Exception('Request timed out after 4031 ms')) is True
    assert chat.is_retryable_error(Exception('503 Service Unavailable (request id req_401abc)')) is True
    assert chat.is_retryable_error(Exception('502 Bad Gateway from upstream 10.4.0.3 after 4030 ms')) is True


def test_a_status_in_a_status_position_is_a_refusal():
    """The spellings a provider actually uses, each as a whole number after a status word."""
    chat = _chat()

    for message in ('Error code: 401 - bad key', 'status 403', 'HTTP 401 returned', 'status code: 403'):
        assert chat.is_retryable_error(Exception(message)) is False, message


def test_the_exceptions_own_status_decides_when_it_carries_one():
    """An SDK error object says 401 in a field; the text need not say it at all."""
    chat = _chat()

    class _WithStatus(Exception):
        status_code = 401

    class _WithResponse(Exception):
        def __init__(self):
            super().__init__('the provider refused')
            self.response = types.SimpleNamespace(status_code=403)

    assert chat.is_retryable_error(_WithStatus('refused')) is False
    assert chat.is_retryable_error(_WithResponse()) is False

    # The control: the same shapes with a transient status are still retried
    class _Transient(Exception):
        status_code = 503

    assert chat.is_retryable_error(_Transient('overloaded')) is True


def test_the_sanitizer_redacts_discord_bot_tokens_and_keeps_ordinary_bot_text():
    full_token = '.'.join(['MTEyMzQ1Njc4' + 'OTAxMjM0NTY3OA', 'GqA1bc', 'qa-r14-secret-0123456789xyz'])
    short_token = 'MTEy' + '.' + 'Gq' + '.' + 'qav1-secret-xyz987'

    assert sanitize_provider_message(f'Authorization: Bot {full_token}') == 'Authorization: Bot <redacted>'
    assert sanitize_provider_message(f'Authorization: Bot {short_token}') == 'Authorization: Bot <redacted>'
    assert sanitize_provider_message('Authorization: Bot') == 'Authorization: Bot'
    assert sanitize_provider_message(f'Forbidden for Bot {full_token}') == 'Forbidden for Bot <redacted>'
    assert sanitize_provider_message(f'Forbidden for Bot {short_token}.') == 'Forbidden for Bot <redacted>.'
    assert sanitize_provider_message(f'Forbidden for {full_token}') == 'Forbidden for <redacted>'
    assert sanitize_provider_message('Discord Bot: gateway error') == 'Discord Bot: gateway error'
    assert sanitize_provider_message('Bot online and ready') == 'Bot online and ready'
    assert sanitize_provider_message('Bot v1.2.3') == 'Bot v1.2.3'
    assert sanitize_provider_message('Bot 12345 joined') == 'Bot 12345 joined'
    assert sanitize_provider_message('password: Bot-hunter2') == 'password: <redacted>'
    quoted = f'password: "prefix Bot {short_token} suffix123"'
    assert sanitize_provider_message(quoted) == 'password: "<redacted>"'
    assert (
        sanitize_provider_message('Authorization: Bearer foo-token password: hunter2')
        == 'Authorization: Bearer <redacted> password: <redacted>'
    )
    assert (
        sanitize_provider_message(f'Authorization: Bearer foo-token "password": "prefix Bot {short_token} suffix123"')
        == 'Authorization: Bearer <redacted> "password": "<redacted>"'
    )
    assert (
        sanitize_provider_message('Authorization: Bearer foo-token "api_key": "hunter2"')
        == 'Authorization: Bearer <redacted> "api_key": "<redacted>"'
    )
    assert (
        sanitize_provider_message(
            f'Authorization: Bearer foo-token "access_token": "prefix Bot {short_token} suffix123"'
        )
        == 'Authorization: Bearer <redacted> "access_token": "<redacted>"'
    )
    assert (
        sanitize_provider_message("Authorization: Bearer foo-token 'unclosed password: hunter2")
        == "Authorization: Bearer <redacted> 'unclosed password: <redacted>"
    )
