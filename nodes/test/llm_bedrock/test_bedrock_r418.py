# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Amazon Bedrock validates without leaving the process (R418).

``validateConfig`` runs on the server's event loop, so it keeps the schema check
and the checks that need no provider (an unfilled ${...} key, the model id's
shape) and calls nothing: no ChatBedrock, no boto3 client or session, no
dependency install, no socket, whatever the keys hold.
"""

import importlib.util
import os
import socket
import sys
import types
from unittest.mock import MagicMock

import pytest
from rocketlib.config import ConfigError

_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock')
_LOGICAL_TYPE = 'llm_bedrock'


def _refuse(what: str):
    """A stand-in that fails the test when anything reaches it."""

    def refuse(*args, **kwargs):
        raise AssertionError(f'{what} must not run at save time')

    return refuse


@pytest.fixture
def offline(monkeypatch):
    """Make every way out of the process fail: ChatBedrock, the installer and sockets."""
    langchain_aws = types.ModuleType('langchain_aws')
    langchain_aws.ChatBedrock = MagicMock(side_effect=AssertionError('ChatBedrock must not be built at save time'))
    depends = types.ModuleType('depends')
    depends.depends = _refuse('depends()')
    depends.load_depends = _refuse('load_depends()')
    boto3 = types.ModuleType('boto3')
    boto3.Session = _refuse('a boto3 session')
    boto3.client = _refuse('a boto3 client')
    monkeypatch.setitem(sys.modules, 'langchain_aws', langchain_aws)
    monkeypatch.setitem(sys.modules, 'boto3', boto3)
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.setattr(socket.socket, 'connect', _refuse('a socket connect'))
    monkeypatch.setattr(socket, 'create_connection', _refuse('a socket connection'))
    return langchain_aws


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_NODE_DIR, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config(**overrides) -> dict:
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'anthropic.claude-3-haiku-20240307-v1:0',
            'modelTotalTokens': 200000,
            'modelOutputTokens': 1024,
        },
        'accessKey': 'AKIDEXAMPLE',
        'secretKey': 'secret-example',
        'region': 'us-east-1',
    }
    config.update(overrides)
    return config


def _validator(monkeypatch, conn_config: dict):
    module = _load('_llm_bedrock_r418_validator', 'IValidator.py')
    warned: list = []
    monkeypatch.setattr(module, 'warning', warned.append)
    validator = module.IValidator()
    validator.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config)
    return validator, warned


# --- validate is syntax-only ------------------------------------------------


def test_validate_makes_no_call_to_aws(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, _config())
    validator.validateConfig(syntaxOnly=False)
    assert warned == []
    offline.ChatBedrock.assert_not_called()


@pytest.mark.parametrize('blank', [{'accessKey': '   '}, {'secretKey': '   '}, {'accessKey': ' ', 'secretKey': ' '}])
def test_a_blank_key_is_named_in_our_words_and_builds_no_client_or_session(offline, monkeypatch, blank):
    # The schema refuses empty keys; keys of spaces pass it. Whatever the keys hold,
    # save time builds nothing that could sign with them or with the server's identity,
    # and a blank key is named without any environment variable
    validator, warned = _validator(monkeypatch, _config(**blank))
    validator.validateConfig(syntaxOnly=False)
    assert warned == ["Amazon Bedrock: no AWS key: set the node's Access key and Secret key."]
    offline.ChatBedrock.assert_not_called()


def test_a_config_that_does_not_fit_the_schema_still_raises(offline, monkeypatch):
    validator, _warned = _validator(monkeypatch, _config(bogus=1))
    with pytest.raises(ConfigError):
        validator.validateConfig(syntaxOnly=False)


def test_a_model_id_without_a_provider_prefix_still_warns(offline, monkeypatch):
    config = _config()
    config['custom'] = dict(config['custom'], customModel='Claude-Haiku')
    validator, warned = _validator(monkeypatch, config)
    validator.validateConfig(syntaxOnly=False)
    assert warned == [
        "Enter a full Bedrock model identifier (e.g., 'anthropic.claude-3-7-sonnet-20250219-v1:0') or an ARN"
    ]
