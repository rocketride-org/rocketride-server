# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Kimi pipe converts onto Moonshot AI, naming the endpoint it used, or is refused: never re-aimed.

The node now reaches the Moonshot AI API on a ``moonshot`` connection, whose
region (International, ``api.moonshot.ai``, or China, ``api.moonshot.cn``)
picks the host. A pipe's ``apikey`` and ``serverbase`` are dropped, and the
conversion names the endpoint the pipe used (``legacy.warn``), in a current
config and an old one alike, so the person who picks the node's connection
picks one for that region. A ``serverbase`` off Moonshot AI's API was a server
of the user's own (the node used to offer any OpenAI-compatible URL): it is
refused (``legacy.refuse``), never re-aimed at Moonshot AI. A pipe that left
the server URL blank or never set it converts with the usual warning. These
run the real converter over the node's real schema and definition (the
engine's, read from this tree's services.json).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'llm_kimi'

#: The node's message for a server URL that is not Moonshot AI's API (a ${VAR} included).
REFUSED_SERVER = (
    "this node now reaches only Moonshot AI's API: remove the serverbase to use Moonshot AI's API, or for your "
    'own server use the OpenAI-compatible node with an OpenAI-compatible connection'
)


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'moonshot',
        'properties': ['llm_kimi.apikey', 'llm_kimi.region'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one llm_kimi component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': _LOGICAL_TYPE, 'name': 'Kimi', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


# =============================================================================
# Refused: a server of the pipe's own
# =============================================================================


@pytest.mark.parametrize(
    'url',
    [
        'http://localhost:8000/v1',
        'https://vllm.internal/v1',
        'https://api.moonshot.ai.evil/v1',
        'https://openrouter.ai/api/v1',
        # A ${VAR} cannot be checked, so it stays refused (fail closed), with the way back to the API
        '${ROCKETRIDE_KIMI_URL}',
    ],
)
def test_a_server_of_the_pipes_own_is_refused_and_left_as_saved(url):
    config = {'model': 'kimi-k2.6', 'serverbase': url, 'apikey': 'sk-k'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    # The pipe stays as saved: its key and URL were not dropped onto Moonshot AI's API
    assert kept == config and not result.touched


def test_an_old_profile_on_a_server_of_its_own_is_refused():
    result, _ = _convert({'profile': 'kimi-k2-6', 'kimi-k2-6': {'serverbase': 'http://my-vllm.lan/v1'}})

    assert _messages(result.errors) == [REFUSED_SERVER]


# =============================================================================
# Converted: Moonshot AI's API, naming the endpoint
# =============================================================================


@pytest.mark.parametrize(
    'url',
    [
        'https://api.moonshot.ai/v1',
        'https://api.moonshot.ai',
        ' HTTPS://API.MOONSHOT.AI/v1/ ',
        'https://api.moonshot.ai:443/v1',
        'http://api.moonshot.ai/v1',
        'https://api.moonshot.cn/v1',
        'https://api.moonshot.cn',
        'https://api.moonshot.cn:443/v1',
        'http://api.moonshot.cn/v1',
        # Kimi Code's API is Moonshot's own (the type's kimi_code region): named, never refused
        'https://api.kimi.com/coding/v1',
        'https://api.kimi.com/coding',
        'http://api.kimi.com/coding',
        # Its host is Moonshot's at any path, so the bare origin is named too, however it was written
        'https://api.kimi.com',
        'https://api.kimi.com:443',
        'http://api.kimi.com',
    ],
)
def test_a_moonshot_endpoint_converts_and_is_named(url):
    result, kept = _convert({'model': 'kimi-k2.6', 'serverbase': url, 'apikey': 'sk-k'})

    assert not result.errors, url
    assert kept == {'model': 'kimi-k2.6'}
    messages = _messages(result.warnings)
    assert any('apikey' in message and 'serverbase' in message for message in messages)
    # Named as written but for the scheme's case (a URL is named through urlsplit)
    named = f'used the Moonshot AI endpoint {url.strip()}:'.lower()
    assert any(named in message.lower() for message in messages)


#: What the warning tells the person after naming the endpoint: the region each Moonshot AI host is.
_REGIONS = (
    ": choose a Moonshot AI connection of that endpoint's region in Settings > Agent Connections "
    '(api.moonshot.ai: International, api.moonshot.cn: China (mainland), api.kimi.com/coding: Kimi Code)'
)


@pytest.mark.parametrize('url', ['https://api.moonshot.cn/v1', 'https://api.kimi.com/coding/v1'])
def test_an_endpoint_tells_the_person_which_region_to_choose(url):
    result, kept = _convert({'model': 'moonshot-v1-8k', 'serverbase': url, 'apikey': 'sk-k'})

    assert not result.errors
    assert kept == {'model': 'moonshot-v1-8k'}
    assert f'this pipe used the Moonshot AI endpoint {url}{_REGIONS}' in _messages(result.warnings)


@pytest.mark.parametrize('stored', [{'serverbase': ''}, {}], ids=['blank', 'absent'])
def test_a_pipe_with_no_server_url_drops_its_key_with_one_warning(stored):
    result, kept = _convert({'model': 'kimi-k2.6', 'apikey': 'sk-k', **stored})

    assert not result.errors
    assert kept == {'model': 'kimi-k2.6'}
    # The key is dropped with the usual warning; a blank URL names no endpoint
    (warning,) = result.warnings
    assert 'apikey' in warning['message'] and 'endpoint' not in warning['message']


def test_an_old_profile_converts_onto_its_model_naming_its_endpoint():
    result, kept = _convert(
        {'profile': 'moonshot-v1-8k', 'moonshot-v1-8k': {'apikey': 'sk-k', 'serverbase': 'https://api.moonshot.cn/v1'}}
    )

    assert not result.errors
    assert kept['model'] == 'moonshot-v1-8k'
    assert 'apikey' not in str(kept) and 'serverbase' not in str(kept)
    assert any('used the Moonshot AI endpoint https://api.moonshot.cn/v1:' in m for m in _messages(result.warnings))


def test_an_old_profile_with_no_server_url_converts():
    result, kept = _convert({'profile': 'kimi-k2-6', 'kimi-k2-6': {'apikey': 'sk-k'}})

    assert not result.errors
    # The profile's model is the node's default (kimi-k2.6), which a converted config does not write
    assert 'model' not in kept
    assert 'apikey' not in str(kept)
