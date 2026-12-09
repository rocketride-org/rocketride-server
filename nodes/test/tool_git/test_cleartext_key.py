# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
tool_git's token mode: the node's own token goes over plain http:// only to a Git server on this machine.

libgit2 sends the user name and token as HTTP Basic auth. A configured remote URL on http:// to another machine is
refused when the node starts, and libgit2's credential call refuses the same for any URL it asks a token for (a
configured local repository's own remotes among them). A Git server on this machine, https://, and a node with no
token are not refused.

The node's modules are the ones test_tools loads against its stand-ins (pygit2 stubbed); the clear-text check is the
real ``ai.common.utils.cleartext``, loaded from its file.
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest

from .test_tools import _Cfg, _pygit2_stub, _tool_git

_CLEARTEXT_SOURCE = (
    Path(__file__).resolve().parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'cleartext.py'
)
_cleartext_module = runpy.run_path(str(_CLEARTEXT_SOURCE))

git_repo = _tool_git.git_repo
IGlobal = _tool_git.IGlobal.IGlobal

#: The node's own token, which no refusal may quote
TOKEN = 'plain-git-token-7'

#: The remote host no refusal may name
REMOTE_HOST = 'git.example.com'

_USERPASS = git_repo._GIT_CREDENTIAL_USERPASS_PLAINTEXT


@pytest.fixture(autouse=True)
def _real_cleartext(monkeypatch):
    """The node's deferred ``from ai.common.utils import refuse_key_in_clear`` finds the real check."""
    utils = ModuleType('ai.common.utils')
    utils.refuse_key_in_clear = _cleartext_module['refuse_key_in_clear']
    monkeypatch.setitem(sys.modules, 'ai', sys.modules.get('ai') or ModuleType('ai'))
    monkeypatch.setitem(sys.modules, 'ai.common', sys.modules.get('ai.common') or ModuleType('ai.common'))
    monkeypatch.setitem(sys.modules, 'ai.common.utils', utils)


def _global(repo_path: str, *, auth_type: str = 'token', token: str = TOKEN) -> IGlobal:
    """An IGlobal after beginGlobal, configured with ``repo_path`` and the node's own user name and token."""
    glb = type('_Global', (IGlobal,), {'config': None})()
    glb.config = _Cfg(repoPath=repo_path, authType=auth_type, username='alice', token=token)
    glb.beginGlobal()
    return glb


def _credentials(url: str, *, token: str = TOKEN):
    """libgit2's credential call for ``url`` in the token mode, the URL's own host configured; UserPass recorded."""
    hosts = frozenset({git_repo._endpoint(url)})
    callbacks = git_repo._TokenCallbacks('alice', token, hosts)
    # As pygit2 hands the callbacks a call: its fetch options set, so redirects are refused
    callbacks.fetch_options = SimpleNamespace()
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        given = callbacks.credentials(url, None, _USERPASS)
    return given, user_pass


def _assert_refusal_in_words(message: str, field: str) -> None:
    """The refusal says why and names the setting, never the token or the host."""
    assert 'clear text' in message and field in message
    assert TOKEN not in message and REMOTE_HOST not in message


# ==== (a) http:// to another machine with the token is refused ======================


@pytest.mark.parametrize(
    'repo_path',
    [
        f'http://{REMOTE_HOST}/acme/tools.git',
        f'http://alice@{REMOTE_HOST}:8080/acme/tools.git',
    ],
)
def test_a_configured_http_remote_on_another_machine_fails_the_start(repo_path: str) -> None:
    with pytest.raises(ValueError) as refused:
        _global(repo_path)
    _assert_refusal_in_words(str(refused.value), 'repository path')


def test_the_credential_call_refuses_the_token_for_an_http_remote_on_another_machine() -> None:
    # A configured local repository's own remote on http:// to another machine: its host is a configured one
    with pytest.raises(git_repo.GitError) as refused:
        _credentials(f'http://{REMOTE_HOST}/acme/tools.git/info/refs?service=git-upload-pack')
    _assert_refusal_in_words(str(refused.value), 'remote URL')


def test_the_refused_credential_call_gives_libgit2_no_token() -> None:
    hosts = frozenset({git_repo._endpoint(f'http://{REMOTE_HOST}/acme/tools.git')})
    callbacks = git_repo._TokenCallbacks('alice', TOKEN, hosts)
    callbacks.fetch_options = SimpleNamespace()
    with patch.object(_pygit2_stub, 'UserPass') as user_pass:
        with pytest.raises(git_repo.GitError):
            callbacks.credentials(f'http://{REMOTE_HOST}/acme/tools.git', None, _USERPASS)
    user_pass.assert_not_called()


# ==== (b) a Git server on this machine gets the token over http:// ==================


@pytest.mark.parametrize(
    'url',
    [
        'http://localhost:3000/acme/tools.git',
        'http://127.0.0.1:3000/acme/tools.git',
        'http://[::1]:3000/acme/tools.git',
    ],
)
def test_an_http_remote_on_this_machine_gets_the_token(url: str) -> None:
    glb = _global(url)
    assert glb.token == TOKEN and glb.new_repo()._token == TOKEN

    given, user_pass = _credentials(url)
    user_pass.assert_called_once_with('alice', TOKEN)
    assert given is user_pass.return_value


def test_a_local_repository_path_starts_with_the_token(tmp_path: Path) -> None:
    glb = _global(str(tmp_path))
    assert not glb.is_remote and glb.token == TOKEN


# ==== (c) with no token, http:// to another machine is not refused ===================


@pytest.mark.parametrize('auth_type, token', [('none', ''), ('token', '')])
def test_an_http_remote_on_another_machine_with_no_token_starts(auth_type: str, token: str) -> None:
    glb = _global(f'http://{REMOTE_HOST}/acme/tools.git', auth_type=auth_type, token=token)
    assert glb.is_remote and glb.token == ''


def test_the_credential_call_with_no_token_is_not_refused() -> None:
    given, user_pass = _credentials(f'http://{REMOTE_HOST}/acme/tools.git', token='')
    user_pass.assert_called_once_with('alice', '')
    assert given is user_pass.return_value


# ==== (d) https:// to another machine gets the token =================================


def test_an_https_remote_on_another_machine_gets_the_token() -> None:
    url = f'https://{REMOTE_HOST}/acme/tools.git'
    glb = _global(url)
    assert glb.token == TOKEN

    given, user_pass = _credentials(url)
    user_pass.assert_called_once_with('alice', TOKEN)
    assert given is user_pass.return_value


def test_an_ssh_remote_is_not_judged() -> None:
    glb = _global(f'ssh://git@{REMOTE_HOST}/acme/tools.git')
    assert glb.is_remote and glb.token == TOKEN
