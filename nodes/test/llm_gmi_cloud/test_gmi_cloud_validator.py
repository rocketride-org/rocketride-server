# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
GMI Cloud save-time validation is syntax-only: nothing it does leaves the process.

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check and the local checks and calls nothing: no SDK client, no
``depends``, no socket. The node holds no key (a connection's key is tested
in Agent Connections), so there is nothing left to probe. Drives the real
``IValidator`` over the engine-resolved schema.
"""

from __future__ import annotations

import socket
import sys
import types
from pathlib import Path

import httpx
import pytest
from rocketlib.config import ConfigError

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_gmi_cloud import IValidator as gmi_validator  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_gmi_cloud'
_SHARED_MODEL = 'deepseek-ai/DeepSeek-V3-0324'
_ON_DEMAND_MODEL = 'meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8'


def _left_the_process(*_args, **_kwargs):
    """Stands in for anything that would reach outside the process: the test fails on it."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def warnings(monkeypatch) -> list[str]:
    """Every door out of the process raises; returns the warnings the validator gives."""
    openai_module = types.ModuleType('openai')
    openai_module.__getattr__ = _left_the_process  # any `from openai import ...` fails the test
    monkeypatch.setitem(sys.modules, 'openai', openai_module)
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_left_the_process))
    monkeypatch.setattr(socket.socket, 'connect', _left_the_process)
    monkeypatch.setattr(socket, 'create_connection', _left_the_process)
    monkeypatch.setattr(socket, 'getaddrinfo', _left_the_process)
    monkeypatch.setattr(httpx.Client, 'send', _left_the_process)
    monkeypatch.setattr(httpx.AsyncClient, 'send', _left_the_process)
    given: list[str] = []
    monkeypatch.setattr(gmi_validator, 'warning', given.append)
    return given


def _validator(config: dict):
    """The node's validator over ``config``."""
    instance = gmi_validator.IValidator()
    instance.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=config)
    return instance


@pytest.mark.parametrize(
    'config',
    [
        {'model': _SHARED_MODEL},
        # A deploy-on-demand model needs no URL of the node's: the connection names its host
        {'model': _ON_DEMAND_MODEL},
        {'model': 'custom', 'custom': {'customModel': 'org/my-model'}},
    ],
    ids=['shared', 'on-demand', 'custom'],
)
def test_a_full_validation_makes_no_call_and_warns_nothing(warnings, config):
    _validator(config).validateConfig(syntaxOnly=False)

    assert warnings == []


def test_an_unlisted_model_is_a_hard_error(warnings):
    # The field and its options are named, never the rejected value (rocketlib's rule)
    with pytest.raises(ConfigError, match='"model" is set to a value that is not one of its options') as raised:
        _validator({'model': 'no-such-model'}).validateConfig(syntaxOnly=False)
    assert 'no-such-model' not in str(raised.value)


@pytest.mark.parametrize('key, value', [('apikey', 'gmi-key'), ('serverbase', 'https://my-deploy.gmi-serving.com/v1')])
def test_a_key_or_an_endpoint_in_the_config_no_longer_fits_the_schema(warnings, key, value):
    with pytest.raises(ConfigError, match=key):
        _validator({'model': _SHARED_MODEL, key: value}).validateConfig(syntaxOnly=False)


def test_a_custom_model_that_looks_like_a_vision_model_is_warned_about(warnings):
    _validator({'model': 'custom', 'custom': {'customModel': 'Qwen/Qwen2.5-VL-72B-Instruct'}}).validateConfig()

    assert warnings == [
        'This model appears to be a vision/multimodal model. For image input, use a vision node instead.'
    ]


def test_syntax_only_skips_the_local_checks(warnings):
    _validator({'model': 'custom', 'custom': {'customModel': 'Qwen/Qwen2.5-VL-72B-Instruct'}}).validateConfig(
        syntaxOnly=True
    )

    assert warnings == []


class _View(dict):
    """A resolved view holding what the schema would refuse, to reach the guards behind it."""

    node = types.SimpleNamespace(provider=_LOGICAL_TYPE)

    def overlay(self, _params):
        return self


@pytest.mark.parametrize('view', [_View(model=7), _View()], ids=['not-text', 'missing'])
def test_a_model_that_is_not_text_or_is_missing_raises_nothing(warnings, view):
    validator = _validator({'model': _SHARED_MODEL})
    validator._config_restricted = view

    validator.validateConfig(syntaxOnly=False)

    assert warnings == []
