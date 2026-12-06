# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Bedrock's first call names what AWS refused in one fixed sentence, and a model id is never prefixed twice (R418).

Save time no longer calls Bedrock, so the first call is where a refused key, a
region that is no region, a model the region lacks, throttling, a timeout or an
unreachable endpoint shows. Each kind is one fixed sentence naming the node's
field to check; AWS's text and the endpoint URL stay on the cause. An id that
already names an inference profile (``us.``), or an ARN, is called as given.
"""

from __future__ import annotations

import importlib.util
import os

import pytest

pytest.importorskip('langchain_aws')

from botocore.exceptions import (  # noqa: E402
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    InvalidRegionError,
    NoRegionError,
    ReadTimeoutError,
)

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock', 'bedrock.py'
)

#: Text AWS's errors carry, which no sentence may copy.
_AWS_TEXT = 'https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse'


def _module():
    """The node's driver module, loaded under a name of its own."""
    spec = importlib.util.spec_from_file_location('_llm_bedrock_first_use_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _client_error(code: str, message: str = _AWS_TEXT) -> ClientError:
    """A botocore ClientError as Bedrock answers one."""
    return ClientError({'Error': {'Code': code, 'Message': message}}, 'Converse')


def _cases(bedrock):
    """Each kind of failure and the sentence it is shown as."""
    return [
        (_client_error('UnrecognizedClientException'), bedrock.FIRST_USE_KEY_REFUSED),
        (_client_error('InvalidSignatureException'), bedrock.FIRST_USE_KEY_REFUSED),
        (_client_error('ExpiredTokenException'), bedrock.FIRST_USE_KEY_REFUSED),
        (_client_error('AccessDeniedException'), bedrock.FIRST_USE_ACCESS_DENIED),
        (_client_error('ThrottlingException'), bedrock.FIRST_USE_THROTTLED),
        (_client_error('ServiceQuotaExceededException'), bedrock.FIRST_USE_THROTTLED),
        (_client_error('ResourceNotFoundException'), bedrock.FIRST_USE_MODEL_UNAVAILABLE),
        (
            _client_error('ValidationException', 'The provided model identifier is invalid.'),
            bedrock.FIRST_USE_MODEL_UNAVAILABLE,
        ),
        (
            _client_error('ValidationException', "Invocation with on-demand throughput isn't supported."),
            bedrock.FIRST_USE_MODEL_UNAVAILABLE,
        ),
        (InvalidRegionError(region_name='us-mars-1'), bedrock.FIRST_USE_UNKNOWN_REGION),
        (NoRegionError(), bedrock.FIRST_USE_UNKNOWN_REGION),
        (ConnectTimeoutError(endpoint_url=_AWS_TEXT), bedrock.FIRST_USE_TIMED_OUT),
        (ReadTimeoutError(endpoint_url=_AWS_TEXT), bedrock.FIRST_USE_TIMED_OUT),
        (EndpointConnectionError(endpoint_url=_AWS_TEXT), bedrock.FIRST_USE_UNREACHABLE),
    ]


def test_each_kind_of_failure_is_one_fixed_sentence_with_aws_text_on_the_cause():
    bedrock = _module()
    chat = bedrock.Chat.__new__(bedrock.Chat)
    for error, sentence in _cases(bedrock):
        mapped = chat.map_exception(error)
        assert isinstance(mapped, ValueError) and str(mapped) == sentence, error
        assert mapped.__cause__ is error
        assert _AWS_TEXT not in str(mapped) and 'amazonaws' not in str(mapped)


def test_a_failure_langchain_aws_wrapped_is_found_through_the_cause_chain():
    bedrock = _module()
    chat = bedrock.Chat.__new__(bedrock.Chat)
    inner = _client_error('UnrecognizedClientException')
    try:
        try:
            raise inner
        except ClientError as error:
            raise ValueError(f'Error raised by bedrock service: {error}') from error
    except ValueError as error:
        wrapped = error
    mapped = chat.map_exception(wrapped)

    assert str(mapped) == bedrock.FIRST_USE_KEY_REFUSED and mapped.__cause__ is wrapped


def test_any_other_failure_is_left_to_the_base_mapping():
    bedrock = _module()
    chat = bedrock.Chat.__new__(bedrock.Chat)
    for error in (_client_error('ValidationException', 'max_tokens must be at least 1'), RuntimeError('boom')):
        assert chat.map_exception(error) is error


@pytest.mark.parametrize(
    'model, expected',
    [
        ('anthropic.claude-sonnet-4-20250514-v1:0', 'us.anthropic.claude-sonnet-4-20250514-v1:0'),
        ('us.anthropic.claude-sonnet-4-20250514-v1:0', 'us.anthropic.claude-sonnet-4-20250514-v1:0'),
        ('global.anthropic.claude-sonnet-4-20250514-v1:0', 'global.anthropic.claude-sonnet-4-20250514-v1:0'),
        (
            'arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-4',
            'arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-4',
        ),
    ],
)
def test_a_model_id_is_prefixed_once_and_an_arn_or_a_profile_is_called_as_given(model, expected):
    assert _module()._bedrock_model_id(model, 'us.') == expected
