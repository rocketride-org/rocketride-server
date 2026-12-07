# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A Bedrock model object shares boto3 clients only with one built with the same credentials.

The driver keeps one LangChain object per model and output window, and those objects
share boto3 clients so a model switch does not open new connections. A boto3 client
signs with the credentials and region it was made with, so it must never serve an
object built for other credentials. These tests build objects through the real driver
and the real langchain-aws classes; no request is sent and no key is used.
"""

from __future__ import annotations

import importlib.util
import os

import pytest

pytest.importorskip('langchain_aws')

import rocketlib  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock', 'bedrock.py'
)


def _chat():
    """Build the node's driver from a resolved config, as the node does."""
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'anthropic.claude-3-haiku-20240307-v1:0',
            'modelTotalTokens': 200000,
            'modelOutputTokens': 8192,
        },
        'accessKey': 'AKIDEXAMPLE',
        'secretKey': 'secret-example',
        'region': 'us-east-1',
    }
    schema = rocketlib.getServiceSchema('llm_bedrock')
    assert schema is not None, 'llm_bedrock is not registered with the engine'
    spec = importlib.util.spec_from_file_location('_llm_bedrock_client_sharing_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Chat('llm_bedrock', resolveConfig(schema, config), {})


def test_objects_built_with_the_same_credentials_share_their_clients():
    """A second model or output window reuses the first object's boto3 clients."""
    chat = _chat()
    first = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)
    second = chat._build('us.anthropic.claude-3-5-sonnet-20240620-v1:0', 2048)

    assert second.client is first.client
    assert second.bedrock_client is first.bedrock_client


def test_an_object_built_with_other_credentials_gets_its_own_clients():
    """Clients made for one set of credentials never serve an object built for another."""
    chat = _chat()
    first = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)

    # Other credentials in the same driver: as a per-caller credential would give it
    chat._access_key, chat._secret_key = 'AKIDOTHER', 'secret-other'
    other = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)
    assert other.client is not first.client

    # The first credentials still share with the first object
    chat._access_key, chat._secret_key = 'AKIDEXAMPLE', 'secret-example'
    again = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 2048)
    assert again.client is first.client


def test_another_region_gets_its_own_clients():
    """A boto3 client is bound to its region, so a region change opens new clients."""
    chat = _chat()
    first = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)
    chat.region = 'eu-west-1'
    other = chat._build('eu.anthropic.claude-3-haiku-20240307-v1:0', 1024)

    assert other.client is not first.client
