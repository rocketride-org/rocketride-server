# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The cloud TTS node reaches each vendor through its connection at the egress proxy, never with a key of its own.

Each registration's service declares its vendor's credential (``openai``,
``elevenlabs``, ``rime``) and no key, so its config holds none.
``IGlobal.beginGlobal`` builds one httpx client on ``self.server.credential()``
(``ai.egress.client.http_client``): its base URL is the vendor's API base at
the proxy and its hook adds the label and the engine's token to each request.
These tests run the node's real client against a stand-in proxy on a local
port and check what reached it: the vendor's path under the connection's URL,
the label and the engine's token, no key at all (the proxy writes the
connection's in), the node's own 120-second timeout on each request, and the
whole clip handed back.
"""

import importlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'cloud_tts'

#: The package name the node is loaded under here (the unit tests load it as ``cloud_tts`` on a stub base).
_PACKAGE = '_cloud_tts_egress_test'

#: Each registration: the connection's path at the proxy (the type's name and its
#: clientBase), the vendor's speech path under it, a model and a voice.
_VENDORS = {
    'tts_openai': ('/h/openai/v1', '/audio/speech', 'gpt-4o-mini-tts', 'alloy'),
    'tts_elevenlabs': (
        '/h/elevenlabs',
        '/v1/text-to-speech/EXAVITQu4vr4xnSDxMaL',
        'eleven_multilingual_v2',
        'EXAVITQu4vr4xnSDxMaL',
    ),
    'tts_rime': ('/h/rime', '/v1/rime-tts', 'coda', 'astra'),
}

#: What the stand-in answers with: it answers JSON only, and the node hands back
#: whatever bytes the vendor sent, so the "clip" is a large JSON body.
_CLIP = {'audio': 'ID3' + 'x' * 200_000}

#: The body each vendor is sent for the text "Hello" with the registration's model and voice.
_BODIES = {
    'tts_openai': {'model': 'gpt-4o-mini-tts', 'voice': 'alloy', 'input': 'Hello', 'response_format': 'mp3'},
    'tts_elevenlabs': {'text': 'Hello', 'model_id': 'eleven_multilingual_v2'},
    'tts_rime': {'text': 'Hello', 'speaker': 'astra', 'modelId': 'coda'},
}


@pytest.fixture(scope='module')
def node():
    """The node's IGlobal module, loaded as a package on the engine's own base classes."""
    for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
        sys.modules.pop(cached, None)
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, NODE / '__init__.py', submodule_search_locations=[str(NODE)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = package
    spec.loader.exec_module(package)
    try:
        yield importlib.import_module(f'{_PACKAGE}.IGlobal')
    finally:
        for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
            sys.modules.pop(cached, None)


@pytest.fixture(autouse=True)
def no_install(monkeypatch):
    """``beginGlobal`` declares its requirements to ``depends``: the engine already has httpx."""
    depends = types.ModuleType('depends')
    depends.depends = lambda requirements: None
    monkeypatch.setitem(sys.modules, 'depends', depends)


def _iglobal(node, provider, monkeypatch, credential=None):
    """An IGlobal of one registration; with a credential, ``self.server`` hands it that connection."""
    iglobal = node.IGlobal()
    # A plain namespace, not a Mock: the base reads the node identity off glb for config.node
    iglobal.glb = types.SimpleNamespace(logicalType=provider, connConfig={})
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(node.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _started(node, provider, proxy, monkeypatch):
    """An IGlobal past ``beginGlobal``, on a connection whose proxy URL is the stand-in's."""
    base = _VENDORS[provider][0]
    iglobal = _iglobal(node, provider, monkeypatch, egress_credential(proxy.url(base)))
    iglobal.beginGlobal()
    return iglobal


# =============================================================================
# The config
# =============================================================================


@pytest.mark.parametrize('provider', sorted(_VENDORS))
def test_the_config_holds_no_key(provider):
    schema = rocketlib.getServiceSchema(provider)
    assert schema is not None, f'{provider} is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'REAL-vendor-key'})


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


@pytest.mark.parametrize('provider', sorted(_VENDORS))
def test_a_clip_goes_to_the_connections_url_with_the_label_and_no_key(node, provider, monkeypatch):
    base, path, model, voice = _VENDORS[provider]
    with StandInProxy(_CLIP) as proxy:
        iglobal = _started(node, provider, proxy, monkeypatch)
        clip, mime = iglobal.synthesize('Hello', model, voice)

    # The whole body comes back: the node reads the clip whole, it does not stream
    assert clip == json.dumps(_CLIP).encode() and mime == 'audio/mpeg'
    (request,) = proxy.requests
    headers = request['headers']
    assert request['path'] == f'{base}{path}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's where the type places it
    assert not {'authorization', 'xi-api-key', 'x-api-key', 'api-key'} & set(headers)
    assert request['body'] == _BODIES[provider]


@pytest.mark.parametrize('provider', ['tts_elevenlabs', 'tts_rime'])
def test_the_vendors_that_choose_the_format_by_accept_still_ask_for_mp3(node, provider, monkeypatch):
    _, _, model, voice = _VENDORS[provider]
    with StandInProxy(_CLIP) as proxy:
        _started(node, provider, proxy, monkeypatch).synthesize('Hello', model, voice)

    (request,) = proxy.requests
    assert request['headers']['accept'] == 'audio/mpeg'


@pytest.mark.parametrize('provider', sorted(_VENDORS))
def test_each_request_is_sent_with_the_nodes_own_120_second_timeout(node, provider, monkeypatch):
    """The request carries the node's 120 s, as it did before the proxy, not a client default."""
    _, _, model, voice = _VENDORS[provider]
    sent = []
    with StandInProxy(_CLIP) as proxy:
        iglobal = _started(node, provider, proxy, monkeypatch)
        iglobal._client.event_hooks['request'].append(lambda request: sent.append(request.extensions['timeout']))
        iglobal.synthesize('Hello', model, voice)

    assert sent == [{'connect': 120, 'read': 120, 'write': 120, 'pool': 120}]


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(node, monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(node, 'tts_openai', monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal._client is None


def test_ending_the_control_closes_its_client(node, monkeypatch):
    with StandInProxy(_CLIP) as proxy:
        iglobal = _started(node, 'tts_rime', proxy, monkeypatch)
        client = iglobal._client
        iglobal.endGlobal()

    assert client.is_closed and iglobal._client is None
