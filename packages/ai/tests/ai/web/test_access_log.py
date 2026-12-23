"""The request log must not carry credentials from the request target."""

import base64
import copy
import importlib.util
import logging
import logging.config
import os
import pathlib
import random
import re
import socket
import threading
import time

import pytest

from ai.web.access_log import (
    HTTP_ACCESS_TEMPLATE,
    REDACTED,
    SENSITIVE_QUERY_PARAMS,
    UVICORN_LOGGERS,
    WEBSOCKET_TEMPLATE_PREFIX,
    RequestTargetRedactor,
    install_access_log_redaction,
    is_sensitive_param,
    redact_request_target,
    redact_text,
    request_target_index,
)

# uvicorn's LOGGING_CONFIG configures these three loggers (handlers, levels, propagate).
_LOGGERS_TOUCHED_BY_UVICORN = ('uvicorn', *UVICORN_LOGGERS)


@pytest.fixture(autouse=True)
def restore_uvicorn_logging():
    """Snapshot and restore the uvicorn loggers around every test.

    The tests below install a process-global filter and some run uvicorn's dictConfig; without this,
    handlers and filters would leak into neighbouring tests and make them order-dependent.
    """
    saved = {}
    for name in _LOGGERS_TOUCHED_BY_UVICORN:
        logger = logging.getLogger(name)
        saved[name] = (list(logger.handlers), list(logger.filters), logger.level, logger.propagate, logger.disabled)
    yield
    for name, (handlers, filters, level, propagate, disabled) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.filters[:] = filters
        logger.setLevel(level)
        logger.propagate = propagate
        logger.disabled = disabled


def _remove_redactors():
    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        for f in list(logger.filters):
            if isinstance(f, RequestTargetRedactor):
                logger.removeFilter(f)


def _record(name, msg, args):
    return logging.LogRecord(name, logging.INFO, 'x', 1, msg, args, None)


ORIGIN_FORM_ARGS = ('127.0.0.1:1', 'GET', '/oauth/callback?code=SECRET&state=ST', '1.1', 302)
ABSOLUTE_FORM_ARGS = ('127.0.0.1:1', 'GET', 'http%3A//localhost/oauth/callback?code=SECRET&state=ST', '1.1', 200)
PATH_TOKEN_ARGS = ('127.0.0.1:1', 'GET', '/task/fetch/SECRET/remoteEntry.js', '1.1', 200)
UPLOAD_NONCE_ARGS = ('127.0.0.1:1', 'POST', '/mcp/upload/SECRET', '1.1', 413)
WEBSOCKET_TEMPLATES = (
    ('%s - "WebSocket %s" [accepted]', ('127.0.0.1:1', '/ws?auth=SECRET')),
    ('%s - "WebSocket %s" 403', ('127.0.0.1:1', '/ws?auth=SECRET')),
    ('%s - "WebSocket %s" %d', ('127.0.0.1:1', '/ws?auth=SECRET', 403)),
)


class TestRedactRequestTarget:
    @pytest.mark.parametrize(
        'target,expected',
        [
            # Query values
            ('/oauth/callback?code=SECRET&state=ST&x=1', '/oauth/callback?code=[redacted]&state=[redacted]&x=1'),
            (
                'http%3A//localhost/oauth/callback?code=SECRET&state=ST',
                'http%3A//localhost/oauth/callback?code=[redacted]&state=[redacted]',
            ),
            ('/mcp/?auth=SECRET', '/mcp/?auth=[redacted]'),
            ('/task/fetch?token=eyJ.abc.def', '/task/fetch?token=[redacted]'),
            (
                '/auth/vscode/google?tokens=%7B%22access_token%22%3A%22x%22%7D&state=s&scheme=vscode',
                '/auth/vscode/google?tokens=[redacted]&state=[redacted]&scheme=vscode',
            ),
            ('/cb?CODE=abc&Code=def', '/cb?CODE=[redacted]&Code=[redacted]'),
            ('/cb?%63ode=abc', '/cb?%63ode=[redacted]'),
            ('/cb?code=', '/cb?code=[redacted]'),
            ('/cb?code=a%26b=c', '/cb?code=[redacted]'),
            # Left alone
            ('/cb?code&x=1', '/cb?code&x=1'),
            ('/cb?a=1&&b=2', '/cb?a=1&&b=2'),
            ('/p?q=code', '/p?q=code'),
            ('/plain/path', '/plain/path'),
            ('/empty?', '/empty?'),
            ('*', '*'),
            # Path token, origin and absolute form
            ('/task/fetch/eyJ.abc.def/remoteEntry.js', '/task/fetch/[redacted]/remoteEntry.js'),
            ('/task/fetch/eyJ.abc.def/static/js/async/1.js', '/task/fetch/[redacted]/static/js/async/1.js'),
            (
                'http%3A//localhost:5565/task/fetch/eyJ.abc.def/remoteEntry.js',
                'http%3A//localhost:5565/task/fetch/[redacted]/remoteEntry.js',
            ),
            ('//task/fetch/eyJ.abc.def/x', '//task/fetch/[redacted]/x'),
            ('/task/fetch/eyJ.abc.def', '/task/fetch/[redacted]'),
            ('/task/fetch/eyJ.abc.def/x?token=t&a=1', '/task/fetch/[redacted]/x?token=[redacted]&a=1'),
            # Percent-encoded /task/fetch/ path variants (uvicorn logs raw_path, Starlette routes decoded)
            ('/task/%66etch/eyJ.abc.def/remoteEntry.js', '/task/%66etch/[redacted]/remoteEntry.js'),
            ('/task/fetch%2FeyJ.abc.def/remoteEntry.js', '/task/fetch%2F[redacted]/remoteEntry.js'),
            ('/%74ask/fetch/eyJ.abc.def/remoteEntry.js', '/%74ask/fetch/[redacted]/remoteEntry.js'),
            ('/task/fetch/eyJ.abc.def%2FremoteEntry.js', '/task/fetch/[redacted]%2FremoteEntry.js'),
            (
                '/%74%61%73%6b/%66%65%74%63%68%2feyJ%2Eabc%2fremoteEntry.js',
                '/%74%61%73%6b/%66%65%74%63%68%2f[redacted]%2fremoteEntry.js',
            ),
            # MCP upload nonce, origin and absolute form
            ('/mcp/upload/rAZ4j7j8j-BOhuv2P1pa', '/mcp/upload/[redacted]'),
            ('/mcp/upload/rAZ4j7j8j/', '/mcp/upload/[redacted]/'),
            (
                'http%3A//localhost:5565/mcp/upload/rAZ4j7j8j',
                'http%3A//localhost:5565/mcp/upload/[redacted]',
            ),
            ('//mcp/upload/rAZ4j7j8j', '//mcp/upload/[redacted]'),
            ('/mcp/upload/rAZ4j7j8j?auth=x&a=1', '/mcp/upload/[redacted]?auth=[redacted]&a=1'),
            # Percent-encoded /mcp/upload/ path variants
            ('/mcp/%75pload/rAZ4j7j8j', '/mcp/%75pload/[redacted]'),
            ('/mcp/upload%2FrAZ4j7j8j', '/mcp/upload%2F[redacted]'),
            ('/mcp/upload/rAZ4j7j8j%2Fx', '/mcp/upload/[redacted]%2Fx'),
            # Userinfo in an absolute-form target, plain and as h11 logs it
            ('http%3A//user%3Apass%40localhost/x?a=1', 'http%3A//[redacted]%40localhost/x?a=1'),
            ('http%3A//user:pass@host/x', 'http%3A//[redacted]@host/x'),
            ('ws%3A//user@host/x', 'ws%3A//[redacted]@host/x'),
            (
                'http%3A//u%3Ap%40h%3A5565/task/fetch/T/x?token=T&x=1',
                'http%3A//[redacted]%40h%3A5565/task/fetch/[redacted]/x?token=[redacted]&x=1',
            ),
            ('http%3A//host/a@b', 'http%3A//host/a@b'),
            ('/x@y', '/x@y'),
            # Not a path token
            ('/task/fetch', '/task/fetch'),
            ('/task/fetch/', '/task/fetch/'),
            ('/task/fetching/abc/x', '/task/fetching/abc/x'),
            ('/other/fetch/abc/x', '/other/fetch/abc/x'),
            ('/mcp/upload', '/mcp/upload'),
            ('/mcp/upload/', '/mcp/upload/'),
            ('/mcp/uploading/abc', '/mcp/uploading/abc'),
            ('/other/upload/abc', '/other/upload/abc'),
        ],
    )
    def test_table(self, target, expected):
        assert redact_request_target(target) == expected

    @pytest.mark.parametrize('name', sorted(SENSITIVE_QUERY_PARAMS))
    def test_every_sensitive_name_is_redacted_in_order(self, name):
        assert redact_request_target(f'/x?a=1&{name}=SECRET&b=2') == f'/x?a=1&{name}={REDACTED}&b=2'


class TestRequestTargetIndex:
    def test_http_access_record_has_target_at_index_2(self):
        assert request_target_index(_record('uvicorn.access', HTTP_ACCESS_TEMPLATE, ORIGIN_FORM_ARGS)) == 2

    @pytest.mark.parametrize('msg,args', WEBSOCKET_TEMPLATES)
    def test_websocket_records_have_target_at_index_1(self, msg, args):
        assert request_target_index(_record('uvicorn.error', msg, args)) == 1

    def test_http_template_with_wrong_arity_is_not_matched(self):
        assert request_target_index(_record('uvicorn.access', HTTP_ACCESS_TEMPLATE, ORIGIN_FORM_ARGS[:4])) is None

    @pytest.mark.parametrize(
        'msg,args',
        [
            ('Uvicorn running on %s://%s:%d', ('http', '127.0.0.1', 5565)),
            ('Application startup complete.', None),
            ('%(a)s', ({'a': '/x?code=1'},)),
        ],
    )
    def test_unrelated_records_are_not_matched(self, msg, args):
        assert request_target_index(_record('uvicorn.error', msg, args)) is None


class TestFilterOnRecords:
    def test_http_access_record_redacts_only_the_target(self):
        record = _record('uvicorn.access', HTTP_ACCESS_TEMPLATE, ORIGIN_FORM_ARGS)
        assert RequestTargetRedactor().filter(record) is True
        assert record.args[2] == '/oauth/callback?code=[redacted]&state=[redacted]'
        assert (record.args[0], record.args[1], record.args[3], record.args[4]) == ('127.0.0.1:1', 'GET', '1.1', 302)

    def test_http_access_record_with_absolute_form_target_is_redacted(self):
        record = _record('uvicorn.access', HTTP_ACCESS_TEMPLATE, ABSOLUTE_FORM_ARGS)
        RequestTargetRedactor().filter(record)
        assert record.args[2] == 'http%3A//localhost/oauth/callback?code=[redacted]&state=[redacted]'
        assert 'code=[redacted]' in record.getMessage() and 'SECRET' not in record.getMessage()

    def test_http_access_record_with_path_token_is_redacted(self):
        record = _record('uvicorn.access', HTTP_ACCESS_TEMPLATE, PATH_TOKEN_ARGS)
        RequestTargetRedactor().filter(record)
        assert record.args[2] == '/task/fetch/[redacted]/remoteEntry.js'
        assert 'SECRET' not in record.getMessage()

    @pytest.mark.parametrize('msg,args', WEBSOCKET_TEMPLATES)
    def test_websocket_records(self, msg, args):
        record = _record('uvicorn.error', msg, args)
        RequestTargetRedactor().filter(record)
        assert record.args[1] == '/ws?auth=[redacted]'
        assert record.args[2:] == args[2:]
        assert 'SECRET' not in record.getMessage()

    def test_websocket_record_with_path_token_is_redacted(self):
        record = _record('uvicorn.error', '%s - "WebSocket %s" 403', ('127.0.0.1:1', '/task/fetch/SECRET/x'))
        RequestTargetRedactor().filter(record)
        assert record.args[1] == '/task/fetch/[redacted]/x'

    def test_unrelated_uvicorn_error_record_is_untouched(self):
        args = ('http', '127.0.0.1', 5565)
        record = _record('uvicorn.error', 'Uvicorn running on %s://%s:%d', args)
        assert RequestTargetRedactor().filter(record) is True
        assert record.args == args

    def test_http_template_with_wrong_arity_fails_closed(self):
        record = _record('uvicorn.access', HTTP_ACCESS_TEMPLATE, ('127.0.0.1:1', 'GET', '/x?code=1', '1.1'))
        RequestTargetRedactor().filter(record)
        assert record.args == ('127.0.0.1:1', 'GET', '/x?code=[redacted]', '1.1')

    def test_dict_args_fail_closed(self):
        record = _record('uvicorn.access', '%(a)s', ({'a': '/x?code=1'},))
        RequestTargetRedactor().filter(record)
        assert record.args == {'a': '/x?code=[redacted]'}

    def test_rendered_message_has_no_secret(self):
        record = _record('uvicorn.access', HTTP_ACCESS_TEMPLATE, ORIGIN_FORM_ARGS)
        RequestTargetRedactor().filter(record)
        line = record.getMessage()
        assert 'code=[redacted]' in line and 'GET' in line and '/oauth/callback' in line and '302' in line
        assert 'SECRET' not in line

    def test_install_is_idempotent(self):
        _remove_redactors()
        install_access_log_redaction()
        install_access_log_redaction()
        for name in UVICORN_LOGGERS:
            redactors = [f for f in logging.getLogger(name).filters if isinstance(f, RequestTargetRedactor)]
            assert len(redactors) == 1, name

    def test_filter_survives_uvicorn_dict_config(self):
        uvicorn = pytest.importorskip('uvicorn')
        install_access_log_redaction()
        logging.config.dictConfig(copy.deepcopy(uvicorn.config.LOGGING_CONFIG))
        for name in UVICORN_LOGGERS:
            assert any(isinstance(f, RequestTargetRedactor) for f in logging.getLogger(name).filters), name

    @pytest.mark.parametrize(
        'args,status,target',
        [
            (ORIGIN_FORM_ARGS, '302 Found', 'code=[redacted]'),
            (ABSOLUTE_FORM_ARGS, '200 OK', 'code=[redacted]'),
            (PATH_TOKEN_ARGS, '200 OK', '/task/fetch/[redacted]/remoteEntry.js'),
            (UPLOAD_NONCE_ARGS, '413', '/mcp/upload/[redacted]'),
        ],
    )
    def test_stock_access_formatter_renders_redacted_line(self, args, status, target):
        uvicorn = pytest.importorskip('uvicorn')
        from uvicorn.logging import AccessFormatter

        record = _record('uvicorn.access', HTTP_ACCESS_TEMPLATE, args)
        RequestTargetRedactor().filter(record)
        fmt = AccessFormatter(fmt=uvicorn.config.LOGGING_CONFIG['formatters']['access']['fmt'], use_colors=False)
        rendered = fmt.format(record)
        assert target in rendered and status in rendered and 'SECRET' not in rendered, rendered

    def test_templates_match_the_installed_uvicorn_source(self):
        """Every backend that logs a request target must use a template the filter recognises.

        A uvicorn bump that changes a template, or adds a backend with a new one, fails here.
        """
        uvicorn = pytest.importorskip('uvicorn')
        protocols = pathlib.Path(uvicorn.__file__).parent / 'protocols'
        checked = set()
        for source in protocols.rglob('*_impl.py'):
            text = source.read_text(encoding='utf-8')
            if 'get_path_with_query_string(' not in text:
                continue
            template = HTTP_ACCESS_TEMPLATE if source.parent.name == 'http' else WEBSOCKET_TEMPLATE_PREFIX
            assert template in text, source
            checked.add(source.name)
        assert {'h11_impl.py', 'httptools_impl.py', 'websockets_impl.py', 'wsproto_impl.py'} <= checked


class TestFailClosed:
    """A record in any other shape on these loggers still has its credentials redacted."""

    def test_unknown_template_with_a_token_argument(self):
        record = _record('uvicorn.access', '%s %s %s', ('GET', '/x?token=SECRET&keep=1', 'later-uvicorn'))
        RequestTargetRedactor().filter(record)
        assert record.getMessage() == 'GET /x?token=[redacted]&keep=1 later-uvicorn'

    @pytest.mark.parametrize(
        'text,expected',
        [
            ('GET /x?auth=SECRET HTTP/1.1 200', 'GET /x?auth=[redacted] HTTP/1.1 200'),
            (
                'fetched http://u:SECRET@h/task/fetch/T/x?a=1 ok',
                'fetched http://[redacted]@h/task/fetch/[redacted]/x?a=1 ok',
            ),
            ('retrying with token=SECRET and x=1', 'retrying with token=[redacted] and x=1'),
            ('{"url": "http://x/y?api-key=SECRET"}', '{"url": "http://x/y?api-key=[redacted]"}'),
        ],
    )
    def test_preformatted_message(self, text, expected):
        record = _record('uvicorn.error', text, None)
        RequestTargetRedactor().filter(record)
        assert record.getMessage() == expected

    def test_bytes_and_objects_are_redacted_and_numbers_keep_their_type(self):
        class Url:
            def __str__(self):
                return 'http://h/x?jwt=SECRET'

        record = _record('uvicorn.error', '%s %s %d %.1f %s', (b'token=SECRET', Url(), 7, 0.5, None))
        RequestTargetRedactor().filter(record)
        assert record.getMessage() == "b'token=[redacted]' http://h/x?jwt=[redacted] 7 0.5 None"

    @pytest.mark.parametrize(
        'msg,args',
        [
            ('Uvicorn running on %s://%s:%d (Press CTRL+C to quit)', ('http', '127.0.0.1', 5565)),
            ('Started server process [%d]', (1234,)),
            ('Application startup complete.', None),
            ('connection open', None),
        ],
    )
    def test_ordinary_messages_are_untouched(self, msg, args):
        record = _record('uvicorn.error', msg, args)
        before = record.getMessage()
        RequestTargetRedactor().filter(record)
        assert record.getMessage() == before

    def test_installed_filter_redacts_an_unknown_record_on_the_real_logger(self):
        install_access_log_redaction()
        collector = _Collect()
        logger = logging.getLogger('uvicorn.error')
        logger.addHandler(collector)
        logger.setLevel(logging.INFO)
        logger.info('%s - "Websocket %s" new-template', '127.0.0.1:1', '/ws?auth=SECRET')
        assert [r.getMessage() for r in collector.records] == [
            '127.0.0.1:1 - "Websocket /ws?auth=[redacted]" new-template'
        ]


class TestParamNames:
    @pytest.mark.parametrize(
        'name',
        [
            'api-key',
            'API_KEY',
            'Api.Key',
            'access-token',
            'refresh-token',
            'id-token',
            'client-secret',
            'authorization',
            'Bearer',
            'jwt',
            'session',
            'session_id',
            'JSESSIONID',
            'key',
            'sig',
            'X-Amz-Signature',
            'github_token',
            'db-password',
            'aws_secret_access_key',
        ],
    )
    def test_variants_are_sensitive(self, name):
        assert is_sensitive_param(name), name
        assert redact_request_target(f'/x?{name}=SECRET&a=1') == f'/x?{name}={REDACTED}&a=1'

    def test_ordinary_params_and_paths_are_untouched(self):
        ordinary = (
            'scheme=vscode&x=1&page=2&sort_key=a&primary_key=1&keyword=k&monkey=1&tokenizer=bpe&max_tokens=5'
            '&token_type=bearer&state_name=CA&code_challenge=c&code_challenge_method=S256&client_id=i'
            '&redirect_uri=https%3A%2F%2Fh&response_type=code&scope=openid&scopes=a&org_id=o&pipe=p&error=e'
        )
        for target in (
            f'/version?{ordinary}',
            f'http%3A//localhost%3A5565/version?{ordinary}',
            '/chat/index.html',
            '/task/fetching/x',
            '/auth/vscode/google',
        ):
            assert redact_request_target(target) == target
            assert redact_text(f'GET {target} 200') == f'GET {target} 200'


def _optional_backend(name, module):
    return pytest.param(
        name,
        id=name,
        marks=pytest.mark.skipif(importlib.util.find_spec(module) is None, reason=f'{module} not installed'),
    )


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


class _LiveServer:
    """A real uvicorn server on a loopback socket, with the redactor installed as WebServer does it."""

    def __init__(self, uvicorn, app, logger, **config):
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        # loop='asyncio' keeps uvloop out of the test thread; lifespan='off' because the bare app has no
        # lifespan handler.
        self.server = uvicorn.Server(uvicorn.Config(app, log_level='info', lifespan='off', loop='asyncio', **config))
        install_access_log_redaction()
        # After Config: its dictConfig replaces the handlers of the uvicorn loggers.
        self.collector = _Collect()
        logging.getLogger(logger).addHandler(self.collector)
        self.thread = threading.Thread(target=self.server.run, kwargs={'sockets': [self.sock]}, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert self.server.started
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.sock.close()

    def request(self, payload):
        with socket.create_connection(self.sock.getsockname(), timeout=5) as conn:
            conn.sendall(payload.encode())
            while conn.recv(4096):
                pass

    def websocket_handshake(self, target):
        """Send an upgrade request, read the first reply, and drop the connection."""
        nonce = base64.b64encode(os.urandom(16)).decode()
        with socket.create_connection(self.sock.getsockname(), timeout=5) as conn:
            conn.sendall(
                f'GET {target} HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n'
                f'Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n\r\n'.encode()
            )
            assert conn.recv(4096)


class TestLiveUvicorn:
    @pytest.mark.parametrize('http', [pytest.param('h11', id='h11'), _optional_backend('httptools', 'httptools')])
    def test_access_lines_hide_credentials_in_every_target_form(self, http):
        uvicorn = pytest.importorskip('uvicorn')
        from uvicorn.logging import AccessFormatter

        seen = []

        async def app(scope, receive, send):
            seen.append((scope['path'], scope['query_string']))
            await send({'type': 'http.response.start', 'status': 200, 'headers': [(b'content-length', b'2')]})
            await send({'type': 'http.response.body', 'body': b'ok'})

        # http= pins the backend under test: 'auto' picks httptools when installed and would never
        # exercise h11's absolute-form behaviour.
        with _LiveServer(uvicorn, app, 'uvicorn.access', http=http) as live:
            for target in (
                '/oauth/callback?code=SECRET&state=ST&x=1',
                'http://localhost/oauth/callback?code=SECRET&state=ST&x=1',
                'http://user:SECRET@localhost/oauth/callback?code=SECRET&state=ST&x=1',
                '/task/fetch/SECRET/remoteEntry.js',
                'http://localhost/task/fetch/SECRET/remoteEntry.js',
            ):
                live.request(f'GET {target} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')

        # The app saw the real values every time.
        assert [query for _path, query in seen] == [b'code=SECRET&state=ST&x=1'] * 3 + [b''] * 2
        assert all('SECRET' in path for path, _query in seen[3:])

        records = live.collector.records
        lines = [r.getMessage() for r in records]
        assert len(lines) == 5, lines
        fmt = AccessFormatter(fmt=uvicorn.config.LOGGING_CONFIG['formatters']['access']['fmt'], use_colors=False)
        for record, line in zip(records, lines):
            assert 'SECRET' not in line and 'state=ST' not in line, line
            assert ' 200' in line, line
            rendered = fmt.format(record)
            assert 'SECRET' not in rendered and '200 OK' in rendered, rendered
        assert all('code=[redacted]&state=[redacted]&x=1' in line for line in lines[:3]), lines
        assert all('/task/fetch/[redacted]/remoteEntry.js' in line for line in lines[3:]), lines
        if http == 'h11':  # h11 logs the absolute form, userinfo included; httptools logs the path only
            # uvicorn before 0.55 percent-escapes the absolute form in the access line, 0.55 prints it
            # as sent; either way the userinfo is redacted (the 'SECRET' checks above cover the rest)
            escaped = 'http%3A//[redacted]%40localhost/oauth/callback'
            as_sent = 'http://[redacted]@localhost/oauth/callback'
            assert escaped in lines[2] or as_sent in lines[2], lines

    @pytest.mark.parametrize(
        'ws',
        [
            _optional_backend('websockets', 'websockets'),
            _optional_backend('websockets-sansio', 'websockets'),
            _optional_backend('wsproto', 'wsproto'),
        ],
    )
    # The `websockets` case runs uvicorn's legacy backend on purpose: a server
    # started with `--ws websockets` must hide credentials too. uvicorn and
    # the websockets package both announce that backend as deprecated; that
    # is theirs to say and nothing this test can change. When uvicorn drops
    # the backend, the case goes and these three filters with it.
    @pytest.mark.filterwarnings(
        'ignore:websockets.legacy is deprecated:DeprecationWarning',
        'ignore:The `websockets` implementation is deprecated',
        'ignore:remove second argument of ws_handler:DeprecationWarning',
    )
    def test_websocket_lines_hide_credentials(self, ws):
        uvicorn = pytest.importorskip('uvicorn')

        seen = []

        async def app(scope, receive, send):
            seen.append(scope['query_string'])
            await receive()  # websocket.connect
            if scope['path'] == '/accept':
                await send({'type': 'websocket.accept'})
            await send({'type': 'websocket.close'})  # before the accept, this is a 403

        with _LiveServer(uvicorn, app, 'uvicorn.error', http='h11', ws=ws) as live:
            for path in ('/accept', '/reject'):
                live.websocket_handshake(f'{path}?auth=SECRET&x=1')

        assert seen == [b'auth=SECRET&x=1'] * 2  # the app saw the real value both times
        lines = [r.getMessage() for r in live.collector.records if 'WebSocket' in r.getMessage()]
        assert any('/accept?auth=[redacted]&x=1" [accepted]' in line for line in lines), lines
        assert any('/reject?auth=[redacted]&x=1" 403' in line for line in lines), lines
        assert not any('SECRET' in line for line in lines), lines


# The size of the adversarial targets below: larger than any request line a
# front end forwards, so a redaction that is linear in the target finishes in
# milliseconds and one that rescans the target from every boundary does not.
_ADVERSARIAL_LENGTH = 200_000

# The ceiling for redacting one adversarial target. A linear pass takes a few
# milliseconds; the margin is for a loaded test machine.
_ADVERSARIAL_SECONDS = 1.0


def _fill(unit, length=_ADVERSARIAL_LENGTH):
    """Repeat ``unit`` until the text is at least ``length`` characters long."""
    return unit * (length // len(unit) + 1)


class TestRedactionIsLinear:
    """The filter runs on the event loop for every request line, so its cost must grow with the target, not faster."""

    @pytest.mark.parametrize(
        'target',
        [
            pytest.param('/' + _fill('a.'), id='dotted-path'),
            pytest.param('/' + _fill('a+'), id='plus-run'),
            pytest.param('/' + _fill('a-'), id='hyphen-run'),
            pytest.param('/' + _fill('%3a'), id='escaped-colons'),
            pytest.param('/' + _fill('%3a/'), id='escaped-colon-slash'),
            pytest.param('/' + _fill('@'), id='at-signs'),
            pytest.param('/' + _fill('a://'), id='empty-authorities'),
            pytest.param('http://' + _fill('a.') + '/x', id='long-authority-without-userinfo'),
            pytest.param('http://' + _fill('@') + 'host/x', id='userinfo-of-at-signs'),
            pytest.param('/' + _fill('a.') + '://' + _fill('b:'), id='long-scheme-and-authority'),
            pytest.param('/x?' + _fill('a=1&'), id='many-parameters'),
            pytest.param('/x?' + _fill('%25') + '=1', id='long-parameter-name'),
            pytest.param('/' + _fill('/task/fetch/'), id='fetch-prefixes'),
        ],
    )
    def test_adversarial_target_is_redacted_quickly(self, target):
        """Both redactors finish a 200,000-character adversarial target within the linear-time ceiling."""
        # The request-line path and the fail-closed free-text path both see attacker-chosen text
        for redact in (redact_request_target, redact_text):
            started = time.perf_counter()
            redact(target)
            elapsed = time.perf_counter() - started
            assert elapsed < _ADVERSARIAL_SECONDS, f'{redact.__name__} took {elapsed:.2f}s on {len(target)} characters'

    def test_userinfo_is_still_redacted_in_a_long_target(self):
        """A URL's userinfo is redacted after a long run of scheme characters, in the path and in the authority."""
        padding = _fill('a.')
        assert redact_request_target(f'/{padding}/http://user:SECRET@host/x') == f'/{padding}/http://{REDACTED}@host/x'
        assert redact_request_target(f'http://{padding}:SECRET@host/x') == f'http://{REDACTED}@host/x'


class TestUserinfoMatchesTheReferencePattern:
    """The userinfo scan redacts exactly what one backtracking pattern over the whole target would."""

    # The definition of what is redacted, as one regular expression. It is the
    # oracle only: on a long run of scheme characters it rescans from every
    # word boundary, which is why the module does not run it.
    _REFERENCE = re.compile(r'(?i)\b([a-z][a-z0-9+.-]*(?::|%3a)//)[^/?#\s]*(@|%40)')

    @pytest.mark.parametrize(
        'target',
        [
            'http://u:p@h/x',
            'HTTP%3A//u%3Ap%40h/x',
            'http%3a//u@a@b%40c/x',
            'a.b://u@h',
            '1a.b://u@h',
            '_a://u@h',
            '-a://u@h',
            '9://u@h',
            'x9://u@h',
            'http://u%40a.b://v@h/x',
            'http://u%40x://v@h/x',
            'a://b://c@d://e@f',
            'http://h/a@b',
            'http://h#u@x',
            'http://u @h',
            '://u@h',
            'http:/u@h',
            'http:///u@h',
            'ws%3A//%40',
            '\u017f://u@h',
            'a\u212a://u@h',
        ],
    )
    def test_named_cases(self, target):
        """Each hand-picked boundary case is redacted exactly as the reference pattern redacts it."""
        assert redact_request_target(target) == self._REFERENCE.sub(rf'\g<1>{REDACTED}\g<2>', target)

    def test_generated_targets(self):
        """Twenty thousand seeded random short targets are each redacted exactly as the reference pattern does."""
        # Short targets over the characters the pattern distinguishes, so every pairing of
        # boundary, scheme character, separator and userinfo marker turns up many times
        pieces = ('a', 'B', '9', '_', '.', '+', '-', ':', '/', '//', '://', '%3a//', '%3A//', '@', '%40', '%', '#', ' ')
        rng = random.Random(20260)
        for _ in range(20_000):
            target = ''.join(rng.choice(pieces) for _ in range(rng.randint(1, 14)))
            assert redact_request_target(target) == self._REFERENCE.sub(rf'\g<1>{REDACTED}\g<2>', target), target
