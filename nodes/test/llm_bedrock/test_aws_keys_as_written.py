# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Bedrock signs requests with its connection's access key and secret key, each as written.

Nothing fills a ${...}, and the chat refuses none: a key written that way reaches
the chat as its text (AWS's own reply is what the author sees). Drives the real
driver over the engine-resolved schema.
"""

import contextlib
import importlib.util
import os
import sys
import types
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib.config import resolveConfig

_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock')
_LOGICAL_TYPE = 'rocketride.llm_bedrock'
PLACEHOLDER = '${ROCKETRIDE_AWS_KEY}'


def _view():
    """A stored custom-model config, resolved through the engine's schema as the node reads it."""
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'meta.llama3-3-70b-instruct-v1:0',
            'modelTotalTokens': 128000,
            'modelOutputTokens': 1024,
        },
    }
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, config)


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


@pytest.mark.parametrize('field', ['accessKeyId', 'secretAccessKey'])
def test_the_chat_takes_a_connections_aws_key_holding_dollar_brace_as_written(monkeypatch, field):
    module = _load('_llm_bedrock_key_as_written_chat', 'bedrock.py')
    monkeypatch.setattr(module, '_ChatBedrock', MagicMock())
    keys = {'accessKeyId': 'AKIDEXAMPLE', 'secretAccessKey': 'secret-example', field: PLACEHOLDER}
    try:
        chat = module.Chat(_LOGICAL_TYPE, _view(), {}, keys['accessKeyId'], keys['secretAccessKey'], region='us-east-1')
    except ValueError as refused:
        pytest.fail(f'the chat refused the key: {refused}')
    held = chat._access_key if field == 'accessKeyId' else chat._secret_key
    assert held == PLACEHOLDER


@pytest.mark.parametrize('token', ['session-example', None, ''])
def test_both_clients_sign_with_the_connections_session_token_and_nothing_else(monkeypatch, _stub_sdks, token):
    """Temporary credentials (AWS STS) carry a session token; a long-term key has none, and then none is sent.

    ``_create_client`` builds its own boto3 session directly, not through langchain-aws's
    ``create_aws_client`` (it takes no ``verify``, the only way to give a boto3 client the
    operator's CA - ``botocore_kwargs``), so what each real client signed with is read off
    the built client itself, not off a call to that helper.
    """
    module = _load('_llm_bedrock_session_token_chat', 'bedrock.py')
    monkeypatch.setattr(module, '_ChatBedrock', MagicMock())
    chat = None
    with contextlib.suppress(TypeError):
        chat = module.Chat(_LOGICAL_TYPE, _view(), {}, 'AKIDEXAMPLE', 'secret-example', token, region='us-east-1')
    clients = [chat._client, chat._bedrock_client] if chat is not None else []
    sent = [client._request_signer._credentials.token for client in clients]
    assert sent == [token or None] * 2
