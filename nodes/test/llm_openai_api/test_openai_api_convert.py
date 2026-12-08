# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved OpenAI-compatible or Nebius pipe converts naming the server it used, or is refused: never re-aimed.

``llm_openai_api`` reaches any OpenAI-compatible server on an
``openai_compatible`` connection, which holds the server's URL. A pipe's
``base_url`` is dropped and the conversion names it (``legacy.warn``), so the
connection is made for that server. Its Nebius preset, ``llm_nebius``,
reaches only Nebius's API: a ``base_url`` off it was a server of the user's
own and is refused (``legacy.refuse``), never re-aimed at Nebius. These run
the real converter over the nodes' real schemas and definitions (the
engine's, read from this tree's services files).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

#: The Nebius preset's message for a server of the pipe's own.
REFUSED_NEBIUS = (
    "this node now reaches only Nebius's API; for your own server use the OpenAI-compatible node "
    'with an OpenAI-compatible connection'
)


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definitions of both services."""
    for logical_type, credentials in (
        (
            'llm_openai_api',
            {'type': 'openai_compatible', 'properties': ['llm_openai_api.url', 'llm_openai_api.apikey']},
        ),
        ('llm_nebius', {'type': 'nebius', 'properties': ['llm_openai_api.apikey']}),
    ):
        definition = rocketlib.getServiceDefinition(logical_type)
        assert definition is not None, f'{logical_type} is not registered with the engine'
        block = {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')}
        assert block == credentials, 'the engine reads another tree'


def _convert(provider, config):
    """Convert one component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': provider, 'name': 'LLM', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


@pytest.mark.parametrize('url', ['http://localhost:11434/v1', 'https://vllm.internal/v1'])
def test_an_openai_compatible_pipe_names_the_server_it_used(url):
    result, kept = _convert('llm_openai_api', {'model': 'llama3', 'base_url': url, 'apikey': 'k'})

    assert not result.errors
    assert kept == {'model': 'llama3'}
    assert any(f'used the server {url}:' in message for message in _messages(result.warnings))


def test_an_old_openai_compatible_pipe_names_the_server_too():
    result, _ = _convert(
        'llm_openai_api', {'profile': 'custom', 'custom': {'model': 'llama3', 'base_url': 'http://gpu.lan/v1'}}
    )

    assert not result.errors
    assert any('used the server http://gpu.lan/v1:' in message for message in _messages(result.warnings))


@pytest.mark.parametrize(
    'url', ['https://api.tokenfactory.nebius.com/v1/', 'https://api.tokenfactory.nebius.com/v1', '']
)
def test_a_nebius_pipe_on_nebius_converts(url):
    result, kept = _convert(
        'llm_nebius', {'model': 'meta-llama/Llama-3.3-70B-Instruct', 'base_url': url, 'apikey': 'k'}
    )

    assert not result.errors, url
    assert kept == {'model': 'meta-llama/Llama-3.3-70B-Instruct'}


@pytest.mark.parametrize(
    'url', ['http://localhost:8000/v1', 'https://api.tokenfactory.nebius.com.evil/v1', '${ROCKETRIDE_NEBIUS_URL}']
)
def test_a_nebius_pipe_on_a_server_of_its_own_is_refused_and_left_as_saved(url):
    config = {'model': 'meta-llama/Llama-3.3-70B-Instruct', 'base_url': url, 'apikey': 'k'}
    result, kept = _convert('llm_nebius', config)

    assert _messages(result.errors) == [REFUSED_NEBIUS]
    assert kept == config and not result.touched


def test_an_old_nebius_profile_on_a_server_of_its_own_is_refused():
    result, _ = _convert(
        'llm_nebius', {'profile': 'llama-3-3-70b', 'llama-3-3-70b': {'base_url': 'http://my-proxy.lan/v1'}}
    )

    assert _messages(result.errors) == [REFUSED_NEBIUS]
