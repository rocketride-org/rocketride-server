# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Bedrock signs requests with accessKey and secretKey, each as written.

Nothing fills a ${...}, and no node refuses one: a key written that way reaches
the chat as its text, and the save-time check warns of nothing about it (AWS's
own reply is what the author sees). Drives the real driver and validator over
the engine-resolved schema.
"""

import importlib.util
import os
import sys
import types
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import resolveConfig

import ai.common.config as config_module

_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock')
_LOGICAL_TYPE = 'rocketride.llm_bedrock'
PLACEHOLDER = '${ROCKETRIDE_AWS_KEY}'


def _config(field):
    """A stored custom-model config whose ``field`` holds the ``${...}`` text."""
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'meta.llama3-3-70b-instruct-v1:0',
            'modelTotalTokens': 128000,
            'modelOutputTokens': 1024,
        },
        'accessKey': 'AKIDEXAMPLE',
        'secretKey': 'secret-example',
        'region': 'us-east-1',
    }
    config[field] = PLACEHOLDER
    return config


def _view(field):
    """The config as the node reads it: resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, _config(field))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_NODE_DIR, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _stub_sdks(monkeypatch):
    """The AWS client and the dependency loader never run."""
    langchain_aws = types.ModuleType('langchain_aws')
    langchain_aws.ChatBedrock = MagicMock()
    langchain_aws.ChatBedrockConverse = MagicMock()
    utils = types.ModuleType('langchain_aws.utils')
    utils.create_aws_client = MagicMock()
    langchain_aws.utils = utils
    depends = types.ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'langchain_aws', langchain_aws)
    monkeypatch.setitem(sys.modules, 'langchain_aws.utils', utils)
    monkeypatch.setitem(sys.modules, 'depends', depends)
    return langchain_aws


@pytest.mark.parametrize('field', ['accessKey', 'secretKey'])
def test_the_chat_takes_an_aws_key_holding_dollar_brace_as_written(monkeypatch, field, _stub_sdks):
    module = _load('_llm_bedrock_key_as_written_chat', 'bedrock.py')
    monkeypatch.setattr(module, '_ChatBedrock', MagicMock())
    try:
        chat = module.Chat(_LOGICAL_TYPE, _view(field), {})
    except ValueError as refused:
        pytest.fail(f'the chat refused the key: {refused}')
    held = chat._access_key if field == 'accessKey' else chat._secret_key
    assert held == PLACEHOLDER


@pytest.mark.parametrize('field', ['accessKey', 'secretKey'])
def test_the_save_time_check_says_nothing_of_an_aws_key_holding_dollar_brace(monkeypatch, field, _stub_sdks):
    warned = []
    # The node's own warnings, and the shared helper's while it existed
    monkeypatch.setattr(config_module, 'warning', warned.append, raising=False)
    module = _load('_llm_bedrock_key_as_written_validator', 'IValidator.py')
    monkeypatch.setattr(module, 'warning', warned.append)
    validator = module.IValidator()
    validator.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=_config(field))
    validator.validateConfig()
    assert warned == []
    _stub_sdks.ChatBedrock.assert_not_called()
