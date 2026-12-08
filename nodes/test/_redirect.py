# =============================================================================
# RocketRide Engine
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

"""A loopback server that sets a cookie and redirects, for tests of what a node's session carries.

A session's own cookie policy does not decide what a redirect carries: ``requests`` prepares every
request with a store of its own, built with the DEFAULT policy, so a 302's ``Set-Cookie`` is
extracted into THAT store and sent to the host the redirect names, while the session's own store
stays empty. Only a session whose every prepared store refuses -- ``ai.common.utils.
no_cookie_session`` -- keeps the hop clean, and that is what these tests read.

``redirect_server`` yields a base URL and the record of every request the server was sent, so a
test asks for ``/login`` and reads whether the cookie came with the hop to ``/home``.
"""

from __future__ import annotations

import importlib.util
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional, Tuple

#: The engine's shared utilities, for the one function these tests load out of them.
_UTILS = Path(__file__).resolve().parents[2] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils'

#: The cookie the server sets on the redirect, and the one a clean hop does not carry.
COOKIE = 'sid=abc'


def real_no_cookie_session() -> Callable[[], Any]:
    """The engine's own ``no_cookie_session``, loaded from its file for a test that stubs ``ai``.

    A node whose tests replace ``ai.common.utils`` with a stand-in needs the REAL function in it,
    not a stand-in for it: a stand-in returning a plain session would keep no cookie between calls
    and carry one through a redirect, which is exactly the defect these nodes moved off, so the
    test would pass on a session that still had it. The file imports nothing of the engine's, so it
    loads on its own.

    Returns:
        The function, to put on the stand-in module under its own name.
    """
    spec = importlib.util.spec_from_file_location('_nodes_test_no_env_http', _UTILS / 'no_env_http.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.no_cookie_session


class _Handler(BaseHTTPRequestHandler):
    """``/login`` sets a cookie and redirects to ``/home``; every request's Cookie header is kept."""

    seen: List[Tuple] = []

    #: Where ``/login`` sends the client. None keeps it on this server, by a relative Location;
    #: a host name sends it to the same machine under a different name, which is what a redirect
    #: across origins looks like from a cookie's and a credential's point of view.
    target_host: Optional[str] = None
    port: int = 0

    #: Whether each record carries the Authorization header as a third element.
    with_auth: bool = False

    def log_message(self, *args):
        """Keep the server's own logging out of the test output."""

    def do_GET(self):
        """Record what this request carried, then redirect or answer."""
        record = (self.path, self.headers.get('Cookie'))
        if type(self).with_auth:
            record += (self.headers.get('Authorization'),)
        type(self).seen.append(record)
        if self.path == '/login':
            self.send_response(302)
            self.send_header('Set-Cookie', f'{COOKIE}; Path=/')
            host = type(self).target_host
            self.send_header('Location', f'http://{host}:{type(self).port}/home' if host else '/home')
        else:
            self.send_response(200)
        self.send_header('Content-Length', '0')
        self.end_headers()

    do_POST = do_GET


class _Server(ThreadingHTTPServer):
    """A loopback server that keeps a client's own refusal out of the test output."""

    def handle_error(self, request, client_address):
        """Say nothing: a test may close a connection on purpose."""


@contextmanager
def redirect_server(target_host: Optional[str] = None, with_auth: bool = False) -> Iterator[Tuple[str, List[Tuple]]]:
    """Serve the redirect on 127.0.0.1; yield its base URL and the list of requests it was sent.

    Args:
        target_host: Where ``/login`` sends the client. The default keeps it on this server by a
            relative ``Location``. A host name -- ``localhost`` for the same machine under another
            name -- makes the hop cross origins, which is what a cookie and an ``Authorization``
            header are actually scoped by.
        with_auth: Whether each record carries the ``Authorization`` header as a third element.
            Off by default, so a test reading only cookies keeps the shorter record.

    Yields:
        The base URL (``http://127.0.0.1:<port>``) and the record, which is appended to as the
        server answers: one ``(path, cookie header or None)`` per request, in order, plus the
        authorization header when ``with_auth`` is set.
    """
    _Handler.seen = []
    _Handler.target_host = target_host
    _Handler.with_auth = with_auth
    server = _Server(('127.0.0.1', 0), _Handler)
    _Handler.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}', _Handler.seen
    finally:
        server.shutdown()
        server.server_close()
        _Handler.target_host, _Handler.with_auth = None, False
