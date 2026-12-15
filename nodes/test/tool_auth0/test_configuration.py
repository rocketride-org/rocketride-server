# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""Configuration and lifecycle tests without a running engine or Auth0 tenant."""

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest


NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_auth0'


@pytest.fixture
def node(monkeypatch):
    """Load the real Auth0 node and validation helpers with engine stubs."""
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IGlobalBase = type('IGlobalBase', (), {})
    rocketlib.IInstanceBase = type('IInstanceBase', (), {})
    rocketlib.OPEN_MODE = types.SimpleNamespace(CONFIG='config')
    rocketlib.warning = Mock()
    rocketlib.getServiceDefinition = Mock()
    rocketlib.IJson = type('IJson', (), {})

    def tool_function(**metadata):
        """Stub tool registration for tests that load the node without the engine."""

        def decorate(fn):
            """Attach tool metadata to the method for validation tests."""
            fn.__tool_meta__ = metadata
            return fn

        return decorate

    rocketlib.tool_function = tool_function
    depends = types.ModuleType('depends')
    depends.depends = Mock()
    for name, module in (
        ('rocketlib', rocketlib),
        ('ai', types.ModuleType('ai')),
        ('ai.common', types.ModuleType('ai.common')),
        ('depends', depends),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    common = NODE.parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common'
    get_config = Mock()
    rocketlib.IGlobalBase.server = types.SimpleNamespace(
        credentials=lambda kind: types.SimpleNamespace(fields=get_config(kind))
    )

    utils = types.ModuleType('ai.common.utils')
    helper = common / 'utils' / 'tool_args.py'
    helper_spec = importlib.util.spec_from_file_location('auth0_test_tool_args', helper)
    helper_module = importlib.util.module_from_spec(helper_spec)
    helper_spec.loader.exec_module(helper_module)
    utils.no_cookie_session = Mock()
    utils.normalize_tool_input = helper_module.normalize_tool_input
    utils.validate_tool_input_schema = helper_module.validate_tool_input_schema
    monkeypatch.setitem(sys.modules, 'ai.common.utils', utils)
    spec = importlib.util.spec_from_file_location(
        'auth0_test_node', NODE / '__init__.py', submodule_search_locations=[str(NODE)]
    )
    package = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, package)
    spec.loader.exec_module(package)
    package.IGlobal = importlib.import_module(spec.name + '.IGlobal').IGlobal
    package.IInstance = importlib.import_module(spec.name + '.IInstance').IInstance
    yield package, get_config, depends.depends, rocketlib.warning
    for name in list(sys.modules):
        if name.startswith('auth0_test_node.'):
            sys.modules.pop(name, None)


def test_service_configuration():
    """Validate read-only service registration and the connection type."""
    service = json.loads((NODE / 'services.json').read_text(encoding='utf-8'))
    assert service['protocol'] == 'tool_auth0://'
    assert service['path'] == 'nodes.tool_auth0'
    assert service['classType'] == ['tool'] and service['lanes'] == {}
    assert 'nosaas' not in service['capabilities']
    assert 'read-only' in ' '.join(service['description'])
    assert service['credentials']['type'] == 'auth0'


def test_lifecycle_and_safe_validation(node):
    """Exercise connection lookup, client startup, validation and cleanup."""
    package, get_config, depends, _ = node
    instance = package.IGlobal()
    get_config.return_value = {'domain': 'tenant.auth0.com', 'clientId': 'id', 'clientSecret': 'secret'}
    instance.beginGlobal()
    get_config.assert_called_once_with('auth0')
    depends.assert_called_once()
    client = instance.client
    assert client._config['clientSecret'] == 'secret'
    instance.endGlobal()
    assert instance.client is None and client._config == {}

    for overrides in (
        {'clientSecret': ''},
        {'clientSecret': '${ROCKETRIDE_AUTH0_CLIENT_SECRET}'},
        {'clientSecret': '<REDACTED>'},
    ):
        cfg = {'domain': 'tenant.auth0.com', 'clientId': 'id', 'clientSecret': 'secret'} | overrides
        get_config.return_value = cfg
        with pytest.raises(ValueError) as exc:
            instance.beginGlobal()
        assert exc.value.code == 'INVALID_INPUT'
        assert 'secret' not in str(exc.value).lower().replace('clientsecret', '')


@pytest.mark.parametrize('field', ['domain', 'clientId', 'clientSecret'])
def test_each_missing_credential_fails_safely(node, field):
    """Reject each missing credential before loading the HTTP dependency."""
    package, get_config, depends, _ = node
    instance = package.IGlobal()
    config = {
        'domain': 'tenant.auth0.com',
        'clientId': 'read-id',
        'clientSecret': 'read-private',
    }
    config.pop(field)
    get_config.return_value = config
    with pytest.raises(ValueError) as error:
        instance.beginGlobal()
    assert error.value.code == 'INVALID_INPUT'
    assert 'read-private' not in str(error.value)
    depends.assert_not_called()


def test_credentials_are_not_taken_from_process_environment(node, monkeypatch):
    """Require effective node credentials even when environment variables exist."""
    package, get_config, depends, _ = node
    for key in ('AUTH0_DOMAIN', 'AUTH0_CLIENT_ID', 'AUTH0_CLIENT_SECRET', 'ROCKETRIDE_AUTH0_CLIENT_SECRET'):
        monkeypatch.setenv(key, 'should-not-be-used')
    instance = package.IGlobal()
    get_config.return_value = {'domain': 'tenant.auth0.com', 'clientId': 'id'}
    with pytest.raises(ValueError):
        instance.beginGlobal()
    depends.assert_not_called()
