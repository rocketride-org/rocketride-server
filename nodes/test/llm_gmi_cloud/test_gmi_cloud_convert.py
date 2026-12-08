# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved GMI Cloud pipe converts onto GMI Cloud, naming the endpoint it used, or is refused: never re-aimed.

The node now reaches GMI Cloud on a ``gmi`` connection, whose endpoint host
(the part of the endpoint URL before .gmi-serving.com) says where requests go.
A pipe's ``apikey`` and ``serverbase`` are dropped, and the conversion names
the endpoint the pipe used (``legacy.warn``), in a current config and an old
one alike, so the person who picks the node's connection picks one for that
host: ``api`` for the serverless API, a dedicated deployment's own host for
the deploy-on-demand models. A ``serverbase`` off gmi-serving.com was a server
of the user's own (the old node refused to run on one): it is refused
(``legacy.refuse``), never re-aimed at GMI Cloud. These run the real
converter over the node's real schema and definition (the engine's, read from
this tree's services.json).

The refusal matches a host and its subdomains (``hostNotUnder``), since every
dedicated deployment has a host of its own under gmi-serving.com, which no
list of whole values (``notIn``) can name. It judges the host only, so the
warning also says plainly that only the endpoint host is kept: a stored path
other than /v1, a port, or a host of more than three labels is not.
"""

import pytest
import rocketlib

from ai.modules.task.task_convert import convert_pipeline

_LOGICAL_TYPE = 'llm_gmi_cloud'

#: A model on the serverless API, and one that runs on a dedicated deployment.
_SHARED = 'deepseek-ai/DeepSeek-V3-0324'
_ON_DEMAND = 'meta-llama/Llama-4-Scout-17B-16E-Instruct'

#: The node's message for a server of the pipe's own.
REFUSED = (
    "this node now reaches only GMI Cloud's API (a host under gmi-serving.com); for your own server use the "
    'OpenAI-compatible node with an OpenAI-compatible connection'
)


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definition of the node."""
    definition = rocketlib.getServiceDefinition(_LOGICAL_TYPE)
    assert definition is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
        'type': 'gmi',
        'properties': ['llm_gmi_cloud.deployment', 'llm_gmi_cloud.apikey'],
    }, 'the engine reads another tree'


def _convert(config):
    """Convert one llm_gmi_cloud component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'llm_1', 'provider': _LOGICAL_TYPE, 'name': 'GMI', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _named(url):
    """The fragment of the warning that names an endpoint the pipe used."""
    return f'this pipe used the GMI Cloud endpoint {url}: choose a GMI Cloud connection whose endpoint host'


#: The warning's sentence that says what of a stored endpoint is not carried into the connection.
_ONLY_HOST_KEPT = (
    'Only the endpoint host is kept: the connection reaches https://<endpoint host>.gmi-serving.com/v1, so a '
    'stored path other than /v1, a port, or a host of more than three labels before gmi-serving.com is not kept.'
)


# =============================================================================
# No endpoint stored: converts, the key dropped with the usual warning
# =============================================================================


def test_a_pipe_with_no_endpoint_drops_its_key_with_one_warning():
    result, kept = _convert({'model': _SHARED, 'apikey': 'gmi-k'})

    assert not result.errors
    assert kept == {'model': _SHARED}
    (warning,) = _messages(result.warnings)
    assert 'apikey' in warning and 'no longer takes' in warning


def test_a_blank_endpoint_converts_with_no_endpoint_named():
    # A deploy-on-demand model saved before its URL was pasted: nothing to name, nothing refused
    result, kept = _convert({'model': _ON_DEMAND, _ON_DEMAND: {'serverbase': ''}, 'apikey': 'gmi-k'})

    assert not result.errors
    assert kept['model'] == _ON_DEMAND and 'serverbase' not in str(kept) and 'apikey' not in str(kept)
    assert not [message for message in _messages(result.warnings) if 'used the GMI Cloud endpoint' in message]


# =============================================================================
# An endpoint on gmi-serving.com: converts, and the endpoint is named
# =============================================================================


@pytest.mark.parametrize(
    'url',
    [
        'https://api.gmi-serving.com/v1',
        'https://my-deploy.gmi-serving.com/v1',
        'https://a.b.gmi-serving.com/v1/',
        ' HTTPS://MY-DEPLOY.GMI-SERVING.COM/v1 ',
    ],
)
def test_a_deployment_on_gmi_serving_is_warned_about_and_not_refused(url):
    result, kept = _convert({'model': _ON_DEMAND, _ON_DEMAND: {'serverbase': url}, 'apikey': 'gmi-k'})

    assert not result.errors, url
    assert kept['model'] == _ON_DEMAND and 'serverbase' not in str(kept)
    # Named as written but for the scheme's case (a URL is named through urlsplit)
    named = _named(url.strip()).lower()
    assert any(named in message.lower() for message in _messages(result.warnings))


def test_an_endpoint_stored_at_the_root_is_named_too():
    url = 'https://my-deploy.gmi-serving.com/v1'
    result, kept = _convert({'model': _ON_DEMAND, 'serverbase': url})

    assert not result.errors
    assert 'serverbase' not in str(kept)
    assert any(_named(url) in message for message in _messages(result.warnings))


def test_the_warning_says_how_a_pipe_on_two_gmi_hosts_keeps_both():
    # The old node chose its host per call (the model is a per-call parameter): a connection
    # pins one host, so the warning tells the person to add a connection and a node for the other
    url = 'https://my-deploy.gmi-serving.com/v1'
    result, _ = _convert({'model': _ON_DEMAND, _ON_DEMAND: {'serverbase': url}, 'apikey': 'gmi-k'})

    (warning,) = [message for message in _messages(result.warnings) if _named(url) in message]
    assert 'add a second GMI Cloud connection with the same key for that host' in warning
    assert 'a second GMI Cloud node that uses it' in warning
    # The host-only sentence rides in the same warning, before the two-host guidance
    assert _ONLY_HOST_KEPT in warning
    assert warning.index(_ONLY_HOST_KEPT) < warning.index('A node now reaches one GMI host')


@pytest.mark.parametrize(
    'url',
    [
        # The refusal judges the host only, and the connection builds https://<host>.gmi-serving.com/v1,
        # so a path other than /v1, a port or a host of more than three labels is not carried over:
        # converted (the host is GMI's), and the warning says plainly what is not kept
        'https://x.gmi-serving.com/serve/v1',
        'https://x.gmi-serving.com:8443/v1',
        'https://a.b.c.d.gmi-serving.com/v1',
    ],
)
def test_an_endpoint_whose_path_port_or_host_is_not_kept_converts_and_says_so(url):
    result, kept = _convert({'model': _ON_DEMAND, _ON_DEMAND: {'serverbase': url}, 'apikey': 'gmi-k'})

    assert not result.errors, url
    assert kept['model'] == _ON_DEMAND and 'serverbase' not in str(kept)
    (warning,) = [message for message in _messages(result.warnings) if _named(url) in message]
    assert _ONLY_HOST_KEPT in warning


def test_a_custom_model_on_the_serverless_api_converts_and_names_it():
    url = 'https://api.gmi-serving.com/v1'
    config = {'model': 'custom', 'custom': {'customModel': 'org/my-model', 'serverbase': url}, 'apikey': 'gmi-k'}
    result, kept = _convert(config)

    assert not result.errors
    assert kept == {'model': 'custom', 'custom': {'customModel': 'org/my-model'}}
    assert any(_named(url) in message for message in _messages(result.warnings))


def test_an_old_profile_on_a_deployment_converts_onto_its_model_and_names_the_deployment():
    url = 'https://my-deploy.gmi-serving.com/v1'
    result, kept = _convert({'profile': 'llama-4-scout', 'llama-4-scout': {'serverbase': url, 'apikey': 'gmi-k'}})

    assert not result.errors
    assert kept.get('model') == _ON_DEMAND
    assert 'serverbase' not in str(kept) and 'apikey' not in str(kept)
    assert any(_named(url) in message for message in _messages(result.warnings))


def test_an_old_profile_with_no_endpoint_converts():
    result, kept = _convert({'profile': 'deepseek-v3', 'deepseek-v3': {'apikey': 'gmi-k'}})

    assert not result.errors
    # The profile's model is the node's default (_SHARED), which a converted config does not write
    assert 'model' not in kept and 'apikey' not in str(kept)


# =============================================================================
# An endpoint off gmi-serving.com: refused, left as saved
# =============================================================================


@pytest.mark.parametrize(
    'url',
    [
        'http://localhost:8000/v1',
        'https://vllm.internal/v1',
        'https://evil.example.com/v1',
        # Look-alikes: a host that merely ends with or starts with the domain is not under it
        'https://gmi-serving.com.evil/v1',
        'https://evilgmi-serving.com/v1',
        # A ${VAR} cannot be checked, so it stays refused (fail closed)
        '${ROCKETRIDE_GMI_URL}',
    ],
)
def test_a_server_of_the_pipes_own_is_refused_and_left_as_saved(url):
    config = {'model': _ON_DEMAND, _ON_DEMAND: {'serverbase': url}, 'apikey': 'gmi-k'}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED]
    assert kept == config and not result.touched


def test_a_custom_model_on_another_server_is_refused():
    config = {'model': 'custom', 'custom': {'customModel': 'my-model', 'serverbase': 'https://vllm.internal/v1'}}
    result, kept = _convert(config)

    assert _messages(result.errors) == [REFUSED]
    assert kept == config


def test_an_old_profile_on_a_server_of_its_own_is_refused():
    result, _ = _convert({'profile': 'qwen3-32b', 'qwen3-32b': {'serverbase': 'http://my-proxy.lan/v1'}})

    assert _messages(result.errors) == [REFUSED]
