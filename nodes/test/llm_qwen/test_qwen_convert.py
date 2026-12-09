# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Qwen pipe converts onto DashScope, naming the region it used, or is refused: never re-aimed.

The node now reaches DashScope on a ``dashscope`` connection, whose URL picks
the region. A pipe's ``region`` and ``base_url`` are dropped, and the
conversion names the value each held (``legacy.warn``), in a current config
and an old one alike, so the person who picks the node's connection picks one
for that region. A ``base_url`` off DashScope's three compatible-mode
endpoints was a server of the user's own: it is refused (``legacy.refuse``),
never re-aimed at DashScope. These run the real converter over the node's
real schema and definition (the engine's, read from this tree's services.json).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'llm_qwen'

#: The node's message for a server of the pipe's own.
REFUSED = (
    "this node now reaches only DashScope's API; for your own server use the OpenAI-compatible node "
    'with an OpenAI-compatible connection'
)


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'dashscope',
        'properties': ['llm_qwen.url', 'llm_qwen.apikey'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one llm_qwen component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': _LOGICAL_TYPE, 'name': 'Qwen', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


@pytest.mark.parametrize('region', ['us', 'intl', 'cn'])
def test_a_current_pipe_names_the_region_it_used(region):
    result, kept = _convert({'model': 'qwen3.7-max', 'region': region, 'apikey': 'sk-k'})

    assert not result.errors
    assert kept == {'model': 'qwen3.7-max'}
    assert any(f'used DashScope region {region} ' in message for message in _messages(result.warnings))


def test_an_old_pipe_names_the_region_it_used_too():
    # An old profile's dropped keys otherwise go without a word
    result, kept = _convert({'profile': 'qwen3-7-max', 'qwen3-7-max': {'region': 'cn', 'apikey': 'sk-k'}})

    assert not result.errors
    assert kept.get('model') == 'qwen3.7-max' and 'region' not in str(kept)
    assert any('used DashScope region cn ' in message for message in _messages(result.warnings))


@pytest.mark.parametrize(
    'url',
    [
        'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'https://dashscope-intl.aliyuncs.com/compatible-mode/v1/',
        ' HTTPS://DASHSCOPE-US.ALIYUNCS.COM/compatible-mode/v1 ',
        # The explicit HTTPS port is the same endpoint
        'https://dashscope-intl.aliyuncs.com:443/compatible-mode/v1',
    ],
)
def test_a_dashscope_endpoint_converts_and_is_named(url):
    result, kept = _convert({'model': 'qwen3.7-max', 'base_url': url})

    assert not result.errors, url
    assert kept == {'model': 'qwen3.7-max'}
    # Named as written but for the scheme's case (a URL is named through urlsplit)
    named = f'used the DashScope endpoint {url.strip()}:'.lower()
    assert any(named in message.lower() for message in _messages(result.warnings))


@pytest.mark.parametrize(
    'url',
    [
        'http://localhost:8000/v1',
        'https://vllm.internal/v1',
        'https://dashscope.aliyuncs.com/api/v1',
        'https://dashscope.aliyuncs.com.evil/compatible-mode/v1',
        '${ROCKETRIDE_QWEN_URL}',
    ],
)
def test_a_server_of_the_pipes_own_is_refused_and_left_as_saved(url):
    config = {'model': 'qwen3.7-max', 'base_url': url, 'apikey': 'sk-k'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED]
    assert kept == config and not result.touched


def test_an_old_profile_on_a_server_of_its_own_is_refused():
    result, _ = _convert({'profile': 'qwen3-7-max', 'qwen3-7-max': {'base_url': 'http://my-proxy.lan/v1'}})

    assert _messages(result.errors) == [REFUSED]
