# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved GLM pipe converts onto the Z.ai API, naming the endpoint it used, or is refused: never re-aimed.

The node now reaches only the Z.ai API (its service declares a ``zai``
credential, whose connection picks the region: International, ``api.z.ai``,
or China mainland, ``open.bigmodel.cn``, each with its general API or its GLM
Coding Plan API, so a Coding Plan URL converts too). The node never offered a self-hosted
model or profile of its own: a vLLM or SGLang server was reached through the
``serverbase`` alone, on any model (most often the Custom model). The node's
``legacy.refuse`` turns away a pipe whose ``serverbase`` is not Z.ai's API,
with one fixed message and before anything is dropped, so a pipe meant for
someone's own server never silently runs on Z.ai's. A pipe on Z.ai's API
loses its ``apikey`` and ``serverbase`` with the usual warning, and the
endpoint it used is named (``legacy.warn``), so the person who picks the
node's connection picks one for its region. These run the real converter over
the node's real schema and definition (the engine's, read from this tree's
services.json).
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'llm_glm'

#: The node's message for a server URL that is not Z.ai's API (a ${VAR} included): the way back to the API first.
REFUSED_SERVER = (
    "this node now reaches only Z.ai's API: remove the serverbase to use Z.ai's API, or for your "
    'own server use the OpenAI-compatible node with an OpenAI-compatible connection'
)

#: The warning naming the Z.ai endpoint a converted pipe used, and which region each endpoint is.
NAMED = (
    'this pipe used the Z.ai endpoint {value}: choose a Z.ai connection for its region in '
    'Settings > Agent Connections (api.z.ai is International, open.bigmodel.cn is China (mainland), '
    "and an /api/coding/ path is that host's GLM Coding Plan region)"
)

#: Every model the node offers, and the old profile names, each of which a self-hosted server could serve.
MODELS = ['glm-5.2', 'glm-5.1', 'glm-5', 'glm-5-turbo', 'glm-4.7', 'glm-4.6', 'glm-4.5', 'glm-4.5-air']
PROFILES = ['glm-5-2', 'glm-5-1', 'glm-5', 'glm-5-turbo', 'glm-4-7', 'glm-4-6', 'glm-4-5', 'glm-4-5-air', 'custom']

#: Servers that are not Z.ai's API: self-hosted vLLM and SGLang, look-alike hosts, a path on Z.ai's own
#: hosts that is neither its general API nor its GLM Coding Plan's, and a ${VAR}, which cannot be checked
#: and so stays refused (fail closed).
FOREIGN = [
    'http://localhost:8000/v1',
    'http://localhost:30000/v1',
    'https://vllm.internal/v1',
    'https://api.z.ai.evil/api/paas/v4',
    'https://bigmodel.cn/api/paas/v4',
    'https://api.z.ai/api/anthropic',
    'https://open.bigmodel.cn/api/coding/paas/v5',
    '${ROCKETRIDE_GLM_URL}',
]

#: The GLM Coding Plan's API on both hosts, however it was written: each is a region of the "zai" type.
CODING = [
    'https://api.z.ai/api/coding/paas/v4',
    'https://api.z.ai:443/api/coding/paas/v4',
    'http://api.z.ai/api/coding/paas/v4',
    'https://open.bigmodel.cn/api/coding/paas/v4',
    'https://open.bigmodel.cn:443/api/coding/paas/v4',
    'http://open.bigmodel.cn/api/coding/paas/v4',
]


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'zai',
        'properties': ['llm_glm.apikey', 'llm_glm.region'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one llm_glm component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': _LOGICAL_TYPE, 'name': 'GLM', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


# =============================================================================
# Refused: a server of the pipe's own
# =============================================================================


@pytest.mark.parametrize('url', FOREIGN)
def test_a_custom_model_on_another_server_is_refused_and_nothing_is_dropped(url):
    config = {'model': 'custom', 'custom': {'customModel': 'zai-org/GLM-4.5-Air'}, 'serverbase': url, 'apikey': 'k'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    # The pipe stays as saved: its key and URL were not dropped onto the Z.ai API
    assert kept == config and not result.touched


@pytest.mark.parametrize('model', MODELS)
def test_a_listed_model_on_a_self_hosted_server_is_refused(model):
    config = {'model': model, 'serverbase': 'http://localhost:8000/v1'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    assert kept == config


@pytest.mark.parametrize('profile', PROFILES)
def test_an_old_pipe_on_any_profile_pointed_at_a_self_hosted_server_is_refused(profile):
    result, _ = _convert({'profile': profile, profile: {'serverbase': 'http://localhost:8000/v1', 'apikey': ''}})

    assert _messages(result.errors) == [REFUSED_SERVER]


def test_an_old_custom_profile_on_an_sglang_server_is_refused():
    config = {
        'profile': 'custom',
        'custom': {'model': 'glm-4.5-air', 'serverbase': 'http://sglang.lan:30000/v1', 'modelTotalTokens': 131072},
    }
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED_SERVER]
    assert kept == config


def test_a_block_left_behind_by_an_earlier_profile_does_not_refuse():
    # The pipe once used the Custom profile on a local server, then switched to GLM-5.2:
    # the Custom block stays in the file, never read, and the pipe runs on Z.ai's API
    config = {'profile': 'glm-5-2', 'custom': {'model': 'my-model', 'serverbase': 'http://localhost:8000/v1'}}
    result, _ = _convert(config)

    assert REFUSED_SERVER not in _messages(result.errors)


# =============================================================================
# Converted: the Z.ai API, its endpoint named
# =============================================================================


def test_a_pipe_with_no_serverbase_drops_its_key_with_one_warning():
    """The serverbase absent: the pipe ran on the schema's default, Z.ai's International API."""
    result, kept = _convert({'model': 'glm-5.2', 'apikey': 'k'})

    assert not result.errors
    assert kept == {'model': 'glm-5.2'}
    assert _messages(result.warnings) == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]


@pytest.mark.parametrize('blank', ['', '   '])
def test_a_pipe_with_a_blank_serverbase_converts_cleanly(blank):
    """A blank serverbase is no server of the pipe's own: never refused, never named, dropped with the key."""
    result, kept = _convert({'model': 'glm-5.2', 'serverbase': blank, 'apikey': 'k'})

    assert not result.errors
    assert kept == {'model': 'glm-5.2'}
    assert _messages(result.warnings) == [
        f'removed serverbase, apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]


def test_the_zai_api_written_in_another_case_with_a_trailing_slash_converts():
    config = {'model': 'glm-5.2', 'serverbase': ' HTTPS://API.Z.AI/api/paas/v4/ ', 'apikey': 'k'}
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'model': 'glm-5.2'}


@pytest.mark.parametrize(
    'url',
    [
        'https://api.z.ai/api/paas/v4',
        'https://api.z.ai',
        'https://api.z.ai:443/api/paas/v4',
        'https://api.z.ai:443',
        'http://api.z.ai/api/paas/v4',
        'http://api.z.ai',
    ],
)
def test_a_pipe_on_the_international_api_converts_naming_its_endpoint(url):
    config = {'model': 'custom', 'custom': {'customModel': 'glm-9-preview'}, 'serverbase': url, 'apikey': 'k'}
    result, kept = _convert(config)

    assert not result.errors, url
    assert kept == {'model': 'custom', 'custom': {'customModel': 'glm-9-preview'}}
    removed, named = _messages(result.warnings)
    assert 'apikey' in removed and 'serverbase' in removed
    assert named == NAMED.replace('{value}', url.strip())


@pytest.mark.parametrize(
    'url',
    [
        'https://open.bigmodel.cn/api/paas/v4',
        'https://open.bigmodel.cn',
        'https://open.bigmodel.cn:443/api/paas/v4',
        'http://open.bigmodel.cn/api/paas/v4',
    ],
)
def test_a_pipe_on_the_china_api_converts_and_is_told_to_choose_a_china_connection(url):
    result, kept = _convert({'model': 'glm-4.6', 'serverbase': url, 'apikey': 'k'})

    assert not result.errors, url
    assert kept == {'model': 'glm-4.6'}
    (named,) = [message for message in _messages(result.warnings) if 'Z.ai endpoint' in message]
    assert named == NAMED.replace('{value}', url)
    assert 'open.bigmodel.cn' in named and 'China (mainland)' in named


@pytest.mark.parametrize('url', CODING)
def test_a_pipe_on_the_glm_coding_plan_converts_and_is_told_to_choose_a_coding_plan_connection(url):
    """The Coding Plan's API is Z.ai's own (a region of the type): never refused, its endpoint named."""
    config = {'model': 'glm-4.7', 'serverbase': url, 'apikey': 'k'}
    result, kept = _convert(config)

    assert not result.errors, url
    assert REFUSED_SERVER not in _messages(result.errors)
    assert kept == {'model': 'glm-4.7'}
    removed, named = _messages(result.warnings)
    assert 'apikey' in removed and 'serverbase' in removed
    assert named == NAMED.replace('{value}', url)
    assert 'GLM Coding Plan' in named


def test_an_old_profile_on_the_glm_coding_plan_converts_naming_its_endpoint():
    url = 'https://api.z.ai/api/coding/paas/v4'
    result, kept = _convert({'profile': 'glm-4-6', 'glm-4-6': {'apikey': 'k', 'serverbase': url}})

    assert not result.errors
    assert kept['model'] == 'glm-4.6'
    assert 'serverbase' not in str(kept)
    assert NAMED.replace('{value}', url) in _messages(result.warnings)


def test_an_old_cloud_profile_converts_onto_its_model():
    result, kept = _convert({'profile': 'glm-4-5-air', 'glm-4-5-air': {'apikey': 'k'}})

    assert not result.errors
    assert kept['model'] == 'glm-4.5-air'
    assert 'apikey' not in str(kept) and 'serverbase' not in str(kept)


def test_an_old_china_profile_converts_naming_the_china_endpoint():
    url = 'https://open.bigmodel.cn/api/paas/v4'
    result, kept = _convert({'profile': 'glm-5', 'glm-5': {'apikey': 'k', 'serverbase': url}})

    assert not result.errors
    assert kept['model'] == 'glm-5'
    assert 'apikey' not in str(kept) and 'serverbase' not in str(kept)
    assert NAMED.replace('{value}', url) in _messages(result.warnings)


def test_an_old_custom_profile_on_the_zai_api_converts_onto_the_custom_model():
    result, kept = _convert(
        {'profile': 'custom', 'custom': {'model': 'glm-9-preview', 'serverbase': 'https://api.z.ai/api/paas/v4'}}
    )

    assert not result.errors
    assert kept['model'] == 'custom'
    assert kept['custom']['customModel'] == 'glm-9-preview'
    assert 'serverbase' not in str(kept)
