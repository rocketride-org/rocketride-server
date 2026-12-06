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
tool_git's connection mode beside its old modes: a git connection at the egress proxy, and none, token and ssh as before.

The service declares a ``git`` credential that applies only to ``authType``
``"connection"``; the token and SSH fields, their variables and every other
mode are unchanged. In connection mode ``IGlobal.beginGlobal`` asks
``self.server.credential()`` for the connection's URL and label at the proxy,
and libgit2 sends each request of a clone, fetch or push there, carrying the
label, the engine's token and the binding (``RemoteCallbacks.custom_headers``,
pygit2 1.20+) and no credential of its own: the proxy writes the connection's
user name and token in as HTTP Basic. A repository is its path on the
connection's server; a URL with a host is refused.

Two kinds of test. The unit tests reuse test_tools.py's tool_git, loaded on a
pygit2 stand-in, and check what the node hands libgit2 in each mode. The
libgit2 tests load the node's git_repo.py on the real pygit2 (skipped where it
is missing or older than 1.20) and check the requests libgit2 itself sends: to
a stand-in proxy in connection mode, and to a stand-in Git server in token mode,
which must get exactly what it got before.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import httpx
import pytest

from ai.egress.client import http_client
from ai.egress.label import BINDING_HEADER, CREDENTIAL_HEADER, ENGINE_HEADER, NO_BINDING

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.discovery import _parse_service_json
from test.tool_git.test_tools import (
    GitError,
    GitRepo,
    IGlobal,
    IInstance,
    _Cfg,
    _cloned,
    _depends_stub,
    _err,
    _invoke,
    _ok,
    _pygit2_stub,
    _request,
    areas_in_tmp_path,  # noqa: F401 - a fixture, used by name
)

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_git'

#: The proxy's URL for the node's git connection, as the server computes it (no client base).
PROXY_URL = 'http://127.0.0.1:7480/h/git'

#: test_tools.py's git_repo module, by its globals: it was loaded on the pygit2 stand-in, and sys.modules
#: no longer holds it once that import is done.
_GIT_REPO = GitRepo.__init__.__globals__

#: The proxy's refusal sentence the stand-in answers with.
REFUSAL = 'The git credential is not used for this request: it is no call the connection allows'


def _global(auth_type: str, repo_path: str = '', server: Any = None, **fields: str) -> IGlobal:
    """An IGlobal after beginGlobal in one mode, its ``self.server`` the given stand-in."""
    glb = type('_Global', (IGlobal,), {'config': None, 'server': None})()
    glb.config = _Cfg(repoPath=repo_path, authType=auth_type, **fields)
    glb.server = server
    glb.beginGlobal()
    return glb


class _Server:
    """A ``self.server`` stand-in: hands out the connection, and counts the asks."""

    def __init__(self, credential: Any = None) -> None:
        """
        Args:
            credential: What ``credential()`` returns.
        """
        self.asked = 0
        self._credential = credential or egress_credential(PROXY_URL)

    def credential(self) -> Any:
        """The node's connection at the proxy."""
        self.asked += 1
        return self._credential


def _headers(lines: Optional[List[str]]) -> Dict[str, str]:
    """libgit2's ``Name: value`` header lines as a dict by lowercase name."""
    return {name.strip().lower(): value.strip() for name, _, value in (line.partition(':') for line in lines or [])}


# =============================================================================
# The declaration: a new mode, every old one kept
# =============================================================================


def test_the_service_declares_a_git_credential_for_the_connection_mode_only():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'git', 'when': {'authType': ['connection']}}
    (selector,) = [prop for prop in service['properties'] if isinstance(prop, dict) and prop['name'] == 'authType']
    assert list(selector['enum']) == ['none', 'token', 'ssh', 'connection']
    assert selector['default'] == 'none'
    # the old modes' fields, their variables and their secrecy, exactly as before
    assert selector['enum']['token']['properties'] == ['git.username', 'git.token']
    assert selector['enum']['ssh']['properties'] == ['git.sshKey', 'git.sshPassphrase']
    assert 'properties' not in selector['enum']['connection']
    definitions = service['propertyDefinitions']
    assert definitions['git.token']['env'] == 'ROCKETRIDE_GIT_TOKEN' and definitions['git.token']['secret'] is True
    assert definitions['git.sshKey']['env'] == 'ROCKETRIDE_GIT_SSH_KEY'
    assert definitions['git.sshPassphrase']['env'] == 'ROCKETRIDE_GIT_SSH_PASSPHRASE'
    # nothing dropped and nothing warned: an existing pipe converts exactly as before
    assert service['legacy']['dropped'] == [] and 'warn' not in service['legacy']
    assert 'refuse' not in service['legacy']


def test_the_node_needs_pygit2_with_custom_headers():
    assert (NODE / 'requirements.txt').read_text(encoding='utf-8').split() == ['pygit2>=1.20.0']


# =============================================================================
# Each old mode: no connection asked for, today's path
# =============================================================================


@pytest.mark.parametrize(
    'auth_type, fields',
    [
        ('none', {}),
        ('token', {'username': 'u', 'token': 'ghp_secret'}),
        ('ssh', {'sshKey': '-----BEGIN KEY-----', 'sshPassphrase': ''}),
    ],
)
def test_an_old_mode_asks_for_no_connection_and_its_global_holds_what_it_held(auth_type, fields):
    server = _Server()
    glb = _global(auth_type, server=server, **fields)

    assert server.asked == 0
    assert set(vars(glb)) == {
        'config',
        'server',
        'repo_path',
        'auth_type',
        'username',
        'token',
        'ssh_key',
        'ssh_passphrase',
    }
    assert glb.route is None and glb.new_repo()._route is None


def test_token_mode_still_hands_libgit2_its_user_and_token_and_no_header():
    wrapper = _global('token', server=_Server(), username='u', token='ghp_secret').new_repo()
    with wrapper._callbacks() as cb:
        assert cb.custom_headers() is None
        with patch.object(_pygit2_stub, 'UserPass', side_effect=lambda user, token: ('userpass', user, token)):
            assert cb.credentials('https://x/y.git', None, 1) == ('userpass', 'u', 'ghp_secret')


@pytest.mark.usefixtures('areas_in_tmp_path')
def test_token_mode_still_clones_the_configured_url_as_given():
    clones: list = []
    inst = _request(_global('token', 'https://github.com/acme/tools.git', _Server(), username='u', token='t'))
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        inst._repo()
    assert clones[0][0] == 'https://github.com/acme/tools.git'
    inst.endInstance()


# =============================================================================
# Connection mode: the proxy's URL, the hooks' headers, no credential of the node's
# =============================================================================


def test_connection_mode_asks_for_the_connection_once_and_holds_no_token():
    server = _Server()
    glb = _global('connection', 'acme/tools.git', server)

    assert server.asked == 1
    assert glb.route is not None and glb.token == '' and glb.ssh_key == ''
    assert glb.is_remote
    glb.endGlobal()
    assert 'route' not in vars(glb)


def test_connection_mode_sends_the_label_engine_token_and_binding_and_no_credential():
    wrapper = _global('connection', server=_Server()).new_repo()
    with wrapper._callbacks() as cb:
        sent = _headers(cb.custom_headers())
        # no credentials callback of the node's: the plain callbacks, whose credential call passes
        assert type(cb).__name__ == '_Callbacks'
    assert sent == {CREDENTIAL_HEADER: LABEL, ENGINE_HEADER: ENGINE_TOKEN, BINDING_HEADER: NO_BINDING}
    assert 'authorization' not in sent


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize('given', ['acme/tools.git', '/acme/tools.git', 'g/s1/s2/project'])
def test_connection_mode_clones_a_repository_by_its_path_at_the_proxy(given):
    clones: list = []
    inst = _request(_global('connection', server=_Server()))
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        result = _ok(_invoke(inst, 'git.clone', {'url': given}))
    assert clones[0][0] == f'{PROXY_URL}/{given.strip("/")}'
    # the agent sees the path it gave, never the proxy's URL
    assert result['url'] == given
    inst.endInstance()


@pytest.mark.usefixtures('areas_in_tmp_path')
@pytest.mark.parametrize(
    'given',
    [
        'https://github.com/acme/tools.git',
        'http://gitlab.example.com/acme/tools.git',
        'git@github.com:acme/tools.git',
        'ssh://git@github.com/acme/tools.git',
        'github.com:acme/tools.git',
        'acme/../other.git',
        'acme/to ols.git',
        '',
    ],
)
def test_connection_mode_refuses_a_url_or_a_path_the_connection_cannot_take(given):
    clones: list = []
    inst = _request(_global('connection', server=_Server()))
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=_cloned(clones)):
        message = _err(_invoke(inst, 'git.clone', {'url': given, 'path': 'x'}))
    assert "path on the connection's server" in message
    assert clones == []
    inst.endInstance()


def test_connection_mode_refuses_a_configured_url():
    glb = _global('connection', 'https://github.com/acme/tools.git', _Server())
    with pytest.raises(ValueError, match="path on the connection's server"):
        glb.bind_configured(glb.new_repo(), lambda: '/never/used')


def test_connection_mode_opens_an_absolute_local_path_in_place(tmp_path: Path):
    (tmp_path / '.git').mkdir()
    inst = _request(_global('connection', str(tmp_path), _Server()))
    inst._repo()
    assert inst._git._repo_path == str(tmp_path) and inst._work_dir is None
    inst.endInstance()


def _local_repo(url: str):
    """A connection-mode wrapper on a local repository whose origin names a host."""
    wrapper = _global('connection', server=_Server()).new_repo()
    repo = wrapper._repo = MagicMock()
    repo.head_is_unborn = False
    repo.head.shorthand = 'main'
    origin = MagicMock()
    origin.url = url
    origin.fetch_refspecs = ['+refs/heads/*:refs/remotes/origin/*']
    repo.remotes = MagicMock()
    repo.remotes.__getitem__.side_effect = {'origin': origin}.__getitem__
    anonymous = MagicMock()
    anonymous.url = f'{PROXY_URL}/acme/tools.git'
    repo.remotes.create_anonymous.return_value = anonymous
    return wrapper, repo, origin, anonymous


def test_a_local_repositorys_fetch_goes_to_its_path_at_the_proxy_with_the_named_remotes_refspecs():
    wrapper, repo, origin, anonymous = _local_repo('https://github.com/acme/tools.git')
    anonymous.fetch.return_value = SimpleNamespace(received_objects=3, indexed_objects=3, total_deltas=0)

    assert wrapper.fetch()['received_objects'] == 3
    repo.remotes.create_anonymous.assert_called_once_with(f'{PROXY_URL}/acme/tools.git')
    assert anonymous.fetch.call_args.args[0] == ['+refs/heads/*:refs/remotes/origin/*']
    origin.fetch.assert_not_called()


def test_a_local_repositorys_push_moves_its_tracking_reference_as_a_named_push_would():
    wrapper, repo, origin, anonymous = _local_repo('https://github.com/acme/tools.git')
    anonymous.push.side_effect = lambda specs, callbacks: callbacks.push_update_reference('refs/heads/main', None)

    assert wrapper.push() == {'remote': 'origin', 'branch': 'main', 'status': 'pushed'}
    assert anonymous.push.call_args.args[0] == ['refs/heads/main:refs/heads/main']
    pushed = repo.references.__getitem__.return_value.target
    repo.references.create.assert_called_once_with('refs/remotes/origin/main', pushed, force=True)
    origin.push.assert_not_called()


def test_a_clone_made_on_the_connection_fetches_on_its_own_remote():
    wrapper, repo, origin, anonymous = _local_repo(f'{PROXY_URL}/acme/tools.git')
    origin.fetch.return_value = SimpleNamespace(received_objects=0, indexed_objects=0, total_deltas=0)

    wrapper.fetch(branch='dev')
    origin.fetch.assert_called_once()
    assert origin.fetch.call_args.args[0] == ['refs/heads/dev:refs/remotes/origin/dev']
    repo.remotes.create_anonymous.assert_not_called()


def test_an_ssh_remote_is_refused_on_a_connection():
    wrapper, repo, origin, anonymous = _local_repo('git@github.com:acme/tools.git')
    with pytest.raises(GitError, match='over HTTPS only'):
        wrapper.fetch()
    repo.remotes.create_anonymous.assert_not_called()


@pytest.mark.parametrize(
    'refspec, ref, tracking',
    [
        ('+refs/heads/*:refs/remotes/origin/*', 'refs/heads/main', 'refs/remotes/origin/main'),
        ('+refs/heads/*:refs/remotes/origin/*', 'refs/heads/feature/x', 'refs/remotes/origin/feature/x'),
        ('refs/heads/main:refs/remotes/origin/main', 'refs/heads/main', 'refs/remotes/origin/main'),
        ('refs/heads/main:refs/remotes/origin/main', 'refs/heads/dev', None),
        ('+refs/tags/*:refs/tags/*', 'refs/heads/main', None),
        ('refs/heads/main', 'refs/heads/main', None),
    ],
)
def test_a_fetch_refspec_names_the_tracking_reference_of_a_pushed_branch(refspec, ref, tracking):
    assert _GIT_REPO['_tracking_ref'](refspec, ref) == tracking


def test_a_failure_the_proxy_refused_is_named_in_its_words():
    seen: list = []

    def proxy(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            403,
            headers={'x-rr-proxy': 'refused', 'x-rr-proxy-error': f'request_not_allowed: {REFUSAL}'},
            json={'error': 'request_not_allowed', 'message': REFUSAL},
        )

    credential = egress_credential(PROXY_URL)
    route = _GIT_REPO['ConnectionRoute'](credential, http_client(credential, transport=httpx.MockTransport(proxy)))
    wrapper = GitRepo(repo_path='', auth_type='connection', route=route)
    failed = _pygit2_stub.GitError('unexpected http status code: 403')
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=failed):
        with pytest.raises(GitError) as raised:
            wrapper.clone(url='acme/tools.git', path=str(Path(__file__).parent / '_never_made'))

    assert str(raised.value) == f'Clone failed: the egress proxy refused it: {REFUSAL}'
    # the one request that asked: the repository's refs at the proxy, with the hooks' label and token
    (asked,) = seen
    assert str(asked.url) == f'{PROXY_URL}/acme/tools.git/info/refs?service=git-upload-pack'
    assert asked.headers[CREDENTIAL_HEADER] == LABEL and asked.headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert 'authorization' not in asked.headers


def test_a_failure_the_proxy_did_not_refuse_keeps_libgit2s_words():
    credential = egress_credential(PROXY_URL)
    route = _GIT_REPO['ConnectionRoute'](
        credential,
        http_client(credential, transport=httpx.MockTransport(lambda request: httpx.Response(404))),
    )
    wrapper = GitRepo(repo_path='', auth_type='connection', route=route)
    failed = _pygit2_stub.GitError('unexpected http status code: 404')
    with patch.object(_pygit2_stub, 'clone_repository', side_effect=failed):
        with pytest.raises(GitError, match='^Clone failed: unexpected http status code: 404$'):
            wrapper.clone(url='acme/tools.git', path=str(Path(__file__).parent / '_never_made'))


def test_the_clone_tool_tells_the_agent_a_connection_takes_a_path():
    description = IInstance.clone.__tool_meta__['input_schema']['properties']['url']['description']
    assert 'Remote URL to clone (HTTPS or SSH).' in description and 'acme/tools.git' in description


# =============================================================================
# libgit2 itself: the requests it sends in each path
# =============================================================================


@pytest.fixture(scope='module')
def real_git():
    """The node's git_repo.py on the real pygit2, which must give libgit2 custom headers (1.20+)."""
    pygit2 = pytest.importorskip('pygit2')
    if not hasattr(pygit2.RemoteCallbacks, 'custom_headers'):
        pytest.skip('pygit2 older than 1.20: no RemoteCallbacks.custom_headers')
    source = NODE / 'git_repo.py'
    spec = importlib.util.spec_from_file_location('_tool_git_connection_real', source)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    with patch.dict(sys.modules, {'depends': _depends_stub}):
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


class _StandIn:
    """A local HTTP server recording each request's method, path and headers, and answering with ``answer``."""

    def __init__(self, answer) -> None:
        """
        Args:
            answer: ``answer(request record) -> (status, headers, body)``.
        """
        self.answer = answer
        self.requests: List[Dict[str, Any]] = []
        self._httpd: Optional[ThreadingHTTPServer] = None

    def __enter__(self) -> '_StandIn':
        """Serve on a free local port."""
        stand_in = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _serve(self) -> None:
                length = int(self.headers.get('content-length') or 0)
                if length:
                    self.rfile.read(length)
                record = {
                    'method': self.command,
                    'path': self.path,
                    'headers': {name.lower(): value for name, value in self.headers.items()},
                }
                stand_in.requests.append(record)
                status, headers, body = stand_in.answer(record)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('content-length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _serve

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        """Stop serving."""
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        """``http://127.0.0.1:<port><path>``."""
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


def test_libgit2_on_a_connection_sends_the_proxy_the_label_and_no_credential(real_git, tmp_path: Path):
    def refuse(_record):
        body = json.dumps({'error': 'request_not_allowed', 'message': REFUSAL}).encode()
        headers = {'content-type': 'application/json', 'x-rr-proxy': 'refused'}
        headers['x-rr-proxy-error'] = f'request_not_allowed: {REFUSAL}'
        return 403, headers, body

    with _StandIn(refuse) as proxy:
        credential = egress_credential(proxy.url('/h/git'))
        route = real_git.ConnectionRoute(credential, http_client(credential))
        wrapper = real_git.GitRepo(repo_path='', auth_type='connection', route=route)
        with pytest.raises(real_git.GitError) as raised:
            wrapper.clone(url='acme/tools.git', path=str(tmp_path / 'tools'))
        route.close()

    # Step 1: libgit2's first request, the refs of a fetch, at the proxy with the hooks' headers only
    first = proxy.requests[0]
    assert (first['method'], first['path']) == ('GET', '/h/git/acme/tools.git/info/refs?service=git-upload-pack')
    assert first['headers'][CREDENTIAL_HEADER] == LABEL
    assert first['headers'][ENGINE_HEADER] == ENGINE_TOKEN
    assert first['headers'][BINDING_HEADER] == NO_BINDING
    # no credential of the node's in any request libgit2 or the node sent
    assert all('authorization' not in record['headers'] for record in proxy.requests)

    # Step 2: the refusal is named in the proxy's words, read by the node's one request after the failure
    assert str(raised.value) == f'Clone failed: the egress proxy refused it: {REFUSAL}'


def test_libgit2_in_token_mode_sends_the_git_server_what_it_sent_before(real_git, tmp_path: Path):
    def challenge(record):
        # As a forge does: a challenge to the request with no credential, then no such repository
        if 'authorization' not in record['headers']:
            return 401, {'www-authenticate': 'Basic realm="git"'}, b''
        return 404, {}, b''

    with _StandIn(challenge) as forge:
        wrapper = real_git.GitRepo(repo_path='', auth_type='token', username='u', token='ghp_secret')
        with pytest.raises(real_git.GitError, match='^Clone failed: '):
            wrapper.clone(url=forge.url('/acme/tools.git'), path=str(tmp_path / 'tools'))

    # The forge's own URL, first with no credential, then the user and token as Basic: no proxy header ever
    asked, answered = forge.requests[0], forge.requests[1]
    assert asked['path'] == answered['path'] == '/acme/tools.git/info/refs?service=git-upload-pack'
    assert 'authorization' not in asked['headers']
    assert answered['headers']['authorization'] == 'Basic ' + base64.b64encode(b'u:ghp_secret').decode('ascii')
    for record in forge.requests:
        assert not {CREDENTIAL_HEADER, ENGINE_HEADER, BINDING_HEADER} & set(record['headers'])
