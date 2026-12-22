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
The Microsoft 365 (app) services: their tenant, client and secret come from the node's Microsoft 365 users connection.

beginGlobal fetches the connection once, on the test stand-in for the credential call, checks the acting user against
the users the connection allows, and signs in as the app itself. The last section reads this tree's
services.*_app.json: the declaration.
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
}


class _Config(dict):
    """An (app) control's resolved config: its settings, and the node's provider (``config.node``)."""

    def __init__(self, settings: Dict[str, Any]) -> None:
        super().__init__(settings)
        self.node = types.SimpleNamespace(provider='rocketride.tool_word_app')


def _serving(users) -> StandInServer:
    """A server whose Microsoft 365 users connection holds the app and allows ``users``."""
    return StandInServer({'microsoft_users': APP}, scopes={'microsoft_users': {'userPrincipalName': users}})


def _word_global(server: Any, acting: str):
    """Word (app)'s real IGlobal acting as ``acting``, with ``server`` as its credential call."""
    from nodes.tool_microsoft_365.word.IGlobal import IGlobal

    class _Global(IGlobal):
        config = None

    glb = _Global()
    glb.config = _Config({'userPrincipalName': acting})
    return glb, mock.patch.object(_Global, 'server', server, create=True)


@pytest.fixture(autouse=True)
def _no_depends(monkeypatch):
    """The requirements install in beginGlobal is the engine's; here it does nothing."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))


def test_the_app_service_fetches_its_connection_once_and_signs_in_as_the_app():
    from nodes.tool_microsoft_365 import graph_client as gc

    server = _serving([UPN])
    glb, serving = _word_global(server, UPN)
    with serving:
        glb.beginGlobal()

    assert server.fetches == ['microsoft_users']
    assert isinstance(glb.auth, gc.AppOnlyAuth)
    assert (glb.auth._tenant, glb.auth._id, glb.auth._secret) == (APP['tenantId'], APP['clientId'], APP['clientSecret'])
    assert glb.signed_in is False
    glb.endGlobal()
    assert glb.auth is None


def test_an_acting_user_the_connection_does_not_allow_fails_the_start():
    glb, serving = _word_global(_serving(['bob@contoso.com']), UPN)
    with serving, pytest.raises(CredentialRefused, match='does not allow'):
        glb.beginGlobal()


def test_the_allowed_users_are_read_by_the_one_rule_every_connection_is_read_by():
    """All users, or a pattern, admit as the server admits."""
    for allowed in ('*', [f'*@{UPN.split("@")[1]}']):
        glb, serving = _word_global(_serving(allowed), UPN)
        with serving:
            glb.beginGlobal()
        assert glb.auth is not None, allowed
        glb.endGlobal()


def test_a_node_that_names_no_acting_user_is_refused_whatever_the_connection_allows():
    """An empty name is no user, so even all users does not admit it: the node must name whom it acts as."""
    glb, serving = _word_global(_serving('*'), '')
    with serving, pytest.raises(ValueError, match='Acting User'):
        glb.beginGlobal()


def test_a_refused_fetch_fails_the_start():
    glb, serving = _word_global(StandInServer({}), UPN)
    with serving, pytest.raises(CredentialRefused):
        glb.beginGlobal()


def test_the_node_imports_nothing_of_the_egress_proxy():
    source = REPO / 'nodes' / 'src' / 'nodes' / 'tool_microsoft_365'
    for path in source.rglob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name


# ==== The declaration (this tree's services.*_app.json) ==============


SERVICES = ('onedrive', 'outlook_calendar', 'outlook_mail', 'word')


def _definition(service: str) -> Dict[str, Any]:
    """This tree's services.<service>_app.json, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_m365', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'tool_microsoft_365' / f'services.{service}_app.json'
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


@pytest.mark.parametrize('service', SERVICES)
def test_the_app_service_declares_a_microsoft_users_connection_scoped_to_its_acting_user(service):
    raw = _definition(service)
    assert raw['protocol'] == f'rocketride.tool_{service}_app://'
    assert {k: v for k, v in raw['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'microsoft_users',
        'properties': [f'{service}.{field}' for field in ('tenantId', 'clientId', 'clientSecret')],
        # The node writes the acting user into the Graph path (/users/<name>): one segment
        'scopes': [{'field': 'userPrincipalName', 'segment': True}],
    }
    assert 'microsoft.userPrincipalName' in raw['properties']
    assert 'legacy' not in raw


def _resolved(service: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """``(resolved schema, definition)`` of this tree's (app) service, resolved by the engine under a test protocol."""
    from rocketlib import IJson, getServiceDefinitions

    raw = _definition(service)
    test_type = f'tool_{service}_app_m365_decl_test'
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


def test_the_declaration_applies_to_every_app_node():
    from ai.modules.task.task_credentials import applies, credential_decl

    schema, raw = _resolved('outlook_mail')
    decl = credential_decl(raw, schema)
    assert decl.type == 'microsoft_users' and [scope.field for scope in decl.scopes] == ['userPrincipalName']
    assert decl.when == ()
    assert applies(decl, 'rocketride.tool_outlook_mail_app', {'userPrincipalName': UPN})
