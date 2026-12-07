# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
The ``Kokoro`` facade (``ai.common.models.audio``).

A stand-in ``KPipeline`` speaks a fixed tone, so the local path runs the real
``KokoroLoader`` preprocess, inference and postprocess without the kokoro
package; a stand-in client answers with what that path produced, so both
paths are shown to return the same WAV bytes.
"""

import base64
import threading

import numpy as np
import pytest

from ai.common.models import shared
from ai.common.models.audio import kokoro_loader
from ai.common.models.audio.kokoro_loader import Kokoro, KokoroLoader


def _local(monkeypatch):
    """A stand-in local load: one tone-speaking pipeline per language, the loads recorded."""
    loads = []

    def pipeline(text, voice, speed):
        yield None, None, np.full(240, 0.25, dtype=np.float32)

    def load(model_name, device=None, lang_code='a', repo_id='hexgrad/Kokoro-82M', **kwargs):
        loads.append(lang_code)
        return {'pipeline': pipeline, '_lock': threading.Lock()}, {'lang_code': lang_code}, -1

    monkeypatch.setattr(kokoro_loader, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(KokoroLoader, 'load', staticmethod(load))
    return loads


def test_local_facades_of_one_language_share_one_pipeline(monkeypatch):
    loads = _local(monkeypatch)
    a, b, c = Kokoro('a'), Kokoro('a'), Kokoro('b')
    assert loads == ['a', 'b']
    assert a._bundle is b._bundle and c._bundle is not a._bundle
    for facade in (a, b, c):
        facade.disconnect()
    assert shared.loaded_models() == {}
    # A disconnected facade its owner still holds keeps no weights alive
    assert all(facade._bundle is None for facade in (a, b, c))


def test_local_synthesis_returns_a_wav(monkeypatch):
    _local(monkeypatch)
    facade = Kokoro('a')
    wav = facade.synthesize('hello', 'af_heart')
    assert wav[:4] == b'RIFF' and wav[8:12] == b'WAVE'
    facade.disconnect()


class _Client:
    """Model-server client stand-in: records the load, answers with the WAV it was given."""

    loaded: list = []
    commands: list = []
    wav: bytes = b''
    refuse = False

    def __init__(self, address):
        self.metadata = {}
        self.disconnected = False

    def load_model(self, model_name, model_type, loader_options):
        if _Client.refuse:
            raise ConnectionError('No loader for model type: kokoro')
        _Client.loaded.append((model_name, model_type, loader_options))

    def send_command(self, command, arguments):
        _Client.commands.append((command, arguments))
        return {'result': [{'wav_base64': base64.b64encode(_Client.wav).decode('ascii')}]}

    def disconnect(self):
        self.disconnected = True


def test_under_a_model_server_the_facade_proxies_and_returns_the_same_wav(monkeypatch):
    # The local path's bytes, then the same bytes over the wire
    _local(monkeypatch)
    local = Kokoro('a')
    _Client.wav = local.synthesize('hello', 'af_heart')
    local.disconnect()

    _Client.loaded, _Client.refuse = [], False
    monkeypatch.setattr(kokoro_loader, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(kokoro_loader, 'ModelClient', _Client)
    monkeypatch.setattr(KokoroLoader, 'load', staticmethod(lambda *a, **k: pytest.fail('no local load')))
    remote = Kokoro('a')

    assert remote.synthesize('hello', 'af_heart') == _Client.wav
    assert _Client.loaded == [('hexgrad/Kokoro-82M', 'kokoro', {'lang_code': 'a', 'repo_id': 'hexgrad/Kokoro-82M'})]
    assert shared.loaded_models() == {}
    remote.disconnect()


def test_remote_synthesis_sends_the_command_the_model_server_serves(monkeypatch):
    _Client.wav, _Client.commands, _Client.refuse = b'RIFF', [], False
    monkeypatch.setattr(kokoro_loader, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(kokoro_loader, 'ModelClient', _Client)
    remote = Kokoro('a')
    remote.synthesize('hello', 'af_heart')
    remote.disconnect()
    assert _Client.commands == [
        (
            'rrext_ms_inference',
            {'inputs': [{'text': 'hello', 'voice': 'af_heart', 'speed': 1.0}], 'output_fields': ['wav_base64']},
        )
    ]


def test_a_refused_remote_load_closes_its_connection(monkeypatch):
    built = []

    class Refusing(_Client):
        def __init__(self, address):
            super().__init__(address)
            built.append(self)

    _Client.refuse = True
    monkeypatch.setattr(kokoro_loader, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(kokoro_loader, 'ModelClient', Refusing)
    try:
        with pytest.raises(ConnectionError, match='No loader for model type'):
            Kokoro('a')
    finally:
        _Client.refuse = False
    assert [client.disconnected for client in built] == [True]


def _real_load(monkeypatch, tmp_path, dictionary):
    """``KokoroLoader.load`` with stand-in ``depends``, ``kokoro`` and ``unidic``; returns what they saw."""
    import os
    import subprocess
    import sys
    import types

    seen = {'installed': [], 'ran': [], 'built': []}
    dicdir = tmp_path / 'dicdir'
    dicdir.mkdir()
    if dictionary:
        (dicdir / 'mecabrc').write_text('')

    class KPipeline:
        def __init__(self, lang_code, repo_id, device):
            seen['built'].append((lang_code, list(seen['installed'])))

    monkeypatch.setitem(
        sys.modules,
        'depends',
        types.SimpleNamespace(depends=lambda path: seen['installed'].append(os.path.basename(path))),
    )
    monkeypatch.setitem(sys.modules, 'kokoro', types.SimpleNamespace(KPipeline=KPipeline))
    monkeypatch.setitem(sys.modules, 'unidic', types.SimpleNamespace(DICDIR=str(dicdir)))
    monkeypatch.setattr(subprocess, 'run', lambda args, check: seen['ran'].append(args[1:]))
    monkeypatch.setattr(KokoroLoader, '_ensure_dependencies', classmethod(lambda cls: None))
    return seen


@pytest.mark.parametrize(
    'lang, files',
    [('j', ['requirements_kokoro_ja.txt']), ('z', ['requirements_kokoro_zh.txt']), ('a', []), ('e', [])],
)
def test_a_japanese_or_mandarin_pipeline_installs_its_language_before_it_is_built(monkeypatch, tmp_path, lang, files):
    seen = _real_load(monkeypatch, tmp_path, dictionary=True)
    KokoroLoader.load('hexgrad/Kokoro-82M', lang_code=lang)
    assert seen['built'] == [(lang, files)]
    assert seen['ran'] == []


def test_a_japanese_pipeline_downloads_the_unidic_dictionary_once_missing(monkeypatch, tmp_path):
    seen = _real_load(monkeypatch, tmp_path, dictionary=False)
    KokoroLoader.load('hexgrad/Kokoro-82M', lang_code='j')
    assert seen['ran'] == [['-m', 'unidic', 'download']]
