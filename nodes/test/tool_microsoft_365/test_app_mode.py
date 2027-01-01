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
The Microsoft 365 connection's app mode: the app registration and the user it acts for are the connection's.

One node per service, whichever way its connection signs in. beginGlobal fetches the one ``microsoft`` connection
once, on the test stand-in for the credential call, checks the node's access level against what the connection
allows (in either mode), and in the ``app`` mode signs in as the connection's app for the one user the connection
names. The node's config names no user. The last sections read this tree's services files and the shared form
(core/services.common.microsoft.json): the declaration.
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

#: The Microsoft 365 services' folder
SOURCE = REPO / 'nodes' / 'src' / 'nodes' / 'tool_microsoft_365'

#: The user the connection acts for, and the app it holds, as the node is served them (flat, by short name).
UPN = 'alice@contoso.com'
APP = {
    'credentialMode': 'app',
    'tenantId': 'contoso.onmicrosoft.com',
    'clientId': '11111111-2222-3333-4444-555555555555',
    'clientSecret': 'placeholder-client-secret',
    'userPrincipalName': UPN,
}

#: What the connection allows in these tests: every Word level
ALLOW_WORD = {'microsoft': {'wordAccess': '*'}}


class _Config(dict):
    """A control's resolved config: its settings, and the node's provider (``config.node``)."""

    def __init__(self, settings: Dict[str, Any]) -> None:
        super().__init__(settings)
        self.node = types.SimpleNamespace(provider='rocketride.tool_word')


def _serving(fields: Dict[str, Any] | None = None, scopes: Dict[str, Any] | None = None) -> StandInServer:
    """A server whose Microsoft 365 connection is in its app mode with ``fields`` (the app above by default)."""
    return StandInServer(
        {'microsoft': dict(APP if fields is None else fields)}, scopes=ALLOW_WORD if scopes is None else scopes
    )


def _word_global(server: Any, settings: Dict[str, Any] | None = None):
    """Word's real IGlobal over ``settings``, with ``server`` as its credential call."""
    from nodes.tool_microsoft_365.word.IGlobal import IGlobal

    class _Global(IGlobal):
        config = None

    glb = _Global()
    glb.config = _Config(dict(settings or {'wordAccess': 'write'}))
    return glb, mock.patch.object(_Global, 'server', server, create=True)


@pytest.fixture(autouse=True)
def _no_depends(monkeypatch):
    """The requirements install in beginGlobal is the engine's; here it does nothing."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))


def test_the_node_fetches_its_connection_once_and_signs_in_as_its_app():
    from nodes.tool_microsoft_365 import graph_client as gc

    server = _serving()
    glb, serving = _word_global(server)
    with serving:
        glb.beginGlobal()

    assert server.fetches == ['microsoft']
    assert isinstance(glb.auth, gc.AppOnlyAuth)
    assert (glb.auth._tenant, glb.auth._id, glb.auth._secret) == (APP['tenantId'], APP['clientId'], APP['clientSecret'])
    assert glb.signed_in is False
    assert glb.acting == UPN
    glb.endGlobal()
    assert glb.auth is None and glb.acting == ''


def test_the_user_is_the_connections_and_never_the_nodes_config():
    """A name left in the node's settings is not read: the user is the one the connection names."""
    glb, serving = _word_global(_serving(), {'wordAccess': 'write', 'userPrincipalName': 'bob@contoso.com'})
    with serving:
        glb.beginGlobal()

    assert glb.acting == UPN


def test_the_connection_must_allow_the_access_level_in_the_app_mode_too():
    """The tier check runs in either mode: a connection that allows only read-only refuses a write node."""
    glb, serving = _word_global(_serving(scopes={'microsoft': {'wordAccess': ['readonly']}}))
    with serving, pytest.raises(CredentialRefused, match='does not allow'):
        glb.beginGlobal()


def test_an_app_registration_that_names_no_user_is_refused_at_the_start():
    """Every Graph call of the service targets one user: a connection that names none is refused, in a sentence."""
    for blank in ({}, {'userPrincipalName': ''}, {'userPrincipalName': '   '}):
        fields = {key: value for key, value in APP.items() if key != 'userPrincipalName'}
        glb, serving = _word_global(_serving({**fields, **blank}))
        with serving, pytest.raises(ValueError, match='names no user to act as') as raised:
            glb.beginGlobal()
        assert 'Word acts for one user' in str(raised.value)
        assert glb.auth is None


def test_a_name_no_user_has_is_refused_at_the_start():
    glb, serving = _word_global(_serving({**APP, 'userPrincipalName': 'other@contoso.com/../admin@contoso.com'}))
    with serving, pytest.raises(ValueError, match='cannot hold'):
        glb.beginGlobal()


def test_an_app_registration_with_no_secret_is_refused_at_the_start():
    fields = {key: value for key, value in APP.items() if key != 'clientSecret'}
    glb, serving = _word_global(_serving(fields))
    with serving, pytest.raises(ValueError, match='app registration has no Client Secret'):
        glb.beginGlobal()


def test_a_connection_that_states_no_mode_is_refused():
    fields = {key: value for key, value in APP.items() if key != 'credentialMode'}
    glb, serving = _word_global(_serving(fields))
    with serving, pytest.raises(ValueError, match='states no credential mode'):
        glb.beginGlobal()


def test_a_refused_fetch_fails_the_start_in_the_servers_words():
    server = StandInServer({})
    server.refuse('microsoft', 'unavailable', 'the keyring did not answer')
    glb, serving = _word_global(server)
    with serving, pytest.raises(ValueError, match='the keyring did not answer'):
        glb.beginGlobal()


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in SOURCE.rglob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name


# ==== The declaration (this tree's services files and the shared form) ==============


#: Each service -> the credential modes it takes. Excel takes the sign-in alone: Graph's workbook API documents
#: application permissions as not supported.
MODES = {
    'excel': ['user'],
    'onedrive': ['user', 'app'],
    'outlook_calendar': ['user', 'app'],
    'outlook_mail': ['user', 'app'],
    'word': ['user', 'app'],
}

#: Each service -> its access setting, the connection's one scope
SETTINGS = {
    'excel': 'excelAccess',
    'onedrive': 'onedriveAccess',
    'outlook_calendar': 'outlookCalendarAccess',
    'outlook_mail': 'outlookMailAccess',
    'word': 'wordAccess',
}


def _jsonc(path: Path) -> Dict[str, Any]:
    """A services file, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_m365', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


def _definition(service: str) -> Dict[str, Any]:
    """This tree's services.<service>.json."""
    return _jsonc(SOURCE / f'services.{service}.json')


def test_one_node_per_service_and_no_app_copy():
    assert sorted(path.name for path in SOURCE.glob('services.*.json')) == [
        f'services.{name}.json' for name in sorted(MODES)
    ]


@pytest.mark.parametrize('service', sorted(MODES))
def test_every_service_declares_the_one_microsoft_connection_with_its_modes(service):
    raw = _definition(service)
    assert raw['protocol'] == f'rocketride.tool_{service}://'
    block = {key: value for key, value in raw['credentials'].items() if key not in ('description', 'scopes')}
    assert block == {
        'type': 'microsoft',
        'label': 'Microsoft 365',
        'properties': ['microsoft.credentialMode'],
        'credentialModes': MODES[service],
    }
    assert [scope['field'] for scope in raw['credentials']['scopes']] == [SETTINGS[service]]
    # The node's config names no user and holds no part of the connection
    assert not [name for name in raw['properties'] if name.startswith('microsoft.')]
    assert not [
        name for name in raw['propertyDefinitions'] if name.split('.')[-1] in ('tenantId', 'clientId', 'clientSecret')
    ]


def test_every_service_declares_the_same_label_and_description():
    blocks = [_definition(service)['credentials'] for service in sorted(MODES)]
    assert len({(block['label'], block['description']) for block in blocks}) == 1


def test_the_shared_form_has_a_user_mode_and_an_app_mode():
    form = _jsonc(REPO / 'nodes' / 'src' / 'nodes' / 'core' / 'services.common.microsoft.json')['propertyDefinitions']
    selector = form['microsoft.credentialMode']
    assert selector['name'] == 'credentialMode' and selector['default'] == 'user'
    assert {mode: branch['properties'] for mode, branch in selector['enum'].items()} == {
        'user': ['microsoft.grant'],
        'app': ['microsoft.tenantId', 'microsoft.clientId', 'microsoft.clientSecret', 'microsoft.userPrincipalName'],
    }
    # The sign-in field is the one oauth2 field, named grant: the node reads creds.fields['grant']
    assert form['microsoft.grant']['type'] == 'oauth2'
    assert form['microsoft.clientSecret']['secret'] is True
    # Every field the form lists is defined here
    listed = [name for branch in selector['enum'].values() for name in branch['properties']]
    assert all(name in form for name in listed)


def _resolved(service: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """``(resolved schema, definition)`` of this tree's service, resolved by the engine under a test protocol."""
    from rocketlib import IJson, getServiceDefinitions

    raw = _definition(service)
    test_type = f'tool_{service}_m365_decl_test'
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


def test_the_declaration_takes_both_modes_and_applies_to_the_node():
    from ai.modules.task.task_credentials import applies, credential_decl

    schema, raw = _resolved('outlook_mail')
    decl = credential_decl(raw, schema)
    assert decl.type == 'microsoft' and [scope.field for scope in decl.scopes] == ['outlookMailAccess']
    assert decl.credential_modes == ('user', 'app')
    assert decl.when == ()
    assert applies(decl, 'rocketride.tool_outlook_mail', {'outlookMailAccess': 'send'})
