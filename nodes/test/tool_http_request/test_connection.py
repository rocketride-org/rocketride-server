# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_http_request on its connection (authMode "connection"), beside its settings path, which is unchanged.

A stand-in proxy (a local HTTP server) records what the node's real session
(``ai.egress.sdk.sdk_requests_session``) sends it. A call on the connection
goes to the proxy under the connection's URL with the label and the engine's
token and no Authorization of its own; a full URL (another origin) is refused
in the node, before anything is sent; a refusal of the proxy's own is raised
in the proxy's words. With authMode "settings" (the default) no connection is
asked for and the old path runs as on the tip (test_config_auth.py holds its
cases). The services file's declaration is pinned too.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

# Imported before the node fixture stubs ``ai``: the real session, the real refusal and the test credential
from ai.egress import sdk as egress_sdk
from ai.egress.sdk import ProxyRefused, sdk_requests_session

from test._egress import ENGINE_TOKEN, LABEL, egress_credential

#: The node's services file and the JSONC reader the lint uses.
SERVICES = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_http_request' / 'services.json'
LINT = Path(__file__).resolve().parents[3] / 'scripts' / 'lint-node-code.py'

#: The connection's path prefix at the proxy: ``/h/<type>``.
PREFIX = '/h/http'

#: The proxy's refusal: its marker header and its ``{error, message}`` body.
REFUSAL = {'error': 'request_not_allowed', 'message': 'The http credential does not allow this request'}

#: A call on the connection: the credential source the services file's credentials.when names.
CONNECTION = {'authMode': 'connection'}


class _StandInProxy:
    """A local HTTP server standing in for the egress proxy: records each request, answers with ``reply`` or a refusal."""

    def __init__(self, reply: Optional[Dict[str, Any]] = None, refuse: bool = False) -> None:
        """
        Args:
            reply: The JSON every request is answered with.
            refuse: Answer every request with the proxy's own refusal (403, ``x-rr-proxy: refused``).
        """
        self.reply = reply if reply is not None else {'ok': True}
        self.refuse = refuse
        self.requests: List[Dict[str, Any]] = []
        self._httpd: Optional[ThreadingHTTPServer] = None

    def __enter__(self) -> '_StandInProxy':
        """Start serving on a free local port."""
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                proxy.requests.append(
                    {
                        'method': self.command,
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': raw,
                    }
                )
                data = json.dumps(REFUSAL if proxy.refuse else proxy.reply).encode()
                self.send_response(403 if proxy.refuse else 200)
                self.send_header('content-type', 'application/json')
                if proxy.refuse:
                    self.send_header('x-rr-proxy', 'refused')
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _answer

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        """Stop serving."""
        self._httpd.shutdown()
        self._httpd.server_close()

    @property
    def base_url(self) -> str:
        """The connection's URL at the stand-in, as ``self.server.credential()`` names it."""
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{PREFIX}'


def _tool(iglobal, iinstance, base_url: str, cfg: Optional[dict] = None):
    """
    An instance whose call runs on the connection: the control's real session at ``base_url``.

    Args:
        iglobal: The node's IGlobal module.
        iinstance: The node's IInstance module.
        base_url: The connection's URL at the proxy.
        cfg: The call's settings; the connection source by default.

    Returns:
        The instance, its control and its session.
    """
    credential = egress_credential(base_url)
    session = sdk_requests_session(credential)
    control = types.SimpleNamespace(session=session, base_url=credential.url, connection_id='conn-1')
    instance = object.__new__(iinstance.IInstance)
    instance._http_guardrails = iglobal.IGlobal.guardrails(cfg or CONNECTION)
    instance._http_limiter = None
    instance.IGlobal = control
    return instance


# ---------------------------------------------------------------------------
# A call on the connection: what reaches the proxy
# ---------------------------------------------------------------------------


def test_a_call_on_the_connection_goes_to_the_proxy_with_no_authorization_of_its_own(node_modules):
    _http_client, iglobal, iinstance = node_modules
    with _StandInProxy(reply={'id': 1}) as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url)
        result = tool.http_request(
            {
                'url': '/users/:id',
                'method': 'GET',
                'path_params': {'id': '1'},
                'query_params': {'expand': 'teams'},
                'headers': {'Accept': 'application/json'},
            }
        )

    # the tool's result as before: the upstream's status, headers and parsed JSON
    assert result['status_code'] == 200 and result['json'] == {'id': 1}
    (sent,) = proxy.requests
    assert (sent['method'], sent['path']) == ('GET', f'{PREFIX}/users/1?expand=teams')
    # the label and the engine's token, which the hooks add; no credential of the node's own
    assert sent['headers']['x-rr-credential'] == LABEL and sent['headers']['x-rr-engine'] == ENGINE_TOKEN
    assert 'authorization' not in sent['headers'] and 'proxy-authorization' not in sent['headers']
    assert sent['headers']['accept'] == 'application/json'


def test_a_json_body_and_default_headers_reach_the_proxy_with_no_whitelist(node_modules):
    """On the connection a default header goes only to the connection's server: no pinned whitelist is asked."""
    _http_client, iglobal, iinstance = node_modules
    cfg = {**CONNECTION, 'defaultHeaders': [{'headerName': 'X-Api-Version', 'headerValue': '2'}]}
    with _StandInProxy() as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url, cfg)
        tool.http_request({'url': '/users', 'method': 'POST', 'body_json': {'name': 'ada'}})

    (sent,) = proxy.requests
    assert (sent['method'], sent['path']) == ('POST', f'{PREFIX}/users')
    assert json.loads(sent['body']) == {'name': 'ada'}
    assert sent['headers']['content-type'] == 'application/json'
    assert sent['headers']['x-api-version'] == '2'
    assert 'authorization' not in sent['headers']


def test_an_explicit_auth_none_is_allowed_on_the_connection(node_modules):
    _http_client, iglobal, iinstance = node_modules
    with _StandInProxy() as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url)
        tool.http_request({'url': '/me', 'method': 'GET', 'auth': {'type': 'none'}})

    (sent,) = proxy.requests
    assert sent['path'] == f'{PREFIX}/me' and 'authorization' not in sent['headers']


def test_a_refusal_by_the_egress_proxy_is_raised_in_the_proxys_words(node_modules):
    _http_client, iglobal, iinstance = node_modules
    with _StandInProxy(refuse=True) as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url)
        with pytest.raises(ProxyRefused) as refused:
            tool.http_request({'url': '/admin', 'method': 'DELETE'})

    assert str(refused.value) == REFUSAL['message']
    assert refused.value.code == 'request_not_allowed'
    assert len(proxy.requests) == 1


# ---------------------------------------------------------------------------
# Refused in the node, before anything is sent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'url',
    [
        'https://evil.example.com/users/1',
        'http://api.example.com/users/1',
        'HTTPS://api.example.com',
        '//evil.example.com/users/1',
        'mailto:someone@example.com',
        '/redirect?to=https://evil.example.com',
    ],
)
def test_a_url_naming_another_origin_is_refused_in_the_node(node_modules, url):
    http_client, iglobal, iinstance = node_modules
    with _StandInProxy() as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url)
        with pytest.raises(ValueError) as refused:
            tool.http_request({'url': url, 'method': 'GET'})

    assert str(refused.value) == http_client.OTHER_ORIGIN_REFUSED
    # the sentence names the rule, never the URL
    assert 'evil' not in str(refused.value)
    assert proxy.requests == []


@pytest.mark.parametrize(
    'url, path_params',
    [
        ('users/1', None),
        ('/users/../admin', None),
        ('/users/%2e%2e/admin', None),
        ('/users/1%2Fadmin', None),
        ('/users\\admin', None),
        ('/users#admin', None),
        ('/user@host/x', None),
        ('/users/:id', {'id': 'a/b'}),
    ],
)
def test_a_path_the_connection_is_never_sent_is_refused_in_the_node(node_modules, url, path_params):
    http_client, iglobal, iinstance = node_modules
    with _StandInProxy() as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url)
        with pytest.raises(ValueError) as refused:
            tool.http_request({'url': url, 'method': 'GET', 'path_params': path_params})

    assert str(refused.value) == http_client.PATH_REFUSED
    assert proxy.requests == []


@pytest.mark.parametrize(
    'extra, named',
    [
        ({'bearer_token': 't'}, 'bearer_token'),
        ({'basic_auth': {'username': 'u', 'password': 'p'}}, 'basic_auth'),
        ({'auth': {'type': 'api_key', 'api_key': {'key': 'X-Key', 'value': 'v'}}}, 'auth'),
        ({'headers': {'Authorization': 'Bearer t'}}, 'headers.Authorization'),
        ({'headers': {'Cookie': 'session=1'}}, 'headers.Cookie'),
    ],
)
def test_per_call_credentials_are_refused_on_the_connection(node_modules, extra, named):
    _http_client, iglobal, iinstance = node_modules
    with _StandInProxy() as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url)
        with pytest.raises(ValueError, match=rf'per-call credentials \({named}\) are not allowed'):
            tool.http_request({'url': '/users/1', 'method': 'GET', **extra})

    assert proxy.requests == []


def test_a_disabled_method_is_refused_on_the_connection(node_modules):
    _http_client, iglobal, iinstance = node_modules
    with _StandInProxy() as proxy:
        tool = _tool(iglobal, iinstance, proxy.base_url, {**CONNECTION, 'allowDELETE': False})
        with pytest.raises(ValueError, match='HTTP method "DELETE" is not allowed'):
            tool.http_request({'url': '/users/1', 'method': 'DELETE'})

    assert proxy.requests == []


def test_a_call_with_no_connection_session_names_the_connection(node_modules):
    _http_client, iglobal, iinstance = node_modules
    tool = object.__new__(iinstance.IInstance)
    tool._http_guardrails = iglobal.IGlobal.guardrails(CONNECTION)
    tool._http_limiter = None
    tool.IGlobal = types.SimpleNamespace(session=None, base_url='', connection_id='')

    with pytest.raises(ValueError, match='choose a connection for it'):
        tool.http_request({'url': '/users/1', 'method': 'GET'})


# ---------------------------------------------------------------------------
# The guardrails and the control
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'cfg, expected',
    [
        ({}, False),
        ({'authMode': 'settings'}, False),
        ({'authMode': 'settings', 'authType': 'bearer', 'authToken': 't'}, False),
        ({'authMode': 'Connection'}, True),
        (CONNECTION, True),
    ],
)
def test_only_the_connection_source_runs_on_the_connection(node_modules, cfg, expected):
    _http_client, iglobal, _iinstance = node_modules
    assert iglobal.IGlobal.uses_connection(cfg) is expected


def test_an_unknown_credential_source_is_refused(node_modules):
    _http_client, iglobal, _iinstance = node_modules
    with pytest.raises(ValueError, match='authMode must be settings or connection'):
        iglobal.IGlobal.uses_connection({'authMode': 'keyring'})


@pytest.mark.parametrize('auth_type', ['bearer', 'basic', 'api_key'])
def test_an_auth_type_on_the_connection_is_refused_saying_the_connection_decides(node_modules, auth_type):
    """A per-call (or stored) authType cannot switch a connection node back to its settings."""
    _http_client, iglobal, _iinstance = node_modules
    with pytest.raises(ValueError, match='credential source is its connection, which decides auth') as refused:
        iglobal.IGlobal.guardrails({**CONNECTION, 'authType': auth_type, 'authToken': 'never-read'})
    assert 'never-read' not in str(refused.value)


def test_a_whitelist_on_the_connection_is_refused_never_ignored(node_modules):
    _http_client, iglobal, _iinstance = node_modules
    cfg = {**CONNECTION, 'urlWhitelist': [{'whitelistPattern': r'^https://api\.github\.com/'}]}
    with pytest.raises(
        ValueError, match='The URL whitelist must be empty when the credential source is the connection'
    ):
        iglobal.IGlobal.guardrails(cfg)
    # blank placeholder rows are no whitelist
    assert iglobal.IGlobal.guardrails({**CONNECTION, 'urlWhitelist': [{'whitelistPattern': ' '}]}).on_connection


def test_guardrails_on_the_connection_hold_no_credential(node_modules):
    _http_client, iglobal, _iinstance = node_modules
    guardrails = iglobal.IGlobal.guardrails(CONNECTION)
    assert guardrails.on_connection is True and guardrails.config_auth is None


def test_the_limiter_of_a_call_on_the_connection_is_named_by_the_connection(node_modules, monkeypatch):
    _http_client, iglobal, iinstance = node_modules
    named: list = []
    monkeypatch.setattr(iinstance, 'StateRateLimiter', lambda state, limits, limiter: named.append(limiter))
    tool = object.__new__(iinstance.IInstance)
    tool._http_guardrails = iglobal.IGlobal.guardrails(CONNECTION)
    tool.IGlobal = types.SimpleNamespace(connection_id='conn-1')
    # The stubbed base has no state door: the instance's own attribute stands in for it
    tool.__dict__['state'] = object()

    tool._limiter()

    assert named == [iinstance.limiter_id(['connection conn-1'])]


def test_begin_global_builds_the_session_on_the_connection_and_end_global_closes_it(node_modules, monkeypatch):
    _http_client, iglobal, _iinstance = node_modules
    monkeypatch.setitem(sys.modules, 'ai.egress.sdk', egress_sdk)
    credential = egress_credential('http://127.0.0.1:7480/h/http')
    control = object.__new__(iglobal.IGlobal)
    monkeypatch.setattr(iglobal.IGlobal, 'config', dict(CONNECTION), raising=False)
    monkeypatch.setattr(iglobal.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential), raising=False)

    control.beginGlobal()

    assert control.base_url == credential.url
    assert control.connection_id == credential.url  # the test credential names no connection id
    session = control.session
    assert session is not None and session.trust_env is False
    # No key anywhere in the node: the session carries only the label and the engine's token
    assert session.auth._headers == credential.headers()
    assert set(vars(control)) <= {'session', 'base_url', 'connection_id'}

    control.endGlobal()
    assert control.session is None and control.base_url == ''


def _settings_pipe(monkeypatch, iglobal, cfg):
    """A control started on its settings: the server asks for no credential, and none may be asked for."""

    def no_credential():
        raise AssertionError('a node on its settings has no connection to ask for')

    control = object.__new__(iglobal.IGlobal)
    monkeypatch.setattr(iglobal.IGlobal, 'config', cfg, raising=False)
    monkeypatch.setattr(iglobal.IGlobal, 'server', types.SimpleNamespace(credential=no_credential), raising=False)
    control.beginGlobal()
    return control


@pytest.mark.parametrize('cfg', [{}, {'authMode': 'settings'}, {'authMode': 'settings', 'authType': 'bearer'}])
def test_begin_global_on_the_settings_asks_for_no_connection(node_modules, monkeypatch, cfg):
    _http_client, iglobal, _iinstance = node_modules
    control = _settings_pipe(monkeypatch, iglobal, cfg)
    assert control.session is None


def test_a_bearer_field_set_runs_the_old_path_unchanged(node_modules, monkeypatch):
    """Field set (authMode settings): no connection, and the request the vendor receives is the tip's."""
    http_client, iglobal, iinstance = node_modules
    cfg = {
        'authMode': 'settings',
        'authType': 'bearer',
        'authToken': 'ghp_config',
        'urlWhitelist': [{'whitelistPattern': r'^https://api\.github\.com(?:/|$)'}],
    }
    _settings_pipe(monkeypatch, iglobal, cfg)
    sent: dict = {}
    monkeypatch.setattr(http_client, '_validate_public_url', lambda url: ())
    monkeypatch.setattr(http_client, '_build_response', lambda resp, elapsed_ms: {'status_code': 200})
    monkeypatch.setattr(http_client, '_request_with_validated_addresses', lambda kwargs, addresses: sent.update(kwargs))
    tool = object.__new__(iinstance.IInstance)
    tool._http_guardrails = iglobal.IGlobal.guardrails(cfg)
    tool._http_limiter = None

    assert tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET'}) == {'status_code': 200}

    assert tool._http_guardrails.on_connection is False
    assert sent['url'] == 'https://api.github.com/user'
    assert sent['headers'] == {'Authorization': 'Bearer ghp_config'}
    assert sent['auth'] is None and sent['allow_redirects'] is False


# ---------------------------------------------------------------------------
# The declaration
# ---------------------------------------------------------------------------


def _service() -> dict:
    """The node's services file, its comments stripped as the lint strips them."""
    spec = importlib.util.spec_from_file_location('_tool_http_request_lint', LINT)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    return json.loads(lint.strip_jsonc(SERVICES.read_text(encoding='utf-8')))


def _root(service: dict, name: str) -> dict:
    """A root setting the properties list declares inline."""
    return next(p for p in service['properties'] if isinstance(p, dict) and p.get('name') == name)


def test_the_service_declares_an_http_connection_for_the_connection_source_only():
    service = _service()
    assert service['credentials'] == {'type': 'http', 'when': {'authMode': ['connection']}}
    # the key the when names: a root setting, no parameter, an enum listing every text, settings by default
    auth_mode = _root(service, 'authMode')
    assert not auth_mode.get('param') and auth_mode['default'] == 'settings'
    assert set(auth_mode['enum']) == {'settings', 'connection'}
    # it comes before authType, which it overrides in connection mode
    names = [p['name'] if isinstance(p, dict) else p for p in service['properties']]
    assert names.index('authMode') < names.index('authType')


def test_the_settings_modes_are_kept_as_they_were():
    service = _service()
    auth_type = _root(service, 'authType')
    assert auth_type['param'] is True and auth_type['tool'] is False and auth_type['default'] == 'none'
    assert set(auth_type['enum']) == {'none', 'bearer', 'basic', 'api_key'}
    definitions = service['propertyDefinitions']
    for key, env in (
        ('authToken', 'ROCKETRIDE_HTTP_REQUEST_TOKEN'),
        ('authPassword', 'ROCKETRIDE_HTTP_REQUEST_PASSWORD'),
        ('authHeaderValue', 'ROCKETRIDE_HTTP_REQUEST_APIKEY'),
    ):
        assert definitions[f'http_request.{key}']['secret'] is True
        assert definitions[f'http_request.{key}']['env'] == env
    assert 'http_request.authUsername' in definitions and 'http_request.authHeaderName' in definitions
    # nothing is dropped, warned about or refused: a pipe saved before loads as it was
    legacy = service['legacy']
    assert legacy['dropped'] == [] and 'warn' not in legacy and 'refuse' not in legacy
