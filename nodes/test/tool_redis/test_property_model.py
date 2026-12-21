# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""The property model: the control's configuration builds the pool and scopes every call, each call reads its limits.

These read the node through the engine's resolved schema (``test.framework.controls``):
the definition flags the call's leaves as parameters an agent cannot set, the
control's ``config`` refuses them, ``IGlobal`` builds the pool from the
connection leaves alone and reads the namespace and the write gate from the
control's config, each call's store takes that namespace and gate and its
limits from the call's settings, and ``IValidator`` warns at save time about a
value the node would refuse.
"""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib.config import ConfigError
from test.framework.controls import (
    assert_config_refuses,
    assert_params,
    bind_call,
    control_config,
    resolved_config,
)
from test.mocks.redis_fake import FakeRedis
from nodes.tool_redis.IGlobal import IGlobal
from nodes.tool_redis.IInstance import IInstance
from nodes.tool_redis.IValidator import AUTH_MODE, CALL_KEYS, CONNECTION_KEYS, CONTROL_KEYS, IValidator
from nodes.tool_redis.redis_client import RedisNodeError

global_module = importlib.import_module('nodes.tool_redis.IGlobal')
validator_module = importlib.import_module('nodes.tool_redis.IValidator')
SERVICE = Path(__file__).parents[2] / 'src' / 'nodes' / 'tool_redis' / 'services.json'


def load_definition():
    """The node's services.json, without its // comment lines."""
    text = SERVICE.read_text(encoding='utf-8')
    return json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))


def control_for(monkeypatch, config, client=None):
    """A control started on ``config`` (the stored, path-addressed tree) over ``client``; returns it and its pool settings."""
    built = []
    client = client if client is not None else MagicMock()
    monkeypatch.setattr(
        global_module, 'create_client', lambda settings: built.append(settings) or (client, MagicMock())
    )
    control = IGlobal()
    control.glb = SimpleNamespace(connConfig=config, logicalType='rocketride.tool_redis', id='redis_1')
    control.beginGlobal()
    return control, built[-1]


def fake_control(monkeypatch, config):
    """A started control over an in-process FakeRedis."""
    client = FakeRedis()
    client.ping = lambda: True
    control, _ = control_for(monkeypatch, config, client)
    return control, client


# -- the definition ----------------------------------------------------------


def test_definition_uses_the_current_format():
    definition = load_definition()
    assert not {'preconfig', 'fields', 'shape'} & set(definition)
    assert definition['path'] == 'nodes.tool_redis'


def test_the_call_settings_are_parameters_an_agent_cannot_set():
    # The node's own settings: the tool_redis_connection.* fields are its Redis connection's, not settings
    definitions = load_definition()['propertyDefinitions']
    leaves = {name: leaf for name, leaf in definitions.items() if name.startswith('tool_redis.')}
    params = {name.split('.', 1)[1] for name, leaf in leaves.items() if leaf.get('param')}
    assert params == set(CALL_KEYS)
    assert all(leaves[f'tool_redis.{key}']['tool'] is False for key in CALL_KEYS)
    assert {name.split('.', 1)[1] for name in leaves} - params == set(CONNECTION_KEYS + CONTROL_KEYS + (AUTH_MODE,))


def test_the_namespace_and_the_write_gate_are_the_controls_config():
    """The control's config holds key_prefix and allow_writes (no longer params it refuses), and a call cannot send them."""
    config = control_config('rocketride.tool_redis', {'key_prefix': 'app:', 'allow_writes': True})
    assert (config.key_prefix, config.allow_writes) == ('app:', True)
    for key in CONTROL_KEYS:
        assert 'param' not in load_definition()['propertyDefinitions'][f'tool_redis.{key}']
        with pytest.raises(ConfigError):
            resolved_config('rocketride.tool_redis').overlay({key: 'tenant:' if key == 'key_prefix' else True})


def test_the_schema_flags_exactly_the_call_settings():
    assert_params('rocketride.tool_redis', CALL_KEYS, CALL_KEYS)


def test_the_control_config_refuses_every_call_setting():
    assert_config_refuses(control_config('rocketride.tool_redis'), CALL_KEYS)


# -- IGlobal: the pool from the control's configuration ------------------------


def test_the_pool_is_built_from_the_connection_leaves(monkeypatch):
    stored = {'host': 'redis.internal', 'port': 6390, 'db': 2, 'socket_timeout': 9, 'max_connections': 4}
    _, settings = control_for(monkeypatch, {**stored, 'key_prefix': 'app:'})
    assert (settings.host, settings.port, settings.db, settings.socket_timeout, settings.max_connections) == (
        'redis.internal',
        6390,
        2,
        9,
        4,
    )
    # The pool reads the connection leaves alone: the namespace keeps its default there
    assert settings.key_prefix == 'rr:'


def test_a_connection_value_the_node_refuses_fails_the_start(monkeypatch):
    with pytest.raises(RedisNodeError, match='not a URL'):
        control_for(monkeypatch, {'host': ''})


@pytest.mark.parametrize(
    'host', ['redis://elsewhere', 'redis://user:pw@127.0.0.1', '127.0.0.1/x', 'rediss://user:secret@redis.example']
)
def test_a_host_the_node_refuses_fails_the_start_in_the_schemas_words(monkeypatch, host):
    """A URL other than rediss://, a login or a path in the host is refused while the config resolves.

    That is what validate, publish and a start run, so such a pipeline no longer starts and fails on its
    first call; no pool is built.
    """
    with pytest.raises(ConfigError, match=r'"host" must be a hostname or IP address with no port'):
        control_for(monkeypatch, {'host': host})


def test_the_control_reads_its_namespace_and_write_gate(monkeypatch):
    control, _ = control_for(monkeypatch, {'key_prefix': 'app:', 'allow_writes': True})
    assert (control.key_prefix, control.allow_writes) == ('app:', True)


@pytest.mark.parametrize('stored', [{}, {'allow_writes': None}, {'allow_writes': False}])
def test_writes_are_off_unless_the_config_turns_them_on(monkeypatch, stored):
    """Only an explicit true turns writes on; a config without the key, or one that gives None, keeps them off."""
    control, _ = control_for(monkeypatch, stored)
    assert control.allow_writes is False
    # An absent namespace is the schema's default one
    assert control.key_prefix == 'rr:'


def test_a_config_view_that_gives_none_keeps_writes_off_and_the_default_namespace(monkeypatch):
    """A view that hands back None, as one the schema's default never filled would, widens nothing."""

    class _NoneScope:
        def __init__(self, view):
            self._view = view

        def __getitem__(self, key):
            return None if key in CONTROL_KEYS else self._view[key]

        def __contains__(self, key):
            return key in self._view

        def get(self, key, default=None):
            return None if key in CONTROL_KEYS else self._view.get(key, default)

    real = IGlobal.config
    monkeypatch.setattr(IGlobal, 'config', property(lambda self: _NoneScope(real.fget(self))))
    control, _ = control_for(monkeypatch, {'key_prefix': 'app:', 'allow_writes': True})
    assert (control.key_prefix, control.allow_writes) == ('rr:', False)


def test_a_key_prefix_the_node_refuses_fails_the_start(monkeypatch):
    """The namespace is configuration: a prefix the node refuses stops the control, before any pool is built.

    The refusal is the resolver's now rather than the node's: the leaf carries the form in its
    schema, and a config is resolved before `beginGlobal` reads it. The words are the same ones the
    node used, because the leaf carries them as its `patternDescription`. The node's own rule is
    still what refuses an EMPTY prefix, which is absence to the resolver -- the case below.
    """
    with pytest.raises(ConfigError, match=r'"key_prefix" must be 1 to 128 literal ASCII characters'):
        control_for(monkeypatch, {'key_prefix': 'bad*:'})


def test_an_empty_key_prefix_fails_the_start_rather_than_take_the_whole_keyspace(monkeypatch):
    """An empty namespace is refused at start by the node's own rule, not read as the default or as every key; no pool is built."""
    built = []
    monkeypatch.setattr(global_module, 'create_client', lambda settings: built.append(settings))
    control = IGlobal()
    control.glb = SimpleNamespace(connConfig={'key_prefix': ''}, logicalType='rocketride.tool_redis', id='redis_1')
    with pytest.raises(RedisNodeError, match='key_prefix must be'):
        control.beginGlobal()
    assert built == [], 'a pool was built for a namespace the node refuses'


@pytest.mark.parametrize('value', ['true', 'True', 1, 'yes'])
def test_a_write_gate_that_is_not_a_boolean_keeps_writes_off(monkeypatch, value):
    """Only the boolean true turns writes on: a string or a number handed back by the config leaves them off."""

    class _Scope:
        def __init__(self, view):
            self._view = view

        def __getitem__(self, key):
            return value if key == 'allow_writes' else self._view[key]

        def __contains__(self, key):
            return key == 'allow_writes' or key in self._view

        def get(self, key, default=None):
            return value if key == 'allow_writes' else self._view.get(key, default)

    real = IGlobal.config
    monkeypatch.setattr(IGlobal, 'config', property(lambda self: _Scope(real.fget(self))))
    control, _ = control_for(monkeypatch, {})
    assert control.allow_writes is False


# -- IInstance: each call's store from the control's scope and the call's limits --


def test_a_call_cannot_widen_the_namespace_or_turn_writes_on(monkeypatch):
    """Every call stays in the control's namespace under its write gate, whatever the call's settings say."""
    control, client = fake_control(monkeypatch, {'key_prefix': 'app:', 'allow_writes': False})
    client.set('app:k', b'v')
    client.set('tenant:k', b'other')

    tenant = IInstance()
    tenant.IGlobal = control
    # A call's settings that say otherwise
    tenant._settings = resolved_config('rocketride.tool_redis', {'key_prefix': 'tenant:', 'allow_writes': True})

    assert tenant.redis_set({'key': 'k', 'value': 'w'})['error_code'] == 'permission_denied'
    assert tenant.redis_get({'key': 'k'})['value'] == 'v'
    assert tenant.redis_delete({'keys': ['k']})['error_code'] == 'permission_denied'
    assert (client.get('app:k'), client.get('tenant:k')) == (b'v', b'other')


def test_every_call_of_a_writing_control_writes_in_its_namespace(monkeypatch):
    control, client = fake_control(monkeypatch, {'key_prefix': 'app:', 'allow_writes': True})
    assert bind_call(IInstance(), control).redis_set({'key': 'k', 'value': 'v'})['stored']
    assert bind_call(IInstance(), control).redis_get({'key': 'k'})['value'] == 'v'
    assert client.get('app:k') == b'v'


def test_a_call_sets_its_own_expiry_default_and_value_cap(monkeypatch):
    control, _ = fake_control(monkeypatch, {'allow_writes': True})
    persistent = bind_call(IInstance(), control, {'default_ttl_seconds': 0})
    assert persistent.redis_set({'key': 'k', 'value': 'v'})['requested_ttl_seconds'] == 0
    capped = bind_call(IInstance(), control, {'max_value_bytes': 2})
    assert capped.redis_set({'key': 'k', 'value': 'abc'})['error_code'] == 'value_too_large'


def test_a_call_setting_the_node_refuses_fails_the_call_not_the_control(monkeypatch):
    control, client = fake_control(monkeypatch, {})
    refused = IInstance()
    refused.IGlobal = control
    # A call value the node's own checks refuse (a boolean is no byte count)
    refused._settings = {'max_value_bytes': True}
    result = refused.redis_get({'key': 'k'})
    assert (result['error_code'], result['outcome']) == ('invalid_input', 'not_applied')
    assert bind_call(IInstance(), control).redis_get({'key': 'k'})['success']


def test_a_call_without_a_started_control_reports_it():
    instance = IInstance.__new__(IInstance)
    instance.IGlobal = IGlobal.__new__(IGlobal)  # beginGlobal never ran
    instance._settings = {}
    assert instance.redis_get({'key': 'k'})['error_code'] == 'not_initialized'


# -- IValidator: the node's own checks at save time ----------------------------


def validator_for(config):
    """The IValidator the engine builds in CONFIG mode for ``config``."""
    validator = IValidator()
    validator.glb = SimpleNamespace(connConfig=config, logicalType='rocketride.tool_redis')
    return validator


@pytest.mark.parametrize(
    'config,expected',
    [
        # A value the node's own checks refuse, which would fail the start. key_prefix and a host
        # that is a URL are not here: their form is in the leaf's schema, so the resolver refuses
        # them before a warning can be made (the cases below). An empty host is absence to the
        # resolver, so the node's own check is what answers it.
        ({'host': ''}, 'host must be a nonempty hostname'),
    ],
)
def test_validator_warns_about_a_value_the_node_refuses(monkeypatch, config, expected):
    warnings = []
    monkeypatch.setattr(validator_module, 'warning', warnings.append)
    validator_for(config).validateConfig()
    assert len(warnings) == 1 and expected in warnings[0]
    assert 'secret' not in warnings[0]


def test_validator_accepts_the_defaults(monkeypatch):
    warnings = []
    monkeypatch.setattr(validator_module, 'warning', warnings.append)
    monkeypatch.setattr(validator_module, 'is_hosted', lambda: False)
    monkeypatch.setattr(validator_module, 'is_shared_host', lambda: False)
    validator_for({}).validateConfig()
    assert warnings == []


def test_the_validator_refuses_a_key_prefix_the_schema_refuses(monkeypatch):
    """Refused, not warned about: the form is the leaf's, so the resolver answers first."""
    warnings = []
    monkeypatch.setattr(validator_module, 'warning', warnings.append)

    with pytest.raises(ConfigError, match=r'"key_prefix" must be 1 to 128 literal ASCII characters'):
        validator_for({'key_prefix': 'bad*:'}).validateConfig()

    assert warnings == [], 'it was refused while the config resolved, so nothing was warned about'


def test_the_validator_refuses_a_host_the_schema_refuses(monkeypatch):
    """Refused, not warned about, and the refusal never repeats the login it carries."""
    warnings = []
    monkeypatch.setattr(validator_module, 'warning', warnings.append)

    with pytest.raises(ConfigError, match=r'"host" must be a hostname') as refused:
        validator_for({'host': 'rediss://user:secret@redis.example'}).validateConfig()

    assert 'secret' not in str(refused.value)
    assert warnings == []


def test_validator_checks_only_the_shape_when_asked(monkeypatch):
    """Shape mode drops the node's own judgements, not the schema's.

    The example is an empty host, which the node refuses and the schema reads as no value: a
    `pattern` IS the shape the schema asks for, so the resolver checks it in this mode as it checks
    a type or a bound, and a host that is a URL, or a bad `key_prefix`, would be refused here rather
    than passed over.
    """
    warnings = []
    monkeypatch.setattr(validator_module, 'warning', warnings.append)
    validator_for({'host': ''}).validateConfig(syntaxOnly=True)
    assert warnings == []
    with pytest.raises(ConfigError):
        validator_for({'unknown_key': 1}).validateConfig(syntaxOnly=True)
