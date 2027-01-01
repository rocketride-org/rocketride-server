# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Bedrock signs with its connection's two keys and nothing the environment holds.

A blank key would leave the credentials to boto3's default chain (the
environment, ~/.aws, the instance role), so the chat is refused before any
client is built; so is a blank Region, which boto3 would take from the host
(AWS_REGION, AWS_DEFAULT_REGION). With both keys set, langchain-aws would still read
AWS_SESSION_TOKEN and AWS_BEARER_TOKEN_BEDROCK, and botocore prefers that bearer
token to the keys; an AWS_ENDPOINT_URL_* variable would move the endpoint. These
tests set every one of those variables and check that the request is signed with
the connection's keys for AWS's own endpoint. They build the real driver and the real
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

#: What the environment offers in place of the connection's keys and the node's endpoint.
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


def _view():
    """A custom-model config, resolved through the engine's schema as the node reads it."""
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'anthropic.claude-3-haiku-20240307-v1:0',
            'modelTotalTokens': 200000,
            'modelOutputTokens': 8192,
        },
    }
    schema = rocketlib.getServiceSchema('rocketride.llm_bedrock')
    assert schema is not None, 'llm_bedrock is not registered with the engine'
    return resolveConfig(schema, config)


def _chat():
    """The node's driver on the config above and its connection's example keys."""
    return _module().Chat('llm_bedrock', _view(), {}, 'AKIDEXAMPLE', 'secret-example', region='us-east-1')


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
    """A key blank after strip stops the driver in our words; the environment's keys are never tried.

    The connection's form refuses a required key that is empty or only whitespace; the driver's own
    check holds a key handed to it to the same rule.
    """
    module = _module()
    monkeypatch.setattr(module, '_ChatBedrock', MagicMock())
    with pytest.raises(ValueError) as refused:
        module.Chat('llm_bedrock', _view(), {}, access_key, secret_key, region='us-east-1')
    assert str(refused.value) == (
        "Amazon Bedrock: no AWS key: set the AWS connection's Access key ID and Secret access key."
    )
    assert 'AWS_' not in str(refused.value)
    module._ChatBedrock.assert_not_called()


@pytest.mark.parametrize('region', [None, '', '  '])
def test_a_blank_region_is_refused_before_any_client(monkeypatch, environment, region):
    """A connection with no Region stops the driver in our words; the host's AWS_REGION is never taken.

    boto3 given no Region reads AWS_REGION, AWS_DEFAULT_REGION and ~/.aws/config, which are the host's,
    not the caller's.
    """
    monkeypatch.setenv('AWS_REGION', 'eu-west-1')
    monkeypatch.setenv('AWS_DEFAULT_REGION', 'eu-west-1')
    module = _module()
    monkeypatch.setattr(module, '_ChatBedrock', MagicMock())
    monkeypatch.setattr(module, 'create_aws_client', MagicMock())
    with pytest.raises(ValueError) as refused:
        module.Chat('llm_bedrock', _view(), {}, 'AKIDEXAMPLE', 'secret-example', region=region)
    assert str(refused.value) == "Amazon Bedrock: no AWS Region: set the AWS connection's Region."
    module.create_aws_client.assert_not_called()
    module._ChatBedrock.assert_not_called()


def test_the_clients_go_to_the_connections_region(monkeypatch):
    """Both boto3 clients are built for the Region the chat was handed, nothing else."""
    module = _module()
    monkeypatch.setattr(module, 'create_aws_client', MagicMock())
    module.Chat('llm_bedrock', _view(), {}, 'AKIDEXAMPLE', 'secret-example', region=' ap-northeast-1 ')
    built = module.create_aws_client.call_args_list
    assert [call.args[0] for call in built] == ['bedrock-runtime', 'bedrock']
    assert {call.kwargs['region_name'] for call in built} == {'ap-northeast-1'}


def test_the_model_object_takes_no_token_from_the_environment(environment):
    """The session token and the Bedrock API key are the node's (none), not the environment's."""
    chat = _chat()
    llm = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)

    assert llm.aws_session_token is None
    assert llm.bedrock_api_key is None
    assert llm.aws_access_key_id.get_secret_value() == 'AKIDEXAMPLE'


def test_the_request_is_signed_with_the_connections_keys_for_aws_own_endpoint(environment):
    """SigV4 with the connection's key, no session token, no bearer token, and the region's AWS endpoint."""
    chat = _chat()
    request = _signed_request(chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024))

    authorization = request.headers['Authorization']
    if isinstance(authorization, bytes):
        authorization = authorization.decode()
    assert authorization.startswith('AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/')
    assert 'X-Amz-Security-Token' not in request.headers
    assert request.url.startswith('https://bedrock-runtime.us-east-1.amazonaws.com/')


#: A Nova, which langchain-aws answers through the Converse API (chat_models/bedrock.py:921-925)
_NOVA = 'us.amazon.nova-2-lite-v1:0'

#: The LangSmith gateway's variables, which langchain-core reads for a Converse object's endpoint and key
_GATEWAY = {'LANGSMITH_GATEWAY': 'true', 'LANGSMITH_GATEWAY_API_KEY': 'gateway-key-from-environment'}


@pytest.mark.parametrize('gateway', [False, True], ids=['bearer-token', 'langsmith-gateway'])
def test_a_nova_call_goes_on_the_nodes_clients_and_builds_none_from_the_environment(
    environment, monkeypatch, tmp_path, gateway
):
    """
    A Nova call is signed with the connection's keys on the node's client, and langchain-aws builds no client.

    The AWS variables (``environment``), the proxy, CA-bundle and .netrc ones are all set. The one AWS
    call made is the Converse on the chat's runtime client. botocore still reads the proxy and CA-bundle
    variables for the node's own clients, a stated limit, so what is checked is which client sent.
    """
    import requests
    from botocore.client import BaseClient
    from langchain_aws.chat_models import bedrock as chat_bedrock
    from langchain_aws.chat_models import bedrock_converse
    from langchain_aws.llms import bedrock as llm_bedrock

    if gateway:
        for name, value in _GATEWAY.items():
            monkeypatch.setenv(name, value)
    # Every other variable a client could take a route, a trust root or a login from: proxies to an address
    # nothing answers on, CA bundles that do not exist, a .netrc login
    for name in ('HTTPS_PROXY', 'HTTP_PROXY'):
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    for name in ('REQUESTS_CA_BUNDLE', 'SSL_CERT_FILE'):
        monkeypatch.setenv(name, os.path.join(str(tmp_path), 'no-such-bundle.pem'))
    monkeypatch.setattr(requests.sessions, 'get_netrc_auth', lambda url, raise_errors=False: ('netrc-user', 'netrc-pw'))
    chat = _chat()

    # Every AWS call made, and on which client: only the chat's two may make one
    calls = []
    real_call = BaseClient._make_api_call

    def make_api_call(self, operation, params):
        calls.append((self, operation))
        return real_call(self, operation, params)

    monkeypatch.setattr(BaseClient, '_make_api_call', make_api_call)

    # Every client langchain-aws builds from here on, in each module that builds one for a chat model
    built = []
    for module in (chat_bedrock, bedrock_converse, llm_bedrock):

        def recorded(*args, _real=module.create_aws_client, **kwargs):
            built.append(kwargs)
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, 'create_aws_client', recorded)

    captured = {}

    def stop(request, **kwargs):
        captured['request'] = request
        raise _Stopped()

    chat._client.meta.events.register('before-send.bedrock-runtime.Converse', stop)
    try:
        llm = chat._build(_NOVA, 1024)
        with pytest.raises(_Stopped):
            llm.invoke('Say hello.')
    finally:
        chat.close()

    assert built == [], 'langchain-aws built a client of its own'
    assert [(client is chat._client, operation) for client, operation in calls] == [(True, 'Converse')]
    request = captured['request']
    authorization = request.headers['Authorization']
    if isinstance(authorization, bytes):
        authorization = authorization.decode()
    assert authorization.startswith('AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/')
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
