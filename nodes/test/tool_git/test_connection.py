# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_git on its Git connection: the token for HTTP(S) remotes on its origin, the SSH key for SSH remotes on its host.

``authType`` "connection" asks the server for the node's ``git`` connection when the control starts, keeps its user
name, token, SSH key and passphrase and its origin on the IGlobal, and gives a credential to libgit2 only in its own
credential call: the user name and token for a URL on the connection's scheme (http or https), server and port and
under its path; the SSH key for an SSH URL on the connection's SSH host (its URL's host unless it names another) and
under its path. A clone or fetch from another server runs with no credential; a push there is refused. ``authType``
"none" holds no credential and asks for no connection; any other value is refused at start.

The node's modules are the ones test_tools loads against its stand-ins (pygit2 stubbed); the origin check is the
real ``ai.common.utils.connection_origin``, loaded from its file.
"""

from __future__ import annotations

import json
import os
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
_login_module = runpy.run_path(str(_ORIGIN_SOURCE.with_name('address_login.py')))

git_repo = _tool_git.git_repo
IGlobal = _tool_git.IGlobal.IGlobal

_KEY = '-----BEGIN OPENSSH PRIVATE KEY-----\nconn-key-material\n-----END OPENSSH PRIVATE KEY-----'

#: The Git connection the server hands the node: a token and an SSH key for acme's repositories on GitHub
CONNECTION = {
    'connectionUrl': 'https://github.com/acme',
    'connectionUsername': 'bot',
    'connectionToken': 'conn-git-token-9',
    'connectionSshKey': _KEY,
    'connectionSshPassphrase': ' pass phrase ',
}

_USERPASS = git_repo._GIT_CREDENTIAL_USERPASS_PLAINTEXT

#: The credential types offered to the callbacks: both, so the URL alone decides what they give
_ANY_CREDENTIAL = git_repo._GIT_CREDENTIAL_USERPASS_PLAINTEXT | git_repo._GIT_CREDENTIAL_SSH_KEY


@pytest.fixture(autouse=True)
def _real_origin(monkeypatch):
    """The node's deferred ``from ai.common.utils import ...`` finds the real origin check and login refusal."""
    utils = ModuleType('ai.common.utils')
    utils.ConnectionOrigin = ConnectionOrigin
    utils.ConnectionOriginError = _origin_module['ConnectionOriginError']
    utils.refuse_login = _login_module['refuse_login']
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


def _start(server, **config):
    """The started IGlobal, or the error its start raised."""
    try:
        return _global(server, **config)
    except ValueError as exc:
        return exc


def _guarded(callbacks):
    """The callbacks as pygit2 hands them a call: its fetch options set, so redirects are refused."""
    callbacks.fetch_options = SimpleNamespace()
    return callbacks


def _ask(fields, url, allowed=_ANY_CREDENTIAL):
    """
    What the wrapper's callbacks for a connection holding ``fields`` give libgit2 for ``url``.

    Returns:
        ``(given, user_pass, keypair, key_files)``: the credential (or the GitError the callbacks raised), the
        stand-in UserPass and Keypair, and the key file each Keypair named.
    """
    origin = ConnectionOrigin.of(fields['connectionUrl'])
    repo = git_repo.GitRepo(
        repo_path='',
        auth_type='connection',
        username=fields.get('connectionUsername', ''),
        token=fields.get('connectionToken', ''),
        ssh_key=fields.get('connectionSshKey', ''),
        ssh_passphrase=fields.get('connectionSshPassphrase', ''),
        origin=origin,
    )
    with (
        patch.object(_pygit2_stub, 'UserPass') as user_pass,
        patch.object(_pygit2_stub, 'Keypair') as keypair,
        repo._callbacks() as callbacks,
    ):
        _guarded(callbacks)
        try:
            given = callbacks.credentials(url, None, allowed)
        except git_repo.GitError as exc:
            given = exc
        key_files = [call.kwargs.get('privkey') for call in keypair.call_args_list]
    return given, user_pass, keypair, key_files


# ==== The service file ==============================================================


def test_the_service_offers_no_authentication_or_a_git_connection_and_no_credential_of_its_own():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'git' and block['label'] == 'Git server' and block['description']
    assert block['when'] == {'authType': ['connection']}
    assert block['properties'] == [
        'git.connectionUrl',
        'git.connectionUsername',
        'git.connectionToken',
        'git.connectionSshKey',
        'git.connectionSshPassphrase',
        'git.connectionSshHost',
    ]
    definitions = services['propertyDefinitions']
    assert definitions['git.connectionUrl']['required'] is True
    # The SSH host: plain and optional (the URL's host when empty)
    ssh_host = definitions['git.connectionSshHost']
    assert ssh_host['type'] == 'string' and not ssh_host.get('secret') and not ssh_host.get('required')
    # A token, an SSH key, or both: neither is required on its own
    for secret in ('connectionToken', 'connectionSshKey', 'connectionSshPassphrase'):
        assert definitions[f'git.{secret}']['secret'] is True and not definitions[f'git.{secret}'].get('required')
    [selector] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'authType']
    assert selector['default'] == 'none'
    assert list(selector['enum']) == ['none', 'connection']
    assert 'properties' not in selector['enum']['connection']
    removed = ('username', 'token', 'sshKey', 'sshPassphrase')
    assert [name for name in removed if f'git.{name}' in definitions] == []
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []


# ==== No authentication ==============================================================


def test_no_authentication_asks_for_no_connection_and_holds_no_credential():
    server = _server(refusal=AssertionError('no connection may be asked for'))
    glb = _global(server, authType='none')
    assert server.asked == []
    assert glb.origin is None and 'origin' not in glb.__dict__
    assert (glb.username, glb.token, glb.ssh_key, glb.ssh_passphrase) == ('', '', '', '')
    assert glb.new_repo()._origin is None


@pytest.mark.parametrize(
    'config',
    [
        {'authType': 'token', 'repoPath': 'https://github.com/acme/tools.git', 'username': 'alice', 'token': 't0k'},
        {'authType': 'ssh', 'repoPath': 'git@github.com:acme/tools.git', 'sshKey': 'KEY', 'sshPassphrase': 'pw'},
        {'authType': 'Connection-ish', 'repoPath': ''},
    ],
    ids=['token', 'ssh', 'unknown'],
)
def test_an_auth_type_the_node_does_not_offer_is_refused_at_start(config):
    """Red on the code that took any authType but connection as none, and ran unauthenticated."""
    server = _server(refusal=AssertionError('no connection may be asked for'))
    with pytest.raises(ValueError, match='authType must be none or connection') as refused:
        _global(server, **config)
    assert server.asked == []
    assert 't0k' not in str(refused.value) and 'KEY' not in str(refused.value)


# ==== The connection =================================================================


def test_the_connection_is_asked_for_once_and_held_on_the_global_until_it_ends():
    server = _server()
    glb = _global(server, authType='connection', repoPath='https://github.com/acme/tools.git')
    assert server.asked == ['git']
    assert (glb.username, glb.token) == ('bot', 'conn-git-token-9')
    assert (glb.ssh_key, glb.ssh_passphrase) == (_KEY, ' pass phrase ')
    assert glb.origin.url == 'https://github.com/acme'
    assert IGlobal.origin is None
    repo = glb.new_repo()
    assert repo._auth_type == 'connection' and repo._origin is glb.origin
    glb.endGlobal()
    assert glb.origin is None and (glb.username, glb.token, glb.ssh_key, glb.ssh_passphrase) == ('', '', '', '')


def test_a_local_repository_runs_on_the_connection_in_place():
    glb = _global(_server(), authType='connection', repoPath='')
    assert glb.origin.url == 'https://github.com/acme' and not glb.is_remote


@pytest.mark.parametrize(
    'repo_path', ['git@github.com:acme/tools.git', 'ssh://git@github.com/acme/tools.git'], ids=['short', 'ssh-url']
)
def test_a_configured_ssh_repository_on_the_connections_host_starts(repo_path):
    """Red on the code whose connection held a token only and refused every SSH repository URL."""
    assert isinstance(_start(_server(), authType='connection', repoPath=repo_path), IGlobal)


@pytest.mark.parametrize(
    'repo_path',
    [
        'git@github.com:other-org/tools.git',
        'git@gitlab.com:acme/tools.git',
        'ssh://git@github.com.evil.test/acme/tools.git',
    ],
)
def test_a_configured_ssh_repository_off_the_connections_ssh_host_fails_the_start(repo_path):
    """An SSH server always asks for a key, and the connection's goes to its own SSH host only: it cannot work."""
    with pytest.raises(ValueError, match="connection's server") as refused:
        _global(_server(), authType='connection', repoPath=repo_path)
    assert 'conn-git-token-9' not in str(refused.value) and 'conn-key-material' not in str(refused.value)


@pytest.mark.parametrize(
    'repo_path',
    [
        'https://github.com/other-org/tools.git',
        'https://gitlab.com/acme/tools.git',
        'http://github.com/acme/tools.git',
    ],
)
def test_a_configured_https_repository_on_another_server_starts_and_gets_no_credential(repo_path):
    """Red on the code that refused it at start: a public repository there is cloned without a credential."""
    glb = _start(_server(), authType='connection', repoPath=repo_path)
    assert isinstance(glb, IGlobal), glb
    given, user_pass, keypair, _files = _ask(CONNECTION, repo_path + '/info/refs')
    assert isinstance(given, git_repo.GitError)
    assert user_pass.call_count == 0 and keypair.call_count == 0


@pytest.mark.parametrize(
    'missing, repo_path, why',
    [
        ('connectionSshKey', 'git@github.com:acme/tools.git', 'no SSH key'),
        ('connectionToken', 'https://github.com/acme/tools.git', 'no token'),
    ],
)
def test_a_configured_repository_the_connection_holds_no_credential_for_fails_the_start(missing, repo_path, why):
    with pytest.raises(ValueError, match=why):
        _global(_server({**CONNECTION, missing: ''}), authType='connection', repoPath=repo_path)


def test_no_connection_is_refused_naming_what_to_do():
    with pytest.raises(ValueError, match='Agent Connections') as refused:
        _global(_server(refusal=RuntimeError('this node has no connection of type git')), authType='connection')
    assert 'no connection of type git' in str(refused.value)


@pytest.mark.parametrize(
    'fields, why',
    [
        ({**CONNECTION, 'connectionToken': '', 'connectionSshKey': ' '}, 'neither a token nor an SSH key'),
        ({**CONNECTION, 'connectionUrl': 'ssh://github.com/acme'}, 'http or https'),
        ({**CONNECTION, 'connectionUrl': ''}, 'not a URL'),
        ({**CONNECTION, 'connectionSshHost': 'git@ssh.github.com'}, 'SSH host'),
        ({**CONNECTION, 'connectionSshHost': 'ssh://ssh.github.com'}, 'SSH host'),
        ({**CONNECTION, 'connectionSshHost': 'ssh.github.com:443'}, 'SSH host'),
    ],
)
def test_an_unusable_connection_fails_the_start_without_quoting_its_secrets(fields, why):
    with pytest.raises(ValueError, match=why) as refused:
        _global(_server(fields), authType='connection')
    assert 'conn-git-token-9' not in str(refused.value) and 'conn-key-material' not in str(refused.value)


# ==== libgit2's credential call: the SSH key only for SSH remotes on the connection's host ==


@pytest.mark.parametrize(
    'url, user',
    [
        ('git@github.com:acme/tools.git', 'git'),
        ('git@GitHub.COM:acme/other.git', 'git'),
        ('ssh://git@github.com/acme/tools.git', 'git'),
        ('ssh://deploy@github.com:2222/acme/tools.git', 'deploy'),
        ('github.com:acme/tools.git', 'git'),
    ],
)
def test_an_ssh_remote_on_the_connections_host_under_its_path_gets_its_key(url, user):
    """Red on the code whose connection held no key and refused every SSH URL."""
    username = user if url.startswith('ssh://deploy@') else None
    origin = ConnectionOrigin.of(CONNECTION['connectionUrl'])
    repo = git_repo.GitRepo(
        repo_path='',
        auth_type='connection',
        username='bot',
        token='conn-git-token-9',
        ssh_key=_KEY,
        ssh_passphrase=' pass phrase ',
        origin=origin,
    )
    with (
        patch.object(_pygit2_stub, 'UserPass') as user_pass,
        patch.object(_pygit2_stub, 'Keypair') as keypair,
        repo._callbacks() as callbacks,
    ):
        _guarded(callbacks)
        try:
            callbacks.credentials(url, username, _ANY_CREDENTIAL)
        except git_repo.GitError:
            pass
        given = [(call.args, call.kwargs.get('passphrase')) for call in keypair.call_args_list]
        key_file = keypair.call_args.kwargs.get('privkey') if keypair.call_args else None
        written = Path(key_file).read_text(encoding='utf-8') if key_file else ''
    assert given == [((user,), ' pass phrase ')]
    assert written == _KEY
    user_pass.assert_not_called()
    # The key file goes with the call
    assert not os.path.exists(key_file)


@pytest.mark.parametrize(
    'url',
    [
        'git@gitlab.com:acme/tools.git',
        'git@github.com:other-org/tools.git',
        'git@github.com:acme-evil/tools.git',
        'git@github.com:tools.git',
        'ssh://git@github.com.evil.test/acme/tools.git',
        'ssh://git@github.com/acme/../other/tools.git',
        'git@github.com:acme/..\\other/tools.git',
    ],
)
def test_an_ssh_remote_off_the_connections_host_or_path_gets_no_key(url):
    given, user_pass, keypair, _files = _ask(CONNECTION, url)
    assert isinstance(given, git_repo.GitError)
    assert keypair.call_count == 0 and user_pass.call_count == 0
    assert 'conn-key-material' not in str(given) and 'conn-git-token-9' not in str(given)


def test_an_https_remote_gets_the_user_name_and_token_and_never_the_key():
    given, user_pass, keypair, _files = _ask(CONNECTION, 'https://github.com/acme/tools.git/info/refs')
    user_pass.assert_called_once_with('bot', 'conn-git-token-9')
    assert keypair.call_count == 0 and given is user_pass.return_value


@pytest.mark.parametrize(
    'missing, url, why',
    [
        ('connectionToken', 'https://github.com/acme/tools.git/info/refs', 'no token'),
        ('connectionSshKey', 'git@github.com:acme/tools.git', 'no SSH key'),
    ],
)
def test_a_connection_holding_one_credential_gives_the_other_kind_of_remote_nothing(missing, url, why):
    given, user_pass, keypair, _files = _ask({**CONNECTION, missing: ''}, url)
    assert isinstance(given, git_repo.GitError) and why in str(given)
    assert user_pass.call_count == 0 and keypair.call_count == 0


# ==== libgit2's credential call: the token only for the connection's origin ==========


def _token_callbacks(origin_url=CONNECTION['connectionUrl']):
    """The connection's callbacks for one call, as the wrapper builds them, with redirects refused."""
    origin = ConnectionOrigin.of(origin_url)
    return _guarded(git_repo._ConnectionCallbacks('bot', 'conn-git-token-9', _KEY, '', origin))


def test_a_url_on_the_connections_origin_gets_its_user_name_and_token():
    callbacks = _token_callbacks()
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
    ],
)
def test_a_url_off_the_connections_origin_gets_no_credential(url, why):
    callbacks = _token_callbacks()
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        with pytest.raises(git_repo.GitError, match=why) as refused:
            callbacks.credentials(url, None, _USERPASS)
    user_pass.assert_not_called()
    assert 'conn-git-token-9' not in str(refused.value)


def test_an_http_connections_token_goes_only_to_its_http_origin():
    http_connection = {**CONNECTION, 'connectionUrl': 'http://git.internal.example:8080/acme'}
    glb = _global(
        _server(http_connection), authType='connection', repoPath='http://git.internal.example:8080/acme/tools.git'
    )
    assert glb.origin.url == 'http://git.internal.example:8080/acme'
    callbacks = _guarded(git_repo._ConnectionCallbacks('bot', 'conn-git-token-9', '', '', glb.origin))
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


def test_a_login_in_the_connections_url_or_a_called_url_is_accepted_and_never_shown():
    with_login = {**CONNECTION, 'connectionUrl': 'https://svc:hunter2-login@github.com/acme'}
    glb = _global(_server(with_login), authType='connection', repoPath='https://github.com/acme/t.git')
    assert glb.origin.url == 'https://github.com/acme'
    # A refusal names the origin, never a login
    with patch.object(_pygit2_stub, 'UserPass'), glb.new_repo()._callbacks() as callbacks:
        _guarded(callbacks)
        with pytest.raises(git_repo.GitError, match="connection's path") as refused:
            callbacks.credentials('https://alice:hunter2-repo@github.com/other/t.git', None, _USERPASS)
    assert 'https://github.com/acme' in str(refused.value)
    assert 'hunter2' not in str(refused.value) and 'svc' not in str(refused.value) and 'alice' not in str(refused.value)


@pytest.mark.parametrize('url', ['https://github.com/acme/tools.git', 'git@github.com:acme/tools.git'])
def test_a_call_whose_redirects_are_not_turned_off_gets_no_credential(url):
    callbacks = git_repo._ConnectionCallbacks(
        'bot', 'conn-git-token-9', _KEY, '', ConnectionOrigin.of(CONNECTION['connectionUrl'])
    )
    with (
        patch.object(_pygit2_stub, 'UserPass') as user_pass,
        patch.object(_pygit2_stub, 'Keypair') as keypair,
        pytest.raises(git_repo.GitError, match='The remote call is refused'),
    ):
        callbacks.credentials(url, None, _ANY_CREDENTIAL)
    user_pass.assert_not_called()
    keypair.assert_not_called()


class _NoRedirectSetting:
    """Options from a pygit2 with no redirect setting: an assignment to one fails, as a C struct's unknown field does."""

    __slots__ = ('proxy_opts',)


class _RedirectSettingIgnored:
    """Options that take an assignment to the redirect setting and still read back as following redirects."""

    @property
    def follow_redirects(self) -> int:
        """Follow redirects to another host, whatever was assigned."""
        return 0

    @follow_redirects.setter
    def follow_redirects(self, _value) -> None:
        """Ignore the assignment."""


@pytest.mark.parametrize('stand_in', [_NoRedirectSetting, _RedirectSettingIgnored], ids=['missing', 'ignored'])
@pytest.mark.parametrize('options', ['fetch_options', 'push_options'])
def test_options_that_do_not_refuse_redirects_refuse_the_call(options, stand_in):
    """Options whose redirect setting is missing or does not read back as off refuse the call before it connects."""
    callbacks = git_repo._ConnectionCallbacks(
        'bot', 'conn-git-token-9', _KEY, '', ConnectionOrigin.of(CONNECTION['connectionUrl'])
    )
    with pytest.raises(git_repo.GitError, match='The remote call is refused'):
        setattr(callbacks, options, stand_in())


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


# ==== A server other than the connection's: read without a credential, never pushed to ==


@pytest.mark.parametrize('url', ['https://gitlab.com/public/lib.git', 'https://github.com/other-org/lib.git'])
def test_a_public_clone_from_another_server_sends_no_credential_and_succeeds(monkeypatch, tmp_path, url):
    """Red on the code that refused every http(s) clone off the connection's origin before libgit2 ran."""
    sent, repo = _probing_repo(monkeypatch)
    asked: list = []

    def clone_repository(clone_url, path, callbacks=None, **_kwargs):
        # pygit2 hands the callbacks their options, then libgit2 may ask them for a credential: none is given
        callbacks.fetch_options = SimpleNamespace()
        with patch.object(_pygit2_stub, 'UserPass') as user_pass, patch.object(_pygit2_stub, 'Keypair') as keypair:
            try:
                callbacks.credentials(clone_url, None, _ANY_CREDENTIAL)
            except git_repo.GitError:
                pass
            asked.append((user_pass.call_count, keypair.call_count))
        os.makedirs(path, exist_ok=True)
        return SimpleNamespace(head_is_unborn=False, head=SimpleNamespace(shorthand='main', target='abc123'))

    with patch.object(_pygit2_stub, 'clone_repository', side_effect=clone_repository):
        try:
            result = repo.clone(url, str(tmp_path / 'clone'))
        except git_repo.GitError as exc:
            result = exc
    assert not isinstance(result, git_repo.GitError), result
    assert result['status'] == 'cloned' and result['url'] == url
    # No redirect probe went there (it would carry the connection's login), and libgit2 was given nothing
    assert sent == [] and asked == [(0, 0)]

    # A fetch from such a remote is checked the same way: no probe, so no login
    repo._check_redirects(url, 'git-upload-pack')
    assert sent == []


def test_a_clone_on_the_connections_origin_is_still_probed_with_its_login(monkeypatch):
    sent, repo = _probing_repo(monkeypatch)
    repo._check_redirects('https://github.com/acme/tools.git', 'git-upload-pack')
    assert sent == [
        ('https://github.com/acme/tools.git/info/refs?service=git-upload-pack', ('bot', 'conn-git-token-9'))
    ]


@pytest.mark.parametrize(
    'url',
    [
        'https://gitlab.com/public/lib.git',
        'https://github.com/other-org/lib.git',
        'git@gitlab.com:acme/lib.git',
        'git://github.com/acme/lib.git',
    ],
)
def test_a_push_to_another_server_is_refused_saying_why(monkeypatch, url):
    """Red on the code that refused it with the origin check's words, or (SSH, git://) not before libgit2 ran."""
    sent, repo = _probing_repo(monkeypatch)
    pushed: list = []
    remote = SimpleNamespace(url=url, push_url=None, push=lambda refspecs, callbacks=None: pushed.append(refspecs))
    repo._repo = SimpleNamespace(
        head_is_unborn=False, head=SimpleNamespace(shorthand='main'), remotes={'origin': remote}
    )
    with pytest.raises(git_repo.GitError, match="pushes only to the Git connection's server") as refused:
        repo.push('origin')
    said = str(refused.value)
    assert 'https://github.com/acme' in said and 'conn-git-token-9' not in said
    assert pushed == [] and sent == []


# ==== The connection's SSH host ========================================================

#: A connection whose SSH remotes are served under another name than its web URL's host
SSH_HOST_CONNECTION = {**CONNECTION, 'connectionSshHost': ' SSH.GitHub.com. '}


def _ask_global(fields, url):
    """What a started control's callbacks, on a connection holding ``fields``, give libgit2 for ``url``."""
    glb = _global(_server(fields), authType='connection')
    with (
        patch.object(_pygit2_stub, 'UserPass') as user_pass,
        patch.object(_pygit2_stub, 'Keypair') as keypair,
        glb.new_repo()._callbacks() as callbacks,
    ):
        _guarded(callbacks)
        try:
            given = callbacks.credentials(url, None, _ANY_CREDENTIAL)
        except git_repo.GitError as exc:
            given = exc
    return given, user_pass, keypair


@pytest.mark.parametrize(
    'url',
    [
        'git@ssh.github.com:acme/tools.git',
        'ssh://git@ssh.github.com:443/acme/tools.git',
        'git@SSH.GITHUB.COM:acme/tools.git',
    ],
)
def test_the_ssh_key_goes_to_the_connections_ssh_host(url):
    """Red on the code that gave the key only to the URL's host: ssh.github.com could not be used."""
    given, user_pass, keypair = _ask_global(SSH_HOST_CONNECTION, url)
    assert keypair.call_count == 1 and given is keypair.return_value
    user_pass.assert_not_called()
    # A configured repository there starts
    assert isinstance(_start(_server(SSH_HOST_CONNECTION), authType='connection', repoPath=url), IGlobal)


@pytest.mark.parametrize(
    'url',
    [
        'git@github.com:acme/tools.git',
        'git@gitlab.com:acme/tools.git',
        'git@ssh.github.com.evil.test:acme/tools.git',
        'git@ssh.github.com:other-org/tools.git',
    ],
)
def test_the_ssh_key_goes_to_no_other_host_when_the_connection_names_its_ssh_host(url):
    """Red on the code that gave the key to the URL's host whatever SSH host the connection named."""
    given, user_pass, keypair = _ask_global(SSH_HOST_CONNECTION, url)
    assert isinstance(given, git_repo.GitError)
    assert keypair.call_count == 0 and user_pass.call_count == 0
    assert 'conn-key-material' not in str(given)
