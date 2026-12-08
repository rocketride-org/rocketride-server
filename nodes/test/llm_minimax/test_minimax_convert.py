# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved MiniMax pipe converts onto the MiniMax API, naming the endpoint it used, or is refused: never re-aimed.

The node now reaches the MiniMax API on a ``minimax`` connection, whose region
(International, ``api.minimax.io``, or China, ``api.minimaxi.com``) picks the
host. Its self-hosted models (``MiniMaxAI/...`` on a local vLLM or SGLang
server) and the Custom model's server URL are gone, and the node's
``legacy.refuse`` turns away a pipe saved against any of them, before anything
is dropped, so a pipe meant for someone's own server never silently runs on
MiniMax's. A pipe on the MiniMax API loses its ``apikey`` and ``serverbase``
with the usual warning, and another names the endpoint it used
(``legacy.warn``), so the person who picks the node's connection picks one for
that region (the China API was reachable only through the Custom model's
server URL). These run the real converter over the node's real schema and
definition (the engine's, read from this tree's services.json).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'llm_minimax'

#: The node's own message for a self-hosted model or profile.
REFUSED = (
    "this node now reaches only MiniMax's API; for your own server use the OpenAI-compatible node "
    'with an OpenAI-compatible connection'
)

#: Its message for a server URL that is not MiniMax's API (a ${VAR} included): the way back to the API first.
REFUSED_SERVER = (
    "this node now reaches only MiniMax's API: remove the serverbase to use MiniMax's API, or for your "
    'own server use the OpenAI-compatible node with an OpenAI-compatible connection'
)

#: The self-hosted models the node offered, and their old profile names.
LOCAL_MODELS = ['MiniMaxAI/MiniMax-M2', 'MiniMaxAI/MiniMax-M2.5', 'MiniMaxAI/MiniMax-M2.7']
LOCAL_PROFILES = ['minimax-m2-local', 'minimax-m2-5-local', 'minimax-m2-7-local']


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'minimax',
        'properties': ['llm_minimax.apikey', 'llm_minimax.region'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one llm_minimax component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': _LOGICAL_TYPE, 'name': 'MiniMax', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


# =============================================================================
# Refused: a server of the pipe's own
# =============================================================================


@pytest.mark.parametrize('model', LOCAL_MODELS)
def test_a_current_pipe_on_a_self_hosted_model_is_refused_and_left_as_saved(model):
    config = {'model': model}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED]
    assert kept == config and not result.touched


def test_a_self_hosted_model_with_its_own_server_url_is_refused():
    config = {'model': 'MiniMaxAI/MiniMax-M2', 'MiniMaxAI/MiniMax-M2': {'serverbase': 'http://localhost:8000/v1'}}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    assert kept == config


@pytest.mark.parametrize('profile', LOCAL_PROFILES)
def test_an_old_pipe_on_a_self_hosted_profile_is_refused(profile):
    result, _ = _convert({'profile': profile})

    assert _messages(result.errors) == [REFUSED]


@pytest.mark.parametrize('profile', LOCAL_PROFILES)
def test_an_old_self_hosted_profile_with_its_server_url_is_refused(profile):
    result, _ = _convert({'profile': profile, profile: {'serverbase': 'http://localhost:8000/v1'}})

    assert _messages(result.errors) == [REFUSED_SERVER]


@pytest.mark.parametrize(
    'url',
    [
        'http://localhost:8000/v1',
        'http://localhost:11434/v1',
        'https://vllm.internal/v1',
        'https://api.minimax.io.evil/v1',
        # A ${VAR} cannot be checked, so it stays refused (fail closed), with the way back to the API
        '${ROCKETRIDE_MINIMAX_URL}',
    ],
)
def test_a_custom_model_on_another_server_is_refused_and_nothing_is_dropped(url):
    config = {'model': 'custom', 'custom': {'customModel': 'my-model', 'serverbase': url}, 'apikey': 'sk-k'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    # The pipe stays as saved: its key and URL were not dropped onto the MiniMax API
    assert kept == config and not result.touched


def test_a_custom_block_left_behind_by_switching_to_a_listed_model_does_not_refuse():
    # The pipe once used the Custom model on a local server, then switched to MiniMax-M2:
    # the Custom block stays in the file, never read, and the pipe runs on MiniMax's API
    config = {'model': 'MiniMax-M2', 'custom': {'customModel': 'my-model', 'serverbase': 'http://localhost:8000/v1'}}
    result, kept = _convert(config)

    assert not result.errors
    assert kept['model'] == 'MiniMax-M2'
    assert 'serverbase' not in str(kept)


def test_an_old_cloud_profile_pointed_at_another_server_is_refused():
    result, _ = _convert({'profile': 'minimax-m2', 'minimax-m2': {'serverbase': 'http://my-proxy.lan/v1'}})

    assert _messages(result.errors) == [REFUSED_SERVER]


# =============================================================================
# Converted: the MiniMax API, naming the endpoint
# =============================================================================


@pytest.mark.parametrize('stored', [{'serverbase': ''}, {}], ids=['blank', 'absent'])
def test_a_pipe_with_no_server_url_drops_its_key_with_one_warning(stored):
    result, kept = _convert({'model': 'MiniMax-M2', 'apikey': 'sk-k', **stored})

    assert not result.errors
    assert kept == {'model': 'MiniMax-M2'}
    # The key is dropped with the usual warning; a blank URL names no endpoint
    (warning,) = result.warnings
    assert 'apikey' in warning['message'] and 'endpoint' not in warning['message']


def test_a_custom_model_with_a_blank_server_url_converts_with_one_warning():
    config = {'model': 'custom', 'custom': {'customModel': 'MiniMax-M2', 'serverbase': ''}, 'apikey': 'sk-k'}
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'model': 'custom', 'custom': {'customModel': 'MiniMax-M2'}}
    (warning,) = result.warnings
    assert 'apikey' in warning['message'] and 'serverbase' in warning['message']


@pytest.mark.parametrize(
    'url',
    [
        'https://api.minimax.io/v1',
        'https://api.minimax.io',
        ' HTTPS://API.MINIMAX.IO/v1/ ',
        'https://api.minimax.io:443/v1',
        'http://api.minimax.io/v1',
        'https://api.minimaxi.com/v1',
        'https://api.minimaxi.com',
        'https://api.minimaxi.com:443/v1',
        'http://api.minimaxi.com/v1',
        # MiniMax's earlier hosts are its own: named, never refused, in every spelling the current ones have
        'https://api.minimax.chat/v1',
        'https://api.minimaxi.chat/v1',
        'https://api.minimax.chat:443',
        'http://api.minimax.chat',
        'https://api.minimaxi.chat:443',
        'http://api.minimaxi.chat',
    ],
)
def test_a_custom_model_on_the_minimax_api_converts_and_names_the_endpoint(url):
    config = {'model': 'custom', 'custom': {'customModel': 'MiniMax-M2', 'serverbase': url}, 'apikey': 'sk-k'}
    result, kept = _convert(config)

    assert not result.errors, url
    assert kept == {'model': 'custom', 'custom': {'customModel': 'MiniMax-M2'}}
    messages = _messages(result.warnings)
    assert any('apikey' in message and 'serverbase' in message for message in messages)
    # Named as written but for the scheme's case (a URL is named through urlsplit)
    named = f'used the MiniMax endpoint {url.strip()}:'.lower()
    assert any(named in message.lower() for message in messages)


def test_the_china_api_tells_the_person_to_choose_a_connection_for_that_region():
    config = {'model': 'custom', 'custom': {'customModel': 'MiniMax-M2', 'serverbase': 'https://api.minimaxi.com/v1'}}
    result, _ = _convert(config)

    assert not result.errors
    assert (
        "this pipe used the MiniMax endpoint https://api.minimaxi.com/v1: choose a MiniMax connection of that endpoint's "
        'region in Settings > Agent Connections (api.minimax.io: International, api.minimaxi.com: China (mainland); '
        'the older hosts api.minimax.chat and api.minimaxi.chat are now reached through the region of the country '
        'your MiniMax key was issued in)'
    ) in _messages(result.warnings)


@pytest.mark.parametrize('url', ['https://api.minimax.chat/v1', 'https://api.minimaxi.chat/v1'])
def test_an_older_minimax_host_converts_and_the_warning_names_it(url):
    config = {'model': 'custom', 'custom': {'customModel': 'MiniMax-M2', 'serverbase': url}, 'apikey': 'sk-k'}
    result, _ = _convert(config)

    assert not result.errors
    (named,) = [m for m in _messages(result.warnings) if m.startswith(f'this pipe used the MiniMax endpoint {url}:')]
    assert 'older hosts api.minimax.chat and api.minimaxi.chat' in named


def test_an_old_cloud_profile_converts_onto_its_model():
    result, kept = _convert(
        {'profile': 'minimax-m2', 'minimax-m2': {'apikey': 'sk-k', 'serverbase': 'https://api.minimax.io/v1'}}
    )

    assert not result.errors
    # The profile's model is the node's default (MiniMax-M2), which a converted config does not write
    assert 'model' not in kept
    assert 'apikey' not in str(kept) and 'serverbase' not in str(kept)
    assert any('used the MiniMax endpoint https://api.minimax.io/v1:' in m for m in _messages(result.warnings))


def test_an_old_custom_profile_on_the_china_api_converts_naming_it():
    result, kept = _convert(
        {
            'profile': 'custom',
            'custom': {'model': 'MiniMax-M2', 'apikey': 'sk-k', 'serverbase': 'https://api.minimaxi.com/v1'},
        }
    )

    assert not result.errors
    assert 'apikey' not in str(kept) and 'serverbase' not in str(kept)
    assert any('used the MiniMax endpoint https://api.minimaxi.com/v1:' in m for m in _messages(result.warnings))
