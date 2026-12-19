# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving a Kimi node checks its config against the schema and nothing else.

``validateConfig`` runs on the server's event loop, so it must never leave the
process: the old probe (a 1-token "Hi" to Moonshot AI, after loading the
node's requirements) is gone, and a connection's key is tested in Agent
Connections. These check that a full validation (``syntaxOnly=False``) opens
no socket, builds no SDK client and loads no requirements, and that a config
that does not fit the schema still raises ``ConfigError``. The node kept no
local check of its own: the schema's minimums cover the custom token limits.
"""

import socket
import sys
import types
from pathlib import Path

import openai
import pytest
from rocketlib.config import ConfigError

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_kimi import IValidator as kimi_validator  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_kimi'


@pytest.fixture
def no_network(monkeypatch):
    """Anything that would leave the process fails the test: a socket, an SDK client, the requirements loader."""

    def refuse(*args, **kwargs):
        pytest.fail('validateConfig left the process')

    monkeypatch.setattr(socket.socket, 'connect', refuse)
    monkeypatch.setattr(socket, 'create_connection', refuse)
    monkeypatch.setattr(socket, 'getaddrinfo', refuse)
    monkeypatch.setattr(openai.OpenAI, '__init__', refuse)
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=refuse))


@pytest.fixture
def warnings(monkeypatch):
    """The warnings the validator writes, if it imports the hook at all."""
    seen = []
    if hasattr(kimi_validator, 'warning'):
        monkeypatch.setattr(kimi_validator, 'warning', seen.append)
    return seen


def _validator(conn_config):
    validator = kimi_validator.IValidator()
    validator.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config)
    return validator


@pytest.mark.parametrize(
    'config',
    [
        {'model': 'kimi-k2.6'},
        {'model': 'moonshot-v1-8k'},
        {'model': 'custom', 'custom': {'customModel': 'kimi-k2-turbo-preview'}},
    ],
)
def test_a_full_validation_makes_no_network_call(no_network, warnings, config):
    _validator(config).validateConfig(syntaxOnly=False)

    assert warnings == []


@pytest.mark.parametrize(
    'config, match',
    [
        # The key and the server URL are the connection's now
        ({'model': 'kimi-k2.6', 'apikey': 'sk-REAL-key'}, 'apikey'),
        ({'model': 'kimi-k2.6', 'serverbase': 'https://api.moonshot.ai/v1'}, 'serverbase'),
        # A model the selector does not list belongs on the custom branch
        ({'model': 'no-such-model'}, 'model'),
    ],
)
@pytest.mark.parametrize('syntax_only', [False, True])
def test_a_config_that_does_not_fit_the_schema_still_raises(no_network, config, match, syntax_only):
    with pytest.raises(ConfigError, match=match):
        _validator(config).validateConfig(syntaxOnly=syntax_only)
