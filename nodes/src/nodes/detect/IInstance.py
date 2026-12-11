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
Instance handler for the Object Detection node.

The confidence threshold and the open-vocabulary prompt are this call's
(``self.settings``): one control, whose IGlobal holds the loaded backend,
serves calls that ask for different classes at different thresholds. The
instance reads both as the binding begins and passes them to every
``Detector.detect`` of the call.
"""

import json
import time
from typing import Optional

from rocketlib import IInstanceBase, AVI_ACTION, debug
from ai.common.image import ImageProcessor
from ai.common.avi.descriptor import description_from_payload, forward_enriched_image, index_after_forwarded
from ai.common.models.vision.detection import OPEN_VOCAB_BACKENDS
from .IGlobal import IGlobal


def call_prompt(backend: str, prompt: Optional[str]) -> Optional[str]:
    """
    The prompt one call sends to the detector, checked against the control's backend.

    The schema requires a prompt on the open-vocabulary branch; the class
    split still guards against a prompt made of separators only.

    Args:
        backend: The control's backend engine.
        prompt: The call's prompt (absent on a closed-set branch).

    Returns:
        The stripped prompt, or None when the call carries none.

    Raises:
        ValueError: An open-vocabulary backend got a prompt naming no class.
    """
    prompt = (prompt or '').strip()
    classes = [c.strip() for c in prompt.replace('.', ',').split(',') if c.strip()]
    if backend in OPEN_VOCAB_BACKENDS and not classes:
        # The prompt is a per-call parameter: a caller's override is fixed on
        # the call, the configured default in the UI
        raise ValueError(
            f'detect: engine "{backend}" requires a non-empty prompt naming at least one class '
            '(e.g. "person . car . dog"). A caller that passes the prompt in its parameters must '
            'pass one that names a class; a call on the configured prompt needs it set in the UI '
            'and the pipeline restarted.'
        )
    return prompt or None


class IInstance(IInstanceBase):
    """
    Per-frame object detection for the detect node.

    Accepts an image lane (AVI stream). Emits per frame:
      - text lane: JSON array of detections [{label, score, box, centroid}].
      - image lane: annotated frame with bounding boxes + labels.
    """

    IGlobal: IGlobal

    def __init__(self, *args, **kwargs):
        """Initialize per-instance image-accumulation state."""
        super().__init__(*args, **kwargs)
        self._image_data = None
        self._source_descriptor = None  # stream descriptor parsed on the image BEGIN
        self._prompt = None  # this call's prompt, None on a closed-set backend
        self._threshold = None  # this call's confidence threshold

    def beginInstance(self):
        """
        Read this call's threshold and prompt.

        The prompt exists only on the open-vocabulary branch, so it is absent
        from the settings of a closed-set control.

        Raises:
            ValueError: The call's prompt names no class on an open-vocabulary backend.
        """
        settings = self.settings
        self._threshold = settings.threshold
        self._prompt = call_prompt(self.IGlobal.detector.backend, settings.get('prompt'))

    def open(self, object):
        """Reset the per-object buffers and counters so nothing from a previous object carries over.

        Args:
            object: The entry being opened (unused; the reset is the point).
        """
        self._image_data = None
        self._source_descriptor = None

    def _annotate(self, image, detections):
        """Draw boxes + labels onto a copy of the image.

        Args:
            image: Source PIL image.
            detections: Canonical detection dicts.

        Returns:
            Annotated PIL image copy.
        """
        from PIL import ImageDraw

        annotated = image.copy()
        draw = ImageDraw.Draw(annotated)
        for det in detections:
            b = det['box']
            draw.rectangle([b['x1'], b['y1'], b['x2'], b['y2']], outline='lime', width=2)
            draw.text((b['x1'], b['y1'] - 10), f'{det["label"]} {det["score"]:.2f}', fill='lime')
        return annotated

    def _emit(self, image, detections):
        """Write detections (text lane) and the annotated frame (image lane).

        Args:
            image: Source PIL image for this frame.
            detections: Canonical detection dicts.
        """
        if self.instance.hasListener('text'):
            self.instance.writeText(json.dumps(detections))

        if self.instance.hasListener('image'):
            image_bytes = ImageProcessor.get_bytes(self._annotate(image, detections), fmt='JPEG')
            forward_enriched_image(
                self.instance,
                self._source_descriptor,
                'image/jpeg',
                image_bytes,
                # The engine forwards the inbound stream on (only END is suppressed), so
                # this one is the stream AFTER it on this lane, not the lane's first
                stream_index=index_after_forwarded(self, 'image', self._source_descriptor),
            )

    def writeImage(self, action: int, mimeType: str, buffer: bytes):
        """Accumulate an inbound image stream and run detection on END.

        Args:
            action: AVI stream action (BEGIN/WRITE/END).
            mimeType: MIME type of the image chunk.
            buffer: Raw bytes for a WRITE action.

        Returns:
            preventDefault() on END to suppress default forwarding; None otherwise.

        Raises:
            RuntimeError: On END, the frame could not be decoded, processed or written;
                the message names the cause.
            Exception: An engine error raised through a lane write, for example by a
                downstream node, re-raised unchanged with its own code, text and location.
        """
        if action == AVI_ACTION.BEGIN:
            # BEGIN carries the source stream descriptor (provenance), not image bytes.
            self._source_descriptor = description_from_payload(buffer)
            self._image_data = bytearray()
        elif action == AVI_ACTION.WRITE:
            self._image_data += buffer
        elif action == AVI_ACTION.END:
            try:
                t0 = time.perf_counter()
                image = ImageProcessor.load_image_from_bytes(self._image_data)
                t_decode = (time.perf_counter() - t0) * 1000
                t0 = time.perf_counter()
                with self.IGlobal.device_lock:
                    detections = self.IGlobal.detector.detect(image, prompt=self._prompt, threshold=self._threshold)
                t_detect = (time.perf_counter() - t0) * 1000
                t0 = time.perf_counter()
                self._emit(image, detections)
                t_emit = (time.perf_counter() - t0) * 1000
                debug(
                    f'detect: decode={t_decode:.0f}ms detect={t_detect:.0f}ms '
                    f'emit={t_emit:.0f}ms total={t_decode + t_detect + t_emit:.0f}ms'
                )
            except Exception as exc:
                # A downstream node's engine error: keep its own code, text and location
                if hasattr(exc, '__formatted'):
                    raise
                cause = str(exc) or type(exc).__name__
                raise RuntimeError(f'detect failed to process the input frame: {cause}') from exc
            finally:
                self._image_data = None
            return self.preventDefault()
