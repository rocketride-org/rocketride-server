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
httpx's and httpcore's own log lines, kept free of the keys the proxy writes upstream (R287 follow-up).

The proxy's upstream requests (the HTTP relays, the WebSocket relay's
handshake, the token flows, a connection's Test) go out on httpx clients, and
both libraries log them:

- ``httpx`` logs ``HTTP Request: GET <full URL> "HTTP/1.1 200 OK"`` at INFO
  for every response. The URL holds a key written by a query or url placement.
- httpcore logs every step of a request at DEBUG on its child loggers
  (``httpcore.connection``, ``httpcore.http11``, ``httpcore.http2``,
  ``httpcore.proxy``, ``httpcore.socks``; its ``Trace``), each one message
  already formatted as ``<step>.<started|complete|failed> name=repr(value) ...``.
  ``receive_response_headers.complete`` carries the response's headers, which
  hold a key an upstream echoes; a ``failed`` step carries its exception,
  whose text may quote a header value (h11 quotes one it refuses).

Nothing configures them, so in the server they sit at the root's WARNING and
none of this is written; anyone turning INFO or DEBUG on to diagnose would
write keys. :func:`quiet_http_logs` sets both to WARNING and puts
:class:`RedactingFilter` on each of them and on every httpcore child, since a
logger's filter sees only the records made on that logger, never those its
children propagate to it. A record is redacted, or dropped when it is not one
the filter knows how to redact.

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
    Redact httpx's and httpcore's records so none carries a URL's path or query, or a header value; drop any other.

    - httpx's request line keeps its method, the URL's scheme, host and port,
      the HTTP version and the status. The path goes with the query (a url
      placement's key is a path prefix no generic rule can tell apart), the
      URL's user info with them, and the reason phrase (the upstream's own text).
    - httpcore's step keeps its name, and a failed step its exception's type;
      every argument (the request, response headers, the exception's text)
      goes. httpcore formats each message itself, so no argument can be
      redacted in place.
    - Any other record on these loggers is dropped: one the filter cannot
      read is one it cannot vouch for.

    The record is changed in place, so every handler and every ancestor's
    handler sees it redacted. A filter that raised would raise into the
    request being logged, so any failure drops the record instead.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """
        Redact the record in place, or drop it.

        Args:
            record: A record made on an httpx or httpcore logger.

        Returns:
            True to log the redacted record, False to drop it.
        """
        try:
            name = record.name
            if name == 'httpcore' or name.startswith('httpcore.'):
                kept = _redact_httpcore(record)
            else:
                kept = _redact_httpx(record)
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
    The loggers httpx and httpcore log on: the known ones, and any other ``httpcore.*`` or ``httpx.*`` that exists now.

    Returns:
        Their names, sorted.
    """
    existing = [name for name in list(logging.root.manager.loggerDict) if name.startswith(('httpcore.', 'httpx.'))]
    return tuple(sorted({*HTTPX_LOGGERS, *HTTPCORE_LOGGERS, *existing}))


def quiet_http_logs() -> None:
    """
    Set httpx's and httpcore's loggers to WARNING and redact what they log (R287 follow-up).

    Both are set, not left to the root's level, so turning the server's own
    logging up does not turn theirs up with it. The filter is the second
    lock: a logger turned to INFO or DEBUG to diagnose still writes no URL
    path or query and no header value. It goes on every httpcore child,
    since httpcore logs on its children and a parent's filter never sees
    their records. Safe to call again: the levels are set again and the
    filter is never added twice.
    """
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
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
