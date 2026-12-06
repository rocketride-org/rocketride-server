# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Bedrock signs with the node's two keys and nothing the environment holds (R424).

A blank key used to leave the credentials to boto3's default chain (the
environment, ~/.aws, the instance role), so the node is refused before any
client is built. With both keys set, langchain-aws would still read
AWS_SESSION_TOKEN and AWS_BEARER_TOKEN_BEDROCK, and botocore prefers that bearer
token to the keys; an AWS_ENDPOINT_URL_* variable would move the endpoint. These
tests set every one of those variables and check that the request is signed with
the node's keys for AWS's own endpoint. They build the real driver and the real
langchain-aws and botocore objects; the request is stopped before it is sent.
"""

from __future__ import annotations

import importlib.util
import os
from unittest.mock import MagicMock

import pytest

pytest.importorskip('langchain_aws')

import rocketlib  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock', 'bedrock.py'
)

#: What the environment offers in place of the node's credentials and endpoint.
_ENVIRONMENT = {
    'AWS_ACCESS_KEY_ID': 'AKIDFROMENVIRONMENT',
    'AWS_SECRET_ACCESS_KEY': 'secret-from-environment',
    'AWS_SESSION_TOKEN': 'session-token-from-environment',
    'AWS_BEARER_TOKEN_BEDROCK': 'bearer-token-from-environment',
    'AWS_ENDPOINT_URL': 'https://endpoint-from-environment.example',
    'AWS_ENDPOINT_URL_BEDROCK_RUNTIME': 'https://runtime-from-environment.example',
}


class _Stopped(Exception):
    """Raised in place of sending the request, once it has been signed."""


@pytest.fixture
def environment(monkeypatch):
    """Every AWS variable the SDKs would read, set."""
    for name, value in _ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


def _module():
    """The node's driver module, loaded under a name of its own."""
    spec = importlib.util.spec_from_file_location('_llm_bedrock_no_environment_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _view(access_key='AKIDEXAMPLE', secret_key='secret-example'):
    """A custom-model config with the given keys, resolved through the engine's schema as the node reads it."""
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'anthropic.claude-3-haiku-20240307-v1:0',
            'modelTotalTokens': 200000,
            'modelOutputTokens': 8192,
        },
        'accessKey': access_key,
        'secretKey': secret_key,
        'region': 'us-east-1',
    }
    schema = rocketlib.getServiceSchema('llm_bedrock')
    assert schema is not None, 'llm_bedrock is not registered with the engine'
    return resolveConfig(schema, config)


def _signed_request(llm):
    """Sign one InvokeModel request with ``llm``'s client and return it, never sending it."""
    captured = {}

    def stop(request, **kwargs):
        captured['request'] = request
        raise _Stopped()

    llm.client.meta.events.register('before-send.bedrock-runtime.InvokeModel', stop)
    with pytest.raises(_Stopped):
        llm.client.invoke_model(modelId='anthropic.claude-3-haiku-20240307-v1:0', body=b'{}')
    return captured['request']


@pytest.mark.parametrize(
    ('access_key', 'secret_key'),
    [('  ', 'secret-example'), ('AKIDEXAMPLE', '\t'), ('  ', '  ')],
)
def test_a_blank_key_is_refused_before_any_client(monkeypatch, environment, access_key, secret_key):
    """A key blank after strip stops the node in our words; the environment's keys are never tried.

    An empty key never reaches the node: the resolver refuses a required field
    left empty (the next test). Whitespace passes the resolver, so the node's own
    check is what stops it.
    """
    module = _module()
    monkeypatch.setattr(module, '_ChatBedrock', MagicMock())
    view = _view(access_key, secret_key)
    with pytest.raises(ValueError) as refused:
        module.Chat('llm_bedrock', view, {})
    assert str(refused.value) == "Amazon Bedrock: no AWS key: set the node's Access key and Secret key."
    assert 'AWS_' not in str(refused.value)
    module._ChatBedrock.assert_not_called()


@pytest.mark.parametrize(('access_key', 'secret_key'), [('', 'secret-example'), ('AKIDEXAMPLE', '')])
def test_an_empty_key_is_refused_by_the_resolver(environment, access_key, secret_key):
    """Both keys are required fields, so an empty one never reaches the driver."""
    with pytest.raises(ValueError, match='is required'):
        _view(access_key, secret_key)


def test_the_model_object_takes_no_token_from_the_environment(environment):
    """The session token and the Bedrock API key are the node's (none), not the environment's."""
    chat = _module().Chat('llm_bedrock', _view(), {})
    llm = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)

    assert llm.aws_session_token is None
    assert llm.bedrock_api_key is None
    assert llm.aws_access_key_id.get_secret_value() == 'AKIDEXAMPLE'


def test_the_request_is_signed_with_the_nodes_keys_for_aws_own_endpoint(environment):
    """SigV4 with the node's key, no session token, no bearer token, and the region's AWS endpoint."""
    chat = _module().Chat('llm_bedrock', _view(), {})
    request = _signed_request(chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024))

    authorization = request.headers['Authorization']
    if isinstance(authorization, bytes):
        authorization = authorization.decode()
    assert authorization.startswith('AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/')
    assert 'X-Amz-Security-Token' not in request.headers
    assert request.url.startswith('https://bedrock-runtime.us-east-1.amazonaws.com/')


def test_without_the_nodes_arguments_langchain_aws_would_take_the_bearer_token(environment):
    """The control: left to its defaults, ChatBedrock reads the bearer token and the session token."""
    from langchain_aws import ChatBedrock

    llm = ChatBedrock(
        model='anthropic.claude-3-haiku-20240307-v1:0',
        aws_access_key_id='AKIDEXAMPLE',
        aws_secret_access_key='secret-example',
        region='us-east-1',
    )
    assert llm.bedrock_api_key.get_secret_value() == 'bearer-token-from-environment'
    assert llm.aws_session_token.get_secret_value() == 'session-token-from-environment'
