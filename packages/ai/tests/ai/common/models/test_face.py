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
Face detection (``ai.common.models.vision.face``): the BlazeFace loader and its facade (R27).

Moved from the face_detection node. The missing-system-library mapping and the
detector build run against stand-in mediapipe modules (no mediapipe install);
the facade runs over a stand-in loader locally, where one detector per
threshold is shared through the registry, and over a stand-in client under a
model server, where it proxies like every other model.
"""

import sys
import types

import pytest
from PIL import Image

from ai.common.models import shared
from ai.common.models.vision import face
from ai.common.models.vision.face import FaceDetector, FaceDetectorLoader

# ---------------------------------------------------------------------------
# The missing-system-library mapping
# ---------------------------------------------------------------------------


def test_missing_lib_error_known_soname_gives_install_hint():
    err = FaceDetectorLoader._missing_lib_error(
        OSError('libGLESv2.so.2: cannot open shared object file: No such file or directory')
    )
    assert isinstance(err, RuntimeError)
    assert 'libGLESv2.so.2' in str(err) and 'apt-get install -y libgles2' in str(err)


def test_missing_lib_error_unknown_soname_falls_back_to_generic():
    err = FaceDetectorLoader._missing_lib_error(
        OSError('libfoo.so.7: cannot open shared object file: No such file or directory')
    )
    assert isinstance(err, RuntimeError) and 'libfoo.so.7' in str(err)


def test_missing_lib_error_unrelated_oserror_passes_through():
    original = OSError('some unrelated failure')
    assert FaceDetectorLoader._missing_lib_error(original) is original


# ---------------------------------------------------------------------------
# The detector build, against stand-in mediapipe modules
# ---------------------------------------------------------------------------


def _stub_mediapipe(create_from_options):
    """Minimal mediapipe stubs so _build_detector's lazy imports resolve."""
    mp = types.ModuleType('mediapipe')
    mp.__path__ = []
    tasks = types.ModuleType('mediapipe.tasks')
    tasks.__path__ = []
    py = types.ModuleType('mediapipe.tasks.python')
    py.__path__ = []
    py.BaseOptions = lambda **_k: object()
    vision = types.ModuleType('mediapipe.tasks.python.vision')
    vision.__path__ = []
    vision.FaceDetectorOptions = lambda **_k: object()
    vision.RunningMode = type('RunningMode', (), {'IMAGE': 1})
    vision.FaceDetector = type('FaceDetector', (), {'create_from_options': staticmethod(create_from_options)})
    tasks.python = py
    py.vision = vision
    return {
        'mediapipe': mp,
        'mediapipe.tasks': tasks,
        'mediapipe.tasks.python': py,
        'mediapipe.tasks.python.vision': vision,
    }


def test_build_detector_translates_missing_lib(monkeypatch):
    def _raise(_opts):
        raise OSError('libGLESv2.so.2: cannot open shared object file: No such file or directory')

    for name, mod in _stub_mediapipe(_raise).items():
        monkeypatch.setitem(sys.modules, name, mod)
    with pytest.raises(RuntimeError, match='apt-get install -y libgles2'):
        FaceDetectorLoader._build_detector('/tmp/model.tflite', 0.5)


def test_build_detector_succeeds_when_lib_present(monkeypatch):
    sentinel = object()
    for name, mod in _stub_mediapipe(lambda _opts: sentinel).items():
        monkeypatch.setitem(sys.modules, name, mod)
    assert FaceDetectorLoader._build_detector('/tmp/model.tflite', 0.5) is sentinel


# ---------------------------------------------------------------------------
# Rescaling to the original image's coordinates
# ---------------------------------------------------------------------------


def test_rescale_to_original_maps_box_centroid_and_landmarks():
    faces = [
        {
            'label': 'face',
            'score': 0.9,
            'box': {'x1': 100.0, 'y1': 50.0, 'x2': 200.0, 'y2': 150.0},
            'centroid': {'x': 150.0, 'y': 100.0},
            'landmarks': [{'name': 'nose_tip', 'x': 150.0, 'y': 100.0}],
        }
    ]
    # inference at (1000, 500), original (2000, 1000) -> fx = fy = 2.
    out = FaceDetector._rescale_to_original(faces, (1000, 500), 2000, 1000)
    assert out[0]['box'] == {'x1': 200.0, 'y1': 100.0, 'x2': 400.0, 'y2': 300.0}
    assert out[0]['centroid'] == {'x': 300.0, 'y': 200.0}
    assert (out[0]['landmarks'][0]['x'], out[0]['landmarks'][0]['y']) == (300.0, 200.0)


def test_rescale_to_original_noop_when_sizes_match():
    faces = [{'box': {'x1': 1.0, 'y1': 2.0, 'x2': 3.0, 'y2': 4.0}}]
    out = FaceDetector._rescale_to_original(faces, (500, 500), 500, 500)
    assert out[0]['box'] == {'x1': 1.0, 'y1': 2.0, 'x2': 3.0, 'y2': 4.0}


# ---------------------------------------------------------------------------
# The facade: local through the registry, a proxy under a model server
# ---------------------------------------------------------------------------

#: One face in the downscaled image, with its keypoints, as the loader's inference reports it
_FACE = {
    'label': 'face',
    'score': 0.9,
    'box': {'x1': 10.0, 'y1': 10.0, 'x2': 20.0, 'y2': 20.0},
    'centroid': {'x': 15.0, 'y': 15.0},
    'landmarks': [{'name': 'nose_tip', 'x': 15.0, 'y': 15.0}],
}


def _local_loader(monkeypatch):
    """A stand-in BlazeFace load (records each threshold it loads) and detection (one face per image)."""
    loads = []

    def load(model_name, device=None, profile='short', threshold=0.5, **kwargs):
        loads.append(threshold)
        return {'detector': object(), '_lock': __import__('threading').Lock()}, {'threshold': threshold}, -1

    monkeypatch.setattr(face, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(FaceDetectorLoader, 'load', staticmethod(load))
    monkeypatch.setattr(
        FaceDetectorLoader,
        'inference',
        staticmethod(lambda model, pre, metadata=None, **kw: {'items': [[dict(_FACE)] for _ in pre['images']]}),
    )
    return loads


def test_local_detectors_of_one_threshold_share_one_copy(monkeypatch):
    loads = _local_loader(monkeypatch)
    a, b, c = FaceDetector(0.5), FaceDetector(0.5), FaceDetector(0.7)
    assert loads == [0.5, 0.7]
    assert a._bundle is b._bundle and a.lock is b.lock and c._bundle is not a._bundle
    for detector in (a, b, c):
        detector.close()
    assert shared.loaded_models() == {}
    # A closed detector its owner still holds keeps no weights alive
    assert all(detector._bundle is None for detector in (a, b, c))


def test_local_detect_keeps_landmarks_only_when_asked(monkeypatch):
    _local_loader(monkeypatch)
    detector = FaceDetector(0.5)
    image = Image.new('RGB', (64, 48))
    with_landmarks = detector.detect(image, emit_landmarks=True)
    without = detector.detect(image, emit_landmarks=False)
    assert with_landmarks[0]['landmarks'][0]['name'] == 'nose_tip'
    assert 'landmarks' not in without[0] and without[0]['box'] == _FACE['box']
    detector.close()


class _Client:
    """Model-server client stand-in: records the load and answers with one face."""

    loaded: list = []
    sent: list = []

    def __init__(self, address):
        self.metadata = {}
        self.disconnected = False

    def load_model(self, model_name, model_type, loader_options):
        _Client.loaded.append((model_name, model_type, loader_options))

    def send_command(self, command, arguments):
        _Client.sent.append((command, arguments['output_fields']))
        return {'result': [{'faces': [dict(_FACE)]}]}

    def disconnect(self):
        self.disconnected = True


def test_under_a_model_server_the_facade_proxies_and_loads_nothing_here(monkeypatch):
    _Client.loaded, _Client.sent = [], []
    monkeypatch.setattr(face, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(face, 'ModelClient', _Client)
    monkeypatch.setattr(
        FaceDetectorLoader, 'load', staticmethod(lambda *a, **k: pytest.fail('no local load under a model server'))
    )

    detector = FaceDetector(0.6)
    faces = detector.detect(Image.new('RGB', (64, 48)), emit_landmarks=False)

    assert _Client.loaded == [('blazeface-short', 'face_detection', {'profile': 'short', 'threshold': 0.6})]
    assert _Client.sent == [('rrext_ms_inference', ['faces'])]
    assert faces[0]['score'] == 0.9 and 'landmarks' not in faces[0]
    assert shared.loaded_models() == {}
    detector.close()
