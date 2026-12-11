# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_git on a Git connection: the user name and token the server holds, given only to the connection's origin.

``authType`` "connection" asks the server for the node's ``git`` connection when the control starts, keeps its user
name, token and origin on the IGlobal, and gives the credentials to libgit2 only in its own credential call, for a
URL on the connection's scheme (http or https), server and port and under its path. Every other ``authType``, and
every stored configuration from before, asks for no connection and runs as before.

The node's modules are the ones test_tools loads against its stand-ins (pygit2 stubbed); the origin check is the
real ``ai.common.utils.connection_origin``, loaded from its file.
"""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest

from .test_tools import _Cfg, _pygit2_stub, _tool_git

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_git'
_ORIGIN_SOURCE = (
    Path(__file__).resolve().parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'connection_origin.py'
)
_origin_module = runpy.run_path(str(_ORIGIN_SOURCE))
ConnectionOrigin = _origin_module['ConnectionOrigin']

git_repo = _tool_git.git_repo
IGlobal = _tool_git.IGlobal.IGlobal

#: The Git connection the server hands the node: a token for acme's repositories on GitHub
CONNECTION = {
    'connectionUrl': 'https://github.com/acme',
    'connectionUsername': 'bot',
    'connectionToken': 'conn-git-token-9',
}

_USERPASS = git_repo._GIT_CREDENTIAL_USERPASS_PLAINTEXT


@pytest.fixture(autouse=True)
def _real_origin(monkeypatch):
    """The node's deferred ``from ai.common.utils import ConnectionOrigin`` finds the real check."""
    utils = ModuleType('ai.common.utils')
    utils.ConnectionOrigin = ConnectionOrigin
    utils.ConnectionOriginError = _origin_module['ConnectionOriginError']
    monkeypatch.setitem(sys.modules, 'ai', sys.modules.get('ai') or ModuleType('ai'))
    monkeypatch.setitem(sys.modules, 'ai.common', sys.modules.get('ai.common') or ModuleType('ai.common'))
    monkeypatch.setitem(sys.modules, 'ai.common.utils', utils)


def _services() -> dict:
    lines = [
        line
        for line in (NODE / 'services.json').read_text(encoding='utf-8').splitlines()
        if not line.strip().startswith('//')
    ]
    return json.loads('\n'.join(lines))


def _server(fields=None, *, refusal=None):
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    return SimpleNamespace(credentials=credentials, asked=asked)


def _global(server, **config):
    glb = type('_Global', (IGlobal,), {'config': None, 'server': server})()
    glb.config = _Cfg({'repoPath': '', 'authType': 'none', **config})
    glb.beginGlobal()
    return glb


def _guarded(callbacks):
    """The callbacks as pygit2 hands them a call: its fetch options set, so redirects are refused."""
    callbacks.fetch_options = SimpleNamespace()
    return callbacks


# ==== The service file ==============================================================


def test_the_service_declares_a_git_connection_for_the_connection_mode_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'git' and block['label'] and block['description']
    assert block['when'] == {'authType': ['connection']}
    definitions = services['propertyDefinitions']
    assert definitions['git.connectionToken']['secret'] is True
    assert definitions['git.connectionUrl']['required'] is True
    [selector] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'authType']
    assert selector['default'] == 'none'
    assert selector['enum']['token']['properties'] == ['git.username', 'git.token']
    assert selector['enum']['ssh']['properties'] == ['git.sshKey', 'git.sshPassphrase']
    assert 'properties' not in selector['enum']['connection']


# ==== Every stored configuration runs as before ======================================


@pytest.mark.parametrize(
    'config',
    [
        {'authType': 'none'},
        {'authType': 'token', 'repoPath': 'https://github.com/acme/tools.git', 'username': 'alice', 'token': 't0k'},
        {'authType': 'ssh', 'repoPath': 'git@github.com:acme/tools.git', 'sshKey': 'KEY', 'sshPassphrase': ''},
    ],
)
def test_an_untouched_stored_configuration_asks_for_no_connection_and_holds_what_it_held(config):
    server = _server(refusal=AssertionError('no connection may be asked for'))
    glb = _global(server, **config)
    assert server.asked == []
    assert glb.origin is None and 'origin' not in glb.__dict__
    assert glb.token == config.get('token', '') and glb.username == config.get('username', '')
    assert glb.new_repo()._origin is None


# ==== The connection mode ============================================================


def test_the_connection_is_asked_for_once_and_held_on_the_global_until_it_ends():
    server = _server()
    glb = _global(server, authType='connection', repoPath='https://github.com/acme/tools.git')
    assert server.asked == ['git']
    assert (glb.username, glb.token) == ('bot', 'conn-git-token-9')
    assert glb.origin.url == 'https://github.com/acme'
    assert IGlobal.origin is None
    repo = glb.new_repo()
    assert repo._auth_type == 'connection' and repo._origin is glb.origin
    glb.endGlobal()
    assert glb.origin is None and glb.token == '' and glb.username == ''


def test_a_local_repository_runs_on_the_connection_in_place():
    glb = _global(_server(), authType='connection', repoPath='')
    assert glb.origin.url == 'https://github.com/acme' and not glb.is_remote


@pytest.mark.parametrize(
    'repo_path, why',
    [
        ('https://github.com/other-org/tools.git', "connection's path"),
        ('https://gitlab.com/acme/tools.git', "connection's server"),
        ('http://github.com/acme/tools.git', "connection's server"),
        ('git@github.com:acme/tools.git', 'http or https'),
        ('ssh://git@github.com/acme/tools.git', 'http or https'),
    ],
)
def test_a_configured_repository_off_the_connections_origin_fails_the_start(repo_path, why):
    with pytest.raises(ValueError, match=why) as refused:
        _global(_server(), authType='connection', repoPath=repo_path)
    assert 'conn-git-token-9' not in str(refused.value)


def test_no_connection_is_refused_naming_what_to_do():
    with pytest.raises(ValueError, match='Agent Connections') as refused:
        _global(_server(refusal=RuntimeError('this node has no connection of type git')), authType='connection')
    assert 'no connection of type git' in str(refused.value)


@pytest.mark.parametrize(
    'fields, why',
    [
        ({**CONNECTION, 'connectionToken': ''}, 'token is empty'),
        ({**CONNECTION, 'connectionUrl': 'ssh://github.com/acme'}, 'http or https'),
        ({**CONNECTION, 'connectionUrl': ''}, 'not a URL'),
    ],
)
def test_an_unusable_connection_fails_the_start_without_quoting_its_token(fields, why):
    with pytest.raises(ValueError, match=why) as refused:
        _global(_server(fields), authType='connection')
    assert 'conn-git-token-9' not in str(refused.value)


# ==== libgit2's credential call: the token only for the connection's origin ==========


def test_a_url_on_the_connections_origin_gets_its_user_name_and_token():
    callbacks = _guarded(
        git_repo._ConnectionCallbacks('bot', 'conn-git-token-9', ConnectionOrigin.of(CONNECTION['connectionUrl']))
    )
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        callbacks.credentials('https://github.com/acme/tools.git/info/refs?service=git-upload-pack', None, _USERPASS)
    user_pass.assert_called_once_with('bot', 'conn-git-token-9')


@pytest.mark.parametrize(
    'url, why',
    [
        ('https://github.com/other-org/tools.git/info/refs', "connection's path"),
        ('https://github.com/acme-evil/tools.git/info/refs', "connection's path"),
        ('https://gitlab.com/acme/tools.git/info/refs', "connection's server"),
        ('https://github.com.evil.test/acme/tools.git', "connection's server"),
        ('https://github.com:8443/acme/tools.git', "connection's server"),
        ('http://github.com/acme/tools.git', "connection's server"),
        ('ssh://git@github.com/acme/tools.git', 'http or https'),
    ],
)
def test_a_url_off_the_connections_origin_gets_no_credential(url, why):
    callbacks = _guarded(
        git_repo._ConnectionCallbacks('bot', 'conn-git-token-9', ConnectionOrigin.of(CONNECTION['connectionUrl']))
    )
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        with pytest.raises(git_repo.GitError, match=why) as refused:
            callbacks.credentials(url, None, _USERPASS)
    user_pass.assert_not_called()
    assert 'conn-git-token-9' not in str(refused.value)

    # The red half: the token mode's own host check, which compares scheme, host and port only, gives the token to
    # another organisation's repository on the same server
    if url.startswith('https://github.com/'):
        hosts = frozenset({git_repo._endpoint('https://github.com/acme/tools.git')})
        token_mode = _guarded(git_repo._TokenCallbacks('bot', 'conn-git-token-9', hosts))
        with patch.object(_pygit2_stub, 'UserPass') as user_pass:
            token_mode.credentials(url, None, _USERPASS)
        user_pass.assert_called_once_with('bot', 'conn-git-token-9')


def test_an_http_connections_token_goes_only_to_its_http_origin():
    http_connection = {**CONNECTION, 'connectionUrl': 'http://git.internal.example:8080/acme'}
    glb = _global(
        _server(http_connection), authType='connection', repoPath='http://git.internal.example:8080/acme/tools.git'
    )
    assert glb.origin.url == 'http://git.internal.example:8080/acme'
    callbacks = _guarded(git_repo._ConnectionCallbacks('bot', 'conn-git-token-9', glb.origin))
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        callbacks.credentials('http://git.internal.example:8080/acme/tools.git/info/refs', None, _USERPASS)
    user_pass.assert_called_once_with('bot', 'conn-git-token-9')
    # The same host and port over https, and http on its own port 80, are other origins: no credential
    for url in (
        'https://git.internal.example:8080/acme/tools.git/info/refs',
        'http://git.internal.example/acme/tools.git/info/refs',
    ):
        with patch.object(_pygit2_stub, 'UserPass') as user_pass:
            with pytest.raises(git_repo.GitError, match="connection's server"):
                callbacks.credentials(url, None, _USERPASS)
        user_pass.assert_not_called()
    # A configured repository on the same host over https fails the start
    with pytest.raises(ValueError, match="connection's server"):
        _global(
            _server(http_connection), authType='connection', repoPath='https://git.internal.example:8080/acme/tools.git'
        )


def test_a_login_in_the_connections_url_or_the_repository_url_is_accepted_and_never_shown():
    with_login = {**CONNECTION, 'connectionUrl': 'https://svc:hunter2-login@github.com/acme'}
    glb = _global(
        _server(with_login), authType='connection', repoPath='https://alice:hunter2-repo@github.com/acme/t.git'
    )
    assert glb.origin.url == 'https://github.com/acme'
    # A refusal names the origin, never a login
    with pytest.raises(ValueError, match="connection's path") as refused:
        _global(
            _server(with_login), authType='connection', repoPath='https://alice:hunter2-repo@github.com/other/t.git'
        )
    assert 'https://github.com/acme' in str(refused.value)
    assert 'hunter2' not in str(refused.value) and 'svc' not in str(refused.value) and 'alice' not in str(refused.value)


def test_a_call_whose_redirects_are_not_turned_off_gets_no_credential():
    callbacks = git_repo._ConnectionCallbacks(
        'bot', 'conn-git-token-9', ConnectionOrigin.of(CONNECTION['connectionUrl'])
    )
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        with pytest.raises(git_repo.GitError):
            callbacks.credentials('https://github.com/acme/tools.git', None, _USERPASS)
    user_pass.assert_not_called()


def test_the_wrapper_picks_the_connection_callbacks_and_refuses_a_connection_with_no_origin():
    origin = ConnectionOrigin.of(CONNECTION['connectionUrl'])
    repo = git_repo.GitRepo(repo_path='', auth_type='connection', username='bot', token='t', origin=origin)
    with repo._callbacks() as callbacks:
        assert isinstance(callbacks, git_repo._ConnectionCallbacks)
    bare = git_repo.GitRepo(repo_path='', auth_type='connection', username='bot', token='t')
    with pytest.raises(git_repo.GitError, match='no server'):
        with bare._callbacks():
            pass


def test_a_remote_whose_authority_holds_a_backslash_is_sent_no_probe_and_no_token(monkeypatch):
    """Failing first: urlsplit read the host after the @, the probe's client the one before the backslash.

    A local repository's origin remote ``https://evil.example\\@github.com/acme/repo`` passed the origin check,
    and the redirect probe sent the connection's user name and token to evil.example. Refused before anything is
    sent.
    """
    sent, repo = _probing_repo(monkeypatch)

    with pytest.raises(git_repo.GitError):
        repo._check_redirects('https://evil.example\\@github.com/acme/repo', 'git-upload-pack')
    assert sent == []


def test_a_remote_whose_authority_holds_a_second_at_is_sent_no_probe_and_no_token(monkeypatch):
    """The probe's own check: ``https://evil@x@github.com/acme/repo`` passes the origin check (its host is read after
    the last @), and only the plain-authority rule the probe runs first (_url_refused) keeps the connection's token
    from being sent with an authority the clients may read apart.
    """
    sent, repo = _probing_repo(monkeypatch)

    with pytest.raises(git_repo.GitError):
        repo._check_redirects('https://evil@x@github.com/acme/repo', 'git-upload-pack')
    assert sent == []


def _probing_repo(monkeypatch):
    """A connection-mode repository whose redirect probe records each request it would send, and sends none."""
    sent = []

    class _Answer:
        status_code, headers = 200, {}

        def close(self):
            pass

    class _Session:
        def get(self, url, **kwargs):
            sent.append((url, kwargs.get('auth')))
            return _Answer()

        def close(self):
            pass

    no_env_http = ModuleType('ai.common.utils.no_env_http')
    no_env_http.no_cookie_session = _Session
    outbound = ModuleType('ai.common.utils.outbound')
    outbound.outbound_session = lambda session: session
    monkeypatch.setitem(sys.modules, 'ai.common.utils.no_env_http', no_env_http)
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    origin = ConnectionOrigin.of(CONNECTION['connectionUrl'])
    repo = git_repo.GitRepo(
        repo_path='', auth_type='connection', username='bot', token='conn-git-token-9', origin=origin
    )
    return sent, repo
