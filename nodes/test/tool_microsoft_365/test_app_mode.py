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
The Microsoft 365 tools' app mode: its tenant, client and secret come from the node's Microsoft 365 users connection.

beginGlobal fetches the connection once, on the test stand-in for the credential call, and signs in as the app
itself, as before the egress proxy. The last section reads this tree's services.*.json: the declaration and the
saved-pipe conversion.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any, Dict, Tuple
from unittest import mock

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

#: The repository root (this file is nodes/test/tool_microsoft_365/).
REPO = Path(__file__).resolve().parents[3]

#: The acting user, and the app the connection holds.
UPN = 'alice@contoso.com'
APP = {
    'tenantId': 'contoso.onmicrosoft.com',
    'clientId': '11111111-2222-3333-4444-555555555555',
    'clientSecret': 'placeholder-client-secret',
    'scopes': [UPN],
}


def _excel_global(server: Any, cfg: Dict[str, Any]):
    """Excel's real IGlobal on ``cfg``, with ``server`` as its credential call."""
    from nodes.tool_microsoft_365.excel.IGlobal import IGlobal

    class _Global(IGlobal):
        config = None

    glb = _Global()
    glb.config = cfg
    return glb, mock.patch.object(_Global, 'server', server, create=True)


@pytest.fixture(autouse=True)
def _no_depends(monkeypatch):
    """The requirements install in beginGlobal is the engine's; here it does nothing."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))


def test_the_app_mode_fetches_its_connection_once_and_signs_in_as_the_app():
    from nodes.tool_microsoft_365 import graph_client as gc

    server = StandInServer({'microsoft_users': APP})
    glb, serving = _excel_global(server, {'authType': 'service', 'userPrincipalName': UPN})
    with serving:
        glb.beginGlobal()

    assert server.fetches == [('microsoft_users', ())]
    assert isinstance(glb.auth, gc.AppOnlyAuth)
    assert (glb.auth._tenant, glb.auth._id, glb.auth._secret) == (APP['tenantId'], APP['clientId'], APP['clientSecret'])
    glb.endGlobal()
    assert glb.auth is None


def test_an_acting_user_the_connection_does_not_list_fails_the_start():
    server = StandInServer({'microsoft_users': {**APP, 'scopes': ['bob@contoso.com']}})
    glb, serving = _excel_global(server, {'authType': 'service', 'userPrincipalName': UPN})
    with serving, pytest.raises(ValueError, match='does not list'):
        glb.beginGlobal()


def test_the_list_is_read_by_the_one_rule_every_connections_list_is_read_by():
    """A list of "*", or of a pattern, admits as the server admits: a plain membership test admitted neither."""
    for listed in (['*'], [f'*@{UPN.split("@")[1]}']):
        server = StandInServer({'microsoft_users': {**APP, 'scopes': listed}})
        glb, serving = _excel_global(server, {'authType': 'service', 'userPrincipalName': UPN})
        with serving:
            glb.beginGlobal()
        assert glb.auth is not None, listed
        glb.endGlobal()


def test_a_node_that_names_no_acting_user_is_refused_whatever_the_list_says():
    """An empty name is no user, so even "*" does not admit it: the node must name whom it acts as."""
    server = StandInServer({'microsoft_users': {**APP, 'scopes': ['*']}})
    glb, serving = _excel_global(server, {'authType': 'service', 'userPrincipalName': ''})
    with serving, pytest.raises(ValueError, match='does not list'):
        glb.beginGlobal()


def test_a_refused_fetch_fails_the_start():
    glb, serving = _excel_global(StandInServer({}), {'authType': 'service', 'userPrincipalName': UPN})
    with serving, pytest.raises(CredentialRefused):
        glb.beginGlobal()


def test_the_start_keeps_the_connections_user_list_and_the_end_drops_it():
    """A call's own Graph link (a calendar delta link) is checked against the list the start was admitted by."""
    listed = [UPN, 'bob@contoso.com', '*@fabrikam.com']
    server = StandInServer({'microsoft_users': {**APP, 'scopes': listed}})
    glb, serving = _excel_global(server, {'authType': 'service', 'userPrincipalName': UPN})
    with serving:
        glb.beginGlobal()

    assert glb.users == tuple(listed)
    glb.endGlobal()
    assert glb.users == ()


def test_the_user_mode_asks_for_no_connection():
    server = StandInServer({})
    glb, serving = _excel_global(server, {'authType': 'user', 'userAuth': ''})
    with serving, pytest.raises(ValueError):
        glb.beginGlobal()
    assert server.fetches == []


def test_the_node_imports_nothing_of_the_egress_proxy():
    source = REPO / 'nodes' / 'src' / 'nodes' / 'tool_microsoft_365'
    for path in source.rglob('*.py'):
        assert 'ai.egress' not in path.read_text(encoding='utf-8'), path.name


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
    assert {k: v for k, v in raw['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'microsoft_users',
        'properties': [f'{service}.{field}' for field in ('tenantId', 'clientId', 'clientSecret', 'scopes')],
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
    # The node's form is already registered: a custom service may only reference its type
    custom['credentials'] = {
        key: value for key, value in raw['credentials'].items() if key not in ('label', 'description', 'properties')
    }
    try:
        listed = IJson.toDict(getServiceDefinitions([custom], True))
    except Exception as error:
        # Only this test type, registered by an earlier call in this process, is let through; every
        # other refusal (a form the engine will not take among them) is the test's failure
        if f'The custom service {test_type} is already registered' not in str(error):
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
