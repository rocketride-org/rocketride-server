# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving a GLM node checks its shape and leaves the process for nothing (R418).

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check (the resolver: a config that does not fit is a hard
``ConfigError``) and calls nothing: no request to Z.ai, no SDK client, no
``depends``. A refused key or an unknown model is named by the first call
instead. The node had no local check beside the
schema (its probe was the only other check), so none is kept here.
"""

import socket
import sys
import types
from pathlib import Path

import httpx
import openai
import pytest
from rocketlib.config import ConfigError

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_glm import IValidator as glm_validator  # noqa: E402

_LOGICAL_TYPE = 'llm_glm'


def _forbid(*_args, **_kwargs):
    """Anything that would leave the process fails the test."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def no_network(monkeypatch):
    """Every way out of the process raises: the SDK clients, httpx, a socket and depends."""
    monkeypatch.setattr(openai, 'OpenAI', _forbid)
    monkeypatch.setattr(openai, 'AsyncOpenAI', _forbid)
    monkeypatch.setattr(httpx.Client, 'send', _forbid)
    monkeypatch.setattr(httpx.AsyncClient, 'send', _forbid)
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_forbid))


def _validator(**config):
    """The validator over a stored config, as the engine builds it in CONFIG mode."""
    instance = glm_validator.IValidator()
    instance.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'model': 'glm-5.2', **config})
    return instance


def test_validate_calls_nothing_outside_the_process(no_network):
    # A syntax-only validation is a subset of the full one
    _validator().validateConfig(syntaxOnly=False)


@pytest.mark.parametrize('key, value', [('apikey', 'k'), ('serverbase', 'http://localhost:8000/v1')])
def test_a_key_or_server_url_the_node_no_longer_takes_is_a_hard_error(no_network, key, value):
    with pytest.raises(ConfigError, match=key):
        _validator(**{key: value}).validateConfig()
