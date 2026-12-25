# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Google Workspace services sign in with their Google connection, never with anything in their own settings.

A node fetches its ``google`` connection when the control starts and, in the connection's ``user`` credential mode,
builds every tier's service from the access token the server served. A grant left in the node's stored settings is
not read. A call renews the token through the calling instance's server once it nears its expiry. (A connection in
its ``serviceAccount`` mode is ``test_service_account_mode.py``'s.) Nothing reaches a network: the services are built
by a stand-in that records the credential each is built from.
"""

from __future__ import annotations

import importlib
import json
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

#: A grant in the node's settings, written by hand: the node declares none and never uses one
STORED = {'access_token': 'stored-token', 'refresh_token': 'stored-refresh', 'expiry_date': 4102444800000}


def _served(token: str, *, expires_in: float = 3600) -> dict:
    """A Google connection's fields as the server serves them in its user mode: the access part of the grant alone."""
    grant = {
        'access_token': token,
        'expiry_date': int((time.time() + expires_in) * 1000),
        'scope': 'https://www.googleapis.com/auth/spreadsheets https://www.googleapis.com/auth/drive',
        'token_type': 'Bearer',
    }
    return {'credentialMode': 'user', 'grant': json.dumps(grant), 'scopes': ['sheets_write', 'drive_write']}


#: What the Google connection allows in these tests: every level of every service
ALLOW_ALL = {
    'google': {name: '*' for name in ('gmailAccess', 'driveAccess', 'sheetsAccess', 'docsAccess', 'calendarAccess')}
}


class _Config(dict):
    """A control's resolved config: its settings by name, and the node's provider (``config.node``)."""

    def __init__(self, provider: str, settings: dict) -> None:
        super().__init__(settings)
        self.node = SimpleNamespace(provider=provider)


def _token_of(args: tuple) -> str:
    """
    The access token a service was built with, whatever shape the build took it in.

    A credential object that answers ``token()``; else a settings mapping holding a ``userAuth`` grant.
    """
    for arg in args:
        if callable(getattr(arg, 'token', None)):
            return arg.token()
    for arg in args:
        if isinstance(arg, dict) and arg.get('userAuth'):
            return json.loads(arg['userAuth'])['access_token']
    return ''


@pytest.fixture
def lifecycle(monkeypatch):
    """The shared Google lifecycle, with the package install and the service build stood in; ``built`` records each build."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    module = importlib.import_module('nodes.tool_google_workspace.IGlobal')
    built: list = []

    def build_service(*args):
        built.append(args)
        return SimpleNamespace(_http=SimpleNamespace(), close=lambda: None)

    monkeypatch.setattr(module, 'build_service', build_service)
    return SimpleNamespace(built=built)


def _begin(package: str, provider: str, settings: dict, server: StandInServer):
    """One control's IGlobal of ``package`` over ``settings``, its server ``server``, begun once."""
    module = importlib.import_module(f'nodes.tool_google_workspace.{package}.IGlobal')

    class _Global(module.IGlobal):
        """The service's IGlobal with the control's config and server the engine would give it."""

    _Global.config = _Config(provider, settings)
    _Global.server = server
    glb = _Global()
    glb.beginGlobal()
    return glb


@pytest.mark.parametrize(
    ('package', 'provider'),
    [
        ('gmail', 'tool_gmail'),
        ('drive', 'tool_drive'),
        ('docs', 'tool_docs'),
        ('calendar', 'tool_calendar'),
        ('sheets', 'tool_sheets'),
    ],
)
def test_a_node_signs_in_with_its_connections_token_and_never_a_grant_in_its_settings(lifecycle, package, provider):
    server = StandInServer({'google': _served('connection-token')}, scopes=ALLOW_ALL)
    settings = {'authType': 'user', 'userAuth': json.dumps(STORED), f'{package}Access': 'readonly'}
    glb = _begin(package, provider, settings, server)

    glb.service_for('readonly')

    assert [_token_of(args) for args in lifecycle.built] == ['connection-token']
    assert server.fetches == ['google']
    glb.endGlobal()


def test_a_token_near_its_expiry_is_asked_for_again_through_the_calling_instance(lifecycle):
    first = _served('first-token', expires_in=60)
    started = StandInServer({'google': first}, scopes=ALLOW_ALL)
    # A stored grant beside it holds the same token: the start builds nothing from it, whatever reads it
    settings = {'authType': 'user', 'userAuth': first['grant'], 'sheetsAccess': 'write'}
    glb = _begin('sheets', 'tool_sheets', settings, started)
    instance_module = importlib.import_module('nodes.tool_google_workspace.sheets.IInstance')

    calling = StandInServer({'google': _served('second-token')}, scopes=ALLOW_ALL)

    class _Instance(instance_module.IInstance):
        """A call's instance: the control's IGlobal, the call's settings and the call's server."""

        IGlobal = glb
        settings = {'sheetsAccess': 'write'}
        server = calling

    _Instance.__new__(_Instance)._svc()

    assert calling.fetches == ['google']
    assert [_token_of(args) for args in lifecycle.built] == ['second-token']
    glb.endGlobal()


def test_a_level_the_connection_does_not_allow_refuses_the_start_naming_it(lifecycle):
    from rocketlib.credentials import CredentialRefused

    server = StandInServer({'google': _served('token')}, scopes={'google': {'driveAccess': ['readonly']}})
    with pytest.raises(CredentialRefused) as refused:
        _begin('drive', 'tool_drive', {'driveAccess': 'write'}, server)
    assert refused.value.code == 'not_allowed' and 'write' in str(refused.value)
    assert lifecycle.built == []
