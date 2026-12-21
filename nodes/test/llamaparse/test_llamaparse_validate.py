# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving a LlamaParse node checks its config against the schema and its advanced block locally, and nothing else.

``validateConfig`` runs on the server's event loop, so it must never leave the
process: it imports no SDK, installs nothing and calls nobody; a connection's
key is tested in Agent Connections. A full validation (``syntaxOnly=False``)
reads the advanced JSON block against the options the node passes to
LlamaParse and warns, naming each option it will refuse at the call's start;
a config that does not fit the schema (a stored key among it) still raises
``ConfigError``.
"""

import importlib
import json
import socket
import sys
import types

import pytest
from rocketlib.config import ConfigError

_LOGICAL_TYPE = 'rocketride.llamaparse'


@pytest.fixture
def validator_module():
    """The node's validator module."""
    return importlib.import_module('nodes.llamaparse.IValidator')


@pytest.fixture
def no_network(monkeypatch):
    """Anything that would leave the process fails the test: a socket, the SDK, the requirements loader."""

    def refuse(*args, **kwargs):
        pytest.fail('validateConfig left the process')

    monkeypatch.setattr(socket.socket, 'connect', refuse)
    monkeypatch.setattr(socket, 'create_connection', refuse)
    monkeypatch.setattr(socket, 'getaddrinfo', refuse)
    # An import of the SDK fails (a None entry in sys.modules raises ImportError)
    monkeypatch.setitem(sys.modules, 'llama_parse', None)
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=refuse))


@pytest.fixture
def warnings(monkeypatch, validator_module):
    """The warnings the validator writes."""
    seen = []
    monkeypatch.setattr(validator_module, 'warning', seen.append)
    return seen


def _validator(module, conn_config):
    validator = module.IValidator()
    validator.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config)
    return validator


def _advanced(block):
    """A stored config in the advanced mode with ``block`` (a dict, dumped, or text as is)."""
    text = block if isinstance(block, str) else json.dumps(block)
    return {'configMode': 'advanced', 'advanced': {'advanced_config': text}}


@pytest.mark.parametrize(
    'config',
    [
        {},
        {'configMode': 'simple', 'simple': {'parse_mode': 'cost_effective'}},
        _advanced({'parse_mode': 'parse_page_with_llm', 'premium_mode': True, 'project_id': 'p1'}),
        _advanced(''),
    ],
)
def test_a_full_validation_makes_no_network_call_and_warns_on_nothing(no_network, validator_module, warnings, config):
    _validator(validator_module, config).validateConfig(syntaxOnly=False)

    assert warnings == []


def test_a_base_url_on_the_eu_host_is_warned_naming_the_region_to_choose(no_network, validator_module, warnings):
    config = _advanced({'base_url': 'https://api.cloud.eu.llamaindex.ai', 'parse_mode': 'parse_page_with_llm'})
    _validator(validator_module, config).validateConfig(syntaxOnly=False)

    (warned,) = warnings
    assert warned.startswith('LlamaParse: advanced configuration sets base_url')
    assert 'choose a LlamaParse connection for the Europe (EU) region' in warned and 'remove base_url' in warned
    assert 'llamaindex.ai' not in warned


def test_each_option_the_node_will_not_pass_is_warned(no_network, validator_module, warnings):
    block = {
        'custom_client': 'x',
        'vendor_multimodal_api_key': 'sk-REAL',
        'http_proxy': 'http://user:proxy-secret@proxy.example',
        'bogus': 1,
        'max_pages': 2,
        'api_key': 'llx-REAL',
    }
    _validator(validator_module, _advanced(block)).validateConfig(syntaxOnly=False)

    # The options LlamaParse takes for the job (a key and a proxy among them) are allowed; no value is quoted
    assert [warned.split(',')[0] for warned in warnings] == [
        'LlamaParse: advanced configuration sets custom_client',
        'LlamaParse: advanced configuration sets bogus',
        'LlamaParse: advanced configuration sets api_key',
    ]
    assert not any(secret in warned for warned in warnings for secret in ('sk-REAL', 'proxy-secret', 'llx-REAL'))


@pytest.mark.parametrize(
    'text, words',
    [
        ('{not json', 'advanced configuration is not valid JSON'),
        ('[1]', 'advanced configuration must be a JSON object'),
    ],
)
def test_a_block_that_is_no_json_object_is_warned(no_network, validator_module, warnings, text, words):
    _validator(validator_module, _advanced(text)).validateConfig(syntaxOnly=False)

    (warned,) = warnings
    assert warned.startswith(f'LlamaParse: {words}')


def test_a_base_url_on_another_host_is_warned_naming_the_custom_endpoint(no_network, validator_module, warnings):
    config = _advanced({'base_url': 'https://user:hunter2@llamacloud.internal'})
    _validator(validator_module, config).validateConfig(syntaxOnly=False)

    (warned,) = warnings
    assert "set that address as the Custom endpoint of the node's LlamaParse connection" in warned
    assert 'hunter2' not in warned and 'llamacloud.internal' not in warned


def test_a_syntax_only_validation_reads_no_block(no_network, validator_module, warnings):
    _validator(validator_module, _advanced({'base_url': 'https://elsewhere.example'})).validateConfig(syntaxOnly=True)

    assert warnings == []


@pytest.mark.parametrize('syntax_only', [False, True])
def test_a_stored_key_does_not_fit_the_schema(no_network, validator_module, syntax_only):
    # The key is the connection's now; a pipe that still holds one is converted first (legacy.dropped)
    with pytest.raises(ConfigError, match='api_key'):
        _validator(validator_module, {'api_key': 'llx-REAL-key'}).validateConfig(syntaxOnly=syntax_only)
