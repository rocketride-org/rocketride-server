# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Exercise AgentKit over a fake httpx transport, including the wire format."""

import json
import time
from unittest.mock import Mock

import httpx
import pytest

from nodes.tool_scalekit import scalekit_client as sk

CONFIG = {'identifier': 'alice', 'connections': 'mail, chat'}
FIELDS = {'clientId': 'app', 'clientSecret': 'fake-secret'}
ARGS = {'connection_name': 'mail', 'tool_name': 'list_mail', 'tool_input': {}}
ACCOUNT = {'id': 'a', 'connector': 'mail', 'identifier': 'alice', 'status': 'ACTIVE'}
LIMIT = {'error_code': 'TOOL_ERROR', 'tool_error_code': 'RATE_LIMITED', 'message': 'slow down'}


class Server:
    def __init__(self):
        self.calls = []
        self.accounts = [ACCOUNT]
        self.replies = {}
        self.token_count = 0
        self.sleep = Mock()

    def handle(self, req):
        self.calls.append(req)
        path = req.url.path
        if path == '/oauth/token':
            assert 'Authorization' not in req.headers
            assert dict(httpx.QueryParams(req.content.decode())) == {
                'client_id': 'app',
                'client_secret': 'fake-secret',
                'grant_type': 'client_credentials',
            }
            self.token_count += 1
            return httpx.Response(200, json={'access_token': f'token-{self.token_count}', 'expires_in': 120})
        assert req.headers['Authorization'] == f'Bearer token-{self.token_count}'
        if self.replies.get(path):
            return self.replies[path].pop(0)
        if path == '/api/v1/connected_accounts':
            assert req.method == 'GET'
            assert req.url.params['page_size'] == '99'
            return httpx.Response(200, json={'connected_accounts': self.accounts})
        if path == '/api/v1/connected_accounts/magic_link':
            assert req.method == 'POST'
            assert json.loads(req.content) == {'identifier': 'alice', 'connector': 'mail'}
            return httpx.Response(200, json={'link': 'https://example.org/link', 'expiry': 'soon'})
        if path == '/api/v1/tools/scoped':
            assert req.url.params['filter.connection_names'] == 'mail'
            assert req.url.params['identifier'] == 'alice'
            return httpx.Response(
                200,
                json={
                    'tools': [
                        {
                            'tool': {
                                'definition': {'name': n, 'description': 'Inbox', 'input_schema': {'type': 'object'}}
                            }
                        }
                        for n in (
                            'list_mail',
                            'send_mail',
                            'delete_list_mail',
                            'update_target',
                            'mark_as_read',
                            'mail_list',
                        )
                    ]
                },
            )
        assert path == '/api/v1/execute_tool'
        assert req.method == 'POST'
        return httpx.Response(200, json={'execution_id': 'x', 'data': 42})

    def client(self, **cfg):
        return sk.AgentKit({**CONFIG, **cfg}, FIELDS, self.http)


@pytest.fixture
def server(monkeypatch):
    fake = Server()
    monkeypatch.setattr(sk.time, 'sleep', fake.sleep)
    with httpx.Client(transport=httpx.MockTransport(fake.handle), base_url='https://example.org') as http:
        fake.http = http
        yield fake


@pytest.mark.parametrize('bad', [None, '', '  ', ', ,', [], 42])
def test_invalid_connections(server, bad):
    with pytest.raises(ValueError, match='connections'):
        server.client(connections=bad)


@pytest.mark.parametrize('bad', [None, '', '  ', False])
def test_invalid_identifier(server, bad):
    with pytest.raises(ValueError, match='identifier'):
        server.client(identifier=bad)


@pytest.mark.parametrize('operation', ['execute', 'tools_list', 'authorization_link'])
@pytest.mark.parametrize('name', ['other', 'MAIL', 'mail,chat', ''])
def test_disallowed_connection_never_sends(server, operation, name):
    assert not server.client().run(operation, {'connection_name': name})['success']
    assert not server.calls


@pytest.mark.parametrize('verb', ['GET', 'list', 'search', 'Fetch', 'read'])
def test_read_verbs(server, verb):
    assert server.client().run('execute', {**ARGS, 'tool_name': verb + '_item'})['success']


@pytest.mark.parametrize(
    'name',
    [
        'get',
        'GET',
        'getUser',
        'GETUser',
        'LISTChannels',
        'get_settings',
        'list_posts',
        'list-items',
        'search.docs',
        'fetch:thread',
        'read/file',
        'GET_USER_PROFILE',
        'list_message',
        'get_thread',
        'list_labels',
        'list_tags',
        'list_bookmarks',
    ],
)
def test_read_verb_boundaries_allow(server, name):
    assert server.client().permitted(name)
    assert server.client().run('execute', {**ARGS, 'tool_name': name})['success']


@pytest.mark.parametrize(
    'name',
    [
        'update_target',
        'mark_as_read',
        'markAsRead',
        'gmail_mark_as_read',
        'mail_update_target',
        'create_list',
        'update_read_status',
        'post_blacklist',
        'create_widget',
        'mail_list',
        'github_user_repos_list',
        'getaway',
        'getter',
        'listing',
        'reader',
        'readiness',
        'prefix_get_user',
        'set_read',
        '_get_user',
        'get_and_update',
        'fetch_then_create',
        'GETAndUpdate',
        'list_and_post',
        'read_and_write',
        'list_star_message',
        'list_flag_message',
        'list_pin_message',
        'list_snooze_message',
        'list_complete_task',
        'list_close_issue',
        'list_label_message',
        'list_tag_issue',
        'list_bookmark_page',
    ],
)
def test_read_only_blocks_non_leading_or_substring_matches(server, name):
    client = server.client()
    assert not client.permitted(name)
    assert not client.run('execute', {**ARGS, 'tool_name': name})['success']
    assert not server.calls
    assert server.client(readOnly=False).permitted(name)


def test_acronym_splitter_linear_on_long_uppercase(server):
    client = server.client()
    start = time.perf_counter()
    assert client.permitted('get_' + 'A' * 16384) is True
    assert client.permitted('get_' + 'A' * 16384 + '_update') is False
    assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize('name', ['send', 'post', 'remove_list', 'DELETE_GET', 'update', ''])
def test_denied_before_network(server, name):
    assert not server.client().run('execute', {**ARGS, 'tool_name': name})['success']
    assert not server.calls


def test_deny_wins(server):
    client = server.client(readOnly=False, toolAllow='MAIL_*,chat_*', toolDeny='*send*,*_post')
    assert client.permitted('mail_update')
    assert not client.permitted('mail_send')
    assert not client.permitted('chat_post')
    assert not client.permitted('other_list')


@pytest.mark.parametrize('override,user', [(True, 'bob'), (False, 'alice'), ('true', 'alice')])
def test_identity_and_wire_format(server, override, user):
    server.accounts = [{**ACCOUNT, 'identifier': user}]
    result = server.client(allowIdentifierOverride=override).run('execute', {**ARGS, 'identifier': 'bob'})
    assert result == {'success': True, 'execution_id': 'x', 'data': 42, 'truncated': False}
    assert server.calls[1].url.params['identifier'] == user
    assert json.loads(server.calls[-1].content) == {
        'identifier': user,
        'connector': 'mail',
        'tool_name': 'list_mail',
        'params': {},
    }


def test_refresh_boundary(server, monkeypatch):
    clock = Mock(return_value=100)
    monkeypatch.setattr(sk.time, 'monotonic', clock)
    client = server.client()
    for now, count in [(100, 1), (159.99, 1), (160, 2), (220, 3)]:
        clock.return_value = now
        assert client.run('connections_list', {})['success']
        assert server.token_count == count


def test_filtered_accounts(server):
    server.accounts += [{**ACCOUNT, 'identifier': 'bob'}, {**ACCOUNT, 'connector': 'other'}]
    result = server.client().run('connections_list', {})
    assert result['accounts'] == [
        {'connection_name': 'mail', 'connector': 'mail', 'status': 'ACTIVE', 'connected_account_id': 'a'}
    ]
    assert server.calls[-1].url.params.get_list('connection_names') == ['mail', 'chat']


def test_batches(server):
    server.client(connections=','.join(map(str, range(43)))).run('connections_list', {})
    assert [len(r.url.params.get_list('connection_names')) for r in server.calls[1:]] == [20, 20, 3]


@pytest.mark.parametrize('status', ['PENDING_AUTH', 'EXPIRED', 'DISCONNECTED', 'PENDING_VERIFICATION'])
@pytest.mark.parametrize('operation', ['execute', 'tools_list', 'connections_list'])
def test_reconnect(server, status, operation):
    server.accounts = [{**ACCOUNT, 'status': status}]
    result = server.client(enableAuthorizationLinks=True).run(operation, ARGS)
    if operation == 'connections_list':
        result = result['accounts'][0]
    else:
        assert not result['success']
    assert 'mail: reconnect needed' in result['error']
    assert result['link'] == 'https://example.org/link'
    assert result['expires_at'] == 'soon'
    assert len(server.calls) == 3


def test_missing_account_link_error(server):
    server.accounts = []
    server.replies['/api/v1/connected_accounts/magic_link'] = [httpx.Response(403, json={})]
    assert 'reconnect needed' in server.client(enableAuthorizationLinks=True).run('execute', ARGS)['error']


def test_link(server):
    assert server.client(enableAuthorizationLinks=True).run('authorization_link', ARGS)['expires_at'] == 'soon'


@pytest.mark.parametrize('search,count', [('', 1), ('LIST', 1), ('inbox', 1), ('other', 0)])
def test_discovery(server, search, count):
    result = server.client().run('tools_list', {**ARGS, 'search': search})
    assert len(result['tools']) == count
    if count:
        assert result['tools'][0] == {'name': 'list_mail', 'description': 'Inbox', 'input_schema': {'type': 'object'}}


def test_pagination(server):
    server.replies['/api/v1/tools/scoped'] = [httpx.Response(200, json={'next_page_token': 'more'})]
    assert server.client().run('tools_list', ARGS)['tools']
    assert server.calls[-1].url.params['page_token'] == 'more'


@pytest.mark.parametrize('value', [None, [], 42, '{}', {'x': 'é' * 32765}])
def test_invalid_input(server, value):
    assert not server.client().run('execute', {**ARGS, 'tool_input': value})['success']
    assert not server.calls


def test_exact_input_limit(server):
    assert server.client().run('execute', {**ARGS, 'tool_input': {'x': 'é' * 32764}})['success']


@pytest.mark.parametrize('size,truncated', [(131071, False), (131072, True)])
def test_output_bytes(server, size, truncated):
    server.replies['/api/v1/execute_tool'] = [httpx.Response(200, json={'data': 'é' * size, 'execution_id': 'x'})]
    result = server.client().run('execute', ARGS)
    assert result['truncated'] is truncated
    assert len(result['data'].encode()) <= 262144


@pytest.mark.parametrize('errors', [1, 2, 3])
def test_backoff(server, errors):
    server.replies['/api/v1/execute_tool'] = [httpx.Response(429, json=LIMIT) for _ in range(errors)]
    result = server.client().run('execute', ARGS)
    assert result['success'] == (errors < 3)
    assert [c.args[0] for c in server.sleep.call_args_list] == [1, 2][:errors]
    assert len(server.calls) == 2 + min(errors + 1, 3)


@pytest.mark.parametrize(
    'status,body', [(429, {}), (429, {'error_code': 'TOOL_ERROR'}), (500, LIMIT), (400, {}), (401, {}), (503, {})]
)
def test_no_other_retry(server, status, body):
    server.replies['/api/v1/execute_tool'] = [
        httpx.Response(status, json={**body, 'message': 'failure token-1 fake-secret'})
    ]
    assert server.client().run('execute', ARGS) == {'success': False, 'error': 'failure [redacted] [redacted]'}
    server.sleep.assert_not_called()
    assert len(server.calls) == 3


@pytest.mark.parametrize('name', ['send_thread_reply', 'SEND_GET', 'list_send', 'fetchSend', 'send_search'])
def test_send_beats_read_substrings(server, name):
    client = server.client()
    assert not client.permitted(name)
    assert not client.run('execute', {**ARGS, 'tool_name': name})['success']
    assert not server.calls
    assert server.client(readOnly=False).permitted(name)


@pytest.mark.parametrize('operation', ['connections_list', 'execute', 'tools_list', 'authorization_link'])
@pytest.mark.parametrize('override', [True, False])
def test_no_links_by_default_or_for_other_users(server, operation, override):
    user = 'bob' if override else 'alice'
    server.accounts = [{**ACCOUNT, 'identifier': user, 'status': 'EXPIRED'}]
    client = server.client(enableAuthorizationLinks=override, allowIdentifierOverride=override)
    result = client.run(operation, {**ARGS, 'identifier': user})
    if operation == 'connections_list':
        result = result['accounts'][0]
    assert 'error' in result
    assert 'link' not in result
    assert all(not call.url.path.endswith('/magic_link') for call in server.calls)


def test_redact_in_flight_token_after_refresh(server, monkeypatch):
    client = server.client()
    client.access_token()

    def refresh_during_request(method, path, headers, **kwargs):
        assert headers['Authorization'] == 'Bearer token-1'
        client.token = 'token-2'
        return httpx.Response(403, json={'message': 'error token-1 token-2'})

    monkeypatch.setattr(server.http, 'request', refresh_during_request)
    assert client.run('connections_list', {})['error'] == 'error [redacted] [redacted]'


@pytest.mark.parametrize(
    'reply',
    [
        httpx.ReadTimeout('timed out'),
        httpx.Response(200, text='not-json'),
        httpx.Response(502, text='<html>bad gateway</html>'),
        httpx.Response(200, json={'data': 42}),
        httpx.Response(200, json={'execution_id': 'x'}),
        httpx.Response(200, content='{"execution_id":"x","data":NaN}', headers={'content-type': 'application/json'}),
    ],
)
def test_execute_outcome_unknown(server, monkeypatch, reply):
    client = server.client()
    orig = server.http.request

    def handle(method, path, **kwargs):
        if path == '/api/v1/execute_tool' and isinstance(reply, Exception):
            raise reply
        return orig(method, path, **kwargs)

    if not isinstance(reply, Exception):
        server.replies['/api/v1/execute_tool'] = [reply]
    monkeypatch.setattr(server.http, 'request', handle)
    result = client.run('execute', ARGS)
    assert result['success'] is False
    assert result['outcome_unknown'] is True
    assert 'reconcile' in result['error']
    server.sleep.assert_not_called()


def test_execute_token_failure_not_outcome_unknown(server, monkeypatch):
    client = server.client()
    orig = server.http.request

    def handle(method, path, **kwargs):
        if path == '/api/v1/connected_accounts':
            resp = orig(method, path, **kwargs)
            client.refresh_at = 0
            return resp
        if path == '/oauth/token' and server.token_count >= 1:
            return httpx.Response(200, text='not-json')
        return orig(method, path, **kwargs)

    monkeypatch.setattr(server.http, 'request', handle)
    result = client.run('execute', ARGS)
    assert result['success'] is False
    assert 'outcome_unknown' not in result


def test_execute_http_error_not_outcome_unknown(server):
    server.replies['/api/v1/execute_tool'] = [httpx.Response(500, json={'message': 'boom token-1'})]
    result = server.client().run('execute', ARGS)
    assert result == {'success': False, 'error': 'boom [redacted]'}
    assert 'outcome_unknown' not in result
