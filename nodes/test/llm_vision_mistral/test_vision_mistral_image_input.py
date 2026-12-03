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
llm_vision_mistral never reads a local file named in its image input (R277).

The driver used to accept, beside an http(s) URL and a ``data:`` URI, any
string naming an existing local file of up to 10 MB: it opened the file,
base64-encoded it and uploaded it to Mistral, so whoever controlled the image
input could send out any file the engine can read. Only an http(s) URL
(Mistral fetches it) and a ``data:image/...`` or ``data:application/...`` URI
are accepted now, and anything else is refused before any file-system call.

The driver is loaded from its file over stand-in SDKs, and its chat is built
without ``__init__``: the two image-input methods use no state, so no test
needs a key, a connection or a network.
"""

import base64
import builtins
import importlib.util
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

#: The driver module's file.
_DRIVER = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_mistral' / 'mistral_vision.py'

#: A 1x1 PNG: a file the old driver would have read and uploaded.
_PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d4948445200000001000000010806000000'
    '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082'
)

#: What the refusal says: the two accepted forms, and that a local path is not one.
_REFUSAL = r'http\(s\) URL or a data: URI; a local file path is not accepted'

#: Stands in for the temp file's path in the parameters (``tmp_path`` is a fixture).
_TEMP_FILE = object()


# ==== The driver, over stand-in SDKs ==============================================


def _module(name: str, **attributes) -> types.ModuleType:
    """A stand-in module with the given attributes."""
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@pytest.fixture
def driver(monkeypatch) -> types.ModuleType:
    """The mistral_vision module, loaded from its file and never cached in ``sys.modules``."""
    mistral = _module('mistralai.client', Mistral=object)
    stand_ins = {
        'depends': SimpleNamespace(depends=lambda _requirements: None),
        'httpx': _module('httpx', Client=lambda **kwargs: object()),
        'mistralai': _module('mistralai', Mistral=object, client=mistral),
        'mistralai.client': mistral,
        'mistral_common.tokens.tokenizers.mistral': _module(
            'mistral_common.tokens.tokenizers.mistral', MistralTokenizer=object
        ),
    }
    for name, stand_in in stand_ins.items():
        monkeypatch.setitem(sys.modules, name, stand_in)
    spec = importlib.util.spec_from_file_location('_r277_mistral_vision', _DRIVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def chat(driver):
    """The driver's chat, built without ``__init__``: the image-input methods read no state."""
    return driver.Chat.__new__(driver.Chat)


class _Tripwire:
    """Stands in for ``os`` and ``open``: any call through it fails the test."""

    def __init__(self, name: str):
        """Name the stand-in (``os``, ``os.path.exists``, ``open``) for the failure message."""
        self._name = name

    def __getattr__(self, attribute: str) -> '_Tripwire':
        """Any attribute is another tripwire: ``os.path.exists`` is one."""
        return _Tripwire(f'{self._name}.{attribute}')

    def __call__(self, *args, **kwargs):
        """Fail the test (``pytest.fail`` is a BaseException, so no ``except Exception`` hides it)."""
        pytest.fail(f'mistral_vision called {self._name}{args!r}: an image input must reach no file-system call')


@contextmanager
def _no_file_system(monkeypatch, driver: types.ModuleType):
    """Within the block, the driver's ``os`` and every ``open`` fail the test when called."""
    with monkeypatch.context() as patch:
        patch.setattr(driver, 'os', _Tripwire('os'))
        patch.setattr(builtins, 'open', _Tripwire('open'))
        yield


# ==== A local path is refused, and never opened ===================================


@pytest.mark.parametrize(
    'image',
    [
        _TEMP_FILE,
        'C:\\Windows\\win.ini',
        'file:///etc/passwd',
        'file:///C:/Windows/win.ini',
        '/etc/passwd',
        'secrets/key.pem',
    ],
    ids=['temp-file', 'windows-path', 'file-url', 'file-url-windows', 'posix-path', 'relative-path'],
)
def test_a_local_path_is_refused_before_any_file_system_call(monkeypatch, tmp_path, driver, chat, image):
    if image is _TEMP_FILE:
        # A real image file well under 10 MB: the old driver read it and uploaded it
        target = tmp_path / 'secret.png'
        target.write_bytes(_PNG)
        image = str(target)
    with _no_file_system(monkeypatch, driver):
        assert chat._validateImageInput(image) is False
        with pytest.raises(ValueError, match=_REFUSAL):
            chat._processImageInput(image)


def test_a_real_file_is_refused_with_the_file_system_in_reach(tmp_path, chat):
    # No tripwire: the refusal is the driver's answer, not the tripwire's doing
    target = tmp_path / 'secret.png'
    target.write_bytes(_PNG)
    assert chat._validateImageInput(str(target)) is False
    with pytest.raises(ValueError, match=_REFUSAL):
        chat._processImageInput(str(target))


# ==== A URL or a data: URI passes through unchanged ===============================


@pytest.mark.parametrize(
    'image',
    [
        'https://example.com/cat.png',
        'http://example.com/cat.png',
        'data:image/png;base64,' + base64.b64encode(_PNG).decode('ascii'),
        'data:application/pdf;base64,JVBERi0xLjQK',
    ],
    ids=['https-url', 'http-url', 'data-image', 'data-application'],
)
def test_a_url_or_a_data_uri_passes_through_unchanged(monkeypatch, driver, chat, image):
    with _no_file_system(monkeypatch, driver):
        assert chat._validateImageInput(image) is True
        assert chat._processImageInput(image) == {'type': 'image_url', 'image_url': image}
