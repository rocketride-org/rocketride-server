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
instead (``test_llm_glm_egress``). The node had no local check beside the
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


@pytest.mark.parametrize('syntax_only', [False, True])
def test_validate_calls_nothing_outside_the_process(no_network, syntax_only):
    _validator().validateConfig(syntaxOnly=syntax_only)


def test_a_custom_model_validates_without_calling_anything(no_network):
    _validator(model='custom', custom={'customModel': 'glm-9-preview'}).validateConfig()


def test_a_stale_model_value_is_a_hard_error(no_network):
    """A model id the schema does not list fails the resolver."""
    # The field and its options are named, never the rejected value (rocketlib's rule)
    with pytest.raises(ConfigError, match='"model" is set to a value that is not one of its options') as raised:
        _validator(model='glm-0').validateConfig()
    assert 'glm-0' not in str(raised.value)


@pytest.mark.parametrize('key, value', [('apikey', 'k'), ('serverbase', 'http://localhost:8000/v1')])
def test_a_key_or_server_url_the_node_no_longer_takes_is_a_hard_error(no_network, key, value):
    with pytest.raises(ConfigError, match=key):
        _validator(**{key: value}).validateConfig()


def test_the_validator_imports_no_sdk_or_probe_helper():
    """The probe's imports and helpers are gone with it."""
    source = Path(glm_validator.__file__).read_text(encoding='utf-8')
    for gone in ('from openai', 'import depends', 'warn_if_credential_unresolved', '_format_error', 'glm_endpoint'):
        assert gone not in source, gone
