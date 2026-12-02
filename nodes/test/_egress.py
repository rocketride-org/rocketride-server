# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A node's connection at the egress proxy, and a stand-in proxy, for tests that build a node's clients.

``egress_credential`` is what ``self.server.credential()`` returns to a node
whose service declares a credential: the proxy's URL for the connection, the
label and the engine's token (which only the client hooks ever send).
``StandInProxy`` is an HTTP server on a local port that records each request
(method, path, headers, JSON body) and answers with a canned JSON reply, or a
canned event stream for a request that asks to stream, so a test can check
what a node's real SDK client sent to the proxy.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

from ai.egress.client import Credential, shared_ssl_context
from ai.egress.label import Label

#: The control the tests' labels name: its id's 32 hex digits.
CONTROL = '0123456789abcdef0123456789abcdef'

#: The label of the tests' node: ``<control>~<node>~``. Not a secret.
LABEL = str(Label(CONTROL, 'llm_1'))

#: The engine's per-launch token, which the hooks add beside the label.
ENGINE_TOKEN = 'engine-token-for-tests'


def egress_credential(url: str = 'http://127.0.0.1:7480/h/openai/v1') -> Credential:
    """
    The node's connection at the proxy, as ``self.server.credential()`` builds it.

    Args:
        url: The proxy's URL for the connection (the type's ``clientBase`` included).

    Returns:
        The credential.
    """
    return Credential(url=url, key=LABEL, verify=shared_ssl_context(), token=ENGINE_TOKEN)


class StandInProxy:
    """
    A local HTTP server standing in for the egress proxy: it records each request and answers with ``reply``.

    Use as a context manager; ``url(path)`` is the address of a path on it,
    and ``requests`` lists what arrived: ``{method, path, headers, body}``,
    the headers with lowercase names.
    """

    def __init__(self, reply: Dict[str, Any], stream: Optional[bytes] = None) -> None:
        """
        Args:
            reply: The JSON every request is answered with.
            stream: The ``text/event-stream`` body a request whose JSON asks
                to stream (``"stream": true``) is answered with instead.
        """
        self.reply = reply
        self.stream = stream
        self.requests: List[Dict[str, Any]] = []
        self._httpd: Optional[ThreadingHTTPServer] = None

    def __enter__(self) -> 'StandInProxy':
        """Start serving on a free local port."""
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                proxy.requests.append(
                    {
                        'method': 'POST',
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                streamed = proxy.stream is not None and (proxy.requests[-1]['body'] or {}).get('stream') is True
                data = proxy.stream if streamed else json.dumps(proxy.reply).encode()
                self.send_response(200)
                self.send_header('content-type', 'text/event-stream' if streamed else 'application/json')
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        """Stop serving."""
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        """
        The address of a path on the stand-in.

        Args:
            path: The path, starting with ``/``.

        Returns:
            ``http://127.0.0.1:<port><path>``.
        """
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'
