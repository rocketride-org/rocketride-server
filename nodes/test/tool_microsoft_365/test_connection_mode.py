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
The Microsoft 365 tools' app mode on a Microsoft 365 users connection, through a stand-in egress proxy.

The app (``service``) mode holds no tenant, client or secret: its Graph
requests go to the connection's proxy URL with the connection's label and
the engine's token and no Authorization header, on an opener that trusts
nothing from the environment. Graph's absolute links are mapped onto the
proxy; a redirect off the proxy (a download's pre-authorized host) is fetched
direct, as before the proxy, with none of the proxy's headers; the proxy's
own refusal is named in its own words and never retried. The user mode is
unchanged (the other files in this folder). The last section reads this
tree's services.*.json: the declaration and the saved-pipe conversion.

The declaration and conversion tests resolve the services through the
engine's catalog (``getServiceDefinitions``), and need an engine that knows
``credentials.when`` and the ``microsoft_users`` type.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import types
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple
from unittest import mock

import pytest

from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from nodes.core.microsoft_access import EXCEL, WORD, resolve_microsoft_access
from nodes.tool_microsoft_365 import graph_client as gc
from nodes.tool_microsoft_365.excel.IInstance import IInstance as ExcelInstance
from nodes.tool_microsoft_365.onedrive import client as odc
from nodes.tool_microsoft_365.word.IInstance import IInstance as WordInstance
from test._egress import ENGINE_TOKEN, LABEL, egress_credential

#: The repository root (this file is nodes/test/tool_microsoft_365/).
REPO = Path(__file__).resolve().parents[3]

SVC = gc.GraphService(product='OneDrive')

#: The acting user, and the connection's base on the stand-in.
UPN = 'alice@contoso.com'
BASE = '/h/microsoft_users/v1.0'

#: A pre-authorized download host, as Graph's /content redirect names one.
CDN = 'https://contoso-my.sharepoint.com/personal/alice/_layouts/15/download.aspx?UniqueId=1&tempauth=t'

#: The answer a route gives: (status, headers, body).
Answer = Tuple[int, Dict[str, str], bytes]


def _json(status: int, value: Any, **headers: str) -> Answer:
    return status, {'Content-Type': 'application/json', **headers}, json.dumps(value).encode()


class _Proxy:
    """A local HTTP server standing in for the egress proxy: records each request, answers by path."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.routes: Dict[str, Callable[[], Answer]] = {}
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def _handle(self) -> None:
                length = int(self.headers.get('content-length') or 0)
                body = self.rfile.read(length) if length else b''
                owner.requests.append(
                    {
                        'method': self.command,
                        'path': self.path,
                        'headers': {k.lower(): v for k, v in self.headers.items()},
                        'body': body,
                    }
                )
                route = owner.routes.get(self.path.split('?', 1)[0])
                status, headers, data = route() if route else _json(404, {'error': {'code': 'itemNotFound'}})
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> '_Proxy':
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    def url(self, path: str = '') -> str:
        return f'http://127.0.0.1:{self._server.server_address[1]}{path}'


@pytest.fixture
def proxy():
    with _Proxy() as stand_in:
        yield stand_in


def _auth(proxy: _Proxy) -> gc.ConnectionAuth:
    """The app mode's auth on the node's connection, as IGlobal builds it."""
    return gc.connection_auth(SVC, egress_credential(proxy.url(BASE)))


def _direct(body: bytes = b'') -> mock.MagicMock:
    """An answer from a host reached directly (the seam ``graph_client._urlopen``)."""
    m = mock.MagicMock()
    m.read.return_value = body
    m.__enter__ = lambda s: s
    m.__exit__ = lambda s, *a: False
    return m


# ==== Where a request goes, and what it carries =======================================


def test_a_request_goes_to_the_proxy_with_its_label_and_no_authorization(proxy):
    proxy.routes[f'{BASE}/users/{UPN}/drive'] = lambda: _json(200, {'id': 'd1'})

    with mock.patch.object(gc, '_urlopen') as direct:
        assert gc.request(
            SVC, _auth(proxy), 'GET', gc.user_base({'authType': 'service', 'userPrincipalName': UPN}) + '/drive'
        ) == {'id': 'd1'}

    direct.assert_not_called()  # nothing went to Graph itself
    [sent] = proxy.requests
    assert sent['path'] == f'{BASE}/users/{UPN}/drive'
    assert sent['headers'][CREDENTIAL_HEADER] == LABEL and sent['headers'][ENGINE_HEADER] == ENGINE_TOKEN
    assert 'authorization' not in sent['headers']


def test_the_app_mode_never_asks_for_a_token(proxy):
    with pytest.raises(ValueError, match='Microsoft 365 users connection'):
        _auth(proxy).token()


def test_the_environment_proxy_is_never_trusted(proxy, monkeypatch):
    # A proxy the environment names that nothing listens on: the request must not go there
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('http_proxy', 'http://127.0.0.1:9')
    monkeypatch.delenv('NO_PROXY', raising=False)
    monkeypatch.delenv('no_proxy', raising=False)
    proxy.routes[f'{BASE}/users/{UPN}/drive'] = lambda: _json(200, {'id': 'd1'})
    auth = _auth(proxy)

    assert gc.request(SVC, auth, 'GET', f'/users/{UPN}/drive') == {'id': 'd1'}
    assert len(proxy.requests) == 1
    # The opener has no proxy handler at all (an empty one replaces the default, and handles nothing)
    assert not [h for h in auth._opener.handlers if isinstance(h, urllib.request.ProxyHandler)]


# ==== Graph's links, onto the proxy ===================================================


def test_a_delta_link_is_mapped_onto_the_proxy_its_query_kept(proxy):
    path = f'/v1.0/users/{UPN}/calendarView/delta'
    proxy.routes[f'/h/microsoft_users{path}'] = lambda: _json(200, {'value': []})

    gc.request(SVC, _auth(proxy), 'GET', f'https://graph.microsoft.com{path}?$deltatoken=abc%3D')

    assert [r['path'] for r in proxy.requests] == [f'/h/microsoft_users{path}?$deltatoken=abc%3D']


def test_a_link_off_graph_is_refused_before_anything_is_sent(proxy):
    with pytest.raises(ValueError, match='non-Graph URL'):
        gc.request(SVC, _auth(proxy), 'GET', 'https://evil.example.com/v1.0/users/x/drive')
    assert proxy.requests == []


def test_excel_follows_a_next_link_through_the_proxy(proxy):
    rows = f'/v1.0/users/{UPN}/drive/root:/r.xlsx:/workbook/tables/T/rows'
    pages = iter(
        [
            _json(
                200,
                {'value': [{'values': [['a', 1]]}], '@odata.nextLink': f'https://graph.microsoft.com{rows}?$skip=1'},
            ),
            _json(200, {'value': [{'values': [['b', 2]]}]}),
        ]
    )
    proxy.routes[f'/h/microsoft_users{rows}'] = lambda: next(pages)
    inst = ExcelInstance()
    inst.IGlobal = types.SimpleNamespace(auth=_auth(proxy), cfg={'authType': 'service', 'userPrincipalName': UPN})
    inst.__dict__['_graph_access'] = resolve_microsoft_access({'access': 'readonly'}, EXCEL)
    inst.__dict__['_graph_scopes_checked'] = True

    assert inst.excel_read_table({'file': 'r.xlsx', 'table': 'T'}) == {'rows': [['a', 1], ['b', 2]]}
    assert [r['path'] for r in proxy.requests] == [f'/h/microsoft_users{rows}', f'/h/microsoft_users{rows}?$skip=1']
    assert all(r['headers'][CREDENTIAL_HEADER] == LABEL for r in proxy.requests)


# ==== Word's PDF export ===============================================================


def _word(proxy: _Proxy) -> WordInstance:
    """A Word binding in the app mode, on the stand-in, with the write tier."""
    inst = WordInstance()
    inst.IGlobal = types.SimpleNamespace(auth=_auth(proxy), cfg={'authType': 'service', 'userPrincipalName': UPN})
    inst.__dict__['_graph_access'] = resolve_microsoft_access({'access': 'write'}, WORD)
    inst.__dict__['_graph_scopes_checked'] = True
    return inst


def _export_routes(proxy: _Proxy, parent: Dict[str, Any]) -> str:
    """Route the source's PDF, its metadata (with ``parent``) and the user's own drive; return the PDF's PUT path."""
    source = f'{BASE}/users/{UPN}/drive/root:/Docs/Q3 plan.docx:'.replace(' ', '%20')
    proxy.routes[f'{source}/content'] = lambda: (200, {'Content-Type': 'application/pdf'}, b'%PDF-1.7')
    proxy.routes[source] = lambda: _json(200, {'name': 'Q3 plan.docx', 'parentReference': parent})
    proxy.routes[f'{BASE}/users/{UPN}/drive'] = lambda: _json(200, {'id': 'b!own'})
    put = f'{BASE}/users/{UPN}/drive/items/01PARENT:/Q3%20plan.pdf:/content'
    proxy.routes[put] = lambda: _json(201, {'id': 'pdf1', 'name': 'Q3 plan.pdf'})
    return put


def test_word_exports_the_pdf_by_its_folders_item_id_in_the_users_own_drive(proxy):
    parent = {'driveId': 'b!own', 'id': '01PARENT', 'path': '/drives/b!own/root:/Docs'}
    put = _export_routes(proxy, parent)

    out = _word(proxy).word_export_pdf({'file': 'Docs/Q3 plan.docx'})

    assert out == {'id': 'pdf1', 'name': 'Q3 plan.pdf'}
    # the own drive's id is asked for, and the PDF goes by the folder's item id, never by a drive id
    assert [(r['method'], r['path']) for r in proxy.requests][2:] == [
        ('GET', f'{BASE}/users/{UPN}/drive?%24select=id'),
        ('PUT', put),
    ]
    assert proxy.requests[-1]['body'] == b'%PDF-1.7'
    assert not [r for r in proxy.requests if '/drives/' in r['path']]


@pytest.mark.parametrize(
    'parent',
    [
        # a folder in another drive (a shared item's, another user's or a library's)
        {'driveId': 'b!other', 'id': '01PARENT', 'path': '/drives/b!other/root:/Finance'},
        # Graph named no drive, or no folder id
        {'id': '01PARENT', 'path': '/drive/root:/Docs'},
        {'driveId': 'b!own', 'path': '/drives/b!own/root:/Docs'},
    ],
)
def test_word_refuses_an_export_whose_folder_is_not_in_the_users_own_drive(proxy, parent):
    _export_routes(proxy, parent)

    with pytest.raises(ValueError) as raised:
        _word(proxy).word_export_pdf({'file': 'Docs/Q3 plan.docx'})

    assert str(raised.value) == (
        "word_export_pdf: this document's folder is not in the acting user's own OneDrive, and with "
        "App authentication the PDF can be saved only there. Copy the document into the acting user's "
        'OneDrive and export the copy.'
    )
    # nothing was written
    assert [r['method'] for r in proxy.requests] == ['GET', 'GET', 'GET']


# ==== Redirects =======================================================================


def test_a_download_redirect_off_the_proxy_is_fetched_direct_with_none_of_its_headers(proxy):
    content = f'{BASE}/users/{UPN}/drive/items/01ABC/content'
    proxy.routes[content] = lambda: (302, {'Location': CDN}, b'')

    with mock.patch.object(gc, '_urlopen', return_value=_direct(b'file bytes')) as direct:
        raw = gc.request(SVC, _auth(proxy), 'GET', f'/users/{UPN}/drive/items/01ABC/content', binary=True)

    assert raw == b'file bytes'
    assert len(proxy.requests) == 1
    # The download host was reached through the direct opener, as before the proxy
    [(hop,), kwargs] = direct.call_args
    assert hop.full_url == CDN and kwargs == {'timeout': 60}
    names = {name.lower() for name, _value in hop.header_items()}
    assert CREDENTIAL_HEADER not in names and ENGINE_HEADER not in names and 'authorization' not in names


def test_a_redirect_that_stays_on_the_proxy_keeps_its_headers(proxy):
    old, new = f'{BASE}/users/{UPN}/drive/items/01OLD', f'{BASE}/users/{UPN}/drive/items/01NEW'
    proxy.routes[old] = lambda: (301, {'Location': proxy.url(new)}, b'')
    proxy.routes[new] = lambda: _json(200, {'id': '01NEW'})

    with mock.patch.object(gc, '_urlopen') as direct:
        assert gc.request(SVC, _auth(proxy), 'GET', f'/users/{UPN}/drive/items/01OLD') == {'id': '01NEW'}

    direct.assert_not_called()
    assert [r['path'] for r in proxy.requests] == [old, new]
    assert proxy.requests[1]['headers'][CREDENTIAL_HEADER] == LABEL


def test_a_redirect_to_another_scheme_is_never_followed(proxy):
    proxy.routes[f'{BASE}/users/{UPN}/drive/items/01ABC/content'] = lambda: (
        302,
        {'Location': 'file:///etc/passwd'},
        b'',
    )

    with mock.patch.object(gc, '_urlopen') as direct:
        with pytest.raises(gc.GraphError, match='HTTP 302'):
            gc.request(SVC, _auth(proxy), 'GET', f'/users/{UPN}/drive/items/01ABC/content', binary=True)
    direct.assert_not_called()


def test_an_upload_sessions_chunks_go_direct_without_the_proxys_headers(proxy):
    session = 'https://contoso-my.sharepoint.com/personal/alice/_api/v2.0/drive/items/x/uploadSession?guid=g'

    with mock.patch.object(gc, '_urlopen', return_value=_direct(b'{"id": "f1"}')) as direct:
        assert odc.upload_chunk(_auth(proxy), session, b'abc', 0, 2, 3) == {'id': 'f1'}

    [(hop,), _kwargs] = direct.call_args
    assert hop.full_url == session
    assert {name.lower() for name in hop.headers} == {'content-length', 'content-range', 'content-type'}
    assert proxy.requests == []


# ==== Refusals and errors =============================================================


def test_the_proxys_refusal_is_named_in_its_own_words_and_never_retried(proxy):
    sentence = 'the Microsoft 365 users connection does not list the user mallory@contoso.com'
    proxy.routes[f'{BASE}/users/mallory@contoso.com/drive'] = lambda: _json(
        503,
        {'error': 'not_allowed', 'message': sentence},
        **{'x-rr-proxy': 'refused', 'x-rr-proxy-error': f'not_allowed: {sentence}'},
    )

    with mock.patch.object(gc._time, 'sleep') as slept:
        with pytest.raises(gc.GraphError) as raised:
            gc.request(SVC, _auth(proxy), 'GET', '/users/mallory@contoso.com/drive')

    assert str(raised.value) == f'OneDrive: the Microsoft 365 users connection refused this request: {sentence}'
    assert 'Entra app' not in str(raised.value)
    assert len(proxy.requests) == 1 and not slept.called


def test_graphs_own_error_is_sanitized_before_it_is_quoted(proxy):
    detail = 'Access denied. See https://contoso.sharepoint.com/sites/hr/secret-plan.docx'
    proxy.routes[f'{BASE}/users/{UPN}/drive'] = lambda: _json(
        403, {'error': {'code': 'accessDenied', 'message': detail}}
    )

    with pytest.raises(gc.GraphError, match='access denied') as raised:
        gc.request(SVC, _auth(proxy), 'GET', f'/users/{UPN}/drive')

    assert 'contoso.sharepoint.com' not in str(raised.value)
    assert 'accessDenied' in str(raised.value)


def test_a_network_error_never_names_the_proxys_host(proxy):
    auth = _auth(proxy)
    where = proxy.url(f'{BASE}/users/{UPN}/drive')
    failure = urllib.error.URLError(f'[Errno 111] Connection refused by rr-egress-proxy:8443 for {where}')

    with mock.patch.object(gc._time, 'sleep'), mock.patch.object(auth, 'open', side_effect=failure):
        with pytest.raises(gc.GraphError, match='network error') as raised:
            gc.request(SVC, auth, 'GET', f'/users/{UPN}/drive')

    message = str(raised.value)
    assert 'rr-egress-proxy' not in message and '127.0.0.1' not in message and '/h/microsoft_users' not in message
    assert 'Connection refused' in message


def test_the_user_modes_network_error_is_quoted_as_before():
    user = mock.MagicMock()
    user.token.return_value = 'TOK'
    failure = urllib.error.URLError('[Errno 111] Connection refused by graph.microsoft.com')

    with mock.patch.object(gc._time, 'sleep'), mock.patch.object(gc, '_urlopen', side_effect=failure):
        with pytest.raises(gc.GraphError) as raised:
            gc.request(SVC, user, 'GET', '/me/drive')

    assert str(raised.value) == (
        'OneDrive: Graph request failed (network error: <urlopen error [Errno 111] Connection refused by '
        'graph.microsoft.com>). Please retry.'
    )


# ==== The declaration and the saved pipes (this tree's services.*.json) ==============


SERVICES = ('excel', 'onedrive', 'outlook_calendar', 'outlook_mail', 'word')


def _definition(service: str) -> Dict[str, Any]:
    """This tree's services.<service>.json, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_m365', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'tool_microsoft_365' / f'services.{service}.json'
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


@pytest.mark.parametrize('service', SERVICES)
def test_the_app_mode_declares_a_microsoft_users_connection_scoped_to_its_acting_user(service):
    raw = _definition(service)
    assert raw['credentials'] == {
        'type': 'microsoft_users',
        'when': {'authType': ['service']},
        'scopes': [{'field': 'userPrincipalName'}],
    }
    legacy = raw['legacy']
    assert legacy['dropped'] == ['tenantId', 'clientId', 'clientSecret']
    warn = {rule['key']: rule for rule in legacy['warn']}
    assert set(warn) == {'tenantId', 'clientId', 'clientSecret'}
    assert '{value}' in warn['tenantId']['message'] and '{value}' in warn['clientId']['message']
    # The secret's notice is fixed: it never quotes the value
    assert warn['clientSecret']['secret'] is True and '{value}' not in warn['clientSecret']['message']
    # The user mode keeps its sign-in, as before
    assert legacy['credential'] == {'userToken': 'user.userAuth'}


def test_the_app_branch_keeps_only_the_acting_user():
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_m365', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'core' / 'services.common.microsoft.json'
    common = json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))['propertyDefinitions']
    assert common['microsoft.authType']['enum']['service']['properties'] == ['microsoft.userPrincipalName']
    assert common['microsoft.authType']['enum']['user']['properties'] == ['microsoft.userAuth']
    assert not {'microsoft.tenantId', 'microsoft.clientId', 'microsoft.clientSecret'} & set(common)


# -- Through the engine's catalog (needs credentials.when and the microsoft_users type) --


def _resolved(service: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """``(resolved schema, definition)`` of this tree's service, resolved by the engine under a test protocol."""
    from rocketlib import IJson, getServiceDefinitions

    raw = _definition(service)
    test_type = f'tool_{service}_m365_convert_test'
    custom = {**raw, 'protocol': f'{test_type}://'}
    custom.pop('icon', None)  # a custom service's icon must be inline
    try:
        listed = IJson.toDict(getServiceDefinitions([custom], True))
    except Exception as error:  # registered by an earlier test in this process
        if 'already registered' not in str(error):
            raise
        listed = IJson.toDict(getServiceDefinitions([], True))
    entry = listed['services'][test_type]
    return {key: entry[key] for key in ('properties', 'params', 'capabilities') if key in entry}, raw


def _convert(service: str, config: Dict[str, Any]):
    """Convert one component of the service: ``(result, its config as it stands)``."""
    from ai.modules.task.task_convert import convert_pipeline

    schema, raw = _resolved(service)
    provider = f'tool_{service}'
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'm_1', 'provider': provider, 'name': 'M', 'config': config}],
    }
    result = convert_pipeline(pipe, lambda name: (schema, raw) if name == provider else (None, None))
    return result, result.pipeline['components'][0]['config']


def test_the_declaration_applies_to_the_app_mode_only():
    from ai.modules.task.task_credentials import applies, credential_decl

    schema, raw = _resolved('outlook_mail')
    decl = credential_decl(raw, schema)
    assert decl.type == 'microsoft_users' and [scope.field for scope in decl.scopes] == ['userPrincipalName']
    assert decl.when == (('authType', ('service',)),)
    assert applies(decl, 'tool_outlook_mail', {'authType': 'service', 'service': {'userPrincipalName': UPN}})
    assert not applies(decl, 'tool_outlook_mail', {'authType': 'user'})


def test_an_old_app_pipe_drops_the_apps_credentials_names_them_and_keeps_its_user():
    secret = 's3cr3t-value'
    old = {
        'authType': 'service',
        'tenantId': 'contoso.onmicrosoft.com',
        'clientId': '11111111-2222-3333-4444-555555555555',
        'clientSecret': secret,
        'userPrincipalName': UPN,
    }
    result, kept = _convert('outlook_mail', old)

    assert result.errors == []
    messages = [entry['message'] for entry in result.warnings]
    assert any('contoso.onmicrosoft.com' in m and 'Microsoft 365 users connection' in m for m in messages)
    assert any('11111111-2222-3333-4444-555555555555' in m for m in messages)
    assert any('client secret' in m for m in messages)
    assert all(secret not in m for m in messages)
    flat = json.dumps(kept)
    assert 'tenantId' not in flat and 'clientId' not in flat and 'clientSecret' not in flat and secret not in flat
    assert UPN in flat


def test_a_user_mode_pipe_converts_with_no_notice_about_the_app():
    result, kept = _convert('word', {'authType': 'user'})

    assert result.errors == []
    assert not [entry for entry in result.warnings if 'Microsoft 365 users connection' in entry['message']]
    assert kept.get('authType') == 'user'
