# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Each Bedrock model object is built with the request values its model accepts.

Anthropic's models from Claude 4.7 on refuse a temperature other than the default
("API parameter deprecations", https://platform.claude.com/docs/en/about-claude/model-deprecations),
so their objects carry none; their adaptive thinking is always on and counts against
the output cap, so the cap is the model's declared maximum (AWS model cards, "Max output
tokens: 128K"). Every other model keeps temperature 0. The model's branch in the node's
services.json carries the difference; the settings each case resolves are the engine's,
from that file. langchain-aws is stood in for: the test reads what the driver passes to it.
"""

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


class _Recorder:
    """Stand-in for the driver's ``_ChatBedrock``: keeps the arguments it was built with."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.beta_use_converse_api = False


@pytest.fixture
def module(monkeypatch):
    """The node's driver module, loaded over stand-ins for langchain-aws and the dependency loader."""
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
    spec = importlib.util.spec_from_file_location('_llm_bedrock_request_values', os.path.join(_NODE_DIR, 'bedrock.py'))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    monkeypatch.setattr(loaded, '_ChatBedrock', _Recorder)
    return loaded


def _built(module, model, region='us-east-1'):
    """The arguments the driver builds the model object of a call on ``model`` in ``region`` with."""
    settings = resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': model, 'region': region})
    chat = module.Chat(_LOGICAL_TYPE, settings, {}, 'AKIDEXAMPLE', 'secret-example')
    with chat.calling(chat.resolve_call(settings)):
        return chat._llm_for().kwargs


@pytest.mark.parametrize(
    'model',
    [
        'anthropic.claude-sonnet-5-5',
        'anthropic.claude-opus-5-5',
        'anthropic.claude-opus-5',
        'anthropic.claude-sonnet-5',
        'anthropic.claude-haiku-5-5',
        'anthropic.claude-fable-5-1',
        'anthropic.claude-fable-5-2',
    ],
)
def test_a_claude_from_4_7_on_is_sent_no_temperature_and_room_to_think(module, model):
    """The object of a current Claude carries no temperature, and the model's whole output window."""
    kwargs = _built(module, model)

    assert kwargs['model'] == f'us.{model}'
    assert 'temperature' not in kwargs
    assert kwargs['max_tokens'] == 128000


@pytest.mark.parametrize('model', ['amazon.nova-2-lite-v1:0', 'anthropic.claude-haiku-4-5-20251001-v1:0'])
def test_a_model_that_takes_a_temperature_keeps_zero(module, model):
    """The node's default (Nova 2 Lite) and Claude Haiku 4.5 still get temperature 0."""
    kwargs = _built(module, model)

    assert kwargs['temperature'] == 0


# The cross-region inference profiles each model takes, as AWS's model cards
# (https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-2-lite.html, ...-nova-pro.html)
# and Anthropic's bedrock-runtime table
# (https://platform.claude.com/docs/en/build-with-claude/claude-on-amazon-bedrock-legacy) list them: no
# current Claude and not Nova 2 Lite takes ``apac.``; Tokyo takes ``jp.``, Sydney ``au.``.
@pytest.mark.parametrize(
    'model, region, called',
    [
        ('amazon.nova-2-lite-v1:0', 'us-east-1', 'us.amazon.nova-2-lite-v1:0'),
        ('amazon.nova-2-lite-v1:0', 'eu-central-1', 'eu.amazon.nova-2-lite-v1:0'),
        ('amazon.nova-2-lite-v1:0', 'ap-northeast-1', 'jp.amazon.nova-2-lite-v1:0'),
        ('anthropic.claude-opus-5-5', 'ap-northeast-1', 'jp.anthropic.claude-opus-5-5'),
        ('anthropic.claude-opus-5-5', 'ap-southeast-2', 'au.anthropic.claude-opus-5-5'),
        ('anthropic.claude-haiku-4-5-20251001-v1:0', 'ap-southeast-2', 'au.anthropic.claude-haiku-4-5-20251001-v1:0'),
        ('amazon.nova-pro-v1:0', 'ap-northeast-1', 'apac.amazon.nova-pro-v1:0'),
    ],
)
def test_the_model_is_called_through_a_profile_it_has_for_the_region(module, model, region, called):
    """The region's own profile when the model has it, else the wider one it has (Nova Pro: apac.)."""
    assert _built(module, model, region)['model'] == called


@pytest.mark.parametrize(
    'model, region',
    [
        ('anthropic.claude-opus-5-5', 'ap-southeast-1'),
        ('amazon.nova-2-lite-v1:0', 'ap-southeast-2'),
        ('anthropic.claude-fable-5-2', 'eu-west-1'),
        ('anthropic.claude-opus-5', 'ap-northeast-1'),
    ],
)
def test_a_region_the_model_has_no_profile_for_is_refused_in_a_sentence(module, model, region):
    """Nothing is built or sent: the sentence names the region and the profiles the model does have."""
    with pytest.raises(ValueError) as refused:
        _built(module, model, region)

    said = str(refused.value)
    assert said.startswith('Amazon Bedrock: ') and region in said
    assert 'global.' in said or 'us.' in said


def test_a_retired_model_keeps_the_regions_prefix_it_had(module):
    """A pipeline still on a retired Llama keeps the prefix the region gave it before."""
    assert _built(module, 'meta.llama3-3-70b-instruct-v1:0', 'ap-northeast-1')['model'] == (
        'apac.meta.llama3-3-70b-instruct-v1:0'
    )
