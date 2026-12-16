# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""tool_github against a GitHub other than github.com: GitHub Enterprise Server, or a test server.

A loopback server stands in for a GitHub Enterprise Server: REST under ``/api/v3``, GraphQL at
``/api/graphql``. Each test configures the node with that server's API URL -- on the GitHub
connection, or on the node for a GitHub App or a credential map -- and reads where every request went.
"""

from __future__ import annotations

import datetime
import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
from rocketlib.testing.credentials import StandInServer

from ._fake_github import app_config, dispatch
from ._stubs import conn_config, scoped_stubs


class _Ghes(BaseHTTPRequestHandler):
    """A GitHub Enterprise Server's API: REST under /api/v3, GraphQL at /api/graphql."""

    seen: list = []

    def log_message(self, *args):
        """Keep the server's own logging out of the test output."""

    def _answer(self, status: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        type(self).seen.append((self.command, self.path, self.headers.get('Authorization')))
        if self.path == '/api/v3/repos/acme/app':
            return self._answer(200, {'full_name': 'acme/app', 'id': 7})
        if self.path.startswith('/api/v3/search/issues'):
            port = self.server.server_address[1]
            item = {'number': 1, 'title': 'bug', 'repository_url': f'http://127.0.0.1:{port}/api/v3/repos/acme/app'}
            return self._answer(200, {'items': [item]})
        if self.path.startswith('/api/v3/repos/acme/app/languages'):
            return self._answer(200, {'Python': 100})
        if self.path == '/api/v3/repos/acme/app/installation':
            return self._answer(200, {'id': 42})
        if self.path.startswith('/api/v3/repos/acme/app/issues/1'):
            return self._answer(200, {'number': 1, 'title': 'bug', 'state': 'open', 'user': {'login': 'x'}})
        return self._answer(404, {'message': f'Not Found: {self.path}'})

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        self.rfile.read(length)
        type(self).seen.append((self.command, self.path, self.headers.get('Authorization')))
        if self.path == '/api/v3/app/installations/42/access_tokens':
            expires = datetime.datetime.fromtimestamp(time.time() + 3600, datetime.timezone.utc)
            return self._answer(201, {'token': 'ghs_ghes_token', 'expires_at': expires.strftime('%Y-%m-%dT%H:%M:%SZ')})
        if self.path == '/api/graphql':
            return self._answer(200, {'data': {'viewer': {'login': 'x'}}})
        return self._answer(404, {'message': f'Not Found: {self.path}'})


@contextmanager
def ghes_server():
    """Serve the fake on 127.0.0.1; yield its REST API URL and the record of every request."""
    _Ghes.seen = []
    server = ThreadingHTTPServer(('127.0.0.1', 0), _Ghes)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}/api/v3', _Ghes.seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    """Refuse any request that would leave the machine: a token sent to api.github.com fails the test, offline."""
    real = requests.Session.request

    def request(self, method, url, **kwargs):
        assert url.startswith('http://127.0.0.1:'), f'a request left the fake GitHub: {method} {url}'
        return real(self, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, 'request', request)


@contextmanager
def node(cfg: dict, connection: dict | None = None):
    """The node's real IGlobal and IInstance; ``connection`` is the GitHub connection's fields, when it runs on one."""
    with scoped_stubs(cfg):
        from tool_github.IGlobal import IGlobal
        from tool_github.IInstance import IInstance

        glb = IGlobal()
        glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode='open'))
        glb.glb = SimpleNamespace(logicalType='tool_github', connConfig=conn_config())
        server = StandInServer({'github': connection}) if connection is not None else SimpleNamespace()
        with patch.object(IGlobal, 'server', server, create=True):
            glb.beginGlobal()
            inst = IInstance()
            inst.IGlobal = glb
            try:
                yield inst
            finally:
                glb.endGlobal()


def test_a_connection_with_an_api_url_sends_every_request_and_its_token_there():
    """REST (both client paths) and GraphQL go to the connection's server, with the connection's token."""
    with ghes_server() as (api_url, seen):
        with node({'authType': 'pat'}, {'pat': 'ghp_ghes', 'apiUrl': api_url}) as inst:
            assert dispatch(inst, 'repo_get', {'repo': 'acme/app'})['full_name'] == 'acme/app'
            assert dispatch(inst, 'repo_languages', {'repo': 'acme/app'})['status'] == 200
            assert dispatch(inst, 'issue_get', {'repo': 'acme/app', 'issue_number': 1})['title'] == 'bug'
            assert dispatch(inst, 'graphql', {'repo': 'acme/app', 'query': '{ viewer { login } }'})['status'] == 200
            found = dispatch(inst, 'search_issues', {'query': 'bug'})
            assert [issue['repository'] for issue in found] == ['acme/app']
    assert [(method, path.split('?')[0]) for method, path, _ in seen] == [
        ('GET', '/api/v3/repos/acme/app'),
        ('GET', '/api/v3/repos/acme/app/languages'),
        ('GET', '/api/v3/repos/acme/app/issues/1'),
        ('POST', '/api/graphql'),
        ('GET', '/api/v3/search/issues'),
    ]
    assert {auth for _, _, auth in seen} == {'Bearer ghp_ghes'}


def test_a_github_app_with_an_api_url_finds_its_installation_and_mints_there(rsa_private_key_pem):
    """The App's installation lookup and token mint go to the node's API URL, and so does the call."""
    with ghes_server() as (api_url, seen):
        with node(app_config(rsa_private_key_pem, apiUrl=api_url)) as inst:
            assert dispatch(inst, 'repo_get', {'repo': 'acme/app'})['full_name'] == 'acme/app'
    assert [(method, path) for method, path, _ in seen] == [
        ('GET', '/api/v3/repos/acme/app/installation'),
        ('POST', '/api/v3/app/installations/42/access_tokens'),
        ('GET', '/api/v3/repos/acme/app'),
    ]
    assert seen[-1][2] == 'Bearer ghs_ghes_token'


def test_a_credential_map_app_row_finds_its_installation_and_mints_at_the_node_api_url(rsa_private_key_pem):
    """A map's App row looks up its installation and mints at the node's API URL, and the call goes there too."""
    row = {'appId': '111', 'privateKey': rsa_private_key_pem}
    with ghes_server() as (api_url, seen):
        with node({'authType': 'pat', 'apiUrl': api_url, 'credentialMap': {'acme/app': row}}) as inst:
            assert dispatch(inst, 'repo_get', {'repo': 'acme/app'})['full_name'] == 'acme/app'
    assert [(method, path) for method, path, _ in seen] == [
        ('GET', '/api/v3/repos/acme/app/installation'),
        ('POST', '/api/v3/app/installations/42/access_tokens'),
        ('GET', '/api/v3/repos/acme/app'),
    ]
    assert seen[-1][2] == 'Bearer ghs_ghes_token'


def test_a_request_before_the_start_names_an_api_url_is_refused_not_sent_to_github_com(rsa_private_key_pem):
    """A map's App row is built before the start names its API: used then, it raises and sends nothing."""
    with scoped_stubs():
        from tool_github import node_config

        credential_map = node_config.read_credential_map(
            {'acme/app': {'appId': '111', 'privateKey': rsa_private_key_pem}}
        )
        with pytest.raises(RuntimeError, match='names no GitHub API URL'):
            credential_map.match('acme/app').token('acme/app')


def test_a_node_api_url_beside_a_connection_that_names_another_is_refused_at_start():
    """The connection alone decides where its token goes: a node API URL naming another API fails the start."""
    with pytest.raises(ValueError, match="its API URL is the connection's"):
        with node({'authType': 'pat', 'apiUrl': 'https://ghe.example.com/api/v3'}, {'pat': 'ghp_x'}):
            pass


@pytest.mark.parametrize(
    'bad', ['ftp://ghe.example.com/api/v3', 'https://ghe.example.com/api/v3?x=1', 'ghe.example.com']
)
def test_an_api_url_that_names_no_http_api_fails_the_start_without_quoting_it(bad, rsa_private_key_pem):
    """A malformed API URL is refused before any credential is used; the message names the setting."""
    with pytest.raises(ValueError, match='tool_github: apiUrl is not a usable API URL') as refused:
        with node(app_config(rsa_private_key_pem, apiUrl=bad)):
            pass
    assert bad not in str(refused.value)
