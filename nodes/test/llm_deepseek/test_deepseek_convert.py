# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved DeepSeek pipe converts onto the DeepSeek API only, or is refused: never re-aimed.

The node now reaches only the DeepSeek API (its service declares a
``deepseek`` credential). Its Ollama-served models and the Custom model's
server URL are gone, and the node's ``legacy.refuse`` turns away a pipe saved
against any of them with one fixed message, before anything is dropped, so a
pipe meant for someone's own server never silently runs on DeepSeek's. A pipe
on the DeepSeek API loses its ``apikey`` and ``serverbase`` with the usual
warning. These run the real converter over the node's real schema and
definition (the engine's, read from this tree's services.json).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'llm_deepseek'

#: The node's own message for a self-hosted model or profile, which a refused pipe shows as written.
REFUSED = (
    "this node now reaches only DeepSeek's API; for your own server use the OpenAI-compatible node "
    'with an OpenAI-compatible connection'
)

#: Its message for a server URL that is not DeepSeek's API (a ${VAR} included): the way back to the API first.
REFUSED_SERVER = (
    "this node now reaches only DeepSeek's API: remove the serverbase to use DeepSeek's API, or for your "
    'own server use the OpenAI-compatible node with an OpenAI-compatible connection'
)

#: The Ollama-served models the node offered, and their old profile names.
OLLAMA_MODELS = [
    'deepseek-r1:1.5b',
    'deepseek-r1:7b',
    'deepseek-r1:8b',
    'deepseek-r1:14b',
    'deepseek-r1:32b',
    'deepseek-r1:70b',
    'deepseek-r1:671b',
    'deepseek-v3',
]
OLLAMA_PROFILES = [
    'deepseek-r1-1_5b',
    'deepseek-r1-7b',
    'deepseek-r1-8b',
    'deepseek-r1-14b',
    'deepseek-r1-32b',
    'deepseek-r1-70b',
    'deepseek-r1-671b',
    'deepseek-v3',
]


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'deepseek',
        'properties': ['llm_deepseek.apikey'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one llm_deepseek component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': _LOGICAL_TYPE, 'name': 'Deepseek', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


# =============================================================================
# Refused: a server of the pipe's own
# =============================================================================


@pytest.mark.parametrize('model', OLLAMA_MODELS)
def test_a_current_pipe_on_an_ollama_model_is_refused_and_left_as_saved(model):
    config = {'model': model}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED]
    assert kept == config and not result.touched


def test_an_ollama_model_with_its_own_server_url_is_refused():
    config = {'model': 'deepseek-r1:7b', 'deepseek-r1:7b': {'serverbase': 'http://ollama.lan:11434/v1'}}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    assert kept == config


@pytest.mark.parametrize('profile', OLLAMA_PROFILES)
def test_an_old_pipe_on_an_ollama_profile_is_refused(profile):
    result, _ = _convert({'profile': profile, profile: {'serverbase': 'http://localhost:11434/v1'}})

    assert _messages(result.errors) == [REFUSED_SERVER]


@pytest.mark.parametrize(
    'url',
    [
        'http://localhost:8000/v1',
        'https://vllm.internal/v1',
        'https://api.deepseek.com.evil/v1',
        # A ${VAR} cannot be checked, so it stays refused (fail closed), with the way back to the API
        '${ROCKETRIDE_DEEPSEEK_URL}',
    ],
)
def test_a_custom_model_on_another_server_is_refused_and_nothing_is_dropped(url):
    config = {'model': 'custom', 'custom': {'customModel': 'my-model', 'serverbase': url}, 'apikey': 'sk-k'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    # The pipe stays as saved: its key and URL were not dropped onto the DeepSeek API
    assert kept == config and not result.touched


def test_a_custom_block_left_behind_by_switching_to_a_cloud_model_does_not_refuse():
    # The pipe once used the Custom model on a local server, then switched to deepseek-chat:
    # the Custom block stays in the file, never read, and the pipe runs on DeepSeek's API
    config = {'model': 'deepseek-chat', 'custom': {'customModel': 'my-model', 'serverbase': 'http://localhost:8000/v1'}}
    result, kept = _convert(config)

    assert not result.errors
    assert kept['model'] == 'deepseek-chat'
    assert 'serverbase' not in str(kept)


@pytest.mark.parametrize('model', ['${ROCKETRIDE_DEEPSEEK_MODEL}', 'Deepseek-Chat', 'no-such-model'])
def test_a_model_selector_that_names_no_branch_reads_every_block(model):
    # Fail closed: which block takes effect is unknown, so a left-behind server still refuses
    config = {'model': model, 'custom': {'customModel': 'my-model', 'serverbase': 'http://localhost:8000/v1'}}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    assert kept == config


def test_an_old_cloud_profile_pointed_at_another_server_is_refused():
    result, _ = _convert({'profile': 'cloud-chat', 'cloud-chat': {'serverbase': 'http://my-proxy.lan/v1'}})

    assert _messages(result.errors) == [REFUSED_SERVER]


# =============================================================================
# Converted: the DeepSeek API
# =============================================================================


def test_a_pipe_on_the_deepseek_api_drops_its_key_with_one_warning():
    result, kept = _convert({'model': 'deepseek-chat', 'apikey': 'sk-k'})

    assert not result.errors
    assert kept == {'model': 'deepseek-chat'}
    assert len(result.warnings) == 1 and 'apikey' in result.warnings[0]['message']


@pytest.mark.parametrize(
    'url',
    [
        'https://api.deepseek.com/v1',
        'https://api.deepseek.com',
        ' HTTPS://API.DEEPSEEK.COM/v1/ ',
        '',
        # DeepSeek's beta path, its explicit port and plain http are its API too
        'https://api.deepseek.com/beta',
        'https://api.deepseek.com:443/v1',
        'https://api.deepseek.com:443',
        'https://api.deepseek.com:443/beta',
        'http://api.deepseek.com/v1',
        'http://api.deepseek.com',
        'http://api.deepseek.com/beta',
    ],
)
def test_a_custom_model_on_the_deepseek_api_converts_with_one_warning(url):
    config = {'model': 'custom', 'custom': {'customModel': 'deepseek-chat', 'serverbase': url}, 'apikey': 'sk-k'}
    result, kept = _convert(config)

    assert not result.errors, url
    assert kept == {'model': 'custom', 'custom': {'customModel': 'deepseek-chat'}}
    (warning,) = result.warnings
    assert 'apikey' in warning['message'] and 'serverbase' in warning['message']


def test_an_old_cloud_profile_converts_onto_its_model():
    result, kept = _convert(
        {'profile': 'cloud-chat', 'cloud-chat': {'apikey': 'sk-k', 'serverbase': 'https://api.deepseek.com/v1'}}
    )

    assert not result.errors
    assert kept['model'] == 'deepseek-chat'
    assert 'apikey' not in str(kept) and 'serverbase' not in str(kept)
