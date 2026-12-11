# =============================================================================
# MIT License
#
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
Face detection: MediaPipe BlazeFace (Apache-2.0) loader + facade (vision family, R27).

- FaceDetectorLoader: load/preprocess/inference/postprocess for the BlazeFace
  ``.task`` bundle. The detection threshold is part of the model's identity:
  MediaPipe binds it into the detector (its weighted NMS runs over the
  candidates the threshold admits), so it cannot be applied afterwards.
- FaceDetector: user-facing facade. Uses the model server when --modelserver
  is set, else the process's one copy per threshold
  (``ai.common.models.shared``). ``detect(image, emit_landmarks)`` returns
  boxes and, when asked, the 6 coarse alignment keypoints per face.

Moved here from the face_detection node: a model loads only through
ai.common.models. MediaPipe runs on the CPU but bundles TFLite, a tensor
runtime, so with a model server it runs there like every other model (no
tensor runtime in an engine with a model server).
"""

import io
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from ai.common.utils.image_utils import image_to_bytes
from ..base import BaseLoader, get_model_server_address, ModelClient
from ..shared import NO_LOCK, SharedModel, acquire

# =============================================================================
# CONSTANTS
# =============================================================================

#: Profile keys -> .task model bundle URLs (Google CDN, Apache-2.0), pinned to the
#: immutable '/1/' revision. MediaPipe Tasks Vision ships only short-range as a Tasks
#: bundle (the legacy full-range tflite uses another metadata format).
MODEL_URLS: Dict[str, str] = {
    # Short-range: ~2m subject distance, faster, optimized for selfies.
    'short': (
        'https://storage.googleapis.com/mediapipe-models/face_detector/'
        'blaze_face_short_range/float16/1/blaze_face_short_range.tflite'
    ),
}

#: sha256 of each pinned model artifact, verified after download.
MODEL_SHA256: Dict[str, str] = {
    'short': 'b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f',
}

#: System sonames MediaPipe dlopens at runtime -> how to install them (Debian/Ubuntu).
_LIB_INSTALL_HINTS: Dict[str, str] = {
    'libGLESv2.so.2': "install it with 'apt-get install -y libgles2'",
    'libEGL.so.1': "install it with 'apt-get install -y libegl1'",
}

#: BlazeFace's 6 keypoints per face, in order: coarse alignment-grade points.
KEYPOINT_NAMES: List[str] = [
    'right_eye',
    'left_eye',
    'nose_tip',
    'mouth_center',
    'right_ear_tragion',
    'left_ear_tragion',
]

#: Long-edge (px) the input is downscaled to before detection; coordinates come back
#: in this space and are mapped to the original image's.
INFER_MAX_EDGE = 1333

#: The model name a profile goes by (its identity on the model server and in the registry).
DEFAULT_PROFILE = 'short'


# =============================================================================
# LOADER
# =============================================================================


class FaceDetectorLoader(BaseLoader):
    """Static loader: one MediaPipe BlazeFace detector per (profile, threshold); CPU only."""

    LOADER_TYPE: str = 'face_detection'
    _REQUIREMENTS_FILE = os.path.join(os.path.dirname(__file__), 'requirements_face.txt')
    _DEFAULTS: dict = {'profile': DEFAULT_PROFILE, 'threshold': 0.5}

    @staticmethod
    def _resolve_model_path(profile: str) -> str:
        """Download the profile's .task bundle once (sha256-checked) and return its cached path."""
        import hashlib
        import shutil
        import tempfile
        import urllib.request

        from depends import model_cache_dir

        url = MODEL_URLS[profile]
        cache_dir = model_cache_dir('face_detector')
        # A cache file name, not a security check: usedforsecurity=False keeps it
        # working on FIPS-mode hosts and tells scanners the weak hash is intended.
        digest = hashlib.sha1(url.encode('utf-8'), usedforsecurity=False).hexdigest()[:16]
        local_path = os.path.join(cache_dir, f'{digest}_{os.path.basename(url) or "model.tflite"}')

        if not os.path.exists(local_path):
            tmp_fd, tmp_path = tempfile.mkstemp(suffix='.tflite', dir=cache_dir)
            os.close(tmp_fd)
            try:
                # Explicit timeout so a stalled CDN/socket can't hang the load indefinitely, and an
                # opener with no proxies: urllib's default follows HTTP(S)_PROXY from the engine's
                # environment, and a model that is loaded and run must come from where this names.
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(url, timeout=60) as resp, open(tmp_path, 'wb') as out:
                    shutil.copyfileobj(resp, out)
                expected = MODEL_SHA256.get(profile)
                if expected:
                    with open(tmp_path, 'rb') as f:
                        actual = hashlib.sha256(f.read()).hexdigest()
                    if actual != expected:
                        raise RuntimeError(
                            f'face_detection: model checksum mismatch for {url} (expected {expected}, got {actual})'
                        )
                os.replace(tmp_path, local_path)
            except Exception:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
                raise
        return local_path

    @staticmethod
    def _missing_lib_error(exc: OSError) -> Exception:
        """Map a 'cannot open shared object file' load failure to actionable guidance."""
        msg = str(exc)
        if 'cannot open shared object file' not in msg:
            return exc
        soname = msg.split(':', 1)[0].strip()
        hint = _LIB_INSTALL_HINTS.get(soname, f'install the system package that provides {soname}')
        return RuntimeError(
            f'Face detection could not load required system library {soname}. MediaPipe needs it at runtime; {hint}.'
        )

    @staticmethod
    def _build_detector(model_path: str, threshold: float) -> Any:
        """Construct the MediaPipe Tasks FaceDetector over ``model_path``, its threshold bound in."""
        # MediaPipe's vision package imports drawing_utils -> matplotlib.pyplot at import time,
        # which aborts the embedded engine: stub it before importing mediapipe.
        from ai.common.utils import stub_matplotlib_pyplot

        stub_matplotlib_pyplot()
        try:
            # mediapipe pulls matplotlib, which aborts the engine's FreeType when the
            # contract-check env imports it directly (no pyplot stub there) — so ignore.
            from mediapipe.tasks import python as mp_python  # contract-check: ignore
            from mediapipe.tasks.python import vision as mp_vision  # contract-check: ignore

            options = mp_vision.FaceDetectorOptions(
                base_options=mp_python.BaseOptions(model_asset_path=model_path),
                min_detection_confidence=float(threshold),
                running_mode=mp_vision.RunningMode.IMAGE,
            )
            return mp_vision.FaceDetector.create_from_options(options)
        except OSError as exc:
            # MediaPipe's native lib dlopens system deps (e.g. libGLESv2.so.2)
            raise FaceDetectorLoader._missing_lib_error(exc) from exc

    @staticmethod
    def load(
        model_name: str,
        device: Optional[str] = None,
        allocate_gpu: Optional[callable] = None,
        exclude_gpus: Optional[List[int]] = None,
        profile: str = DEFAULT_PROFILE,
        threshold: float = 0.5,
        **kwargs,
    ) -> Tuple[Any, Dict[str, Any], int]:
        """
        Load the BlazeFace detector for one profile and threshold (CPU: no GPU is allocated).

        Returns:
            ``(bundle, metadata, -1)``: the bundle holds the detector and the lock its calls take.
        """
        FaceDetectorLoader._ensure_dependencies()
        detector = FaceDetectorLoader._build_detector(FaceDetectorLoader._resolve_model_path(profile), threshold)
        bundle = {'detector': detector, '_lock': threading.Lock()}
        metadata = {
            'model_name': model_name,
            'loader': FaceDetectorLoader.LOADER_TYPE,
            'profile': profile,
            'threshold': float(threshold),
            'device': 'cpu',
        }
        return bundle, metadata, -1

    @staticmethod
    def preprocess(model: Any, inputs: List[Any], metadata: Optional[Dict] = None) -> Dict[str, Any]:
        """Decode image bytes (or accept PIL) to RGB PIL images."""
        from PIL import Image

        images = []
        for inp in inputs:
            if isinstance(inp, (bytes, bytearray)):
                images.append(Image.open(io.BytesIO(inp)).convert('RGB'))
            elif hasattr(inp, 'convert'):
                images.append(inp.convert('RGB') if inp.mode != 'RGB' else inp)
            else:
                raise TypeError(f'Expected bytes or PIL Image, got {type(inp)}')
        return {'images': images, 'batch_size': len(images)}

    @staticmethod
    def inference(model: Any, preprocessed: Dict[str, Any], metadata: Optional[Dict] = None, **kwargs) -> Any:
        """Detect the faces of each image, one call at a time on the detector; coordinates in each image's pixels."""
        import numpy as np
        import mediapipe as mp  # contract-check: ignore — see _build_detector

        bundle = model.model_obj if hasattr(model, 'model_obj') else model
        items = []
        with bundle['_lock']:
            for image in preprocessed.get('images') or []:
                mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.array(image))
                result = bundle['detector'].detect(mp_image)
                items.append(FaceDetectorLoader._format(result, image.width, image.height))
        return {'items': items}

    @staticmethod
    def postprocess(model: Any, raw_output: Any, batch_size: int, output_fields: List[str], **kwargs) -> List[Dict]:
        """One ``{'faces': [...]}`` per image, filtered to the requested fields."""
        items = (raw_output or {}).get('items') or [[] for _ in range(batch_size)]
        return [{k: v for k, v in {'faces': faces}.items() if k in output_fields} for faces in items]

    @staticmethod
    def _format(result: Any, img_w: int, img_h: int) -> List[Dict[str, Any]]:
        """Convert a MediaPipe FaceDetectorResult to canonical dicts, the 6 keypoints included."""
        out: List[Dict[str, Any]] = []
        for det in getattr(result, 'detections', None) or []:
            bbox = det.bounding_box
            x1 = float(max(0, bbox.origin_x))
            y1 = float(max(0, bbox.origin_y))
            x2 = float(min(img_w, bbox.origin_x + bbox.width))
            y2 = float(min(img_h, bbox.origin_y + bbox.height))
            categories = getattr(det, 'categories', None) or []
            score = float(getattr(categories[0], 'score', 0.0) or 0.0) if categories else 0.0
            entry: Dict[str, Any] = {
                'label': 'face',
                'score': score,
                'box': {'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2},
                'centroid': {'x': (x1 + x2) / 2.0, 'y': (y1 + y2) / 2.0},
            }
            # MediaPipe keypoint coords are normalized to [0, 1]
            landmarks = [
                {
                    'name': KEYPOINT_NAMES[idx] if idx < len(KEYPOINT_NAMES) else f'kp_{idx}',
                    'x': float(getattr(kp, 'x', 0.0)) * img_w,
                    'y': float(getattr(kp, 'y', 0.0)) * img_h,
                }
                for idx, kp in enumerate(getattr(det, 'keypoints', None) or [])
            ]
            if landmarks:
                entry['landmarks'] = landmarks
            out.append(entry)
        return out


# =============================================================================
# FACADE
# =============================================================================


class FaceDetector:
    """User-facing face detector for one threshold: the model server when --modelserver is set, else local."""

    # Its use of the shared local weights, and their inference lock (none under a model server)
    _shared: Optional[SharedModel] = None
    lock: Any = NO_LOCK

    def __init__(self, threshold: float, profile: str = DEFAULT_PROFILE, device: Optional[str] = None) -> None:
        """
        Load (or attach to) the detector for ``threshold``.

        Args:
            threshold: Minimum detection confidence (0..1), bound into the detector.
            profile: The model profile (currently only ``'short'``).
            device: None (the model server, or local when none is configured), or ``'server'``.
        """
        self.profile = profile
        self.threshold = float(threshold)
        self.model_name = f'blazeface-{profile}'
        options = {'profile': profile, 'threshold': self.threshold}
        server_addr = get_model_server_address()
        self._proxy_mode = bool(server_addr) and (device is None or device == 'server')

        if self._proxy_mode:
            # The model server holds the detector; a refused load leaves no half-open connection
            self._client = ModelClient(server_addr)
            try:
                self._client.load_model(
                    model_name=self.model_name, model_type=FaceDetectorLoader.LOADER_TYPE, loader_options=options
                )
            except Exception:
                try:
                    self._client.disconnect()
                except Exception:
                    pass
                raise
            self._bundle = None
            self._metadata = self._client.metadata
        else:
            self._client = None
            self._shared = acquire(
                FaceDetectorLoader,
                self.model_name,
                device=device if device != 'server' else None,
                **options,
                owner=self,
            )
            self._bundle, self._metadata = self._shared.model, self._shared.metadata
            self.lock = self._shared.lock

    def detect(self, image: Any, emit_landmarks: bool) -> List[Dict[str, Any]]:
        """
        Detect the faces in a PIL image.

        Args:
            image: PIL Image (any mode; converted to RGB).
            emit_landmarks: Include the 6 coarse keypoints per face (this call's setting).

        Returns:
            ``{label, score, box: {x1, y1, x2, y2}, centroid: {x, y}[, landmarks: [{name, x, y}]]}`` per face,
            in the original image's coordinates.
        """
        if image is None:
            raise ValueError('Image must not be None')
        from ai.common.image.dense_resize import resize_for_inference

        # Downscale for inference, then map the coordinates back to the input's
        small, (orig_w, orig_h) = resize_for_inference(image.convert('RGB'), INFER_MAX_EDGE)
        if self._proxy_mode:
            result = self._client.send_command(
                'rrext_ms_inference', {'data': image_to_bytes(small), 'output_fields': ['faces']}
            )
            items = result.get('result', [])
            faces = items[0].get('faces', []) if items else []
        else:
            pre = FaceDetectorLoader.preprocess(self._bundle, [small], self._metadata)
            raw = FaceDetectorLoader.inference(self._bundle, pre, self._metadata)
            faces = FaceDetectorLoader.postprocess(self._bundle, raw, 1, ['faces'])[0]['faces']
        if not emit_landmarks:
            for face in faces:
                face.pop('landmarks', None)
        return self._rescale_to_original(faces, small.size, orig_w, orig_h)

    @staticmethod
    def _rescale_to_original(
        faces: List[Dict[str, Any]], small_size: Any, orig_w: int, orig_h: int
    ) -> List[Dict[str, Any]]:
        """Map box, centroid and landmark coordinates from the downscaled image back to the original's (in place)."""
        from ai.common.utils.image_utils import inference_scale, scale_box, scale_point

        factors = inference_scale(small_size, (orig_w, orig_h))
        if not faces or factors is None:
            return faces
        fx, fy = factors
        for face in faces:
            if face.get('box'):
                scale_box(face['box'], fx, fy)
            if face.get('centroid'):
                scale_point(face['centroid'], fx, fy)
            for kp in face.get('landmarks', []):
                scale_point(kp, fx, fy)
        return faces

    def close(self) -> None:
        """Release the shared local detector, or close the model-server connection."""
        # This facade no longer uses the shared local weights
        if self._shared is not None:
            self._shared.release()
            self._shared = None
            # Nor does it keep them alive itself, if its owner holds on to it
            self._bundle = None
        if self._client is not None:
            try:
                self._client.disconnect()
            except Exception:
                pass
            self._client = None

    def disconnect(self) -> None:
        """Same as ``close`` (the name the other facades use)."""
        self.close()
