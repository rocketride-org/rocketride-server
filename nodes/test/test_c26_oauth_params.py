# =============================================================================
# MIT License
#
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
The per-call parameters of the Google Workspace and Microsoft 365 tools (C.26 OAuth family).

The credential is the control's sign-in connection. Each service's access
tier (``gmailAccess``, ``excelAccess`` and so on) is the control's
configuration, never a call's: the connection allows it by that setting, and
the start checks it. Google's destructive gates are caller-only params; the
Microsoft 365 gates are configuration too, so one auth serves every call at
the control's tier and no call can widen it. The node classes are the real
ones over the real rocketlib bases; the credential builders are recording
stand-ins, so nothing reaches Google or Microsoft.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType, SimpleNamespace

import pytest

from .framework.controls import assert_config_refuses, assert_params, bind_call, control_config

# ==== The schemas ================================================================

#: logical type -> its param leaf paths (every one is caller-only)
SCHEMAS = {
    'rocketride.tool_calendar': ['allowDelete', 'allowPublicSharing'],
    'rocketride.tool_docs': [],
    'rocketride.tool_drive': ['allowPublicSharing', 'allowHardDelete'],
    'rocketride.tool_gmail': ['allowHardDelete'],
    'rocketride.tool_sheets': [],
    # Each (app) service takes its sign-in service's settings, and the user to act for, as configuration
    'rocketride.tool_calendar_app': ['allowDelete', 'allowPublicSharing'],
    'rocketride.tool_docs_app': [],
    'rocketride.tool_drive_app': ['allowPublicSharing', 'allowHardDelete'],
    'rocketride.tool_gmail_app': ['allowHardDelete'],
    'rocketride.tool_sheets_app': [],
    # The Microsoft 365 tier and gates are each node's configuration, never a call's
    'rocketride.tool_excel': [],
    'rocketride.tool_onedrive': [],
    'rocketride.tool_outlook_calendar': [],
    'rocketride.tool_outlook_mail': [],
    'rocketride.tool_word': [],
    'rocketride.tool_onedrive_app': [],
    'rocketride.tool_outlook_calendar_app': [],
    'rocketride.tool_outlook_mail_app': [],
    'rocketride.tool_word_app': [],
}


@pytest.mark.parametrize('logical_type', sorted(SCHEMAS))
def test_the_tier_and_the_gates_are_caller_only_params(logical_type):
    assert_params(logical_type, SCHEMAS[logical_type], caller_only=SCHEMAS[logical_type])


#: The settings a control of a service must store to resolve at all: Gmail (app) acts on a named user's mailbox
REQUIRED = {'rocketride.tool_gmail_app': {'actAsUser': 'ana@example.com'}}


@pytest.mark.parametrize('logical_type', sorted(SCHEMAS))
def test_the_control_config_refuses_the_tier_and_the_gates(logical_type):
    assert_config_refuses(control_config(logical_type, REQUIRED.get(logical_type)), SCHEMAS[logical_type])


def test_the_dead_customer_id_is_gone_from_every_google_service():
    for logical_type in (
        'rocketride.tool_calendar',
        'rocketride.tool_docs',
        'rocketride.tool_drive',
        'rocketride.tool_gmail',
        'rocketride.tool_sheets',
    ):
        assert 'customerId' not in control_config(logical_type)


# ==== The node classes over the real bases ========================================


def _fresh(*names: str):
    """
    Import node modules afresh over the real rocketlib, leaving ``sys.modules`` as it was.

    Other tests import these packages over stubbed rocketlib bases; a fresh
    import here keeps the classes this module drives on the real ones.

    Returns:
        The imported modules, in order.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    absent = object()
    prefixes = ('nodes.tool_google_workspace', 'nodes.tool_microsoft_365')
    saved = {name: module for name, module in sys.modules.items() if name.startswith(prefixes)}
    saved_depends = sys.modules.get('depends', absent)
    try:
        for name in saved:
            sys.modules.pop(name)
        sys.modules['depends'] = depends
        return tuple(importlib.import_module(name) for name in names)
    finally:
        for name in [n for n in sys.modules if n.startswith(prefixes)]:
            sys.modules.pop(name)
        sys.modules.update(saved)
        if saved_depends is absent:
            sys.modules.pop('depends', None)
        else:
            sys.modules['depends'] = saved_depends


def _begin(glb_class, logical_type: str, stored=None, monkeypatch=None):
    """One control's IGlobal over the engine-resolved config, begun once (the package install stubbed)."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    glb = glb_class()
    glb._config_restricted = control_config(logical_type, stored)
    glb.beginGlobal()
    return glb


# ==== Google: the control's tier, allowed by its connection ======================


def _google_connection():
    """A Google sign-in connection that allows Calendar's two levels."""
    import json

    from rocketlib.testing.credentials import StandInServer

    grant = json.dumps({'access_token': 'token', 'expiry_date': 4102444800000})
    return StandInServer({'google': {'grant': grant}}, scopes={'google': {'calendarAccess': ['readonly', 'write']}})


def test_one_google_control_builds_one_service_at_its_tier(monkeypatch):
    base_global, calendar_global, calendar_instance = _fresh(
        'nodes.tool_google_workspace.IGlobal',
        'nodes.tool_google_workspace.calendar.IGlobal',
        'nodes.tool_google_workspace.calendar.IInstance',
    )
    built = []

    def build_service(service, credential, scopes):
        """A discovery service as the node needs one: it carries the transport its requests are routed on."""
        built.append(tuple(scopes))
        return SimpleNamespace(_http=SimpleNamespace(), close=lambda: None)

    monkeypatch.setattr(base_global, 'build_service', build_service)
    monkeypatch.setattr(calendar_global.IGlobal, 'server', _google_connection())
    glb = _begin(calendar_global.IGlobal, 'rocketride.tool_calendar', {'calendarAccess': 'readonly'}, monkeypatch)
    assert built == []  # nothing is minted before a call asks for its service

    reader = bind_call(calendar_instance.IInstance(), glb)
    again = bind_call(calendar_instance.IInstance(), glb, {'allowDelete': True})

    assert reader._svc() is again._svc()
    assert len(built) == 1 and all(scope.endswith('.readonly') for scope in built[0])
    with pytest.raises(PermissionError):
        reader._access().require_write('event_insert')

    glb.endGlobal()


# ==== Microsoft: one auth, the control's tier =======================================


def test_one_graph_auth_serves_every_call_at_the_controls_tier(monkeypatch):
    base_global, onedrive_global, onedrive_instance = _fresh(
        'nodes.tool_microsoft_365.IGlobal',
        'nodes.tool_microsoft_365.onedrive.IGlobal',
        'nodes.tool_microsoft_365.onedrive.IInstance',
    )
    # The app mode holds no credential of its own: the tenant, the client and its secret are the
    # fields of the node's Microsoft 365 users connection, fetched once, and the auth is built
    # once from them for the whole control
    from rocketlib.testing.credentials import StandInServer

    built = []
    fields = {'tenantId': 'the-tenant', 'clientId': 'the-client', 'clientSecret': 'the-secret'}
    server = StandInServer(
        {'microsoft_users': dict(fields)}, scopes={'microsoft_users': {'userPrincipalName': ['u@x.y']}}
    )
    monkeypatch.setattr(onedrive_global.IGlobal, 'server', server)
    monkeypatch.setattr(base_global, 'app_auth', lambda service, given: built.append((service, given)) or object())
    stored = {'userPrincipalName': 'u@x.y', 'onedriveAccess': 'readonly'}
    glb = _begin(onedrive_global.IGlobal, 'rocketride.tool_onedrive_app', stored, monkeypatch)

    reader = bind_call(onedrive_instance.IInstance(), glb)
    again = bind_call(onedrive_instance.IInstance(), glb)
    # A call that still sends the tier or a gate: neither is a parameter any more
    widened = bind_call(onedrive_instance.IInstance(), glb, {'onedriveAccess': 'write', 'allowHardDelete': True})

    assert reader._auth() is again._auth() is glb.auth
    assert server.fetches == ['microsoft_users'], 'one fetch for the control, in beginGlobal'
    assert len(built) == 1, 'one auth for the control, whatever its calls ask for'
    _service, given = built[0]
    assert (given['tenantId'], given['clientId'], given['clientSecret']) == ('the-tenant', 'the-client', 'the-secret')
    # The acting user is checked against what the connection allows at start (one it does not allow
    # refuses it there); it is the Graph path's, not the auth's, so it does not reach app_auth
    assert 'userPrincipalName' not in given
    # Every call is held to the control's read-only tier with its gates off
    assert reader._access() is again._access() is widened._access() is glb.access
    with pytest.raises(PermissionError):
        reader._access().require_write('drive_upload')
    with pytest.raises(PermissionError):
        widened._access().require_flag('allowHardDelete', 'drive_delete')
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError, match='is not a parameter of this node'):
        widened.settings

    glb.endGlobal()


#: Every Microsoft 365 service, with the module its IGlobal is in: each starts on the engine's own
#: config view, which holds its access tier and gates.
MICROSOFT_SERVICES = (
    ('rocketride.tool_onedrive_app', 'nodes.tool_microsoft_365.onedrive.IGlobal'),
    ('rocketride.tool_outlook_calendar_app', 'nodes.tool_microsoft_365.outlook_calendar.IGlobal'),
    ('rocketride.tool_outlook_mail_app', 'nodes.tool_microsoft_365.outlook_mail.IGlobal'),
    ('rocketride.tool_word_app', 'nodes.tool_microsoft_365.word.IGlobal'),
)


@pytest.mark.parametrize(('logical_type', 'module'), MICROSOFT_SERVICES)
def test_every_microsoft_app_service_starts_over_the_engines_own_config(logical_type, module, monkeypatch):
    """
    An (app) service starts on the config the engine gives an IGlobal, and keeps the config out of the auth.

    The plain dictionaries the other app tests hand the node would take any key at all; this is
    the view the engine really passes, so a start that reads the whole config fails here and only here.
    """
    from rocketlib.testing.credentials import StandInServer

    base_global, service_global = _fresh('nodes.tool_microsoft_365.IGlobal', module)
    built = []
    fields = {'tenantId': 'the-tenant', 'clientId': 'the-client', 'clientSecret': 'the-secret'}
    allowed = {'microsoft_users': {'userPrincipalName': ['u@x.y']}}
    monkeypatch.setattr(
        service_global.IGlobal, 'server', StandInServer({'microsoft_users': dict(fields)}, scopes=allowed)
    )
    monkeypatch.setattr(base_global, 'app_auth', lambda service, given: built.append(dict(given)) or object())

    glb = _begin(service_global.IGlobal, logical_type, {'userPrincipalName': 'u@x.y'}, monkeypatch)

    assert glb.auth is not None
    assert len(built) == 1
    given = built[0]
    assert (given['tenantId'], given['clientId'], given['clientSecret']) == ('the-tenant', 'the-client', 'the-secret')
    assert 'userPrincipalName' not in given, 'the config is not unpacked into the auth'
    glb.endGlobal()


def test_a_sign_in_is_checked_against_the_controls_tier(monkeypatch):
    import json

    from rocketlib.testing.credentials import StandInServer

    base_global, mail_global, mail_instance = _fresh(
        'nodes.tool_microsoft_365.IGlobal',
        'nodes.tool_microsoft_365.outlook_mail.IGlobal',
        'nodes.tool_microsoft_365.outlook_mail.IInstance',
    )
    grant = json.dumps({'access_token': 'token', 'expiry_date': 4102444800000, 'scope': 'Mail.Read'})
    allowed = {'microsoft': {'outlookMailAccess': '*'}}
    monkeypatch.setattr(mail_global.IGlobal, 'server', StandInServer({'microsoft': {'grant': grant}}, scopes=allowed))

    reading = _begin(
        mail_global.IGlobal, 'rocketride.tool_outlook_mail', {'outlookMailAccess': 'readonly'}, monkeypatch
    )
    reader = bind_call(mail_instance.IInstance(), reading)
    assert reader._auth() is reading.auth

    # The sign-in grants Mail.Read alone: a control at the send tier is refused on its first call
    sending = _begin(mail_global.IGlobal, 'rocketride.tool_outlook_mail', {'outlookMailAccess': 'send'}, monkeypatch)
    sender = bind_call(mail_instance.IInstance(), sending)
    with pytest.raises(ValueError, match='Mail.Send'):
        sender._auth()

    reading.endGlobal()
    sending.endGlobal()
