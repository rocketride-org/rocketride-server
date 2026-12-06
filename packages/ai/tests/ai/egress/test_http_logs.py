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
httpx's and httpcore's own log lines carry no key the proxy writes upstream (R287 follow-up), and an untested httpcore starts no WebSocket relay (R287).

The egress service is started and stopped as the server starts it, so what
its start leaves on the loggers is what is tested; then the loggers are
turned to DEBUG, as someone diagnosing would turn them, and the relays'
own test stacks (test_http_relay.py, test_ws_relay.py) send a key in a
header, a query and a url placement over real sockets. Only names that
exist before this change are imported, so on the code before it each test fails on
its assertion: the key in httpx's request line or httpcore's response
headers, the loggers at NOTSET, the WebSocket relay installed.

HTTP/2 (the upstream client's default) adds hpack, which logs every header
it encodes or decodes: the gRPC relay's test stack (test_grpc_relay.py) is
the in-process HTTP/2 path, h2 both ways, and hpack's exact message shapes
are logged synthetically besides.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

import httpcore
import httpx
import pytest
from hpack import HeaderTuple, NeverIndexedHeaderTuple
from httpx_ws import connect_ws

import ai.egress.service as service_module
from ai.egress.label import Label
from ai.egress.service import EgressService

from . import test_grpc_relay as grpc_relay_tests
from . import test_http_relay as http_relay_tests
from . import test_ws_relay as ws_relay_tests

# The relays' own stacks, under names of their own: pytest names an imported
# fixture by the name it is bound to here
from .test_grpc_relay import stack as grpc_stack  # noqa: F401
from .test_http_relay import stack as http_stack  # noqa: F401
from .test_ws_relay import stack as ws_stack  # noqa: F401
from .types_fixture import bearer, types_of

#: The loggers httpx 0.28 and httpcore 1.0.9 log on.
KNOWN_LOGGERS = (
    'httpx',
    'httpcore',
    'httpcore.connection',
    'httpcore.http11',
    'httpcore.http2',
    'httpcore.proxy',
    'httpcore.socks',
)

#: The loggers hpack 4.2 (h2's header codec) and grpcio 1.86's Python code log
#: on, each module's ``logging.getLogger(__name__)``, with their parents.
HPACK_AND_GRPC_LOGGERS = (
    'hpack',
    'hpack.hpack',
    'hpack.table',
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

#: The relays' libraries that log on no logger today (h2 through its
#: H2Configuration's DummyLogger), held and filtered for a release that does.
SILENT_LOGGERS = ('h2', 'hyperframe', 'h11', 'wsproto', 'httpx_ws')

#: Each library's own logger, which its children inherit a level from.
LIBRARY_LOGGERS = ('httpx', 'httpcore', 'hpack', 'grpc', *SILENT_LOGGERS)

#: The WebSocket stack's probe account: its key no other account holds.
PROBE_LABEL = str(Label(ws_relay_tests.HEX, 'probe'))


def _is_http_logger(name: str) -> bool:
    """Whether a logger is one of the relays' libraries' (httpx, httpcore, hpack, grpc, ...), or one of their children."""
    return name in LIBRARY_LOGGERS or name.startswith(tuple(f'{library}.' for library in LIBRARY_LOGGERS))


def _http_loggers():
    """The loggers of the relays' libraries: the known ones and any other that exists now."""
    existing = [name for name in list(logging.root.manager.loggerDict) if _is_http_logger(name)]
    known = (*KNOWN_LOGGERS, *HPACK_AND_GRPC_LOGGERS, *SILENT_LOGGERS)
    return [logging.getLogger(name) for name in sorted({*known, *existing})]


@pytest.fixture
def pristine_loggers():
    """The loggers of the relays' libraries as a fresh process has them (no level, no filter); put back after."""
    loggers = _http_loggers()
    saved = [(logger, logger.level, list(logger.filters)) for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.NOTSET)
        logger.filters = []
    try:
        yield loggers
    finally:
        for logger, level, filters in saved:
            logger.setLevel(level)
            logger.filters = filters


def _egress_setup():
    """Start and stop an egress service as the server does: what its start sets on the loggers stays."""
    service = EgressService(
        holds=lambda engine, control: True, types=types_of(openai=bearer()), allow_private=True, workers=1
    )
    service.start()
    service.stop()


class _Capture(logging.Handler):
    """Every line of the relays' libraries as a handler on the root writes it: ``(logger, text)``."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(logging.Formatter('%(name)s %(levelname)s %(message)s'))
        self.lines = []

    def emit(self, record: logging.LogRecord) -> None:
        if not _is_http_logger(record.name):
            return
        try:
            # the message with its arguments, and any traceback, as written
            self.lines.append((record.name, self.format(record)))
        except Exception:  # noqa: BLE001 - a line that cannot be written is a test failure, not a crash
            self.lines.append((record.name, f'<unformattable {record.msg!r} {record.args!r}>'))


@pytest.fixture
def debug_logs(pristine_loggers):
    """The egress setup run, then every logger of the relays' libraries turned to DEBUG and captured at the root."""
    _egress_setup()
    for logger in pristine_loggers:
        logger.setLevel(logging.DEBUG)
    capture = _Capture()
    root = logging.getLogger()
    root.addHandler(capture)
    try:
        yield capture
    finally:
        root.removeHandler(capture)


def _leaks(capture: _Capture, key: str):
    """The captured lines holding the key, as written or percent-encoded."""
    spellings = {key, quote(key, safe=''), quote(key)}
    return [text for _, text in capture.lines if any(spelling in text for spelling in spellings)]


def _logged_upstream(capture: _Capture, origin: str) -> bool:
    """Whether httpx wrote a request line for the upstream and httpcore wrote its steps: the capture saw the traffic."""
    request_line = any(name == 'httpx' and origin in text for name, text in capture.lines)
    steps = any(name.startswith('httpcore.') for name, _ in capture.lines)
    return request_line and steps


# ==== The HTTP relay ==================================================================


@pytest.mark.parametrize(
    'path, label, key',
    [
        # a header placement, which the stand-in echoes in a response header:
        # httpcore's receive_response_headers.complete carried it
        ('/h/openai/leaky', http_relay_tests.LABEL, http_relay_tests.OPENAI_KEY),
        # a query placement (the label in the key's own slot): httpx's request line carried it
        (f'/h/pipe/echo/deals?api_token={http_relay_tests.PIPE_LABEL}', None, http_relay_tests.PIPE_KEY),
        # a url placement (/bot<key>/...): httpx's request line carried it
        ('/h/tele/sendMessage', http_relay_tests.BOT_LABEL, http_relay_tests.BOT_KEY),
    ],
    ids=['header', 'query', 'url'],
)
def test_the_http_relays_upstream_request_logs_no_key_at_debug(http_stack, debug_logs, path, label, key):  # noqa: F811
    headers = http_relay_tests._hooks(label=label) if label else {'x-rr-engine': http_relay_tests.ENGINE_TOKEN}
    response = httpx.get(f'{http_stack["proxy"]}{path}', headers=headers, timeout=10)
    assert response.status_code == 200
    assert _logged_upstream(debug_logs, http_stack['identity'].origin)
    assert _leaks(debug_logs, key) == []


# ==== The WebSocket relay =============================================================


@pytest.mark.parametrize(
    'provider, path, speaks_first',
    [('realtime', '/v1/realtime', True), ('query_key', '/v1/realtime', True), ('url_key', '/x', False)],
    ids=['header', 'query', 'url'],
)
def test_the_websocket_relays_handshake_logs_no_key_at_debug(ws_stack, debug_logs, provider, path, speaks_first):  # noqa: F811
    # The query and url cases: httpx's request line for the 101 carried the
    # connect URL. The header case: httpcore 1.0.9 writes a request as
    # <Request [b'GET']>, never its headers; it holds the line should that change
    hooks = ws_relay_tests._hooks(label=PROBE_LABEL)
    with httpx.Client() as client:
        with connect_ws(f'{ws_stack["proxy"]}/ws/{provider}{path}', client, headers=hooks) as ws:
            if speaks_first:
                ws.receive_text()
            else:
                ws.send_text('hello')
                assert ws.receive_text() == 'ack'
    # The relay connects upstream on the origin's WebSocket scheme (http -> ws), so
    # httpx's request line for the handshake names ws://, not the stack's http:// origin
    upstream = ws_stack['origin'].replace('http://', 'ws://', 1)
    assert _logged_upstream(debug_logs, upstream)
    assert _leaks(debug_logs, ws_relay_tests.PROBE_KEY) == []


# ==== HTTP/2: hpack ===================================================================


def test_an_http2_upstream_call_logs_no_key_and_no_engine_token_through_hpack_at_debug(grpc_stack, debug_logs):  # noqa: F811
    # A real HTTP/2 connection each way, in process: the gRPC relay's own h2
    # (and so hpack) faces the engine and the provider. hpack 4.2 logs each
    # header it decodes, sensitive or not: the engine's x-rr-engine token on
    # the way in, and the key the provider echoes in a trailer on the way back
    # ("Decoded HeaderTuple(name=b'x-echo', value=b'sk-REAL-grpc-key'), ...").
    with grpc_relay_tests._channel(grpc_stack['port']) as channel:
        response, _call = grpc_relay_tests._unary(channel, '/pkg.Echo/Unary', body=b'echo-key-trailer')
    assert response == b'echo:echo-key-trailer'
    # the capture saw hpack's lines at all: they are written, their text withheld
    hpack_lines = [text for name, text in debug_logs.lines if name.startswith('hpack.')]
    assert hpack_lines
    assert all(text.endswith('(details withheld)') for text in hpack_lines)
    assert _leaks(debug_logs, grpc_relay_tests.APIKEY) == []
    assert _leaks(debug_logs, grpc_relay_tests.TOKEN) == []


# ==== What the filter keeps ===========================================================

SECRET = 'sk-REAL-log-probe'  # gitleaks:allow (a fixture: the key a synthetic record carries)


@pytest.mark.parametrize(
    'logger, level, message, args',
    [
        # httpx's request line, its URL holding user info, a url prefix and a query
        (
            'httpx',
            logging.INFO,
            'HTTP Request: %s %s "%s %d %s"',
            ('GET', httpx.URL(f'https://u:{SECRET}@api.example/k{SECRET}/x?key={SECRET}'), 'HTTP/1.1', 200, SECRET),
        ),
        # any other httpx line: one the filter cannot read is dropped
        ('httpx', logging.WARNING, 'Retrying %s', (f'https://api.example/x?key={SECRET}',)),
        # a failed step whose exception quotes a header value, as h11 quotes one it refuses
        (
            'httpcore.http11',
            logging.DEBUG,
            f'send_request_headers.failed exception=LocalProtocolError("Illegal header value b\'Bearer {SECRET}\\n\'")',
            (),
        ),
        # the response's headers, holding a key the upstream echoed
        (
            'httpcore.http2',
            logging.DEBUG,
            f"receive_response_headers.complete return_value=(200, [(b'x-echo', b'{SECRET}')])",
            (),
        ),
        # a line on httpcore's parent, which is not a step
        ('httpcore', logging.WARNING, f'pool state key={SECRET}', ()),
    ],
    ids=['httpx-request-line', 'httpx-other', 'httpcore-failed', 'httpcore-headers', 'httpcore-other'],
)
def test_a_record_carrying_a_key_is_redacted_or_dropped(debug_logs, logger, level, message, args):
    logging.getLogger(logger).log(level, message, *args)
    assert _leaks(debug_logs, SECRET) == []


@pytest.mark.parametrize(
    'logger, level, message, args',
    [
        # hpack 4.2's own messages, as hpack.py and table.py write them: an encoded header not marked sensitive
        (
            'hpack.hpack',
            logging.DEBUG,
            'Adding %s=%s to the header table, sensitive:%s, huffman:%s',
            (b'x-api-key', SECRET.encode(), False, True),
        ),
        # a query placement's key in the request's :path
        (
            'hpack.hpack',
            logging.DEBUG,
            'Adding %s=%s to the header table, sensitive:%s, huffman:%s',
            (b':path', f'/v1/models?key={SECRET}'.encode(), False, True),
        ),
        # an indexed header decoded
        ('hpack.hpack', logging.DEBUG, 'Decoded %s, consumed %d', (HeaderTuple(b'x-echo', SECRET.encode()), 1)),
        # a literal decoded: a never-indexed (sensitive) one is written all the same
        (
            'hpack.hpack',
            logging.DEBUG,
            'Decoded %s, total consumed %d bytes, indexed %s',
            (NeverIndexedHeaderTuple(b'authorization', f'Bearer {SECRET}'.encode()), 40, False),
        ),
        # a raw header block, decoded or encoded without Huffman coding
        ('hpack.hpack', logging.DEBUG, 'Decoding %s', (b'\x00\x09x-api-key\x11' + SECRET.encode(),)),
        ('hpack.hpack', logging.DEBUG, 'Encoded header block to %s', (b'\x00\x09x-api-key\x11' + SECRET.encode(),)),
        # a header evicted from the dynamic table
        ('hpack.table', logging.DEBUG, 'Evicting %s: %s from the header table', (b'x-api-key', SECRET.encode())),
        # grpc's Python code formats an error's details, an upstream's status message among them
        (
            'grpc.aio._call',
            logging.DEBUG,
            'Exception while consuming the request_iterator: %s',
            (f'<AioRpcError status=UNAUTHENTICATED details="bad key {SECRET}">',),
        ),
        ('grpc._channel', logging.ERROR, 'Exception in callback %s: %s', ('cb', f"ValueError('{SECRET}')")),
        # a library that logs on no logger today, should a release start to
        ('h2', logging.DEBUG, 'Received headers %s', ([(b'x-api-key', SECRET.encode())],)),
    ],
    ids=[
        'hpack-adding',
        'hpack-adding-path',
        'hpack-decoded-indexed',
        'hpack-decoded-literal',
        'hpack-decoding',
        'hpack-encoded',
        'hpack-evicting',
        'grpc-aio',
        'grpc-channel',
        'h2',
    ],
)
def test_an_hpack_grpc_or_h2_record_keeps_its_logger_and_level_and_withholds_its_text(
    debug_logs, logger, level, message, args
):
    logging.getLogger(logger).log(level, message, *args)
    assert _leaks(debug_logs, SECRET) == []
    written = [text for _, text in debug_logs.lines]
    assert f'{logger} {logging.getLevelName(level)} (details withheld)' in written


def test_what_the_filter_keeps_says_what_happened_without_the_key(debug_logs):
    url = httpx.URL(f'https://api.example:8443/k{SECRET}/x?key={SECRET}')
    logging.getLogger('httpx').info('HTTP Request: %s %s "%s %d %s"', 'POST', url, 'HTTP/1.1', 401, 'Unauthorized')
    logging.getLogger('httpcore.connection').debug(f"connect_tcp.started host='api.example' port=8443 key={SECRET}")
    logging.getLogger('httpcore.http11').debug('send_request_headers.failed exception=WriteError(OSError(32))')
    logging.getLogger('httpcore.http11').debug('response_closed.complete')
    # each line as written; another stack's pooled connection may log beside them, so each is looked for
    written = [text for _, text in debug_logs.lines]
    for line in (
        'httpx INFO HTTP Request: POST https://api.example:8443/... "HTTP/1.1 401" (path, query and reason withheld)',
        'httpcore.connection DEBUG connect_tcp.started (details withheld)',
        'httpcore.http11 DEBUG send_request_headers.failed exception=WriteError (details withheld)',
        'httpcore.http11 DEBUG response_closed.complete',
    ):
        assert line in written
    assert _leaks(debug_logs, SECRET) == []


# ==== The setup =======================================================================


def test_the_egress_setup_holds_httpx_and_httpcore_at_warning_and_filters_every_logger_once(pristine_loggers):
    _egress_setup()
    assert logging.getLogger('httpx').level == logging.WARNING
    assert logging.getLogger('httpcore').level == logging.WARNING
    # a filter on httpcore's parent never sees its children's records: each has its own
    assert [logger.name for logger in pristine_loggers if len(logger.filters) != 1] == []
    # a second start adds no second filter
    _egress_setup()
    assert [logger.name for logger in pristine_loggers if len(logger.filters) != 1] == []


def test_the_egress_setup_holds_every_relay_librarys_logger_at_warning_and_filters_hpack_grpc_and_h2(pristine_loggers):
    _egress_setup()
    # a child inherits its library's level, so one created after setup is held too
    assert {name: logging.getLogger(name).level for name in LIBRARY_LOGGERS} == dict.fromkeys(
        LIBRARY_LOGGERS, logging.WARNING
    )
    # named, not found: hpack is imported only with h2, on the first HTTP/2
    # connection, so its loggers are filtered before they exist
    unfiltered = [
        name for name in (*HPACK_AND_GRPC_LOGGERS, *SILENT_LOGGERS) if len(logging.getLogger(name).filters) != 1
    ]
    assert unfiltered == []


def test_an_untested_httpcore_starts_no_websocket_relay_and_says_why(pristine_loggers, monkeypatch, caplog):
    # R287 relies on httpcore 1.0.9's trace extension and assignable Request
    # fields; on any other version the relay is not started, and the log says why
    monkeypatch.setattr(httpcore, '__version__', '1.1.0')
    installed = []
    monkeypatch.setattr(service_module, 'install_websocket_relay', lambda app, **kw: installed.append(kw))
    service = EgressService(
        holds=lambda engine, control: True, types=types_of(openai=bearer()), allow_private=True, workers=1
    )
    with caplog.at_level(logging.ERROR, logger='ai.egress.service'):
        service.start()
    try:
        assert installed == []
        # the HTTP relay does not rely on it, and starts
        assert service.ports['http'] > 0
        said = [r.getMessage() for r in caplog.records if r.name == 'ai.egress.service' and r.levelno == logging.ERROR]
        assert any('httpcore 1.1.0' in line and 'WebSocket relay is not started' in line for line in said)
    finally:
        service.stop()
