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
import sys
import types
from pathlib import Path

import pytest

# Imported before the node loads behind its rocketlib stub: the node's own
# import of the metrics singleton then finds it already loaded
from ai.web.metrics.metrics import metrics

_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'cloud_tts'

# Reuse the contract-test JSONC parser (handles // comments and :// URLs). Imported
# package-relative: putting nodes/test on sys.path would let its node-named subpackages
# shadow the real node packages under src/nodes (see #1687).
from ..test_contracts import parse_service_json

_SERVICES = ['services.tts_openai.json', 'services.tts_elevenlabs.json']


def _load_iglobal():
    """Import nodes/cloud_tts/IGlobal.py (and IInstance.py beside it) standalone, stubbing engine-only deps.

    Stubs the engine-only modules only while the node imports, then restores
    sys.modules so the rocketlib/ai stubs never leak to sibling tests.
    """
    # Save prior state so the stubs are scoped to the import below.
    _core = ('rocketlib',)
    _saved = {name: sys.modules.get(name) for name in _core}

    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IGlobalBase = type('IGlobalBase', (), {})
    rocketlib.IInstanceBase = type('IInstanceBase', (), {})
    rocketlib.AVI_ACTION = types.SimpleNamespace(BEGIN='begin', WRITE='write', END='end')
    rocketlib.warning = lambda *args, **kwargs: None
    sys.modules['rocketlib'] = rocketlib

    # Synthetic package so IGlobal's `from . import openai_tts, elevenlabs_tts` resolves.
    pkg = types.ModuleType('cloud_tts')
    pkg.__path__ = [str(_DIR)]
    sys.modules['cloud_tts'] = pkg
    try:
        for name in ('openai_tts', 'elevenlabs_tts', 'rime_tts', 'mp3_length', 'IGlobal', 'IInstance'):
            spec = importlib.util.spec_from_file_location(f'cloud_tts.{name}', _DIR / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[f'cloud_tts.{name}'] = module
            spec.loader.exec_module(module)
        return sys.modules['cloud_tts.IGlobal']
    finally:
        for name, mod in _saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


_ig = _load_iglobal()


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
        from cloud_tts import elevenlabs_tts, openai_tts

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
    stored value survives a model switch. The key is a required secret the
    account variable supplies.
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

    @pytest.mark.parametrize('svc', _SERVICES)
    def test_apikey_is_a_required_secret_from_an_account_variable(self, svc):
        data = parse_service_json(_DIR / svc)
        apikey = f'{data["prefix"]}.apikey'
        assert apikey in data['properties']
        field = data['propertyDefinitions'][apikey]
        assert field['base'] == 'llm.cloud.apikey'
        assert field['required'] is True
        assert field['env'] == f'ROCKETRIDE_{data["prefix"].upper()}_APIKEY'


# --------------------------------------------------------------------------- #
# Rime — the third vendor registration (services.tts_rime.json + rime_tts).
# Rime speakers are MODEL-SPECIFIC, so it does not share the single flat voice
# the OpenAI/ElevenLabs registrations use: each model branch carries its own
# `tts_rime.<model>.voice` enum, every one resolving to the `voice` key.
# --------------------------------------------------------------------------- #

_RIME_URL = 'https://users.rime.ai/v1/rime-tts'
_RIME_MODELS = ['coda', 'arcana', 'mistv3', 'mistv2']


class _FakeResponse:
    def __init__(self, content=b'MP3BYTES', raise_exc=None):
        self.content = content
        self._raise = raise_exc

    def raise_for_status(self):
        if self._raise is not None:
            raise self._raise


class _FakeRequests:
    """Captures the outgoing request and replays a configurable response."""

    def __init__(self):
        self.last = None
        self.response = _FakeResponse()

    def post(self, url, json=None, headers=None, timeout=None, **kw):
        self.last = types.SimpleNamespace(url=url, json=json, headers=headers, timeout=timeout)
        return self.response


@pytest.fixture
def fake_requests():
    """Install a stub `requests` (lazily imported inside rime_tts.synthesize)."""
    fake = _FakeRequests()
    req_mod = types.ModuleType('requests')
    req_mod.post = fake.post
    saved = sys.modules.get('requests')
    sys.modules['requests'] = req_mod
    try:
        yield fake
    finally:
        if saved is None:
            sys.modules.pop('requests', None)
        else:
            sys.modules['requests'] = saved


class TestRimeVendorContract:
    """rime_tts.synthesize — Rime's HTTP shape, discriminating an OpenAI/ElevenLabs
    copy-paste left unadapted (Rime uses modelId/speaker + Bearer + Accept, no
    response_format and no xi-api-key).
    """

    def test_posts_to_rime_endpoint(self, fake_requests):
        from cloud_tts import rime_tts

        rime_tts.synthesize('Hello from RocketRide', 'coda', 'astra', 'rk_test')
        assert fake_requests.last.url == _RIME_URL
        assert fake_requests.last.timeout == 120

    def test_body_uses_rime_field_names(self, fake_requests):
        from cloud_tts import rime_tts

        rime_tts.synthesize('hi', 'mistv3', 'cove', 'rk_test')
        body = fake_requests.last.json
        assert body == {'text': 'hi', 'speaker': 'cove', 'modelId': 'mistv3'}
        assert 'response_format' not in body  # OpenAI leftover would break Rime
        assert 'model' not in body and 'model_id' not in body and 'voice' not in body

    def test_bearer_auth_and_mpeg_accept(self, fake_requests):
        from cloud_tts import rime_tts

        rime_tts.synthesize('hi', 'coda', 'astra', 'secret-key')
        headers = fake_requests.last.headers
        assert headers['Authorization'] == 'Bearer secret-key'
        assert headers['Content-Type'] == 'application/json'
        assert headers['Accept'] == 'audio/mpeg'
        assert 'xi-api-key' not in headers  # ElevenLabs leftover

    def test_returns_response_bytes(self, fake_requests):
        from cloud_tts import rime_tts

        fake_requests.response = _FakeResponse(content=b'REALMP3')
        assert rime_tts.synthesize('hi', 'coda', 'astra', 'k') == b'REALMP3'

    def test_raises_on_http_error(self, fake_requests):
        from cloud_tts import rime_tts

        fake_requests.response = _FakeResponse(raise_exc=RuntimeError('boom'))
        with pytest.raises(RuntimeError):
            rime_tts.synthesize('hi', 'coda', 'astra', 'k')

    def test_text_passed_verbatim_as_json(self, fake_requests):
        from cloud_tts import rime_tts

        rime_tts.synthesize('Hello from RocketRide', 'coda', 'astra', 'k')
        assert fake_requests.last.json['text'] == 'Hello from RocketRide'
        assert isinstance(fake_requests.last.json, dict)  # json=, not data=


class TestRimeDispatch:
    def test_logical_type_resolves_to_rime(self):
        assert _ig._resolve_engine('tts_rime://node/1') == 'rime'
        assert _ig._resolve_engine('TTS_RIME://X') == 'rime'

    def test_registry_entry_wired_to_rime_synth(self):
        from cloud_tts import rime_tts

        spec = _ig._ENGINES['rime']
        assert spec['synthesize'] is rime_tts.synthesize
        assert spec['label']

    def test_synthesize_dispatches_model_scoped_speaker(self, fake_requests):
        """Shared engine → rime_tts: the model-scoped speaker (this call's `voice`)
        must reach Rime as `speaker`, and synthesize returns (mp3 bytes, audio/mpeg)
        with no temp file. Guards the old always-`astra` bug at the dispatch layer.
        """
        fake_requests.response = _FakeResponse(content=b'AUDIO')
        g = _ig.IGlobal()
        g._engine, g._api_key = 'rime', 'k'
        raw, mime = g.synthesize('speak this', 'mistv3', 'cove')
        assert (raw, mime) == (b'AUDIO', 'audio/mpeg')
        assert fake_requests.last.json == {'text': 'speak this', 'speaker': 'cove', 'modelId': 'mistv3'}

    def test_synthesize_rejects_empty_audio(self, fake_requests):
        """A 200 with an empty body must raise, not hand back a zero-byte clip."""
        fake_requests.response = _FakeResponse(content=b'')
        g = _ig.IGlobal()
        g._engine, g._api_key = 'rime', 'k'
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

    def test_apikey_is_shared_by_every_model(self):
        data = self._data()
        assert 'tts_rime.apikey' in data['properties']
        field = data['propertyDefinitions']['tts_rime.apikey']
        assert field['required'] is True
        assert field['env'] == 'ROCKETRIDE_TTS_RIME_APIKEY'


class TestInputLimit:
    """The cap is checked here because the vendor's 400 never explains itself.

    Rime's is per-model and four to five times lower than OpenAI's or
    ElevenLabs', so it is the cap a working pipeline hits simply by switching
    vendor — and `raise_for_status` drops the body that would have said so.
    """

    @staticmethod
    def _global(engine: str):
        g = _ig.IGlobal()
        g._engine, g._api_key = engine, 'k'
        return g

    def test_text_at_the_cap_still_reaches_the_vendor(self, fake_requests):
        fake_requests.response = _FakeResponse(content=b'AUDIO')
        self._global('rime').synthesize('a' * 1000, 'coda', 'astra')
        assert fake_requests.last is not None, 'a record at the cap must still be sent'

    def test_text_over_the_cap_never_reaches_the_vendor(self, fake_requests):
        fake_requests.response = _FakeResponse(content=b'AUDIO')
        with pytest.raises(Exception) as raised:
            self._global('rime').synthesize('a' * 1001, 'coda', 'astra')
        assert fake_requests.last is None, 'the request must not be sent'
        assert '1000' in str(raised.value) and '1001' in str(raised.value)

    def test_the_error_names_the_way_out(self, fake_requests):
        with pytest.raises(Exception) as raised:
            self._global('rime').synthesize('a' * 1001, 'coda', 'astra')
        message = str(raised.value)
        assert 'chunker' in message, 'say how to split the text'
        assert 'arcana' in message, 'name the model that has no cap'

    def test_arcana_is_uncapped(self, fake_requests):
        fake_requests.response = _FakeResponse(content=b'AUDIO')
        self._global('rime').synthesize('a' * 50000, 'arcana', 'astra')
        assert fake_requests.last is not None, 'arcana is documented as uncapped'

    def test_every_other_rime_model_carries_the_cap(self, fake_requests):
        for model in ('mistv2', 'mistv3'):
            fake_requests.last = None
            with pytest.raises(Exception, match='1000 characters'):
                self._global('rime').synthesize('a' * 1001, model, 'astra')
            assert fake_requests.last is None

    def test_openai_keeps_its_own_cap(self, fake_requests):
        with pytest.raises(Exception, match='4096 characters'):
            self._global('openai').synthesize('a' * 4097, 'gpt-4o-mini-tts', 'alloy')

    def test_elevenlabs_keeps_its_own_cap(self, fake_requests):
        with pytest.raises(Exception, match='5000 characters'):
            self._global('elevenlabs').synthesize('a' * 5001, 'eleven_multilingual_v2', 'x')


# --------------------------------------------------------------------------- #
# Media metering (R190): the audio a call produced, as `audio_seconds`.
# The vendors answer with MP3 and no length; the frames carry it.
# --------------------------------------------------------------------------- #


def _mp3_frames(count: int, *, mpeg2: bool = False) -> bytes:
    """``count`` silent frames: MPEG-1 Layer III 128 kbps 44.1 kHz, or MPEG-2 Layer III 64 kbps 22.05 kHz."""
    if mpeg2:
        header, length = bytes((0xFF, 0xF3, 0x80, 0x44)), 72 * 64000 // 22050
    else:
        header, length = bytes((0xFF, 0xFB, 0x90, 0x44)), 144 * 128000 // 44100
    return (header + bytes(length - 4)) * count


class TestMp3Length:
    """mp3_length.mp3_seconds: every frame's samples over its rate, whatever wraps the frames."""

    def test_frames_add_up_to_the_clip_length(self):
        from cloud_tts.mp3_length import mp3_seconds

        # 1152 samples at 44.1 kHz per frame
        assert mp3_seconds(_mp3_frames(115)) == pytest.approx(115 * 1152 / 44100)

    def test_mpeg2_layer3_frames_hold_half_the_samples(self):
        from cloud_tts.mp3_length import mp3_seconds

        assert mp3_seconds(_mp3_frames(100, mpeg2=True)) == pytest.approx(100 * 576 / 22050)

    def test_id3_tags_around_the_frames_are_not_audio(self):
        from cloud_tts.mp3_length import mp3_seconds

        # An ID3v2 tag of 300 bytes (size in four 7-bit bytes: 2 * 128 + 44) before, an ID3v1 tag after;
        # the tag's body looks like frame headers, which only skipping the tag keeps out of the count
        id3v2 = b'ID3\x04\x00\x00' + bytes((0, 0, 2, 44)) + bytes((0xFF, 0xFB, 0x90, 0x44)) * 75
        id3v1 = b'TAG' + bytes(125)
        assert mp3_seconds(id3v2 + _mp3_frames(10) + id3v1) == pytest.approx(10 * 1152 / 44100)

    def test_bytes_with_no_frame_are_no_audio(self):
        from cloud_tts.mp3_length import mp3_seconds

        assert mp3_seconds(b'') == 0.0
        assert mp3_seconds(b'MP3BYTES') == 0.0
        assert mp3_seconds(b'\xff' * 64) == 0.0


class TestAudioSecondsMetering:
    """IInstance.writeText meters the clip it produced once, in whole seconds."""

    @staticmethod
    def _instance(clip: bytes):
        IInstance = sys.modules['cloud_tts.IInstance'].IInstance
        node = IInstance.__new__(IInstance)
        node.IGlobal = types.SimpleNamespace(synthesize=lambda text, model, voice: (clip, 'audio/mpeg'))
        node.settings = types.SimpleNamespace(model='m', voice='v')
        written = []
        node.instance = types.SimpleNamespace(writeAudio=lambda action, mime, raw=b'': written.append(action))
        return node, written

    def test_the_clip_produced_is_metered_as_audio_seconds(self):
        metrics.reset()
        node, written = self._instance(_mp3_frames(115))  # 3.004 s
        node.writeText('speak this')
        assert metrics.report()['counters'] == {'audio_seconds': 3}
        assert written == ['begin', 'write', 'end']

        node.writeText('and this')
        assert metrics.report()['counters'] == {'audio_seconds': 6}, 'each call is its own item'

    def test_blank_text_produces_and_meters_nothing(self):
        metrics.reset()
        node, written = self._instance(_mp3_frames(115))
        node.writeText('   ')
        assert metrics.report()['counters'] == {} and written == []
