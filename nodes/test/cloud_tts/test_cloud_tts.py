# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Network-free unit tests for cloud_tts vendor selection and registry wiring.

Loads IGlobal with stubbed engine deps (no rocketlib / model server / network)
so the dispatch logic — which vendor a logicalType resolves to, and that each
vendor is wired to its own synth function — is pinned without a live API call.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'cloud_tts'

# Reuse the contract-test JSONC parser (handles // comments and :// URLs). Imported
# package-relative: putting nodes/test on sys.path would let its node-named subpackages
# shadow the real node packages under src/nodes (see #1687).
from ..test_contracts import parse_service_json

_SERVICES = ['services.tts_openai.json', 'services.tts_elevenlabs.json']

#: Each registration's service and the credential type it declares.
_CREDENTIALS = {
    'services.tts_openai.json': 'openai',
    'services.tts_elevenlabs.json': 'elevenlabs',
    'services.tts_rime.json': 'rime',
}


def _load_iglobal():
    """Import nodes/cloud_tts/IGlobal.py standalone, stubbing engine-only deps.

    Stubs the engine-only modules only while the node imports, then restores
    sys.modules so the rocketlib/ai stubs never leak to sibling tests.
    """
    # Save prior state so the stubs are scoped to the import below: rocketlib, and the node
    # package alias with the modules built under it (built against the stubs, never left behind)
    _core = ('rocketlib',)
    _saved = {name: sys.modules.get(name) for name in _core}
    _saved.update(
        {name: mod for name, mod in sys.modules.items() if name == 'cloud_tts' or name.startswith('cloud_tts.')}
    )

    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IGlobalBase = type('IGlobalBase', (), {})
    sys.modules['rocketlib'] = rocketlib

    # Synthetic package so IGlobal's `from . import openai_tts, elevenlabs_tts` resolves.
    pkg = types.ModuleType('cloud_tts')
    pkg.__path__ = [str(_DIR)]
    sys.modules['cloud_tts'] = pkg
    try:
        loaded = {}
        for name in ('openai_tts', 'elevenlabs_tts', 'rime_tts', 'IGlobal'):
            spec = importlib.util.spec_from_file_location(f'cloud_tts.{name}', _DIR / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[f'cloud_tts.{name}'] = module
            spec.loader.exec_module(module)
            loaded[name] = module
        # The test's own copies: once the import is done the package alias is gone, so tests use these
        return loaded
    finally:
        for name in [name for name in sys.modules if name == 'cloud_tts' or name.startswith('cloud_tts.')]:
            if name not in _saved:
                _saved[name] = None
        for name, mod in _saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


_MODULES = _load_iglobal()
_ig = _MODULES['IGlobal']


class TestResolveEngine:
    def test_openai_logical_type(self):
        assert _ig._resolve_engine('tts_openai://node/1') == 'openai'

    def test_elevenlabs_logical_type(self):
        assert _ig._resolve_engine('tts_elevenlabs://node/1') == 'elevenlabs'

    def test_case_insensitive(self):
        assert _ig._resolve_engine('TTS_OPENAI://X') == 'openai'

    def test_unknown_logical_type_raises(self):
        with pytest.raises(Exception):
            _ig._resolve_engine('audio_tts://kokoro')


class TestEngineRegistry:
    def test_each_vendor_wired_to_its_own_synth(self):
        elevenlabs_tts, openai_tts = _MODULES['elevenlabs_tts'], _MODULES['openai_tts']

        assert _ig._ENGINES['openai']['synthesize'] is openai_tts.synthesize
        assert _ig._ENGINES['elevenlabs']['synthesize'] is elevenlabs_tts.synthesize

    @pytest.mark.parametrize('engine', ['openai', 'elevenlabs'])
    def test_entry_has_required_fields(self, engine):
        spec = _ig._ENGINES[engine]
        assert callable(spec['synthesize'])
        assert spec['label'], f'{engine} missing label'


class TestSharedVoiceSchema:
    """OpenAI and ElevenLabs voices are model-independent, so the voice is one
    flat property beside the model selector: every model shows it and the
    stored value survives a model switch. The key is the node's connection's.
    """

    @pytest.mark.parametrize('svc', _SERVICES)
    def test_model_is_the_selector(self, svc):
        data = parse_service_json(_DIR / svc)
        selector = data['properties'][0]
        assert selector['name'] == 'model'
        assert isinstance(selector['enum'], dict) and selector['enum']
        assert selector['default'] in selector['enum']

    @pytest.mark.parametrize('svc', _SERVICES)
    def test_voice_is_a_flat_property_with_its_default_in_the_enum(self, svc):
        data = parse_service_json(_DIR / svc)
        voice = f'{data["prefix"]}.voice'
        assert voice in data['properties']
        field = data['propertyDefinitions'][voice]
        assert field['default'] in [row[0] for row in field['enum']]

    @pytest.mark.parametrize('svc, kind', sorted(_CREDENTIALS.items()))
    def test_the_service_declares_its_vendors_credential_and_no_key(self, svc, kind):
        data = parse_service_json(_DIR / svc)
        key = f'{data["prefix"]}.apikey'
        assert {k: v for k, v in data['credentials'].items() if k not in ('label', 'description')} == {
            'type': kind,
            'properties': [key],
            'scopes': [{'field': 'model'}],
        }
        # The node's config holds no key: the key is the connection's form field, a secret (by its base)
        assert 'apikey' not in json.dumps(data['properties'])
        assert data['propertyDefinitions'][key]['base'] == 'llm.cloud.apikey'
        common = parse_service_json(_DIR.parent / 'core' / 'services.common.llm.json')
        assert common['propertyDefinitions']['llm.cloud.apikey']['secret'] is True
        # The old-format section is gone: no pipeline is converted any more
        assert 'legacy' not in data

    def test_elevenlabs_offers_only_models_its_text_to_speech_endpoint_serves(self):
        """The node posts to /v1/text-to-speech/{voice}: the list offers neither Eleven v4 nor v4 Turbo.

        ElevenLabs serves both only through Text to Dialogue (https://elevenlabs.io/docs/overview/models).
        """
        offered = parse_service_json(_DIR / 'services.tts_elevenlabs.json')['properties'][0]['enum']

        assert 'eleven_v4' not in offered and 'eleven_v4_turbo' not in offered

    def test_elevenlabs_offers_no_retired_voice_and_keeps_the_old_ones_loading(self):
        """The Default voices expire on December 31, 2026 (https://elevenlabs.io/docs/overview/capabilities/voices).

        A pipeline that stored one of the old ids still loads; the list does not offer it for a new choice.
        """
        field = parse_service_json(_DIR / 'services.tts_elevenlabs.json')['propertyDefinitions']['tts_elevenlabs.voice']
        deprecated = {row[0] for row in field['enum'] if len(row) > 2 and row[2].get('deprecated')}

        assert deprecated == {
            '21m00Tcm4TlvDq8ikWAM',
            'AZnzlk1XvdvUeBnXmlld',
            'EXAVITQu4vr4xnSDxMaL',
            'ErXwobaYiN019PkySvjV',
            'MF3mGyEYCl7XYWbV9V6O',
            'TxGEqnHWrfWFTfGW9XjX',
            'VR6AewLTigWG4xSOukaG',
            'pNInz6obpgDQGcFmaJgB',
            'yoZ06aMxZJJ28mfd3POQ',
        }
        assert field['default'] in {row[0] for row in field['enum']} - deprecated


# --------------------------------------------------------------------------- #
# Rime — the third vendor registration (services.tts_rime.json + rime_tts).
# Rime speakers are MODEL-SPECIFIC, so it does not share the single flat voice
# the OpenAI/ElevenLabs registrations use: each model branch carries its own
# `tts_rime.<model>.voice` enum, every one resolving to the `voice` key.
# --------------------------------------------------------------------------- #

#: Rime's endpoint under its API base.
_RIME_PATH = '/v1/rime-tts'
_RIME_MODELS = ['coda', 'arcana', 'mistv3', 'mistv2']


class _FakeResponse:
    def __init__(self, content=b'MP3BYTES', raise_exc=None):
        self.content = content
        self._raise = raise_exc

    def raise_for_status(self):
        if self._raise is not None:
            raise self._raise


class _FakeClient:
    """The node's client on its connection: captures the outgoing request and replays a configurable response."""

    def __init__(self):
        self.last = None
        self.response = _FakeResponse()

    def post(self, url, json=None, headers=None, timeout=None, **kw):
        self.last = types.SimpleNamespace(url=url, json=json, headers=headers, timeout=timeout)
        return self.response


@pytest.fixture
def fake_client():
    """A stand-in for the httpx client the IGlobal builds on the node's connection."""
    return _FakeClient()


def _connection(engine: str, allowed='*'):
    """The vendor's connection as the node keeps it, allowing ``allowed`` for ``model`` (every model by default)."""
    return StandInServer({engine: {'apikey': 'tts-key'}}, scopes={engine: {'model': allowed}}).credentials(engine)


def _global_on(engine: str, client: _FakeClient, allowed='*'):
    """The node's IGlobal on ``engine``, holding ``client`` and its connection, as ``beginGlobal`` leaves it."""
    g = _ig.IGlobal()
    g._engine, g._client, g._connection = engine, client, _connection(engine, allowed)
    return g


class TestRimeVendorContract:
    """rime_tts.synthesize — Rime's HTTP shape, discriminating an OpenAI/ElevenLabs
    copy-paste left unadapted (Rime uses modelId/speaker + Accept, no
    response_format). The key rides on the node's client.
    """

    def test_posts_to_rime_endpoint(self, fake_client):
        rime_tts = _MODULES['rime_tts']

        rime_tts.synthesize(fake_client, 'Hello from RocketRide', 'coda', 'astra')
        assert fake_client.last.url == _RIME_PATH
        assert fake_client.last.timeout == 120

    def test_body_uses_rime_field_names(self, fake_client):
        rime_tts = _MODULES['rime_tts']

        rime_tts.synthesize(fake_client, 'hi', 'mistv3', 'cove')
        body = fake_client.last.json
        assert body == {'text': 'hi', 'speaker': 'cove', 'modelId': 'mistv3'}
        assert 'response_format' not in body  # OpenAI leftover would break Rime
        assert 'model' not in body and 'model_id' not in body and 'voice' not in body

    def test_no_key_and_mpeg_accept(self, fake_client):
        rime_tts = _MODULES['rime_tts']

        rime_tts.synthesize(fake_client, 'hi', 'coda', 'astra')
        # The only header is the format: the key rides on the node's client
        assert fake_client.last.headers == {'Accept': 'audio/mpeg'}

    def test_returns_response_bytes(self, fake_client):
        rime_tts = _MODULES['rime_tts']

        fake_client.response = _FakeResponse(content=b'REALMP3')
        assert rime_tts.synthesize(fake_client, 'hi', 'coda', 'astra') == b'REALMP3'

    def test_raises_on_http_error(self, fake_client):
        rime_tts = _MODULES['rime_tts']

        fake_client.response = _FakeResponse(raise_exc=RuntimeError('boom'))
        with pytest.raises(RuntimeError):
            rime_tts.synthesize(fake_client, 'hi', 'coda', 'astra')

    def test_text_passed_verbatim_as_json(self, fake_client):
        rime_tts = _MODULES['rime_tts']

        rime_tts.synthesize(fake_client, 'Hello from RocketRide', 'coda', 'astra')
        assert fake_client.last.json['text'] == 'Hello from RocketRide'
        assert isinstance(fake_client.last.json, dict)  # json=, not data=


class TestRimeDispatch:
    def test_logical_type_resolves_to_rime(self):
        assert _ig._resolve_engine('tts_rime://node/1') == 'rime'
        assert _ig._resolve_engine('TTS_RIME://X') == 'rime'

    def test_registry_entry_wired_to_rime_synth(self):
        rime_tts = _MODULES['rime_tts']

        spec = _ig._ENGINES['rime']
        assert spec['synthesize'] is rime_tts.synthesize
        assert spec['label']

    def test_synthesize_dispatches_model_scoped_speaker(self, fake_client):
        """Shared engine → rime_tts: the model-scoped speaker (this call's `voice`)
        must reach Rime as `speaker`, and synthesize returns (mp3 bytes, audio/mpeg)
        with no temp file. Guards the old always-`astra` bug at the dispatch layer.
        """
        fake_client.response = _FakeResponse(content=b'AUDIO')
        g = _global_on('rime', fake_client)
        raw, mime = g.synthesize('speak this', 'mistv3', 'cove')
        assert (raw, mime) == (b'AUDIO', 'audio/mpeg')
        assert fake_client.last.json == {'text': 'speak this', 'speaker': 'cove', 'modelId': 'mistv3'}

    def test_synthesize_rejects_empty_audio(self, fake_client):
        """A 200 with an empty body must raise, not hand back a zero-byte clip."""
        fake_client.response = _FakeResponse(content=b'')
        g = _global_on('rime', fake_client)
        with pytest.raises(Exception, match='no audio'):
            g.synthesize('speak this', 'mistv3', 'cove')


class TestRimeSchema:
    """services.tts_rime.json — one speaker enum per model branch, every one named `voice`.

    A speaker field at the root would offer every model the same list, and Rime
    rejects an out-of-model speaker at request time — the trap that made the old
    standalone node always synthesize with the default speaker. Each branch's
    field is branch-specific (its own definition), so switching models keeps the
    other model's speaker and shows the new model's own list.
    """

    _SVC = 'services.tts_rime.json'

    def _data(self):
        return parse_service_json(_DIR / self._SVC)

    def _selector(self):
        selector = self._data()['properties'][0]
        assert selector['name'] == 'model'
        return selector

    def test_shares_cloud_tts_engine(self):
        data = self._data()
        assert data['path'] == 'nodes.cloud_tts'
        assert data['prefix'] == 'tts_rime'
        assert data['classType'] == ['audio']
        assert 'experimental' in data['capabilities']

    def test_models_are_the_selector_branches(self):
        selector = self._selector()
        assert set(selector['enum']) == set(_RIME_MODELS)
        assert selector['default'] in selector['enum']

    def test_each_branch_carries_its_own_voice_field(self):
        for model, branch in self._selector()['enum'].items():
            assert branch['properties'] == [f'tts_rime.{model}.voice'], f'{model} branch does not carry its speaker'

    def test_voice_fields_absent_from_the_root(self):
        root = self._data()['properties']
        for model in _RIME_MODELS:
            assert f'tts_rime.{model}.voice' not in root
        assert 'tts_rime.voice' not in root

    def test_voice_defaults_are_in_enum(self):
        data = self._data()
        for model in _RIME_MODELS:
            field = data['propertyDefinitions'][f'tts_rime.{model}.voice']
            values = [row[0] for row in field['enum']]
            assert field['default'] in values, f'{model} default {field["default"]} not in enum'


class TestInputLimit:
    """The cap is checked here because the vendor's 400 never explains itself.

    Rime's is per-model and four to five times lower than OpenAI's or
    ElevenLabs', so it is the cap a working pipeline hits simply by switching
    vendor — and `raise_for_status` drops the body that would have said so.
    """

    @staticmethod
    def _global(engine: str, client: _FakeClient):
        return _global_on(engine, client)

    def test_text_at_the_cap_still_reaches_the_vendor(self, fake_client):
        fake_client.response = _FakeResponse(content=b'AUDIO')
        self._global('rime', fake_client).synthesize('a' * 1000, 'coda', 'astra')
        assert fake_client.last is not None, 'a record at the cap must still be sent'

    def test_text_over_the_cap_never_reaches_the_vendor(self, fake_client):
        fake_client.response = _FakeResponse(content=b'AUDIO')
        with pytest.raises(Exception) as raised:
            self._global('rime', fake_client).synthesize('a' * 1001, 'coda', 'astra')
        assert fake_client.last is None, 'the request must not be sent'
        assert '1000' in str(raised.value) and '1001' in str(raised.value)

    def test_the_error_names_the_way_out(self, fake_client):
        with pytest.raises(Exception) as raised:
            self._global('rime', fake_client).synthesize('a' * 1001, 'coda', 'astra')
        message = str(raised.value)
        assert 'chunker' in message, 'say how to split the text'
        assert 'arcana' not in message, 'no Rime model is uncapped: Coda serves arcana requests'

    def test_every_other_rime_model_carries_the_cap(self, fake_client):
        # arcana included: Rime retired it on August 15, 2026 and serves its requests with Coda
        # (https://docs.rime.ai/docs/migrate-arcana-to-coda.md), whose cap is 1,000 characters
        for model in ('arcana', 'mistv2', 'mistv3'):
            fake_client.last = None
            with pytest.raises(Exception, match='1000 characters'):
                self._global('rime', fake_client).synthesize('a' * 1001, model, 'astra')
            assert fake_client.last is None

    def test_openai_keeps_its_own_cap(self, fake_client):
        with pytest.raises(Exception, match='4096 characters'):
            self._global('openai', fake_client).synthesize('a' * 4097, 'gpt-4o-mini-tts', 'alloy')

    def test_elevenlabs_keeps_its_own_cap(self, fake_client):
        with pytest.raises(Exception, match='5000 characters'):
            self._global('elevenlabs', fake_client).synthesize('a' * 5001, 'eleven_multilingual_v2', 'x')


# ==== The connection ============================================================

#: Each registration: its credential type, its API base and the header its key rides in.
_CONNECTIONS = {
    'rocketride.tts_openai': ('openai', 'https://api.openai.com/v1/', 'authorization', 'Bearer tts-key'),
    'rocketride.tts_elevenlabs': ('elevenlabs', 'https://api.elevenlabs.io', 'xi-api-key', 'tts-key'),
    'rocketride.tts_rime': ('rime', 'https://users.rime.ai', 'authorization', 'Bearer tts-key'),
}


class TestConnection:
    @pytest.fixture(autouse=True)
    def _no_installer(self, monkeypatch):
        """``beginGlobal`` declares its requirements; a stand-in ``depends`` keeps the real installer from running."""
        depends = types.ModuleType('depends')
        depends.depends = lambda requirements: None
        monkeypatch.setitem(sys.modules, 'depends', depends)

    @staticmethod
    def _global(provider: str, server: StandInServer):
        g = _ig.IGlobal()
        g.config = types.SimpleNamespace(node=types.SimpleNamespace(provider=provider))
        g.server = server
        return g

    @pytest.mark.parametrize('provider', sorted(_CONNECTIONS))
    def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(self, provider):
        kind, base, header, value = _CONNECTIONS[provider]
        server = StandInServer({kind: {'apikey': 'tts-key'}}, scopes={kind: {'model': '*'}})
        g = self._global(provider, server)

        g.beginGlobal()
        client = g._client
        assert server.fetches == [kind], 'one fetch, in beginGlobal'
        assert str(client.base_url).rstrip('/') == base.rstrip('/')
        assert client.headers[header] == value, "the connection's key reached the client"

        g.endGlobal()
        assert client.is_closed and g._client is None, 'endGlobal closed the client'

    @pytest.mark.parametrize('provider', sorted(_CONNECTIONS))
    def test_the_connection_is_kept_for_every_call(self, provider):
        kind = _CONNECTIONS[provider][0]
        server = StandInServer({kind: {'apikey': 'tts-key'}}, scopes={kind: {'model': ['m-allowed']}})
        g = self._global(provider, server)

        g.beginGlobal()
        try:
            kept = getattr(g, '_connection', None)
            assert kept is not None, 'beginGlobal keeps the connection it fetched'
            assert kept.allows('model', 'm-allowed') and not kept.allows('model', 'm-other')
        finally:
            g.endGlobal()

    def test_a_refused_fetch_fails_the_start(self):
        server = StandInServer({'rime': {'apikey': 'tts-key'}})
        server.refuse('rime', 'not_chosen', 'No connection is chosen for this node')
        g = self._global('rocketride.tts_rime', server)
        with pytest.raises(CredentialRefused, match='No connection is chosen'):
            g.beginGlobal()
        assert g._client is None

    def test_the_node_imports_nothing_of_the_egress_proxy(self):
        for path in _DIR.glob('*.py'):
            source = path.read_text(encoding='utf-8')
            assert 'ai.credentials' not in source and 'egress_chat' not in source, path.name


# ==== What the connection allows ==================================================


class TestModelScope:
    """Every call's model is checked against the models the node's connection allows, before anything is sent."""

    @pytest.mark.parametrize('engine,allowed,other', [('rime', 'coda', 'arcana'), ('openai', 'tts-1', 'tts-1-hd')])
    def test_a_model_the_connection_does_not_allow_never_reaches_the_vendor(self, fake_client, engine, allowed, other):
        g = _global_on(engine, fake_client, [allowed])

        with pytest.raises(CredentialRefused) as refused:
            g.synthesize('speak this', other, 'astra')

        assert refused.value.code == 'not_allowed' and other in str(refused.value)
        assert fake_client.last is None, 'the request reached the vendor'

    def test_a_model_the_connection_allows_is_spoken(self, fake_client):
        fake_client.response = _FakeResponse(content=b'AUDIO')
        g = _global_on('rime', fake_client, ['coda'])

        assert g.synthesize('speak this', 'coda', 'astra') == (b'AUDIO', 'audio/mpeg')
        assert fake_client.last.json['modelId'] == 'coda'
