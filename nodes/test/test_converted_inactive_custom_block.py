# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An old block the pipe no longer selects never carries a key or a server URL into the converted pipe.

A pipe saved by an old node keeps a block for each profile it ever used: a
switch of the profile wrote one key and left the other profile's block in the
file, never read. Where that block's name is also a branch of the new schema
(the LLM ``custom`` profile and the ``custom`` branch, a model profile named
as its model), the converter keeps the block under that branch, so switching
back finds its values. It keeps it through the same rules as the block that
takes effect: the ``apikey`` and ``serverbase`` the node dropped go, with one
warning naming them, an old ``model`` takes its new name (``customModel``),
and a key the schema has no place for goes too, since the resolver rejects an
unknown key under any branch. A server URL in such a block is never read, so
it never refuses the pipe: only the blocks that take effect are checked.

These run the real converter over each node's real definition (the engine's,
read from this tree's services.json): the five LLM nodes converted onto their
provider's connection type, and every node converted earlier whose old
profile names are also branch names of its new schema.
"""

import json

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

#: A key pasted into an old block, which must never reach the converted pipe.
SECRET = 'sk-REAL-left-in-an-old-block'

#: A self-hosted server's URL, which would refuse the pipe were the block read.
LOCAL = 'http://localhost:8000/v1'

#: The five LLM nodes converted onto their provider: (logical type, the profile the pipe
#: selects, an old block left by an earlier selection whose name is also a new branch).
CONVERTED_LLMS = [
    ('llm_glm', 'glm-5-2', 'custom'),
    ('llm_kimi', 'kimi-k2-6', 'kimi-k2'),
    ('llm_minimax', 'minimax-m2', 'custom'),
    ('llm_gmi_cloud', 'deepseek-v3', 'custom'),
    ('llm_baidu_qianfan', 'ernie-4-5-turbo-128k', 'custom'),
]

#: Nodes converted earlier whose definition declares a credential and whose old profile names
#: are also branch names, the same shape: (logical type, selected profile, old block).
EARLIER = [
    ('accessibility_describe', 'gemini-2.5-flash', 'gemini-2.0-flash'),
    ('tts_elevenlabs', 'eleven_multilingual_v2', 'eleven_v3'),
    ('tts_openai', 'gpt-4o-mini-tts', 'tts-1'),
    ('tts_rime', 'coda', 'arcana'),
    ('embedding_openai', 'text-embedding-3-small', 'text-embedding-3-large'),
    ('llm_anthropic', 'claude-sonnet-4-6', 'custom'),
    ('llm_deepseek', 'cloud-reasoner', 'deepseek-r1'),
    ('llm_gemini', 'gemini-3_1-pro-preview', 'custom'),
    ('llm_mistral', 'mistral-large', 'custom'),
    ('llm_openai', 'openai-5-2', 'custom'),
    ('llm_nebius', 'llama-3-3-70b', 'custom'),
    ('llm_perplexity', 'sonar', 'sonar-pro'),
    ('llm_qwen', 'qwen-flash', 'qwen-max'),
    ('llm_xai', 'grok-3', 'custom'),
    ('rerank_cohere', 'rerank-english-v3.0', 'custom'),
]


def _registered(logical_type):
    """The engine serves this tree's definition of the node, with its credential."""
    definition = rocketlib.getServiceDefinition(logical_type)
    assert definition is not None, f'{logical_type} is not registered with the engine'
    assert definition.get('credentials'), f'{logical_type}: the engine reads another tree'


def _convert(logical_type, config):
    """Convert one component of ``logical_type`` through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'node_1', 'provider': logical_type, 'name': 'Node', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


# =============================================================================
# llm_glm by name: the review's case
# =============================================================================


def test_an_old_custom_block_left_behind_keeps_its_model_and_loses_its_key_and_url():
    _registered('llm_glm')
    config = {'profile': 'glm-5-2', 'custom': {'model': 'm', 'apikey': SECRET, 'serverbase': LOCAL}}
    result, kept = _convert('llm_glm', config)

    assert not result.errors
    assert kept == {'custom': {'customModel': 'm'}}
    assert (
        'removed custom.apikey, custom.serverbase from the settings of a profile the pipe does not select '
        '(llm_glm keeps no such setting there)'
    ) in _messages(result.warnings)
    assert SECRET not in json.dumps(result.as_body())


@pytest.mark.parametrize('block', ['glm-5', 'glm-5-turbo'])
def test_an_old_model_block_left_behind_loses_its_key_and_url(block):
    """GLM-5 and GLM-5 Turbo were profiles and are model branches: the same rule."""
    _registered('llm_glm')
    result, kept = _convert('llm_glm', {'profile': 'glm-5-2', block: {'apikey': SECRET, 'serverbase': LOCAL}})

    assert not result.errors
    assert 'apikey' not in json.dumps(kept) and 'serverbase' not in json.dumps(kept)
    assert SECRET not in json.dumps(result.as_body())


def test_the_selected_custom_block_on_a_server_of_its_own_is_still_refused():
    _registered('llm_glm')
    config = {'profile': 'custom', 'custom': {'model': 'm', 'apikey': SECRET, 'serverbase': LOCAL}}
    result, kept = _convert('llm_glm', config)

    assert result.errors
    assert kept == config and not result.touched


# =============================================================================
# The five converted LLM nodes
# =============================================================================


@pytest.mark.parametrize('logical_type, profile, block', CONVERTED_LLMS)
def test_a_block_left_behind_holds_no_key_and_no_url_once_converted_and_is_not_refused(logical_type, profile, block):
    _registered(logical_type)
    config = {'profile': profile, block: {'model': 'my-model', 'apikey': SECRET, 'serverbase': LOCAL}}
    result, kept = _convert(logical_type, config)

    assert not result.errors, _messages(result.errors)
    text = json.dumps(kept)
    assert 'apikey' not in text and 'serverbase' not in text
    assert SECRET not in json.dumps(result.as_body())
    if block == 'custom':
        assert kept['custom'] == {'customModel': 'my-model'}


@pytest.mark.parametrize('logical_type, profile, block', CONVERTED_LLMS)
def test_the_selected_block_on_a_server_of_its_own_is_still_refused(logical_type, profile, block):
    _registered(logical_type)
    config = {'profile': block, block: {'model': 'my-model', 'apikey': SECRET, 'serverbase': LOCAL}}
    result, kept = _convert(logical_type, config)

    assert result.errors
    assert kept == config and not result.touched


# =============================================================================
# Nodes converted earlier: the same path, the same rule
# =============================================================================


@pytest.mark.parametrize('logical_type, profile, block', EARLIER)
def test_a_block_left_behind_on_an_earlier_converted_node_holds_no_key(logical_type, profile, block):
    _registered(logical_type)
    stored = {'apikey': SECRET}
    if block == 'custom' and logical_type.startswith('llm_'):
        stored['model'] = 'my-model'
    result, kept = _convert(logical_type, {'profile': profile, block: stored})

    assert not result.errors, _messages(result.errors)
    assert 'apikey' not in json.dumps(kept)
    assert SECRET not in json.dumps(result.as_body())
    if 'model' in stored:
        assert kept['custom'] == {'customModel': 'my-model'}
