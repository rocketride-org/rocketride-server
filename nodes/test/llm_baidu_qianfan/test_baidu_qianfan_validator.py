# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Baidu Qianfan save-time validation is syntax-only (R418): nothing it does leaves the process.

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check and the local checks (a model name blank once trimmed, a token
limit not above 0) and calls nothing: no SDK client, no ``depends``, no
socket. The node holds no key (a connection's key is tested in Agent
Connections), so there is nothing left to probe. Drives the real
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

from llm_baidu_qianfan import IValidator as qianfan_validator  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_baidu_qianfan'
_MODEL = 'ernie-4.5-turbo-128k'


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
    monkeypatch.setattr(qianfan_validator, 'warning', given.append)
    return given


def _validator(config: dict):
    """The node's validator over ``config``."""
    instance = qianfan_validator.IValidator()
    instance.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=config)
    return instance


@pytest.mark.parametrize(
    'config',
    [
        {'model': _MODEL},
        {'model': 'custom', 'custom': {'customModel': 'ernie-x', 'modelTotalTokens': 128000}},
    ],
    ids=['listed', 'custom'],
)
def test_a_full_validation_makes_no_call_and_warns_nothing(warnings, config):
    _validator(config).validateConfig(syntaxOnly=False)

    assert warnings == []


def test_a_custom_model_with_a_non_numeric_token_limit_is_refused_by_the_schema(warnings):
    config = {'model': 'custom', 'custom': {'customModel': 'ernie-x', 'modelTotalTokens': 'abc'}}
    with pytest.raises(ConfigError, match='modelTotalTokens'):
        _validator(config).validateConfig(syntaxOnly=False)


@pytest.mark.parametrize('key, value', [('apikey', 'qianfan-key'), ('serverbase', 'https://qianfan.baidubce.com/v2')])
def test_a_key_or_a_base_url_in_the_config_no_longer_fits_the_schema(warnings, key, value):
    with pytest.raises(ConfigError, match=key):
        _validator({'model': _MODEL, key: value}).validateConfig(syntaxOnly=False)


@pytest.mark.parametrize('syntax_only', [False, True])
def test_a_blank_custom_model_name_is_refused_by_the_schema(warnings, syntax_only):
    """The schema's required check counts a model name of nothing but whitespace as missing."""
    validator = _validator({'model': 'custom', 'custom': {'customModel': '   '}})
    with pytest.raises(ConfigError, match='"custom.customModel" is required'):
        validator.validateConfig(syntaxOnly=syntax_only)

    assert warnings == []


def test_syntax_only_skips_the_local_checks(warnings):
    # A view with no model name, which the local checks would warn about: the schema refuses
    # one in a stored config, so the view stands in for it
    validator = _validator({'model': _MODEL})
    validator._config_restricted = _View()

    validator.validateConfig(syntaxOnly=True)

    assert warnings == []


def test_a_token_limit_holding_a_placeholder_is_refused_by_the_schema(warnings):
    # A value holding ${...} is type-checked as written: text where the limit is a number is refused
    config = {'model': 'custom', 'custom': {'customModel': 'ernie-x', 'modelTotalTokens': '${ROCKETRIDE_QF_TOKENS}'}}
    with pytest.raises(ConfigError, match='"custom.modelTotalTokens" expects number, got str'):
        _validator(config).validateConfig(syntaxOnly=False)

    assert warnings == []


class _View(dict):
    """A resolved view holding what the schema would refuse, to reach the guards behind it."""

    node = types.SimpleNamespace(provider=_LOGICAL_TYPE)

    def overlay(self, _params):
        return self


@pytest.mark.parametrize(
    'view, words',
    [
        (_View(model=7), 'Baidu Qianfan model name must not be empty.'),
        (_View(), 'Baidu Qianfan model name must not be empty.'),
        (_View(model='ernie-x', modelTotalTokens=float('inf')), 'Token limit must be greater than 0'),
    ],
    ids=['model-not-text', 'model-missing', 'tokens-infinite'],
)
def test_a_value_of_the_wrong_type_is_a_warning_not_an_exception(warnings, view, words):
    validator = _validator({'model': _MODEL})
    validator._config_restricted = view

    validator.validateConfig(syntaxOnly=False)

    assert warnings == [words]
