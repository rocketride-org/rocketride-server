# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Slack tool's bot mode reaches Slack through its connection at the egress proxy, never with a token of its own.

The node's service declares a ``slack`` credential that applies only when no
webhook URL is set (``"when": {"webhookUrl": [null]}``), and its config holds
no token. In bot mode ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``), whose base
URL is Slack's Web API (/api) at the proxy, and the four calls go through it
with slack_sdk's verbs. These tests run the node's real client against a
stand-in proxy on a local port, or a stand-in upstream on an
``httpx.MockTransport``, and check: the four method paths under the
connection's URL, the label and the engine's token, no token at all (the
proxy writes the connection's into ``Authorization``), cursor pagination on
the same endpoints, Slack's ``ok: false`` errors, and the proxy's refusal
named in its own words. Webhook mode is test_slack.py's, unchanged.

The declaration, config and conversion tests read the engine's catalog
(``rocketlib.getServiceSchema``, ``convert_pipeline``): they need an engine
serving this tree's services.json.
"""

import json
from pathlib import Path
from urllib.parse import parse_qsl

import httpx
import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.client import http_client
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json
from test.tool_slack.test_slack import (
    _BASE,
    TEST_TOKEN,
    TEST_WEBHOOK,
    SlackBadRequestError,
    SlackClient,
    SlackError,
    SlackMissingScopeError,
    SlackRateLimitError,
    SlackServerError,
    _connection_client,
)

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_slack'

_LOGICAL_TYPE = 'tool_slack'


def _bot(handler):
    """A bot-mode SlackClient on its connection, the upstream answering through ``handler``."""
    return SlackClient(_LOGICAL_TYPE, {}, {}, web=_connection_client(handler))


def _recorder(answer):
    """An upstream that records each request and answers it with ``answer(request)``."""
    seen = []

    def upstream(request):
        seen.append(request)
        return answer(request)

    return upstream, seen


def _ok(payload=None):
    return lambda _request: httpx.Response(200, json={'ok': True, **(payload or {})})


# =============================================================================
# The declaration and the conversion
# =============================================================================


def test_the_service_declares_a_slack_credential_only_without_a_webhook():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'slack', 'when': {'webhookUrl': [None]}}
    assert service['properties'] == ['type', 'slack.webhookUrl']
    # No token field and no variable feeding one
    assert 'slack.token' not in service['propertyDefinitions']
    assert 'ROCKETRIDE_SLACK_TOKEN' not in json.dumps(service)
    # The webhook URL stays: it is the other mode's
    assert service['propertyDefinitions']['slack.webhookUrl']['env'] == 'ROCKETRIDE_SLACK_WEBHOOK_URL'
    # A pipe written with a token converts: the token is dropped, never refused
    assert service['legacy']['dropped'] == ['token']
    assert [rule['key'] for rule in service['legacy']['warn']] == ['token']
    assert service['legacy']['warn'][0]['secret'] is True
    # The smoke case's connection carries a placeholder token, never a real one
    assert set(service['test']['connection']['secretFields']) == {'token'}


def test_the_config_holds_no_token():
    """Catalog-dependent: the engine must serve this tree's tool_slack schema."""
    with pytest.raises(ConfigError, match='token'):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'token': TEST_TOKEN})


#: The notice a pipe that stored a token gets, naming none of it (legacy.warn, "secret": true).
_SECRET_NOTICE = (
    "tool_slack no longer holds a Slack bot token: the token this pipe stored, its own or a variable's, is not "
    'read. Create a Slack connection with that token and choose it for this node (Settings > Agent Connections). '
    'A webhook URL, when the pipe has one, is kept and still used'
)


def _converted(stored):
    pipeline = {
        'name': 'S',
        'project_id': 's',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'S', 'config': stored}],
    }
    return convert_pipeline(pipeline)


def test_a_pipe_saved_with_a_token_converts_with_the_removal_and_the_connection_notice():
    """Catalog-dependent (the converter reads the engine's definition)."""
    result = _converted({'type': _LOGICAL_TYPE, 'token': '${ROCKETRIDE_SLACK_TOKEN}', 'webhookUrl': ''})

    assert not result.errors and result.touched
    assert 'token' not in result.pipeline['components'][0]['config']
    messages = [w['message'] for w in result.warnings]
    assert _SECRET_NOTICE in messages
    assert not any('ROCKETRIDE_SLACK_TOKEN' in message for message in messages)


def test_a_webhook_pipe_keeps_its_url_and_gets_no_notice():
    """Catalog-dependent. An empty token is no token: the notice is for pipes that stored one."""
    result = _converted({'type': _LOGICAL_TYPE, 'token': '', 'webhookUrl': '${ROCKETRIDE_SLACK_WEBHOOK_URL}'})

    assert not result.errors
    config = result.pipeline['components'][0]['config']
    assert config['webhookUrl'] == '${ROCKETRIDE_SLACK_WEBHOOK_URL}'
    assert 'token' not in config
    assert _SECRET_NOTICE not in [w['message'] for w in result.warnings]


def test_an_old_profile_pipe_that_stored_a_token_is_told_too():
    """Catalog-dependent. An old profile's dropped keys go without the removal warning: the secret notice still reaches it."""
    result = _converted({'profile': 'default', 'default': {'token': TEST_TOKEN, 'webhookUrl': ''}})

    assert not result.errors
    messages = [w['message'] for w in result.warnings]
    assert _SECRET_NOTICE in messages
    assert not any(TEST_TOKEN in message for message in messages)
    assert TEST_TOKEN not in json.dumps(result.pipeline)


def test_an_old_profile_webhook_pipe_keeps_its_url():
    """Catalog-dependent."""
    result = _converted({'profile': 'default', 'default': {'token': '', 'webhookUrl': TEST_WEBHOOK}})

    assert not result.errors
    assert TEST_WEBHOOK in json.dumps(result.pipeline['components'][0]['config'])


# =============================================================================
# The four calls, through the connection
# =============================================================================


def test_a_post_goes_to_the_connections_url_with_the_label_and_no_token():
    """A real socket: chat.postMessage as slack_sdk sent it (POST, JSON body), at the stand-in proxy."""
    with StandInProxy({'ok': True, 'channel': 'C-1', 'ts': '1.2', 'message': {}}) as proxy:
        client = SlackClient(_LOGICAL_TYPE, {}, {}, web=http_client(egress_credential(proxy.url(_BASE))))
        try:
            result = client.message_post(channel='C-1', text='hello', thread_ts='1.1', unfurl_links=False)
        finally:
            client._web.close()

    assert result == {'ok': True, 'channel': 'C-1', 'ts': '1.2', 'thread_ts': '1.1'}
    (request,) = proxy.requests
    headers = request['headers']
    assert request['method'] == 'POST'
    assert request['path'] == f'{_BASE}/chat.postMessage'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['content-type'].startswith('application/json')
    # No token of the node's in any slot: the proxy writes the connection's into authorization
    assert 'authorization' not in headers
    assert request['body'] == {'channel': 'C-1', 'text': 'hello', 'unfurl_links': False, 'thread_ts': '1.1'}


@pytest.mark.parametrize(
    ('call', 'method', 'path', 'query'),
    [
        (lambda c: c.check_connection(), 'POST', '/auth.test', {}),
        (lambda c: c.message_post(channel='C-1', text='hi'), 'POST', '/chat.postMessage', {}),
        (lambda c: c.channels_list(limit=5), 'GET', '/conversations.list', {'types': 'public_channel', 'limit': '5'}),
        (
            lambda c: c.channel_history(channel='C-1', limit=3, oldest='1.0', latest='2.0'),
            'GET',
            '/conversations.history',
            {'channel': 'C-1', 'limit': '3', 'oldest': '1.0', 'latest': '2.0'},
        ),
    ],
)
def test_each_tool_calls_its_method_under_the_connections_url(call, method, path, query):
    """The four calls the type's allow list names, with slack_sdk's verbs, and no other, under /h/slack/api."""
    upstream, seen = _recorder(_ok())
    call(_bot(upstream))

    assert [(request.method, request.url.path) for request in seen] == [(method, f'{_BASE}{path}')]
    assert dict(parse_qsl(seen[0].url.query.decode())) == query
    assert 'authorization' not in seen[0].headers


def test_channels_list_pages_by_cursor_on_the_same_endpoint():
    def answer(request):
        cursor = request.url.params.get('cursor')
        channels = [{'id': f'C{n}', 'name': f'c{n}'} for n in ((1, 2) if cursor is None else (3,))]
        nxt = 'page-2' if cursor is None else ''
        return httpx.Response(200, json={'ok': True, 'channels': channels, 'response_metadata': {'next_cursor': nxt}})

    upstream, seen = _recorder(answer)
    result = _bot(upstream).channels_list(limit=10)

    assert [ch['id'] for ch in result] == ['C1', 'C2', 'C3']
    assert [request.url.path for request in seen] == [f'{_BASE}/conversations.list'] * 2
    assert 'cursor' not in seen[0].url.params
    assert seen[1].url.params['cursor'] == 'page-2'
    assert seen[1].url.params['limit'] == '8'


def test_channel_history_pages_by_cursor_while_has_more():
    def answer(request):
        first = request.url.params.get('cursor') is None
        return httpx.Response(
            200,
            json={
                'ok': True,
                'messages': [{'ts': '2.0' if first else '1.0', 'user': 'U', 'text': 't'}],
                'has_more': first,
                'response_metadata': {'next_cursor': 'c2' if first else ''},
            },
        )

    upstream, seen = _recorder(answer)
    result = _bot(upstream).channel_history(channel='C-1', limit=5)

    assert [m['ts'] for m in result] == ['2.0', '1.0']
    assert [request.url.params.get('cursor') for request in seen] == [None, 'c2']
    assert all(request.url.params['channel'] == 'C-1' for request in seen)


# =============================================================================
# Failures
# =============================================================================


def test_slacks_ok_false_keeps_its_code():
    upstream, _ = _recorder(lambda r: httpx.Response(200, json={'ok': False, 'error': 'channel_not_found'}))
    with pytest.raises(SlackBadRequestError, match='channel_not_found — check the channel ID or name'):
        _bot(upstream).message_post(channel='C-NOPE', text='hi')


def test_a_missing_scope_names_the_scope():
    upstream, _ = _recorder(
        lambda r: httpx.Response(200, json={'ok': False, 'error': 'missing_scope', 'needed': 'channels:read'})
    )
    with pytest.raises(SlackMissingScopeError, match='"channels:read"'):
        _bot(upstream).channels_list()


def test_a_rate_limit_carries_slacks_retry_after_and_is_not_retried():
    upstream, seen = _recorder(
        lambda r: httpx.Response(429, json={'ok': False, 'error': 'ratelimited'}, headers={'Retry-After': '12'})
    )
    with pytest.raises(SlackRateLimitError) as exc_info:
        _bot(upstream).check_connection()
    assert exc_info.value.retry_after == 12
    assert len(seen) == 1


def test_an_invalid_token_names_the_connection():
    upstream, _ = _recorder(lambda r: httpx.Response(200, json={'ok': False, 'error': 'invalid_auth'}))
    with pytest.raises(SlackError) as exc_info:
        _bot(upstream).check_connection()
    assert str(exc_info.value) == (
        'Slack authentication failed (invalid_auth) — check the Slack connection chosen for this node in Agent Connections'
    )


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason():
    refusal = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The slack credential does not allow this request'},
    )
    upstream, seen = _recorder(lambda r: refusal)
    with pytest.raises(SlackBadRequestError) as exc_info:
        _bot(upstream).channel_history(channel='C-1')

    assert len(seen) == 1
    assert str(exc_info.value) == (
        'Slack request refused by the egress proxy: The slack credential does not allow this request'
    )


def test_slack_unreachable_from_the_proxy_is_a_server_error_in_the_proxys_words():
    refusal = httpx.Response(
        502,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'upstream_unreachable', 'message': 'slack could not be reached'},
    )
    upstream, _ = _recorder(lambda r: refusal)
    with pytest.raises(SlackServerError, match='refused by the egress proxy: slack could not be reached'):
        _bot(upstream).check_connection()
