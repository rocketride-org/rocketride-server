# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The relays' libraries' own log lines, kept free of the keys the proxy writes upstream (R287 follow-up).

The proxy's upstream requests (the HTTP relays, the WebSocket relay's
handshake, the token flows, a connection's Test) go out on httpx clients, the
gRPC relay's on its own h2 connections, and the libraries log them:

- ``httpx`` logs ``HTTP Request: GET <full URL> "HTTP/1.1 200 OK"`` at INFO
  for every response. The URL holds a key written by a query or url placement.
- httpcore logs every step of a request at DEBUG on its child loggers
  (``httpcore.connection``, ``httpcore.http11``, ``httpcore.http2``,
  ``httpcore.proxy``, ``httpcore.socks``; its ``Trace``), each one message
  already formatted as ``<step>.<started|complete|failed> name=repr(value) ...``.
  ``receive_response_headers.complete`` carries the response's headers, which
  hold a key an upstream echoes; a ``failed`` step carries its exception,
  whose text may quote a header value (h11 quotes one it refuses).
- ``hpack`` (h2's header codec, under httpcore's HTTP/2 connections, the
  upstream client's default, and under the gRPC relay's own h2 connections)
  logs at DEBUG every header it encodes (``Adding %s=%s to the header
  table``; the value is replaced only for a header marked sensitive, which h2
  does for ``authorization``, ``proxy-authorization`` and a short ``cookie``
  alone) and every one it decodes, sensitive or not (``Decoded %s, ...``):
  a key a query or url placement puts in ``:path``, one in a header such as
  ``x-api-key``, the engine's slot and token on the way in, and a key an
  upstream echoes.
- ``grpc``'s Python loggers (the connection Test's gRPC client) write an
  error's details, which an upstream's status message reaches.

anyio's one logger (``anyio.streams.tls``) writes only from ``TLSListener``'s
handshake-error handler, which no relay uses, and uvicorn's are the
listeners', which see the engine's labels, never a key; neither is touched.

Nothing configures them, so in the server they sit at the root's WARNING and
none of this is written; anyone turning INFO or DEBUG on to diagnose would
write keys. :func:`quiet_http_logs` sets each library's logger to WARNING and
puts :class:`RedactingFilter` on every logger they log on, since a logger's
filter sees only the records made on that logger, never those its children
propagate to it. A record is redacted, or dropped when it is not one the
filter knows how to redact; a record of a library whose lines it does not
read keeps only its logger and level.

:func:`check_httpcore` guards the WebSocket relay's reliance on httpcore's
internals (R287): the service starts the relay only on a tested version.
"""

from __future__ import annotations

import logging
import re
from typing import Any, FrozenSet, Optional, Tuple

import httpcore
import httpx

#: The httpcore releases the WebSocket relay's handshake was tested against
#: (R287: ``_connect_upstream`` takes httpcore's request from its ``trace``
#: extension at ``send_request_headers`` and assigns its ``url`` and
#: ``headers``). A release is added only once test_ws_relay.py's R287 tests
#: pass on it; the egress code's requirements leave httpcore to httpx, so this
#: check, not a pin, is what holds.
HTTPCORE_TESTED: FrozenSet[str] = frozenset({'1.0.9'})

#: The loggers httpcore 1.0.9 logs on (each module's ``logging.getLogger``),
#: with their parent. :func:`quiet_http_logs` also covers any other
#: ``httpcore.*`` logger that exists when it runs.
HTTPCORE_LOGGERS: Tuple[str, ...] = (
    'httpcore',
    'httpcore.connection',
    'httpcore.http11',
    'httpcore.http2',
    'httpcore.proxy',
    'httpcore.socks',
)

#: The one logger httpx 0.28 logs on.
HTTPX_LOGGERS: Tuple[str, ...] = ('httpx',)

#: The loggers hpack 4.2 logs on (``logging.getLogger(__name__)`` in hpack.py
#: and table.py), with their parent: ``hpack.hpack`` writes each header encoded
#: or decoded, ``hpack.table`` each one evicted.
HPACK_LOGGERS: Tuple[str, ...] = ('hpack', 'hpack.hpack', 'hpack.table')

#: The loggers grpcio 1.86's Python code logs on (``logging.getLogger(__name__)``
#: in each module, cygrpc's included), with their parent. The C core's own
#: tracing (``GRPC_TRACE``, ``GRPC_VERBOSITY``) writes to stderr, past these.
GRPC_LOGGERS: Tuple[str, ...] = (
    'grpc',
    'grpc._channel',
    'grpc._common',
    'grpc._cython.cygrpc',
    'grpc._observability',
    'grpc._plugin_wrapping',
    'grpc._server',
    'grpc._simple_stubs',
    'grpc._utilities',
    'grpc.aio._call',
    'grpc.framework.foundation.callable_util',
    'grpc.framework.foundation.logging_pool',
    'grpc.framework.foundation.stream_util',
)

#: Libraries the relays use that log on no logger today: h2 4.4 logs through
#: its ``H2Configuration``'s own logger, a ``DummyLogger`` unless one is passed
#: (httpcore's and the gRPC relay's pass none), and hyperframe 6.1, h11 0.16,
#: wsproto 1.3 and httpx_ws 0.10 import no ``logging``. Each name is held and
#: filtered all the same, so a release that starts logging on it writes nothing
#: it carries.
SILENT_LOGGERS: Tuple[str, ...] = ('h2', 'hyperframe', 'h11', 'wsproto', 'httpx_ws')

#: Each library's own logger: held at WARNING, which its children inherit, so
#: one created after setup writes nothing below WARNING either.
LIBRARY_LOGGERS: Tuple[str, ...] = ('httpx', 'httpcore', 'hpack', 'grpc', *SILENT_LOGGERS)

#: What a record of a library the filter does not read says: its logger and level are kept.
_WITHHELD = '(details withheld)'

#: httpx's one message (``_client.py``): method, URL, HTTP version, status, reason.
_HTTPX_REQUEST = 'HTTP Request: %s %s "%s %d %s"'

#: What a redacted httpx request line says: the URL's origin alone, and no reason phrase.
_HTTPX_REDACTED = 'HTTP Request: %s %s/... "%s %s" (path, query and reason withheld)'

#: An httpcore step's name, as its ``Trace`` writes it first in the message.
_HTTPCORE_STEP = re.compile(r'([a-z][a-z0-9_]*\.(?:started|complete|failed))(?=\s|$)')

#: The exception a failed step names first in its arguments: its type is kept, its text never.
_HTTPCORE_EXCEPTION = re.compile(r'\s+exception=([A-Za-z_][A-Za-z0-9_.]*)')


class UntestedHttpcore(RuntimeError):
    """The installed httpcore is not one the WebSocket relay was tested with."""


class RedactingFilter(logging.Filter):
    """
    Redact the relays' libraries' records so none carries a URL's path or query, or a header value; drop any other.

    - httpx's request line keeps its method, the URL's scheme, host and port,
      the HTTP version and the status. The path goes with the query (a url
      placement's key is a path prefix no generic rule can tell apart), the
      URL's user info with them, and the reason phrase (the upstream's own text).
    - httpcore's step keeps its name, and a failed step its exception's type;
      every argument (the request, response headers, the exception's text)
      goes. httpcore formats each message itself, so no argument can be
      redacted in place.
    - Any other record on httpx's or httpcore's loggers is dropped: one the
      filter cannot read is one it cannot vouch for.
    - A record of hpack, grpc or another library in :data:`LIBRARY_LOGGERS`
      keeps its logger and level, its text withheld: hpack's arguments are
      the headers themselves, and grpc formats an error's details into its
      message.

    The record is changed in place, so every handler and every ancestor's
    handler sees it redacted. A filter that raised would raise into the
    request being logged, so any failure drops the record instead.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """
        Redact the record in place, or drop it.

        Args:
            record: A record made on one of the libraries' loggers.

        Returns:
            True to log the redacted record, False to drop it.
        """
        try:
            name = record.name
            if name == 'httpcore' or name.startswith('httpcore.'):
                kept = _redact_httpcore(record)
            elif name == 'httpx' or name.startswith('httpx.'):
                kept = _redact_httpx(record)
            else:
                # hpack, grpc and the rest: no argument or message of theirs is read
                record.msg = _WITHHELD
                record.args = None
                kept = True
            if kept:
                # A traceback or stack would be written as it is: neither is read here
                record.exc_info = None
                record.exc_text = None
                record.stack_info = None
            return kept
        except Exception:  # noqa: BLE001 - a record that cannot be redacted is never written
            return False


def _redact_httpx(record: logging.LogRecord) -> bool:
    """
    Leave httpx's request line holding the URL's origin alone.

    Args:
        record: A record made on the ``httpx`` logger.

    Returns:
        Whether the record is kept: only httpx's request line is.
    """
    args = record.args
    if record.msg != _HTTPX_REQUEST or not isinstance(args, tuple) or len(args) != 5:
        return False
    method, url, version, status, _reason = args
    origin = _origin(url)
    if origin is None:
        return False
    record.msg = _HTTPX_REDACTED
    record.args = (str(method), origin, str(version), str(status))
    return True


def _origin(value: Any) -> Optional[str]:
    """
    A URL's scheme, host and port: no user info, path, query or fragment.

    Args:
        value: An ``httpx.URL``, or anything whose text is a URL.

    Returns:
        ``scheme://host[:port]``, or None for a value that is not an absolute URL.
    """
    try:
        url = value if isinstance(value, httpx.URL) else httpx.URL(str(value))
    except Exception:  # noqa: BLE001 - not a URL: the caller drops the record
        return None
    if not url.scheme or not url.host:
        return None
    host = f'[{url.host}]' if ':' in url.host else url.host
    port = f':{url.port}' if url.port is not None else ''
    return f'{url.scheme}://{host}{port}'


def _redact_httpcore(record: logging.LogRecord) -> bool:
    """
    Leave an httpcore step's record holding its name, and a failed step's exception type.

    Args:
        record: A record made on an ``httpcore`` logger.

    Returns:
        Whether the record is kept: only one that begins with a step's name is.
    """
    text = record.msg if isinstance(record.msg, str) else ''
    step = _HTTPCORE_STEP.match(text)
    if step is None:
        return False
    rest = text[step.end() :]
    message = step.group(1)
    failed = _HTTPCORE_EXCEPTION.match(rest) if message.endswith('.failed') else None
    if failed is not None:
        message = f'{message} exception={failed.group(1)}'
    if rest.strip():
        message = f'{message} (details withheld)'
    record.msg = message
    record.args = None
    return True


#: The one filter :func:`quiet_http_logs` puts on each logger, so starting again adds no second.
_FILTER = RedactingFilter()


def http_logger_names() -> Tuple[str, ...]:
    """
    The loggers the relays' libraries log on: the known ones, and any other under a library's name that exists now.

    The known ones are named, not found, so a library imported only later
    (hpack, under h2, on the first HTTP/2 connection) gets its logger, and
    with it the filter, before it logs.

    Returns:
        Their names, sorted.
    """
    children = tuple(f'{library}.' for library in LIBRARY_LOGGERS)
    existing = [name for name in list(logging.root.manager.loggerDict) if name.startswith(children)]
    known = (*HTTPX_LOGGERS, *HTTPCORE_LOGGERS, *HPACK_LOGGERS, *GRPC_LOGGERS, *SILENT_LOGGERS)
    return tuple(sorted({*known, *existing}))


def quiet_http_logs() -> None:
    """
    Set the relays' libraries' loggers to WARNING and redact what they log (R287 follow-up).

    Each library's logger is set, not left to the root's level, so turning
    the server's own logging up does not turn theirs up with it. The filter
    is the second lock: a logger turned to INFO or DEBUG to diagnose still
    writes no URL path or query and no header value. It goes on every
    child, since httpcore, hpack and grpc log on their children and a
    parent's filter never sees their records. Safe to call again: the
    levels are set again and the filter is never added twice.
    """
    for library in LIBRARY_LOGGERS:
        logging.getLogger(library).setLevel(logging.WARNING)
    for name in http_logger_names():
        logging.getLogger(name).addFilter(_FILTER)


def check_httpcore() -> str:
    """
    The installed httpcore's version, when it is one the WebSocket relay was tested with (R287).

    Read from the module that is imported, the one that runs, not from the
    installed metadata.

    Returns:
        The version.

    Raises:
        UntestedHttpcore: Any other version, or none to read.
    """
    version = getattr(httpcore, '__version__', None)
    if version not in HTTPCORE_TESTED:
        tested = ', '.join(sorted(HTTPCORE_TESTED))
        raise UntestedHttpcore(
            f'The egress WebSocket relay is not started: httpcore {version} is not a version it was tested with '
            f'({tested}). The relay keeps no copy of a handshake key only through httpcore internals (its trace '
            f'extension handing over the request at send_request_headers, and an assignable Request.url and '
            f'headers; R287). Install httpcore {tested}, or run test_ws_relay.py on this version and add it to '
            f'ai.egress.http_logs.HTTPCORE_TESTED.'
        )
    return version
