# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for the tool_slack node (no network, no engine runtime).

Bootstrap mirrors test_gmail.py: inject lightweight stubs for the engine
runtime modules ONLY if absent, import the modules under test, then drop the
stubs so they never leak into a shared pytest session. The node uses no Slack
SDK: both modes speak HTTP through httpx clients of the node's own. Both run on
the node's Slack connection: a bot token (bot mode) or an incoming-webhook URL
(webhook mode), served by a stand-in server.

Bot mode runs an httpx client built as the node builds it from its
connection's bot token against a stand-in for Slack's Web API on an
``httpx.MockTransport`` (``_FakeSlack``): one Mock per Web API
method, called with what the node sent (the query of a GET, the JSON body of
a POST), whose return value is the answer's JSON.

Webhook mode runs an httpx client against a stand-in for the incoming-webhook
endpoint on an ``httpx.MockTransport`` (``_FakeWebhook``), which records each
request and gives Slack's answer: a status and a one-word body. The tests of
the client ``IGlobal`` builds replace every transport httpx would build
(``_record_transports``), so no test opens a network connection.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import httpx
import pytest

# The credential stand-in is real: imported before the stubs below, so they never shadow it
from rocketlib.testing.credentials import CredentialRefused, StandInServer

_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

# Obviously fake credentials — never use realistic Slack token shapes (gitleaks).
TEST_TOKEN = 'xoxb-test-not-a-real-token'
TEST_WEBHOOK = 'https://hooks.slack.example/services/T-MOCK/B-MOCK/mock-webhook-path'


def _require_str(args, key, *, tool_name=''):
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{tool_name or key}: "{key}" is required')
    return value.strip()


def _build_import_stubs():
    # The real base: its ``config`` property resolves self.glb.connConfig against the engine's
    # schema for tool_slack (rocketlib.filters is never stubbed); the stub stands in for the rest.
    from rocketlib.filters import IGlobalBase

    rocketlib = MagicMock()
    rocketlib.IInstanceBase = object
    rocketlib.IGlobalBase = IGlobalBase
    rocketlib.engine = importlib.import_module('rocketlib.engine')
    rocketlib.config = importlib.import_module('rocketlib.config')
    # The real gateway errors: bot mode catches the no-connection refusal by its class
    rocketlib.GatewayError = importlib.import_module('rocketlib.server').GatewayError
    rocketlib.NoConnectionError = importlib.import_module('rocketlib.server').NoConnectionError
    rocketlib.tool_function = lambda **kwargs: lambda f: f
    rocketlib.OPEN_MODE = MagicMock()
    rocketlib.warning = lambda *a, **kw: None

    depends = MagicMock()
    depends.depends = lambda *a, **kw: None

    ai_common_utils = MagicMock()
    ai_common_utils.normalize_tool_input = lambda args, **kw: args if isinstance(args, dict) else {}
    ai_common_utils.require_str = _require_str

    return {
        'rocketlib': rocketlib,
        'depends': depends,
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.utils': ai_common_utils,
    }


_added_stubs = []
for _name, _stub in _build_import_stubs().items():
    if _name not in sys.modules:
        sys.modules[_name] = _stub
        _added_stubs.append(_name)

try:
    slack_client = importlib.import_module('nodes.tool_slack.slack_client')
    iglobal_mod = importlib.import_module('nodes.tool_slack.IGlobal')
    iinstance_mod = importlib.import_module('nodes.tool_slack.IInstance')
finally:
    for _name in _added_stubs:
        sys.modules.pop(_name, None)

SlackClient = slack_client.SlackClient
SlackError = slack_client.SlackError
SlackAuthenticationError = slack_client.SlackAuthenticationError
SlackMissingScopeError = slack_client.SlackMissingScopeError
SlackRateLimitError = slack_client.SlackRateLimitError
SlackBadRequestError = slack_client.SlackBadRequestError
SlackServerError = slack_client.SlackServerError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


#: Slack's Web API, where the node's client goes
_API = 'https://slack.com/api'

#: The Web API's path, under which each method is named
_BASE = '/api'

#: The Web API methods the node calls, by the Mock that stands in for each.
_METHODS = {
    'auth.test': 'auth_test',
    'chat.postMessage': 'chat_postMessage',
    'conversations.list': 'conversations_list',
    'conversations.history': 'conversations_history',
}


class _SlackFailure(Exception):
    """A Web API answer that is not a success: raised by a Mock, sent back by ``_FakeSlack`` as the answer."""

    def __init__(self, payload=None, status=200, headers=None):
        super().__init__('mock slack api failure')
        self.payload = dict(payload or {})
        self.status = status
        self.headers = dict(headers or {})


def _query_value(text):
    """A query value as the node gave it: a count goes on the wire as text, so digits read back as an int."""
    return int(text) if text.isdigit() else text


class _FakeSlack:
    """Slack's Web API behind the connection: one Mock per method, called with what the node sent."""

    def __init__(self):
        self.auth_test = Mock(
            return_value={'ok': True, 'team': 'Mock Workspace', 'team_id': 'T-MOCK', 'user': 'bot', 'user_id': 'U-MOCK'}
        )
        self.chat_postMessage = Mock(return_value={'ok': True, 'channel': 'C-MOCK', 'ts': '1.0', 'message': {}})
        self.conversations_list = Mock(return_value=_channels_page([]))
        self.conversations_history = Mock(return_value=_history_page([]))
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        method = getattr(self, _METHODS[request.url.path[len(_BASE) + 1 :]])
        if request.method == 'GET':
            kwargs = {key: _query_value(value) for key, value in request.url.params.multi_items()}
        else:
            kwargs = json.loads(request.content) if request.content else {}
        try:
            payload = method(**kwargs)
        except _SlackFailure as failure:
            return httpx.Response(failure.status, json=failure.payload, headers=failure.headers)
        return httpx.Response(200, json=payload)


def _api_error(payload=None, status=200, headers=None):
    """A failed Web API answer, for a Mock's side_effect."""
    return _SlackFailure(payload, status, headers)


def _connection_client(handler):
    """The control's client on its connection's bot token, on a stand-in upstream."""
    return httpx.Client(
        base_url=_API, headers={'Authorization': f'Bearer {TEST_TOKEN}'}, transport=httpx.MockTransport(handler)
    )


def _make_bot_client():
    """Return (SlackClient in bot mode on its connection, _FakeSlack standing in for the Web API)."""
    fake = _FakeSlack()
    client = SlackClient('tool_slack', {}, {}, web=_connection_client(fake))
    return client, fake


class _FakeWebhook:
    """Slack's incoming-webhook endpoint: records each request and gives the next answer.

    An answer is ``(status, body, headers)`` or an exception to raise in place of
    one; the last answer is given again once the others are used up. A ``bytes``
    body is sent as is, with no content type; a ``str`` body as UTF-8 text.
    """

    def __init__(self, *answers):
        self.answers = list(answers) or [(200, 'ok', {})]
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        status, body, headers = answer
        if isinstance(body, bytes):
            return httpx.Response(status, content=body, headers=headers)
        return httpx.Response(status, text=body, headers=headers)


def _make_webhook_client(*answers):
    """Return (SlackClient in webhook mode on an httpx client, _FakeWebhook standing in for the endpoint)."""
    fake = _FakeWebhook(*answers)
    hook = httpx.Client(transport=httpx.MockTransport(fake))
    client = SlackClient('tool_slack', {'webhookUrl': TEST_WEBHOOK}, {}, hook=hook)
    return client, fake


def _webhook_answer(status_code=200, body='ok', headers=None):
    return (status_code, body, dict(headers or {}))


def _record_transports(monkeypatch, *answers):
    """Stand in for every transport httpx builds, the default one and any proxy one.

    httpx builds each through ``HTTPTransport``: the client's own, and one per
    proxy it takes from the environment. Each stand-in is a MockTransport, so no
    request leaves the process. Returns ``(built, received)``: the keyword
    arguments each transport was built with, and ``(proxy, request)`` for each
    request one of them received.
    """
    fake = _FakeWebhook(*answers)
    built, received = [], []

    def transport(**kwargs):
        def handle(request):
            received.append((kwargs.get('proxy'), request))
            return fake(request)

        built.append(kwargs)
        return httpx.MockTransport(handle)

    monkeypatch.setattr(importlib.import_module('httpx._client'), 'HTTPTransport', transport)
    return built, received


def _channels_page(channels, next_cursor=''):
    return {'ok': True, 'channels': channels, 'response_metadata': {'next_cursor': next_cursor}}


def _history_page(messages, has_more=False, next_cursor=''):
    return {
        'ok': True,
        'messages': messages,
        'has_more': has_more,
        'response_metadata': {'next_cursor': next_cursor},
    }


def _channel(i):
    return {
        'id': f'C-MOCK-{i}',
        'name': f'chan-{i}',
        'is_private': False,
        'is_archived': False,
        'num_members': i,
        'topic': {'value': 'noise that must be stripped'},
    }


# ===========================================================================
# SlackClient — auth mode selection and config validation
# ===========================================================================


class TestSlackClientConfig:
    def test_bot_mode_selected(self):
        web = _connection_client(_FakeSlack())
        client = SlackClient('tool_slack', {}, {}, web=web)
        assert client._web is web
        assert client._webhook is None

    def test_webhook_mode_selected(self):
        hook = httpx.Client(transport=httpx.MockTransport(_FakeWebhook()))
        client = SlackClient('tool_slack', {'webhookUrl': TEST_WEBHOOK}, {}, hook=hook)
        assert client._web is None
        assert client._webhook is hook
        assert client._webhook_url == TEST_WEBHOOK

    def test_a_webhook_url_needs_the_nodes_client(self):
        """Webhook mode posts only through the client the node built: it never builds one of its own."""
        with pytest.raises(ValueError, match='HTTP client'):
            SlackClient('tool_slack', {'webhookUrl': TEST_WEBHOOK}, {})

    def test_a_stored_token_is_not_read(self):
        """The bot token is the connection's: a token in the config selects nothing."""
        with pytest.raises(ValueError, match='connection or webhook URL is required'):
            SlackClient('tool_slack', {'token': TEST_TOKEN}, {})

    def test_both_configured_raises(self):
        with pytest.raises(ValueError, match='not both'):
            SlackClient('tool_slack', {'webhookUrl': TEST_WEBHOOK}, {}, web=_connection_client(_FakeSlack()))

    def test_neither_configured_raises(self):
        with pytest.raises(ValueError, match='required'):
            SlackClient('tool_slack', {'token': '', 'webhookUrl': ''}, {})

    def test_whitespace_only_values_count_as_missing(self):
        with pytest.raises(ValueError, match='required'):
            SlackClient('tool_slack', {'token': '   ', 'webhookUrl': '  '}, {})

    def test_non_string_webhook_raises(self):
        with pytest.raises(ValueError, match='must be a string'):
            SlackClient('tool_slack', {'webhookUrl': ['not', 'a', 'string']}, {})

    def test_webhook_must_be_https(self):
        with pytest.raises(ValueError, match='https'):
            SlackClient('tool_slack', {'webhookUrl': 'http://hooks.slack.example/services/x'}, {})


# ===========================================================================
# check_connection
# ===========================================================================


class TestCheckConnection:
    def test_happy_path(self):
        client, web = _make_bot_client()
        web.auth_test.return_value = {
            'ok': True,
            'url': 'https://acme.slack.example/',
            'team': 'Acme',
            'team_id': 'T-ACME',
            'user': 'pipeline-bot',
            'user_id': 'U-BOT',
            'bot_id': 'B-BOT',
        }
        result = client.check_connection()
        assert result == {
            'ok': True,
            'team': 'Acme',
            'team_id': 'T-ACME',
            'url': 'https://acme.slack.example/',
            'user': 'pipeline-bot',
            'user_id': 'U-BOT',
            'bot_id': 'B-BOT',
        }

    def test_auth_test_is_a_post_with_the_connections_token(self):
        """slack_sdk's verb (POST), under Slack's Web API, with the connection's bot token."""
        client, web = _make_bot_client()
        result = client.check_connection()
        assert result['ok'] is True
        assert result['team'] == 'Mock Workspace'
        assert result['user_id'] == 'U-MOCK'
        (request,) = web.requests
        assert (request.method, request.url.path) == ('POST', f'{_BASE}/auth.test')
        assert request.headers['authorization'] == f'Bearer {TEST_TOKEN}'
        assert not request.content

    def test_webhook_mode_rejected(self):
        client, _ = _make_webhook_client()
        with pytest.raises(SlackBadRequestError, match='message_post'):
            client.check_connection()

    def test_invalid_auth_maps_to_authentication_error(self):
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error({'ok': False, 'error': 'invalid_auth'})
        with pytest.raises(SlackAuthenticationError, match='invalid_auth'):
            client.check_connection()


# ===========================================================================
# message_post
# ===========================================================================


class TestMessagePost:
    def test_happy_path(self):
        client, web = _make_bot_client()
        web.chat_postMessage.return_value = {
            'ok': True,
            'channel': 'C-GENERAL',
            'ts': '12345.6789',
            'message': {'text': 'hello', 'ts': '12345.6789'},
        }
        result = client.message_post(channel='#general', text='hello')
        web.chat_postMessage.assert_called_once_with(channel='#general', text='hello', unfurl_links=True)
        assert result == {'ok': True, 'channel': 'C-GENERAL', 'ts': '12345.6789'}

    def test_thread_ts_passthrough(self):
        client, web = _make_bot_client()
        web.chat_postMessage.return_value = {
            'ok': True,
            'channel': 'C-GENERAL',
            'ts': '12345.6790',
            'message': {'text': 'reply', 'ts': '12345.6790', 'thread_ts': '12345.6789'},
        }
        result = client.message_post(channel='C-GENERAL', text='reply', thread_ts='12345.6789')
        assert web.chat_postMessage.call_args.kwargs['thread_ts'] == '12345.6789'
        assert result['thread_ts'] == '12345.6789'

    def test_unfurl_links_false_passthrough(self):
        client, web = _make_bot_client()
        web.chat_postMessage.return_value = {'ok': True, 'channel': 'C-1', 'ts': '1.2', 'message': {}}
        client.message_post(channel='C-1', text='hi', unfurl_links=False)
        assert web.chat_postMessage.call_args.kwargs['unfurl_links'] is False

    def test_empty_text_raises(self):
        client, web = _make_bot_client()
        with pytest.raises(ValueError, match='text must not be empty'):
            client.message_post(channel='C-1', text='   ')
        web.chat_postMessage.assert_not_called()

    def test_text_over_limit_raises_token_mode(self):
        client, web = _make_bot_client()
        too_long = 'x' * (slack_client.MAX_MESSAGE_TEXT_CHARS + 1)
        with pytest.raises(ValueError, match='exceeds Slack limit'):
            client.message_post(channel='C-1', text=too_long)
        web.chat_postMessage.assert_not_called()

    def test_text_at_limit_posts_token_mode(self):
        client, web = _make_bot_client()
        web.chat_postMessage.return_value = {'ok': True, 'channel': 'C-1', 'ts': '1.2', 'message': {}}
        text = 'y' * slack_client.MAX_MESSAGE_TEXT_CHARS
        result = client.message_post(channel='C-1', text=text)
        web.chat_postMessage.assert_called_once()
        assert result['ok'] is True

    def test_text_over_limit_raises_webhook_mode(self):
        client, hook = _make_webhook_client()
        too_long = 'z' * (slack_client.MAX_MESSAGE_TEXT_CHARS + 1)
        with pytest.raises(ValueError, match='exceeds Slack limit'):
            client.message_post(text=too_long)
        assert hook.requests == []

    def test_missing_channel_in_token_mode_raises(self):
        client, web = _make_bot_client()
        with pytest.raises(ValueError, match='channel is required'):
            client.message_post(text='hi')
        web.chat_postMessage.assert_not_called()

    def test_channel_not_found_maps_to_bad_request(self):
        client, web = _make_bot_client()
        web.chat_postMessage.side_effect = _api_error({'ok': False, 'error': 'channel_not_found'})
        with pytest.raises(SlackBadRequestError, match='channel_not_found'):
            client.message_post(channel='C-NOPE', text='hi')

    def test_webhook_mode_posts_and_ignores_channel_and_thread(self):
        client, hook = _make_webhook_client(_webhook_answer())
        result = client.message_post(channel='#ignored', text='hi', thread_ts='12345.6789', unfurl_links=False)
        assert result == {
            'ok': True,
            'note': (
                'webhook mode: channel and thread_ts are ignored — the message '
                'was posted to the channel the webhook was created for'
            ),
        }
        (request,) = hook.requests
        assert request.method == 'POST'
        assert str(request.url) == TEST_WEBHOOK
        # slack_sdk's send(text=...) posted the text alone: the other arguments never reach a webhook
        assert json.loads(request.content) == {'text': 'hi'}
        assert request.headers['content-type'].startswith('application/json')

    def test_webhook_body_carries_the_text_unchanged(self):
        """Non-ASCII text, newlines and Slack mrkdwn go through as given, in a UTF-8 JSON body."""
        client, hook = _make_webhook_client()
        text = 'Grüße *bold*\n<https://example.com|link> — 完了'
        client.message_post(text=text)
        (request,) = hook.requests
        assert json.loads(request.content.decode('utf-8')) == {'text': text}

    def test_webhook_request_has_slack_sdks_timeout(self):
        """slack_sdk's WebhookClient defaulted to 30 seconds and the node never set another."""
        client, hook = _make_webhook_client()
        client.message_post(text='hi')
        (request,) = hook.requests
        assert request.extensions['timeout'] == {'connect': 30, 'read': 30, 'write': 30, 'pool': 30}

    def test_webhook_empty_text_raises(self):
        client, hook = _make_webhook_client()
        with pytest.raises(ValueError, match='text must not be empty'):
            client.message_post(text='')
        assert hook.requests == []

    def test_webhook_error_body_maps_to_bad_request(self):
        client, _ = _make_webhook_client(_webhook_answer(status_code=404, body='no_service'))
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack webhook error: no_service'

    @pytest.mark.parametrize(
        'status,code',
        [
            (400, 'invalid_payload'),
            (400, 'no_text'),
            (404, 'channel_not_found'),
            (403, 'action_prohibited'),
            (403, 'posting_to_general_channel_denied'),
            (410, 'channel_is_archived'),
        ],
    )
    def test_webhook_slack_codes_show_as_before(self, status, code):
        """Slack's own one-word codes are shown exactly as they always were."""
        client, _ = _make_webhook_client(_webhook_answer(status_code=status, body=code))
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == f'Slack webhook error: {code}'

    @pytest.mark.parametrize('body', ['customer_secret_123', 'not_a_slack_code', 'abc'])
    def test_webhook_answer_shaped_like_a_code_but_not_slacks_is_named_by_its_status(self, body):
        """Only Slack's own webhook codes are shown: other text that merely looks like one never is."""
        client, _ = _make_webhook_client(_webhook_answer(status_code=400, body=body))
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack webhook error: HTTP 400'

    @pytest.mark.parametrize('status', [400, 403, 404])
    def test_webhook_error_page_is_named_by_its_status_only(self, status):
        """A body that is not one of Slack's codes (an HTML page from anything between) is never shown."""
        page = '<html><body>' + 'Not Found ' * 500 + f'{TEST_WEBHOOK}</body></html>'
        client, _ = _make_webhook_client(_webhook_answer(status_code=status, body=page))
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == f'Slack webhook error: HTTP {status}'

    def test_webhook_answer_that_is_not_utf8_is_read_and_named_by_its_status(self):
        """An answer's bytes are decoded with replacement characters, so reading it never raises."""
        client, _ = _make_webhook_client(_webhook_answer(status_code=400, body=b'\xff\xfe invalid'))
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack webhook error: HTTP 400'

    def test_webhook_error_without_a_body_is_named_by_its_status(self):
        client, _ = _make_webhook_client(_webhook_answer(status_code=400, body=''))
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack webhook error: HTTP 400'

    def test_webhook_200_without_ok_is_an_error(self):
        """Success is 200 with the body ``ok``, as before: any other body is Slack refusing the post."""
        client, _ = _make_webhook_client(_webhook_answer(status_code=200, body='invalid_payload'))
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack webhook error: invalid_payload'

    @pytest.mark.parametrize('body', ['invalid_token', 'forbidden'])
    def test_webhook_invalid_token_maps_to_authentication_error(self, body):
        client, _ = _make_webhook_client(_webhook_answer(status_code=403, body=body))
        with pytest.raises(SlackAuthenticationError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == (
            f'Slack webhook rejected the request ({body}) — check the webhook URL of the Slack connection chosen for '
            'this node in Agent Connections'
        )

    def test_webhook_rate_limit_surfaces_retry_after_and_is_not_retried(self):
        """slack_sdk's default handlers never retried a 429: the caller gets the wait."""
        client, hook = _make_webhook_client(
            _webhook_answer(status_code=429, body='rate_limited', headers={'Retry-After': '7'}),
            _webhook_answer(),
        )
        with pytest.raises(SlackRateLimitError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack rate limit exceeded (retry after 7s)'
        assert exc_info.value.retry_after == 7
        assert len(hook.requests) == 1

    def test_webhook_lowercase_retry_after_header_still_surfaces(self):
        client, _ = _make_webhook_client(
            _webhook_answer(status_code=429, body='rate_limited', headers={'retry-after': '4'})
        )
        with pytest.raises(SlackRateLimitError) as exc_info:
            client.message_post(text='hi')
        assert exc_info.value.retry_after == 4

    def test_webhook_rate_limit_without_retry_after(self):
        client, _ = _make_webhook_client(_webhook_answer(status_code=429, body='rate_limited'))
        with pytest.raises(SlackRateLimitError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack rate limit exceeded'
        assert exc_info.value.retry_after is None

    @pytest.mark.parametrize('status', [500, 502, 503])
    def test_webhook_server_error_is_not_retried(self, status):
        """slack_sdk's default handlers never retried a 5xx answer."""
        client, hook = _make_webhook_client(_webhook_answer(status_code=status, body=''), _webhook_answer())
        with pytest.raises(SlackServerError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == f'Slack webhook server error (HTTP {status})'
        assert len(hook.requests) == 1

    @pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
    def test_webhook_redirect_is_not_followed(self, status):
        """A redirect is an error named by its status alone, as in bot mode; it is never followed.

        The body is code-shaped on purpose: a redirect's body is not shown even when it looks like one of Slack's codes.
        """
        client, hook = _make_webhook_client(
            _webhook_answer(
                status_code=status, body='moved_permanently', headers={'location': 'https://elsewhere.example/hook'}
            )
        )
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == f'Slack webhook error: HTTP {status}'
        assert len(hook.requests) == 1

    def test_webhook_redirect_page_echoing_the_secret_path_is_never_shown(self):
        """A "moved" page can quote the webhook's path, which is the secret: only the status is named."""
        secret_path = '/services/T0/B0/SECRET'
        page = f'<a href="https://hooks.slack.com{secret_path}">moved</a>'
        client, _ = _make_webhook_client(
            _webhook_answer(status_code=302, body=page, headers={'location': 'https://elsewhere.example/hook'})
        )
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.message_post(text='hi')
        message = str(exc_info.value)
        assert message == 'Slack webhook error: HTTP 302'
        for part in ('SECRET', 'T0', 'B0', 'services', 'moved', 'href'):
            assert part not in message

    def test_webhook_unexpected_failure_maps_to_server_error(self):
        client, hook = _make_webhook_client(ConnectionError(f'refused for {TEST_WEBHOOK}'))
        with pytest.raises(SlackServerError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack webhook request failed (ConnectionError)'
        assert TEST_WEBHOOK not in str(exc_info.value)
        assert len(hook.requests) == 1

    def test_webhook_connect_failure_is_sent_once_more_then_named_by_type(self, monkeypatch):
        """No answer and nothing sent: retried once (slack_sdk's default handler), then named by type only."""
        waits = []
        monkeypatch.setattr(slack_client.time, 'sleep', waits.append)
        original = httpx.ConnectError(f'connection refused for {TEST_WEBHOOK}')
        client, hook = _make_webhook_client(original)
        with pytest.raises(SlackServerError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == 'Slack webhook request failed (ConnectError)'
        assert exc_info.value.__cause__ is original
        assert len(hook.requests) == 2
        assert waits == [slack_client._CONNECT_RETRY_DELAY]

    @pytest.mark.parametrize(
        'error', [httpx.ConnectError('refused'), httpx.ConnectTimeout('timed out'), httpx.PoolTimeout('timed out')]
    )
    def test_webhook_post_never_sent_is_sent_once_more(self, monkeypatch, error):
        monkeypatch.setattr(slack_client.time, 'sleep', lambda _s: None)
        client, hook = _make_webhook_client(error, _webhook_answer())
        assert client.message_post(text='hi')['ok'] is True
        assert len(hook.requests) == 2

    @pytest.mark.parametrize(
        'error',
        [
            httpx.ReadTimeout('timed out'),
            httpx.ReadError('reset'),
            httpx.RemoteProtocolError('closed'),
            # Part of the post may already be at Slack when the write fails
            httpx.WriteError('broken pipe'),
            httpx.WriteTimeout('timed out'),
        ],
    )
    def test_webhook_post_that_may_have_reached_slack_is_never_sent_again(self, monkeypatch, error):
        """A failure after the post was sent can come after Slack posted it: a resend would post it twice."""
        monkeypatch.setattr(slack_client.time, 'sleep', lambda _s: None)
        client, hook = _make_webhook_client(error, _webhook_answer())
        with pytest.raises(SlackServerError) as exc_info:
            client.message_post(text='hi')
        assert str(exc_info.value) == f'Slack webhook request failed ({type(error).__name__})'
        assert len(hook.requests) == 1


# ===========================================================================
# channels_list
# ===========================================================================


class TestChannelsList:
    def test_single_page(self):
        client, web = _make_bot_client()
        web.conversations_list.return_value = _channels_page([_channel(1), _channel(2)])
        result = client.channels_list()
        web.conversations_list.assert_called_once_with(types='public_channel', limit=200)
        assert result == [
            {'id': 'C-MOCK-1', 'name': 'chan-1', 'is_private': False, 'is_archived': False, 'num_members': 1},
            {'id': 'C-MOCK-2', 'name': 'chan-2', 'is_private': False, 'is_archived': False, 'num_members': 2},
        ]

    def test_pagination_follows_cursors(self):
        client, web = _make_bot_client()
        web.conversations_list.side_effect = [
            _channels_page([_channel(i) for i in range(1, 201)], next_cursor='cursor-page-2'),
            _channels_page([_channel(i) for i in range(201, 251)]),
        ]
        result = client.channels_list(limit=300)
        assert len(result) == 250
        assert web.conversations_list.call_count == 2
        assert web.conversations_list.call_args_list[1].kwargs['cursor'] == 'cursor-page-2'

    def test_limit_truncates_mid_page(self):
        client, web = _make_bot_client()
        web.conversations_list.return_value = _channels_page([_channel(1), _channel(2), _channel(3)])
        result = client.channels_list(limit=2)
        assert [ch['id'] for ch in result] == ['C-MOCK-1', 'C-MOCK-2']

    def test_hard_cap_at_1000_channels(self):
        client, web = _make_bot_client()
        web.conversations_list.side_effect = lambda **kwargs: _channels_page(
            [_channel(i) for i in range(kwargs['limit'])], next_cursor='more'
        )
        result = client.channels_list(limit=5000)
        assert len(result) == 1000
        assert web.conversations_list.call_count == 5

    def test_empty_page_with_cursor_does_not_loop_forever(self):
        client, web = _make_bot_client()
        web.conversations_list.return_value = _channels_page([], next_cursor='stuck-cursor')
        assert client.channels_list() == []
        assert web.conversations_list.call_count == 1

    def test_invalid_limit_raises(self):
        client, web = _make_bot_client()
        for bad in (0, -5, 2.5, 'ten', '2.5', True, [10]):
            with pytest.raises(ValueError, match='limit must be an integer'):
                client.channels_list(limit=bad)
        web.conversations_list.assert_not_called()

    def test_numeric_string_limit_accepted(self):
        """LLMs often send integers as strings; mirror require_int's leniency."""
        client, web = _make_bot_client()
        web.conversations_list.return_value = _channels_page([_channel(1), _channel(2), _channel(3)])
        result = client.channels_list(limit=' 2 ')
        assert [ch['id'] for ch in result] == ['C-MOCK-1', 'C-MOCK-2']

    def test_none_limit_uses_default(self):
        client, web = _make_bot_client()
        web.conversations_list.return_value = _channels_page([_channel(1)])
        client.channels_list(limit=None)
        assert web.conversations_list.call_args.kwargs['limit'] == 200

    def test_webhook_mode_rejected(self):
        client, _ = _make_webhook_client()
        with pytest.raises(SlackBadRequestError, match='bot token'):
            client.channels_list()


# ===========================================================================
# channel_history
# ===========================================================================


class TestChannelHistory:
    def test_happy_path(self):
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [
                {'ts': '12345.0002', 'user': 'U-A', 'text': 'newest', 'team': 'noise'},
                {'ts': '12345.0001', 'user': 'U-B', 'text': 'older'},
            ]
        )
        result = client.channel_history(channel='C-GENERAL')
        web.conversations_history.assert_called_once_with(channel='C-GENERAL', limit=50)
        assert result == [
            {'ts': '12345.0002', 'user': 'U-A', 'text': 'newest'},
            {'ts': '12345.0001', 'user': 'U-B', 'text': 'older'},
        ]

    def test_thread_ts_included_when_present(self):
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [{'ts': '12345.0002', 'user': 'U-A', 'text': 'reply', 'thread_ts': '12345.0001'}]
        )
        result = client.channel_history(channel='C-1')
        assert result[0]['thread_ts'] == '12345.0001'

    def test_subtype_included_so_system_events_can_be_filtered(self):
        """A channel_join is otherwise byte-for-byte the shape of a message.

        It carries a ts, a user, and a text of "<@U-A> has joined the channel",
        so without the subtype a consumer cannot tell it from someone actually
        saying something -- and cannot recover the distinction either, since
        the field is discarded before the caller sees anything.
        """
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [
                {'ts': '12345.0002', 'user': 'U-A', 'text': 'a real message'},
                {'ts': '12345.0001', 'user': 'U-A', 'text': '<@U-A> has joined the channel', 'subtype': 'channel_join'},
            ]
        )
        result = client.channel_history(channel='C-1')
        assert result[1]['subtype'] == 'channel_join'
        assert 'subtype' not in result[0]

    def test_bot_id_included_so_an_agent_can_skip_its_own_posts(self):
        """Bot messages often carry no user at all, so `user` cannot filter them.

        `check_connection` already returns the caller's own bot_id, so this is
        the other half of a comparison the node could not previously make.
        """
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [{'ts': '12345.0003', 'text': 'posted by the bot', 'bot_id': 'B-123', 'subtype': 'bot_message'}]
        )
        result = client.channel_history(channel='C-1')
        assert result[0]['bot_id'] == 'B-123'
        assert result[0]['subtype'] == 'bot_message'

    def test_bot_id_survives_without_a_bot_message_subtype(self):
        """The common bot post carries no `bot_message` subtype to filter on.

        `chat.postMessage` under an app's own bot identity yields a history
        entry with a user AND a bot_id and no subtype, so an agent filtering on
        `subtype == 'bot_message'` would miss exactly the posts it just made.
        """
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [{'ts': '12345.0004', 'user': 'U-BOT', 'text': 'posted by the app', 'bot_id': 'B-123'}]
        )
        result = client.channel_history(channel='C-1')
        assert result[0]['bot_id'] == 'B-123'
        assert 'subtype' not in result[0]

    def test_a_file_share_subtype_is_not_system_noise(self):
        """A user uploading a file with a comment carries a subtype too.

        Pins the contract the docstrings promise: subtype is a classifier, not
        a noise flag, so this real message reaches the caller with its text
        intact and is only distinguishable from a channel_join by which
        subtype it carries.
        """
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [{'ts': '12345.0005', 'user': 'U-A', 'text': 'here is the report', 'subtype': 'file_share'}]
        )
        result = client.channel_history(channel='C-1')
        assert result[0]['subtype'] == 'file_share'
        assert result[0]['text'] == 'here is the report'

    def test_ordinary_messages_are_unchanged(self):
        """The two new fields are additive; nothing else about the shape moves.

        Guards the compatibility claim: a plain user message still comes back
        with exactly the keys it always had, and unrelated Slack fields are
        still dropped by the allowlist.
        """
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [{'ts': '12345.0002', 'user': 'U-A', 'text': 'hello', 'team': 'noise', 'blocks': ['noise']}]
        )
        result = client.channel_history(channel='C-1')
        assert result == [{'ts': '12345.0002', 'user': 'U-A', 'text': 'hello'}]

    def test_oldest_and_latest_passthrough(self):
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page([])
        client.channel_history(channel='C-1', oldest='12345.0001', latest='12345.0009')
        kwargs = web.conversations_history.call_args.kwargs
        assert kwargs['oldest'] == '12345.0001'
        assert kwargs['latest'] == '12345.0009'

    def test_limit_hard_capped_at_200(self):
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page([])
        client.channel_history(channel='C-1', limit=999)
        assert web.conversations_history.call_args.kwargs['limit'] == 200

    def test_pagination_follows_cursor_until_limit(self):
        client, web = _make_bot_client()
        page_1 = [{'ts': f'1.{i:04d}', 'user': 'U-A', 'text': f'm{i}'} for i in range(50)]
        page_2 = [{'ts': f'2.{i:04d}', 'user': 'U-A', 'text': f'm{i}'} for i in range(50)]
        web.conversations_history.side_effect = [
            _history_page(page_1, has_more=True, next_cursor='cursor-2'),
            _history_page(page_2, has_more=True, next_cursor='cursor-3'),
        ]
        result = client.channel_history(channel='C-1', limit=80)
        assert len(result) == 80
        assert web.conversations_history.call_count == 2
        assert web.conversations_history.call_args_list[1].kwargs['cursor'] == 'cursor-2'

    def test_stops_when_has_more_is_false(self):
        client, web = _make_bot_client()
        web.conversations_history.return_value = _history_page(
            [{'ts': '1.0001', 'user': 'U-A', 'text': 'only'}], has_more=False
        )
        result = client.channel_history(channel='C-1', limit=100)
        assert len(result) == 1
        assert web.conversations_history.call_count == 1

    def test_empty_channel_raises(self):
        client, web = _make_bot_client()
        with pytest.raises(ValueError, match='channel must not be empty'):
            client.channel_history(channel='  ')
        web.conversations_history.assert_not_called()

    def test_not_in_channel_maps_to_bad_request_with_hint(self):
        client, web = _make_bot_client()
        web.conversations_history.side_effect = _api_error({'ok': False, 'error': 'not_in_channel'})
        with pytest.raises(SlackBadRequestError, match='invite the bot'):
            client.channel_history(channel='C-1')

    def test_webhook_mode_rejected(self):
        client, _ = _make_webhook_client()
        with pytest.raises(SlackBadRequestError, match='bot token'):
            client.channel_history(channel='C-1')


# ===========================================================================
# Error mapping
# ===========================================================================


class TestErrorMapping:
    @pytest.mark.parametrize('code', ['invalid_auth', 'not_authed', 'account_inactive', 'token_revoked'])
    def test_auth_errors(self, code):
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error({'ok': False, 'error': code})
        with pytest.raises(SlackAuthenticationError, match=code):
            client.check_connection()

    def test_missing_scope_names_the_needed_scope(self):
        client, web = _make_bot_client()
        web.conversations_list.side_effect = _api_error(
            {'ok': False, 'error': 'missing_scope', 'needed': 'channels:read', 'provided': 'chat:write'}
        )
        with pytest.raises(SlackMissingScopeError, match='channels:read'):
            client.channels_list()

    def test_rate_limit_surfaces_retry_after(self):
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error(
            {'ok': False, 'error': 'ratelimited'}, status=429, headers={'Retry-After': '30'}
        )
        with pytest.raises(SlackRateLimitError, match='30') as exc_info:
            client.check_connection()
        assert exc_info.value.retry_after == 30

    def test_retry_after_header_lookup_is_case_insensitive(self):
        """Proxies/HTTP2 layers lowercase headers; the wait hint must survive."""
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error(
            {'ok': False, 'error': 'ratelimited'}, status=429, headers={'retry-after': '9'}
        )
        with pytest.raises(SlackRateLimitError, match='9') as exc_info:
            client.check_connection()
        assert exc_info.value.retry_after == 9

    def test_http_429_without_error_code_is_rate_limit(self):
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error({'ok': False}, status=429)
        with pytest.raises(SlackRateLimitError):
            client.check_connection()
        assert web.auth_test.call_count == 1

    def test_channel_not_found_is_bad_request(self):
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error({'ok': False, 'error': 'channel_not_found'})
        with pytest.raises(SlackBadRequestError, match='channel_not_found'):
            client.check_connection()

    @pytest.mark.parametrize('code', ['internal_error', 'service_unavailable', 'fatal_error'])
    def test_server_error_codes(self, code):
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error({'ok': False, 'error': code})
        with pytest.raises(SlackServerError, match=code):
            client.check_connection()

    def test_http_5xx_without_error_code_is_server_error(self):
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error({'ok': False}, status=503)
        with pytest.raises(SlackServerError, match='503'):
            client.check_connection()

    def test_unexpected_exception_maps_to_server_error(self):
        client, web = _make_bot_client()
        web.auth_test.side_effect = RuntimeError(f'socket blew up for token {TEST_TOKEN}')
        with pytest.raises(SlackServerError, match='RuntimeError') as exc_info:
            client.check_connection()
        assert TEST_TOKEN not in str(exc_info.value)

    @pytest.mark.parametrize(
        'payload,status',
        [
            ({'ok': False, 'error': 'invalid_auth'}, 200),
            ({'ok': False, 'error': 'missing_scope', 'needed': 'chat:write'}, 200),
            ({'ok': False, 'error': 'ratelimited'}, 429),
            ({'ok': False, 'error': 'channel_not_found'}, 200),
            ({'ok': False, 'error': 'internal_error'}, 500),
        ],
    )
    def test_token_never_appears_in_mapped_errors(self, payload, status):
        """Even when the answer's other fields echo the token, ours must not."""
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error(
            {**payload, 'warning': f'request with token {TEST_TOKEN}'}, status=status
        )
        with pytest.raises(SlackError) as exc_info:
            client.check_connection()
        assert TEST_TOKEN not in str(exc_info.value)

    def test_an_error_field_that_is_not_a_slack_code_is_never_shown(self):
        """Only Slack's structured code is shown, in its shape: free text in its place is not."""
        client, web = _make_bot_client()
        web.auth_test.side_effect = _api_error(
            {'ok': False, 'error': f'bad token {TEST_TOKEN} at https://proxy.internal', 'needed': 'x y'}
        )
        with pytest.raises(SlackBadRequestError) as exc_info:
            client.check_connection()
        assert str(exc_info.value) == 'Slack API error: unknown_error'

    def test_a_body_that_is_not_json_is_named_by_its_status(self):
        client, _ = _make_bot_client()
        client._web = _connection_client(lambda request: httpx.Response(502, text=f'<html>{TEST_TOKEN}</html>'))
        with pytest.raises(SlackServerError) as exc_info:
            client.check_connection()
        assert str(exc_info.value) == 'Slack server error (HTTP 502)'

    def test_a_redirect_is_not_followed_and_fails_the_call(self):
        seen = []

        def upstream(request):
            seen.append(request)
            return httpx.Response(302, headers={'location': 'https://elsewhere.example/api/auth.test'})

        client, _ = _make_bot_client()
        client._web = _connection_client(upstream)
        with pytest.raises(SlackBadRequestError, match='HTTP 302'):
            client.check_connection()
        assert len(seen) == 1

    def test_transport_cause_is_preserved_and_the_call_is_sent_twice(self, monkeypatch):
        """No answer: retried once (slack_sdk's default handler), then named by type, never by its text."""
        waits = []
        monkeypatch.setattr(slack_client.time, 'sleep', waits.append)
        original = httpx.ConnectError('connection refused by 127.0.0.1:7480')
        client, web = _make_bot_client()
        web.auth_test.side_effect = original
        with pytest.raises(SlackServerError) as exc_info:
            client.check_connection()
        assert str(exc_info.value) == 'Unexpected Slack error (ConnectError)'
        assert exc_info.value.__cause__ is original
        assert web.auth_test.call_count == 2
        assert waits == [slack_client._CONNECT_RETRY_DELAY]

    def test_a_transport_failure_then_an_answer_succeeds(self, monkeypatch):
        monkeypatch.setattr(slack_client.time, 'sleep', lambda _s: None)
        client, web = _make_bot_client()
        web.auth_test.side_effect = [httpx.ConnectError('reset'), {'ok': True, 'team': 'Acme'}]
        assert client.check_connection()['team'] == 'Acme'

    def test_a_post_that_may_have_reached_slack_is_never_sent_again(self, monkeypatch):
        """A read timeout can come after Slack posted the message: a resend would post it twice."""
        monkeypatch.setattr(slack_client.time, 'sleep', lambda _s: None)
        client, web = _make_bot_client()
        web.chat_postMessage.side_effect = httpx.ReadTimeout('timed out')
        with pytest.raises(SlackServerError) as exc_info:
            client.message_post(channel='#general', text='hello')
        assert str(exc_info.value) == 'Unexpected Slack error (ReadTimeout)'
        assert web.chat_postMessage.call_count == 1

    @pytest.mark.parametrize(
        'error', [httpx.ConnectError('refused'), httpx.ConnectTimeout('timed out'), httpx.PoolTimeout('timed out')]
    )
    def test_a_post_that_was_never_sent_is_sent_once_more(self, monkeypatch, error):
        """No connection was made, so nothing reached Slack and the resend cannot post twice."""
        monkeypatch.setattr(slack_client.time, 'sleep', lambda _s: None)
        client, web = _make_bot_client()
        web.chat_postMessage.side_effect = [error, {'ok': True, 'channel': 'C-1', 'ts': '1.0', 'message': {}}]
        assert client.message_post(channel='#general', text='hello')['ts'] == '1.0'
        assert web.chat_postMessage.call_count == 2

    def test_a_read_that_timed_out_is_sent_once_more(self, monkeypatch):
        """A read changes nothing at Slack, so a timeout after it was sent may resend it."""
        monkeypatch.setattr(slack_client.time, 'sleep', lambda _s: None)
        client, web = _make_bot_client()
        web.conversations_history.side_effect = [httpx.ReadTimeout('timed out'), _history_page([])]
        assert client.channel_history(channel='C-1') == []
        assert web.conversations_history.call_count == 2


# ===========================================================================
# Exception hierarchy
# ===========================================================================


class TestExceptionHierarchy:
    def test_all_errors_inherit_from_slack_error(self):
        assert issubclass(SlackAuthenticationError, SlackError)
        assert issubclass(SlackMissingScopeError, SlackError)
        assert issubclass(SlackRateLimitError, SlackError)
        assert issubclass(SlackBadRequestError, SlackError)
        assert issubclass(SlackServerError, SlackError)

    def test_slack_error_inherits_from_exception(self):
        assert issubclass(SlackError, Exception)
        assert not issubclass(SlackError, ValueError)

    def test_class_names_carry_circuit_breaker_hints(self):
        assert 'Authentication' in SlackAuthenticationError.__name__
        assert 'RateLimit' in SlackRateLimitError.__name__
        assert 'BadRequest' in SlackBadRequestError.__name__
        assert 'ServerError' in SlackServerError.__name__


# ===========================================================================
# IGlobal
# ===========================================================================


#: The node's stored config: it names its connection under the type's standard name
ON_CONNECTION = {'connection': 'Slack bot'}


def _make_iglobal(conn_config=None):
    """An IGlobal on the stored config; ``self.config`` resolves it through the engine's schema."""
    iglobal = iglobal_mod.IGlobal()

    mock_endpoint = Mock()
    mock_endpoint.endpoint = Mock()
    mock_endpoint.endpoint.bag = {}
    iglobal.IEndpoint = mock_endpoint

    # A plain namespace, not a Mock: the base reads the node identity off glb
    # for config.node, so an auto-created attribute would masquerade as one
    iglobal.glb = SimpleNamespace(
        logicalType='rocketride.tool_slack', connConfig=ON_CONNECTION if conn_config is None else conn_config
    )
    return iglobal


class _Config(dict):
    """
    A control's resolved config as the node reads it (``config.get``, ``config.node``), built by hand.

    It stands a setting the services file no longer declares beside the node's own, which the engine's resolution
    cannot hold.
    """

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


_MOCK_ENV = {
    'ROCKETRIDE_SLACK_TOKEN': '',
    'ROCKETRIDE_SLACK_WEBHOOK_URL': '',
}


def _no_install() -> ModuleType:
    """A ``depends`` that installs nothing: the node declares its requirements whatever the environment says (R427)."""
    stub = ModuleType('depends')
    stub.depends = lambda *args, **kwargs: None
    return stub


def _server(token=None, webhook=None, mode=None):
    """
    A stand-in for ``self.server``: serves a slack connection in ``mode``, holding that mode's field.

    The fields are handed as the node is handed them: the mode, and the mode's own field by its short name. With no
    ``mode``, it is the one the given value is the field of (``webhook`` for a URL, else ``bot``); a mode named
    outright is served with the value given for it alone.
    """
    if mode is None:
        mode = 'webhook' if webhook is not None else 'bot'
    if mode == 'bot':
        return StandInServer({'slack': {'credentialMode': mode, 'token': token}})
    if mode == 'webhook':
        return StandInServer({'slack': {'credentialMode': mode, 'webhookUrl': webhook}})
    return StandInServer({'slack': {'credentialMode': mode, 'token': token, 'webhookUrl': webhook}})


def _services():
    """The node's services.json: JSON with ``//`` comments, on lines of their own or after a value."""
    text = (_NODES_SRC / 'nodes' / 'tool_slack' / 'services.json').read_text(encoding='utf-8')
    return json.loads(re.sub(r'^\s*//.*$|\s//[^"\n]*$', '', text, flags=re.MULTILINE))


def test_the_service_takes_one_slack_connection_in_its_bot_or_its_webhook_mode():
    """The connection states its mode: bot holds the bot token alone, webhook the incoming-webhook URL alone."""
    services = _services()
    block = services['credentials']
    # The label stays the type's standard name, though the connection may be in its webhook mode
    assert block['type'] == 'slack' and block['label'] == 'Slack bot' and block['description']
    assert 'when' not in block and 'credentialModes' not in block
    assert block['properties'] == ['slack.credentialMode']
    definitions = services['propertyDefinitions']
    mode = definitions['slack.credentialMode']
    assert (mode['name'], mode['type'], mode['default']) == ('credentialMode', 'string', 'bot')
    assert {value: branch['properties'] for value, branch in mode['enum'].items()} == {
        'bot': ['slack.token'],
        'webhook': ['slack.webhookUrl'],
    }
    # Each mode's one field is its secret, required in that mode
    for name in ('slack.token', 'slack.webhookUrl'):
        field = definitions[name]
        assert field['secret'] is True and field['required'] is True and 'optional' not in field, name
    # The node's own settings hold nothing, and no tile reads a setting the node does not have
    assert services['properties'] == ['type']
    assert 'webhookUrl' not in json.dumps(services.get('tile', []))
    # The test's connection is a bot, its token under the bot mode's stored key
    connection = services['test']['connection']
    assert connection['fields'] == {'credentialMode': 'bot'} and list(connection['secretFields']) == ['bot.token']


class TestIGlobal:
    def _begin(self, config=None, env=None, token=None, server=None):
        iglobal = _make_iglobal(config)
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        server = patch.object(iglobal_mod.IGlobal, 'server', server or _server(token), create=True)
        with (
            patch.dict(os.environ, {**_MOCK_ENV, **(env or {})}, clear=False),
            patch.dict(sys.modules, {'depends': _no_install()}),
            server,
        ):
            iglobal.beginGlobal()
        return iglobal

    def _begin_on(self, resolved, server):
        """Start an IGlobal on a resolved config written by hand (``resolved``), served by ``server``."""
        iglobal = _make_iglobal()
        iglobal._config_restricted = _Config(resolved, node=SimpleNamespace(provider='rocketride.tool_slack'))
        with (
            patch.dict(os.environ, _MOCK_ENV, clear=False),
            patch.dict(sys.modules, {'depends': _no_install()}),
            patch.object(iglobal_mod.IGlobal, 'server', server, create=True),
        ):
            iglobal.beginGlobal()
        return iglobal

    def test_the_node_has_no_code_path_for_a_webhook_url_of_its_own(self):
        """Red on the code that posted through the node's own webhook URL and asked for no connection."""
        server = _server(TEST_TOKEN)
        iglobal = self._begin_on({'webhookUrl': TEST_WEBHOOK}, server)
        try:
            assert server.fetches == ['slack']
            assert iglobal._slack._webhook is None
            assert iglobal._slack._web is iglobal._web
            assert iglobal._web.headers['authorization'] == f'Bearer {TEST_TOKEN}'
        finally:
            iglobal.endGlobal()

    def test_the_webhook_url_is_the_connections(self):
        """Red on the code that read the webhook URL from the node's settings: it ran as a bot on this connection."""
        server = _server('', TEST_WEBHOOK)
        iglobal = self._begin(server=server)
        try:
            assert server.fetches == ['slack']
            assert iglobal._slack._webhook_url == TEST_WEBHOOK
            assert iglobal._slack._webhook is iglobal._hook and iglobal._web is None
            # The URL is the whole address and the secret: the post carries no token
            assert 'authorization' not in iglobal._hook.headers
        finally:
            iglobal.endGlobal()

    @pytest.mark.parametrize('mode', ['bot', 'webhook'])
    def test_the_mode_decides_and_only_its_own_field_is_read(self, mode):
        """The server hands a mode's own field alone; even beside the other's, the node reads only its mode's."""
        server = StandInServer({'slack': {'credentialMode': mode, 'token': TEST_TOKEN, 'webhookUrl': TEST_WEBHOOK}})
        iglobal = self._begin(server=server)
        try:
            if mode == 'bot':
                assert iglobal._slack._webhook is None and iglobal._hook is None
                assert iglobal._web.headers['authorization'] == f'Bearer {TEST_TOKEN}'
            else:
                assert iglobal._slack._webhook_url == TEST_WEBHOOK and iglobal._web is None
                assert 'authorization' not in iglobal._hook.headers
        finally:
            iglobal.endGlobal()

    @pytest.mark.parametrize('value', [None, '', '  '], ids=['absent', 'empty', 'blank'])
    @pytest.mark.parametrize(
        'mode, said',
        [
            ('bot', "Slack connection's bot token is empty"),
            ('webhook', "Slack connection's incoming-webhook URL is empty"),
        ],
    )
    def test_a_connection_whose_modes_field_is_blank_is_refused_in_words(self, mode, said, value):
        """Red on the code that built a bot client on an empty token."""
        server = _server(value, value, mode=mode)
        with pytest.raises(ValueError, match=said):
            self._begin(server=server)

    @pytest.mark.parametrize('mode', [None, '', 'both', 'Bot'], ids=['absent', 'empty', 'unknown', 'case'])
    def test_a_connection_stating_neither_mode_is_refused_in_words(self, mode):
        """No fallback: a connection that states no mode is never read for whichever field it holds."""
        fields = {'token': TEST_TOKEN, 'webhookUrl': TEST_WEBHOOK}
        if mode is not None:
            fields['credentialMode'] = mode
        with pytest.raises(ValueError, match='states neither of its modes') as refused:
            self._begin(server=StandInServer({'slack': fields}))
        assert TEST_TOKEN not in str(refused.value) and TEST_WEBHOOK not in str(refused.value)

    def test_begin_global_bot_mode_fetches_the_token_once_and_builds_the_client_from_it(self):
        server = _server(TEST_TOKEN)
        iglobal = self._begin(server=server)
        try:
            assert server.fetches == ['slack'], 'one fetch, in beginGlobal'
            assert iglobal._slack is not None
            assert iglobal._slack._webhook is None
            assert iglobal._slack._web is iglobal._web
            assert str(iglobal._web.base_url) == f'{_API}/'
            assert iglobal._web.headers['authorization'] == f'Bearer {TEST_TOKEN}'
        finally:
            iglobal.endGlobal()

    def test_begin_global_webhook_mode_builds_the_nodes_own_client(self):
        """The webhook is posted through an httpx client the node built, that reads nothing from the environment."""
        iglobal = self._begin(server=_server(webhook=TEST_WEBHOOK))
        try:
            assert iglobal._slack is not None
            assert isinstance(iglobal._hook, httpx.Client)
            assert iglobal._slack._webhook is iglobal._hook
            assert iglobal._slack._webhook_url == TEST_WEBHOOK
            assert iglobal._hook.trust_env is False
            # No credential of its own: the URL is the whole address and the secret
            assert 'authorization' not in iglobal._hook.headers
            assert iglobal._web is None
        finally:
            iglobal.endGlobal()

    def test_webhook_client_keeps_no_cookie(self, monkeypatch):
        """A cookie the webhook's answer sets is not kept, so the next post carries none."""
        _, received = _record_transports(monkeypatch, _webhook_answer(headers={'Set-Cookie': 'sid=one; Path=/'}))
        iglobal = self._begin(server=_server(webhook=TEST_WEBHOOK))
        try:
            iglobal._slack.message_post(text='first')
            iglobal._slack.message_post(text='second')
            assert len(iglobal._hook.cookies.jar) == 0
            assert [request.headers.get('cookie') for _, request in received] == [None, None]
        finally:
            iglobal.endGlobal()

    def test_webhook_post_ignores_a_proxy_in_the_environment(self, monkeypatch):
        """With HTTPS_PROXY/HTTP_PROXY set, the post still goes straight to the webhook's host.

        Every transport httpx builds is a stand-in, so nothing is sent: a client that took the
        environment's proxy would build a proxy transport for it and send the post there.
        """
        proxy = 'http://127.0.0.1:9'
        for name in ('HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy', 'http_proxy'):
            monkeypatch.setenv(name, proxy)
        for name in ('NO_PROXY', 'no_proxy', 'ALL_PROXY', 'all_proxy'):
            monkeypatch.delenv(name, raising=False)
        built, received = _record_transports(monkeypatch)

        iglobal = self._begin(server=_server(webhook=TEST_WEBHOOK))
        try:
            # Checked before anything is posted, so a client that is not the node's own sends nothing
            assert isinstance(iglobal._slack._webhook, httpx.Client)
            assert iglobal._slack.message_post(text='hi')['ok'] is True
        finally:
            iglobal.endGlobal()

        assert [kwargs.get('proxy') for kwargs in built] == [None], 'one transport, and no proxy one'
        assert built[0]['trust_env'] is False
        ((via, request),) = received
        assert via is None
        assert str(request.url) == TEST_WEBHOOK
        assert request.url.host == 'hooks.slack.example'
        assert json.loads(request.content) == {'text': 'hi'}

    def test_webhook_client_trusts_what_bot_modes_trusts(self, monkeypatch):
        """Both modes' clients are built alike: the same TLS trust, no certificate setting from the environment."""
        built, _ = _record_transports(monkeypatch)
        hook_global = self._begin(server=_server(webhook=TEST_WEBHOOK))
        bot_global = self._begin(token=TEST_TOKEN)
        try:
            webhook_transport, bot_transport = built
            assert webhook_transport == bot_transport
            assert webhook_transport['verify'] is True and webhook_transport['trust_env'] is False
        finally:
            hook_global.endGlobal()
            bot_global.endGlobal()

    def test_end_global_closes_the_webhook_client(self):
        iglobal = self._begin(server=_server(webhook=TEST_WEBHOOK))
        hook = iglobal._hook
        iglobal.endGlobal()
        assert hook.is_closed
        assert iglobal._hook is None and iglobal._slack is None

    def test_the_node_needs_no_slack_sdk(self):
        """Both modes speak HTTP through httpx: the node neither imports nor requires slack_sdk."""
        node_dir = _NODES_SRC / 'nodes' / 'tool_slack'
        for path in node_dir.glob('*.py'):
            source = path.read_text(encoding='utf-8')
            assert 'import slack_sdk' not in source and 'from slack_sdk' not in source, path.name
        requirements = (node_dir / 'requirements.txt').read_text(encoding='utf-8')
        packages = [line.strip() for line in requirements.splitlines() if line.strip() and not line.startswith('#')]
        assert packages == ['httpx']

    def test_a_refusal_keeps_the_servers_code_and_builds_no_client(self):
        server = _server(TEST_TOKEN)
        server.refuse('slack', 'unavailable', 'No connection is chosen for this node')
        iglobal = _make_iglobal()

        with (
            patch.dict(sys.modules, {'depends': _no_install()}),
            patch.object(iglobal_mod.IGlobal, 'server', server, create=True),
            pytest.raises(CredentialRefused) as raised,
        ):
            iglobal.beginGlobal()

        assert raised.value.code == 'unavailable'
        assert iglobal._web is None and iglobal._hook is None and iglobal._slack is None

    def test_begin_global_bad_webhook_raises_prefixed_error(self):
        with pytest.raises(ValueError, match='tool_slack: .*https'):
            self._begin(server=_server(webhook='http://hooks.slack.example/services/x'))

    def test_the_node_imports_nothing_of_the_egress_proxy(self):
        for path in (_NODES_SRC / 'nodes' / 'tool_slack').glob('*.py'):
            assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name

    def test_begin_global_has_no_process_env_fallback(self):
        """The token and the webhook URL are the connection's: neither is read from the environment."""
        iglobal = self._begin(
            env={'ROCKETRIDE_SLACK_TOKEN': 'xoxb-env-not-read', 'ROCKETRIDE_SLACK_WEBHOOK_URL': TEST_WEBHOOK},
            token=TEST_TOKEN,
        )
        try:
            assert iglobal._slack._webhook is None
            assert iglobal._slack._web is iglobal._web
            assert iglobal._web.headers['authorization'] == f'Bearer {TEST_TOKEN}'
        finally:
            iglobal.endGlobal()

    def test_end_global_closes_the_connections_client(self):
        iglobal = self._begin(token=TEST_TOKEN)
        web = iglobal._web
        iglobal.endGlobal()
        assert web.is_closed
        assert iglobal._web is None and iglobal._slack is None

    def test_the_requirements_are_declared_whatever_the_environment_says(self, monkeypatch):
        """R427: the node reads no environment variable, so RR_MOCK no longer skips ``depends``."""
        iglobal = _make_iglobal()
        declared = []
        stub = ModuleType('depends')
        stub.depends = declared.append
        monkeypatch.setitem(sys.modules, 'depends', stub)
        monkeypatch.setenv('RR_MOCK', 'nodes/test/mocks')

        iglobal._ensure_dependencies()

        assert len(declared) == 1 and declared[0].replace('\\', '/').endswith('tool_slack/requirements.txt')

    def test_end_global_clears_client(self):
        iglobal = _make_iglobal()
        iglobal._slack = Mock()
        iglobal.endGlobal()
        assert iglobal._slack is None


# ===========================================================================
# IInstance tool wrappers
# ===========================================================================


def _make_instance(client=None):
    inst = iinstance_mod.IInstance()
    inst.IGlobal = Mock()
    inst.IGlobal._slack = client if client is not None else Mock()
    return inst


class TestIInstance:
    def test_check_connection_delegates(self):
        inst = _make_instance()
        inst.IGlobal._slack.check_connection.return_value = {'ok': True}
        assert inst.check_connection({}) == {'ok': True}

    def test_client_not_initialized_raises(self):
        inst = _make_instance()
        inst.IGlobal._slack = None
        with pytest.raises(RuntimeError, match='not initialized'):
            inst.check_connection({})

    def test_message_post_defaults(self):
        inst = _make_instance()
        inst.message_post({'channel': '#general', 'text': 'hi'})
        inst.IGlobal._slack.message_post.assert_called_once_with(
            channel='#general', text='hi', thread_ts=None, unfurl_links=True
        )

    def test_message_post_thread_and_unfurl_passthrough(self):
        inst = _make_instance()
        inst.message_post({'channel': 'C-1', 'text': 'hi', 'thread_ts': '12345.6789', 'unfurl_links': False})
        kwargs = inst.IGlobal._slack.message_post.call_args.kwargs
        assert kwargs['thread_ts'] == '12345.6789'
        assert kwargs['unfurl_links'] is False

    def test_message_post_requires_text(self):
        inst = _make_instance()
        with pytest.raises(ValueError, match='text'):
            inst.message_post({'channel': 'C-1'})
        inst.IGlobal._slack.message_post.assert_not_called()

    def test_channels_list_absent_limit_passes_none(self):
        """Defaulting happens in SlackClient._coerce_limit, not the wrapper."""
        inst = _make_instance()
        inst.channels_list({})
        inst.IGlobal._slack.channels_list.assert_called_once_with(limit=None)

    def test_channels_list_passes_limit_through_raw(self):
        """Capping happens in SlackClient._coerce_limit, not the wrapper."""
        inst = _make_instance()
        inst.channels_list({'limit': 99999})
        inst.IGlobal._slack.channels_list.assert_called_once_with(limit=99999)

    def test_channels_list_invalid_limit_gets_clean_error(self):
        """End-to-end through a real SlackClient: no bare int() traceback."""
        inst = _make_instance(_make_bot_client()[0])
        with pytest.raises(ValueError, match='limit must be an integer'):
            inst.channels_list({'limit': 'ten'})

    def test_channel_history_defaults(self):
        inst = _make_instance()
        inst.channel_history({'channel': 'C-1'})
        inst.IGlobal._slack.channel_history.assert_called_once_with(channel='C-1', limit=None, oldest=None, latest=None)

    def test_channel_history_passes_limit_through_and_coerces_ts(self):
        inst = _make_instance()
        inst.channel_history({'channel': 'C-1', 'limit': 999, 'oldest': 12345.0001, 'latest': '12345.0009'})
        kwargs = inst.IGlobal._slack.channel_history.call_args.kwargs
        assert kwargs['limit'] == 999
        assert kwargs['oldest'] == '12345.0001'
        assert kwargs['latest'] == '12345.0009'

    def test_channel_history_fractional_limit_gets_clean_error(self):
        """End-to-end through a real SlackClient: 2.5 is rejected, not truncated."""
        inst = _make_instance(_make_bot_client()[0])
        with pytest.raises(ValueError, match='limit must be an integer'):
            inst.channel_history({'channel': 'C-1', 'limit': 2.5})

    def test_channel_history_requires_channel(self):
        inst = _make_instance()
        with pytest.raises(ValueError, match='channel'):
            inst.channel_history({})
        inst.IGlobal._slack.channel_history.assert_not_called()
