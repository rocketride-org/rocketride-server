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
The Microsoft 365 tools' access tier and gate flags are the control's configuration.

The tier (each service's own access setting, ``wordAccess`` and so on) and the
gates (``allowHardDelete``, ``allowPublicSharing``)
decide what a call may do with the node's Graph credential, so they are read
once, in ``beginGlobal``, from the control's config: a call's settings can
neither raise the tier nor turn a gate on. The node classes are the real ones
over the real rocketlib bases and the engine's own config view; the credential
call is the test stand-in and the Graph request is recorded, so nothing reaches
Microsoft.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.config import ConfigError
from rocketlib.testing.credentials import StandInServer

from test.framework.controls import bind_call, control_config

#: The Microsoft 365 connection in its app mode, as the node is served it: the app and the user it acts for.
UPN = 'alice@contoso.com'
FIELDS = {
    'credentialMode': 'app',
    'tenantId': 'the-tenant',
    'clientId': 'the-client',
    'clientSecret': 'the-secret',
    'userPrincipalName': UPN,
}

#: logical type of each service the app mode serves -> (its subpackage, the gate flags its AccessSpec declares,
#: its access setting)
SERVICES = {
    'rocketride.tool_onedrive': ('onedrive', ('allowPublicSharing', 'allowHardDelete'), 'onedriveAccess'),
    'rocketride.tool_outlook_calendar': ('outlook_calendar', (), 'outlookCalendarAccess'),
    'rocketride.tool_outlook_mail': ('outlook_mail', ('allowHardDelete',), 'outlookMailAccess'),
    'rocketride.tool_word': ('word', (), 'wordAccess'),
}

#: What the Microsoft 365 connection allows: every level of every service (the start checks the tier in either mode)
ALLOWED = {'microsoft': {setting: '*' for _service, _flags, setting in SERVICES.values()}}

#: A call's settings that would widen a read-only, gates-off OneDrive control.
WIDENING = {'onedriveAccess': 'write', 'allowHardDelete': True, 'allowPublicSharing': True}


def _fresh(*names: str):
    """
    Import node modules afresh over the real rocketlib, leaving ``sys.modules`` as it was.

    Other tests import the package over stubbed rocketlib bases; a fresh import
    keeps the classes these tests drive on the real ones.

    Args:
        names: The modules to import.

    Returns:
        The imported modules, in order.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    absent = object()
    prefix = 'nodes.tool_microsoft_365'
    saved = {name: module for name, module in sys.modules.items() if name.startswith(prefix)}
    saved_depends = sys.modules.get('depends', absent)
    try:
        for name in saved:
            sys.modules.pop(name)
        sys.modules['depends'] = depends
        return tuple(importlib.import_module(name) for name in names)
    finally:
        for name in [n for n in sys.modules if n.startswith(prefix)]:
            sys.modules.pop(name)
        sys.modules.update(saved)
        if saved_depends is absent:
            sys.modules.pop('depends', None)
        else:
            sys.modules['depends'] = saved_depends


class _NoneView:
    """A config view that hands back None for ``keys``, as one the schema's default never filled would."""

    def __init__(self, view, keys):
        self._view = view
        self._keys = set(keys)

    def __getitem__(self, key):
        return None if key in self._keys else self._view[key]

    def __contains__(self, key):
        return key in self._view

    def get(self, key, default=None):
        return None if key in self._keys else self._view.get(key, default)

    @property
    def node(self):
        """The node's identity record (its provider), as the view holds it."""
        return self._view.node


def _control(monkeypatch, logical_type: str, stored: dict, view=None):
    """
    A control of ``logical_type`` in the app mode, begun on the engine's view of ``stored``.

    Args:
        monkeypatch: The test's monkeypatch.
        logical_type: The service's logical type.
        stored: The node's stored config (it names no user: the connection does).
        view: An optional wrapper of the engine's view (``_NoneView``).

    Returns:
        ``(IGlobal, its IInstance module, the stand-in server)``.
    """
    service, _flags, _setting = SERVICES[logical_type]
    base_global, service_global, service_instance = _fresh(
        'nodes.tool_microsoft_365.IGlobal',
        f'nodes.tool_microsoft_365.{service}.IGlobal',
        f'nodes.tool_microsoft_365.{service}.IInstance',
    )
    server = StandInServer({'microsoft': dict(FIELDS)}, scopes=ALLOWED)
    monkeypatch.setattr(service_global.IGlobal, 'server', server)
    # The auth is the Graph credential: a placeholder, so no token is asked for
    monkeypatch.setattr(base_global, 'app_auth', lambda service, fields: object())
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *args, **kwargs: None))

    config = control_config(logical_type, dict(stored))
    glb = service_global.IGlobal()
    glb._config_restricted = config if view is None else view(config)
    glb.beginGlobal()
    return glb, service_instance, server


# ==== The schema: neither is a parameter ==========================================


@pytest.mark.parametrize('logical_type', sorted(SERVICES))
def test_the_tier_and_the_gates_are_the_controls_config(logical_type):
    """IGlobal.config serves the tier and every gate (it refuses a param), and none is a param of the node."""
    _service, flags, setting = SERVICES[logical_type]
    config = control_config(logical_type, {setting: 'readonly', **dict.fromkeys(flags, True)})

    assert config.get(setting) == 'readonly'
    assert all(config.get(flag) is True for flag in flags)
    assert not {setting, *flags} & set(config.param_keys)


@pytest.mark.parametrize('logical_type', sorted(SERVICES))
def test_a_calls_params_cannot_set_the_tier_or_a_gate(logical_type):
    """The overlay of a call's params refuses the tier and every gate, naming each: none is a parameter."""
    _service, flags, setting = SERVICES[logical_type]
    config = control_config(logical_type)

    for key, value in [(setting, 'write'), *((flag, True) for flag in flags)]:
        with pytest.raises(ConfigError, match=f'"{key}" is not a parameter of this node'):
            config.overlay({key: value})


# ==== The start: the control's tier and gates ======================================


def test_the_start_resolves_the_controls_tier_and_gates(monkeypatch):
    glb, _instance, _server = _control(
        monkeypatch,
        'rocketride.tool_onedrive',
        {'onedriveAccess': 'readonly', 'allowHardDelete': True, 'allowPublicSharing': False},
    )

    assert (glb.access.tier, glb.access.can_write) == ('readonly', False)
    assert glb.access.flags == {'allowHardDelete': True, 'allowPublicSharing': False}
    glb.endGlobal()
    assert glb.access is None


@pytest.mark.parametrize('logical_type', sorted(SERVICES))
def test_every_service_holds_the_tier_its_config_names(monkeypatch, logical_type):
    glb, _instance, _server = _control(monkeypatch, logical_type, {SERVICES[logical_type][2]: 'readonly'})

    assert glb.access.tier == 'readonly'
    assert glb.access.can_write is False
    glb.endGlobal()


def test_gates_are_off_unless_the_config_turns_them_on(monkeypatch):
    """The schema's defaults keep both gates off; the schema's default tier is the one held."""
    glb, _instance, _server = _control(monkeypatch, 'rocketride.tool_onedrive', {})

    assert glb.access.tier == 'write'
    assert glb.access.flags == {'allowHardDelete': False, 'allowPublicSharing': False}


def test_a_config_view_that_gives_none_keeps_the_gates_off_and_the_tier_read_only(monkeypatch):
    """A view that hands back None, as one the schema's default never filled would, widens nothing."""
    keys = ('onedriveAccess', 'allowHardDelete', 'allowPublicSharing')
    glb, _instance, _server = _control(
        monkeypatch,
        'rocketride.tool_onedrive',
        {'onedriveAccess': 'write', 'allowHardDelete': True, 'allowPublicSharing': True},
        view=lambda config: _NoneView(config, keys),
    )

    assert (glb.access.tier, glb.access.can_write) == ('readonly', False)
    assert glb.access.flags == {'allowHardDelete': False, 'allowPublicSharing': False}


def test_only_an_explicit_true_turns_a_gate_on(monkeypatch):
    """A gate that is not exactly true (here a string) is off, never coerced on."""

    class _StringGates(_NoneView):
        def get(self, key, default=None):
            return 'true' if key in self._keys else self._view.get(key, default)

    glb, _instance, _server = _control(
        monkeypatch,
        'rocketride.tool_onedrive',
        {'onedriveAccess': 'write'},
        view=lambda config: _StringGates(config, ('allowHardDelete', 'allowPublicSharing')),
    )

    assert glb.access.flags == {'allowHardDelete': False, 'allowPublicSharing': False}


def test_a_tier_the_service_does_not_offer_fails_the_start_without_echoing_it(monkeypatch):
    """The tier is checked before any credential is fetched; the message names the setting, never its value."""

    class _AdminTier(_NoneView):
        def get(self, key, default=None):
            return 'admin-tier' if key == 'onedriveAccess' else self._view.get(key, default)

    with pytest.raises(ValueError, match='access setting names no access level') as raised:
        _control(monkeypatch, 'rocketride.tool_onedrive', {}, view=lambda config: _AdminTier(config, ()))
    assert 'admin-tier' not in str(raised.value)


@pytest.mark.parametrize('tier', [False, 0, [], {}], ids=['false', 'zero', 'list', 'object'])
def test_a_tier_that_is_not_a_string_fails_the_start_rather_than_taking_the_widest(monkeypatch, tier):
    """A falsy tier that is not a string is refused: read as absent it would reach the service's default, write."""

    class _OddTier(_NoneView):
        def get(self, key, default=None):
            return tier if key == 'onedriveAccess' else self._view.get(key, default)

    with pytest.raises(ValueError, match='access setting names no access level'):
        _control(monkeypatch, 'rocketride.tool_onedrive', {}, view=lambda config: _OddTier(config, ()))


# ==== A call: held to the control's tier and gates ==================================


@pytest.mark.parametrize(
    ('logical_type', 'check'),
    [
        ('rocketride.tool_onedrive', 'onedrive_check_connection'),
        ('rocketride.tool_outlook_mail', 'outlook_mail_check_connection'),
    ],
)
def test_the_connection_check_refuses_a_call_that_sends_the_tier(monkeypatch, logical_type, check):
    """The diagnostics' own catch-all never swallows the refusal: the call is refused, not answered at the control's tier."""
    setting = SERVICES[logical_type][2]
    glb, instance_module, _server = _control(monkeypatch, logical_type, {setting: 'readonly'})

    call = bind_call(instance_module.IInstance(), glb, {setting: 'write'})

    with pytest.raises(ConfigError, match='is not a parameter of this node'):
        getattr(call, check)({})


def test_a_call_that_sends_the_old_parameters_is_refused(monkeypatch):
    """A call's settings that still name the tier or a gate are refused when they are built."""
    glb, instance_module, _server = _control(monkeypatch, 'rocketride.tool_onedrive', {'onedriveAccess': 'readonly'})

    call = bind_call(instance_module.IInstance(), glb, WIDENING)

    with pytest.raises(ConfigError, match='is not a parameter of this node'):
        call.settings


def test_a_call_cannot_raise_the_tier_or_turn_a_gate_on(monkeypatch):
    """Whatever a call's settings say, every call is held to the control's read-only tier with its gates off."""
    glb, instance_module, _server = _control(monkeypatch, 'rocketride.tool_onedrive', {'onedriveAccess': 'readonly'})
    sent = []
    monkeypatch.setattr(instance_module, 'request', lambda *args, **kwargs: sent.append(args) or {})

    call = bind_call(instance_module.IInstance(), glb)
    # The call's settings say otherwise (as an old caller would send them)
    call._settings = {**glb.config, **WIDENING}

    assert call._access() is glb.access
    with pytest.raises(PermissionError, match='read-only'):
        call.onedrive_permanently_delete({'item': 'report.docx'})
    with pytest.raises(PermissionError, match='read-only'):
        call.onedrive_create_sharing_link({'item': 'report.docx', 'scope': 'anonymous'})
    assert sent == []


def test_a_write_control_keeps_its_gates_whatever_a_call_says(monkeypatch):
    """At the write tier the gates still hold: a call cannot turn on permanent delete or anonymous links."""
    glb, instance_module, _server = _control(monkeypatch, 'rocketride.tool_onedrive', {'onedriveAccess': 'write'})
    sent = []
    monkeypatch.setattr(instance_module, 'request', lambda *args, **kwargs: sent.append(args) or {})

    call = bind_call(instance_module.IInstance(), glb)
    call._settings = {**glb.config, **WIDENING}

    with pytest.raises(PermissionError, match='allowHardDelete'):
        call.onedrive_permanently_delete({'item': 'report.docx'})
    with pytest.raises(PermissionError, match='allowPublicSharing'):
        call.onedrive_create_sharing_link({'item': 'report.docx', 'scope': 'anonymous'})
    assert sent == []


def test_a_control_that_turns_a_gate_on_lets_every_call_use_it(monkeypatch):
    """The gate is the control's: turned on in its config, a call with no settings of its own may use it."""
    glb, instance_module, _server = _control(
        monkeypatch, 'rocketride.tool_onedrive', {'onedriveAccess': 'write', 'allowHardDelete': True}
    )
    sent = []
    monkeypatch.setattr(instance_module, 'request', lambda *args, **kwargs: sent.append(args) or {})

    call = bind_call(instance_module.IInstance(), glb)

    assert call.onedrive_permanently_delete({'item': 'report.docx'}) == {'permanentlyDeleted': 'report.docx'}
    assert [(method, path.endswith('/permanentDelete')) for _auth, method, path in sent] == [('POST', True)]


def test_a_call_on_an_unstarted_control_is_refused():
    """Before the start the control holds no access level, so no call is admitted by it."""
    _base, instance_module = _fresh('nodes.tool_microsoft_365.IGlobal', 'nodes.tool_microsoft_365.onedrive.IInstance')
    call = instance_module.IInstance()
    call.IGlobal = SimpleNamespace(access=None)

    with pytest.raises(RuntimeError, match='has not started'):
        call._access()
