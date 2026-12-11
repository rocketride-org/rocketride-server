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
Instance handler for the Pose Estimation node.

The keypoint threshold and the person cap are this call's (``self.settings``):
one control, whose IGlobal holds the loaded bundle, serves calls with
different thresholds and caps. Both ride into ``PoseEstimator.estimate`` and
the threshold also decides which keypoints the annotation draws.
"""

import json
import time
from typing import Any, Dict, List

from rocketlib import IInstanceBase, AVI_ACTION, debug
from ai.common.image import ImageProcessor
from ai.common.avi.descriptor import description_from_payload, forward_enriched_image, index_after_forwarded
from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """
    IInstance handles per-frame pose estimation for the pose_estimation node.

    Accepts image lane (AVI stream). Emits per frame:
      - text lane: JSON array of person dicts (box + 17 COCO keypoints).
      - image lane: annotated frame with skeleton + keypoints.

    Inference is delegated to the PoseEstimator facade (ai.common.models.vision.pose),
    which runs on the model server when --modelserver is set, else locally.
    """

    IGlobal: IGlobal

    def __init__(self, *args, **kwargs):
        """Initialize per-instance image-accumulation state."""
        super().__init__(*args, **kwargs)
        self._image_data = None
        self._source_descriptor = None  # stream descriptor parsed on the image BEGIN

    def open(self, object):
        """Reset the per-object buffers so nothing from a previous caller's object carries over.

        Args:
            object: The entry being opened (unused; the reset is the point).
        """
        self._image_data = None
        self._source_descriptor = None

    def _annotate(self, image, persons: List[Dict[str, Any]]):
        """Draw bbox + skeleton edges + keypoint dots onto a copy of the image.

        Keypoints scoring below this call's threshold are skipped, and any edge
        with either endpoint skipped is dropped.

        Args:
            image: Source PIL image.
            persons: Canonical person dicts (box + keypoints).

        Returns:
            Annotated PIL image copy.
        """
        from PIL import ImageDraw
        from ai.common.models.vision.pose import COCO_17_EDGES

        annotated = image.copy()
        draw = ImageDraw.Draw(annotated)
        threshold = self.settings.threshold

        for person in persons:
            b = person['box']
            draw.rectangle([b['x1'], b['y1'], b['x2'], b['y2']], outline='lime', width=2)

            kpts = person['keypoints']
            for i, j in COCO_17_EDGES:
                if i >= len(kpts) or j >= len(kpts):
                    continue
                a, c = kpts[i], kpts[j]
                if a['score'] < threshold or c['score'] < threshold:
                    continue
                draw.line([(a['x'], a['y']), (c['x'], c['y'])], fill='green', width=2)

            for kp in kpts:
                if kp['score'] < threshold:
                    continue
                x, y = kp['x'], kp['y']
                draw.ellipse([x - 3, y - 3, x + 3, y + 3], fill='cyan', outline='cyan')

        return annotated

    def _emit(self, image, persons: List[Dict[str, Any]]):
        """Write the person JSON (text lane) and the annotated frame (image lane).

        Args:
            image: Source PIL image for this frame.
            persons: Canonical person dicts from the estimator.
        """
        if self.instance.hasListener('text'):
            self.instance.writeText(json.dumps(persons))

        if self.instance.hasListener('image'):
            image_bytes = ImageProcessor.get_bytes(self._annotate(image, persons), fmt='JPEG')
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
        """Accumulate an inbound image stream and run pose estimation on END.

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
                image = ImageProcessor.load_image_from_bytes(self._image_data)
                t0 = time.perf_counter()
                # The keypoint threshold and the person cap are this call's
                settings = self.settings
                with self.IGlobal.device_lock:
                    persons = self.IGlobal.pose_estimator.estimate(
                        image, threshold=settings.threshold, max_persons=settings.max_persons
                    )
                debug(f'pose: infer={(time.perf_counter() - t0) * 1000:.0f}ms')
                self._emit(image, persons)
            except Exception as exc:
                # A downstream node's engine error: keep its own code, text and location
                if hasattr(exc, '__formatted'):
                    raise
                cause = str(exc) or type(exc).__name__
                raise RuntimeError(f'pose_estimation failed to process the input frame: {cause}') from exc
            finally:
                self._image_data = None
            return self.preventDefault()
