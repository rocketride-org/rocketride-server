# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved Baidu Qianfan pipe converts onto Qianfan, naming the endpoint it used, or is refused: never re-aimed.

The node now reaches Qianfan on a ``qianfan`` connection, whose region (China
or international) says where requests go. A pipe's ``apikey`` and
``serverbase`` are dropped, and the conversion names the endpoint the pipe
used (``legacy.warn``), in a current config and an old one alike, so the
person who picks the node's connection picks one for that region. The old
node offered exactly Qianfan's two regional APIs; a ``serverbase`` off them
was a server of the user's own: it is refused (``legacy.refuse``), never
re-aimed at Qianfan. These run the real converter over the node's real schema
and definition (the engine's, read from this tree's services.json).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'llm_baidu_qianfan'
_MODEL = 'ernie-4.5-turbo-128k'

#: The node's message for a server of the pipe's own.
REFUSED = (
    "this node now reaches only Baidu Qianfan's API; for your own server use the OpenAI-compatible node "
    'with an OpenAI-compatible connection'
)


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'qianfan',
        'properties': ['llm_baidu_qianfan.apikey', 'llm_baidu_qianfan.region'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one llm_baidu_qianfan component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': _LOGICAL_TYPE, 'name': 'Qianfan', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _named(url):
    """The fragment of the warning that names an endpoint the pipe used."""
    return f'this pipe used the Baidu Qianfan endpoint {url} (qianfan.baidubce.com: China'


# =============================================================================
# No endpoint stored: converts, the key dropped with the usual warning
# =============================================================================


def test_a_pipe_with_no_endpoint_drops_its_key_with_one_warning():
    result, kept = _convert({'model': _MODEL, 'apikey': 'qianfan-k'})

    assert not result.errors
    assert kept == {'model': _MODEL}
    (warning,) = _messages(result.warnings)
    assert 'apikey' in warning and 'no longer takes' in warning


def test_a_blank_endpoint_converts_with_one_warning_and_nothing_named():
    result, kept = _convert({'model': _MODEL, 'apikey': 'qianfan-k', 'serverbase': ''})

    assert not result.errors
    assert kept == {'model': _MODEL}
    (warning,) = _messages(result.warnings)
    assert 'apikey' in warning and 'serverbase' in warning


def test_an_old_profile_with_no_endpoint_converts():
    result, kept = _convert({'profile': 'ernie-4-5-turbo-32k', 'ernie-4-5-turbo-32k': {'apikey': 'qianfan-k'}})

    assert not result.errors
    assert kept.get('model') == 'ernie-4.5-turbo-32k' and 'apikey' not in str(kept)


# =============================================================================
# One of Qianfan's two regional APIs: converts, and the endpoint is named
# =============================================================================


@pytest.mark.parametrize(
    'url',
    [
        'https://qianfan.baidubce.com/v2',
        'https://api.baiduqianfan.ai/v1',
        'https://api.baiduqianfan.ai/v1/',
        ' HTTPS://QIANFAN.BAIDUBCE.COM/v2 ',
        # The explicit HTTPS port is the same endpoint
        'https://qianfan.baidubce.com:443/v2',
        # Each regional API however it was written: http, the bare origin, :443
        'http://qianfan.baidubce.com/v2',
        'http://api.baiduqianfan.ai/v1',
        'https://qianfan.baidubce.com',
        'https://qianfan.baidubce.com:443',
        'http://qianfan.baidubce.com',
        'https://api.baiduqianfan.ai',
        'https://api.baiduqianfan.ai:443',
        'http://api.baiduqianfan.ai',
    ],
)
def test_a_regional_endpoint_converts_and_is_named(url):
    result, kept = _convert({'model': _MODEL, 'serverbase': url, 'apikey': 'qianfan-k'})

    assert not result.errors, url
    assert kept == {'model': _MODEL}
    # Named as written but for the scheme's case (a URL is named through urlsplit)
    named = _named(url.strip()).lower()
    assert any(named in message.lower() for message in _messages(result.warnings))


def test_a_custom_model_on_the_international_api_converts_and_names_it():
    url = 'https://api.baiduqianfan.ai/v1'
    result, kept = _convert(
        {'model': 'custom', 'custom': {'customModel': 'ernie-x'}, 'serverbase': url, 'apikey': 'qianfan-k'}
    )

    assert not result.errors
    assert kept == {'model': 'custom', 'custom': {'customModel': 'ernie-x'}}
    assert any(_named(url) in message for message in _messages(result.warnings))


def test_an_old_profile_on_the_international_api_names_it():
    url = 'https://api.baiduqianfan.ai/v1'
    result, kept = _convert({'profile': 'ernie-4-5-turbo-128k', 'ernie-4-5-turbo-128k': {'serverbase': url}})

    assert not result.errors
    # The profile's model is the node's default (_MODEL), which a converted config does not write
    assert 'model' not in kept and 'serverbase' not in str(kept)
    assert any(_named(url) in message for message in _messages(result.warnings))


# =============================================================================
# Another server: refused, left as saved
# =============================================================================


@pytest.mark.parametrize(
    'url',
    [
        'http://localhost:8000/v1',
        'https://vllm.internal/v1',
        'https://qianfan.baidubce.com.evil/v2',
        # A ${VAR} cannot be checked, so it stays refused (fail closed)
        '${ROCKETRIDE_QIANFAN_URL}',
    ],
)
def test_a_server_of_the_pipes_own_is_refused_and_left_as_saved(url):
    config = {'model': _MODEL, 'serverbase': url, 'apikey': 'qianfan-k'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED]
    assert kept == config and not result.touched


def test_an_old_profile_on_a_server_of_its_own_is_refused():
    result, _ = _convert({'profile': 'custom', 'custom': {'model': 'ernie-x', 'serverbase': 'http://my-proxy.lan/v1'}})

    assert _messages(result.errors) == [REFUSED]
