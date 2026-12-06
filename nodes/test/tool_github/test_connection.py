# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A PAT node with no credentialMap reaches GitHub through its connection.

Its service declares the ``github`` credential with ``when`` (authType pat, no
credentialMap), so the server gives such a node a connection and the egress proxy
writes the connection's token into each request. The node holds no token and
sends no Authorization header; a GitHub App node and a PAT node with a map reach
GitHub directly, as they always have (test_credential_routing.py,
test_iglobal_auth.py). Here: every kind of request goes to the proxy (the REST
tools, the envelope reads and writes, graphql), a renamed repository's redirect
comes back through the proxy, a ref with a slash is resolved to its SHA first (the
proxy refuses an escaped slash), and a refusal by the proxy is named in its own
words, never taken for a rate limit, never retried.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

from ._fake_github import PROXY_URL, RATE_HEADERS, FakeGitHub, dispatch, real_node, response
from ._stubs import conn_config, scoped_stubs

#: A token a pipe saved before the conversion: never read, never sent.
STORED = 'ghp_sentinel_stored_before_the_connection'

#: The proxy's refusal sentence: names the type and what was refused, never a value.
REFUSAL = 'The github credential does not allow this request'

SHA = '0123456789abcdef0123456789abcdef01234567'


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(requests, 'request', fake)
    return fake


def _refused(status=403, headers=None):
    """The proxy's own refusal, as the relay answers one: its header, its code and sentence."""
    return response(
        {'error': 'request_not_allowed', 'message': REFUSAL},
        status,
        headers={'x-rr-proxy': 'refused', **(headers or {})},
    )


# ---------------------------------------------------------------------------
# The node holds no token, and every request goes to the proxy
# ---------------------------------------------------------------------------


def test_the_node_holds_no_token_and_sends_none(github):
    github.routes[('GET', '/repos/acme/api/issues/1')] = response({'number': 1, 'title': 'bug'})
    with real_node({'token': STORED}) as inst:
        glb = inst.IGlobal
        assert glb.on_connection is True
        assert glb.token == '' and glb.secrets() == ()
        dispatch(inst, 'issue_get', {'repo': 'acme/api', 'issue_number': 1})
    [call] = github.calls
    assert call.proxied and call.bearer == ''
    assert STORED not in json.dumps([call.__dict__ for call in github.calls])


def test_the_session_is_the_egress_session_at_the_connections_url(github):
    from ai.egress.client import EgressRequestsAuth

    with real_node({}) as inst:
        route = inst.IGlobal.get_token('acme/api')
        assert route.base_url == PROXY_URL
        assert isinstance(route.session.auth, EgressRequestsAuth)
        assert route.session.trust_env is False


@pytest.mark.parametrize(
    ('tool', 'args', 'method', 'path', 'answer'),
    [
        # A REST tool (raises GitHub's error), the envelope reads, a search, an owner's call, a write
        ('repo_get', {'repo': 'acme/api'}, 'GET', '/repos/acme/api', {'full_name': 'acme/api'}),
        ('label_list', {'repo': 'acme/api'}, 'GET', '/repos/acme/api/labels', []),
        ('repo_languages', {'repo': 'acme/api'}, 'GET', '/repos/acme/api/languages', {'Python': 1}),
        ('user_get', {}, 'GET', '/user', {'login': 'octocat', 'type': 'User'}),
        ('search_issues', {'query': 'crash'}, 'GET', '/search/issues', {'total_count': 0, 'items': []}),
        ('org_list_repos', {'org': 'acme'}, 'GET', '/orgs/acme/repos', []),
        (
            'issue_add_labels',
            {'repo': 'acme/api', 'issue_number': 7, 'labels': ['bug']},
            'POST',
            '/repos/acme/api/issues/7/labels',
            [{'name': 'bug'}],
        ),
    ],
    ids=lambda value: value if isinstance(value, str) and '/' not in value else None,
)
def test_every_kind_of_request_goes_to_the_proxy_without_authorization(github, tool, args, method, path, answer):
    github.routes[(method, path)] = response(answer)
    with real_node({}) as inst:
        dispatch(inst, tool, args)
    assert [(call.method, call.path) for call in github.calls] == [(method, path)]
    assert all(call.proxied and call.bearer == '' for call in github.calls)


def test_graphql_goes_to_the_proxy_and_only_the_nodes_own_gate_refuses_a_mutation(github):
    """
    The node's GraphQL guard refuses a mutation before anything is sent. The proxy does NOT back it.

    The github type allows POST /graphql whole and reads no body (its description says so), so a mutation that
    got past this guard would be sent with the connection's token. This pins the node's guard only.
    """
    github.routes[('POST', '/graphql')] = response({'data': {'viewer': {'login': 'octocat'}}})
    with real_node({}) as inst:
        result = dispatch(inst, 'graphql', {'query': 'query { viewer { login } }'})
        refused = dispatch(inst, 'graphql', {'query': 'mutation { addStar(input: {}) { clientMutationId } }'})
    assert result['status'] == 200
    assert result['data']['data'] == {'viewer': {'login': 'octocat'}}
    # The mutation is refused by the node before anything is sent
    assert refused['status'] is None and 'mutation' in refused['message'].lower()
    [call] = github.calls
    assert (call.method, call.path, call.proxied, call.bearer) == ('POST', '/graphql', True, '')


# ---------------------------------------------------------------------------
# A ref with a slash: resolved to its SHA, since the proxy refuses an escaped "/"
# ---------------------------------------------------------------------------


def test_a_ref_with_a_slash_is_resolved_to_its_sha_then_read_by_it(github):
    github.routes[('GET', '/repos/acme/app/commits/release/next')] = response({'sha': SHA})
    tree = {'sha': SHA, 'truncated': False, 'tree': [{'path': 'a.txt', 'type': 'blob', 'sha': 'b' * 40}]}
    github.routes[('GET', f'/repos/acme/app/git/trees/{SHA}')] = response(tree)
    with real_node({}) as inst:
        result = dispatch(inst, 'repo_tree', {'repo': 'acme/app', 'ref': 'release/next'})
    assert result['status'] == 200
    assert result['data']['sha'] == SHA
    assert [entry['path'] for entry in result['data']['tree']] == ['a.txt']
    assert [(call.path, call.params) for call in github.calls] == [
        ('/repos/acme/app/commits/release/next', {'per_page': '1'}),
        (f'/repos/acme/app/git/trees/{SHA}', {'recursive': '1'}),
    ]
    # No escaped slash reached the proxy, which would refuse it
    assert all('%2F' not in call.path.upper() for call in github.calls)
    assert all(call.proxied for call in github.calls)


def test_a_ref_without_a_slash_is_read_directly(github):
    github.routes[('GET', '/repos/acme/app/git/trees/main')] = response({'sha': SHA, 'truncated': False, 'tree': []})
    with real_node({}) as inst:
        assert dispatch(inst, 'repo_tree', {'repo': 'acme/app', 'ref': 'main'})['status'] == 200
    assert [call.path for call in github.calls] == ['/repos/acme/app/git/trees/main']


def test_a_slashed_ref_github_does_not_know_is_its_answer(github):
    github.routes[('GET', '/repos/acme/app/commits/release/gone')] = response(
        {'message': 'No commit found for SHA: release/gone'}, 422
    )
    with real_node({}) as inst:
        result = dispatch(inst, 'repo_tree', {'repo': 'acme/app', 'ref': 'release/gone'})
    assert result['status'] == 422
    assert result['message'] == 'No commit found for SHA: release/gone'
    assert len(github.calls) == 1


def test_a_commit_answer_without_a_sha_is_a_shape_failure(github):
    github.routes[('GET', '/repos/acme/app/commits/release/next')] = response({'sha': 'not-a-sha'})
    with real_node({}) as inst:
        result = dispatch(inst, 'repo_tree', {'repo': 'acme/app', 'ref': 'release/next'})
    assert result['message'] == 'GitHub returned an unexpected response body; expected a commit naming its SHA.'
    assert len(github.calls) == 1


def test_dot_segments_in_a_slashed_ref_are_still_refused_before_sending(github):
    with real_node({}) as inst:
        result = dispatch(inst, 'repo_tree', {'repo': 'acme/app', 'ref': 'x/../../../../evil/x'})
    assert result['status'] is None
    assert '"." or ".." segment or an empty one' in result['message']
    assert github.calls == []


@pytest.mark.parametrize('ref', ['feature/100%', '100%'])
def test_a_ref_with_a_percent_is_resolved_through_the_query(github, ref):
    """A "%" in a path is sent as %25, which the proxy refuses, so the ref goes in the commit list's query."""
    github.routes[('GET', '/repos/acme/app/commits')] = response([{'sha': SHA}])
    github.routes[('GET', f'/repos/acme/app/git/trees/{SHA}')] = response({'sha': SHA, 'truncated': False, 'tree': []})
    with real_node({}) as inst:
        result = dispatch(inst, 'repo_tree', {'repo': 'acme/app', 'ref': ref})
    assert result['status'] == 200
    assert result['data']['sha'] == SHA
    assert [(call.path, call.params) for call in github.calls] == [
        ('/repos/acme/app/commits', {'sha': ref, 'per_page': '1'}),
        (f'/repos/acme/app/git/trees/{SHA}', {'recursive': '1'}),
    ]
    assert all('%' not in call.path for call in github.calls)


def test_a_percent_ref_with_no_commit_is_a_shape_failure(github):
    github.routes[('GET', '/repos/acme/app/commits')] = response([])
    with real_node({}) as inst:
        result = dispatch(inst, 'repo_tree', {'repo': 'acme/app', 'ref': 'feature/100%'})
    assert result['message'] == 'GitHub returned an unexpected response body; expected a commit naming its SHA.'
    assert len(github.calls) == 1


def test_an_encoded_slash_in_a_file_path_is_sent_as_a_slash(github):
    """The proxy refuses an escaped "/" in a path; GitHub reads src%2Fmain.py as src/main.py, so it is sent so."""
    github.routes[('GET', '/repos/acme/app/contents/src/main.py')] = response(
        {'path': 'src/main.py', 'name': 'main.py', 'content': '', 'encoding': 'base64'}
    )
    with real_node({}) as inst:
        result = dispatch(inst, 'file_get', {'repo': 'acme/app', 'path': 'src%2Fmain.py'})
    assert result['found'] is True and result['path'] == 'src/main.py'
    assert [call.path for call in github.calls] == ['/repos/acme/app/contents/src/main.py']
    assert all(call.proxied for call in github.calls)


@pytest.mark.parametrize('path', ['x%2F..%2Fevil', 'x%2F%2Fy', 'x%252F..%252Fevil'])
def test_an_encoded_slash_in_a_file_path_still_cannot_hide_a_dot_or_empty_segment(github, path):
    with real_node({}) as inst:
        from tool_github.github_client import UnsafePathError

        with pytest.raises(UnsafePathError, match='"." or ".." segment or an empty one'):
            dispatch(inst, 'file_get', {'repo': 'acme/app', 'path': path})
    assert github.calls == []


def test_only_a_contents_file_path_has_its_encoded_slashes_sent_as_slashes():
    from tool_github.github_client import _connection_path

    assert (
        _connection_path('/repos/acme/app/contents/a%2fb%2Fc.md?ref=x%2Fy')
        == '/repos/acme/app/contents/a/b/c.md?ref=x%2Fy'
    )
    assert _connection_path('/repos/acme/app/git/trees/release%2Fnext') == '/repos/acme/app/git/trees/release%2Fnext'
    assert _connection_path('/repos/acme/app/contents/a%25b') == '/repos/acme/app/contents/a%25b'


# ---------------------------------------------------------------------------
# A refusal by the proxy: named in its words, never a rate limit, never retried
# ---------------------------------------------------------------------------


def _refusing(github, path, method='GET'):
    # A refusal that also looks like GitHub's rate limit, were it read as GitHub's answer
    github.routes[(method, path)] = _refused(headers={'X-RateLimit-Remaining': '0', 'Retry-After': '1'})


def test_a_refused_envelope_read_is_named_and_not_read_as_a_rate_limit(github):
    _refusing(github, '/repos/acme/api/languages')
    with real_node({'rateLimitMaxRetries': 3}) as inst:
        result = dispatch(inst, 'repo_languages', {'repo': 'acme/api'})
    assert result['status'] is None
    assert result['message'] == f'GitHub request refused by the egress proxy: {REFUSAL}'
    assert 'retry_after' not in result
    assert len(github.calls) == 1


def test_a_refused_write_is_named_and_says_nothing_was_applied(github):
    _refusing(github, '/repos/acme/api/issues/7/labels', 'POST')
    with real_node({}) as inst:
        result = dispatch(inst, 'issue_add_labels', {'repo': 'acme/api', 'issue_number': 7, 'labels': ['bug']})
    assert result['message'] == f'GitHub request refused by the egress proxy: {REFUSAL}'
    assert 'may or may not have been applied' not in result['message']
    assert len(github.calls) == 1


def test_a_refused_legacy_tool_raises_the_proxys_sentence_without_retrying(github):
    _refusing(github, '/repos/acme/api/issues/1')
    with real_node({}) as inst:
        with pytest.raises(ValueError) as error:
            dispatch(inst, 'issue_get', {'repo': 'acme/api', 'issue_number': 1})
    assert str(error.value) == f'GitHub request refused by the egress proxy: {REFUSAL}'
    assert type(error.value).__name__ == 'ProxyRefusal'
    assert len(github.calls) == 1


def test_a_refused_graphql_query_is_named_and_not_retried(github):
    _refusing(github, '/graphql', 'POST')
    with real_node({}) as inst:
        result = dispatch(inst, 'graphql', {'query': 'query { viewer { login } }'})
    assert result['message'] == f'GitHub request refused by the egress proxy: {REFUSAL}'
    assert 'retry_after' not in result
    assert len(github.calls) == 1


@pytest.mark.parametrize('kind', ['refused', 'off-proxy'])
def test_the_sessions_own_refusals_are_named_without_where_they_pointed(github, kind):
    """The egress session raises ProxyRefused (its hook) or OffProxyRequest (a redirect off the proxy)."""
    from ai.egress.sdk import OffProxyRequest, ProxyRefused

    if kind == 'refused':
        error = ProxyRefused(REFUSAL)
    else:
        error = OffProxyRequest('A request to https://evil.example:443 was not sent')

    def raising(session, method, url, **kwargs):
        raise error

    with real_node({}) as inst:
        with patch.object(requests.Session, 'request', raising):
            result = dispatch(inst, 'repo_languages', {'repo': 'acme/api'})
            with pytest.raises(ValueError) as raised:
                dispatch(inst, 'issue_get', {'repo': 'acme/api', 'issue_number': 1})
    for text in (result['message'], str(raised.value)):
        assert 'evil.example' not in text
        if kind == 'refused':
            assert text == f'GitHub request refused by the egress proxy: {REFUSAL}'
        else:
            assert text.startswith('GitHub request not sent: it was redirected away from the egress proxy')
    assert raised.value.__cause__ is None and raised.value.__context__ is None


#: The proxy's answer when GitHub broke off a request that had begun to go out: GitHub may have applied it.
_BROKEN_OFF = 'GitHub broke off the request: the connection was reset'


@pytest.mark.parametrize('code', ['upstream_broken', 'upstream_slow'])
def test_a_write_github_broke_off_after_sending_says_it_may_have_been_applied(github, code):
    """Never reported as refused (which says nothing was applied): the uncertain-outcome text, not retried."""
    broken = response({'error': code, 'message': _BROKEN_OFF}, 502, headers={'x-rr-proxy': 'refused'})
    github.routes[('POST', '/repos/acme/api/issues/7/labels')] = broken
    with real_node({}) as inst:
        written = dispatch(inst, 'issue_add_labels', {'repo': 'acme/api', 'issue_number': 7, 'labels': ['bug']})
    assert 'may or may not have been applied' in written['message']
    assert 'refused by the egress proxy' not in written['message']
    assert len(github.calls) == 1


def test_the_sessions_broken_off_answer_is_an_unknown_outcome_too():
    """The egress session raises ProxyRefused with the proxy's code: a code for a request already sent is no refusal."""
    from ai.egress.sdk import ProxyRefused

    from tool_github.github_client import ProxyRefusal, ProxyUnknownOutcome

    error = ProxyRefused(_BROKEN_OFF)
    error.code = 'upstream_broken'

    def raising(session, method, url, **kwargs):
        raise error

    with real_node({}) as inst:
        with patch.object(requests.Session, 'request', raising):
            result = dispatch(inst, 'issue_add_labels', {'repo': 'acme/api', 'issue_number': 7, 'labels': ['bug']})
    assert 'may or may not have been applied' in result['message']
    assert issubclass(ProxyUnknownOutcome, ValueError) and not issubclass(ProxyUnknownOutcome, ProxyRefusal)


def test_a_401_on_the_connection_is_returned_not_retried(github):
    github.routes[('GET', '/repos/acme/api/languages')] = response({'message': 'Bad credentials'}, 401)
    with real_node({}) as inst:
        result = dispatch(inst, 'repo_languages', {'repo': 'acme/api'})
    assert result['status'] == 401
    assert len(github.calls) == 1


# ---------------------------------------------------------------------------
# A renamed repository: GitHub's redirect comes back through the proxy
# ---------------------------------------------------------------------------


class _StandInProxy:
    """A local HTTP server standing in for the egress proxy: GitHub's answers as the relay hands them on.

    ``GET /h/github/repos/acme/old/labels`` is answered with the redirect GitHub sends for a
    renamed repository, its ``Location`` rewritten onto the proxy as the relay rewrites one
    on the connection's own origin; ``/h/github/repositories/42/labels`` answers the list.
    ``elsewhere`` answers a redirect to another origin instead.
    """

    def __init__(self) -> None:
        self.seen: list[tuple[str, str, dict]] = []

    @contextmanager
    def running(self):
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                proxy.seen.append(('GET', self.path, dict(self.headers)))
                base = f'http://127.0.0.1:{self.server.server_address[1]}/h/github'
                if self.path.startswith('/h/github/repos/acme/old/labels'):
                    self._answer(301, b'', {'Location': f'{base}/repositories/42/labels'})
                elif self.path.startswith('/h/github/repos/acme/moved/labels'):
                    self._answer(301, b'', {'Location': 'https://elsewhere.example/repositories/42/labels'})
                elif self.path.startswith('/h/github/repositories/42/labels'):
                    self._answer(200, json.dumps([{'name': 'bug'}]).encode(), RATE_HEADERS)
                else:
                    self._answer(404, b'{"message": "Not Found"}', {})

            def _answer(self, status, body, headers) -> None:
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_address[1]}/h/github'
        finally:
            server.shutdown()
            server.server_close()


@contextmanager
def _node_at(url: str):
    """A PAT node with no map whose connection is at ``url``, on the real egress session."""
    from test._egress import egress_credential

    with scoped_stubs({}):
        from tool_github.IGlobal import IGlobal
        from tool_github.IInstance import IInstance

        glb = IGlobal()
        glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode='open'))
        glb.glb = SimpleNamespace(logicalType='tool_github', connConfig=conn_config())
        server = SimpleNamespace(credential=lambda: egress_credential(url))
        with patch.object(IGlobal, 'server', server, create=True):
            glb.beginGlobal()
        inst = IInstance()
        inst.IGlobal = glb
        try:
            yield inst
        finally:
            glb.endGlobal()


def test_a_renamed_repositorys_redirect_is_followed_through_the_proxy():
    from test._egress import ENGINE_TOKEN, LABEL

    proxy = _StandInProxy()
    with proxy.running() as url, _node_at(url) as inst:
        result = dispatch(inst, 'label_list', {'repo': 'acme/old'})
    assert result['status'] == 200
    assert [label['name'] for label in result['data']] == ['bug']
    assert [path.split('?')[0] for _method, path, _headers in proxy.seen] == [
        '/h/github/repos/acme/old/labels',
        '/h/github/repositories/42/labels',
    ]
    for _method, _path, headers in proxy.seen:
        sent = {name.lower(): value for name, value in headers.items()}
        assert 'authorization' not in sent
        # The connection's label and the engine's token ride on every hop to the proxy, each with its value
        assert sent.get('x-rr-credential') == LABEL
        assert sent.get('x-rr-engine') == ENGINE_TOKEN


def test_a_redirect_off_the_proxy_is_not_followed():
    proxy = _StandInProxy()
    with proxy.running() as url, _node_at(url) as inst:
        result = dispatch(inst, 'label_list', {'repo': 'acme/moved'})
    assert result['status'] is None
    assert result['message'].startswith('GitHub request not sent: it was redirected away from the egress proxy')
    assert 'elsewhere.example' not in result['message']
    assert len(proxy.seen) == 1


def test_the_relay_rewrites_githubs_redirect_onto_the_proxy():
    """What the stand-in assumes: the relay points a Location on api.github.com back at the proxy."""
    pytest.importorskip('fastapi', reason='the relay runs in the server')
    from ai.egress.http_relay import _rewrite_location

    proxy_base = 'https://proxy.example'
    github = 'https://api.github.com'
    absolute = _rewrite_location(f'{github}/repositories/42/labels', github, 'github', proxy_base)
    assert absolute == 'https://proxy.example/h/github/repositories/42/labels'
    # A path on GitHub's root is a path under the type's prefix on the proxy
    relative = _rewrite_location('/repositories/42/labels', 'https://api.github.com', 'github', proxy_base)
    assert relative == '/h/github/repositories/42/labels'
    # Another origin is left as it is: the session then refuses to follow it
    other = 'https://elsewhere.example/repositories/42/labels'
    assert _rewrite_location(other, 'https://api.github.com', 'github', proxy_base) == other


def test_a_pat_node_given_no_connection_says_its_map_was_saved_empty():
    """
    An older engine saved ``"credentialMap": []`` encrypted: the server read the map as set (no connection), the
    node decrypts it empty (connection mode). The refusal says what to do, not the bare gateway words.
    """
    from rocketlib.gateway import NoConnectionError

    def refused():
        raise NoConnectionError('this node has no connection: its service declares none')

    with scoped_stubs({'credentialMap': []}):
        from tool_github.IGlobal import IGlobal

        glb = IGlobal()
        glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode='open'))
        glb.glb = SimpleNamespace(logicalType='tool_github', connConfig=conn_config())
        with patch.object(IGlobal, 'server', SimpleNamespace(credential=refused), create=True):
            with pytest.raises(NoConnectionError) as raised:
                glb.beginGlobal()
    # The node sees only the resolved value, so one sentence names the remedy for an empty variable and for
    # a map an older engine saved empty
    assert str(raised.value) == (
        'tool_github: credentialMap is empty, so this pipe was given no connection. If credentialMap names a '
        'variable that is empty, remove the reference and save the pipe, or give the variable a non-empty map; '
        'if an older version saved the map empty, save the pipe again. With no map, the node needs a GitHub '
        'connection (Settings > Agent Connections)'
    )
