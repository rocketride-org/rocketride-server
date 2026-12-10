# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A Git connection's token, with the real libgit2, against a server that redirects the repository to another path.

libgit2's "no redirect" setting stops only redirects to another host: where libgit2 follows a redirect to another
path on the same host, it does so with the credential it already holds, and the node's credential call never sees
that path (reproduced on Linux with libgit2 1.9.7; the Windows build stopped such a redirect itself). These
cases run ``pygit2`` itself (not test_tools' stand-in) against a local HTTPS server that answers the repository's
discovery request with a 302 to ``/other`` once the login is sent, and record what reaches ``/other``.

The only thing stood in for is trust: libgit2 checks the server's certificate against the machine's store, which
cannot be pointed at a test CA, so the connection callbacks' ``certificate_check`` accepts the test server. The
redirect, the credential call and the request libgit2 sends are libgit2's own. The node's redirect check verifies
with the operator's CA, set here to the test server's certificate.
"""

from __future__ import annotations

import importlib.util
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_TLS_HELPER = _ROOT / 'packages' / 'ai' / 'tests' / 'ai' / 'common' / 'utils' / 'tls_test_server.py'
_GIT_REPO = _ROOT / 'nodes' / 'src' / 'nodes' / 'tool_git' / 'git_repo.py'

#: The connection's token: what must never reach ``/other``
TOKEN = 'conn-git-token-redirect-7'


def _load(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tls_test_server = _load('git_redirect_tls_test_server', _TLS_HELPER)


@pytest.fixture
def git_repo(monkeypatch):
    """The node's git_repo module on the REAL pygit2 (its requirements line stood in: pygit2 is installed)."""
    stub = types.ModuleType('depends')
    stub.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', stub)
    real = sys.modules.get('pygit2')
    if real is not None and not getattr(real, '__file__', None):
        # test_tools' stand-in, left in sys.modules by an earlier test: the real package is imported instead
        monkeypatch.delitem(sys.modules, 'pygit2')
    import pygit2  # noqa: F401  (the real one, for the module below)

    module = _load('tool_git_git_repo_real_libgit2', _GIT_REPO)
    # Trust is the one stand-in: the machine's store cannot be pointed at the test CA
    monkeypatch.setattr(
        module._Callbacks, 'certificate_check', lambda self, certificate, valid, host: True, raising=False
    )
    return module


@pytest.fixture
def redirecting_server(tmp_path):
    """An HTTPS server: /acme asks for a login, then redirects it to /other, which records every Authorization."""
    cert, key = tls_test_server.make_cert(tmp_path)
    seen: list = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            auth = self.headers.get('Authorization')
            if self.path.startswith('/other/'):
                seen.append(auth)
                self.send_response(404)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if not auth:
                self.send_response(401)
                self.send_header('WWW-Authenticate', 'Basic realm="git"')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            # The login arrived for the connection's own path: the server sends the repository elsewhere on the host
            self.send_response(302)
            self.send_header('Location', self.path.replace('/acme/', '/other/', 1))
            self.send_header('Content-Length', '0')
            self.end_headers()

    import ssl

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield types.SimpleNamespace(
            port=httpd.server_address[1], seen=seen, cert=Path(cert).read_text(encoding='ascii')
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


@pytest.fixture
def operator_trusts(redirecting_server):
    """The operator's CA file holds the test server's certificate, so the node's own check can reach it."""
    from ai.common.utils.outbound import Outbound, set_current

    set_current(Outbound(ca_pem=redirecting_server.cert))
    yield
    set_current(None)


def test_a_redirect_to_another_path_on_the_host_never_carries_the_connections_token(
    git_repo, redirecting_server, operator_trusts, tmp_path
):
    # The property is the first assertion: no Authorization reaches /other. Where libgit2 follows a same-host
    # redirect with the credential it holds (the review reproduced it on Linux, libgit2 1.9.7), the code before the
    # probe fails it there. On the Windows build of pygit2 1.21.0 libgit2 stopped on its own ("too many redirects or
    # authentication replays"), so there the old code failed only the refusal sentence: the leak was not reproduced
    # on Windows, and the case is not limited to a platform, so it still catches it where it happens
    from ai.common.utils import ConnectionOrigin

    base = f'https://127.0.0.1:{redirecting_server.port}'
    origin = ConnectionOrigin.of(f'{base}/acme')
    repo = git_repo.GitRepo(repo_path='', auth_type='connection', username='bot', token=TOKEN, origin=origin)
    with pytest.raises(git_repo.GitError) as refused:
        repo.clone(url=f'{base}/acme/repo.git', path=str(tmp_path / 'work'))
    assert redirecting_server.seen == [] or all(auth is None for auth in redirecting_server.seen)
    assert "off the Git connection's server and path" in str(refused.value)
    assert TOKEN not in str(refused.value)
