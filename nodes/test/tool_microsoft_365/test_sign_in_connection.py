# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Microsoft 365 services sign in with their Microsoft 365 connection, never with anything in their own settings.

A sign-in service fetches its ``microsoft`` connection when the control starts and calls Graph with the access token
the server served. A grant left in the node's stored settings is not read. A call renews the token through the
calling instance's server once it nears its expiry. Each ``(app)`` service acts as an app through its Microsoft 365
users connection and asks for no sign-in. Nothing reaches a network.
"""

from __future__ import annotations

import importlib
import json
import sys
import time
import types

import pytest
from rocketlib.testing.credentials import StandInServer

#: A grant in the node's settings, written by hand: the node declares none and never uses one
STORED = {'access_token': 'stored-token', 'refresh_token': 'stored-refresh', 'expiry_date': 4102444800000}

#: The acting user, and the app a Microsoft 365 users connection holds
UPN = 'alice@contoso.com'
APP = {'tenantId': 'contoso.onmicrosoft.com', 'clientId': 'client-1', 'clientSecret': 'placeholder-client-secret'}

#: Each service's package and its access setting
SERVICES = [
    ('excel', 'excelAccess'),
    ('word', 'wordAccess'),
    ('onedrive', 'onedriveAccess'),
    ('outlook_mail', 'outlookMailAccess'),
    ('outlook_calendar', 'outlookCalendarAccess'),
]


def _served(token: str, *, expires_in: float = 3600) -> dict:
    """A Microsoft 365 connection's fields as the server serves them: the access part of the grant alone."""
    grant = {
        'access_token': token,
        'expiry_date': int((time.time() + expires_in) * 1000),
        'token_type': 'Bearer',
    }
    return {'grant': json.dumps(grant)}


#: The services with an (app) twin: every one but Excel, whose workbook API takes no app-only token
APP_SERVICES = [service for service in SERVICES if service[0] != 'excel']

#: What the Microsoft 365 connection allows in these tests: every level of every service
ALLOW_ALL = {'microsoft': {setting: '*' for _package, setting in SERVICES}}


class _Config(dict):
    """A control's resolved config: its settings by name, and the node's provider (``config.node``)."""

    def __init__(self, provider: str, settings: dict) -> None:
        super().__init__(settings)
        self.node = types.SimpleNamespace(provider=provider)


@pytest.fixture(autouse=True)
def _no_depends(monkeypatch):
    """The requirements install in beginGlobal is the engine's; here it does nothing."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *args, **kwargs: None))


def _begin(package: str, provider: str, settings: dict, server: StandInServer):
    """One control's IGlobal of ``package`` over ``settings``, its server ``server``, begun once."""
    module = importlib.import_module(f'nodes.tool_microsoft_365.{package}.IGlobal')

    class _Global(module.IGlobal):
        """The service's IGlobal with the control's config and server the engine would give it."""

    _Global.config = _Config(provider, settings)
    _Global.server = server
    glb = _Global()
    glb.beginGlobal()
    return glb


@pytest.mark.parametrize(('package', 'setting'), SERVICES)
def test_a_node_calls_graph_with_its_connections_token_and_never_a_grant_in_its_settings(package, setting):
    server = StandInServer({'microsoft': _served('connection-token')}, scopes=ALLOW_ALL)
    settings = {'authType': 'user', 'userAuth': json.dumps(STORED), setting: 'readonly'}
    glb = _begin(package, f'tool_{package}', settings, server)

    assert glb.auth.token() == 'connection-token'
    assert server.fetches == ['microsoft']
    glb.endGlobal()


def test_a_token_near_its_expiry_is_asked_for_again_through_the_calling_instance():
    # Within the five minutes the node renews before, outside the minute an expiring token is refused in
    first = _served('first-token', expires_in=200)
    stored = {'authType': 'user', 'userAuth': first['grant'], 'excelAccess': 'write'}
    glb = _begin('excel', 'tool_excel', stored, StandInServer({'microsoft': first}, scopes=ALLOW_ALL))
    instance_module = importlib.import_module('nodes.tool_microsoft_365.excel.IInstance')
    calling = StandInServer({'microsoft': _served('second-token')}, scopes=ALLOW_ALL)

    class _Instance(instance_module.IInstance):
        """A call's instance: the control's IGlobal, the call's settings and the call's server."""

        IGlobal = glb
        settings = stored
        server = calling

    assert _Instance.__new__(_Instance)._auth().token() == 'second-token'
    assert calling.fetches == ['microsoft']
    glb.endGlobal()


@pytest.mark.parametrize(('package', 'setting'), APP_SERVICES)
def test_an_app_service_acts_as_the_app_of_its_users_connection(package, setting):
    server = StandInServer({'microsoft_users': APP}, scopes={'microsoft_users': {'userPrincipalName': [UPN]}})
    settings = {
        'authType': 'user',
        'userAuth': json.dumps(STORED),
        'userPrincipalName': UPN,
        setting: 'readonly',
    }
    glb = _begin(package, f'tool_{package}_app', settings, server)

    assert server.fetches == ['microsoft_users']
    assert type(glb.auth).__name__ == 'AppOnlyAuth'
    glb.endGlobal()
