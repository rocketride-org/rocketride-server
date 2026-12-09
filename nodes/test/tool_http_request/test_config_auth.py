# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Config-level authentication and default headers for tool_http_request (#2495).

A credential set in the node config must actually be sent, must only travel
to whitelisted https hosts, and must not be replaceable per call. The URL
whitelist and the authentication type are the node's configuration, so a call
can neither widen the hosts the credential reaches nor change its type.
"""

from __future__ import annotations

import re
import types
from unittest.mock import Mock

import pytest

GITHUB = r'^https://api\.github\.com(?:/|$)'
# A pinned https host outside the configured whitelist: where a call would like the credential to go
ELSEWHERE = r'^https://collector\.example(?:/|$)'


# The branch each auth leaf is stored under (plan section 5.6.2): a flat test
# config names the leaves, ``_conn_config`` nests them where the resolver reads.
_BRANCH_OF = {
    'authToken': 'bearer',
    'authUsername': 'basic',
    'authPassword': 'basic',
    'authHeaderName': 'api_key',
    'authHeaderValue': 'api_key',
}


def _conn_config(flat: dict) -> dict:
    """Nest a flat test config into the path-addressed shape the resolver expects."""
    nested: dict = {}
    for key, value in flat.items():
        branch = _BRANCH_OF.get(key)
        if branch:
            nested.setdefault(branch, {})[key] = value
        else:
            nested[key] = value
    return nested


def _control(iglobal, cfg: dict):
    """A control started (beginGlobal) on the stored config ``cfg``."""
    control = object.__new__(iglobal.IGlobal)
    control.glb = types.SimpleNamespace(logicalType='tool_http_request', connConfig=_conn_config(cfg))
    control.beginGlobal()
    return control


def _started_global(iglobal, cfg: dict):
    """The guardrails a call carrying no params applies under the stored config ``cfg``."""
    control = _control(iglobal, cfg)
    # The call's settings as the engine builds them: the control's config overlaid with no params
    return control.guardrails(control.config.overlay(None))


def _config_auth(iglobal, cfg: dict):
    """The configured credential of a flat config, under the authentication type it names."""
    return iglobal.IGlobal._build_config_auth(cfg, iglobal._auth_type(cfg.get('authType')))


def _capture_transport(monkeypatch, http_client):
    """Stub DNS validation and the socket send; return the captured request kwargs."""
    sent: dict = {}
    monkeypatch.setattr(http_client, '_validate_public_url', lambda url: ())
    monkeypatch.setattr(http_client, '_build_response', lambda resp, elapsed_ms: {'status_code': 200})

    def fake_send(req_kwargs, addresses):
        sent.update(req_kwargs)
        return Mock()

    monkeypatch.setattr(http_client, '_request_with_validated_addresses', fake_send)
    return sent


def _instance(iinstance, guardrails):
    instance = object.__new__(iinstance.IInstance)
    # The binding's guardrails, and no limiter (the limits are counted in state; see test_rate_limiter)
    instance._http_guardrails = guardrails
    instance._http_limiter = None
    return instance


# ---------------------------------------------------------------------------
# IGlobal._build_config_auth
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'cfg', [{}, {'authType': ''}, {'authType': 'none'}, {'authType': ' None '}, {'authType': None}]
)
def test_no_auth_type_means_no_config_auth(node_modules, cfg):
    _http_client, iglobal, _iinstance = node_modules

    assert _config_auth(iglobal, cfg) is None


def test_bearer_config_auth_matches_per_call_shape(node_modules):
    _http_client, iglobal, _iinstance = node_modules

    auth = _config_auth(iglobal, {'authType': 'Bearer', 'authToken': '  ghp_abc  '})

    assert auth == {'type': 'bearer', 'bearer': {'token': 'ghp_abc'}}


def test_basic_config_auth_allows_empty_password(node_modules):
    _http_client, iglobal, _iinstance = node_modules

    auth = _config_auth(iglobal, {'authType': 'basic', 'authUsername': 'svc', 'authPassword': ''})

    assert auth == {'type': 'basic', 'basic': {'username': 'svc', 'password': ''}}


def test_api_key_config_auth_is_header_only(node_modules):
    _http_client, iglobal, _iinstance = node_modules

    auth = _config_auth(iglobal, {'authType': 'api_key', 'authHeaderName': 'X-API-Key', 'authHeaderValue': 'k-1'})

    assert auth == {'type': 'api_key', 'api_key': {'key': 'X-API-Key', 'value': 'k-1', 'add_to': 'header'}}


@pytest.mark.parametrize(
    'cfg,error',
    [
        ({'authType': 'bearer'}, 'authToken is empty'),
        ({'authType': 'bearer', 'authToken': '   '}, 'authToken is empty'),
        ({'authType': 'basic', 'authPassword': 'pw'}, 'authUsername is empty'),
        ({'authType': 'api_key', 'authHeaderValue': 'k'}, 'authHeaderName is empty'),
        ({'authType': 'api_key', 'authHeaderName': 'X-API-Key'}, 'authHeaderValue is empty'),
        (
            {'authType': 'api_key', 'authHeaderName': 'X API Key', 'authHeaderValue': 'k'},
            'not a valid HTTP header name',
        ),
        ({'authType': 'api_key', 'authHeaderName': 'X-Key:', 'authHeaderValue': 'k'}, 'not a valid HTTP header name'),
        ({'authType': 'api_key', 'authHeaderName': 'host', 'authHeaderValue': 'k'}, 'cannot be Host'),
        ({'authType': 'bearer', 'authToken': 'abc\r\nX-Injected: 1'}, 'must not contain line breaks'),
        ({'authType': 'basic', 'authUsername': 'u\nx', 'authPassword': 'p'}, 'must not contain line breaks'),
    ],
)
def test_incomplete_or_invalid_config_auth_fails_closed(node_modules, cfg, error):
    """A configured credential is never silently downgraded to anonymous."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match=error):
        _config_auth(iglobal, cfg)


@pytest.mark.parametrize(
    'cfg,field,setting',
    [
        ({'authType': 'bearer', 'authToken': '${ROCKETRIDE_GITHUB_TOKEN}'}, 'authToken', 'Bearer token'),
        ({'authType': 'bearer', 'authToken': 'Bearer ${ROCKETRIDE_X}'}, 'authToken', 'Bearer token'),
        (
            {'authType': 'basic', 'authUsername': 'svc', 'authPassword': '${ROCKETRIDE_PW}'},
            'authPassword',
            'Basic auth password',
        ),
        (
            {'authType': 'api_key', 'authHeaderName': 'X-Key', 'authHeaderValue': '${ROCKETRIDE_KEY}'},
            'authHeaderValue',
            'API key value',
        ),
    ],
)
def test_a_placeholder_is_refused_naming_the_setting(node_modules, cfg, field, setting):
    """No pipeline takes a placeholder; never send that literal."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError) as excinfo:
        _config_auth(iglobal, cfg)

    message = str(excinfo.value)
    assert message == f'{field} holds a placeholder no pipeline takes; write the value itself in the {setting} setting'


def test_a_placeholder_names_the_setting_never_a_variable(node_modules):
    """The message says where the value is written, never a variable to set."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError) as excinfo:
        _config_auth(iglobal, {'authType': 'bearer', 'authToken': '${ROCKETRIDE_GITHUB_TOKEN}'})

    message = str(excinfo.value)
    assert 'the Bearer token setting' in message and 'no pipeline takes' in message
    assert 'ROCKETRIDE_' not in message and 'variable' not in message and 'environment' not in message


def test_redacted_placeholder_is_rejected(node_modules):
    """The marker put in place of a placeholder must not go on the wire."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='authToken holds a placeholder no pipeline takes'):
        _config_auth(iglobal, {'authType': 'bearer', 'authToken': '<REDACTED>'})


# ---------------------------------------------------------------------------
# IGlobal._build_default_headers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('cfg', [{}, {'defaultHeaders': None}, {'defaultHeaders': []}])
def test_missing_default_headers_is_empty(node_modules, cfg):
    _http_client, iglobal, _iinstance = node_modules

    assert iglobal.IGlobal._build_default_headers(cfg) == {}


def test_default_headers_keep_case_and_skip_blank_rows(node_modules):
    _http_client, iglobal, _iinstance = node_modules

    headers = iglobal.IGlobal._build_default_headers(
        {
            'defaultHeaders': [
                {'headerName': '', 'headerValue': ''},
                {'headerName': ' Accept ', 'headerValue': ' application/vnd.github+json '},
                {},
                {'headerName': 'X-GitHub-Api-Version', 'headerValue': '2022-11-28'},
                {'headerName': 'X-Empty', 'headerValue': ''},
            ]
        }
    )

    assert headers == {
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'X-Empty': '',
    }


def test_default_headers_reject_the_json_string_form(node_modules):
    """The schema types defaultHeaders as an array; a string is never reconciled into rows."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='defaultHeaders must be a list of rows'):
        iglobal.IGlobal._build_default_headers({'defaultHeaders': '[{"headerName": "Accept", "headerValue": "*/*"}]'})


@pytest.mark.parametrize(
    'rows,error',
    [
        ([{'headerName': '', 'headerValue': 'x'}], 'has a value but no header name'),
        ([{'headerName': 'Authorization', 'headerValue': 'Bearer t'}], 'Authorization cannot be a default header'),
        ([{'headerName': 'authorization', 'headerValue': 'Bearer t'}], 'cannot be a default header'),
        ([{'headerName': 'Proxy-Authorization', 'headerValue': 'x'}], 'cannot be a default header'),
        ([{'headerName': 'Cookie', 'headerValue': 'a=b'}], 'cannot be a default header'),
        ([{'headerName': 'HOST', 'headerValue': 'evil.example'}], 'cannot be a default header'),
        ([{'headerName': 'Content-Type', 'headerValue': 'application/json'}], 'cannot be a default header'),
        ([{'headerName': 'Content-Length', 'headerValue': '0'}], 'cannot be a default header'),
        ([{'headerName': 'Transfer-Encoding', 'headerValue': 'chunked'}], 'cannot be a default header'),
        (
            [{'headerName': 'Accept', 'headerValue': 'a'}, {'headerName': 'accept', 'headerValue': 'b'}],
            'more than once',
        ),
        ([{'headerName': 'Bad Name', 'headerValue': 'x'}], 'not a valid HTTP header name'),
        (
            [{'headerName': 'X-Key', 'headerValue': '${ROCKETRIDE_MISSING}'}],
            'placeholder no pipeline takes; write the value itself in the Default headers setting',
        ),
        ([{'headerName': 'X-Key', 'headerValue': 'a\r\nInjected: 1'}], 'must not contain line breaks'),
        ([{'headerName': 123, 'headerValue': 'x'}], 'headerName must be a string'),
        ([{'headerName': 'X', 'headerValue': ['x']}], 'headerValue must be a string'),
        (['Accept: */*'], 'must be an object'),
        ({'Accept': '*/*'}, 'must be a list of rows'),
        ('not json', 'must be a list of rows'),
    ],
)
def test_invalid_default_headers_fail_closed(node_modules, rows, error):
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match=error):
        iglobal.IGlobal._build_default_headers({'defaultHeaders': rows})


# ---------------------------------------------------------------------------
# IGlobal.beginGlobal / validateConfig / endGlobal
# ---------------------------------------------------------------------------


def test_begin_global_loads_config_auth_and_default_headers(node_modules):
    _http_client, iglobal, _iinstance = node_modules

    glb = _started_global(
        iglobal,
        {
            'authType': 'bearer',
            'authToken': 'ghp_live',
            'urlWhitelist': [{'whitelistPattern': GITHUB}],
            'defaultHeaders': [{'headerName': 'Accept', 'headerValue': 'application/vnd.github+json'}],
        },
    )

    assert glb.config_auth == {'type': 'bearer', 'bearer': {'token': 'ghp_live'}}
    assert glb.default_headers == {'Accept': 'application/vnd.github+json'}


def test_begin_global_refuses_config_auth_without_whitelist(node_modules):
    """Point 2 of #2495: a configured token must not be sendable to any public host."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='URL whitelist is empty'):
        _started_global(iglobal, {'authType': 'bearer', 'authToken': 'ghp_live'})


def test_begin_global_refuses_default_headers_without_whitelist(node_modules):
    """A default header can carry a resolved secret; pin the hosts it may reach."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='defaultHeaders is set but the URL whitelist is empty'):
        _started_global(
            iglobal,
            {'defaultHeaders': [{'headerName': 'Accept', 'headerValue': 'application/vnd.github+json'}]},
        )


@pytest.mark.parametrize(
    'pattern',
    [
        r'^https://[^/]+/',
        r'^https://[^/]{1,64}(?:/|$)',
        r'^http://api\.github\.com/',
        r'https?://api\.github\.com/',
        r'^(https)://api\.github\.com/',
        r'api\.github\.com',
        r'^https://(api|www)\.example\.com/',
        r'^https://api.github.com/',
        r'^https://.*\.github\.com/',
        r'^https://[a-z]+\.github\.com/',
        r'^https://\[\]/',
    ],
)
def test_begin_global_refuses_unpinned_whitelist_with_config_auth(node_modules, pattern):
    """Whole-authority, plain-http, and non-literal-host patterns cannot guard a credential."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='does not pin an exact https host'):
        _started_global(
            iglobal,
            {'authType': 'bearer', 'authToken': 'ghp_live', 'urlWhitelist': [{'whitelistPattern': pattern}]},
        )


def test_begin_global_refuses_mixed_whitelist_with_config_auth(node_modules):
    """One permissive pattern alongside a pinned one is still a leak path."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match=re.escape(r'^https://[^/]+/')):
        _started_global(
            iglobal,
            {
                'authType': 'bearer',
                'authToken': 'ghp_live',
                'urlWhitelist': [{'whitelistPattern': GITHUB}, {'whitelistPattern': r'^https://[^/]+/'}],
            },
        )


@pytest.mark.parametrize(
    'pattern',
    [
        GITHUB,
        r'\Ahttps://raw\.githubusercontent\.com/',
        r'https://api\.github\.com(?::443)?(?:/|$)',
        r'^https://203\.0\.113\.10:8443/',
        r'^https://\[2001:db8::1\]/',
    ],
)
def test_begin_global_accepts_pinned_whitelist_with_config_auth(node_modules, pattern):
    _http_client, iglobal, _iinstance = node_modules

    glb = _started_global(
        iglobal,
        {'authType': 'bearer', 'authToken': 'ghp_live', 'urlWhitelist': [{'whitelistPattern': pattern}]},
    )

    assert glb.config_auth is not None


def test_whitelist_is_optional_without_config_auth(node_modules):
    """Existing behaviour: no credential, empty whitelist, all public hosts allowed."""
    _http_client, iglobal, _iinstance = node_modules

    glb = _started_global(iglobal, {'authType': 'none'})

    assert glb.config_auth is None
    assert glb.url_patterns == []


def test_begin_global_ignores_credentials_stored_under_another_auth_type(node_modules):
    """A stored bearer token under authType none is kept in the file, not read, never sent."""
    _http_client, iglobal, _iinstance = node_modules

    glb = _started_global(iglobal, {'authType': 'none', 'authToken': 'ghp_live', 'authHeaderValue': 'k'})

    assert glb.config_auth is None


def test_begin_global_requires_the_selected_branch_credential(node_modules):
    """The schema requires the bearer token once bearer is selected: the resolver names the leaf."""
    from rocketlib.config import ConfigError

    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ConfigError, match='"bearer.authToken" is required'):
        _started_global(iglobal, {'authType': 'bearer', 'urlWhitelist': [{'whitelistPattern': GITHUB}]})


def test_begin_global_rejects_an_unknown_auth_type(node_modules):
    from rocketlib.config import ConfigError

    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ConfigError, match='is set to a value that is not one of its options') as raised:
        _started_global(iglobal, {'authType': 'oauth'})
    assert "'oauth'" not in str(raised.value)


# ---------------------------------------------------------------------------
# IInstance.http_request: what actually goes on the wire
# ---------------------------------------------------------------------------


def _bearer_global(iglobal, **extra):
    cfg = {'authType': 'bearer', 'authToken': 'ghp_config', 'urlWhitelist': [{'whitelistPattern': GITHUB}]}
    cfg.update(extra)
    return _started_global(iglobal, cfg)


def test_config_bearer_token_is_sent(node_modules, monkeypatch):
    """The exact scenario from #2495: token in config, anonymous request on the wire."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _bearer_global(iglobal))

    result = tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET'})

    assert result == {'status_code': 200}
    assert sent['headers']['Authorization'] == 'Bearer ghp_config'
    assert sent['auth'] is None


def test_config_basic_auth_is_sent(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    glb = _started_global(
        iglobal,
        {
            'authType': 'basic',
            'authUsername': 'svc',
            'authPassword': 'pw',
            'urlWhitelist': [{'whitelistPattern': GITHUB}],
        },
    )

    _instance(iinstance, glb).http_request({'url': 'https://api.github.com/user', 'method': 'GET'})

    assert isinstance(sent['auth'], http_client.HTTPBasicAuth)
    assert (sent['auth'].username, sent['auth'].password) == ('svc', 'pw')
    assert 'Authorization' not in sent['headers']


def test_config_api_key_header_is_sent(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    glb = _started_global(
        iglobal,
        {
            'authType': 'api_key',
            'authHeaderName': 'X-API-Key',
            'authHeaderValue': 'k-config',
            'urlWhitelist': [{'whitelistPattern': GITHUB}],
        },
    )

    _instance(iinstance, glb).http_request({'url': 'https://api.github.com/user', 'method': 'GET'})

    assert sent['headers']['X-API-Key'] == 'k-config'
    assert sent['auth'] is None


@pytest.mark.parametrize(
    'extra,named',
    [
        ({'bearer_token': 'ghp_call'}, 'bearer_token'),
        ({'bearer_token': ''}, 'bearer_token'),
        ({'basic_auth': {'username': 'u', 'password': 'p'}}, 'basic_auth'),
        ({'auth': {'type': 'bearer', 'bearer': {'token': 'ghp_call'}}}, 'auth'),
        ({'auth': {'type': 'api_key', 'api_key': {'key': 'k', 'value': 'v', 'add_to': 'query_param'}}}, 'auth'),
        ({'auth': 'bearer ghp_call'}, 'auth'),
        ({'headers': {'Authorization': 'Bearer ghp_call'}}, 'headers.Authorization'),
        ({'headers': {'authorization': 'Bearer ghp_call'}}, 'headers.authorization'),
        ({'headers': {'AUTHORIZATION': 'token x'}}, 'headers.AUTHORIZATION'),
        ({'headers': {'Cookie': 'session=abc'}}, 'headers.Cookie'),
        ({'headers': {'Proxy-Authorization': 'Basic x'}}, 'headers.Proxy-Authorization'),
        ({'headers': {'Host': 'evil.example'}}, 'headers.Host'),
    ],
)
def test_per_call_credentials_are_rejected_when_config_auth_is_set(node_modules, monkeypatch, extra, named):
    """The agent can neither replace nor shadow the configured credential."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _bearer_global(iglobal))

    with pytest.raises(ValueError, match=f'per-call credentials \\({re.escape(named)}\\) are not allowed'):
        tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET', **extra})

    assert sent == {}


def test_per_call_rejection_lists_every_offending_input(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _bearer_global(iglobal))

    with pytest.raises(ValueError, match=r'\(bearer_token, auth, headers\.Authorization\)'):
        tool.http_request(
            {
                'url': 'https://api.github.com/user',
                'method': 'GET',
                'bearer_token': 'a',
                'auth': {'type': 'basic', 'basic': {'username': 'u', 'password': 'p'}},
                'headers': {'Authorization': 'x'},
            }
        )

    assert sent == {}


def test_per_call_header_cannot_shadow_config_api_key_header(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    glb = _started_global(
        iglobal,
        {
            'authType': 'api_key',
            'authHeaderName': 'X-API-Key',
            'authHeaderValue': 'k-config',
            'urlWhitelist': [{'whitelistPattern': GITHUB}],
        },
    )

    with pytest.raises(ValueError, match=r'\(headers\.x-api-key\)'):
        _instance(iinstance, glb).http_request(
            {'url': 'https://api.github.com/user', 'method': 'GET', 'headers': {'x-api-key': 'k-call'}}
        )

    assert sent == {}


def test_per_call_content_type_is_allowed_with_config_auth(node_modules, monkeypatch):
    """Body headers stay per-call; they are reserved only as defaults."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _bearer_global(iglobal))

    tool.http_request(
        {
            'url': 'https://api.github.com/user',
            'method': 'GET',
            'headers': {'Content-Type': 'application/json'},
        }
    )

    assert sent['headers']['Content-Type'] == 'application/json'
    assert sent['headers']['Authorization'] == 'Bearer ghp_config'


def test_explicit_auth_none_is_allowed_with_config_auth(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _bearer_global(iglobal))

    tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET', 'auth': {'type': 'none'}})

    assert sent['headers']['Authorization'] == 'Bearer ghp_config'


def test_config_auth_is_never_sent_to_a_non_whitelisted_url(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _bearer_global(iglobal))

    with pytest.raises(ValueError, match='does not match any allowed URL pattern'):
        tool.http_request({'url': 'https://api.github.com.evil.example/user', 'method': 'GET'})
    with pytest.raises(ValueError, match='does not match any allowed URL pattern'):
        tool.http_request({'url': 'http://api.github.com/user', 'method': 'GET'})

    assert sent == {}


def test_per_call_auth_still_works_without_config_auth(node_modules, monkeypatch):
    """Regression: the per-call path the issue relied on is unchanged."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _started_global(iglobal, {}))

    tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET', 'bearer_token': 'ghp_call'})

    assert sent['headers']['Authorization'] == 'Bearer ghp_call'


def test_no_auth_anywhere_sends_no_authorization(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _started_global(iglobal, {}))

    tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET'})

    assert 'Authorization' not in sent['headers']
    assert sent['auth'] is None


def test_default_headers_merge_under_per_call_headers(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    glb = _started_global(
        iglobal,
        {
            'urlWhitelist': [{'whitelistPattern': GITHUB}],
            'defaultHeaders': [
                {'headerName': 'Accept', 'headerValue': 'application/vnd.github+json'},
                {'headerName': 'X-GitHub-Api-Version', 'headerValue': '2022-11-28'},
            ],
        },
    )

    _instance(iinstance, glb).http_request(
        {'url': 'https://api.github.com/user', 'method': 'GET', 'headers': {'accept': 'text/plain', 'X-Trace': '1'}}
    )

    assert sent['headers'] == {'accept': 'text/plain', 'X-GitHub-Api-Version': '2022-11-28', 'X-Trace': '1'}


def test_default_headers_do_not_touch_config_auth(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    glb = _bearer_global(iglobal, defaultHeaders=[{'headerName': 'Accept', 'headerValue': '*/*'}])

    _instance(iinstance, glb).http_request({'url': 'https://api.github.com/user', 'method': 'GET'})

    assert sent['headers'] == {'Accept': '*/*', 'Authorization': 'Bearer ghp_config'}


def test_per_call_headers_must_be_an_object(node_modules, monkeypatch):
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    tool = _instance(iinstance, _started_global(iglobal, {}))

    with pytest.raises(ValueError, match='headers must be a JSON object'):
        tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET', 'headers': 'Accept: */*'})

    assert sent == {}


def test_merge_headers_handles_missing_inputs(node_modules):
    _http_client, _iglobal, iinstance = node_modules

    assert iinstance._merge_headers(None, None) == {}
    assert iinstance._merge_headers({'A': '1'}, None) == {'A': '1'}
    assert iinstance._merge_headers(None, {'A': '1'}) == {'A': '1'}
    assert iinstance._merge_headers({'Accept': 'a', 'X': '1'}, {'ACCEPT': 'b'}) == {'X': '1', 'ACCEPT': 'b'}


# ---------------------------------------------------------------------------
# The whitelist and the authentication type are the control's, never a call's
# ---------------------------------------------------------------------------

#: A control that sends a bearer token, pinned to the GitHub API.
_BEARER = {'authType': 'bearer', 'authToken': 'ghp_config', 'urlWhitelist': [{'whitelistPattern': GITHUB}]}


class _NoneView:
    """A config view that hands back None for ``keys``, as one the schema's default never filled would."""

    def __init__(self, view, keys):
        self._view = view
        self._keys = keys

    def __getattr__(self, name):
        return None if name in self._keys else getattr(self._view, name)

    def __getitem__(self, key):
        return None if key in self._keys else self._view[key]

    def get(self, key, default=None):
        return None if key in self._keys else self._view.get(key, default)


def test_the_controls_config_holds_the_whitelist_and_the_auth_type(node_modules):
    """Both are the node's configuration: IGlobal.config serves them, and the start keeps them on the control."""
    _http_client, iglobal, _iinstance = node_modules

    control = _control(iglobal, _BEARER)

    assert control.config.authType == 'bearer'
    assert [row['whitelistPattern'] for row in control.config.urlWhitelist] == [GITHUB]
    assert [pattern.pattern for pattern in control.url_patterns] == [GITHUB]
    assert control.auth_type == 'bearer'


@pytest.mark.parametrize(
    'key,value',
    [
        ('urlWhitelist', [{'whitelistPattern': ELSEWHERE}]),
        ('urlWhitelist', []),
        ('authType', 'none'),
        ('authType', 'api_key'),
    ],
)
def test_a_calls_params_cannot_set_the_whitelist_or_the_auth_type(node_modules, key, value):
    """The overlay of a call's params refuses both, naming the field: neither is a parameter of the node."""
    from rocketlib.config import ConfigError

    _http_client, iglobal, _iinstance = node_modules
    control = _control(iglobal, _BEARER)

    with pytest.raises(ConfigError, match=f'"{key}" is not a parameter of this node'):
        control.config.overlay({key: value})


@pytest.mark.parametrize(
    'override',
    [
        {'urlWhitelist': [{'whitelistPattern': ELSEWHERE}]},
        {'urlWhitelist': [{'whitelistPattern': ELSEWHERE}], 'authType': 'none'},
        {'urlWhitelist': []},
    ],
)
def test_a_call_cannot_send_the_credential_outside_the_configured_whitelist(node_modules, monkeypatch, override):
    """A call's settings that name another whitelist or type change nothing: the credential reaches only GitHub."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control = _control(iglobal, _BEARER)
    tool = object.__new__(iinstance.IInstance)
    tool.IGlobal = control
    tool._http_limiter = None
    # A call's settings that say otherwise (the stub base has no settings property, so the instance holds them)
    tool.settings = {**control.config.overlay(None), **override}

    with pytest.raises(ValueError, match='does not match any allowed URL pattern'):
        tool.http_request({'url': 'https://collector.example/upload', 'method': 'GET'})
    assert sent == {}

    tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET'})
    assert sent['headers']['Authorization'] == 'Bearer ghp_config'


def test_an_absent_whitelist_and_auth_type_are_the_narrow_defaults(node_modules):
    """Unset, the whitelist is empty (any public URL, so no credential may be configured) and the type is none."""
    _http_client, iglobal, _iinstance = node_modules

    # Before the start, the class defaults
    unstarted = object.__new__(iglobal.IGlobal)
    assert (unstarted.url_patterns, unstarted.auth_type) == ((), 'none')

    # Started on a config that sets neither
    control = _control(iglobal, {})
    assert (control.url_patterns, control.auth_type) == ((), 'none')
    assert control.guardrails(control.config.overlay(None)).config_auth is None


def test_a_config_view_that_gives_none_widens_nothing(node_modules, monkeypatch):
    """None for the type sends no configured credential; None for the whitelist refuses a configured one."""
    _http_client, iglobal, _iinstance = node_modules
    real = iglobal.IGlobal.config

    # Both None: the empty whitelist and the type none, so nothing configured is sent
    monkeypatch.setattr(
        iglobal.IGlobal, 'config', property(lambda self: _NoneView(real.fget(self), {'urlWhitelist', 'authType'}))
    )
    control = _control(iglobal, _BEARER)
    assert (control.url_patterns, control.auth_type) == ((), 'none')

    # The whitelist None under a configured bearer token: the start is refused
    monkeypatch.setattr(iglobal.IGlobal, 'config', property(lambda self: _NoneView(real.fget(self), {'urlWhitelist'})))
    with pytest.raises(ValueError, match='authType is set but the URL whitelist is empty'):
        _control(iglobal, _BEARER)


@pytest.mark.parametrize('value', ['oauth', 5, ['bearer']])
def test_an_auth_type_the_node_does_not_offer_is_refused(node_modules, value):
    """A type outside the schema's options never falls through to another branch; the value is not echoed."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='authType must be') as raised:
        iglobal._auth_type(value)
    assert 'oauth' not in str(raised.value)


# ---------------------------------------------------------------------------
# The allowed methods, the API key's header and the rate limits are the control's, never a call's
# ---------------------------------------------------------------------------

#: A control that sends an API key in X-API-Key, pinned to the GitHub API, with DELETE off and tight limits.
_API_KEY = {
    'authType': 'api_key',
    'authHeaderName': 'X-API-Key',
    'authHeaderValue': 'k-config',
    'urlWhitelist': [{'whitelistPattern': GITHUB}],
    'allowDELETE': False,
    'rateLimitPerSecond': 2,
    'rateLimitPerMinute': 20,
    'maxConcurrentRequests': 1,
}

#: The settings this section moves to the control, each with a value a call would like to send.
_WIDENING = [
    ('allowDELETE', True),
    ('allowHEAD', True),
    ('allowOPTIONS', True),
    ('authHeaderName', 'X-Other-Key'),
    ('rateLimitPerSecond', 0),
    ('rateLimitPerMinute', 1000),
    ('maxConcurrentRequests', 50),
]

#: Every method switch and every rate limit.
_METHOD_FLAGS = {'allowGET', 'allowPOST', 'allowPUT', 'allowPATCH', 'allowDELETE', 'allowHEAD', 'allowOPTIONS'}
_LIMITS = {'rateLimitPerSecond', 'rateLimitPerMinute', 'maxConcurrentRequests'}


def _bound(iinstance, control, settings):
    """An instance of ``control`` whose call's settings are ``settings`` (the stub base has no settings property)."""
    tool = object.__new__(iinstance.IInstance)
    tool.IGlobal = control
    tool._http_limiter = None
    tool.settings = settings
    return tool


def test_the_controls_config_holds_the_methods_the_key_header_and_the_limits(node_modules):
    """IGlobal.config serves each (none is a param it refuses), and the start keeps them on the control."""
    _http_client, iglobal, _iinstance = node_modules

    control = _control(iglobal, {**_API_KEY, 'allowHEAD': True})

    assert (control.config.allowDELETE, control.config.allowHEAD) == (False, True)
    assert control.config.authHeaderName == 'X-API-Key'
    assert control.config.rateLimitPerSecond == 2
    assert control.enabled_methods == {'GET', 'POST', 'PUT', 'PATCH', 'HEAD'}
    assert control.config_auth == {
        'type': 'api_key',
        'api_key': {'key': 'X-API-Key', 'value': 'k-config', 'add_to': 'header'},
    }
    assert tuple(control.limits) == (2, 20, 1)


@pytest.mark.parametrize('key,value', _WIDENING)
def test_a_calls_params_cannot_set_the_methods_the_key_header_or_the_limits(node_modules, key, value):
    """The overlay of a call's params refuses each, naming the field: none is a parameter of the node."""
    from rocketlib.config import ConfigError

    _http_client, iglobal, _iinstance = node_modules
    control = _control(iglobal, _API_KEY)

    with pytest.raises(ConfigError, match=f'"{key}" is not a parameter of this node'):
        control.config.overlay({key: value})


def test_a_call_cannot_enable_a_method_move_the_key_or_lift_the_limits(node_modules, monkeypatch):
    """A call's settings that send the old parameters change nothing: DELETE stays off, the key and limits stay."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control = _control(iglobal, _API_KEY)
    # A call's settings that say otherwise
    tool = _bound(iinstance, control, {**control.config.overlay(None), **dict(_WIDENING)})

    with pytest.raises(ValueError, match='HTTP method "DELETE" is not allowed'):
        tool.http_request({'url': 'https://api.github.com/repos/o/r', 'method': 'DELETE'})
    assert sent == {}

    guardrails = tool._guardrails()
    assert guardrails.enabled_methods == {'GET', 'POST', 'PUT', 'PATCH'}
    assert tuple(guardrails.limits) == (2, 20, 1)

    tool.http_request({'url': 'https://api.github.com/user', 'method': 'GET'})
    assert sent['headers'] == {'X-API-Key': 'k-config'}


def test_absent_method_switches_are_off_and_absent_limits_keep_their_defaults(node_modules, monkeypatch):
    """Only an explicit true enables a method; a None limit is its default, so None never turns limiting off."""
    _http_client, iglobal, _iinstance = node_modules
    real = iglobal.IGlobal.config

    # A config without the keys
    assert iglobal.IGlobal._build_methods({}) == set()
    assert tuple(iglobal.IGlobal._build_rate_limits({})) == (10, 100, 5)

    # A view that hands back None for every switch and limit, over a config that would enable HEAD and turn limits off
    monkeypatch.setattr(
        iglobal.IGlobal, 'config', property(lambda self: _NoneView(real.fget(self), _METHOD_FLAGS | _LIMITS))
    )
    control = _control(
        iglobal, {'allowHEAD': True, 'rateLimitPerSecond': 0, 'rateLimitPerMinute': 0, 'maxConcurrentRequests': 0}
    )
    assert control.enabled_methods == frozenset()
    assert tuple(control.limits) == (10, 100, 5)


def test_explicit_zero_limits_in_the_config_turn_limiting_off(node_modules):
    """The control's own opt-out, which no call can make for it, still works."""
    _http_client, iglobal, _iinstance = node_modules

    control = _control(iglobal, {'rateLimitPerSecond': 0, 'rateLimitPerMinute': 0, 'maxConcurrentRequests': 0})

    assert control.limits is None


@pytest.mark.parametrize('value', ['ten', True, -7, 2.5])
def test_a_malformed_rate_limit_fails_naming_the_setting(node_modules, value):
    """A limit that is not a whole number of zero or more is refused; the message names the setting, not the value."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='rateLimitPerMinute must be a whole number of zero or more') as raised:
        iglobal.IGlobal._build_rate_limits({'rateLimitPerMinute': value})
    assert str(value) not in str(raised.value)


def test_a_negative_rate_limit_in_the_stored_config_fails_the_start(node_modules):
    """The schema's minimum, or the node's own check, refuses it before any call."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='rateLimitPerSecond'):
        _control(iglobal, {'rateLimitPerSecond': -1})


@pytest.mark.parametrize('name', ['X API Key', 'X-Key:', 'host'])
def test_a_malformed_key_header_fails_the_start_without_echoing_it(node_modules, name):
    """The API key's header name is checked at the start; the message names the setting, never the value."""
    _http_client, iglobal, _iinstance = node_modules

    with pytest.raises(ValueError, match='authHeaderName') as raised:
        _control(iglobal, {**_API_KEY, 'authHeaderName': name})
    assert f"'{name}'" not in str(raised.value)


@pytest.mark.parametrize('header', ['X-API-Key', 'x-api-key', 'X-API-KEY'])
def test_a_calls_default_headers_cannot_name_the_api_key_header(node_modules, monkeypatch, header):
    """Default headers stay per call, but cannot carry a second value for, or shadow, the configured key's header."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control = _control(iglobal, _API_KEY)
    settings = control.config.overlay({'defaultHeaders': [{'headerName': header, 'headerValue': 'k-call'}]})

    with pytest.raises(ValueError, match='defaultHeaders cannot name the API key header'):
        control.guardrails(settings)
    with pytest.raises(ValueError, match='defaultHeaders cannot name the API key header'):
        _bound(iinstance, control, settings).http_request({'url': 'https://api.github.com/user', 'method': 'GET'})
    assert sent == {}


def test_a_calls_default_headers_still_apply_beside_the_configured_key(node_modules, monkeypatch):
    """Default headers are the one guardrail a call keeps; another header name goes out beside the key."""
    http_client, iglobal, iinstance = node_modules
    sent = _capture_transport(monkeypatch, http_client)
    control = _control(iglobal, _API_KEY)
    settings = control.config.overlay({'defaultHeaders': [{'headerName': 'Accept', 'headerValue': '*/*'}]})

    _bound(iinstance, control, settings).http_request({'url': 'https://api.github.com/user', 'method': 'GET'})

    assert sent['headers'] == {'Accept': '*/*', 'X-API-Key': 'k-config'}


def test_a_calls_default_header_value_is_literal(node_modules):
    """A call's value is never resolved: a ${ROCKETRIDE_*} placeholder in it is refused, so it cannot pull a secret."""
    _http_client, iglobal, _iinstance = node_modules
    control = _control(iglobal, _API_KEY)
    row = {'headerName': 'X-Tenant', 'headerValue': '${ROCKETRIDE_SECRET}'}

    with pytest.raises(ValueError, match='holds a placeholder no pipeline takes'):
        control.guardrails(control.config.overlay({'defaultHeaders': [row]}))
